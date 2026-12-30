"""documents used for a portfolio phase grading (EXAMCRAFT-404)

``portfolio_phase_results.used_documents``: path of every document whose text
was in the prompt, and whether it was there completely or as an excerpt. NULL
means "not recorded": phases graded before this migration, which cannot be
reconstructed. No data is changed or deleted.

`lock_timeout`: the column is nullable and added instantly, but waiting for a
running transaction would block the table for everyone else. 5 s fails instead.

Revision ID: ex404_used_documents
Revises: ex301_retention_notices
Create Date: 2026-12-30 09:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "ex404_used_documents"
down_revision: Union[str, None] = "ex301_retention_notices"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_LOCK_TIMEOUT = "5s"


def upgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
    op.add_column(
        "portfolio_phase_results",
        sa.Column("used_documents", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
    op.drop_column("portfolio_phase_results", "used_documents")
