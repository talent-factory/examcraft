"""
GDPR Compliance API Endpoints
Provides data export and account deletion functionality
"""

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    BackgroundTasks,
    Cookie,
    Request,
    Response,
)
from sqlalchemy import or_
from sqlalchemy.orm import Session, selectinload
from typing import TYPE_CHECKING, Any, Callable, Dict, Optional
import base64
import json
from functools import partial
from datetime import datetime, timedelta, timezone
import logging

from database import get_db
from models.auth import ImpersonationSession, User
from services import session_service
from services.audit_service import AuditService
from services.auth_service import IMPERSONATION_TOKEN_EXPIRE_MINUTES
from services.avatar_service import visible_avatar_source
from services.translation_service import get_request_locale
from utils.auth_utils import get_current_user, block_during_impersonation
from services.gdpr_deletion_service import delete_user_and_gdpr_data
from starlette.concurrency import run_in_threadpool

from services.zitadel_user_service import (
    ZitadelError,
    ZitadelMissingSubError,
    ZitadelTransientError,
    fetch_zitadel_profile,
)
from errors import api_error

if TYPE_CHECKING:
    from models.question_review import QuestionReview

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/gdpr", tags=["GDPR"])


# A request started during an impersonation can write its audit row shortly after
# the session has ended.
_SUPPORT_ACCESS_GRACE = timedelta(minutes=5)


def _support_access_check(db: Session, user_id: int) -> Callable[[Any], bool]:
    """Tells which audit rows of ``user_id`` an admin caused by impersonation.

    Deleting the admin account sets ``impersonator_user_id`` to NULL, but the
    impersonation session stays. Rows from the time of such a session count as
    support access as well: withholding an address of the person for these
    minutes is better than handing out the one of the admin. ``ended_at`` can be
    much later than the end of the access, if the cleanup job was down."""
    orphaned = (
        db.query(ImpersonationSession)
        .filter(
            ImpersonationSession.target_user_id == user_id,
            ImpersonationSession.admin_user_id.is_(None),
        )
        .all()
    )
    longest = timedelta(minutes=IMPERSONATION_TOKEN_EXPIRE_MINUTES)
    periods = [
        (
            s.started_at,
            min(s.ended_at or s.started_at + longest, s.started_at + longest)
            + _SUPPORT_ACCESS_GRACE,
        )
        for s in orphaned
    ]

    def is_support_access(log: Any) -> bool:
        return (
            log.impersonator_user_id is not None
            or (
                log.action
                in (
                    AuditService.ACTION_IMPERSONATION_START,
                    AuditService.ACTION_IMPERSONATION_END,
                )
                # A refused start is logged under the admin, not the target.
                and log.status == AuditService.STATUS_SUCCESS
            )
            or any(start <= log.created_at <= end for start, end in periods)
        )

    return is_support_access


def _activity_log_entry(log: Any, support_access: bool) -> Dict[str, Any]:
    """Address and browser of a support access belong to the admin, not to the
    person who exports the data (EXAMCRAFT-407)."""
    return {
        "action": log.action,
        "timestamp": log.created_at.isoformat() if log.created_at else None,
        "support_access": support_access,
        "ip_address": None if support_access else log.ip_address,
        "user_agent": None if support_access else log.user_agent,
    }


def _collect_activity_logs(db: Session, user_id: int) -> Dict[str, Any]:
    """Audit-log section, streamed in batches (``yield_per``) so the raw ORM
    rows never pile up in memory. No row limit: Art. 15/20 requires the
    complete data set, a silent cut-off would hand out an incomplete export."""
    from models.auth import AuditLog

    try:
        is_support_access = _support_access_check(db, user_id)
        rows = (
            db.query(AuditLog)
            .filter(AuditLog.user_id == user_id)
            .order_by(AuditLog.created_at, AuditLog.id)
            .yield_per(1000)
        )
        return {
            "activity_logs": [
                _activity_log_entry(log, is_support_access(log)) for log in rows
            ]
        }
    except Exception as e:
        logger.error(f"Could not export activity logs: {e}", exc_info=True)
        db.rollback()
        return {"activity_logs": {"status": "unavailable", "reason": "export_failed"}}


