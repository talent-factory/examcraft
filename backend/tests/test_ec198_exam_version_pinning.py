"""EXAMCRAFT-198: Prüfungen pinnen die Fragen-Version, Übernahme-Endpunkt."""

import pytest

from models.exam import Exam, ExamQuestion
from models.question_version import QuestionVersion
from models.student import Student
from models.submission import Submission
from tests.review_workflow_support import (
    BASE,
    EDIT,
    REVIEW,
    login,
    make_institution,
    make_question,
    make_user,
)
from tests.test_ec189_review_workflow import _approve_flow, _versions


# wf_db and wf_client come from conftest.py (real DB, real permissions).
@pytest.fixture()
def world(wf_world):
    return wf_world


EXAMS = "/api/v1/exams"


def _setup(wf_db, wf_client, world, two_versions=True):
    inst, author, reviewer = world
    exam_user = make_user(wf_db, inst.id, [EDIT, REVIEW, "create_exams"])
    q = make_question(wf_db, inst.id, author.id)
    wf_db.commit()
    _approve_flow(wf_client, reviewer, q.id)
    login(wf_client, exam_user)
    resp = wf_client.post(f"{EXAMS}/", json={"title": "Pin-Prüfung"})
    assert resp.status_code == 201, resp.text
    exam_id = resp.json()["id"]
    resp = wf_client.post(f"{EXAMS}/{exam_id}/questions", json={"question_ids": [q.id]})
    assert resp.status_code == 200, resp.text
    if two_versions:
        login(wf_client, author)
        wf_client.put(f"{BASE}/{q.id}/edit", json={"question_text": "Zweite Fassung"})
        _approve_flow(wf_client, reviewer, q.id)
    login(wf_client, exam_user)
    return q, exam_id, exam_user, reviewer


def test_add_question_pins_current_approved_version(wf_db, wf_client, world):
    q, exam_id, _, _ = _setup(wf_db, wf_client, world, two_versions=False)
    v1 = _versions(wf_db, q.id)[0]
    eq = wf_db.query(ExamQuestion).filter_by(exam_id=exam_id).one()
    assert eq.question_version_id == v1.id


def test_detail_shows_pinned_content_and_newer_hint(wf_db, wf_client, world):
    q, exam_id, _, _ = _setup(wf_db, wf_client, world)
    v1, v2 = _versions(wf_db, q.id)
    row = wf_client.get(f"{EXAMS}/{exam_id}").json()["questions"][0]
    assert row["question_text"] == "Was ist ein Heap-Speicher?"
    assert row["version_number"] == 1
    assert row["newer_version"] == {"id": v2.id, "version_number": 2}


def test_adopt_repins_and_resets_moodle_reference(wf_db, wf_client, world):
    q, exam_id, _, _ = _setup(wf_db, wf_client, world)
    v1, v2 = _versions(wf_db, q.id)
    eq = wf_db.query(ExamQuestion).filter_by(exam_id=exam_id).one()
    eq.external_refs = {"moodle_slot": 1, "moodle_quiz_id": 5, "moodle_question_id": 9}
    eq.points = 7.0
    wf_db.commit()

    diff = wf_client.get(f"{EXAMS}/{exam_id}/questions/{eq.id}/version-diff").json()
    assert any(f["field"] == "question_text" and f["changed"] for f in diff["fields"])

    resp = wf_client.post(f"{EXAMS}/{exam_id}/questions/{eq.id}/adopt-version")
    assert resp.status_code == 200, resp.text
    assert resp.json()["moodle_reference_reset"] is True
    row = resp.json()["exam"]["questions"][0]
    assert row["question_text"] == "Zweite Fassung"
    assert row["newer_version"] is None
    wf_db.expire_all()
    eq = wf_db.query(ExamQuestion).filter_by(exam_id=exam_id).one()
    assert eq.question_version_id == v2.id
    assert eq.points == 7.0
    assert eq.external_refs == {"moodle_slot": 1, "moodle_quiz_id": 5}

    again = wf_client.post(f"{EXAMS}/{exam_id}/questions/{eq.id}/adopt-version")
    assert again.status_code == 409
    assert "exams_version_already_current" in again.text


