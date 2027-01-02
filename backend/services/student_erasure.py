"""Erase a student with all results on request (EXAMCRAFT-410, Art. 17 GDPR).

Unlike ``DELETE /api/v1/students/{id}`` this also removes what hangs off the
student. Core deletes the results. Every other table that refers to
``students`` needs an owner registered with ``register_linked_data``; rows in a
table without one stop the erasure before anything is deleted.

Owners may have to delete files, which no transaction covers. So they go first
and commit on their own, and the student goes last: after a failure the student
is still there and the erasure can be repeated.

Not reached from here: backups, exported files, grades returned to Moodle. A
new import of the same Moodle file creates the student again.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Protocol

from sqlalchemy import and_, delete, exists, func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from config.logging_setup import describe_without_message
from models.student import Student, StudentClassMembership
from models.submission import ImportJob, Submission
from services.result_retention_service import ACTIVE_JOBS
from services.student_correction import remove_from_push_logs

logger = logging.getLogger(__name__)

# Below PostgreSQL's default deadlock_timeout (1s). Should a request and an import
# wait for each other, the request gives up first. Otherwise the import could be
# the one to detect the deadlock and abort. Applies to each lock wait.
CHANGE_LOCK_TIMEOUT = "900ms"

# First key of the advisory locks that keep erasure and merge apart; the second
# one is the id of the student.
_ERASURE_OR_MERGE = 409


class StudentErasureError(Exception):
    """The erasure stopped; the student still exists."""


class StudentNotFound(StudentErasureError):
    pass


class IdentifierMismatch(StudentErasureError):
    pass


class JobRunning(StudentErasureError):
    """A job uses the data, or added some while files were being deleted."""


class UnknownLinkedData(StudentErasureError):
    """Rows in a table nobody has registered."""


class LinkedDataNotErased(StudentErasureError):
    """An owner could not delete everything, e.g. a file."""


class NotAudited(StudentErasureError):
    """The audit entry could not be written."""


class PartlyErased(StudentErasureError):
    """Stopped after an owner had already deleted something."""

    def __init__(self, deleted: dict[str, int], cause: Exception) -> None:
        super().__init__(type(cause).__name__)
        self.deleted = deleted
        self.cause = cause


class LinkedData(Protocol):
    """Owner of a table that refers to ``students``."""

    def counts(self, db: Session, student_id: int) -> dict[str, int]:
        """How much there is, by kind. Numbers only."""

    def is_busy(self, db: Session, student_id: int) -> bool:
        """Whether a job is working on the data."""

    def erase(self, db: Session, student_id: int) -> None:
        """Delete rows and files, and commit. Safe to repeat.

        Raises ``JobRunning`` or ``LinkedDataNotErased``.
        """

    def reassign(self, db: Session, from_student_id: int, to_student_id: int) -> None:
        """Move the rows to another student, without a commit (EXAMCRAFT-409).

        Raises ``JobRunning``. A job must not start until the caller commits: it
        could look for a student who is gone and then find no name to remove
        from the texts for the LLM.
        """


_linked_data: dict[str, LinkedData] = {}


def register_linked_data(table_name: str, owner: LinkedData) -> None:
    _linked_data[table_name] = owner


# Constraints that point at ``students``, read from the database and not from
# the SQLAlchemy metadata: tables of other tiers exist even when their models
# are not loaded. ``conparentid = 0`` skips the per-partition copies.
_FOREIGN_KEYS_TO_STUDENTS = text("""
    SELECT rel.relname AS table_name,
           con.conrelid::regclass::text AS table_sql,
           string_agg(
               format('ref.%I = s.%I', child.attname, parent.attname), ' AND '
           ) AS join_sql
    FROM pg_constraint con
    JOIN pg_class rel ON rel.oid = con.conrelid
    CROSS JOIN LATERAL unnest(con.conkey, con.confkey) AS k(child_no, parent_no)
    JOIN pg_attribute child
      ON child.attrelid = con.conrelid AND child.attnum = k.child_no
    JOIN pg_attribute parent
      ON parent.attrelid = con.confrelid AND parent.attnum = k.parent_no
    WHERE con.contype = 'f'
      AND con.confrelid = 'students'::regclass
      AND con.conparentid = 0
    GROUP BY con.oid, rel.relname, con.conrelid
