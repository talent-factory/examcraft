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
  (ohne Abzüge) gegen die im Fragetext genannte Gesamtpunktzahl; nennt der
  Fragetext keine, gegen den Richtwert aus ``point_utils``

Token-Normalisierung, Buchstaben-Präfixe und Trennzeichen bei Mehrfachauswahl
folgen dem ``DeterministicGrader``, damit der Check nur markiert, was auch die
Bewertung als falsch behandelt. Das JSON-Array bei ``multiple_choice`` liest der
Check selbst; bei ``single_choice`` wird die Antwort nie als JSON gelesen.

Bekannte Grenze der Punktsumme: Das feste Muster «N Punkt/Punkte» summiert alle
Treffer. Abgestufte Skalen («6 Punkte vollständig / 3 Punkte teilweise») zählen
mit und können ein falsches ``points_mismatch`` auslösen; das ist Folge des
entschiedenen Musters. Abschnitte «Gesamt/insgesamt/Total + Punkte» werden bei
den Kriterien übersprungen (steht nur ein Total da, gilt es als Summe). Als Abzug
gilt nur ein vorangestelltes Minus («-1 Punkt»); Formulierungen wie «Abzug von
1 Punkt» zählen mit.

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

# «N Punkt», «N Punkte», «N Punkten», «N P.», «N Pkt.», auch mit Dezimalstelle
# («0.5 Punkte», «1,5 Punkte»). Die Kurzform «P» gilt nur gross. Ein Minus davor
# (Gruppe «sign») markiert einen Abzug («-1 Punkt», «-1 bis -3 Punkte»); steht
# das Minus direkt hinter einer Ziffer, ist es ein Bereich («1-3 Punkte») und
# keine Vorzeichen.
_POINTS_RE = re.compile(
    r"(?<![\d.,])(?P<sign>[\-\u2013\u2212]?)(?P<num>\d+(?:[.,]\d+)?)(?:\*{1,2})?[^\S\n]*"
    r"(?:Punkte?n?\b|Pkt\b\.?|(?-i:P)(?![\w-])\.?)",
    re.IGNORECASE,
)

# Gesamtpunktzahl im Fragetext (siehe ``parse_explicit_total``): Stichwort, danach
# höchstens Trennzeichen («:», «=», «(», «**»), dann direkt die Punkteangabe.
_TOTAL_KEYWORD_RE = re.compile(
    r"\b(?:gesamtpunktzahl|gesamtpunkte|gesamt|insgesamt|total)\b(?:[\s:=(\[*]|[\u2013\u2014]\s)*",
    re.IGNORECASE,
)
_FENCE_RE = re.compile(r"^(`{3,}|~{3,})(.*)$")
_HEADING_RE = re.compile(r"^(#{1,6})\s")
# Teilaufgabe mit Buchstaben-Marke («a) …», «- b) …»): ein «insgesamt N Punkte»
# darin ist eine Teilsumme, kein Total der ganzen Aufgabe. Ziffern-Marken («1. …»)
# und Abkürzungen («z. B.») zählen nicht, sonst fielen nummerierte Kriterienlisten
# mit Total-Zeile und Sätze wie «d. h. insgesamt 10 Punkte» heraus.
_ITEM_RE = re.compile(r"^[\s\-*\u2022>]*[a-z]\)\s", re.IGNORECASE)
_PER_ITEM_RE = re.compile(r"\b(?:je|pro)\b", re.IGNORECASE)
_SCORING_HEADING_RE = re.compile(r"bewertung|punkteverteilung", re.IGNORECASE)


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


def _unsigned_points(text: str) -> list[float]:
    """Alle Punkteangaben ohne Abzüge (Minus davor)."""
    return [
        float(m.group("num").replace(",", "."))
        for m in _POINTS_RE.finditer(text)
        if not m.group("sign")
    ]


def _keyword_total(line: str) -> float | None:
    """Punkteangabe direkt hinter einem Gesamt-Stichwort der Zeile."""
    for keyword in _TOTAL_KEYWORD_RE.finditer(line):
        match = _POINTS_RE.match(line, keyword.end())
        if match and not match.group("sign"):
            return float(match.group("num").replace(",", "."))
    return None


