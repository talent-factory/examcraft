"""API ``PATCH`` and ``DELETE /api/v1/students/{id}`` (EXAMCRAFT-408)."""

from __future__ import annotations

import inspect as pyinspect
import json
import logging
import threading
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from api.students import delete_student, update_student
from enums import FeedbackTransportName, StudentPushStatus
from models.auth import AuditLog
from models.exam import Exam
from models.student import Student, StudentClass, StudentClassMembership
from models.submission import (
    Attempt,
    AttemptAnswer,
    MoodleConnection,
    MoodleFeedbackPushJob,
    Submission,
)
from services.audit_service import AuditService, category_for_action
from services.grading_service import GradingService
from services.import_drivers.payloads import ImportPayload, StudentRef
from services.import_service import ImportService
from services.student_correction import without_identifier
from tests.test_moodle_api_driver import _setup_exam_with_two_questions
from tests.test_students_create_api import (  # noqa: F401 - client_for is a fixture
    URL,
    _institution,
    _remove,
    _user,
    client_for,
)

OLD = "ex408.Falsch@example.org"
NEW = "ex408.Richtig@example.org"
NAME = "Ex408 Beispielname"


def _student(db: Session, inst, external_id: str = OLD, name: str | None = NAME) -> int:
    student = Student(
        institution_id=inst.id, external_id=external_id, display_name=name
    )
    db.add(student)
    db.commit()
    return student.id


def _submission(db: Session, inst, student_id: int) -> int:
    exam, _, _ = _setup_exam_with_two_questions(db, inst.id)
    submission = Submission(exam_id=exam.id, student_id=student_id)
    db.add(submission)
    db.commit()
    return submission.id


def _stored(db: Session, student_id: int) -> tuple | None:
    # The request shares the session: only a rollback shows a missing commit.
    db.rollback()
    row = db.execute(
        text("SELECT external_id, display_name FROM students WHERE id = :id"),
        {"id": student_id},
    ).one_or_none()
    return tuple(row) if row else None


@pytest.fixture
def setup(test_db: Session, client_for):  # noqa: F811
    inst = _institution(test_db, "ex408")
    user = _user(test_db, inst, "students:manage")
    return inst, user, client_for(test_db, user)


@pytest.fixture
def log_output():
    records: list[str] = []

    class _Collect(logging.Handler):
        def emit(self, record):
            records.append(logging.Formatter().format(record))

    handler = _Collect()
    loggers = [
        logging.getLogger(name)
        for name in ("", "main", "api.students", "services.audit_service")
    ]
    levels = [logger.level for logger in loggers]
    for logger in loggers:
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
    yield records
    for logger, level in zip(loggers, levels):
        logger.removeHandler(handler)
        logger.setLevel(level)


def _wait_for_blocked_backend(engine) -> None:
    """Until a session of this database waits for a lock."""
    deadline = time.monotonic() + 20
    with engine.connect() as conn:
        while time.monotonic() < deadline:
            waiting = conn.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity WHERE "
                    "datname = current_database() AND wait_event_type = 'Lock'"
                )
            ).scalar()
            conn.rollback()
            if waiting:
                return
            time.sleep(0.02)
    pytest.fail("nobody waits for a lock")


# -- PATCH -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"external_id": f" {NEW}\t"}, (NEW, NAME)),
        ({"external_id": OLD.lower()}, (OLD.lower(), NAME)),
        ({"display_name": " Neu "}, (OLD, "Neu")),
        ({"display_name": "  "}, (OLD, None)),
        ({"display_name": None}, (OLD, None)),
        ({"external_id": NEW, "display_name": "Neu"}, (NEW, "Neu")),
    ],
)
def test_update_changes_only_the_given_fields(test_db: Session, setup, body, expected):
    inst, _, client = setup
    student_id = _student(test_db, inst)
    cls = StudentClass(institution_id=inst.id, name="EX408")
    test_db.add(cls)
    test_db.flush()
    test_db.add(StudentClassMembership(student_id=student_id, class_id=cls.id))
    test_db.commit()

    resp = client.patch(f"{URL}/{student_id}", json=body)

    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "id": student_id,
        "external_id": expected[0],
        "display_name": expected[1],
        "classes": [{"class_id": cls.id, "class_name": "EX408"}],
    }
    assert _stored(test_db, student_id) == expected
    assert test_db.query(Student).filter_by(institution_id=inst.id).count() == 1


