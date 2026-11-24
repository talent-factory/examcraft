"""EXAMCRAFT-209: Review-Queue und Student-Statistik lesen die gepinnte Version.

Testlücke aus EXAMCRAFT-199: ``GET /exams/{id}/review-queue`` (``api/grades.py``)
sowie ``StatisticsService.student_history`` und ``per_submission``
(``bloom_mix``, ``topic_heatmap``) lesen Inhalt, Thema und Bloom-Stufe der
gepinnten Version. Jede Prüfung ist gegen v1 gepinnt, während die Frage und
die neuere genehmigte Version v2 andere Werte tragen.
"""

import pytest

from enums import GradeStatus
from models.exam import ExamQuestion
from models.question_version import QuestionVersion
from models.student import Student
from models.submission import Attempt, AttemptAnswer, Grade, Submission
from services.statistics_service import StatisticsService
from tests.review_workflow_support import login, make_user
from tests.test_ec189_review_workflow import _versions
from tests.test_ec198_exam_version_pinning import _setup


# wf_db and wf_client come from conftest.py (real DB, real permissions).
@pytest.fixture()
def world(wf_world):
    return wf_world


_created_student_ids: list[int] = []


@pytest.fixture(autouse=True)
def _delete_created_students(wf_db):
    """The CI database is shared and ``wf_db`` commits: remove our students.

    Other suites count ``Student`` rows. Submissions, attempts, answers and
    grades go with them via ``ON DELETE CASCADE``.
    """
    yield
    wf_db.rollback()
    ids, _created_student_ids[:] = list(_created_student_ids), []
    if ids:
        wf_db.query(Student).filter(Student.id.in_(ids)).delete(
            synchronize_session=False
        )
        wf_db.commit()


@pytest.fixture()
def grades_router(wf_client):
    import api.grades as grades_module

    wf_client.app.include_router(grades_module.router_grades)
    wf_client.app.include_router(grades_module.router_exams_review_queue)


def _pinned_exam_with_grade(wf_db, wf_client, world):
    """Exam pinned to v1; v2 and the question differ in text, topic and bloom."""
    inst, _, _ = world
    q, exam_id, exam_user, _ = _setup(wf_db, wf_client, world)
    v1, v2 = _versions(wf_db, q.id)
    wf_db.query(QuestionVersion).filter_by(id=v1.id).update(
        {
            "topic": "Thema-v1",
            "bloom_level": 2,
            "correct_answer": "Muster v1",
            "explanation": "Erklärung v1",
        }
    )
    wf_db.query(QuestionVersion).filter_by(id=v2.id).update(
        {
            "topic": "Thema-v2",
            "bloom_level": 5,
            "correct_answer": "Muster v2",
            "explanation": "Erklärung v2",
        }
    )
    # The question row carries its own values, so the legacy fallback can be
    # told apart from both versions.
    q.topic, q.bloom_level = "Thema-q", 4
    q.correct_answer, q.explanation = "Muster q", "Erklärung q"

    eq = wf_db.query(ExamQuestion).filter_by(exam_id=exam_id).one()
    assert eq.question_version_id == v1.id
    assert q.question_text != v1.question_text
    student = Student(
        institution_id=inst.id,
        external_id=f"ec209-{exam_id}@test.org",
        display_name="S209",
    )
    wf_db.add(student)
    wf_db.flush()
    _created_student_ids.append(student.id)
    sub = Submission(exam_id=exam_id, student_id=student.id, scoring_strategy="latest")
    wf_db.add(sub)
    wf_db.flush()
    att = Attempt(
        submission_id=sub.id,
        institution_id=inst.id,
        attempt_number=1,
        source="moodle_csv",
        source_attempt_id="ec209|1",
    )
    wf_db.add(att)
    wf_db.flush()
    ans = AttemptAnswer(
        attempt_id=att.id, exam_question_id=eq.id, given_answer="Antwort"
    )
    wf_db.add(ans)
    wf_db.flush()
    wf_db.add(
        Grade(
            attempt_answer_id=ans.id,
            points_awarded=2.0,
            points_max=4.0,
            status=GradeStatus.PROPOSED.value,
            is_correct=None,
            llm_confidence=0.5,
        )
    )
    sub.graded_attempt_id = att.id
    wf_db.commit()
    return q, exam_id, eq, sub, student, v1, v2


def test_review_queue_uses_pinned_version(wf_db, wf_client, world, grades_router):
    inst, _, _ = world
    q, exam_id, eq, _, _, v1, v2 = _pinned_exam_with_grade(wf_db, wf_client, world)
    reader = make_user(wf_db, inst.id, ["submissions:read"])
    wf_db.commit()
    login(wf_client, reader)

    resp = wf_client.get(f"/api/v1/exams/{exam_id}/review-queue")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["question_text"] == v1.question_text
    assert item["question_text"] != v2.question_text
    assert item["correct_answer"] == "Muster v1"
    assert item["explanation"] == "Erklärung v1"
    assert item["question_id"] == q.id


