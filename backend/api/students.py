"""Students API — Liste + Verlauf-Statistik (TF-336 Subarea B).

Endpoints:

* ``GET /api/v1/students``                — Stammdaten-Liste mit Filter
* ``POST /api/v1/students``               — von Hand erfassen (EXAMCRAFT-402)
* ``GET /api/v1/students/{id}``           — Detail (Klassen, Submission-Count)
* ``PATCH /api/v1/students/{id}``         — Kennung/Name korrigieren (EXAMCRAFT-408)
* ``DELETE /api/v1/students/{id}``        — löschen, sofern nichts daran hängt
* ``GET /api/v1/students/{id}/stats``     — Cross-Exam-Verlauf
* ``GET /api/v1/students/erasure-candidates`` — Suche für die Löschung auf Verlangen
* ``GET /api/v1/students/{id}/erasure``   — Vorschau dazu (EXAMCRAFT-410)
* ``POST /api/v1/students/{id}/erasure``  — Person samt allen Daten löschen
* ``GET /api/v1/students/{id}/merge``     — Vorschau zum Zusammenführen
* ``POST /api/v1/students/{id}/merge``    — einen zweiten Eintrag derselben Person
  übernehmen und löschen (EXAMCRAFT-409)
* ``POST /api/v1/students/former-names/search`` — bei wem ist ein früherer Name
  gespeichert (EXAMCRAFT-471)
* ``POST /api/v1/students/{id}/former-names/remove`` — ihn dort entfernen

Multi-Tenancy: jeder Endpoint filtert auf ``current_user.institution_id``.
RBAC: ``students:manage`` — gemäss Spec ist die Stammdatenpflege
ausschliesslich Admin-Aufgabe. Ausnahme: Zum Anlegen genügt auch
``portfolio_assessments:manage``, denn eine Portfolio-Bewertung braucht eine
Person. Lesen dürfen Inhaber dieser Berechtigung hier weiterhin nichts.
Die Löschung auf Verlangen und das Entfernen früherer Namen stehen zudem dem Inhaber einer persönlichen
Institution offen, siehe ``_may_erase``.

Note: kein ``from __future__ import annotations`` (FastAPI/Pydantic
brauchen reale Typen für die OpenAPI-Generierung).
"""

import logging
from datetime import date, datetime

from typing import Annotated, Literal

from fastapi import APIRouter, Cookie, Depends, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import delete, func as sa_func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from config.logging_setup import describe_without_message
from database import get_db
from models.auth import User
from models.exam import Exam
from models.student import Student, StudentClass, StudentClassMembership
from models.submission import Submission
from services.audit_service import AuditService
from services.auswertung_quotas import assert_class_history_allowed
from services.statistics_service import StatisticsService
from services import session_service, student_erasure, student_merge
from services.student_correction import (
    find_by_former_identifier,
    former_identifiers_column,
    remove_from_attempts,
    rekey_attempts,
    remove_from_push_logs,
    with_former_identifiers,
    without_literals,
    without_values,
)
from services.student_erasure import (
    CHANGE_LOCK_TIMEOUT as _CHANGE_LOCK_TIMEOUT,
    count_linked_rows as _count_linked_rows,
)
from errors import api_error
from services.translation_service import DEFAULT_LOCALE, get_request_locale
from utils.auth_utils import (
    block_during_impersonation,
    get_current_user,
    require_any_permission,
    require_permission,
)
from utils.question_query import escape_like


logger = logging.getLogger(__name__)

_CREATE_LOCK_TIMEOUT = "3s"
_LOCK_NOT_AVAILABLE = "55P03"


_STRICT_OUT = ConfigDict(extra="forbid")


router = APIRouter(prefix="/api/v1/students", tags=["Students"])


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class StudentClassRefOut(BaseModel):
    model_config = _STRICT_OUT

    class_id: int
    class_name: str


class StudentCreateIn(BaseModel):
    """Identifier and optional name of a student entered by hand.

    ``str_strip_whitespace`` is the only normalisation, as in the import
    (``import_drivers.payloads.StudentRef``). Both sides must stay equal: the
    import finds a student by the exact ``external_id``, so lower-casing here
    alone would create a second row for the same person.

    PostgreSQL rejects NUL in text, hence the pattern.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    external_id: str = Field(min_length=1, max_length=255, pattern=r"^[^\x00]*$")
    display_name: str | None = Field(
        default=None, max_length=255, pattern=r"^[^\x00]*$"
    )

    @field_validator("display_name")
    @classmethod
    def _blank_name_is_none(cls, value: str | None) -> str | None:
        return value or None


class StudentUpdateIn(StudentCreateIn):
    """Same rules as on creation; a field left out stays unchanged."""

    # The default is never applied: only ``model_fields_set`` is read. An
    # explicit null is rejected, because the type stays ``str``.
    external_id: str = Field(
        default="", min_length=1, max_length=255, pattern=r"^[^\x00]*$"
    )
    # Previous values, as shown to the user, that never belonged to this person.
    # They are not kept. Values and not a flag: after a lost answer or a faster
    # colleague, the row no longer holds what the user meant.
    mistaken_values: list[
        Annotated[str, Field(min_length=1, max_length=255, pattern=r"^[^\x00]*$")]
    ] = Field(default_factory=list, max_length=2)


class FormerNameIn(BaseModel):
    """In the body, because URLs end up in logs."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=255, pattern=r"^[^\x00]*$")


