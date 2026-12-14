"""Tests für services.gdpr_deletion_service.delete_user_and_gdpr_data (TF-745).

Siehe docs/superpowers/specs/2026-08-27-tf745-gdpr-scheduled-deletion-design.md.
"""

import json
import os
import tempfile
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.exc import IntegrityError

from models.auth import AuditLog, Institution, User, UserStatus
from models.document import Document
from models.exam import Exam
from models.pending_vector_deletion import PendingVectorDeletion
from models.question_generation_job import QuestionGenerationJob
from models.question_review import QuestionReview
from models.question_version import QuestionVersion
from services.question_version_service import create_question
from services import zitadel_user_service
from services.audit_service import AuditService
from services.gdpr_deletion_service import delete_user_and_gdpr_data
from services.vector_service_factory import VectorServicePlaceholder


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


def _make_user(db, institution: Institution, email: str) -> User:
    user = User(
        email=email,
        password_hash="dummy",  # pragma: allowlist secret
        first_name="Test",
        last_name="User",
        institution_id=institution.id,
        status=UserStatus.ACTIVE.value,
        zitadel_sub=f"sub-{email}",
    )
    db.add(user)
    db.flush()
    return user


@pytest.fixture(autouse=True)
def _zitadel_delete_mocked():
    """Zitadel-Löschung mocken: Konten der Tests haben eine ``zitadel_sub``."""
    with patch("services.gdpr_deletion_service.delete_zitadel_user", return_value=True):
        yield


def test_deleting_user_anonymizes_audit_log_instead_of_deleting_it(test_db):
    """Regressionstest für den ORM/DB-Kaskaden-Konflikt: `User.audit_logs`
    trug `cascade="all, delete-orphan"`, während die DB-FK
    `ondelete="SET NULL"` ist. Ohne den Fix löscht `db.delete(user)` die
    AuditLog-Zeile, statt sie zu anonymisieren (user_id -> NULL)."""
    institution = _make_institution(test_db, "gdpr-del-svc-audit")
    user = _make_user(test_db, institution, "audit@gdpr-del-svc-audit.ch")

    log = AuditLog(user_id=user.id, action="login", status="success")
    test_db.add(log)
    test_db.commit()
    log_id = log.id

    test_db.delete(user)
    test_db.commit()

    persisted = test_db.get(AuditLog, log_id)
    assert persisted is not None
    assert persisted.user_id is None


def test_delete_user_and_gdpr_data_hard_deletes_document(test_db):
    institution = _make_institution(test_db, "gdpr-del-svc-doc")
    user = _make_user(test_db, institution, "doc@gdpr-del-svc-doc.ch")

    document = Document(
        filename="a.pdf",
        original_filename="a.pdf",
        file_path="/tmp/a.pdf",
        file_size=123,
        mime_type="application/pdf",
        user_id=user.id,
    )
    test_db.add(document)
    test_db.commit()
    document_id = document.id
    user_id = user.id

    delete_user_and_gdpr_data(test_db, user, action="account_deleted_immediately")

    assert test_db.get(Document, document_id) is None
    assert test_db.get(User, user_id) is None


def test_delete_user_and_gdpr_data_removes_local_document_file(test_db):
    """Die FK-Cascade löscht nur die `documents`-Zeile, nicht die
    zugehörige Datei auf der Disk — ohne expliziten Storage-Cleanup blieben
    hochgeladene Dokumente nach einer Art.-17-Löschung dauerhaft liegen."""
    institution = _make_institution(test_db, "gdpr-del-svc-file")
    user = _make_user(test_db, institution, "file@gdpr-del-svc-file.ch")

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp_file:
        tmp_file.write(b"dummy pdf content")
        file_path = tmp_file.name

    document = Document(
        filename="a.pdf",
        original_filename="a.pdf",
        file_path=file_path,
        file_size=123,
        mime_type="application/pdf",
        user_id=user.id,
    )
    test_db.add(document)
    test_db.commit()

    assert os.path.exists(file_path)

    try:
        delete_user_and_gdpr_data(test_db, user, action="account_deleted_immediately")
        assert not os.path.exists(file_path)
    finally:
        if os.path.exists(file_path):
            os.remove(file_path)


