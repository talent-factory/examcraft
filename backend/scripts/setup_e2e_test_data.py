"""
E2E Test Data Setup Script for ExamCraft AI
Creates test user and test documents for Playwright E2E tests

Usage:
    python scripts/setup_e2e_test_data.py
"""

import sys
import os

# Add parent directory to path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database import SessionLocal
from models.auth import User, Role, Institution, UserStatus
from models.document import Document, DocumentStatus
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def _dummy_sub(email: str) -> str:
    """Placeholder Zitadel sub: seeded users have no password and no IdP user."""
    return f"e2e-seed-{email}"


# E2E test users (must match e2e/fixtures/auth.ts); no passwords: login goes
# through the test-login endpoint, which only exists with E2E_TEST_LOGIN=true.
E2E_TEST_USER = {
    "email": "e2e-test@example.com",
    "first_name": "E2E",
    "last_name": "Testuser",
}

# Second user in the SAME institution as E2E_TEST_USER — used by the document
# visibility E2E (TF-354) to prove a colleague cannot see a private upload.
E2E_TEST_USER_B = {
    "email": "e2e-test-b@example.com",
    "first_name": "E2E",
    "last_name": "Colleague",
}

# Superuser of the same institution — impersonation/step-up E2E (EXAMCRAFT-137).
# A superuser passes `require_permission` without the opt-in `users:impersonate`
# role (see utils/auth_utils.py) and may impersonate E2E_TEST_USER_B.
E2E_TEST_ADMIN = {
    "email": "e2e-admin@example.com",
    "first_name": "E2E",
    "last_name": "Admin",
}

# User in a DIFFERENT institution — proves cross-institution isolation.
E2E_OTHER_INSTITUTION_SLUG = "e2e-test-other"
E2E_TEST_USER_C = {
    "email": "e2e-test-c@example.com",
    "first_name": "E2E",
    "last_name": "Outsider",
}


# Institution admin: role ``admin``, no superuser. The superuser above passes every
# permission check, so only this user shows whether the role has its permissions.
E2E_TEST_INSTITUTION_ADMIN = {
    "email": "e2e-institution-admin@example.com",
    "first_name": "E2E",
    "last_name": "Institutionadmin",
}

# Moved to another institution by institution-transfer.spec.ts; no other spec
# may rely on this user (EXAMCRAFT-18). A re-run of this script moves it back.
E2E_TEST_TRANSFER_USER = {
    "email": "e2e-transfer@example.com",
    "first_name": "E2E",
    "last_name": "Transfer",
}


def _ensure_role(db, user, role_name):
    """Give ``user`` the role; without it the user would have no permissions."""
    role = db.query(Role).filter(Role.name == role_name).first()
    if role is None:
        raise RuntimeError(
            f"Role '{role_name}' not found: start the backend once (it seeds the "
            "RBAC data) before running this script."
        )
    if role not in user.roles:
        user.roles.append(role)


def setup_e2e_institution(db):
    """Create E2E Test Institution"""
    logger.info("Setting up E2E Test Institution...")

    existing = db.query(Institution).filter(Institution.slug == "e2e-test").first()

    if existing:
        logger.info(f"   Institution already exists: {existing.name}")
        return existing

    institution = Institution(
        name="E2E Test Institution",
        slug="e2e-test",
        domain="examcraft.test",
        subscription_tier="professional",  # Full feature access for testing
        max_users=-1,
        max_documents=-1,
        max_questions_per_month=-1,
        is_active=True,
    )

    db.add(institution)
    db.commit()
    db.refresh(institution)

    logger.info(f"   Created institution: {institution.name} (ID: {institution.id})")
    return institution