class StudentOut(BaseModel):
    model_config = _STRICT_OUT

    id: int
    external_id: str
    display_name: str | None
    classes: list[StudentClassRefOut]


class StudentListItemOut(BaseModel):
    model_config = _STRICT_OUT

    id: int
    external_id: str
    display_name: str | None
    submission_count: int
    avg_percentage: float | None
    classes: list[StudentClassRefOut]


class StudentListOut(BaseModel):
    model_config = _STRICT_OUT

    items: list[StudentListItemOut]
    total: int
    limit: int
    offset: int


class StudentDetailOut(BaseModel):
    model_config = _STRICT_OUT

    id: int
    external_id: str
    display_name: str | None
    created_at: datetime
    updated_at: datetime
    submission_count: int
    classes: list[StudentClassRefOut]


class StudentSubmissionRecordOut(BaseModel):
    model_config = _STRICT_OUT

    submission_id: int
    exam_id: int
    exam_title: str
    exam_date: date | None
    percentage: float
    grade_status: str


class TopicAggregateOut(BaseModel):
    model_config = _STRICT_OUT

    topic: str
    points_awarded: float
    points_max: float
    percentage: float


class StudentHistoryStatsOut(BaseModel):
    model_config = _STRICT_OUT

    student_id: int
    external_id: str
    display_name: str | None
    submission_count: int
    avg_percentage: float | None
    submissions: list[StudentSubmissionRecordOut]
    # Bloom levels travel as string keys for JSON; clients cast as needed.
    bloom_mix: dict[str, int]
    topic_heatmap: list[TopicAggregateOut]
    classes: list[StudentClassRefOut]


class ErasureCandidateOut(BaseModel):
    model_config = _STRICT_OUT

    id: int
    external_id: str
    display_name: str | None


class ErasurePreviewOut(ErasureCandidateOut):
    """The person and how much will be deleted with them."""

    results: int
    classes: int
    # Reported by other tiers, see ``student_erasure.register_linked_data``.
    assessments: int = 0
    documents: int = 0


class ErasureIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    # Typed by the user, compared with the stored identifier.
    external_id: str = Field(min_length=1, max_length=255)
    # No duty to keep the grades, or they are archived elsewhere.
    retention_confirmed: Literal[True]


class MergePreviewOut(BaseModel):
    """What the duplicate brings along, and what stands in the way."""

    model_config = _STRICT_OUT

    student: ErasureCandidateOut
    duplicate: ErasureCandidateOut
    results: int
    classes: int
    # Reported by other tiers, see ``student_erasure.register_linked_data``.
    assessments: int = 0
    documents: int = 0
    # Exams in which both have results: merging is refused.
    shared_exams: list[str]
    # Both have results with deleted answers that a re-import could no longer
    # recognise: merging is refused.
    blocked_by_deleted_answers: bool


class MergeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    duplicate_id: int
    # Both entries as shown to the user: the merge cannot be undone. The names
    # are required too, ``null`` if there is none.
    external_id: str = Field(min_length=1, max_length=255)
    display_name: str | None = Field(max_length=255)
    duplicate_external_id: str = Field(min_length=1, max_length=255)
    duplicate_display_name: str | None = Field(max_length=255)
    # As in StudentUpdateIn: values that never belonged to this person.
    mistaken_values: list[
        Annotated[str, Field(min_length=1, max_length=255, pattern=r"^[^\x00]*$")]
    ] = Field(default_factory=list, max_length=2)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_require_manage = require_permission("students:manage")


