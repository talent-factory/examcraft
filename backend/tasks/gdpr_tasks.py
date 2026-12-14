"""GDPR Scheduled Deletion (TF-745).

Führt die im DSGVO-Löschantrag (`api/gdpr.py::request_account_deletion`)
zugesagte automatische Löschung nach Ablauf der 30-Tage-Widerrufsfrist aus.
Siehe docs/superpowers/specs/2026-08-27-tf745-gdpr-scheduled-deletion-design.md.
"""

import logging
from datetime import datetime, timezone

from sqlalchemy import func
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as SATimeoutError

from celery.exceptions import SoftTimeLimitExceeded

from celery_app import celery_app
from database import SessionLocal
from models.auth import AuditLog, User
from services.audit_service import AuditService
from models.pending_prompt_vector_deletion import PendingPromptVectorDeletion
from models.pending_vector_deletion import PendingVectorDeletion
from services.gdpr_deletion_service import (
    delete_user_and_gdpr_data,
    purge_document_vectors,
    purge_prompt_vectors,
)
from services.zitadel_user_service import ZitadelError, ZitadelMissingSubError

logger = logging.getLogger(__name__)

# Retry nur bei transienten Fehlern (DB-Verbindungsabbruch, Deadlock,
# Netzwerk-Blip, Connection-Pool-Erschöpfung) — analog
# tasks/import_submissions_task.py:_TRANSIENT_ERRORS, ABER bewusst OHNE das
# dortige bare ``sqlalchemy.exc.DatabaseError``: das ist in SQLAlchemy die
# Oberklasse von ``IntegrityError``/``ProgrammingError``/``DataError``/
# ``InternalError`` — mit ihm in der Liste hätte dieser Fix genau den
# Fehlerfall NICHT gelöst, den er laut Kommentar unten lösen soll (eine
# noch nicht abgedeckte FK-Policy wirft ``IntegrityError``, eine
# ``DatabaseError``-Unterklasse, und würde trotzdem 3x sinnlos retried).
# ``OperationalError`` deckt DBAPI-/Statement-Verbindungsabbrüche/Deadlocks/
# Timeouts ab und ist KEINE Oberklasse von ``IntegrityError``.
# ``sqlalchemy.exc.TimeoutError`` (Connection-Pool-Checkout-Timeout bei
# Pool-Erschöpfung, z. B. viele parallel dispatchte execute_gdpr_deletion-
# Tasks) ist ein eigener, direkter ``SQLAlchemyError``-Ableger — KEIN
# DBAPI-Fehler, wird von ``OperationalError`` also NICHT mitabgedeckt,
# ist aber ebenso klar transient und retry-würdig.
#
# Ein echter Programmfehler (z. B. eine noch nicht abgedeckte FK-Policy, die
# IntegrityError wirft) darf NICHT 3x sinnlos mit 300s-Countdown retried
# werden, bevor er sichtbar wird — bei einem täglichen Sweep sonst bis zu
# 15 Minuten Verzögerung pro betroffenem User, für jeden Sweep erneut.
_TRANSIENT_ERRORS = (OperationalError, SATimeoutError, ConnectionError)

# Maximale Anzahl pro Sweep dispatchter Löschungen (EXAMCRAFT-128): begrenzt
# die Last auf Zitadel und die DB. Der Rest folgt im nächsten täglichen Lauf.
SWEEP_BATCH_LIMIT = 25

# Qdrant-Retry (EXAMCRAFT-298): Dokumente pro Lauf und Versuche, ab denen jeder
# weitere Fehlschlag als CRITICAL geloggt wird (stündlicher Lauf: ~1 Tag).
VECTOR_RETRY_BATCH_LIMIT = 500
# Ein Qdrant-Aufruf pro Chunk: ein einzelner "vergifteter" Wert blockiert so
# höchstens einen Chunk statt den ganzen Batch.
VECTOR_RETRY_CHUNK_SIZE = 50
VECTOR_RETRY_ALERT_ATTEMPTS = 24


