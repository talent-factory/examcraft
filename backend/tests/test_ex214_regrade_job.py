"""EXAMCRAFT-214: re-grade after a re-pin runs as a Celery job and never
replaces a grade with a 0-point stub when the LLM fails."""

import json
from datetime import datetime, timedelta, timezone

import pytest
from celery.exceptions import Retry
from sqlalchemy import event

from enums import GradeStatus
from models.exam import ExamQuestion
from models.submission import Grade, RegradeJob, Submission
from services.grading.llm_grader import LlmGrader, LlmGradeOutcome
from services.grading_service import GradingService
from tasks import maintenance_tasks, regrade_task
from tests.regrade_support import inline_regrade  # noqa: F401
from tests.test_ec209_pinned_version_review_stats import (
    _delete_created_students,  # noqa: F401  (autouse cleanup fixture)
)
from tests.test_ec212_repin_and_regrade import _prepare, _url
from tests.test_ec198_exam_version_pinning import EXAMS  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_autopin_version", "inline_regrade")


@pytest.fixture()
def world(wf_world):
    return wf_world


def _failed_outcome(**_):
    return LlmGradeOutcome(
        points_awarded=0.0,
        points_max=4.0,
        confidence=0.0,
        rationale="Automatische Bewertung fehlgeschlagen",
        matched_aspects=[],
        missing_aspects=[],
        llm_failed=True,
    )


def _post(wf_client, exam_id, eq_id, version_id):
    return wf_client.post(
        _url(exam_id, eq_id), json={"target_version_id": version_id, "reason": "x"}
    )


def test_llm_grader_flags_a_failed_model_call(monkeypatch):
    grader = LlmGrader(client=object())

    def boom(**_):
        raise RuntimeError("gateway down")

    monkeypatch.setattr(grader, "_call_model", boom)
    outcome = grader.grade(
        question_text="Q", correct_answer="A", given_answer="x", points_max=4.0
    )
    assert outcome.llm_failed is True
    assert outcome.points_awarded == 0.0


def test_llm_grader_missing_reference_answer_is_not_an_outage():
    outcome = LlmGrader(client=object()).grade(
        question_text="Q", correct_answer="", given_answer="x", points_max=4.0
    )
    assert outcome.llm_failed is False


def test_llm_outage_keeps_the_previous_grade_and_requeues_only_failed_answers(
    wf_db, wf_client, world, monkeypatch
):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    grade = wf_db.query(Grade).order_by(Grade.id.desc()).first()
    grade.status = GradeStatus.APPROVED.value
    grade.points_awarded = 2.5
    grade.reviewer_note = "Notiz Lehrperson EX52"
    wf_db.commit()
    grade_id, answer_id = grade.id, grade.attempt_answer_id
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _failed_outcome()
    )

    resp = _post(wf_client, exam_id, eq.id, v2.id)

    assert resp.status_code == 202, resp.text
    assert resp.json()["regrade_job"]["status"] == "running"
    wf_db.expire_all()
    kept = wf_db.get(Grade, grade_id)
    assert kept.points_awarded == 2.5
    # The points stay, but an approved grade must be reviewed again, and the
    # submission must stop counting as fully reviewed (Moodle push, export).
    assert kept.status == GradeStatus.PROPOSED.value
    # The teacher's note survives the failed regrade (EXAMCRAFT-52).
    assert kept.reviewer_note == "Notiz Lehrperson EX52"
    submission = wf_db.get(Submission, kept.attempt_answer.attempt.submission_id)
    assert submission.grade_status != "fully_reviewed"
    job = wf_db.query(RegradeJob).filter_by(exam_id=exam_id).one()
    assert (job.regraded_count, job.answers_failed) == (0, 1)

    # Retries run with the failed answers only; once they are used up the job
    # ends as failed and the grade is still the original one.
    monkeypatch.setattr(regrade_task.regrade_exam_question, "max_retries", 0)
    regrade_task.regrade_exam_question.run(
        regrade_job_id=job.id, only_answer_ids=[answer_id]
    )
    wf_db.expire_all()
    job = wf_db.get(RegradeJob, job.id)
    assert job.status == "failed"
    assert job.error_log[0]["code"] == "regrade_llm_unavailable"
    assert wf_db.get(Grade, grade_id).points_awarded == 2.5
    assert wf_db.get(ExamQuestion, eq.id).question_version_id == v2.id


