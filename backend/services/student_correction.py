"""Follow-up of a corrected, merged or deleted student (EXAMCRAFT-408, -409).

Identifier and name of a student are also needed or stored outside the
``students`` row:

* An idempotency key of the Moodle file import is a hash that includes the
  identifier. It has to follow a correction, or a re-import adds attempts twice.
  Without a start time it also includes the answers. Once these are deleted it can
  no longer be computed, so before that it is made independent of the identifier
  (EXAMCRAFT-473).
* Before an answer goes to the LLM, identifier and name are removed from it.
  Students write the name they had then, also in portfolios and in answers that
  are imported later. So former values are kept in
  ``students.former_identifiers`` as long as the student exists
  (EXAMCRAFT-417), unless they were entered by mistake (EXAMCRAFT-471).
* The log of a grade return to Moodle names each student it could not reach.

The functions that write, except ``detach_keys_from_identifier``, expect the caller to
hold the row lock on the student and to have set a ``lock_timeout``. Rows are locked
before they are written: the write carries personal data, and a statement that times out
ends up in the server log.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable
from datetime import timezone
from typing import Any

from sqlalchemy import Text, cast, func, or_, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from models.student import Student
from models.submission import (
    Attempt,
    AttemptAnswer,
    MoodleFeedbackPushJob,
    Submission,
)
from services.import_drivers.moodle_json_driver import MoodleJsonDriver
from services.import_drivers.payloads import AnswerRecord
from services.llm_pii import redact_known, redact_text

_REMOVED = "[…]"
# Corrections before EXAMCRAFT-417 left the values here, and its migration kept
# them. Ordinary e-mail addresses are only here.
_PAYLOAD_KEY = "examcraft_former_identifiers"
# On the text: PostgreSQL rejects an escaped NUL when it takes JSON apart.
_HAS_PAYLOAD_KEY = cast(Attempt.raw_payload, Text).contains(
    _PAYLOAD_KEY, autoescape=True
)


def without_literals(db: Session, values: dict[str, str | None]) -> dict:
    """Same values, passed to the next statement through transaction settings.

    The database server logs a failing statement in full, including one that
    gives up waiting for a lock, and the driver puts parameters into its text.
    Setting a value takes no lock, so the statement that may fail holds only
    ``current_setting(...)`` instead of identifier and name.
    """
    hidden: dict = {}
    for field, value in values.items():
        if value is None:
            hidden[field] = None
            continue
        setting = f"examcraft.student_{field}"
        db.execute(select(func.set_config(setting, value, True)))
        hidden[field] = func.current_setting(setting)
    return hidden


def former_identifiers_column(db: Session, former: list[str]) -> dict:
    """Column value for an UPDATE of ``students``; NULL means none."""
    if not former:
        return {"former_identifiers": None}
    hidden = without_literals(db, {"former_identifiers": json.dumps(former)})
    return {"former_identifiers": cast(hidden["former_identifiers"], JSONB)}


def with_former_identifiers(
    known: list[str] | None, replaced: Iterable[str | None]
) -> list[str]:
    """``known`` plus those ``replaced`` values that redaction needs.

    Left out is what ``redact_known`` ignores (a numeric id, a single word) and
    what ``redact_text`` removes without knowing it (an ordinary e-mail address).
    """
    needed = [v for v in replaced if v and redact_known(v, [v]) != redact_text(v)]
    return list(dict.fromkeys([*(known or []), *needed]))


# Word processors and PDF files have other dashes and apostrophes than a keyboard.
_SEPARATORS = re.compile(r"[\s_.,\-\u2010-\u2015\u2212]+")
_APOSTROPHES = str.maketrans(dict.fromkeys("\u2018\u2019\u02bc\u00b4`", "'"))


def _match_key(value: str) -> tuple[str, ...]:
    """Equal for the same full name in any case, order and separation."""
    value = unicodedata.normalize("NFC", value).translate(_APOSTROPHES)
    value = value.strip().casefold()
    if "@" in value:
        return (value,)
    return tuple(sorted(t for t in _SEPARATORS.split(value) if t))


def without_values(known: Any, unwanted: Iterable[str | None]) -> list[str]:
    """``known`` without the values that equal one of ``unwanted``.

    Whole values only: a match on a part would let users find out stored names
    by trying.
    """
    keys = {_match_key(v) for v in unwanted if v}
    if not isinstance(known, list):
        return []
    return [v for v in known if not isinstance(v, str) or _match_key(v) not in keys]


def _payload_values(raw: Any) -> list:
    values = raw.get(_PAYLOAD_KEY) if isinstance(raw, dict) else None
    return values if isinstance(values, list) else []


def _holds(known: Any, unwanted: list[str]) -> bool:
    return isinstance(known, list) and len(without_values(known, unwanted)) < len(known)


def find_by_former_identifier(
    db: Session, institution_id: int, value: str
) -> list[int]:
    """Ids of the students for whom ``value`` is stored as a former one.

    Compared here and not in SQL: the value must not show up in a statement.
    """
    found = {
        student_id
        for student_id, known in db.execute(
            select(Student.id, Student.former_identifiers).where(
                Student.institution_id == institution_id,
                Student.former_identifiers.is_not(None),
            )
        )
        if _holds(known, [value])
    }
    found.update(
        student_id
        for student_id, raw in db.execute(
            select(Submission.student_id, Attempt.raw_payload)
            .join(Submission, Submission.id == Attempt.submission_id)
            .join(Student, Student.id == Submission.student_id)
            .where(Student.institution_id == institution_id, _HAS_PAYLOAD_KEY)
        )
        if _holds(_payload_values(raw), [value])
    )
    return sorted(found)


def remove_from_attempts(db: Session, student_id: int, unwanted: list[str]) -> bool:
    """Take former values out of the attempts; True if there were any.

    What Moodle itself delivered stays as it is.
    """
    affected = [
        attempt_id
        for attempt_id, raw in db.execute(
            select(Attempt.id, Attempt.raw_payload)
            .join(Submission, Submission.id == Attempt.submission_id)
            .where(Submission.student_id == student_id, _HAS_PAYLOAD_KEY)
        )
        if _holds(_payload_values(raw), unwanted)
    ]
    if not affected:
        return False
    for attempt_id, raw in db.execute(
        select(Attempt.id, Attempt.raw_payload)
        .where(Attempt.id.in_(affected))
        .order_by(Attempt.id)
        .with_for_update()
    ).all():
        # Emptied by the retention run in the meantime.
        if not isinstance(raw, dict):
            continue
        kept = without_values(raw.get(_PAYLOAD_KEY), unwanted)
        rest = {k: v for k, v in raw.items() if k != _PAYLOAD_KEY}
        db.execute(
            update(Attempt)
            .where(Attempt.id == attempt_id)
            .values(raw_payload={**rest, _PAYLOAD_KEY: kept} if kept else rest)
        )
    return True


def _answers_by_attempt(
    db: Session, attempt_ids: list[int]
) -> dict[int, list[AnswerRecord]]:
    """Stored answers in the order of the import, as the key needs them."""
    answers: dict[int, list[AnswerRecord]] = {}
    for attempt_id, question_id, given in db.execute(
        select(
            AttemptAnswer.attempt_id,
            AttemptAnswer.exam_question_id,
            AttemptAnswer.given_answer,
        )
        .where(AttemptAnswer.attempt_id.in_(attempt_ids))
        .order_by(AttemptAnswer.id)
    ):
        answers.setdefault(attempt_id, []).append(
            AnswerRecord(exam_question_id=question_id, given_answer=given)
        )
    return answers


def rekey_attempts(
    db: Session, student_id: int, *, old_external_id: str, new_external_id: str
) -> None:
    """Let the idempotency keys of the stored attempts follow the identifier."""
    attempts = db.execute(
        select(
            Attempt.id,
            Attempt.source_attempt_id,
            Attempt.started_at,
            Attempt.attempt_number,
        )
        .join(Submission, Submission.id == Attempt.submission_id)
        .where(
            Submission.student_id == student_id,
            # With a start time the key does not need the answers.
            or_(Attempt.answers_purged_at.is_(None), Attempt.started_at.is_not(None)),
        )
        .order_by(Attempt.id)
        .with_for_update(of=Attempt)
    ).all()
    if not attempts:
        return

    answers = _answers_by_attempt(db, [a.id for a in attempts])
    for attempt in attempts:
        started = attempt.started_at
        rest = (
            started.astimezone(timezone.utc) if started else None,
            attempt.attempt_number,
            answers.get(attempt.id, []),
        )
        # Only a key that can be recomputed is replaced. Keys of the Moodle
        # API do not depend on the identifier and never match.
        if attempt.source_attempt_id == MoodleJsonDriver._compose_source_attempt_id(
            old_external_id, *rest
        ):
            db.execute(
                update(Attempt)
                .where(Attempt.id == attempt.id)
                .values(
                    source_attempt_id=MoodleJsonDriver._compose_source_attempt_id(
                        new_external_id, *rest
                    )
                )
            )


def detach_keys_from_identifier(db: Session, submission_ids: list[int]) -> None:
    """Make the keys independent of the identifier, before the answers are emptied.

    Only keys without a start time need the answers (EXAMCRAFT-473).
    """
    attempts = db.execute(
        select(Attempt.id, Attempt.submission_id, Attempt.source_attempt_id)
        .where(
            Attempt.submission_id.in_(submission_ids),
            Attempt.answers_purged_at.is_(None),
            Attempt.started_at.is_(None),
        )
        .order_by(Attempt.id)
        .with_for_update()
    ).all()
    if not attempts:
        return
    # Read only now: a correction that held the attempts may have changed it.
    students = {
        submission_id: (student_id, external_id)
        for submission_id, student_id, external_id in db.execute(
            select(Submission.id, Student.id, Student.external_id)
            .join(Student, Student.id == Submission.student_id)
            .where(Submission.id.in_({a.submission_id for a in attempts}))
        )
    }
    answers = _answers_by_attempt(db, [a.id for a in attempts])
    for attempt in attempts:
        student_id, external_id = students[attempt.submission_id]
        given = answers.get(attempt.id, [])
        # As in rekey_attempts: keys of the Moodle API stay as they are.
        if attempt.source_attempt_id == MoodleJsonDriver._compose_source_attempt_id(
            external_id, None, 0, given
        ):
            db.execute(
                update(Attempt)
                .where(Attempt.id == attempt.id)
                .values(
                    source_attempt_id=MoodleJsonDriver.source_attempt_id_after_purge(
                        student_id, given
                    )
                )
            )


def remove_from_push_logs(db: Session, institution_id: int, external_id: str) -> None:
    """Take the identifier out of the logs of past grade returns to Moodle."""
    jobs = db.execute(
        select(MoodleFeedbackPushJob.id, MoodleFeedbackPushJob.error_log).where(
            MoodleFeedbackPushJob.institution_id == institution_id,
            MoodleFeedbackPushJob.error_log.is_not(None),
        )
    ).all()
    affected = sorted(
        job.id
        for job in jobs
        if without_identifier(job.error_log, external_id) != job.error_log
    )
    if not affected:
        return
    for job in db.execute(
        select(MoodleFeedbackPushJob.id, MoodleFeedbackPushJob.error_log)
        .where(MoodleFeedbackPushJob.id.in_(affected))
        .order_by(MoodleFeedbackPushJob.id)
        .with_for_update()
    ).all():
        db.execute(
            update(MoodleFeedbackPushJob)
            .where(MoodleFeedbackPushJob.id == job.id)
            .values(error_log=without_identifier(job.error_log, external_id))
        )


def without_identifier(log: Any, external_id: str) -> Any:
    """Copy of a push log in which nothing names the student any more."""
    if not isinstance(log, list):
        return log
    return [_entry_without(entry, external_id) for entry in log]


def _entry_without(entry: Any, external_id: str) -> Any:
    if not isinstance(entry, dict):
        return entry
    whole_word = re.compile(rf"(?<!\w){re.escape(external_id)}(?!\w)", re.IGNORECASE)

    if str(entry.get("external_id") or "").casefold() == external_id.casefold():
        return {
            **entry,
            "external_id": None,
            "errors": [
                whole_word.sub(_REMOVED, e) if isinstance(e, str) else e
                for e in entry.get("errors") or []
            ],
        }
    reason = entry.get("reason")
    if isinstance(reason, str):
        # Warnings start with "<identifier>: ". Elsewhere only an address is
        # unmistakable; a numeric identifier could be any number.
        prefix = f"{external_id}: "
        if reason.startswith(prefix):
            return {**entry, "reason": f"{_REMOVED}: {reason[len(prefix) :]}"}
        if "@" in external_id:
            return {**entry, "reason": whole_word.sub(_REMOVED, reason)}
    return entry
