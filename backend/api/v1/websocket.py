"""
WebSocket endpoint for real-time task progress
Streams Celery task progress via WebSocket (pull-based via
services.generation_job_state.read_state)
"""

import asyncio
import logging
import os
import time
from typing import Literal

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy.orm import joinedload

from database import SessionLocal
from models.auth import User, UserStatus
from models.document import Document
from schemas.task import ProgressCode, TaskStatus, TaskStatusMessage
from services import session_service
from services.generation_job_state import (
    TERMINAL_STATUSES,
    CeleryUnknown,
    Progress,
    read_state,
)
from services.rag_errors import (
    TASK_FAILED,
    TASK_PENDING_TIMEOUT,
    TASK_STATUS_UNAVAILABLE,
    TASK_STREAM_ERROR,
)
from services.translation_service import DEFAULT_LOCALE, t

logger = logging.getLogger(__name__)

router = APIRouter(tags=["websocket"])

# Close codes of this endpoint (documented in docs/developer/websocket-close-codes.md).
# 4401 = the handshake carried no valid session (cookie missing, expired,
# revoked or user inactive). The frontend must not reconnect and checks the
# session instead (EXAMCRAFT-136). 1008 stays for policy violations of a valid
# session (foreign Origin, task of another user, unknown task).
WS_CLOSE_UNAUTHENTICATED = 4401

# 120s is a compromise threshold for both task types this endpoint
# serves:
#   - process_document: countdown=60 s (always < 120 s, retry starts
#     in time).
#   - generate_questions_task: retry_backoff=30, retry_backoff_max=300
#     with retry_jitter=True. First retry typically at ~30-60 s,
#     up to 150 s in the worst case.
# A document task is reported as timed out. A generation job may wait for hours
# behind others (EXAMCRAFT-356): it is reported as queued, and the DB is asked
# again after each further interval, until it starts or the TF-329 watchdog
# gives it up.
PENDING_TIMEOUT_SECONDS = 120
# 1s balances responsiveness against Redis load; progress updates are step-based.
POLL_INTERVAL_SECONDS = 1
# How long a socket may keep streaming progress after its session ended. The
# result itself is never sent without a fresh check (EXAMCRAFT-356).
SESSION_CHECK_INTERVAL_SECONDS = 30


def _allowed_origins() -> list[str]:
    raw = os.getenv("CORS_ORIGINS", "http://localhost:3000,http://localhost:8000")
    return [o.strip().rstrip("/") for o in raw.split(",") if o.strip()]


def _load_session_user(websocket: WebSocket) -> User | None:
    """The active user behind the handshake's cookies, None without a valid
    session. Same rules as get_current_user(). Blocking: run it in an executor."""
    db = SessionLocal()
    try:
        auth_session = session_service.resolve_effective_session(
            db,
            websocket.cookies.get(session_service.SESSION_COOKIE_NAME),
            websocket.cookies.get(session_service.IMPERSONATION_COOKIE_NAME),
        )
        if auth_session is None:
            return None

        user = (
            db.query(User)
            .options(joinedload(User.roles))
            .filter(User.id == auth_session.user_id)
            .first()
        )
        # Same rule as get_current_user: only an impersonation may act as a
        # non-active user (support use case).
        if (
            user is not None
            and auth_session.impersonator_id is None
            and user.status != UserStatus.ACTIVE.value
        ):
            return None
        return user
    finally:
        db.close()


async def _session_still_valid(websocket: WebSocket, user: User) -> bool:
    """Whether the session of the handshake still belongs to ``user``.

    A socket can stay open for hours (EXAMCRAFT-356), longer than an impersonation
    lasts; a logout or a deactivated account must end it too. Raises if the
    session cannot be looked up.
    """
    current = await asyncio.get_running_loop().run_in_executor(
        None, _load_session_user, websocket
    )
    return (
        current is not None
        and current.id == user.id
        and current.is_superuser == user.is_superuser
    )


