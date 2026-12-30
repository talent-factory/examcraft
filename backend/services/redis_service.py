"""
Redis Service für ExamCraft AI
Session Management, Token Blacklist, Rate Limiting
"""

import redis
import json
import os
from typing import Optional, Dict, Any
import logging

logger = logging.getLogger(__name__)

# Redis Configuration
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")
REDIS_DB_SESSIONS = 0  # Database 0 for sessions
# TF-815 proved prod's Upstash Redis instance (`examcraft-redis`) rejects
# SELECT on ANY non-zero index ("ERR Only 0th database is supported!") — not
# just the specific index first suspected. A same-day fix that pointed
# ``REDIS_DB_OPS_ALERTS`` at DB 3 (shared with MCP OAuth at the time) still
# failed in prod with the identical error, just "Selected DB: 3" instead of
# "Selected DB: 4" — proving this Upstash instance only ever supports DB 0,
# full stop. TF-816 (audit) confirmed the same restriction necessarily
# applies to ``REDIS_DB_BLACKLIST``, ``REDIS_DB_RATELIMIT`` and
# ``REDIS_DB_MCP_OAUTH`` too — it's a server-level restriction, not something
# specific to the ops-alerts index, so there is nothing feature-specific left
# to verify. They had simply not visibly failed *yet* because their client
# singletons hold long-lived pooled connections from process boot that never
# needed to re-``SELECT``; a Redis restart/failover/pool exhaustion would
# have surfaced the identical error on any of them. Fail modes if left
# unfixed until that happened: rate limiting fails open silently (a Redis
# blip would disable it with no error to the client), and a blacklisted
# token (post logout/password-change) could be accepted again after a
# reconnect. All four non-session databases below therefore now share DB 0
# with sessions — isolation is via key prefix only (``session:*``/
# ``user_sessions:*``, ``blacklist:*``, ``ratelimit:*``, ``mcp:*``,
# ``ops_alert:state:*``, ``activity:presence:*`` (TF-833) — all disjoint,
# verified in TF-816).
REDIS_DB_BLACKLIST = REDIS_DB_SESSIONS  # was DB 1 pre-TF-816
REDIS_DB_RATELIMIT = REDIS_DB_SESSIONS  # was DB 2 pre-TF-816
REDIS_DB_MCP_OAUTH = REDIS_DB_SESSIONS  # was DB 3 pre-TF-816 (TF-726)
REDIS_DB_OPS_ALERTS = REDIS_DB_SESSIONS  # was DB 3/4 pre-TF-815-follow-up
REDIS_DB_ACTIVITY = REDIS_DB_SESSIONS  # TF-833, shares DB 0 from day one
REDIS_DB_LLM_ALERTS = REDIS_DB_SESSIONS  # EXAMCRAFT-428, prefix ``llm_alert:*``


