"""EXAMCRAFT-304: Unterschiede der beiden Qdrant-Löschpfade festhalten.

Dokument-Chunks (EXAMCRAFT-298) und Prompt-Vektoren (EXAMCRAFT-299) teilen sich
die Hilfsfunktionen, verhalten sich aber an einigen Stellen bewusst verschieden.
Alle Tests bestehen auch gegen den Code vor der Zusammenführung.
"""

import json
import random
import uuid
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Query

from models.auth import AuditLog
from models.pending_prompt_vector_deletion import PendingPromptVectorDeletion
from models.pending_vector_deletion import PendingVectorDeletion
from services import gdpr_deletion_service as service
from services.audit_service import AuditService
from tasks import gdpr_tasks


class _Path:
    """Einheitlicher Zugriff der Tests auf einen der beiden Löschpfade."""

    def __init__(self, name, model, key, action, resource_type, new_id):
        self.name = name
        self.model = model
        self.column = getattr(model, key)
        self.key = key
        self.action = action
        self.resource_type = resource_type
        self.new_id = new_id
        self.on_close = lambda: None

    def add(self, db, count, **values):
        ids = [self.new_id() for _ in range(count)]
        # Einzeln geflusht: der Job sortiert nach ``id``, die Reihenfolge steht fest.
        for value in ids:
            db.add(self.model(**{self.key: value}, **values))
            db.flush()
        db.commit()
        return ids

    def rows(self, db, ids):
        db.expire_all()
        found = db.query(self.model).filter(self.column.in_(ids)).all()
        return {getattr(row, self.key): row for row in found}

    def delete_after_commit(self, db, ids, purge, user_id=4711):
        with patch.object(service, f"purge_{self.name}_vectors", purge):
            return getattr(service, f"_delete_{self.name}_vectors")(db, ids, user_id)

    def retry(self, db, purge):
        task = {
            "document": gdpr_tasks.retry_pending_vector_deletions,
            "prompt": gdpr_tasks.retry_pending_prompt_vector_deletions,
        }[self.name]
        with (
            patch.object(gdpr_tasks, "SessionLocal", return_value=db),
            patch.object(db, "close", side_effect=lambda: self.on_close()),
            patch.object(gdpr_tasks, f"purge_{self.name}_vectors", purge),
        ):
            return task.run()

    def last_audit(self, db, suffix):
        return (
            db.query(AuditLog)
            .filter(AuditLog.action == f"{self.action}_{suffix}")
            .order_by(AuditLog.id.desc())
            .first()
        )


DOCUMENT = _Path(
    "document",
    PendingVectorDeletion,
    "document_id",
    "gdpr_vector_cleanup",
    AuditService.RESOURCE_DOCUMENT,
    lambda: random.randrange(2_000_000_000, 2_100_000_000),
)
PROMPT = _Path(
    "prompt",
    PendingPromptVectorDeletion,
    "prompt_id",
    "gdpr_prompt_vector_cleanup",
    AuditService.RESOURCE_PROMPT,
    lambda: str(uuid.uuid4()),
)
both_paths = pytest.mark.parametrize("path", [DOCUMENT, PROMPT], ids=lambda p: p.name)


@pytest.fixture(autouse=True)
def _clean_rows(test_db):
    def clean():
        test_db.rollback()
        for path in (DOCUMENT, PROMPT):
            test_db.query(path.model).delete()
        test_db.commit()

    clean()
    yield
    clean()


def _down(_ids):
    raise RuntimeError("down")


# --- Löschung direkt nach dem Commit ---------------------------------------


@both_paths
def test_success_writes_audit_and_clears_marker(test_db, path):
    ids = path.add(test_db, 2)
    assert path.delete_after_commit(test_db, ids, lambda _: "deleted") == "deleted"
    assert path.rows(test_db, ids) == {}
    audit = path.last_audit(test_db, "completed")
    assert audit.user_id is None
    assert audit.resource_type == path.resource_type
    assert json.loads(audit.additional_data) == {
        f"{path.key}s": ids,
        "result": "deleted",
    }


@both_paths
def test_failure_records_attempt_and_pending_audit(test_db, path):
    ids = path.add(test_db, 2)
    with patch.object(service, "logger") as log:
        assert path.delete_after_commit(test_db, ids, _down) == "pending"
    assert log.error.call_args.args[1:] == (ids, 4711)
    rows = path.rows(test_db, ids)
    assert [(r.attempts, r.last_error) for r in rows.values()] == [
        (1, "RuntimeError: down")
    ] * 2
    audit = path.last_audit(test_db, "pending")
    assert audit.user_id is None
    assert audit.status == AuditService.STATUS_ERROR
    assert audit.resource_type == path.resource_type
    assert audit.error_message == "RuntimeError: down"
    assert json.loads(audit.additional_data) == {f"{path.key}s": ids}


