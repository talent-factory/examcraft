"""grades.viewed_at / viewed_by: proof of viewing for bulk approval (EXAMCRAFT-49)

Bulk approval only accepts grades that the approving teacher has viewed in the
review queue. Two nullable columns, no backfill: existing proposals count as
not viewed and must be opened once before they can be bulk-approved.

Revision ID: ex49_grade_viewed
Revises: ex61_assessment_owner
Create Date: 2026-12-13 20:30:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "ex49_grade_viewed"
down_revision: Union[str, None] = "ex61_assessment_owner"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "grades", sa.Column("viewed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("grades", sa.Column("viewed_by", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "grades_viewed_by_fkey",
        "grades",
        "users",
        ["viewed_by"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("grades_viewed_by_fkey", "grades", type_="foreignkey")
    op.drop_column("grades", "viewed_by")
    op.drop_column("grades", "viewed_at")
