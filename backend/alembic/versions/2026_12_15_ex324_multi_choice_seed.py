"""EXAMCRAFT-324: Mehrfachauswahl-Seed anlegen, Namenskonflikt bereinigen.

Befund (Prod, 2026-12-15): ``default_prompt_multiple_choice`` hat nach TF-403
``use_case=question_generation_single_choice`` und Einfachauswahl-Inhalt; die
TF-403-Migration hat use_case und Tags umgeschrieben, nicht den Namen. Der
Seed ueberspringt vorhandene Namen, das Mehrfachauswahl-Template wurde nie
angelegt.

Pro Institution mit so einer Zeile:

1. Eine bereits vorhandene ``default_prompt_single_choice`` (anderer Datensatz)
   wird zu ``default_prompt_single_choice_legacy`` umbenannt (kein Loeschen).
2. Die Einfachauswahl-Zeile wird zu ``default_prompt_single_choice`` umbenannt.
   Es ist dieselbe Zeile (gleiche ``id``): ``usage_count``, Versionen
   (``parent_id``), Usage-Logs und die Provenance der Fragen
   (``generation_metadata.prompt_id``) bleiben gueltig. Der in alten Fragen
   eingefrorene ``prompt_name`` bleibt bewusst der Snapshot von damals.
3. ``default_prompt_multiple_choice`` wird neu als Mehrfachauswahl-Template
   angelegt (Sichtbarkeit, Besitzer und Institution wie die umbenannte Zeile).

``prompts`` ist ein Premium-Modell: ohne die Tabelle (Core-only) ist die
Migration ein No-op. Eine frische DB (create_all + stamp head) fuehrt sie nie
aus. Reine UPDATE/INSERT in einer Transaktion, nicht destruktiv.

Revision ID: ex324_multi_choice_seed
Revises: ex49_grade_viewed
Create Date: 2026-12-15
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "ex324_multi_choice_seed"
down_revision: Union[str, None] = "ex49_grade_viewed"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_NAME = "default_prompt_multiple_choice"
SINGLE_NAME = "default_prompt_single_choice"
LEGACY_NAME = "default_prompt_single_choice_legacy"
SINGLE_USE_CASE = "question_generation_single_choice"

MULTIPLE_CHOICE_CONTENT = "You are an expert in educational assessment and exam question generation.\n\nYour task is to create a high-quality multiple-response question (multiple correct answers) based on the provided context.\n\nContext:\n{context}\n\nTopic: {topic}\nDifficulty: {difficulty}\nLanguage: {language}\n\n{% if competencies %}\nZU PRÜFENDE HANDLUNGSKOMPETENZEN:\n{{ competencies }}\n\nJede Frage prüft genau EINE der oben genannten Handlungskompetenzen. Trage deren Kürzel als 'competency_code' und die zugehörige LN-Stufe (1-4) als 'ln_level' in die JSON-Antwort ein.\n{% endif %}\nGenerate a multiple-response question that:\n1. Tests understanding of key concepts from the context\n2. Is suitable for open-book examination format\n3. Has EXACTLY 4 options, of which 2 OR 3 are correct (at least 2, at most 3)\n4. Uses plausible distractors that reflect common misconceptions\n5. Avoids meta-options like \"All of the above\" or \"None of the above\"\n\nFormat your response as structured JSON with the following fields:\n- question_text: The question text\n- options: Array of EXACTLY 4 answer options (strings)\n- correct_answers: Array of the correct options as VERBATIM copies of the matching entries from the options array (2-3 items, exactly identical strings)\n- explanation: Detailed explanation of why the correct answers are right and why the distractors are wrong\n- difficulty: The difficulty level (easy/medium/hard)\n- source_reference: Reference to the specific part of the context used\n- competency_code: Kürzel der geprüften Handlungskompetenz (z.B. B3) oder null\n- ln_level: LN-Stufe der geprüften Kompetenz (1-4) oder null"
MULTIPLE_CHOICE_DESCRIPTION = (
    "Default system prompt for multiple-response (multi-answer) question generation"
)


def _has_prompts(bind) -> bool:
    return "prompts" in set(sa.inspect(bind).get_table_names())


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_prompts(bind):
        return

    rows = bind.execute(
        sa.text(
            "SELECT id, institution_id FROM prompts "
            "WHERE name = :old AND use_case = :uc"
        ),
        {"old": OLD_NAME, "uc": SINGLE_USE_CASE},
    ).fetchall()

    for prompt_id, institution_id in rows:
        # 1. Freed target name: move an unrelated row aside (never delete it).
        bind.execute(
            sa.text(
                "UPDATE prompts SET name = :legacy, updated_at = now() "
                "WHERE institution_id = :inst AND lower(name) = :single "
                "AND id <> :pid"
            ),
            {
                "legacy": LEGACY_NAME,
                "inst": institution_id,
                "single": SINGLE_NAME,
                "pid": prompt_id,
            },
        )
        # 2. Same row, new name: id, usage and provenance stay intact.
        bind.execute(
            sa.text(
                "UPDATE prompts SET name = :single, updated_at = now() WHERE id = :pid"
            ),
            {"single": SINGLE_NAME, "pid": prompt_id},
        )
        # 3. The multi-answer seed that the name clash used to block.
        bind.execute(
            sa.text(
                "INSERT INTO prompts (id, name, content, description, category, "
                "use_case, tags, version, is_active, institution_id, org_unit_id, "
                "visibility, is_institution_default, user_id, author_id, "
                "created_at, updated_at, usage_count) "
                "SELECT gen_random_uuid(), :name, :content, :descr, 'template', "
                "'question_generation_multiple_choice', "
                "ARRAY['multiple_choice', 'openbook', 'default'], 1, true, "
                "institution_id, org_unit_id, visibility, is_institution_default, "
                "user_id, author_id, now(), now(), 0 "
                "FROM prompts p WHERE p.id = :pid AND NOT EXISTS ("
                "SELECT 1 FROM prompts m WHERE m.institution_id = p.institution_id "
                "AND lower(m.name) = :name_lower)"
            ),
            {
                "name": OLD_NAME,
                "name_lower": OLD_NAME.lower(),
                "content": MULTIPLE_CHOICE_CONTENT,
                "descr": MULTIPLE_CHOICE_DESCRIPTION,
                "pid": prompt_id,
            },
        )


def downgrade() -> None:
    """Best effort: remove unused multi-answer seeds, restore the old names.

    Seeds that were already used (``usage_count > 0``) or edited stay; the
    rename back only runs where the name ``default_prompt_multiple_choice``
    is free again and a ``_legacy`` row marks the institution as migrated.
    Institutions without a name collision (no ``_legacy`` row) keep the new
    name ``default_prompt_single_choice`` on downgrade; the old name cannot be
    told apart from a natively seeded single-choice prompt there.
    """
    bind = op.get_bind()
    if not _has_prompts(bind):
        return

    bind.execute(
        sa.text(
            "DELETE FROM prompts WHERE name = :old AND "
            "use_case = 'question_generation_multiple_choice' "
            "AND usage_count = 0 AND content = :content"
        ),
        {"old": OLD_NAME, "content": MULTIPLE_CHOICE_CONTENT},
    )
    rows = bind.execute(
        sa.text(
            "SELECT p.id, p.institution_id FROM prompts p "
            "WHERE p.name = :single AND p.use_case = :uc AND NOT EXISTS ("
            "SELECT 1 FROM prompts m WHERE m.institution_id = p.institution_id "
            "AND lower(m.name) = :old) AND EXISTS ("
            "SELECT 1 FROM prompts l WHERE l.institution_id = p.institution_id "
            "AND l.name = :legacy)"
        ),
        {
            "single": SINGLE_NAME,
            "uc": SINGLE_USE_CASE,
            "old": OLD_NAME,
            "legacy": LEGACY_NAME,
        },
    ).fetchall()
    for prompt_id, institution_id in rows:
        bind.execute(
            sa.text(
                "UPDATE prompts SET name = :old, updated_at = now() WHERE id = :pid"
            ),
            {"old": OLD_NAME, "pid": prompt_id},
        )
        bind.execute(
            sa.text(
                "UPDATE prompts SET name = :single, updated_at = now() "
                "WHERE institution_id = :inst AND name = :legacy"
            ),
            {"single": SINGLE_NAME, "inst": institution_id, "legacy": LEGACY_NAME},
        )
