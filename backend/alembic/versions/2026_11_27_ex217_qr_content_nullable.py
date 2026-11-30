"""question_reviews: Inhaltsspalten nullable (EXAMCRAFT-217)

Vorbereitung für EXAMCRAFT-207: Der Code soll die Inhaltsspalten von
``question_reviews`` nicht mehr schreiben (der Inhalt lebt in
``question_versions``). Damit neue Zeilen ohne diese Werte angelegt werden
können, müssen die vier NOT-NULL-Spalten nullable werden. Rein additiv und
rückwärtskompatibel: bestehende Zeilen bleiben unverändert, alter Code
schreibt die Spalten weiterhin.

Downgrade: Zeilen ohne Wert erhalten den Inhalt der neuesten Version, bevor
NOT NULL wiederhergestellt wird. Zeilen ohne Version brechen den Downgrade
mit klarer Fehlermeldung ab (kein stilles Erfinden von Inhalt).

Revision ID: ex217_qr_content_null
Revises: ex8_exam_exported_at
Create Date: 2026-11-27 15:40:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "ex217_qr_content_null"
down_revision: Union[str, None] = "ex8_exam_exported_at"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS = (
    ("question_text", sa.Text()),
    ("question_type", sa.String(50)),
    ("difficulty", sa.String(20)),
    ("topic", sa.String(200)),
)


def upgrade() -> None:
    for name, type_ in _COLUMNS:
        op.alter_column("question_reviews", name, existing_type=type_, nullable=True)


def downgrade() -> None:
    for name, _ in _COLUMNS:
        op.execute(
            f"UPDATE question_reviews qr SET {name} = v.{name} "
            "FROM question_versions v "
            f"WHERE qr.{name} IS NULL AND v.question_id = qr.id "
            "AND v.version_number = (SELECT MAX(version_number) "
            "FROM question_versions WHERE question_id = qr.id)"
        )
    missing = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT count(*) FROM question_reviews WHERE "
                + " OR ".join(f"{name} IS NULL" for name, _ in _COLUMNS)
            )
        )
        .scalar_one()
    )
    if missing:
        raise RuntimeError(
            f"Downgrade abgebrochen: {missing} Zeilen in question_reviews haben "
            "keinen Inhalt und keine Version zum Zurückschreiben (EXAMCRAFT-217)."
        )
    for name, type_ in _COLUMNS:
        op.alter_column("question_reviews", name, existing_type=type_, nullable=False)
