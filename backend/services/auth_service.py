"""
Authentication Service für ExamCraft AI
Login-Stempel und Impersonation-Lebenszyklus. Die Anmeldung selbst läuft über
Zitadel (OIDC) und serverseitige Sessions (``session_service``).
"""

from datetime import datetime, timezone
from typing import Dict, Optional, Tuple
from fastapi import Request
from sqlalchemy.orm import Session
import logging

from models.auth import (
    AuthSession,
    ImpersonationSession,
    User,
)
from services import session_service
from services.audit_service import AuditService

logger = logging.getLogger(__name__)

# TF-741: impersonation sessions are hard-capped at 30 minutes —
# deliberately NOT driven by an env var, since this is a security
# invariant of the impersonation feature, not a deployment setting.
# Single source: the lifetime of the impersonation login session. The reaper
# (tasks/maintenance_tasks.py) derives its threshold from this value.
IMPERSONATION_TOKEN_EXPIRE_MINUTES = int(
    session_service.IMPERSONATION_SESSION_MAX_AGE.total_seconds() // 60
)


class AuthService:
    """
    Authentication Service: Login-Stempel und Impersonation-Lebenszyklus
    """

    @staticmethod
    def record_login(user: User, ip_address: Optional[str]) -> None:
        """
        Stamp a successful login on the user (caller commits)

        Shifts the current last_login_at to previous_login_at first: by the
        time the frontend loads /auth/me, last_login_at is already this very
        login, so the profile shows previous_login_at (TF-1060). Every path
        that issues tokens for a login must call this.

        Args:
            user: User who just logged in
            ip_address: Client IP address
        """
        user.previous_login_at = user.last_login_at
        user.last_login_at = datetime.now(timezone.utc)
        user.last_login_ip = ip_address

    @staticmethod
    def create_impersonation_session(
        target_user: User,
        db: Session,
        impersonator_id: int,
        impersonation_session_id: int,
    ) -> Tuple[str, "AuthSession"]:
        """Create the login session for impersonating ``target_user``.

        EXAMCRAFT-125: impersonation is a server-side session of its own
        (``impersonator_id`` set), hard-capped at 30 minutes and never
        renewed. Its cookie token is returned once; the caller sets it.
        Commits, which also persists the (so far only flushed)
        ``ImpersonationSession`` row in the same transaction.

        Returns:
            ``(cookie_token, auth_session_row)``
        """
        token, row = session_service.create_session(
            db,
            target_user.id,
            max_age=session_service.IMPERSONATION_SESSION_MAX_AGE,
            impersonator_id=impersonator_id,
            impersonation_session_id=impersonation_session_id,
        )
        logger.info(
            f"Created impersonation session for user {target_user.email} "
            f"(ID: {target_user.id}) by admin ID {impersonator_id} "
            f"(session ID: {impersonation_session_id})"
        )
        return token, row

    @staticmethod
    def record_impersonation_started(
        db: Session,
        *,
        admin_user_id: int,
        target_user_id: int,
        session_id: int,
        reason: str,
        started_at: Optional[datetime] = None,
        request: Optional[Request] = None,
    ) -> None:
        """Audit + notify when an ``ImpersonationSession`` begins (TF-742
        audit, TF-759 real-time notify). Symmetric counterpart of
        ``record_impersonation_ended`` below -- same "audit event, then a
        best-effort email to the target" shape, this time fired at the
        start of the session instead of its end, so the target learns
        about an ongoing session without waiting for it to close.

        Called from ``start_impersonation`` while still on the admin's own,
        not-yet-impersonated request -- the request-scoped
        ``ImpersonationContext`` isn't set yet at that point (it only
        starts applying to the *next* request, the one authenticated with
        the freshly-minted impersonation token), so
        ``impersonator_user_id`` has to be passed explicitly instead of
        relying on ``AuditService.log_action``'s auto-fill.

        Never raises: called on the admin's own request right after the
        impersonation token has already been minted and returned to the
        caller, so a failure here (audit write, a DB hiccup on the lookups
        below, a Celery broker outage) must never turn an already-granted
        session into a 500 for the admin. ``log_event_best_effort`` already
        swallows audit-write failures; the ``db.get()`` lookups through the
        notification dispatch are wrapped in their own try/except for the
        same reason, and logged the same way (``logger.error`` with
        ``exc_info=True`` and all three correlating IDs), mirroring the
        review fix already applied to ``record_impersonation_ended`` below.
        """
        AuditService.log_event_best_effort(
            db,
            action=AuditService.ACTION_IMPERSONATION_START,
            user_id=target_user_id,
            resource_type=AuditService.RESOURCE_USER,
            resource_id=target_user_id,
            additional_data={
                "reason": reason,
                "impersonation_session_id": session_id,
            },
            impersonator_user_id=admin_user_id,
            request=request,
        )

        try:
            target = db.get(User, target_user_id)
            admin = db.get(User, admin_user_id)
            if target is None or admin is None:
                return

            from tasks.notification_tasks import send_impersonation_started_email

            send_impersonation_started_email.delay(
                to_email=target.email,
                to_name=target.first_name or target.email,
                admin_name=admin.full_name or admin.email,
                reason=reason,
                started_at=started_at.isoformat() if started_at else None,
                session_id=session_id,
            )
        except Exception:
            logger.error(
                "Failed to dispatch impersonation-started email (session %s, "
                "admin %s, target %s)",
                session_id,
                admin_user_id,
                target_user_id,
                exc_info=True,
            )

    @staticmethod
    def record_impersonation_ended(
        db: Session,
        *,
        admin_user_id: Optional[int],
        target_user_id: Optional[int],
        session_id: int,
        reason: Optional[str],
        started_at: Optional[datetime],
        ended_at: Optional[datetime],
        end_reason: str,
        request: Optional[Request] = None,
    ) -> None:
        """Audit + notify once an ``ImpersonationSession`` is durably closed
        (TF-742). Shared by the manual end endpoint, its lost-token
        fallback, ``POST /auth/logout`` while impersonating, and the
        timeout reaper -- one place so all four paths behave identically.

        Never raises: called after the session-closing UPDATE has already
        committed, so a failure here (audit write, missing user rows, a DB
        hiccup on the lookups below, a Celery broker outage) must never
        unwind or fail that request. ``log_event_best_effort`` already
        swallows audit-write failures; everything from the ``db.get()``
        lookups through the notification dispatch is wrapped in its own
        try/except for the same reason (review fix: the two lookups used to
        sit *outside* that guard, so a DB-level error there -- e.g. a
        dropped connection -- would have propagated past this "never
        raises" contract and turned an already-successful session-close
        into a 500 for the caller).
        """
        AuditService.log_event_best_effort(
            db,
            action=AuditService.ACTION_IMPERSONATION_END,
            user_id=target_user_id,
            resource_type=AuditService.RESOURCE_USER,
            resource_id=target_user_id,
            additional_data={
                "reason": reason,
                "impersonation_session_id": session_id,
                "ended_at": ended_at.isoformat() if ended_at else None,
                "end_reason": end_reason,
            },
            impersonator_user_id=admin_user_id,
            request=request,
        )

        # ondelete="SET NULL" on both FKs: the admin or target row may
        # already be gone (e.g. GDPR erasure) by the time this runs.
        # Nothing to notify and no one left to attribute it to.
        if target_user_id is None or admin_user_id is None:
            return

        try:
            target = db.get(User, target_user_id)
            admin = db.get(User, admin_user_id)
            if target is None or admin is None:
                return

            from tasks.notification_tasks import send_impersonation_ended_email

            send_impersonation_ended_email.delay(
                to_email=target.email,
                to_name=target.first_name or target.email,
                admin_name=admin.full_name or admin.email,
                reason=reason,
                started_at=started_at.isoformat() if started_at else None,
                ended_at=ended_at.isoformat() if ended_at else None,
                end_reason=end_reason,
                session_id=session_id,
            )
        except Exception:
            logger.error(
                "Failed to dispatch impersonation-ended email (session %s, "
                "admin %s, target %s)",
                session_id,
                admin_user_id,
                target_user_id,
                exc_info=True,
            )

    @staticmethod
    def end_impersonation_session(
        impersonation_session_id: int,
        db: Session,
        request: Optional[Request] = None,
    ) -> Dict[str, bool]:
        """Atomically close an ``ImpersonationSession`` row and end its
        login session (TF-741 review fix, EXAMCRAFT-125).

        Used both by ``POST /admin/impersonate/end`` (impersonation token
        still present) and by ``POST /auth/logout`` called while
        impersonating, where logging out must end the impersonation rather
        than revoke the real target user's other sessions.

        The session UPDATE is conditioned on ``ended_at IS NULL`` at write
        time (not just checked via an earlier SELECT), so it can never
        clobber a concurrent close by the reaper
        (``tasks.maintenance_tasks.reap_stuck_impersonation_sessions``) or
        another request racing on the same session — whichever write
        commits first wins; the loser's UPDATE matches zero rows instead of
        overwriting the winner's ``end_reason``.

        Returns ``{"session_closed": ..., "token_revoked": ...}`` so the
        caller can log when either step found nothing to do. The row is
        read once *before* the conditional UPDATE below so the TF-742 audit
        + email side effects have ``reason``/``admin_user_id``/
        ``target_user_id`` to work with -- those columns are immutable
        once the session is created, so pre-reading them is race-safe; only
        ``updated_rows > 0`` decides whether *this* call actually won the
        race and gets to fire the side effects at all.
        """
        session_row = (
            db.query(ImpersonationSession)
            .filter(ImpersonationSession.id == impersonation_session_id)
            .first()
        )
        ended_at = datetime.now(timezone.utc)
        updated_rows = (
            db.query(ImpersonationSession)
            .filter(
                ImpersonationSession.id == impersonation_session_id,
                ImpersonationSession.ended_at.is_(None),
            )
            .update(
                {"ended_at": ended_at, "end_reason": "manual"},
                synchronize_session=False,
            )
        )
        # Closing the row and ending the login session are one transaction: the
        # impersonation must not appear ended while its session still works.
        sessions_ended = session_service.delete_impersonation_sessions(
            db, impersonation_session_id
        )
        db.commit()

        if updated_rows > 0 and session_row is not None:
            AuthService.record_impersonation_ended(
                db,
                admin_user_id=session_row.admin_user_id,
                target_user_id=session_row.target_user_id,
                session_id=session_row.id,
                reason=session_row.reason,
                started_at=session_row.started_at,
                ended_at=ended_at,
                end_reason="manual",
                request=request,
            )

        return {"session_closed": updated_rows > 0, "token_revoked": sessions_ended > 0}

    @staticmethod
    def end_own_impersonation_session(
        admin_user_id: int, db: Session, request: Optional[Request] = None
    ) -> Optional[int]:
        """Close the admin's own still-open impersonation session, if any.

        Fallback for ``POST /admin/impersonate/end`` when it's called with
        the admin's *own* token instead of the (lost) impersonation token —
        e.g. the impersonation tab was closed, storage was cleared, or the
        browser crashed before the admin could return normally. Without
        this, ``already_active_own_session`` in ``start_impersonation``
        would otherwise lock the admin out of impersonating anyone else
        until the reaper ages the row out (up to ~30 minutes), with no
        self-service recovery (TF-741 review fix).

        The impersonation token itself is not revoked here — it isn't known
        to this code path, which is the whole reason this fallback exists —
        but it still expires normally via its own ``exp`` claim.

        Returns the closed session's id, or ``None`` if the admin had no
        open session (or it was already closed by something else in the
        gap between the lookup and the conditional update below).
        """
        session = (
            db.query(ImpersonationSession)
            .filter(
                ImpersonationSession.admin_user_id == admin_user_id,
                ImpersonationSession.ended_at.is_(None),
            )
            .first()
        )
        if session is None:
            return None

        ended_at = datetime.now(timezone.utc)
        updated_rows = (
            db.query(ImpersonationSession)
            .filter(
                ImpersonationSession.id == session.id,
                ImpersonationSession.ended_at.is_(None),
            )
            .update(
                {"ended_at": ended_at, "end_reason": "manual"},
                synchronize_session=False,
            )
        )
        session_service.delete_impersonation_sessions(db, session.id)
        db.commit()

        if updated_rows > 0:
            AuthService.record_impersonation_ended(
                db,
                admin_user_id=session.admin_user_id,
                target_user_id=session.target_user_id,
                session_id=session.id,
                reason=session.reason,
                started_at=session.started_at,
                ended_at=ended_at,
                end_reason="manual",
                request=request,
            )

        return session.id if updated_rows > 0 else None
