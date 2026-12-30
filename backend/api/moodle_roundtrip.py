"""Moodle Question-ID Round-Trip API (TF-336 Subarea D).

Endpoint: ``POST /api/v1/exams/{id}/sync-moodle-question-ids``

Schliesst die Lücke zwischen ExamCraft-Export → Moodle-Upload →
ExamCraft-API-Re-Import:

1. Lehrperson exportiert die Prüfung als Moodle-XML und lädt sie in
   Moodle hoch (Moodle vergibt eigene Question-Bank-IDs).
2. Lehrperson notiert die Moodle-Quiz-ID (z. B. aus der URL der
   Quiz-Settings-Seite) und ruft diesen Endpoint auf.
3. Wir verifizieren via ``mod_quiz_get_quizzes_by_courses``, dass das
   Quiz für den gespeicherten Token sichtbar ist, und schreiben pro
   ExamCraft-Frage ``external_refs.moodle_slot = position`` plus
   ``external_refs.moodle_quiz_id`` zurück.
4. Damit kann der ``MoodleApiDriver`` beim Re-Import die Antworten
   slot-genau zuordnen — und nicht mehr nur per Position.

Annahme: Moodle vergibt Slots in der gleichen Reihenfolge, in der die
XML die Fragen auflistet (1:1 zur ExamCraft-Position). Das ist nach
einem frischen XML-Import der Default; falls die Lehrperson Fragen in
Moodle umgeordnet hat, muss sie den Endpoint nach der Umordnung erneut
aufrufen — wir überschreiben die alten Refs.

Multi-Tenancy: ``Exam.institution_id`` muss zum aufrufenden User
passen (404 bei Fremd-Institution), UND ``ExamVisibility`` (TF-643) muss
den Zugriff erlauben — dieser Endpoint ist eine Mutation und wird daher
genauso gegated wie jeder andere exam-mutierende Endpoint (siehe
``api.exams._get_exam_or_404``).

RBAC: ``submissions:import`` reicht — die Lehrperson, die importiert,
ist auch die, die die Slot-Mappings pflegt. Das vermeidet einen Hop
zum Admin nur fürs Round-Trip-Setup.
"""

import logging
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session, joinedload

from database import get_db
from models.auth import User
from models.exam import Exam
from models.submission import MoodleConnection
from errors import api_error
from services.moodle_http import MoodleUrlNotAllowed, moodle_endpoint, post_moodle_async
from services.translation_service import DEFAULT_LOCALE, get_request_locale
from utils.auth_utils import require_permission
from utils.exam_visibility import assert_exam_visible_for
from utils.secret_encryption import SecretEncryptionError, decrypt_secret


logger = logging.getLogger(__name__)


_STRICT_OUT = ConfigDict(extra="forbid")


router = APIRouter(prefix="/api/v1/exams", tags=["MoodleRoundtrip"])


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class SyncMoodleQuestionIdsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    moodle_quiz_id: int = Field(gt=0)
    # Optional explicit override of the slot ↔ Moodle-question-id
    # mapping. When omitted we still write ``moodle_slot`` (= position)
    # so the API-Driver has at least the slot-anchored match.
    moodle_question_ids: list[int] | None = Field(
        default=None,
        description=(
            "Optional list of Moodle-Question-IDs in slot order "
            "(slot 1 first). Writes external_refs.moodle_question_id."
        ),
    )

    @field_validator("moodle_question_ids")
    @classmethod
    def _ids_must_be_positive_and_unique(
        cls, value: list[int] | None
    ) -> list[int] | None:
        """Catch duplicates and non-positive IDs at the schema level.

        Duplicates would corrupt ``external_refs`` (two slots mapping to
        the same Moodle-question-id breaks the API driver's reverse
        lookup); non-positive IDs are not valid Moodle question ids.
        Pydantic already rejects ``null`` entries via the inner ``int``
        type — we lock that in here too so the error message is
        consistent.
        """
        if value is None:
            return value
        if any(qid is None for qid in value):
            raise ValueError("moodle_question_ids darf keine null-Einträge enthalten.")
        if any(qid <= 0 for qid in value):
            raise ValueError("moodle_question_ids: alle IDs müssen > 0 sein.")
        if len(value) != len(set(value)):
            duplicates = sorted({qid for qid in value if value.count(qid) > 1})
            raise ValueError(
                f"moodle_question_ids enthält Duplikate: {duplicates}. "
                "Zwei Slots dürfen nicht auf dieselbe Moodle-Question-ID "
                "zeigen."
            )
        return value


