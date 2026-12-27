"""Tests für tasks.gdpr_tasks (TF-745 DSGVO-Löschautomatik).

Siehe docs/superpowers/specs/2026-08-27-tf745-gdpr-scheduled-deletion-design.md.
"""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.exc import TimeoutError as SATimeoutError

from models.auth import AuditLog, Institution, User, UserStatus
from models.pending_vector_deletion import PendingVectorDeletion
from services.audit_service import AuditService
from tasks.gdpr_tasks import VECTOR_RETRY_ALERT_ATTEMPTS, VectorRetryFailed


def _make_institution(db, slug: str) -> Institution:
    institution = Institution(
        name=f"Inst-{slug}",
        slug=slug,
        subscription_tier="professional",
        max_users=10,
        max_documents=100,
        max_questions_per_month=1000,
    )
    db.add(institution)
    db.flush()
    return institution


def _make_user(
    db,
    institution: Institution,
    email: str,
    *,
    deletion_requested_at=None,
    scheduled_deletion_date=None,
) -> User:
    user = User(
        email=email,
        first_name="Test",
        last_name="User",
        institution_id=institution.id,
        status=UserStatus.ACTIVE.value,
        zitadel_sub=f"sub-{email}",
        deletion_requested_at=deletion_requested_at,
        scheduled_deletion_date=scheduled_deletion_date,
    )
    db.add(user)
    db.flush()
    return user


@pytest.fixture(autouse=True)
def _zitadel_delete_mocked():
    """Zitadel-Löschung mocken: Konten der Tests haben eine ``zitadel_sub``."""
    with patch("services.gdpr_deletion_service.delete_zitadel_user", return_value=True):
        yield


def test_gdpr_tasks_importable():
    from tasks.gdpr_tasks import execute_gdpr_deletion, process_scheduled_deletions

    assert (
        process_scheduled_deletions.name
        == "tasks.gdpr_tasks.process_scheduled_deletions"
    )
    assert execute_gdpr_deletion.name == "tasks.gdpr_tasks.execute_gdpr_deletion"


def test_process_scheduled_deletions_dispatches_only_due_users(test_db):
    institution = _make_institution(test_db, "gdpr-tasks-sweep")
    now = datetime.now(timezone.utc)

    due = _make_user(
        test_db,
        institution,
        "due@gdpr-tasks-sweep.ch",
        deletion_requested_at=now - timedelta(days=31),
        scheduled_deletion_date=now - timedelta(days=1),
    )
    _make_user(
        test_db,
        institution,
        "not-due@gdpr-tasks-sweep.ch",
        deletion_requested_at=now - timedelta(days=1),
        scheduled_deletion_date=now + timedelta(days=29),
    )
    _make_user(test_db, institution, "no-request@gdpr-tasks-sweep.ch")
    test_db.commit()

    from tasks.gdpr_tasks import process_scheduled_deletions

    with (
        patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch("tasks.gdpr_tasks.execute_gdpr_deletion") as mock_execute,
    ):
        result = process_scheduled_deletions.run()

    assert result == {"dispatched": 1, "more_pending": False}
    mock_execute.delay.assert_called_once_with(due.id)


def test_process_scheduled_deletions_dispatches_multiple_due_users(test_db):
    """Der Sweep darf nicht nur den ersten fälligen User dispatchen, wenn
    mehrere gleichzeitig fällig sind (z. B. keine versehentliche
    Deduplizierung oder ein `.first()` statt `.all()`-Bug)."""
    institution = _make_institution(test_db, "gdpr-tasks-sweep-multi")
    now = datetime.now(timezone.utc)

    due_1 = _make_user(
        test_db,
        institution,
        "due1@gdpr-tasks-sweep-multi.ch",
        deletion_requested_at=now - timedelta(days=31),
        scheduled_deletion_date=now - timedelta(days=1),
    )
    due_2 = _make_user(
        test_db,
        institution,
        "due2@gdpr-tasks-sweep-multi.ch",
        deletion_requested_at=now - timedelta(days=35),
        scheduled_deletion_date=now - timedelta(days=3),
    )
    test_db.commit()

    from tasks.gdpr_tasks import process_scheduled_deletions

    with (
        patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch("tasks.gdpr_tasks.execute_gdpr_deletion") as mock_execute,
    ):
        result = process_scheduled_deletions.run()

    assert result == {"dispatched": 2, "more_pending": False}
    dispatched_ids = {call.args[0] for call in mock_execute.delay.call_args_list}
    assert dispatched_ids == {due_1.id, due_2.id}


