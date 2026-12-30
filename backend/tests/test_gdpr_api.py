"""
Tests für GDPR Compliance API Endpoints (TF-745)

Smoke-Tests für Router-Registrierung + echte HTTP-Flow-Regressionstests für
alle vier Endpunkte. Vor TF-745 lieferten /export-data, /request-deletion,
/cancel-deletion und /delete-account-now durchgehend HTTP 500, weil
``audit_service.log_action`` fälschlich mit ``await`` und dem falschen
Kwarg-Namen ``details=`` statt ``additional_data=`` aufgerufen wurde
(``AuditService.log_action`` ist eine synchrone ``@staticmethod``).
"""

from unittest.mock import patch

from sqlalchemy import text

import pytest
from fastapi.testclient import TestClient

from api.gdpr import _missing_sections
from database import get_db
from main import app
from models.auth import AuditLog, Institution, User, UserStatus
from models.question_version import QuestionVersion
from tests.conftest import login_headers as _login_headers
from services.question_version_service import create_question, create_version
from services.translation_service import t

client = TestClient(app)


class TestGDPREndpoints:
    """Test GDPR API Endpoints"""

    def test_gdpr_module_imports(self):
        """Test that GDPR module can be imported"""
        try:
            from api import gdpr

            assert gdpr.router is not None
            assert gdpr.router.prefix == "/api/v1/gdpr"
        except ImportError as e:
            pytest.fail(f"Failed to import GDPR module: {e}")

    def test_gdpr_router_has_routes(self):
        """Test that GDPR router has routes defined"""
        from api import gdpr

        # Check that router has routes
        assert len(gdpr.router.routes) > 0

        # Check for expected routes (with full prefix)
        route_paths = [route.path for route in gdpr.router.routes]
        assert "/api/v1/gdpr/export-data" in route_paths
        assert "/api/v1/gdpr/request-deletion" in route_paths
        assert "/api/v1/gdpr/cancel-deletion" in route_paths
        assert "/api/v1/gdpr/delete-account-now" in route_paths

    def test_gdpr_endpoints_require_authentication(self):
        """Test that GDPR endpoints are protected"""
        from api import gdpr

        # All routes should require authentication (have dependencies)
        for route in gdpr.router.routes:
            # Check if route has dependencies (authentication)
            if hasattr(route, "dependant"):
                # Routes with dependencies are protected
                assert route.dependant is not None


# ============================================================================
# HTTP-Flow-Regressionstests (TF-745)
# ============================================================================


@pytest.fixture(scope="function")
def db(test_db):
    institution = Institution(
        name="GDPR API Test Institution",
        slug="gdpr-api-test-institution",
        subscription_tier="free",
        max_users=10,
        max_documents=100,
        max_questions_per_month=500,
    )
    test_db.add(institution)
    test_db.commit()
    yield test_db


@pytest.fixture(scope="function")
def test_client(db):
    def override_get_db():
        try:
            yield db
        finally:
            pass

    from api import auth, gdpr

    app.include_router(auth.router)
    app.include_router(gdpr.router)
    app.dependency_overrides[get_db] = override_get_db
    api_client = TestClient(app)
    yield api_client
    app.dependency_overrides.clear()


