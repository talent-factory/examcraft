"""EXAMCRAFT-194: shared query builder for pool and catalog.

Covers parity of both routes, visibility vs. tenant scope, literal search,
ID search, sorting/paging contract and coded parameter errors.
"""

import json
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from database import get_db
from main import app
from models.auth import Institution, Role, User, UserStatus
from models.exam import Exam, ExamQuestion
from models.question_review import (
    QuestionReview,
    QuestionReviewVisibility,
    ReviewStatus,
)
from services import question_version_service as qvs
from services.question_version_service import create_question
from tests.review_workflow_support import split_content
from utils.auth_utils import get_current_active_user, get_current_user
from models.document import Document
from models.question_review import QuestionSourceDocument
from models.tag import QuestionTag, Tag
from utils.question_query import _parse_ids, escape_like

POOL = "/api/v1/exams/approved-questions"
CATALOG = "/api/v1/questions/review"


@pytest.fixture()
def db(test_engine):
    """Session that removes everything the test committed.

    The test DB is session-scoped and other modules insert fixed IDs, so rows
    left behind here would collide with them.
    """
    session = sessionmaker(bind=test_engine)()
    yield session
    session.rollback()
    institution_ids = [
        i
        for (i,) in session.query(Institution.id).filter(
            Institution.slug.like("ec194-uni-%")
        )
    ]
    if institution_ids:
        exam_ids = [
            i
            for (i,) in session.query(Exam.id).filter(
                Exam.institution_id.in_(institution_ids)
            )
        ]
        question_ids = [
            i
            for (i,) in session.query(QuestionReview.id).filter(
                QuestionReview.institution_id.in_(institution_ids)
            )
        ]
        if exam_ids:
            session.query(ExamQuestion).filter(
                ExamQuestion.exam_id.in_(exam_ids)
            ).delete(synchronize_session=False)
            session.query(Exam).filter(Exam.id.in_(exam_ids)).delete(
                synchronize_session=False
            )
        if question_ids:
            session.query(QuestionReview).filter(
                QuestionReview.id.in_(question_ids)
            ).delete(synchronize_session=False)
        users = session.query(User).filter(User.institution_id.in_(institution_ids))
        for user in users.all():
            user.roles.clear()
        session.flush()
        session.query(Role).filter(Role.name.like("ec194-role-%")).delete(
            synchronize_session=False
        )
        users.delete(synchronize_session=False)
        session.query(Institution).filter(Institution.id.in_(institution_ids)).delete(
            synchronize_session=False
        )
        session.commit()
    session.close()


@pytest.fixture()
def client(db: Session):
    import api.exams as exams_module
    import api.question_review as qr_module

    app.include_router(qr_module.router)
    app.include_router(exams_module.router)

    def override_get_db():
        yield db

    app.dependency_overrides[get_db] = override_get_db
    yield TestClient(app, raise_server_exceptions=True)
    app.dependency_overrides.clear()


def _institution(db, suffix):
    inst = Institution(
        name=f"EC194 Uni {suffix}",
        slug=f"ec194-uni-{suffix}",
        subscription_tier="professional",
        max_users=10,
        max_documents=100,
        max_questions_per_month=1000,
    )
    db.add(inst)
    db.flush()
    return inst


def _user(db, institution_id, suffix, perms=("create_exams",)):
    user = User(
        email=f"ec194user{suffix}@test.com",
        first_name="EC",
        last_name=f"User{suffix}",
        password_hash="dummy_hash",  # pragma: allowlist secret
        institution_id=institution_id,
        status=UserStatus.ACTIVE.value,
    )
    db.add(user)
    db.flush()
    role = Role(
        name=f"ec194-role-{suffix}",
        display_name=f"EC194 {suffix}",
        permissions=json.dumps(list(perms)),
    )
    db.add(role)
    db.flush()
    user.roles.append(role)
    db.flush()
    return user


def _question(db, institution_id, created_by, text="Frage", **kw):
    defaults = dict(
        question_type="open_ended",
        difficulty="easy",
        topic="Thema",
        review_status=ReviewStatus.APPROVED.value,
        visibility=QuestionReviewVisibility.INSTITUTION,
    )
    defaults.update(kw)
    content, rest = split_content({"question_text": text, **defaults})
    return create_question(
        db,
        content=content,
        institution_id=institution_id,
        created_by=created_by,
        **rest,
    )


