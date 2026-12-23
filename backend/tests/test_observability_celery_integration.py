"""Tests for the Celery -> observability wiring (TF-359, TF-865).

Covers the moving parts that made the Celery worker blind to errors, now on
top of specula-client-python/OTel instead of sentry_sdk:
1. init_worker_observability() wires Celery instrumentation; init_observability()
   (API process) does not.
2. Both stay a no-op unless OTEL_EXPORTER_ENDPOINT AND SPECULA_TEAM_API_KEY are set
   (the original silent gap this replaced: SENTRY_DSN alone left Sentry inert).
3. The celeryd_init signal actually invokes init_worker_observability() in the worker.
4. The SuperAdmin worker-error trigger dispatches a failing task and is gated.
"""

import logging
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import config.observability as observability
from main import app
from utils.auth_utils import get_current_superuser, get_current_user

_FAKE_ENDPOINT = "https://otel-collector.example.com"
_FAKE_TEAM_API_KEY = "fake-team-api-key"  # pragma: allowlist secret

# TF-1061: only for tests that assert real specula_client behaviour (its
# scrubbing, its SpeculaLogHandler). Wiring tests mock the specula_client calls
# and use _specula_client_available instead, so they also run in the public
# core/ mirror, which never has the private package.
requires_specula_client = pytest.mark.skipif(
    not observability.SPECULA_CLIENT_AVAILABLE,
    reason="TF-1061: prüft echtes specula-client-Verhalten, Paket nicht "
    "installiert (just install-specula)",
)


@pytest.fixture
def _specula_client_available(monkeypatch):
    """Pretend specula_client is importable, independent of the venv.

    Without the package _init(), instrument_app() and record_exception()
    return before reaching the mocked calls: the tests below would then fail
    or, worse, pass without exercising anything (TF-1061).
    """
    monkeypatch.setattr(observability, "SPECULA_CLIENT_AVAILABLE", True)


class _FakeSpan:
    """Records set_attribute()/record_exception() calls, mirroring the
    _FakeSpan in test_observability_context_middleware.py."""

    def __init__(self):
        self.attributes: dict[str, object] = {}
        self.recorded_exceptions: list[Exception] = []

    def set_attribute(self, key, value):
        self.attributes[key] = value

    def record_exception(self, exc):
        self.recorded_exceptions.append(exc)


@pytest.fixture(scope="module", autouse=True)
def _app_routers_registered():
    """Enter the app lifespan once so the admin routers exist.

    /api/admin/specula-test/worker-error is registered during startup, not at
    import time. Without this the three endpoint tests below only pass when
    some earlier test file happened to trigger a lifespan first — they 404 in
    any run order that puts this file early (TF-660).
    """
    with TestClient(app):
        pass


@pytest.mark.parametrize(
    ("environment", "registered"),
    [("development", True), ("production", False), (None, False)],
)
def test_public_smoke_routes_need_explicit_development(
    monkeypatch, environment, registered
):
    """EXAMCRAFT-8: an unset ENVIRONMENT must not mount the public routes."""
    if environment is None:
        monkeypatch.delenv("ENVIRONMENT", raising=False)
    else:
        monkeypatch.setenv("ENVIRONMENT", environment)
    # The app is shared and every startup appends its routers again, so only
    # look at what this startup adds.
    before = len(app.router.routes)

    with TestClient(app):
        added = {route.path for route in app.router.routes[before:]}

    assert "/api/admin/specula-test/worker-error" in added
    assert ("/api/specula-test/status" in added) is registered


# ---------------------------------------------------------------------------
# config/observability.py — instrumentation wiring + enable guard
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("_specula_client_available")
def test_init_worker_observability_enables_celery_instrumentation(monkeypatch):
    """init_worker_observability() must wire Celery instrumentation so worker
    tasks are captured; init_observability() (API process) must not."""
    captured = {}
    monkeypatch.setattr(
        observability, "init_tracing", lambda **kwargs: captured.update(kwargs)
    )
    monkeypatch.setattr(observability, "_attach_log_handler", lambda *a, **k: None)
    monkeypatch.setenv("OTEL_EXPORTER_ENDPOINT", _FAKE_ENDPOINT)
    monkeypatch.setenv("SPECULA_TEAM_API_KEY", _FAKE_TEAM_API_KEY)
    monkeypatch.setenv("ENVIRONMENT", "production")

    observability.init_worker_observability()

    assert captured["instrument_celery"] is True
    assert captured["service_name"] == observability.SERVICE_NAME_WORKER


