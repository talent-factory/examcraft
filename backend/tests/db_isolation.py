"""Session helpers that keep test writes out of the shared database."""

from contextlib import contextmanager

from sqlalchemy import delete, inspect, select, tuple_
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.sql import functions

from database import Base


@compiles(functions.now, "postgresql")
def _now_as_clock_timestamp(element, compiler, **kw):
    """Test-only: ``now()`` advances inside a transaction.

    PostgreSQL's ``now()`` is frozen at transaction start. Once tests run
    inside a rolled-back outer transaction (``isolated_session``), every
    ``updated_at`` written by one test would carry the same value, and
    optimistic locking (409 on a stale ``updated_at``) could no longer be
    observed. ``clock_timestamp()`` restores the per-commit behaviour of
    production (EXAMCRAFT-282). Imported from ``tests/conftest.py`` only.
    """
    return "clock_timestamp()"


@contextmanager
def isolated_session(test_engine):
    """Committable session whose writes are rolled back after the test.

    For fixtures that hand one session to the app via ``get_db`` and need
    ``commit()`` to work like in production. Same pattern as ``test_db``
    (outer transaction plus ``join_transaction_mode="create_savepoint"``), so
    nothing leaks into the shared database (EXAMCRAFT-282). Use it instead of
    ``sessionmaker(bind=test_engine)()``; ``--leak-audit`` reports offenders.
    """
    connection = test_engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        # nested so that the connection is returned even if close/rollback fail
        try:
            session.close()
        finally:
            try:
                if transaction.is_active:
                    transaction.rollback()
            finally:
                connection.close()


def _primary_keys(connection, table):
    pk = list(table.primary_key.columns)
    if not pk:
        return None
    return {tuple(row) for row in connection.execute(select(*pk))}


@contextmanager
def committing_session(test_engine):
    """Session with real commits for tests that need a second connection.

    Row locks and visibility across connections only exist for committed
    data, so these tests cannot run inside ``isolated_session``. On teardown
    every row that was not there at the start is deleted again, children
    before parents, so the shared database ends up as it was
    (EXAMCRAFT-282). Opt in with ``@pytest.mark.real_commit``; use it
    sparingly, it is slower than a rollback.
    """
    # models registered after ``create_all`` may have no table in this database
    present = set(inspect(test_engine).get_table_names())
    tables = [t for t in Base.metadata.sorted_tables if t.name in present]
    with test_engine.connect() as connection:
        before = {t: _primary_keys(connection, t) for t in tables}
    session = Session(bind=test_engine)
    try:
        yield session
    finally:
        session.rollback()
        session.close()
        with test_engine.begin() as connection:
            for table in reversed(tables):
                known = before.get(table)
                if known is None:
                    continue
                pk = list(table.primary_key.columns)
                added = _primary_keys(connection, table) - known
                if added:
                    connection.execute(delete(table).where(tuple_(*pk).in_(added)))
