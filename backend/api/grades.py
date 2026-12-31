"""Review-Queue + Grade-Aktionen API (Spec 6.4 / TF-334).

Endpoints:

* ``GET  /api/v1/exams/{exam_id}/review-queue`` — Liste aller offenen
  ``proposed``-Grades für offene Fragen, optional gefiltert.
* ``POST /api/v1/grades/{id}/approve`` — Lehrperson übernimmt Vorschlag.
* ``POST /api/v1/grades/{id}/override`` — Lehrperson überschreibt.
* ``POST /api/v1/grades/{id}/regrade`` — KI-Bewertung einer einzelnen
  Antwort wiederholen (EXAMCRAFT-330).
* ``POST /api/v1/grades/bulk-approve`` — nur ausdrücklich ausgewählte
  ``grade_ids``; ``confidence_min`` ist ein Zusatzfilter (mindestens 0.5).

Multi-Tenancy: jede Route filtert über ``Attempt.institution_id`` und
über das Exam zur Institution. RBAC: ``submissions:read`` zum Lesen,
``submissions:grade`` zum Ändern.

Sortierung der Review-Queue: niedrigste Konfidenz zuerst (Spec 6.4 —
"Vorschläge mit niedrigster Konfidenz zuerst, damit Lehrperson dort
ansetzt, wo Claude unsicher ist").

Kein ``from __future__ import annotations``: FastAPI/Pydantic v2
braucht Runtime-Typen für die OpenAPI-Generierung.
"""

import logging
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from database import get_db
from enums import GradeStatus
from models.auth import User
from models.exam import Exam, ExamQuestion
from models.question_review import QuestionReview
from models.question_version import QuestionVersion
from services.pinned_version import pinned_column
from models.student import Student
from models.submission import (
    Attempt,
    AttemptAnswer,
    Grade,
    Submission,
)
from services.auswertung_quotas import (
    assert_llm_grading_allowed,
    assert_review_bulk_allowed,
)
from services.grading.llm_grader import is_llm_failure_rationale
from services.grading_service import (
    BULK_APPROVE_MIN_CONFIDENCE,
    GradeNotFoundError,
    GradesNotViewedError,
    GradingService,
    QuestionVersionChangedError,
)
from utils.auth_utils import require_permission
from errors import AppHTTPException, api_error
from services.result_retention_service import question_has_purged_answers
from services.translation_service import DEFAULT_LOCALE, get_request_locale


logger = logging.getLogger(__name__)


_STRICT_OUT = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class ReviewQueueItemOut(BaseModel):
    """Eintrag der Review-Queue: alles, was die Lehrperson zur
    Bewertungs-Entscheidung in einem Klick braucht."""

    model_config = _STRICT_OUT

    grade_id: int
    submission_id: int
    student_id: int
    student_external_id: str
    student_display_name: str | None = None
    exam_question_id: int
    question_id: int
    question_text: str
    correct_answer: str | None = None
    explanation: str | None = None
    given_answer: str | None = None
    # EXAMCRAFT-301: answer contents deleted after the retention period.
    answers_purged: bool = False
    points_awarded: float
    points_max: float
    confidence: float | None = None
    rationale: str | None = None
    matched_aspects: list[str] = Field(default_factory=list)
    missing_aspects: list[str] = Field(default_factory=list)
    status: GradeStatus
    # EXAMCRAFT-49: the current user has viewed this proposal (bulk approval
    # only accepts viewed grades).
    viewed: bool = False
    # EXAMCRAFT-330: the model call failed; the 0 points are a placeholder, not
    # an assessment. The UI offers "repeat AI grading" prominently.
    grading_failed: bool = False


class ReviewQueueOut(BaseModel):
    model_config = _STRICT_OUT

    items: list[ReviewQueueItemOut]
    total: int


class GradeActionOut(BaseModel):
    """Antwort nach approve/override + bulk-approve-Einzeleintrag."""

    model_config = _STRICT_OUT

    id: int
    points_awarded: float
    points_max: float
    status: GradeStatus
    reviewer_id: int | None = None
    reviewer_note: str | None = None
    reviewed_at: datetime | None = None