@pytest.mark.usefixtures("_specula_client_available")
def test_init_observability_does_not_enable_celery_instrumentation(monkeypatch):
    """The API-process init must not instrument Celery — that would double
    up with the worker's own instrumentation had it shared a process."""
    captured = {}
    monkeypatch.setattr(
        observability, "init_tracing", lambda **kwargs: captured.update(kwargs)
    )
    monkeypatch.setattr(observability, "_attach_log_handler", lambda *a, **k: None)
    monkeypatch.setenv("OTEL_EXPORTER_ENDPOINT", _FAKE_ENDPOINT)
    monkeypatch.setenv("SPECULA_TEAM_API_KEY", _FAKE_TEAM_API_KEY)
    monkeypatch.setenv("ENVIRONMENT", "production")

    observability.init_observability()

    assert captured["instrument_celery"] is False
    assert captured["service_name"] == observability.SERVICE_NAME_API


@pytest.mark.usefixtures("_specula_client_available")
def test_init_observability_noop_without_specula_team_api_key(monkeypatch):
    """Without SPECULA_TEAM_API_KEY, tracing must not initialize — this was
    the original bug: OTEL_EXPORTER_ENDPOINT (nee SENTRY_DSN) alone left
    observability inert on both API and worker."""
    calls = {"n": 0}
    monkeypatch.setattr(
        observability,
        "init_tracing",
        lambda **kwargs: calls.__setitem__("n", calls["n"] + 1),
    )
    monkeypatch.setenv("OTEL_EXPORTER_ENDPOINT", _FAKE_ENDPOINT)
    monkeypatch.delenv("SPECULA_TEAM_API_KEY", raising=False)

    observability.init_observability()

    assert calls["n"] == 0


@pytest.mark.usefixtures("_specula_client_available")
def test_init_observability_noop_without_otel_exporter_endpoint(monkeypatch):
    """Enable-guard other half: a team key alone must still be a no-op, so a
    misconfigured deploy never calls init_tracing() with a None endpoint."""
    calls = {"n": 0}
    monkeypatch.setattr(
        observability,
        "init_tracing",
        lambda **kwargs: calls.__setitem__("n", calls["n"] + 1),
    )
    monkeypatch.delenv("OTEL_EXPORTER_ENDPOINT", raising=False)
    monkeypatch.setenv("SPECULA_TEAM_API_KEY", _FAKE_TEAM_API_KEY)

    observability.init_observability()

    assert calls["n"] == 0


@pytest.mark.usefixtures("_specula_client_available")
@pytest.mark.parametrize("environment", ["staging", "production"])
def test_disabled_state_logs_warning_in_staging_and_production(
    monkeypatch, caplog, environment
):
    """TF-359: a misconfigured staging/production deploy must be loud
    (WARNING), not an easily-missed INFO line -- the root logger sits at
    WARNING under uvicorn/celery, so INFO would be invisible there."""
    monkeypatch.delenv("OTEL_EXPORTER_ENDPOINT", raising=False)
    monkeypatch.delenv("SPECULA_TEAM_API_KEY", raising=False)
    monkeypatch.setenv("ENVIRONMENT", environment)

    with caplog.at_level(logging.INFO):
        observability.init_observability()

    matching = [r for r in caplog.records if "[Observability] Disabled" in r.message]
    assert len(matching) == 1
    assert matching[0].levelno == logging.WARNING


@pytest.mark.usefixtures("_specula_client_available")
@pytest.mark.parametrize("environment", ["development", "test"])
def test_disabled_state_logs_info_outside_staging_and_production(
    monkeypatch, caplog, environment
):
    """The same disabled state is only INFO in dev/test -- not a
    misconfiguration there, so it must not be loud."""
    monkeypatch.delenv("OTEL_EXPORTER_ENDPOINT", raising=False)
    monkeypatch.delenv("SPECULA_TEAM_API_KEY", raising=False)
    monkeypatch.setenv("ENVIRONMENT", environment)

    with caplog.at_level(logging.INFO):
        observability.init_observability()

    matching = [r for r in caplog.records if "[Observability] Disabled" in r.message]
    assert len(matching) == 1
    assert matching[0].levelno == logging.INFO


