"""Permission and monthly quota on the endpoints that create questions.

The generator is always mocked, so no test reaches an LLM.
"""

from unittest.mock import AsyncMock, patch

import pytest

import main
from models.auth import AuditLog
from models.question_review import QuestionReview
from services.audit_service import AuditService
from tests.review_workflow_support import (
    BASE,
    EDIT,
    REVIEW,
    login,
    make_question,
    make_user,
)

GENERATE = f"{BASE}/generate"
CREATE = "create_questions"


@pytest.fixture()
def generator():
    """Mocked generator that returns as many questions as requested."""

    async def _generate(question_count, **_kwargs):
        return [
            {"question": f"Frage {i}?", "type": "open_ended"}
            for i in range(question_count)
        ]

    generate = AsyncMock(side_effect=_generate)
    with patch.object(main, "get_claude_service") as get_service:
        get_service.return_value.generate_questions = generate
        yield generate


def _generate(client, count):
    return client.post(GENERATE, json={"topic": "Heaps", "num_questions": count})


def _create(client):
    return client.post(
        f"{BASE}/review",
        json={
            "question_text": "Was ist ein Stack-Speicher?",
            "question_type": "open_ended",
            "difficulty": "easy",
            "topic": "Speicher",
        },
    )


def _count(db, institution_id):
    db.expire_all()
    return db.query(QuestionReview).filter_by(institution_id=institution_id).count()


def _login_with(db, client, inst, perms, *, limit=1000, existing=0, superuser=False):
    """Log in a new user; the institution holds ``existing`` of ``limit`` questions."""
    user = make_user(db, inst.id, perms)
    user.is_superuser = superuser
    inst.max_questions_per_month = limit
    for _ in range(existing):
        make_question(db, inst.id, user.id)
    db.commit()
    login(client, user)
    return user


@pytest.mark.parametrize("perms", [[], ["view_questions"], [EDIT, REVIEW]])
def test_generate_requires_create_questions(
    wf_db, wf_client, wf_world, generator, perms
):
    inst, _, _ = wf_world
    _login_with(wf_db, wf_client, inst, perms)

    resp = _generate(wf_client, 2)

    assert resp.status_code == 403, resp.text
    assert resp.json()["error_code"] == "auth_permission_required"
    generator.assert_not_awaited()
    assert _count(wf_db, inst.id) == 0


def test_generate_rejects_batch_above_monthly_limit(
    wf_db, wf_client, wf_world, generator
):
    inst, _, _ = wf_world
    _login_with(wf_db, wf_client, inst, [CREATE], limit=5, existing=3)

    resp = _generate(wf_client, 3)

    assert resp.status_code == 403, resp.text
    assert resp.json()["error_code"] == "tenant_question_limit_reached"
    generator.assert_not_awaited()
    assert _count(wf_db, inst.id) == 3


@pytest.mark.parametrize("limit", [5, -1])
def test_generate_allows_batch_within_monthly_limit(
    wf_db, wf_client, wf_world, generator, limit
):
    inst, _, _ = wf_world
    _login_with(wf_db, wf_client, inst, [CREATE], limit=limit, existing=3)

    resp = _generate(wf_client, 2)

    assert resp.status_code == 200, resp.text
    assert resp.json()["count"] == 2
    assert _count(wf_db, inst.id) == 5


def test_generate_stores_at_most_the_requested_count(
    wf_db, wf_client, wf_world, generator
):
    inst, _, _ = wf_world
    _login_with(wf_db, wf_client, inst, [CREATE], limit=5, existing=3)
    generator.side_effect = None
    generator.return_value = [
        {"question": f"Frage {i}?", "type": "open_ended"} for i in range(4)
    ]

    resp = _generate(wf_client, 2)

    assert resp.status_code == 200, resp.text
    assert resp.json()["count"] == 2
    assert _count(wf_db, inst.id) == 5


def test_generate_requires_institution(wf_db, wf_client, wf_world, generator):
    inst, _, _ = wf_world
    user = _login_with(wf_db, wf_client, inst, [CREATE])

    with patch.object(type(user), "institution", None):
        resp = _generate(wf_client, 1)

    assert resp.status_code == 403, resp.text
    assert resp.json()["error_code"] == "rag_no_institution"
    generator.assert_not_awaited()


def test_generate_superuser_override_is_audited(wf_db, wf_client, wf_world, generator):
    inst, _, _ = wf_world
    user = _login_with(wf_db, wf_client, inst, [], limit=0, superuser=True)

    resp = _generate(wf_client, 1)

    assert resp.status_code == 200, resp.text
    assert _count(wf_db, inst.id) == 1
    (entry,) = (
        wf_db.query(AuditLog)
        .filter_by(user_id=user.id, action=AuditService.ACTION_SUPERUSER_BYPASS)
        .all()
    )
    assert "override_question_limit" in str(entry.additional_data)


def test_create_api_requires_create_questions(wf_db, wf_client, wf_world):
    inst, _, _ = wf_world
    _login_with(wf_db, wf_client, inst, [EDIT, REVIEW])

    resp = _create(wf_client)

    assert resp.status_code == 403, resp.text
    assert resp.json()["error_code"] == "auth_permission_required"
    assert _count(wf_db, inst.id) == 0


def test_create_api_counts_the_new_question(wf_db, wf_client, wf_world):
    inst, _, _ = wf_world
    _login_with(wf_db, wf_client, inst, [CREATE], limit=2, existing=1)

    assert _create(wf_client).status_code == 201
    resp = _create(wf_client)

    assert resp.status_code == 403, resp.text
    assert resp.json()["error_code"] == "tenant_question_limit_reached"
    assert _count(wf_db, inst.id) == 2