# Defensive cap for the inlined profile picture. Stored pictures are normalised
# to 256x256 PNG (services.avatar_service), typically well below 200 KiB, so the
# cap never triggers for regular data; it only bounds the export if a row holds
# unexpected bytes. A hit is reported, never silently dropped (Art. 20).
AVATAR_EXPORT_MAX_BYTES = 1024 * 1024


def _collect_avatar(db: Session, user_id: int) -> Dict[str, Any] | None:
    """Profile picture for the export: metadata, ``avatar_url`` and the image
    itself as Base64 (``data``). Runs in the threadpool because
    ``avatar_data`` is a deferred column (lazy load = blocking query).
    Returns ``None`` if the user has no stored picture and no ``avatar_url``,
    also after removing the picture (the ``removed`` marker is no picture);
    ``data`` is ``None`` if only the URL exists. Failure shapes: the full dict
    with ``status``/``reason`` ``too_large`` (picture above the cap), or the
    bare ``{"status": "unavailable", "reason": "export_failed"}`` marker."""
    try:
        user = db.get(User, user_id)
        if user is None or not (visible_avatar_source(user) or user.avatar_url):
            return None
        avatar: Dict[str, Any] = {
            "source": visible_avatar_source(user),
            "content_type": user.avatar_content_type,
            "updated_at": user.avatar_updated_at.isoformat()
            if user.avatar_updated_at
            else None,
            "avatar_url": user.avatar_url,
            "encoding": "base64",
            "data": None,
        }
        raw = user.avatar_data
        if raw is None:
            return avatar
        if len(raw) > AVATAR_EXPORT_MAX_BYTES:
            logger.warning(
                "Avatar of user %s too large for export (%d bytes)", user_id, len(raw)
            )
            avatar["status"] = "unavailable"
            avatar["reason"] = "too_large"
            return avatar
        avatar["data"] = base64.b64encode(raw).decode("ascii")
        return avatar
    except Exception as e:
        logger.error(f"Could not export avatar: {e}", exc_info=True)
        db.rollback()
        return {"status": "unavailable", "reason": "export_failed"}


def _json_size(data: Any) -> int:
    """Length of ``json.dumps(data, allow_nan=False)`` without building the
    full string."""
    return sum(
        len(chunk) for chunk in json.JSONEncoder(allow_nan=False).iterencode(data)
    )


def _missing_sections(user_data: Dict[str, Any]) -> list[str]:
    """Names of export sections that failed and carry the
    ``{"status": "unavailable", ...}`` marker (partial export): top-level
    sections plus the nested profile picture, reported as
    ``user_profile.avatar``."""
    missing = [
        name
        for name, value in user_data.items()
        if isinstance(value, dict) and value.get("status") == "unavailable"
    ]
    avatar = (user_data.get("user_profile") or {}).get("avatar")
    if isinstance(avatar, dict) and avatar.get("status") == "unavailable":
        missing.append("user_profile.avatar")
    return sorted(missing)


def _export_question(question: "QuestionReview", user_id: int) -> Dict[str, Any]:
    """One question with the versions the user created (EXAMCRAFT-382).

    Versions are attributed by ``created_by`` only: versions created by other
    people are never exported. An own version may still contain their wording
    (copied from an earlier version, or edited in place while open). On the
    user's own question the number of omitted versions is stated in ``omitted_versions``; a version without
    ``created_by`` counts as well, because the FK is only nulled when its
    author's account is deleted, so it cannot stem from this (existing) user.
    Of somebody else's question itself only the id is exported, not its status
    or creation date: the status mirrors the effective version, which may be
    another person's.
    """
    from services.question_content import content_of

    effective = content_of(question)  # raises for a question without versions
    own_versions = [v for v in question.versions if v.created_by == user_id]
    is_own_question = question.created_by == user_id
    exported: Dict[str, Any] = {
        "id": question.id,
        "is_own_question": is_own_question,
        "versions": [
            {
                "version_number": v.version_number,
                "is_effective": v is effective,
                "question_text": v.question_text,
                "question_type": v.question_type,
                "options": v.options,
                "correct_answer": v.correct_answer,
                "explanation": v.explanation,
                "difficulty": v.difficulty,
                "topic": v.topic,
                "status": v.review_status,
                "created_at": v.created_at.isoformat() if v.created_at else None,
            }
            for v in own_versions
        ],
    }
    if is_own_question:
        exported["created_at"] = (
            question.created_at.isoformat() if question.created_at else None
        )
        exported["status"] = question.review_status
        omitted = len(question.versions) - len(own_versions)
        exported["omitted_versions"] = (
            {
                "count": omitted,
                "reason": "not_created_by_you",
                "includes_effective_version": effective not in own_versions,
            }
            if omitted
            else None
        )
    return exported