def test_delete_user_and_gdpr_data_keeps_file_when_commit_fails(test_db):
    """Reorder-Regressionstest (Runde-3-Review-Fund): schlägt `db.commit()`
    fehl (z. B. IntegrityError durch eine noch nicht abgedeckte FK-Policy),
    muss die Storage-Datei erhalten bleiben — sonst ein Konto mit totem
    Datei-Link trotz zurückgerolltem User/Document. Deckt gleichzeitig ab,
    dass der bare `raise` im `except`-Block den ORIGINALEN Exception-Typ
    (hier IntegrityError) weiterreicht, nicht RuntimeError."""
    institution = _make_institution(test_db, "gdpr-del-svc-commit-fail")
    user = _make_user(test_db, institution, "commitfail@gdpr-del-svc-commit-fail.ch")

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp_file:
        tmp_file.write(b"dummy pdf content")
        file_path = tmp_file.name

    document = Document(
        filename="a.pdf",
        original_filename="a.pdf",
        file_path=file_path,
        file_size=123,
        mime_type="application/pdf",
        user_id=user.id,
    )
    test_db.add(document)
    test_db.commit()
    user_id = user.id

    try:
        with patch.object(
            test_db,
            "commit",
            side_effect=IntegrityError("DELETE FROM users ...", {}, Exception()),
        ):
            with pytest.raises(IntegrityError):
                delete_user_and_gdpr_data(
                    test_db, user, action="account_deleted_immediately"
                )

        assert os.path.exists(file_path)
        assert test_db.get(User, user_id) is not None
    finally:
        if os.path.exists(file_path):
            os.remove(file_path)


def test_delete_user_and_gdpr_data_continues_when_storage_delete_fails(test_db):
    """Ein fehlschlagender Storage-Delete (Datei bereits weg, S3 kurz nicht
    erreichbar, ...) darf die eigentliche DSGVO-Löschung nicht blockieren —
    best effort, analog `DocumentService.delete_document`."""
    institution = _make_institution(test_db, "gdpr-del-svc-file-fail")
    user = _make_user(test_db, institution, "filefail@gdpr-del-svc-file-fail.ch")

    document = Document(
        filename="a.pdf",
        original_filename="a.pdf",
        file_path="/nonexistent/path/does-not-exist.pdf",
        file_size=123,
        mime_type="application/pdf",
        user_id=user.id,
    )
    test_db.add(document)
    test_db.commit()
    user_id = user.id

    with (
        patch(
            "services.gdpr_deletion_service.os.remove",
            side_effect=OSError("permission denied"),
        ),
        patch("services.gdpr_deletion_service.os.path.exists", return_value=True),
    ):
        delete_user_and_gdpr_data(test_db, user, action="account_deleted_immediately")

    assert test_db.get(User, user_id) is None


def test_delete_user_and_gdpr_data_hard_deletes_question_generation_job(test_db):
    """Regressionstest für das FK-Drift-Fixup dieser PR
    (`2026_08_30_tf745_fk_ondelete_cascade.py`): das Model deklarierte
    `ondelete="CASCADE"` bereits vorher, aber die ursprüngliche Migration
    hatte es nie auf die echte DB angewandt."""
    institution = _make_institution(test_db, "gdpr-del-svc-qgj")
    user = _make_user(test_db, institution, "qgj@gdpr-del-svc-qgj.ch")

    job = QuestionGenerationJob(
        task_id="task-gdpr-del-svc-qgj",
        user_id=user.id,
        topic="Test",
        question_count=5,
    )
    test_db.add(job)
    test_db.commit()
    job_id = job.id
    user_id = user.id

    delete_user_and_gdpr_data(test_db, user, action="account_deleted_immediately")

    assert test_db.get(QuestionGenerationJob, job_id) is None
    assert test_db.get(User, user_id) is None


def test_delete_user_and_gdpr_data_hard_deletes_git_import_job(test_db):
    """EXAMCRAFT-278: Repo-URL und Pfade eines Git-Imports verschwinden mit dem Konto."""
    from models.git_import_job import GitImportJob

    institution = _make_institution(test_db, "gdpr-del-svc-git")
    user = _make_user(test_db, institution, "git@gdpr-del-svc-git.ch")
    job = GitImportJob(
        user_id=user.id,
        repo_url="https://github.com/o/r",
        selected_paths=["docs/a.md"],
        results=[{"path": "docs/a.md", "status": "imported", "document_id": 1}],
    )
    test_db.add(job)
    test_db.commit()
    job_id = job.id

    delete_user_and_gdpr_data(test_db, user, action="account_deleted_immediately")

    assert test_db.get(GitImportJob, job_id) is None


def test_delete_user_and_gdpr_data_anonymizes_exam(test_db):
    institution = _make_institution(test_db, "gdpr-del-svc-exam")
    user = _make_user(test_db, institution, "exam@gdpr-del-svc-exam.ch")

    exam = Exam(title="Testprüfung", institution_id=institution.id, created_by=user.id)
    test_db.add(exam)
    test_db.commit()
    exam_id = exam.id

    delete_user_and_gdpr_data(test_db, user, action="account_deleted_immediately")

    persisted = test_db.get(Exam, exam_id)
    assert persisted is not None
    assert persisted.created_by is None


