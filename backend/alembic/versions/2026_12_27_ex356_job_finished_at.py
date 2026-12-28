"""add finished_at to question_generation_jobs (EXAMCRAFT-356)

`/active-tasks` measured its window for finished jobs from `created_at`. Since a
queued job is given up only after 3 hours (EXAMCRAFT-55), a job that failed or
succeeded after a long wait was already outside that window and never appeared in
the generation panel again. The window is now measured from `finished_at`.

Existing rows keep NULL: when they finished is not recorded. Readers fall back to
`created_at`, which is the previous behaviour.

`lock_timeout`: adding a nullable column is instant, but waits for running
transactions on the table and blocks new ones meanwhile. After 5 s the attempt
fails and `docker-entrypoint.sh` retries it.

Revision ID: ex356_job_finished_at
Revises: ex386_close_wizard_sessions
Create Date: 2026-12-27 22:30:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "ex356_job_finished_at"
down_revision: Union[str, None] = "ex386_close_wizard_sessions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_LOCK_TIMEOUT = "5s"


def upgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
    op.add_column(
        "question_generation_jobs",
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
    op.drop_column("question_generation_jobs", "finished_at")
