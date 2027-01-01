"""Former names stay known for redaction after a correction (EXAMCRAFT-417)."""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.orm import Session

from models.auth import AuditLog, User
from models.exam import Exam, ExamQuestion
from models.question_review import QuestionReview
from models.student import Student
from models.submission import Attempt, AttemptAnswer, ImportJob, Submission
from services.grading.llm_grader import LlmGradeOutcome, LlmGrader
from services.grading_service import GradingService
from services.import_service import ImportService
from services.question_version_service import create_question
from services.student_correction import with_former_identifiers
from tests.test_students_create_api import (  # noqa: F401 - client_for is a fixture
    URL,
    _institution,
    _remove,
    _user,
    client_for,
)

MAIL = "ex417.person@example.org"
NEW_MAIL = "ex417.neu@example.org"
NAME = "Ex417 Frühername"
NEW_NAME = "Ex417 Neuname"
QUESTION = "Was bedeutet Kapselung in der Objektorientierung?"


def _student(db: Session, inst_id: int, **fields) -> int:
    values = {"external_id": MAIL, "display_name": NAME, **fields}
    student = Student(institution_id=inst_id, **values)
    db.add(student)
    db.commit()
    return student.id


def _exam(db: Session, inst_id: int) -> Exam:
    question = create_question(
        db,
        content={
            "question_text": QUESTION,
            "question_type": "open_ended",
            "correct_answer": "Zustand verbergen",
            "difficulty": "easy",
            "topic": "OOP",
        },
        institution_id=inst_id,
    )
    db.add(question)
    db.flush()
    exam = Exam(
        title="EX417",
        exam_date=date(2026, 5, 15),
        total_points=4.0,
        status="finalized",
        language="de",
        institution_id=inst_id,
    )
    db.add(exam)
    db.flush()
    db.add(
        ExamQuestion(exam_id=exam.id, question_id=question.id, position=1, points=4.0)
    )
    db.commit()
    return exam


def _import(
    db: Session, exam: Exam, *answers: str, mail: str = MAIL, started: bool = True
) -> ImportJob:
    rows = [
        {
            "e-mail-adresse": mail,
            **({"begonnen": f"2026-05-15 09:0{n}:00"} if started else {}),
            "frage1": QUESTION,
            "antwort1": answer,
        }
        for n, answer in enumerate(answers)
    ]
    job = ImportService(db).commit(
        exam=exam,
        driver_name="moodle_json",
        source=json.dumps([rows]).encode("utf-8"),
        triggered_by=None,
    )
    assert job.status == "succeeded", job.error_log
    return job


def _sent_to_llm(answer: AttemptAnswer) -> str:
    meta = SimpleNamespace(
        question_text="",
        correct_answer="",
        points=1,
        explanation=None,
        difficulty=None,
        bloom_level=None,
    )
    return GradingService._open_ended_inputs(meta, answer)["given_answer"]


@pytest.fixture
def graded(monkeypatch) -> list[str]:
    """Answers the grader was asked to grade."""
    seen: list[str] = []

    def _grade(self, *, given_answer, points_max, **_kwargs):
        seen.append(given_answer)
        return LlmGradeOutcome(
            points_awarded=1.0,
            points_max=points_max,
            confidence=0.9,
            rationale="ok",
            matched_aspects=[],
            missing_aspects=[],
        )

    monkeypatch.setattr(LlmGrader, "grade", _grade)
    return seen


@pytest.fixture
def setup(test_db: Session, client_for):  # noqa: F811
    inst = _institution(test_db, "ex417")
    user = _user(test_db, inst, "students:manage")
    return inst, client_for(test_db, user)


# -- what is stored ----------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "kept"),
    [
        (NAME, True),
        ("person@intranet", True),  # the general rule needs a top-level domain
        ("müller@example.org", False),
        (MAIL, False),
        ("4711", False),
        ("Muster", False),
        (None, False),
    ],
)
def test_only_what_redaction_needs_is_stored(value, kept):
    assert with_former_identifiers(None, [value]) == ([value] if kept else [])


def test_values_add_up_without_duplicates():
    assert with_former_identifiers([NAME], [NEW_NAME, NAME]) == [NAME, NEW_NAME]


def test_correction_keeps_the_former_name_out_of_every_response(
    test_db: Session, setup
):
    inst, client = setup
    student_id = _student(test_db, inst.id)
    url = f"{URL}/{student_id}"

    changed = client.patch(url, json={"external_id": NEW_MAIL})
    assert changed.is_success
    test_db.expire_all()
    student = test_db.get(Student, student_id)
    assert student.former_identifiers is None

    changed = client.patch(url, json={"display_name": NEW_NAME})
    for resp in (changed, client.get(url), client.get(URL)):
        assert resp.is_success
        assert NAME not in resp.text
        assert "former" not in resp.text
    test_db.expire_all()
    assert student.former_identifiers == [NAME]
    assert student.known_identifiers == [NEW_NAME, NEW_MAIL, NAME]

    # A further correction that stores nothing new leaves the others alone.
    assert client.patch(url, json={"external_id": MAIL}).is_success
    test_db.expire_all()
    assert student.former_identifiers == [NAME]


