"""Texts of database errors name the error and the statement, not the values.

The cases use an engine from ``create_app_engine()``, as the API and the workers
do; the ``test_db`` fixture has a plain one. All tables are temporary and every
transaction is rolled back.
"""

import io
import logging
import pickle

import psycopg2.extensions
import pytest
from sqlalchemy import (
    Boolean,
    Column,
    Enum,
    Integer,
    MetaData,
    Table,
    Text,
    event,
    text,
)
from sqlalchemy.exc import (
    DataError,
    DBAPIError,
    IntegrityError,
    OperationalError,
    PendingRollbackError,
    ProgrammingError,
    StatementError,
)
from sqlalchemy.orm import Session, declarative_base

import config.database_errors as database_errors
import database

# Assembled at runtime: tracebacks print source lines. Short and at the start
# of each value: PostgreSQL and SQLAlchemy both shorten long ones.
MARKER = "-".join(["marker", "414"])
CONTENT = f"{MARKER} typed by a user"

_Base = declarative_base()


class _Note(_Base):
    __tablename__ = "ex414_notes"

    id = Column(Integer, primary_key=True)
    content = Column(Text)
    author = Column(Text, nullable=False)


_CREATE_NOTES = """
CREATE TEMPORARY TABLE ex414_notes (
    id serial PRIMARY KEY,
    content text CONSTRAINT ex414_content_key UNIQUE DEFERRABLE INITIALLY IMMEDIATE,
    author text NOT NULL,
    rating integer CONSTRAINT ex414_rating_check CHECK (rating < 6),
    title varchar(5)
) ON COMMIT DROP
"""

_INSERT = "INSERT INTO ex414_notes (content, author) VALUES (:content, :author)"


@pytest.fixture
def app_engine(test_engine):
    # render_as_string: str(url) masks the password
    url = test_engine.url.render_as_string(hide_password=False)
    created = database.create_app_engine(url)
    yield created
    created.dispose()


@pytest.fixture
def conn(app_engine):
    with app_engine.connect() as connection:
        transaction = connection.begin()
        connection.execute(text(_CREATE_NOTES))
        yield connection
        if transaction.is_active:
            transaction.rollback()


def _logged(exc: BaseException) -> str:
    """The record as the code base writes it: ``{e}`` plus ``exc_info``."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    record = logging.LogRecord(
        "ex414",
        logging.ERROR,
        __file__,
        1,
        f"Saving failed: {exc}",
        None,
        (type(exc), exc, exc.__traceback__),
    )
    handler.emit(record)
    return stream.getvalue()


def _assert_no_values(exc: BaseException) -> str:
    """No text built from the error contains the value; returns the log text."""
    logged = _logged(exc)
    assert "Traceback" in logged
    texts = [str(exc), repr(exc), logged]
    orig = getattr(exc, "orig", None)
    if orig is not None:
        texts += [str(orig), repr(orig)]
    for value in texts:
        assert MARKER not in value
    return logged


def _execute_fails(conn, error, sql, params):
    with pytest.raises(error) as caught:
        conn.execute(text(sql), params)
    return caught.value


def test_not_null_violation(conn):
    exc = _execute_fails(
        conn, IntegrityError, _INSERT, {"content": CONTENT, "author": None}
    )
    logged = _assert_no_values(exc)
    assert "NotNullViolation" in logged
    assert "SQLSTATE 23502" in logged
    assert "column=author" in logged
    assert "INSERT INTO ex414_notes" in logged
    # Code that evaluates the error keeps working.
    assert exc.orig.pgcode == "23502"
    assert exc.orig.diag.column_name == "author"


def test_unique_violation(conn):
    row = {"content": CONTENT, "author": "a"}
    conn.execute(text(_INSERT), row)
    exc = _execute_fails(conn, IntegrityError, _INSERT, row)
    logged = _assert_no_values(exc)
    assert 'violates unique constraint "ex414_content_key"' in logged
    assert "INSERT INTO ex414_notes" in logged
    assert exc.orig.diag.constraint_name == "ex414_content_key"


def test_check_violation(conn):
    exc = _execute_fails(
        conn,
        IntegrityError,
        "INSERT INTO ex414_notes (content, author, rating) VALUES (:c, 'a', 9)",
        {"c": CONTENT},
    )
    assert "ex414_rating_check" in _assert_no_values(exc)


def test_many_rows(conn):
    rows = [{"content": CONTENT, "author": "a"}, {"content": CONTENT, "author": "b"}]
    exc = _execute_fails(conn, IntegrityError, _INSERT, rows)
    assert "ex414_content_key" in _assert_no_values(exc)


def test_server_message_that_quotes_the_value(conn):
    exc = _execute_fails(
        conn,
        DataError,
        "INSERT INTO ex414_notes (author, rating) VALUES ('a', CAST(:v AS integer))",
        {"v": CONTENT},
    )
    logged = _assert_no_values(exc)
    assert "InvalidTextRepresentation" in logged
    assert "SQLSTATE 22P02" in logged
    assert "INSERT INTO ex414_notes" in logged


def test_syntax_error_in_search_text(conn):
    exc = _execute_fails(
        conn, ProgrammingError, "SELECT to_tsquery('simple', :q)", {"q": CONTENT}
    )
    logged = _assert_no_values(exc)
    assert "SQLSTATE 42601" in logged
    assert "to_tsquery" in logged


def test_excerpt_of_the_statement(conn):
    """PostgreSQL adds ``LINE 1: ...`` with the values psycopg2 filled in."""
    exc = _execute_fails(
        conn, ProgrammingError, "SELECT :v, missing_column", {"v": CONTENT}
    )
    assert 'column "missing_column" does not exist' in _assert_no_values(exc)


def test_error_raised_by_the_database_itself(conn):
    conn.execute(text(_INSERT), {"content": CONTENT, "author": "a"})
    exc = _execute_fails(
        conn,
        DBAPIError,
        "DO $$ BEGIN RAISE EXCEPTION '%', (SELECT content FROM ex414_notes); END $$",
        {},
    )
    assert "SQLSTATE P0001" in _assert_no_values(exc)


def test_too_long_value_keeps_its_message(conn):
    exc = _execute_fails(
        conn,
        DataError,
        "INSERT INTO ex414_notes (author, title) VALUES ('a', :title)",
        {"title": CONTENT},
    )
    logged = _assert_no_values(exc)
    assert "value too long for type character varying(5)" in logged


def test_deferred_constraint_at_commit(app_engine):
    with app_engine.connect() as conn:
        conn.execute(text(_CREATE_NOTES.replace("ON COMMIT DROP", "")))
        try:
            conn.execute(text("SET CONSTRAINTS ALL DEFERRED"))
            for _ in range(2):
                conn.execute(text(_INSERT), {"content": CONTENT, "author": "a"})
            with pytest.raises(IntegrityError) as caught:
                conn.commit()
        finally:
            conn.rollback()
    assert "ex414_content_key" in _assert_no_values(caught.value)


def test_failed_flush_and_the_error_after_it(conn):
    session = Session(bind=conn)
    session.add(_Note(content=CONTENT))
    with pytest.raises(IntegrityError) as first:
        session.flush()
    assert "INSERT INTO ex414_notes" in _assert_no_values(first.value)
    with pytest.raises(PendingRollbackError) as second:
        session.execute(text("SELECT 1"))
    _assert_no_values(second.value)
    session.close()


def test_value_outside_of_an_enum(conn):
    conn.execute(text("CREATE TYPE pg_temp.ex414_kind AS ENUM ('a')"))
    exc = _execute_fails(
        conn, DataError, "SELECT CAST(:v AS pg_temp.ex414_kind)", {"v": CONTENT}
    )
    assert "SQLSTATE 22P02" in _assert_no_values(exc)


def test_number_out_of_range(conn):
    number = "".join(["98765", "432109"])
    exc = _execute_fails(conn, DataError, "SELECT CAST(:v AS integer)", {"v": number})
    assert "SQLSTATE 22003" in _logged(exc)
    assert number not in _logged(exc)


def test_value_that_cannot_be_encoded(conn):
    """psycopg2 raises this itself; ``repr`` and ``args`` reach Celery's log."""
    with pytest.raises(UnicodeEncodeError, match="surrogates not allowed") as caught:
        conn.execute(text(_INSERT), {"content": f"{CONTENT} \ud83d", "author": "a"})
    _assert_no_values(caught.value)
    assert MARKER not in str(caught.value.args)


