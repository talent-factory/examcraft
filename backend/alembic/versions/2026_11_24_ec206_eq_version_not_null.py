"""exam_questions.question_version_id auf NOT NULL (EXAMCRAFT-206)

Das Backfill lief in ``ec192_question_versions``; seit EXAMCRAFT-198 pinnt jede
neue Prüfungsposition ihre Version. Die Migration zählt vorab Positionen ohne
Version und bricht mit einer klaren Meldung ab, wenn welche existieren
(bewusst kein stilles Nachpinnen).

Downgrade: zurück auf nullable.

Revision ID: ec206_eq_version_not_null
Revises: ec189_review_workflow
Create Date: 2026-11-24 20:45:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "ec206_eq_version_not_null"
down_revision: Union[str, None] = "ec189_review_workflow"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    missing = bind.execute(
        sa.text("SELECT count(*) FROM exam_questions WHERE question_version_id IS NULL")
    ).scalar_one()
    if missing:
        sample = bind.execute(
            sa.text(
                "SELECT id, question_id FROM exam_questions "
                "WHERE question_version_id IS NULL ORDER BY id LIMIT 10"
            )
        ).all()
        raise RuntimeError(
            f"{missing} Prüfungsposition(en) in exam_questions ohne "
            "question_version_id: Migration abgebrochen (kein stilles "
            "Nachpinnen). Beispiele (exam_questions.id, question_id): "
            f"{[tuple(r) for r in sample]}. Reparatur: für die betroffenen "
            "Fragen Version 1 anlegen (siehe Backfill in "
            "ec192_question_versions) und die Positionen darauf pinnen, "
            "dann erneut migrieren."
        )
    op.alter_column(
        "exam_questions",
        "question_version_id",
        existing_type=sa.Integer(),
        nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "exam_questions",
        "question_version_id",
        existing_type=sa.Integer(),
        nullable=True,
    )