def test_adopt_blocked_for_finalized_and_with_submissions(wf_db, wf_client, world):
    q, exam_id, _, _ = _setup(wf_db, wf_client, world)
    eq = wf_db.query(ExamQuestion).filter_by(exam_id=exam_id).one()
    url = f"{EXAMS}/{exam_id}/questions/{eq.id}/adopt-version"

    student = Student(institution_id=world[0].id, external_id=f"s-{exam_id}@a.org")
    wf_db.add(student)
    wf_db.flush()
    wf_db.add(Submission(exam_id=exam_id, student_id=student.id))
    wf_db.commit()
    resp = wf_client.post(url)
    assert resp.status_code == 409
    assert "exams_adopt_has_submissions" in resp.text

    wf_db.query(Submission).filter_by(exam_id=exam_id).delete()
    # Leave no Student behind: other suites count students globally.
    wf_db.query(Student).filter_by(id=student.id).delete()
    wf_db.query(Exam).filter_by(id=exam_id).update({"status": "finalized"})
    wf_db.commit()
    resp = wf_client.post(url)
    assert resp.status_code == 400
    assert "exams_must_be_draft" in resp.text
    wf_db.expire_all()
    assert (
        wf_db.query(ExamQuestion).filter_by(exam_id=exam_id).one().question_version_id
        == _versions(wf_db, q.id)[0].id
    )


def test_finalize_names_positions_with_withdrawn_pin(wf_db, wf_client, world):
    q, exam_id, exam_user, reviewer = _setup(wf_db, wf_client, world)
    v1, _ = _versions(wf_db, q.id)
    login(wf_client, reviewer)
    assert (
        wf_client.post(
            f"{BASE}/{q.id}/versions/{v1.id}/withdraw", json={"reason": "überholt"}
        ).status_code
        == 200
    )
    login(wf_client, exam_user)
    resp = wf_client.post(f"{EXAMS}/{exam_id}/finalize")
    assert resp.status_code == 400
    assert "exams_pinned_version_withdrawn" in resp.text
    assert "1" in resp.json().get("detail", resp.text)


def test_auto_fill_pins_current_approved_version(wf_db, wf_client, world):
    q, _, exam_user, _ = _setup(wf_db, wf_client, world)
    v1, v2 = _versions(wf_db, q.id)
    resp = wf_client.post(f"{EXAMS}/", json={"title": "Auto"})
    exam_id = resp.json()["id"]
    resp = wf_client.post(f"{EXAMS}/{exam_id}/auto-fill", json={"count": 5})
    assert resp.status_code == 200, resp.text
    eq = wf_db.query(ExamQuestion).filter_by(exam_id=exam_id, question_id=q.id).one()
    assert eq.question_version_id == v2.id


def test_new_endpoints_require_create_exams_and_tenant(wf_db, wf_client, world):
    q, exam_id, _, _ = _setup(wf_db, wf_client, world)
    eq = wf_db.query(ExamQuestion).filter_by(exam_id=exam_id).one()
    inst, _, _ = world
    no_perm = make_user(wf_db, inst.id, [EDIT])
    other = make_user(wf_db, make_institution(wf_db).id, ["create_exams"])
    wf_db.commit()
    for user, expected in ((no_perm, 403), (other, 404)):
        login(wf_client, user)
        base = f"{EXAMS}/{exam_id}/questions/{eq.id}"
        assert wf_client.post(f"{base}/adopt-version").status_code == expected
        assert wf_client.get(f"{base}/version-diff").status_code == expected


def test_legacy_null_pin_and_frozen_exam(wf_db, wf_client, world):
    q, exam_id, _, _ = _setup(wf_db, wf_client, world)
    eq = wf_db.query(ExamQuestion).filter_by(exam_id=exam_id).one()
    eq.question_version_id = None
    wf_db.commit()
    row = wf_client.get(f"{EXAMS}/{exam_id}").json()["questions"][0]
    assert row["version_number"] is None and row["newer_version"] is None
    diff = wf_client.get(f"{EXAMS}/{exam_id}/questions/{eq.id}/version-diff")
    assert diff.status_code == 200 and diff.json()["pinned_version_id"] is None
    # Adopting repins a legacy position to the current approved version.
    resp = wf_client.post(f"{EXAMS}/{exam_id}/questions/{eq.id}/adopt-version")
    assert resp.status_code == 200
    # Frozen exams never show the "newer version" hint.
    wf_db.query(Exam).filter_by(id=exam_id).update({"status": "finalized"})
    wf_db.query(ExamQuestion).filter_by(id=eq.id).update(
        {"question_version_id": _versions(wf_db, q.id)[0].id}
    )
    wf_db.commit()
    row = wf_client.get(f"{EXAMS}/{exam_id}").json()["questions"][0]
    assert row["newer_version"] is None and row["version_number"] == 1


