"""Nightly retention run for student answers and grades (EXAMCRAFT-301)."""

import asyncio
import logging
import os
import time
from datetime import datetime, timezone

import httpx
from celery.exceptions import SoftTimeLimitExceeded
from pydantic import ValidationError

from celery_app import celery_app
from config.logging_setup import describe_without_message
from database import SessionLocal
from models.auth import Institution
from services.result_retention_service import (
    ResultRetentionService,
    deletion_active,
    effective_periods,
)
from services.retention_notice_service import (
    Notice,
    RetentionNoticeService,
    language_of,
)

logger = logging.getLogger(__name__)

_BATCH = 200
# Stop before Celery's soft limit (55 min): the audit service swallows the
# limit's exception, and the hard limit ends the task without a failure signal.
_MAX_SECONDS = 50 * 60
# Emails with an unclear outcome are never repeated. A systematic fault must
# not use up all of them, so the run stops after this many.
_MAX_UNKNOWN = 3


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


class EmailNotConfiguredError(RuntimeError):
    """No API key for the email provider, so nobody can be informed."""


class TooManyUnclearNoticesError(RuntimeError):
    """The run stopped so that the remaining emails can still be sent later."""


@celery_app.task(name="tasks.retention_tasks.send_retention_notices")
def send_retention_notices() -> dict[str, int]:
    """Inform institution admins about result retention by email.

    Nobody gets an email twice: each one is reserved in ``retention_notices``
    before it is sent. A failed email is retried by the next daily run. If it
    is unclear whether an email went out, it is not sent again. Either way the
    run ends as a failure, so that the Celery failure signal fires. Logs name
    the row and the user id, never the address.
    """
    from services.email_service import SUBSCRIBEFLOW_EMAILS_API_KEY

    totals = {"sent": 0, "failed": 0, "unknown": 0, "without_admin": 0}
    if not SUBSCRIBEFLOW_EMAILS_API_KEY:
        if os.getenv("ENVIRONMENT", "production") in ("development", "dev", "local"):
            logger.info("Retention notices not sent: no email API key configured")
            return totals
        raise EmailNotConfiguredError(
            "SUBSCRIBEFLOW_EMAILS_API_KEY is missing on the worker, "
            "institution admins are not informed about result retention"
        )

    deadline = time.monotonic() + _MAX_SECONDS
    broken: list[int] = []
    session = SessionLocal()
    try:
        service = RetentionNoticeService(session)
        abandoned = service.close_abandoned(datetime.now(timezone.utc))
        if abandoned:
            totals["unknown"] += len(abandoned)
            logger.error(
                "Retention notices %s were interrupted while sending. "
                "They may have gone out and are not sent again",
                abandoned,
            )
        ids = [row[0] for row in session.query(Institution.id).order_by(Institution.id)]
        for institution_id in ids:
            try:
                _notify_institution(session, service, institution_id, totals, deadline)
            except (SoftTimeLimitExceeded, RetentionTimeoutError):
                session.rollback()
                logger.error("Retention notices out of time (so far: %s)", totals)
                raise
            except TooManyUnclearNoticesError:
                logger.error(
                    "Retention notices stopped after %s emails with an unclear "
                    "outcome, the remaining ones follow in the next run",
                    totals["unknown"],
                )
                raise
            except Exception as exc:
                session.rollback()
                # No message: a database error text can contain the parameters.
                logger.error(
                    "Retention notices failed for institution %s: %s",
                    institution_id,
                    describe_without_message(exc),
                )
                broken.append(institution_id)
    finally:
        session.close()
    if broken or totals["failed"] or totals["unknown"]:
        raise RuntimeError(
            f"Retention notices incomplete: {totals}, "
            f"institutions with errors: {broken}; the next run repeats all "
            "except the unknown ones"
        )
    return totals


def _notify_institution(
    session,
    service: RetentionNoticeService,
    institution_id: int,
    totals: dict,
    deadline: float,
) -> None:
    now = datetime.now(timezone.utc)
    institution = session.get(Institution, institution_id)
    if institution is None:
        return
    service.end_announcement(institution, now)
    notices = list(service.due_notices(institution, now))
    if not notices:
        session.rollback()
        return
    # Plain values: every commit below expires the loaded objects.
    users, personal = service.recipients(institution)
    recipients = [(user.id, user.email, language_of(user)) for user in users]
    session.rollback()
    if not recipients:
        if any(notice.has_results for notice in notices):
            totals["without_admin"] += 1
            logger.error(
                "Institution %s has no admin to inform about result retention",
                institution_id,
            )
        return
    for notice in notices:
        for user_id, email, language in recipients:
            if time.monotonic() >= deadline:
                raise RetentionTimeoutError(f"stopped in institution {institution_id}")
            notice_id = service.reserve(institution_id, user_id, notice, now)
            if notice_id is None:
                continue
            status = _send_notice(
                notice_id, user_id, email, language, notice, personal=personal
            )
            totals[status] += 1
            service.finish(notice_id, status, datetime.now(timezone.utc))
            if status == "unknown" and totals["unknown"] >= _MAX_UNKNOWN:
                raise TooManyUnclearNoticesError(f"stopped: {totals}")


def _send_notice(
    notice_id: int,
    user_id: int,
    email: str,
    language: str,
    notice: Notice,
    *,
    personal: bool,
) -> str:
    """Send one email and return the new status of its ledger row."""
    from subscribeflow.exceptions import SubscribeFlowError

    from services.email_service import EmailService

    try:
        asyncio.run(
            EmailService.send_retention_notice(
                to_email=email,
                kind=notice.kind,
                language=language,
                variables=notice.variables_for(language),
                notice_id=notice_id,
                personal=personal,
            )
        )
        return "sent"
    except SoftTimeLimitExceeded:
        raise
    except SubscribeFlowError as exc:
        # Only a rejection is certain. After any other server error the email
        # may already be queued, and 500 is also the SDK's default status.
        rejected = 400 <= exc.status < 500 and exc.status != 408
        status = "failed" if rejected or exc.status == 503 else "unknown"
        reason = f"status {exc.status}"
    except (
        httpx.ConnectError,
        httpx.ConnectTimeout,
        httpx.PoolTimeout,
        httpx.LocalProtocolError,  # e.g. a line break in the API key
        httpx.UnsupportedProtocol,  # e.g. a base URL without https://
    ) as exc:
        status, reason = "failed", type(exc).__name__  # never reached the provider
    except Exception as exc:  # e.g. a read timeout or an unreadable response
        # The SDK checks the request (e.g. the address) before sending it.
        unsent = isinstance(exc, ValidationError) and exc.title == "EmailSendRequest"
        status = "failed" if unsent else "unknown"
        reason = describe_without_message(exc)
    # Never the exception text: it can contain the address.
    logger.error(
        "Retention notice %s (%s) for user %s: %s (%s), %s",
        notice_id,
        notice.kind,
        user_id,
        status,
        reason,
        "the next run tries again"
        if status == "failed"
        else "it may have gone out and is not sent again",
    )
    return status
