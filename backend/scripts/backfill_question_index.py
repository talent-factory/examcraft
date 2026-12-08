"""Build or repair the semantic question index (EXAMCRAFT-16).

Indexes every approved, non-archived question and removes index entries of
questions that no longer qualify (archived, withdrawn, deleted). Safe to run
repeatedly; each question is an idempotent upsert.

Usage (inside the backend container, Full deployment with Qdrant):

    python scripts/backfill_question_index.py [--limit N] [--dry-run]
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
)
logger = logging.getLogger("backfill_question_index")


async def backfill(limit: int | None, dry_run: bool) -> int:
    from database import SessionLocal
    from models.question_review import QuestionReview, ReviewStatus
    from services import question_index_service

    index = question_index_service.get_question_index()
    if index is None:
        logger.error("No vector service with question support (Premium/Qdrant).")
        return 1

    db = SessionLocal()
    try:
        approved_ids = [
            row[0]
            for row in db.query(QuestionReview.id)
            .filter(
                QuestionReview.review_status == ReviewStatus.APPROVED.value,
                QuestionReview.archived_at.is_(None),
            )
            .order_by(QuestionReview.id)
            .all()
        ]
        stale_ids = sorted(set(index.list_indexed_question_ids()) - set(approved_ids))
        if limit:  # caps both lists
            approved_ids = approved_ids[:limit]
            stale_ids = stale_ids[:limit]
        logger.info(
            "%d question(s) to index, %d stale index entrie(s) to remove",
            len(approved_ids),
            len(stale_ids),
        )
        if dry_run:
            logger.info("Dry-run: nothing changed.")
            return 0

        failures = 0
        for question_id in [*approved_ids, *stale_ids]:
            try:
                status = await question_index_service.sync_question(db, question_id)
                logger.info("question %s: %s", question_id, status)
            except Exception:
                db.rollback()  # a failed query must not poison the next question
                failures += 1
                logger.exception("question %s failed", question_id)
        logger.info("Backfill done, %d failure(s)", failures)
        return 0 if failures == 0 else 1
    finally:
        db.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--limit", type=int, default=None, help="Cap indexed and removed entries each"
    )
    parser.add_argument("--dry-run", action="store_true", help="Count, don't act")
    args = parser.parse_args()
    return asyncio.run(backfill(args.limit, args.dry_run))


if __name__ == "__main__":
    sys.exit(main())
