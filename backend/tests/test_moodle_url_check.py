"""Address rules for Moodle connections (EXAMCRAFT-426).

One rule set applies to every caller of a stored Moodle address, both when the
address is saved and when it is used. The callers run against a throwaway HTTP
server on loopback, without respx, so a change inside httpx or httpcore that
bypasses the check fails here.
"""

from __future__ import annotations

import asyncio
import json
import socket
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import anyio
import httpcore
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from database import get_db
from errors import AppHTTPException
from main import app
from models.auth import Institution, User, UserStatus
from models.submission import MoodleConnection
from services import moodle_http
from services.import_drivers.base import ImportDriverError
from services.import_drivers.moodle_api_driver import MoodleApiDriver
from services.moodle_feedback.ws_client import MoodleWsError, call_moodle
from utils.auth_utils import get_current_active_user, get_current_user
from utils.secret_encryption import (
    decrypt_secret,
    encrypt_secret,
    reset_cache_for_tests,
)

API = "/api/v1/admin/moodle-connections"
HOST = "moodle.example.org"
PUBLIC_V4 = "93.184.216.34"
PUBLIC_V6 = "2606:2800:220:1:248:1893:25c8:1946"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("MOODLE_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("MOODLE_TOKEN_ENCRYPTION_KEY", raising=False)
    monkeypatch.setenv("SECRET_KEY", "dev-secret-key-for-tests")
    reset_cache_for_tests()
    yield
    app.dependency_overrides.clear()
    reset_cache_for_tests()


@pytest.fixture
def dns(monkeypatch):
    """``dns[host] = [ip, ...]``; every other name does not resolve."""
    table: dict[str, list[str]] = {}

    def fake(host, port, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else host
        if name in table:
            ips = table[name]
        else:
            family = socket.AF_INET6 if ":" in name else socket.AF_INET
            try:
                socket.inet_pton(family, name)
            except OSError:
                raise socket.gaierror("name not known") from None
            ips = [name]
        return [
            (
                socket.AF_INET6 if ":" in ip else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (ip, port, 0, 0) if ":" in ip else (ip, port),
            )
            for ip in ips
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    return table


class _Server(HTTPServer):
    """Counts connections and answers like a small Moodle."""

    def __init__(self, redirect_to: str | None = None) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.redirect_to = redirect_to
        self.connections = 0

    def get_request(self):
        self.connections += 1
        return super().get_request()

    def handle_error(self, request, client_address):
        """A TLS handshake on this plain port is expected in some tests."""


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("content-length", 0)))
        if self.server.redirect_to:
            self.send_response(307)
            self.send_header("Location", self.server.redirect_to)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = json.dumps({"quizzes": [{"id": 7}], "sitename": "Local"}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def serve():
    running: list[_Server] = []

    def start(redirect_to: str | None = None) -> _Server:
        server = _Server(redirect_to)
        threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        ).start()
        running.append(server)
        return server

    yield start
    for server in running:
        server.shutdown()
        server.server_close()


@pytest.fixture
def admin(test_db: Session):
    """``(client, institution)`` of an institution admin."""
    import api.moodle_connections as module

    inst = Institution(
        name="Inst ex426",
        slug="ex426-url-check",
        subscription_tier="enterprise",
        max_users=10,
        max_documents=100,
        max_questions_per_month=1000,
    )
    test_db.add(inst)
    test_db.flush()
    user = User(
        email="admin-ex426@test.ch",
        first_name="Admin",
        last_name="X",
        institution_id=inst.id,
        status=UserStatus.ACTIVE.value,
        is_superuser=True,
    )
    test_db.add(user)
    test_db.commit()
    if module.router not in app.router.routes:
        app.include_router(module.router)
    app.dependency_overrides[get_db] = lambda: test_db
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_current_active_user] = lambda: user
    return TestClient(app), inst


def _store(db: Session, inst: Institution, base_url: str) -> MoodleConnection:
    connection = MoodleConnection(
        institution_id=inst.id,
        base_url=base_url,
        token_encrypted=encrypt_secret("storedtoken1234"),
    )
    db.add(connection)
    db.commit()
    return connection


