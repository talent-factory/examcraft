"""EXAMCRAFT-189: Review-Workflow der Fragen-Version (Backend).

Echte DB, echte Rechteprüfung (Rollen mit genau den nötigen Permissions).
"""

import importlib.util
import json
import uuid
from datetime import datetime
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from database import get_db
from main import app
from models.auth import Institution, Role, User, UserStatus
from models.exam import Exam, ExamQuestion
from models.question_review import QuestionReview, ReviewComment, ReviewHistory
from models.question_version import QuestionVersion
from utils.auth_utils import get_current_active_user, get_current_user

EDIT = "edit_questions"
REVIEW = "review_questions"
BASE = "/api/v1/questions"


@pytest.fixture()
def wf_db(test_engine):
    session = sessionmaker(bind=test_engine)()
    yield session
    session.close()


@pytest.fixture()
def wf_client(wf_db: Session):
    import api.exams as exams_module
    import api.question_review as qr_module

    app.include_router(qr_module.router)
    app.include_router(exams_module.router)

    def override_get_db():
        yield wf_db

    app.dependency_overrides[get_db] = override_get_db
    yield TestClient(app, raise_server_exceptions=True)
    app.dependency_overrides.clear()


def _sfx() -> str:
    return uuid.uuid4().hex[:8]


def make_institution(db, require_second=False):
    sfx = _sfx()
    inst = Institution(
        name=f"WF Uni {sfx}",
        slug=f"wf-uni-{sfx}",
        subscription_tier="professional",
        max_users=10,
        max_documents=100,
        max_questions_per_month=1000,
        require_second_reviewer=require_second,
    )
    db.add(inst)
    db.flush()
    return inst


def make_user(db, institution_id, perms):
    sfx = _sfx()
    user = User(
        email=f"wf-{sfx}@test.com",
        first_name="WF",
        last_name=sfx,
        password_hash="dummy_hash",  # pragma: allowlist secret
        institution_id=institution_id,
        status=UserStatus.ACTIVE.value,
        is_superuser=False,
    )
    db.add(user)
    db.flush()
    role = Role(
        name=f"wf-role-{sfx}",
        display_name=f"WF {sfx}",
        permissions=json.dumps(perms),
    )
    db.add(role)
    db.flush()
    user.roles.append(role)
    db.flush()
    return user


def make_question(db, institution_id, author_id, status="pending", **kw):
    q = QuestionReview(
        question_text=kw.pop("question_text", "Was ist ein Heap-Speicher?"),
        question_type="open_ended",
        difficulty="easy",
        topic="Speicher",
        review_status=status,
        institution_id=institution_id,
        created_by=author_id,
        **kw,
    )
    db.add(q)
    db.flush()
    return q


def login(client, user):
    client.app.dependency_overrides[get_current_user] = lambda: user
    client.app.dependency_overrides[get_current_active_user] = lambda: user


@pytest.fixture()
def world(wf_db):
    inst = make_institution(wf_db)
    author = make_user(wf_db, inst.id, [EDIT, REVIEW])
    reviewer = make_user(wf_db, inst.id, [EDIT, REVIEW])
    wf_db.commit()
    return inst, author, reviewer


def _versions(db, question_id):
    db.expire_all()
    return (
        db.query(QuestionVersion)
        .filter(QuestionVersion.question_id == question_id)
        .order_by(QuestionVersion.version_number)
        .all()
    )


def _history(db, question_id, action):
    db.expire_all()
    return (
        db.query(ReviewHistory)
        .filter(
            ReviewHistory.question_id == question_id, ReviewHistory.action == action
        )
        .all()
    )


def _approve_flow(client, reviewer, qid):
    login(client, reviewer)
    assert client.post(f"{BASE}/{qid}/start-review").status_code == 200
    resp = client.post(f"{BASE}/{qid}/approve", json={})
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# Umgehung aus EXAMCRAFT-184 Punkt 1
# ---------------------------------------------------------------------------


