"""Shared helpers for the review-workflow API tests (EXAMCRAFT-189/201).

Real DB, real permission checks: roles carry exactly the permissions a test
needs. The fixtures ``wf_db``, ``wf_client`` and ``wf_world`` live in
``conftest.py``.
"""

import json
import uuid

from models.auth import Institution, Role, User, UserStatus
from models.question_review import QuestionReview
from utils.auth_utils import get_current_active_user, get_current_user

EDIT = "edit_questions"
REVIEW = "review_questions"
BASE = "/api/v1/questions"


def unique_suffix() -> str:
    return uuid.uuid4().hex[:8]


def make_institution(db, require_second=False):
    sfx = unique_suffix()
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
    sfx = unique_suffix()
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
