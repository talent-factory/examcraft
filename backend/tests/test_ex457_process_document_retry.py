"""EXAMCRAFT-457, EXAMCRAFT-460: when a document task retries, and what the
document shows meanwhile."""

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from celery.app.trace import build_tracer
from celery.exceptions import Reject, Retry
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from api import documents as documents_api
from models.auth import Institution, User, UserStatus
from models.document import Document, DocumentStatus
from services import document_service as document_service_module
from services.docling_service import DocumentChunk, ProcessedDocument
from services.document_errors import (
    EMPTY_DOCUMENT,
    DocumentProcessingError,
    is_transient_error,
)
from tasks import document_tasks

SERVICE_RESULT = {"quality": {"ok": True}, "extraction": {}, "vector_embeddings": {}}


@pytest.fixture
def document(test_db, monkeypatch):
    suffix = uuid.uuid4().hex[:8]
    institution = Institution(
        name=f"Inst {suffix}", slug=f"ex457-{suffix}", subscription_tier="professional"
    )
    test_db.add(institution)
    test_db.flush()
    user = User(
        email=f"ex457-{suffix}@example.com",
        first_name="Test",
        last_name="User",
        institution_id=institution.id,
        status=UserStatus.ACTIVE.value,
    )
    test_db.add(user)
    test_db.flush()
    document = Document(
        filename="a.pdf",
        original_filename="a.pdf",
        file_path=f"/nonexistent/{suffix}.pdf",
        file_size=1,
        mime_type="application/pdf",
        user_id=user.id,
        institution_id=institution.id,
        status=DocumentStatus.QUEUED,
    )
    test_db.add(document)
    test_db.commit()

    monkeypatch.setattr(document_tasks, "SessionLocal", lambda: test_db)
    monkeypatch.setattr(test_db, "close", lambda: None)
    return document


@pytest.fixture
def update_state(monkeypatch):
    """Progress updates go to Redis; a test makes them fail via side_effect."""
    mock = MagicMock()
    monkeypatch.setattr(document_tasks.process_document, "update_state", mock)
    return mock


@pytest.fixture
def service(monkeypatch):
    mock = AsyncMock(return_value=SERVICE_RESULT)
    monkeypatch.setattr(
        document_tasks.document_service, "process_document_with_vectors", mock
    )
    return mock


def _attempt(document, retries=0):
    """One attempt through Celery's autoretry wrapper, ``Task.retry`` replaced."""
    task = document_tasks.process_document
    task.push_request(retries=retries)
    try:
        with patch.object(task, "retry", side_effect=Retry()) as retry:
            with pytest.raises(Exception) as raised:
                task.run(str(document.id), "1")
    finally:
        task.pop_request()
    return retry, raised.value


def _redis_fails_after_loading(update_state):
    # The first two updates precede and accompany loading the document.
    update_state.side_effect = [None, None, RedisConnectionError("redis down")]


def test_first_retry_waits_a_minute_and_shows_no_error(
    test_db, document, update_state, service
):
    _redis_fails_after_loading(update_state)

    retry, raised = _attempt(document)

    assert isinstance(raised, Retry)
    assert retry.call_args.kwargs["countdown"] == 60
    assert retry.call_args.kwargs["max_retries"] == 3
    test_db.refresh(document)
    assert document.status == DocumentStatus.QUEUED
    assert document.error_message is None


def test_later_retries_wait_as_long(document, update_state, service):
    _redis_fails_after_loading(update_state)

    retry, _ = _attempt(document, retries=2)

    assert retry.call_args.kwargs["countdown"] == 60


def test_non_retryable_error_is_shown_at_once(test_db, document, update_state, service):
    service.return_value = None  # extraction failed -> ValueError

    retry, raised = _attempt(document)

    assert isinstance(raised, ValueError)
    retry.assert_not_called()
    test_db.refresh(document)
    assert document.status == DocumentStatus.ERROR
    assert document.error_message == "The processing failed (ValueError)."


def test_last_attempt_shows_the_error_despite_a_broken_transaction(
    test_db, document, update_state, service
):
    """Without a rollback the aborted transaction would reject the ERROR status."""

    async def break_transaction(document_id, db, **_):
        db.execute(text("SELECT 1/0"))

    service.side_effect = break_transaction

    _attempt(document, retries=document_tasks.PROCESS_MAX_RETRIES)

    test_db.rollback()
    test_db.refresh(document)
    assert document.status == DocumentStatus.ERROR
    assert document.error_message == "The processing failed (DataError)."


TASKS = ["process_document", "reprocess_document_ocr"]


