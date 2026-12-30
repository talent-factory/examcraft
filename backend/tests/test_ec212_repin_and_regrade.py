"""EXAMCRAFT-212: re-pin and re-grade for exams with submissions."""

import json

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from enums import GradeStatus
from models.auth import AuditLog, User
from models.exam import Exam, ExamQuestion
from models.student import Student
from models.submission import Attempt, AttemptAnswer, Submission
from models.question_version import QuestionVersion
from models.submission import Grade, MoodleFeedbackPushJob
from services.grading.deterministic_grader import GradeOutcome
from services.grading_service import GradingService
from tests.review_workflow_support import (
    make_question,
    login,
    make_institution,
    make_user,
)
from tests.regrade_support import inline_regrade  # noqa: F401
from tests.test_ec189_review_workflow import _approve_flow, _versions
from tests.test_ec198_exam_version_pinning import EXAMS, _setup
from tests.test_ec209_pinned_version_review_stats import (
    _created_student_ids,
    _delete_created_students,  # noqa: F401  (autouse cleanup fixture)
    _pinned_exam_with_grade,
)

# EXAMCRAFT-206: API write paths must not be masked by the autopin hook.
pytestmark = pytest.mark.usefixtures("no_autopin_version", "inline_regrade")


@pytest.fixture()
def world(wf_world):
    return wf_world


@pytest.fixture()
def real_grading():
    """Opt-in marker fixture: keep the real deterministic grader."""


@pytest.fixture(autouse=True)
def _fixed_outcome(monkeypatch, request):
    """No LLM call: every re-graded answer scores 3 of 4 points."""
    if "real_grading" in request.fixturenames:
        return
    monkeypatch.setattr(
        GradingService,
        "_compute_outcome",
        lambda self, **kw: GradeOutcome(
            points_awarded=3.0,
            points_max=4.0,
            is_correct=None,
            status=GradeStatus.PROPOSED.value,
        ),
    )


def _url(exam_id, eq_id):
    return f"{EXAMS}/{exam_id}/questions/{eq_id}/repin-and-regrade"


def _grant_grade(db, user):
    role = user.roles[0]
    perms = json.loads(role.permissions)
    role.permissions = json.dumps(perms + ["submissions:grade"])
    db.commit()


def _prepare(wf_db, wf_client, world, grader=True):
    q, exam_id, eq, sub, student, v1, v2 = _pinned_exam_with_grade(
        wf_db, wf_client, world
    )
    exam_user = wf_db.get(User, wf_db.get(Exam, exam_id).created_by)
    if grader:
        _grant_grade(wf_db, exam_user)
    login(wf_client, exam_user)
    return q, exam_id, eq, sub, v1, v2, exam_user


def test_repin_regrades_and_keeps_manual_override(wf_db, wf_client, world):
    q, exam_id, eq, sub, v1, v2, _ = _prepare(wf_db, wf_client, world)
    grade = wf_db.query(Grade).order_by(Grade.id.desc()).first()
    grade.status = GradeStatus.APPROVED.value
    grade.points_awarded = 1.0
    wf_db.commit()

    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "Fehler"}
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["regrade_job"]["regraded_count"] == 1
    assert body["regrade_job"]["moodle_feedback_stale"] is False
    assert body["exam"]["questions"][0]["question_text"] == v2.question_text
    wf_db.expire_all()
    assert wf_db.get(ExamQuestion, eq.id).question_version_id == v2.id
    grade = wf_db.get(Grade, grade.id)
    assert grade.status == GradeStatus.PROPOSED.value
    assert grade.points_awarded == 3.0


def test_repin_keeps_manual_override_grades(wf_db, wf_client, world):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    grade = wf_db.query(Grade).order_by(Grade.id.desc()).first()
    grade.status = GradeStatus.MANUAL_OVERRIDE.value
    grade.points_awarded = 4.0
    wf_db.commit()

    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "Fehler"}
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["regrade_job"]["regraded_count"] == 0
    wf_db.expire_all()
    grade = wf_db.get(Grade, grade.id)
    assert grade.status == GradeStatus.MANUAL_OVERRIDE.value
    assert grade.points_awarded == 4.0
    assert wf_db.get(ExamQuestion, eq.id).question_version_id == v2.id


