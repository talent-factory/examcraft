"""Document and storage limits with simultaneous uploads (EXAMCRAFT-440)."""

import asyncio
import io
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import Depends, HTTPException, UploadFile
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from api import documents
from database import get_db
from main import app
from models.auth import AuditLog, Institution, User
from models.document import Document
from models.rbac import SubscriptionTier, TierQuota
from tests.db_isolation import committing_session
from tests.review_workflow_support import make_institution, make_user
from utils.auth_utils import get_current_active_user, get_current_user
from utils.tenant_utils import SubscriptionLimits

document_service = documents.document_service
TIER = "ex440"
MB = 1024 * 1024


class _FakeS3:
    """In-memory storage; ``on_write`` runs while a file is being stored."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.on_write = lambda: None

    def upload_file(self, *, file_data, object_key, content_type):
        self.on_write()
        self.objects[object_key] = file_data
        return object_key

    def delete_file(self, object_key):
        del self.objects[object_key]
        return True


@pytest.fixture
def s3(monkeypatch):
    fake = _FakeS3()
    monkeypatch.setattr("services.document_service.storage_service", fake)
    monkeypatch.setattr(document_service, "use_s3", True)
    return fake


@pytest.fixture
def world(test_engine):
    """Committed institution with one free place and no storage limit."""
    with committing_session(test_engine) as db:
        inst = make_institution(db)
        user = make_user(db, inst.id, ["create_documents"])
        db.add(SubscriptionTier(id=f"tier_{TIER}", name=TIER, display_name=TIER))
        db.flush()
        quota = TierQuota(
            tier_id=f"tier_{TIER}", resource_type="storage_mb", quota_limit=-1
        )
        db.add(quota)
        inst.subscription_tier = TIER
        inst.max_documents = 1
        db.commit()
        yield SimpleNamespace(
            db=db,
            engine=test_engine,
            inst=inst,
            inst_id=inst.id,
            user=user,
            user_id=user.id,
            quota=quota,
        )


@pytest.fixture
def api(world, monkeypatch):
    """HTTP client; every request has its own session, as in production."""
    app.include_router(documents.router)
    monkeypatch.setattr(
        "api.documents.celery_process_document.apply_async",
        lambda **kwargs: SimpleNamespace(id="task-ex440"),
    )

    def session():
        with Session(world.engine) as db:
            # A blocked event loop fails the test instead of hanging the run.
            db.execute(text("SET lock_timeout = '8s'"))
            db.commit()
            try:
                yield db
            finally:
                db.rollback()
                db.execute(text("RESET lock_timeout"))
                db.commit()

    def user(db: Session = Depends(get_db)):
        return db.get(User, world.user_id)

    overrides = dict(app.dependency_overrides)
    app.dependency_overrides[get_db] = session
    app.dependency_overrides[get_current_user] = user
    app.dependency_overrides[get_current_active_user] = user
    yield lambda: httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )
    app.dependency_overrides = overrides


def _post(client, content=b"Hello world"):
    return client.post(
        "/api/v1/documents/upload", files={"file": ("n.txt", content, "text/plain")}
    )


def _file(content=b"Hello world"):
    return UploadFile(file=io.BytesIO(content), filename="n.txt", size=len(content))


def _rows(world):
    with Session(world.engine) as db:
        return db.scalars(
            select(Document).where(Document.user_id == world.user_id)
        ).all()


def _assert_no_orphans(world, s3, count):
    rows = _rows(world)
    assert len(rows) == count
    assert sorted(s3.objects) == sorted(row.file_path for row in rows)
    assert all(row.institution_id == world.inst_id for row in rows)


def _widen_the_gap(monkeypatch):
    """Without the lock, all uploads would now count before one is entered."""
    check = SubscriptionLimits.check_storage_limit

    def slow(*args, **kwargs):
        check(*args, **kwargs)
        time.sleep(0.3)

    monkeypatch.setattr(SubscriptionLimits, "check_storage_limit", slow)


async def _simultaneous(api, s3, content):
    # Both have passed the check before the upload when they get here.
    barrier = threading.Barrier(2)
    s3.on_write = lambda: barrier.wait(timeout=10)
    async with api() as client:
        return await asyncio.gather(_post(client, content), _post(client, content))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "limit, code",
    [
        ("documents", "tenant_document_limit_reached"),
        ("storage", "tenant_storage_limit_reached"),
    ],
)
async def test_two_uploads_for_one_free_place(world, api, s3, monkeypatch, limit, code):
    content = b"Hello world"
    if limit == "storage":
        world.inst.max_documents = -1
        world.quota.quota_limit = 1
        world.db.commit()
        content = b"x" * (600 * 1024)
    _widen_the_gap(monkeypatch)

    responses = await _simultaneous(api, s3, content)

    assert sorted(r.status_code for r in responses) == [200, 403]
    rejected = next(r for r in responses if r.status_code == 403)
    assert rejected.json()["error_code"] == code
    _assert_no_orphans(world, s3, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["superuser", "unlimited"])
async def test_superuser_and_unlimited_pass(world, api, s3, who):
    if who == "superuser":
        world.inst.max_documents = 0
        world.user.is_superuser = True
    else:
        world.inst.max_documents = -1
    world.db.commit()

    responses = await _simultaneous(api, s3, b"Hello world")

    assert [r.status_code for r in responses] == [200, 200]
    _assert_no_orphans(world, s3, 2)
    # One entry per upload, although the limits are checked twice.
    logged = world.db.query(AuditLog).filter_by(user_id=world.user_id).all()
    bypasses = [log for log in logged if log.resource_type == "quota"]
    assert len(bypasses) == (2 if who == "superuser" else 0)


def _lock(db, world, **kwargs):
    db.execute(
        select(Institution.id)
        .where(Institution.id == world.inst_id)
        .with_for_update(key_share=True, **kwargs)
    )


@pytest.mark.asyncio
async def test_no_lock_while_the_file_is_stored(world, api, s3):
    def lock_is_free():
        with Session(world.engine) as other:
            _lock(other, world, nowait=True)

    s3.on_write = lock_is_free
    async with api() as client:
        assert (await _post(client)).status_code == 200


def _wait_until_blocked(world):
    waiting = text(
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with world.engine.connect() as connection:
            if connection.scalar(waiting):
                return
        time.sleep(0.02)
    pytest.fail("the upload did not wait for the lock")


@pytest.mark.asyncio
async def test_api_answers_while_an_upload_waits_for_the_lock(world, api, s3):
    with Session(world.engine) as other:
        _lock(other, world)
        async with api() as client:
            upload = asyncio.create_task(_post(client))
            await asyncio.to_thread(_wait_until_blocked, world)

            health = await asyncio.wait_for(client.get("/health"), 5)

            assert health.status_code == 200
            assert not upload.done()
            other.rollback()
            assert (await upload).status_code == 200


@pytest.mark.asyncio
async def test_lock_ends_with_a_rejection(world, s3):
    """Not only when the session of the rejected request is closed."""
    world.inst.max_documents = 0
    world.db.commit()
    with Session(world.engine) as rejected, Session(world.engine) as other:
        with pytest.raises(HTTPException) as exc:
            await document_service.upload_document(
                file=_file(), user_id=world.user_id, db=rejected
            )
        assert exc.value.error_code == "tenant_document_limit_reached"
        _lock(other, world, nowait=True)
    _assert_no_orphans(world, s3, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("during", ["storing", "entering"])
async def test_cancelled_upload_leaves_nothing(world, s3, monkeypatch, during):
    entered = threading.Event()

    def pause():
        entered.set()
        time.sleep(0.3)

    if during == "storing":
        s3.on_write = pause
    else:
        reserve = SubscriptionLimits.reserve_document

        def slow(*args, **kwargs):
            pause()
            reserve(*args, **kwargs)

        monkeypatch.setattr(SubscriptionLimits, "reserve_document", slow)

    with Session(world.engine) as db:
        upload = asyncio.create_task(
            document_service.upload_document(file=_file(), user_id=world.user_id, db=db)
        )
        assert await asyncio.to_thread(entered.wait, 10)
        upload.cancel()
        with pytest.raises(asyncio.CancelledError):
            await upload
    _assert_no_orphans(world, s3, 0)


@pytest.mark.asyncio
async def test_rejected_upload_removes_a_local_file(world, monkeypatch, tmp_path):
    monkeypatch.setattr(document_service, "use_s3", False)
    monkeypatch.setattr(document_service, "upload_dir", str(tmp_path))
    world.inst.max_documents = 0
    world.db.commit()
    with pytest.raises(HTTPException):
        await document_service.upload_document(
            file=_file(), user_id=world.user_id, db=world.db
        )
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_feature_owned_document_passes_a_full_quota(world, s3):
    world.inst.max_documents = 0
    world.db.commit()
    document = await document_service.upload_document(
        file=_file(),
        user_id=world.user_id,
        db=world.db,
        managed_by="some_feature",
        offload_storage=False,
    )
    assert document.id is not None


@pytest.mark.asyncio
async def test_worker_enters_the_document_in_its_own_thread(world, s3, monkeypatch):
    """See ``offload_storage``: ``SoftTimeLimitExceeded`` hits the main thread."""
    threads = []
    monkeypatch.setattr(
        SubscriptionLimits,
        "reserve_document",
        lambda *args, **kwargs: threads.append(threading.get_ident()),
    )
    await document_service.upload_document(
        file=_file(), user_id=world.user_id, db=world.db, offload_storage=False
    )
    assert threads == [threading.get_ident()]


@pytest.mark.asyncio
@pytest.mark.parametrize("withdrawable", [True, False])
async def test_failure_after_the_commit(world, s3, monkeypatch, withdrawable):
    """No row without a file: both go, or both stay."""

    def fail(*args, **kwargs):
        raise OperationalError("SELECT", {}, Exception("connection lost"))

    # Unlimited: ``reserve_document`` would refresh the institution.
    world.inst.max_documents = -1
    world.db.commit()
    with Session(world.engine) as db:
        monkeypatch.setattr(db, "refresh", fail)
        if not withdrawable:
            monkeypatch.setattr(db, "delete", fail)
        with pytest.raises(HTTPException) as exc:
            await document_service.upload_document(
                file=_file(), user_id=world.user_id, db=db
            )
    assert exc.value.status_code == 500
    _assert_no_orphans(world, s3, 0 if withdrawable else 1)


@pytest.mark.asyncio
async def test_user_transferred_while_the_file_is_stored(world, s3):
    """The document belongs to, and is checked against, the new institution."""
    target = make_institution(world.db)
    target.max_documents = 1
    world.inst.max_documents = 0
    world.db.commit()
    target_id = target.id

    def transfer():
        with Session(world.engine) as other:
            other.get(User, world.user_id).institution_id = target_id
            other.commit()

    s3.on_write = transfer
    with Session(world.engine) as db:
        # As in the endpoints, which load the user before the upload.
        assert db.get(User, world.user_id).institution.id == world.inst_id
        document = await document_service.upload_document(
            file=_file(), user_id=world.user_id, db=db
        )
        assert document.institution_id == target_id
