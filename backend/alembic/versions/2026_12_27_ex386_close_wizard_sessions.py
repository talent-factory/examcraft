"""close active wizard sessions and empty their stored system messages (EXAMCRAFT-386)

Until EXAMCRAFT-379 a wizard session could contain the text of private prompts
of other users. Which sessions do cannot be determined afterwards: only the
text of the example prompts was stored, not which prompts they were. Therefore

- every active session is set to `cancelled`. It stays in the list and its
  conversation stays readable. `updated_at` is left alone so that the list
  keeps its order. Its generated but unsaved template is deleted: it may repeat
  such a prompt, and a closed session can no longer be saved. Completed
  sessions keep theirs.
- the content of every `system` message is emptied, whatever the status of its
  session. These rows hold copies of prompts that outlive the prompt itself.
  Nothing reads them any more.

There is no cut-off date on purpose. This assumes that EXAMCRAFT-379 and this
migration ship in the same release, so that every existing session is older
than the fix. If they ship separately, sessions created after the fix are
closed as well.

IRREVERSIBLE: the deleted content cannot be restored. Runs on startup in
production: `docker-entrypoint.sh` always runs `alembic upgrade head`.

`lock_timeout` is a safety net: if another transaction holds a conflicting row
lock, the attempt fails and rolls back instead of blocking the startup, and
`docker-entrypoint.sh` retries it. A running chat request does not conflict.

Missing tables are skipped, e.g. in databases that were created from the
models and stamped.

Revision ID: ex386_close_wizard_sessions
Revises: ex50_display_timestamptz
Create Date: 2026-12-27 18:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "ex386_close_wizard_sessions"
down_revision: Union[str, None] = "ex50_display_timestamptz"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_LOCK_TIMEOUT = "5s"


def upgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("wizard_sessions"):
        op.execute(
            "UPDATE wizard_sessions "
            "SET status = 'cancelled', generated_template = NULL "
            "WHERE status = 'active'"
        )
    if inspector.has_table("wizard_messages"):
        op.execute(
            "UPDATE wizard_messages SET content = '' "
            "WHERE role = 'system' AND content <> ''"
        )


def downgrade() -> None:
    # Neither the deleted content nor the previous status can be restored.
    pass
