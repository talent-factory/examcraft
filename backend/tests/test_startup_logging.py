"""Startup messages must reach the container log (EXAMCRAFT-57).

They used to be ``print()`` calls. As log records they are only visible if the
API process has a console handler and the startup loggers sit at INFO, also
after migrations have run in the same process. Those must not remove the log
forwarder from the root logger either (EXAMCRAFT-366).

Each case runs in a fresh interpreter: under pytest the root logger already has
handlers, and the setup would change global logging state.
"""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

from config.logging_setup import describe_without_message

_BACKEND_DIR = Path(__file__).resolve().parent.parent

_SETUP = """
import logging
from config.logging_setup import STARTUP_LOGGERS, configure_console_logging
configure_console_logging()
"""

_LOG = """
for name in STARTUP_LOGGERS:
    logging.getLogger(name).info("info from %s", name)
logging.getLogger("api.some_router").warning("warning from router")
logging.getLogger("httpx").info("library info")
logging.getLogger("main").error("tagged", extra={"specula_signal_type": "x"})
"""

_FOREIGN_ROOT_HANDLER = """
class Forwarder(logging.Handler):
    def emit(self, record):
        pass
logging.getLogger().addHandler(Forwarder())
"""

_ALEMBIC = """
import io
from alembic import command
from alembic.config import Config
cfg = Config("alembic.ini", output_buffer=io.StringIO())
command.stamp(cfg, "head", sql=True)
"""

# Stands in for the private specula-client package, which may be missing.
_OBSERVABILITY = """
import os
os.environ.update(
    OTEL_EXPORTER_ENDPOINT="http://collector.invalid", SPECULA_TEAM_API_KEY="x"
)
from config import observability
forwarded = []
class FakeSpeculaHandler(logging.Handler):
    def __init__(self, **kwargs):
        super().__init__()
    def emit(self, record):
        forwarded.append(self.format(record))
observability.SpeculaLogHandler = FakeSpeculaHandler
observability.init_tracing = lambda **kwargs: None
observability.SPECULA_CLIENT_AVAILABLE = True
observability.init_observability()
"""


def _run(code: str) -> str:
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=_BACKEND_DIR,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout
    return result.stdout


@pytest.mark.parametrize(
    ("between", "router_warnings"),
    [
        pytest.param("", 1, id="plain"),
        # other warnings can contain personal data and stay out of the console
        pytest.param(_FOREIGN_ROOT_HANDLER, 0, id="with-log-forwarder"),
        pytest.param(_ALEMBIC, 1, id="after-in-process-migration"),
    ],
)
def test_startup_messages_are_printed_exactly_once(between, router_warnings):
    output = _run(_SETUP + between + _LOG)

    for name in (
        "main",
        "__main__",
        "utils.seed_prompts",
        "scripts.seed_rbac_data",
        "database",
        "alembic.runtime.migration",
    ):
        assert output.count(f"info from {name}") == 1, output
    assert output.count("warning from router") == router_warnings, output
    assert output.count("tagged") == router_warnings, output
    assert "library info" not in output


def test_in_process_migration_keeps_log_forwarder():
    """EXAMCRAFT-366: env.py must not replace the root handlers of the API."""
    output = _run(
        _SETUP
        + _OBSERVABILITY
        + _ALEMBIC
        + _LOG
        + """
logging.getLogger("api.some_router").error("error from router")
handlers = logging.getLogger().handlers
print("forwarders:", sum(isinstance(h, FakeSpeculaHandler) for h in handlers))
print("handlers:", len(handlers))
print("forwarded:", forwarded)
"""
    )

    assert "forwarders: 1\n" in output, output
    assert "handlers: 2\n" in output, output
    assert "forwarded: ['tagged', 'error from router']" in output, output
    for name in ("main", "utils.seed_prompts", "alembic.runtime.migration"):
        assert output.count(f"info from {name}") == 1, output
    assert "warning from router" not in output


def test_failed_migration_is_printed_and_forwarded_without_row_values():
    """The API starts on a create_all schema: both outputs must report that."""
    output = _run(
        _SETUP
        + _OBSERVABILITY
        + """
from unittest.mock import MagicMock
os.environ.pop("AUTO_MIGRATE", None)
import database, db_seed
# assembled at runtime: tracebacks show source lines, which are harmless
email = "@".join(["anna", "example.ch"])
def fail(*args):
    raise RuntimeError(f"[parameters: {email}]")
database.engine = MagicMock()
database.engine.connect.side_effect = fail
database.Base = MagicMock()
db_seed.seed_system_grading_schemes = fail
database._run_migrations_or_create_all()
assert database.Base.metadata.create_all.called
print("=== forwarded")
print("\\n".join(forwarded))
"""
    )

    for channel in output.split("=== forwarded"):
        assert channel.count("CRITICAL: Alembic migration failed") == 1, output
        assert channel.count("schema may be inconsistent") == 1, output
        assert channel.count("System-Seed übersprungen") == 1, output
    assert "anna@example.ch" not in output


def test_alembic_command_line_prints_its_messages():
    output = _run(
        "from alembic.config import main; main(['stamp', 'head', '--sql'])",
    )

    assert output.count("INFO  [alembic.runtime.migration] Generating") == 1, output


def test_logger_of_main_prints_info():
    """Fails if main's logger is renamed without updating STARTUP_LOGGERS."""
    output = _run("import main; main.logger.info('probe from main')")

    assert output.count("probe from main") == 1, output


def test_describe_without_message_omits_row_values():
    class FakeDbError(Exception):
        pgcode = "42703"

    try:
        value = "Muster, Anna"
        exc = RuntimeError(f"UPDATE failed [parameters: {value}]")
        exc.orig = FakeDbError()
        raise exc
    except RuntimeError as e:
        text = describe_without_message(e)

    assert "RuntimeError (SQLSTATE 42703)" in text
    assert Path(__file__).name in text
    assert "Anna" not in text


def test_startup_cleanup_logs_no_personal_data():
    """File names and row values must not return to the startup messages."""
    source = (_BACKEND_DIR / "main.py").read_text(encoding="utf-8")
    calls = [
        ast.get_source_segment(source, node)
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "logger"
    ]
    for text in (
        "Error resetting processing documents",
        "Error reaping stuck import jobs",
    ):
        [call] = [call for call in calls if text in call]
        assert call.startswith("logger.error(")
        assert "{describe_without_message(e)}" in call
        assert "{e}" not in call and "exc_info" not in call
    assert not any("original_filename" in call for call in calls)


def test_main_configures_logging_before_observability():
    """Attached first, the Specula handler would turn basicConfig() into a no-op."""
    tree = ast.parse((_BACKEND_DIR / "main.py").read_text(encoding="utf-8"))
    calls = [
        node.value.func.id
        for node in tree.body
        if isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
    ]
    assert calls.index("configure_console_logging") < calls.index("init_observability")


@pytest.mark.parametrize(
    "path",
    [
        "main.py",
        "utils/seed_prompts.py",
        "utils/seed_roles.py",
        "utils/seed_help_hints.py",
        "scripts/seed_rbac_data.py",
    ],
)
def test_startup_path_does_not_print(path):
    tree = ast.parse((_BACKEND_DIR / path).read_text(encoding="utf-8"))
    prints = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "print"
    ]
    assert prints == []