@pytest.mark.usefixtures("_specula_client_available")
@pytest.mark.parametrize(
    "environment,expected_sample_rate",
    [("development", 1.0), ("staging", 0.1), ("production", 0.1)],
)
def test_init_tracing_sample_rate_by_environment(
    monkeypatch, environment, expected_sample_rate
):
    """100% sampling in development, 10% everywhere else (including the
    previously-untested staging branch)."""
    captured = {}
    monkeypatch.setattr(
        observability, "init_tracing", lambda **kwargs: captured.update(kwargs)
    )
    monkeypatch.setattr(observability, "_attach_log_handler", lambda *a, **k: None)
    monkeypatch.setenv("OTEL_EXPORTER_ENDPOINT", _FAKE_ENDPOINT)
    monkeypatch.setenv("SPECULA_TEAM_API_KEY", _FAKE_TEAM_API_KEY)
    monkeypatch.setenv("ENVIRONMENT", environment)

    observability.init_observability()

    assert captured["sample_rate"] == expected_sample_rate


@pytest.mark.usefixtures("_specula_client_available")
def test_init_observability_survives_init_tracing_raising(monkeypatch, caplog):
    """Call-fail-open: an exception from specula_client.init_tracing() (bad
    endpoint, DNS failure, ...) must not prevent the process from finishing
    startup -- it degrades to "observability disabled" with a loud log."""

    def _boom(**kwargs):
        raise RuntimeError("collector unreachable")

    monkeypatch.setattr(observability, "init_tracing", _boom)
    monkeypatch.setenv("OTEL_EXPORTER_ENDPOINT", _FAKE_ENDPOINT)
    monkeypatch.setenv("SPECULA_TEAM_API_KEY", _FAKE_TEAM_API_KEY)
    monkeypatch.setenv("ENVIRONMENT", "production")

    with caplog.at_level(logging.CRITICAL):
        observability.init_observability()  # must not raise

    assert any(
        "Failed to initialize" in r.message and r.levelno == logging.CRITICAL
        for r in caplog.records
    )


@requires_specula_client
def test_attach_log_handler_registers_speculaloghandler_error_or_heartbeat_only(
    monkeypatch,
):
    """Exercises _attach_log_handler() for real (not monkeypatched away, see
    the other tests in this module) -- the ERROR-or-heartbeat filter is the
    only thing standing in for the retired sentry_sdk breadcrumb/event split;
    a regression to e.g. INFO would silently flood the collector. WARNING is
    the handler level only so SPECULA-29 heartbeats can pass; the filter
    still drops every untagged record below ERROR."""
    monkeypatch.setenv("OTEL_EXPORTER_ENDPOINT", _FAKE_ENDPOINT)
    monkeypatch.setenv("SPECULA_TEAM_API_KEY", _FAKE_TEAM_API_KEY)
    root_logger = logging.getLogger()
    handlers_before = list(root_logger.handlers)
    try:
        observability._attach_log_handler(
            observability.SERVICE_NAME_API, "production", "1.0.0"
        )
        new_handlers = [
            h
            for h in root_logger.handlers
            if isinstance(h, observability.SpeculaLogHandler)
        ]
        assert len(new_handlers) == 1
        assert new_handlers[0].level == logging.WARNING
        untagged = logging.LogRecord("x", logging.WARNING, __file__, 1, "m", None, None)
        assert not new_handlers[0].filter(untagged)

        # Calling it again must not duplicate the handler (dedup guard).
        observability._attach_log_handler(
            observability.SERVICE_NAME_API, "production", "1.0.0"
        )
        assert (
            len(
                [
                    h
                    for h in root_logger.handlers
                    if isinstance(h, observability.SpeculaLogHandler)
                ]
            )
            == 1
        )
    finally:
        root_logger.handlers = handlers_before


@pytest.mark.usefixtures("_specula_client_available")
def test_instrument_app_skips_instrumentation_when_disabled(monkeypatch):
    """instrument_app() must not even attempt instrument_fastapi_app() when
    unconfigured, rather than relying solely on that call's own no-op
    contract (see the module docstring)."""
    calls = {"n": 0}
    monkeypatch.setattr(
        observability,
        "instrument_fastapi_app",
        lambda *a, **k: calls.__setitem__("n", calls["n"] + 1),
    )
    monkeypatch.delenv("OTEL_EXPORTER_ENDPOINT", raising=False)
    monkeypatch.delenv("SPECULA_TEAM_API_KEY", raising=False)

    observability.instrument_app(app)

    assert calls["n"] == 0