def test_execute_gdpr_deletion_skips_missing_user(test_db):
    from tasks.gdpr_tasks import execute_gdpr_deletion

    with (
        patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
    ):
        result = execute_gdpr_deletion.run(user_id=999999)

    assert result == {"status": "skipped", "reason": "user_not_found"}


def test_execute_gdpr_deletion_skips_cancelled(test_db):
    institution = _make_institution(test_db, "gdpr-tasks-cancelled")
    user = _make_user(
        test_db,
        institution,
        "cancelled@gdpr-tasks-cancelled.ch",
        deletion_requested_at=None,
        scheduled_deletion_date=datetime.now(timezone.utc) - timedelta(days=1),
    )
    test_db.commit()

    from tasks.gdpr_tasks import execute_gdpr_deletion

    with (
        patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
    ):
        result = execute_gdpr_deletion.run(user_id=user.id)

    assert result == {"status": "skipped", "reason": "cancelled"}
    assert test_db.get(User, user.id) is not None


def test_execute_gdpr_deletion_skips_not_due(test_db):
    institution = _make_institution(test_db, "gdpr-tasks-not-due")
    now = datetime.now(timezone.utc)
    user = _make_user(
        test_db,
        institution,
        "notdue@gdpr-tasks-not-due.ch",
        deletion_requested_at=now - timedelta(days=1),
        scheduled_deletion_date=now + timedelta(days=29),
    )
    test_db.commit()

    from tasks.gdpr_tasks import execute_gdpr_deletion

    with (
        patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
    ):
        result = execute_gdpr_deletion.run(user_id=user.id)

    assert result == {"status": "skipped", "reason": "not_due"}
    assert test_db.get(User, user.id) is not None


def test_execute_gdpr_deletion_does_not_expose_the_email(test_db):
    """Celery loggt den Rückgabewert und speichert ihn im Result-Backend: nach
    der Löschung darf die E-Mail-Adresse dort und im Log nicht mehr stehen."""
    from tasks import gdpr_tasks

    institution = _make_institution(test_db, "gdpr-tasks-no-email")
    now = datetime.now(timezone.utc)
    email = "noleak@gdpr-tasks-no-email.ch"
    user = _make_user(
        test_db,
        institution,
        email,
        deletion_requested_at=now - timedelta(days=31),
        scheduled_deletion_date=now - timedelta(days=1),
    )
    test_db.commit()

    with (
        patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch("services.gdpr_deletion_service.logger") as service_log,
        patch("tasks.gdpr_tasks.logger") as task_log,
    ):
        result = gdpr_tasks.execute_gdpr_deletion.run(user_id=user.id)

    assert result["status"] == "deleted"
    assert email not in repr(result)
    assert service_log.info.called
    assert email not in repr(service_log.mock_calls + task_log.mock_calls)


def test_execute_gdpr_deletion_deletes_due_user(test_db):
    institution = _make_institution(test_db, "gdpr-tasks-due")
    now = datetime.now(timezone.utc)
    user = _make_user(
        test_db,
        institution,
        "due2@gdpr-tasks-due.ch",
        deletion_requested_at=now - timedelta(days=31),
        scheduled_deletion_date=now - timedelta(days=1),
    )
    test_db.commit()
    user_id = user.id

    from tasks.gdpr_tasks import execute_gdpr_deletion

    with (
        patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
    ):
        result = execute_gdpr_deletion.run(user_id=user_id)

    assert result["status"] == "deleted"
    assert result["user_id"] == user_id
    assert test_db.get(User, user_id) is None

    log = (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "account_deleted_scheduled")
        .one()
    )
    assert log.user_id is None


