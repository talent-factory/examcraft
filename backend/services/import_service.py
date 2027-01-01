"""ImportService: 8-step pipeline for results import.

Source-agnostic via the driver registry. Pipeline:

1. Driver loads source → ``ImportPayload``
2. Validate against exam (every ``exam_question_id`` belongs to the exam)
3. Idempotency check via ``(submission_id, source, source_attempt_id)``
   (per exam+student; TF-500 — was institution-wide and collided across exams)
4. Upsert students via ``(institution_id, external_id)``
5. Persist attempts + answers in a transaction
6. Submission aggregation → ``graded_attempt_id`` per ``scoring_strategy``
7. ``GradingService.grade_submission`` runs deterministic grading
8. Update ``import_jobs`` (rows_processed, rows_failed, error_log,
   status)

Failure semantics: any exception inside the pipeline triggers a session
rollback before the job row is updated and committed, so partial inserts
never leak into ``submissions``/``attempts``/``grades`` while the job
itself reports ``failed``.
"""

from __future__ import annotations

import logging
import re
import traceback
import uuid
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any, Mapping

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import func as sa_func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, joinedload

from database import SessionLocal
from enums import (
    ImportJobStatus,
    ScoringStrategy,
    SubmissionGradeStatus,
)
from models.exam import Exam, ExamQuestion
from models.student import Student, StudentClass, StudentClassMembership
from models.submission import (
    Attempt,
    AttemptAnswer,
    ImportJob,
    Submission,
)
from services.audit_service import AuditService
from services.grading_service import GradingService
from services.import_drivers import (
    BaseImportDriver,
    ImportDriverError,
    ImportPayload,
    ImportRowError,
    MoodleApiDriver,
    MoodleJsonDriver,
)


logger = logging.getLogger(__name__)

# Sentinel so _update_import_progress can distinguish "leave column unchanged"
# from an explicit value (None is not a valid progress value here).
_UNSET = object()


# Constraint names whose violation indicates a benign idempotency race
# (concurrent imports racing on the same attempt). Anything else from
# IntegrityError is a real bug and must be surfaced as a row error.
_BENIGN_RACE_CONSTRAINTS = frozenset(
    {
        "uq_attempts_submission_number",
        # TF-500: per-submission idempotency key (was institution-wide).
        "uq_attempts_submission_source_attempt_id",
    }
)


def job_failure_code(exc: BaseException) -> tuple[str, dict[str, Any], str]:
    """``(code, params, diagnostic)`` for an exception that ended an import job.

    Shared by ``ImportService._fail_job`` and the Celery task's terminal
    failure write, so both record the same code for the same cause. The
    ``diagnostic`` is the raw text for the log and the DB row; only the code
    reaches the response (TF-971). A driver error keeps its own code — the
    async commit re-runs the parse and can fail exactly like the preview.
    """
    if isinstance(exc, ImportDriverError):
        return exc.code, dict(exc.params), exc.log_message
    diagnostic = f"{type(exc).__name__}: {exc}"
    if isinstance(exc, SQLAlchemyError):
        return "submissions_import_database_error", {}, diagnostic
    if isinstance(exc, SoftTimeLimitExceeded):
        return "submissions_import_timeout", {}, diagnostic
    return "submissions_import_internal_error", {}, diagnostic


class ImportValidationError(ImportDriverError):
    """Hard failure validating the payload against the exam.

    Same shape as ``ImportDriverError`` (code + log message + params), a
    subclass rather than a sibling so a caller that only wants "the
    import refused the source" can catch one type. The endpoints still
    catch them separately, because the two map to different statuses:
    a driver error is a 400 (the source could not be read), a validation
    error a 422 (it was read and does not fit this exam).

    It used to carry an ``issues`` list of per-row sentences. Those
    sentences were built from internal identifiers — «Attempt #0 (s123):
    AttemptAnswer referenziert exam_question_id 42 — nicht in Prüfung 7»
    — which named rows of our own schema and told a teacher nothing they
    could act on. The list now goes to the log, and the response carries
    the count instead (TF-773 PR 2c).
    """


class UnknownDriverError(ImportValidationError):
    """Driver name does not match any registered driver."""