@pytest.mark.usefixtures("_specula_client_available")
def test_instrument_app_instruments_when_configured(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        observability,
        "instrument_fastapi_app",
        lambda app_arg, **kwargs: captured.update(app=app_arg, **kwargs),
    )
    monkeypatch.setenv("OTEL_EXPORTER_ENDPOINT", _FAKE_ENDPOINT)
    monkeypatch.setenv("SPECULA_TEAM_API_KEY", _FAKE_TEAM_API_KEY)

    observability.instrument_app(app)

    assert captured["app"] is app
    assert captured["otel_exporter_endpoint"] == _FAKE_ENDPOINT
    assert captured["specula_team_api_key"] == _FAKE_TEAM_API_KEY


@pytest.mark.usefixtures("_specula_client_available")
def test_instrument_app_survives_instrument_fastapi_app_raising(monkeypatch, caplog):
    def _boom(*a, **k):
        raise RuntimeError("instrumentation failed")

    monkeypatch.setattr(observability, "instrument_fastapi_app", _boom)
    monkeypatch.setenv("OTEL_EXPORTER_ENDPOINT", _FAKE_ENDPOINT)
    monkeypatch.setenv("SPECULA_TEAM_API_KEY", _FAKE_TEAM_API_KEY)

    with caplog.at_level(logging.CRITICAL):
        observability.instrument_app(app)  # must not raise

    assert any(r.levelno == logging.CRITICAL for r in caplog.records)


def test_disabled_when_specula_client_unavailable_even_if_configured(
    monkeypatch, caplog
):
    """Package-fail-open (TF-865, core/ must never hard-depend on proprietary
    code, see module docstring): a public/OSS build without specula_client
    installed must stay disabled -- at INFO, not WARNING, since that's an
    expected state rather than a misconfiguration -- even if
    OTEL_EXPORTER_ENDPOINT/SPECULA_TEAM_API_KEY are (irrelevantly) set."""
    monkeypatch.setattr(observability, "SPECULA_CLIENT_AVAILABLE", False)
    monkeypatch.setenv("OTEL_EXPORTER_ENDPOINT", _FAKE_ENDPOINT)
    monkeypatch.setenv("SPECULA_TEAM_API_KEY", _FAKE_TEAM_API_KEY)
    monkeypatch.setenv("ENVIRONMENT", "production")
    init_tracing_calls = {"n": 0}
    monkeypatch.setattr(
        observability,
        "init_tracing",
        lambda **kwargs: init_tracing_calls.__setitem__(
            "n", init_tracing_calls["n"] + 1
        ),
    )

    with caplog.at_level(logging.INFO):
        observability.init_observability()

    assert init_tracing_calls["n"] == 0
    matching = [r for r in caplog.records if "[Observability] Disabled" in r.message]
    assert len(matching) == 1
    assert matching[0].levelno == logging.INFO


def test_record_exception_noop_when_specula_client_unavailable(monkeypatch):
    """record_exception() must still record the exception itself on the span
    (raw OTel API, no specula_client needed for that) but skip
    tags/extra_context entirely -- there is no scrub_pii() to run them
    through and no exporter for them to reach anyway."""
    monkeypatch.setattr(observability, "SPECULA_CLIENT_AVAILABLE", False)
    fake_span = _FakeSpan()
    monkeypatch.setattr(observability.trace, "get_current_span", lambda: fake_span)
    exc = ValueError("boom")

    observability.record_exception(exc, tags={"user_id": 7})  # must not raise

    assert fake_span.recorded_exceptions == [exc]
    assert "user_id" not in fake_span.attributes


# ---------------------------------------------------------------------------
# config/observability.py — set_span_tag()/record_exception() (no mocking of
# the functions under test themselves, only of the OTel span they write to)
# ---------------------------------------------------------------------------


def test_set_span_tag_sets_stringified_attribute(monkeypatch):
    fake_span = _FakeSpan()
    monkeypatch.setattr(observability.trace, "get_current_span", lambda: fake_span)

    observability.set_span_tag("user_id", 42)

    assert fake_span.attributes["user_id"] == "42"


def test_set_span_tag_falls_back_when_str_raises(monkeypatch):
    class _Unstringifiable:
        def __str__(self):
            raise RuntimeError("nope")

    fake_span = _FakeSpan()
    monkeypatch.setattr(observability.trace, "get_current_span", lambda: fake_span)

    observability.set_span_tag("bad", _Unstringifiable())  # must not raise

    assert fake_span.attributes["bad"] == "<unrepresentable value>"