async def _authenticate_websocket(websocket: WebSocket) -> User | None:
    """
    Authenticates a WebSocket client via the session cookie (EXAMCRAFT-125).

    The browser sends the httpOnly ``session_id`` cookie with the handshake
    (same site). Replicates the logic of get_current_user() without FastAPI
    Depends.

    Returns:
        User object on success, None on failure (WebSocket already closed)
    """
    # Cross-site WebSocket hijacking: browsers always send Origin, and a
    # SameSite=Lax cookie is no protection on every browser. Same list as CORS.
    origin = websocket.headers.get("origin")
    if origin is not None and "*" not in _allowed_origins():
        if origin.rstrip("/") not in _allowed_origins():
            logger.warning("WebSocket Auth: Origin %r nicht erlaubt", origin)
            await websocket.close(code=1008)
            return None

    if not websocket.cookies.get(session_service.SESSION_COOKIE_NAME):
        logger.warning("WebSocket Auth: kein Session-Cookie")
        await websocket.close(code=WS_CLOSE_UNAUTHENTICATED)
        return None

    try:
        loop = asyncio.get_running_loop()
        user = await loop.run_in_executor(None, _load_session_user, websocket)
        if not user:
            await websocket.close(code=WS_CLOSE_UNAUTHENTICATED)
            return None
        return user
    except Exception as e:
        logger.error(
            f"WebSocket Auth: Unerwarteter Fehler: {type(e).__name__}: {e}",
            exc_info=True,
        )
        await websocket.close(code=1011)
        return None


TaskKind = Literal["document", "generation_job"]


async def _check_task_ownership(
    websocket: WebSocket, task_id: str, user: User
) -> TaskKind | None:
    """
    Checks whether the authenticated user is the owner of the task.
    Checks Document.task_id (document tasks) and QuestionGenerationJob.task_id
    (question tasks). Unknown task_ids are rejected.

    Returns the kind of the task, or None if access was refused (WebSocket
    already closed).
    """
    from models.question_generation_job import QuestionGenerationJob

    def _db_check() -> TaskKind | None:
        """Runs in executor to avoid blocking."""
        db = SessionLocal()
        try:
            from services.audit_service import AuditService

            document = db.query(Document).filter(Document.task_id == task_id).first()
            if document:
                if document.user_id == user.id:
                    return "document"
                if user.is_superuser:
                    AuditService.log_superuser_bypass(
                        db=db,
                        superuser=user,
                        resource_type="document",
                        resource_id=document.id,
                        action="ws_subscribe",
                        owner_user_id=document.user_id,
                    )
                    return "document"
                logger.warning(
                    f"Ownership-Verletzung (Dokument): User {user.id} versucht Task "
                    f"{task_id} (Owner: {document.user_id}) zu überwachen"
                )
                return None

            job = (
                db.query(QuestionGenerationJob)
                .filter(QuestionGenerationJob.task_id == task_id)
                .first()
            )
            if job:
                if job.user_id == user.id:
                    return "generation_job"
                if user.is_superuser:
                    AuditService.log_superuser_bypass(
                        db=db,
                        superuser=user,
                        resource_type="question_generation_job",
                        resource_id=job.id,
                        action="ws_subscribe",
                        owner_user_id=job.user_id,
                    )
                    return "generation_job"
                logger.warning(
                    f"Ownership-Verletzung (Fragen): User {user.id} versucht Task "
                    f"{task_id} (Owner: {job.user_id}) zu überwachen"
                )
                return None

            # Unknown task_id — reject (not a legitimate case, since the job is created before apply_async)
            logger.warning(
                f"Unbekannte task_id {task_id!r} von User {user.id} abgelehnt"
            )
            return None
        finally:
            db.close()

    try:
        loop = asyncio.get_running_loop()
        kind = await loop.run_in_executor(None, _db_check)
        if kind is None:
            await websocket.close(code=1008)
        return kind
    except Exception as e:
        logger.error(
            f"Ownership-Check Fehler: {type(e).__name__}: {e}",
            exc_info=True,
        )
        await websocket.close(code=1011)
        return None


async def _send_success(websocket: WebSocket, task_id: str, result: object) -> None:
    """Send SUCCESS with the task's result and close the socket.

    An optional user note (e.g. "only X of Y questions created", TF-358)
    travels along in ``result.quality_metrics`` and is read from there by the
    frontend, so no separate message channel is needed.
    """
    msg = TaskStatusMessage(
        task_id=task_id,
        status=TaskStatus.SUCCESS,
        progress=100,
        result=result,
    )
    await websocket.send_json(msg.model_dump())
    await websocket.close()


