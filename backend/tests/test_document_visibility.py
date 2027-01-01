"""Integration tests for the document visibility privacy fix (TF-354).

Covers spec section 5.6:
* ``filter_documents_for_user`` permutations {owner, same-inst, foreign,
  superuser} × {private, institution}.
* ``GET /documents/`` list endpoint, same permutation set.
* Single-doc endpoints return 404 (not 403) for a foreign private doc.
* ``PATCH /documents/{id}`` visibility is owner-only and audit-logged.
* Upload persists the chosen visibility; ``institution`` without an
  institution → 400.
* Alembic migration A: new rows default to ``private`` + indexes exist.
* RAG paths (available-documents + generate-exam) respect visibility.
* Institution-Admin ``documents:read_all`` bypass (TF-640): sees every
  document within their own institution regardless of ``visibility``, never
  crosses institution boundaries, and grants no edit rights (read-only).

Endpoint functions are called directly (no TestClient/lifespan) — same pattern
as ``test_documents_superuser_access.py``. Calling them directly also bypasses
the ``require_permission`` DI dependency, so each test controls the acting user
explicitly and the in-handler authorization logic is what's under test.
"""

import asyncio
import json
import os
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException, UploadFile
from sqlalchemy import text

from api.documents import (
    AttachTagsRequest,
    DocumentPatchRequest,
    attach_document_tags,
    download_document,
    get_document,
    get_document_chunks,
    get_document_content,
    get_document_raw,
    get_document_status,
    update_document,
    upload_document,
)
from api.exams import list_documents_with_questions
from api.rag_exams import (
    ContextRetrievalRequest,
    RAGExamRequestModel,
    generate_rag_exam,
    get_available_documents,
    retrieve_context,
)
from models.auth import AuditLog, Institution, Role, User, UserStatus
from models.document import Document, DocumentStatus, DocumentVisibility
from utils.document_visibility import (
    filter_documents_for_user,
    is_document_visible_for,
)


def _run(coro):
    """Run an async coroutine synchronously (for endpoint functions)."""
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.fixture
def vis_data(test_db):
    """Two institutions, users, one private + one institution doc (+ one
    private doc in the foreign institution).

    - ``owner`` (inst A) owns both inst-A documents.
    - ``colleague`` (inst A) — same institution, not the owner.
    - ``foreigner`` (inst B) — different institution, owns ``doc_foreign``.
    - ``superuser`` (inst A, is_superuser) — bypasses the filter.
    - ``admin_read_all`` (inst A) — holds ``documents:read_all`` via a
      deliberately non-admin-named custom role (``institution-reader``), to
      prove the bypass is permission-based, not a role-name check (TF-639/
      TF-640).
    """
    inst_a = Institution(
        name="Vis A",
        slug="vis-a",
        subscription_tier="professional",
        max_users=10,
        max_documents=100,
        max_questions_per_month=1000,
    )
    inst_b = Institution(
        name="Vis B",
        slug="vis-b",
        subscription_tier="professional",
        max_users=10,
        max_documents=100,
        max_questions_per_month=1000,
    )
    test_db.add_all([inst_a, inst_b])
    test_db.flush()

    def _user(email, inst, superuser=False):
        return User(
            email=email,
            first_name="F",
            last_name="L",
            institution_id=inst,
            status=UserStatus.ACTIVE.value,
            is_superuser=superuser,
        )

    owner = _user("owner@vis.ch", inst_a.id)
    colleague = _user("colleague@vis.ch", inst_a.id)
    foreigner = _user("foreigner@vis.ch", inst_b.id)
    superuser = _user("super@vis.ch", inst_a.id, superuser=True)
    admin_read_all = _user("readall@vis.ch", inst_a.id)
    test_db.add_all([owner, colleague, foreigner, superuser, admin_read_all])
    test_db.flush()

    read_all_role = Role(
        name="institution-reader",
        display_name="Institution Reader",
        permissions=["documents:read_all"],
        is_active=True,
    )
    test_db.add(read_all_role)
    test_db.flush()
    admin_read_all.roles.append(read_all_role)

    def _doc(label, visibility, *, institution_id=None, owner_id=None):
        return Document(
            filename=f"{label}.pdf",
            original_filename=f"{label}.pdf",
            file_path=f"/tmp/{label}.pdf",
            file_size=10,
            mime_type="application/pdf",
            status=DocumentStatus.PROCESSED,
            institution_id=institution_id if institution_id is not None else inst_a.id,
            user_id=owner_id if owner_id is not None else owner.id,
            visibility=visibility,
            vector_collection=f"doc_{label}",
        )

    doc_private = _doc("private", DocumentVisibility.PRIVATE)
    doc_institution = _doc("institution", DocumentVisibility.INSTITUTION)
    # Foreign-institution doc — proves the read_all bypass never crosses the
    # institution boundary, unlike SuperUser (TF-640).
    doc_foreign = _doc(
        "foreign",
        DocumentVisibility.PRIVATE,
        institution_id=inst_b.id,
        owner_id=foreigner.id,
    )
    test_db.add_all([doc_private, doc_institution, doc_foreign])
    test_db.commit()
    test_db.refresh(admin_read_all)

    return SimpleNamespace(
        owner=owner,
        colleague=colleague,
        foreigner=foreigner,
        superuser=superuser,
        admin_read_all=admin_read_all,
        doc_private=doc_private,
        doc_institution=doc_institution,
        doc_foreign=doc_foreign,
    )