def _login(client, user):
    client.app.dependency_overrides[get_current_user] = lambda: user
    client.app.dependency_overrides[get_current_active_user] = lambda: user


def _ids(resp):
    assert resp.status_code == 200, resp.text
    return [q["id"] for q in resp.json()["questions"]]


@pytest.fixture()
def world(db, client):
    # The test DB is session-scoped and tests commit, so names must be unique.
    n = uuid.uuid4().hex[:8]
    inst = _institution(db, n)
    owner = _user(db, inst.id, f"owner{n}", ("create_exams",))
    viewer = _user(db, inst.id, f"viewer{n}", ("create_exams",))
    return inst, owner, viewer


# --- escape helper ---------------------------------------------------------


def test_escape_like_escapes_wildcards_and_backslash():
    assert escape_like("100%_a\\b") == "100\\%\\_a\\\\b"


# --- parity: same filter results on both routes ----------------------------


def test_pool_and_catalog_return_same_filter_results(db, client, world):
    inst, owner, viewer = world
    _question(db, inst.id, owner.id, text="Heapsort Laufzeit", difficulty="hard")
    _question(db, inst.id, owner.id, text="Heapsort Aufbau", difficulty="easy")
    _question(db, inst.id, owner.id, text="Quicksort", difficulty="hard")
    db.commit()
    _login(client, viewer)

    for qs in (
        "search=heapsort",
        "difficulty=hard",
        "search=heapsort&difficulty=hard",
        "sort=oldest",
        "sort=difficulty",
        "sort=bloom",
        "limit=25&offset=1",
        "topic=them",
    ):
        pool = client.get(f"{POOL}?{qs}")
        catalog = client.get(f"{CATALOG}?{qs}")
        assert _ids(pool) == _ids(catalog), qs
        assert pool.json()["total"] == catalog.json()["total"], qs


# --- visibility vs tenant scope --------------------------------------------


def test_pool_applies_visibility_catalog_only_tenant(db, client, world):
    inst, owner, viewer = world
    n = uuid.uuid4().hex[:8]
    other_inst = _institution(db, f"other{n}")
    other_owner = _user(db, other_inst.id, f"otherowner{n}")
    private = _question(
        db,
        inst.id,
        owner.id,
        text="privat",
        visibility=QuestionReviewVisibility.PRIVATE,
    )
    shared = _question(db, inst.id, owner.id, text="geteilt")
    foreign = _question(db, other_inst.id, other_owner.id, text="fremd")
    db.commit()
    _login(client, viewer)

    pool_ids = _ids(client.get(POOL))
    catalog_ids = _ids(client.get(CATALOG))

    assert private.id not in pool_ids and shared.id in pool_ids
    assert private.id in catalog_ids and shared.id in catalog_ids
    assert foreign.id not in pool_ids and foreign.id not in catalog_ids


# --- literal search --------------------------------------------------------


@pytest.mark.parametrize("route", [POOL, CATALOG])
def test_search_wildcards_match_literally(db, client, world, route):
    inst, owner, viewer = world
    pct = _question(db, inst.id, owner.id, text="Rabatt 50% heute")
    und = _question(db, inst.id, owner.id, text="snake_case Name")
    plain = _question(db, inst.id, owner.id, text="Rabatt 50 Franken snakeXcase")
    db.commit()
    _login(client, viewer)

    assert _ids(client.get(route, params={"search": "50%"})) == [pct.id]
    assert _ids(client.get(route, params={"search": "snake_case"})) == [und.id]
    # A bare wildcard matches nothing but literal occurrences.
    assert _ids(client.get(route, params={"search": "%"})) == [pct.id]
    assert plain.id not in _ids(client.get(route, params={"search": "_"}))
    assert _ids(client.get(route, params={"search": "\\"})) == []


@pytest.mark.parametrize("route", [POOL, CATALOG])
@pytest.mark.parametrize("fmt", ["#{id}", "{id}"])
def test_search_by_question_id(db, client, world, route, fmt):
    inst, owner, viewer = world
    target = _question(db, inst.id, owner.id, text="Zielfrage")
    _question(db, inst.id, owner.id, text="Andere Frage")
    db.commit()
    _login(client, viewer)

    resp = client.get(route, params={"search": fmt.format(id=target.id)})
    assert _ids(resp) == [target.id]


# --- sorting and paging ----------------------------------------------------


