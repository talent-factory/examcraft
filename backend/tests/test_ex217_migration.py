"""EXAMCRAFT-217: question_reviews content columns become nullable.

Runs the real migration (upgrade and downgrade) inside the rolled-back test
transaction on Postgres. The test schema comes from ``create_all`` and is
already nullable, so each test first restores the pre-migration state
(NOT NULL) by hand.
"""

import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "2026_11_27_ex217_qr_content_nullable.py"
)
_COLUMNS = ("question_text", "question_type", "difficulty", "topic")


def _load_module():
    spec = importlib.util.spec_from_file_location("_ex217_migration", MIGRATION_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(test_db, fn_name: str) -> None:
    module = _load_module()
    connection = test_db.connection()
    with Operations.context(MigrationContext.configure(connection)):
        getattr(module, fn_name)()


def _set_not_null(test_db) -> None:
    for name in _COLUMNS:
        # Rows committed by other suites carry no content any more
        # (EXAMCRAFT-217); fill them inside this test's transaction.
        test_db.execute(
            text(f"UPDATE question_reviews SET {name} = '' WHERE {name} IS NULL")
        )
        test_db.execute(
            text(f"ALTER TABLE question_reviews ALTER COLUMN {name} SET NOT NULL")
        )


def _nullable(test_db) -> dict[str, bool]:
    inspector = inspect(test_db.connection())
    return {
        c["name"]: c["nullable"]
        for c in inspector.get_columns("question_reviews")
        if c["name"] in _COLUMNS
    }


def _insert_review(test_db, **content) -> int:
    columns = ["review_status", "visibility", *content]
    values = ["'pending'", "'private'", *(f":{key}" for key in content)]
    return test_db.execute(
        text(
            f"INSERT INTO question_reviews ({', '.join(columns)}) "
            f"VALUES ({', '.join(values)}) RETURNING id"
        ),
        content,
    ).scalar_one()


def _insert_version(test_db, question_id: int, number: int, suffix: str) -> None:
    test_db.execute(
        text(
            "INSERT INTO question_versions (question_id, version_number, "
            "question_text, question_type, difficulty, topic, review_status) "
            "VALUES (:q, :n, :t, :ty, :d, :tp, 'rejected')"
        ),
        {
            "q": question_id,
            "n": number,
            "t": f"text-{suffix}",
            "ty": f"type-{suffix}",
            "d": f"diff-{suffix}",
            "tp": f"topic-{suffix}",
        },
    )


def _row(test_db, question_id: int) -> tuple:
    return test_db.execute(
        text(
            "SELECT question_text, question_type, difficulty, topic "
            "FROM question_reviews WHERE id = :i"
        ),
        {"i": question_id},
    ).one()


def test_revision_metadata() -> None:
    module = _load_module()
    assert module.revision == "ex217_qr_content_null"
    assert len(module.revision) <= 32


def test_upgrade_allows_rows_without_content(test_db) -> None:
    _set_not_null(test_db)
    assert _nullable(test_db) == dict.fromkeys(_COLUMNS, False)
    with pytest.raises(IntegrityError):
        with test_db.begin_nested():
            _insert_review(test_db)

    _run(test_db, "upgrade")

    assert _nullable(test_db) == dict.fromkeys(_COLUMNS, True)
    assert _row(test_db, _insert_review(test_db)) == (None, None, None, None)


def test_downgrade_backfills_latest_version_per_question(test_db) -> None:
    _run(test_db, "upgrade")
    first = _insert_review(test_db)
    second = _insert_review(test_db)
    # Out of order and with a gap: "latest" means the highest version_number.
    _insert_version(test_db, first, 5, "first-v5")
    _insert_version(test_db, first, 1, "first-v1")
    _insert_version(test_db, second, 2, "second-v2")

    _run(test_db, "downgrade")

    assert _nullable(test_db) == dict.fromkeys(_COLUMNS, False)
    assert _row(test_db, first) == (
        "text-first-v5",
        "type-first-v5",
        "diff-first-v5",
        "topic-first-v5",
    )
    assert _row(test_db, second)[0] == "text-second-v2"


def test_downgrade_keeps_existing_values(test_db) -> None:
    _run(test_db, "upgrade")
    question = _insert_review(test_db, question_text="Original", topic="Eigenes Thema")
    _insert_version(test_db, question, 1, "v1")

    _run(test_db, "downgrade")

    # Only the NULL columns are filled; set values stay untouched.
    assert _row(test_db, question) == (
        "Original",
        "type-v1",
        "diff-v1",
        "Eigenes Thema",
    )


def test_downgrade_aborts_for_rows_without_version(test_db) -> None:
    _run(test_db, "upgrade")
    _insert_review(test_db)

    with pytest.raises(RuntimeError, match="keine Version"):
        _run(test_db, "downgrade")