def test_repin_target_not_approved_or_other_question(wf_db, wf_client, world):
    inst, author, reviewer = world
    q, exam_id, eq, _, v1, v2, exam_user = _prepare(wf_db, wf_client, world)
    wf_db.query(QuestionVersion).filter_by(id=v2.id).update(
        {"review_status": "withdrawn"}
    )
    wf_db.commit()
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 400
    assert "exams_repin_target_not_approved" in resp.text

    other_q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, other_q.id)
    login(wf_client, exam_user)
    other = _versions(wf_db, other_q.id)[0]
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": other.id, "reason": "x"}
    )
    assert resp.status_code == 404
    assert "exams_repin_target_not_found" in resp.text
    wf_db.expire_all()
    assert wf_db.get(ExamQuestion, eq.id).question_version_id == v1.id


def test_repin_same_version_and_missing_reason(wf_db, wf_client, world):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v1.id, "reason": "x"}
    )
    assert resp.status_code == 409
    assert "exams_repin_same_version" in resp.text
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "  "}
    )
    assert resp.status_code == 422
    assert "exams_repin_reason_required" in resp.text


def test_repin_without_submissions_points_to_adopt(wf_db, wf_client, world):
    q, exam_id, exam_user, _ = _setup(wf_db, wf_client, world)
    _grant_grade(wf_db, exam_user)
    login(wf_client, exam_user)
    v1, v2 = _versions(wf_db, q.id)
    eq = wf_db.query(ExamQuestion).filter_by(exam_id=exam_id).one()
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 409
    assert "exams_repin_no_submissions" in resp.text


def test_repin_is_blocked_on_free_tier_for_open_ended(wf_db, wf_client, world):
    """EXAMCRAFT-49: the re-grade calls the LLM, so ``llm_grading`` gates it;
    nothing changes (pin, grades, no job)."""
    q, exam_id, eq, sub, v1, v2, _ = _prepare(wf_db, wf_client, world)
    inst, _, _ = world
    inst.subscription_tier = "free"
    wf_db.commit()
    grade = wf_db.query(Grade).order_by(Grade.id.desc()).first()
    before = (grade.status, grade.points_awarded)

    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "Fehler"}
    )
    assert resp.status_code == 402, resp.text
    assert resp.json()["error_code"] == "auswertung_llm_grading_not_in_tier"
    wf_db.expire_all()
    assert wf_db.get(ExamQuestion, eq.id).question_version_id == v1.id
    grade = wf_db.get(Grade, grade.id)
    assert (grade.status, grade.points_awarded) == before


def test_repin_requires_both_permissions(wf_db, wf_client, world):
    inst, _, _ = world
    _, exam_id, eq, _, v1, v2, exam_user = _prepare(
        wf_db, wf_client, world, grader=False
    )
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 403

    assistant = make_user(wf_db, inst.id, ["submissions:grade"])
    wf_db.commit()
    login(wf_client, assistant)
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 403
    wf_db.expire_all()
    assert wf_db.get(ExamQuestion, eq.id).question_version_id == v1.id


def test_repin_foreign_institution_gets_404(wf_db, wf_client, world):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    foreign_inst = make_institution(wf_db)
    foreign = make_user(wf_db, foreign_inst.id, ["create_exams", "submissions:grade"])
    wf_db.commit()
    login(wf_client, foreign)
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 404
    wf_db.expire_all()
    assert wf_db.get(ExamQuestion, eq.id).question_version_id == v1.id


