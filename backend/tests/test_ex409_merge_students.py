"""Merging two entries of the same person (EXAMCRAFT-409)."""

from __future__ import annotations

import inspect as pyinspect
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from api.students import merge_students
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
from services import student_erasure
from services.audit_service import AuditService, category_for_action
from services.grading_service import GradingService
from services.import_drivers.moodle_json_driver import MoodleJsonDriver
from tests.test_ex473_reimport_after_purge import _attempts, _purge
from tests.test_ex473_reimport_after_purge import _import as _import_untimed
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
    NEW,
    OLD,
    _create_referencing_table,
    _import,
    _stored,
    _student,
    log_output,
    setup,
)

OTHER_NAME = "Ex409 Mädchenname"


def _merge(client, student_id: int, duplicate_id: int, **changes):
    name, duplicate_name = (
        client.get(f"{URL}/{i}").json().get("display_name")
        for i in (student_id, duplicate_id)
    )
    body = {
        "duplicate_id": duplicate_id,
        "display_name": name,
        "duplicate_display_name": duplicate_name,
        "external_id": NEW,
        "duplicate_external_id": OLD,
        **changes,
    }
    return client.post(f"{URL}/{student_id}/merge", json=body)


def _preview(client, student_id: int, duplicate_id: int):
    return client.get(
        f"{URL}/{student_id}/merge", params={"duplicate_id": duplicate_id}
    )


def _error(resp) -> tuple[int, str]:
    return resp.status_code, resp.json()["error_code"]


def _id_of(db: Session, inst, identifier: str) -> int:
    return (
        db.query(Student.id)
        .filter_by(institution_id=inst.id, external_id=identifier)
        .scalar()
    )


def _former(db: Session, student_id: int) -> list[str] | None:
    db.rollback()
    return db.query(Student.former_identifiers).filter_by(id=student_id).scalar()


@pytest.fixture
def pair(test_db: Session, setup):  # noqa: F811
    """The entry to keep (NEW) and its duplicate (OLD), without results."""
    inst, _, client = setup
    keep = _student(test_db, inst, NEW, NAME)
    return client, keep, _student(test_db, inst, OLD, OTHER_NAME)


