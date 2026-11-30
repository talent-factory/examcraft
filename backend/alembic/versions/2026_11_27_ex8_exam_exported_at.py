"""exams.exported_at: persistenter Export-Marker (EXAMCRAFT-8)

Additive Migration: nullable Spalte ``exams.exported_at``. Sie wird beim ersten
erfolgreichen Export gesetzt und nie zurückgesetzt; die Löschsperre prüft sie
statt des aktuellen Status (sonst umgehbar über Entwurf → Archivieren).

Backfill: Prüfungen mit ``status = 'exported'`` erhalten ``updated_at`` als
bestmögliche Näherung. Bereits auf «Entwurf» zurückgesetzte, früher exportierte
Prüfungen sind nicht rekonstruierbar und bleiben ohne Marker.

Revision ID: ex8_exam_exported_at
Revises: ec228_ai_requests_quota
Create Date: 2026-11-27 12:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "ex8_exam_exported_at"
down_revision: Union[str, None] = "ec228_ai_requests_quota"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("exams", sa.Column("exported_at", sa.DateTime(), nullable=True))
    op.execute(
        "UPDATE exams SET exported_at = updated_at "
        "WHERE status = 'exported' AND exported_at IS NULL"
    )


def downgrade() -> None:
    op.drop_column("exams", "exported_at")
