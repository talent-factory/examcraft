"""Nightly retention run for student answers and grades (EXAMCRAFT-301)."""

import logging
import time
from datetime import datetime, timezone

from celery.exceptions import SoftTimeLimitExceeded

from celery_app import celery_app
from database import SessionLocal
from models.auth import Institution
from services.result_retention_service import (
    ResultRetentionService,
    deletion_active,
    effective_periods,
)

logger = logging.getLogger(__name__)

_BATCH = 200
# Stop before Celery's soft limit (55 min): the audit service swallows the
# limit's exception, and the hard limit ends the task without a failure signal.
_MAX_SECONDS = 50 * 60


class RetentionTimeoutError(RuntimeError):
    """The run is out of time; the rest follows in the next one."""


@celery_app.task(name="tasks.retention_tasks.purge_expired_results")
def purge_expired_results() -> dict[str, int]:
    """Empty expired answers and delete expired results, per institution.

    Before ``retention_active_from`` the run only counts and logs. One failing
    institution does not stop the others, but the run ends as a failure so that
    the Celery failure signal fires: swallowed, it would delay the retention
    unnoticed. Committed batches stay. ``skipped`` counts results left behind
    because somebody else held a lock on them.
    """
    totals = {"answers_emptied": 0, "results_deleted": 0, "pending": 0, "skipped": 0}
    deadline = time.monotonic() + _MAX_SECONDS
    failed: list[int] = []
    session = SessionLocal()
    try:
        ids = [row[0] for row in session.query(Institution.id).order_by(Institution.id)]
        service = ResultRetentionService(session)
        for position, institution_id in enumerate(ids):
            try:
                _purge_institution(session, service, institution_id, totals, deadline)
            except (SoftTimeLimitExceeded, RetentionTimeoutError):
                session.rollback()
                logger.critical(
                    "Result retention out of time, institutions not finished: %s "
                    "(so far: %s)",
                    ids[position:],
                    totals,
                )
                raise
            except Exception:
                session.rollback()
                logger.exception(
                    "Result retention failed for institution %s", institution_id
                )
                failed.append(institution_id)
    finally:
        session.close()
    if failed:
        raise RuntimeError(
            f"Result retention failed for institutions {failed} (done: {totals})"
        )
    return totals


def _purge_institution(
    session,
    service: ResultRetentionService,
    institution_id: int,
    totals: dict,
    deadline: float,
) -> None:
    now = datetime.now(timezone.utc)
    institution = session.get(Institution, institution_id)
    if institution is None:
        return
    if not deletion_active(institution, now):
        due = service.count_due(institution_id, effective_periods(institution), now)
        starts = institution.retention_active_from
        session.rollback()
        totals["pending"] += due.total
        if due.total:
            logger.info(
                "Result retention for institution %s starts %s: "
                "%s answers and %s results due, nothing deleted",
                institution_id,
                starts.date(),
                due.answers,
                due.results,
            )
        return

    answers = results = 0
    while (done := service.purge_batch(institution_id, _BATCH)).total:
        answers += done.answers
        results += done.results
        totals["answers_emptied"] += done.answers
        totals["results_deleted"] += done.results
        if time.monotonic() >= deadline:
            raise RetentionTimeoutError(f"stopped in institution {institution_id}")
    left = service.count_due(institution_id, effective_periods(institution), now)
    session.rollback()
    if left.total:
        totals["skipped"] += left.total
        logger.warning(
            "Result retention for institution %s: %s answers and %s results "
            "were locked and stay until the next run",
            institution_id,
            left.answers,
            left.results,
        )
    if answers or results:
        logger.info(
            "Result retention for institution %s: %s answers emptied, "
            "%s results deleted",
            institution_id,
            answers,
            results,
        )