def test_execute_gdpr_deletion_writes_audit_log_only_on_final_retry_for_transient_error(
    test_db,
):
    """`self.request.retries` unterhalb `self.max_retries` darf den
    Fehlschlags-Audit-Log noch NICHT schreiben — nur der ausgeschöpfte
    letzte Versuch tut das (Muster wie
    `tasks/import_submissions_task.py::test_transient_error_marks_failed_only_on_retry_exhaustion`).
    Gilt nur für Fehler, die Celery überhaupt automatisch retried
    (`_TRANSIENT_ERRORS`) — siehe die Schwester-Testfunktion unten für den
    nicht-retry-fähigen Fall."""
    institution = _make_institution(test_db, "gdpr-tasks-retry")
    now = datetime.now(timezone.utc)
    user = _make_user(
        test_db,
        institution,
        "retry@gdpr-tasks-retry.ch",
        deletion_requested_at=now - timedelta(days=31),
        scheduled_deletion_date=now - timedelta(days=1),
    )
    test_db.commit()
    user_id = user.id

    from tasks.gdpr_tasks import execute_gdpr_deletion

    # ``run.__wrapped__`` ist an die Task-Instanz gebunden; ``.__func__`` ist
    # der ungebundene Funktionskörper — so lässt sich ``self.request.retries``
    # über ein Fake-``self`` deterministisch steuern.
    raw = execute_gdpr_deletion.run.__wrapped__.__func__

    def _run_with_retries(retries: int) -> None:
        fake_self = SimpleNamespace(
            request=SimpleNamespace(retries=retries), max_retries=3
        )
        with (
            patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
            patch.object(test_db, "close"),
            patch(
                "tasks.gdpr_tasks.delete_user_and_gdpr_data",
                side_effect=OperationalError("connection lost", {}, Exception()),
            ),
        ):
            with pytest.raises(OperationalError):
                raw(fake_self, user_id=user_id)

    _run_with_retries(retries=0)
    assert (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "gdpr_scheduled_deletion_failed")
        .count()
        == 0
    )

    _run_with_retries(retries=3)
    failure_log = (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "gdpr_scheduled_deletion_failed")
        .one()
    )
    assert failure_log.status == "error"
    assert failure_log.user_id == user_id


def test_execute_gdpr_deletion_writes_audit_log_immediately_for_non_transient_error(
    test_db,
):
    """Ein nicht-retry-fähiger Fehler (nicht in `_TRANSIENT_ERRORS`, z. B. ein
    echter Programmfehler) wird von Celery gar nicht erst erneut versucht —
    `self.request.retries` bleibt für immer 0. Ohne Sonderfall würde dieser
    Fehler NIE einen Audit-Log-Eintrag bekommen; dieser Test pinnt, dass der
    erste (und einzige) Versuch bereits als „letzter Versuch" zählt."""
    institution = _make_institution(test_db, "gdpr-tasks-retry-permanent")
    now = datetime.now(timezone.utc)
    user = _make_user(
        test_db,
        institution,
        "permanent@gdpr-tasks-retry-permanent.ch",
        deletion_requested_at=now - timedelta(days=31),
        scheduled_deletion_date=now - timedelta(days=1),
    )
    test_db.commit()
    user_id = user.id

    from tasks.gdpr_tasks import execute_gdpr_deletion

    raw = execute_gdpr_deletion.run.__wrapped__.__func__
    fake_self = SimpleNamespace(request=SimpleNamespace(retries=0), max_retries=3)

    with (
        patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch(
            "tasks.gdpr_tasks.delete_user_and_gdpr_data",
            side_effect=RuntimeError("boom - permanenter Bug, kein Retry"),
        ),
    ):
        with pytest.raises(RuntimeError):
            raw(fake_self, user_id=user_id)

    failure_log = (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "gdpr_scheduled_deletion_failed")
        .one()
    )
    assert failure_log.status == "error"
    assert failure_log.user_id == user_id


def test_transient_errors_excludes_integrity_error():
    """Sperrt die Klassifikation fest: `sqlalchemy.exc.DatabaseError` ist die
    Oberklasse von `IntegrityError`/`ProgrammingError`/`DataError`/
    `InternalError` — wäre `DatabaseError` (statt nur `OperationalError`) in
    `_TRANSIENT_ERRORS`, würde genau der im Modul-Kommentar zitierte
    Leitfall (eine noch nicht abgedeckte FK-Policy wirft `IntegrityError`)
    weiterhin 3x sinnlos retried, statt sofort final zu werden."""
    from tasks.gdpr_tasks import _TRANSIENT_ERRORS

    assert not issubclass(IntegrityError, _TRANSIENT_ERRORS)


def test_transient_errors_includes_pool_timeout():
    """Positiv-Gegenstück zu `..._excludes_integrity_error`: sperrt fest,
    dass `sqlalchemy.exc.TimeoutError` (Connection-Pool-Checkout-Timeout
    bei Pool-Erschöpfung, z. B. viele parallel dispatchte
    execute_gdpr_deletion-Tasks) in `_TRANSIENT_ERRORS` bleibt — es ist KEIN
    DBAPI-Fehler und wird von `OperationalError` daher NICHT automatisch
    mitabgedeckt (siehe Modul-Kommentar in tasks/gdpr_tasks.py). Würde
    `SATimeoutError` versehentlich aus der Liste fallen, würde ein
    Pool-Timeout sofort final statt retry-fähig behandelt."""
    from tasks.gdpr_tasks import _TRANSIENT_ERRORS

    assert issubclass(SATimeoutError, _TRANSIENT_ERRORS)
    assert issubclass(OperationalError, _TRANSIENT_ERRORS)
    assert issubclass(ConnectionError, _TRANSIENT_ERRORS)


