"""Review-Workflow der Fragen-Version: Zeiger und Versionsbezug (EXAMCRAFT-189)

- ``question_reviews.current_approved_version_id``: die aktuell gültige
  genehmigte Version (NULL, solange keine genehmigt ist oder nach dem
  Zurückziehen der aktuellen; kein Fallback auf ältere Versionen).
- ``review_history.version_id`` / ``review_comments.version_id``: Bezug auf die
  Version; NULL für Einträge, die die Frage als Ganzes betreffen, sowie für alle
  Einträge vor EXAMCRAFT-189 (kein Backfill).
- Backfill: ``current_approved_version_id`` nur für Fragen mit genehmigter
  Version 1; ``reviewed_by``/``reviewed_at`` werden bei allen Versionen im Status
  ``pending`` geleert (Invariante: ``pending`` hat keinen Reviewer; betrifft vor
  allem die in EXAMCRAFT-192 von ``edited`` zu ``pending`` überführten Zeilen).

Additiv bis auf das Leeren von ``reviewed_by``/``reviewed_at`` bei ``pending``;
das Downgrade stellt diese Werte nicht wieder her. Die Altspalten von
``question_reviews`` bleiben unverändert.

Revision ID: ec189_review_workflow
Revises: ec192_question_versions
Create Date: 2026-11-23 09:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "ec189_review_workflow"
down_revision: Union[str, None] = "ec192_question_versions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "question_reviews",
        sa.Column("current_approved_version_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        "fk_question_reviews_current_approved_version_id",
        "question_reviews",
        "question_versions",
        ["current_approved_version_id"],
        ["id"],
        ondelete="SET NULL",
    )

    for table, fk_name in (
        ("review_history", "fk_review_history_version_id"),
        ("review_comments", "fk_review_comments_version_id"),
    ):
        op.add_column(table, sa.Column("version_id", sa.Integer(), nullable=True))
        op.create_index(f"ix_{table}_version_id", table, ["version_id"])
        op.create_foreign_key(
            fk_name,
            table,
            "question_versions",
            ["version_id"],
            ["id"],
            ondelete="CASCADE",
        )

    op.execute(
        """
        UPDATE question_reviews qr
        SET current_approved_version_id = qv.id
        FROM question_versions qv
        WHERE qv.question_id = qr.id
          AND qv.version_number = 1
          AND qv.review_status = 'approved'
        """
    )
    op.execute(
        """
        UPDATE question_versions
        SET reviewed_by = NULL, reviewed_at = NULL
        WHERE review_status = 'pending'
        """
    )


def downgrade() -> None:
    for table, fk_name in (
        ("review_comments", "fk_review_comments_version_id"),
        ("review_history", "fk_review_history_version_id"),
    ):
        op.drop_constraint(fk_name, table, type_="foreignkey")
        op.drop_index(f"ix_{table}_version_id", table_name=table)
        op.drop_column(table, "version_id")
    op.drop_constraint(
        "fk_question_reviews_current_approved_version_id",
        "question_reviews",
        type_="foreignkey",
    )
    op.drop_column("question_reviews", "current_approved_version_id")