def test_retry_after_an_outage_completes_the_job(wf_db, wf_client, world, monkeypatch):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    answer_id = wf_db.query(Grade).order_by(Grade.id.desc()).first().attempt_answer_id
    real = GradingService._compute_outcome
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _failed_outcome()
    )
    _post(wf_client, exam_id, eq.id, v2.id)
    job = wf_db.query(RegradeJob).filter_by(exam_id=exam_id).one()

    monkeypatch.setattr(GradingService, "_compute_outcome", real)
    monkeypatch.setattr(
        GradingService,
        "_compute_outcome",
        lambda s, **kw: LlmGradeOutcome(
            points_awarded=3.0,
            points_max=4.0,
            confidence=0.9,
            rationale="ok",
            matched_aspects=[],
            missing_aspects=[],
        ),
    )
    regrade_task.regrade_exam_question.run(
        regrade_job_id=job.id, only_answer_ids=[answer_id]
    )
    wf_db.expire_all()
    job = wf_db.get(RegradeJob, job.id)
    assert (job.status, job.regraded_count, job.answers_failed) == ("succeeded", 1, 0)


def _rollbacks(session):
    """Records the rollbacks of ``session``: they release the row lock."""
    seen = []
    event.listen(session, "after_soft_rollback", lambda *_: seen.append(1))
    return seen


def test_second_repin_is_refused_while_a_job_runs(wf_db, wf_client, world):
    _, exam_id, eq, _, v1, v2, exam_user = _prepare(wf_db, wf_client, world)
    wf_db.add(
        RegradeJob(
            institution_id=exam_user.institution_id,
            exam_id=exam_id,
            exam_question_id=eq.id,
            status="running",
        )
    )
    wf_db.commit()
    rollbacks = _rollbacks(wf_db)
    resp = _post(wf_client, exam_id, eq.id, v2.id)
    assert resp.status_code == 409
    assert "exams_repin_job_running" in resp.text
    assert rollbacks
    wf_db.expire_all()
    assert wf_db.get(ExamQuestion, eq.id).question_version_id == v1.id


def test_enqueue_failure_undoes_the_pin(wf_db, wf_client, world, monkeypatch):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)

    def broker_down(**_):
        raise ConnectionError("broker down")

    monkeypatch.setattr(regrade_task.regrade_exam_question, "apply_async", broker_down)
    resp = _post(wf_client, exam_id, eq.id, v2.id)
    assert resp.status_code == 503
    assert "exams_repin_enqueue_failed" in resp.text
    wf_db.expire_all()
    assert wf_db.get(ExamQuestion, eq.id).question_version_id == v1.id
    assert wf_db.query(RegradeJob).filter_by(exam_id=exam_id).one().status == "failed"


def test_job_status_endpoint_and_tenant_scope(wf_db, wf_client, world, monkeypatch):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _ok_outcome()
    )
    job_id = _post(wf_client, exam_id, eq.id, v2.id).json()["regrade_job"]["id"]

    ok = wf_client.get(f"{EXAMS}/{exam_id}/regrade-jobs/{job_id}")
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "succeeded"
    assert ok.json()["regraded_count"] == 1

    other_exam = wf_client.post(f"{EXAMS}/", json={"title": "Andere"}).json()["id"]
    missing = wf_client.get(f"{EXAMS}/{other_exam}/regrade-jobs/{job_id}")
    assert missing.status_code == 404
    assert "exams_regrade_job_not_found" in missing.text


