"""Names entered by mistake do not stay stored as former names (EXAMCRAFT-471)."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from models.auth import AuditLog, User
from models.student import Student
from models.submission import Attempt, Submission
from services.audit_service import AuditService
from services.student_correction import without_values
from tests.test_ex417_former_identifiers import (
    MAIL,
    NAME,
    NEW_MAIL,
    NEW_NAME,
    _exam,
    _student,
)
from tests.test_students_create_api import (  # noqa: F401 - client_for is a fixture
    URL,
    _institution,
    _remove,
    _user,
    client_for,
)
from tests.test_students_update_delete_api import log_output  # noqa: F401

KEY = "examcraft_former_identifiers"
# A constant: a traceback in the log quotes the source line of this file.
OTHER = "Ex471 Ledig"


@pytest.fixture
def setup(test_db: Session, client_for):  # noqa: F811
    inst = _institution(test_db, "ex471")
    user = _user(test_db, inst, "students:manage")
    return inst, client_for(test_db, user)


def _attempt(db: Session, inst_id: int, student_id: int, raw) -> int:
    submission = Submission(exam_id=_exam(db, inst_id).id, student_id=student_id)
    db.add(submission)
    db.flush()
    attempt = Attempt(
        submission_id=submission.id,
        institution_id=inst_id,
        attempt_number=1,
        source="moodle_json",
        source_attempt_id=f"ex471-{submission.id}",
        raw_payload=raw,
    )
    db.add(attempt)
    db.commit()
    return attempt.id


def _former(db: Session, student_id: int):
    db.rollback()
    db.expire_all()
    return db.get(Student, student_id).former_identifiers


def _raw(db: Session, attempt_id: int):
    db.rollback()
    db.expire_all()
    return db.get(Attempt, attempt_id).raw_payload


def _audit(db: Session, student_id: int) -> list[AuditLog]:
    return (
        db.query(AuditLog)
        .filter_by(resource_type="student", resource_id=str(student_id))
        .order_by(AuditLog.id)
        .all()
    )


def _search(client, name: str):
    return client.post(f"{URL}/former-names/search", json={"name": name})


def _forget(client, student_id: int, name: str):
    return client.post(f"{URL}/{student_id}/former-names/remove", json={"name": name})


# -- comparison --------------------------------------------------------------


@pytest.mark.parametrize(
    ("wanted", "matches"),
    [
        ("Anna Lena Beispiel", True),
        ("beispiel, ANNA-LENA", True),
        ("Anna Beispiel", False),
        ("Beispiel", False),
        ("Anna Lena Beispielmann", False),
        ("...", False),
    ],
)
def test_only_the_whole_name_matches(wanted, matches):
    stored = "Anna Lena Beispiel"
    assert without_values([stored], [wanted]) == ([] if matches else [stored])


def test_decomposed_umlauts_match():
    assert without_values(["Jo\u0308rg Beispiel"], ["Jörg Beispiel"]) == []


@pytest.mark.parametrize(
    ("stored", "wanted"),
    [
        ("Ina D'Beispiel", "Ina D\u2019Beispiel"),
        ("Ina Muster-Beispiel", "Ina Muster\u2011Beispiel"),
        ("Ina Muster-Beispiel", "Ina Muster\u2013Beispiel"),
    ],
)
def test_typographic_variants_match(stored, wanted):
    assert without_values([stored], [wanted]) == []
    assert without_values([wanted], [stored]) == []


def test_address_is_not_taken_apart():
    stored = ["a.b.beispiel@example.org"]
    assert without_values(stored, ["b.a.beispiel@example.org"]) == stored


# -- while correcting --------------------------------------------------------


def test_mistaken_name_is_not_stored(test_db: Session, setup):
    inst, client = setup
    student_id = _student(test_db, inst.id)
    body = {"display_name": NEW_NAME, "mistaken_values": [NAME]}
    resp = client.patch(f"{URL}/{student_id}", json=body)
    assert resp.status_code == 200, resp.text
    assert resp.json()["display_name"] == NEW_NAME
    assert _former(test_db, student_id) is None

    (entry,) = _audit(test_db, student_id)
    data = json.dumps(entry.additional_data)
    assert "entered_by_mistake" in data
    assert NAME not in data and NEW_NAME not in data


def test_mistaken_name_is_forgotten_everywhere(test_db: Session, setup):
    """It was stored by an earlier correction; other values stay."""
    inst, client = setup
    student_id = _student(test_db, inst.id, former_identifiers=[NAME, OTHER])
    attempt_id = _attempt(
        test_db, inst.id, student_id, {"a": 1, KEY: [NAME, MAIL, OTHER]}
    )
    body = {
        "display_name": NEW_NAME,
        "external_id": NEW_MAIL,
        "mistaken_values": [MAIL, NAME],
    }
    assert client.patch(f"{URL}/{student_id}", json=body).status_code == 200
    assert _former(test_db, student_id) == [OTHER]
    assert _raw(test_db, attempt_id) == {"a": 1, KEY: [OTHER]}


def test_mistaken_value_that_is_no_longer_current(test_db: Session, setup):
    """Same request again after a lost answer, or a colleague was faster."""
    inst, client = setup
    student_id = _student(test_db, inst.id)
    url = f"{URL}/{student_id}"
    assert client.patch(url, json={"display_name": NEW_NAME}).status_code == 200
    assert _former(test_db, student_id) == [NAME]
    (entry,) = _audit(test_db, student_id)
    assert "entered_by_mistake" not in json.dumps(entry.additional_data)

    body = {"display_name": NEW_NAME, "mistaken_values": [NAME]}
    assert client.patch(url, json=body).status_code == 200
    assert _former(test_db, student_id) is None
    assert len(_audit(test_db, student_id)) == 2

    # Nothing left to do: no audit entry.
    assert client.patch(url, json=body).status_code == 200
    assert len(_audit(test_db, student_id)) == 2


def test_only_the_value_the_user_meant_is_dropped(test_db: Session, setup):
    """A colleague has replaced it by another name in the meantime."""
    inst, client = setup
    student_id = _student(
        test_db, inst.id, display_name="Ex471 Zwischenname", former_identifiers=[NAME]
    )
    body = {"display_name": NEW_NAME, "mistaken_values": [NAME]}
    assert client.patch(f"{URL}/{student_id}", json=body).status_code == 200
    assert _former(test_db, student_id) == ["Ex471 Zwischenname"]


# -- find and remove ---------------------------------------------------------


def test_find_and_remove(test_db: Session, setup):
    inst, client = setup
    student_id = _student(
        test_db, inst.id, display_name=NEW_NAME, former_identifiers=[NAME]
    )
    _student(test_db, inst.id, external_id="ex471.other@example.org")

    found = _search(client, "frühername, ex417")
    assert found.json() == [
        {"id": student_id, "external_id": MAIL, "display_name": NEW_NAME}
    ]
    assert _search(client, "Frühername").json() == []

    assert _forget(client, student_id, NAME).status_code == 204
    assert _former(test_db, student_id) is None
    # SQL NULL, not the JSON value null.
    assert test_db.execute(
        text("SELECT former_identifiers IS NULL FROM students WHERE id = :id"),
        {"id": student_id},
    ).scalar_one()
    assert _search(client, NAME).json() == []

    (entry,) = _audit(test_db, student_id)
    assert entry.action == AuditService.ACTION_UPDATE_STUDENT
    assert "former_identifiers" in json.dumps(entry.additional_data)
    assert NAME not in json.dumps(entry.additional_data)

    # Repeated: fine, but nothing happened.
    assert _forget(client, student_id, NAME).status_code == 204
    assert len(_audit(test_db, student_id)) == 1


def test_copy_that_is_only_at_an_attempt(test_db: Session, setup):
    """The EXAMCRAFT-417 migration left ordinary addresses behind there.

    PostgreSQL cannot take JSON with an escaped NUL apart.
    """
    inst, client = setup
    old = "ex471.alt@example.org"
    student_id = _student(test_db, inst.id)
    moodle = {"attempt": {"fullname": old, "text": "a\x00b"}}
    attempt_id = _attempt(test_db, inst.id, student_id, {**moodle, KEY: [old]})
    other_id = _attempt(test_db, inst.id, _other_student(test_db, inst.id), moodle)

    assert [s["id"] for s in _search(client, old.upper()).json()] == [student_id]
    assert _forget(client, student_id, old).status_code == 204
    assert _raw(test_db, attempt_id) == moodle
    assert _raw(test_db, other_id) == moodle
    assert len(_audit(test_db, student_id)) == 1
    assert _search(client, old).json() == []


def _other_student(db: Session, inst_id: int) -> int:
    return _student(db, inst_id, external_id="ex471.other@example.org")


@pytest.mark.parametrize("while_correcting", [False, True])
def test_only_the_chosen_person_changes(test_db: Session, setup, while_correcting):
    """Somebody else may really have had that name."""
    inst, client = setup
    people = [
        _student(
            test_db, inst.id, external_id=f"ex471.{n}@x.org", former_identifiers=[NAME]
        )
        for n in "ab"
    ]
    attempts = [_attempt(test_db, inst.id, p, {KEY: [NAME]}) for p in people]
    assert [s["id"] for s in _search(client, NAME).json()] == people

    if while_correcting:
        body = {"display_name": NEW_NAME, "mistaken_values": [NAME]}
        assert client.patch(f"{URL}/{people[0]}", json=body).status_code == 200
    else:
        assert _forget(client, people[0], NAME).status_code == 204
    assert [_former(test_db, p) for p in people] == [None, [NAME]]
    assert [_raw(test_db, a) for a in attempts] == [{}, {KEY: [NAME]}]
    assert [s["id"] for s in _search(client, NAME).json()] == people[1:]


def test_other_institution(test_db: Session, setup):
    _, client = setup
    other = _institution(test_db, "ex471-b")
    student_id = _student(test_db, other.id, former_identifiers=[NAME])
    attempt_id = _attempt(test_db, other.id, student_id, {KEY: [NAME]})
    assert _search(client, NAME).json() == []
    assert _forget(client, student_id, NAME).status_code == 404
    assert _former(test_db, student_id) == [NAME]
    assert _raw(test_db, attempt_id) == {KEY: [NAME]}


@pytest.mark.parametrize(
    ("slug", "expected"), [("ex471-personal", [200, 204]), ("ex471-schule", [403, 403])]
)
def test_same_people_as_for_an_erasure(
    test_db: Session,
    client_for,  # noqa: F811
    slug,
    expected,
):
    inst = _institution(test_db, slug)
    client = client_for(test_db, _user(test_db, inst, "create_questions"))
    student_id = _student(test_db, inst.id, former_identifiers=[NAME])
    responses = [_search(client, NAME), _forget(client, student_id, NAME)]
    assert [r.status_code for r in responses] == expected


def test_not_while_impersonating(test_db: Session, setup, monkeypatch):
    inst, client = setup
    student_id = _student(test_db, inst.id, former_identifiers=[OTHER])
    monkeypatch.setattr("utils.auth_utils.get_impersonation_context", object)
    url = f"{URL}/{student_id}"
    body = {"display_name": NEW_NAME, "mistaken_values": [OTHER]}
    for resp in (
        _search(client, OTHER),
        _forget(client, student_id, OTHER),
        client.patch(url, json=body),
    ):
        assert resp.status_code == 403
        assert resp.json()["error_code"] == "impersonation_action_locked"
    assert _former(test_db, student_id) == [OTHER]


def test_without_audit_entry_nothing_is_removed(test_db: Session, setup, monkeypatch):
    inst, client = setup
    student_id = _student(test_db, inst.id, former_identifiers=[NAME])

    def _fails(*, db, **_kwargs):
        db.rollback()

    monkeypatch.setattr(AuditService, "log_action", _fails)
    assert _forget(client, student_id, NAME).status_code == 500
    assert _former(test_db, student_id) == [NAME]


def test_no_statement_or_log_names_the_person(
    test_db: Session,
    setup,
    log_output,  # noqa: F811
    monkeypatch,
):
    """Except ``set_config``, which cannot wait for a lock."""
    inst, client = setup
    student_id = _student(
        test_db,
        inst.id,
        display_name=NEW_NAME,
        former_identifiers=[NAME, OTHER],
    )
    seen: list[str] = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        if "set_config" not in statement:
            seen.append(f"{statement} {parameters}")

    engine = test_db.get_bind()
    event.listen(engine, "before_cursor_execute", _record)
    try:
        assert len(_search(client, NAME).json()) == 1
        assert _forget(client, student_id, NAME).status_code == 204
    finally:
        event.remove(engine, "before_cursor_execute", _record)
    assert _former(test_db, student_id) == [OTHER]
    assert seen
    assert NAME not in "\n".join(seen) and OTHER not in "\n".join(seen)

    def _broken(*_args):
        test_db.execute(text("SELECT :n FROM missing_ex471"), {"n": f"{NAME} {OTHER}"})

    monkeypatch.setattr("api.students.remove_from_attempts", _broken)
    resp = _forget(client, student_id, OTHER)
    assert resp.json()["error_code"] == "students_update_failed"
    assert _former(test_db, student_id) == [OTHER]
    assert log_output and OTHER not in "\n".join(log_output)

    log_output.clear()
    monkeypatch.setattr("api.students.find_by_former_identifier", _broken)
    resp = _search(client, NAME)
    assert resp.json()["error_code"] == "students_list_failed"
    assert log_output and NAME not in "\n".join(log_output)


@pytest.fixture
def committed(test_engine):
    """Rows that other connections can see."""
    with Session(test_engine) as db:
        inst = _institution(db, "ex471-lock")
        user = _user(db, inst, "students:manage")
        ids = inst.id, user.id, user.roles[0].id
        student_id = _student(db, inst.id, former_identifiers=[NAME])
    yield ids[1], student_id
    _remove(test_engine, *ids)


def test_busy_row(test_engine, committed, client_for):  # noqa: F811
    user_id, student_id = committed
    with Session(test_engine) as other, Session(test_engine) as db:
        client = client_for(db, db.get(User, user_id))
        other.query(Student).filter_by(id=student_id).with_for_update().one()
        resp = _forget(client, student_id, NAME)
        assert resp.status_code == 409
        assert resp.json()["error_code"] == "students_busy"
        other.rollback()
        assert _former(db, student_id) == [NAME]