def test_execute_gdpr_deletion_writes_audit_log_immediately_for_integrity_error(
    test_db,
):
    """Wie `..._for_non_transient_error`, aber mit dem im Modul-Kommentar
    konkret genannten Leitfall (FK-Policy-Drift → IntegrityError) statt
    einem generischen RuntimeError — deckt genau den Fehlertyp ab, den ein
    zu breites `_TRANSIENT_ERRORS` (bare `DatabaseError`) fälschlich als
    retry-fähig eingestuft hätte."""
    institution = _make_institution(test_db, "gdpr-tasks-retry-integrity")
    now = datetime.now(timezone.utc)
    user = _make_user(
        test_db,
        institution,
        "integrity@gdpr-tasks-retry-integrity.ch",
        deletion_requested_at=now - timedelta(days=31),
        scheduled_deletion_date=now - timedelta(days=1),
    )
    test_db.commit()
    user_id = user.id

    from tasks.gdpr_tasks import execute_gdpr_deletion

    raw = execute_gdpr_deletion.run.__wrapped__.__func__
    fake_self = SimpleNamespace(request=SimpleNamespace(retries=0), max_retries=3)

    integrity_error = IntegrityError(
        "INSERT INTO ...", {}, Exception("FK constraint violation")
    )
    with (
        patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch(
            "tasks.gdpr_tasks.delete_user_and_gdpr_data",
            side_effect=integrity_error,
        ),
    ):
        with pytest.raises(IntegrityError):
            raw(fake_self, user_id=user_id)

    failure_log = (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "gdpr_scheduled_deletion_failed")
        .one()
    )
    assert failure_log.status == "error"
    assert failure_log.user_id == user_id


def test_gdpr_action_strings_are_categorized_as_business():
    from services.audit_service import category_for_action

    assert category_for_action("account_deleted_scheduled") == "business"
    assert category_for_action("gdpr_scheduled_deletion_failed") == "business"


def test_sweep_limits_batch_and_writes_audit_entry(test_db):
    from tasks import gdpr_tasks

    institution = _make_institution(test_db, "gdpr-tasks-batch")
    past = datetime.now(timezone.utc) - timedelta(days=1)
    for i in range(3):
        _make_user(
            test_db,
            institution,
            f"u{i}@gdpr-tasks-batch.ch",
            deletion_requested_at=past - timedelta(days=30),
            scheduled_deletion_date=past,
        )
    test_db.commit()

    with (
        patch.object(gdpr_tasks, "SWEEP_BATCH_LIMIT", 2),
        patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch.object(gdpr_tasks.execute_gdpr_deletion, "delay") as delay,
    ):
        result = gdpr_tasks.process_scheduled_deletions.run()

    assert result == {"dispatched": 2, "more_pending": True}
    assert delay.call_count == 2
    entry = (
        test_db.query(AuditLog).filter(AuditLog.action == "gdpr_sweep_dispatched").one()
    )
    assert "more_pending" in entry.additional_data


def _due_user(test_db, slug, *, days_overdue=1):
    institution = _make_institution(test_db, slug)
    past = datetime.now(timezone.utc) - timedelta(days=days_overdue)
    user = _make_user(
        test_db,
        institution,
        f"u@{slug}.ch",
        deletion_requested_at=past - timedelta(days=30),
        scheduled_deletion_date=past,
    )
    user.zitadel_sub = f"sub-{slug}"
    test_db.commit()
    return user


def test_execute_deletion_transient_zitadel_error_is_retried_without_audit(test_db):
    from services.zitadel_user_service import ZitadelTransientError
    from tasks import gdpr_tasks

    user = _due_user(test_db, "gdpr-tasks-zit-transient")

    with (
        patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch(
            "services.gdpr_deletion_service.delete_zitadel_user",
            side_effect=ZitadelTransientError("down"),
        ),
    ):
        with pytest.raises(ZitadelTransientError):
            gdpr_tasks.execute_gdpr_deletion.run(user.id)

    assert test_db.get(User, user.id) is not None
    assert (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "gdpr_scheduled_deletion_failed")
        .count()
        == 0
    )
    assert (
        gdpr_tasks.execute_gdpr_deletion.autoretry_for == gdpr_tasks._TRANSIENT_ERRORS
    )


