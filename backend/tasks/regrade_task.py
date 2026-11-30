"""Celery task: re-grade one exam position after a re-pin (EXAMCRAFT-214).

The re-pin endpoint moves the pin, writes the audit entry and creates a
``queued`` ``RegradeJob`` in one transaction, then dispatches this task. The
re-grade calls the LLM once per open answer, which used to run inside the HTTP
request and outlast the client timeout.

Answers whose LLM call fails keep their previous grade: no 0-point stub
replaces a real assessment. Such answers are retried a few times; whatever is
still unresolved afterwards is reported on the job (``answers_failed``,
status ``partial`` or ``failed``) so the teacher sees what needs attention.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from celery_app import celery_app
from database import SessionLocal
from enums import RegradeJobStatus
from models.submission import RegradeJob

logger = logging.getLogger(__name__)

# Retries for answers the LLM could not grade. Each retry only re-grades the
# answers that failed, so finished work is not paid for twice.
_MAX_LLM_RETRIES = 2
_LLM_RETRY_COUNTDOWN = 60


def _append_error(job: RegradeJob, code: str, reason: str, **params) -> None:
    entries = list(job.error_log or [])
    entries.append({"code": code, "reason": reason, "params": params})
    job.error_log = entries


def _finish(db, job: RegradeJob, status: RegradeJobStatus) -> None:
    """Terminal write: status, finish time and the completion audit entry."""
    from services.audit_service import AuditService

    job.status = status.value
    job.finished_at = datetime.now(timezone.utc)
    AuditService.log_action(
        db,
        action="repin_regrade_completed",
        status=(
            AuditService.STATUS_SUCCESS
            if status is not RegradeJobStatus.FAILED
            else AuditService.STATUS_FAILURE
        ),
        user_id=job.triggered_by,
        resource_type="exam",
        resource_id=str(job.exam_id),
        # Ids and counters only; never question content or student data.
        additional_data={
            "regrade_job_id": job.id,
            "exam_question_id": job.exam_question_id,
            "regraded_count": job.regraded_count,
            "answers_failed": job.answers_failed,
            "job_status": status.value,
        },
        commit=False,
    )
    db.commit()


def _mark_failed(job_id: int, code: str, reason: str) -> None:
    """Best-effort terminal failure; the reaper covers a lost write."""
    db = SessionLocal()
    try:
        job = db.get(RegradeJob, job_id)
        if job is None:
            return
        _append_error(job, code, reason)
        _finish(db, job, RegradeJobStatus.FAILED)
    except Exception:  # noqa: BLE001 — already in the error path
        logger.exception("Could not mark RegradeJob %s as failed", job_id)
        db.rollback()
    finally:
        db.close()


@celery_app.task(
    bind=True,
    name="tasks.regrade_task.regrade_exam_question",
    priority=5,
    acks_late=True,
    max_retries=_MAX_LLM_RETRIES,
    # Same per-task cap as the result import: a hang must not hold a worker
    # slot for the global hour. The reaper fails the job if the task dies.
    soft_time_limit=1500,
    time_limit=1800,
)
def regrade_exam_question(  # type: ignore[no-untyped-def]
    self, *, regrade_job_id: int, only_answer_ids: list[int] | None = None
) -> dict:
    from services.grading_service import GradingService

    db = SessionLocal()
    try:
        job = db.get(RegradeJob, regrade_job_id)
        if job is None:
            logger.error("regrade task: RegradeJob %s not found", regrade_job_id)
            return {"regrade_job_id": regrade_job_id, "status": "missing"}
        if job.status in (
            RegradeJobStatus.SUCCEEDED.value,
            RegradeJobStatus.PARTIAL.value,
            RegradeJobStatus.FAILED.value,
        ):
            # Redelivery of an already finished job (acks_late).
            return {"regrade_job_id": job.id, "status": job.status}

        job.status = RegradeJobStatus.RUNNING.value
        if job.started_at is None:
            job.started_at = datetime.now(timezone.utc)
        db.commit()

        failed: list[int] = []
        regraded = GradingService(db).regrade_after_correct_answer_update(
            exam_question_id=job.exam_question_id,
            triggered_by=job.triggered_by,
            strict=True,
            lock=True,
            only_answer_ids=set(only_answer_ids) if only_answer_ids else None,
            failed_answer_ids=failed,
        )
        job.regraded_count = (job.regraded_count or 0) + regraded
        job.answers_failed = len(failed)
        db.commit()

        if failed and self.request.retries < self.max_retries:
            raise self.retry(
                kwargs={
                    "regrade_job_id": regrade_job_id,
                    "only_answer_ids": failed,
                },
                countdown=_LLM_RETRY_COUNTDOWN,
            )

        # The watchdog may have failed the job while this attempt ran; a
        # finished job is not overwritten.
        db.refresh(job)
        if job.status != RegradeJobStatus.RUNNING.value:
            return {"regrade_job_id": job.id, "status": job.status}

        if failed:
            _append_error(
                job,
                "regrade_llm_unavailable",
                f"{len(failed)} Antworten konnten nicht bewertet werden; "
                "ihre bisherige Bewertung bleibt bestehen.",
                count=len(failed),
            )
            _finish(
                db,
                job,
                RegradeJobStatus.PARTIAL
                if job.regraded_count
                else RegradeJobStatus.FAILED,
            )
        else:
            _finish(db, job, RegradeJobStatus.SUCCEEDED)
        return {"regrade_job_id": job.id, "status": job.status}
    except Exception as exc:  # noqa: BLE001
        from celery.exceptions import Retry

        if isinstance(exc, Retry):
            raise
        logger.exception("regrade task failed for job %s", regrade_job_id)
        db.rollback()
        _mark_failed(regrade_job_id, "regrade_failed", type(exc).__name__)
        return {"regrade_job_id": regrade_job_id, "status": "failed"}
    finally:
        db.close()
