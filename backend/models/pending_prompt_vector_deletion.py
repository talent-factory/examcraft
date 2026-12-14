"""PendingPromptVectorDeletion: Prompt-Vektoren in Qdrant, die nach einer
Konto-Löschung noch entfernt werden müssen (EXAMCRAFT-299, Art. 17 DSGVO).

Analog zu ``PendingVectorDeletion`` (EXAMCRAFT-298): Die Zeile entsteht in
derselben Transaktion wie die Löschung des Users, ein Celery-Job wiederholt
die Löschung und entfernt die Zeile, sobald Qdrant sie bestätigt hat.

Bewusst ohne Fremdschlüssel und ohne User-Bezug: ``prompt_id`` ist die UUID
des Prompts (payload ``prompt_id`` in Qdrant) als String.
"""

from sqlalchemy import Column, DateTime, Integer, String, Text
from sqlalchemy.sql import func

from database import Base


class PendingPromptVectorDeletion(Base):
    __tablename__ = "pending_prompt_vector_deletions"

    id = Column(Integer, primary_key=True, index=True)
    prompt_id = Column(String(36), nullable=False, unique=True, index=True)
    attempts = Column(Integer, nullable=False, server_default="0")
    last_error = Column(Text, nullable=True)
    last_attempt_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
