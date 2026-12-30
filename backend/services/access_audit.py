"""Audit trail for read access to sensitive endpoints (EXAMCRAFT-74).

``@audited_access`` writes one ``audit_logs`` row per handler call, whether it
succeeds, is refused or fails: who called which endpoint, with which document
scope, and how much came back. It answers "who called endpoint X without a scope
in period Y?".

The row never holds content: no search text, title or file name. Error rows keep
the HTTP status and the stable ``error_code`` only, because a ``detail`` text can
quote user input.

Requests rejected before the handler runs (401, 422, missing permission) are not
recorded here; a missing permission has its own ``permission_denied`` row.
"""

import functools
import inspect
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Callable, Iterable, Iterator, Optional

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from models.auth import User
from models.document import Document
from services.audit_service import AuditService
from services.translation_service import get_request_locale
from utils.document_visibility import filter_documents_for_user
from utils.resource_visibility import has_read_all_bypass

logger = logging.getLogger(__name__)

# Retention of ``api_access`` rows (decision 2026-12-29), enforced by
# tasks.maintenance_tasks.purge_expired_access_logs. Other audit rows have no
# general retention period yet (EXAMCRAFT-297).
ACCESS_LOG_RETENTION = timedelta(days=365)

# A client may send any number of ids; the count stays exact, the list is capped.
MAX_LOGGED_DOCUMENT_IDS = 100
_MAX_RESOURCE_ID_LENGTH = 100


@dataclass
class AccessRecord:
    """What a handler reports about its own call."""

    resource_type: str
    resource_id: Optional[str] = None
    # Owning institution of a non-document resource (e.g. an exam).
    resource_institution_id: Optional[int] = None
    document_ids: Optional[list[int]] = None
    unscoped: bool = False
    result_count: Optional[int] = None
    result_document_ids: Optional[set[int]] = None

    def scope(self, document_ids: Optional[Iterable[int]]) -> None:
        """Document filter of the call; ``None`` means it ran without one."""
        self.requested(document_ids)
        self.unscoped = document_ids is None

    def requested(self, document_ids: Optional[Iterable[int]]) -> None:
        """Documents the client named, each once: repeating an id must neither
        inflate the count nor push other ids out of the capped list."""
        self.document_ids = (
            None if document_ids is None else list(dict.fromkeys(document_ids))
        )

    def results(self, count: int, document_ids: Iterable[int]) -> None:
        """Number of hits and the documents they come from."""
        self.result_count = count
        self.result_document_ids = set(document_ids)


_current: ContextVar[Optional[AccessRecord]] = ContextVar(
    "current_access_record", default=None
)


def current_access() -> AccessRecord:
    """Record of the running ``@audited_access`` handler."""
    record = _current.get()
    if record is None:
        raise RuntimeError("current_access() called outside an audited handler")
    return record


def _document_stats(
    db: Session, user: User, document_ids: set[int], *, include_bypass: bool
) -> dict[str, Optional[int]]:
    """How many foreign institutions the documents belong to, and how many of
    them the user reads only through a superuser/``read_all`` bypass."""
    stats: dict[str, Optional[int]] = {"foreign_institution_count": 0}
    if include_bypass:
        stats["bypass_document_count"] = 0
    if not document_ids:
        return stats

    selected = db.query(Document.id).filter(Document.id.in_(document_ids))
    foreign = Document.institution_id.isnot(None)
    if user.institution_id is not None:
        foreign = foreign & (Document.institution_id != user.institution_id)
    stats["foreign_institution_count"] = (
        db.query(Document.institution_id)
        .filter(Document.id.in_(document_ids), foreign)
        .distinct()
        .count()
    )
    if include_bypass and (user.is_superuser or has_read_all_bypass(user, "documents")):
        stats["bypass_document_count"] = (
            selected.count()
            - filter_documents_for_user(selected, user, db, allow_bypass=False).count()
        )
    return stats


def _logged_ids(db: Session, user: User, requested: list[int]) -> list[int]:
    """The ids that go into the row. If the list is too long, existing documents
    the user has no access of their own to come first, so that padding a request
    cannot hide the one it was after."""
    if len(requested) <= MAX_LOGGED_DOCUMENT_IDS:
        return requested
    try:
        selected = db.query(Document.id).filter(Document.id.in_(requested))
        readable = filter_documents_for_user(selected, user, db, allow_bypass=False)
        hidden = {row[0] for row in selected} - {row[0] for row in readable}
    except Exception:
        # The order is an extra; the row itself must still be written.
        logger.error("Access audit: ordering the document ids failed", exc_info=True)
        db.rollback()
        hidden = set()
    ordered = sorted(requested, key=lambda document_id: document_id not in hidden)
    return ordered[:MAX_LOGGED_DOCUMENT_IDS]


