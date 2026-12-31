"""
RAG-based exam creation API endpoints for ExamCraft AI
Implements document-based question generation with retrieval-augmented generation
"""

import uuid
from datetime import datetime, timedelta, timezone
from typing import List, Literal, Optional, Dict, Any
from fastapi import APIRouter, HTTPException, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from database import get_db

# IMPORTANT: Import module reference instead of direct import to allow
# runtime replacement of rag_service singleton by Premium package in main.py
import services.rag_service as rag_service_module
from services.rag_service import RAGExamRequest
from services.access_audit import audited_access, current_access
from services.document_service import document_service
from services.generation_job_state import (
    QUEUED_STUCK_THRESHOLD,
    TERMINAL_STATUSES,
    CeleryUnknown,
    WriteOutcome,
    read_state,
    set_terminal_status,
    sync_phantom,
)
from services.question_quota import reserve_questions
from models.auth import User
from models.competency import CompetencyFramework
from models.document import Document, DocumentStatus
from models.question_generation_job import QuestionGenerationJob
from tasks.question_tasks import generate_questions_task
from schemas.task import (
    GenerateExamTaskResponse,
)
from schemas.active_tasks import (
    ActiveTaskInfo,
    ActiveTasksResponse,
    TaskResultResponse,
)
from services.translation_service import t, get_request_locale
from utils.auth_utils import (
    get_current_active_user,
    get_current_superuser,
    require_permission,
)
from utils.document_visibility import (
    filter_documents_for_user,
    is_document_visible_for,
    get_accessible_org_unit_ids_for,
)
from utils.competency_visibility import is_framework_visible_for
from utils.thread_completion import run_to_completion
import logging
from errors import api_error

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/rag", tags=["RAG Exams"])


# Pydantic Models
class PromptConfig(BaseModel):
    """Configuration for a prompt"""

    prompt_id: str = Field(..., description="Prompt UUID")
    variables: Optional[Dict[str, Any]] = Field(
        None, description="Template variables for the prompt"
    )


class RAGExamRequestModel(BaseModel):
    """Request model for RAG-based exam creation"""

    topic: str = Field(
        ..., description="Topic of the exam", min_length=3, max_length=200
    )
    # Required and non-empty (TF-969): without it the generation's vector
    # search runs unfiltered over the whole index and foreign chunk text
    # reaches the prompt — the visibility check below only covers listed IDs.
    document_ids: List[int] = Field(
        ..., description="Document IDs to generate from", min_length=1
    )
    question_count: int = Field(5, description="Number of questions", ge=1, le=20)
    question_types: Optional[List[str]] = Field(
        ["single_choice", "open_ended"], description="Question types"
    )
    difficulty: Literal["easy", "medium", "hard"] = Field(
        "medium", description="Difficulty level"
    )
    language: str = Field("de", description="Language")
    context_chunks_per_question: int = Field(
        3, description="Context chunks per question", ge=1, le=10
    )

    prompt_config: Optional[Dict[str, PromptConfig]] = Field(
        None,
        description="Prompt configuration per question type (e.g. {'single_choice': {...}, 'open_ended': {...}})",
    )
    tag_ids: List[int] = Field(
        default_factory=list,
        description="Tag IDs assigned to all generated questions",
    )
    framework_id: Optional[int] = Field(
        None,
        description="Competency framework ID (optional)",
    )
    competencies_override: Optional[str] = Field(
        None,
        max_length=20000,
        description="Free-text override of the {{ competencies }} variable (takes precedence over framework)",
    )


def resolve_framework_for_user(db, framework_id, user):
    """Resolve+visibility-check a ``framework_id`` for ``user``: exists,
    not archived, same institution, and visible per
    ``utils.competency_visibility.is_framework_visible_for`` (private/team/
    institution + ``competencies:read_all`` admin bypass). Returns the
    ``CompetencyFramework`` or ``None`` (also for ``framework_id is None``).

    Shared by ``resolve_competencies_text`` (drives the ``{{ competencies }}``
    text injected into the generation prompt) and ``generate_rag_exam``
    (drives the ``framework_id`` persisted onto the generated questions for
    competency-code tagging in ``tasks.question_tasks._persist_questions``).

    TF-644 follow-up (PR #194 review): before this split, ``generate_rag_exam``
    passed the raw, unchecked ``request.framework_id`` straight into
    ``RAGExamRequest``/``_persist_questions``, whose ``Competency`` lookup has
    no institution/visibility filter of its own — so even though
    ``resolve_competencies_text`` correctly withheld the *text* for an
    invisible/cross-tenant framework, its id still reached competency-code
    tagging, and a model-emitted ``competency_code`` colliding with one in
    that hidden framework would set ``question_versions.competency_id`` to a
    competency the requesting user was never allowed to see — surfaced back
    to them via ``CompetencyBrief``. Both callers now resolve through this
    single gate so an unresolvable/invisible id can never reach either path.
    """
    if framework_id is None:
        return None
    fw = (
        db.query(CompetencyFramework)
        .filter(
            CompetencyFramework.id == framework_id,
            CompetencyFramework.institution_id == user.institution_id,
            CompetencyFramework.is_archived.is_(False),
        )
        .first()
    )
    if fw is None or not is_framework_visible_for(user, fw, db):
        return None
    return fw