def _collect_db_sections(db: Session, user_id: int) -> Dict[str, Any]:
    """Documents, questions and exams (synchronous DB work, run in a threadpool
    so it does not block the event loop)."""
    user_data: Dict[str, Any] = {}
    # Export documents
    from models.document import Document

    try:
        documents = db.query(Document).filter(Document.user_id == user_id).all()
        user_data["documents"] = [
            {
                "id": doc.id,
                "filename": doc.filename,
                "title": doc.title,
                "upload_date": doc.created_at.isoformat() if doc.created_at else None,
                "status": doc.status.value if doc.status else None,
                "metadata": doc.doc_metadata,
            }
            for doc in documents
        ]
    except Exception as e:
        logger.error(f"Could not export documents: {e}", exc_info=True)
        db.rollback()
        user_data["documents"] = {"status": "unavailable", "reason": "export_failed"}

    # Export questions: own questions plus own versions of others' questions
    try:
        from models.question_review import QuestionReview
        from models.question_version import QuestionVersion

        questions = (
            db.query(QuestionReview)
            .options(selectinload(QuestionReview.versions))
            .filter(
                or_(
                    QuestionReview.created_by == user_id,
                    QuestionReview.versions.any(QuestionVersion.created_by == user_id),
                )
            )
            .order_by(QuestionReview.id)
            .all()
        )
        user_data["questions"] = [_export_question(q, user_id) for q in questions]
    except Exception as e:
        # Sentry's LoggingIntegration only forwards ERROR+, and a broken
        # question export should page on-call like any other partial
        # GDPR export failure (see main.py's Sentry setup) rather than
        # vanish into an app-log-only warning.
        logger.error(f"Could not export questions: {e}", exc_info=True)
        # After a DB error the transaction is aborted; without a rollback
        # the following sections and the audit log would fail as well.
        db.rollback()
        # Like the Zitadel part: the reason is part of the export so the
        # data subject (Art. 15/20) can see why the section is missing.
        user_data["questions"] = {
            "status": "unavailable",
            "reason": "export_failed",
        }

    # Export exams (EXAMCRAFT-250): the section was declared but never
    # filled, so Art. 15/20 exports silently omitted the user's exams.
    try:
        from models.exam import Exam

        exams = (
            db.query(Exam)
            .options(selectinload(Exam.questions))
            .filter(Exam.created_by == user_id)
            .all()
        )
        user_data["exams"] = [
            {
                "id": exam.id,
                "title": exam.title,
                "course": exam.course,
                "exam_date": exam.exam_date.isoformat() if exam.exam_date else None,
                "status": exam.status,
                "language": exam.language,
                "visibility": exam.visibility.value if exam.visibility else None,
                "total_points": exam.total_points,
                "passing_percentage": exam.passing_percentage,
                "time_limit_minutes": exam.time_limit_minutes,
                "allowed_aids": exam.allowed_aids,
                "instructions": exam.instructions,
                "exam_questions": [
                    {
                        "question_id": eq.question_id,
                        "position": eq.position,
                        "points": eq.points,
                        "section": eq.section,
                    }
                    for eq in exam.questions
                ],
                "created_at": exam.created_at.isoformat() if exam.created_at else None,
                "archived_at": exam.archived_at.isoformat()
                if exam.archived_at
                else None,
                "archive_reason": exam.archive_reason,
                "exported_at": exam.exported_at.isoformat()
                if exam.exported_at
                else None,
            }
            for exam in exams
        ]
    except Exception as e:
        logger.error(f"Could not export exams: {e}", exc_info=True)
        db.rollback()
        user_data["exams"] = {
            "status": "unavailable",
            "reason": "export_failed",
        }
    return user_data


