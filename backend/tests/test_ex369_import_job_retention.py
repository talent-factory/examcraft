"""Retention of finished result import jobs (EXAMCRAFT-369)."""

from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from celery.schedules import crontab

from celery_app import celery_app
from models.auth import Institution
from models.exam import Exam
from models.student import Student
from models.submission import Attempt, ImportJob, Submission
from tasks import maintenance_tasks


@pytest.fixture
def exam(test_db):
    institution = Institution(
        name="EX369", slug="ex369-retention", subscription_tier="free"
    )
    test_db.add(institution)
    test_db.flush()
    exam = Exam(
        title="EX369",
        course="ABU",
        exam_date=date(2026, 5, 15),
        institution_id=institution.id,
    )
    test_db.add(exam)
    test_db.commit()
    return exam


def _job(test_db, exam, status, *, finished_days=None, updated_days=0) -> int:
    now = datetime.now(timezone.utc)
    job = ImportJob(
        institution_id=exam.institution_id,
        exam_id=exam.id,
        driver_name="moodle_json",
        status=status,
        error_log=[{"row_index": 1, "reason": "x"}],
        finished_at=(
            None if finished_days is None else now - timedelta(days=finished_days)
        ),
        created_at=now - timedelta(days=400),
        updated_at=now - timedelta(days=updated_days),
    )
    test_db.add(job)
    test_db.commit()
    return job.id


def _purge(test_db) -> int:
    with (
        patch.object(maintenance_tasks, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
    ):
        return maintenance_tasks.purge_finished_import_jobs()["deleted"]


def _left(test_db, exam) -> set[int]:
    return {
        row[0] for row in test_db.query(ImportJob.id).filter_by(exam_id=exam.id).all()
    }


def test_purge_deletes_only_finished_jobs_past_retention(test_db, exam):
    for status in ("succeeded", "partial", "failed"):
        _job(test_db, exam, status, finished_days=90.01)
    keep = {
        _job(test_db, exam, "succeeded", finished_days=89.99, updated_days=200),
        _job(test_db, exam, "running", updated_days=200),
        _job(test_db, exam, "queued", updated_days=200),
    }

    assert _purge(test_db) == 3
    assert _left(test_db, exam) == keep
    assert _purge(test_db) == 0


def test_purge_falls_back_to_updated_at(test_db, exam):
    _job(test_db, exam, "failed", updated_days=91)
    recent = _job(test_db, exam, "failed", updated_days=89)

    assert _purge(test_db) == 1
    assert _left(test_db, exam) == {recent}


def test_purge_works_through_all_batches(test_db, exam):
    for _ in range(5):
        _job(test_db, exam, "succeeded", finished_days=100)

    with patch.object(maintenance_tasks, "_IMPORT_JOB_PURGE_BATCH", 2):
        assert _purge(test_db) == 5


def test_purge_keeps_imported_results(test_db, exam):
    student = Student(institution_id=exam.institution_id, external_id="ex369")
    test_db.add(student)
    test_db.flush()
    submission = Submission(exam_id=exam.id, student_id=student.id)
    test_db.add(submission)
    test_db.flush()
    attempt = Attempt(
        institution_id=exam.institution_id,
        submission_id=submission.id,
        attempt_number=1,
        source="moodle_json",
        source_attempt_id="ex369-1",
    )
    test_db.add(attempt)
    _job(test_db, exam, "succeeded", finished_days=100)

    assert _purge(test_db) == 1
    assert test_db.query(Attempt).filter_by(submission_id=submission.id).count() == 1


def test_retention_outlasts_the_monthly_quota_window():
    """``exams_per_month`` counts this month's jobs; a shorter retention would
    hand the quota back."""
    assert maintenance_tasks.IMPORT_JOB_RETENTION == timedelta(days=90)
    assert maintenance_tasks.IMPORT_JOB_RETENTION > timedelta(days=31)


def test_purge_is_scheduled_and_routed():
    name = "tasks.maintenance_tasks.purge_finished_import_jobs"
    entry = celery_app.conf.beat_schedule["purge-finished-import-jobs-daily"]
    assert entry["task"] == name
    assert maintenance_tasks.purge_finished_import_jobs.name == name
    assert entry["schedule"] == crontab(hour=3, minute=40)
    assert celery_app.conf.task_routes[name]["queue"] == "maintenance_processing"
