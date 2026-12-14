"""EXAMCRAFT-299: Prompt-Vektoren bei der Konto-Löschung entfernen (Art. 17)."""

import uuid
from unittest.mock import patch

import pytest

from models.auth import Institution, User, UserStatus
from models.pending_prompt_vector_deletion import PendingPromptVectorDeletion
from services.gdpr_deletion_service import delete_user_and_gdpr_data
from tasks.gdpr_tasks import VectorRetryFailed, retry_pending_prompt_vector_deletions


@pytest.fixture(autouse=True)
def _full_mode(monkeypatch):
    monkeypatch.setenv("DEPLOYMENT_MODE", "full")


@pytest.fixture(autouse=True)
def _clean_rows(test_db):
    test_db.query(PendingPromptVectorDeletion).delete()
    test_db.commit()


def _user(db) -> User:
    slug = f"ex299-{uuid.uuid4().hex[:8]}"
    inst = Institution(
        name=slug,
        slug=slug,
        subscription_tier="professional",
        max_users=10,
        max_documents=100,
        max_questions_per_month=1000,
    )
    db.add(inst)
    db.flush()
    user = User(
        email=f"{slug}@example.ch",
        password_hash="dummy",  # pragma: allowlist secret
        first_name="T",
        last_name="U",
        institution_id=inst.id,
        status=UserStatus.ACTIVE.value,
        zitadel_sub=f"sub-{slug}",
    )
    db.add(user)
    db.commit()
    return user


@pytest.fixture(autouse=True)
def _zitadel_delete_mocked():
    """Zitadel-Löschung mocken: die Test-User haben eine ``zitadel_sub``."""
    with patch("services.gdpr_deletion_service.delete_zitadel_user", return_value=True):
        yield


def _delete(db, user, *, prompt_ids, purge):
    with (
        patch(
            "services.gdpr_deletion_service._private_prompt_ids",
            return_value=prompt_ids,
        ),
        patch("services.gdpr_deletion_service.purge_prompt_vectors", purge),
    ):
        return delete_user_and_gdpr_data(db, user, action="account_deleted_immediately")


def _pending(db, ids):
    db.expire_all()
    return (
        db.query(PendingPromptVectorDeletion)
        .filter(PendingPromptVectorDeletion.prompt_id.in_(ids))
        .all()
    )


def test_deletion_purges_private_prompt_vectors_and_clears_marker(test_db):
    user = _user(test_db)
    ids = [str(uuid.uuid4()), str(uuid.uuid4())]
    seen = []
    result = _delete(
        test_db, user, prompt_ids=ids, purge=lambda p: seen.extend(p) or "deleted"
    )
    assert result["prompt_vectors"] == "deleted"
    assert sorted(seen) == sorted(ids)
    assert _pending(test_db, ids) == []


def test_deletion_without_private_prompts_reports_none(test_db):
    user = _user(test_db)
    result = _delete(test_db, user, prompt_ids=[], purge=lambda p: "deleted")
    assert result["prompt_vectors"] == "none"


def test_qdrant_outage_keeps_marker_and_user_deletion_stays_valid(test_db):
    user = _user(test_db)
    user_id = user.id
    ids = [str(uuid.uuid4())]

    def boom(_):
        raise RuntimeError("qdrant down")

    result = _delete(test_db, user, prompt_ids=ids, purge=boom)
    assert result["prompt_vectors"] == "pending"
    assert test_db.query(User).filter(User.id == user_id).first() is None
    rows = _pending(test_db, ids)
    assert len(rows) == 1 and rows[0].attempts == 1
    assert "qdrant down" in rows[0].last_error


