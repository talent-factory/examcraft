"""EXAMCRAFT-202: Massenaktionen und Filter «Neue Version» im Katalog.

Echte DB, echte Rechteprüfung. Fixtures (``wf_db``, ``wf_client``,
``wf_world``) in ``conftest.py``, Helfer in ``review_workflow_support.py``.
"""

import json
import uuid

from services import question_version_service as qvs
from models.auth import AuditLog
from models.question_review import QuestionReview, ReviewHistory
from models.question_version import QuestionVersion
from models.tag import QuestionTag, Tag

from tests.review_workflow_support import (
    BASE,
    EDIT,
    REVIEW,
    login,
    make_institution,
    make_question,
    make_user,
)


def _approved(db, client, inst, author, reviewer, text="Was ist ein Heap-Speicher?"):
    q = make_question(db, inst.id, author.id, question_text=text)
    db.commit()
    login(client, reviewer)
    assert client.post(f"{BASE}/{q.id}/start-review").status_code == 200
    assert client.post(f"{BASE}/{q.id}/approve", json={}).status_code == 200
    return q


def _tag(db, inst, name=None, archived=False):
    tag = Tag(
        name=name or f"t{uuid.uuid4().hex[:8]}",
        scope="institution",
        institution_id=inst.id,
        is_archived=archived,
    )
    db.add(tag)
    db.commit()
    return tag


def _tag_ids(db, qid):
    db.expire_all()
    rows = db.query(QuestionTag.tag_id).filter(QuestionTag.question_id == qid).all()
    return {r[0] for r in rows}


def _audit(db, action, qid):
    db.expire_all()
    return (
        db.query(AuditLog)
        .filter(AuditLog.action == action, AuditLog.resource_id == str(qid))
        .all()
    )


# --- Route-Reihenfolge / Rechte ------------------------------------------


def test_bulk_routes_not_swallowed_by_single_routes(wf_db, wf_client, wf_world):
    inst, author, reviewer = wf_world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, reviewer)
    resp = wf_client.post(f"{BASE}/bulk/approve", json={"ids": [q.id]})
    assert resp.status_code == 200, resp.text
    assert set(resp.json()) == {"done", "blocked", "audit_failed"}


def test_bulk_requires_permissions(wf_db, wf_client, wf_world):
    inst, author, _ = wf_world
    viewer = make_user(wf_db, inst.id, [])
    edit_only = make_user(wf_db, inst.id, [EDIT])
    wf_db.commit()
    for user, path, expected in (
        (viewer, "approve", 403),
        (edit_only, "approve", 403),
        (edit_only, "reject", 403),
        (edit_only, "archive", 403),
        (viewer, "tags", 403),
    ):
        login(wf_client, user)
        body = {"ids": [1], "reason": "x", "add_tag_ids": [1]}
        resp = wf_client.post(f"{BASE}/bulk/{path}", json=body)
        assert resp.status_code == expected, (path, resp.text)


def test_bulk_id_limits(wf_db, wf_client, wf_world):
    _, _, reviewer = wf_world
    login(wf_client, reviewer)
    assert wf_client.post(f"{BASE}/bulk/approve", json={"ids": []}).status_code == 422
    too_many = list(range(1, 102))
    resp = wf_client.post(f"{BASE}/bulk/approve", json={"ids": too_many})
    assert resp.status_code == 422


# --- Freigeben -----------------------------------------------------------


