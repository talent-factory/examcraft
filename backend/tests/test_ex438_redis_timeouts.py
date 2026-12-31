"""EXAMCRAFT-438: a Redis that takes connections and never answers must not
stall the API. The rate limit then lets requests through, the detailed health
check reports the error, and the event loop stays free in the meantime."""

import asyncio
import socket
import threading
import time

import anyio
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from main import app as main_app
from middleware.rate_limit import RateLimitMiddleware
from services import redis_service
from services.redis_service import RedisService

PEER = ("203.0.113.5", 1)
WATCHDOG_SECONDS = 10


@pytest.fixture
def silent_redis(monkeypatch):
    """A local server that takes connections and never answers.

    The kernel completes the handshake for a listening socket, nobody reads.
    Without a client timeout a call would wait forever: the watchdog then closes
    the server, which ends the call, and fails the test.
    """
    server = socket.create_server(("127.0.0.1", 0), backlog=64)
    expired = threading.Event()

    def give_up():
        expired.set()
        server.close()

    watchdog = threading.Timer(WATCHDOG_SECONDS, give_up)
    url = f"redis://127.0.0.1:{server.getsockname()[1]}"
    RedisService.close_all()
    monkeypatch.setattr(redis_service, "REDIS_URL", url)
    monkeypatch.setenv("REDIS_URL", url)
    watchdog.start()
    yield
    watchdog.cancel()
    server.close()
    RedisService.close_all()
    assert not expired.is_set(), "a Redis call waited without a timeout"


@pytest.fixture
def limited_app(silent_redis):
    app = FastAPI()

    @app.get("/{path:path}")
    async def endpoint(path: str):
        return {}

    app.add_middleware(RateLimitMiddleware)
    return app


def test_ordinary_request_gets_through(limited_app):
    client = TestClient(limited_app, client=PEER)

    started = time.monotonic()
    response = client.get("/api/v1/anything")
    elapsed = time.monotonic() - started

    assert response.status_code == 200
    # The first failed call ends the check, so the waits do not add up. The
    # lower bound proves that the request did wait for the silent server.
    assert elapsed >= redis_service.REDIS_TIMEOUT_SECONDS * 0.9
    assert elapsed < redis_service.REDIS_TIMEOUT_SECONDS * 2


@pytest.mark.asyncio
async def test_event_loop_stays_free_while_redis_is_silent(limited_app):
    transport = httpx.ASGITransport(app=limited_app, client=PEER)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        started = time.monotonic()
        waiting = asyncio.create_task(client.get("/api/v1/anything"))
        await asyncio.sleep(0.05)
        # /health is not counted, so only a blocked loop can hold it up.
        response = await client.get("/health")
        elapsed = time.monotonic() - started

        assert response.status_code == 200
        assert elapsed < redis_service.REDIS_TIMEOUT_SECONDS * 0.9
        assert not waiting.done()
        # The check waits in threads of its own, not in those of the endpoints.
        assert anyio.to_thread.current_default_thread_limiter().borrowed_tokens == 0
        assert (await waiting).status_code == 200


def test_requests_wait_side_by_side(limited_app):
    """Several requests of one page cost one timeout, not one each."""

    async def load_page():
        transport = httpx.ASGITransport(app=limited_app, client=PEER)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            return await asyncio.gather(*(client.get(f"/{n}") for n in range(10)))

    started = time.monotonic()
    responses = asyncio.run(load_page())

    assert {r.status_code for r in responses} == {200}
    assert time.monotonic() - started < redis_service.REDIS_TIMEOUT_SECONDS * 5


def test_a_crowd_does_not_queue_for_the_silent_server(limited_app):
    """More requests than threads: the wait for a thread has an end, too."""

    async def crowd():
        transport = httpx.ASGITransport(app=limited_app, client=PEER)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            return await asyncio.gather(*(client.get(f"/{n}") for n in range(200)))

    started = time.monotonic()
    responses = asyncio.run(crowd())

    assert {r.status_code for r in responses} == {200}
    # One wait for a thread and one for Redis. Without an end it is five.
    assert time.monotonic() - started < redis_service.REDIS_TIMEOUT_SECONDS * 3.5


def _redis_health(monkeypatch) -> str:
    monkeypatch.setenv("HEALTH_CHECK_TOKEN", "test-health-token")
    monkeypatch.setattr(
        "services.zitadel_user_service.check_zitadel_user_delete_config",
        lambda use_cache=False: "ok",
    )
    response = TestClient(main_app).get(
        "/api/v1/health", headers={"X-Health-Token": "test-health-token"}
    )
    assert response.status_code == 200
    return response.json()["services"]["redis"]


def test_detailed_health_reports_the_error(silent_redis, monkeypatch):
    started = time.monotonic()
    assert _redis_health(monkeypatch) == "error"
    # It is the silent server that was asked, not a broken check.
    assert time.monotonic() - started >= redis_service.REDIS_TIMEOUT_SECONDS * 0.9


def test_detailed_health_asks_redis_off_the_event_loop(monkeypatch):
    on_loop = []

    class Client:
        def ping(self):
            try:
                asyncio.get_running_loop()
                on_loop.append(True)
            except RuntimeError:
                on_loop.append(False)
            return True

    monkeypatch.setattr(RedisService, "get_ratelimit_client", lambda: Client())

    assert _redis_health(monkeypatch) == "connected"
    assert on_loop == [False]
