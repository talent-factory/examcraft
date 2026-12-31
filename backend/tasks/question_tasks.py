"""
Celery task for asynchronous question generation with progress tracking.
Sends per-question progress updates via ProgressTask.update_progress().
Automatically persists generated questions to question_reviews (status: pending).
"""

import contextlib
import dataclasses
import logging
from typing import TYPE_CHECKING, Any, Dict, List, NoReturn, Optional

from celery.exceptions import Ignore, Reject, Retry
from celery.signals import task_prerun
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError, ProgrammingError

from config.observability import set_span_tag

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

from celery_app import celery_app
from models.question_generation_job import QuestionGenerationJob
from schemas.task import ProgressCode
from services.claude_service import ModelUnavailableError
from services.generation_job_state import (
    CeleryBackendAdapter,
    CeleryKnown,
    CeleryReading,
    record_terminal,
    set_terminal_status,
)
from services.question_quota import count_questions
from services.question_version_service import create_question
from services.rag_errors import TASK_FAILED, user_facing_task_error
from services.structured_text import structured_to_markdown
from tasks.document_tasks import ProgressTask, run_async

logger = logging.getLogger(__name__)


# Time estimation lookup table (minutes) based on question type and difficulty
TIME_ESTIMATES = {
    ("single_choice", "easy"): 1,
    ("single_choice", "medium"): 2,
    ("single_choice", "hard"): 3,
    ("true_false", "easy"): 1,
    ("true_false", "medium"): 1,
    ("true_false", "hard"): 2,
    ("open_ended", "easy"): 3,
    ("open_ended", "medium"): 5,
    ("open_ended", "hard"): 8,
}

# Premium package is available in the worker under /app/premium.
# In local tests, RAGService is mocked via patch("tasks.question_tasks.RAGService").
try:
    from premium.services.rag_service import RAGService
except ImportError as _import_err:
    logger.warning(
        f"Premium RAGService konnte nicht importiert werden: {_import_err}. "
        "Fragengenerierung ist in diesem Worker nicht verfügbar."
    )
    RAGService = None  # type: ignore[assignment,misc]


# TF-964: the Nth counted redelivery of a job's message (N = _MAX_REDELIVERIES)
# is rejected without running. A redelivery counts if the run before it was
# lost: an OOM kill of the prefork child, a worker killed during a deploy
# (see reject_on_worker_lost on the task) or a run Celery cancelled because
# the broker connection dropped (TF-1009). Messages that were only prefetched
# don't count, see ``_previous_delivery_ran``. Guards against a loop where
# every attempt is lost the same way.
_MAX_REDELIVERIES = 3

_TASK_NAME = "tasks.question_tasks.generate_questions"


class GenerationRejected(RuntimeError):
    """Stored in Celery's result backend when a generation is given up
    without running (TF-964), see ``_reject_generation``."""


def _is_context_limited(quality_metrics: Any) -> bool:
    return (
        isinstance(quality_metrics, dict)
        and quality_metrics.get("context_limited") is True
    )


def _reject_generation(task_id: str, reason: str) -> NoReturn:
    """Drop the message without requeue and mark the Celery result FAILURE.

    Before Celery 5.7 a ``Reject`` wrote nothing to the result backend: with
    ``task_track_started`` the result stayed STARTED, and the progress
    WebSocket reported a running task forever. Celery 5.7 records FAILURE
    itself, afterwards and with the ``Reject`` as exception, so don't rely on
    finding ``GenerationRejected`` there; writing it here keeps the outcome
    independent of that. Celery never replaces a stored SUCCESS. Best-effort, like the watchdog's mirror:
    the DB row already carries the outcome.
    """
    try:
        celery_app.backend.mark_as_failure(task_id, GenerationRejected(reason))
    except Exception:
        logger.error(
            "Could not mark rejected task %s as FAILURE in Celery's backend "
            "— the progress view may keep showing it as running",
            task_id,
            exc_info=True,
        )
    raise Reject(reason, requeue=False)