@router.get("/export-data", response_model=None)
async def export_user_data(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    audit_service: AuditService = Depends(),
) -> Response:
    """
    Export all user data in JSON format (GDPR Article 20 - Right to Data Portability)

    Returns:
        Complete user data including:
        - Personal information (incl. profile picture as Base64, or an
          ``unavailable`` marker)
        - Documents
        - Questions with all versions the user created, including versions of
          other people's questions; versions by others are left out and, on
          the user's own questions, counted (``omitted_versions``)
        - Exams
        - Zitadel profile (identity data held in the IdP)
        - Activity logs

    The body is the JSON envelope ``success`` / ``data`` / ``format`` /
    ``gdpr_article``, returned as a raw ``Response`` serialized in the
    threadpool. A section that fails shows
    ``{"status": "unavailable", "reason": "export_failed"}`` instead.
    """
    locale = get_request_locale(request, current_user)
    # A section's db.rollback() expires current_user; reading attributes
    # afterwards would trigger a blocking lazy refresh on the event loop.
    user_id = current_user.id
    zitadel_sub = current_user.zitadel_sub
    try:
        logger.info(f"Data export requested by user: {user_id}")

        # Collect all user data
        user_data = {
            "export_date": datetime.now(timezone.utc).isoformat(),
            "user_profile": {
                "id": current_user.id,
                "email": current_user.email,
                "name": current_user.full_name,
                "created_at": current_user.created_at.isoformat()
                if current_user.created_at
                else None,
                "institution_id": current_user.institution_id,
                "roles": [role.name for role in current_user.roles]
                if current_user.roles
                else [],
            },
            "documents": [],
            "questions": [],
            "exams": [],
            "activity_logs": [],
        }

        user_data.update(await run_in_threadpool(_collect_db_sections, db, user_id))
        user_data["user_profile"]["avatar"] = await run_in_threadpool(
            _collect_avatar, db, user_id
        )

        # Zitadel-Profildaten (EXAMCRAFT-128): Identität liegt im IdP.
        # Bei jedem Fehlen steht der Grund im Export, damit die betroffene
        # Person (Art. 15/20) nachvollziehen kann, warum der Teil fehlt.
        if not zitadel_sub:
            user_data["zitadel_profile"] = {
                "status": "not_available",
                "reason": "no_profile",
            }
        else:
            try:
                profile = await run_in_threadpool(fetch_zitadel_profile, zitadel_sub)
                user_data["zitadel_profile"] = profile or {
                    "status": "not_available",
                    "reason": "no_profile",
                }
            except Exception as e:
                logger.error(f"Could not export Zitadel profile: {e}", exc_info=True)
                user_data["zitadel_profile"] = {
                    "status": "unavailable",
                    "reason": "not_configured"
                    if isinstance(e, ZitadelError)
                    else "temporarily_unavailable",
                }

        user_data.update(await run_in_threadpool(_collect_activity_logs, db, user_id))

        # Log the export action. A partial export (EXAMCRAFT-253) is marked
        # with the names of the missing sections only, no content.
        missing_sections = _missing_sections(user_data)
        audit_service.log_action(
            user_id=user_id,
            action="data_export",
            additional_data={
                "export_size": await run_in_threadpool(_json_size, user_data),
                "complete": not missing_sections,
                "missing_sections": missing_sections,
            },
            db=db,
        )

        # Serialize in the threadpool: returning the dict would make FastAPI
        # run jsonable_encoder over the whole payload on the event loop.
        # allow_nan=False keeps the body valid JSON (as Starlette's
        # JSONResponse did): NaN/Infinity raise and end in the 500 path.
        payload = {
            "success": True,
            "data": user_data,
            "format": "JSON",
            "gdpr_article": "Article 20 - Right to Data Portability",
        }
        content = await run_in_threadpool(partial(json.dumps, allow_nan=False), payload)
        return Response(content=content, media_type="application/json")

    except Exception as e:
        logger.error(f"Data export failed for user {user_id}: {e}", exc_info=True)
        raise api_error(500, "gdpr_export_failed", locale)


