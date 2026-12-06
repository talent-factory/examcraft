"""Tests für die Celery-Heartbeats (SPECULA-29)."""

import logging
import threading

from config.observability import _error_or_heartbeat_filter


def _record(level, signal=None):
    r = logging.LogRecord("x", level, __file__, 1, "m", None, None)
    if signal:
        r.specula_signal_type = signal
    return r


def test_worker_heartbeat_task_logs_signal(monkeypatch):
    from unittest.mock import MagicMock

    from tasks import maintenance_tasks
    from tasks.maintenance_tasks import worker_heartbeat

    fake = MagicMock()
    monkeypatch.setattr(maintenance_tasks, "logger", fake)
    assert worker_heartbeat() == {"ok": True}
    fake.warning.assert_called_once()
    extra = fake.warning.call_args.kwargs["extra"]
    assert extra["specula_signal_type"] == "worker_heartbeat"
    assert _error_or_heartbeat_filter(
        _record(logging.WARNING, extra["specula_signal_type"])
    )


def test_heartbeat_is_scheduled_and_routed():
    from celery_app import WORKER_HEARTBEAT_INTERVAL_SECONDS, celery_app

    entry = celery_app.conf.beat_schedule["worker-heartbeat"]
    from tasks.maintenance_tasks import worker_heartbeat

    assert entry["task"] == worker_heartbeat.name
    assert worker_heartbeat.name in celery_app.tasks
    assert entry["schedule"] == WORKER_HEARTBEAT_INTERVAL_SECONDS
    assert (
        celery_app.conf.task_routes[entry["task"]]["queue"] == "maintenance_processing"
    )


def test_log_filter_passes_errors_and_heartbeats_only():
    assert _error_or_heartbeat_filter(_record(logging.ERROR))
    assert _error_or_heartbeat_filter(_record(logging.WARNING, "worker_heartbeat"))
    assert _error_or_heartbeat_filter(_record(logging.WARNING, "beat_heartbeat"))
    assert not _error_or_heartbeat_filter(_record(logging.WARNING))
    assert not _error_or_heartbeat_filter(_record(logging.WARNING, "other"))


def test_beat_heartbeat_loop_logs_repeatedly_until_stopped(monkeypatch):
    from unittest.mock import MagicMock

    import celery_app as module

    stop = threading.Event()
    calls = threading.Semaphore(0)
    fake = MagicMock()
    fake.warning.side_effect = lambda *a, **k: calls.release()
    monkeypatch.setattr(module, "logger", fake)
    t = threading.Thread(target=module._beat_heartbeat_loop, args=(0.01, stop))
    t.start()
    try:
        assert calls.acquire(timeout=2) and calls.acquire(timeout=2)
    finally:
        stop.set()
        t.join(2)
    assert not t.is_alive()
    extra = fake.warning.call_args.kwargs["extra"]
    assert extra["specula_signal_type"] == "beat_heartbeat"
    assert extra["specula_origin"] == "beat"
    assert _error_or_heartbeat_filter(
        _record(logging.WARNING, extra["specula_signal_type"])
    )


def test_beat_init_signal_starts_one_daemon_thread(monkeypatch):
    import celery_app as module
    from celery.signals import beat_init

    release = threading.Event()
    calls = []

    def fake_loop(interval, stop):
        calls.append(interval)
        release.wait(2)

    monkeypatch.setattr(module, "_beat_heartbeat_loop", fake_loop)
    monkeypatch.setattr(module, "_beat_heartbeat_thread", None)
    try:
        beat_init.send(sender=None)  # belegt die Signal-Registrierung
        first = module._beat_heartbeat_thread
        assert first is not None and first.daemon
        module._start_beat_heartbeat()  # idempotent solange der Thread lebt
        assert module._beat_heartbeat_thread is first
    finally:
        release.set()
        first.join(2)
    assert calls == [module.WORKER_HEARTBEAT_INTERVAL_SECONDS]
