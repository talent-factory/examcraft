"""
Celery Tasks for Asynchronous Document Processing
Handles document extraction, RAG embedding, and metadata extraction
"""

import asyncio
import logging
from typing import Any, Dict, Optional

from celery import Task
from celery.exceptions import Ignore, Reject
from sqlalchemy.exc import IntegrityError, ProgrammingError

from celery_app import celery_app
from database import SessionLocal
from models.document import Document, DocumentStatus
from services.document_errors import public_error_text
from services.document_service import document_service
from services.document_processors.processor_factory import (
    create_ocr_processor,
    is_ocr_available,
)
from services.gdpr_deletion_service import mark_vectors_of_vanished_document
from services.quality_assessor import EscalationState
from services.vector_service_factory import get_vector_service
from sqlalchemy.orm.attributes import flag_modified

logger = logging.getLogger(__name__)


class ProgressTask(Task):
    """Base task with progress tracking via Celery update_state"""

    abstract = True

    def update_progress(
        self,
        current: int,
        total: int,
        message: str = "",
        code: Optional[str] = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        Sends a progress update to the Redis result backend.

        Args:
            current: Current step (0-based)
            total: Total number of steps (must be > 0)
            message: Progress message (German). Document tasks still send
                text: no UI opens `/ws/tasks/{id}` for them, only generation
                tasks do (GenerationTasksContext).
            code: Progress code the frontend translates (TF-736). Set instead
                of `message` wherever the text reaches the UI.
            params: Interpolation values for `code`.
        """
        if total <= 0:
            logger.error(
                f"update_progress aufgerufen mit total={total} (muss > 0 sein)"
            )
            total = 1
        current = max(0, min(current, total))
        meta: Dict[str, Any] = {
            "current": current,
            "total": total,
            "progress": int((current / total) * 100),
            "message": message,
        }
        if code is not None:
            meta["code"] = code
            meta["params"] = params or {}
        self.update_state(state="PROGRESS", meta=meta)


class DocumentTask(ProgressTask):
    """Task on one document, whose ID is the first argument."""

    abstract = True

    def retry(self, *args, **kwargs):
        """While a retry is pending, the document shows no error. If Celery
        cannot queue it (RabbitMQ down), no attempt follows, so show the error
        now (EXAMCRAFT-460)."""
        try:
            return super().retry(*args, **kwargs)
        except Reject as reject:
            _record_unqueued_retry(
                self.request.args[0], kwargs.get("exc") or reject.reason
            )
            raise


# The status endpoint returns error_message, and a connection error can name
# internal hosts: the cause goes to the log only.
NOT_QUEUED_MESSAGE = "The processing could not be queued."


def record_queue_failure(db, document, error: Exception) -> None:
    """For callers that could not queue the processing of a new document:
    without an error it would wait forever."""
    logger.error(
        f"Verarbeitung von Dokument {document.id} konnte nicht eingereiht werden: "
        f"{error}"
    )
    document.status = DocumentStatus.ERROR
    document.error_message = NOT_QUEUED_MESSAGE
    db.commit()


def _is_usable(document) -> bool:
    """Processed and searchable, possibly by another run: the upload page also
    starts the processing in the API. A failed attempt must not hide that."""
    return document.status == DocumentStatus.PROCESSED and bool(document.has_vectors)


def _record_unqueued_retry(document_id: str, error: Any) -> None:
    logger.error(
        f"Wiederholung für Dokument {document_id} konnte nicht eingereiht werden; "
        f"Fehler des letzten Versuchs: {error}"
    )
    db = SessionLocal()
    try:
        document = db.query(Document).filter(Document.id == int(document_id)).first()
        if document is None:
            # Deleted meanwhile, as at the start of an attempt.
            mark_vectors_of_vanished_document(db, int(document_id))
            return
        info = dict(document.processing_info or {})
        ocr_pending = info.get("escalation") == "queued"
        if ocr_pending or not _is_usable(document):
            if ocr_pending:
                info["escalation"] = "failed"
                document.processing_info = info
            document.status = DocumentStatus.ERROR
            document.error_message = NOT_QUEUED_MESSAGE
            db.commit()
    except Exception as db_err:
        logger.error(
            f"Fehler-Status für {document_id} konnte nicht gespeichert werden: {db_err}"
        )
        db.rollback()
    finally:
        db.close()


def _queue_ocr(db, document, document_id: str, user_id: str) -> None:
    """Queue the OCR run. Never raises: a retry of process_document would
    overwrite the OCR result, and the document is usable without it."""
    try:
        reprocess_document_ocr.apply_async(args=[document_id, user_id])
        logger.info(f"OCR-Eskalation eingereiht für {document_id}")
        return
    except Exception as e:
        logger.error(
            f"OCR-Eskalation für {document_id} konnte nicht eingereiht werden: {e}",
            exc_info=True,
        )
    try:
        document.processing_info = {
            **(document.processing_info or {}),
            "escalation": "failed",
        }
        db.commit()
    except Exception as db_err:
        logger.error(
            f"Eskalations-Status für {document_id} konnte nicht gespeichert "
            f"werden: {db_err}"
        )
        db.rollback()


def run_async(coro):
    """Runs an async coroutine inside the synchronous Celery worker.

    Creates a fresh event loop for every call and closes it in the
    finally block. Celery prefork workers are long-lived processes in
    which a reused loop can be left in a half-closed state after a
    raised coroutine and silently hang follow-up tasks (TF-351 symptom).
    Fresh loops eliminate this shared state between tasks and retries.
    """
    loop = asyncio.new_event_loop()
    try:
        asyncio.set_event_loop(loop)
        return loop.run_until_complete(coro)
    finally:
        loop.close()
        asyncio.set_event_loop(None)


def _detect_vector_failure(document, document_id, result):
    """Detects a failed vectorization in the result envelope.

    ``process_document_with_vectors`` marks the document as ERROR on
    vector failures and returns a dict (not None) with
    ``vector_embeddings.error`` — the tasks' ``result is None`` guard
    then does NOT catch it. Without this shared check, the code would
    fall through the quality/escalation branch and report
    ``success=True`` despite ``status="error"`` (TF-364). Kept as a
    helper so ``process_document`` and ``reprocess_document_ocr`` use
    the same detection and don't drift apart.

    Returns:
        ``(error_code, error_message)`` on vector failure, else ``None``.
    """
    vector_error = (
        result.get("vector_embeddings", {}).get("error")
        if isinstance(result, dict)
        else None
    )
    if document.status != DocumentStatus.ERROR and not vector_error:
        return None

    metadata = document.doc_metadata or {}
    error_code = metadata.get("error_code")
    if error_code is None:
        # process_document_with_vectors otherwise always persists a
        # classified code; if it's missing, the ERROR marking came from
        # a different source -> surface that instead of silently
        # defaulting to vectorization_failed.
        error_code = "vectorization_failed"
        logger.warning(
            f"Kein error_code in doc_metadata für {document_id}; "
            f"Default '{error_code}'."
        )
    # Error message as specific as possible: vector error from the
    # result, else error_message, else the cause persisted in
    # doc_metadata — never an empty (None) error envelope.
    error_message = (
        vector_error
        or document.error_message
        or metadata.get("vector_embedding_error")
        or metadata.get("error")
    )
    return error_code, error_message


# Exceptions process_document does NOT auto-retry. Shared by the decorator and
# the except block, which shows an error only when no retry follows.
_PROCESS_NON_RETRYABLE = (
    Ignore,
    Reject,
    ValueError,  # e.g. "Document X not found" — a retry won't find it either
    TypeError,  # programming error
    ImportError,  # deployment problem
    ProgrammingError,  # psycopg2 adapter/DDL error
    IntegrityError,  # FK violation
)
PROCESS_MAX_RETRIES = 3


@celery_app.task(
    bind=True,
    base=DocumentTask,
    name="tasks.document_tasks.process_document",
    priority=5,
    autoretry_for=(Exception,),
    dont_autoretry_for=_PROCESS_NON_RETRYABLE,
    # No retry_backoff: it would replace the countdown with waits of 0-4 s, too
    # short to outlast a restart of a service (EXAMCRAFT-457).
    retry_kwargs={"max_retries": PROCESS_MAX_RETRIES, "countdown": 60},
    # Celery writes STARTED to Redis outside the autoretry wrapper: during an
    # outage the task body, and with it the error status, would never run.
    track_started=False,
)
def process_document(self, document_id: str, user_id: str) -> Dict[str, Any]:
    """
    Asynchronous document processing with Docling and vector embedding.
    Sends granular progress updates (0-100%) to Redis.

    Args:
        document_id: ID of the document
        user_id: ID of the user

    Returns:
        Dict with processing status and metadata
    """
    db = SessionLocal()
    document = None

    try:
        self.update_progress(0, 10, "Starte Verarbeitung...")

        # 1. Load document from DB
        self.update_progress(1, 10, "Dokument wird geladen...")
        document = db.query(Document).filter(Document.id == int(document_id)).first()
        if not document:
            # Deleted meanwhile: an earlier attempt that crashed may have
            # written vectors after the cleanup (EXAMCRAFT-436).
            mark_vectors_of_vanished_document(db, int(document_id))
            raise ValueError(f"Dokument {document_id} nicht gefunden")

        logger.info(
            f"Starte Dokumentverarbeitung für {document.original_filename} "
            f"(file_path: {document.file_path}, S3: {document_service.use_s3})"
        )

        self.update_progress(2, 10, "Text wird extrahiert...")
        self.update_progress(3, 10, "Docling-Verarbeitung läuft...")

        # 2. Process document (Docling + vectors)
        self.update_progress(4, 10, "Vektoren werden erstellt...")
        result = run_async(
            document_service.process_document_with_vectors(
                int(document_id),
                db,
                # On the last attempt the service records the error itself,
                # with the code the UI translates.
                raise_transient=self.request.retries < PROCESS_MAX_RETRIES,
            )
        )

        if result is None:
            raise ValueError(f"Dokumentverarbeitung fehlgeschlagen für {document_id}")

        self.update_progress(8, 10, "Vektoren werden erstellt...")

        # 3. Reload document from DB
        db.refresh(document)

        # TF-364: vectorization failed -> process_document_with_vectors
        # marked the document as ERROR and returned a dict (not None)
        # with vector_embeddings.error. The None guard above therefore
        # didn't catch it. Return a consistent error envelope instead of
        # falling through the escalation branch (otherwise
        # success=True despite status="error").
        vector_failure = _detect_vector_failure(document, document_id, result)
        if vector_failure is not None:
            error_code, error_message = vector_failure
            logger.error(
                f"Vektorisierung fehlgeschlagen für {document_id} "
                f"(error_code={error_code}); melde success=False."
            )
            return {
                "success": False,
                "document_id": document_id,
                "title": document.original_filename,
                "status": document.status.value,
                "error_code": error_code,
                "error": error_message,
                "extraction": result.get("extraction", {}),
                "vector_embeddings": result.get("vector_embeddings", {}),
            }

        # Quality escalation (TF-360): on a negative verdict, possibly
        # enqueue a separate OCR reprocess job. reprocess_document_ocr
        # itself never escalates further -> structural loop protection.
        queue_ocr = False
        info = dict(document.processing_info or {})
        has_verdict = isinstance(result, dict) and "quality" in result
        quality = result.get("quality", {}) if isinstance(result, dict) else {}
        if not has_verdict:
            # No quality verdict (e.g. vectorization failed) -> no
            # escalation, clear marking instead of silently defaulting
            # to 'not_needed'.
            info["escalation"] = "no_verdict"
            logger.warning(
                f"Kein Qualitäts-Verdict für {document_id}; Eskalation übersprungen."
            )
        elif not quality.get("ok", True):
            if is_ocr_available() and not info.get("ocr_attempted"):
                queue_ocr = True
                info["escalation"] = "queued"
                logger.info(
                    f"OCR-Eskalation nötig für {document_id} "
                    f"(reason={quality.get('reason')})"
                )
            elif not is_ocr_available():
                info["escalation"] = "unavailable"
                logger.info(
                    f"OCR-Eskalation nötig, aber OCR nicht verfügbar für {document_id}"
                )
            else:
                # OCR already attempted, quality still insufficient — no
                # further escalation (loop protection). Preserve the
                # existing state (e.g. 'exhausted'/'failed').
                info.setdefault("escalation", "exhausted")
                logger.warning(
                    f"Qualität weiterhin ungenügend nach OCR für {document_id} "
                    f"(reason={quality.get('reason')}); keine weitere Eskalation."
                )
        else:
            info["escalation"] = "not_needed"
        document.processing_info = info
        flag_modified(document, "processing_info")

        document.error_message = None  # of an attempt that was delivered again

        # 4. Persist to database
        self.update_progress(9, 10, "In Datenbank speichern...")
        outcome = {
            "success": True,
            "document_id": document_id,
            "title": document.original_filename,
            "status": document.status.value,
            "has_vectors": document.has_vectors,
            "extraction": result.get("extraction", {}),
            "vector_embeddings": result.get("vector_embeddings", {}),
        }
        self.update_progress(10, 10, "Abgeschlossen!")
        db.commit()
        logger.info(f"Dokumentverarbeitung erfolgreich: {document_id}")

        # Last step: an error after this would start a retry, which would
        # overwrite the OCR result.
        if queue_ocr:
            _queue_ocr(db, document, document_id, user_id)

        return outcome

    except Exception as e:
        logger.error(
            f"Fehler bei Dokumentverarbeitung {document_id}: {str(e)}", exc_info=True
        )

        # As in reprocess_document_ocr: show the error only when no retry
        # follows, otherwise the document reads as failed while it waits.
        terminal = isinstance(e, _PROCESS_NON_RETRYABLE) or (
            self.request.retries >= PROCESS_MAX_RETRIES
        )
        if terminal:
            try:
                db.rollback()  # the failure may have broken the transaction
                # Not loaded yet if the first progress update failed (Redis).
                document = document or (
                    db.query(Document).filter(Document.id == int(document_id)).first()
                )
                if document and not _is_usable(document):
                    document.status = DocumentStatus.ERROR
                    document.error_message = public_error_text(e)
                    db.commit()
            except Exception as db_err:
                logger.error(
                    f"DB-Commit beim Fehler-Status fehlgeschlagen für {document_id}: {db_err}"
                )
                try:
                    db.rollback()
                except Exception as rb_err:
                    logger.error(
                        f"DB-Rollback fehlgeschlagen für {document_id}: {rb_err}"
                    )
        else:
            logger.info(
                f"Dokumentverarbeitung für {document_id} fehlgeschlagen "
                f"(Versuch {self.request.retries + 1}/{PROCESS_MAX_RETRIES + 1}); "
                f"Retry folgt, Status bleibt unverändert."
            )

        raise  # autoretry_for=(Exception,) on the decorator handles the retry logic

    finally:
        db.close()


# Exceptions the OCR reprocess does NOT auto-retry (terminal on first
# occurrence). Kept as a constant because the except block needs the
# same set to decide whether an error is final and may be persisted as
# escalation='failed'/ERROR — otherwise the decorator and handler would
# drift apart.
_REPROCESS_NON_RETRYABLE = (
    Ignore,
    Reject,
    ValueError,
    TypeError,
    ImportError,
    NotImplementedError,  # core-tier placeholder vector service
    ProgrammingError,
    IntegrityError,
)
REPROCESS_MAX_RETRIES = 2


@celery_app.task(
    bind=True,
    base=DocumentTask,
    name="tasks.document_tasks.reprocess_document_ocr",
    priority=4,
    autoretry_for=(Exception,),
    dont_autoretry_for=_REPROCESS_NON_RETRYABLE,
    # No retry_backoff: it would replace the countdown with waits of 0-2 s, too
    # short to outlast a restart of the vector database (EXAMCRAFT-451).
    retry_kwargs={"max_retries": REPROCESS_MAX_RETRIES, "countdown": 120},
    track_started=False,  # see process_document
)
def reprocess_document_ocr(self, document_id: str, user_id: str) -> Dict[str, Any]:
    """Reprocessing with PyMuPDF + Tesseract OCR after a negative quality verdict.

    Enqueued by ``process_document`` when the initial extraction was
    insufficient and OCR is available. Reprocesses with OCR, replaces the old
    vectors, and sets loop-protection flags. Does NOT
    escalate any further itself (exactly one attempt).
    """
    db = SessionLocal()
    document = None
    ocr_started = False

    try:
        self.update_progress(0, 10, "Starte OCR-Neuverarbeitung...")
        document = db.query(Document).filter(Document.id == int(document_id)).first()
        if not document:
            # Deleted meanwhile: an earlier attempt that crashed may have
            # written vectors after the cleanup (EXAMCRAFT-436).
            mark_vectors_of_vanished_document(db, int(document_id))
            raise ValueError(f"Dokument {document_id} nicht gefunden")

        # 1. Is the vector database there? OCR can take many minutes, and its
        #    result is lost without one. No document has the ID 0.
        self.update_progress(2, 10, "Vektordatenbank wird geprüft...")
        try:
            run_async(
                get_vector_service().delete_document_chunks(0, raise_on_error=True)
            )
        except Exception as check_err:
            # Distinct context so that it doesn't look like an OCR error.
            logger.error(
                f"Vektordatenbank nicht erreichbar für {document_id}: {check_err}. "
                f"OCR-Neuverarbeitung wird abgebrochen.",
                exc_info=True,
            )
            raise

        # 2. Reprocess with OCR. The old vectors are deleted once the text is
        #    there (EXAMCRAFT-468).
        self.update_progress(3, 10, "OCR-Verarbeitung läuft...")
        ocr_started = True
        first_metadata = document.doc_metadata
        ocr_processor = create_ocr_processor()
        result = run_async(
            document_service.process_document_with_vectors(
                int(document_id),
                db,
                processor=ocr_processor,
                raise_transient=self.request.retries < REPROCESS_MAX_RETRIES,
                replace_vectors=True,
            )
        )
        if result is None:
            # None as well if it was deleted meanwhile.
            document = (
                db.query(Document).filter(Document.id == int(document_id)).first()
            )
            if document is None or not document.has_vectors:
                raise ValueError(
                    f"OCR-Neuverarbeitung fehlgeschlagen für {document_id}"
                )
            # The text and vectors of the first run are still there and usable.
            error_code = (document.doc_metadata or {}).get("error_code")
            logger.error(
                f"OCR-Neuverarbeitung für {document_id} fehlgeschlagen "
                f"(error_code={error_code}); das Ergebnis ohne OCR bleibt."
            )
            document.status = DocumentStatus.PROCESSED
            # The reason, for the hint on the document.
            document.doc_metadata = {
                **(first_metadata or {}),
                "ocr_error_code": error_code,
            }
            document.processing_info = {
                **(document.processing_info or {}),
                "ocr_attempted": True,
                "escalation": "failed",
            }
            db.commit()
            return {
                "success": False,
                "document_id": document_id,
                "status": document.status.value,
                "error_code": error_code,
                "escalation": "failed",
            }

        # 3. Set loop-protection and status flags
        db.refresh(document)

        # TF-364 (review): identical vector-error check as in
        # process_document. process_document_with_vectors returns a dict
        # (not None) with vector_embeddings.error on vectorization
        # failures and marks the document as ERROR — the None guard
        # above then doesn't catch it. Without this check, the OCR
        # reprocess would fall into the 'exhausted' quality branch and
        # report success=True despite status="error" (the same bug
        # TF-364 fixed in process_document). Terminal error: no further
        # reprocess (ocr_attempted) and visible in the UI as 'failed'.
        # As in process_document, only errors without a further attempt
        # arrive here; an unreachable service is raised and retried.
        vector_failure = _detect_vector_failure(document, document_id, result)
        if vector_failure is not None:
            error_code, error_message = vector_failure
            info = dict(document.processing_info or {})
            info["ocr_attempted"] = True
            info["processed_with_ocr"] = True
            info["escalation"] = "failed"
            document.processing_info = info
            flag_modified(document, "processing_info")
            db.commit()
            logger.error(
                f"Vektorisierung bei OCR-Neuverarbeitung fehlgeschlagen für "
                f"{document_id} (error_code={error_code}); melde success=False."
            )
            return {
                "success": False,
                "document_id": document_id,
                "status": document.status.value,
                "error_code": error_code,
                "error": error_message,
                "escalation": "failed",
                "quality": result.get("quality", {}),
            }

        quality = result.get("quality", {})
        info = dict(document.processing_info or {})
        info["ocr_attempted"] = True
        info["processed_with_ocr"] = True
        escalation: EscalationState = "completed" if quality.get("ok") else "exhausted"
        info["escalation"] = escalation
        document.error_message = None  # of an attempt that was delivered again
        document.processing_info = info
        flag_modified(document, "processing_info")

        self.update_progress(9, 10, "In Datenbank speichern...")
        db.commit()
        self.update_progress(10, 10, "Abgeschlossen!")
        logger.info(f"OCR-Neuverarbeitung erfolgreich: {document_id}")

        return {
            "success": True,
            "document_id": document_id,
            "escalation": info["escalation"],
            "quality": quality,
        }

    except Exception as e:
        logger.error(
            f"Fehler bei OCR-Neuverarbeitung {document_id}: {str(e)}", exc_info=True
        )
        # TF-365 (review): only persist as escalation='failed'/ERROR on a
        # terminal error (no further retry follows). Otherwise the user
        # would see the red 'failed' chip during the retry window
        # (~120s) even though the retry could still succeed. Terminal =
        # not auto-retried OR retries exhausted. On a transient error,
        # the queued/PROCESSING state remains and the reprocessing
        # indicator stays visible.
        terminal = isinstance(e, _REPROCESS_NON_RETRYABLE) or (
            self.request.retries >= REPROCESS_MAX_RETRIES
        )
        if terminal:
            try:
                # Both as in process_document.
                db.rollback()
                document = document or (
                    db.query(Document).filter(Document.id == int(document_id)).first()
                )
                if document:
                    info = dict(document.processing_info or {})
                    # Not without the vector database: the OCR never ran, and
                    # the flag would block it for good (EXAMCRAFT-451).
                    if ocr_started:
                        info["ocr_attempted"] = True
                    info["escalation"] = "failed"
                    document.processing_info = info
                    flag_modified(document, "processing_info")
                    document.status = DocumentStatus.ERROR
                    document.error_message = public_error_text(e)
                    db.commit()
            except Exception as db_err:
                logger.error(
                    f"DB-Commit beim Fehler-Status fehlgeschlagen für {document_id}: {db_err}"
                )
                try:
                    db.rollback()
                except Exception as rb_err:
                    logger.error(
                        f"DB-Rollback fehlgeschlagen für {document_id}: {rb_err}"
                    )
        else:
            logger.info(
                f"OCR-Neuverarbeitung für {document_id} fehlgeschlagen "
                f"(Versuch {self.request.retries + 1}/{REPROCESS_MAX_RETRIES + 1}); "
                f"Retry folgt, Status/Eskalation bleiben unverändert."
            )
        raise

    finally:
        db.close()
