"""
Celery Application Configuration
Handles asynchronous task processing with RabbitMQ broker
"""

from celery import Celery
from celery.schedules import crontab
from celery.signals import (
    after_setup_logger,
    beat_init,
    celeryd_init,
    task_failure,
    worker_before_create_process,
    worker_process_init,
)
from kombu import Exchange, Queue
from celery_control import ReconnectSafeControl
import gc
import os
import logging
import threading

logger = logging.getLogger(__name__)


# SPECULA-29: Intervall der Heartbeats. Der HyperDX-Check (Specula-Seite) muss
# deutlich länger als dieses Intervall sein (Empfehlung: >= 5 Minuten).
WORKER_HEARTBEAT_INTERVAL_SECONDS = 60.0

_beat_heartbeat_thread: threading.Thread | None = None


def _beat_heartbeat_loop(interval: float, stop: threading.Event) -> None:
    from config.observability import BEAT_HEARTBEAT_SIGNAL

    while not stop.is_set():
        logger.warning(
            "celery beat heartbeat",
            extra={
                "specula_signal_type": BEAT_HEARTBEAT_SIGNAL,
                "specula_origin": "beat",
            },
        )
        stop.wait(interval)


@beat_init.connect
def _start_beat_heartbeat(**_kwargs):
    """Log periodically from the beat process itself (SPECULA-29).

    Unabhängig vom Worker: beweist nur, dass der Beat-Prozess lebt, nicht dass
    der Tick-Loop läuft -- ob Beat tatsächlich plant, zeigt ``worker_heartbeat``. Daemon-Thread,
    endet mit dem Prozess; idempotent bei mehrfachem Signal.
    """
    global _beat_heartbeat_thread
    if _beat_heartbeat_thread is not None and _beat_heartbeat_thread.is_alive():
        return
    _beat_heartbeat_thread = threading.Thread(
        target=_beat_heartbeat_loop,
        args=(WORKER_HEARTBEAT_INTERVAL_SECONDS, threading.Event()),
        name="beat-heartbeat",
        daemon=True,
    )
    _beat_heartbeat_thread.start()


@celeryd_init.connect
def _init_worker_observability(**_kwargs):
    """Initialize observability in the Celery worker process (TF-359, TF-865).

    The FastAPI process calls ``init_observability()`` in ``main.py``; the
    worker runs ``celery -A celery_app worker`` and never imports ``main``, so
    without this hook the worker was blind to all task exceptions.

    ``celeryd_init`` fires once when the worker daemon boots, before the prefork
    pool spawns its children — the fork-safe entry point. Celery instrumentation
    (``instrument_celery=True`` in ``config/observability.py``) then propagates
    across forked children and on ``worker_max_tasks_per_child`` recycles.
    ``init_worker_observability()`` is a no-op unless ``OTEL_EXPORTER_ENDPOINT``
    and ``SPECULA_TEAM_API_KEY`` are set, so booting a worker locally without
    those stays silent.
    """
    from config.observability import init_worker_observability

    init_worker_observability()


@celeryd_init.connect
def _check_zitadel_user_delete_config(**_kwargs):
    """Warn at worker boot if the GDPR-deletion Zitadel service user is broken.

    A missing or wrong secret on ``examcraft-celery`` would otherwise only show
    up when the first scheduled deletion fails (EXAMCRAFT-134). Only checks in
    production; never blocks the worker start.
    """
    if os.getenv("ENVIRONMENT") != "production":
        return
    try:
        from services.zitadel_user_service import check_zitadel_user_delete_config

        check_zitadel_user_delete_config()  # logs an ERROR itself if not "ok"
    except Exception:
        logger.exception("Zitadel-Konfigurationsprüfung im Worker fehlgeschlagen")


@after_setup_logger.connect
def _reattach_observability_log_handler(**_kwargs):
    """Re-attach SpeculaLogHandler after Celery's own logging setup (TF-916).

    ``celery.app.log.Logging.setup_logging_subsystem()`` runs AFTER
    ``celeryd_init`` (the hook above) and, with the default
    ``worker_hijack_root_logger=True``, unconditionally wipes every root-
    logger handler (``root.handlers = []``) before installing its own --
    silently destroying the ``SpeculaLogHandler`` that ``celeryd_init``
    just attached. Without this second hook, NOTHING logged from the
    worker ever reaches Specula regardless of level or content (confirmed
    in production: even a deliberately-raised, correctly-tagged ERROR log
    never left the process -- root cause of the celery_task_failure
    trigger rule never firing, TF-915).

    ``after_setup_logger`` fires once, right after that wipe, making it the
    correct re-attachment point. Safe to call again: ``init_worker_observability()``
    is idempotent for the log-handler part (isinstance guard in
    ``_attach_log_handler``) and re-running the tracing setup is a no-op
    (OTel only honours the first ``set_tracer_provider()`` call per process).
    """
    from config.observability import init_worker_observability

    init_worker_observability()