# ---------------------------------------------------------------------------
# filter_documents_for_user / is_document_visible_for  (query-level predicate)
# ---------------------------------------------------------------------------


def _visible_ids(user, db):
    q = filter_documents_for_user(db.query(Document), user, db)
    return {d.id for d in q.all()}


def test_owner_sees_both_documents(vis_data, test_db):
    ids = _visible_ids(vis_data.owner, test_db)
    assert {vis_data.doc_private.id, vis_data.doc_institution.id} <= ids


def test_same_institution_user_sees_only_shared(vis_data, test_db):
    ids = _visible_ids(vis_data.colleague, test_db)
    assert vis_data.doc_institution.id in ids  # institution-shared
    assert vis_data.doc_private.id not in ids  # owner's private doc is hidden


def test_foreign_institution_user_sees_neither(vis_data, test_db):
    ids = _visible_ids(vis_data.foreigner, test_db)
    assert vis_data.doc_private.id not in ids
    assert vis_data.doc_institution.id not in ids


def test_superuser_bypasses_filter(vis_data, test_db):
    ids = _visible_ids(vis_data.superuser, test_db)
    assert {vis_data.doc_private.id, vis_data.doc_institution.id} <= ids


@pytest.mark.parametrize(
    "user_attr,doc_attr,expected",
    [
        ("owner", "doc_private", True),
        ("owner", "doc_institution", True),
        ("colleague", "doc_private", False),
        ("colleague", "doc_institution", True),
        ("foreigner", "doc_private", False),
        ("foreigner", "doc_institution", False),
        ("superuser", "doc_private", True),
        ("superuser", "doc_institution", True),
        # Institution-Admin read_all bypass (TF-640): sees every doc within
        # its own institution regardless of visibility, but never a doc
        # belonging to a foreign institution.
        ("admin_read_all", "doc_private", True),
        ("admin_read_all", "doc_institution", True),
        ("admin_read_all", "doc_foreign", False),
    ],
)
def test_is_document_visible_for_permutations(
    vis_data, test_db, user_attr, doc_attr, expected
):
    user = getattr(vis_data, user_attr)
    doc = getattr(vis_data, doc_attr)
    assert is_document_visible_for(user, doc, test_db) is expected


def test_read_all_admin_sees_colleague_private_doc_in_filter(vis_data, test_db):
    """TF-640: ``documents:read_all`` makes ``filter_documents_for_user``
    surface a colleague's PRIVATE doc, but a foreign-institution doc — even
    a PRIVATE one this user doesn't own — stays out of reach."""
    ids = _visible_ids(vis_data.admin_read_all, test_db)
    assert {vis_data.doc_private.id, vis_data.doc_institution.id} <= ids
    assert vis_data.doc_foreign.id not in ids


def test_read_all_admin_sees_colleague_private_doc_via_get_document(vis_data, test_db):
    """TF-640: the bypass must also cover single-doc fetch, not just the list
    query filter — ``get_document`` routes through ``is_document_visible_for``
    via ``assert_document_visible_for``."""
    resp = _run(
        get_document(
            document_id=vis_data.doc_private.id,
            request=None,
            current_user=vis_data.admin_read_all,
            db=test_db,
        )
    )
    assert resp.id == vis_data.doc_private.id


def test_read_all_admin_gets_404_on_foreign_institution_doc(vis_data, test_db):
    with pytest.raises(HTTPException) as exc:
        _run(
            get_document(
                document_id=vis_data.doc_foreign.id,
                request=None,
                current_user=vis_data.admin_read_all,
                db=test_db,
            )
        )
    assert exc.value.status_code == 404


