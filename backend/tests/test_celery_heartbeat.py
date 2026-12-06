"""Tests für die Celery-Heartbeats (SPECULA-29)."""

import logging
import threading

from config.observability import _error_or_heartbeat_filter


def _record(level, signal=None):
    r = logging.LogRecord("x", level, __file__, 1, "m", None, None)
    if signal:
        r.specula_signal_type = signal
    return r


def test_worker_heartbeat_task_logs_signal(caplog):
    from tasks.maintenance_tasks import worker_heartbeat

    with caplog.at_level(logging.WARNING):
        assert worker_heartbeat() == {"ok": True}
    rec = next(r for r in caplog.records if r.message == "celery worker heartbeat")
    assert rec.levelno == logging.WARNING
    assert rec.specula_signal_type == "worker_heartbeat"


def test_heartbeat_is_scheduled_and_routed():
    from celery_app import WORKER_HEARTBEAT_INTERVAL_SECONDS, celery_app

    entry = celery_app.conf.beat_schedule["worker-heartbeat"]
    assert entry["task"] == "tasks.maintenance_tasks.worker_heartbeat"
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


def test_beat_heartbeat_loop_logs_signal(caplog):
    from celery_app import _beat_heartbeat_loop

    stop = threading.Event()
    t = threading.Thread(target=_beat_heartbeat_loop, args=(0.01, stop))
    with caplog.at_level(logging.WARNING):
        t.start()
        for _ in range(200):
            if any(r.message == "celery beat heartbeat" for r in caplog.records):
                break
            stop.wait(0.01)
        stop.set()
        t.join(2)
    rec = next(r for r in caplog.records if r.message == "celery beat heartbeat")
    assert rec.specula_signal_type == "beat_heartbeat"
    assert rec.specula_origin == "beat"
