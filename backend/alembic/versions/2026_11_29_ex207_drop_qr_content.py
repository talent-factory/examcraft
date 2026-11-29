"""question_reviews: alte Inhaltsspalten entfernen (EXAMCRAFT-207)

Der Inhalt einer Frage lebt in ``question_versions``. Die 18 Inhaltsspalten
von ``question_reviews`` werden seit EXAMCRAFT-217 nicht mehr geschrieben und
nicht mehr gelesen. Diese Migration entfernt sie samt Index auf ``exam_id`` und
``competency_id``, dem Fremdschlüssel auf ``competencies`` und dem
CHECK ``check_ln_level_range`` (PostgreSQL löscht diese mit der Spalte; die
Versionstabelle trägt eigene Gegenstücke).

Schutz: Die Migration bricht ab, solange eine Frage keine Version hat. Der
Inhalt solcher Zeilen ginge sonst unwiederbringlich verloren (EXAMCRAFT-211
hat alle bestehenden Fragen gesichert).

Achtung Produktion: ``AUTO_MIGRATE=true``, die Migration läuft beim Start
und ist destruktiv. Vorher ein Backup ziehen.

Downgrade: Die Spalten kommen nullable zurück, Index, Fremdschlüssel und CHECK
werden neu angelegt. Gefüllt wird aus der wirksamen Version (aktuell
genehmigte, sonst neueste).

Revision ID: ex207_drop_qr_content
Revises: ex247_ai_edit_reserv
Create Date: 2026-11-29 11:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "ex207_drop_qr_content"
down_revision: str | None = "ex247_ai_edit_reserv"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = (
    ("question_text", sa.Text()),
    ("question_type", sa.String(50)),
    ("options", sa.JSON()),
    ("correct_answer", sa.Text()),
    ("explanation", sa.Text()),
    ("difficulty", sa.String(20)),
    ("topic", sa.String(200)),
    ("language", sa.String(10)),
    ("source_chunks", sa.JSON()),
    ("source_documents", sa.JSON()),
    ("confidence_score", sa.Float()),
    ("bloom_level", sa.Integer()),
    ("estimated_time_minutes", sa.Integer()),
    ("quality_tier", sa.String(1)),
    ("competency_id", sa.Integer()),
    ("ln_level", sa.Integer()),
    ("generation_metadata", sa.JSON()),
    ("exam_id", sa.String(100)),
)


def upgrade() -> None:
    orphans = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT count(*) FROM question_reviews qr WHERE NOT EXISTS "
                "(SELECT 1 FROM question_versions v WHERE v.question_id = qr.id)"
            )
        )
        .scalar_one()
    )
    if orphans:
        raise RuntimeError(
            f"Migration abgebrochen: {orphans} Fragen in question_reviews haben "
            "keine Version, ihr Inhalt ginge verloren (EXAMCRAFT-207)."
        )
    for name, _ in _COLUMNS:
        op.drop_column("question_reviews", name)


def downgrade() -> None:
    for name, type_ in _COLUMNS:
        op.add_column("question_reviews", sa.Column(name, type_, nullable=True))
    effective = (
        "COALESCE(qr.current_approved_version_id, "
        "(SELECT id FROM question_versions WHERE question_id = qr.id "
        "ORDER BY version_number DESC LIMIT 1))"
    )
    assignments = ", ".join(f"{name} = v.{name}" for name, _ in _COLUMNS)
    op.execute(
        f"UPDATE question_reviews qr SET {assignments} "
        f"FROM question_versions v WHERE v.id = {effective}"
    )
    op.create_index(
        "ix_question_reviews_exam_id", "question_reviews", ["exam_id"], unique=False
    )
    op.create_index(
        "ix_question_reviews_competency_id",
        "question_reviews",
        ["competency_id"],
        unique=False,
    )
    op.create_foreign_key(
        "fk_question_reviews_competency_id_competencies",
        "question_reviews",
        "competencies",
        ["competency_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint(
        "check_ln_level_range",
        "question_reviews",
        "ln_level IS NULL OR (ln_level >= 1 AND ln_level <= 4)",
    )
