"""add error_code to question_generation_jobs (EXAMCRAFT-73)

The reason of a failed generation was only stored in Celery's result, which
expires after 24 hours. The API error code is now kept on the job row, so
`GET /rag/tasks/{id}/result` can still name it.

Existing rows keep NULL: their reason is not recorded. Readers then fall back to
the generic message, which is the previous behaviour.

`lock_timeout`: adding a nullable column is instant, but waits for running
transactions on the table and blocks new ones meanwhile. After 5 s the attempt
fails instead of blocking the table.

Revision ID: ex73_job_error_code
Revises: ex390_restrict_old_versions
Create Date: 2026-12-28 14:30:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "ex73_job_error_code"
down_revision: Union[str, None] = "ex390_restrict_old_versions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_LOCK_TIMEOUT = "5s"


def upgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
    op.add_column(
        "question_generation_jobs",
        sa.Column("error_code", sa.String(length=100), nullable=True),
    )


def downgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
    op.drop_column("question_generation_jobs", "error_code")
