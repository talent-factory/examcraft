"""restrict older versions of prompts to the readers of the active one (EXAMCRAFT-390)

Since EXAMCRAFT-387, saving a prompt also restricts its older versions. Prompts
that were restricted before that kept older versions that more people may read.
This migration closes that gap once, for all owners and for archived institution
defaults.

The active version of a family is the reference; families without an active
version stay unchanged. If several versions are active, the one with the highest
number counts. All other versions are checked, also those with a higher number,
as when the active version is saved. A version that more people may read gets

- the tier of the active version, or
- `private`, if that tier would let somebody new read it: the other version
  belongs to an unrelated Org-Unit or to another institution.

No visibility is widened. Owners keep reading their own versions; private
versions without an owner are left to superusers and `prompt:read_all`.
`updated_at` is left alone. The rules mirror `_restricted_tier` in the premium
prompt service, except that an archived institution default stays one if the
active version is an ordinary institution prompt: both have the same readers.

IRREVERSIBLE: the previous visibility is not recorded. Runs on startup in
production: `docker-entrypoint.sh` always runs `alembic upgrade head`.

The table is locked against changes, not against reading: during a deployment the
old API still saves prompts, and a version that was made private meanwhile must
not get back the tier read before. EXCLUSIVE also stops `SELECT ... FOR UPDATE`,
with which saving starts; a weaker lock could deadlock with it.

`lock_timeout` is a safety net: if another transaction holds a conflicting lock
for longer, the attempt fails and rolls back instead of blocking the startup, and
`docker-entrypoint.sh` retries it.

Revision ID: ex390_restrict_old_versions
Revises: ex356_job_finished_at
Create Date: 2026-12-28 09:00:00.000000
"""

import logging
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "ex390_restrict_old_versions"
down_revision: Union[str, None] = "ex356_job_finished_at"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger("alembic.runtime.migration")

_LOCK_TIMEOUT = "5s"

# `units` lists every Org-Unit with itself and all units below it; UNION (not
# UNION ALL) ends the recursion even if the hierarchy contained a cycle.
# Members of a unit also read the prompts of the units below it, so a version of
# a higher unit than the active one has fewer readers and stays unchanged.
_RESTRICT = """
WITH RECURSIVE units (id, below_id) AS (
    SELECT id, id FROM org_units
    UNION
    SELECT u.id, o.id
    FROM units u JOIN org_units o ON o.parent_org_unit_id = u.below_id
),
active AS (
    SELECT DISTINCT ON (COALESCE(parent_id, id))
        COALESCE(parent_id, id) AS family_id,
        id, visibility, is_institution_default, org_unit_id, institution_id
    FROM prompts
    WHERE is_active
    ORDER BY COALESCE(parent_id, id), version DESC, id DESC
),
wider AS (
    SELECT
        v.id,
        a.visibility,
        a.is_institution_default,
        a.org_unit_id,
        a.visibility = 'private'
            OR v.institution_id <> a.institution_id
            OR (
                v.visibility = 'team' AND a.visibility = 'team'
                AND NOT EXISTS (
                    SELECT 1 FROM units u
                    WHERE u.id = a.org_unit_id AND u.below_id = v.org_unit_id
                )
            ) AS make_private
    FROM prompts v
    JOIN active a ON a.family_id = COALESCE(v.parent_id, v.id) AND a.id <> v.id
    WHERE v.visibility <> 'private'
      AND a.visibility <> 'system'
      AND (
        v.visibility = 'system'
        OR a.visibility = 'private'
        OR v.institution_id <> a.institution_id
        OR (v.visibility = 'institution' AND a.visibility = 'team')
        OR (
            v.visibility = 'team' AND a.visibility = 'team'
            AND NOT EXISTS (
                SELECT 1 FROM units u
                WHERE u.id = v.org_unit_id AND u.below_id = a.org_unit_id
            )
        )
      )
)
UPDATE prompts p
SET visibility = CASE WHEN w.make_private THEN 'private' ELSE w.visibility END,
    is_institution_default = NOT w.make_private AND w.is_institution_default,
    org_unit_id = CASE WHEN w.make_private THEN NULL ELSE w.org_unit_id END
FROM wider w
WHERE p.id = w.id
"""


def upgrade() -> None:
    op.execute(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'")
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("prompts"):
        return
    op.execute("LOCK TABLE prompts IN EXCLUSIVE MODE")
    restricted = bind.execute(sa.text(_RESTRICT)).rowcount
    logger.info("Restricted the visibility of %s older prompt versions", restricted)


def downgrade() -> None:
    # The previous visibility cannot be restored.
    pass