def resolve_competencies_text(db, framework_id, override, user):
    """Resolve the {{ competencies }} value: free-text override wins; else the
    selected framework's rendered_text (institution-scoped, not archived,
    visible to ``user``); else None.

    An explicitly chosen but unresolvable ``framework_id`` (deleted,
    archived, foreign institution, or — since TF-644 — not visible to
    ``user``) is logged — otherwise the exam would generate silently
    without a competency reference, even though the user selected a
    framework.

    TF-644: before this change, the framework selection ignored visibility
    entirely — any institution-wide framework was selectable via a directly
    set ``framework_id``, including a private/team-scoped framework
    belonging to another user (the frontend dropdown is filtered via
    ``list_frameworks``, but the API itself checked nothing). Mirrors how
    TF-643 closed the analogous Moodle-endpoint gap for exams.
    """
    if override and override.strip():
        return override
    if framework_id is None:
        return None
    fw = resolve_framework_for_user(db, framework_id, user)
    if fw is None:
        logger.warning(
            "resolve_competencies_text: framework_id=%s nicht auflösbar "
            "(gelöscht/archiviert/fremde Institution/nicht sichtbar für "
            "user=%s, institution=%s) — Kompetenz-Injektion entfällt für "
            "diese Generierung",
            framework_id,
            user.id,
            user.institution_id,
        )
        return None
    return fw.rendered_text


class RAGContextResponse(BaseModel):
    """Response model for RAG context"""

    query: str
    total_chunks: int
    total_similarity_score: float
    source_documents: List[Dict[str, Any]]
    context_length: int
    # TF-736: how many questions the material is expected to yield for the
    # requested count — the generation's `effective_count`. Only set when the
    # request carried `question_count`.
    estimated_question_count: Optional[int] = None


class ContextRetrievalRequest(BaseModel):
    """Request model for context retrieval"""

    query: str = Field(..., description="Search query", min_length=3, max_length=500)
    # Required and non-empty: without it the vector search runs unfiltered
    # over the whole index and `source_documents` would name other users'
    # documents — the visibility check below only covers listed IDs.
    document_ids: List[int] = Field(
        ..., description="Document IDs to search in", min_length=1
    )
    max_chunks: int = Field(5, description="Maximum number of chunks", ge=1, le=20)
    min_similarity: Optional[float] = Field(
        0.01,
        description="Minimum similarity score (low for maximum recall)",
        ge=0.0,
        le=1.0,
    )
    # TF-736: with `question_count`, the retrieval mirrors the generation's
    # (chunk budget from these two values, `max_chunks` is ignored) and the
    # response carries `estimated_question_count`. Same limits as
    # RAGExamRequestModel.
    question_count: Optional[int] = Field(
        None, description="Requested number of questions", ge=1, le=20
    )
    context_chunks_per_question: int = Field(
        3, description="Context chunks per question", ge=1, le=10
    )


def _documents_usable_by(
    user: User, document_ids: Optional[List[int]], db: Session
) -> bool:
    """True if ``document_ids`` is non-empty and every document exists, is
    visible to ``user`` and is processed — the same conditions
    ``generate_rag_exam`` enforces on a fresh request (TF-969)."""
    if not document_ids:
        return False
    accessible_org_unit_ids = get_accessible_org_unit_ids_for(user, db)
    for doc_id in document_ids:
        document = document_service.get_document_by_id(doc_id, db)
        if (
            not document
            or not is_document_visible_for(
                user, document, db, accessible_org_unit_ids=accessible_org_unit_ids
            )
            or document.status != DocumentStatus.PROCESSED
        ):
            return False
    return True


def _prompts_usable_by(user: User, prompt_ids: List[str], db: Session) -> bool:
    """True if ``user`` may use every prompt in ``prompt_ids`` (EXAMCRAFT-385).

    The rag_service singleton decides, because only the edition with the
    prompt library knows prompts. The Core placeholder raises, which ends the
    request with a 500 before a job exists.
    """
    return not prompt_ids or rag_service_module.rag_service.prompts_usable_by(
        prompt_ids, user, db
    )