def test_execute_deletion_permanent_zitadel_error_audits_immediately(test_db):
    from services.zitadel_user_service import ZitadelError
    from tasks import gdpr_tasks

    user = _due_user(test_db, "gdpr-tasks-zit-permanent")

    with (
        patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch(
            "services.gdpr_deletion_service.delete_zitadel_user",
            side_effect=ZitadelError("403"),
        ),
    ):
        with (
            patch.object(gdpr_tasks.logger, "critical") as critical,
            pytest.raises(ZitadelError),
        ):
            gdpr_tasks.execute_gdpr_deletion.run(user.id)

    assert any("ZITADEL" in str(c.args[0]) for c in critical.call_args_list)
    kept = test_db.get(User, user.id)
    assert kept is not None
    assert kept.deletion_requested_at is not None
    assert (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "gdpr_scheduled_deletion_failed")
        .count()
        == 1
    )


def test_execute_deletion_without_zitadel_sub_audits_and_flags_user(test_db):
    from services.zitadel_user_service import ZitadelMissingSubError
    from tasks import gdpr_tasks

    user = _due_user(test_db, "gdpr-tasks-zit-nosub")
    user.zitadel_sub = None
    test_db.commit()

    with (
        patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
    ):
        with (
            patch.object(gdpr_tasks.logger, "critical") as critical,
            pytest.raises(ZitadelMissingSubError),
        ):
            gdpr_tasks.execute_gdpr_deletion.run(user.id)

    messages = [str(c.args[0]) for c in critical.call_args_list]
    assert any("ohne zitadel_sub" in m for m in messages)
    assert not any("Fly-Secrets" in m for m in messages)
    kept = test_db.get(User, user.id)
    assert kept is not None
    assert kept.deletion_requested_at is not None
    assert (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "gdpr_scheduled_deletion_failed")
        .count()
        == 1
    )


def test_sweep_exact_limit_reports_no_more_pending(test_db):
    from tasks import gdpr_tasks

    for i in range(2):
        _due_user(test_db, f"gdpr-tasks-exact-{i}")

    with (
        patch.object(gdpr_tasks, "SWEEP_BATCH_LIMIT", 2),
        patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch.object(gdpr_tasks.execute_gdpr_deletion, "delay"),
    ):
        result = gdpr_tasks.process_scheduled_deletions.run()

    assert result == {"dispatched": 2, "more_pending": False}


def test_sweep_rotates_failed_users_by_last_failure_time(test_db):
    """Gestern (24h+) fehlgeschlagene User dürfen den Batch nicht dauerhaft belegen."""
    from tasks import gdpr_tasks

    failing_old = _due_user(test_db, "gdpr-tasks-rot-failold", days_overdue=10)
    failing_new = _due_user(test_db, "gdpr-tasks-rot-failnew", days_overdue=9)
    fresh = _due_user(test_db, "gdpr-tasks-rot-fresh", days_overdue=2)
    for user, age in (
        (failing_old, timedelta(days=3)),
        (failing_new, timedelta(hours=25)),
    ):
        entry = AuditService.log_action(
            db=test_db,
            action="gdpr_scheduled_deletion_failed",
            user_id=user.id,
            resource_type=AuditService.RESOURCE_USER,
            resource_id=str(user.id),
            status=AuditService.STATUS_ERROR,
        )
        entry.created_at = datetime.now(timezone.utc) - age
    test_db.commit()

    with (
        patch.object(gdpr_tasks, "SWEEP_BATCH_LIMIT", 2),
        patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch.object(gdpr_tasks.execute_gdpr_deletion, "delay") as delay,
    ):
        result = gdpr_tasks.process_scheduled_deletions.run()

    dispatched_ids = [c.args[0] for c in delay.call_args_list]
    # Nie Fehlgeschlagene zuerst, dann der am längsten zurückliegende Fehlschlag.
    assert dispatched_ids == [fresh.id, failing_old.id]
    assert result["more_pending"] is True


def test_sweep_without_due_users_writes_no_audit_entry(test_db):
    from tasks import gdpr_tasks

    with (
        patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
    ):
        result = gdpr_tasks.process_scheduled_deletions.run()

    assert result == {"dispatched": 0, "more_pending": False}
    assert (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "gdpr_sweep_dispatched")
        .count()
        == 0
    )


# --- EXAMCRAFT-298: Qdrant-Löschung wiederholen ---------------------------


