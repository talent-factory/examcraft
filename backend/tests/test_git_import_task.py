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
from models.document import Document, DocumentStatus, DocumentVisibility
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

    async def upload_document(self, file, user_id, db, managed_by=None, **_):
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
        "git_import_job_id": job.id,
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


@pytest.mark.skipif(not shutil.which("git"), reason="EXAMCRAFT-275: git not installed")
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
    assert data["source"] == "git"
    assert "path" not in data  # EXAMCRAFT-291: audit log outlives the job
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


def _age(test_db, job, minutes):
    from datetime import datetime, timedelta, timezone

    test_db.query(GitImportJob).filter(GitImportJob.id == job.id).update(
        {"updated_at": datetime.now(timezone.utc) - timedelta(minutes=minutes)},
        synchronize_session=False,
    )
    test_db.commit()
    test_db.refresh(job)


def test_fresh_running_job_is_not_taken_over_by_a_second_delivery(test_db, user):
    from celery.exceptions import Retry

    job = _job(test_db, user, ["a.md"])
    job.status = "running"
    test_db.commit()
    with (
        patch.object(task_mod, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch.object(task_mod, "open_repo") as opened,
        pytest.raises(Retry),
    ):
        task_mod.import_git_files.run(job.id)
    opened.assert_not_called()
    assert _docs(test_db, user).count() == 0


def test_redelivery_after_crash_does_not_duplicate_created_document(test_db, user):
    # A previous delivery created the document but died before recording it.
    job = _job(test_db, user, ["a.md"])
    job.status = "running"
    test_db.commit()
    test_db.add(
        Document(
            filename="stored-a.md",
            original_filename="a.md",
            display_name="a.md",
            file_path="x",
            file_size=5,
            mime_type="text/markdown",
            user_id=user.id,
            source_info={"type": "git", "path": "a.md", "git_import_job_id": job.id},
        )
    )
    test_db.commit()
    _age(test_db, job, 10)
    out, dispatch = _run(test_db, job, _workspace([("a.md", 5)]))

    assert out["status"] == "succeeded"
    assert dispatch.call_count == 0
    assert _docs(test_db, user).count() == 1
    assert job.results[0]["status"] == "imported"


def test_resume_ignores_documents_of_other_jobs_and_requeues_undispatched(
    test_db, user
):
    job = _job(test_db, user, ["a.md", "b.md"])
    job.status = "running"
    test_db.commit()
    test_db.add_all(
        [
            Document(  # same file, same commit, but imported by another job
                filename="s1",
                original_filename="a.md",
                display_name="a.md",
                file_path="x",
                file_size=5,
                mime_type="text/markdown",
                user_id=user.id,
                source_info={
                    "type": "git",
                    "path": "a.md",
                    "commit_sha": "a" * 40,
                    "git_import_job_id": job.id + 1000,
                },
            ),
            Document(  # this job's file, set up but never dispatched
                filename="s2",
                original_filename="b.md",
                display_name="b.md",
                file_path="x",
                file_size=5,
                mime_type="text/markdown",
                user_id=user.id,
                status=DocumentStatus.QUEUED,
                source_info={
                    "type": "git",
                    "path": "b.md",
                    "git_import_job_id": job.id,
                },
            ),
        ]
    )
    test_db.commit()
    _age(test_db, job, 10)
    out, dispatch = _run(test_db, job, _workspace([("a.md", 5), ("b.md", 5)]))

    assert out["status"] == "succeeded"
    assert _docs(test_db, user).count() == 3  # a.md imported anew, b.md reused
    assert dispatch.call_count == 2  # new a.md + re-queued b.md
    reused = _docs(test_db, user).filter(Document.filename == "s2").one()
    assert reused.task_id == "celery-1"


def test_redelivered_running_job_resumes_without_duplicates(test_db, user):
    job = _job(test_db, user, ["a.md", "b.md"])
    job.status = "running"
    job.results = [{"path": "a.md", "status": "imported", "document_id": 1}]
    test_db.commit()
    _age(test_db, job, 10)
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


@pytest.mark.parametrize(
    "status, code",
    [(403, "documents_git_quota_exceeded"), (413, "documents_upload_failed")],
)
def test_rejection_on_entry_is_recorded_per_file(test_db, user, status, code):
    """Another upload took the last place after the check (EXAMCRAFT-440)."""
    job = _job(test_db, user, ["a.md", "b.md"])
    real = _FakeDocService.upload_document
    calls = []

    async def upload(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise HTTPException(status_code=status, detail="rejected")
        return await real(self, *args, **kwargs)

    with patch.object(_FakeDocService, "upload_document", upload):
        _run(test_db, job, _workspace([("a.md", 5), ("b.md", 5)]))
    assert [r.get("error_code") for r in job.results] == [code, None]
    assert job.status == "partial"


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
    stuck.processed_files = 1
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


def test_reaper_keeps_waiting_queued_jobs_but_fails_lost_ones(test_db, user):
    from tasks import maintenance_tasks

    waiting = _job(test_db, user, ["a.md"])
    lost = _job(test_db, user, ["b.md"])
    _age(test_db, waiting, 120)  # a busy worker may legitimately take this long
    _age(test_db, lost, 60 * 4)
    with (
        patch.object(maintenance_tasks, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
    ):
        maintenance_tasks.reap_stuck_git_import_jobs()
    test_db.refresh(waiting)
    test_db.refresh(lost)
    assert waiting.status == "queued"
    assert lost.status == "failed"


def test_reaper_beat_entry_and_routing():
    from celery_app import celery_app

    entry = celery_app.conf.beat_schedule["reap-stuck-git-import-jobs-every-5-minutes"]
    assert entry["task"] == "tasks.maintenance_tasks.reap_stuck_git_import_jobs"
    assert entry["schedule"] == 300
    routes = celery_app.conf.task_routes
    assert routes["tasks.maintenance_tasks.reap_stuck_git_import_jobs"]["queue"]


def test_counter_constraint_rejects_inconsistent_totals(test_db, user):
    from sqlalchemy.exc import IntegrityError

    job = _job(test_db, user, ["a.md"])
    job.processed_files = 2  # more than total_files and != imported + failed
    with pytest.raises(IntegrityError):
        test_db.commit()
    test_db.rollback()


def test_document_to_dict_exposes_git_source(test_db, user):
    doc = Document(
        filename="s",
        original_filename="a.md",
        file_path="x",
        file_size=1,
        mime_type="text/markdown",
        user_id=user.id,
        source_info={"type": "git", "path": "a.md"},
    )
    plain = Document(
        filename="s2",
        original_filename="b.md",
        file_path="x",
        file_size=1,
        mime_type="text/markdown",
        user_id=user.id,
    )
    test_db.add_all([doc, plain])
    test_db.commit()
    assert doc.to_dict()["source"] == {"type": "git", "path": "a.md"}
    assert plain.to_dict()["source"] is None


@pytest.fixture
def api_client(test_db, user):
    """TestClient over the documents router acting as ``user`` (HTTP + schema)."""
    from fastapi import FastAPI
    from fastapi.routing import APIRoute
    from fastapi.testclient import TestClient

    from api.documents import router
    from database import get_db

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: test_db
    for route in router.routes:
        if isinstance(route, APIRoute) and "/git/import" in route.path:
            for dep in route.dependant.dependencies:
                if dep.call is not get_db:
                    app.dependency_overrides[dep.call] = lambda: user
    return TestClient(app)


def test_http_start_and_poll_roundtrip(api_client, test_db, user):
    with patch("api.documents.import_git_files.apply_async") as dispatch:
        res = api_client.post(
            "/api/v1/documents/git/import",
            json={
                "url": "https://github.com/o/r",
                "paths": ["a.md", "a.md", "b.md"],
                "visibility": "institution",
            },
        )
    assert res.status_code == 202
    body = res.json()
    assert body["status"] == "queued" and body["total_files"] == 2
    assert body["results"] == []
    dispatch.assert_called_once()

    polled = api_client.get(f"/api/v1/documents/git/import/{body['id']}")
    assert polled.status_code == 200
    assert polled.json()["id"] == body["id"]


def test_http_poll_of_foreign_job_is_404(api_client, test_db, user):
    other = User(
        email="git-import-other@example.ch",
        first_name="O",
        last_name="T",
        institution_id=user.institution_id,
        status=UserStatus.ACTIVE.value,
    )
    test_db.add(other)
    test_db.commit()
    foreign = _job(test_db, other, ["a.md"])
    res = api_client.get(f"/api/v1/documents/git/import/{foreign.id}")
    assert res.status_code == 404


def test_http_rejects_unknown_status_shape_and_bad_path(api_client):
    res = api_client.post(
        "/api/v1/documents/git/import",
        json={"url": "https://github.com/o/r", "paths": ["../etc/passwd"]},
    )
    assert res.status_code == 422


def test_real_document_service_creates_document_from_git_file(test_db, user, tmp_path):
    """The task works with the real upload pipeline, not just the fake."""
    from services.document_service import DocumentService

    service = DocumentService(upload_dir=str(tmp_path))
    service.use_s3 = False
    job = _job(test_db, user, ["docs/readme.md"])

    @contextmanager
    def fake_open(url, limits=None):
        yield _workspace([("docs/readme.md", 9)])

    apply_async = MagicMock(return_value=SimpleNamespace(id="celery-1"))
    with (
        patch.object(task_mod, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch.object(task_mod, "open_repo", fake_open),
        patch.object(task_mod, "head_info", return_value=("main", "a" * 40)),
        patch.object(task_mod, "read_file", return_value=b"# Hello\n\nWorld\n"),
        patch.object(task_mod, "document_service", service),
        patch("tasks.document_tasks.process_document.apply_async", apply_async),
    ):
        out = task_mod.import_git_files.run(job.id)

    assert out["status"] == "succeeded"
    doc = _docs(test_db, user).one()
    assert doc.original_filename == "readme.md"
    assert doc.display_name == "docs/readme.md"
    assert doc.file_size == len(b"# Hello\n\nWorld\n")
    assert (tmp_path / doc.filename).read_bytes() == b"# Hello\n\nWorld\n"
    apply_async.assert_called_once()


def test_deleting_document_removes_provenance_from_job(test_db, user):
    """EXAMCRAFT-278: no repo path / document id survives in the job row."""
    from services.document_service import DocumentService

    job = _job(test_db, user, ["docs/a.md", "b.txt"])
    _run(test_db, job, _workspace([("docs/a.md", 5), ("b.txt", 5)]))
    docs = {d.original_filename: d for d in _docs(test_db, user).all()}
    gone, kept = docs["a.md"], docs["b.txt"]
    gone_id = gone.id

    assert DocumentService().delete_document(gone_id, test_db) is True

    test_db.refresh(job)
    assert test_db.get(Document, gone_id) is None
    assert job.selected_paths == ["b.txt"]
    assert all(r.get("document_id") != gone_id for r in job.results)
    assert "docs/a.md" not in str(job.results)
    # The other file keeps its provenance, the redacted entry its status.
    assert any(
        r.get("path") == "b.txt" and r.get("document_id") == kept.id
        for r in job.results
    )
    assert [r["status"] for r in job.results].count("imported") == 2

    # The status endpoint must still serialise the redacted entry.
    from api.documents import get_git_import

    out = asyncio.run(get_git_import(job.id, _req(), user, test_db))
    assert any(r.path is None and r.status == "imported" for r in out.results)


def test_deleting_document_of_running_job_keeps_job_paths(test_db, user):
    from services.document_service import DocumentService

    job = _job(test_db, user, ["docs/a.md"])
    _run(test_db, job, _workspace([("docs/a.md", 5)]))
    doc = _docs(test_db, user).one()
    job.status = "running"
    test_db.commit()

    assert DocumentService().delete_document(doc.id, test_db) is True

    test_db.refresh(job)
    assert job.selected_paths == ["docs/a.md"]


def test_scrub_failure_aborts_delete_before_file_removal(test_db, user):
    """Fail-closed: a failing scrub must not leave a deleted file behind."""
    from services.document_service import DocumentService

    job = _job(test_db, user, ["docs/a.md"])
    _run(test_db, job, _workspace([("docs/a.md", 5)]))
    doc = _docs(test_db, user).one()
    doc_id = doc.id

    svc = DocumentService()
    with (
        patch.object(
            DocumentService, "_scrub_git_import_job", side_effect=RuntimeError("boom")
        ),
        patch("services.document_service.os.remove") as remove,
        patch("services.document_service.os.path.exists", return_value=True),
    ):
        assert svc.delete_document(doc_id, test_db) is False

    remove.assert_not_called()
    assert test_db.get(Document, doc_id) is not None


def test_scrub_keeps_failed_entries_and_other_states(test_db, user):
    from services.document_service import DocumentService

    job = _job(test_db, user, ["docs/a.md", "bad.md"])
    _run(test_db, job, _workspace([("docs/a.md", 5), ("bad.md", 5)]))
    job.status = "partial"
    job.results = [
        *job.results,
        {"path": "bad.md", "status": "failed", "error_code": "x"},
    ]
    test_db.commit()
    doc = _docs(test_db, user).filter(Document.original_filename == "a.md").one()

    assert DocumentService().delete_document(doc.id, test_db) is True

    test_db.refresh(job)
    assert any(
        r.get("path") == "bad.md" and r["status"] == "failed" for r in job.results
    )
    assert not any(r.get("document_id") == doc.id for r in job.results)


@pytest.mark.parametrize(
    "info",
    [None, {"type": "upload"}, {"type": "git", "git_import_job_id": True}],
)
def test_scrub_ignores_documents_without_git_job(test_db, user, info):
    from services.document_service import DocumentService

    doc = Document(
        filename="f.txt",
        original_filename="f.txt",
        file_path="x",
        file_size=1,
        mime_type="text/plain",
        user_id=user.id,
        source_info=info,
    )
    test_db.add(doc)
    test_db.commit()

    DocumentService._scrub_git_import_job(doc, test_db)  # must not raise


def test_scrub_tolerates_missing_job_and_null_results(test_db, user):
    from services.document_service import DocumentService

    job = _job(test_db, user, ["a.md"])
    job.status = "succeeded"
    job.results = None
    doc = Document(
        filename="f.md",
        original_filename="f.md",
        file_path="x",
        file_size=1,
        mime_type="text/markdown",
        user_id=user.id,
        source_info={"type": "git", "git_import_job_id": job.id, "path": "a.md"},
    )
    test_db.add(doc)
    test_db.commit()
    DocumentService._scrub_git_import_job(doc, test_db)
    doc.source_info = {"type": "git", "git_import_job_id": 10**9, "path": "a.md"}
    DocumentService._scrub_git_import_job(doc, test_db)


def _finish(test_db, job, status, days, field="finished_at"):
    from datetime import datetime, timedelta, timezone

    job.status = status
    if status in ("succeeded", "partial", "failed"):
        job.processed_files = job.total_files
        job.imported_files = job.total_files if status != "failed" else 0
        job.failed_files = job.total_files - job.imported_files
    test_db.commit()
    test_db.query(GitImportJob).filter(GitImportJob.id == job.id).update(
        {field: datetime.now(timezone.utc) - timedelta(days=days)},
        synchronize_session=False,
    )
    test_db.commit()


def test_purge_deletes_finished_jobs_past_retention_only(test_db, user):
    from tasks import maintenance_tasks

    old = [_job(test_db, user, ["a.md"]) for _ in range(3)]
    for job, status in zip(old, ("succeeded", "partial", "failed")):
        _finish(test_db, job, status, 91)
    young = _job(test_db, user, ["b.md"])
    _finish(test_db, young, "succeeded", 89)
    running = _job(test_db, user, ["c.md"])
    _finish(test_db, running, "running", 200)
    queued = _job(test_db, user, ["d.md"])
    _age(test_db, queued, 60 * 24 * 200)
    keep = {young.id, running.id, queued.id}
    with (
        patch.object(maintenance_tasks, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
    ):
        assert maintenance_tasks.purge_finished_git_import_jobs() == {"deleted": 3}
        assert maintenance_tasks.purge_finished_git_import_jobs() == {"deleted": 0}
    left = {j.id for j in test_db.query(GitImportJob).all()}
    assert left == keep


def test_purge_falls_back_to_updated_at_without_finished_at(test_db, user):
    from tasks import maintenance_tasks

    job = _job(test_db, user, ["a.md"])
    _finish(test_db, job, "failed", 120, field="updated_at")
    assert job.finished_at is None
    with (
        patch.object(maintenance_tasks, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
    ):
        assert maintenance_tasks.purge_finished_git_import_jobs() == {"deleted": 1}


def test_purge_batches_through_all_expired_jobs(test_db, user):
    from tasks import maintenance_tasks

    for _ in range(5):
        _finish(test_db, _job(test_db, user, ["a.md"]), "succeeded", 100)
    with (
        patch.object(maintenance_tasks, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch.object(maintenance_tasks, "_GIT_IMPORT_PURGE_BATCH", 2),
    ):
        assert maintenance_tasks.purge_finished_git_import_jobs() == {"deleted": 5}


def test_purge_beat_entry_and_routing():
    from celery.schedules import crontab

    from celery_app import celery_app

    entry = celery_app.conf.beat_schedule["purge-finished-git-import-jobs-daily"]
    assert entry["task"] == "tasks.maintenance_tasks.purge_finished_git_import_jobs"
    assert entry["schedule"] == crontab(hour=3, minute=30)
    routes = celery_app.conf.task_routes
    route = routes["tasks.maintenance_tasks.purge_finished_git_import_jobs"]
    assert route["queue"] == "maintenance_processing"


def test_purge_retention_is_90_days_and_boundary_is_exact(test_db, user):
    from datetime import timedelta

    from tasks import maintenance_tasks

    assert maintenance_tasks.GIT_IMPORT_JOB_RETENTION == timedelta(days=90)
    just_inside = _job(test_db, user, ["a.md"])
    just_outside = _job(test_db, user, ["b.md"])
    margin = timedelta(minutes=5)
    retention = maintenance_tasks.GIT_IMPORT_JOB_RETENTION
    _finish(
        test_db, just_inside, "succeeded", (retention - margin).total_seconds() / 86400
    )
    _finish(
        test_db, just_outside, "succeeded", (retention + margin).total_seconds() / 86400
    )
    with (
        patch.object(maintenance_tasks, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
    ):
        assert maintenance_tasks.purge_finished_git_import_jobs() == {"deleted": 1}
    assert {j.id for j in test_db.query(GitImportJob).all()} == {just_inside.id}


def test_purge_prefers_finished_at_over_updated_at(test_db, user):
    from datetime import datetime, timedelta, timezone

    from tasks import maintenance_tasks

    recent_finish_old_update = _job(test_db, user, ["a.md"])
    _finish(test_db, recent_finish_old_update, "succeeded", 10)
    test_db.query(GitImportJob).filter(
        GitImportJob.id == recent_finish_old_update.id
    ).update(
        {"updated_at": datetime.now(timezone.utc) - timedelta(days=200)},
        synchronize_session=False,
    )
    no_finish_recent_update = _job(test_db, user, ["b.md"])
    _finish(test_db, no_finish_recent_update, "failed", 1, field="updated_at")
    stuck_running = _job(test_db, user, ["c.md"])
    stuck_running.status = "running"
    test_db.commit()
    _age(test_db, stuck_running, 60 * 24 * 200)  # reaper's job, not the purge's
    test_db.commit()
    with (
        patch.object(maintenance_tasks, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
    ):
        assert maintenance_tasks.purge_finished_git_import_jobs() == {"deleted": 0}
    assert test_db.query(GitImportJob).count() == 3


def test_purge_keeps_document_provenance(test_db, user):
    from tasks import maintenance_tasks

    job = _job(test_db, user, ["a.md"])
    _run(test_db, job, _workspace([("a.md", 5)]))
    doc = _docs(test_db, user).one()
    _finish(test_db, job, "succeeded", 100)
    with (
        patch.object(maintenance_tasks, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
    ):
        assert maintenance_tasks.purge_finished_git_import_jobs() == {"deleted": 1}
    test_db.refresh(doc)
    assert doc.source_info["path"] == "a.md"


def test_purge_failure_rolls_back_and_reraises(test_db, user):
    from tasks import maintenance_tasks

    for _ in range(3):
        _finish(test_db, _job(test_db, user, ["a.md"]), "succeeded", 100)
    real_commit = test_db.commit
    calls = {"n": 0}

    def flaky_commit():
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("db gone")
        real_commit()

    with (
        patch.object(maintenance_tasks, "SessionLocal", return_value=test_db),
        patch.object(maintenance_tasks, "_GIT_IMPORT_PURGE_BATCH", 2),
        patch.object(test_db, "commit", side_effect=flaky_commit),
        patch.object(test_db, "close") as close,
    ):
        with pytest.raises(RuntimeError, match="db gone"):
            maintenance_tasks.purge_finished_git_import_jobs()
    close.assert_called_once()
    assert test_db.query(GitImportJob).count() == 1
