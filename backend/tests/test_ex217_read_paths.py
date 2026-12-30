# ruff: noqa: F811
"""EXAMCRAFT-217: HTTP read paths answer from the question version.

Each test makes the version differ from the (stale) question columns and
checks that the response follows the version.
"""

import pytest

from api.dashboard import _resolve_review_topic
from api.question_review import _question_to_dict
from models.auth import User
from models.question_review import QuestionReview, ReviewStatus
from tests.test_question_visibility import (  # noqa: F401  (fixtures)
    login,
    make_exam,
    make_institution,
    make_question,
    make_user_with_role,
    qv_client,
    qv_db,
)


def _diverge(db, question: QuestionReview, **version_fields) -> None:
    """Change the version only; the question columns stay as created."""
    for key, value in version_fields.items():
        setattr(question.versions[0], key, value)
    db.commit()


def test_approved_question_detail_reads_version(qv_db, qv_client) -> None:
    inst = make_institution(qv_db, "ex217d")
    user = make_user_with_role(qv_db, inst.id, "ex217d", ["create_exams"])
    question = make_question(qv_db, inst.id, created_by=user.id, suffix="detail")
    _diverge(
        qv_db,
        question,
        question_text="Text aus der Version",
        topic="Thema Version",
        options=["A", "B"],
        correct_answer="B",
    )
    login(qv_client, user)

    body = qv_client.get(f"/api/v1/exams/approved-questions/{question.id}").json()

    assert body["question_text"] == "Text aus der Version"
    assert body["topic"] == "Thema Version"
    assert body["options"] == [
        {"text": "A", "is_correct": False},
        {"text": "B", "is_correct": True},
    ]


def test_auto_fill_filters_on_version_not_columns(qv_db, qv_client) -> None:
    inst = make_institution(qv_db, "ex217a")
    user = make_user_with_role(qv_db, inst.id, "ex217a", ["create_exams"])
    stale = make_question(qv_db, inst.id, created_by=user.id, suffix="stale")
    fresh = make_question(qv_db, inst.id, created_by=user.id, suffix="fresh")
    # Columns say "easy" for both; only ``fresh`` is "hard" in its version.
    _diverge(qv_db, fresh, difficulty="hard")
    exam = make_exam(qv_db, inst.id, created_by=user.id)
    qv_db.commit()
    login(qv_client, user)

    resp = qv_client.post(
        f"/api/v1/exams/{exam.id}/auto-fill",
        json={"count": 5, "difficulty": ["hard"]},
    )

    assert resp.status_code == 200
    qv_db.refresh(exam)
    assert {eq.question_id for eq in exam.questions} == {fresh.id}
    assert stale.id not in {eq.question_id for eq in exam.questions}


@pytest.mark.parametrize(
    ("version_field", "version_value", "request_filter"),
    [
        ("topic", "Thema Version", {"topic": "Thema Version"}),
        ("bloom_level", 5, {"bloom_level_min": 4}),
        ("question_type", "single_choice", {"question_types": ["single_choice"]}),
    ],
)
def test_auto_fill_other_filters_read_version(
    qv_db, qv_client, version_field, version_value, request_filter
) -> None:
    """topic, bloom_level_min and question_types follow the version too."""
    inst = make_institution(qv_db, f"ex217f{version_field}")
    user = make_user_with_role(
        qv_db, inst.id, f"ex217f{version_field}", ["create_exams"]
    )
    stale = make_question(qv_db, inst.id, created_by=user.id, suffix="stale")
    fresh = make_question(qv_db, inst.id, created_by=user.id, suffix="fresh")
    _diverge(qv_db, fresh, **{version_field: version_value})
    exam = make_exam(qv_db, inst.id, created_by=user.id)
    qv_db.commit()
    login(qv_client, user)

    resp = qv_client.post(
        f"/api/v1/exams/{exam.id}/auto-fill", json={"count": 5, **request_filter}
    )

    assert resp.status_code == 200
    qv_db.refresh(exam)
    picked = {eq.question_id for eq in exam.questions}
    assert picked == {fresh.id}
    assert stale.id not in picked


