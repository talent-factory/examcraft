"""Tabelle regrade_jobs für die asynchrone Neubewertung nach Re-Pin (EXAMCRAFT-214)

Pro Re-Pin einer Prüfungsposition mit Abgaben liegt eine Zeile, die den Lauf
der Celery-Neubewertung verfolgt (Status, Zähler, Fehlerprotokoll). Rein
additiv (neue Tabelle, keine bestehenden Daten betroffen).

Revision ID: ex214_regrade_jobs
Revises: ex207_drop_qr_content
Create Date: 2026-11-29 20:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "ex214_regrade_jobs"
down_revision: Union[str, None] = "ex207_drop_qr_content"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if "regrade_jobs" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "regrade_jobs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "institution_id",
            sa.Integer(),
            sa.ForeignKey("institutions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "exam_id",
            sa.Integer(),
            sa.ForeignKey("exams.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "exam_question_id",
            sa.Integer(),
            sa.ForeignKey("exam_questions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("from_version_id", sa.Integer(), nullable=True),
        sa.Column("to_version_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="queued"),
        sa.Column("regraded_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("answers_failed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_log", sa.JSON(), nullable=True),
        sa.Column(
            "triggered_by",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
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
            name="check_regrade_job_status",
        ),
        sa.CheckConstraint(
            "regraded_count >= 0 AND answers_failed >= 0",
            name="check_regrade_job_counters",
        ),
    )
    op.create_index("ix_regrade_jobs_id", "regrade_jobs", ["id"])
    op.create_index(
        "ix_regrade_jobs_institution_id", "regrade_jobs", ["institution_id"]
    )
    op.create_index("ix_regrade_jobs_exam_id", "regrade_jobs", ["exam_id"])
    op.create_index(
        "ix_regrade_jobs_exam_question_id", "regrade_jobs", ["exam_question_id"]
    )
    op.create_index(
        "ix_regrade_jobs_eq_status", "regrade_jobs", ["exam_question_id", "status"]
    )


def downgrade() -> None:
    op.drop_table("regrade_jobs")
