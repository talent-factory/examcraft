"""Monthly question quota (EXAMCRAFT-444, 445): simultaneous requests, deleted
questions, and the month from which created questions are counted."""

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from errors import AppHTTPException
from models.auth import Institution, User
from models.question_generation_job import QuestionGenerationJob
from models.question_review import QuestionReview
from models.rbac import ResourceUsage
from services import question_quota as quota
from services.generation_job_state import record_terminal
from services.rbac_service import RBACService
from tests.db_isolation import committing_session
from tests.review_workflow_support import (
    BASE,
    login,
    make_institution,
    make_question,
    make_user,
)
from utils.tenant_utils import SubscriptionLimits

DEPLOY = datetime(2027, 1, 20, 9, 0, tzinfo=UTC)
LAST_DAY = datetime(2027, 1, 31, 23, 59, 59, tzinfo=UTC)
FEBRUARY = datetime(2027, 2, 1, tzinfo=UTC)
MARCH = datetime(2027, 3, 1, tzinfo=UTC)


def _drop_markers(db):
    db.query(ResourceUsage).filter_by(resource_type=quota._START_MARKER).delete()


def _start_counting(db):
    """As if the update had been deployed last month."""
    last_month = datetime.now(UTC).replace(day=1) - timedelta(days=1)
    _drop_markers(db)
    quota.ensure_counting_start(db, now=last_month)
    db.commit()


def _record_start(db, started):
    """The marker of the app start: counting since last month or from the next."""
    if started:
        _start_counting(db)
    else:
        quota.ensure_counting_start(db)
        db.commit()


@pytest.fixture
def world(test_db):
    _drop_markers(test_db)
    inst = make_institution(test_db)
    user = make_user(test_db, inst.id, ["create_questions", "delete_questions"])
    test_db.commit()
    return SimpleNamespace(db=test_db, inst=inst, user=user)


def _limit(world, limit):
    world.inst.max_questions_per_month = limit
    world.db.commit()


def _job(db, user, count, **fields):
    job = QuestionGenerationJob(
        task_id=f"t-{datetime.now(UTC).timestamp()}-{count}",
        user_id=user.id,
        question_count=count,
        **fields,
    )
    db.add(job)
    db.commit()
    return job


def _used(world, **kwargs):
    return quota.questions_used(world.db, world.inst.id, **kwargs)


# --- Start of the counting ---------------------------------------------------


def _question_at(world, created_at):
    question = make_question(
        world.db, world.inst.id, world.user.id, created_at=created_at
    )
    quota.count_questions(world.db, world.inst.id, 1, now=created_at)
    world.db.commit()
    return question


def test_deleted_questions_free_quota_in_the_month_of_the_deploy(world):
    quota.ensure_counting_start(world.db, now=DEPLOY)
    question = _question_at(world, DEPLOY)
    assert _used(world, now=LAST_DAY) == 1

    world.db.delete(question)
    world.db.commit()

    assert _used(world, now=LAST_DAY) == 0


def test_deleted_questions_stay_counted_from_the_next_month_on(world):
    quota.ensure_counting_start(world.db, now=DEPLOY)
    _question_at(world, DEPLOY)
    question = _question_at(world, FEBRUARY)
    # January's question does not carry over.
    assert _used(world, now=FEBRUARY) == 1

    world.db.delete(question)
    world.db.commit()

    assert _used(world, now=FEBRUARY + timedelta(days=20)) == 1
    assert _used(world, now=MARCH) == 0


def test_later_starts_and_months_do_not_move_the_counting_start(world):
    quota.ensure_counting_start(world.db, now=DEPLOY)
    for later in (DEPLOY + timedelta(days=1), FEBRUARY, MARCH):
        quota.ensure_counting_start(world.db, now=later)
        quota.reserve_questions(world.db, world.inst, 1, now=later)
        world.db.commit()

    assert quota._counting_start(world.db) == FEBRUARY


