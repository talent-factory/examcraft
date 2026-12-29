"""API tests for ``POST /api/v1/students`` (EXAMCRAFT-402)."""

from __future__ import annotations

import inspect
import json
import logging
import threading

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from api.students import create_student
from database import get_db
from main import app
from models.auth import AuditLog, Institution, Role, User, UserStatus
from models.student import Student
from models.submission import Submission
from services.audit_service import AuditService, category_for_action
from services.import_service import ImportService
from tests.test_moodle_api_driver import (
    _attempt_review,
    _quizzes_response,
    _setup_connection,
    _setup_exam_with_two_questions,
    _user_attempts_response,
)
from utils.auth_utils import get_current_active_user, get_current_user
from utils.secret_encryption import reset_cache_for_tests

URL = "/api/v1/students"
IDENTIFIER = "ex402.Person@example.org"
NAME = "Ex402 Beispielname"


def _institution(db: Session, slug: str = "ex402") -> Institution:
    inst = Institution(
        name=f"Inst-{slug}",
        slug=slug,
        subscription_tier="professional",
        max_users=10,
        max_documents=100,
        max_questions_per_month=1000,
    )
    db.add(inst)
    db.flush()
    return inst


def _user(db: Session, inst: Institution, *permissions: str) -> User:
    slug = f"{inst.slug}-{'-'.join(permissions) or 'none'}".replace(":", "_")
    role = Role(
        name=slug[:50],
        display_name="EX402",
        permissions=json.dumps(list(permissions)),
    )
    user = User(
        email=f"{slug}@example.org",
        first_name="Test",
        last_name="User",
        institution_id=inst.id,
        status=UserStatus.ACTIVE.value,
        is_superuser=False,
        roles=[role],
    )
    db.add(user)
    db.commit()
    return user


def _remove(engine, inst_id: int, user_id: int, role_id: int) -> None:
    with Session(engine) as cleanup:
        cleanup.query(AuditLog).filter_by(user_id=user_id).delete()
        cleanup.delete(cleanup.get(User, user_id))
        cleanup.flush()
        cleanup.delete(cleanup.get(Role, role_id))
        cleanup.query(Student).filter_by(institution_id=inst_id).delete()
        cleanup.query(Institution).filter_by(id=inst_id).delete()
        cleanup.commit()


@pytest.fixture
def client_for():
    """TestClient factory; removes its dependency overrides afterwards."""
    import api.students as students_module

    if students_module.router not in app.router.routes:
        app.include_router(students_module.router)
    saved = dict(app.dependency_overrides)

    def _make(db: Session, user: User) -> TestClient:
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_current_user] = lambda: user
        app.dependency_overrides[get_current_active_user] = lambda: user
        return TestClient(app, raise_server_exceptions=False)

    yield _make
    app.dependency_overrides.clear()
    app.dependency_overrides.update(saved)


@pytest.mark.parametrize(
    "permission", ["students:manage", "portfolio_assessments:manage"]
)
def test_either_permission_may_create(test_db: Session, client_for, permission):
    inst = _institution(test_db)
    client = client_for(test_db, _user(test_db, inst, permission))

    resp = client.post(URL, json={"external_id": IDENTIFIER, "display_name": NAME})

    assert resp.status_code == 201, resp.text
    # The request shares this session: only a rollback shows a missing commit.
    test_db.rollback()
    student = test_db.query(Student).filter_by(institution_id=inst.id).one()
    assert resp.json() == {
        "id": student.id,
        "external_id": IDENTIFIER,
        "display_name": NAME,
        "classes": [],
    }
    assert (student.external_id, student.display_name) == (IDENTIFIER, NAME)