def test_read_all_admin_cannot_edit_colleague_private_doc(vis_data, test_db):
    """TF-640/ADR-0004: the bypass is read-only — it makes the private doc
    visible (no longer a 404) but the pre-existing owner-only check still
    rejects the write (403), unlike a SuperUser."""
    payload = DocumentPatchRequest(visibility=DocumentVisibility.INSTITUTION)
    with pytest.raises(HTTPException) as exc:
        _run(
            update_document(
                document_id=vis_data.doc_private.id,
                payload=payload,
                request=None,
                current_user=vis_data.admin_read_all,
                db=test_db,
            )
        )
    assert exc.value.status_code == 403
    test_db.refresh(vis_data.doc_private)
    assert vis_data.doc_private.visibility == DocumentVisibility.PRIVATE


def test_read_all_admin_cannot_attach_personal_tag_to_colleague_private_doc(
    vis_data, test_db
):
    """TF-640/ADR-0004: attaching a personal tag is a state-changing action
    gated behind visibility (TF-399's ``_load_visible_document``), so the
    read-only read_all bypass must not unlock it — 404, same as anyone else
    who can't otherwise see the document. The admin can still read the doc
    (see ``test_read_all_admin_sees_colleague_private_doc_via_get_document``);
    only the *mutation* stays out of reach."""
    from models.tag import Tag

    user_tag = Tag(name="Meta-Tag", scope="user", created_by=vis_data.admin_read_all.id)
    test_db.add(user_tag)
    test_db.commit()

    with pytest.raises(HTTPException) as exc:
        _run(
            attach_document_tags(
                document_id=vis_data.doc_private.id,
                body=AttachTagsRequest(tag_ids=[user_tag.id]),
                request=None,
                current_user=vis_data.admin_read_all,
                db=test_db,
            )
        )
    assert exc.value.status_code == 404


def test_read_all_admin_still_sees_own_orphaned_document(vis_data, test_db):
    """Regression: the read_all bypass's institution-scoped query filter must
    OR with ownership, not replace it — otherwise granting a read permission
    would remove visibility of the admin's own document whose institution_id
    is NULL (e.g. uploaded before institution assignment) or points at a
    different institution (e.g. after a SuperAdmin reassignment)."""
    orphan = Document(
        filename="orphan.pdf",
        original_filename="orphan.pdf",
        file_path="/tmp/orphan.pdf",
        file_size=10,
        mime_type="application/pdf",
        status=DocumentStatus.PROCESSED,
        institution_id=None,
        user_id=vis_data.admin_read_all.id,
        visibility=DocumentVisibility.PRIVATE,
        vector_collection="doc_orphan",
    )
    test_db.add(orphan)
    test_db.commit()

    assert is_document_visible_for(vis_data.admin_read_all, orphan, test_db)
    ids = _visible_ids(vis_data.admin_read_all, test_db)
    assert orphan.id in ids


def test_admin_named_role_without_permission_does_not_bypass(vis_data, test_db):
    """Mirror of the fixture's non-admin-named-role proof: an *admin-sounding*
    role without ``documents:read_all`` must NOT bypass either — the check is
    permission-based, not a role-name heuristic in either direction.

    ``Role.name`` is globally unique (not per-institution) and the real
    seeded "admin" role already exists in the shared full-suite CI database,
    so this deliberately uses a distinct, TF-640-namespaced name rather than
    literally "admin" (which would also defeat the test's own premise, since
    the real seeded admin role *does* carry ``documents:read_all``).
    """
    faux_admin = User(
        email="fauxadmin@vis.ch",
        first_name="F",
        last_name="L",
        institution_id=vis_data.owner.institution_id,
        status=UserStatus.ACTIVE.value,
    )
    test_db.add(faux_admin)
    test_db.flush()
    admin_role = Role(
        name="tf640-admin-lookalike",
        display_name="Administrator",
        permissions=["documents:read"],  # no read_all
        is_active=True,
    )
    test_db.add(admin_role)
    test_db.flush()
    faux_admin.roles.append(admin_role)
    test_db.commit()

    assert not is_document_visible_for(faux_admin, vis_data.doc_private, test_db)
    ids = _visible_ids(faux_admin, test_db)
    assert vis_data.doc_private.id not in ids


# ---------------------------------------------------------------------------
# GET /documents/  (list endpoint)
# ---------------------------------------------------------------------------


def _list_ids(user, db):
    resp = _run(get_document_list(user, db))
    return {d.id for d in resp.documents}


def get_document_list(user, db):
    # Thin wrapper so the parametrized helper reads cleanly.
    # TF-355: status is now List[str] (default=[]), not Optional[str].
    from api.documents import list_documents

    return list_documents(request=None, current_user=user, db=db)


