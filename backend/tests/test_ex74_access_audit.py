"""Access audit of sensitive endpoints (EXAMCRAFT-74)."""

import asyncio
import json
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from celery.schedules import crontab
from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from api import documents, exams, grade_export, rag_exams
from celery_app import celery_app
from errors import api_error
from models.auth import AuditLog, Institution, Role, User
from models.document import Document, DocumentStatus, DocumentVisibility
from models.exam import Exam, ExamQuestion
from models.student import Student
from models.submission import Submission
from services import access_audit
from services.access_audit import audited_access, current_access
from services.audit_service import AuditService, category_for_action
from services.compliance_content import get_compliance_content
from tasks import maintenance_tasks
from tests.search_text_log_guard import logged_search_text
from tests.test_exam_api import make_question

SECRET = "geheimer-suchtext"
TITLE = "geheimer-titel"
FILENAME = "geheimer-dateiname.pdf"


def _request() -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/x",
            "query_string": b"",
            "headers": [(b"user-agent", b"ex74-agent")],
            "client": ("203.0.113.7", 1234),
        }
    )


@pytest.fixture
def data(test_db):
    def institution():
        slug = f"ex74-{uuid.uuid4().hex[:8]}"
        row = Institution(name=slug, slug=slug, subscription_tier="professional")
        test_db.add(row)
        test_db.flush()
        return row

    def user(inst, **attrs):
        suffix = uuid.uuid4().hex[:8]
        row = User(
            email=f"ex74-{suffix}@example.com",
            first_name="F",
            last_name="L",
            institution_id=inst.id,
            status="active",
            **attrs,
        )
        test_db.add(row)
        test_db.flush()
        return row

    def document(owner, visibility):
        row = Document(
            filename=f"ex74-{uuid.uuid4().hex[:8]}.pdf",
            original_filename=FILENAME,
            display_name=TITLE,
            file_path=f"/tmp/ex74-{uuid.uuid4().hex}.pdf",
            file_size=10,
            mime_type="application/pdf",
            status=DocumentStatus.PROCESSED,
            institution_id=owner.institution_id,
            user_id=owner.id,
            visibility=visibility,
        )
        test_db.add(row)
        test_db.flush()
        return row.id

    home, other = institution(), institution()
    owner, foreigner = user(home), user(other)
    read_all = user(home)
    read_all.roles.append(
        Role(
            name=f"ex74-{uuid.uuid4().hex[:8]}",
            display_name="Read all",
            permissions=["documents:read_all"],
            is_active=True,
        )
    )
    result = SimpleNamespace(
        home=home,
        owner=owner,
        read_all=read_all,
        superuser=user(home, is_superuser=True),
        private=document(owner, DocumentVisibility.PRIVATE),
        shared=document(owner, DocumentVisibility.INSTITUTION),
        foreign=document(foreigner, DocumentVisibility.PRIVATE),
        foreign_too=document(foreigner, DocumentVisibility.PRIVATE),
        foreigner=foreigner,
    )
    test_db.commit()
    return result


def _row(db, user, action="api_access") -> AuditLog:
    """The single audit row of ``user``."""
    db.expire_all()
    return db.query(AuditLog).filter_by(user_id=user.id, action=action).one()


def _payload(row) -> dict:
    return json.loads(row.additional_data)


def _get_document(db, user, document_id):
    return asyncio.run(
        documents.get_document(
            document_id=document_id, request=_request(), current_user=user, db=db
        )
    )


def _chunk(document_id):
    return SimpleNamespace(document_id=document_id, content="Inhalt")