def test_bulk_approve_partial_success(wf_db, wf_client, wf_world):
    inst, author, reviewer = wf_world
    open_q = make_question(wf_db, inst.id, author.id)
    done_q = _approved(wf_db, wf_client, inst, author, reviewer)  # kein offener Stand
    other_inst = make_institution(wf_db)
    foreign = make_question(wf_db, other_inst.id, author.id)
    wf_db.commit()

    login(wf_client, reviewer)
    ids = [open_q.id, done_q.id, foreign.id, open_q.id]  # Duplikat zählt einmal
    resp = wf_client.post(f"{BASE}/bulk/approve", json={"ids": ids})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["done"] == [open_q.id]
    assert {b["id"] for b in body["blocked"]} == {done_q.id, foreign.id}
    assert all(b["reason"] for b in body["blocked"])

    wf_db.expire_all()
    version = wf_db.query(QuestionVersion).filter_by(question_id=open_q.id).one()
    assert version.review_status == "approved"
    assert (
        wf_db.get(QuestionReview, open_q.id).current_approved_version_id == version.id
    )
    history = (
        wf_db.query(ReviewHistory)
        .filter_by(question_id=open_q.id, action="approved")
        .one()
    )
    assert history.changed_fields == {"bulk": True}
    (entry,) = _audit(wf_db, "approve_question", open_q.id)
    assert json.loads(entry.additional_data or "{}").get("bulk") is True


def test_bulk_approve_four_eyes_blocks_own_only(wf_db, wf_client):
    inst = make_institution(wf_db, require_second=True)
    author = make_user(wf_db, inst.id, [EDIT, REVIEW])
    reviewer = make_user(wf_db, inst.id, [EDIT, REVIEW])
    mine = make_question(wf_db, inst.id, author.id)
    theirs = make_question(wf_db, inst.id, reviewer.id)
    wf_db.commit()

    login(wf_client, author)
    resp = wf_client.post(f"{BASE}/bulk/approve", json={"ids": [mine.id, theirs.id]})
    body = resp.json()
    assert body["done"] == [theirs.id]
    assert [b["id"] for b in body["blocked"]] == [mine.id]
    wf_db.expire_all()
    assert wf_db.get(QuestionReview, mine.id).review_status == "pending"
    assert wf_db.get(QuestionReview, mine.id).current_approved_version_id is None


# --- Ablehnen ------------------------------------------------------------


def test_bulk_reject_requires_reason(wf_db, wf_client, wf_world):
    inst, author, reviewer = wf_world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, reviewer)
    assert (
        wf_client.post(f"{BASE}/bulk/reject", json={"ids": [q.id]}).status_code == 422
    )
    resp = wf_client.post(f"{BASE}/bulk/reject", json={"ids": [q.id], "reason": "  "})
    assert resp.status_code == 400


def test_bulk_reject_shared_reason_as_comment(wf_db, wf_client, wf_world):
    inst, author, reviewer = wf_world
    a = make_question(wf_db, inst.id, author.id)
    b = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, reviewer)
    resp = wf_client.post(
        f"{BASE}/bulk/reject", json={"ids": [a.id, b.id], "reason": "Unklar"}
    )
    assert resp.json()["done"] == [a.id, b.id]
    for q in (a, b):
        comments = wf_client.get(f"{BASE}/{q.id}/comments").json()
        assert [(c["comment_type"], c["comment_text"]) for c in comments] == [
            ("issue", "Unklar")
        ]
        (entry,) = _audit(wf_db, "reject_question", q.id)
        assert "Unklar" not in str(entry.additional_data)


# --- Archivieren ---------------------------------------------------------


def test_bulk_archive_blocks_already_archived(wf_db, wf_client, wf_world):
    inst, author, reviewer = wf_world
    a = make_question(wf_db, inst.id, author.id)
    b = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, reviewer)
    assert wf_client.post(f"{BASE}/{b.id}/archive", json={}).status_code == 200

    resp = wf_client.post(
        f"{BASE}/bulk/archive", json={"ids": [a.id, b.id], "reason": "Veraltet"}
    )
    body = resp.json()
    assert body["done"] == [a.id]
    assert [x["id"] for x in body["blocked"]] == [b.id]
    wf_db.expire_all()
    archived = wf_db.get(QuestionReview, a.id)
    assert archived.archived_at is not None
    assert archived.archive_reason == "Veraltet"
    assert _audit(wf_db, "archive_question", a.id)


# --- Tags ----------------------------------------------------------------


