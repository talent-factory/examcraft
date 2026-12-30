"""Re-grading a question must not stop the API (EXAMCRAFT-439).

The API has one event loop. The model calls of a re-grade take minutes; run on
the loop, or with the grade rows locked, they hold up every other request.

``TestClient`` with the shared ``test_db`` session cannot show that, so these
tests use one session per request against committed rows. The event loop runs in
the test itself: a handler that blocks it also blocks the test, which is why the
held model call gives up after ``_HOLD_SECONDS``.
"""

import asyncio
import threading
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import Depends, FastAPI
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker
from starlette.exceptions import HTTPException as StarletteHTTPException

from api import grades as grades_api
from database import get_db
from enums import GradeStatus
from main import app_http_exception_handler
from models.auth import User
from models.exam import ExamQuestion
from models.question_version import QuestionVersion
from models.submission import Attempt, AttemptAnswer, Grade, GradeHistory, Submission
from services.grading.llm_grader import LlmGradeOutcome
from services.grading_service import GradingService, QuestionVersionChangedError
from services.question_version_service import create_question
from tests.test_review_queue_api import (
    _make_institution,
    _make_user,
    _seed_exam_with_proposed_grades,
)
from utils.auth_utils import get_current_active_user, get_current_user

pytestmark = pytest.mark.real_commit

_HOLD_SECONDS = 5


class _HeldModel:
    """The first model call waits for ``release``; every call gives 3 points."""

    def __init__(self):
        self.calling = threading.Event()
        self.release = threading.Event()
        self.timed_out = False
        self.failed = False

    def compute(self, _service, **_kw):
        if not self.calling.is_set():
            self.calling.set()
            self.timed_out = not self.release.wait(_HOLD_SECONDS)
        return LlmGradeOutcome(
            points_awarded=0.0 if self.failed else 3.0,
            points_max=4.0,
            confidence=0.0 if self.failed else 0.9,
            rationale="Neu",
            matched_aspects=[],
            missing_aspects=[],
            llm_failed=self.failed,
        )

    async def wait_until_called(self):
        for _ in range(500):
            if self.calling.is_set():
                return
            await asyncio.sleep(0.01)
        raise AssertionError("the re-grade never reached the model")


@pytest.fixture
def model(monkeypatch):
    held = _HeldModel()
    monkeypatch.setattr(
        GradingService, "_compute_outcome", lambda s, **kw: held.compute(s, **kw)
    )
    yield held
    held.release.set()


@pytest.fixture
def seeded(wf_db):
    inst = _make_institution(wf_db, "ex439")
    user = _make_user(wf_db, inst, email="ex439@rq.org")
    exam, grades = _seed_exam_with_proposed_grades(wf_db, inst, count=2)
    position = wf_db.query(ExamQuestion.id).filter_by(exam_id=exam.id).scalar()
    return SimpleNamespace(
        inst_id=inst.id,
        user_id=user.id,
        exam_id=exam.id,
        position=position,
        grade_ids=[g.id for g in grades],
        regrade_url=f"/api/v1/exams/{exam.id}/questions/{position}/regrade",
    )


@pytest.fixture
def api(test_engine, seeded):
    # A blocked query fails instead of hanging the run.
    engine = create_engine(
        test_engine.url, connect_args={"options": "-c lock_timeout=8s"}
    )
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    # Whether each request still held a transaction when ``get_db`` cleaned up.
    seeded.open_at_cleanup = []

    def _get_db():
        db = factory()
        try:
            yield db
        finally:
            seeded.open_at_cleanup.append(db.in_transaction())
            db.close()

    def _current_user(db: Session = Depends(get_db)):
        return db.get(User, seeded.user_id)

    app = FastAPI()
    app.include_router(grades_api.router_grades)
    app.include_router(grades_api.router_exams_review_queue)
    app.add_exception_handler(StarletteHTTPException, app_http_exception_handler)
    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_current_user] = _current_user
    app.dependency_overrides[get_current_active_user] = _current_user

    @app.get("/ping")
    async def ping():
        return "pong"

    yield lambda: httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )
    engine.dispose()


