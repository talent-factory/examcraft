"""GDPR Scheduled Deletion (TF-745).

Führt die im DSGVO-Löschantrag (`api/gdpr.py::request_account_deletion`)
zugesagte automatische Löschung nach Ablauf der 30-Tage-Widerrufsfrist aus.
Siehe docs/superpowers/specs/2026-08-27-tf745-gdpr-scheduled-deletion-design.md.
"""

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import func
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as SATimeoutError
from sqlalchemy.orm import Session

from celery.exceptions import SoftTimeLimitExceeded

from celery_app import celery_app
from database import SessionLocal
from models.auth import AuditLog, User
from models.document import Document
from models.pending_vector_deletion import PendingVectorDeletion
from services.audit_service import AuditService
from services.gdpr_deletion_service import (
    DOCUMENT_VECTORS,
    PROMPT_VECTORS,
    VectorDeletionPath,
    complete_vector_deletion,
    delete_user_and_gdpr_data,
    error_text,
    newest_marker_id,
    purge_document_vectors,
    purge_prompt_vectors,
    record_failed_attempt,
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


_ISOLATION_GIVE_UP_STREAK = 3


@contextmanager
def _retry_session(path: VectorDeletionPath) -> Iterator[Session]:
    """DB-Session eines Retry-Laufs; ein Absturz wird geloggt und zurückgerollt."""
    db = SessionLocal()
    try:
        yield db
    except VectorRetryFailed:
        raise
    except Exception:
        # Erst loggen, dann Rollback: scheitert der Rollback selbst, steht die
        # Diagnose trotzdem im Log.
        logger.critical(f"GDPR-Retry-Job abgestürzt ({path.label})", exc_info=True)
        db.rollback()
        raise
    finally:
        db.close()


def _pending_attempts(db: Session, path: VectorDeletionPath, limit: int) -> dict:
    """Vorgemerkte IDs mit bisheriger Zahl der Versuche, älteste Versuche zuerst.

    Plain Werte statt ORM-Zeilen: expire_on_commit würde die Zeilen nach einem
    Commit neu laden, der Zähler wäre dann schon erhöht.
    """
    rows = (
        db.query(path.model)
        .order_by(path.model.last_attempt_at.asc().nulls_first(), path.model.id)
        .limit(limit)
        .all()
    )
    return {getattr(row, path.key): (row.attempts or 0) for row in rows}


def _purge_confirmed(purge: Callable[[list], str], ids: list) -> None:
    """Löscht die Vektoren und verlangt eine echte Bestätigung.

    ``skipped`` (kein echter Vektordienst, z. B. ``DEPLOYMENT_MODE`` fehlt im
    Worker) zählt als Fehlschlag: Was hier noch vorgemerkt ist, stammt aus dem
    Betrieb mit Qdrant und darf nie ohne Löschung verschwinden.
    """
    status = purge(ids)
    if status != "deleted":
        raise RuntimeError(
            "Kein echter Vektordienst im Worker (Ergebnis "
            f"'{status}'); DEPLOYMENT_MODE und Premium-Paket prüfen"
        )


def _purge_isolating(
    path: VectorDeletionPath,
    purge: Callable[[list], str],
    ids: list,
    ok: list,
    errors: dict,
) -> None:
    """Löscht in Chunks und isoliert bei Teilausfall einzelne IDs.

    Füllt ``ok`` (bestätigt gelöscht) und ``errors`` (ID -> Fehlertext) direkt
    in die übergebenen Container, damit ein Abbruch durch das Zeitlimit den
    bisherigen Fortschritt nicht verliert.

    Ein fehlgeschlagener Chunk wird einzeln pro ID wiederholt, damit ein
    einzelner Fehlerfall die übrigen nicht blockiert. Scheitern
    ``_ISOLATION_GIVE_UP_STREAK`` Einzelversuche in Folge, gilt Qdrant als
    gestört und der Rest wird nicht mehr einzeln versucht. Bei Dokumenten gilt
    das nur, solange im Lauf noch keine Löschung gelang
    (``path.gives_up_despite_success``).
    """
    size = VECTOR_RETRY_CHUNK_SIZE
    failed_chunks: list[tuple[list, str]] = []
    for i in range(0, len(ids), size):
        chunk = ids[i : i + size]
        try:
            _purge_confirmed(purge, chunk)
            ok.extend(chunk)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            logger.warning(
                f"GDPR-Retry: Chunk mit %s IDs fehlgeschlagen ({path.label} %s)",
                len(chunk),
                chunk,
                exc_info=True,
            )
            failed_chunks.append((chunk, error_text(exc)))

    streak = 0
    for chunk, message in failed_chunks:
        if len(chunk) == 1:
            errors[chunk[0]] = message
            continue
        for single in chunk:
            if streak >= _ISOLATION_GIVE_UP_STREAK and (
                path.gives_up_despite_success or not ok
            ):
                errors[single] = message
                continue
            try:
                _purge_confirmed(purge, [single])
                ok.append(single)
                streak = 0
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:
                if path.logs_single_failures:
                    logger.error(
                        f"GDPR-Retry: {path.label} %s konnten nicht gelöscht werden",
                        single,
                        exc_info=True,
                    )
                errors[single] = error_text(exc)
                streak += 1


def _purge_pending(
    path: VectorDeletionPath, purge: Callable[[list], str], ids: list
) -> tuple[list, dict, bool]:
    """Löscht die Vektoren und liefert ``(ok, errors, timed_out)``.

    Läuft das Zeitlimit ab, enthält das Ergebnis den bis dahin erreichten Stand.
    """
    ok: list = []
    errors: dict = {}
    try:
        _purge_isolating(path, purge, ids, ok, errors)
    except SoftTimeLimitExceeded:
        logger.critical(
            f"GDPR-Retry: Zeitlimit erreicht ({path.label}), %s bestätigt, %s "
            "fehlgeschlagen, Rest im nächsten Lauf",
            len(ok),
            len(errors),
        )
        return ok, errors, True
    return ok, errors, False


def _record_retry_failures(
    db: Session, path: VectorDeletionPath, errors: dict, attempts: int, now: datetime
) -> None:
    """Loggt alle Fehlschläge und schreibt Versuche und Fehlertext an die Zeilen.

    ``attempts`` dient nur Log-Stufe und Logtext, der Zähler in der DB steigt
    unabhängig davon um 1. Scheitert das Festhalten selbst, stehen die IDs im
    CRITICAL-Log, damit nichts verloren geht.
    """
    log = logger.critical if attempts >= VECTOR_RETRY_ALERT_ATTEMPTS else logger.error
    log(
        f"GDPR-Retry fehlgeschlagen: {path.label} verbleiben in Qdrant (%s IDs, "
        "höchstens %s Versuche). Fehler je ID: %s",
        len(errors),
        attempts,
        errors,
    )
    by_message: dict[str, list] = {}
    for failed_id, message in errors.items():
        by_message.setdefault(message, []).append(failed_id)
    try:
        for message, ids in by_message.items():
            record_failed_attempt(db, path, ids, message, now)
        db.commit()
    except Exception:
        logger.critical(
            "GDPR-Retry: Fehlversuche konnten nicht festgehalten werden "
            f"({path.label} %s)",
            sorted(errors),
            exc_info=True,
        )
        db.rollback()


def _drop_markers_of_existing_documents(db: Session) -> None:
    """Verwirft Vormerkungen, deren Dokument es gibt.

    Löschung und Vormerkung werden gemeinsam committet. Existiert das Dokument,
    wurde die ID neu vergeben (z. B. nach dem Einspielen eines Backups), und der
    Job würde die Chunks eines lebenden Dokuments löschen. Entfernt wird nur die
    gelesene Zeile: Wird das Dokument gerade gelöscht, ist dessen Vormerkung neu.
    """
    stale = dict(
        db.query(PendingVectorDeletion.id, PendingVectorDeletion.document_id)
        .filter(PendingVectorDeletion.document_id.in_(db.query(Document.id)))
        .tuples()
    )
    if not stale:
        return
    db.query(PendingVectorDeletion).filter(PendingVectorDeletion.id.in_(stale)).delete(
        synchronize_session=False
    )
    db.commit()
    logger.warning(
        "GDPR-Retry: Vormerkungen verworfen, die Dokumente existieren: %s",
        sorted(stale.values()),
    )


def _missing_audit_error(path: VectorDeletionPath) -> RuntimeError:
    return RuntimeError(
        f"Audit-Eintrag {path.completed_action} konnte nicht geschrieben werden, "
        "Vormerkungen bleiben bestehen"
    )


# Die beiden Jobs teilen sich die Bausteine oben, die Abläufe bleiben bewusst
# getrennt: sie unterscheiden sich bei Menge pro Lauf, Zeitlimit, Alarm-Schwelle,
# Zeitstempel und fehlendem Nachweis (EXAMCRAFT-304, siehe
# test_ex304_vector_deletion_parity.py).


@celery_app.task(name="tasks.gdpr_tasks.retry_pending_vector_deletions")
def retry_pending_vector_deletions() -> dict:
    """Stündlicher Beat-Job: wiederholt fehlgeschlagene Qdrant-Löschungen.

    Die Zeilen in ``pending_vector_deletions`` entstehen mit der Löschung eines
    Kontos (EXAMCRAFT-298) oder Dokuments (EXAMCRAFT-436). Der Job löscht die Chunks chunkweise
    (``_purge_isolating``) und entfernt die Vormerkungen erst, wenn Qdrant die
    Löschung bestätigt hat. Qdrant-Delete ist idempotent, ein doppelter Lauf
    schadet nicht.

    Reihenfolge: zuerst die Fehlversuche festhalten, dann Nachweis und
    Entfernen der bestätigten Vormerkungen, zuletzt ``VectorRetryFailed``
    werfen (Celery-FAILURE), falls etwas offen blieb. Läuft das Zeitlimit ab,
    wird der bis dahin erreichte Stand ebenso festgehalten; nicht mehr
    versuchte Zeilen bleiben unverändert.
    """
    path = DOCUMENT_VECTORS
    with _retry_session(path) as db:
        _drop_markers_of_existing_documents(db)
        pending = _pending_attempts(db, path, VECTOR_RETRY_BATCH_LIMIT)
        if not pending:
            return {"pending": 0, "deleted": 0, "failed": 0}
        now = datetime.now(timezone.utc)
        up_to_id = newest_marker_id(db, path)
        ok, errors, timed_out = _purge_pending(
            path, purge_document_vectors, list(pending)
        )
        if errors:
            attempts = max(pending[doc_id] for doc_id in errors) + 1
            _record_retry_failures(db, path, errors, attempts, now)
        if ok:
            if not complete_vector_deletion(db, path, ok, up_to_id):
                raise _missing_audit_error(path)
            logger.info("GDPR-Retry: %s Dokumente bereinigt", len(ok))
        if errors or timed_out:
            raise VectorRetryFailed(
                f"{len(errors)} von {len(pending)} Qdrant-Löschungen fehlgeschlagen"
                + (" (Zeitlimit)" if timed_out else "")
            )
        return {"pending": len(pending), "deleted": len(ok), "failed": 0}


@celery_app.task(name="tasks.gdpr_tasks.retry_pending_prompt_vector_deletions")
def retry_pending_prompt_vector_deletions() -> dict:
    """Stündlicher Beat-Job: wiederholt fehlgeschlagene Prompt-Vektor-Löschungen.

    Die Zeilen in ``pending_prompt_vector_deletions`` entstehen mit der Konto-
    Löschung (EXAMCRAFT-299). Ablauf wie ``retry_pending_vector_deletions``, mit
    diesen Unterschieden (weitere in ``PROMPT_VECTORS``): ein Chunk pro Lauf,
    beim Zeitlimit zählen auch die nicht mehr versuchten Zeilen als
    Fehlversuch, die Alarm-Schwelle gilt für den ganzen Batch, der Zeitstempel
    des Fehlversuchs entsteht nach dem Löschversuch, und ohne Nachweis rücken
    die Zeilen in der Reihenfolge nach hinten.
    """
    path = PROMPT_VECTORS
    with _retry_session(path) as db:
        pending = _pending_attempts(db, path, VECTOR_RETRY_CHUNK_SIZE)
        if not pending:
            return {"pending": 0, "deleted": 0, "failed": 0}
        ok, errors, _ = _purge_pending(path, purge_prompt_vectors, list(pending))
        failed = {
            prompt_id: errors.get(prompt_id, "Zeitlimit erreicht")
            for prompt_id in pending
            if prompt_id not in ok
        }
        if failed:
            attempts = max(pending.values()) + 1
            _record_retry_failures(
                db, path, failed, attempts, datetime.now(timezone.utc)
            )
        if ok:
            if not complete_vector_deletion(db, path, ok):
                # Reihenfolge fortschreiben, sonst liefert der nächste Lauf
                # dieselben Zeilen und der Rest verhungert.
                db.rollback()
                path.markers(db, ok).update(
                    {path.model.last_attempt_at: datetime.now(timezone.utc)},
                    synchronize_session=False,
                )
                db.commit()
                raise _missing_audit_error(path)
            logger.info("GDPR-Retry: %s Prompts bereinigt", len(ok))
        if failed:
            raise VectorRetryFailed(
                f"{len(failed)} von {len(pending)} Prompt-Vektor-Löschungen "
                "fehlgeschlagen"
            )
        return {"pending": len(pending), "deleted": len(ok), "failed": 0}