def test_list_owner_sees_both(vis_data, test_db):
    ids = _list_ids(vis_data.owner, test_db)
    assert {vis_data.doc_private.id, vis_data.doc_institution.id} <= ids


def test_list_colleague_hides_private(vis_data, test_db):
    ids = _list_ids(vis_data.colleague, test_db)
    assert vis_data.doc_institution.id in ids
    assert vis_data.doc_private.id not in ids


def test_list_read_all_admin_sees_colleague_private_not_foreign(vis_data, test_db):
    ids = _list_ids(vis_data.admin_read_all, test_db)
    assert {vis_data.doc_private.id, vis_data.doc_institution.id} <= ids
    assert vis_data.doc_foreign.id not in ids


def test_list_foreigner_sees_neither(vis_data, test_db):
    ids = _list_ids(vis_data.foreigner, test_db)
    assert vis_data.doc_private.id not in ids
    assert vis_data.doc_institution.id not in ids


# ---------------------------------------------------------------------------
# Single-doc endpoints — 404 (not 403) for a hidden document
# ---------------------------------------------------------------------------


def test_get_document_owner_ok(vis_data, test_db):
    resp = _run(
        get_document(
            document_id=vis_data.doc_private.id,
            request=None,
            current_user=vis_data.owner,
            db=test_db,
        )
    )
    assert resp.id == vis_data.doc_private.id
    assert resp.visibility == "private"


def test_get_document_colleague_private_returns_404(vis_data, test_db):
    with pytest.raises(HTTPException) as exc:
        _run(
            get_document(
                document_id=vis_data.doc_private.id,
                request=None,
                current_user=vis_data.colleague,
                db=test_db,
            )
        )
    assert exc.value.status_code == 404


def test_get_document_colleague_shared_ok(vis_data, test_db):
    resp = _run(
        get_document(
            document_id=vis_data.doc_institution.id,
            request=None,
            current_user=vis_data.colleague,
            db=test_db,
        )
    )
    assert resp.id == vis_data.doc_institution.id
    assert resp.visibility == "institution"


def test_get_status_foreigner_private_returns_404(vis_data, test_db):
    with pytest.raises(HTTPException) as exc:
        _run(
            get_document_status(
                document_id=vis_data.doc_private.id,
                request=None,
                current_user=vis_data.foreigner,
                db=test_db,
            )
        )
    assert exc.value.status_code == 404


def test_get_status_does_not_return_the_cause_of_a_failed_task(vis_data, test_db):
    """It can name internal hosts, and the log has it (EXAMCRAFT-414)."""
    vis_data.doc_private.task_id = "task-1"
    test_db.commit()
    task = MagicMock(state="FAILURE", info=ConnectionError("qdrant.internal down"))
    task.failed.return_value = True
    task.successful.return_value = False
    with patch("celery_app.celery_app.AsyncResult", return_value=task):
        response = _run(
            get_document_status(
                document_id=vis_data.doc_private.id,
                request=None,
                current_user=vis_data.owner,
                db=test_db,
            )
        )
    expected = "The processing failed (ConnectionError)."
    assert response["task_status"]["error"] == expected


# ---------------------------------------------------------------------------
# PATCH /documents/{id} — visibility is owner-only + audit-logged
# ---------------------------------------------------------------------------


def test_owner_changes_visibility_and_audit_logged(vis_data, test_db):
    payload = DocumentPatchRequest(visibility=DocumentVisibility.INSTITUTION)
    resp = _run(
        update_document(
            document_id=vis_data.doc_private.id,
            payload=payload,
            request=None,
            current_user=vis_data.owner,
            db=test_db,
        )
    )
    assert resp.visibility == "institution"

    test_db.refresh(vis_data.doc_private)
    assert vis_data.doc_private.visibility == DocumentVisibility.INSTITUTION

    logs = (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "update_document")
        .filter(AuditLog.resource_id == str(vis_data.doc_private.id))
        .all()
    )
    assert len(logs) == 1
    extra = json.loads(logs[0].additional_data)
    assert extra["field"] == "visibility"
    assert extra["old_visibility"] == "private"
    assert extra["new_visibility"] == "institution"


