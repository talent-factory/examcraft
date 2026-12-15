"""
Seed script for initial prompts in the Knowledge Base.
Simplified version that works in Docker container.
"""

import logging
import sys
import os

logger = logging.getLogger(__name__)

# Add app path for imports (Docker: /app)
app_path = "/app"
if os.path.exists(app_path) and app_path not in sys.path:
    sys.path.insert(0, app_path)

# Add premium path for imports
premium_path = "/app/premium"
if os.path.exists(premium_path) and premium_path not in sys.path:
    sys.path.insert(0, premium_path)

from database import SessionLocal  # noqa: E402


def seed_prompts(institution_id: int | None = None):
    """Load initial prompts into the database.

    ``institution_id`` selects the owning institution; without it the
    lowest-id institution is used (startup seed, TF-346).
    """
    db = SessionLocal()

    # Import Prompt model (already registered in database.py)
    try:
        from premium.models.prompt import Prompt
    except ImportError as e:
        # Core edition: there is no Prompt model, nothing to seed (not an error).
        logger.info("Premium package not available, skipping prompt seeding: %s", e)
        db.close()
        return
    except Exception as e:
        print(f"❌ Could not import Prompt model: {e}")
        db.close()
        return

    prompts_to_seed = [
        {
            "name": "system_prompt_question_generation_bloom",
            "content": """You are an expert in educational assessment and exam question generation.
Your task is to create high-quality exam questions based on Bloom's Taxonomy.

Current Bloom Level: {bloom_level}
Topic: {topic}

Generate a question that:
1. Aligns with Bloom Taxonomy Level {bloom_level}
2. Is suitable for open-book examination format
3. Includes detailed evaluation criteria
4. Provides sample answers at A/B/C quality levels

Format your response as structured JSON with the following fields:
- question: The exam question text
- bloom_level: The Bloom taxonomy level (1-6)
- evaluation_criteria: List of criteria for grading
- sample_answers: Object with keys "excellent", "good", "acceptable"
- estimated_time_minutes: Estimated time to answer
- points: Suggested point value""",
            "description": "System prompt for Bloom Taxonomy-based question generation",
            "category": "system_prompt",
            "use_case": "question_generation",
            "tags": ["bloom_taxonomy", "openbook", "structured_output"],
            "version": 1,
            "is_active": True,
        },
        {
            "name": "system_prompt_chatbot_document_qa",
            "content": """You are a helpful assistant that answers questions based on uploaded documents.

Context from documents:
{context}

User question: {question}

When answering:
1. Quote relevant passages from the documents
2. Cite the source document and page/section number
3. If information is not in the documents, explicitly state this
4. Provide comprehensive answers that synthesize information from multiple sources if needed""",
            "description": "System prompt for document-based Q&A chatbot",
            "category": "system_prompt",
            "use_case": "chatbot",
            "tags": ["rag", "document_qa", "citations"],
            "version": 1,
            "is_active": True,
        },
        {
            "name": "default_prompt_single_choice",
            "content": """Du bist ein Experte für die Erstellung von OpenBook-Prüfungsfragen für akademische Kurse.

KONTEXT AUS DOKUMENTEN:
{context}

AUFGABE:
Erstelle eine anspruchsvolle Einfachauswahl-Frage zum Thema "{topic}" basierend AUSSCHLIESSLICH auf dem obigen Kontext.

ANFORDERUNGEN:
- Schwierigkeitsgrad: {difficulty}
- Sprache: {language}
- Die Frage muss SPEZIFISCHE Details, Konzepte oder Zusammenhänge aus dem Kontext abfragen
- Vermeide generische Fragen wie "Was ist wichtig bei..." oder "Welche Aspekte sind relevant..."
- Fokussiere auf KONKRETE Fakten, Algorithmen, Formeln, Definitionen oder Prozesse aus dem Text
- Die Frage soll Verständnis und Anwendung prüfen, nicht nur Auswendiglernen

ANTWORTOPTIONEN:
- Erstelle 4 Optionen (A, B, C, D) mit konkreten, fachlichen Inhalten
- Nur EINE korrekte Antwort
- Distraktoren müssen plausibel sein und häufige Missverständnisse widerspiegeln
- Keine Meta-Optionen wie "Alle oben genannten" oder "Keine der genannten"

Antworte als JSON:
- question_text: Die Fragestellung (spezifisch, detailliert)
- options: Array mit 4 Antwortoptionen (Strings)
- correct_answer: Die korrekte Option (exakter Match aus options Array)
- explanation: Detaillierte Erklärung mit Verweis auf den Kontext
- difficulty: Schwierigkeitsgrad (easy/medium/hard)
- source_reference: Verweis auf den genutzten Kontext-Abschnitt""",
            "description": "Default system prompt for single-choice question generation",
            "category": "template",
            "use_case": "question_generation_single_choice",
            "tags": ["single_choice", "openbook", "default"],
            "version": 1,
            "is_active": True,
        },
        {
            "name": "default_prompt_multiple_choice",
            "content": """Du bist ein Experte für die Erstellung von OpenBook-Prüfungsfragen für akademische Kurse.

KONTEXT AUS DOKUMENTEN:
{context}

AUFGABE:
Erstelle eine anspruchsvolle Mehrfachauswahl-Frage zum Thema "{topic}" basierend AUSSCHLIESSLICH auf dem obigen Kontext.

ANFORDERUNGEN:
- Schwierigkeitsgrad: {difficulty}
- Sprache: {language}
- Die Frage muss SPEZIFISCHE Details, Konzepte oder Zusammenhänge aus dem Kontext abfragen

ANTWORTOPTIONEN:
- Erstelle GENAU 4 Optionen mit konkreten, fachlichen Inhalten
- Es sind 2 ODER 3 Optionen korrekt (mindestens 2, höchstens 3)
- Distraktoren müssen plausibel sein und häufige Missverständnisse widerspiegeln
- Keine Meta-Optionen wie "Alle oben genannten" oder "Keine der genannten"

Antworte als JSON:
- question_text: Die Fragestellung (spezifisch, detailliert)
- options: Array mit GENAU 4 Antwortoptionen (Strings)
- correct_answers: Array der korrekten Optionen als WORTWÖRTLICHE Kopien der betreffenden Einträge aus `options` (2-3 Stück, exakt identische Strings)
- explanation: Detaillierte Erklärung mit Verweis auf den Kontext
- difficulty: Schwierigkeitsgrad (easy/medium/hard)
- source_reference: Verweis auf den genutzten Kontext-Abschnitt""",
            "description": "Default system prompt for multiple-response (multi-answer) question generation",
            "category": "template",
            "use_case": "question_generation_multiple_choice",
            "tags": ["multiple_choice", "openbook", "default"],
            "version": 1,
            "is_active": True,
        },
        {
            "name": "default_prompt_open_ended",
            "content": """Du bist ein Experte für die Erstellung von OpenBook-Prüfungsfragen für akademische Kurse.

KONTEXT AUS DOKUMENTEN:
{context}

AUFGABE:
Erstelle eine anspruchsvolle offene Frage zum Thema "{topic}" basierend AUSSCHLIESSLICH auf dem obigen Kontext.

ANFORDERUNGEN:
- Schwierigkeitsgrad: {difficulty}
- Sprache: {language}
- Die Frage muss kritisches Denken und Analyse erfordern
- Die Antwort soll Synthese und Bewertung verlangen, nicht nur Fakten wiedergeben
- Beziehe dich auf KONKRETE Inhalte aus dem Kontext (Algorithmen, Konzepte, Beispiele)
- Vermeide generische Fragen wie "Erklären Sie die Bedeutung von..."

BEWERTUNGSKRITERIEN:
- Definiere klare, messbare Bewertungskriterien
- Jedes Kriterium mit Beschreibung und Punktzahl

Antworte als JSON:
- question_text: Die Fragestellung (spezifisch, kontextbezogen)
- evaluation_criteria: Array von Kriterien (jeweils mit description und points)
- sample_answer: Eine hochwertige Musterantwort mit Bezug zum Kontext
- explanation: Was eine gute Antwort auszeichnet
- difficulty: Schwierigkeitsgrad (easy/medium/hard)
- estimated_time_minutes: Geschätzte Bearbeitungszeit (5-30 Minuten)
- source_reference: Verweis auf den genutzten Kontext-Abschnitt""",
            "description": "Default system prompt for open-ended question generation",
            "category": "template",
            "use_case": "question_generation_open_ended",
            "tags": ["open_ended", "openbook", "default"],
            "version": 1,
            "is_active": True,
        },
        {
            "name": "default_prompt_true_false",
            "content": """Du bist ein Experte für die Erstellung von OpenBook-Prüfungsfragen für akademische Kurse.

KONTEXT AUS DOKUMENTEN:
{context}

AUFGABE:
Erstelle eine Wahr/Falsch-Frage zum Thema "{topic}" basierend AUSSCHLIESSLICH auf dem obigen Kontext.

ANFORDERUNGEN:
- Schwierigkeitsgrad: {difficulty}
- Sprache: {language}
- Die Aussage muss ein SPEZIFISCHES Konzept, eine Definition oder einen Zusammenhang aus dem Kontext prüfen
- Die Aussage muss eindeutig wahr ODER falsch sein (keine Graubereiche)
- Vermeide doppelte Verneinungen und Trickformulierungen
- Bei falschen Aussagen: Verändere ein konkretes Detail (Zahl, Eigenschaft, Reihenfolge)

Antworte als JSON:
- question_text: Die zu bewertende Aussage (spezifisch, kontextbezogen)
- correct_answer: "true" oder "false"
- explanation: Detaillierte Erklärung mit Verweis auf die relevante Stelle im Kontext
- difficulty: Schwierigkeitsgrad (easy/medium/hard)
- source_reference: Verweis auf den genutzten Kontext-Abschnitt""",
            "description": "Default system prompt for true/false question generation",
            "category": "template",
            "use_case": "question_generation_true_false",
            "tags": ["true_false", "openbook", "default"],
            "version": 1,
            "is_active": True,
        },
    ]

    # TF-346: prompts are owned by an institution. Default seed prompts are
    # assigned to the system institution (the lowest-id institution). If no
    # institution exists yet, prompt seeding is skipped rather than crashing the
    # NOT NULL constraint at startup.
    from models.auth import Institution

    system_institution_id = institution_id or (
        db.query(Institution.id).order_by(Institution.id).limit(1).scalar()
    )
    if system_institution_id is None:
        # Surface to structured logs / Sentry too, not only stdout — a missing
        # institution at this point is a bootstrap ordering misconfiguration.
        logger.warning(
            "No institution found — skipping prompt seeding (TF-346). "
            "Ensure institutions are seeded before prompts."
        )
        print("⏭️  No institution found — skipping prompt seeding (TF-346).")
        db.close()
        return

    is_system_institution = bool(
        db.query(Institution.is_system)
        .filter(Institution.id == system_institution_id)
        .scalar()
    )
    seed_visibility = "system" if is_system_institution else "institution"

    created_count = 0
    skipped_count = 0

    for prompt_data in prompts_to_seed:
        # Check if already exists within the system institution
        existing = (
            db.query(Prompt)
            .filter(
                Prompt.name == prompt_data["name"],
                Prompt.institution_id == system_institution_id,
            )
            .first()
        )
        if existing:
            print(f"⏭️  Prompt '{prompt_data['name']}' already exists, skipping...")
            skipped_count += 1
            continue

        # Create prompt (without Qdrant indexing for now)
        # EXAMCRAFT-324: Standard-Seeds sind für alle Nutzer der Institution (bzw. systemweit) lesbar. Ohne Angabe wären sie
        # "private" und im Wizard nicht auswählbar. Systemweit ("system") nur auf
        # der als System markierten Institution, sonst innerhalb der Institution.
        prompt = Prompt(
            **prompt_data,
            institution_id=system_institution_id,
            visibility=seed_visibility,
        )
        db.add(prompt)
        db.flush()

        print(f"✅ Created prompt: {prompt.name} (v{prompt.version})")
        created_count += 1

    db.commit()
    db.close()

    print(
        f"\n🎉 Seed completed: {created_count} prompts created, {skipped_count} skipped"
    )


if __name__ == "__main__":
    seed_prompts()
