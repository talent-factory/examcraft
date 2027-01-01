"""Retention of student answers and grades (EXAMCRAFT-301)."""

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.testclient import TestClient

from database import get_db
from main import app
from models.auth import AuditLog, Institution
from models.exam import Exam
from models.student import Student
from models.submission import (
    Attempt,
    AttemptAnswer,
    Grade,
    GradeHistory,
    ImportJob,
    MoodleFeedbackPushJob,
    RegradeJob,
    Submission,
)
from services.audit_service import AuditService
from services.grading.llm_grader import (
    LLM_FAILURE_RATIONALE_PREFIXES,
    is_llm_failure_rationale,
)
from services.grading_service import GradingService
from services.result_retention_service import (
    DueCounts,
    ResultRetentionService,
    RetentionPeriods,
    effective_periods,
)
from tasks import retention_tasks
from tests.regrade_support import inline_regrade  # noqa: F401
from tests.test_alembic_upgrade_from_empty import _alembic, empty_db_url  # noqa: F401
from tests.test_ec212_repin_and_regrade import _prepare, _url
from tests.test_ex214_regrade_job import _ok_outcome
from tests.test_review_queue_api import (
    _client,
    _make_institution,
    _make_user,
    _seed_exam_with_proposed_grades,
)
from utils.auth_utils import get_current_active_user, get_current_user

URL = "/api/v1/admin/result-retention"


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.clear()