@pytest.mark.parametrize(
    "body",
    [
        {"external_id": None},
        {"external_id": " "},
        {"external_id": "x" * 256},
        {"external_id": "a\x00b"},
        {"display_name": "x" * 256},
        {"institution_id": 1},
    ],
)
def test_update_rejects_invalid_bodies(test_db: Session, setup, body):
    inst, _, client = setup
    student_id = _student(test_db, inst)
    assert client.patch(f"{URL}/{student_id}", json=body).status_code == 422
    assert _stored(test_db, student_id) == (OLD, NAME)


def test_update_to_a_taken_identifier_is_a_conflict(
    test_db: Session, setup, log_output
):
    inst, _, client = setup
    student_id = _student(test_db, inst)
    _student(test_db, inst, NEW, None)

    resp = client.patch(
        f"{URL}/{student_id}", json={"external_id": NEW, "display_name": "Neu"}
    )

    assert resp.status_code == 409
    assert resp.json()["error_code"] == "students_external_id_exists"
    assert _stored(test_db, student_id) == (OLD, NAME)
    assert NEW not in resp.text + "\n".join(log_output)


def test_identifier_of_another_institution_is_free(test_db: Session, setup):
    inst, _, client = setup
    student_id = _student(test_db, inst)
    _student(test_db, _institution(test_db, "ex408-b"), NEW)
    resp = client.patch(f"{URL}/{student_id}", json={"external_id": NEW})
    assert resp.status_code == 200


def _import(db: Session, exam, identifier: str) -> None:
    row = {
        "vorname": "Ex408",
        "nachname": "Importname",
        "e-mail-adresse": identifier,
        "begonnen": "2026-05-15 09:00:00",
        "beendet": "2026-05-15 09:30:00",
        "frage1": "Hauptstadt der Schweiz?",
        "antwort1": "Bern",
        "frage2": "Die Hauptstadt heisst Bern.",
        "antwort2": "wahr",
    }
    job = ImportService(db).commit(
        exam=exam,
        driver_name="moodle_json",
        source=json.dumps([[row]]).encode("utf-8"),
        triggered_by=None,
    )
    assert job.status == "succeeded", job.error_log


def test_import_after_a_correction_uses_the_same_student(test_db: Session, setup):
    """The same export again, now with the right address: nothing is doubled,
    although the import key of an attempt is derived from the identifier."""
    inst, _, client = setup
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    _import(test_db, exam, OLD)
    student_id = test_db.query(Student).filter_by(institution_id=inst.id).one().id
    submission_id = test_db.query(Submission).filter_by(exam_id=exam.id).one().id

    resp = client.patch(
        f"{URL}/{student_id}", json={"external_id": NEW, "display_name": NAME}
    )
    assert resp.status_code == 200, resp.text
    _import(test_db, exam, NEW)

    test_db.expire_all()
    student = test_db.query(Student).filter_by(institution_id=inst.id).one()
    assert (student.id, student.display_name) == (student_id, NAME)
    submission = test_db.query(Submission).filter_by(exam_id=exam.id).one()
    assert (submission.id, submission.student_id) == (submission_id, student_id)
    assert test_db.query(Attempt).filter_by(submission_id=submission_id).count() == 1


# -- DELETE ------------------------------------------------------------------


def test_delete_removes_memberships_and_frees_the_identifier(test_db: Session, setup):
    inst, _, client = setup
    student_id = _student(test_db, inst)
    cls = StudentClass(institution_id=inst.id, name="EX408")
    test_db.add(cls)
    test_db.flush()
    test_db.add(StudentClassMembership(student_id=student_id, class_id=cls.id))
    test_db.commit()

    resp = client.delete(f"{URL}/{student_id}")

    assert (resp.status_code, resp.content) == (204, b"")
    assert _stored(test_db, student_id) is None
    assert test_db.query(StudentClassMembership).filter_by(class_id=cls.id).count() == 0
    assert test_db.query(StudentClass).filter_by(id=cls.id).count() == 1
    assert client.post(URL, json={"external_id": OLD}).status_code == 201


