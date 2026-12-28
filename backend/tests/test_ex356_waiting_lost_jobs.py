"""EXAMCRAFT-356: jobs that wait for hours, get lost or finish late stay in the
generation panel, and a retry is accepted wherever the panel offers it.

Against the real test database: the window lives in the SQL filter of
``/active-tasks`` and the finishing time in the writers of the job status.
"""

import asyncio
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker
from starlette.websockets import WebSocketDisconnect

from api.rag_exams import (
    ACTIVE_TASK_MAX_AGE,
    COMPLETED_TASK_MAX_AGE,
    CONTEXT_LIMITED_TASK_MAX_AGE,
    get_active_tasks,
    get_task_result,
    retry_generation,
)
from errors import AppHTTPException
from models.auth import (
    AuthSession,
    ImpersonationSession,
    Institution,
    User,
    UserStatus,
)
from models.question_generation_job import QuestionGenerationJob
from services import session_service
from services.generation_job_state import (
    QUEUED_STUCK_THRESHOLD,
    Reconciliation,
    WriteOutcome,
    reconcile_stuck,
    record_terminal,
)
from tests.generation_job_fakes import InMemoryCelery

LONG_WAIT = QUEUED_STUCK_THRESHOLD + timedelta(minutes=5)


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _ago(delta: timedelta) -> datetime:
    return datetime.now(timezone.utc) - delta


