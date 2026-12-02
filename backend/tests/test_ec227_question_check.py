"""EXAMCRAFT-227: regelbasierter Fragencheck (Service und Endpunkt).

Echte DB und echte Rechteprüfung für den Endpunkt; die Regeln selbst sind
reine Funktionen. Fixtures in ``conftest.py``, Helfer in
``review_workflow_support.py``.
"""

import json

import pytest

from models.auth import AuditLog
from services.question_check_service import (
    check_question,
    parse_criteria_points,
    parse_explicit_total,
)
from tests.review_workflow_support import (
    BASE,
    REVIEW,
    login,
    make_institution,
    make_question,
    make_user,
)


def _check(**kw):
    base = {
        "question_type": "open_ended",
        "question_text": "Erkläre den Heap-Speicher.",
        "options": None,
        "correct_answer": "Dynamisch verwalteter Speicher.",
        "explanation": "Definition: 3 Punkte\nBeispiel: 3 Punkte",
        "difficulty": "medium",
    }
    base.update(kw)
    return check_question(**base)


def _rules(hints):
    return {h.rule for h in hints}


def test_clean_open_ended_has_no_hints():
    assert _check() == []


@pytest.mark.parametrize(
    "qtype", ["open_ended", "single_choice", "multiple_choice", "true_false"]
)
def test_empty_text_and_answer_for_all_types(qtype):
    hints = _check(
        question_type=qtype,
        question_text="  ",
        correct_answer="",
        options=["Heap", "Stack"],
    )
    assert {"question_text_empty", "answer_empty"} <= _rules(hints)


def test_open_ended_without_criteria():
    hints = _check(explanation="")
    assert _rules(hints) == {"criteria_missing"}


def test_points_mismatch_is_warning_with_suggestion():
    hints = _check(explanation="Nur ein Kriterium: 2 Punkte")
    assert [h.rule for h in hints] == ["points_mismatch"]
    assert hints[0].severity == "warning"
    assert "bei 6 Punkten" in hints[0].reason


def test_points_unreadable_is_hint_not_estimate():
    hints = _check(explanation="Kriterien ohne Zahlen")
    assert [(h.rule, h.severity) for h in hints] == [("points_unreadable", "hint")]


@pytest.mark.parametrize(
    "text,expected",
    [("1 Punkt", 1.0), ("2 Punkte und 1 Punkt", 3.0), ("1,5 Punkte", 1.5), ("x", None)],
)
def test_parse_criteria_points(text, expected):
    assert parse_criteria_points(text) == expected


def test_single_choice_valid():
    assert (
        _check(
            question_type="single_choice",
            options=["Heap", "Stack"],
            correct_answer="Heap",
            explanation=None,
        )
        == []
    )


def test_single_choice_letter_answer_in_range_is_valid():
    assert (
        _check(
            question_type="single_choice",
            options=["Heap", "Stack"],
            correct_answer="B",
        )
        == []
    )


def test_single_choice_too_few_and_duplicate_options():
    few = _check(question_type="single_choice", options=["Heap"], correct_answer="Heap")
    assert "options_too_few" in _rules(few)
    dup = _check(
        question_type="single_choice",
        options=["Heap", "heap"],
        correct_answer="Heap",
    )
    assert "options_duplicate" in _rules(dup)


def test_single_choice_answer_not_among_options():
    hints = _check(
        question_type="single_choice", options=["Heap", "Stack"], correct_answer="Queue"
    )
    assert _rules(hints) == {"correct_not_in_options"}


def test_single_choice_with_several_answers_is_not_among_options():
    # Einfachauswahl speichert genau einen Wert; eine Liste ist keine Option.
    hints = _check(
        question_type="single_choice",
        options=["Heap", "Stack"],
        correct_answer=json.dumps(["Heap", "Stack"]),
    )
    assert _rules(hints) == {"correct_not_in_options"}


def test_multiple_choice_rules():
    ok = _check(
        question_type="multiple_choice",
        options=["Heap", "Stack", "Queue"],
        correct_answer='["A","C"]',
    )
    assert ok == []
    outside = _check(
        question_type="multiple_choice",
        options=["Heap", "Stack"],
        correct_answer='["A","E"]',
    )
    assert "correct_not_in_options" in _rules(outside)
    none_correct = _check(
        question_type="multiple_choice", options=["Heap", "Stack"], correct_answer=""
    )
    assert _rules(none_correct) == {"answer_empty"}