def _regrade_url(seeded, kind):
    if kind == "question":
        return seeded.regrade_url
    return f"/api/v1/grades/{seeded.grade_ids[0]}/regrade"


def _grade(wf_db, grade_id):
    wf_db.rollback()
    wf_db.expire_all()
    return wf_db.get(Grade, grade_id)


@pytest.mark.asyncio
async def test_other_requests_are_answered_during_a_regrade(api, model, seeded):
    async with api() as client:
        regrade = asyncio.create_task(client.post(seeded.regrade_url))
        await model.wait_until_called()

        ping = await client.get("/ping")
        queue = await client.get(f"/api/v1/exams/{seeded.exam_id}/review-queue")

        assert (ping.status_code, queue.status_code) == (200, 200)
        assert not regrade.done(), "answered only after the re-grade"
        model.release.set()
        response = await regrade
    assert not model.timed_out
    assert response.status_code == 200, response.text
    assert response.json() == {
        "exam_question_id": seeded.position,
        "regraded_count": 2,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["question", "single"])
@pytest.mark.parametrize("model_fails", [False, True])
async def test_override_during_a_regrade_is_answered_and_kept(
    api, model, seeded, wf_db, kind, model_fails
):
    """2.0 are the points from before: only the status differs."""
    model.failed = model_fails
    grade_id = seeded.grade_ids[0]
    async with api() as client:
        regrade = asyncio.create_task(client.post(_regrade_url(seeded, kind)))
        await model.wait_until_called()

        override = await client.post(
            f"/api/v1/grades/{grade_id}/override",
            json={"points_awarded": 2.0, "reviewer_note": "Von Hand"},
        )

        assert override.status_code == 200, override.text
        assert not regrade.done(), "answered only after the re-grade"
        model.release.set()
        response = await regrade
    assert not model.timed_out
    if kind == "question":
        assert response.status_code == 200, response.text
        assert response.json()["regraded_count"] == (0 if model_fails else 1)
    else:
        assert response.status_code == 409, response.text
        assert response.json()["error_code"] == "grades_regrade_manual_override"
    kept = _grade(wf_db, grade_id)
    assert (kept.status, kept.points_awarded, kept.reviewer_note) == (
        GradeStatus.MANUAL_OVERRIDE.value,
        2.0,
        "Von Hand",
    )


@pytest.mark.asyncio
async def test_approval_during_a_regrade_goes_back_to_proposed(
    api, model, seeded, wf_db
):
    """It covered the old proposal; the history names the state it replaced."""
    grade_id = seeded.grade_ids[0]
    async with api() as client:
        regrade = asyncio.create_task(client.post(seeded.regrade_url))
        await model.wait_until_called()
        approve = await client.post(f"/api/v1/grades/{grade_id}/approve")
        model.release.set()
        response = await regrade
    assert (approve.status_code, response.status_code) == (200, 200)
    grade = _grade(wf_db, grade_id)
    assert (grade.status, grade.points_awarded) == (GradeStatus.PROPOSED.value, 3.0)
    assert grade.reviewer_id is None
    last = (
        wf_db.query(GradeHistory)
        .filter_by(grade_id=grade_id)
        .order_by(GradeHistory.id.desc())
        .first()
    )
    assert (last.old_status, last.new_status) == ("approved", "proposed")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["question", "single"])
