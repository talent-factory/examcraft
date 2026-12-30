"""Tests für services.redis_service — DB-Partitionierung (TF-788, TF-815, TF-816)."""

import re
from pathlib import Path

import pytest

from services import redis_service
from services.redis_service import (
    REDIS_DB,
    REDIS_DB_ACTIVITY,
    REDIS_DB_MCP_OAUTH,
    REDIS_DB_OPS_ALERTS,
    REDIS_DB_RATELIMIT,
    REDIS_TIMEOUT_SECONDS,
    RedisService,
)

# Found by name, so that a new client cannot be forgotten here.
CLIENT_GETTERS = [
    name
    for name in dir(RedisService)
    if name.startswith("get_") and name.endswith("_client")
]


@pytest.mark.parametrize(
    "db_constant",
    [
        REDIS_DB_OPS_ALERTS,
        REDIS_DB_RATELIMIT,
        REDIS_DB_MCP_OAUTH,
        REDIS_DB_ACTIVITY,
    ],
)
def test_all_clients_share_one_db(db_constant):
    """TF-815/TF-816: Prod-Redis (Upstash) lehnt ``SELECT`` auf jeden
    Nicht-0-Index ab ("Only 0th database is supported!") — ein erster
    Fix-Versuch auf DB 3 (geteilt mit MCP-OAuth) scheiterte live mit demselben
    Fehler ("Selected DB: 3"), was zeigt: diese Instanz unterstützt wirklich
    nur DB 0. TF-816 hat denselben Befund für Ratelimit/MCP-OAuth bestätigt —
    alle teilen sich deshalb DB 0 statt eigene Indizes; disjunkte Key-Präfixe
    (``ratelimit:*``, ``mcp:*``, ``ops_alert:state:*``) halten die Keyspaces
    getrennt."""
    assert db_constant == REDIS_DB


@pytest.mark.parametrize(
    "getter_name,db_constant,attr_name",
    [
        ("get_ratelimit_client", REDIS_DB_RATELIMIT, "_ratelimit_client"),
        ("get_mcp_oauth_client", REDIS_DB_MCP_OAUTH, "_mcp_oauth_client"),
        ("get_ops_alert_client", REDIS_DB_OPS_ALERTS, "_ops_alert_client"),
        ("get_activity_client", REDIS_DB_ACTIVITY, "_activity_client"),
    ],
)
def test_get_client_uses_correct_db_and_caches_instance(
    getter_name, db_constant, attr_name
):
    setattr(RedisService, attr_name, None)
    try:
        getter = getattr(RedisService, getter_name)
        client = getter()
        assert client.connection_pool.connection_kwargs["db"] == db_constant
        assert getter() is client  # Singleton
    finally:
        RedisService.close_all()


def test_close_all_clears_every_client():
    RedisService.get_ratelimit_client()
    RedisService.get_mcp_oauth_client()
    RedisService.get_ops_alert_client()
    RedisService.get_activity_client()

    RedisService.close_all()

    assert RedisService._ratelimit_client is None
    assert RedisService._mcp_oauth_client is None
    assert RedisService._ops_alert_client is None
    assert RedisService._activity_client is None


def test_every_client_has_timeouts_and_no_retries():
    """EXAMCRAFT-438: without a timeout a silent Redis holds the caller forever;
    after one, nobody knows whether Redis ran the command."""
    assert "get_ratelimit_client" in CLIENT_GETTERS
    RedisService.close_all()
    try:
        for name in CLIENT_GETTERS:
            # The connection says what applies, not what was passed on.
            connection = getattr(RedisService, name)().connection_pool.make_connection()
            assert connection.socket_timeout == REDIS_TIMEOUT_SECONDS, name
            assert connection.socket_connect_timeout == REDIS_TIMEOUT_SECONDS, name
            assert connection.retry.get_retries() == 0, name
    finally:
        RedisService.close_all()


def test_no_client_bypasses_the_factory():
    """A client created elsewhere would again wait forever, as in the health
    check before EXAMCRAFT-438."""
    backend = Path(redis_service.__file__).resolve().parents[1]
    found = []
    for path in backend.rglob("*.py"):
        name = path.relative_to(backend)
        if {"tests", ".venv", "venv"} & set(name.parts):
            continue
        source = path.read_text(encoding="utf-8")
        if re.search(r"^\s*(?:import|from) redis\b", source, re.MULTILINE):
            created = re.findall(r"from_url\(|Redis\(|ConnectionPool\(", source)
            found += [name.as_posix()] * len(created)
    assert found == ["services/redis_service.py"]
