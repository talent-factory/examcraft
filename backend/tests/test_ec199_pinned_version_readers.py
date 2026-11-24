"""EXAMCRAFT-199: Export, Bewertung und Statistik lesen die gepinnte Version."""

from types import SimpleNamespace

import pytest

from models.exam import ExamQuestion
from models.question_version import QuestionVersion
from services.grading_service import GradingService
from services.statistics_service import StatisticsService
from tests.review_workflow_support import make_question
from tests.test_ec189_review_workflow import _versions
from tests.test_ec198_exam_version_pinning import EXAMS, _setup


# wf_db and wf_client come from conftest.py (real DB, real permissions).
@pytest.fixture()
def world(wf_world):
    return wf_world


def _pinned_exam(wf_db, wf_client, world):
    """Exam pinned to v1 while the question's current approved version is v2."""
    q, exam_id, _, _ = _setup(wf_db, wf_client, world)
    v1, v2 = _versions(wf_db, q.id)
    assert v1.question_text != v2.question_text
    eq = wf_db.query(ExamQuestion).filter_by(exam_id=exam_id).one()
    assert eq.question_version_id == v1.id
    return q, exam_id, eq, v1, v2


def test_grading_lookup_uses_pinned_version(wf_db, wf_client, world):
    _, _, eq, v1, v2 = _pinned_exam(wf_db, wf_client, world)
    # Distinguishable correct answers: grading must use the pinned one.
    wf_db.query(QuestionVersion).filter_by(id=v1.id).update(
        {"correct_answer": "Antwort v1"}
    )
    wf_db.query(QuestionVersion).filter_by(id=v2.id).update(
        {"correct_answer": "Antwort v2"}
    )
    wf_db.commit()

    lookup = GradingService(wf_db)._load_question_lookup(
        [SimpleNamespace(exam_question_id=eq.id)]
    )
    meta = lookup[eq.id]
    assert meta.question_text == v1.question_text
    assert meta.correct_answer == "Antwort v1"


def test_grading_lookup_falls_back_for_legacy_position(wf_db, wf_client, world):
    q, _, eq, _, _ = _pinned_exam(wf_db, wf_client, world)
    eq.question_version_id = None
    wf_db.commit()
    wf_db.refresh(q)

    meta = GradingService(wf_db)._load_question_lookup(
        [SimpleNamespace(exam_question_id=eq.id)]
    )[eq.id]
    assert meta.question_text == q.question_text


def test_statistics_per_question_uses_pinned_version(wf_db, wf_client, world):
    q, exam_id, eq, v1, _ = _pinned_exam(wf_db, wf_client, world)
    stat = StatisticsService(wf_db).per_question(exam_id=exam_id)[0]
    assert stat.question_text == v1.question_text
    assert stat.question_id == q.id


def test_export_uses_pinned_version(wf_db, wf_client, world):
    q, exam_id, eq, v1, v2 = _pinned_exam(wf_db, wf_client, world)
    resp = wf_client.post(f"{EXAMS}/{exam_id}/finalize")
    assert resp.status_code == 200, resp.text
    resp = wf_client.get(f"{EXAMS}/{exam_id}/export/json")
    assert resp.status_code == 200, resp.text
    assert v1.question_text in resp.text
    assert v2.question_text not in resp.text


def test_grading_lookup_null_in_pinned_version_is_not_filled_from_question(
    wf_db, wf_client, world
):
    """A version is a full snapshot: NULL there is a value, not a gap."""
    q, _, eq, v1, v2 = _pinned_exam(wf_db, wf_client, world)
    wf_db.query(QuestionVersion).filter_by(id=v1.id).update(
        {"explanation": None, "bloom_level": None}
    )
    wf_db.query(QuestionVersion).filter_by(id=v2.id).update(
        {"explanation": "Neue Erklärung", "bloom_level": 3}
    )
    q.explanation = "Neue Erklärung"
    q.bloom_level = 3
    wf_db.commit()

    meta = GradingService(wf_db)._load_question_lookup(
        [SimpleNamespace(exam_question_id=eq.id)]
    )[eq.id]
    assert meta.explanation is None
    assert meta.bloom_level is None


def test_grading_lookup_mixed_exam_pinned_and_legacy(wf_db, wf_client, world):
    q, _, eq, v1, _ = _pinned_exam(wf_db, wf_client, world)
    q2 = make_question(
        wf_db, world[0].id, world[1].id, question_text="Zweite Frage ohne Pin"
    )
    legacy = ExamQuestion(
        exam_id=eq.exam_id,
        question_id=q2.id,
        question_version_id=None,
        position=2,
        points=1.0,
    )
    wf_db.add(legacy)
    wf_db.commit()

    lookup = GradingService(wf_db)._load_question_lookup(
        [
            SimpleNamespace(exam_question_id=eq.id),
            SimpleNamespace(exam_question_id=legacy.id),
        ]
    )
    assert lookup[eq.id].question_text == v1.question_text
    assert lookup[legacy.id].question_text == "Zweite Frage ohne Pin"


def test_moodle_json_index_matches_pinned_wording(wf_db, wf_client, world):
    from services.import_drivers.moodle_json_driver import (
        MoodleJsonDriver,
        _normalize_text,
    )

    _, exam_id, eq, v1, v2 = _pinned_exam(wf_db, wf_client, world)
    index = MoodleJsonDriver._build_index(eq.exam)
    assert [e.norm for e in index] == [_normalize_text(v1.question_text)]
    assert index[0].norm != _normalize_text(v2.question_text)
