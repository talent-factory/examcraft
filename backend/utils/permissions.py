"""Permission registry for ExamCraft (TF-603).

Single source of truth for all permission strings that can currently be
assigned in ``Role.permissions`` (System B, see ``models/auth.py``).
Completed on 2026-08-10 against the union of all four system roles'
permission lists in ``utils/seed_roles.py``.

19 strings are actually checked today via ``require_permission()``/
``has_permission()``; 11 have always been assignable but are enforced
nowhere (see the design doc, "Permission Registry" section). Both groups
are deliberately listed together here: editing an existing role via the
new admin GUI must not silently strip permissions it already held.

A third group is opt-in only: registered here so it is assignable via the
custom role editor, but deliberately never seeded to any default role — see
``OPT_IN_ONLY_PERMISSIONS`` for the current set (``users:impersonate``,
TF-740, was the first member; ``ilias:use``, TF-782, the second;
``portfolio_templates:manage``/``:read``, TF-906, the third and fourth;
``portfolio_templates:read_all``, TF-914, the fifth).
"""

import json
from types import MappingProxyType
from typing import Any, List, Mapping, TypedDict


class PermissionMeta(TypedDict):
    """Shape of a single ``KNOWN_PERMISSIONS`` entry."""

    label: str
    category: str


_KNOWN_PERMISSIONS: dict[str, PermissionMeta] = {
    # Actively checked (19)
    "manage_org_units": {
        "label": "Organisationseinheiten verwalten",
        "category": "Organisation",
    },
    "manage_settings": {"label": "Systemeinstellungen verwalten", "category": "System"},
    "create_documents": {"label": "Dokumente erstellen", "category": "Dokumente"},
    "delete_documents": {"label": "Dokumente löschen", "category": "Dokumente"},
    "create_questions": {"label": "Fragen erstellen", "category": "Fragen"},
    "edit_questions": {"label": "Fragen bearbeiten", "category": "Fragen"},
    "delete_questions": {"label": "Fragen löschen", "category": "Fragen"},
    "review_questions": {"label": "Fragen begutachten", "category": "Fragen"},
    "create_exams": {"label": "Prüfungen erstellen", "category": "Prüfungen"},
    "delete_exams": {"label": "Prüfungen löschen", "category": "Prüfungen"},
    "grading_schemes:manage": {
        "label": "Notenschemata verwalten",
        "category": "Bewertung",
    },
    "submissions:read": {"label": "Abgaben einsehen", "category": "Bewertung"},
    "submissions:grade": {"label": "Abgaben bewerten", "category": "Bewertung"},
    "submissions:import": {"label": "Abgaben importieren", "category": "Bewertung"},
    "submissions:delete": {"label": "Abgaben löschen", "category": "Bewertung"},
    "submissions:moodle_feedback_push": {
        "label": "Moodle-Bewertungs-Rückexport",
        "category": "Bewertung",
    },
    "students:manage": {"label": "Studierende verwalten", "category": "Stammdaten"},
    "moodle:configure": {
        "label": "Moodle-Integration konfigurieren",
        "category": "Integration",
    },
    "prompt:create": {"label": "Prompts erstellen", "category": "Prompts"},
    # Seeded, but currently enforced nowhere (11) — deliberately kept, see docstring
    "manage_users": {"label": "Benutzer verwalten", "category": "System"},
    "manage_institutions": {"label": "Institutionen verwalten", "category": "System"},
    "manage_roles": {"label": "Rollen verwalten", "category": "System"},
    "edit_exams": {"label": "Prüfungen bearbeiten", "category": "Prüfungen"},
    "view_questions": {"label": "Fragen einsehen", "category": "Fragen"},
    "view_exams": {"label": "Prüfungen einsehen", "category": "Prüfungen"},
    "view_analytics": {"label": "Analysen einsehen", "category": "System"},
    "documents:read": {"label": "Dokumente einsehen", "category": "Dokumente"},
    "prompt:read": {"label": "Prompts einsehen", "category": "Prompts"},
    "prompt:update": {"label": "Prompts bearbeiten", "category": "Prompts"},
    "prompt:delete": {"label": "Prompts löschen", "category": "Prompts"},
    # TF-639: institution-admin always-read-access per resource type (read
    # only, no edit/delete bypass — see utils/resource_visibility.py).
    # "prompt:read_all" is deliberately singular, to stay consistent with
    # the existing prompt:* family; the other four are plural, analogous
    # to "documents:read".
    "documents:read_all": {
        "label": "Alle Dokumente einsehen (Institutions-Admin)",
        "category": "Dokumente",
    },
    "prompt:read_all": {
        "label": "Alle Prompts einsehen (Institutions-Admin)",
        "category": "Prompts",
    },
    "questions:read_all": {
        "label": "Alle Fragen einsehen (Institutions-Admin)",
        "category": "Fragen",
    },
    "exams:read_all": {
        "label": "Alle Prüfungen einsehen (Institutions-Admin)",
        "category": "Prüfungen",
    },
    "competencies:read_all": {
        "label": "Alle Kompetenz-Frameworks einsehen (Institutions-Admin)",
        "category": "Kompetenzen",
    },
    # TF-740: opt-in only — registered so it is assignable via the custom
    # role editor, but deliberately NOT part of any default role's seed
    # permissions (see OPT_IN_ONLY_PERMISSIONS below and the TF-739 epic).
    "users:impersonate": {
        "label": "Als anderen Benutzer anmelden (Impersonation)",
        "category": "System",
    },
    # TF-782: opt-in only, same reasoning as users:impersonate above — ILIAS
    # export/import is a pilot-customer feature, not something every
    # institution should get by default. An institution admin assigns it
    # explicitly via a custom role.
    "ilias:use": {
        "label": "ILIAS-Export/Import verwenden",
        "category": "Integration",
    },
    # EXAMCRAFT-127: opt-in only. Replaces the ALLOWED_EMAILS whitelist of the
    # MCP server: only users holding it can complete the MCP OAuth flow and
    # keep a valid MCP token (checked on every request, so revoking it takes
    # effect immediately). Superusers have it implicitly (has_permission).
    "mcp:use": {
        "label": "MCP-Server verwenden (Ops-Tools)",
        "category": "Integration",
    },
    # TF-906: opt-in only, same reasoning as users:impersonate/ilias:use above
    # -- Portfolio-Assessment is a new pilot capability, no institution gets
    # it by default.
    "portfolio_templates:manage": {
        "label": "Portfolio-Bewertungs-Templates verwalten",
        "category": "Portfolio-Bewertung",
    },
    "portfolio_templates:read": {
        "label": "Portfolio-Bewertungs-Templates einsehen",
        "category": "Portfolio-Bewertung",
    },
    # TF-914: institution-admin always-read-access bypass (mirrors the five
    # TF-639 read_all permissions above), but opt-in only like the two
    # portfolio_templates:* permissions above -- see OPT_IN_ONLY_PERMISSIONS
    # and utils/resource_visibility.py's module docstring for why.
    "portfolio_templates:read_all": {
        "label": "Alle Portfolio-Bewertungs-Templates einsehen (Institutions-Admin)",
        "category": "Portfolio-Bewertung",
    },
    # TF-921: opt-in only, gleiche Begruendung wie portfolio_templates:*
    # oben -- Assessment-Ingestion ist Epic 2 derselben Pilot-Faehigkeit.
    "portfolio_assessments:manage": {
        "label": "Portfolio-Assessments anlegen und Ingestion starten",
        "category": "Portfolio-Bewertung",
    },
    "portfolio_assessments:read_all": {
        "label": "Alle Portfolio-Assessments der Institution einsehen (Institutions-Admin, nur lesend)",
        "category": "Portfolio-Bewertung",
    },
    "portfolio_assessments:read": {
        "label": "Portfolio-Assessments und Ingestion-Status einsehen",
        "category": "Portfolio-Bewertung",
    },
}