@pytest.fixture(autouse=True)
def _clean_pending_rows(test_db):
    """Jeder Test startet ohne Vormerkungen (Rollback am Ende per test_db)."""
    test_db.query(PendingVectorDeletion).delete()
    test_db.commit()


def _pending(db, count: int = 2) -> list[int]:
    """Legt Vormerkungen mit zufälligen Dokument-IDs an (geteilte CI-DB)."""
    import random

    ids = random.sample(range(2_000_000_000, 2_100_000_000), count)
    db.add_all(PendingVectorDeletion(document_id=i) for i in ids)
    db.commit()
    return ids


def _run_retry(test_db, purge):
    from tasks.gdpr_tasks import retry_pending_vector_deletions

    with (
        patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch("tasks.gdpr_tasks.purge_document_vectors", purge),
    ):
        return retry_pending_vector_deletions.run()


def _rows(db, ids):
    db.expire_all()
    return (
        db.query(PendingVectorDeletion)
        .filter(PendingVectorDeletion.document_id.in_(ids))
        .all()
    )


def test_retry_removes_chunks_after_qdrant_outage(test_db):
    """Akzeptanz: Qdrant fällt bei der Löschung aus, ein späterer Lauf
    entfernt die Chunks und die Vormerkungen."""
    test_db.query(PendingVectorDeletion).delete()
    ids = _pending(test_db)
    state = {"down": True}
    calls = []

    def purge(document_ids):
        calls.append(sorted(document_ids))
        if state["down"]:
            raise RuntimeError("qdrant down")
        return "deleted"

    with pytest.raises(VectorRetryFailed):
        _run_retry(test_db, purge)
    rows = _rows(test_db, ids)
    assert len(rows) == 2
    assert all(r.attempts == 1 and "qdrant down" in r.last_error for r in rows)
    # Totalausfall: Chunk-Aufruf plus höchstens drei Einzelversuche
    assert len(calls) <= 4

    state["down"] = False
    result = _run_retry(test_db, purge)
    assert result["failed"] == 0
    assert _rows(test_db, ids) == []
    audit = (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "gdpr_vector_cleanup_completed")
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert audit is not None and set(ids) <= set(
        json.loads(audit.additional_data)["document_ids"]
    )


def test_retry_isolates_poisoned_document_and_clears_the_rest(test_db):
    test_db.query(PendingVectorDeletion).delete()
    test_db.commit()
    ids = _pending(test_db, 4)
    poison = ids[0]

    def purge(document_ids):
        if poison in document_ids:
            raise RuntimeError("bad filter")
        return "deleted"

    with patch("tasks.gdpr_tasks.VECTOR_RETRY_CHUNK_SIZE", 2):
        with pytest.raises(VectorRetryFailed):
            _run_retry(test_db, purge)

    rows = _rows(test_db, ids)
    assert [r.document_id for r in rows] == [poison]
    assert rows[0].attempts == 1 and "bad filter" in rows[0].last_error


def test_retry_without_pending_rows_does_not_call_qdrant(test_db):
    from unittest.mock import MagicMock

    test_db.query(PendingVectorDeletion).delete()
    test_db.commit()
    purge = MagicMock()

    result = _run_retry(test_db, purge)

    assert result == {"pending": 0, "deleted": 0, "failed": 0}
    purge.assert_not_called()


def test_retry_logs_critical_after_many_failed_attempts(test_db):
    ids = _pending(test_db, 1)
    row = _rows(test_db, ids)[0]
    row.attempts = VECTOR_RETRY_ALERT_ATTEMPTS - 1
    test_db.commit()

    def purge(document_ids):
        raise RuntimeError("still down")

    with patch("tasks.gdpr_tasks.logger") as log:
        with pytest.raises(VectorRetryFailed):
            _run_retry(test_db, purge)

    assert log.critical.called
    assert _rows(test_db, ids)[0].attempts == VECTOR_RETRY_ALERT_ATTEMPTS


def test_retry_batch_limit_processes_rest_in_next_run(test_db):
    from unittest.mock import MagicMock

    test_db.query(PendingVectorDeletion).delete()
    test_db.commit()
    ids = _pending(test_db, 3)
    purge = MagicMock(return_value="deleted")

    with patch("tasks.gdpr_tasks.VECTOR_RETRY_BATCH_LIMIT", 2):
        first = _run_retry(test_db, purge)
        second = _run_retry(test_db, purge)

    assert first["deleted"] == 2
    assert second["deleted"] == 1
    assert _rows(test_db, ids) == []


