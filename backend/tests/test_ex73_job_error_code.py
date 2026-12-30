"""EXAMCRAFT-73: the reason of a failed generation outlives Celery's result.

Against the real test database, with ``InMemoryCelery`` as result backend.
"""

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from api.rag_exams import get_task_result
from models.auth import Institution, User, UserStatus
from models.question_generation_job import QuestionGenerationJob
from services import session_service
from services.generation_job_state import (
    Reconciliation,
    WriteOutcome,
    read_state,
    reconcile_stuck,
    record_terminal,
    sync_phantom,
)
from services.rag_errors import NoContextError
from services.translation_service import t
from tests.generation_job_fakes import InMemoryCelery

NO_CONTEXT = "rag_task_no_context"
FAILED = "rag_task_failed"


@pytest.fixture
def stage(test_db):
    """An owner, a job factory and Celery's state."""
    sfx = uuid4().hex[:8]
    inst = Institution(
        name=f"Ex73-{sfx}",
        slug=f"ex73-{sfx}",
        subscription_tier="professional",
        max_users=10,
        max_documents=100,
        max_questions_per_month=1000,
    )
    test_db.add(inst)
    test_db.flush()
    owner = User(
        email=f"owner-{sfx}@ex73.ch",
        first_name="O",
        last_name="W",
        institution_id=inst.id,
        status=UserStatus.ACTIVE.value,
        is_superuser=False,
    )
    test_db.add(owner)
    test_db.commit()

    def job(**fields) -> QuestionGenerationJob:
        row = QuestionGenerationJob(
            task_id=f"ex73-{uuid4().hex}", user_id=owner.id, **fields
        )
        test_db.add(row)
        test_db.commit()
        return row

    celery = InMemoryCelery()
    bound = sessionmaker(
        bind=test_db.get_bind(), join_transaction_mode="create_savepoint"
    )
    with (
        patch("database.SessionLocal", bound),
        patch("api.v1.websocket.SessionLocal", bound),
        patch("services.generation_job_state.CeleryBackendAdapter", lambda: celery),
    ):
        yield SimpleNamespace(owner=owner, job=job, celery=celery, db=test_db)


def _result(stage, task_id: str):
    stage.db.expire_all()
    return asyncio.run(
        get_task_result(
            task_id=task_id, http_request=None, current_user=stage.owner, db=stage.db
        )
    )


def _run_task(task_id: str, error: Exception, retries: int = 0) -> None:
    """The real task body, with the generation raising ``error``."""
    from tasks.question_tasks import generate_questions_task as task

    service = MagicMock()
    service.return_value.generate_rag_exam = MagicMock()
    request = {"topic": "Heaps", "document_ids": [1], "question_count": 1}
    task.push_request(id=task_id, retries=retries, delivery_info={})
    try:
        with (
            patch("tasks.question_tasks.RAGService", service),
            patch.dict(
                "sys.modules",
                {"services.rag_service": MagicMock()},
            ),
            patch("tasks.question_tasks.run_async", side_effect=error),
            patch.object(task, "update_progress"),
            pytest.raises(type(error)),
        ):
            # ``run`` is wrapped by autoretry_for; the body itself is wanted.
            task._orig_run(request, user_id="1")
    finally:
        task.pop_request()


class TestResultEndpoint:
    @pytest.mark.parametrize("status", ["FAILURE", "REVOKED"])
    @pytest.mark.parametrize("backend", ["expired", "unreachable"])
    def test_the_stored_code_is_reported_without_a_celery_result(
        self, stage, status, backend
    ):
        task_id = stage.job(status=status, error_code=NO_CONTEXT).task_id
        if backend == "unreachable":
            stage.celery.break_backend()

        result = _result(stage, task_id)

        assert result.status == status
        assert result.error_code == NO_CONTEXT
        assert result.error == t(NO_CONTEXT, "de")

    def test_a_row_without_a_code_reports_none(self, stage):
        result = _result(stage, stage.job(status="FAILURE").task_id)

        assert result.status == "FAILURE"
        assert (result.error, result.error_code) == (None, None)

    def test_a_specific_celery_error_has_precedence(self, stage):
        task_id = stage.job(status="FAILURE", error_code=FAILED).task_id
        stage.celery.set(task_id, "FAILURE", NoContextError("x"))

        assert _result(stage, task_id).error_code == NO_CONTEXT

    def test_a_generic_celery_error_does_not_hide_the_stored_code(self, stage):
        """A redelivered message of a failed job is rejected, which replaces the
        original exception in Celery's backend."""
        task_id = stage.job(status="FAILURE", error_code=NO_CONTEXT).task_id
        stage.celery.set(task_id, "FAILURE", RuntimeError("rejected"))

        result = _result(stage, task_id)

        assert (result.error_code, result.error) == (NO_CONTEXT, t(NO_CONTEXT, "de"))


