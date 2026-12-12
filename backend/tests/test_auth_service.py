"""
Tests für Authentication Service
"""

import pytest
from datetime import datetime, timedelta, timezone
from sqlalchemy.orm import Session

from services.auth_service import AuthService
from models.auth import (
    ImpersonationSession,
    Institution,
    User,
    UserStatus,
)
from services import session_service


@pytest.fixture
def test_institution(test_db: Session):
    """Create test institution"""
    institution = Institution(
        name="Test University",
        slug="test-university",
        domain="test.edu",
        subscription_tier="free",
        max_users=10,
        max_documents=100,
        max_questions_per_month=1000,
    )
    test_db.add(institution)
    test_db.commit()
    test_db.refresh(institution)
    return institution


@pytest.fixture
def test_user(test_db: Session, test_institution: Institution):
    """Create test user"""
    user = User(
        email="test@example.com",
        first_name="Test",
        last_name="User",
        institution_id=test_institution.id,
        status=UserStatus.ACTIVE.value,
        is_superuser=False,
    )
    test_db.add(user)
    test_db.commit()
    test_db.refresh(user)
    return user


class TestImpersonationSessions:
    """Impersonation login sessions (TF-741, EXAMCRAFT-125)."""

    @pytest.fixture
    def imp(self, test_db: Session, test_user: User):
        admin = User(
            email="admin-imp@example.com",
            first_name="Ad",
            last_name="Min",
            institution_id=test_user.institution_id,
            status=UserStatus.ACTIVE.value,
        )
        test_db.add(admin)
        test_db.flush()
        row = ImpersonationSession(
            admin_user_id=admin.id, target_user_id=test_user.id, reason="support"
        )
        test_db.add(row)
        test_db.flush()
        return admin, row

    def test_session_carries_target_and_impersonator(
        self, test_db: Session, test_user: User, imp
    ):
        admin, imp_row = imp

        token, row = AuthService.create_impersonation_session(
            test_user,
            test_db,
            impersonator_id=admin.id,
            impersonation_session_id=imp_row.id,
        )

        assert row.user_id == test_user.id
        assert row.impersonator_id == admin.id
        assert row.impersonation_session_id == imp_row.id
        assert session_service.get_active_session(test_db, token).id == row.id

    def test_session_has_30_minute_hard_cap(
        self, test_db: Session, test_user: User, imp
    ):
        admin, imp_row = imp

        _, row = AuthService.create_impersonation_session(
            test_user,
            test_db,
            impersonator_id=admin.id,
            impersonation_session_id=imp_row.id,
        )

        assert session_service.IMPERSONATION_SESSION_MAX_AGE == timedelta(minutes=30)
        expires = row.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        remaining = expires - datetime.now(timezone.utc)
        assert timedelta(minutes=29) < remaining <= timedelta(minutes=30)

    def test_cookie_token_is_stored_only_as_hash(
        self, test_db: Session, test_user: User, imp
    ):
        admin, imp_row = imp

        token, row = AuthService.create_impersonation_session(
            test_user,
            test_db,
            impersonator_id=admin.id,
            impersonation_session_id=imp_row.id,
        )

        assert row.token_hash != token
        assert len(row.token_hash) == 64

    def test_ending_the_impersonation_ends_its_session(
        self, test_db: Session, test_user: User, imp
    ):
        admin, imp_row = imp
        token, _ = AuthService.create_impersonation_session(
            test_user,
            test_db,
            impersonator_id=admin.id,
            impersonation_session_id=imp_row.id,
        )
        assert session_service.get_active_session(test_db, token) is not None

        ended = session_service.delete_impersonation_sessions(test_db, imp_row.id)
        test_db.commit()

        assert ended == 1
        assert session_service.get_active_session(test_db, token) is None