@both_paths
def test_failure_logs_critical_when_pending_audit_is_missing(test_db, path):
    ids = path.add(test_db, 1)
    with (
        patch.object(service, "logger") as log,
        patch.object(AuditService, "log_action", return_value=None),
    ):
        assert path.delete_after_commit(test_db, ids, _down) == "pending"
    assert log.critical.called
    assert path.rows(test_db, ids)[ids[0]].attempts == 1


@both_paths
def test_missing_completed_audit_keeps_marker(test_db, path):
    ids = path.add(test_db, 1)
    with patch.object(AuditService, "log_action", return_value=None):
        assert path.delete_after_commit(test_db, ids, lambda _: "deleted") == "deleted"
    assert set(path.rows(test_db, ids)) == set(ids)


@pytest.mark.parametrize(
    "path, kept, logs_error", [(DOCUMENT, False, False), (PROMPT, True, True)]
)
def test_skipped_clears_only_document_markers(test_db, path, kept, logs_error):
    ids = path.add(test_db, 1)
    with (
        patch.object(service, "logger") as log,
        patch.object(AuditService, "log_action") as audit,
    ):
        assert path.delete_after_commit(test_db, ids, lambda _: "skipped") == "skipped"
    assert bool(path.rows(test_db, ids)) is kept
    assert log.error.called is logs_error
    audit.assert_not_called()


# --- Retry-Jobs ------------------------------------------------------------


@both_paths
def test_retry_success_result_and_audit(test_db, path):
    ids = path.add(test_db, 2)
    result = path.retry(test_db, lambda _: "deleted")
    assert result == {"pending": 2, "deleted": 2, "failed": 0}
    audit = path.last_audit(test_db, "completed")
    assert audit.resource_type == path.resource_type
    assert json.loads(audit.additional_data) == {
        f"{path.key}s": ids,
        "result": "deleted",
    }


@pytest.mark.parametrize("path, singles", [(DOCUMENT, 6), (PROMPT, 4)])
def test_retry_give_up_rule_after_an_earlier_success(test_db, path, singles):
    """Dokumente: ein Erfolg beweist, dass Qdrant läuft, alle werden versucht.
    Prompts: drei Fehlschläge in Folge beenden die Einzelversuche immer."""
    ids = path.add(test_db, 6)
    calls = []

    def purge(batch):
        calls.append(list(batch))
        if batch == [ids[0]]:
            return "deleted"
        raise RuntimeError(f"bad {len(batch)}")

    with pytest.raises(gdpr_tasks.VectorRetryFailed):
        path.retry(test_db, purge)

    assert calls == [ids] + [[i] for i in ids[:singles]]
    rows = path.rows(test_db, ids)
    assert set(rows) == set(ids[1:])
    assert all(r.attempts == 1 for r in rows.values())
    # Nicht einzeln Versuchte tragen den Fehlertext des ganzen Batches.
    assert [rows[i].last_error for i in ids[1:]] == [
        "RuntimeError: bad 1" if n < singles else "RuntimeError: bad 6"
        for n in range(1, 6)
    ]


@pytest.mark.parametrize("path, counted", [(DOCUMENT, False), (PROMPT, True)])
def test_retry_time_limit_counts_untried_only_for_prompts(test_db, path, counted):
    ids = path.add(test_db, 4)

    def purge(batch):
        if batch == [ids[0]]:
            return "deleted"
        if batch == [ids[2]]:
            raise SoftTimeLimitExceeded()
        raise RuntimeError("bad")

    with pytest.raises(gdpr_tasks.VectorRetryFailed):
        path.retry(test_db, purge)

    rows = path.rows(test_db, ids)
    assert set(rows) == set(ids[1:])
    assert (rows[ids[1]].attempts, rows[ids[1]].last_error) == (1, "RuntimeError: bad")
    for untried in ids[2:]:
        row = rows[untried]
        assert (row.attempts, row.last_error, row.last_attempt_at is not None) == (
            (1, "Zeitlimit erreicht", True) if counted else (0, None, False)
        )