def test_delete_is_refused_with_results(test_db: Session, setup):
    inst, user, client = setup
    student_id = _student(test_db, inst)
    submission_id = _submission(test_db, inst, student_id)

    resp = client.delete(f"{URL}/{student_id}")

    assert resp.status_code == 409
    assert resp.json()["error_code"] == "students_delete_blocked"
    assert resp.json()["error_params"] == {"results": 1, "assessments": 0}
    assert "Prüfungsresultate: 1" in resp.json()["detail"]
    assert _stored(test_db, student_id) == (OLD, NAME)
    assert test_db.query(Submission).filter_by(id=submission_id).count() == 1
    assert (
        test_db.query(AuditLog)
        .filter_by(user_id=user.id, action=AuditService.ACTION_DELETE_STUDENT)
        .count()
        == 0
    )


def _create_referencing_table(db: Session, name: str) -> None:
    """Only in the database: SQLAlchemy has no model for it."""
    db.execute(
        text(
            f'CREATE TABLE "{name}" ("Studi Id" integer NOT NULL '
            "REFERENCES students(id) ON DELETE CASCADE)"
        )
    )


def test_unknown_foreign_key_blocks_the_deletion(test_db: Session, setup, log_output):
    inst, _, client = setup
    student_id, other_id = _student(test_db, inst), _student(test_db, inst, NEW)
    _create_referencing_table(test_db, "Ex408 unknown")
    test_db.execute(
        text('INSERT INTO "Ex408 unknown" VALUES (:id)'), {"id": student_id}
    )
    test_db.commit()

    resp = client.delete(f"{URL}/{student_id}")

    assert resp.status_code == 409
    assert resp.json()["error_code"] == "students_delete_blocked_other"
    # Only the log names the table. The forwarder passes on errors, not warnings.
    assert any("Ex408 unknown" in line for line in log_output)
    assert _stored(test_db, student_id) == (OLD, NAME)
    assert test_db.execute(text('SELECT count(*) FROM "Ex408 unknown"')).scalar() == 1
    # The table alone does not block, only a row for this student does.
    assert client.delete(f"{URL}/{other_id}").status_code == 204


def test_portfolio_table_without_loaded_model_blocks_the_deletion(
    test_db: Session, setup
):
    """The migration in core creates the table, the model lives elsewhere."""
    if test_db.execute(text("SELECT to_regclass('portfolio_assessments')")).scalar():
        pytest.skip("EXAMCRAFT-408: the real table exists, see the suite of its tier")
    inst, _, client = setup
    student_id = _student(test_db, inst)
    _create_referencing_table(test_db, "portfolio_assessments")
    test_db.execute(
        text("INSERT INTO portfolio_assessments VALUES (:id), (:id)"),
        {"id": student_id},
    )
    test_db.commit()

    resp = client.delete(f"{URL}/{student_id}")

    assert resp.status_code == 409
    assert resp.json()["error_params"] == {"results": 0, "assessments": 2}
    assert _stored(test_db, student_id) == (OLD, NAME)


# -- both --------------------------------------------------------------------


def _both(client, student_id: int):
    yield client.patch(f"{URL}/{student_id}", json={"external_id": NEW})
    yield client.delete(f"{URL}/{student_id}")


def test_student_of_another_institution_is_not_found(test_db: Session, setup):
    _, _, client = setup
    student_id = _student(test_db, _institution(test_db, "ex408-b"))
    for resp in _both(client, student_id):
        assert resp.status_code == 404
        assert resp.json()["error_code"] == "students_not_found"
    assert _stored(test_db, student_id) == (OLD, NAME)


def test_portfolio_permission_is_not_enough(
    test_db: Session,
    client_for,  # noqa: F811
):
    inst = _institution(test_db, "ex408")
    client = client_for(test_db, _user(test_db, inst, "portfolio_assessments:manage"))
    student_id = _student(test_db, inst)
    for resp in _both(client, student_id):
        assert resp.status_code == 403
    assert _stored(test_db, student_id) == (OLD, NAME)