def test_bulk_tags_add_and_remove(wf_db, wf_client, wf_world):
    inst, author, _ = wf_world
    keep, add, drop = _tag(wf_db, inst), _tag(wf_db, inst), _tag(wf_db, inst)
    q1 = make_question(wf_db, inst.id, author.id)
    q2 = make_question(wf_db, inst.id, author.id)
    wf_db.add_all(
        [
            QuestionTag(question_id=q1.id, tag_id=drop.id),
            QuestionTag(question_id=q1.id, tag_id=keep.id),
            QuestionTag(question_id=q2.id, tag_id=keep.id),
        ]
    )
    wf_db.commit()
    login(wf_client, author)
    resp = wf_client.post(
        f"{BASE}/bulk/tags",
        json={
            "ids": [q1.id, q2.id],
            "add_tag_ids": [add.id],
            "remove_tag_ids": [drop.id],
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["done"] == [q1.id, q2.id]
    assert _tag_ids(wf_db, q1.id) == {keep.id, add.id}
    assert _tag_ids(wf_db, q2.id) == {keep.id, add.id}


def test_bulk_tags_no_change_is_blocked(wf_db, wf_client, wf_world):
    inst, author, _ = wf_world
    tag = _tag(wf_db, inst)
    q = make_question(wf_db, inst.id, author.id)
    wf_db.add(QuestionTag(question_id=q.id, tag_id=tag.id))
    wf_db.commit()
    login(wf_client, author)
    resp = wf_client.post(
        f"{BASE}/bulk/tags", json={"ids": [q.id], "add_tag_ids": [tag.id]}
    )
    body = resp.json()
    assert body["done"] == []
    assert [b["id"] for b in body["blocked"]] == [q.id]


def test_bulk_tags_request_validation(wf_db, wf_client, wf_world):
    inst, author, _ = wf_world
    tag = _tag(wf_db, inst)
    archived = _tag(wf_db, inst, archived=True)
    foreign = _tag(wf_db, make_institution(wf_db))
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, author)

    def call(**body):
        return wf_client.post(f"{BASE}/bulk/tags", json={"ids": [q.id], **body})

    assert call().status_code == 422
    assert call(add_tag_ids=[tag.id], remove_tag_ids=[tag.id]).status_code == 422
    assert call(add_tag_ids=[archived.id]).status_code == 422
    assert call(add_tag_ids=[foreign.id]).status_code == 422
    assert _tag_ids(wf_db, q.id) == set()


# --- Katalog: Filter und Zähler «Neue Version» ---------------------------


def test_catalog_has_approved_version_filter_and_new_version_counter(
    wf_db, wf_client, wf_world
):
    inst, author, reviewer = wf_world
    plain = make_question(wf_db, inst.id, author.id)
    approved = _approved(wf_db, wf_client, inst, author, reviewer)
    with_new = _approved(wf_db, wf_client, inst, author, reviewer)
    wf_db.commit()
    login(wf_client, author)
    resp = wf_client.post(
        f"{BASE}/{with_new.id}/versions",
        json={"question_text": "Neue Fassung der Frage"},
    )
    assert resp.status_code == 201, resp.text

    def ids(query):
        resp = wf_client.get(f"{BASE}/review?{query}")
        assert resp.status_code == 200, resp.text
        return {q["id"] for q in resp.json()["questions"]}, resp.json()

    yes, data = ids("has_approved_version=true")
    assert yes == {approved.id, with_new.id}
    assert data["new_version"] == 1  # Zähler folgt dem Filter nicht
    no, _ = ids("has_approved_version=false")
    assert no == {plain.id}
    both, _ = ids("")
    assert both == {plain.id, approved.id, with_new.id}
    # Kombination mit Status: Kopf von with_new ist offen (pending)
    combo, _ = ids("has_approved_version=true&status=pending")
    assert combo == {with_new.id}


def test_catalog_has_approved_version_invalid(wf_db, wf_client, wf_world):
    _, author, _ = wf_world
    login(wf_client, author)
    resp = wf_client.get(f"{BASE}/review?has_approved_version=maybe")
    assert resp.status_code == 422
    assert resp.json()["error_code"] == "questions_has_approved_version_invalid"


# --- Mandantentrennung, Rollback, Zähler-Randfälle (Review-Findings) -------


def test_bulk_tenant_isolation_tags_archive_reject(wf_db, wf_client, wf_world):
    inst, author, reviewer = wf_world
    other = make_institution(wf_db)
    foreign = make_question(wf_db, other.id, author.id)
    foreign_tag = _tag(wf_db, other)
    own_tag = _tag(wf_db, inst)
    wf_db.commit()
    login(wf_client, reviewer)

    for path, body in (
        ("tags", {"add_tag_ids": [own_tag.id]}),
        ("archive", {"reason": "x"}),
        ("reject", {"reason": "x"}),
    ):
        resp = wf_client.post(f"{BASE}/bulk/{path}", json={"ids": [foreign.id], **body})
        assert resp.status_code == 200, resp.text
        assert resp.json()["done"] == [], path
        assert [b["id"] for b in resp.json()["blocked"]] == [foreign.id], path

    # Fremdes Tag zum Entfernen: bewirkt nichts, die Frage bleibt unberührt
    resp = wf_client.post(
        f"{BASE}/bulk/tags",
        json={"ids": [foreign.id], "remove_tag_ids": [foreign_tag.id]},
    )
    assert resp.json()["done"] == []
    wf_db.expire_all()
    row = wf_db.get(QuestionReview, foreign.id)
    assert row.archived_at is None
    assert row.review_status == "pending"
    assert _tag_ids(wf_db, foreign.id) == set()
    assert not wf_db.query(QuestionVersion).filter_by(question_id=foreign.id).count()


def test_bulk_failed_question_is_rolled_back_others_commit(
    wf_db, wf_client, wf_world, monkeypatch
):
    from errors import api_error
    from services import question_version_service as svc

    inst, author, reviewer = wf_world
    qs = [make_question(wf_db, inst.id, author.id) for _ in range(3)]
    wf_db.commit()
    bad = qs[1].id
    original = svc.record_metadata_change

    def flaky(db, question, user, changed_fields, **kw):
        if question.id == bad:
            raise api_error(409, "archive_already_archived")
        return original(db, question, user, changed_fields, **kw)

    monkeypatch.setattr(svc, "record_metadata_change", flaky)
    login(wf_client, reviewer)
    resp = wf_client.post(f"{BASE}/bulk/archive", json={"ids": [q.id for q in qs]})
    body = resp.json()
    assert body["done"] == [qs[0].id, qs[2].id]
    assert [(b["id"], b["error_code"]) for b in body["blocked"]] == [
        (bad, "archive_already_archived")
    ]
    wf_db.expire_all()
    assert wf_db.get(QuestionReview, bad).archived_at is None  # Teiländerung weg
    assert wf_db.get(QuestionReview, qs[0].id).archived_at is not None
    assert wf_db.get(QuestionReview, qs[2].id).archived_at is not None
    assert not _audit(wf_db, "archive_question", bad)


def test_bulk_unexpected_and_integrity_errors_are_blocked(
    wf_db, wf_client, wf_world, monkeypatch
):
    from sqlalchemy.exc import IntegrityError
    from services import question_version_service as svc

    inst, author, reviewer = wf_world
    a = make_question(wf_db, inst.id, author.id)
    b = make_question(wf_db, inst.id, author.id)
    c = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    original = svc.approve

    def failing(db, question, *args, **kw):
        if question.id == a.id:
            raise RuntimeError("kaputt")
        if question.id == b.id:
            raise IntegrityError("stmt", {}, Exception("uq_question_versions_one_open"))
        return original(db, question, *args, **kw)

    monkeypatch.setattr(svc, "approve", failing)
    login(wf_client, reviewer)
    resp = wf_client.post(f"{BASE}/bulk/approve", json={"ids": [a.id, b.id, c.id]})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["done"] == [c.id]
    reasons = {x["id"]: x["reason"] for x in body["blocked"]}
    assert set(reasons) == {a.id, b.id}
    assert "kaputt" not in reasons[a.id]  # keine internen Details nach aussen
    assert reasons[a.id] != reasons[b.id]  # Konflikt hat eigene Meldung
    assert not _audit(wf_db, "approve_question", a.id)


def test_bulk_reject_ignores_four_eyes(wf_db, wf_client):
    inst = make_institution(wf_db, require_second=True)
    author = make_user(wf_db, inst.id, [EDIT, REVIEW])
    mine = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, author)
    resp = wf_client.post(
        f"{BASE}/bulk/reject", json={"ids": [mine.id], "reason": "Nicht brauchbar"}
    )
    assert resp.json()["done"] == [mine.id]


