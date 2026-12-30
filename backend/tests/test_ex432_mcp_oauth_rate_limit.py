"""EXAMCRAFT-432: the IP rate limit covers the sign-in endpoints below
``/mcp/oauth/`` with a counter of their own; the MCP transport stays exempt."""

from collections import Counter
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

import utils.client_address as client_address
from middleware.rate_limit import (
    MCP_OAUTH_REQUESTS_PER_HOUR,
    MCP_OAUTH_REQUESTS_PER_MINUTE,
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
    mock.incr.side_effect = incr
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
        patch("services.audit_service.AuditService.log_rate_limit_exceeded"),
    ):

        def _call(path, method="GET", peer=PEER, headers=None):
            client = TestClient(app, client=(peer, 1))
            return client.request(method, path, headers=headers)

        yield _call


@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/mcp/oauth/register"),
        ("GET", "/mcp/oauth/authorize"),
        ("POST", "/mcp/oauth/consent"),
        ("GET", "/mcp/oauth/callback"),
        ("POST", "/mcp/oauth/token"),
    ],
)
def test_sign_in_endpoints_are_limited_per_address(call, method, path):
    codes = {call(path, method).status_code for _ in range(60)}
    assert codes == {200}

    limited = call(path, method)
    assert limited.status_code == 429
    assert 1 <= int(limited.headers["Retry-After"]) <= 60
    assert call(path, method, peer=OTHER_PEER).status_code == 200


def test_hourly_limit(call, redis_mock):
    key = f"ratelimit:hour:mcp-oauth:{PEER}"
    redis_mock.counts[key] = MCP_OAUTH_REQUESTS_PER_HOUR - 1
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
    call("/mcp/oauth/register", "POST")
    assert [c.args[1] for c in redis_mock.expire.call_args_list] == [60, 3600]


def test_log_names_the_counter(call):
    with patch("middleware.rate_limit.logger") as logger:
        for _ in range(61):
            call("/mcp/oauth/register", "POST")
    assert f"mcp-oauth:{PEER}" in logger.warning.call_args.args[0]


@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
@pytest.mark.parametrize(
    "path", ["/mcp", "/mcp/", "/mcp/.well-known/oauth-protected-resource"]
)
def test_transport_and_discovery_are_not_counted(call, redis_mock, method, path):
    assert {call(path, method).status_code for _ in range(5)} == {200}
    redis_mock.incr.assert_not_called()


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
    assert redis_mock.counts[f"ratelimit:minute:mcp-oauth:{PEER}"] == 3


def test_redis_outage_lets_the_request_through(call, redis_mock):
    """The sign-in stores its state in the same Redis and then answers with 503."""
    redis_mock.incr.side_effect = RedisConnectionError("down")
    assert call("/mcp/oauth/register", "POST").status_code == 200


def test_one_address_can_connect_several_people_at_once():
    """One connection takes five requests, all from one address with a local
    client; a school shares one address."""
    assert MCP_OAUTH_REQUESTS_PER_MINUTE // 5 >= 10
    assert MCP_OAUTH_REQUESTS_PER_HOUR // 5 >= 50
