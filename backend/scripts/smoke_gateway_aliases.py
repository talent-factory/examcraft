"""Manueller Smoke-Test: Structured Output pro Gateway-Alias (EXAMCRAFT-259).

Der Gateway-Smoke-Test ruft die Aliase ohne erzwungenes ``tool_choice`` auf;
der HTTP-400 der Claude-5.5-Modelle (EXAMCRAFT-258) blieb deshalb unentdeckt.
Dieses Skript ruft jeden Chat-Alias aus ``REQUIRED_ALIASES`` mit
``make_pydantic_model`` und ``llm_gateway.structured_output`` (PromptedOutput)
auf und prüft Erfolg sowie gültiges JSON.

Grenzen: typisierte Generierung, Review-Assist, Review-Check und die Portfolio-Aliase
nutzen genau diesen Pfad. ``examcraft/grading`` läuft in der App über den
OpenAI-Client mit manuellem JSON-Parsing, ``examcraft/chat`` und
``examcraft/wizard`` mit ``str``-Ausgabe (Ops-Chat zusätzlich mit Tools). Für
diese drei belegt ein grüner Lauf nur, dass das Modell hinter dem Alias
PromptedOutput beherrscht, nicht den App-Pfad selbst.

Nur manuell gegen das Gateway (Key nötig), nicht in der CI. Der Prompt ist
harmlos und enthält keine Nutzerdaten.

Aufruf (aus dem Repo-Root, ``LLM_GATEWAY_URL`` und ``LLM_GATEWAY_API_KEY``
gesetzt)::

    just smoke-aliases
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pydantic import BaseModel  # noqa: E402
from pydantic_ai import Agent  # noqa: E402

from services import llm_gateway  # noqa: E402

# Embeddings sind kein Chat-Modell und kennen keinen Output-Modus.
NON_CHAT_ALIASES = frozenset({llm_gateway.ALIAS_EMBEDDING})

PROMPT = "Nenne die Hauptstadt der Schweiz und eine Zahl zwischen 1 und 10."


class SmokeAnswer(BaseModel):
    capital: str
    number: int


async def check_alias(alias: str) -> str | None:
    """Gibt ``None`` bei Erfolg zurück, sonst die Fehlerbeschreibung."""
    try:
        agent = Agent(
            llm_gateway.make_pydantic_model(alias),
            output_type=llm_gateway.structured_output(SmokeAnswer),
        )
        result = await agent.run(PROMPT)
        answer = SmokeAnswer.model_validate(result.output)
    except Exception as exc:  # noqa: BLE001 - jede Ablehnung ist ein Befund
        return f"{type(exc).__name__}: {exc}"
    if not answer.capital.strip():
        return "leere Antwort im Feld 'capital'"
    return None


async def main() -> int:
    if not llm_gateway.gateway_enabled() or not llm_gateway.gateway_api_key():
        print("LLM_GATEWAY_URL und LLM_GATEWAY_API_KEY müssen gesetzt sein.")
        return 2
    aliases = [a for a in llm_gateway.REQUIRED_ALIASES if a not in NON_CHAT_ALIASES]
    failures = 0
    for alias in aliases:
        error = await check_alias(alias)
        if error is None:
            print(f"OK    {alias}")
        else:
            failures += 1
            print(f"FEHLER {alias}: {error}")
    print(f"{len(aliases) - failures}/{len(aliases)} Aliase bestanden")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