def test_retry_error_below_threshold_is_not_critical(test_db):
    ids = _pending(test_db, 1)
    row = _rows(test_db, ids)[0]
    row.attempts = 5
    test_db.commit()

    def purge(document_ids):
        raise RuntimeError("down")

    with patch("tasks.gdpr_tasks.logger") as log:
        with pytest.raises(VectorRetryFailed):
            _run_retry(test_db, purge)

    assert log.error.called and not log.critical.called


def test_retry_after_failed_deletion_uses_rows_created_by_service(test_db):
    """Service legt bei Qdrant-Ausfall die Vormerkung an, der Job räumt genau
    diese Dokument-IDs ab."""
    from unittest.mock import AsyncMock, MagicMock

    from models.document import Document
    from services.gdpr_deletion_service import delete_user_and_gdpr_data

    institution = _make_institution(test_db, "gdpr-tasks-retry-e2e")
    user = _make_user(test_db, institution, "e2e@gdpr-tasks-retry-e2e.ch")
    doc = Document(
        filename="e2e.pdf",
        original_filename="e2e.pdf",
        file_path="/tmp/e2e.pdf",
        file_size=1,
        mime_type="application/pdf",
        user_id=user.id,
    )
    test_db.add(doc)
    test_db.commit()
    doc_id = doc.id

    broken = MagicMock(delete_documents_chunks=AsyncMock(side_effect=RuntimeError("x")))
    with patch(
        "services.gdpr_deletion_service.get_vector_service", return_value=broken
    ):
        result = delete_user_and_gdpr_data(
            test_db, user, action="account_deleted_immediately"
        )
    assert result["vectors"] == "pending"

    seen = []
    _run_retry(test_db, lambda ids: seen.extend(ids) or "deleted")

    assert doc_id in seen
    assert _rows(test_db, [doc_id]) == []


def test_retry_task_is_registered_in_beat_and_routes():
    from celery_app import celery_app

    import tasks.gdpr_tasks  # noqa: F401  (Registrierung unabhängig von der Testreihenfolge)

    task = "tasks.gdpr_tasks.retry_pending_vector_deletions"
    assert "tasks.gdpr_tasks" in celery_app.conf.include
    entry = celery_app.conf.beat_schedule["retry-pending-vector-deletions-hourly"]
    assert entry["task"] == task
    assert celery_app.conf.task_routes[task]["queue"] == "maintenance_processing"
    assert task in celery_app.tasks


def test_retry_attempt_count_is_not_double_counted(test_db):
    """Ein Fehlschlag bei attempts=22 ergibt 23 und noch kein CRITICAL."""
    ids = _pending(test_db, 1)
    row = _rows(test_db, ids)[0]
    row.attempts = VECTOR_RETRY_ALERT_ATTEMPTS - 2
    test_db.commit()

    def purge(document_ids):
        raise RuntimeError("down")

    with patch("tasks.gdpr_tasks.logger") as log:
        with pytest.raises(VectorRetryFailed):
            _run_retry(test_db, purge)

    assert _rows(test_db, ids)[0].attempts == VECTOR_RETRY_ALERT_ATTEMPTS - 1
    assert not log.critical.called


def test_retry_aborts_and_keeps_rows_when_completed_audit_fails(test_db):
    from unittest.mock import MagicMock

    ids = _pending(test_db, 1)
    purge = MagicMock(return_value="deleted")

    with patch.object(AuditService, "log_action", return_value=None):
        with patch("tasks.gdpr_tasks.logger") as log:
            with pytest.raises(RuntimeError, match="Audit-Eintrag") as exc_info:
                _run_retry(test_db, purge)

    assert not isinstance(exc_info.value, VectorRetryFailed)
    assert log.critical.called
    assert len(_rows(test_db, ids)) == 1


def test_retry_without_real_vector_service_keeps_rows_and_fails(test_db, monkeypatch):
    """Worker ohne echten Vektordienst (z. B. DEPLOYMENT_MODE fehlt): die
    Vormerkung darf nicht verschwinden, der Lauf schlägt fehl."""
    monkeypatch.setenv("DEPLOYMENT_MODE", "core")
    from services.vector_service_factory import VectorServicePlaceholder
    from tasks.gdpr_tasks import retry_pending_vector_deletions

    test_db.query(PendingVectorDeletion).delete()
    ids = _pending(test_db, 1)

    with (
        patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch(
            "services.gdpr_deletion_service.get_vector_service",
            return_value=VectorServicePlaceholder(),
        ),
    ):
        with pytest.raises(VectorRetryFailed):
            retry_pending_vector_deletions.run()

    rows = _rows(test_db, ids)
    assert len(rows) == 1 and rows[0].attempts == 1
    assert "DEPLOYMENT_MODE" in rows[0].last_error