def test_true_false():
    assert _check(question_type="true_false", correct_answer="wahr") == []
    assert _check(question_type="true_false", correct_answer="Falsch") == []
    hints = _check(question_type="true_false", correct_answer="vielleicht")
    assert _rules(hints) == {"true_false_answer"}


def test_legacy_dict_options_are_normalized():
    assert (
        _check(
            question_type="single_choice",
            options={"A": "Heap", "B": "Stack"},
            correct_answer="Heap",
        )
        == []
    )


# --- Endpunkt ---------------------------------------------------------------


def _world(wf_db, perms):
    inst = make_institution(wf_db)
    user = make_user(wf_db, inst.id, perms)
    q = make_question(wf_db, inst.id, user.id)
    wf_db.commit()
    return inst, user, q


def test_endpoint_returns_hints_and_audits_metadata_only(wf_db, wf_client):
    _, user, q = _world(wf_db, [REVIEW])
    login(wf_client, user)
    resp = wf_client.post(f"{BASE}/{q.id}/check")
    assert resp.status_code == 200, resp.text
    hints = resp.json()["hints"]
    assert {h["field"] for h in hints} >= {"correct_answer"}
    assert all(set(h) == {"field", "severity", "rule", "reason"} for h in hints)

    entry = (
        wf_db.query(AuditLog)
        .filter(AuditLog.action == "ai_check_run", AuditLog.resource_id == str(q.id))
        .one()
    )
    data = json.loads(entry.additional_data)
    assert data == {
        "stage": "rules",
        "hint_count": len(hints),
        "warning_count": sum(1 for h in hints if h["severity"] == "warning"),
    }
    assert "Heap" not in entry.additional_data


def test_endpoint_does_not_change_question_status(wf_db, wf_client):
    _, user, q = _world(wf_db, [REVIEW])
    login(wf_client, user)
    assert wf_client.post(f"{BASE}/{q.id}/check").status_code == 200
    wf_db.refresh(q)
    assert q.review_status == "pending"


def test_endpoint_requires_review_permission(wf_db, wf_client):
    inst = make_institution(wf_db)
    owner = make_user(wf_db, inst.id, [REVIEW])
    outsider = make_user(wf_db, inst.id, ["edit_questions"])
    q = make_question(wf_db, inst.id, owner.id)
    wf_db.commit()
    login(wf_client, outsider)
    assert wf_client.post(f"{BASE}/{q.id}/check").status_code == 403


def test_endpoint_is_tenant_scoped(wf_db, wf_client):
    inst_a = make_institution(wf_db)
    inst_b = make_institution(wf_db)
    owner = make_user(wf_db, inst_a.id, [REVIEW])
    other = make_user(wf_db, inst_b.id, [REVIEW])
    q = make_question(wf_db, inst_a.id, owner.id)
    wf_db.commit()
    login(wf_client, other)
    assert wf_client.post(f"{BASE}/{q.id}/check").status_code == 404


# --- Review-Nacharbeit: unlesbare Daten, Randfälle -------------------------


def test_unreadable_options_are_not_reported_as_too_few():
    hints = _check(
        question_type="single_choice",
        options={"opt1": "Heap", "opt2": "Stack"},
        correct_answer="Heap",
    )
    assert _rules(hints) == {"options_unreadable"}
    assert hints[0].severity == "hint"


def test_missing_options_still_count_as_too_few():
    for options in (None, []):
        hints = _check(
            question_type="single_choice", options=options, correct_answer="Heap"
        )
        assert "options_too_few" in _rules(hints)
        assert "options_unreadable" not in _rules(hints)


def test_broken_json_answer_is_unreadable_not_guessed():
    hints = _check(
        question_type="multiple_choice",
        options=["Heap", "Stack"],
        correct_answer='["A", "B"',
    )
    assert _rules(hints) == {"answer_unreadable"}


def test_empty_json_array_has_no_correct_answer():
    hints = _check(
        question_type="multiple_choice",
        options=["Heap", "Stack"],
        correct_answer="[]",
    )
    assert "correct_count" in _rules(hints)


def test_single_choice_prefixed_options_match_plain_answer():
    assert (
        _check(
            question_type="single_choice",
            options=["A) Heap", "B) Stack"],
            correct_answer="Heap",
        )
        == []
    )