def test_review_queue_type_filter_uses_pinned_version(
    wf_db, wf_client, world, grades_router
):
    """Typ der gepinnten Version zählt, nicht der aktuelle der Frage."""
    inst, _, _ = world
    q, exam_id, _, _, _, v1, _ = _pinned_exam_with_grade(wf_db, wf_client, world)
    wf_db.query(QuestionVersion).filter_by(id=v1.id).update(
        {"question_type": "single_choice"}
    )
    assert q.question_type == "open_ended"
    reader = make_user(wf_db, inst.id, ["submissions:read"])
    wf_db.commit()
    login(wf_client, reader)

    resp = wf_client.get(f"/api/v1/exams/{exam_id}/review-queue")
    assert resp.status_code == 200, resp.text
    assert resp.json()["total"] == 0

    # Precondition: the grade is in the queue once the pinned type is open_ended.
    wf_db.query(QuestionVersion).filter_by(id=v1.id).update(
        {"question_type": "open_ended"}
    )
    wf_db.commit()
    resp = wf_client.get(f"/api/v1/exams/{exam_id}/review-queue")
    assert resp.json()["total"] == 1

    # Reverse direction: pinned open_ended wins over a non-open_ended question.
    q.question_type = "single_choice"
    wf_db.commit()
    resp = wf_client.get(f"/api/v1/exams/{exam_id}/review-queue")
    assert resp.json()["total"] == 1


def test_review_queue_legacy_position_falls_back_to_question(
    wf_db, wf_client, world, grades_router
):
    inst, _, _ = world
    q, exam_id, eq, _, _, _, _ = _pinned_exam_with_grade(wf_db, wf_client, world)
    eq.question_version_id = None
    reader = make_user(wf_db, inst.id, ["submissions:read"])
    wf_db.commit()
    login(wf_client, reader)

    item = wf_client.get(f"/api/v1/exams/{exam_id}/review-queue").json()["items"][0]
    assert item["question_text"] == q.question_text
    assert item["correct_answer"] == "Muster q"
    assert item["explanation"] == "Erklärung q"


def test_student_history_bloom_and_topics_use_pinned_version(wf_db, wf_client, world):
    inst, _, _ = world
    _, _, _, _, student, _, _ = _pinned_exam_with_grade(wf_db, wf_client, world)

    stats = StatisticsService(wf_db).student_history(
        student_id=student.id, institution_id=inst.id
    )
    assert stats is not None
    assert stats.bloom_mix == {2: 1}
    assert {t.topic: (t.points_awarded, t.points_max) for t in stats.topic_heatmap} == {
        "Thema-v1": (2.0, 4.0)
    }


def test_student_history_legacy_position_uses_question(wf_db, wf_client, world):
    inst, _, _ = world
    _, _, eq, _, student, _, _ = _pinned_exam_with_grade(wf_db, wf_client, world)
    eq.question_version_id = None
    wf_db.commit()

    stats = StatisticsService(wf_db).student_history(
        student_id=student.id, institution_id=inst.id
    )
    assert stats.bloom_mix == {4: 1}
    assert [t.topic for t in stats.topic_heatmap] == ["Thema-q"]


def test_student_history_null_bloom_in_pinned_version_is_not_counted(
    wf_db, wf_client, world
):
    """NULL in der gepinnten Version ist ein Wert, keine Lücke."""
    inst, _, _ = world
    _, _, _, _, student, v1, _ = _pinned_exam_with_grade(wf_db, wf_client, world)
    wf_db.query(QuestionVersion).filter_by(id=v1.id).update({"bloom_level": None})
    wf_db.commit()

    stats = StatisticsService(wf_db).student_history(
        student_id=student.id, institution_id=inst.id
    )
    assert stats.bloom_mix == {}


def test_per_submission_bloom_and_topics_use_pinned_version(wf_db, wf_client, world):
    _, _, _, sub, _, v1, _ = _pinned_exam_with_grade(wf_db, wf_client, world)

    stat = StatisticsService(wf_db).per_submission(submission_id=sub.id)
    assert stat is not None
    assert stat.bloom_mix == {2: 1}
    assert stat.topic_heatmap == {
        "Thema-v1": {"points_awarded": 2.0, "points_max": 4.0, "percentage": 50.0}
    }
    row = stat.per_question[0]
    assert row["question_text"] == v1.question_text
    assert row["topic"] == "Thema-v1"
    assert row["bloom_level"] == 2


def test_per_submission_legacy_position_uses_question(wf_db, wf_client, world):
    _, _, eq, sub, _, _, _ = _pinned_exam_with_grade(wf_db, wf_client, world)
    eq.question_version_id = None
    wf_db.commit()

    stat = StatisticsService(wf_db).per_submission(submission_id=sub.id)
    assert stat.bloom_mix == {4: 1}
    assert list(stat.topic_heatmap) == ["Thema-q"]
    assert stat.per_question[0]["question_text"] == eq.question.question_text


def test_per_submission_null_bloom_in_pinned_version_is_not_counted(
    wf_db, wf_client, world
):
    _, _, _, sub, _, v1, _ = _pinned_exam_with_grade(wf_db, wf_client, world)
    wf_db.query(QuestionVersion).filter_by(id=v1.id).update({"bloom_level": None})
    wf_db.commit()

    stat = StatisticsService(wf_db).per_submission(submission_id=sub.id)
    assert stat.bloom_mix == {}
    assert stat.per_question[0]["bloom_level"] is None
