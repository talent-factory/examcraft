# core/backend/tests/test_dashboard_api.py
"""Tests for the Dashboard API (TF-319)"""

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import json

from main import app
from models.auth import AuditLog, Institution, User, UserStatus
from models.document import Document
from models.question_review import QuestionReview, ReviewStatus
from services.question_version_service import create_question
from models.exam import Exam
from utils.auth_utils import get_current_active_user
from database import get_db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_institution(test_db: Session, name: str = "Test Inst") -> Institution:
    inst = Institution(
        name=name,
        slug=name.lower().replace(" ", "-"),
        domain=f"{name.lower().replace(' ', '')}.ch",
        subscription_tier="free",
        max_users=10,
        max_documents=100,
        max_questions_per_month=500,
    )
    test_db.add(inst)
    test_db.flush()
    return inst


def make_user(test_db: Session, institution_id: int, email: str = "u@test.ch") -> User:
    user = User(
        email=email,
        first_name="Test",
        last_name="User",
        password_hash="dummy",  # pragma: allowlist secret
        institution_id=institution_id,
        status=UserStatus.ACTIVE.value,
    )
    test_db.add(user)
    test_db.flush()
    return user


def make_document(
    test_db: Session, institution_id: int, user_id: int, filename: str = "doc.pdf"
) -> Document:
    doc = Document(
        filename=filename,
        original_filename=filename,
        file_path=f"/tmp/{filename}",
        file_size=1024,
        mime_type="application/pdf",
        institution_id=institution_id,
        user_id=user_id,
    )
    test_db.add(doc)
    test_db.flush()
    # Mirror what AuditService.log_document_action does in production: the
    # dashboard activity feed reads from AuditLog (so deleted documents stay
    # visible in history), so without this row the activity query returns
    # nothing and dashboard tests report 0 items.
    test_db.add(
        AuditLog(
            user_id=user_id,
            action="create_document",
            resource_type="document",
            resource_id=str(doc.id),
            status="success",
            additional_data=json.dumps({"original_filename": filename}),
        )
    )
    test_db.flush()
    return doc


def make_question(
    test_db: Session,
    institution_id: int,
    user_id: int,
    status: str = ReviewStatus.PENDING.value,
    topic: str = "Mathe",
) -> QuestionReview:
    q = create_question(
        test_db,
        content={
            "question_text": "Was ist 2+2?",
            "question_type": "open_ended",
            "difficulty": "easy",
            "topic": topic,
            "language": "de",
        },
        review_status=status,
        institution_id=institution_id,
        created_by=user_id,
    )
    test_db.add(q)
    test_db.flush()
    # Approved questions show up in the activity feed via AuditLog; mirror that.
    if status == ReviewStatus.APPROVED.value:
        test_db.add(
            AuditLog(
                user_id=user_id,
                action="approve_question",
                resource_type="question",
                resource_id=str(q.id),
                status="success",
                additional_data=json.dumps({"topic": topic}),
            )
        )
        test_db.flush()
    return q


def make_exam(
    test_db: Session, institution_id: int, user_id: int, title: str = "Prüfung 1"
) -> Exam:
    exam = Exam(
        title=title,
        institution_id=institution_id,
        created_by=user_id,
    )
    test_db.add(exam)
    test_db.flush()
    test_db.add(
        AuditLog(
            user_id=user_id,
            action="create_exam",
            resource_type="exam",
            resource_id=str(exam.id),
            status="success",
            additional_data=json.dumps({"title": title}),
        )
    )
    test_db.flush()
    return exam


def make_dashboard_client(test_db: Session, institution_id: int, user_id: int):
    """TestClient with the given DB session and user override.

    Registers the dashboard router directly (without lifespan), analogous to
    test_exam_api.py — FastAPI deduplicates identical routes.
    """
    import api.dashboard as dashboard_module
    from models.auth import User as UserModel

    mock_user = test_db.get(UserModel, user_id)

    # Register router directly – avoids triggering the full lifespan
    app.include_router(dashboard_module.router)

    app.dependency_overrides[get_current_active_user] = lambda: mock_user
    app.dependency_overrides[get_db] = lambda: test_db
    client = TestClient(app, raise_server_exceptions=True)
    return client


# ---------------------------------------------------------------------------
# Stats Tests
# ---------------------------------------------------------------------------


