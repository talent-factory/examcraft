"""Tests for OCR escalation: placeholder vector service + tasks (TF-360)."""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch


@pytest.mark.asyncio
async def test_placeholder_delete_document_chunks_raises_not_implemented():
    from services.vector_service_factory import VectorServicePlaceholder

    placeholder = VectorServicePlaceholder()
    with pytest.raises(NotImplementedError):
        await placeholder.delete_document_chunks(123)


def test_reprocess_document_ocr_replaces_vectors_and_sets_flags():
    from tasks import document_tasks

    document = MagicMock()
    document.id = 7
    document.processing_info = {"quality": {"ok": False, "reason": "scanned_low_text"}}

    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = document

    vector_service = MagicMock()
    vector_service.delete_document_chunks = AsyncMock(return_value=3)

    ocr_processor = MagicMock(name="ocr_processor")

    with_vectors_result = {"document_id": 7, "quality": {"ok": True, "reason": "ok"}}

    with (
        patch.object(document_tasks, "SessionLocal", return_value=db),
        patch.object(
            document_tasks,
            "get_vector_service",
            return_value=vector_service,
            create=True,
        ),
        patch.object(
            document_tasks,
            "create_ocr_processor",
            return_value=ocr_processor,
            create=True,
        ),
        patch.object(
            document_tasks.document_service,
            "process_document_with_vectors",
            AsyncMock(return_value=with_vectors_result),
        ) as mock_pdwv,
        patch.object(document_tasks.reprocess_document_ocr, "update_state"),
    ):
        result = document_tasks.reprocess_document_ocr(str(7), str(99))

    # Only the check whether the database is there: the service deletes the old
    # vectors once it has the new text.
    vector_service.delete_document_chunks.assert_awaited_once_with(
        0, raise_on_error=True
    )
    assert mock_pdwv.call_args.kwargs["replace_vectors"] is True
    assert mock_pdwv.call_args.kwargs["processor"] is ocr_processor
    assert document.processing_info["ocr_attempted"] is True
    assert document.processing_info["processed_with_ocr"] is True
    assert document.processing_info["escalation"] == "completed"
    assert result["success"] is True


def _run_reprocess_failure(monkeypatch_retries, side_effect):
    """Helper: calls reprocess_document_ocr.__wrapped__ (bypassing the
    autoretry wrapper) with a controlled self.request.retries, and makes the
    OCR processing fail with ``side_effect``. Returns the mock document.
    """
    from tasks import document_tasks

    document = MagicMock()
    document.id = 8
    from models.document import DocumentStatus

    document.status = DocumentStatus.PROCESSING
    document.processing_info = {"escalation": "queued"}

    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = document

    vector_service = MagicMock()
    vector_service.delete_document_chunks = AsyncMock(return_value=0)

    task = document_tasks.reprocess_document_ocr
    task.push_request(retries=monkeypatch_retries)
    try:
        with (
            patch.object(document_tasks, "SessionLocal", return_value=db),
            patch.object(
                document_tasks,
                "get_vector_service",
                return_value=vector_service,
                create=True,
            ),
            patch.object(
                document_tasks,
                "create_ocr_processor",
                return_value=MagicMock(),
                create=True,
            ),
            patch.object(
                document_tasks.document_service,
                "process_document_with_vectors",
                AsyncMock(side_effect=side_effect),
            ),
            patch.object(task, "update_state"),
            patch.object(document_tasks, "flag_modified"),
        ):
            with pytest.raises(type(side_effect)):
                task.__wrapped__(str(8), str(99))
    finally:
        task.pop_request()

    return document


def test_reprocess_transient_failure_does_not_mark_failed():
    """TF-365 (review finding 4): a transient error with retries remaining
    must NOT be persisted as escalation='failed'/ERROR — otherwise the user
    would see a final error during the retry window even though the retry
    might still succeed. Status/escalation stay unchanged."""
    from models.document import DocumentStatus

    document = _run_reprocess_failure(
        monkeypatch_retries=0, side_effect=RuntimeError("transient ocr blip")
    )

    assert document.processing_info.get("escalation") != "failed"
    assert document.processing_info["escalation"] == "queued"
    assert document.status == DocumentStatus.PROCESSING