class SyncedQuestionOut(BaseModel):
    model_config = _STRICT_OUT

    exam_question_id: int
    position: int
    moodle_slot: int
    moodle_question_id: int | None
    moodle_quiz_id: int


class SyncMoodleQuestionIdsOut(BaseModel):
    model_config = _STRICT_OUT

    exam_id: int
    moodle_quiz_id: int
    moodle_quiz_name: str | None
    questions: list[SyncedQuestionOut]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _load_exam(
    db: Session, user: User, exam_id: int, locale: str = DEFAULT_LOCALE
) -> Exam:
    """Load exam by id, 404 unless institution matches AND ``user`` has
    ExamVisibility access (TF-643) — syncing Moodle question ids is a
    mutation, so this is gated exactly like every other exam-mutation
    endpoint (``allow_read_all_bypass=False``, ``require_same_institution=
    True``; see ``api.exams._get_exam_or_404``)."""
    exam = (
        db.query(Exam)
        .options(joinedload(Exam.questions))
        .filter(Exam.id == exam_id)
        .one_or_none()
    )
    if exam is None:
        raise api_error(404, "exams_not_found", locale)
    assert_exam_visible_for(
        user,
        exam,
        db,
        detail="Prüfung nicht gefunden",
        allow_read_all_bypass=False,
        require_same_institution=True,
    )
    return exam


async def _verify_moodle_quiz(
    *,
    base_url: str,
    token: str,
    quiz_id: int,
    locale: str = DEFAULT_LOCALE,
) -> dict[str, Any] | None:
    """Verify the quiz exists in Moodle. Returns the metadata dict or
    raises an ``AppHTTPException``.

    We want a *fail-fast* check before we update DB rows so the
    operator hears about a wrong quiz id immediately rather than after
    the next failed import.
    """
    try:
        endpoint = moodle_endpoint(base_url)
    except MoodleUrlNotAllowed as exc:
        logger.warning("Moodle-Adresse nicht erlaubt: %s", exc)
        # Retrying does not help here: the stored address has to be changed.
        raise api_error(502, "moodle_connections_url_not_allowed", locale) from exc
    try:
        response = await post_moodle_async(
            endpoint,
            {
                "wstoken": token,
                "moodlewsrestformat": "json",
                "wsfunction": "mod_quiz_get_quizzes_by_courses",
            },
            timeout=15.0,
        )
    except httpx.HTTPError as exc:
        # The transport error names the internal endpoint host — log it,
        # send the generic sentence (TF-773: no raw exception text on screen).
        logger.warning("Moodle-API nicht erreichbar (%s): %s", endpoint, exc)
        raise api_error(502, "moodle_roundtrip_api_unreachable", locale) from exc

    if response.status_code >= 500:
        logger.warning("Moodle-API antwortete HTTP %s", response.status_code)
        raise api_error(502, "moodle_roundtrip_api_error", locale)
    if 400 <= response.status_code < 500:
        # The branch still earns its place without the status in the response:
        # without it the JSON parse below reads an HTML error body and 502s
        # with a misleading message. The status itself is what the operator
        # acts on (401/403 → token, 404 → endpoint, 429 → retry), so it goes
        # to the log; the caller gets the "check token or endpoint" sentence,
        # which covers all three.
        logger.warning(
            "Moodle-API lehnte die Anfrage ab: HTTP %s", response.status_code
        )
        raise api_error(502, "moodle_roundtrip_api_rejected", locale)
    try:
        data = response.json()
    except ValueError as exc:
        logger.warning("Moodle-API antwortete nicht mit JSON: %s", exc)
        raise api_error(502, "moodle_roundtrip_api_invalid_response", locale) from exc

    if isinstance(data, dict) and "exception" in data:
        # The Moodle error text is upstream content and may name the token,
        # the endpoint or an internal course id, so it goes to the log where
        # operators still recognise the canonical errorcodes (invalidtoken,
        # accessexception, …) — never into the response (TF-773).
        message = data.get("message") or "unbekannter Moodle-Fehler"
        logger.warning(
            "Moodle-API meldete eine Exception: errorcode=%s message=%s",
            data.get("errorcode"),
            message,
        )
        raise api_error(400, "moodle_roundtrip_api_exception", locale)

    if not isinstance(data, dict):
        logger.warning(
            "Moodle-API: 'mod_quiz_get_quizzes_by_courses' lieferte %s statt eines "
            "Objekts",
            type(data).__name__,
        )
        raise api_error(502, "moodle_roundtrip_api_invalid_response", locale)

    for quiz in data.get("quizzes", []) or []:
        try:
            if int(quiz.get("id")) == quiz_id:
                return quiz
        except (TypeError, ValueError):
            continue
    raise api_error(404, "moodle_roundtrip_quiz_not_visible", locale, quiz_id=quiz_id)


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------


