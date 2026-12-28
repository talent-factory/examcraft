"""
Tests for GET /api/v1/rag/tasks/{task_id}/result (TF-608).

The WebSocket only delivers the generation result to a live connection. If
the page is changed or reloaded while the task finishes, there is no way
back to the result view without this pull endpoint.

Covers:
1. Result is delivered to the owner
2. Error cases (FAILURE/REVOKED) return the error message instead of a result
3. An expired Celery result does not downgrade a finished job back to PENDING
4. Broker outage does not lead to 5xx
5. Ownership: foreign jobs are rejected, superusers get an audit log entry
"""

import logging

import pytest
from unittest.mock import MagicMock, Mock, patch

from fastapi.testclient import TestClient

from main import app
from services.rag_errors import NoContextError
from services.translation_service import t

# main.py still loads the core API modules via
# importlib.spec_from_file_location, but since TF-660 under their canonical
# dotted names, so api/rag_exams.py's `logging.getLogger(__name__)` registers
# as "api.rag_exams". Addressing the logger by name rather than by reaching
# for a module attribute keeps this independent of who imported the module:
# logging.getLogger is a global registry lookup that returns the same
# singleton for a given name.
_job_state_logger = logging.getLogger("services.generation_job_state")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_user():
    user = Mock()
    user.id = 7
    user.email = "tester@example.com"
    user.is_superuser = False
    user.institution_id = 1
    return user


@pytest.fixture
def mock_db():
    return MagicMock()


@pytest.fixture
def auth_client(mock_user, mock_db):
    from utils.auth_utils import get_current_active_user
    from database import get_db

    app.dependency_overrides[get_current_active_user] = lambda: mock_user
    app.dependency_overrides[get_db] = lambda: mock_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _make_job(
    task_id: str = "task-1",
    status: str = "SUCCESS",
    user_id: int = 7,
    question_count: int = 15,
    generated_question_count: int | None = None,
    context_limited: bool = False,
):
    job = Mock()
    job.id = 1
    job.task_id = task_id
    job.status = status
    job.user_id = user_id
    # TF-736: set explicitly — a bare Mock attribute is truthy and not an int.
    job.question_count = question_count
    job.generated_question_count = generated_question_count
    job.context_limited = context_limited
    job.error_code = None
    # QuestionGenerationJob has no institution_id column; without this `del`
    # the mock would invent one, and enforce_resource_access' tenant check
    # would test against a value that doesn't exist in production.
    del job.institution_id
    return job


def _wire_job(mock_db, job):
    mock_db.query.return_value.filter.return_value.first.return_value = job


@pytest.fixture(autouse=True)
def _no_linked_questions():
    """TF-964: for a SUCCESS job whose Celery result is gone, the endpoint
    rebuilds the result from the questions linked to the job. The MagicMock
    DB here can't answer that query; these jobs stand for ones without
    linked questions (from before TF-964), which keep ``result=None``. The
    rebuild itself is tested against real rows in
    ``test_generation_job_result.py``."""
    with patch(
        "services.generation_job_result.build_job_result", return_value=None
    ) as build:
        yield build