def test_bulk_accepts_exactly_100_ids(wf_db, wf_client, wf_world):
    _, _, reviewer = wf_world
    login(wf_client, reviewer)
    resp = wf_client.post(f"{BASE}/bulk/approve", json={"ids": list(range(1, 101))})
    assert resp.status_code == 200
    assert len(resp.json()["blocked"]) == 100


def test_bulk_tags_needs_edit_not_review(wf_db, wf_client, wf_world):
    inst, _, _ = wf_world
    review_only = make_user(wf_db, inst.id, [REVIEW])
    wf_db.commit()
    login(wf_client, review_only)
    resp = wf_client.post(f"{BASE}/bulk/tags", json={"ids": [1], "add_tag_ids": [1]})
    assert resp.status_code == 403


def test_new_version_counter_edge_cases(wf_db, wf_client, wf_world):
    inst, author, reviewer = wf_world
    never_approved = make_question(wf_db, inst.id, author.id)  # offen, nie frei
    rejected_new = _approved(wf_db, wf_client, inst, author, reviewer)
    archived_new = _approved(wf_db, wf_client, inst, author, reviewer)
    counted = _approved(wf_db, wf_client, inst, author, reviewer)
    other = make_institution(wf_db)
    foreign = make_question(wf_db, other.id, author.id)
    wf_db.commit()

    login(wf_client, author)
    for q in (rejected_new, archived_new, counted):
        r = wf_client.post(
            f"{BASE}/{q.id}/versions", json={"question_text": "Neu gefasst, Text"}
        )
        assert r.status_code == 201, r.text
    login(wf_client, reviewer)
    r = wf_client.post(f"{BASE}/{rejected_new.id}/reject", json={"reason": "Nein"})
    assert r.status_code == 200, r.text
    r = wf_client.post(f"{BASE}/{archived_new.id}/archive", json={})
    assert r.status_code == 200, r.text

    data = wf_client.get(f"{BASE}/review").json()
    assert (
        data["new_version"] == 1
    )  # nur «counted»; archiviert/abgelehnt/nie frei/fremd nicht
    # Kopf abgelehnt, Freigabe bleibt: Filter unabhängig vom Kopf
    ids = {
        q["id"]
        for q in wf_client.get(f"{BASE}/review?has_approved_version=TRUE").json()[
            "questions"
        ]
    }
    assert rejected_new.id in ids and counted.id in ids
    assert never_approved.id not in ids and foreign.id not in ids
    # Archivierte verschwinden nach Bulk-Archive aus der Standardliste
    default_ids = {q["id"] for q in wf_client.get(f"{BASE}/review").json()["questions"]}
    assert archived_new.id not in default_ids


