"""GDPR-Löschservice (TF-745).

Löscht einen User endgültig (DSGVO Art. 17) und alle mit ihm verknüpften
Daten. Der Daten-Fanout läuft dabei über die bereits im Schema kodierte
Retention-Policy:

  - Hart gelöscht (FK ondelete=CASCADE): Documents, OAuthAccounts, AuthSessions,
    OrgUnit-Mitgliedschaften, QuestionGenerationJobs, GitImportJobs
    (EXAMCRAFT-278), Portfolio-Assessments samt Phasenresultaten, Jobs und
    Dokumenten (Premium, EXAMCRAFT-61), Rollen-Zuordnungen, Prompt-Wizard-Sitzungen
    (WizardSessions, Premium), Chat-Sitzungen (ChatSessions, Premium),
    persönliche Dokument-Tags (DocumentPersonalTags), Help-Center-Daten
    (HelpOnboardingProgress, HelpConversations, HelpDismissedHints).
  - Anonymisiert, Zeile bleibt (FK ondelete=SET NULL): Exams,
    QuestionReviews, QuestionVersions (created_by + reviewed_by,
    EXAMCRAFT-192), AuditLogs (user_id + impersonator_user_id),
    ImpersonationSessions, Grades/GradeHistory/ImportJobs/
    MoodleFeedbackPushJobs (Noten-/Import-Audit-Trail), Tags,
    TagMergeLogs, CompetencyFrameworks, Subscriptions, Prompts (Premium),
    HelpFaqCache (approved_by). Beendete ImportJobs löscht unabhängig davon
    ein täglicher Lauf nach 90 Tagen (EXAMCRAFT-369).

  Diese Liste ist der Stand zum Zeitpunkt dieses Reviews, von Hand gegen
  jede ``ForeignKey("users.id", ...)``-Deklaration in core/backend/models
  und premium/backend/models abgeglichen — sie kann bei neuen Tabellen
  wieder driften. ``test_users_fk_ondelete_policy.py`` sichert NUR ab, dass
  jede tatsächliche FK eine gültige Policy (CASCADE/SET NULL) hat — es
  prüft NICHT, ob diese Aufzählung hier vollständig ist, und deckt nur
  Core-Modelle ab (Premium-Modelle sind in der Standard-Core-Testsuite
  nicht registriert). Diese Aufzählung bleibt also Handarbeit.

Qdrant-Vektoren (EXAMCRAFT-205): Die Chunks der Dokumente enthalten
Dokumenttext und sind damit personenbezogen. Die FK-Cascade erreicht Qdrant
nicht; ``_delete_document_vectors`` entfernt sie nach dem Commit. Die
Dokument-IDs werden vorher in derselben Transaktion in
``pending_vector_deletions`` vorgemerkt (EXAMCRAFT-298): fällt Qdrant aus,
wiederholt der Celery-Job ``tasks.gdpr_tasks.retry_pending_vector_deletions``
die Löschung. Im Core-Paket ohne Premium gibt es keine Vektoren, der
Platzhalter wird übersprungen.

Einzelne Dokumente (EXAMCRAFT-436): ``DocumentService.delete_document`` nutzt
für die Chunks denselben Weg (Vormerkung in der Transaktion der Löschung,
Qdrant nach dem Commit, Retry-Job), siehe ``record_document_vector_deletion``.

Prompt-Vektoren (EXAMCRAFT-299): Private Prompts (Tier ``private``) sind nach
der Löschung für niemanden mehr lesbar (``user_id`` -> NULL); ihre Vektoren in
Qdrant sind aus dem Prompt-Text berechnet. Sie werden wie die Dokument-Chunks
vorgemerkt (``pending_prompt_vector_deletions``) und nach dem Commit entfernt.
Prompts der Tiers team/institution/institution_default sind geteilte Inhalte
der Organisation und bleiben (anonymisiert) samt Vektor bestehen.

Beide Pfade teilen sich die Hilfsfunktionen, beschrieben durch je einen
``VectorDeletionPath`` (EXAMCRAFT-304). Bewusste Unterschiede stehen dort als
Felder oder in den beiden Retry-Jobs (``tasks/gdpr_tasks.py``). Dazu kommt:
Prompts werden nur im Full-Betrieb vorgemerkt
(``_collect_prompt_vector_deletions``), Dokumente immer.

Hochgeladene Dateien (S3 oder lokale Disk) werden explizit entfernt
(``_delete_document_files``) — die FK-Cascade löscht nur die
``documents``-Zeilen, nicht die zugehörigen Objekte im Storage. Die Pfade
werden VOR dem Löschen eingesammelt (danach ist die Document->User-
Zuordnung weg), die Dateien selbst aber bewusst erst NACH dem
erfolgreichen ``db.commit()`` entfernt — sonst wären sie bei einem
Commit-Fehlschlag unwiederbringlich weg, obwohl der User dank Rollback
weiterhin existiert. Details siehe ``_delete_document_files``-Docstring.

Siehe docs/superpowers/specs/2026-08-27-tf745-gdpr-scheduled-deletion-design.md
für die vollständige Analyse der FK-Policy und die Design-Entscheidungen.
"""

