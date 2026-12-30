"""
Redis Service für ExamCraft AI
Clients for rate limiting, MCP sign-in, alerts and activity presence
"""

import logging
import os
from typing import Optional

import redis
from redis.backoff import NoBackoff
from redis.retry import Retry

logger = logging.getLogger(__name__)

# Redis Configuration
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")

# EXAMCRAFT-438: redis-py waits forever by default. The limit holds for the
# connection and for every single answer. API and Redis talk over the network,
# where an answer normally takes milliseconds; one second leaves room for a lost
# packet that is sent again or a new TLS connection. Much less would switch off
# the rate limit (it fails open) on ordinary jitter, much more would make every
# request wait that long while Redis hangs. A hanging Redis costs a caller one
# timeout, as the first error ends the rate limit check. Only answers that are
# slow but in time add up: two transactions, plus the handshake of a new
# connection.
REDIS_TIMEOUT_SECONDS = 1.0

# The only database index in use, see below.
REDIS_DB = 0
# TF-815 proved prod's Upstash Redis instance (`examcraft-redis`) rejects
# SELECT on ANY non-zero index ("ERR Only 0th database is supported!") — not
# just the specific index first suspected. A same-day fix that pointed
# ``REDIS_DB_OPS_ALERTS`` at DB 3 (shared with MCP OAuth at the time) still
# failed in prod with the identical error, just "Selected DB: 3" instead of
# "Selected DB: 4" — proving this Upstash instance only ever supports DB 0,
# full stop. TF-816 (audit) confirmed the same restriction necessarily
# applies to ``REDIS_DB_RATELIMIT`` and ``REDIS_DB_MCP_OAUTH`` too — it's a
# server-level restriction, not something specific to the ops-alerts index, so
# there is nothing feature-specific left to verify. They had simply not visibly failed *yet* because their client
# singletons hold long-lived pooled connections from process boot that never
# needed to re-``SELECT``; a Redis restart/failover/pool exhaustion would
# have surfaced the identical error on any of them, and rate limiting would
# have failed open silently. All databases below therefore share DB 0 —
# isolation is via key prefix only (``ratelimit:*``, ``help_message_rate:*``, the
# lock of the docs indexer, ``mcp:*``,
# ``ops_alert:state:*``, ``activity:presence:*`` (TF-833), ``llm_alert:*``) —
# all disjoint.
REDIS_DB_RATELIMIT = REDIS_DB  # was DB 2 pre-TF-816
REDIS_DB_MCP_OAUTH = REDIS_DB  # was DB 3 pre-TF-816 (TF-726)
REDIS_DB_OPS_ALERTS = REDIS_DB  # was DB 3/4 pre-TF-815-follow-up
REDIS_DB_ACTIVITY = REDIS_DB  # TF-833, shares DB 0 from day one
REDIS_DB_LLM_ALERTS = REDIS_DB  # EXAMCRAFT-428, prefix ``llm_alert:*``