def test_reject_then_edit_cannot_replace_approved_version(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, q.id)

    # Ablehnen einer genehmigten Frage: keine offene Version, kein A->X.
    login(wf_client, reviewer)
    resp = wf_client.post(f"{BASE}/{q.id}/reject", json={"reason": "falsch"})
    assert resp.status_code == 400
    assert "review_version_not_open" in resp.text

    # Bearbeiten legt eine neue Version an; die genehmigte bleibt unverändert.
    login(wf_client, author)
    resp = wf_client.put(
        f"{BASE}/{q.id}/edit", json={"question_text": "Neuer Wortlaut der Frage"}
    )
    assert resp.status_code == 200, resp.text
    versions = _versions(wf_db, q.id)
    assert [v.review_status for v in versions] == ["approved", "pending"]
    assert versions[0].question_text == "Was ist ein Heap-Speicher?"
    assert versions[1].question_text == "Neuer Wortlaut der Frage"
    wf_db.refresh(q)
    assert q.current_approved_version_id == versions[0].id
    # Legacy-Spalten (Prüfungen, Pool) zeigen weiter den genehmigten Wortlaut.
    assert q.question_text == "Was ist ein Heap-Speicher?"
    assert q.review_status == "approved"
    assert resp.json()["version_number"] == 2
    assert resp.json()["review_status"] == "pending"
    assert _history(wf_db, q.id, "version_created")[0].version_id == versions[1].id


def test_second_edit_changes_open_version_in_place(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, author)
    assert (
        wf_client.put(
            f"{BASE}/{q.id}/edit", json={"question_text": "Erste Änderung der Frage"}
        ).status_code
        == 200
    )
    assert (
        wf_client.put(
            f"{BASE}/{q.id}/edit", json={"question_text": "Zweite Änderung der Frage"}
        ).status_code
        == 200
    )
    versions = _versions(wf_db, q.id)
    assert len(versions) == 1
    assert versions[0].question_text == "Zweite Änderung der Frage"


# ---------------------------------------------------------------------------
# Übergänge
# ---------------------------------------------------------------------------


