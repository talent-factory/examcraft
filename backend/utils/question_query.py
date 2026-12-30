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

Content binding (EXAMCRAFT-204): the content columns (text, topic, type,
difficulty, Bloom/LN level, competency, quality tier, RAG exam) are read from
question versions, selected by ``QuestionListParams.view``:

* ``VIEW_HEAD`` (catalog): the head version (open, else current approved, else
  latest);
* ``VIEW_APPROVED`` (pool): the current approved version.

Every question has a version row (EXAMCRAFT-211: all write paths create version 1
on creation, the migration backfilled the rest), so there is no fallback to the
legacy ``question_reviews`` columns. Identity columns (id, institution, archive,
created_at) stay on ``Content`` (``QuestionReview``); tags, source documents and
the usage counter are keyed by question id.
"""

from dataclasses import dataclass, field
from typing import Iterable, Optional

from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import Query, Session, aliased

from errors import api_error
from models.auth import User
from models.exam import ExamQuestion
from models.question_review import QuestionReview, ReviewStatus
from models.question_version import OPEN_VERSION_STATUSES, QuestionVersion
from services import question_version_service as versions_svc
from models.tag import QuestionTag, Tag
from models.question_review import QuestionSourceDocument
from utils.resource_visibility import counted_link_condition, linked_tag_condition

Content = QuestionReview

VIEW_HEAD = "head"
VIEW_APPROVED = "approved"

# The version a list row shows (head or current approved). Joined once per query
# by ``with_content_version``; a correlated subquery per column and row was 3-5x
# slower in the measurement (docs/research/question-list-index-measurement.md).
ContentVersion = aliased(QuestionVersion, name="content_version")
# At most one open version per question (partial unique index): a 1:1 join.
OpenVersion = aliased(QuestionVersion, name="open_version")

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

# Statuses of the catalog filter: the version statuses plus the legacy "edited"
# (kept for backward compatibility with clients; filters like "pending").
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
    # Which version the content columns and the status refer to
    # (EXAMCRAFT-189/204): ``VIEW_HEAD`` for the catalog, ``VIEW_APPROVED`` for
    # the pool. ``status`` is only meaningful with ``VIEW_HEAD``.
    view: str = VIEW_APPROVED
    # Catalog only (EXAMCRAFT-202): has / has no current approved version,
    # independent of the head version. ``None`` = no filter.
    has_approved_version: Optional[bool] = None
    # Catalog only (EXAMCRAFT-202): has / has no open version (pending or
    # in_review). With ``has_approved_version=True`` this is "new version".
    has_open_version: Optional[bool] = None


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


def _parse_bool(raw: Optional[str]) -> Optional[bool]:
    """``true`` / ``false`` (any case) -> bool; absent -> ``None``; else ValueError."""
    if raw is None:
        return None
    value = raw.strip().lower()
    if value in ("true", "false"):
        return value == "true"
    raise ValueError(raw)


def parse_has_approved_version(raw: Optional[str], locale: str) -> Optional[bool]:
    """``true`` / ``false`` (any case); a given but invalid value is a coded 422."""
    try:
        return _parse_bool(raw)
    except ValueError:
        raise api_error(422, "questions_has_approved_version_invalid", locale) from None


def parse_has_open_version(raw: Optional[str], locale: str) -> Optional[bool]:
    """``true`` / ``false`` (any case); a given but invalid value is a coded 422."""
    try:
        return _parse_bool(raw)
    except ValueError:
        raise api_error(422, "questions_has_open_version_invalid", locale) from None


def with_content_version(query: Query, view: str) -> Query:
    """Outer-join the version the content columns are read from (1:1)."""
    if view == VIEW_HEAD:
        query = query.outerjoin(
            OpenVersion,
            and_(
                OpenVersion.question_id == Content.id,
                OpenVersion.review_status.in_(OPEN_VERSION_STATUSES),
            ),
        )
        on = ContentVersion.id == versions_svc.head_version_id(OpenVersion.id)
    else:
        on = ContentVersion.id == Content.current_approved_version_id
    return query.outerjoin(ContentVersion, on)


def _content(name: str):
    """Content column ``name`` of the joined version."""
    return getattr(ContentVersion, name)


def live_tag_counts(db: Session, tag_ids: Iterable[int]) -> dict[int, int]:
    """Number of questions per tag; tags without questions are missing."""
    tag_ids = set(tag_ids)
    if not tag_ids:
        return {}
    rows = (
        db.query(QuestionTag.tag_id, func.count(QuestionTag.question_id))
        .join(Tag, Tag.id == QuestionTag.tag_id)
        .join(QuestionReview, QuestionReview.id == QuestionTag.question_id)
        .filter(
            QuestionTag.tag_id.in_(tag_ids),
            counted_link_condition(QuestionReview.institution_id),
        )
        .group_by(QuestionTag.tag_id)
        .all()
    )
    return {tag_id: count for tag_id, count in rows}


def apply_filters(
    query: Query, params: QuestionListParams, db: Session, user: User
) -> Query:
    """AND-combine all filters on top of the caller's base query.

    Joins the content version (see ``with_content_version``); ``apply_sort``
    expects a query returned by this function.
    """
    query = with_content_version(query, params.view)
    if params.status:
        if params.view == VIEW_HEAD:
            status = "pending" if params.status == "edited" else params.status
            query = query.filter(ContentVersion.review_status == status)
        else:
            query = query.filter(Content.review_status == params.status)
    if params.exam_id:
        query = query.filter(_content("exam_id") == params.exam_id)
    if params.has_approved_version is not None:
        approved = Content.current_approved_version_id
        query = query.filter(
            approved.isnot(None) if params.has_approved_version else approved.is_(None)
        )
    if params.has_open_version is not None:
        has_open = (
            db.query(QuestionVersion.id)
            .filter(
                QuestionVersion.question_id == Content.id,
                QuestionVersion.review_status.in_(OPEN_VERSION_STATUSES),
            )
            .exists()
        )
        query = query.filter(has_open if params.has_open_version else ~has_open)
    if params.archived_only:
        query = query.filter(Content.archived_at.isnot(None))
    elif not params.include_archived:
        query = query.filter(Content.archived_at.is_(None))

    if params.topic:
        query = query.filter(
            _content("topic").ilike(
                f"%{escape_like(params.topic)}%", escape=_LIKE_ESCAPE
            )
        )
    if params.difficulty:
        query = query.filter(_content("difficulty") == params.difficulty)
    if params.bloom_level:
        query = query.filter(_content("bloom_level") == params.bloom_level)
    if params.question_type:
        query = query.filter(_content("question_type") == params.question_type)
    if params.ln_level:
        query = query.filter(_content("ln_level") == params.ln_level)
    if params.competency_id:
        query = query.filter(_content("competency_id") == params.competency_id)
    if params.quality_tier:
        query = query.filter(_content("quality_tier") == params.quality_tier)

    if params.search:
        pattern = f"%{escape_like(params.search)}%"
        conditions = [_content("question_text").ilike(pattern, escape=_LIKE_ESCAPE)]
        question_id = _parse_question_id(params.search)
        if question_id is not None:
            conditions.append(Content.id == question_id)
        query = query.filter(or_(*conditions))

    if params.tag_ids:
        query = query.filter(
            Content.id.in_(
                db.query(QuestionTag.question_id)
                .join(Tag, Tag.id == QuestionTag.tag_id)
                .join(QuestionReview, QuestionReview.id == QuestionTag.question_id)
                .filter(
                    QuestionTag.tag_id.in_(params.tag_ids),
                    linked_tag_condition(user, QuestionReview.institution_id),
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
    """Order by ``sort``; ties are always broken by ``id`` (stable paging).

    ``query`` must come from ``apply_filters`` (it carries the version join).
    """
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
        difficulty = _content("difficulty")
        rank = case(
            (difficulty == "easy", 1),
            (difficulty == "medium", 2),
            (difficulty == "hard", 3),
            else_=4,
        )
        return query.order_by(rank.asc(), Content.created_at.desc(), Content.id.desc())
    if sort == "bloom":
        bloom = _content("bloom_level")
        return query.order_by(
            bloom.is_(None).asc(),
            bloom.asc(),
            Content.created_at.desc(),
            Content.id.desc(),
        )
    if sort == "oldest":
        return query.order_by(Content.created_at.asc(), Content.id.asc())
    return query.order_by(Content.created_at.desc(), Content.id.desc())


def run_list_query(
    base_query: Query, params: QuestionListParams, db: Session, user: User
) -> tuple[int, list[QuestionReview]]:
    """Filter, count, sort and paginate. Returns ``(total, rows)``.

    ``user`` decides which tags can be filtered by, not which rows are found.
    """
    query = apply_filters(base_query, params, db, user)
    total = query.count()
    rows = (
        apply_sort(query, params.sort, db)
        .limit(params.limit)
        .offset(params.offset)
        .all()
    )
    return total, rows
