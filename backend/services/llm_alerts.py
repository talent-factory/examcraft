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
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from enum import StrEnum
from typing import NamedTuple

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
    RATE_LIMIT = "rate_limit"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    FALLBACK = "fallback"


_CAUSE_TEXT = {
    LlmFailureCause.PROVIDER_LIMIT: "Nutzungs-Limit beim LLM-Anbieter erreicht",
    LlmFailureCause.CREDIT: "Guthaben oder Kontingent beim LLM-Anbieter aufgebraucht",
    LlmFailureCause.GATEWAY_BUDGET: "Budget des Virtual Keys im LLM-Gateway aufgebraucht",
    LlmFailureCause.AUTH: "Authentifizierung oder Berechtigung abgelehnt (API-Key)",
    LlmFailureCause.MODEL: "Modell oder Alias nicht verfügbar",
    LlmFailureCause.RATE_LIMIT: "Rate-Limit überschritten, auch nach Wiederholungen",
    LlmFailureCause.UNAVAILABLE: "LLM-Gateway oder Anbieter nicht erreichbar",
    LlmFailureCause.TIMEOUT: "LLM-Gateway antwortet nicht rechtzeitig",
    LlmFailureCause.FALLBACK: "Hauptmodell fällt aus, das Ausweichmodell antwortet",
}

# These may recover by themselves: report only if several calls fail within
# the window. The other causes need someone to act and are reported at once.
# The window is long because one portfolio phase may wait 300 s for its timeout.
_TRANSIENT_CAUSES = {
    LlmFailureCause.RATE_LIMIT,
    LlmFailureCause.UNAVAILABLE,
    LlmFailureCause.TIMEOUT,
    LlmFailureCause.FALLBACK,
}
_MIN_TRANSIENT_FAILURES = 3
_FAILURE_WINDOW_SECONDS = 1800
_DEFAULT_COOLDOWN_SECONDS = 1800

_KEY_PREFIX = "llm_alert:"

# The openai SDK does not wait longer than this for a retry (MAX_RETRY_AFTER_DELAY).
_SDK_MAX_RETRY_AFTER_SECONDS = 120

_caller_retries: ContextVar[bool] = ContextVar("llm_caller_retries", default=False)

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
    if status_code == 429:
        return LlmFailureCause.RATE_LIMIT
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


def _was_reported(cause: LlmFailureCause | None) -> bool:
    """Whether the transport has alerted about ``cause`` in this cooldown.

    ``None`` means the cause is unknown: any reported outage counts then.
    """
    service = observability.current_service_name()
    # Calls answered by the fallback model did not fail.
    causes = [cause] if cause else set(LlmFailureCause) - {LlmFailureCause.FALLBACK}
    keys = [f"{_KEY_PREFIX}cooldown:{service}:{c}" for c in causes]
    try:
        return _redis().exists(*keys) > 0
    except RedisError:
        now = time.monotonic()
        with _local_lock:
            return any(_local_state.get(key, (0, 0.0))[1] > now for key in keys)


def claim_alert(name: str, exc: BaseException) -> bool:
    """Whether a failed task or unhandled exception may send its own alert.

    Only for exceptions that ``describe_exception`` describes. Not if the
    transport has already reported the cause: one failed call must give one
    message. Everything else (e.g. a 422) alerts once per cooldown.
    """
    service = observability.current_service_name()
    try:
        found = _find_llm_error(exc)
        if found and not found.only_context:
            # The transport reports no plain 422. Without a status the cause is
            # unknown (exception replaced by Celery).
            reportable = found.cause is not None or found.status is None
            if reportable and _was_reported(found.cause):
                return False
        key = f"cooldown:{service}:{name}:{describe_exception(exc)}"
        return _count(key, _cooldown_seconds()) == 1
    except Exception:
        logger.error("LLM alert cooldown could not be checked", exc_info=True)
        return True