@pytest.fixture
def gdpr_test_user(db):
    institution = db.query(Institution).first()
    user = User(
        email="gdpr-flow@gdpr-api-test-institution.ch",
        first_name="GDPR",
        last_name="Flow",
        institution_id=institution.id,
        status=UserStatus.ACTIVE.value,
        is_superuser=False,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@pytest.fixture
def linked_gdpr_user(gdpr_test_user, db):
    """Konto mit ``zitadel_sub``: Voraussetzung für einen Löschantrag."""
    gdpr_test_user.zitadel_sub = "sub-gdpr-linked"
    db.commit()
    return gdpr_test_user


@pytest.fixture(autouse=True)
def _zitadel_delete_mocked():
    """Zitadel-Löschung mocken: das Test-Konto hat eine ``zitadel_sub``."""
    with patch("services.gdpr_deletion_service.delete_zitadel_user", return_value=True):
        yield


def test_export_data_returns_200(test_client, gdpr_test_user):
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert data["data"]["user_profile"]["email"] == gdpr_test_user.email


def test_export_data_includes_zitadel_profile(test_client, test_db, gdpr_test_user):
    from unittest.mock import patch

    gdpr_test_user.zitadel_sub = "sub-export"
    test_db.commit()
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    with patch("api.gdpr.fetch_zitadel_profile", return_value={"userId": "sub-export"}):
        response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    assert response.status_code == 200
    assert response.json()["data"]["zitadel_profile"] == {"userId": "sub-export"}


def test_export_data_marks_zitadel_profile_unavailable_on_error(
    test_client, test_db, gdpr_test_user
):
    from unittest.mock import patch

    gdpr_test_user.zitadel_sub = "sub-export-down"
    test_db.commit()
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    with patch("api.gdpr.fetch_zitadel_profile", side_effect=ConnectionError("down")):
        response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    assert response.status_code == 200
    assert response.json()["data"]["zitadel_profile"] == {
        "status": "unavailable",
        "reason": "temporarily_unavailable",
    }
    _assert_export_audit_marker(test_db, gdpr_test_user.id, ["zitadel_profile"])


def test_request_deletion_returns_200_and_sets_schedule(test_client, linked_gdpr_user):
    headers = _login_headers(test_client, linked_gdpr_user.email, "testpassword123")

    response = test_client.post("/api/v1/gdpr/request-deletion", headers=headers)

    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert data["grace_period_days"] == 30
    assert "deletion_date" in data


def test_request_deletion_twice_returns_400(test_client, linked_gdpr_user):
    headers = _login_headers(test_client, linked_gdpr_user.email, "testpassword123")

    first = test_client.post("/api/v1/gdpr/request-deletion", headers=headers)
    assert first.status_code == 200

    second = test_client.post("/api/v1/gdpr/request-deletion", headers=headers)
    assert second.status_code == 400


# Im Runbook als Suchbegriff für den Betrieb dokumentiert.
REFUSAL_MARKER = "Account deletion refused (missing zitadel_sub)"


def _assert_refused_without_sub(response, db, user_id, action):
    assert response.status_code == 409
    body = response.json()
    assert body["error_code"] == "gdpr_deletion_account_not_linked"
    assert body["detail"] == t("gdpr_deletion_account_not_linked", "fr")

    db.expire_all()
    assert db.get(User, user_id) is not None
    entry = db.query(AuditLog).filter_by(user_id=user_id, action=action).one()
    assert entry.status == "failure"
    assert entry.error_message == "Account has no zitadel_sub"
    assert entry.resource_id == str(user_id)


@pytest.mark.parametrize("sub", [None, ""])
def test_request_deletion_without_sub_is_refused(test_client, gdpr_test_user, db, sub):
    """Ohne ``zitadel_sub`` wird keine Löschung zugesagt, die nie läuft."""
    gdpr_test_user.zitadel_sub = sub
    gdpr_test_user.preferred_language = "fr"
    db.commit()
    user_id = gdpr_test_user.id
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    with patch("api.gdpr.logger") as log:
        response = test_client.post("/api/v1/gdpr/request-deletion", headers=headers)

    _assert_refused_without_sub(response, db, user_id, "deletion_requested")
    assert REFUSAL_MARKER in log.critical.call_args.args[0]
    user = db.get(User, user_id)
    assert user.deletion_requested_at is None
    assert user.scheduled_deletion_date is None


def test_request_deletion_without_sub_wins_over_already_pending(
    test_client, gdpr_test_user, db
):
    """Ein Altantrag ohne ``zitadel_sub`` erhält den eindeutigen Fehler und
    bleibt für den Sweep vorgemerkt."""
    from datetime import datetime, timedelta, timezone

    gdpr_test_user.deletion_requested_at = datetime.now(timezone.utc)
    gdpr_test_user.scheduled_deletion_date = datetime.now(timezone.utc) + timedelta(
        days=30
    )
    db.commit()
    user_id = gdpr_test_user.id
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    response = test_client.post("/api/v1/gdpr/request-deletion", headers=headers)

    assert response.status_code == 409
    assert response.json()["error_code"] == "gdpr_deletion_account_not_linked"
    db.expire_all()
    user = db.get(User, user_id)
    assert user.deletion_requested_at is not None
    assert user.scheduled_deletion_date is not None


def test_refusal_without_sub_survives_failed_audit_write(test_client, gdpr_test_user):
    """Scheitert der Audit-Eintrag, bleibt es beim 409 und das Log meldet beides."""
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    with (
        patch("api.gdpr.AuditService.log_action", return_value=None),
        patch("api.gdpr.logger") as log,
    ):
        response = test_client.post("/api/v1/gdpr/request-deletion", headers=headers)

    assert response.status_code == 409
    assert REFUSAL_MARKER in log.critical.call_args.args[0]
    assert "could not be written" in log.error.call_args.args[0]


def test_cancel_deletion_returns_200(test_client, linked_gdpr_user):
    headers = _login_headers(test_client, linked_gdpr_user.email, "testpassword123")
    test_client.post("/api/v1/gdpr/request-deletion", headers=headers)

    response = test_client.post("/api/v1/gdpr/cancel-deletion", headers=headers)

    assert response.status_code == 200
    assert response.json()["success"] is True


def test_gdpr_requests_log_the_user_id_instead_of_the_email(
    test_client, linked_gdpr_user
):
    """Die Logs überdauern die Löschung des Kontos (EXAMCRAFT-304)."""
    user_id, email = linked_gdpr_user.id, linked_gdpr_user.email
    headers = _login_headers(test_client, email, "testpassword123")
    with patch("api.gdpr.logger") as log:
        for method, path in [
            ("GET", "/api/v1/gdpr/export-data"),
            ("POST", "/api/v1/gdpr/request-deletion"),
            ("POST", "/api/v1/gdpr/cancel-deletion"),
        ]:
            log.reset_mock()
            response = test_client.request(method, path, headers=headers)
            assert response.status_code == 200
            assert str(user_id) in log.info.call_args_list[0].args[0]
            assert email not in repr(log.mock_calls)


def test_cancel_deletion_without_pending_returns_400(test_client, gdpr_test_user):
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    response = test_client.post("/api/v1/gdpr/cancel-deletion", headers=headers)

    assert response.status_code == 400


def _fresh_login_headers(db, user) -> dict:
    """Session whose IdP login is fresh (``authenticated_at`` = now), as the
    OIDC callback records it; ``login_headers`` creates one without."""
    from datetime import datetime, timezone

    from services import session_service

    token, _row = session_service.create_session(
        db, user.id, authenticated_at=datetime.now(timezone.utc)
    )
    return {"Cookie": f"{session_service.SESSION_COOKIE_NAME}={token}"}


def test_delete_account_now_stale_login_requires_reauth(
    test_client, gdpr_test_user, db
):
    """Ohne frischen IdP-Login (Ersatz der früheren Passwort-Bestätigung): 403,
    das Konto bleibt bestehen."""
    gdpr_test_user.zitadel_sub = "sub-gdpr-stale"
    db.commit()
    headers = _login_headers(test_client, gdpr_test_user.email)
    user_id = gdpr_test_user.id

    response = test_client.request(
        "DELETE", "/api/v1/gdpr/delete-account-now", headers=headers
    )

    assert response.status_code == 403
    assert response.json()["error_code"] == "auth_reauth_required"
    db.expire_all()
    assert db.get(User, user_id) is not None


def test_delete_account_now_old_login_requires_reauth_and_is_audited(
    test_client, gdpr_test_user, db
):
    """Ein IdP-Login älter als REAUTH_MAX_AGE reicht nicht (nicht nur ``None``);
    die Ablehnung wird als Failure im Audit-Log festgehalten."""
    from datetime import datetime, timedelta, timezone

    from services import session_service

    gdpr_test_user.zitadel_sub = "sub-gdpr-old"
    db.commit()
    user_id = gdpr_test_user.id
    token, _row = session_service.create_session(
        db,
        user_id,
        authenticated_at=datetime.now(timezone.utc)
        - session_service.REAUTH_MAX_AGE
        - timedelta(minutes=1),
    )
    headers = {"Cookie": f"{session_service.SESSION_COOKIE_NAME}={token}"}

    response = test_client.request(
        "DELETE", "/api/v1/gdpr/delete-account-now", headers=headers
    )

    assert response.status_code == 403
    assert response.json()["error_code"] == "auth_reauth_required"
    db.expire_all()
    assert db.get(User, user_id) is not None
    entry = (
        db.query(AuditLog)
        .filter(
            AuditLog.user_id == user_id,
            AuditLog.action == "account_deleted_immediately",
        )
        .first()
    )
    assert entry is not None
    assert entry.status == "failure"
    assert "login too old" in entry.error_message


def test_delete_account_now_success(test_client, gdpr_test_user, db):
    gdpr_test_user.zitadel_sub = "sub-gdpr-flow"
    db.commit()
    headers = _fresh_login_headers(db, gdpr_test_user)
    user_id = gdpr_test_user.id

    response = test_client.request(
        "DELETE",
        "/api/v1/gdpr/delete-account-now",
        headers=headers,
    )

    assert response.status_code == 200
    assert response.json()["success"] is True

    db.expire_all()
    assert db.get(User, user_id) is None


def test_delete_account_now_without_sub_is_refused(test_client, gdpr_test_user, db):
    """Der Fehler kommt vor der Anmeldeprüfung: ohne ``zitadel_sub`` ist keine
    frische Anmeldung möglich, ``auth_reauth_required`` wäre eine Sackgasse."""
    gdpr_test_user.zitadel_sub = None
    gdpr_test_user.preferred_language = "fr"
    db.commit()
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")
    user_id = gdpr_test_user.id

    with patch("api.gdpr.logger") as log:
        response = test_client.request(
            "DELETE",
            "/api/v1/gdpr/delete-account-now",
            headers=headers,
        )

    _assert_refused_without_sub(response, db, user_id, "account_deleted_immediately")
    assert REFUSAL_MARKER in log.critical.call_args.args[0]


def test_delete_account_now_missing_sub_from_service_is_refused(
    test_client, linked_gdpr_user, db
):
    """Meldet erst der Löschservice die fehlende ``zitadel_sub``, gilt derselbe
    Fehler statt des Zitadel-Ausfall-Zweigs."""
    from services.zitadel_user_service import ZitadelMissingSubError

    linked_gdpr_user.preferred_language = "fr"
    db.commit()
    headers = _fresh_login_headers(db, linked_gdpr_user)
    user_id = linked_gdpr_user.id

    with patch(
        "api.gdpr.delete_user_and_gdpr_data", side_effect=ZitadelMissingSubError("x")
    ):
        response = test_client.delete(
            "/api/v1/gdpr/delete-account-now", headers=headers
        )

    _assert_refused_without_sub(response, db, user_id, "account_deleted_immediately")


def test_delete_account_now_returns_500_when_fail_closed_audit_log_fails(
    test_client, gdpr_test_user, db
):
    """Der Fail-Closed-`RuntimeError` aus `delete_user_and_gdpr_data`
    (Audit-Log-Schreibfehler) muss über den echten HTTP-Endpoint als 500
    ankommen — UND der User darf dabei nicht gelöscht werden.

    Patcht bewusst ``services.gdpr_deletion_service.AuditService.log_action``
    (löst den echten Fail-Closed-Pfad aus), NICHT
    ``api.gdpr.delete_user_and_gdpr_data``. Historischer Grund (bis TF-660):
    `main.py` lud `api/gdpr.py` zusätzlich als zweites, nie in `sys.modules`
    registriertes Modulobjekt (`core_api_gdpr`) und registrierte dessen
    Router — welches Modulobjekt die Route bediente, hing von der
    Testreihenfolge ab, und ein danebengreifender Patch hätte hier lautlos
    eine ECHTE Kontolöschung ausgelöst. Seit TF-660 lädt `main.py` die
    `api/`-Module unter ihrem kanonischen Namen, es gibt also nur noch eine
    Instanz. Der Patch bleibt trotzdem auf dem Service: er trifft den echten
    Fail-Closed-Pfad statt ihn wegzumocken, und der Preis eines Fehlgriffs
    wäre hier besonders hoch."""
    gdpr_test_user.zitadel_sub = "sub-gdpr-failclosed"
    db.commit()
    headers = _fresh_login_headers(db, gdpr_test_user)
    user_id = gdpr_test_user.id

    with patch(
        "services.gdpr_deletion_service.AuditService.log_action",
        return_value=None,
    ):
        response = test_client.request(
            "DELETE",
            "/api/v1/gdpr/delete-account-now",
            headers=headers,
        )

    assert response.status_code == 500

    db.expire_all()
    assert db.get(User, user_id) is not None

    db.expire_all()
    assert db.get(User, user_id) is not None


# ============================================================================
# Generischer-Exception-Fallback pro Endpoint (TF-389 — bisher ungetestet)
# ============================================================================


def _assert_export_audit_marker(db, user_id, missing):
    """EXAMCRAFT-253: the data_export entry marks a partial export and names
    the missing sections (names only, no content)."""
    import json

    entry = (
        db.query(AuditLog)
        .filter(AuditLog.user_id == user_id, AuditLog.action == "data_export")
        .one()
    )
    audit_data = json.loads(entry.additional_data)
    assert audit_data["complete"] is False
    assert audit_data["missing_sections"] == missing


def test_export_data_continues_when_question_export_fails(
    test_client, gdpr_test_user, db, monkeypatch
):
    """Der Fragen-Export ist ein separat abgefangener Teilschritt (nicht der
    äussere 500-Handler): schlägt er fehl, liefert /export-data trotzdem 200
    und nennt im Abschnitt `questions` den Grund (wie beim Zitadel-Teil),
    statt den ganzen Export platzen zu lassen."""
    from models.question_review import QuestionReview

    real_query = db.query

    def failing_query(model, *args, **kwargs):
        if model is QuestionReview:
            # A real DB error aborts the Postgres transaction; without the
            # rollback in the export, every following query would fail.
            db.execute(text("SELECT 1/0"))
        return real_query(model, *args, **kwargs)

    monkeypatch.setattr(db, "query", failing_query)
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    import api.gdpr as gdpr_module

    with patch.object(gdpr_module.logger, "error") as mock_error:
        response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    assert response.status_code == 200
    assert response.json()["data"]["questions"] == {
        "status": "unavailable",
        "reason": "export_failed",
    }
    # The failure must actually be observable (Sentry only forwards ERROR+,
    # see main.py's Sentry setup) — not silently swallowed as a warning.
    # caplog is unreliable in the full suite (propagation gets disabled by
    # another test), so patch the module logger directly instead.
    mock_error.assert_called_once()
    assert mock_error.call_args.kwargs.get("exc_info") is True
    # The export continues after the failure and is still audited.
    monkeypatch.undo()
    _assert_export_audit_marker(db, gdpr_test_user.id, ["questions"])


def test_export_data_includes_questions_and_documents(test_client, gdpr_test_user, db):
    """Regression (EXAMCRAFT-249): der Export las `q.status` statt
    `review_status` (AttributeError, vom breiten except verschluckt) und im
    Dokument-Abschnitt `upload_date`/`metadata` statt `created_at`/
    `doc_metadata`. Alle bisherigen Tests liefen ohne Fragen und Dokumente."""
    from models.document import Document, DocumentStatus

    question = create_question(
        db,
        content={
            "question_text": "Was ist ein Export?",
            "question_type": "single_choice",
            "difficulty": "medium",
            "topic": "DSGVO",
        },
        institution_id=gdpr_test_user.institution_id,
        created_by=gdpr_test_user.id,
        review_status="approved",
    )
    document = Document(
        filename="skript.pdf",
        original_filename="skript.pdf",
        file_path="/tmp/skript.pdf",
        file_size=10,
        mime_type="application/pdf",
        status=DocumentStatus.UPLOADED,
        user_id=gdpr_test_user.id,
        doc_metadata={"title": "Skript"},
    )
    db.add_all([question, document])
    db.commit()
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    assert response.status_code == 200
    data = response.json()["data"]
    assert [v["question_text"] for q in data["questions"] for v in q["versions"]] == [
        "Was ist ein Export?"
    ]
    assert data["questions"][0]["status"] == "approved"
    assert len(data["documents"]) == 1
    assert data["documents"][0]["status"] == DocumentStatus.UPLOADED.value
    assert data["documents"][0]["title"] == "Skript"
    assert data["documents"][0]["metadata"] == {"title": "Skript"}
    assert data["documents"][0]["upload_date"] is not None


def test_export_data_excludes_other_users_data(test_client, gdpr_test_user, db):
    """Der Export darf keine Fragen oder Dokumente anderer Nutzer enthalten."""
    from models.document import Document, DocumentStatus

    other = User(
        email="other@gdpr-api-test-institution.ch",
        first_name="Other",
        last_name="User",
        institution_id=gdpr_test_user.institution_id,
        status=UserStatus.ACTIVE.value,
    )
    db.add(other)
    db.commit()
    db.add_all(
        [
            create_question(
                db,
                content={
                    "question_text": "Fremde Frage",
                    "question_type": "single_choice",
                    "difficulty": "medium",
                    "topic": "DSGVO",
                },
                institution_id=other.institution_id,
                created_by=other.id,
            ),
            Document(
                filename="fremd.pdf",
                original_filename="fremd.pdf",
                file_path="/tmp/fremd.pdf",
                file_size=10,
                mime_type="application/pdf",
                status=DocumentStatus.UPLOADED,
                user_id=other.id,
            ),
        ]
    )
    db.commit()
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    data = test_client.get("/api/v1/gdpr/export-data", headers=headers).json()["data"]

    assert data["questions"] == []
    assert data["documents"] == []


# --- Fragenversionen im Export (EXAMCRAFT-382) ---

VERSION_KEYS = {
    "version_number",
    "is_effective",
    "question_text",
    "question_type",
    "options",
    "correct_answer",
    "explanation",
    "difficulty",
    "topic",
    "status",
    "created_at",
}
OWN_QUESTION_KEYS = {
    "id",
    "is_own_question",
    "created_at",
    "status",
    "versions",
    "omitted_versions",
}


@pytest.fixture
def other_user(db, gdpr_test_user):
    user = User(
        email="other-author@gdpr-api-test-institution.ch",
        first_name="Fremde",
        last_name="Person",
        institution_id=gdpr_test_user.institution_id,
        status=UserStatus.ACTIVE.value,
    )
    db.add(user)
    db.commit()
    return user


def _approved_question(db, author, text_v1):
    question = create_question(
        db,
        content={
            "question_text": text_v1,
            "question_type": "single_choice",
            "options": ["A", "B"],
            "correct_answer": "A",
            "explanation": "Weil A stimmt.",
            "difficulty": "medium",
            "topic": "DSGVO",
        },
        institution_id=author.institution_id,
        created_by=author.id,
        review_status="approved",
    )
    db.commit()
    return question


def _export_questions(test_client, user):
    headers = _login_headers(test_client, user.email, "testpassword123")
    response = test_client.get("/api/v1/gdpr/export-data", headers=headers)
    assert response.status_code == 200
    return response.json()["data"]["questions"]


def test_export_data_contains_all_own_versions_in_order(
    test_client, gdpr_test_user, db
):
    question = _approved_question(db, gdpr_test_user, "Text v1")
    create_version(db, question, gdpr_test_user, updates={"question_text": "Text v2"})
    db.commit()

    [exported] = _export_questions(test_client, gdpr_test_user)

    assert set(exported) == OWN_QUESTION_KEYS
    assert exported["is_own_question"] is True
    assert exported["omitted_versions"] is None
    v1, v2 = exported["versions"]
    assert set(v1) == set(v2) == VERSION_KEYS
    assert v1.pop("created_at") is not None
    assert v1 == {
        "version_number": 1,
        "is_effective": True,
        "question_text": "Text v1",
        "question_type": "single_choice",
        "options": ["A", "B"],
        "correct_answer": "A",
        "explanation": "Weil A stimmt.",
        "difficulty": "medium",
        "topic": "DSGVO",
        "status": "approved",
    }
    # Die offene Version 2 ist neuer, wirksam bleibt die freigegebene.
    assert (v2["version_number"], v2["is_effective"]) == (2, False)
    assert (v2["question_text"], v2["status"]) == ("Text v2", "pending")


@pytest.mark.parametrize("author_deleted", [False, True])
@pytest.mark.parametrize("foreign_is_effective", [False, True])
def test_export_data_omits_foreign_version_of_own_question(
    test_client, gdpr_test_user, other_user, db, foreign_is_effective, author_deleted
):
    """Auch ohne ``created_by`` (Konto gelöscht) gilt die Version als fremd."""
    question = _approved_question(db, gdpr_test_user, "Eigener Text")
    version = create_version(
        db, question, other_user, updates={"question_text": "Fremder Text"}
    )
    if foreign_is_effective:
        version.review_status = "approved"
        question.current_approved_version_id = version.id
    if author_deleted:
        version.created_by = None
    db.commit()

    [exported] = _export_questions(test_client, gdpr_test_user)

    assert set(exported) == OWN_QUESTION_KEYS
    assert exported["id"] == question.id
    assert exported["status"] == "approved"
    assert exported["created_at"] is not None
    assert [(v["question_text"], v["is_effective"]) for v in exported["versions"]] == [
        ("Eigener Text", not foreign_is_effective)
    ]
    assert exported["omitted_versions"] == {
        "count": 1,
        "reason": "not_created_by_you",
        "includes_effective_version": foreign_is_effective,
    }


def test_export_data_mixed_authorship_keeps_all_own_versions_in_order(
    test_client, gdpr_test_user, other_user, db
):
    """Eigene und fremde Versionen im Wechsel, absichtlich in umgekehrter
    Reihenfolge eingefügt: massgebend ist ``version_number``."""
    question = _approved_question(db, gdpr_test_user, "Text v1")
    for number, author in (
        (5, gdpr_test_user),
        (4, other_user),
        (3, gdpr_test_user),
        (2, other_user),
    ):
        db.add(
            QuestionVersion(
                question_id=question.id,
                version_number=number,
                question_text=f"Text v{number}",
                question_type="single_choice",
                difficulty="medium",
                topic="DSGVO",
                created_by=author.id,
                review_status="rejected",
            )
        )
        db.flush()
    db.commit()
    db.expire_all()

    [exported] = _export_questions(test_client, gdpr_test_user)

    assert [
        (v["version_number"], v["question_text"]) for v in exported["versions"]
    ] == [
        (1, "Text v1"),
        (3, "Text v3"),
        (5, "Text v5"),
    ]
    assert exported["omitted_versions"]["count"] == 2


def test_export_data_orders_own_and_foreign_questions_by_id(
    test_client, gdpr_test_user, other_user, db
):
    foreign = _approved_question(db, other_user, "Fremd")
    create_version(db, foreign, gdpr_test_user)
    own = [_approved_question(db, gdpr_test_user, f"Eigen {i}") for i in range(2)]
    # Ein UPDATE verschiebt die Zeile physisch ans Tabellenende.
    foreign.archive_reason = "Test"
    db.commit()
    expected = sorted([foreign.id, *(q.id for q in own)])

    exported = _export_questions(test_client, gdpr_test_user)

    assert [q["id"] for q in exported] == expected


def test_export_data_marks_questions_when_serialisation_fails(
    test_client, gdpr_test_user, db
):
    _approved_question(db, gdpr_test_user, "Text")

    with patch("api.gdpr._export_question", side_effect=LookupError("no version")):
        exported = _export_questions(test_client, gdpr_test_user)

    assert exported == {"status": "unavailable", "reason": "export_failed"}
    _assert_export_audit_marker(db, gdpr_test_user.id, ["questions"])


@pytest.mark.parametrize("own_is_effective", [False, True])
def test_export_data_contains_own_version_of_foreign_question(
    test_client, gdpr_test_user, other_user, db, own_is_effective
):
    question = _approved_question(db, other_user, "Fremder Text")
    version = create_version(
        db, question, gdpr_test_user, updates={"question_text": "Eigener Text"}
    )
    version.reviewed_by = other_user.id
    if own_is_effective:
        version.review_status = "approved"
        question.current_approved_version_id = version.id
    db.commit()

    [exported] = _export_questions(test_client, gdpr_test_user)

    # Exakte Schlüssel: keine Personen-Kennungen, von der fremden Frage nur die id.
    assert set(exported) == {"id", "is_own_question", "versions"}
    assert exported["is_own_question"] is False
    [own] = exported["versions"]
    assert set(own) == VERSION_KEYS
    assert (own["version_number"], own["question_text"]) == (2, "Eigener Text")
    assert own["is_effective"] is own_is_effective
    assert own["status"] == ("approved" if own_is_effective else "pending")


def test_export_data_loads_versions_without_query_per_question(gdpr_test_user, db):
    from sqlalchemy import event

    from api.gdpr import _collect_db_sections

    user_id = gdpr_test_user.id

    def count_queries():
        db.expunge_all()
        statements = []

        def record(conn, cursor, statement, *args):
            statements.append(statement)

        bind = db.connection()
        event.listen(bind, "before_cursor_execute", record)
        try:
            sections = _collect_db_sections(db, user_id)
        finally:
            event.remove(bind, "before_cursor_execute", record)
        return len(sections["questions"]), len(statements)

    _approved_question(db, gdpr_test_user, "Frage 0")
    count_one, queries_one = count_queries()
    author = db.get(User, user_id)
    for i in range(1, 5):
        _approved_question(db, author, f"Frage {i}")
    count_many, queries_many = count_queries()

    assert (count_one, count_many) == (1, 5)
    assert queries_one > 0
    assert queries_many == queries_one


def test_export_data_returns_500_on_unexpected_error(
    test_client, gdpr_test_user, monkeypatch
):
    import api.gdpr as gdpr_module

    # Login itself calls AuditService.log_action, so patch only after
    # authenticating — otherwise the login call fails instead of export-data.
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")
    monkeypatch.setattr(
        gdpr_module.AuditService,
        "log_action",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("audit boom")),
    )

    response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    assert response.status_code == 500
    assert response.json()["error_code"] == "gdpr_export_failed"