def test_repin_writes_audit_entry(wf_db, wf_client, world):
    _, exam_id, eq, _, v1, v2, exam_user = _prepare(wf_db, wf_client, world)
    resp = wf_client.post(
        _url(exam_id, eq.id),
        json={"target_version_id": v2.id, "reason": "Falsche Musterlösung"},
    )
    assert resp.status_code == 202, resp.text
    wf_db.expire_all()
    entry = (
        wf_db.query(AuditLog)
        .filter_by(action="repin_regrade_exam_question", resource_id=str(exam_id))
        .one()
    )
    assert entry.user_id == exam_user.id
    data = entry.additional_data
    data = json.loads(data) if isinstance(data, str) else data
    assert data["from_version_id"] == v1.id
    assert data["to_version_id"] == v2.id
    assert data["reason"] == "Falsche Musterlösung"
    assert isinstance(data["regrade_job_id"], int)


@pytest.mark.parametrize("pushed,expected", [(True, True), (False, False)])
def test_repin_flags_stale_moodle_feedback(wf_db, wf_client, world, pushed, expected):
    inst, _, _ = world
    _, exam_id, eq, _, v1, v2, exam_user = _prepare(wf_db, wf_client, world)
    eq.external_refs = {"moodle_quiz_id": 5, "moodle_slot": 1}
    if pushed:
        wf_db.add(
            MoodleFeedbackPushJob(
                institution_id=inst.id,
                exam_id=exam_id,
                status="completed",
                triggered_by=exam_user.id,
            )
        )
    wf_db.commit()
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["regrade_job"]["moodle_feedback_stale"] is expected
    wf_db.expire_all()
    assert wf_db.get(ExamQuestion, eq.id).external_refs == {
        "moodle_quiz_id": 5,
        "moodle_slot": 1,
    }


def test_repin_marks_job_failed_when_regrade_raises(
    wf_db, wf_client, world, monkeypatch
):
    """EXAMCRAFT-214: the pin is committed before the re-grade runs, so a failing
    re-grade ends as a failed job, not as a rolled-back pin."""
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)

    def boom(self, **kw):
        raise RuntimeError("grading down")

    monkeypatch.setattr(GradingService, "regrade_after_correct_answer_update", boom)
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["regrade_job"]["status"] == "failed"
    wf_db.expire_all()
    assert wf_db.get(ExamQuestion, eq.id).question_version_id == v2.id


@pytest.mark.parametrize("status", ["pending", "in_review", "rejected", "withdrawn"])
def test_repin_target_must_be_approved(wf_db, wf_client, world, status):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    wf_db.query(QuestionVersion).filter_by(id=v2.id).update({"review_status": status})
    wf_db.commit()
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 400
    assert "exams_repin_target_not_approved" in resp.text


def test_repin_reason_too_long_and_unknown_target(wf_db, wf_client, world):
    _, exam_id, eq, _, _, v2, _ = _prepare(wf_db, wf_client, world)
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x" * 501}
    )
    assert resp.status_code == 422
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": 10**9, "reason": "x"}
    )
    assert resp.status_code == 404
    assert "exams_repin_target_not_found" in resp.text


def test_newer_version_hint_for_frozen_exam_with_submissions(wf_db, wf_client, world):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    wf_db.query(Exam).filter_by(id=exam_id).update({"status": "finalized"})
    wf_db.commit()
    row = wf_client.get(f"{EXAMS}/{exam_id}").json()["questions"][0]
    assert row["newer_version"] == {"id": v2.id, "version_number": 2}


def test_repin_aborts_when_audit_cannot_be_written(
    wf_db, wf_client, world, monkeypatch
):
    from services.audit_service import AuditService

    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    monkeypatch.setattr(AuditService, "log_action", staticmethod(lambda *a, **k: None))
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 500
    wf_db.expire_all()
    assert wf_db.get(ExamQuestion, eq.id).question_version_id == v1.id