def test_single_choice_answer_is_never_read_as_json():
    # JSON-artiger Optionstext ist eine ganz normale Antwort ...
    assert (
        _check(
            question_type="single_choice",
            options=["[1, 2, 3]", "[3, 2, 1]"],
            correct_answer="[1, 2, 3]",
        )
        == []
    )
    # ... und ein Array bei Einfachauswahl bewertet der Grader als falsch.
    hints = _check(
        question_type="single_choice",
        options=["Heap", "Stack"],
        correct_answer='["Heap"]',
    )
    assert _rules(hints) == {"correct_not_in_options"}


def test_single_choice_letter_out_of_range():
    hints = _check(
        question_type="single_choice", options=["Heap", "Stack"], correct_answer="E"
    )
    assert _rules(hints) == {"correct_not_in_options"}


def test_multiple_choice_duplicates_are_not_flagged():
    assert (
        _check(
            question_type="multiple_choice",
            options=["Heap", "heap"],
            correct_answer='["A"]',
        )
        == []
    )


def test_empty_answer_is_reported_once():
    for qtype in ("single_choice", "true_false"):
        hints = _check(
            question_type=qtype, options=["Heap", "Stack"], correct_answer=""
        )
        assert [h.rule for h in hints] == ["answer_empty"]


def test_open_ended_unknown_difficulty_skips_comparison():
    assert _check(difficulty=None) == []
    assert _check(difficulty="legendary") == []


def test_decimal_points_sum_and_format():
    hints = _check(explanation="a: 1,5 Punkte\nb: 1.5 Punkte", difficulty="hard")
    assert [h.rule for h in hints] == ["points_mismatch"]
    assert "3 Punkte" in hints[0].reason and "bei 10 Punkten" in hints[0].reason


def test_unknown_question_type_gets_only_general_hints():
    assert _check(question_type="essay") == []
    assert _rules(_check(question_type=None, question_text="")) == {
        "question_text_empty"
    }


# --- Endpunkt: Version, Audit nur bei Erfolg, Fehlerpfad --------------------


def _audit_count(db, qid):
    return (
        db.query(AuditLog)
        .filter(AuditLog.action == "ai_check_run", AuditLog.resource_id == str(qid))
        .count()
    )


def test_endpoint_checks_the_head_version_not_the_approved_one(wf_db, wf_client):
    _, user, q = _world(wf_db, [REVIEW, "edit_questions"])
    login(wf_client, user)
    assert wf_client.post(f"{BASE}/{q.id}/start-review").status_code == 200
    assert wf_client.post(f"{BASE}/{q.id}/approve", json={}).status_code == 200
    # Genehmigte Version hat keine Kriterien; die neue offene Version hat
    # falsche Punkte. Der Check muss die offene (Head-)Version bewerten.
    resp = wf_client.post(
        f"{BASE}/{q.id}/versions",
        json={"explanation": "Nur ein Kriterium: 1 Punkt"},
    )
    assert resp.status_code == 201, resp.text
    rules = {h["rule"] for h in wf_client.post(f"{BASE}/{q.id}/check").json()["hints"]}
    assert "points_mismatch" in rules
    assert "criteria_missing" not in rules


def test_no_audit_for_denied_or_unknown(wf_db, wf_client):
    inst = make_institution(wf_db)
    owner = make_user(wf_db, inst.id, [REVIEW])
    outsider = make_user(wf_db, inst.id, ["edit_questions"])
    other_inst = make_institution(wf_db)
    foreign = make_user(wf_db, other_inst.id, [REVIEW])
    q = make_question(wf_db, inst.id, owner.id)
    wf_db.commit()
    login(wf_client, outsider)
    assert wf_client.post(f"{BASE}/{q.id}/check").status_code == 403
    login(wf_client, foreign)
    assert wf_client.post(f"{BASE}/{q.id}/check").status_code == 404
    assert wf_client.post(f"{BASE}/999999999/check").status_code == 404
    assert _audit_count(wf_db, q.id) == 0


def test_endpoint_failure_answers_500_without_audit(wf_db, wf_client, monkeypatch):
    _, user, q = _world(wf_db, [REVIEW])
    login(wf_client, user)

    def boom(**_):
        raise RuntimeError("kaputt")

    monkeypatch.setattr("api.question_review.check_question", boom)
    resp = wf_client.post(f"{BASE}/{q.id}/check")
    assert resp.status_code == 500
    assert _audit_count(wf_db, q.id) == 0


def test_endpoint_hint_content_is_explicit(wf_db, wf_client):
    _, user, q = _world(wf_db, [REVIEW])
    login(wf_client, user)
    hints = wf_client.post(f"{BASE}/{q.id}/check").json()["hints"]
    assert {h["rule"] for h in hints} == {"answer_empty", "criteria_missing"}