def _ago(days: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


def _result(
    db, slug="ex301", *, exam_days=None, handed_in=None, imported=200, inst=None
):
    """One graded result; ages in days, ``None`` = date unknown."""
    inst = inst or _make_institution(db, slug)
    exam, grades = _seed_exam_with_proposed_grades(db, inst, count=1)
    exam.exam_date = None if exam_days is None else _ago(exam_days).date()
    grade = grades[0]
    grade.reviewer_note = "Notiz"
    db.add(GradeHistory(grade_id=grade.id, change_reason="Grund"))
    attempt = grade.attempt_answer.attempt
    attempt.created_at = _ago(imported)
    attempt.submitted_at = None if handed_in is None else _ago(handed_in)
    attempt.raw_payload = {"antwort": "Antwort 0"}
    attempt.submission.created_at = _ago(imported)
    db.commit()
    return SimpleNamespace(
        inst=inst,
        inst_id=inst.id,
        exam=exam,
        exam_id=exam.id,
        grade_id=grade.id,
        answer_id=grade.attempt_answer_id,
        attempt_id=attempt.id,
        submission_id=attempt.submission_id,
        student_id=attempt.submission.student_id,
    )


def _delete_committed(db, r):
    """Remove everything ``_result`` and the purge committed."""
    for statement in (
        "DELETE FROM exams WHERE institution_id = :i",
        "DELETE FROM question_reviews WHERE institution_id = :i",
        "DELETE FROM students WHERE institution_id = :i",
        "DELETE FROM audit_logs WHERE resource_type = 'institution' "
        "AND resource_id = CAST(:i AS varchar)",
        "DELETE FROM institutions WHERE id = :i",
    ):
        db.execute(text(statement), {"i": r.inst_id})
    db.commit()


def _run(db) -> dict[str, int]:
    with (
        patch.object(retention_tasks, "SessionLocal", return_value=db),
        patch.object(db, "close"),
    ):
        result = retention_tasks.purge_expired_results()
    db.expire_all()
    return result


def _state(db, r) -> str:
    if db.get(Submission, r.submission_id) is None:
        return "deleted"
    purged = db.get(Attempt, r.attempt_id).answers_purged_at
    return "kept" if purged is None else "emptied"


# --- Purge ------------------------------------------------------------------


def test_answer_period_empties_contents_but_keeps_the_grade(test_db):
    r = _result(test_db, exam_days=366, imported=366)

    _run(test_db)

    assert _state(test_db, r) == "emptied"
    assert test_db.get(AttemptAnswer, r.answer_id).given_answer is None
    grade = test_db.get(Grade, r.grade_id)
    assert (grade.points_awarded, grade.points_max) == (2.0, 4.0)
    assert grade.reviewer_note == "Notiz"
    assert test_db.query(GradeHistory).filter_by(grade_id=r.grade_id).count() == 1
    # SQL NULL, not the JSON value null.
    assert (
        test_db.query(Grade.id)
        .filter(
            Grade.id == r.grade_id,
            Grade.llm_rationale.is_(None),
            Grade.llm_matched_aspects.is_(None),
            Grade.llm_missing_aspects.is_(None),
        )
        .count()
        == 1
    )
    assert (
        test_db.query(Attempt.id)
        .filter(Attempt.id == r.attempt_id, Attempt.raw_payload.is_(None))
        .count()
        == 1
    )


def test_grade_period_deletes_the_result_but_keeps_exam_and_student(test_db):
    r = _result(test_db, exam_days=731, imported=731)

    _run(test_db)

    assert _state(test_db, r) == "deleted"
    assert test_db.get(Attempt, r.attempt_id) is None
    assert test_db.get(AttemptAnswer, r.answer_id) is None
    assert test_db.get(Grade, r.grade_id) is None
    assert test_db.query(GradeHistory).filter_by(grade_id=r.grade_id).count() == 0
    exam = test_db.get(Exam, r.exam_id)
    assert exam is not None and len(exam.questions) == 1
    assert test_db.get(Student, r.student_id) is not None


@pytest.mark.parametrize(
    ("exam_days", "handed_in", "imported", "expected"),
    [
        (364, None, 364, "kept"),
        (366, None, 200, "emptied"),
        # The later date counts, in both directions.
        (3000, 200, 200, "kept"),
        (200, 3000, 200, "kept"),
        (3000, 3000, 200, "deleted"),
        # Without any date the import counts.
        (None, None, 364, "kept"),
        (None, None, 366, "emptied"),
        (None, None, 731, "deleted"),
        # A fresh import of an old exam is protected for 90 days.
        (3000, 3000, 89, "kept"),
        (3000, 3000, 91, "deleted"),
    ],
)
def test_period_start_and_import_protection(
    test_db, exam_days, handed_in, imported, expected
):
    r = _result(test_db, exam_days=exam_days, handed_in=handed_in, imported=imported)
    _run(test_db)
    assert _state(test_db, r) == expected


def test_institution_periods_apply_only_to_that_institution(test_db):
    short = _result(test_db, "ex301-a", exam_days=120, imported=120)
    default = _result(test_db, "ex301-b", exam_days=120, imported=120)
    short.inst.answer_retention_days = 90
    short.inst.grade_retention_days = 100
    test_db.commit()

    _run(test_db)

    assert _state(test_db, short) == "deleted"
    assert _state(test_db, default) == "kept"


def test_before_the_start_date_the_run_only_counts(test_db):
    r = _result(test_db, exam_days=3000, imported=3000)
    r.inst.retention_active_from = datetime.now(timezone.utc) + timedelta(days=1)
    test_db.commit()

    assert _run(test_db)["pending"] >= 1
    assert _state(test_db, r) == "kept"

    r.inst.retention_active_from = _ago(0.01)
    test_db.commit()
    _run(test_db)
    assert _state(test_db, r) == "deleted"


def test_purge_checks_the_start_date_itself(test_db):
    """A period shortened during the run must stop the next batch."""
    r = _result(test_db, exam_days=3000, imported=3000)
    r.inst.retention_active_from = _ago(-1)
    test_db.commit()

    assert ResultRetentionService(test_db).purge_batch(r.inst.id, 10).total == 0
    assert _state(test_db, r) == "kept"


@pytest.mark.parametrize("created, submitted", [(10, 3000), (200, 200)])
def test_the_newest_attempt_counts(test_db, created, submitted):
    r = _result(test_db, exam_days=3000, handed_in=3000, imported=3000)
    test_db.add(
        Attempt(
            submission_id=r.submission_id,
            institution_id=r.inst.id,
            attempt_number=2,
            source="moodle_csv",
            source_attempt_id="ex301|2",
            created_at=_ago(created),
            submitted_at=_ago(submitted),
        )
    )
    test_db.commit()
    _run(test_db)
    assert _state(test_db, r) == "kept"


def test_run_out_of_time_fails_and_keeps_finished_batches(test_db, monkeypatch):
    first = _result(test_db, "ex301-t1", exam_days=731, imported=731)
    second = _result(test_db, "ex301-t2", exam_days=731, imported=731)
    monkeypatch.setattr(retention_tasks, "_MAX_SECONDS", 0)

    with pytest.raises(retention_tasks.RetentionTimeoutError):
        _run(test_db)
    test_db.expire_all()

    assert _state(test_db, first) == "deleted"
    assert _state(test_db, second) == "kept"


def test_results_left_behind_are_reported(test_db):
    r = _result(test_db, exam_days=731, imported=731)
    with patch.object(
        ResultRetentionService, "purge_batch", return_value=DueCounts(0, 0)
    ):
        assert _run(test_db)["skipped"] == 1
    assert _state(test_db, r) == "kept"


@pytest.mark.parametrize(
    "model, status, extra",
    [
        (ImportJob, "queued", {"driver_name": "moodle_json"}),
        (ImportJob, "running", {"driver_name": "moodle_json"}),
        (RegradeJob, "queued", {}),
        (RegradeJob, "running", {}),
        (MoodleFeedbackPushJob, "queued", {}),
        (MoodleFeedbackPushJob, "processing", {}),
    ],
)
def test_exam_with_a_running_job_is_skipped(test_db, model, status, extra):
    r = _result(test_db, exam_days=3000, imported=3000)
    if model is RegradeJob:
        answer = test_db.get(AttemptAnswer, r.answer_id)
        extra = {"exam_question_id": answer.exam_question_id}
    job = model(institution_id=r.inst.id, exam_id=r.exam_id, status=status, **extra)
    test_db.add(job)
    test_db.commit()
    _run(test_db)
    assert _state(test_db, r) == "kept"

    job.status = "failed"
    test_db.commit()
    _run(test_db)
    assert _state(test_db, r) == "deleted"


def test_works_through_all_batches_and_is_idempotent(test_db):
    inst = _make_institution(test_db, "ex301-batch")
    _, grades = _seed_exam_with_proposed_grades(test_db, inst, count=4)
    exam = grades[0].attempt_answer.attempt.submission.exam
    exam.exam_date = _ago(400).date()
    for grade in grades:
        grade.attempt_answer.attempt.created_at = _ago(400)
    test_db.commit()
    service = ResultRetentionService(test_db)

    with patch.object(retention_tasks, "_BATCH", 3):
        _run(test_db)

    now = datetime.now(timezone.utc)
    assert service.count_due(inst.id, effective_periods(inst), now) == DueCounts(0, 0)
    assert (
        test_db.query(Attempt)
        .filter(
            Attempt.institution_id == inst.id, Attempt.answers_purged_at.isnot(None)
        )
        .count()
        == 4
    )
    assert service.purge_batch(inst.id, 2).total == 0


def test_audit_entry_carries_counts_only(test_db):
    r = _result(test_db, exam_days=731, imported=731)
    _run(test_db)
    entry = (
        test_db.query(AuditLog)
        .filter_by(
            action=AuditService.ACTION_PURGE_EXPIRED_RESULTS,
            resource_id=str(r.inst.id),
        )
        .one()
    )
    assert entry.user_id is None
    assert json.loads(entry.additional_data) == {
        "answers_emptied": 0,
        "results_deleted": 1,
        "answer_retention_days": 365,
        "grade_retention_days": 730,
    }


def test_without_audit_entry_nothing_is_deleted_and_the_run_fails(test_db):
    broken = _result(test_db, "ex301-c", exam_days=731, imported=731)
    fine = _result(test_db, "ex301-d", exam_days=731, imported=731)
    real = AuditService.log_action

    def log_action(db, *args, **kwargs):
        if kwargs.get("resource_id") == str(broken.inst.id):
            db.rollback()
            return None
        return real(db, *args, **kwargs)

    with patch.object(AuditService, "log_action", side_effect=log_action):
        with pytest.raises(RuntimeError, match=str(broken.inst.id)):
            _run(test_db)
    test_db.expire_all()

    assert _state(test_db, broken) == "kept"
    assert _state(test_db, fine) == "deleted"


# --- Re-grading is blocked --------------------------------------------------


def _fail_if_graded(monkeypatch):
    def fail(*_a, **_k):
        raise AssertionError("an emptied answer must not be graded")

    monkeypatch.setattr(GradingService, "_compute_outcome", fail)


def test_later_import_does_not_regrade_emptied_answers(test_db, monkeypatch):
    r = _result(test_db, exam_days=366, imported=366)
    _run(test_db)
    _fail_if_graded(monkeypatch)
    service = GradingService(test_db)

    assert service.precompute_open_ended_outcomes([r.submission_id]) == {}
    submission = service.grade_submission(r.submission_id)

    assert submission.total_points_awarded == 2.0
    assert test_db.get(Grade, r.grade_id).points_awarded == 2.0

    # A second attempt arrives: it alone is graded.
    old = test_db.get(AttemptAnswer, r.answer_id)
    attempt = Attempt(
        submission_id=r.submission_id,
        institution_id=r.inst.id,
        attempt_number=2,
        source="moodle_csv",
        source_attempt_id="ex301|2",
    )
    test_db.add(attempt)
    test_db.flush()
    new = AttemptAnswer(
        attempt_id=attempt.id,
        exam_question_id=old.exam_question_id,
        given_answer="Neue Antwort",
    )
    test_db.add(new)
    test_db.commit()
    test_db.expire_all()
    graded = []

    def compute(_self, *, answer, **_k):
        graded.append(answer.id)
        return _ok_outcome()

    monkeypatch.setattr(GradingService, "_compute_outcome", compute)
    service.grade_submission(r.submission_id)

    assert graded == [new.id]
    assert test_db.get(Grade, r.grade_id).points_awarded == 2.0


def test_regrade_endpoints_reject_emptied_answers(test_db, monkeypatch):
    r = _result(test_db, exam_days=366, imported=366)
    _run(test_db)
    _fail_if_graded(monkeypatch)
    user = _make_user(test_db, r.inst, email="ex301@rq.org")
    client = _client(test_db, user)
    position = test_db.get(AttemptAnswer, r.answer_id).exam_question_id

    for url in (
        f"/api/v1/grades/{r.grade_id}/regrade",
        f"/api/v1/exams/{r.exam_id}/questions/{position}/regrade",
    ):
        response = client.post(url)
        assert response.status_code == 409, response.text
        assert response.json()["error_code"] == "exams_regrade_answers_purged"
    assert (
        GradingService(test_db).regrade_after_correct_answer_update(
            exam_question_id=position
        )
        == 0
    )

    item = client.get(f"/api/v1/exams/{r.exam_id}/review-queue").json()["items"][0]
    assert (item["given_answer"], item["answers_purged"]) == (None, True)

    import api.submissions as submissions_module

    app.include_router(submissions_module.router)
    detail = client.get(f"/api/v1/submissions/{r.submission_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["attempts"][0]["answers_purged"] is True
    # Short answers could be worked out from the key (EXAMCRAFT-473).
    assert detail.json()["attempts"][0]["source_attempt_id"] is None


def test_answers_emptied_during_a_regrade_do_not_get_a_new_rationale(
    test_db, monkeypatch
):
    r = _result(test_db, exam_days=366, imported=366)
    client = _client(test_db, _make_user(test_db, r.inst, email="ex301r@rq.org"))
    position = test_db.get(AttemptAnswer, r.answer_id).exam_question_id
    real = GradingService.regrade_after_correct_answer_update

    def purged_meanwhile(self, **kwargs):
        count = real(self, **kwargs)
        self.db.query(Attempt).filter(Attempt.id == r.attempt_id).update(
            {Attempt.answers_purged_at: datetime.now(timezone.utc)}
        )
        return count

    monkeypatch.setattr(
        GradingService, "regrade_after_correct_answer_update", purged_meanwhile
    )
    commits = []
    monkeypatch.setattr(test_db, "commit", lambda: commits.append(1))

    response = client.post(f"/api/v1/exams/{r.exam_id}/questions/{position}/regrade")

    assert response.status_code == 409, response.text
    assert response.json()["error_code"] == "exams_regrade_answers_purged"
    assert commits == []


@pytest.mark.parametrize("prefix", LLM_FAILURE_RATIONALE_PREFIXES)
def test_failed_grading_stays_recognisable_after_emptying(test_db, prefix):
    r = _result(test_db, exam_days=366, imported=366)
    grade = test_db.get(Grade, r.grade_id)
    grade.llm_confidence = 0
    grade.llm_rationale = f"{prefix} Zitat aus der Antwort"
    test_db.commit()

    _run(test_db)

    grade = test_db.get(Grade, r.grade_id)
    assert is_llm_failure_rationale(grade.llm_rationale, grade.llm_confidence)
    assert "Zitat" not in grade.llm_rationale


@pytest.mark.parametrize("days, after", [(366, "emptied"), (731, "deleted")])
def test_result_with_a_grade_locked_elsewhere_waits_for_the_next_run(
    test_engine, days, after
):
    """Needs committed rows and two connections, so it cleans up itself."""
    with Session(test_engine) as db, Session(test_engine) as grading:
        r = _result(db, f"ex301-lock-{days}", exam_days=days, imported=days)
        try:
            grading.query(Grade).filter_by(id=r.grade_id).with_for_update().one()
            # Fail instead of hanging should the purge ever wait for the lock.
            db.execute(text("SET lock_timeout = '3s'"))
            db.commit()
            service = ResultRetentionService(db)
            assert service.purge_batch(r.inst.id, 10).total == 0
            grading.rollback()
            assert service.purge_batch(r.inst.id, 10).total == 1
            db.expire_all()
            assert _state(db, r) == after
        finally:
            grading.rollback()
            db.rollback()
            db.execute(text("RESET lock_timeout"))
            _delete_committed(db, r)


@pytest.mark.usefixtures("no_autopin_version", "inline_regrade")
def test_repin_rejects_emptied_answers_and_keeps_the_pin(wf_db, wf_client, wf_world):
    _, exam_id, eq, sub, v1, v2, _ = _prepare(wf_db, wf_client, wf_world)
    wf_db.query(Attempt).filter(Attempt.submission_id == sub.id).update(
        {Attempt.answers_purged_at: datetime.now(timezone.utc)}
    )
    wf_db.commit()

    response = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )

    assert response.status_code == 409, response.text
    assert response.json()["error_code"] == "exams_regrade_answers_purged"
    wf_db.refresh(eq)
    assert eq.question_version_id == v1.id


@pytest.mark.usefixtures("no_autopin_version", "inline_regrade")
def test_retry_of_a_failed_job_rejects_emptied_answers(wf_db, wf_client, wf_world):
    _, exam_id, eq, sub, v1, _, _ = _prepare(wf_db, wf_client, wf_world)
    job = RegradeJob(
        institution_id=wf_db.get(Exam, exam_id).institution_id,
        exam_id=exam_id,
        exam_question_id=eq.id,
        from_version_id=v1.id,
        to_version_id=eq.question_version_id,
        status="failed",
    )
    wf_db.add(job)
    wf_db.query(Attempt).filter(Attempt.submission_id == sub.id).update(
        {Attempt.answers_purged_at: datetime.now(timezone.utc)}
    )
    wf_db.commit()

    response = wf_client.post(f"/api/v1/exams/{exam_id}/regrade-jobs/{job.id}/retry")

    assert response.status_code == 409, response.text
    assert response.json()["error_code"] == "exams_regrade_answers_purged"
    assert wf_db.query(RegradeJob).filter_by(exam_id=exam_id).count() == 1


# --- Migration --------------------------------------------------------------


def test_migration_gives_existing_institutions_sixty_days(empty_db_url):  # noqa: F811
    url = empty_db_url.render_as_string(hide_password=False)
    _alembic(url, "upgrade", "ex73_job_error_code")
    engine = create_engine(empty_db_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO institutions (name, slug, is_active, "
                    "subscription_tier, max_users, max_documents, "
                    "max_questions_per_month) "
                    "VALUES ('ex301', 'ex301', true, 'free', 1, 5, 20)"
                )
            )
        _alembic(url, "upgrade", "ex301_result_retention")
        with engine.connect() as conn:
            starts = conn.execute(
                text("SELECT retention_active_from FROM institutions")
            ).scalars()
            assert all(timedelta(days=59) < s - _ago(0) for s in starts)
    finally:
        engine.dispose()


# --- Settings ---------------------------------------------------------------


def _settings_client(db, user) -> TestClient:
    import api.result_retention as module

    app.include_router(module.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_current_active_user] = lambda: user
    return TestClient(app)


def _admin(db, inst, *, email="ex301-admin@rq.org", allowed=True):
    user = _make_user(db, inst, email=email, is_superuser=False)
    db.commit()
    user.has_permission = lambda name: allowed and name == "manage_settings"
    return user


def _body(answers, grades, **extra):
    return {"answer_retention_days": answers, "grade_retention_days": grades, **extra}


def test_settings_show_defaults_and_counts(test_db):
    r = _result(test_db, exam_days=366, imported=366)
    body = _settings_client(test_db, _admin(test_db, r.inst)).get(URL).json()
    assert (body["answer_retention_days"], body["grade_retention_days"]) == (365, 730)
    assert (body["min_retention_days"], body["max_retention_days"]) == (90, 1825)
    assert (body["answers_due"], body["results_due"]) == (1, 0)
    assert body["active_from"] is None


def test_shortening_needs_confirmation_and_starts_after_the_grace_period(test_db):
    r = _result(test_db, exam_days=150, imported=150)
    client = _settings_client(test_db, _admin(test_db, r.inst))

    preview = client.post(f"{URL}/preview", json=_body(90, 100)).json()
    assert preview == {"shortens": True, "answers_due": 0, "results_due": 1}
    rollbacks = []
    event.listen(test_db, "after_soft_rollback", lambda *_: rollbacks.append(1))
    refused = client.put(URL, json=_body(90, 100))
    assert refused.status_code == 409
    assert rollbacks  # releases the lock on the institution
    assert refused.json()["error_code"] == "result_retention_confirmation_required"
    test_db.expire_all()
    assert test_db.get(Institution, r.inst.id).answer_retention_days is None

    saved = client.put(URL, json=_body(90, 100, confirm_shortening=True))
    assert saved.status_code == 200, saved.text
    starts = datetime.fromisoformat(saved.json()["active_from"])
    assert timedelta(days=29) < starts - datetime.now(timezone.utc) <= timedelta(30)
    _run(test_db)
    assert _state(test_db, r) == "kept"

    entry = (
        test_db.query(AuditLog)
        .filter_by(
            action=AuditService.ACTION_UPDATE_RESULT_RETENTION,
            resource_id=str(r.inst.id),
        )
        .one()
    )
    data = json.loads(entry.additional_data)
    assert data["answer_retention_days"] == [365, 90]
    assert data["results_due"] == 1


def test_saving_does_not_wait_for_a_running_import(test_engine):
    """An import's inserts hold FOR KEY SHARE on the institution until it ends."""
    from api.result_retention import _load_institution

    with Session(test_engine) as db, Session(test_engine) as importing:
        r = _result(db, "ex301-import")
        try:
            importing.query(Institution).filter_by(id=r.inst_id).with_for_update(
                read=True, key_share=True
            ).one()
            db.execute(text("SET lock_timeout = '3s'"))
            user = SimpleNamespace(is_superuser=True, institution_id=None)
            assert _load_institution(db, user, r.inst_id, "de", lock=True)
        finally:
            importing.rollback()
            db.rollback()
            db.execute(text("RESET lock_timeout"))
            _delete_committed(db, r)


def test_extending_needs_no_confirmation_and_no_grace_period(test_db):
    inst = _make_institution(test_db, "ex301-long")
    client = _settings_client(test_db, _admin(test_db, inst))
    response = client.put(URL, json=_body(400, 1825))
    assert response.status_code == 200, response.text
    assert response.json()["active_from"] is None


def test_shortening_never_moves_the_start_date_forward(test_db):
    inst = _make_institution(test_db, "ex301-start")
    later = datetime.now(timezone.utc) + timedelta(days=60)
    inst.retention_active_from = later
    ResultRetentionService(test_db).apply_periods(
        inst, RetentionPeriods(90, 90), datetime.now(timezone.utc)
    )
    assert inst.retention_active_from == later


@pytest.mark.parametrize(
    "body", [_body(89, 730), _body(365, 1826), _body(400, 399), {}]
)
def test_out_of_bounds_periods_are_rejected(test_db, body):
    inst = _make_institution(test_db, "ex301-bounds")
    client = _settings_client(test_db, _admin(test_db, inst))
    assert client.put(URL, json=body).status_code == 422
    assert client.post(f"{URL}/preview", json=body).status_code == 422


@pytest.mark.parametrize(("answers", "grades"), [(89, 730), (365, 1826), (400, 399)])
def test_database_rejects_out_of_bounds_periods(test_db, answers, grades):
    inst = _make_institution(test_db, "ex301-check")
    inst.answer_retention_days, inst.grade_retention_days = answers, grades
    with pytest.raises(IntegrityError):
        test_db.flush()
    test_db.rollback()


def test_permission_and_tenant_boundaries(test_db):
    own = _make_institution(test_db, "ex301-own")
    other = _make_institution(test_db, "ex301-other")
    admin = _admin(test_db, own)
    client = _settings_client(test_db, admin)
    for call in (
        client.get(URL, params={"institution_id": other.id}),
        client.put(URL, params={"institution_id": other.id}, json=_body(400, 800)),
        client.post(
            f"{URL}/preview", params={"institution_id": other.id}, json=_body(400, 800)
        ),
        client.get(URL, params={"institution_id": 2_000_000_000}),
    ):
        assert call.status_code == 404, call.text

    nobody = _admin(test_db, own, email="ex301-nobody@rq.org", allowed=False)
    assert _settings_client(test_db, nobody).get(URL).status_code == 403

    root = _make_user(test_db, own, email="ex301-root@rq.org")
    test_db.commit()
    response = _settings_client(test_db, root).get(
        URL, params={"institution_id": other.id}
    )
    assert response.json()["institution_id"] == other.id


def test_change_without_audit_entry_is_refused(test_db):
    inst = _make_institution(test_db, "ex301-audit")
    client = _settings_client(test_db, _admin(test_db, inst))
    inst_id = inst.id

    def log_action(db, *args, **kwargs):
        db.rollback()

    with patch.object(AuditService, "log_action", side_effect=log_action):
        response = client.put(URL, json=_body(400, 800))
    assert response.status_code == 503
    test_db.expire_all()
    assert test_db.get(Institution, inst_id).answer_retention_days is None


def test_exam_date_is_a_plain_date():
    # The period starts at midnight UTC of the exam date; guards the cast.
    assert Exam.__table__.c.exam_date.type.python_type is date


def test_nightly_run_is_scheduled_and_loaded_by_the_worker():
    from celery_app import celery_app

    tasks = {e["task"] for e in celery_app.conf.beat_schedule.values()}
    assert "tasks.retention_tasks.purge_expired_results" in tasks
    assert "tasks.retention_tasks" in celery_app.conf.include