async def test_result_for_a_replaced_question_version_is_discarded(
    api, model, seeded, wf_db, kind
):
    """A re-pin starts its own re-grade; ours was measured on the old version."""
    other = create_question(
        wf_db,
        content={
            "question_text": "Neue Fassung",
            "question_type": "open_ended",
            "correct_answer": "Andere Musterlösung",
            "difficulty": "medium",
            "topic": "OOP",
        },
        institution_id=seeded.inst_id,
    )
    wf_db.flush()
    new_version = wf_db.query(QuestionVersion.id).filter_by(question_id=other.id)
    new_version_id = new_version.scalar()
    wf_db.commit()
    async with api() as client:
        regrade = asyncio.create_task(client.post(_regrade_url(seeded, kind)))
        await model.wait_until_called()
        wf_db.query(ExamQuestion).filter_by(id=seeded.position).update(
            {"question_version_id": new_version_id}
        )
        wf_db.commit()
        model.release.set()
        response = await regrade
    assert response.status_code == 409, response.text
    assert response.json()["error_code"] == "exams_repin_job_running"
    assert _grade(wf_db, seeded.grade_ids[0]).points_awarded == 2.0


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["question", "single"])
async def test_answers_emptied_during_a_regrade_keep_their_grade(
    api, model, seeded, wf_db, kind
):
    async with api() as client:
        regrade = asyncio.create_task(client.post(_regrade_url(seeded, kind)))
        await model.wait_until_called()
        answer = wf_db.get(Grade, seeded.grade_ids[0]).attempt_answer_id
        attempt_id = wf_db.get(AttemptAnswer, answer).attempt_id
        wf_db.query(Attempt).filter_by(id=attempt_id).update(
            {"answers_purged_at": datetime.now(timezone.utc)}
        )
        wf_db.commit()
        model.release.set()
        response = await regrade
    assert response.status_code == 409, response.text
    assert response.json()["error_code"] == "exams_regrade_answers_purged"
    assert [_grade(wf_db, i).points_awarded for i in seeded.grade_ids] == [2.0, 2.0]


@pytest.mark.parametrize("points", [2.0, 1.0])
def test_override_writes_all_fields_over_a_grade_changed_meanwhile(
    seeded, wf_db, test_engine, points
):
    """The handler has loaded the grade before; a re-grade commits in between.
    Without a fresh read, unchanged points would stay those of the re-grade."""
    grade_id = seeded.grade_ids[0]
    stale = wf_db.get(Grade, grade_id)
    assert stale.points_awarded == 2.0
    with Session(test_engine) as other:
        other.query(Grade).filter_by(id=grade_id).update({"points_awarded": 3.0})
        other.commit()

    GradingService(wf_db).override_grade(
        grade_id=grade_id, reviewer_id=seeded.user_id, points_awarded=points
    )
    wf_db.commit()

    kept = _grade(wf_db, grade_id)
    assert (kept.status, kept.points_awarded) == ("manual_override", points)


@pytest.mark.asyncio
async def test_total_follows_an_override_corrected_during_a_regrade(
    api, model, seeded, wf_db
):
    """A second attempt, overridden before the re-grade and corrected during it:
    the re-grade skips that grade, but the total is computed from it."""
    first = wf_db.get(
        AttemptAnswer, wf_db.get(Grade, seeded.grade_ids[0]).attempt_answer_id
    )
    submission_id = wf_db.get(Attempt, first.attempt_id).submission_id
    wf_db.query(Submission).filter_by(id=submission_id).update(
        {"scoring_strategy": "best"}
    )
    attempt = Attempt(
        submission_id=submission_id,
        institution_id=seeded.inst_id,
        attempt_number=2,
        source="moodle_csv",
        source_attempt_id="st0|2",
    )
    wf_db.add(attempt)
    wf_db.flush()
    answer = AttemptAnswer(
        attempt_id=attempt.id, exam_question_id=seeded.position, given_answer="x"
    )
    wf_db.add(answer)
    wf_db.flush()
    overridden = Grade(
        attempt_answer_id=answer.id,
        points_awarded=1.0,
        points_max=4.0,
        status=GradeStatus.MANUAL_OVERRIDE.value,
    )
    wf_db.add(overridden)
    wf_db.commit()
    overridden_id = overridden.id

    async with api() as client:
        regrade = asyncio.create_task(client.post(seeded.regrade_url))
        await model.wait_until_called()
        corrected = await client.post(
            f"/api/v1/grades/{overridden_id}/override", json={"points_awarded": 4.0}
        )
        assert not regrade.done(), "answered only after the re-grade"
        model.release.set()
        response = await regrade
    assert not model.timed_out
    assert (corrected.status_code, response.status_code) == (200, 200)
    assert _grade(wf_db, overridden_id).points_awarded == 4.0
    assert wf_db.get(Submission, submission_id).total_points_awarded == 4.0