""")

_RESULTS = Submission.__tablename__
# The only rows that may disappear together with a student unasked.
_MEMBERSHIPS = StudentClassMembership.__tablename__


def count_linked_rows(db: Session, student_id: int) -> dict[str, int]:
    """Map table name → number of rows that refer to the student.

    Every table counts, known or not, except the class memberships. The foreign
    keys cascade, so a row missing here would be deleted without notice.
    """
    linked: dict[str, int] = {}
    for table_name, table_sql, join_sql in db.execute(_FOREIGN_KEYS_TO_STUDENTS).all():
        if table_name == _MEMBERSHIPS:
            continue
        # Identifiers come quoted from the catalogue, never from the request.
        count = db.execute(
            text(
                f"SELECT count(*) FROM {table_sql} ref "
                f"JOIN students s ON {join_sql} WHERE s.id = :student_id"
            ),
            {"student_id": student_id},
        ).scalar_one()
        if count:
            linked[table_name] = linked.get(table_name, 0) + count
    return linked


def preview(db: Session, student_id: int) -> dict[str, int]:
    """What hangs off the student, by kind: an erasure deletes it, a merge moves it.

    Raises ``UnknownLinkedData``.
    """
    linked = count_linked_rows(db, student_id)
    unknown = {
        table: count
        for table, count in linked.items()
        if table != _RESULTS and table not in _linked_data
    }
    if unknown:
        # ERROR: the log forwarder drops warnings, and only this entry names
        # the table.
        logger.error(
            "Student %s has rows in tables without an owner: %s", student_id, unknown
        )
        raise UnknownLinkedData
    counts = {
        "results": linked.get(_RESULTS, 0),
        "classes": db.execute(
            select(func.count())
            .select_from(StudentClassMembership)
            .where(StudentClassMembership.student_id == student_id)
        ).scalar_one(),
    }
    for table, owner in _linked_data.items():
        if table in linked:
            counts.update(owner.counts(db, student_id))
    return counts


def reassign_linked_data(db: Session, from_student_id: int, to_student_id: int) -> None:
    """Move what other tiers hold for one student to another; no commit.

    Raises ``JobRunning``.
    """
    linked = count_linked_rows(db, from_student_id)
    for table, owner in _linked_data.items():
        if table in linked:
            owner.reassign(db, from_student_id, to_student_id)


def job_running(db: Session, institution_id: int, student_id: int) -> bool:
    """Any import of the institution counts: a queued one may hold the student.

    The other jobs count only for exams with a result of the student.
    """
    for job, statuses in ACTIVE_JOBS:
        condition = and_(job.institution_id == institution_id, job.status.in_(statuses))
        if job is not ImportJob:
            condition = and_(
                condition,
                exists().where(
                    Submission.exam_id == job.exam_id,
                    Submission.student_id == student_id,
                ),
            )
        if db.execute(select(job.id).where(condition).limit(1)).first():
            return True
    return any(owner.is_busy(db, student_id) for owner in _linked_data.values())


@contextmanager
def _merges_excluded(db: Session, student_id: int) -> Iterator[Callable[[], None]]:
    """Keep merges away until the erasure is over (EXAMCRAFT-409).

    The commits of the owners release the row lock. A merge in between would
    move results to an entry that is not erased, or add some nobody has asked
    to erase. The lock has a connection of its own, as those commits would end
    it too. It is shared: two erasures do not exclude each other.

    Yields a check that the lock is still held. It is lost with its connection,
    which is idle while files are being deleted.
    """
    connection = db.get_bind().engine.connect()

    def ensure_held() -> None:
        try:
            connection.execute(select(1))
        except SQLAlchemyError as exc:
            logger.error(
                "Erasure of student %s stopped, lock against merges lost: %s",
                student_id,
                describe_without_message(exc),
            )
            raise JobRunning from None

    try:
        lock = func.pg_try_advisory_xact_lock_shared(_ERASURE_OR_MERGE, student_id)
        if not connection.scalar(select(lock)):
            raise JobRunning
        yield ensure_held
    finally:
        try:
            connection.close()
        except SQLAlchemyError as exc:
            # The lock is gone either way. The outcome of the erasure stands.
            logger.error(
                "Closing the lock connection failed [student_id=%s]: %s",
                student_id,
                describe_without_message(exc),
            )


def exclude_erasure(db: Session, student_id: int) -> None:
    """Counterpart for a merge, until the end of the transaction.

    Raises ``JobRunning`` if an erasure of the student is under way.
    """
    lock = func.pg_try_advisory_xact_lock(_ERASURE_OR_MERGE, student_id)
    if not db.scalar(select(lock)):
        raise JobRunning


def _lock_and_check(
    db: Session, institution_id: int, student_id: int, external_id: str
) -> None:
    """Lock the student: until the next commit no new row can refer to them."""
    db.execute(text(f"SET LOCAL lock_timeout = '{CHANGE_LOCK_TIMEOUT}'"))
    current = db.execute(
        select(Student.external_id)
        .where(Student.id == student_id, Student.institution_id == institution_id)
        .with_for_update()
    ).scalar_one_or_none()
    if current is None:
        raise StudentNotFound
    if current != external_id:
        raise IdentifierMismatch
    if job_running(db, institution_id, student_id):
        raise JobRunning


def erase_student(
    db: Session,
    *,
    institution_id: int,
    student_id: int,
    external_id: str,
    on_erased: Callable[[dict[str, int]], None],
) -> None:
    """Delete the student and everything that refers to them.

    ``external_id`` is what the user typed to confirm. ``on_erased`` gets the
    counts and writes the audit entry in the same transaction as the deletion
    of the student; if it raises, the student stays.

    Raises ``StudentErasureError``, as ``PartlyErased`` if data of other owners
    is gone by then.
    """
    with _merges_excluded(db, student_id) as ensure_no_merge:
        _lock_and_check(db, institution_id, student_id, external_id)
        counts = preview(db, student_id)
        owners = [
            _linked_data[table]
            for table in count_linked_rows(db, student_id)
            if table != _RESULTS
        ]
        before = _owned_counts(db, owners, student_id)
        try:
            if owners:
                for owner in owners:
                    owner.erase(db, student_id)
                # Their commits have released the lock.
                _lock_and_check(db, institution_id, student_id, external_id)
                ensure_no_merge()
                if set(count_linked_rows(db, student_id)) - {_RESULTS}:
                    raise JobRunning

            # Not db.delete(): the ORM would load everything. Attempts, answers,
            # grades and grade history follow by cascade.
            db.execute(delete(Submission).where(Submission.student_id == student_id))
            db.execute(delete(Student).where(Student.id == student_id))
            remove_from_push_logs(db, institution_id, external_id)
            on_erased(counts)
            db.commit()
        except Exception as exc:
            db.rollback()
            after = _owned_counts(db, owners, student_id)
            deleted = {k: n - after.get(k, 0) for k, n in before.items()}
            if any(n > 0 for n in deleted.values()):
                raise PartlyErased(deleted, exc) from None
            raise


def _owned_counts(
    db: Session, owners: list[LinkedData], student_id: int
) -> dict[str, int]:
    counts: dict[str, int] = {}
    for owner in owners:
        counts.update(owner.counts(db, student_id))
    return counts
