"""TF-337 regression guard: retry_generation writes a create_question AuditLog.

Before TF-337, only the initial trigger in ``generate_rag_exam`` wrote
the AuditLog. Retried generations (``api/rag_exams.py:retry_generation``)
were invisible — they showed up in QuestionGenerationJob but neither in
the dashboard activity widget nor on the new ``/aktivitaeten`` page.
This test pins the new behaviour so the next refactor doesn't quietly
drop the audit row again.
"""

import asyncio
import json
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from api.rag_exams import retry_generation
from models.auth import AuditLog, Institution, User, UserStatus
from models.document import Document, DocumentStatus, DocumentVisibility
from models.question_generation_job import QuestionGenerationJob


@pytest.fixture
def stage(test_db):
    """Owner-style fixture mirroring test_rag_exams_owner.stage.

    No hardcoded PK IDs: the CI DB is shared across the suite, and explicit
    PK inserts collide with autoincremented rows once a sibling test pushes
    the sequence past the literal value (TF-435 surfaced this when its added
    user inserts advanced ``users_id_seq`` past 420). Let the DB assign IDs
    and reference them via ``.id``; namespace email/slug to stay collision-free.
    """
    inst = Institution(
        name="RetryAudit",
        slug="retryaudit",
        subscription_tier="professional",
        max_users=10,
        max_documents=100,
        max_questions_per_month=1000,
    )
    test_db.add(inst)
    test_db.flush()
    owner = User(
        email="owner@retry.ch",
        first_name="O",
        last_name="W",
        institution_id=inst.id,
        status=UserStatus.ACTIVE.value,
        is_superuser=False,
    )
    test_db.add(owner)
    test_db.flush()
    # Retry re-checks the stored documents for the job owner (TF-969).
    doc = Document(
        filename="retry-audit.pdf",
        original_filename="retry-audit.pdf",
        file_path="/tmp/retry-audit.pdf",
        file_size=10,
        mime_type="application/pdf",
        status=DocumentStatus.PROCESSED,
        institution_id=inst.id,
        user_id=owner.id,
        visibility=DocumentVisibility.PRIVATE,
    )
    test_db.add(doc)
    test_db.flush()
    job = QuestionGenerationJob(
        task_id="rag-task-original",
        user_id=owner.id,
        topic="Audit-Coverage",
        question_count=7,
        status="FAILURE",
        request_data={
            "question_count": 7,
            "topic": "Audit-Coverage",
            "document_ids": [doc.id],
        },
    )
    test_db.add(job)
    test_db.commit()
    return SimpleNamespace(owner=owner, job=job)


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_retry_writes_create_question_audit_log(stage, test_db, mocker):
    """After a successful retry an AuditLog with action=create_question
    exists for the new task_id, scoped to the original owner.

    Regression guard for TF-337: without this row, retried generations
    are invisible to the dashboard widget and to /aktivitaeten.
    """
    s = stage
    mocker.patch("api.rag_exams.generate_questions_task")

    # audit_service.log_action commits, so earlier tests in the same run can
    # leak rows past the test_db rollback boundary. Use delta-based counting
    # scoped to this owner instead of an absolute zero baseline.
    rows_before = (
        test_db.query(AuditLog)
        .filter(
            AuditLog.action == "create_question",
            AuditLog.user_id == s.owner.id,
        )
        .count()
    )

    response = _run(
        retry_generation(
            task_id=s.job.task_id,
            http_request=None,
            current_user=s.owner,
            db=test_db,
        )
    )
    new_task_id = response.task_id
    assert new_task_id != s.job.task_id

    logs = (
        test_db.query(AuditLog)
        .filter(
            AuditLog.action == "create_question",
            AuditLog.resource_id == new_task_id,
        )
        .all()
    )
    assert len(logs) == 1
    log = logs[0]
    assert log.user_id == s.owner.id
    assert log.resource_id == new_task_id
    assert log.status == "success"

    rows_after = (
        test_db.query(AuditLog)
        .filter(
            AuditLog.action == "create_question",
            AuditLog.user_id == s.owner.id,
        )
        .count()
    )
    assert rows_after == rows_before + 1

    # additional_data carries the topic + question_count so the
    # activity-feed title resolution works without an extra DB hop,
    # plus the retry_of_task_id breadcrumb for forensic queries.
    extra = json.loads(log.additional_data)
    assert extra["topic"] == "Audit-Coverage"
    assert extra["question_count"] == 7
    assert extra["retry_of_task_id"] == s.job.task_id


@pytest.mark.parametrize("by_superuser", [False, True])
def test_retry_row_never_holds_the_address_of_a_superuser(
    stage, test_db, mocker, by_superuser
):
    """EXAMCRAFT-407: the row belongs to the owner and is part of their data
    export; the superuser's address stays in the superuser_bypass row."""
    s = stage
    actor = s.owner
    if by_superuser:
        actor = User(
            email="superuser@retry.ch",
            first_name="S",
            last_name="U",
            institution_id=s.owner.institution_id,
            status=UserStatus.ACTIVE.value,
            is_superuser=True,
        )
        test_db.add(actor)
        test_db.commit()
    mocker.patch("api.rag_exams.generate_questions_task")
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/",
            "headers": [(b"user-agent", b"actor-agent")],
            "client": ("203.0.113.9", 1),
        }
    )

    response = _run(
        retry_generation(
            task_id=s.job.task_id,
            http_request=request,
            current_user=actor,
            db=test_db,
        )
    )

    row = (
        test_db.query(AuditLog)
        .filter(
            AuditLog.action == "create_question",
            AuditLog.resource_id == response.task_id,
        )
        .one()
    )
    assert row.user_id == s.owner.id
    if not by_superuser:
        assert (row.ip_address, row.user_agent) == ("203.0.113.9", "actor-agent")
        return
    assert (row.ip_address, row.user_agent) == (None, None)
    bypass = (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "superuser_bypass", AuditLog.user_id == actor.id)
        .all()
    )
    assert "203.0.113.9" in {log.ip_address for log in bypass}


def test_retry_succeeds_when_audit_write_fails(stage, test_db, mocker):
    """Audit failure must NOT 500 the retry — the Celery task is
    already enqueued and a 500 would prompt the user to retry, double-
    charging quota. Pin this so a refactor that lifts the audit call
    out of the narrow try/except surfaces in CI.

    Failure mode caught: a regression that re-raises AuditService
    failures, or moves the audit write before the Celery enqueue.
    """
    s = stage
    mocker.patch("api.rag_exams.generate_questions_task")
    mocker.patch(
        "services.audit_service.AuditService.log_action",
        side_effect=RuntimeError("audit DB down"),
    )

    response = _run(
        retry_generation(
            task_id=s.job.task_id,
            http_request=None,
            current_user=s.owner,
            db=test_db,
        )
    )
    # Retry succeeded — task_id returned, new job row exists.
    assert response.task_id != s.job.task_id
    assert (
        test_db.query(QuestionGenerationJob)
        .filter(QuestionGenerationJob.task_id == response.task_id)
        .count()
        == 1
    )
    # No audit row was written for THIS retry's new task (the patched call
    # raised). Earlier tests in the run can leak older create_question rows
    # through audit_service's internal commit, so scope to the new task_id.
    assert (
        test_db.query(AuditLog)
        .filter(
            AuditLog.action == "create_question",
            AuditLog.resource_id == response.task_id,
        )
        .count()
        == 0
    )