def test_stored_value_that_cannot_be_decoded(conn):
    """Stands in for bytes that do not match the encoding of the connection."""

    def decode(value, _cursor):
        return value.encode("utf-8").decode("ascii")

    conn.execute(text(_INSERT), {"content": f"{CONTENT} \u00fc", "author": "a"})
    text_type = psycopg2.extensions.new_type((25,), "EX414_TEXT", decode)
    psycopg2.extensions.register_type(text_type, conn.connection.driver_connection)
    with pytest.raises(UnicodeDecodeError, match="not in range") as caught:
        conn.execute(text("SELECT content FROM ex414_notes")).all()
    _assert_no_values(caught.value)
    assert MARKER not in str(caught.value.args)


@pytest.mark.parametrize(
    "column_type", [Boolean(), Enum("a", name="ex414_enum", validate_strings=True)]
)
def test_value_that_does_not_fit_the_column_type(conn, column_type):
    """SQLAlchemy rejects the value before PostgreSQL sees it."""
    table = Table("ex414_types", MetaData(), Column("kind", column_type))
    with pytest.raises(StatementError) as caught:
        conn.execute(table.insert(), {"kind": CONTENT})
    logged = _assert_no_values(caught.value)
    assert type(caught.value.orig).__name__ in logged
    assert "INSERT INTO ex414_types" in logged


def test_pickled_error(conn):
    """Celery rebuilds the text from the original error."""
    exc = _execute_fails(
        conn, IntegrityError, _INSERT, {"content": CONTENT, "author": None}
    )
    assert MARKER not in str(pickle.loads(pickle.dumps(exc)))


def test_failed_connection_stays_readable():
    unreachable = database.create_app_engine("postgresql+psycopg2://u:p@127.0.0.1:1/x")
    with pytest.raises(OperationalError, match="onnection refused"):
        unreachable.connect()


def test_engine_of_the_app_uses_these_settings():
    assert database.engine.hide_parameters is True
    assert event.contains(database.engine, "handle_error", database_errors._on_error)


def test_listener_failure_hides_the_message(conn, monkeypatch):
    """Without a safe text the error still arrives, with a general one."""

    def broken(_orig):
        raise RuntimeError("broken")

    monkeypatch.setattr(database_errors, "_safe_text", broken)
    exc = _execute_fails(
        conn, IntegrityError, _INSERT, {"content": CONTENT, "author": None}
    )
    assert "INSERT INTO ex414_notes" in _assert_no_values(exc)
