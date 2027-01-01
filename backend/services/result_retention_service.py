"""Retention of student answers and grades per institution (EXAMCRAFT-301).

Storage limitation (Art. 5(1)(e) GDPR), in two stages per submission:

1. After the *answer* retention the answer contents are emptied: answer text,
   raw import payload, AI rationale and AI aspects. The rows stay, because
   ``grades`` hangs off ``attempt_answers`` with ON DELETE CASCADE. Emptied
   attempts carry ``answers_purged_at`` and are never graded again: an emptied
   answer would otherwise be graded as "handed in blank".
2. After the *grade* retention the whole submission is deleted (attempts,
   answers, grades and grade history follow by cascade). The exam, its
   questions and the student master data stay.

The period starts at the later of exam date and last hand-in, or at the import
if neither is known. Nothing is touched within ``IMPORT_PROTECTION`` of the
last import, so a freshly imported old exam or a typo in the exam date cannot
delete results overnight.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import DateTime, and_, case, cast, exists, func, null, or_, select
from sqlalchemy.orm import Query, Session

from enums import ImportJobStatus, MoodleFeedbackPushStatus, RegradeJobStatus
from models.auth import Institution
from models.exam import Exam
from models.submission import (
    Attempt,
    AttemptAnswer,
    Grade,
    ImportJob,
    MoodleFeedbackPushJob,
    RegradeJob,
    Submission,
)
from services.audit_service import AuditService
from services.grading.llm_grader import LLM_FAILURE_RATIONALE_PREFIXES
from services.student_correction import detach_keys_from_identifier

DEFAULT_ANSWER_RETENTION_DAYS = 365
DEFAULT_GRADE_RETENTION_DAYS = 730
MIN_RETENTION_DAYS = 90
MAX_RETENTION_DAYS = 5 * 365

IMPORT_PROTECTION = timedelta(days=90)
# A shortened period can be taken back before anything is deleted because of it.
SHORTENING_GRACE = timedelta(days=30)
# How far ahead admins are told what will be deleted (email and settings page).
FORECAST_WINDOW = timedelta(days=60)

LOCAL_TIMEZONE = ZoneInfo("Europe/Zurich")
# Start of the nightly run in celery_app.beat_schedule.
PURGE_TIME = time(4, 0)

# Replaces the text of a failed AI grading: the review queue recognises the
# failure by this prefix, without it the placeholder looks like a real 0.
_FAILED_GRADING_RATIONALE = (
    f"{LLM_FAILURE_RATIONALE_PREFIXES[0]} Die Antwort wurde nach Ablauf der "
    "Aufbewahrungsfrist gelöscht. Bitte manuell bewerten."
)

ACTIVE_JOBS = (
    (ImportJob, (ImportJobStatus.QUEUED.value, ImportJobStatus.RUNNING.value)),
    (RegradeJob, (RegradeJobStatus.QUEUED.value, RegradeJobStatus.RUNNING.value)),
    (
        MoodleFeedbackPushJob,
        (
            MoodleFeedbackPushStatus.QUEUED.value,
            MoodleFeedbackPushStatus.PROCESSING.value,
        ),
    ),
)


class RetentionAuditError(RuntimeError):
    """The audit entry could not be written, so nothing was deleted."""


@dataclass(frozen=True)
class RetentionPeriods:
    answer_days: int
    grade_days: int

    def is_valid(self) -> bool:
        return (
            MIN_RETENTION_DAYS
            <= self.answer_days
            <= self.grade_days
            <= MAX_RETENTION_DAYS
        )

    def shortens(self, current: RetentionPeriods) -> bool:
        return (
            self.answer_days < current.answer_days
            or self.grade_days < current.grade_days
        )


@dataclass(frozen=True)
class DueCounts:
    """Submissions past a period. A submission past both counts as result."""

    answers: int
    results: int

    @property
    def total(self) -> int:
        return self.answers + self.results


@dataclass(frozen=True)
class ExamForecast:
    """What the nightly run will delete of one exam within the window."""

    exam_id: int
    counts: DueCounts
    first_deletion: date


@dataclass(frozen=True)
class FirstDeletions:
    """Date of the first deletion per stage over all results, as of today."""

    answers: date | None
    results: date | None


def purge_date(due: datetime) -> date:
    """Day of the first nightly run after ``due``."""
    local = due.astimezone(LOCAL_TIMEZONE)
    late = local.time() >= PURGE_TIME
    return local.date() + timedelta(days=1 if late else 0)


def effective_periods(institution: Institution) -> RetentionPeriods:
    """Configured periods, falling back to the system defaults."""
    answer = institution.answer_retention_days
    grade = institution.grade_retention_days
    return RetentionPeriods(
        answer_days=DEFAULT_ANSWER_RETENTION_DAYS if answer is None else answer,
        grade_days=DEFAULT_GRADE_RETENTION_DAYS if grade is None else grade,
    )


def deletion_active(institution: Institution, now: datetime) -> bool:
    starts = institution.retention_active_from
    return starts is None or starts <= now


class ResultRetentionService:
    def __init__(self, db: Session) -> None:
        self.db = db

    # -- Settings ----------------------------------------------------------

    def apply_periods(
        self, institution: Institution, periods: RetentionPeriods, now: datetime
    ) -> bool:
        """Set the periods; a shortening postpones deletion. Does not commit.

        Returns whether the change is a shortening.
        """
        if not periods.is_valid():
            raise ValueError("retention periods out of bounds")
        shortened = periods.shortens(effective_periods(institution))
        institution.answer_retention_days = periods.answer_days
        institution.grade_retention_days = periods.grade_days
        if shortened:
            earliest = now + SHORTENING_GRACE
            current = institution.retention_active_from
            institution.retention_active_from = (
                earliest if current is None else max(current, earliest)
            )
        return shortened

    def count_due(
        self, institution_id: int, periods: RetentionPeriods, now: datetime
    ) -> DueCounts:
        results = self._due_results(institution_id, periods, now).count()
        answers = self._due_answers(institution_id, periods, now).count()
        return DueCounts(answers=answers, results=results)

    # -- Forecast ----------------------------------------------------------

    def forecast(self, institution: Institution, now: datetime) -> list[ExamForecast]:
        """Per exam, what is deleted within ``FORECAST_WINDOW``, soonest first.

        Includes what is due already. A running job only delays a deletion, so
        unlike in the purge it does not count here.
        """
        horizon = now + FORECAST_WINDOW
        due = self._due_dates(institution, now)
        whole = due.c.results_at < horizon
        answers = and_(due.c.answers_at < horizon, ~whole)
        first = func.min(func.least(due.c.answers_at, due.c.results_at))
        rows = (
            self.db.query(
                due.c.exam_id,
                func.count().filter(answers),
                func.count().filter(whole),
                first,
            )
            .filter(or_(answers, whole))
            .group_by(due.c.exam_id)
            .order_by(first, due.c.exam_id)
        )
        return [
            ExamForecast(exam_id, DueCounts(answers=a, results=r), purge_date(at))
            for exam_id, a, r, at in rows
        ]

    def first_deletions(
        self, institution: Institution, now: datetime
    ) -> FirstDeletions:
        due = self._due_dates(institution, now)
        answers, results = self.db.query(
            func.min(due.c.answers_at), func.min(due.c.results_at)
        ).one()
        return FirstDeletions(
            answers=None if answers is None else purge_date(answers),
            results=None if results is None else purge_date(results),
        )

    def _due_dates(self, institution: Institution, now: datetime):
        """When each submission loses its answers and when it is deleted.

        Never in the past: what is overdue goes with the next run.
        ``answers_at`` is NULL once the answers are emptied.
        """
        periods = effective_periods(institution)
        start = self._period_start()
        # GREATEST ignores NULL, i.e. an institution without a start date.
        earliest = (
            self._last_import() + IMPORT_PROTECTION,
            institution.retention_active_from,
            now,
        )
        unpurged = exists().where(
            Attempt.submission_id == Submission.id,
            Attempt.answers_purged_at.is_(None),
        )
        return (
            self.db.query(
                Submission.exam_id,
                func.greatest(
                    start + timedelta(days=periods.grade_days), *earliest
                ).label("results_at"),
                case(
                    (
                        unpurged,
                        func.greatest(
                            start + timedelta(days=periods.answer_days), *earliest
                        ),
                    ),
                ).label("answers_at"),
            )
            .join(Exam, Exam.id == Submission.exam_id)
            .filter(Exam.institution_id == institution.id)
            .subquery()
        )

    # -- Purge -------------------------------------------------------------

    def purge_batch(self, institution_id: int, batch: int) -> DueCounts:
        """Purge up to ``batch`` submissions per stage and commit with the audit entry.

        The institution row is share-locked, so a period changed at the same
        time either applies to this batch or waits for it.
        """
        now = datetime.now(timezone.utc)
        institution = (
            self.db.query(Institution)
            .filter(Institution.id == institution_id)
            .populate_existing()
            .with_for_update(read=True)
            .one_or_none()
        )
        if institution is None or not deletion_active(institution, now):
            self.db.rollback()
            return DueCounts(answers=0, results=0)

        periods = effective_periods(institution)
        result_ids = self._lock(self._due_results(institution_id, periods, now), batch)
        if result_ids:
            self.db.query(Submission).filter(Submission.id.in_(result_ids)).delete(
                synchronize_session=False
            )
        answer_ids = self._lock(self._due_answers(institution_id, periods, now), batch)
        if answer_ids:
            self._empty_answers(answer_ids, now)

        done = DueCounts(answers=len(answer_ids), results=len(result_ids))
        if not done.total:
            self.db.rollback()
            return done

        # Counts only: no student, exam or submission id.
        entry = AuditService.log_action(
            self.db,
            action=AuditService.ACTION_PURGE_EXPIRED_RESULTS,
            resource_type=AuditService.RESOURCE_INSTITUTION,
            resource_id=str(institution_id),
            additional_data={
                "answers_emptied": done.answers,
                "results_deleted": done.results,
                "answer_retention_days": periods.answer_days,
                "grade_retention_days": periods.grade_days,
            },
            commit=True,
        )
        if entry is None:
            # log_action has rolled back, which also undid the deletion.
            raise RetentionAuditError(f"institution {institution_id}")
        return done

    def _empty_answers(self, submission_ids: list[int], now: datetime) -> None:
        # First: it needs the answers.
        detach_keys_from_identifier(self.db, submission_ids)
        attempt_ids = select(Attempt.id).where(
            Attempt.submission_id.in_(submission_ids),
            Attempt.answers_purged_at.is_(None),
        )
        answer_ids = select(AttemptAnswer.id).where(
            AttemptAnswer.attempt_id.in_(attempt_ids)
        )
        # null() writes SQL NULL; None would store the JSON value ``null``.
        self.db.query(Grade).filter(Grade.attempt_answer_id.in_(answer_ids)).update(
            {
                Grade.llm_rationale: case(
                    (
                        and_(
                            Grade.llm_confidence == 0,
                            or_(
                                *(
                                    Grade.llm_rationale.startswith(prefix)
                                    for prefix in LLM_FAILURE_RATIONALE_PREFIXES
                                )
                            ),
                        ),
                        _FAILED_GRADING_RATIONALE,
                    ),
                    else_=None,
                ),
                Grade.llm_matched_aspects: null(),
                Grade.llm_missing_aspects: null(),
            },
            synchronize_session=False,
        )
        self.db.query(AttemptAnswer).filter(
            AttemptAnswer.attempt_id.in_(attempt_ids)
        ).update({AttemptAnswer.given_answer: None}, synchronize_session=False)
        # Last: the marker is what the two sub-selects above filter on.
        self.db.query(Attempt).filter(
            Attempt.submission_id.in_(submission_ids),
            Attempt.answers_purged_at.is_(None),
        ).update(
            {Attempt.raw_payload: null(), Attempt.answers_purged_at: now},
            synchronize_session=False,
        )

    # -- Selection ---------------------------------------------------------

    def _lock(self, query: Query, batch: int) -> list[int]:
        """Lock up to ``batch`` submissions with their grades.

        Submissions with a grade locked elsewhere are left for the next run.
        Grading locks the grade first and the submission second, so waiting for
        a grade here could deadlock.
        """
        ids = [
            row[0]
            for row in query.order_by(Submission.id)
            .limit(batch)
            .with_for_update(of=Submission, skip_locked=True)
            .all()
        ]
        if not ids:
            return ids
        grades = (
            self.db.query(Grade.id, Attempt.submission_id)
            .join(AttemptAnswer, AttemptAnswer.id == Grade.attempt_answer_id)
            .join(Attempt, Attempt.id == AttemptAnswer.attempt_id)
            .filter(Attempt.submission_id.in_(ids))
        )
        locked = {
            row[0] for row in grades.with_for_update(of=Grade, skip_locked=True).all()
        }
        busy = {
            submission_id
            for grade_id, submission_id in grades.all()
            if grade_id not in locked
        }
        return [id_ for id_ in ids if id_ not in busy]

    def _due_results(
        self, institution_id: int, periods: RetentionPeriods, now: datetime
    ) -> Query:
        return self._past(institution_id, periods.grade_days, now)

    def _due_answers(
        self, institution_id: int, periods: RetentionPeriods, now: datetime
    ) -> Query:
        """Past the answer period, not yet past the grade period, not yet emptied."""
        unpurged = exists().where(
            Attempt.submission_id == Submission.id,
            Attempt.answers_purged_at.is_(None),
        )
        return self._past(institution_id, periods.answer_days, now).filter(
            unpurged,
            self._period_start() >= now - timedelta(days=periods.grade_days),
        )

    @staticmethod
    def _last_import():
        newest = (
            select(func.max(Attempt.created_at))
            .where(Attempt.submission_id == Submission.id)
            .correlate(Submission)
            .scalar_subquery()
        )
        return func.coalesce(newest, Submission.created_at)

    @classmethod
    def _period_start(cls):
        last_hand_in = (
            select(func.max(Attempt.submitted_at))
            .where(Attempt.submission_id == Submission.id)
            .correlate(Submission)
            .scalar_subquery()
        )
        # GREATEST ignores NULL in Postgres and is NULL only if both are.
        return func.coalesce(
            func.greatest(cast(Exam.exam_date, DateTime(timezone=True)), last_hand_in),
            cls._last_import(),
        )

    def _past(self, institution_id: int, days: int, now: datetime) -> Query:
        job_running = or_(
            *(
                exists().where(and_(job.exam_id == Exam.id, job.status.in_(statuses)))
                for job, statuses in ACTIVE_JOBS
            )
        )
        return (
            self.db.query(Submission.id)
            .join(Exam, Exam.id == Submission.exam_id)
            .filter(
                Exam.institution_id == institution_id,
                self._period_start() < now - timedelta(days=days),
                self._last_import() < now - IMPORT_PROTECTION,
                ~job_running,
            )
        )


def question_has_purged_answers(
    db: Session, exam_question_id: int, answer_id: int | None = None
) -> bool:
    """Whether answers to this position (or this one) were emptied.

    They cannot be re-graded.
    """
    return (
        db.query(AttemptAnswer.id)
        .join(Attempt, Attempt.id == AttemptAnswer.attempt_id)
        .filter(
            AttemptAnswer.exam_question_id == exam_question_id,
            Attempt.answers_purged_at.isnot(None),
            *([] if answer_id is None else [AttemptAnswer.id == answer_id]),
        )
        .first()
        is not None
    )
