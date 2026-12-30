"""Tag visibility and ownership across institutions and roles.

One rule for every endpoint: a tag that a person cannot see behaves exactly
like a tag that does not exist (``utils.resource_visibility``).
"""

import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from database import get_db
import main
from main import app
from models.auth import ImpersonationSession, Institution, Role, User, UserStatus
from models.document import Document, DocumentStatus, DocumentVisibility
from models.question_review import ReviewStatus
from models.tag import DocumentPersonalTag, DocumentTag, QuestionTag, Tag
from models.tag_merge_log import TagMergeLog
from services import session_service
from services.question_version_service import create_question
from tasks.question_tasks import _persist_questions
from utils.auth_utils import get_current_user
from utils.resource_visibility import shared_tag_condition, visible_tag_condition

UNKNOWN_ID = 2_000_000_000

ADMIN_PERMISSIONS = [
    "manage_settings",
    "create_questions",
    "edit_questions",
    "questions:read_all",
    "documents:read_all",
]
EDITOR_PERMISSIONS = ["create_questions", "edit_questions"]

#: Everyone except the owner of a personal tag.
OTHERS = ["colleague", "admin", "foreign_admin", "foreign_editor", "superuser"]


@pytest.fixture()
def db(test_engine):
    from tests.db_isolation import isolated_session

    with isolated_session(test_engine) as session:
        yield session


@pytest.fixture()
def world(db):
    """Two institutions with their people, tags, a document and a question."""
    suffix = uuid.uuid4().hex[:8]

    def institution(key):
        row = Institution(
            name=f"Tag Visibility {key} {suffix}",
            slug=f"tag-visibility-{key}-{suffix}",
            subscription_tier="professional",
            max_users=50,
            max_documents=100,
            max_questions_per_month=1000,
        )
        db.add(row)
        db.commit()
        return row

    def role(key, permissions):
        row = Role(
            name=f"tagvis_{key}_{suffix}",
            display_name=key,
            permissions=json.dumps(permissions),
        )
        db.add(row)
        return row

    home, foreign = institution("home"), institution("foreign")
    admin_role = role("admin", ADMIN_PERMISSIONS)
    editor_role = role("editor", EDITOR_PERMISSIONS)

    def user(key, inst, roles=(), superuser=False):
        row = User(
            email=f"tagvis-{key}-{suffix}@example.test",
            zitadel_sub=f"tagvis-{key}-{suffix}",
            first_name="T",
            last_name=key,
            institution_id=inst.id,
            status=UserStatus.ACTIVE.value,
            is_superuser=superuser,
        )
        row.roles.extend(roles)
        db.add(row)
        db.commit()
        return row

    users = {
        "owner": user("owner", home, [editor_role]),
        "colleague": user("colleague", home, [editor_role]),
        "admin": user("admin", home, [admin_role]),
        "foreign_admin": user("foreign-admin", foreign, [admin_role]),
        "foreign_editor": user("foreign-editor", foreign, [editor_role]),
        "superuser": user("superuser", foreign, superuser=True),
    }

    def tag(name, scope="institution", owner="owner", inst=home, **fields):
        row = Tag(
            name=f"{name}-{suffix}",
            scope=scope,
            institution_id=inst.id if scope == "institution" else None,
            created_by=users[owner].id if owner else None,
            **fields,
        )
        db.add(row)
        db.commit()
        return row

    def document(owner="owner", inst=home):
        row = Document(
            filename=f"{suffix}.pdf",
            original_filename=f"{suffix}.pdf",
            file_path=f"/tmp/{suffix}.pdf",
            file_size=1,
            mime_type="application/pdf",
            status=DocumentStatus.COMPLETED,
            user_id=users[owner].id,
            institution_id=inst.id,
            visibility=DocumentVisibility.INSTITUTION,
        )
        db.add(row)
        db.commit()
        return row

    def question(owner="owner", inst=home):
        row = create_question(
            db,
            content={
                "question_text": "Testfrage?",
                "question_type": "open_ended",
                "difficulty": "medium",
                "topic": "Test",
                "language": "de",
            },
            review_status=ReviewStatus.PENDING.value,
            institution_id=inst.id,
            created_by=users[owner].id,
        )
        db.commit()
        return row

    return SimpleNamespace(
        db=db,
        home=home,
        foreign=foreign,
        users=users,
        tag=tag,
        document=document,
        question=question,
        suffix=suffix,
    )