# --- Gleiche Lesart wie DeterministicGrader und Export ----------------------


@pytest.mark.parametrize("answer", ["korrekt", "unzutreffend", "T", "f"])
def test_true_false_accepts_all_grader_tokens(answer):
    assert _check(question_type="true_false", correct_answer=answer) == []


def test_bracketed_letter_prefix_options_match_plain_answer():
    assert (
        _check(
            question_type="single_choice",
            options=["(A) Bern", "[B] Genf"],
            correct_answer="Bern",
        )
        == []
    )


def test_legacy_delimited_multiple_choice_answer_is_read_like_the_grader():
    assert (
        _check(
            question_type="multiple_choice",
            options=["Heap", "Stack", "Queue"],
            correct_answer="Heap, Queue",
        )
        == []
    )
    hints = _check(
        question_type="multiple_choice",
        options=["Heap", "Stack"],
        correct_answer="Heap; Graph",
    )
    assert _rules(hints) == {"correct_not_in_options"}


def test_float_noise_in_point_sum_is_not_a_mismatch():
    criteria = "\n".join("k: 0.6 Punkte" for _ in range(10))
    assert _check(explanation=criteria, difficulty="medium") == []


def test_multiple_choice_with_too_few_options():
    hints = _check(
        question_type="multiple_choice", options=["Heap"], correct_answer='["A"]'
    )
    assert "options_too_few" in _rules(hints)


# --- Endpunkt: Tarif, Audit-Ausfall, Fehlercode, Kategorie -------------------


def test_endpoint_works_for_free_tier_without_quota(wf_db, wf_client):
    inst, user, q = _world(wf_db, [REVIEW])
    inst.subscription_tier = "free"
    inst.max_questions_per_month = 0
    wf_db.commit()
    login(wf_client, user)
    resp = wf_client.post(f"{BASE}/{q.id}/check")
    assert resp.status_code == 200, resp.text
    assert resp.json()["hints"]


def test_endpoint_still_answers_when_audit_is_not_persisted(
    wf_db, wf_client, monkeypatch
):
    _, user, q = _world(wf_db, [REVIEW])
    login(wf_client, user)
    monkeypatch.setattr(
        "api.question_review.AuditService.log_question_action",
        lambda *a, **k: None,
    )
    resp = wf_client.post(f"{BASE}/{q.id}/check")
    assert resp.status_code == 200
    assert resp.json()["hints"]


def test_failure_response_carries_error_code(wf_db, wf_client, monkeypatch):
    _, user, q = _world(wf_db, [REVIEW])
    login(wf_client, user)

    def boom(**_):
        raise RuntimeError("kaputt")

    monkeypatch.setattr("api.question_review.check_question", boom)
    assert wf_client.post(f"{BASE}/{q.id}/check").json()["error_code"] == (
        "review_check_failed"
    )


def test_ai_check_run_is_a_business_audit_action():
    from services.audit_service import ACTIONS_BY_CATEGORY

    assert "ai_check_run" in ACTIONS_BY_CATEGORY["business"]


# --- EXAMCRAFT-273: Punkte-Hinweis mit expliziter Gesamtpunktzahl ---------------

_MULTIPART_TEXT = (
    "# Neuzählung von Freigaben | Stemma | 20 Punkte\n\n"
    "## Aufgabenstellung\n\nTeil a) bis c).\n\n"
    "## Bewertung (20 Punkte)\n\n"
    "- **Teil a)** `collect_writers`: 7 Punkte\n"
    "- **Teil b)** `recount`: 8 Punkte\n"
    "- **Teil c)** Verständnisfragen: 5 Punkte\n"
)
_MULTIPART_CRITERIA = "Teil a: 7 Punkte\nTeil b: 8 Punkte\nTeil c: 5 Punkte"


def test_multipart_task_with_explicit_total_has_no_hint():
    # Kriteriensumme 20 = genannte Gesamtpunktzahl; der Richtwert (6) darf nicht warnen.
    hints = _check(question_text=_MULTIPART_TEXT, explanation=_MULTIPART_CRITERIA)
    assert hints == []


def test_explicit_total_deviation_warns_with_clear_text():
    hints = _check(
        question_text=_MULTIPART_TEXT,
        explanation="Teil a: 7 Punkte\nTeil b: 8 Punkte",
    )
    assert [(h.rule, h.severity) for h in hints] == [("points_mismatch", "warning")]
    assert "20 Punkte" in hints[0].reason and "15 Punkte" in hints[0].reason
    assert "Fragetext" in hints[0].reason
    assert "ß" not in hints[0].reason