class GradeRegradeOut(BaseModel):
    """Antwort von POST /grades/{id}/regrade."""

    model_config = _STRICT_OUT

    id: int
    points_awarded: float
    points_max: float
    status: GradeStatus
    # True when the repeated model call failed again: the previous grade stays.
    llm_failed: bool = False


class MarkViewedIn(BaseModel):
    """Request-Body für POST /grades/mark-viewed (EXAMCRAFT-49)."""

    model_config = ConfigDict(extra="forbid")

    exam_id: int
    grade_ids: list[int] = Field(min_length=1, max_length=200)


class MarkViewedOut(BaseModel):
    model_config = _STRICT_OUT

    viewed_count: int


class OverrideGradeIn(BaseModel):
    """Request-Body für POST /grades/{id}/override."""

    model_config = ConfigDict(extra="forbid")

    points_awarded: float = Field(ge=0)
    reviewer_note: str | None = None


class BulkApproveIn(BaseModel):
    """Request-Body für POST /grades/bulk-approve.

    EXAMCRAFT-49 (Entscheid 2026-12-13): Bulk approval is restricted, not
    removed. It applies only to grades the teacher selected explicitly
    (``grade_ids``); a confidence threshold alone never approves anything
    (Spec 6.4: no auto-approve). ``confidence_min`` is an optional extra guard
    on the selection and must not be below ``BULK_APPROVE_MIN_CONFIDENCE``.
    """

    model_config = ConfigDict(extra="forbid")

    exam_id: int
    grade_ids: list[int] = Field(min_length=1)
    confidence_min: float | None = Field(
        default=None, ge=BULK_APPROVE_MIN_CONFIDENCE, le=1
    )


class BulkApproveOut(BaseModel):
    model_config = _STRICT_OUT

    approved_count: int
    grade_ids: list[int]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ensure_exam_for_user(
    *, db: Session, user: User, exam_id: int, locale: str = DEFAULT_LOCALE
) -> Exam:
    """Multi-Tenancy-Check; 404 statt 403, damit Tenant A nicht
    erfahren kann, ob exam_id von Tenant B existiert.
    """
    exam = (
        db.query(Exam)
        .filter(
            Exam.id == exam_id,
            Exam.institution_id == user.institution_id,
        )
        .one_or_none()
    )
    if exam is None:
        raise api_error(404, "grades_exam_not_found", locale)
    return exam


def _load_grade_for_user(
    *, db: Session, user: User, grade_id: int, locale: str = DEFAULT_LOCALE
) -> Grade:
    """Lädt einen Grade und prüft, dass er zur Institution des Users
    gehört. Walk: Grade -> AttemptAnswer -> Attempt -> institution_id."""
    row = (
        db.query(Grade)
        .join(AttemptAnswer, AttemptAnswer.id == Grade.attempt_answer_id)
        .join(Attempt, Attempt.id == AttemptAnswer.attempt_id)
        .filter(
            Grade.id == grade_id,
            Attempt.institution_id == user.institution_id,
        )
        .one_or_none()
    )
    if row is None:
        raise api_error(404, "grades_not_found", locale)
    return row


def _grade_to_action_out(grade: Grade) -> GradeActionOut:
    return GradeActionOut(
        id=grade.id,
        points_awarded=grade.points_awarded,
        points_max=grade.points_max,
        status=GradeStatus(grade.status),
        reviewer_id=grade.reviewer_id,
        reviewer_note=grade.reviewer_note,
        reviewed_at=grade.reviewed_at,
    )


# ---------------------------------------------------------------------------
# Review-Queue
# ---------------------------------------------------------------------------


# Handlers that write grades are plain ``def``: FastAPI runs them in the
# threadpool, so neither a model call nor waiting for a row lock stops the event
# loop. An error raised while rows are locked rolls back first: the ``get_db``
# cleanup needs the loop (EXAMCRAFT-433, EXAMCRAFT-439).
router_grades = APIRouter(prefix="/api/v1/grades", tags=["Grades"])
router_exams_review_queue = APIRouter(prefix="/api/v1/exams", tags=["Grades"])


