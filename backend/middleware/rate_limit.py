"""
Rate Limiting Middleware für ExamCraft AI
IP-based und User-based Rate Limiting mit Redis
"""

import anyio
from fastapi import Request, HTTPException, status
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from ipaddress import IPv6Address, ip_address, ip_network
from typing import Callable
import time
import logging

from services.redis_service import REDIS_TIMEOUT_SECONDS, RedisService
from utils.client_address import (
    PROXY_SECRET_ENV,
    get_client_address,
    proxy_secret_missing,
)

logger = logging.getLogger(__name__)

# The MCP transport checks a bearer token on every request, and the discovery
# documents are static. Everything else below /mcp is counted.
_MCP_TRANSPORT_PATHS = ("/mcp", "/mcp/")
_MCP_DISCOVERY_PREFIX = "/mcp/.well-known/"
_MCP_OAUTH_PREFIX = "/mcp/oauth/"
_MCP_OAUTH_FINISH_PATHS = (
    "/mcp/oauth/consent",
    "/mcp/oauth/callback",
    "/mcp/oauth/token",
)

# Connecting one client takes two requests to start (register, authorize) and
# three to finish (consent, callback, token). A local client sends all of them
# from the address of the person, and a school shares one address. Claude on the
# web sends register and token from the servers of Anthropic, which many people
# share. So one address can start 30 connections per minute and 150 per hour, the
# servers twice as many. The steps that finish a sign-in have a counter of their
# own with room for all of these: new sign-ins must not stop those under way.
MCP_OAUTH_START_PER_MINUTE = 60
MCP_OAUTH_START_PER_HOUR = 300
MCP_OAUTH_FINISH_PER_MINUTE = 120
MCP_OAUTH_FINISH_PER_HOUR = 600


# Threads for the rate limit check. It has its own share, so that a hanging Redis
# does not take the threads that endpoints and other code run in.
_RATE_LIMIT_THREADS = 40


def _limit_key(address: str) -> str:
    """One IPv6 connection usually gets a whole /64 and can change its address
    within it at will, so the network counts, not the single address."""
    try:
        parsed = ip_address(address)
    except ValueError:
        return address
    if not isinstance(parsed, IPv6Address):
        return address
    if parsed.ipv4_mapped:
        return str(parsed.ipv4_mapped)
    return str(ip_network((int(parsed), 64), strict=False))


def _count(client, key: str, ttl: int) -> int:
    """Count one hit. The expiry is set in the same transaction and every time:
    if an answer is lost, no key may stay behind for good, as it contains an
    address or a user id. The keys carry their time window, so that a later
    expiry does not prolong a limit."""
    pipe = client.pipeline()
    pipe.incr(key)
    pipe.expire(key, ttl)
    return pipe.execute()[0]