@pytest.mark.usefixtures("_specula_client_available")
def test_record_exception_records_and_tags_span(monkeypatch):
    fake_span = _FakeSpan()
    monkeypatch.setattr(observability.trace, "get_current_span", lambda: fake_span)
    # Pass-through scrubber: the real scrubbing is covered by
    # test_record_exception_scrubs_sensitive_tags below.
    monkeypatch.setattr(
        observability, "scrub_pii", lambda value, *, extra_denylist=(): value
    )
    exc = ValueError("boom")

    observability.record_exception(
        exc, tags={"user_id": 7}, extra_context={"topic": "Heapsort"}
    )

    assert fake_span.recorded_exceptions == [exc]
    assert fake_span.attributes["user_id"] == "7"
    assert fake_span.attributes["extra.topic"] == "Heapsort"


@requires_specula_client
def test_record_exception_scrubs_sensitive_tags(monkeypatch):
    """Unlike the retired global EventScrubber, record_exception() is the
    only line of defence against a caller passing a sensitive field through
    tags/extra_context -- it must scrub, not just stringify."""
    fake_span = _FakeSpan()
    monkeypatch.setattr(observability.trace, "get_current_span", lambda: fake_span)

    observability.record_exception(
        ValueError("boom"),
        tags={"admin_password": "hunter2", "user_id": 7},
        extra_context={"api_key": "sk-secret"},
    )

    assert fake_span.attributes["admin_password"] == "[REDACTED]"
    assert fake_span.attributes["user_id"] == "7"
    assert fake_span.attributes["extra.api_key"] == "[REDACTED]"


@pytest.mark.usefixtures("_specula_client_available")
def test_record_exception_omits_tags_when_scrubbing_fails(monkeypatch):
    fake_span = _FakeSpan()
    monkeypatch.setattr(observability.trace, "get_current_span", lambda: fake_span)

    def _raising_scrub_pii(*args, **kwargs):
        raise TypeError("unsupported type")

    monkeypatch.setattr(observability, "scrub_pii", _raising_scrub_pii)
    exc = ValueError("boom")

    observability.record_exception(exc, tags={"user_id": 7})  # must not raise

    # The exception itself is still recorded -- only the (unscrubbable) tags
    # are dropped.
    assert fake_span.recorded_exceptions == [exc]
    assert "user_id" not in fake_span.attributes


# ---------------------------------------------------------------------------
# celery_app.py — fork-safe worker init via celeryd_init
# ---------------------------------------------------------------------------


def test_celeryd_init_signal_invokes_init_worker_observability(monkeypatch):
    """The worker must initialize observability on boot; main.py never runs there."""
    import celery_app  # noqa: F401  (import registers the celeryd_init receiver)
    import config.observability as observability_cfg
    from celery.signals import celeryd_init

    calls = {"n": 0}
    monkeypatch.setattr(
        observability_cfg,
        "init_worker_observability",
        lambda: calls.__setitem__("n", calls["n"] + 1),
    )

    celeryd_init.send(sender="test-worker")

    assert calls["n"] >= 1


# ---------------------------------------------------------------------------
# tasks/diagnostics_tasks.py — deliberate worker failure with task context
# ---------------------------------------------------------------------------


def test_trigger_test_error_raises_with_task_context(monkeypatch):
    """The diagnostic task must raise and tag user_id/topic so the verification
    event exercises the same triage path as a real worker failure."""
    from tasks.diagnostics_tasks import SpeculaPipelineTestError, trigger_test_error

    tags: dict[str, str] = {}
    monkeypatch.setattr(
        "tasks.diagnostics_tasks.set_span_tag",
        lambda k, v: tags.__setitem__(k, v),
    )

    with pytest.raises(SpeculaPipelineTestError):
        trigger_test_error.apply(kwargs={"user_id": 42}, throw=True)

    assert tags["user_id"] == "42"
    assert tags["topic"] == "specula-pipeline-test"
    assert tags["diagnostic"] == "true"


# ---------------------------------------------------------------------------
# api/specula_test.py — SuperAdmin worker-error endpoint (prod-safe)
# ---------------------------------------------------------------------------