@pytest.fixture(params=["connection_test", "roundtrip", "import_driver", "feedback"])
def call(request, test_db: Session):
    """Runs one caller; returns True on success, False if it reported failure."""

    def connection_test(base_url: str) -> bool:
        client, inst = request.getfixturevalue("admin")
        connection = _store(test_db, inst, base_url)
        response = client.post(f"{API}/{connection.id}/test")
        assert response.status_code == 200
        return response.json()["ok"]

    def roundtrip(base_url: str) -> bool:
        from api.moodle_roundtrip import _verify_moodle_quiz

        try:
            asyncio.run(_verify_moodle_quiz(base_url=base_url, token="t", quiz_id=7))
        except AppHTTPException as exc:
            assert exc.status_code == 502
            return False
        return True

    def import_driver(base_url: str) -> bool:
        driver = MoodleApiDriver()
        try:
            client = driver._build_client(base_url, "t")
            with client:
                driver._fetch_quiz_meta(client, 7)
        except ImportDriverError:
            return False
        return True

    def feedback(base_url: str) -> bool:
        try:
            call_moodle(base_url, "t", "core_webservice_get_site_info", {})
        except MoodleWsError:
            return False
        return True

    return {
        "connection_test": connection_test,
        "roundtrip": roundtrip,
        "import_driver": import_driver,
        "feedback": feedback,
    }[request.param]


# --- Using a stored address -------------------------------------------------


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_loopback_address_is_not_contacted(call, serve, scheme) -> None:
    server = serve()
    assert call(f"{scheme}://127.0.0.1:{server.server_port}") is False
    assert server.connections == 0


def test_name_with_internal_address_is_not_contacted(call, serve, dns) -> None:
    server = serve()
    dns[HOST] = ["127.0.0.1"]
    assert call(f"https://{HOST}:{server.server_port}") is False
    assert server.connections == 0


def test_mixed_public_and_internal_addresses_are_not_contacted(
    call, serve, dns
) -> None:
    server = serve()
    dns[HOST] = ["127.0.0.1", PUBLIC_V4]
    assert call(f"https://{HOST}:{server.server_port}") is False
    assert server.connections == 0


def test_listed_host_works_with_http_and_internal_address(
    call, serve, dns, monkeypatch
) -> None:
    server = serve()
    monkeypatch.setenv(
        "MOODLE_ALLOWED_HOSTS", f"other.example, {HOST.upper()}.:{server.server_port}"
    )
    dns[HOST] = ["127.0.0.1"]
    assert call(f"http://{HOST}:{server.server_port}/moodle") is True
    assert server.connections == 1


def test_redirects_are_not_followed(call, serve, dns, monkeypatch) -> None:
    dns[HOST] = ["127.0.0.1"]
    target = serve()
    source = serve(redirect_to=f"http://{HOST}:{target.server_port}/")
    monkeypatch.setenv(
        "MOODLE_ALLOWED_HOSTS",
        f"{HOST}:{source.server_port},{HOST}:{target.server_port}",
    )
    assert call(f"http://{HOST}:{source.server_port}") is False
    assert source.connections == 1
    assert target.connections == 0


def test_checked_addresses_are_tried_in_order(call, dns, monkeypatch) -> None:
    """The connection goes to the checked addresses, with fallback."""
    dns[HOST] = [PUBLIC_V6, PUBLIC_V4]
    tried: list[str] = []

    def connect(self, host, port, **kwargs):
        tried.append(host)
        raise httpcore.ConnectError("no route")

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect)
    assert call(f"https://{HOST}") is False
    assert tried == [PUBLIC_V6, PUBLIC_V4]


def test_listed_host_covers_the_default_ports_only(
    call, serve, dns, monkeypatch
) -> None:
    monkeypatch.setenv("MOODLE_ALLOWED_HOSTS", HOST)
    server = serve()
    dns[HOST] = ["127.0.0.1"]
    assert call(f"http://{HOST}:{server.server_port}") is False
    assert server.connections == 0


@pytest.mark.parametrize(
    ("entry", "port", "listed"),
    [
        ("h.example", 80, True),
        ("h.example", 443, True),
        ("h.example", 8080, False),
        ("h.example:8080", 8080, True),
        ("h.example:8080", 80, False),
        ("h.example, h.example:8080", 443, True),
        ("h.example:", 80, False),
        (":80", 80, False),
    ],
)
def test_list_entries_and_ports(monkeypatch, entry, port, listed) -> None:
    monkeypatch.setenv("MOODLE_ALLOWED_HOSTS", entry)
    assert moodle_http._is_listed("h.example", port) is listed


