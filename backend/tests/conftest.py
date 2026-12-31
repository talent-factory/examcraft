"""
Pytest configuration and fixtures for ExamCraft AI tests
"""

import pytest
import sys
import tempfile
import os

# Disable rate limiting for tests before importing the app
os.environ["RATE_LIMIT_ENABLED"] = "false"

# Tests never send real emails, even if the shell or .env carries a key.
os.environ["SUBSCRIBEFLOW_EMAILS_API_KEY"] = ""
os.environ["SUBSCRIBEFLOW_API_KEY"] = ""

# EXAMCRAFT-244: per-xdist-worker DB URLs. Must come before ``database`` is
# imported (see tests/_xdist_env.py); a no-op without xdist.
from tests._xdist_env import USER_ID_OFFSET, WORKER  # noqa: E402
from tests.db_isolation import committing_session, isolated_session  # noqa: E402,F401

# Disable the Claude model startup validation (TF-438) so neither the FastAPI
# lifespan nor the celeryd_init signal makes a real Models-API call during tests.
os.environ["CLAUDE_SKIP_MODEL_VALIDATION"] = "true"

# Pydantic v2 builds nested TypeAdapters recursively when FastAPI rebuilds the
# OpenAPI schema during TestClient lifespan startup. With deeply nested models
# (RAGExamRequestModel and friends) the default 1000-deep limit can be hit
# during the per-test TestClient context entry, surfacing as a RecursionError
# at fixture setup time. Lifting the cap here is cheap, safe (CPython enforces
# its own native-stack limit independently), and resolves the flake without
# touching production schema build paths.
# TF-400: the competency-frameworks router (FrameworkOut/CompetencyOut) plus the
# framework_id/competencies fields added to RAGExamRequestModel grew the schema
# graph past the previous 3000 cap, so the full-suite build now needs more
# headroom. There is no reference cycle (FrameworkOut → List[CompetencyOut] is
# one-directional); the depth is bounded, so a larger fixed cap is sufficient.
# TF-608: the TF-638..651 resource-visibility epic (org units, exam/question/
# competency/prompt visibility routers + schemas) grew the graph past 5000 —
# a fresh `TestClient(app)` entry in tests/test_task_result.py (new in this
# PR, alphabetically early enough to be first to trip it) hit RecursionError
# in CI. Same cause as before, same fix: more headroom, no code change.
# TF-902: 8000 was exhausted again — reproduces only with `--cov=.` (the CI/
# pytest.ini default) *and* a large-enough prior slice of the full suite in
# the same session, never in isolation. Coverage.py's tracer adds Python-level
# frame overhead to every call, and by the time `test_task_result.py`'s first
# fresh `TestClient(app)` rebuilds the (further grown) OpenAPI schema, that
# overhead is what tips 8000 over — not a new reference cycle. Same fix, more
# headroom again.
if sys.getrecursionlimit() < 15000:
    sys.setrecursionlimit(15000)

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker
from fastapi.testclient import TestClient

from database import Base, _normalize_db_url, get_db
from main import app
from models.exam import ExamQuestion

# The app start registers ``api.v1.help`` and its siblings in ``sys.modules``
# without importing their package. ``import api.v1.help as x`` then fails, unless
# another test file in the same process imported ``api.v1`` first
# (EXAMCRAFT-443: which files share a process depends on how CI splits them).
import api.v1  # noqa: E402,F401

# Ensure all models are registered with Base before create_all() is called.
# Models that use lazy imports in services/api must be explicitly imported here.
import models.auth  # noqa: F401
import models.document  # noqa: F401
import models.question_review  # noqa: F401
import models.rbac  # noqa: F401
import models.email_event  # noqa: F401
import models.help  # noqa: F401
import models.feedback_cluster  # noqa: F401
import models.question_generation_job  # noqa: F401
import models.tag  # noqa: F401
import models.tag_merge_log  # noqa: F401
import models.competency  # noqa: F401
import models.org_unit  # noqa: F401