# API Endpoints
@router.post("/generate-exam", response_model=GenerateExamTaskResponse)
@audited_access("POST /api/v1/rag/generate-exam", resource="question_generation_job")
async def generate_rag_exam(
    request: RAGExamRequestModel,
    http_request: Request,
    current_user: User = Depends(require_permission("create_questions")),
    db: Session = Depends(get_db),
):
    """
    Starts asynchronous question generation via a Celery task.
    Returns task_id immediately — progress via WebSocket /ws/tasks/{task_id}.

    **Required Permission:** `create_questions` (Dozent, Assistant, Admin)

    - **topic**: topic of the exam (3-200 characters)
    - **document_ids**: documents to generate from (required, non-empty)
    - **question_count**: number of questions (1-20, default: 5)
    - **question_types**: question types (single_choice, multiple_choice, open_ended, true_false)
    - **difficulty**: difficulty level (easy, medium, hard)
    - **language**: language (de, en)
    - **context_chunks_per_question**: context chunks per question (1-10)
    """
    locale = get_request_locale(http_request, current_user)
    access = current_access()
    access.scope(request.document_ids)
    try:
        # Computed once per request, not once per document (TF-620 perf
        # fix) — is_document_visible_for's team-visibility branch would
        # otherwise re-run the hierarchical Org-Unit membership lookup
        # for every id in a client-supplied document_ids list.
        accessible_org_unit_ids = get_accessible_org_unit_ids_for(current_user, db)
        for doc_id in request.document_ids:
            document = document_service.get_document_by_id(doc_id, db)
            # Visibility check (TF-354): 404 instead of 403 — a foreign
            # private document must not leak via the RAG path.
            if not document or not is_document_visible_for(
                current_user,
                document,
                db,
                accessible_org_unit_ids=accessible_org_unit_ids,
            ):
                raise api_error(404, "rag_document_not_found", locale)

            # Check whether the document is processed
            if document.status != DocumentStatus.PROCESSED:
                raise api_error(400, "rag_document_not_processed", locale)

        # Validate question types
        valid_types = ["single_choice", "multiple_choice", "open_ended", "true_false"]
        if request.question_types:
            for qtype in request.question_types:
                if qtype not in valid_types:
                    raise api_error(400, "rag_invalid_question_type", locale)

        if request.tag_ids:
            from models.tag import Tag as TagModel
            from utils.resource_visibility import shared_tag_condition

            visible = (
                db.query(TagModel)
                .filter(
                    TagModel.id.in_(request.tag_ids),
                    shared_tag_condition(current_user.institution_id),
                )
                .all()
            )
            if len(visible) != len(set(request.tag_ids)):
                raise api_error(422, "rag_tag_ids_invalid", locale)
            for tag in visible:
                if tag.is_archived:
                    raise api_error(422, "rag_tag_archived", locale, name=tag.name)

        # Same answer for a missing and an invisible prompt, so that it does
        # not reveal whether a foreign ID exists (EXAMCRAFT-385).
        prompt_ids = [c.prompt_id for c in (request.prompt_config or {}).values()]
        if not _prompts_usable_by(current_user, prompt_ids, db):
            logger.warning(
                "Generation rejected: a prompt of %s is missing or not visible "
                "to user %s",
                prompt_ids,
                current_user.id,
            )
            raise api_error(404, "rag_prompt_unavailable", locale)

        # Serialize the request
        prompt_config_dict = None
        if request.prompt_config:
            prompt_config_dict = {}
            for question_type, config in request.prompt_config.items():
                prompt_config_dict[question_type] = {
                    "prompt_id": config.prompt_id,
                    "variables": config.variables,
                }

        if not current_user.institution:
            raise api_error(403, "rag_no_institution", locale)

        competencies_text = resolve_competencies_text(
            db,
            framework_id=request.framework_id,
            override=request.competencies_override,
            user=current_user,
        )
        # TF-644 review follow-up: persist the *resolved* (visibility-checked)
        # framework id, not the raw client-supplied one — see
        # resolve_framework_for_user's docstring. request.framework_id alone
        # would let an invisible/cross-tenant framework's id reach
        # tasks.question_tasks._persist_questions' unfiltered Competency
        # lookup even though its text is correctly withheld above.
        resolved_framework = resolve_framework_for_user(
            db, request.framework_id, current_user
        )

        rag_request = RAGExamRequest(
            topic=request.topic,
            document_ids=request.document_ids,
            question_count=request.question_count,
            question_types=request.question_types,
            difficulty=request.difficulty,
            language=request.language,
            context_chunks_per_question=request.context_chunks_per_question,
            prompt_config=prompt_config_dict,
            tag_ids=request.tag_ids,
            framework_id=resolved_framework.id if resolved_framework else None,
            competencies=competencies_text,
            # Whose quota holds the pending job, also after a user transfer.
            institution_id=current_user.institution_id,
        )
        request_data = rag_request.model_dump(mode="json")

        # Generate the UUID up front — used both as the DB record key and
        # as the Celery task_id.
        task_id = str(uuid.uuid4())
        access.resource_id = task_id
        job = QuestionGenerationJob(
            task_id=task_id,
            user_id=current_user.id,
            topic=request.topic,
            question_count=request.question_count,
            request_data=request_data,
        )

        # The pending job holds its questions in the monthly quota. In a thread,
        # because it waits for other requests of the institution (EXAMCRAFT-444).
        def store_job() -> None:
            reserve_questions(
                db,
                current_user.institution,
                request.question_count,
                user=current_user,
                request=http_request,
                locale=locale,
            )
            db.add(job)
            db.commit()

        def remove_job(_=None) -> None:
            db.delete(job)
            db.commit()

        await run_to_completion(store_job, undo=remove_job)

        # Dispatch the Celery task — clean up the job on failure
        try:
            generate_questions_task.apply_async(
                args=[
                    request_data,
                    str(current_user.id),
                    request_data["institution_id"],
                ],
                task_id=task_id,
                queue="question_generation",
            )
        except Exception as broker_error:
            # Before the cleanup, which may fail as well.
            logger.error(
                "Celery broker unreachable, task_id=%s: %s",
                task_id,
                broker_error,
                exc_info=True,
            )
            remove_job()
            raise api_error(503, "rag_task_queue_unavailable", locale)

        logger.info(
            f"Fragengenerierung gestartet: task_id={task_id}, "
            f"user={current_user.id}, topic_length={len(request.topic)}"
        )

        from services.audit_service import AuditService

        AuditService.log_action(
            db,
            action="create_question",
            status=AuditService.STATUS_SUCCESS,
            user_id=current_user.id,
            resource_type="question",
            resource_id=task_id,
            request=http_request,
            additional_data={
                "topic": request.topic,
                "question_count": request.question_count,
            },
        )

        return GenerateExamTaskResponse(
            task_id=task_id,
            message="Fragengenerierung gestartet",
        )

    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"RAG exam generation failed: {e}", exc_info=True)
        raise api_error(500, "rag_generation_failed", locale)