def test_approve_sets_current_approved_and_reviewer(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    body = _approve_flow(wf_client, reviewer, q.id)
    v = _versions(wf_db, q.id)[0]
    wf_db.refresh(q)
    assert v.review_status == "approved"
    assert v.reviewed_by == reviewer.id
    assert q.current_approved_version_id == v.id
    assert body["current_approved_version_id"] == v.id


def test_reject_requires_reason_and_is_final(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, reviewer)
    resp = wf_client.post(f"{BASE}/{q.id}/reject", json={})
    assert resp.status_code == 400
    assert "review_reason_required" in resp.text
    wf_db.refresh(q)
    assert q.review_status == "pending"
    assert wf_db.query(ReviewComment).filter_by(question_id=q.id).count() == 0

    resp = wf_client.post(f"{BASE}/{q.id}/reject", json={"reason": "Unklar formuliert"})
    assert resp.status_code == 200
    v = _versions(wf_db, q.id)[0]
    assert v.review_status == "rejected"
    comment = wf_db.query(ReviewComment).filter_by(question_id=q.id).one()
    assert comment.version_id == v.id
    assert comment.comment_text == "Unklar formuliert"
    # Der Grund steht nicht im History-Eintrag.
    entry = _history(wf_db, q.id, "rejected")[0]
    assert "Unklar" not in (entry.change_reason or "")
    # X ist Endzustand.
    assert wf_client.post(f"{BASE}/{q.id}/approve", json={}).status_code == 400
    assert wf_client.post(f"{BASE}/{q.id}/start-review").status_code == 400


def test_in_review_edit_by_author_returns_to_pending(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, reviewer)
    assert wf_client.post(f"{BASE}/{q.id}/start-review").status_code == 200
    assert _versions(wf_db, q.id)[0].review_status == "in_review"

    login(wf_client, author)
    resp = wf_client.put(
        f"{BASE}/{q.id}/edit", json={"question_text": "Überarbeitete Frage des Autors"}
    )
    assert resp.status_code == 200
    v = _versions(wf_db, q.id)[0]
    assert v.review_status == "pending"
    assert v.reviewed_by is None and v.reviewed_at is None


def test_reviewer_edit_keeps_review_running(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, reviewer)
    wf_client.post(f"{BASE}/{q.id}/start-review")
    resp = wf_client.put(
        f"{BASE}/{q.id}/edit", json={"question_text": "Korrektur durch den Reviewer"}
    )
    assert resp.status_code == 200
    v = _versions(wf_db, q.id)[0]
    assert v.review_status == "in_review"
    assert v.reviewed_by == reviewer.id


def test_start_review_only_from_pending(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, reviewer)
    assert wf_client.post(f"{BASE}/{q.id}/start-review").status_code == 200
    resp = wf_client.post(f"{BASE}/{q.id}/start-review")
    assert resp.status_code == 400
    assert "review_invalid_status_for_review" in resp.text


# ---------------------------------------------------------------------------
# Vier-Augen
# ---------------------------------------------------------------------------


def test_four_eyes_blocks_author_but_not_reviewer(wf_db, wf_client):
    inst = make_institution(wf_db, require_second=True)
    author = make_user(wf_db, inst.id, [EDIT, REVIEW])
    reviewer = make_user(wf_db, inst.id, [EDIT, REVIEW])
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()

    login(wf_client, author)
    resp = wf_client.post(f"{BASE}/{q.id}/approve", json={})
    assert resp.status_code == 403
    assert "review_four_eyes_principle" in resp.text

    # Die reviewed_by-Sperre entfällt: wer das Review gestartet hat, darf genehmigen.
    login(wf_client, reviewer)
    assert wf_client.post(f"{BASE}/{q.id}/start-review").status_code == 200
    assert wf_client.post(f"{BASE}/{q.id}/approve", json={}).status_code == 200


def test_four_eyes_does_not_block_reject_or_withdraw(wf_db, wf_client):
    inst = make_institution(wf_db, require_second=True)
    author = make_user(wf_db, inst.id, [EDIT, REVIEW])
    reviewer = make_user(wf_db, inst.id, [EDIT, REVIEW])
    q1 = make_question(wf_db, inst.id, author.id)
    q2 = make_question(wf_db, inst.id, author.id)
    wf_db.commit()

    login(wf_client, author)
    assert (
        wf_client.post(
            f"{BASE}/{q1.id}/reject", json={"reason": "zurückgezogen"}
        ).status_code
        == 200
    )
    login(wf_client, reviewer)
    assert wf_client.post(f"{BASE}/{q2.id}/approve", json={}).status_code == 200
    v = _versions(wf_db, q2.id)[0]
    login(wf_client, author)
    resp = wf_client.post(
        f"{BASE}/{q2.id}/versions/{v.id}/withdraw", json={"reason": "veraltet"}
    )
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Zurückziehen
# ---------------------------------------------------------------------------


def test_withdraw_requires_reason_and_approved(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, reviewer)
    wf_client.post(f"{BASE}/{q.id}/start-review")
    v = _versions(wf_db, q.id)[0]
    # pending/in_review kann nicht zurückgezogen werden
    resp = wf_client.post(
        f"{BASE}/{q.id}/versions/{v.id}/withdraw", json={"reason": "x"}
    )
    assert resp.status_code == 400
    assert "review_invalid_status_for_withdraw" in resp.text
    wf_client.post(f"{BASE}/{q.id}/approve", json={})
    resp = wf_client.post(f"{BASE}/{q.id}/versions/{v.id}/withdraw", json={})
    assert resp.status_code == 400
    assert "review_reason_required" in resp.text
    assert _versions(wf_db, q.id)[0].review_status == "approved"


def test_withdraw_current_clears_pointer_without_fallback(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, q.id)
    login(wf_client, author)
    wf_client.put(
        f"{BASE}/{q.id}/edit", json={"question_text": "Zweite Fassung der Frage"}
    )
    _approve_flow(wf_client, reviewer, q.id)
    v1, v2 = _versions(wf_db, q.id)
    wf_db.refresh(q)
    assert q.current_approved_version_id == v2.id

    login(wf_client, reviewer)
    resp = wf_client.post(
        f"{BASE}/{q.id}/versions/{v2.id}/withdraw", json={"reason": "Fehler entdeckt"}
    )
    assert resp.status_code == 200
    wf_db.refresh(q)
    # Kein Fallback auf v1: die Frage verlässt den Pool.
    assert q.current_approved_version_id is None
    assert q.review_status == "rejected"  # Legacy-Spalte kennt withdrawn nicht
    v1, v2 = _versions(wf_db, q.id)
    assert (v1.review_status, v2.review_status) == ("approved", "withdrawn")
    assert _history(wf_db, q.id, "withdrawn")[0].version_id == v2.id
    # W ist Endzustand.
    resp = wf_client.post(
        f"{BASE}/{q.id}/versions/{v2.id}/withdraw", json={"reason": "x"}
    )
    assert resp.status_code == 400


def test_withdraw_older_approved_keeps_current(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, q.id)
    login(wf_client, author)
    wf_client.put(
        f"{BASE}/{q.id}/edit", json={"question_text": "Zweite Fassung der Frage"}
    )
    _approve_flow(wf_client, reviewer, q.id)
    v1, v2 = _versions(wf_db, q.id)
    resp = wf_client.post(
        f"{BASE}/{q.id}/versions/{v1.id}/withdraw", json={"reason": "überholt"}
    )
    assert resp.status_code == 200
    wf_db.refresh(q)
    assert q.current_approved_version_id == v2.id
    assert q.review_status == "approved"


def test_withdrawn_pinned_version_blocks_finalize(wf_db, wf_client, world):
    inst, author, reviewer = world
    exam_user = make_user(wf_db, inst.id, [EDIT, REVIEW, "create_exams"])
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, q.id)
    login(wf_client, author)
    wf_client.put(
        f"{BASE}/{q.id}/edit", json={"question_text": "Zweite Fassung der Frage"}
    )
    _approve_flow(wf_client, reviewer, q.id)
    v1, v2 = _versions(wf_db, q.id)

    exam = Exam(
        title="WF Prüfung",
        institution_id=inst.id,
        created_by=exam_user.id,
        status="draft",
    )
    wf_db.add(exam)
    wf_db.flush()
    wf_db.add(
        ExamQuestion(
            exam_id=exam.id,
            question_id=q.id,
            question_version_id=v1.id,
            position=1,
            points=1.0,
        )
    )
    wf_db.commit()

    login(wf_client, reviewer)
    assert (
        wf_client.post(
            f"{BASE}/{q.id}/versions/{v1.id}/withdraw", json={"reason": "überholt"}
        ).status_code
        == 200
    )
    login(wf_client, exam_user)
    resp = wf_client.post(f"/api/v1/exams/{exam.id}/finalize")
    assert resp.status_code == 400
    assert "exams_pinned_version_withdrawn" in resp.text