@task_failure.connect
def _log_task_failure_for_observability(
    sender=None, task_id=None, exception=None, **_kwargs
):
    """Tag every failing task with specula_signal_type=celery_task_failure (TF-915).

    Celery's OTel instrumentation (``instrument_celery=True`` in
    ``config/observability.py``) already captures task failures as span
    exceptions for tracing, but the examcraft-celery-task-failure Specula
    trigger rule (TF-863) matches on a LOG record's ``specula.signal_type``
    attribute, not span data. Before this handler, only the TF-359 diagnostic
    task (``tasks/diagnostics_tasks.py::trigger_test_error``) ever logged
    anything at all -- a genuine production task failure never reached
    specula-notifier. Global handler, not per-task logging, so newly added
    tasks are covered automatically.

    The text goes to Telegram: for a failed LLM call it names the cause instead
    of the exception text, which quotes the provider's error (EXAMCRAFT-428).
    An outage that the LLM transport has already reported is logged only.
    """
    from services.llm_alerts import claim_alert, describe_exception

    task_name = getattr(sender, "name", "unknown")
    llm_error = describe_exception(exception)
    extra = {
        "specula_signal_type": "celery_task_failure",
        "specula_origin": "worker",
        "specula_task_name": task_name,
        "specula_task_id": str(task_id) if task_id else "",
    }
    if llm_error and not claim_alert(f"task:{task_name}", exception):
        del extra["specula_signal_type"]
    logger.error(
        "Celery task failed: %s (task_id=%s): %s",
        task_name,
        task_id,
        llm_error or exception,
        extra=extra,
    )


@celeryd_init.connect
def _validate_claude_model(**_kwargs):
    """Validate the active Claude model against the Models API at worker boot
    (TF-438).

    Mirrors the FastAPI lifespan check on the worker — the process that runs
    question generation — so a retired model is caught at restart time and falls
    back to a curated alternative, instead of looping on the first job (the
    TF-437 incident). Registered after the observability hook so its alert is captured.
    ``celeryd_init`` runs in the main worker process before the prefork pool
    spawns, in a plain sync context, so ``asyncio.run`` is safe. Fail-open.
    """
    import asyncio

    from services.claude_service import validate_claude_model_on_startup

    try:
        asyncio.run(validate_claude_model_on_startup())
    except Exception:
        logger.warning(
            "Claude model startup validation failed in worker (ignored)",
            exc_info=True,
        )


@celeryd_init.connect
def _check_gateway_key_scope(**_kwargs):
    """Check the gateway key's alias scope at worker boot (TF-999).

    The worker runs the portfolio classification/grading calls and has its
    own ``LLM_GATEWAY_API_KEY`` secret, so it checks independently of the API.
    Runs in a daemon thread: an unreachable gateway must not delay the boot.
    """
    from services import llm_gateway

    try:
        llm_gateway.start_key_alias_scope_check()
    except Exception:
        logger.warning(
            "LLM gateway key scope check failed in worker (ignored)", exc_info=True
        )


@worker_before_create_process.connect
def _keep_memory_shared(**_kwargs):
    """Let the pool children share the memory of the parent (EXAMCRAFT-468).

    The garbage collector writes to every object it looks at, which gives each
    child a copy of it. Measured with two children: 620 MB instead of 1000 MB
    after their first full collection.
    """
    gc.collect()
    gc.freeze()


@worker_process_init.connect
def _dispose_inherited_db_pool(**_kwargs):
    """Give every forked pool child its own SQLAlchemy connection pool (TF-963).

    ``database.engine`` is created at import time, and the worker parent imports
    all task modules before the prefork pool forks its children. Task
    modules must not open a connection at import (EXAMCRAFT-75); this hook is
    the safeguard in case one does. Without it, every child, and every
    replacement child after ``worker_max_tasks_per_child`` recycles, would
    inherit the parent's pool including its live psycopg2 sockets. Two
    processes speaking over one libpq connection surface as ``DatabaseError:
    error with status PGRES_TUPLES_OK and no message from the libpq`` (the
    v1.13.1 production symptom).

    ``dispose(close=False)`` is the SQLAlchemy-documented pattern for forked
    processes: it drops the child's references to the inherited connections
    without closing them — closing would send a termination message over a
    socket the parent still owns — and replaces the pool with a fresh one, so
    every connection the child checks out afterwards is its own. ``database``
    is the only engine in the worker (``alembic/env.py`` and the scripts in
    ``scripts/`` run as separate processes).
    """
    from database import engine

    engine.dispose(close=False)


