"""API tests for /api/v1/exams/{id}/review-queue + /api/v1/grades/*.

Covers: filters, RBAC, multi-tenancy, approve/override/bulk-approve.
The re-grading endpoint has its own test.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from database import get_db
from enums import GradeStatus
from main import app
from models.auth import Institution, User, UserStatus
from models.exam import Exam, ExamQuestion
from services.grading_service import GradingService
from services.question_version_service import create_question
from models.student import Student
from models.submission import (
    Attempt,
    AttemptAnswer,
    Grade,
    Submission,
)
from utils.auth_utils import get_current_user, get_current_active_user


# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------


def _make_institution(
    db: Session, slug: str, *, tier: str = "professional"
) -> Institution:
    inst = Institution(
        name=f"RQ-{slug}",
        slug=f"rq-{slug}",
        subscription_tier=tier,
        max_users=10,
        max_documents=100,
        max_questions_per_month=1000,
    )
    db.add(inst)
    db.flush()
    return inst


def _make_user(
    db: Session,
    inst: Institution,
    *,
    email: str,
    is_superuser: bool = True,
) -> User:
    user = User(
        email=email,
        first_name="X",
        last_name="Y",
        password_hash="dummy",  # pragma: allowlist secret
        institution_id=inst.id,
        status=UserStatus.ACTIVE.value,
        is_superuser=is_superuser,
    )
    db.add(user)
    db.flush()
    return user


def _seed_exam_with_proposed_grades(
    db: Session, inst: Institution, *, count: int = 3
) -> tuple[Exam, list[Grade]]:
    """``count`` open_ended answers from ``count`` different
    students. Confidence descending by index, so sorting is
    observable."""
    qr = create_question(
        db,
        content={
            "question_text": "Erkläre Polymorphie.",
            "question_type": "open_ended",
            "correct_answer": "Methoden mit gleichem Namen, unterschiedlicher Implementierung.",
            "difficulty": "medium",
            "topic": "OOP",
        },
        institution_id=inst.id,
    )
    db.add(qr)
    db.flush()
    exam = Exam(
        title="Review Queue API",
        course="OOP",
        exam_date=date(2026, 5, 15),
        passing_percentage=50.0,
        total_points=4.0,
        status="finalized",
        language="de",
        institution_id=inst.id,
    )
    db.add(exam)
    db.flush()
    eq = ExamQuestion(exam_id=exam.id, question_id=qr.id, position=1, points=4.0)
    db.add(eq)
    db.flush()

    grades: list[Grade] = []
    for idx in range(count):
        student = Student(
            institution_id=inst.id,
            external_id=f"st{idx}@rq.org",
            display_name=f"S{idx}",
        )
        db.add(student)
        db.flush()
        sub = Submission(
            exam_id=exam.id, student_id=student.id, scoring_strategy="latest"
        )
        db.add(sub)
        db.flush()
        att = Attempt(
            submission_id=sub.id,
            institution_id=inst.id,
            attempt_number=1,
            source="moodle_csv",
            source_attempt_id=f"st{idx}|1",
        )
        db.add(att)
        db.flush()
        ans = AttemptAnswer(
            attempt_id=att.id,
            exam_question_id=eq.id,
            given_answer=f"Antwort {idx}",
        )
        db.add(ans)
        db.flush()
        grade = Grade(
            attempt_answer_id=ans.id,
            points_awarded=2.0,
            points_max=4.0,
            status=GradeStatus.PROPOSED.value,
            is_correct=None,
            llm_confidence=0.3 + 0.2 * idx,  # 0.3 / 0.5 / 0.7
            llm_rationale=f"Begründung {idx}",
            llm_matched_aspects=[f"matched-{idx}"],
            llm_missing_aspects=[f"missing-{idx}"],
        )
        db.add(grade)
        grades.append(grade)
    db.commit()
    return exam, grades


def _mark_viewed(test_db: Session, user: User, grades: list[Grade]) -> None:
    """EXAMCRAFT-49: bulk approval only takes grades the user has viewed."""
    for grade in grades:
        grade.viewed_at = datetime.now(timezone.utc)
        grade.viewed_by = user.id
    test_db.commit()


def _client(test_db: Session, user: User) -> TestClient:
    """TestClient with DB + user override. Ensures the grades routes are
    registered in case the lifespan doesn't load them via importlib in
    test environments."""
    import api.grades as grades_module

    if grades_module.router_grades not in app.router.routes:
        app.include_router(grades_module.router_grades)
    if grades_module.router_exams_review_queue not in app.router.routes:
        app.include_router(grades_module.router_exams_review_queue)

    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_current_active_user] = lambda: user
    return TestClient(app, raise_server_exceptions=True)


# ---------------------------------------------------------------------------
# Review-Queue
# ---------------------------------------------------------------------------


def test_review_queue_returns_proposed_open_ended_sorted_by_confidence(
    test_db: Session,
) -> None:
    inst = _make_institution(test_db, "list")
    user = _make_user(test_db, inst, email="list@rq.org")
    exam, grades = _seed_exam_with_proposed_grades(test_db, inst, count=3)
    client = _client(test_db, user)

    response = client.get(f"/api/v1/exams/{exam.id}/review-queue")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 3
    confidences = [item["confidence"] for item in body["items"]]
    # Ascending order — lowest first.
    assert confidences == sorted(confidences)
    # First entry contains question + model answer + aspects.
    first = body["items"][0]
    assert first["question_text"] == "Erkläre Polymorphie."
    assert first["correct_answer"].startswith("Methoden")
    assert "matched-0" in first["matched_aspects"]


def test_review_queue_filter_by_confidence_min_max(test_db: Session) -> None:
    inst = _make_institution(test_db, "filter")
    user = _make_user(test_db, inst, email="filter@rq.org")
    exam, _ = _seed_exam_with_proposed_grades(test_db, inst, count=3)
    client = _client(test_db, user)

    response = client.get(
        f"/api/v1/exams/{exam.id}/review-queue",
        params={"confidence_min": 0.4, "confidence_max": 0.6},
    )
    assert response.status_code == 200
    confidences = [item["confidence"] for item in response.json()["items"]]
    assert all(0.4 <= c <= 0.6 for c in confidences)
    assert len(confidences) == 1


def test_review_queue_invalid_range_returns_400(test_db: Session) -> None:
    inst = _make_institution(test_db, "rng")
    user = _make_user(test_db, inst, email="rng@rq.org")
    exam, _ = _seed_exam_with_proposed_grades(test_db, inst, count=1)
    client = _client(test_db, user)

    response = client.get(
        f"/api/v1/exams/{exam.id}/review-queue",
        params={"confidence_min": 0.9, "confidence_max": 0.1},
    )
    assert response.status_code == 400
    assert response.json()["error_code"] == "grades_confidence_range_invalid"


def test_review_queue_blocks_foreign_institution(test_db: Session) -> None:
    inst_a = _make_institution(test_db, "a")
    inst_b = _make_institution(test_db, "b")
    user_b = _make_user(test_db, inst_b, email="b@rq.org")
    exam_a, _ = _seed_exam_with_proposed_grades(test_db, inst_a, count=1)
    client = _client(test_db, user_b)

    response = client.get(f"/api/v1/exams/{exam_a.id}/review-queue")
    # 404 instead of 403 — no information leak.
    assert response.status_code == 404
    assert response.json()["error_code"] == "grades_exam_not_found"


# ---------------------------------------------------------------------------
# Approve / Override / Bulk-Approve
# ---------------------------------------------------------------------------


def test_approve_grade_changes_status(test_db: Session) -> None:
    inst = _make_institution(test_db, "approve")
    user = _make_user(test_db, inst, email="ap@rq.org")
    _, grades = _seed_exam_with_proposed_grades(test_db, inst, count=1)
    client = _client(test_db, user)

    response = client.post(f"/api/v1/grades/{grades[0].id}/approve")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "approved"
    assert body["reviewer_id"] == user.id


def test_override_grade_writes_points_and_note(test_db: Session) -> None:
    inst = _make_institution(test_db, "override")
    user = _make_user(test_db, inst, email="ov@rq.org")
    _, grades = _seed_exam_with_proposed_grades(test_db, inst, count=1)
    client = _client(test_db, user)

    response = client.post(
        f"/api/v1/grades/{grades[0].id}/override",
        json={"points_awarded": 3.5, "reviewer_note": "Vererbung erwähnt"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "manual_override"
    assert body["points_awarded"] == 3.5
    assert body["reviewer_note"] == "Vererbung erwähnt"


def test_override_rejects_points_above_max(
    test_db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    inst = _make_institution(test_db, "ovmax")
    user = _make_user(test_db, inst, email="ovmax@rq.org")
    _, grades = _seed_exam_with_proposed_grades(test_db, inst, count=1)
    client = _client(test_db, user)

    with caplog.at_level(logging.WARNING):
        response = client.post(
            f"/api/v1/grades/{grades[0].id}/override",
            json={"points_awarded": 99.0},
            headers={"Accept-Language": "en"},
        )
    assert response.status_code == 422
    body = response.json()
    assert body["error_code"] == "grades_override_invalid"
    # The service's German range message stays server-side (TF-773 PR 2a):
    # the client gets the translated sentence, the log keeps the reason.
    assert "ausserhalb" not in body["detail"]
    assert "ausserhalb" in caplog.text


def test_grade_action_blocks_foreign_institution(test_db: Session) -> None:
    inst_a = _make_institution(test_db, "ga")
    inst_b = _make_institution(test_db, "gb")
    user_b = _make_user(test_db, inst_b, email="gb@rq.org")
    _, grades_a = _seed_exam_with_proposed_grades(test_db, inst_a, count=1)
    client = _client(test_db, user_b)

    response = client.post(f"/api/v1/grades/{grades_a[0].id}/approve")
    assert response.status_code == 404
    assert response.json()["error_code"] == "grades_not_found"


def test_bulk_approve_confidence_min_only_narrows_selection(test_db: Session) -> None:
    """EXAMCRAFT-49: ``confidence_min`` is an extra guard on the explicit
    selection, never a selector of its own."""
    inst = _make_institution(test_db, "bulk")
    user = _make_user(test_db, inst, email="bulk@rq.org")
    exam, grades = _seed_exam_with_proposed_grades(test_db, inst, count=3)
    # Confidences 0.3 / 0.5 / 0.7; selection = all three, guard 0.5 → 2 pass.
    _mark_viewed(test_db, user, grades)
    client = _client(test_db, user)

    response = client.post(
        "/api/v1/grades/bulk-approve",
        json={
            "exam_id": exam.id,
            "grade_ids": [g.id for g in grades],
            "confidence_min": 0.5,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["approved_count"] == 2
    assert set(body["grade_ids"]) == {g.id for g in grades if g.llm_confidence >= 0.5}


def test_bulk_approve_by_grade_ids(test_db: Session) -> None:
    inst = _make_institution(test_db, "bulkids")
    user = _make_user(test_db, inst, email="bulkids@rq.org")
    exam, grades = _seed_exam_with_proposed_grades(test_db, inst, count=3)
    _mark_viewed(test_db, user, grades)
    client = _client(test_db, user)

    response = client.post(
        "/api/v1/grades/bulk-approve",
        json={"exam_id": exam.id, "grade_ids": [grades[0].id, grades[2].id]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["approved_count"] == 2


@pytest.mark.parametrize(
    ("tier", "allowed"),
    [
        ("free", False),
        ("starter", False),
        ("professional", True),
        ("enterprise", True),
    ],
)
def test_bulk_approve_tier_gate(test_db: Session, tier: str, allowed: bool) -> None:
    """TF-970: bulk-approve is Pro+ (``review_bulk`` in ``_TIER_LIMITS``).
    Below that the endpoint answers 402 before touching a grade."""
    inst = _make_institution(test_db, f"bulktier-{tier}", tier=tier)
    user = _make_user(test_db, inst, email=f"bulktier-{tier}@rq.org")
    exam, grades = _seed_exam_with_proposed_grades(test_db, inst, count=2)
    _mark_viewed(test_db, user, grades)
    client = _client(test_db, user)

    response = client.post(
        "/api/v1/grades/bulk-approve",
        json={"exam_id": exam.id, "grade_ids": [g.id for g in grades]},
    )

    if allowed:
        assert response.status_code == 200, response.text
        assert response.json()["approved_count"] == 2
        return
    assert response.status_code == 402, response.text
    body = response.json()
    assert body["detail"]["error_code"] == "auswertung_review_bulk_pro_only"
    assert body["error_code"] == "auswertung_review_bulk_pro_only"
    for grade in grades:
        test_db.refresh(grade)
        assert grade.status == GradeStatus.PROPOSED.value


def test_bulk_approve_requires_explicit_selection(test_db: Session) -> None:
    """EXAMCRAFT-49: a threshold alone (or nothing, or an empty list) must not
    approve anything — no auto-approve through the back door (Spec 6.4)."""
    inst = _make_institution(test_db, "bulkno")
    user = _make_user(test_db, inst, email="bulkno@rq.org")
    exam, grades = _seed_exam_with_proposed_grades(test_db, inst, count=2)
    client = _client(test_db, user)

    for body in (
        {"exam_id": exam.id, "confidence_min": 0.5},
        {"exam_id": exam.id},
        {"exam_id": exam.id, "grade_ids": []},
        {"exam_id": exam.id, "grade_ids": [], "confidence_min": 0.5},
    ):
        response = client.post("/api/v1/grades/bulk-approve", json=body)
        assert response.status_code == 422, body
        assert response.json()["error_code"] == "validation_error"
    for grade in grades:
        test_db.refresh(grade)
        assert grade.status == GradeStatus.PROPOSED.value


@pytest.mark.parametrize("threshold", [0, 0.49, -0.1, 1.5])
def test_bulk_approve_rejects_threshold_below_floor(
    test_db: Session, threshold: float
) -> None:
    """EXAMCRAFT-49: server-side lower bound of 50 % (0 would match the
    0-confidence placeholders of failed grades)."""
    tag = str(threshold).replace(".", "p").replace("-", "m")
    inst = _make_institution(test_db, f"bulkfloor{tag}")
    user = _make_user(test_db, inst, email=f"bulkfloor{tag}@rq.org")
    exam, grades = _seed_exam_with_proposed_grades(test_db, inst, count=1)
    client = _client(test_db, user)

    response = client.post(
        "/api/v1/grades/bulk-approve",
        json={
            "exam_id": exam.id,
            "grade_ids": [grades[0].id],
            "confidence_min": threshold,
        },
    )
    assert response.status_code == 422
    test_db.refresh(grades[0])
    assert grades[0].status == GradeStatus.PROPOSED.value


def test_bulk_approve_service_rejects_empty_selection_and_low_floor(
    test_db: Session,
) -> None:
    """The service enforces the same rules for callers that skip the API."""
    inst = _make_institution(test_db, "bulksvc")
    user = _make_user(test_db, inst, email="bulksvc@rq.org")
    exam, grades = _seed_exam_with_proposed_grades(test_db, inst, count=1)
    svc = GradingService(test_db)
    common = {
        "reviewer_id": user.id,
        "institution_id": inst.id,
        "exam_id": exam.id,
    }
    with pytest.raises(ValueError):
        svc.bulk_approve(grade_ids=[], **common)
    with pytest.raises(ValueError):
        svc.bulk_approve(grade_ids=[grades[0].id], confidence_min=0.1, **common)


@pytest.mark.parametrize(
    ("action", "body", "code"),
    [
        ("approve", None, "grades_approve_failed"),
        ("override", {"points_awarded": 1.0}, "grades_override_not_found"),
    ],
)
def test_grade_vanishing_after_ownership_check_carries_code(
    test_db: Session,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    body: dict | None,
    code: str,
) -> None:
    """``GradeNotFoundError`` from the service is only reachable when the grade
    disappears between the router's ownership check and the service call — a
    race, simulated here. The service text names the internal grade id; it
    must reach the log, not the response."""
    from services.grading_service import GradeNotFoundError, GradingService

    inst = _make_institution(test_db, f"race{action}")
    user = _make_user(test_db, inst, email=f"race-{action}@rq.org")
    _, grades = _seed_exam_with_proposed_grades(test_db, inst, count=1)
    client = _client(test_db, user)
    grade_id = grades[0].id

    def _vanished(self, *, grade_id, **_kwargs):
        raise GradeNotFoundError(f"Grade {grade_id} nicht gefunden")

    monkeypatch.setattr(GradingService, f"{action}_grade", _vanished)

    with caplog.at_level(logging.WARNING):
        response = client.post(f"/api/v1/grades/{grade_id}/{action}", json=body)
    assert response.status_code == 404
    payload = response.json()
    assert payload["error_code"] == code
    assert str(grade_id) not in payload["detail"]
    assert f"Grade {grade_id} nicht gefunden" in caplog.text


def test_bulk_approve_blocks_foreign_grade_ids(test_db: Session) -> None:
    """Bulk-approve with grade IDs from another tenant — the service must
    filter out the grade set via institution_id, otherwise tenant A could
    approve grades belonging to tenant B."""
    inst_a = _make_institution(test_db, "fa")
    inst_b = _make_institution(test_db, "fb")
    user_b = _make_user(test_db, inst_b, email="fb@rq.org")
    exam_a, grades_a = _seed_exam_with_proposed_grades(test_db, inst_a, count=2)
    exam_b, _ = _seed_exam_with_proposed_grades(test_db, inst_b, count=1)
    client = _client(test_db, user_b)

    # Tenant B tries to approve grades from tenant A, but cheats by
    # setting the exam_id parameter to B's own exam.
    response = client.post(
        "/api/v1/grades/bulk-approve",
        json={"exam_id": exam_b.id, "grade_ids": [g.id for g in grades_a]},
    )
    # Endpoint accepts B's exam_id, but the filter finds no matching
    # grades → 0 approved.
    assert response.status_code == 200
    assert response.json()["approved_count"] == 0


# ---------------------------------------------------------------------------
# RBAC: A user without submissions:grade must not be able to approve
# ---------------------------------------------------------------------------


def test_approve_requires_submissions_grade_permission(test_db: Session) -> None:
    """The permission check is the safety net in case a frontend bug
    makes the approve button visible even to read-only users."""
    from models.auth import Role, UserRole

    inst = _make_institution(test_db, "rbac")
    role = test_db.query(Role).filter(Role.name == UserRole.VIEWER.value).one_or_none()
    if role is None:
        # Viewer role has NO submissions:grade permission.
        role = Role(
            name=UserRole.VIEWER.value,
            display_name="Viewer",
            description="Read-only",
            permissions=[],
            is_system_role=True,
        )
        test_db.add(role)
        test_db.flush()
    user = User(
        email="reader@rq.org",
        first_name="R",
        last_name="O",
        password_hash="dummy",  # pragma: allowlist secret
        institution_id=inst.id,
        status=UserStatus.ACTIVE.value,
        is_superuser=False,
    )
    user.roles.append(role)
    test_db.add(user)
    _, grades = _seed_exam_with_proposed_grades(test_db, inst, count=1)
    test_db.commit()
    client = _client(test_db, user)

    response = client.post(f"/api/v1/grades/{grades[0].id}/approve")
    assert response.status_code == 403


# ---------------------------------------------------------------------------
# Re-Grade Endpoint
# ---------------------------------------------------------------------------


def test_regrade_question_endpoint_resets_grades(
    test_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    # EXAMCRAFT-330: a not-configured gateway is a failed call, not a grade.
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _llm_outcome()
    )
    inst = _make_institution(test_db, "regrade-api")
    user = _make_user(test_db, inst, email="rg@rq.org")
    exam, grades = _seed_exam_with_proposed_grades(test_db, inst, count=2)
    # Approve one, so re-grading also resets the approved path.
    test_db.query(Grade).filter(Grade.id == grades[0].id).update(
        {"status": GradeStatus.APPROVED.value, "reviewer_id": user.id}
    )
    test_db.commit()

    eq_id = (
        test_db.query(ExamQuestion.id).filter(ExamQuestion.exam_id == exam.id).scalar()
    )
    client = _client(test_db, user)

    response = client.post(f"/api/v1/exams/{exam.id}/questions/{eq_id}/regrade")
    assert response.status_code == 200, response.text
    body = response.json()
    # 2 were re-graded (proposed + approved); no manual_override in the
    # setup, otherwise count would be 1.
    assert body["regraded_count"] == 2
    assert body["exam_question_id"] == eq_id


def test_regrade_question_blocked_on_free_tier_for_open_ended(
    test_db: Session,
) -> None:
    """EXAMCRAFT-49: the re-grade calls the LLM, so ``llm_grading`` gates it."""
    inst = _make_institution(test_db, "regrade-free", tier="free")
    user = _make_user(test_db, inst, email="regrade-free@rq.org")
    exam, grades = _seed_exam_with_proposed_grades(test_db, inst, count=1)
    test_db.commit()
    eq_id = (
        test_db.query(ExamQuestion.id).filter(ExamQuestion.exam_id == exam.id).scalar()
    )
    client = _client(test_db, user)

    response = client.post(f"/api/v1/exams/{exam.id}/questions/{eq_id}/regrade")
    assert response.status_code == 402, response.text
    assert response.json()["error_code"] == "auswertung_llm_grading_not_in_tier"
    test_db.refresh(grades[0])
    assert grades[0].status == GradeStatus.PROPOSED.value


def test_bulk_approve_guard_never_widens_the_selection(test_db: Session) -> None:
    """EXAMCRAFT-49: grades outside ``grade_ids`` stay untouched, however
    confident they are; ``confidence_min`` 0.5 itself is allowed (boundary)."""
    inst = _make_institution(test_db, "bulknarrow")
    user = _make_user(test_db, inst, email="bulknarrow@rq.org")
    exam, grades = _seed_exam_with_proposed_grades(test_db, inst, count=4)
    # Confidences 0.3 / 0.5 / 0.7 / (4th: above guard); select the first three.
    selected = grades[:3]
    _mark_viewed(test_db, user, selected)
    client = _client(test_db, user)

    response = client.post(
        "/api/v1/grades/bulk-approve",
        json={
            "exam_id": exam.id,
            "grade_ids": [g.id for g in selected],
            "confidence_min": 0.5,
        },
    )
    assert response.status_code == 200, response.text
    assert set(response.json()["grade_ids"]) == {
        g.id for g in selected if g.llm_confidence >= 0.5
    }
    test_db.refresh(grades[3])
    assert grades[3].status == GradeStatus.PROPOSED.value
    test_db.refresh(grades[0])
    assert grades[0].status == GradeStatus.PROPOSED.value  # below the guard


def test_bulk_approve_ignores_foreign_exam_and_non_proposed_grades(
    test_db: Session,
) -> None:
    """EXAMCRAFT-49: ``grade_ids`` cannot reach grades of another exam or
    institution, nor re-approve grades that already left ``proposed``."""
    inst = _make_institution(test_db, "bulkscope")
    other = _make_institution(test_db, "bulkscope-other")
    user = _make_user(test_db, inst, email="bulkscope@rq.org")
    exam, grades = _seed_exam_with_proposed_grades(test_db, inst, count=3)
    _, foreign_grades = _seed_exam_with_proposed_grades(test_db, other, count=1)
    grades[2].status = GradeStatus.APPROVED.value
    test_db.commit()
    _mark_viewed(test_db, user, [grades[1], foreign_grades[0]])
    client = _client(test_db, user)

    response = client.post(
        "/api/v1/grades/bulk-approve",
        json={
            "exam_id": exam.id,
            "grade_ids": [grades[1].id, grades[2].id, foreign_grades[0].id],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["grade_ids"] == [grades[1].id]
    test_db.refresh(foreign_grades[0])
    assert foreign_grades[0].status == GradeStatus.PROPOSED.value
    test_db.refresh(grades[0])
    assert grades[0].status == GradeStatus.PROPOSED.value


# ---------------------------------------------------------------------------
# EXAMCRAFT-49: proof of viewing for bulk approval
# ---------------------------------------------------------------------------


def test_bulk_approve_rejects_grades_not_viewed(test_db: Session) -> None:
    """Selecting a grade is not enough: without a recorded viewing the whole
    call fails with 409 and nothing is approved."""
    inst = _make_institution(test_db, "bulkunseen")
    user = _make_user(test_db, inst, email="bulkunseen@rq.org")
    exam, grades = _seed_exam_with_proposed_grades(test_db, inst, count=2)
    _mark_viewed(test_db, user, [grades[0]])  # the second one stays unseen
    client = _client(test_db, user)

    response = client.post(
        "/api/v1/grades/bulk-approve",
        json={"exam_id": exam.id, "grade_ids": [g.id for g in grades]},
    )

    assert response.status_code == 409, response.text
    assert response.json()["error_code"] == "grades_bulk_approve_not_viewed"
    for grade in grades:
        test_db.refresh(grade)
        assert grade.status == GradeStatus.PROPOSED.value


def test_bulk_approve_rejects_grades_viewed_by_someone_else(
    test_db: Session,
) -> None:
    """A colleague's viewing does not cover this reviewer."""
    inst = _make_institution(test_db, "bulkother")
    user = _make_user(test_db, inst, email="bulkother@rq.org")
    colleague = _make_user(test_db, inst, email="bulkother-colleague@rq.org")
    exam, grades = _seed_exam_with_proposed_grades(test_db, inst, count=1)
    _mark_viewed(test_db, colleague, grades)
    client = _client(test_db, user)

    response = client.post(
        "/api/v1/grades/bulk-approve",
        json={"exam_id": exam.id, "grade_ids": [grades[0].id]},
    )

    assert response.status_code == 409, response.text


