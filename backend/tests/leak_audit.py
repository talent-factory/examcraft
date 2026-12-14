"""Leak audit: report tests that leave rows behind in the shared test database.

``test_db`` rolls back per test, but fixtures that open their own session
(``sessionmaker(bind=test_engine)``) and commit leak rows into the database
that the next tests see (EXAMCRAFT-282). This pytest plugin compares the
per-table row counts after every test with the counts after the previous test
and reports each test that changed them.

Enable with ``--leak-audit`` (report only) or ``--leak-audit-strict`` (also
fail the run). Row counts come from a separate connection, so uncommitted
(rolled-back) work is invisible, which is exactly the point.

Limits: only row counts are compared (a test that inserts one row and deletes
another nets to zero, updates are invisible); the first audited test only sets
the baseline; the last test of a run cannot be audited because the engine
fixture drops the database first; not usable with ``-n`` (xdist).

Run it through ``just test-scratch --leak-audit tests`` so that it never
touches the dev database.

The private monorepo CI runs it serially (no ``-n``) with
``--leak-audit-strict`` as its own job (EXAMCRAFT-300).
"""

from __future__ import annotations

import pytest
from sqlalchemy import inspect, text

# Tables that legitimately change outside of per-test data, e.g. session-wide
# seeds. Extend only with a reason.
IGNORED_TABLES: frozenset[str] = frozenset({"alembic_version"})

_state: dict = {"engine": None, "counts": None, "leaks": [], "audited": 0}


def pytest_addoption(parser):
    group = parser.getgroup("leak-audit")
    group.addoption(
        "--leak-audit",
        action="store_true",
        default=False,
        help="Report tests that leave rows behind in the test database.",
    )
    group.addoption(
        "--leak-audit-strict",
        action="store_true",
        default=False,
        help="Like --leak-audit, but fail the run when a test leaks rows "
        "(or when no test could be audited).",
    )


def _enabled(config) -> bool:
    return config.getoption("--leak-audit") or config.getoption("--leak-audit-strict")


def pytest_configure(config):
    # State lives in this process; xdist workers would report into their own
    # copy and the controller would print a false "no leaks".
    if _enabled(config) and getattr(config.option, "numprocesses", None):
        raise pytest.UsageError("--leak-audit does not work with pytest-xdist (-n)")


def _row_counts(engine) -> dict[str, int]:
    tables = [t for t in inspect(engine).get_table_names() if t not in IGNORED_TABLES]
    if not tables:
        return {}
    union = " UNION ALL ".join(
        f"SELECT '{t}' AS tbl, count(*) AS cnt FROM \"{t}\"" for t in tables
    )
    with engine.connect() as conn:
        return {row.tbl: row.cnt for row in conn.execute(text(union))}


@pytest.hookimpl(trylast=True)
def pytest_runtest_teardown(item, nextitem):
    # trylast: runs after the function-scoped finalizers of the test, so a
    # leak from a fixture teardown is attributed to the test that used it.
    if not _enabled(item.config):
        return
    # ``test_engine`` is session scoped: remember it from the first test that
    # requests it. Tests before that cannot be audited.
    engine = item.funcargs.get("test_engine") or _state["engine"]
    if engine is None:
        return
    _state["engine"] = engine
    try:
        counts = _row_counts(engine)
    except Exception:
        # The last test's teardown already dropped the database (the engine
        # fixture is finalised before this hook); a lost connection must not
        # blame the next test for the accumulated delta either.
        _state["counts"] = None
        return
    previous = _state["counts"]
    _state["counts"] = counts
    if previous is None:
        # The first audited test only sets the baseline.
        return
    _state["audited"] += 1
    delta = {
        t: counts.get(t, 0) - previous.get(t, 0)
        for t in counts
        if counts.get(t, 0) != previous.get(t, 0)
    }
    if delta and not item.get_closest_marker("leak_audit_exempt"):
        _state["leaks"].append((item.nodeid, delta))


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    if not _enabled(config):
        return
    leaks = _state["leaks"]
    tr = terminalreporter
    tr.section("leak audit")
    tr.write_line(f"audited {_state['audited']} test(s)")
    if not _state["audited"]:
        tr.write_line("WARNING: no test could be audited (no test used test_engine)")
    if not leaks:
        tr.write_line("no test changed committed row counts")
        return
    tr.write_line(f"{len(leaks)} test(s) changed committed row counts:")
    for nodeid, delta in leaks:
        summary = ", ".join(f"{t}{d:+d}" for t, d in sorted(delta.items()))
        tr.write_line(f"  {nodeid}: {summary}")


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    if not session.config.getoption("--leak-audit-strict"):
        return
    if _state["leaks"] or not _state["audited"]:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