def _build_data(
    db: Session,
    user: User,
    endpoint: str,
    record: AccessRecord,
    error: Optional[Exception],
) -> dict[str, Any]:
    requested = record.document_ids
    data: dict[str, Any] = {
        "endpoint": endpoint,
        "institution_id": user.institution_id,
        "document_ids": None if requested is None else _logged_ids(db, user, requested),
        "document_count": None if requested is None else len(requested),
        "unscoped": record.unscoped,
        "result_count": record.result_count,
        "source_document_count": None
        if record.result_document_ids is None
        else len(record.result_document_ids),
    }
    if error is not None:
        data["http_status"] = getattr(error, "status_code", 500)
        data["error_code"] = getattr(error, "error_code", None)

    # A refused call has no results: report the documents it asked for, so that
    # probing foreign ids shows up. A call that failed after reading documents
    # (chat without an answer, EXAMCRAFT-428) counts what it read.
    has_results = record.result_document_ids is not None
    if has_results:
        documents = record.result_document_ids
    else:
        documents = set(requested or ())
    try:
        data.update(
            _document_stats(
                db, user, documents, include_bypass=has_results or error is None
            )
        )
    except Exception:
        # The count is an extra; the row itself must still be written.
        logger.error(
            "Access audit: document statistics failed (%s)", endpoint, exc_info=True
        )
        db.rollback()
        data["foreign_institution_count"] = None
        data["bypass_document_count"] = None
    if record.resource_institution_id is not None:
        data["foreign_institution_count"] = int(
            record.resource_institution_id != user.institution_id
        )
    elif not documents and requested is None and record.result_document_ids is None:
        # Nothing is known about what the call was after: unknown, not zero.
        data["foreign_institution_count"] = None
    return data


def _write(
    db: Session,
    user: User,
    user_id: int,
    request: Optional[Request],
    action: str,
    endpoint: str,
    record: AccessRecord,
    error: Optional[Exception],
) -> bool:
    """Write the row; ``False`` (and an ERROR log) if it could not be stored."""
    if error is None:
        status = AuditService.STATUS_SUCCESS
    elif isinstance(error, HTTPException) and error.status_code < 500:
        status = AuditService.STATUS_FAILURE
    else:
        status = AuditService.STATUS_ERROR
    try:
        if error is not None:
            # log_action commits: never persist what a failed handler left behind.
            db.rollback()
        entry = AuditService.log_action(
            db=db,
            action=action,
            status=status,
            user_id=user_id,
            resource_type=record.resource_type,
            resource_id=record.resource_id,
            request=request,
            additional_data=_build_data(db, user, endpoint, record, error),
        )
    except Exception:
        logger.error("Access audit raised (%s)", endpoint, exc_info=True)
        entry = None
    if entry is None:
        logger.error(
            "Access audit row missing (endpoint=%s, user=%s, status=%s)",
            endpoint,
            user_id,
            status,
        )
        return False
    return True


def _parameter_of_type(signature: inspect.Signature, wanted: type) -> str:
    for name, parameter in signature.parameters.items():
        if parameter.annotation is wanted:
            return name
    raise TypeError(f"@audited_access needs a parameter annotated {wanted.__name__}")


def audited_access(
    endpoint: str,
    *,
    resource: str = "document",
    id_param: Optional[str] = None,
    action: str = AuditService.ACTION_API_ACCESS,
    unaudited_error: Optional[Callable[[str], HTTPException]] = None,
) -> Callable:
    """Audit every call of a route handler. Place it *below* the route decorator.

    Args:
        endpoint: Method and route template, e.g. ``"GET /api/v1/documents/{document_id}"``.
        resource: Resource type of the row.
        id_param: Handler parameter with the resource id. For documents it is
            also the document scope of the call.
        action: Audit action; exports of personal data use their own.
        unaudited_error: Builds, for the request locale, the error that replaces a
            successful response whose row could not be stored. Without it the
            response goes out and the gap is logged as ERROR, like other audit
            writes.
    """

    def decorate(handler: Callable) -> Callable:
        signature = inspect.signature(handler)
        db_param = _parameter_of_type(signature, Session)
        user_param = _parameter_of_type(signature, User)
        request_param = _parameter_of_type(signature, Request)

        @contextmanager
        def audit(args: tuple, kwargs: dict) -> Iterator[None]:
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            values = bound.arguments
            db, user = values[db_param], values[user_param]
            request = values[request_param]
            # Read before the handler runs: a rollback expires the instance.
            user_id = user.id
            locale = get_request_locale(request, user)

            record = AccessRecord(resource_type=resource)
            if id_param is not None:
                record.resource_id = str(values[id_param])[:_MAX_RESOURCE_ID_LENGTH]
                if resource == AuditService.RESOURCE_DOCUMENT:
                    record.scope([values[id_param]])

            def write(error: Optional[Exception]) -> bool:
                return _write(
                    db, user, user_id, request, action, endpoint, record, error
                )

            token = _current.set(record)
            try:
                yield
            except Exception as error:
                write(error)
                raise
            finally:
                _current.reset(token)

            if resource == AuditService.RESOURCE_DOCUMENT and id_param is not None:
                if record.result_count is None:
                    record.result_count = 1
            if not write(None) and unaudited_error is not None:
                raise unaudited_error(locale)

        if inspect.iscoroutinefunction(handler):

            @functools.wraps(handler)
            async def wrapper(*args, **kwargs):
                with audit(args, kwargs):
                    return await handler(*args, **kwargs)

        else:

            @functools.wraps(handler)
            def wrapper(*args, **kwargs):
                with audit(args, kwargs):
                    return handler(*args, **kwargs)

        # Lets tests compare the logged endpoint with the registered route.
        wrapper.audited_endpoint = endpoint
        return wrapper

    return decorate
