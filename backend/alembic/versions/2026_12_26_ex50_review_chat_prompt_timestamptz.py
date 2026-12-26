"""make displayed review, prompt, chat and wizard timestamps timezone-aware (EXAMCRAFT-50)

Same defect as TF-972: the columns are `timestamp without time zone`, so the
API serialized them without an offset and the browser read the UTC wall-clock
time as local time, one (winter) or two (summer) hours early in Switzerland.

Existing values are UTC wall-clock times and are converted with
`AT TIME ZONE 'UTC'`, independent of the session time zone. The downgrade
converts back the same way.

Runs on startup in production (AUTO_MIGRATE=true). Changing the type rewrites
each table under an ACCESS EXCLUSIVE lock; one ALTER TABLE per table keeps that
to a single rewrite each.

The locks are held until the whole migration commits. An open transaction on a
later table (a chat request keeps one during its LLM call) would therefore block
the review tables for as long as it lasts. `lock_timeout` makes such an attempt
fail and release its locks; `docker-entrypoint.sh` retries it.

Tables that do not exist and columns that already have the target type are
skipped: `AT TIME ZONE 'UTC'` applied to a timestamptz would convert in the
wrong direction.

Revision ID: ex50_display_timestamptz
Revises: ex132_drop_legacy_auth
Create Date: 2026-12-26 16:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "ex50_display_timestamptz"
down_revision: Union[str, None] = "ex132_drop_legacy_auth"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Limits waiting for a lock, not the rewrite itself.
_LOCK_TIMEOUT = "5s"

_COLUMNS: dict[str, tuple[str, ...]] = {
    "question_reviews": ("reviewed_at",),
    # The review API reads reviewed_at from the head version.
    "question_versions": ("reviewed_at",),
    "review_comments": ("created_at",),
    "prompts": ("created_at", "updated_at"),
    # created_at: the JSON export delivers it next to chat_messages.timestamp.
    "chat_sessions": ("created_at", "updated_at"),
    "chat_messages": ("timestamp",),
    "wizard_sessions": ("created_at", "updated_at"),
}


def _convert(*, to_aware: bool) -> None:
    target = "TIMESTAMP WITH TIME ZONE" if to_aware else "TIMESTAMP WITHOUT TIME ZONE"
    op.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
    inspector = sa.inspect(op.get_bind())
    for table, columns in _COLUMNS.items():
        if not inspector.has_table(table):
            continue
        is_aware = {
            c["name"]: bool(getattr(c["type"], "timezone", False))
            for c in inspector.get_columns(table)
        }
        actions = ", ".join(
            f'ALTER COLUMN "{column}" TYPE {target} '
            f"USING \"{column}\" AT TIME ZONE 'UTC'"
            for column in columns
            if is_aware[column] != to_aware
        )
        if actions:
            op.execute(f"ALTER TABLE {table} {actions}")


def upgrade() -> None:
    _convert(to_aware=True)


def downgrade() -> None:
    _convert(to_aware=False)