def test_connect_timeout_is_shared_by_all_attempts(dns, monkeypatch) -> None:
    """An address that does not answer leaves time for the next one."""
    clock = [0.0]
    monkeypatch.setattr(moodle_http.time, "monotonic", lambda: clock[0])
    budgets: list[float] = []

    def connect(self, host, port, timeout=None, **kwargs):
        budgets.append(timeout)
        clock[0] += timeout
        raise httpcore.ConnectTimeout("slow")

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect)
    backend = moodle_http._CheckedBackend()

    dns[HOST] = [PUBLIC_V6, PUBLIC_V4]
    with pytest.raises(httpcore.ConnectTimeout):
        backend.connect_tcp(HOST, 443, timeout=10.0)
    assert budgets == [5.0, 5.0]

    budgets.clear()
    dns[HOST] = [f"93.184.216.{n}" for n in range(1, 21)]
    with pytest.raises(httpcore.ConnectTimeout):
        backend.connect_tcp(HOST, 443, timeout=10.0)
    assert len(budgets) == moodle_http.MAX_CONNECT_ADDRESSES
    assert sum(budgets) == pytest.approx(10.0)


@pytest.fixture
def slow_url(dns, monkeypatch):
    """A listed host that keeps sending small pieces and never finishes."""
    listener = socket.create_server(("127.0.0.1", 0))
    stop = threading.Event()

    def run():
        connection, _ = listener.accept()
        with connection:
            connection.recv(65536)
            connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 999999\r\n\r\n")
            while not stop.wait(0.02):
                try:
                    connection.sendall(b"x")
                except OSError:
                    return

    threading.Thread(target=run, daemon=True).start()
    port = listener.getsockname()[1]
    dns[HOST] = ["127.0.0.1"]
    monkeypatch.setenv("MOODLE_ALLOWED_HOSTS", f"{HOST}:{port}")
    yield f"http://{HOST}:{port}"
    stop.set()
    listener.close()


def _post(url: str) -> httpx.Response:
    return asyncio.run(moodle_http.post_moodle_async(url, {}, timeout=5.0))


def test_api_request_has_a_total_time_limit(slow_url, monkeypatch) -> None:
    monkeypatch.setattr(moodle_http, "API_MAX_SECONDS", 0.3)
    started = time.monotonic()
    with pytest.raises(httpx.TimeoutException):
        _post(slow_url)
    assert time.monotonic() - started < 3


def test_api_request_has_a_size_limit(slow_url, monkeypatch) -> None:
    monkeypatch.setattr(moodle_http, "API_MAX_RESPONSE_BYTES", 5)
    with pytest.raises(httpx.ReadError):
        _post(slow_url)


def test_api_request_does_not_wait_forever_for_a_slot(monkeypatch) -> None:
    monkeypatch.setattr(moodle_http, "API_SLOT_WAIT_SECONDS", 0.05)

    async def run():
        slots = anyio.CapacityLimiter(1)
        monkeypatch.setattr(moodle_http, "_REQUEST_SLOTS", slots)
        await slots.acquire_on_behalf_of("other")
        with pytest.raises(httpx.PoolTimeout):
            await moodle_http.post_moodle_async("https://m.example", {}, timeout=1.0)
        assert slots.borrowed_tokens == 1

    asyncio.run(run())


def test_certificate_is_checked_against_the_host_name(call, dns, monkeypatch) -> None:
    dns[HOST] = [PUBLIC_V4]
    seen: list[tuple] = []

    class Stream(httpcore.NetworkStream):
        def start_tls(self, ssl_context, server_hostname=None, timeout=None):
            seen.append(
                (server_hostname, ssl_context.check_hostname, ssl_context.verify_mode)
            )
            raise httpcore.ConnectError("stop")

        def close(self):
            pass

    monkeypatch.setattr(
        httpcore.SyncBackend, "connect_tcp", lambda self, *args, **kwargs: Stream()
    )
    assert call(f"https://{HOST}") is False
    assert seen == [(HOST, True, ssl.CERT_REQUIRED)]


def test_feedback_message_does_not_name_the_reason(dns) -> None:
    """The message is part of the job result that users can read."""
    dns["internal.example"] = ["10.1.2.3"]
    messages = set()
    for host in ("internal.example", "unknown.example"):
        with pytest.raises(MoodleWsError) as info:
            call_moodle(f"https://{host}", "t", "core_x", {})
        messages.add(str(info.value))
    assert messages == {"Moodle-WS nicht erreichbar (core_x)"}


def test_list_accepts_names_with_umlauts(monkeypatch) -> None:
    monkeypatch.setenv("MOODLE_ALLOWED_HOSTS", "müller.example")
    assert moodle_http.moodle_endpoint("http://xn--mller-kva.example").endswith(
        "/webservice/rest/server.php"
    )


# --- Saving an address ------------------------------------------------------