# ---------------------------------------------------------------------------
# Wiederherstellen
# ---------------------------------------------------------------------------


def test_restore_copies_old_version_into_new_pending(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, reviewer)
    wf_client.post(f"{BASE}/{q.id}/reject", json={"reason": "schlecht"})
    v1 = _versions(wf_db, q.id)[0]

    login(wf_client, author)
    resp = wf_client.post(f"{BASE}/{q.id}/versions/{v1.id}/restore")
    assert resp.status_code == 201, resp.text
    v1, v2 = _versions(wf_db, q.id)
    assert v1.review_status == "rejected"  # unverändert
    assert v2.review_status == "pending"
    assert v2.question_text == v1.question_text
    entry = _history(wf_db, q.id, "version_restored")[0]
    assert entry.version_id == v2.id
    assert entry.changed_fields["restored_from_version"] == 1

    # Bereits eine offene Version: 409.
    resp = wf_client.post(f"{BASE}/{q.id}/versions/{v1.id}/restore")
    assert resp.status_code == 409
    assert "review_open_version_exists" in resp.text


def test_restore_blocked_for_archived_question(wf_db, wf_client, world):
    from services import question_version_service as svc

    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id, status="rejected")
    svc.ensure_first_version(wf_db, q)
    wf_db.commit()
    v1 = _versions(wf_db, q.id)[0]
    login(wf_client, reviewer)
    assert wf_client.post(f"{BASE}/{q.id}/archive", json={}).status_code == 200
    login(wf_client, author)
    resp = wf_client.post(f"{BASE}/{q.id}/versions/{v1.id}/restore")
    assert resp.status_code == 409
    assert "review_question_archived_locked" in resp.text
    assert len(_versions(wf_db, q.id)) == 1


def test_restore_unknown_version_404(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, author)
    resp = wf_client.post(f"{BASE}/{q.id}/versions/999999999/restore")
    assert resp.status_code == 404
    assert "review_version_not_found" in resp.text


def test_restore_after_withdraw_needs_new_approval(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, q.id)
    v1 = _versions(wf_db, q.id)[0]
    wf_client.post(f"{BASE}/{q.id}/versions/{v1.id}/withdraw", json={"reason": "weg"})
    login(wf_client, author)
    resp = wf_client.post(f"{BASE}/{q.id}/versions/{v1.id}/restore")
    assert resp.status_code == 201
    wf_db.refresh(q)
    assert q.current_approved_version_id is None
    assert resp.json()["review_status"] == "pending"


# ---------------------------------------------------------------------------
# Kopf-Metadaten, Rechte, Queue
# ---------------------------------------------------------------------------


def test_visibility_change_is_metadata_without_new_version(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, q.id)
    login(wf_client, author)
    resp = wf_client.put(f"{BASE}/{q.id}/edit", json={"visibility": "private"})
    assert resp.status_code == 200, resp.text
    assert len(_versions(wf_db, q.id)) == 1
    entry = _history(wf_db, q.id, "metadata_changed")[0]
    assert entry.version_id is None
    assert entry.changed_fields["visibility"]["new"] == "private"


def test_archive_and_unarchive_history_actions(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, reviewer)
    assert (
        wf_client.post(f"{BASE}/{q.id}/archive", json={"reason": "alt"}).status_code
        == 200
    )
    assert wf_client.post(f"{BASE}/{q.id}/restore").status_code == 200
    assert _history(wf_db, q.id, "archived")[0].version_id is None
    assert _history(wf_db, q.id, "unarchived")[0].version_id is None