def test_bulk_blocked_carries_error_code_and_audit_failure_is_reported(
    wf_db, wf_client, wf_world, monkeypatch
):
    from services.audit_service import AuditService

    inst, author, reviewer = wf_world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, reviewer)
    resp = wf_client.post(f"{BASE}/bulk/approve", json={"ids": [999999999]})
    assert resp.json()["blocked"][0]["error_code"] == "review_question_not_found"

    monkeypatch.setattr(
        AuditService, "log_question_action", staticmethod(lambda *a, **k: None)
    )
    resp = wf_client.post(f"{BASE}/bulk/approve", json={"ids": [q.id]})
    body = resp.json()
    assert body["done"] == [q.id]
    assert body["audit_failed"] == [q.id]


def test_bulk_audit_exception_does_not_hide_committed_questions(
    wf_db, wf_client, wf_world, monkeypatch
):
    from services.audit_service import AuditService

    inst, author, reviewer = wf_world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()

    def boom(*a, **k):
        raise RuntimeError("audit down")

    monkeypatch.setattr(AuditService, "log_question_action", staticmethod(boom))
    login(wf_client, reviewer)
    resp = wf_client.post(f"{BASE}/bulk/approve", json={"ids": [q.id]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["done"] == [q.id]
    assert resp.json()["audit_failed"] == [q.id]


def test_bulk_tags_history_audit_and_no_version_change(wf_db, wf_client, wf_world):
    inst, author, reviewer = wf_world
    existing, new = _tag(wf_db, inst), _tag(wf_db, inst)
    q = _approved(wf_db, wf_client, inst, author, reviewer)
    wf_db.add(QuestionTag(question_id=q.id, tag_id=existing.id))
    wf_db.commit()
    wf_db.refresh(q)
    approved_id = q.current_approved_version_id
    versions_before = wf_db.query(QuestionVersion).filter_by(question_id=q.id).count()

    login(wf_client, author)
    # `existing` ist schon gesetzt (nur `new` wirkt), Duplikate werden entdoppelt
    resp = wf_client.post(
        f"{BASE}/bulk/tags",
        json={"ids": [q.id], "add_tag_ids": [existing.id, new.id, new.id]},
    )
    assert resp.json()["done"] == [q.id], resp.text

    wf_db.expire_all()
    row = wf_db.get(QuestionReview, q.id)
    assert row.current_approved_version_id == approved_id
    assert row.review_status == "approved"
    assert (
        wf_db.query(QuestionVersion).filter_by(question_id=q.id).count()
        == versions_before
    )
    entry = (
        wf_db.query(ReviewHistory)
        .filter_by(question_id=q.id, action="metadata_changed")
        .one()
    )
    assert entry.changed_fields == {
        "tags": {"added": [new.id], "removed": []},
        "bulk": True,
    }
    (audit,) = _audit(wf_db, "update_question_tags", q.id)
    data = json.loads(audit.additional_data)
    assert data == {"changed_fields": ["tags"], "bulk": True}


def test_new_version_set_matches_counter_for_pending_and_in_review(
    wf_db, wf_client, wf_world
):
    inst, author, reviewer = wf_world
    pending_new = _approved(wf_db, wf_client, inst, author, reviewer)
    review_new = _approved(wf_db, wf_client, inst, author, reviewer)
    plain_open = make_question(wf_db, inst.id, author.id)
    qvs.ensure_first_version(wf_db, plain_open)
    wf_db.commit()
    login(wf_client, author)
    for q in (pending_new, review_new):
        r = wf_client.post(
            f"{BASE}/{q.id}/versions", json={"question_text": "Neue Fassung hier"}
        )
        assert r.status_code == 201, r.text
    login(wf_client, reviewer)
    assert wf_client.post(f"{BASE}/{review_new.id}/start-review").status_code == 200

    url = f"{BASE}/review?has_approved_version=true&has_open_version=true"
    data = wf_client.get(url).json()
    assert {q["id"] for q in data["questions"]} == {pending_new.id, review_new.id}
    assert data["total"] == data["new_version"] == 2
    only_open = {
        q["id"]
        for q in wf_client.get(f"{BASE}/review?has_open_version=true").json()[
            "questions"
        ]
    }
    assert only_open == {pending_new.id, review_new.id, plain_open.id}
    closed = {
        q["id"]
        for q in wf_client.get(f"{BASE}/review?has_open_version=false").json()[
            "questions"
        ]
    }
    assert pending_new.id not in closed and plain_open.id not in closed
    bad = wf_client.get(f"{BASE}/review?has_open_version=maybe")
    assert bad.status_code == 422
    assert bad.json()["error_code"] == "questions_has_open_version_invalid"
