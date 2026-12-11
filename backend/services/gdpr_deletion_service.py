"""GDPR-Löschservice (TF-745).

Löscht einen User endgültig (DSGVO Art. 17) und alle mit ihm verknüpften
Daten. Der Daten-Fanout läuft dabei über die bereits im Schema kodierte
Retention-Policy:

  - Hart gelöscht (FK ondelete=CASCADE): Documents, UserSessions,
    OAuthAccounts, EmailVerificationTokens, PasswordResetTokens,
    OrgUnit-Mitgliedschaften,
    QuestionGenerationJobs, GitImportJobs (EXAMCRAFT-278), Rollen-Zuordnungen, Prompt-Wizard-Sitzungen
    (WizardSessions, Premium), Chat-Sitzungen (ChatSessions, Premium),
    persönliche Dokument-Tags (DocumentPersonalTags), Help-Center-Daten
    (HelpOnboardingProgress, HelpConversations, HelpDismissedHints).
  - Anonymisiert, Zeile bleibt (FK ondelete=SET NULL): Exams,
    QuestionReviews, QuestionVersions (created_by + reviewed_by,
    EXAMCRAFT-192), AuditLogs (user_id + impersonator_user_id),
    ImpersonationSessions, Grades/GradeHistory/ImportJobs/
    MoodleFeedbackPushJobs (Noten-/Import-Audit-Trail), Tags,
    TagMergeLogs, CompetencyFrameworks, Subscriptions, Prompts (Premium),
    HelpFaqCache (approved_by).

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
nicht; ``_delete_document_vectors`` entfernt sie pro Dokument nach dem Commit
(best-effort wie die Dateien). Im Core-Paket ohne Premium gibt es keine
Vektoren, der Platzhalter wird übersprungen.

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
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from models.auth import User
from models.document import Document
from services.audit_service import AuditService
from services.storage_service import storage_service
from services.vector_service_factory import get_vector_service
from services.zitadel_user_service import delete_zitadel_user

logger = logging.getLogger(__name__)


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


def _delete_document_vectors(document_ids: list[int], user_id: int) -> None:
    """Entfernt die Qdrant-Chunks der gegebenen Documents (Art. 17 DSGVO).

    Läuft wie ``_delete_document_files`` erst NACH dem Commit und ist
    best-effort: ein Fehler (Qdrant nicht erreichbar) lässt die Löschung des
    Users gültig. Er wird aber auf ERROR-Level mit User- und Dokument-IDs
    geloggt, weil dann Dokumenttext in Qdrant verbleibt und manuell
    nachgezogen werden muss (kein automatischer Retry, siehe
    docs/internal/tf745-datenloeschfristen-avv.md). Ohne Premium-Vektordienst
    (Platzhalter, ``NotImplementedError``) gibt es nichts zu löschen. Alle
    Dokumente gehen in EINEM Filter-Delete an Qdrant (kein Timeout pro Dokument).
    """
    if not document_ids:
        return
    try:
        vector_service = get_vector_service()
    except Exception:
        logger.error(
            "GDPR-Löschung: Vektordienst nicht verfügbar, Qdrant-Chunks der "
            "Dokumente %s (User %s) wurden NICHT entfernt",
            document_ids,
            user_id,
            exc_info=True,
        )
        return

    if getattr(vector_service, "is_mock", False) is True:
        logger.error(
            "GDPR-Löschung: Mock-Vektordienst aktiv (Fallback oder "
            "VECTOR_SERVICE_TYPE=mock), echtes Qdrant wurde für User %s NICHT "
            "bereinigt: Dokumente %s",
            user_id,
            document_ids,
        )

    async def _delete_all() -> None:
        await vector_service.delete_documents_chunks(document_ids, raise_on_error=True)

    try:
        _run_coroutine_sync(_delete_all())
    except NotImplementedError:
        logger.debug("GDPR-Löschung: kein Vektordienst installiert, übersprungen")
    except Exception:
        logger.error(
            "GDPR-Löschung: Qdrant-Chunks der Dokumente %s (User %s) verbleiben "
            "und müssen manuell entfernt werden — User war bereits gelöscht",
            document_ids,
            user_id,
            exc_info=True,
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
        dict mit ``user_id``, ``email`` und ``zitadel`` (``deleted``,
        ``already_absent`` oder ``no_sub``) des gelöschten Users (für Logging
        und Tests — nach dem Löschen sind diese Werte am ORM-Objekt nicht
        mehr zuverlässig abrufbar).

    Raises:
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
    # Ohne ``zitadel_sub`` (Konto noch nicht migriert, vor dem Cutover) gibt es
    # nichts zu löschen: der Schritt entfällt, die lokale Löschung läuft.
    zitadel_sub = user.zitadel_sub
    if zitadel_sub:
        _ensure_due_for_sweep(db, user)
        zitadel_result = (
            "deleted" if delete_zitadel_user(zitadel_sub) else "already_absent"
        )
    else:
        zitadel_result = "no_sub"
        logger.warning(
            "GDPR-Löschung: User %s hat keine zitadel_sub, Zitadel-Schritt entfällt",
            user_id,
        )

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
    _delete_document_vectors(document_ids, user_id)

    logger.info("GDPR-Löschung abgeschlossen für User %s (%s)", user_id, email)
    return {"user_id": user_id, "email": email, "zitadel": zitadel_result}
