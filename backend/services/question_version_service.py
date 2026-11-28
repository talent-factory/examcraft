"""
Review workflow of question versions (EXAMCRAFT-189, resolution of EXAMCRAFT-176).

A question (``question_reviews``) owns numbered versions (``question_versions``);
each version carries exactly one review status::

    pending ──► in_review ──► approved ──► withdrawn
       │            │
       └────────────┴──────► rejected

* ``pending`` -> ``in_review``: start the review.
* ``pending``/``in_review`` -> ``approved``: approve. Four-eyes (institution flag
  ``require_second_reviewer``): the author of the version, anybody who edited its
  content and, transitively, the authors/editors of the version it was copied or
  restored from must not approve it. A reviewer who only started the review may.
  A newer approval supersedes the previous one without changing its status: the
  older version stays ``approved`` but is no longer ``current_approved_version_id``.
* ``pending``/``in_review`` -> ``rejected``: reject, reason mandatory.
* ``approved`` -> ``withdrawn``: withdraw, reason mandatory. Withdrawing the
  current approved version clears ``current_approved_version_id`` (no fallback
  to an older version): the question leaves the pool.
* ``in_review`` -> ``pending``: anybody except the reviewer edits the open version
  (the reviewer's own corrections keep it ``in_review``).
* ``rejected`` and ``withdrawn`` are final; there is no ``approved`` -> ``rejected``.

Only one version per question may be open (``pending``/``in_review``, DB-enforced).
Content of a version that is not open is never changed: an edit without an open
version creates a new ``pending`` version, "restore" copies any version of the
question into a new ``pending`` version. The approved wording therefore stays valid
until a newer version is approved; rejecting and then editing an approved question
cannot replace it (there is no ``approved`` -> ``rejected``).

Transition note: the content columns of ``question_reviews`` are no longer written
(EXAMCRAFT-217); content lives only in ``question_versions`` and is read through
``services.question_content``. ``sync_head_status`` still mirrors the *effective*
version's review status into ``review_status``/``reviewed_by``/``reviewed_at`` of
the question, because the exam pool, dashboard and queue counters filter on them:
the current approved version if there is one (so existing exams and the pool keep
the approved wording while a newer version is under review; an open version is
mirrored only while no version is current), otherwise the latest version
(``withdrawn`` is stored as ``rejected``, the legacy CHECK has no ``withdrawn``).
``question.versions`` is ordered by ``version_number``; "latest" is its last element.
"""

import logging
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from errors import api_error
from models.auth import User
from models.question_review import (
    QuestionReview,
    ReviewComment,
    ReviewHistory,
)
from models.question_version import (
    OPEN_VERSION_STATUSES,
    QuestionVersion,
    QuestionVersionStatus,
)
from services.translation_service import DEFAULT_LOCALE

# Content fields copied from one version to the next.
CONTENT_FIELDS = (
    "question_text",
    "question_type",
    "options",
    "correct_answer",
    "explanation",
    "difficulty",
    "topic",
    "language",
    "bloom_level",
    "ln_level",
    "estimated_time_minutes",
    "quality_tier",
    "confidence_score",
    "competency_id",
    "source_chunks",
    "source_documents",
    "generation_metadata",
    "exam_id",
)

# Content fields a user may change through the edit endpoint.
EDITABLE_FIELDS = (
    "question_text",
    "options",
    "correct_answer",
    "explanation",
    "difficulty",
    "bloom_level",
    "estimated_time_minutes",
)

logger = logging.getLogger(__name__)

_PENDING = QuestionVersionStatus.PENDING.value
_IN_REVIEW = QuestionVersionStatus.IN_REVIEW.value
_APPROVED = QuestionVersionStatus.APPROVED.value
_REJECTED = QuestionVersionStatus.REJECTED.value
_WITHDRAWN = QuestionVersionStatus.WITHDRAWN.value


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def lock_question(db: Session, question: QuestionReview) -> None:
    """Serialise concurrent workflow actions on one question (row lock)."""
    db.refresh(question, with_for_update=True)


