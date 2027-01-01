"""
Database Configuration for ExamCraft AI
SQLAlchemy setup and session management
"""

import logging
import os
from sqlalchemy import Engine, MetaData, create_engine
from sqlalchemy.orm import declarative_base, sessionmaker
from dotenv import load_dotenv

from config.database_errors import keep_values_out_of_errors
from config.logging_setup import describe_migration_failure, describe_without_message

load_dotenv()

logger = logging.getLogger(__name__)


def _normalize_db_url(url: str) -> str:
    """Normalize the legacy ``postgres://`` scheme and pin the psycopg2 driver.

    Fly's managed Postgres injects ``DATABASE_URL`` with the deprecated
    ``postgres://`` scheme, which SQLAlchemy 1.4+ no longer recognizes as a
    dialect (raises ``NoSuchModuleError: Can't load plugin:
    sqlalchemy.dialects:postgres``). ``docker-entrypoint.sh`` already rewrites
    it for the running app, but scripts launched *outside* the entrypoint —
    e.g. ``fly ssh console -C "python -m premium.scripts.repro.extract ..."``
    for the repro tooling (TF-424) — bypass that rewrite. Normalizing here, at
    the single point where the URL is consumed, makes every invocation path
    robust regardless of how the process was started.

    TF-938: SQLAlchemy 2.1.0 changed the *implicit* default driver for a
    scheme-less ``postgresql://`` URL from ``psycopg2`` to ``psycopg`` (v3),
    which isn't installed here (we use ``psycopg2-binary``). Explicitly
    qualifying the driver makes the app immune to SQLAlchemy changing that
    default again, instead of relying on an undocumented implicit choice.

    Only the leading scheme is rewritten, so a ``postgres://`` substring inside
    a password is never touched. Driver-qualified variants like
    ``postgresql+psycopg2://`` already pass through unchanged.
    """
    legacy_prefix = "postgres://"
    if url.startswith(legacy_prefix):
        url = "postgresql://" + url[len(legacy_prefix) :]

    driverless_prefix = "postgresql://"
    if url.startswith(driverless_prefix):
        url = "postgresql+psycopg2://" + url[len(driverless_prefix) :]

    return url


# Database URL - for development we use PostgreSQL from Docker
DATABASE_URL = _normalize_db_url(
    os.getenv(
        "DATABASE_URL", "postgresql://examcraft:examcraft_dev@localhost:5432/examcraft"
    )
)


def create_app_engine(url: str) -> Engine:
    """Engine with the settings of the API and the workers."""
    # Engine pool-resilience settings (TF-327): pool_recycle prevents stale
    # connections after Fly internalrouting idle-timeouts (~5-10 min); connect_timeout
    # caps DNS/TCP handshake hangs at 5 s; pool_size=10 + max_overflow=20 give up
    # to 30 concurrent connections PER PROCESS under burst load. With FastAPI
    # workers and Celery workers each opening their own pool, total connections
    # to PG = 30 × (api_workers + celery_workers) — keep this in mind when sizing
    # PG max_connections on Fly. pool_pre_ping (existing) remains as the reactive
    # checkout-time validation.
    app_engine = create_engine(
        url,
        pool_pre_ping=True,
        pool_recycle=1800,
        pool_size=10,
        max_overflow=20,
        connect_args={"connect_timeout": 5},
        hide_parameters=True,
    )
    keep_values_out_of_errors(app_engine)
    return app_engine


engine = create_app_engine(DATABASE_URL)

# Create SessionLocal class
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Constraint naming convention (TF-339). It reproduces PostgreSQL's own
# default names, so ``create_all`` and ``alembic upgrade head`` name every
# unnamed PK/FK/UNIQUE identically and production keeps its existing names —
# no rename migration needed. Explicit names (``name=...``) still win; FKs
# that a migration created under an explicit name carry that name in the
# model too. CHECK constraints are left out on purpose: a ``ck`` template with
# ``%(constraint_name)s`` would rewrite every explicitly named CHECK.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",  # SQLAlchemy's default, kept as is
    "uq": "%(table_name)s_%(column_0_N_name)s_key",
    "fk": "%(table_name)s_%(column_0_N_name)s_fkey",
    "pk": "%(table_name)s_pkey",
}