def test_former_identifier_is_stored_too(test_db: Session, setup):
    """The general rule for e-mail addresses does not know this one."""
    inst, client = setup
    odd = "person@intranet"
    student_id = _student(test_db, inst.id, external_id=odd)

    resp = client.patch(f"{URL}/{student_id}", json={"external_id": NEW_MAIL})

    assert resp.is_success
    test_db.expire_all()
    student = test_db.get(Student, student_id)
    assert student.former_identifiers == [odd]
    answer = SimpleNamespace(
        given_answer=f"{odd}: Kapselung",
        attempt=SimpleNamespace(submission=SimpleNamespace(student=student)),
    )
    assert _sent_to_llm(answer) == "[E-MAIL]: Kapselung"


# -- imports -----------------------------------------------------------------


def test_answers_imported_after_the_correction(test_db: Session, setup, graded):
    """Nothing was stored for the person when the name changed."""
    inst, client = setup
    exam = _exam(test_db, inst.id)
    student_id = _student(test_db, inst.id)
    body = {"display_name": NEW_NAME}
    assert client.patch(f"{URL}/{student_id}", json=body).is_success

    _import(test_db, exam, f"{NAME}: Kapselung")

    assert graded == ["[NAME]: Kapselung"]


@pytest.fixture
def committed(test_engine):
    with Session(test_engine) as db:
        inst = _institution(db, "ex417-lock")
        user = _user(db, inst, "students:manage")
        ids = inst.id, user.id, user.roles[0].id
        exam = _exam(db, inst.id)
        exam_id, question_id = exam.id, exam.questions[0].question_id
        student_id = _student(db, inst.id)
    yield ids[1], student_id, exam_id
    with Session(test_engine) as db:
        db.query(Submission).filter_by(exam_id=exam_id).delete()
        db.query(ImportJob).filter_by(exam_id=exam_id).delete()
        db.query(AuditLog).filter_by(
            resource_type="exam", resource_id=str(exam_id)
        ).delete()
        db.query(Exam).filter_by(id=exam_id).delete()
        db.query(QuestionReview).filter_by(id=question_id).delete()
        db.commit()
    _remove(test_engine, *ids)


def test_name_corrected_while_an_import_is_running(
    test_engine,
    committed,
    client_for,  # noqa: F811
    graded,
    monkeypatch,
):
    """The import has read the person, but not stored the answers yet."""
    user_id, student_id, exam_id = committed
    real_persist = ImportService._persist_attempts
    with Session(test_engine) as importing, Session(test_engine) as db:
        client = client_for(db, db.get(User, user_id))

        def _correct_then_persist(self, **kwargs):
            resp = client.patch(f"{URL}/{student_id}", json={"display_name": NEW_NAME})
            assert resp.status_code == 200
            return real_persist(self, **kwargs)

        monkeypatch.setattr(ImportService, "_persist_attempts", _correct_then_persist)
        _import(importing, importing.get(Exam, exam_id), f"{NAME}: Kapselung")

    assert graded == ["[NAME]: Kapselung"]
    # Graded again later, when only the new name is at the person.
    with Session(test_engine) as later:
        answer = (
            later.query(AttemptAnswer)
            .join(Attempt)
            .join(Submission, Submission.id == Attempt.submission_id)
            .filter(Submission.exam_id == exam_id)
            .one()
        )
        assert answer.attempt.submission.student.display_name == NEW_NAME
        assert _sent_to_llm(answer) == "[NAME]: Kapselung"


@pytest.mark.parametrize("graded_in_advance", [True, False])
def test_name_corrected_just_before_the_grading(
    test_engine,
    committed,
    client_for,  # noqa: F811
    graded,
    monkeypatch,
    graded_in_advance,
):
    """The answers are stored; the import still holds the person as it read them."""
    user_id, student_id, exam_id = committed
    step = "precompute_open_ended_outcomes" if graded_in_advance else "grade_submission"
    real_step = getattr(GradingService, step)
    with Session(test_engine) as importing, Session(test_engine) as db:
        client = client_for(db, db.get(User, user_id))

        def _correct_then_grade(self, *args, **kwargs):
            resp = client.patch(f"{URL}/{student_id}", json={"display_name": NEW_NAME})
            assert resp.status_code == 200
            return real_step(self, *args, **kwargs)

        if not graded_in_advance:
            monkeypatch.setattr(
                GradingService, "precompute_open_ended_outcomes", lambda *_: {}
            )
        monkeypatch.setattr(GradingService, step, _correct_then_grade)
        _import(
            importing,
            importing.get(Exam, exam_id),
            f"{NAME}, heute {NEW_NAME}: Kapselung",
        )

    assert graded == ["[NAME], heute [NAME]: Kapselung"]


