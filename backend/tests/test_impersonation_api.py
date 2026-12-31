"""Integration tests for TF-741: impersonation start/end endpoints,
scope rules, nesting rejection, and the account-security guard.

Covers the ticket's acceptance criteria end-to-end via real HTTP
requests and real JWTs (not dependency overrides for auth), since the
whole point of this ticket is the token/claims mechanism itself.
"""

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from database import get_db
from main import app
from models.auth import (
    AuditLog,
    AuthSession,
    ImpersonationSession,
    Institution,
    Role,
    User,
    UserStatus,
)
from datetime import datetime, timedelta, timezone

from services import session_service


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


class FakeRatelimitRedis:
    """Minimal in-memory stand-in for the Redis ratelimit client -- just
    the INCR/EXPIRE operations ``ImpersonationRateLimiter`` relies on.
    Same shape as the one in test_impersonation_rate_limit.py; duplicated
    rather than shared since it's a handful of lines and this file is
    otherwise self-contained.
    """

    def __init__(self):
        self._counts: dict[str, int] = {}

    def incr(self, key: str) -> int:
        self._counts[key] = self._counts.get(key, 0) + 1
        return self._counts[key]

    def pipeline(self) -> MagicMock:
        pipe = MagicMock()
        pipe.execute.side_effect = lambda: [self.incr(*pipe.incr.call_args.args), True]
        return pipe


@pytest.fixture(autouse=True)
def _fake_ratelimit_redis(monkeypatch):
    """Every impersonation start now runs an admin-scoped rate-limit check
    (TF-760), which talks to Redis. Stub it out for every test in this file
    so that check is fast and deterministic and doesn't depend on a
    reachable Redis instance -- tests that actually exercise rate limiting
    configure their own tight limiter instance explicitly (see below).
    """
    client = FakeRatelimitRedis()
    monkeypatch.setattr(
        "middleware.rate_limit.RedisService.get_ratelimit_client",
        lambda: client,
    )
    return client


@pytest.fixture(autouse=True)
def _no_celery_broker():
    """Starting an impersonation queues the started-email Celery task; no
    broker is needed here (dispatch is covered by test_tf759_* and
    test_tf742_*)."""
    with (
        patch("tasks.notification_tasks.send_impersonation_started_email"),
        patch("tasks.notification_tasks.send_impersonation_ended_email"),
    ):
        yield


def _patch_impersonation_rate_limiter(monkeypatch, limiter):
    """Patch ``_impersonation_rate_limiter`` on whatever module actually
    backs the registered impersonation-start route(s) on ``app`` -- not on
    a module reached by name.

    Historically (before TF-660) ``main.py`` loaded ``admin.py`` a *second*
    time via ``importlib.util.spec_from_file_location("core_api_admin",
    ...)`` and registered THAT copy's router, without ever inserting the
    module into ``sys.modules`` -- so it was reachable only through the
    route objects it produced, with its own independent copy of every
    module-level global including this singleton. Which copy served a
    request was then a function of test *order*: once any earlier test
    triggered the app's lifespan (``with TestClient(app) as client:``),
    routes being matched in registration order on a process-wide ``app``
    meant the unreachable copy kept winning for the rest of the session.

    main.py now loads every api/ module under its canonical dotted name, so
    ``api.admin`` is a single object again. This helper stays anyway: it
    makes the patch independent of route registration order, which is
    cheap insurance for a rate limiter that has to be the one the live
    route reads. Instead of naming a module, walk ``app.routes`` for every
    endpoint function whose globals carry this singleton and patch it
    there directly. That
    finds -- and covers -- every copy actually wired into the app,
    including ones with no importable name, sidestepping the ordering
    question entirely. Same underlying gotcha as TF-745's dual-module
    test bug.
    """
    patched_globals_ids = set()
    for route in app.routes:
        endpoint = getattr(route, "endpoint", None)
        route_globals = getattr(endpoint, "__globals__", None)
        if route_globals is None or "_impersonation_rate_limiter" not in route_globals:
            continue
        if id(route_globals) in patched_globals_ids:
            continue
        patched_globals_ids.add(id(route_globals))
        monkeypatch.setitem(route_globals, "_impersonation_rate_limiter", limiter)
    assert patched_globals_ids, (
        "no registered route exposes _impersonation_rate_limiter -- "
        "has start_impersonation's module path changed?"
    )