@pytest.mark.parametrize(
    "name, updates_until_loaded",
    [("process_document", 2), ("reprocess_document_ocr", 1)],
)
def test_lasting_redis_outage_ends_with_a_visible_error(
    test_db, document, monkeypatch, name, updates_until_loaded
):
    """Later attempts fail before they load the document."""
    task = getattr(document_tasks, name)
    update_state = MagicMock()
    monkeypatch.setattr(task, "update_state", update_state)
    calls = iter(range(updates_until_loaded))

    def fail_after_loading(**_):
        try:
            next(calls)
        except StopIteration:
            raise RedisConnectionError("redis down") from None

    update_state.side_effect = fail_after_loading

    result = task.apply(args=[str(document.id), "1"])

    assert result.failed()
    test_db.refresh(document)
    assert document.status == DocumentStatus.ERROR
    # Without the cause, which can name internal hosts (EXAMCRAFT-414).
    assert document.error_message == "The processing failed (ConnectionError)."


@pytest.mark.parametrize("name", TASKS)
def test_attempt_runs_when_redis_is_down_from_the_start(
    test_db, document, monkeypatch, name
):
    """Through Celery's worker tracer: apply() skips the STARTED write."""
    task = getattr(document_tasks, name)
    down = RedisConnectionError("redis down")
    monkeypatch.setattr(task, "update_state", MagicMock(side_effect=down))
    backend = MagicMock()
    backend.store_result.side_effect = down
    monkeypatch.setattr(task, "backend", backend)

    trace = build_tracer(task.name, task, app=task.app)
    trace(
        uuid.uuid4().hex,
        [str(document.id), "1"],
        {},
        {"retries": document_tasks.PROCESS_MAX_RETRIES},
    )

    test_db.refresh(document)
    assert document.status == DocumentStatus.ERROR
    # Without the cause, which can name internal hosts (EXAMCRAFT-414).
    assert document.error_message == "The processing failed (ConnectionError)."


@pytest.mark.parametrize("retry_can_be_queued", [True, False])
def test_finished_document_does_not_turn_into_an_error(
    test_db, document, update_state, service, monkeypatch, retry_can_be_queued
):
    """Another run has finished the document while this one kept failing."""
    document.status = DocumentStatus.PROCESSED
    document.has_vectors = True
    test_db.commit()
    update_state.side_effect = RedisConnectionError("redis down")

    if retry_can_be_queued:
        _attempt(document, retries=document_tasks.PROCESS_MAX_RETRIES)
    else:
        document_tasks._record_unqueued_retry(str(document.id), "redis down")

    test_db.refresh(document)
    assert document.status == DocumentStatus.PROCESSED
    assert document.error_message is None


def test_document_recovers_when_a_retry_succeeds(
    test_db, document, update_state, service
):
    service.side_effect = [RedisConnectionError("redis down"), SERVICE_RESULT]
    statuses = []
    update_state.side_effect = lambda **_: statuses.append(document.status)

    # apply() runs the retries at once.
    result = document_tasks.process_document.apply(args=[str(document.id), "1"])

    assert result.successful()
    assert service.await_count == 2
    assert DocumentStatus.ERROR not in statuses
    test_db.refresh(document)
    assert document.error_message is None


# --- Outages inside document_service -----------------------------------------


class QdrantError(Exception):
    """Like qdrant_client's ResponseHandlingException: the cause is in source."""

    def __init__(self, source):
        self.source = source


def _caused_by(cause):
    error = RuntimeError("wrapped")
    error.__cause__ = cause
    return error


def _status(code):
    error = Exception(f"HTTP {code}")
    error.status_code = code
    return error


def _qdrant_exhausted():
    """Like qdrant_client's ResourceExhaustedResponse: no status code."""
    error = Exception("Too Many Requests")
    error.retry_after_s = 5
    return error


def _s3(code):
    return ClientError({"ResponseMetadata": {"HTTPStatusCode": code}}, "GetObject")


@pytest.mark.parametrize(
    "error, transient",
    [
        (QdrantError(httpx.ConnectError("refused")), True),
        (_caused_by(httpx.ReadTimeout("slow")), True),
        (OperationalError("SELECT 1", {}, Exception("closed")), True),
        (RedisConnectionError("down"), True),
        (_caused_by(EndpointConnectionError(endpoint_url="https://s3")), True),
        (_caused_by(_s3(503)), True),
        (_status(429), True),
        (_status(408), True),
        (_qdrant_exhausted(), True),
        (_status(502), True),
        (_status(400), False),
        (_s3(403), False),
        (FileNotFoundError("gone"), False),
        (ValueError("bad"), False),
        (DocumentProcessingError(EMPTY_DOCUMENT, "no text"), False),
    ],
)
def test_transient_errors_are_told_apart(error, transient):
    assert is_transient_error(error) is transient


