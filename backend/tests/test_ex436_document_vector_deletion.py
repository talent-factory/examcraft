"""EXAMCRAFT-436: deleting a single document also removes its vectors."""

import asyncio
import json
import os
import time
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from models.auth import AuditLog, Institution, User, UserStatus
from models.document import Document
from models.pending_vector_deletion import PendingVectorDeletion
from services import gdpr_deletion_service
from services.document_service import DocumentService
from services.vector_service_factory import VectorServicePlaceholder
from tasks import gdpr_tasks


@pytest.fixture
def user(test_db):
    suffix = uuid.uuid4().hex[:8]
    institution = Institution(
        name=f"Inst {suffix}", slug=f"ex436-{suffix}", subscription_tier="professional"
    )
    test_db.add(institution)
    test_db.flush()
    user = User(
        email=f"ex436-{suffix}@example.com",
        first_name="Test",
        last_name="User",
        institution_id=institution.id,
        status=UserStatus.ACTIVE.value,
        is_superuser=True,
    )
    test_db.add(user)
    test_db.commit()
    return user


@pytest.fixture
def make_document(test_db, user):
    def make(**values) -> int:
        document = Document(
            **{
                "filename": "a.pdf",
                "original_filename": "a.pdf",
                "file_path": f"/nonexistent/{uuid.uuid4().hex}.pdf",
                "file_size": 1,
                "mime_type": "application/pdf",
                "user_id": user.id,
                "institution_id": user.institution_id,
                **values,
            }
        )
        test_db.add(document)
        test_db.commit()
        return document.id

    return make


@pytest.fixture
def vectors(monkeypatch):
    """Vector service of a full deployment."""
    monkeypatch.setenv("DEPLOYMENT_MODE", "full")
    service = MagicMock(
        service_type="qdrant",
        is_mock=False,
        delete_documents_chunks=AsyncMock(return_value=1),
    )
    monkeypatch.setattr(gdpr_deletion_service, "get_vector_service", lambda: service)
    return service


def _marker(db, document_id):
    db.expire_all()
    return (
        db.query(PendingVectorDeletion).filter_by(document_id=document_id).one_or_none()
    )


def _exists(db, document_id) -> bool:
    return db.query(Document.id).filter_by(id=document_id).first() is not None


def test_delete_removes_vectors_and_records_proof(test_db, make_document, vectors):
    document_id = make_document()

    assert DocumentService().delete_document(document_id, test_db) is True

    vectors.delete_documents_chunks.assert_awaited_once_with(
        [document_id], raise_on_error=True
    )
    assert _marker(test_db, document_id) is None
    audit = (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "gdpr_vector_cleanup_completed")
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert json.loads(audit.additional_data)["document_ids"] == [document_id]


