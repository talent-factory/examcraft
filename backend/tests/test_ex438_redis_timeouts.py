"""EXAMCRAFT-438: a Redis that takes connections and never answers must not
stall the API. The rate limit then lets requests through, the detailed health
check reports the error, and the event loop stays free in the meantime.

No test sets a tight upper limit on the time (EXAMCRAFT-450): a busy machine
would break it. The rate limit tests count connections, or hold the answer back
and look at who gets through meanwhile. WATCHDOG_SECONDS is no such limit: it is
long enough for any machine and ends what would otherwise hang."""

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
from middleware import rate_limit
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
    yield server
    watchdog.cancel()
    server.close()
    RedisService.close_all()
    assert not expired.is_set(), "a Redis call waited without a timeout"


def _count_connections(server: socket.socket) -> int:
    """How often a client has connected to the silent server so far."""
    server.setblocking(False)
    count = 0
    while True:
        try:
            connection, _ = server.accept()
        except BlockingIOError:
            return count
        connection.close()
        count += 1


class HeldRedis:
    """A Redis client whose answers wait until the test releases them."""

    def __init__(self):
        self._lock = threading.Lock()
        self._released = threading.Event()
        self.waiting = 0

    def pipeline(self):
        with self._lock:
            self.waiting += 1
        # The limit only matters when the code under test is broken: the call
        # blocks the event loop, so that the test cannot release it, or a crowd
        # queues without an end. One such wait is enough for all calls.
        if not self._released.wait(WATCHDOG_SECONDS):
            self.release()
        raise ConnectionError("no answer")

    def release(self):
        self._released.set()

    async def wait_for_calls(self, number: int):
        async with asyncio.timeout(WATCHDOG_SECONDS):
            while self.waiting < number:
                await asyncio.sleep(0.01)


@pytest.fixture
def held_redis(monkeypatch):
    redis = HeldRedis()
    monkeypatch.setattr(RedisService, "get_ratelimit_client", lambda: redis)
    # A slow machine must not end the wait for a thread that is free.
    monkeypatch.setattr(rate_limit, "REDIS_TIMEOUT_SECONDS", WATCHDOG_SECONDS)
    yield redis
    redis.release()


@pytest.fixture
def limited_app():
    """The middleware, and with it the Redis client, is built on the first request."""
    app = FastAPI()

    @app.get("/{path:path}")
    async def endpoint(path: str):
        return {}

    app.add_middleware(RateLimitMiddleware)
    return app


def _client_for(app) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=PEER)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


def test_ordinary_request_gets_through(silent_redis, limited_app):
    client = TestClient(limited_app, client=PEER)

    started = time.monotonic()
    response = client.get("/api/v1/anything")
    elapsed = time.monotonic() - started

    assert response.status_code == 200
    # The lower bound proves that the request did wait for the silent server.
    assert elapsed >= redis_service.REDIS_TIMEOUT_SECONDS * 0.9
    # The first failed call ends the check, so the waits do not add up: a second
    # call or a retry would have to connect again.
    assert _count_connections(silent_redis) == 1
    # The wait itself is as long as intended, without measuring it.
    options = RedisService.get_ratelimit_client().get_connection_kwargs()
    assert options["socket_timeout"] == redis_service.REDIS_TIMEOUT_SECONDS
    assert options["socket_connect_timeout"] == redis_service.REDIS_TIMEOUT_SECONDS


@pytest.mark.asyncio
async def test_event_loop_stays_free_while_redis_is_silent(held_redis, limited_app):
    async with _client_for(limited_app) as client:
        waiting = asyncio.create_task(client.get("/api/v1/anything"))
        try:
            await held_redis.wait_for_calls(1)
            # /health is not counted, so only a blocked loop can hold it up.
            response = await client.get("/health")

            assert response.status_code == 200
            assert not waiting.done()
            # The check waits in threads of its own, not in those of the endpoints.
            limiter = anyio.to_thread.current_default_thread_limiter()
            assert limiter.borrowed_tokens == 0
        finally:
            held_redis.release()
        assert (await waiting).status_code == 200


@pytest.mark.asyncio
async def test_requests_wait_side_by_side(held_redis, limited_app):
    """Several requests of one page cost one timeout, not one each."""
    async with _client_for(limited_app) as client:
        page = [asyncio.create_task(client.get(f"/{n}")) for n in range(10)]
        try:
            # All ten ask Redis before the first one has an answer.
            await held_redis.wait_for_calls(10)
        finally:
            held_redis.release()
        assert {r.status_code for r in await asyncio.gather(*page)} == {200}


@pytest.mark.asyncio
async def test_a_crowd_does_not_queue_for_the_silent_server(
    held_redis, limited_app, monkeypatch
):
    """More requests than threads: the wait for a thread has an end, too."""
    monkeypatch.setattr(rate_limit, "_RATE_LIMIT_THREADS", 2)
    async with _client_for(limited_app) as client:
        holders = [asyncio.create_task(client.get(f"/{n}")) for n in range(2)]
        try:
            await held_redis.wait_for_calls(2)
            # From here on no thread is free, and the real deadline applies.
            monkeypatch.setattr(
                rate_limit, "REDIS_TIMEOUT_SECONDS", redis_service.REDIS_TIMEOUT_SECONDS
            )
            async with asyncio.timeout(WATCHDOG_SECONDS):
                crowd = await asyncio.gather(
                    *(client.get(f"/crowd/{n}") for n in range(20))
                )

            # They got through although both threads are still taken.
            assert {r.status_code for r in crowd} == {200}
            assert held_redis.waiting == 2
            assert not any(holder.done() for holder in holders)
        finally:
            held_redis.release()
        assert {r.status_code for r in await asyncio.gather(*holders)} == {200}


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