class RateLimitMiddleware(BaseHTTPMiddleware):
    """
    Rate Limiting Middleware

    Limits requests per IP address and per user
    Uses Redis for distributed rate limiting
    """

    def __init__(
        self,
        app,
        requests_per_minute: int = 60,
        requests_per_hour: int = 1000,
        enabled: bool = True,
    ):
        super().__init__(app)
        self.requests_per_minute = requests_per_minute
        self.requests_per_hour = requests_per_hour
        self.enabled = enabled
        self.redis_client = RedisService.get_ratelimit_client()
        self._thread_limiter = anyio.CapacityLimiter(_RATE_LIMIT_THREADS)
        if proxy_secret_missing():
            logger.warning(
                "%s is not set: the IP rate limit counts by X-Forwarded-For, which "
                "clients can forge, and the audit log stores the address of the "
                "web proxy.",
                PROXY_SECRET_ENV,
            )

    async def dispatch(self, request: Request, call_next: Callable):
        """Process request with rate limiting"""

        if not self.enabled:
            return await call_next(request)

        path = request.scope["path"]

        # Skip rate limiting for health check, infrastructure endpoints, and test clients
        if path in [
            "/health",
            "/docs",
            "/redoc",
            "/openapi.json",
            # TF-833/ADR-0007: session-authentifiziert, ~4 Heartbeats/Min/Person —
            # Institutionen hinter gemeinsamer NAT-IP würden sonst schnell an
            # das IP-Limit stossen. UserRateLimiter im Endpoint bleibt als
            # zweite Verteidigungslinie.
            "/api/v1/activity/heartbeat",
            *_MCP_TRANSPORT_PATHS,
        ] or path.startswith(_MCP_DISCOVERY_PREFIX):
            return await call_next(request)

        # Skip rate limiting for test clients (pytest TestClient)
        if request.client and request.client.host == "testclient":
            return await call_next(request)

        # Skip rate limiting for CORS preflight requests (OPTIONS)
        if request.method == "OPTIONS":
            return await call_next(request)

        # Check rate limits by client identifier (IP address)
        if path.startswith(_MCP_OAUTH_PREFIX):
            # The web proxy does not serve /mcp, so these requests carry the
            # address of the caller even without the proxy secret.
            address = _limit_key(get_client_address(request) or "unknown")
            # Own counters: working in the browser and connecting a client do not
            # use up each other's limit.
            if path in _MCP_OAUTH_FINISH_PATHS:
                limit_type = "mcp-oauth-finish"
                limits = (MCP_OAUTH_FINISH_PER_MINUTE, MCP_OAUTH_FINISH_PER_HOUR)
            else:
                limit_type = "mcp-oauth-start"
                limits = (MCP_OAUTH_START_PER_MINUTE, MCP_OAUTH_START_PER_HOUR)
            # The type comes first, so that the keys stay apart from the general ones.
            namespace = f"ratelimit:{limit_type}"
        else:
            address = self._get_client_ip(request)
            limit_type, namespace = "ip", "ratelimit"
            limits = (self.requests_per_minute, self.requests_per_hour)
        # The Redis client blocks, so it must stay off the event loop: a slow Redis
        # would otherwise hold up every request of the process (EXAMCRAFT-438).
        # The deadline ends the wait for a free thread; a check that has started
        # runs to its end. Without a thread in time, the request passes (fail open).
        result = None
        with anyio.move_on_after(REDIS_TIMEOUT_SECONDS):
            result = await anyio.to_thread.run_sync(
                self._check_rate_limit,
                namespace,
                address,
                *limits,
                limiter=self._thread_limiter,
            )
        if result is None:
            logger.error("Rate limit check skipped: no free thread in time")
            result = (False, 0, False)
        is_limited, retry_after, is_first = result

        if is_limited:
            logger.warning(f"Rate limit exceeded for {limit_type}:{address}")

            # Audit log: one entry per address and time window
            if is_first:
                try:
                    from database import SessionLocal
                    from services.audit_service import AuditService

                    db = SessionLocal()
                    AuditService.log_rate_limit_exceeded(
                        db, request=request, limit_type=limit_type
                    )
                    db.close()
                except Exception as e:
                    logger.error(f"Failed to log rate limit event: {e}")

            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content={
                    "detail": "Too many requests. Please try again later.",
                    "retry_after": retry_after,
                },
                headers={"Retry-After": str(retry_after)},
            )

        # Process request
        response = await call_next(request)

        return response

    def _get_client_ip(self, request: Request) -> str:
        """Address the limit is counted by"""
        if proxy_secret_missing():
            # Until the secret is set, every browser request has the address of
            # the web proxy. Counting by it would lock out all users together, so
            # the forgeable header stays in use for this case only.
            forwarded_for = request.headers.get("X-Forwarded-For")
            if forwarded_for:
                return _limit_key(forwarded_for.split(",")[0].strip())

        return _limit_key(get_client_address(request) or "unknown")

    def _check_rate_limit(
        self, namespace: str, address: str, per_minute: int, per_hour: int
    ) -> tuple[bool, int, bool]:
        """
        Check if client has exceeded rate limits

        Returns:
            (is_limited, retry_after_seconds, is_first_rejection_in_window)
        """
        try:
            current_time = int(time.time())

            # Check per-minute limit
            minute_key = f"{namespace}:minute:{address}:{current_time // 60}"
            minute_count = _count(self.redis_client, minute_key, 60)

            if minute_count > per_minute:
                retry_after = 60 - (current_time % 60)
                return True, retry_after, minute_count == per_minute + 1

            # Check per-hour limit
            hour_key = f"{namespace}:hour:{address}:{current_time // 3600}"
            hour_count = _count(self.redis_client, hour_key, 3600)

            if hour_count > per_hour:
                retry_after = 3600 - (current_time % 3600)
                return True, retry_after, hour_count == per_hour + 1

            return False, 0, False

        except Exception as e:
            logger.error(f"Rate limit check failed: {str(e)}")
            # On Redis failure, allow request (fail open). Whatever the MCP sign-in
            # has to store goes to the same Redis and then ends in a 503.
            return False, 0, False


