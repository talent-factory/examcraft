"""Emails to institution admins about result retention (EXAMCRAFT-301)."""

import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from celery.exceptions import SoftTimeLimitExceeded
import subscribeflow.models
from jinja2.sandbox import SandboxedEnvironment
from pydantic import ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from starlette.testclient import TestClient
from subscribeflow.exceptions import SubscribeFlowError

from main import app
from models.auth import SUPPORTED_LANGUAGES, Role, UserStatus
from models.exam import ExamVisibility
from models.org_unit import OrgUnit, UserOrgUnit
from models.retention_notice import RetentionNotice
from models.student import Student
from models.submission import Attempt
from scripts.retention_email_templates import RETENTION_TEMPLATES
from services import email_service
from services.result_retention_service import (
    LOCAL_TIMEZONE,
    PURGE_TIME,
    ResultRetentionService,
    deletion_active,
    effective_periods,
    purge_date,
)
from services.retention_notice_service import (
    ANNOUNCEMENT,
    EXPIRY,
    Notice,
    RetentionNoticeService,
)
from tasks import retention_tasks
from tests.test_alembic_upgrade_from_empty import _alembic, empty_db_url  # noqa: F401
from tests.test_ex301_result_retention import (
    URL,
    _ago,
    _delete_committed,
    _result,
    _settings_client,
)
from tests.test_review_queue_api import _make_institution, _make_user