@pytest.mark.parametrize("method", ["POST", "GET"])
def test_without_permission_is_denied_and_audited(test_db: Session, client_for, method):
    """POST uses ``require_any_permission``, GET ``require_permission``."""
    inst = _institution(test_db)
    user = _user(test_db, inst, "create_questions")
    resp = client_for(test_db, user).request(
        method,
        URL,
        json={"external_id": IDENTIFIER} if method == "POST" else None,
        headers={"User-Agent": "ex402-agent"},
    )

    assert resp.status_code == 403
    assert resp.json()["error_code"] == "auth_permission_required"
    assert test_db.query(Student).filter_by(institution_id=inst.id).count() == 0
    entry = (
        test_db.query(AuditLog)
        .filter_by(user_id=user.id, action=AuditService.ACTION_PERMISSION_DENIED)
        .one()
    )
    assert (entry.ip_address, entry.user_agent) == ("testclient", "ex402-agent")


def test_portfolio_permission_does_not_open_the_read_endpoints(
    test_db: Session, client_for
):
    inst = _institution(test_db)
    client = client_for(test_db, _user(test_db, inst, "portfolio_assessments:manage"))
    student_id = client.post(URL, json={"external_id": IDENTIFIER}).json()["id"]

    for path in (URL, f"{URL}/{student_id}", f"{URL}/{student_id}/stats"):
        assert client.get(path).status_code == 403, path


@pytest.mark.parametrize("second", [IDENTIFIER, f"  {IDENTIFIER}\t"])
def test_duplicate_identifier_is_a_conflict(test_db: Session, client_for, second):
    inst = _institution(test_db)
    client = client_for(test_db, _user(test_db, inst, "students:manage"))
    assert client.post(URL, json={"external_id": IDENTIFIER}).status_code == 201

    resp = client.post(URL, json={"external_id": second, "display_name": NAME})

    assert resp.status_code == 409
    assert resp.json()["error_code"] == "students_external_id_exists"
    assert IDENTIFIER not in resp.text
    student = test_db.query(Student).filter_by(institution_id=inst.id).one()
    assert student.display_name is None


def test_same_identifier_in_another_institution_is_allowed(
    test_db: Session, client_for
):
    first, second = _institution(test_db), _institution(test_db, "ex402-b")
    for inst in (first, second):
        client = client_for(test_db, _user(test_db, inst, "students:manage"))
        resp = client.post(URL, json={"external_id": IDENTIFIER})
        assert resp.status_code == 201, resp.text
        assert test_db.query(Student).filter_by(institution_id=inst.id).count() == 1


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"display_name": NAME},
        {"external_id": "   "},
        {"external_id": "x" * 256},
        {"external_id": "a\x00b"},
        {"external_id": IDENTIFIER, "display_name": "x" * 256},
        {"external_id": IDENTIFIER, "display_name": "a\x00b"},
        {"external_id": IDENTIFIER, "institution_id": 1},
    ],
)
def test_invalid_bodies_are_rejected(test_db: Session, client_for, body):
    inst = _institution(test_db)
    client = client_for(test_db, _user(test_db, inst, "students:manage"))
    assert client.post(URL, json=body).status_code == 422


@pytest.mark.parametrize("name", [None, "", "   "])
def test_blank_name_is_stored_as_null(test_db: Session, client_for, name):
    # The import fills a missing name later, but only if it is empty.
    inst = _institution(test_db)
    client = client_for(test_db, _user(test_db, inst, "students:manage"))
    resp = client.post(URL, json={"external_id": IDENTIFIER, "display_name": name})
    assert resp.status_code == 201
    assert resp.json()["display_name"] is None


def _import(db: Session, exam, driver_name: str, source: object) -> None:
    job = ImportService(db).commit(
        exam=exam,
        driver_name=driver_name,
        source=json.dumps(source).encode("utf-8"),
        triggered_by=None,
    )
    assert job.status == "succeeded", job.error_log


def _assert_import_used(db: Session, student_id: int, exam) -> None:
    db.expire_all()
    student = db.get(Student, student_id)
    submission = db.query(Submission).filter_by(exam_id=exam.id).one()
    assert submission.student_id == student_id
    assert db.query(Student).filter_by(institution_id=exam.institution_id).count() == 1
    assert student.display_name == NAME


