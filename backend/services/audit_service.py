"""
Audit Logging Service for ExamCraft AI
Implements security & GDPR compliance logging
"""

import logging
import json
import uuid
from typing import Optional, Dict, Any, TYPE_CHECKING

from sqlalchemy.orm import Session
from fastapi import Request

from models.auth import AuditLog
from utils.client_address import get_client_address
from utils.impersonation_context import get_impersonation_context

if TYPE_CHECKING:
    from models.auth import User

logger = logging.getLogger(__name__)


class AuditService:
    """
    Audit Logging Service
    Logs all security-relevant actions for compliance and security monitoring
    """

    # Action Types
    ACTION_LOGIN = "login"
    ACTION_LOGOUT = "logout"
    ACTION_REGISTER = "register"
    ACTION_PASSWORD_CHANGE = "password_change"
    ACTION_PASSWORD_RESET = "password_reset"
    ACTION_TOKEN_REFRESH = "token_refresh"
    ACTION_OAUTH_LOGIN = "oauth_login"

    ACTION_CREATE_DOCUMENT = "create_document"
    ACTION_UPDATE_DOCUMENT = "update_document"
    ACTION_DELETE_DOCUMENT = "delete_document"
    ACTION_PROCESS_DOCUMENT = "process_document"

    ACTION_CREATE_QUESTION = "create_question"
    ACTION_APPROVE_QUESTION = "approve_question"
    ACTION_REJECT_QUESTION = "reject_question"
    ACTION_EDIT_QUESTION = "edit_question"
    ACTION_DELETE_QUESTION = "delete_question"
    # EXAMCRAFT-189: version workflow
    ACTION_WITHDRAW_QUESTION = "withdraw_question"
    ACTION_CREATE_QUESTION_VERSION = "create_question_version"
    ACTION_RESTORE_QUESTION_VERSION = "restore_question_version"
    # EXAMCRAFT-202: bulk actions on the catalog (one entry per question)
    ACTION_ARCHIVE_QUESTION = "archive_question"
    ACTION_UPDATE_QUESTION_TAGS = "update_question_tags"
    # EXAMCRAFT-227: Fragencheck (metadata only, never question content)
    ACTION_AI_CHECK_RUN = "ai_check_run"
    ACTION_AI_ASSIST_APPLY = "ai_assist_apply"

    ACTION_CREATE_USER = "create_user"
    ACTION_UPDATE_USER = "update_user"
    ACTION_DELETE_USER = "delete_user"
    ACTION_ASSIGN_ROLE = "assign_role"
    ACTION_REMOVE_ROLE = "remove_role"
    ACTION_CREATE_ROLE = "create_role"
    ACTION_UPDATE_ROLE = "update_role"
    ACTION_DELETE_ROLE = "delete_role"

    ACTION_CREATE_INSTITUTION = "create_institution"
    ACTION_UPDATE_INSTITUTION = "update_institution"

    # TF-637: Granted Role (an OrgUnit granting a Role to its direct
    # members) -- org_units.py had no audit coverage before this; the rest
    # of its CRUD stays unaudited (pre-existing gap, out of scope, see
    # docs/superpowers/specs/2026-08-13-org-unit-rbac-vererbung-design.md).
    # Membership assign/remove is audited too: on an OrgUnit that carries a
    # Granted Role, adding/removing a member is the step that actually
    # confers/revokes the resulting permissions (review fix, TF-637).
    ACTION_SET_ORG_UNIT_ROLE = "set_org_unit_role"
    ACTION_CLEAR_ORG_UNIT_ROLE = "clear_org_unit_role"
    ACTION_ASSIGN_ORG_UNIT_MEMBER = "assign_org_unit_member"
    ACTION_REMOVE_ORG_UNIT_MEMBER = "remove_org_unit_member"

    ACTION_CREATE_GRADING_SCHEME = "create_grading_scheme"
    ACTION_UPDATE_GRADING_SCHEME = "update_grading_scheme"
    ACTION_DELETE_GRADING_SCHEME = "delete_grading_scheme"

    ACTION_CREATE_RESULT_IMPORT = "create_result_import"
    ACTION_DELETE_RESULT_IMPORT = "delete_result_import"
    # EXAMCRAFT-301: retention run (counts only) and change of its periods.
    ACTION_PURGE_EXPIRED_RESULTS = "purge_expired_results"
    ACTION_UPDATE_RESULT_RETENTION = "update_result_retention"

    ACTION_CREATE_PROMPT = "create_prompt"
    ACTION_UPDATE_PROMPT = "update_prompt"
    ACTION_DELETE_PROMPT = "delete_prompt"

    # TF-742: written by AuthService (start_impersonation / the two
    # session-end paths / the timeout reaper), never here -- see
    # ACTIONS_BY_CATEGORY below for why they live in "admin" (institution
    # admins see them, not just SuperAdmin's "security" category).
    ACTION_IMPERSONATION_START = "impersonation.start"
    ACTION_IMPERSONATION_END = "impersonation.end"

    ACTION_API_ACCESS = "api_access"
    ACTION_PERMISSION_DENIED = "permission_denied"
    ACTION_RATE_LIMIT_EXCEEDED = "rate_limit_exceeded"
    ACTION_SUPERUSER_BYPASS = "superuser_bypass"
    ACTION_ADMIN_CROSS_OWNER = "admin_cross_owner"
    ACTION_VIEW_AUDIT_LOG = "view_audit_log"
    # EXAMCRAFT-187: export of a student grade list (CSV). Metadata only
    # (template, format, row counts), never student names or grades.
    ACTION_EXPORT_GRADES = "export_grades"
    # EXAMCRAFT-61: a teacher hands a portfolio assessment (student data) over
    # to a colleague. Metadata only (ids), never student data.
    ACTION_TRANSFER_PORTFOLIO_ASSESSMENT = "transfer_portfolio_assessment"

    # EXAMCRAFT-402: a student entered by hand. Only the row id is logged,
    # never the identifier or the name.
    ACTION_CREATE_STUDENT = "create_student"
    # EXAMCRAFT-408: same rule; an update adds the names of the changed fields.
    ACTION_UPDATE_STUDENT = "update_student"
    ACTION_DELETE_STUDENT = "delete_student"
    # EXAMCRAFT-410: with all results, on request of the person. Counts only.
    ACTION_ERASE_STUDENT = "erase_student"
    # EXAMCRAFT-409: two entries of one person. Internal ids and counts only.
    ACTION_MERGE_STUDENTS = "merge_students"

    # Ops-Dashboard KI-Chat-Widget (TF-787) — tool-call trail, never the
    # chat wording itself. Explicitly categorized as "security" (not left
    # to the fail-closed default) so it remains visible when a SuperAdmin
    # filters the Audit tab by that category.
    ACTION_OPS_CHAT_TOOL_CALL = "ops_chat_tool_call"

    # Status Types
    STATUS_SUCCESS = "success"
    STATUS_FAILURE = "failure"
    STATUS_ERROR = "error"

    # Resource Types
    RESOURCE_USER = "user"
    RESOURCE_DOCUMENT = "document"
    RESOURCE_QUESTION = "question"
    RESOURCE_SESSION = "session"
    RESOURCE_ROLE = "role"
    RESOURCE_INSTITUTION = "institution"
    RESOURCE_EXAM = "exam"
    RESOURCE_PROMPT = "prompt"
    RESOURCE_GRADING_SCHEME = "grading_scheme"
    RESOURCE_ORG_UNIT = "org_unit"
    RESOURCE_STUDENT = "student"

    @staticmethod
    def log_action(
        db: Session,
        action: str,
        status: str = STATUS_SUCCESS,
        user_id: Optional[int] = None,
        resource_type: Optional[str] = None,
        resource_id: Optional[str] = None,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
        additional_data: Optional[Dict[str, Any]] = None,
        error_message: Optional[str] = None,
        request: Optional[Request] = None,
        commit: bool = True,
        impersonator_user_id: Optional[int] = None,
    ) -> AuditLog:
        """
        Log an audit action

        Args:
            db: Database session
            action: Action type (use ACTION_* constants)
            status: Action status (use STATUS_* constants)
            user_id: User ID who performed the action
            resource_type: Type of resource affected (use RESOURCE_* constants)
            resource_id: ID of affected resource
            ip_address: Client IP address
            user_agent: Client user agent
            additional_data: Additional data as dict (will be JSON serialized)
            error_message: Error message if status is failure/error
            request: FastAPI Request object (auto-extracts IP and user agent)
            impersonator_user_id: Who is *really* behind ``user_id`` (TF-742).
                Left unset by all ~90 existing call sites -- when omitted,
                it is read from the request-scoped ``ImpersonationContext``
                instead, so every call site gets impersonation attribution
                for free during an impersonated request without having to
                thread the admin's id through its own signature. Pass it
                explicitly only from code that runs on the *admin's own*
                (not-yet-impersonated) request, where there is no context
                to read it from -- currently just
                ``AuthService.record_impersonation_started``.

        Returns:
            Created AuditLog entry
        """
        try:
            # Extract IP and user agent from request if provided
            if request:
                if not ip_address:
                    ip_address = get_client_address(request)
                if not user_agent:
                    user_agent = request.headers.get("user-agent")

            if impersonator_user_id is None:
                ctx = get_impersonation_context()
                if ctx is not None:
                    impersonator_user_id = ctx.impersonator_id

            # Serialize additional data to JSON. If serialization fails we
            # preserve the original keys (truncated repr) so the audit row
            # stays diagnostically useful instead of collapsing to a generic
            # "Failed to serialize data" stub that hides what the caller
            # intended to log.
            additional_data_json = None
            if additional_data:
                try:
                    additional_data_json = json.dumps(additional_data)
                except Exception as e:
                    logger.warning(
                        "Failed to serialize additional_data for action=%s: %s",
                        action,
                        e,
                        exc_info=True,
                    )
                    additional_data_json = json.dumps(
                        {
                            "_serialization_error": str(e),
                            "_keys": sorted(str(k) for k in additional_data.keys()),
                        }
                    )

            # Create audit log entry
            audit_log = AuditLog(
                user_id=user_id,
                impersonator_user_id=impersonator_user_id,
                action=action,
                resource_type=resource_type,
                resource_id=str(resource_id) if resource_id else None,
                ip_address=ip_address,
                user_agent=user_agent[:500]
                if user_agent
                else None,  # Truncate to 500 chars
                additional_data=additional_data_json,
                status=status,
                error_message=error_message,
            )

            db.add(audit_log)
            if commit:
                db.commit()
                db.refresh(audit_log)
            else:
                # Stage the row inside the caller's open transaction so that
                # multiple audit rows and the mutation they describe commit
                # atomically (the caller issues a single commit). flush() still
                # assigns the PK and surfaces integrity errors here, preserving
                # the fail-loud None contract in the except branch below.
                db.flush()

            logger.info(
                f"Audit log created: action={action}, status={status}, "
                f"user_id={user_id}, resource={resource_type}:{resource_id}"
            )

            return audit_log

        except Exception as e:
            # Generate a correlation ID so operators can match this loud log
            # line to whatever exception trace lands in Sentry / log
            # aggregation. Returning None preserves the historical contract
            # for call sites that do not gate a privileged bypass; the
            # bypass-helpers (log_superuser_bypass / log_admin_cross_owner)
            # check for None and abort the action with HTTP 500 to keep the
            # privileged-action audit invariant. Login / password / permission-
            # denied paths still fail loud in the logs via the error_id below
            # rather than silently swallowing — they just don't refuse the
            # user-facing operation when the audit insert fails.
            error_id = uuid.uuid4().hex
            logger.error(
                "Failed to create audit log [error_id=%s, action=%s, user_id=%s, "
                "resource=%s:%s]: %s",
                error_id,
                action,
                user_id,
                resource_type,
                resource_id,
                e,
                exc_info=True,
            )
            try:
                db.rollback()
            except Exception:
                logger.error(
                    "Audit-log rollback failed [error_id=%s]", error_id, exc_info=True
                )
            return None

    @staticmethod
    def log_login(
        db: Session,
        user_id: int,
        success: bool,
        request: Optional[Request] = None,
        error_message: Optional[str] = None,
        login_method: str = "password",
    ) -> AuditLog:
        """Log user login attempt"""
        return AuditService.log_action(
            db=db,
            action=AuditService.ACTION_LOGIN,
            status=AuditService.STATUS_SUCCESS
            if success
            else AuditService.STATUS_FAILURE,
            user_id=user_id if success else None,
            resource_type=AuditService.RESOURCE_USER,
            resource_id=str(user_id) if user_id else None,
            request=request,
            error_message=error_message,
            additional_data={"login_method": login_method},
        )

    @staticmethod
    def log_logout(
        db: Session, user_id: int, request: Optional[Request] = None
    ) -> AuditLog:
        """Log user logout"""
        return AuditService.log_action(
            db=db,
            action=AuditService.ACTION_LOGOUT,
            status=AuditService.STATUS_SUCCESS,
            user_id=user_id,
            resource_type=AuditService.RESOURCE_USER,
            resource_id=str(user_id),
            request=request,
        )

    @staticmethod
    def log_register(
        db: Session, user_id: int, email: str, request: Optional[Request] = None
    ) -> AuditLog:
        """Log user registration"""
        return AuditService.log_action(
            db=db,
            action=AuditService.ACTION_REGISTER,
            status=AuditService.STATUS_SUCCESS,
            user_id=user_id,
            resource_type=AuditService.RESOURCE_USER,
            resource_id=str(user_id),
            request=request,
            additional_data={"email": email},
        )

    @staticmethod
    def log_password_change(
        db: Session,
        user_id: int,
        success: bool,
        request: Optional[Request] = None,
        error_message: Optional[str] = None,
    ) -> AuditLog:
        """Log password change attempt"""
        return AuditService.log_action(
            db=db,
            action=AuditService.ACTION_PASSWORD_CHANGE,
            status=AuditService.STATUS_SUCCESS
            if success
            else AuditService.STATUS_FAILURE,
            user_id=user_id,
            resource_type=AuditService.RESOURCE_USER,
            resource_id=str(user_id),
            request=request,
            error_message=error_message,
        )

    @staticmethod
    def log_document_action(
        db: Session,
        action: str,
        user_id: int,
        document_id: int,
        success: bool = True,
        request: Optional[Request] = None,
        error_message: Optional[str] = None,
        additional_data: Optional[Dict[str, Any]] = None,
        commit: bool = True,
    ) -> AuditLog:
        """Log document-related action"""
        return AuditService.log_action(
            db=db,
            action=action,
            status=AuditService.STATUS_SUCCESS
            if success
            else AuditService.STATUS_FAILURE,
            user_id=user_id,
            resource_type=AuditService.RESOURCE_DOCUMENT,
            resource_id=str(document_id),
            request=request,
            error_message=error_message,
            additional_data=additional_data,
            commit=commit,
        )

    @staticmethod
    def log_question_action(
        db: Session,
        action: str,
        user_id: int,
        question_id: int,
        success: bool = True,
        request: Optional[Request] = None,
        error_message: Optional[str] = None,
        additional_data: Optional[Dict[str, Any]] = None,
    ) -> AuditLog:
        """Log question-related action"""
        return AuditService.log_action(
            db=db,
            action=action,
            status=AuditService.STATUS_SUCCESS
            if success
            else AuditService.STATUS_FAILURE,
            user_id=user_id,
            resource_type=AuditService.RESOURCE_QUESTION,
            resource_id=str(question_id),
            request=request,
            error_message=error_message,
            additional_data=additional_data,
        )

    @staticmethod
    def log_superuser_bypass(
        db: Session,
        superuser: "User",
        resource_type: str,
        resource_id: Optional[Any],
        action: str,
        owner_user_id: Optional[int],
        request: Optional[Request] = None,
    ) -> AuditLog:
        """
        Log a superuser bypass event (access to foreign owner data or quota override).

        DSGVO-compliance contract: This log MUST be persisted before the bypass
        proceeds. If the underlying log_action returns None (silent DB failure),
        this method raises HTTPException 500 to abort the bypass — better to
        deny access than to bypass without an audit trail.

        Args:
            db: Database session
            superuser: User-Object performing the bypass (must have id, email)
            resource_type: Bypassed resource type ("document", "chat_session", "quota", ...)
            resource_id: PK of the resource or None for quota bypasses
            action: Concrete bypassed action ("process", "delete", "ws_subscribe",
                "list_all", "list_all_active", "override_user_limit",
                "override_document_limit", "override_question_limit",
                "override_storage_limit", ...)
            owner_user_id: ID of original owner (None for quota)
            request: Optional FastAPI Request for IP/UA extraction

        Returns:
            Created AuditLog entry (never None — raises on persistence failure)

        Raises:
            HTTPException 500: If audit log could not be persisted.
        """
        from fastapi import HTTPException

        audit_log = AuditService.log_action(
            db=db,
            action=AuditService.ACTION_SUPERUSER_BYPASS,
            user_id=superuser.id,
            resource_type=resource_type,
            resource_id=str(resource_id) if resource_id is not None else None,
            additional_data={
                "bypassed_action": action,
                "owner_user_id": owner_user_id,
                "superuser_email": superuser.email,
            },
            request=request,
        )
        if audit_log is None:
            logger.critical(
                "Superuser bypass refused: audit log persistence failed "
                f"(superuser={superuser.id}, resource={resource_type}:{resource_id}, "
                f"action={action}). Bypass aborted to preserve DSGVO trail."
            )
            raise HTTPException(
                status_code=500,
                detail="Audit log unavailable; superuser bypass denied.",
            )
        return audit_log

    @staticmethod
    def log_admin_cross_owner(
        db: Session,
        admin: "User",
        resource_type: str,
        resource_id: Optional[Any],
        action: str,
        owner_user_id: int,
        request: Optional[Request] = None,
    ) -> AuditLog:
        """
        Log a same-institution-admin acting on a resource owned by another user.

        Same DSGVO contract as log_superuser_bypass: if the audit log can not be
        persisted, raise HTTPException 500 so the cross-owner action is aborted
        rather than completed without an audit trail.
        """
        from fastapi import HTTPException

        audit_log = AuditService.log_action(
            db=db,
            action=AuditService.ACTION_ADMIN_CROSS_OWNER,
            user_id=admin.id,
            resource_type=resource_type,
            resource_id=str(resource_id) if resource_id is not None else None,
            additional_data={
                "bypassed_action": action,
                "owner_user_id": owner_user_id,
                "admin_email": admin.email,
            },
            request=request,
        )
        if audit_log is None:
            logger.critical(
                "Admin cross-owner action refused: audit log persistence failed "
                f"(admin={admin.id}, resource={resource_type}:{resource_id}, "
                f"action={action}, owner={owner_user_id}). Action aborted to preserve "
                "DSGVO trail."
            )
            raise HTTPException(
                status_code=500,
                detail="Audit log unavailable; admin cross-owner action denied.",
            )
        return audit_log

    @staticmethod
    def log_permission_denied(
        db: Session,
        user_id: int,
        action: str,
        resource_type: Optional[str] = None,
        resource_id: Optional[str] = None,
        request: Optional[Request] = None,
        required_permission: Optional[str] = None,
    ) -> AuditLog:
        """Log permission denied event"""
        return AuditService.log_action(
            db=db,
            action=AuditService.ACTION_PERMISSION_DENIED,
            status=AuditService.STATUS_FAILURE,
            user_id=user_id,
            resource_type=resource_type,
            resource_id=resource_id,
            request=request,
            additional_data={
                "attempted_action": action,
                "required_permission": required_permission,
            },
        )

    @staticmethod
    def log_grant_denied(
        db: Session,
        *,
        user_id: int,
        role_id: int,
        resource_type: str,
        resource_id: Optional[Any] = None,
        request: Optional[Request] = None,
    ) -> None:
        """Audit a refused attempt to grant a superuser-grant-only role (mcp:use).

        Best effort: ``log_action`` never raises, the caller answers 403 either
        way. A missing entry is logged with the role id.
        """
        entry = AuditService.log_action(
            db=db,
            action=AuditService.ACTION_PERMISSION_DENIED,
            status=AuditService.STATUS_FAILURE,
            user_id=user_id,
            resource_type=resource_type,
            resource_id=None if resource_id is None else str(resource_id),
            request=request,
            additional_data={
                "attempted_action": "grant_superuser_only_role",
                "required_permission": "superuser",
                "role_id": role_id,
            },
        )
        if entry is None:
            # log_action swallows its own failures and returns None.
            logger.error(
                "Audit of denied role grant missing (user=%s, role=%s, %s:%s)",
                user_id,
                role_id,
                resource_type,
                resource_id,
            )

    @staticmethod
    def log_rate_limit_exceeded(
        db: Session,
        user_id: Optional[int] = None,
        request: Optional[Request] = None,
        limit_type: str = "ip",
    ) -> AuditLog:
        """Log rate limit exceeded event"""
        return AuditService.log_action(
            db=db,
            action=AuditService.ACTION_RATE_LIMIT_EXCEEDED,
            status=AuditService.STATUS_FAILURE,
            user_id=user_id,
            request=request,
            additional_data={"limit_type": limit_type},
        )

    @staticmethod
    def log_event_best_effort(
        db: Session,
        *,
        action: str,
        user_id: Optional[int],
        resource_type: Optional[str] = None,
        resource_id: Optional[Any] = None,
        additional_data: Optional[dict] = None,
        request: Optional[Request] = None,
        impersonator_user_id: Optional[int] = None,
    ) -> None:
        """Best-effort audit write whose failure must never propagate.

        Two intended use cases: (1) mutations where the audit entry IS the
        primary trail but the change itself is already durably committed
        (admin / RBAC / grading writes), and (2) a trail for an operation
        that has already been decided/executed elsewhere and must not be
        undone by an audit hiccup — e.g. TF-787's ops-chat read-only tool
        calls, where the tool result is already on its way back to the
        caller. In both cases a failing audit write is logged and swallowed,
        never propagated. ``log_action`` already rolls back and returns
        ``None`` on a persistence failure; the extra guard only covers an
        unexpected raise. Use ``log_superuser_bypass`` instead when the
        action must be fail-closed.
        """
        try:
            AuditService.log_action(
                db=db,
                action=action,
                user_id=user_id,
                resource_type=resource_type,
                resource_id=resource_id,
                additional_data=additional_data,
                request=request,
                impersonator_user_id=impersonator_user_id,
            )
        except Exception:
            logger.error(
                "Best-effort audit log failed (action=%s, resource=%s:%s)",
                action,
                resource_type,
                resource_id,
                exc_info=True,
            )