class ImportService:
    """Orchestrates preview + commit + grading."""

    # MappingProxyType makes the registry read-only — callers cannot
    # mutate it at runtime (tests included).
    DRIVERS: Mapping[str, BaseImportDriver] = MappingProxyType(
        {
            MoodleJsonDriver.name: MoodleJsonDriver(),
            MoodleApiDriver.name: MoodleApiDriver(),
        }
    )

    def __init__(self, db: Session) -> None:
        self.db = db
        self.grading_service = GradingService(db)

    def preview(
        self,
        *,
        exam: Exam,
        driver_name: str,
        source: bytes | str,
    ) -> ImportPayload:
        """Steps 1+2: parse + validate, no persistence."""
        driver = self._get_driver(driver_name)
        payload = driver.parse(source, exam=exam, db=self.db)
        self._validate_payload(payload, exam)
        return payload

    def create_queued_job(
        self,
        *,
        exam: Exam,
        driver_name: str,
        triggered_by: int | None,
        source_metadata: dict[str, Any] | None = None,
    ) -> ImportJob:
        """Pre-create a committed ``ImportJob`` in ``queued`` state.

        Async callers (the Celery import task) reuse this exact row by passing
        its id to :meth:`commit` as ``import_job_id`` — ``commit`` flips it to
        ``running`` in place, so no duplicate job is produced and the polling
        client has a stable job id the instant the request returns. No parsing
        or grading happens here.
        """
        job = ImportJob(
            institution_id=exam.institution_id,
            exam_id=exam.id,
            driver_name=driver_name,
            status=ImportJobStatus.QUEUED.value,
            rows_processed=0,
            rows_failed=0,
            error_log=[],
            source_metadata=source_metadata or {},
            triggered_by=triggered_by,
        )
        self.db.add(job)
        self.db.commit()
        self.db.refresh(job)
        return job

    def commit(
        self,
        *,
        exam: Exam,
        driver_name: str,
        source: bytes | str,
        triggered_by: int | None,
        source_metadata: dict[str, Any] | None = None,
        import_job_id: int | None = None,
        retry_on: tuple[type[Exception], ...] = (),
    ) -> ImportJob:
        """Full pipeline: parse → validate → persist → grade → aggregate.

        Transaction model: the job row is committed first so it survives
        any failure with diagnostic state. The pipeline runs inside a
        nested-savepoint tree (one outer SAVEPOINT plus per-row inner
        ones in ``_upsert_students`` / ``_persist_attempts``). On any
        exception the outer savepoint rolls back, then ``_fail_job``
        mutates the already-committed job row in-place and the next
        commit flushes that mutation.

        ``import_job_id``: if given, reuse the existing row instead of
        creating one. Used by Celery callers so a transient-error retry
        does not produce duplicate ``ImportJob`` rows. Caller is
        responsible for creating the row in ``QUEUED``/``RUNNING`` state
        and matching ``institution_id``/``exam_id`` — mismatches raise.

        ``retry_on``: errors after which the caller runs the job again. The job
        then goes back to ``QUEUED`` instead of ``FAILED``: an ended job would
        let a student be erased whom the next run creates again
        (EXAMCRAFT-410).
        """
        driver = self._get_driver(driver_name)

        if import_job_id is not None:
            job = (
                self.db.query(ImportJob)
                .filter(ImportJob.id == import_job_id)
                .one_or_none()
            )
            if job is None:
                raise ImportValidationError(
                    "submissions_import_internal_error",
                    f"ImportJob {import_job_id} nicht gefunden",
                )
            if job.exam_id != exam.id or job.institution_id != exam.institution_id:
                raise ImportValidationError(
                    "submissions_import_internal_error",
                    f"ImportJob {import_job_id} gehört nicht zu Exam {exam.id}",
                )
            # Reset for the retry: a previous attempt may have left
            # status/aggregates from a failed run.
            job.status = ImportJobStatus.RUNNING.value
            job.started_at = datetime.now(timezone.utc)
            job.finished_at = None
            job.rows_processed = 0
            job.rows_failed = 0
            job.error_log = []
            # TF-428: reset progress too, else the UI shows the previous run's
            # "n/total" until grading restarts and overwrites it.
            job.graded_total = None
            job.graded_done = 0
        else:
            job = ImportJob(
                institution_id=exam.institution_id,
                exam_id=exam.id,
                driver_name=driver_name,
                status=ImportJobStatus.RUNNING.value,
                rows_processed=0,
                rows_failed=0,
                error_log=[],
                source_metadata=source_metadata or {},
                triggered_by=triggered_by,
                started_at=datetime.now(timezone.utc),
            )
            self.db.add(job)
        self.db.commit()  # Job survives failures so the operator sees it.
        self.db.refresh(job)

        try:
            with self.db.begin_nested():  # SAVEPOINT: rolls back on failure
                payload = driver.parse(source, exam=exam, db=self.db)
                self._validate_payload(payload, exam)

                students_by_external_id = self._upsert_students(
                    payload, institution_id=exam.institution_id
                )
                self._ensure_not_ended(job)
                # TF-336: auto-attach students to classes based on the
                # driver-supplied ``class_hint``. Missing classes are
                # created on the fly; existing memberships are kept.
                self._attach_class_memberships(
                    payload=payload,
                    institution_id=exam.institution_id,
                    students_by_external_id=students_by_external_id,
                )
                touched_submissions = self._persist_attempts(
                    payload=payload,
                    exam=exam,
                    students_by_external_id=students_by_external_id,
                    job=job,
                )

                grading_failures = self._grade_touched_submissions(
                    touched_submissions, job=job
                )

                self._finalise_job(job, payload, grading_failures=grading_failures)
        except (ImportDriverError, ImportValidationError) as exc:
            self._fail_job(job, exc, step="validate")
            self.db.commit()
            raise
        except Exception as exc:
            logger.exception("ImportService.commit unexpectedly failed")
            retry = isinstance(exc, retry_on)
            if retry:
                self.db.refresh(job, with_for_update=True)
                if job.status != ImportJobStatus.RUNNING.value:
                    # Ended by the watchdog meanwhile, and it stays ended.
                    self.db.commit()
                    raise
            self._fail_job(job, exc, step="pipeline")
            if retry:
                job.status = ImportJobStatus.QUEUED.value
                job.finished_at = None
            self.db.commit()
            raise

        self.db.commit()
        self.db.refresh(job)

        # TF-501: best-effort audit trail for import *creation* (counterpart
        # to the fail-closed delete_result_import). The job is already durably
        # committed above, so a failing audit write must never roll back or
        # block the import — it is swallowed inside the helper.
        self._log_import_audit(
            job, exam=exam, driver_name=driver_name, triggered_by=triggered_by
        )
        return job

    def _ensure_not_ended(self, job: ImportJob) -> None:
        """Stop if the watchdog has ended the job while it was working.

        Since then a student may have been erased whom this run has just
        created again (EXAMCRAFT-410). Call it after ``_upsert_students``: from
        there on the students cannot be erased, the existing ones are locked
        and the new ones not visible yet.
        """
        status = self.db.query(ImportJob.status).filter(ImportJob.id == job.id).scalar()
        if status != ImportJobStatus.RUNNING.value:
            raise ImportValidationError(
                "submissions_import_interrupted",
                f"ImportJob {job.id} wurde inzwischen beendet ({status})",
            )

    def _log_import_audit(
        self,
        job: ImportJob,
        *,
        exam: Exam,
        driver_name: str,
        triggered_by: int | None,
    ) -> None:
        """Persist a best-effort ``create_result_import`` audit entry.

        Called only after the import has been durably committed. The audit
        ``status`` mirrors ``job.status`` rather than always claiming
        success: a ``FAILED`` job persisted zero rows, so it is audited as
        a failure, while ``SUCCEEDED``/``PARTIAL`` both created at least
        some student PII and are audited as success. The ``try`` guards
        against unexpected raises (e.g. during argument construction, or
        any raise from ``log_action`` itself, though its own body already
        swallows its exceptions) so a committed import is never undone by
        an audit failure. The job itself stays in ``import_jobs``
        regardless, until the retention sweep removes it (EXAMCRAFT-369).
        """
        audit_status = (
            AuditService.STATUS_FAILURE
            if job.status == ImportJobStatus.FAILED.value
            else AuditService.STATUS_SUCCESS
        )
        try:
            AuditService.log_action(
                db=self.db,
                action=AuditService.ACTION_CREATE_RESULT_IMPORT,
                status=audit_status,
                user_id=triggered_by,
                resource_type=AuditService.RESOURCE_EXAM,
                resource_id=exam.id,
                additional_data={
                    "import_job_id": job.id,
                    "driver_name": driver_name,
                    "job_status": job.status,
                    "rows_processed": job.rows_processed,
                    "rows_failed": job.rows_failed,
                },
            )
        except Exception:
            # Logged at error level (not warning) so this reaches Sentry the
            # same way log_action's own internal failure path does — a
            # swallowed audit failure must still be observable, not silent.
            error_id = uuid.uuid4().hex
            logger.error(
                "TF-501: audit log for import_job %s could not be written "
                "[error_id=%s]",
                job.id,
                error_id,
                exc_info=True,
            )

    @classmethod
    def _get_driver(cls, name: str) -> BaseImportDriver:
        try:
            return cls.DRIVERS[name]
        except KeyError as exc:
            raise UnknownDriverError(
                "submissions_import_driver_unknown",
                f"Unbekannter Driver '{name}'. Verfügbar: {sorted(cls.DRIVERS)}",
            ) from exc

    @staticmethod
    def _validate_payload(payload: ImportPayload, exam: Exam) -> None:
        """Collect every invalid-reference at once — operators want to
        fix the export in one round, not chase failures one-by-one.

        "Collect" now means "log": the per-reference sentences name rows of
        our own schema, so the response carries their count and the exam,
        not the list (TF-773 PR 2c).
        """
        if payload.exam_id != exam.id:
            # A driver that built the payload for a different exam is a
            # programming error, not something the teacher chose wrongly —
            # generic code, real numbers in the log.
            raise ImportValidationError(
                "submissions_import_internal_error",
                f"Payload-exam_id {payload.exam_id} != exam.id {exam.id}",
            )

        # Fail loud on an empty source: nothing parsed at all — no attempts AND
        # no error rows (wrong export, empty Moodle session). Such a payload
        # would otherwise reach _finalise_job as status=succeeded /
        # rows_processed=0 — a hollow green "0 verarbeitet" success
        # indistinguishable from a real import (same misleading-success class
        # as the TF-500 cross-exam bug). Reject it here so the job is recorded
        # as failed with a readable reason. (An all-rows-invalid source has
        # payload.errors and already fails correctly via the row-error path.)
        if not payload.attempts and not payload.errors:
            raise ImportValidationError(
                "submissions_import_no_attempts",
                "Quelldatei enthält keine Versuche — nichts zu importieren.",
            )

        valid_question_ids = {q.id for q in exam.questions}
        issues: list[str] = []
        for attempt_idx, attempt in enumerate(payload.attempts):
            for answer in attempt.answers:
                if answer.exam_question_id not in valid_question_ids:
                    # No `attempt.student_external_id` here — for the primary
                    # driver that value is the student's e-mail address, and
                    # this sentence goes straight to the application log
                    # (below). attempt_idx + exam_question_id are enough to
                    # diagnose the export without putting personal data in
                    # log storage/forwarding (TF-773 PR 2c review).
                    issues.append(
                        f"Attempt #{attempt_idx}: AttemptAnswer referenziert "
                        f"exam_question_id {answer.exam_question_id} — "
                        f"nicht in Prüfung {exam.id}"
                    )
        if issues:
            # The per-issue sentences name attempts and question rows of our
            # own schema. They are what an operator needs to diagnose the
            # export and exactly what a teacher cannot use, so they go to the
            # log; the response says how many answers missed and which exam
            # was meant.
            logger.warning(
                "Payload passt nicht zur Prüfung %s — %d Treffer: %s",
                exam.id,
                len(issues),
                " | ".join(issues[:20]),
            )
            raise ImportValidationError(
                "submissions_import_exam_mismatch",
                f"{len(issues)} Antworten verweisen auf Fragen ausserhalb "
                f"von Prüfung {exam.id}",
                count=len(issues),
            )

    def _upsert_students(
        self, payload: ImportPayload, *, institution_id: int
    ) -> dict[str, Student]:
        external_ids = [s.external_id for s in payload.students]
        if not external_ids:
            return {}

        existing = (
            self.db.query(Student)
            .filter(
                Student.institution_id == institution_id,
                Student.external_id.in_(external_ids),
            )
            # Otherwise a student without results could be deleted or get another
            # identifier before the first row that refers to them is inserted.
            .populate_existing()
            .with_for_update(read=True, key_share=True)
            .all()
        )
        result: dict[str, Student] = {s.external_id: s for s in existing}
        missing_names: dict[int, str] = {}

        for ref in payload.students:
            if ref.external_id in result:
                # Existing student: only fill display_name when blank
                # (preserve teacher edits — Lehrperson hat Vorrang).
                student = result[ref.external_id]
                if not student.display_name and ref.display_name:
                    missing_names[student.id] = ref.display_name
                continue

            # SAVEPOINT-protected insert: another concurrent import for
            # the same (institution_id, external_id) can race past our
            # SELECT above. On IntegrityError we roll back the savepoint
            # and refetch the row the other transaction inserted, locked as
            # above. It may be gone again by then, so the insert is repeated.
            for attempts_left in (2, 1, 0):
                try:
                    with self.db.begin_nested():
                        student = Student(
                            institution_id=institution_id,
                            external_id=ref.external_id,
                            display_name=ref.display_name,
                        )
                        self.db.add(student)
                        self.db.flush()
                    break
                except IntegrityError:
                    student = (
                        self.db.query(Student)
                        .filter(
                            Student.institution_id == institution_id,
                            Student.external_id == ref.external_id,
                        )
                        .populate_existing()
                        .with_for_update(read=True, key_share=True)
                        .one_or_none()
                    )
                    if student is not None:
                        break
                    if not attempts_left:
                        raise
            result[ref.external_id] = student

        self.db.flush()
        self._fill_missing_names(missing_names, result)
        return result

    def _fill_missing_names(
        self, names: dict[int, str], students: dict[str, Student]
    ) -> None:
        """The database checks again that the name is blank: someone may have
        entered it since it was read, and their value takes precedence."""
        by_id = {s.id: s for s in students.values()}
        # Same order in every import, so two of them cannot block each other.
        for student_id, name in sorted(names.items()):
            self.db.query(Student).filter(
                Student.id == student_id,
                or_(Student.display_name.is_(None), Student.display_name == ""),
            ).update({Student.display_name: name}, synchronize_session=False)
            self.db.refresh(by_id[student_id], ["display_name"])

    def _attach_class_memberships(
        self,
        *,
        payload: ImportPayload,
        institution_id: int,
        students_by_external_id: dict[str, Student],
    ) -> None:
        """Auto-attach students to a ``StudentClass`` per ``class_hint``.

        Idempotent: existing memberships (or pre-existing classes with
        the same name in the institution) are reused. A missing class is
        created. Per-student errors degrade to ``payload.warnings`` so
        one bad row never aborts the whole import.

        We trim and treat empty strings as None to defend against the
        Moodle locale exports that fill the column with whitespace.
        """
        hint_map: dict[str, list[Student]] = {}
        for ref in payload.students:
            hint = (ref.class_hint or "").strip()
            if not hint:
                continue
            student = students_by_external_id.get(ref.external_id)
            if student is None:
                continue
            hint_map.setdefault(hint, []).append(student)

        if not hint_map:
            return

        existing_classes = {
            cls.name: cls
            for cls in (
                self.db.query(StudentClass)
                .filter(
                    StudentClass.institution_id == institution_id,
                    StudentClass.name.in_(list(hint_map)),
                )
                .all()
            )
        }

        # Pre-load existing memberships to avoid one SELECT per student.
        student_ids = {s.id for students in hint_map.values() for s in students}
        existing_memberships: set[tuple[int, int]] = set()
        if student_ids and existing_classes:
            class_ids = [c.id for c in existing_classes.values()]
            rows = (
                self.db.query(
                    StudentClassMembership.student_id,
                    StudentClassMembership.class_id,
                )
                .filter(
                    StudentClassMembership.student_id.in_(student_ids),
                    StudentClassMembership.class_id.in_(class_ids),
                )
                .all()
            )
            existing_memberships = {(row.student_id, row.class_id) for row in rows}

        classes_created = 0
        members_added = 0
        for class_name, students in hint_map.items():
            student_class = existing_classes.get(class_name)
            if student_class is None:
                # Race-safe class insert: another concurrent import may
                # have created the same class name in the same
                # institution between our SELECT above and this INSERT.
                try:
                    with self.db.begin_nested():
                        student_class = StudentClass(
                            institution_id=institution_id,
                            name=class_name,
                        )
                        self.db.add(student_class)
                        self.db.flush()
                except IntegrityError:
                    student_class = (
                        self.db.query(StudentClass)
                        .filter(
                            StudentClass.institution_id == institution_id,
                            StudentClass.name == class_name,
                        )
                        .one()
                    )
                else:
                    classes_created += 1
                existing_classes[class_name] = student_class

            for student in students:
                key = (student.id, student_class.id)
                if key in existing_memberships:
                    continue
                try:
                    with self.db.begin_nested():
                        self.db.add(
                            StudentClassMembership(
                                student_id=student.id,
                                class_id=student_class.id,
                            )
                        )
                        self.db.flush()
                except IntegrityError:
                    # Same race window as above — another import added
                    # the membership; nothing to do.
                    continue
                existing_memberships.add(key)
                members_added += 1

        self.db.flush()
        if classes_created or members_added:
            payload.warnings.append(
                f"Klassen-Zuordnung: {classes_created} Klasse(n) angelegt, "
                f"{members_added} Mitgliedschaft(en) ergänzt"
            )

    def _persist_attempts(
        self,
        *,
        payload: ImportPayload,
        exam: Exam,
        students_by_external_id: dict[str, Student],
        job: ImportJob,
    ) -> list[Submission]:
        """Persist new attempts + answers; return touched submissions.

        Idempotent on ``(submission_id, source, source_attempt_id)``
        (per exam+student; TF-500): a known attempt is skipped (no
        update). The dedup lookup is exam-scoped — see
        ``_load_existing_source_ids``. Skips and unexpected
        IntegrityErrors are surfaced as ``payload.errors`` so they show
        up on the import job rather than vanishing silently.

        Side effect: increments ``payload.attempts_persisted`` for every
        attempt that actually reached the DB (excluding idempotency
        skips and per-row failures). The job summary reports this
        count instead of ``len(payload.attempts)`` so operators see
        what was written, not what was parsed.
        """
        if not payload.attempts:
            return []

        # In this order: the retention run may replace a key in between.
        existing_source_ids = self._load_existing_source_ids(payload, exam=exam)
        existing_source_ids |= self._load_purged_source_ids(
            payload, exam=exam, students_by_external_id=students_by_external_id
        )
        submissions_by_student: dict[int, Submission] = {}
        touched_submissions: dict[int, Submission] = {}
        attempts_persisted = 0
        attempts_skipped_idempotent = 0

        for record_idx, attempt_record in enumerate(payload.attempts, start=1):
            student = students_by_external_id.get(attempt_record.student_external_id)
            if student is None:
                # Indicates a bug in _upsert_students — surface loudly so
                # the operator notices rather than letting the row vanish.
                # No `student_external_id` (the student's e-mail for the
                # primary driver) in either message: the log line reaches
                # log storage/forwarding, and `reason` is stored in the
                # job's `error_log` — `record_idx` identifies the row
                # without it (TF-773 PR 2c review). The client gets the
                # translation of `code`, not `reason` (EXAMCRAFT-68).
                logger.error(
                    "ImportService: student not found after upsert "
                    "(attempt #%s) — recording error and continuing",
                    record_idx,
                )
                payload.errors.append(
                    ImportRowError(
                        row_index=record_idx,
                        reason=(
                            f"Student (Attempt #{record_idx}) konnte nicht "
                            "angelegt/gefunden werden"
                        ),
                        code="submissions_import_row_student_missing",
                    )
                )
                continue

            source_attempt_id = attempt_record.source_attempt_id
            if (
                source_attempt_id
                and (payload.driver_name, source_attempt_id) in existing_source_ids
            ):
                attempts_skipped_idempotent += 1
                continue  # Idempotency: attempt already imported

            submission = self._get_or_create_submission(
                exam=exam,
                student=student,
                cache=submissions_by_student,
            )

            try:
                with self.db.begin_nested():
                    attempt = Attempt(
                        submission_id=submission.id,
                        institution_id=exam.institution_id,
                        attempt_number=attempt_record.attempt_number,
                        started_at=attempt_record.started_at,
                        submitted_at=attempt_record.submitted_at,
                        source=payload.driver_name,
                        source_attempt_id=source_attempt_id,
                        raw_payload=attempt_record.raw_payload,
                    )
                    self.db.add(attempt)
                    self.db.flush()  # attempt.id for AttemptAnswer FK
            except IntegrityError as exc:
                constraint = self._extract_constraint_name(exc)
                # Idempotency races on the two unique constraints are
                # benign — a concurrent commit already inserted the row.
                # Anything else (NOT NULL, FK, future CHECK, length
                # overflow on source_attempt_id, …) is a real bug: log
                # the constraint name AND surface the row error.
                if constraint in _BENIGN_RACE_CONSTRAINTS:
                    logger.info(
                        "Idempotency race on %s for attempt #%s — skipped",
                        constraint,
                        record_idx,
                    )
                    attempts_skipped_idempotent += 1
                    continue
                logger.exception(
                    "Unexpected IntegrityError persisting attempt #%s (constraint=%s)",
                    record_idx,
                    constraint or "?",
                )
                # The constraint name is in the log line above; the row entry
                # carries only the code, because its ``reason`` used to reach
                # the teacher's screen verbatim (TF-971).
                payload.errors.append(
                    ImportRowError(
                        row_index=record_idx,
                        reason="DB-Fehler beim Persistieren des Attempts",
                        code="submissions_import_row_persist_failed",
                    )
                )
                continue

            for answer_record in attempt_record.answers:
                answer = AttemptAnswer(
                    attempt_id=attempt.id,
                    exam_question_id=answer_record.exam_question_id,
                    given_answer=answer_record.given_answer,
                    moodle_points_awarded=answer_record.moodle_points_awarded,
                )
                self.db.add(answer)

            touched_submissions[submission.id] = submission
            attempts_persisted += 1

        self.db.flush()

        # Stash counts on the payload so _finalise_job can report
        # actually-persisted rows rather than parsed-rows.
        payload.attempts_persisted = attempts_persisted
        payload.attempts_skipped_idempotent = attempts_skipped_idempotent

        return list(touched_submissions.values())

    def _set_max_points(self, submissions: list[Submission]) -> None:
        """Store the points of the exam, also for a submission whose grading fails.

        After the model calls, because the lock on the submissions lasts until
        the end of the import: a teacher who reviews one of them would have to
        wait all that time. All are locked at once, so that the import cannot
        block itself and a review mutually (EXAMCRAFT-439).
        """
        if not submissions:
            return
        self.grading_service.lock_submissions([s.id for s in submissions])
        max_total = (
            self.db.query(sa_func.coalesce(sa_func.sum(ExamQuestion.points), 0.0))
            .filter(ExamQuestion.exam_id == submissions[0].exam_id)
            .scalar()
            or 0.0
        )
        for submission in submissions:
            submission.total_points_max = max_total
        self.db.flush()

    def _grade_touched_submissions(
        self, submissions: list[Submission], *, job: ImportJob
    ) -> list[tuple[int, str, str]]:
        """Grade each submission, isolating per-submission failures.

        One bad submission must not roll back the whole import — record
        the failure on the job and continue with the next.

        Marks failed submissions with ``IMPORT_GRADING_FAILED`` so the
        UI can render a red banner instead of "0 / N points,
        pending_review" — which reads as "awaiting LLM" and would
        silently mask the real failure.

        Returns ``(submission_id, diagnostic, traceback)`` per failure so
        the import-job error_log carries the full stack for operator/DB
        triage — ``_finalise_job`` turns this into the translated
        ``submissions_import_grading_failed`` code for the response;
        ``diagnostic``/``traceback`` never reach
        the client (see ``_finalise_job``).
        """
        failures: list[tuple[int, str, str]] = []
        submission_ids = [submission.id for submission in submissions]
        # TF-428: grade all open-ended answers in parallel up front — pure,
        # network-bound LLM calls, no DB — then persist serially below. This
        # collapses the dominant serial-LLM cost (free-text grading scales with
        # students × open-ended questions) without changing the per-submission
        # savepoint / partial-failure semantics.
        precomputed = self.grading_service.precompute_open_ended_outcomes(
            submission_ids
        )
        self._set_max_points(submissions)
        total = len(submissions)
        self._update_import_progress(job.id, graded_total=total, graded_done=0)
        # Throttle the live progress writes: each one is its own short
        # transaction, so for a large import we cap the chatter at ~50 updates
        # (plus the terminal one) rather than one per submission. The dominant
        # cost is the LLM grading anyway — sub-percent progress granularity is
        # not worth a DB round-trip per student.
        progress_step = max(1, total // 50)
        done = 0
        for submission in submissions:
            try:
                with self.db.begin_nested():
                    self.grading_service.grade_submission(
                        submission.id, precomputed_open_ended=precomputed
                    )
            except Exception as exc:
                if not isinstance(exc, SQLAlchemyError):
                    # Unexpected exception type — likely a bug in the grading
                    # service (AttributeError, TypeError, etc.) rather than a
                    # DB or LLM API failure. Log at ERROR so operators can
                    # distinguish real bugs from expected API degradation.
                    logger.error(
                        "Grading failed for submission_id=%s during import — "
                        "unexpected exception type %s (may indicate a grading "
                        "service bug): %s",
                        submission.id,
                        type(exc).__name__,
                        exc,
                        exc_info=True,
                    )
                else:
                    logger.exception(
                        "Grading failed for submission_id=%s during import",
                        submission.id,
                    )
                tb = "".join(
                    traceback.format_exception(type(exc), exc, exc.__traceback__)
                )
                failures.append((submission.id, f"{type(exc).__name__}: {exc}", tb))
                # Outside the rolled-back savepoint: mutate the
                # submission row in the outer transaction so the failed
                # state is visible to the UI even after the savepoint
                # for this submission's grade rows was rolled back.
                submission.grade_status = (
                    SubmissionGradeStatus.IMPORT_GRADING_FAILED.value
                )
            # Count every processed submission (graded or failed) so the UI
            # progress bar advances monotonically to graded_total.
            done += 1
            if done == total or done % progress_step == 0:
                self._update_import_progress(job.id, graded_done=done)
        # Persist the final progress on the import-job row itself. Live updates
        # ran through the autonomous session; writing the terminal value here —
        # only AFTER the loop, never mid-grading — makes the committed row carry
        # the true total without self.db locking the job row while the
        # autonomous progress session still needs it.
        job.graded_total = total
        job.graded_done = done
        return failures

    def _update_import_progress(
        self,
        job_id: int,
        *,
        graded_total: int | None = _UNSET,  # type: ignore[assignment]
        graded_done: int | None = _UNSET,  # type: ignore[assignment]
    ) -> None:
        """Write live grading progress on its own short transaction (TF-428).

        The import's main transaction (``self.db``) stays open throughout
        grading and only commits at the very end, so a counter written through
        it would be invisible to the polling client until completion. A
        throwaway session updates just the progress columns and commits
        immediately, so "n/total" climbs live while grading runs.

        Best-effort: a failed progress write must never abort the import.
        During grading the progress columns are written ONLY here (never
        through ``self.db``), so these autonomous commits cannot deadlock
        against the still-open import transaction. The terminal value is
        written once on ``self.db`` after the loop (see
        ``_grade_touched_submissions``), by which point no autonomous writer
        is left to clobber.
        """
        values: dict[str, int] = {}
        if graded_total is not _UNSET:
            values["graded_total"] = graded_total
        if graded_done is not _UNSET:
            values["graded_done"] = graded_done
        if not values:
            return
        progress_db = SessionLocal()
        try:
            progress_db.query(ImportJob).filter(ImportJob.id == job_id).update(
                values, synchronize_session=False
            )
            progress_db.commit()
        except Exception:  # noqa: BLE001 — progress is strictly best-effort
            logger.warning(
                "Konnte Import-Fortschritt für Job %s nicht aktualisieren",
                job_id,
                exc_info=True,
            )
            progress_db.rollback()
        finally:
            progress_db.close()

    _CONSTRAINT_NAME_REGEX = re.compile(
        r'violates (?:unique|foreign key|check) constraint "([^"]+)"'
    )

    @classmethod
    def _extract_constraint_name(cls, exc: IntegrityError) -> str | None:
        """Extract constraint name from a psycopg/asyncpg IntegrityError.

        Prefers ``diag.constraint_name`` (the only authoritative source).
        Falls back to a strictly-anchored regex against the canonical
        Postgres message format. Cascading FK messages can mention more
        than one constraint name; the anchor "violates X constraint" is
        always the one that actually failed, so we match only the
        first one and verify by anchor — not by free-text scanning.
        """
        diag = getattr(getattr(exc, "orig", None), "diag", None)
        name = getattr(diag, "constraint_name", None)
        if name:
            return str(name)
        match = cls._CONSTRAINT_NAME_REGEX.search(str(exc))
        if match:
            return match.group(1)
        return None

    def _load_existing_source_ids(
        self, payload: ImportPayload, *, exam: Exam
    ) -> set[tuple[str, str]]:
        """Existing ``(source, source_attempt_id)`` pairs for THIS exam.

        TF-500: scoped to the target exam via ``submissions.exam_id``. The same
        Moodle attempt (same ``source_attempt_id``, the hash of email|start|N) may
        legitimately be imported into a *different* exam of the same
        institution, so the idempotency lookup must not reach across exams —
        otherwise the second exam's import is silently skipped to zero rows.
        """
        candidate_ids = [
            a.source_attempt_id for a in payload.attempts if a.source_attempt_id
        ]
        if not candidate_ids:
            return set()

        rows = (
            self.db.query(Attempt.source, Attempt.source_attempt_id)
            .join(Submission, Submission.id == Attempt.submission_id)
            .filter(
                Submission.exam_id == exam.id,
                Attempt.source == payload.driver_name,
                Attempt.source_attempt_id.in_(candidate_ids),
            )
            .all()
        )
        return {(row.source, row.source_attempt_id) for row in rows}

    def _load_purged_source_ids(
        self,
        payload: ImportPayload,
        *,
        exam: Exam,
        students_by_external_id: dict[str, Student],
    ) -> set[tuple[str, str]]:
        """Like ``_load_existing_source_ids``, for attempts with deleted answers.

        The retention run has replaced their stored key (EXAMCRAFT-473). Returned
        are the keys of the payload, so the caller compares only one kind.
        """
        incoming_by_stored: dict[str, str] = {}
        for record in payload.attempts:
            student = students_by_external_id.get(record.student_external_id)
            if student is None or record.started_at or not record.source_attempt_id:
                continue
            stored = MoodleJsonDriver.source_attempt_id_after_purge(
                student.id, record.answers
            )
            incoming_by_stored[stored] = record.source_attempt_id
        if not incoming_by_stored:
            return set()

        rows = (
            self.db.query(Attempt.source, Attempt.source_attempt_id)
            .join(Submission, Submission.id == Attempt.submission_id)
            .filter(
                Submission.exam_id == exam.id,
                Attempt.source == payload.driver_name,
                Attempt.source_attempt_id.in_(incoming_by_stored),
            )
            .all()
        )
        return {(row.source, incoming_by_stored[row.source_attempt_id]) for row in rows}

    def _get_or_create_submission(
        self,
        *,
        exam: Exam,
        student: Student,
        cache: dict[int, Submission],
    ) -> Submission:
        if student.id in cache:
            return cache[student.id]

        submission = (
            self.db.query(Submission)
            .options(joinedload(Submission.attempts))
            .filter(
                Submission.exam_id == exam.id,
                Submission.student_id == student.id,
            )
            .one_or_none()
        )
        if submission is None:
            submission = Submission(
                exam_id=exam.id,
                student_id=student.id,
                scoring_strategy=ScoringStrategy.LATEST.value,
                grade_status=SubmissionGradeStatus.PENDING_REVIEW.value,
            )
            self.db.add(submission)
            self.db.flush()

        cache[student.id] = submission
        return submission

    @staticmethod
    def _finalise_job(
        job: ImportJob,
        payload: ImportPayload,
        *,
        grading_failures: list[tuple[int, str, str]] | None = None,
    ) -> None:
        """Set job aggregates + status.

        ``PARTIAL`` vs ``FAILED`` is an operator-visibility choice:
        partial means *some* rows persisted (re-import with the failed
        rows fixed will round-trip clean). FAILED means nothing useful
        was imported.

        ``grading_failures``: ``(submission_id, diagnostic, traceback)``
        tuples — same split as ``_fail_job``: the
        ``submissions_import_grading_failed`` code is what
        ``_import_job_to_out`` translates into the response, while the raw
        ``diagnostic``/``traceback`` stay under ``details`` for operator/DB
        triage and never reach the response. Without this, a per-submission
        grading crash (``AttributeError``, ``TypeError``, …) would put
        ``str(exc)`` on a teacher's screen the same way an unfixed
        ``_fail_job`` used to (TF-773 PR 2c review). Its own code since
        TF-971: the import itself went through, only the grading of one
        submission did not.
        """
        grading_failures = grading_failures or []
        rows_failed = len(payload.errors) + len(grading_failures)
        # Report rows actually persisted, not parsed: idempotency skips
        # and per-row failures both reduce the persisted count and
        # operators reading "10 verarbeitet" expect to find 10 rows in
        # the DB. ``attempts_persisted`` defaults to None for legacy
        # callers — in that case fall back to the parsed length.
        rows_processed = (
            payload.attempts_persisted
            if payload.attempts_persisted is not None
            else len(payload.attempts)
        )

        job.rows_processed = rows_processed
        job.rows_failed = rows_failed
        existing = list(job.error_log or [])
        new_errors = [e.model_dump() for e in payload.errors]
        new_errors.extend(
            {
                "row_index": 0,
                "code": "submissions_import_grading_failed",
                "reason": diagnostic,
                "step": "grading",
                "details": {
                    "submission_id": sub_id,
                    "diagnostic": diagnostic,
                    "traceback": tb,
                },
            }
            for sub_id, diagnostic, tb in grading_failures
        )
        # Always store an explicit list — empty is still meaningful
        # ("never populated" vs "no errors" stays distinguishable).
        job.error_log = existing + new_errors
        job.source_metadata = {
            **(job.source_metadata or {}),
            **payload.source_metadata,
            "warnings": payload.warnings,
            "attempts_parsed": len(payload.attempts),
            "attempts_skipped_idempotent": payload.attempts_skipped_idempotent or 0,
        }
        job.finished_at = datetime.now(timezone.utc)

        if rows_processed == 0 and rows_failed > 0:
            job.status = ImportJobStatus.FAILED.value
        elif rows_failed > 0:
            job.status = ImportJobStatus.PARTIAL.value
        else:
            job.status = ImportJobStatus.SUCCEEDED.value

    @staticmethod
    def _fail_job(job: ImportJob, exc: Exception, *, step: str) -> None:
        """Record a job-level failure with structured diagnostic context.

        Captures exception class, step name, and full traceback so the
        operator can triage without server-log access — but, same split as
        ``_import_error`` for the synchronous endpoints, a ``code`` +
        ``params`` pair goes on the entry too when available, because this
        is the async commit path (Celery): ``ImportService.commit`` re-runs
        ``driver.parse()``/``_validate_payload`` inside the worker, so a
        transient Moodle error or a validation failure can land here just as
        easily as in the synchronous preview. ``_import_job_to_out``
        translates ``code``/``params`` into the response; ``reason`` and
        ``details`` stay DB/log-only, never reaching the teacher's screen
        (TF-773 PR 2c review, TF-971). The code comes from
        ``job_failure_code``, which the Celery task uses too.
        """
        job.status = ImportJobStatus.FAILED.value
        job.finished_at = datetime.now(timezone.utc)

        code, params, diagnostic = job_failure_code(exc)
        logger.warning(
            "Import-Job %s gescheitert (step=%s, %s): %s",
            job.id,
            step,
            code,
            diagnostic,
        )

        details: dict[str, Any] = {
            "row_index": 0,  # 0 = job-level failure (not a row)
            "step": step,
            "exception_type": type(exc).__name__,
            "diagnostic": diagnostic,
            "traceback": "".join(
                traceback.format_exception(type(exc), exc, exc.__traceback__)
            ),
        }
        existing = list(job.error_log or [])
        existing.append(
            ImportRowError(
                row_index=0,
                reason=diagnostic,
            ).model_dump()
            | {"code": code, "params": params, "step": step, "details": details}
        )
        job.error_log = existing