def test_file_import_finds_the_manually_created_student(test_db: Session, client_for):
    """Mixed case and padding: the driver must deliver the same identifier."""
    inst = _institution(test_db)
    client = client_for(test_db, _user(test_db, inst, "students:manage"))
    created = client.post(URL, json={"external_id": f"  {IDENTIFIER} "})
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    first_name, last_name = NAME.split(" ")
    row = {
        "vorname": first_name,
        "nachname": last_name,
        "e-mail-adresse": IDENTIFIER,
        "begonnen": "2026-05-15 09:00:00",
        "beendet": "2026-05-15 09:30:00",
        "frage1": "Hauptstadt der Schweiz?",
        "antwort1": "Bern",
        "frage2": "Die Hauptstadt heisst Bern.",
        "antwort2": "wahr",
    }

    _import(test_db, exam, "moodle_json", [[row]])

    _assert_import_used(test_db, created.json()["id"], exam)


def test_moodle_api_import_finds_the_manually_created_student(
    test_db: Session, client_for, monkeypatch
):
    monkeypatch.delenv("MOODLE_TOKEN_ENCRYPTION_KEY", raising=False)
    monkeypatch.setenv("SECRET_KEY", "dev-secret-key-for-tests")
    reset_cache_for_tests()
    inst = _institution(test_db)
    client = client_for(test_db, _user(test_db, inst, "students:manage"))
    created = client.post(URL, json={"external_id": "1001"})
    exam, _, _ = _setup_exam_with_two_questions(test_db, inst.id)
    _setup_connection(test_db, inst.id)
    attempts = _user_attempts_response()["attempts"][:1]
    attempts[0]["fullname"] = NAME
    responses = [
        _quizzes_response(42),
        {"attempts": attempts},
        _attempt_review(slot1_answer="Bern", slot2_answer="wahr", mark=4.0),
    ]
    try:
        with respx.mock() as mock:
            mock.post("https://moodle.example.org/webservice/rest/server.php").mock(
                side_effect=lambda _: httpx.Response(200, json=responses.pop(0))
            )
            _import(test_db, exam, "moodle_api", {"quiz_id": 42})
    finally:
        reset_cache_for_tests()

    _assert_import_used(test_db, created.json()["id"], exam)


def test_audit_entry_holds_no_personal_data(test_db: Session, client_for):
    inst = _institution(test_db)
    user = _user(test_db, inst, "students:manage")
    resp = client_for(test_db, user).post(
        URL, json={"external_id": IDENTIFIER, "display_name": NAME}
    )
    test_db.rollback()

    entry = (
        test_db.query(AuditLog)
        .filter_by(user_id=user.id, action=AuditService.ACTION_CREATE_STUDENT)
        .one()
    )
    assert (entry.resource_type, entry.resource_id) == (
        "student",
        str(resp.json()["id"]),
    )
    values = " ".join(str(getattr(entry, c.key)) for c in AuditLog.__table__.columns)
    assert IDENTIFIER not in values
    assert NAME not in values
    assert category_for_action(entry.action) == "business"


def test_no_student_without_audit_entry(test_db: Session, client_for, monkeypatch):
    inst = _institution(test_db)
    client = client_for(test_db, _user(test_db, inst, "students:manage"))

    def _failing(db, **_kwargs):
        db.rollback()  # contract of log_action on failure
        return None

    monkeypatch.setattr(AuditService, "log_action", staticmethod(_failing))
    resp = client.post(URL, json={"external_id": IDENTIFIER})

    assert resp.status_code == 500
    assert resp.json()["error_code"] == "students_create_failed"
    assert test_db.query(Student).filter_by(external_id=IDENTIFIER).count() == 0