REFUSED = [
    f"http://{HOST}",
    f"https://user:pw@{HOST}",
    f"https://user@{HOST}",
    f"https://{HOST}/?",
    f"https://{HOST}/?a=b",
    f"https://{HOST}/#",
    f"https://{HOST}/#a",
    "https://127.0.0.1",
    "https://[::1]",
    "https://[::ffff:10.0.0.1]",
    "https://[fec0::1]",
    "https://10.0.0.1",
    "https://100.64.0.1",
    "https://169.254.1.1",
    "https://internal.example",
    "https://unknown.example",
]


@pytest.mark.parametrize("base_url", REFUSED)
def test_create_refuses_address(admin, dns, test_db, base_url) -> None:
    client, inst = admin
    dns[HOST] = [PUBLIC_V4]
    dns["internal.example"] = ["10.1.2.3"]
    response = client.post(API, json={"base_url": base_url, "token": "tokenABCDEFGH"})
    assert response.status_code == 400
    # One code for every reason: the answer does not tell them apart.
    assert response.json()["error_code"] == "moodle_connections_url_not_allowed"
    assert (
        test_db.query(MoodleConnection).filter_by(institution_id=inst.id).count() == 0
    )


@pytest.mark.parametrize(
    "base_url",
    [f"https://{HOST}", f"https://{HOST}:8443/moodle", f"https://{PUBLIC_V4}"],
)
def test_create_accepts_public_https_address(admin, dns, base_url) -> None:
    client, _ = admin
    dns[HOST] = [PUBLIC_V6, PUBLIC_V4]
    response = client.post(API, json={"base_url": base_url, "token": "tokenABCDEFGH"})
    assert response.status_code == 201, response.text
    assert response.json()["base_url"] == base_url


def test_listed_host_can_be_saved_but_not_with_query(admin, dns, monkeypatch) -> None:
    monkeypatch.setenv("MOODLE_ALLOWED_HOSTS", "intranet.example")
    client, _ = admin
    body = {"base_url": "http://intranet.example/?a=b", "token": "tokenABCDEFGH"}
    assert client.post(API, json=body).status_code == 400
    body["base_url"] = "http://intranet.example"
    assert client.post(API, json=body).status_code == 201


def test_list_matches_whole_host_only(admin, dns, monkeypatch) -> None:
    monkeypatch.setenv("MOODLE_ALLOWED_HOSTS", "intranet.example,,")
    client, _ = admin
    for host in ("a.intranet.example", "xintranet.example"):
        body = {"base_url": f"http://{host}", "token": "tokenABCDEFGH"}
        assert client.post(API, json=body).status_code == 400


def test_new_address_needs_new_token(admin, dns, test_db) -> None:
    client, inst = admin
    connection = _store(test_db, inst, f"https://{HOST}")
    dns["new.example.org"] = [PUBLIC_V4]
    url = f"{API}/{connection.id}"

    response = client.patch(url, json={"base_url": "https://new.example.org"})
    assert response.status_code == 400
    assert (
        response.json()["error_code"] == "moodle_connections_token_required_for_new_url"
    )
    test_db.refresh(connection)
    assert connection.base_url == f"https://{HOST}"

    response = client.patch(
        url, json={"base_url": "https://new.example.org", "token": "freshtoken5678"}
    )
    assert response.status_code == 200
    test_db.refresh(connection)
    assert connection.base_url == "https://new.example.org"
    assert decrypt_secret(connection.token_encrypted) == "freshtoken5678"


def test_unchanged_address_needs_no_token(admin, dns, test_db) -> None:
    client, inst = admin
    connection = _store(test_db, inst, f"https://{HOST}")
    response = client.patch(
        f"{API}/{connection.id}", json={"base_url": f"https://{HOST}/"}
    )
    assert response.status_code == 200


def test_update_refuses_address(admin, dns, test_db) -> None:
    client, inst = admin
    connection = _store(test_db, inst, f"https://{HOST}")
    response = client.patch(
        f"{API}/{connection.id}",
        json={"base_url": "https://10.0.0.1", "token": "freshtoken5678"},
    )
    assert response.status_code == 400
    assert response.json()["error_code"] == "moodle_connections_url_not_allowed"
    test_db.refresh(connection)
    assert connection.base_url == f"https://{HOST}"


def test_connection_test_names_the_address_rule(admin, dns, test_db) -> None:
    client, inst = admin
    connection = _store(test_db, inst, f"http://{HOST}")
    body = client.post(f"{API}/{connection.id}/test").json()
    assert body["ok"] is False
    assert "https" in body["error"]