def test_audit_entries_hold_no_personal_data(test_db: Session, setup, log_output):
    inst, user, client = setup
    student_id = _student(test_db, inst)
    url = f"{URL}/{student_id}"
    # Unchanged values leave no entry.
    assert client.patch(url, json={"external_id": OLD}).status_code == 200
    assert client.patch(url, json={}).status_code == 200
    assert client.patch(
        url, json={"external_id": NEW, "display_name": "Ex408 Neuname"}
    ).is_success
    assert client.delete(url).is_success

    test_db.rollback()
    entries = (
        test_db.query(AuditLog)
        .filter_by(user_id=user.id, resource_type="student")
        .order_by(AuditLog.id)
        .all()
    )
    assert [(e.action, e.resource_id) for e in entries] == [
        ("update_student", str(student_id)),
        ("delete_student", str(student_id)),
    ]
    assert json.loads(entries[0].additional_data) == {
        "changed_fields": ["display_name", "external_id"]
    }
    values = " ".join(
        str(getattr(e, c.key)) for e in entries for c in AuditLog.__table__.columns
    )
    for secret in (OLD, NEW, NAME, "Ex408 Neuname"):
        assert secret not in values + "\n".join(log_output)
    # The check above sees INFO as well.
    assert any("Audit log created" in line for line in log_output)
    assert {category_for_action(e.action) for e in entries} == {"business"}


def test_no_change_without_audit_entry(test_db: Session, setup, monkeypatch):
    inst, _, client = setup
    student_id = _student(test_db, inst)

    def _failing(db, **_kwargs):
        db.rollback()  # contract of log_action on failure
        return None

    monkeypatch.setattr(AuditService, "log_action", staticmethod(_failing))
    codes = [resp.json()["error_code"] for resp in _both(client, student_id)]
    assert codes == ["students_update_failed", "students_delete_failed"]
    assert _stored(test_db, student_id) == (OLD, NAME)


def test_database_errors_do_not_log_personal_data(
    test_db: Session, setup, monkeypatch, log_output
):
    inst, _, client = setup
    student_id = _student(test_db, inst)
    real_execute = test_db.execute

    def _broken(statement, *args, **kwargs):
        if getattr(statement, "is_update", False) or getattr(
            statement, "is_delete", False
        ):
            # A real driver error, which carries the parameters.
            return real_execute(
                text("INSERT INTO ex408_missing VALUES (:a, :b)"),
                {"a": NEW, "b": NAME},
            )
        return real_execute(statement, *args, **kwargs)

    monkeypatch.setattr(test_db, "execute", _broken)
    responses = list(_both(client, student_id))
    assert [r.status_code for r in responses] == [500, 500]
    output = "\n".join(log_output) + "".join(r.text for r in responses)
    assert "Updating a student failed" in output
    assert "Deleting a student failed" in output
    assert NEW not in output
    assert NAME not in output


def test_statements_that_may_fail_hold_no_personal_data(
    test_db: Session, test_engine, setup
):
    """The database server logs a failing statement with its parameters."""
    inst, _, client = setup
    student_id = _student(test_db, inst)
    seen: list[str] = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        if "set_config" not in statement:
            seen.append(f"{statement} {parameters}")

    event.listen(test_engine, "before_cursor_execute", _record)
    try:
        url = f"{URL}/{student_id}"
        body = {"external_id": NEW, "display_name": "Ex408 Neuname"}
        assert client.patch(url, json=body).status_code == 200
        body = {"external_id": "ex408.dritte", "display_name": "Ex408 Neuname"}
        assert client.post(URL, json=body).status_code == 201
    finally:
        event.remove(test_engine, "before_cursor_execute", _record)

    statements = "\n".join(seen)
    assert "UPDATE students" in statements
    assert "INSERT INTO students" in statements
    for secret in (NEW, "Ex408 Neuname", "ex408.dritte"):
        assert secret not in statements


def test_requests_give_up_before_a_deadlock_is_detected(test_db: Session):
    """Otherwise a waiting import could be the one that is aborted."""
    import api.students as students_module

    assert test_db.execute(
        text(
            "SELECT CAST(:ours AS interval) < current_setting('deadlock_timeout')::interval"
        ),
        {"ours": students_module._CHANGE_LOCK_TIMEOUT},
    ).scalar()