def test_review_queue_dict_reads_version(qv_db) -> None:
    """_question_to_dict (list and detail of the review queue) uses the version."""
    inst = make_institution(qv_db, "ex217q")
    user = make_user_with_role(qv_db, inst.id, "ex217q", ["create_exams"])
    question = make_question(qv_db, inst.id, created_by=user.id, suffix="dict")
    _diverge(
        qv_db,
        question,
        question_text="Text aus der Version",
        difficulty="hard",
        topic="Thema Version",
        bloom_level=4,
        estimated_time_minutes=7,
    )

    data = _question_to_dict(question, User(id=0, is_superuser=False))

    assert data["question_text"] == "Text aus der Version"
    assert data["difficulty"] == "hard"
    assert data["topic"] == "Thema Version"
    assert data["bloom_level"] == 4
    assert data["estimated_time_minutes"] == 7
    assert data["version_number"] == question.versions[0].version_number


def test_auto_compose_reads_version_metadata(qv_db, qv_client) -> None:
    """Composition mode filters on and maps the version's metadata."""
    inst = make_institution(qv_db, "ex217c")
    user = make_user_with_role(qv_db, inst.id, "ex217c", ["create_exams"])
    stale = make_question(qv_db, inst.id, created_by=user.id, suffix="stale")
    fresh = make_question(qv_db, inst.id, created_by=user.id, suffix="fresh")
    # Only the version of ``fresh`` carries the time estimate; the columns
    # of both questions stay empty.
    _diverge(
        qv_db, fresh, estimated_time_minutes=7, bloom_level=3, topic="Thema Version"
    )
    exam = make_exam(qv_db, inst.id, created_by=user.id)
    qv_db.commit()
    login(qv_client, user)

    resp = qv_client.post(
        f"/api/v1/exams/{exam.id}/auto-fill",
        json={"target_duration_minutes": 10, "preview": True},
    )

    assert resp.status_code == 200
    proposed = {q["id"]: q for q in resp.json()["questions"]}
    assert set(proposed) == {fresh.id}
    assert stale.id not in proposed
    assert proposed[fresh.id]["estimated_time_minutes"] == 7
    assert proposed[fresh.id]["bloom_level"] == 3
    assert proposed[fresh.id]["topic"] == "Thema Version"


def test_review_service_exam_id_filter_reads_version(qv_db) -> None:
    from services.review_service import ReviewService

    inst = make_institution(qv_db, "ex217r")
    user = make_user_with_role(qv_db, inst.id, "ex217r", ["create_exams"])
    question = make_question(
        qv_db,
        inst.id,
        created_by=user.id,
        suffix="rs",
        status=ReviewStatus.PENDING.value,
    )
    _diverge(qv_db, question, exam_id="exam-version")
    service = ReviewService(qv_db)

    hits = service.get_pending_reviews(exam_id="exam-version")
    misses = service.get_pending_reviews(exam_id="exam-column")

    assert question.id in {q.id for q in hits}
    assert question.id not in {q.id for q in misses}


def test_resolve_review_topic_reads_version(qv_db) -> None:
    from types import SimpleNamespace

    inst = make_institution(qv_db, "ex217t")
    user = make_user_with_role(qv_db, inst.id, "ex217t", ["create_exams"])
    question = make_question(qv_db, inst.id, created_by=user.id, suffix="topic")
    _diverge(qv_db, question, topic="Thema Version")
    log = SimpleNamespace(
        id=1,
        action="question_approved",
        resource_id=str(question.id),
        additional_data=None,
    )

    assert _resolve_review_topic(qv_db, log, "Standard") == "Thema Version"


def test_build_job_result_reads_version(qv_db) -> None:
    from models.question_generation_job import QuestionGenerationJob
    from services.generation_job_result import build_job_result

    inst = make_institution(qv_db, "ex217j")
    user = make_user_with_role(qv_db, inst.id, "ex217j", ["create_exams"])
    question = make_question(qv_db, inst.id, created_by=user.id, suffix="job")
    job = QuestionGenerationJob(task_id="ex217-job", user_id=user.id, topic="T")
    qv_db.add(job)
    qv_db.flush()
    question.generation_job_id = job.id
    _diverge(
        qv_db,
        question,
        question_text="Text aus der Version",
        difficulty="hard",
        bloom_level=5,
    )

    result = build_job_result(qv_db, job)

    assert result is not None
    (item,) = result["questions"]
    assert item["question_text"] == "Text aus der Version"
    assert item["difficulty"] == "hard"
    assert item["bloom_level"] == 5