@pytest.fixture
def test_client(test_db):
    def override_get_db():
        yield test_db

    # Importing main.app alone does not populate its full router set in
    # this test environment (main.py's registration is deployment-mode
    # dependent) -- explicitly include what this file needs, same
    # pattern as tests/test_auth_api.py.
    from api import admin, auth, auth_oidc, gdpr
    from api.v1 import billing

    app.include_router(auth.router)
    app.include_router(auth_oidc.router)
    app.include_router(admin.router)
    app.include_router(gdpr.router)
    app.include_router(billing.router, prefix="/api/v1/billing", tags=["billing"])

    app.dependency_overrides[get_db] = override_get_db
    client = TestClient(app)
    yield client
    app.dependency_overrides.clear()


def _make_institution(db, slug):
    inst = Institution(
        name=f"Inst-{slug}",
        slug=slug,
        subscription_tier="professional",
        max_users=50,
        max_documents=100,
        max_questions_per_month=1000,
    )
    db.add(inst)
    db.flush()
    return inst


def _make_user(db, inst, email, status=UserStatus.ACTIVE.value, is_superuser=False):
    user = User(
        email=email,
        first_name="Test",
        last_name="User",
        institution_id=inst.id,
        status=status,
        is_superuser=is_superuser,
    )
    db.add(user)
    db.flush()
    return user


def _make_role(db, name, permissions_json):
    role = Role(
        name=name,
        display_name=name,
        description="test role",
        permissions=permissions_json,
        is_system_role=False,
        is_active=True,
    )
    db.add(role)
    db.flush()
    return role


def _grant_impersonate_permission(db, user):
    role = _make_role(db, f"impersonator-{user.id}", '["users:impersonate"]')
    user.roles.append(role)
    db.flush()


def _make_admin_role_user(db, inst, email):
    """A non-superuser user holding the "admin" role (institution admin).

    ``Role.name`` is globally unique and ``_is_admin_role`` checks for the
    literal string "admin" -- reuse an existing row if the full suite (or
    another fixture in this session) already seeded one, instead of
    inserting a second one and hitting the unique constraint.
    """
    user = _make_user(db, inst, email)
    admin_role = db.query(Role).filter(Role.name == "admin").first()
    if admin_role is None:
        admin_role = _make_role(db, "admin", "[]")
    user.roles.append(admin_role)
    db.flush()
    return user


def _login(db, user, authenticated_at=None):
    """Login-session cookie token; ``authenticated_at`` defaults to "just now"
    (a fresh IdP login, so the impersonation step-up passes)."""
    if authenticated_at is None:
        authenticated_at = datetime.now(timezone.utc)
    token, _row = session_service.create_session(
        db, user.id, authenticated_at=authenticated_at
    )
    return token


def _auth(token: str, impersonation_token: str | None = None) -> dict:
    cookie = f"{session_service.SESSION_COOKIE_NAME}={token}"
    if impersonation_token:
        cookie += f"; {session_service.IMPERSONATION_COOKIE_NAME}={impersonation_token}"
    return {"Cookie": cookie}


def _imp_token(response) -> str:
    """The ``impersonation_id`` cookie set by a successful start."""
    token = response.cookies.get(session_service.IMPERSONATION_COOKIE_NAME)
    assert token, "start did not set the impersonation cookie"
    return token


def _impersonate(
    client,
    admin_token,
    target_id,
    reason="Support-Anfrage TICKET-1",
):
    response = client.post(
        f"/api/admin/users/{target_id}/impersonate",
        json={"reason": reason},
        headers=_auth(admin_token),
    )
    # The TestClient jar would otherwise carry the impersonation cookie into
    # later requests; the tests send their cookies explicitly.
    client.cookies.clear()
    return response


# ---------------------------------------------------------------------------
# Scope rules
# ---------------------------------------------------------------------------