def test_database_error_does_not_log_personal_data(
    test_db: Session, client_for, monkeypatch
):
    inst = _institution(test_db)
    client = client_for(test_db, _user(test_db, inst, "students:manage"))
    real_execute = test_db.execute

    def _broken(statement, *args, **kwargs):
        if getattr(statement, "is_insert", False):
            # A real driver error whose message carries the parameters.
            return real_execute(
                text("INSERT INTO ex402_missing VALUES (:a, :b)"),
                {"a": IDENTIFIER, "b": NAME},
            )
        return real_execute(statement, *args, **kwargs)

    records: list[str] = []

    class _Collect(logging.Handler):
        def emit(self, record):
            records.append(logging.Formatter().format(record))

    handler = _Collect()
    names = ("", "main", "api.students", "services.audit_service")
    for name in names:
        logging.getLogger(name).addHandler(handler)
    monkeypatch.setattr(test_db, "execute", _broken)
    try:
        resp = client.post(URL, json={"external_id": IDENTIFIER, "display_name": NAME})
    finally:
        for name in names:
            logging.getLogger(name).removeHandler(handler)

    assert resp.status_code == 500
    assert resp.json()["error_code"] == "students_create_failed"
    output = "\n".join(records)
    assert "Creating a student failed" in output
    assert "ProgrammingError (SQLSTATE 42P01)" in output
    assert IDENTIFIER not in output + resp.text
    assert NAME not in output + resp.text


@pytest.mark.parametrize("identifier", ["SCHULE\\lea", "lea_1", "50%"])
def test_search_takes_the_identifier_literally(
    test_db: Session, client_for, identifier
):
    """The student page searches for the identifier it has just created."""
    inst = _institution(test_db)
    client = client_for(test_db, _user(test_db, inst, "students:manage"))
    for external_id in (identifier, "SCHULElea", "leaX1", "50 Punkte"):
        assert client.post(URL, json={"external_id": external_id}).status_code == 201

    items = client.get(URL, params={"search": identifier}).json()["items"]

    assert [item["external_id"] for item in items] == [identifier]


def test_running_import_with_the_same_identifier_is_reported(
    test_engine, client_for, monkeypatch
):
    """An import keeps its new rows uncommitted until grading is done."""
    monkeypatch.setattr("api.students._CREATE_LOCK_TIMEOUT", "200ms")
    # A blocking wait in an ``async def`` would stop every other request.
    assert not inspect.iscoroutinefunction(create_student)
    with Session(test_engine) as setup:
        inst = _institution(setup, "ex402-busy")
        user = _user(setup, inst, "students:manage")
        inst_id, user_id, role_id = inst.id, user.id, user.roles[0].id
    try:
        with Session(test_engine) as importing, Session(test_engine) as second:
            importing.add(Student(institution_id=inst_id, external_id=IDENTIFIER))
            importing.flush()
            client = client_for(second, second.get(User, user_id))

            resp = client.post(URL, json={"external_id": IDENTIFIER})

            assert resp.status_code == 409
            assert resp.json()["error_code"] == "students_external_id_busy"
            importing.rollback()
            # The request left the session usable.
            assert client.post(URL, json={"external_id": IDENTIFIER}).is_success
    finally:
        _remove(test_engine, inst_id, user_id, role_id)


def test_simultaneous_requests_create_one_student(test_engine, client_for):
    """The second request waits for the first transaction, then gets a 409."""
    with Session(test_engine) as setup:
        inst = _institution(setup, "ex402-race")
        user = _user(setup, inst, "students:manage")
        inst_id, user_id, role_id = inst.id, user.id, user.roles[0].id

    result: dict = {}
    try:
        with Session(test_engine) as first, Session(test_engine) as second:
            first.add(Student(institution_id=inst_id, external_id=IDENTIFIER))
            first.flush()
            client = client_for(second, second.get(User, user_id))

            def _post():
                result["resp"] = client.post(URL, json={"external_id": IDENTIFIER})

            thread = threading.Thread(target=_post, daemon=True)
            thread.start()
            thread.join(timeout=1)
            assert thread.is_alive(), "request must wait for the open transaction"
            first.commit()
            thread.join(timeout=20)

        assert result["resp"].status_code == 409
        assert result["resp"].json()["error_code"] == "students_external_id_exists"
        with Session(test_engine) as check:
            assert check.query(Student).filter_by(institution_id=inst_id).count() == 1
    finally:
        _remove(test_engine, inst_id, user_id, role_id)