NOW = datetime(2027, 4, 15, 10, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def provider():
    """Stands in for the SubscribeFlow SDK: nothing leaves the test."""
    fake = SimpleNamespace(sent=[], error=None, error_for=None)

    class Client:
        def __init__(self, **kwargs):
            self.emails = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def send(self, *, template_slug, to, variables, idempotency_key):
            if fake.error is not None and fake.error_for in (None, to):
                raise fake.error
            fake.sent.append((to, template_slug, variables))
            return SimpleNamespace(id="es_1", esp_message_id=None, status="queued")

    with (
        patch.object(email_service, "SubscribeFlowClient", Client),
        patch.object(email_service, "SUBSCRIBEFLOW_EMAILS_API_KEY", "test"),
    ):
        yield fake


@pytest.fixture
def logs():
    """Everything the task and the email service log (caplog is unreliable here)."""
    lines: list[str] = []

    class Collect(logging.Handler):
        def emit(self, record):
            lines.append(f"{record.levelname} {self.format(record)}")

    handler = Collect()
    loggers = (retention_tasks.logger, email_service.logger)
    for logger in loggers:
        logger.addHandler(handler)
    levels = [logger.level for logger in loggers]
    for logger in loggers:
        logger.setLevel(logging.DEBUG)
    yield lines
    for logger, level in zip(loggers, levels, strict=True):
        logger.removeHandler(handler)
        logger.setLevel(level)


def _role(db, name, *permissions, active=True):
    role = Role(
        name=name,
        display_name=name,
        permissions=json.dumps(list(permissions)),
        is_active=active,
    )
    db.add(role)
    db.flush()
    return role


def _admin(db, inst, name="chef", *, language=None, superuser=False):
    user = _make_user(db, inst, email=f"ex301-{name}@rq.org", is_superuser=superuser)
    role = db.query(Role).filter_by(name="ex301-settings").one_or_none()
    user.roles.append(role or _role(db, "ex301-settings", "manage_settings"))
    user.preferred_language = language
    db.commit()
    return user


def _expiring(db, slug="ex301n", *, exam_days=340, **kwargs):
    """A result whose answers expire in 25 days."""
    return _result(db, slug, exam_days=exam_days, imported=300, **kwargs)


def _run(db):
    with (
        patch.object(retention_tasks, "SessionLocal", return_value=db),
        patch.object(db, "close"),
    ):
        return retention_tasks.send_retention_notices()


def _statuses(db):
    db.rollback()  # only what the task has committed counts
    db.expire_all()
    return [n.status for n in db.query(RetentionNotice).order_by(RetentionNotice.id)]


# --- Who gets what ----------------------------------------------------------


def test_expiry_notice_carries_counts_only(test_db, provider):
    r = _expiring(test_db)
    r.exam.title = "Klasse 3b Nachprüfung"
    _admin(test_db, r.inst, language="en")

    assert _run(test_db)["sent"] == 1

    [(to, slug, variables)] = provider.sent
    assert (to, slug) == ("ex301-chef@rq.org", "result-retention-expiry-en")
    assert (variables["answers"], variables["results"]) == ("1", "0")
    assert set(variables) == {
        "institution",
        "answers",
        "results",
        "first_deletion",
        "app_url",
    }
    assert "Klasse 3b" not in str(variables)
    assert variables["app_url"] == f"{email_service.FRONTEND_URL}/admin"


def test_nothing_expiring_sends_nothing(test_db, provider):
    r = _expiring(test_db, exam_days=300)  # expires in 65 days
    _admin(test_db, r.inst)
    assert _run(test_db)["sent"] == 0
    assert provider.sent == []


def test_announcement_goes_out_once_even_without_results(test_db, provider):
    inst = _make_institution(test_db, "ex301n-new")
    inst.retention_announcement = True
    inst.retention_active_from = datetime.now(timezone.utc) + timedelta(days=60)
    _admin(test_db, inst)

    _run(test_db)
    _run(test_db)

    [(_, slug, variables)] = provider.sent
    assert slug == "result-retention-announcement-de"
    assert (variables["answer_days"], variables["grade_days"]) == ("365", "730")
    assert variables["first_answers"] == variables["first_results"] == ""


def test_shortening_a_period_triggers_no_announcement(test_db, provider):
    inst = _make_institution(test_db, "ex301n-short")
    inst.retention_active_from = datetime.now(timezone.utc) + timedelta(days=30)
    _admin(test_db, inst)
    _run(test_db)
    assert provider.sent == []


def test_announcement_still_goes_out_shortly_after_the_start(test_db, provider):
    inst = _make_institution(test_db, "ex301n-recent")
    inst.retention_announcement = True
    inst.retention_active_from = _ago(29)
    _admin(test_db, inst)
    assert _run(test_db)["sent"] == 1


def test_late_admins_get_no_announcement(test_db, provider):
    inst = _make_institution(test_db, "ex301n-late")
    inst.retention_announcement = True
    inst.retention_active_from = _ago(31)
    _admin(test_db, inst)
    _run(test_db)
    # Shortening a period later moves the start and must not reopen the window.
    inst.retention_active_from = datetime.now(timezone.utc) + timedelta(days=30)
    test_db.commit()
    _run(test_db)
    assert provider.sent == []


def test_recipients_are_active_users_with_the_permission(test_db, provider):
    r = _expiring(test_db)
    _admin(test_db, r.inst, "chef")
    _admin(test_db, r.inst, "root-with-role", superuser=True)
    _make_user(test_db, r.inst, email="ex301-root@rq.org", is_superuser=True)
    _make_user(test_db, r.inst, email="ex301-dozent@rq.org", is_superuser=False)
    _admin(test_db, r.inst, "inactive").status = UserStatus.INACTIVE.value
    _admin(test_db, r.inst, "deleted").deleted_at = _ago(1)
    former = _make_user(
        test_db, r.inst, email="ex301-former@rq.org", is_superuser=False
    )
    former.roles.append(_role(test_db, "ex301-off", "manage_settings", active=False))
    _admin(test_db, _make_institution(test_db, "ex301n-other"), "foreign")
    unit = OrgUnit(
        name="Leitung",
        unit_type="team",
        institution_id=r.inst.id,
        role=test_db.query(Role).filter_by(name="ex301-settings").one(),
    )
    member = _make_user(test_db, r.inst, email="ex301-unit@rq.org", is_superuser=False)
    test_db.add(unit)
    test_db.flush()
    test_db.add(UserOrgUnit(user_id=member.id, org_unit_id=unit.id))
    test_db.commit()

    _run(test_db)

    assert {to for to, *_ in provider.sent} == {
        "ex301-chef@rq.org",
        "ex301-root-with-role@rq.org",
        "ex301-unit@rq.org",
    }


def test_owner_of_a_personal_institution_is_informed(test_db, provider, logs):
    r = _expiring(test_db, "ex301n-personal")
    _make_user(test_db, r.inst, email="ex301-owner@rq.org", is_superuser=False)
    totals = _run(test_db)
    assert (totals["sent"], totals["without_admin"]) == (1, 0)
    [(to, slug, variables)] = provider.sent
    assert (to, slug) == ("ex301-owner@rq.org", "result-retention-expiry-personal-de")
    assert variables["app_url"] == f"{email_service.FRONTEND_URL}/auswertungen"


def test_admin_of_a_personal_institution_gets_the_admin_email(test_db, provider):
    r = _expiring(test_db, "ex301n-personal")
    _make_user(test_db, r.inst, email="ex301-owner@rq.org", is_superuser=False)
    _admin(test_db, r.inst)
    _run(test_db)
    assert [(to, slug) for to, slug, _ in provider.sent] == [
        ("ex301-chef@rq.org", "result-retention-expiry-de")
    ]


def test_missing_admin_is_logged(test_db, provider, logs):
    r = _expiring(test_db)
    assert _run(test_db)["without_admin"] == 1
    assert any(
        line.startswith("ERROR") and f"Institution {r.inst_id} has no admin" in line
        for line in logs
    )


# --- Never twice, but retried -----------------------------------------------


def _rejected_by_sdk(model: str) -> ValidationError:
    """The error of a real SDK model, so that a rename there is noticed."""
    address = "chef@schule.local"  # not in the line that a traceback quotes
    with pytest.raises(ValidationError) as failure:
        getattr(subscribeflow.models, model)(to=address)
    return failure.value


def test_a_second_run_sends_nothing(test_db, provider):
    r = _expiring(test_db)
    _admin(test_db, r.inst)
    _run(test_db)
    assert _run(test_db)["sent"] == 0
    assert len(provider.sent) == 1


def test_one_notice_per_month(test_db):
    r = _expiring(test_db)
    service = RetentionNoticeService(test_db)
    now = datetime.now(timezone.utc)
    # 23:00 UTC on the last day of a month is already the next month in Zurich.
    first = (now + timedelta(days=31)).replace(day=1, hour=0, minute=0)
    [notice] = service.due_notices(r.inst, first - timedelta(hours=1))
    assert notice.period == f"{first:%Y-%m}"
    user_id = _admin(test_db, r.inst).id
    for period, reserved in (("2027-04", True), ("2027-04", False), ("2027-05", True)):
        monthly = Notice(EXPIRY, period, {}, True)
        result = service.reserve(r.inst_id, user_id, monthly, now)
        assert (result is not None) is reserved


def test_two_workers_reserve_an_email_only_once(test_engine):
    """Needs committed rows and two connections, so it cleans up itself."""
    with Session(test_engine) as db, Session(test_engine) as other:
        r = _result(db, "ex301n-race")
        user_id = _make_user(db, r.inst, email="ex301-race@rq.org").id
        db.commit()
        notice = Notice(ANNOUNCEMENT, "", {}, True)
        try:
            for status in (None, "failed"):
                if status:
                    db.query(RetentionNotice).filter_by(user_id=user_id).update(
                        {"status": status}
                    )
                    db.commit()
                ids = [
                    RetentionNoticeService(s).reserve(r.inst_id, user_id, notice, NOW)
                    for s in (db, other)
                ]
                assert ids[0] is not None
                assert ids[1] is None
        finally:
            db.rollback()
            other.rollback()
            db.execute(
                text("DELETE FROM users WHERE institution_id = :i"), {"i": r.inst_id}
            )
            _delete_committed(db, r)


@pytest.mark.parametrize(
    "error",
    [
        SubscribeFlowError("ex301-chef@rq.org not allowed", status=403),
        SubscribeFlowError("down", status=503),
        httpx.ConnectError("ex301-chef@rq.org"),
        httpx.LocalProtocolError("Illegal header value"),
        httpx.UnsupportedProtocol("no scheme"),
        _rejected_by_sdk("EmailSendRequest"),
    ],
)
def test_failed_email_is_logged_without_address_and_retried(
    test_db, provider, logs, error
):
    r = _expiring(test_db)
    _admin(test_db, r.inst)
    provider.error = error
    with pytest.raises(RuntimeError) as failure:
        _run(test_db)
    assert _statuses(test_db) == ["failed"]
    assert any(line.startswith("ERROR") and "tries again" in line for line in logs)
    assert "@" not in "".join(logs) + str(failure.value)

    provider.error = None
    assert _run(test_db)["sent"] == 1
    assert _statuses(test_db) == ["sent"]
    assert "@" not in "".join(logs)


@pytest.mark.parametrize(
    "error",
    [
        httpx.ReadTimeout("ex301-chef@rq.org"),
        SubscribeFlowError("bad gateway", status=502),
        SubscribeFlowError("queued, then crashed", status=500),
        SubscribeFlowError("request timeout", status=408),
        ValueError("ex301-chef@rq.org"),
        _rejected_by_sdk("EmailSendResponse"),
    ],
)
def test_unclear_outcome_is_logged_and_never_sent_again(test_db, provider, logs, error):
    r = _expiring(test_db)
    _admin(test_db, r.inst)
    provider.error = error
    with pytest.raises(RuntimeError, match="'unknown': 1"):
        _run(test_db)
    assert _statuses(test_db) == ["unknown"]
    assert any(line.startswith("ERROR") and "not sent again" in line for line in logs)
    assert "@" not in "".join(logs)

    provider.error = None
    _run(test_db)
    assert provider.sent == []


def test_only_the_failed_recipient_is_retried(test_db, provider):
    r = _expiring(test_db)
    first, second = _admin(test_db, r.inst, "a").email, _admin(test_db, r.inst).email
    provider.error = SubscribeFlowError("rejected", status=422)
    provider.error_for = first
    with pytest.raises(RuntimeError):
        _run(test_db)
    assert [to for to, *_ in provider.sent] == [second]

    provider.error = None
    _run(test_db)
    assert [to for to, *_ in provider.sent] == [second, first]


def test_time_limit_while_sending_ends_the_run(test_db, provider):
    r = _expiring(test_db)
    _admin(test_db, r.inst, "a")
    _admin(test_db, r.inst, "b")
    provider.error = SoftTimeLimitExceeded()
    with pytest.raises(SoftTimeLimitExceeded):
        _run(test_db)
    assert _statuses(test_db) == ["sending"]


def test_systematic_fault_does_not_use_up_all_emails(test_db, provider, logs):
    r = _expiring(test_db)
    for number in range(5):
        _admin(test_db, r.inst, f"chef{number}")
    provider.error = ValueError("ex301-chef0@rq.org")
    with pytest.raises(retention_tasks.TooManyUnclearNoticesError):
        _run(test_db)
    assert _statuses(test_db) == ["unknown"] * 3
    assert "@" not in "".join(logs)

    provider.error = None
    assert _run(test_db)["sent"] == 2


def test_interrupted_send_is_reported_and_not_repeated(test_db, provider, logs):
    r = _expiring(test_db)
    user = _admin(test_db, r.inst)
    service = RetentionNoticeService(test_db)
    now = datetime.now(timezone.utc)
    [notice] = service.due_notices(r.inst, now)
    service.reserve(r.inst_id, user.id, notice, now - timedelta(hours=3))

    with pytest.raises(RuntimeError, match="'unknown': 1"):
        _run(test_db)

    assert provider.sent == []
    assert _statuses(test_db) == ["unknown"]
    assert any("interrupted while sending" in line for line in logs)


def test_one_broken_institution_does_not_stop_the_others(test_db, provider, logs):
    broken = _expiring(test_db, "ex301n-a")
    fine = _expiring(test_db, "ex301n-b")
    address = _admin(test_db, broken.inst, "a").email
    _admin(test_db, fine.inst, "b")
    original = RetentionNoticeService.recipients

    def recipients(self, institution):
        if institution.id == broken.inst_id:
            raise ValueError(address)
        return original(self, institution)

    with (
        patch.object(RetentionNoticeService, "recipients", recipients),
        pytest.raises(RuntimeError),
    ):
        _run(test_db)
    assert [to for to, *_ in provider.sent] == ["ex301-b@rq.org"]
    assert "@" not in "".join(logs)


def test_missing_key_fails_in_production_and_reserves_nothing(test_db, monkeypatch):
    r = _expiring(test_db)
    _admin(test_db, r.inst)
    with patch.object(email_service, "SUBSCRIBEFLOW_EMAILS_API_KEY", ""):
        monkeypatch.setenv("ENVIRONMENT", "development")
        assert _run(test_db)["sent"] == 0
        monkeypatch.setenv("ENVIRONMENT", "production")
        with pytest.raises(retention_tasks.EmailNotConfiguredError):
            _run(test_db)
    assert _statuses(test_db) == []


def test_run_is_scheduled_and_routed():
    from celery_app import celery_app

    entries = celery_app.conf.beat_schedule.values()
    schedule = {e["task"]: e["schedule"] for e in entries}
    name = "tasks.retention_tasks.send_retention_notices"
    assert name in schedule
    assert celery_app.conf.task_routes[name]["queue"] == "maintenance_processing"
    purge = schedule["tasks.retention_tasks.purge_expired_results"]
    assert (purge.hour, purge.minute) == ({PURGE_TIME.hour}, {PURGE_TIME.minute})


# --- Forecast ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("exam_days", "imported", "active_in", "expected"),
    [
        (306, 300, None, (1, 0)),  # answers in 59 days
        (304, 300, None, (0, 0)),  # answers in 61 days
        (366, 366, None, (1, 0)),  # due already
        (671, 600, None, (0, 1)),  # answers due, but the whole result in 59 days
        (669, 600, None, (1, 0)),  # answers due, the whole result in 61 days
        (400, 31, None, (1, 0)),  # import protection ends in 59 days
        (400, 29, None, (0, 0)),  # import protection ends in 61 days
        (366, 366, 59, (1, 0)),  # deletion starts in 59 days
        (366, 366, 61, (0, 0)),  # deletion starts in 61 days
    ],
)
def test_forecast_window(test_db, exam_days, imported, active_in, expected):
    r = _result(test_db, exam_days=exam_days, imported=imported)
    now = datetime.now(timezone.utc)
    if active_in is not None:
        r.inst.retention_active_from = now + timedelta(days=active_in)
    test_db.commit()
    exams = ResultRetentionService(test_db).forecast(r.inst, now)
    assert (
        sum(e.counts.answers for e in exams),
        sum(e.counts.results for e in exams),
    ) == expected
    for exam in exams:
        _assert_purge_agrees(test_db, r.inst, exam.first_deletion, now)


