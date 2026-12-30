"""EXAMCRAFT-407: audit log and IP rate limit use the address of the person, and
no header sent by a client can change it."""

import logging
from collections import Counter
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

import utils.client_address as client_address
from middleware.rate_limit import RateLimitMiddleware
from models.auth import AuditLog
from services.audit_service import AuditService
from utils.client_address import get_client_address

SECRET = "s" * 64  # pragma: allowlist secret
PEER = "172.16.0.9"
NGINX = "198.51.100.20"  # what Fly Proxy sees when nginx calls the API
PERSON = "203.0.113.5"
OTHER_PERSON = "2001:db8::7"
FORGED = "192.0.2.66"

FORGED_HEADERS = {
    "X-Forwarded-For": FORGED,
    "X-Real-IP": FORGED,
    "Fly-Client-IP": FORGED,
    "X-Examcraft-Client-Ip": FORGED,
    "X-Examcraft-Proxy-Secret": "guessed",
}


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch):
    monkeypatch.delenv("FLY_APP_NAME", raising=False)
    monkeypatch.delenv("CLIENT_IP_PROXY_SECRET", raising=False)
    monkeypatch.setattr(client_address, "_last_reported", {})


@pytest.fixture
def on_fly(monkeypatch):
    monkeypatch.setenv("FLY_APP_NAME", "api")
    monkeypatch.setenv("CLIENT_IP_PROXY_SECRET", SECRET)


def _request(headers=(), peer=PEER) -> Request:
    items = headers.items() if isinstance(headers, dict) else headers
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [
                (name.lower().encode(), value.encode("latin-1"))
                for name, value in items
            ],
            "client": (peer, 1) if peer else None,
        }
    )


def _via_nginx(person: str, **extra: str) -> dict:
    return {
        "X-Forwarded-For": f"{FORGED}, {person}, {NGINX}",
        "Fly-Client-IP": NGINX,
        "X-Examcraft-Client-Ip": person,
        "X-Examcraft-Proxy-Secret": SECRET,
        **extra,
    }


# --- Address -----------------------------------------------------------------


@pytest.mark.parametrize("person", [PERSON, OTHER_PERSON])
def test_person_behind_nginx_and_fly(on_fly, person):
    assert get_client_address(_request(_via_nginx(person))) == person


@pytest.mark.parametrize("secret", ["guessed", "", "é" * 64, SECRET[:-1]])
def test_forwarded_address_without_valid_secret_is_ignored(on_fly, secret):
    """Direct call to the API: Fly Proxy replaced only Fly-Client-IP."""
    headers = {
        **FORGED_HEADERS,
        "Fly-Client-IP": PERSON,
        "X-Examcraft-Proxy-Secret": secret,
    }
    assert get_client_address(_request(headers)) == PERSON


@pytest.mark.parametrize("configured", ["", "  "])
def test_empty_configured_secret_accepts_nothing(monkeypatch, configured):
    monkeypatch.setenv("CLIENT_IP_PROXY_SECRET", configured)
    headers = {**FORGED_HEADERS, "X-Examcraft-Proxy-Secret": configured}
    assert get_client_address(_request(headers)) == PEER


def test_without_proxy_the_direct_address_stays():
    assert get_client_address(_request()) == PEER
    assert get_client_address(_request(FORGED_HEADERS)) == PEER
    assert get_client_address(_request(FORGED_HEADERS, peer=None)) is None


@pytest.mark.parametrize(
    "value", ["", "unknown", "1.2.3.4, 5.6.7.8", "fe80::1%" + "a" * 90]
)
def test_invalid_header_values_fall_back(on_fly, value):
    assert get_client_address(_request({"Fly-Client-IP": value})) == PEER
    headers = _via_nginx(PERSON, **{"X-Examcraft-Client-Ip": value})
    assert get_client_address(_request(headers)) == NGINX


def test_repeated_header_is_not_used(on_fly):
    headers = [("Fly-Client-IP", FORGED), ("Fly-Client-IP", PERSON)]
    assert get_client_address(_request(headers)) == PEER