@pytest.mark.parametrize("graded_in_advance", [True, False])
def test_name_can_be_corrected_during_the_model_calls(
    test_engine,
    committed,
    client_for,  # noqa: F811
    graded,
    monkeypatch,
    graded_in_advance,
):
    """Reading the person again must not lock them against a correction."""
    user_id, student_id, exam_id = committed
    grade = LlmGrader.grade
    # Checked at the end: the import catches what is raised while grading.
    statuses: list[int] = []
    with Session(test_engine) as importing, Session(test_engine) as db:
        client = client_for(db, db.get(User, user_id))

        def _correct_and_grade(self, **kwargs):
            resp = client.patch(f"{URL}/{student_id}", json={"display_name": NEW_NAME})
            statuses.append(resp.status_code)
            return grade(self, **kwargs)

        if not graded_in_advance:
            monkeypatch.setattr(
                GradingService, "precompute_open_ended_outcomes", lambda *_: {}
            )
        monkeypatch.setattr(LlmGrader, "grade", _correct_and_grade)
        _import(importing, importing.get(Exam, exam_id), f"{NAME}: Kapselung")

    assert statuses == [200]
    assert graded == ["[NAME]: Kapselung"]


# -- migration ---------------------------------------------------------------


@pytest.fixture
def migration(test_db: Session):
    """The migration, with ``students`` as it was before."""
    path = (
        Path(__file__).resolve().parents[1]
        / "alembic/versions/2027_01_01_ex417_former_identifiers.py"
    )
    spec = importlib.util.spec_from_file_location("ex417_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with Operations.context(MigrationContext.configure(test_db.connection())):
        module.downgrade()
        yield module


def _columns(db: Session) -> set[str]:
    return set(
        db.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'students'"
            )
        ).scalars()
    )


def test_migration_takes_over_what_is_recorded_at_the_attempts(
    test_db: Session, migration
):
    assert "former_identifiers" not in _columns(test_db)
    inst_id = _institution(test_db, "ex417-migration").id
    exam = _exam(test_db, inst_id)
    key = "examcraft_former_identifiers"
    # Raw JSON texts per person; None is SQL NULL.
    persons = {
        "several": [
            json.dumps({key: [NAME, MAIL, "person@intranet"], "attempt": {}}),
            json.dumps({key: [NAME, NEW_NAME]}),
        ],
        "only-mail": [json.dumps({key: [MAIL]})],
        "nul": ['{"x": "\\u0000", "' + key + '": ["' + NAME + '"]}'],
        "nothing": [None, "null", "[]", f'["{key}"]', "{}", '{"' + key + '": null}'],
    }
    ids = {}
    for name, payloads in persons.items():
        ids[name] = test_db.execute(
            text(
                "INSERT INTO students (institution_id, external_id) "
                "VALUES (:inst, :name) RETURNING id"
            ),
            {"inst": inst_id, "name": name},
        ).scalar_one()
        submission = Submission(exam_id=exam.id, student_id=ids[name])
        test_db.add(submission)
        test_db.flush()
        for number, payload in enumerate(payloads, start=1):
            test_db.execute(
                text(
                    "INSERT INTO attempts (submission_id, institution_id, "
                    "attempt_number, source, raw_payload) "
                    "VALUES (:sub, :inst, :number, 'moodle_json', "
                    "CAST(:raw AS json))"
                ),
                {
                    "sub": submission.id,
                    "inst": inst_id,
                    "number": number,
                    "raw": payload,
                },
            )
    before = test_db.execute(
        text("SELECT raw_payload::text FROM attempts ORDER BY id")
    ).all()

    test_db.execute(text("SET LOCAL lock_timeout = 0"))
    migration.upgrade()
    # Otherwise it would wait for a running job, and everyone else for it.
    assert test_db.execute(text("SHOW lock_timeout")).scalar_one() == "5s"

    def _former(name: str):
        return test_db.execute(
            text("SELECT former_identifiers FROM students WHERE id = :id"),
            {"id": ids[name]},
        ).scalar_one()

    assert _former("several") == [NAME, "person@intranet", NEW_NAME]
    assert _former("only-mail") is None
    assert _former("nul") == [NAME]
    assert _former("nothing") is None
    # A worker on the previous version still reads the values there.
    after = test_db.execute(
        text("SELECT raw_payload::text FROM attempts ORDER BY id")
    ).all()
    assert after == before

    migration.downgrade()
    assert "former_identifiers" not in _columns(test_db)
    migration.upgrade()
    assert _former("several") == [NAME, "person@intranet", NEW_NAME]


# -- known limit -------------------------------------------------------------


def test_import_after_purge_and_correction_adds_no_duplicate(
    test_db: Session, setup, graded
):
    """The key is not carried over then, but the attempt number is taken."""
    inst, client = setup
    exam = _exam(test_db, inst.id)
    _import(test_db, exam, "erste Antwort", "zweite Antwort")
    test_db.query(AttemptAnswer).update({AttemptAnswer.given_answer: None})
    test_db.query(Attempt).update({Attempt.answers_purged_at: datetime.now(UTC)})
    test_db.commit()
    student_id = test_db.query(Student).filter_by(institution_id=inst.id).one().id
    url = f"{URL}/{student_id}"
    assert client.patch(url, json={"external_id": NEW_MAIL}).is_success

    _import(test_db, exam, "erste Antwort", "zweite Antwort", mail=NEW_MAIL)

    assert test_db.query(Attempt).filter_by(institution_id=inst.id).count() == 2
