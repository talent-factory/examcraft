"""
ExamCraft AI - FastAPI Backend
AI-powered platform for automatically generating exam questions
"""

import asyncio

from fastapi import FastAPI, Header, HTTPException, Request, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from typing import List, Optional
from contextlib import asynccontextmanager
from hmac import compare_digest
import os
import logging
from dotenv import load_dotenv
from middleware.rate_limit import RateLimitMiddleware
from database import get_db
from models.auth import User
from utils.auth_utils import require_permission

# Setup logger
logger = logging.getLogger(__name__)

# Load environment variables
load_dotenv()

# Console logging must be configured before the first message and before
# init_observability() attaches its own root handler (EXAMCRAFT-57)
from config.logging_setup import (  # noqa: E402
    configure_console_logging,
    describe_without_message,
)

configure_console_logging()

# Initialize Observability (must be done before FastAPI app creation, TF-865)
from config.observability import init_observability  # noqa: E402

init_observability()

# Initialize Celery App (for async task processing)
try:
    from celery_app import celery_app  # noqa: F401

    logger.info("✅ Celery app initialized for async document processing")
except Exception as e:
    logger.warning(f"⚠️  Celery initialization warning: {str(e)}")

# Lazy-loaded services (to reduce memory at startup)
_claude_service = None

# Strong references to fire-and-forget background tasks.
# Without this, asyncio.create_task() only holds a weak reference to the task,
# which may be garbage-collected mid-run (CPython gotcha; see stdlib asyncio docs).
_background_tasks: set[asyncio.Task] = set()


def _log_task_exception(task: asyncio.Task) -> None:
    """Log unhandled exceptions from fire-and-forget tasks.

    Handles the three failure modes of bare `lambda t: t.exception() and logger.error(...)`:
    - `task.cancelled()` must be checked first; `task.exception()` raises
      `CancelledError` on cancelled tasks instead of returning it.
    - `CancelledError` is `BaseException` (not `Exception`), so the inner
      `try/except Exception` inside the task body does not catch it.
    - Without proper exception retrieval, asyncio emits "Task exception was
      never retrieved" warnings to stderr, bypassing our logger and
      observability backend.
    """
    if task.cancelled():
        logger.warning("Background task cancelled (likely app shutdown)")
        return
    exc = task.exception()
    if exc is not None:
        logger.error("Background task raised: %s", exc, exc_info=exc)


def get_claude_service():
    """Lazy-load Claude service only when needed"""
    global _claude_service
    if _claude_service is None:
        from services.claude_service import ClaudeService

        _claude_service = ClaudeService()
    return _claude_service


