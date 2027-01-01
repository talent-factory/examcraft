"""Storing a document must not stop the API (EXAMCRAFT-433).

The API has one event loop: as long as an ``async`` handler writes to S3 on it,
no other request is answered, not even ``/health``.
"""

import asyncio
import io
import threading
import uuid

import httpx
import pytest
from fastapi import HTTPException, UploadFile
from sqlalchemy.exc import OperationalError

from api import documents
from database import get_db
from main import app
from models.document import Document, DocumentStatus
from tests.review_workflow_support import make_institution, make_user
from utils.auth_utils import get_current_active_user, get_current_user

# The instance behind the endpoint, not the one in ``services.document_service``
document_service = documents.document_service
MB = 1024 * 1024


class _FakeS3:
    """In-memory storage; ``hold()`` makes writes wait for ``release``."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.write_threads: list[int] = []
        self.writing = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.error: Exception | None = None

    def hold(self):
        self.release.clear()

    def upload_file(self, *, file_data, object_key, content_type):
        self.write_threads.append(threading.get_ident())
        self.writing.set()
        self.release.wait(timeout=5)
        self.objects[object_key] = file_data
        if self.error:
            raise self.error
        return object_key

    def delete_file(self, object_key):
        self.objects.pop(object_key, None)
        return True


@pytest.fixture
def s3(monkeypatch):
    fake = _FakeS3()
    monkeypatch.setattr("services.document_service.storage_service", fake)
    monkeypatch.setattr(document_service, "use_s3", True)
    yield fake
    fake.release.set()


@pytest.fixture
def api(test_db, monkeypatch):
    user = make_user(test_db, make_institution(test_db).id, ["create_documents"])
    test_db.commit()
    app.include_router(documents.router)
    monkeypatch.setattr(
        "api.documents.celery_process_document.apply_async",
        lambda **kwargs: type("Task", (), {"id": "task-ex433"})(),
    )
    overrides = dict(app.dependency_overrides)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_current_active_user] = lambda: user
    yield lambda: httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )
    app.dependency_overrides = overrides


async def _post(client, content=b"Hello world", name="notes.txt"):
    return await client.post(
        "/api/v1/documents/upload", files={"file": (name, content, "text/plain")}
    )


def _file(content=b"Hello world", name="notes.txt", size=None):
    return UploadFile(file=io.BytesIO(content), filename=name, size=size)


async def _wait_until_writing(s3):
    for _ in range(500):
        if s3.writing.is_set():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the upload never reached the storage")


@pytest.mark.asyncio
async def test_health_answers_while_a_document_is_stored(api, s3):
    s3.hold()
    async with api() as client:
        upload = asyncio.create_task(_post(client))
        await _wait_until_writing(s3)

        health = await client.get("/health")

        assert health.status_code == 200
        assert s3.objects == {}, "/health was only answered after the upload"
        s3.release.set()
        response = await upload
    assert response.status_code == 200
    assert len(s3.objects) == 1


@pytest.mark.asyncio
async def test_too_large_document_is_a_413_with_code(api, s3, monkeypatch):
    monkeypatch.setattr(document_service, "max_file_size", 1 * MB)
    async with api() as client:
        response = await _post(client, content=b"x" * (MB + 1))
    assert response.status_code == 413
    assert response.json()["error_code"] == "documents_file_too_large"
    assert response.json()["error_params"] == {"max_mb": 1}
    assert s3.objects == {}


@pytest.mark.asyncio
async def test_unsupported_format_is_a_400_with_code(api, s3):
    async with api() as client:
        response = await _post(client, name="setup.exe")
    assert response.status_code == 400
    assert response.json()["error_code"] == "documents_format_unsupported"


@pytest.mark.asyncio
async def test_storage_error_is_a_500_without_internals(api, s3):
    s3.error = RuntimeError("S3 upload failed: secret-bucket")
    async with api() as client:
        response = await _post(client)
    assert response.status_code == 500
    assert response.json()["error_code"] == "documents_upload_failed"
    assert "secret-bucket" not in response.text
    assert s3.objects == {}


@pytest.mark.asyncio
async def test_document_shows_an_error_when_it_cannot_be_queued(
    api, s3, test_db, monkeypatch
):
    """EXAMCRAFT-460: without a task it would wait forever."""

    def rabbitmq_down(**_):
        raise OSError("rabbitmq down")

    monkeypatch.setattr(
        "api.documents.celery_process_document.apply_async", rabbitmq_down
    )
    name = f"{uuid.uuid4().hex}.txt"
    async with api() as client:
        response = await _post(client, name=name)

    assert response.status_code == 500
    assert response.json()["error_code"] == "documents_upload_failed"
    document = test_db.query(Document).filter_by(original_filename=name).one()
    assert document.status == DocumentStatus.ERROR
    assert "rabbitmq" not in document.error_message


@pytest.mark.asyncio
async def test_size_is_checked_when_the_caller_does_not_state_it(s3, monkeypatch):
    """The MCP tool passes an ``UploadFile`` without ``size``."""
    monkeypatch.setattr(document_service, "max_file_size", 10)
    with pytest.raises(HTTPException) as exc_info:
        await document_service.upload_document(file=_file(b"x" * 11))
    assert exc_info.value.status_code == 413
    assert s3.objects == {}


@pytest.mark.asyncio
async def test_failed_commit_leaves_no_file(s3, test_db, monkeypatch):
    def _fail():
        raise OperationalError("COMMIT", {}, Exception("connection lost"))

    monkeypatch.setattr(test_db, "commit", _fail)
    with pytest.raises(HTTPException) as exc_info:
        await document_service.upload_document(file=_file(), db=test_db)
    assert exc_info.value.status_code == 500
    assert s3.objects == {}


@pytest.mark.asyncio
async def test_worker_stores_in_its_own_thread(s3):
    """Celery raises ``SoftTimeLimitExceeded`` in the main thread. Waiting for a
    pool thread there would lose the exception handling of the task."""
    await document_service.upload_document(file=_file(), offload_storage=False)
    assert s3.write_threads == [threading.get_ident()]
