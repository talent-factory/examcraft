"""
Question Review API Endpoints for ExamCraft AI
Implements review workflow for generated exam questions
"""

from typing import Any, Dict, Iterable, List, Optional
from fastapi import APIRouter, HTTPException, Depends, Query, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload
from datetime import datetime

from utils.question_options import normalize_options
from utils.question_query import (
    live_tag_counts,
    VIEW_HEAD,
    QuestionListParams,
    parse_document_ids,
    parse_has_approved_version,
    parse_has_open_version,
    parse_tag_ids,
    run_list_query,
    validate_paging_and_sort,
    validate_status,
)

from database import get_db
from models.question_review import (
    QuestionReview,
    QuestionReviewVisibility,
    ReviewComment,
    ReviewHistory,
    ReviewStatus,
)
from models.auth import Institution, User
from models.question_version import (
    OPEN_VERSION_STATUSES,
    QuestionVersion,
    QuestionVersionStatus,
)
from models.tag import Tag, QuestionTag
from services import question_version_service as versions_svc
from services.question_content import content_of
from tasks.question_index_tasks import enqueue_question_sync
from api.tags import TagOut
from schemas.generation_metadata import GenerationMetadata
from services.audit_service import AuditService
from services.question_check_service import check_question
from services.question_quota import count_questions, reserve_questions
from services.org_unit_service import get_user_accessible_org_unit_ids
from services.translation_service import DEFAULT_LOCALE, get_request_locale, t
from utils.auth_utils import get_current_active_user, require_permission
from utils.resource_visibility import (
    linked_tag_condition,
    shared_tag_condition,
    visible_linked_tags,
)
from utils.tenant_utils import TenantFilter, get_tenant_context
import logging
from errors import api_error
from errors import AppHTTPException

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/questions", tags=["Question Review"])


def _serialize_tag(tag: Tag, usage_count: int) -> dict:
    return {
        "id": tag.id,
        "name": tag.name,
        "institution_id": tag.institution_id,
        "scope": tag.scope,
        "usage_count": usage_count,
        "is_archived": tag.is_archived,
    }


def _serialize_competency(question: Any) -> dict | None:
    """TF-400: brief of the assessed competency (HK) for display.

    None if the question has no competency assigned (legacy data or a code
    with no match). ``module_code`` comes from the associated framework.
    """
    competency = question.competency
    if competency is None:
        return None
    framework = competency.framework
    return {
        "id": competency.id,
        "code": competency.code,
        "title": competency.title,
        "framework_id": competency.framework_id,
        "module_code": framework.module_code if framework else None,
    }


def _question_to_dict(
    question: QuestionReview, viewer: User, counts: dict[int, int] | None = None
) -> dict:
    """Convert QuestionReview to dict (without reviewer lookup).

    EXAMCRAFT-189: content and review status come from the *head* version (the
    open one, else the current approved one, else the latest); questions that
    Every question has a version (EXAMCRAFT-207).
    """
    counts = counts or {}
    head = versions_svc.head_version(question)
    if head is None:
        raise LookupError(f"Question {question.id} has no version")
    data = _question_columns(question, head, viewer, counts)
    data["version_id"] = head.id
    data["version_number"] = head.version_number
    data["current_approved_version_id"] = question.current_approved_version_id
    data["review_status"] = head.review_status
    data["reviewed_by"] = head.reviewed_by
    data["reviewed_at"] = head.reviewed_at
    return data


def _question_columns(
    question: QuestionReview, content: Any, viewer: User, counts: dict[int, int]
) -> dict:
    """Question row as dict; ``content`` supplies the content fields."""
    return {
        "id": question.id,
        "question_text": content.question_text,
        "question_type": content.question_type,
        "options": content.options,
        "correct_answer": content.correct_answer,
        "explanation": content.explanation,
        "difficulty": content.difficulty,
        "topic": content.topic,
        "language": content.language,
        "source_chunks": content.source_chunks,
        "source_documents": content.source_documents,
        "confidence_score": content.confidence_score,
        "bloom_level": content.bloom_level,
        "estimated_time_minutes": content.estimated_time_minutes,
        "quality_tier": content.quality_tier,
        "generation_metadata": content.generation_metadata,
        "review_status": question.review_status,
        "reviewed_by": question.reviewed_by,
        "reviewed_at": question.reviewed_at,
        "exam_id": content.exam_id,
        "archived_at": question.archived_at,
        "archived_by": question.archived_by,
        "archive_reason": question.archive_reason,
        "created_at": question.created_at,
        "updated_at": question.updated_at,
        "tags": [
            _serialize_tag(t, counts.get(t.id, 0))
            for t in visible_linked_tags(question.tags, viewer, question.institution_id)
        ],
        # TF-400: assessed competency + LN level (shown in the
        # review queue/detail). None for questions without a competency link.
        "competency_id": content.competency_id,
        "ln_level": content.ln_level,
        "competency": _serialize_competency(content),
        # TF-642: question pool visibility — informational here (the review
        # queue does not filter by it, see utils/question_visibility.py).
        "visibility": (
            question.visibility.value if question.visibility is not None else None
        ),
        "org_unit_id": question.org_unit_id,
    }


def _attach_reviewer_info(question: QuestionReview, db: Session, viewer: User) -> dict:
    """Convert QuestionReview to dict with reviewer_info joined."""
    counts = live_tag_counts(db, [t.id for t in question.tags])
    data = _question_to_dict(question, viewer, counts)
    if data["reviewed_by"]:
        reviewer = db.query(User).filter(User.id == data["reviewed_by"]).first()
        if reviewer:
            data["reviewer_info"] = {
                "id": reviewer.id,
                "first_name": reviewer.first_name,
                "last_name": reviewer.last_name,
            }
        else:
            logger.warning(
                "Reviewer user_id=%s not found for question_id=%s",
                data["reviewed_by"],
                question.id,
            )
    return data


def _is_head_reviewer(question: QuestionReview, user: User) -> bool:
    head = versions_svc.head_version(question)
    reviewer_id = head.reviewed_by if head is not None else question.reviewed_by
    return bool(reviewer_id and user.id == reviewer_id)


def _get_scoped_question(
    db: Session, question_id: int, current_user: User
) -> QuestionReview | None:
    """Fetch a QuestionReview by id, scoped to the caller's institution.

    Mirrors the queue endpoint's tenant filtering (superusers bypass). Returns
    ``None`` for questions outside the caller's institution so by-id endpoints
    answer 404 instead of leaking/mutating cross-tenant data (TF-383 review:
    the detail/edit/review endpoints previously fetched by id only).
    """
    tenant_context = get_tenant_context(current_user)
    return (
        TenantFilter.filter_by_tenant(
            db.query(QuestionReview), QuestionReview, tenant_context
        )
        .filter(QuestionReview.id == question_id)
        .first()
    )


# Pydantic Models

# EXAMCRAFT-261: matches the AI assistant's proposal limit (new_text), so an
# accepted proposal can always be saved. The DB column is unbounded Text.
QUESTION_TEXT_MAX_LENGTH = 20000


class QuestionReviewCreate(BaseModel):
    """Request model for a new question review"""

    question_text: str = Field(..., min_length=10, max_length=QUESTION_TEXT_MAX_LENGTH)
    question_type: str = Field(
        ..., pattern="^(single_choice|multiple_choice|open_ended|true_false)$"
    )
    options: Optional[List[str]] = None
    correct_answer: Optional[str] = None
    explanation: Optional[str] = None
    difficulty: str = Field(..., pattern="^(easy|medium|hard)$")
    topic: str = Field(..., min_length=3, max_length=200)
    language: str = Field(default="de", pattern="^(de|en)$")
    source_chunks: Optional[List[str]] = None
    source_documents: Optional[List[str]] = None
    confidence_score: float = Field(default=0.0, ge=0.0, le=1.0)
    bloom_level: Optional[int] = Field(None, ge=1, le=6)
    estimated_time_minutes: Optional[int] = Field(None, ge=1, le=180)
    quality_tier: Optional[str] = Field(None, pattern="^[ABC]$")
    exam_id: Optional[str] = None
    tag_ids: list[int] = Field(default_factory=list)


class QuestionReviewUpdate(BaseModel):
    """Request model for a question update"""

    question_text: Optional[str] = Field(
        None, min_length=10, max_length=QUESTION_TEXT_MAX_LENGTH
    )
    options: Optional[List[str]] = None
    correct_answer: Optional[str] = None
    explanation: Optional[str] = None
    difficulty: Optional[str] = Field(None, pattern="^(easy|medium|hard)$")
    bloom_level: Optional[int] = Field(None, ge=1, le=6)
    # EXAMCRAFT-273: LN level (1..4), same range as the DB constraint.
    ln_level: Optional[int] = Field(None, ge=1, le=4)
    estimated_time_minutes: Optional[int] = Field(None, ge=1, le=180)
    # TF-642: change visibility in the question pool. org_unit_id is only
    # allowed together with visibility="team" (see
    # _resolve_question_visibility_update) — must be an Org-Unit the editor
    # themselves belongs to.
    visibility: Optional[str] = Field(None, pattern="^(private|team|institution)$")
    org_unit_id: Optional[int] = None


class ReviewActionRequest(BaseModel):
    """Request model for review actions (approve/reject)"""

    comment: Optional[str] = Field(None, max_length=2000)
    reason: Optional[str] = Field(None, max_length=500)


class CommentCreate(BaseModel):
    """Request model for a new comment"""

    comment_text: str = Field(..., min_length=1, max_length=2000)
    comment_type: str = Field(
        default="general", pattern="^(general|suggestion|issue|approval_note)$"
    )


class ReviewerInfo(BaseModel):
    """Reviewer User Info"""

    id: int
    first_name: str
    last_name: str

    class Config:
        from_attributes = True