def test_completion_is_audited(wf_db, wf_client, world, monkeypatch):
    from models.auth import AuditLog

    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _ok_outcome()
    )
    _post(wf_client, exam_id, eq.id, v2.id)
    wf_db.expire_all()
    assert (
        wf_db.query(AuditLog)
        .filter_by(action="repin_regrade_completed", resource_id=str(exam_id))
        .count()
        == 1
    )


def test_reaper_fails_stuck_regrade_jobs(wf_db, wf_client, world, monkeypatch):
    _, exam_id, eq, _, v1, v2, exam_user = _prepare(wf_db, wf_client, world)
    old = datetime.now(timezone.utc) - timedelta(hours=2)
    stuck = RegradeJob(
        institution_id=exam_user.institution_id,
        exam_id=exam_id,
        exam_question_id=eq.id,
        status="queued",
        created_at=old,
        updated_at=old,
    )
    fresh = RegradeJob(
        institution_id=exam_user.institution_id,
        exam_id=exam_id,
        exam_question_id=eq.id,
        status="queued",
    )
    wf_db.add_all([stuck, fresh])
    wf_db.commit()
    stuck_id, fresh_id = stuck.id, fresh.id

    from tests.regrade_support import _KeepOpen

    monkeypatch.setattr(maintenance_tasks, "SessionLocal", lambda: _KeepOpen(wf_db))
    assert maintenance_tasks.reap_stuck_regrade_jobs() == {"reaped": 1}
    wf_db.expire_all()
    assert wf_db.get(RegradeJob, stuck_id).status == "failed"
    assert wf_db.get(RegradeJob, fresh_id).status == "queued"


def test_failed_job_can_be_retried_with_the_same_version(
    wf_db, wf_client, world, monkeypatch
):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    monkeypatch.setattr(regrade_task.regrade_exam_question, "max_retries", 0)
    real = GradingService._compute_outcome
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _failed_outcome()
    )
    assert _post(wf_client, exam_id, eq.id, v2.id).json()["regrade_job"]["status"] == (
        "failed"
    )

    monkeypatch.setattr(GradingService, "_compute_outcome", real)
    monkeypatch.setattr(
        GradingService,
        "_compute_outcome",
        lambda s, **kw: LlmGradeOutcome(
            points_awarded=3.0,
            points_max=4.0,
            confidence=0.9,
            rationale="ok",
            matched_aspects=[],
            missing_aspects=[],
        ),
    )
    retry = _post(wf_client, exam_id, eq.id, v2.id)
    assert retry.status_code == 202, retry.text
    assert retry.json()["regrade_job"]["status"] == "succeeded"
    # Once it has succeeded, the same version is refused again.
    assert _post(wf_client, exam_id, eq.id, v2.id).status_code == 409


def test_mixed_outcome_ends_as_partial_and_requeues_only_the_failed_answer(
    wf_db, wf_client, world, monkeypatch
):
    from tests.test_ec212_repin_and_regrade import _add_graded_answer

    inst, _, _ = world
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    bad_grade_id = _add_graded_answer(
        wf_db, inst.id, exam_id, eq.id, GradeStatus.APPROVED.value, points=2.0
    )
    bad_answer_id = wf_db.get(Grade, bad_grade_id).attempt_answer_id

    def outcome(self, *, qmeta, answer, precomputed=None):
        if answer.id == bad_answer_id:
            return _failed_outcome()
        return LlmGradeOutcome(
            points_awarded=3.0,
            points_max=4.0,
            confidence=0.9,
            rationale="ok",
            matched_aspects=[],
            missing_aspects=[],
        )

    monkeypatch.setattr(GradingService, "_compute_outcome", outcome)
    requeued = []
    monkeypatch.setattr(
        regrade_task.regrade_exam_question,
        "retry",
        lambda **kw: (requeued.append(kw), Retry())[1],
    )
    resp = _post(wf_client, exam_id, eq.id, v2.id)
    assert resp.json()["regrade_job"]["status"] == "running"
    assert requeued[0]["kwargs"]["only_answer_ids"] == [bad_answer_id]
    assert requeued[0]["countdown"] == 60

    monkeypatch.setattr(regrade_task.regrade_exam_question, "max_retries", 0)
    job_id = resp.json()["regrade_job"]["id"]
    regrade_task.regrade_exam_question.run(
        regrade_job_id=job_id, only_answer_ids=[bad_answer_id]
    )
    wf_db.expire_all()
    job = wf_db.get(RegradeJob, job_id)
    assert (job.status, job.regraded_count, job.answers_failed) == ("partial", 1, 1)
    bad = wf_db.get(Grade, bad_grade_id)
    assert bad.points_awarded == 2.0
    assert bad.status == GradeStatus.PROPOSED.value
    api = wf_client.get(f"{EXAMS}/{exam_id}/regrade-jobs/{job_id}").json()
    assert api["moodle_feedback_stale"] is False  # no Moodle reference in this exam