def test_the_counting_start_outlives_the_first_institutions(world):
    quota.ensure_counting_start(world.db, now=DEPLOY)
    later = make_institution(world.db)
    quota.ensure_counting_start(world.db, now=MARCH)

    world.db.query(ResourceUsage).filter(
        ResourceUsage.resource_type == quota._START_MARKER,
        ResourceUsage.institution_id != later.id,
    ).delete()

    assert quota._counting_start(world.db) == FEBRUARY


def test_deploy_in_december_starts_in_january(world):
    quota.ensure_counting_start(world.db, now=datetime(2026, 12, 31, 23, 0, tzinfo=UTC))
    assert quota._counting_start(world.db) == datetime(2027, 1, 1, tzinfo=UTC)


def test_first_reservation_records_a_missing_start(world):
    quota.reserve_questions(world.db, world.inst, 1, now=DEPLOY)
    assert quota._counting_start(world.db) == FEBRUARY


def test_app_start_records_the_counting_start(world):
    from scripts import seed_rbac_data

    with (
        patch.object(seed_rbac_data, "SessionLocal", lambda: world.db),
        patch.object(world.db, "close"),
    ):
        seed_rbac_data.main()

    start = quota._counting_start(world.db)
    assert start == quota._month(None)[1]


def test_returned_questions_have_their_own_count_until_the_start(world):
    """Before the start neither count moves the other, afterwards it is one."""
    quota.ensure_counting_start(world.db, now=DEPLOY)
    for now, stored, returned in ((DEPLOY, 1, 3), (FEBRUARY, 4, 4)):
        _question_at(world, now)
        quota.count_questions(world.db, world.inst.id, 3, stored=False, now=now)
        world.db.commit()

        assert _used(world, now=now) == stored
        assert _used(world, now=now, stored=False) == returned


# --- Open work ---------------------------------------------------------------


@pytest.mark.parametrize("started", [False, True])
@pytest.mark.parametrize("status", ["FAILURE", "REVOKED"])
def test_a_job_holds_its_questions_until_it_fails(world, started, status):
    if started:
        _start_counting(world.db)
    _limit(world, 10)
    job = _job(world.db, world.user, 8)
    assert _used(world) == 8
    with pytest.raises(AppHTTPException) as exc:
        quota.reserve_questions(world.db, world.inst, 3)
    assert exc.value.error_code == "tenant_question_limit_reached"
    assert exc.value.error_params == {"existing": 8, "requested": 3, "limit": 10}

    with (
        patch("database.SessionLocal", lambda: world.db),
        patch.object(world.db, "close"),
    ):
        record_terminal(job.task_id, status, retry=False)

    assert _used(world) == 0
    quota.reserve_questions(world.db, world.inst, 10)


def test_job_the_watchdog_cannot_decide_stops_counting(world):
    now = datetime.now(UTC)
    _job(world.db, world.user, 3, created_at=now - timedelta(hours=8))
    _job(world.db, world.user, 5, created_at=now - quota.JOB_MAX_AGE)
    assert _used(world, now=now) == 3


def test_jobs_of_another_institution_do_not_count(world):
    other = make_institution(world.db)
    _job(world.db, make_user(world.db, other.id, []), 8)
    assert _used(world) == 0


