"""Periodic maintenance tasks (TF-329 Watchdog).

`reconcile_stuck_jobs` runs every 5 minutes via Celery Beat and
reconciles QuestionGenerationJob rows against the real Celery state from
the result backend. Addresses the phantom-PENDING symptom from the demo
incident on 2026-04-28 as a third line of defense after TF-325
(retry loop) and TF-326 (API endpoint reconcile).
"""

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import ColumnElement, and_, func, or_

from celery_app import celery_app
from config.observability import WORKER_HEARTBEAT_SIGNAL
from database import SessionLocal
from enums import ImportJobStatus, MoodleFeedbackPushStatus, RegradeJobStatus
from models.auth import AuditLog, ImpersonationSession
from models.question_generation_job import QuestionGenerationJob
from models.git_import_job import GitImportJob
from models.submission import ImportJob, MoodleFeedbackPushJob, RegradeJob
from services.access_audit import ACCESS_LOG_RETENTION
from services.audit_service import AuditService
from services.auth_service import AuthService, IMPERSONATION_TOKEN_EXPIRE_MINUTES
from services.generation_job_state import (
    QUEUED_STUCK_THRESHOLD,
    Reconciliation,
    reconcile_stuck,
)

logger = logging.getLogger(__name__)


# A job still PENDING in the DB after this time is compared with Celery's
# state: a terminal Celery state is mirrored into the row, a running or
# retrying task is left alone, and one no worker has started yet only counts
# as lost after QUEUED_STUCK_THRESHOLD.
_STUCK_THRESHOLD = timedelta(minutes=25)

# TF-412: ImportJob rows are pre-created in ``queued`` and flipped to
# ``running`` by the Celery worker. If the message is lost (broker blip,
# misrouted queue, worker OOM before any DB write) the row never reaches a
# terminal status and the polling client hangs until its own 5-min timeout.
# Unlike question jobs there is no Celery result_backend lookup here — an
# ImportJob carries no ``task_id`` — so this reaper is purely age-based.
# EXAMCRAFT-410: an ended job neither runs again nor blocks the erasure of a
# student, so only a job that really is dead may be ended. A running one counts
# from ``started_at``, which lies after the start of the task: its hard limit of
# 30 min has passed by then. A queued one may wait behind other tasks and gets
# QUEUED_STUCK_THRESHOLD since the last write (creation, or a pending retry).
_IMPORT_STUCK_THRESHOLD = timedelta(minutes=30)

# TF-435: same age-fail watchdog for the outbound feedback-push jobs. A push
# job is pre-created ``queued`` and flipped ``processing`` by the worker; a
# lost message / OOM before the terminal write would leave it non-terminal
# forever, and the frontend poll (~2 min cap) would then silently show nothing.
# Based on created_at (``queued`` rows have started_at = NULL).
_MOODLE_PUSH_STUCK_THRESHOLD = timedelta(minutes=30)

# EXAMCRAFT-275: Git import jobs; above the task's 30-minute hard time limit.
_GIT_IMPORT_STUCK_THRESHOLD = timedelta(minutes=45)
# A queued job may legitimately wait behind other document tasks on a busy
# worker; only a really long wait means the message was lost.
_GIT_IMPORT_QUEUED_THRESHOLD = timedelta(hours=3)

# EXAMCRAFT-291: retention of finished Git import jobs (DPO decision 2026-12-09).
# Measured from ``finished_at``; queued/running jobs are never touched.
GIT_IMPORT_JOB_RETENTION = timedelta(days=90)
_GIT_IMPORT_PURGE_BATCH = 500

# EXAMCRAFT-369: retention of finished result import jobs (decision 2026-12-27).
# Must stay above 31 days: the ``exams_per_month`` quota counts the jobs created
# in the current calendar month (services/auswertung_quotas.py).
IMPORT_JOB_RETENTION = timedelta(days=90)
_IMPORT_JOB_PURGE_BATCH = 500