def setup_e2e_user(db, institution):
    """Create E2E Test User"""
    logger.info("Setting up E2E Test User...")

    existing = db.query(User).filter(User.email == E2E_TEST_USER["email"]).first()

    if existing:
        logger.info(f"   User already exists: {existing.email}")
        # Make sure the dummy sub is set (login runs via the test-login endpoint)
        existing.zitadel_sub = existing.zitadel_sub or _dummy_sub(existing.email)
        _ensure_role(db, existing, "dozent")
        db.commit()
        return existing

    user = User(
        email=E2E_TEST_USER["email"],
        zitadel_sub=_dummy_sub(E2E_TEST_USER["email"]),
        first_name=E2E_TEST_USER["first_name"],
        last_name=E2E_TEST_USER["last_name"],
        institution_id=institution.id,
        status=UserStatus.ACTIVE.value,
        is_superuser=False,
        is_email_verified=True,
    )

    db.add(user)
    db.flush()

    _ensure_role(db, user, "dozent")

    db.commit()
    db.refresh(user)

    logger.info(f"   Created user: {user.email} (ID: {user.id})")
    return user


def _create_user(db, creds, institution, role_name="dozent"):
    """Create (or refresh) a user with one role in ``institution`` — idempotent."""
    existing = db.query(User).filter(User.email == creds["email"]).first()
    if existing:
        existing.zitadel_sub = existing.zitadel_sub or _dummy_sub(existing.email)
        existing.institution_id = institution.id
        _ensure_role(db, existing, role_name)
        db.commit()
        logger.info(f"   User already exists: {existing.email}")
        return existing

    user = User(
        email=creds["email"],
        zitadel_sub=_dummy_sub(creds["email"]),
        first_name=creds["first_name"],
        last_name=creds["last_name"],
        institution_id=institution.id,
        status=UserStatus.ACTIVE.value,
        is_superuser=False,
        is_email_verified=True,
    )
    db.add(user)
    db.flush()
    _ensure_role(db, user, role_name)
    db.commit()
    db.refresh(user)
    logger.info(f"   Created user: {user.email} (ID: {user.id})")
    return user


def _create_e2e_admin(db, institution):
    """Create (or refresh) the E2E superuser in ``institution`` — idempotent."""
    existing = db.query(User).filter(User.email == E2E_TEST_ADMIN["email"]).first()
    if existing:
        existing.zitadel_sub = existing.zitadel_sub or _dummy_sub(existing.email)
        existing.institution_id = institution.id
        existing.is_superuser = True
        db.commit()
        logger.info(f"   User already exists: {existing.email}")
        return existing

    admin = User(
        email=E2E_TEST_ADMIN["email"],
        zitadel_sub=_dummy_sub(E2E_TEST_ADMIN["email"]),
        first_name=E2E_TEST_ADMIN["first_name"],
        last_name=E2E_TEST_ADMIN["last_name"],
        institution_id=institution.id,
        status=UserStatus.ACTIVE.value,
        is_superuser=True,
        is_email_verified=True,
    )
    db.add(admin)
    db.commit()
    db.refresh(admin)
    logger.info(f"   Created admin: {admin.email} (ID: {admin.id})")
    return admin


def setup_e2e_other_institution(db):
    """Second institution for the cross-institution visibility test."""
    existing = (
        db.query(Institution)
        .filter(Institution.slug == E2E_OTHER_INSTITUTION_SLUG)
        .first()
    )
    if existing:
        logger.info(f"   Institution already exists: {existing.name}")
        return existing
    institution = Institution(
        name="E2E Other Institution",
        slug=E2E_OTHER_INSTITUTION_SLUG,
        domain="other.examcraft.test",
        subscription_tier="professional",
        max_users=-1,
        max_documents=-1,
        max_questions_per_month=-1,
        is_active=True,
    )
    db.add(institution)
    db.commit()
    db.refresh(institution)
    logger.info(f"   Created institution: {institution.name} (ID: {institution.id})")
    return institution