def test_flip_to_private_detaches_institution_tags(vis_data, test_db):
    """TF-369-Nachzügler: flippt der Owner ein institution-sichtbares Dokument
    zurück auf private, müssen institution-scope Tags mit-entfernt werden —
    sonst bliebe ein Zustand bestehen, den der Attach-Pfad verbietet. User-Tags
    bleiben unangetastet."""
    from models.tag import DocumentTag, Tag

    inst_tag = Tag(
        name="Abteilung-X",
        scope="institution",
        institution_id=vis_data.owner.institution_id,
    )
    user_tag = Tag(name="Mein-Tag", scope="user", created_by=vis_data.owner.id)
    test_db.add_all([inst_tag, user_tag])
    test_db.flush()
    test_db.add_all(
        [
            DocumentTag(document_id=vis_data.doc_institution.id, tag_id=inst_tag.id),
            DocumentTag(document_id=vis_data.doc_institution.id, tag_id=user_tag.id),
        ]
    )
    test_db.commit()

    payload = DocumentPatchRequest(visibility=DocumentVisibility.PRIVATE)
    resp = _run(
        update_document(
            document_id=vis_data.doc_institution.id,
            payload=payload,
            request=None,
            current_user=vis_data.owner,
            db=test_db,
        )
    )

    assert resp.visibility == "private"
    remaining = {
        r.tag_id
        for r in test_db.query(DocumentTag)
        .filter_by(document_id=vis_data.doc_institution.id)
        .all()
    }
    assert inst_tag.id not in remaining  # institution tag detached
    assert user_tag.id in remaining  # user tag retained
    # The response tag list also reflects the detach (built pre-commit).
    assert all(tag.scope != "institution" for tag in resp.tags)


def test_non_owner_cannot_change_visibility_of_shared_doc(vis_data, test_db):
    # colleague CAN see the institution-shared doc but is not its owner → 403.
    payload = DocumentPatchRequest(visibility=DocumentVisibility.PRIVATE)
    with pytest.raises(HTTPException) as exc:
        _run(
            update_document(
                document_id=vis_data.doc_institution.id,
                payload=payload,
                request=None,
                current_user=vis_data.colleague,
                db=test_db,
            )
        )
    assert exc.value.status_code == 403
    test_db.refresh(vis_data.doc_institution)
    assert vis_data.doc_institution.visibility == DocumentVisibility.INSTITUTION


def test_foreigner_cannot_even_see_private_doc_to_patch(vis_data, test_db):
    payload = DocumentPatchRequest(visibility=DocumentVisibility.INSTITUTION)
    with pytest.raises(HTTPException) as exc:
        _run(
            update_document(
                document_id=vis_data.doc_private.id,
                payload=payload,
                request=None,
                current_user=vis_data.foreigner,
                db=test_db,
            )
        )
    assert exc.value.status_code == 404


def test_no_op_visibility_change_writes_no_audit(vis_data, test_db):
    # Setting the same visibility must not create a spurious audit entry.
    payload = DocumentPatchRequest(visibility=DocumentVisibility.PRIVATE)
    _run(
        update_document(
            document_id=vis_data.doc_private.id,
            payload=payload,
            request=None,
            current_user=vis_data.owner,
            db=test_db,
        )
    )
    logs = (
        test_db.query(AuditLog)
        .filter(AuditLog.action == "update_document")
        .filter(AuditLog.resource_id == str(vis_data.doc_private.id))
        .all()
    )
    assert len(logs) == 0


def test_patch_requires_at_least_one_field():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        DocumentPatchRequest()


# ---------------------------------------------------------------------------
# Upload — visibility persistence + institution-without-institution → 400
# ---------------------------------------------------------------------------


def test_upload_institution_without_institution_returns_400(test_db):
    # A user with no institution may not share institution-wide. We call the
    # endpoint directly with a lightweight user — the guard runs before any DB
    # / file access, so no real (NOT NULL institution_id) row is needed.
    no_inst_user = SimpleNamespace(id=999, institution_id=None, is_superuser=False)
    dummy_file = UploadFile(filename="x.pdf", file=BytesIO(b"x"), size=1)

    with pytest.raises(HTTPException) as exc:
        _run(
            upload_document(
                file=dummy_file,
                visibility=DocumentVisibility.INSTITUTION,
                http_request=None,
                current_user=no_inst_user,
                db=test_db,
            )
        )
    assert exc.value.status_code == 400


