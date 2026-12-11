"""Tabelle pending_prompt_vector_deletions für Prompt-Vektor-Löschung (EXAMCRAFT-299)

Rein additiv: neue Tabelle, keine bestehenden Daten betroffen. Sie hält die
Prompt-IDs, deren Qdrant-Vektoren nach einer Konto-Löschung noch entfernt
werden müssen (Art. 17 DSGVO), bis ein Celery-Job die Löschung bestätigt hat.

Revision ID: ex299_pending_prompt_vec
Revises: ex298_pending_vec_del
Create Date: 2026-12-11 15:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "ex299_pending_prompt_vec"
down_revision: Union[str, None] = "ex298_pending_vec_del"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "pending_prompt_vector_deletions" in inspector.get_table_names():
        return
    op.create_table(
        "pending_prompt_vector_deletions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("prompt_id", sa.String(36), nullable=False),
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
        "ix_pending_prompt_vector_deletions_id",
        "pending_prompt_vector_deletions",
        ["id"],
    )
    op.create_index(
        "ix_pending_prompt_vector_deletions_prompt_id",
        "pending_prompt_vector_deletions",
        ["prompt_id"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_table("pending_prompt_vector_deletions")
