# core/backend/services/gateway_generator.py
"""Fragengenerierung über den LLM-Gateway mit typisiertem Output (TF-439/440).

Ersetzt das brüchige Regex-/JSON-Parsing des früheren
``claude_service._parse_claude_response`` durch PydanticAI ``output_type``.
TF-440: der Legacy-httpx-Pfad in ``ClaudeService`` wurde entfernt — dieses
Modul ist jetzt der einzige Fragengenerierungs-Pfad.
"""

from __future__ import annotations

import logging
from typing import List, NoReturn, Optional

from pydantic import BaseModel, Field, field_validator
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelHTTPError

from services import llm_gateway
from services.claude_service import ModelUnavailableError
from services.structured_text import structured_to_markdown

logger = logging.getLogger(__name__)


class GeneratedQuestion(BaseModel):
    """Eine generierte Prüfungsfrage (entspricht dem bisherigen JSON-Shape).

    TF-594: PydanticAI gibt dem Modell dieses Schema vor (PromptedOutput, JSON im Prompt)
    (``model_dump()`` verwirft unbekannte Felder ohne Warnung — verifiziert,
    kein ``model_extra``). War das Schema enger als ein Custom-Prompt-Output
    (z. B. ``sample_answer``/``evaluation_criteria`` bei open_ended,
    ``correct_answers`` bei multiple_choice, ``bloom_level``/
    ``competency_code``/``ln_level`` bei TF-400-Kompetenzrahmen), gingen
    diese Felder beim getypten Gateway-Call still verloren — obwohl
    ``rag_service._convert_to_rag_question`` sie längst korrekt ausliest.
    Der frühere Legacy-Pfad (``claude_service._parse_claude_response``,
    reines ``json.loads`` ohne Schema — inzwischen entfernt, TF-440) kannte
    dieses Problem nicht, weil er jedes Feld unverändert durchreichte. Alle
    Zusatzfelder sind rein additiv/optional. Ausnahme: ``explanation`` läuft
    wie ``sample_answer``/``evaluation_criteria`` bei allen Fragetypen durch
    ``_flatten_structured_text`` (siehe dort).
    """

    id: str
    type: str
    question: str
    question_text: Optional[str] = None
    options: Optional[List[str]] = None
    correct_answer: Optional[str] = None
    correct_answers: Optional[List[str]] = None
    explanation: Optional[str] = None
    difficulty: Optional[str] = None
    topic: Optional[str] = None
    sample_answer: Optional[str] = None
    evaluation_criteria: Optional[str] = None
    bloom_level: Optional[int] = None
    competency_code: Optional[str] = None
    ln_level: Optional[int] = None

    @field_validator(
        "sample_answer", "evaluation_criteria", "explanation", mode="before"
    )
    @classmethod
    def _flatten_structured_text(cls, value):
        """Render structured model answers/rubrics as Markdown.

        For structured model answers or scoring rubrics the model sometimes
        returns an object instead of text. ``mode="before"`` matters: a dict
        would fail ``Optional[str]`` validation, failing the whole typed run
        and dropping it to the raw-Markdown fallback in ``claude_service``. A
        JSON string of such an object would otherwise show up raw in the
        review view. Other values (prose, unrelated JSON) pass unchanged, so
        single_choice/true_false explanations are not affected in practice.
        """
        return structured_to_markdown(value)


class GeneratedQuestions(BaseModel):
    questions: List[GeneratedQuestion] = Field(default_factory=list)


def _build_agent(output_type):
    """Agent gegen den Gateway-Generierungs-Alias bauen.

    TF-593: nutzt ``gateway_generation_timeout()`` (120 s) statt des
    generischen 30-s-``gateway_timeout()`` — lange Custom-Prompts (z. B.
    Freitextfragen mit Musterlösung + Bewertungsraster + Kompetenz-
    Zuordnung) brauchen regelmässig mehr als 30 s und liefen sonst in
    Timeout → interner Retry → Celery-Task-Retry, sichtbar als
    minutenlanges Hängen bei "Context geladen" im Fortschrittsbalken.
    """
    model = llm_gateway.make_pydantic_model(
        llm_gateway.ALIAS_GENERATION, timeout=llm_gateway.gateway_generation_timeout()
    )
    if output_type is not str:
        output_type = llm_gateway.structured_output(output_type)
    return Agent(model, output_type=output_type)


def _reraise_classified(exc: ModelHTTPError) -> NoReturn:
    """TF-438: 4xx (ausser 429) ⇒ permanent; sonst transient durchreichen."""
    if llm_gateway.is_permanent_status(exc.status_code):
        raise ModelUnavailableError(
            f"Gateway-Modell '{llm_gateway.ALIAS_GENERATION}' lieferte "
            f"{exc.status_code}: {exc}"
        ) from exc
    raise exc


async def generate_questions_via_gateway(prompt: str) -> list[dict]:
    """Typisierte Generierung; Rückgabe als Liste von Dicts (wie Legacy)."""
    agent = _build_agent(GeneratedQuestions)
    try:
        result = await agent.run(prompt)
    except ModelHTTPError as exc:
        _reraise_classified(exc)
    return [q.model_dump() for q in result.output.questions]


async def generate_raw_via_gateway(prompt: str) -> str:
    """Plaintext-Lauf für Custom-Prompts (Markdown-Fallback bleibt erhalten)."""
    agent = _build_agent(str)
    try:
        result = await agent.run(prompt)
    except ModelHTTPError as exc:
        _reraise_classified(exc)
    return result.output