def _assert_purge_agrees(db, inst, day, now):
    """The nightly run of ``day`` is the first one that deletes something."""

    def deletes(on: date) -> bool:
        run = datetime.combine(on, PURGE_TIME, LOCAL_TIMEZONE)
        due = ResultRetentionService(db).count_due(
            inst.id, effective_periods(inst), run
        )
        return deletion_active(inst, run) and due.total > 0

    assert deletes(day)
    assert day == purge_date(now) or not deletes(day - timedelta(days=1))


def test_result_with_emptied_answers_is_still_announced(test_db):
    r = _result(test_db, exam_days=671, imported=600)
    test_db.get(Attempt, r.attempt_id).answers_purged_at = _ago(300)
    test_db.commit()
    now = datetime.now(timezone.utc)
    [exam] = ResultRetentionService(test_db).forecast(r.inst, now)
    assert (exam.counts.answers, exam.counts.results) == (0, 1)
    _assert_purge_agrees(test_db, r.inst, exam.first_deletion, now)


def test_email_names_the_earliest_of_several_exams(test_db, provider):
    later = _expiring(test_db, exam_days=320)
    # The helper uses the same student id for every exam.
    test_db.get(Student, later.student_id).external_id = "st-later@rq.org"
    sooner = _expiring(test_db, exam_days=340, inst=later.inst)
    now = datetime.now(timezone.utc)
    exams = ResultRetentionService(test_db).forecast(later.inst, now)
    assert [exam.exam_id for exam in exams] == [sooner.exam_id, later.exam_id]
    _admin(test_db, later.inst)
    _run(test_db)
    [(_, _, variables)] = provider.sent
    assert variables["first_deletion"] == f"{exams[0].first_deletion:%d.%m.%Y}"
    assert variables["answers"] == "2"