def setup_e2e_documents(db, user, institution):
    """Create test documents for E2E tests"""
    logger.info("Setting up E2E Test Documents...")

    # Check if test document already exists
    existing = (
        db.query(Document)
        .filter(
            Document.user_id == user.id,
            Document.original_filename == "e2e-test-document.pdf",
        )
        .first()
    )

    if existing:
        logger.info(f"   Test document already exists: {existing.original_filename}")
        return [existing]

    # Create a test document (simulated, no actual file needed)
    doc = Document(
        filename="e2e-test-document.pdf",
        original_filename="e2e-test-document.pdf",
        file_path="/tmp/e2e-test-document.pdf",
        file_size=1024,
        mime_type="application/pdf",
        status=DocumentStatus.COMPLETED,
        user_id=user.id,
        institution_id=institution.id,
        content_preview="Dies ist ein Test-Dokument für E2E Tests. "
        "Es enthält Informationen über Datenstrukturen wie Heapsort, "
        "Priority Queues und Binäre Suchbäume.",
        has_vectors=False,  # No actual vectors needed for basic E2E tests
    )

    db.add(doc)
    db.commit()
    db.refresh(doc)

    logger.info(f"   Created test document: {doc.original_filename} (ID: {doc.id})")
    return [doc]


def cleanup_e2e_data(db):
    """Remove all E2E test data (optional cleanup)"""
    logger.info("Cleaning up E2E Test Data...")

    emails = [
        E2E_TEST_USER["email"],
        E2E_TEST_USER_B["email"],
        E2E_TEST_USER_C["email"],
        E2E_TEST_TRANSFER_USER["email"],
        E2E_TEST_INSTITUTION_ADMIN["email"],
        E2E_TEST_ADMIN["email"],
    ]
    for email in emails:
        user = db.query(User).filter(User.email == email).first()
        if user:
            # Delete user's documents
            db.query(Document).filter(Document.user_id == user.id).delete()
            # Delete user
            db.delete(user)

    for slug in ("e2e-test", E2E_OTHER_INSTITUTION_SLUG):
        institution = db.query(Institution).filter(Institution.slug == slug).first()
        if institution:
            db.delete(institution)

    db.commit()
    logger.info("   E2E data cleaned up")


def main():
    """Main function to setup E2E test data"""
    print("\n" + "=" * 60)
    print("ExamCraft AI - E2E Test Data Setup")
    print("=" * 60 + "\n")

    db = SessionLocal()
    try:
        # 1. Setup Institution
        institution = setup_e2e_institution(db)

        # 2. Setup User
        user = setup_e2e_user(db, institution)

        # 2b. Setup additional users for the visibility E2E (TF-354):
        #     a same-institution colleague + a cross-institution outsider.
        _create_user(db, E2E_TEST_USER_B, institution)
        _create_user(db, E2E_TEST_TRANSFER_USER, institution)
        _create_user(db, E2E_TEST_INSTITUTION_ADMIN, institution, role_name="admin")
        _create_e2e_admin(db, institution)
        other_institution = setup_e2e_other_institution(db)
        _create_user(db, E2E_TEST_USER_C, other_institution)

        # 3. Setup Documents
        documents = setup_e2e_documents(db, user, institution)

        print("\n" + "=" * 60)
        print("E2E Test Data Setup Complete!")
        print("=" * 60)
        print("\nTest Credentials:")
        print(f"   Email: {E2E_TEST_USER['email']}")
        print("   Login: POST /api/v1/auth/test-login (E2E_TEST_LOGIN=true)")
        print(f"\nTest Documents: {len(documents)} document(s) created")
        print("\nRun E2E tests with:")
        print("   just e2e")
        print("   just e2e-ui  (interactive mode)")
        print("\n")

    except Exception as e:
        logger.error(f"\nError during setup: {e}")
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="E2E Test Data Setup")
    parser.add_argument("--cleanup", action="store_true", help="Remove E2E test data")
    args = parser.parse_args()

    if args.cleanup:
        db = SessionLocal()
        try:
            cleanup_e2e_data(db)
        finally:
            db.close()
    else:
        main()