@router_exams_review_queue.get("/{exam_id}/review-queue", response_model=ReviewQueueOut)
async def get_review_queue(
    request: Request,
    exam_id: int,
    confidence_min: float | None = Query(default=None, ge=0, le=1),
    confidence_max: float | None = Query(default=None, ge=0, le=1),
    question_id: int | None = Query(default=None),
    student_id: int | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(require_permission("submissions:read")),
    db: Session = Depends(get_db),
) -> ReviewQueueOut:
    """Liste aller ``status='proposed'``-Grades für ``open_ended``-
    Antworten dieser Prüfung, sortiert nach Konfidenz aufsteigend.

    Konfidenz ``NULL`` (Stub-Outcomes ohne LLM-Bewertung) zählt als
    "niedrigste Konfidenz" und wird ans Ende sortiert? Nein — andersrum:
    NULL bedeutet "niemand hat sich Gedanken gemacht", also vorne.
    Postgres ``NULLS FIRST`` mit Default-ASC liefert genau das.
    """
    locale = get_request_locale(request, current_user)
    _ensure_exam_for_user(db=db, user=current_user, exam_id=exam_id, locale=locale)
    if (
        confidence_min is not None
        and confidence_max is not None
        and confidence_min > confidence_max
    ):
        raise api_error(400, "grades_confidence_range_invalid", locale)

    query = (
        db.query(
            Grade,
            AttemptAnswer,
            Attempt,
            Submission,
            Student,
            ExamQuestion,
            QuestionReview,
            QuestionVersion,
        )
        .join(AttemptAnswer, AttemptAnswer.id == Grade.attempt_answer_id)
        .join(Attempt, Attempt.id == AttemptAnswer.attempt_id)
        .join(Submission, Submission.id == Attempt.submission_id)
        .join(Student, Student.id == Submission.student_id)
        .join(ExamQuestion, ExamQuestion.id == AttemptAnswer.exam_question_id)
        .join(QuestionReview, QuestionReview.id == ExamQuestion.question_id)
        .join(QuestionVersion, QuestionVersion.id == ExamQuestion.question_version_id)
        .filter(
            Submission.exam_id == exam_id,
            Attempt.institution_id == current_user.institution_id,
            Grade.status == GradeStatus.PROPOSED.value,
            pinned_column("question_type") == "open_ended",
        )
    )

    if confidence_min is not None:
        query = query.filter(Grade.llm_confidence >= confidence_min)
    if confidence_max is not None:
        query = query.filter(Grade.llm_confidence <= confidence_max)
    if question_id is not None:
        query = query.filter(ExamQuestion.id == question_id)
    if student_id is not None:
        query = query.filter(Student.id == student_id)

    total = query.with_entities(Grade.id).count()
    rows = (
        query.order_by(Grade.llm_confidence.asc().nullsfirst(), Grade.id)
        .offset(offset)
        .limit(limit)
        .all()
    )

    items = [
        ReviewQueueItemOut(
            grade_id=g.id,
            submission_id=submission.id,
            student_id=student.id,
            student_external_id=student.external_id,
            student_display_name=student.display_name,
            exam_question_id=eq.id,
            question_id=qr.id,
            # EXAMCRAFT-199: content of the pinned version.
            question_text=qv.question_text,
            correct_answer=qv.correct_answer,
            explanation=qv.explanation,
            given_answer=ans.given_answer,
            answers_purged=attempt.answers_purged_at is not None,
            points_awarded=g.points_awarded,
            points_max=g.points_max,
            confidence=g.llm_confidence,
            rationale=g.llm_rationale,
            matched_aspects=list(g.llm_matched_aspects or []),
            missing_aspects=list(g.llm_missing_aspects or []),
            status=GradeStatus(g.status),
            viewed=g.viewed_at is not None and g.viewed_by == current_user.id,
            grading_failed=is_llm_failure_rationale(g.llm_rationale, g.llm_confidence),
        )
        for (g, ans, attempt, submission, student, eq, qr, qv) in rows
    ]
    return ReviewQueueOut(items=items, total=total)