def create_question(
    db: Session,
    *,
    content: dict[str, Any],
    review_status: str = _PENDING,
    reviewed_by: Optional[int] = None,
    reviewed_at: Optional[datetime] = None,
    **question_fields: Any,
) -> QuestionReview:
    """Create a question together with its version 1 (EXAMCRAFT-217).

    ``content`` holds the ``CONTENT_FIELDS`` of version 1; the content columns
    of ``question_reviews`` are not written. ``question_fields`` are the
    remaining question attributes (institution, creator, visibility ...). An
    ``approved`` question also gets ``current_approved_version_id``.
    """
    unknown = set(content) - set(CONTENT_FIELDS)
    if unknown:
        raise ValueError(f"Unknown content fields: {sorted(unknown)}")
    misplaced = set(question_fields) & set(CONTENT_FIELDS)
    if misplaced:
        raise ValueError(
            f"Content fields belong into content=, not the question row: "
            f"{sorted(misplaced)}"
        )
    # The legacy status "edited" is a pending version (no CHECK on the version).
    version_status = _PENDING if review_status == "edited" else review_status
    question = QuestionReview(
        review_status=version_status,
        reviewed_by=reviewed_by,
        reviewed_at=reviewed_at,
        **question_fields,
    )
    db.add(question)
    db.flush()
    is_open = version_status == _PENDING
    version = QuestionVersion(
        question_id=question.id,
        version_number=1,
        created_by=question.created_by,
        review_status=version_status,
        reviewed_by=None if is_open else reviewed_by,
        reviewed_at=None if is_open else reviewed_at,
        **content,
    )
    db.add(version)
    db.flush()
    if version_status == _APPROVED:
        question.current_approved_version_id = version.id
    db.refresh(question, ["versions"])
    return question


def ensure_first_version(db: Session, question: QuestionReview) -> None:
    """Create version 1 for a legacy question that has none yet (idempotent).

    New questions are created through ``create_question`` and always have a
    version. This remains for rows that predate it (backfilled by EXAMCRAFT-211)
    and for rows created directly, e.g. in tests; version 1 is then built from
    the legacy content columns. Removed together with the columns in
    EXAMCRAFT-207. An already approved question also gets
    ``current_approved_version_id``.
    """
    if question.versions:
        return
    status = question.review_status
    if status == "edited":
        status = _PENDING
    version = QuestionVersion(
        question_id=question.id,
        version_number=1,
        created_by=question.created_by,
        review_status=status,
        reviewed_by=question.reviewed_by if status != _PENDING else None,
        reviewed_at=question.reviewed_at if status != _PENDING else None,
        **{field: getattr(question, field) for field in CONTENT_FIELDS},
    )
    db.add(version)
    db.flush()
    if status == _APPROVED:
        question.current_approved_version_id = version.id
    db.refresh(question, ["versions"])


def get_open_version(question: QuestionReview) -> Optional[QuestionVersion]:
    return next(
        (v for v in question.versions if v.review_status in OPEN_VERSION_STATUSES),
        None,
    )


def get_current_approved_version(
    question: QuestionReview,
) -> Optional[QuestionVersion]:
    if question.current_approved_version_id is None:
        return None
    return next(
        (v for v in question.versions if v.id == question.current_approved_version_id),
        None,
    )


def get_version(question: QuestionReview, version_id: int) -> Optional[QuestionVersion]:
    return next((v for v in question.versions if v.id == version_id), None)


def head_version(question: QuestionReview) -> Optional[QuestionVersion]:
    """The version a reviewer works with: open, else current approved, else latest."""
    return (
        get_open_version(question)
        or get_current_approved_version(question)
        or (question.versions[-1] if question.versions else None)
    )


def head_version_id(open_id=None):
    """SQL expression for the id of ``head_version`` (NULL without versions).

    Used as join condition by ``utils/question_query``: evaluated once per
    question, then the version is read by primary key. ``open_id`` may supply
    the id of the open version from an already joined alias; otherwise it is
    looked up by a correlated subquery.
    """
    qv = QuestionVersion
    if open_id is None:
        open_id = (
            select(qv.id)
            .where(
                qv.question_id == QuestionReview.id,
                qv.review_status.in_(OPEN_VERSION_STATUSES),
            )
            .correlate(QuestionReview)
            .scalar_subquery()
        )
    latest_id = (
        select(qv.id)
        .where(qv.question_id == QuestionReview.id)
        .order_by(qv.version_number.desc())
        .limit(1)
        .correlate(QuestionReview)
        .scalar_subquery()
    )
    return func.coalesce(open_id, QuestionReview.current_approved_version_id, latest_id)


