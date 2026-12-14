"""GDPR-Löschservice (TF-745).

Löscht einen User endgültig (DSGVO Art. 17) und alle mit ihm verknüpften
Daten. Der Daten-Fanout läuft dabei über die bereits im Schema kodierte
Retention-Policy:

  - Hart gelöscht (FK ondelete=CASCADE): Documents, UserSessions,
    OAuthAccounts, EmailVerificationTokens, PasswordResetTokens,
    OrgUnit-Mitgliedschaften,
    QuestionGenerationJobs, GitImportJobs (EXAMCRAFT-278),
    Portfolio-Assessments samt Phasenresultaten, Jobs und Dokumenten
    (Premium, EXAMCRAFT-61), Rollen-Zuordnungen, Prompt-Wizard-Sitzungen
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
nicht; ``_delete_document_vectors`` entfernt sie nach dem Commit. Die
Dokument-IDs werden vorher in derselben Transaktion in
``pending_vector_deletions`` vorgemerkt (EXAMCRAFT-298): fällt Qdrant aus,
wiederholt der Celery-Job ``tasks.gdpr_tasks.retry_pending_vector_deletions``
die Löschung. Im Core-Paket ohne Premium gibt es keine Vektoren, der
Platzhalter wird übersprungen.

Prompt-Vektoren (EXAMCRAFT-299): Private Prompts (Tier ``private``) sind nach
der Löschung für niemanden mehr lesbar (``user_id`` -> NULL); ihre Vektoren in
Qdrant tragen Name und Textauszug. Sie werden wie die Dokument-Chunks
vorgemerkt (``pending_prompt_vector_deletions``) und nach dem Commit entfernt.
Prompts der Tiers team/institution/institution_default sind geteilte Inhalte
der Organisation und bleiben (anonymisiert) samt Vektor bestehen.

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
    # Platzhalter über die Instanz erkennen, nicht über eine
    # NotImplementedError irgendwo im Aufruf: sonst würde jeder fremde
    # NotImplementedError die Vormerkung stillschweigend entfernen.
    # (Attribut statt Klassen-Import: in der Premium-Testumgebung überschattet
    # die Premium-Factory das Core-Modul und kennt die Klasse nicht.)
    is_placeholder = getattr(vector_service, "service_type", None) == "placeholder"
    is_mock = getattr(vector_service, "is_mock", False) is True
    if is_placeholder or is_mock:
        if full_mode:
            raise RuntimeError(
                "Kein echter Vektordienst aktiv "
                f"({'Platzhalter' if is_placeholder else 'Mock'}), "
                "echtes Qdrant wurde NICHT bereinigt"
            )
        logger.warning(
            "GDPR-Löschung: kein echter Vektordienst (Core-Betrieb), Dokumente "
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


def _record_pending_prompt_vector_deletions(db: Session, prompt_ids: list[str]) -> None:
    """Merkt die Prompt-IDs in der Transaktion der Löschung vor (nur flush)."""
    if not prompt_ids:
        return
    existing = {
        pid
        for (pid,) in db.query(PendingPromptVectorDeletion.prompt_id).filter(
            PendingPromptVectorDeletion.prompt_id.in_(prompt_ids)
        )
    }
    db.add_all(
        PendingPromptVectorDeletion(prompt_id=pid)
        for pid in prompt_ids
        if pid not in existing
    )
    db.flush()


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
    _record_pending_prompt_vector_deletions(db, prompt_ids)
    return prompt_ids


def _delete_prompt_vectors(db: Session, prompt_ids: list[str], user_id: int) -> str:
    """Entfernt die Prompt-Vektoren NACH dem Commit (Art. 17 DSGVO).

    Fehler lassen die Löschung des Users gültig: die Vormerkung bleibt und der
    Celery-Job ``retry_pending_prompt_vector_deletions`` wiederholt sie.

    Returns:
        ``none``, ``deleted``, ``skipped`` oder ``pending``.
    """
    if not prompt_ids:
        return "none"
    try:
        status = purge_prompt_vectors(prompt_ids)
    except Exception as exc:
        logger.error(
            "GDPR-Löschung: Prompt-Vektoren %s (User %s) wurden NICHT entfernt, "
            "die Löschung wird per Celery-Job wiederholt",
            prompt_ids,
            user_id,
            exc_info=True,
        )
        try:
            db.query(PendingPromptVectorDeletion).filter(
                PendingPromptVectorDeletion.prompt_id.in_(prompt_ids)
            ).update(
                {
                    PendingPromptVectorDeletion.attempts: PendingPromptVectorDeletion.attempts
                    + 1,
                    PendingPromptVectorDeletion.last_error: f"{type(exc).__name__}: {exc}"[
                        :1000
                    ],
                    PendingPromptVectorDeletion.last_attempt_at: datetime.now(
                        timezone.utc
                    ),
                },
                synchronize_session=False,
            )
            db.commit()
        except Exception:
            db.rollback()
            logger.warning(
                "GDPR-Löschung: Fehlversuch konnte nicht an der Prompt-Vormerkung "
                "vermerkt werden",
                exc_info=True,
            )
        audit_entry = AuditService.log_action(
            db=db,
            action="gdpr_prompt_vector_cleanup_pending",
            resource_type=AuditService.RESOURCE_PROMPT,
            status=AuditService.STATUS_ERROR,
            additional_data={"prompt_ids": prompt_ids},
            error_message=f"{type(exc).__name__}: {exc}"[:1000],
        )
        if audit_entry is None:
            logger.critical(
                "GDPR-Löschung: Audit-Eintrag gdpr_prompt_vector_cleanup_pending "
                "für die Prompts %s (User %s) konnte nicht geschrieben werden; "
                "die Vormerkung bleibt bestehen",
                prompt_ids,
                user_id,
            )
        return "pending"

    if status != "deleted":
        # ``skipped``: dieser Prozess hat keinen echten Vektordienst (z. B.
        # DEPLOYMENT_MODE=full fehlt). Die Vormerkung bleibt, ein Worker mit
        # Qdrant holt die Löschung nach.
        logger.error(
            "GDPR-Löschung: Prompt-Vektoren %s (User %s) im Status '%s' nicht "
            "gelöscht, Vormerkung bleibt für den Retry-Job",
            prompt_ids,
            user_id,
            status,
        )
        return status

    try:
        if status == "deleted":
            audit_entry = AuditService.log_action(
                db=db,
                action="gdpr_prompt_vector_cleanup_completed",
                resource_type=AuditService.RESOURCE_PROMPT,
                additional_data={"prompt_ids": prompt_ids, "result": status},
                commit=False,
            )
            if audit_entry is None:
                raise RuntimeError("Audit-Eintrag gdpr_prompt_vector_cleanup_completed")
        db.query(PendingPromptVectorDeletion).filter(
            PendingPromptVectorDeletion.prompt_id.in_(prompt_ids)
        ).delete(synchronize_session=False)
        db.commit()
    except Exception:
        db.rollback()
        logger.error(
            "GDPR-Löschung: Vormerkung der Prompts %s konnte nicht entfernt werden, "
            "der Retry-Job räumt sie ab",
            prompt_ids,
            exc_info=True,
        )
    return status


def _record_pending_vector_deletions(db: Session, document_ids: list[int]) -> None:
    """Merkt die Dokument-IDs in der Transaktion der Löschung vor (nur flush).

    Wird mit dem User-Delete committet (oder zurückgerollt). So verschwindet
    die Information nicht, wenn Qdrant ausfällt oder der Prozess nach dem
    Commit stirbt.
    """
    if not document_ids:
        return
    existing = {
        doc_id
        for (doc_id,) in db.query(PendingVectorDeletion.document_id).filter(
            PendingVectorDeletion.document_id.in_(document_ids)
        )
    }
    db.add_all(
        PendingVectorDeletion(document_id=doc_id)
        for doc_id in document_ids
        if doc_id not in existing
    )
    db.flush()


def _delete_document_vectors(db: Session, document_ids: list[int], user_id: int) -> str:
    """Entfernt die Qdrant-Chunks der gegebenen Documents (Art. 17 DSGVO).

    Läuft wie ``_delete_document_files`` erst NACH dem Commit. Ein Fehler
    (Qdrant nicht erreichbar) lässt die Löschung des Users gültig: die
    Vormerkung in ``pending_vector_deletions`` bleibt bestehen und der
    Celery-Job ``retry_pending_vector_deletions`` wiederholt die Löschung.
    Der Fehler steht trotzdem mit User- und Dokument-IDs auf ERROR-Level im
    Log und als Audit-Eintrag ``gdpr_vector_cleanup_pending`` (ohne User-ID).

    Returns:
        ``none`` (keine Dokumente), ``deleted``, ``skipped`` (Platzhalter,
        nichts zu löschen) oder ``pending`` (Wiederholung durch den Job).
    """
    if not document_ids:
        return "none"
    try:
        status = purge_document_vectors(document_ids)
    except Exception as exc:
        logger.error(
            "GDPR-Löschung: Qdrant-Chunks der Dokumente %s (User %s) wurden "
            "NICHT entfernt, die Löschung wird per Celery-Job wiederholt "
            "(User war bereits gelöscht)",
            document_ids,
            user_id,
            exc_info=True,
        )
        try:
            db.query(PendingVectorDeletion).filter(
                PendingVectorDeletion.document_id.in_(document_ids)
            ).update(
                {
                    PendingVectorDeletion.attempts: PendingVectorDeletion.attempts + 1,
                    PendingVectorDeletion.last_error: f"{type(exc).__name__}: {exc}"[
                        :1000
                    ],
                    PendingVectorDeletion.last_attempt_at: datetime.now(timezone.utc),
                },
                synchronize_session=False,
            )
            db.commit()
        except Exception:
            db.rollback()
            logger.warning(
                "GDPR-Löschung: Fehlversuch konnte nicht an der Vormerkung "
                "vermerkt werden",
                exc_info=True,
            )
        audit_entry = AuditService.log_action(
            db=db,
            action="gdpr_vector_cleanup_pending",
            resource_type=AuditService.RESOURCE_DOCUMENT,
            status=AuditService.STATUS_ERROR,
            additional_data={"document_ids": document_ids},
            error_message=f"{type(exc).__name__}: {exc}"[:1000],
        )
        if audit_entry is None:
            logger.critical(
                "GDPR-Löschung: Audit-Eintrag gdpr_vector_cleanup_pending für "
                "die Dokumente %s (User %s) konnte nicht geschrieben werden; "
                "die Vormerkung bleibt bestehen",
                document_ids,
                user_id,
            )
        return "pending"

    try:
        if status == "deleted":
            # Nachweis auch beim Erfolg im ersten Versuch, in derselben
            # Transaktion wie das Entfernen der Vormerkung. Schlägt der Eintrag
            # fehl (None, intern bereits zurückgerollt), bleibt die Vormerkung
            # und der Retry-Job schreibt den Nachweis nach.
            audit_entry = AuditService.log_action(
                db=db,
                action="gdpr_vector_cleanup_completed",
                resource_type=AuditService.RESOURCE_DOCUMENT,
                additional_data={"document_ids": document_ids, "result": status},
                commit=False,
            )
            if audit_entry is None:
                raise RuntimeError("Audit-Eintrag gdpr_vector_cleanup_completed")
        db.query(PendingVectorDeletion).filter(
            PendingVectorDeletion.document_id.in_(document_ids)
        ).delete(synchronize_session=False)
        db.commit()
    except Exception:
        # Die Chunks sind weg; eine stehengebliebene Vormerkung räumt der Job
        # beim nächsten Lauf ab (Qdrant-Delete ist idempotent).
        db.rollback()
        logger.error(
            "GDPR-Löschung: Vormerkung der Dokumente %s konnte nicht entfernt "
            "werden, der Retry-Job räumt sie ab",
            document_ids,
            exc_info=True,
        )
    return status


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
        dict mit ``user_id``, ``email``, ``zitadel`` (``deleted``
        oder ``already_absent``) und ``vectors`` (Qdrant-Status:
        ``none``, ``deleted``, ``skipped`` oder ``pending``, siehe
        ``_delete_document_vectors``) des gelöschten Users (für Logging
        und Tests — nach dem Löschen sind diese Werte am ORM-Objekt nicht
        mehr zuverlässig abrufbar).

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
        _record_pending_vector_deletions(db, document_ids)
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

    logger.info("GDPR-Löschung abgeschlossen für User %s (%s)", user_id, email)
    return {
        "user_id": user_id,
        "email": email,
        "zitadel": zitadel_result,
        "vectors": vectors,
        "prompt_vectors": prompt_vectors,
    }