def test_worker_error_endpoint_dispatches_for_superadmin(monkeypatch):
    """SuperAdmin can trigger the worker error; the task is dispatched onto a
    consumed queue and the Celery task id is returned for correlation."""
    import celery_app as celery_module

    sent = {}

    def _fake_send_task(name, **kwargs):
        sent["name"] = name
        sent["queue"] = kwargs.get("queue")
        sent["kwargs"] = kwargs.get("kwargs")
        return SimpleNamespace(id="fake-task-id")

    monkeypatch.setattr(celery_module.celery_app, "send_task", _fake_send_task)
    app.dependency_overrides[get_current_superuser] = lambda: SimpleNamespace(
        id=7, is_superuser=True
    )

    client = TestClient(app, raise_server_exceptions=True)
    resp = client.post("/api/admin/specula-test/worker-error")

    assert resp.status_code == 200
    body = resp.json()
    assert body["task_id"] == "fake-task-id"
    assert sent["name"] == "tasks.diagnostics_tasks.trigger_test_error"
    # Must target a queue the worker actually consumes, else it would never run.
    assert sent["queue"] == "question_generation"
    assert sent["kwargs"]["user_id"] == 7


def test_worker_error_endpoint_forbidden_for_non_superadmin(monkeypatch):
    """A normal authenticated user must be rejected with 403 — the real
    get_current_superuser guard runs because only get_current_user is faked."""
    import celery_app as celery_module

    def _boom(*args, **kwargs):  # pragma: no cover - must never be reached
        raise AssertionError("send_task must not run for a non-superadmin")

    monkeypatch.setattr(celery_module.celery_app, "send_task", _boom)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=11, is_superuser=False
    )

    client = TestClient(app, raise_server_exceptions=True)
    resp = client.post("/api/admin/specula-test/worker-error")

    assert resp.status_code == 403


def test_worker_error_endpoint_returns_503_when_broker_unreachable(monkeypatch):
    """If dispatch fails (broker down), the SuperAdmin must get an actionable
    503 — not an opaque 500 — so a degraded broker is distinguishable from a
    broken observability pipeline (mirrors the production dispatch path)."""
    import celery_app as celery_module

    def _broker_down(*args, **kwargs):
        raise ConnectionError("broker unreachable")

    monkeypatch.setattr(celery_module.celery_app, "send_task", _broker_down)
    app.dependency_overrides[get_current_superuser] = lambda: SimpleNamespace(
        id=7, is_superuser=True
    )

    client = TestClient(app, raise_server_exceptions=True)
    resp = client.post("/api/admin/specula-test/worker-error")

    assert resp.status_code == 503
    body = resp.json()
    assert body["error_code"] == "specula_test_queue_unavailable"
    # Passthrough (TF-295): english, no locale key, detail is the wire contract.
    assert body["detail"] == "Task queue unreachable — check broker/worker."
    assert "broker unreachable" not in body["detail"]


# ---------------------------------------------------------------------------
# api/specula_test.py — SuperAdmin unhandled-error endpoint (prod-safe, TF-871)
# ---------------------------------------------------------------------------


def test_unhandled_error_endpoint_reaches_global_handler_for_superadmin():
    """SuperAdmin can trigger a deliberately uncaught exception; it must NOT
    be swallowed by any endpoint-level try/except and must reach main.py's
    global app_unhandled_exception_handler — the actual production code path
    (logger.exception -> SpeculaLogHandler) for the examcraft-unhandled-
    exception trigger rule, which the dev-only /api/specula-test/error
    endpoint above cannot exercise in production."""
    app.dependency_overrides[get_current_superuser] = lambda: SimpleNamespace(
        id=7, is_superuser=True
    )

    client = TestClient(app, raise_server_exceptions=False)
    resp = client.post("/api/admin/specula-test/unhandled-error")

    assert resp.status_code == 500
    assert resp.json()["error_code"] == "internal_error"


def test_unhandled_error_endpoint_forbidden_for_non_superadmin():
    """A normal authenticated user must be rejected with 403 — the real
    get_current_superuser guard runs because only get_current_user is faked."""
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=11, is_superuser=False
    )

    client = TestClient(app, raise_server_exceptions=True)
    resp = client.post("/api/admin/specula-test/unhandled-error")

    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# TF-915: real signal_type tagging (unhandled_exception, celery_task_failure)
# ---------------------------------------------------------------------------