@pytest.mark.parametrize("started", [False, True])
def test_finished_job_counts_what_it_delivered(world, started):
    """Eight requested, two delivered: six are free again. A second delivery of
    the message adds nothing."""
    from tasks import question_tasks

    if started:
        _start_counting(world.db)
    job = _job(world.db, world.user, 8)
    question = SimpleNamespace(
        question_text="Was ist ein Heap?",
        question_type="open_ended",
        options=None,
        correct_answer="Ein Baum",
        explanation=None,
        difficulty="easy",
        source_chunks=[],
        source_documents=[],
        confidence_score=0.9,
    )
    result = SimpleNamespace(
        questions=[question, question], exam_id="e", quality_metrics={}
    )
    rag_request = SimpleNamespace(
        topic="Heaps", language="de", tag_ids=None, framework_id=None
    )

    def save():
        with (
            patch("database.SessionLocal", lambda: world.db),
            patch.object(world.db, "close"),
        ):
            return question_tasks._save_generation(
                job.task_id, result, rag_request, world.user.id, world.inst.id
            )

    ids = save()
    assert len(ids) == 2
    assert _used(world) == 2
    assert save() is None
    assert _used(world) == 2

    world.db.query(QuestionReview).filter(QuestionReview.id.in_(ids)).delete()
    world.db.commit()
    assert _used(world) == (2 if started else 0)


@pytest.mark.parametrize("stored", [True, False])
@pytest.mark.parametrize("now", [DEPLOY, FEBRUARY])
def test_lease_holds_until_released_counted_or_expired(world, now, stored):
    quota.ensure_counting_start(world.db, now=DEPLOY)
    _limit(world, 5)

    def lease():
        return quota.open_lease(world.db, world.inst, 5, stored=stored, now=now)

    released = lease()
    assert _used(world, now=now, stored=stored) == 5
    with pytest.raises(AppHTTPException):
        lease()
    quota.release_lease(world.db, released, world.inst.id)
    assert _used(world, now=now, stored=stored) == 0

    counted = lease()
    quota.count_questions(
        world.db, world.inst.id, 0, stored=stored, lease=counted, now=now
    )
    world.db.commit()
    assert _used(world, now=now, stored=stored) == 0

    lease()  # its process dies
    now += quota.LEASE_MAX_AGE
    assert _used(world, now=now, stored=stored) == 0
    lease()
    leases = world.db.query(ResourceUsage).filter(
        ResourceUsage.resource_type.like("question_lease:%")
    )
    assert leases.count() == 1


def test_release_never_raises(world):
    with patch.object(world.db, "execute", side_effect=RuntimeError("db down")):
        quota.release_lease(world.db, "question_lease:stored:x", 1)


# --- Superusers and unlimited institutions -----------------------------------


def test_unlimited_and_superuser_pass_but_are_counted(world):
    _start_counting(world.db)
    _limit(world, -1)
    quota.reserve_questions(world.db, world.inst, 10_000)
    quota.count_questions(world.db, world.inst.id, 7)
    _limit(world, 5)
    world.user.is_superuser = True

    quota.reserve_questions(world.db, world.inst, 1, user=world.user)

    # The limit applies to what was created while it was unlimited.
    assert _used(world) == 7
    with pytest.raises(AppHTTPException):
        quota.reserve_questions(world.db, world.inst, 1)


# --- Displays ----------------------------------------------------------------


@pytest.mark.parametrize("started", [False, True])
def test_displays_and_check_name_the_same_usage(world, started):
    if started:
        _start_counting(world.db)
    _limit(world, 10)
    _question_at(world, datetime.now(UTC))
    _job(world.db, world.user, 4)

    stats = SubscriptionLimits.get_usage_stats(world.inst, world.db)
    check = RBACService(world.db).check_resource_quota(
        world.inst.id, "questions_per_month", 5
    )
    with pytest.raises(AppHTTPException) as exc:
        quota.reserve_questions(world.db, world.inst, 6)

    assert stats["questions_this_month"]["current"] == 5
    assert check == {
        "allowed": True,
        "current_usage": 5,
        "quota_limit": 10,
        "remaining": 5,
        "requested": 5,
    }
    assert exc.value.error_params["existing"] == 5


# --- Endpoints ---------------------------------------------------------------