def _retrieve(db, user, document_ids, chunks=(), error=None):
    context = SimpleNamespace(
        query=SECRET,
        retrieved_chunks=list(chunks),
        total_similarity_score=0.9,
        source_documents=[{"id": 1, "filename": FILENAME, "title": TITLE}],
        context_length=6,
    )
    service = SimpleNamespace(
        retrieve_context=AsyncMock(return_value=context, side_effect=error)
    )
    with patch.object(rag_exams.rag_service_module, "rag_service", service):
        return asyncio.run(
            rag_exams.retrieve_context(
                request=rag_exams.ContextRetrievalRequest(
                    query=SECRET, document_ids=document_ids
                ),
                http_request=_request(),
                current_user=user,
                db=db,
            )
        )


# --- Row contents ---


def test_document_detail_writes_one_row(test_db, data):
    response = _get_document(test_db, data.owner, data.private)

    assert response.id == data.private
    row = _row(test_db, data.owner)
    assert (row.status, row.resource_type, row.resource_id) == (
        "success",
        "document",
        str(data.private),
    )
    assert (row.ip_address, row.user_agent) == ("203.0.113.7", "ex74-agent")
    assert _payload(row) == {
        "endpoint": "GET /api/v1/documents/{document_id}",
        "institution_id": data.home.id,
        "document_ids": [data.private],
        "document_count": 1,
        "unscoped": False,
        "result_count": 1,
        "source_document_count": None,
        "foreign_institution_count": 0,
        "bypass_document_count": 0,
    }


def test_refused_document_is_recorded_with_its_foreign_institution(test_db, data):
    with pytest.raises(HTTPException) as exc:
        _get_document(test_db, data.owner, data.foreign)

    assert exc.value.status_code == 404
    row = _row(test_db, data.owner)
    payload = _payload(row)
    assert row.status == "failure"
    assert payload["http_status"] == 404
    assert payload["error_code"] == "documents_not_found"
    assert payload["foreign_institution_count"] == 1
    assert payload["result_count"] is None


def test_superuser_bypass_shows_in_the_row(test_db, data):
    _get_document(test_db, data.superuser, data.foreign)

    payload = _payload(_row(test_db, data.superuser))
    assert payload["bypass_document_count"] == 1
    assert payload["foreign_institution_count"] == 1


@pytest.mark.parametrize("document, bypassed", [("private", 1), ("shared", 0)])
def test_read_all_bypass_counts_only_what_needs_it(test_db, data, document, bypassed):
    _get_document(test_db, data.read_all, getattr(data, document))

    payload = _payload(_row(test_db, data.read_all))
    assert payload["bypass_document_count"] == bypassed
    assert payload["foreign_institution_count"] == 0


def test_retrieve_context_records_scope_and_hits_without_content(test_db, data):
    with patch.object(rag_exams, "logger") as log:
        _retrieve(
            test_db,
            data.owner,
            [data.private, data.shared],
            [_chunk(data.private), _chunk(data.private)],
        )

    row = _row(test_db, data.owner)
    payload = _payload(row)
    assert payload["endpoint"] == "POST /api/v1/rag/retrieve-context"
    assert payload["document_ids"] == [data.private, data.shared]
    assert payload["unscoped"] is False
    assert payload["result_count"] == 2
    assert payload["source_document_count"] == 1
    for secret in (SECRET, TITLE, FILENAME):
        assert secret not in row.additional_data
        assert secret not in str(log.mock_calls)
    assert f"query_length={len(SECRET)}" in str(log.info.mock_calls)


def test_server_error_is_recorded_without_its_message(test_db, data):
    with pytest.raises(HTTPException):
        _retrieve(test_db, data.owner, [data.private], error=RuntimeError(SECRET))

    row = _row(test_db, data.owner)
    assert row.status == "error"
    assert _payload(row)["error_code"] == "rag_context_retrieval_failed"
    assert row.error_message is None
    assert SECRET not in row.additional_data


def test_long_id_list_is_capped_but_counted(test_db, data):
    ids = [data.private] + list(range(10_000_000, 10_000_150))
    with pytest.raises(HTTPException):
        _retrieve(test_db, data.owner, ids)

    payload = _payload(_row(test_db, data.owner))
    assert len(payload["document_ids"]) == access_audit.MAX_LOGGED_DOCUMENT_IDS
    assert payload["document_count"] == 151


