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
from models.question_review import QuestionReview, ReviewStatus
from models.tag import DocumentPersonalTag, DocumentTag, QuestionTag, Tag
from models.tag_merge_log import TagMergeLog
from services import session_service
from services.question_version_service import (
    lock_question,
    create_question,
    record_metadata_change,
)
from services.user_institution_transfer_service import TransferFlags, transfer_user
from tasks.question_tasks import _persist_questions
from utils.auth_utils import get_current_user
from utils.resource_visibility import (
    linked_tag_condition,
    shared_tag_condition,
    visible_linked_tags,
    visible_tag_condition,
)

UNKNOWN_ID = 2_000_000_000

ADMIN_PERMISSIONS = [
    "manage_settings",
    "create_questions",
    "edit_questions",
    "create_exams",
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
    import api.exams as exams_module
    import api.question_review as question_review_module
    import api.rag_exams as rag_exams_module
    import api.tags as tags_module

    app.include_router(tags_module.router)
    app.include_router(question_review_module.router)
    app.include_router(documents_module.router)
    app.include_router(exams_module.router)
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
    """GET /tags omits personal tags, so they cannot take part."""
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


def _merge(call, who, source_id, target_id):
    return call(
        who,
        "POST",
        "/api/v1/tags/merge",
        json={"source_ids": [source_id], "target_id": target_id},
    )


def _linked(world, model, tag_id):
    column = model.question_id if model is QuestionTag else model.document_id
    return {row[0] for row in world.db.query(column).filter(model.tag_id == tag_id)}


def test_merge_moves_questions_and_documents(world, call):
    source, target = world.tag("source").id, world.tag("target").id
    both, only_source = world.document().id, world.document("colleague").id
    question = world.question().id
    world.db.add_all(
        [
            DocumentTag(document_id=both, tag_id=source),
            DocumentTag(document_id=both, tag_id=target),
            DocumentTag(document_id=only_source, tag_id=source),
            QuestionTag(question_id=question, tag_id=source),
        ]
    )
    world.db.commit()

    assert _merge(call, "admin", source, target).status_code == 200

    assert _linked(world, DocumentTag, source) == set()
    assert _linked(world, DocumentTag, target) == {both, only_source}
    assert _linked(world, QuestionTag, source) == set()
    assert _linked(world, QuestionTag, target) == {question}
    log = world.db.query(TagMergeLog).filter_by(source_tag_id=source).one()
    assert log.questions_migrated == 1
    # Nothing is left at the archived tag, so it can be deleted.
    assert _write(call, "admin", "delete", source).status_code == 204


def test_merge_into_institution_tag_keeps_links_it_is_not_allowed_on(world, call):
    source = world.tag("global", scope="global", owner=None).id
    target = world.tag("t", owner="superuser", inst=world.foreign).id
    moved = world.document("foreign_editor", inst=world.foreign).id
    private = world.document("foreign_editor", inst=world.foreign)
    private.visibility = DocumentVisibility.PRIVATE
    private_id, elsewhere = private.id, world.document().id
    question = world.question("foreign_editor", inst=world.foreign).id
    question_elsewhere = world.question().id
    world.db.add_all(
        [DocumentTag(document_id=i, tag_id=source) for i in (moved, private_id)]
        + [DocumentTag(document_id=elsewhere, tag_id=source)]
        + [QuestionTag(question_id=question, tag_id=source)]
        + [QuestionTag(question_id=question_elsewhere, tag_id=source)]
    )
    world.db.commit()

    assert _merge(call, "superuser", source, target).status_code == 200

    assert _linked(world, DocumentTag, target) == {moved}
    assert _linked(world, DocumentTag, source) == {private_id, elsewhere}
    assert _linked(world, QuestionTag, target) == {question}
    assert _linked(world, QuestionTag, source) == {question_elsewhere}

    # Others still use the global tag: archived, it would block saving there.
    assert not _state(world.db, source)[1]
    response = call(
        "owner",
        "POST",
        f"/api/v1/questions/{question_elsewhere}/tags",
        json={"tag_ids": [source]},
    )
    assert response.status_code == 200


def test_merge_archives_a_global_tag_without_remaining_links(world, call):
    source = world.tag("global", scope="global", owner=None).id
    target = world.tag("t", owner="superuser", inst=world.foreign).id
    question = world.question("foreign_editor", inst=world.foreign).id
    world.db.add(QuestionTag(question_id=question, tag_id=source))
    world.db.commit()

    assert _merge(call, "superuser", source, target).status_code == 200
    assert _state(world.db, source)[1]


# --- Delete -----------------------------------------------------------------


def test_list_counts_questions_and_documents(world, call):
    tag_id = world.tag("counted").id
    world.db.add_all(
        [
            DocumentTag(document_id=world.document().id, tag_id=tag_id),
            DocumentTag(document_id=world.document("colleague").id, tag_id=tag_id),
            QuestionTag(question_id=world.question().id, tag_id=tag_id),
        ]
    )
    world.db.commit()

    listed = call("owner", "GET", "/api/v1/tags").json()

    (entry,) = [t for t in listed if t["id"] == tag_id]
    assert (entry["usage_count"], entry["document_count"]) == (1, 2)


@pytest.mark.parametrize("who", ["admin", "owner"])
def test_links_on_content_of_another_institution_do_not_block_deleting(
    world, call, who
):
    """Nobody there sees them, and nobody here could remove them."""
    tag_id = world.tag("institution", is_archived=True).id
    document_id = world.document("foreign_editor", inst=world.foreign).id
    question_id = world.question("foreign_editor", inst=world.foreign).id
    world.db.add_all(
        [
            DocumentTag(document_id=document_id, tag_id=tag_id),
            QuestionTag(question_id=question_id, tag_id=tag_id),
        ]
    )
    world.db.commit()

    assert _write(call, who, "delete", tag_id).status_code == 204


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


def test_personal_tag_on_a_document_that_became_private_can_be_deleted(world, call):
    """Its owner cannot open the document anymore to remove the tag there."""
    document = world.document()
    tag = world.tag("personal", scope="user", owner="colleague", is_archived=True)
    user_id = world.users["colleague"].id
    world.db.add(
        DocumentPersonalTag(document_id=document.id, tag_id=tag.id, user_id=user_id)
    )
    document.visibility = DocumentVisibility.PRIVATE
    world.db.commit()

    assert _write(call, "colleague", "delete", tag.id).status_code == 204


# --- Transfer of a person ---------------------------------------------------


@pytest.mark.parametrize("exists", [False, True])
def test_transfer_leaves_tags_that_colleagues_still_use(world, exists):
    tag = world.tag("chapter")
    tag_id, name = tag.id, tag.name
    if exists:
        target = world.tag("chapter", owner="foreign_admin", inst=world.foreign)
    moved, staying = world.question().id, world.question("colleague").id
    moved_document = world.document().id
    staying_document = world.document("colleague").id
    world.db.add_all(
        [QuestionTag(question_id=i, tag_id=tag_id) for i in (moved, staying)]
        + [
            DocumentTag(document_id=i, tag_id=tag_id)
            for i in (moved_document, staying_document)
        ]
    )
    world.db.commit()

    transfer_user(
        world.db,
        world.users["owner"].id,
        world.foreign.id,
        TransferFlags(documents=True, exams=False, questions=True, tags=True),
        world.users["superuser"],
    )
    world.db.expire_all()

    (new,) = world.db.query(Tag).filter_by(name=name, institution_id=world.foreign.id)
    assert not exists or new.id == target.id
    assert world.db.get(Tag, tag_id).institution_id == world.home.id
    assert _linked(world, QuestionTag, tag_id) == {staying}
    assert _linked(world, DocumentTag, tag_id) == {staying_document}
    assert _linked(world, QuestionTag, new.id) == {moved}
    assert _linked(world, DocumentTag, new.id) == {moved_document}


def _transfer_owner(world, tags=True):
    stats = transfer_user(
        world.db,
        world.users["owner"].id,
        world.foreign.id,
        TransferFlags(documents=True, exams=False, questions=True, tags=tags),
        world.users["superuser"],
    )
    world.db.expire_all()
    return stats


@pytest.mark.parametrize("tags", [True, False])
def test_transferred_content_keeps_tags_that_colleagues_created(world, tags):
    tag = world.tag("network", owner="colleague")
    tag_id, name = tag.id, tag.name
    question_id, document_id = world.question().id, world.document().id
    world.db.add_all(
        [
            QuestionTag(question_id=question_id, tag_id=tag_id),
            DocumentTag(document_id=document_id, tag_id=tag_id),
        ]
    )
    world.db.commit()

    stats = _transfer_owner(world, tags=tags)

    # The tag itself belongs to the colleague and is not counted as transferred.
    assert stats.tags == 0
    assert world.db.get(Tag, tag_id).institution_id == world.home.id
    copies = world.db.query(Tag).filter_by(name=name, institution_id=world.foreign.id)
    if tags:
        (copy,) = copies
        assert _linked(world, QuestionTag, copy.id) == {question_id}
        assert _linked(world, DocumentTag, copy.id) == {document_id}
        assert _linked(world, QuestionTag, tag_id) == set()
    else:
        assert copies.count() == 0
        assert _linked(world, QuestionTag, tag_id) == {question_id}


@pytest.mark.parametrize("used", [True, False])
def test_transfer_leaves_prompt_tags_alone(world, used):
    """Prompts are not transferred, and the names are separate per kind."""
    content_id = world.tag("default").id
    prompt_tag = world.tag("default", kind="prompt")
    prompt_id, name = prompt_tag.id, prompt_tag.name
    foreign_prompt_id = world.tag(
        "default", kind="prompt", owner="foreign_admin", inst=world.foreign
    ).id
    question_id = world.question().id
    world.db.add(QuestionTag(question_id=question_id, tag_id=content_id))
    if used:
        staying = world.question("colleague").id
        world.db.add(QuestionTag(question_id=staying, tag_id=content_id))
    world.db.commit()

    assert _transfer_owner(world).tags == 1

    assert world.db.get(Tag, prompt_id).institution_id == world.home.id
    (moved,) = world.db.query(Tag).filter_by(
        name=name, institution_id=world.foreign.id, kind="content"
    )
    assert _linked(world, QuestionTag, moved.id) == {question_id}
    assert _linked(world, QuestionTag, foreign_prompt_id) == set()


# --- Lists ------------------------------------------------------------------


def test_document_count_of_a_global_tag_is_limited_to_the_own_institution(world, call):
    tag_id = world.tag("global", scope="global", owner=None).id
    documents = [
        world.document(),
        world.document("foreign_editor", inst=world.foreign),
        world.document("foreign_admin", inst=world.foreign),
    ]
    world.db.add_all([DocumentTag(document_id=d.id, tag_id=tag_id) for d in documents])
    world.db.commit()

    def count(who):
        listed = call(who, "GET", "/api/v1/tags").json()
        return next(t["document_count"] for t in listed if t["id"] == tag_id)

    assert (count("owner"), count("foreign_editor")) == (1, 2)
    # Superusers manage global tags and see what blocks deleting.
    assert count("superuser") == 3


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


def _question_views(call, who, question_id):
    """Names of the tags of a question in every response that lists them."""
    detail = call(who, "GET", f"/api/v1/questions/{question_id}/review").json()
    queue = call(who, "GET", "/api/v1/questions/review").json()["questions"]
    listed = next(q for q in queue if q["id"] == question_id)
    assert detail["tags"] == listed["tags"]
    return {t["id"] for t in detail["tags"]}


@pytest.fixture()
def question_with_hidden_tag(world):
    """A question of ``home`` that carries a tag of ``foreign``."""
    question_id = world.question().id
    ids = SimpleNamespace(
        question=question_id,
        hidden=world.tag("hidden", owner="foreign_admin", inst=world.foreign).id,
        shown=world.tag("shown").id,
        other=world.tag("other").id,
    )
    world.db.add_all(
        [
            QuestionTag(question_id=question_id, tag_id=ids.hidden),
            QuestionTag(question_id=question_id, tag_id=ids.shown),
        ]
    )
    world.db.commit()
    ids.links = lambda: {
        row.tag_id
        for row in world.db.query(QuestionTag).filter_by(question_id=question_id)
    }
    return ids


@pytest.mark.parametrize("who", ["owner", "admin"])
def test_question_does_not_show_a_hidden_tag(
    world, call, question_with_hidden_tag, who
):
    ids = question_with_hidden_tag

    def found(tag_id):
        path = f"/api/v1/questions/review?tag_ids={tag_id}"
        return [q["id"] for q in call(who, "GET", path).json()["questions"]]

    assert _question_views(call, who, ids.question) == {ids.shown}
    assert found(ids.shown) == [ids.question]
    assert found(ids.hidden) == []


def test_question_pool_does_not_show_a_hidden_tag(world, call):
    question = create_question(
        world.db,
        content={
            "question_text": "Testfrage?",
            "question_type": "open_ended",
            "difficulty": "medium",
            "topic": "Test",
            "language": "de",
        },
        review_status=ReviewStatus.APPROVED.value,
        institution_id=world.home.id,
        created_by=world.users["owner"].id,
    )
    world.db.commit()
    question_id = question.id
    hidden = world.tag("hidden", owner="foreign_admin", inst=world.foreign).id
    shown = world.tag("shown").id
    world.db.add_all(
        [QuestionTag(question_id=question_id, tag_id=t) for t in (hidden, shown)]
    )
    world.db.commit()

    def pool(query=""):
        path = f"/api/v1/exams/approved-questions{query}"
        return call("admin", "GET", path).json()["questions"]

    (entry,) = [q for q in pool() if q["id"] == question_id]
    assert [t["id"] for t in entry["tags"]] == [shown]
    assert [q["id"] for q in pool(f"?tag_ids={shown}")] == [question_id]
    assert pool(f"?tag_ids={hidden}") == []


def test_changing_question_tags_keeps_the_hidden_one(
    world, call, question_with_hidden_tag
):
    ids = question_with_hidden_tag
    base = f"/api/v1/questions/{ids.question}"

    response = call("owner", "POST", f"{base}/tags", json={"tag_ids": [ids.other]})
    assert [t["id"] for t in response.json()["tags"]] == [ids.other]
    assert ids.links() == {ids.hidden, ids.other}

    response = call("owner", "DELETE", f"{base}/tags/{ids.hidden}")
    unknown = call("owner", "DELETE", f"{base}/tags/{UNKNOWN_ID}")
    assert (response.status_code, response.json()) == (200, unknown.json())
    assert ids.links() == {ids.hidden, ids.other}

    def bulk(tag_id):
        result = call(
            "owner",
            "POST",
            "/api/v1/questions/bulk/tags",
            json={"ids": [ids.question], "remove_tag_ids": [tag_id]},
        )
        return result.status_code, result.json()

    assert bulk(ids.hidden) == bulk(UNKNOWN_ID)
    assert ids.links() == {ids.hidden, ids.other}

    # Naming the hidden tag is answered like naming an unknown one.
    def assign(tag_id):
        return _answer(
            call("owner", "POST", f"{base}/tags", json={"tag_ids": [tag_id]})
        )

    assert assign(ids.hidden) == assign(UNKNOWN_ID)
    assert assign(ids.hidden)[0] == 422

    history = call("owner", "GET", f"{base}/review").json()["history"]
    changes = [h["changed_fields"]["tags"] for h in history if h["changed_fields"]]
    assert changes == [{"old": [ids.shown], "new": [ids.other]}]


@pytest.mark.parametrize("method", ["POST", "DELETE"])
def test_question_is_locked_before_its_tags_are_read(
    world, call, question_with_hidden_tag, method
):
    """Otherwise a change made at the same moment could undo this one."""
    ids = question_with_hidden_tag
    path = f"/api/v1/questions/{ids.question}/tags"

    def lock(db, question):
        # What another request committed while this one waited for the lock.
        db.query(QuestionTag).filter_by(tag_id=ids.shown).delete()
        db.add(QuestionTag(question_id=question.id, tag_id=ids.other))
        db.flush()
        lock_question(db, question)

    with patch(
        "api.question_review.versions_svc.lock_question", side_effect=lock
    ) as locked:
        if method == "POST":
            body = {"tag_ids": [ids.shown, ids.other]}
            response = call("owner", "POST", path, json=body)
        else:
            response = call("owner", "DELETE", f"{path}/{ids.other}")

    assert response.status_code == 200
    locked.assert_called_once()
    kept = {ids.shown, ids.other} if method == "POST" else set()
    assert ids.links() == {ids.hidden} | kept


def test_history_does_not_show_ids_of_hidden_tags(
    world, call, question_with_hidden_tag
):
    """Older entries contain every tag ID, whoever reads them."""
    ids = question_with_hidden_tag
    question = world.db.get(QuestionReview, ids.question)
    stored = {"old": [ids.hidden, ids.shown], "new": [ids.hidden]}
    record_metadata_change(
        world.db, question, world.users["owner"], {"tags": stored, "bulk": True}
    )
    world.db.commit()

    base = f"/api/v1/questions/{ids.question}"
    detail = call("owner", "GET", f"{base}/review").json()["history"]
    history = call("owner", "GET", f"{base}/history").json()

    assert detail == history
    (entry,) = [h for h in history if h["changed_fields"]]
    assert entry["changed_fields"] == {
        "tags": {"old": [ids.shown], "new": []},
        "bulk": True,
    }


def test_usage_count_is_the_same_everywhere(world, call):
    """A link on content of another institution does not count."""
    tag_id = world.tag("counted").id
    question_id = world.question().id
    elsewhere = world.question("foreign_editor", inst=world.foreign).id
    world.db.add_all(
        [QuestionTag(question_id=i, tag_id=tag_id) for i in (question_id, elsewhere)]
    )
    world.db.commit()

    listed = call("owner", "GET", "/api/v1/tags").json()
    detail = call("owner", "GET", f"/api/v1/questions/{question_id}/review").json()

    assert [t["usage_count"] for t in listed if t["id"] == tag_id] == [1]
    assert [t["usage_count"] for t in detail["tags"]] == [1]


@pytest.mark.parametrize("bulk", [False, True])
def test_superuser_and_tags_on_a_question_of_another_institution(world, call, bulk):
    question_id = world.question().id
    theirs = world.tag("theirs").id
    own = world.tag("own", owner="superuser", inst=world.foreign).id
    shared = world.tag("global", scope="global", owner=None).id
    world.db.add(QuestionTag(question_id=question_id, tag_id=theirs))
    world.db.commit()

    assert _question_views(call, "superuser", question_id) == {theirs}

    def assign(tag_id):
        if bulk:
            path = "/api/v1/questions/bulk/tags"
            body = {"ids": [question_id], "add_tag_ids": [tag_id]}
        else:
            path = f"/api/v1/questions/{question_id}/tags"
            body = {"tag_ids": [theirs, tag_id]}
        return call("superuser", "POST", path, json=body)

    # Their own tag would be invisible to the people of the question.
    rejected = assign(own)
    if bulk:
        (blocked,) = rejected.json()["blocked"]
        assert blocked["error_code"] == "question_review_tag_ids_invalid"
    else:
        assert rejected.status_code == 422
    assert _linked(world, QuestionTag, own) == set()
    assert assign(shared).status_code == 200
    assert _question_views(call, "superuser", question_id) == {theirs, shared}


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


def test_document_does_not_show_a_hidden_tag(world, call):
    document_id = world.document().id
    hidden = world.tag("hidden", owner="foreign_admin", inst=world.foreign).id
    shown = world.tag("shown").id
    world.db.add_all(
        [DocumentTag(document_id=document_id, tag_id=t) for t in (hidden, shown)]
    )
    world.db.commit()

    def tags(who):
        one = call(who, "GET", f"/api/v1/documents/{document_id}").json()
        many = call(who, "GET", "/api/v1/documents/").json()["documents"]
        listed = next(d for d in many if d["id"] == document_id)
        assert one["tags"] == listed["tags"]
        return {t["id"] for t in one["tags"]}

    def found(who, tag_id):
        path = f"/api/v1/documents/?tag_ids={tag_id}"
        return [d["id"] for d in call(who, "GET", path).json()["documents"]]

    for who in ("owner", "admin"):
        assert tags(who) == {shown}
        assert (found(who, shown), found(who, hidden)) == ([document_id], [])

    path = f"/api/v1/documents/{document_id}/tags"
    assert call("owner", "DELETE", f"{path}/{hidden}").status_code == 204
    assert _linked(world, DocumentTag, hidden) == {document_id}


def test_superuser_cannot_tag_a_document_of_another_institution_with_own_tag(
    world, call
):
    document_id = world.document().id
    own = world.tag("own", owner="superuser", inst=world.foreign).id
    shared = world.tag("global", scope="global", owner=None).id

    def attach(tag_id):
        return call(
            "superuser",
            "POST",
            f"/api/v1/documents/{document_id}/tags",
            json={"tag_ids": [tag_id]},
        )

    assert _answer(attach(own)) == _answer(attach(UNKNOWN_ID))
    assert _linked(world, DocumentTag, own) == set()
    assert attach(shared).status_code == 200


@pytest.mark.parametrize(
    ("who", "kind", "status"),
    [
        ("admin", "institution", 204),
        ("admin", "global", 403),
        ("colleague", "institution", 403),
        ("foreign_admin", "institution", 404),
    ],
)
def test_who_may_detach_shared_tags_from_documents_of_others(
    world, call, who, kind, status
):
    document_id = world.document().id
    tag_id = world.tag("t", scope=kind, is_archived=True).id
    world.db.add(DocumentTag(document_id=document_id, tag_id=tag_id))
    world.db.commit()

    path = f"/api/v1/documents/{document_id}/tags/{tag_id}"
    assert call(who, "DELETE", path).status_code == status
    left = set() if status == 204 else {document_id}
    assert _linked(world, DocumentTag, tag_id) == left
    if status == 204:
        assert _write(call, who, "delete", tag_id).status_code == 204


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


@pytest.mark.parametrize("who", ["owner", "colleague", "admin", "superuser"])
@pytest.mark.parametrize("content", ["home", "foreign", None])
def test_linked_tag_rule_is_the_same_in_sql_and_python(world, who, content):
    keys = {
        world.tag("own", scope="user").id: "own",
        world.tag("orphan", scope="user", owner=None).id: "orphan",
        world.tag("home").id: "home",
        world.tag("foreign", owner="foreign_admin", inst=world.foreign).id: "foreign",
        world.tag("global", scope="global", owner=None).id: "global",
    }
    user = world.users[who]
    institution_id = getattr(world, content).id if content else None
    query = world.db.query(Tag).filter(Tag.id.in_(keys))

    in_sql = {
        keys[t.id] for t in query.filter(linked_tag_condition(user, institution_id))
    }
    in_python = {
        keys[t.id] for t in visible_linked_tags(query.all(), user, institution_id)
    }

    expected = {
        "owner": {"own", "home", "global"},
        "colleague": {"home", "global"},
        "admin": {"home", "global"},
        "superuser": {"foreign", "global"} | ({"home"} if content == "home" else set()),
    }[who]
    assert in_sql == in_python == expected