def test_most_and_least_used_sort_with_id_tiebreak(db, client, world):
    inst, owner, viewer = world
    a = _question(db, inst.id, owner.id, text="a")
    b = _question(db, inst.id, owner.id, text="b")
    c = _question(db, inst.id, owner.id, text="c")
    exams = []
    for i in range(2):
        exam = Exam(title=f"E{i}", course="C", status="draft", language="de")
        exam.institution_id = inst.id
        db.add(exam)
        exams.append(exam)
    db.flush()
    # b is used in two exams, c in one, a in none.
    for exam in exams:
        db.add(ExamQuestion(exam_id=exam.id, question_id=b.id, position=1, points=1))
    db.add(ExamQuestion(exam_id=exams[0].id, question_id=c.id, position=2, points=1))
    db.commit()
    _login(client, viewer)

    for route in (POOL, CATALOG):
        most = _ids(client.get(route, params={"sort": "most_used"}))
        least = _ids(client.get(route, params={"sort": "least_used"}))
        assert most[:2] == [b.id, c.id] and most[-1] == a.id
        assert least[0] == a.id and least[-1] == b.id


def test_default_sort_is_newest_and_ties_break_by_id(db, client, world):
    inst, owner, viewer = world
    qs = [_question(db, inst.id, owner.id, text=f"t{i}") for i in range(3)]
    db.commit()
    _login(client, viewer)

    # created_at is identical inside one transaction -> id decides.
    assert _ids(client.get(POOL)) == sorted((q.id for q in qs), reverse=True)
    assert _ids(client.get(POOL, params={"sort": "oldest"})) == sorted(q.id for q in qs)


def test_paging_total_and_offset(db, client, world):
    inst, owner, viewer = world
    for i in range(30):
        _question(db, inst.id, owner.id, text=f"p{i}")
    db.commit()
    _login(client, viewer)

    for route in (POOL, CATALOG):
        first = client.get(route, params={"limit": 25})
        assert len(first.json()["questions"]) == 25
        assert first.json()["total"] == 30
        rest = client.get(route, params={"limit": 25, "offset": 25})
        assert len(rest.json()["questions"]) == 5


# --- catalog only ----------------------------------------------------------


def test_catalog_status_filter_and_counters(db, client, world):
    inst, owner, viewer = world
    pending = _question(db, inst.id, owner.id, review_status=ReviewStatus.PENDING.value)
    approved = _question(db, inst.id, owner.id)
    db.commit()
    _login(client, viewer)

    resp = client.get(CATALOG, params={"status": "pending"})
    assert _ids(resp) == [pending.id]
    body = resp.json()
    assert body["pending"] == 1 and body["approved"] == 1
    assert approved.id not in _ids(resp)


# --- coded parameter errors ------------------------------------------------


@pytest.mark.parametrize("route", [POOL, CATALOG])
@pytest.mark.parametrize(
    "params,code",
    [
        ({"limit": 20}, "questions_limit_invalid"),
        ({"limit": 101}, "questions_limit_invalid"),
        ({"sort": "random"}, "questions_sort_invalid"),
        ({"tag_ids": "abc"}, "exams_tag_ids_invalid"),
        ({"tag_ids": "\u00b2"}, "exams_tag_ids_invalid"),
        ({"document_ids": "abc"}, "questions_document_ids_invalid"),
        ({"document_ids": "\u0663"}, "questions_document_ids_invalid"),
    ],
)
def test_invalid_parameters_return_error_codes(db, client, world, route, params, code):
    _, _, viewer = world
    _login(client, viewer)

    resp = client.get(route, params=params)
    assert resp.status_code == 422
    assert resp.json()["error_code"] == code


def test_catalog_invalid_status_error_code(db, client, world):
    _, _, viewer = world
    _login(client, viewer)

    resp = client.get(CATALOG, params={"status": "bogus"})
    assert resp.status_code == 422
    assert resp.json()["error_code"] == "questions_status_invalid"


def test_catalog_accepts_legacy_edited_status(db, client, world):
    inst, owner, viewer = world
    # A legacy row: status "edited" on the question (create_question would
    # store it as pending), version 1 built from the row.
    edited = qvs.create_question(
        db,
        content={
            "question_text": "Legacy bearbeitet",
            "question_type": "open_ended",
            "difficulty": "easy",
            "topic": "Thema",
        },
        visibility=QuestionReviewVisibility.INSTITUTION,
        institution_id=inst.id,
        created_by=owner.id,
    )
    edited.review_status = ReviewStatus.EDITED.value
    db.flush()
    _question(db, inst.id, owner.id)
    db.commit()
    _login(client, viewer)

    assert _ids(client.get(CATALOG, params={"status": "edited"})) == [edited.id]
    # "withdrawn" is part of the contract but matches nothing yet.
    assert _ids(client.get(CATALOG, params={"status": "withdrawn"})) == []