@pytest.mark.parametrize("status", ["succeeded", "partial", "failed"])
def test_redelivery_of_a_finished_job_does_nothing(
    wf_db, wf_client, world, monkeypatch, status
):
    _, exam_id, eq, _, v1, v2, exam_user = _prepare(wf_db, wf_client, world)
    job = RegradeJob(
        institution_id=exam_user.institution_id,
        exam_id=exam_id,
        exam_question_id=eq.id,
        status=status,
    )
    wf_db.add(job)
    wf_db.commit()

    def must_not_run(self, **kw):
        raise AssertionError("finished job was re-graded")

    monkeypatch.setattr(
        GradingService, "regrade_after_correct_answer_update", must_not_run
    )
    result = regrade_task.regrade_exam_question.run(regrade_job_id=job.id)
    assert result["status"] == status


# --- EXAMCRAFT-265: job list after reload and retry without a new re-pin ---


def _jobs_url(exam_id, suffix=""):
    return f"/api/v1/exams/{exam_id}/regrade-jobs{suffix}"


def _ok_outcome(**_):
    return LlmGradeOutcome(
        points_awarded=3.0,
        points_max=4.0,
        confidence=0.9,
        rationale="ok",
        matched_aspects=[],
        missing_aspects=[],
    )


def test_job_list_returns_the_newest_job_per_position(
    wf_db, wf_client, world, monkeypatch
):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    assert wf_client.get(_jobs_url(exam_id)).json() == []

    monkeypatch.setattr(regrade_task.regrade_exam_question, "max_retries", 0)
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _failed_outcome()
    )
    first = _post(wf_client, exam_id, eq.id, v2.id).json()["regrade_job"]
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _ok_outcome()
    )
    second = _post(wf_client, exam_id, eq.id, v2.id).json()["regrade_job"]
    assert second["id"] != first["id"]

    listed = wf_client.get(_jobs_url(exam_id))
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert [j["id"] for j in body] == [second["id"]]
    assert body[0]["status"] == "succeeded"
    assert body[0]["exam_question_id"] == eq.id
    assert body[0]["retryable"] is False


def test_retry_is_blocked_on_free_tier_for_open_ended(
    wf_db, wf_client, world, monkeypatch
):
    """EXAMCRAFT-49: the retry calls the LLM again, so ``llm_grading`` gates it;
    no new job is created and the failed one stays retryable."""
    inst, _, _ = world
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    monkeypatch.setattr(regrade_task.regrade_exam_question, "max_retries", 0)
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _failed_outcome()
    )
    failed = _post(wf_client, exam_id, eq.id, v2.id).json()["regrade_job"]
    assert failed["status"] == "failed"
    inst.subscription_tier = "free"
    wf_db.commit()

    retry = wf_client.post(_jobs_url(exam_id, f"/{failed['id']}/retry"))
    assert retry.status_code == 402, retry.text
    assert retry.json()["error_code"] == "auswertung_llm_grading_not_in_tier"
    wf_db.expire_all()
    assert wf_db.query(RegradeJob).filter_by(exam_id=exam_id).count() == 1
    assert wf_client.get(_jobs_url(exam_id)).json()[0]["retryable"] is True


