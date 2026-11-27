"""EXAMCRAFT-217: content readers use the effective question version."""

from models.question_review import QuestionReview, QuestionReviewVisibility
from models.question_version import QuestionVersion
from services.question_content import (
    content_of,
    effective_column,
    effective_version,
    join_effective_version,
)


def _question(test_db, **columns) -> QuestionReview:
    question = QuestionReview(
        review_status="pending",
        visibility=QuestionReviewVisibility.PRIVATE,
        **columns,
    )
    test_db.add(question)
    test_db.flush()
    return question


def _version(test_db, question, number, topic, status="pending", **extra):
    version = QuestionVersion(
        question_id=question.id,
        version_number=number,
        question_text=f"text-{topic}",
        question_type="open_ended",
        difficulty=extra.pop("difficulty", "easy"),
        topic=topic,
        review_status=status,
        **extra,
    )
    test_db.add(version)
    test_db.flush()
    test_db.refresh(question, ["versions"])
    return version


def test_effective_version_prefers_current_approved(test_db) -> None:
    question = _question(test_db)
    approved = _version(test_db, question, 1, "freigegeben", status="approved")
    _version(test_db, question, 2, "neuer-entwurf")
    question.current_approved_version_id = approved.id

    assert effective_version(question) is approved
    assert content_of(question).topic == "freigegeben"


def test_effective_version_is_latest_without_approval(test_db) -> None:
    question = _question(test_db)
    _version(test_db, question, 1, "alt", status="rejected")
    latest = _version(test_db, question, 2, "neu")

    assert effective_version(question) is latest


def test_content_of_falls_back_to_question_without_versions(test_db) -> None:
    question = _question(test_db, topic="Spalte")

    assert effective_version(question) is None
    assert content_of(question).topic == "Spalte"


def test_content_ignores_stale_question_columns(test_db) -> None:
    question = _question(test_db, topic="veraltet")
    _version(test_db, question, 1, "aus-version")

    assert content_of(question).topic == "aus-version"


def _topics_matching(test_db, ids, difficulty) -> set[int]:
    query, effective = join_effective_version(
        test_db.query(QuestionReview).filter(QuestionReview.id.in_(ids))
    )
    query = query.filter(effective_column(effective, "difficulty") == difficulty)
    return {q.id for q in query.all()}


def test_join_filters_on_effective_version_not_columns(test_db) -> None:
    approved_hard = _question(test_db, difficulty="easy")
    approved = _version(
        test_db, approved_hard, 1, "a", status="approved", difficulty="hard"
    )
    _version(test_db, approved_hard, 2, "a2", difficulty="easy")
    approved_hard.current_approved_version_id = approved.id

    latest_hard = _question(test_db, difficulty="easy")
    _version(test_db, latest_hard, 1, "b", status="rejected", difficulty="easy")
    _version(test_db, latest_hard, 2, "b2", difficulty="hard")

    no_version = _question(test_db, difficulty="hard", topic="x")
    ids = [approved_hard.id, latest_hard.id, no_version.id]

    # approved wins over newer draft, latest wins without approval, the
    # version-less row answers from its own columns (transitional fallback).
    assert _topics_matching(test_db, ids, "hard") == set(ids)
    assert _topics_matching(test_db, ids, "easy") == set()


def test_review_service_filters_on_effective_version(test_db) -> None:
    from services.review_service import ReviewService

    question = _question(test_db, difficulty="easy", question_type="open_ended")
    _version(test_db, question, 1, "t", difficulty="hard")
    service = ReviewService(test_db)

    hits = service.get_pending_reviews(difficulty="hard", question_type="open_ended")
    misses = service.get_pending_reviews(difficulty="easy")

    assert question.id in {q.id for q in hits}
    assert question.id not in {q.id for q in misses}


def test_null_in_version_is_not_replaced_by_column(test_db) -> None:
    question = _question(test_db, bloom_level=4)
    _version(test_db, question, 1, "t", bloom_level=None)

    query, effective = join_effective_version(
        test_db.query(QuestionReview).filter(QuestionReview.id == question.id)
    )
    row = query.add_columns(effective_column(effective, "bloom_level")).one()

    assert content_of(question).bloom_level is None
    assert row[1] is None