# Read-only view: prevents accidental mutation of the single source of truth
# from anywhere other than this module (e.g. `KNOWN_PERMISSIONS.clear()`).
KNOWN_PERMISSIONS: Mapping[str, PermissionMeta] = MappingProxyType(_KNOWN_PERMISSIONS)

# Permissions that are registered in KNOWN_PERMISSIONS (and therefore
# assignable via the custom role editor) but deliberately excluded from every
# default system role's seed permissions in utils/seed_roles.py — opt-in
# only. test_known_permissions_covers_all_seeded_strings excludes this set
# when comparing KNOWN_PERMISSIONS against the seeded permission union, so
# any *other* drift between the two is still caught.
OPT_IN_ONLY_PERMISSIONS: frozenset[str] = frozenset(
    {
        "users:impersonate",
        "ilias:use",
        "mcp:use",
        "portfolio_templates:manage",
        "portfolio_templates:read",
        "portfolio_templates:read_all",
        "portfolio_assessments:manage",
        "portfolio_assessments:read",
        "portfolio_assessments:read_all",
    }
)

# Permissions that only a superuser may *grant* (via a role assignment or an
# OrgUnit's granted role). mcp:use opens the MCP server, including its
# platform-wide Fly.io/ops tools; an institution admin, who may otherwise assign
# any existing role in their institution, must not be able to hand it to
# themselves (EXAMCRAFT-127).
SUPERUSER_GRANT_ONLY_PERMISSIONS: frozenset[str] = frozenset({"mcp:use"})