def test_unhandled_exception_handler_tags_signal_type(caplog):
    """main.py's global Exception handler must tag its log record with
    specula_signal_type=unhandled_exception, or even a REAL unhandled
    backend exception never reaches the examcraft-unhandled-exception
    trigger rule (the previous logger.exception() call had no extra=... at
    all — TF-915)."""
    app.dependency_overrides[get_current_superuser] = lambda: SimpleNamespace(
        id=7, is_superuser=True
    )

    with caplog.at_level(logging.ERROR, logger="main"):
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post("/api/admin/specula-test/unhandled-error")

    assert resp.status_code == 500
    matching = [
        r
        for r in caplog.records
        if getattr(r, "specula_signal_type", None) == "unhandled_exception"
    ]
    assert len(matching) == 1
    assert matching[0].specula_origin == "backend"


def test_task_failure_signal_logs_with_celery_task_failure_signal_type(caplog):
    """Every failing Celery task -- not just the TF-359 diagnostic one --
    must produce an ERROR log tagged specula_signal_type=celery_task_failure,
    or the examcraft-celery-task-failure trigger rule never fires in
    production (TF-915). Fires the real Celery signal rather than calling
    the receiver directly, so a signal (dis)connection regression would also
    be caught."""
    from celery.signals import task_failure

    import celery_app  # noqa: F401  (import registers the task_failure receiver)

    class _FakeTask:
        name = "tasks.example.some_task"

    with caplog.at_level(logging.ERROR, logger="celery_app"):
        task_failure.send(
            sender=_FakeTask(),
            task_id="fake-task-id",
            exception=RuntimeError("boom"),
            args=(),
            kwargs={},
            traceback=None,
            einfo=None,
        )

    matching = [
        r
        for r in caplog.records
        if getattr(r, "specula_signal_type", None) == "celery_task_failure"
    ]
    assert len(matching) == 1
    record = matching[0]
    assert record.levelno == logging.ERROR
    assert record.specula_origin == "worker"
    assert record.specula_task_name == "tasks.example.some_task"
    assert record.specula_task_id == "fake-task-id"


def test_after_setup_logger_signal_reattaches_observability(monkeypatch):
    """Celery's own logging setup (worker_hijack_root_logger=True, the
    default) wipes every root-logger handler AFTER celeryd_init already
    attached SpeculaLogHandler there -- silently destroying it. The
    after_setup_logger hook must re-run init_worker_observability() to
    restore it, or no worker log (including celery_task_failure) ever
    reaches Specula (TF-916)."""
    import celery_app  # noqa: F401  (import registers the after_setup_logger receiver)
    import config.observability as observability_cfg
    from celery.signals import after_setup_logger

    calls = {"n": 0}
    monkeypatch.setattr(
        observability_cfg,
        "init_worker_observability",
        lambda: calls.__setitem__("n", calls["n"] + 1),
    )

    after_setup_logger.send(sender=None, logger=logging.getLogger())

    assert calls["n"] >= 1


@requires_specula_client
def test_worker_hijack_root_logger_does_not_lose_speculaloghandler(monkeypatch):
    """End-to-end regression guard for the actual production bug (TF-916):
    simulate Celery's worker_hijack_root_logger=True wipe (root.handlers = [])
    between celeryd_init and after_setup_logger -- exactly what
    celery.app.log.Logging.setup_logging_subsystem() does -- and verify a
    SpeculaLogHandler is attached again afterwards. Without the
    after_setup_logger re-attach hook, this reproduces the bug: the handler
    attached during celeryd_init is gone and never comes back."""
    import celery_app  # noqa: F401  (import registers both signal receivers)
    from celery.signals import after_setup_logger, celeryd_init
    from specula_client.logging import SpeculaLogHandler

    monkeypatch.setenv("OTEL_EXPORTER_ENDPOINT", "https://otel-collector.example.com")
    monkeypatch.setenv("SPECULA_TEAM_API_KEY", "fake-team-api-key")
    monkeypatch.setenv("ENVIRONMENT", "production")

    root = logging.getLogger()
    original_handlers = list(root.handlers)
    try:
        celeryd_init.send(sender="test-worker")
        assert any(isinstance(h, SpeculaLogHandler) for h in root.handlers), (
            "precondition: celeryd_init must attach the handler first"
        )

        root.handlers = []  # simulate Celery's setup_logging_subsystem() wipe

        after_setup_logger.send(sender=None, logger=root)

        assert any(isinstance(h, SpeculaLogHandler) for h in root.handlers)
    finally:
        root.handlers = original_handlers