_ACCESS_LOG_PURGE_BATCH = 500

# Same status values for ImportJob and GitImportJob.
_IMPORT_TERMINAL_STATUSES = (
    ImportJobStatus.SUCCEEDED.value,
    ImportJobStatus.PARTIAL.value,
    ImportJobStatus.FAILED.value,
)

# EXAMCRAFT-214: same age-fail watchdog for the re-grade after a re-pin. Based
# on ``updated_at``, which every task attempt refreshes: one attempt has a
# 30 min hard limit, so 45 min without a write only ever hits lost messages or
# a killed worker, never a run that is still retrying (retries add up to more
# than 45 min in total, which is why ``created_at`` would be wrong here).
_REGRADE_STUCK_THRESHOLD = timedelta(minutes=45)
_REGRADE_NON_TERMINAL_STATUSES = (
    RegradeJobStatus.QUEUED.value,
    RegradeJobStatus.RUNNING.value,
)
_MOODLE_PUSH_NON_TERMINAL_STATUSES = (
    MoodleFeedbackPushStatus.QUEUED.value,
    MoodleFeedbackPushStatus.PROCESSING.value,
)

# How each per-job outcome of reconcile_stuck is counted. LOST also counts as
# reconciled (see the counter semantics in reconcile_stuck_jobs).
_COUNTER_FOR = {
    Reconciliation.RECONCILED: "reconciled",
    Reconciliation.LOST: "lost",
    Reconciliation.QUEUED: "skipped_queued",
    Reconciliation.IN_PROGRESS: "skipped_in_progress",
    Reconciliation.KEPT_SUCCESS: "skipped_succeeded",
    Reconciliation.UNEXPECTED: "skipped_unexpected",
    Reconciliation.READ_ERROR: "errors",
    Reconciliation.WRITE_FAILED: "errors",
}


@celery_app.task(name="tasks.maintenance_tasks.reconcile_stuck_jobs")
def reconcile_stuck_jobs() -> dict:
    """Reconcile the DB status of stuck PENDING jobs against Celery's result backend.

    Returns:
        dict with counters:
        ``{reconciled, lost, skipped_queued, skipped_in_progress,
        skipped_succeeded, skipped_unexpected, errors}``.
        Counter semantics:
          - ``reconciled``: actual DB status updates that were persisted.
          - ``lost``: subset of ``reconciled`` for broker-lost jobs.
          - ``skipped_queued``: not started yet and younger than
            ``QUEUED_STUCK_THRESHOLD``; may still wait in the queue.
          - ``skipped_in_progress``: still running, nothing to do.
          - ``skipped_succeeded``: the task committed SUCCESS after the row
            was loaded as PENDING; the row is kept (TF-964).
          - ``skipped_unexpected``: Celery state outside the known
            vocabulary (a typo in a custom state, a compatibility break
            on upgrade, …) — not reconciled, but visible in the counter
            so operators see the symptom in the Beat health metric.
          - ``errors``: Celery result backend unreadable (READ_ERROR) OR DB
            write failed (WRITE_FAILED).
        Good for Sentry metrics and Beat health checks — gives an
        operationally honest signal during DB outages, instead of
        staying green.
    """
    now = datetime.now(timezone.utc)
    cutoff = now - _STUCK_THRESHOLD
    queued_cutoff = now - QUEUED_STUCK_THRESHOLD
    counters: dict = {
        "reconciled": 0,
        "lost": 0,
        "skipped_queued": 0,
        "skipped_in_progress": 0,
        "skipped_succeeded": 0,
        "skipped_unexpected": 0,
        "errors": 0,
    }

    session = SessionLocal()
    try:
        stuck = (
            session.query(QuestionGenerationJob)
            .filter(
                QuestionGenerationJob.status == "PENDING",
                QuestionGenerationJob.created_at < cutoff,
            )
            .all()
        )

        for job in stuck:
            outcome = reconcile_stuck(
                job.task_id, may_be_queued=job.created_at >= queued_cutoff
            )
            counters[_COUNTER_FOR[outcome]] += 1
            if outcome is Reconciliation.LOST:
                counters["reconciled"] += 1

        if (
            counters["reconciled"]
            or counters["lost"]
            or counters["errors"]
            or counters["skipped_queued"]
            or counters["skipped_succeeded"]
            or counters["skipped_unexpected"]
        ):
            logger.info(
                "Watchdog summary: %s",
                counters,
            )
    finally:
        session.close()

    return counters