class RedisService:
    """Redis Service für Session Management und Caching"""

    _session_client: Optional[redis.Redis] = None
    _blacklist_client: Optional[redis.Redis] = None
    _ratelimit_client: Optional[redis.Redis] = None
    _mcp_oauth_client: Optional[redis.Redis] = None
    _ops_alert_client: Optional[redis.Redis] = None
    _activity_client: Optional[redis.Redis] = None
    _llm_alert_client: Optional[redis.Redis] = None

    @classmethod
    def get_session_client(cls) -> redis.Redis:
        """Get Redis client for session storage"""
        if cls._session_client is None:
            cls._session_client = redis.from_url(
                REDIS_URL, db=REDIS_DB_SESSIONS, decode_responses=True
            )
            logger.info("Redis session client initialized")
        return cls._session_client

    @classmethod
    def get_blacklist_client(cls) -> redis.Redis:
        """Get Redis client for token blacklist.

        Shares physical DB 0 with sessions/rate-limiting/MCP-OAuth/ops-alerts
        (TF-816) — prod's Upstash instance only supports DB 0. Isolated from
        them purely by key prefix (``blacklist:*``).
        """
        if cls._blacklist_client is None:
            cls._blacklist_client = redis.from_url(
                REDIS_URL, db=REDIS_DB_BLACKLIST, decode_responses=True
            )
            logger.info("Redis blacklist client initialized")
        return cls._blacklist_client

    @classmethod
    def get_ratelimit_client(cls) -> redis.Redis:
        """Get Redis client for rate limiting.

        Shares physical DB 0 with sessions/blacklist/MCP-OAuth/ops-alerts
        (TF-816) — prod's Upstash instance only supports DB 0. Isolated from
        them purely by key prefix (``ratelimit:*``).
        """
        if cls._ratelimit_client is None:
            cls._ratelimit_client = redis.from_url(
                REDIS_URL, db=REDIS_DB_RATELIMIT, decode_responses=True
            )
            logger.info("Redis rate limit client initialized")
        return cls._ratelimit_client

    @classmethod
    def get_mcp_oauth_client(cls) -> redis.Redis:
        """Get Redis client for the MCP OAuth store.

        Backs dynamically-registered OAuth clients, bearer tokens, auth
        codes and OAuth state nonces (see premium/backend/mcp/store.py).
        Shared via REDIS_URL across every `examcraft-api` machine — unlike
        the previous per-machine JSON file on a Fly volume, which caused a
        registered client to be invisible to requests routed to a different
        machine (TF-726).

        Shares physical DB 0 with sessions/blacklist/rate-limiting/ops-alerts
        (TF-816) — prod's Upstash instance only supports DB 0. Isolated from
        them purely by key prefix (``mcp:*``).
        """
        if cls._mcp_oauth_client is None:
            cls._mcp_oauth_client = redis.from_url(
                REDIS_URL, db=REDIS_DB_MCP_OAUTH, decode_responses=True
            )
            logger.info("Redis MCP OAuth client initialized")
        return cls._mcp_oauth_client

    @classmethod
    def get_ops_alert_client(cls) -> redis.Redis:
        """Get Redis client for the Ops-Dashboard alert debounce state.

        Holds per-check-type state (last known status + last alert time) used
        by ``premium/backend/services/ops_alert_service.py`` to avoid
        re-sending a Telegram alert on every Beat tick while a threshold
        breach persists (TF-788). Own connection pool, but shares physical
        DB 0 with ``get_session_client`` (TF-815, see ``REDIS_DB_OPS_ALERTS``)
        — isolated from it purely by key prefix, not by DB index. Prod's
        Upstash instance only supports DB 0 at all (see the constant's
        comment), so this is not a stylistic choice.
        """
        if cls._ops_alert_client is None:
            cls._ops_alert_client = redis.from_url(
                REDIS_URL, db=REDIS_DB_OPS_ALERTS, decode_responses=True
            )
            logger.info("Redis ops-alert client initialized")
        return cls._ops_alert_client

    @classmethod
    def get_activity_client(cls) -> redis.Redis:
        """Get Redis client for the Live-Activity presence sorted sets (TF-833).

        Backs ``activity:presence:{bucket_id}`` — one sorted set per
        Kategorie-2-Bucket, member ``user_id``, score = last-heartbeat Unix
        timestamp (see ``premium/backend/services/activity_count_service.py``).
        Shares physical DB 0 with sessions/blacklist/rate-limiting/MCP-OAuth/
        ops-alerts (TF-816) — prod's Upstash instance only supports DB 0.
        Isolated from them purely by key prefix (``activity:presence:*``).
        """
        if cls._activity_client is None:
            cls._activity_client = redis.from_url(
                REDIS_URL, db=REDIS_DB_ACTIVITY, decode_responses=True
            )
            logger.info("Redis activity client initialized")
        return cls._activity_client

    @classmethod
    def get_llm_alert_client(cls) -> redis.Redis:
        """Get Redis client for the cooldown of LLM outage alerts (EXAMCRAFT-428).

        Used while a failed LLM call is on its way back to the caller, hence
        the short timeouts: ``services/llm_alerts.py`` has a local fallback.
        Shares physical DB 0 (TF-816), isolated by key prefix ``llm_alert:*``.
        """
        if cls._llm_alert_client is None:
            cls._llm_alert_client = redis.from_url(
                REDIS_URL,
                db=REDIS_DB_LLM_ALERTS,
                decode_responses=True,
                socket_connect_timeout=1,
                socket_timeout=1,
            )
            logger.info("Redis LLM alert client initialized")
        return cls._llm_alert_client

    @classmethod
    def close_all(cls):
        """Close all Redis connections"""
        if cls._session_client:
            cls._session_client.close()
            cls._session_client = None
        if cls._blacklist_client:
            cls._blacklist_client.close()
            cls._blacklist_client = None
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