def test_superadmin_can_impersonate_any_user_including_admin(test_client, test_db):
    inst = _make_institution(test_db, "tf741-super-any")
    other_inst = _make_institution(test_db, "tf741-super-any-other")
    superadmin = _make_user(
        test_db, inst, "super@tf741-super-any.ch", is_superuser=True
    )
    target_admin = _make_admin_role_user(
        test_db, other_inst, "target-admin@tf741-super-any.ch"
    )
    test_db.commit()
    admin_token = _login(test_db, superadmin)

    response = _impersonate(test_client, admin_token, target_admin.id)

    assert response.status_code == 200
    data = response.json()
    assert data["target_user_id"] == target_admin.id
    assert "access_token" not in data
    assert _imp_token(response)
    assert data["expires_in"] == 30 * 60
    # expires_at is the server-side cap (started_at + max age), serialised with
    # an offset so the browser does not read it as local time.
    assert data["expires_at"].endswith(("Z", "+00:00"))
    expires_at = datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00"))
    delta = expires_at - datetime.now(timezone.utc)
    assert timedelta(minutes=29) < delta <= timedelta(minutes=30, seconds=5)


def test_institution_admin_can_impersonate_non_admin_same_institution(
    test_client, test_db
):
    inst = _make_institution(test_db, "tf741-inst-admin-ok")
    admin = _make_user(test_db, inst, "admin@tf741-inst-admin-ok.ch")
    _grant_impersonate_permission(test_db, admin)
    target = _make_user(test_db, inst, "target@tf741-inst-admin-ok.ch")
    test_db.commit()
    admin_token = _login(test_db, admin)

    response = _impersonate(test_client, admin_token, target.id)

    assert response.status_code == 200
    assert response.json()["target_user_id"] == target.id


def test_institution_admin_blocked_cross_institution(test_client, test_db):
    inst = _make_institution(test_db, "tf741-cross-inst-a")
    other_inst = _make_institution(test_db, "tf741-cross-inst-b")
    admin = _make_user(test_db, inst, "admin@tf741-cross-inst-a.ch")
    _grant_impersonate_permission(test_db, admin)
    target = _make_user(test_db, other_inst, "target@tf741-cross-inst-b.ch")
    test_db.commit()
    admin_token = _login(test_db, admin)

    response = _impersonate(test_client, admin_token, target.id)

    assert response.status_code == 403


def test_institution_admin_blocked_target_is_admin_role(test_client, test_db):
    inst = _make_institution(test_db, "tf741-target-admin")
    admin = _make_user(test_db, inst, "admin@tf741-target-admin.ch")
    _grant_impersonate_permission(test_db, admin)
    target_admin = _make_admin_role_user(
        test_db, inst, "target-admin@tf741-target-admin.ch"
    )
    test_db.commit()
    admin_token = _login(test_db, admin)

    response = _impersonate(test_client, admin_token, target_admin.id)

    assert response.status_code == 403


def test_institution_admin_blocked_target_has_admin_permission_via_custom_role(
    test_client, test_db
):
    """TF-741 review fix: the scope check previously only excluded targets
    holding the literal role name "admin" (``_is_admin_role``). ``Role.name``
    is a free-form, admin-assignable string, so a target holding a
    custom-named role with an admin-class permission was impersonable —
    handing the impersonating admin that same power for 30 minutes."""
    inst = _make_institution(test_db, "tf741-target-custom-admin-perm")
    admin = _make_user(test_db, inst, "admin@tf741-target-custom-admin-perm.ch")
    _grant_impersonate_permission(test_db, admin)
    target = _make_user(test_db, inst, "target@tf741-target-custom-admin-perm.ch")
    custom_role = _make_role(test_db, "team-lead", '["manage_users"]')
    target.roles.append(custom_role)
    test_db.flush()
    test_db.commit()
    admin_token = _login(test_db, admin)

    response = _impersonate(test_client, admin_token, target.id)

    assert response.status_code == 403


def test_institution_admin_blocked_target_is_superuser(test_client, test_db):
    inst = _make_institution(test_db, "tf741-target-super")
    admin = _make_user(test_db, inst, "admin@tf741-target-super.ch")
    _grant_impersonate_permission(test_db, admin)
    target_super = _make_user(
        test_db, inst, "target-super@tf741-target-super.ch", is_superuser=True
    )
    test_db.commit()
    admin_token = _login(test_db, admin)

    response = _impersonate(test_client, admin_token, target_super.id)

    assert response.status_code == 403


def test_user_without_permission_is_blocked(test_client, test_db):
    inst = _make_institution(test_db, "tf741-no-perm")
    plain_user = _make_user(test_db, inst, "plain@tf741-no-perm.ch")
    target = _make_user(test_db, inst, "target@tf741-no-perm.ch")
    test_db.commit()
    token = _login(test_db, plain_user)

    response = _impersonate(test_client, token, target.id)

    assert response.status_code == 403