# ---------------------------------------------------------------------------
# Audit category taxonomy (TF-415)
#
# Single source of truth for the read-side RBAC scoping. Defined here, next to
# the write-side ACTION_* constants, so the two never drift. Consumed by
# services.audit_query_service and api.audit.
#
# Visibility tiers (see docs/superpowers/specs/2026-06-13-audit-visibility-rbac-design.md):
#   - Institution-Admin: business + admin
#   - SuperAdmin:         all four categories + any uncategorized action
#
# Fail-closed: an action absent from every category is treated as "security"
# (SuperAdmin-only) so a forgotten mapping never widens visibility.
# ---------------------------------------------------------------------------

AUDIT_CATEGORIES: tuple[str, ...] = ("business", "admin", "auth", "security")

ACTIONS_BY_CATEGORY: dict[str, frozenset[str]] = {
    "business": frozenset(
        {
            AuditService.ACTION_CREATE_DOCUMENT,
            AuditService.ACTION_UPDATE_DOCUMENT,
            AuditService.ACTION_DELETE_DOCUMENT,
            AuditService.ACTION_PROCESS_DOCUMENT,
            AuditService.ACTION_CREATE_QUESTION,
            AuditService.ACTION_APPROVE_QUESTION,
            AuditService.ACTION_REJECT_QUESTION,
            AuditService.ACTION_EDIT_QUESTION,
            AuditService.ACTION_DELETE_QUESTION,
            AuditService.ACTION_WITHDRAW_QUESTION,
            AuditService.ACTION_CREATE_QUESTION_VERSION,
            AuditService.ACTION_RESTORE_QUESTION_VERSION,
            AuditService.ACTION_ARCHIVE_QUESTION,
            AuditService.ACTION_UPDATE_QUESTION_TAGS,
            AuditService.ACTION_AI_CHECK_RUN,
            AuditService.ACTION_AI_ASSIST_APPLY,
            # Exam lifecycle (api/exams.py); TF-504 adds metadata + question edits
            "create_exam",
            "update_exam",
            "update_exam_grading_scheme",
            "update_exam_question",
            "adopt_exam_question_version",
            "remove_exam_question",
            "delete_exam",
            "archive_exam",
            "restore_exam",
            # Result-import lifecycle (TF-501 create, TF-421 delete).
            # Both anchor on the exam and create/remove student PII, so they
            # share the "business" tier visible to Institution-Admins.
            AuditService.ACTION_CREATE_RESULT_IMPORT,
            AuditService.ACTION_DELETE_RESULT_IMPORT,
            # The purge runs without a user, so only superusers see its entries
            # (query_audit_logs scopes by the actor's institution).
            AuditService.ACTION_PURGE_EXPIRED_RESULTS,
            AuditService.ACTION_UPDATE_RESULT_RETENTION,
            # Grading-scheme lifecycle (api/grading_schemes.py, TF-502).
            # "business": academic-content action (a grading scheme is
            # subject-matter configuration, not user/RBAC administration) —
            # not because of Institution-Admin visibility, which covers
            # business+admin anyway.
            AuditService.ACTION_CREATE_GRADING_SCHEME,
            AuditService.ACTION_UPDATE_GRADING_SCHEME,
            AuditService.ACTION_DELETE_GRADING_SCHEME,
            # Grade-list export (EXAMCRAFT-187): exports student PII, so it
            # shares the "business" tier visible to Institution-Admins.
            AuditService.ACTION_EXPORT_GRADES,
            AuditService.ACTION_TRANSFER_PORTFOLIO_ASSESSMENT,
            # Student entered by hand (api/students.py, EXAMCRAFT-402)
            AuditService.ACTION_CREATE_STUDENT,
            # ... corrected or deleted (EXAMCRAFT-408)
            AuditService.ACTION_UPDATE_STUDENT,
            AuditService.ACTION_DELETE_STUDENT,
            AuditService.ACTION_ERASE_STUDENT,
            AuditService.ACTION_MERGE_STUDENTS,
            # GDPR data actions (api/gdpr.py, tasks/gdpr_tasks.py — TF-745)
            "data_export",
            "deletion_requested",
            "deletion_cancelled",
            "account_deleted_immediately",
            "account_deleted_scheduled",
            "gdpr_scheduled_deletion_failed",
        }
    ),
    "admin": frozenset(
        {
            AuditService.ACTION_CREATE_USER,
            AuditService.ACTION_UPDATE_USER,
            AuditService.ACTION_DELETE_USER,
            AuditService.ACTION_ASSIGN_ROLE,
            AuditService.ACTION_REMOVE_ROLE,
            # Prompt mutations — every visibility level (including private),
            # since the same action can also affect institution-/system-wide
            # prompts.
            AuditService.ACTION_CREATE_PROMPT,
            AuditService.ACTION_UPDATE_PROMPT,
            AuditService.ACTION_DELETE_PROMPT,
            # Custom roles (api/v1/rbac.py, TF-502)
            AuditService.ACTION_CREATE_ROLE,
            AuditService.ACTION_UPDATE_ROLE,
            AuditService.ACTION_DELETE_ROLE,
            # Institution management (api/admin.py, TF-502)
            AuditService.ACTION_CREATE_INSTITUTION,
            AuditService.ACTION_UPDATE_INSTITUTION,
            # Granted Role via OrgUnit (api/org_units.py, TF-637) -- same
            # "who can see what a user is permitted to do" category as
            # ACTION_ASSIGN_ROLE/ACTION_REMOVE_ROLE above, since it's an
            # equivalent way of granting/revoking permissions.
            AuditService.ACTION_SET_ORG_UNIT_ROLE,
            AuditService.ACTION_CLEAR_ORG_UNIT_ROLE,
            AuditService.ACTION_ASSIGN_ORG_UNIT_MEMBER,
            AuditService.ACTION_REMOVE_ORG_UNIT_MEMBER,
            # Impersonation lifecycle (api/admin.py + AuthService, TF-742).
            # Deliberately "admin", not "security": institution-admins must
            # see both their own impersonation activity and SuperAdmin
            # impersonations of their institution's users, which the
            # SuperAdmin-only "security" category would hide from them.
            AuditService.ACTION_IMPERSONATION_START,
            AuditService.ACTION_IMPERSONATION_END,
        }
    ),
    "auth": frozenset(
        {
            AuditService.ACTION_LOGIN,
            AuditService.ACTION_LOGOUT,
            AuditService.ACTION_REGISTER,
            AuditService.ACTION_PASSWORD_CHANGE,
            AuditService.ACTION_PASSWORD_RESET,
            AuditService.ACTION_TOKEN_REFRESH,
            AuditService.ACTION_OAUTH_LOGIN,
        }
    ),
    "security": frozenset(
        {
            AuditService.ACTION_API_ACCESS,
            AuditService.ACTION_PERMISSION_DENIED,
            AuditService.ACTION_RATE_LIMIT_EXCEEDED,
            AuditService.ACTION_SUPERUSER_BYPASS,
            AuditService.ACTION_ADMIN_CROSS_OWNER,
            AuditService.ACTION_VIEW_AUDIT_LOG,
            AuditService.ACTION_OPS_CHAT_TOOL_CALL,
        }
    ),
}

_ACTION_TO_CATEGORY: dict[str, str] = {
    action: category
    for category, actions in ACTIONS_BY_CATEGORY.items()
    for action in actions
}


def category_for_action(action: str) -> str:
    """Return the audit category for an action.

    Unknown actions fail closed to ``"security"`` so they stay SuperAdmin-only
    and never leak into a lower tier's view.
    """
    return _ACTION_TO_CATEGORY.get(action, "security")
