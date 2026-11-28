"""EXAMCRAFT-211: every new question gets version 1 on creation.

One test per write path (create API, generation task, ``/questions/generate``)
plus the backfill migration for questions that still have no version row.
"""

import importlib.util
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text

import main
from models.question_review import QuestionReview
from models.question_version import QuestionVersion
from tasks.question_tasks import _persist_questions
from tests.review_workflow_support import (
    BASE,
    EDIT,
    login,
    make_question,
    make_user,
)
from utils.question_query import VIEW_APPROVED, QuestionListParams, apply_filters


def _versions(db, question_id):
    db.expire_all()
    return (
        db.query(QuestionVersion)
        .filter(QuestionVersion.question_id == question_id)
        .order_by(QuestionVersion.version_number)
        .all()
    )


def _assert_columns_empty(db, question_id):
    """EXAMCRAFT-217: the content lives in the version only."""
    row = db.get(QuestionReview, question_id)
    assert row.question_text is None
    assert row.topic is None
    assert row.options is None
    assert row.correct_answer is None
    assert row.exam_id is None


def test_create_api_writes_version_one(wf_db, wf_client, wf_world):
    inst, _, _ = wf_world
    author = make_user(wf_db, inst.id, [EDIT, "create_questions"])
    wf_db.commit()
    login(wf_client, author)
    resp = wf_client.post(
        f"{BASE}/review",
        json={
            "question_text": "Was ist ein Stack-Speicher?",
            "question_type": "open_ended",
            "difficulty": "easy",
            "topic": "Speicher",
        },
    )
    assert resp.status_code == 201, resp.text
    versions = _versions(wf_db, resp.json()["id"])
    assert [v.version_number for v in versions] == [1]
    assert versions[0].review_status == "pending"
    assert versions[0].question_text == "Was ist ein Stack-Speicher?"
    assert versions[0].topic == "Speicher"
    _assert_columns_empty(wf_db, resp.json()["id"])


def test_generation_task_writes_version_one(wf_db, wf_world):
    inst, author, _ = wf_world
    fake = SimpleNamespace(
        question_text="Welche Aussage zu Heaps stimmt?",
        question_type="single_choice",
        options=["a", "b", "c", "d"],
        correct_answer="A",
        explanation="Weil.",
        difficulty="medium",
        source_chunks=[],
        source_documents=[],
        confidence_score=0.9,
        bloom_level=2,
    )
    ids = _persist_questions(
        [fake, fake],
        exam_id="ec211",
        topic="Heaps",
        language="de",
        user_id=author.id,
        institution_id=inst.id,
        db=wf_db,
    )
    wf_db.commit()
    assert len(ids) == 2
    for question_id in ids:
        versions = _versions(wf_db, question_id)
        assert [v.version_number for v in versions] == [1]
        assert versions[0].question_text == "Welche Aussage zu Heaps stimmt?"
        assert versions[0].created_by == author.id
        assert versions[0].options == ["a", "b", "c", "d"]
        assert versions[0].exam_id == "ec211"
        assert versions[0].estimated_time_minutes is not None
        _assert_columns_empty(wf_db, question_id)


def test_generate_endpoint_writes_version_one(wf_db, wf_client, wf_world):
    _, author, _ = wf_world
    login(wf_client, author)
    service = MagicMock()

    async def _generate(**_kwargs):
        return [
            {"question": "Frage eins?", "type": "open_ended", "difficulty": "easy"},
            {"question": "Frage zwei?", "type": "open_ended", "difficulty": "hard"},
        ]

    service.generate_questions = _generate
    with patch.object(main, "get_claude_service", return_value=service):
        resp = wf_client.post(
            "/api/v1/questions/generate",
            json={"topic": "Heaps", "num_questions": 2},
        )
    assert resp.status_code == 200, resp.text
    ids = resp.json()["question_ids"]
    assert len(ids) == 2
    for question_id in ids:
        versions = _versions(wf_db, question_id)
        assert [v.version_number for v in versions] == [1]
        assert versions[0].topic == "Heaps"
        assert versions[0].language == "de"
        _assert_columns_empty(wf_db, question_id)


def test_approved_question_created_with_version_points_at_it(wf_db, wf_world):
    inst, author, _ = wf_world
    question = make_question(wf_db, inst.id, author.id, status="approved")
    from services import question_version_service as qvs

    qvs.ensure_first_version(wf_db, question)
    wf_db.commit()
    (version,) = _versions(wf_db, question.id)
    assert question.current_approved_version_id == version.id


def test_query_builder_has_no_legacy_fallback(wf_db, wf_world):
    """A question without a version row is invisible to the version-bound
    filters (there is no fallback to the legacy columns any more)."""
    inst, author, _ = wf_world
    question = make_question(
        wf_db, inst.id, author.id, status="approved", question_text="OHNEVERSION"
    )
    wf_db.commit()
    params = QuestionListParams(search="OHNEVERSION", view=VIEW_APPROVED)
    rows = apply_filters(
        wf_db.query(QuestionReview).filter(QuestionReview.id == question.id),
        params,
        wf_db,
    ).all()
    assert rows == []