# Create Base class
Base = declarative_base(metadata=MetaData(naming_convention=NAMING_CONVENTION))


def get_db():
    """
    Dependency for FastAPI to obtain a database session
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def create_tables():
    """
    Create all tables in the database

    IMPORTANT: Imports all models so they are registered with Base
    """
    # Import all models to register them with Base
    # This must be done before create_all() is called

    # Import Core models first (CRITICAL: Must be imported before Premium models!)
    try:
        from models.auth import (  # noqa: F401
            User,
            Role,
            Institution,
            AuditLog,
            OAuthAccount,
        )
        from models.document import Document, DocumentStatus  # noqa: F401

        # TF-964: question_reviews.generation_job_id references this table.
        from models.question_generation_job import QuestionGenerationJob  # noqa: F401
        from models.question_review import (  # noqa: F401
            QuestionReview,
            ReviewStatus,
            ReviewComment,
        )
        from models.question_version import QuestionVersion  # noqa: F401
        from models.rbac import (  # noqa: F401
            RBACRole,
            SubscriptionTier,
            Feature,
            RoleFeature,
            TierFeature,
            TierQuota,
        )
        from models.email_event import (  # noqa: F401
            EmailEvent,
            EmailSuppressionList,
        )
        from models.help import (  # noqa: F401
            HelpOnboardingProgress,
            HelpConversation,
            HelpFeedback,
            HelpContextHint,
            HelpFaqCache,
            HelpDismissedHint,
            HelpIndexState,
        )
        from models.feedback_cluster import FeedbackCluster  # noqa: F401

        logger.info(
            "Core models imported (Auth + Documents + Question Review + RBAC + Email + Help)"
        )
    except Exception as e:
        logger.exception("Failed to import core models (cannot start)")
        raise RuntimeError(f"Failed to import core models (cannot start): {e}") from e

    # Import Premium models (if available)
    # NOTE: We import Premium models using standard imports (not importlib.util)
    # to avoid double-registration issues with SQLAlchemy
    try:
        import os

        # Check if premium package is mounted (Docker: /app/premium)
        premium_models_path = "/app/premium/models"
        if not os.path.exists(premium_models_path):
            # Fallback for local development
            premium_models_path = os.path.join(
                os.path.dirname(__file__), "..", "..", "premium", "backend", "models"
            )

        if os.path.exists(premium_models_path):
            # Import Premium models using standard imports to avoid double-registration
            try:
                from premium.models.prompt import Prompt  # noqa: F401
                from premium.models.chat_db import ChatSession  # noqa: F401
                from premium.models.wizard import WizardSession, WizardMessage  # noqa: F401

                logger.info(
                    "Premium models imported (Prompt Knowledge Base + ChatBot + Wizard)"
                )
            except ImportError as ie:
                logger.warning(f"Premium models import failed: {ie}")
        else:
            logger.warning("Premium package not found - skipping premium models")
    except Exception:
        logger.exception("Premium models not available")

    # Run migrations (Alembic) or create tables directly (fallback)
    _run_migrations_or_create_all()


def _seed_system_data():
    """Seeds migration-embedded reference data that the create_all path skips.

    Only the create_all fallback (Alembic unavailable or failed) needs this: it
    builds the schema from the models but does not run migration bodies — data
    seeds that live inside a migration (e.g. tf333's SYSTEM_GRADING_SCHEMES)
    would otherwise be missing. The fresh-DB branch replays the migrations and
    gets the seed from tf333 itself (TF-434). Idempotent by name (TF-433).
    """
    try:
        from db_seed import seed_system_grading_schemes

        with engine.begin() as conn:
            inserted = seed_system_grading_schemes(conn)
        if inserted:
            logger.info(f"Seeded {inserted} system grading scheme(s)")
    except Exception as e:  # noqa: BLE001 — a seed failure must never block boot
        logger.error(
            "System-Seed übersprungen — grading_schemes evtl. leer; "
            "Notenauflösung kann fehlschlagen. Manuell nachholbar via "
            f"seed_system_grading_schemes(). {describe_without_message(e)}"
        )


def _run_migrations_or_create_all():
    """
    Run Alembic migrations or create tables directly.

    Behavior depends on the AUTO_MIGRATE env var:
    - AUTO_MIGRATE=true: run 'alembic upgrade head' (for development)
    - AUTO_MIGRATE absent or not 'true': only check whether migrations are pending and warn
    - Fallback: Base.metadata.create_all() if Alembic is not available

    IMPORTANT: NEVER auto-migrate in production. Migrations must be
    run there manually after review:
        alembic upgrade head
    """
    import os

    alembic_dir = os.path.join(os.path.dirname(__file__), "alembic")
    alembic_ini = os.path.join(os.path.dirname(__file__), "alembic.ini")
    auto_migrate = os.getenv("AUTO_MIGRATE", "false").lower() == "true"

    if os.path.exists(alembic_dir) and os.path.exists(alembic_ini):
        try:
            from alembic.config import Config
            from alembic import command
            from alembic.script import ScriptDirectory
            from alembic.runtime.migration import MigrationContext

            alembic_cfg = Config(alembic_ini)
            alembic_cfg.set_main_option("sqlalchemy.url", str(engine.url))

            # Check whether migrations are pending
            script = ScriptDirectory.from_config(alembic_cfg)
            head_rev = script.get_current_head()

            with engine.connect() as conn:
                context = MigrationContext.configure(conn)
                current_rev = context.get_current_revision()

            if current_rev == head_rev:
                logger.info(f"Database schema is up to date (revision: {current_rev})")
                return

            # Fresh database: no revision and no tables — replay the full
            # chain from the tf434_baseline root, exactly like production
            # got there. Runs migration bodies incl. data seeds (TF-434).
            if current_rev is None:
                from sqlalchemy import inspect as sa_inspect

                inspector = sa_inspect(engine)
                if not inspector.has_table("users"):
                    logger.info(
                        "Fresh database detected — running alembic upgrade head..."
                    )
                    command.upgrade(alembic_cfg, "head")
                    logger.info(f"Schema created via migrations at {head_rev}")
                    return

            pending_msg = (
                f"Pending migrations: DB at {current_rev or 'None'}, head at {head_rev}"
            )

            if auto_migrate:
                logger.info(f"{pending_msg} — running alembic upgrade head...")
                command.upgrade(alembic_cfg, "head")
                logger.info("Database migrations applied successfully")
                return
            else:
                logger.warning(pending_msg)
                logger.warning(
                    "Set AUTO_MIGRATE=true or run manually: alembic upgrade head"
                )
                # Don't abort — the app should still start, but the warning stays visible
                return

        except ImportError:
            # Alembic not installed — acceptable to fall back to create_all
            logger.warning("Alembic not installed, falling back to create_all")
        except Exception as e:
            # Without the message: for a failed data migration it contains row
            # values, and ERROR records are forwarded (EXAMCRAFT-366)
            logger.error(
                f"CRITICAL: Alembic migration failed: {describe_without_message(e)}"
            )
            # When AUTO_MIGRATE=true, the operator explicitly asked us to apply
            # migrations on boot. Falling through to Base.metadata.create_all()
            # would mask the failure: new model tables get created, but
            # ALTER-style migrations (column adds/renames, data backfills like
            # TF-330) silently fail to apply. The container would boot a
            # half-migrated schema and serve traffic. Re-raise so the deploy
            # pipeline reports the failure instead of producing an inconsistent
            # production state.
            # uvicorn prints this exception to the container log. "from None"
            # keeps the original one, with its message, out of that traceback
            # (EXAMCRAFT-393).
            if auto_migrate:
                raise RuntimeError(
                    "Alembic migration failed under AUTO_MIGRATE=true: "
                    f"{describe_migration_failure(e)}"
                ) from None
            # ERROR: the log forwarder drops warnings (EXAMCRAFT-366)
            logger.error(
                "The database schema may be inconsistent. Fix migrations before proceeding."
            )

    Base.metadata.create_all(bind=engine)
    # create_all skips migration bodies → catch up on data seeds (TF-433).
    _seed_system_data()
    logger.info("Database tables created/verified (create_all fallback)")


if __name__ == "__main__":
    create_tables()
