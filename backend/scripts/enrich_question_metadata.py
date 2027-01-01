"""
One-time script to enrich existing questions with bloom_level and estimated_time_minutes.
Bloom-level is determined via the LLM-Gateway in batches (TF-440).
Estimated time is computed via a lookup table.

Usage:
    # From backend directory (local or Docker):
    python scripts/enrich_question_metadata.py

    # Also called automatically by docker-entrypoint.sh on startup.

Requires:
    - DATABASE_URL env var (or .env file)
    - LLM_GATEWAY_URL + LLM_GATEWAY_API_KEY env var
"""

import json
import logging
import os
import sys

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

TIME_ESTIMATES = {
    ("single_choice", "easy"): 1,
    ("single_choice", "medium"): 2,
    ("single_choice", "hard"): 3,
    ("true_false", "easy"): 1,
    ("true_false", "medium"): 1,
    ("true_false", "hard"): 2,
    ("open_ended", "easy"): 3,
    ("open_ended", "medium"): 5,
    ("open_ended", "hard"): 8,
}

BATCH_SIZE = 10


def get_bloom_levels(client, questions: list[dict]) -> list[dict]:
    """Ask the LLM-Gateway to determine bloom levels for a batch of questions."""
    from services import llm_gateway

    questions_text = json.dumps(questions, ensure_ascii=False, indent=2)

    response = client.chat.completions.create(
        model=llm_gateway.ALIAS_GENERATION,
        max_tokens=1024,
        messages=[
            {
                "role": "user",
                "content": f"""Bestimme die Bloom-Taxonomie-Stufe (1-6) fuer jede Frage:
1=Erinnern, 2=Verstehen, 3=Anwenden, 4=Analysieren, 5=Bewerten, 6=Erschaffen

Fragen:
{questions_text}

Antwort als JSON-Array (NUR das Array, kein Markdown):
[{{"id": 1, "bloom_level": 3}}, ...]""",
            }
        ],
    )

    choices = getattr(response, "choices", None) or []
    if not choices:
        raise ValueError("Gateway-Antwort enthielt keine Choices")
    text = (choices[0].message.content or "").strip()
    # Handle potential markdown code fences
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0].strip()

    results = json.loads(text, strict=False)
    if not isinstance(results, list):
        raise ValueError(f"Expected list from Gateway, got {type(results).__name__}")
    return results


def _validated_bloom_level(bloom: object, question_id: int) -> int | None:
    """Returns ``bloom`` if it's a valid Bloom-Taxonomy level (1-6), else logs
    why it was rejected and returns ``None``."""
    if bloom is None:
        logger.warning(f"No bloom_level returned for question {question_id}")
        return None
    if not isinstance(bloom, int) or not (1 <= bloom <= 6):
        logger.warning(
            f"Invalid bloom_level {bloom} for question {question_id}, skipping"
        )
        return None
    return bloom


def main():
    # Deferred imports: path setup needed for model imports
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

    from dotenv import load_dotenv

    load_dotenv()

    import openai
    from sqlalchemy.orm import sessionmaker

    from database import _normalize_db_url, create_app_engine
    from models.question_review import QuestionReview
    from services.question_content import effective_version
    from sqlalchemy.orm import selectinload
    from services import llm_gateway

    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        logger.error("DATABASE_URL not set")
        return
    # TF-938: pin psycopg2 explicitly — SQLAlchemy 2.1 changed the implicit
    # default driver for scheme-less postgresql:// URLs to psycopg (v3),
    # which isn't installed here.
    database_url = _normalize_db_url(database_url)

    if not llm_gateway.gateway_enabled():
        logger.error("LLM_GATEWAY_URL not set")
        return
    if not llm_gateway.gateway_api_key():
        logger.error("LLM_GATEWAY_API_KEY not set")
        return

    # Keeps question texts out of the errors logged below
    engine = create_app_engine(database_url)
    Session = sessionmaker(bind=engine)
    db = Session()
    client = llm_gateway.make_openai_client()

    try:
        # EXAMCRAFT-217: content lives in question_versions. Enrich only the
        # effective version of each question (the one the question row used to
        # mirror); older versions may be pinned by exams and stay untouched.
        questions_to_enrich = [
            version
            for version in (
                effective_version(question)
                for question in db.query(QuestionReview)
                .options(selectinload(QuestionReview.versions))
                .all()
            )
            if version is not None and version.bloom_level is None
        ]

        total = len(questions_to_enrich)
        logger.info(f"Found {total} questions to enrich")

        if total == 0:
            logger.info("Nothing to do")
            return

        enriched = 0
        for i in range(0, total, BATCH_SIZE):
            batch = questions_to_enrich[i : i + BATCH_SIZE]

            batch_data = [
                {"id": q.id, "question": q.question_text, "type": q.question_type}
                for q in batch
            ]

            try:
                actually_enriched = 0
                results = get_bloom_levels(client, batch_data)
                bloom_map = {r["id"]: r["bloom_level"] for r in results}

                for q in batch:
                    bloom = _validated_bloom_level(bloom_map.get(q.id), q.id)
                    if bloom is not None:
                        q.bloom_level = bloom
                        actually_enriched += 1

                    if q.estimated_time_minutes is None:
                        q.estimated_time_minutes = TIME_ESTIMATES.get(
                            (q.question_type, q.difficulty), 3
                        )

                db.commit()
                enriched += actually_enriched
                logger.info(f"Progress: {enriched}/{total} questions enriched")

            except openai.AuthenticationError:
                logger.error("LLM_GATEWAY_API_KEY is invalid. Aborting enrichment.")
                break
            except openai.RateLimitError:
                logger.warning(f"Rate limited at batch {i}. Stopping enrichment.")
                break
            except json.JSONDecodeError as e:
                logger.error(
                    f"Batch {i}-{i + BATCH_SIZE}: Gateway returned unparseable JSON: {e}"
                )
                db.rollback()
                continue
            except Exception as e:
                logger.error(
                    f"Batch {i}-{i + BATCH_SIZE} unexpected failure: {e}", exc_info=True
                )
                db.rollback()
                continue

        logger.info(f"Done. Enriched {enriched}/{total} questions.")
    finally:
        db.close()


if __name__ == "__main__":
    main()
