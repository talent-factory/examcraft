"""portfolio_assessments.created_by: NOT NULL, ON DELETE CASCADE (EXAMCRAFT-61)

Ein Portfolio-Assessment hat immer genau eine zuständige Lehrperson. Wird die
Lehrperson gelöscht (DSGVO-Löschung), werden ihre Assessments samt Schülerdaten
mitgelöscht (Phasenresultate, Jobs, Dokumente per FK-Kaskade), statt als
unerreichbare Waisen zu bleiben.

ACHTUNG (AUTO_MIGRATE=true in Produktion): Existiert noch ein Assessment ohne
Owner (``created_by IS NULL``), bricht die Migration mit einer klaren Meldung
ab. Vor dem Deploy prüfen:
``SELECT count(*) FROM portfolio_assessments WHERE created_by IS NULL;``
Die Migration löscht von sich aus keine Schülerdaten.

Revision ID: ex61_assessment_owner
Revises: ex299_pending_prompt_vec
Create Date: 2026-12-12 21:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "ex61_assessment_owner"
down_revision: Union[str, None] = "ex299_pending_prompt_vec"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "portfolio_assessments"
FK_NAME = "portfolio_assessments_created_by_fkey"


def _owner_fk_names(inspector: sa.Inspector) -> list[str]:
    return [
        fk["name"]
        for fk in inspector.get_foreign_keys(TABLE)
        if fk["constrained_columns"] == ["created_by"] and fk["name"]
    ]


def _replace_fk(ondelete: str) -> None:
    inspector = sa.inspect(op.get_bind())
    names = _owner_fk_names(inspector)
    if not names:
        raise RuntimeError(
            f"{TABLE}.created_by hat keinen benannten Fremdschluessel; "
            "Migration abgebrochen statt einen zweiten anzulegen."
        )
    for name in names:
        op.drop_constraint(name, TABLE, type_="foreignkey")
    op.create_foreign_key(
        FK_NAME, TABLE, "users", ["created_by"], ["id"], ondelete=ondelete
    )


def upgrade() -> None:
    bind = op.get_bind()
    if TABLE not in sa.inspect(bind).get_table_names():
        return
    orphans = bind.execute(
        sa.text(f"SELECT count(*) FROM {TABLE} WHERE created_by IS NULL")
    ).scalar()
    if orphans:
        raise RuntimeError(
            f"{orphans} Portfolio-Assessment(s) ohne Owner (created_by IS NULL): "
            "zuerst einer Lehrperson zuordnen oder bewusst löschen, dann erneut "
            "migrieren (EXAMCRAFT-61)."
        )
    op.alter_column(TABLE, "created_by", existing_type=sa.Integer(), nullable=False)
    _replace_fk("CASCADE")


def downgrade() -> None:
    if TABLE not in sa.inspect(op.get_bind()).get_table_names():
        return
    _replace_fk("SET NULL")
    op.alter_column(TABLE, "created_by", existing_type=sa.Integer(), nullable=True)