@pytest.fixture()
def client(world):
    import api.documents as documents_module
    import api.question_review as question_review_module
    import api.rag_exams as rag_exams_module
    import api.tags as tags_module

    app.include_router(tags_module.router)
    app.include_router(question_review_module.router)
    app.include_router(documents_module.router)
    app.include_router(rag_exams_module.router)

    def override_get_db():
        yield world.db

    app.dependency_overrides[get_db] = override_get_db
    # A failing response must show up as 500 so that the test can still look at
    # what was stored.
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


@pytest.fixture()
def call(world, client):
    def _call(who, method, path, **kwargs):
        app.dependency_overrides[get_current_user] = lambda: world.users[who]
        response = client.request(method, path, **kwargs)
        world.db.expire_all()
        return response

    return _call


def _answer(response):
    body = response.json() if response.content else {}
    return response.status_code, body.get("error_code"), body.get("detail")


def _state(db, tag_id):
    row = db.query(Tag).filter(Tag.id == tag_id).one_or_none()
    return None if row is None else (row.name, row.is_archived, row.created_by)


WRITES = {
    "rename": ("PATCH", "/api/v1/tags/{id}", {"json": {"name": "changed"}}),
    "archive": ("POST", "/api/v1/tags/{id}/archive", {}),
    "unarchive": ("POST", "/api/v1/tags/{id}/unarchive", {}),
    "delete": ("DELETE", "/api/v1/tags/{id}", {}),
}


def _write(call, who, action, tag_id):
    method, path, kwargs = WRITES[action]
    return call(who, method, path.format(id=tag_id), **kwargs)


# --- Personal tags ----------------------------------------------------------


@pytest.mark.parametrize("who", OTHERS)
@pytest.mark.parametrize("action", list(WRITES))
def test_personal_tag_of_another_person_is_not_found(world, call, who, action):
    archived = action in ("unarchive", "delete")
    tag = world.tag("personal", scope="user", is_archived=archived)
    tag_id, before = tag.id, _state(world.db, tag.id)

    response = _write(call, who, action, tag_id)

    assert _state(world.db, tag_id) == before
    assert _answer(response) == _answer(_write(call, who, action, UNKNOWN_ID))
    assert response.status_code == 404
    assert response.json()["error_code"] == "tags_not_found"


def test_owner_manages_own_personal_tag(world, call):
    tag_id = world.tag("personal", scope="user").id

    renamed = _write(call, "owner", "rename", tag_id)
    assert (renamed.status_code, renamed.json()["name"]) == (200, "changed")
    assert renamed.json()["scope"] == "user"
    assert _write(call, "owner", "archive", tag_id).status_code == 200
    assert _write(call, "owner", "unarchive", tag_id).status_code == 200
    assert _write(call, "owner", "archive", tag_id).status_code == 200
    assert _write(call, "owner", "delete", tag_id).status_code == 204
    assert _state(world.db, tag_id) is None


def test_ownerless_personal_tag_is_not_found(world, call):
    tag_id = world.tag("orphan", scope="user", owner=None).id
    for who in ("owner", "admin", "superuser"):
        assert _write(call, who, "archive", tag_id).status_code == 404


def test_rename_ignores_personal_tags_of_other_people(world, call):
    other = world.tag("taken", scope="user", owner="foreign_editor")
    mine = world.tag("mine", scope="user")
    response = call(
        "owner", "PATCH", f"/api/v1/tags/{mine.id}", json={"name": other.name}
    )
    assert response.status_code == 200


