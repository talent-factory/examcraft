"""Tags API for ExamCraft AI."""

import logging
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import get_db
from errors import api_error
from models.auth import User
from models.document import Document, DocumentVisibility
from models.question_review import QuestionReview
from models.tag import (
    DocumentPersonalTag,
    DocumentTag,
    QuestionTag,
    Tag,
    TagKind,
)
from models.tag_merge_log import TagMergeLog
from services.translation_service import DEFAULT_LOCALE, get_request_locale
from utils.auth_utils import get_current_active_user, require_permission
from utils.document_visibility import filter_documents_for_user
from utils.question_query import live_tag_counts
from utils.resource_visibility import (
    counted_link_condition,
    shared_tag_condition,
    visible_tag_condition,
)

logger = logging.getLogger(__name__)

# Scopes this API can create. Personal tags are created via the documents API.
TagScope = Literal["global", "institution"]
# TF-397: tag namespace. 'content' tags classify questions/documents, 'prompt'
# tags classify prompt templates. Default stays 'content' everywhere so
# existing question/document tagging is unaffected. ``TagKind`` is imported
# from models.tag (single source of truth) so the literal isn't redeclared here.

router = APIRouter(prefix="/api/v1/tags", tags=["Tags"])

# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class TagOut(BaseModel):
    id: int
    name: str
    institution_id: Optional[int] = None
    scope: Literal["global", "institution", "user"]
    kind: TagKind = "content"
    usage_count: int
    # Only GET /tags fills this in.
    document_count: Optional[int] = None
    is_archived: bool
    is_own: bool = False

    model_config = {"from_attributes": True}


class TagCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=50)
    scope: TagScope = "institution"
    kind: TagKind = "content"


class TagRename(BaseModel):
    name: str = Field(..., min_length=1, max_length=50)


class MergeRequest(BaseModel):
    source_ids: List[int] = Field(..., min_length=1)
    target_id: int


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _get_tag_for_write(
    tag_id: int, current_user: User, db: Session, locale: str = DEFAULT_LOCALE
) -> Tag:
    """Return a visible tag the user may change.

    A tag the user cannot see is answered like a missing one (404). 403 is
    reserved for tags that are visible, but not editable for this user.

    ``locale`` is passed in rather than resolved here: this helper has no
    Request of its own, and every caller already resolved one (TF-773).
    """
    tag = (
        db.query(Tag)
        .filter(Tag.id == tag_id, visible_tag_condition(current_user))
        .first()
    )
    if not tag:
        raise api_error(404, "tags_not_found", locale)
    if tag.scope == "global" and not current_user.is_superuser:
        # TF-397: a prompt-kind global tag may be managed by its creator,
        # mirroring the relaxed create rule (prompt editors don't need
        # superuser for their own prompt tags). Content global tags unchanged.
        if not (tag.kind == "prompt" and tag.created_by == current_user.id):
            raise api_error(403, "tags_global_edit_superuser_only", locale)
    return tag


def _document_counts(
    db: Session,
    tag_ids: List[int],
    owner: Optional[User] = None,
    institution_id: Optional[int] = None,
) -> dict[int, int]:
    """Number of documents per tag; tags without documents are missing.

    Args:
        owner: count personal tags only on documents that this person can see.
            They could not remove the others, so those must not block deleting.
        institution_id: count documents of this institution only
    """
    counts: dict[int, int] = {}
    for link in (DocumentTag, DocumentPersonalTag):
        query = (
            db.query(link.tag_id, func.count(link.document_id))
            .join(Tag, Tag.id == link.tag_id)
            .join(Document, Document.id == link.document_id)
            .filter(
                link.tag_id.in_(tag_ids),
                counted_link_condition(Document.institution_id),
            )
        )
        if owner is not None:
            visible = filter_documents_for_user(
                db.query(Document.id), owner, db, allow_bypass=False
            )
            query = query.filter(
                or_(Tag.scope != "user", link.document_id.in_(visible))
            )
        if institution_id is not None:
            query = query.filter(Document.institution_id == institution_id)
        for tag_id, number in query.group_by(link.tag_id):
            counts[tag_id] = counts.get(tag_id, 0) + number
    return counts