# Test Database Configuration
# CI sets DATABASE_URL with localhost; Docker uses 'postgres' as host
POSTGRES_HOST = os.getenv(
    "POSTGRES_HOST", "localhost"
)  # Docker: postgres, CI/local: localhost
POSTGRES_PASSWORD = os.getenv(
    "POSTGRES_PASSWORD", "examcraft_dev"
)  # Match docker-compose.yml
_default_db_url = (
    f"postgresql://examcraft:{POSTGRES_PASSWORD}@{POSTGRES_HOST}:5432/examcraft_test"
)
# Allow override via TEST_DATABASE_URL or derive from DATABASE_URL
_base_url = os.getenv("DATABASE_URL", "")
if _base_url and not os.getenv("TEST_DATABASE_URL"):
    # Derive test DB URL from DATABASE_URL by replacing the database name
    _test_db_url = _base_url.rsplit("/", 1)[0] + "/examcraft_test"
else:
    _test_db_url = _default_db_url
# TF-938: normalize so the psycopg2 driver is explicit regardless of
# SQLAlchemy's implicit-default resolution for scheme-less postgresql:// URLs
# — admin_url below is derived from this, so it inherits the fix too.
TEST_DATABASE_URL = _normalize_db_url(os.getenv("TEST_DATABASE_URL", _test_db_url))


# Test Database Setup
@pytest.fixture(scope="session")
def test_engine():
    """
    Create test database engine with PostgreSQL

    Uses a separate test database to protect production data.
    The database is recreated before every test run.
    """
    # Create engine for the postgres database (to create/drop the test DB)
    _test_url = make_url(TEST_DATABASE_URL)
    admin_url = _test_url.set(database="postgres")
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")

    # Extract test DB name
    test_db_name = _test_url.database

    # Drop test DB if present and recreate it
    with admin_engine.connect() as conn:
        # Terminate all connections to the test DB
        conn.execute(
            text(f"""
            SELECT pg_terminate_backend(pg_stat_activity.pid)
            FROM pg_stat_activity
            WHERE pg_stat_activity.datname = '{test_db_name}'
            AND pid <> pg_backend_pid()
        """)
        )

        # Drop test DB
        conn.execute(text(f"DROP DATABASE IF EXISTS {test_db_name}"))

        # Create test DB
        conn.execute(text(f"CREATE DATABASE {test_db_name}"))

    admin_engine.dispose()

    # Create engine for the test DB
    engine = create_engine(TEST_DATABASE_URL)

    # Create all tables
    Base.metadata.create_all(bind=engine)

    if USER_ID_OFFSET:
        # Redis is shared between xdist workers and keys such as
        # ``help_message_rate:{user_id}`` derive from the user id; every worker DB
        # would count from 1. Disjoint id ranges keep the workers apart.
        with engine.begin() as conn:
            conn.execute(
                text(
                    "SELECT setval(pg_get_serial_sequence('users', 'id'), :start, false)"
                ),
                {"start": USER_ID_OFFSET + 1},
            )

    yield engine

    # Cleanup: drop test DB after all tests
    engine.dispose()

    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin_engine.connect() as conn:
        conn.execute(
            text(f"""
            SELECT pg_terminate_backend(pg_stat_activity.pid)
            FROM pg_stat_activity
            WHERE pg_stat_activity.datname = '{test_db_name}'
            AND pid <> pg_backend_pid()
        """)
        )
        conn.execute(text(f"DROP DATABASE IF EXISTS {test_db_name}"))
    admin_engine.dispose()


@pytest.fixture(scope="session", autouse=True)
def _worker_database(request):
    """Create the per-worker database up front (xdist only).

    Tests that boot the app without requesting ``test_engine`` (lifespan
    migrations via ``with TestClient(app)``) connect to ``DATABASE_URL``. In a
    single process an earlier test has already created that database; with
    xdist the worker's first test may be such a test, so create it eagerly.
    """
    if WORKER:
        request.getfixturevalue("test_engine")


