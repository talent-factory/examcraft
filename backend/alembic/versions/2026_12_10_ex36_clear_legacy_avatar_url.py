"""Unerlaubte Alt-Avatar-URLs bereinigen (EXAMCRAFT-36)

Vor EXAMCRAFT-168 konnte ``users.avatar_url`` per API beliebig gesetzt werden
und wurde vom Proxy serverseitig abgerufen (SSRF). Seither wird die URL nie
mehr abgerufen, sondern dient nur als Änderungsmarker des Login-Syncs. Zeilen
ohne gespeichertes Bild (``avatar_data IS NULL``) und Zeilen mit eigenem Upload
(``avatar_source = 'upload'``, der Sync überspringt sie, die URL wird nie
gebraucht) tragen daher nur noch einen ungeprüften Altwert: er wird geleert. Der nächste Login synchronisiert das
Bild neu, über den gehärteten Abruf (https, Host-Allowlist, öffentliche IP).

Reine Datenbereinigung ohne Schemaänderung; ein UPDATE auf ``users``. Das
Downgrade kann die gelöschten Werte nicht wiederherstellen (bewusst).

Revision ID: ex36_clear_legacy_avatar_url
Revises: ex275_git_import
Create Date: 2026-12-10 21:30:00.000000
"""

from typing import Sequence, Union

from alembic import op

revision: str = "ex36_clear_legacy_avatar_url"
down_revision: Union[str, None] = "ex275_git_import"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "UPDATE users SET avatar_url = NULL "
        "WHERE avatar_url IS NOT NULL "
        "AND (avatar_data IS NULL OR avatar_source = 'upload')"
    )


def downgrade() -> None:
    # Die bereinigten Werte sind nicht wiederherstellbar.
    pass