@task_prerun.connect
def _remember_state_before_run(
    sender: Any = None, task_id: Optional[str] = None, task: Any = None, **_: Any
) -> None:
    """Keep what Celery knew about a redelivered generation before this run.

    ``task_prerun`` fires before Celery stores STARTED for the new run
    (celery/app/trace.py); in the task body the previous state is gone.
    """
    if getattr(sender, "name", None) != _TASK_NAME or task_id is None:
        return
    if (task.request.delivery_info or {}).get("redelivered"):
        before = CeleryBackendAdapter().read(task_id)
        task.request.state_before_run = before
        if isinstance(before, CeleryKnown):
            logger.info(
                "Task %s redelivered, Celery state before this run: %s",
                task_id,
                before.state,
            )
        else:
            logger.warning(
                "Task %s redelivered, previous Celery state unreadable (%r) — "
                "counting it as a lost run",
                task_id,
                before.cause,
            )


def _previous_delivery_ran(before: Optional[CeleryReading]) -> bool:
    """Whether the delivery before this redelivery was lost mid-run.

    RabbitMQ sets ``redelivered`` on every message that was handed to a
    worker and not acknowledged, including messages that were only
    prefetched when a deploy or broker restart hit. Those leave Celery's
    state at PENDING, or at RETRY while an autoretry waits for its countdown.
    A run that died leaves STARTED/PROGRESS behind. A run Celery cancelled
    because the broker connection was lost leaves RETRY too, but with a
    ``Retry`` as its info, where an autoretry stores the original exception;
    it counts, or a flapping broker would repeat the generation without limit.

    An unknown state counts, so the loop guard also holds without Redis.
    """
    if not isinstance(before, CeleryKnown):
        return True
    if before.state == "RETRY":
        return isinstance(before.info, Retry)
    return before.state != "PENDING"


def _check_job_at_start(
    task_id: str, redelivered: bool, previous_ran: bool = True
) -> tuple[bool, Optional[Dict[str, Any]]]:
    """Idempotency guard, run before anything is generated (TF-964).

    The task can run more than once for the same job: RabbitMQ redelivers
    the message with the same task_id when the worker is lost
    (``task_acks_late`` + ``reject_on_worker_lost``), and an autoretry
    re-runs it after an exception. If the job already committed its
    questions, running again would generate and store a second set and
    charge the quota twice.

    Returns ``(True, result)`` when the job has finished: SUCCESS or
    questions linked to it. ``result`` is rebuilt from the DB; it is None if
    no questions are linked (job finished before TF-964, without questions,
    or its questions were deleted since). Returns ``(False, None)`` when the
    task should generate.

    Rejects the message without requeue (see ``_reject_generation``) when
    the job is already FAILURE or REVOKED: nothing re-runs such a job — a
    retry creates a new job with a new task_id — so this is a stale message,
    e.g. one the watchdog gave up on while it waited in the queue. Running
    it would add a second set next to the user's retry.

    Counts a redelivery on the row if the run before it was lost
    (``previous_ran``, see ``_previous_delivery_ran``). Once ``_MAX_REDELIVERIES`` is reached without saved
    questions, the job goes to FAILURE and the message is rejected the same
    way, so it can't loop. The row is locked: two deliveries starting at the
    same time must not lose a count, nor write FAILURE over a SUCCESS that
    ``_save_generation`` is committing.
    """
    from database import SessionLocal
    from services.generation_job_result import build_job_result, linked_question_ids

    db = SessionLocal()
    try:
        job = (
            db.query(QuestionGenerationJob)
            .filter_by(task_id=task_id)
            .with_for_update()
            .first()
        )
        if job is None:
            logger.critical(
                "No QuestionGenerationJob row for task %s at start "
                "(redelivered=%s) — idempotency and redelivery limit are off "
                "for this run",
                task_id,
                redelivered,
            )
            return False, None

        if job.status == "SUCCESS" or linked_question_ids(db, job):
            if job.status != "SUCCESS":
                logger.warning(
                    "Generation job for task %s had status %s despite linked "
                    "questions — repaired to SUCCESS",
                    task_id,
                    job.status,
                )
                set_terminal_status(job, "SUCCESS")
                db.commit()
            logger.info(
                "Generation job for task %s already finished — not generating "
                "again (redelivered=%s), returning the stored result",
                task_id,
                redelivered,
            )
            return True, build_job_result(db, job)

        if job.status in ("FAILURE", "REVOKED"):
            status = job.status
            db.rollback()
            logger.warning(
                "Generation job for task %s is already %s — dropping the "
                "stale message without generating (redelivered=%s)",
                task_id,
                status,
                redelivered,
            )
            _reject_generation(
                task_id, f"Task {task_id} verworfen: Auftrag ist bereits {status}."
            )

        if redelivered and not previous_ran:
            logger.info(
                "Generation job for task %s redelivered, but the previous "
                "delivery was not lost mid-run — not counted (%d/%d)",
                task_id,
                job.redelivery_count,
                _MAX_REDELIVERIES,
            )
        elif redelivered:
            job.redelivery_count += 1
            if job.redelivery_count >= _MAX_REDELIVERIES:
                set_terminal_status(job, "FAILURE", error_code=TASK_FAILED)
                db.commit()
                logger.error(
                    "Generation job for task %s redelivered %d times without "
                    "saved questions — giving up (FAILURE, no requeue)",
                    task_id,
                    job.redelivery_count,
                )
                _reject_generation(
                    task_id,
                    f"Task {task_id} nach {job.redelivery_count} erneuten "
                    "Zustellungen verworfen.",
                )
            db.commit()
            logger.warning(
                "Generation job for task %s redelivered (%d/%d)",
                task_id,
                job.redelivery_count,
                _MAX_REDELIVERIES,
            )
        return False, None
    except Exception:
        with contextlib.suppress(Exception):
            db.rollback()
        raise
    finally:
        db.close()


