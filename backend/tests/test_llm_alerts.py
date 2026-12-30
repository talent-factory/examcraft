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
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError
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
    """``SET NX EX`` and ``INCR`` in one transaction, without expiry."""

    def __init__(self):
        self.values = {}
        self.ttls = {}
        self.results = []

    def pipeline(self, *, transaction):
        assert transaction
        self.results = []
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def set(self, key, value, *, nx, ex):
        assert nx and ex > 0
        self.ttls.setdefault(key, ex)
        self.results.append(self.values.setdefault(key, value) is value)

    def incr(self, key):
        self.values[key] += 1
        self.results.append(self.values[key])

    def execute(self):
        return self.results

    def exists(self, *keys):
        return sum(key in self.values for key in keys)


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
    monkeypatch.delenv("LLM_ALERT_COOLDOWN_SECONDS", raising=False)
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
        (400, _error("expired", "expired_key", 400), Cause.AUTH),
        (400, _error("Invalid model name passed in model=x"), Cause.MODEL),
        (404, _error("model not found"), Cause.MODEL),
        (408, None, Cause.TIMEOUT),
        (429, _error("Rate limit reached", "rate_limit_error"), Cause.RATE_LIMIT),
        # Normal control flow or a caller's mistake, not an outage.
        (400, TOO_LARGE_BODY, None),
        (422, None, None),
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

    closed = []

    class _Stream(httpx.SyncByteStream):
        def close(self):
            closed.append(True)

        def __iter__(self):
            yield raw[:20]
            yield raw[20:]

    gateway(lambda request: httpx.Response(400, headers=headers, stream=_Stream()))
    with pytest.raises(openai.BadRequestError) as exc:
        _embed()
    assert "usage limits" in exc.value.body["message"]
    assert len(alerts) == 1
    assert closed  # else the connection never returns to the pool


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


EMBEDDING = {
    "object": "list",
    "model": "m",
    "data": [{"object": "embedding", "index": 0, "embedding": [0.0]}],
    "usage": {"prompt_tokens": 1, "total_tokens": 1},
}


def _attempt(request):
    return int(request.headers["x-stainless-retry-count"])