@router.post("/retry-generation/{task_id}", response_model=GenerateExamTaskResponse)
@audited_access(
    "POST /api/v1/rag/retry-generation/{task_id}",
    resource="question_generation_job",
    id_param="task_id",
)
async def retry_generation(
    task_id: str,
    http_request: Request,
    current_user: User = Depends(require_permission("create_questions")),
    db: Session = Depends(get_db),
):
    """
    Retry a failed generation job using the same parameters.
    Creates a new Celery task from the stored request_data.
    """
    locale = get_request_locale(http_request, current_user)
    try:
        original_job = (
            db.query(QuestionGenerationJob)
            .filter(QuestionGenerationJob.task_id == task_id)
            .first()
        )

        if not original_job:
            raise api_error(404, "rag_task_not_found", locale)

        stored = original_job.request_data
        current_access().scope(
            stored.get("document_ids") if isinstance(stored, dict) else None
        )

        # Owner check (superuser bypass with audit log)
        from utils.auth_utils import enforce_resource_access

        enforce_resource_access(
            obj=original_job,
            user=current_user,
            action="retry",
            db=db,
            resource_type="question_generation_job",
            request=http_request,
        )

        # TF-964: questions linked to this job were committed together with
        # its SUCCESS, so the run has finished even if the panel still shows
        # Celery's FAILURE (worker lost after the commit). Retrying would
        # generate the set again and charge the quota twice. Jobs from before
        # TF-964 have no link recorded and are not detected here. A linked
        # job that is not SUCCESS breaks that invariant; it is repaired and
        # logged.
        from services.generation_job_result import linked_question_ids

        if linked_question_ids(db, original_job):
            if original_job.status != "SUCCESS":
                logger.warning(
                    "Generation job for task %s had status %s despite linked "
                    "questions — repaired to SUCCESS",
                    task_id,
                    original_job.status,
                )
                set_terminal_status(original_job, "SUCCESS")
                db.commit()
            raise api_error(409, "rag_retry_already_succeeded", locale)

        # EXAMCRAFT-356: the panel offers a retry once Celery reports the task as
        # failed. If the task could not write its own status (e.g. killed by the
        # hard time limit), the row stays PENDING until the watchdog runs; settle
        # it here instead of rejecting the retry until then.
        if original_job.status not in TERMINAL_STATUSES:
            state = read_state(task_id, db=db, job=original_job, log_error=False)
            if isinstance(state.celery, CeleryUnknown):
                logger.warning(
                    "Retry of task %s: Celery state unreadable: %r",
                    task_id,
                    state.celery.cause,
                )
                raise api_error(503, "rag_task_status_unavailable", locale)
            if state.phantom and state.celery_status in ("FAILURE", "REVOKED"):
                outcome = sync_phantom(state)
                if outcome is WriteOutcome.FAILED:
                    raise api_error(503, "rag_task_status_unavailable", locale)
                if outcome is WriteOutcome.KEPT_SUCCESS:
                    raise api_error(409, "rag_retry_already_succeeded", locale)
                db.refresh(original_job)

        if original_job.status not in ("FAILURE", "REVOKED"):
            raise api_error(400, "rag_retry_only_failed", locale)

        if not original_job.request_data or not isinstance(
            original_job.request_data, dict
        ):
            raise api_error(400, "rag_retry_no_request_data", locale)

        # Preserve original ownership across retries. For owner-driven retries
        # this is a no-op (original_user is current_user). For superuser-bypass
        # retries this is critical: the original job's request_data is scoped
        # to the original institution (exam_id, document filenames), so
        # creating the new job under the superuser's user/institution would
        # silently move quota consumption and resulting QuestionReview rows
        # into the wrong institution.
        if original_job.user_id == current_user.id:
            owner_user = current_user
        else:
            owner_user = db.query(User).filter(User.id == original_job.user_id).first()
            if owner_user is None or owner_user.institution is None:
                raise api_error(400, "rag_retry_owner_unavailable", locale)

        if not owner_user.institution:
            raise api_error(403, "rag_no_institution", locale)

        # TF-969: re-check the stored documents at replay time, for the job's
        # owner. A job stored before document_ids became required lacks them,
        # and replaying it would search the whole index; a document may also
        # have been deleted or unshared since the original run.
        if not _documents_usable_by(
            owner_user, original_job.request_data.get("document_ids"), db
        ):
            logger.warning(
                "Retry of task %s rejected: stored document_ids missing or no "
                "longer usable by owner %s",
                task_id,
                owner_user.id,
            )
            raise api_error(400, "rag_retry_documents_unavailable", locale)

        # EXAMCRAFT-385: same for the stored prompts. The job may predate the
        # check in generate_rag_exam, or the prompt was unshared or deleted.
        # Prompts of types the job does not generate are dropped, not checked:
        # the form used to store them, and nobody can edit a stored job.
        request_data = dict(original_job.request_data)
        question_types = request_data.get("question_types")
        prompt_config = {
            question_type: config
            for question_type, config in (
                request_data.get("prompt_config") or {}
            ).items()
            if not question_types or question_type in question_types
        }
        request_data["prompt_config"] = prompt_config or None
        prompt_ids = [c["prompt_id"] for c in prompt_config.values()]
        if not _prompts_usable_by(owner_user, prompt_ids, db):
            logger.warning(
                "Retry of task %s rejected: a stored prompt of %s is missing or "
                "not visible to owner %s",
                task_id,
                prompt_ids,
                owner_user.id,
            )
            raise api_error(404, "rag_prompt_unavailable", locale)

        request_data["institution_id"] = owner_user.institution_id

        new_task_id = str(uuid.uuid4())
        new_job = QuestionGenerationJob(
            task_id=new_task_id,
            user_id=owner_user.id,
            topic=original_job.topic,
            question_count=original_job.question_count,
            request_data=request_data,
        )
        previously_dismissed_at = original_job.dismissed_at

        # Like in generate_rag_exam.
        def store_job() -> None:
            reserve_questions(
                db,
                owner_user.institution,
                request_data.get("question_count", 5),
                user=owner_user,
                request=http_request,
                locale=locale,
            )
            db.add(new_job)
            # The new job replaces the failed one in the panel. Otherwise the old
            # entry would be back after a reload, offering another paid retry.
            if previously_dismissed_at is None:
                original_job.dismissed_at = datetime.now(timezone.utc)
            db.commit()

        def remove_job(_=None) -> None:
            db.delete(new_job)
            original_job.dismissed_at = previously_dismissed_at
            db.commit()

        await run_to_completion(store_job, undo=remove_job)

        try:
            generate_questions_task.apply_async(
                args=[
                    request_data,
                    str(owner_user.id),
                    request_data["institution_id"],
                ],
                task_id=new_task_id,
                queue="question_generation",
            )
        except Exception as broker_error:
            logger.error(
                "Celery broker unreachable during retry, task_id=%s: %s",
                new_task_id,
                broker_error,
                exc_info=True,
            )
            remove_job()
            raise api_error(503, "rag_task_queue_unavailable", locale)

        # Audit-log the retry trigger so it appears in the dashboard
        # widget and ``/aktivitaeten``. ``user_id`` stays the job owner
        # (also on superuser-bypass retries); ``retry_of_task_id`` lets
        # consumers distinguish original generations from retries.
        # AuditService.log_action swallows its own DB errors and
        # returns None — a None return means the activity feed will be
        # missing this entry, but the Celery task is already enqueued
        # so a 500 here would prompt the user to retry and double-
        # charge quota. The narrow try/except handles the unlikely
        # case where AuditService itself is unimportable.
        from services.audit_service import AuditService

        audit_log = None
        try:
            audit_log = AuditService.log_action(
                db,
                action="create_question",
                status=AuditService.STATUS_SUCCESS,
                user_id=owner_user.id,
                resource_type="question",
                resource_id=new_task_id,
                # EXAMCRAFT-407: the row is part of the owner's data export. The
                # address of a superuser is in their own superuser_bypass row.
                request=http_request if owner_user.id == current_user.id else None,
                additional_data={
                    "topic": original_job.topic,
                    "question_count": original_job.question_count,
                    "retry_of_task_id": task_id,
                },
            )
        except Exception as audit_error:
            logger.error(
                "Retry audit log raised for new_task_id=%s (job already enqueued): %s",
                new_task_id,
                audit_error,
                exc_info=True,
            )
        if audit_log is None:
            logger.error(
                "Retry audit log returned None for new_task_id=%s — "
                "activity feed will be missing this retry. Job already enqueued.",
                new_task_id,
            )

        logger.info(
            f"Retry started: new_task_id={new_task_id}, "
            f"original_task_id={task_id}, user={current_user.id}"
        )

        return GenerateExamTaskResponse(
            task_id=new_task_id,
            message=t("rag_retry_started", locale=locale),
        )

    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Retry generation failed: {e}", exc_info=True)
        raise api_error(500, "rag_generation_failed", locale)