def test_delete_user_and_gdpr_data_anonymizes_question_review(test_db):
    institution = _make_institution(test_db, "gdpr-del-svc-qr")
    user = _make_user(test_db, institution, "qr@gdpr-del-svc-qr.ch")

    question = create_question(
        test_db,
        content={
            "question_text": "Was ist 1+1?",
            "question_type": "single_choice",
            "difficulty": "easy",
            "topic": "Mathe",
        },
        review_status="approved",
        institution_id=institution.id,
        created_by=user.id,
        reviewed_by=user.id,
    )
    test_db.add(question)
    test_db.commit()
    question_id = question.id
    version_id = question.versions[0].id
    assert question.versions[0].created_by == user.id
    assert question.versions[0].reviewed_by == user.id

    delete_user_and_gdpr_data(test_db, user, action="account_deleted_immediately")

    test_db.expire_all()
    persisted = test_db.get(QuestionReview, question_id)
    assert persisted is not None
    assert persisted.created_by is None
    assert persisted.reviewed_by is None
    version = test_db.get(QuestionVersion, version_id)
    assert version is not None
    assert version.created_by is None
    assert version.reviewed_by is None


def test_delete_user_keeps_generated_question_and_clears_job_link(test_db):
    """TF-964: question_reviews.generation_job_id points to the user's
    generation job. Deleting the user removes the job (CASCADE); the
    question stays, anonymized, and its job link is cleared (SET NULL)
    instead of blocking the deletion or taking the question along."""
    institution = _make_institution(test_db, "gdpr-del-svc-link")
    user = _make_user(test_db, institution, "link@gdpr-del-svc-link.ch")

    job = QuestionGenerationJob(
        task_id="task-gdpr-del-svc-link", user_id=user.id, status="SUCCESS"
    )
    test_db.add(job)
    test_db.flush()
    question = create_question(
        test_db,
        content={
            "question_text": "Was ist 1+1?",
            "question_type": "single_choice",
            "difficulty": "easy",
            "topic": "Mathe",
        },
        institution_id=institution.id,
        created_by=user.id,
        generation_job_id=job.id,
    )
    test_db.add(question)
    test_db.commit()
    job_id, question_id = job.id, question.id

    delete_user_and_gdpr_data(test_db, user, action="account_deleted_immediately")
    test_db.expire_all()

    assert test_db.get(QuestionGenerationJob, job_id) is None
    persisted = test_db.get(QuestionReview, question_id)
    assert persisted is not None
    assert persisted.created_by is None
    assert persisted.generation_job_id is None


def test_delete_user_and_gdpr_data_writes_audit_entry_with_given_action(test_db):
    institution = _make_institution(test_db, "gdpr-del-svc-action")
    user = _make_user(test_db, institution, "action@gdpr-del-svc-action.ch")
    user_id = user.id

    result = delete_user_and_gdpr_data(
        test_db, user, action="account_deleted_scheduled"
    )

    assert result == {
        "user_id": user_id,
        "email": "action@gdpr-del-svc-action.ch",
        "zitadel": "deleted",
        "vectors": "none",
        "prompt_vectors": "none",
    }

    logs = (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "account_deleted_scheduled")
        .all()
    )
    assert len(logs) == 1
    # Der Log-Eintrag wird von DEMSELBEN commit() anonymisiert, der auch den
    # User löscht — konsistent mit allen anderen historischen Logs des Accounts.
    assert logs[0].user_id is None
    assert logs[0].additional_data is not None
    assert "action@gdpr-del-svc-action.ch" in logs[0].additional_data


def test_delete_user_and_gdpr_data_aborts_when_audit_log_write_fails(test_db):
    """Fail-closed-Vertrag: wenn `AuditService.log_action` `None` liefert
    (fehlgeschlagener Audit-Insert), muss die Löschung abgebrochen werden,
    statt unaudited durchzulaufen — analog zu
    `AuditService.log_superuser_bypass`/`log_admin_cross_owner`."""
    institution = _make_institution(test_db, "gdpr-del-svc-audit-fail")
    user = _make_user(test_db, institution, "auditfail@gdpr-del-svc-audit-fail.ch")
    user_id = user.id

    with patch(
        "services.gdpr_deletion_service.AuditService.log_action",
        return_value=None,
    ):
        with pytest.raises(RuntimeError):
            delete_user_and_gdpr_data(
                test_db, user, action="account_deleted_immediately"
            )

    assert test_db.get(User, user_id) is not None