@celery_app.task(name="tasks.gdpr_tasks.process_scheduled_deletions")
def process_scheduled_deletions() -> dict:
    """Täglicher Beat-Sweep: findet fällige Löschungen und dispatcht pro
    User einen ``execute_gdpr_deletion``-Task.

    Fällig = ``deletion_requested_at`` gesetzt UND ``scheduled_deletion_date``
    in der Vergangenheit oder jetzt. Die eigentliche Löschung (inkl.
    Race-Schutz gegen zwischenzeitliche Stornierung) passiert im
    Einzel-Task, damit ein einzelner fehlschlagender User nicht den
    ganzen Sweep blockiert.
    """
    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        # Zeitpunkt des letzten endgültigen Fehlschlags je User (NULL = nie).
        # Der Sweep läuft nur einmal täglich, ein fester Cooldown würde daher
        # nie greifen. Sortierung: nie Fehlgeschlagene zuerst, danach die am
        # längsten zurückliegenden Fehlschläge (faire Rotation statt Starvation).
        last_failure = (
            db.query(func.max(AuditLog.created_at))
            .filter(
                AuditLog.action == "gdpr_scheduled_deletion_failed",
                AuditLog.user_id == User.id,
            )
            .correlate(User)
            .scalar_subquery()
        )
        due_users = (
            db.query(User)
            .filter(
                User.deletion_requested_at.isnot(None),
                User.scheduled_deletion_date.isnot(None),
                User.scheduled_deletion_date <= now,
            )
            .order_by(
                last_failure.asc().nulls_first(),
                User.scheduled_deletion_date,
                User.id,
            )
            .limit(SWEEP_BATCH_LIMIT + 1)
            .all()
        )
        # Ein Datensatz mehr geholt, nur um "es bleibt Rest" zu erkennen.
        has_more = len(due_users) > SWEEP_BATCH_LIMIT
        due_users = due_users[:SWEEP_BATCH_LIMIT]

        dispatched = 0
        for user in due_users:
            execute_gdpr_deletion.delay(user.id)
            dispatched += 1

        if dispatched:
            logger.info("GDPR-Sweep: %s fällige Löschungen dispatcht", dispatched)
            if has_more:
                logger.critical(
                    "GDPR-Sweep: Rückstau, mehr als %s fällige Löschungen "
                    "(Batch-Limit). Prüfen, ob Löschungen dauerhaft fehlschlagen.",
                    SWEEP_BATCH_LIMIT,
                )
            AuditService.log_action(
                db=db,
                action="gdpr_sweep_dispatched",
                resource_type=AuditService.RESOURCE_USER,
                additional_data={
                    "dispatched": dispatched,
                    "batch_limit": SWEEP_BATCH_LIMIT,
                    "more_pending": has_more,
                },
            )

        return {"dispatched": dispatched, "more_pending": has_more}
    except Exception:
        # Ausdrücklich mit critical loggen statt den Fehler nur via
        # Celery-FAILURE-State/Observability propagieren zu lassen: in
        # Self-Hosted-Deployments ohne OTEL_EXPORTER_ENDPOINT ist das sonst die
        # einzige Sichtbarkeit für den Ausfall des gesamten täglichen
        # DSGVO-Sweeps — eine fristgebundene Compliance-Pflicht (Art. 17).
        logger.critical(
            "GDPR-Sweep fehlgeschlagen — heutiger Lauf hat KEINE fälligen "
            "Löschungen dispatcht",
            exc_info=True,
        )
        raise
    finally:
        db.close()