class TestWriters:
    @pytest.mark.parametrize(
        ("error", "retries", "code"),
        [
            (NoContextError("No context available"), 0, NO_CONTEXT),
            (RuntimeError("secret-host:5432 refused"), 4, FAILED),
        ],
    )
    def test_the_task_stores_the_code_of_its_failure(self, stage, error, retries, code):
        job = stage.job()

        _run_task(job.task_id, error, retries)

        stage.db.refresh(job)
        assert (job.status, job.error_code) == ("FAILURE", code)
        assert _result(stage, job.task_id).error_code == code

    @pytest.mark.parametrize("state", ["FAILURE", "REVOKED"])
    def test_the_watchdog_mirrors_the_code(self, stage, state):
        job = stage.job()
        stage.celery.set(job.task_id, state, NoContextError("x"))

        outcome = reconcile_stuck(job.task_id, celery=stage.celery)

        assert outcome is Reconciliation.RECONCILED
        stage.db.refresh(job)
        assert (job.status, job.error_code) == (state, NO_CONTEXT)

    def test_the_watchdog_stores_no_code_for_a_success(self, stage):
        job = stage.job()
        stage.celery.set(job.task_id, "SUCCESS", {"questions": []})

        reconcile_stuck(job.task_id, celery=stage.celery)

        stage.db.refresh(job)
        assert (job.status, job.error_code) == ("SUCCESS", None)

    def test_a_lost_job_gets_the_generic_code(self, stage):
        job = stage.job()

        assert reconcile_stuck(job.task_id, celery=stage.celery) is Reconciliation.LOST

        stage.db.refresh(job)
        assert job.error_code == FAILED

    def test_the_phantom_sync_stores_the_code(self, stage):
        job = stage.job()
        stage.celery.set(job.task_id, "FAILURE", NoContextError("x"))

        state = read_state(job.task_id, db=stage.db, celery=stage.celery)
        assert sync_phantom(state) is WriteOutcome.WRITTEN

        stage.db.refresh(job)
        assert job.error_code == NO_CONTEXT

    @pytest.mark.parametrize("later", [None, FAILED])
    def test_a_repeated_failure_keeps_the_first_code(self, stage, later):
        job = stage.job(status="FAILURE", error_code=NO_CONTEXT)

        record_terminal(job.task_id, "FAILURE", error_code=later)

        stage.db.refresh(job)
        assert job.error_code == NO_CONTEXT

    def test_a_specific_code_replaces_the_generic_one(self, stage):
        """A redelivery may fail the job while the first run is still active."""
        job = stage.job(status="FAILURE", error_code=FAILED)

        record_terminal(job.task_id, "FAILURE", error_code=NO_CONTEXT)

        # Celery has no entry any more: only the stored code is left.
        assert _result(stage, job.task_id).error_code == NO_CONTEXT

    def test_a_repair_to_success_clears_the_code(self, stage):
        job = stage.job(status="FAILURE", error_code=NO_CONTEXT)

        record_terminal(job.task_id, "SUCCESS")

        stage.db.refresh(job)
        assert (job.status, job.error_code) == ("SUCCESS", None)


def test_the_websocket_reports_the_stored_code(stage):
    from api.v1 import websocket as ws_module

    task_id = stage.job(status="FAILURE", error_code=NO_CONTEXT).task_id
    app = FastAPI()
    app.include_router(ws_module.router)
    token, _row = session_service.create_session(stage.db, stage.owner.id)
    stage.db.commit()
    client = TestClient(app)
    client.cookies.set(session_service.SESSION_COOKIE_NAME, token)

    with (
        patch("api.v1.websocket.POLL_INTERVAL_SECONDS", 0.01),
        patch("api.v1.websocket.PENDING_TIMEOUT_SECONDS", 0.01),
        client.websocket_connect(f"/ws/tasks/{task_id}") as ws,
    ):
        frame = ws.receive_json()

    assert (frame["status"], frame["error_code"]) == ("FAILURE", NO_CONTEXT)
    assert frame["error"] == t(NO_CONTEXT, "de")


def test_the_migration_adds_and_removes_the_column(test_db):
    """In a schema of its own, which the rollback of ``test_db`` removes."""
    path = (
        Path(__file__).resolve().parents[1]
        / "alembic/versions/2026_12_28_ex73_job_error_code.py"
    )
    spec = importlib.util.spec_from_file_location("ex73_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert len(migration.revision) <= 32
    test_db.execute(text("CREATE SCHEMA ex73"))
    test_db.execute(text("SET LOCAL search_path TO ex73"))
    test_db.execute(text("CREATE TABLE question_generation_jobs (id int)"))
    test_db.execute(text("INSERT INTO question_generation_jobs VALUES (1)"))
    columns = text(
        "SELECT column_name, is_nullable FROM information_schema.columns "
        "WHERE table_schema = 'ex73' ORDER BY ordinal_position"
    )

    with Operations.context(MigrationContext.configure(test_db.connection())):
        migration.upgrade()
        assert tuple(test_db.execute(columns).all()[-1]) == ("error_code", "YES")
        row = test_db.execute(text("SELECT * FROM question_generation_jobs")).one()
        assert tuple(row) == (1, None)
        migration.downgrade()

    assert [r[0] for r in test_db.execute(columns)] == ["id"]