def test_repin_regrades_against_the_new_version(wf_db, wf_client, world, real_grading):
    """The answer is graded with v2's model answer, not the pinned v1's."""
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    for version, correct in ((v1, "Antwort"), (v2, "Andere Antwort")):
        wf_db.query(QuestionVersion).filter_by(id=version.id).update(
            {
                "question_type": "single_choice",
                "options": ["Antwort", "Andere Antwort"],
                "correct_answer": correct,
            }
        )
    grade = wf_db.query(Grade).order_by(Grade.id.desc()).first()
    grade.status = GradeStatus.APPROVED.value
    grade.points_awarded = 4.0
    wf_db.commit()

    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "Fehler"}
    )
    assert resp.status_code == 202, resp.text
    wf_db.expire_all()
    grade = wf_db.get(Grade, grade.id)
    assert grade.points_awarded == 0.0
    assert grade.is_correct is False
    assert grade.status == GradeStatus.PROPOSED.value


def _add_graded_answer(wf_db, inst_id, exam_id, eq_id, status, points=1.0):
    """Another student's answer with a grade on position ``eq_id``."""
    student = Student(
        institution_id=inst_id,
        external_id=f"ec212-{exam_id}-{eq_id}-{len(_created_student_ids)}@test.org",
        display_name="S212",
    )
    wf_db.add(student)
    wf_db.flush()
    _created_student_ids.append(student.id)
    sub = Submission(exam_id=exam_id, student_id=student.id, scoring_strategy="latest")
    wf_db.add(sub)
    wf_db.flush()
    att = Attempt(
        submission_id=sub.id,
        institution_id=inst_id,
        attempt_number=1,
        source="moodle_csv",
        source_attempt_id=f"ec212|{student.id}",
    )
    wf_db.add(att)
    wf_db.flush()
    ans = AttemptAnswer(attempt_id=att.id, exam_question_id=eq_id, given_answer="A")
    wf_db.add(ans)
    wf_db.flush()
    grade = Grade(
        attempt_answer_id=ans.id,
        points_awarded=points,
        points_max=4.0,
        status=status,
        is_correct=None,
        llm_confidence=0.5,
    )
    wf_db.add(grade)
    sub.graded_attempt_id = att.id
    wf_db.commit()
    return grade.id


def test_repin_mixed_grades_only_resets_non_override(wf_db, wf_client, world):
    inst, _, _ = world
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    override_id = _add_graded_answer(
        wf_db, inst.id, exam_id, eq.id, GradeStatus.MANUAL_OVERRIDE.value, points=4.0
    )
    approved_id = _add_graded_answer(
        wf_db, inst.id, exam_id, eq.id, GradeStatus.APPROVED.value
    )
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 202, resp.text
    # The seeded grade (proposed) and the approved one are re-graded.
    assert resp.json()["regrade_job"]["regraded_count"] == 2
    wf_db.expire_all()
    override = wf_db.get(Grade, override_id)
    assert (override.status, override.points_awarded) == (
        GradeStatus.MANUAL_OVERRIDE.value,
        4.0,
    )
    approved = wf_db.get(Grade, approved_id)
    assert (approved.status, approved.points_awarded) == (
        GradeStatus.PROPOSED.value,
        3.0,
    )