def test_emptied_answers_are_not_announced_again(test_db):
    r = _result(test_db, exam_days=400, imported=400)
    test_db.get(Attempt, r.attempt_id).answers_purged_at = _ago(1)
    test_db.commit()
    now = datetime.now(timezone.utc)
    assert ResultRetentionService(test_db).forecast(r.inst, now) == []


def test_first_deletions_cover_all_results(test_db):
    r = _result(test_db, exam_days=100, imported=100)
    now = datetime.now(timezone.utc)
    first = ResultRetentionService(test_db).first_deletions(r.inst, now)
    exam_date = r.exam.exam_date
    assert first.answers == exam_date + timedelta(days=365)
    assert first.results == exam_date + timedelta(days=730)


@pytest.mark.parametrize(
    ("due", "expected"),
    [
        (datetime(2027, 6, 12, 0, 0, tzinfo=timezone.utc), date(2027, 6, 12)),
        (datetime(2027, 6, 12, 1, 59, tzinfo=timezone.utc), date(2027, 6, 12)),
        (datetime(2027, 6, 12, 2, 0, tzinfo=timezone.utc), date(2027, 6, 13)),
        (datetime(2027, 6, 12, 22, 30, tzinfo=timezone.utc), date(2027, 6, 13)),
    ],
)
def test_purge_date_is_the_next_nightly_run(due, expected):
    assert purge_date(due) == expected