EXAM_RESULT = {
    "exam_id": "exam-42",
    "topic": "Heapsort",
    "questions": [{"question_text": "Was ist ein Heap?"}],
    "generation_time": 12.5,
}


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestGetTaskResult:
    def test_returns_result_for_successful_task(self, auth_client, mock_db):
        """The owner gets the full generation result."""
        _wire_job(mock_db, _make_job(status="SUCCESS"))

        with patch("services.generation_job_state.AsyncResult") as mock_ar_cls:
            mock_result = Mock()
            mock_result.state = "SUCCESS"
            mock_result.info = EXAM_RESULT
            mock_ar_cls.return_value = mock_result

            response = auth_client.get("/api/v1/rag/tasks/task-1/result")

        assert response.status_code == 200
        data = response.json()
        assert data["task_id"] == "task-1"
        assert data["status"] == "SUCCESS"
        assert data["result"] == EXAM_RESULT
        assert data["error"] is None
        assert data["error_code"] is None
        # TF-736: a row written before the migration (or one whose outcome
        # write failed) defaults to None/False, not an error — _make_job's
        # defaults stand in for that pre-migration/failed-write row here.
        assert data["generated_question_count"] is None
        assert data["context_limited"] is False

    @pytest.mark.parametrize("state", ["FAILURE", "REVOKED"])
    def test_returns_error_for_failed_task(self, auth_client, mock_db, state):
        """Failed tasks return a safe, generic error message, no result —
        NOT the raw exception message (TF-358). The same mapper as the
        WebSocket recovery path (api/v1/websocket.py) prevents internal
        details/PII from leaking to the client via the Celery exception."""
        _wire_job(mock_db, _make_job(status=state))

        # Module logger method patched instead of caplog/patch("...logger") —
        # unreliable in the full suite (propagation/module-instance quirks,
        # see test_rag_competency_wiring.py for the same pattern).
        with (
            patch("services.generation_job_state.AsyncResult") as mock_ar_cls,
            patch.object(_job_state_logger, "error") as mock_error,
        ):
            mock_result = Mock()
            mock_result.state = state
            mock_result.info = RuntimeError(
                "Claude timeout: connection to internal-db-host:5432 refused"
            )
            mock_ar_cls.return_value = mock_result

            response = auth_client.get("/api/v1/rag/tasks/task-1/result")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == state
        assert data["result"] is None
        # TF-967: the code is what the frontend renders; `error` stays as the
        # German fallback for clients that do not know the code.
        assert data["error_code"] == "rag_task_failed"
        assert data["error_params"] is None
        assert data["error"] == t("rag_task_failed", "de")
        assert "Claude timeout" not in data["error"]
        assert "internal-db-host" not in data["error"]

        # The real error stays visible server-side (alerting), even though
        # the client only sees the generic message.
        mock_error.assert_called_once()
        logged_task_id, logged_kind = mock_error.call_args[0][1:3]
        assert logged_task_id == "task-1"
        assert logged_kind == "unmapped error class"

    @pytest.mark.parametrize("state", ["FAILURE", "REVOKED"])
    def test_returns_mapped_message_for_known_error_code(
        self, auth_client, mock_db, state
    ):
        """A known RAG error code (TF-358, `services.rag_errors`) returns
        the specific, localized message instead of the generic fallback —
        a parity test against the same mapping in the WebSocket recovery path."""
        _wire_job(mock_db, _make_job(status=state))

        with patch("services.generation_job_state.AsyncResult") as mock_ar_cls:
            mock_result = Mock()
            mock_result.state = state
            mock_result.info = NoContextError("no context available for topic")
            mock_ar_cls.return_value = mock_result

            response = auth_client.get("/api/v1/rag/tasks/task-1/result")

        assert response.status_code == 200
        data = response.json()
        assert data["error_code"] == "rag_task_no_context"
        assert data["error"] == t("rag_task_no_context", "de")
        assert "durchsuchbaren" in data["error"]

    def test_expired_celery_result_keeps_db_status(self, auth_client, mock_db):
        """An expired result backend must not downgrade a finished job back
        to PENDING — otherwise the UI would show a long-completed task as
        running again and wait forever for progress."""
        _wire_job(mock_db, _make_job(status="SUCCESS"))

        with patch("services.generation_job_state.AsyncResult") as mock_ar_cls:
            mock_result = Mock()
            mock_result.state = "PENDING"  # Result entry already discarded
            mock_result.info = None
            mock_ar_cls.return_value = mock_result

            response = auth_client.get("/api/v1/rag/tasks/task-1/result")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "SUCCESS"
        assert data["result"] is None

    def test_fresh_result_also_reports_db_outcome(self, auth_client, mock_db):
        """TF-736: the outcome fields are populated for SUCCESS regardless of
        whether the Celery result is still live — not only once it has
        expired. A client reads the same three fields either way (see
        schemas.active_tasks.TaskResultResponse's docstring)."""
        _wire_job(
            mock_db,
            _make_job(
                status="SUCCESS",
                question_count=15,
                generated_question_count=6,
                context_limited=True,
            ),
        )

        with patch("services.generation_job_state.AsyncResult") as mock_ar_cls:
            mock_result = Mock()
            mock_result.state = "SUCCESS"
            mock_result.info = EXAM_RESULT
            mock_ar_cls.return_value = mock_result

            response = auth_client.get("/api/v1/rag/tasks/task-1/result")

        assert response.status_code == 200
        data = response.json()
        assert data["result"] == EXAM_RESULT
        assert data["requested_question_count"] == 15
        assert data["generated_question_count"] == 6
        assert data["context_limited"] is True

    def test_expired_celery_result_falls_back_to_db_outcome(self, auth_client, mock_db):
        """TF-736: once the Celery result has expired, the under-fill is
        still explainable — the counts come from the job row."""
        _wire_job(
            mock_db,
            _make_job(
                status="SUCCESS",
                question_count=15,
                generated_question_count=6,
                context_limited=True,
            ),
        )

        with patch("services.generation_job_state.AsyncResult") as mock_ar_cls:
            mock_result = Mock()
            mock_result.state = "PENDING"  # Result entry already discarded
            mock_result.info = None
            mock_ar_cls.return_value = mock_result

            response = auth_client.get("/api/v1/rag/tasks/task-1/result")

        assert response.status_code == 200
        data = response.json()
        assert data["result"] is None
        assert data["requested_question_count"] == 15
        assert data["generated_question_count"] == 6
        assert data["context_limited"] is True

    def test_db_outcome_is_not_reported_for_failed_task(self, auth_client, mock_db):
        """The counts describe a finished generation; a FAILURE carries none,
        even if the row happened to hold some."""
        _wire_job(
            mock_db,
            _make_job(
                status="FAILURE", generated_question_count=6, context_limited=True
            ),
        )

        with patch(
            "services.generation_job_state.AsyncResult",
            side_effect=Exception("Broker unreachable"),
        ):
            response = auth_client.get("/api/v1/rag/tasks/task-1/result")

        data = response.json()
        assert data["status"] == "FAILURE"
        assert data["requested_question_count"] is None
        assert data["generated_question_count"] is None
        assert data["context_limited"] is False

    def test_broker_failure_does_not_break_endpoint(self, auth_client, mock_db):
        """Broker outage: 200 with DB status instead of 5xx, so the progress
        bar can keep showing the task."""
        _wire_job(mock_db, _make_job(status="SUCCESS"))

        with patch(
            "services.generation_job_state.AsyncResult",
            side_effect=Exception("Broker unreachable"),
        ):
            response = auth_client.get("/api/v1/rag/tasks/task-1/result")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "SUCCESS"
        assert data["result"] is None

    def test_unknown_task_returns_404(self, auth_client, mock_db):
        """Unknown task_id → 404."""
        _wire_job(mock_db, None)

        response = auth_client.get("/api/v1/rag/tasks/does-not-exist/result")

        assert response.status_code == 404

    def test_foreign_job_is_denied(self, auth_client, mock_db):
        """Foreign jobs are rejected (not a superuser)."""
        _wire_job(mock_db, _make_job(user_id=42))

        with patch("services.generation_job_state.AsyncResult"):
            response = auth_client.get("/api/v1/rag/tasks/task-1/result")

        assert response.status_code == 403

    def test_requires_authentication(self):
        unauthenticated_client = TestClient(app)
        response = unauthenticated_client.get("/api/v1/rag/tasks/task-1/result")
        assert response.status_code in (401, 403)