@pytest.mark.parametrize("started", [False, True])
def test_archived_and_deleted_question_over_the_api(
    wf_db, wf_client, wf_world, started, monkeypatch
):
    """Create, archive, delete for good, create again with a limit of one."""
    # No broker in the tests.
    monkeypatch.setattr("api.question_review.enqueue_question_sync", lambda *_: None)
    inst, _, _ = wf_world
    _drop_markers(wf_db)
    if started:
        _start_counting(wf_db)
    user = make_user(wf_db, inst.id, ["create_questions", "delete_questions"])
    inst.max_questions_per_month = 1
    wf_db.commit()
    login(wf_client, user)
    body = {
        "question_text": "Was ist ein Stack-Speicher?",
        "question_type": "open_ended",
        "difficulty": "easy",
        "topic": "Speicher",
    }

    created = wf_client.post(f"{BASE}/review", json=body)
    assert created.status_code == 201, created.text
    question = wf_db.get(QuestionReview, created.json()["id"])
    question.archived_at = datetime.now(UTC)
    wf_db.commit()
    deleted = wf_client.delete(f"{BASE}/{question.id}")
    assert deleted.status_code in (200, 204), deleted.text

    again = wf_client.post(f"{BASE}/review", json=body)
    assert again.status_code == (403 if started else 201), again.text


# --- Real connections --------------------------------------------------------


@pytest.fixture
def committed(test_engine):
    with committing_session(test_engine) as db:
        _drop_markers(db)
        inst = make_institution(db)
        user = make_user(db, inst.id, ["create_questions"])
        inst.max_questions_per_month = 20
        db.commit()
        yield SimpleNamespace(db=db, inst=inst, user=user)


def _outcomes(test_engine, committed, attempt, parallel):
    """Run ``attempt(db, institution, user)`` at the same time on own connections."""
    inst_id, user_id = committed.inst.id, committed.user.id
    barrier = threading.Barrier(parallel)

    def run(_):
        with Session(test_engine) as db:
            inst, user = db.get(Institution, inst_id), db.get(User, user_id)
            barrier.wait(timeout=20)
            try:
                attempt(db, inst, user)
                return "accepted"
            except AppHTTPException as exc:
                return exc.error_code

    with ThreadPoolExecutor(max_workers=parallel) as pool:
        return sorted(pool.map(run, range(parallel)))


# None: no marker yet. Inserting it serialises the requests as well, so only the
# other two cases prove the lock.
@pytest.mark.parametrize("started", [None, False, True])
@pytest.mark.parametrize("kind", ["job", "stored lease", "returned lease", "question"])
def test_simultaneous_requests_above_the_limit(test_engine, committed, started, kind):
    if started is not None:
        _record_start(committed.db, started)
    count = 1 if kind == "question" else 12
    if kind == "question":
        committed.inst.max_questions_per_month = 1
        committed.db.commit()

    def attempt(db, inst, user):
        if kind.endswith("lease"):
            quota.open_lease(db, inst, count, stored=kind == "stored lease")
            return
        inst_id = inst.id
        quota.reserve_questions(db, inst, count)
        if kind == "job":
            db.add(
                QuestionGenerationJob(
                    task_id=f"t-{threading.get_ident()}",
                    user_id=user.id,
                    question_count=count,
                )
            )
        else:
            make_question(db, inst_id, user.id)
            quota.count_questions(db, inst_id, 1)
        db.commit()

    assert (
        _outcomes(test_engine, committed, attempt, 5)
        == ["accepted"] + ["tenant_question_limit_reached"] * 4
    )


