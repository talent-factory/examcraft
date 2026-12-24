"""
API tests for RAG endpoints

NOTE (TF-660): five of these tests used to carry a ``pytest.mark.skipif`` on
the CI environment variable — three blaming "unreliable mock patching of
TenantFilter/SubscriptionLimits due to import caching" and two an
"unavailable Celery broker". Both explanations were
wrong — the two Celery ones mock ``generate_questions_task`` and never touch a
broker — and the markers meant the generate-exam path was never exercised in
CI at all.

The real cause was a second module object: main.py's lifespan loaded
api/rag_exams.py under the synthetic name ``core_api_rag_exams`` and
registered THAT module's router. ``patch("api.rag_exams....")`` reached the
canonically imported module instead, so the patch had no effect — but only
once some earlier test had triggered the lifespan. Run alone, the
``ensure_rag_router`` fixtures below registered the canonical module's router
themselves, which is why the tests passed in isolation and failed in the full
suite. main.py now loads every api/ module under its canonical dotted name,
so there is exactly one module object and the patches always land.
"""

import pytest
from fastapi.testclient import TestClient
from unittest.mock import Mock, patch, AsyncMock, MagicMock

from main import app
from services.document_service import document_service as actual_document_service
from models.document import Document, DocumentStatus
from utils.tenant_utils import TenantFilter


@pytest.fixture
def mock_user():
    """Mock authenticated user with create_questions permission"""
    mock_institution = Mock()
    mock_institution.id = 1
    mock_institution.name = "Test University"
    mock_institution.slug = "test-university"
    mock_institution.subscription_tier = "professional"
    mock_institution.max_users = 100
    mock_institution.max_documents = 1000
    mock_institution.max_questions_per_month = -1

    user = Mock()
    user.id = 42
    user.email = "dozent@example.com"
    user.first_name = "Test"
    user.last_name = "User"
    user.institution_id = 1
    user.institution = mock_institution
    user.has_permission = Mock(return_value=True)
    user.is_superuser = False
    user.roles = []
    return user


@pytest.fixture
def mock_db():
    """Mock database session"""
    db = MagicMock()
    id_counter = [0]
    added_objects = []

    def mock_add(obj):
        added_objects.append(obj)

    def mock_flush():
        for obj in added_objects:
            if hasattr(obj, "id") and obj.id is None:
                id_counter[0] += 1
                obj.id = id_counter[0]

    db.add = mock_add
    db.flush = mock_flush
    db.commit = Mock()
    db.rollback = Mock()
    db._added_objects = added_objects
    return db


@pytest.fixture
def auth_client(mock_user, mock_db):
    """FastAPI Test Client with auth overrides"""
    from utils.auth_utils import get_current_user, get_current_active_user
    from database import get_db

    app.dependency_overrides[get_current_user] = lambda: mock_user
    app.dependency_overrides[get_current_active_user] = lambda: mock_user
    app.dependency_overrides[get_db] = lambda: mock_db
    client = TestClient(app)
    yield client
    app.dependency_overrides.clear()


@pytest.fixture
def superuser_client(auth_client, mock_user):
    """Authenticated client whose user is a superuser"""
    mock_user.is_superuser = True
    return auth_client


# Unauthenticated client for public endpoints
client = TestClient(app)


def _make_mock_rag_response():
    """Create a mock RAG response with the expected attributes"""
    context = Mock()
    context.query = "ExamCraft AI"
    context.retrieved_chunks = []
    context.total_similarity_score = 1.5
    context.source_documents = [{"id": 1, "filename": "test.txt", "chunks_used": 2}]
    context.context_length = 150

    q1 = Mock()
    q1.question_text = "Was ist ExamCraft AI?"
    q1.question_type = "single_choice"
    q1.options = ["A) CMS", "B) Prüfungssystem", "C) Browser", "D) Editor"]
    q1.correct_answer = "B"
    q1.explanation = "ExamCraft AI ist ein intelligentes Prüfungssystem"
    q1.difficulty = "medium"
    q1.source_chunks = ["chunk_1"]
    q1.source_documents = ["test.txt"]
    q1.confidence_score = 0.85

    q2 = Mock()
    q2.question_text = "Erläutern Sie die Funktionsweise von ExamCraft AI."
    q2.question_type = "open_ended"
    q2.options = None
    q2.correct_answer = "ExamCraft AI verwendet KI-Technologien..."
    q2.explanation = ["Verständnis", "Vollständigkeit"]
    q2.difficulty = "medium"
    q2.source_chunks = ["chunk_2"]
    q2.source_documents = ["test.txt"]
    q2.confidence_score = 0.78

    response = Mock()
    response.exam_id = "test_exam_123"
    response.topic = "ExamCraft AI"
    response.questions = [q1, q2]
    response.context_summary = context
    response.generation_time = 2.5
    response.quality_metrics = {
        "total_questions": 2,
        "average_confidence": 0.815,
        "source_coverage": 1.0,
        "question_type_distribution": {"single_choice": 1, "open_ended": 1},
    }

    return response


