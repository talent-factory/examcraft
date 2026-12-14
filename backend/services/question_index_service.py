"""Semantic question index (EXAMCRAFT-16).

Keeps the approved questions in their own vector collection and finds similar
ones. The vector store is a Premium capability: ``get_vector_service()`` returns
a placeholder in Core, so every function here degrades to "index unavailable"
instead of raising.

The index holds only IDs. Content, visibility and status always come from the
database, so a stale index entry can never leak a question the user may not see.
"""

import logging
from typing import Any, Optional

from sqlalchemy.orm import Session, selectinload

from models.auth import User
from models.question_review import QuestionReview, ReviewStatus
from services import question_version_service as qvs
from services.vector_service_factory import get_vector_service
from utils.question_visibility import filter_questions_for_user

logger = logging.getLogger(__name__)

# Candidates fetched per hit wanted: the DB post-filter (visibility, archive,
# status) drops some of them.
_OVERFETCH_FACTOR = 4


class IndexUnavailableError(RuntimeError):
    """No vector service with question support, or the search failed."""


def get_question_index() -> Optional[Any]:
    """The vector service if it can index questions, else ``None``."""
    service = get_vector_service()
    if all(
        hasattr(service, name)
        for name in ("upsert_question", "delete_question", "search_questions")
    ):
        return service
    return None


def indexable_text(question: QuestionReview) -> Optional[str]:
    """Text to embed, or ``None`` if the question does not belong in the index.

    Only approved, non-archived questions are indexed.
    """
    if question.archived_at is not None:
        return None
    if question.review_status != ReviewStatus.APPROVED.value:
        return None
    version = qvs.get_current_approved_version(question)
    if version is None or not (version.question_text or "").strip():
        return None
    return version.question_text


async def sync_question(db: Session, question_id: int) -> str:
    """Bring the index entry of one question in line with the database.

    Returns ``"indexed"``, ``"removed"`` or ``"unavailable"``. Idempotent.
    """
    index = get_question_index()
    if index is None:
        return "unavailable"
    question = (
        db.query(QuestionReview)
        .options(selectinload(QuestionReview.versions))
        .filter(QuestionReview.id == question_id)
        .first()
    )
    text = indexable_text(question) if question is not None else None
    if question is None or text is None:
        await index.delete_question(question_id)
        return "removed"
    await index.upsert_question(question.id, text, question.institution_id)
    return "indexed"


async def find_similar(
    db: Session, user: User, question: QuestionReview, limit: int = 5
) -> list[tuple[QuestionReview, float]]:
    """Questions similar to ``question``, best match first.

    The tenant filter runs in the vector query, visibility, archive and status
    run against the database afterwards.

    Raises:
        IndexUnavailableError: no index, or the vector search failed.
    """
    index = get_question_index()
    if index is None:
        raise IndexUnavailableError("Question index is not available")
    version = qvs.get_current_approved_version(question)
    text = version.question_text if version is not None else None
    if not text or not text.strip():
        return []
    try:
        hits = await index.search_questions(
            text,
            question.institution_id,
            limit=limit * _OVERFETCH_FACTOR,
            exclude_question_id=question.id,
        )
    except Exception as exc:
        raise IndexUnavailableError(str(exc)) from exc
    if not hits:
        return []
    scores = dict(hits)
    visible = filter_questions_for_user(
        db.query(QuestionReview)
        .options(selectinload(QuestionReview.versions))
        .filter(
            QuestionReview.id.in_(scores),
            QuestionReview.review_status == ReviewStatus.APPROVED.value,
            QuestionReview.archived_at.is_(None),
        ),
        user,
        db,
    ).all()
    visible.sort(key=lambda q: scores[q.id], reverse=True)
    return [(q, scores[q.id]) for q in visible[:limit]]
