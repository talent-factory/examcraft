"""EXAMCRAFT-204: pool and catalog read content from the question versions.

A question with a current approved version (v1) and a differing open version
(v2): the pool sees only v1, the catalog the head version (v2).
"""

import pytest

from models.question_version import QuestionVersion
from tests.review_workflow_support import (
    BASE,
    EDIT,
    REVIEW,
    login,
    make_question,
    make_user,
)

POOL = "/api/v1/exams/approved-questions"


@pytest.fixture()
def world(wf_world):
    return wf_world


@pytest.fixture()
def split_question(wf_db, wf_client, world):
    """Question: approved v1 (Alpha) and open v2 (Beta) that differs everywhere."""
    inst, author, reviewer = world
    q = make_question(
        wf_db,
        inst.id,
        author.id,
        question_text="ALPHATEXT Version eins",
        bloom_level=3,
        ln_level=2,
        quality_tier="A",
        exam_id="exam-alpha",
    )
    q.topic = "Alphathema"
    wf_db.commit()
    login(wf_client, reviewer)
    assert wf_client.post(f"{BASE}/{q.id}/start-review").status_code == 200
    assert wf_client.post(f"{BASE}/{q.id}/approve", json={}).status_code == 200
    login(wf_client, author)
    resp = wf_client.put(
        f"{BASE}/{q.id}/edit",
        json={
            "question_text": "BETATEXT Version zwei",
            "difficulty": "hard",
            "bloom_level": 5,
        },
    )
    assert resp.status_code == 200, resp.text
    v2 = (
        wf_db.query(QuestionVersion)
        .filter(
            QuestionVersion.question_id == q.id, QuestionVersion.version_number == 2
        )
        .one()
    )
    v2.topic = "Betathema"
    v2.question_type = "single_choice"
    v2.ln_level = None
    v2.quality_tier = "C"
    v2.exam_id = "exam-beta"
    wf_db.commit()
    pool_user = make_user(wf_db, inst.id, [EDIT, REVIEW, "create_exams"])
    wf_db.commit()
    return q, reviewer, pool_user


def _ids(client, url, **params):
    resp = client.get(url, params=params)
    assert resp.status_code == 200, resp.text
    return {x["id"] for x in resp.json()["questions"]}


@pytest.mark.parametrize(
    "param,alpha,beta",
    [
        ("search", "ALPHATEXT Version eins", "BETATEXT Version zwei"),
        ("topic", "Alphathema", "Betathema"),
        ("bloom_level", 3, 5),
        ("difficulty", "easy", "hard"),
        ("question_type", "open_ended", "single_choice"),
        ("quality_tier", "A", "C"),
    ],
)
def test_pool_reads_approved_catalog_reads_head(
    wf_client, split_question, param, alpha, beta
):
    q, reviewer, pool_user = split_question
    login(wf_client, pool_user)
    assert q.id in _ids(wf_client, POOL, **{param: alpha})
    assert q.id not in _ids(wf_client, POOL, **{param: beta})
    login(wf_client, reviewer)
    assert q.id in _ids(wf_client, f"{BASE}/review", **{param: beta})
    assert q.id not in _ids(wf_client, f"{BASE}/review", **{param: alpha})


def test_catalog_exam_id_filters_head_version(wf_client, split_question):
    q, reviewer, _ = split_question
    login(wf_client, reviewer)
    assert q.id in _ids(wf_client, f"{BASE}/review", exam_id="exam-beta")
    assert q.id not in _ids(wf_client, f"{BASE}/review", exam_id="exam-alpha")


def test_null_on_head_version_does_not_fall_back_to_approved(wf_client, split_question):
    """v2 has no LN level: the catalog must not report v1's level 2."""
    q, reviewer, pool_user = split_question
    login(wf_client, reviewer)
    assert q.id not in _ids(wf_client, f"{BASE}/review", ln_level=2)
    login(wf_client, pool_user)
    assert q.id in _ids(wf_client, POOL, ln_level=2)


def test_pool_response_shows_approved_content(wf_client, split_question):
    q, _, pool_user = split_question
    login(wf_client, pool_user)
    resp = wf_client.get(POOL, params={"search": "ALPHATEXT Version eins"})
    item = next(x for x in resp.json()["questions"] if x["id"] == q.id)
    assert item["question_text"] == "ALPHATEXT Version eins"
    assert item["topic"] == "Alphathema"
    assert item["difficulty"] == "easy"
    assert item["bloom_level"] == 3


@pytest.mark.parametrize("sort", ["difficulty", "bloom"])
def test_sort_by_version_column_runs(wf_client, split_question, sort):
    _, reviewer, pool_user = split_question
    for user, url in ((pool_user, POOL), (reviewer, f"{BASE}/review")):
        login(wf_client, user)
        assert wf_client.get(url, params={"sort": sort}).status_code == 200


