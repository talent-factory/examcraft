"""Fragencheck (EXAMCRAFT-227): regelbasierte Prüfung einer Fragenversion.

Reine Funktionen ohne DB, ohne LLM. Der Check liefert *Hinweise*, keine Note
und kein Gütesiegel; er warnt und sperrt nie. Ein leeres Ergebnis heisst
«Keine Auffälligkeiten gefunden», nie «in Ordnung» oder «geprüft».

Regeln (Entscheid EXAMCRAFT-224):

* alle Typen: Fragetext und Musterlösung nicht leer
* ``single_choice``: mindestens 2 verschiedene Optionen, genau eine richtige,
  die unter den Optionen vorkommt
* ``multiple_choice``: mindestens 2 Optionen, mindestens eine richtige, alle
  unter den Optionen
* ``true_false``: Antwort genau wahr/falsch
* ``open_ended``: Bewertungskriterien vorhanden, Punktsumme der Kriterien
  gegen den Punktevorschlag aus ``point_utils``

Token-Normalisierung, Buchstaben-Präfixe und Trennzeichen bei Mehrfachauswahl
folgen dem ``DeterministicGrader``, damit der Check nur markiert, was auch die
Bewertung als falsch behandelt. Das JSON-Array bei ``multiple_choice`` liest der
Check selbst; bei ``single_choice`` wird die Antwort nie als JSON gelesen.

Bekannte Grenze der Punktsumme: Das feste Muster «N Punkt/Punkte» summiert alle
Treffer. Eine zusätzliche Total-Zeile oder abgestufte Skalen («6 Punkte
vollständig / 3 Punkte teilweise») zählen mit und können ein falsches
``points_mismatch`` auslösen; das ist Folge des entschiedenen Musters.

Weitere Regeln sind bewusst nicht Teil dieses Moduls.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any, Literal

from services.grading.deterministic_grader import DeterministicGrader
from services.point_utils import POINT_SUGGESTIONS
from utils.question_options import normalize_options

Severity = Literal["hint", "warning"]

SEVERITY_HINT: Severity = "hint"
SEVERITY_WARNING: Severity = "warning"

# Feste Rule-IDs für die Übersetzung im Client; ``reason`` ist der deutsche Fallback.
RULE_QUESTION_TEXT_EMPTY = "question_text_empty"
RULE_ANSWER_EMPTY = "answer_empty"
RULE_OPTIONS_TOO_FEW = "options_too_few"
RULE_OPTIONS_DUPLICATE = "options_duplicate"
RULE_CORRECT_COUNT = "correct_count"
RULE_CORRECT_NOT_IN_OPTIONS = "correct_not_in_options"
RULE_OPTIONS_UNREADABLE = "options_unreadable"
RULE_ANSWER_UNREADABLE = "answer_unreadable"
RULE_TRUE_FALSE_ANSWER = "true_false_answer"
RULE_CRITERIA_MISSING = "criteria_missing"
RULE_POINTS_UNREADABLE = "points_unreadable"
RULE_POINTS_MISMATCH = "points_mismatch"

# «N Punkt» / «N Punkte», auch mit Dezimalstelle («0.5 Punkte», «1,5 Punkte»).
_POINTS_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*Punkte?\b", re.IGNORECASE)


@dataclass(frozen=True)
class Hint:
    """Eine einzelne Auffälligkeit: Feld, Schweregrad, kurze Begründung."""

    field: str
    severity: Severity
    rule: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        return {
            "field": self.field,
            "severity": self.severity,
            "rule": self.rule,
            "reason": self.reason,
        }


def _blank(value: Any) -> bool:
    return value is None or not str(value).strip()


def _norm(text: str) -> str:
    """Optionstext wie Grader und Export normalisieren (klein, ohne Buchstaben-Präfix)."""
    norm = DeterministicGrader._normalise(text)
    stripped = DeterministicGrader._strip_letter_prefix(norm)
    return stripped or norm


def _parse_answers(question_type: str, correct_answer: str | None) -> set[str] | None:
    """Richtige Antworten als normalisierte Token.

    Nur ``multiple_choice`` speichert ein JSON-Array; der Grader liest dort auch
    Altwerte ohne JSON (``"A, C"``) und trennt an ``,`` und ``;``. Bei allen
    anderen Typen ist die Antwort ein Einzelwert, der nie als JSON gelesen wird
    (``"[1, 2, 3]"`` ist dort ein normaler Optionstext).

    ``None`` heisst: sieht bei ``multiple_choice`` wie JSON aus, ist aber nicht
    als JSON-Liste lesbar.
    """
    text = (correct_answer or "").strip()
    if not text:
        return set()
    if question_type != "multiple_choice":
        return {_norm(text)}
    if text.startswith(("[", "{")):
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            return None
        if not isinstance(parsed, list):
            return None
        return {_norm(str(item)) for item in parsed if str(item).strip()}
    return DeterministicGrader._parse_answer_set(text)


def _answer_in_options(answer: str, option_tokens: set[str], count: int) -> bool:
    """Antwort ist ein Buchstabe (a, b, ...) im Bereich oder ein Optionstext."""
    if len(answer) == 1 and answer.isalpha():
        if 0 <= ord(answer) - ord("a") < count:
            return True
    return answer in option_tokens


def _check_choice(
    question_type: str,
    options: list[str] | None,
    correct_answer: str | None,
    *,
    options_unreadable: bool = False,
) -> list[Hint]:
    hints: list[Hint] = []
    opts = [o for o in (options or []) if not _blank(o)]

    if options_unreadable:
        # Optionen vorhanden, aber nicht lesbar: nicht als «zu wenige» melden.
        hints.append(
            Hint(
                "options",
                SEVERITY_HINT,
                RULE_OPTIONS_UNREADABLE,
                "Antwortoptionen nicht lesbar.",
            )
        )
    elif len(opts) < 2:
        hints.append(
            Hint(
                "options",
                SEVERITY_WARNING,
                RULE_OPTIONS_TOO_FEW,
                "Es sind weniger als zwei Antwortoptionen vorhanden.",
            )
        )
    elif question_type == "single_choice" and len({_norm(o) for o in opts}) < 2:
        hints.append(
            Hint(
                "options",
                SEVERITY_WARNING,
                RULE_OPTIONS_DUPLICATE,
                "Es gibt keine zwei verschiedenen Antwortoptionen.",
            )
        )

    answers = _parse_answers(question_type, correct_answer)
    if answers is None:
        hints.append(
            Hint(
                "correct_answer",
                SEVERITY_HINT,
                RULE_ANSWER_UNREADABLE,
                "Richtige Antworten nicht lesbar.",
            )
        )
        return hints
    if question_type == "single_choice" and len(answers) != 1:
        hints.append(
            Hint(
                "correct_answer",
                SEVERITY_WARNING,
                RULE_CORRECT_COUNT,
                "Bei Einfachauswahl muss genau eine Antwort als richtig markiert sein.",
            )
        )
    elif question_type == "multiple_choice" and not answers:
        hints.append(
            Hint(
                "correct_answer",
                SEVERITY_WARNING,
                RULE_CORRECT_COUNT,
                "Bei Mehrfachauswahl muss mindestens eine Antwort als richtig markiert sein.",
            )
        )

    option_tokens = {_norm(o) for o in opts}
    if (
        answers
        and opts
        and not all(_answer_in_options(a, option_tokens, len(opts)) for a in answers)
    ):
        hints.append(
            Hint(
                "correct_answer",
                SEVERITY_WARNING,
                RULE_CORRECT_NOT_IN_OPTIONS,
                "Mindestens eine richtige Antwort kommt unter den Optionen nicht vor.",
            )
        )
    return hints


def _check_true_false(correct_answer: str | None) -> list[Hint]:
    if DeterministicGrader._to_bool(correct_answer) is not None:
        return []
    return [
        Hint(
            "correct_answer",
            SEVERITY_WARNING,
            RULE_TRUE_FALSE_ANSWER,
            "Die Antwort ist weder «wahr» noch «falsch».",
        )
    ]


def parse_criteria_points(explanation: str | None) -> float | None:
    """Summe aller «N Punkt(e)»-Angaben; ``None`` wenn keine lesbar ist."""
    matches = _POINTS_RE.findall(explanation or "")
    if not matches:
        return None
    return sum(float(m.replace(",", ".")) for m in matches)


def _format_points(value: float) -> str:
    return str(int(value)) if value == int(value) else str(value)


def _check_open_ended(explanation: str | None, difficulty: str | None) -> list[Hint]:
    if _blank(explanation):
        return [
            Hint(
                "explanation",
                SEVERITY_WARNING,
                RULE_CRITERIA_MISSING,
                "Es sind keine Bewertungskriterien vorhanden.",
            )
        ]
    total = parse_criteria_points(explanation)
    if total is None:
        # Keine Schätzung: ohne lesbare Punkte gibt es nichts zu vergleichen.
        return [
            Hint(
                "explanation",
                SEVERITY_HINT,
                RULE_POINTS_UNREADABLE,
                "Punkte der Kriterien nicht lesbar.",
            )
        ]
    suggested = POINT_SUGGESTIONS.get(("open_ended", difficulty or ""))
    if suggested is None:
        # Unbekannte Schwierigkeit: kein Referenzwert, daher kein Vergleich.
        return []
    if not math.isclose(total, float(suggested), abs_tol=1e-6):
        return [
            Hint(
                "explanation",
                SEVERITY_WARNING,
                RULE_POINTS_MISMATCH,
                f"Die Kriterien ergeben {_format_points(total)} Punkte, "
                f"der Punktevorschlag liegt bei {_format_points(float(suggested))}.",
            )
        ]
    return []


def check_question(
    *,
    question_type: str | None,
    question_text: str | None,
    options: Any,
    correct_answer: str | None,
    explanation: str | None,
    difficulty: str | None,
) -> list[Hint]:
    """Regelbasierter Fragencheck; leere Liste = keine Auffälligkeiten gefunden."""
    hints: list[Hint] = []
    if _blank(question_text):
        hints.append(
            Hint(
                "question_text",
                SEVERITY_WARNING,
                RULE_QUESTION_TEXT_EMPTY,
                "Der Fragetext ist leer.",
            )
        )
    if _blank(correct_answer):
        hints.append(
            Hint(
                "correct_answer",
                SEVERITY_WARNING,
                RULE_ANSWER_EMPTY,
                "Die Musterlösung ist leer.",
            )
        )

    answer_present = not _blank(correct_answer)
    if question_type in ("single_choice", "multiple_choice"):
        normalized = normalize_options(options)
        choice_hints = _check_choice(
            question_type,
            normalized,
            correct_answer,
            options_unreadable=normalized is None and bool(options),
        )
        # «Musterlösung leer» deckt die fehlende Antwort bereits ab.
        hints.extend(
            h for h in choice_hints if answer_present or h.rule != RULE_CORRECT_COUNT
        )
    elif question_type == "true_false" and answer_present:
        hints.extend(_check_true_false(correct_answer))
    elif question_type == "open_ended":
        hints.extend(_check_open_ended(explanation, difficulty))
    return hints
