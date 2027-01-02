"""Merge two entries of the same person (EXAMCRAFT-409).

The user picks the entry whose identifier and name remain. Results, class
memberships and data of other tiers move over from the other one, which is then
deleted. Results move as they are: nothing is graded or added up again. That is
why two entries with results in the same exam are refused (EXAMCRAFT-484).

Which *row* remains is a separate question. Once answers are deleted, the key of
an attempt without a start time holds the id of its student and cannot be
computed again (EXAMCRAFT-473). The row with such attempts stays and, if need
be, takes over identifier and name of the other one.

Not reversible. An import that delivers the removed identifier again creates a
new entry (EXAMCRAFT-483).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import Row, delete, select, text, update
from sqlalchemy.orm import Session, aliased

from models.exam import Exam
from models.student import Student, StudentClassMembership
from models.submission import Attempt, Submission
from services import student_erasure
from services.student_correction import (
    former_identifiers_column,
    rekey_attempts,
    remove_from_attempts,
    remove_from_push_logs,
    with_former_identifiers,
    without_literals,
    without_values,
)

logger = logging.getLogger(__name__)


class StudentMergeError(Exception):
    """Nothing has changed."""


class StudentNotFound(StudentMergeError):
    pass


class EntriesChanged(StudentMergeError):
    """An identifier or name is no longer the one the user has confirmed."""


class SharedExams(StudentMergeError):
    def __init__(self, count: int) -> None:
        super().__init__(count)
        self.count = count


class KeysOfBothFixed(StudentMergeError):
    """Both rows have attempts whose key may hold the id of the row."""


class NotEmpty(StudentMergeError):
    """Something still refers to the entry that is to be deleted."""


@dataclass(frozen=True)
class MergePreview:
    """``moved``: what the duplicate has, by kind.

    ``classes`` includes those both are in.
    """

    moved: dict[str, int]
    shared_exams: list[str]
    keys_of_both_fixed: bool


@dataclass(frozen=True)
class MergeResult:
    """``student_id`` is the row that remains; it may be that of the duplicate.

    ``moved``: what the removed row had, by kind.
    """

    student_id: int
    removed_student_id: int
    display_name: str | None
    moved: dict[str, int]


def _shared_exam_titles(db: Session, student_id: int, duplicate_id: int) -> list[str]:
    other = aliased(Submission)
    return list(
        db.scalars(
            select(Exam.title)
            .join(Submission, Submission.exam_id == Exam.id)
            .join(other, other.exam_id == Exam.id)
            .where(
                Submission.student_id == student_id, other.student_id == duplicate_id
            )
            .order_by(Exam.title, Exam.id)
        )
    )


def _has_fixed_keys(db: Session, student_id: int) -> bool:
    """Whether the key of an attempt may hold the id of this row."""
    return (
        db.execute(
            select(Attempt.id)
            .join(Submission, Submission.id == Attempt.submission_id)
            .where(
                Submission.student_id == student_id,
                Attempt.answers_purged_at.is_not(None),
                Attempt.started_at.is_(None),
                Attempt.source_attempt_id.is_not(None),
                # Moodle's own number, independent of the student.
                Attempt.source != "moodle_api",
            )
            .limit(1)
        ).first()
        is not None
    )


def preview(db: Session, student_id: int, duplicate_id: int) -> MergePreview:
    """Raises ``student_erasure.UnknownLinkedData``."""
    # Also for the remaining entry: its row may be the one that is deleted.
    student_erasure.preview(db, student_id)
    return MergePreview(
        moved=student_erasure.preview(db, duplicate_id),
        shared_exams=_shared_exam_titles(db, student_id, duplicate_id),
        keys_of_both_fixed=(
            _has_fixed_keys(db, student_id) and _has_fixed_keys(db, duplicate_id)
        ),
    )


def _lock(db: Session, institution_id: int, ids: tuple[int, int]) -> dict[int, Row]:
    """Lock both students, then their submissions; return the students' values.

    The retention run also takes submissions before attempts. ``rekey_attempts``
    alone would take the attempts first.
    """
    db.execute(
        text(f"SET LOCAL lock_timeout = '{student_erasure.CHANGE_LOCK_TIMEOUT}'")
    )
    rows = db.execute(
        select(
            Student.id,
            Student.external_id,
            Student.display_name,
            Student.former_identifiers,
        )
        .where(Student.id.in_(ids), Student.institution_id == institution_id)
        .order_by(Student.id)
        .with_for_update()
    ).all()
    if len(rows) != 2:
        raise StudentNotFound
    db.execute(
        select(Submission.id)
        .where(Submission.student_id.in_(ids))
        .order_by(Submission.id)
        .with_for_update()
    ).all()
    return {row.id: row for row in rows}


def _move(db: Session, from_id: int, to_id: int) -> None:
    db.execute(
        update(Submission)
        .where(Submission.student_id == from_id)
        # The result itself has not changed.
        .values(student_id=to_id, updated_at=Submission.updated_at)
    )
    already_in = select(StudentClassMembership.class_id).where(
        StudentClassMembership.student_id == to_id
    )
    # Memberships that both have are deleted together with the row.
    db.execute(
        update(StudentClassMembership)
        .where(
            StudentClassMembership.student_id == from_id,
            StudentClassMembership.class_id.not_in(already_in),
        )
        .values(student_id=to_id)
        .execution_options(synchronize_session=False)
    )
    student_erasure.reassign_linked_data(db, from_id, to_id)


def merge_students(
    db: Session,
    *,
    institution_id: int,
    student_id: int,
    external_id: str,
    display_name: str | None,
    duplicate_id: int,
    duplicate_external_id: str,
    duplicate_display_name: str | None,
    mistaken_values: list[str],
    on_merged: Callable[[MergeResult], None],
) -> MergeResult:
    """Merge the duplicate into the student and commit.

    Identifiers and names are those the user has seen and confirmed.
    ``mistaken_values`` never belonged to the person and are not kept for
    redaction (EXAMCRAFT-471). ``on_merged`` runs before the commit and writes the
    audit entry; if it raises, nothing changes.

    Raises ``StudentMergeError`` or ``student_erasure.StudentErasureError``,
    or a database error, e.g. on a lock timeout. The caller rolls back.
    """
    students = _lock(db, institution_id, (student_id, duplicate_id))
    student, duplicate = students[student_id], students[duplicate_id]
    if (
        student.external_id,
        student.display_name,
        duplicate.external_id,
        duplicate.display_name,
    ) != (external_id, display_name, duplicate_external_id, duplicate_display_name):
        raise EntriesChanged
    for i in sorted(students):
        student_erasure.exclude_erasure(db, i)
    if any(student_erasure.job_running(db, institution_id, i) for i in students):
        raise student_erasure.JobRunning

    found = preview(db, student_id, duplicate_id)
    if found.shared_exams:
        raise SharedExams(len(found.shared_exams))
    if found.keys_of_both_fixed:
        raise KeysOfBothFixed

    rekey_attempts(
        db,
        duplicate_id,
        old_external_id=duplicate_external_id,
        new_external_id=external_id,
    )
    kept, removed = (
        (duplicate, student)
        if _has_fixed_keys(db, duplicate_id)
        else (student, duplicate)
    )
    moved = student_erasure.preview(db, removed.id)
    _move(db, removed.id, kept.id)
    left = student_erasure.count_linked_rows(db, removed.id)
    if left:
        # The foreign keys cascade: whatever is left would be lost.
        logger.error("Student %s not merged, rows left behind: %s", removed.id, left)
        raise NotEmpty
    # Not db.delete(): the ORM would delete submissions on its own.
    db.execute(delete(Student).where(Student.id == removed.id))

    name = student.display_name
    if not name:
        name = next(
            iter(without_values([duplicate.display_name], mistaken_values)), None
        )
    former = with_former_identifiers(
        [*(student.former_identifiers or []), *(duplicate.former_identifiers or [])],
        (
            v
            for v in (duplicate.external_id, duplicate.display_name)
            if v not in (external_id, name)
        ),
    )
    db.execute(
        update(Student)
        .where(Student.id == kept.id)
        .values(
            **without_literals(db, {"external_id": external_id, "display_name": name}),
            **former_identifiers_column(db, without_values(former, mistaken_values)),
        )
    )
    if mistaken_values:
        remove_from_attempts(db, kept.id, mistaken_values)
    remove_from_push_logs(db, institution_id, duplicate_external_id)

    result = MergeResult(
        student_id=kept.id,
        removed_student_id=removed.id,
        display_name=name,
        moved=moved,
    )
    on_merged(result)
    db.commit()
    return result
