"""former names and identifiers of students (EXAMCRAFT-417)

``students.former_identifiers``: values from before a correction, so that they
can be removed from texts before these go to an LLM. NULL means none. Values
already recorded at the attempts (``attempts.raw_payload``) are copied, without
ordinary e-mail addresses, which are removed from every text anyway. The copies
in ``raw_payload`` stay until the retention run empties them: a worker that
still runs the previous version reads them there.

Production: runs when a container starts. Any open transaction that has read
``students`` keeps the column from being added, and some stay open during model
calls: an import, a re-grading, the classification of a portfolio. Then
``lock_timeout`` ends this migration and the entrypoint tries again. The attempts
are read first, so that ``students`` is locked only briefly.

``raw_payload`` is parsed here and not in SQL: it holds data from Moodle, and
PostgreSQL rejects an escaped NUL character when it takes JSON apart.

The downgrade drops the column and with it the values of corrections made
since; those from before are still at the attempts.

Revision ID: ex417_former_identifiers
Revises: ex404_used_documents
Create Date: 2027-01-01 12:00:00.000000

"""

import json
import re
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "ex417_former_identifiers"
down_revision: Union[str, None] = "ex404_used_documents"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_LOCK_TIMEOUT = "5s"
_KEY = "examcraft_former_identifiers"
# As services.llm_pii._EMAIL_RE, without the look-behind: used with fullmatch only.
_EMAIL = re.compile(r"[\w.%+\-]+@[\w\-]+(?:\.[\w\-]+)*\.[^\W\d_]{2,}")


def _recorded_values() -> dict[int, list[str]]:
    rows = op.get_bind().execute(
        sa.text(
            "SELECT s.student_id, a.raw_payload::text "
            "FROM attempts a JOIN submissions s ON s.id = a.submission_id "
            "WHERE a.raw_payload::text LIKE :key ORDER BY a.id"
        ),
        {"key": f"%{_KEY}%"},
    )
    found: dict[int, list[str]] = {}
    for student_id, raw in rows:
        payload = json.loads(raw)
        values = payload.get(_KEY) if isinstance(payload, dict) else None
        if not isinstance(values, list):
            continue
        known = found.setdefault(student_id, [])
        for value in values:
            if (
                isinstance(value, str)
                and value not in known
                and not _EMAIL.fullmatch(value.strip())
            ):
                known.append(value)
    return {student_id: values for student_id, values in found.items() if values}


def upgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
    recorded = _recorded_values()
    op.add_column(
        "students",
        sa.Column("former_identifiers", postgresql.JSONB(), nullable=True),
    )
    for student_id, values in recorded.items():
        op.get_bind().execute(
            sa.text(
                "UPDATE students SET former_identifiers = CAST(:values AS jsonb) "
                "WHERE id = :id"
            ),
            {"values": json.dumps(values), "id": student_id},
        )


def downgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
    op.drop_column("students", "former_identifiers")
