"""A re-import knows attempts whose answers are deleted (EXAMCRAFT-473)."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update
from sqlalchemy.orm import Session

from models.exam import ExamQuestion
from models.student import Student
from models.submission import Attempt, AttemptAnswer, Submission
from services.import_drivers.moodle_json_driver import MoodleJsonDriver
from services.import_drivers.payloads import AnswerRecord
from services.import_service import ImportService
from services.result_retention_service import ResultRetentionService
from services.student_correction import detach_keys_from_identifier, rekey_attempts
from tests.test_moodle_api_driver import _setup_exam_with_two_questions
from tests.test_students_create_api import URL, client_for  # noqa: F401 - fixture
from tests.test_students_update_delete_api import (  # noqa: F401 - fixtures
    NEW,
    OLD,
    _wait_for_blocked_backend,
    committed,
    setup,
)

STARTED = datetime(2026, 5, 15, 9, tzinfo=UTC)


def _import(db: Session, exam, *attempts: tuple[str, str]) -> None:
    """One attempt per (identifier, answer), export without times."""
    rows = [
        {
            "e-mail-adresse": identifier,
            "frage1": "Hauptstadt der Schweiz?",
            "antwort1": answer,
            "frage2": "Die Hauptstadt heisst Bern.",
            "antwort2": "wahr",
        }
        for identifier, answer in attempts
    ]
    job = ImportService(db).commit(
        exam=exam,
        driver_name="moodle_json",
        source=json.dumps([rows]).encode("utf-8"),
        triggered_by=None,
    )
    assert job.status == "succeeded", job.error_log


def _purge(db: Session, exam, submissions: int = 1) -> None:
    """The real retention run, 400 days after exam and import."""
    past = datetime.now(UTC) - timedelta(days=400)
    exam.exam_date = past.date()
    db.query(Attempt).filter_by(institution_id=exam.institution_id).update(
        {Attempt.created_at: past}
    )
    db.commit()
    done = ResultRetentionService(db).purge_batch(exam.institution_id, 10)
    assert (done.answers, done.results) == (submissions, 0)
    db.expire_all()


def _attempts(db: Session, exam) -> list[tuple[str, str | None]]:
    """(identifier, first answer) of every attempt; None once it is deleted."""
    db.expire_all()
    return [
        (external_id, given)
        for external_id, given in db.query(
            Student.external_id, AttemptAnswer.given_answer
        )
        .select_from(Attempt)
        .join(Submission, Submission.id == Attempt.submission_id)
        .join(Student, Student.id == Submission.student_id)
        .join(AttemptAnswer, AttemptAnswer.attempt_id == Attempt.id)
        .join(ExamQuestion, ExamQuestion.id == AttemptAnswer.exam_question_id)
        .filter(Submission.exam_id == exam.id, ExamQuestion.position == 1)
        .order_by(Attempt.id)
    ]


@pytest.fixture
def purged(test_db: Session, setup):  # noqa: F811
    """Attempts "Bern" and "Zug" of one student, answers deleted."""
    inst, _, client = setup
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    _import(test_db, exam, (OLD, "Bern"), (OLD, "Zug"))
    _purge(test_db, exam)
    assert _attempts(test_db, exam) == [(OLD, None), (OLD, None)]
    student = test_db.query(Student).filter_by(institution_id=inst.id).one()

    def _correct(identifier: str) -> None:
        resp = client.patch(f"{URL}/{student.id}", json={"external_id": identifier})
        assert resp.status_code == 200, resp.text

    return exam, _correct


@pytest.mark.parametrize("identifiers", [[], [NEW], [NEW, OLD]])
def test_additional_row_adds_no_duplicate(test_db: Session, purged, identifiers):
    """The additional first row shifts "Zug" to a number that is still free."""
    exam, correct = purged
    for identifier in identifiers:
        correct(identifier)
    mail = [OLD, *identifiers][-1]
    _import(test_db, exam, (mail, "Chur"), (mail, "Bern"), (mail, "Zug"))
    # "Chur" is missing because its number is taken: EXAMCRAFT-481.
    assert (mail, "Zug") not in _attempts(test_db, exam)
    assert (mail, "Bern") not in _attempts(test_db, exam)


def test_key_after_purge_has_a_fixed_format():
    """Stored keys cannot be computed again: a change would orphan them."""
    key = MoodleJsonDriver.source_attempt_id_after_purge(
        42,
        [
            AnswerRecord(exam_question_id=7, given_answer="Bern"),
            AnswerRecord(exam_question_id=8, given_answer=None),
        ],
    )
    assert key == (
        "sha256:5e0cd6ec17f28f860321065ba681ff2361dfe7b82cc93848f5c6e29750576ab7"
    )


def test_each_student_of_a_batch_gets_the_own_key(test_db: Session, setup):  # noqa: F811
    inst, _, _ = setup
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    _import(test_db, exam, (OLD, "Bern"), ("ex473.andere@example.org", "Zug"))
    stored = (
        test_db.query(Attempt, Submission.student_id)
        .join(Submission, Submission.id == Attempt.submission_id)
        .filter(Submission.exam_id == exam.id)
        .all()
    )
    expected = {
        attempt.id: MoodleJsonDriver.source_attempt_id_after_purge(
            student_id,
            [
                AnswerRecord(
                    exam_question_id=a.exam_question_id, given_answer=a.given_answer
                )
                for a in sorted(attempt.answers, key=lambda a: a.id)
            ],
        )
        for attempt, student_id in stored
    }
    assert len(set(expected.values())) == 2

    _purge(test_db, exam, submissions=2)

    assert {a.id: a.source_attempt_id for a, _ in stored} == expected


@pytest.mark.parametrize("identifiers", [[], [NEW], [NEW, OLD]])
def test_known_attempts_are_skipped_and_new_ones_added(
    test_db: Session, purged, identifiers
):
    exam, correct = purged
    for identifier in identifiers:
        correct(identifier)
    mail = [OLD, *identifiers][-1]
    _import(test_db, exam, (mail, "Zug"), (mail, "Bern"), (mail, "Chur"))
    assert _attempts(test_db, exam) == [(mail, None), (mail, None), (mail, "Chur")]


def test_same_answers_of_another_student_are_imported(test_db: Session, purged):
    exam, _ = purged
    _import(test_db, exam, ("ex473.andere@example.org", "Bern"))
    assert _attempts(test_db, exam)[2:] == [("ex473.andere@example.org", "Bern")]


@pytest.mark.parametrize(
    "fields",
    [
        {"source": "moodle_api", "source_attempt_id": "4711"},
        {"source_attempt_id": None},
        {
            "started_at": STARTED,
            "source_attempt_id": MoodleJsonDriver._compose_source_attempt_id(
                OLD, STARTED, 1, []
            ),
        },
    ],
)
def test_other_keys_stay_as_they_are(test_db: Session, setup, fields):  # noqa: F811
    inst, _, _ = setup
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    _import(test_db, exam, (OLD, "Bern"))
    attempt = test_db.query(Attempt).filter_by(institution_id=inst.id).one()
    for name, value in fields.items():
        setattr(attempt, name, value)
    test_db.commit()

    _purge(test_db, exam)

    assert attempt.answers_purged_at is not None
    assert attempt.source_attempt_id == fields["source_attempt_id"]


def test_purge_waits_for_a_running_correction(test_engine, committed):  # noqa: F811
    """Read before the lock, the identifier would be the one just replaced."""
    institution_id, _, student_id, exam_id = committed
    with Session(test_engine) as db:
        submission = Submission(exam_id=exam_id, student_id=student_id)
        db.add(submission)
        db.flush()
        attempt = Attempt(
            submission_id=submission.id,
            institution_id=institution_id,
            attempt_number=1,
            source="moodle_json",
            source_attempt_id=MoodleJsonDriver._compose_source_attempt_id(
                OLD, None, 1, []
            ),
        )
        db.add(attempt)
        db.commit()
        submission_id, attempt_id = submission.id, attempt.id

    errors: list[Exception] = []

    def _detach():
        try:
            with Session(test_engine) as purging:
                detach_keys_from_identifier(purging, [submission_id])
                purging.commit()
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=_detach, daemon=True)
    with Session(test_engine) as correcting:
        correcting.execute(
            update(Student).where(Student.id == student_id).values(external_id=NEW)
        )
        rekey_attempts(correcting, student_id, old_external_id=OLD, new_external_id=NEW)
        thread.start()
        _wait_for_blocked_backend(test_engine)
        correcting.commit()
    thread.join(timeout=20)

    assert not thread.is_alive() and not errors
    with Session(test_engine) as db:
        assert db.get(
            Attempt, attempt_id
        ).source_attempt_id == MoodleJsonDriver.source_attempt_id_after_purge(
            student_id, []
        )