@both_paths
def test_retry_time_limit_without_any_result_fails_the_run(test_db, path):
    ids = path.add(test_db, 1)

    def purge(_batch):
        raise SoftTimeLimitExceeded()

    with patch.object(gdpr_tasks, "logger") as log:
        with pytest.raises(gdpr_tasks.VectorRetryFailed):
            path.retry(test_db, purge)
    assert log.critical.called
    assert path.rows(test_db, ids)[ids[0]].attempts == (1 if path is PROMPT else 0)


@pytest.mark.parametrize("path, critical", [(DOCUMENT, False), (PROMPT, True)])
def test_retry_alert_threshold_basis(test_db, path, critical):
    """Dokumente zählen die fehlgeschlagenen Zeilen, Prompts den ganzen Batch."""
    veteran = path.add(test_db, 1, attempts=gdpr_tasks.VECTOR_RETRY_ALERT_ATTEMPTS - 1)
    fresh = path.add(test_db, 1)

    def purge(batch):
        if fresh[0] in batch:
            raise RuntimeError("bad")
        return "deleted"

    with patch.object(gdpr_tasks, "logger") as log:
        with pytest.raises(gdpr_tasks.VectorRetryFailed):
            path.retry(test_db, purge)
    assert log.critical.called is critical
    assert set(path.rows(test_db, veteran + fresh)) == set(fresh)


@pytest.mark.parametrize("path, advanced", [(DOCUMENT, False), (PROMPT, True)])
def test_retry_missing_audit_advances_only_prompt_rows(test_db, path, advanced):
    ids = path.add(test_db, 1)
    with patch.object(AuditService, "log_action", return_value=None):
        with pytest.raises(RuntimeError, match="Audit-Eintrag") as exc_info:
            path.retry(test_db, lambda _: "deleted")
    assert not isinstance(exc_info.value, gdpr_tasks.VectorRetryFailed)
    row = path.rows(test_db, ids)[ids[0]]
    assert row.attempts == 0
    assert (row.last_attempt_at is not None) is advanced


@pytest.mark.parametrize("path, before_purge", [(DOCUMENT, True), (PROMPT, False)])
def test_retry_attempt_timestamp(test_db, path, before_purge):
    ids = path.add(test_db, 1)
    seen = []

    def purge(_batch):
        seen.append(datetime.now(timezone.utc))
        raise RuntimeError("down")

    with pytest.raises(gdpr_tasks.VectorRetryFailed):
        path.retry(test_db, purge)
    attempted_at = path.rows(test_db, ids)[ids[0]].last_attempt_at
    assert (attempted_at <= seen[0]) is before_purge


@pytest.mark.parametrize(
    "path, batches", [(DOCUMENT, [[0, 1], [2]]), (PROMPT, [[0, 1]])]
)
def test_retry_batch_size(test_db, path, batches):
    """Dokumente: mehrere Chunks pro Lauf. Prompts: ein Chunk pro Lauf."""
    ids = path.add(test_db, 3)
    calls = []
    with patch.object(gdpr_tasks, "VECTOR_RETRY_CHUNK_SIZE", 2):
        path.retry(test_db, lambda batch: calls.append(list(batch)) or "deleted")
    assert calls == [[ids[n] for n in batch] for batch in batches]


@pytest.mark.parametrize("path, errors", [(DOCUMENT, 3), (PROMPT, 1)])
def test_retry_error_log_count(test_db, path, errors):
    """Dokumente loggen jeden Einzelfehlschlag, Prompts nur die Zusammenfassung."""
    path.add(test_db, 2)
    with patch.object(gdpr_tasks, "logger") as log:
        with pytest.raises(gdpr_tasks.VectorRetryFailed):
            path.retry(test_db, _down)
    assert log.error.call_count == errors


@both_paths
def test_retry_commits_failures_before_the_completed_audit(test_db, path):
    """Fehlversuche stehen auch dann fest, wenn der Nachweis danach scheitert."""
    ids = path.add(test_db, 2)

    def purge(batch):
        if ids[1] in batch:
            raise RuntimeError("bad")
        return "deleted"

    with patch.object(AuditService, "log_action", return_value=None):
        with pytest.raises(RuntimeError, match="Audit-Eintrag"):
            path.retry(test_db, purge)
    rows = path.rows(test_db, ids)
    assert rows[ids[0]].attempts == 0
    assert rows[ids[1]].attempts == 1


# --- Gemeinsames Verhalten --------------------------------------------------


def _failing_marker_delete():
    return patch.object(Query, "delete", side_effect=OperationalError("x", {}, None))