class TestDashboardStats:
    def test_stats_returns_zeros_for_empty_institution(self, test_db: Session):
        """Empty institution → all values 0."""
        inst = make_institution(test_db, "Empty Inst")
        user = make_user(test_db, inst.id, "empty@test.ch")
        test_db.commit()

        client = make_dashboard_client(test_db, inst.id, user.id)
        try:
            resp = client.get("/api/dashboard/stats")
            assert resp.status_code == 200
            data = resp.json()
            assert data["generated_questions"] == 0
            assert data["documents"] == 0
            assert data["validated_questions"] == 0
            assert data["exams"] == 0
        finally:
            app.dependency_overrides.clear()

    def test_stats_counts_own_institution_only(self, test_db: Session):
        """Counts are institution-wide, not global."""
        inst_a = make_institution(test_db, "Inst A")
        inst_b = make_institution(test_db, "Inst B")
        user_a = make_user(test_db, inst_a.id, "a@test.ch")
        user_b = make_user(test_db, inst_b.id, "b@test.ch")

        # inst_a: 2 docs, 3 questions (1 approved), 1 exam
        make_document(test_db, inst_a.id, user_a.id, "a1.pdf")
        make_document(test_db, inst_a.id, user_a.id, "a2.pdf")
        make_question(test_db, inst_a.id, user_a.id, ReviewStatus.APPROVED.value)
        make_question(test_db, inst_a.id, user_a.id, ReviewStatus.PENDING.value)
        make_question(test_db, inst_a.id, user_a.id, ReviewStatus.PENDING.value)
        make_exam(test_db, inst_a.id, user_a.id)

        # inst_b: 5 docs (should not be visible to user_a)
        for i in range(5):
            make_document(test_db, inst_b.id, user_b.id, f"b{i}.pdf")

        test_db.commit()

        client = make_dashboard_client(test_db, inst_a.id, user_a.id)
        try:
            resp = client.get("/api/dashboard/stats")
            assert resp.status_code == 200
            data = resp.json()
            assert data["documents"] == 2
            assert data["generated_questions"] == 3
            assert data["validated_questions"] == 1
            assert data["exams"] == 1
        finally:
            app.dependency_overrides.clear()

    def test_stats_requires_auth(self):
        """Unauthenticated request → 401."""
        import api.dashboard as dashboard_module

        app.dependency_overrides.clear()
        # Register router directly – no lifespan, no external services needed
        app.include_router(dashboard_module.router)
        unauthenticated = TestClient(app, raise_server_exceptions=True)
        resp = unauthenticated.get("/api/dashboard/stats")
        assert resp.status_code == 401


