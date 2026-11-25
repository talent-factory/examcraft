"""EXAMCRAFT-184: Genehmigte Fragen bleiben bei Tags und Metadaten pflegbar.

Die Sperre hängt an der Version, nicht am Frageninhalt: Inhaltsänderungen legen
eine neue Version an, Tags, Sichtbarkeit und Archivierung wirken auf die Frage
und lassen die genehmigte Version unverändert.
"""

import uuid

from models.question_review import QuestionReview
from models.question_version import QuestionVersion
from models.tag import QuestionTag, Tag

from tests.review_workflow_support import BASE, login, make_question
from tests.test_ec189_review_workflow import _approve_flow, _history, _versions


def _tag(db, inst):
    tag = Tag(
        name=f"t{uuid.uuid4().hex[:8]}", scope="institution", institution_id=inst.id
    )
    db.add(tag)
    db.commit()
    return tag


def _approved(wf_db, wf_client, inst, author, reviewer):
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, q.id)
    return q


def test_tags_on_approved_question_keep_version_untouched(wf_db, wf_client, wf_world):
    inst, author, reviewer = wf_world
    q = _approved(wf_db, wf_client, inst, author, reviewer)
    tag = _tag(wf_db, inst)
    approved_id = _versions(wf_db, q.id)[0].id

    login(wf_client, author)
    resp = wf_client.post(f"{BASE}/{q.id}/tags", json={"tag_ids": [tag.id]})
    assert resp.status_code == 200, resp.text
    assert [t["id"] for t in resp.json()["tags"]] == [tag.id]

    versions = _versions(wf_db, q.id)
    assert [(v.id, v.review_status) for v in versions] == [(approved_id, "approved")]
    wf_db.refresh(q)
    assert q.current_approved_version_id == approved_id
    assert q.review_status == "approved"
    entry = _history(wf_db, q.id, "metadata_changed")[0]
    assert entry.version_id is None
    assert entry.changed_fields["tags"]["new"] == [tag.id]

    resp = wf_client.delete(f"{BASE}/{q.id}/tags/{tag.id}")
    assert resp.status_code == 200, resp.text
    assert wf_db.query(QuestionTag).filter_by(question_id=q.id).count() == 0
    assert len(_versions(wf_db, q.id)) == 1


def test_bulk_tags_on_approved_question_creates_no_version(wf_db, wf_client, wf_world):
    inst, author, reviewer = wf_world
    q = _approved(wf_db, wf_client, inst, author, reviewer)
    tag = _tag(wf_db, inst)

    login(wf_client, author)
    resp = wf_client.post(
        f"{BASE}/bulk/tags", json={"ids": [q.id], "add_tag_ids": [tag.id]}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["blocked"] == []
    assert len(_versions(wf_db, q.id)) == 1
    assert wf_db.query(QuestionTag).filter_by(question_id=q.id).count() == 1


def test_archive_approved_question_keeps_approved_version(wf_db, wf_client, wf_world):
    inst, author, reviewer = wf_world
    q = _approved(wf_db, wf_client, inst, author, reviewer)
    login(wf_client, author)
    resp = wf_client.post(f"{BASE}/{q.id}/archive", json={"reason": "veraltet"})
    assert resp.status_code == 200, resp.text
    versions = _versions(wf_db, q.id)
    assert [v.review_status for v in versions] == ["approved"]
    wf_db.refresh(q)
    assert q.current_approved_version_id == versions[0].id
    assert q.archived_at is not None
    assert q.review_status == "approved"
    assert _history(wf_db, q.id, "archived")[0].version_id is None


def test_content_edit_of_approved_question_never_mutates_approved_version(
    wf_db, wf_client, wf_world
):
    inst, author, reviewer = wf_world
    q = _approved(wf_db, wf_client, inst, author, reviewer)
    original = _versions(wf_db, q.id)[0].question_text

    login(wf_client, author)
    resp = wf_client.put(
        f"{BASE}/{q.id}/edit", json={"question_text": "Völlig neuer Fragetext hier"}
    )
    assert resp.status_code == 200, resp.text
    # Zweite Bearbeitung ändert die offene Version, nicht die genehmigte.
    resp = wf_client.put(
        f"{BASE}/{q.id}/edit", json={"question_text": "Nochmals anderer Fragetext"}
    )
    assert resp.status_code == 200, resp.text

    approved, pending = _versions(wf_db, q.id)
    assert (approved.review_status, approved.question_text) == ("approved", original)
    assert pending.review_status == "pending"
    assert wf_db.query(QuestionVersion).filter_by(question_id=q.id).count() == 2
    assert wf_db.get(QuestionReview, q.id).question_text == original


def test_content_and_visibility_in_one_edit_split_cleanly(wf_db, wf_client, wf_world):
    inst, author, reviewer = wf_world
    q = _approved(wf_db, wf_client, inst, author, reviewer)
    approved = _versions(wf_db, q.id)[0]
    original = approved.question_text

    login(wf_client, author)
    resp = wf_client.put(
        f"{BASE}/{q.id}/edit",
        json={
            "question_text": "Gemischte Änderung des Fragetexts",
            "visibility": "private",
        },
    )
    assert resp.status_code == 200, resp.text

    first, second = _versions(wf_db, q.id)
    assert (first.review_status, first.question_text) == ("approved", original)
    assert second.review_status == "pending"
    assert len(_history(wf_db, q.id, "metadata_changed")) == 1
    wf_db.refresh(q)
    assert q.current_approved_version_id == first.id


def test_tags_keep_in_review_version_in_review(wf_db, wf_client, wf_world):
    inst, author, reviewer = wf_world
    q = make_question(wf_db, inst.id, author.id)
    tag = _tag(wf_db, inst)
    wf_db.commit()
    login(wf_client, reviewer)
    assert wf_client.post(f"{BASE}/{q.id}/start-review").status_code == 200

    login(wf_client, author)
    resp = wf_client.post(f"{BASE}/{q.id}/tags", json={"tag_ids": [tag.id]})
    assert resp.status_code == 200, resp.text
    assert [v.review_status for v in _versions(wf_db, q.id)] == ["in_review"]
