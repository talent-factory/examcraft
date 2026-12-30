"""
QuestionGenerationJob — Ownership-Tracking für asynchrone Fragengenerierungs-Tasks.
Wird vor dem Celery-Task-Dispatch erstellt, damit der WebSocket-Ownership-Check
immer einen Eintrag findet.
"""

from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    false,
)

from database import Base


class QuestionGenerationJob(Base):
    __tablename__ = "question_generation_jobs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_id = Column(String, unique=True, index=True, nullable=False)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # TF-972: timezone-aware, so the API serializes it with an offset and the
    # browser shows local time.
    created_at = Column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    topic = Column(String, nullable=True)
    question_count = Column(Integer, nullable=True)
    status = Column(String, default="PENDING", server_default="PENDING", nullable=False)
    request_data = Column(JSON, nullable=True)
    # TF-736: outcome of a SUCCESS run, so an under-filled generation (fewer
    # questions than `question_count`) stays explainable after the Celery
    # result has expired. NULL = not recorded (older rows, or the write failed).
    generated_question_count = Column(Integer, nullable=True)
    context_limited = Column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    # TF-736: when the owner closed the job's entry in the generation panel.
    # `/active-tasks` skips dismissed jobs, so a closed entry stays closed
    # across reloads, tabs and devices. NULL = never dismissed.
    dismissed_at = Column(DateTime(timezone=True), nullable=True)
    # EXAMCRAFT-356: when the job reached a terminal status, set together with it
    # by ``services.generation_job_state.set_terminal_status``. The panel's
    # window for finished jobs is measured from here, because a job may wait for
    # hours before it runs. NULL = not finished, or finished before the column
    # existed (readers fall back to ``created_at``).
    finished_at = Column(DateTime(timezone=True), nullable=True)
    # EXAMCRAFT-73: API error code (``services.rag_errors``) of a FAILURE or
    # REVOKED job, so the reason stays known after the Celery result is gone.
    # NULL = not failed, or not recorded (older rows).
    error_code = Column(String(100), nullable=True)
    # TF-964: how often this job's message was redelivered after a run that was
    # lost mid-task; a message that was only prefetched does not count. Bounds the redelivery loop in generate_questions_task;
    # autoretries are not counted here, they have their own max_retries.
    redelivery_count = Column(Integer, default=0, server_default="0", nullable=False)

    def __init__(self, **kwargs: object) -> None:
        kwargs.setdefault("status", "PENDING")
        super().__init__(**kwargs)