def test_delete_user_deletes_zitadel_user_before_local_delete(test_db):
    institution = _make_institution(test_db, "gdpr-del-svc-zit-ok")
    user = _make_user(test_db, institution, "ok@gdpr-del-svc-zit-ok.ch")
    user.zitadel_sub = "sub-zit-ok"
    user_id = user.id

    with patch(
        "services.gdpr_deletion_service.delete_zitadel_user", return_value=True
    ) as zitadel:
        result = delete_user_and_gdpr_data(
            test_db, user, action="account_deleted_immediately"
        )

    zitadel.assert_called_once_with("sub-zit-ok")
    assert result["zitadel"] == "deleted"
    assert test_db.get(User, user_id) is None


def test_delete_user_treats_absent_zitadel_user_as_success(test_db):
    institution = _make_institution(test_db, "gdpr-del-svc-zit-gone")
    user = _make_user(test_db, institution, "gone@gdpr-del-svc-zit-gone.ch")
    user.zitadel_sub = "sub-zit-gone"
    user_id = user.id

    with patch(
        "services.gdpr_deletion_service.delete_zitadel_user", return_value=False
    ):
        result = delete_user_and_gdpr_data(
            test_db, user, action="account_deleted_immediately"
        )

    assert result["zitadel"] == "already_absent"
    assert test_db.get(User, user_id) is None


def test_delete_user_aborts_without_zitadel_sub(test_db):
    institution = _make_institution(test_db, "gdpr-del-svc-zit-nosub")
    user = _make_user(test_db, institution, "nosub@gdpr-del-svc-zit-nosub.ch")
    user.zitadel_sub = None
    user_id = user.id

    with patch("services.gdpr_deletion_service.delete_zitadel_user") as zitadel:
        with pytest.raises(zitadel_user_service.ZitadelMissingSubError):
            delete_user_and_gdpr_data(
                test_db, user, action="account_deleted_immediately"
            )

    zitadel.assert_not_called()
    assert test_db.get(User, user_id) is not None
    assert (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "account_deleted_immediately")
        .count()
        == 0
    )


@pytest.mark.parametrize("error_cls", ["ZitadelError", "ZitadelTransientError"])
def test_zitadel_failure_prevents_local_deletion(test_db, error_cls):
    institution = _make_institution(test_db, f"gdpr-del-svc-zit-{error_cls.lower()}")
    user = _make_user(
        test_db, institution, f"x@gdpr-del-svc-zit-{error_cls.lower()}.ch"
    )
    user.zitadel_sub = "sub-zit-fail"
    user_id = user.id

    with patch(
        "services.gdpr_deletion_service.delete_zitadel_user",
        side_effect=getattr(zitadel_user_service, error_cls)("boom"),
    ):
        with pytest.raises(getattr(zitadel_user_service, error_cls)):
            delete_user_and_gdpr_data(
                test_db, user, action="account_deleted_immediately"
            )

    assert test_db.get(User, user_id) is not None
    assert (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "account_deleted_immediately")
        .count()
        == 0
    )


def test_local_failure_after_zitadel_delete_marks_user_for_sweep(test_db):
    """Zitadel gelöscht, lokal gescheitert: User wird für den Sweep fällig."""
    institution = _make_institution(test_db, "gdpr-del-svc-zit-partial")
    user = _make_user(test_db, institution, "p@gdpr-del-svc-zit-partial.ch")
    user.zitadel_sub = "sub-partial"
    test_db.commit()
    user_id = user.id

    with (
        patch("services.gdpr_deletion_service.delete_zitadel_user", return_value=True),
        patch.object(
            test_db, "delete", side_effect=IntegrityError("x", {}, Exception())
        ),
    ):
        with pytest.raises(IntegrityError):
            delete_user_and_gdpr_data(
                test_db, user, action="account_deleted_immediately"
            )

    refreshed = test_db.get(User, user_id)
    assert refreshed is not None
    assert refreshed.deletion_requested_at is not None
    assert refreshed.scheduled_deletion_date is not None


def test_second_run_after_partial_failure_reports_already_absent(test_db):
    institution = _make_institution(test_db, "gdpr-del-svc-zit-retry")
    user = _make_user(test_db, institution, "r@gdpr-del-svc-zit-retry.ch")
    user.zitadel_sub = "sub-retry"
    user_id = user.id

    with patch(
        "services.gdpr_deletion_service.delete_zitadel_user", return_value=False
    ):
        result = delete_user_and_gdpr_data(
            test_db, user, action="account_deleted_scheduled"
        )

    assert result["zitadel"] == "already_absent"
    assert test_db.get(User, user_id) is None