def test_request_deletion_returns_500_on_unexpected_error(
    test_client, linked_gdpr_user, db, monkeypatch
):
    # Login itself calls db.commit(), so patch only after authenticating.
    headers = _login_headers(test_client, linked_gdpr_user.email, "testpassword123")

    def failing_commit():
        raise RuntimeError("commit boom")

    monkeypatch.setattr(db, "commit", failing_commit)

    response = test_client.post("/api/v1/gdpr/request-deletion", headers=headers)

    assert response.status_code == 500
    assert response.json()["error_code"] == "gdpr_deletion_request_failed"


def test_cancel_deletion_returns_500_on_unexpected_error(
    test_client, linked_gdpr_user, db, monkeypatch
):
    headers = _login_headers(test_client, linked_gdpr_user.email, "testpassword123")
    test_client.post("/api/v1/gdpr/request-deletion", headers=headers)

    def failing_commit():
        raise RuntimeError("commit boom")

    monkeypatch.setattr(db, "commit", failing_commit)

    response = test_client.post("/api/v1/gdpr/cancel-deletion", headers=headers)

    assert response.status_code == 500
    assert response.json()["error_code"] == "gdpr_cancellation_failed"


def test_delete_account_now_returns_500_on_unexpected_non_runtime_error(
    test_client, linked_gdpr_user, db, monkeypatch
):
    """Der generische `except Exception`-Fallback (nicht der Fail-Closed-
    RuntimeError-Pfad, siehe test_delete_account_now_returns_500_when_fail_closed_audit_log_fails
    oben) wird durch einen andersartigen Fehler in
    `delete_user_and_gdpr_data` selbst ausgelöst."""
    import api.gdpr as gdpr_module

    monkeypatch.setattr(
        gdpr_module,
        "delete_user_and_gdpr_data",
        lambda *a, **k: (_ for _ in ()).throw(ValueError("unexpected boom")),
    )
    headers = _fresh_login_headers(db, linked_gdpr_user)

    response = test_client.request(
        "DELETE",
        "/api/v1/gdpr/delete-account-now",
        headers=headers,
    )

    assert response.status_code == 500
    assert response.json()["error_code"] == "gdpr_deletion_failed"