import asyncio
import logging
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Query, Session

from models.auth import User
from models.document import Document
from models.pending_prompt_vector_deletion import PendingPromptVectorDeletion
from models.pending_vector_deletion import PendingVectorDeletion
from services.audit_service import AuditService
from services.storage_service import storage_service
from services.vector_service_factory import get_vector_service
from services.zitadel_user_service import (
    ZitadelMissingSubError,
    delete_zitadel_user,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class VectorDeletionPath:
    """Parameter der gemeinsamen Hilfsfunktionen für einen der Löschpfade.

    Die Purge-Funktion gehört nicht dazu, die Aufrufer übergeben sie. Weitere
    Unterschiede stehen in den Retry-Jobs (``tasks/gdpr_tasks.py``).
    """

    model: type
    # Schlüsselspalte im Modell; mit angehängtem «s» der Schlüssel im Audit-Eintrag.
    key: str
    # Bezeichnung der Vektoren in Logmeldungen, gefolgt von der ID-Liste.
    label: str
    resource_type: str
    pending_action: str
    completed_action: str
    # ``skipped`` nach dem Commit: Ohne Vektordienst gibt es keine Dokument-
    # Chunks, die Vormerkung entfällt. Prompts werden nur im Full-Betrieb
    # vorgemerkt, ``skipped`` ist dort ein Konfigurationsfehler dieses
    # Prozesses und ein Worker mit Qdrant holt die Löschung nach.
    keeps_marker_on_skip: bool
    # Retry-Job: Einzelversuche nach mehreren Fehlschlägen in Folge auch dann
    # abbrechen, wenn vorher schon eine Löschung gelang.
    gives_up_despite_success: bool
    # Retry-Job: jeden Einzelfehlschlag mit Stacktrace loggen, nicht nur die
    # Zusammenfassung am Ende.
    logs_single_failures: bool

    def markers(self, db: Session, ids: list) -> Query:
        """Vormerkungen zu den gegebenen Dokument- bzw. Prompt-IDs."""
        return db.query(self.model).filter(getattr(self.model, self.key).in_(ids))

    def audit_data(self, ids: list) -> dict:
        return {f"{self.key}s": ids}


DOCUMENT_VECTORS = VectorDeletionPath(
    model=PendingVectorDeletion,
    key="document_id",
    label="Qdrant-Chunks (Dokumenttext) der Dokumente",
    resource_type=AuditService.RESOURCE_DOCUMENT,
    pending_action="gdpr_vector_cleanup_pending",
    completed_action="gdpr_vector_cleanup_completed",
    keeps_marker_on_skip=False,
    gives_up_despite_success=False,
    logs_single_failures=True,
)

PROMPT_VECTORS = VectorDeletionPath(
    model=PendingPromptVectorDeletion,
    key="prompt_id",
    label="Qdrant-Vektoren der Prompts",
    resource_type=AuditService.RESOURCE_PROMPT,
    pending_action="gdpr_prompt_vector_cleanup_pending",
    completed_action="gdpr_prompt_vector_cleanup_completed",
    keeps_marker_on_skip=True,
    gives_up_despite_success=True,
    logs_single_failures=False,
)


def _document_file_paths(db: Session, user_id: int) -> list[str]:
    """Sammelt die ``file_path``-Werte aller Documents des Users — VOR dem
    DB-Löschen, danach ist die Zuordnung Document->User futsch."""
    return [
        file_path
        for (file_path,) in db.query(Document.file_path)
        .filter(Document.user_id == user_id)
        .all()
    ]


def _document_ids(db: Session, user_id: int) -> list[int]:
    """Sammelt die IDs aller Documents des Users — VOR dem DB-Löschen."""
    return [
        doc_id
        for (doc_id,) in db.query(Document.id).filter(Document.user_id == user_id).all()
    ]


def _run_coroutine_sync(coro):
    """Führt ``coro`` aus, auch wenn der Aufrufer in einer laufenden Event-Loop
    steht (``api/gdpr.py`` ruft synchron aus einem async-Endpoint auf)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _is_placeholder(vector_service) -> bool:
    """Platzhalter über die Instanz erkennen, nicht über eine
    NotImplementedError irgendwo im Aufruf: sonst würde jeder fremde
    NotImplementedError die Vormerkung stillschweigend entfernen.
    (Attribut statt Klassen-Import: in der Premium-Testumgebung überschattet
    die Premium-Factory das Core-Modul und kennt die Klasse nicht.)
    """
    return getattr(vector_service, "service_type", None) == "placeholder"


def _is_mock(vector_service) -> bool:
    return getattr(vector_service, "is_mock", False) is True


def _may_have_vectors() -> bool:
    """Ob es in dieser Umgebung Dokument-Chunks geben kann; im Zweifel ja."""
    if os.getenv("DEPLOYMENT_MODE", "core") == "full":
        return True
    try:
        vector_service = get_vector_service()
    except Exception:
        logger.warning("Vektordienst nicht verfügbar", exc_info=True)
        return True
    return not (_is_placeholder(vector_service) or _is_mock(vector_service))


def purge_document_vectors(document_ids: list[int]) -> str:
    """Löscht die Qdrant-Chunks der Dokumente in EINEM Filter-Delete.

    Gemeinsamer Baustein für die Löschung nach dem Commit und den Retry-Job.

    Returns:
        ``deleted`` (Qdrant hat die Löschung bestätigt) oder ``skipped``
        (Platzhalter-Vektordienst ohne Premium, es gibt nichts zu löschen).

    Raises:
        Exception: Vektordienst nicht verfügbar, Mock-Vektordienst aktiv oder
            Qdrant-Fehler. Die Chunks sind dann NICHT entfernt.
    """
    vector_service = get_vector_service()
    # Im Full-Betrieb (DEPLOYMENT_MODE=full) gibt es ein echtes Qdrant:
    # Platzhalter oder Mock bedeuten dort einen Konfigurationsfehler (z. B.
    # fehlgeschlagener Premium-Import), die Chunks sind NICHT entfernt und die
    # Vormerkung muss bleiben. Im Core-Betrieb gibt es keine Vektoren.
    full_mode = os.getenv("DEPLOYMENT_MODE", "core") == "full"
    is_placeholder = _is_placeholder(vector_service)
    is_mock = _is_mock(vector_service)
    if is_placeholder or is_mock:
        if full_mode:
            raise RuntimeError(
                "Kein echter Vektordienst aktiv "
                f"({'Platzhalter' if is_placeholder else 'Mock'}), "
                "echtes Qdrant wurde NICHT bereinigt"
            )
        # Im Core-Betrieb der Normalfall bei jeder Löschung. Nur mit einer
        # Qdrant-Adresse ist es verdächtig.
        logger.log(
            logging.WARNING if is_mock or os.getenv("QDRANT_URL") else logging.DEBUG,
            "Vektor-Löschung: kein echter Vektordienst (Core-Betrieb), Dokumente "
            "%s übersprungen. Fehlt DEPLOYMENT_MODE=full im Prozess, bleiben "
            "Chunks in Qdrant liegen.",
            document_ids,
        )
        return "skipped"

    async def _delete_all() -> None:
        await vector_service.delete_documents_chunks(document_ids, raise_on_error=True)

    _run_coroutine_sync(_delete_all())
    return "deleted"


def _private_prompt_ids(db: Session, user_id: int) -> list[str]:
    """IDs der privaten Prompts des Users, über den Premium-Dienst.

    Core kennt weder Tabelle noch Modell der Prompts: ohne Premium-Paket gibt
    es keine Prompts und die Liste ist leer.
    """
    try:
        from premium.services.prompt_vector_service import private_prompt_ids
    except ImportError:
        return []
    return private_prompt_ids(db, user_id)


def purge_prompt_vectors(prompt_ids: list[str]) -> str:
    """Löscht die Qdrant-Punkte der Prompts (Filter-Delete über ``prompt_id``).

    Returns:
        ``deleted`` oder ``skipped`` (Core-Betrieb ohne Premium, keine Vektoren).

    Raises:
        Exception: Qdrant-Fehler oder Premium im Full-Betrieb nicht
            importierbar. Die Punkte sind dann NICHT entfernt.
    """
    full_mode = os.getenv("DEPLOYMENT_MODE", "core") == "full"
    try:
        from premium.services.prompt_vector_service import delete_prompt_points
    except ImportError:
        if full_mode:
            raise
        logger.warning(
            "GDPR-Löschung: Premium-Prompt-Vektordienst nicht verfügbar "
            "(Core-Betrieb), Prompts %s übersprungen",
            prompt_ids,
        )
        return "skipped"
    if not full_mode:
        # Ohne Qdrant (Core) gibt es nichts zu löschen; Premium-Tests und
        # Core-Betrieb mit installiertem Paket sollen nicht gegen ein
        # nicht vorhandenes Qdrant laufen.
        return "skipped"
    delete_prompt_points(prompt_ids)
    return "deleted"


def _record_pending_deletions(db: Session, path: VectorDeletionPath, ids: list) -> None:
    """Merkt die IDs in der Transaktion der Löschung vor (ohne Commit).

    Wird mit dem User-Delete committet (oder zurückgerollt). So verschwindet
    die Information nicht, wenn Qdrant ausfällt oder der Prozess nach dem
    Commit stirbt.

    Bestehende Vormerkungen behalten ihren Zähler, erhalten aber eine neue ID.
    Sie schützt sie vor einem Lauf, der gerade ältere entfernt
    (``_remove_markers``, Retry-Job).
    """
    if not ids:
        return
    statement = insert(path.model).values([{path.key: i} for i in ids])
    db.execute(
        statement.on_conflict_do_update(
            index_elements=[path.key], set_={"id": statement.excluded.id}
        )
    )


def error_text(exc: Exception) -> str:
    """Fehlertext für ``last_error`` und Audit-Eintrag."""
    return f"{type(exc).__name__}: {exc}"[:1000]


def record_failed_attempt(
    db: Session, path: VectorDeletionPath, ids: list, message: str, now: datetime
) -> None:
    """Zählt einen Fehlversuch an den Vormerkungen (ohne Commit).

    Bulk-Update statt Zuweisung pro Zeile: tolerant gegenüber Zeilen, die
    parallel entfernt wurden.
    """
    path.markers(db, ids).update(
        {
            path.model.attempts: path.model.attempts + 1,
            path.model.last_error: message,
            path.model.last_attempt_at: now,
        },
        synchronize_session=False,
    )


def newest_marker_id(db: Session, path: VectorDeletionPath) -> int:
    """Grenze für ``_remove_markers``; vor der Löschung in Qdrant lesen."""
    return db.query(func.max(path.model.id)).scalar() or 0


def _remove_markers(
    db: Session, path: VectorDeletionPath, ids: list, up_to_id: int | None
) -> None:
    """Entfernt Vormerkungen (ohne Commit).

    Mit ``up_to_id`` nur solche, die es vor der Löschung in Qdrant schon gab:
    ``mark_vectors_of_vanished_document`` kann das Dokument inzwischen erneut
    vorgemerkt haben, weil danach noch Chunks geschrieben wurden.
    """
    markers = path.markers(db, ids)
    if up_to_id is not None:
        markers = markers.filter(path.model.id <= up_to_id)
    markers.delete(synchronize_session=False)


def complete_vector_deletion(
    db: Session, path: VectorDeletionPath, ids: list, up_to_id: int | None = None
) -> bool:
    """Schreibt den Nachweis und entfernt die Vormerkungen in EINER Transaktion.

    Kein Nachweis ohne Löschung und keine Löschung ohne Nachweis. ``up_to_id``
    siehe ``_remove_markers``.

    Returns:
        ``False``, wenn der Audit-Eintrag nicht geschrieben werden konnte
        (``log_action`` hat dann bereits zurückgerollt); die Vormerkungen
        bleiben bestehen.
    """
    audit_entry = AuditService.log_action(
        db=db,
        action=path.completed_action,
        resource_type=path.resource_type,
        additional_data={**path.audit_data(ids), "result": "deleted"},
        commit=False,
    )
    if audit_entry is None:
        return False
    _remove_markers(db, path, ids, up_to_id)
    db.commit()
    return True


def _collect_prompt_vector_deletions(db: Session, user_id: int) -> list[str]:
    """Sammelt und merkt die privaten Prompt-IDs vor (nur im Full-Betrieb).

    Ohne ``DEPLOYMENT_MODE=full`` gibt es kein Qdrant: es entstehen keine
    Vormerkungen, die der Retry-Job nie abarbeiten könnte. Ein Fehler der
    Abfrage bricht die Löschung ab (wie beim Dokument-Pfad): nach dem
    ``SET NULL`` wären die Prompt-IDs nicht mehr auffindbar, die Fristlöschung
    wiederholt den Versuch.
    """
    if os.getenv("DEPLOYMENT_MODE", "core") != "full":
        return []
    prompt_ids = _private_prompt_ids(db, user_id)
    _record_pending_deletions(db, PROMPT_VECTORS, prompt_ids)
    return prompt_ids


def _delete_vectors(
    db: Session,
    path: VectorDeletionPath,
    purge: Callable[[list], str],
    ids: list,
    user_id: int | None,
    occasion: str = "GDPR-Löschung",
) -> str:
    """Entfernt die Vektoren zu den gegebenen IDs (Art. 17 DSGVO).

    Läuft wie ``_delete_document_files`` erst NACH dem Commit. Ein Fehler
    (Qdrant nicht erreichbar) lässt die Löschung in der DB gültig: die
    Vormerkung bleibt bestehen und der Celery-Job wiederholt die Löschung.
    Der Fehler steht trotzdem mit User-ID und IDs auf ERROR-Level im Log und
    als Audit-Eintrag ``path.pending_action`` (ohne User-ID). ``occasion``
    steht am Anfang der Logmeldungen.

    Returns:
        ``none`` (keine IDs), ``deleted``, ``skipped`` (kein Vektordienst)
        oder ``pending`` (Wiederholung durch den Job).
    """
    if not ids:
        return "none"
    try:
        up_to_id = newest_marker_id(db, path)
        db.rollback()  # nur gelesen; keine offene Transaktion beim Aufruf
        status = purge(ids)
    except Exception as exc:
        logger.error(
            f"{occasion}: {path.label} %s (User %s) wurden NICHT entfernt, "
            "die Löschung wird per Celery-Job wiederholt (in der DB bereits "
            "gelöscht)",
            ids,
            user_id,
            exc_info=True,
        )
        try:
            record_failed_attempt(
                db, path, ids, error_text(exc), datetime.now(timezone.utc)
            )
            db.commit()
        except Exception:
            db.rollback()
            logger.warning(
                f"{occasion}: Fehlversuch konnte nicht an der Vormerkung "
                f"vermerkt werden ({path.label})",
                exc_info=True,
            )
        audit_entry = AuditService.log_action(
            db=db,
            action=path.pending_action,
            resource_type=path.resource_type,
            status=AuditService.STATUS_ERROR,
            additional_data=path.audit_data(ids),
            error_message=error_text(exc),
        )
        if audit_entry is None:
            logger.critical(
                f"{occasion}: Audit-Eintrag {path.pending_action} für "
                f"{path.label} %s (User %s) konnte nicht geschrieben werden; "
                "die Vormerkung bleibt bestehen",
                ids,
                user_id,
            )
        return "pending"

    if status != "deleted" and path.keeps_marker_on_skip:
        logger.error(
            f"{occasion}: {path.label} %s (User %s) im Status '%s' nicht "
            "gelöscht, Vormerkung bleibt für den Retry-Job",
            ids,
            user_id,
            status,
        )
        return status

    try:
        if status != "deleted":
            _remove_markers(db, path, ids, up_to_id)
            db.commit()
        elif not complete_vector_deletion(db, path, ids, up_to_id):
            raise RuntimeError(f"Audit-Eintrag {path.completed_action}")
    except Exception:
        # Bei ``deleted`` sind die Vektoren weg: der Job räumt die stehen-
        # gebliebene Vormerkung beim nächsten Lauf ab und schreibt den Nachweis
        # nach (Qdrant-Delete ist idempotent).
        db.rollback()
        logger.error(
            f"{occasion}: Vormerkung für {path.label} %s konnte nicht "
            "entfernt werden, der Retry-Job räumt sie ab",
            ids,
            exc_info=True,
        )
    return status


def _delete_document_vectors(db: Session, document_ids: list[int], user_id: int) -> str:
    """Dokument-Chunks; Wiederholung: ``retry_pending_vector_deletions``."""
    return _delete_vectors(
        db, DOCUMENT_VECTORS, purge_document_vectors, document_ids, user_id
    )


def record_document_vector_deletion(db: Session, document_id: int) -> None:
    """Merkt die Chunks eines Dokuments zur Löschung vor (ohne Commit).

    Ohne Vektordienst entsteht keine Vormerkung: Bliebe sie nach einem Abbruch
    stehen, könnte der Retry-Job sie nie abarbeiten.
    """
    if not _may_have_vectors():
        return
    _record_pending_deletions(db, DOCUMENT_VECTORS, [document_id])


def delete_vectors_of_deleted_document(
    db: Session, document_id: int, owner_id: int | None
) -> str:
    """Entfernt die Chunks eines einzeln gelöschten Dokuments.

    Erst nach dem Commit der Löschung aufrufen. Blockiert (Netzwerk), daher
    nicht auf dem Event-Loop. Rückgabe siehe ``_delete_vectors``.
    """
    return _delete_vectors(
        db,
        DOCUMENT_VECTORS,
        purge_document_vectors,
        [document_id],
        owner_id,
        occasion="Dokument-Löschung",
    )


def delete_orphaned_document_vectors(db: Session, document_ids: list[int]) -> str:
    """Bereinigt Chunks, deren Dokumente schon länger fehlen (committet).

    Der Aufrufer stellt sicher, dass es die Dokumente nicht mehr gibt.
    """
    _record_pending_deletions(db, DOCUMENT_VECTORS, document_ids)
    db.commit()
    return _delete_vectors(
        db,
        DOCUMENT_VECTORS,
        purge_document_vectors,
        document_ids,
        None,
        occasion="Vektor-Bereinigung",
    )


def mark_vectors_of_vanished_document(db: Session, document_id: int) -> None:
    """Merkt Chunks vor, die nach der Löschung ihres Dokuments entstanden sind.

    Wird ein Dokument gelöscht, während es noch verarbeitet wird, kann der
    Upsert nach der Bereinigung in Qdrant ankommen. Den Rest erledigt der
    Retry-Job. Committet selbst und wirft nicht.
    """
    try:
        db.rollback()
        record_document_vector_deletion(db, document_id)
        db.commit()
    except Exception:
        logger.critical(
            "Dokument %s wurde während der Verarbeitung gelöscht, seine Chunks "
            "konnten NICHT zur Löschung vorgemerkt werden",
            document_id,
            exc_info=True,
        )
        db.rollback()


def _delete_prompt_vectors(db: Session, prompt_ids: list[str], user_id: int) -> str:
    """Prompt-Vektoren; Wiederholung: ``retry_pending_prompt_vector_deletions``."""
    return _delete_vectors(
        db, PROMPT_VECTORS, purge_prompt_vectors, prompt_ids, user_id
    )


def _delete_document_files(file_paths: list[str], user_id: int) -> None:
    """Entfernt die Storage-Objekte (S3 oder lokale Disk) zu den gegebenen
    Document-``file_path``-Werten.

    Wird bewusst ERST NACH dem erfolgreichen ``db.commit()`` aufgerufen
    (siehe ``delete_user_and_gdpr_data``): würde der Storage-Cleanup VOR dem
    Commit laufen und der Commit dann fehlschlagen (z. B. IntegrityError
    durch eine noch nicht abgedeckte FK-Policy), wären die Dateien
    unwiederbringlich weg, obwohl der User (und seine Documents-Zeilen)
    wegen des Rollbacks weiterhin existieren — ein Konto mit toten
    Datei-Links. Nach erfolgreichem Commit ist der umgekehrte Fehlerfall
    (Crash zwischen Commit und Cleanup, verwaistes Objekt bleibt liegen)
    das kleinere, hier akzeptierte Risiko.

    Best-effort, analog zu ``DocumentService.delete_document``: ein
    einzelner fehlschlagender Storage-Delete (z. B. Objekt bereits weg,
    S3 vorübergehend nicht erreichbar) wird geloggt, aber nicht erneut
    geworfen — der User ist zu diesem Zeitpunkt bereits gelöscht.
    """
    for file_path in file_paths:
        try:
            if storage_service.is_configured and file_path.startswith("uploads/"):
                storage_service.delete_file(file_path)
            elif os.path.exists(file_path):
                os.remove(file_path)
        except Exception:
            logger.warning(
                "GDPR-Löschung: Storage-Datei %s (User %s) konnte nicht "
                "entfernt werden — User war bereits erfolgreich gelöscht",
                file_path,
                user_id,
                exc_info=True,
            )


def _ensure_due_for_sweep(db: Session, user: User) -> None:
    """Stellt den User für den täglichen Sweep fällig, falls noch nicht geschehen.

    Muss VOR dem Zitadel-Aufruf committet sein: Ist der Zitadel-User gelöscht
    (oder die Antwort darauf verloren) und der lokale Teil scheitert oder der
    Prozess stirbt, kann sich der User nicht mehr anmelden und die Löschung
    nicht selbst wiederholen. Bei der Sofortlöschung ist
    ``deletion_requested_at`` nicht gesetzt, der Sweep würde ihn nie finden.
    Bereits gesetzte Zeitstempel (Antrag, Frist) bleiben unverändert; im
    geplanten Pfad entfällt der Commit ganz (Row-Lock des Tasks bleibt).
    """
    if user.deletion_requested_at is not None:
        return
    now = datetime.now(timezone.utc)
    user.deletion_requested_at = now
    if user.scheduled_deletion_date is None:
        user.scheduled_deletion_date = now
    db.commit()


def _log_partial_failure(zitadel_result: str, user_id: int) -> None:
    if zitadel_result in ("deleted", "already_absent"):
        logger.critical(
            "GDPR-Löschung: Zitadel-User von User %s ist gelöscht, die lokale "
            "Löschung ist fehlgeschlagen. Der User ist für den nächsten Sweep "
            "fällig.",
            user_id,
        )


def delete_user_and_gdpr_data(db: Session, user: User, *, action: str) -> dict:
    """Löscht `user` und alle verknüpften Daten atomar.

    Der Audit-Eintrag wird VOR dem Löschen in derselben Transaktion
    geschrieben (``commit=False`` — nur geflusht) und dadurch vom selben
    ``db.commit()`` gleich mit-anonymisiert (``user_id`` -> NULL) — konsistent
    mit allen anderen historischen Logs des Accounts.

    Args:
        db: DB-Session. Der Aufrufer übergibt eine offene Session; diese
            Funktion committet die gesamte Operation atomar, schliesst die
            Session aber NICHT (Lifecycle bleibt beim Aufrufer).
        user: Der zu löschende User (muss an ``db`` gebunden sein).
        action: Audit-Action-String für die Löschung — erlaubt Aufrufern,
            zwischen Sofortlöschung (``account_deleted_immediately``) und
            automatischer Fristlöschung (``account_deleted_scheduled``) zu
            unterscheiden.

    Returns:
        dict mit ``user_id``, ``zitadel`` (``deleted`` oder
        ``already_absent``) sowie ``vectors`` und ``prompt_vectors``
        (Qdrant-Status: ``none``, ``deleted``, ``skipped`` oder ``pending``,
        siehe ``_delete_vectors``). Bewusst ohne E-Mail-Adresse: Celery loggt
        den Rückgabewert von ``execute_gdpr_deletion`` und legt ihn im
        Result-Backend ab.

    Raises:
        ZitadelMissingSubError: wenn der User keine ``zitadel_sub`` hat; lokal
            wurde nichts verändert.
        ZitadelError / ZitadelTransientError: wenn der Zitadel-User nicht
            gelöscht werden konnte — lokal wurde dann nichts verändert.
            Scheitert dagegen der lokale Teil NACH erfolgreicher Zitadel-
            Löschung, ist der User bereits für den Sweep fällig gestellt
            (``_ensure_due_for_sweep``, vor dem Zitadel-Aufruf); der
            Wiederholungslauf sieht 404.
        RuntimeError: wenn der Audit-Log-Eintrag nicht geschrieben werden
            konnte (fail-closed, siehe unten) — die Session ist dann bereits
            zurückgerollt, der User bleibt unverändert bestehen.
        Exception: der ORIGINALE Fehlertyp (z. B. ``IntegrityError`` durch
            eine noch nicht abgedeckte FK-Policy), falls ``db.delete(user)``/
            ``db.commit()`` selbst fehlschlägt — wird unverändert erneut
            geworfen (bare ``raise``), nicht in ``RuntimeError`` umgewandelt.
            Auch hier ist die Session bereits zurückgerollt.
    """
    user_id = user.id
    email = user.email

    # Zitadel zuerst (EXAMCRAFT-128, ADR 0008): schlägt der Aufruf fehl, bleibt
    # der lokale User unverändert und die Löschung wird später wiederholt
    # (idempotent, 404 zählt als Erfolg). Umgekehrt würde ein lokal gelöschter
    # User sein Zitadel-Profil dauerhaft verwaisen lassen.
    # Nach dem Cutover (EXAMCRAFT-154) hat jedes Konto eine ``zitadel_sub``.
    # Fehlt sie, bricht die Löschung ab, statt lokal zu löschen und ein
    # Zitadel-Profil zu verwaisen. Lokal bleibt alles unverändert.
    zitadel_sub = user.zitadel_sub
    if not zitadel_sub:
        logger.error(
            "GDPR-Löschung abgebrochen: User %s hat keine zitadel_sub", user_id
        )
        raise ZitadelMissingSubError(f"User {user_id} hat keine zitadel_sub")
    _ensure_due_for_sweep(db, user)
    zitadel_result = "deleted" if delete_zitadel_user(zitadel_sub) else "already_absent"

    audit_entry = AuditService.log_action(
        db=db,
        action=action,
        user_id=user_id,
        resource_type=AuditService.RESOURCE_USER,
        resource_id=str(user_id),
        additional_data={"email": email, "zitadel": zitadel_result},
        commit=False,
    )
    if audit_entry is None:
        # Fail-closed, konsistent mit AuditService.log_superuser_bypass /
        # log_admin_cross_owner: Audit-IST-der-Compliance-Nachweis — ein
        # fehlgeschlagener Audit-Log-Schreibversuch darf die Löschung nicht
        # unbeaufsichtigt durchlaufen lassen (und log_action hat bei Fehler
        # bereits intern db.rollback() aufgerufen).
        _log_partial_failure(zitadel_result, user_id)
        raise RuntimeError(
            f"GDPR-Löschung abgebrochen: Audit-Log-Eintrag konnte nicht "
            f"geschrieben werden für User {user_id}"
        )

    try:
        # Storage-Pfade VOR dem Löschen einsammeln (danach ist die
        # Zuordnung weg) — die eigentlichen Dateien werden aber erst NACH
        # dem Commit entfernt, siehe _delete_document_files-Docstring. Im
        # selben try-Block wie delete/commit, damit ein Fehler HIER (z. B.
        # ein DB-Verbindungsabbruch während dieser Query) dieselbe
        # Rollback-Garantie bekommt wie ein Fehler beim eigentlichen Löschen
        # — sonst bliebe der zuvor geflushte (aber uncommittete) Audit-Log-
        # Eintrag ungerollbackt in der Session zurück.
        document_file_paths = _document_file_paths(db, user_id)
        document_ids = _document_ids(db, user_id)
        _record_pending_deletions(db, DOCUMENT_VECTORS, document_ids)
        prompt_ids = _collect_prompt_vector_deletions(db, user_id)
        db.delete(user)
        db.commit()
    except Exception:
        # Eigenes Rollback statt Aufrufer-Vertrag: beide aktuellen Call-Sites
        # (api/gdpr.py, tasks/gdpr_tasks.py) rollen zwar selbst zurück, aber
        # diese Funktion soll auch für künftige Aufrufer (z. B. ein
        # Admin-Bulk-Delete) garantiert eine konsistente Session hinterlassen,
        # statt sich stillschweigend auf fremde Disziplin zu verlassen.
        db.rollback()
        _log_partial_failure(zitadel_result, user_id)
        raise

    _delete_document_files(document_file_paths, user_id)
    vectors = _delete_document_vectors(db, document_ids, user_id)
    prompt_vectors = _delete_prompt_vectors(db, prompt_ids, user_id)

    logger.info("GDPR-Löschung abgeschlossen für User %s", user_id)
    return {
        "user_id": user_id,
        "zitadel": zitadel_result,
        "vectors": vectors,
        "prompt_vectors": prompt_vectors,
    }