def test_without_explicit_total_suggestion_still_applies():
    hints = _check(question_text="Erkläre den Heap.", explanation="a: 2 Punkte")
    assert [h.rule for h in hints] == ["points_mismatch"]
    assert "bei 6 Punkten" in hints[0].reason


def test_reason_without_explicit_total_is_understandable():
    hints = _check(question_text="Erkläre den Heap.", explanation="a: 2 Punkte")
    assert "Richtwert" in hints[0].reason
    assert "ß" not in hints[0].reason


@pytest.mark.parametrize(
    "text,expected",
    [
        ("# Titel | 20 Punkte\n\nText", 20.0),
        ("# Titel | 20 P.\n\nText", 20.0),
        ("# Titel\n\n## Bewertung (20 Punkten)\n", 20.0),
        ("# Titel (12,5 Punkte)\n", 12.5),
        ("# Titel (12.5 Pkt.)\n", 12.5),
        ("Aufgabe\n\nGesamtpunktzahl: 15 Punkte", 15.0),
        ("Insgesamt 15 Punkte sind erreichbar.", 15.0),
        ("# Titel (20 Punkte)\n\n## Bewertung (10 Punkte)\n", 20.0),
        # Teilpunkte im Fliesstext sind keine Gesamtpunktzahl.
        ("Teil a) ist 7 Punkte wert.\nTeil b) 8 Punkte.", None),
        ("Erkläre den Heap.", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_explicit_total(text, expected):
    assert parse_explicit_total(text) == expected


@pytest.mark.parametrize(
    "text,expected",
    [
        ("7 P.", 7.0),
        ("7 Pkt.", 7.0),
        ("Teil a) `collect_writers`: 7 Punkte", 7.0),
        ("**3 Punkte**", 3.0),
        ("(1,5 Punkte)", 1.5),
        ("7 Punkten", 7.0),
        ("5 Pa", None),
    ],
)
def test_parse_criteria_points_variants(text, expected):
    assert parse_criteria_points(text) == expected


def test_deductions_are_not_counted_as_criteria_points():
    # Ursache der «15 Punkte» bei Frage #17: die Liste «Häufige Fehler» mit
    # Abzügen («-1 Punkt», «-1 bis -3 Punkte») wurde als Kriterien summiert.
    text = "Fehler A (-1 Punkt)\nFehler B (-2 Punkte)\nFehler C (-1 bis -3 Punkte)"
    assert parse_criteria_points(text) is None
    assert parse_criteria_points("a: 3 Punkte\nFehler (–1 Punkt)") == 3.0


def test_question_17_explanation_is_points_unreadable_not_mismatch():
    explanation = (
        "## Erklärung\n\nText.\n\n## Häufige Fehler\n\n"
        "- **Rekursion** (-1 Punkt): x\n"
        "- **Keine seen-Menge** (-2 Punkte): x\n"
        "- **first_actor** (-1 bis -2 Punkte): x\n"
        "- **Komplexität** (-1 bis -3 Punkte): x\n"
    )
    hints = _check(question_text=_MULTIPART_TEXT, explanation=explanation)
    assert [(h.rule, h.severity) for h in hints] == [("points_unreadable", "hint")]


# --- EXAMCRAFT-273: Review-Nachbesserungen -------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        # Bereiche mit Bindestrich sind kein Abzug (Regression gegenüber develop).
        ("Begründung: 1-3 Punkte", 3.0),
        ("2–4 Punkte", 4.0),
        # Abzüge in allen Minus-Schreibweisen, auch in Klammern.
        ("a: 3 Punkte (−1 Punkt bei Fehler X)\nb: 2 Punkte (-1 Punkt)", 5.0),
        # Kleines «p» ist keine Punkteangabe.
        ("um 3 p.m. gestartet", None),
        ("Teil 2 p", None),
        ("7 P.", 7.0),
    ],
)
def test_parse_criteria_points_review_cases(text, expected):
    assert parse_criteria_points(text) == expected


@pytest.mark.parametrize(
    "text,expected",
    [
        # Teilaufgaben-Überschriften sind nicht die Gesamtpunktzahl.
        ("# Aufgabe\n## Teil a) 5 Punkte\n## Teil b) 5 Punkte\nTotal 10 Punkte", 10.0),
        ("# Aufgabe\n## Teil a) 5 Punkte\n## Teil b) 5 Punkte", None),
        # Kommentarzeilen in Codeblöcken sind keine Überschriften.
        ("Aufgabe\n```python\n# Ergebnis 2 P.\n```\n", None),
        ("# Titel | 20 Punkte\n```\n# 3 Punkte\n```", 20.0),
        # Das Stichwort braucht Wortgrenzen.
        ("Bewerten Sie die gesamte Lage (5 Punkte je Teil)", None),
        ("Totalumsatz 2 P.", None),
        ("Gesamtschule 3 Punkte", None),
        # Gewählt wird die Zahl hinter dem Stichwort, mehrdeutige Zeilen zählen nicht.
        ("Gesamt: 20 Punkte", 20.0),
        ("Gesamt: Teil a 7 Punkte, Teil b 13 Punkte", None),
        # Abzüge sind keine Gesamtpunktzahl.
        ("Total Abzug -2 Punkte", None),
        # Eine Null ist eine explizite Angabe, kein «fehlt».
        ("# Titel | 0 Punkte", 0.0),
        # Gesamt-Zeile gewinnt gegen die Titelzeile; Titel gegen Bewertungsüberschrift.
        ("# Titel (20 Punkte)\n\nGesamt 25 Punkte", 25.0),
    ],
)
def test_parse_explicit_total_review_cases(text, expected):
    assert parse_explicit_total(text) == expected


def test_explicit_total_applies_with_unknown_difficulty():
    text = "# T | 20 Punkte"
    assert _rules(
        _check(question_text=text, explanation="a: 5 Punkte", difficulty="exotic")
    ) == {"points_mismatch"}
    assert _check(question_text=text, explanation="a: 20 Punkte", difficulty=None) == []


def test_explicit_total_tolerates_float_noise():
    hints = _check(
        question_text="# T | 0,3 Punkte", explanation="a: 0,1 Punkte\nb: 0,2 Punkte"
    )
    assert hints == []


def test_explicit_total_with_missing_criteria_reports_missing():
    hints = _check(question_text="# T | 20 Punkte", explanation="")
    assert _rules(hints) == {"criteria_missing"}


def test_zero_explicit_total_is_compared():
    hints = _check(question_text="# T | 0 Punkte", explanation="a: 2 Punkte")
    assert _rules(hints) == {"points_mismatch"}


def test_sub_heading_points_do_not_trigger_false_warning():
    text = "# Aufgabe\n## Teil a) 5 Punkte\n## Teil b) 5 Punkte\nTotal 10 Punkte"
    assert _check(question_text=text, explanation="a: 5 Punkte\nb: 5 Punkte") == []


def test_hint_texts_use_swiss_orthography():
    reasons = [
        h.reason
        for h in (
            _check(question_text=_MULTIPART_TEXT, explanation="a: 1 Punkte")
            + _check(question_text="Frage.", explanation="a: 1 Punkte")
        )
    ]
    assert reasons and all("ß" not in r for r in reasons)


def test_endpoint_uses_explicit_total_from_question_text(wf_db, wf_client):
    inst = make_institution(wf_db)
    user = make_user(wf_db, inst.id, [REVIEW])
    ok = make_question(
        wf_db,
        inst.id,
        user.id,
        question_text=_MULTIPART_TEXT,
        correct_answer="Lösung",
        explanation=_MULTIPART_CRITERIA,
    )
    bad = make_question(
        wf_db,
        inst.id,
        user.id,
        question_text=_MULTIPART_TEXT,
        correct_answer="Lösung",
        explanation="Teil a: 7 Punkte\nTeil b: 8 Punkte",
    )
    wf_db.commit()
    login(wf_client, user)

    ok_hints = wf_client.post(f"{BASE}/{ok.id}/check").json()["hints"]
    bad_hints = wf_client.post(f"{BASE}/{bad.id}/check").json()["hints"]

    assert ok_hints == []
    assert [(h["rule"], h["severity"]) for h in bad_hints] == [
        ("points_mismatch", "warning")
    ]


# --- EXAMCRAFT-273: Re-Review ----------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        # A: Stichwort und Zahl müssen zusammengehören.
        ("Nennen Sie insgesamt drei Vorteile (je 2 Punkte).", None),
        ("Insgesamt gibt es drei Teilaufgaben zu je 4 Punkten.", None),
        ("Bearbeitungszeit insgesamt 20 Minuten. Bewertung: je 2 Punkte", None),
        ("Insgesamt 10 Punkte (Teil a 4 Punkte, Teil b 6 Punkte)", 10.0),
        ("**Total: 10 Punkte**", 10.0),
        ("Total (10 P.)", 10.0),
        # B: Teilaufgaben als H1 sind kein Total; ein einzelner Titel schon.
        ("# Teil a (5 Punkte)\n# Teil b (5 Punkte)", None),
        ("# Teil a (5 Punkte)\n# Teil b (5 Punkte)\nGesamt: 10 Punkte", 10.0),
        ("# Aufgabe | 10 Punkte\n## Teil a", 10.0),
        # D: Codeblöcke mit ~~~ und verschachtelte Blöcke.
        ("~~~\n# Gesamt 99 Punkte\n~~~\n# A 10 Punkte", 10.0),
        ("````md\n```\n# 99 Punkte\n```\n````\n# A 10 Punkte", 10.0),
    ],
)
def test_parse_explicit_total_rereview_cases(text, expected):
    assert parse_explicit_total(text) == expected