@pytest.mark.parametrize("error_cls", ["ZitadelError", "ZitadelTransientError"])
def test_delete_account_now_zitadel_failure_keeps_user(
    test_client, test_db, gdpr_test_user, error_cls
):
    from unittest.mock import patch

    from services import zitadel_user_service

    gdpr_test_user.zitadel_sub = "sub-del-fail"
    test_db.commit()
    user_id = gdpr_test_user.id
    headers = _fresh_login_headers(test_db, gdpr_test_user)

    with patch(
        "services.gdpr_deletion_service.delete_zitadel_user",
        side_effect=getattr(zitadel_user_service, error_cls)("boom"),
    ):
        response = test_client.delete(
            "/api/v1/gdpr/delete-account-now",
            headers=headers,
        )

    assert response.status_code == 500
    assert response.json()["error_code"] == "gdpr_deletion_failed"
    test_db.expire_all()
    assert test_db.get(User, user_id) is not None


def test_export_data_without_sub_states_reason(test_client, gdpr_test_user, db):
    from unittest.mock import patch

    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    with patch("api.gdpr.fetch_zitadel_profile") as fetch:
        response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    fetch.assert_not_called()
    assert response.json()["data"]["zitadel_profile"] == {
        "status": "not_available",
        "reason": "no_profile",
    }
    # EXAMCRAFT-253: "not_available" is no failure, so the export stays complete.
    import json

    entry = (
        db.query(AuditLog)
        .filter(AuditLog.user_id == gdpr_test_user.id, AuditLog.action == "data_export")
        .one()
    )
    audit_data = json.loads(entry.additional_data)
    assert audit_data["complete"] is True
    assert audit_data["missing_sections"] == []