@celery_app.task(
    name="tasks.gdpr_tasks.execute_gdpr_deletion",
    bind=True,
    autoretry_for=_TRANSIENT_ERRORS,
    # max_retries sowohl top-level als auch in retry_kwargs, damit
    # Celerys internes Retry und die manuelle
    # ``self.request.retries >= self.max_retries``-Prüfung unten
    # nicht auseinanderlaufen (siehe tasks/import_submissions_task.py:60-64).
    max_retries=3,
    retry_kwargs={"max_retries": 3, "countdown": 300},
)
def execute_gdpr_deletion(self, user_id: int) -> dict:
    """Löscht einen einzelnen fälligen User (DSGVO Art. 17).

    Re-prüft Grace-Period und Storno-Status zum Ausführungszeitpunkt
    (Race-Schutz: der User könnte zwischen Sweep-Dispatch und
    Task-Ausführung storniert haben). Der User wird dabei per
    ``SELECT ... FOR UPDATE`` gelockt, damit ein zeitgleicher
    ``POST /cancel-deletion``-Commit gegen diese Transaktion serialisiert
    wird, statt dass hier mit einem veralteten Snapshot weitergearbeitet
    wird. Bei endgültigem Fehlschlag (letzter Retry-Versuch) wird ein
    Audit-Log-Eintrag mit Status ERROR geschrieben, bevor die Exception
    erneut geworfen wird (Celery markiert den Task dann FAILURE).
    """
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_id).with_for_update().first()
        if user is None:
            logger.info(
                "GDPR-Löschung übersprungen: User %s existiert nicht mehr", user_id
            )
            return {"status": "skipped", "reason": "user_not_found"}

        if not user.deletion_requested_at:
            logger.info("GDPR-Löschung übersprungen: User %s hat storniert", user_id)
            return {"status": "skipped", "reason": "cancelled"}

        if (
            user.scheduled_deletion_date is None
            or user.scheduled_deletion_date > datetime.now(timezone.utc)
        ):
            logger.info(
                "GDPR-Löschung übersprungen: User %s noch nicht fällig", user_id
            )
            return {"status": "skipped", "reason": "not_due"}

        result = delete_user_and_gdpr_data(db, user, action="account_deleted_scheduled")
        return {"status": "deleted", **result}

    except Exception as exc:
        # Erst loggen, DANN rollback — analog api/gdpr.py: schlägt
        # db.rollback() selbst fehl (am ehesten bei genau den
        # OperationalError/ConnectionError-Fällen, für die _TRANSIENT_ERRORS
        # existiert), soll die Diagnose trotzdem im Log stehen, statt von
        # einer Sekundär-Exception verdeckt zu werden.
        logger.error(
            "GDPR-Löschung fehlgeschlagen für User %s: %s",
            user_id,
            exc,
            exc_info=True,
        )
        if isinstance(exc, ZitadelMissingSubError):
            # Einzelnes Konto ohne ``zitadel_sub``: schlägt bei jedem täglichen
            # Sweep erneut fehl und braucht manuelle Klärung (Import nachholen
            # oder Konto bewusst entfernen), die Art.-17-Frist läuft weiter.
            logger.critical(
                "GDPR-Löschung: User %s ohne zitadel_sub, manuell klären "
                "(Runbook EXAMCRAFT-154)",
                user_id,
            )
        elif isinstance(exc, ZitadelError):
            # Dauerhafter Zitadel-Fehler (Konfiguration, Secret, Berechtigung):
            # betrifft in der Regel ALLE Löschungen, nicht nur diesen User.
            # Eigene kritische Zeile, damit es nicht im Strom einzelner
            # Fehlerzeilen untergeht (vgl. fehlende Fly-Secrets TF-776/TF-796).
            logger.critical(
                "GDPR-Löschung: dauerhafter Zitadel-Fehler. Konfiguration und "
                "Fly-Secrets (ZITADEL_*) auf examcraft-celery prüfen: %s",
                exc,
            )
        db.rollback()
        # "Letzter Versuch" bedeutet zweierlei: entweder Celery hat die
        # konfigurierten Retries ausgeschöpft (transiente Fehler, siehe
        # _TRANSIENT_ERRORS), oder der Fehler ist gar nicht retry-fähig
        # (autoretry_for greift nicht) — dann gibt es nie einen weiteren
        # Versuch und dieser hier IST bereits der letzte. Ohne den zweiten
        # Fall würde ein permanenter Programmfehler (z. B. IntegrityError
        # durch eine fehlende FK-Policy) NIE einen Audit-Log-Eintrag
        # bekommen, weil `self.request.retries` bei einem nicht-retry-fähigen
        # Fehler für immer 0 bleibt.
        is_final_attempt = self.request.retries >= self.max_retries or not isinstance(
            exc, _TRANSIENT_ERRORS
        )
        if is_final_attempt:
            # Bewusst NICHT fail-closed (kein `raise` bei None): die
            # ursprüngliche Exception wird unten ohnehin re-raised und
            # propagiert zu Celery (FAILURE-State) bzw. an Specula — das
            # Fehlschlags-Audit-Log ist damit best effort, nicht die einzige
            # Sichtbarkeit. Ein fail-closed `raise` wie in
            # `gdpr_deletion_service.delete_user_and_gdpr_data` würde hier
            # nur eine zweite Exception innerhalb des except-Blocks riskieren
            # (und die erste, eigentliche Fehlerursache verdecken); der
            # `is None`-Check unten sorgt trotzdem für ein sichtbares Signal.
            failure_audit_entry = AuditService.log_action(
                db=db,
                action="gdpr_scheduled_deletion_failed",
                user_id=user_id,
                resource_type=AuditService.RESOURCE_USER,
                resource_id=str(user_id),
                status=AuditService.STATUS_ERROR,
                error_message=str(exc),
            )
            if failure_audit_entry is None:
                logger.critical(
                    "GDPR-Löschung endgültig fehlgeschlagen für User %s UND "
                    "das Fehlschlags-Audit-Log konnte ebenfalls nicht "
                    "geschrieben werden",
                    user_id,
                )
        raise
    finally:
        db.close()