def test_permissions_edit_vs_review(wf_db, wf_client):
    inst = make_institution(wf_db)
    editor = make_user(wf_db, inst.id, [EDIT])
    reviewer_only = make_user(wf_db, inst.id, [REVIEW])
    q = make_question(wf_db, inst.id, editor.id)
    wf_db.commit()

    login(wf_client, editor)
    assert wf_client.post(f"{BASE}/{q.id}/start-review").status_code == 403
    assert wf_client.post(f"{BASE}/{q.id}/approve", json={}).status_code == 403
    assert wf_client.post(f"{BASE}/{q.id}/archive", json={}).status_code == 403
    assert (
        wf_client.put(f"{BASE}/{q.id}/edit", json={"difficulty": "hard"}).status_code
        == 200
    )

    login(wf_client, reviewer_only)
    assert (
        wf_client.put(f"{BASE}/{q.id}/edit", json={"difficulty": "easy"}).status_code
        == 403
    )
    assert wf_client.post(f"{BASE}/{q.id}/versions", json={}).status_code == 403
    v = _versions(wf_db, q.id)[0]
    assert wf_client.post(f"{BASE}/{q.id}/versions/{v.id}/restore").status_code == 403
    assert wf_client.post(f"{BASE}/{q.id}/start-review").status_code == 200


def test_queue_filters_by_head_version_status(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, q.id)
    login(wf_client, author)
    wf_client.put(
        f"{BASE}/{q.id}/edit", json={"question_text": "Neue Fassung wartet auf Review"}
    )

    login(wf_client, reviewer)
    pending = wf_client.get(f"{BASE}/review", params={"status": "pending"}).json()
    assert q.id in {x["id"] for x in pending["questions"]}
    approved = wf_client.get(f"{BASE}/review", params={"status": "approved"}).json()
    assert q.id not in {x["id"] for x in approved["questions"]}
    item = next(x for x in pending["questions"] if x["id"] == q.id)
    assert item["version_number"] == 2
    assert item["question_text"] == "Neue Fassung wartet auf Review"
    assert item["current_approved_version_id"] is not None


def test_versions_list_and_new_version_endpoint(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id, status="approved")
    wf_db.commit()
    login(wf_client, author)
    resp = wf_client.post(f"{BASE}/{q.id}/versions", json={"difficulty": "hard"})
    assert resp.status_code == 201, resp.text
    assert wf_client.post(f"{BASE}/{q.id}/versions", json={}).status_code == 409
    listing = wf_client.get(f"{BASE}/{q.id}/versions").json()
    # EXAMCRAFT-201: absteigend nach Versionsnummer
    assert [v["version_number"] for v in listing] == [2, 1]
    assert listing[1]["is_current_approved"] is True
    assert listing[0]["is_open"] is True
    assert listing[0]["difficulty"] == "hard"
    # Legacy-Frage ohne Version: Version 1 entstand lazy aus den Altspalten und
    # wurde als genehmigt übernommen.
    wf_db.refresh(q)
    assert q.current_approved_version_id == _versions(wf_db, q.id)[0].id


def test_audit_log_contains_field_names_only(wf_db, wf_client, world):
    from models.auth import AuditLog

    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, reviewer)
    wf_client.post(f"{BASE}/{q.id}/reject", json={"reason": "GEHEIMER-GRUND-XYZ"})
    wf_db.expire_all()
    rows = (
        wf_db.query(AuditLog)
        .filter(AuditLog.resource_id == str(q.id), AuditLog.action == "reject_question")
        .all()
    )
    assert rows
    assert all(
        "GEHEIMER-GRUND-XYZ" not in json.dumps(r.additional_data or {}) for r in rows
    )


# ---------------------------------------------------------------------------
# Migration ec189
# ---------------------------------------------------------------------------

_MIG = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "2026_11_23_ec189_review_workflow.py"
)


