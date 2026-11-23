"""Shared query builder for question lists (EXAMCRAFT-194).

Both list endpoints build on this module:

* the pool ``GET /exams/approved-questions`` (base filter: approved, not
  archived, ``filter_questions_for_user``), and
* the catalog ``GET /questions/review`` (base filter: ``TenantFilter`` only).

The caller supplies the *base query* (visibility and tenant rules stay with the
caller, see ``utils/question_visibility.py``). This module only adds search,
filters, sorting and pagination, so both routes apply the same search, filter,
sort and paging semantics. The result sets still differ by the caller's base
filter (pool: approved and visible; catalog: tenant scope only).

Content binding: all content columns (text, topic, difficulty, ...) are read
through ``Content``. Today that is ``QuestionReview``, which is still the source
of truth for the running application (see the transition note in
``models/question_version.py``). When the read paths switch to versions
(EXAMCRAFT-175 / EXAMCRAFT-189), ``Content`` and the id-keyed subqueries in
``apply_filters`` / ``apply_sort`` (tags, source documents, usage) must be
adapted together. The usage counter is keyed by ``ExamQuestion.question_id``.
"""

from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy import case, func, or_
from sqlalchemy.orm import Query, Session

from errors import api_error
from models.exam import ExamQuestion
from models.question_review import QuestionReview, ReviewStatus
from models.tag import QuestionTag
from models.question_review import QuestionSourceDocument

Content = QuestionReview

ALLOWED_LIMITS = (25, 50, 100)
DEFAULT_LIMIT = 50

SORT_NEWEST = "newest"
ALLOWED_SORTS = (
    "newest",
    "oldest",
    "most_used",
    "least_used",
    "difficulty",
    "bloom",
)

# Statuses currently stored on QuestionReview (incl. legacy "edited", kept for
# backward compatibility with clients) plus "withdrawn" from the version model
# (EXAMCRAFT-192). "withdrawn" matches nothing until the read paths switch.
CATALOG_STATUSES = tuple(s.value for s in ReviewStatus) + ("withdrawn",)

_LIKE_ESCAPE = "\\"


def escape_like(term: str) -> str:
    """Escape ``%``, ``_`` and the escape character so they match literally."""
    return (
        term.replace(_LIKE_ESCAPE, _LIKE_ESCAPE * 2)
        .replace("%", _LIKE_ESCAPE + "%")
        .replace("_", _LIKE_ESCAPE + "_")
    )


def _parse_question_id(term: str) -> Optional[int]:
    """«#412» or «412» -> 412, otherwise None."""
    candidate = term.strip().lstrip("#")
    if candidate.isascii() and candidate.isdigit() and len(candidate) <= 9:
        return int(candidate)
    return None


def _parse_ids(raw: Optional[str]) -> list[int]:
    """Valid IDs of a comma-separated list; other tokens are dropped.

    ASCII digits only and at most 9 digits (fits a Postgres INTEGER);
    ``str.isdigit`` alone accepts Unicode digits that ``int()`` rejects.
    """
    if not raw:
        return []
    tokens = (i.strip() for i in raw.split(","))
    return [int(i) for i in tokens if i.isascii() and i.isdigit() and len(i) <= 9]


@dataclass
class QuestionListParams:
    """Parameters of a list query shared by pool and catalog.

    This class does not validate. Callers must run ``validate_paging_and_sort``,
    ``validate_status`` and the ``parse_*_ids`` helpers first. The catalog-only
    fields below must stay at their defaults for the pool.
    """

    search: Optional[str] = None
    topic: Optional[str] = None
    difficulty: Optional[str] = None
    bloom_level: Optional[int] = None
    question_type: Optional[str] = None
    ln_level: Optional[int] = None
    competency_id: Optional[int] = None
    quality_tier: Optional[str] = None
    tag_ids: list[int] = field(default_factory=list)
    document_ids: list[int] = field(default_factory=list)
    unused: bool = False
    sort: str = SORT_NEWEST
    limit: int = DEFAULT_LIMIT
    offset: int = 0
    # Catalog only (the pool fixes these in its base filter).
    status: Optional[str] = None
    exam_id: Optional[str] = None
    include_archived: bool = False
    archived_only: bool = False


def validate_paging_and_sort(limit: int, sort: str, locale: str) -> None:
    """Raise a coded 422 for a page size or sort order outside the contract."""
    if limit not in ALLOWED_LIMITS:
        raise api_error(
            422,
            "questions_limit_invalid",
            locale,
            allowed=", ".join(str(v) for v in ALLOWED_LIMITS),
        )
    if sort not in ALLOWED_SORTS:
        raise api_error(
            422,
            "questions_sort_invalid",
            locale,
            allowed=", ".join(ALLOWED_SORTS),
        )


