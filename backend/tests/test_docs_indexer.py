"""Tests for DocsIndexerService (TF-308)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from redis.exceptions import TimeoutError as RedisTimeoutError

from services import docs_indexer_service
from services.docs_indexer_service import (
    DocsIndexerService,
    IndexingLockUnavailableError,
)


# Bypass Redis lock acquisition in tests that exercise the full run_index flow.
# The lock contract is tested independently in
# test_acquire_lock_raises_on_redis_unavailable.
_BYPASS_LOCK = patch.multiple(
    "services.docs_indexer_service.DocsIndexerService",
    _acquire_lock=MagicMock(return_value=True),
    _release_lock=MagicMock(),
)


def test_parse_markdown_into_chunks():
    service = DocsIndexerService.__new__(DocsIndexerService)
    content = (
        "# Title\n\nFirst paragraph with enough content to pass the length check.\n\n"
        "## Section 2\n\nSecond paragraph with enough content to pass the length check."
    )
    chunks = service._parse_markdown(content, "test.md", "de")

    assert len(chunks) >= 2
    assert chunks[0]["section_title"] == "Title"
    assert "First paragraph" in chunks[0]["content"]


def test_detect_language_from_filename():
    service = DocsIndexerService.__new__(DocsIndexerService)
    assert service._detect_language("docs.en.md") == "en"
    assert service._detect_language("docs.md") == "de"
    assert service._detect_language("guide.en.md") == "en"


def test_parse_empty_content_returns_no_chunks():
    service = DocsIndexerService.__new__(DocsIndexerService)
    chunks = service._parse_markdown("", "empty.md", "de")
    assert chunks == []


def test_parse_short_sections_skipped():
    service = DocsIndexerService.__new__(DocsIndexerService)
    content = (
        "# Title\n\nOK\n\n## Section\n\nThis is a longer paragraph with enough content."
    )
    chunks = service._parse_markdown(content, "test.md", "de")
    # "OK" has < 20 chars so it's skipped
    assert all(len(c["content"]) >= 20 for c in chunks)


@pytest.mark.asyncio
async def test_full_scan_clears_collection_before_indexing():
    """full_scan=True must delete all points from docs_help before re-indexing."""
    mock_db = MagicMock()
    # HelpIndexState query returns None → triggers full_scan
    mock_db.query.return_value.first.return_value = None
    mock_db.add = MagicMock()
    mock_db.commit = MagicMock()

    service = DocsIndexerService(mock_db)

    mock_client = MagicMock()
    mock_vector_service = MagicMock()
    mock_vector_service.client = mock_client
    mock_vector_service.create_embeddings = AsyncMock(return_value=[])

    with (
        _BYPASS_LOCK,
        patch(
            "services.docs_indexer_service.DocsIndexerService._get_all_md_files",
            return_value=[],
        ),
        patch(
            "services.docs_indexer_service.DocsIndexerService._get_current_sha",
            return_value="abc123" * 6 + "abcd",
        ),
        patch(
            "services.vector_service_factory.vector_service",
            mock_vector_service,
        ),
    ):
        await service.run_index(full_scan=True)

    # Verify collection was cleared
    mock_client.delete.assert_called_once()
    call_kwargs = mock_client.delete.call_args
    assert call_kwargs[1]["collection_name"] == "docs_help"


@pytest.mark.asyncio
async def test_incremental_scan_does_not_clear_collection():
    """full_scan=False should NOT delete all points."""
    mock_db = MagicMock()
    mock_state = MagicMock()
    mock_state.last_indexed_sha = "a" * 40
    mock_db.query.return_value.first.return_value = mock_state
    mock_db.commit = MagicMock()

    service = DocsIndexerService(mock_db)

    mock_client = MagicMock()
    mock_vector_service = MagicMock()
    mock_vector_service.client = mock_client

    with (
        _BYPASS_LOCK,
        patch(
            "services.docs_indexer_service.DocsIndexerService._get_changed_files",
            return_value=([], []),
        ),
        patch(
            "services.docs_indexer_service.DocsIndexerService._get_current_sha",
            return_value="b" * 40,
        ),
        patch(
            "services.vector_service_factory.vector_service",
            mock_vector_service,
        ),
    ):
        await service.run_index(full_scan=False)

    # delete should NOT have been called (no full clear)
    mock_client.delete.assert_not_called()


def test_invalid_sha_falls_back_to_full_scan():
    service = DocsIndexerService.__new__(DocsIndexerService)
    with patch.object(
        service, "_get_all_md_files", return_value=["a.md", "b.md"]
    ) as mock_all:
        changed, deleted = service._get_changed_files("not-a-valid-sha; rm -rf /")
        assert changed == ["a.md", "b.md"]
        assert deleted == []
        mock_all.assert_called_once()


@pytest.mark.asyncio
async def test_indexing_status_transitions_on_success():
    """Happy path: idle → in_progress → completed, no last_error."""
    mock_db = MagicMock()
    mock_state = MagicMock()
    mock_state.last_indexed_sha = None
    mock_db.query.return_value.first.return_value = mock_state
    mock_db.commit = MagicMock()

    service = DocsIndexerService(mock_db)

    mock_client = MagicMock()
    mock_vector_service = MagicMock()
    mock_vector_service.client = mock_client

    with (
        _BYPASS_LOCK,
        patch(
            "services.docs_indexer_service.DocsIndexerService._get_all_md_files",
            return_value=[],
        ),
        patch(
            "services.docs_indexer_service.DocsIndexerService._get_current_sha",
            return_value="a" * 40,
        ),
        patch(
            "services.vector_service_factory.vector_service",
            mock_vector_service,
        ),
    ):
        await service.run_index(full_scan=True)

    # After run: status='completed', error cleared
    assert mock_state.indexing_status == "completed"
    assert mock_state.last_error is None


@pytest.mark.asyncio
async def test_indexing_status_transitions_on_failure():
    """Failure path: in_progress → failed, last_error populated with exception info."""
    mock_db = MagicMock()
    mock_state = MagicMock()
    mock_state.last_indexed_sha = None
    mock_db.query.return_value.first.return_value = mock_state
    mock_db.commit = MagicMock()

    service = DocsIndexerService(mock_db)

    mock_vector_service = MagicMock()
    mock_vector_service.client = MagicMock()

    # _ensure_collection raises — propagates per PR #23 hardening
    with (
        _BYPASS_LOCK,
        patch(
            "services.docs_indexer_service.DocsIndexerService._ensure_collection",
            side_effect=RuntimeError("Qdrant connection refused"),
        ),
        patch(
            "services.vector_service_factory.vector_service",
            mock_vector_service,
        ),
    ):
        with pytest.raises(RuntimeError, match="Qdrant connection refused"):
            await service.run_index(full_scan=True)

    # Status reflects failure; last_error carries a truncated signature
    assert mock_state.indexing_status == "failed"
    assert mock_state.last_error is not None
    assert "RuntimeError" in mock_state.last_error
    assert "Qdrant connection refused" in mock_state.last_error


@pytest.mark.asyncio
async def test_acquire_lock_raises_on_redis_unavailable():
    """Redis-down must NOT silently allow concurrent indexing — refusing is
    safer than racing two clear+upsert runs against the same Qdrant
    collection. Operators see a 503 and retry once Redis is healthy."""
    with patch(
        "services.redis_service.RedisService.get_ratelimit_client",
        side_effect=ConnectionError("redis down"),
    ):
        with pytest.raises(IndexingLockUnavailableError):
            DocsIndexerService._acquire_lock()


@pytest.mark.asyncio
async def test_run_index_propagates_lock_unavailable_error():
    """run_index must surface the new error so the admin endpoint can map it
    to a 503 response."""
    mock_db = MagicMock()
    service = DocsIndexerService(mock_db)

    with patch(
        "services.redis_service.RedisService.get_ratelimit_client",
        side_effect=ConnectionError("redis down"),
    ):
        with pytest.raises(IndexingLockUnavailableError):
            await service.run_index(full_scan=False)


class _LateRedis:
    """Runs every command, but while ``late`` is set the answer comes too late."""

    def __init__(self):
        self.value = None
        self.late = False

    def _answer(self, result):
        if self.late:
            raise RedisTimeoutError("Timeout reading from socket")
        return result

    def set(self, key, value, nx, ex):
        assert nx and ex == docs_indexer_service._LOCK_TTL_SECONDS
        if self.value is not None:
            return self._answer(None)
        self.value = value
        return self._answer(True)

    def eval(self, script, numkeys, key, token):
        if self.value != token:
            return self._answer(0)
        self.value = None
        return self._answer(1)


@pytest.fixture
def late_redis(monkeypatch):
    client = _LateRedis()
    monkeypatch.setattr(docs_indexer_service, "_unconfirmed_tokens", set())
    monkeypatch.setattr(
        "services.redis_service.RedisService.get_ratelimit_client", lambda: client
    )
    return client


def test_lock_set_without_an_answer_does_not_block_the_next_run(late_redis):
    """EXAMCRAFT-438: the client gives up after a second, Redis sets the lock."""
    late_redis.late = True
    with pytest.raises(IndexingLockUnavailableError):
        DocsIndexerService._acquire_lock()
    assert late_redis.value is not None

    late_redis.late = False
    token = DocsIndexerService._acquire_lock()
    assert token and late_redis.value == token


def test_failed_release_does_not_block_the_next_run(monkeypatch, late_redis):
    token = DocsIndexerService._acquire_lock()
    with monkeypatch.context() as m:
        m.setattr(late_redis, "eval", MagicMock(side_effect=RedisTimeoutError()))
        DocsIndexerService._release_lock(token)
    assert late_redis.value == token

    assert DocsIndexerService._acquire_lock()


def test_lock_of_an_active_run_stays(late_redis):
    token = DocsIndexerService._acquire_lock()

    assert DocsIndexerService._acquire_lock() is None
    # Expired and taken by another process meanwhile: not ours to delete.
    late_redis.value = "other"
    DocsIndexerService._release_lock(token)
    assert late_redis.value == "other"