def test_migration_backfills_current_approved_and_clears_pending_reviewer(wf_db):
    spec = importlib.util.spec_from_file_location("ec189_review_workflow", _MIG)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert len(migration.revision) <= 32

    inst = make_institution(wf_db)
    user = make_user(wf_db, inst.id, [REVIEW])
    appr = make_question(wf_db, inst.id, user.id, status="approved")
    pend = make_question(wf_db, inst.id, user.id, status="pending")
    wf_db.flush()
    conn = wf_db.connection()
    with Operations.context(MigrationContext.configure(conn)):
        migration.downgrade()

    ins = text(
        "INSERT INTO question_versions (question_id, version_number, question_text,"
        " question_type, difficulty, topic, review_status, reviewed_by, reviewed_at)"
        " VALUES (:q, 1, 'x', 'open_ended', 'easy', 'T', :s, :u, :t) RETURNING id"
    )
    appr_v = conn.execute(
        ins, {"q": appr.id, "s": "approved", "u": user.id, "t": datetime.utcnow()}
    ).scalar()
    pend_v = conn.execute(
        ins, {"q": pend.id, "s": "pending", "u": user.id, "t": datetime.utcnow()}
    ).scalar()

    with Operations.context(MigrationContext.configure(conn)):
        migration.upgrade()

    assert (
        conn.execute(
            text(
                "SELECT current_approved_version_id FROM question_reviews WHERE id=:i"
            ),
            {"i": appr.id},
        ).scalar()
        == appr_v
    )
    assert (
        conn.execute(
            text(
                "SELECT current_approved_version_id FROM question_reviews WHERE id=:i"
            ),
            {"i": pend.id},
        ).scalar()
        is None
    )
    row = conn.execute(
        text("SELECT reviewed_by, reviewed_at FROM question_versions WHERE id=:i"),
        {"i": pend_v},
    ).one()
    assert row.reviewed_by is None and row.reviewed_at is None
    keep = conn.execute(
        text("SELECT reviewed_by FROM question_versions WHERE id=:i"), {"i": appr_v}
    ).scalar()
    assert keep == user.id
    wf_db.rollback()


# ---------------------------------------------------------------------------
# Review-Runde 1: zusätzliche Fälle
# ---------------------------------------------------------------------------


def _edit_as(client, user, qid, text_):
    login(client, user)
    resp = client.put(f"{BASE}/{qid}/edit", json={"question_text": text_})
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("start_review", [False, True])
def test_rejecting_new_version_keeps_old_approval(
    wf_db, wf_client, world, start_review
):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, q.id)
    _edit_as(wf_client, author, q.id, "Zweite Fassung der Frage")
    login(wf_client, reviewer)
    if start_review:
        assert wf_client.post(f"{BASE}/{q.id}/start-review").status_code == 200
    resp = wf_client.post(f"{BASE}/{q.id}/reject", json={"reason": "schlechter"})
    assert resp.status_code == 200
    v1, v2 = _versions(wf_db, q.id)
    wf_db.refresh(q)
    assert (v1.review_status, v2.review_status) == ("approved", "rejected")
    assert q.current_approved_version_id == v1.id
    assert q.review_status == "approved"
    assert q.question_text == v1.question_text
    approved = wf_client.get(f"{BASE}/review", params={"status": "approved"}).json()
    assert q.id in {x["id"] for x in approved["questions"]}


def test_four_eyes_is_about_version_author_not_question_creator(wf_db, wf_client):
    inst = make_institution(wf_db, require_second=True)
    creator = make_user(wf_db, inst.id, [EDIT, REVIEW])
    editor = make_user(wf_db, inst.id, [EDIT, REVIEW])
    q = make_question(wf_db, inst.id, creator.id)
    wf_db.commit()
    login(wf_client, editor)
    assert wf_client.post(f"{BASE}/{q.id}/approve", json={}).status_code == 200
    _edit_as(wf_client, editor, q.id, "Fassung zwei vom Editor")  # Autor v2 = editor

    login(wf_client, editor)
    assert wf_client.post(f"{BASE}/{q.id}/approve", json={}).status_code == 403
    # Der Ersteller der Frage ist nicht Autor von v2 und darf genehmigen.
    login(wf_client, creator)
    assert wf_client.post(f"{BASE}/{q.id}/approve", json={}).status_code == 200


def test_self_approval_allowed_without_second_reviewer(wf_db, wf_client, world):
    inst, author, _ = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, author)
    assert wf_client.post(f"{BASE}/{q.id}/approve", json={}).status_code == 200


def test_withdraw_current_with_open_version_keeps_open_head(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, q.id)
    _edit_as(wf_client, author, q.id, "Zweite Fassung der Frage")
    v1 = _versions(wf_db, q.id)[0]
    login(wf_client, reviewer)
    resp = wf_client.post(
        f"{BASE}/{q.id}/versions/{v1.id}/withdraw", json={"reason": "überholt"}
    )
    assert resp.status_code == 200
    wf_db.refresh(q)
    assert q.current_approved_version_id is None
    assert resp.json()["version_number"] == 2
    assert resp.json()["review_status"] == "pending"
    assert q.review_status == "pending"  # Legacy folgt der neuesten Version
    resp = wf_client.post(f"{BASE}/{q.id}/approve", json={})
    assert resp.status_code == 200
    wf_db.refresh(q)
    assert q.current_approved_version_id == _versions(wf_db, q.id)[1].id


