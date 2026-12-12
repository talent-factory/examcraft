"""EXAMCRAFT-132: Migration ex132_drop_legacy_auth (Legacy-Login entfernen)."""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from models.auth import Institution, User, UserStatus

_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "2026_12_12_ex132_drop_legacy_auth.py"
)
_USER_COLUMNS = {
    "password_hash",
    "password_reset_token",
    "password_reset_expires",
    "email_verification_token",
    "email_verification_expires",
}
_TABLES = {"password_reset_tokens", "email_verification_tokens", "user_sessions"}


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("ex132_drop_legacy_auth", _PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(test_db, fn):
    with Operations.context(MigrationContext.configure(test_db.connection())):
        fn()


def _state(conn):
    inspector = sa.inspect(conn)
    columns = {c["name"] for c in inspector.get_columns("users")}
    return columns & _USER_COLUMNS, _TABLES & set(inspector.get_table_names())


def test_upgrade_drops_legacy_objects_keeps_users_and_is_idempotent(test_db, migration):
    """Der Test läuft in einer Transaktion (test_db), alles wird zurückgerollt."""
    conn = test_db.connection()
    # HEAD-Schema kennt die Legacy-Objekte nicht mehr: erst downgrade (Altzustand),
    # dann upgrade. Eine echte User-Zeile muss beides überstehen.
    _run(test_db, migration.downgrade)
    assert _state(conn) == (_USER_COLUMNS, _TABLES)
    institution = Institution(
        name="EX132 Migration Institution",
        slug="ex132-migration-institution",
        subscription_tier="free",
        max_users=10,
        max_documents=100,
        max_questions_per_month=500,
    )
    test_db.add(institution)
    test_db.flush()
    user = User(
        institution_id=institution.id,
        email="ex132-migration@example.test",
        first_name="Ex132",
        last_name="Migration",
        status=UserStatus.PENDING.value,
        is_superuser=False,
    )
    test_db.add(user)
    test_db.flush()

    _run(test_db, migration.upgrade)
    assert _state(conn) == (set(), set())
    row = conn.execute(
        sa.text("SELECT status FROM users WHERE email = 'ex132-migration@example.test'")
    ).first()
    assert row is not None and row[0] == "pending"

    _run(test_db, migration.upgrade)  # IF EXISTS: zweiter Lauf ist ein No-op
    assert _state(conn) == (set(), set())
