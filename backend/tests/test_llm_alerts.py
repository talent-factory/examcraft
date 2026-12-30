# core/backend/tests/test_llm_alerts.py
"""EXAMCRAFT-428: LLM outages are reported even if the caller swallows them.

All tests use ``httpx.MockTransport`` below the real SDK clients; nothing here
reaches a gateway, Redis or a notifier.
"""

import asyncio
import logging

import httpx
import openai
import pytest
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelHTTPError
from redis.exceptions import ConnectionError as RedisConnectionError

import services.llm_gateway as gw
from config import observability
from services import llm_alerts
from services.llm_alerts import LlmFailureCause as Cause

SECRET = "GEHEIM-anna.muster"


def _error(message, type_=None, code=None):
    return {"error": {"message": message, "type": type_, "param": None, "code": code}}


# Shape of the incident of 2026-12-30: LiteLLM passes the provider's 400 on.
LIMIT_BODY = _error(
    "litellm.BadRequestError: AnthropicException - "
    '{"type":"error","error":{"type":"invalid_request_error","message":"You have '
    'reached your specified API usage limits. You will regain access on 2027-01-01."}}'
    f" {SECRET}. Received Model Group=examcraft/chat",
    "invalid_request_error",
    "400",
)
TOO_LARGE_BODY = _error("This model's maximum context length is 8192 tokens", None, 400)


class _FakeRedis:
    """``SET NX EX`` and ``INCR``; expiry is not needed within one test."""

    def __init__(self):
        self.values = {}

    def set(self, key, value, *, nx, ex):
        assert nx and ex > 0
        if key in self.values:
            return None
        self.values[key] = value
        return True

    def incr(self, key):
        self.values[key] += 1
        return self.values[key]