@pytest.mark.parametrize("started", [False, True])
def test_simultaneous_generate_exam_requests(test_engine, committed, started):
    """The endpoint itself: one job, one rejection."""
    from api import rag_exams

    _record_start(committed.db, started)
    inst_id, user_id = committed.inst.id, committed.user.id
    document = SimpleNamespace(status=rag_exams.DocumentStatus.PROCESSED)
    request = rag_exams.RAGExamRequestModel(
        topic="Heaps", document_ids=[1], question_count=12
    )

    async def both():
        with (
            Session(test_engine) as first,
            Session(test_engine) as second,
            patch.object(
                rag_exams.document_service, "get_document_by_id", return_value=document
            ),
            patch.object(rag_exams, "is_document_visible_for", return_value=True),
            patch.object(rag_exams, "generate_questions_task"),
        ):
            return await asyncio.gather(
                *(
                    rag_exams.generate_rag_exam(
                        request=request,
                        http_request=None,
                        current_user=db.get(User, user_id),
                        db=db,
                    )
                    for db in (first, second)
                ),
                return_exceptions=True,
            )

    results = asyncio.run(both())

    rejected = [r for r in results if isinstance(r, AppHTTPException)]
    assert [r.error_code for r in rejected] == ["tenant_question_limit_reached"]
    assert len(results) - len(rejected) == 1
    jobs = committed.db.query(QuestionGenerationJob).filter_by(user_id=user_id)
    assert [job.question_count for job in jobs] == [12]
    assert quota.questions_used(committed.db, inst_id) == 12


def test_lock_ends_with_a_rejection(test_engine, committed):
    """A rejected request must not hold up the others until its session closes."""
    inst = committed.inst
    with Session(test_engine) as rejected, Session(test_engine) as next_one:
        with pytest.raises(AppHTTPException):
            quota.reserve_questions(rejected, inst, 21)
        next_one.execute(text("SET lock_timeout = '2s'"))
        quota.reserve_questions(next_one, inst, 20)
        next_one.rollback()


def test_late_generation_does_not_deadlock_with_a_new_lease(test_engine, committed):
    """A generation outlived its lease and is counted while a new request, which
    removes expired leases, holds the counter."""
    _start_counting(committed.db)
    inst_id = committed.inst.id
    expired = quota.open_lease(
        committed.db, committed.inst, 5, now=datetime.now(UTC) - timedelta(hours=2)
    )
    pids = []

    def count():
        with Session(test_engine) as db:
            pids.append(db.scalar(text("SELECT pg_backend_pid()")))
            quota.count_questions(db, inst_id, 5, lease=expired)
            db.commit()

    def wait_until_blocked():
        waiting = text(
            "SELECT count(*) FROM pg_stat_activity"
            " WHERE pid = :pid AND wait_event_type = 'Lock'"
        )
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if pids:
                with test_engine.connect() as conn:
                    if conn.scalar(waiting, {"pid": pids[0]}):
                        return
            time.sleep(0.02)
        pytest.fail("count_questions did not wait for the counter")

    reserve = quota.reserve_questions
    with ThreadPoolExecutor(max_workers=1) as pool:
        counting = []

        def reserve_then_count(*args, **kwargs):
            reserve(*args, **kwargs)
            counting.append(pool.submit(count))
            wait_until_blocked()

        with patch.object(quota, "reserve_questions", reserve_then_count):
            quota.open_lease(committed.db, committed.inst, 3)
        counting[0].result(timeout=20)

    assert quota.questions_used(committed.db, inst_id) == 5 + 3


@pytest.mark.parametrize("by_superuser", [False, True])
def test_retry_above_the_limit_is_rejected(world, by_superuser):
    """The limit of the job owner applies, also when a superuser retries."""
    from api import rag_exams

    _limit(world, 7)
    failed = _job(
        world.db,
        world.user,
        8,
        status="FAILURE",
        request_data={"topic": "Heaps", "question_count": 8, "document_ids": [1]},
    )
    caller = world.user
    if by_superuser:
        caller = make_user(world.db, make_institution(world.db).id, [])
        caller.is_superuser = True
        world.db.commit()

    def retry():
        with (
            patch.object(rag_exams, "_documents_usable_by", return_value=True),
            patch.object(rag_exams, "generate_questions_task") as task,
        ):
            try:
                asyncio.run(
                    rag_exams.retry_generation(
                        task_id=failed.task_id,
                        http_request=None,
                        current_user=caller,
                        db=world.db,
                    )
                )
            finally:
                calls.append(task.apply_async.call_count)

    calls = []
    jobs = world.db.query(QuestionGenerationJob).filter_by(user_id=world.user.id)
    with pytest.raises(AppHTTPException) as exc:
        retry()
    assert exc.value.error_code == "tenant_question_limit_reached"
    assert calls == [0]
    assert jobs.count() == 1
    world.db.refresh(failed)
    assert failed.dismissed_at is None

    _limit(world, 8)
    retry()
    assert calls == [0, 1]
    assert _used(world) == 8


