"""Erasing a student with all results on request (EXAMCRAFT-410)."""

from __future__ import annotations

import inspect as pyinspect
import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from api.students import erase_student
from models.auth import AuditLog, User
from models.exam import Exam
from models.student import Student, StudentClass, StudentClassMembership
from models.submission import (
    Attempt,
    AttemptAnswer,
    Grade,
    ImportJob,
    MoodleFeedbackPushJob,
    RegradeJob,
    Submission,
)
from services import session_service, student_erasure
from services.audit_service import AuditService, category_for_action
from services.student_erasure import JobRunning, LinkedDataNotErased
from tests.test_moodle_api_driver import _setup_exam_with_two_questions
from tests.test_students_create_api import (  # noqa: F401 - client_for is a fixture
    URL,
    _institution,
    _remove,
    _user,
    client_for,
)
from tests.test_students_update_delete_api import (  # noqa: F401
    NAME,
    OLD,
    _create_referencing_table,
    _import,
    _stored,
    _student,
    log_output,
)

BODY = {"external_id": OLD, "retention_confirmed": True}


def _login(db: Session, user: User, client, age: timedelta = timedelta()) -> None:
    token, _ = session_service.create_session(
        db, user.id, authenticated_at=datetime.now(UTC) - age
    )
    client.cookies.set(session_service.SESSION_COOKIE_NAME, token)


@pytest.fixture
def setup(test_db: Session, client_for):  # noqa: F811
    inst = _institution(test_db, "ex410")
    user = _user(test_db, inst, "students:manage")
    client = client_for(test_db, user)
    _login(test_db, user, client)
    return inst, user, client


@pytest.fixture
def linked_table(test_db: Session):
    """A table of another tier with a registered owner."""
    registered = dict(student_erasure._linked_data)

    def _make(student_id: int, owner) -> None:
        _create_referencing_table(test_db, "ex410_linked")
        test_db.execute(
            text("INSERT INTO ex410_linked VALUES (:id)"), {"id": student_id}
        )
        test_db.commit()
        student_erasure.register_linked_data("ex410_linked", owner)

    yield _make
    student_erasure._linked_data.clear()
    student_erasure._linked_data.update(registered)


class _Owner:
    """Deletes its rows and commits, unless told to fail."""

    def __init__(self, error: Exception | None = None, busy: bool = False):
        self.error, self.busy = error, busy

    def counts(self, db, student_id):
        rows = db.execute(
            text('SELECT count(*) FROM ex410_linked WHERE "Studi Id" = :id'),
            {"id": student_id},
        ).scalar_one()
        return {"assessments": rows, "documents": 4 * rows}

    def is_busy(self, db, student_id):
        return self.busy

    def erase(self, db, student_id):
        if self.error:
            raise self.error
        db.execute(
            text('DELETE FROM ex410_linked WHERE "Studi Id" = :id'), {"id": student_id}
        )
        db.commit()


def _entries(db: Session, user: User) -> list[AuditLog]:
    db.rollback()
    return (
        db.query(AuditLog)
        .filter_by(user_id=user.id, action=AuditService.ACTION_ERASE_STUDENT)
        .order_by(AuditLog.id)
        .all()
    )


def _erase(client, student_id: int, **changes):
    return client.post(f"{URL}/{student_id}/erasure", json={**BODY, **changes})


