"""Celery task: import selected files of a public GitHub repo as documents.

EXAMCRAFT-275. The endpoint validates the request and creates a ``queued``
``GitImportJob``; this task clones the repo once (limits of EXAMCRAFT-274
apply), turns every selected file into a regular document and dispatches the
normal ``process_document`` task for it (chunking + embedding as for an
upload). A failing file is recorded in ``job.results`` and never stops the
others.
"""

from __future__ import annotations

import io
import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from starlette.datastructures import UploadFile

from celery_app import celery_app
from database import SessionLocal
from models.document import Document, DocumentStatus, DocumentVisibility
from models.git_import_job import GitImportJob
from services.document_service import DocumentService, document_service
from services.git_import_service import (
    GitImportError,
    RepoWorkspace,
    head_info,
    open_repo,
    read_file,
)

logger = logging.getLogger(__name__)

_TERMINAL = ("succeeded", "partial", "failed")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _fail_job(db, job: GitImportJob, code: str, params: dict | None = None) -> None:
    job.status = "failed"
    job.error_code = code
    job.error_params = params or {}
    job.finished_at = _now()
    db.commit()


def _import_one(db, job: GitImportJob, ws: RepoWorkspace, path, entries, meta) -> dict:
    """Create one document for ``path``; returns its result entry."""
    from tasks.document_tasks import process_document, run_async
    from utils.tenant_utils import SubscriptionLimits
    from models.auth import User

    entry = entries.get(path)
    if entry is None:
        return {
            "path": path,
            "status": "failed",
            "error_code": "documents_git_file_missing",
        }
    if entry.too_large:
        return {
            "path": path,
            "status": "failed",
            "error_code": "documents_git_file_too_large",
        }

    user = db.get(User, job.user_id)
    if user is None:
        return {
            "path": path,
            "status": "failed",
            "error_code": "documents_upload_failed",
        }

    filename = path.rsplit("/", 1)[-1]
    service: DocumentService = document_service
    if not service._is_supported_format(filename):
        return {
            "path": path,
            "status": "failed",
            "error_code": "documents_git_file_unsupported",
        }

    try:
        SubscriptionLimits.check_document_limit(user.institution, db, user=user)
        SubscriptionLimits.check_storage_limit(
            user.institution, db, entry.size, user=user
        )
    except HTTPException as exc:
        db.rollback()
        logger.info(
            "git import %s: quota rejected %s (%s)", job.id, path, exc.status_code
        )
        return {
            "path": path,
            "status": "failed",
            "error_code": "documents_git_quota_exceeded",
        }

    content = read_file(ws, entry)
    upload = UploadFile(file=io.BytesIO(content), filename=filename, size=len(content))
    document: Document = run_async(
        service.upload_document(file=upload, user_id=job.user_id, db=db)
    )
    document.display_name = path[-255:]
    document.institution_id = user.institution_id
    document.visibility = DocumentVisibility(job.visibility)
    document.org_unit_id = job.org_unit_id if job.visibility == "team" else None
    document.source_info = {
        "type": "git",
        "repo_url": f"https://github.com/{ws.owner}/{ws.repo}",
        "branch": meta[0],
        "commit_sha": meta[1],
        "path": path,
    }
    document.status = DocumentStatus.QUEUED
    db.commit()
    task = process_document.apply_async(args=[str(document.id), str(job.user_id)])
    document.task_id = task.id
    db.commit()
    return {"path": path, "status": "imported", "document_id": document.id}


@celery_app.task(
    bind=True,
    name="tasks.git_import_task.import_git_files",
    acks_late=True,
    soft_time_limit=1500,
    time_limit=1800,
)
def import_git_files(self, job_id: int) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    db = SessionLocal()
    try:
        job = db.get(GitImportJob, job_id)
        if job is None or job.status in _TERMINAL:
            return {"job_id": job_id, "status": job.status if job else "missing"}
        job.status = "running"
        job.started_at = _now()
        db.commit()

        results: list[dict] = []
        try:
            with open_repo(job.repo_url) as ws:
                meta = head_info(ws)
                job.branch, job.commit_sha = meta
                job.repo_url = f"https://github.com/{ws.owner}/{ws.repo}"
                db.commit()
                entries = {f.path: f for f in ws.files}
                for path in job.selected_paths:
                    try:
                        result = _import_one(db, job, ws, path, entries, meta)
                    except Exception:  # one bad file must not stop the rest
                        db.rollback()
                        logger.exception("git import %s: file %s failed", job.id, path)
                        result = {
                            "path": path,
                            "status": "failed",
                            "error_code": "documents_upload_failed",
                        }
                    results.append(result)
                    job.results = list(results)
                    job.processed_files = len(results)
                    job.imported_files = sum(r["status"] == "imported" for r in results)
                    job.failed_files = len(results) - job.imported_files
                    db.commit()
        except GitImportError as exc:
            db.rollback()
            _fail_job(db, job, exc.code, exc.params)
            return {"job_id": job_id, "status": "failed"}
        except Exception:
            db.rollback()
            logger.exception("git import %s failed", job_id)
            _fail_job(db, job, "documents_git_clone_failed")
            return {"job_id": job_id, "status": "failed"}

        job.status = (
            "succeeded"
            if job.failed_files == 0
            else ("partial" if job.imported_files else "failed")
        )
        job.finished_at = _now()
        db.commit()
        return {"job_id": job_id, "status": job.status}
    finally:
        db.close()