def test_retry_single_chunk_with_poison_still_clears_healthy_documents(test_db):
    """Nur ein Chunk (<= Chunk-Grösse): die Einzelisolation greift trotzdem."""
    ids = _pending(test_db, 3)
    poison = ids[1]

    def purge(document_ids):
        if poison in document_ids:
            raise RuntimeError("bad filter")
        return "deleted"

    with pytest.raises(VectorRetryFailed):
        _run_retry(test_db, purge)

    assert [r.document_id for r in _rows(test_db, ids)] == [poison]
    audit = (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "gdpr_vector_cleanup_completed")
        .order_by(AuditLog.id.desc())
        .first()
    )
    confirmed = json.loads(audit.additional_data)["document_ids"]
    assert poison not in confirmed and set(confirmed) == set(ids) - {poison}


def test_retry_total_outage_limits_single_attempts(test_db):
    """Totalausfall: Chunk-Aufruf plus höchstens drei Einzelversuche."""
    ids = _pending(test_db, 10)
    calls = []

    def purge(document_ids):
        calls.append(len(document_ids))
        raise ConnectionError("down")

    with pytest.raises(VectorRetryFailed):
        _run_retry(test_db, purge)

    assert calls == [10, 1, 1, 1]
    assert all(r.attempts == 1 for r in _rows(test_db, ids))


def test_retry_mixed_chunks_all_singles_fail_records_each_error(test_db):
    ids = _pending(test_db, 4)

    def purge(document_ids):
        if len(document_ids) == 2 and set(document_ids) == set(ids[:2]):
            return "deleted"
        raise RuntimeError(f"bad {sorted(document_ids)}")

    with patch("tasks.gdpr_tasks.VECTOR_RETRY_CHUNK_SIZE", 2):
        with pytest.raises(VectorRetryFailed):
            _run_retry(test_db, purge)

    rows = {r.document_id: r for r in _rows(test_db, ids)}
    assert set(rows) == set(ids[2:])
    assert all(f"bad [{d}]" in rows[d].last_error for d in ids[2:])


def test_retry_fairness_failed_rows_do_not_starve_fresh_rows(test_db):
    ids = _pending(test_db, 3)
    poison = ids[0]

    def purge(document_ids):
        if poison in document_ids:
            raise RuntimeError("bad")
        return "deleted"

    with patch("tasks.gdpr_tasks.VECTOR_RETRY_BATCH_LIMIT", 2):
        with patch("tasks.gdpr_tasks.VECTOR_RETRY_CHUNK_SIZE", 1):
            with pytest.raises(VectorRetryFailed):
                _run_retry(test_db, purge)
            with pytest.raises(VectorRetryFailed):
                _run_retry(test_db, purge)

    assert [r.document_id for r in _rows(test_db, ids)] == [poison]


def test_retry_soft_time_limit_commits_progress_and_fails(test_db):
    from celery.exceptions import SoftTimeLimitExceeded

    ids = _pending(test_db, 4)
    calls = []

    def purge(document_ids):
        calls.append(document_ids)
        if len(calls) == 2:
            raise SoftTimeLimitExceeded()
        return "deleted"

    with patch("tasks.gdpr_tasks.VECTOR_RETRY_CHUNK_SIZE", 2):
        with pytest.raises(VectorRetryFailed):
            _run_retry(test_db, purge)

    # erster Chunk bestätigt und entfernt, der Rest bleibt für den nächsten Lauf
    assert len(_rows(test_db, ids)) == 2


def test_retry_tolerates_rows_removed_by_overlapping_run(test_db):
    ids = _pending(test_db, 2)

    def purge(document_ids):
        test_db.query(PendingVectorDeletion).filter(
            PendingVectorDeletion.document_id == ids[0]
        ).delete(synchronize_session=False)
        return "deleted"

    result = _run_retry(test_db, purge)

    assert result["failed"] == 0
    assert _rows(test_db, ids) == []


def test_retry_logs_all_failures_when_recording_them_fails(test_db):
    _pending(test_db, 1)

    def purge(document_ids):
        raise RuntimeError("down")

    with (
        patch("tasks.gdpr_tasks.logger") as log,
        patch.object(test_db, "commit", side_effect=OperationalError("x", {}, None)),
    ):
        with pytest.raises(VectorRetryFailed):
            _run_retry(test_db, purge)

    assert any(
        "nicht festgehalten" in str(c.args[0]) for c in log.critical.call_args_list
    )