class VectorRetryFailed(RuntimeError):
    """Mindestens eine Qdrant-Löschung ist im Retry-Lauf fehlgeschlagen.

    Wird nach dem Festhalten der Fehlversuche geworfen, damit Celery den Lauf
    als FAILURE führt (Flower, Result-Backend, Failure-Monitoring).
    """


def _purge_confirmed(document_ids: list[int]) -> None:
    """Löscht die Chunks und verlangt eine echte Bestätigung.

    ``skipped`` (kein echter Vektordienst, z. B. ``DEPLOYMENT_MODE`` fehlt im
    Worker) zählt als Fehlschlag: Vormerkungen entstehen nur durch einen
    Fehler im Betrieb mit Qdrant und dürfen nie ohne Löschung verschwinden.
    """
    status = purge_document_vectors(document_ids)
    if status != "deleted":
        raise RuntimeError(
            "Kein echter Vektordienst im Worker (Ergebnis "
            f"'{status}'); DEPLOYMENT_MODE und Premium-Paket prüfen"
        )


_ISOLATION_GIVE_UP_STREAK = 3


def _purge_isolating(
    document_ids: list[int], ok: list[int], errors: dict[int, str]
) -> None:
    """Löscht in Chunks und isoliert bei Teilausfall einzelne Dokumente.

    Füllt ``ok`` (bestätigt gelöscht) und ``errors`` (ID -> Fehlertext) direkt
    in die übergebenen Container, damit ein Abbruch durch das Zeitlimit (der
    Aufrufer fängt ``SoftTimeLimitExceeded``) den bisherigen Fortschritt nicht
    verliert.

    Ein fehlgeschlagener Chunk mit mehreren Dokumenten wird einzeln pro
    Dokument wiederholt, damit ein einzelner Fehlerfall die übrigen nicht
    blockiert. Läuft weder ein Chunk noch eine Einzellöschung durch und
    scheitern ``_ISOLATION_GIVE_UP_STREAK`` Einzelversuche in Folge, gilt
    Qdrant als gestört: der Rest wird nicht mehr einzeln versucht.
    """
    size = VECTOR_RETRY_CHUNK_SIZE
    failed_chunks: list[tuple[list[int], str]] = []
    for i in range(0, len(document_ids), size):
        chunk = document_ids[i : i + size]
        try:
            _purge_confirmed(chunk)
            ok.extend(chunk)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            logger.warning(
                "GDPR-Qdrant-Retry: Chunk mit %s Dokumenten fehlgeschlagen: %s",
                len(chunk),
                chunk,
                exc_info=True,
            )
            failed_chunks.append((chunk, f"{type(exc).__name__}: {exc}"[:1000]))

    reachable = bool(ok)
    streak = 0
    for chunk, message in failed_chunks:
        if len(chunk) == 1:
            errors[chunk[0]] = message
            continue
        for doc_id in chunk:
            if not reachable and streak >= _ISOLATION_GIVE_UP_STREAK:
                errors[doc_id] = message
                continue
            try:
                _purge_confirmed([doc_id])
                ok.append(doc_id)
                reachable = True
                streak = 0
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:
                logger.error(
                    "GDPR-Qdrant-Retry: Dokument %s konnte nicht gelöscht werden",
                    doc_id,
                    exc_info=True,
                )
                errors[doc_id] = f"{type(exc).__name__}: {exc}"[:1000]
                streak += 1