def _resolve_premium_ops_alert_registration(deployment_mode: str) -> tuple[dict, dict]:
    """Bedingte Celery-Registrierung für den Premium-Ops-Alert-Task (TF-788).

    Core-only-Deployments mounten ``premium/`` gar nicht — ein unbedingter
    Import von ``premium.tasks.ops_alert_tasks`` würde den
    Celery-Worker-Start dort crashen lassen. Reine Funktion (kein
    Seiteneffekt auf ``celery_app`` selbst ausser dem Import), damit sie
    ohne Neuaufbau/Reload der echten Celery-App unit-testbar ist — siehe
    ``test_celery_config.py::test_premium_ops_alert_registration_*``.

    MUSS erst aufgerufen werden, nachdem ``celery_app = Celery(...)`` unten
    in dieser Datei vollständig konstruiert ist (siehe Aufrufstelle am
    Dateiende) — ``premium.tasks.ops_alert_tasks`` importiert seinerseits
    ``from celery_app import celery_app``, was auf das noch nicht fertig
    initialisierte Modul träfe, wenn dieser Import früher liefe. Der Aufruf
    MUSS ausserdem NACH den literalen Zuweisungen ``celery_app.conf.beat_schedule
    = {...}`` und ``celery_app.conf.task_routes = {...}`` weiter unten in
    dieser Datei stehen — sonst würden diese Zuweisungen die per
    ``.update(...)`` hier ergänzten Einträge wieder überschreiben und die
    Ops-Alert-Registrierung stumm deaktivieren.

    Analog dem in ``main.py`` etablierten Try/Except-Muster für
    Premium-API-Router (``if is_full_deployment: try: from premium.X import
    Y ... except ImportError: ...``). Fängt bewusst nicht nur ``ImportError``,
    sondern jede Exception beim Import ab: ``premium.tasks.ops_alert_tasks``
    importiert seinerseits ``ops_alert_service``/``telegram_notifier`` — ein
    Bug dort (z. B. ein ``AttributeError`` durch einen Tippfehler) wäre keine
    ``ImportError`` und würde sonst ungefangen den Import von ``celery_app``
    selbst crashen lassen. Da ``celery_app`` auch von ``main.py`` importiert
    wird, würde das nicht nur den Celery-Worker, sondern das gesamte
    FastAPI-Backend lahmlegen — genau das, was diese Funktion verhindern soll.
    """
    if deployment_mode != "full":
        return {}, {}
    try:
        import premium.tasks.ops_alert_tasks  # noqa: F401 — registriert die Task via @celery_app.task
    except ImportError as e:
        logger.warning("Premium ops-alert task not available: %s", e)
        return {}, {}
    except Exception as e:
        logger.error(
            "Premium ops-alert task import failed unexpectedly — degrading "
            "to no-op instead of crashing celery_app import: %s",
            e,
            exc_info=True,
        )
        return {}, {}

    task_name = "premium.tasks.ops_alert_tasks.check_ops_alert_thresholds"
    return (
        {
            "check-ops-alert-thresholds": {
                "task": task_name,
                "schedule": float(os.getenv("OPS_ALERT_CHECK_INTERVAL_SECONDS", "120")),
            }
        },
        {
            task_name: {
                "queue": "maintenance_processing",
                "routing_key": "maintenance.process",
            }
        },
    )


# Celery App Initialization
celery_app = Celery(
    "examcraft",
    control=ReconnectSafeControl,  # EXAMCRAFT-357
    broker=os.getenv(
        "CELERY_BROKER_URL",
        "amqp://examcraft:secure_password_here@rabbitmq:5672/",  # pragma: allowlist secret
    ),
    backend=os.getenv(
        "CELERY_RESULT_BACKEND", os.getenv("REDIS_URL", "redis://redis:6379/3")
    ),
    include=[
        "tasks.document_tasks",
        "tasks.question_tasks",
        "tasks.question_index_tasks",  # EXAMCRAFT-16 semantic question index
        # "tasks.rag_tasks",  # Requires Premium RAGService
        "tasks.feedback_tasks",
        "tasks.maintenance_tasks",
        "tasks.diagnostics_tasks",  # TF-359 worker-pipeline verification
        "tasks.import_submissions_task",  # TF-412 async result import
        "tasks.regrade_task",  # EXAMCRAFT-214 re-grade after re-pin
        "tasks.git_import_task",  # EXAMCRAFT-275 Git repo file import
        "tasks.moodle_feedback_push_task",  # TF-435 feedback push back to Moodle
        "tasks.gdpr_tasks",  # TF-745 GDPR scheduled deletion
        "tasks.retention_tasks",  # EXAMCRAFT-301 student result retention
        # TF-759 review fix: was missing entirely, so the worker never
        # imported this module at startup and none of its tasks (incl. the
        # already-merged TF-742 send_impersonation_ended_email and the
        # pre-existing subscribe_to_newsletter) were registered on the
        # worker -- same "task never runs" failure mode documented on the
        # queues below, just at the include-list level instead of routing.
        "tasks.notification_tasks",
    ],
)

