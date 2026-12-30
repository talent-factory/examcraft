"""Alembic command line for ``docker-entrypoint.sh`` (EXAMCRAFT-393).

Takes the same arguments as ``alembic``. The plain command ends a failed
migration with a traceback whose message can contain row values, and the
entrypoint writes to the container log. This also hides the hints of migrations
that abort on purpose; the printed location leads to them. For the full
message, run ``alembic`` by hand.
"""

import sys

from alembic.config import main

from config.logging_setup import describe_migration_failure


if __name__ == "__main__":
    try:
        main(prog="alembic")
    except Exception as e:
        sys.exit(f"Alembic failed: {describe_migration_failure(e)}")