@pytest.mark.parametrize("route", [POOL, CATALOG])
def test_partially_invalid_document_ids_filter_on_valid_part(db, client, world, route):
    inst, owner, viewer = world
    _question(db, inst.id, owner.id)
    db.commit()
    _login(client, viewer)

    # Valid ID without linked questions -> filter is applied, nothing matches.
    assert _ids(client.get(route, params={"document_ids": "999999,abc"})) == []


# --- review follow-ups: compatibility, archive flags, filters, tiebreak ----


@pytest.mark.parametrize("limit", [25, 50, 100])
@pytest.mark.parametrize("route", [POOL, CATALOG])
def test_all_allowed_limits_and_default_work(db, client, world, route, limit):
    inst, owner, viewer = world
    _question(db, inst.id, owner.id)
    db.commit()
    _login(client, viewer)

    assert client.get(route, params={"limit": limit}).status_code == 200
    assert client.get(route).status_code == 200


def test_existing_pool_client_contract_is_unchanged(db, client, world):
    """QuestionPoolPanel sends limit=50 and sort newest/most_used/difficulty."""
    inst, owner, viewer = world
    q = _question(db, inst.id, owner.id, text="Kompatibel")
    db.commit()
    _login(client, viewer)

    for sort in ("newest", "most_used", "difficulty"):
        resp = client.get(POOL, params={"limit": 50, "sort": sort})
        assert resp.status_code == 200
        body = resp.json()
        assert set(body) == {"total", "questions"}
        item = next(x for x in body["questions"] if x["id"] == q.id)
        assert {"usage_count", "tags", "options", "question_text"} <= set(item)


def test_catalog_archive_flags(db, client, world):
    from datetime import datetime

    inst, owner, viewer = world
    active = _question(db, inst.id, owner.id, text="aktiv")
    archived = _question(db, inst.id, owner.id, text="archiviert")
    archived.archived_at = datetime.utcnow()
    db.commit()
    _login(client, viewer)

    assert _ids(client.get(CATALOG)) == [active.id]
    both = _ids(client.get(CATALOG, params={"include_archived": "true"}))
    assert set(both) == {active.id, archived.id}
    only = _ids(client.get(CATALOG, params={"archived_only": "true"}))
    assert only == [archived.id]
    # The pool never offers archived questions.
    assert archived.id not in _ids(client.get(POOL))


def test_catalog_exam_id_filter(db, client, world):
    inst, owner, viewer = world
    hit = _question(db, inst.id, owner.id, exam_id="rag-exam-1")
    _question(db, inst.id, owner.id, exam_id="rag-exam-2")
    db.commit()
    _login(client, viewer)

    assert _ids(client.get(CATALOG, params={"exam_id": "rag-exam-1"})) == [hit.id]


@pytest.mark.parametrize("route", [POOL, CATALOG])
def test_unused_filter_and_facets_combine_with_and(db, client, world, route):
    inst, owner, viewer = world
    unused_hard = _question(db, inst.id, owner.id, difficulty="hard", bloom_level=3)
    used = _question(db, inst.id, owner.id, difficulty="hard", bloom_level=3)
    unused_easy = _question(db, inst.id, owner.id, difficulty="easy", bloom_level=3)
    exam = Exam(title="E", course="C", status="draft", language="de")
    exam.institution_id = inst.id
    db.add(exam)
    db.flush()
    db.add(ExamQuestion(exam_id=exam.id, question_id=used.id, position=1, points=1))
    db.commit()
    _login(client, viewer)

    assert set(_ids(client.get(route, params={"unused": "true"}))) == {
        unused_hard.id,
        unused_easy.id,
    }
    assert _ids(client.get(route, params={"unused": "true", "difficulty": "hard"})) == [
        unused_hard.id
    ]
    assert set(_ids(client.get(route, params={"bloom_level": 3}))) == {
        unused_hard.id,
        used.id,
        unused_easy.id,
    }