def test_everything_moves_unchanged(test_db: Session, setup, log_output):  # noqa: F811
    inst, user, client = setup
    exam_a, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    exam_b, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    _import(test_db, exam_a, NEW)
    _import(test_db, exam_b, OLD)
    keep, duplicate = _id_of(test_db, inst, NEW), _id_of(test_db, inst, OLD)
    test_db.query(Student).filter_by(id=keep).update(
        {"display_name": NAME, "former_identifiers": ["Ex409 Ledig Name"]}
    )
    test_db.query(Student).filter_by(id=duplicate).update(
        {"display_name": OTHER_NAME, "former_identifiers": ["Ex409 Ganz Früher"]}
    )
    both, only_duplicate = (
        StudentClass(institution_id=inst.id, name=f"EX409-{n}") for n in "ab"
    )
    push = MoodleFeedbackPushJob(
        institution_id=inst.id,
        exam_id=exam_b.id,
        status="failed",
        error_log=[{"external_id": OLD, "status": "error", "errors": []}],
    )
    # Not involved: must keep what it has.
    other_inst = _institution(test_db, "ex409-other")
    stranger = _student(test_db, other_inst)
    other_exam, _, _ = _setup_exam_with_two_questions(test_db, other_inst.id)
    other_class = StudentClass(institution_id=other_inst.id, name="EX409-c")
    test_db.add_all([both, only_duplicate, push, other_class])
    test_db.add(Submission(exam_id=other_exam.id, student_id=stranger))
    test_db.flush()
    test_db.add_all(
        StudentClassMembership(student_id=s, class_id=c)
        for s, c in (
            (keep, both.id),
            (duplicate, both.id),
            (duplicate, only_duplicate.id),
            (stranger, other_class.id),
        )
    )
    test_db.commit()

    def _results():
        test_db.rollback()
        submissions = test_db.execute(
            text(
                "SELECT id, exam_id, graded_attempt_id, total_points_awarded,"
                " total_points_max, percentage, grade_status, updated_at"
                " FROM submissions ORDER BY id"
            )
        ).all()
        grades = test_db.execute(text("SELECT * FROM grades ORDER BY id")).all()
        return submissions, grades

    before = _results()
    assert len(before[0]) == 3 and before[1]

    assert _preview(client, keep, duplicate).json() == {
        "student": {"id": keep, "external_id": NEW, "display_name": NAME},
        "duplicate": {
            "id": duplicate,
            "external_id": OLD,
            "display_name": OTHER_NAME,
        },
        "results": 1,
        "classes": 2,
        "assessments": 0,
        "documents": 0,
        "shared_exams": [],
        "blocked_by_deleted_answers": False,
    }
    log_output.clear()
    resp = _merge(client, keep, duplicate)

    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "id": keep,
        "external_id": NEW,
        "display_name": NAME,
        "classes": [
            {"class_id": both.id, "class_name": "EX409-a"},
            {"class_id": only_duplicate.id, "class_name": "EX409-b"},
        ],
    }
    assert _stored(test_db, duplicate) is None
    assert _stored(test_db, keep) == (NEW, NAME)
    assert _results() == before
    owners = test_db.query(Submission.exam_id, Submission.student_id).all()
    assert {tuple(row) for row in owners} == {
        (exam_a.id, keep),
        (exam_b.id, keep),
        (other_exam.id, stranger),
    }
    assert test_db.query(StudentClassMembership.class_id).filter_by(
        student_id=stranger
    ).all() == [(other_class.id,)]
    assert _former(test_db, keep) == [
        "Ex409 Ledig Name",
        "Ex409 Ganz Früher",
        OTHER_NAME,
    ]
    test_db.expire_all()
    assert push.error_log[0]["external_id"] is None

    (entry,) = test_db.query(AuditLog).filter_by(
        user_id=user.id, action=AuditService.ACTION_MERGE_STUDENTS
    )
    assert (entry.status, entry.resource_id) == ("success", str(keep))
    assert json.loads(entry.additional_data) == {
        "removed_student_id": duplicate,
        "results": 1,
        "classes": 2,
    }
    assert category_for_action(entry.action) == "business"
    values = " ".join(str(getattr(entry, c.key)) for c in AuditLog.__table__.columns)
    for secret in (OLD, NEW, NAME, OTHER_NAME):
        assert secret not in values + "\n".join(log_output)


@pytest.mark.parametrize("timed", [True, False])
def test_reimport_with_the_remaining_identifier_adds_nothing(
    test_db: Session,
    setup,  # noqa: F811
    timed,
):
    inst, _, client = setup
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    keep = _student(test_db, inst, NEW)

    def _run(identifier: str) -> None:
        if timed:
            _import(test_db, exam, identifier)
        else:
            _import_untimed(test_db, exam, (identifier, "Bern"), (identifier, "Zug"))

    _run(OLD)
    keys = {k for (k,) in test_db.query(Attempt.source_attempt_id)}
    assert _merge(client, keep, _id_of(test_db, inst, OLD)).status_code == 200
    _run(NEW)

    stored = {k for (k,) in test_db.query(Attempt.source_attempt_id)}
    assert len(stored) == len(keys)
    # Recognised by the key, not merely stopped by a taken attempt number.
    assert not stored & keys
    job = test_db.query(ImportJob).order_by(ImportJob.id.desc()).first()
    assert job.source_metadata["attempts_skipped_idempotent"] == len(keys)


