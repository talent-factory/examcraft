"""EXAMCRAFT-390: the migration restricts older prompt versions to the readers of
the active one.

The prompt model is not part of this package, so the tests build the tables in a
schema of their own. It disappears with the rollback of ``test_db``.
"""

import importlib.util
import threading
import time
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text

_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "2026_12_28_ex390_restrict_old_versions.py"
)

# As in production, `team` was added to the enum later, here at the end: the
# migration must not rely on the order of the values.
_TABLES = """
CREATE TYPE promptvisibility AS ENUM ('private', 'institution', 'system', 'team');
CREATE TABLE org_units (id integer PRIMARY KEY, parent_org_unit_id integer);
CREATE TABLE prompts (
    id integer PRIMARY KEY,
    parent_id integer,
    version integer NOT NULL,
    is_active boolean,
    visibility promptvisibility NOT NULL,
    is_institution_default boolean NOT NULL,
    org_unit_id integer,
    institution_id integer NOT NULL,
    user_id integer,
    updated_at timestamptz,
    CHECK (is_institution_default = false OR visibility = 'institution'),
    CHECK ((visibility = 'team') = (org_unit_id IS NOT NULL))
);
INSERT INTO org_units VALUES (1, NULL), (2, 1), (3, 2), (4, 1);
"""
DEPARTMENT, TEAM, SUBTEAM, OTHER_TEAM = 1, 2, 3, 4

PRIVATE = ("private", False, None)
INSTITUTION = ("institution", False, None)
DEFAULT = ("institution", True, None)
SYSTEM = ("system", False, None)