def test_reprocess_non_retryable_failure_marks_failed_immediately():
    """A non-auto-retried error (e.g. ValueError) is immediately terminal —
    even without exhausted retries: escalation='failed' + ERROR."""
    from models.document import DocumentStatus

    document = _run_reprocess_failure(
        monkeypatch_retries=0, side_effect=ValueError("bad input")
    )

    assert document.processing_info["escalation"] == "failed"
    assert document.status == DocumentStatus.ERROR


def _run_reprocess_delete_failure(vector_service):
    """Helper: first attempt of reprocess_document_ocr through the autoretry
    wrapper, with ``Task.retry`` replaced. Returns the document, the ``retry``
    mock, the OCR processing mock and the raised exception.
    """
    from celery.exceptions import Retry
    from models.document import DocumentStatus
    from tasks import document_tasks

    document = MagicMock()
    document.id = 9
    document.status = DocumentStatus.PROCESSED
    document.processing_info = {"escalation": "queued"}

    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = document

    task = document_tasks.reprocess_document_ocr
    task.push_request(retries=0)
    try:
        with (
            patch.object(document_tasks, "SessionLocal", return_value=db),
            patch.object(
                document_tasks, "get_vector_service", return_value=vector_service
            ),
            patch.object(document_tasks, "create_ocr_processor"),
            patch.object(
                document_tasks.document_service,
                "process_document_with_vectors",
                AsyncMock(),
            ) as process,
            patch.object(task, "update_state"),
            patch.object(task, "retry", side_effect=Retry()) as retry,
            patch.object(document_tasks, "flag_modified"),
        ):
            with pytest.raises(Exception) as raised:
                task.run(str(9), str(99))
    finally:
        task.pop_request()

    return document, retry, process, raised.value


def test_reprocess_retries_later_when_old_vectors_cannot_be_deleted():
    """EXAMCRAFT-451: no OCR on top of old vectors. The retry waits long enough
    for a restart of the vector database, and the document stays unchanged."""
    from celery.exceptions import Retry
    from models.document import DocumentStatus

    vector_service = MagicMock()
    vector_service.delete_document_chunks = AsyncMock(
        side_effect=ConnectionError("qdrant down")
    )

    document, retry, process, raised = _run_reprocess_delete_failure(vector_service)

    assert isinstance(raised, Retry)
    assert retry.call_args.kwargs["countdown"] == 120
    process.assert_not_awaited()
    assert document.status == DocumentStatus.PROCESSED
    assert document.processing_info == {"escalation": "queued"}


def test_reprocess_without_vector_service_is_not_retried():
    """Core without Premium: the placeholder raises NotImplementedError, which
    is terminal on the first attempt."""
    from models.document import DocumentStatus
    from services.vector_service_factory import VectorServicePlaceholder

    document, retry, process, raised = _run_reprocess_delete_failure(
        VectorServicePlaceholder()
    )

    assert isinstance(raised, NotImplementedError)
    retry.assert_not_called()
    process.assert_not_awaited()
    assert document.status == DocumentStatus.ERROR
    assert document.processing_info["escalation"] == "failed"
    # The OCR never ran, so a later run may still escalate.
    assert "ocr_attempted" not in document.processing_info


def test_process_document_enqueues_ocr_when_quality_low_and_ocr_available():
    from tasks import document_tasks

    document = MagicMock()
    document.id = 5
    document.original_filename = "scan.pdf"
    document.status = MagicMock()
    document.status.value = "processed"
    document.has_vectors = True
    document.processing_info = {}

    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = document

    result = {"quality": {"ok": False, "reason": "scanned_low_text"}}

    with (
        patch.object(document_tasks, "SessionLocal", return_value=db),
        patch.object(document_tasks.process_document, "update_state"),
        patch.object(
            document_tasks.document_service,
            "process_document_with_vectors",
            AsyncMock(return_value=result),
        ),
        patch.object(document_tasks, "is_ocr_available", return_value=True),
        patch.object(
            document_tasks.reprocess_document_ocr, "apply_async"
        ) as mock_enqueue,
    ):
        document_tasks.process_document(str(5), str(99))

    mock_enqueue.assert_called_once_with(args=[str(5), str(99)])
    assert document.processing_info["escalation"] == "queued"