# -- concurrency: real transactions, so the rows are committed and removed ----


@pytest.fixture
def committed(test_engine):
    with Session(test_engine) as db:
        inst = _institution(db, "ex408-lock")
        user = _user(db, inst, "students:manage")
        ids = inst.id, user.id, user.roles[0].id
        exam = Exam(title="EX408", institution_id=inst.id, created_by=user.id)
        db.add(exam)
        db.commit()
        exam_id = exam.id
        student_id = _student(db, inst)
    yield ids[0], ids[1], student_id, exam_id
    with Session(test_engine) as db:
        db.query(Submission).filter_by(exam_id=exam_id).delete()
        db.query(Exam).filter_by(id=exam_id).delete()
        db.commit()
    _remove(test_engine, *ids)


def test_running_import_blocks_identifier_and_delete_but_not_the_name(
    test_engine,
    committed,
    client_for,  # noqa: F811
):
    """An import keeps its new submissions uncommitted until grading is done."""
    # A blocking wait in an ``async def`` would stop every other request.
    assert not pyinspect.iscoroutinefunction(update_student)
    assert not pyinspect.iscoroutinefunction(delete_student)
    _, user_id, student_id, exam_id = committed
    with Session(test_engine) as importing, Session(test_engine) as db:
        importing.add(Submission(exam_id=exam_id, student_id=student_id))
        importing.flush()
        from models.auth import User

        client = client_for(db, db.get(User, user_id))
        for resp in _both(client, student_id):
            assert resp.status_code == 409
            assert resp.json()["error_code"] == "students_busy"
        url = f"{URL}/{student_id}"
        assert client.patch(url, json={"display_name": "Neu"}).status_code == 200

        importing.commit()
        # The result is there now, so the deletion stays refused.
        assert client.delete(url).json()["error_code"] == "students_delete_blocked"
        assert client.patch(url, json={"external_id": NEW}).status_code == 200


def test_result_cannot_be_added_between_check_and_deletion(
    test_engine,
    committed,
    client_for,  # noqa: F811
    monkeypatch,
):
    import api.students as students_module
    from models.auth import User

    _, user_id, student_id, exam_id = committed
    real_count = students_module._count_linked_rows
    outcome: list[str] = []

    def _add_result():
        with Session(test_engine) as importing:
            importing.add(Submission(exam_id=exam_id, student_id=student_id))
            try:
                importing.commit()
                outcome.append("committed")
            except Exception as exc:
                outcome.append(type(exc).__name__)

    thread = threading.Thread(target=_add_result, daemon=True)

    def _count_then_race(db, sid):
        linked = real_count(db, sid)
        thread.start()
        _wait_for_blocked_backend(test_engine)
        return linked

    monkeypatch.setattr(students_module, "_count_linked_rows", _count_then_race)
    with Session(test_engine) as db:
        client = client_for(db, db.get(User, user_id))
        assert client.delete(f"{URL}/{student_id}").status_code == 204
    thread.join(timeout=20)
    assert outcome == ["IntegrityError"]


def test_simultaneous_change_to_the_same_identifier(
    test_engine,
    committed,
    client_for,  # noqa: F811
    monkeypatch,
):
    """The second request waits for the first transaction, then gets a 409."""
    from models.auth import User

    monkeypatch.setattr("api.students._CHANGE_LOCK_TIMEOUT", "30s")
    inst_id, user_id, student_id, _ = committed
    result: dict = {}
    with Session(test_engine) as first, Session(test_engine) as second:
        first.add(Student(institution_id=inst_id, external_id=NEW))
        first.flush()
        client = client_for(second, second.get(User, user_id))

        def _patch():
            result["resp"] = client.patch(
                f"{URL}/{student_id}", json={"external_id": NEW}
            )

        thread = threading.Thread(target=_patch, daemon=True)
        thread.start()
        _wait_for_blocked_backend(test_engine)
        first.commit()
        thread.join(timeout=20)
    assert result["resp"].status_code == 409
    assert result["resp"].json()["error_code"] == "students_external_id_exists"