def team(unit):
    return ("team", False, unit)


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("ex390_migration", _PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def db(test_db):
    test_db.execute(text("CREATE SCHEMA ex390"))
    test_db.execute(text("SET LOCAL search_path TO ex390"))
    return test_db


@pytest.fixture
def family(db):
    """Insert one version per ``(tier, columns)``; the last one is active."""
    db.execute(text(_TABLES))

    def _insert(*versions):
        for number, (tier, columns) in enumerate(versions, start=1):
            row = {
                "id": number,
                "parent_id": None if number == 1 else 1,
                "version": number,
                "is_active": number == len(versions),
                "institution_id": 1,
                "user_id": 1,
                **columns,
            }
            row["visibility"], row["is_institution_default"], row["org_unit_id"] = tier
            db.execute(
                text(
                    "INSERT INTO prompts VALUES (:id, :parent_id, :version, "
                    ":is_active, CAST(:visibility AS promptvisibility), "
                    ":is_institution_default, :org_unit_id, :institution_id, "
                    ":user_id, '2026-12-01T10:00:00Z')"
                ),
                row,
            )

    return _insert


def _run(db, step):
    with Operations.context(MigrationContext.configure(db.connection())):
        step()


def _tiers(db):
    rows = db.execute(
        text(
            "SELECT visibility, is_institution_default, org_unit_id "
            "FROM prompts ORDER BY id"
        )
    )
    return [tuple(row) for row in rows]


def test_revision_chain_and_id_limit(migration):
    assert migration.down_revision == "ex356_job_finished_at"
    assert len(migration.revision) <= 32


@pytest.mark.parametrize(
    ("older", "active", "expected"),
    [
        (SYSTEM, PRIVATE, PRIVATE),
        (DEFAULT, PRIVATE, PRIVATE),
        (INSTITUTION, PRIVATE, PRIVATE),
        (team(TEAM), PRIVATE, PRIVATE),
        (INSTITUTION, team(TEAM), team(TEAM)),
        (DEFAULT, team(TEAM), team(TEAM)),
        (SYSTEM, INSTITUTION, INSTITUTION),
        # Members of a unit also read the prompts of the units below it.
        (team(SUBTEAM), team(DEPARTMENT), team(DEPARTMENT)),
        (team(DEPARTMENT), team(SUBTEAM), team(DEPARTMENT)),
        (team(TEAM), team(OTHER_TEAM), PRIVATE),
        # Never wider than before.
        (PRIVATE, INSTITUTION, PRIVATE),
        (team(TEAM), INSTITUTION, team(TEAM)),
        (INSTITUTION, SYSTEM, INSTITUTION),
        (DEFAULT, INSTITUTION, DEFAULT),
    ],
)
def test_older_version_follows_the_active_one(
    db, migration, family, older, active, expected
):
    family((older, {}), (active, {}))
    _run(db, migration.upgrade)
    assert _tiers(db) == [expected, active]


def test_applies_to_versions_of_other_owners_and_without_owner(db, migration, family):
    family(
        (INSTITUTION, {"user_id": 2}),
        (INSTITUTION, {"user_id": None}),
        (PRIVATE, {}),
    )
    _run(db, migration.upgrade)
    assert _tiers(db) == [PRIVATE] * 3


def test_version_of_another_institution_becomes_private(db, migration, family):
    family((INSTITUTION, {"institution_id": 2}), (INSTITUTION, {}))
    _run(db, migration.upgrade)
    assert _tiers(db) == [PRIVATE, INSTITUTION]


def test_newer_inactive_versions_are_checked_too(db, migration, family):
    family((PRIVATE, {"is_active": True}), (INSTITUTION, {"is_active": False}))
    _run(db, migration.upgrade)
    assert _tiers(db) == [PRIVATE, PRIVATE]


def test_family_without_active_version_stays_unchanged(db, migration, family):
    family((INSTITUTION, {}), (PRIVATE, {"is_active": False}))
    _run(db, migration.upgrade)
    assert _tiers(db) == [INSTITUTION, PRIVATE]


def test_highest_of_several_active_versions_counts(db, migration, family):
    family(
        (INSTITUTION, {"is_active": True}),
        (INSTITUTION, {}),
        (PRIVATE, {}),
    )
    _run(db, migration.upgrade)
    assert _tiers(db) == [PRIVATE] * 3


def test_other_families_stay_unchanged(db, migration, family):
    family(
        (PRIVATE, {"is_active": True}),
        (INSTITUTION, {"parent_id": None}),
    )
    _run(db, migration.upgrade)
    assert _tiers(db) == [PRIVATE, INSTITUTION]


def test_a_cycle_in_the_hierarchy_does_not_hang(db, migration, family):
    db.execute(text("UPDATE org_units SET parent_org_unit_id = 3 WHERE id = 1"))
    family((INSTITUTION, {}), (team(TEAM), {}))
    _run(db, migration.upgrade)
    assert _tiers(db) == [team(TEAM), team(TEAM)]


def test_changes_nothing_but_the_tier(db, migration, family):
    family((INSTITUTION, {"user_id": 2}), (PRIVATE, {}))
    query = text(
        "SELECT id, parent_id, version, is_active, institution_id, user_id, "
        "updated_at FROM prompts ORDER BY id"
    )
    before = db.execute(query).all()
    _run(db, migration.upgrade)
    assert db.execute(query).all() == before


def test_can_run_again_after_downgrade(db, migration, family):
    family((INSTITUTION, {}), (team(TEAM), {}))
    _run(db, migration.upgrade)
    _run(db, migration.downgrade)
    _run(db, migration.upgrade)
    assert _tiers(db) == [team(TEAM), team(TEAM)]


def test_limits_waiting_for_locks_and_runs_without_the_table(db, migration):
    _run(db, migration.upgrade)
    assert db.execute(text("SHOW lock_timeout")).scalar_one() == "5s"


def test_a_version_restricted_meanwhile_stays_private(test_engine, migration):
    """Saving during a deployment: the tiers must not come from an old snapshot."""
    waiting = text(
        "SELECT count(*) FROM pg_locks WHERE NOT granted "
        "AND pid IN (SELECT pid FROM pg_stat_activity "
        "WHERE application_name = 'ex390_race')"
    )
    errors = []

    def migrate():
        try:
            with test_engine.begin() as conn:
                conn.execute(text("SET LOCAL search_path TO ex390_race"))
                conn.execute(text("SET LOCAL application_name TO 'ex390_race'"))
                with Operations.context(MigrationContext.configure(conn)):
                    migration.upgrade()
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=migrate)
    try:
        with test_engine.begin() as conn:
            conn.execute(text("CREATE SCHEMA ex390_race"))
            conn.execute(text("SET LOCAL search_path TO ex390_race"))
            conn.execute(text(_TABLES))
            conn.execute(
                text(
                    "INSERT INTO prompts VALUES "
                    "(1, NULL, 1, false, 'institution', false, NULL, 1, 1, NULL), "
                    "(2, 1, 2, true, 'team', false, 2, 1, 1, NULL)"
                )
            )
        with test_engine.begin() as saving:
            saving.execute(text("SET LOCAL search_path TO ex390_race"))
            saving.execute(
                text("UPDATE prompts SET visibility = 'private', org_unit_id = NULL")
            )
            thread.start()
            deadline = time.monotonic() + 4
            with test_engine.connect() as watcher:
                while not watcher.execute(waiting).scalar_one():
                    assert time.monotonic() < deadline, "migration does not wait"
                    watcher.rollback()
                    time.sleep(0.02)
        thread.join()
        assert errors == []
        with test_engine.connect() as conn:
            rows = conn.execute(text("SELECT visibility FROM ex390_race.prompts"))
            assert [row[0] for row in rows] == ["private", "private"]
    finally:
        if thread.is_alive():
            thread.join()
        with test_engine.begin() as conn:
            conn.execute(text("DROP SCHEMA IF EXISTS ex390_race CASCADE"))