def head_column(version_column):
    """SQL expression for a column of ``head_version`` (queue status counters).

    Open version, else the current approved one, else the latest.
    """
    return (
        select(version_column)
        .where(QuestionVersion.id == head_version_id())
        .correlate(QuestionReview)
        .scalar_subquery()
    )


def head_status_column():
    """SQL expression for the status of ``head_version`` (queue filter/counters)."""
    return head_column(QuestionVersion.review_status)


def is_version_conflict(error: IntegrityError) -> bool:
    """True if the error is a concurrent-version unique violation."""
    names = ("uq_question_versions_one_open", "uq_question_versions_number")
    diag = getattr(getattr(error, "orig", None), "diag", None)
    constraint = getattr(diag, "constraint_name", None)
    if constraint:
        return constraint in names
    return any(name in str(getattr(error, "orig", error)) for name in names)


# ---------------------------------------------------------------------------
# Writing helpers
# ---------------------------------------------------------------------------


def sync_head_status(question: QuestionReview) -> None:
    """Mirror the effective version's review status into the question row.

    Content is not mirrored any more (EXAMCRAFT-217), only the status fields
    that pool, dashboard and queue counters filter on (see module doc).
    """
    target = get_current_approved_version(question) or (
        question.versions[-1] if question.versions else None
    )
    if target is None:
        return
    question.review_status = (
        _REJECTED if target.review_status == _WITHDRAWN else target.review_status
    )
    question.reviewed_by = target.reviewed_by
    question.reviewed_at = target.reviewed_at


def _record(
    db: Session,
    question: QuestionReview,
    action: str,
    user: User,
    version: Optional[QuestionVersion] = None,
    old_status: Optional[str] = None,
    new_status: Optional[str] = None,
    changed_fields: Optional[dict[str, Any]] = None,
    reason: Optional[str] = None,
) -> ReviewHistory:
    entry = ReviewHistory(
        question_id=question.id,
        version_id=version.id if version is not None else None,
        action=action,
        old_status=old_status,
        new_status=new_status,
        changed_fields=changed_fields,
        changed_by=user.email,
        change_reason=reason,
    )
    db.add(entry)
    return entry


def _add_comment(
    db: Session,
    question: QuestionReview,
    version: QuestionVersion,
    user: User,
    text: str,
    comment_type: str,
) -> None:
    db.add(
        ReviewComment(
            question_id=question.id,
            version_id=version.id,
            comment_text=text,
            comment_type=comment_type,
            author=f"{user.first_name} {user.last_name}",
            author_role="reviewer",
        )
    )


def _require_reason(reason: Optional[str], locale: str) -> str:
    if reason is None or not reason.strip():
        raise api_error(400, "review_reason_required", locale)
    return reason.strip()


def _require_open(version: Optional[QuestionVersion], locale: str) -> QuestionVersion:
    if version is None:
        raise api_error(400, "review_version_not_open", locale)
    return version


# ---------------------------------------------------------------------------
# Transitions
# ---------------------------------------------------------------------------