# EXAMCRAFT-206: ``exam_questions.question_version_id`` is NOT NULL. Fixtures
# that build positions by hand (``ExamQuestion(exam_id=..., question_id=...)``)
# get the question's current approved (else latest) version pinned on insert,
# like the API write paths do. Tests that assert the constraint itself opt out
# with the ``no_autopin_version`` fixture.
_AUTOPIN_DISABLED = {"value": False}


@event.listens_for(ExamQuestion, "before_insert")
def _autopin_question_version(mapper, connection, target):
    if _AUTOPIN_DISABLED["value"] or target.question_version_id is not None:
        return
    from models.question_review import QuestionReview
    from services import question_version_service as qvs

    with Session(bind=connection) as helper:
        question = helper.get(QuestionReview, target.question_id)
        if question is None:
            return
        version = qvs.get_current_approved_version(question) or max(
            question.versions, key=lambda v: v.version_number
        )
        target.question_version_id = version.id
        helper.commit()


@pytest.fixture
def no_autopin_version():
    """Disable the automatic version pin so the NOT NULL constraint is visible."""
    _AUTOPIN_DISABLED["value"] = True
    yield
    _AUTOPIN_DISABLED["value"] = False


@pytest.fixture(scope="function")
def test_db(test_engine):
    """
    Create test database session with savepoint isolation.

    Each test runs inside an outer transaction that is rolled back after the
    test. So that production code such as ``audit_service.log_action``,
    which internally calls ``session.commit()``, doesn't leak between
    tests, this uses the official SQLAlchemy "Joined Session for External
    Transaction" pattern (see
    https://docs.sqlalchemy.org/en/20/orm/session_transaction.html
    #joining-a-session-into-an-external-transaction-such-as-for-test-suites):

    - The session is created with ``join_transaction_mode="create_savepoint"``
      — every commit within the test only affects the savepoint, not the
      outer transaction.
    - At the end of the test, the outer transaction rolls back and discards
      everything written during the test.

    Effect: ``session.commit()`` in production code is visible within the
    test but doesn't leak across the test boundary. The previous SAWarning
    "transaction already deassociated from connection" disappears.
    """
    connection = test_engine.connect()
    transaction = connection.begin()

    TestingSessionLocal = sessionmaker(
        autocommit=False,
        autoflush=False,
        bind=connection,
        join_transaction_mode="create_savepoint",
    )
    session = TestingSessionLocal()

    yield session

    session.close()
    if transaction.is_active:
        transaction.rollback()
    connection.close()


_ORIGINAL_LIFESPAN_CONTEXT = app.router.lifespan_context


@pytest.fixture(autouse=True)
def _reset_lifespan_context():
    """Undo the lifespan wrapping that every ``with TestClient(app)`` leaves.

    ``main.lifespan`` calls ``app.include_router`` for ~44 routers on every
    startup, and FastAPI's ``include_router`` wraps ``app.router.
    lifespan_context`` in one more ``merged_lifespan`` layer each time. In a
    long session the nesting grows by ~44 per TestClient entry until the
    next entry dies with RecursionError (TF-1056: ~4997 layers deep in
    test_task_result.py) — the actual mechanism behind the TF-902 bumps of
    the recursion limit above. No included router defines its own lifespan,
    so restoring the original context loses nothing.
    """
    yield
    app.router.lifespan_context = _ORIGINAL_LIFESPAN_CONTEXT