class CompetencyBrief(BaseModel):
    """TF-400: lean view of the assessed competency for the

    question display (code + title + module), without the full descriptor tree.
    """

    id: int
    code: str
    title: str
    framework_id: int
    module_code: Optional[str] = None

    class Config:
        from_attributes = True


class QuestionReviewResponse(BaseModel):
    """Response model for a question review"""

    id: int
    question_text: str
    question_type: str
    options: Optional[List[str]]
    correct_answer: Optional[str]
    explanation: Optional[str]
    difficulty: str
    topic: str
    language: str
    source_chunks: Optional[List[str]]
    source_documents: Optional[List[str]]
    confidence_score: float
    bloom_level: Optional[int]
    # TF-400: assessed competency (HK) + LN level (1-4, distinct from
    # bloom_level). ``competency`` is the lean brief for display.
    competency_id: Optional[int] = None
    ln_level: Optional[int] = Field(None, ge=1, le=4)
    competency: Optional[CompetencyBrief] = None
    estimated_time_minutes: Optional[int]
    quality_tier: Optional[str]
    generation_metadata: Optional[GenerationMetadata] = None
    review_status: str
    # EXAMCRAFT-189: the version shown (head) and the one valid for the pool.
    version_id: Optional[int] = None
    version_number: Optional[int] = None
    current_approved_version_id: Optional[int] = None
    reviewed_by: Optional[int]
    reviewer_info: Optional[ReviewerInfo] = None
    reviewed_at: Optional[datetime]
    exam_id: Optional[str]
    archived_at: Optional[datetime] = None
    archived_by: Optional[int] = None
    archive_reason: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    tags: List[TagOut] = []
    # TF-642: question pool visibility (governs list_approved_questions only —
    # see utils/question_visibility.py). Not the review queue visibility.
    visibility: str = "institution"
    org_unit_id: Optional[int] = None

    # TF-330: legacy records store ``options`` as a dict keyed by
    # 'A'/'B'/'C'/'D'. Normalize on read so the API never 500s on these rows.
    @field_validator("options", mode="before")
    @classmethod
    def _normalize_options(cls, value: Any) -> Any:
        return normalize_options(value)

    # TF-642: ``question.visibility`` is a ``QuestionReviewVisibility`` enum
    # member when this model is built ``from_attributes`` off the ORM object
    # directly (e.g. edit_question's return) — normalize to the plain string
    # value the field declares. ``_question_to_dict`` already passes a plain
    # string, so this is a no-op there.
    @field_validator("visibility", mode="before")
    @classmethod
    def _normalize_visibility(cls, value: Any) -> Any:
        return value.value if isinstance(value, QuestionReviewVisibility) else value

    class Config:
        from_attributes = True


class CommentResponse(BaseModel):
    """Response model for a comment"""

    id: int
    question_id: int
    version_id: Optional[int] = None
    comment_text: str
    comment_type: str
    author: str
    author_role: Optional[str]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class HistoryResponse(BaseModel):
    """Response model for a history entry"""

    id: int
    question_id: int
    version_id: Optional[int] = None
    action: str
    old_status: Optional[str]
    new_status: Optional[str]
    changed_fields: Optional[Dict[str, Any]]
    changed_by: str
    change_reason: Optional[str]
    changed_at: datetime

    class Config:
        from_attributes = True


def _history_out(
    db: Session,
    question: QuestionReview,
    entries: Iterable[ReviewHistory],
    viewer: User,
) -> list[HistoryResponse]:
    """History entries without the IDs of tags that ``viewer`` cannot see."""
    result = [HistoryResponse.model_validate(entry) for entry in entries]
    changes = [
        (entry, entry.changed_fields["tags"])
        for entry in result
        if isinstance((entry.changed_fields or {}).get("tags"), dict)
    ]
    ids = {i for _, change in changes for values in change.values() for i in values}
    if not ids:
        return result
    visible = {
        row[0]
        for row in db.query(Tag.id).filter(
            Tag.id.in_(ids), linked_tag_condition(viewer, question.institution_id)
        )
    }
    for entry, change in changes:
        # A new dict: the old one belongs to the database row.
        entry.changed_fields = {
            **entry.changed_fields,
            "tags": {
                key: [i for i in values if i in visible]
                for key, values in change.items()
            },
        }
    return result


class QuestionReviewDetailResponse(QuestionReviewResponse):
    """Detailed response with comments and history"""

    comments: List[CommentResponse] = []
    history: List[HistoryResponse] = []


class ReviewQueueResponse(BaseModel):
    """Response model for the review queue"""

    total: int
    pending: int
    approved: int
    rejected: int
    in_review: int
    withdrawn: int = 0
    # EXAMCRAFT-202: subset of pending/in_review (head = open version) whose
    # question already has an approved version. Overlaps with those counters;
    # do not add them up.
    new_version: int = 0
    questions: List[QuestionReviewResponse]


