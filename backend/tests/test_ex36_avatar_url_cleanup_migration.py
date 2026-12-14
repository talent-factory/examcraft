"""EXAMCRAFT-36: Migration, die unerlaubte Alt-Avatar-URLs bereinigt."""

import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text

from models.auth import Institution, User

_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "2026_12_10_ex36_clear_legacy_avatar_url.py"
)


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("ex36_clear_avatar_url", _PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _user(db, email, avatar_url, avatar_data=None, source=None):
    inst = Institution(
        name=f"Ex36 {email}", slug=f"ex36-{email}", subscription_tier="free"
    )
    db.add(inst)
    db.flush()
    user = User(
        institution_id=inst.id,
        email=email,
        first_name="A",
        last_name="B",
        avatar_url=avatar_url,
        avatar_data=avatar_data,
        avatar_source=source,
    )
    db.add(user)
    db.flush()
    return user.id


def _url(db, user_id):
    return db.execute(
        text("SELECT avatar_url FROM users WHERE id = :i"), {"i": user_id}
    ).scalar()


def test_revision_chain_and_id_limit(migration):
    assert migration.down_revision == "ex275_git_import"
    assert len(migration.revision) <= 32


def test_clears_urls_without_stored_picture_only(test_db, migration):
    legacy = _user(test_db, "ex36-legacy@example.ch", "http://169.254.169.254/x")
    synced = _user(
        test_db,
        "ex36-synced@example.ch",
        "https://lh3.googleusercontent.com/a",
        avatar_data=b"\x89PNG",
    )
    none = _user(test_db, "ex36-none@example.ch", None)
    with Operations.context(MigrationContext.configure(test_db.connection())):
        migration.upgrade()
    test_db.expire_all()
    assert _url(test_db, legacy) is None
    assert _url(test_db, synced) == "https://lh3.googleusercontent.com/a"
    assert _url(test_db, none) is None


def test_upload_rows_lose_legacy_url(test_db, migration):
    with_data = _user(
        test_db,
        "ex36-upload@example.ch",
        "http://169.254.169.254/x",
        avatar_data=b"\x89PNG",
        source="upload",
    )
    deleted_upload = _user(
        test_db, "ex36-upload-deleted@example.ch", "http://169.254.169.254/y"
    )
    idp = _user(
        test_db,
        "ex36-idp@example.ch",
        "https://lh3.googleusercontent.com/a",
        avatar_data=b"\x89PNG",
        source="idp",
    )
    with Operations.context(MigrationContext.configure(test_db.connection())):
        migration.upgrade()
    test_db.expire_all()
    assert _url(test_db, with_data) is None
    assert _url(test_db, deleted_upload) is None
    assert _url(test_db, idp) == "https://lh3.googleusercontent.com/a"