@pytest.fixture
def pipeline(monkeypatch, update_state):
    """The real document_service between a stubbed parser and vector store."""
    service = document_tasks.document_service
    stubs = MagicMock()
    stubs.local_path = MagicMock(return_value="/nonexistent/a.pdf")
    stubs.add_chunks = AsyncMock(
        return_value=MagicMock(
            total_chunks=1, embedding_dimension=3, model_name="m", processing_time=0.1
        )
    )

    async def parse(document_id, **_):
        return ProcessedDocument(
            document_id=document_id,
            filename="a.pdf",
            mime_type="application/pdf",
            total_pages=1,
            total_chunks=1,
            chunks=[DocumentChunk(content="Text " * 200, chunk_index=0)],
            metadata={"processing_method": "test"},
            processing_time=0.1,
        )

    monkeypatch.setattr(service, "_get_local_file_path", stubs.local_path)
    monkeypatch.setattr(service.docling_service, "process_document", parse)
    monkeypatch.setattr(
        document_service_module,
        "get_vector_service",
        lambda: MagicMock(add_document_chunks=stubs.add_chunks),
    )
    return stubs


@pytest.mark.parametrize("stub", ["local_path", "add_chunks"])
def test_outage_of_storage_or_index_is_retried(test_db, document, pipeline, stub):
    getattr(pipeline, stub).side_effect = QdrantError(httpx.ConnectError("refused"))

    retry, raised = _attempt(document)

    assert isinstance(raised, Retry)
    assert retry.call_args.kwargs["countdown"] == 60
    test_db.refresh(document)
    # Not PROCESSED, although the text of the document is already saved.
    assert document.status == DocumentStatus.PROCESSING


def test_vectors_of_a_document_deleted_during_an_outage_are_marked(
    test_db, document, pipeline, monkeypatch
):
    """The upsert may have reached Qdrant, and the retry may never run."""
    document_id = document.id
    mark = MagicMock()
    monkeypatch.setattr(
        document_service_module, "mark_vectors_of_vanished_document", mark
    )

    async def delete_and_fail(_):
        test_db.query(Document).filter(Document.id == document_id).delete()
        test_db.commit()
        raise httpx.ReadTimeout("slow")

    pipeline.add_chunks.side_effect = delete_and_fail

    _, raised = _attempt(document)

    assert isinstance(raised, Retry)
    mark.assert_called_once_with(test_db, document_id)


def test_vectors_are_marked_when_the_retry_cannot_be_queued(
    test_db, document, monkeypatch
):
    mark = MagicMock()
    monkeypatch.setattr(document_tasks, "mark_vectors_of_vanished_document", mark)

    document_tasks._record_unqueued_retry("999999999", "down")

    mark.assert_called_once_with(test_db, 999999999)


def test_lost_database_connection_is_retried_with_s3(
    test_db, document, pipeline, monkeypatch, tmp_path
):
    """The cleanup of the temp file must not hide the original error."""
    service = document_tasks.document_service
    temp_file = tmp_path / "examcraft_a.pdf"
    temp_file.write_bytes(b"x")
    monkeypatch.setattr(service, "use_s3", True)
    monkeypatch.setattr(
        document_service_module.tempfile, "gettempdir", lambda: str(tmp_path)
    )
    pipeline.local_path.return_value = str(temp_file)
    document.file_path = "uploads/a.pdf"
    test_db.commit()

    async def lose_connection(**_):
        # Breaks the transaction, so that reading the document raises.
        with pytest.raises(Exception):
            test_db.execute(text("SELECT 1/0"))
        test_db.expire_all()
        raise OperationalError("COMMIT", {}, Exception("server closed"))

    monkeypatch.setattr(service.docling_service, "process_document", lose_connection)

    _, raised = _attempt(document)

    assert isinstance(raised, Retry)
    assert not temp_file.exists()
    test_db.refresh(document)
    assert document.status == DocumentStatus.PROCESSING


def test_document_is_processed_after_an_outage(test_db, document, pipeline):
    stats = pipeline.add_chunks.return_value
    pipeline.add_chunks.side_effect = [httpx.ConnectError("refused"), stats]

    result = document_tasks.process_document.apply(args=[str(document.id), "1"])

    assert result.get()["success"] is True
    test_db.refresh(document)
    assert document.status == DocumentStatus.PROCESSED
    assert document.has_vectors is True
    assert "error_code" not in document.doc_metadata


