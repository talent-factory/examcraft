"""SuperAdmin user-institution transfer service (TF-352).

Moves a user to a different institution and, optionally, also transfers
the user's artifacts (documents, exams, question-reviews, tags) so they
remain visible under the new institution scope.

Out of scope: Students, StudentClasses, Submissions — these belong to
the institution organizationally, not to the individual user/lecturer.
Global tags (institution_id IS NULL) stay unchanged.

Org-unit memberships (UserOrgUnit) are always cleared, unconditionally
(TF-602 review fix): OrgUnits are themselves institution-scoped, so a
membership pointing at a source-institution OrgUnit has no equivalent in
the target institution and can never be legitimately "kept". Leaving it
in place is actively harmful, not just stale — it leaks the source
institution's org-unit names to the target institution's admins
(_build_org_unit_responses has no institution filter) and renders an
unremovable "Entfernen" row in the admin UI (the org-unit lookup behind
DELETE /org-units/{id}/members/{user_id} is scoped to the *admin's*
institution, so a foreign-institution membership 404s forever). Unlike
documents/exams/questions/tags there is no flag for this — it is not a
choice the admin makes per transfer.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sqlalchemy import func, or_

from models.auth import Institution, User
from models.document import Document
from models.exam import Exam
from models.org_unit import UserOrgUnit
from models.question_review import QuestionReview
from models.student import Student, StudentClass
from models.submission import Attempt
from models.tag import DocumentTag, QuestionTag, Tag
from services.audit_service import AuditService

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def _repoint_tag_links(
    db: "Session",
    link_model: type,
    other_column_name: str,
    old_tag_id: int,
    new_tag_id: int,
    only: list[int] | None = None,
) -> None:
    """Move a tag's link rows (QuestionTag / DocumentTag) from one tag to another.

    Used when merging a duplicate institution tag into an existing one (TF-369).
    Each link's composite PK is ``(<other_column>, tag_id)``. For every link
    currently pointing at ``old_tag_id`` we either re-point it to ``new_tag_id``
    or — if the target already carries that exact link — drop it, so we never
    violate the composite primary key.

    With ``only`` just the links of these questions or documents are moved.
    """
    other_column = getattr(link_model, other_column_name)
    existing_targets = {
        row[0]
        for row in db.query(other_column).filter(link_model.tag_id == new_tag_id).all()
    }
    query = db.query(link_model).filter(link_model.tag_id == old_tag_id)
    if only is not None:
        query = query.filter(other_column.in_(only))
    links = query.all()
    for link in links:
        other_value = getattr(link, other_column_name)
        # Delete the old link first; recreate under the new tag only if the
        # target doesn't already have it. Delete+insert (instead of mutating the
        # PK column in place) keeps the unit-of-work ordering unambiguous.
        db.delete(link)
        if other_value not in existing_targets:
            db.add(link_model(**{other_column_name: other_value, "tag_id": new_tag_id}))
            existing_targets.add(other_value)
    db.flush()


_TAG_LINKS = (
    (QuestionTag, "question_id", QuestionReview),
    (DocumentTag, "document_id", Document),
)


def _is_used_in(db: "Session", tag_id: int, institution_id: int) -> bool:
    """Whether a question or document of the institution carries the tag."""
    return any(
        db.query(link.tag_id)
        .join(content, content.id == getattr(link, key))
        .filter(link.tag_id == tag_id, content.institution_id == institution_id)
        .first()
        is not None
        for link, key, content in _TAG_LINKS
    )


def _transfer_tags_with_dedup(
    db: "Session",
    user_id: int,
    source_institution_id: int,
    target_institution_id: int,
    question_ids: list[int],
    document_ids: list[int],
) -> int:
    """Move the user's institution-scoped tags to the target, deduplicating.

    Institution-scoped tags have no uniqueness constraint (unlike ``scope='user'``
    tags, which carry the ``ux_tags_user_name`` partial unique index). A blind
    bulk ``UPDATE`` of ``institution_id`` could therefore create duplicate
    ``(name, target_institution_id)`` institution tags (TF-369).

    Instead, for each source tag we look for an existing institution tag with the
    same case-insensitive name already in the target institution:

    * **No collision** → move the tag (set ``institution_id = target``).
    * **Collision** → re-point the source tag's Question/Document links onto the
      existing target tag and delete the now-redundant source tag.
    * **Still used by content that stays in the source institution, or created
      by somebody else** → the tag stays there, because people only see tags of
      their own institution (EXAMCRAFT-425). The target gets a tag of the same
      name (existing or new) and only the links of the moved content go to it.

    Prompt tags stay as well: prompts are not transferred.

    Call this after documents and questions were moved.

    Args:
        question_ids: the moved questions
        document_ids: the moved documents

    Returns the number of the user's own tags handled (moved + merged),
    preserving the pre-existing ``stats.tags`` semantics.
    """
    moved = {QuestionTag: question_ids, DocumentTag: document_ids}
    source_tags = (
        db.query(Tag)
        .filter(
            or_(
                Tag.created_by == user_id,
                *(
                    Tag.id.in_(
                        db.query(link.tag_id).filter(
                            getattr(link, key).in_(moved[link])
                        )
                    )
                    for link, key, _ in _TAG_LINKS
                ),
            ),
            Tag.kind == "content",
            Tag.institution_id == source_institution_id,
            Tag.institution_id.isnot(None),
        )
        .all()
    )

    db.flush()  # no autoflush: _is_used_in must see the moved documents
    handled = 0
    for tag in source_tags:
        existing = (
            db.query(Tag)
            .filter(
                Tag.institution_id == target_institution_id,
                Tag.kind == tag.kind,
                func.lower(Tag.name) == tag.name.lower(),
                Tag.id != tag.id,
            )
            .first()
        )
        is_own = tag.created_by == user_id
        if not is_own or _is_used_in(db, tag.id, source_institution_id):
            if existing is None:
                existing = Tag(
                    name=tag.name,
                    scope=tag.scope,
                    kind=tag.kind,
                    institution_id=target_institution_id,
                    created_by=user_id,
                    is_archived=tag.is_archived,
                )
                db.add(existing)
                db.flush()
            for link, key, _ in _TAG_LINKS:
                _repoint_tag_links(
                    db,
                    link,
                    key,
                    tag.id,
                    existing.id,
                    only=moved[link],
                )
        elif existing is None:
            # No name collision in the target — a plain move is safe.
            tag.institution_id = target_institution_id
        else:
            # Reuse the target's tag: re-point links, then drop the duplicate.
            _repoint_tag_links(db, QuestionTag, "question_id", tag.id, existing.id)
            _repoint_tag_links(db, DocumentTag, "document_id", tag.id, existing.id)
            db.delete(tag)
        handled += is_own

    db.flush()
    return handled


@dataclass(frozen=True)
class TransferFlags:
    """Per-artifact-type opt-in flags for institution transfer."""

    documents: bool
    exams: bool
    questions: bool
    tags: bool


@dataclass(frozen=True)
class PreviewCounts:
    """Counts returned by preview_transfer() for UI display."""

    documents: int
    exams: int
    questions: int
    tags: int


@dataclass(frozen=True)
class ExcludedCounts:
    """Informational counts of artifacts that stay with the source institution."""

    students: int
    classes: int
    submissions: int


@dataclass(frozen=True)
class TransferPreview:
    transferable: PreviewCounts
    excluded: ExcludedCounts
    # Org-unit memberships that will be cleared (not moved, not excluded —
    # they have no equivalent in the target institution). Separate from
    # `excluded` because that bucket means "stays untouched"; this one means
    # "will be removed". See module docstring (TF-602).
    org_unit_memberships: int
    source_institution_id: int
    source_institution_name: str
    target_institution_id: int
    target_institution_name: str


@dataclass(frozen=True)
class TransferStats:
    """Actual counts after a transfer, plus document_ids for Celery dispatch."""

    documents: int
    exams: int
    questions: int
    tags: int
    org_unit_memberships_cleared: int
    document_ids: list[int]
    # EXAMCRAFT-16: moved questions, their index entries carry the old tenant
    question_ids: list[int] = field(default_factory=list)


class TransferError(Exception):
    """Raised when transfer pre-conditions fail. Endpoint translates to HTTP."""

    def __init__(self, code: str, http_status: int = 400):
        super().__init__(code)
        self.code = code
        self.http_status = http_status


def preview_transfer(
    db: "Session",
    user_id: int,
    target_institution_id: int,
) -> TransferPreview:
    """Compute counts that *would* be transferred if the user moved to target.

    Returns counts of:
      - Transferable artifacts (filtered by user ownership AND source institution)
      - Excluded artifacts (informational: students/classes/submissions stay)

    Raises TransferError if the user doesn't exist, the target institution
    doesn't exist, or source == target.
    """
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise TransferError("admin_user_not_found", http_status=404)

    target = (
        db.query(Institution).filter(Institution.id == target_institution_id).first()
    )
    if target is None:
        raise TransferError("admin_institution_not_found", http_status=404)

    if user.institution_id == target_institution_id:
        raise TransferError("admin_transfer_same_institution", http_status=400)

    source = db.query(Institution).filter(Institution.id == user.institution_id).first()
    source_name = source.name if source else ""

    source_iid = user.institution_id

    docs = (
        db.query(func.count(Document.id))
        .filter(Document.user_id == user_id, Document.institution_id == source_iid)
        .scalar()
    )
    exams = (
        db.query(func.count(Exam.id))
        .filter(Exam.created_by == user_id, Exam.institution_id == source_iid)
        .scalar()
    )
    questions = (
        db.query(func.count(QuestionReview.id))
        .filter(
            QuestionReview.created_by == user_id,
            QuestionReview.institution_id == source_iid,
        )
        .scalar()
    )
    tags = (
        db.query(func.count(Tag.id))
        .filter(
            Tag.created_by == user_id,
            Tag.institution_id == source_iid,
            Tag.kind == "content",
            Tag.institution_id.isnot(None),
        )
        .scalar()
    )

    students = (
        db.query(func.count(Student.id))
        .filter(Student.institution_id == source_iid)
        .scalar()
    )
    classes = (
        db.query(func.count(StudentClass.id))
        .filter(StudentClass.institution_id == source_iid)
        .scalar()
    )
    submissions = (
        db.query(func.count(Attempt.id))
        .filter(Attempt.institution_id == source_iid)
        .scalar()
    )
    org_unit_memberships = (
        db.query(func.count(UserOrgUnit.org_unit_id))
        .filter(UserOrgUnit.user_id == user_id)
        .scalar()
    )

    return TransferPreview(
        transferable=PreviewCounts(
            documents=int(docs or 0),
            exams=int(exams or 0),
            questions=int(questions or 0),
            tags=int(tags or 0),
        ),
        excluded=ExcludedCounts(
            students=int(students or 0),
            classes=int(classes or 0),
            submissions=int(submissions or 0),
        ),
        org_unit_memberships=int(org_unit_memberships or 0),
        source_institution_id=source_iid,
        source_institution_name=source_name,
        target_institution_id=target_institution_id,
        target_institution_name=target.name,
    )


def transfer_user(
    db: "Session",
    user_id: int,
    target_institution_id: int,
    flags: TransferFlags,
    actor: User,
) -> TransferStats:
    """Move user (and optionally their artifacts) to target institution.

    Runs all updates inside a single transaction. The AuditService.log_action
    call commits the transaction (it calls db.commit() internally), so all
    staged ORM changes — user, documents, exams, questions, tags — are
    committed atomically with the audit log row.

    Pre-conditions are validated here so the service stays callable from
    non-HTTP contexts (CLI, future admin scripts). Endpoints translate
    TransferError → HTTPException.

    On exception inside the transaction, db.rollback() is called before
    re-raising so the session is left in a clean state.
    """
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise TransferError("admin_user_not_found", http_status=404)

    if user.id == actor.id:
        raise TransferError("admin_transfer_self_forbidden", http_status=400)

    target = (
        db.query(Institution).filter(Institution.id == target_institution_id).first()
    )
    if target is None:
        raise TransferError("admin_institution_not_found", http_status=404)

    if user.institution_id == target_institution_id:
        raise TransferError("admin_transfer_same_institution", http_status=400)

    old_iid = user.institution_id
    document_ids: list[int] = []

    try:
        user.institution_id = target_institution_id

        # 2. Documents — collect as objects to set pending_reindex and capture ids
        docs_moved = 0
        if flags.documents:
            rows = (
                db.query(Document)
                .filter(
                    Document.user_id == user_id,
                    Document.institution_id == old_iid,
                )
                .all()
            )
            document_ids = [d.id for d in rows]
            for d in rows:
                d.institution_id = target_institution_id
                d.pending_reindex = True
            docs_moved = len(rows)

        exams_moved = 0
        if flags.exams:
            exams_moved = (
                db.query(Exam)
                .filter(
                    Exam.created_by == user_id,
                    Exam.institution_id == old_iid,
                )
                .update(
                    {"institution_id": target_institution_id},
                    synchronize_session=False,
                )
            )

        questions_moved = 0
        question_ids: list[int] = []
        if flags.questions:
            question_ids = [
                row[0]
                for row in db.query(QuestionReview.id).filter(
                    QuestionReview.created_by == user_id,
                    QuestionReview.institution_id == old_iid,
                )
            ]
            questions_moved = (
                db.query(QuestionReview)
                .filter(
                    QuestionReview.created_by == user_id,
                    QuestionReview.institution_id == old_iid,
                )
                .update(
                    {"institution_id": target_institution_id},
                    synchronize_session=False,
                )
            )

        # 5. Tags — skip global (institution_id IS NULL); dedup against the
        # target institution so the transfer can't create duplicate
        # (name, target_institution_id) institution tags (TF-369).
        tags_moved = 0
        if flags.tags:
            tags_moved = _transfer_tags_with_dedup(
                db,
                user_id,
                old_iid,
                target_institution_id,
                question_ids,
                document_ids,
            )

        # Org-unit memberships — always cleared, unconditionally (no flag,
        # unlike documents/exams/questions/tags above). See module
        # docstring: OrgUnits are institution-scoped and the target
        # institution's hierarchy has no equivalent to map a source-side
        # membership onto (TF-602 review fix).
        org_units_cleared = (
            db.query(UserOrgUnit)
            .filter(UserOrgUnit.user_id == user_id)
            .delete(synchronize_session=False)
        )

        # 6. Audit log — AuditService.log_action runs db.commit() internally as
        # its final step. It catches its own internal exceptions, rolls back,
        # and returns None on failure. We MUST detect that None and surface
        # it as a 500 — otherwise the caller sees a "success" response while
        # the database is rolled back to pre-transfer state. The
        # additional_data schema below is consumed by the audit-log UI /
        # exports (operation=institution_transfer is the discriminator).
        audit_log = AuditService.log_action(
            db=db,
            action=AuditService.ACTION_UPDATE_USER,
            status=AuditService.STATUS_SUCCESS,
            user_id=actor.id,
            resource_type=AuditService.RESOURCE_USER,
            resource_id=str(user_id),
            additional_data={
                "operation": "institution_transfer",
                "old_institution_id": old_iid,
                "new_institution_id": target_institution_id,
                "counts": {
                    "documents": docs_moved,
                    "exams": exams_moved,
                    "questions": questions_moved,
                    "tags": tags_moved,
                    "org_unit_memberships_cleared": org_units_cleared,
                },
            },
        )
        if audit_log is None:
            # AuditService already rolled back. Don't pretend success.
            raise TransferError("admin_transfer_audit_failed", http_status=500)

    except TransferError:
        # Pre-condition errors: nothing was staged, just re-raise cleanly.
        raise
    except Exception:
        db.rollback()
        raise

    logger.info(
        "Institution transfer: user_id=%d %d -> %d by actor=%d "
        "(docs=%d exams=%d questions=%d tags=%d org_unit_memberships_cleared=%d)",
        user_id,
        old_iid,
        target_institution_id,
        actor.id,
        docs_moved,
        exams_moved,
        questions_moved,
        tags_moved,
        org_units_cleared,
    )

    return TransferStats(
        documents=docs_moved,
        exams=exams_moved,
        questions=questions_moved,
        tags=tags_moved,
        org_unit_memberships_cleared=org_units_cleared,
        document_ids=document_ids,
        question_ids=question_ids,
    )