def test_mark_viewed_enables_bulk_approve_and_shows_in_queue(
    test_db: Session,
) -> None:
    inst = _make_institution(test_db, "markview")
    user = _make_user(test_db, inst, email="markview@rq.org")
    exam, grades = _seed_exam_with_proposed_grades(test_db, inst, count=2)
    client = _client(test_db, user)

    queue = client.get(f"/api/v1/exams/{exam.id}/review-queue").json()
    assert [item["viewed"] for item in queue["items"]] == [False, False]

    response = client.post(
        "/api/v1/grades/mark-viewed",
        json={"exam_id": exam.id, "grade_ids": [g.id for g in grades]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["viewed_count"] == 2

    queue = client.get(f"/api/v1/exams/{exam.id}/review-queue").json()
    assert [item["viewed"] for item in queue["items"]] == [True, True]
    response = client.post(
        "/api/v1/grades/bulk-approve",
        json={"exam_id": exam.id, "grade_ids": [g.id for g in grades]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["approved_count"] == 2


def test_mark_viewed_ignores_foreign_and_non_proposed_grades(
    test_db: Session,
) -> None:
    """No tenant oracle: foreign ids and already approved grades are skipped."""
    inst = _make_institution(test_db, "markscope")
    other = _make_institution(test_db, "markscope-other")
    user = _make_user(test_db, inst, email="markscope@rq.org")
    exam, grades = _seed_exam_with_proposed_grades(test_db, inst, count=2)
    _, foreign = _seed_exam_with_proposed_grades(test_db, other, count=1)
    grades[1].status = GradeStatus.APPROVED.value
    test_db.commit()
    client = _client(test_db, user)

    response = client.post(
        "/api/v1/grades/mark-viewed",
        json={
            "exam_id": exam.id,
            "grade_ids": [grades[0].id, grades[1].id, foreign[0].id],
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["viewed_count"] == 1
    for grade in (grades[1], foreign[0]):
        test_db.refresh(grade)
        assert grade.viewed_at is None


def test_mark_viewed_rejects_foreign_exam(test_db: Session) -> None:
    inst = _make_institution(test_db, "markforeign")
    other = _make_institution(test_db, "markforeign-other")
    user = _make_user(test_db, inst, email="markforeign@rq.org")
    foreign_exam, foreign = _seed_exam_with_proposed_grades(test_db, other, count=1)
    client = _client(test_db, user)

    response = client.post(
        "/api/v1/grades/mark-viewed",
        json={"exam_id": foreign_exam.id, "grade_ids": [foreign[0].id]},
    )

    assert response.status_code == 404, response.text


def test_new_proposal_clears_the_viewing(test_db: Session) -> None:
    """A re-grade or re-import rewrites the proposal: an earlier viewing must
    not carry over to the new text."""
    from services.grading.deterministic_grader import GradeOutcome

    inst = _make_institution(test_db, "viewreset")
    user = _make_user(test_db, inst, email="viewreset@rq.org")
    _, grades = _seed_exam_with_proposed_grades(test_db, inst, count=1)
    _mark_viewed(test_db, user, grades)
    answer = test_db.get(AttemptAnswer, grades[0].attempt_answer_id)

    GradingService(test_db)._upsert_grade(
        answer,
        GradeOutcome(
            points_awarded=1.0,
            points_max=2.0,
            is_correct=None,
            status=GradeStatus.PROPOSED.value,
        ),
    )
    test_db.commit()
    test_db.refresh(grades[0])

    assert grades[0].viewed_at is None
    assert grades[0].viewed_by is None


# ---------------------------------------------------------------------------
# EXAMCRAFT-330: repeat the AI grading of a single answer
# ---------------------------------------------------------------------------


def _llm_outcome(points: float = 3.0, *, failed: bool = False):
    from services.grading.llm_grader import LlmGradeOutcome

    return LlmGradeOutcome(
        points_awarded=0.0 if failed else points,
        points_max=4.0,
        confidence=0.0 if failed else 0.9,
        rationale="Bewertung nicht möglich: x" if failed else "neu bewertet",
        matched_aspects=[],
        missing_aspects=[],
        llm_failed=failed,
    )


def test_single_regrade_only_touches_this_answer(
    test_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    inst = _make_institution(test_db, "sregrade")
    user = _make_user(test_db, inst, email="sregrade@rq.org")
    _, grades = _seed_exam_with_proposed_grades(test_db, inst, count=2)
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _llm_outcome()
    )
    client = _client(test_db, user)

    response = client.post(f"/api/v1/grades/{grades[0].id}/regrade")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["llm_failed"] is False
    assert body["points_awarded"] == 3.0
    for grade in grades:
        test_db.refresh(grade)
    assert grades[0].points_awarded == 3.0
    assert grades[1].points_awarded == 2.0  # untouched


def test_single_regrade_keeps_grade_when_model_fails_again(
    test_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    inst = _make_institution(test_db, "sregfail")
    user = _make_user(test_db, inst, email="sregfail@rq.org")
    _, grades = _seed_exam_with_proposed_grades(test_db, inst, count=1)
    monkeypatch.setattr(
        GradingService,
        "_compute_outcome",
        lambda s, **kw: _llm_outcome(failed=True),
    )
    client = _client(test_db, user)

    response = client.post(f"/api/v1/grades/{grades[0].id}/regrade")

    assert response.status_code == 200, response.text
    assert response.json()["llm_failed"] is True
    test_db.refresh(grades[0])
    assert grades[0].points_awarded == 2.0
    assert grades[0].llm_rationale == "Begründung 0"


def test_single_regrade_never_overwrites_manual_override(
    test_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    inst = _make_institution(test_db, "sregman")
    user = _make_user(test_db, inst, email="sregman@rq.org")
    _, grades = _seed_exam_with_proposed_grades(test_db, inst, count=1)
    grades[0].status = GradeStatus.MANUAL_OVERRIDE.value
    test_db.commit()
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: _llm_outcome()
    )
    client = _client(test_db, user)

    response = client.post(f"/api/v1/grades/{grades[0].id}/regrade")

    assert response.status_code == 409, response.text
    assert response.json()["error_code"] == "grades_regrade_manual_override"
    test_db.refresh(grades[0])
    assert grades[0].points_awarded == 2.0


def test_single_regrade_rejects_foreign_tenant(test_db: Session) -> None:
    inst = _make_institution(test_db, "sregten")
    other = _make_institution(test_db, "sregten-other")
    user = _make_user(test_db, inst, email="sregten@rq.org")
    _, foreign = _seed_exam_with_proposed_grades(test_db, other, count=1)
    client = _client(test_db, user)

    response = client.post(f"/api/v1/grades/{foreign[0].id}/regrade")

    assert response.status_code == 404, response.text


def test_single_regrade_requires_open_ended_question(test_db: Session) -> None:
    inst = _make_institution(test_db, "sregtype")
    user = _make_user(test_db, inst, email="sregtype@rq.org")
    _, grades = _seed_exam_with_proposed_grades(test_db, inst, count=1)
    answer = test_db.get(AttemptAnswer, grades[0].attempt_answer_id)
    eq = test_db.get(ExamQuestion, answer.exam_question_id)
    from models.question_version import QuestionVersion

    version = test_db.get(QuestionVersion, eq.question_version_id)
    version.question_type = "single_choice"
    test_db.commit()
    client = _client(test_db, user)

    response = client.post(f"/api/v1/grades/{grades[0].id}/regrade")

    assert response.status_code == 422, response.text
    assert response.json()["error_code"] == "grades_regrade_not_open_ended"


def test_single_regrade_respects_llm_tier_gate(test_db: Session) -> None:
    inst = _make_institution(test_db, "sregtier", tier="free")
    user = _make_user(test_db, inst, email="sregtier@rq.org")
    _, grades = _seed_exam_with_proposed_grades(test_db, inst, count=1)
    client = _client(test_db, user)

    response = client.post(f"/api/v1/grades/{grades[0].id}/regrade")

    assert response.status_code == 402, response.text
    assert response.json()["error_code"] == "auswertung_llm_grading_not_in_tier"


def test_review_queue_flags_failed_llm_grading(test_db: Session) -> None:
    inst = _make_institution(test_db, "qfailed")
    user = _make_user(test_db, inst, email="qfailed@rq.org")
    exam, grades = _seed_exam_with_proposed_grades(test_db, inst, count=2)
    grades[0].llm_confidence = 0.0
    grades[0].llm_rationale = "Bewertung nicht möglich: Leere Antwort des Modells."
    test_db.commit()
    client = _client(test_db, user)

    items = client.get(f"/api/v1/exams/{exam.id}/review-queue").json()["items"]

    flags = {i["grade_id"]: i["grading_failed"] for i in items}
    assert flags == {grades[0].id: True, grades[1].id: False}


def test_single_regrade_failure_leaves_approved_grade_untouched(
    test_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    inst = _make_institution(test_db, "sregappr")
    user = _make_user(test_db, inst, email="sregappr@rq.org")
    _, grades = _seed_exam_with_proposed_grades(test_db, inst, count=1)
    grades[0].status = GradeStatus.APPROVED.value
    grades[0].reviewer_id = user.id
    test_db.commit()
    monkeypatch.setattr(
        GradingService,
        "_compute_outcome",
        lambda s, **kw: _llm_outcome(failed=True),
    )
    client = _client(test_db, user)

    response = client.post(f"/api/v1/grades/{grades[0].id}/regrade")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["llm_failed"] is True
    assert body["status"] == GradeStatus.APPROVED.value
    test_db.refresh(grades[0])
    assert grades[0].points_awarded == 2.0
    assert grades[0].reviewer_id == user.id


def test_single_regrade_returns_500_code_when_service_raises(
    test_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    inst = _make_institution(test_db, "sreg500")
    user = _make_user(test_db, inst, email="sreg500@rq.org")
    _, grades = _seed_exam_with_proposed_grades(test_db, inst, count=1)

    def _boom(self, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(GradingService, "_compute_outcome", _boom)
    client = _client(test_db, user)
    client.raise_server_exceptions = False

    response = client.post(f"/api/v1/grades/{grades[0].id}/regrade")

    assert response.status_code == 500, response.text
    assert response.json()["error_code"] == "grades_regrade_failed"
    test_db.refresh(grades[0])
    assert grades[0].points_awarded == 2.0


@pytest.mark.parametrize(
    ("rationale", "confidence", "expected"),
    [
        ("Automatische Bewertung fehlgeschlagen (ValueError). Bitte", 0.0, True),
        ("Bewertung nicht möglich: Leere Antwort des Modells.", 0.0, True),
        ("Bewertung nicht möglich: Leere Antwort des Modells.", 0.5, False),
        ("Bewertung nicht möglich: x", None, False),
        (None, 0.0, False),
        ("Gute Antwort.", 0.0, False),
    ],
)
def test_is_llm_failure_rationale(rationale, confidence, expected) -> None:
    from services.grading.llm_grader import is_llm_failure_rationale

    assert is_llm_failure_rationale(rationale, confidence) is expected


def test_single_regrade_rejects_question_without_reference_answer(
    test_db: Session,
) -> None:
    from models.question_version import QuestionVersion

    inst = _make_institution(test_db, "sregref")
    user = _make_user(test_db, inst, email="sregref@rq.org")
    _, grades = _seed_exam_with_proposed_grades(test_db, inst, count=1)
    answer = test_db.get(AttemptAnswer, grades[0].attempt_answer_id)
    eq = test_db.get(ExamQuestion, answer.exam_question_id)
    test_db.get(QuestionVersion, eq.question_version_id).correct_answer = ""
    test_db.commit()
    client = _client(test_db, user)

    response = client.post(f"/api/v1/grades/{grades[0].id}/regrade")

    assert response.status_code == 422, response.text
    assert response.json()["error_code"] == "grades_regrade_no_reference_answer"