class TestDashboardActivity:
    def test_activity_empty(self, test_db: Session):
        """No data → empty list."""
        inst = make_institution(test_db, "Empty Act")
        user = make_user(test_db, inst.id, "emptyact@test.ch")
        test_db.commit()

        client = make_dashboard_client(test_db, inst.id, user.id)
        try:
            resp = client.get("/api/dashboard/activity")
            assert resp.status_code == 200
            data = resp.json()
            assert data["activities"] == []
        finally:
            app.dependency_overrides.clear()

    def test_activity_returns_max_25(self, test_db: Session):
        """More than 25 records → only 25 are returned.

        Limit was raised from 10 to 25 in the TF-319 follow-up commit;
        the activity list holds 25 entries per activity type.
        """
        inst = make_institution(test_db, "Many Act")
        user = make_user(test_db, inst.id, "manyact@test.ch")

        for i in range(30):
            make_document(test_db, inst.id, user.id, f"doc{i}.pdf")
        test_db.commit()

        client = make_dashboard_client(test_db, inst.id, user.id)
        try:
            resp = client.get("/api/dashboard/activity")
            assert resp.status_code == 200
            data = resp.json()
            assert len(data["activities"]) == 25
        finally:
            app.dependency_overrides.clear()

    def test_activity_types_present(self, test_db: Session):
        """All four activity types are returned correctly."""
        inst = make_institution(test_db, "Types Act")
        user = make_user(test_db, inst.id, "types@test.ch")
        make_document(test_db, inst.id, user.id, "file.pdf")
        make_question(test_db, inst.id, user.id, ReviewStatus.PENDING.value, "Physik")
        make_question(test_db, inst.id, user.id, ReviewStatus.APPROVED.value, "Chemie")
        make_exam(test_db, inst.id, user.id, "Final Exam")
        test_db.commit()

        client = make_dashboard_client(test_db, inst.id, user.id)
        try:
            resp = client.get("/api/dashboard/activity")
            assert resp.status_code == 200
            data = resp.json()
            types = {a["type"] for a in data["activities"]}
            assert "document_uploaded" in types
            assert "questions_generated" in types
            assert "question_approved" in types
            assert "exam_created" in types
        finally:
            app.dependency_overrides.clear()

    def test_activity_sorted_by_timestamp_desc(self, test_db: Session):
        """Activities are sorted descending by timestamp."""
        inst = make_institution(test_db, "Sort Act")
        user = make_user(test_db, inst.id, "sort@test.ch")
        make_document(test_db, inst.id, user.id, "first.pdf")
        make_document(test_db, inst.id, user.id, "second.pdf")
        test_db.commit()

        client = make_dashboard_client(test_db, inst.id, user.id)
        try:
            resp = client.get("/api/dashboard/activity")
            assert resp.status_code == 200
            data = resp.json()
            timestamps = [a["timestamp"] for a in data["activities"]]
            assert timestamps == sorted(timestamps, reverse=True)
        finally:
            app.dependency_overrides.clear()

    def test_activity_isolates_institution(self, test_db: Session):
        """Activities from another institution are not visible."""
        inst_a = make_institution(test_db, "ActA")
        inst_b = make_institution(test_db, "ActB")
        user_a = make_user(test_db, inst_a.id, "acta@test.ch")
        user_b = make_user(test_db, inst_b.id, "actb@test.ch")

        make_document(test_db, inst_b.id, user_b.id, "b_doc.pdf")
        test_db.commit()

        client = make_dashboard_client(test_db, inst_a.id, user_a.id)
        try:
            resp = client.get("/api/dashboard/activity")
            assert resp.status_code == 200
            assert resp.json()["activities"] == []
        finally:
            app.dependency_overrides.clear()

    def test_activity_isolates_users_in_same_institution(self, test_db: Session):
        """A teacher sees no activities from colleagues.

        Pins the per-user filtering of all 7 activity sources
        (create_document, questions_generated via QuestionReview,
        approve_question, reject_question, create_exam, delete_exam,
        delete_document). A copy-paste regression on any of the
        sources would make this test fail.
        """
        inst = make_institution(test_db, "PrivacyInst")
        user_a = make_user(test_db, inst.id, "a@privacy.ch")
        user_b = make_user(test_db, inst.id, "b@privacy.ch")

        # Sources covered via existing helpers:
        #   create_document, questions_generated, approve_question, create_exam.
        make_document(test_db, inst.id, user_b.id, "b-confidential.pdf")
        make_question(
            test_db, inst.id, user_b.id, ReviewStatus.PENDING.value, "B-Topic"
        )
        make_question(
            test_db, inst.id, user_b.id, ReviewStatus.APPROVED.value, "B-Approved"
        )
        make_exam(test_db, inst.id, user_b.id, "B-Exam")

        # Plant explicit audit rows for the remaining sources so all
        # 7 query blocks are exercised by this regression guard.
        for action, payload in (
            ("reject_question", {"topic": "B-Rejected"}),
            ("delete_exam", {"title": "B-DeletedExam"}),
            ("delete_document", {"original_filename": "b-deleted.pdf"}),
        ):
            test_db.add(
                AuditLog(
                    user_id=user_b.id,
                    action=action,
                    resource_type="test",
                    resource_id="999",
                    status="success",
                    additional_data=json.dumps(payload),
                )
            )
        test_db.commit()

        client = make_dashboard_client(test_db, inst.id, user_a.id)
        try:
            resp = client.get("/api/dashboard/activity")
            assert resp.status_code == 200
            data = resp.json()
            # User A has no activities of their own and also sees
            # none of User B's from any of the 7 sources.
            assert data["activities"] == []
        finally:
            app.dependency_overrides.clear()

    def test_activity_resolves_topic_from_question_review_when_audit_payload_empty(
        self, test_db: Session
    ):
        """When ``additional_data`` lacks ``topic``, ``_resolve_review_topic``
        falls back to a direct ``QuestionReview`` lookup by id. Pin
        this DB-fallback path so a regression in the helper surfaces."""
        inst = make_institution(test_db, "FallbackInst")
        user = make_user(test_db, inst.id, "fb@privacy.ch")

        # Create the QuestionReview row whose topic the helper should
        # surface, but plant an AuditLog WITHOUT the topic in
        # additional_data — the path the helper has to fall back through.
        q = create_question(
            test_db,
            content={
                "question_text": "Frage?",
                "question_type": "open_ended",
                "difficulty": "easy",
                "topic": "ResolvedTopic",
                "language": "de",
            },
            review_status=ReviewStatus.APPROVED.value,
            institution_id=inst.id,
            created_by=user.id,
        )
        test_db.add(q)
        test_db.flush()
        test_db.add(
            AuditLog(
                user_id=user.id,
                action="approve_question",
                resource_type="question",
                resource_id=str(q.id),
                status="success",
                additional_data=None,
            )
        )
        test_db.commit()

        client = make_dashboard_client(test_db, inst.id, user.id)
        try:
            resp = client.get("/api/dashboard/activity")
            assert resp.status_code == 200
            data = resp.json()
            approved = [
                a for a in data["activities"] if a["type"] == "question_approved"
            ]
            assert len(approved) == 1
            assert approved[0]["title"] == "ResolvedTopic"
        finally:
            app.dependency_overrides.clear()

    def test_activity_returns_only_own_events_when_both_users_active(
        self, test_db: Session
    ):
        """User A sees only their own events, even when both users
        have activities in the same institution."""
        inst = make_institution(test_db, "MixedInst")
        user_a = make_user(test_db, inst.id, "a@mixed.ch")
        user_b = make_user(test_db, inst.id, "b@mixed.ch")

        make_document(test_db, inst.id, user_a.id, "a-own.pdf")
        make_document(test_db, inst.id, user_b.id, "b-other.pdf")
        test_db.commit()

        client = make_dashboard_client(test_db, inst.id, user_a.id)
        try:
            resp = client.get("/api/dashboard/activity")
            data = resp.json()
            titles = {a["title"] for a in data["activities"]}
            assert titles == {"a-own.pdf"}
        finally:
            app.dependency_overrides.clear()