class TestRAGAPI:
    """Test suite for RAG API endpoints"""

    @pytest.fixture(autouse=True)
    def ensure_rag_router(self):
        """Ensure the RAG router is registered"""
        import api.rag_exams as rag_module

        route_paths = [r.path for r in app.routes]
        if "/api/v1/rag/generate-exam" not in route_paths:
            app.include_router(rag_module.router)

    @pytest.fixture
    def mock_processed_document(self):
        """Mock a processed document"""
        doc = Mock(spec=Document)
        doc.id = 1
        doc.original_filename = "test_document.txt"
        # TF-605: title/display_name are served by the available-documents
        # endpoint — as mock attributes they wouldn't be serializable.
        doc.display_name = None
        doc.title = "test_document"
        doc.mime_type = "text/plain"
        doc.status = DocumentStatus.PROCESSED
        doc.vector_collection = "test_collection"
        doc.doc_metadata = {
            "total_chunks": 5,
            "embedding_model": "mock-model",
            "processing_time": 1.2,
        }
        doc.created_at = None
        doc.processed_at = None
        doc.file_size = 1024
        doc.institution_id = 1
        doc.user_id = 42  # == mock_user.id → owner-visible (TF-354 filter)
        doc.managed_by = None  # regular user document (TF-986)
        return doc

    @pytest.fixture
    def visible_document(self, mock_processed_document):
        """TF-969: generate-exam requires document_ids — serve a visible,
        processed document for tests that exercise other validation."""
        with (
            patch.object(
                actual_document_service,
                "get_document_by_id",
                return_value=mock_processed_document,
            ),
            patch("api.rag_exams.get_accessible_org_unit_ids_for", return_value=set()),
        ):
            yield mock_processed_document

    def test_generate_rag_exam_success(self, auth_client, mock_processed_document):
        """Test successful RAG exam generation — now returns task_id"""
        request_data = {
            "topic": "ExamCraft AI",
            "document_ids": [1],
            "question_count": 2,
            "question_types": ["single_choice", "open_ended"],
            "difficulty": "medium",
            "language": "de",
            "context_chunks_per_question": 3,
        }

        with (
            patch("api.rag_exams.document_service") as mock_doc_service,
            patch("api.rag_exams.generate_questions_task") as mock_task,
            patch("api.rag_exams.QuestionGenerationJob") as mock_job_cls,
            patch("utils.tenant_utils.SubscriptionLimits"),
        ):
            mock_doc_service.get_document_by_id.return_value = mock_processed_document
            mock_task.apply_async.return_value = MagicMock()
            mock_job_cls.return_value = MagicMock()

            response = auth_client.post("/api/v1/rag/generate-exam", json=request_data)

        assert response.status_code == 200, (
            f"Expected 200, got {response.status_code}: {response.json()}"
        )
        data = response.json()
        assert "task_id" in data
        assert "message" in data

    def test_generate_rag_exam_document_not_found(self, auth_client):
        """Test RAG exam generation with a non-existent document"""

        request_data = {
            "topic": "Test Topic",
            "document_ids": [999],  # Non-existent ID
            "question_count": 1,
        }

        with patch.object(
            actual_document_service,
            "get_document_by_id",
            return_value=None,
        ):
            response = auth_client.post("/api/v1/rag/generate-exam", json=request_data)

        assert response.status_code == 404
        detail = response.json()["detail"]
        assert "nicht gefunden" in detail or "not found" in detail.lower()

    def test_generate_rag_exam_document_not_processed(
        self, auth_client, mock_processed_document
    ):
        """Test RAG exam generation with an unprocessed document"""

        # Set status to unprocessed
        mock_processed_document.status = DocumentStatus.UPLOADED
        # institution_id already set in fixture

        request_data = {"topic": "Test Topic", "document_ids": [1], "question_count": 1}

        with patch.object(
            actual_document_service,
            "get_document_by_id",
            return_value=mock_processed_document,
        ):
            response = auth_client.post("/api/v1/rag/generate-exam", json=request_data)

        assert response.status_code == 400
        detail = response.json()["detail"]
        assert "nicht verarbeitet" in detail or "not processed" in detail.lower()

    def test_generate_rag_exam_invalid_question_type(
        self, auth_client, mock_processed_document
    ):
        """Test RAG exam generation with an invalid question type"""

        request_data = {
            "topic": "Test Topic",
            "document_ids": [1],
            "question_count": 1,
            "question_types": ["invalid_type"],
        }

        with patch.object(
            actual_document_service,
            "get_document_by_id",
            return_value=mock_processed_document,
        ):
            response = auth_client.post("/api/v1/rag/generate-exam", json=request_data)

        assert response.status_code == 400
        detail = response.json()["detail"]
        assert "Ungültiger" in detail or "Invalid" in detail

    def test_generate_rag_exam_validation_errors(self, auth_client):
        """Test RAG exam generation with validation errors"""

        # Empty topic
        response = auth_client.post(
            "/api/v1/rag/generate-exam",
            json={"topic": "", "question_count": 1},
        )
        assert response.status_code == 422

        # Too many questions
        response = auth_client.post(
            "/api/v1/rag/generate-exam",
            json={"topic": "Valid Topic", "question_count": 25},
        )
        assert response.status_code == 422

        # Negative question count
        response = auth_client.post(
            "/api/v1/rag/generate-exam",
            json={"topic": "Valid Topic", "question_count": -1},
        )
        assert response.status_code == 422

    @pytest.mark.parametrize("document_ids", [None, []])
    def test_generate_rag_exam_requires_document_ids(self, auth_client, document_ids):
        """TF-969: document_ids is required and non-empty — an unfiltered
        search would put other users' chunk text into the prompt."""
        payload = {"topic": "Valid Topic", "question_count": 1}
        if document_ids is not None:
            payload["document_ids"] = document_ids

        with patch("api.rag_exams.generate_questions_task") as mock_task:
            response = auth_client.post("/api/v1/rag/generate-exam", json=payload)

        assert response.status_code == 422
        mock_task.apply_async.assert_not_called()

    def test_generate_exam_job_created_with_topic_and_count(
        self, auth_client, mock_processed_document
    ):
        """QuestionGenerationJob must be created with topic and question_count populated"""
        request_data = {
            "topic": "Heap Sort",
            "document_ids": [1],
            "question_count": 5,
            "question_types": ["single_choice"],
            "difficulty": "medium",
            "language": "de",
        }

        captured_jobs = []

        with (
            patch("api.rag_exams.document_service") as mock_doc_service,
            patch("api.rag_exams.generate_questions_task") as mock_task,
            patch("api.rag_exams.QuestionGenerationJob") as mock_job_cls,
            patch("utils.tenant_utils.SubscriptionLimits"),
        ):
            mock_doc_service.get_document_by_id.return_value = mock_processed_document
            mock_task.apply_async.return_value = MagicMock()

            def capture_job(**kwargs):
                job = MagicMock()
                job.task_id = kwargs.get("task_id")
                job.user_id = kwargs.get("user_id")
                job.topic = kwargs.get("topic")
                job.question_count = kwargs.get("question_count")
                captured_jobs.append(job)
                return job

            mock_job_cls.side_effect = capture_job

            response = auth_client.post("/api/v1/rag/generate-exam", json=request_data)

        assert response.status_code == 200
        assert len(captured_jobs) == 1
        job = captured_jobs[0]
        assert job.topic == "Heap Sort"
        assert job.question_count == 5

    def test_generate_rag_exam_broker_unavailable(self, mock_processed_document):
        """Test RAG exam generation when the Celery broker is unreachable"""
        from main import app
        from database import get_db
        from utils.auth_utils import get_current_user

        request_data = {"topic": "Test Topic", "document_ids": [1], "question_count": 1}

        mock_db = MagicMock()
        mock_user = MagicMock()
        mock_user.id = 1
        mock_user.has_permission.return_value = True
        mock_user.institution = MagicMock()

        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: mock_user

        try:
            with (
                # mock_user/mock_db are blanket MagicMocks — the visibility
                # check is not under test here.
                patch(
                    "api.rag_exams.get_accessible_org_unit_ids_for", return_value=set()
                ),
                patch("api.rag_exams.is_document_visible_for", return_value=True),
                patch("api.rag_exams.document_service") as mock_doc_service,
                patch("api.rag_exams.generate_questions_task") as mock_task,
                patch("api.rag_exams.QuestionGenerationJob") as mock_job_cls,
                patch("utils.tenant_utils.SubscriptionLimits"),
            ):
                mock_doc_service.get_document_by_id.return_value = (
                    mock_processed_document
                )
                mock_task.apply_async.side_effect = Exception("Broker unavailable")
                mock_job_cls.return_value = MagicMock()

                response = client.post("/api/v1/rag/generate-exam", json=request_data)
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 503
        detail = response.json()["detail"]
        assert "nicht verfügbar" in detail or "unavailable" in detail.lower()

    def test_retrieve_context_success(self, auth_client):
        """Test successful context retrieval"""

        request_data = {
            "query": "ExamCraft AI",
            "document_ids": [1],
            "max_chunks": 5,
            "min_similarity": 0.3,
        }

        mock_context = Mock()
        mock_context.query = "ExamCraft AI"
        mock_context.retrieved_chunks = []
        mock_context.total_similarity_score = 2.1
        mock_context.source_documents = [
            {"id": 1, "filename": "test.txt", "chunks_used": 3}
        ]
        mock_context.context_length = 180

        # Document mock needs institution_id + owner user_id for the
        # visibility check (TF-354): owned by the auth user → visible.
        mock_doc = Mock()
        mock_doc.institution_id = 1
        mock_doc.user_id = 42
        mock_doc.managed_by = None  # regular user document (TF-986)

        with (
            patch.object(
                actual_document_service,
                "get_document_by_id",
                return_value=mock_doc,
            ),
            patch("services.rag_service.rag_service") as mock_rag_service,
        ):
            mock_rag_service.retrieve_context = AsyncMock(return_value=mock_context)
            response = auth_client.post(
                "/api/v1/rag/retrieve-context", json=request_data
            )

        assert response.status_code == 200
        data = response.json()
        assert data["query"] == "ExamCraft AI"
        assert data["total_chunks"] == 0
        assert data["total_similarity_score"] == 2.1
        assert len(data["source_documents"]) == 1
        assert data["context_length"] == 180

    def test_retrieve_context_with_question_count_returns_estimate(self, auth_client):
        """TF-736: with question_count the endpoint asks the service for the
        generation's effective_count and returns it; max_chunks is ignored."""
        mock_context = Mock()
        mock_context.query = "ExamCraft AI"
        mock_context.retrieved_chunks = [Mock()] * 6
        mock_context.total_similarity_score = 3.0
        mock_context.source_documents = []
        mock_context.context_length = 600

        mock_doc = Mock()
        mock_doc.institution_id = 1
        mock_doc.user_id = 42
        mock_doc.managed_by = None  # regular user document (TF-986)

        with (
            patch.object(
                actual_document_service,
                "get_document_by_id",
                return_value=mock_doc,
            ),
            patch("services.rag_service.rag_service") as mock_rag_service,
        ):
            mock_rag_service.estimate_question_count = AsyncMock(
                return_value=(mock_context, 6)
            )
            mock_rag_service.retrieve_context = AsyncMock()
            response = auth_client.post(
                "/api/v1/rag/retrieve-context",
                json={
                    "query": "ExamCraft AI",
                    "document_ids": [1],
                    "max_chunks": 10,
                    "question_count": 15,
                    "context_chunks_per_question": 3,
                },
            )

        assert response.status_code == 200
        data = response.json()
        assert data["estimated_question_count"] == 6
        assert data["total_chunks"] == 6
        mock_rag_service.retrieve_context.assert_not_awaited()
        kwargs = mock_rag_service.estimate_question_count.await_args.kwargs
        assert kwargs["question_count"] == 15
        assert kwargs["chunks_per_question"] == 3
        assert kwargs["document_ids"] == [1]
        assert kwargs["min_similarity"] == 0.01

    def test_retrieve_context_estimate_outage_is_an_error_not_zero(self, auth_client):
        """TF-736: a vector search outage during the estimate answers 500, so
        the wizard shows "check unavailable" instead of "enough for about 0
        questions". (Premium raises VectorSearchError; core must not import
        premium, and the endpoint treats any exception alike.)"""
        mock_doc = Mock()
        mock_doc.institution_id = 1
        mock_doc.user_id = 42
        mock_doc.managed_by = None  # regular user document (TF-986)

        with (
            patch.object(
                actual_document_service,
                "get_document_by_id",
                return_value=mock_doc,
            ),
            patch("services.rag_service.rag_service") as mock_rag_service,
        ):
            mock_rag_service.estimate_question_count = AsyncMock(
                side_effect=RuntimeError("Qdrant client not available")
            )
            response = auth_client.post(
                "/api/v1/rag/retrieve-context",
                json={
                    "query": "ExamCraft AI",
                    "document_ids": [1],
                    "question_count": 15,
                },
            )

        assert response.status_code == 500
        assert response.json()["error_code"] == "rag_context_retrieval_failed"

    def test_retrieve_context_without_question_count_has_no_estimate(self, auth_client):
        """Without question_count the old retrieval path stays unchanged."""
        mock_context = Mock()
        mock_context.query = "ExamCraft AI"
        mock_context.retrieved_chunks = []
        mock_context.total_similarity_score = 0.0
        mock_context.source_documents = []
        mock_context.context_length = 0

        mock_doc = Mock()
        mock_doc.institution_id = 1
        mock_doc.user_id = 42
        mock_doc.managed_by = None  # regular user document (TF-986)

        with (
            patch.object(
                actual_document_service,
                "get_document_by_id",
                return_value=mock_doc,
            ),
            patch("services.rag_service.rag_service") as mock_rag_service,
        ):
            mock_rag_service.retrieve_context = AsyncMock(return_value=mock_context)
            response = auth_client.post(
                "/api/v1/rag/retrieve-context",
                json={"query": "ExamCraft AI", "document_ids": [1], "max_chunks": 5},
            )

        assert response.status_code == 200
        assert response.json()["estimated_question_count"] is None
        assert mock_rag_service.retrieve_context.await_args.kwargs["max_chunks"] == 5

    def test_retrieve_context_validation_errors(self, auth_client):
        """Test context retrieval with validation errors"""

        response = auth_client.post("/api/v1/rag/retrieve-context", json={"query": ""})
        assert response.status_code == 422

        response = auth_client.post(
            "/api/v1/rag/retrieve-context",
            json={"query": "Valid Query", "max_chunks": -1},
        )
        assert response.status_code == 422

        response = auth_client.post(
            "/api/v1/rag/retrieve-context",
            json={"query": "Valid Query", "min_similarity": 1.5},
        )
        assert response.status_code == 422

    @pytest.mark.parametrize(
        "extra",
        [
            # document_ids is required and non-empty: an unfiltered search
            # would name other users' documents in source_documents.
            {"document_ids": None},
            {"document_ids": []},
            # With question_count these bounds are the only cap on the
            # retrieval budget (max_chunks <= 20 no longer applies).
            {"question_count": 0},
            {"question_count": 21},
            {"question_count": 5, "context_chunks_per_question": 0},
            {"question_count": 5, "context_chunks_per_question": 11},
        ],
    )
    def test_retrieve_context_rejects_invalid_estimate_input(self, auth_client, extra):
        """TF-736: request validation of the estimate path."""
        payload = {"query": "Valid Query", "document_ids": [1], **extra}
        if payload["document_ids"] is None:
            del payload["document_ids"]

        with patch("services.rag_service.rag_service") as mock_rag_service:
            response = auth_client.post("/api/v1/rag/retrieve-context", json=payload)

        assert response.status_code == 422
        mock_rag_service.estimate_question_count.assert_not_called()
        mock_rag_service.retrieve_context.assert_not_called()

    def test_get_available_documents_success(
        self, auth_client, mock_db, mock_processed_document
    ):
        """Test successful available documents query"""

        mock_query = Mock()
        mock_db.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.order_by.return_value = mock_query
        mock_query.all.return_value = [mock_processed_document]

        with (
            patch.object(TenantFilter, "filter_by_tenant", return_value=mock_query),
            patch(
                "utils.document_visibility.get_user_accessible_org_unit_ids",
                return_value=set(),
            ),
        ):
            # TF-620: filter_documents_for_user now also resolves the
            # caller's accessible Org-Units for the 'team' visibility branch
            # — mock_db is a blanket Mock, so that lookup is stubbed out here
            # rather than routed through mock_query (which this test uses for
            # the main document query/stats assertions instead).
            response = auth_client.get("/api/v1/rag/available-documents")

        assert response.status_code == 200
        data = response.json()
        assert data["total_documents"] == 1
        assert data["processed_documents"] == 1

    def test_get_available_documents_exposes_display_title(self, auth_client, mock_db):
        """TF-605: Response carries the display name, not just the upload name.

        Without ``title``/``display_name``, question generation can't show
        the name assigned in the document library and falls back to
        ``original_filename`` (including extension). Deliberately uses a
        real ``Document`` instance instead of a mock so the ``title``
        property's fallback chain actually runs.
        """

        doc = Document(
            id=7,
            original_filename="2026-02-03_Skript_Kapitel_3_final_v2.pdf",
            display_name="Kapitel 3 — Normalisierung",
            mime_type="application/pdf",
            status=DocumentStatus.PROCESSED,
            vector_collection="test_collection",
            doc_metadata={"total_chunks": 5},
            file_size=1024,
            institution_id=1,
            user_id=42,  # == mock_user.id → owner-visible (TF-354 filter)
        )

        mock_query = Mock()
        mock_db.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.order_by.return_value = mock_query
        mock_query.all.return_value = [doc]

        with (
            patch.object(TenantFilter, "filter_by_tenant", return_value=mock_query),
            patch(
                "utils.document_visibility.get_user_accessible_org_unit_ids",
                return_value=set(),
            ),
        ):
            response = auth_client.get("/api/v1/rag/available-documents")

        assert response.status_code == 200
        doc_info = response.json()["documents"][0]
        assert doc_info["title"] == "Kapitel 3 — Normalisierung"
        assert doc_info["display_name"] == "Kapitel 3 — Normalisierung"
        # filename is kept — existing consumers must not break
        assert doc_info["filename"] == "2026-02-03_Skript_Kapitel_3_final_v2.pdf"

    def test_get_available_documents_title_falls_back_to_filename(
        self, auth_client, mock_db
    ):
        """TF-605: Without a rename, ``title`` falls back to the filename without extension."""

        doc = Document(
            id=8,
            original_filename="Vorlesung.pdf",
            display_name=None,
            mime_type="application/pdf",
            status=DocumentStatus.PROCESSED,
            vector_collection="test_collection",
            doc_metadata=None,
            file_size=1024,
            institution_id=1,
            user_id=42,
        )

        mock_query = Mock()
        mock_db.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.order_by.return_value = mock_query
        mock_query.all.return_value = [doc]

        with (
            patch.object(TenantFilter, "filter_by_tenant", return_value=mock_query),
            patch(
                "utils.document_visibility.get_user_accessible_org_unit_ids",
                return_value=set(),
            ),
        ):
            response = auth_client.get("/api/v1/rag/available-documents")

        assert response.status_code == 200
        doc_info = response.json()["documents"][0]
        assert doc_info["title"] == "Vorlesung"
        assert doc_info["display_name"] is None

    def test_get_supported_question_types(self):
        """Test Supported Question Types Endpoint (no auth required)"""

        response = client.get("/api/v1/rag/question-types")
        assert response.status_code == 200
        data = response.json()

        assert "supported_types" in data
        assert "difficulty_levels" in data
        assert "supported_languages" in data

        question_types = {qt["type"] for qt in data["supported_types"]}
        assert "single_choice" in question_types
        assert "multiple_choice" in question_types
        assert "open_ended" in question_types
        assert "true_false" in question_types

        difficulty_levels = {dl["level"] for dl in data["difficulty_levels"]}
        assert "easy" in difficulty_levels
        assert "medium" in difficulty_levels
        assert "hard" in difficulty_levels

        languages = {lang["code"] for lang in data["supported_languages"]}
        assert "de" in languages
        assert "en" in languages

    def test_rag_service_health_rejects_anonymous(self):
        """EXAMCRAFT-8: dependency details are not public"""
        response = client.get("/api/v1/rag/health")

        assert response.status_code == 401
        assert "components" not in response.json()

    def test_rag_service_health_rejects_non_superuser(self, auth_client):
        """EXAMCRAFT-8: a plain login is not enough"""
        response = auth_client.get("/api/v1/rag/health")

        assert response.status_code == 403
        assert "components" not in response.json()

    def test_rag_service_health_healthy(self, superuser_client):
        """Test RAG Service Health Check - Healthy"""

        mock_vector_stats = {"total_chunks": 10, "embedding_model": "mock-model"}

        with (
            patch("services.vector_service_factory.vector_service") as mock_vs,
            patch("services.rag_service.rag_service") as mock_rag,
        ):
            mock_vs.get_collection_stats.return_value = mock_vector_stats
            mock_rag.claude_service = Mock()
            mock_rag.cached_question_templates = {
                "mc": "template",
                "oe": "template",
                "tf": "template",
            }

            response = superuser_client.get("/api/v1/rag/health")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert data["service"] == "RAG Service"
        assert "components" in data
        assert data["components"]["vector_service"]["status"] == "available"
        assert data["components"]["claude_service"]["status"] == "available"
        assert data["components"]["rag_templates"]["status"] == "loaded"
        assert data["components"]["rag_templates"]["template_count"] == 3
        assert "supported_features" in data

    def test_rag_service_health_does_not_load_templates(self, superuser_client):
        """The health check reports the cache and never triggers the lazy load,
        which would query the database (EXAMCRAFT-75)."""

        class LazyService:
            claude_service = Mock()
            cached_question_templates = {}

            @property
            def question_templates(self):
                raise AssertionError("health check triggered the template load")

        with (
            patch("services.vector_service_factory.vector_service") as mock_vs,
            patch("services.rag_service.rag_service", LazyService()),
        ):
            mock_vs.get_collection_stats.return_value = {}
            response = superuser_client.get("/api/v1/rag/health")

        assert response.status_code == 200
        assert response.json()["components"]["rag_templates"] == {
            "status": "not_loaded",
            "template_count": 0,
        }

    def test_rag_service_health_unhealthy(self, superuser_client):
        """Test RAG Service Health Check - Unhealthy"""

        with patch("services.vector_service_factory.vector_service") as mock_vs:
            mock_vs.get_collection_stats.side_effect = Exception("Vector Service Error")
            response = superuser_client.get("/api/v1/rag/health")

        assert response.status_code == 503
        data = response.json()
        # TF-773 PR 2d: ``detail`` war hier ein dict — genau die Form, die ADR
        # 0005 ausschliesst und die ``AppHTTPException`` deshalb ablehnt. Die
        # beiden Felder sind nicht weg, sie stehen jetzt in ``error_params``,
        # wo ein Monitor sie ohne Parsen einer Meldung findet.
        assert data["error_code"] == "rag_service_unhealthy"
        assert data["error_params"]["status"] == "unhealthy"
        assert data["error_params"]["service"] == "RAG Service"
        assert isinstance(data["detail"], str)

    def test_rag_service_health_claude_unavailable(self, superuser_client):
        """Test RAG Service Health Check - Claude Unavailable"""

        mock_vector_stats = {"total_chunks": 5, "embedding_model": "mock"}

        with (
            patch("services.vector_service_factory.vector_service") as mock_vs,
            patch("services.rag_service.rag_service") as mock_rag,
        ):
            mock_vs.get_collection_stats.return_value = mock_vector_stats
            mock_rag.claude_service = None
            mock_rag.cached_question_templates = {"mc": "template"}

            response = superuser_client.get("/api/v1/rag/health")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert data["components"]["claude_service"]["status"] == "unavailable"
        # `fallback_enabled` was removed from the API schema when demo mode
        # was dropped as a fallback path (see claude_service.py:208).

    def test_generate_rag_exam_with_valid_tag_ids_returns_200(
        self, auth_client, mock_db, visible_document
    ):
        """tag_ids=[1] with a valid tag from the caller's own institution → 200."""
        mock_tag = Mock()
        mock_tag.id = 1
        mock_tag.institution_id = 1  # same as mock_user.institution_id
        mock_tag.scope = "institution"
        mock_tag.is_archived = False
        mock_db.query.return_value.filter.return_value.all.return_value = [mock_tag]

        # Patches the underlying Celery task object's apply_async rather than
        # the name in api.rag_exams — every importer sees the patched method,
        # so this holds regardless of who imported the task. (Before TF-660 it
        # was also the only form that worked at all here, because the lifespan
        # served the route from a second module object.)
        from tasks.question_tasks import generate_questions_task

        with (
            patch.object(
                generate_questions_task, "apply_async", return_value=MagicMock()
            ),
            patch("api.rag_exams.QuestionGenerationJob") as mock_job_cls,
            patch("utils.tenant_utils.SubscriptionLimits"),
        ):
            mock_job_cls.return_value = MagicMock()

            response = auth_client.post(
                "/api/v1/rag/generate-exam",
                json={
                    "topic": "Test",
                    "document_ids": [1],
                    "question_count": 2,
                    "question_types": ["single_choice"],
                    "difficulty": "medium",
                    "language": "de",
                    "tag_ids": [1],
                },
            )

        assert response.status_code == 200
        assert "task_id" in response.json()

    def test_generate_rag_exam_with_missing_tag_id_returns_422(
        self, auth_client, mock_db, visible_document
    ):
        """tag_ids=[999] — tag does not exist → uniform 422 (enumeration prevention)."""
        mock_db.query.return_value.filter.return_value.all.return_value = []

        response = auth_client.post(
            "/api/v1/rag/generate-exam",
            json={
                "topic": "Test",
                "document_ids": [1],
                "question_count": 2,
                "question_types": ["single_choice"],
                "difficulty": "medium",
                "language": "de",
                "tag_ids": [999],
            },
        )

        assert response.status_code == 422
        assert response.json()["error_code"] == "rag_tag_ids_invalid"

    def test_generate_rag_exam_with_foreign_institution_tag_returns_422(
        self, auth_client, mock_db, visible_document
    ):
        """tag_ids=[2] — tag belongs to another institution, scope='institution' →
        uniform 422 (cross-tenant enumeration prevention)."""
        # Route's visibility query already filters out foreign-institution tags,
        # so it returns the same 422 as for missing IDs — no echo of the ID.
        mock_db.query.return_value.filter.return_value.all.return_value = []

        response = auth_client.post(
            "/api/v1/rag/generate-exam",
            json={
                "topic": "Test",
                "document_ids": [1],
                "question_count": 2,
                "question_types": ["single_choice"],
                "difficulty": "medium",
                "language": "de",
                "tag_ids": [2],
            },
        )

        assert response.status_code == 422

    def test_generate_rag_exam_with_archived_tag_returns_422(
        self, auth_client, mock_db, visible_document
    ):
        """tag_ids=[3] — tag is archived → 422."""
        mock_tag = Mock()
        mock_tag.id = 3
        mock_tag.name = "Archiviert"
        mock_tag.institution_id = 1
        mock_tag.scope = "institution"
        mock_tag.is_archived = True
        mock_db.query.return_value.filter.return_value.all.return_value = [mock_tag]

        response = auth_client.post(
            "/api/v1/rag/generate-exam",
            json={
                "topic": "Test",
                "document_ids": [1],
                "question_count": 2,
                "question_types": ["single_choice"],
                "difficulty": "medium",
                "language": "de",
                "tag_ids": [3],
            },
        )

        assert response.status_code == 422
        body = response.json()
        assert body["error_code"] == "rag_tag_archived"
        assert "Archiviert" in body["detail"]
        assert body["error_params"] == {"name": "Archiviert"}