@router.websocket("/ws/tasks/{task_id}")
async def task_progress_websocket(websocket: WebSocket, task_id: str) -> None:
    """
    WebSocket endpoint for real-time task progress.

    Protocol:
    1. Client connects (the httpOnly session cookie authenticates the
       handshake; the client sends no message)
    2. Server validates the session (close 4401 on failure) + ownership
       (close 1008 on failure)
    3. Server streams TaskStatusMessage JSON until the terminal state; it
       re-checks the session regularly and before the terminal message
       (close 4401 once it ended)
    4. Server closes the connection after SUCCESS/FAILURE/REVOKED
    """
    # Every connection streams on its own: a job can be open in several tabs, or
    # with its owner and a superuser at once (EXAMCRAFT-356).
    await websocket.accept()
    try:
        session_checked_at = time.monotonic()
        user = await _authenticate_websocket(websocket)
        if user is None:
            return

        task_kind = await _check_task_ownership(websocket, task_id, user)
        if task_kind is None:
            return

        pending_seconds = 0
        redis_failures = 0
        max_redis_failures = 3
        loop = asyncio.get_running_loop()
        consult_db = False
        queued_logged = False

        while True:
            state = await loop.run_in_executor(
                None, lambda: read_state(task_id, consult_db=consult_db)
            )

            if isinstance(state.celery, CeleryUnknown):
                cause = state.celery.cause
                logger.error(
                    f"Redis-Fehler beim Abrufen von Task {task_id}: "
                    f"{type(cause).__name__}: {cause!r}",
                    exc_info=cause,
                )
                redis_failures += 1
                if redis_failures >= max_redis_failures:
                    msg = TaskStatusMessage(
                        task_id=task_id,
                        status=TaskStatus.FAILURE,
                        progress=0,
                        error=t(TASK_STATUS_UNAVAILABLE, DEFAULT_LOCALE),
                        error_code=TASK_STATUS_UNAVAILABLE,
                    )
                    await websocket.send_json(msg.model_dump())
                    await websocket.close()
                    return
                await asyncio.sleep(POLL_INTERVAL_SECONDS)
                continue
            redis_failures = 0

            # Checked after reading the state, so nothing read for an ended
            # session is sent, whichever branch below handles it.
            is_final = (
                state.db_overrode_celery
                or state.celery_status in TERMINAL_STATUSES
                or state.db_status in TERMINAL_STATUSES
            )
            now = time.monotonic()
            if is_final or now - session_checked_at >= SESSION_CHECK_INTERVAL_SECONDS:
                session_checked_at = now
                try:
                    session_valid = await _session_still_valid(websocket, user)
                except Exception:
                    logger.warning(
                        "WebSocket: session re-check for task %s failed",
                        task_id,
                        exc_info=True,
                    )
                    if is_final:
                        # Never hand out a result unchecked; the client reconnects.
                        await websocket.close(code=1011)
                        return
                    # Progress only: the next interval asks again.
                    session_valid = True
                if not session_valid:
                    await websocket.close(code=WS_CLOSE_UNAUTHENTICATED)
                    return

            # TF-964: SUCCESS in the DB wins over any other Celery state (FAILURE/
            # REVOKED, or an expired entry that reads PENDING).
            if state.db_overrode_celery:
                await _send_success(websocket, task_id, state.result)
                return

            celery_status = state.celery_status

            if celery_status == TaskStatus.PROGRESS:
                progress = state.progress or Progress(0, None, None, None)
                msg = TaskStatusMessage(
                    task_id=task_id,
                    status=TaskStatus.PROGRESS,
                    progress=progress.percent,
                    message=progress.message,
                    message_code=progress.code,
                    message_params=progress.params,
                )
                await websocket.send_json(msg.model_dump())
                pending_seconds = 0
                consult_db = False

            elif celery_status == TaskStatus.SUCCESS:
                await _send_success(websocket, task_id, state.result)
                return

            elif celery_status in (TaskStatus.FAILURE, TaskStatus.REVOKED):
                # The real error was logged server-side by read_state; the
                # user only gets the safe, actionable message (TF-358).
                msg = TaskStatusMessage(
                    task_id=task_id,
                    status=TaskStatus(celery_status),
                    progress=0,
                    error=state.error.message,
                    error_code=state.error.code,
                )
                await websocket.send_json(msg.model_dump())
                await websocket.close()
                return

            elif celery_status in (TaskStatus.STARTED, TaskStatus.RETRY):
                pending_seconds = 0
                consult_db = False
                # TF-736: a code instead of a German text, like PROGRESS above.
                progress = state.progress
                msg = TaskStatusMessage(
                    task_id=task_id,
                    status=TaskStatus.PROGRESS,
                    progress=progress.percent,
                    message_code=progress.code,
                    message_params=progress.params,
                )
                await websocket.send_json(msg.model_dump())

            else:
                pending_seconds += POLL_INTERVAL_SECONDS
                if pending_seconds >= PENDING_TIMEOUT_SECONDS and not consult_db:
                    # TF-964: an expired Celery entry reads as PENDING; a
                    # job that finished in the DB is not a timeout. Ask the
                    # DB only now (not on every PENDING tick) and re-run the
                    # whole evaluation above, so a Celery state that changed
                    # meanwhile is handled like any other tick.
                    consult_db = True
                    continue
                if (
                    pending_seconds >= PENDING_TIMEOUT_SECONDS
                    and task_kind == "generation_job"
                ):
                    if state.db_status in TERMINAL_STATUSES:
                        # Failed or revoked in the DB (SUCCESS is handled above),
                        # but Celery has no entry: expired, or the watchdog could
                        # not mirror the status. The row may know the reason.
                        code = state.error.code if state.error else TASK_FAILED
                        msg = TaskStatusMessage(
                            task_id=task_id,
                            status=TaskStatus(state.db_status),
                            progress=0,
                            error=t(code, DEFAULT_LOCALE),
                            error_code=code,
                        )
                        await websocket.send_json(msg.model_dump())
                        await websocket.close()
                        return
                    # EXAMCRAFT-356: still queued. Reporting a failure would offer
                    # a retry that /retry-generation rejects. Also taken when the
                    # DB could not be read: the next interval asks again.
                    if not queued_logged:
                        logger.warning(
                            "Task %s still PENDING after %ss, reporting it as queued",
                            task_id,
                            PENDING_TIMEOUT_SECONDS,
                        )
                        queued_logged = True
                    msg = TaskStatusMessage(
                        task_id=task_id,
                        status=TaskStatus.PENDING,
                        progress=0,
                        message_code=ProgressCode.TASK_QUEUED.value,
                        message_params={},
                    )
                    await websocket.send_json(msg.model_dump())
                    pending_seconds = 0
                    consult_db = False
                elif pending_seconds >= PENDING_TIMEOUT_SECONDS:
                    # A task that never starts points at a stuck broker or
                    # worker — log it with the task id so operations see it.
                    logger.error(
                        "Task %s still PENDING after %ss, reporting timeout to client",
                        task_id,
                        PENDING_TIMEOUT_SECONDS,
                    )
                    # Keep the task id out of user-facing text: it is an
                    # internal detail the user can do nothing with.
                    timeout_params = {"seconds": PENDING_TIMEOUT_SECONDS}
                    msg = TaskStatusMessage(
                        task_id=task_id,
                        status=TaskStatus.FAILURE,
                        progress=0,
                        error=t(TASK_PENDING_TIMEOUT, DEFAULT_LOCALE, **timeout_params),
                        error_code=TASK_PENDING_TIMEOUT,
                        error_params=timeout_params,
                    )
                    await websocket.send_json(msg.model_dump())
                    await websocket.close()
                    return

            await asyncio.sleep(POLL_INTERVAL_SECONDS)

    except WebSocketDisconnect:
        logger.debug(f"Client disconnected von Task {task_id}")
    except Exception as e:
        logger.error(
            f"WebSocket Fehler für Task {task_id}: {type(e).__name__}: {e}",
            exc_info=True,
        )
        try:
            error_msg = TaskStatusMessage(
                task_id=task_id,
                status=TaskStatus.FAILURE,
                progress=0,
                error=t(TASK_STREAM_ERROR, DEFAULT_LOCALE),
                error_code=TASK_STREAM_ERROR,
            )
            await websocket.send_json(error_msg.model_dump())
            await websocket.close(code=1011)
        except Exception as cleanup_err:
            logger.warning(
                f"WebSocket Cleanup fehlgeschlagen für Task {task_id}: "
                f"{type(cleanup_err).__name__}: {cleanup_err}"
            )