@pytest.fixture(autouse=True)
def _reset_dependency_overrides():
    """Clear FastAPI dependency overrides after each test.

    Several test modules (test_moodle_connections_api, test_submissions_api,
    test_subscription_quotas, test_student_classes_api, test_review_queue_api,
    test_rbac_submissions, test_question_id_roundtrip, test_cross_exam_statistics)
    set ``app.dependency_overrides[get_current_user]`` etc. via ad-hoc
    helpers without cleaning up. The next test then inherits a stale User
    bound to a closed Session — accessing relationships on it raises
    ``DetachedInstanceError`` (e.g. ``current_user.roles`` in /api/auth/me).

    This autouse teardown guarantees a clean slate per test regardless of
    which helper a test uses to install overrides.
    """
    yield
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _no_real_vector_deletion(monkeypatch):
    """Deleting a document in a test never reaches a running Qdrant.

    ``just`` loads ``.env`` and the default address is ``localhost:6333``, so
    the ids of the scratch database would delete points of a local dev stack.
    Tests that need a vector service patch it themselves.
    """
    from services.vector_service_factory import VectorServicePlaceholder

    monkeypatch.delenv("DEPLOYMENT_MODE", raising=False)
    monkeypatch.setattr(
        "services.gdpr_deletion_service.get_vector_service",
        lambda: VectorServicePlaceholder(),
    )


@pytest.fixture(scope="function")
def client():
    """FastAPI Test Client"""
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(scope="function")
def temp_upload_dir():
    """Temporary upload directory for tests"""
    with tempfile.TemporaryDirectory() as temp_dir:
        yield temp_dir


@pytest.fixture(scope="function")
def sample_text_file():
    """Create a temporary test text file"""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
        f.write("Dies ist ein Test-Dokument für Unit Tests.\n")
        f.write("Es enthält mehrere Zeilen Text.\n")
        f.write("Perfekt für Testing-Zwecke.")
        temp_path = f.name

    yield temp_path

    # Cleanup
    if os.path.exists(temp_path):
        os.remove(temp_path)


@pytest.fixture(scope="function")
def sample_pdf_content():
    """Mock PDF content for tests"""
    return b"%PDF-1.4\n1 0 obj\n<<\n/Type /Catalog\n/Pages 2 0 R\n>>\nendobj\n"


@pytest.fixture(scope="function")
def mock_upload_file():
    """Mock UploadFile for tests"""
    from io import BytesIO
    from fastapi import UploadFile

    content = b"Test file content for upload testing"
    file_obj = BytesIO(content)

    upload_file = UploadFile(
        filename="test_document.txt", file=file_obj, size=len(content)
    )

    return upload_file


@pytest.fixture(scope="function")
def test_institution(test_db):
    """Create test institution for subscription limit tests"""
    from models.auth import Institution

    institution = Institution(
        id=1,
        name="Test University",
        slug="test-university",  # Required field
        subscription_tier="professional",
        max_users=10,
        max_documents=100,
        max_questions_per_month=1000,
    )
    test_db.add(institution)
    test_db.commit()
    test_db.refresh(institution)

    return institution


# === Help Widget Shared Fixtures (TF-308) ===


def _make_mock_user(is_admin: bool = False):
    """Create a mock user for help API tests."""
    from unittest.mock import MagicMock

    user = MagicMock()
    user.id = 999
    user.email = "testuser@example.com"
    user.first_name = "Test"
    user.last_name = "User"
    user.is_active = True
    user.is_superuser = is_admin
    user.institution = None
    role = MagicMock()
    role.name = "admin" if is_admin else "teacher"
    user.roles = [role]
    return user


@pytest.fixture(scope="function")
def help_db(test_engine):
    """DB session for help tests with seeded Institution + User for FK constraints.

    Runs inside an outer transaction that is rolled back (``isolated_session``),
    so Institution(id=998) and User(id=999) never reach other tests, which
    would otherwise pick them up via ``Institution.first()`` (EXAMCRAFT-282).
    """
    from models.auth import Institution, User

    with isolated_session(test_engine) as db:
        # Institution is required by User.institution_id NOT NULL
        db.merge(
            Institution(
                id=998,
                name="Help Test University",
                slug="help-test-university",
                subscription_tier="free",
                max_users=10,
                max_documents=50,
                max_questions_per_month=100,
            )
        )
        db.flush()

        # User id=999 matches mock_user.id
        db.merge(
            User(
                id=999,
                email="testuser@example.com",
                first_name="Test",
                last_name="User",
                institution_id=998,
                status="active",
            )
        )
        db.commit()
        yield db


