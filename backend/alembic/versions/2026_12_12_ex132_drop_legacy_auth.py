"""Alten Login entfernen: password_hash, Token-Tabellen und Token-Spalten (EXAMCRAFT-132)

Etappe 4 des Cutovers auf den einen Login über tessera/Zitadel (ADR 0008),
frühestens 30 Tage nach dem Cutover vom 2026-11-19.

DESTRUKTIV. AUTO_MIGRATE ist in Produktion ``true``: Die Migration läuft beim
nächsten Start von ``examcraft-api`` automatisch. Vorher Snapshot von
``examcraft-db`` (``fly volumes snapshots create``), danach ist der Zustand
nur noch über den Snapshot wiederherstellbar.

Entfernt werden:

- Spalten ``users.password_hash``, ``users.password_reset_token``,
  ``users.password_reset_expires``, ``users.email_verification_token``,
  ``users.email_verification_expires``
- Tabellen ``password_reset_tokens``, ``email_verification_tokens`` und
  ``user_sessions`` (JWT-Sessions und Refresh-Tokens, abgelöst durch
  ``auth_sessions``)

Der Status ``pending`` bleibt ein gültiger Wert von ``users.status`` (kein
CHECK, keine Zeilen werden angefasst). ``oauth_accounts`` und
``users.password_changed_at`` bleiben.

``IF EXISTS``, damit die Migration auch auf einer teilweise bereinigten
Datenbank durchläuft. Das Downgrade stellt nur das Schema (Spalten nullable,
Tabellen leer) wieder her, nie die Daten.

Revision ID: ex132_drop_legacy_auth
Revises: ex299_pending_prompt_vec
Create Date: 2026-12-12 13:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "ex132_drop_legacy_auth"
down_revision: Union[str, None] = "ex299_pending_prompt_vec"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_USER_COLUMNS = (
    "password_hash",
    "password_reset_token",
    "password_reset_expires",
    "email_verification_token",
    "email_verification_expires",
)
_TABLES = ("password_reset_tokens", "email_verification_tokens", "user_sessions")


def upgrade() -> None:
    for table in _TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table}")
    for column in _USER_COLUMNS:
        op.execute(f"ALTER TABLE users DROP COLUMN IF EXISTS {column}")


def downgrade() -> None:
    op.add_column("users", sa.Column("password_hash", sa.String(255), nullable=True))
    op.add_column(
        "users", sa.Column("password_reset_token", sa.String(255), nullable=True)
    )
    op.add_column(
        "users",
        sa.Column("password_reset_expires", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "users", sa.Column("email_verification_token", sa.String(255), nullable=True)
    )
    op.add_column(
        "users",
        sa.Column(
            "email_verification_expires", sa.DateTime(timezone=True), nullable=True
        ),
    )
    op.create_unique_constraint(
        "users_password_reset_token_key", "users", ["password_reset_token"]
    )
    op.create_unique_constraint(
        "users_email_verification_token_key", "users", ["email_verification_token"]
    )

    now = sa.text("now()")
    op.create_table(
        "email_verification_tokens",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token", sa.String(255), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_used", sa.Boolean(), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=now, nullable=False
        ),
    )
    op.create_index(
        "ix_email_verification_tokens_id", "email_verification_tokens", ["id"]
    )
    op.create_index(
        "ix_email_verification_tokens_token",
        "email_verification_tokens",
        ["token"],
        unique=True,
    )

    op.create_table(
        "password_reset_tokens",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_used", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=now, nullable=False
        ),
    )
    op.create_index("ix_password_reset_tokens_id", "password_reset_tokens", ["id"])
    op.create_index(
        "ix_password_reset_tokens_user_id", "password_reset_tokens", ["user_id"]
    )
    op.create_index(
        "ix_password_reset_tokens_token_hash",
        "password_reset_tokens",
        ["token_hash"],
        unique=True,
    )

    op.create_table(
        "user_sessions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_jti", sa.String(255), nullable=False),
        sa.Column("refresh_token_jti", sa.String(255), nullable=True),
        sa.Column("user_agent", sa.String(500), nullable=True),
        sa.Column("ip_address", sa.String(45), nullable=True),
        sa.Column("device_type", sa.String(50), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=now, nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "last_activity_at",
            sa.DateTime(timezone=True),
            server_default=now,
            nullable=False,
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_user_sessions_id", "user_sessions", ["id"])
    op.create_index("ix_user_sessions_user_id", "user_sessions", ["user_id"])
    op.create_index("ix_user_sessions_expires_at", "user_sessions", ["expires_at"])
    op.create_index("ix_user_sessions_is_active", "user_sessions", ["is_active"])
    op.create_index(
        "ix_user_sessions_token_jti", "user_sessions", ["token_jti"], unique=True
    )
    op.create_index(
        "ix_user_sessions_refresh_token_jti",
        "user_sessions",
        ["refresh_token_jti"],
        unique=True,
    )
