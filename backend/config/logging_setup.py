"""Console logging for the API process (EXAMCRAFT-57).

uvicorn configures only its own loggers. Without this module the root logger
has no console handler and sits at WARNING, so startup messages logged at INFO
would never be printed. Once ``SpeculaLogHandler`` is attached to the root
logger, Python's stderr fallback (``logging.lastResort``) stops applying too,
and startup warnings and errors would also be missing from the container logs.
"""

import logging
import sys
import traceback

# Loggers whose INFO messages report startup progress. The root logger stays at
# WARNING on purpose: at INFO, libraries such as httpx would log every request
# URL. The level is set per logger rather than through a handler per logger,
# because Alembic's fileConfig() replaces the root handlers when migrations run
# during startup: named levels survive that, and each record is still printed
# exactly once by whichever console handler the root logger has.
# "__main__" covers a direct ``python main.py``.
STARTUP_LOGGERS = (
    "main",
    "__main__",
    "utils.seed_prompts",
    "scripts.seed_rbac_data",
)


def _startup_only_with_forwarder(record: logging.LogRecord) -> bool:
    """Print only the startup loggers while another root handler is attached.

    Without a forwarder the console is the only output and gets everything.
    With one, records of other loggers stay out of the container log: some
    warnings contain personal data such as e-mail or IP addresses. The Specula
    handler forwards ERROR and above, so their warnings are then not logged
    anywhere. Records tagged for the forwarder (``specula_signal_type``) are
    skipped too: uvicorn already prints unhandled exceptions itself.
    """
    if len(logging.getLogger().handlers) == 1:
        return True
    return record.name in STARTUP_LOGGERS and not hasattr(record, "specula_signal_type")


def describe_without_message(exc: BaseException) -> str:
    """Type, SQLSTATE and code locations of an exception, without its message.

    The message of a database error can contain row values, and so can the last
    line of a regular traceback.
    """
    sqlstate = getattr(getattr(exc, "orig", None), "pgcode", None)
    frames = "".join(traceback.format_tb(exc.__traceback__))
    return f"{type(exc).__name__} (SQLSTATE {sqlstate})\n{frames}"


def configure_console_logging() -> None:
    """Print startup messages to stdout, and WARNING+ of all loggers unless a
    log forwarder is attached.

    Must run before ``init_observability()``: ``basicConfig()`` does nothing
    once the root logger has a handler.
    """
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(_startup_only_with_forwarder)
    logging.basicConfig(
        handlers=[handler], format="%(levelname)-5.5s [%(name)s] %(message)s"
    )
    for name in STARTUP_LOGGERS:
        logging.getLogger(name).setLevel(logging.INFO)
