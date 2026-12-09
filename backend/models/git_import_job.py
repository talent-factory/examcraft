"""GitImportJob: lifecycle of one Git repository import (EXAMCRAFT-275).

The import endpoint creates the row (``queued``) and dispatches a Celery task
that clones the repository and turns each selected file into a document. The
client polls the row: ``results`` holds one entry per selected file, so a bad
file is visible without aborting the rest.
"""

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.sql import func

from database import Base

GIT_IMPORT_STATUSES = ("queued", "running", "succeeded", "partial", "failed")


class GitImportJob(Base):
    __tablename__ = "git_import_jobs"

    id = Column(Integer, primary_key=True, index=True)
    # Deleting the user removes the job with it (account deletion / GDPR).
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    repo_url = Column(String(500), nullable=False)
    # Filled by the task once the clone exists (snapshot of what was imported).
    branch = Column(String(255), nullable=True)
    commit_sha = Column(String(64), nullable=True)

    # Target visibility, validated by the endpoint like the upload.
    visibility = Column(String(20), nullable=False, server_default="private")
    # Job history must not block deleting the org unit (SET NULL, unlike the
    # content tables, where the FK deliberately rejects the delete).
    org_unit_id = Column(
        Integer, ForeignKey("org_units.id", ondelete="SET NULL"), nullable=True
    )

    status = Column(String(20), nullable=False, server_default="queued")
    total_files = Column(Integer, nullable=False, server_default="0")
    processed_files = Column(Integer, nullable=False, server_default="0")
    imported_files = Column(Integer, nullable=False, server_default="0")
    failed_files = Column(Integer, nullable=False, server_default="0")
    # [{"path", "status": "imported"|"failed", "document_id", "error_code"}]
    results = Column(JSON, nullable=True)
    # Selected paths, kept so the task is idempotent across retries.
    selected_paths = Column(JSON, nullable=False)
    # Job-level failure (clone/limits); per-file failures live in ``results``.
    error_code = Column(String(100), nullable=True)
    error_params = Column(JSON, nullable=True)
    error_detail = Column(Text, nullable=True)

    started_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    __table_args__ = (
        CheckConstraint(
            "status IN (" + ", ".join(f"'{s}'" for s in GIT_IMPORT_STATUSES) + ")",
            name="check_git_import_job_status",
        ),
        CheckConstraint(
            "processed_files >= 0 AND imported_files >= 0 AND failed_files >= 0 "
            "AND processed_files = imported_files + failed_files "
            "AND processed_files <= total_files",
            name="check_git_import_job_counters",
        ),
    )