def _save_generation(
    task_id: str,
    result: Any,
    rag_request: Any,
    user_id: int,
    institution_id: Optional[int],
) -> Optional[List[int]]:
    """Store the questions and finish the job in ONE commit (TF-964).

    Questions (linked via ``generation_job_id``), ``generated_question_count``,
    ``context_limited`` and ``status = "SUCCESS"`` are written together:
    either all of it is there and ``_check_job_at_start`` stops any re-run,
    or none of it and a re-run is a legitimate first attempt.

    The job row is locked for the save. If it is no longer PENDING — a
    second delivery of the same message ran in parallel and saved first, or
    the job was given up meanwhile — nothing is saved and None is returned;
    the caller asks ``_check_job_at_start`` what the job's outcome is. If
    the row is missing, the questions are committed unlinked (logged
    CRITICAL); idempotency is off for that run.

    Rolls back and re-raises on failure; the task's retry policy applies.
    """
    from database import SessionLocal
    from services.generation_job_result import linked_question_ids

    db = SessionLocal()
    try:
        job = (
            db.query(QuestionGenerationJob)
            .filter_by(task_id=task_id)
            .with_for_update()
            .first()
        )
        if job is not None and (
            job.status != "PENDING" or linked_question_ids(db, job)
        ):
            logger.error(
                "Generation job for task %s is %s at save time — another run "
                "finished or gave it up meanwhile; discarding this run's "
                "questions",
                task_id,
                job.status,
            )
            db.rollback()
            return None
        review_question_ids = _persist_questions(
            questions=result.questions,
            exam_id=result.exam_id,
            topic=rag_request.topic,
            language=rag_request.language,
            user_id=user_id,
            institution_id=institution_id,
            tag_ids=rag_request.tag_ids or [],
            framework_id=rag_request.framework_id,
            db=db,
            generation_job_id=job.id if job is not None else None,
        )
        if job is not None:
            # TF-736: the outcome survives the Celery result's expiry.
            job.generated_question_count = len(result.questions)
            job.context_limited = _is_context_limited(result.quality_metrics)
            set_terminal_status(job, "SUCCESS")
        else:
            logger.critical(
                "No QuestionGenerationJob row for task %s — questions are "
                "saved without a job link (data-integrity issue — possible "
                "row deletion or stale task_id)",
                task_id,
            )
        db.commit()
        return review_question_ids
    except Exception:
        # A broken connection can fail the rollback too; the original error
        # is the one that matters.
        with contextlib.suppress(Exception):
            db.rollback()
        raise
    finally:
        db.close()


def _coerce_ln_level(value) -> Optional[int]:
    """Defensively clamp the LN level to 1-4, else None (TF-400).

    Source is model output (Premium already clamps, but Core persistence
    can't rely on that — tier boundary). The DB CHECK on
    question_versions.ln_level is the backstop.
    """
    try:
        level = int(value)
    except (TypeError, ValueError):
        return None
    return level if 1 <= level <= 4 else None