class TestRAGAPIIntegration:
    """Integration tests for RAG API with real services"""

    @pytest.fixture(autouse=True)
    def ensure_rag_router(self):
        """Ensure the RAG router is registered"""
        import api.rag_exams as rag_module

        route_paths = [r.path for r in app.routes]
        if "/api/v1/rag/generate-exam" not in route_paths:
            app.include_router(rag_module.router)

    def test_full_rag_workflow_mock(self, auth_client, mock_db):
        """Test complete RAG workflow with mocks"""

        mock_doc = Mock()
        mock_doc.id = 1
        mock_doc.original_filename = "integration_test.txt"
        # TF-605: see mock_processed_document — the endpoint serves both fields.
        mock_doc.display_name = None
        mock_doc.title = "integration_test"
        mock_doc.status = DocumentStatus.PROCESSED
        mock_doc.vector_collection = "test"
        mock_doc.doc_metadata = {}
        mock_doc.created_at = None
        mock_doc.processed_at = None
        mock_doc.mime_type = "text/plain"
        mock_doc.institution_id = 1
        mock_doc.user_id = 42  # owner-visible (TF-354 filter)
        mock_doc.managed_by = None  # regular user document (TF-986)
        mock_doc.file_size = 2048

        mock_query = Mock()
        mock_db.query.return_value = mock_query
        mock_query.filter.return_value = mock_query
        mock_query.order_by.return_value = mock_query
        mock_query.all.return_value = [mock_doc]

        with (
            patch.object(TenantFilter, "filter_by_tenant", return_value=mock_query),
            patch(
                "utils.document_visibility.get_user_accessible_org_unit_ids",
                return_value=set(),
            ),
        ):
            # TF-620: see test_get_available_documents_success for why this
            # extra patch is needed alongside the TenantFilter one.
            docs_response = auth_client.get("/api/v1/rag/available-documents")
            assert docs_response.status_code == 200
            assert docs_response.json()["total_documents"] == 1

        mock_context = Mock()
        mock_context.query = "Integration Test"
        mock_context.retrieved_chunks = []
        mock_context.total_similarity_score = 1.0
        mock_context.source_documents = [{"id": 1, "filename": "integration_test.txt"}]
        mock_context.context_length = 100

        with (
            patch.object(
                actual_document_service,
                "get_document_by_id",
                return_value=Mock(institution_id=1, user_id=42, managed_by=None),
            ),
            patch("services.rag_service.rag_service") as mock_rag_service,
            patch(
                "utils.document_visibility.get_user_accessible_org_unit_ids",
                return_value=set(),
            ),
        ):
            # TF-620: retrieve_context now also resolves the caller's
            # accessible Org-Units once per request (not once per document)
            # before the visibility check loop — mock_db is a blanket Mock,
            # so that lookup is stubbed out here too (same reason as
            # test_get_available_documents_success above).
            mock_rag_service.retrieve_context = AsyncMock(return_value=mock_context)
            context_response = auth_client.post(
                "/api/v1/rag/retrieve-context",
                json={
                    "query": "Integration Test",
                    "document_ids": [1],
                    "max_chunks": 3,
                },
            )
            assert context_response.status_code == 200
            assert context_response.json()["query"] == "Integration Test"

        with (
            patch("api.rag_exams.document_service") as mock_doc_service,
            patch("api.rag_exams.generate_questions_task") as mock_task,
            patch("api.rag_exams.QuestionGenerationJob") as mock_job_cls,
            patch("utils.tenant_utils.SubscriptionLimits"),
            patch(
                "utils.document_visibility.get_user_accessible_org_unit_ids",
                return_value=set(),
            ),
        ):
            # TF-620: generate_rag_exam also resolves the caller's accessible
            # Org-Units once per request before the visibility check loop —
            # same reason as the retrieve-context block above.
            mock_doc_service.get_document_by_id.return_value = mock_doc
            mock_task.apply_async.return_value = MagicMock()
            mock_job_cls.return_value = MagicMock()

            exam_response = auth_client.post(
                "/api/v1/rag/generate-exam",
                json={"topic": "Test Topic", "document_ids": [1], "question_count": 1},
            )
            assert exam_response.status_code == 200
            exam_data = exam_response.json()
            assert "task_id" in exam_data
            assert "message" in exam_data

    def test_error_handling_chain(self, auth_client):
        """Test error handling across the whole chain"""

        with patch.object(
            actual_document_service, "get_document_by_id", return_value=None
        ):
            response = auth_client.post(
                "/api/v1/rag/generate-exam",
                json={"topic": "Test", "document_ids": [999], "question_count": 1},
            )
            assert response.status_code == 404

    def test_concurrent_requests(self):
        """Test concurrent RAG requests (public endpoint)"""
        import threading

        results = []

        def make_request():
            response = client.get("/api/v1/rag/question-types")
            results.append(response.status_code)

        threads = []
        for _ in range(5):
            thread = threading.Thread(target=make_request)
            threads.append(thread)
            thread.start()

        for thread in threads:
            thread.join()

        assert all(status == 200 for status in results)
        assert len(results) == 5


