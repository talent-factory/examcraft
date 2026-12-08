"""Celery task keeping the semantic question index current (EXAMCRAFT-16)."""

import logging
from typing import Dict

from celery_app import celery_app
from database import SessionLocal
from services import question_index_service
from tasks.document_tasks import run_async

logger = logging.getLogger(__name__)


@celery_app.task(
    bind=True,
    name="tasks.question_index_tasks.sync_question_index",
    priority=3,
    max_retries=3,
    default_retry_delay=30,
)
def sync_question_index(self, question_id: int) -> Dict[str, object]:
    """Index, re-index or remove one question according to its current state."""
    db = SessionLocal()
    try:
        status = run_async(question_index_service.sync_question(db, question_id))
        if status == "unavailable":
            logger.warning("Question index unavailable, %s not synced", question_id)
        return {"question_id": question_id, "status": status}
    except Exception as exc:
        db.rollback()
        logger.error(
            "Question index sync failed for %s (attempt %s)",
            question_id,
            self.request.retries + 1,
            exc_info=True,
        )
        raise self.retry(exc=exc)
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
