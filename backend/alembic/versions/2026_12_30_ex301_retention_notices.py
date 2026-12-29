"""emails to institution admins about result retention (EXAMCRAFT-301)

``retention_notices``: who got which email, so that nobody gets it twice.
``institutions.retention_announcement``: the institution existed when the
retention periods were introduced and gets the one-time announcement.
``retention_active_from`` alone cannot tell, shortening a period sets it too.

`lock_timeout`: the foreign keys lock ``users`` and ``institutions`` briefly.
Waiting for a running transaction would block both for everyone else.

Revision ID: ex301_retention_notices
Revises: ex301_result_retention
Create Date: 2026-12-30 08:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "ex301_retention_notices"
down_revision: Union[str, None] = "ex301_result_retention"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_LOCK_TIMEOUT = "5s"


def upgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
    op.create_table(
        "retention_notices",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "institution_id",
            sa.Integer(),
            sa.ForeignKey("institutions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("period", sa.String(7), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "institution_id",
            "user_id",
            "kind",
            "period",
            name="uq_retention_notices_once",
        ),
        sa.CheckConstraint(
            "kind IN ('announcement', 'expiry')", name="ck_retention_notices_kind"
        ),
        sa.CheckConstraint(
            "status IN ('sending', 'sent', 'failed', 'unknown')",
            name="ck_retention_notices_status",
        ),
    )
    op.create_index("ix_retention_notices_user_id", "retention_notices", ["user_id"])
    op.add_column(
        "institutions",
        sa.Column(
            "retention_announcement",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )
    op.execute(
        "UPDATE institutions SET retention_announcement = true "
        "WHERE retention_active_from IS NOT NULL"
    )


def downgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
    op.drop_column("institutions", "retention_announcement")
    op.drop_table("retention_notices")
