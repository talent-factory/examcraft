"""
Development Seed Script für ExamCraft AI
Erstellt Test-Daten für lokale Entwicklung:
- Talent Factory Institution (Premium Tier)
- Admin User mit allen Rollen
- Standardrollen und Standard-Prompt-Vorlagen
- RBAC System-Daten (falls noch nicht vorhanden)

``--without-admin`` lässt den Admin-User weg. ``just dev`` nutzt das beim ersten
Start: Der Platzhalter-``sub`` des Admins würde den echten Zitadel-Login mit
derselben E-Mail als ``email_conflict`` abweisen (EXAMCRAFT-220).
"""

import sys
import os

# Add parent directory to path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database import SessionLocal
from models.auth import User, Role, Institution, UserStatus
from models.rbac import RBACRole, SubscriptionTier, Feature
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def seed_talent_factory_institution(db):
    """
    Erstellt Talent Factory Institution mit Premium Tier
    Domain: talent-factory.ch für Auto-Assignment
    """
    logger.info("🏢 Seeding Talent Factory Institution...")

    # Check if already exists
    existing = (
        db.query(Institution).filter(Institution.slug == "talent-factory").first()
    )

    if existing:
        logger.info(f"   ✅ Institution already exists: {existing.name}")
        # Update to ensure Enterprise tier (matches the create path below)
        if existing.subscription_tier != "enterprise":
            existing.subscription_tier = "enterprise"
            existing.max_users = -1  # Unlimited
            existing.max_documents = -1  # Unlimited
            existing.max_questions_per_month = 1000
            db.commit()
            logger.info("   ✅ Updated to Enterprise tier")
        return existing

    # Create new institution
    institution = Institution(
        name="Talent Factory",
        slug="talent-factory",
        domain="talent-factory.ch",  # Auto-assign users with @talent-factory.ch
        subscription_tier="enterprise",  # Enterprise tier
        max_users=-1,  # Unlimited
        max_documents=-1,  # Unlimited
        max_questions_per_month=1000,
        is_active=True,
    )

    db.add(institution)
    db.commit()
    db.refresh(institution)

    logger.info(f"   ✅ Created: {institution.name} (ID: {institution.id})")
    logger.info(f"   📧 Domain: {institution.domain}")
    logger.info(f"   💎 Tier: {institution.subscription_tier}")

    return institution


def seed_admin_user(db, institution):
    """
    Erstellt Admin-User für Development
    Email: admin@talent-factory.ch
    Kein Passwort: Login über tessera/Zitadel (Dummy-sub nur als Platzhalter)
    """
    logger.info("👤 Seeding Admin User...")

    admin_email = "admin@talent-factory.ch"

    # Check if already exists
    existing = db.query(User).filter(User.email == admin_email).first()

    if existing:
        logger.info(f"   ✅ Admin user already exists: {existing.email}")
        return existing

    # Get all roles
    admin_role = db.query(Role).filter(Role.name == "admin").first()
    dozent_role = db.query(Role).filter(Role.name == "dozent").first()
    assistant_role = db.query(Role).filter(Role.name == "assistant").first()

    if not admin_role:
        logger.warning("   ⚠️  Admin role not found - run seed_rbac_data.py first!")
        return None

    # Create admin user
    admin_user = User(
        email=admin_email,
        # No password: login runs through Zitadel (EXAMCRAFT-125). The dummy
        # sub is only a placeholder, so the user is addressable by test-login.
        zitadel_sub=f"dev-seed-{admin_email}",
        first_name="Admin",
        last_name="User",
        institution_id=institution.id,
        status=UserStatus.ACTIVE.value,
        is_superuser=True,  # Superuser privileges
        is_email_verified=True,
    )

    db.add(admin_user)
    db.flush()  # Get user.id

    # Assign all roles
    if admin_role:
        admin_user.roles.append(admin_role)
    if dozent_role:
        admin_user.roles.append(dozent_role)
    if assistant_role:
        admin_user.roles.append(assistant_role)

    db.commit()
    db.refresh(admin_user)

    logger.info(f"   ✅ Created: {admin_user.email} (ID: {admin_user.id})")
    logger.info(
        "   🔑 Kein Passwort: Login über tessera/Zitadel (E2E: /api/v1/auth/test-login)"
    )
    logger.info(f"   👑 Superuser: {admin_user.is_superuser}")
    logger.info(f"   🎭 Roles: {[r.name for r in admin_user.roles]}")

    return admin_user