# Celery Configuration
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="Europe/Zurich",
    enable_utc=True,
    task_track_started=True,
    task_time_limit=3600,  # 1 hour max
    task_soft_time_limit=3300,  # 55 minutes warning
    worker_prefetch_multiplier=1,  # Fair distribution
    worker_max_tasks_per_child=50,  # Prevent memory leaks
    task_acks_late=True,  # Acknowledge after task completion
    # TF-1009: after a broker connection loss (RabbitMQ restart/deploy,
    # missed heartbeats) an acks_late task can no longer ack and RabbitMQ
    # redelivers its message. Without this flag the original run would keep
    # going next to the redelivered copy, and the idempotency guards in the
    # portfolio tasks ("running on start = previous attempt crashed") would
    # fail a still-live run. Second line of defence only: a channel closed by
    # RabbitMQ's consumer_timeout is a channel error, which does not reach
    # this cancel path (broker_channel_error_retry is off). The main guard is
    # consumer_timeout (infra/rabbitmq/rabbitmq.conf) staying above
    # task_time_limit, enforced by tests/test_rabbitmq_consumer_timeout.py.
    worker_cancel_long_running_tasks_on_connection_loss=True,
    worker_disable_rate_limits=False,
)

# Beat schedule for periodic maintenance (TF-329 watchdog) and the TF-745
# GDPR sweep. Prerequisite: a running `celery -A celery_app beat` process —
# as of TF-745 the single Fly worker runs it in-process via `--beat` on
# `fly.celery.toml` (see the comment there on the single-instance caveat).
# See docs/superpowers/plans/2026-04-28-tf329-watchdog-pending-jobs.md for
# the original deployment recipe.
celery_app.conf.beat_schedule = {
    # SPECULA-29: Liveness-Signal (Beat plant, Worker führt aus).
    "worker-heartbeat": {
        "task": "tasks.maintenance_tasks.worker_heartbeat",
        "schedule": WORKER_HEARTBEAT_INTERVAL_SECONDS,
        # Verfallen lassen statt stauen: nach einem Worker-Ausfall soll kein
        # Schwall alter Heartbeats die Zählung des Checks verfälschen.
        "options": {"expires": 3 * WORKER_HEARTBEAT_INTERVAL_SECONDS},
    },
    "reconcile-stuck-jobs-every-5-minutes": {
        "task": "tasks.maintenance_tasks.reconcile_stuck_jobs",
        "schedule": 300.0,  # 5 minutes
    },
    # TF-412: age-fail ImportJob rows stuck in queued/running so the
    # polling client always converges on a terminal status.
    "reap-stuck-import-jobs-every-5-minutes": {
        "task": "tasks.maintenance_tasks.reap_stuck_import_jobs",
        "schedule": 300.0,  # 5 minutes
    },
    # TF-435: same watchdog for outbound MoodleFeedbackPushJob rows.
    "reap-stuck-moodle-feedback-jobs-every-5-minutes": {
        "task": "tasks.maintenance_tasks.reap_stuck_moodle_feedback_jobs",
        "schedule": 300.0,  # 5 minutes
    },
    # EXAMCRAFT-275: same watchdog for GitImportJob rows.
    "reap-stuck-git-import-jobs-every-5-minutes": {
        "task": "tasks.maintenance_tasks.reap_stuck_git_import_jobs",
        "schedule": 300.0,  # 5 minutes
    },
    # EXAMCRAFT-291: daily retention sweep for finished GitImportJob rows (90 days).
    # crontab (wall-clock) instead of an interval: restart-safe, see TF-745 below.
    "purge-finished-git-import-jobs-daily": {
        "task": "tasks.maintenance_tasks.purge_finished_git_import_jobs",
        "schedule": crontab(hour=3, minute=30),
    },
    # EXAMCRAFT-369: same for finished result ImportJob rows (90 days).
    "purge-finished-import-jobs-daily": {
        "task": "tasks.maintenance_tasks.purge_finished_import_jobs",
        "schedule": crontab(hour=3, minute=40),
    },
    # EXAMCRAFT-74: access log rows (audit action api_access) older than 12 months.
    "purge-expired-access-logs-daily": {
        "task": "tasks.maintenance_tasks.purge_expired_access_logs",
        "schedule": crontab(hour=3, minute=50),
    },
    # EXAMCRAFT-301: student answers and grades past the institution's period.
    "purge-expired-results-daily": {
        "task": "tasks.retention_tasks.purge_expired_results",
        "schedule": crontab(hour=4, minute=0),
    },
    # EXAMCRAFT-301: tell institution admins about it by email. A run without
    # anything to send does nothing; failed emails are retried the next day.
    "send-retention-notices-daily": {
        "task": "tasks.retention_tasks.send_retention_notices",
        "schedule": crontab(hour=7, minute=30),
    },
    # EXAMCRAFT-214: same watchdog for RegradeJob rows.
    "reap-stuck-regrade-jobs-every-5-minutes": {
        "task": "tasks.maintenance_tasks.reap_stuck_regrade_jobs",
        "schedule": 300.0,  # 5 minutes
    },
    # TF-741: close ImpersonationSession rows nobody ended manually once
    # their 30-minute session has expired. Pure DB bookkeeping --
    # the session itself is already unusable (expires_at).
    "reap-stuck-impersonation-sessions-every-5-minutes": {
        "task": "tasks.maintenance_tasks.reap_stuck_impersonation_sessions",
        "schedule": 300.0,  # 5 minutes
    },
    # TF-745: täglicher Sweep für fällige DSGVO-Löschanträge
    # (scheduled_deletion_date <= jetzt). Wall-clock-verankertes crontab
    # statt eines 86400s-Intervalls (Review-Fix): Fly setzt den In-Prozess-
    # `--beat` bei jedem Deploy/Machine-Replace neu auf, der PersistentScheduler
    # verliert dabei seinen Shelve-State — ein Intervall-Schedule würde bei
    # häufigen Deploys "letzter Lauf + 24h" ab dem letzten Neustart rechnen
    # und könnte den Sweep so über Tage hinweg verzögern. `crontab` wertet
    # stattdessen die aktuelle Uhrzeit aus (03:00 in `timezone`, siehe
    # celery_app.conf.update oben) und ist damit neustart-sicher.
    "process-scheduled-gdpr-deletions-daily": {
        "task": "tasks.gdpr_tasks.process_scheduled_deletions",
        "schedule": crontab(hour=3, minute=0),
    },
    # EXAMCRAFT-298: wiederholt fehlgeschlagene Qdrant-Löschungen der
    # Konto-Löschung (Art. 17 DSGVO). Wall-clock-crontab wie oben.
    "retry-pending-vector-deletions-hourly": {
        "task": "tasks.gdpr_tasks.retry_pending_vector_deletions",
        "schedule": crontab(minute=17),
    },
    # EXAMCRAFT-299: dasselbe für die Prompt-Vektoren privater Prompts.
    "retry-pending-prompt-vector-deletions-hourly": {
        "task": "tasks.gdpr_tasks.retry_pending_prompt_vector_deletions",
        "schedule": crontab(minute=47),
    },
}

