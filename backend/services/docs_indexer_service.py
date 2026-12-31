import logging
import os
import re
import subprocess
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

DOCS_SITE_PATH = os.environ.get("DOCS_SITE_PATH", "core/docs-site/docs")

# Redis SETNX key + TTL for the indexing lock. 15 min is well above the
# realistic worst case (sentence-transformers cold-load plus full re-index
# of the corpus); if exceeded, the key expires and the next attempt proceeds.
_LOCK_KEY = "docs_help:indexing_lock"
_LOCK_TTL_SECONDS = 15 * 60

# Deletes the lock only if it still belongs to the given token.
_RELEASE_SCRIPT = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
end
return 0
"""

# Tokens whose SET or release got no answer. Redis may hold the lock for them
# although no run is active, so the next attempt removes it first (EXAMCRAFT-438).
_unconfirmed_tokens: Set[str] = set()


class IndexingInProgressError(RuntimeError):
    """Raised when another indexing run (startup task or admin call) holds the lock."""


class IndexingLockUnavailableError(RuntimeError):
    """Raised when Redis is unreachable and the indexing lock can't be evaluated.

    The previous behavior of returning ``True`` (proceeding lockless) caused a
    data-corruption race: ``_clear_collection`` and concurrent upserts against
    the same Qdrant collection produced inconsistent results. Operators should
    see a 503 and retry once Redis is healthy — concurrent indexing is worse
    than a delayed indexing run.
    """


class DocsIndexerService:
    def __init__(self, db: Session):
        self.db = db

    @staticmethod
    def _acquire_lock() -> Optional[str]:
        """SETNX on Redis. Returns the token of the lock, or None if it is taken.

        Raises IndexingLockUnavailableError when Redis is unreachable. Refusing
        is safer than allowing concurrent runs against the same Qdrant
        collection.
        """
        try:
            from services.redis_service import RedisService

            client = RedisService.get_ratelimit_client()
            for leftover in list(_unconfirmed_tokens):
                client.eval(_RELEASE_SCRIPT, 1, _LOCK_KEY, leftover)
                _unconfirmed_tokens.discard(leftover)

            token = uuid.uuid4().hex
            _unconfirmed_tokens.add(token)
            acquired = client.set(_LOCK_KEY, token, nx=True, ex=_LOCK_TTL_SECONDS)
            _unconfirmed_tokens.discard(token)
            return token if acquired else None
        except Exception as e:
            logger.error(
                "Redis unreachable while acquiring docs-indexing lock; refusing run",
                exc_info=True,
            )
            raise IndexingLockUnavailableError(
                f"Cannot acquire docs-indexing lock: Redis unreachable ({e})"
            ) from e

    @staticmethod
    def _release_lock(token: str) -> None:
        try:
            from services.redis_service import RedisService

            RedisService.get_ratelimit_client().eval(
                _RELEASE_SCRIPT, 1, _LOCK_KEY, token
            )
        except Exception:
            # The next attempt of this process removes the lock. For any other
            # process the 15-min TTL on the key bounds the worst-case impact.
            # Log loud so operators can correlate with downstream "indexing
            # already in progress" 409s.
            _unconfirmed_tokens.add(token)
            logger.error(
                "Redis lock release failed for docs-indexing key %s",
                _LOCK_KEY,
                exc_info=True,
            )

    async def run_index(self, full_scan: bool = False) -> Dict[str, int]:
        """Serialize indexing via Redis SETNX lock; raises IndexingInProgressError on conflict."""
        token = self._acquire_lock()
        if not token:
            raise IndexingInProgressError(
                "Docs indexing is already in progress "
                "(startup task or another admin call holds the Redis lock)."
            )

        try:
            return await self._run_index_locked(full_scan=full_scan)
        finally:
            self._release_lock(token)

    async def _run_index_locked(self, full_scan: bool) -> Dict[str, int]:
        from models.help import HelpIndexState

        state = self.db.query(HelpIndexState).first()
        if not state:
            state = HelpIndexState()
            self.db.add(state)
            self.db.commit()
            full_scan = True

        # Lifecycle: mark as in-progress and clear any prior error before any work.
        # The DB-commit here is critical: subsequent Qdrant/git operations may fail,
        # and we want /admin/index-state to reflect "started but running" truthfully.
        state.indexing_status = "in_progress"
        state.last_error = None
        self.db.commit()

        try:
            # Ensure the docs_help collection exists before any indexing.
            # Let failures propagate — returning {indexed: 0} looked like success
            # in the caller (print "✅ Docs indexed: 0 files") and hid real errors.
            self._ensure_collection()

            if full_scan:
                # Full Replace: clear entire collection before re-indexing.
                # Clear-failure must abort (not return 0) so caller sees the error.
                self._clear_collection()
                changed = self._get_all_md_files()
                deleted = []
            elif not full_scan and state.last_indexed_sha:
                changed, deleted = self._get_changed_files(state.last_indexed_sha)
            else:
                changed = self._get_all_md_files()
                deleted = []

            indexed = 0
            failed_index: List[str] = []
            for filepath in changed:
                if await self._index_file(filepath):
                    indexed += 1
                else:
                    failed_index.append(filepath)

            deleted_count = 0
            failed_delete: List[str] = []
            for filepath in deleted:
                if await self._remove_file_from_index(filepath):
                    deleted_count += 1
                else:
                    failed_delete.append(filepath)

            failures = failed_index + failed_delete
            current_sha = self._get_current_sha()
            # Only advance last_indexed_sha when every file in the run succeeded.
            # Otherwise the next incremental scan would diff from a SHA whose
            # corpus is missing chunks, and the failed files would never be
            # retried unless they happened to change again.
            if not failures:
                state.last_indexed_sha = current_sha
                state.indexing_status = "completed"
                state.last_error = None
            else:
                state.indexing_status = "partial"
                state.last_error = (
                    f"{len(failures)} file(s) failed during indexing; "
                    f"last_indexed_sha not advanced. "
                    f"First failures: {failures[:3]}"
                )[:500]
            state.last_indexed_at = datetime.now(timezone.utc)
            state.files_indexed = indexed
            state.files_deleted = deleted_count
            self.db.commit()

            self._invalidate_stale_faq_cache(changed + deleted)

            if failures:
                logger.error(
                    "Indexing finished with failures: %d indexed, %d deleted, "
                    "%d failures (last_indexed_sha NOT advanced).",
                    indexed,
                    deleted_count,
                    len(failures),
                )
            else:
                logger.info(
                    "Indexing complete: %d indexed, %d deleted", indexed, deleted_count
                )
            return {
                "indexed": indexed,
                "deleted": deleted_count,
                "failed": len(failures),
            }
        except Exception as e:
            # Persist failure state so /admin/index-state and operators can see
            # WHY indexing stopped, not just that it did. Truncate message to
            # keep DB column small and avoid leaking large stack traces.
            try:
                self.db.rollback()  # drop any partial transaction from the failing block
                state = self.db.query(HelpIndexState).first()
                if state is not None:
                    state.indexing_status = "failed"
                    state.last_error = f"{type(e).__name__}: {str(e)[:500]}"
                    self.db.commit()
            except Exception as persist_err:
                logger.error(
                    f"Could not persist indexing failure to DB: {persist_err}",
                    exc_info=True,
                )
            raise

    def _ensure_collection(self) -> None:
        """Create the docs_help collection if it doesn't exist."""
        from services.vector_service_factory import vector_service

        if not hasattr(vector_service, "client") or vector_service.client is None:
            return

        if hasattr(vector_service, "get_or_create_collection"):
            vector_service.get_or_create_collection("docs_help")
            logger.info("Ensured docs_help collection exists")
        else:
            # Fallback: create manually if vector_service lacks the method
            from qdrant_client.http.models import VectorParams, Distance

            collections = vector_service.client.get_collections()
            if not any(c.name == "docs_help" for c in collections.collections):
                embedding_dim = 384  # Default for sentence-transformers
                vector_service.client.create_collection(
                    collection_name="docs_help",
                    vectors_config=VectorParams(
                        size=embedding_dim, distance=Distance.COSINE
                    ),
                )
                logger.info("Created docs_help collection (384 dim, cosine)")

    def _clear_collection(self) -> None:
        """Delete all points from the docs_help collection (Full Replace strategy)."""
        from services.vector_service_factory import vector_service
        from qdrant_client.http import models

        if not hasattr(vector_service, "client") or vector_service.client is None:
            logger.warning("Qdrant not available, skipping collection clear")
            return

        vector_service.client.delete(
            collection_name="docs_help",
            points_selector=models.FilterSelector(filter=models.Filter(must=[])),
        )
        logger.info("Cleared docs_help collection for full re-index")

    def _get_all_md_files(self) -> List[str]:
        md_files = []
        for root, _, files in os.walk(DOCS_SITE_PATH):
            for f in files:
                if f.endswith(".md"):
                    md_files.append(os.path.join(root, f))
        return md_files

    def _get_changed_files(self, last_sha: str) -> Tuple[List[str], List[str]]:
        # Defensive: guards against None and any other non-string sentinel.
        # The regex below would raise TypeError on None rather than returning
        # no match, masking the real issue behind a generic exception.
        if not last_sha or not isinstance(last_sha, str):
            logger.warning("No valid last_sha provided, falling back to full scan")
            return self._get_all_md_files(), []
        if not re.match(r"^[0-9a-f]{40}$", last_sha):
            logger.warning(f"Invalid SHA format: {last_sha}, falling back to full scan")
            return self._get_all_md_files(), []
        try:
            result = subprocess.run(
                [
                    "git",
                    "diff",
                    "--name-status",
                    f"{last_sha}..HEAD",
                    "--",
                    DOCS_SITE_PATH,
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            changed, deleted = [], []
            for line in result.stdout.strip().split("\n"):
                if not line:
                    continue
                parts = line.split("\t")
                status, filepath = parts[0], parts[-1]
                if status.startswith("D"):
                    deleted.append(filepath)
                else:
                    changed.append(filepath)
            return changed, deleted
        except (subprocess.CalledProcessError, FileNotFoundError, OSError) as e:
            # FileNotFoundError: git binary not on PATH (possible in minimal
            # container images); OSError: broader subprocess spawn failures.
            # ERROR rather than WARNING: every subsequent run will fall back
            # to a full scan + clear, multiplying load until the operator
            # notices. Surface enough context (last_sha, DOCS_SITE_PATH) to
            # diagnose from logs alone.
            logger.error(
                "Git diff failed (%s) for last_sha=%s docs_site_path=%s — "
                "falling back to full scan. Indexing load will multiply "
                "until git availability is restored.",
                type(e).__name__,
                last_sha,
                DOCS_SITE_PATH,
            )
            return self._get_all_md_files(), []

    def _get_current_sha(self) -> Optional[str]:
        try:
            result = subprocess.run(
                ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
            )
            return result.stdout.strip()
        except (subprocess.CalledProcessError, FileNotFoundError, OSError) as e:
            logger.warning(f"Could not determine current git SHA ({type(e).__name__})")
            return None

    def _parse_markdown(
        self, content: str, filepath: str, language: str
    ) -> List[Dict[str, Any]]:
        chunks = []
        current_section = (
            os.path.basename(filepath).replace(".md", "").replace(".en", "")
        )
        current_content: List[str] = []

        for line in content.split("\n"):
            heading_match = re.match(r"^(#{1,3})\s+(.+)", line)
            if heading_match:
                if current_content:
                    text = "\n".join(current_content).strip()
                    if len(text) > 20:
                        chunks.append(
                            {
                                "source_file": filepath,
                                "section_title": current_section,
                                "content": text[:2000],
                                "language": language,
                            }
                        )
                current_section = heading_match.group(2)
                current_content = []
            else:
                current_content.append(line)

        if current_content:
            text = "\n".join(current_content).strip()
            if len(text) > 20:
                chunks.append(
                    {
                        "source_file": filepath,
                        "section_title": current_section,
                        "content": text[:2000],
                        "language": language,
                    }
                )

        return chunks

    def _detect_language(self, filepath: str) -> str:
        if ".en." in os.path.basename(filepath):
            return "en"
        return "de"

    async def _index_file(self, filepath: str) -> bool:
        try:
            with open(filepath, encoding="utf-8") as f:
                content = f.read()
        except FileNotFoundError:
            logger.warning(f"File not found: {filepath}")
            return False

        language = self._detect_language(filepath)
        chunks = self._parse_markdown(content, filepath, language)
        await self._remove_file_from_index(filepath)

        try:
            from services.vector_service_factory import vector_service
            from qdrant_client.http.models import PointStruct
            import uuid

            if not hasattr(vector_service, "client") or vector_service.client is None:
                logger.warning("Qdrant not available, skipping indexing")
                return False

            texts = [chunk["content"] for chunk in chunks]
            embeddings = await vector_service.create_embeddings(texts)

            points = [
                PointStruct(
                    id=str(uuid.uuid4()),
                    vector=embeddings[i].tolist(),
                    payload={
                        "source_file": chunk["source_file"],
                        "section_title": chunk["section_title"],
                        "language": chunk["language"],
                        "content_preview": chunk["content"][:500],
                    },
                )
                for i, chunk in enumerate(chunks)
            ]
            vector_service.client.upsert(collection_name="docs_help", points=points)
            return True
        except Exception as e:
            logger.error(f"Failed to index {filepath}: {e}")
            return False

    async def _remove_file_from_index(self, filepath: str) -> bool:
        """Remove a file's chunks from the docs_help collection.

        Returns True on success, False on failure. Callers MUST check the
        return — silently treating failures as success let stale chunks
        accumulate in the corpus while the run reported "deleted".
        """
        try:
            from services.vector_service_factory import vector_service
            from qdrant_client.http import models

            if not hasattr(vector_service, "client") or vector_service.client is None:
                return False

            vector_service.client.delete(
                collection_name="docs_help",
                points_selector=models.FilterSelector(
                    filter=models.Filter(
                        must=[
                            models.FieldCondition(
                                key="source_file",
                                match=models.MatchValue(value=filepath),
                            )
                        ]
                    )
                ),
            )
            return True
        except Exception as e:
            logger.error(f"Failed to remove {filepath} from index: {e}")
            return False

    def _invalidate_stale_faq_cache(self, changed_files: List[str]) -> None:
        if not changed_files:
            return
        from models.help import HelpFaqCache

        entries = (
            self.db.query(HelpFaqCache).filter(HelpFaqCache.stale.is_(False)).all()
        )
        for entry in entries:
            if any(f in (entry.source_files or []) for f in changed_files):
                entry.stale = True
        self.db.commit()