def test_export_data_zitadel_config_error_states_reason(
    test_client, test_db, gdpr_test_user
):
    from unittest.mock import patch

    from services.zitadel_user_service import ZitadelError

    gdpr_test_user.zitadel_sub = "sub-export-cfg"
    test_db.commit()
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    with patch("api.gdpr.fetch_zitadel_profile", side_effect=ZitadelError("cfg")):
        response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    assert response.json()["data"]["zitadel_profile"] == {
        "status": "unavailable",
        "reason": "not_configured",
    }


def test_export_data_zitadel_404_states_reason(test_client, test_db, gdpr_test_user):
    from unittest.mock import patch

    gdpr_test_user.zitadel_sub = "sub-export-404"
    test_db.commit()
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    with patch("api.gdpr.fetch_zitadel_profile", return_value=None):
        response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    assert response.json()["data"]["zitadel_profile"] == {
        "status": "not_available",
        "reason": "no_profile",
    }


def test_export_data_includes_own_exams_only(test_client, gdpr_test_user, db):
    """Regression (EXAMCRAFT-250): `exams` blieb im Export immer leer."""
    from models.exam import Exam

    other = User(
        email="other-exams@gdpr-api-test-institution.ch",
        first_name="Other",
        last_name="Exams",
        institution_id=gdpr_test_user.institution_id,
        status=UserStatus.ACTIVE.value,
    )
    db.add(other)
    db.commit()
    db.add_all(
        [
            Exam(
                title="Meine Prüfung",
                course="Datenschutz",
                institution_id=gdpr_test_user.institution_id,
                created_by=gdpr_test_user.id,
            ),
            Exam(
                title="Fremde Prüfung",
                institution_id=other.institution_id,
                created_by=other.id,
            ),
        ]
    )
    db.commit()
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    data = test_client.get("/api/v1/gdpr/export-data", headers=headers).json()["data"]

    assert [e["title"] for e in data["exams"]] == ["Meine Prüfung"]
    assert data["exams"][0]["course"] == "Datenschutz"
    assert data["exams"][0]["visibility"] == "institution"
    assert data["exams"][0]["exam_questions"] == []
    assert data["exams"][0]["archive_reason"] is None