@celery_app.task(name="tasks.gdpr_tasks.retry_pending_vector_deletions")
def retry_pending_vector_deletions() -> dict:
    """Stündlicher Beat-Job: wiederholt fehlgeschlagene Qdrant-Löschungen.

    Die Zeilen in ``pending_vector_deletions`` entstehen mit der Konto-
    Löschung (EXAMCRAFT-298). Der Job löscht die Chunks chunkweise
    (``_purge_isolating``) und entfernt die Vormerkungen erst, wenn Qdrant die
    Löschung bestätigt hat. Qdrant-Delete ist idempotent, ein doppelter Lauf
    schadet nicht.

    Reihenfolge: zuerst die Fehlversuche festhalten, dann Nachweis und
    Entfernen der bestätigten Vormerkungen, zuletzt ``VectorRetryFailed``
    werfen (Celery-FAILURE), falls etwas offen blieb. Läuft das Zeitlimit ab,
    wird der bis dahin erreichte Stand ebenso festgehalten.
    """
    db = SessionLocal()
    try:
        rows = (
            db.query(PendingVectorDeletion)
            .order_by(
                PendingVectorDeletion.last_attempt_at.asc().nulls_first(),
                PendingVectorDeletion.id,
            )
            .limit(VECTOR_RETRY_BATCH_LIMIT)
            .all()
        )
        if not rows:
            return {"pending": 0, "deleted": 0, "failed": 0}

        # Plain Werte vor jedem Commit lesen (expire_on_commit würde die Zeilen
        # neu laden, der Zähler wäre dann schon erhöht).
        row_id_by_doc = {row.document_id: row.id for row in rows}
        attempts_by_doc = {row.document_id: (row.attempts or 0) for row in rows}
        now = datetime.now(timezone.utc)

        ok_docs: list[int] = []
        errors: dict[int, str] = {}
        timed_out = False
        try:
            _purge_isolating(list(row_id_by_doc), ok_docs, errors)
        except SoftTimeLimitExceeded:
            timed_out = True
            logger.critical(
                "GDPR-Qdrant-Retry: Zeitlimit erreicht, %s bestätigt, %s "
                "fehlgeschlagen, Rest im nächsten Lauf",
                len(ok_docs),
                len(errors),
            )

        if errors:
            _record_retry_failures(db, errors, row_id_by_doc, attempts_by_doc, now)

        if ok_docs:
            # Audit und Löschen der Vormerkungen in EINER Transaktion: kein
            # Nachweis ohne Löschung und keine Löschung ohne Nachweis.
            audit_entry = AuditService.log_action(
                db=db,
                action="gdpr_vector_cleanup_completed",
                resource_type=AuditService.RESOURCE_DOCUMENT,
                additional_data={"document_ids": ok_docs, "result": "deleted"},
                commit=False,
            )
            if audit_entry is None:
                raise RuntimeError(
                    "Audit-Eintrag gdpr_vector_cleanup_completed konnte nicht "
                    "geschrieben werden, Vormerkungen bleiben bestehen"
                )
            db.query(PendingVectorDeletion).filter(
                PendingVectorDeletion.id.in_([row_id_by_doc[d] for d in ok_docs])
            ).delete(synchronize_session=False)
            db.commit()
            logger.info("GDPR-Qdrant-Retry: %s Dokumente bereinigt", len(ok_docs))

        if errors or timed_out:
            raise VectorRetryFailed(
                f"{len(errors)} von {len(rows)} Qdrant-Löschungen fehlgeschlagen"
                + (" (Zeitlimit)" if timed_out else "")
            )
        return {"pending": len(rows), "deleted": len(ok_docs), "failed": 0}
    except VectorRetryFailed:
        raise
    except Exception:
        # Erst loggen, dann Rollback: scheitert der Rollback selbst, steht die
        # Diagnose trotzdem im Log.
        logger.critical("GDPR-Qdrant-Retry-Job abgestürzt", exc_info=True)
        db.rollback()
        raise
    finally:
        db.close()


def _purge_prompt_confirmed(prompt_ids: list[str]) -> None:
    """Löscht die Prompt-Vektoren und verlangt eine echte Bestätigung."""
    status = purge_prompt_vectors(prompt_ids)
    if status != "deleted":
        raise RuntimeError(
            f"Kein echter Vektordienst im Worker (Ergebnis '{status}'); "
            "DEPLOYMENT_MODE und Premium-Paket prüfen"
        )