async def _may_erase(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    """``students:manage``, or the only user of a personal institution.

    The owner of a personal institution is not an admin, and there is nobody
    else who could answer a request for erasure. With a second user it is
    unclear who the owner is, so the permission decides again.
    """
    institution = current_user.institution
    if institution is not None and institution.is_personal:
        users = db.query(User).filter(
            User.institution_id == institution.id, User.deleted_at.is_(None)
        )
        if users.count() == 1:
            return current_user
    return await _require_manage(current_user=current_user, db=db, request=request)


def _load_student_for_user(
    *, db: Session, user: User, student_id: int, locale: str = DEFAULT_LOCALE
) -> Student:
    student = (
        db.query(Student)
        .filter(
            Student.id == student_id,
            Student.institution_id == user.institution_id,
        )
        .one_or_none()
    )
    if student is None:
        raise api_error(404, "students_not_found", locale)
    return student


def _classes_for_students(
    db: Session, institution_id: int, student_ids: list[int]
) -> dict[int, list[tuple[int, str]]]:
    """Map student_id → list of ``(class_id, class_name)`` (one query)."""
    if not student_ids:
        return {}
    rows = (
        db.query(StudentClassMembership.student_id, StudentClass.id, StudentClass.name)
        .join(StudentClass, StudentClass.id == StudentClassMembership.class_id)
        .filter(
            StudentClassMembership.student_id.in_(student_ids),
            StudentClass.institution_id == institution_id,
        )
        .all()
    )
    out: dict[int, list[tuple[int, str]]] = {}
    for student_id, class_id, class_name in rows:
        out.setdefault(student_id, []).append((class_id, class_name))
    return out


def _is_lock_timeout(exc: Exception) -> bool:
    return getattr(getattr(exc, "orig", None), "pgcode", None) == _LOCK_NOT_AVAILABLE


def _insert_unless_taken(
    db: Session, institution_id: int, external_id: str, display_name: str | None = None
) -> int | None:
    """Id of the new row, or None if the institution has the identifier already."""
    values = without_literals(
        db, {"external_id": external_id, "display_name": display_name}
    )
    return db.execute(
        pg_insert(Student)
        .values(institution_id=institution_id, **values)
        .on_conflict_do_nothing(constraint="uq_students_institution_external")
        .returning(Student.id)
    ).scalar_one_or_none()


def _claim_external_id(db: Session, institution_id: int, external_id: str) -> bool:
    """Reserve the identifier for this transaction; False if it is taken.

    A plain UPDATE would report a duplicate as a database error that quotes the
    identifier, also in the log of the database server. ``ON CONFLICT`` exists
    for INSERT only, so a placeholder row is inserted and removed again. Until
    commit, others who want the same identifier wait for this transaction.
    """
    placeholder_id = _insert_unless_taken(db, institution_id, external_id)
    if placeholder_id is None:
        return False
    db.execute(delete(Student).where(Student.id == placeholder_id))
    return True


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("", response_model=StudentListOut)
async def list_students(
    search: str | None = Query(default=None, max_length=200),
    class_id: int | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(require_permission("students:manage")),
    db: Session = Depends(get_db),
) -> StudentListOut:
    """Liste der Studis (institutionsbezogen) mit optionalem Suchfilter
    auf ``external_id`` / ``display_name``."""
    base = db.query(Student).filter(
        Student.institution_id == current_user.institution_id
    )
    if search:
        like = f"%{escape_like(search.strip())}%"
        base = base.filter(
            or_(
                Student.external_id.ilike(like, escape="\\"),
                Student.display_name.ilike(like, escape="\\"),
            )
        )
    if class_id is not None:
        base = base.join(
            StudentClassMembership,
            StudentClassMembership.student_id == Student.id,
        ).filter(StudentClassMembership.class_id == class_id)

    total = base.with_entities(sa_func.count(Student.id)).scalar() or 0

    students = (
        base.order_by(Student.display_name.nullslast(), Student.external_id)
        .offset(offset)
        .limit(limit)
        .all()
    )
    student_ids = [s.id for s in students]

    submission_rows = (
        db.query(
            Submission.student_id,
            sa_func.count(Submission.id).label("submission_count"),
            sa_func.avg(Submission.percentage).label("avg_percentage"),
        )
        .join(Exam, Exam.id == Submission.exam_id)
        .filter(
            Submission.student_id.in_(student_ids),
            Exam.institution_id == current_user.institution_id,
        )
        .group_by(Submission.student_id)
        .all()
        if student_ids
        else []
    )
    aggs = {
        row.student_id: (int(row.submission_count or 0), float(row.avg_percentage or 0))
        for row in submission_rows
    }
    classes_by_student = _classes_for_students(
        db, current_user.institution_id, student_ids
    )

    items = []
    for s in students:
        sub_count, avg_pct = aggs.get(s.id, (0, None))
        items.append(
            StudentListItemOut(
                id=s.id,
                external_id=s.external_id,
                display_name=s.display_name,
                submission_count=sub_count,
                avg_percentage=avg_pct if sub_count > 0 else None,
                classes=[
                    StudentClassRefOut(class_id=cid, class_name=cname)
                    for cid, cname in classes_by_student.get(s.id, [])
                ],
            )
        )

    return StudentListOut(items=items, total=int(total), limit=limit, offset=offset)


# Before ``/{student_id}``, which would match the path.
@router.get("/erasure-candidates", response_model=list[ErasureCandidateOut])
def search_erasure_candidates(
    http_request: Request,
    search: str = Query(min_length=1, max_length=200),
    current_user: User = Depends(_may_erase),
    db: Session = Depends(get_db),
) -> list[ErasureCandidateOut]:
    """Up to 20 students by identifier or name, without results."""
    like = f"%{escape_like(search.strip())}%"
    query = (
        db.query(Student)
        .filter(
            Student.institution_id == current_user.institution_id,
            or_(
                Student.external_id.ilike(like, escape="\\"),
                Student.display_name.ilike(like, escape="\\"),
            ),
        )
        .order_by(Student.display_name.nullslast(), Student.external_id)
        .limit(20)
    )
    user_id = current_user.id
    locale = get_request_locale(http_request, current_user)
    try:
        students = query.all()
    except SQLAlchemyError as exc:
        # The message would contain the search term, i.e. a name.
        db.rollback()
        logger.error(
            "Searching students failed [user_id=%s]: %s",
            user_id,
            describe_without_message(exc),
        )
        raise api_error(500, "students_list_failed", locale) from None
    return [
        ErasureCandidateOut(
            id=s.id, external_id=s.external_id, display_name=s.display_name
        )
        for s in students
    ]


@router.post("/former-names/search", response_model=list[ErasureCandidateOut])
def search_former_name(
    body: FormerNameIn,
    http_request: Request,
    current_user: User = Depends(_may_erase),
    db: Session = Depends(get_db),
    _guard: None = Depends(block_during_impersonation),
) -> list[ErasureCandidateOut]:
    """Students for whom exactly this name is stored as a former one.

    The answer holds their current name and identifier only. Former names are
    not shown in the application (TOM section 5).
    """
    user_id = current_user.id
    locale = get_request_locale(http_request, current_user)
    try:
        ids = find_by_former_identifier(db, current_user.institution_id, body.name)
        students = (
            db.query(Student.id, Student.external_id, Student.display_name)
            .filter(Student.id.in_(ids))
            .order_by(Student.display_name.nullslast(), Student.external_id)
            .all()
        )
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error(
            "Searching a former name failed [user_id=%s]: %s",
            user_id,
            describe_without_message(exc),
        )
        raise api_error(500, "students_list_failed", locale) from None
    return [
        ErasureCandidateOut(
            id=s.id, external_id=s.external_id, display_name=s.display_name
        )
        for s in students
    ]


@router.post(
    "/{student_id}/former-names/remove", status_code=status.HTTP_204_NO_CONTENT
)
def remove_former_name(
    student_id: int,
    body: FormerNameIn,
    http_request: Request,
    current_user: User = Depends(_may_erase),
    db: Session = Depends(get_db),
    _guard: None = Depends(block_during_impersonation),
) -> None:
    """Forget a former name of this student; current name and results stay.

    Safe to repeat: without a match nothing changes and nothing is audited.
    Plain ``def``, because it may wait for a lock.
    """
    locale = get_request_locale(http_request, current_user)
    user_id = current_user.id
    institution_id = current_user.institution_id
    try:
        db.execute(text(f"SET LOCAL lock_timeout = '{_CHANGE_LOCK_TIMEOUT}'"))
        student = db.execute(
            select(Student.former_identifiers)
            .where(Student.id == student_id, Student.institution_id == institution_id)
            .with_for_update(key_share=True)
        ).one_or_none()
        if student is None:
            raise api_error(404, "students_not_found", locale)
        known = student.former_identifiers or []
        kept = without_values(known, [body.name])
        if kept != known:
            db.execute(
                update(Student)
                .where(Student.id == student_id)
                .values(former_identifiers_column(db, kept))
            )
        in_attempts = remove_from_attempts(db, student_id, [body.name])
        if kept != known or in_attempts:
            entry = AuditService.log_action(
                db=db,
                action=AuditService.ACTION_UPDATE_STUDENT,
                user_id=user_id,
                resource_type=AuditService.RESOURCE_STUDENT,
                resource_id=str(student_id),
                additional_data={"changed_fields": ["former_identifiers"]},
                request=http_request,
                commit=False,
            )
            if entry is None:
                # log_action has logged the cause and rolled back the change.
                raise api_error(500, "students_update_failed", locale)
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        if _is_lock_timeout(exc):
            raise api_error(409, "students_busy", locale) from None
        logger.error(
            "Removing a former name failed [user_id=%s, student_id=%s]: %s",
            user_id,
            student_id,
            describe_without_message(exc),
        )
        raise api_error(500, "students_update_failed", locale) from None


@router.post("", response_model=StudentOut, status_code=status.HTTP_201_CREATED)
def create_student(
    body: StudentCreateIn,
    http_request: Request,
    current_user: User = Depends(
        require_any_permission("students:manage", "portfolio_assessments:manage")
    ),
    db: Session = Depends(get_db),
) -> StudentOut:
    """Create a student in the caller's institution.

    409 if the identifier exists there already. ``ON CONFLICT DO NOTHING``
    decides that in the database, so two simultaneous requests cannot both
    succeed, and no database error quoting the identifier is raised or logged.

    Row and audit entry are committed together.

    The insert waits for an open transaction that has added the same identifier.
    A result import holds one until its grading is done, so the wait is limited,
    and this is a plain ``def`` to keep it off the event loop.
    """
    locale = get_request_locale(http_request, current_user)
    user_id = current_user.id
    institution_id = current_user.institution_id
    try:
        db.execute(text(f"SET LOCAL lock_timeout = '{_CREATE_LOCK_TIMEOUT}'"))
        student_id = _insert_unless_taken(
            db, institution_id, body.external_id, body.display_name
        )
        if student_id is not None:
            entry = AuditService.log_action(
                db=db,
                action=AuditService.ACTION_CREATE_STUDENT,
                user_id=user_id,
                resource_type=AuditService.RESOURCE_STUDENT,
                resource_id=str(student_id),
                request=http_request,
                commit=False,
            )
            if entry is None:
                # log_action has logged the cause and rolled back the insert.
                raise api_error(500, "students_create_failed", locale)
            db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        if _is_lock_timeout(exc):
            raise api_error(409, "students_external_id_busy", locale) from None
        # No message, and no exception chain: the message of a database error
        # contains the statement parameters, i.e. identifier and name.
        logger.error(
            "Creating a student failed [user_id=%s, institution_id=%s]: %s",
            user_id,
            institution_id,
            describe_without_message(exc),
        )
        raise api_error(500, "students_create_failed", locale) from None

    if student_id is None:
        raise api_error(409, "students_external_id_exists", locale)

    return StudentOut(
        id=student_id,
        external_id=body.external_id,
        display_name=body.display_name,
        classes=[],
    )


@router.get("/{student_id}", response_model=StudentDetailOut)
async def get_student(
    student_id: int,
    http_request: Request,
    current_user: User = Depends(require_permission("students:manage")),
    db: Session = Depends(get_db),
) -> StudentDetailOut:
    """Detail eines Studis: Klassen + Anzahl Submissions."""
    student = _load_student_for_user(
        db=db,
        user=current_user,
        student_id=student_id,
        locale=get_request_locale(http_request, current_user),
    )
    submission_count = (
        db.query(sa_func.count(Submission.id))
        .join(Exam, Exam.id == Submission.exam_id)
        .filter(
            Submission.student_id == student_id,
            Exam.institution_id == current_user.institution_id,
        )
        .scalar()
        or 0
    )
    classes_by_student = _classes_for_students(
        db, current_user.institution_id, [student_id]
    )
    return StudentDetailOut(
        id=student.id,
        external_id=student.external_id,
        display_name=student.display_name,
        created_at=student.created_at,
        updated_at=student.updated_at,
        submission_count=int(submission_count),
        classes=[
            StudentClassRefOut(class_id=cid, class_name=cname)
            for cid, cname in classes_by_student.get(student_id, [])
        ],
    )


@router.patch("/{student_id}", response_model=StudentOut)
def update_student(
    student_id: int,
    body: StudentUpdateIn,
    http_request: Request,
    current_user: User = Depends(require_permission("students:manage")),
    db: Session = Depends(get_db),
) -> StudentOut:
    """Correct identifier and name. Results and assessments stay linked.

    409 if the identifier is taken, or if another transaction, e.g. a running
    import, holds the row or the new identifier.
    Change and audit entry are committed together; without a change there is no
    audit entry. Plain ``def``, because it may wait for a lock.

    Replaced names are kept for redaction (EXAMCRAFT-417), except
    ``mistaken_values``. Those are also removed where an earlier correction
    stored them, even if nothing else changes.
    """
    locale = get_request_locale(http_request, current_user)
    user_id = current_user.id
    institution_id = current_user.institution_id
    if body.mistaken_values:
        # As for remove_former_name: cannot be undone.
        block_during_impersonation(http_request, current_user)
    requested = body.model_dump(include=body.model_fields_set - {"mistaken_values"})
    try:
        db.execute(text(f"SET LOCAL lock_timeout = '{_CHANGE_LOCK_TIMEOUT}'"))
        # A new identifier needs the full row lock, as the column is unique.
        # Taking it at once avoids an upgrade while an import holds the row. A
        # name alone does not conflict with new results of an import, only with
        # an import that is filling in a missing name of this student.
        current = db.execute(
            select(
                Student.external_id, Student.display_name, Student.former_identifiers
            )
            .where(Student.id == student_id, Student.institution_id == institution_id)
            .with_for_update(key_share="external_id" not in requested)
        ).one_or_none()
        if current is None:
            raise api_error(404, "students_not_found", locale)

        values = dict(current._mapping)
        known = values.pop("former_identifiers")
        changes = {k: v for k, v in requested.items() if v != values[k]}
        if "external_id" in changes and not _claim_external_id(
            db, institution_id, changes["external_id"]
        ):
            db.rollback()
            raise api_error(409, "students_external_id_exists", locale)
        columns = without_literals(db, changes)
        former = without_values(
            with_former_identifiers(known, (values[k] for k in changes)),
            body.mistaken_values,
        )
        if former != (known or []):
            columns.update(former_identifiers_column(db, former))
        if columns:
            db.execute(update(Student).where(Student.id == student_id).values(columns))
        if "external_id" in changes:
            rekey_attempts(
                db,
                student_id,
                old_external_id=values["external_id"],
                new_external_id=changes["external_id"],
            )
            remove_from_push_logs(db, institution_id, values["external_id"])
        # After rekey_attempts, which locks all attempts by id. Locking only some
        # of them first would break that order and could end in a deadlock.
        removed = bool(body.mistaken_values) and remove_from_attempts(
            db, student_id, body.mistaken_values
        )
        if columns or removed:
            entry = AuditService.log_action(
                db=db,
                action=AuditService.ACTION_UPDATE_STUDENT,
                user_id=user_id,
                resource_type=AuditService.RESOURCE_STUDENT,
                resource_id=str(student_id),
                additional_data={
                    "changed_fields": sorted(changes) or ["former_identifiers"],
                    **({"entered_by_mistake": True} if body.mistaken_values else {}),
                },
                request=http_request,
                commit=False,
            )
            if entry is None:
                # log_action has logged the cause and rolled back the change.
                raise api_error(500, "students_update_failed", locale)
        classes = _classes_for_students(db, institution_id, [student_id])
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        if _is_lock_timeout(exc):
            raise api_error(409, "students_busy", locale) from None
        # As in create_student: the message would contain identifier and name.
        logger.error(
            "Updating a student failed [user_id=%s, student_id=%s]: %s",
            user_id,
            student_id,
            describe_without_message(exc),
        )
        raise api_error(500, "students_update_failed", locale) from None

    return StudentOut(
        id=student_id,
        **{**values, **changes},
        classes=[
            StudentClassRefOut(class_id=cid, class_name=cname)
            for cid, cname in classes.get(student_id, [])
        ],
    )


@router.delete("/{student_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_student(
    student_id: int,
    http_request: Request,
    current_user: User = Depends(require_permission("students:manage")),
    db: Session = Depends(get_db),
) -> None:
    """Delete a student nothing refers to; class memberships go with it.

    The row is locked before the check. A new row referring to it needs a lock
    on it as well, so none can be added between check and deletion. Plain
    ``def``, because it may wait for a lock.
    """
    locale = get_request_locale(http_request, current_user)
    user_id = current_user.id
    institution_id = current_user.institution_id
    try:
        db.execute(text(f"SET LOCAL lock_timeout = '{_CHANGE_LOCK_TIMEOUT}'"))
        external_id = db.execute(
            select(Student.external_id)
            .where(Student.id == student_id, Student.institution_id == institution_id)
            .with_for_update()
        ).scalar_one_or_none()
        if external_id is None:
            raise api_error(404, "students_not_found", locale)

        linked = _count_linked_rows(db, student_id)
        if linked:
            db.rollback()
            results = linked.pop("submissions", 0)
            assessments = linked.pop("portfolio_assessments", 0)
            if linked:
                # ERROR: the log forwarder drops warnings, and only this entry
                # names the table.
                logger.error(
                    "Student %s not deleted, rows in other tables: %s",
                    student_id,
                    linked,
                )
            if results or assessments:
                raise api_error(
                    409,
                    "students_delete_blocked",
                    locale,
                    results=results,
                    assessments=assessments,
                )
            raise api_error(409, "students_delete_blocked_other", locale)

        # Not db.delete(): the ORM would delete submissions on its own.
        db.execute(delete(Student).where(Student.id == student_id))
        remove_from_push_logs(db, institution_id, external_id)
        entry = AuditService.log_action(
            db=db,
            action=AuditService.ACTION_DELETE_STUDENT,
            user_id=user_id,
            resource_type=AuditService.RESOURCE_STUDENT,
            resource_id=str(student_id),
            request=http_request,
            commit=False,
        )
        if entry is None:
            # log_action has logged the cause and rolled back the deletion.
            raise api_error(500, "students_delete_failed", locale)
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        if _is_lock_timeout(exc):
            raise api_error(409, "students_busy", locale) from None
        logger.error(
            "Deleting a student failed [user_id=%s, student_id=%s]: %s",
            user_id,
            student_id,
            describe_without_message(exc),
        )
        raise api_error(500, "students_delete_failed", locale) from None


def _reject_same_student(student_id: int, duplicate_id: int, locale: str) -> None:
    if student_id == duplicate_id:
        raise api_error(400, "students_merge_same_entry", locale)


@router.get("/{student_id}/merge", response_model=MergePreviewOut)
def preview_student_merge(
    student_id: int,
    http_request: Request,
    duplicate_id: int = Query(),
    current_user: User = Depends(_require_manage),
    db: Session = Depends(get_db),
) -> MergePreviewOut:
    """What the duplicate has, and what stands in the way of a merge."""
    locale = get_request_locale(http_request, current_user)
    _reject_same_student(student_id, duplicate_id, locale)
    student, duplicate = (
        _load_student_for_user(db=db, user=current_user, student_id=i, locale=locale)
        for i in (student_id, duplicate_id)
    )
    try:
        found = student_merge.preview(db, student_id, duplicate_id)
    except student_erasure.UnknownLinkedData:
        raise api_error(409, "students_merge_blocked_other", locale) from None
    return MergePreviewOut(
        student=ErasureCandidateOut(
            id=student.id,
            external_id=student.external_id,
            display_name=student.display_name,
        ),
        duplicate=ErasureCandidateOut(
            id=duplicate.id,
            external_id=duplicate.external_id,
            display_name=duplicate.display_name,
        ),
        shared_exams=found.shared_exams,
        blocked_by_deleted_answers=found.keys_of_both_fixed,
        **found.moved,
    )


@router.post("/{student_id}/merge", response_model=StudentOut)
def merge_students(
    student_id: int,
    body: MergeIn,
    http_request: Request,
    current_user: User = Depends(_require_manage),
    db: Session = Depends(get_db),
    _guard: None = Depends(block_during_impersonation),
) -> StudentOut:
    """Move everything of the duplicate to this student and delete the duplicate.

    Identifier and name of this student remain; a missing name is taken from the
    duplicate, unless it is marked as mistaken. The ``id`` in the answer may be that of the duplicate, see
    ``services.student_merge``. Cannot be undone. Merge and audit entry are
    committed together. Plain ``def``, because it waits for locks.
    """
    locale = get_request_locale(http_request, current_user)
    user_id = current_user.id
    institution_id = current_user.institution_id
    _reject_same_student(student_id, body.duplicate_id, locale)

    classes: dict[int, list[tuple[int, str]]] = {}

    def _before_commit(result: student_merge.MergeResult) -> None:
        # Read here: an error after the commit would look like a failed merge.
        classes.update(_classes_for_students(db, institution_id, [result.student_id]))
        entry = AuditService.log_action(
            db=db,
            action=AuditService.ACTION_MERGE_STUDENTS,
            user_id=user_id,
            resource_type=AuditService.RESOURCE_STUDENT,
            resource_id=str(result.student_id),
            additional_data={
                "removed_student_id": result.removed_student_id,
                **result.moved,
                **({"entered_by_mistake": True} if body.mistaken_values else {}),
            },
            request=http_request,
            commit=False,
        )
        if entry is None:
            # log_action has logged the cause and rolled back the merge.
            raise student_erasure.NotAudited

    try:
        result = student_merge.merge_students(
            db,
            institution_id=institution_id,
            student_id=student_id,
            external_id=body.external_id,
            display_name=body.display_name,
            duplicate_id=body.duplicate_id,
            duplicate_external_id=body.duplicate_external_id,
            duplicate_display_name=body.duplicate_display_name,
            mistaken_values=body.mistaken_values,
            on_merged=_before_commit,
        )
    except Exception as exc:
        db.rollback()
        if isinstance(exc, student_merge.StudentNotFound):
            raise api_error(404, "students_not_found", locale) from None
        if isinstance(exc, student_merge.EntriesChanged):
            raise api_error(409, "students_merge_changed", locale) from None
        if isinstance(exc, student_merge.SharedExams):
            raise api_error(
                409, "students_merge_shared_exams", locale, count=exc.count
            ) from None
        if isinstance(exc, student_merge.KeysOfBothFixed):
            raise api_error(409, "students_merge_deleted_answers", locale) from None
        if isinstance(exc, student_erasure.JobRunning):
            raise api_error(409, "students_merge_job_running", locale) from None
        if isinstance(exc, student_erasure.UnknownLinkedData):
            raise api_error(409, "students_merge_blocked_other", locale) from None
        if _is_lock_timeout(exc):
            raise api_error(409, "students_busy", locale) from None
        # As in create_student: the message could contain identifier and name.
        logger.error(
            "Merging two students failed [user_id=%s, student_id=%s, duplicate_id=%s]: %s",
            user_id,
            student_id,
            body.duplicate_id,
            describe_without_message(exc),
        )
        raise api_error(500, "students_merge_failed", locale) from None

    return StudentOut(
        id=result.student_id,
        external_id=body.external_id,
        display_name=result.display_name,
        classes=[
            StudentClassRefOut(class_id=cid, class_name=cname)
            for cid, cname in classes.get(result.student_id, [])
        ],
    )


@router.get("/{student_id}/erasure", response_model=ErasurePreviewOut)
def preview_student_erasure(
    student_id: int,
    http_request: Request,
    current_user: User = Depends(_may_erase),
    db: Session = Depends(get_db),
) -> ErasurePreviewOut:
    """What the erasure would delete."""
    locale = get_request_locale(http_request, current_user)
    student = _load_student_for_user(
        db=db, user=current_user, student_id=student_id, locale=locale
    )
    try:
        counts = student_erasure.preview(db, student_id)
    except student_erasure.UnknownLinkedData:
        raise api_error(409, "students_delete_blocked_other", locale) from None
    return ErasurePreviewOut(
        id=student.id,
        external_id=student.external_id,
        display_name=student.display_name,
        **counts,
    )


@router.post("/{student_id}/erasure", status_code=status.HTTP_204_NO_CONTENT)
def erase_student(
    student_id: int,
    body: ErasureIn,
    http_request: Request,
    current_user: User = Depends(_may_erase),
    db: Session = Depends(get_db),
    session_token: str | None = Cookie(
        default=None, alias=session_service.SESSION_COOKIE_NAME
    ),
    _guard: None = Depends(block_during_impersonation),
) -> None:
    """Delete a student with all results and assessments (Art. 17 GDPR).

    Needs a login at the identity provider within ``REAUTH_MAX_AGE``, otherwise
    403 ``auth_reauth_required``. Audited without identifier and name: the
    erasure, and every attempt that fails from the login check on, with the
    counts of what is gone already. After a failure the student still exists
    and the request can be repeated. Plain ``def``: it waits for locks and
    deletes files.
    """
    locale = get_request_locale(http_request, current_user)
    user_id = current_user.id
    institution_id = current_user.institution_id

    def _audit(*, commit: bool, **fields):
        return AuditService.log_action(
            db=db,
            action=AuditService.ACTION_ERASE_STUDENT,
            user_id=user_id,
            resource_type=AuditService.RESOURCE_STUDENT,
            resource_id=str(student_id),
            request=http_request,
            commit=commit,
            **fields,
        )

    def _refused(reason: str, deleted: dict[str, int] | None = None) -> None:
        db.rollback()
        _audit(
            commit=True,
            status=AuditService.STATUS_FAILURE,
            error_message=reason,
            additional_data={**deleted, "partial": True} if deleted else None,
        )

    def _erased(counts: dict[str, int]) -> None:
        entry = _audit(
            commit=False, additional_data={**counts, "retention_confirmed": True}
        )
        if entry is None:
            # log_action has logged the cause and rolled back the deletion.
            raise student_erasure.NotAudited

    _load_student_for_user(
        db=db, user=current_user, student_id=student_id, locale=locale
    )
    login_session = session_service.get_active_session(db, session_token)
    if login_session is None or not session_service.is_recent_login(login_session):
        _refused("Step-up required")
        raise api_error(403, "auth_reauth_required", locale)

    try:
        student_erasure.erase_student(
            db,
            institution_id=institution_id,
            student_id=student_id,
            external_id=body.external_id,
            on_erased=_erased,
        )
    except student_erasure.PartlyErased as exc:
        # Whatever stopped it: "not possible at the moment" would hide that
        # data is gone.
        _refused(type(exc.cause).__name__, exc.deleted)
        logger.error(
            "Erasing a student is incomplete [user_id=%s, student_id=%s]: %s",
            user_id,
            student_id,
            describe_without_message(exc.cause),
        )
        raise api_error(500, "students_erasure_failed", locale) from None
    except student_erasure.StudentErasureError as exc:
        _refused(type(exc).__name__)
        if isinstance(exc, student_erasure.StudentNotFound):
            raise api_error(404, "students_not_found", locale) from None
        if isinstance(exc, student_erasure.IdentifierMismatch):
            raise api_error(400, "students_erasure_mismatch", locale) from None
        if isinstance(exc, student_erasure.JobRunning):
            raise api_error(409, "students_erasure_job_running", locale) from None
        if isinstance(exc, student_erasure.UnknownLinkedData):
            raise api_error(409, "students_delete_blocked_other", locale) from None
        logger.error(
            "Erasing a student failed [user_id=%s, student_id=%s]: %s",
            user_id,
            student_id,
            type(exc).__name__,
        )
        raise api_error(500, "students_erasure_failed", locale) from None
    except Exception as exc:
        busy = _is_lock_timeout(exc)
        _refused("lock timeout" if busy else type(exc).__name__)
        if busy:
            raise api_error(409, "students_busy", locale) from None
        logger.error(
            "Erasing a student failed [user_id=%s, student_id=%s]: %s",
            user_id,
            student_id,
            describe_without_message(exc),
        )
        raise api_error(500, "students_erasure_failed", locale) from None


@router.get("/{student_id}/stats", response_model=StudentHistoryStatsOut)
async def get_student_history(
    student_id: int,
    http_request: Request,
    current_user: User = Depends(require_permission("students:manage")),
    db: Session = Depends(get_db),
) -> StudentHistoryStatsOut:
    """Cross-Exam-Verlauf eines Studis — Spec 7.5 / 8.

    Liefert chronologisch alle Submissions, Bloom-Mix und Topic-Heatmap
    aggregiert über alle Prüfungen der Institution.

    Tier-Gate: nur Enterprise. 402 mit ``error_code`` für i18n-Banner.
    """
    locale = get_request_locale(http_request, current_user)
    assert_class_history_allowed(current_user)
    _load_student_for_user(
        db=db, user=current_user, student_id=student_id, locale=locale
    )

    stats = StatisticsService(db).student_history(
        student_id=student_id, institution_id=current_user.institution_id
    )
    if stats is None:
        raise api_error(404, "students_not_found", locale)

    return StudentHistoryStatsOut(
        student_id=stats.student_id,
        external_id=stats.external_id,
        display_name=stats.display_name,
        submission_count=stats.submission_count,
        avg_percentage=stats.avg_percentage,
        submissions=[
            StudentSubmissionRecordOut(
                submission_id=r.submission_id,
                exam_id=r.exam_id,
                exam_title=r.exam_title,
                exam_date=r.exam_date,
                percentage=r.percentage,
                grade_status=r.grade_status,
            )
            for r in stats.submissions
        ],
        # Bloom levels round-trip as strings — JSON has no integer keys.
        bloom_mix={str(k): v for k, v in stats.bloom_mix.items()},
        topic_heatmap=[
            TopicAggregateOut(
                topic=t.topic,
                points_awarded=t.points_awarded,
                points_max=t.points_max,
                percentage=t.percentage,
            )
            for t in stats.topic_heatmap
        ],
        classes=[
            StudentClassRefOut(class_id=c.class_id, class_name=c.class_name)
            for c in stats.classes
        ],
    )