def test_rename_to_own_existing_personal_tag_conflicts(world, call):
    other = world.tag("taken", scope="user")
    mine = world.tag("mine", scope="user")
    response = call(
        "owner", "PATCH", f"/api/v1/tags/{mine.id}", json={"name": other.name}
    )
    assert response.status_code == 409


# --- Institution and global tags --------------------------------------------


@pytest.mark.parametrize("who", ["foreign_admin", "foreign_editor", "superuser"])
@pytest.mark.parametrize("action", list(WRITES))
def test_tag_of_another_institution_is_not_found(world, call, who, action):
    archived = action in ("unarchive", "delete")
    tag = world.tag("institution", is_archived=archived)
    tag_id, before = tag.id, _state(world.db, tag.id)

    response = _write(call, who, action, tag_id)

    assert _state(world.db, tag_id) == before
    assert _answer(response) == _answer(_write(call, who, action, UNKNOWN_ID))
    assert response.status_code == 404


def test_permitted_writes_on_shared_tags_are_unchanged(world, call):
    institution_tag = world.tag("institution").id
    global_tag = world.tag("global", scope="global", owner="superuser").id

    # Visible, but not permitted: 403 as before.
    assert _write(call, "colleague", "archive", institution_tag).status_code == 403
    assert _write(call, "admin", "archive", global_tag).status_code == 403
    # Permitted.
    assert _write(call, "admin", "archive", institution_tag).status_code == 200
    assert _write(call, "owner", "unarchive", institution_tag).status_code == 200
    assert _write(call, "superuser", "archive", global_tag).status_code == 200


# --- Merge ------------------------------------------------------------------


@pytest.mark.parametrize("who", ["admin", "foreign_admin", "superuser"])
@pytest.mark.parametrize("position", ["source", "target"])
@pytest.mark.parametrize("kind", ["personal", "institution"])
def test_merge_with_invisible_tag_is_not_found(world, call, who, position, kind):
    own = world.tag(
        "own",
        owner=who,
        inst=world.home if who == "admin" else world.foreign,
    )
    if kind == "personal":
        hidden = world.tag("hidden", scope="user")
    elif who == "admin":
        hidden = world.tag("hidden", owner="foreign_admin", inst=world.foreign)
    else:
        hidden = world.tag("hidden")
    own_id, hidden_id = own.id, hidden.id
    before = (_state(world.db, own_id), _state(world.db, hidden_id))

    def merge(other_id):
        source, target = (
            (other_id, own_id) if position == "source" else (own_id, other_id)
        )
        return call(
            who,
            "POST",
            "/api/v1/tags/merge",
            json={"source_ids": [source], "target_id": target},
        )

    response = merge(hidden_id)
    assert (_state(world.db, own_id), _state(world.db, hidden_id)) == before
    logs = world.db.query(TagMergeLog).filter(
        TagMergeLog.source_tag_id.in_([own_id, hidden_id])
    )
    assert logs.count() == 0
    assert _answer(response) == _answer(merge(UNKNOWN_ID))
    assert response.status_code == 404


@pytest.mark.parametrize("position", ["source", "target"])
def test_merge_accepts_shared_tags_only(world, call, position):
    """Merge moves question links only, so personal tags cannot take part."""
    personal = world.tag("mine", scope="user", owner="admin").id
    shared = world.tag("shared").id
    source, target = (personal, shared) if position == "source" else (shared, personal)
    response = call(
        "admin",
        "POST",
        "/api/v1/tags/merge",
        json={"source_ids": [source], "target_id": target},
    )
    assert response.status_code == 404
    assert not _state(world.db, source)[1]


# --- Delete -----------------------------------------------------------------


def test_tag_on_a_document_is_not_deleted(world, call):
    document = world.document()
    tag = world.tag("institution", is_archived=True)
    world.db.add(DocumentTag(document_id=document.id, tag_id=tag.id))
    world.db.commit()

    response = _write(call, "admin", "delete", tag.id)

    assert response.status_code == 422
    assert response.json()["error_code"] == "tags_still_in_use"