# Queue Definitions
default_exchange = Exchange("default", type="direct")

celery_app.conf.task_queues = (
    Queue(
        "document_processing",
        default_exchange,
        routing_key="document.process",
        durable=True,
        queue_arguments={"x-max-priority": 10},
    ),
    Queue(
        "rag_embedding",
        default_exchange,
        routing_key="rag.embed",
        durable=True,
    ),
    Queue(
        "question_generation",
        default_exchange,
        routing_key="question.generate",
        durable=True,
    ),
    Queue(
        "notifications",
        default_exchange,
        routing_key="notification.send",
        durable=True,
    ),
    Queue(
        "feedback_processing",
        default_exchange,
        routing_key="feedback.process",
        durable=True,
    ),
    Queue(
        # TF-412 async result import. x-max-priority so the task's
        # priority=5 is honoured. A task with no route lands on the
        # default ``celery`` queue, which the queue-pinned workers
        # (docker-compose --queues, and the Fly worker via task_queues)
        # never consume — the job would sit ``queued`` forever.
        "import_processing",
        default_exchange,
        routing_key="import.process",
        durable=True,
        queue_arguments={"x-max-priority": 10},
    ),
    Queue(
        # TF-745 review fix: all ``beat_schedule`` tasks (the TF-329
        # watchdogs *and* the GDPR sweep/deletion tasks) previously had no
        # route and landed on the unconsumed default ``celery`` queue — see
        # the ``import_processing`` comment above for why that means the
        # task never runs at all. Beat itself was never deployed either
        # (see fly.celery.toml), so this went unnoticed until TF-745 made a
        # working daily sweep a hard compliance requirement.
        "maintenance_processing",
        default_exchange,
        routing_key="maintenance.process",
        durable=True,
    ),
)