@pytest.fixture
def stage(test_db):
    """An owner, a job factory and Celery's state, shared by all readers."""
    sfx = uuid4().hex[:8]
    inst = Institution(
        name=f"Ex356-{sfx}",
        slug=f"ex356-{sfx}",
        subscription_tier="professional",
        max_users=10,
        max_documents=100,
        max_questions_per_month=1000,
    )
    test_db.add(inst)
    test_db.flush()
    owner = User(
        email=f"owner-{sfx}@ex356.ch",
        first_name="O",
        last_name="W",
        institution_id=inst.id,
        status=UserStatus.ACTIVE.value,
        is_superuser=False,
    )
    test_db.add(owner)
    test_db.commit()

    def job(age: timedelta, **fields) -> QuestionGenerationJob:
        row = QuestionGenerationJob(
            task_id=f"ex356-{uuid4().hex}",
            user_id=owner.id,
            topic="Warteschlange",
            question_count=3,
            request_data={"question_count": 3, "document_ids": [1]},
            created_at=_ago(age),
            **fields,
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


def _listed(stage) -> dict:
    stage.db.expire_all()
    response = _run(
        get_active_tasks(http_request=None, current_user=stage.owner, db=stage.db)
    )
    return {task.task_id: task.status.value for task in response.tasks}


def _retry(stage, task_id: str):
    with (
        patch("api.rag_exams._documents_usable_by", return_value=True),
        patch("api.rag_exams.generate_questions_task") as task,
    ):
        response = _run(
            retry_generation(
                task_id=task_id,
                http_request=None,
                current_user=stage.owner,
                db=stage.db,
            )
        )
    task.apply_async.assert_called_once()
    return response


class TestPanelWindow:
    def test_a_job_lost_after_the_queue_threshold_is_listed_and_can_be_retried(
        self, stage
    ):
        task_id = stage.job(LONG_WAIT).task_id

        assert reconcile_stuck(task_id, celery=stage.celery) is Reconciliation.LOST

        assert _listed(stage) == {task_id: "FAILURE"}
        result = _run(
            get_task_result(
                task_id=task_id,
                http_request=None,
                current_user=stage.owner,
                db=stage.db,
            )
        )
        assert result.status == "FAILURE"
        assert result.error_code == "rag_task_failed"
        assert _retry(stage, task_id).task_id != task_id

    def test_a_job_that_succeeds_after_a_long_wait_is_listed(self, stage):
        task_id = stage.job(timedelta(hours=2, minutes=30)).task_id

        assert record_terminal(task_id, "SUCCESS") is WriteOutcome.WRITTEN

        assert _listed(stage) == {task_id: "SUCCESS"}

    def test_a_job_is_listed_while_it_waits_and_while_a_late_start_runs(self, stage):
        waiting = stage.job(LONG_WAIT).task_id
        running = stage.job(ACTIVE_TASK_MAX_AGE - timedelta(minutes=5)).task_id
        stage.celery.set(running, "PROGRESS", {"progress": 40})

        assert set(_listed(stage)) == {waiting, running}

    def test_the_active_window_outlasts_the_watchdog(self):
        # Five attempts of up to one hour, after waiting up to the threshold.
        assert ACTIVE_TASK_MAX_AGE >= QUEUED_STUCK_THRESHOLD + timedelta(hours=5)

    def test_a_finished_job_leaves_after_the_window(self, stage):
        stage.job(
            timedelta(hours=4),
            status="FAILURE",
            finished_at=_ago(COMPLETED_TASK_MAX_AGE + timedelta(minutes=1)),
        )

        assert _listed(stage) == {}

    def test_an_under_filled_job_keeps_its_long_window_from_the_end(self, stage):
        kept = stage.job(
            CONTEXT_LIMITED_TASK_MAX_AGE + timedelta(hours=2),
            status="SUCCESS",
            context_limited=True,
            finished_at=_ago(CONTEXT_LIMITED_TASK_MAX_AGE - timedelta(minutes=5)),
        ).task_id

        assert _listed(stage) == {kept: "SUCCESS"}

    def test_a_row_without_finishing_time_falls_back_to_created_at(self, stage):
        recent = stage.job(timedelta(minutes=5), status="SUCCESS").task_id
        stage.job(LONG_WAIT, status="SUCCESS")

        assert _listed(stage) == {recent: "SUCCESS"}


class TestFinishedAt:
    def test_a_repeated_failure_keeps_the_first_finishing_time(self, stage):
        first = _ago(timedelta(minutes=20))
        job = stage.job(timedelta(hours=1), status="FAILURE", finished_at=first)

        record_terminal(job.task_id, "FAILURE")

        stage.db.refresh(job)
        assert job.finished_at == first

    def test_an_unfinished_job_has_none(self, stage):
        assert stage.job(timedelta(0)).finished_at is None


class TestRetry:
    @pytest.mark.parametrize("state", ["FAILURE", "REVOKED"])
    def test_a_job_celery_reports_as_failed_is_accepted_before_the_watchdog_ran(
        self, stage, state
    ):
        job = stage.job(timedelta(minutes=5))
        old_id = job.task_id
        stage.celery.set(old_id, state, RuntimeError("killed by the time limit"))

        assert _retry(stage, old_id).task_id != old_id

        stage.db.refresh(job)
        assert job.status == state
        assert job.finished_at is not None

    def test_the_new_job_replaces_the_failed_one_in_the_panel(self, stage):
        old_id = stage.job(timedelta(minutes=5), status="FAILURE").task_id

        new_id = _retry(stage, old_id).task_id

        assert _listed(stage) == {new_id: "PENDING"}

    def test_the_failed_job_stays_in_the_panel_if_the_queue_is_down(self, stage):
        old_id = stage.job(timedelta(minutes=5), status="FAILURE").task_id

        with (
            patch("api.rag_exams._documents_usable_by", return_value=True),
            patch("api.rag_exams.generate_questions_task") as task,
            pytest.raises(AppHTTPException) as excinfo,
        ):
            task.apply_async.side_effect = ConnectionError("broker down")
            _run(
                retry_generation(
                    task_id=old_id,
                    http_request=None,
                    current_user=stage.owner,
                    db=stage.db,
                )
            )

        assert excinfo.value.error_code == "rag_task_queue_unavailable"
        assert _listed(stage) == {old_id: "FAILURE"}

    def test_an_unreadable_celery_state_is_not_reported_as_not_failed(self, stage):
        task_id = stage.job(timedelta(minutes=5)).task_id
        stage.celery.break_backend()

        with pytest.raises(AppHTTPException) as excinfo:
            _retry(stage, task_id)

        assert excinfo.value.status_code == 503
        assert excinfo.value.error_code == "rag_task_status_unavailable"

    @pytest.mark.parametrize(
        ("outcome", "status_code", "error_code"),
        [
            (WriteOutcome.FAILED, 503, "rag_task_status_unavailable"),
            (WriteOutcome.KEPT_SUCCESS, 409, "rag_retry_already_succeeded"),
        ],
    )
    def test_the_outcome_of_settling_the_row_is_reported(
        self, stage, outcome, status_code, error_code
    ):
        task_id = stage.job(timedelta(minutes=5)).task_id
        stage.celery.set(task_id, "FAILURE", RuntimeError("killed"))

        with (
            patch("api.rag_exams.sync_phantom", return_value=outcome),
            pytest.raises(AppHTTPException) as excinfo,
        ):
            _retry(stage, task_id)

        assert excinfo.value.status_code == status_code
        assert excinfo.value.error_code == error_code

    @pytest.mark.parametrize("state", ["PENDING", "PROGRESS", "SUCCESS"])
    def test_a_job_that_has_not_failed_is_still_rejected(self, stage, state):
        task_id = stage.job(timedelta(minutes=5)).task_id
        stage.celery.set(task_id, state)

        with pytest.raises(AppHTTPException) as excinfo:
            _retry(stage, task_id)

        assert excinfo.value.error_code == "rag_retry_only_failed"


def _next_other_frame(ws, limit: int = 200) -> dict:
    """The first frame that is not "queued"; bounded, so a stuck job fails."""
    for _ in range(limit):
        frame = ws.receive_json()
        if frame["status"] != "PENDING":
            return frame
    pytest.fail(f"still queued after {limit} frames")


def _end_session(stage, change: str) -> None:
    if change == "logout":
        stage.db.query(AuthSession).filter_by(user_id=stage.owner.id).delete()
    else:
        stage.owner.status = UserStatus.SUSPENDED.value
    stage.db.commit()


def _finish(stage, task_id: str, outcome: str) -> None:
    if outcome == "db_success":
        # An expired Celery entry; the DB row holds the outcome (TF-964).
        stage.db.query(QuestionGenerationJob).filter_by(task_id=task_id).update(
            {"status": "SUCCESS"}
        )
        stage.db.commit()
        stage.celery.set(task_id, "PENDING", None)
    elif outcome == "SUCCESS":
        stage.celery.set(task_id, "SUCCESS", {"questions": []})
    else:
        stage.celery.set(task_id, outcome, RuntimeError("x"))


def _close_code(ws, frames: list | None = None, limit: int = 200) -> int:
    """Reads until the server closes; bounded, so an open socket fails."""
    for _ in range(limit):
        try:
            frame = ws.receive_json()
        except WebSocketDisconnect as closed:
            return closed.code
        if frames is not None:
            frames.append(frame)
    pytest.fail(f"still open after {limit} frames")


class TestWebSocket:
    @pytest.fixture
    def connect(self, stage):
        """Opens the owner's socket; every PENDING tick reaches the timeout."""
        from api.v1 import websocket as ws_module

        app = FastAPI()
        app.include_router(ws_module.router)
        token, _row = session_service.create_session(stage.db, stage.owner.id)
        stage.db.commit()
        client = TestClient(app)
        client.cookies.set(session_service.SESSION_COOKIE_NAME, token)
        with (
            patch("api.v1.websocket.POLL_INTERVAL_SECONDS", 0.01),
            patch("api.v1.websocket.PENDING_TIMEOUT_SECONDS", 0.01),
            patch("api.v1.websocket.SESSION_CHECK_INTERVAL_SECONDS", 0),
        ):

            def _connect(task_id: str):
                return client.websocket_connect(f"/ws/tasks/{task_id}")

            _connect.client = client
            yield _connect

    def test_a_waiting_job_is_reported_as_queued_until_it_starts(self, stage, connect):
        task_id = stage.job(timedelta(minutes=5)).task_id

        with connect(task_id) as ws:
            for _ in range(2):  # the socket stays open and repeats the frame
                frame = ws.receive_json()
                assert frame["status"] == "PENDING"
                assert frame["message_code"] == "task_queued"
                assert frame["error_code"] is None
            stage.celery.set(task_id, "PROGRESS", {"progress": 40})
            frame = _next_other_frame(ws)

        assert (frame["status"], frame["progress"]) == ("PROGRESS", 40)

    def test_a_waiting_job_given_up_by_the_watchdog_is_reported_as_failed(
        self, stage, connect
    ):
        task_id = stage.job(LONG_WAIT).task_id

        with connect(task_id) as ws:
            frame = ws.receive_json()
            assert frame["status"] == "PENDING"
            stage.celery.mark_failed(task_id, RuntimeError("lost"))
            frame = _next_other_frame(ws)

        assert frame["status"] == "FAILURE"
        assert frame["error_code"] == "rag_task_failed"

    @pytest.mark.parametrize("status", ["FAILURE", "REVOKED"])
    def test_a_job_finished_in_the_db_without_celery_entry_is_reported(
        self, stage, connect, status
    ):
        task_id = stage.job(LONG_WAIT, status=status).task_id

        with connect(task_id) as ws:
            frame = ws.receive_json()

        assert frame["status"] == status
        assert frame["error_code"] == "rag_task_failed"

    @pytest.mark.parametrize("change", ["logout", "deactivated"])
    @pytest.mark.parametrize("state", ["PENDING", "STARTED", "PROGRESS"])
    def test_an_open_socket_ends_with_the_session(self, stage, connect, state, change):
        task_id = stage.job(timedelta(minutes=5)).task_id
        if state != "PENDING":
            stage.celery.set(task_id, state, {"progress": 40})

        with connect(task_id) as ws:
            ws.receive_json()
            _end_session(stage, change)
            assert _close_code(ws) == 4401

    @pytest.mark.parametrize("outcome", ["SUCCESS", "FAILURE", "db_success"])
    def test_no_result_after_the_session_ended(self, stage, connect, outcome):
        """Checked right before the result, however recent the last check is."""
        task_id = stage.job(timedelta(minutes=5)).task_id
        stage.celery.set(task_id, "PROGRESS", {"progress": 40})

        with (
            patch("api.v1.websocket.SESSION_CHECK_INTERVAL_SECONDS", 3600),
            connect(task_id) as ws,
        ):
            assert ws.receive_json()["status"] == "PROGRESS"
            _end_session(stage, "logout")
            _finish(stage, task_id, outcome)
            frames = []
            assert _close_code(ws, frames) == 4401

        assert {f["status"] for f in frames} <= {"PROGRESS"}

    def test_an_expired_impersonation_ends_the_socket(self, stage, connect):
        """The request then acts as the admin, not as the user of the socket."""
        task_id = stage.job(timedelta(minutes=5)).task_id
        stage.celery.set(task_id, "PROGRESS", {"progress": 40})
        admin = User(
            email=f"admin-{uuid4().hex[:8]}@ex356.ch",
            first_name="A",
            last_name="D",
            institution_id=stage.owner.institution_id,
            status=UserStatus.ACTIVE.value,
            is_superuser=False,
        )
        stage.db.add(admin)
        stage.db.flush()
        log = ImpersonationSession(
            admin_user_id=admin.id, target_user_id=stage.owner.id, reason="Support"
        )
        stage.db.add(log)
        stage.db.flush()
        login, _ = session_service.create_session(stage.db, admin.id)
        acting, row = session_service.create_session(
            stage.db,
            stage.owner.id,
            impersonator_id=admin.id,
            impersonation_session_id=log.id,
        )
        connect.client.cookies.set(session_service.SESSION_COOKIE_NAME, login)
        connect.client.cookies.set(session_service.IMPERSONATION_COOKIE_NAME, acting)

        with (
            patch.object(
                session_service, "impersonator_still_allowed", return_value=True
            ),
            connect(task_id) as ws,
        ):
            assert ws.receive_json()["status"] == "PROGRESS"
            row.expires_at = _ago(timedelta(seconds=1))
            stage.db.commit()
            assert _close_code(ws) == 4401

    def test_an_unreadable_session_keeps_progress_but_withholds_the_result(
        self, stage, connect
    ):
        from api.v1 import websocket as ws_module

        task_id = stage.job(timedelta(minutes=5)).task_id
        stage.celery.set(task_id, "PROGRESS", {"progress": 40})
        load = ws_module._load_session_user
        calls = []

        def _load(websocket):
            calls.append(1)
            if len(calls) > 1:
                raise RuntimeError("db down")
            return load(websocket)

        with (
            patch("api.v1.websocket._load_session_user", _load),
            connect(task_id) as ws,
        ):
            for _ in range(3):
                assert ws.receive_json()["status"] == "PROGRESS"
            _finish(stage, task_id, "SUCCESS")
            frames = []
            assert _close_code(ws, frames) == 1011

        assert len(calls) > 2
        assert {f["status"] for f in frames} <= {"PROGRESS"}

    def test_a_second_connection_does_not_replace_the_first(self, stage, connect):
        """Two tabs, or the owner and a superuser: both see the job finish."""
        task_id = stage.job(timedelta(minutes=5)).task_id
        stage.celery.set(task_id, "PROGRESS", {"progress": 40})
        user = SimpleNamespace(id=stage.owner.id, is_superuser=False)

        with (
            # Both sockets would share the one transaction of ``test_db``.
            patch("api.v1.websocket._load_session_user", return_value=user),
            patch(
                "api.v1.websocket._check_task_ownership",
                AsyncMock(return_value="generation_job"),
            ),
            connect(task_id) as first,
            connect(task_id) as second,
        ):
            assert first.receive_json()["status"] == "PROGRESS"
            assert second.receive_json()["status"] == "PROGRESS"
            _finish(stage, task_id, "SUCCESS")
            for ws in (first, second):
                frames = []
                assert _close_code(ws, frames) == 1000
                assert frames[-1]["status"] == "SUCCESS"

    def test_a_valid_session_still_gets_the_result(self, stage, connect):
        task_id = stage.job(timedelta(minutes=5)).task_id
        stage.celery.set(task_id, "PROGRESS", {"progress": 40})

        with connect(task_id) as ws:
            assert ws.receive_json()["status"] == "PROGRESS"
            _finish(stage, task_id, "SUCCESS")
            frames = []
            assert _close_code(ws, frames) == 1000

        assert frames[-1]["status"] == "SUCCESS"

    def test_an_unreadable_db_is_not_reported_as_a_failure(self, stage, connect):
        from sqlalchemy.exc import OperationalError

        task_id = stage.job(timedelta(minutes=5)).task_id
        with (
            patch(
                "services.generation_job_state._load_job",
                side_effect=OperationalError("stmt", {}, Exception("db down")),
            ),
            connect(task_id) as ws,
        ):
            assert ws.receive_json()["status"] == "PENDING"


class TestMigration:
    @pytest.fixture(scope="class")
    def migration(self):
        path = (
            Path(__file__).resolve().parents[1]
            / "alembic/versions/2026_12_27_ex356_job_finished_at.py"
        )
        spec = importlib.util.spec_from_file_location("ex356_migration", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_adds_and_removes_the_column(self, test_db, migration):
        """In a schema of its own, which the rollback of ``test_db`` removes."""
        assert len(migration.revision) <= 32
        test_db.execute(text("CREATE SCHEMA ex356"))
        test_db.execute(text("SET LOCAL search_path TO ex356"))
        test_db.execute(text("CREATE TABLE question_generation_jobs (id int)"))
        test_db.execute(text("INSERT INTO question_generation_jobs VALUES (1)"))
        columns = text(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_schema = 'ex356' ORDER BY ordinal_position"
        )

        with Operations.context(MigrationContext.configure(test_db.connection())):
            migration.upgrade()
            assert tuple(test_db.execute(columns).all()[-1]) == (
                "finished_at",
                "timestamp with time zone",
                "YES",
            )
            row = test_db.execute(text("SELECT * FROM question_generation_jobs")).one()
            assert tuple(row) == (1, None)
            migration.downgrade()

        assert [r[0] for r in test_db.execute(columns)] == ["id"]