def test_personal_tag_on_a_document_is_not_deleted(world, call):
    document = world.document()
    tag = world.tag("personal", scope="user", is_archived=True)
    world.db.add(
        DocumentPersonalTag(
            document_id=document.id, tag_id=tag.id, user_id=world.users["owner"].id
        )
    )
    world.db.commit()

    response = _write(call, "owner", "delete", tag.id)

    assert response.status_code == 422
    assert response.json()["error_code"] == "tags_still_in_use"


# --- Lists ------------------------------------------------------------------


def test_lists_contain_visible_tags_only(world, call):
    names = {
        "own": world.tag("own", scope="user").name,
        "other": world.tag("other", scope="user", owner="colleague").name,
        "home": world.tag("home").name,
        "foreign": world.tag("foreign", owner="foreign_admin", inst=world.foreign).name,
        "global": world.tag("global", scope="global", owner=None).name,
    }

    def listed(who, path):
        found = {t["name"] for t in call(who, "GET", path).json()}
        return {key for key, name in names.items() if name in found}

    assert listed("owner", "/api/v1/tags") == {"home", "global"}
    assert listed("superuser", "/api/v1/tags") == {"foreign", "global"}
    assert listed("owner", "/api/v1/documents/tags") == {"own", "home", "global"}
    assert listed("superuser", "/api/v1/documents/tags") == {"foreign", "global"}


# --- Questions --------------------------------------------------------------


@pytest.mark.parametrize("who", ["owner", "admin"])
@pytest.mark.parametrize("bulk", [False, True])
@pytest.mark.parametrize("kind", ["personal", "own_personal", "foreign"])
def test_question_accepts_shared_visible_tags_only(world, call, who, bulk, kind):
    question_id = world.question(owner=who).id
    tag = {
        "personal": lambda: world.tag("p", scope="user", owner="colleague"),
        "own_personal": lambda: world.tag("p", scope="user", owner=who),
        "foreign": lambda: world.tag("f", owner="foreign_admin", inst=world.foreign),
    }[kind]()
    tag_id = tag.id

    def assign(value):
        if bulk:
            return call(
                who,
                "POST",
                "/api/v1/questions/bulk/tags",
                json={"ids": [question_id], "add_tag_ids": [value]},
            )
        return call(
            who,
            "POST",
            f"/api/v1/questions/{question_id}/tags",
            json={"tag_ids": [value]},
        )

    response = assign(tag_id)
    assert _answer(response) == _answer(assign(UNKNOWN_ID))
    assert response.status_code == 422
    assert world.db.query(QuestionTag).filter_by(tag_id=tag_id).count() == 0


# --- Question generation ----------------------------------------------------


@pytest.fixture()
def generation_tags(world):
    """Tag IDs from the view of ``owner``; only home and global may be used."""
    return {
        "home": world.tag("home").id,
        "global": world.tag("global", scope="global", owner=None).id,
        "foreign": world.tag("f", owner="foreign_admin", inst=world.foreign).id,
        "personal": world.tag("p", scope="user", owner="colleague").id,
        "own_personal": world.tag("own", scope="user").id,
    }


def test_generate_endpoint_links_shared_visible_tags_only(world, call, generation_tags):
    service = SimpleNamespace(
        generate_questions=AsyncMock(return_value=[{"question": "Frage?"}])
    )
    with patch.object(main, "get_claude_service", return_value=service):
        response = call(
            "owner",
            "POST",
            "/api/v1/questions/generate",
            json={
                "topic": "Heaps",
                "num_questions": 1,
                "tag_ids": list(generation_tags.values()),
            },
        )

    assert response.status_code == 200
    (question_id,) = response.json()["question_ids"]
    links = world.db.query(QuestionTag).filter_by(question_id=question_id)
    assert {link.tag_id for link in links} == {
        generation_tags["home"],
        generation_tags["global"],
    }


