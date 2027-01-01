"""Follow-up of a corrected or deleted student (EXAMCRAFT-408).

Identifier and name of a student are also needed or stored outside the
``students`` row:

* An idempotency key of the Moodle file import is a hash that includes the
  identifier. It has to follow a correction, or a re-import adds attempts twice.
* Before an answer goes to the LLM, identifier and name are removed from it.
  Students write the name they had then, also in portfolios and in answers that
  are imported later. So former values are kept in
  ``students.former_identifiers`` as long as the student exists
  (EXAMCRAFT-417).
* The log of a grade return to Moodle names each student it could not reach.

The functions expect the caller to hold the row lock on the student and to have
set a ``lock_timeout``. Rows are locked before they are written: the write
carries personal data, and a statement that times out ends up in the server log.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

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


def with_former_identifiers(
    known: list[str] | None, replaced: Iterable[str | None]
) -> list[str]:
    """``known`` plus those ``replaced`` values that redaction needs.

    Left out is what ``redact_known`` ignores (a numeric id, a single word) and
    what ``redact_text`` removes without knowing it (an ordinary e-mail address).
    """
    needed = [v for v in replaced if v and redact_known(v, [v]) != redact_text(v)]
    return list(dict.fromkeys([*(known or []), *needed]))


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
        .where(Submission.student_id == student_id, Attempt.answers_purged_at.is_(None))
        .order_by(Attempt.id)
        .with_for_update(of=Attempt)
    ).all()
    if not attempts:
        return

    answers: dict[int, list[AnswerRecord]] = {}
    for attempt_id, question_id, given in db.execute(
        select(
            AttemptAnswer.attempt_id,
            AttemptAnswer.exam_question_id,
            AttemptAnswer.given_answer,
        )
        .where(AttemptAnswer.attempt_id.in_([a.id for a in attempts]))
        .order_by(AttemptAnswer.id)
    ):
        answers.setdefault(attempt_id, []).append(
            AnswerRecord(exam_question_id=question_id, given_answer=given)
        )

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