# Task Routes
celery_app.conf.task_routes = {
    "tasks.document_tasks.process_document": {
        "queue": "document_processing",
        "routing_key": "document.process",
    },
    "tasks.git_import_task.import_git_files": {
        "queue": "document_processing",
        "routing_key": "document.process",
    },
    "tasks.document_tasks.reprocess_document_ocr": {
        "queue": "document_processing",
        "routing_key": "document.process",
    },
    "tasks.rag_tasks.create_embeddings": {
        "queue": "rag_embedding",
        "routing_key": "rag.embed",
    },
    # EXAMCRAFT-16: reuse the consumed embedding queue (an unrouted task would
    # land on the unconsumed default queue).
    "tasks.question_index_tasks.sync_question_index": {
        "queue": "rag_embedding",
        "routing_key": "rag.embed",
    },
    "tasks.notification_tasks.subscribe_to_newsletter": {
        "queue": "notifications",
        "routing_key": "notification.send",
    },
    # TF-759 review fix: these two impersonation notification tasks had no
    # route (and, until the ``include`` fix above, weren't even imported by
    # the worker), so they silently never ran -- see the ``import_processing``
    # queue comment for why an unrouted task lands on the unconsumed default
    # ``celery`` queue forever.
    "tasks.notification_tasks.send_impersonation_started_email": {
        "queue": "notifications",
        "routing_key": "notification.send",
    },
    "tasks.notification_tasks.send_impersonation_ended_email": {
        "queue": "notifications",
        "routing_key": "notification.send",
    },
    "tasks.question_tasks.generate_questions": {
        "queue": "question_generation",
        "routing_key": "question.generate",
    },
    "tasks.feedback_tasks.process_feedback": {
        "queue": "feedback_processing",
        "routing_key": "feedback.process",
    },
    "tasks.import_submissions_task.import_submissions": {
        "queue": "import_processing",
        "routing_key": "import.process",
    },
    # EXAMCRAFT-214: LLM-bound like the import, so it shares that queue (and
    # the worker that already consumes it).
    "tasks.regrade_task.regrade_exam_question": {
        "queue": "import_processing",
        "routing_key": "import.process",
    },
    # TF-329 watchdogs + TF-745 GDPR sweep/deletion — all beat-scheduled
    # maintenance tasks. See the ``maintenance_processing`` queue comment.
    "tasks.maintenance_tasks.worker_heartbeat": {
        "queue": "maintenance_processing",
        "routing_key": "maintenance.process",
    },
    "tasks.maintenance_tasks.reconcile_stuck_jobs": {
        "queue": "maintenance_processing",
        "routing_key": "maintenance.process",
    },
    "tasks.maintenance_tasks.reap_stuck_import_jobs": {
        "queue": "maintenance_processing",
        "routing_key": "maintenance.process",
    },
    "tasks.maintenance_tasks.reap_stuck_git_import_jobs": {
        "queue": "maintenance_processing",
        "routing_key": "maintenance.process",
    },
    "tasks.maintenance_tasks.purge_finished_git_import_jobs": {
        "queue": "maintenance_processing",
        "routing_key": "maintenance.process",
    },
    "tasks.retention_tasks.send_retention_notices": {
        "queue": "maintenance_processing",
        "routing_key": "maintenance.process",
    },
    "tasks.retention_tasks.purge_expired_results": {
        "queue": "maintenance_processing",
        "routing_key": "maintenance.process",
    },
    "tasks.maintenance_tasks.purge_finished_import_jobs": {
        "queue": "maintenance_processing",
        "routing_key": "maintenance.process",
    },
    "tasks.maintenance_tasks.purge_expired_access_logs": {
        "queue": "maintenance_processing",
        "routing_key": "maintenance.process",
    },
    "tasks.maintenance_tasks.reap_stuck_regrade_jobs": {
        "queue": "maintenance_processing",
        "routing_key": "maintenance.process",
    },
    "tasks.maintenance_tasks.reap_stuck_moodle_feedback_jobs": {
        "queue": "maintenance_processing",
        "routing_key": "maintenance.process",
    },
    # TF-741, gemergt nach TF-745 hierher — derselbe Routing-Fix nötig, sonst
    # exakt derselbe Bug (Task landet auf der nie konsumierten Default-Queue
    # "celery"), den diese PR für die übrigen beat_schedule-Tasks behebt.
    "tasks.maintenance_tasks.reap_stuck_impersonation_sessions": {
        "queue": "maintenance_processing",
        "routing_key": "maintenance.process",
    },
    "tasks.gdpr_tasks.process_scheduled_deletions": {
        "queue": "maintenance_processing",
        "routing_key": "maintenance.process",
    },
    "tasks.gdpr_tasks.execute_gdpr_deletion": {
        "queue": "maintenance_processing",
        "routing_key": "maintenance.process",
    },
    "tasks.gdpr_tasks.retry_pending_vector_deletions": {
        "queue": "maintenance_processing",
        "routing_key": "maintenance.process",
    },
    "tasks.gdpr_tasks.retry_pending_prompt_vector_deletions": {
        "queue": "maintenance_processing",
        "routing_key": "maintenance.process",
    },
}

logger.info("Celery app initialized with RabbitMQ broker")

# TF-788: bedingte Premium-Ops-Alert-Registrierung. Muss NACH der
# vollständigen celery_app-Konstruktion + beat_schedule/task_routes stehen
# (siehe Docstring von _resolve_premium_ops_alert_registration).
_premium_ops_alert_beat, _premium_ops_alert_routes = (
    _resolve_premium_ops_alert_registration(os.getenv("DEPLOYMENT_MODE", "core"))
)
celery_app.conf.beat_schedule.update(_premium_ops_alert_beat)
celery_app.conf.task_routes.update(_premium_ops_alert_routes)