def test_upload_persists_chosen_visibility(vis_data, test_db, mocker):
    created = {}

    async def fake_upload(file, user_id, db, **_):
        doc = Document(
            filename="up.pdf",
            original_filename="up.pdf",
            file_path="/tmp/up.pdf",
            file_size=5,
            mime_type="application/pdf",
            status=DocumentStatus.UPLOADED,
            user_id=user_id,
        )
        db.add(doc)
        db.commit()
        db.refresh(doc)
        created["id"] = doc.id
        return doc

    mocker.patch(
        "api.documents.document_service.upload_document", side_effect=fake_upload
    )
    mocker.patch(
        "api.documents.celery_process_document.apply_async",
        return_value=SimpleNamespace(id="task-1"),
    )

    dummy_file = UploadFile(filename="up.pdf", file=BytesIO(b"hello"), size=5)
    _run(
        upload_document(
            file=dummy_file,
            visibility=DocumentVisibility.INSTITUTION,
            http_request=None,
            current_user=vis_data.owner,
            db=test_db,
        )
    )

    doc = test_db.query(Document).filter(Document.id == created["id"]).first()
    assert doc is not None
    assert doc.visibility == DocumentVisibility.INSTITUTION
    assert doc.institution_id == vis_data.owner.institution_id


# ---------------------------------------------------------------------------
# Alembic migration A — default private + indexes
# ---------------------------------------------------------------------------


def test_migration_a_defaults_private_and_creates_indexes(test_db):
    # A row inserted without an explicit visibility must inherit the server
    # default 'private' — the migration's security-first reset.
    test_db.execute(
        text(
            "INSERT INTO documents (filename, original_filename, file_path, "
            "file_size, mime_type) "
            "VALUES ('m.pdf', 'm.pdf', '/tmp/m.pdf', 1, 'application/pdf')"
        )
    )
    value = test_db.execute(
        text("SELECT visibility FROM documents WHERE filename = 'm.pdf'")
    ).scalar()
    assert value == "private"

    # Run the real migration upgrade() against the test connection. It is
    # idempotent over the create_all schema (enum/column guarded), so its net
    # effect here is (re)creating both indexes — which we then assert.
    import importlib.util

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    mig_path = os.path.join(
        os.path.dirname(__file__),
        "..",
        "alembic",
        "versions",
        "2026_05_28_tf354_documents_visibility.py",
    )
    spec = importlib.util.spec_from_file_location(
        "tf354_migration_under_test", mig_path
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    ctx = MigrationContext.configure(test_db.connection())
    with Operations.context(ctx):
        migration.upgrade()

    index_names = {
        row[0]
        for row in test_db.execute(
            text("SELECT indexname FROM pg_indexes WHERE tablename = 'documents'")
        ).fetchall()
    }
    assert "ix_documents_visibility" in index_names
    assert "ix_documents_inst_vis_created" in index_names


# ---------------------------------------------------------------------------
# RAG paths respect visibility (the section-7 privacy-bypass guards)
# ---------------------------------------------------------------------------


def _available_doc_ids(user, db):
    resp = _run(
        get_available_documents(
            processed_only=True, request=None, current_user=user, db=db
        )
    )
    return {d["id"] for d in resp["documents"]}


def test_rag_available_documents_owner_sees_private(vis_data, test_db):
    ids = _available_doc_ids(vis_data.owner, test_db)
    assert {vis_data.doc_private.id, vis_data.doc_institution.id} <= ids


def test_rag_available_documents_colleague_hides_private(vis_data, test_db):
    ids = _available_doc_ids(vis_data.colleague, test_db)
    assert vis_data.doc_institution.id in ids
    assert vis_data.doc_private.id not in ids


def test_rag_generate_rejects_foreign_private_doc(vis_data, test_db):
    # Passing a colleague's private doc id to RAG generation must 404 *before*
    # any Celery dispatch — closing the RAG privacy bypass (spec §7).
    request_model = RAGExamRequestModel(
        topic="Privacy Test", document_ids=[vis_data.doc_private.id]
    )
    with pytest.raises(HTTPException) as exc:
        _run(
            generate_rag_exam(
                request=request_model,
                http_request=None,
                current_user=vis_data.colleague,
                db=test_db,
            )
        )
    assert exc.value.status_code == 404


def test_rag_retrieve_context_rejects_foreign_private_doc(vis_data, test_db):
    # retrieve-context returns document *text* — at least as sensitive as
    # generation. A colleague's private doc id must 404 before any vector lookup.
    request_model = ContextRetrievalRequest(
        query="leak attempt", document_ids=[vis_data.doc_private.id]
    )
    with pytest.raises(HTTPException) as exc:
        _run(
            retrieve_context(
                request=request_model,
                http_request=None,
                current_user=vis_data.colleague,
                db=test_db,
            )
        )
    assert exc.value.status_code == 404


# ---------------------------------------------------------------------------
# Additional review gaps: content endpoints, 404 indistinguishability,
# SuperUser PATCH, institution-without-institution PATCH, explicit-null PATCH,
# and the exam-composer document list.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "endpoint",
    [download_document, get_document_raw, get_document_content, get_document_chunks],
)
def test_content_endpoints_404_for_foreign_private(vis_data, test_db, endpoint):
    # The file/content/chunk endpoints are the actual exfiltration paths. Each
    # shares assert_document_visible_for, so a foreigner hitting the owner's
    # private doc must 404 *before* any storage / content access.
    with pytest.raises(HTTPException) as exc:
        _run(
            endpoint(
                document_id=vis_data.doc_private.id,
                request=None,
                current_user=vis_data.foreigner,
                db=test_db,
            )
        )
    assert exc.value.status_code == 404


