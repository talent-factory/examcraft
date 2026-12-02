"""EXAMCRAFT-273: ln_level (LN-Stufe) ist über Edit und neue Version änderbar."""

import pytest

from models.question_version import QuestionVersion
from tests.review_workflow_support import BASE, login, make_question

pytestmark = pytest.mark.usefixtures("wf_world")


def _versions(db, qid):
    db.expire_all()
    return (
        db.query(QuestionVersion)
        .filter(QuestionVersion.question_id == qid)
        .order_by(QuestionVersion.version_number)
        .all()
    )


def test_edit_changes_ln_level_of_open_version(wf_db, wf_client, wf_world):
    inst, author, _reviewer = wf_world
    q = make_question(wf_db, inst.id, author.id, ln_level=1)
    wf_db.commit()
    login(wf_client, author)

    resp = wf_client.put(f"{BASE}/{q.id}/edit", json={"ln_level": 3})

    assert resp.status_code == 200, resp.text
    assert resp.json()["ln_level"] == 3
    assert [v.ln_level for v in _versions(wf_db, q.id)] == [3]


def test_edit_ln_level_of_approved_question_creates_new_version(
    wf_db, wf_client, wf_world
):
    inst, author, _reviewer = wf_world
    q = make_question(wf_db, inst.id, author.id, status="approved", ln_level=2)
    wf_db.commit()
    login(wf_client, author)

    resp = wf_client.put(f"{BASE}/{q.id}/edit", json={"ln_level": 4})

    assert resp.status_code == 200, resp.text
    versions = _versions(wf_db, q.id)
    assert [v.ln_level for v in versions] == [2, 4]
    assert versions[-1].review_status == "pending"


def test_new_version_endpoint_accepts_ln_level(wf_db, wf_client, wf_world):
    inst, author, _reviewer = wf_world
    q = make_question(wf_db, inst.id, author.id, status="approved", ln_level=2)
    wf_db.commit()
    login(wf_client, author)

    resp = wf_client.post(f"{BASE}/{q.id}/versions", json={"ln_level": 1})

    assert resp.status_code == 201, resp.text
    assert [v.ln_level for v in _versions(wf_db, q.id)] == [2, 1]


@pytest.mark.parametrize("value", [0, 5, -1])
def test_ln_level_outside_range_is_rejected(wf_db, wf_client, wf_world, value):
    inst, author, _reviewer = wf_world
    q = make_question(wf_db, inst.id, author.id, ln_level=2)
    wf_db.commit()
    login(wf_client, author)

    assert (
        wf_client.put(f"{BASE}/{q.id}/edit", json={"ln_level": value}).status_code
        == 422
    )
    assert (
        wf_client.post(f"{BASE}/{q.id}/versions", json={"ln_level": value}).status_code
        == 422
    )
    assert [v.ln_level for v in _versions(wf_db, q.id)] == [2]
