"""EXAMCRAFT-201: Leserouten für Versionsliste und Einzelversion.

Echte DB, echte Rechteprüfung. Fixtures (``wf_db``, ``wf_client``,
``wf_world``) in ``conftest.py``, Helfer in ``review_workflow_support.py``.
"""

from tests.review_workflow_support import (
    BASE,
    EDIT,
    REVIEW,
    login,
    make_institution,
    make_question,
    make_user,
)


def _new_version(client, user, qid, text):
    login(client, user)
    resp = client.post(f"{BASE}/{qid}/versions", json={"question_text": text})
    assert resp.status_code == 201, resp.text


def _approve(client, reviewer, qid):
    login(client, reviewer)
    assert client.post(f"{BASE}/{qid}/start-review").status_code == 200
    assert client.post(f"{BASE}/{qid}/approve", json={}).status_code == 200


def _five_status_question(db, client, inst, author, reviewer):
    """v1 approved+superseded, v2 rejected, v3 withdrawn, v4 current, v5 pending."""
    q = make_question(db, inst.id, author.id)
    db.commit()
    _approve(client, reviewer, q.id)  # v1 approved
    _new_version(client, author, q.id, "Zweite Fassung der Frage")  # v2
    login(client, reviewer)
    resp = client.post(f"{BASE}/{q.id}/reject", json={"reason": "Unklar formuliert"})
    assert resp.status_code == 200, resp.text
    _new_version(client, author, q.id, "Dritte Fassung der Frage")  # v3
    _approve(client, reviewer, q.id)
    _new_version(client, author, q.id, "Vierte Fassung der Frage")  # v4
    _approve(client, reviewer, q.id)
    versions = client.get(f"{BASE}/{q.id}/versions?include_rejected_withdrawn=true")
    by_number = {v["version_number"]: v for v in versions.json()}
    resp = client.post(
        f"{BASE}/{q.id}/versions/{by_number[3]['id']}/withdraw",
        json={"reason": "Fachlich überholt"},
    )
    assert resp.status_code == 200, resp.text
    login(client, author)
    resp = client.post(f"{BASE}/{q.id}/versions/{by_number[1]['id']}/restore")
    assert resp.status_code == 201, resp.text
    return q


def test_list_default_hides_rejected_and_withdrawn(wf_db, wf_client, wf_world):
    inst, author, reviewer = wf_world
    q = _five_status_question(wf_db, wf_client, inst, author, reviewer)

    resp = wf_client.get(f"{BASE}/{q.id}/versions")
    assert resp.status_code == 200, resp.text
    items = resp.json()
    assert [v["version_number"] for v in items] == [5, 4, 1]
    assert [v["review_status"] for v in items] == ["pending", "approved", "approved"]


def test_list_all_flags_status_and_reasons(wf_db, wf_client, wf_world):
    inst, author, reviewer = wf_world
    q = _five_status_question(wf_db, wf_client, inst, author, reviewer)

    resp = wf_client.get(f"{BASE}/{q.id}/versions?include_rejected_withdrawn=true")
    assert resp.status_code == 200, resp.text
    items = resp.json()
    # absteigend nach Nummer
    assert [v["version_number"] for v in items] == [5, 4, 3, 2, 1]
    v5, v4, v3, v2, v1 = items

    assert v5["reference"] == f"#{q.id} v5"
    assert v5["review_status"] == "pending" and v5["is_open"] is True
    assert v5["restored_from_version"] == 1
    assert v5["created_by_info"]["id"] == author.id
    assert v5["reviewer_info"] is None

    assert v4["is_current_approved"] is True and v4["is_superseded"] is False
    assert v4["reviewer_info"]["id"] == reviewer.id
    assert v4["reviewed_at"] is not None

    assert v3["review_status"] == "withdrawn"
    assert v3["status_reason"] == "Fachlich überholt"
    assert v3["is_superseded"] is False and v3["is_current_approved"] is False

    assert v2["review_status"] == "rejected"
    assert v2["status_reason"] == "Unklar formuliert"
    assert v2["restored_from_version"] is None

    assert v1["review_status"] == "approved"
    assert v1["is_superseded"] is True and v1["is_current_approved"] is False
    assert v1["status_reason"] is None