def test_foreign_version_id_is_404_and_untouched(wf_db, wf_client, world):
    inst, author, reviewer = world
    qa = make_question(wf_db, inst.id, author.id)
    qb = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, qb.id)
    vb = _versions(wf_db, qb.id)[0]
    login(wf_client, reviewer)
    resp = wf_client.post(
        f"{BASE}/{qa.id}/versions/{vb.id}/withdraw", json={"reason": "x"}
    )
    assert resp.status_code == 404
    assert "review_version_not_found" in resp.text
    resp = wf_client.post(f"{BASE}/{qa.id}/versions/{vb.id}/restore")
    assert resp.status_code == 404
    assert _versions(wf_db, qb.id)[0].review_status == "approved"
    assert len(_versions(wf_db, qb.id)) == 1


def test_noop_edit_creates_no_version(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, q.id)
    login(wf_client, author)
    resp = wf_client.put(
        f"{BASE}/{q.id}/edit", json={"question_text": "Was ist ein Heap-Speicher?"}
    )
    assert resp.status_code == 200
    assert len(_versions(wf_db, q.id)) == 1
    assert not _history(wf_db, q.id, "version_created")
    assert not _history(wf_db, q.id, "edited")


def test_whitespace_reason_rejected_and_comment_fallback(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, reviewer)
    resp = wf_client.post(f"{BASE}/{q.id}/reject", json={"reason": "   "})
    assert resp.status_code == 400
    assert "review_reason_required" in resp.text
    resp = wf_client.post(
        f"{BASE}/{q.id}/reject", json={"comment": "Grund im Kommentar"}
    )
    assert resp.status_code == 200
    assert wf_db.query(ReviewComment).filter_by(
        question_id=q.id
    ).one().comment_text == ("Grund im Kommentar")


def test_audit_log_has_only_field_names_for_all_actions(wf_db, wf_client, world):
    from models.auth import AuditLog

    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, author)
    wf_client.put(
        f"{BASE}/{q.id}/edit",
        json={"question_text": "GEHEIMER-TEXT-XYZ", "visibility": "private"},
    )
    login(wf_client, reviewer)
    wf_client.post(f"{BASE}/{q.id}/approve", json={"comment": "GEHEIMER-KOMMENTAR"})
    v = _versions(wf_db, q.id)[0]
    wf_client.post(
        f"{BASE}/{q.id}/versions/{v.id}/withdraw", json={"reason": "GEHEIMER-GRUND"}
    )
    wf_db.expire_all()
    rows = (
        wf_db.query(AuditLog)
        .filter(
            AuditLog.resource_id == str(q.id),
            AuditLog.action.in_(
                ["edit_question", "approve_question", "withdraw_question"]
            ),
        )
        .all()
    )

    def _data(row):
        raw = row.additional_data
        return json.loads(raw) if isinstance(raw, str) else raw

    by_action = {r.action: _data(r) for r in rows}
    assert set(by_action) == {"edit_question", "approve_question", "withdraw_question"}
    assert by_action["edit_question"] == {
        "changed_fields": ["question_text", "visibility"]
    }
    assert not by_action["approve_question"]
    assert not by_action["withdraw_question"]
    assert "GEHEIM" not in json.dumps([r.additional_data for r in rows])


def test_finalize_allows_older_approved_pinned_version(wf_db, wf_client, world):
    inst, author, reviewer = world
    exam_user = make_user(wf_db, inst.id, [EDIT, REVIEW, "create_exams"])
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, q.id)
    _edit_as(wf_client, author, q.id, "Zweite Fassung der Frage")
    _approve_flow(wf_client, reviewer, q.id)
    v1 = _versions(wf_db, q.id)[0]  # älter, aber weiter approved
    exam = Exam(
        title="WF Prüfung 2",
        institution_id=inst.id,
        created_by=exam_user.id,
        status="draft",
    )
    wf_db.add(exam)
    wf_db.flush()
    wf_db.add(
        ExamQuestion(
            exam_id=exam.id,
            question_id=q.id,
            question_version_id=v1.id,
            position=1,
            points=1.0,
        )
    )
    wf_db.commit()
    login(wf_client, exam_user)
    resp = wf_client.post(f"/api/v1/exams/{exam.id}/finalize")
    assert resp.status_code == 200, resp.text