def test_target_user_not_found_returns_404(test_client, test_db):
    inst = _make_institution(test_db, "tf741-404")
    superadmin = _make_user(test_db, inst, "super@tf741-404.ch", is_superuser=True)
    test_db.commit()
    admin_token = _login(test_db, superadmin)

    response = _impersonate(test_client, admin_token, 999_999_999)

    assert response.status_code == 404


def test_self_impersonation_rejected(test_client, test_db):
    inst = _make_institution(test_db, "tf741-self")
    superadmin = _make_user(test_db, inst, "super@tf741-self.ch", is_superuser=True)
    test_db.commit()
    admin_token = _login(test_db, superadmin)

    response = _impersonate(test_client, admin_token, superadmin.id)

    assert response.status_code == 400


# ---------------------------------------------------------------------------
# Atomicity: a failed session creation must not leave an orphaned "active" session
# ---------------------------------------------------------------------------


def test_failed_session_creation_leaves_no_orphaned_session(test_client, test_db):
    """TF-741 review fix: the ImpersonationSession row used to be committed
    *before* AuthService.create_impersonation_token ran. If minting failed
    partway (decode failure, DB blip), the row stayed committed as "active"
    with no token ever issued -- locking the admin out of impersonating
    anyone else (via the one-active-session-per-admin check) until the
    reaper aged it out after up to 30 minutes, with no self-service
    recovery. Session creation and token minting are now one transaction:
    a failure rolls both back."""
    inst = _make_institution(test_db, "tf741-atomic-fail")
    superadmin = _make_user(
        test_db, inst, "super@tf741-atomic-fail.ch", is_superuser=True
    )
    target = _make_user(test_db, inst, "target@tf741-atomic-fail.ch")
    other_target = _make_user(test_db, inst, "other-target@tf741-atomic-fail.ch")
    test_db.commit()
    admin_token = _login(test_db, superadmin)

    sessions_before = test_db.query(ImpersonationSession).count()

    with patch(
        "api.admin.AuthService.create_impersonation_session",
        side_effect=ValueError("Failed to create impersonation session"),
    ):
        failed = _impersonate(test_client, admin_token, target.id)

    assert failed.status_code == 500

    test_db.expire_all()
    assert test_db.query(ImpersonationSession).count() == sessions_before

    # The admin is not locked out by the rolled-back attempt -- a fresh,
    # unmocked impersonation succeeds immediately.
    recovered = _impersonate(test_client, admin_token, other_target.id)
    assert recovered.status_code == 200


# ---------------------------------------------------------------------------
# Nesting
# ---------------------------------------------------------------------------


def test_nested_impersonation_via_admins_own_session_rejected(test_client, test_db):
    inst = _make_institution(test_db, "tf741-nest-a")
    superadmin = _make_user(test_db, inst, "super@tf741-nest-a.ch", is_superuser=True)
    target1 = _make_user(test_db, inst, "target1@tf741-nest-a.ch")
    target2 = _make_user(test_db, inst, "target2@tf741-nest-a.ch")
    test_db.commit()
    admin_token = _login(test_db, superadmin)

    first = _impersonate(test_client, admin_token, target1.id)
    assert first.status_code == 200

    second = _impersonate(test_client, admin_token, target2.id)

    assert second.status_code == 409


def test_nested_impersonation_via_impersonation_session_rejected(test_client, test_db):
    inst = _make_institution(test_db, "tf741-nest-b")
    superadmin = _make_user(test_db, inst, "super@tf741-nest-b.ch", is_superuser=True)
    # target1 is itself a superuser: FastAPI resolves Depends() -- including
    # require_permission("users:impersonate") on start_impersonation --
    # before the endpoint body (and its already_nested check) ever runs.
    # A target without impersonation privileges of their own would 403 out
    # of the permission dependency regardless of nesting, which would make
    # this test pass without ever exercising the nesting check it's named
    # for (TF-741 review fix: the previous version of this test did exactly
    # that). Making target1 a superuser clears the permission dependency so
    # the scenario that actually matters -- a privileged impersonation
    # token being used to pivot into a second impersonation -- is what
    # gets tested.
    target1 = _make_user(test_db, inst, "target1@tf741-nest-b.ch", is_superuser=True)
    target2 = _make_user(test_db, inst, "target2@tf741-nest-b.ch")
    test_db.commit()
    admin_token = _login(test_db, superadmin)

    first = _impersonate(test_client, admin_token, target1.id)
    assert first.status_code == 200
    impersonation_token = _imp_token(first)

    second = test_client.post(
        f"/api/admin/users/{target2.id}/impersonate",
        json={"reason": "Support-Anfrage TICKET-1"},
        headers=_auth(admin_token, impersonation_token),
    )

    assert second.status_code == 409


