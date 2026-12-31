"""Monthly question quota of an institution: one source for checks and displays.

The quota (``Institution.max_questions_per_month``, -1 = unlimited) covers all
questions created in a UTC calendar month, generated or written by hand, also
when they are deleted later (EXAMCRAFT-445) or never stored (EXAMCRAFT-446).

    used = counted questions + open work

**Counted questions** are the ``resource_usage`` row ``questions_per_month`` of
the month. :func:`count_questions` raises it in the commit that stores the
questions; nothing lowers it.

**Open work** has been accepted but not counted yet (EXAMCRAFT-444). It is read
from rows that count only while the work is open, so a failure needs no refund:

- ``QuestionGenerationJob`` rows in ``PENDING``. A job that ends leaves that
  status, also when the watchdog finds it lost. A job the watchdog cannot decide
  (Celery state unreadable or stuck at a running state) stops counting after
  ``JOB_MAX_AGE``.
- Leases for generations without a job, see :func:`open_lease`. A lease that was
  never closed (process killed) stops counting after ``LEASE_MAX_AGE``.

:func:`reserve_questions` serialises the requests of an institution with a row
lock. The lock lasts until the caller commits, so the caller stores its job,
lease or question and commits right away: no LLM call and no ``await`` in
between. In an ``async`` handler that whole block runs in a thread, otherwise
waiting for the lock would block the event loop, and with
``utils.thread_completion.run_to_completion``, so that a cancelled request gives
its reservation back.

**Start of this counting.** It applies from the first month that begins after
the deploy. :func:`ensure_counting_start`, called at every app start, records
that date in marker rows, one per institution. Until then stored questions are counted as
before, by the rows that still exist, and questions that are only returned to
the caller have a counter of their own. The protection against simultaneous
requests applies in both periods.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Optional

from fastapi import Request, status
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from errors import api_error
from models.auth import Institution, User
from models.question_generation_job import QuestionGenerationJob
from models.question_review import QuestionReview
from models.rbac import ResourceUsage
from services.translation_service import DEFAULT_LOCALE

logger = logging.getLogger(__name__)

QUESTIONS_RESOURCE = "questions_per_month"

# ``period_start`` is the first month of the counting described above.
_START_MARKER = "question_counting_start"

# One row per open generation without a job; the type ends in a random ID.
_STORED_LEASE = "question_lease:stored:"
_RETURNED_LEASE = "question_lease:returned:"

# As long as the hard time limit of a generation task (celery_app.py).
LEASE_MAX_AGE = timedelta(hours=1)

# Well above the longest wait in the queue (``QUEUED_STUCK_THRESHOLD``, 3 h) plus
# the run time with redeliveries.
JOB_MAX_AGE = timedelta(days=1)

# Batch size of a job row without a count, the default of the request model.
_DEFAULT_JOB_COUNT = 5


def _month(now: Optional[datetime]) -> tuple[datetime, datetime]:
    """Start of the UTC month of ``now`` and start of the next one."""
    start = (now or datetime.now(UTC)).astimezone(UTC)
    start = start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return start, (start + timedelta(days=32)).replace(day=1)


def ensure_counting_start(db: Session, *, now: Optional[datetime] = None) -> None:
    """Record the next month as start of the counting, unless one is recorded.

    One row per institution, because ``resource_usage`` belongs to one and is
    deleted with it; the earliest row counts for all. Institutions that came
    later get the recorded date, so it outlives the first ones. Does nothing on
    a database without institutions: the next app start or the first reservation
    checked against a limit records the start then. The caller commits.
    """
    recorded = _counting_start(db)
    start, end = _month(recorded or _month(now)[1])
    marked = select(ResourceUsage.institution_id).where(
        ResourceUsage.resource_type == _START_MARKER
    )
    institution_ids = db.scalars(
        select(Institution.id).where(Institution.id.not_in(marked))
    ).all()
    if not institution_ids:
        return
    db.execute(
        pg_insert(ResourceUsage)
        .values(
            [
                dict(
                    institution_id=institution_id,
                    resource_type=_START_MARKER,
                    usage_count=0,
                    period_start=start,
                    period_end=end,
                )
                for institution_id in institution_ids
            ]
        )
        .on_conflict_do_nothing()
    )
    if recorded is None:
        logger.info("Question quota: recording %s as counting start", start.date())


def _counting_start(db: Session) -> Optional[datetime]:
    return db.scalar(
        select(func.min(ResourceUsage.period_start)).where(
            ResourceUsage.resource_type == _START_MARKER
        )
    )


def _counts_created_questions(db: Session, month_start: datetime) -> bool:
    start = _counting_start(db)
    return start is not None and month_start >= start


def questions_used(
    db: Session,
    institution_id: int,
    *,
    stored: bool = True,
    now: Optional[datetime] = None,
) -> int:
    """Questions of the current month, including open work.

    ``stored=False`` asks for questions that are only returned to the caller.
    It makes a difference only before the start of the counting.
    """
    now = now or datetime.now(UTC)
    month_start, _ = _month(now)
    all_in_one = _counts_created_questions(db, month_start)

    counted = (
        select(func.coalesce(func.sum(ResourceUsage.usage_count), 0))
        .where(
            ResourceUsage.institution_id == institution_id,
            ResourceUsage.resource_type == QUESTIONS_RESOURCE,
            ResourceUsage.period_start == month_start,
        )
        .scalar_subquery()
    )
    existing = (
        select(func.count(QuestionReview.id))
        .where(
            QuestionReview.institution_id == institution_id,
            QuestionReview.created_at >= month_start,
        )
        .scalar_subquery()
    )
    jobs = (
        select(
            func.coalesce(
                func.sum(
                    func.coalesce(
                        QuestionGenerationJob.question_count, _DEFAULT_JOB_COUNT
                    )
                ),
                0,
            )
        )
        .join(User, User.id == QuestionGenerationJob.user_id)
        .where(
            # The institution that reserved: the task counts for it even if the
            # user has moved since. Jobs from before that was stored have none.
            func.coalesce(
                QuestionGenerationJob.request_data["institution_id"].as_integer(),
                User.institution_id,
            )
            == institution_id,
            QuestionGenerationJob.status == "PENDING",
            QuestionGenerationJob.created_at > now - JOB_MAX_AGE,
        )
        .scalar_subquery()
    )

    def leases(prefix: str):
        return (
            select(func.coalesce(func.sum(ResourceUsage.usage_count), 0))
            .where(
                ResourceUsage.institution_id == institution_id,
                ResourceUsage.resource_type.startswith(prefix, autoescape=True),
                # Set by ``open_lease``: when the lease ends.
                ResourceUsage.period_end > now,
            )
            .scalar_subquery()
        )

    if all_in_one:
        parts = counted + jobs + leases(_STORED_LEASE) + leases(_RETURNED_LEASE)
    elif stored:
        parts = existing + jobs + leases(_STORED_LEASE)
    else:
        parts = counted + leases(_RETURNED_LEASE)
    # One statement, one snapshot: a generation finishing meanwhile is seen
    # either as open or as counted, never as both or neither.
    return int(db.scalar(select(parts)))


def reserve_questions(
    db: Session,
    institution: Institution,
    count: int,
    *,
    user: Optional[User] = None,
    request: Optional[Request] = None,
    locale: str = DEFAULT_LOCALE,
    stored: bool = True,
    now: Optional[datetime] = None,
) -> None:
    """Check that ``count`` more questions fit, and keep others out until commit.

    Call it first in the transaction (it rolls back on a rejection) and see the
    module docstring for what may happen before the commit. Superusers pass; the
    bypass is audit-logged (and committed) whenever a limit is configured. What
    they create is counted like everything else.

    Raises:
        AppHTTPException: 403 ``tenant_question_limit_reached``.
    """
    limit = institution.max_questions_per_month
    if user is not None and getattr(user, "is_superuser", False):
        if limit != -1:
            from services.audit_service import AuditService

            AuditService.log_superuser_bypass(
                db=db,
                superuser=user,
                resource_type="quota",
                resource_id=None,
                action="override_question_limit",
                owner_user_id=None,
                request=request,
            )
        return
    if limit == -1:
        return

    institution_id = institution.id
    if _counting_start(db) is None:
        ensure_counting_start(db, now=now)
    # Creates the row or locks the existing one. The usage is read in a second
    # statement, which sees what the previous holder of the lock committed.
    db.execute(_add_to_counter(institution_id, 0, now))
    used = questions_used(db, institution_id, stored=stored, now=now)
    if used + count > limit:
        db.rollback()
        raise api_error(
            status.HTTP_403_FORBIDDEN,
            "tenant_question_limit_reached",
            locale,
            existing=used,
            requested=count,
            limit=limit,
        )


def _add_to_counter(institution_id: int, count: int, now: Optional[datetime]):
    month_start, next_month = _month(now)
    insert = pg_insert(ResourceUsage).values(
        institution_id=institution_id,
        resource_type=QUESTIONS_RESOURCE,
        usage_count=count,
        period_start=month_start,
        period_end=next_month - timedelta(seconds=1),
    )
    return insert.on_conflict_do_update(
        index_elements=["institution_id", "resource_type", "period_start"],
        set_={
            "usage_count": ResourceUsage.usage_count + insert.excluded.usage_count,
            "updated_at": func.now(),
        },
    )


def count_questions(
    db: Session,
    institution_id: Optional[int],
    count: int,
    *,
    stored: bool = True,
    lease: Optional[str] = None,
    now: Optional[datetime] = None,
) -> None:
    """Count created questions and close their lease.

    Belongs into the commit that stores the questions, as its last statement: it
    waits for a running :func:`reserve_questions` of the institution.
    """
    if institution_id is not None and count > 0:
        month_start, _ = _month(now)
        # Before the start of the counting the stored rows themselves are counted.
        if not stored or _counts_created_questions(db, month_start):
            db.execute(_add_to_counter(institution_id, count, now))
    # After the counter, like ``open_lease``, which removes expired leases: the
    # reverse order could deadlock with it.
    if lease is not None:
        _delete_lease(db, lease)


def open_lease(
    db: Session,
    institution: Institution,
    count: int,
    *,
    user: Optional[User] = None,
    request: Optional[Request] = None,
    locale: str = DEFAULT_LOCALE,
    stored: bool = True,
    now: Optional[datetime] = None,
) -> str:
    """Reserve ``count`` questions for a generation without a job, and commit.

    Returns the lease for :func:`count_questions` (success) or
    :func:`release_lease` (failure). Raises like :func:`reserve_questions`.
    """
    now = now or datetime.now(UTC)
    institution_id = institution.id
    reserve_questions(
        db,
        institution,
        count,
        user=user,
        request=request,
        locale=locale,
        stored=stored,
        now=now,
    )
    # Leases of killed processes no longer count; remove them on the way.
    db.execute(
        delete(ResourceUsage).where(
            ResourceUsage.institution_id == institution_id,
            ResourceUsage.resource_type.startswith("question_lease:", autoescape=True),
            ResourceUsage.period_end <= now,
        )
    )
    lease = f"{_STORED_LEASE if stored else _RETURNED_LEASE}{uuid.uuid4()}"
    db.add(
        ResourceUsage(
            institution_id=institution_id,
            resource_type=lease,
            usage_count=count,
            period_start=now,
            period_end=now + LEASE_MAX_AGE,
        )
    )
    db.commit()
    return lease


def _delete_lease(db: Session, lease: str) -> None:
    db.execute(delete(ResourceUsage).where(ResourceUsage.resource_type == lease))


def release_lease(db: Session, lease: str, institution_id: int) -> None:
    """Give back the reservation of a failed generation. Never raises.

    Rolls back what the generation left in the session. Waits for no lock, so it
    may run on the event loop, also while a request is being cancelled.
    """
    try:
        db.rollback()
        _delete_lease(db, lease)
        db.commit()
    except Exception:
        logger.error(
            "Could not release %s of institution %s, it ends by itself after %s",
            lease,
            institution_id,
            LEASE_MAX_AGE,
            exc_info=True,
        )
        try:
            db.rollback()
        except Exception:
            logger.error(
                "Rollback after the failed release of %s failed", lease, exc_info=True
            )
