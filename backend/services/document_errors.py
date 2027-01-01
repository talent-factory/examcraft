"""
Strukturierte Document-Processing-Fehler mit stabilen Codes (TF-331).

Background: ``process_document_content`` and the vector-embedding pipeline
catch arbitrary exceptions and persist a text in ``metadata.error``. With that
string alone the UI would have no i18n, no actionable hint, no programmatic
error handling.

By raising :class:`DocumentProcessingError` with a stable ``code`` (and
optional ``details`` like the offending filename), the upstream catch-block
captures both the human-readable message (for logs / support) AND the
machine-readable code (for the frontend's localisation lookup).

Codes are stable, snake_case identifiers — never localise them, never
break compatibility silently. New codes are additive; deprecated codes
must keep their meaning.
"""

from typing import Any, Dict, Optional

import botocore.exceptions
import httpx
import redis.exceptions
import sqlalchemy.exc


# ---------------------------------------------------------------------------
# Error codes — stable, machine-readable identifiers used by the frontend
# i18n lookup. Add new codes by appending; never repurpose an existing one.
# ---------------------------------------------------------------------------

LEGACY_DOC_FORMAT = "legacy_doc_format"
"""Legacy Word .doc (CFB/OLE2) — needs conversion to .docx."""

EMPTY_DOCUMENT = "empty_document"
"""Document parsed but contained no extractable text (image-only PDF, empty
DOCX, whitespace-only .txt/.md)."""

BINARY_CONTENT = "binary_content"
"""Text-extension file (.txt/.md) whose bytes don't look like text — likely
a binary blob renamed with a misleading extension."""

UNSUPPORTED_FORMAT = "unsupported_format"
"""MIME type / extension not in the supported allowlist."""

VECTORIZATION_FAILED = "vectorization_failed"
"""Document was extracted successfully but the vector embedding step
failed (Qdrant unavailable, dimension mismatch, …)."""

FILE_CORRUPT = "file_corrupt"
"""File could not be opened or parsed — likely corrupt upload."""

OCR_ENGINE_FAILURE = "ocr_engine_failure"
"""Tesseract OCR engine failed at runtime (binary/tessdata missing or
misconfigured, language pack absent, version mismatch). Distinct from
``empty_document`` so the operator sees the real cause (TF-360)."""

CONTENT_TOO_LARGE = "content_too_large"
"""Text/code file or notebook exceeds the structural limits (lines, cells,
size) the text pipeline accepts (EXAMCRAFT-276)."""

PDF_TOO_COMPLEX = "pdf_too_complex"
"""Reading the PDF took more memory or time than allowed, or crashed
(EXAMCRAFT-468)."""

DOCX_TOO_COMPLEX = "docx_too_complex"
"""The same for a DOCX (EXAMCRAFT-476)."""

UNKNOWN_ERROR = "unknown_error"
"""Catch-all fallback when no other code applies. The stored text then
names the exception type only, see ``public_error_text()``."""


class DocumentProcessingError(ValueError):
    """ValueError subclass that carries a stable error code + diagnostic details.

    Subclassing ``ValueError`` keeps backward compatibility — existing
    ``except ValueError`` and ``pytest.raises(ValueError, match=...)``
    callsites work unchanged.

    Args:
        code: One of the module-level constants (``LEGACY_DOC_FORMAT``, …).
        message: Human-readable message — goes into logs and, through the
            API, to the user: no server paths, no text of other exceptions.
        **details: Arbitrary structured diagnostics (e.g. ``filename=...``).
            Frontend may surface these in tooltips for support diagnosis.
    """

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.details: Dict[str, Any] = dict(details)


class DocumentProcessInterrupted(Exception):
    """The process that reads a document did not start, or ended for a reason
    that lies in the machine and not in the document (EXAMCRAFT-468)."""


def classify_error(exc: BaseException) -> tuple[str, Dict[str, Any]]:
    """Return ``(code, details)`` for any exception, defaulting to UNKNOWN_ERROR.

    Used by ``process_document_content`` so it doesn't have to ``isinstance``
    everywhere — generic exceptions get the fallback code transparently.
    """
    if isinstance(exc, DocumentProcessingError):
        return exc.code, exc.details
    return UNKNOWN_ERROR, {}


def public_error_text(exc: BaseException) -> str:
    """Text for fields that the API returns, e.g. ``error_message``.

    Only messages written for the user are passed on. Any other exception can
    name internal hosts, paths or statements: log it, and return its type.
    """
    if isinstance(exc, DocumentProcessingError):
        return str(exc)
    return f"The processing failed ({type(exc).__name__})."


# Failures of a connection, whichever client reports them.
_TRANSIENT_EXCEPTIONS = (
    DocumentProcessInterrupted,
    ConnectionError,
    TimeoutError,
    httpx.TransportError,
    botocore.exceptions.ConnectionError,
    botocore.exceptions.HTTPClientError,
    redis.exceptions.ConnectionError,
    redis.exceptions.TimeoutError,
    sqlalchemy.exc.OperationalError,
    sqlalchemy.exc.InterfaceError,
    sqlalchemy.exc.TimeoutError,
)


def _http_status(exc: BaseException) -> Optional[int]:
    """Status of a failed HTTP call (OpenAI, Qdrant, S3), else None."""
    if isinstance(exc, botocore.exceptions.ClientError):
        return exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    if hasattr(exc, "retry_after_s"):  # qdrant_client's ResourceExhaustedResponse
        return 429
    status = getattr(exc, "status_code", None)
    return status if isinstance(status, int) else None


def is_transient_error(exc: BaseException) -> bool:
    """Whether a later attempt may succeed: a service was unreachable or
    overloaded, as opposed to a problem with the document (EXAMCRAFT-457).

    Services wrap the original error, so its causes are checked as well.
    Qdrant keeps the cause in ``source``.
    """
    current: Optional[BaseException] = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, DocumentProcessingError):
            return False
        if isinstance(current, _TRANSIENT_EXCEPTIONS):
            return True
        status = _http_status(current)
        if status is not None:
            return status in (408, 429) or status >= 500
        source = getattr(current, "source", None)
        current = source if isinstance(source, BaseException) else current.__cause__
    return False


def known_codes() -> tuple[str, ...]:
    """Return all known error codes — used by tests to assert exhaustiveness."""
    return (
        LEGACY_DOC_FORMAT,
        EMPTY_DOCUMENT,
        BINARY_CONTENT,
        UNSUPPORTED_FORMAT,
        VECTORIZATION_FAILED,
        FILE_CORRUPT,
        OCR_ENGINE_FAILURE,
        CONTENT_TOO_LARGE,
        PDF_TOO_COMPLEX,
        DOCX_TOO_COMPLEX,
        UNKNOWN_ERROR,
    )


def safe_filename_detail(filename: Optional[str]) -> Dict[str, Any]:
    """Build a ``{filename: ...}`` details dict only when filename is truthy.

    Avoids cluttering metadata with empty strings or None.
    """
    return {"filename": filename} if filename else {}