def _move_links(db: Session, link, content, key: str, source: Tag, target: Tag) -> int:
    """Move the links in ``link`` from ``source`` to ``target``.

    Links stay at the source where the target would not be allowed: an
    institution tag belongs on content of its own institution only, and on
    documents only if they are shared with the institution.

    Args:
        key: name of the column in ``link`` that points to ``content``

    Returns:
        Number of links the target did not have before
    """
    key_column = getattr(link, key)
    query = (
        db.query(key_column)
        .join(content, content.id == key_column)
        .filter(link.tag_id == source.id)
    )
    if target.scope == "institution":
        same_institution = content.institution_id == target.institution_id
        if source.scope == "institution":
            same_institution = or_(same_institution, content.institution_id.is_(None))
        query = query.filter(same_institution)
        if content is Document:
            query = query.filter(Document.visibility == DocumentVisibility.INSTITUTION)
    ids = {row[0] for row in query}
    present = {
        row[0]
        for row in db.query(key_column).filter(
            link.tag_id == target.id, key_column.in_(ids)
        )
    }
    for content_id in sorted(ids - present):
        db.add(link(**{key: content_id, "tag_id": target.id}))
    db.query(link).filter(link.tag_id == source.id, key_column.in_(ids)).delete(
        synchronize_session=False
    )
    db.flush()
    return len(ids - present)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("", response_model=List[TagOut])
async def list_tags(
    include_archived: bool = Query(False),
    kind: TagKind = Query("content"),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
) -> List[TagOut]:
    """All visible tags (own institution + global), sorted alphabetically.

    TF-397: by default only 'content' tags are returned, so question/document
    tagging and the tag management list stay unchanged. `kind=prompt` returns
    the prompt template tags for the prompt editor.
    """
    q = db.query(Tag).filter(
        shared_tag_condition(current_user.institution_id), Tag.kind == kind
    )
    if not include_archived:
        q = q.filter(Tag.is_archived == False)  # noqa: E712
    tags = q.order_by(func.lower(Tag.name)).all()

    # Compute the counts live from the links (more reliable than a denormalized counter)
    tag_ids = [t.id for t in tags]
    questions = live_tag_counts(db, tag_ids)
    # Superusers manage the global tags and need the number that blocks deleting.
    # Everyone else must not see how much other institutions use them.
    documents = _document_counts(
        db,
        tag_ids,
        institution_id=None
        if current_user.is_superuser
        else current_user.institution_id,
    )

    return [
        TagOut(
            id=tag.id,
            name=tag.name,
            scope=tag.scope,
            kind=tag.kind,
            institution_id=tag.institution_id,
            is_archived=tag.is_archived,
            usage_count=questions.get(tag.id, 0),
            document_count=documents.get(tag.id, 0),
            is_own=tag.created_by == current_user.id,
        )
        for tag in tags
    ]