def _resolve_premium_portfolio_ingestion_task_registration(
    deployment_mode: str,
) -> dict:
    """Bedingte Celery-Registrierung fuer den Portfolio-Ingestion-Task
    (Epic 2, TF-921).

    Mirrors ``_resolve_premium_ops_alert_registration``'s Rueckgabe-statt-
    Seiteneffekt-Form (reine Funktion, kein Effekt auf ``celery_app`` selbst
    ausser dem Import -- unit-testbar ohne Neuaufbau der echten Celery-App,
    siehe ``test_celery_config.py::test_premium_portfolio_ingestion_task_*``),
    aber ohne Beat-Schedule-Haelfte: dieser Task ist on-demand (via
    ``.apply_async()`` aus der API, Task 9) -- es reicht der reine
    Modul-Import, damit ``@celery_app.task`` beim Worker-Start registriert
    wird. Ohne diesen Import bliebe der Task fuer den Worker unsichtbar und
    jeder ``apply_async()``-Aufruf würde ergebnislos in der Queue verharren
    (gleiche Fehlerklasse wie TF-412/TF-759 "celery-include-Gotcha", hier
    fuer Premium-Tasks statt fuer die statische ``include=[...]``-Liste
    oben, die nur Core-``tasks.*``-Module auflistet).

    Liefert zusaetzlich den ``task_routes``-Eintrag auf die bestehende
    ``document_processing``-Queue zurueck (Review-Fix): der reine
    Modul-Import macht den Task nur fuer die Worker-*Discovery* sichtbar --
    ohne Route landet ``apply_async()`` auf der Default-Queue ``celery``,
    die kein Worker (weder docker-compose noch Fly) konsumiert. Exakt die
    TF-412/TF-759-Fehlerklasse, hier auf Routing- statt Import-Ebene: der
    Job bliebe fuer immer ``queued``.

    MUSS erst aufgerufen werden, nachdem ``celery_app = Celery(...)`` oben
    vollstaendig konstruiert ist (siehe Aufrufstelle unten) -- gleiche
    Begruendung wie bei ``_resolve_premium_ops_alert_registration``.
    """
    if deployment_mode != "full":
        return {}
    try:
        import premium.tasks.portfolio_ingestion_tasks  # noqa: F401
    except ImportError as e:
        logger.warning("Premium portfolio-ingestion task not available: %s", e)
        return {}
    except Exception:
        logger.error(
            "Premium portfolio-ingestion task import failed unexpectedly — "
            "degrading (task will not run)",
            exc_info=True,
        )
        return {}

    task_name = "premium.tasks.portfolio_ingestion_tasks.run_portfolio_ingestion"
    return {
        task_name: {
            "queue": "document_processing",
            "routing_key": "document.process",
        }
    }


_premium_portfolio_ingestion_routes = (
    _resolve_premium_portfolio_ingestion_task_registration(
        os.getenv("DEPLOYMENT_MODE", "core")
    )
)
celery_app.conf.task_routes.update(_premium_portfolio_ingestion_routes)


def _resolve_premium_portfolio_classification_task_registration(
    deployment_mode: str,
) -> dict:
    """Conditional Celery registration for the portfolio classification task
    (Epic 3, TF-941). Mirrors
    ``_resolve_premium_portfolio_ingestion_task_registration`` 1:1 -- on-demand
    (no beat schedule), same queue as ingestion (same assessment flow, no
    dedicated worker per queue in this deployment, see fly.celery.toml).
    """
    if deployment_mode != "full":
        return {}
    try:
        import premium.tasks.portfolio_classification_tasks  # noqa: F401
    except ImportError as e:
        logger.warning("Premium portfolio-classification task not available: %s", e)
        return {}
    except Exception:
        logger.error(
            "Premium portfolio-classification task import failed unexpectedly — "
            "degrading (task will not run)",
            exc_info=True,
        )
        return {}

    task_name = (
        "premium.tasks.portfolio_classification_tasks.run_portfolio_classification"
    )
    return {
        task_name: {
            "queue": "document_processing",
            "routing_key": "document.process",
        }
    }


_premium_portfolio_classification_routes = (
    _resolve_premium_portfolio_classification_task_registration(
        os.getenv("DEPLOYMENT_MODE", "core")
    )
)
celery_app.conf.task_routes.update(_premium_portfolio_classification_routes)


def _resolve_premium_portfolio_grading_task_registration(
    deployment_mode: str,
) -> dict:
    """Conditional Celery registration for the portfolio grading task
    (Epic 4). Mirrors
    ``_resolve_premium_portfolio_classification_task_registration`` 1:1 --
    on-demand (no beat schedule), same queue as ingestion/classification
    (same assessment flow, no dedicated worker per queue in this
    deployment, see fly.celery.toml).
    """
    if deployment_mode != "full":
        return {}
    try:
        import premium.tasks.portfolio_grading_tasks  # noqa: F401
    except ImportError as e:
        logger.warning("Premium portfolio-grading task not available: %s", e)
        return {}
    except Exception:
        logger.error(
            "Premium portfolio-grading task import failed unexpectedly — "
            "degrading (task will not run)",
            exc_info=True,
        )
        return {}

    task_name = "premium.tasks.portfolio_grading_tasks.run_portfolio_grading"
    return {
        task_name: {
            "queue": "document_processing",
            "routing_key": "document.process",
        }
    }


_premium_portfolio_grading_routes = (
    _resolve_premium_portfolio_grading_task_registration(
        os.getenv("DEPLOYMENT_MODE", "core")
    )
)
celery_app.conf.task_routes.update(_premium_portfolio_grading_routes)