def _is_plain_list(value: Any) -> bool:
    """A list without nested dicts/lists, stored as a "; "-joined string."""
    return isinstance(value, list) and not any(
        isinstance(item, (dict, list)) for item in value
    )


def _persist_questions(
    questions: list,
    exam_id: str,
    topic: str,
    language: str,
    user_id: int,
    institution_id: Optional[int],
    tag_ids: Optional[List[int]] = None,
    framework_id: Optional[int] = None,
    db: Optional["Session"] = None,
    generation_job_id: Optional[int] = None,
) -> List[int]:
    """
    Persists generated questions to question_reviews with status 'pending'.
    Creates ReviewHistory entries for the audit trail.

    Args:
        framework_id: Competency framework (TF-400). Its competencies are
            preloaded ONCE as a {code: id} map to resolve competency_code →
            competency_id per question (no N+1). None → no resolution.
        db: Optional injected session. If None, the function opens its own
            session via SessionLocal, commits and closes it. An injected
            session belongs to the caller: the rows are only flushed, the
            caller commits them (TF-964: generate_questions_task commits the
            questions together with the job's SUCCESS), and the session is
            neither rolled back nor closed here.
        generation_job_id: The QuestionGenerationJob that creates these
            questions (TF-964). Linking them is what lets a redelivered or
            retried task see that its job already produced its questions.

    Returns:
        List of generated QuestionReview IDs
    """
    from database import SessionLocal
    from models.competency import Competency
    from models.document import Document
    from models.question_review import (
        QuestionSourceDocument,
        ReviewHistory,
        ReviewStatus,
    )
    from utils.question_options import normalize_options

    owns_session = db is None
    if owns_session:
        db = SessionLocal()
    try:
        # Preload competency code → id ONCE (no N+1 in the question loop).
        code_to_id: Dict[str, int] = {}
        if framework_id:
            code_to_id = {
                c.code: c.id
                for c in db.query(Competency).filter(
                    Competency.framework_id == framework_id
                )
            }
        reviews = []
        # TF-605: paired alongside `reviews` so the source-document linking
        # loop below can read `question.source_document_ids` (if the caller
        # supplies it) without depending on a Premium dataclass at the Core
        # tier — duck-typed via getattr, same pattern as generation_metadata.
        question_pairs: list[tuple[Any, Any]] = []
        for question in questions:
            # explanation can be str, list, or dict — Premium RAG open_ended rubrics
            # may return a dict or a list of criterion dicts. Those are rendered as
            # Markdown so the TEXT column receives readable text (psycopg2 cannot
            # adapt a bare dict). Strings are stored as-is: JSON strings from the
            # gateway are already converted by the GeneratedQuestion validator, so
            # this branch only serves callers that bypass it.
            explanation_raw = question.explanation
            if isinstance(explanation_raw, str):
                explanation_text = explanation_raw
            elif _is_plain_list(explanation_raw):
                explanation_text = "; ".join(str(item) for item in explanation_raw)
            elif isinstance(explanation_raw, (dict, list)):
                explanation_text = structured_to_markdown(explanation_raw)
            elif explanation_raw is not None:
                # Unexpected type — fall back to str() but warn so a new
                # Premium return shape doesn't land silently as "<obj at 0x..>".
                logger.warning(
                    "question.explanation.unexpected_type type=%s",
                    type(explanation_raw).__name__,
                )
                explanation_text = str(explanation_raw)
            else:
                explanation_text = None

            # TF-330: normalize on write so new rows are canonical List[str];
            # the read-side validator exists only for legacy rows that this
            # branch will never produce again. Multiple-choice questions
            # MUST persist a usable list — fail-loud if normalization could
            # not recover one, otherwise the question lands in the review
            # queue with no answer choices and reviewers can't tell whether
            # it's corrupt or just rendered wrong.
            normalized_options = normalize_options(question.options)
            if (
                question.question_type == "single_choice"
                and question.options is not None
                and normalized_options is None
            ):
                raise ValueError(
                    f"Refusing to persist single_choice question with "
                    f"unrecoverable options shape "
                    f"(type={type(question.options).__name__}); "
                    f"see question_options.unsafe_dict_keys / "
                    f"question_options.unsupported_type log entry above."
                )
            # correct_answer can be str, dict, or list — Premium RAG open_ended
            # rubrics may return a dict or a list of dicts. Render those as Markdown,
            # as for explanation above; plain lists keep the "; " join.
            correct_answer_raw = question.correct_answer
            if _is_plain_list(correct_answer_raw):
                correct_answer_text = "; ".join(
                    str(item) for item in correct_answer_raw
                )
            elif isinstance(correct_answer_raw, (dict, list)):
                correct_answer_text = structured_to_markdown(correct_answer_raw)
            elif correct_answer_raw is not None:
                # Unexpected type — fall back to str() but warn so a new
                # Premium return shape doesn't land silently as "<obj at 0x..>".
                logger.warning(
                    "question.correct_answer.unexpected_type type=%s",
                    type(correct_answer_raw).__name__,
                )
                correct_answer_text = str(correct_answer_raw)
            else:
                correct_answer_text = None

            # TF-400: competency assignment. Resolve competency_code against
            # the preloaded framework map (getattr keeps the tier boundary to
            # the Premium data class clean). A non-empty code with no match
            # (hallucinated or a differing rendered_text heading format) is
            # logged — analogous to source_document_unmatched — so a total
            # tagging failure doesn't stay silent. ln_level clamped to 1-4.
            raw_competency_code = getattr(question, "competency_code", None)
            competency_id = (
                code_to_id.get(raw_competency_code) if raw_competency_code else None
            )
            if raw_competency_code and competency_id is None:
                logger.warning(
                    "persist_questions.competency_code_unmatched "
                    "framework_id=%s code=%r — Modell lieferte einen "
                    "competency_code ohne Treffer in der Framework-Map; "
                    "competency_id bleibt NULL (rendered_text-Heading-Format vs. "
                    "competency_parser prüfen oder halluzinierter Code)",
                    framework_id,
                    raw_competency_code,
                )
            ln_level = _coerce_ln_level(getattr(question, "ln_level", None))

            # EXAMCRAFT-217: content goes into version 1 only; the question row
            # carries ownership and workflow state.
            question_review = create_question(
                db,
                content=dict(
                    question_text=question.question_text,
                    question_type=question.question_type,
                    options=normalized_options,
                    correct_answer=correct_answer_text,
                    explanation=explanation_text,
                    difficulty=question.difficulty,
                    topic=topic,
                    language=language,
                    source_chunks=question.source_chunks,
                    source_documents=question.source_documents,
                    confidence_score=question.confidence_score,
                    exam_id=exam_id,
                    bloom_level=getattr(question, "bloom_level", None),
                    # TF-400: competency assignment. competency_code is resolved
                    # against the preloaded framework map;
                    # competency_id/ln_level resolved above (warning on code
                    # miss, ln_level clamped to 1-4).
                    competency_id=competency_id,
                    ln_level=ln_level,
                    estimated_time_minutes=TIME_ESTIMATES.get(
                        (question.question_type, question.difficulty), 3
                    ),
                    # TF-383: provenance snapshot of the template used. getattr
                    # so Core persistence doesn't depend on a Premium data class
                    # (keeps the tier boundary clean); None for question sources
                    # without provenance.
                    generation_metadata=getattr(question, "generation_metadata", None),
                ),
                review_status=ReviewStatus.PENDING.value,
                created_by=user_id,
                institution_id=institution_id,
                generation_job_id=generation_job_id,
            )
            reviews.append(question_review)
            question_pairs.append((question, question_review))

        db.flush()

        if tag_ids:
            from models.tag import QuestionTag, Tag
            from utils.resource_visibility import shared_tag_condition

            # Defense in depth: API endpoint validates tag_ids, but the task may
            # also be triggered via replayed jobs or future callers. Re-validate
            # against the persisting user's institution scope so a malformed
            # payload becomes a clean FAILURE instead of an IntegrityError that
            # the autoretry loop burns Claude credits on.
            visible = (
                db.query(Tag.id)
                .filter(
                    Tag.id.in_(tag_ids),
                    Tag.is_archived.is_(False),
                    shared_tag_condition(institution_id),
                )
                .all()
            )
            visible_ids = {row[0] for row in visible}
            invalid_ids = set(tag_ids) - visible_ids
            if invalid_ids:
                raise ValueError(
                    f"Ungültige oder unsichtbare Tag-IDs für die Generierung: {sorted(invalid_ids)}"
                )

            for review in reviews:
                for tag_id in tag_ids:
                    db.add(QuestionTag(question_id=review.id, tag_id=tag_id))

        # Build lookups for this institution's documents (best-effort).
        # TF-605: `question_review.source_documents` now carries the resolved
        # *display title* (Document.title), not the raw upload filename — a
        # deliberate change for the review UI's provenance display. That
        # means it can no longer double as a join key against
        # Document.original_filename (titles are free-text and not even
        # guaranteed unique). Linking therefore prefers `doc_ids` sourced
        # straight from `question.source_document_ids` (the primary keys
        # the RAG retrieval actually resolved) below; `filename_to_doc_id`
        # remains only as a fallback for callers that don't supply ids
        # (older replayed jobs, tests, non-Premium question sources).
        if institution_id is not None:
            all_docs = (
                db.query(Document.id, Document.original_filename)
                .filter(Document.institution_id == institution_id)
                .all()
            )
            valid_doc_ids = {d.id for d in all_docs}
            filename_to_doc_id = {d.original_filename: d.id for d in all_docs}
        else:
            # No institution_id → no QuestionSourceDocument rows can be
            # created, so the TF-321 source-document filter UI will return
            # empty pools for these questions. Surface so the gap is visible
            # in logs rather than appearing as a frontend bug.
            logger.info(
                "persist_questions.no_institution: skipping source-document "
                "linking for %d questions; TF-321 filter will not see them",
                len(reviews),
            )
            valid_doc_ids = set()
            filename_to_doc_id = {}

        review_ids = []
        unmatched_ids: set[int] = set()
        unmatched_filenames: set[str] = set()
        for question, question_review in question_pairs:
            history = ReviewHistory(
                question_id=question_review.id,
                action="created",
                new_status=ReviewStatus.PENDING.value,
                changed_by=str(user_id),
                change_reason="Auto-generated via RAG exam generation",
            )
            db.add(history)
            review_ids.append(question_review.id)

            # Link to source documents in the normalised join table.
            # `dict.fromkeys` deduplicates while preserving order (RAG
            # returns one entry per chunk, so the same document can appear
            # multiple times when it contributes several chunks).
            doc_ids = getattr(question, "source_document_ids", None) or []
            if doc_ids:
                for doc_id in dict.fromkeys(doc_ids):
                    if doc_id in valid_doc_ids:
                        db.merge(
                            QuestionSourceDocument(
                                question_id=question_review.id,
                                document_id=doc_id,
                            )
                        )
                    elif valid_doc_ids:
                        # Id present in question metadata but not in the
                        # institution's Document table — e.g. the document
                        # was deleted between retrieval and persistence.
                        unmatched_ids.add(doc_id)
            else:
                # No ids supplied — fall back to matching source_documents
                # (title or filename, depending on the caller) against
                # Document.original_filename. Kept for callers that predate
                # source_document_ids; expect most of these to miss now
                # that source_documents holds titles (see comment above).
                for name in dict.fromkeys(question.source_documents or []):
                    doc_id = filename_to_doc_id.get(name)
                    if doc_id:
                        db.merge(
                            QuestionSourceDocument(
                                question_id=question_review.id, document_id=doc_id
                            )
                        )
                    elif filename_to_doc_id:
                        unmatched_filenames.add(name)

        if unmatched_ids:
            logger.warning(
                "persist_questions.source_document_id_unmatched institution=%s "
                "count=%d sample=%s — document_id from RAG retrieval not found "
                "in this institution's Document table (deleted between "
                "retrieval and persistence?)",
                institution_id,
                len(unmatched_ids),
                sorted(unmatched_ids)[:5],
            )
        if unmatched_filenames:
            logger.warning(
                "persist_questions.source_document_unmatched institution=%s "
                "count=%d sample=%s — TF-321 source filter will miss linked "
                "questions for these names; check RAG metadata vs. "
                "Document.original_filename for normalization drift",
                institution_id,
                len(unmatched_filenames),
                sorted(unmatched_filenames)[:5],
            )

        db.flush()
        count_questions(db, institution_id, len(review_ids))
        if owns_session:
            db.commit()
        return review_ids
    except Exception:
        # Only roll back a session we opened ourselves. An injected session
        # belongs to the caller (e.g. _save_generation, which rolls back the
        # questions together with the job update).
        if owns_session:
            db.rollback()
        raise
    finally:
        # An injected session belongs to the caller — do not close it.
        if owns_session:
            db.close()


