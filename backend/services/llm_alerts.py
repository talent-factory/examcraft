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
    MODEL = "model"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    FALLBACK = "fallback"


_CAUSE_TEXT = {
    LlmFailureCause.PROVIDER_LIMIT: "Nutzungs-Limit beim LLM-Anbieter erreicht",
    LlmFailureCause.CREDIT: "Guthaben oder Kontingent beim LLM-Anbieter aufgebraucht",
    LlmFailureCause.GATEWAY_BUDGET: "Budget des Virtual Keys im LLM-Gateway aufgebraucht",
    LlmFailureCause.AUTH: "Authentifizierung oder Berechtigung abgelehnt (API-Key)",
    LlmFailureCause.MODEL: "Modell oder Alias nicht verfügbar",
    LlmFailureCause.UNAVAILABLE: "LLM-Gateway oder Anbieter nicht erreichbar",
    LlmFailureCause.TIMEOUT: "LLM-Gateway antwortet nicht rechtzeitig",
    LlmFailureCause.FALLBACK: "Hauptmodell fällt aus, das Ausweichmodell antwortet",
}

# These may recover by themselves: report only if several calls fail within
# the window. The other causes need someone to act and are reported at once.
# The window is long because one portfolio phase may wait 300 s for its timeout.
_TRANSIENT_CAUSES = {
    LlmFailureCause.UNAVAILABLE,
    LlmFailureCause.TIMEOUT,
    LlmFailureCause.FALLBACK,
}
_MIN_TRANSIENT_FAILURES = 3
_FAILURE_WINDOW_SECONDS = 1800
_DEFAULT_COOLDOWN_SECONDS = 1800

_KEY_PREFIX = "llm_alert:"
_LLM_CALL_FAILED = "LLM-Aufruf fehlgeschlagen"

# Fallback while Redis is down: key -> (count, expiry on the monotonic clock).
_local_state: dict[str, tuple[int, float]] = {}
_local_lock = threading.Lock()


def _cooldown_seconds() -> int:
    """A bad value must not cost the alert: fall back to the default."""
    try:
        seconds = int(os.environ["LLM_ALERT_COOLDOWN_SECONDS"])
    except (KeyError, ValueError):
        return _DEFAULT_COOLDOWN_SECONDS
    return seconds if seconds > 0 else _DEFAULT_COOLDOWN_SECONDS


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
        if "expired_key" in kinds:  # LiteLLM answers 400
            return LlmFailureCause.AUTH
        if "invalid model name" in message:  # LiteLLM: alias unknown, also 400
            return LlmFailureCause.MODEL
    if status_code in (401, 403):
        return LlmFailureCause.AUTH
    if status_code == 404:
        return LlmFailureCause.MODEL
    if status_code == 408:  # LiteLLM: the provider did not answer in time
        return LlmFailureCause.TIMEOUT
    if status_code >= 500:
        return LlmFailureCause.UNAVAILABLE
    return None


def _redis():
    return RedisService.get_llm_alert_client()


def _count(key: str, ttl: int) -> int:
    """Increment a counter that expires ``ttl`` seconds after its first hit."""
    key = f"{_KEY_PREFIX}{key}"
    try:
        # One transaction: a key that expires in between would be created again
        # by INCR without an expiry and silence its cause for good.
        with _redis().pipeline(transaction=True) as pipe:
            pipe.set(key, 0, nx=True, ex=ttl)
            pipe.incr(key)
            return int(pipe.execute()[-1])
    except RedisError:
        now = time.monotonic()
        with _local_lock:
            count, expires = _local_state.get(key, (0, 0.0))
            if expires <= now:
                count, expires = 0, now + ttl
            _local_state[key] = (count + 1, expires)
            return count + 1


def _calls_key(cause: LlmFailureCause) -> str:
    return f"calls:{observability.current_service_name()}:{cause}"


def _forget_failures() -> None:
    """A repeated attempt succeeded: the failures before it were a blip."""
    keys = [
        _KEY_PREFIX + _calls_key(cause)
        for cause in (LlmFailureCause.UNAVAILABLE, LlmFailureCause.TIMEOUT)
    ]
    with _local_lock:
        for key in keys:
            _local_state.pop(key, None)
    try:
        _redis().delete(*keys)
    except RedisError:
        pass  # Redis is down: the local counters above are the ones in use.