def test_failed_job_is_retryable_and_retry_starts_a_new_job(
    wf_db, wf_client, world, monkeypatch
):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    monkeypatch.setattr(regrade_task.regrade_exam_question, "max_retries", 0)
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _failed_outcome()
    )
    failed = _post(wf_client, exam_id, eq.id, v2.id).json()["regrade_job"]
    assert failed["status"] == "failed"
    assert failed["retryable"] is True
    assert wf_client.get(_jobs_url(exam_id)).json()[0]["retryable"] is True

    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _ok_outcome()
    )
    retry = wf_client.post(_jobs_url(exam_id, f"/{failed['id']}/retry"))
    assert retry.status_code == 202, retry.text
    body = retry.json()
    assert body["id"] != failed["id"]
    assert body["status"] == "succeeded"
    assert body["regraded_count"] == 1
    wf_db.expire_all()
    assert wf_db.get(ExamQuestion, eq.id).question_version_id == v2.id
    new_job = wf_db.get(RegradeJob, body["id"])
    assert (new_job.from_version_id, new_job.to_version_id) == (v1.id, v2.id)

    # The old job is no longer the newest one: a second retry is refused.
    again = wf_client.post(_jobs_url(exam_id, f"/{failed['id']}/retry"))
    assert again.status_code == 409


def test_retry_is_refused_for_a_job_that_did_not_fail(
    wf_db, wf_client, world, monkeypatch
):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _ok_outcome()
    )
    job = _post(wf_client, exam_id, eq.id, v2.id).json()["regrade_job"]
    assert job["status"] == "succeeded"
    assert job["retryable"] is False
    resp = wf_client.post(_jobs_url(exam_id, f"/{job['id']}/retry"))
    assert resp.status_code == 409
    assert resp.json()["error_code"] == "exams_regrade_retry_not_possible"
    assert wf_db.query(RegradeJob).filter(RegradeJob.exam_id == exam_id).count() == 1


def test_retry_is_refused_while_a_job_runs(wf_db, wf_client, world, monkeypatch):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    monkeypatch.setattr(regrade_task.regrade_exam_question, "max_retries", 0)
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _failed_outcome()
    )
    failed = _post(wf_client, exam_id, eq.id, v2.id).json()["regrade_job"]
    wf_db.add(
        RegradeJob(
            institution_id=wf_db.get(RegradeJob, failed["id"]).institution_id,
            exam_id=exam_id,
            exam_question_id=eq.id,
            from_version_id=v1.id,
            to_version_id=v2.id,
            status="running",
        )
    )
    wf_db.commit()
    rollbacks = _rollbacks(wf_db)
    resp = wf_client.post(_jobs_url(exam_id, f"/{failed['id']}/retry"))
    assert resp.status_code == 409
    assert resp.json()["error_code"] == "exams_repin_job_running"
    assert rollbacks


def test_retry_is_refused_after_the_pin_moved_on(wf_db, wf_client, world, monkeypatch):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    monkeypatch.setattr(regrade_task.regrade_exam_question, "max_retries", 0)
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _failed_outcome()
    )
    failed = _post(wf_client, exam_id, eq.id, v2.id).json()["regrade_job"]
    eq_row = wf_db.get(ExamQuestion, eq.id)
    eq_row.question_version_id = v1.id
    wf_db.commit()
    assert wf_client.get(_jobs_url(exam_id)).json()[0]["retryable"] is False
    resp = wf_client.post(_jobs_url(exam_id, f"/{failed['id']}/retry"))
    assert resp.status_code == 409