def test_hidden_doc_404_is_indistinguishable_from_missing(vis_data, test_db):
    # A hidden doc and a truly missing doc must return the SAME 404 detail, so a
    # colleague cannot infer existence from the error body.
    with pytest.raises(HTTPException) as hidden:
        _run(
            get_document(
                document_id=vis_data.doc_private.id,
                request=None,
                current_user=vis_data.colleague,
                db=test_db,
            )
        )
    with pytest.raises(HTTPException) as missing:
        _run(
            get_document(
                document_id=999999,
                request=None,
                current_user=vis_data.colleague,
                db=test_db,
            )
        )
    assert hidden.value.status_code == missing.value.status_code == 404
    assert hidden.value.detail == missing.value.detail


def test_superuser_can_change_visibility_of_foreign_doc(vis_data, test_db):
    # SuperUser bypasses the owner-only rule (deliberately preserved).
    payload = DocumentPatchRequest(visibility=DocumentVisibility.INSTITUTION)
    resp = _run(
        update_document(
            document_id=vis_data.doc_private.id,
            payload=payload,
            request=None,
            current_user=vis_data.superuser,
            db=test_db,
        )
    )
    assert resp.visibility == "institution"
    test_db.refresh(vis_data.doc_private)
    assert vis_data.doc_private.visibility == DocumentVisibility.INSTITUTION


def test_patch_institution_on_doc_without_institution_returns_400(vis_data, test_db):
    # Sharing a doc that has no institution is rejected at PATCH too (mirrors the
    # upload guard); the document stays private.
    orphan = Document(
        filename="orphan.pdf",
        original_filename="orphan.pdf",
        file_path="/tmp/orphan.pdf",
        file_size=10,
        mime_type="application/pdf",
        status=DocumentStatus.PROCESSED,
        institution_id=None,
        user_id=vis_data.owner.id,
        visibility=DocumentVisibility.PRIVATE,
    )
    test_db.add(orphan)
    test_db.commit()

    payload = DocumentPatchRequest(visibility=DocumentVisibility.INSTITUTION)
    with pytest.raises(HTTPException) as exc:
        _run(
            update_document(
                document_id=orphan.id,
                payload=payload,
                request=None,
                current_user=vis_data.owner,
                db=test_db,
            )
        )
    assert exc.value.status_code == 400
    test_db.refresh(orphan)
    assert orphan.visibility == DocumentVisibility.PRIVATE


def test_patch_explicit_null_visibility_is_rejected():
    # A body of {"visibility": null} alone is a no-op, not an instruction → 422.
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        DocumentPatchRequest(visibility=None)


def test_exam_composer_list_hides_colleague_private_doc(vis_data, test_db):
    # GET /exams/documents-with-questions must not leak a colleague's private
    # doc to other institution members; the institution-shared one stays visible.
    # (The existing exam-API tests run as a SuperUser, so they cannot catch this.)
    result = _run(
        list_documents_with_questions(current_user=vis_data.colleague, db=test_db)
    )
    ids = {entry["id"] for entry in result}
    assert vis_data.doc_institution.id in ids  # institution-shared doc visible
    assert vis_data.doc_private.id not in ids  # owner's private doc hidden


def test_db_check_constraint_blocks_institution_without_institution(vis_data, test_db):
    """TF-354 last line of defense: the DB CHECK constraint
    ``ck_documents_institution_visibility_requires_institution`` must reject an
    ``institution``-visible row with a NULL ``institution_id`` even when the
    application-layer 400 guards are bypassed (direct write). Without this, a
    future write path could re-open the privacy gap the enum closed.

    Goes through the ORM (so enum serialization is handled) but bypasses the
    endpoint's 400 guards — the CHECK lives on the table, so a NULL
    institution_id with ``institution`` visibility must fail at flush."""
    from sqlalchemy.exc import IntegrityError

    bad = Document(
        filename="x.pdf",
        original_filename="x.pdf",
        file_path="/tmp/x.pdf",
        file_size=1,
        mime_type="application/pdf",
        status=DocumentStatus.PROCESSED,
        visibility=DocumentVisibility.INSTITUTION,
        institution_id=None,
        user_id=vis_data.owner.id,
    )
    test_db.add(bad)
    with pytest.raises(IntegrityError):
        test_db.flush()
    test_db.rollback()


