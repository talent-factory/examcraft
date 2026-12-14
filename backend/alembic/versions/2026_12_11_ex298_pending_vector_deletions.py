"""Tabelle pending_vector_deletions für Qdrant-Löschung mit Retry (EXAMCRAFT-298)

Rein additiv: neue Tabelle, keine bestehenden Daten betroffen. Sie hält die
Dokument-IDs, deren Qdrant-Chunks nach einer Konto-Löschung noch entfernt
werden müssen (Art. 17 DSGVO), bis ein Celery-Job die Löschung bestätigt hat.

Revision ID: ex298_pending_vec_del
Revises: ex36_clear_legacy_avatar_url
Create Date: 2026-12-11 12:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "ex298_pending_vec_del"
down_revision: Union[str, None] = "ex36_clear_legacy_avatar_url"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "pending_vector_deletions" in inspector.get_table_names():
        return
    op.create_table(
        "pending_vector_deletions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("document_id", sa.Integer(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_pending_vector_deletions_id", "pending_vector_deletions", ["id"]
    )
    op.create_index(
        "ix_pending_vector_deletions_document_id",
        "pending_vector_deletions",
        ["document_id"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_table("pending_vector_deletions")
