"""PendingVectorDeletion: Qdrant-Chunks, die nach der Löschung eines Kontos
(EXAMCRAFT-298) oder eines Dokuments (EXAMCRAFT-436) noch entfernt werden müssen
(Art. 17 DSGVO).

Die Zeile wird in derselben Transaktion wie die Löschung angelegt.
Dadurch geht die Information auch dann nicht verloren, wenn Qdrant im Moment
des Löschens ausfällt oder der Prozess zwischen Commit und Qdrant-Aufruf
stirbt. Ein Celery-Job wiederholt die Löschung und entfernt die Zeile, sobald
Qdrant die Chunks gelöscht hat.

Bewusst ohne Fremdschlüssel: ``document_id`` verweist auf ein bereits
gelöschtes Dokument, ``user_id`` wird nicht gespeichert (kein Personenbezug).
"""

from sqlalchemy import Column, DateTime, Integer, Text
from sqlalchemy.sql import func

from database import Base


class PendingVectorDeletion(Base):
    __tablename__ = "pending_vector_deletions"

    id = Column(Integer, primary_key=True, index=True)
    # ID des gelöschten Dokuments (payload ``document_id`` in Qdrant).
    document_id = Column(Integer, nullable=False, unique=True, index=True)
    attempts = Column(Integer, nullable=False, server_default="0")
    last_error = Column(Text, nullable=True)
    last_attempt_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