def create_version(
    db: Session,
    question: QuestionReview,
    user: User,
    source: Optional[QuestionVersion] = None,
    updates: Optional[dict[str, Any]] = None,
    restored: bool = False,
    locale: str = DEFAULT_LOCALE,
) -> QuestionVersion:
    """Create the next ``pending`` version from ``source`` (default: the head).

    ``updates`` are applied on top of the copied content. 409 if a version is
    already open. ``restored=True`` records ``version_restored`` (with the
    source version number) instead of ``version_created``.
    """
    ensure_first_version(db, question)
    if get_open_version(question) is not None:
        raise api_error(409, "review_open_version_exists", locale)

    source = source or head_version(question)
    version = QuestionVersion(
        question_id=question.id,
        version_number=question.versions[-1].version_number + 1,
        created_by=user.id,
        review_status=_PENDING,
        **{field: getattr(source, field) for field in CONTENT_FIELDS},
    )
    changed: dict[str, Any] = {}
    for field, new in (updates or {}).items():
        old = getattr(version, field)
        if new is not None and new != old:
            changed[field] = {"old": old, "new": new}
            setattr(version, field, new)
    db.add(version)
    db.flush()
    db.refresh(question, ["versions"])

    if restored:
        _record(
            db,
            question,
            "version_restored",
            user,
            version,
            new_status=_PENDING,
            changed_fields={
                "restored_from_version": source.version_number,
                "new_version": version.version_number,
            },
        )
    else:
        _record(
            db,
            question,
            "version_created",
            user,
            version,
            new_status=_PENDING,
            changed_fields={"source_version": source.version_number, **changed},
        )
    sync_head_status(question)
    return version


def edit_open_version(
    db: Session,
    version: QuestionVersion,
    question: QuestionReview,
    user: User,
    updates: dict[str, Any],
) -> dict[str, Any]:
    """Edit the open version in place; returns the changed fields.

    ``in_review`` -> ``pending`` (``reviewed_by``/``reviewed_at`` cleared) when
    anybody but the reviewer edits it; the reviewer's own corrections keep the
    review running. The version must be open: other versions are never changed.
    """
    if version.review_status not in OPEN_VERSION_STATUSES:
        raise ValueError(f"version {version.id} is not open")
    changed: dict[str, Any] = {}
    for field, new in updates.items():
        old = getattr(version, field)
        if new is not None and new != old:
            changed[field] = {"old": old, "new": new}
            setattr(version, field, new)
    if not changed:
        return changed

    old_status = version.review_status
    _record(
        db,
        question,
        "edited",
        user,
        version,
        old_status=old_status,
        new_status=old_status,
        changed_fields=changed,
        reason="Version edited",
    )
    if old_status == _IN_REVIEW and user.id != version.reviewed_by:
        version.review_status = _PENDING
        version.reviewed_by = None
        version.reviewed_at = None
        _record(
            db,
            question,
            "status_changed",
            user,
            version,
            old_status=_IN_REVIEW,
            new_status=_PENDING,
            reason="Edited during review",
        )
    sync_head_status(question)
    return changed


def start_review(
    db: Session, question: QuestionReview, user: User, locale: str = DEFAULT_LOCALE
) -> QuestionVersion:
    ensure_first_version(db, question)
    version = _require_open(get_open_version(question), locale)
    if version.review_status != _PENDING:
        raise api_error(400, "review_invalid_status_for_review", locale)
    version.review_status = _IN_REVIEW
    version.reviewed_by = user.id
    version.reviewed_at = datetime.utcnow()
    _record(
        db,
        question,
        "status_changed",
        user,
        version,
        old_status=_PENDING,
        new_status=_IN_REVIEW,
        reason="Review started",
    )
    sync_head_status(question)
    return version


def _is_author_or_editor(
    db: Session,
    question: QuestionReview,
    version: QuestionVersion,
    user: User,
    _seen: Optional[set[int]] = None,
) -> bool:
    """Created or edited the version, or the version it is a pure copy of (four-eyes).

    Copies and restores without content change carry their origin in
    ``review_history`` (``source_version`` / ``restored_from_version``); the check
    follows that chain, so re-creating somebody's text as a new version does not
    make a different person its author. A version created with content changes
    stands on its own: its creator is its author.
    """
    seen = _seen if _seen is not None else set()
    if version.id in seen:
        return False
    seen.add(version.id)
    if version.created_by is not None and version.created_by == user.id:
        return True
    entries = (
        db.query(ReviewHistory)
        .filter(
            ReviewHistory.version_id == version.id,
            ReviewHistory.action.in_(("edited", "version_created", "version_restored")),
        )
        .all()
    )
    if any(e.action == "edited" and e.changed_by == user.email for e in entries):
        return True
    for entry in entries:
        fields = dict(entry.changed_fields or {})
        number = fields.pop("source_version", None) or fields.pop(
            "restored_from_version", None
        )
        fields.pop("new_version", None)
        if fields:
            continue  # content was changed on creation: the creator is the author
        source = next(
            (v for v in question.versions if v.version_number == number), None
        )
        if source is not None and _is_author_or_editor(
            db, question, source, user, seen
        ):
            return True
    return False


