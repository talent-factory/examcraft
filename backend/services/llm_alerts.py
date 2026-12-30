# core/backend/services/llm_alerts.py
"""Operational alerts for LLM outages (EXAMCRAFT-428).

Most callers of the LLM gateway handle an error themselves (chat message,
0-point stub, failed phase), so an outage never surfaced as an unhandled
exception or a failed task. ``AlertingTransport`` therefore sits below every
gateway client (see ``services.llm_gateway``) and sees each failed request, no
matter what the caller does with the error.

An alert is one ERROR log with ``specula_signal_type=operational_alert``. The
Specula collector turns it into a Telegram message. The text consists of fixed
sentences only: never the provider's error, a prompt or a user input.

The cooldown lives here because the notifier's own one is short (120 s) and
shared by all products. It is kept per service and cause in Redis, with a
per-process fallback while Redis is down.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from enum import StrEnum

import httpx
from redis.exceptions import RedisError

from config import observability
from services.redis_service import RedisService

logger = logging.getLogger(__name__)

ALERT_SIGNAL = "operational_alert"
# The Specula rule matches these two values: change them only together with
# otel-collector/custom.config.yaml in the specula repository.
ALERT_EVENT = "llm.call_failed"


class LlmFailureCause(StrEnum):
    PROVIDER_LIMIT = "provider_limit"
    CREDIT = "credit"
    GATEWAY_BUDGET = "gateway_budget"
    AUTH = "auth"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"


_CAUSE_TEXT = {
    LlmFailureCause.PROVIDER_LIMIT: "Nutzungs-Limit beim LLM-Anbieter erreicht",
    LlmFailureCause.CREDIT: "Guthaben oder Kontingent beim LLM-Anbieter aufgebraucht",
    LlmFailureCause.GATEWAY_BUDGET: "Budget des Virtual Keys im LLM-Gateway aufgebraucht",
    LlmFailureCause.AUTH: "Authentifizierung oder Berechtigung abgelehnt (API-Key)",
    LlmFailureCause.UNAVAILABLE: "LLM-Gateway oder Anbieter nicht erreichbar",
    LlmFailureCause.TIMEOUT: "LLM-Gateway antwortet nicht rechtzeitig",
}

# These may recover by themselves: report only if several calls fail within
# the window. The other causes need someone to act and are reported at once.
_MIN_FAILED_CALLS = {
    LlmFailureCause.UNAVAILABLE: 3,
    LlmFailureCause.TIMEOUT: 5,
}
_FAILURE_WINDOW_SECONDS = 600

_KEY_PREFIX = "llm_alert:"

# Fallback while Redis is down: key -> (count, expiry on the monotonic clock).
_local_state: dict[str, tuple[int, float]] = {}
_local_lock = threading.Lock()


def _cooldown_seconds() -> int:
    return int(os.getenv("LLM_ALERT_COOLDOWN_SECONDS", "1800"))


def classify_status(status_code: int, body: object) -> LlmFailureCause | None:
    """Cause of an HTTP error, or ``None`` if it is no outage.

    The body comes first: providers report an exhausted limit as 400 as well as
    429. A plain 4xx stays ``None``, because e.g. a too large embedding batch is
    split and sent again by the caller.
    """
    error = body.get("error", body) if isinstance(body, dict) else None
    if isinstance(error, dict):
        kinds = {str(error.get("type")), str(error.get("code"))}
        message = str(error.get("message") or "").lower()
        if "budget_exceeded" in kinds:
            return LlmFailureCause.GATEWAY_BUDGET
        if "api usage limits" in message:
            return LlmFailureCause.PROVIDER_LIMIT
        if (
            kinds
            & {"insufficient_quota", "billing_error", "billing_hard_limit_reached"}
            or "credit balance is too low" in message
            or "exceeded your current quota" in message
        ):
            return LlmFailureCause.CREDIT
    if status_code in (401, 403):
        return LlmFailureCause.AUTH
    if status_code >= 500:
        return LlmFailureCause.UNAVAILABLE
    return None


def _redis():
    return RedisService.get_llm_alert_client()


def _count(key: str, ttl: int) -> int:
    """Increment a counter that expires ``ttl`` seconds after its first hit."""
    key = f"{_KEY_PREFIX}{key}"
    try:
        client = _redis()
        # Set with expiry first, so that the key can never stay forever.
        if client.set(key, 1, nx=True, ex=ttl):
            return 1
        return int(client.incr(key))
    except RedisError:
        now = time.monotonic()
        with _local_lock:
            count, expires = _local_state.get(key, (0, 0.0))
            if expires <= now:
                count, expires = 0, now + ttl
            _local_state[key] = (count + 1, expires)
            return count + 1


def report_failure(cause: LlmFailureCause) -> None:
    """Log the alert for ``cause``, at most once per cooldown and service."""
    service = observability.current_service_name()
    needed = _MIN_FAILED_CALLS.get(cause, 1)
    if (
        needed > 1
        and _count(f"calls:{service}:{cause}", _FAILURE_WINDOW_SECONDS) < needed
    ):
        return
    cooldown = _cooldown_seconds()
    if _count(f"cooldown:{service}:{cause}", cooldown) > 1:
        return
    logger.error(
        "LLM-Aufrufe in %s schlagen fehl: %s. Nächste Meldung zu dieser Ursache "
        "frühestens in %d Minuten.",
        service,
        _CAUSE_TEXT[cause],
        cooldown // 60,
        extra={
            "specula_signal_type": ALERT_SIGNAL,
            "specula_origin": "llm_gateway",
            "specula_alert_event": ALERT_EVENT,
            "specula_alert_cause": cause.value,
        },
    )


def _cause_of_transport_error(exc: httpx.TransportError) -> LlmFailureCause:
    if isinstance(exc, (httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout)):
        return LlmFailureCause.TIMEOUT
    return LlmFailureCause.UNAVAILABLE


def _report(request: httpx.Request, cause: LlmFailureCause | None) -> None:
    """``report_failure`` for a request; never raises."""
    # The SDK repeats a failed call by itself. Count calls, not attempts.
    if cause is None or request.headers.get("x-stainless-retry-count", "0") != "0":
        return
    try:
        report_failure(cause)
    except Exception:
        logger.warning("LLM alert could not be reported", exc_info=True)


def _buffered(response: httpx.Response, raw: bytes) -> httpx.Response:
    """The same response with its (still encoded) body in memory."""
    return httpx.Response(
        response.status_code,
        headers=response.headers,
        stream=httpx.ByteStream(raw),
        extensions=response.extensions,
    )


def _cause_of_response(response: httpx.Response, raw: bytes) -> LlmFailureCause | None:
    body = None
    try:
        body = httpx.Response(200, headers=response.headers, content=raw).json()
    except Exception:  # noqa: BLE001 - not JSON or broken encoding: the status decides
        pass
    return classify_status(response.status_code, body)


def _log_fallback(response: httpx.Response) -> None:
    if response.headers.get("x-litellm-attempted-fallbacks", "0") != "0":
        logger.warning("LLM gateway answered with a fallback model")


class AlertingTransport(httpx.BaseTransport):
    """Reports failed gateway requests; the caller gets the same result."""

    def __init__(self, inner: httpx.BaseTransport) -> None:
        self._inner = inner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        try:
            response = self._inner.handle_request(request)
            if not response.is_error:
                _log_fallback(response)
                return response
            try:
                raw = b"".join(response.stream)
            finally:
                response.close()
        except httpx.TransportError as exc:
            _report(request, _cause_of_transport_error(exc))
            raise
        _report(request, _cause_of_response(response, raw))
        return _buffered(response, raw)

    def close(self) -> None:
        self._inner.close()


class AsyncAlertingTransport(httpx.AsyncBaseTransport):
    """Async counterpart; Redis is asked in a thread, off the event loop."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            response = await self._inner.handle_async_request(request)
            if not response.is_error:
                _log_fallback(response)
                return response
            try:
                raw = b"".join([chunk async for chunk in response.stream])
            finally:
                await response.aclose()
        except httpx.TransportError as exc:
            await asyncio.to_thread(_report, request, _cause_of_transport_error(exc))
            raise
        await asyncio.to_thread(_report, request, _cause_of_response(response, raw))
        return _buffered(response, raw)

    async def aclose(self) -> None:
        await self._inner.aclose()


def describe_exception(exc: BaseException | None) -> str | None:
    """Safe text for an exception caused by an LLM call, else ``None``.

    The text of such an exception quotes the provider's error. Alerts that would
    otherwise contain ``str(exc)`` use this instead.
    """
    from openai import APIError
    from pydantic_ai.exceptions import ModelAPIError

    current, seen = exc, set()
    while current is not None and id(current) not in seen:
        if isinstance(current, (APIError, ModelAPIError)):
            status = getattr(current, "status_code", None)
            if status is None:
                reason = type(current).__name__
            else:
                cause = classify_status(status, getattr(current, "body", None))
                reason = _CAUSE_TEXT[cause] if cause else f"HTTP {status}"
            return f"{type(exc).__name__}: LLM-Aufruf fehlgeschlagen ({reason})"
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return None
