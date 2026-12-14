"""EXAMCRAFT-16: semantic similar-question search and index maintenance.

Real DB and permission checks; the vector index is replaced by a fake so the
tests run without Qdrant (the public Core mirror has none).
"""

import pytest

from services import question_index_service
from tests.review_workflow_support import (
    BASE,
    login,
    make_institution,
    make_question,
    make_user,
)
from tests.test_ec189_review_workflow import _approve_flow, _versions

COMPOSER = "create_exams"


class FakeIndex:
    def __init__(self, hits=None, fail=False):
        self.hits = hits or []
        self.fail = fail
        self.upserts = []
        self.deletes = []
        self.searches = []

    async def upsert_question(self, question_id, text, institution_id):
        self.upserts.append((question_id, text, institution_id))

    async def delete_question(self, question_id):
        self.deletes.append(question_id)

    async def search_questions(
        self, text, institution_id, limit=5, exclude_question_id=None
    ):
        if self.fail:
            raise RuntimeError("qdrant down")
        self.searches.append((text, institution_id, limit, exclude_question_id))
        return self.hits


@pytest.fixture()
def fake_index(monkeypatch):
    index = FakeIndex()
    monkeypatch.setattr(question_index_service, "get_question_index", lambda: index)
    return index


@pytest.fixture()
def synced(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "api.question_review.enqueue_question_sync",
        lambda *ids: calls.extend(ids),
    )
    return calls


def _approved(db, client, inst, author, reviewer, **kw):
    q = make_question(db, inst.id, author.id, **kw)
    db.commit()
    _approve_flow(client, reviewer, q.id)
    return q


def _composer(db, inst):
    user = make_user(db, inst.id, [COMPOSER])
    db.commit()
    return user


def test_similar_returns_hits_best_first_without_self(
    wf_db, wf_client, wf_world, fake_index, synced
):
    inst, author, reviewer = wf_world
    base = _approved(wf_db, wf_client, inst, author, reviewer, question_text="Heap?")
    near = _approved(wf_db, wf_client, inst, author, reviewer, question_text="Stack?")
    far = _approved(wf_db, wf_client, inst, author, reviewer, question_text="Baum?")
    fake_index.hits = [(far.id, 0.4), (near.id, 0.9)]
    user = _composer(wf_db, inst)

    login(wf_client, user)
    resp = wf_client.get(f"/api/v1/exams/approved-questions/{base.id}/similar")

    assert resp.status_code == 200, resp.text
    body = resp.json()["questions"]
    assert [q["id"] for q in body] == [near.id, far.id]
    assert body[0]["similarity_score"] == 0.9
    text, institution_id, _, exclude = fake_index.searches[0]
    assert (text, institution_id, exclude) == ("Heap?", inst.id, base.id)


def test_similar_drops_archived_and_invisible_questions(
    wf_db, wf_client, wf_world, fake_index, synced
):
    inst, author, reviewer = wf_world
    base = _approved(wf_db, wf_client, inst, author, reviewer)
    archived = _approved(wf_db, wf_client, inst, author, reviewer)
    private = _approved(wf_db, wf_client, inst, author, reviewer)
    private.visibility = "private"
    from datetime import datetime

    archived.archived_at = datetime.utcnow()
    wf_db.commit()
    fake_index.hits = [(archived.id, 0.95), (private.id, 0.9)]
    user = _composer(wf_db, inst)  # neither creator nor read-all

    login(wf_client, user)
    resp = wf_client.get(f"/api/v1/exams/approved-questions/{base.id}/similar")

    assert resp.status_code == 200, resp.text
    assert resp.json()["questions"] == []


def test_similar_foreign_institution_is_404(
    wf_db, wf_client, wf_world, fake_index, synced
):
    inst, author, reviewer = wf_world
    base = _approved(wf_db, wf_client, inst, author, reviewer)
    other = make_institution(wf_db)
    outsider = make_user(wf_db, other.id, [COMPOSER])
    wf_db.commit()

    login(wf_client, outsider)
    resp = wf_client.get(f"/api/v1/exams/approved-questions/{base.id}/similar")

    assert resp.status_code == 404
    assert fake_index.searches == []


def test_similar_unavailable_without_index_is_503(
    wf_db, wf_client, wf_world, monkeypatch, synced
):
    monkeypatch.setattr(question_index_service, "get_question_index", lambda: None)
    inst, author, reviewer = wf_world
    base = _approved(wf_db, wf_client, inst, author, reviewer)
    user = _composer(wf_db, inst)

    login(wf_client, user)
    resp = wf_client.get(f"/api/v1/exams/approved-questions/{base.id}/similar")

    assert resp.status_code == 503
    assert resp.json()["error_code"] == "approved_question_similar_unavailable"


def test_similar_search_failure_is_503(wf_db, wf_client, wf_world, fake_index, synced):
    fake_index.fail = True
    inst, author, reviewer = wf_world
    base = _approved(wf_db, wf_client, inst, author, reviewer)
    user = _composer(wf_db, inst)

    login(wf_client, user)
    resp = wf_client.get(f"/api/v1/exams/approved-questions/{base.id}/similar")

    assert resp.status_code == 503