def test_identifier_held_by_a_running_import_is_reported(
    test_engine,
    committed,
    client_for,  # noqa: F811
    log_output,
):
    """Here the import adds a new student with the identifier wanted."""
    from models.auth import User

    inst_id, user_id, student_id, _ = committed
    with Session(test_engine) as importing, Session(test_engine) as db:
        importing.add(Student(institution_id=inst_id, external_id=NEW))
        importing.flush()
        client = client_for(db, db.get(User, user_id))
        resp = client.patch(f"{URL}/{student_id}", json={"external_id": NEW})
        assert resp.status_code == 409
        assert resp.json()["error_code"] == "students_busy"
        assert _stored(db, student_id) == (OLD, NAME)
        importing.rollback()
    assert NEW not in "\n".join(log_output)


# -- an import that has read its students but not yet written results ----------


def _payload(*refs: StudentRef) -> ImportPayload:
    return ImportPayload(exam_id=1, driver_name="moodle_json", students=list(refs))


def test_import_holds_its_students_before_the_first_result(
    test_engine,
    committed,
    client_for,  # noqa: F811
):
    """Otherwise a deletion in between lets the whole import fail."""
    from models.auth import User

    inst_id, user_id, student_id, _ = committed
    with Session(test_engine) as importing, Session(test_engine) as db:
        found = ImportService(importing)._upsert_students(
            _payload(StudentRef(external_id=OLD)), institution_id=inst_id
        )
        assert found[OLD].id == student_id
        client = client_for(db, db.get(User, user_id))
        for resp in _both(client, student_id):
            assert resp.status_code == 409
            assert resp.json()["error_code"] == "students_busy"
        importing.rollback()
        assert client.delete(f"{URL}/{student_id}").status_code == 204


def test_import_does_not_overwrite_a_name_entered_meanwhile(
    test_engine,
    committed,
    client_for,  # noqa: F811
    monkeypatch,
):
    from models.auth import User

    inst_id, user_id, student_id, _ = committed
    url = f"{URL}/{student_id}"
    real_fill = ImportService._fill_missing_names
    with Session(test_engine) as importing, Session(test_engine) as db:
        client = client_for(db, db.get(User, user_id))
        assert client.patch(url, json={"display_name": None}).status_code == 200

        def _enter_name_first(self, names, students):
            assert names == {student_id: "Aus der Datei"}
            assert client.patch(url, json={"display_name": "Von Hand"}).is_success
            real_fill(self, names, students)

        monkeypatch.setattr(ImportService, "_fill_missing_names", _enter_name_first)
        found = ImportService(importing)._upsert_students(
            _payload(StudentRef(external_id=OLD, display_name="Aus der Datei")),
            institution_id=inst_id,
        )
        assert found[OLD].display_name == "Von Hand"
        importing.commit()
        assert _stored(db, student_id) == (OLD, "Von Hand")


# -- values stored outside the students table ---------------------------------


def _import_answers(db: Session, exam, identifier: str, *answers: str) -> None:
    """One attempt per answer, from an export without start times."""
    rows = [
        {
            "e-mail-adresse": identifier,
            "frage1": "Hauptstadt der Schweiz?",
            "antwort1": answer,
            "frage2": "Die Hauptstadt heisst Bern.",
            "antwort2": "wahr",
        }
        for answer in answers
    ]
    ImportService(db).commit(
        exam=exam,
        driver_name="moodle_json",
        source=json.dumps([rows]).encode("utf-8"),
        triggered_by=None,
    )


def _first_answers(db: Session, exam) -> list[str]:
    db.expire_all()
    return sorted(
        next(a.given_answer for a in attempt.answers if a.given_answer != "wahr")
        for attempt in db.query(Attempt)
        .join(Submission, Submission.id == Attempt.submission_id)
        .filter(Submission.exam_id == exam.id)
    )


def test_reordered_import_after_a_correction_adds_no_known_attempt(
    test_db: Session, setup
):
    """Without start times the position is no protection against duplicates."""
    inst, _, client = setup
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    _import_answers(test_db, exam, OLD, "Bern", "Zug")
    assert _first_answers(test_db, exam) == ["Bern", "Zug"]
    student_id = test_db.query(Student).filter_by(institution_id=inst.id).one().id

    assert client.patch(f"{URL}/{student_id}", json={"external_id": NEW}).is_success
    _import_answers(test_db, exam, NEW, "Chur", "Bern", "Zug")

    assert _first_answers(test_db, exam).count("Zug") == 1
    assert _first_answers(test_db, exam).count("Bern") == 1