def test_four_eyes_counts_editors_as_authors(wf_db, wf_client):
    inst = make_institution(wf_db, require_second=True)
    author = make_user(wf_db, inst.id, [EDIT, REVIEW])
    reviewer = make_user(wf_db, inst.id, [EDIT, REVIEW])
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, reviewer)
    assert wf_client.post(f"{BASE}/{q.id}/start-review").status_code == 200
    # Der Reviewer schreibt den Inhalt um: er gilt danach als Autor.
    resp = wf_client.put(
        f"{BASE}/{q.id}/edit", json={"question_text": "Vom Reviewer umgeschrieben"}
    )
    assert resp.status_code == 200
    resp = wf_client.post(f"{BASE}/{q.id}/approve", json={})
    assert resp.status_code == 403
    assert "review_four_eyes_principle" in resp.text
    # Der ursprüngliche Autor bleibt ausgeschlossen, eine dritte Person darf.
    login(wf_client, author)
    assert wf_client.post(f"{BASE}/{q.id}/approve", json={}).status_code == 403
    third = make_user(wf_db, inst.id, [EDIT, REVIEW])
    wf_db.commit()
    login(wf_client, third)
    assert wf_client.post(f"{BASE}/{q.id}/approve", json={}).status_code == 200


def test_queue_difficulty_filter_uses_head_version(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, q.id)
    login(wf_client, author)
    assert (
        wf_client.put(f"{BASE}/{q.id}/edit", json={"difficulty": "hard"}).status_code
        == 200
    )
    login(wf_client, reviewer)
    hard = wf_client.get(f"{BASE}/review", params={"difficulty": "hard"}).json()
    easy = wf_client.get(f"{BASE}/review", params={"difficulty": "easy"}).json()
    assert q.id in {x["id"] for x in hard["questions"]}
    assert q.id not in {x["id"] for x in easy["questions"]}


def test_metadata_history_uses_head_status(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, q.id)
    _edit_as(wf_client, author, q.id, "Zweite Fassung der Frage")
    login(wf_client, author)
    assert (
        wf_client.put(f"{BASE}/{q.id}/edit", json={"visibility": "private"}).status_code
        == 200
    )
    entry = _history(wf_db, q.id, "metadata_changed")[0]
    assert entry.new_status == "pending"  # Head ist v2, nicht die genehmigte v1


@pytest.mark.parametrize("via", ["copy", "restore"])
def test_four_eyes_follows_copy_and_restore_origin(wf_db, wf_client, via):
    inst = make_institution(wf_db, require_second=True)
    author = make_user(wf_db, inst.id, [EDIT, REVIEW])
    copier = make_user(wf_db, inst.id, [EDIT])
    reviewer = make_user(wf_db, inst.id, [EDIT, REVIEW])
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    login(wf_client, reviewer)
    wf_client.post(f"{BASE}/{q.id}/reject", json={"reason": "abgelehnt"})
    v1 = _versions(wf_db, q.id)[0]

    login(wf_client, copier)
    if via == "copy":
        resp = wf_client.post(f"{BASE}/{q.id}/versions", json={})
    else:
        resp = wf_client.post(f"{BASE}/{q.id}/versions/{v1.id}/restore")
    assert resp.status_code == 201, resp.text

    # Der Autor der Quelle darf die Kopie nicht genehmigen, obwohl ein anderer klickte.
    login(wf_client, author)
    resp = wf_client.post(f"{BASE}/{q.id}/approve", json={})
    assert resp.status_code == 403
    assert "review_four_eyes_principle" in resp.text
    login(wf_client, reviewer)
    assert wf_client.post(f"{BASE}/{q.id}/approve", json={}).status_code == 200


def test_catalog_head_view_vs_pool_legacy_view(wf_db, wf_client, world):
    """Katalog (Queue) filtert/sucht auf der Head-Version, der Pool auf der
    genehmigten Version (Legacy-Spiegel)."""
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, q.id)
    login(wf_client, author)
    resp = wf_client.put(
        f"{BASE}/{q.id}/edit",
        json={"question_text": "Neuer Wortlaut SUCHBEGRIFF", "bloom_level": 5},
    )
    assert resp.status_code == 200, resp.text

    login(wf_client, reviewer)
    hit = wf_client.get(f"{BASE}/review", params={"search": "SUCHBEGRIFF"}).json()
    assert q.id in {x["id"] for x in hit["questions"]}
    hit = wf_client.get(f"{BASE}/review", params={"bloom_level": 5}).json()
    assert q.id in {x["id"] for x in hit["questions"]}

    pool_user = make_user(wf_db, inst.id, [EDIT, REVIEW, "create_exams"])
    wf_db.commit()
    login(wf_client, pool_user)
    pool = wf_client.get(
        "/api/v1/exams/approved-questions", params={"search": "SUCHBEGRIFF"}
    )
    assert pool.status_code == 200
    assert q.id not in {x["id"] for x in pool.json()["questions"]}