def test_lasting_outage_ends_with_the_translated_error(test_db, document, pipeline):
    pipeline.add_chunks.side_effect = httpx.ConnectError("refused")

    result = document_tasks.process_document.apply(args=[str(document.id), "1"])

    assert pipeline.add_chunks.await_count == document_tasks.PROCESS_MAX_RETRIES + 1
    assert result.get()["success"] is False
    test_db.refresh(document)
    assert document.status == DocumentStatus.ERROR
    assert document.doc_metadata["error_code"] == "vectorization_failed"
    # The cause can name internal hosts: it is in the log only (EXAMCRAFT-414).
    public = "The processing failed (ConnectError)."
    assert document.doc_metadata["vector_embedding_error"] == public
    assert result.get()["error"] == public
    assert "refused" not in str(result.get())


def test_permanent_index_error_is_not_retried(test_db, document, pipeline):
    pipeline.add_chunks.side_effect = _status(400)

    result = document_tasks.process_document.apply(args=[str(document.id), "1"])

    pipeline.add_chunks.assert_awaited_once()
    assert result.get()["success"] is False
    test_db.refresh(document)
    assert document.status == DocumentStatus.ERROR


# --- EXAMCRAFT-460: RabbitMQ is down when a job is queued ----------------------


@pytest.mark.parametrize("name", TASKS)
def test_error_is_shown_when_the_retry_cannot_be_queued(
    test_db, document, monkeypatch, name
):
    document.processing_info = {"escalation": "queued"}
    test_db.commit()
    task = getattr(document_tasks, name)
    outage = RedisConnectionError("redis down")
    monkeypatch.setattr(task, "update_state", MagicMock(side_effect=outage))
    monkeypatch.setattr(
        task, "apply_async", MagicMock(side_effect=OSError("rabbitmq down"))
    )

    args = [str(document.id), "1"]
    task.push_request(args=args, retries=0, called_directly=False)
    try:
        with pytest.raises(Reject):
            task.run(*args)
    finally:
        task.pop_request()

    test_db.refresh(document)
    assert document.status == DocumentStatus.ERROR
    assert document.error_message == document_tasks.NOT_QUEUED_MESSAGE
    assert document.processing_info["escalation"] == "failed"
    assert "ocr_attempted" not in document.processing_info


@pytest.fixture
def poor_text(monkeypatch, service):
    service.return_value = {**SERVICE_RESULT, "quality": {"ok": False}}
    monkeypatch.setattr(document_tasks, "is_ocr_available", lambda: True)


def test_ocr_is_queued_after_everything_that_can_start_a_retry(
    test_db, document, update_state, poor_text
):
    """A retry after that would overwrite the OCR result."""
    seen = {}

    def queue(**_):
        seen["pending"] = bool(test_db.dirty)
        seen["escalation"] = document.processing_info["escalation"]
        update_state.side_effect = AssertionError("progress update after queueing")

    with patch.object(
        document_tasks.reprocess_document_ocr, "apply_async", side_effect=queue
    ):
        result = document_tasks.process_document.apply(args=[str(document.id), "1"])

    assert result.successful()
    assert seen == {"pending": False, "escalation": "queued"}


def test_text_stays_usable_when_the_ocr_cannot_be_queued(
    test_db, document, update_state, service, poor_text
):
    document.status = DocumentStatus.PROCESSED
    test_db.commit()

    with patch.object(
        document_tasks.reprocess_document_ocr,
        "apply_async",
        side_effect=OSError("rabbitmq down"),
    ):
        result = document_tasks.process_document.apply(args=[str(document.id), "1"])

    assert result.successful()
    service.assert_awaited_once()
    test_db.refresh(document)
    assert document.status == DocumentStatus.PROCESSED
    assert document.processing_info["escalation"] == "failed"


# --- The upload page also calls POST /documents/{id}/process ------------------


@pytest.mark.parametrize(
    "values, started",
    [
        ({"status": DocumentStatus.QUEUED}, False),
        ({"status": DocumentStatus.PROCESSING}, False),
        # The task is still creating the vectors, or the OCR is pending.
        ({"status": DocumentStatus.PROCESSED, "task_id": "t"}, False),
        (
            {
                "status": DocumentStatus.PROCESSED,
                "has_vectors": True,
                "processing_info": {"escalation": "queued"},
            },
            False,
        ),
        (
            {"status": DocumentStatus.PROCESSED, "task_id": "t", "has_vectors": True},
            True,
        ),
        ({"status": DocumentStatus.UPLOADED}, True),
        ({"status": DocumentStatus.ERROR, "task_id": "t"}, True),
    ],
)
def test_endpoint_does_not_start_a_second_run(test_db, document, values, started):
    for name, value in values.items():
        setattr(document, name, value)
    test_db.commit()
    background = MagicMock()

    response = asyncio.run(
        documents_api.process_document(
            document_id=document.id,
            create_vectors=True,
            background_tasks=background,
            request=None,
            current_user=test_db.get(User, document.user_id),
            db=test_db,
        )
    )

    assert background.add_task.called is started
    assert response["status"] == "processing"