def test_immediate_deletion_marks_user_due_before_zitadel_call(test_db):
    """Auch wenn Zitadel-Antwort/Prozess verloren geht: User ist für den Sweep fällig."""
    institution = _make_institution(test_db, "gdpr-del-svc-zit-premark")
    user = _make_user(test_db, institution, "m@gdpr-del-svc-zit-premark.ch")
    user.zitadel_sub = "sub-premark"
    test_db.commit()
    user_id = user.id

    with patch(
        "services.gdpr_deletion_service.delete_zitadel_user",
        side_effect=zitadel_user_service.ZitadelTransientError("timeout"),
    ):
        with pytest.raises(zitadel_user_service.ZitadelTransientError):
            delete_user_and_gdpr_data(
                test_db, user, action="account_deleted_immediately"
            )

    refreshed = test_db.get(User, user_id)
    assert refreshed.deletion_requested_at is not None
    assert refreshed.scheduled_deletion_date is not None


def test_existing_deletion_request_timestamps_are_not_overwritten(test_db):
    from datetime import datetime, timedelta, timezone

    institution = _make_institution(test_db, "gdpr-del-svc-zit-keepts")
    user = _make_user(test_db, institution, "k@gdpr-del-svc-zit-keepts.ch")
    user.zitadel_sub = "sub-keepts"
    requested = datetime.now(timezone.utc) - timedelta(days=31)
    user.deletion_requested_at = requested
    user.scheduled_deletion_date = requested + timedelta(days=30)
    test_db.commit()
    user_id = user.id

    with patch(
        "services.gdpr_deletion_service.delete_zitadel_user",
        side_effect=zitadel_user_service.ZitadelError("403"),
    ):
        with pytest.raises(zitadel_user_service.ZitadelError):
            delete_user_and_gdpr_data(test_db, user, action="account_deleted_scheduled")

    refreshed = test_db.get(User, user_id)
    assert refreshed.deletion_requested_at == requested


def _make_document(db, user, name: str) -> Document:
    document = Document(
        filename=name,
        original_filename=name,
        file_path=f"/tmp/{name}",
        file_size=1,
        mime_type="application/pdf",
        user_id=user.id,
    )
    db.add(document)
    db.commit()
    return document


@pytest.fixture(autouse=True)
def _no_real_vector_service():
    """Nie ein echtes Qdrant erreichen (Premium-Venv)."""
    with patch("services.gdpr_deletion_service.get_vector_service") as m:
        m.return_value = MagicMock(delete_documents_chunks=AsyncMock(return_value=0))
        yield m


def _service(**kw) -> MagicMock:
    return MagicMock(delete_documents_chunks=AsyncMock(**kw))


def test_delete_user_removes_qdrant_chunks_in_one_call(
    test_db, _no_real_vector_service
):
    institution = _make_institution(test_db, "gdpr-del-svc-vec")
    user = _make_user(test_db, institution, "vec@gdpr-del-svc-vec.ch")
    ids = [_make_document(test_db, user, f"v{i}.pdf").id for i in range(3)]
    svc = _service(return_value=3)
    _no_real_vector_service.return_value = svc

    delete_user_and_gdpr_data(test_db, user, action="account_deleted_immediately")

    svc.delete_documents_chunks.assert_awaited_once()
    call = svc.delete_documents_chunks.await_args
    assert sorted(call.args[0]) == sorted(ids)
    assert call.kwargs == {"raise_on_error": True}


def test_qdrant_failure_is_logged_with_document_ids_and_user_survives_deletion(
    test_db, _no_real_vector_service
):
    institution = _make_institution(test_db, "gdpr-del-svc-vecfail")
    user = _make_user(test_db, institution, "vf@gdpr-del-svc-vecfail.ch")
    ids = [_make_document(test_db, user, f"vf{i}.pdf").id for i in range(3)]
    user_id = user.id
    _no_real_vector_service.return_value = _service(side_effect=RuntimeError("down"))

    with patch("services.gdpr_deletion_service.logger") as log:
        result = delete_user_and_gdpr_data(
            test_db, user, action="account_deleted_immediately"
        )

    assert result["user_id"] == user_id
    assert test_db.get(User, user_id) is None
    assert log.error.called
    assert sorted(log.error.call_args.args[1]) == sorted(ids)
    # EXAMCRAFT-298: Vormerkung bleibt für den Retry-Job, Status im Ergebnis
    assert result["vectors"] == "pending"
    pending = {
        r.document_id
        for r in test_db.query(PendingVectorDeletion).filter(
            PendingVectorDeletion.document_id.in_(ids)
        )
    }
    assert pending == set(ids)
    audit = (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "gdpr_vector_cleanup_pending")
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert audit is not None
    assert audit.user_id is None
    assert sorted(json.loads(audit.additional_data)["document_ids"]) == sorted(ids)