@pytest.mark.parametrize("purged", [NEW, OLD])
def test_row_with_deleted_answers_remains(test_db: Session, setup, purged):  # noqa: F811
    """Its attempts are known by the id of the row only (EXAMCRAFT-473)."""
    inst, user, client = setup
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    _import_untimed(test_db, exam, (purged, "Bern"), (purged, "Zug"))
    _purge(test_db, exam)
    other = _student(test_db, inst, OLD if purged == NEW else NEW, NAME)
    later, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    _import(test_db, later, OLD if purged == NEW else NEW)
    keep, duplicate = _id_of(test_db, inst, NEW), _id_of(test_db, inst, OLD)
    with_purged = keep if purged == NEW else duplicate
    klass = StudentClass(institution_id=inst.id, name="EX409-d")
    test_db.add(klass)
    test_db.flush()
    test_db.add(StudentClassMembership(student_id=other, class_id=klass.id))
    test_db.commit()

    resp = _merge(client, keep, duplicate)

    assert resp.status_code == 200, resp.text
    assert (resp.json()["id"], resp.json()["external_id"]) == (with_purged, NEW)
    assert _stored(test_db, other) is None
    assert _stored(test_db, with_purged) == (NEW, NAME)
    assert resp.json()["display_name"] == NAME
    assert [c["class_id"] for c in resp.json()["classes"]] == [klass.id]
    (entry,) = test_db.query(AuditLog).filter_by(user_id=user.id)
    assert entry.resource_id == str(with_purged)
    # The counts are those of the removed row.
    assert json.loads(entry.additional_data) == {
        "removed_student_id": other,
        "results": 1,
        "classes": 1,
    }
    assert test_db.query(Submission).filter_by(student_id=with_purged).count() == 2
    # In another order: the attempt number does not stop a duplicate here.
    _import_untimed(test_db, exam, (NEW, "Zug"), (NEW, "Bern"), (NEW, "Chur"))
    assert _attempts(test_db, exam) == [(NEW, None), (NEW, None), (NEW, "Chur")]
    _import(test_db, later, NEW)
    assert len(_attempts(test_db, later)) == 1


def test_key_with_start_time_follows_after_deleted_answers(
    test_db: Session,
    setup,  # noqa: F811
):
    """Checked on the key: a re-import is also stopped by the attempt number."""
    inst, _, client = setup
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    _import(test_db, exam, OLD)
    # Otherwise the hand-in is still within the retention period.
    test_db.query(Attempt).update({Attempt.submitted_at: None})
    _purge(test_db, exam)
    keep = _student(test_db, inst, NEW)
    assert _merge(client, keep, _id_of(test_db, inst, OLD)).json()["id"] == keep
    test_db.expire_all()
    attempt = test_db.query(Attempt).one()
    assert attempt.answers_purged_at is not None
    assert attempt.source_attempt_id == MoodleJsonDriver._compose_source_attempt_id(
        NEW, datetime(2026, 5, 15, 9, tzinfo=UTC), 1, []
    )


def test_deleted_answers_on_both_sides_are_refused(test_db: Session, setup):  # noqa: F811
    inst, _, client = setup
    for identifier in (NEW, OLD):
        exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
        _import_untimed(test_db, exam, (identifier, "Bern"))
        _purge(test_db, exam)
    keep, duplicate = _id_of(test_db, inst, NEW), _id_of(test_db, inst, OLD)

    assert _preview(client, keep, duplicate).json()["blocked_by_deleted_answers"]
    assert _error(_merge(client, keep, duplicate)) == (
        409,
        "students_merge_deleted_answers",
    )
    assert _stored(test_db, duplicate) is not None