class RedisService:
    """Shared Redis clients, one per purpose"""

    _ratelimit_client: Optional[redis.Redis] = None
    _mcp_oauth_client: Optional[redis.Redis] = None
    _ops_alert_client: Optional[redis.Redis] = None
    _activity_client: Optional[redis.Redis] = None
    _llm_alert_client: Optional[redis.Redis] = None

    @staticmethod
    def _create_client(db: int) -> redis.Redis:
        """Create a client. Every client comes from here, for the timeouts.

        No retries: after a timeout nobody knows whether Redis ran the command.
        A second try could count a request twice, or find an authorization code
        already consumed.
        """
        return redis.from_url(
            REDIS_URL,
            db=db,
            decode_responses=True,
            socket_connect_timeout=REDIS_TIMEOUT_SECONDS,
            socket_timeout=REDIS_TIMEOUT_SECONDS,
            retry=Retry(NoBackoff(), 0),
        )

    @classmethod
    def get_ratelimit_client(cls) -> redis.Redis:
        """Get Redis client for rate limiting.

        Shares physical DB 0 with MCP-OAuth/ops-alerts/activity
        (TF-816) — prod's Upstash instance only supports DB 0. Isolated from
        them purely by key prefix (``ratelimit:*``).
        """
        if cls._ratelimit_client is None:
            cls._ratelimit_client = cls._create_client(REDIS_DB_RATELIMIT)
            logger.info("Redis rate limit client initialized")
        return cls._ratelimit_client

    @classmethod
    def get_mcp_oauth_client(cls) -> redis.Redis:
        """Get Redis client for the MCP OAuth store.

        Backs dynamically-registered OAuth clients, bearer tokens, auth
        codes and OAuth state nonces.
        Shared via REDIS_URL across every `examcraft-api` machine — unlike
        the previous per-machine JSON file on a Fly volume, which caused a
        registered client to be invisible to requests routed to a different
        machine (TF-726).

        Shares physical DB 0 with rate-limiting/ops-alerts/activity
        (TF-816) — prod's Upstash instance only supports DB 0. Isolated from
        them purely by key prefix (``mcp:*``).
        """
        if cls._mcp_oauth_client is None:
            cls._mcp_oauth_client = cls._create_client(REDIS_DB_MCP_OAUTH)
            logger.info("Redis MCP OAuth client initialized")
        return cls._mcp_oauth_client

    @classmethod
    def get_ops_alert_client(cls) -> redis.Redis:
        """Get Redis client for the Ops-Dashboard alert debounce state.

        Holds per-check-type state (last known status + last alert time) to
        avoid re-sending a Telegram alert on every Beat tick while a threshold
        breach persists (TF-788). Own connection pool, but shares physical
        DB 0 with all other clients (TF-815, see ``REDIS_DB_OPS_ALERTS``)
        — isolated from them purely by key prefix, not by DB index. Prod's
        Upstash instance only supports DB 0 at all (see the constant's
        comment), so this is not a stylistic choice.
        """
        if cls._ops_alert_client is None:
            cls._ops_alert_client = cls._create_client(REDIS_DB_OPS_ALERTS)
            logger.info("Redis ops-alert client initialized")
        return cls._ops_alert_client

    @classmethod
    def get_activity_client(cls) -> redis.Redis:
        """Get Redis client for the Live-Activity presence sorted sets (TF-833).

        Backs ``activity:presence:{bucket_id}`` — one sorted set per
        Kategorie-2-Bucket, member ``user_id``, score = last-heartbeat Unix
        timestamp.
        Shares physical DB 0 with rate-limiting/MCP-OAuth/ops-alerts
        (TF-816) — prod's Upstash instance only supports DB 0.
        Isolated from them purely by key prefix (``activity:presence:*``).
        """
        if cls._activity_client is None:
            cls._activity_client = cls._create_client(REDIS_DB_ACTIVITY)
            logger.info("Redis activity client initialized")
        return cls._activity_client

    @classmethod
    def get_llm_alert_client(cls) -> redis.Redis:
        """Get Redis client for the cooldown of LLM outage alerts (EXAMCRAFT-428).

        Used while a failed LLM call is on its way back to the caller;
        ``services/llm_alerts.py`` has a local fallback.
        Shares physical DB 0 (TF-816), isolated by key prefix ``llm_alert:*``.
        """
        if cls._llm_alert_client is None:
            cls._llm_alert_client = cls._create_client(REDIS_DB_LLM_ALERTS)
            logger.info("Redis LLM alert client initialized")
        return cls._llm_alert_client

    @classmethod
    def close_all(cls):
        """Close all Redis connections"""
        if cls._ratelimit_client:
            cls._ratelimit_client.close()
            cls._ratelimit_client = None
        if cls._mcp_oauth_client:
            cls._mcp_oauth_client.close()
            cls._mcp_oauth_client = None
        if cls._ops_alert_client:
            cls._ops_alert_client.close()
            cls._ops_alert_client = None
        if cls._activity_client:
            cls._activity_client.close()
            cls._activity_client = None
        if cls._llm_alert_client:
            cls._llm_alert_client.close()
            cls._llm_alert_client = None
        logger.info("All Redis clients closed")