@both_paths
def test_no_completed_audit_when_marker_removal_fails(test_db, path):
    """Nachweis und Entfernen der Vormerkung stehen in einer Transaktion."""
    ids = path.add(test_db, 1)
    with _failing_marker_delete():
        path.delete_after_commit(test_db, ids, lambda _: "deleted")
    assert path.last_audit(test_db, "completed") is None
    assert set(path.rows(test_db, ids)) == set(ids)

    with _failing_marker_delete(), pytest.raises(OperationalError):
        path.retry(test_db, lambda _: "deleted")
    assert path.last_audit(test_db, "completed") is None
    assert set(path.rows(test_db, ids)) == set(ids)


@both_paths
def test_failure_while_recording_the_attempt_keeps_the_pending_audit(test_db, path):
    """Der User ist schon gelöscht: der Fehler darf nicht nach aussen dringen."""
    ids = path.add(test_db, 1)
    commit = test_db.commit
    calls = []

    def fail_first():
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("x", {}, None)
        commit()

    with (
        patch.object(test_db, "commit", side_effect=fail_first),
        patch.object(service, "logger") as log,
    ):
        assert path.delete_after_commit(test_db, ids, _down) == "pending"
    assert log.warning.called
    assert path.last_audit(test_db, "pending") is not None
    # Zurückgerollt: der Commit des Audit-Eintrags zieht das Update nicht mit.
    assert path.rows(test_db, ids)[ids[0]].attempts == 0


@both_paths
def test_retry_takes_never_tried_then_oldest_rows_first(test_db, path):
    now = datetime.now(timezone.utc)
    recent = path.add(test_db, 1, last_attempt_at=now)
    old = path.add(test_db, 1, last_attempt_at=now - timedelta(days=1))
    fresh = path.add(test_db, 1)
    calls = []
    with (
        patch.object(gdpr_tasks, "VECTOR_RETRY_BATCH_LIMIT", 1),
        patch.object(gdpr_tasks, "VECTOR_RETRY_CHUNK_SIZE", 1),
    ):
        for _ in range(3):
            path.retry(test_db, lambda batch: calls.append(list(batch)) or "deleted")
    assert calls == [fresh, old, recent]


def test_retry_outage_gives_up_across_document_chunks(test_db):
    """Drei Einzelversuche pro Lauf, nicht pro Chunk."""
    DOCUMENT.add(test_db, 8)
    calls = []

    def purge(batch):
        calls.append(len(batch))
        raise RuntimeError("down")

    with patch.object(gdpr_tasks, "VECTOR_RETRY_CHUNK_SIZE", 4):
        with pytest.raises(gdpr_tasks.VectorRetryFailed):
            DOCUMENT.retry(test_db, purge)
    assert calls == [4, 4, 1, 1, 1]


@both_paths
def test_retry_does_not_repeat_a_chunk_with_one_id(test_db, path):
    ids = path.add(test_db, 1)
    calls = []

    def purge(batch):
        calls.append(list(batch))
        raise RuntimeError("x" * 2000)

    with pytest.raises(gdpr_tasks.VectorRetryFailed):
        path.retry(test_db, purge)
    assert calls == [ids]
    assert len(path.rows(test_db, ids)[ids[0]].last_error) == 1000


@both_paths
@pytest.mark.parametrize("case", ["empty", "success", "failed", "crash"])
def test_retry_always_closes_the_session(test_db, path, case):
    if case != "empty":
        path.add(test_db, 1)
    purge = _down if case == "failed" else lambda _: "deleted"
    outcome = {
        "failed": pytest.raises(gdpr_tasks.VectorRetryFailed),
        "crash": pytest.raises(OperationalError),
    }.get(case, nullcontext())
    crash = _failing_marker_delete() if case == "crash" else nullcontext()
    closed = []
    rollback = test_db.rollback
    with (
        patch.object(path, "on_close", lambda: closed.append(1)),
        patch.object(test_db, "rollback", side_effect=rollback) as rolled_back,
        crash,
        outcome,
    ):
        path.retry(test_db, purge)
    assert closed == [1]
    assert rolled_back.called is (case == "crash")


@both_paths
def test_log_messages_name_the_path(test_db, path):
    ids = path.add(test_db, 1)
    noun = "Dokument" if path is DOCUMENT else "Prompt"
    other = "Prompt" if path is DOCUMENT else "Dokument"
    with patch.object(service, "logger") as log:
        path.delete_after_commit(test_db, ids, _down)
    message = log.error.call_args.args[0]
    assert noun in message and other not in message