def test_repin_leaves_other_positions_and_exams_untouched(wf_db, wf_client, world):
    inst, author, reviewer = world
    q, exam_id, eq, _, v1, v2, exam_user = _prepare(wf_db, wf_client, world)

    # A second position on the same exam, graded and approved.
    q2 = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, q2.id)
    login(wf_client, exam_user)
    wf_db.query(Exam).filter_by(id=exam_id).update({"status": "draft"})
    wf_db.commit()
    added = wf_client.post(
        f"{EXAMS}/{exam_id}/questions", json={"question_ids": [q2.id]}
    )
    assert added.status_code == 200, added.text
    eq2 = wf_db.query(ExamQuestion).filter_by(exam_id=exam_id, question_id=q2.id).one()
    other_position = _add_graded_answer(
        wf_db, inst.id, exam_id, eq2.id, GradeStatus.APPROVED.value
    )

    # A second exam that pins the same question to v1.
    other_exam = wf_client.post(f"{EXAMS}/", json={"title": "Andere Prüfung"}).json()
    assert (
        wf_client.post(
            f"{EXAMS}/{other_exam['id']}/questions", json={"question_ids": [q.id]}
        ).status_code
        == 200
    )
    eq3 = wf_db.query(ExamQuestion).filter_by(exam_id=other_exam["id"]).one()
    wf_db.query(ExamQuestion).filter_by(id=eq3.id).update(
        {"question_version_id": v1.id}
    )
    wf_db.commit()
    other_exam_grade = _add_graded_answer(
        wf_db, inst.id, other_exam["id"], eq3.id, GradeStatus.APPROVED.value
    )

    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 202, resp.text
    wf_db.expire_all()
    for grade_id in (other_position, other_exam_grade):
        grade = wf_db.get(Grade, grade_id)
        assert grade.status == GradeStatus.APPROVED.value
        assert grade.points_awarded == 1.0
    assert wf_db.get(ExamQuestion, eq3.id).question_version_id == v1.id


def test_repin_rejected_for_read_all_bypass_user(wf_db, wf_client, world):
    inst, _, _ = world
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    admin = make_user(
        wf_db, inst.id, ["create_exams", "submissions:grade", "exams:read_all"]
    )
    wf_db.query(Exam).filter_by(id=exam_id).update({"visibility": "private"})
    wf_db.commit()
    login(wf_client, admin)
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 404
    wf_db.expire_all()
    assert wf_db.get(ExamQuestion, eq.id).question_version_id == v1.id


def test_repin_fails_the_job_when_question_metadata_is_missing(
    wf_db, wf_client, world, monkeypatch
):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    monkeypatch.setattr(GradingService, "_load_question_lookup", lambda self, a: {})
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["regrade_job"]["status"] == "failed"


def test_repin_locks_the_grades_of_the_position(wf_db, wf_client, world):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    statements = []

    def capture(conn, cursor, statement, *args):
        statements.append(statement)

    engine = wf_db.get_bind()
    event.listen(engine, "before_cursor_execute", capture)
    try:
        resp = wf_client.post(
            _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
        )
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert resp.status_code == 202, resp.text
    assert any("FOR UPDATE" in s and "grades" in s for s in statements)


def test_audit_failure_rolls_back_grades_too(wf_db, wf_client, world, monkeypatch):
    from services.audit_service import AuditService

    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    grade = wf_db.query(Grade).order_by(Grade.id.desc()).first()
    grade.status = GradeStatus.APPROVED.value
    grade.points_awarded = 1.0
    wf_db.commit()
    monkeypatch.setattr(AuditService, "log_action", staticmethod(lambda *a, **k: None))
    assert (
        wf_client.post(
            _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
        ).status_code
        == 500
    )
    wf_db.expire_all()
    grade = wf_db.get(Grade, grade.id)
    assert (grade.status, grade.points_awarded) == (GradeStatus.APPROVED.value, 1.0)


@pytest.mark.parametrize(
    "refs,job_status,other_exam,expected",
    [
        (None, "completed", False, False),
        ({"moodle_slot": 1}, "completed", False, False),
        ({"moodle_quiz_id": 5}, "failed", False, True),
        ({"moodle_quiz_id": 5}, "queued", False, False),
        ({"moodle_quiz_id": 5}, "completed", True, False),
        ({"moodle_quiz_id": 5}, "completed", False, True),
    ],
)
def test_moodle_feedback_stale_edge_cases(
    wf_db, wf_client, world, refs, job_status, other_exam, expected
):
    inst, _, _ = world
    _, exam_id, eq, _, v1, v2, exam_user = _prepare(wf_db, wf_client, world)
    eq.external_refs = refs
    target_exam = exam_id
    if other_exam:
        target_exam = wf_client.post(f"{EXAMS}/", json={"title": "Fremd"}).json()["id"]
    wf_db.add(
        MoodleFeedbackPushJob(
            institution_id=inst.id,
            exam_id=target_exam,
            status=job_status,
            triggered_by=exam_user.id,
        )
    )
    wf_db.commit()
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["regrade_job"]["moodle_feedback_stale"] is expected


