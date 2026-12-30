"""Shared visibility rules: read-all bypass registry (TF-639) and tags.

Design: docs/adr/0004-institution-admin-read-all-bypass-convention.md

Each of the six in-scope resources (documents, prompts, questions, exams,
competencies, portfolio_templates) gets its own ``<resource>:read_all``
permission string, registered in ``utils.permissions.KNOWN_PERMISSIONS`` so
it is assignable to custom roles via the existing Role-Permissions-Editor GUI
(TF-603) without any further wiring — any string present in
``KNOWN_PERMISSIONS`` is automatically listed and assignable there.
``portfolio_templates:read_all`` (TF-914) is, unlike the first five, opt-in
only (``utils.permissions.OPT_IN_ONLY_PERMISSIONS``) rather than seeded to
the default Admin role — the base ``portfolio_templates:read``/``:manage``
permissions are themselves opt-in (Portfolio-Assessment is a pilot feature,
TF-906), so auto-seeding the bypass would grant an institution admin a
permission whose prerequisite they don't have by default.

For these resources the module is deliberately thin: it does *not* build a
query filter or a generic visibility abstraction. The actual filter shape
(which visibility enum, which team/org-unit column) differs per resource and
is decided in that resource's own ticket, following the
``utils/document_visibility.py`` pattern. Each resource's filter module calls
``has_read_all_bypass()`` from within its own filter/visibility check instead
of hardcoding the permission string, so the naming convention lives in exactly
one place.

Read-only bypass, never edit/delete (decided in TF-638). ``is_superuser``
needs no separate check here — ``User.has_permission()`` already
short-circuits to ``True`` for superusers before it ever looks at the
permission string.

Tags are the exception (EXAMCRAFT-425): several routers and a Celery task read
the same ``tags`` table, so the rule for which tags a person can see lives here
as SQL conditions. Tags have no read-all bypass, also not for superusers. A
request that names a tag which is not visible must be answered exactly like one
for a tag that does not exist. The same holds for tags already linked to a
question, document or prompt: links to tags that are not visible are left out of
responses and filters, and kept when the content is saved.
"""

from types import MappingProxyType
from typing import Any, Iterable, Mapping, Optional

from sqlalchemy import ColumnElement, and_, or_

from models.auth import User
from models.tag import Tag

RESOURCE_READ_ALL_PERMISSIONS: Mapping[str, str] = MappingProxyType(
    {
        "documents": "documents:read_all",
        "prompts": "prompt:read_all",
        "questions": "questions:read_all",
        "exams": "exams:read_all",
        "competencies": "competencies:read_all",
        "portfolio_templates": "portfolio_templates:read_all",
        # EXAMCRAFT-61: admin read access to every portfolio assessment of the
        # institution (read-only, opt-in like portfolio_templates:read_all).
        "portfolio_assessments": "portfolio_assessments:read_all",
    }
)


def has_read_all_bypass(user: User, resource: str) -> bool:
    """True if ``user`` may read every ``resource`` row institution-wide.

    ``resource`` must be a key of ``RESOURCE_READ_ALL_PERMISSIONS``
    (``"documents"``, ``"prompts"``, ``"questions"``, ``"exams"``,
    ``"competencies"``, ``"portfolio_templates"``) — an unknown key raises
    ``KeyError`` rather than silently returning ``False``, so a typo'd
    resource name fails loudly instead of quietly denying the bypass.
    """
    permission = RESOURCE_READ_ALL_PERMISSIONS[resource]
    return user.has_permission(permission)


def shared_tag_condition(institution_id: Optional[int]) -> ColumnElement[bool]:
    """Tags shared within the institution, plus the global ones.

    The only tags allowed on content that other people see, such as questions.
    Takes the ID instead of a ``User`` because Celery tasks have no user object.
    """
    if institution_id is None:
        return Tag.scope == "global"
    return or_(
        and_(Tag.scope == "institution", Tag.institution_id == institution_id),
        Tag.scope == "global",
    )


def own_personal_tag_condition(user: User) -> ColumnElement[bool]:
    """Personal tags (``scope='user'``) that belong to ``user``."""
    return and_(Tag.scope == "user", Tag.created_by == user.id)


def visible_tag_condition(user: User) -> ColumnElement[bool]:
    """Every tag ``user`` can see: shared ones and the own personal ones.

    Lists the allowed scopes, so a tag with any other scope stays invisible.
    Archived tags and both kinds are included; callers narrow that down.
    """
    return or_(
        shared_tag_condition(user.institution_id), own_personal_tag_condition(user)
    )


def linked_tag_condition(
    user: User, content_institution_id: Any
) -> ColumnElement[bool]:
    """Which tags linked to a question, document or prompt ``user`` can see.

    Superusers also work on content of other institutions. There they see the
    tags of that institution, but only on its own content.

    Args:
        content_institution_id: institution of the content, as a value or column
    """
    visible = visible_tag_condition(user)
    if not user.is_superuser:
        return visible
    return or_(
        visible,
        and_(Tag.scope == "institution", Tag.institution_id == content_institution_id),
    )


def visible_linked_tags(
    tags: Iterable[Tag], user: User, content_institution_id: Optional[int]
) -> list[Tag]:
    """:func:`linked_tag_condition` for tags that are already loaded."""

    def is_visible(tag: Tag) -> bool:
        if tag.scope == "global":
            return True
        if tag.scope == "user":
            return tag.created_by == user.id
        if tag.scope != "institution" or tag.institution_id is None:
            return False
        return tag.institution_id == user.institution_id or (
            bool(user.is_superuser) and tag.institution_id == content_institution_id
        )

    return [tag for tag in tags if is_visible(tag)]


def counted_link_condition(content_institution_id: Any) -> ColumnElement[bool]:
    """Which links count as usage of a tag; needs a join with ``Tag``.

    An institution tag on content of another institution does not count: nobody
    there sees it (:func:`linked_tag_condition`), so it must not block deleting.
    """
    return or_(
        Tag.scope != "institution",
        content_institution_id.is_(None),
        content_institution_id == Tag.institution_id,
    )