def test_keys_from_the_moodle_api_do_not_matter(test_db: Session, setup):  # noqa: F811
    """They are Moodle's own numbers, also after the answers are deleted."""
    inst, _, client = setup
    ids = _student(test_db, inst, NEW), _student(test_db, inst, OLD)
    for student_id, key in zip(ids, ("4711", "4712"), strict=True):
        exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
        submission = Submission(exam_id=exam.id, student_id=student_id)
        test_db.add(submission)
        test_db.flush()
        test_db.add(
            Attempt(
                submission_id=submission.id,
                institution_id=inst.id,
                attempt_number=1,
                source="moodle_api",
                source_attempt_id=key,
                answers_purged_at=datetime.now(UTC),
            )
        )
    test_db.commit()
    assert not _preview(client, *ids).json()["blocked_by_deleted_answers"]
    resp = _merge(client, *ids)
    assert (resp.status_code, resp.json()["id"]) == (200, ids[0])
    keys = test_db.query(Attempt.source_attempt_id).order_by(Attempt.id)
    assert keys.all() == [("4711",), ("4712",)]


def test_results_in_the_same_exam_are_refused(test_db: Session, setup):  # noqa: F811
    inst, _, client = setup
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    _import(test_db, exam, NEW)
    _import(test_db, exam, OLD)
    keep, duplicate = _id_of(test_db, inst, NEW), _id_of(test_db, inst, OLD)
    title = exam.title

    assert _preview(client, keep, duplicate).json()["shared_exams"] == [title]
    resp = _merge(client, keep, duplicate)
    assert _error(resp) == (409, "students_merge_shared_exams")
    assert resp.json()["error_params"] == {"count": 1}
    test_db.rollback()
    assert test_db.query(Submission.student_id).order_by(Submission.id).all() == [
        (keep,),
        (duplicate,),
    ]


# -- names -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "mistaken", "expected_name", "expected_former"),
    [
        (NAME, [], NAME, [OTHER_NAME]),
        (NAME, [OTHER_NAME], NAME, None),
        (None, [], OTHER_NAME, None),
        (None, [OTHER_NAME], None, None),
        (OTHER_NAME, [], OTHER_NAME, None),
    ],
)
def test_name(
    test_db: Session,
    setup,  # noqa: F811
    name,
    mistaken,
    expected_name,
    expected_former,
):
    inst, _, client = setup
    keep = _student(test_db, inst, NEW, name)
    duplicate = _student(test_db, inst, OLD, OTHER_NAME)
    resp = _merge(client, keep, duplicate, mistaken_values=mistaken)
    assert resp.status_code == 200, resp.text
    assert resp.json()["display_name"] == expected_name
    assert _stored(test_db, keep) == (NEW, expected_name)
    assert _former(test_db, keep) == expected_former


def test_mistaken_name_is_removed_from_the_attempts(
    test_db: Session,
    setup,  # noqa: F811
):
    inst, _, client = setup
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    _import(test_db, exam, OLD)
    key = "examcraft_former_identifiers"
    test_db.query(Attempt).update({Attempt.raw_payload: {key: [OTHER_NAME, "Ex Zwei"]}})
    keep, duplicate = _student(test_db, inst, NEW), _id_of(test_db, inst, OLD)
    resp = _merge(client, keep, duplicate, mistaken_values=[OTHER_NAME])
    assert resp.status_code == 200, resp.text
    test_db.expire_all()
    assert test_db.query(Attempt.raw_payload).scalar() == {key: ["Ex Zwei"]}


@pytest.mark.parametrize("mistaken", [False, True])
def test_removed_identifier_is_kept_if_redaction_needs_it(
    test_db: Session,
    setup,  # noqa: F811
    mistaken,
):
    """Unlike an ordinary e-mail address, which the general rule removes."""
    inst, _, client = setup
    identifier = "person@intranet"
    keep = _student(test_db, inst, NEW, NAME)
    resp = _merge(
        client,
        keep,
        _student(test_db, inst, identifier, NAME),
        duplicate_external_id=identifier,
        mistaken_values=[identifier] if mistaken else [],
    )
    assert resp.status_code == 200, resp.text
    assert _former(test_db, keep) == (None if mistaken else [identifier])


