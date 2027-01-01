"""
Document Service for ExamCraft AI
Manages file upload, validation, and storage
Supports both local filesystem and S3-compatible storage
"""

import asyncio
import os
import uuid
import tempfile
import aiofiles
import magic
from typing import List, Optional, Dict, Any
from fastapi import UploadFile, HTTPException
from sqlalchemy.orm import Session
from errors import api_error
from models.auth import User
from models.document import Document, DocumentStatus
from services.docling_service import DoclingService, ProcessedDocument
from services.document_processors.code_text import (
    CODE_MIME_BY_EXTENSION,
    is_code_mime,
    language_for,
)
from services.document_errors import (
    EMPTY_DOCUMENT,
    VECTORIZATION_FAILED,
    DocumentProcessingError,
    classify_error,
    is_transient_error,
    public_error_text,
)
from services.gdpr_deletion_service import (
    delete_vectors_of_deleted_document,
    mark_vectors_of_vanished_document,
    record_document_vector_deletion,
)
from services.vector_service_factory import get_vector_service
from services.storage_service import storage_service
from services.translation_service import DEFAULT_LOCALE
from utils.tenant_utils import SubscriptionLimits
from utils.thread_completion import run_to_completion
from datetime import datetime
import logging

logger = logging.getLogger(__name__)