async def _wait_for_blocked_query(engine):
    for _ in range(500):
        with engine.connect() as connection:
            waiting = connection.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity WHERE "
                    "datname = current_database() AND wait_event_type = 'Lock'"
                )
            ).scalar()
        if waiting:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the request never waited for the row lock")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action", ["approve", "override", "mark-viewed", "bulk-approve"]
)
async def test_waiting_for_a_locked_grade_does_not_stop_the_api(
    api, seeded, wf_db, test_engine, action
):
    """``wf_db`` plays a re-grade that has written but not committed yet. The
    waiting request must then act on the committed state."""
    grade_id = seeded.grade_ids[0]
    grade = wf_db.query(Grade).filter_by(id=grade_id)
    if action != "mark-viewed":
        grade.update(
            {"viewed_at": datetime.now(timezone.utc), "viewed_by": seeded.user_id}
        )
        wf_db.commit()
    grade.update({"points_awarded": 3.0, "viewed_at": None, "viewed_by": None})
    selection = {"exam_id": seeded.exam_id, "grade_ids": [grade_id]}
    url, body = {
        "approve": (f"/api/v1/grades/{grade_id}/approve", None),
        "override": (f"/api/v1/grades/{grade_id}/override", {"points_awarded": 2.0}),
        "mark-viewed": ("/api/v1/grades/mark-viewed", selection),
        "bulk-approve": ("/api/v1/grades/bulk-approve", selection),
    }[action]
    async with api() as client:
        call = asyncio.create_task(client.post(url, json=body))
        await _wait_for_blocked_query(test_engine)
        ping = await client.get("/ping")
        assert ping.status_code == 200
        assert not call.done()
        wf_db.commit()
        response = await call

    if action == "bulk-approve":
        # The new proposal has not been viewed.
        assert response.status_code == 409, response.text
        assert _grade(wf_db, grade_id).status == GradeStatus.PROPOSED.value
        return
    assert response.status_code == 200, response.text
    if action != "mark-viewed":
        entry = wf_db.query(GradeHistory).filter_by(grade_id=grade_id).one()
        assert entry.old_points == 3.0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["override", "repin-question", "repin-single", "crash"]
)
async def test_errors_release_the_locks_before_the_cleanup(
    api, model, seeded, monkeypatch, case
):
    model.release.set()

    def repinned(*_a, **_kw):
        raise QuestionVersionChangedError("re-pinned")

    def crash(*_a, **_kw):
        raise RuntimeError("boom")

    if case.startswith("repin"):
        monkeypatch.setattr(GradingService, "_lock_grades_for_regrade", repinned)
    if case == "crash":
        monkeypatch.setattr(GradingService, "_refresh_submission_aggregate", crash)
    url, body, status = {
        "override": (
            f"/api/v1/grades/{seeded.grade_ids[0]}/override",
            {"points_awarded": 99.0},
            422,
        ),
        "repin-question": (seeded.regrade_url, None, 409),
        "repin-single": (_regrade_url(seeded, "single"), None, 409),
        "crash": (seeded.regrade_url, None, 500),
    }[case]
    async with api() as client:
        response = await client.post(url, json=body)
    assert response.status_code == status, response.text
    assert seeded.open_at_cleanup == [False]