def test_auto_modes_skip_question_without_current_version(wf_db, wf_client, world):
    inst, author, reviewer = world
    q, exam_id, exam_user, _ = _setup(wf_db, wf_client, world, two_versions=False)
    bad = make_question(wf_db, inst.id, author.id, status="approved")
    wf_db.flush()
    wf_db.add(
        QuestionVersion(
            question_id=bad.id,
            version_number=1,
            question_text=bad.question_text,
            question_type="open_ended",
            difficulty="easy",
            topic="Speicher",
            review_status="withdrawn",
        )
    )
    wf_db.commit()
    resp = wf_client.post(f"{EXAMS}/", json={"title": "Auto2"})
    new_id = resp.json()["id"]
    resp = wf_client.post(f"{EXAMS}/{new_id}/auto-fill", json={"count": 10})
    assert resp.status_code == 200, resp.text
    ids = {e.question_id for e in wf_db.query(ExamQuestion).filter_by(exam_id=new_id)}
    assert q.id in ids and bad.id not in ids


def test_auto_compose_apply_pins_versions(wf_db, wf_client, world):
    q, _, _, _ = _setup(wf_db, wf_client, world)
    _, v2 = _versions(wf_db, q.id)
    new_id = wf_client.post(f"{EXAMS}/", json={"title": "Compose"}).json()["id"]
    resp = wf_client.post(f"{EXAMS}/{new_id}/auto-fill", json={"target_points": 100})
    assert resp.status_code == 200, resp.text
    eq = wf_db.query(ExamQuestion).filter_by(exam_id=new_id, question_id=q.id).one()
    assert eq.question_version_id == v2.id


def test_adopt_rejected_for_read_all_bypass_user(wf_db, wf_client, world):
    q, exam_id, _, _ = _setup(wf_db, wf_client, world)
    eq = wf_db.query(ExamQuestion).filter_by(exam_id=exam_id).one()
    inst, _, _ = world
    viewer = make_user(wf_db, inst.id, ["create_exams", "exams:read_all"])
    # The bypass only matters for exams the user could not see otherwise.
    wf_db.query(Exam).filter_by(id=exam_id).update({"visibility": "private"})
    wf_db.commit()
    login(wf_client, viewer)
    base = f"{EXAMS}/{exam_id}/questions/{eq.id}"
    assert wf_client.post(f"{base}/adopt-version").status_code == 404
    assert wf_client.get(f"{base}/version-diff").status_code == 200


def test_adopt_without_approved_version_and_ref_variants(wf_db, wf_client, world):
    q, exam_id, exam_user, reviewer = _setup(wf_db, wf_client, world)
    eq = wf_db.query(ExamQuestion).filter_by(exam_id=exam_id).one()
    url = f"{EXAMS}/{exam_id}/questions/{eq.id}/adopt-version"
    # Only slot/quiz refs: nothing to reset, refs unchanged.
    eq.external_refs = {"moodle_slot": 1, "moodle_quiz_id": 5}
    wf_db.commit()
    resp = wf_client.post(url)
    assert resp.status_code == 200
    assert resp.json()["moodle_reference_reset"] is False
    wf_db.expire_all()
    eq = wf_db.query(ExamQuestion).filter_by(exam_id=exam_id).one()
    assert eq.external_refs == {"moodle_slot": 1, "moodle_quiz_id": 5}
    # Withdraw every version: adopt needs a current approved version.
    v1, v2 = _versions(wf_db, q.id)
    login(wf_client, reviewer)
    wf_client.post(f"{BASE}/{q.id}/versions/{v2.id}/withdraw", json={"reason": "x"})
    wf_db.query(ExamQuestion).filter_by(id=eq.id).update({"question_version_id": v1.id})
    wf_db.commit()
    login(wf_client, exam_user)
    resp = wf_client.post(url)
    assert resp.status_code == 400
    assert "exams_question_not_approved" in resp.text


def test_unfinalize_blocked_with_submissions_ec197(wf_db, wf_client, world):
    """EXAMCRAFT-197: finalized exam with submissions cannot go back to draft."""
    _, exam_id, _, _ = _setup(wf_db, wf_client, world, two_versions=False)
    resp = wf_client.post(f"{EXAMS}/{exam_id}/finalize")
    assert resp.status_code == 200, resp.text

    student = Student(institution_id=world[0].id, external_id=f"u-{exam_id}@a.org")
    wf_db.add(student)
    wf_db.flush()
    wf_db.add(Submission(exam_id=exam_id, student_id=student.id))
    wf_db.commit()
    try:
        resp = wf_client.post(f"{EXAMS}/{exam_id}/unfinalize")
        assert resp.status_code == 409
        assert "exams_unfinalize_has_submissions" in resp.text
        wf_db.expire_all()
        assert wf_db.query(Exam).filter_by(id=exam_id).one().status == "finalized"
    finally:
        wf_db.query(Submission).filter_by(exam_id=exam_id).delete()
        wf_db.query(Student).filter_by(id=student.id).delete()
        wf_db.commit()

    resp = wf_client.post(f"{EXAMS}/{exam_id}/unfinalize")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "draft"