@router.post("", response_model=TagOut, status_code=200)
async def create_tag(
    request: Request,
    body: TagCreate,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
) -> Tag:
    """Create a tag or return an existing one (case-insensitive, case-preserving).

    RBAC (TF-397):
    - kind='content': requires 'create_questions'; global content tags require
      superuser (unchanged from TF-372).
    - kind='prompt': requires 'prompt:create' (prompt management). This makes
      inline creation of global prompt tags possible without superuser —
      prompts are effectively global (no institution_id), so the superuser
      rule would otherwise be a blocker for regular prompt editors.
    """
    locale = get_request_locale(request, current_user)
    if body.kind == "prompt":
        if not current_user.has_permission("prompt:create"):
            raise api_error(403, "tags_prompt_create_permission_required", locale)
    else:
        if not current_user.has_permission("create_questions"):
            raise api_error(403, "tags_create_questions_permission_required", locale)
        if body.scope == "global" and not current_user.is_superuser:
            raise api_error(403, "tags_global_create_superuser_only", locale)

    name = body.name.strip()
    name_lower = name.lower()
    institution_id = None if body.scope == "global" else current_user.institution_id

    q = db.query(Tag).filter(
        func.lower(Tag.name) == name_lower,
        Tag.scope == body.scope,
        Tag.kind == body.kind,
    )
    if body.scope == "institution":
        q = q.filter(Tag.institution_id == institution_id)
    existing = q.first()
    if existing:
        return existing

    tag = Tag(
        name=name,
        scope=body.scope,
        kind=body.kind,
        institution_id=institution_id,
        created_by=current_user.id,
    )
    db.add(tag)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise api_error(409, "tags_name_exists", locale)
    db.refresh(tag)
    logger.info(
        "Tag %r (scope=%s, kind=%s) created by user_id=%s",
        tag.name,
        tag.scope,
        tag.kind,
        current_user.id,
    )
    return tag


@router.patch("/{tag_id}", response_model=TagOut)
async def rename_tag(
    request: Request,
    tag_id: int,
    body: TagRename,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
) -> Tag:
    """Rename a tag. Admin may rename all tags; others only their own."""
    locale = get_request_locale(request, current_user)
    tag = _get_tag_for_write(tag_id, current_user, db, locale)

    is_admin = current_user.has_permission("manage_settings")
    if not is_admin and tag.created_by != current_user.id:
        raise api_error(403, "tags_access_denied", locale)

    new_name = body.name.strip()
    new_name_lower = new_name.lower()

    # TF-397: uniqueness is per (scope, kind, lower(name)), so the duplicate
    # pre-check must also scope by kind — otherwise renaming a 'prompt' tag to a
    # name only held by a 'content' tag (or vice versa) raises a false 409.
    duplicates = db.query(Tag).filter(
        func.lower(Tag.name) == new_name_lower,
        Tag.id != tag_id,
        Tag.scope == tag.scope,
        Tag.institution_id == tag.institution_id,
        Tag.kind == tag.kind,
    )
    if tag.scope == "user":
        # Personal tag names are unique per owner (ux_tags_user_name).
        duplicates = duplicates.filter(Tag.created_by == tag.created_by)
    if duplicates.first():
        raise api_error(409, "tags_name_exists_on_rename", locale)

    tag.name = new_name
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise api_error(409, "tags_name_exists", locale)
    db.refresh(tag)
    return tag


@router.post("/{tag_id}/archive", response_model=TagOut)
async def archive_tag(
    request: Request,
    tag_id: int,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
) -> Tag:
    """Archive a tag. Admin may archive all tags; others only their own."""
    locale = get_request_locale(request, current_user)
    tag = _get_tag_for_write(tag_id, current_user, db, locale)

    is_admin = current_user.has_permission("manage_settings")
    if not is_admin and tag.created_by != current_user.id:
        raise api_error(403, "tags_access_denied", locale)

    tag.is_archived = True
    db.commit()
    db.refresh(tag)
    logger.info("Tag %r archiviert von user_id=%s", tag.name, current_user.id)
    return tag


@router.post("/{tag_id}/unarchive", response_model=TagOut)
async def unarchive_tag(
    request: Request,
    tag_id: int,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
) -> Tag:
    """Restore an archived tag. Admin may restore all tags; others only their own."""
    locale = get_request_locale(request, current_user)
    tag = _get_tag_for_write(tag_id, current_user, db, locale)

    is_admin = current_user.has_permission("manage_settings")
    if not is_admin and tag.created_by != current_user.id:
        raise api_error(403, "tags_access_denied", locale)

    tag.is_archived = False
    db.commit()
    db.refresh(tag)
    logger.info("Tag %r wiederhergestellt von user_id=%s", tag.name, current_user.id)
    return tag


