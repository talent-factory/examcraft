"""pytest-xdist: one database per worker (EXAMCRAFT-244).

Imported first by ``tests/conftest.py``, *before* ``database`` is imported: its
module-level engine reads ``DATABASE_URL``, so the worker URL must already be
exported by then. Each worker (``gw0``, ``gw1``, ...) gets its own database
(``examcraft_test_gw0``, ...), so the session-scoped drop/create in
``test_engine`` and the per-test data never collide across processes.
``DATABASE_URL`` and ``TEST_DATABASE_URL`` always point at the same worker DB.

Without xdist (single process, no ``PYTEST_XDIST_WORKER``) this module changes
nothing: ``WORKER`` and ``DB_SUFFIX`` are empty.
"""

import os

from sqlalchemy.engine import make_url

WORKER = os.environ.get("PYTEST_XDIST_WORKER", "")
DB_SUFFIX = f"_{WORKER}" if WORKER else ""
# Redis is shared between workers and its keys derive from user ids
# (``help_message_rate:{user_id}``). The Redis DB indexes are fixed by RedisService
# (TF-816), so each worker instead gets a disjoint ``users.id`` range.
USER_ID_OFFSET = int(WORKER.removeprefix("gw") or 0) * 1_000_000 if WORKER else 0


def with_suffix(url: str, default_name: str = "") -> str:
    """Return ``url`` with the worker suffix on the database name.

    Uses SQLAlchemy's URL parser, so query strings (``?sslmode=...``) stay intact.
    """
    parsed = make_url(url)
    name = default_name or parsed.database or ""
    return parsed.set(database=name + DB_SUFFIX).render_as_string(hide_password=False)


def _worker_url() -> str:
    """The worker's own test DB URL (same derivation as conftest, plus suffix)."""
    if os.environ.get("TEST_DATABASE_URL"):
        return with_suffix(os.environ["TEST_DATABASE_URL"])
    if os.environ.get("DATABASE_URL"):
        # conftest swaps the database name of DATABASE_URL for examcraft_test.
        return with_suffix(os.environ["DATABASE_URL"], default_name="examcraft_test")
    host = os.environ.get("POSTGRES_HOST", "localhost")
    password = os.environ.get("POSTGRES_PASSWORD", "examcraft_dev")
    return f"postgresql://examcraft:{password}@{host}:5432/examcraft_test{DB_SUFFIX}"


if WORKER:
    os.environ["TEST_DATABASE_URL"] = os.environ["DATABASE_URL"] = _worker_url()
