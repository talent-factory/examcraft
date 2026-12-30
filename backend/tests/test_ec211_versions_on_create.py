"""EXAMCRAFT-211: every new question gets version 1 on creation.

One test per write path (create API, generation task, ``/questions/generate``)
plus the backfill migration for questions that still have no version row.
"""

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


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


def _versions(db, question_id):
    db.expire_all()
    return (
        db.query(QuestionVersion)
        .filter(QuestionVersion.question_id == question_id)
        .order_by(QuestionVersion.version_number)
        .all()
    )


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


def test_generate_endpoint_writes_version_one(wf_db, wf_client, wf_world):
    inst, _, _ = wf_world
    author = make_user(wf_db, inst.id, ["create_questions"])
    wf_db.commit()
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


def test_approved_question_created_with_version_points_at_it(wf_db, wf_world):
    inst, author, _ = wf_world
    question = make_question(wf_db, inst.id, author.id, status="approved")
    wf_db.commit()
    (version,) = _versions(wf_db, question.id)
    assert question.current_approved_version_id == version.id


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


def test_pool_skips_approved_question_without_current_version(
    wf_db, wf_client, wf_world
):
    """A broken approved question must not turn the pool into a 500."""
    from tests.review_workflow_support import REVIEW

    inst, author, _ = wf_world
    broken = make_question(wf_db, inst.id, author.id, status="approved")
    broken.current_approved_version_id = None
    reader = make_user(wf_db, inst.id, [EDIT, REVIEW, "create_exams"])
    wf_db.commit()
    login(wf_client, reader)
    resp = wf_client.get("/api/v1/exams/approved-questions")
    assert resp.status_code == 200, resp.text
    assert resp.json()["questions"] == []


def test_head_status_column_follows_head_version(wf_db, wf_world):
    """Open version beats approved beats latest."""
    from services import question_version_service as qvs

    inst, author, _ = wf_world
    with_open = make_question(wf_db, inst.id, author.id, status="approved")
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
    wf_db.commit()

    status = qvs.head_status_column()
    rows = dict(
        wf_db.query(QuestionReview.id, status)
        .filter(QuestionReview.id.in_([with_open.id, plain.id]))
        .all()
    )
    assert rows == {with_open.id: "in_review", plain.id: "approved"}