def test_id_search_does_not_leak_foreign_or_private_questions(db, client, world):
    inst, owner, viewer = world
    n = uuid.uuid4().hex[:8]
    other_inst = _institution(db, f"leak{n}")
    other_owner = _user(db, other_inst.id, f"leakowner{n}")
    foreign = _question(db, other_inst.id, other_owner.id)
    private = _question(
        db, inst.id, owner.id, visibility=QuestionReviewVisibility.PRIVATE
    )
    db.commit()
    _login(client, viewer)

    for route in (POOL, CATALOG):
        assert _ids(client.get(route, params={"search": f"#{foreign.id}"})) == []
    assert _ids(client.get(POOL, params={"search": str(private.id)})) == []
    # The catalog has no visibility filter, only the tenant scope.
    assert _ids(client.get(CATALOG, params={"search": str(private.id)})) == [private.id]


def test_overlong_id_search_falls_back_to_text_search(db, client, world):
    inst, owner, viewer = world
    _question(db, inst.id, owner.id)
    db.commit()
    _login(client, viewer)

    for route in (POOL, CATALOG):
        resp = client.get(route, params={"search": "9" * 12})
        assert resp.status_code == 200 and _ids(resp) == []


def test_id_tiebreak_with_identical_created_at_and_paging(db, client, world):
    from datetime import datetime

    inst, owner, viewer = world
    same = datetime(2026, 1, 1, 12, 0, 0)
    qs = [
        _question(db, inst.id, owner.id, text=f"gleich{i}", created_at=same)
        for i in range(30)
    ]
    db.commit()
    _login(client, viewer)
    ids = sorted(q.id for q in qs)

    for route in (POOL, CATALOG):
        assert _ids(client.get(route, params={"sort": "newest"}))[:30] == ids[::-1]
        assert _ids(client.get(route, params={"sort": "oldest"}))[:30] == ids
        # most_used with identical usage: pages must not overlap or leave gaps.
        first = _ids(client.get(route, params={"sort": "most_used", "limit": 25}))
        rest = _ids(
            client.get(route, params={"sort": "most_used", "limit": 25, "offset": 25})
        )
        assert first + rest == ids[::-1]
        resp = client.get(route, params={"offset": 1000})
        assert resp.json()["questions"] == [] and resp.json()["total"] == 30


# --- positive paths: tag/document filters, sort order, limits ---------------


def _tag(db, institution_id, name):
    tag = Tag(name=name, scope="institution", institution_id=institution_id)
    db.add(tag)
    db.flush()
    return tag


def _document(db, institution_id, user_id, name):
    doc = Document(
        filename=name,
        original_filename=name,
        file_path=f"/tmp/{name}",
        file_size=1,
        mime_type="application/pdf",
        institution_id=institution_id,
        user_id=user_id,
    )
    db.add(doc)
    db.flush()
    return doc


@pytest.mark.parametrize("route", [POOL, CATALOG])
def test_tag_filter_returns_only_tagged_questions_without_duplicates(
    db, client, world, route
):
    inst, owner, viewer = world
    both = _question(db, inst.id, owner.id, text="Zwei Tags")
    one = _question(db, inst.id, owner.id, text="Ein Tag")
    _question(db, inst.id, owner.id, text="Kein Tag")
    t1 = _tag(db, inst.id, f"t1-{uuid.uuid4().hex[:6]}")
    t2 = _tag(db, inst.id, f"t2-{uuid.uuid4().hex[:6]}")
    db.add_all(
        [
            QuestionTag(question_id=both.id, tag_id=t1.id),
            QuestionTag(question_id=both.id, tag_id=t2.id),
            QuestionTag(question_id=one.id, tag_id=t2.id),
        ]
    )
    db.commit()
    _login(client, viewer)

    resp = client.get(route, params={"tag_ids": f"{t1.id},{t2.id}"})
    assert sorted(_ids(resp)) == sorted([both.id, one.id])
    assert resp.json()["total"] == 2
    assert _ids(client.get(route, params={"tag_ids": str(t1.id)})) == [both.id]