@pytest.mark.parametrize("padding", ["repeated", "unknown"])
def test_padding_does_not_hide_a_probed_document(test_db, data, padding):
    filler = (
        [data.shared] * 150
        if padding == "repeated"
        else list(range(10_000_000, 10_000_150))
    )
    with pytest.raises(HTTPException):
        _retrieve(test_db, data.foreigner, [*filler, data.private])

    payload = _payload(_row(test_db, data.foreigner))
    assert data.private in payload["document_ids"]
    assert payload["document_count"] == len({*filler, data.private})
    assert payload["foreign_institution_count"] == 1


def test_failed_ordering_does_not_lose_the_row(test_db, data):
    ids = list(range(10_000_000, 10_000_150))
    with patch.object(
        access_audit, "filter_documents_for_user", side_effect=RuntimeError
    ):
        with pytest.raises(HTTPException):
            _retrieve(test_db, data.owner, ids)

    assert _payload(_row(test_db, data.owner))["document_ids"] == ids[:100]


def test_retry_of_a_job_without_documents_is_unscoped(test_db, data):
    from models.question_generation_job import QuestionGenerationJob

    job = QuestionGenerationJob(
        task_id=str(uuid.uuid4()),
        user_id=data.owner.id,
        topic=SECRET,
        question_count=1,
        status="FAILURE",
        request_data={"topic": SECRET, "question_count": 1},
    )
    test_db.add(job)
    test_db.commit()

    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            rag_exams.retry_generation(
                task_id=job.task_id,
                http_request=_request(),
                current_user=data.owner,
                db=test_db,
            )
        )

    assert exc.value.status_code == 400
    row = _row(test_db, data.owner)
    assert _payload(row)["unscoped"] is True
    assert SECRET not in row.additional_data


def _generate(db, user, document_ids):
    with patch.object(rag_exams, "generate_questions_task"):
        return asyncio.run(
            rag_exams.generate_rag_exam(
                request=rag_exams.RAGExamRequestModel(
                    topic=SECRET, document_ids=document_ids, question_count=1
                ),
                http_request=_request(),
                current_user=user,
                db=db,
            )
        )


def test_generation_records_its_documents_and_task(test_db, data):
    response = _generate(test_db, data.owner, [data.private, data.shared])

    row = _row(test_db, data.owner)
    payload = _payload(row)
    assert (row.resource_type, row.resource_id) == (
        "question_generation_job",
        response.task_id,
    )
    assert payload["document_ids"] == [data.private, data.shared]
    assert payload["unscoped"] is False
    # The task searches later; the row must not claim a number.
    assert payload["result_count"] is None
    assert SECRET not in row.additional_data


def test_foreign_institutions_are_counted_not_documents(test_db, data):
    with pytest.raises(HTTPException):
        _generate(test_db, data.owner, [data.foreign, data.foreign_too])

    payload = _payload(_row(test_db, data.owner))
    assert payload["http_status"] == 404
    assert payload["foreign_institution_count"] == 1


def test_retry_records_the_stored_documents(test_db, data):
    from models.question_generation_job import QuestionGenerationJob

    job = QuestionGenerationJob(
        task_id=str(uuid.uuid4()),
        user_id=data.owner.id,
        topic=SECRET,
        question_count=1,
        status="FAILURE",
        request_data={
            "topic": SECRET,
            "question_count": 1,
            "document_ids": [data.private],
        },
    )
    test_db.add(job)
    test_db.commit()
    task_id = job.task_id

    with patch.object(rag_exams, "generate_questions_task"):
        asyncio.run(
            rag_exams.retry_generation(
                task_id=task_id,
                http_request=_request(),
                current_user=data.owner,
                db=test_db,
            )
        )

    row = _row(test_db, data.owner)
    payload = _payload(row)
    assert (row.status, row.resource_id) == ("success", task_id)
    assert payload["document_ids"] == [data.private]
    assert payload["unscoped"] is False


