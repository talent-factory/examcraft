"""Ledger of the retention emails to institution admins (EXAMCRAFT-301)."""

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.sql import func

from database import Base


class RetentionNotice(Base):
    """One email to one admin. The row is written before the email is sent.

    The email provider does not recognise duplicates, so this row is what
    prevents them. ``status``:

    * ``sending``: reserved by a run that is about to send
    * ``sent``: accepted by the provider
    * ``failed``: rejected or never reached the provider, the next run tries again
    * ``unknown``: maybe accepted (timeout, server error, crash), never sent again
    """

    __tablename__ = "retention_notices"

    id = Column(Integer, primary_key=True)
    institution_id = Column(
        Integer, ForeignKey("institutions.id", ondelete="CASCADE"), nullable=False
    )
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    kind = Column(String(20), nullable=False)
    # Month of a warning ("2027-04"), empty for the one-time announcement.
    period = Column(String(7), nullable=False)
    status = Column(String(10), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "institution_id",
            "user_id",
            "kind",
            "period",
            name="uq_retention_notices_once",
        ),
        CheckConstraint(
            "kind IN ('announcement', 'expiry')", name="ck_retention_notices_kind"
        ),
        CheckConstraint(
            "status IN ('sending', 'sent', 'failed', 'unknown')",
            name="ck_retention_notices_status",
        ),
    )
