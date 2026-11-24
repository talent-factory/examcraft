"""EXAMCRAFT-206: exam_questions.question_version_id is NOT NULL."""

import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from datetime import date

from models.auth import Institution
from models.exam import Exam, ExamQuestion
from models.question_review import QuestionReview
from services import question_version_service as qvs


def _exam_and_question(db):
    inst = Institution(name="EC206 Inst", slug="ec206-inst")
    db.add(inst)
    db.flush()
    exam = Exam(
        title="EC206",
        course="EC206",
        exam_date=date(2026, 5, 15),
        passing_percentage=50.0,
        total_points=1.0,
        status="draft",
        language="de",
        institution_id=inst.id,
    )
    q = QuestionReview(
        question_text="Q?",
        question_type="open_ended",
        difficulty="easy",
        topic="T",
        institution_id=inst.id,
        review_status="approved",
    )
    db.add_all([exam, q])
    db.flush()
    return exam, q


def test_position_without_version_violates_constraint(test_db, no_autopin_version):
    exam, q = _exam_and_question(test_db)
    test_db.add(ExamQuestion(exam_id=exam.id, question_id=q.id, position=1, points=1.0))
    with pytest.raises(IntegrityError, match="question_version_id"):
        test_db.flush()
    test_db.rollback()


def test_position_with_pinned_version_is_accepted(test_db, no_autopin_version):
    exam, q = _exam_and_question(test_db)
    qvs.ensure_first_version(test_db, q)
    version = qvs.get_current_approved_version(q)
    eq = ExamQuestion(
        exam_id=exam.id,
        question_id=q.id,
        question_version_id=version.id,
        position=1,
        points=1.0,
    )
    test_db.add(eq)
    test_db.flush()
    assert eq.question_version_id == version.id


_MIGRATION = (
    Path(__file__).resolve().parent.parent
    / "alembic"
    / "versions"
    / "2026_11_24_ec206_eq_version_not_null.py"
)


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location(
        "ec206_eq_version_not_null", _MIGRATION
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _is_nullable(conn) -> bool:
    return (
        conn.execute(
            text(
                "SELECT is_nullable FROM information_schema.columns "
                "WHERE table_name = 'exam_questions' "
                "AND column_name = 'question_version_id'"
            )
        ).scalar_one()
        == "YES"
    )


def test_migration_revision_id_fits_limit(migration):
    assert len(migration.revision) <= 32


def test_migration_aborts_with_position_without_version_then_succeeds(
    test_db, migration, no_autopin_version
):
    exam, q = _exam_and_question(test_db)
    conn = test_db.connection()
    conn.execute(
        text(
            "ALTER TABLE exam_questions ALTER COLUMN question_version_id DROP NOT NULL"
        )
    )
    eq = ExamQuestion(exam_id=exam.id, question_id=q.id, position=1, points=1.0)
    test_db.add(eq)
    test_db.flush()

    with Operations.context(MigrationContext.configure(conn)):
        with pytest.raises(RuntimeError, match="Migration abgebrochen") as exc:
            migration.upgrade()
        assert f"({eq.id}, {q.id})" in str(exc.value)
        assert _is_nullable(conn)

        qvs.ensure_first_version(test_db, q)
        eq.question_version_id = qvs.get_current_approved_version(q).id
        test_db.flush()
        migration.upgrade()
        assert not _is_nullable(conn)

        migration.downgrade()
        assert _is_nullable(conn)