def test_process_document_marks_unavailable_when_ocr_missing():
    from tasks import document_tasks

    document = MagicMock()
    document.id = 6
    document.original_filename = "scan.pdf"
    document.status = MagicMock()
    document.status.value = "processed"
    document.has_vectors = True
    document.processing_info = {}

    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = document

    result = {"quality": {"ok": False, "reason": "scanned_low_text"}}

    with (
        patch.object(document_tasks, "SessionLocal", return_value=db),
        patch.object(document_tasks.process_document, "update_state"),
        patch.object(
            document_tasks.document_service,
            "process_document_with_vectors",
            AsyncMock(return_value=result),
        ),
        patch.object(document_tasks, "is_ocr_available", return_value=False),
        patch.object(
            document_tasks.reprocess_document_ocr, "apply_async"
        ) as mock_enqueue,
    ):
        document_tasks.process_document(str(6), str(99))

    mock_enqueue.assert_not_called()
    assert document.processing_info["escalation"] == "unavailable"


def test_process_document_no_escalation_when_quality_ok():
    from tasks import document_tasks

    document = MagicMock()
    document.id = 8
    document.original_filename = "clean.pdf"
    document.status = MagicMock()
    document.status.value = "processed"
    document.has_vectors = True
    document.processing_info = {}

    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = document

    result = {"quality": {"ok": True, "reason": "ok"}}

    with (
        patch.object(document_tasks, "SessionLocal", return_value=db),
        patch.object(document_tasks.process_document, "update_state"),
        patch.object(
            document_tasks.document_service,
            "process_document_with_vectors",
            AsyncMock(return_value=result),
        ),
        patch.object(document_tasks, "is_ocr_available", return_value=True),
        patch.object(
            document_tasks.reprocess_document_ocr, "apply_async"
        ) as mock_enqueue,
    ):
        document_tasks.process_document(str(8), str(99))

    mock_enqueue.assert_not_called()
    assert document.processing_info.get("escalation") == "not_needed"


def test_reprocess_document_ocr_exhausted_when_quality_still_poor():
    from tasks import document_tasks

    document = MagicMock()
    document.id = 11
    document.processing_info = {}

    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = document

    vector_service = MagicMock()
    vector_service.delete_document_chunks = AsyncMock(return_value=2)

    # OCR run still produces poor quality -> "exhausted".
    result = {"document_id": 11, "quality": {"ok": False, "reason": "scanned_low_text"}}

    with (
        patch.object(document_tasks, "SessionLocal", return_value=db),
        patch.object(document_tasks.reprocess_document_ocr, "update_state"),
        patch.object(document_tasks, "get_vector_service", return_value=vector_service),
        patch.object(document_tasks, "create_ocr_processor", return_value=MagicMock()),
        patch.object(
            document_tasks.document_service,
            "process_document_with_vectors",
            AsyncMock(return_value=result),
        ),
    ):
        out = document_tasks.reprocess_document_ocr(str(11), str(99))

    assert document.processing_info["escalation"] == "exhausted"
    assert document.processing_info["ocr_attempted"] is True
    assert document.processing_info["processed_with_ocr"] is True
    assert out["escalation"] == "exhausted"


def test_reprocess_document_ocr_error_path_sets_failed():
    """Terminal OCR error (retries exhausted) -> ocr_attempted + failed + ERROR.

    After the TF-365 review, 'failed' is only ever persisted as terminal;
    this test covers the exhausted-retry case.
    """
    from tasks import document_tasks
    from models.document import DocumentStatus

    document = _run_reprocess_failure(
        monkeypatch_retries=document_tasks.REPROCESS_MAX_RETRIES,
        side_effect=RuntimeError("OCR boom"),
    )

    assert document.processing_info["ocr_attempted"] is True
    assert document.processing_info["escalation"] == "failed"
    assert document.status == DocumentStatus.ERROR


def test_process_document_loop_guard_skips_when_already_attempted():
    from tasks import document_tasks

    document = MagicMock()
    document.id = 13
    document.original_filename = "scan.pdf"
    document.status = MagicMock()
    document.status.value = "processed"
    document.has_vectors = True
    document.processing_info = {"ocr_attempted": True, "escalation": "exhausted"}

    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = document

    result = {"quality": {"ok": False, "reason": "scanned_low_text"}}

    with (
        patch.object(document_tasks, "SessionLocal", return_value=db),
        patch.object(document_tasks.process_document, "update_state"),
        patch.object(
            document_tasks.document_service,
            "process_document_with_vectors",
            AsyncMock(return_value=result),
        ),
        patch.object(document_tasks, "is_ocr_available", return_value=True),
        patch.object(
            document_tasks.reprocess_document_ocr, "apply_async"
        ) as mock_enqueue,
    ):
        document_tasks.process_document(str(13), str(99))

    mock_enqueue.assert_not_called()
    assert document.processing_info["escalation"] == "exhausted"


