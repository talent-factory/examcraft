"""Public ``/health`` stays flat, ``/api/v1/health`` needs a token (EXAMCRAFT-8)."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from main import app

TOKEN = "test-health-token"


@pytest.fixture
def client():
    return TestClient(app)


def test_public_health_is_flat(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_documents_health_is_flat():
    from api import documents

    documents_app = FastAPI()
    documents_app.include_router(documents.router)

    response = TestClient(documents_app).get("/api/v1/documents/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_root_does_not_expose_a_version(client):
    assert "version" not in client.get("/").json()


@pytest.mark.parametrize(
    ("configured", "headers"),
    [
        (None, {}),
        (None, {"X-Health-Token": TOKEN}),
        ("", {"X-Health-Token": ""}),
        (TOKEN, {}),
        (TOKEN, {"X-Health-Token": ""}),
        (TOKEN, {"X-Health-Token": "wrong"}),
        (TOKEN, {"X-Health-Token": "tökén".encode()}),
    ],
    ids=[
        "unset-no-header",
        "unset-with-header",
        "empty-secret",
        "no-header",
        "empty-header",
        "wrong-token",
        "non-ascii-token",
    ],
)
def test_detailed_health_is_closed(monkeypatch, client, configured, headers):
    if configured is None:
        monkeypatch.delenv("HEALTH_CHECK_TOKEN", raising=False)
    else:
        monkeypatch.setenv("HEALTH_CHECK_TOKEN", configured)

    response = client.get("/api/v1/health", headers=headers)

    assert response.status_code == 404
    assert response.json() == {"detail": "Not found"}


@pytest.mark.parametrize(
    ("app_version", "expected"), [("9.9.9", "9.9.9"), (None, "unknown")]
)
def test_detailed_health_with_token(monkeypatch, client, app_version, expected):
    monkeypatch.setenv("HEALTH_CHECK_TOKEN", TOKEN)
    if app_version is None:
        monkeypatch.delenv("APP_VERSION", raising=False)
    else:
        monkeypatch.setenv("APP_VERSION", app_version)
    # No real token request when a local .env holds Zitadel credentials.
    monkeypatch.setattr(
        "services.zitadel_user_service.check_zitadel_user_delete_config",
        lambda use_cache=False: "ok",
    )

    response = client.get("/api/v1/health", headers={"X-Health-Token": TOKEN})

    assert response.status_code == 200
    body = response.json()
    assert body["version"] == expected
    assert "database" in body["services"]