def _refuse_deletion_without_sub(
    db: Session, user_id: int, action: str, request: Request, locale: str
) -> HTTPException:
    """Protokolliert die Ablehnung und liefert den Fehler für ein Konto ohne
    ``zitadel_sub``.

    Ein neu abgelehnter Antrag erreicht den Sweep nicht. Log-Marker und
    Audit-Eintrag sind deshalb die Spur, über die der Betrieb das Konto manuell
    klären kann (Art. 17 DSGVO). Bereits vorgemerkte Altanträge bleiben im Sweep.
    ``critical`` wie im Sweep (tasks/gdpr_tasks.py) für denselben Zustand: die
    Meldung kommt hier nur einmal, nicht täglich.
    """
    logger.critical(
        "Account deletion refused (missing zitadel_sub) for user %s: "
        "manual clarification required",
        user_id,
    )
    audit_entry = AuditService.log_action(
        db=db,
        action=action,
        status=AuditService.STATUS_FAILURE,
        user_id=user_id,
        resource_type=AuditService.RESOURCE_USER,
        resource_id=str(user_id),
        error_message="Account has no zitadel_sub",
        request=request,
    )
    if audit_entry is None:
        logger.error(
            "Audit entry for refused account deletion (missing zitadel_sub) "
            "could not be written for user %s",
            user_id,
        )
    return api_error(409, "gdpr_deletion_account_not_linked", locale)


@router.post("/request-deletion")
async def request_account_deletion(
    background_tasks: BackgroundTasks,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    audit_service: AuditService = Depends(),
    _guard: None = Depends(block_during_impersonation),
) -> Dict[str, Any]:
    """
    Request account deletion (GDPR Article 17 - Right to Erasure)

    Initiates a 30-day grace period before permanent deletion.
    User can cancel deletion within this period.

    Accounts without ``zitadel_sub`` are refused with 409
    ``gdpr_deletion_account_not_linked``: the scheduled deletion could never
    be carried out for them.

    Returns:
        Confirmation message with deletion date
    """
    locale = get_request_locale(request, current_user)
    try:
        logger.info(f"Account deletion requested by user: {current_user.id}")

        # Vor der Pending-Prüfung: auch ein Altantrag ohne ``zitadel_sub``
        # kann nicht ausgeführt werden und soll den eindeutigen Fehler sehen.
        if not current_user.zitadel_sub:
            raise _refuse_deletion_without_sub(
                db, current_user.id, "deletion_requested", request, locale
            )

        # Check if deletion is already pending
        if (
            hasattr(current_user, "deletion_requested_at")
            and current_user.deletion_requested_at
        ):
            raise api_error(400, "gdpr_deletion_already_pending", locale)

        # Mark account for deletion (30-day grace period)
        from datetime import timedelta

        deletion_date = datetime.now(timezone.utc) + timedelta(days=30)

        current_user.deletion_requested_at = datetime.now(timezone.utc)
        current_user.scheduled_deletion_date = deletion_date
        db.commit()

        # Log the deletion request
        audit_service.log_action(
            user_id=current_user.id,
            action="deletion_requested",
            additional_data={
                "scheduled_deletion_date": deletion_date.isoformat(),
                "grace_period_days": 30,
            },
            db=db,
        )

        # Schedule background task to send confirmation email
        # background_tasks.add_task(send_deletion_confirmation_email, current_user.email, deletion_date)

        return {
            "success": True,
            "message": "Account deletion scheduled",
            "deletion_date": deletion_date.isoformat(),
            "grace_period_days": 30,
            "cancellation_info": "You can cancel this request within 30 days by logging in",
            "gdpr_article": "Article 17 - Right to Erasure",
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            f"Deletion request failed for user {current_user.id}: {e}", exc_info=True
        )
        db.rollback()
        raise api_error(500, "gdpr_deletion_request_failed", locale)


@router.post("/cancel-deletion")
async def cancel_account_deletion(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    audit_service: AuditService = Depends(),
) -> Dict[str, Any]:
    """
    Cancel pending account deletion

    Returns:
        Confirmation message
    """
    locale = get_request_locale(request, current_user)
    try:
        logger.info(
            f"Account deletion cancellation requested by user: {current_user.id}"
        )

        # Check if deletion is pending
        if (
            not hasattr(current_user, "deletion_requested_at")
            or not current_user.deletion_requested_at
        ):
            raise api_error(400, "gdpr_no_pending_deletion", locale)

        # Cancel deletion
        current_user.deletion_requested_at = None
        current_user.scheduled_deletion_date = None
        db.commit()

        # Log the cancellation
        audit_service.log_action(
            user_id=current_user.id,
            action="deletion_cancelled",
            additional_data={},
            db=db,
        )

        return {"success": True, "message": "Account deletion cancelled successfully"}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            f"Deletion cancellation failed for user {current_user.id}: {e}",
            exc_info=True,
        )
        db.rollback()
        raise api_error(500, "gdpr_cancellation_failed", locale)