# ---------------------------------------------------------------------------
# Single-grade actions
# ---------------------------------------------------------------------------


@router_grades.post("/{grade_id}/approve", response_model=GradeActionOut)
def approve_grade(
    request: Request,
    grade_id: int,
    current_user: User = Depends(require_permission("submissions:grade")),
    db: Session = Depends(get_db),
) -> GradeActionOut:
    """Lehrperson übernimmt LLM-Vorschlag → ``status=approved``."""
    locale = get_request_locale(request, current_user)
    _load_grade_for_user(db=db, user=current_user, grade_id=grade_id, locale=locale)
    try:
        grade = GradingService(db).approve_grade(
            grade_id=grade_id, reviewer_id=current_user.id
        )
    except GradeNotFoundError as exc:
        # The service text names internal ids and is German-only; it goes to
        # the log, the client gets the translated sentence for the code.
        logger.warning("approve_grade rejected: grade_id=%s: %s", grade_id, exc)
        raise api_error(404, "grades_approve_failed", locale) from exc
    db.commit()
    db.refresh(grade)
    return _grade_to_action_out(grade)


@router_grades.post("/{grade_id}/override", response_model=GradeActionOut)
def override_grade(
    request: Request,
    grade_id: int,
    payload: OverrideGradeIn,
    current_user: User = Depends(require_permission("submissions:grade")),
    db: Session = Depends(get_db),
) -> GradeActionOut:
    """Lehrperson überschreibt → ``status=manual_override``.

    Funktioniert auf jedem Grade-Typ (auch MC/W-F), siehe Spec 7.3 —
    "MC/W-F-Antworten haben einen 'Manuell überstimmen'-Button".
    """
    locale = get_request_locale(request, current_user)
    _load_grade_for_user(db=db, user=current_user, grade_id=grade_id, locale=locale)
    try:
        grade = GradingService(db).override_grade(
            grade_id=grade_id,
            reviewer_id=current_user.id,
            points_awarded=payload.points_awarded,
            reviewer_note=payload.reviewer_note,
        )
    except GradeNotFoundError as exc:
        logger.warning("override_grade rejected: grade_id=%s: %s", grade_id, exc)
        raise api_error(404, "grades_override_not_found", locale) from exc
    except ValueError as exc:
        db.rollback()
        logger.warning("override_grade rejected: grade_id=%s: %s", grade_id, exc)
        raise api_error(422, "grades_override_invalid", locale) from exc
    db.commit()
    db.refresh(grade)
    return _grade_to_action_out(grade)