def approve(
    db: Session,
    question: QuestionReview,
    user: User,
    require_second_reviewer: bool,
    comment: Optional[str] = None,
    locale: str = DEFAULT_LOCALE,
    bulk: bool = False,
) -> QuestionVersion:
    ensure_first_version(db, question)
    version = _require_open(get_open_version(question), locale)
    # Four-eyes: author and content editors of the version (and of its source
    # version) are excluded; a reviewer who only started the review may approve.
    if require_second_reviewer and _is_author_or_editor(db, question, version, user):
        raise api_error(403, "review_four_eyes_principle", locale)

    old_status = version.review_status
    version.review_status = _APPROVED
    version.reviewed_by = user.id
    version.reviewed_at = datetime.utcnow()
    question.current_approved_version_id = version.id
    _record(
        db,
        question,
        "approved",
        user,
        version,
        old_status=old_status,
        new_status=_APPROVED,
        changed_fields={"bulk": True} if bulk else None,
        reason="Version approved",
    )
    if comment:
        _add_comment(db, question, version, user, comment, "approval_note")
    sync_head_status(question)
    return version


def reject(
    db: Session,
    question: QuestionReview,
    user: User,
    reason: Optional[str],
    locale: str = DEFAULT_LOCALE,
    bulk: bool = False,
) -> QuestionVersion:
    ensure_first_version(db, question)
    version = _require_open(get_open_version(question), locale)
    reason = _require_reason(reason, locale)

    old_status = version.review_status
    version.review_status = _REJECTED
    version.reviewed_by = user.id
    version.reviewed_at = datetime.utcnow()
    _record(
        db,
        question,
        "rejected",
        user,
        version,
        old_status=old_status,
        new_status=_REJECTED,
        changed_fields={"bulk": True} if bulk else None,
        reason="Version rejected",
    )
    _add_comment(db, question, version, user, reason, "issue")
    sync_head_status(question)
    return version


def withdraw(
    db: Session,
    question: QuestionReview,
    version_id: int,
    user: User,
    reason: Optional[str],
    locale: str = DEFAULT_LOCALE,
) -> QuestionVersion:
    ensure_first_version(db, question)
    version = get_version(question, version_id)
    if version is None:
        raise api_error(404, "review_version_not_found", locale)
    if version.review_status != _APPROVED:
        raise api_error(400, "review_invalid_status_for_withdraw", locale)
    reason = _require_reason(reason, locale)

    version.review_status = _WITHDRAWN
    if question.current_approved_version_id == version.id:
        # No fallback to an older approved version: the question leaves the pool.
        question.current_approved_version_id = None
    _record(
        db,
        question,
        "withdrawn",
        user,
        version,
        old_status=_APPROVED,
        new_status=_WITHDRAWN,
        reason="Version withdrawn",
    )
    _add_comment(db, question, version, user, reason, "issue")
    sync_head_status(question)
    return version


def restore_version(
    db: Session,
    question: QuestionReview,
    version_id: int,
    user: User,
    locale: str = DEFAULT_LOCALE,
) -> QuestionVersion:
    """New ``pending`` version with the content of any version of the question."""
    ensure_first_version(db, question)
    source = get_version(question, version_id)
    if source is None:
        raise api_error(404, "review_version_not_found", locale)
    if question.archived_at is not None:
        raise api_error(409, "review_question_archived_locked", locale)
    return create_version(
        db, question, user, source=source, restored=True, locale=locale
    )


def record_metadata_change(
    db: Session,
    question: QuestionReview,
    user: User,
    changed_fields: dict[str, Any],
    action: str = "metadata_changed",
    reason: Optional[str] = None,
) -> None:
    """History entry for head metadata (no version, no new version)."""
    head = head_version(question)
    _record(
        db,
        question,
        action,
        user,
        version=None,
        old_status=head.review_status if head else question.review_status,
        new_status=head.review_status if head else question.review_status,
        changed_fields=changed_fields or None,
        reason=reason,
    )