def test_retry_of_an_unknown_job_is_404(wf_db, wf_client, world):
    _, exam_id, *_ = _prepare(wf_db, wf_client, world)
    assert wf_client.post(_jobs_url(exam_id, "/999999/retry")).status_code == 404


def test_retry_enqueue_failure_fails_the_new_job_and_answers_503(
    wf_db, wf_client, world, monkeypatch
):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    monkeypatch.setattr(regrade_task.regrade_exam_question, "max_retries", 0)
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _failed_outcome()
    )
    failed = _post(wf_client, exam_id, eq.id, v2.id).json()["regrade_job"]

    def boom(**_):
        raise RuntimeError("broker down")

    monkeypatch.setattr(regrade_task.regrade_exam_question, "apply_async", boom)
    resp = wf_client.post(_jobs_url(exam_id, f"/{failed['id']}/retry"))
    assert resp.status_code == 503
    wf_db.expire_all()
    newest = (
        wf_db.query(RegradeJob)
        .filter(RegradeJob.exam_id == exam_id)
        .order_by(RegradeJob.id.desc())
        .first()
    )
    assert newest.id != failed["id"]
    assert newest.status == "failed"
    # The pin stays: the next try is a plain retry again.
    assert wf_db.get(ExamQuestion, eq.id).question_version_id == v2.id
    assert wf_client.get(_jobs_url(exam_id)).json()[0]["retryable"] is True


def test_retry_is_refused_when_the_target_version_was_withdrawn(
    wf_db, wf_client, world, monkeypatch
):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    monkeypatch.setattr(regrade_task.regrade_exam_question, "max_retries", 0)
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _failed_outcome()
    )
    failed = _post(wf_client, exam_id, eq.id, v2.id).json()["regrade_job"]
    wf_db.get(type(v2), v2.id).review_status = "withdrawn"
    wf_db.commit()
    assert wf_client.get(_jobs_url(exam_id)).json()[0]["retryable"] is False
    resp = wf_client.post(_jobs_url(exam_id, f"/{failed['id']}/retry"))
    assert resp.status_code == 409


def test_retry_writes_an_audit_entry_with_ids_only(
    wf_db, wf_client, world, monkeypatch
):
    from models.auth import AuditLog

    _, exam_id, eq, _, v1, v2, exam_user = _prepare(wf_db, wf_client, world)
    monkeypatch.setattr(regrade_task.regrade_exam_question, "max_retries", 0)
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _failed_outcome()
    )
    failed = _post(wf_client, exam_id, eq.id, v2.id).json()["regrade_job"]
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _ok_outcome()
    )
    new = wf_client.post(_jobs_url(exam_id, f"/{failed['id']}/retry")).json()
    wf_db.expire_all()
    entry = (
        wf_db.query(AuditLog)
        .filter_by(action="retry_regrade_exam_question", resource_id=str(exam_id))
        .one()
    )
    assert entry.user_id == exam_user.id
    data = entry.additional_data
    data = json.loads(data) if isinstance(data, str) else data
    assert data == {
        "exam_question_id": eq.id,
        "retried_job_id": failed["id"],
        "regrade_job_id": new["id"],
        "to_version_id": v2.id,
    }


def test_partial_job_is_retryable(wf_db, wf_client, world, monkeypatch):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    job = _post(wf_client, exam_id, eq.id, v2.id).json()["regrade_job"]
    row = wf_db.get(RegradeJob, job["id"])
    row.status = "partial"
    row.answers_failed = 1
    wf_db.commit()
    listed = wf_client.get(_jobs_url(exam_id)).json()[0]
    assert listed["status"] == "partial"
    assert listed["retryable"] is True
    assert wf_client.post(_jobs_url(exam_id, f"/{job['id']}/retry")).status_code == 202


def test_new_endpoints_need_both_permissions(wf_db, wf_client, world):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world, grader=False)
    assert wf_client.get(_jobs_url(exam_id)).status_code == 403
    assert wf_client.post(_jobs_url(exam_id, "/1/retry")).status_code == 403