@pytest.mark.parametrize(
    "text,expected",
    [
        # C: Markdown-Aufzählungsstrich ist kein Abzug (bewusste Lesart).
        ("- 2 Punkte: A\n- 3 Punkte: B", 5.0),
        # F: «P» vor Bindestrich ist keine Punkteangabe.
        ("5 P-Wert", None),
        # G: eine Total-Zeile in den Kriterien wird nicht mitgezählt.
        ("Gesamt 5 Punkte\n- A 2 Punkte\n- B 3 Punkte", 5.0),
        ("Total: 5 Punkte\nA: 2 Punkte\nB: 3 Punkte", 5.0),
        ("Gesamteindruck: 2 Punkte", 2.0),
    ],
)
def test_parse_criteria_points_rereview_cases(text, expected):
    assert parse_criteria_points(text) == expected


@pytest.mark.parametrize(
    "text,expected",
    [
        # Teilsummen in Kriterien mit Marke zählen mit.
        ("- a) insgesamt 4 Punkte\n- b) insgesamt 6 Punkte", 10.0),
        ("a) Total 4 Punkte\nb) Total 6 Punkte", 10.0),
        # Nummerierte Total-Zeile wird nicht doppelt gezählt.
        ("1. Definition 4 Punkte\n2. Beispiel 6 Punkte\n3. Total 10 Punkte", 10.0),
        # Marken-Zeile mit weiteren Punkten: Total-Abschnitt wird geschnitten.
        ("a) Definition 2 Punkte + Beispiel 2 Punkte = insgesamt 4 Punkte", 4.0),
        # Punkteangabe darf nicht über einen Zeilenumbruch oder Listenstern greifen.
        ("Schritt 3\n* Punkt A korrekt", None),
        ("Schritt 3\n**Punkte:** A 2 Punkte", 2.0),
        ("Berechne 3 * P(x)", None),
        ("A: **3** Punkte", 3.0),
        # Zwei Total-Abschnitte in einer Zeile.
        ("Gesamt 5 Punkte, Total 5 Punkte\nA: 2 Punkte", 2.0),
        # Nennt der Text nur ein Total, ist es die einzige lesbare Angabe.
        ("Gesamt 5 Punkte", 5.0),
        ("Bewertung: Insgesamt 6 Punkte für eine vollständige Antwort", 6.0),
        # Abzugsangaben allein bleiben unlesbar.
        ("-1 Punkt: Rechenfehler", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_criteria_points_rereview3_cases(text, expected):
    assert parse_criteria_points(text) == expected


def test_only_total_line_is_compared_with_question_total():
    assert _check(question_text="# T | 5 Punkte", explanation="Gesamt 5 Punkte") == []
    hints = _check(question_text="# T | 8 Punkte", explanation="Gesamt 5 Punkte")
    assert {h.rule for h in hints} == {"points_mismatch"}


def test_mismatch_text_uses_singular_for_one_point():
    hints = _check(question_text="# T | 1 Punkt", explanation="A: 2 Punkte")
    assert hints[0].reason == (
        "Der Fragetext nennt 1 Punkt, die Bewertungskriterien ergeben aber 2 Punkte."
    )
    hints = _check(question_text="# T | 3 Punkte", explanation="A: 1 Punkt")
    assert "ergeben aber 1 Punkt." in hints[0].reason


def test_total_line_in_criteria_does_not_cause_mismatch():
    hints = _check(
        question_text="# T | 5 Punkte",
        explanation="Gesamt 5 Punkte\nA: 2 Punkte\nB: 3 Punkte",
    )
    assert hints == []


@pytest.mark.parametrize(
    "text,expected",
    [
        # Nur der Abschnitt «Stichwort + Punkte» entfällt, nicht die ganze Zeile.
        ("Insgesamt korrekte Argumentation: 2 Punkte\nBeispiele: 3 Punkte", 5.0),
        ("Gesamt-Eindruck: 2 Punkte\nArgumente: 3 Punkte", 5.0),
        ("Total-Kosten korrekt berechnet: 4 Punkte\nEinheit: 1 Punkt", 5.0),
        ("A 2 Punkte, B 3 Punkte, Gesamt 5 Punkte", 5.0),
        ("A: 2 Punkte\nB: 3 Punkte\nInsgesamt: 5 Punkte", 5.0),
    ],
)
def test_total_section_is_cut_not_the_whole_line(text, expected):
    assert parse_criteria_points(text) == expected


@pytest.mark.parametrize(
    "text,expected",
    [
        # Backtick-Fences erlauben keinen Backtick im Info-String (Inline-Code).
        ("```a``` und dann\n# Aufgabe (6 Punkte)", 6.0),
        ("```python\n# Gesamt 99 Punkte\n```\n# Aufgabe (6 Punkte)", 6.0),
        # Weitere gängige Trennzeichen hinter dem Stichwort.
        ("Gesamt – 6 Punkte", 6.0),
        ("Gesamt [6 Punkte]", 6.0),
        # Ein Minus bleibt ein Abzug, auch hinter dem Stichwort.
        ("Gesamt: -6 Punkte", None),
        ("Gesamt: −6 Punkte", None),
        ("Gesamt — 6 Punkte", 6.0),
        # Der einfache Bindestrich bleibt mehrdeutig (Minus) und zählt nicht.
        ("Gesamt - 6 Punkte", None),
        # Fence mit Info-String schliesst nicht; gemischte und offene Fences.
        ("```\n```python\n# Gesamt 99 Punkte\n```\n# Aufgabe (6 Punkte)", 6.0),
        ("~~~\n```\n# Gesamt 99 Punkte\n~~~\n# A (6 Punkte)", 6.0),
        ("```\nGesamt 99 Punkte", None),
        # Mehrere verschiedene Total-Stichwörter sind mehrdeutig (Teilsummen).
        ("Gesamt 20 Punkte\nTotal 25 Punkte", None),
        ("**Teil A** insgesamt 6 Punkte\n**Teil B** insgesamt 4 Punkte", None),
        ("Gesamt 20 Punkte\nTotal 20 Punkte", 20.0),
        ("Gesamt 20 Punkte\nTotal 25 Punkte\n# Aufgabe | 20 Punkte", 20.0),
        # Überschrift mit «je» oder Teilaufgaben-Marke ist kein Total.
        ("# Aufgabe 2 (je 3 Punkte)\nText", None),
        ("# Pro Frage 2 Punkte", None),
        ("# a) Teil (4 Punkte)\n# b) Teil (6 Punkte)", None),
        # Teilsumme in Teilaufgabe oder Unterüberschrift ist kein Total.
        (
            "# Aufgabe (10 Punkte)\n\na) Erklären Sie X (insgesamt 4 Punkte)\nb) Y (6 Punkte)",
            10.0,
        ),
        (
            "## Teilaufgabe a (insgesamt 4 Punkte)\n## Teilaufgabe b (insgesamt 6 Punkte)",
            None,
        ),
        # Hervorgehobene Zahl.
        ("Insgesamt **10** Punkte", 10.0),
        # Total in einer einzelnen Unterüberschrift ohne Teilaufgaben bleibt gültig.
        ("## Gesamtpunktzahl: 20 Punkte\nText", 20.0),
        ("## Aufgabe 3 (Total: 12 Punkte)\nText", 12.0),
        ("## Gesamt 5 Punkte", 5.0),
        # Abkürzungen und Grossbuchstaben mit Punkt sind keine Teilaufgaben-Marke.
        ("Erklären Sie X.\n\nd. h. insgesamt 10 Punkte", 10.0),
        ("z. B. insgesamt 10 Punkte", 10.0),
        ("1. Aufgabe: Total 10 Punkte", 10.0),
        ("A. Gesamt 8 Punkte", 8.0),
    ],
)
def test_parse_explicit_total_rereview2_cases(text, expected):
    assert parse_explicit_total(text) == expected