def test_grading_finds_the_name_after_a_merge(test_db: Session, setup):  # noqa: F811
    """A regrade may have read the submission before it moved."""
    inst, _, client = setup
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    _import(test_db, exam, OLD)
    keep, duplicate = _student(test_db, inst, NEW, NAME), _id_of(test_db, inst, OLD)
    assert _merge(client, keep, duplicate).status_code == 200
    answer = test_db.query(AttemptAnswer).first()
    set_committed_value(answer, "given_answer", f"Ich, {NAME}, meine")
    set_committed_value(answer.attempt.submission, "student_id", duplicate)
    meta = SimpleNamespace(
        question_text="",
        correct_answer="",
        points=1,
        explanation=None,
        difficulty=None,
        bloom_level=None,
    )
    sent = GradingService._open_ended_inputs(meta, answer)["given_answer"]
    assert sent.startswith("Ich") and NAME not in sent


# -- refused requests --------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "shown"),
    [
        ("external_id", "x"),
        ("duplicate_external_id", "x"),
        ("display_name", None),
        ("duplicate_display_name", "x"),
    ],
)
def test_entry_changed_since_it_was_shown(test_db: Session, pair, field, shown):
    client, keep, duplicate = pair
    resp = _merge(client, keep, duplicate, **{field: shown})
    assert _error(resp) == (409, "students_merge_changed")
    assert _stored(test_db, duplicate) == (OLD, OTHER_NAME)


def test_same_entry(pair):
    client, keep, _ = pair
    for resp in (_preview(client, keep, keep), _merge(client, keep, keep)):
        assert _error(resp) == (400, "students_merge_same_entry")


def test_other_institution_is_not_found(test_db: Session, pair):
    client, keep, _ = pair
    foreign = _student(test_db, _institution(test_db, "ex409-b"))
    for ids in ((keep, foreign), (foreign, keep)):
        for resp in (_preview(client, *ids), _merge(client, *ids)):
            assert _error(resp) == (404, "students_not_found")
    assert _stored(test_db, foreign) == (OLD, NAME)


def test_without_permission(test_db: Session, client_for):  # noqa: F811
    inst = _institution(test_db, "ex409-personal")
    client = client_for(test_db, _user(test_db, inst, "portfolio_assessments:manage"))
    ids = _student(test_db, inst, NEW), _student(test_db, inst, OLD)
    assert _preview(client, *ids).status_code == 403
    assert _merge(client, *ids).status_code == 403
    assert _stored(test_db, ids[1]) == (OLD, NAME)


def test_not_while_impersonating(test_db: Session, pair, monkeypatch):
    client, keep, duplicate = pair
    monkeypatch.setattr("utils.auth_utils.get_impersonation_context", object)
    resp = _merge(client, keep, duplicate)
    assert _error(resp) == (403, "impersonation_action_locked")
    assert _stored(test_db, duplicate) == (OLD, OTHER_NAME)


@pytest.mark.parametrize("job", ["import", "regrade", "push"])
@pytest.mark.parametrize("concerned", [0, 1])
def test_running_jobs_block(
    test_db: Session,
    setup,  # noqa: F811
    pair,
    job,
    concerned,
):
    inst = setup[0]
    client, *ids = pair
    exam, question, _ = _setup_exam_with_two_questions(test_db, inst.id)
    fields = {"institution_id": inst.id, "exam_id": exam.id}
    row = {
        "import": lambda: ImportJob(driver_name="moodle_json", **fields),
        "regrade": lambda: RegradeJob(exam_question_id=question.id, **fields),
        "push": lambda: MoodleFeedbackPushJob(**fields),
    }[job]()
    test_db.add_all([row, Submission(exam_id=exam.id, student_id=ids[concerned])])
    test_db.commit()
    assert _error(_merge(client, *ids)) == (409, "students_merge_job_running")
    assert _stored(test_db, ids[1]) == (OLD, OTHER_NAME)


# -- data of other tiers -----------------------------------------------------