def test_parallel_calls_that_recover_never_alert(alerts, gateway):
    """A gateway restart: every first attempt fails before any retry succeeds."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    together = Barrier(4, timeout=10)

    def answer(request):
        if _attempt(request) == 0:
            together.wait()
            return httpx.Response(503)
        return httpx.Response(200, json=EMBEDDING)

    gateway(answer)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _: _embed(), range(4)))
    assert not alerts


def test_recovered_calls_do_not_hide_a_partial_outage(alerts, gateway):
    recover = [False, False, True, False]

    def answer(request):
        ok = recover[0] and _attempt(request) == 1
        return httpx.Response(200, json=EMBEDDING) if ok else httpx.Response(503)

    gateway(answer)
    while recover:
        if recover[0]:
            _embed()
        else:
            with pytest.raises(openai.InternalServerError):
                _embed()
        recover.pop(0)
    assert [r.specula_alert_cause for r in alerts] == ["unavailable"]


def test_limit_that_only_shows_on_a_retry_is_reported(alerts, gateway):
    def answer(request):
        if _attempt(request) == 0:
            return httpx.Response(429, json=_error("Rate limit reached"))
        return httpx.Response(400, json=LIMIT_BODY)

    gateway(answer)
    with pytest.raises(openai.BadRequestError):
        _embed()
    assert [r.specula_alert_cause for r in alerts] == ["provider_limit"]


@pytest.mark.parametrize(
    "headers, attempts",
    [({}, 3), ({"retry-after": "3600"}, 1), ({"x-should-retry": "false"}, 1)],
)
def test_lasting_rate_limit_is_reported(alerts, gateway, headers, attempts):
    """Also if the SDK gives up before its last attempt."""
    seen = gateway(lambda request: httpx.Response(429, headers=headers))
    for count in (1, 2, 3):
        with pytest.raises(openai.RateLimitError):
            _embed()
        assert len(seen) == count * attempts
        assert len(alerts) == (count == 3)
    assert alerts[0].specula_alert_cause == "rate_limit"


def test_failures_that_the_caller_repeats_do_not_count(alerts, gateway):
    gateway(lambda request: httpx.Response(503))
    for _ in range(4):
        with llm_alerts.caller_retries(), pytest.raises(ModelHTTPError):
            _chat()
    assert not alerts
    for _ in range(3):
        with pytest.raises(ModelHTTPError):
            _chat()
    assert len(alerts) == 1


def test_an_older_outage_does_not_hide_another_task_failure(alerts):
    """The key was rejected, was replaced, and then tasks fail differently."""

    def error(status):
        return ModelHTTPError(status, "alias", {"message": "x"})

    llm_alerts.report_failure(Cause.AUTH)
    assert not llm_alerts.claim_alert("task:a", error(401))
    for status in (422, 503):
        assert llm_alerts.claim_alert("task:a", error(status))
        assert not llm_alerts.claim_alert("task:a", error(status))
    # Celery's substitute has lost its status: the reported outage covers it.
    assert not llm_alerts.claim_alert("task:a", openai.OpenAIError("x"))


@pytest.mark.parametrize(
    "error, cause",
    [
        (httpx.ReadTimeout("x"), Cause.TIMEOUT),
        (httpx.ConnectError("x"), Cause.UNAVAILABLE),
    ],
)
@pytest.mark.parametrize("call", ["_embed", "_chat"])
def test_connection_errors_have_the_cause_of_the_transport(
    alerts, gateway, error, cause, call
):
    def fail(request):
        raise error

    gateway(fail)
    with pytest.raises((openai.APIConnectionError, ModelAPIError)) as exc:
        globals()[call]()
    assert llm_alerts._find_llm_error(exc.value).cause is cause


@pytest.mark.parametrize("setting, seconds", [(None, 1800), ("600", 600)])
def test_cooldown_length(alerts, monkeypatch, setting, seconds):
    if setting:
        monkeypatch.setenv("LLM_ALERT_COOLDOWN_SECONDS", setting)
    llm_alerts.report_failure(Cause.AUTH)
    assert list(llm_alerts._redis().ttls.values()) == [seconds]


def test_alert_returns_after_the_cooldown_without_redis(alerts, monkeypatch):
    def down():
        raise RedisConnectionError("down")

    now = [1000.0]
    monkeypatch.setattr(llm_alerts, "_redis", down)
    monkeypatch.setattr(llm_alerts.time, "monotonic", lambda: now[0])
    for seconds, expected in ((0, 1), (1799, 1), (2, 2)):
        now[0] += seconds
        llm_alerts.report_failure(Cause.AUTH)
        assert len(alerts) == expected


@pytest.mark.parametrize("call", ["_embed", "_chat"])
@pytest.mark.parametrize(
    "error, cause",
    [
        (httpx.ConnectError(SECRET), "unavailable"),
        (httpx.ConnectTimeout(SECRET), "unavailable"),
        (httpx.RemoteProtocolError(SECRET), "unavailable"),
        (httpx.ReadTimeout(SECRET), "timeout"),
    ],
)
def test_sustained_outage_is_reported_once(alerts, gateway, error, cause, call):
    def fail(request):
        raise error

    gateway(fail)
    for count in range(1, 8):
        with pytest.raises((openai.APIConnectionError, ModelAPIError)):
            globals()[call]()
        assert len(alerts) == (count >= 3)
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
    # Visible in Specula, but no Telegram message.
    (record,) = alerts
    assert not hasattr(record, "specula_signal_type")


@pytest.mark.parametrize("value", ["30m", "", "0", "-5"])
def test_bad_cooldown_setting_does_not_cost_the_alert(alerts, monkeypatch, value):
    monkeypatch.setenv("LLM_ALERT_COOLDOWN_SECONDS", value)
    llm_alerts.report_failure(Cause.AUTH)
    llm_alerts.report_failure(Cause.AUTH)
    assert len(alerts) == 1 and "30 Minuten" in alerts[0].getMessage()


def test_repeated_use_of_the_fallback_model_is_reported(alerts, gateway):
    headers = {"x-litellm-attempted-fallbacks": "0"}
    gateway(lambda request: httpx.Response(200, json=EMBEDDING, headers=headers))
    for _ in range(4):
        _embed()
    assert not alerts
    headers["x-litellm-attempted-fallbacks"] = "1"
    for _ in range(4):
        _embed()
    assert [r.specula_alert_cause for r in alerts] == ["fallback"]
    assert "Ausweichmodell" in alerts[0].getMessage()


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
    text = llm_alerts.describe_exception(ModelHTTPError(422, "alias", {"message": "x"}))
    assert "HTTP 422" in text and "alias" not in text


def test_describe_exception_covers_connection_errors():
    request = httpx.Request("POST", "http://gw:4000")
    text = llm_alerts.describe_exception(openai.APITimeoutError(request=request))
    assert "APITimeoutError" in text


@pytest.mark.parametrize("exc", [None, RuntimeError("boom"), httpx.ReadTimeout("x")])
def test_describe_exception_ignores_other_errors(exc):
    assert llm_alerts.describe_exception(exc) is None


def test_describe_exception_does_not_blame_the_llm_for_a_later_bug():
    try:
        try:
            raise ModelHTTPError(400, "alias", LIMIT_BODY["error"])
        except ModelHTTPError:
            raise KeyError(SECRET)
    except KeyError as exc:
        text = llm_alerts.describe_exception(exc)
    assert text.startswith("KeyError: Fehler nach einem fehlgeschlagenen LLM-Aufruf")
    assert SECRET not in text


def test_describe_exception_survives_a_cycle():
    first, second = RuntimeError("a"), RuntimeError("b")
    first.__cause__, second.__cause__ = second, first
    assert llm_alerts.describe_exception(first) is None


def test_failed_task_alert_carries_no_provider_text(alerts):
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


@pytest.fixture
def task_log():
    import celery_app

    records = []
    handler = logging.Handler()
    handler.emit = records.append
    celery_app.logger.addHandler(handler)
    yield records
    celery_app.logger.removeHandler(handler)


def _tagged(records):
    return [r.specula_signal_type for r in records if hasattr(r, "specula_signal_type")]


@pytest.mark.parametrize("redis_down", [False, True])
@pytest.mark.parametrize(
    "answer, transport, task_failure",
    [
        (httpx.Response(400, json=LIMIT_BODY), 1, 0),
        # Not an outage for the transport: the failed task itself alerts.
        (httpx.Response(422, json=_error(SECRET)), 0, 1),
    ],
)
def test_failing_task_gives_one_alert_per_cooldown(
    alerts, gateway, task_log, monkeypatch, answer, transport, task_failure, redis_down
):
    """Through Celery's own tracer, which replaces unpicklable exceptions."""
    from celery_app import celery_app

    @celery_app.task(name="tests.llm_outage")
    def task():
        _embed()

    def down():
        raise RedisConnectionError("down")

    if redis_down:
        monkeypatch.setattr(llm_alerts, "_redis", down)
    gateway(lambda request: httpx.Response(answer.status_code, content=answer.content))
    try:
        for _ in range(3):
            assert task.apply().failed()
    finally:
        celery_app.tasks.pop("tests.llm_outage", None)
    assert _tagged(alerts) == ["operational_alert"] * transport
    assert _tagged(task_log) == ["celery_task_failure"] * task_failure
    failures = [r for r in task_log if "Celery task failed" in r.getMessage()]
    assert len(failures) == 3
    for record in failures:
        assert SECRET not in record.getMessage()
        assert "usage limits" not in record.getMessage()


def test_base_class_that_celery_substitutes_is_described():
    text = llm_alerts.describe_exception(openai.OpenAIError(f"400 - {SECRET}"))
    assert "LLM-Aufruf fehlgeschlagen" in text and SECRET not in text


def test_other_task_failures_keep_their_text_and_always_alert(alerts, task_log):
    from celery.signals import task_failure

    for _ in range(2):
        task_failure.send(sender=None, task_id="1", exception=RuntimeError("boom"))
    assert _tagged(task_log) == ["celery_task_failure"] * 2
    assert "boom" in task_log[0].getMessage()


def test_other_unhandled_exceptions_keep_their_trace(alerts):
    import main

    records = []
    handler = logging.Handler()
    handler.emit = records.append
    main.logger.addHandler(handler)
    scope = {"type": "http", "method": "GET", "path": "/x", "headers": []}
    scope["query_string"] = b""
    error = RuntimeError("boom")
    try:
        asyncio.run(main.app_unhandled_exception_handler(main.Request(scope), error))
    finally:
        main.logger.removeHandler(handler)
    assert _tagged(records) == ["unhandled_exception"]
    assert records[0].exc_info[1] is error


def test_unhandled_exception_alert_carries_no_provider_text(alerts, monkeypatch):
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