def test_repin_resets_review_fields_and_writes_grade_history(wf_db, wf_client, world):
    from datetime import datetime, timezone

    from models.submission import GradeHistory

    _, exam_id, eq, _, v1, v2, exam_user = _prepare(wf_db, wf_client, world)
    grade = wf_db.query(Grade).order_by(Grade.id.desc()).first()
    grade.status = GradeStatus.APPROVED.value
    grade.points_awarded = 1.0
    grade.reviewer_id = exam_user.id
    grade.reviewed_at = datetime.now(timezone.utc)
    grade.reviewer_note = "ok"
    wf_db.commit()
    grade_id = grade.id

    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 202, resp.text
    wf_db.expire_all()
    grade = wf_db.get(Grade, grade_id)
    assert grade.reviewer_id is None
    assert grade.reviewed_at is None
    assert grade.reviewer_note == "ok"  # note is kept (EXAMCRAFT-52)
    entry = (
        wf_db.query(GradeHistory)
        .filter(
            GradeHistory.grade_id == grade_id,
            GradeHistory.change_reason == "regrade_after_correct_answer_update",
        )
        .order_by(GradeHistory.id.desc())
        .first()
    )
    assert entry.old_status == GradeStatus.APPROVED.value
    assert entry.new_status == GradeStatus.PROPOSED.value
    assert entry.changed_by == exam_user.id
    assert entry.change_reason == "regrade_after_correct_answer_update"


def test_repin_still_answers_when_the_moodle_check_breaks_the_session(
    wf_db, wf_client, world, monkeypatch
):
    """A DB error in the post-commit stale check must not turn into a 500."""
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    import api.exams as exams_api

    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)

    def broken(db, exam_id):
        try:
            db.execute(text("SELECT * FROM table_that_does_not_exist"))
        except SQLAlchemyError:
            raise  # leaves the Postgres transaction aborted, as in production

    monkeypatch.setattr(exams_api, "_moodle_feedback_stale", broken)
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["regrade_job"]["moodle_feedback_stale"] is True
    wf_db.expire_all()
    assert wf_db.get(ExamQuestion, eq.id).question_version_id == v2.id


def test_repin_reports_a_distinct_code_when_the_response_cannot_be_built(
    wf_db, wf_client, world, monkeypatch
):
    """After the commit a failure is not a failed re-pin: own code, pin stays."""
    import api.exams as exams_api

    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)

    def boom(exam):
        raise RuntimeError("serialisation failed")

    monkeypatch.setattr(exams_api, "_exam_detail_to_out", boom)
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 500
    assert "exams_repin_response_failed" in resp.text
    wf_db.expire_all()
    assert wf_db.get(ExamQuestion, eq.id).question_version_id == v2.id


def test_repin_of_a_position_without_answers_moves_the_pin_only(
    wf_db, wf_client, world
):
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    answer_ids = [
        a.id for a in wf_db.query(AttemptAnswer).filter_by(exam_question_id=eq.id).all()
    ]
    wf_db.query(Grade).filter(Grade.attempt_answer_id.in_(answer_ids)).delete(
        synchronize_session=False
    )
    wf_db.query(AttemptAnswer).filter(AttemptAnswer.id.in_(answer_ids)).delete(
        synchronize_session=False
    )
    wf_db.commit()
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["regrade_job"]["regraded_count"] == 0
    wf_db.expire_all()
    assert wf_db.get(ExamQuestion, eq.id).question_version_id == v2.id