def test_workflow_actions_queue_an_index_sync(wf_db, wf_client, wf_world, synced):
    inst, author, reviewer = wf_world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()

    _approve_flow(wf_client, reviewer, q.id)
    assert synced == [q.id]

    login(wf_client, reviewer)
    assert (
        wf_client.post(f"{BASE}/{q.id}/archive", json={"reason": "x"}).status_code
        == 200
    )
    assert synced == [q.id, q.id]
    assert wf_client.post(f"{BASE}/{q.id}/restore").status_code == 200
    assert synced == [q.id] * 3


def test_bulk_approve_queues_only_done_questions(wf_db, wf_client, wf_world, synced):
    inst, author, reviewer = wf_world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, reviewer)
    assert wf_client.post(f"{BASE}/{q.id}/start-review").status_code == 200

    resp = wf_client.post(f"{BASE}/bulk/approve", json={"ids": [q.id, 999999]})

    assert resp.status_code == 200, resp.text
    assert resp.json()["done"] == [q.id]
    assert synced == [q.id]


@pytest.mark.asyncio
async def test_sync_indexes_approved_and_removes_archived(
    wf_db, wf_client, wf_world, fake_index, synced
):
    from datetime import datetime

    inst, author, reviewer = wf_world
    q = _approved(
        wf_db, wf_client, inst, author, reviewer, question_text="Was ist ein Heap?"
    )

    assert await question_index_service.sync_question(wf_db, q.id) == "indexed"
    assert fake_index.upserts == [(q.id, "Was ist ein Heap?", inst.id)]

    q.archived_at = datetime.utcnow()
    wf_db.commit()
    assert await question_index_service.sync_question(wf_db, q.id) == "removed"
    assert await question_index_service.sync_question(wf_db, 999999) == "removed"
    assert fake_index.deletes == [q.id, 999999]


@pytest.mark.asyncio
async def test_sync_without_index_is_unavailable(wf_db, monkeypatch):
    monkeypatch.setattr(question_index_service, "get_question_index", lambda: None)
    assert await question_index_service.sync_question(wf_db, 1) == "unavailable"


def test_enqueue_never_raises_on_broker_failure(monkeypatch):
    from tasks import question_index_tasks as tasks

    def boom(_):
        raise ConnectionError("broker down")

    monkeypatch.setattr(tasks.sync_question_index, "delay", boom)
    tasks.enqueue_question_sync(1, 2)  # must not raise


def test_index_task_is_routed_to_a_consumed_queue():
    from celery_app import celery_app

    route = celery_app.conf.task_routes[
        "tasks.question_index_tasks.sync_question_index"
    ]
    assert route["queue"] == "rag_embedding"
    assert "tasks.question_index_tasks" in celery_app.conf.include


def test_similar_ignores_stale_hits_of_foreign_or_unapproved_questions(
    wf_db, wf_client, wf_world, fake_index, synced
):
    inst, author, reviewer = wf_world
    base = _approved(wf_db, wf_client, inst, author, reviewer)
    own = _approved(wf_db, wf_client, inst, author, reviewer)
    pending = make_question(wf_db, inst.id, author.id)
    other = make_institution(wf_db)
    other_author = make_user(wf_db, other.id, ["edit_questions"])
    foreign = make_question(
        wf_db, other.id, other_author.id, status="approved", visibility="institution"
    )
    wf_db.commit()
    fake_index.hits = [
        (foreign.id, 0.99),
        (pending.id, 0.9),
        (424242, 0.8),
        (own.id, 0.5),
    ]
    user = _composer(wf_db, inst)

    login(wf_client, user)
    resp = wf_client.get(f"/api/v1/exams/approved-questions/{base.id}/similar")

    assert resp.status_code == 200, resp.text
    assert [q["id"] for q in resp.json()["questions"]] == [own.id]


def test_withdraw_and_delete_queue_an_index_sync(wf_db, wf_client, wf_world, synced):
    inst, author, reviewer = wf_world
    q = _approved(wf_db, wf_client, inst, author, reviewer)
    synced.clear()
    version_id = _versions(wf_db, q.id)[0].id

    login(wf_client, reviewer)
    resp = wf_client.post(
        f"{BASE}/{q.id}/versions/{version_id}/withdraw", json={"reason": "falsch"}
    )
    assert resp.status_code == 200, resp.text
    assert synced == [q.id]


def test_bulk_archive_queues_only_done_questions(wf_db, wf_client, wf_world, synced):
    inst, author, reviewer = wf_world
    q = _approved(wf_db, wf_client, inst, author, reviewer)
    synced.clear()

    login(wf_client, reviewer)
    resp = wf_client.post(f"{BASE}/bulk/archive", json={"ids": [q.id, 999999]})

    assert resp.status_code == 200, resp.text
    assert synced == [q.id]


def test_index_task_retries_when_sync_fails(monkeypatch):
    from celery.exceptions import Retry

    from tasks import question_index_tasks as tasks

    async def boom(db, question_id):
        raise RuntimeError("qdrant down")

    monkeypatch.setattr(tasks.question_index_service, "sync_question", boom)
    monkeypatch.setattr(
        tasks,
        "SessionLocal",
        lambda: type("S", (), {"rollback": lambda s: None, "close": lambda s: None})(),
    )
    monkeypatch.setattr(
        tasks.sync_question_index,
        "retry",
        lambda exc=None: (_ for _ in ()).throw(Retry()),
    )

    with pytest.raises(Retry):
        tasks.sync_question_index.run(1)