def parse_tag_ids(raw: Optional[str], locale: str) -> list[int]:
    """Comma-separated tag IDs; a given but fully invalid value is a 422."""
    if not raw:
        return []
    parsed = _parse_ids(raw)
    if not parsed:
        raise api_error(422, "exams_tag_ids_invalid", locale)
    return parsed


def parse_document_ids(raw: Optional[str], locale: str) -> list[int]:
    """Comma-separated document IDs; a given but fully invalid value is a 422.

    Without this the filter would be skipped silently and the caller would get
    the unfiltered list.
    """
    if not raw:
        return []
    parsed = _parse_ids(raw)
    if not parsed:
        raise api_error(422, "questions_document_ids_invalid", locale)
    return parsed


def validate_status(status: Optional[str], locale: str) -> None:
    if status is not None and status not in CATALOG_STATUSES:
        raise api_error(
            422,
            "questions_status_invalid",
            locale,
            allowed=", ".join(CATALOG_STATUSES),
        )


def apply_filters(query: Query, params: QuestionListParams, db: Session) -> Query:
    """AND-combine all filters on top of the caller's base query."""
    if params.status:
        query = query.filter(Content.review_status == params.status)
    if params.exam_id:
        query = query.filter(Content.exam_id == params.exam_id)
    if params.archived_only:
        query = query.filter(Content.archived_at.isnot(None))
    elif not params.include_archived:
        query = query.filter(Content.archived_at.is_(None))

    if params.topic:
        query = query.filter(
            Content.topic.ilike(f"%{escape_like(params.topic)}%", escape=_LIKE_ESCAPE)
        )
    if params.difficulty:
        query = query.filter(Content.difficulty == params.difficulty)
    if params.bloom_level:
        query = query.filter(Content.bloom_level == params.bloom_level)
    if params.question_type:
        query = query.filter(Content.question_type == params.question_type)
    if params.ln_level:
        query = query.filter(Content.ln_level == params.ln_level)
    if params.competency_id:
        query = query.filter(Content.competency_id == params.competency_id)
    if params.quality_tier:
        query = query.filter(Content.quality_tier == params.quality_tier)

    if params.search:
        pattern = f"%{escape_like(params.search)}%"
        conditions = [Content.question_text.ilike(pattern, escape=_LIKE_ESCAPE)]
        question_id = _parse_question_id(params.search)
        if question_id is not None:
            conditions.append(Content.id == question_id)
        query = query.filter(or_(*conditions))

    if params.tag_ids:
        query = query.filter(
            Content.id.in_(
                db.query(QuestionTag.question_id).filter(
                    QuestionTag.tag_id.in_(params.tag_ids)
                )
            )
        )
    if params.document_ids:
        query = query.filter(
            Content.id.in_(
                db.query(QuestionSourceDocument.question_id)
                .filter(QuestionSourceDocument.document_id.in_(params.document_ids))
                .distinct()
            )
        )
    if params.unused:
        query = query.filter(
            ~db.query(ExamQuestion.id)
            .filter(ExamQuestion.question_id == Content.id)
            .exists()
        )
    return query


def apply_sort(query: Query, sort: str, db: Session) -> Query:
    """Order by ``sort``; ties are always broken by ``id`` (stable paging)."""
    if sort in ("most_used", "least_used"):
        usage_sq = (
            db.query(
                ExamQuestion.question_id.label("qid"),
                func.count(ExamQuestion.id).label("uses"),
            )
            .group_by(ExamQuestion.question_id)
            .subquery()
        )
        uses = func.coalesce(usage_sq.c.uses, 0)
        query = query.outerjoin(usage_sq, usage_sq.c.qid == Content.id)
        return query.order_by(
            uses.desc() if sort == "most_used" else uses.asc(),
            Content.created_at.desc(),
            Content.id.desc(),
        )
    if sort == "difficulty":
        rank = case(
            (Content.difficulty == "easy", 1),
            (Content.difficulty == "medium", 2),
            (Content.difficulty == "hard", 3),
            else_=4,
        )
        return query.order_by(rank.asc(), Content.created_at.desc(), Content.id.desc())
    if sort == "bloom":
        return query.order_by(
            Content.bloom_level.is_(None).asc(),
            Content.bloom_level.asc(),
            Content.created_at.desc(),
            Content.id.desc(),
        )
    if sort == "oldest":
        return query.order_by(Content.created_at.asc(), Content.id.asc())
    return query.order_by(Content.created_at.desc(), Content.id.desc())


def run_list_query(
    base_query: Query, params: QuestionListParams, db: Session
) -> tuple[int, list[QuestionReview]]:
    """Filter, count, sort and paginate. Returns ``(total, rows)``."""
    query = apply_filters(base_query, params, db)
    total = query.count()
    rows = (
        apply_sort(query, params.sort, db)
        .limit(params.limit)
        .offset(params.offset)
        .all()
    )
    return total, rows