class DocumentService:
    def __init__(self, upload_dir: str = "storage/uploads"):
        self.upload_dir = upload_dir
        self.max_file_size = 50 * 1024 * 1024  # 50MB
        self.supported_formats = {
            "application/pdf": ".pdf",
            "application/msword": ".doc",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
            "text/plain": ".txt",
            "text/markdown": ".md",
            # Code files and notebooks as text (EXAMCRAFT-276)
            **{mime: ext for ext, mime in CODE_MIME_BY_EXTENSION.items()},
        }

        # Check if S3 storage is configured
        self.use_s3 = storage_service.is_configured
        if self.use_s3:
            logger.info("Using S3 storage for document uploads")
        else:
            logger.info("Using local filesystem storage for document uploads")
            # Create the upload directory only when local storage is used
            os.makedirs(upload_dir, exist_ok=True)

        # Initialize Docling service
        self.docling_service = DoclingService()

    async def upload_document(
        self,
        file: UploadFile,
        user_id: Optional[int] = None,
        db: Optional[Session] = None,
        managed_by: Optional[str] = None,
        *,
        locale: str = DEFAULT_LOCALE,
        offload_storage: bool = True,
    ) -> Document:
        """
        Upload and store document

        Args:
            file: FastAPI UploadFile object
            user_id: Optional user ID for association (integer)
            db: Database session
            managed_by: Owning feature module for an internal document
                (``Document.managed_by``, TF-986); set on insert so the row
                is never briefly visible as a regular document

        Returns:
            Document: Created Document object

        A regular document (no ``managed_by``) of a user is entered for the
        user's institution, and only if it still fits the document and storage
        limits; otherwise the stored file is removed again (EXAMCRAFT-440).

        ``offload_storage``: write to S3 and enter the document, which may wait
        for other uploads of the institution, in the threadpool, so that the
        event loop of the API goes on answering (EXAMCRAFT-433). Celery tasks pass
        False: ``SoftTimeLimitExceeded`` is raised in the main thread, and while
        that waits for a pool thread it would skip this method's cleanup and
        the error handling of the task.

        Raises:
            HTTPException: On validation errors, 403 if a limit is reached
        """

        async def blocking(func, *args, undo=None, **kwargs):
            if offload_storage:
                return await run_to_completion(func, *args, undo=undo, **kwargs)
            return func(*args, **kwargs)

        def enter() -> None:
            self._enter_document(db, document, locale)
            try:
                db.refresh(document)
            except Exception:
                withdraw()
                raise

        def withdraw(_=None) -> None:
            nonlocal keep_file
            try:
                db.rollback()
                db.delete(document)
                db.commit()
            except Exception:
                # A complete document is better than a row without its file.
                keep_file = True
                logger.exception("Could not withdraw the document of %s", file_path)

        async def remove_stored_file() -> None:
            if keep_file:
                return
            try:
                if object_key:
                    await blocking(storage_service.delete_file, object_key)
                elif file_path and os.path.exists(file_path):
                    os.remove(file_path)
            except Exception:
                logger.exception(
                    "Could not remove stored file: %s", object_key or file_path
                )

        file_path = None
        object_key = None
        keep_file = False

        try:
            # 1. File Validation
            await self._validate_file(file, locale)

            # 2. Generate unique filename
            file_extension = self._get_file_extension(file.filename)
            unique_filename = f"{uuid.uuid4()}{file_extension}"

            # 3. Read file content
            content = await file.read()
            await file.seek(0)
            # Not every caller states ``file.size``
            self._check_file_size(len(content), locale)

            # 4. Detect MIME type from content
            actual_mime_type = self._detect_mime_type_from_bytes(content, file.filename)

            if self.use_s3:
                # S3 Storage: Upload to S3
                object_key = f"uploads/{unique_filename}"
                await blocking(
                    storage_service.upload_file,
                    file_data=content,
                    object_key=object_key,
                    content_type=actual_mime_type,
                )
                # Store S3 object key as file_path
                file_path = object_key
                logger.info(f"File uploaded to S3: {object_key}")
            else:
                # Local Storage: Save to disk
                file_path = os.path.join(self.upload_dir, unique_filename)
                await self._save_file_to_disk(file, file_path)
                logger.info(f"File saved locally: {file_path}")

            # 5. Create database entry
            document = Document(
                filename=unique_filename,
                original_filename=file.filename,
                file_path=file_path,
                file_size=file.size or len(content),
                mime_type=actual_mime_type,
                status=DocumentStatus.UPLOADED,
                user_id=user_id,
                vector_collection=f"doc_{uuid.uuid4().hex[:8]}",
                managed_by=managed_by,
            )

            if db:
                await blocking(enter, undo=withdraw)

            logger.info(f"Document uploaded successfully: {document.id}")
            return document

        except (HTTPException, asyncio.CancelledError):
            # Rejected by a check, or the request was cancelled
            await remove_stored_file()
            raise
        except Exception as e:
            logger.exception("Document upload failed")
            await remove_stored_file()
            raise api_error(500, "documents_upload_failed", locale) from e

    @staticmethod
    def _enter_document(db: Session, document: Document, locale: str) -> None:
        """Check the limits and add the row in one short transaction."""
        try:
            if document.managed_by is None and document.user_id is not None:
                # Reloaded: the user may have moved to another institution while
                # the file was being stored.
                user = db.get(User, document.user_id, populate_existing=True)
                if user is not None:
                    SubscriptionLimits.reserve_document(
                        user, db, document.file_size, locale
                    )
                    document.institution_id = user.institution_id
            db.add(document)
            db.commit()
        except Exception:
            db.rollback()  # ends the lock before the file is removed
            raise

    def _check_file_size(self, size: int, locale: str) -> None:
        if size > self.max_file_size:
            raise api_error(
                413,
                "documents_file_too_large",
                locale,
                max_mb=self.max_file_size // (1024 * 1024),
            )

    async def _validate_file(
        self, file: UploadFile, locale: str = DEFAULT_LOCALE
    ) -> None:
        """Validate the uploaded file"""

        # Check file size
        if file.size:
            self._check_file_size(file.size, locale)

        # Check filename
        if not file.filename:
            raise api_error(400, "documents_filename_missing", locale)

        # Check file extension
        if not self._is_supported_format(file.filename):
            raise api_error(
                400,
                "documents_format_unsupported",
                locale,
                formats=", ".join(self.supported_formats.values()),
            )

        # Check content type if provided
        if file.content_type and file.content_type not in self.supported_formats:
            logger.warning(
                f"Content-Type mismatch: {file.content_type} for {file.filename}"
            )

    @staticmethod
    def _tag_code_chunks(document: Document, processed_doc: ProcessedDocument) -> None:
        """Put file path and language into the chunks of a code file.

        The path comes from the git import (``source_info['path']``), else the
        file name; it lands in the vector payload and so reaches retrieval and
        the generation prompt (EXAMCRAFT-276).
        """
        if not is_code_mime(document.mime_type or ""):
            return
        info = document.source_info or {}
        path = info.get("path") if isinstance(info, dict) else None
        path = path if isinstance(path, str) and path else document.original_filename
        language = processed_doc.metadata.get("language") or language_for(path)
        for chunk in processed_doc.chunks:
            chunk.metadata["file_path"] = path
            if language:
                chunk.metadata.setdefault("language", language)

    def _is_supported_format(self, filename: str) -> bool:
        """Check whether the file format is supported"""
        if not filename:
            return False

        extension = self._get_file_extension(filename)
        return extension.lower() in self.supported_formats.values()

    def _get_file_extension(self, filename: str) -> str:
        """Extract the file extension"""
        if not filename:
            return ""
        return os.path.splitext(filename)[1].lower()

    async def _save_file_to_disk(self, file: UploadFile, file_path: str) -> None:
        """Save file to disk"""
        async with aiofiles.open(file_path, "wb") as f:
            content = await file.read()
            await f.write(content)

        # Reset file pointer for potential further processing
        await file.seek(0)

    def _detect_mime_type(self, file_path: str) -> str:
        """Detect the MIME type of the stored file"""
        try:
            mime_type = magic.from_file(file_path, mime=True)
            return mime_type
        except Exception as e:
            logger.warning(f"Could not detect MIME type for {file_path}: {str(e)}")
            # Fallback based on extension
            extension = self._get_file_extension(file_path)
            for mime, ext in self.supported_formats.items():
                if ext == extension:
                    return mime
            return "application/octet-stream"

    def _detect_mime_type_from_bytes(self, content: bytes, filename: str) -> str:
        """Detect the MIME type from file bytes.

        The file extension is authoritative when it maps to one of our
        ``supported_formats``. ``magic.from_buffer`` reads only the leading
        bytes and frequently disagrees with the extension in ways that break
        downstream processing:

        * ``.docx`` is reported as ``application/zip`` on older libmagic
          versions (OOXML is a ZIP archive under the hood).
        * ``.doc`` is reported as ``application/x-ole-storage``.
        * ``.md`` is reported as ``text/plain`` because Markdown is
          syntactically plain text — but routing it through ``_process_text``
          loses the markdown-specific path (heading extraction, syntax
          stripping).

        **Tradeoff:** trusting the extension means a renamed file (e.g. a
        PDF saved as ``.docx``) is routed to the wrong processor. The
        downstream parsers will reject malformed input loudly, and the
        text processors apply a printable-character check to refuse
        binaries renamed to ``.txt``/``.md``. Mismatches are logged at
        INFO level so admins can correlate downstream failures.

        For unrecognised extensions we still fall back to whatever libmagic
        returned so the upstream validation can produce a useful error.
        """
        try:
            detected = magic.from_buffer(content, mime=True)
        except Exception as e:
            logger.warning(f"Could not detect MIME type from buffer: {str(e)}")
            detected = None

        extension_mime = self._mime_for_extension(filename)
        if extension_mime is not None:
            if detected and detected != extension_mime:
                logger.info(
                    f"libmagic returned {detected!r} for {filename!r}; "
                    f"using extension-derived MIME {extension_mime!r}"
                )
            return extension_mime

        if detected and detected in self.supported_formats:
            return detected

        return detected or "application/octet-stream"

    def _mime_for_extension(self, filename: str) -> Optional[str]:
        """Return the supported MIME for ``filename``'s extension, if any."""
        extension = self._get_file_extension(filename)
        if not extension:
            return None
        for mime, ext in self.supported_formats.items():
            if ext == extension:
                return mime
        return None

    def get_document_by_id(self, document_id: int, db: Session) -> Optional[Document]:
        """Get document by ID"""
        return db.query(Document).filter(Document.id == document_id).first()

    def update_document_status(
        self,
        document_id: int,
        status: DocumentStatus,
        db: Session,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Optional[Document]:
        """Update document status"""
        document = self.get_document_by_id(document_id, db)
        if not document:
            return None

        document.status = status

        if metadata:
            document.doc_metadata = metadata

        if status == DocumentStatus.PROCESSED:
            document.processed_at = datetime.utcnow()

        db.commit()
        db.refresh(document)

        return document

    def delete_document(
        self, document_id: int, db: Session, *, strict: bool = False
    ) -> bool:
        """Delete document, file and vectors.

        The vectors are removed after the commit. If that fails, the document
        stays deleted (True) and the marker written in the same transaction
        lets ``retry_pending_vector_deletions`` catch up (EXAMCRAFT-436).
        Blocking (storage, database, Qdrant): do not call on the event loop.

        ``strict``: a failed S3 delete aborts (returns False, DB row kept)
        instead of only logging a warning -- for callers that must not leave
        an orphaned file behind (portfolio deletion, TF-986).
        """
        document = self.get_document_by_id(document_id, db)
        if not document:
            return False

        try:
            # Provenance lives in the document row (``source_info``) and, for
            # Git imports, as a copy in the job row; drop both together. Done
            # before the irreversible file delete: if it fails, nothing is
            # lost and the whole delete rolls back (fail-closed).
            self._scrub_git_import_job(document, db)

            # Same reason for the marker. Feature-owned documents are not
            # embedded by their module: the marker alone covers strays, without
            # one Qdrant call per document of e.g. a whole portfolio.
            owner_id = document.user_id
            feature_owned = document.managed_by is not None
            record_document_vector_deletion(db, document_id)

            # Delete file from storage
            if self.use_s3 and document.file_path.startswith("uploads/"):
                # S3 Storage: Delete from S3
                try:
                    storage_service.delete_file(document.file_path)
                    logger.info(f"Deleted file from S3: {document.file_path}")
                except Exception as e:
                    if strict:
                        raise
                    logger.warning(
                        f"Failed to delete S3 file {document.file_path}: {e}"
                    )
            else:
                # Local Storage: Delete from disk
                try:
                    os.remove(document.file_path)
                    logger.info(f"Deleted file from disk: {document.file_path}")
                except FileNotFoundError:
                    # Already gone, e.g. removed by a concurrent deletion of the
                    # same document. Checking first would leave a gap.
                    logger.info(f"File already gone from disk: {document.file_path}")

            # Delete from database
            db.delete(document)
            db.commit()

            logger.info(f"Document deleted: {document_id}")

        except Exception as e:
            logger.error(f"Failed to delete document {document_id}: {str(e)}")
            db.rollback()
            return False

        if not feature_owned:
            try:
                delete_vectors_of_deleted_document(db, document_id, owner_id)
            except Exception:
                # The document is gone, reporting a failure would be wrong.
                logger.exception(
                    f"Vector cleanup of deleted document {document_id} failed, "
                    "the retry job takes over"
                )
                db.rollback()
        return True

    @staticmethod
    def _scrub_git_import_job(document: Document, db: Session) -> None:
        """Remove a deleted document's provenance from its Git import job.

        ``GitImportJob.results`` and ``selected_paths`` keep the repository
        path and the document id of every imported file. They would outlive
        the document (the job only cascades with the *user*), so the entry is
        redacted in the caller's transaction (EXAMCRAFT-278). Jobs that have
        not finished are left alone: their task still needs ``selected_paths``
        to stay idempotent (known gap: the task may write the entry back
        until it finishes). The audit log keeps its own record. No commit here.
        """
        from sqlalchemy.orm.attributes import flag_modified

        from models.git_import_job import GitImportJob

        info = document.source_info or {}
        job_id = info.get("git_import_job_id")
        path = info.get("path")
        if (
            info.get("type") != "git"
            or not isinstance(job_id, int)
            or isinstance(job_id, bool)
        ):
            return
        # Row lock: two documents of one job deleted concurrently must not
        # overwrite each other's redaction (lost update).
        job = (
            db.query(GitImportJob)
            .filter(GitImportJob.id == job_id)
            .with_for_update()
            .one_or_none()
        )
        if job is None or job.status not in ("succeeded", "partial", "failed"):
            return
        redacted = False
        results = []
        for entry in job.results or []:
            if isinstance(entry, dict) and entry.get("document_id") == document.id:
                entry = {
                    k: v for k, v in entry.items() if k not in ("path", "document_id")
                }
                redacted = True
            results.append(entry)
        if not redacted:
            return
        job.results = results
        job.selected_paths = [p for p in (job.selected_paths or []) if p != path]
        flag_modified(job, "results")
        flag_modified(job, "selected_paths")

    def _get_local_file_path(self, document: Document) -> str:
        """
        Get local file path for processing. Downloads from S3 if needed.

        Args:
            document: Document model instance

        Returns:
            Local file path (either original or temp file from S3)
        """
        if self.use_s3 and document.file_path.startswith("uploads/"):
            # Download from S3 to temp file
            logger.info(f"Downloading from S3 for processing: {document.file_path}")
            file_data = storage_service.download_file(document.file_path)

            # Get file extension
            ext = self._get_file_extension(document.original_filename)

            # Create temp file with proper extension
            temp_file = tempfile.NamedTemporaryFile(
                suffix=ext, delete=False, prefix="examcraft_"
            )
            temp_file.write(file_data)
            temp_file.close()

            logger.info(f"Downloaded S3 file to temp: {temp_file.name}")
            return temp_file.name
        else:
            # Local file - return as-is
            return document.file_path

    def _cleanup_temp_file(self, file_path: str, document: Document) -> None:
        """Cleanup temp file if it was created for S3 download"""
        if self.use_s3 and document.file_path.startswith("uploads/"):
            self._remove_temp_file(file_path)

    def _remove_temp_file(self, file_path: str) -> None:
        """Without the document: after a lost DB connection, reading it raises."""
        if self.use_s3:
            # This was a temp file from S3 download
            if os.path.exists(file_path) and file_path.startswith(
                tempfile.gettempdir()
            ):
                try:
                    os.unlink(file_path)
                    logger.debug(f"Cleaned up temp file: {file_path}")
                except Exception as e:
                    logger.warning(f"Failed to cleanup temp file {file_path}: {e}")

    async def process_document_content(
        self,
        document_id: int,
        db: Optional[Session] = None,
        processor: Optional[Any] = None,
        *,
        raise_transient: bool = False,
    ) -> Optional[ProcessedDocument]:
        """
        Process document content using the Docling service

        Args:
            document_id: ID of the document to process
            db: Database session (optional - creates a new session if not provided)
            processor: Optional processor override (e.g. PyMuPDF with OCR);
                falls back to the configured default service
            raise_transient: Raise when a service was unreachable, and leave the
                document in PROCESSING. For callers that try again later.

        Returns:
            ProcessedDocument or None on errors
        """
        # Create a new session if not provided (for background tasks)
        from database import SessionLocal

        if db is None:
            db = SessionLocal()
            close_db = True
        else:
            close_db = False

        local_file_path = None
        stored_path = None
        document = None

        try:
            document = self.get_document_by_id(document_id, db)
            if not document:
                logger.error(f"Document {document_id} not found")
                return None
            stored_path = document.file_path

            # Set status to processing
            document.status = DocumentStatus.PROCESSING
            db.commit()

            # Get local file path (downloads from S3 if needed)
            local_file_path = self._get_local_file_path(document)

            # Processor override for the OCR escalation (TF-360): if an
            # explicit processor is passed (PyMuPDF with OCR), use it,
            # otherwise use the configured default service (PyMuPDF).
            active_processor = processor or self.docling_service
            processed_doc = await active_processor.process_document(
                document_id=document.id,
                file_path=local_file_path,
                filename=document.original_filename,
                mime_type=document.mime_type,
            )

            # Reject empty extractions early — otherwise the document would
            # be marked PROCESSED but vectorization would silently fail at
            # the Qdrant upsert step, leaving has_vectors=False with no
            # explanation visible to the user.
            if not processed_doc.chunks:
                raise DocumentProcessingError(
                    EMPTY_DOCUMENT,
                    f"No extractable text in document '{document.original_filename}'.",
                    filename=document.original_filename,
                )

            self._tag_code_chunks(document, processed_doc)

            first_chunk = processed_doc.chunks[0].content
            # Strip NUL characters, which PostgreSQL doesn't support
            clean_chunk = first_chunk.replace("\x00", "").replace("\0", "")
            content_preview = (
                clean_chunk[:200] + "..." if len(clean_chunk) > 200 else clean_chunk
            )

            # Update document with processed data
            document.status = DocumentStatus.PROCESSED
            document.doc_metadata = processed_doc.metadata
            document.content_preview = content_preview
            document.processed_at = datetime.utcnow()

            db.commit()
            db.refresh(document)

            logger.info(
                f"Document {document_id} processed successfully with {processed_doc.total_chunks} chunks"
            )
            return processed_doc

        except Exception as e:
            logger.error(f"Document processing failed for {document_id}: {str(e)}")
            db.rollback()  # the failure may have broken the transaction
            if raise_transient and is_transient_error(e):
                raise

            # Set status to error with a structured code, so the UI can
            # display a localized error instead of just the raw English message.
            error_code, error_details = classify_error(e)
            document = self.get_document_by_id(document_id, db)
            if document:
                document.status = DocumentStatus.ERROR
                document.doc_metadata = {
                    "error": public_error_text(e),
                    "error_code": error_code,
                    "error_details": error_details,
                    "processing_failed_at": datetime.utcnow().isoformat(),
                }
                db.commit()

            return None
        finally:
            # Cleanup temp file if S3 was used
            if local_file_path and local_file_path != stored_path:
                self._remove_temp_file(local_file_path)
            if close_db:
                db.close()

    def _reset_to_processing(self, document_id: int, db: Session) -> None:
        """The text is saved as PROCESSED before the vectors exist. While the
        caller waits to try again, the document must not read as finished."""
        try:
            db.rollback()  # the failure may have broken the transaction
            document = self.get_document_by_id(document_id, db)
            if document is None:
                # A failed upsert may still have reached Qdrant, and the retry
                # that would notice the deletion may never run.
                mark_vectors_of_vanished_document(db, document_id)
            elif document.status == DocumentStatus.PROCESSED:
                document.status = DocumentStatus.PROCESSING
                db.commit()
        except Exception as e:
            logger.error(f"Could not reset the status of document {document_id}: {e}")
            db.rollback()

    async def process_document_with_vectors(
        self,
        document_id: int,
        db: Optional[Session] = None,
        processor: Optional[Any] = None,
        *,
        raise_transient: bool = False,
        replace_vectors: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """
        Process document AND create vector embeddings (processor-agnostic)

        Args:
            document_id: ID of the document to process
            db: Database session (optional - creates a new session if not provided)
            processor: Optional processor override (e.g. PyMuPDF with OCR);
                falls back to the configured default processor
                (see process_document_content).
            raise_transient: See process_document_content.
            replace_vectors: Delete the vectors of an earlier run, once the new
                text is there: if reading fails, the document keeps them.

        Returns:
            Dictionary with processing and embedding statistics
        """
        # Create a new session if not provided (for background tasks)
        from database import SessionLocal

        if db is None:
            db = SessionLocal()
            close_db = True
        else:
            close_db = False

        processed_doc = None
        try:
            # First run normal document processing (possibly with OCR processor)
            processed_doc = await self.process_document_content(
                document_id, db, processor=processor, raise_transient=raise_transient
            )

            if not processed_doc:
                logger.error(f"Document processing failed for {document_id}")
                return None

            # Create vector embeddings
            logger.info(f"Creating vector embeddings for document {document_id}")
            vector_service = get_vector_service()
            if replace_vectors:
                # First, because a deletion that reports an error may still have
                # happened.
                if document := self.get_document_by_id(document_id, db):
                    document.has_vectors = False
                    db.commit()
                # Otherwise old chunks with a higher chunk_index are left behind.
                # raise_on_error: an outage would be reported as "0 deleted".
                await vector_service.delete_document_chunks(
                    document_id, raise_on_error=True
                )
            embedding_stats = await vector_service.add_document_chunks(processed_doc)

            # Update document with vector collection info
            info: Dict[str, Any] = {}
            document = self.get_document_by_id(document_id, db)
            if document:
                # Set vector collection name
                document.vector_collection = f"doc_{document_id}"

                # Set has_vectors flag
                document.has_vectors = True

                # Extend metadata with embedding info
                if not document.doc_metadata:
                    document.doc_metadata = {}

                # Update metadata (SQLAlchemy JSON field requires special handling)
                document.doc_metadata["embedding_model"] = embedding_stats.model_name
                document.doc_metadata["embedding_dimension"] = (
                    embedding_stats.embedding_dimension
                )
                document.doc_metadata["total_chunks"] = embedding_stats.total_chunks
                document.doc_metadata["embedding_processing_time"] = (
                    embedding_stats.processing_time
                )
                document.doc_metadata["vector_created_at"] = (
                    datetime.utcnow().isoformat()
                )

                # Mark as modified for SQLAlchemy
                from sqlalchemy.orm.attributes import flag_modified

                flag_modified(document, "doc_metadata")

                # Compute the quality verdict and store it in processing_info
                # (a column separate from doc_metadata; no migration needed).
                from services.quality_assessor import (
                    assess_quality,
                    compute_quality_stats,
                )

                stats = compute_quality_stats(processed_doc, document.file_size or 0)
                verdict = assess_quality(stats)

                info = dict(document.processing_info or {})
                info["quality"] = {
                    "ok": verdict.ok,
                    "reason": verdict.reason,
                    "signals": verdict.signals,
                }
                chain = list(info.get("processor_chain", []))
                chain.append(processed_doc.metadata.get("processing_method", "unknown"))
                info["processor_chain"] = chain
                info["processed_with_ocr"] = bool(
                    processed_doc.metadata.get("ocr_enabled", False)
                ) or info.get("processed_with_ocr", False)
                document.processing_info = info
                flag_modified(document, "processing_info")

                db.commit()
                db.refresh(document)

            # Document disappeared between embedding and reload: return a
            # clean None instead of a KeyError on info["quality"] (TF-360
            # review fix).
            if document is None:
                logger.error(
                    f"Document {document_id} disappeared after embedding; aborting"
                )
                mark_vectors_of_vanished_document(db, document_id)
                return None

            logger.info(f"Vector embeddings created for document {document_id}")

            return {
                "document_id": document_id,
                "quality": info["quality"],
                "extraction": {
                    "total_chunks": processed_doc.total_chunks,
                    "processing_time": processed_doc.processing_time,
                    "total_pages": processed_doc.total_pages,
                },
                "vector_embeddings": {
                    "total_chunks": embedding_stats.total_chunks,
                    "embedding_dimension": embedding_stats.embedding_dimension,
                    "model_name": embedding_stats.model_name,
                    "processing_time": embedding_stats.processing_time,
                },
            }

        except Exception as e:
            logger.error(
                f"Vector embedding creation failed for {document_id}: {str(e)}"
            )
            if raise_transient and is_transient_error(e):
                self._reset_to_processing(document_id, db)
                raise

            # Mark the document as ERROR so the UI does not display it as
            # "Verarbeitet" without vectors. Surface a structured error code
            # so the frontend can render a localised, actionable message —
            # if the underlying processor already attached a code we keep
            # it; otherwise we treat it as a vectorisation failure.
            inner_code, inner_details = classify_error(e)
            if inner_code == "unknown_error":
                inner_code = VECTORIZATION_FAILED
            db.rollback()  # the failure may have broken the transaction
            document = self.get_document_by_id(document_id, db)
            if document is None:
                # A failed upsert may still have reached Qdrant.
                mark_vectors_of_vanished_document(db, document_id)
            else:
                document.status = DocumentStatus.ERROR
                metadata = dict(document.doc_metadata or {})
                metadata["vector_embedding_error"] = public_error_text(e)
                metadata["error_code"] = inner_code
                metadata["error_details"] = inner_details
                document.doc_metadata = metadata
                from sqlalchemy.orm.attributes import flag_modified

                flag_modified(document, "doc_metadata")
                try:
                    db.commit()
                except Exception as commit_err:
                    # Persisting the ERROR status failed (e.g. DB
                    # unreachable). Roll back so the caller doesn't inherit a
                    # poisoned transaction; the error envelope below is still
                    # returned (vector_embeddings.error), so the task reports
                    # success=False instead of silently leaving the document
                    # as "processed" without vectors.
                    logger.error(
                        f"Persistieren des ERROR-Status fehlgeschlagen für "
                        f"{document_id}: {commit_err}"
                    )
                    try:
                        db.rollback()
                    except Exception as rb_err:
                        logger.error(
                            f"DB-Rollback fehlgeschlagen für {document_id}: {rb_err}"
                        )

            extraction_stats = (
                {
                    "total_chunks": processed_doc.total_chunks,
                    "processing_time": processed_doc.processing_time,
                    "total_pages": processed_doc.total_pages,
                }
                if processed_doc is not None
                else {"error": "processing_failed_before_vectorization"}
            )
            return {
                "document_id": document_id,
                "extraction": extraction_stats,
                "vector_embeddings": {"error": public_error_text(e)},
            }
        finally:
            if close_db:
                db.close()

    async def get_document_chunks(
        self, document_id: int, db: Session
    ) -> Optional[List[Dict[str, Any]]]:
        """
        Get a document's processed chunks from the vector store

        Args:
            document_id: ID of the document
            db: Database session

        Returns:
            List of chunks or None
        """
        document = self.get_document_by_id(document_id, db)
        if not document or document.status != DocumentStatus.PROCESSED:
            return None

        local_file_path = None

        try:
            # Get chunks from the vector store (Qdrant)
            vector_service = get_vector_service()

            # Check if vector service has get_document_chunks method
            if not hasattr(vector_service, "get_document_chunks"):
                logger.warning(
                    "Vector service does not support get_document_chunks, falling back to re-processing"
                )
                # Fallback: reprocess the document to obtain chunks
                # Get local file path (downloads from S3 if needed)
                local_file_path = self._get_local_file_path(document)

                processed_doc = await self.docling_service.process_document(
                    document_id=document.id,
                    file_path=local_file_path,
                    filename=document.original_filename,
                    mime_type=document.mime_type,
                )

                # Convert chunks to dictionary format
                chunks_data = []
                for chunk in processed_doc.chunks:
                    chunks_data.append(
                        {
                            "chunk_index": chunk.chunk_index,
                            "content": chunk.content,
                            "page_number": chunk.page_number,
                            "metadata": chunk.metadata,
                        }
                    )
                return chunks_data

            # Get chunks from the vector store
            search_results = await vector_service.get_document_chunks(document_id)

            if not search_results:
                logger.warning(
                    f"No chunks found in vector store for document {document_id}"
                )
                return []

            # Sort by chunk_index
            search_results.sort(
                key=lambda x: x.chunk_index if hasattr(x, "chunk_index") else 0
            )

            # Convert SearchResult to dictionary format
            chunks_data = []
            for result in search_results:
                chunk_data = {
                    "chunk_index": result.chunk_index
                    if hasattr(result, "chunk_index")
                    else 0,
                    "content": result.content,
                    "page_number": result.metadata.get("page_number")
                    if hasattr(result, "metadata") and result.metadata
                    else None,
                    "metadata": result.metadata if hasattr(result, "metadata") else {},
                }
                chunks_data.append(chunk_data)

            return chunks_data

        except Exception as e:
            logger.error(f"Failed to get document chunks for {document_id}: {str(e)}")
            return None
        finally:
            # Cleanup temp file if S3 was used
            if local_file_path and document:
                self._cleanup_temp_file(local_file_path, document)

    async def get_full_document_content(
        self, document_id: int, db: Session
    ) -> Optional[str]:
        """
        Get the full document content for content preview

        Args:
            document_id: ID of the document
            db: Database session

        Returns:
            Full document content as a string, or None
        """
        document = self.get_document_by_id(document_id, db)
        if not document:
            return None

        local_file_path = None

        try:
            # Special handling for chat exports
            if (
                document.doc_metadata
                and document.doc_metadata.get("source") == "chat_export"
            ):
                # Full content is stored in doc_metadata
                full_content = document.doc_metadata.get("full_content")
                if full_content:
                    return full_content
                # Fall back to content_preview if full_content isn't available
                return document.content_preview or "Chat-Content nicht verfügbar"

            # If the document hasn't been processed yet, process it first
            if document.status == DocumentStatus.UPLOADED:
                processed_doc = await self.process_document_content(document_id, db)
                if not processed_doc:
                    return None
            elif document.status == DocumentStatus.PROCESSING:
                # Document is currently being processed, wait briefly and retry
                return None
            elif document.status == DocumentStatus.ERROR:
                # Document could not be processed
                return None

            # Get local file path (downloads from S3 if needed)
            local_file_path = self._get_local_file_path(document)

            # Process document to obtain the full content
            processed_doc = await self.docling_service.process_document(
                document_id=document.id,
                file_path=local_file_path,
                filename=document.original_filename,
                mime_type=document.mime_type,
            )

            if not processed_doc or not processed_doc.chunks:
                return None

            # Combine all chunks into the full content
            full_content = []
            for chunk in processed_doc.chunks:
                # Strip NUL characters, which PostgreSQL doesn't support
                clean_content = chunk.content.replace("\x00", "").replace("\0", "")
                full_content.append(clean_content)

            return "\n\n".join(full_content)

        except Exception as e:
            logger.error(
                f"Failed to get full document content for {document_id}: {str(e)}"
            )
            return None
        finally:
            # Cleanup temp file if S3 was used
            if local_file_path and document:
                self._cleanup_temp_file(local_file_path, document)


# Global service instance
document_service = DocumentService()