@pytest.fixture
def linked_table(test_db: Session):
    """Rows of both entries in a table of another tier."""
    registered = dict(student_erasure._linked_data)

    def _make(*student_ids: int) -> None:
        _create_referencing_table(test_db, "ex409_linked")
        for i in student_ids:
            test_db.execute(text("INSERT INTO ex409_linked VALUES (:id)"), {"id": i})
        test_db.commit()

    yield _make
    student_erasure._linked_data.clear()
    student_erasure._linked_data.update(registered)


class _Owner:
    def __init__(self, moves: bool = True):
        self.moves = moves

    def counts(self, db, student_id):
        return {"assessments": 1, "documents": 4}

    def is_busy(self, db, student_id):
        return False

    def reassign(self, db, from_id, to_id):
        if self.moves:
            db.execute(
                text('UPDATE ex409_linked SET "Studi Id" = :b WHERE "Studi Id" = :a'),
                {"a": from_id, "b": to_id},
            )


def _linked(db: Session) -> list[int]:
    db.rollback()
    return sorted(db.scalars(text('SELECT "Studi Id" FROM ex409_linked')))


def test_registered_owner_moves_the_rows(test_db: Session, pair, linked_table):
    client, keep, duplicate = pair
    linked_table(keep, duplicate)
    student_erasure.register_linked_data("ex409_linked", _Owner())
    preview = _preview(client, keep, duplicate).json()
    assert (preview["assessments"], preview["documents"]) == (1, 4)
    assert _merge(client, keep, duplicate).status_code == 200
    assert _linked(test_db) == [keep, keep]


def test_row_left_behind_stops_the_merge(
    test_db: Session,
    pair,
    linked_table,
    log_output,  # noqa: F811
):
    """Otherwise it would be deleted by cascade."""
    client, keep, duplicate = pair
    linked_table(duplicate)
    student_erasure.register_linked_data("ex409_linked", _Owner(moves=False))
    log_output.clear()
    assert _error(_merge(client, keep, duplicate)) == (500, "students_merge_failed")
    assert "{'ex409_linked': 1}" in "\n".join(log_output)
    assert _stored(test_db, duplicate) == (OLD, OTHER_NAME)
    assert _linked(test_db) == [duplicate]


@pytest.mark.parametrize("erased", [0, 1])
def test_no_merge_while_an_erasure_deletes_files(
    test_db: Session,
    setup,  # noqa: F811
    pair,
    linked_table,
    erased,
):
    """Results would escape the erasure, or others be erased unasked."""
    client, *ids = pair
    institution_id = setup[0].id
    linked_table(ids[erased])
    answers = []

    class _Erasing(_Owner):
        def erase(self, db, student_id):
            db.execute(text("DELETE FROM ex409_linked"))
            db.commit()  # releases the lock on the student
            answers.append(_error(_merge(client, *ids)))

    student_erasure.register_linked_data("ex409_linked", _Erasing())
    student_erasure.erase_student(
        test_db,
        institution_id=institution_id,
        student_id=ids[erased],
        external_id=(NEW, OLD)[erased],
        on_erased=lambda _counts: None,
    )
    assert answers == [(409, "students_merge_job_running")]
    assert _stored(test_db, ids[erased]) is None
    assert _stored(test_db, ids[1 - erased]) is not None


def _cut_lock_connection(db: Session) -> None:
    """The one that keeps merges away during an erasure."""
    assert db.scalars(
        text(
            "SELECT pg_terminate_backend(pid) FROM pg_locks"
            " WHERE locktype = 'advisory' AND classid = 409"
        )
    ).all() == [True]


