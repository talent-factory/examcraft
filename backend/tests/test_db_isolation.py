"""Tests for the session helpers in ``tests/db_isolation.py`` (EXAMCRAFT-282)."""

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.dialects import postgresql

import tests.db_isolation  # noqa: F401  (registers the now() override)
from models.auth import Institution
from tests.db_isolation import committing_session, isolated_session


def _institution(slug: str) -> Institution:
    return Institution(
        name=f"Isolation {slug}",
        slug=slug,
        subscription_tier="free",
        max_users=1,
        max_documents=1,
        max_questions_per_month=1,
    )


def _count(engine, slug: str) -> int:
    with engine.connect() as conn:
        return conn.execute(
            text("select count(*) from institutions where slug = :s"), {"s": slug}
        ).scalar()


def test_now_compiles_to_clock_timestamp():
    sql = str(select(func.now()).compile(dialect=postgresql.dialect()))
    assert "clock_timestamp()" in sql


def test_isolated_session_commit_is_invisible_outside_and_gone_after(test_engine):
    slug = "iso-session-commit"
    with isolated_session(test_engine) as session:
        session.add(_institution(slug))
        session.commit()
        assert session.query(Institution).filter_by(slug=slug).count() == 1
        assert _count(test_engine, slug) == 0
    assert _count(test_engine, slug) == 0


def test_isolated_session_survives_a_failed_statement(test_engine):
    slug = "iso-session-dupe"
    with isolated_session(test_engine) as session:
        session.add(_institution(slug))
        session.commit()
        session.add(_institution(slug))
        with pytest.raises(Exception):
            session.commit()
        session.rollback()
        # only the failed savepoint was rolled back
        assert session.query(Institution).filter_by(slug=slug).count() == 1


def test_isolated_session_timestamps_advance_inside_one_transaction(test_engine):
    with isolated_session(test_engine) as session:
        first = session.execute(select(func.now())).scalar()
        second = session.execute(select(func.now())).scalar()
        assert second > first


def test_committing_session_commits_for_real_and_removes_its_rows(test_engine):
    slug = "iso-committing"
    with committing_session(test_engine) as session:
        session.add(_institution(slug))
        session.commit()
        assert _count(test_engine, slug) == 1
    assert _count(test_engine, slug) == 0


def test_committing_session_cleans_up_when_the_test_fails(test_engine):
    slug = "iso-committing-error"
    with pytest.raises(RuntimeError):
        with committing_session(test_engine) as session:
            session.add(_institution(slug))
            session.commit()
            raise RuntimeError("boom")
    assert _count(test_engine, slug) == 0