def parse_explicit_total(question_text: str | None) -> float | None:
    """Im Fragetext ausdrücklich genannte Gesamtpunktzahl, sonst ``None``.

    Reihenfolge: (1) Zeile mit «Gesamt», «insgesamt» oder «Total», gefolgt von
    der Punkteangabe (nennen mehrere Zeilen verschiedene Werte, gilt keine); (2) die Überschrift der Ebene 1, sofern genau eine davon
    Punkte nennt; (3) Überschrift mit «Bewertung» oder «Punkteverteilung».
    Überschriften von Teilaufgaben, Zeilen mit Buchstaben-Marke («a) …») und
    Inhalte von Codeblöcken zählen nicht; ein einzelnes Total in einer Überschrift
    ab Ebene 2 gilt nur, wenn es keine H1 gibt.
    """
    keyword_totals: list[float] = []
    subheading_totals: list[float] = []
    has_h1 = False
    titles: list[float] = []
    scoring_total: float | None = None
    fence: str | None = None
    for line in (question_text or "").splitlines():
        stripped = line.strip()
        fence_match = _FENCE_RE.match(stripped)
        # Bei Backtick-Fences darf der Info-String keinen Backtick enthalten;
        # sonst ist es Inline-Code am Zeilenanfang («```a``` und dann»).
        if fence_match and not (
            fence_match.group(1)[0] == "`" and "`" in fence_match.group(2)
        ):
            marker = fence_match.group(1)
            if fence is None:
                fence = marker
            elif (
                marker[0] == fence[0]
                and len(marker) >= len(fence)
                and not fence_match.group(2).strip()
            ):
                fence = None
            continue
        if fence is not None:
            continue
        heading = _HEADING_RE.match(stripped)
        subheading = heading is not None and len(heading.group(1)) > 1
        has_h1 = has_h1 or (heading is not None and not subheading)
        if not _ITEM_RE.match(stripped):
            line_total = _keyword_total(stripped)
            if line_total is not None:
                (subheading_totals if subheading else keyword_totals).append(line_total)
        if not heading:
            continue
        found = _unsigned_points(stripped)
        if not found:
            continue
        if len(heading.group(1)) == 1:
            if not _PER_ITEM_RE.search(stripped) and not _ITEM_RE.match(
                stripped.lstrip("# ")
            ):
                titles.append(found[0])
        elif _SCORING_HEADING_RE.search(stripped) and scoring_total is None:
            scoring_total = found[0]
    # Mehrere verschiedene Totals sind Teilsummen von Abschnitten, kein Gesamttotal.
    keyword_total = keyword_totals[0] if len(set(keyword_totals)) == 1 else None
    # Ein einzelnes Total in einer Unterüberschrift gilt nur ohne H1 und ohne
    # weitere solche Überschrift; sonst sind es Teilsummen von Teilaufgaben.
    if keyword_total is None and len(subheading_totals) == 1 and not has_h1:
        keyword_total = subheading_totals[0]
    title_total = titles[0] if len(titles) == 1 else None
    for total in (keyword_total, title_total, scoring_total):
        if total is not None:
            return total
    return None


def _without_total_sections(line: str) -> str:
    """Zeile ohne «Stichwort + Punkteangabe»-Abschnitte (``Gesamt: 5 Punkte``).

    Eine Zeile mit Teilaufgaben-Marke («a) insgesamt 4 Punkte») bleibt unverändert,
    wenn der Total-Abschnitt ihre einzige Punkteangabe ist: dann ist er die
    Teilsumme dieses Kriteriums und zählt mit.
    """
    out, pos = [], 0
    for keyword in _TOTAL_KEYWORD_RE.finditer(line):
        match = _POINTS_RE.match(line, keyword.end())
        if match:
            out.append(line[pos : keyword.start()])
            pos = match.end()
    out.append(line[pos:])
    cut = "".join(out)
    if _ITEM_RE.match(line) and not _unsigned_points(cut):
        return line
    return cut


def parse_criteria_points(explanation: str | None) -> float | None:
    """Summe aller «N Punkt(e)»-Angaben ohne Abzüge; ``None`` wenn keine lesbar ist."""
    # Ein Total-Abschnitt («Gesamt 5 Punkte») fasst die Kriterien zusammen und
    # würde sie sonst doppelt zählen; nur dieser Abschnitt entfällt, nicht die Zeile.
    lines = [_without_total_sections(line) for line in (explanation or "").splitlines()]
    points = _unsigned_points("\n".join(lines))
    if points:
        return sum(points)
    # Steht im Text nur ein Total («Insgesamt 6 Punkte»), ist es die einzige
    # lesbare Angabe und dient als Summe.
    totals = {
        t for line in (explanation or "").splitlines() if (t := _keyword_total(line))
    }
    return totals.pop() if len(totals) == 1 else None


def _format_points(value: float, *, dative: bool = False) -> str:
    """«1 Punkt», «5 Punkte», im Dativ «5 Punkten»."""
    number = str(int(value)) if value == int(value) else str(value)
    if value == 1:
        return f"{number} Punkt"
    return f"{number} Punkten" if dative else f"{number} Punkte"


def _check_open_ended(
    explanation: str | None,
    difficulty: str | None,
    question_text: str | None = None,
) -> list[Hint]:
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
    explicit_total = parse_explicit_total(question_text)
    if explicit_total is not None:
        # Der Fragetext nennt die Gesamtpunktzahl: sie ist massgebend, der
        # Richtwert nach Schwierigkeit gilt dann nicht.
        if math.isclose(total, explicit_total, abs_tol=1e-6):
            return []
        return [
            Hint(
                "explanation",
                SEVERITY_WARNING,
                RULE_POINTS_MISMATCH,
                f"Der Fragetext nennt {_format_points(explicit_total)}, "
                f"die Bewertungskriterien ergeben aber {_format_points(total)}.",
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
                f"Die Bewertungskriterien ergeben {_format_points(total)}. "
                "Der Richtwert für diese Schwierigkeit liegt bei "
                f"{_format_points(float(suggested), dative=True)}; "
                "der Fragetext nennt keine Gesamtpunktzahl.",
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
        hints.extend(_check_open_ended(explanation, difficulty, question_text))
    return hints
