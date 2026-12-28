"""A failed migration must not print row values (EXAMCRAFT-393).

The message of a database error can contain them (``DETAIL: Key (email)=...``,
``[parameters: ...]``), and both migration paths write to the container log:
the API process under ``AUTO_MIGRATE=true`` and ``docker-entrypoint.sh``.

Each case runs a failing data migration through the real ``alembic/env.py`` in
a subprocess, against a throwaway database.
"""

import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from alembic.util import CommandError
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from config.logging_setup import describe_migration_failure

_BACKEND_DIR = Path(__file__).resolve().parent.parent

_EMAIL = "anna.muster@example.ch"

# The address is assembled at runtime: tracebacks print source lines.
_FAILING_REVISION = """
import sqlalchemy as sa
from alembic import op

revision = "ex393_failing"
down_revision = None


def upgrade():
    email = "@".join(["anna.muster", "example.ch"])
    if {python_error}:
        raise ValueError(f"unexpected owner {{email}}")
    op.execute("CREATE TABLE ex393 (email text UNIQUE {constraint})")
    for _ in range(2):
        op.get_bind().execute(
            sa.text("INSERT INTO ex393 VALUES (:email)"), {{"email": email}}
        )
"""

_UNIQUE_VIOLATION = "IntegrityError (SQLSTATE 23505)"

# Same steps as main.py: console logging first, then the lifespan startup.
_API_STARTUP = """
import os, sys
from config.logging_setup import configure_console_logging
configure_console_logging()
import database
database.__file__ = sys.argv[1]
def create_all(**kwargs):
    print("create_all", "called", flush=True)  # tracebacks may quote this line
    os._exit(0)  # do not start serving
database.Base.metadata.create_all = create_all
from contextlib import asynccontextmanager
from fastapi import FastAPI
@asynccontextmanager
async def lifespan(app):
    database._run_migrations_or_create_all()
    yield
import uvicorn
uvicorn.run(FastAPI(lifespan=lifespan), port=0)
"""


@pytest.fixture
def scratch_db_url(test_engine):
    name = f"ex393_{uuid.uuid4().hex[:8]}"
    admin = create_engine(
        test_engine.url.set(database="postgres"), isolation_level="AUTOCOMMIT"
    )
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        yield test_engine.url.set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture(
    params=[
        pytest.param(("", False, _UNIQUE_VIOLATION), id="insert"),
        pytest.param(
            ("DEFERRABLE INITIALLY DEFERRED", False, _UNIQUE_VIOLATION), id="commit"
        ),
        pytest.param(("", True, "ValueError (SQLSTATE None)"), id="python-error"),
    ]
)
def failure(request):
    """Constraint, whether the migration raises itself, expected description."""
    return request.param


@pytest.fixture
def failing_backend(failure, tmp_path):
    """Directory with alembic.ini, the real env.py and one failing revision.

    A deferred constraint fails only at COMMIT; SQLAlchemy then attaches no
    statement to the error, but PostgreSQL still reports the key value.
    """
    versions = tmp_path / "alembic" / "versions"
    versions.mkdir(parents=True)
    shutil.copy(_BACKEND_DIR / "alembic" / "env.py", tmp_path / "alembic")
    ini = (_BACKEND_DIR / "alembic.ini").read_text(encoding="utf-8")
    (tmp_path / "alembic.ini").write_text(
        ini.replace(
            "script_location = alembic", f"script_location = {tmp_path / 'alembic'}"
        ),
        encoding="utf-8",
    )
    (versions / "ex393_failing.py").write_text(
        _FAILING_REVISION.format(constraint=failure[0], python_error=failure[1]),
        encoding="utf-8",
    )
    return tmp_path


def _run(args: list[str], database_url: str, **env: str):
    return subprocess.run(
        [sys.executable, *args],
        cwd=_BACKEND_DIR,
        env={**os.environ, "DATABASE_URL": database_url, **env},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=120,
    )


def _assert_failure_is_described_without_row_values(output: str, failure) -> None:
    assert _EMAIL not in output, output
    assert failure[2] in output, output
    assert re.search(r'File ".*alembic/env\.py", line \d+', output), output
    # names the failed revision, also when only the COMMIT fails
    assert "Running upgrade  -> ex393_failing" in output, output


def test_plain_alembic_prints_row_values(failing_backend, scratch_db_url):
    """Proves that the cases below would notice a leak."""
    ini = str(failing_backend / "alembic.ini")
    result = _run(["-m", "alembic", "-c", ini, "upgrade", "head"], scratch_db_url)

    assert result.returncode != 0
    assert _EMAIL in result.stdout


def test_entrypoint_migration_omits_row_values(
    failing_backend, failure, scratch_db_url
):
    ini = str(failing_backend / "alembic.ini")
    result = _run(
        ["-m", "scripts.run_alembic", "-c", ini, "upgrade", "head"], scratch_db_url
    )

    assert result.returncode == 1, result.stdout
    _assert_failure_is_described_without_row_values(result.stdout, failure)


def test_api_startup_aborts_without_row_values(
    failing_backend, failure, scratch_db_url
):
    result = _run(
        ["-c", _API_STARTUP, str(failing_backend / "database.py")],
        scratch_db_url,
        AUTO_MIGRATE="true",
    )

    assert result.returncode != 0, result.stdout
    assert "Application startup failed" in result.stdout, result.stdout
    assert "create_all called" not in result.stdout
    _assert_failure_is_described_without_row_values(result.stdout, failure)
    # uvicorn prints the abort itself; the log record alone is not enough
    abort = result.stdout.split("RuntimeError: Alembic migration failed under")[1]
    assert failure[2] in abort


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["-m", "scripts.run_alembic", "current"], id="entrypoint"),
        pytest.param(["-c", _API_STARTUP, str(_BACKEND_DIR / "database.py")], id="api"),
    ],
)
def test_connection_errors_stay_readable(args):
    """The entrypoint retries until the database is up: the reason must be visible."""
    result = _run(
        args, "postgresql://nobody:secret-pw@127.0.0.1:1/none", AUTO_MIGRATE="true"
    )

    assert result.returncode != 0, result.stdout
    assert "Connection refused" in result.stdout, result.stdout
    assert "secret-pw" not in result.stdout
    assert "Message omitted" not in result.stdout


def test_server_errors_are_not_taken_for_connection_errors():
    class FakeDbError(Exception):
        pgcode = "57014"

    exc = OperationalError(None, None, FakeDbError(f"Key (email)=({_EMAIL})"))

    text_ = describe_migration_failure(exc)

    assert _EMAIL not in text_
    assert "OperationalError (SQLSTATE 57014)" in text_


def test_alembic_errors_stay_readable():
    text_ = describe_migration_failure(CommandError("Can't locate revision 'x'"))

    assert "Can't locate revision 'x'" in text_


def test_entrypoint_uses_the_wrapper():
    script = (_BACKEND_DIR / "docker-entrypoint.sh").read_text(encoding="utf-8")

    assert "if python -m scripts.run_alembic upgrade head; then" in script
    assert not re.search(r"^[^#]*\balembic upgrade", script, re.MULTILINE)