# ---------------------------------------------------------------------------
# Ending a session
# ---------------------------------------------------------------------------


def test_end_impersonation_ends_session_and_deletes_login_session(test_client, test_db):
    inst = _make_institution(test_db, "tf741-end")
    superadmin = _make_user(test_db, inst, "super@tf741-end.ch", is_superuser=True)
    target = _make_user(test_db, inst, "target@tf741-end.ch")
    test_db.commit()
    admin_token = _login(test_db, superadmin)

    start = _impersonate(test_client, admin_token, target.id)
    impersonation_token = _imp_token(start)
    session_id = start.json()["impersonation_session_id"]

    end_response = test_client.post(
        "/api/admin/impersonate/end", headers=_auth(admin_token, impersonation_token)
    )
    assert end_response.status_code == 204

    session = (
        test_db.query(ImpersonationSession)
        .filter(ImpersonationSession.id == session_id)
        .first()
    )
    assert session.ended_at is not None
    assert session.end_reason == "manual"

    # The impersonation login session is gone: the (now stale) cookie no
    # longer acts as the target, the admin falls back to their own identity.
    test_db.expire_all()
    assert (
        test_db.query(AuthSession)
        .filter(AuthSession.impersonation_session_id == session_id)
        .count()
        == 0
    )
    me_response = test_client.get(
        "/api/auth/me", headers=_auth(admin_token, impersonation_token)
    )
    assert me_response.status_code == 200
    assert me_response.json()["email"] == superadmin.email

    # The admin's own session, untouched, still works ("back to my account").
    admin_me = test_client.get("/api/auth/me", headers=_auth(admin_token))
    assert admin_me.status_code == 200


def test_end_without_active_impersonation_rejected(test_client, test_db):
    inst = _make_institution(test_db, "tf741-end-none")
    superadmin = _make_user(test_db, inst, "super@tf741-end-none.ch", is_superuser=True)
    test_db.commit()
    admin_token = _login(test_db, superadmin)

    response = test_client.post(
        "/api/admin/impersonate/end", headers=_auth(admin_token)
    )

    assert response.status_code == 400


def test_end_impersonation_recovers_via_admins_own_session_if_impersonation_cookie_lost(
    test_client, test_db
):
    """TF-741 review fix: if the impersonation cookie itself is lost (tab
    closed, storage cleared, browser crash), the admin previously had no
    way to end their own open session -- POST /impersonate/end required
    the (lost) impersonation token, and start_impersonation's own-session
    check would then lock them out of impersonating anyone else until the
    reaper aged the row out after up to ~30 minutes. Calling
    /impersonate/end with the admin's own token now falls back to closing
    their own open session directly."""
    inst = _make_institution(test_db, "tf741-end-recover")
    superadmin = _make_user(
        test_db, inst, "super@tf741-end-recover.ch", is_superuser=True
    )
    target = _make_user(test_db, inst, "target@tf741-end-recover.ch")
    other_target = _make_user(test_db, inst, "other-target@tf741-end-recover.ch")
    test_db.commit()
    admin_token = _login(test_db, superadmin)

    start = _impersonate(test_client, admin_token, target.id)
    assert start.status_code == 200
    session_id = start.json()["impersonation_session_id"]
    # The impersonation cookie itself is deliberately never sent here --
    # simulating that it was lost.

    end_response = test_client.post(
        "/api/admin/impersonate/end", headers=_auth(admin_token)
    )
    assert end_response.status_code == 204

    test_db.expire_all()
    session = (
        test_db.query(ImpersonationSession)
        .filter(ImpersonationSession.id == session_id)
        .first()
    )
    assert session.ended_at is not None
    assert session.end_reason == "manual"

    # The admin is no longer locked out -- a fresh impersonation succeeds
    # immediately, no reaper wait needed.
    second_start = _impersonate(test_client, admin_token, other_target.id)
    assert second_start.status_code == 200