def test_question_without_version_falls_back_to_legacy(wf_db, wf_client, world):
    """Lazily created questions (no version row yet) stay findable."""
    inst, author, reviewer = world
    q = make_question(
        wf_db, inst.id, author.id, status="approved", question_text="LEGACYTEXT"
    )
    wf_db.commit()
    pool_user = make_user(wf_db, inst.id, [EDIT, REVIEW, "create_exams"])
    wf_db.commit()
    login(wf_client, pool_user)
    assert q.id in _ids(wf_client, POOL, search="LEGACYTEXT")
    login(wf_client, reviewer)
    assert q.id in _ids(wf_client, f"{BASE}/review", search="LEGACYTEXT")


def _add_version(db, q, number, status, **kw):
    """Insert a version row directly (content defaults to the question's)."""
    fields = {
        "question_text": q.question_text,
        "question_type": q.question_type,
        "difficulty": q.difficulty,
        "topic": q.topic,
    }
    fields.update(kw)
    v = QuestionVersion(
        question_id=q.id,
        version_number=number,
        review_status=status,
        created_by=q.created_by,
        **fields,
    )
    db.add(v)
    db.flush()
    return v


def _catalog_ids(client, **params):
    return _ids(client, f"{BASE}/review", **params)


def test_catalog_status_filter_uses_head_version(wf_client, split_question):
    """v1 approved, v2 pending: head status is pending, not approved."""
    q, reviewer, _ = split_question
    login(wf_client, reviewer)
    assert q.id in _catalog_ids(wf_client, status="pending")
    assert q.id in _catalog_ids(wf_client, status="edited")
    assert q.id not in _catalog_ids(wf_client, status="approved")


def test_catalog_status_filter_legacy_without_version(wf_db, wf_client, world):
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id, status="edited")
    wf_db.commit()
    login(wf_client, reviewer)
    assert q.id in _catalog_ids(wf_client, status="pending")
    assert q.id in _catalog_ids(wf_client, status="edited")


def test_head_is_latest_when_no_open_and_no_approved(wf_db, wf_client, world):
    """Only rejected/withdrawn versions: catalog shows the newest, pool nothing."""
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id, status="rejected")
    _add_version(wf_db, q, 1, "rejected", question_text="ERSTETEXT eins zwei")
    _add_version(wf_db, q, 2, "withdrawn", question_text="ZWEITETEXT eins zwei")
    wf_db.commit()
    login(wf_client, reviewer)
    assert q.id in _catalog_ids(wf_client, search="ZWEITETEXT")
    assert q.id not in _catalog_ids(wf_client, search="ERSTETEXT")
    assert q.id in _catalog_ids(wf_client, status="withdrawn")
    pool_user = make_user(wf_db, inst.id, [EDIT, REVIEW, "create_exams"])
    wf_db.commit()
    login(wf_client, pool_user)
    assert q.id not in _ids(wf_client, POOL, search="ZWEITETEXT")


def test_head_is_current_approved_not_newest_rejected(wf_db, wf_client, world):
    """v2 approved (current), v3 rejected: head and pool stay on v2; no duplicates."""
    inst, author, reviewer = world
    q = make_question(wf_db, inst.id, author.id, status="approved")
    _add_version(wf_db, q, 1, "approved", question_text="EINSTEXT alt alt alt")
    v2 = _add_version(wf_db, q, 2, "approved", question_text="ZWEITEXT gilt gilt")
    _add_version(wf_db, q, 3, "rejected", question_text="DREITEXT nein nein")
    q.current_approved_version_id = v2.id
    q.question_text = v2.question_text
    wf_db.commit()
    login(wf_client, reviewer)
    resp = wf_client.get(f"{BASE}/review", params={"search": "TEXT"})
    body = resp.json()
    hits = [x["id"] for x in body["questions"] if x["id"] == q.id]
    assert hits == [q.id] and body["total"] >= 1
    assert q.id in _catalog_ids(wf_client, search="ZWEITEXT")
    assert q.id not in _catalog_ids(wf_client, search="DREITEXT")
    pool_user = make_user(wf_db, inst.id, [EDIT, REVIEW, "create_exams"])
    wf_db.commit()
    login(wf_client, pool_user)
    assert q.id in _ids(wf_client, POOL, search="ZWEITEXT")
    assert q.id not in _ids(wf_client, POOL, search="EINSTEXT")


def test_sort_order_follows_version_columns(wf_db, wf_client, world):
    """Legacy and version difficulty are opposite: the version decides."""
    inst, author, reviewer = world
    easy_v = make_question(wf_db, inst.id, author.id, status="approved")
    hard_v = make_question(wf_db, inst.id, author.id, status="approved")
    for q, legacy, vers in ((easy_v, "hard", "easy"), (hard_v, "easy", "hard")):
        q.difficulty = legacy
        v = _add_version(wf_db, q, 1, "approved", difficulty=vers)
        q.current_approved_version_id = v.id
    wf_db.commit()
    pool_user = make_user(wf_db, inst.id, [EDIT, REVIEW, "create_exams"])
    wf_db.commit()
    for user, url in ((pool_user, POOL), (reviewer, f"{BASE}/review")):
        login(wf_client, user)
        resp = wf_client.get(url, params={"sort": "difficulty", "limit": 100})
        order = [x["id"] for x in resp.json()["questions"]]
        assert order.index(easy_v.id) < order.index(hard_v.id), url
