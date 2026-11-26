"""tier_quotas: Kontingent «KI-Anfragen pro Monat» (EXAMCRAFT-228)

Legt die Ressource ``ai_edit_requests`` je Tarif an. Eine fehlende Zeile
gilt in ``RBACService.check_resource_quota`` als unbegrenzt, darum muss sie in
bestehenden Umgebungen angelegt werden. Der Professional-Wert 500 ist
provisorisch (Festlegung in EXAMCRAFT-235). Idempotent: bestehende Zeilen
bleiben unverändert, Tarife ohne Eintrag in ``subscription_tiers`` werden
übersprungen.

Downgrade: entfernt die Zeilen wieder.

Revision ID: ec228_ai_requests_quota
Revises: ec211_backfill_versions
Create Date: 2026-11-26 08:00:00.000000
"""

from typing import Sequence, Union

from alembic import op

revision: str = "ec228_ai_requests_quota"
down_revision: Union[str, None] = "ec211_backfill_versions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO tier_quotas (tier_id, resource_type, quota_limit)
        SELECT t.id, 'ai_edit_requests', q.quota_limit
        FROM subscription_tiers t
        JOIN (VALUES
            ('tier_professional', 500),
            ('tier_enterprise', -1)
        ) AS q(tier_id, quota_limit) ON q.tier_id = t.id
        ON CONFLICT (tier_id, resource_type) DO NOTHING
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM tier_quotas WHERE resource_type = 'ai_edit_requests'")
