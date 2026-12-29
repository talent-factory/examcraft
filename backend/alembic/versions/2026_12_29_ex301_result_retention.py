"""retention periods for student answers and grades (EXAMCRAFT-301)

``institutions``: answer and grade retention in days (NULL = system default)
and the date before which nothing is deleted. ``attempts``: marker for emptied
answers.

Existing institutions get a start date 60 days after this migration, so they
can be informed and can export first. Until then the nightly run only counts.
The migration itself deletes nothing. New institutions have no start date;
their results are protected for 90 days after import anyway.

`lock_timeout`: the columns are nullable and added instantly, but waiting for a
running transaction would block the tables for everyone else. 5 s fails instead.

Revision ID: ex301_result_retention
Revises: ex73_job_error_code
Create Date: 2026-12-29 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "ex301_result_retention"
down_revision: Union[str, None] = "ex73_job_error_code"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_LOCK_TIMEOUT = "5s"


def upgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
    op.add_column(
        "institutions", sa.Column("answer_retention_days", sa.Integer(), nullable=True)
    )
    op.add_column(
        "institutions", sa.Column("grade_retention_days", sa.Integer(), nullable=True)
    )
    op.add_column(
        "institutions",
        sa.Column("retention_active_from", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "ck_institutions_answer_retention_range",
        "institutions",
        "answer_retention_days BETWEEN 90 AND 1825",
    )
    op.create_check_constraint(
        "ck_institutions_grade_retention_range",
        "institutions",
        "grade_retention_days BETWEEN 90 AND 1825",
    )
    op.create_check_constraint(
        "ck_institutions_grade_retention_not_shorter",
        "institutions",
        "grade_retention_days >= answer_retention_days",
    )
    op.add_column(
        "attempts",
        sa.Column("answers_purged_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        "UPDATE institutions SET retention_active_from = now() + interval '60 days'"
    )


def downgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
    op.drop_column("attempts", "answers_purged_at")
    op.drop_constraint(
        "ck_institutions_grade_retention_not_shorter", "institutions", type_="check"
    )
    op.drop_constraint(
        "ck_institutions_grade_retention_range", "institutions", type_="check"
    )
    op.drop_constraint(
        "ck_institutions_answer_retention_range", "institutions", type_="check"
    )
    op.drop_column("institutions", "retention_active_from")
    op.drop_column("institutions", "grade_retention_days")
    op.drop_column("institutions", "answer_retention_days")