def test_mock_vector_service_logs_error(test_db, _no_real_vector_service, monkeypatch):
    monkeypatch.setenv("DEPLOYMENT_MODE", "full")
    institution = _make_institution(test_db, "gdpr-del-svc-vecmock")
    user = _make_user(test_db, institution, "mk@gdpr-del-svc-vecmock.ch")
    _make_document(test_db, user, "mk.pdf")
    svc = _service(return_value=0)
    svc.is_mock = True
    _no_real_vector_service.return_value = svc

    with patch("services.gdpr_deletion_service.logger") as log:
        delete_user_and_gdpr_data(test_db, user, action="account_deleted_immediately")

    assert log.error.called


def test_vector_service_unavailable_still_deletes_user(
    test_db, _no_real_vector_service
):
    institution = _make_institution(test_db, "gdpr-del-svc-vecna")
    user = _make_user(test_db, institution, "na@gdpr-del-svc-vecna.ch")
    _make_document(test_db, user, "na.pdf")
    user_id = user.id
    _no_real_vector_service.side_effect = RuntimeError("no qdrant")

    with patch("services.gdpr_deletion_service.logger") as log:
        delete_user_and_gdpr_data(test_db, user, action="account_deleted_immediately")

    assert test_db.get(User, user_id) is None
    assert log.error.called


def test_user_without_documents_does_not_touch_vector_service(
    test_db, _no_real_vector_service
):
    institution = _make_institution(test_db, "gdpr-del-svc-vecnodoc")
    user = _make_user(test_db, institution, "nd@gdpr-del-svc-vecnodoc.ch")
    test_db.commit()

    delete_user_and_gdpr_data(test_db, user, action="account_deleted_immediately")

    _no_real_vector_service.assert_not_called()


def test_placeholder_service_is_skipped_silently(
    test_db, _no_real_vector_service, monkeypatch
):
    monkeypatch.setenv("DEPLOYMENT_MODE", "core")
    institution = _make_institution(test_db, "gdpr-del-svc-vecph")
    user = _make_user(test_db, institution, "ph@gdpr-del-svc-vecph.ch")
    _make_document(test_db, user, "ph1.pdf")
    user_id = user.id
    _no_real_vector_service.return_value = VectorServicePlaceholder()

    with patch("services.gdpr_deletion_service.logger") as log:
        delete_user_and_gdpr_data(test_db, user, action="account_deleted_immediately")

    assert test_db.get(User, user_id) is None
    assert not log.error.called


def test_qdrant_chunks_are_kept_when_commit_fails(test_db, _no_real_vector_service):
    institution = _make_institution(test_db, "gdpr-del-svc-veccommit")
    user = _make_user(test_db, institution, "vc@gdpr-del-svc-veccommit.ch")
    _make_document(test_db, user, "vc.pdf")
    svc = _service(return_value=1)
    _no_real_vector_service.return_value = svc

    with patch.object(test_db, "commit", side_effect=IntegrityError("x", {}, None)):
        with pytest.raises(IntegrityError):
            delete_user_and_gdpr_data(
                test_db, user, action="account_deleted_immediately"
            )

    svc.delete_documents_chunks.assert_not_called()


def test_delete_user_removes_qdrant_chunks_inside_running_event_loop(
    test_db, _no_real_vector_service
):
    import asyncio

    institution = _make_institution(test_db, "gdpr-del-svc-vecloop")
    user = _make_user(test_db, institution, "vl@gdpr-del-svc-vecloop.ch")
    doc_id = _make_document(test_db, user, "vl.pdf").id
    svc = _service(return_value=1)
    _no_real_vector_service.return_value = svc

    async def run():
        delete_user_and_gdpr_data(test_db, user, action="account_deleted_immediately")

    asyncio.run(run())

    svc.delete_documents_chunks.assert_awaited_once_with([doc_id], raise_on_error=True)


def _pending_ids(db, ids):
    return {
        r.document_id
        for r in db.query(PendingVectorDeletion).filter(
            PendingVectorDeletion.document_id.in_(ids)
        )
    }


def test_successful_qdrant_deletion_leaves_no_pending_rows(
    test_db, _no_real_vector_service
):
    institution = _make_institution(test_db, "gdpr-del-svc-vecok")
    user = _make_user(test_db, institution, "ok@gdpr-del-svc-vecok.ch")
    ids = [_make_document(test_db, user, f"ok{i}.pdf").id for i in range(2)]
    _no_real_vector_service.return_value = _service(return_value=2)

    result = delete_user_and_gdpr_data(
        test_db, user, action="account_deleted_immediately"
    )

    assert result["vectors"] == "deleted"
    assert _pending_ids(test_db, ids) == set()
    audit = (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "gdpr_vector_cleanup_completed")
        .order_by(AuditLog.id.desc())
        .first()
    )
    assert audit is not None and audit.user_id is None
    assert sorted(json.loads(audit.additional_data)["document_ids"]) == sorted(ids)