def test_attempt_key_follows_the_correction(test_db: Session, setup):
    inst, _, client = setup
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    _import(test_db, exam, OLD)
    attempt = test_db.query(Attempt).filter_by(institution_id=inst.id).one()
    key, student_id = attempt.source_attempt_id, attempt.submission.student_id
    foreign = Attempt(
        submission_id=attempt.submission_id,
        institution_id=inst.id,
        attempt_number=2,
        source="moodle_api",
        source_attempt_id="4711",
    )
    test_db.add(foreign)
    test_db.commit()
    url = f"{URL}/{student_id}"

    assert client.patch(url, json={"external_id": NEW}).is_success
    test_db.expire_all()
    assert attempt.source_attempt_id != key
    assert foreign.source_attempt_id == "4711"
    assert client.patch(url, json={"external_id": OLD}).is_success
    test_db.expire_all()
    assert attempt.source_attempt_id == key


def test_former_values_are_still_removed_before_grading(test_db: Session, setup):
    inst, _, client = setup
    student_id = _student(test_db, inst)
    submission_id = _submission(test_db, inst, student_id)
    submission = test_db.get(Submission, submission_id)
    question = submission.exam.questions[0]
    kept, purged = (
        Attempt(
            submission_id=submission_id,
            institution_id=inst.id,
            attempt_number=number,
            source="moodle_json",
            raw_payload=raw,
            answers_purged_at=purged_at,
        )
        for number, raw, purged_at in (
            (1, {"quelle": "x"}, None),
            (2, None, datetime.now(UTC)),
        )
    )
    test_db.add_all([kept, purged])
    test_db.flush()
    answer = AttemptAnswer(
        attempt_id=kept.id,
        exam_question_id=question.id,
        given_answer=f"{NAME}, danach Zweiter Name, {OLD}: Kapselung",
    )
    test_db.add(answer)
    test_db.commit()

    url = f"{URL}/{student_id}"
    body = {"external_id": "4711", "display_name": "Zweiter Name"}
    assert client.patch(url, json=body).is_success
    assert client.patch(url, json={"display_name": None}).is_success

    test_db.expire_all()
    sent = GradingService._open_ended_inputs(
        SimpleNamespace(
            question_text="",
            correct_answer="",
            points=1,
            explanation=None,
            difficulty=None,
            bloom_level=None,
        ),
        answer,
    )["given_answer"]
    assert sent == "[NAME], danach [NAME], [E-MAIL]: Kapselung"
    assert kept.raw_payload["quelle"] == "x"
    # Nothing personal comes back to an attempt the retention run has emptied.
    assert purged.raw_payload is None


@pytest.mark.parametrize("method", ["patch", "delete"])
def test_identifier_leaves_the_logs_of_grade_returns(
    test_db: Session, setup, method: str
):
    inst, _, client = setup
    student_id = _student(test_db, inst)
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    other = {"external_id": NEW, "status": "error", "errors": ["Fehler"]}
    job = MoodleFeedbackPushJob(
        institution_id=inst.id,
        exam_id=exam.id,
        error_log=[
            {"external_id": OLD, "status": "error", "errors": [f"{OLD.lower()} fehlt"]},
            other,
            {"scope": "warning", "reason": f"{OLD}: Frage 1 hat kein moodle_slot"},
        ],
    )
    test_db.add(job)
    test_db.commit()

    url = f"{URL}/{student_id}"
    if method == "patch":
        resp = client.patch(url, json={"external_id": "4711"})
    else:
        resp = client.delete(url)

    assert resp.is_success, resp.text
    test_db.expire_all()
    assert job.error_log == [
        {"external_id": None, "status": "error", "errors": ["[…] fehlt"]},
        other,
        {"scope": "warning", "reason": "[…]: Frage 1 hat kein moodle_slot"},
    ]


