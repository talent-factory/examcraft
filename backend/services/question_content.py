"""Read access to question content (EXAMCRAFT-217).

The content of a question lives in ``question_versions``; the content columns
of ``question_reviews`` are no longer written (``question_version_service.
create_question`` and the workflow only fill the versions). The *effective*
version is the current approved version, otherwise the latest one. Readers use
this module instead of the content columns, so those can be dropped.

The content columns are gone (EXAMCRAFT-207); every question has version 1
from the moment it is created (EXAMCRAFT-211).
"""

from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Query, aliased
from sqlalchemy.sql.elements import ColumnElement

from models.question_review import QuestionReview
from models.question_version import QuestionVersion


def effective_version(question: QuestionReview) -> Optional[QuestionVersion]:
    """Current approved version, else the latest one (None without versions)."""
    if question.current_approved_version_id is not None:
        for version in question.versions:
            if version.id == question.current_approved_version_id:
                return version
    return question.versions[-1] if question.versions else None


def content_of(question: QuestionReview) -> QuestionVersion:
    """The effective version of ``question`` (carries the content fields).

    Raises ``LookupError`` for a question without any version, which cannot
    exist since version 1 is created together with the question.
    """
    version = effective_version(question)
    if version is None:
        raise LookupError(f"Question {question.id} has no version")
    return version


def join_effective_version(query: Query) -> tuple[Query, Any]:
    """Outer-join the effective version of every ``QuestionReview`` row.

    Returns the extended query and the alias; read filter columns through
    ``effective_column(alias, "topic")``.
    """
    # A pointer to a missing version falls back to the latest one, like
    # ``effective_version``.
    approved_id = (
        select(QuestionVersion.id)
        .where(QuestionVersion.id == QuestionReview.current_approved_version_id)
        .correlate(QuestionReview)
        .scalar_subquery()
    )
    latest_version_id = (
        select(QuestionVersion.id)
        .where(QuestionVersion.question_id == QuestionReview.id)
        .order_by(QuestionVersion.version_number.desc())
        .limit(1)
        .correlate(QuestionReview)
        .scalar_subquery()
    )
    effective = aliased(QuestionVersion)
    query = query.outerjoin(
        effective,
        effective.id == func.coalesce(approved_id, latest_version_id),
    )
    return query, effective


def effective_column(effective: Any, name: str) -> ColumnElement:
    """Column ``name`` of the effective version (NULL without any version)."""
    return getattr(effective, name)