@pytest.mark.parametrize(
    "headers,level",
    [
        ({"X-Examcraft-Proxy-Secret": "guessed"}, logging.WARNING),
        ({"X-Examcraft-Client-Ip": PERSON}, logging.WARNING),
        ({"X-Examcraft-Proxy-Secret": SECRET}, logging.ERROR),
    ],
    ids=["wrong secret", "nginx without secret", "secret without address"],
)
def test_faulty_setup_is_reported_once_per_interval(
    on_fly, monkeypatch, headers, level
):
    now = 1000.0
    monkeypatch.setattr(client_address.time, "monotonic", lambda: now)
    request = _request({"Fly-Client-IP": NGINX, **headers})
    with patch.object(client_address, "logger") as logger:
        assert get_client_address(request) == NGINX
        get_client_address(request)
        assert logger.log.call_count == 1
        now += 601
        get_client_address(request)
    assert logger.log.call_count == 2
    logged = str(logger.log.call_args_list)
    assert logger.log.call_args.args[0] == level
    for private in ("guessed", SECRET, PERSON, NGINX):
        assert private not in logged


def test_direct_call_and_valid_proxy_report_nothing(on_fly):
    with patch.object(client_address, "logger") as logger:
        get_client_address(_request({"Fly-Client-IP": PERSON}))
        get_client_address(_request(_via_nginx(PERSON)))
    logger.log.assert_not_called()


def test_spellings_of_one_address_are_unified(on_fly):
    headers = {"Fly-Client-IP": "2001:DB8:0:0::7"}
    assert get_client_address(_request(headers)) == "2001:db8::7"


def test_api_image_is_not_reachable_over_ipv6():
    """Other machines of the organisation connect over IPv6, past Fly Proxy, and
    could forge Fly-Client-IP."""
    dockerfile = Path(__file__).resolve().parents[1] / "Dockerfile.fly"
    assert '"--host", "0.0.0.0"' in dockerfile.read_text(encoding="utf-8")


# --- Audit log ---------------------------------------------------------------


def test_audit_row_holds_the_address_of_the_person(on_fly, test_db):
    AuditService.log_action(
        test_db,
        action="ex407_test",
        status=AuditService.STATUS_SUCCESS,
        request=_request(_via_nginx(PERSON)),
        commit=False,
    )
    row = test_db.query(AuditLog).filter(AuditLog.action == "ex407_test").one()
    assert row.ip_address == PERSON
    test_db.rollback()


# --- Rate limit --------------------------------------------------------------


@pytest.fixture
def limited():
    """App with a limit of 2 requests per minute; the counter ignores the minute
    in the key, so that the test does not depend on the clock."""
    app = FastAPI()

    @app.get("/x")
    def endpoint():
        return {}

    app.add_middleware(RateLimitMiddleware, requests_per_minute=2)
    counts: Counter = Counter()

    def incr(key: str) -> int:
        bucket = key.rsplit(":", 1)[0]
        counts[bucket] += 1
        return counts[bucket]

    redis = MagicMock()
    pipe = redis.pipeline.return_value
    pipe.execute.side_effect = lambda: [incr(*pipe.incr.call_args.args), True]
    with (
        patch(
            "middleware.rate_limit.RedisService.get_ratelimit_client",
            return_value=redis,
        ),
        patch("services.audit_service.AuditService.log_rate_limit_exceeded"),
    ):
        client = TestClient(app, client=(PEER, 1))
        yield lambda headers=None: client.get("/x", headers=headers).status_code


def test_people_behind_nginx_have_separate_limits(on_fly, limited):
    assert [limited(_via_nginx(PERSON)) for _ in range(3)] == [200, 200, 429]
    assert limited(_via_nginx(OTHER_PERSON)) == 200


def test_ipv6_limit_counts_the_network(on_fly, limited):
    """One connection has a whole /64; the next network is somebody else."""
    codes = [limited(_via_nginx(f"2001:db8:1:2::{n}")) for n in range(1, 4)]
    assert codes == [200, 200, 429]
    assert limited(_via_nginx("2001:db8:1:3::1")) == 200


def test_ipv4_addresses_in_ipv6_notation_stay_apart(on_fly, limited):
    codes = [limited(_via_nginx(f"::ffff:203.0.113.{n}")) for n in range(1, 5)]
    assert codes == [200] * 4


def test_ipv6_limit_before_the_secret_is_set(limited, monkeypatch):
    monkeypatch.setenv("FLY_APP_NAME", "api")
    codes = [limited({"X-Forwarded-For": f"2001:db8:1:2::{n}"}) for n in range(1, 4)]
    assert codes == [200, 200, 429]