def test_repin_answers_a_foreign_version_like_a_missing_one(wf_db, wf_client, world):
    """A version id of another question must not be distinguishable from none."""
    inst, author, reviewer = world
    _, exam_id, eq, _, v1, v2, exam_user = _prepare(wf_db, wf_client, world)
    other_q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, other_q.id)
    login(wf_client, exam_user)
    foreign = _versions(wf_db, other_q.id)[0]

    foreign_resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": foreign.id, "reason": "x"}
    )
    missing_resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": 10**9, "reason": "x"}
    )
    assert foreign_resp.status_code == missing_resp.status_code == 404
    assert foreign_resp.json() == missing_resp.json()


# ---------------------------------------------------------------------------
# EXAMCRAFT-215: concurrency, submission totals, 500 response body
# ---------------------------------------------------------------------------


@pytest.mark.real_commit
def test_regrade_locks_the_grade_row_only_after_the_model_calls(
    wf_db, wf_client, world, monkeypatch
):
    """A second connection can lock the row during the model call (nobody waits
    minutes, EXAMCRAFT-439), but not between the write and the commit.

    Fails when ``with_for_update`` is removed: an uncommitted UPDATE locks the
    row as well, so the probe runs before the aggregate is written.
    """
    _, _, eq, _, _, _, _ = _prepare(wf_db, wf_client, world)
    grade_id = (
        wf_db.query(Grade.id)
        .join(AttemptAnswer, Grade.attempt_answer_id == AttemptAnswer.id)
        .filter(AttemptAnswer.exam_question_id == eq.id)
        .scalar()
    )
    engine = wf_db.get_bind()
    probes = []

    position_id = eq.id

    def probe_second_connection(table="grades", row_id=grade_id):
        with engine.connect() as other:
            try:
                other.execute(
                    text(f"SELECT id FROM {table} WHERE id = :i FOR UPDATE NOWAIT"),
                    {"i": row_id},
                )
                probes.append("acquired")
            except DBAPIError as exc:
                # 55P03 = lock_not_available; any other error must not pass
                probes.append(
                    getattr(exc.orig, "pgcode", None)
                    or getattr(exc.orig, "sqlstate", None)
                )
            finally:
                other.rollback()

    def probe_and_grade(self, **kw):
        probe_second_connection()
        return GradeOutcome(
            points_awarded=3.0,
            points_max=4.0,
            is_correct=None,
            status=GradeStatus.PROPOSED.value,
        )

    real_refresh = GradingService._refresh_submission_aggregate

    def probe_and_refresh(self, submission_id):
        probe_second_connection()
        # A re-pin has to wait until the grades are committed.
        probe_second_connection("exam_questions", position_id)
        real_refresh(self, submission_id)

    monkeypatch.setattr(GradingService, "_compute_outcome", probe_and_grade)
    monkeypatch.setattr(
        GradingService, "_refresh_submission_aggregate", probe_and_refresh
    )
    # Without autoflush nothing has been written when the second probe runs.
    wf_db.autoflush = False
    regraded = GradingService(wf_db).regrade_after_correct_answer_update(
        exam_question_id=eq.id, strict=True
    )
    wf_db.rollback()
    assert regraded == 1
    assert probes == ["acquired", "55P03", "55P03"]


