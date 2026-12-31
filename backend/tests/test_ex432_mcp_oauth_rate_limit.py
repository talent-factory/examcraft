"""EXAMCRAFT-432: the IP rate limit covers the sign-in endpoints below
``/mcp/oauth/`` with counters of their own; the MCP transport stays exempt."""

from collections import Counter
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

import utils.client_address as client_address
from middleware.rate_limit import (
    MCP_OAUTH_FINISH_PER_HOUR,
    MCP_OAUTH_FINISH_PER_MINUTE,
    MCP_OAUTH_START_PER_HOUR,
    MCP_OAUTH_START_PER_MINUTE,
    RateLimitMiddleware,
)

PEER = "203.0.113.5"
OTHER_PEER = "203.0.113.6"


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch):
    monkeypatch.delenv("FLY_APP_NAME", raising=False)
    monkeypatch.delenv("CLIENT_IP_PROXY_SECRET", raising=False)
    monkeypatch.setattr(client_address, "_last_reported", {})


@pytest.fixture
def redis_mock():
    """Counts per key without its time bucket, so that the tests do not depend
    on the clock."""
    counts: Counter = Counter()

    def incr(key: str) -> int:
        bucket = key.rsplit(":", 1)[0]
        counts[bucket] += 1
        return counts[bucket]

    mock = MagicMock()
    pipe = mock.pipe = mock.pipeline.return_value
    pipe.execute.side_effect = lambda: [incr(*pipe.incr.call_args.args), True]
    mock.counts = counts
    return mock


@pytest.fixture
def call(redis_mock):
    app = FastAPI(redirect_slashes=False)

    @app.api_route("/{path:path}", methods=["GET", "POST", "DELETE"])
    def endpoint(path: str):
        return {}

    app.add_middleware(RateLimitMiddleware, requests_per_minute=2)
    with (
        patch(
            "middleware.rate_limit.RedisService.get_ratelimit_client",
            return_value=redis_mock,
        ),
        patch("services.audit_service.AuditService.log_rate_limit_exceeded") as audit,
    ):

        def _call(path, method="GET", peer=PEER, headers=None):
            client = TestClient(app, client=(peer, 1))
            return client.request(method, path, headers=headers)

        _call.audit = audit
        yield _call


@pytest.mark.parametrize(
    "method,path,limit",
    [
        ("POST", "/mcp/oauth/register", 60),
        ("GET", "/mcp/oauth/authorize", 60),
        ("POST", "/mcp/oauth/consent", 120),
        ("GET", "/mcp/oauth/callback", 120),
        ("POST", "/mcp/oauth/token", 120),
        ("GET", "/mcp/oauth/unknown", 60),
    ],
)
def test_sign_in_endpoints_are_limited_per_address(call, method, path, limit):
    codes = {call(path, method).status_code for _ in range(limit)}
    assert codes == {200}

    limited = call(path, method)
    assert limited.status_code == 429
    assert 1 <= int(limited.headers["Retry-After"]) <= 60
    assert call(path, method, peer=OTHER_PEER).status_code == 200


def test_hourly_limit(call, redis_mock):
    key = f"ratelimit:mcp-oauth-start:hour:{PEER}"
    redis_mock.counts[key] = MCP_OAUTH_START_PER_HOUR - 1
    codes = [call("/mcp/oauth/register", "POST").status_code for _ in range(2)]
    assert codes == [200, 429]


def test_ipv6_counts_the_network(call):
    codes = [
        call("/mcp/oauth/register", "POST", peer=f"2001:db8:1:2::{n:x}").status_code
        for n in range(1, 62)
    ]
    assert codes == [200] * 60 + [429]
    other_network = call("/mcp/oauth/register", "POST", peer="2001:db8:1:3::1")
    assert other_network.status_code == 200