def _outage_was_reported() -> bool:
    """Whether the transport has alerted about failed calls in this cooldown."""
    service = observability.current_service_name()
    keys = [
        f"{_KEY_PREFIX}cooldown:{service}:{cause}"
        for cause in LlmFailureCause
        if cause is not LlmFailureCause.FALLBACK  # those calls succeeded
    ]
    try:
        return _redis().exists(*keys) > 0
    except RedisError:
        now = time.monotonic()
        with _local_lock:
            return any(_local_state.get(key, (0, 0.0))[1] > now for key in keys)


def claim_alert(name: str, llm_error: str) -> bool:
    """Whether a failed task or unhandled exception may send its own alert.

    ``llm_error`` is the text of ``describe_exception``. Not if the transport has
    already reported the outage: one failed call must give one message. An error
    the transport does not report (e.g. 422) alerts once per cooldown.
    """
    service = observability.current_service_name()
    try:
        if _LLM_CALL_FAILED in llm_error and _outage_was_reported():
            return False
        key = f"cooldown:{service}:{name}:{llm_error}"
        return _count(key, _cooldown_seconds()) == 1
    except Exception:
        logger.error("LLM alert cooldown could not be checked", exc_info=True)
        return True


def report_failure(cause: LlmFailureCause) -> None:
    """Log the alert for ``cause``, at most once per cooldown and service."""
    service = observability.current_service_name()
    if (
        cause in _TRANSIENT_CAUSES
        and _count(_calls_key(cause), _FAILURE_WINDOW_SECONDS) < _MIN_TRANSIENT_FAILURES
    ):
        return
    cooldown = _cooldown_seconds()
    if _count(f"cooldown:{service}:{cause}", cooldown) > 1:
        return
    logger.error(
        "LLM-Störung in %s: %s. Nächste Meldung zu dieser Ursache "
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


def _is_retry(request: httpx.Request) -> bool:
    return request.headers.get("x-stainless-retry-count", "0") != "0"


def _report(request: httpx.Request, cause: LlmFailureCause | None) -> None:
    """``report_failure`` for a request; never raises."""
    # The SDK repeats a failed call by itself. Count calls, not attempts.
    if cause is None or _is_retry(request):
        return
    try:
        report_failure(cause)
    except Exception:
        # ERROR: the API process forwards and prints no warnings at all.
        logger.error("LLM alert could not be reported", exc_info=True)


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


def _needs_attention(request: httpx.Request, response: httpx.Response) -> bool:
    """Whether ``_after_success`` has work to do; almost never."""
    return _is_retry(request) or _used_fallback(response)


def _used_fallback(response: httpx.Response) -> bool:
    return response.headers.get("x-litellm-attempted-fallbacks", "0") != "0"


def _after_success(request: httpx.Request, response: httpx.Response) -> None:
    """Never raises."""
    if _used_fallback(response):
        _report(request, LlmFailureCause.FALLBACK)
    if _is_retry(request):
        try:
            _forget_failures()
        except Exception:
            logger.error("LLM failure counters could not be reset", exc_info=True)


class AlertingTransport(httpx.BaseTransport):
    """Reports failed gateway requests; the caller gets the same result."""

    def __init__(self, inner: httpx.BaseTransport) -> None:
        self._inner = inner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        try:
            response = self._inner.handle_request(request)
            if not response.is_error:
                if _needs_attention(request, response):
                    _after_success(request, response)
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
                if _needs_attention(request, response):
                    await asyncio.to_thread(_after_success, request, response)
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
    otherwise contain ``str(exc)`` use this instead. An error that only occurred
    while an LLM error was handled is described as such: it may be a separate bug.
    """
    from openai import OpenAIError
    from pydantic_ai.exceptions import ModelAPIError

    current, seen, only_context = exc, set(), False
    while current is not None and id(current) not in seen:
        # OpenAIError, not APIError: Celery replaces an exception that cannot be
        # pickled by its base class, which still quotes the provider.
        if isinstance(current, (OpenAIError, ModelAPIError)):
            status = getattr(current, "status_code", None)
            if status is None:
                reason = type(current).__name__
            else:
                cause = classify_status(status, getattr(current, "body", None))
                reason = _CAUSE_TEXT[cause] if cause else f"HTTP {status}"
            what = (
                "Fehler nach einem fehlgeschlagenen LLM-Aufruf"
                if only_context
                else _LLM_CALL_FAILED
            )
            return f"{type(exc).__name__}: {what} ({reason})"
        seen.add(id(current))
        only_context = only_context or current.__cause__ is None
        current = current.__cause__ or current.__context__
    return None