def _purge_prompts_isolating(
    prompt_ids: list[str], ok: list[str], errors: dict[str, str]
) -> None:
    """Löscht den Batch auf einmal, bei Fehlschlag einzeln je Prompt.

    Ein einzelner kaputter Wert blockiert so nicht die übrigen. Nach
    ``_ISOLATION_GIVE_UP_STREAK`` Einzelfehlschlägen in Folge ohne Erfolg gilt
    Qdrant als gestört und der Rest wird nicht mehr einzeln versucht.
    """
    try:
        _purge_prompt_confirmed(prompt_ids)
        ok.extend(prompt_ids)
        return
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        batch_message = f"{type(exc).__name__}: {exc}"[:1000]
        logger.warning(
            "GDPR-Prompt-Vektor-Retry: Batch mit %s Prompts fehlgeschlagen",
            len(prompt_ids),
            exc_info=True,
        )
    if len(prompt_ids) == 1:
        errors[prompt_ids[0]] = batch_message
        return
    streak = 0
    for prompt_id in prompt_ids:
        if streak >= _ISOLATION_GIVE_UP_STREAK:
            errors[prompt_id] = batch_message
            continue
        try:
            _purge_prompt_confirmed([prompt_id])
            ok.append(prompt_id)
            streak = 0
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            errors[prompt_id] = f"{type(exc).__name__}: {exc}"[:1000]
            streak += 1


def _record_prompt_retry_failures(
    db,
    failed: list[str],
    errors: dict[str, str],
    id_by_prompt: dict[str, int],
    now: datetime,
) -> None:
    """Schreibt Versuche und Fehlertext an die fehlgeschlagenen Zeilen. Wirft nie."""
    by_message: dict[str, list[int]] = {}
    for prompt_id in failed:
        message = errors.get(prompt_id, "Zeitlimit erreicht")
        by_message.setdefault(message, []).append(id_by_prompt[prompt_id])
    try:
        for message, ids in by_message.items():
            db.query(PendingPromptVectorDeletion).filter(
                PendingPromptVectorDeletion.id.in_(ids)
            ).update(
                {
                    PendingPromptVectorDeletion.attempts: PendingPromptVectorDeletion.attempts
                    + 1,
                    PendingPromptVectorDeletion.last_error: message,
                    PendingPromptVectorDeletion.last_attempt_at: now,
                },
                synchronize_session=False,
            )
        db.commit()
    except Exception:
        logger.critical(
            "GDPR-Prompt-Vektor-Retry: Fehlversuche konnten nicht festgehalten "
            "werden (Prompts %s)",
            sorted(failed),
            exc_info=True,
        )
        db.rollback()