def test_logout_during_impersonation_ends_session_not_target_sessions(
    test_client, test_db
):
    """TF-741 review fix: while impersonating, ``current_user`` resolves to
    the target, not the admin. Logging out must not call
    revoke_all_user_sessions on the real target (forcibly killing all of
    their other devices/tabs) -- it should just end the impersonation,
    like POST /admin/impersonate/end."""
    inst = _make_institution(test_db, "tf741-logout-imp")
    superadmin = _make_user(
        test_db, inst, "super@tf741-logout-imp.ch", is_superuser=True
    )
    target = _make_user(test_db, inst, "target@tf741-logout-imp.ch")
    test_db.commit()
    admin_token = _login(test_db, superadmin)

    # The target has an independent session of their own that must survive.
    target_own_token = _login(test_db, target)

    start = _impersonate(test_client, admin_token, target.id)
    assert start.status_code == 200
    session_id = start.json()["impersonation_session_id"]
    impersonation_token = _imp_token(start)

    logout_response = test_client.post(
        "/api/v1/auth/logout", headers=_auth(admin_token, impersonation_token)
    )
    assert logout_response.status_code == 204

    test_db.expire_all()
    session = (
        test_db.query(ImpersonationSession)
        .filter(ImpersonationSession.id == session_id)
        .first()
    )
    assert session.ended_at is not None
    assert session.end_reason == "manual"

    # The target's own, independent session was not touched.
    target_me = test_client.get("/api/auth/me", headers=_auth(target_own_token))
    assert target_me.status_code == 200

    # The admin's own session is untouched too and acts as the admin again.
    admin_me = test_client.get("/api/auth/me", headers=_auth(admin_token))
    assert admin_me.status_code == 200
    assert admin_me.json()["email"] == superadmin.email


# ---------------------------------------------------------------------------
# Support use case: suspended target
# ---------------------------------------------------------------------------


def test_impersonating_suspended_target_still_allows_requests(test_client, test_db):
    inst = _make_institution(test_db, "tf741-suspended")
    superadmin = _make_user(
        test_db, inst, "super@tf741-suspended.ch", is_superuser=True
    )
    suspended_target = _make_user(
        test_db,
        inst,
        "suspended@tf741-suspended.ch",
        status=UserStatus.SUSPENDED.value,
    )
    test_db.commit()
    admin_token = _login(test_db, superadmin)

    start = _impersonate(test_client, admin_token, suspended_target.id)
    assert start.status_code == 200
    impersonation_token = _imp_token(start)

    me_response = test_client.get(
        "/api/auth/me", headers=_auth(admin_token, impersonation_token)
    )

    assert me_response.status_code == 200
    assert me_response.json()["email"] == suspended_target.email


# ---------------------------------------------------------------------------
# Account-security guard on other endpoints
# ---------------------------------------------------------------------------


def _start_impersonation(test_client, test_db, slug):
    inst = _make_institution(test_db, slug)
    superadmin = _make_user(test_db, inst, f"super@{slug}.ch", is_superuser=True)
    target = _make_user(test_db, inst, f"target@{slug}.ch")
    test_db.commit()
    admin_token = _login(test_db, superadmin)
    start = _impersonate(test_client, admin_token, target.id)
    assert start.status_code == 200
    return _auth(admin_token, _imp_token(start))


def test_request_deletion_blocked_during_impersonation(test_client, test_db):
    headers = _start_impersonation(test_client, test_db, "tf741-guard-del-req")

    response = test_client.post("/api/v1/gdpr/request-deletion", headers=headers)

    assert response.status_code == 403


def test_delete_account_now_blocked_during_impersonation(test_client, test_db):
    headers = _start_impersonation(test_client, test_db, "tf741-guard-del-now")

    response = test_client.request(
        "DELETE",
        "/api/v1/gdpr/delete-account-now",
        headers=headers,
    )

    assert response.status_code == 403
    # the impersonation lock, not the re-auth check (the admin login is fresh)
    assert response.json()["error_code"] == "impersonation_action_locked"


def test_create_checkout_session_blocked_during_impersonation(test_client, test_db):
    headers = _start_impersonation(test_client, test_db, "tf741-guard-checkout")

    response = test_client.post(
        "/api/v1/billing/create-checkout-session",
        json={"price_id": "price_test"},
        headers=headers,
    )

    assert response.status_code == 403


def test_customer_portal_blocked_during_impersonation(test_client, test_db):
    headers = _start_impersonation(test_client, test_db, "tf741-guard-portal")

    response = test_client.post("/api/v1/billing/customer-portal", headers=headers)

    assert response.status_code == 403