@pytest.fixture(scope="function")
def help_client(help_db):
    """TestClient with teacher user override."""
    from main import app
    from utils.auth_utils import get_current_user, get_current_active_user
    from database import get_db
    import api.v1.help as help_module
    from fastapi.testclient import TestClient

    app.include_router(help_module.router)

    mock_user = _make_mock_user(is_admin=False)

    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.dependency_overrides[get_current_active_user] = lambda: mock_user
    app.dependency_overrides[get_db] = lambda: help_db

    client = TestClient(app, raise_server_exceptions=True)
    yield client
    app.dependency_overrides.clear()


@pytest.fixture(scope="function")
def admin_client(help_db):
    """TestClient with admin user override."""
    from main import app
    from utils.auth_utils import get_current_user, get_current_active_user
    from database import get_db
    import api.v1.help as help_module
    from fastapi.testclient import TestClient

    app.include_router(help_module.router)

    mock_user = _make_mock_user(is_admin=True)

    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.dependency_overrides[get_current_active_user] = lambda: mock_user
    app.dependency_overrides[get_db] = lambda: help_db

    client = TestClient(app, raise_server_exceptions=True)
    yield client
    app.dependency_overrides.clear()


def login_headers(test_client, email: str, password: str | None = None) -> dict:
    """Return a ``Cookie`` header dict that logs in as ``email`` (EXAMCRAFT-125).

    The real login runs through Zitadel (OIDC), which tests cannot drive, so
    this creates the server-side session directly, exactly like the OIDC
    callback does. ``password`` is accepted only so existing call sites keep
    working; it is ignored.

    Shared by test files that exercise real HTTP auth (as opposed to
    dependency-override mock users). The DB session is taken from the
    ``get_db`` override of the test client.
    """
    from database import get_db
    from models.auth import User
    from services import session_service

    override = app.dependency_overrides[get_db]
    gen = override()
    db = next(gen)
    user = db.query(User).filter(User.email == email).one()
    token, _row = session_service.create_session(db, user.id)
    return {"Cookie": f"{session_service.SESSION_COOKIE_NAME}={token}"}


# ---------------------------------------------------------------------------
# Review-workflow API fixtures (EXAMCRAFT-189/201); helpers: review_workflow_support
# ---------------------------------------------------------------------------


@pytest.fixture()
def wf_db(request, test_engine):
    # ``real_commit`` tests need a second connection to see the data
    opener = (
        committing_session
        if request.node.get_closest_marker("real_commit")
        else isolated_session
    )
    with opener(test_engine) as session:
        yield session


@pytest.fixture()
def wf_client(wf_db: Session):
    import api.exams as exams_module
    import api.question_review as qr_module

    app.include_router(qr_module.router)
    app.include_router(exams_module.router)

    def override_get_db():
        yield wf_db

    app.dependency_overrides[get_db] = override_get_db
    yield TestClient(app, raise_server_exceptions=True)
    app.dependency_overrides.clear()


@pytest.fixture()
def wf_world(wf_db):
    """Institution with an author and a reviewer who hold edit and review rights."""
    from tests.review_workflow_support import (
        EDIT,
        REVIEW,
        make_institution,
        make_user,
    )

    inst = make_institution(wf_db)
    author = make_user(wf_db, inst.id, [EDIT, REVIEW])
    reviewer = make_user(wf_db, inst.id, [EDIT, REVIEW])
    wf_db.commit()
    return inst, author, reviewer
