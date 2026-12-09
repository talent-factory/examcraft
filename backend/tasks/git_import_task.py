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
import time
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from starlette.datastructures import UploadFile

from celery.exceptions import SoftTimeLimitExceeded

from celery_app import celery_app
from database import SessionLocal
from models.auth import User
from models.document import Document, DocumentStatus, DocumentVisibility
from models.git_import_job import GitImportJob
from services.audit_service import AuditService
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


def _target_error(db, user, job: GitImportJob) -> str | None:
    """Re-check at run time what the endpoint validated at request time.

    The job may wait in the queue while the user is deactivated, loses the
    institution or leaves the team's org unit, so the visibility target is
    authorised again before any document is created.
    """
    from models.auth import UserStatus
    from services.org_unit_service import get_user_accessible_org_unit_ids

    if user is None or user.status != UserStatus.ACTIVE.value:
        return "documents_upload_failed"
    if job.visibility == "institution" and not user.institution_id:
        return "documents_visibility_no_institution"
    if job.visibility == "team":
        accessible = (
            get_user_accessible_org_unit_ids(db, user.id, user.institution_id)
            if user.institution_id
            else set()
        )
        if job.org_unit_id is None or job.org_unit_id not in accessible:
            return "documents_visibility_invalid_org_unit"
    return None


def _import_one(db, job: GitImportJob, ws: RepoWorkspace, path, entries, meta) -> dict:
    """Create one document for ``path``; returns its result entry."""
    from tasks.document_tasks import process_document, run_async
    from utils.tenant_utils import SubscriptionLimits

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
        logger.error("git import %s: user %s no longer exists", job.id, job.user_id)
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
        if exc.status_code not in (402, 403, 413, 429):
            logger.error(
                "git import %s: limit check failed for %s (%s)",
                job.id,
                path,
                exc.status_code,
            )
            return {
                "path": path,
                "status": "failed",
                "error_code": "documents_upload_failed",
            }
        logger.info(
            "git import %s: quota rejected %s (%s)", job.id, path, exc.status_code
        )
        return {
            "path": path,
            "status": "failed",
            "error_code": "documents_git_quota_exceeded",
        }

    try:
        content = read_file(ws, entry)
    except GitImportError as exc:
        logger.warning("git import %s: cannot read %s (%s)", job.id, path, exc.code)
        return {"path": path, "status": "failed", "error_code": exc.code}
    upload = UploadFile(file=io.BytesIO(content), filename=filename, size=len(content))
    document: Document = run_async(
        service.upload_document(file=upload, user_id=job.user_id, db=db)
    )
    # upload_document already committed the row (visibility 'private') and stored
    # the file; if the remaining steps fail, the row must not linger as a
    # half-set-up document that looks queued but never runs.
    try:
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
    except Exception:
        db.rollback()
        document.status = DocumentStatus.FAILED
        document.error_message = "git import: could not finish setup"
        db.commit()
        logger.exception(
            "git import %s: document %s for %s marked failed", job.id, document.id, path
        )
        raise
    try:
        AuditService.log_document_action(
            db,
            AuditService.ACTION_CREATE_DOCUMENT,
            job.user_id,
            document.id,
            additional_data={
                "source": "git",
                "repo_url": document.source_info["repo_url"],
                "commit_sha": meta[1],
                "path": path,
                "git_import_job_id": job.id,
                "task_id": task.id,
            },
        )
    except SoftTimeLimitExceeded:
        raise
    except Exception:  # the document exists; a lost audit row must not undo it
        db.rollback()
        logger.exception("git import %s: audit log failed for %s", job.id, path)
    return {"path": path, "status": "imported", "document_id": document.id}


# Soft limit is 1500 s; stop starting new files a bit earlier.
_OWN_TIME_BUDGET_SECONDS = 1400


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
        error = _target_error(db, db.get(User, job.user_id), job)
        if error:
            _fail_job(db, job, error)
            return {"job_id": job_id, "status": "failed"}
        job.status = "running"
        job.started_at = _now()
        db.commit()

        # Redelivery (acks_late) of a job that already made progress resumes
        # after the recorded files instead of importing them a second time.
        results: list[dict] = list(job.results or [])
        done = {r["path"] for r in results}
        try:
            with open_repo(job.repo_url) as ws:
                meta = head_info(ws)
                job.branch, job.commit_sha = meta
                job.repo_url = f"https://github.com/{ws.owner}/{ws.repo}"
                db.commit()
                entries = {f.path: f for f in ws.files}
                started = time.monotonic()
                for path in job.selected_paths:
                    if path in done:
                        continue
                    # Upload code converts SoftTimeLimitExceeded into a plain
                    # error, so also stop on our own clock before the hard limit.
                    if time.monotonic() - started > _OWN_TIME_BUDGET_SECONDS:
                        raise SoftTimeLimitExceeded()
                    try:
                        result = _import_one(db, job, ws, path, entries, meta)
                    except SoftTimeLimitExceeded:
                        raise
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
        except SoftTimeLimitExceeded:
            db.rollback()
            _fail_job(db, job, "documents_git_timeout", {"seconds": 1500})
            return {"job_id": job_id, "status": "failed"}
        except GitImportError as exc:
            logger.warning("git import %s failed: %s", job_id, exc.code)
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