def test_export_data_audit_log_is_not_truncated(test_client, gdpr_test_user, db):
    """Regression (EXAMCRAFT-250): der Audit-Log wurde still auf 1000 Zeilen
    gekappt, der Export war damit unvollständig."""
    db.add_all(
        AuditLog(user_id=gdpr_test_user.id, action="probe", status="success")
        for _ in range(1005)
    )
    db.commit()
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    data = test_client.get("/api/v1/gdpr/export-data", headers=headers).json()["data"]

    assert sum(1 for log in data["activity_logs"] if log["action"] == "probe") == 1005


def test_export_data_continues_when_exam_export_fails(
    test_client, gdpr_test_user, db, monkeypatch
):
    """Der Prüfungs-Export ist wie der Fragen-Export ein separat abgefangener
    Teilschritt: Fehler → 200, Grund im Abschnitt `exams`, Rollback, der
    Audit-Log-Abschnitt und der `data_export`-Audit-Eintrag bleiben erhalten."""
    from models.exam import Exam

    real_query = db.query

    def failing_query(model, *args, **kwargs):
        if model is Exam:
            # A real DB error aborts the Postgres transaction; without the
            # rollback in the export, the following queries would fail too.
            db.execute(text("SELECT 1/0"))
        return real_query(model, *args, **kwargs)

    monkeypatch.setattr(db, "query", failing_query)
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    import api.gdpr as gdpr_module

    with patch.object(gdpr_module.logger, "error") as mock_error:
        response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["exams"] == {"status": "unavailable", "reason": "export_failed"}
    assert isinstance(data["activity_logs"], list)
    mock_error.assert_called_once()
    assert mock_error.call_args.kwargs.get("exc_info") is True
    monkeypatch.undo()
    _assert_export_audit_marker(db, gdpr_test_user.id, ["exams"])


def test_export_data_documents_section_guarded(
    test_client, gdpr_test_user, db, monkeypatch
):
    """EXAMCRAFT-251: ein Fehler im Dokument-Abschnitt führt nicht mehr zum 500,
    sondern nennt den Grund im Abschnitt `documents`."""
    from models.document import Document

    real_query = db.query

    def failing_query(model, *args, **kwargs):
        if model is Document:
            db.execute(text("SELECT 1/0"))
        return real_query(model, *args, **kwargs)

    monkeypatch.setattr(db, "query", failing_query)
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["documents"] == {"status": "unavailable", "reason": "export_failed"}
    assert isinstance(data["activity_logs"], list)
    monkeypatch.undo()
    _assert_export_audit_marker(db, gdpr_test_user.id, ["documents"])


