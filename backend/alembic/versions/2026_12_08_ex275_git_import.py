"""Git-Import: Tabelle git_import_jobs und documents.source_info (EXAMCRAFT-275)

Rein additiv: neue Tabelle für den asynchronen Import gewählter Repo-Dateien
und eine nullable JSON-Spalte für die Herkunft (Repo-URL, Branch, Commit-SHA,
Pfad) pro Dokument. Keine bestehenden Daten betroffen, keine Sperren über das
übliche ADD COLUMN hinaus.

Revision ID: ex275_git_import
Revises: ex214_regrade_jobs
Create Date: 2026-12-08 21:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "ex275_git_import"
down_revision: Union[str, None] = "ex214_regrade_jobs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())

    if "source_info" not in {c["name"] for c in inspector.get_columns("documents")}:
        op.add_column("documents", sa.Column("source_info", sa.JSON(), nullable=True))

    if "git_import_jobs" in inspector.get_table_names():
        return
    op.create_table(
        "git_import_jobs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("repo_url", sa.String(500), nullable=False),
        sa.Column("branch", sa.String(255), nullable=True),
        sa.Column("commit_sha", sa.String(64), nullable=True),
        sa.Column(
            "visibility", sa.String(20), nullable=False, server_default="private"
        ),
        sa.Column(
            "org_unit_id",
            sa.Integer(),
            sa.ForeignKey("org_units.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("status", sa.String(20), nullable=False, server_default="queued"),
        sa.Column("total_files", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("processed_files", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("imported_files", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_files", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("results", sa.JSON(), nullable=True),
        sa.Column("selected_paths", sa.JSON(), nullable=False),
        sa.Column("error_code", sa.String(100), nullable=True),
        sa.Column("error_params", sa.JSON(), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'partial', 'failed')",
            name="check_git_import_job_status",
        ),
        sa.CheckConstraint(
            "processed_files >= 0 AND imported_files >= 0 AND failed_files >= 0 "
            "AND processed_files = imported_files + failed_files "
            "AND processed_files <= total_files",
            name="check_git_import_job_counters",
        ),
    )
    op.create_index("ix_git_import_jobs_id", "git_import_jobs", ["id"])
    op.create_index("ix_git_import_jobs_user_id", "git_import_jobs", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_git_import_jobs_user_id", table_name="git_import_jobs")
    op.drop_index("ix_git_import_jobs_id", table_name="git_import_jobs")
    op.drop_table("git_import_jobs")
    op.drop_column("documents", "source_info")