def _get(db, user) -> dict:
    client: TestClient = _settings_client(db, user)
    response = client.get(URL)
    assert response.status_code == 200, response.text
    return response.json()["upcoming"]


def test_settings_page_lists_affected_exams(test_db):
    r = _expiring(test_db)
    r.exam.visibility = ExamVisibility.INSTITUTION
    other = _expiring(test_db, "ex301n-foreign")
    other.exam.visibility = ExamVisibility.INSTITUTION
    upcoming = _get(test_db, _admin(test_db, r.inst))
    assert (upcoming["days"], upcoming["answers"], upcoming["results"]) == (60, 1, 0)
    [exam] = upcoming["exams"]
    assert (exam["exam_id"], exam["title"]) == (r.exam_id, "Review Queue API")
    assert upcoming["hidden_exams"] == 0


def test_settings_page_hides_titles_of_private_exams(test_db):
    r = _expiring(test_db)
    r.exam.visibility = ExamVisibility.PRIVATE
    upcoming = _get(test_db, _admin(test_db, r.inst))
    assert upcoming["exams"] == []
    assert (upcoming["answers"], upcoming["hidden_exams"]) == (1, 1)


# --- Templates --------------------------------------------------------------


def test_there_is_a_template_for_every_kind_and_language():
    assert {t["name"] for t in RETENTION_TEMPLATES} == {
        f"result-retention-{kind}{audience}-{language}"
        for kind in (ANNOUNCEMENT, EXPIRY)
        for audience in ("", "-personal")
        for language in SUPPORTED_LANGUAGES
    }