def _resolve_premium_portfolio_watchdog_registration(
    deployment_mode: str,
) -> tuple[dict, dict]:
    """Bedingte Celery-Registrierung fuer die Portfolio-Ingestion-/
    Klassifikations-/Bewertungs-Watchdogs (TF-936/TF-944/TF-946).

    Mirrors ``_resolve_premium_ops_alert_registration`` (Rueckgabe-statt-
    Seiteneffekt-Form, unit-testbar ohne Neuaufbau der echten Celery-App --
    siehe ``test_celery_config.py::test_premium_portfolio_watchdog_
    registration_*``), anders als ``_resolve_premium_portfolio_ingestion_
    task_registration`` aber MIT Beat-Schedule-Haelfte: alle Tasks sind
    periodisch (reapen stuck ``PortfolioAssessmentJob``-Zeilen alle 5
    Minuten), nicht on-demand.

    MUSS erst aufgerufen werden, nachdem ``celery_app = Celery(...)`` oben
    vollstaendig konstruiert ist (gleiche Begruendung wie bei
    ``_resolve_premium_ops_alert_registration``).
    """
    if deployment_mode != "full":
        return {}, {}
    try:
        import premium.tasks.portfolio_watchdog_tasks  # noqa: F401
    except ImportError as e:
        logger.warning("Premium portfolio-watchdog task not available: %s", e)
        return {}, {}
    except Exception as e:
        logger.error(
            "Premium portfolio-watchdog task import failed unexpectedly — "
            "degrading to no-op instead of crashing celery_app import: %s",
            e,
            exc_info=True,
        )
        return {}, {}

    ingestion_task_name = (
        "premium.tasks.portfolio_watchdog_tasks.reap_stuck_portfolio_ingestion_jobs"
    )
    classification_task_name = (
        "premium.tasks.portfolio_watchdog_tasks."
        "reap_stuck_portfolio_classification_jobs"
    )
    grading_task_name = (
        "premium.tasks.portfolio_watchdog_tasks.reap_stuck_portfolio_grading_jobs"
    )
    return (
        {
            "reap-stuck-portfolio-ingestion-jobs-every-5-minutes": {
                "task": ingestion_task_name,
                "schedule": 300.0,  # 5 minutes
            },
            "reap-stuck-portfolio-classification-jobs-every-5-minutes": {
                "task": classification_task_name,
                "schedule": 300.0,  # 5 minutes
            },
            "reap-stuck-portfolio-grading-jobs-every-5-minutes": {
                "task": grading_task_name,
                "schedule": 300.0,  # 5 minutes
            },
        },
        {
            ingestion_task_name: {
                "queue": "maintenance_processing",
                "routing_key": "maintenance.process",
            },
            classification_task_name: {
                "queue": "maintenance_processing",
                "routing_key": "maintenance.process",
            },
            grading_task_name: {
                "queue": "maintenance_processing",
                "routing_key": "maintenance.process",
            },
        },
    )


_premium_portfolio_watchdog_beat, _premium_portfolio_watchdog_routes = (
    _resolve_premium_portfolio_watchdog_registration(
        os.getenv("DEPLOYMENT_MODE", "core")
    )
)
celery_app.conf.beat_schedule.update(_premium_portfolio_watchdog_beat)
celery_app.conf.task_routes.update(_premium_portfolio_watchdog_routes)


def _resolve_premium_ai_edit_reservation_sweep_registration(
    deployment_mode: str,
) -> tuple[dict, dict]:
    """Bedingte Celery-Registrierung des KI-Reservations-Sweeps (EXAMCRAFT-247).

    Gleiche Rückgabeform wie ``_resolve_premium_portfolio_watchdog_registration``:
    leer ausserhalb von ``full`` oder wenn das Premium-Modul fehlt.
    """
    if deployment_mode != "full":
        return {}, {}
    try:
        import premium.tasks.ai_edit_reservation_tasks  # noqa: F401
    except ImportError as e:
        logger.warning("Premium AI-edit reservation sweep not available: %s", e)
        return {}, {}
    except Exception as e:
        logger.error(
            "Premium AI-edit reservation sweep import failed unexpectedly — "
            "degrading to no-op instead of crashing celery_app import: %s",
            e,
            exc_info=True,
        )
        return {}, {}

    task_name = (
        "premium.tasks.ai_edit_reservation_tasks.sweep_stale_ai_edit_reservations"
    )
    return (
        {
            "sweep-stale-ai-edit-reservations-every-10-minutes": {
                "task": task_name,
                "schedule": 600.0,  # 10 minutes
            },
        },
        {
            task_name: {
                "queue": "maintenance_processing",
                "routing_key": "maintenance.process",
            },
        },
    )


_premium_ai_edit_sweep_beat, _premium_ai_edit_sweep_routes = (
    _resolve_premium_ai_edit_reservation_sweep_registration(
        os.getenv("DEPLOYMENT_MODE", "core")
    )
)
celery_app.conf.beat_schedule.update(_premium_ai_edit_sweep_beat)
celery_app.conf.task_routes.update(_premium_ai_edit_sweep_routes)