def test_numeric_identifier_does_not_damage_other_log_entries():
    log = [
        {"external_id": "42", "status": "error", "errors": ["Nutzer 42, Code 420"]},
        {"external_id": "421", "status": "error", "errors": ["42"]},
        {"scope": "warning", "reason": "7: Frage 42 hat kein moodle_slot"},
    ]
    assert without_identifier(log, "42") == [
        {"external_id": None, "status": "error", "errors": ["Nutzer […], Code 420"]},
        *log[1:],
    ]


def test_running_grade_return_does_not_log_a_corrected_identifier(
    test_db: Session, test_engine, setup, monkeypatch
):
    """The correction comes while Moodle is being called."""
    from services.moodle_feedback import service as push_module
    from services.moodle_feedback.payload import FeedbackPayload, StudentFeedback
    from services.moodle_feedback.transports import StudentResult

    inst, _, client = setup
    student_id = _student(test_db, inst)
    other_id = _student(test_db, inst, NEW)
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    job = MoodleFeedbackPushJob(institution_id=inst.id, exam_id=exam.id)
    test_db.add_all(
        [
            job,
            Submission(exam_id=exam.id, student_id=student_id),
            Submission(exam_id=exam.id, student_id=other_id),
            MoodleConnection(
                institution_id=inst.id,
                base_url="https://moodle.example.org",
                token_encrypted="x",
            ),
        ]
    )
    test_db.commit()

    class _Transport:
        name = FeedbackTransportName.GRADEBOOK

        def push(self, payload):
            url = f"{URL}/{student_id}"
            assert client.patch(url, json={"external_id": "4711"}).is_success
            return {
                i: StudentResult(
                    external_id=i, status=StudentPushStatus.NOT_FOUND, errors=[i]
                )
                for i in (OLD, NEW)
            }

    payload = FeedbackPayload(
        quiz_id=1,
        students=[StudentFeedback(i, 0, 0) for i in (OLD, NEW)],
        warnings=[f"{OLD}: Frage 1 hat kein moodle_slot"],
    )
    monkeypatch.setattr(push_module, "decrypt_secret", lambda _token: "t")
    monkeypatch.setattr(push_module, "build_feedback_payload", lambda *_: payload)
    monkeypatch.setattr(push_module, "select_transport", lambda *_, **__: _Transport())

    student_queries: list[str] = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        if "FROM students" in statement and "FOR KEY SHARE" in statement:
            student_queries.append(str(parameters))

    event.listen(test_engine, "before_cursor_execute", _record)
    try:
        push_module.MoodleFeedbackPushService(test_db).run(job_id=job.id)
    finally:
        event.remove(test_engine, "before_cursor_execute", _record)
    # Were it to fail, its parameters would be logged.
    assert student_queries
    assert NEW not in "".join(student_queries)

    test_db.expire_all()
    assert (job.status, job.students_skipped) == ("completed", 2)
    log = json.dumps(job.error_log)
    assert OLD not in log
    assert NEW in log


@pytest.mark.parametrize("deleted_again", [False, True])
def test_import_locks_a_student_added_meanwhile(
    test_engine,
    committed,
    client_for,  # noqa: F811
    monkeypatch,
    deleted_again: bool,
):
    """Another user adds the student between the import's SELECT and INSERT."""
    from models.auth import User

    inst_id, user_id, _, _ = committed
    with Session(test_engine) as importing, Session(test_engine) as db:
        client = client_for(db, db.get(User, user_id))
        real_begin = importing.begin_nested
        added: list[int] = []

        class _Savepoint:
            def __enter__(self):
                if not added:
                    resp = client.post(URL, json={"external_id": NEW})
                    added.append(resp.json()["id"])
                self.inner = real_begin()
                return self.inner.__enter__()

            def __exit__(self, *exc):
                handled = self.inner.__exit__(*exc)
                if exc[0] and deleted_again:
                    assert client.delete(f"{URL}/{added[0]}").status_code == 204
                return handled

        monkeypatch.setattr(importing, "begin_nested", _Savepoint)
        found = ImportService(importing)._upsert_students(
            _payload(StudentRef(external_id=NEW)), institution_id=inst_id
        )
        if deleted_again:
            assert found[NEW].id != added[0]
        else:
            assert found[NEW].id == added[0]
            resp = client.delete(f"{URL}/{added[0]}")
            assert resp.json()["error_code"] == "students_busy"
        importing.rollback()