def test_placeholder_service_leaves_no_pending_rows(
    test_db, _no_real_vector_service, monkeypatch
):
    monkeypatch.setenv("DEPLOYMENT_MODE", "core")
    institution = _make_institution(test_db, "gdpr-del-svc-vecphrows")
    user = _make_user(test_db, institution, "pr@gdpr-del-svc-vecphrows.ch")
    ids = [_make_document(test_db, user, "pr.pdf").id]
    _no_real_vector_service.return_value = VectorServicePlaceholder()

    result = delete_user_and_gdpr_data(
        test_db, user, action="account_deleted_immediately"
    )

    assert result["vectors"] == "skipped"
    assert _pending_ids(test_db, ids) == set()


def test_mock_vector_service_keeps_pending_rows(
    test_db, _no_real_vector_service, monkeypatch
):
    monkeypatch.setenv("DEPLOYMENT_MODE", "full")
    institution = _make_institution(test_db, "gdpr-del-svc-vecmockrows")
    user = _make_user(test_db, institution, "mr@gdpr-del-svc-vecmockrows.ch")
    ids = [_make_document(test_db, user, "mr.pdf").id]
    svc = _service(return_value=0)
    svc.is_mock = True
    _no_real_vector_service.return_value = svc

    result = delete_user_and_gdpr_data(
        test_db, user, action="account_deleted_immediately"
    )

    assert result["vectors"] == "pending"
    assert _pending_ids(test_db, ids) == set(ids)
    svc.delete_documents_chunks.assert_not_called()


def test_no_pending_rows_when_commit_fails(test_db, _no_real_vector_service):
    institution = _make_institution(test_db, "gdpr-del-svc-vecrollback")
    user = _make_user(test_db, institution, "rb@gdpr-del-svc-vecrollback.ch")
    ids = [_make_document(test_db, user, "rb.pdf").id]

    with patch.object(test_db, "commit", side_effect=IntegrityError("x", {}, None)):
        with pytest.raises(IntegrityError):
            delete_user_and_gdpr_data(
                test_db, user, action="account_deleted_immediately"
            )

    assert _pending_ids(test_db, ids) == set()


def test_user_without_documents_reports_no_vectors(test_db):
    institution = _make_institution(test_db, "gdpr-del-svc-vecnone")
    user = _make_user(test_db, institution, "nn@gdpr-del-svc-vecnone.ch")
    test_db.commit()

    result = delete_user_and_gdpr_data(
        test_db, user, action="account_deleted_immediately"
    )

    assert result["vectors"] == "none"


def test_foreign_not_implemented_error_keeps_pending_rows(
    test_db, _no_real_vector_service
):
    """Ein NotImplementedError aus einem echten Dienst ist KEIN Platzhalter."""
    institution = _make_institution(test_db, "gdpr-del-svc-vecnie")
    user = _make_user(test_db, institution, "ni@gdpr-del-svc-vecnie.ch")
    ids = [_make_document(test_db, user, "ni.pdf").id]
    _no_real_vector_service.return_value = _service(side_effect=NotImplementedError)

    result = delete_user_and_gdpr_data(
        test_db, user, action="account_deleted_immediately"
    )

    assert result["vectors"] == "pending"
    assert _pending_ids(test_db, ids) == set(ids)


def test_existing_pending_row_does_not_break_deletion(test_db, _no_real_vector_service):
    institution = _make_institution(test_db, "gdpr-del-svc-vecdup")
    user = _make_user(test_db, institution, "dp@gdpr-del-svc-vecdup.ch")
    doc_id = _make_document(test_db, user, "dp.pdf").id
    test_db.add(PendingVectorDeletion(document_id=doc_id))
    test_db.commit()
    _no_real_vector_service.return_value = _service(side_effect=RuntimeError("down"))

    delete_user_and_gdpr_data(test_db, user, action="account_deleted_immediately")

    assert (
        test_db.query(PendingVectorDeletion).filter_by(document_id=doc_id).count() == 1
    )


