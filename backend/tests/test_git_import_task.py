"""Tests for the Git import task and endpoints (EXAMCRAFT-275)."""

import asyncio
import shutil
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from models.auth import Institution, User, UserStatus
from models.document import Document, DocumentVisibility
from models.git_import_job import GitImportJob
from services.git_import_service import (
    GitFileEntry,
    GitImportError,
    GitImportLimits,
    RepoWorkspace,
)
from tasks import git_import_task as task_mod

LIMITS = GitImportLimits(1024 * 1024, 50, 100, 10)


@pytest.fixture
def user(test_db):
    inst = Institution(
        name="Git Import Inst",
        slug="git-import-inst",
        subscription_tier="professional",
        max_users=10,
        max_documents=-1,
        max_questions_per_month=1000,
    )
    test_db.add(inst)
    test_db.flush()
    u = User(
        email="git-import@example.ch",
        first_name="F",
        last_name="L",
        password_hash="x",
        institution_id=inst.id,
        status=UserStatus.ACTIVE.value,
    )
    test_db.add(u)
    test_db.commit()
    return u


def _docs(test_db, user):
    """Documents of this test's user only: the CI database is shared."""
    return test_db.query(Document).filter(Document.user_id == user.id)


def _job(test_db, user, paths, visibility="private", org_unit_id=None):
    job = GitImportJob(
        user_id=user.id,
        repo_url="https://github.com/o/r",
        visibility=visibility,
        org_unit_id=org_unit_id,
        total_files=len(paths),
        selected_paths=paths,
        results=[],
    )
    test_db.add(job)
    test_db.commit()
    return job


class _FakeDocService:
    """Creates the Document row without touching storage."""

    def _is_supported_format(self, filename):
        return filename.lower().endswith((".md", ".txt", ".pdf"))

    async def upload_document(self, file, user_id, db, managed_by=None):
        data = await file.read()
        doc = Document(
            filename=f"stored-{file.filename}",
            original_filename=file.filename,
            file_path="x",
            file_size=len(data),
            mime_type="text/markdown",
            user_id=user_id,
        )
        db.add(doc)
        db.commit()
        db.refresh(doc)
        return doc


def _workspace(files):
    entries = [GitFileEntry(p, s, True, s > LIMITS.max_file_bytes) for p, s in files]
    return RepoWorkspace("o", "r", Path("/nope"), "/nope", entries, LIMITS)


