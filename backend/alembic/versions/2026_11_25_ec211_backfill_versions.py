"""question_versions: Version 1 für Fragen ohne Versionszeile (EXAMCRAFT-211)

Alle Schreibpfade legen Version 1 jetzt beim Anlegen der Frage an. Diese
Migration schliesst die Lücke für bestehende Fragen, die bisher nur lazy bei der
ersten Workflow-Aktion eine Version erhielten (Generierung, Import), damit der
Legacy-Fallback in Katalog und Pool entfallen kann.

Inhalt und Status stammen aus den Legacy-Spalten von ``question_reviews``
(``edited`` wird zu ``pending``; bei ``pending`` bleiben ``reviewed_by`` und
``reviewed_at`` leer, wie in ``ensure_first_version``). Eine bereits genehmigte Frage erhält zusätzlich
``current_approved_version_id``. Idempotent: nur Fragen ohne Versionszeile.

Der Downgrade ist bewusst leer: die Versionszeilen sind reguläre Daten und
lassen sich nicht von echten Versionen unterscheiden.

Revision ID: ec211_backfill_versions
Revises: ec206_eq_version_not_null
Create Date: 2026-11-25 11:00:00.000000
"""

from typing import Sequence, Union

from alembic import op

revision: str = "ec211_backfill_versions"
down_revision: Union[str, None] = "ec206_eq_version_not_null"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO question_versions (
            question_id, version_number, question_text, question_type, options,
            correct_answer, explanation, difficulty, topic, language,
            bloom_level, ln_level, estimated_time_minutes, quality_tier,
            confidence_score, competency_id, source_chunks, source_documents,
            generation_metadata, exam_id, created_by, review_status,
            reviewed_by, reviewed_at, created_at, updated_at
        )
        SELECT
            qr.id, 1, qr.question_text, qr.question_type, qr.options,
            qr.correct_answer, qr.explanation, qr.difficulty, qr.topic,
            qr.language, qr.bloom_level, qr.ln_level, qr.estimated_time_minutes,
            qr.quality_tier, qr.confidence_score, qr.competency_id,
            qr.source_chunks, qr.source_documents, qr.generation_metadata,
            qr.exam_id, qr.created_by,
            CASE WHEN qr.review_status = 'edited' THEN 'pending'
                 ELSE qr.review_status END,
            CASE WHEN qr.review_status IN ('pending', 'edited')
                 THEN NULL ELSE qr.reviewed_by END,
            CASE WHEN qr.review_status IN ('pending', 'edited')
                 THEN NULL ELSE qr.reviewed_at END,
            qr.created_at, qr.updated_at
        FROM question_reviews qr
        WHERE NOT EXISTS (
            SELECT 1 FROM question_versions qv WHERE qv.question_id = qr.id
        )
        """
    )
    op.execute(
        """
        UPDATE question_reviews qr
        SET current_approved_version_id = qv.id
        FROM question_versions qv
        WHERE qv.question_id = qr.id
          AND qv.version_number = 1
          AND qv.review_status = 'approved'
          AND qr.review_status = 'approved'
          AND qr.current_approved_version_id IS NULL
          AND NOT EXISTS (
              SELECT 1 FROM question_versions other
              WHERE other.question_id = qr.id AND other.id <> qv.id
          )
        """
    )


def downgrade() -> None:
    pass