def test_placeholder_in_full_mode_keeps_pending_rows(
    test_db, _no_real_vector_service, monkeypatch
):
    """Full-Betrieb mit Platzhalter (z. B. Premium-Import fehlgeschlagen):
    Vormerkung bleibt, sonst blieben die Chunks still liegen."""
    monkeypatch.setenv("DEPLOYMENT_MODE", "full")
    institution = _make_institution(test_db, "gdpr-del-svc-vecphfull")
    user = _make_user(test_db, institution, "pf@gdpr-del-svc-vecphfull.ch")
    ids = [_make_document(test_db, user, "pf.pdf").id]
    _no_real_vector_service.return_value = VectorServicePlaceholder()

    result = delete_user_and_gdpr_data(
        test_db, user, action="account_deleted_immediately"
    )

    assert result["vectors"] == "pending"
    assert _pending_ids(test_db, ids) == set(ids)


def test_mock_vector_service_in_core_mode_is_skipped(
    test_db, _no_real_vector_service, monkeypatch
):
    monkeypatch.setenv("DEPLOYMENT_MODE", "core")
    institution = _make_institution(test_db, "gdpr-del-svc-vecmockcore")
    user = _make_user(test_db, institution, "mc@gdpr-del-svc-vecmockcore.ch")
    ids = [_make_document(test_db, user, "mc.pdf").id]
    svc = _service(return_value=0)
    svc.is_mock = True
    _no_real_vector_service.return_value = svc

    result = delete_user_and_gdpr_data(
        test_db, user, action="account_deleted_immediately"
    )

    assert result["vectors"] == "skipped"
    assert _pending_ids(test_db, ids) == set()


def test_first_failed_attempt_is_recorded_on_pending_row(
    test_db, _no_real_vector_service
):
    institution = _make_institution(test_db, "gdpr-del-svc-vecatt")
    user = _make_user(test_db, institution, "at@gdpr-del-svc-vecatt.ch")
    doc_id = _make_document(test_db, user, "at.pdf").id
    _no_real_vector_service.return_value = _service(side_effect=RuntimeError("down"))

    delete_user_and_gdpr_data(test_db, user, action="account_deleted_immediately")

    test_db.expire_all()
    row = test_db.query(PendingVectorDeletion).filter_by(document_id=doc_id).one()
    assert row.attempts == 1
    assert "RuntimeError: down" in row.last_error
    assert row.last_attempt_at is not None


def test_failed_immediate_retry_increments_existing_attempts(
    test_db, _no_real_vector_service
):
    institution = _make_institution(test_db, "gdpr-del-svc-vecinc")
    user = _make_user(test_db, institution, "ic@gdpr-del-svc-vecinc.ch")
    doc_id = _make_document(test_db, user, "ic.pdf").id
    test_db.add(PendingVectorDeletion(document_id=doc_id, attempts=4))
    test_db.commit()
    _no_real_vector_service.return_value = _service(side_effect=RuntimeError("down"))

    delete_user_and_gdpr_data(test_db, user, action="account_deleted_immediately")

    test_db.expire_all()
    row = test_db.query(PendingVectorDeletion).filter_by(document_id=doc_id).one()
    assert row.attempts == 5


def test_completed_audit_failure_keeps_pending_row(test_db, _no_real_vector_service):
    """Schlägt der Nachweis fehl, bleibt die Vormerkung (Retry schreibt nach)."""
    institution = _make_institution(test_db, "gdpr-del-svc-vecaudfail")
    user = _make_user(test_db, institution, "af@gdpr-del-svc-vecaudfail.ch")
    ids = [_make_document(test_db, user, "af.pdf").id]
    _no_real_vector_service.return_value = _service(return_value=1)
    real = AuditService.log_action

    def fake(*args, **kwargs):
        if kwargs.get("action") == "gdpr_vector_cleanup_completed":
            return None
        return real(*args, **kwargs)

    with patch.object(AuditService, "log_action", side_effect=fake):
        delete_user_and_gdpr_data(test_db, user, action="account_deleted_immediately")

    assert _pending_ids(test_db, ids) == set(ids)


def test_pending_audit_failure_is_logged_critical(test_db, _no_real_vector_service):
    institution = _make_institution(test_db, "gdpr-del-svc-vecpaudfail")
    user = _make_user(test_db, institution, "pa@gdpr-del-svc-vecpaudfail.ch")
    ids = [_make_document(test_db, user, "pa.pdf").id]
    _no_real_vector_service.return_value = _service(side_effect=RuntimeError("down"))
    real = AuditService.log_action

    def fake(*args, **kwargs):
        if kwargs.get("action") == "gdpr_vector_cleanup_pending":
            return None
        return real(*args, **kwargs)

    with (
        patch.object(AuditService, "log_action", side_effect=fake),
        patch("services.gdpr_deletion_service.logger") as log,
    ):
        delete_user_and_gdpr_data(test_db, user, action="account_deleted_immediately")

    assert log.critical.called
    assert _pending_ids(test_db, ids) == set(ids)
