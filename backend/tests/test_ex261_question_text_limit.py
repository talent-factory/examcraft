"""EXAMCRAFT-261: question_text limit is aligned with the AI assistant (20000)."""

import pytest
from pydantic import ValidationError

from models.question_version import QuestionVersion
from tests.review_workflow_support import BASE, login, make_question
from api.question_review import (
    QUESTION_TEXT_MAX_LENGTH,
    QuestionReviewCreate,
    QuestionReviewUpdate,
    QuestionVersionCreate,
)

_CREATE_BASE = {
    "question_type": "open_ended",
    "difficulty": "medium",
    "topic": "Topic",
}


def _build(model, text):
    if model is QuestionReviewCreate:
        return model(question_text=text, **_CREATE_BASE)
    return model(question_text=text)


ALL_MODELS = [QuestionReviewCreate, QuestionReviewUpdate, QuestionVersionCreate]


def test_limit_matches_ai_assistant():
    assert QUESTION_TEXT_MAX_LENGTH == 20000


@pytest.mark.parametrize("model", ALL_MODELS)
def test_text_at_limit_is_accepted(model):
    assert len(_build(model, "x" * QUESTION_TEXT_MAX_LENGTH).question_text) == (
        QUESTION_TEXT_MAX_LENGTH
    )


@pytest.mark.parametrize("model", ALL_MODELS)
def test_text_above_old_limit_is_accepted(model):
    # 4019 chars + an extended AI proposal used to fail with 422 above 5000.
    assert _build(model, "x" * 6000)


@pytest.mark.parametrize("model", ALL_MODELS)
def test_text_above_limit_is_rejected(model):
    with pytest.raises(ValidationError) as exc:
        _build(model, "x" * (QUESTION_TEXT_MAX_LENGTH + 1))
    assert exc.value.errors()[0]["type"] == "string_too_long"


def _heads(db, question_id):
    db.expire_all()
    return (
        db.query(QuestionVersion)
        .filter(QuestionVersion.question_id == question_id)
        .order_by(QuestionVersion.version_number)
        .all()
    )


def test_edit_endpoint_persists_long_text(wf_db, wf_client, wf_world):
    inst, author, _reviewer = wf_world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, author)
    long_text = "x" * 6000
    resp = wf_client.put(f"{BASE}/{q.id}/edit", json={"question_text": long_text})
    assert resp.status_code == 200, resp.text
    assert _heads(wf_db, q.id)[-1].question_text == long_text


def test_edit_endpoint_rejects_text_above_limit(wf_db, wf_client, wf_world):
    inst, author, _reviewer = wf_world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, author)
    before = _heads(wf_db, q.id)[-1].question_text
    resp = wf_client.put(
        f"{BASE}/{q.id}/edit",
        json={"question_text": "x" * (QUESTION_TEXT_MAX_LENGTH + 1)},
    )
    assert resp.status_code == 422
    assert _heads(wf_db, q.id)[-1].question_text == before