def _run(test_db, job, ws, *, open_error=None, read=b"hello"):
    @contextmanager
    def fake_open(url, limits=None):
        if open_error:
            raise open_error
        yield ws

    apply_async = MagicMock(return_value=SimpleNamespace(id="celery-1"))
    with (
        patch.object(task_mod, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch.object(task_mod, "open_repo", fake_open),
        patch.object(task_mod, "head_info", return_value=("main", "a" * 40)),
        patch.object(task_mod, "read_file", return_value=read),
        patch.object(task_mod, "document_service", _FakeDocService()),
        patch("tasks.document_tasks.process_document.apply_async", apply_async),
    ):
        out = task_mod.import_git_files.run(job.id)
    test_db.refresh(job)
    return out, apply_async


def test_imports_files_with_provenance_and_visibility(test_db, user):
    job = _job(test_db, user, ["docs/a.md", "b.txt"], visibility="institution")
    out, dispatch = _run(test_db, job, _workspace([("docs/a.md", 5), ("b.txt", 5)]))

    assert out["status"] == "succeeded"
    assert (job.imported_files, job.failed_files, job.processed_files) == (2, 0, 2)
    assert job.branch == "main" and job.commit_sha == "a" * 40
    docs = {d.original_filename: d for d in _docs(test_db, user).all()}
    a = docs["a.md"]
    assert a.visibility == DocumentVisibility.INSTITUTION
    assert a.institution_id == user.institution_id
    assert a.display_name == "docs/a.md"
    assert a.source_info == {
        "type": "git",
        "repo_url": "https://github.com/o/r",
        "branch": "main",
        "commit_sha": "a" * 40,
        "path": "docs/a.md",
    }
    assert a.task_id == "celery-1"
    assert dispatch.call_count == 2


def test_bad_file_does_not_stop_the_rest(test_db, user):
    job = _job(test_db, user, ["ok.md", "gone.md", "pic.png", "huge.pdf"])
    ws = _workspace([("ok.md", 5), ("pic.png", 5), ("huge.pdf", 1000)])
    out, dispatch = _run(test_db, job, ws)

    by = {r["path"]: r for r in job.results}
    assert by["ok.md"]["status"] == "imported"
    assert by["gone.md"]["error_code"] == "documents_git_file_missing"
    assert by["pic.png"]["error_code"] == "documents_git_file_unsupported"
    assert by["huge.pdf"]["error_code"] == "documents_git_file_too_large"
    assert out["status"] == "partial" and job.status == "partial"
    assert (job.imported_files, job.failed_files) == (1, 3)
    assert dispatch.call_count == 1


def test_unexpected_error_in_one_file_is_isolated(test_db, user):
    job = _job(test_db, user, ["a.md", "b.md"])
    calls = iter([RuntimeError("boom"), b"fine"])

    def read(ws, entry):
        v = next(calls)
        if isinstance(v, Exception):
            raise v
        return v

    ws = _workspace([("a.md", 5), ("b.md", 5)])

    @contextmanager
    def fake_open(url, limits=None):
        yield ws

    with (
        patch.object(task_mod, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch.object(task_mod, "open_repo", fake_open),
        patch.object(task_mod, "head_info", return_value=("main", "b" * 40)),
        patch.object(task_mod, "read_file", side_effect=read),
        patch.object(task_mod, "document_service", _FakeDocService()),
        patch("tasks.document_tasks.process_document.apply_async") as dispatch,
    ):
        dispatch.return_value = SimpleNamespace(id="t")
        task_mod.import_git_files.run(job.id)
    test_db.refresh(job)
    by = {r["path"]: r["status"] for r in job.results}
    assert by == {"a.md": "failed", "b.md": "imported"}
    assert job.status == "partial"


def test_clone_failure_fails_job_with_code(test_db, user):
    job = _job(test_db, user, ["a.md"])
    out, _ = _run(
        test_db,
        job,
        None,
        open_error=GitImportError("documents_git_repo_unavailable"),
    )
    assert out["status"] == "failed"
    assert job.status == "failed"
    assert job.error_code == "documents_git_repo_unavailable"
    assert job.finished_at is not None


def test_quota_rejection_is_recorded_per_file(test_db, user):
    job = _job(test_db, user, ["a.md"])
    with patch(
        "utils.tenant_utils.SubscriptionLimits.check_document_limit",
        side_effect=HTTPException(status_code=403, detail="limit"),
    ):
        _run(test_db, job, _workspace([("a.md", 5)]))
    assert job.results[0]["error_code"] == "documents_git_quota_exceeded"
    assert _docs(test_db, user).count() == 0
    assert job.status == "failed"


def test_team_visibility_sets_org_unit(test_db, user):
    from models.org_unit import OrgUnit, UserOrgUnit

    unit = OrgUnit(name="Team", unit_type="team", institution_id=user.institution_id)
    test_db.add(unit)
    test_db.flush()
    test_db.add(UserOrgUnit(user_id=user.id, org_unit_id=unit.id))
    test_db.commit()
    job = _job(test_db, user, ["a.md"], visibility="team", org_unit_id=unit.id)
    _run(test_db, job, _workspace([("a.md", 5)]))
    doc = _docs(test_db, user).one()
    assert doc.visibility == DocumentVisibility.TEAM and doc.org_unit_id == unit.id


def test_finished_job_is_not_rerun(test_db, user):
    job = _job(test_db, user, ["a.md"])
    job.status = "succeeded"
    test_db.commit()
    out, dispatch = _run(test_db, job, _workspace([("a.md", 5)]))
    assert out["status"] == "succeeded"
    assert dispatch.call_count == 0


# --- Endpoints -----------------------------------------------------------


def _req():
    return SimpleNamespace(headers={}, state=SimpleNamespace())


def _start(test_db, user, **body):
    from api.documents import GitImportRequest, start_git_import

    body.setdefault("url", "https://github.com/o/r")
    body.setdefault("paths", ["a.md"])
    with patch("api.documents.import_git_files.apply_async") as dispatch:
        out = asyncio.run(
            start_git_import(GitImportRequest(**body), _req(), user, test_db)
        )
    return out, dispatch


def test_start_creates_queued_job_and_dispatches(test_db, user):
    out, dispatch = _start(test_db, user, paths=["a.md", "a.md", "d/b.md"])
    assert out.status == "queued" and out.total_files == 2
    dispatch.assert_called_once_with(args=[out.id])
    job = test_db.get(GitImportJob, out.id)
    assert job.user_id == user.id and job.selected_paths == ["a.md", "d/b.md"]


def test_start_rejects_unknown_org_unit_and_foreign_url(test_db, user):
    with pytest.raises(HTTPException) as exc:
        _start(test_db, user, visibility="team", org_unit_id=999999)
    assert exc.value.error_code == "documents_visibility_invalid_org_unit"
    with pytest.raises(HTTPException) as exc:
        _start(test_db, user, url="https://gitlab.com/o/r")
    assert exc.value.error_code == "documents_git_host_not_allowed"


def test_start_rejects_institution_without_institution(test_db, user):
    user.institution_id = None
    with pytest.raises(HTTPException) as exc:
        _start(test_db, user, visibility="institution")
    assert exc.value.error_code == "documents_visibility_no_institution"


def test_start_enforces_file_cap(test_db, user, monkeypatch):
    monkeypatch.setenv("GIT_IMPORT_MAX_FILES", "1")
    with pytest.raises(HTTPException) as exc:
        _start(test_db, user, paths=["a.md", "b.md"])
    assert exc.value.status_code == 413


def test_start_dispatch_failure_marks_job_failed(test_db, user):
    from api.documents import GitImportRequest, start_git_import

    with patch(
        "api.documents.import_git_files.apply_async", side_effect=RuntimeError("down")
    ):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                start_git_import(
                    GitImportRequest(url="https://github.com/o/r", paths=["a.md"]),
                    _req(),
                    user,
                    test_db,
                )
            )
    assert exc.value.status_code == 503
    failed = test_db.query(GitImportJob).filter_by(user_id=user.id).one()
    assert failed.status == "failed"
    assert failed.finished_at is not None


@pytest.mark.parametrize(
    "bad", ["../x", "/abs", "a//b", "a/./b", "a/../b", "", "a\x00b"]
)
def test_request_rejects_unsafe_paths(bad):
    from api.documents import GitImportRequest

    with pytest.raises(ValidationError):
        GitImportRequest(url="https://github.com/o/r", paths=[bad])


def test_status_is_owner_scoped(test_db, user):
    from api.documents import get_git_import

    job = _job(test_db, user, ["a.md"])
    out = asyncio.run(get_git_import(job.id, _req(), user, test_db))
    assert out.id == job.id
    other = SimpleNamespace(id=user.id + 1000, language="de", preferred_language="de")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(get_git_import(job.id, _req(), other, test_db))
    assert exc.value.status_code == 404


def test_task_registered_and_routed():
    from celery_app import celery_app

    assert "tasks.git_import_task" in celery_app.conf.include
    assert (
        celery_app.conf.task_routes["tasks.git_import_task.import_git_files"]["queue"]
        == "document_processing"
    )


def test_routes_mounted_and_guarded():
    """Router registration: both routes exist and reject anonymous callers."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api.documents import router

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    post = client.post(
        "/api/v1/documents/git/import",
        json={"url": "https://github.com/o/r", "paths": ["a.md"]},
    )
    get = client.get("/api/v1/documents/git/import/1")
    assert post.status_code in (401, 403)
    assert get.status_code in (401, 403)


@pytest.mark.parametrize("path", ["/git/import", "/git/import/{job_id}"])
def test_endpoint_permission_is_create_documents(path):
    from fastapi.routing import APIRoute

    from api.documents import router

    route = next(
        r for r in router.routes if isinstance(r, APIRoute) and r.path.endswith(path)
    )
    perms = set()
    for dep in route.dependant.dependencies:
        for cell in dep.call.__closure__ or ():
            if isinstance(cell.cell_contents, str):
                perms.add(cell.cell_contents)
    assert "create_documents" in perms


@pytest.mark.skipif(not shutil.which("git"), reason="git not installed")
def test_head_info_and_read_file_on_real_repo(tmp_path):
    from services import git_import_service as svc
    from tests.test_git_import import _make_repo

    repo = tmp_path / "r"
    _make_repo(repo, {"docs/a.md": b"# hi\n"})
    home = tmp_path / "home"
    home.mkdir()
    files = svc._list_tree(repo, str(home), LIMITS)
    ws = RepoWorkspace("o", "r", repo, str(home), files, LIMITS)

    branch, sha = svc.head_info(ws)
    assert branch and len(sha) == 40
    assert svc.read_file(ws, files[0]) == b"# hi\n"
    with pytest.raises(GitImportError):
        svc.read_file(ws, GitFileEntry("missing.md", 1, True, False))


def test_import_writes_audit_entry_per_document(test_db, user):
    import json

    from models.auth import AuditLog

    job = _job(test_db, user, ["docs/a.md"])
    _run(test_db, job, _workspace([("docs/a.md", 5)]))
    doc = _docs(test_db, user).one()
    entry = (
        test_db.query(AuditLog)
        .filter(AuditLog.user_id == user.id, AuditLog.resource_id == str(doc.id))
        .one()
    )
    data = json.loads(entry.additional_data)
    assert data["source"] == "git" and data["path"] == "docs/a.md"
    assert data["git_import_job_id"] == job.id


def test_audit_failure_does_not_undo_the_import(test_db, user):
    job = _job(test_db, user, ["a.md"])
    with patch.object(
        task_mod.AuditService, "log_document_action", side_effect=RuntimeError("x")
    ):
        _run(test_db, job, _workspace([("a.md", 5)]))
    assert job.status == "succeeded"
    assert _docs(test_db, user).count() == 1


def _assert_rejected(test_db, user, job, out, dispatch, code):
    assert out["status"] == "failed"
    assert job.error_code == code
    assert _docs(test_db, user).count() == 0
    assert dispatch.call_count == 0


def test_team_target_without_membership_is_rejected_at_run_time(test_db, user):
    from models.org_unit import OrgUnit

    unit = OrgUnit(name="Fremd", unit_type="team", institution_id=user.institution_id)
    test_db.add(unit)
    test_db.commit()
    job = _job(test_db, user, ["a.md"], visibility="team", org_unit_id=unit.id)
    out, dispatch = _run(test_db, job, _workspace([("a.md", 5)]))
    _assert_rejected(
        test_db, user, job, out, dispatch, "documents_visibility_invalid_org_unit"
    )


def test_inactive_user_import_is_rejected_at_run_time(test_db, user):
    job = _job(test_db, user, ["a.md"])
    user.status = "suspended"
    test_db.commit()
    out, dispatch = _run(test_db, job, _workspace([("a.md", 5)]))
    _assert_rejected(test_db, user, job, out, dispatch, "documents_upload_failed")


def test_redelivered_running_job_resumes_without_duplicates(test_db, user):
    job = _job(test_db, user, ["a.md", "b.md"])
    job.status = "running"
    job.results = [{"path": "a.md", "status": "imported", "document_id": 1}]
    test_db.commit()
    out, dispatch = _run(test_db, job, _workspace([("a.md", 5), ("b.md", 5)]))

    assert out["status"] == "succeeded"
    assert [r["path"] for r in job.results] == ["a.md", "b.md"]
    assert (job.imported_files, job.failed_files) == (2, 0)
    assert dispatch.call_count == 1  # only b.md
    assert [d.original_filename for d in _docs(test_db, user).all()] == ["b.md"]


def test_soft_time_limit_ends_job_instead_of_being_swallowed(test_db, user):
    from celery.exceptions import SoftTimeLimitExceeded

    job = _job(test_db, user, ["a.md", "b.md"])
    ws = _workspace([("a.md", 5), ("b.md", 5)])

    @contextmanager
    def fake_open(url, limits=None):
        yield ws

    with (
        patch.object(task_mod, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch.object(task_mod, "open_repo", fake_open),
        patch.object(task_mod, "head_info", return_value=("main", "c" * 40)),
        patch.object(task_mod, "read_file", side_effect=SoftTimeLimitExceeded()),
        patch.object(task_mod, "document_service", _FakeDocService()),
    ):
        out = task_mod.import_git_files.run(job.id)
    test_db.refresh(job)
    assert out["status"] == "failed"
    assert job.status == "failed" and job.error_code == "documents_git_timeout"
    assert job.finished_at is not None


def test_own_time_budget_stops_before_hard_limit(test_db, user):
    job = _job(test_db, user, ["a.md", "b.md"])
    ws = _workspace([("a.md", 5), ("b.md", 5)])

    @contextmanager
    def fake_open(url, limits=None):
        yield ws

    with (
        patch.object(task_mod, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch.object(task_mod, "open_repo", fake_open),
        patch.object(task_mod, "head_info", return_value=("main", "c" * 40)),
        patch.object(task_mod, "_OWN_TIME_BUDGET_SECONDS", -1),
        patch.object(task_mod, "document_service", _FakeDocService()),
    ):
        out = task_mod.import_git_files.run(job.id)
    test_db.refresh(job)
    assert out["status"] == "failed"
    assert job.error_code == "documents_git_timeout"
    assert _docs(test_db, user).count() == 0


def test_non_quota_limit_error_is_not_reported_as_quota(test_db, user):
    job = _job(test_db, user, ["a.md"])
    with patch(
        "utils.tenant_utils.SubscriptionLimits.check_document_limit",
        side_effect=HTTPException(status_code=500, detail="db"),
    ):
        _run(test_db, job, _workspace([("a.md", 5)]))
    assert job.results[0]["error_code"] == "documents_upload_failed"


def test_real_document_quota_limits_the_batch(test_db, user):
    user.institution.max_documents = 1
    test_db.commit()
    job = _job(test_db, user, ["a.md", "b.md"])
    _run(test_db, job, _workspace([("a.md", 5), ("b.md", 5)]))
    by = {r["path"]: r for r in job.results}
    assert by["a.md"]["status"] == "imported"
    assert by["b.md"]["error_code"] == "documents_git_quota_exceeded"
    assert job.status == "partial"
    assert _docs(test_db, user).count() == 1


def test_unreadable_blob_keeps_its_git_error_code(test_db, user):
    job = _job(test_db, user, ["a.md"])
    ws = _workspace([("a.md", 5)])

    @contextmanager
    def fake_open(url, limits=None):
        yield ws

    with (
        patch.object(task_mod, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch.object(task_mod, "open_repo", fake_open),
        patch.object(task_mod, "head_info", return_value=("main", "d" * 40)),
        patch.object(
            task_mod,
            "read_file",
            side_effect=GitImportError("documents_git_clone_failed"),
        ),
        patch.object(task_mod, "document_service", _FakeDocService()),
    ):
        task_mod.import_git_files.run(job.id)
    test_db.refresh(job)
    assert job.results[0]["error_code"] == "documents_git_clone_failed"


def test_setup_failure_after_upload_marks_document_failed(test_db, user):
    from models.document import DocumentStatus

    job = _job(test_db, user, ["a.md"])
    with patch(
        "tasks.document_tasks.process_document.apply_async",
        side_effect=RuntimeError("broker down"),
    ):
        ws = _workspace([("a.md", 5)])

        @contextmanager
        def fake_open(url, limits=None):
            yield ws

        with (
            patch.object(task_mod, "SessionLocal", return_value=test_db),
            patch.object(test_db, "close"),
            patch.object(task_mod, "open_repo", fake_open),
            patch.object(task_mod, "head_info", return_value=("main", "e" * 40)),
            patch.object(task_mod, "read_file", return_value=b"x"),
            patch.object(task_mod, "document_service", _FakeDocService()),
        ):
            task_mod.import_git_files.run(job.id)
    test_db.refresh(job)
    assert job.results[0]["error_code"] == "documents_upload_failed"
    doc = _docs(test_db, user).one()
    assert doc.status == DocumentStatus.FAILED


def test_caller_oserror_is_not_relabelled_as_clone_failure(tmp_path):
    from services import git_import_service as svc

    ws_files = []
    with (
        patch.object(svc, "_assert_public_host"),
        patch.object(svc, "_clone"),
        patch.object(svc, "_list_tree", return_value=ws_files),
    ):
        with pytest.raises(ConnectionError):
            with svc.open_repo("https://github.com/o/r", LIMITS):
                raise ConnectionError("db gone")


def test_reaper_fails_stuck_jobs_and_keeps_partial_results(test_db, user):
    from datetime import datetime, timedelta, timezone

    from tasks import maintenance_tasks

    stuck = _job(test_db, user, ["a.md"])
    stuck.status = "running"
    stuck.imported_files = 1
    fresh = _job(test_db, user, ["b.md"])
    old = datetime.now(timezone.utc) - timedelta(hours=2)
    test_db.query(GitImportJob).filter(GitImportJob.id == stuck.id).update(
        {"updated_at": old}, synchronize_session=False
    )
    test_db.commit()
    with (
        patch.object(maintenance_tasks, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
    ):
        assert maintenance_tasks.reap_stuck_git_import_jobs() == {"reaped": 1}
    test_db.refresh(stuck)
    test_db.refresh(fresh)
    assert stuck.status == "partial"
    assert stuck.error_code == "documents_git_import_interrupted"
    assert fresh.status == "queued"


def test_deleting_org_unit_does_not_block_on_job_history(test_db, user):
    from models.org_unit import OrgUnit

    unit = OrgUnit(name="T", unit_type="team", institution_id=user.institution_id)
    test_db.add(unit)
    test_db.commit()
    job = _job(test_db, user, ["a.md"], visibility="team", org_unit_id=unit.id)
    test_db.delete(unit)
    test_db.commit()
    test_db.refresh(job)
    assert job.org_unit_id is None
