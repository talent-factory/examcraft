"""EXAMCRAFT-324: Namenskonflikt default_prompt_multiple_choice bereinigen."""

import importlib.util
import uuid
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text

from models.auth import Institution

_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "2026_12_15_ex324_multi_choice_seed.py"
)


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("ex324_multi_choice_seed", _PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def prompts_table(test_db):
    """Minimale ``prompts``-Tabelle (Premium-Modell), im Test-Rollback."""
    test_db.execute(text("DROP TABLE IF EXISTS prompts CASCADE"))
    test_db.execute(
        text(
            "CREATE TABLE prompts ("
            "id uuid PRIMARY KEY, name varchar(255) NOT NULL, content text NOT NULL, "
            "description text, category varchar(100) NOT NULL, use_case varchar(255), "
            "tags text[], version integer NOT NULL DEFAULT 1, is_active boolean, "
            "institution_id integer NOT NULL, org_unit_id integer, "
            "visibility varchar(20) NOT NULL DEFAULT 'private', "
            "is_institution_default boolean NOT NULL DEFAULT false, "
            "user_id integer, author_id varchar(255), created_at timestamp, "
            "updated_at timestamp, usage_count integer DEFAULT 0)"
        )
    )
    test_db.execute(
        text(
            "CREATE UNIQUE INDEX ux_prompts_institution_name "
            "ON prompts (institution_id, lower(name))"
        )
    )


def _institution(db, key):
    inst = Institution(
        name=f"Ex324 {key}", slug=f"ex324-{key}", subscription_tier="free"
    )
    db.add(inst)
    db.flush()
    return inst.id


def _prompt(db, inst, name, use_case, usage=0, visibility="institution"):
    pid = str(uuid.uuid4())
    db.execute(
        text(
            "INSERT INTO prompts (id, name, content, category, use_case, "
            "institution_id, visibility, usage_count) VALUES "
            "(:i, :n, 'Einfach', 'template', :u, :inst, :v, :c)"
        ),
        {"i": pid, "n": name, "u": use_case, "inst": inst, "v": visibility, "c": usage},
    )
    return pid


def _by_name(db, inst):
    rows = db.execute(
        text(
            "SELECT name, id::text, use_case, usage_count, visibility, content "
            "FROM prompts WHERE institution_id = :i"
        ),
        {"i": inst},
    ).fetchall()
    return {r[0]: r for r in rows}


def _run(db, fn):
    with Operations.context(MigrationContext.configure(db.connection())):
        fn()


def test_revision_chain_and_id_limit(migration):
    assert migration.down_revision == "ex49_grade_viewed"
    assert len(migration.revision) <= 32


def test_rename_keeps_id_and_usage_and_adds_multi_seed(
    test_db, prompts_table, migration
):
    inst = _institution(test_db, "a")
    old_id = _prompt(
        test_db,
        inst,
        "default_prompt_multiple_choice",
        "question_generation_single_choice",
        usage=910,
    )
    dup_id = _prompt(
        test_db,
        inst,
        "default_prompt_single_choice",
        "question_generation_single_choice",
        visibility="private",
    )
    _run(test_db, migration.upgrade)

    rows = _by_name(test_db, inst)
    assert set(rows) == {
        "default_prompt_single_choice",
        "default_prompt_single_choice_legacy",
        "default_prompt_multiple_choice",
    }
    single = rows["default_prompt_single_choice"]
    assert single[1] == old_id and single[3] == 910
    assert rows["default_prompt_single_choice_legacy"][1] == dup_id
    multi = rows["default_prompt_multiple_choice"]
    assert multi[2] == "question_generation_multiple_choice"
    assert multi[3] == 0 and multi[4] == "institution"
    assert "correct_answers" in multi[5]


def test_without_collision_and_idempotent(test_db, prompts_table, migration):
    inst = _institution(test_db, "b")
    _prompt(
        test_db,
        inst,
        "default_prompt_multiple_choice",
        "question_generation_single_choice",
        usage=3,
    )
    other = _institution(test_db, "c")
    _prompt(
        test_db, other, "default_prompt_open_ended", "question_generation_open_ended"
    )

    _run(test_db, migration.upgrade)
    _run(test_db, migration.upgrade)

    rows = _by_name(test_db, inst)
    assert set(rows) == {
        "default_prompt_single_choice",
        "default_prompt_multiple_choice",
    }
    assert (
        rows["default_prompt_multiple_choice"][2]
        == "question_generation_multiple_choice"
    )
    assert set(_by_name(test_db, other)) == {"default_prompt_open_ended"}


def test_downgrade_restores_names(test_db, prompts_table, migration):
    inst = _institution(test_db, "d")
    old_id = _prompt(
        test_db,
        inst,
        "default_prompt_multiple_choice",
        "question_generation_single_choice",
        usage=5,
    )
    dup_id = _prompt(
        test_db,
        inst,
        "default_prompt_single_choice",
        "question_generation_single_choice",
    )
    _run(test_db, migration.upgrade)
    _run(test_db, migration.downgrade)

    rows = _by_name(test_db, inst)
    assert set(rows) == {
        "default_prompt_multiple_choice",
        "default_prompt_single_choice",
    }
    assert rows["default_prompt_multiple_choice"][1] == old_id
    assert rows["default_prompt_single_choice"][1] == dup_id


def test_downgrade_without_collision_keeps_new_name(test_db, prompts_table, migration):
    inst = _institution(test_db, "e")
    old_id = _prompt(
        test_db,
        inst,
        "default_prompt_multiple_choice",
        "question_generation_single_choice",
        usage=2,
    )
    _run(test_db, migration.upgrade)
    _run(test_db, migration.downgrade)

    rows = _by_name(test_db, inst)
    assert set(rows) == {"default_prompt_single_choice"}
    assert rows["default_prompt_single_choice"][1] == old_id


def test_noop_without_prompts_table(test_db, migration):
    test_db.execute(text("DROP TABLE IF EXISTS prompts CASCADE"))
    _run(test_db, migration.upgrade)
    _run(test_db, migration.downgrade)