@celery_app.task(name="tasks.gdpr_tasks.retry_pending_prompt_vector_deletions")
def retry_pending_prompt_vector_deletions() -> dict:
    """Stündlicher Beat-Job: wiederholt fehlgeschlagene Prompt-Vektor-Löschungen.

    Die Zeilen in ``pending_prompt_vector_deletions`` entstehen mit der Konto-
    Löschung (EXAMCRAFT-299). Die Vormerkungen werden erst entfernt, wenn Qdrant
    die Löschung bestätigt hat (``skipped`` zählt als Fehlschlag). Qdrant-Delete
    ist idempotent. Bei Fehlschlag werden Versuche und Fehlertext festgehalten
    und ``VectorRetryFailed`` geworfen (Celery-FAILURE).
    """
    db = SessionLocal()
    try:
        rows = (
            db.query(PendingPromptVectorDeletion)
            .order_by(
                PendingPromptVectorDeletion.last_attempt_at.asc().nulls_first(),
                PendingPromptVectorDeletion.id,
            )
            .limit(VECTOR_RETRY_CHUNK_SIZE)
            .all()
        )
        if not rows:
            return {"pending": 0, "deleted": 0, "failed": 0}
        id_by_prompt = {row.prompt_id: row.id for row in rows}
        attempts = max((row.attempts or 0) for row in rows) + 1
        ok_prompts: list[str] = []
        errors: dict[str, str] = {}
        try:
            _purge_prompts_isolating(list(id_by_prompt), ok_prompts, errors)
        except SoftTimeLimitExceeded:
            logger.critical(
                "GDPR-Prompt-Vektor-Retry: Zeitlimit erreicht, %s bestätigt, "
                "Rest im nächsten Lauf",
                len(ok_prompts),
            )
        failed_prompts = [p for p in id_by_prompt if p not in ok_prompts]
        if failed_prompts:
            log = (
                logger.critical
                if attempts >= VECTOR_RETRY_ALERT_ATTEMPTS
                else logger.error
            )
            log(
                "GDPR-Prompt-Vektor-Retry fehlgeschlagen (%s Prompts, Versuch %s): "
                "Prompt-Vektoren verbleiben in Qdrant. Fehler je Prompt: %s",
                len(failed_prompts),
                attempts,
                errors,
            )
            _record_prompt_retry_failures(
                db, failed_prompts, errors, id_by_prompt, datetime.now(timezone.utc)
            )
        if not ok_prompts:
            raise VectorRetryFailed(
                f"Prompt-Vektor-Löschung für {len(failed_prompts)} Prompts "
                "fehlgeschlagen"
            )
        prompt_ids = ok_prompts
        row_ids = [id_by_prompt[p] for p in ok_prompts]

        audit_entry = AuditService.log_action(
            db=db,
            action="gdpr_prompt_vector_cleanup_completed",
            resource_type=AuditService.RESOURCE_PROMPT,
            additional_data={"prompt_ids": prompt_ids, "result": "deleted"},
            commit=False,
        )
        if audit_entry is None:
            # Reihenfolge fortschreiben, sonst liefert der nächste Lauf dieselben
            # Zeilen und der Rest verhungert.
            db.rollback()
            db.query(PendingPromptVectorDeletion).filter(
                PendingPromptVectorDeletion.id.in_(row_ids)
            ).update(
                {
                    PendingPromptVectorDeletion.last_attempt_at: datetime.now(
                        timezone.utc
                    )
                },
                synchronize_session=False,
            )
            db.commit()
            raise RuntimeError(
                "Audit-Eintrag gdpr_prompt_vector_cleanup_completed konnte nicht "
                "geschrieben werden, Vormerkungen bleiben bestehen"
            )
        db.query(PendingPromptVectorDeletion).filter(
            PendingPromptVectorDeletion.id.in_(row_ids)
        ).delete(synchronize_session=False)
        db.commit()
        logger.info("GDPR-Prompt-Vektor-Retry: %s Prompts bereinigt", len(prompt_ids))
        if failed_prompts:
            raise VectorRetryFailed(
                f"{len(failed_prompts)} von {len(rows)} Prompt-Vektor-Löschungen "
                "fehlgeschlagen"
            )
        return {"pending": len(rows), "deleted": len(prompt_ids), "failed": 0}
    except VectorRetryFailed:
        raise
    except Exception:
        logger.critical("GDPR-Prompt-Vektor-Retry-Job abgestürzt", exc_info=True)
        db.rollback()
        raise
    finally:
        db.close()


def _record_retry_failures(
    db,
    errors: dict[int, str],
    row_id_by_doc: dict[int, int],
    attempts_by_doc: dict[int, int],
    now: datetime,
) -> None:
    """Loggt alle Fehlschläge und schreibt Versuche und Fehlertext an die Zeilen.

    Scheitert das Festhalten selbst, stehen alle Dokument-IDs und Fehlertexte
    im CRITICAL-Log, damit nichts verloren geht. Wirft nie.
    """
    attempts = max(attempts_by_doc[d] for d in errors) + 1
    log = logger.critical if attempts >= VECTOR_RETRY_ALERT_ATTEMPTS else logger.error
    log(
        "GDPR-Qdrant-Retry fehlgeschlagen (%s Dokumente, höchstens %s Versuche): "
        "Chunks mit Dokumenttext verbleiben in Qdrant. Fehler je Dokument: %s",
        len(errors),
        attempts,
        errors,
    )
    # Bulk-Update pro Fehlertext statt Zuweisung pro Zeile: tolerant gegenüber
    # Zeilen, die parallel entfernt wurden.
    by_message: dict[str, list[int]] = {}
    for doc_id, message in errors.items():
        by_message.setdefault(message, []).append(row_id_by_doc[doc_id])
    try:
        for message, ids in by_message.items():
            db.query(PendingVectorDeletion).filter(
                PendingVectorDeletion.id.in_(ids)
            ).update(
                {
                    PendingVectorDeletion.attempts: PendingVectorDeletion.attempts + 1,
                    PendingVectorDeletion.last_error: message,
                    PendingVectorDeletion.last_attempt_at: now,
                },
                synchronize_session=False,
            )
        db.commit()
    except Exception:
        logger.critical(
            "GDPR-Qdrant-Retry: Fehlversuche konnten nicht festgehalten werden "
            "(Dokumente %s)",
            sorted(errors),
            exc_info=True,
        )
        db.rollback()