def test_export_data_activity_logs_section_guarded(
    test_client, gdpr_test_user, db, monkeypatch
):
    """EXAMCRAFT-251: auch der Audit-Log-Abschnitt hat einen eigenen Fehlerschutz;
    der `data_export`-Eintrag wird trotzdem geschrieben."""
    real_query = db.query

    def failing_query(model, *args, **kwargs):
        if model is AuditLog:
            db.execute(text("SELECT 1/0"))
        return real_query(model, *args, **kwargs)

    monkeypatch.setattr(db, "query", failing_query)
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    assert response.status_code == 200
    assert response.json()["data"]["activity_logs"] == {
        "status": "unavailable",
        "reason": "export_failed",
    }
    monkeypatch.undo()
    _assert_export_audit_marker(db, gdpr_test_user.id, ["activity_logs"])


def test_export_data_audit_entry_lists_all_missing_sections_sorted(
    test_client, gdpr_test_user, db, monkeypatch
):
    """EXAMCRAFT-253: several failing sections are all named, sorted."""
    from models.document import Document
    from models.exam import Exam

    real_query = db.query

    def failing_query(model, *args, **kwargs):
        if model in (Document, Exam):
            db.execute(text("SELECT 1/0"))
        return real_query(model, *args, **kwargs)

    gdpr_test_user.zitadel_sub = "sub-export-multi"
    db.commit()
    monkeypatch.setattr(db, "query", failing_query)
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    with patch("api.gdpr.fetch_zitadel_profile", side_effect=ConnectionError("down")):
        response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    assert response.status_code == 200
    monkeypatch.undo()
    _assert_export_audit_marker(
        db, gdpr_test_user.id, ["documents", "exams", "zitadel_profile"]
    )


def test_missing_sections_only_counts_unavailable_markers():
    """EXAMCRAFT-253: only dicts with status "unavailable" count as missing."""
    assert _missing_sections(
        {
            "b": {"status": "unavailable", "reason": "export_failed"},
            "a": {"status": "unavailable", "reason": "x"},
            "ok": [],
            "n": 3,
            "profile": {"status": "not_available", "reason": "no_profile"},
            "data": {"id": 1},
        }
    ) == ["a", "b"]
    assert _missing_sections({}) == []


def test_json_size_matches_json_dumps():
    """EXAMCRAFT-251: export_size bleibt identisch zu len(json.dumps(...))."""
    import json

    from api.gdpr import _json_size

    payload = {"a": [1, 2.5, None, True], "b": {"ü": "Größe €"}, "c": []}
    assert _json_size(payload) == len(json.dumps(payload))


def test_export_data_activity_logs_ordered_and_fields_mapped(
    test_client, gdpr_test_user, db
):
    """EXAMCRAFT-251: der gestreamte Audit-Log bleibt nach created_at, id
    sortiert (auch über die yield_per-Batchgrenze) und behält sein Feldformat."""
    from datetime import datetime, timedelta, timezone

    base = datetime(2020, 1, 1, tzinfo=timezone.utc)
    rows = [
        AuditLog(
            user_id=gdpr_test_user.id,
            action=f"ord-{i:04d}",
            status="success",
            created_at=base + timedelta(seconds=i),
            ip_address="203.0.113.7",
            user_agent="pytest-agent",
        )
        for i in range(1100)
    ]
    # In umgekehrter Reihenfolge einfügen, damit die Sortierung nicht zufällig stimmt.
    db.add_all(reversed(rows))
    db.commit()
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    data = test_client.get("/api/v1/gdpr/export-data", headers=headers).json()["data"]

    probes = [log for log in data["activity_logs"] if log["action"].startswith("ord-")]
    assert [log["action"] for log in probes] == [f"ord-{i:04d}" for i in range(1100)]
    assert probes[0] == {
        "action": "ord-0000",
        "timestamp": base.isoformat(),
        "support_access": False,
        "ip_address": "203.0.113.7",
        "user_agent": "pytest-agent",
    }


@pytest.mark.parametrize("ended", [True, False])
@pytest.mark.parametrize("admin_deleted", [False, True])
def test_export_data_hides_address_of_impersonating_admin(
    test_client, gdpr_test_user, db, admin_deleted, ended
):
    """EXAMCRAFT-407: address and browser belong to the admin. That also holds
    after the admin account is deleted, which clears impersonator_user_id."""
    from datetime import datetime, timedelta, timezone

    from models.auth import ImpersonationSession

    admin = User(
        email="gdpr-support@gdpr-api-test-institution.ch",
        first_name="Support",
        last_name="Admin",
        institution_id=gdpr_test_user.institution_id,
        status=UserStatus.ACTIVE.value,
    )
    db.add(admin)
    db.commit()
    start = datetime(2020, 1, 1, tzinfo=timezone.utc)
    db.add(
        ImpersonationSession(
            admin_user_id=admin.id,
            target_user_id=gdpr_test_user.id,
            reason="EXAMCRAFT-407",
            started_at=start,
            ended_at=start + timedelta(minutes=10) if ended else None,
            end_reason="manual" if ended else None,
        )
    )
    for action, minutes, by_admin in [
        ("own-before", -1, False),
        ("support", 5, True),
        ("late", 12, True),
        ("impersonation.end", 11, True),
        ("own-after", 120, False),
    ]:
        db.add(
            AuditLog(
                user_id=gdpr_test_user.id,
                impersonator_user_id=admin.id if by_admin else None,
                action=action,
                status="success",
                created_at=start + timedelta(minutes=minutes),
                ip_address="198.51.100.9" if by_admin else "203.0.113.7",
                user_agent="admin-agent" if by_admin else "own-agent",
            )
        )
    db.commit()
    if admin_deleted:
        db.delete(admin)
        db.commit()
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    assert "198.51.100.9" not in response.text
    assert "admin-agent" not in response.text
    logs = {log["action"]: log for log in response.json()["data"]["activity_logs"]}
    for action in ("support", "late", "impersonation.end"):
        assert logs[action]["support_access"] is True
        assert logs[action]["ip_address"] is None
        assert logs[action]["user_agent"] is None
    for action in ("own-before", "own-after"):
        assert logs[action]["support_access"] is False
        assert logs[action]["ip_address"] == "203.0.113.7"