@pytest.mark.parametrize(
    "handler, extra, expected",
    [
        ("get_document_chunks", {}, 3),
        ("get_document_chunks_paginated", {"page": 1, "page_size": 2}, 2),
    ],
)
def test_chunk_endpoints_record_what_they_returned(
    test_db, data, handler, extra, expected
):
    chunks = [
        SimpleNamespace(chunk_index=i, content="Inhalt", metadata={}) for i in range(3)
    ]
    source = SimpleNamespace(get_document_chunks=AsyncMock(return_value=chunks))
    with (
        patch.object(documents, "vector_service", source),
        patch.object(
            documents.document_service,
            "get_document_chunks",
            source.get_document_chunks,
        ),
    ):
        asyncio.run(
            getattr(documents, handler)(
                document_id=data.private,
                request=_request(),
                current_user=data.owner,
                db=test_db,
                **extra,
            )
        )

    assert _payload(_row(test_db, data.owner))["result_count"] == expected


@pytest.mark.parametrize(
    "handler", ["download_document", "get_document_raw", "get_document_content"]
)
def test_file_endpoints_record_a_refused_foreign_document(test_db, data, handler):
    with pytest.raises(HTTPException):
        asyncio.run(
            getattr(documents, handler)(
                document_id=data.foreign,
                request=_request(),
                current_user=data.owner,
                db=test_db,
            )
        )

    row = _row(test_db, data.owner)
    assert row.resource_id == str(data.foreign)
    assert _payload(row)["foreign_institution_count"] == 1


# --- Exports ---


@pytest.fixture
def exam(test_db, data):
    row = Exam(
        title=TITLE,
        course="ABU",
        exam_date=date(2026, 5, 15),
        institution_id=data.home.id,
        created_by=data.owner.id,
        status="finalized",
    )
    test_db.add(row)
    test_db.flush()
    student = Student(
        institution_id=data.home.id, external_id="ex74", display_name=SECRET
    )
    test_db.add(student)
    test_db.flush()
    test_db.add(
        Submission(exam_id=row.id, student_id=student.id, grade_status="fully_reviewed")
    )
    test_db.commit()
    return row


def _export_grades(db, user, exam_id):
    return asyncio.run(
        grade_export.export_grades(
            exam_id=exam_id,
            export_format="csv",
            request=_request(),
            current_user=user,
            db=db,
        )
    )


def test_grade_export_is_audited_as_export_grades(test_db, data, exam):
    assert _export_grades(test_db, data.owner, exam.id).status_code == 200

    row = _row(test_db, data.owner, "export_grades")
    assert (row.resource_type, row.resource_id) == ("exam", str(exam.id))
    assert _payload(row)["result_count"] == 1
    assert SECRET not in row.additional_data
    assert TITLE not in row.additional_data


def test_grade_export_is_refused_without_an_audit_row(test_db, data, exam):
    exam_id = exam.id
    with patch.object(AuditService, "log_action", return_value=None):
        with pytest.raises(HTTPException) as exc:
            _export_grades(test_db, data.owner, exam_id)

    assert exc.value.status_code == 500
    assert exc.value.error_code == "submissions_grade_export_internal_error"


def test_failed_insert_refuses_the_grade_export_in_the_users_language(
    test_db, data, exam
):
    """The real path: the commit fails, log_action rolls back, the user expires."""
    data.owner.preferred_language = "it"
    test_db.commit()
    exam_id = exam.id
    with patch.object(test_db, "commit", side_effect=RuntimeError("disk full")):
        with pytest.raises(HTTPException) as exc:
            _export_grades(test_db, data.owner, exam_id)

    expected = api_error(500, "submissions_grade_export_internal_error", "it")
    assert exc.value.detail == expected.detail
    assert (
        expected.detail
        != api_error(500, "submissions_grade_export_internal_error", "de").detail
    )