class SessionStore:
    """Redis-based Session Store"""

    def __init__(self):
        self.client = RedisService.get_session_client()

    def create_session(
        self,
        session_id: str,
        user_id: int,
        data: Dict[str, Any],
        ttl_seconds: int = 604800,  # 7 days default
    ) -> bool:
        """
        Create a new session in Redis

        Args:
            session_id: Unique session identifier (e.g., refresh token JTI)
            user_id: User ID
            data: Session data (ip_address, user_agent, etc.)
            ttl_seconds: Time to live in seconds (default: 7 days)

        Returns:
            True if session created successfully
        """
        try:
            session_key = f"session:{session_id}"
            session_data = {"user_id": user_id, **data}

            # Store session with expiration
            self.client.setex(session_key, ttl_seconds, json.dumps(session_data))

            # Add to user's session set
            user_sessions_key = f"user_sessions:{user_id}"
            self.client.sadd(user_sessions_key, session_id)
            self.client.expire(user_sessions_key, ttl_seconds)

            logger.info(f"Session created: {session_id} for user {user_id}")
            return True

        except Exception as e:
            logger.error(f"Failed to create session {session_id}: {str(e)}")
            return False

    def get_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        """
        Get session data from Redis

        Args:
            session_id: Session identifier

        Returns:
            Session data or None if not found
        """
        try:
            session_key = f"session:{session_id}"
            session_data = self.client.get(session_key)

            if session_data:
                return json.loads(session_data)
            return None

        except Exception as e:
            logger.error(f"Failed to get session {session_id}: {str(e)}")
            return None

    def delete_session(self, session_id: str) -> bool:
        """
        Delete a session from Redis

        Args:
            session_id: Session identifier

        Returns:
            True if session deleted successfully
        """
        try:
            session_key = f"session:{session_id}"

            # Get user_id before deleting
            session_data = self.get_session(session_id)
            if session_data:
                user_id = session_data.get("user_id")

                # Remove from user's session set
                if user_id:
                    user_sessions_key = f"user_sessions:{user_id}"
                    self.client.srem(user_sessions_key, session_id)

            # Delete session
            self.client.delete(session_key)
            logger.info(f"Session deleted: {session_id}")
            return True

        except Exception as e:
            logger.error(f"Failed to delete session {session_id}: {str(e)}")
            return False

    def delete_user_sessions(self, user_id: int) -> int:
        """
        Delete all sessions for a user

        Args:
            user_id: User ID

        Returns:
            Number of sessions deleted
        """
        try:
            user_sessions_key = f"user_sessions:{user_id}"
            session_ids = self.client.smembers(user_sessions_key)

            count = 0
            for session_id in session_ids:
                if self.delete_session(session_id):
                    count += 1

            # Delete user sessions set
            self.client.delete(user_sessions_key)

            logger.info(f"Deleted {count} sessions for user {user_id}")
            return count

        except Exception as e:
            logger.error(f"Failed to delete user sessions for {user_id}: {str(e)}")
            return 0

    def get_user_sessions(self, user_id: int) -> list[str]:
        """
        Get all session IDs for a user

        Args:
            user_id: User ID

        Returns:
            List of session IDs
        """
        try:
            user_sessions_key = f"user_sessions:{user_id}"
            return list(self.client.smembers(user_sessions_key))
        except Exception as e:
            logger.error(f"Failed to get user sessions for {user_id}: {str(e)}")
            return []

    def extend_session(self, session_id: str, ttl_seconds: int = 604800) -> bool:
        """
        Extend session expiration time

        Args:
            session_id: Session identifier
            ttl_seconds: New time to live in seconds

        Returns:
            True if session extended successfully
        """
        try:
            session_key = f"session:{session_id}"
            return self.client.expire(session_key, ttl_seconds)
        except Exception as e:
            logger.error(f"Failed to extend session {session_id}: {str(e)}")
            return False


class TokenBlacklist:
    """Redis-based Token Blacklist for revoked tokens"""

    def __init__(self):
        self.client = RedisService.get_blacklist_client()

    def add_token(self, token_jti: str, ttl_seconds: int) -> bool:
        """
        Add a token to the blacklist

        Args:
            token_jti: JWT Token ID (JTI claim)
            ttl_seconds: Time until token expires naturally

        Returns:
            True if token added successfully
        """
        try:
            blacklist_key = f"blacklist:{token_jti}"
            self.client.setex(blacklist_key, ttl_seconds, "1")
            logger.info(f"Token added to blacklist: {token_jti}")
            return True
        except Exception as e:
            logger.error(f"Failed to blacklist token {token_jti}: {str(e)}")
            return False

    def is_token_blacklisted(self, token_jti: str) -> bool:
        """
        Check if a token is blacklisted

        Args:
            token_jti: JWT Token ID (JTI claim)

        Returns:
            True if token is blacklisted
        """
        try:
            blacklist_key = f"blacklist:{token_jti}"
            return self.client.exists(blacklist_key) > 0
        except Exception as e:
            logger.error(f"Failed to check blacklist for {token_jti}: {str(e)}")
            return False