def _cancel_during(target, name, start):
    """Cancel the request while ``target.name`` runs in its thread."""
    original = getattr(target, name)
    entered = threading.Event()

    def slow(*args, **kwargs):
        entered.set()
        time.sleep(0.3)
        return original(*args, **kwargs)

    async def cancelled():
        request = asyncio.ensure_future(start())
        await asyncio.to_thread(entered.wait, 10)
        request.cancel()
        await asyncio.sleep(0.05)
        request.cancel()  # a second one must not leave the thread behind either
        with pytest.raises(asyncio.CancelledError):
            await request

    with patch.object(target, name, slow):
        asyncio.run(cancelled())


@pytest.fixture
def start_job(world):
    """Starts a job for 8 questions; yields the call and the mocked task."""
    from api import rag_exams

    document = SimpleNamespace(status=rag_exams.DocumentStatus.PROCESSED)
    request = rag_exams.RAGExamRequestModel(
        topic="Heaps", document_ids=[1], question_count=8
    )
    with (
        patch.object(
            rag_exams.document_service, "get_document_by_id", return_value=document
        ),
        patch.object(rag_exams, "is_document_visible_for", return_value=True),
        patch.object(rag_exams, "generate_questions_task") as task,
    ):
        yield (
            lambda: rag_exams.generate_rag_exam(
                request=request,
                http_request=None,
                current_user=world.user,
                db=world.db,
            ),
            task,
        )


def test_broker_failure_frees_the_questions(world, start_job):
    start, task = start_job
    _limit(world, 10)
    task.apply_async.side_effect = ConnectionError("broker down")
    with pytest.raises(AppHTTPException) as exc:
        asyncio.run(start())
    assert exc.value.error_code == "rag_task_queue_unavailable"
    assert _used(world) == 0


def test_job_cancelled_while_reserving_is_removed(world, start_job):
    from api import rag_exams

    start, task = start_job
    _cancel_during(rag_exams, "reserve_questions", start)
    task.apply_async.assert_not_called()
    assert world.db.query(QuestionGenerationJob).count() == 0
    assert _used(world) == 0


def test_retry_cancelled_while_reserving_leaves_the_failed_job(world):
    from api import rag_exams

    data = {"topic": "Heaps", "question_count": 8, "document_ids": [1]}
    failed = _job(world.db, world.user, 8, status="FAILURE", request_data=data)
    with (
        patch.object(rag_exams, "_documents_usable_by", return_value=True),
        patch.object(rag_exams, "generate_questions_task") as task,
    ):
        _cancel_during(
            rag_exams,
            "reserve_questions",
            lambda: rag_exams.retry_generation(
                task_id=failed.task_id,
                http_request=None,
                current_user=world.user,
                db=world.db,
            ),
        )
    task.apply_async.assert_not_called()
    world.db.refresh(failed)
    assert failed.dismissed_at is None
    assert _used(world) == 0


def test_job_stays_with_its_institution_when_the_user_moves(world, start_job):
    start, task = start_job
    asyncio.run(start())
    assert task.apply_async.call_args.kwargs["args"][2] == world.inst.id

    other = make_institution(world.db)
    world.user.institution_id = other.id
    world.db.commit()
    assert _used(world) == 8
    assert quota.questions_used(world.db, other.id) == 0


