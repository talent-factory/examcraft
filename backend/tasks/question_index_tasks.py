"""Celery task keeping the semantic question index current (EXAMCRAFT-16)."""

import logging
from typing import Dict

from celery_app import celery_app
from database import SessionLocal
from services import question_index_service
from tasks.document_tasks import run_async

logger = logging.getLogger(__name__)


@celery_app.task(
    name="tasks.question_index_tasks.sync_question_index",
    priority=3,
    max_retries=3,
    default_retry_delay=30,
)
def sync_question_index(question_id: int) -> Dict[str, object]:
    """Index, re-index or remove one question according to its current state."""
    db = SessionLocal()
    try:
        status = run_async(question_index_service.sync_question(db, question_id))
        return {"question_id": question_id, "status": status}
    finally:
        db.close()


def enqueue_question_sync(*question_ids: int) -> None:
    """Queue an index sync per question; never raises.

    Call after the database commit. A broker outage must not fail the user's
    action; the backfill script repairs missed entries.
    """
    for question_id in question_ids:
        try:
            sync_question_index.delay(question_id)
        except Exception:
            logger.warning(
                "Could not queue question index sync for %s",
                question_id,
                exc_info=True,
            )