def test_get_single_version_returns_full_content(wf_db, wf_client, wf_world):
    inst, author, reviewer = wf_world
    q = _five_status_question(wf_db, wf_client, inst, author, reviewer)
    items = wf_client.get(
        f"{BASE}/{q.id}/versions?include_rejected_withdrawn=true"
    ).json()
    v2 = next(v for v in items if v["version_number"] == 2)

    resp = wf_client.get(f"{BASE}/{q.id}/versions/{v2['id']}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["id"] == v2["id"]
    assert body["question_text"] == "Zweite Fassung der Frage"
    assert body["topic"] == "Speicher"
    assert body["reference"] == f"#{q.id} v2"
    assert body["status_reason"] == "Unklar formuliert"
    for field in ("language", "ln_level", "source_documents", "generation_metadata"):
        assert field in body


def test_unknown_version_and_foreign_version_are_404(wf_db, wf_client, wf_world):
    inst, author, reviewer = wf_world
    q1 = make_question(wf_db, inst.id, author.id)
    q2 = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, reviewer)
    wf_client.post(f"{BASE}/{q2.id}/start-review")
    v_other = wf_client.get(f"{BASE}/{q2.id}/versions").json()[0]

    resp = wf_client.get(f"{BASE}/{q1.id}/versions/999999")
    assert resp.status_code == 404
    # Version einer anderen Frage unter falscher Frage-ID
    resp = wf_client.get(f"{BASE}/{q1.id}/versions/{v_other['id']}")
    assert resp.status_code == 404


def test_other_tenant_gets_404(wf_db, wf_client, wf_world):
    inst, author, _reviewer = wf_world
    q = make_question(wf_db, inst.id, author.id)
    other_inst = make_institution(wf_db)
    outsider = make_user(wf_db, other_inst.id, [EDIT, REVIEW])
    wf_db.commit()
    _approve(wf_client, author, q.id)  # legt Version 1 an
    version = wf_client.get(f"{BASE}/{q.id}/versions").json()[0]

    login(wf_client, outsider)
    assert wf_client.get(f"{BASE}/{q.id}/versions").status_code == 404
    resp = wf_client.get(f"{BASE}/{q.id}/versions/{version['id']}")
    assert resp.status_code == 404


def test_withdrawn_current_leaves_older_approved_not_superseded(
    wf_db, wf_client, wf_world
):
    inst, author, reviewer = wf_world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve(wf_client, reviewer, q.id)  # v1
    _new_version(wf_client, author, q.id, "Zweite Fassung der Frage")
    _approve(wf_client, reviewer, q.id)  # v2 current
    login(wf_client, reviewer)
    items = wf_client.get(f"{BASE}/{q.id}/versions").json()
    v2 = next(v for v in items if v["version_number"] == 2)
    resp = wf_client.post(
        f"{BASE}/{q.id}/versions/{v2['id']}/withdraw", json={"reason": "Fehler"}
    )
    assert resp.status_code == 200, resp.text

    items = wf_client.get(
        f"{BASE}/{q.id}/versions?include_rejected_withdrawn=true"
    ).json()
    assert [v["version_number"] for v in items] == [2, 1]
    assert all(v["is_current_approved"] is False for v in items)
    # Kein Fallback: Version 1 wurde von niemandem ersetzt.
    assert items[1]["review_status"] == "approved"
    assert items[1]["is_superseded"] is False
    assert items[0]["status_reason"] == "Fehler"


def test_list_failure_answers_localized_500(wf_db, wf_client, wf_world, monkeypatch):
    import api.question_review as qr

    inst, author, _reviewer = wf_world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve(wf_client, author, q.id)

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(qr, "_versions_to_responses", boom)
    resp = wf_client.get(f"{BASE}/{q.id}/versions")
    assert resp.status_code == 500
    assert "review_fetch_versions_failed" in resp.text