# --- POST /api/v1/questions/generate (synchronous, holds a lease) ------------


def _generate(db, user, count):
    import main

    return main.generate_questions_endpoint(
        request=main.GenerateQuestionsRequest(topic="Heaps", num_questions=count),
        http_request=None,
        current_user=user,
        db=db,
    )


def _model(*sessions, delivered=None, error=None):
    """Mocked model; no session may hold a transaction while it works."""

    async def generate(question_count, **_kwargs):
        await asyncio.sleep(0)
        assert not any(db.in_transaction() for db in sessions)
        if error is not None:
            raise error
        number = question_count if delivered is None else delivered
        return [{"question": f"Frage {i}?"} for i in range(number)]

    service = SimpleNamespace(generate_questions=generate)
    return patch("main.get_claude_service", return_value=service)


@pytest.mark.parametrize("started", [False, True])
def test_generate_counts_what_the_model_delivers(world, started):
    if started:
        _start_counting(world.db)
    with _model(world.db, delivered=2):
        result = asyncio.run(_generate(world.db, world.user, 8))
    assert result["count"] == 2
    assert _used(world) == 2


@pytest.mark.parametrize("error", [RuntimeError("LLM down"), asyncio.CancelledError()])
def test_generate_frees_the_questions_when_the_model_fails(world, error):
    _start_counting(world.db)
    with (
        _model(world.db, error=error),
        pytest.raises((HTTPException, asyncio.CancelledError)),
    ):
        asyncio.run(_generate(world.db, world.user, 8))
    assert _used(world) == 0


def test_generate_does_not_return_the_cause_of_a_failure(world):
    """It can name internal hosts, and the log has it (EXAMCRAFT-414)."""
    with (
        _model(world.db, error=RuntimeError("gateway.internal down")),
        pytest.raises(HTTPException) as caught,
    ):
        asyncio.run(_generate(world.db, world.user, 1))
    assert caught.value.status_code == 500
    assert caught.value.error_code == "rag_generation_failed"
    assert "gateway.internal" not in str(caught.value.detail)


def test_generate_frees_the_questions_when_saving_fails(world):
    _start_counting(world.db)
    with (
        _model(world.db),
        patch(
            "services.question_version_service.create_question",
            side_effect=RuntimeError("db down"),
        ),
        pytest.raises(RuntimeError),
    ):
        asyncio.run(_generate(world.db, world.user, 8))
    assert _used(world) == 0


def test_generate_cancelled_while_reserving_frees_the_questions(world):
    _start_counting(world.db)
    with _model(world.db):
        _cancel_during(
            quota, "reserve_questions", lambda: _generate(world.db, world.user, 8)
        )
    assert _used(world) == 0


def test_generate_cancelled_while_saving_stores_and_counts_the_whole_batch(world):
    _start_counting(world.db)
    with _model(world.db):
        _cancel_during(
            quota, "count_questions", lambda: _generate(world.db, world.user, 8)
        )
    stored = world.db.query(QuestionReview).filter_by(institution_id=world.inst.id)
    assert stored.count() == 8
    assert _used(world) == 8


@pytest.mark.parametrize("started", [False, True])
def test_simultaneous_generate_requests(test_engine, committed, started):
    _record_start(committed.db, started)
    inst_id, user_id = committed.inst.id, committed.user.id

    async def both():
        with Session(test_engine) as first, Session(test_engine) as second:
            return await asyncio.gather(
                *(_generate(db, db.get(User, user_id), 12) for db in (first, second)),
                return_exceptions=True,
            )

    with _model():
        results = asyncio.run(both())

    rejected = [r for r in results if isinstance(r, AppHTTPException)]
    assert [r.error_code for r in rejected] == ["tenant_question_limit_reached"]
    assert [r["count"] for r in results if isinstance(r, dict)] == [12]
    assert quota.questions_used(committed.db, inst_id) == 12
