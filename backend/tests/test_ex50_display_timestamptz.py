"""EXAMCRAFT-50: review timestamps are stored and delivered with a UTC offset.

Same defect as TF-972: naive columns were serialized without an offset and the
browser read the UTC wall-clock time as local time. The premium tables of the
same migration are covered in the premium suite.

The sessions run in Europe/Zurich on purpose: a naive value written by the
application, or a cast without ``AT TIME ZONE 'UTC'``, shifts by one or two
hours there and stays invisible in a UTC session.
"""

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text

from models.question_review import QuestionReview, ReviewComment
from models.question_version import QuestionVersion
from tests.review_workflow_support import BASE, login, make_question

ZURICH = ZoneInfo("Europe/Zurich")
SUMMER_UTC = datetime(2026, 7, 15, 19, 21, tzinfo=timezone.utc)
WINTER_UTC = datetime(2026, 1, 15, 19, 21, tzinfo=timezone.utc)
SEASONS = pytest.mark.parametrize(
    ("moment", "local"),
    [(SUMMER_UTC, "21:21"), (WINTER_UTC, "20:21")],
    ids=["summer", "winter"],
)

_MIGRATION_PATH = (
    Path(__file__).resolve().parent.parent
    / "alembic"
    / "versions"
    / "2026_12_26_ex50_review_chat_prompt_timestamptz.py"
)


def _migration():
    spec = importlib.util.spec_from_file_location("ex50_migration", _MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(db, step) -> None:
    with Operations.context(MigrationContext.configure(db.connection())):
        step()


def _zurich_session(db) -> None:
    db.execute(text("SET LOCAL TIME ZONE 'Europe/Zurich'"))


def _parse(serialized: str) -> datetime:
    parsed = datetime.fromisoformat(serialized)
    assert parsed.tzinfo is not None, f"timestamp without offset: {serialized!r}"
    return parsed


def _question_with_comment(db, inst, author, moment):
    question = make_question(
        db, inst.id, author.id, status="approved", reviewed_at=moment
    )
    comment = ReviewComment(
        question_id=question.id, comment_text="Hinweis", author="A", created_at=moment
    )
    db.add(comment)
    db.commit()
    return question, comment


@pytest.mark.parametrize(
    "column",
    [
        QuestionReview.__table__.c.reviewed_at,
        QuestionVersion.__table__.c.reviewed_at,
        ReviewComment.__table__.c.created_at,
    ],
    ids=str,
)
def test_model_columns_are_timezone_aware(column):
    assert column.type.timezone is True


@SEASONS
def test_api_delivers_local_time_for_zurich(wf_db, wf_client, wf_world, moment, local):
    inst, author, _ = wf_world
    question, _ = _question_with_comment(wf_db, inst, author, moment)
    login(wf_client, author)

    detail = wf_client.get(f"{BASE}/{question.id}/review")
    comments = wf_client.get(f"{BASE}/{question.id}/comments")

    assert detail.status_code == 200, detail.text
    assert comments.status_code == 200, comments.text
    for value in (
        detail.json()["reviewed_at"],
        detail.json()["comments"][0]["created_at"],
        comments.json()[0]["created_at"],
    ):
        assert _parse(value).astimezone(ZURICH).strftime("%H:%M") == local


@pytest.mark.parametrize("decision", ["start-review", "approve", "reject"])
def test_review_actions_store_the_current_instant(wf_db, wf_client, wf_world, decision):
    inst, author, reviewer = wf_world
    question = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _zurich_session(wf_db)
    login(wf_client, reviewer)

    response = wf_client.post(
        f"{BASE}/{question.id}/{decision}", json={"reason": "Nicht eindeutig"}
    )

    assert response.status_code == 200, response.text
    reviewed_at = _parse(response.json()["reviewed_at"])
    assert abs(datetime.now(timezone.utc) - reviewed_at) < timedelta(minutes=5)


@SEASONS
def test_migration_reads_naive_values_as_utc(wf_db, wf_world, moment, local):
    inst, author, _ = wf_world
    question, comment = _question_with_comment(wf_db, inst, author, moment)
    migration = _migration()
    _zurich_session(wf_db)

    def stored():
        return [
            wf_db.execute(text(sql), {"id": row_id}).scalar_one()
            for sql, row_id in (
                (
                    "SELECT reviewed_at FROM question_reviews WHERE id = :id",
                    question.id,
                ),
                (
                    "SELECT reviewed_at FROM question_versions WHERE question_id = :id",
                    question.id,
                ),
                ("SELECT created_at FROM review_comments WHERE id = :id", comment.id),
            )
        ]

    naive = moment.replace(tzinfo=None)
    _run(wf_db, migration.downgrade)
    assert stored() == [naive] * 3

    _run(wf_db, migration.upgrade)
    assert stored() == [moment] * 3
    assert {v.astimezone(ZURICH).strftime("%H:%M") for v in stored()} == {local}

    # Columns that already have the target type must not be converted again.
    _run(wf_db, migration.upgrade)
    assert stored() == [moment] * 3

    _run(wf_db, migration.downgrade)
    assert stored() == [naive] * 3