def test_rag_generation_accepts_shared_visible_tags_only(world, call, generation_tags):
    document = world.document()
    document.status = DocumentStatus.PROCESSED
    world.db.commit()
    document_id = document.id

    def generate(tag_id):
        # The check after the tags ends every accepted request early.
        with patch("api.rag_exams._prompts_usable_by", return_value=False):
            return call(
                "owner",
                "POST",
                "/api/v1/rag/generate-exam",
                json={
                    "topic": "Heaps",
                    "document_ids": [document_id],
                    "tag_ids": [tag_id],
                },
            )

    unknown = generate(UNKNOWN_ID)
    assert _answer(unknown)[:2] == (422, "rag_tag_ids_invalid")
    for key in ("foreign", "personal", "own_personal"):
        assert _answer(generate(generation_tags[key])) == _answer(unknown)
    for key in ("home", "global"):
        assert _answer(generate(generation_tags[key]))[1] == "rag_prompt_unavailable"


def test_generation_task_accepts_shared_visible_tags_only(world, generation_tags):
    question = SimpleNamespace(
        question_text="Frage?",
        question_type="open_ended",
        options=None,
        correct_answer="Antwort",
        explanation="Weil.",
        difficulty="medium",
        source_chunks=[],
        source_documents=[],
        confidence_score=0.9,
        bloom_level=2,
    )

    def persist(tag_id):
        return _persist_questions(
            [question],
            exam_id=f"tagvis-{world.suffix}",
            topic="Heaps",
            language="de",
            user_id=world.users["owner"].id,
            institution_id=world.home.id,
            tag_ids=[tag_id],
            db=world.db,
        )

    for key in ("home", "global"):
        (question_id,) = persist(generation_tags[key])
        links = world.db.query(QuestionTag).filter_by(question_id=question_id)
        assert [link.tag_id for link in links] == [generation_tags[key]]
    for key in ("foreign", "personal", "own_personal"):
        with pytest.raises(ValueError, match="Tag-IDs"):
            persist(generation_tags[key])


# --- Documents --------------------------------------------------------------


@pytest.mark.parametrize("who", ["colleague", "admin", "foreign_admin", "superuser"])
def test_document_does_not_accept_invisible_tags(world, call, who):
    foreign = who in ("foreign_admin", "superuser")
    document_id = world.document(
        owner=who, inst=world.foreign if foreign else world.home
    ).id
    tag_id = world.tag("personal", scope="user").id

    def attach(value):
        return call(
            who,
            "POST",
            f"/api/v1/documents/{document_id}/tags",
            json={"tag_ids": [value]},
        )

    response = attach(tag_id)
    assert _answer(response) == _answer(attach(UNKNOWN_ID))
    assert response.status_code == 404


@pytest.mark.parametrize("who", ["colleague", "owner"])
def test_detach_treats_invisible_tag_like_unknown(world, call, who):
    document_id = world.document().id
    tag_id = world.tag("personal", scope="user", owner="admin").id

    def detach(value):
        return call(who, "DELETE", f"/api/v1/documents/{document_id}/tags/{value}")

    response = detach(tag_id)
    assert _answer(response) == _answer(detach(UNKNOWN_ID))
    assert response.status_code == (204 if who == "owner" else 403)


def test_detach_keeps_the_link_of_an_invisible_personal_tag(world, call):
    document_id = world.document().id
    tag_id = world.tag("personal", scope="user", owner="colleague").id
    world.db.add(DocumentTag(document_id=document_id, tag_id=tag_id))
    world.db.commit()
    path = f"/api/v1/documents/{document_id}/tags/{tag_id}"

    assert call("owner", "DELETE", path).status_code == 204
    assert world.db.query(DocumentTag).filter_by(tag_id=tag_id).count() == 1

    # The owner of the tag removes the link and can then delete the tag.
    assert call("colleague", "DELETE", path).status_code == 204
    assert world.db.query(DocumentTag).filter_by(tag_id=tag_id).count() == 0
    assert _write(call, "colleague", "archive", tag_id).status_code == 200
    assert _write(call, "colleague", "delete", tag_id).status_code == 204


