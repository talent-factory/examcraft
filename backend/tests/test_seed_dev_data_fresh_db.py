"""EXAMCRAFT-286/295: ``just seed`` on a fresh DB.

On a fresh DB the ec127 migration already creates the role ``mcp_user``, so the
seed must not hinge on a "roles exist" counter (EXAMCRAFT-286). Prompts need an
institution; the startup seed skips them on a fresh DB, so ``just seed`` has to
catch up after creating the institution (EXAMCRAFT-295).
"""

from unittest.mock import MagicMock

import pytest

from models.auth import Role
from scripts import seed_dev_data
from utils.permissions import parse_role_permissions

_SEED_ROLES = ("admin", "dozent", "assistant", "viewer")


@pytest.fixture
def only_mcp_user(test_db):
    """Fresh DB after the migrations: only ``mcp_user`` exists."""
    test_db.query(Role).filter(Role.name.in_((*_SEED_ROLES, "mcp_user"))).delete(
        synchronize_session=False
    )
    test_db.add(
        Role(
            name="mcp_user",
            display_name="MCP-Zugang",
            description="from migration",
            permissions='["mcp:use"]',
            is_system_role=False,
        )
    )
    test_db.flush()
    yield test_db
    test_db.rollback()


def test_default_roles_are_seeded_next_to_migration_mcp_user(only_mcp_user):
    seed_dev_data.seed_default_roles_if_needed(only_mcp_user)

    roles = {r.name: r for r in only_mcp_user.query(Role).all()}
    assert set(_SEED_ROLES) | {"mcp_user"} <= set(roles)
    assert all(roles[name].is_system_role for name in _SEED_ROLES)
    assert parse_role_permissions(roles["mcp_user"].permissions) == ["mcp:use"]


def test_role_seed_is_idempotent(only_mcp_user):
    names = (*_SEED_ROLES, "mcp_user")
    # Count only the roles under test: the shared test DB may hold others.
    query = only_mcp_user.query(Role).filter(Role.name.in_(names))

    seed_dev_data.seed_default_roles_if_needed(only_mcp_user)
    assert query.count() == len(names)

    seed_dev_data.seed_default_roles_if_needed(only_mcp_user)

    assert query.count() == len(names)


def test_complete_role_set_is_left_untouched(only_mcp_user):
    """No overwrite of customised labels once all four seed roles exist."""
    seed_dev_data.seed_default_roles_if_needed(only_mcp_user)
    dozent = only_mcp_user.query(Role).filter(Role.name == "dozent").one()
    dozent.display_name = "Customised"
    only_mcp_user.flush()

    seed_dev_data.seed_default_roles_if_needed(only_mcp_user)
    only_mcp_user.expire_all()

    dozent = only_mcp_user.query(Role).filter(Role.name == "dozent").one()
    assert dozent.display_name == "Customised"


@pytest.mark.parametrize("with_admin", [True, False])
def test_main_seeds_prompts_after_the_institution(monkeypatch, with_admin):
    """Order: roles, institution, admin, and only then the prompts.

    ``just dev`` seeds without the admin: its placeholder ``sub`` would block
    the real Zitadel login with the same e-mail (EXAMCRAFT-220).
    """
    calls = []
    institution = MagicMock(id=7)
    db = MagicMock()
    monkeypatch.setattr(seed_dev_data, "SessionLocal", lambda: db)
    monkeypatch.setattr(
        seed_dev_data, "seed_rbac_data_if_needed", lambda _db: calls.append("rbac")
    )
    monkeypatch.setattr(
        seed_dev_data, "seed_default_roles_if_needed", lambda _db: calls.append("roles")
    )
    monkeypatch.setattr(
        seed_dev_data,
        "seed_talent_factory_institution",
        lambda _db: calls.append("institution") or institution,
    )
    monkeypatch.setattr(
        seed_dev_data,
        "seed_admin_user",
        lambda _db, inst: calls.append("admin") or None,
    )
    monkeypatch.setattr(
        seed_dev_data,
        "seed_default_prompts_if_needed",
        lambda inst_id: calls.append(("prompts", inst_id)),
    )

    seed_dev_data.main(with_admin=with_admin)

    admin = ["admin"] if with_admin else []
    assert calls == ["rbac", "roles", "institution", *admin, ("prompts", 7)]


def test_prompt_seed_passes_institution_id(monkeypatch):
    from utils import seed_prompts

    called = MagicMock()
    monkeypatch.setattr(seed_prompts, "seed_prompts", called)

    seed_dev_data.seed_default_prompts_if_needed(7)

    called.assert_called_once_with(institution_id=7)


def test_main_rolls_back_and_raises_on_error(monkeypatch):
    db = MagicMock()
    monkeypatch.setattr(seed_dev_data, "SessionLocal", lambda: db)
    monkeypatch.setattr(seed_dev_data, "seed_rbac_data_if_needed", lambda _db: None)

    def boom(_db):
        raise RuntimeError("broken")

    monkeypatch.setattr(seed_dev_data, "seed_default_roles_if_needed", boom)

    with pytest.raises(RuntimeError):
        seed_dev_data.main()

    db.rollback.assert_called_once()
    db.close.assert_called_once()