class UserRateLimiter:
    """
    User-based Rate Limiter

    Can be used as a dependency in FastAPI endpoints
    for more granular rate limiting per user
    """

    def __init__(self, requests_per_minute: int = 30, requests_per_hour: int = 500):
        self.requests_per_minute = requests_per_minute
        self.requests_per_hour = requests_per_hour
        self.redis_client = RedisService.get_ratelimit_client()

    def check_limit(self, user_id: int) -> None:
        """
        Check if user has exceeded rate limits

        Raises:
            HTTPException: If rate limit exceeded
        """
        try:
            current_time = int(time.time())

            # Check per-minute limit
            minute_key = f"ratelimit:user:minute:{user_id}:{current_time // 60}"
            minute_count = _count(self.redis_client, minute_key, 60)

            if minute_count > self.requests_per_minute:
                retry_after = 60 - (current_time % 60)
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=f"Rate limit exceeded. Try again in {retry_after} seconds.",
                    headers={"Retry-After": str(retry_after)},
                )

            # Check per-hour limit
            hour_key = f"ratelimit:user:hour:{user_id}:{current_time // 3600}"
            hour_count = _count(self.redis_client, hour_key, 3600)

            if hour_count > self.requests_per_hour:
                retry_after = 3600 - (current_time % 3600)
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=f"Rate limit exceeded. Try again in {retry_after // 60} minutes.",
                    headers={"Retry-After": str(retry_after)},
                )

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"User rate limit check failed: {str(e)}")
            # On Redis failure, allow request (fail open)
            pass


class ImpersonationRateLimiter:
    """
    Per-admin rate limiter for starting impersonation sessions (TF-760).

    Bounds how many ``POST /users/{id}/impersonate`` attempts a single
    admin can make per hour and per day, independent of whether the
    attempt actually succeeds (nested/already-active/target-not-found
    attempts count too -- this is abuse protection on the endpoint, not
    a cap on live sessions).

    Unlike ``UserRateLimiter``, the Redis client is fetched fresh on
    every ``check()`` call rather than cached at construction time, so
    a single long-lived instance (e.g. a module-level singleton wired
    into an endpoint) can still be exercised in tests that patch
    ``RedisService.get_ratelimit_client``.

    ``check()`` intentionally mirrors ``RateLimitMiddleware._check_rate_limit``'s
    shape (pure decision, no exception) rather than ``UserRateLimiter.check_limit``'s
    (raises ``HTTPException`` directly) -- the caller needs the decision to also
    drive an audit log entry and a localized error message before raising.
    """

    def __init__(self, requests_per_hour: int = 10, requests_per_day: int = 30):
        self.requests_per_hour = requests_per_hour
        self.requests_per_day = requests_per_day

    def check(self, admin_user_id: int) -> tuple[bool, int]:
        """
        Check whether the admin has exceeded the hourly or daily limit.

        Returns:
            (is_limited, retry_after_seconds)
        """
        try:
            redis_client = RedisService.get_ratelimit_client()
            current_time = int(time.time())

            hour_key = (
                f"ratelimit:impersonation:hour:{admin_user_id}:{current_time // 3600}"
            )
            hour_count = _count(redis_client, hour_key, 3600)

            if hour_count > self.requests_per_hour:
                return True, 3600 - (current_time % 3600)

            day_key = (
                f"ratelimit:impersonation:day:{admin_user_id}:{current_time // 86400}"
            )
            day_count = _count(redis_client, day_key, 86400)

            if day_count > self.requests_per_day:
                return True, 86400 - (current_time % 86400)

            return False, 0

        except Exception as e:
            logger.error(f"Impersonation rate limit check failed: {str(e)}")
            # On Redis failure, allow the request through (fail open) --
            # blocking impersonation entirely during a Redis outage would
            # take support capability down with it.
            return False, 0


def rate_limit_dependency(requests_per_minute: int = 30, requests_per_hour: int = 500):
    """
    FastAPI dependency for user-based rate limiting

    Usage:
        @router.post("/expensive-operation")
        async def expensive_operation(
            user: User = Depends(get_current_user),
            _: None = Depends(rate_limit_dependency(requests_per_minute=10))
        ):
            ...
    """
    limiter = UserRateLimiter(requests_per_minute, requests_per_hour)

    async def check_rate_limit(user_id: int):
        limiter.check_limit(user_id)

    return check_rate_limit
