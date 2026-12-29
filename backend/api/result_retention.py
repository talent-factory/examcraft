"""Retention periods for student answers and grades (EXAMCRAFT-301).

* ``GET  /api/v1/admin/result-retention`` — periods, bounds, start date, counts
* ``POST /api/v1/admin/result-retention/preview`` — counts for other periods
* ``PUT  /api/v1/admin/result-retention`` — change the periods

``manage_settings`` covers the caller's own institution; only a superuser may
name another one via ``institution_id``. Deletion itself runs nightly, see
``services/result_retention_service.py``.
"""

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from database import get_db
from errors import api_error
from models.auth import Institution, User
from services.audit_service import AuditService
from services.result_retention_service import (
    DEFAULT_ANSWER_RETENTION_DAYS,
    DEFAULT_GRADE_RETENTION_DAYS,
    IMPORT_PROTECTION,
    MAX_RETENTION_DAYS,
    MIN_RETENTION_DAYS,
    SHORTENING_GRACE,
    DueCounts,
    ResultRetentionService,
    RetentionPeriods,
    effective_periods,
)
from services.translation_service import get_request_locale
from utils.auth_utils import require_permission

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/admin/result-retention", tags=["ResultRetention"])


class RetentionPeriodsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer_retention_days: int = Field(ge=MIN_RETENTION_DAYS, le=MAX_RETENTION_DAYS)
    grade_retention_days: int = Field(ge=MIN_RETENTION_DAYS, le=MAX_RETENTION_DAYS)


class RetentionUpdateIn(RetentionPeriodsIn):
    # A shortened period deletes more data, so it needs an explicit yes.
    confirm_shortening: bool = False


class RetentionCountsOut(BaseModel):
    """Submissions past their period right now."""

    answers_due: int
    results_due: int


class RetentionPreviewOut(RetentionCountsOut):
    shortens: bool


class RetentionOut(RetentionCountsOut):
    institution_id: int
    answer_retention_days: int
    grade_retention_days: int
    default_answer_retention_days: int = DEFAULT_ANSWER_RETENTION_DAYS
    default_grade_retention_days: int = DEFAULT_GRADE_RETENTION_DAYS
    min_retention_days: int = MIN_RETENTION_DAYS
    max_retention_days: int = MAX_RETENTION_DAYS
    import_protection_days: int = IMPORT_PROTECTION.days
    shortening_grace_days: int = SHORTENING_GRACE.days
    # Nothing is deleted before this moment; null = deletion is running.
    active_from: datetime | None


def _load_institution(
    db: Session, user: User, institution_id: int | None, locale: str, *, lock: bool
) -> Institution:
    target = user.institution_id if institution_id is None else institution_id
    # Same answer for a foreign and a missing id: no tenant oracle.
    allowed = target is not None and (
        user.is_superuser or target == user.institution_id
    )
    query = db.query(Institution).filter(Institution.id == target)
    if lock:
        # FOR NO KEY UPDATE: still excludes the purge (FOR SHARE), but does not
        # wait for a running import, whose inserts lock the institution's key.
        query = query.populate_existing().with_for_update(key_share=True)
    institution = query.one_or_none() if allowed else None
    if institution is None:
        raise api_error(404, "admin_institution_not_found", locale)
    return institution


def _periods(body: RetentionPeriodsIn, locale: str) -> RetentionPeriods:
    periods = RetentionPeriods(
        answer_days=body.answer_retention_days, grade_days=body.grade_retention_days
    )
    if not periods.is_valid():
        raise api_error(422, "result_retention_grade_shorter", locale)
    return periods


def _to_out(institution: Institution, counts: DueCounts, now: datetime) -> RetentionOut:
    periods = effective_periods(institution)
    starts = institution.retention_active_from
    return RetentionOut(
        institution_id=institution.id,
        answer_retention_days=periods.answer_days,
        grade_retention_days=periods.grade_days,
        active_from=starts if starts is not None and starts > now else None,
        answers_due=counts.answers,
        results_due=counts.results,
    )


@router.get("", response_model=RetentionOut)
def get_result_retention(
    request: Request,
    institution_id: int | None = Query(default=None),
    current_user: User = Depends(require_permission("manage_settings")),
    db: Session = Depends(get_db),
) -> RetentionOut:
    locale = get_request_locale(request, current_user)
    institution = _load_institution(
        db, current_user, institution_id, locale, lock=False
    )
    now = datetime.now(timezone.utc)
    counts = ResultRetentionService(db).count_due(
        institution.id, effective_periods(institution), now
    )
    return _to_out(institution, counts, now)


@router.post("/preview", response_model=RetentionPreviewOut)
def preview_result_retention(
    body: RetentionPeriodsIn,
    request: Request,
    institution_id: int | None = Query(default=None),
    current_user: User = Depends(require_permission("manage_settings")),
    db: Session = Depends(get_db),
) -> RetentionPreviewOut:
    """How many submissions the given periods would affect. Changes nothing."""
    locale = get_request_locale(request, current_user)
    institution = _load_institution(
        db, current_user, institution_id, locale, lock=False
    )
    periods = _periods(body, locale)
    counts = ResultRetentionService(db).count_due(
        institution.id, periods, datetime.now(timezone.utc)
    )
    return RetentionPreviewOut(
        shortens=periods.shortens(effective_periods(institution)),
        answers_due=counts.answers,
        results_due=counts.results,
    )


@router.put("", response_model=RetentionOut)
def update_result_retention(
    body: RetentionUpdateIn,
    request: Request,
    institution_id: int | None = Query(default=None),
    current_user: User = Depends(require_permission("manage_settings")),
    db: Session = Depends(get_db),
) -> RetentionOut:
    """Change the periods. A shortening postpones deletion by 30 days."""
    locale = get_request_locale(request, current_user)
    institution = _load_institution(db, current_user, institution_id, locale, lock=True)
    periods = _periods(body, locale)
    before = effective_periods(institution)
    if periods.shortens(before) and not body.confirm_shortening:
        raise api_error(409, "result_retention_confirmation_required", locale)

    now = datetime.now(timezone.utc)
    service = ResultRetentionService(db)
    service.apply_periods(institution, periods, now)
    counts = service.count_due(institution.id, periods, now)
    starts = institution.retention_active_from
    # Same transaction: a changed period must not exist without its trail.
    entry = AuditService.log_action(
        db,
        action=AuditService.ACTION_UPDATE_RESULT_RETENTION,
        user_id=current_user.id,
        resource_type=AuditService.RESOURCE_INSTITUTION,
        resource_id=str(institution.id),
        additional_data={
            "answer_retention_days": [before.answer_days, periods.answer_days],
            "grade_retention_days": [before.grade_days, periods.grade_days],
            "active_from": starts.isoformat() if starts else None,
            "answers_due": counts.answers,
            "results_due": counts.results,
        },
        request=request,
        commit=True,
    )
    if entry is None:
        logger.error("Retention change refused: audit entry could not be written")
        raise api_error(503, "result_retention_save_failed", locale)
    db.refresh(institution)
    return _to_out(institution, counts, now)