def seed_rbac_data_if_needed(db):
    """
    Seeded RBAC-Daten falls noch nicht vorhanden
    Ruft seed_rbac_data.py auf
    """
    logger.info("🔐 Checking RBAC data...")

    # Check if roles exist
    role_count = db.query(RBACRole).count()
    tier_count = db.query(SubscriptionTier).count()
    feature_count = db.query(Feature).count()

    if role_count > 0 and tier_count > 0 and feature_count > 0:
        logger.info(
            f"   ✅ RBAC data already seeded ({role_count} roles, {tier_count} tiers, {feature_count} features)"
        )
        return

    logger.info("   🌱 Seeding RBAC data...")

    # Import and run RBAC seed script
    try:
        from scripts.seed_rbac_data import (
            seed_features,
            seed_rbac_roles,
            seed_role_features,
            seed_subscription_tiers,
            seed_tier_quotas,
            seed_tier_features,
        )

        seed_features(db)
        seed_rbac_roles(db)
        seed_role_features(db)
        seed_subscription_tiers(db)
        seed_tier_quotas(db)
        seed_tier_features(db)

        logger.info("   ✅ RBAC data seeded successfully")
    except Exception as e:
        logger.error(f"   ❌ Error seeding RBAC data: {e}")
        raise


_SEED_ROLE_NAMES = ("admin", "dozent", "assistant", "viewer")


def seed_default_roles_if_needed(db):
    """
    Seeded die Standardrollen (auth.Role), sobald eine davon fehlt.

    Geprüft wird auf die vier Seed-Rollen selbst, nicht auf «irgendeine Rolle
    vorhanden»: Auf einer frischen DB legt schon die Migration ec127 die Rolle
    ``mcp_user`` an, der Zähler war dann > 0 und admin/dozent/assistant/viewer
    fehlten (EXAMCRAFT-286). Sind alle vier da, bleibt die DB unberührt, damit
    ``just seed`` angepasste Bezeichnungen und Berechtigungen nicht überschreibt.
    """
    logger.info("🎭 Checking default roles...")

    present = {
        name for (name,) in db.query(Role.name).filter(Role.name.in_(_SEED_ROLE_NAMES))
    }
    if present == set(_SEED_ROLE_NAMES):
        logger.info("   ✅ Default roles already seeded")
        return

    logger.info("   🌱 Seeding default roles...")

    try:
        from utils.seed_roles import seed_default_roles

        created, updated = seed_default_roles(db)
        logger.info(f"   ✅ Default roles seeded: {created} created, {updated} updated")
    except Exception as e:
        logger.error(f"   ❌ Error seeding default roles: {e}")
        raise


def seed_default_prompts_if_needed(institution_id=None):
    """
    Seeded die Standard-Prompt-Vorlagen; idempotent (Abgleich pro Institution).

    Beim App-Start gibt es auf einer frischen DB noch keine Institution, der
    Start-Seed überspringt die Prompts dann (TF-346). Deshalb läuft er hier
    nach dem Anlegen der Institution nochmals (EXAMCRAFT-295). Ohne
    Premium-Paket tut ``seed_prompts`` nichts.
    """
    logger.info("📝 Seeding default prompts...")

    from utils.seed_prompts import seed_prompts

    seed_prompts(institution_id=institution_id)


def main(with_admin: bool = True):
    """
    Hauptfunktion zum Seeden aller Development-Daten
    """
    print("\n" + "=" * 60)
    print("🌱 ExamCraft AI - Development Data Seeding")
    print("=" * 60 + "\n")

    db = SessionLocal()
    try:
        # 1. Seed RBAC data (if needed)
        seed_rbac_data_if_needed(db)

        # 2. Seed default roles (if one of the four is missing)
        seed_default_roles_if_needed(db)

        # 3. Seed Talent Factory Institution
        institution = seed_talent_factory_institution(db)

        # 4. Seed Admin User
        if institution:
            if with_admin:
                seed_admin_user(db, institution)

            # 5. Seed default prompts for this institution (EXAMCRAFT-295)
            seed_default_prompts_if_needed(institution.id)

        print("\n" + "=" * 60)
        print("✅ Development Data Seeding Complete!")
        print("=" * 60)
        print("\n📋 Summary:")
        print("   - Institution: Talent Factory (Professional Tier)")
        print("   - Domain: talent-factory.ch (Auto-Assignment)")
        if with_admin:
            print("   - Admin User: admin@talent-factory.ch")
            print("   - Kein Passwort (Login über tessera/Zitadel)")
        print("\n💡 Next Steps:")
        if with_admin:
            print("   1. Login über tessera/Zitadel (Benutzer admin@talent-factory.ch)")
        else:
            print("   1. Login über tessera/Zitadel (erste Person wird Admin)")
        print("   2. Any user with @talent-factory.ch email will be auto-assigned")
        print("   3. OAuth users with @talent-factory.ch will join this institution")
        print("\n")

    except Exception as e:
        logger.error(f"\n❌ Error during seeding: {e}")
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    main(with_admin="--without-admin" not in sys.argv[1:])