def test_export_data_keeps_own_address_outside_support_access(
    test_client, gdpr_test_user, db
):
    """EXAMCRAFT-407: a refused impersonation start belongs to the admin who
    exports, and a late cleanup job must not stretch the period of a session."""
    from datetime import datetime, timedelta, timezone

    from models.auth import ImpersonationSession

    start = datetime(2020, 1, 1, tzinfo=timezone.utc)
    db.add(
        ImpersonationSession(
            admin_user_id=None,
            target_user_id=gdpr_test_user.id,
            reason="EXAMCRAFT-407",
            started_at=start,
            ended_at=start + timedelta(days=1),
            end_reason="timeout",
        )
    )
    for action, status, hours in [
        ("impersonation.start", "failure", -1),
        ("own-hours-later", "success", 10),
    ]:
        db.add(
            AuditLog(
                user_id=gdpr_test_user.id,
                action=action,
                status=status,
                created_at=start + timedelta(hours=hours),
                ip_address="203.0.113.7",
                user_agent="own-agent",
            )
        )
    db.commit()
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    data = test_client.get("/api/v1/gdpr/export-data", headers=headers).json()["data"]

    logs = {log["action"]: log for log in data["activity_logs"]}
    for action in ("impersonation.start", "own-hours-later"):
        assert logs[action]["support_access"] is False
        assert logs[action]["ip_address"] == "203.0.113.7"
        assert logs[action]["user_agent"] == "own-agent"


def test_export_data_audit_entry_records_export_size(
    test_client, gdpr_test_user, db, monkeypatch
):
    """EXAMCRAFT-251: der data_export-Eintrag speichert die vom Endpoint
    berechnete export_size."""
    import api.gdpr as gdpr_module

    sizes = []
    real = gdpr_module._json_size

    def spy(data):
        sizes.append(real(data))
        return sizes[-1]

    monkeypatch.setattr(gdpr_module, "_json_size", spy)
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    assert (
        test_client.get("/api/v1/gdpr/export-data", headers=headers).status_code == 200
    )

    entry = (
        db.query(AuditLog)
        .filter(AuditLog.user_id == gdpr_test_user.id, AuditLog.action == "data_export")
        .one()
    )
    assert len(sizes) == 1
    import json

    assert json.loads(entry.additional_data)["export_size"] == sizes[0] > 0
    # EXAMCRAFT-253: a full export is marked complete, without missing sections.
    audit_data = json.loads(entry.additional_data)
    assert audit_data["complete"] is True
    assert audit_data["missing_sections"] == []


def test_json_size_rejects_nan():
    """EXAMCRAFT-251: wie json.dumps(allow_nan=False) im Endpoint lehnt auch die
    Grössenberechnung NaN ab, statt ungültiges JSON zu messen."""
    from api.gdpr import _json_size

    with pytest.raises(ValueError):
        _json_size({"x": float("nan")})


def _png_bytes() -> bytes:
    from io import BytesIO

    from PIL import Image

    out = BytesIO()
    Image.new("RGBA", (8, 8), (10, 20, 30, 255)).save(out, format="PNG")
    return out.getvalue()


def test_export_data_without_avatar_has_null_avatar(test_client, gdpr_test_user):
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    assert response.status_code == 200
    assert response.json()["data"]["user_profile"]["avatar"] is None


def test_export_data_includes_avatar_image_and_url(test_client, db, gdpr_test_user):
    import base64
    from datetime import datetime, timezone

    png = _png_bytes()
    gdpr_test_user.avatar_data = png
    gdpr_test_user.avatar_content_type = "image/png"
    gdpr_test_user.avatar_source = "idp"
    gdpr_test_user.avatar_url = "https://idp.example/pic.png"
    gdpr_test_user.avatar_updated_at = datetime.now(timezone.utc)
    db.commit()
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    assert response.status_code == 200
    avatar = response.json()["data"]["user_profile"]["avatar"]
    assert avatar["source"] == "idp"
    assert avatar["content_type"] == "image/png"
    assert avatar["avatar_url"] == "https://idp.example/pic.png"
    assert avatar["encoding"] == "base64"
    assert base64.b64decode(avatar["data"]) == png


def test_export_data_removed_avatar_is_no_picture(test_client, db, gdpr_test_user):
    """EXAMCRAFT-188: the opt-out marker must not look like a stored picture."""
    gdpr_test_user.avatar_source = "removed"
    db.commit()
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    assert response.status_code == 200
    assert response.json()["data"]["user_profile"]["avatar"] is None


def test_export_data_avatar_url_only_has_no_image_data(test_client, db, gdpr_test_user):
    gdpr_test_user.avatar_url = "https://idp.example/pic.png"
    db.commit()
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    assert response.status_code == 200
    avatar = response.json()["data"]["user_profile"]["avatar"]
    assert avatar["avatar_url"] == "https://idp.example/pic.png"
    assert avatar["data"] is None


def test_export_data_oversized_avatar_is_marked_and_audited(
    test_client, db, gdpr_test_user
):
    gdpr_test_user.avatar_data = b"x" * 11
    gdpr_test_user.avatar_content_type = "image/png"
    gdpr_test_user.avatar_source = "upload"
    db.commit()
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    with patch("api.gdpr.AVATAR_EXPORT_MAX_BYTES", 10):
        response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    assert response.status_code == 200
    avatar = response.json()["data"]["user_profile"]["avatar"]
    assert avatar["status"] == "unavailable"
    assert avatar["reason"] == "too_large"
    assert avatar["data"] is None
    _assert_export_audit_marker(db, gdpr_test_user.id, ["user_profile.avatar"])


def test_export_data_continues_when_avatar_export_fails(
    test_client, db, gdpr_test_user
):
    gdpr_test_user.avatar_source = "upload"
    db.commit()
    headers = _login_headers(test_client, gdpr_test_user.email, "testpassword123")

    with patch("api.gdpr.base64.b64encode", side_effect=RuntimeError("boom")):
        gdpr_test_user.avatar_data = b"png"
        db.commit()
        response = test_client.get("/api/v1/gdpr/export-data", headers=headers)

    assert response.status_code == 200
    avatar = response.json()["data"]["user_profile"]["avatar"]
    assert avatar == {"status": "unavailable", "reason": "export_failed"}
    _assert_export_audit_marker(db, gdpr_test_user.id, ["user_profile.avatar"])


def test_missing_sections_reports_nested_avatar_marker_sorted():
    marker = {"status": "unavailable", "reason": "export_failed"}
    data = {
        "user_profile": {"avatar": marker},
        "exams": marker,
        "zitadel_profile": marker,
    }

    assert _missing_sections(data) == [
        "exams",
        "user_profile.avatar",
        "zitadel_profile",
    ]


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"user_profile": None},
        {"user_profile": {"avatar": None}},
        {"user_profile": {"avatar": {"source": "idp", "data": "AAAA"}}},
    ],
)
def test_missing_sections_ignores_healthy_avatar(data):
    assert _missing_sections(data) == []