_MIGRATION = (
    Path(__file__).resolve().parent.parent
    / "alembic"
    / "versions"
    / "2026_11_25_ec211_backfill_versions.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("ec211_backfill_versions", _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_revision_id_fits_limit():
    assert len(_load_migration().revision) <= 32


def test_migration_backfills_questions_without_version(wf_db, wf_world):
    inst, author, _ = wf_world
    approved = make_question(wf_db, inst.id, author.id, status="approved")
    edited = make_question(
        wf_db,
        inst.id,
        author.id,
        status="edited",
        reviewed_by=author.id,
        reviewed_at=datetime(2026, 1, 1),
    )
    rejected = make_question(wf_db, inst.id, author.id, status="rejected")
    wf_db.commit()
    assert _versions(wf_db, approved.id) == []

    migration = _load_migration()
    conn = wf_db.connection()
    with Operations.context(MigrationContext.configure(conn)):
        migration.upgrade()
        migration.upgrade()  # idempotent
    wf_db.expire_all()

    for question in (approved, edited, rejected):
        assert [v.version_number for v in _versions(wf_db, question.id)] == [1]
    assert _versions(wf_db, edited.id)[0].review_status == "pending"
    assert _versions(wf_db, edited.id)[0].reviewed_by is None
    assert _versions(wf_db, edited.id)[0].reviewed_at is None
    assert _versions(wf_db, rejected.id)[0].review_status == "rejected"
    (approved_version,) = _versions(wf_db, approved.id)
    assert approved.current_approved_version_id == approved_version.id
    assert edited.current_approved_version_id is None
    assert (
        wf_db.execute(
            text(
                "SELECT count(*) FROM question_reviews qr WHERE NOT EXISTS "
                "(SELECT 1 FROM question_versions qv WHERE qv.question_id = qr.id)"
            )
        ).scalar_one()
        == 0
    )


def _run_migration(db):
    migration = _load_migration()
    with Operations.context(MigrationContext.configure(db.connection())):
        migration.upgrade()
    db.expire_all()


def test_migration_copies_legacy_content_to_version_one(wf_db, wf_world):
    inst, author, reviewer = wf_world
    question = make_question(
        wf_db,
        inst.id,
        author.id,
        status="approved",
        question_text="Inhalt kopieren?",
        options=["x", "y"],
        correct_answer="x",
        explanation="Darum",
        bloom_level=3,
        ln_level=2,
        reviewed_by=reviewer.id,
    )
    wf_db.commit()
    _run_migration(wf_db)
    (v,) = _versions(wf_db, question.id)
    for field in (
        "question_text",
        "options",
        "correct_answer",
        "explanation",
        "topic",
        "difficulty",
        "question_type",
        "bloom_level",
        "ln_level",
        "created_by",
        "reviewed_by",
    ):
        assert getattr(v, field) == getattr(question, field), field


def test_migration_leaves_existing_versions_and_pointers_alone(wf_db, wf_world):
    from services import question_version_service as qvs

    inst, author, _ = wf_world
    # Approved question with two versions: v1 current, v2 open with other text.
    multi = make_question(wf_db, inst.id, author.id, status="approved")
    qvs.ensure_first_version(wf_db, multi)
    wf_db.add(
        QuestionVersion(
            question_id=multi.id,
            version_number=2,
            question_text="ZWEITE FASSUNG",
            question_type="open_ended",
            difficulty="easy",
            topic="Speicher",
            review_status="pending",
            created_by=author.id,
        )
    )
    # Approved question whose single version was already pointed at.
    pointed = make_question(wf_db, inst.id, author.id, status="approved")
    qvs.ensure_first_version(wf_db, pointed)
    # Pending / in_review questions never get an approved pointer.
    pending = make_question(wf_db, inst.id, author.id, status="pending")
    in_review = make_question(wf_db, inst.id, author.id, status="in_review")
    wf_db.commit()
    multi_pointer, pointed_pointer = (
        multi.current_approved_version_id,
        pointed.current_approved_version_id,
    )
    assert multi_pointer and pointed_pointer

    _run_migration(wf_db)

    assert [v.version_number for v in _versions(wf_db, multi.id)] == [1, 2]
    assert _versions(wf_db, multi.id)[1].question_text == "ZWEITE FASSUNG"
    assert multi.current_approved_version_id == multi_pointer
    assert [v.version_number for v in _versions(wf_db, pointed.id)] == [1]
    assert pointed.current_approved_version_id == pointed_pointer
    for question in (pending, in_review):
        assert [v.version_number for v in _versions(wf_db, question.id)] == [1]
        assert question.current_approved_version_id is None
    assert _versions(wf_db, in_review.id)[0].review_status == "in_review"


def test_pool_skips_approved_question_without_current_version(
    wf_db, wf_client, wf_world
):
    """A broken approved question must not turn the pool into a 500."""
    from tests.review_workflow_support import REVIEW

    inst, author, _ = wf_world
    make_question(wf_db, inst.id, author.id, status="approved")
    reader = make_user(wf_db, inst.id, [EDIT, REVIEW, "create_exams"])
    wf_db.commit()
    login(wf_client, reader)
    resp = wf_client.get("/api/v1/exams/approved-questions")
    assert resp.status_code == 200, resp.text
    assert resp.json()["questions"] == []


def test_head_status_column_follows_head_version(wf_db, wf_world):
    """Open version beats approved beats latest; no version yields NULL."""
    from services import question_version_service as qvs

    inst, author, _ = wf_world
    with_open = make_question(wf_db, inst.id, author.id, status="approved")
    qvs.ensure_first_version(wf_db, with_open)
    wf_db.add(
        QuestionVersion(
            question_id=with_open.id,
            version_number=2,
            question_text="offen",
            question_type="open_ended",
            difficulty="easy",
            topic="T",
            review_status="in_review",
            created_by=author.id,
        )
    )
    plain = make_question(wf_db, inst.id, author.id, status="approved")
    qvs.ensure_first_version(wf_db, plain)
    bare = make_question(wf_db, inst.id, author.id, status="approved")
    wf_db.commit()

    status = qvs.head_status_column()
    rows = dict(
        wf_db.query(QuestionReview.id, status)
        .filter(QuestionReview.id.in_([with_open.id, plain.id, bare.id]))
        .all()
    )
    assert rows == {with_open.id: "in_review", plain.id: "approved", bare.id: None}
