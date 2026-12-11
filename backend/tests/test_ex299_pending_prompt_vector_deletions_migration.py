"""EXAMCRAFT-299: Migration der Tabelle pending_prompt_vector_deletions."""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from models.pending_prompt_vector_deletion import PendingPromptVectorDeletion

_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "2026_12_11_ex299_pending_prompt_vector_deletions.py"
)
_TABLE = "pending_prompt_vector_deletions"


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("ex299_pending_prompt_vec", _PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(test_db, fn):
    with Operations.context(MigrationContext.configure(test_db.connection())):
        fn()


def test_upgrade_matches_model_and_downgrade_drops(test_db, migration):
    conn = test_db.connection()
    conn.execute(sa.text(f"DROP TABLE {_TABLE}"))

    _run(test_db, migration.upgrade)

    inspector = sa.inspect(conn)
    columns = {c["name"]: c for c in inspector.get_columns(_TABLE)}
    assert set(columns) == {
        c.name for c in PendingPromptVectorDeletion.__table__.columns
    }
    assert {n for n, c in columns.items() if not c["nullable"]} == {
        c.name for c in PendingPromptVectorDeletion.__table__.columns if not c.nullable
    }
    assert not columns["prompt_id"]["nullable"]
    assert not columns["attempts"]["nullable"]
    unique = [i for i in inspector.get_indexes(_TABLE) if i["unique"]]
    assert [i["column_names"] for i in unique] == [["prompt_id"]]

    _run(test_db, migration.downgrade)
    assert _TABLE not in sa.inspect(conn).get_table_names()


def test_upgrade_is_idempotent_and_keeps_existing_rows(test_db, migration):
    conn = test_db.connection()
    conn.execute(sa.text(f"INSERT INTO {_TABLE} (prompt_id) VALUES ('ex299-fixed-id')"))

    _run(test_db, migration.upgrade)

    count = conn.execute(
        sa.text(f"SELECT count(*) FROM {_TABLE} WHERE prompt_id = 'ex299-fixed-id'")
    ).scalar()
    assert count == 1