@celery_app.task(name="tasks.maintenance_tasks.reap_stuck_import_jobs")
def reap_stuck_import_jobs() -> dict[str, int]:
    """Mark ImportJob rows stuck in a non-terminal state as ``failed`` (TF-412).

    The async import endpoint pre-creates a ``queued`` row, enqueues the
    grading task, and returns 202; the polling client waits for a terminal
    status. If the task message is lost (broker blip, misrouted queue, worker
    killed before any DB write), the row would sit ``queued``/``running``
    forever and the client would only ever see its own 5-min poll timeout —
    the DB row itself would never reach a terminal status. This watchdog
    closes that gap by age-failing such rows so the job detail eventually
    shows ``failed`` instead of a perpetual spinner on re-open.

    Idempotent: only non-terminal rows past their threshold are touched. The
    row lock makes sure that a job a worker starts meanwhile is not ended.
    """
    now = datetime.now(timezone.utc)
    reaped = 0

    session = SessionLocal()
    try:
        stuck = (
            session.query(ImportJob)
            .filter(
                or_(
                    and_(
                        ImportJob.status == ImportJobStatus.RUNNING.value,
                        func.coalesce(ImportJob.started_at, ImportJob.created_at)
                        < now - _IMPORT_STUCK_THRESHOLD,
                    ),
                    and_(
                        ImportJob.status == ImportJobStatus.QUEUED.value,
                        ImportJob.updated_at < now - QUEUED_STUCK_THRESHOLD,
                    ),
                )
            )
            .with_for_update(skip_locked=True)
            .all()
        )

        for job in stuck:
            prior_status = job.status
            threshold = (
                QUEUED_STUCK_THRESHOLD
                if prior_status == ImportJobStatus.QUEUED.value
                else _IMPORT_STUCK_THRESHOLD
            )
            job.status = ImportJobStatus.FAILED.value
            job.finished_at = datetime.now(timezone.utc)
            existing = list(job.error_log or [])
            existing.append(
                {
                    "row_index": 0,
                    # The response renders the code; ``reason`` is log text
                    # and stays in the DB row (TF-971).
                    "code": "submissions_import_interrupted",
                    "reason": (
                        "Import-Job in nicht-terminalem Status "
                        f"({prior_status!r}) seit über "
                        f"{int(threshold.total_seconds() // 60)} "
                        "Minuten — vom Watchdog als fehlgeschlagen markiert. "
                        "Mögliche Ursache: verlorene Broker-Nachricht oder "
                        "abgestürzter Worker."
                    ),
                    "step": "reaper",
                }
            )
            job.error_log = existing
            reaped += 1

        if reaped:
            session.commit()
            logger.warning("Reaped %s stuck import_jobs (age-failed)", reaped)
    except Exception:
        logger.exception("reap_stuck_import_jobs failed")
        session.rollback()
    finally:
        session.close()

    return {"reaped": reaped}