@router.delete("/delete-account-now")
async def delete_account_immediately(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    session_token: Optional[str] = Cookie(
        default=None, alias=session_service.SESSION_COOKIE_NAME
    ),
    _guard: None = Depends(block_during_impersonation),
) -> Dict[str, Any]:
    """
    Immediately delete account (requires a fresh IdP login)

    WARNING: This action is irreversible!

    The session must stem from an IdP authentication at most
    ``session_service.REAUTH_MAX_AGE`` old, otherwise 403
    ``auth_reauth_required`` (the client sends the user through
    ``/api/v1/auth/login?reauth=true`` first).

    Accounts without ``zitadel_sub`` are refused with 409
    ``gdpr_deletion_account_not_linked``, regardless of the login age.

    Returns:
        Confirmation message
    """
    locale = get_request_locale(request, current_user)
    try:
        logger.warning(
            f"Immediate account deletion requested by user: {current_user.id}"
        )

        # Vor dem Step-up: ohne ``zitadel_sub`` scheitert die erneute Anmeldung
        # (``account_not_migrated``), das Konto sähe den Fehler sonst nie.
        if not current_user.zitadel_sub:
            raise _refuse_deletion_without_sub(
                db, current_user.id, "account_deleted_immediately", request, locale
            )

        login_session = session_service.get_active_session(db, session_token)
        if login_session is None:
            refusal = "no active session"
        elif login_session.authenticated_at is None:
            refusal = "no IdP authentication time"
        elif not session_service.is_recent_login(login_session):
            refusal = "login too old"
        else:
            refusal = None
        if refusal is not None:
            logger.warning(
                f"Immediate account deletion refused ({refusal}) for user "
                f"{current_user.id}"
            )
            AuditService.log_action(
                db=db,
                action="account_deleted_immediately",
                status=AuditService.STATUS_FAILURE,
                user_id=current_user.id,
                resource_type=AuditService.RESOURCE_USER,
                resource_id=str(current_user.id),
                error_message=f"Step-up required: {refusal}",
                request=request,
            )
            raise api_error(403, "auth_reauth_required", locale)

        user_id = current_user.id
        delete_user_and_gdpr_data(
            db, current_user, action="account_deleted_immediately"
        )

        logger.info(f"Account deleted successfully: user {user_id}")

        return {
            "success": True,
            "message": "Account deleted successfully",
            "gdpr_article": "Article 17 - Right to Erasure",
        }

    except HTTPException:
        raise
    except ZitadelMissingSubError:
        # Absicherung, falls die ``zitadel_sub`` erst nach der Prüfung oben
        # wegfällt. Unterklasse von ZitadelError, daher vor dem Zweig unten:
        # kein Zitadel-Ausfall, erneut versuchen hilft nicht.
        user_id = current_user.id
        db.rollback()
        raise _refuse_deletion_without_sub(
            db, user_id, "account_deleted_immediately", request, locale
        )
    except (ZitadelError, ZitadelTransientError) as e:
        # Zitadel-User nicht löschbar: lokal wurde nichts gelöscht, der User
        # kann es später erneut versuchen. Eigener Marker, damit On-Call das
        # nicht mit dem Audit-Log-Abbruch (RuntimeError unten) verwechselt.
        logger.error(
            f"Account deletion aborted (Zitadel) for user {current_user.id}: {e}",
            exc_info=True,
        )
        db.rollback()
        raise api_error(500, "gdpr_deletion_failed", locale)
    except RuntimeError as e:
        # Fail-closed-Abbruch aus delete_user_and_gdpr_data: der Audit-Log-
        # Eintrag konnte nicht geschrieben werden, die Löschung wurde
        # bewusst NICHT durchgeführt (siehe gdpr_deletion_service.py). Eigener
        # Log-Marker statt im generischen `except Exception` unterzugehen —
        # für On-Call der Unterschied zwischen "DB-Problem beim Audit-Log,
        # dringend" und "unbekannter Bug".
        logger.error(
            f"Account deletion aborted (fail-closed audit log) for user "
            f"{current_user.id}: {e}",
            exc_info=True,
        )
        db.rollback()
        raise api_error(500, "gdpr_deletion_failed", locale)
    except Exception as e:
        logger.error(
            f"Account deletion failed for user {current_user.id}: {e}", exc_info=True
        )
        db.rollback()
        raise api_error(500, "gdpr_deletion_failed", locale)