class TestRAGQuestionPersistence:
    """Tests for async question generation via Celery tasks"""

    @pytest.fixture(autouse=True)
    def ensure_rag_router(self):
        """Ensure the RAG router is registered"""
        import api.rag_exams as rag_module

        route_paths = [r.path for r in app.routes]
        if "/api/v1/rag/generate-exam" not in route_paths:
            app.include_router(rag_module.router)

    @pytest.fixture
    def sample_rag_response(self):
        context = Mock()
        context.query = "Test Topic"
        context.retrieved_chunks = []
        context.total_similarity_score = 1.5
        context.source_documents = [{"id": 1, "filename": "test.txt", "chunks_used": 2}]
        context.context_length = 150

        q1 = Mock()
        q1.question_text = "Was ist Unit Testing?"
        q1.question_type = "single_choice"
        q1.options = ["A) Spass", "B) Qualitaet", "C) Zeitverschwendung", "D) Kunst"]
        q1.correct_answer = "B"
        q1.explanation = "Unit Testing sichert Qualitaet"
        q1.difficulty = "medium"
        q1.source_chunks = ["chunk_1"]
        q1.source_documents = ["test.txt"]
        q1.confidence_score = 0.85

        q2 = Mock()
        q2.question_text = "Erklaeren Sie TDD."
        q2.question_type = "open_ended"
        q2.options = None
        q2.correct_answer = "TDD ist test-getriebene Entwicklung..."
        q2.explanation = "Vollstaendigkeit und Verstaendnis"
        q2.difficulty = "medium"
        q2.source_chunks = ["chunk_2"]
        q2.source_documents = ["test.txt"]
        q2.confidence_score = 0.78

        response = Mock()
        response.exam_id = "persist_test_exam_001"
        response.topic = "Test Topic"
        response.questions = [q1, q2]
        response.context_summary = context
        response.generation_time = 2.5
        response.quality_metrics = {"total_questions": 2, "average_confidence": 0.815}
        return response

    def test_generate_exam_returns_task_id(
        self, auth_client, mock_db, sample_rag_response
    ):
        """Generate-exam endpoint now returns task_id for async processing"""
        with (
            patch("api.rag_exams.document_service") as mock_doc_svc,
            patch("api.rag_exams.generate_questions_task") as mock_task,
            patch("api.rag_exams.QuestionGenerationJob") as mock_job_cls,
            patch("utils.tenant_utils.SubscriptionLimits"),
        ):
            # Owned by the auth user (id 42) → visible (TF-354 filter)
            mock_doc_svc.get_document_by_id.return_value = Mock(
                status=DocumentStatus.PROCESSED,
                institution_id=1,
                user_id=42,
                managed_by=None,
            )
            mock_task.apply_async.return_value = MagicMock()
            mock_job_cls.return_value = MagicMock()

            response = auth_client.post(
                "/api/v1/rag/generate-exam",
                json={"topic": "Test Topic", "document_ids": [1], "question_count": 2},
            )

        assert response.status_code == 200, (
            f"Expected 200, got {response.status_code}: {response.json()}"
        )
        data = response.json()
        assert "task_id" in data
        assert "message" in data

    def test_generate_exam_starts_async_task(self, auth_client, sample_rag_response):
        """Generate-exam endpoint starts a Celery task for async generation"""
        with (
            patch("api.rag_exams.document_service") as mock_doc_svc,
            patch("api.rag_exams.generate_questions_task") as mock_task,
            patch("api.rag_exams.QuestionGenerationJob") as mock_job_cls,
            patch("utils.tenant_utils.SubscriptionLimits"),
        ):
            # Owned by the auth user (id 42) → visible (TF-354 filter)
            mock_doc_svc.get_document_by_id.return_value = Mock(
                status=DocumentStatus.PROCESSED,
                institution_id=1,
                user_id=42,
                managed_by=None,
            )
            mock_task.apply_async.return_value = MagicMock()
            mock_job_cls.return_value = MagicMock()

            response = auth_client.post(
                "/api/v1/rag/generate-exam",
                json={"topic": "Test Topic", "document_ids": [1], "question_count": 2},
            )

        assert response.status_code == 200, (
            f"Expected 200, got {response.status_code}: {response.json()}"
        )
        data = response.json()
        assert "task_id" in data
        assert "message" in data
        mock_task.apply_async.assert_called_once()