@pytest.fixture
def alerts(monkeypatch):
    """Alert log records of a process with a clean cooldown state."""
    records = []

    class _Collect(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = _Collect(level=logging.ERROR)
    llm_alerts.logger.addHandler(handler)
    redis = _FakeRedis()
    monkeypatch.setattr(llm_alerts, "_redis", lambda: redis)
    llm_alerts._local_state.clear()
    monkeypatch.setattr(observability, "_service_name", "examcraft-api")
    yield records
    llm_alerts.logger.removeHandler(handler)
    llm_alerts._local_state.clear()


@pytest.fixture
def gateway(monkeypatch):
    """Install ``handler`` as the network layer; returns the seen requests."""
    monkeypatch.setenv("LLM_GATEWAY_URL", "http://gw:4000")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setattr("openai._base_client.INITIAL_RETRY_DELAY", 0.0)
    monkeypatch.setattr("openai._base_client.MAX_RETRY_DELAY", 0.0)
    seen = []

    def install(handler):
        def handle(request):
            seen.append(request)
            return handler(request)

        for name in ("_network_transport", "_async_network_transport"):
            monkeypatch.setattr(gw, name, lambda: httpx.MockTransport(handle))
        return seen

    return install


def _embed():
    return gw.make_openai_client().embeddings.create(model="m", input=[SECRET])


def _chat():
    agent = Agent(gw.make_pydantic_model(gw.ALIAS_CHAT), output_type=str)
    return asyncio.run(agent.run(SECRET))


# --- classification -------------------------------------------------------


@pytest.mark.parametrize(
    "status, body, cause",
    [
        (400, LIMIT_BODY, Cause.PROVIDER_LIMIT),
        (429, LIMIT_BODY, Cause.PROVIDER_LIMIT),
        (400, _error("Your credit balance is too low to access"), Cause.CREDIT),
        (429, _error("quota", "insufficient_quota"), Cause.CREDIT),
        (429, _error("quota", None, "insufficient_quota"), Cause.CREDIT),
        (429, _error("Budget has been", "budget_exceeded"), Cause.GATEWAY_BUDGET),
        (401, _error("Authentication Error", "auth_error"), Cause.AUTH),
        (403, _error("no access", "key_model_access_denied"), Cause.AUTH),
        (500, _error("Connection error"), Cause.UNAVAILABLE),
        (503, None, Cause.UNAVAILABLE),
        (529, "overloaded", Cause.UNAVAILABLE),
        # Normal control flow or a caller's mistake, not an outage.
        (400, TOO_LARGE_BODY, None),
        (404, _error("model not found"), None),
        (422, None, None),
        (429, _error("Rate limit reached", "rate_limit_error"), None),
        (400, ["unexpected"], None),
    ],
)
def test_classify(status, body, cause):
    assert llm_alerts.classify_status(status, body) is cause


def test_error_body_may_come_without_its_envelope():
    """``openai.APIStatusError.body`` holds only the inner ``error`` object."""
    assert llm_alerts.classify_status(400, LIMIT_BODY["error"]) is Cause.PROVIDER_LIMIT


# --- transport ------------------------------------------------------------


def test_limit_error_of_the_sync_client_is_reported(alerts, gateway):
    gateway(lambda request: httpx.Response(400, json=LIMIT_BODY))
    with pytest.raises(openai.BadRequestError) as exc:
        _embed()
    # The caller still gets the complete original error.
    assert "usage limits" in exc.value.body["message"]
    assert len(alerts) == 1


def test_limit_error_of_the_async_client_is_reported(alerts, gateway):
    gateway(lambda request: httpx.Response(400, json=LIMIT_BODY))
    with pytest.raises(ModelHTTPError) as exc:
        _chat()
    assert exc.value.status_code == 400
    assert "usage limits" in str(exc.value.body)

    (record,) = alerts
    assert record.levelno == logging.ERROR
    assert record.specula_signal_type == "operational_alert"
    assert record.specula_alert_event == "llm.call_failed"
    assert record.specula_alert_cause == "provider_limit"
    # The forwarder sends the formatted record: no traceback, no foreign text.
    text = logging.Formatter().format(record)
    assert "examcraft-api" in text and "Limit" in text
    assert SECRET not in text and "Anthropic" not in text and "\n" not in text


def test_compressed_error_body_is_passed_on_unchanged(alerts, gateway):
    import gzip
    import json

    raw = gzip.compress(json.dumps(LIMIT_BODY).encode())
    headers = {"content-encoding": "gzip", "content-type": "application/json"}

    class _Stream(httpx.SyncByteStream):
        def __iter__(self):
            yield raw[:20]
            yield raw[20:]

    gateway(lambda request: httpx.Response(400, headers=headers, stream=_Stream()))
    with pytest.raises(openai.BadRequestError) as exc:
        _embed()
    assert "usage limits" in exc.value.body["message"]
    assert len(alerts) == 1


def test_too_large_request_is_not_reported(alerts, gateway):
    gateway(lambda request: httpx.Response(400, json=TOO_LARGE_BODY))
    for _ in range(5):
        with pytest.raises(openai.BadRequestError):
            _embed()
    assert not alerts


def test_repeated_errors_are_bundled_per_cause(alerts, gateway):
    answers = [LIMIT_BODY, LIMIT_BODY, _error("credit balance is too low"), LIMIT_BODY]
    gateway(lambda request: httpx.Response(400, json=answers.pop(0)))
    for _ in range(4):
        with pytest.raises(openai.BadRequestError):
            _embed()
    assert [r.specula_alert_cause for r in alerts] == ["provider_limit", "credit"]


def test_api_and_worker_report_independently(alerts, monkeypatch):
    """Both share one Redis database."""
    for service in ("examcraft-api", "examcraft-celery", "examcraft-api"):
        monkeypatch.setattr(observability, "_service_name", service)
        llm_alerts.report_failure(Cause.PROVIDER_LIMIT)
    assert len(alerts) == 2
    assert "examcraft-celery" in alerts[1].getMessage()


def test_single_outage_blip_with_sdk_retries_is_not_reported(alerts, gateway):
    seen = gateway(lambda request: httpx.Response(503))
    with pytest.raises(openai.InternalServerError):
        _embed()
    assert len(seen) == 3  # the SDK retried
    assert not alerts


@pytest.mark.parametrize(
    "error, cause",
    [
        (httpx.ConnectError(SECRET), "unavailable"),
        (httpx.ConnectTimeout(SECRET), "unavailable"),
        (httpx.RemoteProtocolError(SECRET), "unavailable"),
        (httpx.ReadTimeout(SECRET), "timeout"),
    ],
)
def test_sustained_outage_is_reported_once(alerts, gateway, error, cause):
    def fail(request):
        raise error

    gateway(fail)
    for _ in range(8):
        with pytest.raises(openai.APIConnectionError):
            _embed()
    assert [r.specula_alert_cause for r in alerts] == [cause]
    assert SECRET not in alerts[0].getMessage()


def test_redis_outage_still_reports_and_bundles(alerts, monkeypatch):
    class _Down:
        def __getattr__(self, name):
            def call(*args, **kwargs):
                raise RedisConnectionError("down")

            return call

    monkeypatch.setattr(llm_alerts, "_redis", lambda: _Down())
    for _ in range(3):
        llm_alerts.report_failure(Cause.AUTH)
        llm_alerts.report_failure(Cause.UNAVAILABLE)
    assert [r.specula_alert_cause for r in alerts] == ["auth", "unavailable"]


def test_broken_reporting_never_hides_the_original_error(alerts, gateway, monkeypatch):
    def broken(*args):
        raise ValueError("bug in the alert code")

    monkeypatch.setattr(llm_alerts, "report_failure", broken)
    gateway(lambda request: httpx.Response(400, json=LIMIT_BODY))
    with pytest.raises(openai.BadRequestError):
        _embed()


def test_success_reports_nothing_but_logs_a_used_fallback(alerts, gateway, monkeypatch):
    body = {
        "object": "list",
        "model": "m",
        "data": [{"object": "embedding", "index": 0, "embedding": [0.0]}],
        "usage": {"prompt_tokens": 1, "total_tokens": 1},
    }
    warnings = []
    monkeypatch.setattr(llm_alerts.logger, "warning", lambda *a: warnings.append(a))
    headers = [{}, {"x-litellm-attempted-fallbacks": "1"}]
    gateway(lambda request: httpx.Response(200, json=body, headers=headers.pop(0)))
    _embed()
    assert not warnings
    _embed()
    assert len(warnings) == 1 and not alerts


# --- exception text for other alerts --------------------------------------


def _wrapped_provider_error():
    from services.claude_service import ModelUnavailableError

    try:
        try:
            raise ModelHTTPError(400, "examcraft/generation", LIMIT_BODY["error"])
        except ModelHTTPError as exc:
            raise ModelUnavailableError(f"Gateway: {exc}") from exc
    except ModelUnavailableError as exc:
        return exc


def test_describe_exception_replaces_the_provider_text():
    text = llm_alerts.describe_exception(_wrapped_provider_error())
    assert "ModelUnavailableError" in text and "Limit" in text
    assert SECRET not in text and "Anthropic" not in text


def test_describe_exception_names_the_status_of_unclassified_errors():
    text = llm_alerts.describe_exception(ModelHTTPError(404, "alias", {"message": "x"}))
    assert "HTTP 404" in text and "alias" not in text


def test_describe_exception_covers_connection_errors():
    request = httpx.Request("POST", "http://gw:4000")
    text = llm_alerts.describe_exception(openai.APITimeoutError(request=request))
    assert "APITimeoutError" in text


@pytest.mark.parametrize("exc", [None, RuntimeError("boom"), httpx.ReadTimeout("x")])
def test_describe_exception_ignores_other_errors(exc):
    assert llm_alerts.describe_exception(exc) is None


def test_describe_exception_survives_a_cycle():
    first, second = RuntimeError("a"), RuntimeError("b")
    first.__cause__, second.__cause__ = second, first
    assert llm_alerts.describe_exception(first) is None


def test_failed_task_alert_carries_no_provider_text():
    from celery.signals import task_failure

    import celery_app

    records = []

    class _Collect(logging.Handler):
        def emit(self, record):
            records.append(record)

    class _FakeTask:
        name = "tasks.example.some_task"

    handler = _Collect()
    celery_app.logger.addHandler(handler)
    try:
        task_failure.send(
            sender=_FakeTask(),
            task_id="id-1",
            exception=_wrapped_provider_error(),
            args=(),
            kwargs={},
            traceback=None,
            einfo=None,
        )
    finally:
        celery_app.logger.removeHandler(handler)
    (record,) = [r for r in records if hasattr(r, "specula_signal_type")]
    assert record.specula_signal_type == "celery_task_failure"
    text = logging.Formatter().format(record)
    assert "tasks.example.some_task" in text and "Limit" in text
    assert SECRET not in text and "Anthropic" not in text


def test_unhandled_exception_alert_carries_no_provider_text(monkeypatch):
    import main

    records = []

    class _Collect(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = _Collect()
    main.logger.addHandler(handler)
    request = main.Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/x",
            "headers": [],
            "query_string": b"",
        }
    )
    try:
        response = asyncio.run(
            main.app_unhandled_exception_handler(request, _wrapped_provider_error())
        )
    finally:
        main.logger.removeHandler(handler)
    assert response.status_code == 500
    (record,) = [r for r in records if hasattr(r, "specula_signal_type")]
    text = logging.Formatter().format(record)
    assert "Limit" in text and SECRET not in text and "Anthropic" not in text


def test_first_initialised_service_names_the_process(monkeypatch):
    monkeypatch.setattr(observability, "_service_name", None)
    monkeypatch.delenv("OTEL_EXPORTER_ENDPOINT", raising=False)
    assert observability.current_service_name() == observability.SERVICE_NAME_API
    observability.init_worker_observability()
    observability.init_observability()
    assert observability.current_service_name() == observability.SERVICE_NAME_WORKER