@router_grades.post("/{grade_id}/regrade", response_model=GradeRegradeOut)
def regrade_grade(
    request: Request,
    grade_id: int,
    current_user: User = Depends(require_permission("submissions:grade")),
    db: Session = Depends(get_db),
) -> GradeRegradeOut:
    """Wiederholt die KI-Bewertung genau dieser Antwort (EXAMCRAFT-330).

    Anders als ``/exams/{id}/questions/{eq}/regrade`` bleibt jede andere
    Antwort der Frage unberührt. ``manual_override`` wird nie überschrieben,
    und nur offene Fragen (KI-Bewertung) sind zulässig. Schlägt der Modellaufruf
    erneut fehl, bleibt die Bewertung unverändert stehen (``llm_failed=true``),
    auch eine bereits freigegebene. Bewusst ein synchroner Handler: der
    Modellaufruf blockiert und läuft so im Threadpool statt im Event-Loop.
    """
    locale = get_request_locale(request, current_user)
    grade = _load_grade_for_user(
        db=db, user=current_user, grade_id=grade_id, locale=locale
    )
    row: tuple[Any, ...] | None = (
        db.query(
            AttemptAnswer.id,
            AttemptAnswer.exam_question_id,
            Submission.exam_id,
            pinned_column("question_type"),
            QuestionVersion.correct_answer,
            Attempt.answers_purged_at,
        )
        .join(Attempt, Attempt.id == AttemptAnswer.attempt_id)
        .join(Submission, Submission.id == Attempt.submission_id)
        .join(ExamQuestion, ExamQuestion.id == AttemptAnswer.exam_question_id)
        .join(QuestionVersion, QuestionVersion.id == ExamQuestion.question_version_id)
        .filter(AttemptAnswer.id == grade.attempt_answer_id)
        .one_or_none()
    )
    if row is None:
        raise api_error(404, "grades_not_found", locale)
    answer_id, exam_question_id, exam_id, question_type, reference, purged_at = row

    _ensure_exam_for_user(db=db, user=current_user, exam_id=exam_id, locale=locale)
    if question_type != "open_ended":
        raise api_error(422, "grades_regrade_not_open_ended", locale)
    if purged_at is not None:
        # Graded again, the emptied answer would count as handed in blank.
        raise api_error(409, "exams_regrade_answers_purged", locale)
    if not (reference or "").strip():
        # Nothing to grade against: a regrade would only produce another stub.
        raise api_error(422, "grades_regrade_no_reference_answer", locale)
    if grade.status == GradeStatus.MANUAL_OVERRIDE.value:
        raise api_error(409, "grades_regrade_manual_override", locale)
    assert_llm_grading_allowed(
        db=db, user=current_user, exam_id=exam_id, exam_question_id=exam_question_id
    )

    failed_answer_ids: list[int] = []
    try:
        regraded = GradingService(db).regrade_after_correct_answer_update(
            exam_question_id=exam_question_id,
            triggered_by=current_user.id,
            strict=True,
            only_answer_ids={answer_id},
            failed_answer_ids=failed_answer_ids,
            demote_on_failure=False,
        )
        if regraded == 0 and not failed_answer_ids:
            # Nothing happened: emptied or manually overridden in the meantime.
            db.rollback()
            if question_has_purged_answers(db, exam_question_id, answer_id):
                raise api_error(409, "exams_regrade_answers_purged", locale)
            raise api_error(409, "grades_regrade_manual_override", locale)
        db.commit()
    except AppHTTPException:
        raise
    except QuestionVersionChangedError as exc:
        db.rollback()
        raise api_error(409, "exams_repin_job_running", locale) from exc
    except Exception:
        db.rollback()
        logger.exception("regrade_grade failed: grade_id=%s", grade_id)
        raise api_error(500, "grades_regrade_failed", locale)
    db.refresh(grade)
    return GradeRegradeOut(
        id=grade.id,
        points_awarded=grade.points_awarded,
        points_max=grade.points_max,
        status=GradeStatus(grade.status),
        llm_failed=bool(failed_answer_ids),
    )


@router_grades.post("/mark-viewed", response_model=MarkViewedOut)
def mark_viewed(
    request: Request,
    payload: MarkViewedIn,
    current_user: User = Depends(require_permission("submissions:grade")),
    db: Session = Depends(get_db),
) -> MarkViewedOut:
    """Belegt, dass die Lehrperson diese Vorschläge angesehen hat.

    Voraussetzung für die Sammelfreigabe (EXAMCRAFT-49). Fremde oder nicht
    mehr offene IDs werden stillschweigend übergangen (kein Tenant-Oracle).
    """
    locale = get_request_locale(request, current_user)
    _ensure_exam_for_user(
        db=db, user=current_user, exam_id=payload.exam_id, locale=locale
    )
    count = GradingService(db).mark_viewed(
        reviewer_id=current_user.id,
        institution_id=current_user.institution_id,
        exam_id=payload.exam_id,
        grade_ids=payload.grade_ids,
    )
    db.commit()
    return MarkViewedOut(viewed_count=count)