@pytest.mark.real_commit
def test_regrade_sees_a_manual_override_committed_by_another_session(
    wf_db, wf_client, world
):
    """A stale, already loaded grade must not overwrite a concurrent override.

    Fails when ``populate_existing`` is removed: the session would keep the
    stale ``approved`` state and reset the override.
    """
    _, _, eq, _, _, _, _ = _prepare(wf_db, wf_client, world)
    grade = (
        wf_db.query(Grade)
        .join(AttemptAnswer, Grade.attempt_answer_id == AttemptAnswer.id)
        .filter(AttemptAnswer.exam_question_id == eq.id)
        .one()
    )
    grade.status = GradeStatus.APPROVED.value
    grade.points_awarded = 1.0
    wf_db.commit()
    grade_id = grade.id
    # Load the grade (and its answer) into the session; no commit afterwards,
    # so the identity map keeps the ``approved`` state.
    stale = wf_db.get(Grade, grade_id)
    assert stale.status == GradeStatus.APPROVED.value

    engine = wf_db.get_bind()
    with engine.begin() as other:
        other.execute(
            text("UPDATE grades SET status = :s, points_awarded = 4.0 WHERE id = :i"),
            {"s": GradeStatus.MANUAL_OVERRIDE.value, "i": grade_id},
        )

    regraded = GradingService(wf_db).regrade_after_correct_answer_update(
        exam_question_id=eq.id, strict=True
    )
    wf_db.commit()
    assert regraded == 0
    wf_db.expire_all()
    kept = wf_db.get(Grade, grade_id)
    assert (kept.status, kept.points_awarded) == (
        GradeStatus.MANUAL_OVERRIDE.value,
        4.0,
    )


def test_repin_recomputes_the_submission_totals_with_an_override(
    wf_db, wf_client, world
):
    """Two attempts, one ``manual_override``: the totals follow the better one.

    With strategy ``best`` the override (4 of 4) beats the re-graded attempt
    (3 of 4). Were the override reset by the re-grade, both would score 3 and
    the lower attempt id would win, so the totals would drop to 3.
    """
    inst, _, _ = world
    _, exam_id, eq, sub, _, v2, _ = _prepare(wf_db, wf_client, world)
    first_attempt_id = wf_db.get(Submission, sub.id).graded_attempt_id
    attempt = Attempt(
        submission_id=sub.id,
        institution_id=inst.id,
        attempt_number=2,
        source="moodle_csv",
        source_attempt_id=f"ec215|{sub.id}",
    )
    wf_db.add(attempt)
    wf_db.flush()
    answer = AttemptAnswer(
        attempt_id=attempt.id, exam_question_id=eq.id, given_answer="B"
    )
    wf_db.add(answer)
    wf_db.flush()
    override = Grade(
        attempt_answer_id=answer.id,
        points_awarded=4.0,
        points_max=4.0,
        status=GradeStatus.MANUAL_OVERRIDE.value,
        is_correct=None,
        llm_confidence=0.5,
    )
    wf_db.add(override)
    wf_db.query(Submission).filter_by(id=sub.id).update({"scoring_strategy": "best"})
    wf_db.commit()
    override_id = override.id

    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["regrade_job"]["regraded_count"] == 1
    wf_db.expire_all()
    kept = wf_db.get(Grade, override_id)
    assert (kept.status, kept.points_awarded) == (
        GradeStatus.MANUAL_OVERRIDE.value,
        4.0,
    )
    submission = wf_db.get(Submission, sub.id)
    assert submission.graded_attempt_id == attempt.id != first_attempt_id
    assert submission.total_points_awarded == 4.0
    assert submission.total_points_max == 4.0
    assert submission.percentage == pytest.approx(100.0)


def test_repin_with_missing_question_metadata_fails_the_job_not_the_request(
    wf_db, wf_client, world, monkeypatch
):
    """EXAMCRAFT-214: replaces the former generic-500 contract. The pin is
    committed before the re-grade runs, so missing metadata ends as a failed
    job with its own code while the request itself is answered with 202."""
    _, exam_id, eq, _, v1, v2, _ = _prepare(wf_db, wf_client, world)
    monkeypatch.setattr(GradingService, "_load_question_lookup", lambda self, a: {})
    resp = wf_client.post(
        _url(exam_id, eq.id), json={"target_version_id": v2.id, "reason": "x"}
    )
    assert resp.status_code == 202, resp.text
    job = resp.json()["regrade_job"]
    assert job["status"] == "failed"
    assert job["error_codes"] == ["regrade_failed"]
    wf_db.expire_all()
    assert wf_db.get(ExamQuestion, eq.id).question_version_id == v2.id