def test_vector_outage_keeps_marker_and_retry_job_finishes(
    test_db, make_document, vectors
):
    document_id = make_document()
    vectors.delete_documents_chunks.side_effect = RuntimeError("down")

    assert DocumentService().delete_document(document_id, test_db) is True

    assert not _exists(test_db, document_id)
    marker = _marker(test_db, document_id)
    assert (marker.attempts, marker.last_error) == (1, "RuntimeError: down")

    vectors.delete_documents_chunks.side_effect = None
    with (
        patch.object(gdpr_tasks, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
    ):
        gdpr_tasks.retry_pending_vector_deletions.run()
    assert _marker(test_db, document_id) is None


def test_unexpected_cleanup_error_does_not_undo_the_deletion(
    test_db, make_document, vectors
):
    document_id = make_document()
    with patch(
        "services.document_service.delete_vectors_of_deleted_document",
        side_effect=RuntimeError("boom"),
    ):
        assert DocumentService().delete_document(document_id, test_db) is True
    assert not _exists(test_db, document_id)
    assert _marker(test_db, document_id) is not None


def test_failed_strict_file_delete_keeps_document_and_vectors(
    test_db, make_document, vectors
):
    document_id = make_document(file_path="uploads/a.pdf")
    service = DocumentService()
    service.use_s3 = True
    with patch(
        "services.document_service.storage_service.delete_file",
        side_effect=RuntimeError("s3 down"),
    ):
        assert service.delete_document(document_id, test_db, strict=True) is False

    assert _exists(test_db, document_id)
    assert _marker(test_db, document_id) is None
    vectors.delete_documents_chunks.assert_not_called()


def test_file_is_kept_when_the_marker_cannot_be_written(
    test_db, make_document, vectors, tmp_path
):
    file = tmp_path / "a.pdf"
    file.write_text("x")
    document_id = make_document(file_path=str(file))
    with patch(
        "services.document_service.record_document_vector_deletion",
        side_effect=RuntimeError("db"),
    ):
        assert DocumentService().delete_document(document_id, test_db) is False
    assert file.exists()
    assert _exists(test_db, document_id)


def test_file_removed_by_a_concurrent_deletion_counts_as_deleted(
    test_db, make_document, tmp_path
):
    """EXAMCRAFT-441: the file vanishes right before it is removed."""
    file = tmp_path / "a.pdf"
    file.write_text("x")
    document_id = make_document(file_path=str(file))
    real_remove = os.remove

    def _remove_twice(path):
        real_remove(path)
        real_remove(path)

    with patch("services.document_service.os.remove", _remove_twice):
        assert DocumentService().delete_document(document_id, test_db, strict=True)
    assert not _exists(test_db, document_id)


@pytest.mark.parametrize("strict", [False, True])
def test_other_file_errors_keep_the_document(test_db, make_document, tmp_path, strict):
    file = tmp_path / "a.pdf"
    file.write_text("x")
    document_id = make_document(file_path=str(file))
    with patch("services.document_service.os.remove", side_effect=PermissionError):
        deleted = DocumentService().delete_document(document_id, test_db, strict=strict)
    assert deleted is False
    assert _exists(test_db, document_id)


def test_existing_marker_does_not_block_deletion(test_db, make_document, vectors):
    document_id = make_document()
    test_db.add(PendingVectorDeletion(document_id=document_id))
    test_db.commit()

    assert DocumentService().delete_document(document_id, test_db) is True
    assert _marker(test_db, document_id) is None


def test_feature_owned_document_is_left_to_the_retry_job(
    test_db, make_document, vectors
):
    """Never embedded by its module: no call per document, only the marker."""
    document_id = make_document(managed_by="some_feature")

    assert DocumentService().delete_document(document_id, test_db, strict=True) is True

    vectors.delete_documents_chunks.assert_not_called()
    assert _marker(test_db, document_id).attempts == 0


@pytest.mark.parametrize("managed_by", [None, "some_feature"])
def test_without_vector_service_nothing_is_left_behind(
    test_db, make_document, managed_by, monkeypatch
):
    monkeypatch.delenv("QDRANT_URL", raising=False)
    document_id = make_document(managed_by=managed_by)
    with patch.object(gdpr_deletion_service, "logger") as log:
        assert DocumentService().delete_document(document_id, test_db) is True
    assert _marker(test_db, document_id) is None
    log.warning.assert_not_called()
    log.error.assert_not_called()


def test_placeholder_in_full_mode_keeps_marker(
    test_db, make_document, vectors, monkeypatch
):
    monkeypatch.setattr(
        gdpr_deletion_service, "get_vector_service", VectorServicePlaceholder
    )
    document_id = make_document()
    assert DocumentService().delete_document(document_id, test_db) is True
    assert _marker(test_db, document_id).attempts == 1


@pytest.mark.parametrize("upsert_error", [None, RuntimeError("timeout")])
@pytest.mark.parametrize("full", [True, False])
def test_document_deleted_while_embedding_is_marked(
    test_db, make_document, vectors, monkeypatch, upsert_error, full
):
    """The points written after the deletion would otherwise stay forever."""
    document_id = make_document()
    service = DocumentService()
    if not full:
        monkeypatch.delenv("DEPLOYMENT_MODE")
        monkeypatch.setattr(
            gdpr_deletion_service, "get_vector_service", VectorServicePlaceholder
        )

    async def embed(_processed):
        assert service.delete_document(document_id, test_db) is True
        assert _marker(test_db, document_id) is None
        if upsert_error:
            raise upsert_error
        return MagicMock()

    embedder = MagicMock(add_document_chunks=embed)
    processed = MagicMock(total_chunks=1, processing_time=0.1, total_pages=1)
    with (
        patch.object(
            service, "process_document_content", AsyncMock(return_value=processed)
        ),
        patch("services.document_service.get_vector_service", return_value=embedder),
    ):
        asyncio.run(service.process_document_with_vectors(document_id, test_db))

    test_db.rollback()  # the marker must be committed, not just flushed
    assert (_marker(test_db, document_id) is not None) is full


def test_endpoint_keeps_the_event_loop_free(test_db, make_document, vectors, user):
    from api.documents import delete_document

    document_id = make_document()

    async def slow(*_args, **_kwargs):
        time.sleep(0.3)
        return 1

    vectors.delete_documents_chunks = slow
    ticks = 0

    async def run():
        nonlocal ticks
        task = asyncio.create_task(
            delete_document(
                document_id=document_id,
                http_request=None,
                current_user=user,
                db=test_db,
            )
        )
        while not task.done():
            await asyncio.sleep(0.02)
            ticks += 1
        return await task

    assert asyncio.run(run()).status_code == 200
    assert ticks > 5


@pytest.mark.parametrize("by_retry_job", [False, True])
def test_marker_renewed_during_the_cleanup_survives(
    test_db, make_document, vectors, by_retry_job
):
    """Vectors written after the Qdrant call must not lose their marker."""
    document_id = make_document()
    if by_retry_job:
        vectors.delete_documents_chunks.side_effect = RuntimeError("down")
        assert DocumentService().delete_document(document_id, test_db) is True

    async def purge(_ids, **_kwargs):
        gdpr_deletion_service.mark_vectors_of_vanished_document(test_db, document_id)
        return 0

    vectors.delete_documents_chunks = purge
    if by_retry_job:
        with (
            patch.object(gdpr_tasks, "SessionLocal", return_value=test_db),
            patch.object(test_db, "close"),
        ):
            gdpr_tasks.retry_pending_vector_deletions.run()
    else:
        assert DocumentService().delete_document(document_id, test_db) is True

    assert _marker(test_db, document_id) is not None


def test_marking_a_vanished_document_never_raises(test_db, vectors):
    with (
        patch.object(
            gdpr_deletion_service,
            "record_document_vector_deletion",
            side_effect=RuntimeError("db"),
        ),
        patch.object(gdpr_deletion_service, "logger") as log,
    ):
        gdpr_deletion_service.mark_vectors_of_vanished_document(test_db, 4711)
    log.critical.assert_called_once()


@pytest.mark.parametrize("task", ["process_document", "reprocess_document_ocr"])
def test_task_marks_a_document_that_no_longer_exists(
    test_db, make_document, vectors, task
):
    from tasks import document_tasks

    document_id = make_document()
    test_db.query(Document).filter_by(id=document_id).delete()
    test_db.commit()
    celery_task = getattr(document_tasks, task)
    with (
        patch.object(document_tasks, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch.object(celery_task, "update_progress"),
        pytest.raises(ValueError, match="nicht gefunden"),
    ):
        celery_task.run(str(document_id), "1")
    assert _marker(test_db, document_id) is not None


@pytest.mark.parametrize("managed_by", [None, "some_feature"])
def test_interrupted_deletion_without_vector_service_leaves_no_marker(
    test_db, make_document, managed_by
):
    """The retry job could never clear it and would fail every hour."""
    document_id = make_document(managed_by=managed_by)
    with patch(
        "services.document_service.delete_vectors_of_deleted_document",
        side_effect=RuntimeError("process died"),
    ):
        assert DocumentService().delete_document(document_id, test_db) is True
    assert _marker(test_db, document_id) is None


@pytest.mark.parametrize("managed_by", [None, "some_feature"])
def test_marker_is_written_when_the_vector_service_cannot_be_loaded(
    test_db, make_document, monkeypatch, managed_by
):
    def broken():
        raise RuntimeError("bad configuration")

    monkeypatch.setattr(gdpr_deletion_service, "get_vector_service", broken)
    document_id = make_document(managed_by=managed_by)
    assert DocumentService().delete_document(document_id, test_db) is True
    assert _marker(test_db, document_id) is not None


def test_retry_job_never_purges_an_existing_document(test_db, make_document, vectors):
    """E.g. an ID assigned again after the database was restored."""
    existing, gone = make_document(), make_document()
    test_db.query(Document).filter_by(id=gone).delete()
    test_db.add_all(PendingVectorDeletion(document_id=i) for i in (existing, gone))
    test_db.commit()

    with (
        patch.object(gdpr_tasks, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch.object(gdpr_tasks, "logger") as log,
    ):
        gdpr_tasks.retry_pending_vector_deletions.run()

    purged = [
        i for c in vectors.delete_documents_chunks.await_args_list for i in c.args[0]
    ]
    assert gone in purged
    assert existing not in purged
    assert _marker(test_db, existing) is None
    assert log.warning.call_args.args[1:] == ([existing],)


def test_deletion_while_a_stale_marker_is_dropped_keeps_its_marker(
    test_db, make_document, vectors
):
    """The deletion runs between the job's lookup and its removal."""
    document_id = make_document()
    test_db.add(PendingVectorDeletion(document_id=document_id))
    test_db.commit()
    vectors.delete_documents_chunks.side_effect = RuntimeError("down")
    real_query, raced = test_db.query, []

    def query(*entities):
        if entities[0] is PendingVectorDeletion and not raced:
            raced.append(True)
            assert DocumentService().delete_document(document_id, test_db) is True
        return real_query(*entities)

    with patch.object(test_db, "query", side_effect=query):
        gdpr_tasks._drop_markers_of_existing_documents(test_db)

    assert raced
    assert _marker(test_db, document_id) is not None