# ---------------------------------------------------------------------------
# EXAMCRAFT-125: step-up -- the admin's login must be recent (IdP auth_time)
# ---------------------------------------------------------------------------


def _stale_login(db, user):
    return _login(
        db, user, authenticated_at=datetime.now(timezone.utc) - timedelta(hours=2)
    )


def test_impersonation_stale_login_rejected(test_client, test_db):
    """A login older than the step-up window blocks the start: 403
    ``auth_reauth_required``, no impersonation session, no cookie."""
    inst = _make_institution(test_db, "ec125-stale")
    superadmin = _make_user(test_db, inst, "super@ec125-stale.ch", is_superuser=True)
    target = _make_user(test_db, inst, "target@ec125-stale.ch")
    test_db.commit()
    admin_token = _stale_login(test_db, superadmin)

    response = _impersonate(test_client, admin_token, target.id)

    assert response.status_code == 403
    assert "auth_reauth_required" in response.text
    assert session_service.IMPERSONATION_COOKIE_NAME not in response.cookies
    assert (
        test_db.query(ImpersonationSession)
        .filter(ImpersonationSession.admin_user_id == superadmin.id)
        .count()
        == 0
    )
    assert (
        test_db.query(AuthSession)
        .filter(AuthSession.impersonator_id.isnot(None))
        .count()
        == 0
    )


def test_impersonation_missing_authenticated_at_rejected(test_client, test_db):
    """No recorded IdP ``auth_time`` means no proof of a recent login: 403."""
    inst = _make_institution(test_db, "ec125-no-auth-time")
    superadmin = _make_user(
        test_db, inst, "super@ec125-no-auth-time.ch", is_superuser=True
    )
    target = _make_user(test_db, inst, "target@ec125-no-auth-time.ch")
    test_db.commit()
    token, _row = session_service.create_session(
        test_db, superadmin.id, authenticated_at=None
    )

    response = _impersonate(test_client, token, target.id)

    assert response.status_code == 403
    assert "auth_reauth_required" in response.text


def test_impersonation_stale_login_is_audited(test_client, test_db):
    """A rejected step-up is written to the audit trail (STATUS_FAILURE,
    same ACTION_IMPERSONATION_START action as a successful start)."""
    from services.audit_service import AuditService

    inst = _make_institution(test_db, "ec125-stale-audit")
    superadmin = _make_user(
        test_db, inst, "super@ec125-stale-audit.ch", is_superuser=True
    )
    target = _make_user(test_db, inst, "target@ec125-stale-audit.ch")
    test_db.commit()
    admin_token = _stale_login(test_db, superadmin)

    _impersonate(test_client, admin_token, target.id)

    log_entry = (
        test_db.query(AuditLog)
        .filter(
            AuditLog.action == AuditService.ACTION_IMPERSONATION_START,
            AuditLog.status == AuditService.STATUS_FAILURE,
            AuditLog.user_id == superadmin.id,
        )
        .first()
    )
    assert log_entry is not None
    assert log_entry.resource_id == str(target.id)


def test_impersonation_stale_login_and_nonexistent_target_returns_403_not_404(
    test_client, test_db
):
    """The step-up runs before anything about the target is revealed, so a
    stale login cannot use 404-vs-403 as an oracle to enumerate user IDs."""
    inst = _make_institution(test_db, "ec125-stale-404")
    superadmin = _make_user(
        test_db, inst, "super@ec125-stale-404.ch", is_superuser=True
    )
    test_db.commit()
    admin_token = _stale_login(test_db, superadmin)

    response = _impersonate(test_client, admin_token, 999_999_999)

    assert response.status_code == 403
    assert "auth_reauth_required" in response.text


def test_impersonation_stale_login_pre_empts_cross_institution_scope_check(
    test_client, test_db
):
    """Same ordering guard against the institution-scope check: the response
    must be the step-up error, not a scope error revealing the target."""
    inst = _make_institution(test_db, "ec125-stale-cross-a")
    other_inst = _make_institution(test_db, "ec125-stale-cross-b")
    admin = _make_user(test_db, inst, "admin@ec125-stale-cross-a.ch")
    _grant_impersonate_permission(test_db, admin)
    target = _make_user(test_db, other_inst, "target@ec125-stale-cross-b.ch")
    test_db.commit()
    admin_token = _stale_login(test_db, admin)

    response = _impersonate(test_client, admin_token, target.id)

    assert response.status_code == 403
    assert "auth_reauth_required" in response.text


