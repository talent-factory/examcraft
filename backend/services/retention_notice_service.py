"""Emails to institution admins about result retention (EXAMCRAFT-301).

* ``announcement``: once per admin of an institution that existed when the
  retention periods were introduced, even if nothing expires soon.
* ``expiry``: at most once per calendar month, only if something is deleted
  within ``FORECAST_WINDOW``. A monthly email with a 60-day window leaves about
  a month to export. Not after a shortening: its 30 days can pass before the
  next monthly email. Whoever shortens a period sees the counts beforehand.

The emails carry the institution's name, periods, counts and dates, no exam
titles and nothing about students. Which exams are affected is shown on the settings page.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from models.auth import SUPPORTED_LANGUAGES, Institution, User, UserStatus
from models.retention_notice import RetentionNotice
from services.result_retention_service import (
    LOCAL_TIMEZONE,
    ResultRetentionService,
    effective_periods,
)

ANNOUNCEMENT = "announcement"
EXPIRY = "expiry"

ADMIN_PERMISSION = "manage_settings"
DEFAULT_LANGUAGE = "de"
# How long after the start an admin who joins still gets the announcement.
ANNOUNCEMENT_GRACE = timedelta(days=30)
# Longer than Celery's hard limit: the run that reserved the row is gone.
_ABANDONED_AFTER = timedelta(hours=2)


@dataclass(frozen=True)
class Notice:
    """An email that is due for every admin of an institution."""

    kind: str
    period: str
    variables: dict[str, str | int | date | None]
    # Whether results are affected, so that a missing admin is a problem.
    has_results: bool

    def variables_for(self, language: str) -> dict[str, str]:
        return {
            name: _format(value, language) for name, value in self.variables.items()
        }


def _format(value: str | int | date | None, language: str) -> str:
    if value is None:
        return ""
    if isinstance(value, date):
        if language == "en":
            return f"{value.day} {value:%B} {value.year}"
        return f"{value:%d.%m.%Y}"
    return str(value)


def language_of(user: User) -> str:
    language = user.preferred_language
    return language if language in SUPPORTED_LANGUAGES else DEFAULT_LANGUAGE


class RetentionNoticeService:
    def __init__(self, db: Session) -> None:
        self.db = db

    def due_notices(self, institution: Institution, now: datetime) -> Iterator[Notice]:
        retention = ResultRetentionService(self.db)
        starts = institution.retention_active_from
        if (
            institution.retention_announcement
            and starts is not None
            and now < starts + ANNOUNCEMENT_GRACE
        ):
            periods = effective_periods(institution)
            first = retention.first_deletions(institution, now)
            yield Notice(
                kind=ANNOUNCEMENT,
                period="",
                variables={
                    "institution": institution.name,
                    "answer_days": periods.answer_days,
                    "grade_days": periods.grade_days,
                    "active_from": starts.astimezone(LOCAL_TIMEZONE).date(),
                    "first_answers": first.answers,
                    "first_results": first.results,
                },
                has_results=first.results is not None,
            )

        exams = retention.forecast(institution, now)
        if exams:
            yield Notice(
                kind=EXPIRY,
                period=f"{now.astimezone(LOCAL_TIMEZONE):%Y-%m}",
                variables={
                    "institution": institution.name,
                    "answers": sum(exam.counts.answers for exam in exams),
                    "results": sum(exam.counts.results for exam in exams),
                    "first_deletion": exams[0].first_deletion,
                },
                has_results=True,
            )

    def end_announcement(self, institution: Institution, now: datetime) -> None:
        """Clear the flag for good once the announcement period is over.

        Shortening a period moves ``retention_active_from`` into the future and
        would otherwise announce the introduction again to newer admins.
        """
        starts = institution.retention_active_from
        if (
            institution.retention_announcement
            and starts is not None
            and now >= starts + ANNOUNCEMENT_GRACE
        ):
            institution.retention_announcement = False
            self.db.commit()

    def recipients(self, institution: Institution) -> tuple[list[User], bool]:
        """Active users who may change the periods through one of their roles.

        A superuser counts only with such a role, not by being superuser. The
        owner of a personal institution has no such role and is informed too;
        the second value tells that they cannot change the periods.
        """
        users = (
            self.db.query(User)
            .filter(
                User.institution_id == institution.id,
                User.status == UserStatus.ACTIVE.value,
                User.deleted_at.is_(None),
            )
            .order_by(User.id)
        )
        users = list(users)
        admins = [
            user for user in users if user.has_granted_permission(ADMIN_PERMISSION)
        ]
        if not admins and institution.is_personal:
            return users, True
        return admins, False

    # -- Ledger ------------------------------------------------------------

    def reserve(
        self, institution_id: int, user_id: int, notice: Notice, now: datetime
    ) -> int | None:
        """Reserve the email and commit; ``None`` if it is not to be sent.

        One atomic statement: of two workers only one gets the row.
        """
        statement = (
            insert(RetentionNotice)
            .values(
                institution_id=institution_id,
                user_id=user_id,
                kind=notice.kind,
                period=notice.period,
                status="sending",
                updated_at=now,
            )
            .on_conflict_do_update(
                constraint="uq_retention_notices_once",
                set_={"status": "sending", "updated_at": now},
                where=RetentionNotice.status == "failed",
            )
            .returning(RetentionNotice.id)
        )
        notice_id = self.db.execute(statement).scalar_one_or_none()
        self.db.commit()
        return notice_id

    def finish(self, notice_id: int, status: str, now: datetime) -> None:
        self.db.execute(
            update(RetentionNotice)
            .where(RetentionNotice.id == notice_id)
            .values(status=status, updated_at=now)
        )
        self.db.commit()

    def close_abandoned(self, now: datetime) -> list[int]:
        """Reservations of a crashed run: their email may have gone out."""
        ids = self.db.execute(
            update(RetentionNotice)
            .where(
                RetentionNotice.status == "sending",
                RetentionNotice.updated_at < now - _ABANDONED_AFTER,
            )
            .values(status="unknown", updated_at=now)
            .returning(RetentionNotice.id)
        ).scalars()
        ids = list(ids)
        self.db.commit()
        return ids
