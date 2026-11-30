"""EXAMCRAFT-207: migration that drops the legacy content columns of question_reviews."""

import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text

from models.question_review import QuestionReview, QuestionReviewVisibility
from services import question_version_service as qvs
from services.question_content import content_of

_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "2026_11_29_ex207_drop_qr_content.py"
)
_LEGACY = ("question_text", "topic", "exam_id", "competency_id", "ln_level", "options")


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("ex207_drop_qr_content", _PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _columns(db):
    return {c["name"] for c in inspect(db.connection()).get_columns("question_reviews")}


def _run(db, fn):
    with Operations.context(MigrationContext.configure(db.connection())):
        fn()


def test_revision_chain_and_id_limit(migration):
    assert migration.down_revision == "ex247_ai_edit_reserv"
    assert len(migration.revision) <= 32


def test_upgrade_aborts_for_question_without_version(test_db, migration):
    test_db.add(QuestionReview(review_status="pending", visibility="private"))
    test_db.flush()
    with pytest.raises(RuntimeError, match="keine Version"):
        _run(test_db, migration.upgrade)


def test_downgrade_restores_effective_version_and_upgrade_drops_again(
    test_db, migration
):
    approved = qvs.create_question(
        test_db,
        content={
            "question_text": "Q1",
            "question_type": "open_ended",
            "difficulty": "easy",
            "topic": "T",
            "exam_id": "ex1",
            "ln_level": 2,
        },
        review_status="approved",
        visibility=QuestionReviewVisibility.PRIVATE,
    )
    pending = qvs.create_question(
        test_db,
        content={
            "question_text": "Q2",
            "question_type": "single_choice",
            "difficulty": "hard",
            "topic": "U",
        },
        visibility=QuestionReviewVisibility.PRIVATE,
    )
    assert not set(_LEGACY) & _columns(test_db)

    _run(test_db, migration.downgrade)
    assert set(_LEGACY) <= _columns(test_db)
    rows = {
        r.id: r
        for r in test_db.execute(
            text(
                "SELECT id, question_text, topic, exam_id, ln_level "
                "FROM question_reviews WHERE id IN (:a, :b)"
            ),
            {"a": approved.id, "b": pending.id},
        )
    }
    assert (rows[approved.id].question_text, rows[approved.id].exam_id) == ("Q1", "ex1")
    assert rows[approved.id].ln_level == 2
    assert rows[pending.id].question_text == "Q2"
    with pytest.raises(Exception, match="check_ln_level_range"):
        test_db.execute(
            text("UPDATE question_reviews SET ln_level = 5 WHERE id = :i"),
            {"i": approved.id},
        )
    test_db.rollback()


def test_content_of_requires_a_version(test_db):
    bare = QuestionReview(review_status="pending", visibility="private")
    test_db.add(bare)
    test_db.flush()
    test_db.refresh(bare, ["versions"])
    with pytest.raises(LookupError):
        content_of(bare)