@celery_app.task(name="tasks.maintenance_tasks.reap_stuck_moodle_feedback_jobs")
def reap_stuck_moodle_feedback_jobs() -> dict[str, int]:
    """Age-fail MoodleFeedbackPushJob rows stuck non-terminal (TF-435).

    Mirror of ``reap_stuck_import_jobs`` for the outbound feedback push. A push
    job is pre-created ``queued`` and flipped ``processing`` by the worker; if
    the task message is lost or the worker dies before the terminal write, the
    row sits non-terminal forever and the frontend poll (~2 min cap) silently
    shows nothing. Age-based on ``created_at``; idempotent.
    """
    cutoff = datetime.now(timezone.utc) - _MOODLE_PUSH_STUCK_THRESHOLD
    threshold_min = int(_MOODLE_PUSH_STUCK_THRESHOLD.total_seconds() // 60)
    reaped = 0

    session = SessionLocal()
    try:
        stuck = (
            session.query(MoodleFeedbackPushJob)
            .filter(
                MoodleFeedbackPushJob.status.in_(_MOODLE_PUSH_NON_TERMINAL_STATUSES),
                MoodleFeedbackPushJob.created_at < cutoff,
            )
            .all()
        )

        for job in stuck:
            prior_status = job.status
            job.status = MoodleFeedbackPushStatus.FAILED.value
            job.finished_at = datetime.now(timezone.utc)
            error_log = list(job.error_log or [])
            error_log.append(
                {
                    "scope": "job",
                    "reason": (
                        f"Feedback-Push seit über {threshold_min} Minuten in "
                        f"Status {prior_status!r} — vom Watchdog als "
                        "fehlgeschlagen markiert (verlorene Broker-Nachricht "
                        "oder abgestürzter Worker)."
                    ),
                }
            )
            job.error_log = error_log
            reaped += 1

        if reaped:
            session.commit()
            logger.warning(
                "Reaped %s stuck moodle_feedback_push_jobs (age-failed)", reaped
            )
    except Exception:
        logger.exception("reap_stuck_moodle_feedback_jobs failed")
        session.rollback()
    finally:
        session.close()

    return {"reaped": reaped}


# TF-741: matches the hard 30-minute cap on impersonation access tokens.
# Derived from AuthService.IMPERSONATION_TOKEN_EXPIRE_MINUTES rather than
# restated as an independent literal, so the two can't drift apart (review
# fix: they used to be two separately-hardcoded 30s that nothing enforced
# were equal -- a future change to one without the other would make this
# reaper close still-valid sessions early, or leave expired ones open too
# long, either way corrupting the audit picture this task exists to keep
# accurate). The token itself is already unusable once expired (normal 401
# path) -- this is pure DB bookkeeping cleanup for open ImpersonationSession
# rows nobody ended manually, so reporting/audit (TF-742) sees an accurate
# picture.
_IMPERSONATION_STUCK_THRESHOLD = timedelta(minutes=IMPERSONATION_TOKEN_EXPIRE_MINUTES)


@celery_app.task(name="tasks.maintenance_tasks.reap_stuck_impersonation_sessions")
def reap_stuck_impersonation_sessions() -> dict[str, int]:
    """Close ImpersonationSession rows left open past the session's lifetime.

    The impersonation session already stopped working via ``expires_at`` — this
    task never invalidates anything, it only sets ``ended_at``/
    ``end_reason="timeout"`` on rows nobody called
    ``POST /impersonate/end`` for.

    Uses a single conditional bulk UPDATE (``WHERE ended_at IS NULL``,
    re-evaluated by the DB at write time) rather than SELECT-then-mutate-
    then-commit: a manual ``POST /impersonate/end`` that commits in the gap
    between this task's query and its own commit would otherwise get its
    ``end_reason="manual"`` silently clobbered back to ``"timeout"``
    (TF-741 review fix) -- the bulk UPDATE's WHERE clause excludes any row
    a concurrent commit already closed, so whichever write lands first wins
    cleanly instead of the second blindly overwriting the first.

    TF-742: each row this task actually reaps also needs an
    ``impersonation.end`` audit entry and a notification email to its
    target user -- the same guarantee ``POST /impersonate/end`` gives, just
    on the timeout path. The candidate rows are read *before* the bulk
    UPDATE to get their (immutable) ``admin_user_id``/``target_user_id``/
    ``reason``/``started_at``.

    Determining which candidates *this* invocation's UPDATE actually won
    is more than a ``end_reason == "timeout"`` check (review fix): that
    alone tells manual vs. timeout apart, but not *whose* timeout write it
    was. Two overlapping executions of this same task -- plausible given
    ``task_acks_late=True`` (``celery_app.py``) plus at-least-once
    redelivery, or more than one machine embedding ``--beat`` -- can each
    read an overlapping ``candidate_ids`` snapshot before either commits;
    a candidate the *other* execution's UPDATE actually closed also comes
    back ``end_reason == "timeout"`` and would be indistinguishable from
    one this execution closed, causing a duplicate audit row + duplicate
    notification email for the same session. Filtering on this
    execution's own ``ended_at`` value in addition -- generated once,
    locally, before either query, and never reused by a different
    invocation -- pins ``won`` down to exactly the rows *this* UPDATE
    touched. A candidate a concurrent manual end grabbed in the gap still
    comes back ``end_reason == "manual"`` and is excluded the same as
    before.
    """
    cutoff = datetime.now(timezone.utc) - _IMPERSONATION_STUCK_THRESHOLD
    ended_at = datetime.now(timezone.utc)
    reaped = 0

    session = SessionLocal()
    try:
        candidate_ids = [
            row.id
            for row in session.query(ImpersonationSession.id)
            .filter(
                ImpersonationSession.ended_at.is_(None),
                ImpersonationSession.started_at < cutoff,
            )
            .all()
        ]

        reaped = (
            session.query(ImpersonationSession)
            .filter(
                ImpersonationSession.ended_at.is_(None),
                ImpersonationSession.started_at < cutoff,
            )
            .update(
                {
                    "ended_at": ended_at,
                    "end_reason": "timeout",
                },
                synchronize_session=False,
            )
        )

        if reaped:
            session.commit()
            logger.warning("Reaped %s stuck impersonation_sessions (timeout)", reaped)

            won = (
                session.query(ImpersonationSession)
                .filter(
                    ImpersonationSession.id.in_(candidate_ids),
                    ImpersonationSession.end_reason == "timeout",
                    # review fix: pin "won" down to rows *this* invocation's
                    # UPDATE touched -- see the docstring above. `end_reason
                    # == "timeout"` alone can't tell this execution's write
                    # apart from a concurrent execution's, but the locally-
                    # generated `ended_at` value only this UPDATE could have
                    # written can.
                    ImpersonationSession.ended_at == ended_at,
                )
                .all()
            )
            for row in won:
                try:
                    AuthService.record_impersonation_ended(
                        session,
                        admin_user_id=row.admin_user_id,
                        target_user_id=row.target_user_id,
                        session_id=row.id,
                        reason=row.reason,
                        started_at=row.started_at,
                        ended_at=ended_at,
                        end_reason="timeout",
                    )
                except Exception:
                    logger.exception(
                        "record_impersonation_ended failed for reaped "
                        "impersonation_session %s",
                        row.id,
                    )
                    # review fix: without a rollback, this session is left
                    # in an invalid/pending-rollback state after any
                    # DB-level failure inside record_impersonation_ended --
                    # every subsequent row in this loop would then fail too
                    # (same session object reused across iterations),
                    # silently dropping audit+email for the rest of the
                    # batch instead of just the one row that failed.
                    session.rollback()
    except Exception:
        logger.exception("reap_stuck_impersonation_sessions failed")
        session.rollback()
        # Nothing was actually persisted on this path -- report 0, not the
        # in-progress count, so a caller/dashboard reading the task result
        # can't mistake a rolled-back attempt for a successful reap
        # (TF-741 review fix).
        reaped = 0
    finally:
        session.close()

    return {"reaped": reaped}


@celery_app.task(name="tasks.maintenance_tasks.reap_stuck_git_import_jobs")
def reap_stuck_git_import_jobs() -> dict[str, int]:
    """Age-fail GitImportJob rows stuck ``queued``/``running`` (EXAMCRAFT-275).

    A lost task message or a worker killed by the hard time limit leaves the job
    non-terminal and the import progress spinning for good. Idempotent; already
    imported files stay listed in ``results``.
    """
    now = datetime.now(timezone.utc)
    reaped = 0
    session = SessionLocal()
    try:
        stuck = (
            session.query(GitImportJob)
            .filter(
                or_(
                    and_(
                        GitImportJob.status == "running",
                        GitImportJob.updated_at < now - _GIT_IMPORT_STUCK_THRESHOLD,
                    ),
                    and_(
                        GitImportJob.status == "queued",
                        GitImportJob.updated_at < now - _GIT_IMPORT_QUEUED_THRESHOLD,
                    ),
                )
            )
            .all()
        )
        for job in stuck:
            job.status = "partial" if job.imported_files else "failed"
            job.error_code = "documents_git_import_interrupted"
            job.finished_at = datetime.now(timezone.utc)
            reaped += 1
        if reaped:
            session.commit()
            logger.warning("Reaped %s stuck git_import_jobs (age-failed)", reaped)
    except Exception:
        logger.exception("reap_stuck_git_import_jobs failed")
        session.rollback()
        reaped = 0
    finally:
        session.close()
    return {"reaped": reaped}


def _purge_finished_jobs(
    model: type[GitImportJob] | type[ImportJob], retention: timedelta, batch: int
) -> dict[str, int]:
    """Delete terminal rows of ``model`` older than ``retention``.

    Age is ``finished_at``, falling back to ``updated_at``; ``queued``/
    ``running`` jobs are untouched.
    """
    cutoff = datetime.now(timezone.utc) - retention
    return _purge_rows(
        model,
        batch,
        model.status.in_(_IMPORT_TERMINAL_STATUSES),
        func.coalesce(model.finished_at, model.updated_at) < cutoff,
    )


def _purge_rows(
    model: type[GitImportJob] | type[ImportJob] | type[AuditLog],
    batch: int,
    *criteria: ColumnElement[bool],
) -> dict[str, int]:
    """Delete the rows of ``model`` matching ``criteria``.

    Idempotent; works in batches to keep transactions short.
    """
    table = model.__tablename__
    deleted = 0
    session = SessionLocal()
    try:
        while True:
            ids = [
                row[0]
                for row in session.query(model.id).filter(*criteria).limit(batch).all()
            ]
            if not ids:
                break
            removed = (
                session.query(model)
                .filter(model.id.in_(ids))
                .delete(synchronize_session=False)
            )
            session.commit()
            deleted += removed
        if deleted:
            logger.info("Purged %s %s rows past retention", deleted, table)
    except Exception:
        # Re-raise (unlike the 5-minute reapers): the sweep runs once a day, so a
        # swallowed failure would delay the retention by 24 h unnoticed. The
        # failure state also fires the Celery task_failure signal (cf. the
        # GDPR sweep in tasks/gdpr_tasks.py). Batches already committed stay.
        logger.exception("Purge of %s failed after %s deleted rows", table, deleted)
        session.rollback()
        raise
    finally:
        session.close()
    return {"deleted": deleted}


@celery_app.task(name="tasks.maintenance_tasks.purge_finished_git_import_jobs")
def purge_finished_git_import_jobs() -> dict[str, int]:
    """Delete finished GitImportJob rows after the retention period (EXAMCRAFT-291).

    Storage limitation (Art. 5(1)(e) GDPR): repo URL, branch, commit and paths of
    a finished import are only needed for the progress display and short-term
    error analysis; the provenance of a document lives in ``documents.source_info``.
    """
    return _purge_finished_jobs(
        GitImportJob, GIT_IMPORT_JOB_RETENTION, _GIT_IMPORT_PURGE_BATCH
    )


@celery_app.task(name="tasks.maintenance_tasks.purge_finished_import_jobs")
def purge_finished_import_jobs() -> dict[str, int]:
    """Delete finished ImportJob rows after the retention period (EXAMCRAFT-369).

    Storage limitation (Art. 5(1)(e) GDPR): ``error_log`` and
    ``source_metadata`` can contain values of the import file, including student
    data. Results and grades do not reference the job and stay. A completed import
    also has a best-effort audit entry; for one that failed, this row is the only
    record.
    """
    return _purge_finished_jobs(
        ImportJob, IMPORT_JOB_RETENTION, _IMPORT_JOB_PURGE_BATCH
    )


@celery_app.task(name="tasks.maintenance_tasks.purge_expired_access_logs")
def purge_expired_access_logs() -> dict[str, int]:
    """Delete ``api_access`` audit rows after 12 months (EXAMCRAFT-74).

    Every other audit row stays; its retention is open (EXAMCRAFT-297).
    """
    return _purge_rows(
        AuditLog,
        _ACCESS_LOG_PURGE_BATCH,
        AuditLog.action == AuditService.ACTION_API_ACCESS,
        AuditLog.created_at < datetime.now(timezone.utc) - ACCESS_LOG_RETENTION,
    )


@celery_app.task(name="tasks.maintenance_tasks.reap_stuck_regrade_jobs")
def reap_stuck_regrade_jobs() -> dict[str, int]:
    """Age-fail RegradeJob rows stuck non-terminal (EXAMCRAFT-214).

    Mirror of ``reap_stuck_import_jobs``: a lost task message or a killed worker
    would leave the job ``queued``/``running`` and the teacher's progress
    display spinning for good. Age-based on ``updated_at``; idempotent.
    """
    cutoff = datetime.now(timezone.utc) - _REGRADE_STUCK_THRESHOLD
    reaped = 0

    session = SessionLocal()
    try:
        stuck = (
            session.query(RegradeJob)
            .filter(
                RegradeJob.status.in_(_REGRADE_NON_TERMINAL_STATUSES),
                RegradeJob.updated_at < cutoff,
            )
            .all()
        )
        for job in stuck:
            prior_status = job.status
            job.status = RegradeJobStatus.FAILED.value
            job.finished_at = datetime.now(timezone.utc)
            error_log = list(job.error_log or [])
            error_log.append(
                {
                    "code": "regrade_interrupted",
                    "reason": (
                        f"Neubewertung seit über "
                        f"{int(_REGRADE_STUCK_THRESHOLD.total_seconds() // 60)} "
                        f"Minuten in Status {prior_status!r} — vom Watchdog als "
                        "fehlgeschlagen markiert."
                    ),
                    "params": {},
                }
            )
            job.error_log = error_log
            reaped += 1

        if reaped:
            session.commit()
            logger.warning("Reaped %s stuck regrade_jobs (age-failed)", reaped)
    except Exception:
        logger.exception("reap_stuck_regrade_jobs failed")
        session.rollback()
    finally:
        session.close()

    return {"reaped": reaped}


@celery_app.task(name="tasks.maintenance_tasks.worker_heartbeat", ignore_result=True)
def worker_heartbeat() -> dict:
    """Liveness-Signal für Beat + Worker (SPECULA-29).

    Beat plant den Task alle ``WORKER_HEARTBEAT_INTERVAL_SECONDS``, ein Worker
    führt ihn aus. Ein HyperDX-Check «0 Treffer in N Minuten» auf
    ``specula_signal_type=worker_heartbeat`` schlägt daher an, sobald Beat
    nicht mehr plant oder kein Worker die Queue konsumiert. Enthält bewusst
    keine personenbezogenen Daten.
    """
    logger.warning(
        "celery worker heartbeat",
        extra={
            "specula_signal_type": WORKER_HEARTBEAT_SIGNAL,
            "specula_origin": "worker",
        },
    )
    return {"ok": True}