@router_grades.post("/bulk-approve", response_model=BulkApproveOut)
def bulk_approve(
    request: Request,
    payload: BulkApproveIn,
    current_user: User = Depends(require_permission("submissions:grade")),
    db: Session = Depends(get_db),
) -> BulkApproveOut:
    """Bulk-Approve.

    Multi-Tenancy: ``institution_id=current_user.institution_id`` ist
    Pflicht-Filter im Service — Tenant A kann selbst mit gefälschten
    Grade-IDs keine Grades von Tenant B approven.

    Tier-Gate: erst ab Professional. 402 mit ``error_code`` für den
    i18n-Banner, vor dem Exam-Lookup.
    """
    locale = get_request_locale(request, current_user)
    assert_review_bulk_allowed(current_user)
    _ensure_exam_for_user(
        db=db, user=current_user, exam_id=payload.exam_id, locale=locale
    )
    try:
        approved = GradingService(db).bulk_approve(
            reviewer_id=current_user.id,
            institution_id=current_user.institution_id,
            exam_id=payload.exam_id,
            grade_ids=payload.grade_ids,
            confidence_min=payload.confidence_min,
        )
    except GradesNotViewedError as exc:
        db.rollback()
        logger.warning(
            "bulk_approve rejected (not viewed): exam_id=%s: %s", payload.exam_id, exc
        )
        raise api_error(409, "grades_bulk_approve_not_viewed", locale) from exc
    except ValueError as exc:
        logger.warning("bulk_approve rejected: exam_id=%s: %s", payload.exam_id, exc)
        raise api_error(422, "grades_bulk_approve_invalid", locale) from exc
    db.commit()
    return BulkApproveOut(
        approved_count=len(approved),
        grade_ids=[g.id for g in approved],
    )


# ---------------------------------------------------------------------------
# Re-Grading-Trigger (Spec 6.6)
# ---------------------------------------------------------------------------


class RegradeQuestionOut(BaseModel):
    model_config = _STRICT_OUT

    exam_question_id: int
    regraded_count: int


@router_exams_review_queue.post(
    "/{exam_id}/questions/{exam_question_id}/regrade",
    response_model=RegradeQuestionOut,
)
def regrade_question(
    request: Request,
    exam_id: int,
    exam_question_id: int,
    current_user: User = Depends(require_permission("submissions:grade")),
    db: Session = Depends(get_db),
) -> RegradeQuestionOut:
    """Setzt alle proposed/approved-Grades der Frage zurück und re-gradet.

    ``manual_override`` bleibt unverändert (Spec 6.6). Multi-Tenant
    via Exam-Lookup, der die institution_id prüft, plus Verify, dass
    die ExamQuestion zu diesem Exam gehört.
    """
    locale = get_request_locale(request, current_user)
    _ensure_exam_for_user(db=db, user=current_user, exam_id=exam_id, locale=locale)
    assert_llm_grading_allowed(
        db=db, user=current_user, exam_id=exam_id, exam_question_id=exam_question_id
    )

    eq_row: tuple[Any, ...] | None = (
        db.query(ExamQuestion.id)
        .filter(ExamQuestion.id == exam_question_id, ExamQuestion.exam_id == exam_id)
        .one_or_none()
    )
    if eq_row is None:
        raise api_error(404, "grades_question_not_found", locale)
    if question_has_purged_answers(db, exam_question_id):
        raise api_error(409, "exams_regrade_answers_purged", locale)

    try:
        count = GradingService(db).regrade_after_correct_answer_update(
            exam_question_id=exam_question_id,
            triggered_by=current_user.id,
        )
        # The model calls take minutes: the retention run may have emptied the
        # answers since the check above. From here on it skips our locked grades.
        if question_has_purged_answers(db, exam_question_id):
            db.rollback()
            raise api_error(409, "exams_regrade_answers_purged", locale)
        db.commit()
    except AppHTTPException:
        raise
    except QuestionVersionChangedError as exc:
        db.rollback()
        raise api_error(409, "exams_repin_job_running", locale) from exc
    except Exception:
        db.rollback()
        logger.exception(
            "regrade_question failed: exam_id=%s exam_question_id=%s",
            exam_id,
            exam_question_id,
        )
        raise api_error(500, "grades_regrade_failed", locale)
    return RegradeQuestionOut(exam_question_id=exam_question_id, regraded_count=count)
