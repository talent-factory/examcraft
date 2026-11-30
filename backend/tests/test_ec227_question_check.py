"""EXAMCRAFT-227: regelbasierter Fragencheck (Service und Endpunkt).

Echte DB und echte Rechteprüfung für den Endpunkt; die Regeln selbst sind
reine Funktionen. Fixtures in ``conftest.py``, Helfer in
``review_workflow_support.py``.
"""

import json

import pytest

from models.auth import AuditLog
from services.question_check_service import check_question, parse_criteria_points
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
    assert "bei 6." in hints[0].reason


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
    assert "3 Punkte" in hints[0].reason and "bei 10." in hints[0].reason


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