@router.delete("/{tag_id}", status_code=204)
async def delete_tag(
    request: Request,
    tag_id: int,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
) -> None:
    """Permanently delete a tag. Only archived tags without any assignment to
    questions or documents.
    Admin may delete all such tags; others only their own.
    """
    locale = get_request_locale(request, current_user)
    tag = _get_tag_for_write(tag_id, current_user, db, locale)

    # TF-397: prompt-kind tags are linked to Prompts via the premium `prompt_tags`
    # table, which this core endpoint cannot inspect. Permanent deletion would
    # cascade and silently strip the tag from active prompts — block it here and
    # let prompt-tag cleanup happen through the prompt-management surface.
    if tag.kind == "prompt":
        raise api_error(422, "tags_prompt_delete_not_allowed", locale)

    is_admin = current_user.has_permission("manage_settings")
    if not is_admin and tag.created_by != current_user.id:
        raise api_error(403, "tags_access_denied", locale)
    if not tag.is_archived:
        raise api_error(422, "tags_delete_archived_only", locale)

    # The foreign keys cascade, so deleting would silently drop these links.
    if live_tag_counts(db, [tag_id]) or _document_counts(
        db, [tag_id], owner=current_user
    ):
        raise api_error(422, "tags_still_in_use", locale)

    db.delete(tag)
    db.commit()
    logger.info(
        "Tag %r (id=%s) gelöscht von user_id=%s", tag.name, tag_id, current_user.id
    )


@router.post("/merge", response_model=List[TagOut])
async def merge_tags(
    request: Request,
    body: MergeRequest,
    current_user: User = Depends(require_permission("manage_settings")),
    db: Session = Depends(get_db),
) -> List[Tag]:
    """Merge multiple source tags into one target tag.

    - Source tags are archived, except a global tag that content of others still
      uses: an archived tag would block saving there
    - Question and document assignments are migrated to the target tag, except
      where the target is not allowed (see ``_move_links``)
    - A TagMergeLog entry is created per source tag
    - Shared tags only: personal ones are answered like missing ones (GET /tags
      omits them too)
    """
    locale = get_request_locale(request, current_user)
    if body.target_id in body.source_ids:
        raise api_error(422, "tags_merge_target_in_sources", locale)

    target = _get_tag_for_write(body.target_id, current_user, db, locale)

    # Pre-validate all sources before any mutation — failure mid-merge would
    # otherwise leave the merge log half-written and partial reassignments
    # committed via the rollback boundary that's only at the endpoint level.
    sources = [
        _get_tag_for_write(sid, current_user, db, locale) for sid in body.source_ids
    ]

    if any(t.scope == "user" for t in (target, *sources)):
        raise api_error(404, "tags_not_found", locale)

    # TF-397: this endpoint only reassigns question and document links — it has no
    # knowledge of the premium prompt_tags join. Merging a 'prompt'-kind tag would archive
    # the source while its prompt links dangle at an archived tag, and would let
    # prompt/content namespaces bleed into each other. Block it (mirrors the
    # prompt-kind guard in delete_tag); prompt-tag housekeeping happens in the
    # Prompt-Editor surface.
    involved_kinds = {t.kind for t in (target, *sources)}
    if "prompt" in involved_kinds:
        raise api_error(422, "tags_prompt_merge_not_allowed", locale)

    documents_migrated = 0
    for source in sources:
        questions_migrated = _move_links(
            db, QuestionTag, QuestionReview, "question_id", source, target
        )
        documents_migrated += _move_links(
            db, DocumentTag, Document, "document_id", source, target
        )

        source.is_archived = source.scope != "global" or not (
            live_tag_counts(db, [source.id]) or _document_counts(db, [source.id])
        )

        db.add(
            TagMergeLog(
                source_tag_id=source.id,
                target_tag_id=body.target_id,
                merged_by=current_user.id,
                questions_migrated=questions_migrated,
            )
        )

    db.commit()
    db.refresh(target)
    logger.info(
        "Tags %s in Tag %r gemergt (%s Dokumente) von user_id=%s",
        body.source_ids,
        target.name,
        documents_migrated,
        current_user.id,
    )
    return [target]