@pytest.mark.parametrize("fly", [True, False])
def test_changing_forged_headers_does_not_reset_the_limit(limited, monkeypatch, fly):
    fixed = {}
    if fly:
        monkeypatch.setenv("FLY_APP_NAME", "api")
        monkeypatch.setenv("CLIENT_IP_PROXY_SECRET", SECRET)
        fixed = {"Fly-Client-IP": PERSON}
    codes = [
        limited({name: f"192.0.2.{n}" for name in FORGED_HEADERS} | fixed)
        for n in range(3)
    ]
    assert codes == [200, 200, 429]


@pytest.mark.parametrize("fly", [True, False])
def test_forged_testclient_address_does_not_switch_the_limit_off(
    limited, monkeypatch, fly
):
    if fly:
        monkeypatch.setenv("FLY_APP_NAME", "api")
    codes = [limited({"X-Forwarded-For": "testclient"}) for _ in range(3)]
    assert codes == [200, 200, 429]


def test_fly_without_secret_keeps_people_apart(limited, monkeypatch):
    """Before the secret is set all browser requests share NGINX as address;
    counting by it would lock everybody out."""
    monkeypatch.setenv("FLY_APP_NAME", "api")
    for n in range(4):
        headers = {"X-Forwarded-For": f"203.0.113.{n}", "Fly-Client-IP": NGINX}
        assert limited(headers) == 200


@pytest.mark.parametrize("secret,warnings", [("", 1), (SECRET, 0)])
def test_missing_secret_on_fly_is_logged_at_startup(monkeypatch, secret, warnings):
    monkeypatch.setenv("FLY_APP_NAME", "api")
    monkeypatch.setenv("CLIENT_IP_PROXY_SECRET", secret)
    with (
        patch("middleware.rate_limit.RedisService.get_ratelimit_client"),
        patch("middleware.rate_limit.logger", spec=logging.Logger) as logger,
    ):
        RateLimitMiddleware(FastAPI())
    assert logger.warning.call_count == warnings


# --- nginx -------------------------------------------------------------------


def test_nginx_sends_both_headers_in_every_proxy_location():
    frontend = Path(__file__).resolve().parents[2] / "frontend"
    if not (frontend / "nginx.conf").exists():
        pytest.skip("EXAMCRAFT-407: frontend not available (backend container)")
    lines = (frontend / "nginx.conf").read_text(encoding="utf-8").splitlines()
    conf = "\n".join(line for line in lines if not line.strip().startswith("#"))
    # Split at the top level only: a nested location inherits the headers as long as it
    # sets none itself (EXAMCRAFT-429), a top-level one inherits nothing.
    locations = [
        block for block in conf.split("\n    location ")[1:] if "proxy_pass " in block
    ]
    assert len(locations) == 2
    for block in locations:
        block, *nested = block.split("location ")
        assert not [inner for inner in nested if "proxy_set_header" in inner]
        assert "proxy_set_header X-Examcraft-Client-Ip $http_fly_client_ip;" in block
        assert (
            'proxy_set_header X-Examcraft-Proxy-Secret "${CLIENT_IP_PROXY_SECRET}";'
            in block
        )
    # The locations carry the session cookie and the secret.
    assert conf.count("proxy_ssl_verify ") == 1
    for directive in (
        "proxy_ssl_verify on;",
        "proxy_ssl_server_name on;",
        "proxy_ssl_name examcraft-api.fly.dev;",
        "proxy_ssl_trusted_certificate /etc/ssl/certs/ca-certificates.crt;",
    ):
        assert directive in conf.split("location ")[0]
    # Without the empty default nginx refuses to start.
    for name in ("Dockerfile.fly", "Dockerfile.production"):
        dockerfile = (frontend / name).read_text(encoding="utf-8")
        assert "/etc/nginx/templates/default.conf.template" in dockerfile
        assert 'ENV CLIENT_IP_PROXY_SECRET=""' in dockerfile
        assert 'ENV NGINX_ENVSUBST_FILTER="^CLIENT_IP_PROXY_SECRET$"' in dockerfile
        assert "RUN rm /etc/nginx/conf.d/default.conf" in dockerfile
