"""EXAMCRAFT-386: the migration closes active wizard sessions and empties their
stored system messages.

The models of the wizard tables are not part of this package, so the tests
build the tables in a schema of their own. It disappears with the rollback of ``test_db``.
"""

import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text

_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "2026_12_27_ex386_close_wizard_sessions.py"
)

_SESSIONS = """
CREATE TABLE wizard_sessions (
    id integer PRIMARY KEY,
    status varchar(50) NOT NULL,
    updated_at timestamptz,
    generated_template text
)
"""
_MESSAGES = """
CREATE TABLE wizard_messages (
    id integer PRIMARY KEY,
    session_id integer NOT NULL,
    role varchar(50) NOT NULL,
    content text NOT NULL
)
"""


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("ex386_migration", _PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def db(test_db):
    test_db.execute(text("CREATE SCHEMA ex386"))
    test_db.execute(text("SET LOCAL search_path TO ex386"))
    return test_db


def _run(db, step):
    with Operations.context(MigrationContext.configure(db.connection())):
        step()


def _rows(db, table):
    return [tuple(r) for r in db.execute(text(f"SELECT * FROM {table} ORDER BY id"))]


def _seed(db):
    db.execute(text(_SESSIONS))
    db.execute(text(_MESSAGES))
    db.execute(
        text(
            "INSERT INTO wizard_sessions VALUES "
            "(1, 'active', '2026-12-01T10:00:00Z', 'unsaved template'), "
            "(2, 'completed', '2026-12-02T10:00:00Z', 'saved template'), "
            "(3, 'cancelled', NULL, NULL), "
            "(4, 'active', NULL, NULL)"
        )
    )
    db.execute(
        text(
            "INSERT INTO wizard_messages VALUES "
            "(1, 1, 'system', 'foreign prompt'), (2, 1, 'assistant', 'question'), "
            "(3, 1, 'user', 'answer'), (4, 2, 'system', 'foreign prompt'), "
            "(5, 3, 'system', 'foreign prompt')"
        )
    )


def test_revision_chain_and_id_limit(migration):
    assert migration.down_revision == "ex50_display_timestamptz"
    assert len(migration.revision) <= 32


def test_closes_active_sessions_and_keeps_everything_else(db, migration):
    _seed(db)
    before = _rows(db, "wizard_sessions")

    _run(db, migration.upgrade)

    after = _rows(db, "wizard_sessions")
    assert [(status, template) for _, status, _, template in after] == [
        ("cancelled", None),
        ("completed", "saved template"),
        ("cancelled", None),
        ("cancelled", None),
    ]
    assert [row[2] for row in after] == [row[2] for row in before]


def test_empties_system_messages_only(db, migration):
    _seed(db)

    _run(db, migration.upgrade)

    assert _rows(db, "wizard_messages") == [
        (1, 1, "system", ""),
        (2, 1, "assistant", "question"),
        (3, 1, "user", "answer"),
        (4, 2, "system", ""),
        (5, 3, "system", ""),
    ]


def test_limits_waiting_for_locks(db, migration):
    _run(db, migration.upgrade)

    assert db.execute(text("SHOW lock_timeout")).scalar_one() == "5s"


def test_can_run_again_after_downgrade(db, migration):
    _seed(db)
    _run(db, migration.upgrade)
    expected = _rows(db, "wizard_sessions"), _rows(db, "wizard_messages")

    _run(db, migration.downgrade)
    _run(db, migration.upgrade)

    assert (_rows(db, "wizard_sessions"), _rows(db, "wizard_messages")) == expected


def test_runs_without_wizard_tables(db, migration):
    _run(db, migration.upgrade)


def test_runs_with_only_one_of_the_tables(db, migration):
    db.execute(text(_SESSIONS))
    db.execute(text("INSERT INTO wizard_sessions VALUES (1, 'active', NULL, 'x')"))

    _run(db, migration.upgrade)

    assert _rows(db, "wizard_sessions") == [(1, "cancelled", None, None)]