def test_impersonation_fresh_login_just_inside_window_succeeds(test_client, test_db):
    inst = _make_institution(test_db, "ec125-fresh")
    superadmin = _make_user(test_db, inst, "super@ec125-fresh.ch", is_superuser=True)
    target = _make_user(test_db, inst, "target@ec125-fresh.ch")
    test_db.commit()
    admin_token = _login(
        test_db,
        superadmin,
        authenticated_at=datetime.now(timezone.utc) - timedelta(minutes=9),
    )

    response = _impersonate(test_client, admin_token, target.id)

    assert response.status_code == 200


def test_impersonation_start_returns_no_tokens_and_sets_cookie(test_client, test_db):
    inst = _make_institution(test_db, "ec125-no-tokens")
    superadmin = _make_user(
        test_db, inst, "super@ec125-no-tokens.ch", is_superuser=True
    )
    target = _make_user(test_db, inst, "target@ec125-no-tokens.ch")
    test_db.commit()
    admin_token = _login(test_db, superadmin)

    response = _impersonate(test_client, admin_token, target.id)

    assert response.status_code == 200
    assert set(response.json()) == {
        "expires_in",
        "expires_at",
        "impersonation_session_id",
        "target_user_id",
        "target_user_email",
    }
    assert _imp_token(response)


# ---------------------------------------------------------------------------
# Per-admin rate limiting (TF-760)
# ---------------------------------------------------------------------------


def test_admin_is_rate_limited_after_too_many_impersonation_attempts(
    test_client, test_db, monkeypatch
):
    """The limiter counts every start *attempt*, not just successful
    starts -- so the 2nd call (blocked as 409 "already active" by the
    unrelated nesting guard) still counts toward the admin's budget, and
    the 3rd call is rejected by the limiter itself before it even reaches
    that check."""
    from middleware.rate_limit import ImpersonationRateLimiter

    _patch_impersonation_rate_limiter(
        monkeypatch,
        ImpersonationRateLimiter(requests_per_hour=2, requests_per_day=30),
    )

    inst = _make_institution(test_db, "tf760-hourly")
    superadmin = _make_user(test_db, inst, "super@tf760-hourly.ch", is_superuser=True)
    target = _make_user(test_db, inst, "target@tf760-hourly.ch")
    test_db.commit()
    admin_token = _login(test_db, superadmin)

    first = _impersonate(test_client, admin_token, target.id)
    assert first.status_code == 200

    second = _impersonate(test_client, admin_token, target.id)
    assert second.status_code == 409

    third = _impersonate(test_client, admin_token, target.id)

    assert third.status_code == 429
    assert "Retry-After" in third.headers
    assert 0 < int(third.headers["Retry-After"]) <= 3600

    audit_rows = (
        test_db.query(AuditLog)
        .filter(
            AuditLog.user_id == superadmin.id,
            AuditLog.action == "rate_limit_exceeded",
        )
        .all()
    )
    assert len(audit_rows) == 1


def test_impersonation_rate_limit_is_tracked_per_admin(
    test_client, test_db, monkeypatch
):
    """One admin hitting their limit must not affect a different admin."""
    from middleware.rate_limit import ImpersonationRateLimiter

    _patch_impersonation_rate_limiter(
        monkeypatch,
        ImpersonationRateLimiter(requests_per_hour=1, requests_per_day=30),
    )

    inst = _make_institution(test_db, "tf760-per-admin")
    admin_one = _make_user(
        test_db, inst, "admin-one@tf760-per-admin.ch", is_superuser=True
    )
    admin_two = _make_user(
        test_db, inst, "admin-two@tf760-per-admin.ch", is_superuser=True
    )
    target = _make_user(test_db, inst, "target@tf760-per-admin.ch")
    test_db.commit()
    admin_one_token = _login(test_db, admin_one)
    admin_two_token = _login(test_db, admin_two)

    first = _impersonate(test_client, admin_one_token, target.id)
    assert first.status_code == 200

    blocked = _impersonate(test_client, admin_one_token, target.id)
    assert blocked.status_code == 429

    still_allowed = _impersonate(test_client, admin_two_token, target.id)
    assert still_allowed.status_code == 200
