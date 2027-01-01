"""Keep the values of a statement out of the text of database errors.

Errors are logged, forwarded and partly stored as text, and that text should
name the error and the statement, not the data. ``hide_parameters=True`` covers
SQLAlchemy's own ``[parameters: ...]`` part only; the message of PostgreSQL is
rebuilt here (EXAMCRAFT-414).
"""

import logging

from sqlalchemy import Engine, event
from sqlalchemy.engine import ExceptionContext
from sqlalchemy.exc import DBAPIError

logger = logging.getLogger(__name__)

# SQLSTATE classes whose primary message names tables, columns, constraints,
# types or server states only: connection, transaction state, integrity
# violation, authorization, rollback, syntax/access rule, resources, limits,
# object state, operator intervention. All others, e.g. 22 (data exception),
# can quote a value. A value used as a name (``set_config(:name, ...)``) would
# appear in class 42: do not pass user input there.
_PLAIN_CLASSES = frozenset(
    {"08", "23", "25", "28", "3D", "40", "42", "53", "54", "55", "57"}
)
_PLAIN_CODES = frozenset({"22001"})  # value too long for its column
# syntax_error: also raised for search queries, and then quotes them
_QUOTING_CODES = frozenset({"42601"})

_DIAG_FIELDS = ("schema", "table", "column", "constraint", "datatype")
_OMITTED = "message omitted, it can contain values"


def _safe_text(orig: BaseException) -> str:
    """Text of a server error: harmless message, SQLSTATE, schema names."""
    sqlstate = orig.pgcode
    plain = sqlstate not in _QUOTING_CODES and (
        sqlstate in _PLAIN_CODES or sqlstate[:2] in _PLAIN_CLASSES
    )
    message = (orig.diag.message_primary if plain else None) or _OMITTED
    details = [f"SQLSTATE {sqlstate}"]
    for field in _DIAG_FIELDS:
        value = getattr(orig.diag, f"{field}_name")
        if value:
            details.append(f"{field}={value}")
    return f"{message}\n({', '.join(details)})"


def _on_error(context: ExceptionContext) -> None:
    orig = context.original_exception
    wrapped = context.sqlalchemy_exception
    if isinstance(orig, (UnicodeEncodeError, UnicodeDecodeError)):
        # The driver could not encode a value or decode a stored one. The text
        # names one character only, but ``args``, which Celery logs, hold the
        # whole value.
        empty = "" if isinstance(orig, UnicodeEncodeError) else b""
        orig.args = (orig.encoding, empty, orig.start, orig.end, orig.reason)
        orig.object = empty
        return
    if getattr(orig, "pgcode", None) is not None:
        try:
            new_text = _safe_text(orig)
        except Exception as exc:  # noqa: BLE001 — would replace the database error
            logger.error("Could not describe a database error: %s", type(exc).__name__)
            new_text = _OMITTED
    elif wrapped is not None and not isinstance(wrapped, DBAPIError):
        # SQLAlchemy could not convert a value for its column type.
        new_text = _OMITTED
        orig.__cause__ = None  # e.g. a KeyError with the value; hides the context too
    else:
        # A failed connection or another error of the driver: says what is
        # wrong, without values.
        return
    # Changed in place: type, SQLSTATE and ``diag`` stay available to callers,
    # and a traceback prints the original error as well. ``params``,
    # ``orig.pgerror`` and ``orig.diag.message_detail`` still hold values: do
    # not log them.
    orig.args = (new_text,)
    if wrapped is not None:
        name = f"{type(orig).__module__}.{type(orig).__name__}"
        wrapped.args = (f"({name}) {new_text}",)


def keep_values_out_of_errors(engine: Engine) -> None:
    """Apply to errors of this engine only.

    Not to all engines: a migration run by hand is meant to show the full
    message (see ``describe_migration_failure()``).
    """
    event.listen(engine, "handle_error", _on_error)