@router.post(
    "/{exam_id}/sync-moodle-question-ids",
    response_model=SyncMoodleQuestionIdsOut,
)
async def sync_moodle_question_ids(
    exam_id: int,
    body: SyncMoodleQuestionIdsIn,
    http_request: Request,
    current_user: User = Depends(require_permission("submissions:import")),
    db: Session = Depends(get_db),
) -> SyncMoodleQuestionIdsOut:
    """Round-Trip-Phase: Moodle-Quiz-ID einsammeln und ``external_refs``
    pro ``ExamQuestion`` zurückschreiben.

    Wenn der Caller eine ``moodle_question_ids``-Liste übergibt (Slot-
    Reihenfolge), füllen wir auch ``moodle_question_id``. Sonst nur
    ``moodle_slot`` (= position) und die Quiz-ID. Die
    Slot-Voraussetzung passt zum Default-Verhalten von Moodle nach
    XML-Import; Umordnungen erfordern erneutes Sync.
    """
    locale = get_request_locale(http_request, current_user)
    exam = _load_exam(db, current_user, exam_id, locale)
    questions = sorted(exam.questions, key=lambda q: q.position)
    if not questions:
        raise api_error(400, "moodle_roundtrip_exam_has_no_questions", locale)

    if body.moodle_question_ids is not None and len(body.moodle_question_ids) != len(
        questions
    ):
        raise api_error(
            400,
            "moodle_roundtrip_question_ids_count_mismatch",
            locale,
            given=len(body.moodle_question_ids),
            expected=len(questions),
        )

    # Verify the Moodle quiz exists (best-effort; allows the operator
    # to skip the check by not having a connection — useful in tests
    # and on-prem deploys without Web Services).
    connection = (
        db.query(MoodleConnection)
        .filter(MoodleConnection.institution_id == current_user.institution_id)
        .one_or_none()
    )
    quiz_meta: dict[str, Any] | None = None
    if connection is not None:
        try:
            token = decrypt_secret(connection.token_encrypted)
        except SecretEncryptionError as exc:
            # The exception text can carry key material hints — log it,
            # respond with the generic operations sentence (TF-773).
            logger.error(
                "Konnte Moodle-Token für connection_id=%s nicht entschlüsseln: %s",
                connection.id,
                exc,
            )
            raise api_error(
                500, "moodle_roundtrip_token_decryption_failed", locale
            ) from exc
        quiz_meta = await _verify_moodle_quiz(
            base_url=connection.base_url,
            token=token,
            quiz_id=body.moodle_quiz_id,
            locale=locale,
        )

    out_questions: list[SyncedQuestionOut] = []
    for slot_idx, eq in enumerate(questions, start=1):
        moodle_qid = (
            body.moodle_question_ids[slot_idx - 1]
            if body.moodle_question_ids is not None
            else None
        )
        existing = dict(eq.external_refs or {})
        existing["moodle_slot"] = slot_idx
        existing["moodle_quiz_id"] = body.moodle_quiz_id
        if moodle_qid is not None:
            existing["moodle_question_id"] = int(moodle_qid)
        eq.external_refs = existing
        out_questions.append(
            SyncedQuestionOut(
                exam_question_id=eq.id,
                position=eq.position,
                moodle_slot=slot_idx,
                moodle_question_id=existing.get("moodle_question_id"),
                moodle_quiz_id=body.moodle_quiz_id,
            )
        )

    db.commit()

    return SyncMoodleQuestionIdsOut(
        exam_id=exam.id,
        moodle_quiz_id=body.moodle_quiz_id,
        moodle_quiz_name=(
            str(quiz_meta.get("name")) if quiz_meta and quiz_meta.get("name") else None
        ),
        questions=out_questions,
    )