@pytest.mark.parametrize("template", RETENTION_TEMPLATES, ids=lambda t: t["name"])
def test_template_uses_exactly_the_variables_that_are_sent(test_db, provider, template):
    personal = "-personal-" in template["name"]
    r = _expiring(test_db, "ex301n-personal" if personal else "ex301n")
    r.inst.retention_announcement = True
    r.inst.retention_active_from = datetime.now(timezone.utc) + timedelta(days=5)
    user = _admin(test_db, r.inst, language=template["name"][-2:])
    if personal:
        user.roles.clear()
        test_db.commit()
    _run(test_db)
    [variables] = [v for _, slug, v in provider.sent if slug == template["name"]]

    source = template["mjml_content"]
    assert set(template["variables_schema"]) == set(variables)
    assert set(re.findall(r"{{ (\w+) }}", source)) == set(variables)
    assert "ß" not in source + template["subject"]
    html = SandboxedEnvironment(autoescape=True).from_string(source).render(variables)
    assert "{" not in html
    # Only the admin email may send its reader to the admin panel.
    panel = re.search("Admin[- ]Panel|Panneau d'admin|Pannello di amm", source)
    assert (panel is None) is personal
    assert all(str(value) in html for value in variables.values())


@pytest.mark.parametrize(
    ("language", "expected"),
    [("de", "05.06.2027"), ("en", "5 June 2027"), ("fr", "05.06.2027")],
)
def test_dates_follow_the_language(language, expected):
    notice = Notice(EXPIRY, "2027-04", {"day": date(2027, 6, 5), "none": None}, True)
    assert notice.variables_for(language) == {"day": expected, "none": ""}


# --- Migration --------------------------------------------------------------


def test_migration_marks_only_existing_institutions(empty_db_url):  # noqa: F811
    url = empty_db_url.render_as_string(hide_password=False)
    _alembic(url, "upgrade", "ex301_result_retention")
    insert = (
        "INSERT INTO institutions (name, slug, is_active, subscription_tier, "
        "max_users, max_documents, max_questions_per_month, retention_active_from) "
        "VALUES ('{0}', '{0}', true, 'free', 1, 5, 20, {1})"
    )
    marked = "SELECT retention_announcement FROM institutions WHERE slug = '{}'"
    engine = create_engine(empty_db_url)
    try:
        with engine.begin() as conn:
            conn.execute(text(insert.format("old", "now() + interval '50 days'")))
            conn.execute(text(insert.format("recent", "NULL")))
        _alembic(url, "upgrade", "ex301_retention_notices")
        with engine.begin() as conn:
            conn.execute(text(insert.format("new", "NULL")))
            assert conn.scalar(text(marked.format("old"))) is True
            assert conn.scalar(text(marked.format("recent"))) is False
            assert conn.scalar(text(marked.format("new"))) is False
        _alembic(url, "downgrade", "ex301_result_retention")
        _alembic(url, "upgrade", "ex301_retention_notices")
    finally:
        engine.dispose()