@pytest.mark.parametrize("route", [POOL, CATALOG])
def test_document_filter_returns_only_linked_questions(db, client, world, route):
    inst, owner, viewer = world
    linked_twice = _question(db, inst.id, owner.id, text="Zwei Dokumente")
    linked_once = _question(db, inst.id, owner.id, text="Ein Dokument")
    _question(db, inst.id, owner.id, text="Kein Dokument")
    d1 = _document(db, inst.id, owner.id, f"d1-{uuid.uuid4().hex[:6]}.pdf")
    d2 = _document(db, inst.id, owner.id, f"d2-{uuid.uuid4().hex[:6]}.pdf")
    db.add_all(
        [
            QuestionSourceDocument(question_id=linked_twice.id, document_id=d1.id),
            QuestionSourceDocument(question_id=linked_twice.id, document_id=d2.id),
            QuestionSourceDocument(question_id=linked_once.id, document_id=d2.id),
        ]
    )
    db.commit()
    _login(client, viewer)

    resp = client.get(route, params={"document_ids": f"{d1.id},{d2.id}"})
    assert sorted(_ids(resp)) == sorted([linked_twice.id, linked_once.id])
    assert resp.json()["total"] == 2
    assert _ids(client.get(route, params={"document_ids": str(d1.id)})) == [
        linked_twice.id
    ]


@pytest.mark.parametrize("route", [POOL, CATALOG])
def test_sort_difficulty_orders_easy_medium_hard_other(db, client, world, route):
    inst, owner, viewer = world
    hard = _question(db, inst.id, owner.id, text="h", difficulty="hard")
    other = _question(db, inst.id, owner.id, text="o", difficulty="expert")
    easy = _question(db, inst.id, owner.id, text="e", difficulty="easy")
    medium = _question(db, inst.id, owner.id, text="m", difficulty="medium")
    db.commit()
    _login(client, viewer)

    ids = _ids(client.get(route, params={"sort": "difficulty"}))
    assert ids == [easy.id, medium.id, hard.id, other.id]


@pytest.mark.parametrize("route", [POOL, CATALOG])
def test_sort_bloom_orders_ascending_with_null_last(db, client, world, route):
    inst, owner, viewer = world
    none = _question(db, inst.id, owner.id, text="n", bloom_level=None)
    four = _question(db, inst.id, owner.id, text="4", bloom_level=4)
    one = _question(db, inst.id, owner.id, text="1", bloom_level=1)
    db.commit()
    _login(client, viewer)

    ids = _ids(client.get(route, params={"sort": "bloom"}))
    assert ids == [one.id, four.id, none.id]


@pytest.mark.parametrize("route", [POOL, CATALOG])
def test_facet_filters_hit_and_miss(db, client, world, route):
    inst, owner, viewer = world
    q = _question(
        db,
        inst.id,
        owner.id,
        text="Facetten",
        question_type="single_choice",
        topic="Algorithmen",
        bloom_level=3,
    )
    _question(db, inst.id, owner.id, text="Andere", topic="Datenbanken")
    db.commit()
    _login(client, viewer)

    assert _ids(client.get(route, params={"topic": "algo"})) == [q.id]
    assert _ids(client.get(route, params={"question_type": "single_choice"})) == [q.id]
    assert _ids(client.get(route, params={"bloom_level": 3})) == [q.id]
    assert _ids(client.get(route, params={"bloom_level": 5})) == []
    # Wildcards in the topic filter are literal, like in the search.
    assert _ids(client.get(route, params={"topic": "%"})) == []


@pytest.mark.parametrize("route", [POOL, CATALOG])
def test_id_search_does_not_bypass_other_filters(db, client, world, route):
    inst, owner, viewer = world
    q = _question(db, inst.id, owner.id, text="Anderer Text", difficulty="easy")
    db.commit()
    _login(client, viewer)

    assert _ids(client.get(route, params={"search": str(q.id)})) == [q.id]
    resp = client.get(route, params={"search": str(q.id), "difficulty": "hard"})
    assert _ids(resp) == []


@pytest.mark.parametrize("route", [POOL, CATALOG])
def test_offset_beyond_supported_range_is_rejected(client, world, route):
    _, _, viewer = world
    _login(client, viewer)

    resp = client.get(route, params={"offset": 9999999999999999999})
    assert resp.status_code == 422


def test_parse_ids_boundaries():
    assert _parse_ids("1,,2") == [1, 2]
    assert _parse_ids(" 3 ") == [3]
    assert _parse_ids("123456789") == [123456789]
    assert _parse_ids("1234567890") == []
    assert _parse_ids("1,abc,3") == [1, 3]
    assert _parse_ids("²,٣") == []
    assert _parse_ids(None) == []