@celery_app.task(
    bind=True,
    base=ProgressTask,
    name=_TASK_NAME,
    # Celery logs the result of every task at INFO; this one holds the topic and the
    # generated questions (EXAMCRAFT-74). The stored result is unaffected.
    resultrepr_maxsize=0,
    autoretry_for=(Exception,),
    dont_autoretry_for=(
        Ignore,
        Reject,
        ValidationError,  # Invalid input data — retry won't help
        TypeError,  # Programming error — retry won't help
        ImportError,  # Deployment issue — retry won't help
        ProgrammingError,  # psycopg2 adapter/DDL error — retry won't help
        IntegrityError,  # FK violation (e.g. tag ID) — retry won't help
        ValueError,  # Domain validation (e.g. tag scope) — retry won't help
        ModelUnavailableError,  # TF-438: entire model chain 404 — permanent
    ),
    retry_kwargs={"max_retries": 4},
    retry_backoff=30,
    retry_backoff_max=300,
    retry_jitter=True,
    # TF-964: with task_acks_late=True (celery_app.py) alone, a task whose
    # worker process dies (OOM kill of the prefork child) is acknowledged
    # and marked FAILURE, and the user's retry generates a second set of
    # questions. With this flag the message is requeued instead, and
    # _check_job_at_start decides on redelivery: return the saved result,
    # generate (nothing was saved), or give up after _MAX_REDELIVERIES.
    reject_on_worker_lost=True,
)
def generate_questions_task(
    self,
    request_data: Dict[str, Any],
    user_id: str,
    institution_id: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """
    Asynchronous question generation with per-question progress updates.

    Args:
        request_data: Serialized RAGExamRequest as dict (via model_dump(mode='json'))
        user_id: ID of the user (for logging and persistence)
        institution_id: Institution ID for multi-tenancy (optional)

    Returns:
        Dict with exam_id, topic, questions, generation_time, quality_metrics, review_question_ids,
        or None if the job had already finished and no questions are linked to
        rebuild its result from (TF-964, see _check_job_at_start).
    """
    # TF-359/TF-865: tag the current OTel span so a generation failure carries
    # the task context the on-call needs to triage. Celery instrumentation
    # attaches the task id automatically, but not arbitrary task kwargs like
    # user_id/topic -- those need tagging explicitly, same reasoning as the
    # retired sentry_sdk setup (which additionally kept them off the event
    # body via send_default_pii=False; OTel span attributes have no such
    # blanket body-capture to opt out of in the first place). No-op when
    # observability is disabled. user_id is set first so even an early Reject
    # (Premium RAGService missing) or a ValidationError on request_data
    # carries it; topic follows once parsed.
    set_span_tag("user_id", str(user_id))

    if RAGService is None:
        record_terminal(self.request.id, "FAILURE", error_code=TASK_FAILED)
        _reject_generation(
            self.request.id,
            "Premium RAGService nicht verfügbar (Core-Deployment). Task wird nicht wiederholt.",
        )

    # Everything from here on runs inside the try: an error before the
    # generation (DB down in the start check, invalid request_data) must end
    # the job like any other error, not leave its row PENDING until the watchdog.
    try:
        # TF-964: a redelivery or an autoretry after the commit below must not
        # generate a second set of questions.
        redelivered = bool((self.request.delivery_info or {}).get("redelivered"))
        finished, stored_result = _check_job_at_start(
            self.request.id,
            redelivered,
            _previous_delivery_ran(getattr(self.request, "state_before_run", None)),
        )
        if finished:
            return stored_result

        from services.rag_service import RAGExamRequest

        rag_request = RAGExamRequest(**request_data)
        # TF-410: thread tenant context so institution-specific default templates win
        # over the system default (own institution → system precedence).
        if institution_id is not None:
            rag_request.institution_id = institution_id
        question_count = rag_request.question_count

        # Re-raised "No context available" ValueError from TF-358 is raised later in
        # the service call below. The topic is the search text, so only its length
        # goes on the span (EXAMCRAFT-74).
        set_span_tag("topic_length", len(rag_request.topic))
        # Progress in N+2 steps, N = the service's EFFECTIVE count:
        #   Step 0:      task start (emitted by the task)
        #   Step 1:      context loaded (emitted via callback)
        #   Steps 2..N+1: questions 1..N (emitted via callback)
        # The service may cap the question count to the available chunk material
        # (TF-358); N is only known once the context is loaded. Step 0 therefore
        # carries no count at all (0 of 1 = 0 %) instead of guessing with the
        # requested count — that guess made the bar and the "question i of N"
        # text disagree whenever capping occurred (TF-736, cause 3). From step 1
        # on, every update reports against the same N.
        # Updates carry a code plus parameters instead of a German text; the
        # frontend renders them in the user's language (TF-736).
        self.update_progress(0, 1, code=ProgressCode.GENERATION_STARTED.value)

        def progress_callback(
            current: int, total: int, code: str, params: Dict[str, Any]
        ) -> None:
            self.update_progress(current, total, code=code, params=params)

        logger.info(
            f"Starte Fragengenerierung für User {user_id}: "
            f"{question_count} Fragen, topic_length={len(rag_request.topic)}"
        )

        rag_service = RAGService()
        result = run_async(
            rag_service.generate_rag_exam(
                rag_request, progress_callback=progress_callback
            )
        )

        logger.info(
            f"Fragengenerierung abgeschlossen: {result.exam_id} "
            f"({question_count} Fragen in {result.generation_time:.1f}s)"
        )

        # Persist questions to question_reviews (status: pending) and mark
        # the job SUCCESS in one commit (TF-964, see _save_generation). If
        # that fails, we treat the task as FAILURE instead of
        # SUCCESS-with-warning: from the user's perspective, a "successful"
        # generation with no retrievable review queue is indistinguishable
        # from a pipeline failure. Re-raising lets Celery retry the task — if
        # retry budget remains — otherwise the task goes FAILURE through the
        # generic except below.
        review_question_ids = _save_generation(
            self.request.id,
            result,
            rag_request,
            user_id=int(user_id),
            institution_id=institution_id,
        )
        if review_question_ids is None:
            # TF-964: another delivery of this message saved first, or the
            # job was given up meanwhile. Report that outcome instead of
            # this run's (discarded) questions; a given-up job rejects here.
            _, stored_result = _check_job_at_start(self.request.id, False)
            return stored_result
        logger.info(
            f"Fragen persistiert: {len(review_question_ids)} Reviews für Exam {result.exam_id}"
        )

        # Premium RAGQuestion/RAGContext are @dataclass — use .model_dump() if switching to Pydantic
        return {
            "exam_id": result.exam_id,
            "topic": result.topic,
            "questions": [dataclasses.asdict(q) for q in result.questions],
            "context_summary": dataclasses.asdict(result.context_summary),
            "generation_time": result.generation_time,
            "quality_metrics": result.quality_metrics,
            "review_question_ids": review_question_ids,
        }
    except (Ignore, Reject):
        # Reject only comes from _check_job_at_start, which has already
        # settled the row; writing FAILURE here would replace a REVOKED.
        raise
    except (
        ValidationError,
        TypeError,
        ImportError,
        ProgrammingError,
        IntegrityError,
        ValueError,
        ModelUnavailableError,  # TF-438: fail fast, no endless retry like TF-437
    ) as permanent_err:
        record_terminal(
            self.request.id,
            "FAILURE",
            error_code=user_facing_task_error(permanent_err).code,
        )
        raise
    except Exception as generation_err:
        max_retries = self.retry_kwargs.get("max_retries", 0)
        logger.error(
            "Fragengenerierung fehlgeschlagen für User %s (Task %s, Retry %d/%d): %s",
            user_id,
            self.request.id,
            self.request.retries,
            max_retries,
            generation_err,
            exc_info=True,
        )
        # Only mark as FAILURE on final retry attempt — autoretry_for may still retry
        if self.request.retries >= max_retries:
            record_terminal(
                self.request.id,
                "FAILURE",
                error_code=user_facing_task_error(generation_err).code,
            )
        raise