@pytest.mark.parametrize("late", [False, True])
def test_lost_lock_connection(
    test_db: Session,
    setup,  # noqa: F811
    pair,
    linked_table,
    late,
):
    """Stops the erasure; once it is being committed, it no longer matters."""
    _, _, duplicate = pair
    institution_id = setup[0].id
    linked_table(duplicate)

    class _Erasing(_Owner):
        def erase(self, db, student_id):
            db.execute(text("DELETE FROM ex409_linked"))
            db.commit()
            if not late:
                _cut_lock_connection(db)

    student_erasure.register_linked_data("ex409_linked", _Erasing())

    def _erase():
        student_erasure.erase_student(
            test_db,
            institution_id=institution_id,
            student_id=duplicate,
            external_id=OLD,
            on_erased=lambda _counts: _cut_lock_connection(test_db) if late else None,
        )

    if late:
        _erase()
        assert _stored(test_db, duplicate) is None
    else:
        with pytest.raises(student_erasure.JobRunning):
            _erase()
        assert _stored(test_db, duplicate) is not None


def test_no_erasure_during_a_merge(test_db: Session, setup, pair):  # noqa: F811
    _, keep, _ = pair
    institution_id = setup[0].id
    student_erasure.exclude_erasure(test_db, keep)
    with pytest.raises(student_erasure.JobRunning):
        student_erasure.erase_student(
            test_db,
            institution_id=institution_id,
            student_id=keep,
            external_id=NEW,
            on_erased=lambda _counts: None,
        )
    assert _stored(test_db, keep) is not None


@pytest.mark.parametrize("concerned", [0, 1])
def test_unknown_table_stops_the_merge(test_db: Session, pair, linked_table, concerned):
    client, *ids = pair
    linked_table(ids[concerned])
    for resp in (_preview(client, *ids), _merge(client, *ids)):
        assert _error(resp) == (409, "students_merge_blocked_other")
    assert _stored(test_db, ids[1]) == (OLD, OTHER_NAME)


# -- transaction -------------------------------------------------------------


def test_nothing_changes_without_audit_entry(
    test_db: Session,
    setup,  # noqa: F811
    log_output,  # noqa: F811
    monkeypatch,
):
    inst, _, client = setup
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    _import(test_db, exam, OLD)
    keep, duplicate = _student(test_db, inst, NEW), _id_of(test_db, inst, OLD)

    def _failing(db, **_kwargs):
        db.rollback()  # contract of log_action on failure
        return None

    monkeypatch.setattr(AuditService, "log_action", staticmethod(_failing))
    log_output.clear()
    assert _error(_merge(client, keep, duplicate)) == (500, "students_merge_failed")
    assert _stored(test_db, duplicate) is not None
    assert test_db.query(Submission.student_id).scalar() == duplicate
    assert test_db.query(Grade).count()
    assert OLD not in "\n".join(log_output) and NEW not in "\n".join(log_output)


def test_running_import_transaction_is_reported(test_engine, client_for):  # noqa: F811
    assert not pyinspect.iscoroutinefunction(merge_students)
    with Session(test_engine) as db:
        inst = _institution(db, "ex409-lock")
        user = _user(db, inst, "students:manage")
        ids = inst.id, user.id, user.roles[0].id
        exam = Exam(title="EX409", institution_id=inst.id, created_by=user.id)
        db.add(exam)
        db.commit()
        exam_id = exam.id
        keep, duplicate = _student(db, inst, NEW), _student(db, inst, OLD)
    try:
        with Session(test_engine) as importing, Session(test_engine) as db:
            client = client_for(db, db.get(User, ids[1]))
            importing.add(Submission(exam_id=exam_id, student_id=duplicate))
            importing.flush()
            assert _error(_merge(client, keep, duplicate)) == (409, "students_busy")
            importing.commit()
            assert _merge(client, keep, duplicate).status_code == 200
            assert db.query(Submission.student_id).filter_by(
                exam_id=exam_id
            ).scalar() == (keep)
    finally:
        with Session(test_engine) as db:
            db.query(Submission).filter_by(exam_id=exam_id).delete()
            db.query(Exam).filter_by(id=exam_id).delete()
            db.commit()
        _remove(test_engine, *ids)
