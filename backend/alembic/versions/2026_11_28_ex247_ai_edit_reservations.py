"""Tabelle ai_edit_reservations für den Reservations-Sweep (EXAMCRAFT-247)

Pro gebuchtem KI-Kontingentplatz liegt eine Zeile, solange die Anfrage läuft.
Ein Celery-Beat-Sweep gibt Plätze zurück, deren Anfrage nie zu Ende kam.
Rein additiv (neue Tabelle, keine bestehenden Daten betroffen).

Revision ID: ex247_ai_edit_reserv
Revises: ex217_qr_content_null
Create Date: 2026-11-28 21:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "ex247_ai_edit_reserv"
down_revision: Union[str, None] = "ex217_qr_content_null"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if "ai_edit_reservations" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "ai_edit_reservations",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "institution_id",
            sa.Integer(),
            sa.ForeignKey("institutions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_ai_edit_reservations_institution_id",
        "ai_edit_reservations",
        ["institution_id"],
    )
    op.create_index(
        "ix_ai_edit_reservations_created_at",
        "ai_edit_reservations",
        ["created_at"],
    )


def downgrade() -> None:
    op.drop_table("ai_edit_reservations")