def _export_exam(db, user, exam_id):
    return asyncio.run(
        exams.export_exam(
            exam_id=exam_id,
            format="json",
            include_solutions=False,
            request=_request(),
            current_user=user,
            db=db,
        )
    )


def test_exam_export_records_the_number_of_questions(test_db, data, exam):
    for position in (1, 2):
        question = make_question(
            test_db, data.home.id, data.owner.id, suffix=str(position)
        )
        test_db.add(
            ExamQuestion(
                exam_id=exam.id, question_id=question.id, position=position, points=1
            )
        )
    test_db.commit()

    _export_exam(test_db, data.owner, exam.id)

    row = _row(test_db, data.owner)
    payload = _payload(row)
    assert (row.resource_type, row.resource_id) == ("exam", str(exam.id))
    assert payload["result_count"] == 2
    assert payload["foreign_institution_count"] == 0
    assert TITLE not in row.additional_data


@pytest.mark.parametrize(
    "export, action", [(_export_exam, "api_access"), (_export_grades, "export_grades")]
)
def test_refused_foreign_exam_shows_up_as_foreign(test_db, data, exam, export, action):
    with pytest.raises(HTTPException) as exc:
        export(test_db, data.foreigner, exam.id)

    assert exc.value.status_code == 404
    row = _row(test_db, data.foreigner, action)
    assert _payload(row)["foreign_institution_count"] == 1


def test_unknown_exam_has_no_foreign_count(test_db, data):
    with pytest.raises(HTTPException):
        _export_exam(test_db, data.owner, 2_000_000_000)

    assert _payload(_row(test_db, data.owner))["foreign_institution_count"] is None


def test_refused_exam_export_is_audited(test_db, data, exam):
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            exams.export_exam(
                exam_id=exam.id,
                format="md",
                include_solutions=False,
                request=_request(),
                current_user=data.owner,
                db=test_db,
            )
        )

    assert exc.value.error_code == "exams_cannot_export_empty"
    payload = _payload(_row(test_db, data.owner))
    assert payload["endpoint"] == "GET /api/v1/exams/{exam_id}/export/{format}"
    assert payload["http_status"] == 400


# --- Decorator ---


def test_missing_row_is_loud_but_does_not_block_a_read(test_db, data):
    with (
        patch.object(AuditService, "log_action", return_value=None),
        patch.object(access_audit, "logger") as log,
    ):
        response = _get_document(test_db, data.owner, data.private)

    assert response.id == data.private
    log.error.assert_called_once()


def test_failed_statistics_do_not_lose_the_row(test_db, data):
    with patch.object(access_audit, "_document_stats", side_effect=RuntimeError("x")):
        _get_document(test_db, data.owner, data.private)

    assert _payload(_row(test_db, data.owner))["foreign_institution_count"] is None


def test_failed_handler_leaves_no_pending_changes_behind(test_db, data):
    @audited_access("GET /x")
    def handler(request: Request, user: User, db: Session):
        user.first_name = "Geändert"
        raise api_error(400, "documents_not_found", "de")

    with pytest.raises(HTTPException):
        handler(_request(), data.owner, test_db)

    test_db.expire_all()
    assert data.owner.first_name == "F"
    assert _row(test_db, data.owner).status == "failure"


def test_current_access_needs_an_audited_handler():
    with pytest.raises(RuntimeError):
        current_access()


def test_decorator_rejects_a_handler_without_request():
    with pytest.raises(TypeError, match="Request"):

        @audited_access("GET /x")
        def handler(user: User = Depends(), db: Session = Depends()): ...