def _run_retry(test_db, purge):
    with (
        patch("tasks.gdpr_tasks.SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch("tasks.gdpr_tasks.purge_prompt_vectors", purge),
    ):
        return retry_pending_prompt_vector_deletions.run()


def test_retry_clears_marker_after_outage(test_db):
    ids = [str(uuid.uuid4())]
    test_db.add(PendingPromptVectorDeletion(prompt_id=ids[0]))
    test_db.commit()
    result = _run_retry(test_db, lambda p: "deleted")
    assert result["deleted"] >= 1
    assert _pending(test_db, ids) == []


def test_retry_failure_keeps_marker_and_fails_task(test_db):
    ids = [str(uuid.uuid4())]
    test_db.add(PendingPromptVectorDeletion(prompt_id=ids[0]))
    test_db.commit()

    def boom(_):
        raise RuntimeError("still down")

    with pytest.raises(VectorRetryFailed):
        _run_retry(test_db, boom)
    rows = _pending(test_db, ids)
    assert len(rows) == 1 and rows[0].attempts == 1


def test_retry_treats_skipped_as_failure(test_db):
    ids = [str(uuid.uuid4())]
    test_db.add(PendingPromptVectorDeletion(prompt_id=ids[0]))
    test_db.commit()
    with pytest.raises(VectorRetryFailed):
        _run_retry(test_db, lambda p: "skipped")
    assert len(_pending(test_db, ids)) == 1


def test_purge_skips_in_core_mode(monkeypatch):
    from services.gdpr_deletion_service import purge_prompt_vectors

    monkeypatch.delenv("DEPLOYMENT_MODE", raising=False)
    assert purge_prompt_vectors(["x"]) == "skipped"


def test_purge_full_mode_without_premium_raises(monkeypatch):
    from services.gdpr_deletion_service import purge_prompt_vectors

    monkeypatch.setenv("DEPLOYMENT_MODE", "full")
    with patch.dict("sys.modules", {"premium.services.prompt_vector_service": None}):
        with pytest.raises(ImportError):
            purge_prompt_vectors(["x"])


def test_task_registered_in_beat_and_routes():
    import tasks.gdpr_tasks  # noqa: F401
    from celery_app import celery_app

    task = "tasks.gdpr_tasks.retry_pending_prompt_vector_deletions"
    entry = celery_app.conf.beat_schedule[
        "retry-pending-prompt-vector-deletions-hourly"
    ]
    assert entry["task"] == task
    assert celery_app.conf.task_routes[task]["queue"] == "maintenance_processing"
    assert task in celery_app.tasks


def test_skipped_status_keeps_marker_for_the_worker(test_db):
    user = _user(test_db)
    ids = [str(uuid.uuid4())]
    result = _delete(test_db, user, prompt_ids=ids, purge=lambda p: "skipped")
    assert result["prompt_vectors"] == "skipped"
    assert len(_pending(test_db, ids)) == 1


def test_lookup_failure_aborts_account_deletion(test_db):
    user = _user(test_db)
    user_id = user.id

    def boom(db, uid):
        raise RuntimeError("schema drift")

    with patch("services.gdpr_deletion_service._private_prompt_ids", boom):
        with pytest.raises(RuntimeError):
            delete_user_and_gdpr_data(
                test_db, user, action="account_deleted_immediately"
            )
    test_db.expire_all()
    assert test_db.query(User).filter(User.id == user_id).first() is not None


def test_core_mode_records_no_markers(test_db, monkeypatch):
    monkeypatch.setenv("DEPLOYMENT_MODE", "core")
    user = _user(test_db)
    ids = [str(uuid.uuid4())]
    result = _delete(test_db, user, prompt_ids=ids, purge=lambda p: "skipped")
    assert result["prompt_vectors"] == "none"
    assert _pending(test_db, ids) == []


def test_retry_isolates_poisoned_prompt_and_clears_the_rest(test_db):
    good = [str(uuid.uuid4()), str(uuid.uuid4())]
    bad = str(uuid.uuid4())
    test_db.add_all(PendingPromptVectorDeletion(prompt_id=p) for p in [*good, bad])
    test_db.commit()

    def purge(ids):
        if bad in ids:
            raise RuntimeError("poison")
        return "deleted"

    with pytest.raises(VectorRetryFailed):
        _run_retry(test_db, purge)
    assert _pending(test_db, good) == []
    rows = _pending(test_db, [bad])
    assert len(rows) == 1 and rows[0].attempts == 1
    assert "poison" in rows[0].last_error


def test_retry_audit_failure_advances_last_attempt(test_db):
    ids = [str(uuid.uuid4())]
    test_db.add(PendingPromptVectorDeletion(prompt_id=ids[0]))
    test_db.commit()
    with patch("tasks.gdpr_tasks.AuditService.log_action", return_value=None):
        with pytest.raises(RuntimeError):
            _run_retry(test_db, lambda p: "deleted")
    rows = _pending(test_db, ids)
    assert len(rows) == 1 and rows[0].last_attempt_at is not None