# Lifespan event handler (replaces deprecated on_event)
@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Lifespan event handler for startup and shutdown events.
    Replaces deprecated @app.on_event("startup") and @app.on_event("shutdown")
    """
    # Detect deployment mode
    deployment_mode = os.getenv("DEPLOYMENT_MODE", "core")
    is_full_deployment = deployment_mode == "full"

    logger.info(f"ExamCraft AI - Starting ({deployment_mode.upper()} mode)")

    # Startup: Initialize database tables
    from database import create_tables, SessionLocal

    create_tables()

    # Startup: Validate the active Claude model against the Models API (TF-438).
    # Catches a retired model at deploy/restart time and falls back to a curated
    # alternative, instead of failing on the first customer request. Fail-open.
    try:
        from services.claude_service import validate_claude_model_on_startup

        await validate_claude_model_on_startup()
    except Exception as e:
        logger.warning(f"Claude model startup validation skipped: {e}", exc_info=True)

    # Startup: Check that the gateway key's scope covers every ExamCraft alias
    # (TF-999). Runs in a background thread so an unreachable gateway never
    # delays startup; the result is reported by /api/v1/health.
    try:
        from services import llm_gateway

        llm_gateway.start_key_alias_scope_check()
    except Exception as e:
        logger.warning(f"LLM gateway key scope check skipped: {e}", exc_info=True)

    # Startup: Seed default roles
    try:
        from utils.seed_roles import seed_default_roles

        db = SessionLocal()
        try:
            created, updated = seed_default_roles(db)
            logger.info(f"Roles seeded: {created} created, {updated} updated")
        finally:
            db.close()
    except Exception as e:
        logger.exception(f"Error seeding roles: {e}")

    # Startup: Seed RBAC data (Features, Tiers, Quotas)
    try:
        from scripts.seed_rbac_data import main as seed_rbac_data

        seed_rbac_data()
        logger.info("RBAC data seeded successfully")
    except Exception as e:
        logger.exception(f"Error seeding RBAC data: {e}")

    # Startup: Seed default prompts (Premium/Enterprise feature)
    if is_full_deployment:
        try:
            from utils.seed_prompts import seed_prompts

            seed_prompts()
            logger.info("Premium prompts seeded")
        except ImportError:
            logger.warning("Premium package not available, skipping prompt seeding")
        except Exception as e:
            logger.exception(f"Error seeding prompts: {e}")

        # Startup: Auto-index documentation into Qdrant (Full Replace)
        # Runs asynchronously as a fire-and-forget task so FastAPI can serve
        # /health immediately. Synchronous indexing of the full docs corpus
        # plus cold-start vector-backend initialisation (model download or
        # remote warm-up) would exceed Fly.io's health-check grace period
        # (see fly.toml: [checks.health].grace_period).
        async def _index_docs_background():
            try:
                from services.vector_service_factory import vector_service

                if not (
                    hasattr(vector_service, "client")
                    and vector_service.client is not None
                ):
                    # In full deployment mode this is an error state:
                    # the operator expected Qdrant to be reachable.
                    logger.error(
                        "Qdrant client is None in full deployment mode — "
                        "indexing skipped. Check QDRANT_URL and factory init logs."
                    )
                    return

                from services.docs_indexer_service import (
                    DocsIndexerService,
                    IndexingInProgressError,
                )

                db = SessionLocal()
                try:
                    service = DocsIndexerService(db)
                    result = await service.run_index(full_scan=True)
                    logger.info(f"Docs indexing completed: {result['indexed']} files")
                except IndexingInProgressError:
                    # Only realistic on overlapping container rollovers; next
                    # startup or admin call will catch up.
                    logger.info(
                        "Docs indexing lock held by another run; skipping startup indexing."
                    )
                finally:
                    db.close()
            except Exception as e:
                logger.error(f"Docs indexing failed: {e}", exc_info=True)

        docs_index_task = asyncio.create_task(_index_docs_background())
        # Keep a strong reference (GC safety) and remove it when done.
        _background_tasks.add(docs_index_task)
        docs_index_task.add_done_callback(_background_tasks.discard)
        # Safety net for exceptions that escape the inner try/except
        # (primarily CancelledError during shutdown, plus any import-time
        # errors above the try block). This is not duplication of the inner
        # handler — it catches a strictly disjoint set of failure modes.
        docs_index_task.add_done_callback(_log_task_exception)
        logger.info("Docs indexing started in background")
    else:
        logger.info("Running in Core mode - Premium features disabled")

    # Startup: Initialize i18n translations
    from services.translation_service import init_translations

    init_translations()
    logger.info("i18n translations initialized")

    # Startup: Seed help context hints
    try:
        from utils.seed_help_hints import seed_help_hints

        db = SessionLocal()
        try:
            created = seed_help_hints(db)
            logger.info(f"Help hints seeded: {created} created")
        finally:
            db.close()
    except Exception as e:
        logger.exception(f"Error seeding help hints: {e}")

    # Premium/Enterprise Features: Replace Core placeholders BEFORE loading routers
    if is_full_deployment:
        logger.info("Loading Premium/Enterprise Features...")

        # Premium: locale directory (ADR 0006). Registered before any premium
        # router is loaded, so api_error() with a premium key never resolves
        # to the generic fallback sentence. premium.__path__ rather than a
        # fixed path: the package lives at /app/premium on Fly and at
        # /packages/premium under Compose.
        # register_locale_dir() raises FileNotFoundError when the directory is
        # missing — that's a packaging bug and must crash startup here rather
        # than degrade every premium error message to the generic fallback
        # sentence, so only the "premium package not installed" case (Core
        # deployment misconfigured as full) is swallowed.
        try:
            import premium
        except ImportError as e:
            logger.warning(f"Premium locales not available: {e}")
        else:
            from services.translation_service import register_locale_dir

            register_locale_dir(os.path.join(premium.__path__[0], "locales"))
            logger.info("Premium locales registered")

        # Premium: RAG Service (replace Core placeholder with Premium implementation)
        # IMPORTANT: This must happen BEFORE loading API routers that use rag_service
        try:
            from premium.services.rag_service import RAGService
            import services.rag_service as core_rag_module

            # Replace Core RAG service singleton with Premium implementation
            core_rag_module.rag_service = RAGService()
            logger.info("✅ Premium RAG Service loaded and replaced Core placeholder")
        except ImportError as e:
            logger.warning(f"Premium RAG Service not available: {e}")
        except Exception as e:
            logger.error(f"Error loading Premium RAG Service: {e}", exc_info=True)

    # Startup: Load API routers (Core Package)
    # Premium features (vector_search, chat, prompts) are available in Premium
    # package. The router modules live in core/backend/api/ and are loaded here
    # rather than at module import time to keep app-creation cheap.
    import importlib
    import sys

    # Get the core backend path
    core_api_path = os.path.join(os.path.dirname(__file__), "api")

    def _load_api_module(dotted_name: str, *relative_path: str):
        """Load an api/ router module under its canonical dotted name.

        Every module is registered in ``sys.modules`` under the name it would
        have if it had been imported normally (``api.documents``, not
        ``core_api_documents``), and an already-imported module is reused
        instead of being loaded a second time. That gives exactly ONE module
        object per name, which matters twice over:

        * Production: absolute imports between router modules (e.g.
          ``from api.question_review import _serialize_competency`` in
          exams.py) resolve through ``sys.modules``. Loading under a synthetic
          name left that lookup to the filesystem, which crash-looped the
          prod image after v1.8.0 (TF-417; same class of bug as TF-320).
        * Tests: the router registered below IS the module a test reaches via
          ``patch("api.<module>....")``. Under the old synthetic names the
          route was served by a second, unreachable module object, so patches
          silently missed and results depended on whether some earlier test
          had already triggered the lifespan (TF-660, TF-745).

        Load order still matters for modules that import each other at module
        level — see the ordering comments below.
        """
        if dotted_name in sys.modules:
            return sys.modules[dotted_name]

        spec = importlib.util.spec_from_file_location(
            dotted_name, os.path.join(core_api_path, *relative_path)
        )
        module = importlib.util.module_from_spec(spec)
        # Register before exec_module so circular imports between router
        # modules resolve to the partially initialised module, exactly as
        # CPython's own import machinery does.
        sys.modules[dotted_name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            # Don't leave a half-executed module behind for the next importer.
            sys.modules.pop(dotted_name, None)
            raise
        # A normal import also sets the module as an attribute of its package;
        # monkeypatch.setattr("api.<module>....") relies on it.
        parent, _, child = dotted_name.rpartition(".")
        setattr(importlib.import_module(parent), child, module)
        return module

    documents = _load_api_module("api.documents", "documents.py")
    rag_exams = _load_api_module("api.rag_exams", "rag_exams.py")

    # TF-320: load tags BEFORE question_review and exams because both do
    # ``from api.tags import TagOut``.
    tags_api = _load_api_module("api.tags", "tags.py")

    # TF-417: load question_review BEFORE exams — exams.py does
    # ``from api.question_review import _serialize_competency``.
    question_review = _load_api_module("api.question_review", "question_review.py")

    exams_api = _load_api_module("api.exams", "exams.py")
    submissions_api = _load_api_module("api.submissions", "submissions.py")
    student_classes_api = _load_api_module("api.student_classes", "student_classes.py")
    org_units_api = _load_api_module("api.org_units", "org_units.py")
    students_api = _load_api_module("api.students", "students.py")
    result_retention_api = _load_api_module(
        "api.result_retention", "result_retention.py"
    )
    moodle_connections_api = _load_api_module(
        "api.moodle_connections", "moodle_connections.py"
    )
    moodle_roundtrip_api = _load_api_module(
        "api.moodle_roundtrip", "moodle_roundtrip.py"
    )
    grades_api = _load_api_module("api.grades", "grades.py")
    grading_schemes_api = _load_api_module("api.grading_schemes", "grading_schemes.py")

    # TF-400: competency framework CRUD. A later Premium import
    # ``from api.competency_frameworks import FrameworkOut`` has to resolve to
    # this instance.
    competency_frameworks_api = _load_api_module(
        "api.competency_frameworks", "competency_frameworks.py"
    )

    stats_api = _load_api_module("api.stats", "stats.py")
    grade_export_api = _load_api_module("api.grade_export", "grade_export.py")

    # TF-435: push graded feedback (points + comments) back to Moodle.
    moodle_feedback_push_api = _load_api_module(
        "api.moodle_feedback_push", "moodle_feedback_push.py"
    )

    # TF-337: paginated activity endpoint (own / institution scope).
    # Loaded BEFORE dashboard because dashboard.py imports ActivityType from it.
    activity_api = _load_api_module("api.activity", "activity.py")

    # TF-415: in-app audit-log view (RBAC-scoped read endpoint).
    audit_api = _load_api_module("api.audit", "audit.py")

    dashboard_api = _load_api_module("api.dashboard", "dashboard.py")
    auth = _load_api_module("api.auth", "auth.py")
    auth_oidc = _load_api_module("api.auth_oidc", "auth_oidc.py")
    admin = _load_api_module("api.admin", "admin.py")
    gdpr = _load_api_module("api.gdpr", "gdpr.py")
    specula_test = _load_api_module("api.specula_test", "specula_test.py")

    rbac_api = _load_api_module("api.v1.rbac", "v1", "rbac.py")
    billing_api = _load_api_module("api.v1.billing", "v1", "billing.py")
    webhooks_api = _load_api_module("api.v1.webhooks", "v1", "webhooks.py")

    # WebSocket API (task progress streaming)
    websocket_api = _load_api_module("api.v1.websocket", "v1", "websocket.py")

    # Smart Help Widget (TF-308)
    help_api = _load_api_module("api.v1.help", "v1", "help.py")

    # Public compliance downloads (TF-746). Pydantic's forward-ref resolution
    # for ``from __future__ import annotations`` in api/legal.py needs the
    # module to be reachable under its canonical name.
    legal_api = _load_api_module("api.legal", "legal.py")

    # Frontend-Fehler-Proxy (TF-864, ADR-012-Pattern). Unauthentifiziert, siehe api/monitoring.py.
    monitoring_api = _load_api_module("api.monitoring", "monitoring.py")

    app.include_router(auth.router)
    app.include_router(auth_oidc.router)
    app.include_router(admin.router)
    app.include_router(gdpr.router)
    app.include_router(documents.router)
    app.include_router(rag_exams.router)
    app.include_router(rbac_api.router)
    app.include_router(question_review.router)
    app.include_router(tags_api.router)
    app.include_router(exams_api.router)
    app.include_router(submissions_api.router)
    app.include_router(submissions_api.exams_alias_router)
    app.include_router(student_classes_api.router)
    app.include_router(org_units_api.router)
    app.include_router(students_api.router)
    app.include_router(result_retention_api.router)
    app.include_router(moodle_connections_api.router)
    app.include_router(moodle_roundtrip_api.router)
    app.include_router(grades_api.router_grades)
    app.include_router(grades_api.router_exams_review_queue)
    app.include_router(grading_schemes_api.router)
    app.include_router(competency_frameworks_api.router)
    app.include_router(stats_api.router_exam_stats)
    app.include_router(stats_api.router_submission_stats)
    app.include_router(grade_export_api.router)
    app.include_router(moodle_feedback_push_api.router)
    app.include_router(dashboard_api.router)
    app.include_router(activity_api.router)
    app.include_router(audit_api.router)
    app.include_router(billing_api.router, prefix="/api/v1/billing", tags=["billing"])
    app.include_router(
        webhooks_api.router, prefix="/api/v1/webhooks", tags=["webhooks"]
    )
    app.include_router(websocket_api.router)
    app.include_router(help_api.router)
    app.include_router(legal_api.router)
    app.include_router(monitoring_api.router)

    # Email Webhooks (SubscribeFlow)
    try:
        from webhooks import subscribeflow_router

        app.include_router(subscribeflow_router)
        logger.info("Email webhooks loaded (SubscribeFlow)")
    except ImportError as e:
        logger.warning(f"Email webhooks not available: {e}")
    except Exception as e:
        # Without this log a broken webhook receiver would boot the app
        # "successfully" (health checks pass) with zero observability event
        # -- every SubscribeFlow delivery-status call would then 404 with
        # nothing pointing at why.
        # logger.error reaches Specula (config/observability.py's
        # SpeculaLogHandler forwards ERROR+, TF-865); this is still a
        # soft-continue rather than a fatal startup failure, since email
        # deliverability tracking shouldn't take down exam-generation with it.
        logger.error(f"Error loading email webhooks: {e}", exc_info=True)

    # Specula Smoke-Test Router (only in development), TF-868. No default: the
    # routes need no login, so an unset ENVIRONMENT keeps them out.
    if os.getenv("ENVIRONMENT") == "development":
        app.include_router(specula_test.router)

    # SuperAdmin worker-pipeline trigger (TF-359): registered in ALL
    # environments so the worker -> observability-backend path can be
    # verified in production.
    # Access is locked to SuperAdmins via get_current_superuser.
    app.include_router(specula_test.admin_router)

    # Premium/Enterprise Features: Load additional Premium APIs
    if is_full_deployment:
        # Create premium tables if they don't exist
        try:
            from premium.models.chat_db import ChatSession, ChatMessage  # noqa: F401
            from premium.models.prompt import Prompt, PromptTemplate, PromptUsageLog  # noqa: F401
            from premium.models.portfolio_assessment import (  # noqa: F401
                PortfolioCriterion,
                PortfolioTemplate,
                PortfolioTemplatePhase,
            )
            from database import engine
            from database import Base

            Base.metadata.create_all(bind=engine)
            logger.info("Premium database tables created/verified")
        except ImportError as e:
            logger.warning(f"Premium models not available: {e}")
        except Exception as e:
            logger.exception(f"Error creating premium tables: {e}")

        # Premium: Prompts API
        try:
            from premium.api.v1 import prompts as prompts_api

            app.include_router(prompts_api.router)
            logger.info("Premium Prompts API loaded")
        except ImportError as e:
            logger.warning(f"Premium Prompts API not available: {e}")
        except Exception as e:
            logger.exception(f"Error loading Premium Prompts API: {e}")

        # Premium: Portfolio-Template-API (Epic 1, TF-906)
        try:
            from premium.api.v1 import portfolio_templates as portfolio_templates_api

            app.include_router(portfolio_templates_api.router)
            logger.info("Premium Portfolio-Templates API loaded")
        except ImportError as e:
            logger.warning(f"Premium Portfolio-Templates API not available: {e}")
        except Exception as e:
            logger.error(
                f"Error loading Premium Portfolio-Templates API: {e}", exc_info=True
            )

        # Premium: Portfolio-GitHub-Credential-API (Epic 2, TF-921)
        try:
            from premium.api.v1 import (
                portfolio_github_credentials as portfolio_github_credentials_api,
            )

            app.include_router(portfolio_github_credentials_api.router)
            logger.info("Premium Portfolio-GitHub-Credential API loaded")
        except ImportError as e:
            logger.warning(
                f"Premium Portfolio-GitHub-Credential API not available: {e}"
            )
        except Exception as e:
            logger.error(
                f"Error loading Premium Portfolio-GitHub-Credential API: {e}",
                exc_info=True,
            )

        # Premium: Portfolio-Assessment-API (Epic 2, TF-921)
        try:
            from premium.api.v1 import (
                portfolio_assessments as portfolio_assessments_api,
            )

            app.include_router(portfolio_assessments_api.router)
            logger.info("Premium Portfolio-Assessments API loaded")
        except ImportError as e:
            logger.warning(f"Premium Portfolio-Assessments API not available: {e}")
        except Exception as e:
            logger.error(
                f"Error loading Premium Portfolio-Assessments API: {e}",
                exc_info=True,
            )

        # Premium: Chat API (Document ChatBot)
        try:
            from premium.api.v1 import chat as chat_api

            app.include_router(chat_api.router)
            logger.info("Premium Chat API loaded")
        except ImportError as e:
            logger.warning(f"Premium Chat API not available: {e}")
        except Exception as e:
            logger.exception(f"Error loading Premium Chat API: {e}")

        # Premium: KI-Vorschlag pro Block (EXAMCRAFT-229)
        try:
            from premium.api.v1 import ai_assist as ai_assist_api

            app.include_router(ai_assist_api.router)
            logger.info("Premium AI Assist API loaded")
        except ImportError as e:
            logger.warning(f"Premium AI Assist API not available: {e}")
        except Exception as e:
            logger.exception(f"Error loading Premium AI Assist API: {e}")

        # Premium: LLM-Fragencheck (EXAMCRAFT-230)
        try:
            from premium.api.v1 import question_check_ai as question_check_ai_api

            app.include_router(question_check_ai_api.router)
            logger.info("Premium Question-Check-AI API loaded")
        except ImportError as e:
            logger.warning(f"Premium Question-Check-AI API not available: {e}")
        except Exception as e:
            logger.exception(f"Error loading Premium Question-Check-AI API: {e}")

        # Premium: Wizard API
        try:
            from premium.api.v1 import wizard as wizard_api

            app.include_router(wizard_api.router)
            logger.info("Premium Wizard API loaded")
        except ImportError as e:
            logger.warning(f"Premium Wizard API not available: {e}")
        except Exception as e:
            logger.exception(f"Error loading Premium Wizard API: {e}")

        # Premium: Ops-Dashboard Health API (TF-785)
        try:
            from premium.api.v1 import ops as ops_api

            app.include_router(ops_api.router)
            logger.info("Premium Ops Health API loaded")
        except ImportError as e:
            logger.warning(f"Premium Ops Health API not available: {e}")
        except Exception as e:
            logger.exception(f"Error loading Premium Ops Health API: {e}")

        # Premium: Activity Heartbeat API (TF-833). Aliased to
        # activity_heartbeat_api, not activity_api like its siblings above —
        # activity_api is already bound above (line ~334) to the unrelated,
        # pre-existing core "activity feed" module (api.activity, TF-337).
        # Reusing the name would silently rebind it without erroring, so a
        # future consistency pass renaming this back to activity_api could
        # mask that this is a different router entirely.
        try:
            from premium.api.v1 import activity as activity_heartbeat_api

            app.include_router(activity_heartbeat_api.router)
            logger.info("Premium Activity Heartbeat API loaded")
        except ImportError as e:
            logger.warning(f"Premium Activity Heartbeat API not available: {e}")
        except Exception as e:
            logger.exception(f"Error loading Premium Activity Heartbeat API: {e}")

        # Premium: MCP Facade Server (Fly.io Management Tools)
        try:
            from premium.mcp import create_mcp_app
            from premium.mcp.auth import (
                oauth_protected_resource,
                oauth_authorization_server,
            )

            mcp_app = create_mcp_app()
            install_error_envelope_handlers(mcp_app)
            app.mount("/mcp", mcp_app)

            # Redirect /mcp → /mcp/ (FastAPI mount only handles /mcp/*)
            @app.api_route("/mcp", methods=["GET", "POST", "DELETE"])
            async def mcp_redirect(request: Request):
                from starlette.responses import RedirectResponse

                url = str(request.url).replace("/mcp", "/mcp/", 1)
                # Respect X-Forwarded-Proto from reverse proxy (e.g. Fly.io TLS termination)
                proto = request.headers.get("x-forwarded-proto", "")
                if proto == "https" and url.startswith("http://"):
                    url = url.replace("http://", "https://", 1)
                return RedirectResponse(url=url, status_code=307)

            # Expose well-known endpoints at root level for MCP discovery (RFC 9728)
            # Clients try /.well-known/oauth-protected-resource/mcp before /mcp/.well-known/...
            app.get("/.well-known/oauth-protected-resource/mcp")(
                oauth_protected_resource
            )
            app.get("/.well-known/oauth-protected-resource")(oauth_protected_resource)
            app.get("/.well-known/oauth-authorization-server/mcp")(
                oauth_authorization_server
            )
            app.get("/.well-known/oauth-authorization-server")(
                oauth_authorization_server
            )
            logger.info("Premium MCP Facade Server mounted at /mcp/")
        except ImportError as e:
            logger.warning(f"Premium MCP Server not available: {e}")
        except Exception as e:
            logger.exception(f"Error loading Premium MCP Server: {e}")

    else:
        logger.info("Core mode - Premium/Enterprise APIs not loaded")

    # Startup: Reset any documents stuck in PROCESSING status
    # (happens when backend restarts during document processing)
    try:
        from models.document import Document, DocumentStatus

        db = SessionLocal()
        try:
            processing_docs = (
                db.query(Document)
                .filter(Document.status == DocumentStatus.PROCESSING)
                .all()
            )

            if processing_docs:
                logger.warning(
                    f"Found {len(processing_docs)} documents stuck in PROCESSING status"
                )
                for doc in processing_docs:
                    # ID only: file names can contain personal data
                    logger.info(f"Resetting document {doc.id}")
                    doc.status = DocumentStatus.UPLOADED
                    doc.doc_metadata = doc.doc_metadata or {}
                    if isinstance(doc.doc_metadata, dict):
                        doc.doc_metadata["reset_at_startup"] = True

                db.commit()
                logger.info(
                    f"Reset {len(processing_docs)} documents to UPLOADED status"
                )
        finally:
            db.close()
    except Exception as e:
        # No message text: for a failed UPDATE it contains the row values, and
        # ERROR records are forwarded to the observability backend.
        logger.error(
            f"Error resetting processing documents: {describe_without_message(e)}"
        )

    # Startup: Reap stuck ImportJob rows. A worker kill/OOM/deploy
    # mid-pipeline leaves ``import_jobs.status='running'`` forever
    # because no code path ever transitions out without the pipeline
    # finishing. Mark anything older than 30 minutes as FAILED so the
    # job-list UI shows a terminal state instead of a zombie.
    try:
        from datetime import datetime, timedelta, timezone

        from enums import ImportJobStatus
        from models.submission import ImportJob

        db = SessionLocal()
        try:
            cutoff = datetime.now(timezone.utc) - timedelta(minutes=30)
            stuck = (
                db.query(ImportJob)
                .filter(
                    ImportJob.status == ImportJobStatus.RUNNING.value,
                    ImportJob.started_at < cutoff,
                )
                .all()
            )
            for job in stuck:
                job.status = ImportJobStatus.FAILED.value
                job.finished_at = datetime.now(timezone.utc)
                existing = list(job.error_log or [])
                existing.append(
                    {
                        "row_index": 0,
                        # The response renders the code; ``reason`` is log
                        # text and stays in the DB row (TF-971).
                        "code": "submissions_import_interrupted",
                        "reason": (
                            "Worker wahrscheinlich vor Abschluss beendet "
                            "(OOM/Deploy/Kill)."
                        ),
                        "step": "watchdog",
                        "exception_type": "WatchdogTimeout",
                    }
                )
                job.error_log = existing
            if stuck:
                db.commit()
                logger.info(f"Reaped {len(stuck)} stuck import_jobs")
        finally:
            db.close()
    except Exception as e:
        # No message text, as above: error_log can contain student data
        logger.error(f"Error reaping stuck import jobs: {describe_without_message(e)}")

    yield  # Application is running

    # Shutdown: Give in-flight docs indexing a bounded chance to finish so
    # that Qdrant isn't left in partial state (cleared but not re-populated).
    # If the task is still running after 30s, proceed — the next startup
    # will full-scan again and self-heal.
    for task in list(_background_tasks):
        if task.done():
            continue
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=30)
        except asyncio.TimeoutError:
            logger.warning(
                "Shutdown: background task did not complete within 30s; "
                "Qdrant docs_help may be in partial state until next startup."
            )
        except asyncio.CancelledError:
            logger.warning("Shutdown: background task cancelled during grace window.")


# Initialize FastAPI app with lifespan
app = FastAPI(
    title="ExamCraft AI API",
    description="KI-gestützte Plattform zur automatischen Generierung von Prüfungsaufgaben für OpenBook-Prüfungen mit Document ChatBot",
    version="0.2.0",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
    redirect_slashes=False,  # Prevent 307 redirects to HTTP behind proxy
)

# Observability Context Middleware (TF-865)
from middleware.observability_context import ObservabilityContextMiddleware  # noqa: E402

app.add_middleware(ObservabilityContextMiddleware)

# Request tracing (TF-865): instruments the now-fully-constructed app for
# request spans. No-op if OTEL_EXPORTER_ENDPOINT/SPECULA_TEAM_API_KEY are unset.
from config.observability import instrument_app  # noqa: E402

instrument_app(app)

# Impersonation Context Middleware (TF-741) - resets the request-scoped
# impersonation ContextVar so it can never leak between requests.
from middleware.impersonation_context import ImpersonationContextMiddleware  # noqa: E402

app.add_middleware(ImpersonationContextMiddleware)

# Rate Limiting middleware
rate_limit_enabled = os.getenv("RATE_LIMIT_ENABLED", "true").lower() == "true"
requests_per_minute = int(os.getenv("RATE_LIMIT_PER_MINUTE", "60"))
requests_per_hour = int(os.getenv("RATE_LIMIT_PER_HOUR", "1000"))

app.add_middleware(
    RateLimitMiddleware,
    requests_per_minute=requests_per_minute,
    requests_per_hour=requests_per_hour,
    enabled=rate_limit_enabled,
)

# i18n Middleware - resolves locale from Accept-Language header
from middleware.i18n_middleware import I18nMiddleware  # noqa: E402

app.add_middleware(I18nMiddleware)

# GZip compression for larger responses (evaluations, document lists).
# Added before CORS so CORS stays the outermost layer (see below).
# minimum_size=1000: small responses stay uncompressed (no overhead).
app.add_middleware(GZipMiddleware, minimum_size=1000)

# CORS middleware - must be added LAST so it becomes the outermost layer.
# In Starlette, add_middleware() prepends — last added = outermost.
# This ensures CORS headers are present on ALL responses, including 429s
# from RateLimitMiddleware, preventing net::ERR_FAILED in the browser.
cors_origins_str = os.getenv(
    "CORS_ORIGINS", "http://localhost:3000,http://localhost:8000"
)
cors_origins = [origin.strip() for origin in cors_origins_str.split(",")]

# If "*" is among the origins, set allow_credentials to False
# (CORS conflict: allow_credentials=True and allow_origins="*" are not compatible)
allow_credentials = "*" not in cors_origins

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[
        "Content-Disposition",
        "X-Export-Skipped-Positions",
        "X-Portfolio-Export-Excluded",
    ],
)


# ---------------------------------------------------------------------------
# Error envelope (TF-773)
#
# These three handlers are the only place the wire format for errors is
# decided. They are deliberately *additive*: an endpoint that has not been
# migrated yet produces byte-identical output to FastAPI's defaults, so the
# migration can proceed module by module without a flag day. See
# docs/adr/0005-backend-fehlercodes-als-geschwisterfeld.md and errors.py.
# ---------------------------------------------------------------------------
from fastapi.encoders import jsonable_encoder  # noqa: E402
from fastapi.exceptions import RequestValidationError  # noqa: E402
from fastapi.responses import JSONResponse, Response  # noqa: E402
from starlette.exceptions import HTTPException as StarletteHTTPException  # noqa: E402

from errors import AppHTTPException  # noqa: E402
from services.translation_service import DEFAULT_LOCALE, t  # noqa: E402


def _request_locale(request: Request) -> str:
    """Locale for framework-level handlers.

    ``request.state.locale`` is set by I18nMiddleware, but the 500 handler runs
    in ServerErrorMiddleware — *outside* the user middleware stack — where the
    attribute may not exist. getattr keeps that path from raising a second
    exception while handling the first.
    """
    return getattr(request.state, "locale", DEFAULT_LOCALE)


@app.exception_handler(StarletteHTTPException)
async def app_http_exception_handler(request: Request, exc: StarletteHTTPException):
    """Serialise HTTPException, adding ``error_code`` when one is present.

    Registered for Starlette's class so it also covers router-raised 404s and
    every plain ``fastapi.HTTPException`` still in the codebase. The 204/304
    branch mirrors Starlette's default handler — those statuses must not carry
    a body.
    """
    headers = getattr(exc, "headers", None)
    if exc.status_code in {204, 304}:
        return Response(status_code=exc.status_code, headers=headers)

    body: dict = {"detail": exc.detail}

    error_code = getattr(exc, "error_code", None)
    if error_code is None and isinstance(exc.detail, dict):
        # Pre-existing structured details (auswertung_quotas._http_402) already
        # carry the code one level down, and QuotaBanner.tsx reads it there.
        # Hoisting it to the top level gives new clients the same field as
        # everywhere else without moving it out from under the old one.
        nested = exc.detail.get("error_code")
        if isinstance(nested, str):
            error_code = nested

    if error_code is not None:
        body["error_code"] = error_code

    error_params = getattr(exc, "error_params", None)
    if error_params:
        body["error_params"] = jsonable_encoder(error_params)

    return JSONResponse(body, status_code=exc.status_code, headers=headers)


@app.exception_handler(RequestValidationError)
async def app_validation_exception_handler(
    request: Request, exc: RequestValidationError
):
    """422 from Pydantic. ``detail`` keeps FastAPI's error list unchanged.

    FastAPI produces these itself, so they never pass through ``api_error()``.
    The reserved code gives clients a single branch for "the request body was
    wrong" instead of matching on the status code alone.
    """
    return JSONResponse(
        {
            "detail": jsonable_encoder(exc.errors()),
            "error_code": "validation_error",
        },
        status_code=422,
    )


def install_error_envelope_handlers(sub_app: FastAPI) -> None:
    """Give a mounted sub-application the ``error_code`` envelope (ADR 0006).

    Exception handlers do not cross ``app.mount()``: a mounted FastAPI app has
    its own ExceptionMiddleware and renders an ``AppHTTPException`` with
    Starlette's default handler — ``{"detail": ...}`` only, the code silently
    dropped. The MCP sub-app (``premium/backend/mcp``) is the one mount that
    raises coded errors.

    Only the HTTPException and validation handlers are copied. The 500 handler
    is deliberately not: an uncaught error inside the MCP transport keeps its
    current behaviour rather than changing shape as a side effect of TF-773.
    """
    sub_app.add_exception_handler(StarletteHTTPException, app_http_exception_handler)
    sub_app.add_exception_handler(
        RequestValidationError, app_validation_exception_handler
    )


@app.exception_handler(Exception)
async def app_unhandled_exception_handler(request: Request, exc: Exception):
    """Last resort: an uncaught exception must not leak a stack trace.

    The explicit ``logger.error`` call below is the actual reporting path
    (TF-865): ``config/observability.py``'s ``SpeculaLogHandler`` forwards
    ERROR+ records to Specula regardless of whatever OTel's
    ``FastAPIInstrumentor`` (``instrument_app()``) does with this exception at
    the span level -- registering this handler does not cost reporting. It
    also keeps the trace in the container logs, which is where it is looked
    for locally.

    The tagged record reaches Telegram. For a failed LLM call it names only the
    cause, and the trace, which quotes the provider's error, goes into a second,
    untagged record (EXAMCRAFT-428). An outage that
    the LLM transport has already reported is logged only.
    """
    from services.llm_alerts import claim_alert, describe_exception

    extra = {
        "specula_signal_type": "unhandled_exception",
        "specula_origin": "backend",
    }
    llm_error = describe_exception(exc)
    if llm_error:
        logger.error("Trace of the following LLM error", exc_info=exc)
        if not await asyncio.to_thread(claim_alert, "unhandled", exc):
            del extra["specula_signal_type"]
    logger.error(
        "Unhandled exception on %s %s%s",
        request.method,
        request.url.path,
        f": {llm_error}" if llm_error else "",
        exc_info=None if llm_error else exc,
        extra=extra,
    )
    return JSONResponse(
        {
            "detail": t("internal_error", _request_locale(request)),
            "error_code": "internal_error",
        },
        status_code=500,
    )


# Re-exported so endpoint modules can `from main import AppHTTPException` in a
# pinch; the canonical import is `from errors import api_error`.
__all__ = ["app", "AppHTTPException"]


# Pydantic models
class ExamRequest(BaseModel):
    topic: str
    difficulty: str = "medium"  # easy, medium, hard
    question_count: int = 5
    question_types: List[str] = ["single_choice", "open_ended"]
    language: str = "de"
    tag_ids: Optional[List[int]] = None  # TF-320 Iter2: tags for generated questions


class Question(BaseModel):
    id: str
    type: str
    question: str
    options: Optional[List[str]] = None
    correct_answer: Optional[str] = None
    explanation: Optional[str] = None
    difficulty: str
    topic: str


class ExamResponse(BaseModel):
    exam_id: str
    topic: str
    questions: List[Question]
    created_at: str
    metadata: dict


# Health check endpoint
@app.get("/")
async def root():
    """Root endpoint - Health check"""
    return {
        "message": "ExamCraft AI API",
        "status": "running",
        "docs": "/docs",
    }


@app.get("/health")
async def health_check():
    """Public liveness check: no version, no dependency details (EXAMCRAFT-8)."""
    return {"status": "ok"}


def require_health_token(
    x_health_token: Optional[str] = Header(default=None),
) -> None:
    """Guard the detailed health endpoint with a shared secret (EXAMCRAFT-8).

    Fail-closed: without ``HEALTH_CHECK_TOKEN`` the endpoint stays shut. All
    rejections look the same, so a caller cannot tell whether a token is set.
    """
    expected = os.getenv("HEALTH_CHECK_TOKEN")
    # .encode(): compare_digest rejects non-ASCII str with a TypeError.
    if (
        not expected
        or not x_health_token
        or not compare_digest(x_health_token.encode(), expected.encode())
    ):
        raise HTTPException(status_code=404, detail="Not found")


@app.get("/api/v1/health", dependencies=[Depends(require_health_token)])
async def api_health_check():
    """Detailed health check endpoint for production monitoring"""
    from services.vector_service_factory import vector_service
    from services.redis_service import RedisService
    from database import engine

    health_status = {
        "status": "healthy",
        "version": os.getenv("APP_VERSION", "unknown"),
        "environment": os.getenv("ENVIRONMENT", "development"),
        "services": {},
    }

    # Check Database
    try:
        from sqlalchemy import text

        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        health_status["services"]["database"] = "connected"
    except Exception as e:
        logger.error(f"Database health check failed: {e}")
        health_status["services"]["database"] = "error"
        health_status["status"] = "degraded"

    # Check Redis
    try:
        # The client of the rate limit, with its timeout, off the event loop.
        await asyncio.to_thread(RedisService.get_ratelimit_client().ping)
        health_status["services"]["redis"] = "connected"
    except Exception as e:
        logger.error(f"Redis health check failed: {e}")
        health_status["services"]["redis"] = "error"
        health_status["status"] = "degraded"

    # Check Vector Database
    try:
        # get_collection_stats() is not async, returns a dict
        stats = vector_service.get_collection_stats()
        if stats and isinstance(stats, dict):
            health_status["services"]["vector_db"] = "connected"
            health_status["services"]["vector_db_type"] = os.getenv(
                "VECTOR_SERVICE_TYPE", "qdrant"
            )
        else:
            health_status["services"]["vector_db"] = "available"
    except Exception as e:
        logger.error(f"Vector DB health check failed: {e}")
        health_status["services"]["vector_db"] = "error"
        health_status["status"] = "degraded"

    # Check Claude API (TF-440: the gateway is the sole source of model routing)
    from services import llm_gateway

    health_status["services"]["claude_api"] = (
        "configured" if llm_gateway.gateway_enabled() else "not_configured"
    )

    # Gateway key scope (TF-999): result of the startup check. Only missing
    # aliases or a rejected key degrade; an unreachable gateway stays neutral.
    key_scope = llm_gateway.last_key_alias_scope()
    health_status["services"]["llm_gateway_key_scope"] = key_scope
    if key_scope["status"] in ("missing_aliases", "key_rejected"):
        health_status["status"] = "degraded"

    # Zitadel service user for GDPR deletion (EXAMCRAFT-134). Outside
    # production an unset config is normal. In production a broken config
    # degrades; a transient IdP outage ("unreachable") stays neutral.
    from services.zitadel_user_service import check_zitadel_user_delete_config

    zitadel_status = await asyncio.to_thread(
        check_zitadel_user_delete_config, use_cache=True
    )
    health_status["services"]["zitadel_user_delete"] = zitadel_status
    if zitadel_status not in ("ok", "unreachable") and (
        os.getenv("ENVIRONMENT") == "production"
    ):
        health_status["status"] = "degraded"

    # Check Document Processor
    processor_type = os.getenv("DOCUMENT_PROCESSOR_TYPE", "auto")
    try:
        from services.document_processors.processor_factory import document_processor

        processor_class = document_processor.__class__.__name__
        health_status["services"]["document_processor"] = {
            "configured": processor_type,
            "active": processor_class,
        }
    except Exception as e:
        logger.error(f"Document processor health check failed: {e}")
        health_status["services"]["document_processor"] = {
            "configured": processor_type,
            "active": "error",
        }
        health_status["status"] = "degraded"

    return health_status


def require_development() -> None:
    """Hide development-only endpoints everywhere else (EXAMCRAFT-8).

    Fail-closed: they need no login, so an unset ``ENVIRONMENT`` must not
    open them. The compose files set it to ``development`` explicitly.
    """
    if os.getenv("ENVIRONMENT") != "development":
        raise HTTPException(status_code=404, detail="Not found")


@app.get("/api/v1/claude/usage", dependencies=[Depends(require_development)])
async def get_claude_usage():
    """Get Claude API usage statistics (development only)"""
    claude_service = get_claude_service()
    return claude_service.get_usage_stats()


@app.get("/api/v1/claude/health", dependencies=[Depends(require_development)])
async def get_claude_health():
    """Get Claude API health status (development only)"""
    from services import llm_gateway

    claude_service = get_claude_service()
    stats = claude_service.get_usage_stats()
    return {
        "status": "healthy" if not stats["demo_mode"] else "demo_mode",
        "service": "Claude API",
        "demo_mode": stats["demo_mode"],
        # TF-440: no direct provider key in the app anymore — the gateway
        # holds the credentials; here only whether it's configured matters.
        "gateway_configured": llm_gateway.gateway_enabled(),
        "model": claude_service.model,
        "usage": stats,
    }


# Demo endpoints for Workshop (development only)
@app.post(
    "/api/v1/generate-exam",
    response_model=ExamResponse,
    dependencies=[Depends(require_development)],
)
async def generate_exam(request: ExamRequest):
    """
    Generate an exam with AI-powered questions using Claude API
    Falls back to demo questions if Claude API is not available
    (development only - disabled in production)
    """
    try:
        # Use Claude service to generate questions
        claude_service = get_claude_service()
        question_data = await claude_service.generate_questions(
            topic=request.topic,
            difficulty=request.difficulty,
            question_count=request.question_count,
            question_types=request.question_types,
            language=request.language,
        )

        # Convert to Question objects
        questions = []
        for i, q_data in enumerate(question_data):
            question = Question(
                id=q_data.get("id", f"q{i + 1}"),
                type=q_data.get("type", "single_choice"),
                question=q_data.get("question", ""),
                options=q_data.get("options"),
                correct_answer=q_data.get("correct_answer"),
                explanation=q_data.get("explanation"),
                difficulty=q_data.get("difficulty", request.difficulty),
                topic=q_data.get("topic", request.topic),
            )
            questions.append(question)

        exam_response = ExamResponse(
            exam_id=f"exam_{hash(request.topic + str(request.question_count))}",
            topic=request.topic,
            questions=questions,
            created_at="2025-09-22T12:53:00Z",
            metadata={
                "difficulty": request.difficulty,
                "question_count": len(questions),
                "language": request.language,
                "generated_by": "ExamCraft AI with Claude"
                if not get_claude_service().demo_mode
                else "ExamCraft AI Demo",
            },
        )

        return exam_response

    except Exception as e:
        logger.error("Exam generation failed", exc_info=True)
        raise HTTPException(status_code=500, detail="Error generating exam") from e


class GenerateQuestionsRequest(BaseModel):
    topic: str
    num_questions: int = Field(default=5, ge=1, le=20)
    difficulty: str = "medium"
    document_ids: Optional[List[int]] = None
    tag_ids: Optional[List[int]] = None  # TF-320 Iter2


@app.post("/api/v1/questions/generate")
async def generate_questions_endpoint(
    request: GenerateQuestionsRequest,
    http_request: Request,
    current_user: User = Depends(require_permission("create_questions")),
    db: Session = Depends(get_db),
):
    """Generate questions and optionally assign tags (TF-320 Iter2).

    **Required Permission:** `create_questions`. The batch counts against the
    monthly question limit of the institution.
    """
    from errors import api_error
    from models.question_review import ReviewStatus
    from models.tag import Tag, QuestionTag as _QuestionTag
    from services.question_version_service import create_question
    from services.translation_service import get_request_locale
    from services.question_quota import count_questions, open_lease, release_lease
    from utils.resource_visibility import shared_tag_condition
    from utils.thread_completion import run_to_completion

    # Same checks as POST /api/v1/rag/generate-exam, before the LLM call.
    locale = get_request_locale(http_request, current_user)
    if not current_user.institution:
        raise api_error(403, "rag_no_institution", locale)
    # Read before the commit below expires the objects: no transaction may stay
    # open during the LLM call.
    user_id, institution_id = current_user.id, current_user.institution_id
    # In a thread: it may wait for another request of the institution.
    lease = await run_to_completion(
        open_lease,
        db,
        current_user.institution,
        request.num_questions,
        user=current_user,
        request=http_request,
        locale=locale,
        undo=lambda opened: release_lease(db, opened, institution_id),
    )

    def save(question_data) -> List[int]:
        review_ids = []
        # The model may return more questions than requested.
        for q_data in question_data[: request.num_questions]:
            # EXAMCRAFT-217: content goes into version 1 only.
            review = create_question(
                db,
                content=dict(
                    question_text=q_data.get("question", ""),
                    question_type=q_data.get("type", "open_ended"),
                    options=q_data.get("options"),
                    correct_answer=q_data.get("correct_answer"),
                    explanation=q_data.get("explanation"),
                    difficulty=q_data.get("difficulty", request.difficulty),
                    topic=q_data.get("topic", request.topic),
                    language="de",
                ),
                review_status=ReviewStatus.PENDING.value,
                institution_id=institution_id,
                created_by=user_id,
            )
            review_ids.append(review.id)

        if request.tag_ids and review_ids:
            valid_tags = (
                db.query(Tag)
                .filter(
                    Tag.id.in_(request.tag_ids),
                    Tag.is_archived == False,  # noqa: E712
                    shared_tag_condition(institution_id),
                )
                .all()
            )
            for rid in review_ids:
                for tag in valid_tags:
                    db.add(_QuestionTag(question_id=rid, tag_id=tag.id))

        db.flush()
        count_questions(db, institution_id, len(review_ids), lease=lease)
        db.commit()
        return review_ids

    try:
        try:
            question_data = await get_claude_service().generate_questions(
                topic=request.topic,
                difficulty=request.difficulty,
                question_count=request.num_questions,
                question_types=["single_choice", "open_ended"],
                language="de",
            )
        except Exception as e:
            logger.error(
                "Question generation failed: user=%s, institution=%s",
                user_id,
                institution_id,
                exc_info=True,
            )
            raise api_error(500, "rag_generation_failed", locale) from e
        review_ids = await run_to_completion(save, question_data)
    except BaseException:  # also a cancelled request
        release_lease(db, lease, institution_id)
        raise
    return {"task_id": None, "question_ids": review_ids, "count": len(review_ids)}


@app.get("/api/v1/topics")
async def get_available_topics():
    """Get list of available topics for exam generation"""
    return {
        "topics": [
            "Python Programmierung",
            "Datenstrukturen und Algorithmen",
            "Webentwicklung",
            "Datenbanken",
            "Machine Learning",
            "Softwarearchitektur",
            "Projektmanagement",
            "Cybersecurity",
        ]
    }


@app.get("/api/v1/exam/{exam_id}")
async def get_exam(exam_id: str):
    """Retrieve a specific exam by ID"""
    # Demo implementation
    if exam_id == "demo_exam_001":
        return {
            "exam_id": exam_id,
            "status": "completed",
            "topic": "Demo Topic",
            "created_at": "2025-09-22T12:53:00Z",
        }
    else:
        raise HTTPException(status_code=404, detail="Exam not found")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