@router.post("/retrieve-context", response_model=RAGContextResponse)
@audited_access("POST /api/v1/rag/retrieve-context")
async def retrieve_context(
    request: ContextRetrievalRequest,
    http_request: Request,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """
    Fetch relevant context from the vector database

    **Required:** Authenticated user

    - **query**: search query for context
    - **document_ids**: documents to search in (required, non-empty)
    - **max_chunks**: maximum number of chunks (1-20; ignored with question_count)
    - **min_similarity**: minimum similarity score (0.0-1.0)
    - **question_count** / **context_chunks_per_question**: optional; the
      retrieval then mirrors the generation and the response carries
      `estimated_question_count` (TF-736)
    """
    locale = get_request_locale(http_request, current_user)
    access = current_access()
    access.scope(request.document_ids)
    try:
        # Computed once per request, not once per document (TF-620 perf
        # fix) — see generate_exam_from_documents for the same pattern.
        accessible_org_unit_ids = get_accessible_org_unit_ids_for(current_user, db)
        for doc_id in request.document_ids:
            document = document_service.get_document_by_id(doc_id, db)
            # Visibility check (TF-354): 404 instead of 403 — a foreign
            # private document must not leak via the RAG path.
            if not document or not is_document_visible_for(
                current_user,
                document,
                db,
                accessible_org_unit_ids=accessible_org_unit_ids,
            ):
                raise api_error(404, "rag_document_not_found", locale)

        min_sim = request.min_similarity if request.min_similarity is not None else 0.01
        estimated_question_count: Optional[int] = None
        if request.question_count is not None:
            (
                context,
                estimated_question_count,
            ) = await rag_service_module.rag_service.estimate_question_count(
                query=request.query,
                document_ids=request.document_ids,
                question_count=request.question_count,
                chunks_per_question=request.context_chunks_per_question,
                min_similarity=min_sim,
            )
        else:
            context = await rag_service_module.rag_service.retrieve_context(
                query=request.query,
                document_ids=request.document_ids,
                max_chunks=request.max_chunks,
                min_similarity=min_sim,
            )

        access.results(
            len(context.retrieved_chunks),
            {chunk.document_id for chunk in context.retrieved_chunks},
        )
        response = RAGContextResponse(
            query=context.query,
            total_chunks=len(context.retrieved_chunks),
            total_similarity_score=context.total_similarity_score,
            source_documents=context.source_documents,
            context_length=context.context_length,
            estimated_question_count=estimated_question_count,
        )

        logger.info(
            f"Retrieved context (query_length={len(request.query)}): "
            f"{len(context.retrieved_chunks)} chunks, "
            f"question_count={request.question_count}, "
            f"chunks_per_question={request.context_chunks_per_question}, "
            f"estimated_question_count={estimated_question_count}"
        )

        return response

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Context retrieval failed: {e}", exc_info=True)
        raise api_error(500, "rag_context_retrieval_failed", locale)


@router.get("/available-documents")
async def get_available_documents(
    processed_only: bool = Query(True, description="Only processed documents"),
    request: Request = None,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """
    Fetch available documents for RAG exam creation

    **Required:** Authenticated user

    - **processed_only**: only show processed documents (recommended)
    """
    locale = get_request_locale(request, current_user)
    try:
        if not current_user.institution:
            raise api_error(403, "rag_no_institution", locale)

        # Visibility-aware (TF-354): consistent with list_documents — own
        # docs + institution-shared docs of the caller's own institution.
        query = db.query(Document)
        query = filter_documents_for_user(query, current_user, db)

        if processed_only:
            query = query.filter(Document.status == DocumentStatus.PROCESSED)

        documents = query.order_by(Document.created_at.desc()).all()

        # Convert to response format
        available_docs = []
        for doc in documents:
            doc_info = {
                "id": doc.id,
                "filename": doc.original_filename,
                # TF-605: the document picker in question generation should
                # show the name assigned in the library, not the upload
                # filename. `title` resolves the fallback chain display_name →
                # doc_metadata['title'] → original_filename (without
                # extension) and is therefore practically never empty (only
                # on a violated schema invariant — the property then warns
                # and returns ""); `display_name` remains alongside as the
                # raw override (mirrors Document.to_dict()).
                "title": doc.title,
                "display_name": doc.display_name,
                "mime_type": doc.mime_type,
                "status": doc.status.value,
                "created_at": doc.created_at.isoformat() if doc.created_at else None,
                "processed_at": doc.processed_at.isoformat()
                if doc.processed_at
                else None,
                "file_size": getattr(doc, "file_size", None),
                "has_vectors": bool(doc.vector_collection),
            }

            # Add metadata if available
            if doc.doc_metadata:
                doc_info["metadata"] = {
                    "total_chunks": doc.doc_metadata.get("total_chunks"),
                    "embedding_model": doc.doc_metadata.get("embedding_model"),
                    "processing_time": doc.doc_metadata.get("processing_time"),
                }

            available_docs.append(doc_info)

        return {
            "total_documents": len(available_docs),
            "processed_documents": len(
                [d for d in available_docs if d["status"] == "processed"]
            ),
            "documents_with_vectors": len(
                [d for d in available_docs if d["has_vectors"]]
            ),
            "documents": available_docs,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get available documents: {e}", exc_info=True)
        raise api_error(500, "rag_get_documents_failed", locale)


@router.get("/question-types")
async def get_supported_question_types():
    """
    Fetch supported question types for RAG exams
    """
    return {
        "supported_types": [
            {
                "type": "single_choice",
                "name": "Einfachauswahl",
                "description": "Frage mit 4 Antwortoptionen (A, B, C, D), genau eine richtig",
                "example": "Welche Aussage ist korrekt?",
            },
            {
                "type": "multiple_choice",
                "name": "Mehrfachauswahl",
                "description": "Frage mit 4 Antwortoptionen, davon 2 oder 3 richtig (Teilpunkte)",
                "example": "Welche der folgenden Aussagen sind korrekt?",
            },
            {
                "type": "open_ended",
                "name": "Offene Frage",
                "description": "Frage die eine ausführliche Antwort erfordert",
                "example": "Erläutern Sie die wichtigsten Konzepte...",
            },
            {
                "type": "true_false",
                "name": "Wahr/Falsch",
                "description": "Aussage die als wahr oder falsch bewertet wird",
                "example": "Die folgende Aussage ist korrekt: ...",
            },
        ],
        "difficulty_levels": [
            {
                "level": "easy",
                "name": "Einfach",
                "description": "Grundlegende Fakten und Definitionen",
            },
            {
                "level": "medium",
                "name": "Mittel",
                "description": "Anwendung und Verständnis von Konzepten",
            },
            {
                "level": "hard",
                "name": "Schwer",
                "description": "Analyse, Synthese und kritisches Denken",
            },
        ],
        "supported_languages": [
            {"code": "de", "name": "Deutsch"},
            {"code": "en", "name": "English"},
        ],
    }


@router.get("/health")
async def rag_service_health(
    request: Request,
    current_user: User = Depends(get_current_superuser),
):
    """
    Health check for the RAG service

    **Required:** SuperUser, because the response names the embedding model,
    the index size and the state of the dependencies (EXAMCRAFT-8).

    Checks:
    - RAG service status
    - Vector service availability
    - Claude API status
    """
    try:
        # Test the vector service
        from services.vector_service_factory import vector_service

        vector_stats = vector_service.get_collection_stats()

        # Templates load on first use. Only read what is cached: this endpoint
        # must not query the database or write usage logs (EXAMCRAFT-75).
        cached_templates = rag_service_module.rag_service.cached_question_templates

        # Test the Claude service (simplified)
        claude_available = True
        try:
            claude_service = rag_service_module.rag_service.claude_service
            # Simple check whether the service is initialized
            claude_available = claude_service is not None
        except Exception as e:
            logger.warning(
                f"Claude Service Health-Check fehlgeschlagen: {type(e).__name__}: {e}"
            )
            claude_available = False

        return {
            "status": "healthy",
            "service": "RAG Service",
            "components": {
                "vector_service": {
                    "status": "available",
                    "total_chunks": vector_stats.get("total_chunks", 0),
                    "embedding_model": vector_stats.get("embedding_model", "unknown"),
                },
                "claude_service": {
                    "status": "available" if claude_available else "unavailable",
                },
                "rag_templates": {
                    "status": "loaded" if cached_templates else "not_loaded",
                    "template_count": len(cached_templates),
                },
            },
            "supported_features": [
                "context_retrieval",
                "multi_type_questions",
                "source_attribution",
                "quality_metrics",
            ],
        }

    except Exception as e:
        logger.error(f"RAG service health check failed: {str(e)}", exc_info=True)
        # The dict ``detail`` this used to send violates the envelope's
        # string-``detail`` rule (ADR 0005). ``status`` and ``service`` are
        # not lost — they move to ``error_params``, which is where a monitor
        # should have been reading them anyway.
        raise api_error(
            503,
            "rag_service_unhealthy",
            get_request_locale(request, current_user),
            service="RAG Service",
            status="unhealthy",
        ) from e


# EXAMCRAFT-356: a job may wait QUEUED_STUCK_THRESHOLD before the watchdog gives it
# up, and one that starts just before that may still run: five attempts (four
# autoretries) of up to one hour each (task_time_limit).
ACTIVE_TASK_MAX_AGE = QUEUED_STUCK_THRESHOLD + timedelta(hours=5)
# TF-608: window for already-completed jobs. A task that finished during a
# page navigation/reload was reachable neither via `active-tasks` nor via
# the WebSocket (which died with the page) — its result had vanished from
# the UI. Deliberately much shorter than ACTIVE_TASK_MAX_AGE, so hour-old
# generations don't pop back up on every page load. Measured from
# ``finished_at`` (EXAMCRAFT-356): measured from the start, a job that waited
# longer than this in the queue was never listed as finished.
COMPLETED_TASK_MAX_AGE = timedelta(minutes=30)
# TF-736: window for the caller's own under-filled generations
# (context_limited). The panel is where a returning user learns why fewer
# questions arrived (the running-generations list reads the same data);
# 30 minutes missed anyone who came back after lunch or a
# meeting block. Eight hours cover a working day: a run started in the morning
# is still explained in the afternoon, yet it is gone by the next morning.
# Closing the entry is remembered on the row (dismissed_at), so the longer
# window doesn't mean a notice that keeps coming back.
CONTEXT_LIMITED_TASK_MAX_AGE = timedelta(hours=8)


@router.get("/active-tasks", response_model=ActiveTasksResponse)
async def get_active_tasks(
    http_request: Request,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """Return all recoverable generation tasks.

    That is: active (non-terminal) jobs from the last ``ACTIVE_TASK_MAX_AGE``,
    plus jobs that reached a terminal state within the last
    ``COMPLETED_TASK_MAX_AGE`` (TF-608), plus the caller's own under-filled
    SUCCESS jobs within ``CONTEXT_LIMITED_TASK_MAX_AGE`` (TF-736), both measured
    from ``finished_at`` (``created_at`` for rows without it). Terminal
    jobs closed via ``POST /tasks/{task_id}/dismiss`` are skipped. Terminal
    jobs carry no result payload — the frontend pulls it from
    ``GET /tasks/{task_id}/result``.

    Normal users see only their own jobs. Superusers see jobs of all users;
    the broadening is audit-logged via AuditService.log_superuser_bypass
    (resource_type="question_generation_job_list", action="list_all_active").

    Defense-in-depth: a job whose DB status is non-terminal but whose Celery
    state is already terminal (e.g. worker died before the status write
    committed) is treated as a phantom — excluded from the response and the
    DB row is synced idempotently via ``sync_phantom`` (single
    attempt only — the watchdog from TF-329 reconciles persistent failures, so
    the HTTP handler never blocks on a retry loop).
    The synced job reappears as a completed task on the next call.
    """
    from sqlalchemy import and_, func, or_

    # created_at is timestamptz since TF-972 — use aware cutoffs
    now = datetime.now(timezone.utc)
    cutoff = now - ACTIVE_TASK_MAX_AGE
    completed_cutoff = now - COMPLETED_TASK_MAX_AGE
    context_limited_cutoff = now - CONTEXT_LIMITED_TASK_MAX_AGE
    finished = func.coalesce(
        QuestionGenerationJob.finished_at, QuestionGenerationJob.created_at
    )
    recoverable = or_(
        and_(
            QuestionGenerationJob.status.notin_(TERMINAL_STATUSES),
            QuestionGenerationJob.created_at > cutoff,
        ),
        and_(
            QuestionGenerationJob.status.in_(TERMINAL_STATUSES),
            QuestionGenerationJob.dismissed_at.is_(None),
            or_(
                finished > completed_cutoff,
                # TF-736: own jobs only — the superuser listing below must
                # not fill up with every user's under-filled runs of the day.
                and_(
                    QuestionGenerationJob.status == "SUCCESS",
                    QuestionGenerationJob.context_limited.is_(True),
                    QuestionGenerationJob.user_id == current_user.id,
                    finished > context_limited_cutoff,
                ),
            ),
        ),
    )
    if current_user.is_superuser:
        jobs = db.query(QuestionGenerationJob).filter(recoverable).all()
        # Audit only when the bypass actually surfaced a foreign-owned job.
        # The frontend GenerationTasksContext calls this endpoint on every
        # mount and every silent token refresh; emitting an audit row per call
        # (most of which return only the superuser's own jobs) flooded the
        # DSGVO trail with low-signal entries and obscured genuine cross-owner
        # access events. Logging on first foreign-job detection per request
        # keeps the security signal sharp.
        foreign_owned = [j for j in jobs if j.user_id != current_user.id]
        if foreign_owned:
            from services.audit_service import AuditService

            AuditService.log_superuser_bypass(
                db=db,
                superuser=current_user,
                resource_type="question_generation_job_list",
                resource_id=None,
                action="list_all_active",
                owner_user_id=None,
                request=http_request,
            )
    else:
        jobs = (
            db.query(QuestionGenerationJob)
            .filter(
                QuestionGenerationJob.user_id == current_user.id,
                recoverable,
            )
            .all()
        )

    tasks = []
    for job in jobs:
        # TF-608: already-completed jobs need no Celery lookup — their
        # status lives in the DB, the frontend fetches the result separately.
        if job.status in TERMINAL_STATUSES:
            tasks.append(
                ActiveTaskInfo(
                    task_id=job.task_id,
                    status=job.status,
                    progress=100 if job.status == "SUCCESS" else 0,
                    message=None,
                    created_at=job.created_at,
                    topic=job.topic,
                    question_count=job.question_count,
                )
            )
            continue

        # Read-only list: the loaded row is reused (no extra query) and the
        # task error is not logged here; get_task_result and the WebSocket
        # report it to the user, the phantom sync below logs its own write.
        state = read_state(job.task_id, db=db, job=job, log_error=False)
        if isinstance(state.celery, CeleryUnknown):
            logger.warning(
                "Failed to fetch Celery state for task %s: %r",
                job.task_id,
                state.celery.cause,
            )
        # TF-736: progress code + params instead of a German text, same as
        # the WebSocket relays them.
        progress = state.progress.percent if state.progress else 0
        message = state.progress.message if state.progress else None
        message_code = state.progress.code if state.progress else None
        message_params = state.progress.params if state.progress else None

        if state.phantom:
            # Single attempt, no inline retry: TF-329's watchdog reconciles
            # persistent failures so the request handler never blocks. A failed
            # write is logged ERROR by record_terminal; the phantom job stays
            # excluded from the response either way. The broad guard keeps an
            # unexpected error in the sync from failing the whole read-only list.
            try:
                sync_phantom(state)
            except Exception:
                logger.error(
                    "Unexpected error syncing phantom job %s (celery_state=%s)",
                    job.task_id,
                    state.celery_status,
                    exc_info=True,
                )
            continue

        tasks.append(
            ActiveTaskInfo(
                task_id=job.task_id,
                status=job.status,
                progress=progress,
                message=message,
                message_code=message_code,
                message_params=message_params,
                created_at=job.created_at,
                topic=job.topic,
                question_count=job.question_count,
            )
        )

    return ActiveTasksResponse(tasks=tasks)


@router.post("/tasks/{task_id}/dismiss", status_code=204)
async def dismiss_task(
    task_id: str,
    http_request: Request,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """Close a finished job's entry in the generation panel (TF-736).

    Sets ``dismissed_at``, so ``/active-tasks`` stops listing the job — in
    every tab, after a new login and on other devices. Before TF-736 the
    dismissal only lived in the tab's sessionStorage, which was enough for a
    30-minute window but not for the 8 hours under-filled jobs now stay.

    Unknown task, or a foreign job for a normal user → 404 (no existence
    oracle). Otherwise only the owner's dismissal of a finished job is
    recorded; everything else answers 204 without touching the row. A superuser closing a foreign job's
    entry must not hide the notice from the user it is meant for. A job that
    is not finished (the panel also offers "close" when it lost the
    connection) is not hidden server-side: it may still be running, and
    ``/active-tasks`` must bring it back once it finishes. Idempotent.
    """
    locale = get_request_locale(http_request, current_user)
    job = (
        db.query(QuestionGenerationJob)
        .filter(QuestionGenerationJob.task_id == task_id)
        .first()
    )
    # 404 for foreign jobs of normal users too — no existence oracle.
    if job is None or (
        job.user_id != current_user.id and not current_user.is_superuser
    ):
        raise api_error(404, "rag_task_not_found", locale)
    if (
        job.user_id == current_user.id
        and job.status in TERMINAL_STATUSES
        and job.dismissed_at is None
    ):
        job.dismissed_at = datetime.now(timezone.utc)
        try:
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Dismissing task {task_id} failed: {e}", exc_info=True)
            raise api_error(500, "rag_task_dismiss_failed", locale)


@router.get("/tasks/{task_id}/result", response_model=TaskResultResponse)
async def get_task_result(
    task_id: str,
    http_request: Request,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    """Fetch the result of a completed generation task on demand (TF-608).

    The WebSocket only delivers the result to a live connection. If the
    page is navigated away from or reloaded while the task finishes, there
    is no way back to the result view without this pull path. Ownership
    check with superuser bypass + audit log, analogous to `retry-generation`.

    The status comes from Celery as long as a terminal state is stored
    there; otherwise from the DB. This prevents an expired result entry
    (``result_expires``) from reverting a finished job back to PENDING
    in the UI. The same goes for the error code of a failed job
    (EXAMCRAFT-73); it is None for rows without a stored code.

    Exception (TF-964): a job whose row says SUCCESS is finished, even if
    Celery says FAILURE/REVOKED (worker lost after the commit) or has
    forgotten the task. The result is then rebuilt from the job row and its
    linked questions, in the same shape as the Celery result.
    """
    locale = get_request_locale(http_request, current_user)
    job = (
        db.query(QuestionGenerationJob)
        .filter(QuestionGenerationJob.task_id == task_id)
        .first()
    )
    if not job:
        raise api_error(404, "rag_task_not_found", locale)

    from utils.auth_utils import enforce_resource_access

    enforce_resource_access(
        obj=job,
        user=current_user,
        action="read_result",
        db=db,
        resource_type="question_generation_job",
        request=http_request,
    )

    state = read_state(job.task_id, db=db, job=job)
    if isinstance(state.celery, CeleryUnknown):
        # Broker/result backend unreachable: the DB status remains the
        # source of truth, the result is just missing. No 5xx — the bar
        # should still be able to display the task.
        logger.warning(
            "Failed to fetch Celery result for task %s: %r",
            job.task_id,
            state.celery.cause,
        )

    status = state.status
    payload = state.result
    error = state.error.message if state.error else None
    error_code = state.error.code if state.error else None
    # TF-736: the DB row keeps the counts after the Celery result expired, so
    # an under-filled generation stays explainable after a reload. Always
    # populated for SUCCESS regardless of whether the Celery result is still
    # live, so a client reads the same three fields either way.
    is_success = status == "SUCCESS"
    return TaskResultResponse(
        task_id=job.task_id,
        status=status,
        result=payload,
        error=error,
        error_code=error_code,
        requested_question_count=job.question_count if is_success else None,
        generated_question_count=job.generated_question_count if is_success else None,
        context_limited=bool(job.context_limited) if is_success else False,
    )