def role_is_superuser_grant_only(role: Any) -> bool:
    """True if ``role`` carries a permission only superusers may grant."""
    return bool(
        SUPERUSER_GRANT_ONLY_PERMISSIONS & set(parse_role_permissions(role.permissions))
    )


# Fail fast at import time if an opt-in permission is ever added here
# without a matching KNOWN_PERMISSIONS entry (silent otherwise: set
# subtraction against a missing key is a no-op, so the equality test above
# wouldn't catch it) — see test_known_permissions_covers_all_seeded_strings.
assert OPT_IN_ONLY_PERMISSIONS <= set(KNOWN_PERMISSIONS.keys()), (
    "OPT_IN_ONLY_PERMISSIONS contains permission(s) not registered in "
    "KNOWN_PERMISSIONS: "
    f"{OPT_IN_ONLY_PERMISSIONS - set(KNOWN_PERMISSIONS.keys())}"
)


def parse_role_permissions(permissions: Any) -> List[str]:
    """Parse a ``Role.permissions`` value into a list of permission strings.

    Handles:
    - JSON string: ``["perm1", "perm2"]``
    - Postgres array literal (what a Python list becomes when assigned to a
      ``Column(Text)`` via psycopg2): ``{perm1,perm2,perm3}``
    - Python list: ``["perm1", "perm2"]``
    - Invalid/unexpected formats: returns ``[]``

    Shared by ``api/admin.py`` and ``models.auth.User.has_permission()`` so
    both call sites are guaranteed to agree on how a role's permissions are
    interpreted — do not re-implement this parsing elsewhere.
    """
    if not permissions:
        return []

    if isinstance(permissions, list):
        return permissions

    if not isinstance(permissions, str):
        return []

    # Try JSON first. Guard against `json.loads` succeeding on non-list JSON
    # (e.g. `json.loads("{}")` -> `{}`, a dict) — such values fall through to
    # the Postgres-array-literal branch below instead of being returned as-is.
    try:
        parsed = json.loads(permissions)
        if isinstance(parsed, list):
            return parsed
    except (json.JSONDecodeError, TypeError):
        pass

    # Try Postgres array literal format: {perm1,perm2,perm3}
    if permissions.startswith("{") and permissions.endswith("}"):
        perms_str = permissions[1:-1]
        return [p.strip() for p in perms_str.split(",") if p.strip()]

    # If all else fails, return empty list
    return []