def report_failure(cause: LlmFailureCause) -> None:
    """Log the alert for ``cause``, at most once per cooldown and service."""
    service = observability.current_service_name()
    if (
        cause in _TRANSIENT_CAUSES
        and _count(f"calls:{service}:{cause}", _FAILURE_WINDOW_SECONDS)
        < _MIN_TRANSIENT_FAILURES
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


@contextmanager
def caller_retries() -> Iterator[None]:
    """For callers that repeat a failed call themselves: a transient failure
    inside this block is not final and does not count towards an alert."""
    token = _caller_retries.set(True)
    try:
        yield
    finally:
        _caller_retries.reset(token)


def _is_final(
    request: httpx.Request, response: httpx.Response | None, max_retries: int
) -> bool:
    """Whether neither the SDK nor the caller repeats this failed request."""
    if _caller_retries.get():
        return False
    if int(request.headers.get("x-stainless-retry-count", "0")) >= max_retries:
        return True
    if response is None:
        return False
    # The SDK gives up early in these two cases.
    if response.headers.get("x-should-retry") == "false":
        return True
    try:
        return float(response.headers["retry-after"]) > _SDK_MAX_RETRY_AFTER_SECONDS
    except (KeyError, ValueError):
        return False


def _report(
    request: httpx.Request,
    cause: LlmFailureCause | None,
    *,
    response: httpx.Response | None = None,
    max_retries: int,
) -> None:
    """``report_failure`` for a failed request; never raises."""
    try:
        if cause is None:
            return
        # Count failed calls, not attempts that a retry may still save.
        if cause in _TRANSIENT_CAUSES and not _is_final(request, response, max_retries):
            return
        report_failure(cause)
    except Exception:
        # ERROR: the API process forwards and prints no warnings at all.
        logger.error("LLM alert could not be reported", exc_info=True)


def _report_fallback() -> None:
    """The primary model failed, but the call succeeded; never raises."""
    try:
        report_failure(LlmFailureCause.FALLBACK)
    except Exception:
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


def _used_fallback(response: httpx.Response) -> bool:
    return response.headers.get("x-litellm-attempted-fallbacks", "0") != "0"


class AlertingTransport(httpx.BaseTransport):
    """Reports failed gateway requests; the caller gets the same result.

    ``max_retries`` is the setting of the SDK client above this transport.
    """

    def __init__(self, inner: httpx.BaseTransport, *, max_retries: int) -> None:
        self._inner = inner
        self._max_retries = max_retries

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        try:
            response = self._inner.handle_request(request)
            if not response.is_error:
                if _used_fallback(response):
                    _report_fallback()
                return response
            try:
                raw = b"".join(response.stream)
            finally:
                response.close()
        except httpx.TransportError as exc:
            cause = _cause_of_transport_error(exc)
            _report(request, cause, max_retries=self._max_retries)
            raise
        cause = _cause_of_response(response, raw)
        _report(request, cause, response=response, max_retries=self._max_retries)
        return _buffered(response, raw)

    def close(self) -> None:
        self._inner.close()


class AsyncAlertingTransport(httpx.AsyncBaseTransport):
    """Async counterpart; Redis is asked in a thread, off the event loop."""

    def __init__(self, inner: httpx.AsyncBaseTransport, *, max_retries: int) -> None:
        self._inner = inner
        self._max_retries = max_retries

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            response = await self._inner.handle_async_request(request)
            if not response.is_error:
                if _used_fallback(response):
                    await asyncio.to_thread(_report_fallback)
                return response
            try:
                raw = b"".join([chunk async for chunk in response.stream])
            finally:
                await response.aclose()
        except httpx.TransportError as exc:
            cause = _cause_of_transport_error(exc)
            await asyncio.to_thread(
                _report, request, cause, max_retries=self._max_retries
            )
            raise
        cause = _cause_of_response(response, raw)
        await asyncio.to_thread(
            _report, request, cause, response=response, max_retries=self._max_retries
        )
        return _buffered(response, raw)

    async def aclose(self) -> None:
        await self._inner.aclose()


class _LlmError(NamedTuple):
    type_name: str
    status: int | None
    cause: LlmFailureCause | None
    # Not the reason of the exception, only an error handled before it.
    only_context: bool


def _find_llm_error(exc: BaseException | None) -> _LlmError | None:
    """The LLM error in the chain of ``exc``, if there is one."""
    from openai import APIConnectionError, APITimeoutError, OpenAIError
    from pydantic_ai.exceptions import ModelAPIError

    current, seen, only_context = exc, set(), False
    while current is not None and id(current) not in seen:
        # OpenAIError, not APIError: Celery replaces an exception that cannot be
        # pickled by its base class, which still quotes the provider.
        if isinstance(current, (OpenAIError, ModelAPIError)):
            status = getattr(current, "status_code", None)
            source = current
            if status is None and isinstance(current.__cause__, APIConnectionError):
                source = current.__cause__  # pydantic-ai wraps it
            if status is not None:
                cause = classify_status(status, getattr(current, "body", None))
            elif isinstance(source, APITimeoutError):
                cause = LlmFailureCause.TIMEOUT
            elif isinstance(source, APIConnectionError):
                cause = LlmFailureCause.UNAVAILABLE
            else:
                cause = None
            return _LlmError(type(current).__name__, status, cause, only_context)
        seen.add(id(current))
        only_context = only_context or current.__cause__ is None
        current = current.__cause__ or current.__context__
    return None


def describe_exception(exc: BaseException | None) -> str | None:
    """Safe text for an exception caused by an LLM call, else ``None``.

    The text of such an exception quotes the provider's error. Alerts that would
    otherwise contain ``str(exc)`` use this instead. An error that only occurred
    while an LLM error was handled is described as such: it may be a separate bug.
    """
    found = _find_llm_error(exc)
    if found is None:
        return None
    if found.cause:
        reason = _CAUSE_TEXT[found.cause]
    else:
        reason = f"HTTP {found.status}" if found.status else found.type_name
    what = (
        "Fehler nach einem fehlgeschlagenen LLM-Aufruf"
        if found.only_context
        else "LLM-Aufruf fehlgeschlagen"
    )
    return f"{type(exc).__name__}: {what} ({reason})"