def test_logged_endpoint_matches_the_registered_route():
    audited = {
        (f"{next(iter(route.methods))} {route.path}", route.endpoint.audited_endpoint)
        for module in (documents, exams, grade_export, rag_exams)
        for route in module.router.routes
        if hasattr(route.endpoint, "audited_endpoint")
    }

    assert {logged for _, logged in audited} == {
        "POST /api/v1/rag/retrieve-context",
        "POST /api/v1/rag/generate-exam",
        "POST /api/v1/rag/retry-generation/{task_id}",
        "GET /api/v1/documents/{document_id}",
        "GET /api/v1/documents/{document_id}/download",
        "GET /api/v1/documents/{document_id}/raw",
        "GET /api/v1/documents/{document_id}/content",
        "GET /api/v1/documents/{document_id}/chunks",
        "GET /api/v1/documents/{document_id}/chunks-paginated",
        "GET /api/v1/exams/{exam_id}/export/{format}",
        "GET /api/v1/exams/{exam_id}/grades/export/{export_format}",
    }
    assert all(route == logged for route, logged in audited)


def test_access_rows_are_visible_to_superusers_only():
    assert category_for_action(AuditService.ACTION_API_ACCESS) == "security"


def test_search_text_guard_recognises_a_leak():
    assert logged_search_text("logger.info(f'x {request.topic}')") == [1]
    assert logged_search_text("logger.info(f'x {len(request.topic)}')") == []


@pytest.mark.parametrize("path", ["api/rag_exams.py", "tasks/question_tasks.py"])
def test_search_text_is_not_logged(path):
    source = Path(rag_exams.__file__).resolve().parents[1] / path
    assert logged_search_text(source.read_text(encoding="utf-8")) == []


def test_celery_does_not_log_the_generation_result():
    """Celery logs every result at INFO, and this one starts with the topic."""
    from celery.utils.saferepr import saferepr
    from tasks.question_tasks import generate_questions_task

    result = {"exam_id": "1", "topic": SECRET, "questions": [{"q": SECRET}]}
    shown = saferepr(result, generate_questions_task.resultrepr_maxsize)
    assert SECRET not in shown
    assert SECRET[:4] not in shown


# --- Retention ---


def test_purge_deletes_only_expired_access_rows(test_db, data):
    now = datetime.now(timezone.utc)

    def add(action, days):
        row = AuditLog(
            user_id=data.owner.id,
            action=action,
            status="success",
            created_at=now - timedelta(days=days),
        )
        test_db.add(row)
        test_db.flush()
        return row.id

    for _ in range(3):
        add("api_access", 365.01)
    keep = {
        add("api_access", 364.99),
        add("export_grades", 5000),
        add("login", 5000),
    }
    test_db.commit()

    with (
        patch.object(maintenance_tasks, "SessionLocal", return_value=test_db),
        patch.object(test_db, "close"),
        patch.object(maintenance_tasks, "_ACCESS_LOG_PURGE_BATCH", 2),
    ):
        assert maintenance_tasks.purge_expired_access_logs() == {"deleted": 3}

    left = test_db.query(AuditLog.id).filter_by(user_id=data.owner.id)
    assert {row[0] for row in left} == keep


def test_purge_is_scheduled_and_routed():
    name = "tasks.maintenance_tasks.purge_expired_access_logs"
    entry = celery_app.conf.beat_schedule["purge-expired-access-logs-daily"]

    assert entry["task"] == name
    assert maintenance_tasks.purge_expired_access_logs.name == name
    assert entry["schedule"] == crontab(hour=3, minute=50)
    assert celery_app.conf.task_routes[name]["queue"] == "maintenance_processing"


def test_tom_states_the_retention_of_access_logs():
    assert access_audit.ACCESS_LOG_RETENTION == timedelta(days=365)
    paragraphs = [
        paragraph
        for section in get_compliance_content().tom.sections
        for paragraph in section.paragraphs
    ]
    assert any(
        p.startswith("Zugriffsprotokolle werden nach 12 Monaten") for p in paragraphs
    )