class TestGetTaskResultSuperuser:
    @pytest.fixture
    def super_user(self):
        u = Mock()
        u.id = 99
        u.email = "admin@s.ch"
        u.is_superuser = True
        u.institution_id = 1
        return u

    @pytest.fixture
    def super_client(self, super_user, mock_db):
        from utils.auth_utils import get_current_active_user
        from database import get_db

        app.dependency_overrides[get_current_active_user] = lambda: super_user
        app.dependency_overrides[get_db] = lambda: mock_db
        with TestClient(app) as c:
            yield c
        app.dependency_overrides.clear()

    def test_superuser_access_to_foreign_job_is_audited(self, super_client, mock_db):
        """A superuser may read foreign results — with a GDPR audit trail."""
        _wire_job(mock_db, _make_job(user_id=42))

        with (
            patch("services.generation_job_state.AsyncResult") as mock_ar_cls,
            patch("services.audit_service.AuditService") as mock_audit,
        ):
            mock_result = Mock()
            mock_result.state = "SUCCESS"
            mock_result.info = EXAM_RESULT
            mock_ar_cls.return_value = mock_result

            response = super_client.get("/api/v1/rag/tasks/task-1/result")

        assert response.status_code == 200
        assert response.json()["result"] == EXAM_RESULT
        mock_audit.log_superuser_bypass.assert_called_once()
        kwargs = mock_audit.log_superuser_bypass.call_args.kwargs
        assert kwargs["resource_type"] == "question_generation_job"
        assert kwargs["action"] == "read_result"
        assert kwargs["owner_user_id"] == 42