@pytest.mark.asyncio
@pytest.mark.parametrize("foreign", ["exam", "position"])
async def test_question_regrade_rejects_a_foreign_tenant(
    api, model, seeded, wf_db, foreign
):
    model.release.set()
    other = _make_institution(wf_db, "ex439-other")
    exam, grades = _seed_exam_with_proposed_grades(wf_db, other, count=1)
    position = wf_db.query(ExamQuestion.id).filter_by(exam_id=exam.id).scalar()
    exam_id = exam.id if foreign == "exam" else seeded.exam_id
    grade_id = grades[0].id
    wf_db.commit()

    async with api() as client:
        response = await client.post(
            f"/api/v1/exams/{exam_id}/questions/{position}/regrade"
        )

    assert response.status_code == 404, response.text
    assert not model.calling.is_set()
    assert _grade(wf_db, grade_id).points_awarded == 2.0


# ---------------------------------------------------------------------------
# Submission totals under concurrent changes
# ---------------------------------------------------------------------------


@pytest.fixture
def pair(seeded, wf_db):
    """One submission with two open answers of 2 points on two questions."""
    answer = wf_db.get(
        AttemptAnswer, wf_db.get(Grade, seeded.grade_ids[0]).attempt_answer_id
    )
    question = create_question(
        wf_db,
        content={
            "question_text": "Zweite Frage",
            "question_type": "open_ended",
            "correct_answer": "B",
            "difficulty": "medium",
            "topic": "OOP",
        },
        institution_id=seeded.inst_id,
    )
    wf_db.flush()
    position = ExamQuestion(
        exam_id=seeded.exam_id, question_id=question.id, position=2, points=4.0
    )
    wf_db.add(position)
    wf_db.flush()
    second = AttemptAnswer(
        attempt_id=answer.attempt_id, exam_question_id=position.id, given_answer="y"
    )
    wf_db.add(second)
    wf_db.flush()
    grade = Grade(
        attempt_answer_id=second.id,
        points_awarded=2.0,
        points_max=4.0,
        status=GradeStatus.PROPOSED.value,
    )
    wf_db.add(grade)
    wf_db.flush()
    submission_id = wf_db.get(Attempt, answer.attempt_id).submission_id
    GradingService(wf_db)._refresh_submission_aggregate(submission_id)
    wf_db.commit()
    return SimpleNamespace(
        first=seeded.grade_ids[0], second=grade.id, submission_id=submission_id
    )


class _GraderWithHook:
    """Real path up to the model: it loads the submission before the call."""

    def __init__(self, hook):
        self.hook = hook
        self.model = None

    def grade(self, **_kw):
        self.hook()
        return LlmGradeOutcome(
            points_awarded=3.0,
            points_max=4.0,
            confidence=0.9,
            rationale="Neu",
            matched_aspects=[],
            missing_aspects=[],
        )


def _submission(wf_db, pair):
    wf_db.rollback()
    wf_db.expire_all()
    return wf_db.get(Submission, pair.submission_id)


@pytest.mark.parametrize("change", ["approve", "override"])
def test_regrade_updates_a_submission_changed_during_the_model_call(
    seeded, pair, wf_db, test_engine, change
):
    """The new aggregate equals the one from before the call. Compared with that
    stale state nothing would be written, and the submission would stay
    ``fully_reviewed`` with an open proposal, or keep a wrong total."""
    with Session(test_engine) as db:
        if change == "approve":
            GradingService(db).approve_grade(
                grade_id=pair.second, reviewer_id=seeded.user_id
            )
        db.commit()

    def meanwhile():
        with Session(test_engine) as other:
            service = GradingService(other)
            if change == "approve":
                service.approve_grade(grade_id=pair.first, reviewer_id=seeded.user_id)
            else:
                service.override_grade(
                    grade_id=pair.second, reviewer_id=seeded.user_id, points_awarded=1.0
                )
            other.commit()

    with Session(test_engine, autoflush=False) as db:
        GradingService(
            db, llm_grader=_GraderWithHook(meanwhile)
        ).regrade_after_correct_answer_update(
            exam_question_id=seeded.position,
            only_answer_ids={wf_db.get(Grade, pair.first).attempt_answer_id},
        )
        db.commit()

    submission = _submission(wf_db, pair)
    assert submission.grade_status == "partially_reviewed"
    assert submission.total_points_awarded == (5.0 if change == "approve" else 4.0)