# API Endpoints
@router.get("/review", response_model=ReviewQueueResponse)
async def get_review_queue(
    status: Optional[str] = Query(
        None,
        description=(
            "pending, in_review, approved, rejected, withdrawn "
            "or edited (legacy, same as pending); refers to the head version"
        ),
    ),
    difficulty: Optional[str] = Query(None, pattern="^(easy|medium|hard)$"),
    question_type: Optional[str] = Query(
        None, pattern="^(single_choice|multiple_choice|open_ended|true_false)$"
    ),
    exam_id: Optional[str] = None,
    include_archived: bool = Query(False),
    archived_only: bool = Query(False),
    # EXAMCRAFT-194: same parameters as the pool (/exams/approved-questions).
    search: Optional[str] = Query(
        None, max_length=500, description="Question text or ID (#412 / 412)"
    ),
    topic: Optional[str] = None,
    bloom_level: Optional[int] = Query(None, ge=1, le=6),
    ln_level: Optional[int] = Query(None, ge=1, le=4),
    competency_id: Optional[int] = Query(None, ge=1),
    quality_tier: Optional[str] = Query(None, pattern="^(A|B|C)$"),
    tag_ids: Optional[str] = Query(None, description="Comma-separated tag IDs"),
    document_ids: Optional[str] = Query(
        None, description="Comma-separated document IDs"
    ),
    unused: bool = Query(False, description="Only questions with no exam usage"),
    has_approved_version: Optional[str] = Query(
        None,
        description=(
            "true: only questions with a current approved version (whatever the "
            "head version is); false: only those without"
        ),
    ),
    has_open_version: Optional[str] = Query(
        None,
        description=(
            "true: only questions with an open version (pending/in_review); "
            "false: only those without. With has_approved_version=true this is "
            "exactly the 'new version' set counted in new_version"
        ),
    ),
    sort: str = Query(
        "newest",
        description=(
            "newest, oldest, most_used, least_used, difficulty or bloom (ties by id)"
        ),
    ),
    limit: int = Query(50, description="Page size: 25, 50 or 100"),
    offset: int = Query(0, ge=0, le=1_000_000_000),
    request: Request = None,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """
    Fetch the question catalog with filters (institution + permission scope,
    no visibility filter; see utils/question_visibility.py).

    **Required:** Authenticated user

    Search/filter/sort/pagination come from the shared query builder
    (``utils/question_query``), identical to the pool. Response: ``total`` is
    the number of matches for the filters, the status counters follow only the
    archive flags.
    """
    locale = get_request_locale(request, current_user)
    # Parameter errors are client errors: raise them before the try block,
    # which maps everything else to a 500.
    validate_paging_and_sort(limit, sort, locale)
    validate_status(status, locale)
    approved_filter = parse_has_approved_version(has_approved_version, locale)
    open_filter = parse_has_open_version(has_open_version, locale)
    params = QuestionListParams(
        search=search,
        topic=topic,
        difficulty=difficulty,
        bloom_level=bloom_level,
        question_type=question_type,
        ln_level=ln_level,
        competency_id=competency_id,
        quality_tier=quality_tier,
        tag_ids=parse_tag_ids(tag_ids, locale),
        document_ids=parse_document_ids(document_ids, locale),
        unused=unused,
        sort=sort,
        limit=limit,
        offset=offset,
        status=status,
        exam_id=exam_id,
        include_archived=include_archived,
        archived_only=archived_only,
        view=VIEW_HEAD,
        has_approved_version=approved_filter,
        has_open_version=open_filter,
    )
    try:
        # Base Query — institution-scoped
        tenant_context = get_tenant_context(current_user)
        base_query = TenantFilter.filter_by_tenant(
            db.query(QuestionReview), QuestionReview, tenant_context
        )

        # EXAMCRAFT-189: the status counters refer to the head version.
        head_status = versions_svc.head_status_column()
        # Get Statistics — also institution-scoped
        base_stats = TenantFilter.filter_by_tenant(
            db.query(QuestionReview), QuestionReview, tenant_context
        )
        # TF-396: stats follow the same archive filter as the list, so the
        # badge counters match the displayed set (otherwise they would
        # over-count once questions are archived).
        if archived_only:
            base_stats = base_stats.filter(QuestionReview.archived_at.isnot(None))
        elif not include_archived:
            base_stats = base_stats.filter(QuestionReview.archived_at.is_(None))
        pending = base_stats.filter(head_status == ReviewStatus.PENDING.value).count()
        approved = base_stats.filter(head_status == ReviewStatus.APPROVED.value).count()
        rejected = base_stats.filter(head_status == ReviewStatus.REJECTED.value).count()
        in_review = base_stats.filter(
            head_status == ReviewStatus.IN_REVIEW.value
        ).count()
        withdrawn = base_stats.filter(head_status == "withdrawn").count()
        # EXAMCRAFT-202: "new version" = open version on an approved question.
        has_open_version = (
            db.query(QuestionVersion.id)
            .filter(
                QuestionVersion.question_id == QuestionReview.id,
                QuestionVersion.review_status.in_(OPEN_VERSION_STATUSES),
            )
            .exists()
        )
        new_version = base_stats.filter(
            QuestionReview.current_approved_version_id.isnot(None), has_open_version
        ).count()

        # Get Questions with Pagination
        total, question_list = run_list_query(
            base_query.options(selectinload(QuestionReview.versions)),
            params,
            db,
            current_user,
        )

        # Batch-fetch reviewer info to avoid N+1 queries
        question_dicts = {}
        tag_ids = {t.id for q in question_list for t in q.tags}
        counts = live_tag_counts(db, tag_ids)
        for q in question_list:
            question_dicts[q.id] = _question_to_dict(q, current_user, counts)
        reviewer_ids = {
            d["reviewed_by"] for d in question_dicts.values() if d["reviewed_by"]
        }
        reviewer_map = {}
        if reviewer_ids:
            reviewers = db.query(User).filter(User.id.in_(reviewer_ids)).all()
            reviewer_map = {r.id: r for r in reviewers}

        questions = []
        for q in question_list:
            data = question_dicts[q.id]
            if data["reviewed_by"] and data["reviewed_by"] in reviewer_map:
                r = reviewer_map[data["reviewed_by"]]
                data["reviewer_info"] = {
                    "id": r.id,
                    "first_name": r.first_name,
                    "last_name": r.last_name,
                }
            elif data["reviewed_by"]:
                logger.warning(
                    "Reviewer user_id=%s not found for question_id=%s",
                    data["reviewed_by"],
                    q.id,
                )
            questions.append(data)

        return ReviewQueueResponse(
            total=total,
            pending=pending,
            approved=approved,
            rejected=rejected,
            in_review=in_review,
            withdrawn=withdrawn,
            new_version=new_version,
            questions=questions,
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error fetching review queue: %s", e)
        raise api_error(500, "review_fetch_queue_failed", locale) from e


@router.get("/{question_id}/review", response_model=QuestionReviewDetailResponse)
async def get_question_review(
    question_id: int,
    request: Request,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """
    Fetch a detailed question review with comments and history

    **Required:** Authenticated user
    """
    locale = get_request_locale(request, current_user)
    try:
        question = _get_scoped_question(db, question_id, current_user)

        if not question:
            raise api_error(404, "review_question_not_found", locale)

        data = _attach_reviewer_info(question, db, current_user)
        data["comments"] = question.comments
        data["history"] = _history_out(db, question, question.history, current_user)
        return data

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching question review {question_id}: {e}")
        raise api_error(500, "review_fetch_question_failed", locale)


@router.post("/review", response_model=QuestionReviewResponse, status_code=201)
def create_question_review(
    request: QuestionReviewCreate,
    http_request: Request,
    current_user: User = Depends(require_permission("create_questions")),
    db: Session = Depends(get_db),
):
    """
    Create a new question review

    **Required Permission:** `create_questions` (Dozent, Assistant, Admin)
    """
    # Not ``async``: reserve_questions waits for other requests of the
    # institution, which must not happen on the event loop (EXAMCRAFT-444).
    locale = get_request_locale(http_request, current_user)
    try:
        reserve_questions(
            db,
            current_user.institution,
            1,
            user=current_user,
            request=http_request,
            locale=locale,
        )

        # Create Question Review
        # EXAMCRAFT-217: content goes into version 1 only.
        question = versions_svc.create_question(
            db,
            content=dict(
                question_text=request.question_text,
                question_type=request.question_type,
                options=request.options,
                correct_answer=request.correct_answer,
                explanation=request.explanation,
                difficulty=request.difficulty,
                topic=request.topic,
                language=request.language,
                source_chunks=request.source_chunks,
                source_documents=request.source_documents,
                confidence_score=request.confidence_score,
                bloom_level=request.bloom_level,
                estimated_time_minutes=request.estimated_time_minutes,
                quality_tier=request.quality_tier,
                exam_id=request.exam_id,
            ),
            review_status=ReviewStatus.PENDING.value,
            institution_id=current_user.institution_id,  # Multi-tenancy
            created_by=current_user.id,  # Track creator
        )

        if request.tag_ids:
            _assign_tags_to_question(
                db, question, request.tag_ids, current_user, locale=locale
            )

        history = ReviewHistory(
            question_id=question.id,
            action="created",
            new_status=ReviewStatus.PENDING.value,
            changed_by="system",
            change_reason="Question created",
        )
        db.add(history)
        db.flush()
        count_questions(db, current_user.institution_id, 1)
        db.commit()
        db.refresh(question)

        # Audit log: Question created
        AuditService.log_question_action(
            db,
            AuditService.ACTION_CREATE_QUESTION,
            current_user.id,
            question.id,
            request=http_request,
            additional_data={
                "topic": content_of(question).topic,
                "difficulty": content_of(question).difficulty,
            },
        )

        logger.info(f"Created question review {question.id}")
        return _question_to_dict(question, current_user)

    except HTTPException:
        # Don't rewrap an audit-failure 500 from reserve_questions/
        # log_superuser_bypass into a generic 500 — otherwise the GDPR
        # signal is lost in the logs.
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error creating question review: {e}")
        raise api_error(500, "review_create_failed", locale)


def _resolve_question_visibility_update(
    question: QuestionReview,
    request: QuestionReviewUpdate,
    user: User,
    db: Session,
    locale: str = DEFAULT_LOCALE,
) -> Optional[tuple]:
    """TF-642: validate a visibility/org_unit_id change on ``PUT .../edit``.

    Mirrors premium's ``_resolve_prompt_tier`` (TF-641): ``team`` visibility
    requires an ``org_unit_id`` the editor themselves has (hierarchical)
    access to, via ``get_user_accessible_org_unit_ids`` — any other
    visibility clears ``org_unit_id``. Returns ``None`` when neither field
    ends up changed (nothing to apply), else the validated
    ``(QuestionReviewVisibility, Optional[int])`` pair to assign.

    Ownership-gated (owner or superuser only), unlike the rest of this
    endpoint's fields, which stay permission+institution scoped per the
    /grilling TF-642 decision — that decision covers *pre-existing*
    review-workflow mutation (question_text, difficulty, ...), not this new
    access-control surface. Mirrors Document/TF-620's identical rule ("a
    colleague who merely *sees* a team-scoped doc must not be able to move
    it") rather than the broader edit-permission gate.
    """
    if request.visibility is None and request.org_unit_id is None:
        return None

    is_owner = question.created_by is not None and question.created_by == user.id
    if not is_owner and not user.is_superuser:
        raise api_error(403, "visibility_owner_or_superuser_only", locale)

    new_visibility = (
        QuestionReviewVisibility(request.visibility)
        if request.visibility is not None
        else question.visibility
    )
    new_org_unit_id = (
        request.org_unit_id if request.org_unit_id is not None else question.org_unit_id
    )

    if new_visibility == QuestionReviewVisibility.TEAM:
        if new_org_unit_id is None:
            raise api_error(400, "visibility_org_unit_required", locale)
        # SuperUser bugfix: validating against the ACTING user's own
        # membership would reject a superuser re-tiering someone else's
        # question, since a superuser typically isn't a member of the
        # question's own Org-Unit at all — mirrors the Document/TF-620
        # update-path superuser gate and Prompt/TF-641's
        # skip_org_unit_membership_check.
        if not user.is_superuser:
            accessible = (
                get_user_accessible_org_unit_ids(db, user.id, user.institution_id)
                if user.institution_id
                else set()
            )
            if new_org_unit_id not in accessible:
                raise api_error(400, "visibility_own_org_unit_required", locale)
    elif new_visibility == QuestionReviewVisibility.INSTITUTION:
        # Bugfix: an orphaned question (institution_id IS NULL — reachable by
        # a superuser via _get_scoped_question's tenant-filter bypass) would
        # otherwise pass validation here and then trip
        # ck_question_reviews_institution_visibility_requires_institution on
        # commit, surfacing as an opaque 500 through edit_question's broad
        # except-Exception handler instead of this clear 400. Mirrors
        # documents.py's identical guard (documents_visibility_no_institution).
        if question.institution_id is None:
            raise api_error(400, "visibility_institution_required", locale)
        new_org_unit_id = None
    else:
        new_org_unit_id = None

    if (
        new_visibility == question.visibility
        and new_org_unit_id == question.org_unit_id
    ):
        return None

    return new_visibility, new_org_unit_id


def _raise_for_integrity_error(error: IntegrityError, locale: str) -> None:
    """409 only for the concurrent-version constraints, 500 (logged) otherwise."""
    if versions_svc.is_version_conflict(error):
        logger.warning(f"Version conflict: {error.orig}")
        raise api_error(409, "review_version_conflict", locale)
    logger.error(f"Integrity error in review workflow: {error}", exc_info=True)
    raise api_error(500, "review_edit_failed", locale)


def _audit_question(
    db: Session,
    action: str,
    user: User,
    question_id: int,
    http_request: Request,
    fields: list[str] | None = None,
    bulk: bool = False,
) -> bool:
    """Audit-log entry for a workflow action; ``False`` if it was not persisted.

    EXAMCRAFT-189: only field *names* go into ``audit_logs`` — no values and no
    free-text reasons (those live in ``review_comments`` / ``review_history``).
    EXAMCRAFT-202: ``bulk`` marks entries written by the bulk routes.
    """
    additional_data: dict[str, Any] = {}
    if fields:
        additional_data["changed_fields"] = sorted(fields)
    if bulk:
        additional_data["bulk"] = True
    entry = AuditService.log_question_action(
        db,
        action,
        user.id,
        question_id,
        request=http_request,
        additional_data=additional_data or None,
    )
    if entry is None:
        # log_action swallows DB errors; the workflow change is already
        # committed, so make the missing audit entry visible.
        logger.error(
            "Audit entry %s for question %s was not persisted", action, question_id
        )
    return entry is not None


def _require_second_reviewer(db: Session, question: QuestionReview) -> bool:
    if not question.institution_id:
        return False
    institution = (
        db.query(Institution).filter(Institution.id == question.institution_id).first()
    )
    return bool(institution and institution.require_second_reviewer)


# ---------------------------------------------------------------------------
# EXAMCRAFT-202: bulk actions on the catalog
#
# Registered *before* the ``/{question_id}/...`` routes: ``POST
# /{question_id}/approve`` would otherwise swallow ``/bulk/approve``.
# ---------------------------------------------------------------------------

BULK_MAX_IDS = 100


class BulkIdsRequest(BaseModel):
    """Question IDs of a bulk action (at most one page of the catalog)."""

    ids: list[int] = Field(..., min_length=1, max_length=BULK_MAX_IDS)


class BulkTagsRequest(BulkIdsRequest):
    add_tag_ids: list[int] = Field(default_factory=list)
    remove_tag_ids: list[int] = Field(default_factory=list)


class BulkArchiveRequest(BulkIdsRequest):
    reason: Optional[str] = Field(None, max_length=500)


class BulkApproveRequest(BulkIdsRequest):
    comment: Optional[str] = Field(None, max_length=2000)


class BulkRejectRequest(BulkIdsRequest):
    reason: str = Field(..., max_length=500)


class BulkBlocked(BaseModel):
    """A question the action did not apply to, with a localized reason."""

    id: int
    reason: str
    # Stable code of the reason (same as ``error_code`` of the single routes);
    # lets a client tell e.g. four-eyes from "no open version".
    error_code: Optional[str] = None


class BulkActionResult(BaseModel):
    done: list[int]
    blocked: list[BulkBlocked]
    # Done, but the audit entry could not be written (see server log).
    audit_failed: list[int] = Field(default_factory=list)


def _bulk_failed(qid: int, locale: str) -> BulkBlocked:
    return BulkBlocked(
        id=qid,
        reason=t("review_bulk_item_failed", locale),
        error_code="review_bulk_item_failed",
    )


def _run_bulk(
    ids: list[int],
    action: str,
    apply,
    current_user: User,
    db: Session,
    http_request: Request,
    locale: str,
    audit_fields: list[str] | None = None,
    sync_index: bool = False,
) -> BulkActionResult:
    """Run ``apply(question)`` per question, each checked and committed on its own.

    ``apply`` does the per-question check and change (it raises a coded
    ``HTTPException`` to block the question). A question that fails is rolled
    back and reported in ``blocked``; the others stay committed (partial
    success, like ``bulk-delete``). One audit entry (field names only) per
    question that is done.
    """
    done: list[int] = []
    blocked: list[BulkBlocked] = []
    audit_failed: list[int] = []
    actor_id = current_user.id  # read once: attributes expire on every commit
    for qid in dict.fromkeys(ids):  # de-duplicated, order kept
        try:
            question = _get_scoped_question(db, qid, current_user)
            if question is None:
                raise api_error(404, "review_question_not_found", locale)
            versions_svc.lock_question(db, question)
            apply(question)
            db.commit()
        except HTTPException as exc:
            db.rollback()
            if isinstance(exc, AppHTTPException):
                blocked.append(
                    BulkBlocked(
                        id=qid, reason=str(exc.detail), error_code=exc.error_code
                    )
                )
            else:  # foreign detail: never pass untranslated text through
                logger.warning(
                    "Bulk %s: HTTP %s on question %s: %s",
                    action,
                    exc.status_code,
                    qid,
                    exc.detail,
                )
                blocked.append(_bulk_failed(qid, locale))
            continue
        except IntegrityError as exc:
            db.rollback()
            key = (
                "review_version_conflict"
                if versions_svc.is_version_conflict(exc)
                else "review_bulk_item_failed"
            )
            log = (
                logger.warning
                if key == "review_version_conflict"
                else logger.error  # unexpected constraint: a bug or a race
            )
            log(
                "Bulk %s: integrity error on question %s: %s",
                action,
                qid,
                getattr(exc, "orig", exc),
            )
            blocked.append(BulkBlocked(id=qid, reason=t(key, locale), error_code=key))
            continue
        except Exception:
            db.rollback()
            logger.error("Bulk %s failed on question %s", action, qid, exc_info=True)
            blocked.append(_bulk_failed(qid, locale))
            continue
        # The change is committed: whatever happens to the audit write, the
        # question is done; a failed audit is reported, never turned into a 500
        # that would hide the already committed questions.
        try:
            audited = _audit_question(
                db,
                action,
                current_user,
                qid,
                http_request,
                fields=audit_fields,
                bulk=True,
            )
        except Exception:
            db.rollback()
            logger.error(
                "Bulk %s: audit write failed for question %s",
                action,
                qid,
                exc_info=True,
            )
            audited = False
        if not audited:
            audit_failed.append(qid)
        done.append(qid)
    log = logger.warning if audit_failed else logger.info
    log(
        "Bulk %s by user_id=%s: %d done, %d blocked, %d audit entries missing",
        action,
        actor_id,
        len(done),
        len(blocked),
        len(audit_failed),
    )
    if sync_index:  # EXAMCRAFT-16: after the commits of all questions
        enqueue_question_sync(*done)
    return BulkActionResult(done=done, blocked=blocked, audit_failed=audit_failed)


@router.post("/bulk/tags", response_model=BulkActionResult)
async def bulk_set_tags(
    request: BulkTagsRequest,
    http_request: Request,
    current_user: User = Depends(require_permission("edit_questions")),
    db: Session = Depends(get_db),
):
    """Add and/or remove tags on several questions.

    Acts on the question, not on a version. A question where nothing would
    change is reported as blocked. Tags to add must be visible and not archived
    (422 for the whole request).

    **Required Permission:** `edit_questions`
    """
    locale = get_request_locale(http_request, current_user)
    add_ids = list(dict.fromkeys(request.add_tag_ids))
    remove_ids = list(dict.fromkeys(request.remove_tag_ids))
    if not add_ids and not remove_ids:
        raise api_error(422, "bulk_tags_empty", locale)
    if set(add_ids) & set(remove_ids):
        raise api_error(422, "bulk_tags_overlap", locale)
    if add_ids:
        _validate_assignable_tags(db, add_ids, current_user, locale)

    def apply(question: QuestionReview) -> None:
        current = {
            tag.id
            for tag in visible_linked_tags(
                question.tags, current_user, question.institution_id
            )
        }
        to_add = [i for i in add_ids if i not in current]
        if to_add and question.institution_id != current_user.institution_id:
            _validate_assignable_tags(
                db, to_add, current_user, locale, question.institution_id
            )
        to_remove = [i for i in remove_ids if i in current]
        if not to_add and not to_remove:
            raise api_error(409, "bulk_tags_no_change", locale)
        if to_remove:
            db.query(QuestionTag).filter(
                QuestionTag.question_id == question.id,
                QuestionTag.tag_id.in_(to_remove),
            ).delete(synchronize_session=False)
        for tag_id in to_add:
            db.add(QuestionTag(question_id=question.id, tag_id=tag_id))
        db.flush()
        versions_svc.record_metadata_change(
            db,
            question,
            current_user,
            {"tags": {"added": to_add, "removed": to_remove}, "bulk": True},
        )

    return _run_bulk(
        request.ids,
        AuditService.ACTION_UPDATE_QUESTION_TAGS,
        apply,
        current_user,
        db,
        http_request,
        locale,
        audit_fields=["tags"],
    )


@router.post("/bulk/archive", response_model=BulkActionResult)
async def bulk_archive_questions(
    request: BulkArchiveRequest,
    http_request: Request,
    current_user: User = Depends(require_permission("review_questions")),
    db: Session = Depends(get_db),
):
    """Archive several questions (same effect as the single route).

    **Required Permission:** `review_questions`
    """
    locale = get_request_locale(http_request, current_user)

    def apply(question: QuestionReview) -> None:
        if question.archived_at is not None:
            raise api_error(409, "archive_already_archived", locale)
        question.archived_at = datetime.utcnow()
        question.archived_by = current_user.id
        question.archive_reason = request.reason
        versions_svc.record_metadata_change(
            db,
            question,
            current_user,
            {"archived_at": {"old": None, "new": "set"}, "bulk": True},
            action="archived",
            reason=request.reason or "Question archived",
        )

    return _run_bulk(
        request.ids,
        AuditService.ACTION_ARCHIVE_QUESTION,
        apply,
        current_user,
        db,
        http_request,
        locale,
        audit_fields=["archived_at"],
        sync_index=True,
    )


@router.post("/bulk/approve", response_model=BulkActionResult)
async def bulk_approve_questions(
    request: BulkApproveRequest,
    http_request: Request,
    current_user: User = Depends(require_permission("review_questions")),
    db: Session = Depends(get_db),
):
    """Approve the open version of several questions.

    Per question the same logic as ``POST /{id}/approve``, including four-eyes
    (if the institution requires a second reviewer): versions the user authored
    or edited are blocked with ``review_four_eyes_principle``, the rest runs.
    A question without an open version is blocked.

    **Required Permission:** `review_questions`
    """
    locale = get_request_locale(http_request, current_user)

    def apply(question: QuestionReview) -> None:
        versions_svc.approve(
            db,
            question,
            current_user,
            require_second_reviewer=_require_second_reviewer(db, question),
            comment=request.comment,
            locale=locale,
            bulk=True,
        )

    return _run_bulk(
        request.ids,
        AuditService.ACTION_APPROVE_QUESTION,
        apply,
        current_user,
        db,
        http_request,
        locale,
        sync_index=True,
    )


@router.post("/bulk/reject", response_model=BulkActionResult)
async def bulk_reject_questions(
    request: BulkRejectRequest,
    http_request: Request,
    current_user: User = Depends(require_permission("review_questions")),
    db: Session = Depends(get_db),
):
    """Reject the open version of several questions with one shared reason.

    The reason is mandatory and becomes a comment on every rejected version.
    Four-eyes does not apply to rejecting (as on the single route).

    **Required Permission:** `review_questions`
    """
    locale = get_request_locale(http_request, current_user)
    reason = request.reason.strip()
    if not reason:
        raise api_error(400, "review_reason_required", locale)

    def apply(question: QuestionReview) -> None:
        versions_svc.reject(
            db, question, current_user, reason, locale=locale, bulk=True
        )

    return _run_bulk(
        request.ids,
        AuditService.ACTION_REJECT_QUESTION,
        apply,
        current_user,
        db,
        http_request,
        locale,
    )


@router.put("/{question_id}/edit", response_model=QuestionReviewResponse)
async def edit_question(
    question_id: int,
    request: QuestionReviewUpdate,
    http_request: Request,
    current_user: User = Depends(require_permission("edit_questions")),
    db: Session = Depends(get_db),
):
    """
    Edit a question.

    EXAMCRAFT-189: content changes go to the *open* version (``pending`` or
    ``in_review``). Without an open version (latest is approved, rejected or
    withdrawn) a content change creates a new ``pending`` version; existing
    versions are never changed. An edit of an ``in_review`` version by anybody
    except the reviewer sets it back to ``pending``; the reviewer's own
    corrections keep the review running. Visibility / org-unit changes (TF-642) are
    head metadata: no new version, history entry ``metadata_changed``.

    **Required Permission:** `edit_questions` (Dozent, Assistant, Admin)
    """
    locale = get_request_locale(http_request, current_user)
    try:
        question = _get_scoped_question(db, question_id, current_user)

        if not question:
            raise api_error(404, "review_question_not_found", locale)

        versions_svc.lock_question(db, question)

        updates = {
            field: getattr(request, field) for field in versions_svc.EDITABLE_FIELDS
        }
        open_version = versions_svc.get_open_version(question)
        base = open_version or versions_svc.head_version(question)
        content_changes = {
            f: v for f, v in updates.items() if v is not None and v != getattr(base, f)
        }

        if content_changes:
            if open_version is not None:
                versions_svc.edit_open_version(
                    db, open_version, question, current_user, content_changes
                )
            else:
                versions_svc.create_version(
                    db, question, current_user, updates=content_changes, locale=locale
                )

        visibility_update = _resolve_question_visibility_update(
            question, request, current_user, db, locale=locale
        )
        metadata_changes: dict = {}
        if visibility_update is not None:
            new_visibility, new_org_unit_id = visibility_update
            # Record each field that actually changed independently — moving a
            # TEAM question between Org-Units with visibility unchanged must
            # not write {"visibility": {"old": "team", "new": "team"}}.
            if new_visibility != question.visibility:
                metadata_changes["visibility"] = {
                    "old": question.visibility.value if question.visibility else None,
                    "new": new_visibility.value,
                }
            if new_org_unit_id != question.org_unit_id:
                metadata_changes["org_unit_id"] = {
                    "old": question.org_unit_id,
                    "new": new_org_unit_id,
                }
            question.visibility = new_visibility
            question.org_unit_id = new_org_unit_id
            versions_svc.record_metadata_change(
                db, question, current_user, metadata_changes
            )

        db.commit()
        db.refresh(question)

        # TF-504: audit only the changed-field *keys* (values live in
        # review_history).
        _audit_question(
            db,
            AuditService.ACTION_EDIT_QUESTION,
            current_user,
            question.id,
            http_request,
            fields=[*content_changes, *metadata_changes],
        )

        logger.info(f"Edited question {question_id} by {current_user.email}")
        return _attach_reviewer_info(question, db, current_user)

    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as e:
        db.rollback()
        _raise_for_integrity_error(e, locale)
    except Exception as e:
        db.rollback()
        logger.error(f"Error editing question {question_id}: {e}")
        raise api_error(500, "review_edit_failed", locale)


@router.post("/{question_id}/start-review", response_model=QuestionReviewResponse)
async def start_review(
    question_id: int,
    request: Request,
    current_user: User = Depends(require_permission("review_questions")),
    db: Session = Depends(get_db),
):
    """
    Start the review of the open version (``pending`` -> ``in_review``).

    Signals to other reviewers that this version is currently being worked on.

    **Required Permission:** `review_questions` (Dozent, Admin)
    """
    locale = get_request_locale(request, current_user)
    try:
        question = _get_scoped_question(db, question_id, current_user)

        if not question:
            raise api_error(404, "review_question_not_found", locale)

        versions_svc.lock_question(db, question)
        versions_svc.start_review(db, question, current_user, locale=locale)
        db.commit()
        db.refresh(question)

        logger.info(
            f"Started review for question {question_id} by {current_user.email}"
        )
        return _attach_reviewer_info(question, db, current_user)

    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        logger.error(
            f"Error starting review for question {question_id}: {e}", exc_info=True
        )
        raise api_error(500, "review_start_failed", locale)


@router.post("/{question_id}/approve", response_model=QuestionReviewResponse)
async def approve_question(
    question_id: int,
    request: ReviewActionRequest,
    http_request: Request,
    current_user: User = Depends(require_permission("review_questions")),
    db: Session = Depends(get_db),
):
    """
    Approve the open version.

    Four-eyes (``require_second_reviewer``): the author of the version and anybody
    who edited its content (or the version it was copied from) must not approve it.
    The version becomes the question's current approved version.

    **Required Permission:** `review_questions` (Dozent, Admin)
    """
    locale = get_request_locale(http_request, current_user)
    try:
        question = _get_scoped_question(db, question_id, current_user)

        if not question:
            raise api_error(404, "review_question_not_found", locale)

        versions_svc.lock_question(db, question)
        versions_svc.approve(
            db,
            question,
            current_user,
            require_second_reviewer=_require_second_reviewer(db, question),
            comment=request.comment,
            locale=locale,
        )
        db.commit()
        enqueue_question_sync(question_id)  # EXAMCRAFT-16
        db.refresh(question)

        _audit_question(
            db,
            AuditService.ACTION_APPROVE_QUESTION,
            current_user,
            question_id,
            http_request,
        )

        logger.info(f"Approved question {question_id} by {current_user.email}")
        return _attach_reviewer_info(question, db, current_user)

    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error approving question {question_id}: {e}", exc_info=True)
        raise api_error(500, "review_approve_failed", locale)


@router.post("/{question_id}/reject", response_model=QuestionReviewResponse)
async def reject_question(
    question_id: int,
    request: ReviewActionRequest,
    http_request: Request,
    current_user: User = Depends(require_permission("review_questions")),
    db: Session = Depends(get_db),
):
    """
    Reject the open version (final). The reason is mandatory and is stored as
    a review comment on the version.

    **Required Permission:** `review_questions` (Dozent, Admin)
    """
    locale = get_request_locale(http_request, current_user)
    try:
        question = _get_scoped_question(db, question_id, current_user)

        if not question:
            raise api_error(404, "review_question_not_found", locale)

        versions_svc.lock_question(db, question)
        versions_svc.reject(
            db, question, current_user, request.reason or request.comment, locale=locale
        )
        db.commit()
        db.refresh(question)

        _audit_question(
            db,
            AuditService.ACTION_REJECT_QUESTION,
            current_user,
            question_id,
            http_request,
        )

        logger.info(f"Rejected question {question_id} by {current_user.email}")
        return _attach_reviewer_info(question, db, current_user)

    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error rejecting question {question_id}: {e}", exc_info=True)
        raise api_error(500, "review_reject_failed", locale)


# ---------------------------------------------------------------------------
# EXAMCRAFT-189: versions (list, new version, withdraw, restore)
# ---------------------------------------------------------------------------


class QuestionVersionCreate(BaseModel):
    """Content changes for a new version (all optional: plain copy of the head)."""

    question_text: Optional[str] = Field(
        None, min_length=10, max_length=QUESTION_TEXT_MAX_LENGTH
    )
    options: Optional[List[str]] = None
    correct_answer: Optional[str] = None
    explanation: Optional[str] = None
    difficulty: Optional[str] = Field(None, pattern="^(easy|medium|hard)$")
    bloom_level: Optional[int] = Field(None, ge=1, le=6)
    ln_level: Optional[int] = Field(None, ge=1, le=4)
    estimated_time_minutes: Optional[int] = Field(None, ge=1, le=180)


class VersionPersonInfo(BaseModel):
    """Author or reviewer of a version (same data as ``reviewer_info``)."""

    id: int
    first_name: Optional[str] = None
    last_name: Optional[str] = None


class QuestionVersionResponse(BaseModel):
    """One version of a question (list entry)."""

    id: int
    question_id: int
    version_number: int
    # "#<question id> v<version number>" (EXAMCRAFT-201)
    reference: str
    review_status: str
    is_current_approved: bool
    # Approved, but replaced by a newer current approved version (derived).
    is_superseded: bool
    is_open: bool
    # Number of the version this one was restored from ("aus vN"), if any.
    restored_from_version: Optional[int] = None
    # Reason of a rejection or withdrawal (mandatory when set).
    status_reason: Optional[str] = None
    question_text: str
    question_type: str
    options: Optional[List[str]] = None
    correct_answer: Optional[str] = None
    explanation: Optional[str] = None
    difficulty: str
    bloom_level: Optional[int] = None
    estimated_time_minutes: Optional[int] = None
    created_by: Optional[int] = None
    created_by_info: Optional[VersionPersonInfo] = None
    reviewed_by: Optional[int] = None
    reviewer_info: Optional[VersionPersonInfo] = None
    reviewed_at: Optional[datetime] = None
    created_at: datetime

    @field_validator("options", mode="before")
    @classmethod
    def _normalize_options(cls, value: Any) -> Any:
        return normalize_options(value)


class QuestionVersionDetailResponse(QuestionVersionResponse):
    """Full version: content and metadata (the frontend computes the diff)."""

    topic: str
    language: Optional[str] = None
    ln_level: Optional[int] = None
    quality_tier: Optional[str] = None
    confidence_score: Optional[float] = None
    competency_id: Optional[int] = None
    source_chunks: Optional[Any] = None
    source_documents: Optional[Any] = None
    generation_metadata: Optional[Any] = None
    exam_id: Optional[str] = None


_VERSION_REASON_STATUSES = (
    QuestionVersionStatus.REJECTED.value,
    QuestionVersionStatus.WITHDRAWN.value,
)


def _load_version_people(
    db: Session, versions: list[QuestionVersion]
) -> dict[int, VersionPersonInfo]:
    """Author and reviewer users of the given versions, in one query."""
    user_ids = {uid for v in versions for uid in (v.created_by, v.reviewed_by) if uid}
    if not user_ids:
        return {}
    users = db.query(User).filter(User.id.in_(user_ids)).all()
    return {
        u.id: VersionPersonInfo(id=u.id, first_name=u.first_name, last_name=u.last_name)
        for u in users
    }


def _load_version_reasons(
    db: Session, question: QuestionReview, versions: list[QuestionVersion]
) -> dict[int, str]:
    """Latest rejection/withdrawal reason per version (stored as comment)."""
    version_ids = [
        v.id for v in versions if v.review_status in _VERSION_REASON_STATUSES
    ]
    if not version_ids:
        return {}
    comments = (
        db.query(ReviewComment)
        .filter(
            ReviewComment.question_id == question.id,
            ReviewComment.version_id.in_(version_ids),
            ReviewComment.comment_type == "issue",
        )
        .order_by(ReviewComment.id)
        .all()
    )
    return {c.version_id: c.comment_text for c in comments}


def _load_restored_from(db: Session, question: QuestionReview) -> dict[int, int]:
    """Map version id -> source version number for restored versions."""
    entries = (
        db.query(ReviewHistory)
        .filter(
            ReviewHistory.question_id == question.id,
            ReviewHistory.action == "version_restored",
            ReviewHistory.version_id.isnot(None),
        )
        .all()
    )
    result: dict[int, int] = {}
    for entry in entries:
        source = (entry.changed_fields or {}).get("restored_from_version")
        if isinstance(source, int):
            result[entry.version_id] = source
    return result


def _versions_to_responses(
    db: Session,
    question: QuestionReview,
    versions: list[QuestionVersion],
    detail: bool = False,
) -> list[QuestionVersionResponse]:
    current = versions_svc.get_current_approved_version(question)
    current_number = current.version_number if current is not None else None
    people = _load_version_people(db, versions)
    reasons = _load_version_reasons(db, question, versions)
    restored = _load_restored_from(db, question)
    responses = []
    for version in versions:
        is_current = question.current_approved_version_id == version.id
        data = dict(
            id=version.id,
            question_id=question.id,
            version_number=version.version_number,
            reference=f"#{question.id} v{version.version_number}",
            review_status=version.review_status,
            is_current_approved=is_current,
            # Replaced by a newer approved version. Without a current approved
            # version (it was withdrawn, no fallback) nothing replaced it.
            is_superseded=(
                version.review_status == QuestionVersionStatus.APPROVED.value
                and current_number is not None
                and version.version_number < current_number
            ),
            is_open=version.review_status in versions_svc.OPEN_VERSION_STATUSES,
            restored_from_version=restored.get(version.id),
            status_reason=reasons.get(version.id),
            question_text=version.question_text,
            question_type=version.question_type,
            options=version.options,
            correct_answer=version.correct_answer,
            explanation=version.explanation,
            difficulty=version.difficulty,
            bloom_level=version.bloom_level,
            estimated_time_minutes=version.estimated_time_minutes,
            created_by=version.created_by,
            created_by_info=people.get(version.created_by),
            reviewed_by=version.reviewed_by,
            reviewer_info=people.get(version.reviewed_by),
            reviewed_at=version.reviewed_at,
            created_at=version.created_at,
        )
        if detail:
            responses.append(
                QuestionVersionDetailResponse(
                    **data,
                    topic=version.topic,
                    language=version.language,
                    ln_level=version.ln_level,
                    quality_tier=version.quality_tier,
                    confidence_score=version.confidence_score,
                    competency_id=version.competency_id,
                    source_chunks=version.source_chunks,
                    source_documents=version.source_documents,
                    generation_metadata=version.generation_metadata,
                    exam_id=version.exam_id,
                )
            )
        else:
            responses.append(QuestionVersionResponse(**data))
    return responses


@router.get("/{question_id}/versions", response_model=List[QuestionVersionResponse])
async def list_question_versions(
    question_id: int,
    request: Request,
    include_rejected_withdrawn: bool = Query(
        False,
        description="Include rejected and withdrawn versions (default: hidden)",
    ),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """List the versions of a question, newest first (EXAMCRAFT-201).

    Rejected and withdrawn versions are hidden unless
    ``include_rejected_withdrawn`` is set. Tenant scope and rights as the
    catalog (no visibility filter, TF-642).

    **Required:** Authenticated user
    """
    locale = get_request_locale(request, current_user)
    try:
        question = _get_scoped_question(db, question_id, current_user)
        if not question:
            raise api_error(404, "review_question_not_found", locale)
        versions = sorted(
            (
                v
                for v in question.versions
                if include_rejected_withdrawn
                or v.review_status not in _VERSION_REASON_STATUSES
            ),
            key=lambda v: v.version_number,
            reverse=True,
        )
        return _versions_to_responses(db, question, versions)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error listing versions of {question_id}: {e}", exc_info=True)
        raise api_error(500, "review_fetch_versions_failed", locale)


@router.get(
    "/{question_id}/versions/{version_id}",
    response_model=QuestionVersionDetailResponse,
)
async def get_question_version(
    question_id: int,
    version_id: int,
    request: Request,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """Full content and metadata of one version (EXAMCRAFT-201).

    The frontend computes the field diff from two such responses.

    **Required:** Authenticated user
    """
    locale = get_request_locale(request, current_user)
    try:
        question = _get_scoped_question(db, question_id, current_user)
        if not question:
            raise api_error(404, "review_question_not_found", locale)
        version = versions_svc.get_version(question, version_id)
        if version is None:
            raise api_error(404, "review_version_not_found", locale)
        return _versions_to_responses(db, question, [version], detail=True)[0]
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            f"Error fetching version {version_id} of {question_id}: {e}",
            exc_info=True,
        )
        raise api_error(500, "review_fetch_versions_failed", locale)


@router.post(
    "/{question_id}/versions",
    response_model=QuestionReviewResponse,
    status_code=201,
)
async def create_question_version(
    question_id: int,
    request: QuestionVersionCreate,
    http_request: Request,
    current_user: User = Depends(require_permission("edit_questions")),
    db: Session = Depends(get_db),
):
    """New ``pending`` version from the head content (409 if one is open).

    **Required Permission:** `edit_questions`
    """
    locale = get_request_locale(http_request, current_user)
    try:
        question = _get_scoped_question(db, question_id, current_user)
        if not question:
            raise api_error(404, "review_question_not_found", locale)
        versions_svc.lock_question(db, question)
        updates = {
            f: getattr(request, f)
            for f in versions_svc.EDITABLE_FIELDS
            if getattr(request, f) is not None
        }
        versions_svc.create_version(
            db, question, current_user, updates=updates, locale=locale
        )
        db.commit()
        db.refresh(question)
        _audit_question(
            db,
            AuditService.ACTION_CREATE_QUESTION_VERSION,
            current_user,
            question_id,
            http_request,
            fields=list(updates),
        )
        return _attach_reviewer_info(question, db, current_user)
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as e:
        db.rollback()
        _raise_for_integrity_error(e, locale)
    except Exception as e:
        db.rollback()
        logger.error(f"Error creating version for {question_id}: {e}", exc_info=True)
        raise api_error(500, "review_edit_failed", locale)


@router.post(
    "/{question_id}/versions/{version_id}/withdraw",
    response_model=QuestionReviewResponse,
)
async def withdraw_question_version(
    question_id: int,
    version_id: int,
    request: ReviewActionRequest,
    http_request: Request,
    current_user: User = Depends(require_permission("review_questions")),
    db: Session = Depends(get_db),
):
    """Withdraw an approved version (final, reason mandatory).

    Withdrawing the current approved version clears
    ``current_approved_version_id``: the question leaves the pool.

    **Required Permission:** `review_questions`
    """
    locale = get_request_locale(http_request, current_user)
    try:
        question = _get_scoped_question(db, question_id, current_user)
        if not question:
            raise api_error(404, "review_question_not_found", locale)
        versions_svc.lock_question(db, question)
        versions_svc.withdraw(
            db,
            question,
            version_id,
            current_user,
            request.reason or request.comment,
            locale=locale,
        )
        db.commit()
        enqueue_question_sync(question_id)  # EXAMCRAFT-16
        db.refresh(question)
        _audit_question(
            db,
            AuditService.ACTION_WITHDRAW_QUESTION,
            current_user,
            question_id,
            http_request,
        )
        return _attach_reviewer_info(question, db, current_user)
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error withdrawing version {version_id}: {e}", exc_info=True)
        raise api_error(500, "review_withdraw_failed", locale)


@router.post(
    "/{question_id}/versions/{version_id}/restore",
    response_model=QuestionReviewResponse,
    status_code=201,
)
async def restore_question_version(
    question_id: int,
    version_id: int,
    http_request: Request,
    current_user: User = Depends(require_permission("edit_questions")),
    db: Session = Depends(get_db),
):
    """New ``pending`` version with the content of any version of the question.

    409 if a version is already open or the question is archived. The restored
    version always needs a fresh approval.

    **Required Permission:** `edit_questions`
    """
    locale = get_request_locale(http_request, current_user)
    try:
        question = _get_scoped_question(db, question_id, current_user)
        if not question:
            raise api_error(404, "review_question_not_found", locale)
        versions_svc.lock_question(db, question)
        versions_svc.restore_version(
            db, question, version_id, current_user, locale=locale
        )
        db.commit()
        db.refresh(question)
        _audit_question(
            db,
            AuditService.ACTION_RESTORE_QUESTION_VERSION,
            current_user,
            question_id,
            http_request,
        )
        return _attach_reviewer_info(question, db, current_user)
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as e:
        db.rollback()
        _raise_for_integrity_error(e, locale)
    except Exception as e:
        db.rollback()
        logger.error(f"Error restoring version {version_id}: {e}", exc_info=True)
        raise api_error(500, "review_restore_version_failed", locale)


# ---------------------------------------------------------------------------
# TF-396: archive / restore / hard delete
# ---------------------------------------------------------------------------


class ArchiveRequest(BaseModel):
    """Request model for archiving."""

    reason: Optional[str] = Field(None, max_length=500)


class BulkDeleteRequest(BaseModel):
    """Request model for bulk hard delete."""

    ids: list[int] = Field(..., min_length=1, max_length=200)


class BlockedDeletion(BaseModel):
    """A question rejected in the bulk delete, with an i18n reason."""

    id: int
    reason: str


class BulkDeleteResult(BaseModel):
    """Result of a bulk hard delete: deleted IDs + rejected entries."""

    deleted: list[int]
    blocked: list[BlockedDeletion]


def _question_delete_block_reason(
    db: Session, question: QuestionReview, locale: str
) -> str | None:
    """i18n reason if the question may NOT be hard-deleted, else ``None``.

    Guard (TF-396): only archived questions that are not used in any exam
    may be hard-deleted. "Not used in any exam" transitively also covers
    student answers (attempt_answers -> exam_questions).
    """
    from models.exam import ExamQuestion

    if question.archived_at is None:
        return t("delete_requires_archive", locale=locale)
    in_exam = (
        db.query(ExamQuestion).filter(ExamQuestion.question_id == question.id).first()
    )
    if in_exam is not None:
        return t("delete_in_exam", locale=locale)
    return None


@router.post("/{question_id}/archive", response_model=QuestionReviewResponse)
async def archive_question(
    question_id: int,
    request: ArchiveRequest,
    http_request: Request,
    current_user: User = Depends(require_permission("review_questions")),
    db: Session = Depends(get_db),
):
    """Archive a question (orthogonal to review_status).

    Hides the question from the bank/lists; it is retained in exams.

    **Required Permission:** `review_questions`
    """
    locale = get_request_locale(http_request, current_user)
    try:
        question = _get_scoped_question(db, question_id, current_user)
        if not question:
            raise api_error(404, "review_question_not_found", locale)
        if question.archived_at is not None:
            raise api_error(409, "archive_already_archived", locale)

        question.archived_at = datetime.utcnow()
        question.archived_by = current_user.id
        question.archive_reason = request.reason
        versions_svc.record_metadata_change(
            db,
            question,
            current_user,
            {"archived_at": {"old": None, "new": "set"}},
            action="archived",
            reason=request.reason or "Question archived",
        )
        db.commit()
        enqueue_question_sync(question_id)  # EXAMCRAFT-16
        db.refresh(question)
        logger.info(f"Archived question {question_id} by {current_user.email}")
        return _attach_reviewer_info(question, db, current_user)
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error archiving question {question_id}: {e}", exc_info=True)
        raise api_error(500, "archive_failed", locale)


@router.post("/{question_id}/restore", response_model=QuestionReviewResponse)
async def restore_question(
    question_id: int,
    http_request: Request,
    current_user: User = Depends(require_permission("review_questions")),
    db: Session = Depends(get_db),
):
    """Restore an archived question (status remains unchanged).

    **Required Permission:** `review_questions`
    """
    locale = get_request_locale(http_request, current_user)
    try:
        question = _get_scoped_question(db, question_id, current_user)
        if not question:
            raise api_error(404, "review_question_not_found", locale)
        if question.archived_at is None:
            raise api_error(409, "archive_not_archived", locale)

        question.archived_at = None
        question.archived_by = None
        question.archive_reason = None
        versions_svc.record_metadata_change(
            db,
            question,
            current_user,
            {"archived_at": {"old": "set", "new": None}},
            action="unarchived",
            reason="Question unarchived",
        )
        db.commit()
        enqueue_question_sync(question_id)  # EXAMCRAFT-16
        db.refresh(question)
        logger.info(f"Restored question {question_id} by {current_user.email}")
        return _attach_reviewer_info(question, db, current_user)
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error restoring question {question_id}: {e}", exc_info=True)
        raise api_error(500, "restore_failed", locale)


@router.delete("/{question_id}", status_code=200)
async def delete_question(
    question_id: int,
    http_request: Request,
    current_user: User = Depends(require_permission("delete_questions")),
    db: Session = Depends(get_db),
):
    """Permanently delete a question (hard delete). Triple-guarded.

    Preconditions: the question is archived, is not used in any exam, and
    the caller has `delete_questions`. Writes an audit snapshot before the
    row disappears (via FK cascade).

    **Required Permission:** `delete_questions`
    """
    locale = get_request_locale(http_request, current_user)
    try:
        question = _get_scoped_question(db, question_id, current_user)
        if not question:
            raise api_error(404, "review_question_not_found", locale)

        block = _question_delete_block_reason(db, question, locale)
        if block:
            raise AppHTTPException(
                409, block, error_code="question_review_delete_blocked"
            )

        # Capture a snapshot for the audit log BEFORE deletion (review_history
        # dies along with it via cascade). The delete is staged first and then
        # committed atomically together with the audit insert:
        # AuditService.log_action owns the commit; if the audit insert fails
        # it also rolls back the delete and returns None -> we abort with 500.
        # This way there's never a delete without an audit, nor an orphan
        # audit for a question that still exists.
        snapshot = {
            "question_text": content_of(question).question_text,
            "review_status": question.review_status,
            "topic": content_of(question).topic,
            "created_by": question.created_by,
        }
        db.delete(question)
        db.flush()
        audit = AuditService.log_question_action(
            db,
            AuditService.ACTION_DELETE_QUESTION,
            current_user.id,
            question_id,
            request=http_request,
            additional_data=snapshot,
        )
        if audit is None:
            raise api_error(500, "delete_failed", locale)
        enqueue_question_sync(question_id)  # EXAMCRAFT-16 (removes the entry)
        logger.info(f"Hard-deleted question {question_id} by {current_user.email}")
        return {"deleted": True, "id": question_id}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error deleting question {question_id}: {e}", exc_info=True)
        raise api_error(500, "delete_failed", locale)


@router.post("/bulk-delete", response_model=BulkDeleteResult, status_code=200)
async def bulk_delete_questions(
    request: BulkDeleteRequest,
    http_request: Request,
    current_user: User = Depends(require_permission("delete_questions")),
    db: Session = Depends(get_db),
):
    """Bulk hard delete. Each ID individually guarded and individually
    committed atomically.

    For each question, the delete is staged and committed atomically via
    the (self-committing) audit insert; if the audit fails, it rolls back
    that delete and the ID ends up in ``blocked``. Already-committed IDs
    remain in place on an unexpected error; the in-flight, uncommitted
    question is rolled back.

    **Required Permission:** `delete_questions`
    """
    locale = get_request_locale(http_request, current_user)
    deleted: list[int] = []
    blocked: list[dict] = []
    try:
        for qid in request.ids:
            question = _get_scoped_question(db, qid, current_user)
            if not question:
                blocked.append(
                    {"id": qid, "reason": t("review_question_not_found", locale=locale)}
                )
                continue
            reason = _question_delete_block_reason(db, question, locale)
            if reason:
                blocked.append({"id": qid, "reason": reason})
                continue
            snapshot = {
                "question_text": content_of(question).question_text,
                "review_status": question.review_status,
                "bulk": True,
            }
            db.delete(question)
            db.flush()
            audit = AuditService.log_question_action(
                db,
                AuditService.ACTION_DELETE_QUESTION,
                current_user.id,
                qid,
                request=http_request,
                additional_data=snapshot,
            )
            if audit is None:
                # Audit failed -> log_action has already rolled back this
                # delete; report the ID as blocked instead of silently deleting.
                blocked.append({"id": qid, "reason": t("delete_failed", locale=locale)})
                continue
            deleted.append(qid)
            enqueue_question_sync(qid)  # EXAMCRAFT-16 (removes the entry)
        logger.info(f"Bulk-deleted {len(deleted)} questions by {current_user.email}")
        return {"deleted": deleted, "blocked": blocked}
    except Exception as e:
        db.rollback()
        logger.error(f"Error in bulk delete: {e}", exc_info=True)
        raise api_error(500, "delete_failed", locale)


@router.get("/{question_id}/comments", response_model=List[CommentResponse])
async def get_comments(
    question_id: int,
    request: Request,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """
    Fetch all comments for a question

    **Required:** Authenticated user
    """
    locale = get_request_locale(request, current_user)
    try:
        # Check if question exists
        question = _get_scoped_question(db, question_id, current_user)

        if not question:
            raise api_error(404, "review_question_not_found", locale)

        # Get Comments
        comments = (
            db.query(ReviewComment)
            .filter(ReviewComment.question_id == question_id)
            .order_by(ReviewComment.created_at.desc())
            .all()
        )

        return comments

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching comments for question {question_id}: {e}")
        raise api_error(500, "review_fetch_comments_failed", locale)


@router.post("/{question_id}/comments", response_model=CommentResponse, status_code=201)
async def add_comment(
    question_id: int,
    request: CommentCreate,
    http_request: Request,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """
    Add a comment to a question

    **Required:** Authenticated user
    """
    locale = get_request_locale(http_request, current_user)
    try:
        # Check if question exists
        question = _get_scoped_question(db, question_id, current_user)

        if not question:
            raise api_error(404, "review_question_not_found", locale)

        # Create Comment
        comment = ReviewComment(
            question_id=question.id,
            comment_text=request.comment_text,
            comment_type=request.comment_type,
            author=f"{current_user.first_name} {current_user.last_name}",
            author_role="reviewer"
            if _is_head_reviewer(question, current_user)
            else "user",
        )

        db.add(comment)
        db.commit()
        db.refresh(comment)

        logger.info(f"Added comment to question {question_id} by {current_user.email}")
        return comment

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error adding comment to question {question_id}: {e}")
        raise api_error(500, "review_add_comment_failed", locale)


@router.get("/{question_id}/history", response_model=List[HistoryResponse])
async def get_question_history(
    question_id: int,
    request: Request,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """
    Fetch the history for a question

    **Required:** Authenticated user
    """
    locale = get_request_locale(request, current_user)
    try:
        # Check if question exists
        question = _get_scoped_question(db, question_id, current_user)

        if not question:
            raise api_error(404, "review_question_not_found", locale)

        # Get History
        history = (
            db.query(ReviewHistory)
            .filter(ReviewHistory.question_id == question_id)
            .order_by(ReviewHistory.changed_at.desc())
            .all()
        )

        return _history_out(db, question, history, current_user)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching history for question {question_id}: {e}")
        raise api_error(500, "review_fetch_history_failed", locale)


# --- Tag Endpoints ---


class _SetTagsRequest(BaseModel):
    tag_ids: list[int]


class _QuestionTagsOut(BaseModel):
    tags: list[TagOut]


def _validate_assignable_tags(
    db: Session,
    tag_ids: Iterable[int],
    current_user: User,
    locale: str,
    question_institution_id: Optional[int] = None,
) -> None:
    """422 unless every tag is visible to the user and not archived.

    With ``question_institution_id``, the people of that institution must be able
    to see the tags too. Matters for superusers, who edit questions of others.
    """
    tag_ids = set(tag_ids)
    conditions = [shared_tag_condition(current_user.institution_id)]
    if question_institution_id is not None:
        conditions.append(shared_tag_condition(question_institution_id))
    # Personal tags are excluded: other people see the tags of a question.
    visible = db.query(Tag).filter(Tag.id.in_(tag_ids), *conditions).all()
    if len(visible) != len(tag_ids):
        raise api_error(422, "question_review_tag_ids_invalid", locale)
    for tag in visible:
        if tag.is_archived:
            raise api_error(422, "question_review_tag_archived", locale, name=tag.name)


def _assign_tags_to_question(
    db: Session,
    question: QuestionReview,
    tag_ids: list[int],
    current_user: User,
    locale: str = DEFAULT_LOCALE,
) -> dict[str, list[int]]:
    """Assigns tags to a question (replaces all existing ones the user can see).

    Validates institution membership and archived status. Cross-tenant
    enumeration is prevented: unknown and foreign tag IDs produce the same
    422 response, without echoing the IDs back.

    Returns the visible tag IDs before and after, for the question history. The
    history is shown to users, so kept tags they cannot see are not in it.
    """
    requested = set(tag_ids)
    shown = visible_linked_tags(question.tags, current_user, question.institution_id)
    shown_ids = {tag.id for tag in shown}
    _validate_assignable_tags(
        db, requested - shown_ids, current_user, locale, question.institution_id
    )
    for tag in shown:
        if tag.id in requested and tag.is_archived:
            raise api_error(422, "question_review_tag_archived", locale, name=tag.name)

    db.query(QuestionTag).filter(
        QuestionTag.question_id == question.id,
        QuestionTag.tag_id.in_(shown_ids - requested),
    ).delete(synchronize_session=False)
    for tag_id in sorted(requested - shown_ids):
        db.add(QuestionTag(question_id=question.id, tag_id=tag_id))

    db.flush()
    return {"old": sorted(shown_ids), "new": sorted(requested)}


def _question_tags_out(question: QuestionReview, viewer: User) -> _QuestionTagsOut:
    return _QuestionTagsOut(
        tags=visible_linked_tags(question.tags, viewer, question.institution_id)
    )


@router.post("/{question_id}/tags", response_model=_QuestionTagsOut)
async def set_question_tags(
    request: Request,
    question_id: int,
    body: _SetTagsRequest,
    current_user: User = Depends(require_permission("edit_questions")),
    db: Session = Depends(get_db),
):
    """Set tags on a question (replaces all existing tags the user can see)."""
    locale = get_request_locale(request, current_user)
    question = _get_scoped_question(db, question_id, current_user)
    if not question:
        raise api_error(404, "question_review_question_not_found", locale)
    versions_svc.lock_question(db, question)  # before its tags are read
    db.expire(question, ["tags"])

    change = _assign_tags_to_question(
        db, question, body.tag_ids, current_user, locale=locale
    )
    versions_svc.record_metadata_change(
        db,
        question,
        current_user,
        {"tags": change},
    )
    db.commit()
    db.refresh(question)
    return _question_tags_out(question, current_user)


@router.delete("/{question_id}/tags/{tag_id}", response_model=_QuestionTagsOut)
async def remove_question_tag(
    request: Request,
    question_id: int,
    tag_id: int,
    current_user: User = Depends(require_permission("edit_questions")),
    db: Session = Depends(get_db),
):
    """Remove a single tag from a question."""
    locale = get_request_locale(request, current_user)
    question = _get_scoped_question(db, question_id, current_user)
    if not question:
        raise api_error(404, "question_review_question_not_found", locale)
    versions_svc.lock_question(db, question)  # before its tags are read
    db.expire(question, ["tags"])

    # A linked tag the user cannot see stays; the answer is the same as for one
    # that is not linked.
    shown = visible_linked_tags(question.tags, current_user, question.institution_id)
    removed = tag_id in {tag.id for tag in shown} and (
        db.query(QuestionTag)
        .filter(
            QuestionTag.question_id == question_id,
            QuestionTag.tag_id == tag_id,
        )
        .delete()
    )
    if removed:
        versions_svc.record_metadata_change(
            db,
            question,
            current_user,
            {"tags": {"removed": [tag_id]}},
        )
    db.commit()
    db.refresh(question)
    return _question_tags_out(question, current_user)


class QuestionCheckHint(BaseModel):
    """Ein Hinweis des Fragenchecks: Feld, Schweregrad, Begründung."""

    field: str
    severity: str
    rule: str
    reason: str


class QuestionCheckResponse(BaseModel):
    """Ergebnis des regelbasierten Fragenchecks (Hinweise, keine Freigabe)."""

    hints: list[QuestionCheckHint]


@router.post("/{question_id}/check", response_model=QuestionCheckResponse)
async def check_question_rules(
    question_id: int,
    http_request: Request,
    current_user: User = Depends(require_permission("review_questions")),
    db: Session = Depends(get_db),
):
    """
    Regelbasierter Fragencheck der aktuellen Version (EXAMCRAFT-227).

    Automatische Hinweise, keine Freigabe: warnt, sperrt nie, ändert nichts an
    der Frage. Ohne LLM, für alle Tarife, zählt nie gegen das Kontingent.
    Ein leeres Ergebnis heisst «Keine Auffälligkeiten gefunden».

    **Required Permission:** `review_questions`
    """
    locale = get_request_locale(http_request, current_user)
    try:
        question = _get_scoped_question(db, question_id, current_user)
        if not question:
            raise api_error(404, "review_question_not_found", locale)

        source = versions_svc.head_version(question)
        if source is None:  # invariant: every question has a version
            raise LookupError(f"Question {question.id} has no version")
        hints = check_question(
            question_type=source.question_type,
            question_text=source.question_text,
            options=source.options,
            correct_answer=source.correct_answer,
            explanation=source.explanation,
            difficulty=source.difficulty,
        )
        # Nur Metadaten: weder Fragetext noch Hinweistexte, kein Versionsfeld.
        # Der Check ändert nichts: fehlt der Audit-Eintrag, bleibt die Antwort
        # gültig, der Fehler ist aber sichtbar (log_action loggt mit error_id).
        audit_entry = AuditService.log_question_action(
            db,
            AuditService.ACTION_AI_CHECK_RUN,
            current_user.id,
            question_id,
            request=http_request,
            additional_data={
                "stage": "rules",
                "hint_count": len(hints),
                "warning_count": sum(1 for h in hints if h.severity == "warning"),
            },
        )
        if audit_entry is None:
            logger.error(
                "Audit entry ai_check_run for question %s was not persisted",
                question_id,
            )
        return QuestionCheckResponse(hints=[h.to_dict() for h in hints])
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error checking question {question_id}: {e}", exc_info=True)
        raise api_error(500, "review_check_failed", locale)