def test_everything_of_the_student_is_gone(test_db: Session, setup, log_output):  # noqa: F811
    inst, user, client = setup
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    _import(test_db, exam, OLD)
    _import(test_db, exam, "ex410.andere@example.org")
    student_id = (
        test_db.query(Student)
        .filter_by(external_id=OLD, institution_id=inst.id)
        .one()
        .id
    )
    test_db.execute(
        text("UPDATE students SET display_name = :n WHERE id = :i"),
        {"n": NAME, "i": student_id},
    )
    cls = StudentClass(institution_id=inst.id, name="EX410")
    push = MoodleFeedbackPushJob(
        institution_id=inst.id,
        exam_id=exam.id,
        error_log=[{"external_id": OLD, "status": "error", "errors": []}],
    )
    push.status = "failed"
    test_db.add_all([cls, push])
    test_db.flush()
    test_db.add(StudentClassMembership(student_id=student_id, class_id=cls.id))
    test_db.commit()

    models = (Submission, Attempt, AttemptAnswer, Grade)
    before = [test_db.query(m).count() for m in models]
    assert before[0] == 2 and all(before)

    preview = client.get(f"{URL}/{student_id}/erasure")
    assert preview.json() == {
        "id": student_id,
        "external_id": OLD,
        "display_name": NAME,
        "results": 1,
        "classes": 1,
        "assessments": 0,
        "documents": 0,
    }
    log_output.clear()
    resp = _erase(client, student_id)

    assert (resp.status_code, resp.content) == (204, b""), resp.text
    assert _stored(test_db, student_id) is None
    # The other student keeps everything.
    assert [test_db.query(m).count() for m in models] == [n // 2 for n in before]
    assert test_db.query(StudentClassMembership).filter_by(class_id=cls.id).count() == 0
    test_db.expire_all()
    assert push.error_log[0]["external_id"] is None

    (entry,) = _entries(test_db, user)
    assert (entry.status, entry.resource_id) == ("success", str(student_id))
    assert json.loads(entry.additional_data) == {
        "results": 1,
        "classes": 1,
        "retention_confirmed": True,
    }
    assert category_for_action(entry.action) == "business"
    values = " ".join(str(getattr(entry, c.key)) for c in AuditLog.__table__.columns)
    for secret in (OLD, NAME):
        assert secret not in values + "\n".join(log_output)


@pytest.mark.parametrize("age", [None, session_service.REAUTH_MAX_AGE * 2])
def test_old_login_is_refused_and_audited(test_db: Session, setup, age):
    inst, user, client = setup
    student_id = _student(test_db, inst)
    client.cookies.clear()
    if age:
        _login(test_db, user, client, age)

    resp = _erase(client, student_id)

    assert resp.status_code == 403
    assert resp.json()["error_code"] == "auth_reauth_required"
    assert _stored(test_db, student_id) == (OLD, NAME)
    assert [e.status for e in _entries(test_db, user)] == ["failure"]


@pytest.mark.parametrize("identifier", [OLD.lower(), "x"])
def test_wrong_identifier(test_db: Session, setup, identifier):
    inst, user, client = setup
    student_id = _student(test_db, inst)
    resp = _erase(client, student_id, external_id=identifier)
    assert resp.status_code == 400
    assert resp.json()["error_code"] == "students_erasure_mismatch"
    assert _stored(test_db, student_id) == (OLD, NAME)
    assert [e.status for e in _entries(test_db, user)] == ["failure"]


def test_retention_must_be_confirmed(test_db: Session, setup):
    inst, _, client = setup
    student_id = _student(test_db, inst)
    assert _erase(client, student_id, retention_confirmed=False).status_code == 422
    resp = client.post(f"{URL}/{student_id}/erasure", json={"external_id": OLD})
    assert resp.status_code == 422
    assert _stored(test_db, student_id) == (OLD, NAME)


def test_other_institution_is_not_found(test_db: Session, setup):
    _, _, client = setup
    student_id = _student(test_db, _institution(test_db, "ex410-b"))
    for resp in (client.get(f"{URL}/{student_id}/erasure"), _erase(client, student_id)):
        assert resp.status_code == 404
    found = client.get(f"{URL}/erasure-candidates", params={"search": "ex408"})
    assert found.json() == []
    assert _stored(test_db, student_id) == (OLD, NAME)


def test_not_while_impersonating(test_db: Session, setup, monkeypatch):
    inst, _, client = setup
    student_id = _student(test_db, inst)
    monkeypatch.setattr("utils.auth_utils.get_impersonation_context", object)
    resp = _erase(client, student_id)
    assert resp.status_code == 403
    assert resp.json()["error_code"] == "impersonation_action_locked"
    assert _stored(test_db, student_id) == (OLD, NAME)


# -- who may -----------------------------------------------------------------


def _all_requests(client, student_id):
    return [
        client.get(f"{URL}/erasure-candidates", params={"search": "ex408"}),
        client.get(f"{URL}/{student_id}/erasure"),
        _erase(client, student_id),
    ]


def test_owner_of_a_personal_institution_may_erase(test_db: Session, client_for):  # noqa: F811
    inst = _institution(test_db, "ex410-personal")
    user = _user(test_db, inst, "create_questions")
    client = client_for(test_db, user)
    _login(test_db, user, client)
    student_id = _student(test_db, inst)

    # Nothing else is open to them.
    assert client.get(URL).status_code == 403
    assert client.delete(f"{URL}/{student_id}").status_code == 403

    responses = _all_requests(client, student_id)
    assert [r.status_code for r in responses] == [200, 200, 204]
    assert responses[0].json() == [
        {"id": student_id, "external_id": OLD, "display_name": NAME}
    ]


@pytest.mark.parametrize("slug", ["ex410-schule", "ex410-personal"])
def test_without_permission(test_db: Session, client_for, slug):  # noqa: F811
    """A second user makes it unclear who the owner is."""
    inst = _institution(test_db, slug)
    user = _user(test_db, inst, "create_questions")
    if inst.is_personal:
        _user(test_db, inst, "review_questions")
    client = client_for(test_db, user)
    _login(test_db, user, client)
    student_id = _student(test_db, inst)
    assert [r.status_code for r in _all_requests(client, student_id)] == [403] * 3
    assert _stored(test_db, student_id) == (OLD, NAME)


def test_deleted_user_does_not_count_as_second_user(
    test_db: Session,
    client_for,  # noqa: F811
):
    inst = _institution(test_db, "ex410-personal")
    user = _user(test_db, inst, "create_questions")
    _user(test_db, inst, "review_questions").deleted_at = datetime.now(UTC)
    test_db.commit()
    client = client_for(test_db, user)
    resp = client.get(f"{URL}/erasure-candidates", params={"search": "x"})
    assert resp.status_code == 200


def test_failed_search_does_not_log_the_name(
    test_db: Session,
    setup,
    log_output,  # noqa: F811
    monkeypatch,
):
    _, _, client = setup
    # A column that does not exist: the message contains the parameters.
    monkeypatch.setattr(
        "api.students.or_", lambda *c: text("missing_column = :n").bindparams(n=NAME)
    )
    resp = client.get(f"{URL}/erasure-candidates", params={"search": NAME})
    assert resp.status_code == 500
    assert resp.json()["error_code"] == "students_list_failed"
    assert log_output and NAME not in "\n".join(log_output)


# -- jobs --------------------------------------------------------------------


@pytest.mark.parametrize("job", ["import", "regrade", "push"])
def test_running_jobs_block(test_db: Session, setup, job):
    inst, _, client = setup
    student_id = _student(test_db, inst)
    exam, question, _ = _setup_exam_with_two_questions(test_db, inst.id)
    if job == "import":
        row = ImportJob(
            institution_id=inst.id,
            exam_id=exam.id,
            driver_name="moodle_json",
            status="queued",
        )
    elif job == "regrade":
        row = RegradeJob(
            institution_id=inst.id, exam_id=exam.id, exam_question_id=question.id
        )
    else:
        row = MoodleFeedbackPushJob(institution_id=inst.id, exam_id=exam.id)
    test_db.add(row)
    test_db.commit()

    if job != "import":
        # Without a result in this exam the job does not concern the student.
        other = _student(test_db, inst, "ex410.andere@example.org")
        assert _erase(client, other, external_id="ex410.andere@example.org").is_success
        test_db.add(Submission(exam_id=exam.id, student_id=student_id))
        test_db.commit()

    resp = _erase(client, student_id)
    assert resp.status_code == 409
    assert resp.json()["error_code"] == "students_erasure_job_running"
    assert _stored(test_db, student_id) == (OLD, NAME)


def test_import_of_another_institution_does_not_block(test_db: Session, setup):
    inst, _, client = setup
    student_id = _student(test_db, inst)
    other = _institution(test_db, "ex410-b")
    exam, _, _ = _setup_exam_with_two_questions(test_db, other.id)
    test_db.add(
        ImportJob(institution_id=other.id, exam_id=exam.id, driver_name="moodle_json")
    )
    test_db.commit()
    assert _erase(client, student_id).status_code == 204


# -- data of other tiers -----------------------------------------------------


def test_unknown_table_stops_before_anything_is_deleted(
    test_db: Session,
    setup,
    log_output,  # noqa: F811
):
    inst, _, client = setup
    student_id = _student(test_db, inst)
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    test_db.add(Submission(exam_id=exam.id, student_id=student_id))
    _create_referencing_table(test_db, "ex410_unknown")
    test_db.execute(text("INSERT INTO ex410_unknown VALUES (:id)"), {"id": student_id})
    test_db.commit()

    for resp in (client.get(f"{URL}/{student_id}/erasure"), _erase(client, student_id)):
        assert resp.status_code == 409
        assert resp.json()["error_code"] == "students_delete_blocked_other"
    assert any("ex410_unknown" in line for line in log_output)
    test_db.rollback()
    assert test_db.query(Submission).filter_by(student_id=student_id).count() == 1


def test_registered_owner_deletes_first(test_db: Session, setup, linked_table):
    inst, user, client = setup
    student_id = _student(test_db, inst)
    linked_table(student_id, _Owner())
    preview = client.get(f"{URL}/{student_id}/erasure").json()
    assert (preview["assessments"], preview["documents"]) == (1, 4)
    assert _erase(client, student_id).status_code == 204
    assert _stored(test_db, student_id) is None
    (entry,) = _entries(test_db, user)
    assert json.loads(entry.additional_data)["documents"] == 4


@pytest.mark.parametrize(
    ("error", "busy", "status", "code"),
    [
        (LinkedDataNotErased, False, 500, "students_erasure_failed"),
        (JobRunning, False, 409, "students_erasure_job_running"),
        (None, True, 409, "students_erasure_job_running"),
        (RuntimeError, False, 500, "students_erasure_failed"),
    ],
)
def test_after_a_failure_the_erasure_can_be_repeated(
    test_db: Session, setup, linked_table, error, busy, status, code
):
    inst, user, client = setup
    student_id = _student(test_db, inst)
    owner = _Owner(error(OLD) if error else None, busy)
    linked_table(student_id, owner)

    resp = _erase(client, student_id)
    assert (resp.status_code, resp.json()["error_code"]) == (status, code)
    assert _stored(test_db, student_id) == (OLD, NAME)

    owner.error, owner.busy = None, False
    assert _erase(client, student_id).status_code == 204
    failure, success = _entries(test_db, user)
    assert (failure.status, success.status) == ("failure", "success")
    assert OLD not in f"{failure.error_message}{failure.additional_data}"


@pytest.mark.parametrize("cause", ["import", "audit"])
def test_partial_erasure_is_reported_and_audited(
    test_db: Session, setup, linked_table, monkeypatch, cause
):
    """The owner's data is gone, then an import starts or the audit fails."""
    inst, user, client = setup
    student_id = _student(test_db, inst)
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    exam_id = exam.id
    real_log = AuditService.log_action

    class _Stopped(_Owner):
        def erase(self, db, sid):
            super().erase(db, sid)
            if cause == "import":
                db.add(
                    ImportJob(
                        institution_id=inst.id,
                        exam_id=exam_id,
                        driver_name="moodle_json",
                    )
                )
                db.commit()

    def _log(db, **fields):
        if cause == "audit" and fields.get("status") is None:
            db.rollback()
            return None
        return real_log(db=db, **fields)

    monkeypatch.setattr(AuditService, "log_action", staticmethod(_log))
    linked_table(student_id, _Stopped())
    resp = _erase(client, student_id)

    # Not "job running": that would hide that data is gone.
    assert resp.status_code == 500
    assert resp.json()["error_code"] == "students_erasure_failed"
    assert _stored(test_db, student_id) == (OLD, NAME)
    (entry,) = _entries(test_db, user)
    assert entry.status == "failure"
    assert entry.error_message == {"import": "JobRunning", "audit": "NotAudited"}[cause]
    assert json.loads(entry.additional_data) == {
        "assessments": 1,
        "documents": 4,
        "partial": True,
    }


def test_row_added_while_files_are_deleted_is_not_cascaded(
    test_db: Session, setup, linked_table
):
    inst, _, client = setup
    student_id = _student(test_db, inst)

    class _Racing(_Owner):
        def erase(self, db, sid):
            super().erase(db, sid)
            db.execute(text("INSERT INTO ex410_linked VALUES (:id)"), {"id": sid})
            db.commit()

    linked_table(student_id, _Racing())
    assert _erase(client, student_id).status_code == 409
    assert _stored(test_db, student_id) == (OLD, NAME)


def test_audit_failure(test_db: Session, setup, monkeypatch):
    """Without the audit entry nothing is deleted."""
    inst, _, client = setup
    student_id = _student(test_db, inst)

    def _failing(db, **_kwargs):
        db.rollback()  # contract of log_action on failure
        return None

    monkeypatch.setattr(AuditService, "log_action", staticmethod(_failing))
    resp = _erase(client, student_id)
    assert resp.status_code == 500
    assert resp.json()["error_code"] == "students_erasure_failed"
    assert _stored(test_db, student_id) == (OLD, NAME)


def test_running_import_transaction_is_reported(
    test_engine,
    client_for,  # noqa: F811
):
    """The import holds the student; the request gives up instead of waiting."""
    assert not pyinspect.iscoroutinefunction(erase_student)
    with Session(test_engine) as db:
        inst = _institution(db, "ex410-lock")
        user = _user(db, inst, "students:manage")
        ids = inst.id, user.id, user.roles[0].id
        exam = Exam(title="EX410", institution_id=inst.id, created_by=user.id)
        db.add(exam)
        db.commit()
        exam_id, student_id = exam.id, _student(db, inst)
    try:
        with Session(test_engine) as importing, Session(test_engine) as db:
            user = db.get(User, ids[1])
            client = client_for(db, user)
            _login(db, user, client)
            student_erasure._lock_and_check(db, ids[0], student_id, OLD)
            with pytest.raises(OperationalError):
                importing.execute(
                    text("SELECT id FROM students WHERE id = :id FOR KEY SHARE NOWAIT"),
                    {"id": student_id},
                )
            importing.rollback()
            db.rollback()
            importing.add(Submission(exam_id=exam_id, student_id=student_id))
            importing.flush()
            resp = _erase(client, student_id)
            assert (resp.status_code, resp.json()["error_code"]) == (
                409,
                "students_busy",
            )
            importing.commit()
            assert _erase(client, student_id).status_code == 204
    finally:
        with Session(test_engine) as db:
            db.query(Submission).filter_by(exam_id=exam_id).delete()
            db.query(Exam).filter_by(id=exam_id).delete()
            db.commit()
        _remove(test_engine, *ids)