# ---------------------------------------------------------------------------
# Feature-owned documents (TF-986): ``managed_by`` hides a document from every
# generic surface, for every user — owner, read_all admin and SuperUser too.
# ---------------------------------------------------------------------------


@pytest.fixture
def managed_doc(vis_data, test_db):
    """A private inst-A document of ``owner`` owned by a feature module (e.g.
    a portfolio submission file)."""
    doc = Document(
        filename="managed.pdf",
        original_filename="managed.pdf",
        file_path="/tmp/managed.pdf",
        file_size=10,
        mime_type="application/pdf",
        status=DocumentStatus.PROCESSED,
        institution_id=vis_data.owner.institution_id,
        user_id=vis_data.owner.id,
        visibility=DocumentVisibility.PRIVATE,
        vector_collection="doc_managed",
        managed_by="portfolio_assessment",
    )
    test_db.add(doc)
    test_db.commit()
    return doc


@pytest.mark.parametrize("who", ["owner", "admin_read_all", "superuser"])
def test_managed_document_hidden_from_filter(vis_data, managed_doc, test_db, who):
    user = getattr(vis_data, who)
    ids = _visible_ids(user, test_db)
    assert managed_doc.id not in ids
    # Negative control: the same user still sees the owner's regular
    # private document -- only the managed_by row is filtered out.
    assert vis_data.doc_private.id in ids
    assert not is_document_visible_for(user, managed_doc, test_db)
    assert is_document_visible_for(user, vis_data.doc_private, test_db)


def test_managed_document_hidden_from_list_endpoint(vis_data, managed_doc, test_db):
    ids = _list_ids(vis_data.owner, test_db)
    assert managed_doc.id not in ids
    assert vis_data.doc_private.id in ids


def test_managed_document_hidden_from_rag_selection(vis_data, managed_doc, test_db):
    ids = _available_doc_ids(vis_data.owner, test_db)
    assert managed_doc.id not in ids
    assert vis_data.doc_private.id in ids


def test_managed_document_single_endpoint_returns_404(vis_data, managed_doc, test_db):
    with pytest.raises(HTTPException) as exc:
        _run(
            get_document(
                document_id=managed_doc.id,
                request=None,
                current_user=vis_data.owner,
                db=test_db,
            )
        )
    assert exc.value.status_code == 404


def test_managed_document_delete_endpoint_returns_404(vis_data, managed_doc, test_db):
    """DELETE /documents/{id} does not route through document_visibility --
    it must refuse a feature-owned document itself (would otherwise drop it
    from its portfolio assessment)."""
    from api.documents import delete_document

    with pytest.raises(HTTPException) as exc:
        _run(
            delete_document(
                document_id=managed_doc.id,
                http_request=None,
                current_user=vis_data.owner,
                db=test_db,
            )
        )
    assert exc.value.status_code == 404
    test_db.expire_all()
    assert test_db.get(Document, managed_doc.id) is not None


def test_managed_document_process_endpoint_returns_404(vis_data, managed_doc, test_db):
    """POST /documents/{id}/process must not (re-)vectorise portfolio files."""
    from api.documents import process_document

    with pytest.raises(HTTPException) as exc:
        _run(
            process_document(
                document_id=managed_doc.id,
                create_vectors=True,
                background_tasks=None,
                request=None,
                current_user=vis_data.owner,
                db=test_db,
            )
        )
    assert exc.value.status_code == 404


def test_managed_documents_do_not_count_against_document_quota(
    vis_data, managed_doc, test_db
):
    from models.auth import Institution
    from utils.tenant_utils import SubscriptionLimits

    institution = test_db.get(Institution, vis_data.owner.institution_id)
    regular = (
        test_db.query(Document)
        .filter(
            Document.institution_id == institution.id,
            Document.managed_by.is_(None),
        )
        .count()
    )
    # Exactly at the limit with the regular documents only: the managed one
    # must not push the institution over it.
    institution.max_documents = regular + 1
    test_db.commit()

    SubscriptionLimits.check_document_limit(institution, test_db)
    stats = SubscriptionLimits.get_usage_stats(institution, test_db)
    assert stats["documents"]["current"] == regular

    # Negative control: one more regular document reaches the limit.
    institution.max_documents = regular
    test_db.commit()
    with pytest.raises(HTTPException):
        SubscriptionLimits.check_document_limit(institution, test_db)
