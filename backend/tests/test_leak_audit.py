"""Tests for the ``--leak-audit`` plugin (EXAMCRAFT-282).

The plugin runs in a subprocess against a small SQLite database, so these
tests need neither Postgres nor the app.
"""

import os
from pathlib import Path

import pytest

pytest_plugins = ["pytester"]

BACKEND_DIR = str(Path(__file__).resolve().parent.parent)

CONFTEST = """
import pytest
import sqlalchemy as sa

pytest_plugins = ["tests.leak_audit"]


@pytest.fixture(scope="session")
def test_engine(tmp_path_factory):
    engine = sa.create_engine(f"sqlite:///{tmp_path_factory.mktemp('db')}/t.db")
    with engine.begin() as conn:
        conn.execute(sa.text("create table t (id integer primary key)"))
    return engine
"""

TESTS = """
import pytest
import sqlalchemy as sa


def test_a_baseline(test_engine):
    pass


def test_b_leaks(test_engine):
    with test_engine.begin() as conn:
        conn.execute(sa.text("insert into t values (1)"))


def test_c_clean(test_engine):
    with test_engine.connect() as conn:
        conn.execute(sa.text("select 1"))


@pytest.mark.leak_audit_exempt
def test_d_exempt(test_engine):
    with test_engine.begin() as conn:
        conn.execute(sa.text("insert into t values (2)"))


def test_e_rolled_back(test_engine):
    with test_engine.connect() as conn:
        conn.execute(sa.text("insert into t values (3)"))
        conn.rollback()


def test_f_last(test_engine):
    pass
"""


def _run(pytester, monkeypatch, *args, tests=TESTS):
    monkeypatch.setenv(
        "PYTHONPATH", os.pathsep.join([BACKEND_DIR, os.environ.get("PYTHONPATH", "")])
    )
    pytester.makeconftest(CONFTEST)
    pytester.makeini("[pytest]\nmarkers =\n    leak_audit_exempt: x\n")
    pytester.makepyfile(test_audit_demo=tests)
    return pytester.runpytest_subprocess("-p", "no:cacheprovider", *args)


def test_reports_only_the_committing_test(pytester, monkeypatch):
    result = _run(pytester, monkeypatch, "--leak-audit")
    result.stdout.fnmatch_lines(["*test_audit_demo.py::test_b_leaks: t+1"])
    result.stdout.no_fnmatch_line("*test_c_clean*")
    result.stdout.no_fnmatch_line("*test_d_exempt*")
    result.stdout.no_fnmatch_line("*test_e_rolled_back*")
    assert result.ret == 0


def test_strict_fails_the_run_on_a_leak(pytester, monkeypatch):
    assert _run(pytester, monkeypatch, "--leak-audit-strict").ret != 0


def test_strict_passes_when_nothing_leaks(pytester, monkeypatch):
    tests = (
        TESTS.split("def test_b_leaks")[0] + "\n\ndef test_z(test_engine):\n    pass\n"
    )
    result = _run(pytester, monkeypatch, "--leak-audit-strict", tests=tests)
    result.stdout.fnmatch_lines(["*no test changed committed row counts*"])
    assert result.ret == 0


def test_strict_fails_when_no_test_could_be_audited(pytester, monkeypatch):
    result = _run(
        pytester,
        monkeypatch,
        "--leak-audit-strict",
        tests="def test_unit():\n    pass\n",
    )
    result.stdout.fnmatch_lines(["*no test could be audited*"])
    assert result.ret != 0


def test_inactive_without_flag(pytester, monkeypatch):
    result = _run(pytester, monkeypatch)
    result.stdout.no_fnmatch_line("*leak audit*")
    assert result.ret == 0


def test_refuses_xdist(pytester, monkeypatch):
    pytest.importorskip("xdist")
    result = _run(pytester, monkeypatch, "--leak-audit", "-n", "2")
    assert result.ret != 0
    result.stderr.fnmatch_lines(["*does not work with pytest-xdist*"])