@pytest.mark.asyncio
async def test_two_overrides_in_one_submission_both_count(
    api, seeded, pair, wf_db, test_engine
):
    with Session(test_engine) as first:
        GradingService(first).override_grade(
            grade_id=pair.first, reviewer_id=seeded.user_id, points_awarded=4.0
        )
        async with api() as client:
            second = asyncio.create_task(
                client.post(
                    f"/api/v1/grades/{pair.second}/override",
                    json={"points_awarded": 1.0},
                )
            )
            await _wait_for_blocked_query(test_engine)
            first.commit()
            response = await second
    assert response.status_code == 200, response.text
    submission = _submission(wf_db, pair)
    assert submission.total_points_awarded == 5.0
    assert submission.grade_status == "fully_reviewed"


# ---------------------------------------------------------------------------
# Running import
# ---------------------------------------------------------------------------


def _outcome():
    return _GraderWithHook(lambda: None).grade()


def _answer_ids(wf_db, grade_ids):
    return [wf_db.get(Grade, i).attempt_answer_id for i in grade_ids]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["approve", "override", "bulk-approve", "regrade"])
async def test_no_deadlock_with_a_running_import(
    api, model, seeded, pair, wf_db, test_engine, action
):
    """The import holds its submissions (``total_points_max``) and then writes
    their grades."""
    model.release.set()
    precomputed = {i: _outcome() for i in _answer_ids(wf_db, [pair.first, pair.second])}
    grade = wf_db.query(Grade).filter_by(id=pair.first)
    grade.update({"viewed_at": datetime.now(timezone.utc), "viewed_by": seeded.user_id})
    wf_db.commit()
    url, body = {
        "approve": (f"/api/v1/grades/{pair.first}/approve", None),
        "override": (f"/api/v1/grades/{pair.first}/override", {"points_awarded": 1.0}),
        "bulk-approve": (
            "/api/v1/grades/bulk-approve",
            {"exam_id": seeded.exam_id, "grade_ids": [pair.first]},
        ),
        "regrade": (seeded.regrade_url, None),
    }[action]

    with Session(test_engine, autoflush=False) as importing:
        importing.query(Submission).filter_by(id=pair.submission_id).update(
            {"total_points_max": 99.0}
        )
        async with api() as client:
            call = asyncio.create_task(client.post(url, json=body))
            await _wait_for_blocked_query(test_engine)
            GradingService(importing).grade_submission(
                pair.submission_id, precomputed_open_ended=precomputed
            )
            importing.commit()
            response = await call

    # The import replaced the viewed proposal before the bulk approval got it.
    assert response.status_code == (409 if action == "bulk-approve" else 200), (
        response.text
    )


def test_import_keeps_an_override_saved_during_its_model_calls(
    seeded, pair, wf_db, test_engine
):
    precomputed = {i: _outcome() for i in _answer_ids(wf_db, [pair.first, pair.second])}
    with Session(test_engine, autoflush=False) as importing:
        # Loaded for the model calls, before the override.
        loaded = importing.query(Grade).all()
        with Session(test_engine) as other:
            GradingService(other).override_grade(
                grade_id=pair.first, reviewer_id=seeded.user_id, points_awarded=1.0
            )
            other.commit()
        GradingService(importing).grade_submission(
            pair.submission_id, precomputed_open_ended=precomputed
        )
        importing.commit()
        del loaded

    kept = _grade(wf_db, pair.first)
    assert (kept.status, kept.points_awarded) == ("manual_override", 1.0)
    assert _submission(wf_db, pair).total_points_awarded == 4.0