def test_archived_own_personal_tag_can_be_detached(world, call):
    document_id = world.document().id
    user_id = world.users["colleague"].id
    tag_id = world.tag("personal", scope="user", owner="colleague", is_archived=True).id
    world.db.add(
        DocumentPersonalTag(document_id=document_id, tag_id=tag_id, user_id=user_id)
    )
    world.db.commit()

    response = call(
        "colleague", "DELETE", f"/api/v1/documents/{document_id}/tags/{tag_id}"
    )

    assert response.status_code == 204
    assert world.db.query(DocumentPersonalTag).filter_by(tag_id=tag_id).count() == 0


def test_shared_link_to_personal_tag_is_shown_to_its_owner_only(world, call):
    """Links from before the separate table for personal assignments."""
    document_id = world.document().id
    personal = world.tag("personal", scope="user")
    shared = world.tag("shared")
    personal_id, personal_name, shared_name = personal.id, personal.name, shared.name
    world.db.add_all(
        [
            DocumentTag(document_id=document_id, tag_id=personal.id),
            DocumentTag(document_id=document_id, tag_id=shared.id),
        ]
    )
    world.db.commit()

    def shown(who):
        one = call(who, "GET", f"/api/v1/documents/{document_id}").json()
        many = call(who, "GET", "/api/v1/documents/").json()["documents"]
        listed = next(d for d in many if d["id"] == document_id)
        assert one["tags"] == listed["tags"]
        return {t["name"] for t in one["tags"]}

    def found(who):
        path = f"/api/v1/documents/?tag_ids={personal_id}"
        return [d["id"] for d in call(who, "GET", path).json()["documents"]]

    assert shown("owner") == {personal_name, shared_name}
    assert shown("colleague") == {shared_name}
    assert found("owner") == [document_id]
    assert found("colleague") == []


# --- Impersonation ----------------------------------------------------------


def test_impersonation_uses_the_visibility_of_the_target(world, client):
    admin, target = world.users["superuser"], world.users["owner"]
    session = ImpersonationSession(
        admin_user_id=admin.id, target_user_id=target.id, reason="support"
    )
    world.db.add(session)
    world.db.commit()
    admin_token, _ = session_service.create_session(world.db, admin.id)
    token, _ = session_service.create_session(
        world.db,
        target.id,
        max_age=session_service.IMPERSONATION_SESSION_MAX_AGE,
        impersonator_id=admin.id,
        impersonation_session_id=session.id,
    )
    tags = {
        "target": world.tag("target", scope="user").id,
        "impersonator": world.tag("admin", scope="user", owner="superuser").id,
        "colleague": world.tag("colleague", scope="user", owner="colleague").id,
    }
    client.cookies.set(session_service.SESSION_COOKIE_NAME, admin_token)
    client.cookies.set(session_service.IMPERSONATION_COOKIE_NAME, token)

    status = {
        key: client.post(f"/api/v1/tags/{tag_id}/archive").status_code
        for key, tag_id in tags.items()
    }

    assert status == {"target": 200, "impersonator": 404, "colleague": 404}


# --- The rule itself --------------------------------------------------------


def test_visibility_rule(world):
    keys = {
        world.tag("own", scope="user").id: "own",
        world.tag("other", scope="user", owner="colleague").id: "other",
        world.tag("orphan", scope="user", owner=None).id: "orphan",
        world.tag("home").id: "home",
        world.tag("foreign", owner="foreign_admin", inst=world.foreign).id: "foreign",
        world.tag("global", scope="global", owner=None).id: "global",
    }
    query = world.db.query(Tag).filter(Tag.id.in_(keys))

    def visible(filtered):
        return {keys[t.id] for t in filtered}

    owner = world.users["owner"]
    assert visible(query.filter(shared_tag_condition(owner.institution_id))) == {
        "home",
        "global",
    }
    assert visible(query.filter(shared_tag_condition(None))) == {"global"}
    assert visible(query.filter(visible_tag_condition(owner))) == {
        "own",
        "home",
        "global",
    }
    # No bypass for superusers.
    assert visible(query.filter(visible_tag_condition(world.users["superuser"]))) == {
        "foreign",
        "global",
    }