def test_counters_expire(call, redis_mock):
    """Every hit sets the expiry in the transaction of the count: a lost answer
    must not leave a key with an address behind (EXAMCRAFT-438)."""
    for _ in range(2):
        call("/mcp/oauth/register", "POST")
    pipe = redis_mock.pipe
    assert [c.args[1] for c in pipe.expire.call_args_list] == [60, 3600] * 2
    assert [c.args[0] for c in pipe.expire.call_args_list] == [
        c.args[0] for c in pipe.incr.call_args_list
    ]


def test_log_names_the_counter(call):
    with patch("middleware.rate_limit.logger") as logger:
        for _ in range(61):
            call("/mcp/oauth/register", "POST")
    assert f"mcp-oauth-start:{PEER}" in logger.warning.call_args.args[0]


@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
@pytest.mark.parametrize(
    "path", ["/mcp", "/mcp/", "/mcp/.well-known/oauth-protected-resource"]
)
def test_transport_and_discovery_are_not_counted(call, redis_mock, method, path):
    assert {call(path, method).status_code for _ in range(5)} == {200}
    redis_mock.pipeline.assert_not_called()


@pytest.mark.parametrize("path", ["/mcp/other", "/mcpx", "/mcp//oauth/register"])
def test_other_paths_fall_under_the_general_limit(call, path):
    assert [call(path).status_code for _ in range(3)] == [200, 200, 429]


def test_web_and_sign_in_are_counted_separately(call):
    assert [call("/x").status_code for _ in range(3)] == [200, 200, 429]
    assert call("/mcp/oauth/authorize").status_code == 200


def test_x_forwarded_for_never_counts_for_the_sign_in(call, redis_mock, monkeypatch):
    """The web proxy does not serve /mcp, so the fallback for a missing proxy
    secret is not needed there."""
    monkeypatch.setenv("FLY_APP_NAME", "api")
    for n in range(3):
        call(
            "/mcp/oauth/register",
            "POST",
            headers={"X-Forwarded-For": f"192.0.2.{n}", "Fly-Client-IP": PEER},
        )
    assert redis_mock.counts[f"ratelimit:mcp-oauth-start:minute:{PEER}"] == 3


def test_redis_outage_lets_the_request_through(call, redis_mock):
    """The sign-in stores its state in the same Redis and then answers with 503."""
    redis_mock.pipe.execute.side_effect = RedisConnectionError("down")
    assert call("/mcp/oauth/register", "POST").status_code == 200


def test_counters_do_not_share_keys(call, redis_mock, monkeypatch):
    monkeypatch.setenv("FLY_APP_NAME", "api")
    call("/mcp/oauth/register", "POST", headers={"Fly-Client-IP": PEER})
    sign_in = {key for key in redis_mock.counts if PEER in key}
    assert len(sign_in) == 2

    for key in sign_in:
        for text in (key, key.removeprefix("ratelimit:"), f"mcp-oauth-start:{PEER}"):
            call("/x", headers={"X-Forwarded-For": text})

    assert {redis_mock.counts[key] for key in sign_in} == {1}


def test_started_sign_ins_can_be_finished(call):
    """New sign-ins from a shared address must not stop those under way."""
    codes = [call("/mcp/oauth/register", "POST").status_code for _ in range(61)]
    assert codes[-1] == 429
    for method, path in (("POST", "consent"), ("GET", "callback"), ("POST", "token")):
        assert call(f"/mcp/oauth/{path}", method).status_code == 200


def test_every_sign_in_that_may_start_may_finish():
    """Two requests start a sign-in, three finish it."""
    for start, finish in (
        (MCP_OAUTH_START_PER_MINUTE, MCP_OAUTH_FINISH_PER_MINUTE),
        (MCP_OAUTH_START_PER_HOUR, MCP_OAUTH_FINISH_PER_HOUR),
    ):
        assert finish >= start // 2 * 3


def test_audit_log_has_one_entry_per_window(call):
    for _ in range(65):
        call("/mcp/oauth/register", "POST")
    call.audit.assert_called_once()
    assert call.audit.call_args.kwargs["limit_type"] == "mcp-oauth-start"