def test_process_document_reports_failure_when_vectorization_failed():
    """TF-364: vectorization failed (result dict with vector_embeddings.error,
    no quality) -> consistent error envelope (success=False), NO escalation,
    no OCR reprocess.

    Previously this path fell into the no_verdict branch and incorrectly
    reported escalation='no_verdict' with success=True (status='error').
    """
    from tasks import document_tasks
    from models.document import DocumentStatus

    document = MagicMock()
    document.id = 14
    document.original_filename = "x.pdf"
    document.status = DocumentStatus.ERROR
    document.has_vectors = False
    document.error_message = "qdrant down"
    document.doc_metadata = {"error_code": "vectorization_failed"}
    document.processing_info = {}

    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = document

    # Vectorization failed: result dict without 'quality'.
    result = {"document_id": 14, "vector_embeddings": {"error": "qdrant down"}}

    with (
        patch.object(document_tasks, "SessionLocal", return_value=db),
        patch.object(document_tasks.process_document, "update_state"),
        patch.object(
            document_tasks.document_service,
            "process_document_with_vectors",
            AsyncMock(return_value=result),
        ),
        patch.object(document_tasks, "is_ocr_available", return_value=True),
        patch.object(
            document_tasks.reprocess_document_ocr, "apply_async"
        ) as mock_enqueue,
    ):
        envelope = document_tasks.process_document(str(14), str(99))

    mock_enqueue.assert_not_called()
    assert envelope["success"] is False
    assert envelope["status"] == DocumentStatus.ERROR.value
    assert envelope["error_code"] == "vectorization_failed"
    # No escalation marker on the error path.
    assert "escalation" not in document.processing_info


def test_process_document_marks_no_verdict_without_error():
    """Defensive no_verdict path: result without 'quality', but WITHOUT an error and
    status not ERROR -> escalation='no_verdict', no OCR reprocess (no verdict to
    escalate)."""
    from tasks import document_tasks
    from models.document import DocumentStatus

    document = MagicMock()
    document.id = 15
    document.original_filename = "y.pdf"
    document.status = DocumentStatus.PROCESSED
    document.has_vectors = True
    document.processing_info = {}

    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = document

    # No verdict (no 'quality'), but also no error.
    result = {
        "document_id": 15,
        "extraction": {"total_chunks": 1},
        "vector_embeddings": {},
    }

    with (
        patch.object(document_tasks, "SessionLocal", return_value=db),
        patch.object(document_tasks.process_document, "update_state"),
        patch.object(
            document_tasks.document_service,
            "process_document_with_vectors",
            AsyncMock(return_value=result),
        ),
        patch.object(document_tasks, "is_ocr_available", return_value=True),
        patch.object(
            document_tasks.reprocess_document_ocr, "apply_async"
        ) as mock_enqueue,
        patch.object(document_tasks, "flag_modified"),
    ):
        document_tasks.process_document(str(15), str(99))

    mock_enqueue.assert_not_called()
    assert document.processing_info["escalation"] == "no_verdict"


@pytest.mark.parametrize("readable", [True, False])
def test_old_vectors_are_deleted_only_once_the_new_text_is_there(readable):
    """EXAMCRAFT-468."""
    import asyncio

    from services import document_service as module

    service = module.document_service
    vectors = MagicMock()
    vectors.delete_document_chunks = AsyncMock()
    vectors.add_document_chunks = AsyncMock(side_effect=ValueError("stop here"))
    processed = MagicMock() if readable else None
    with (
        patch.object(module, "get_vector_service", return_value=vectors),
        patch.object(
            service, "process_document_content", AsyncMock(return_value=processed)
        ),
        patch.object(service, "get_document_by_id", return_value=MagicMock()),
    ):
        asyncio.run(
            service.process_document_with_vectors(7, MagicMock(), replace_vectors=True)
        )

    calls = [name for name, *_ in vectors.mock_calls]
    expected = ["delete_document_chunks", "add_document_chunks"]
    assert calls == (expected if readable else [])
