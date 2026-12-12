from models.auth import Institution, User, UserStatus
from scripts.deprovision_workshop_accounts import (
    INSTITUTION_SLUG,
    deprovision_workshop_accounts,
)


def _provision(db, count: int = 20) -> None:
    institution = Institution(
        name="BWZ Lyss Workshop",
        slug=INSTITUTION_SLUG,
        is_active=True,
        subscription_tier="enterprise",
        max_users=-1,
        max_documents=-1,
        max_questions_per_month=-1,
    )
    db.add(institution)
    db.flush()
    for i in range(1, count + 1):
        db.add(
            User(
                email=f"workshop-lyss-{i:02d}@demo.examcraft-api.fly.dev",
                first_name="Workshop",
                last_name=f"Teilnehmer {i:02d}",
                institution_id=institution.id,
                status=UserStatus.ACTIVE.value,
            )
        )
    db.commit()


def test_deletes_institution_and_all_accounts(test_db):
    _provision(test_db)

    deleted_count = deprovision_workshop_accounts(test_db)

    assert deleted_count == 20
    assert (
        test_db.query(Institution).filter(Institution.slug == INSTITUTION_SLUG).first()
        is None
    )
    assert (
        test_db.query(User)
        .filter(User.email.like("workshop-lyss-%@demo.examcraft-api.fly.dev"))
        .count()
        == 0
    )


def test_is_safe_to_run_when_nothing_provisioned(test_db):
    deleted_count = deprovision_workshop_accounts(test_db)
    assert deleted_count == 0
