"""Model tests for competency frameworks (TF-400)."""

from models.competency import (
    CompetencyFramework,
    CompetencyFrameworkVisibility,
    Competency,
)
from services.question_content import content_of
from services.question_version_service import create_question


def _institution(test_db):
    from models.auth import Institution

    inst = Institution(
        name="HKP Testschule",
        slug="hkp-testschule",
        subscription_tier="professional",
        max_users=10,
        max_documents=100,
        max_questions_per_month=1000,
    )
    test_db.add(inst)
    test_db.commit()
    test_db.refresh(inst)
    return inst


def test_create_framework_with_competencies(test_db):
    inst = _institution(test_db)
    fw = CompetencyFramework(
        name="Modul B – Wirkungsvoll kommunizieren",
        module_code="B",
        description="HKB-Beschreibung",
        rendered_text="# HKB ...\n### B1 ...",
        language="de",
        institution_id=inst.id,
        visibility="institution",
    )
    test_db.add(fw)
    test_db.flush()

    c1 = Competency(
        framework_id=fw.id,
        code="B1",
        title="… adressatengerecht kommunizieren",
        descriptors=[{"text": "Sie setzen Kommunikationsmodelle ein.", "ln_level": 2}],
        position=1,
    )
    test_db.add(c1)
    test_db.commit()

    loaded = test_db.query(CompetencyFramework).filter_by(id=fw.id).one()
    assert loaded.module_code == "B"
    # TF-644: visibility is a CompetencyFrameworkVisibility enum member,
    # no longer a plain string (native PG enum instead of String(20)+CHECK).
    assert loaded.visibility == CompetencyFrameworkVisibility.INSTITUTION
    assert loaded.is_archived is False
    assert loaded.competencies[0].code == "B1"
    assert loaded.competencies[0].descriptors[0]["ln_level"] == 2


def test_visibility_rejects_bad_value(test_db):
    """TF-644: since the promotion to a native PG enum
    (``competencyframeworkvisibility``), visibility is no longer a plain
    String+CHECK — an unknown value fails as a ``DataError`` (invalid enum
    label) instead of an ``IntegrityError`` (CHECK constraint violation,
    the TF-400 status quo).
    """
    import pytest
    from sqlalchemy.exc import DataError

    inst = _institution(test_db)
    fw = CompetencyFramework(
        name="Bad", rendered_text="x", institution_id=inst.id, visibility="public"
    )
    test_db.add(fw)
    with pytest.raises(DataError):
        test_db.commit()
    test_db.rollback()


def test_duplicate_competency_code_rejected(test_db):
    import pytest
    from sqlalchemy.exc import IntegrityError

    inst = _institution(test_db)
    fw = CompetencyFramework(
        name="M", rendered_text="x", institution_id=inst.id, visibility="institution"
    )
    test_db.add(fw)
    test_db.flush()
    test_db.add(Competency(framework_id=fw.id, code="B1", title="a", position=1))
    test_db.add(Competency(framework_id=fw.id, code="B1", title="b", position=2))
    with pytest.raises(IntegrityError):
        test_db.commit()
    test_db.rollback()


def test_deleting_framework_cascades_competencies(test_db):
    inst = _institution(test_db)
    fw = CompetencyFramework(
        name="M", rendered_text="x", institution_id=inst.id, visibility="institution"
    )
    test_db.add(fw)
    test_db.flush()
    test_db.add(Competency(framework_id=fw.id, code="A1", title="t", position=1))
    test_db.commit()

    test_db.delete(fw)
    test_db.commit()
    assert test_db.query(Competency).count() == 0


def test_deleting_competency_sets_question_review_competency_id_null(test_db):
    """FK ondelete=SET NULL: deleting a Competency leaves the referencing
    QuestionReview alive with competency_id=NULL and an unchanged ln_level.
    This is the contract that _sync_competencies_from_text deliberately
    never deletes for (otherwise question taggings would be lost)."""
    from models.question_review import QuestionReview

    inst = _institution(test_db)
    fw = CompetencyFramework(
        name="M", rendered_text="x", institution_id=inst.id, visibility="institution"
    )
    test_db.add(fw)
    test_db.flush()
    comp = Competency(framework_id=fw.id, code="B3", title="t", position=1)
    test_db.add(comp)
    test_db.flush()
    q = create_question(
        test_db,
        content={
            "question_text": "Frage?",
            "question_type": "single_choice",
            "difficulty": "medium",
            "topic": "Kommunikation",
            "competency_id": comp.id,
            "ln_level": 3,
        },
        institution_id=inst.id,  # TF-642: default visibility='institution' requires this
    )
    test_db.add(q)
    test_db.commit()
    qid = q.id

    test_db.delete(comp)
    test_db.commit()
    test_db.expire_all()

    survived = test_db.query(QuestionReview).filter_by(id=qid).one()
    assert content_of(survived).competency_id is None  # SET NULL, question survives
    assert content_of(survived).ln_level == 3  # unchanged


def test_db_level_cascade_deletes_competencies_on_framework_delete(test_db):
    """ON DELETE CASCADE on competencies.framework_id also applies to a
    DELETE that bypasses the ORM relationship (e.g. bulk delete) — the
    relationship cascade alone wouldn't cover that."""
    from sqlalchemy import text

    inst = _institution(test_db)
    fw = CompetencyFramework(
        name="M", rendered_text="x", institution_id=inst.id, visibility="institution"
    )
    test_db.add(fw)
    test_db.flush()
    test_db.add(Competency(framework_id=fw.id, code="A1", title="t", position=1))
    test_db.commit()
    fid = fw.id

    test_db.execute(text("DELETE FROM competency_frameworks WHERE id = :i"), {"i": fid})
    test_db.commit()
    assert test_db.query(Competency).filter_by(framework_id=fid).count() == 0


def test_question_review_links_competency(test_db):
    from models.question_review import QuestionReview

    inst = _institution(test_db)
    fw = CompetencyFramework(
        name="M", rendered_text="x", institution_id=inst.id, visibility="institution"
    )
    test_db.add(fw)
    test_db.flush()
    comp = Competency(framework_id=fw.id, code="B3", title="t", position=1)
    test_db.add(comp)
    test_db.flush()

    q = create_question(
        test_db,
        content={
            "question_text": "Frage?",
            "question_type": "single_choice",
            "difficulty": "medium",
            "topic": "Kommunikation",
            "competency_id": comp.id,
            "ln_level": 3,
        },
        institution_id=inst.id,  # TF-642: default visibility='institution' requires this
    )
    test_db.add(q)
    test_db.commit()

    loaded = test_db.query(QuestionReview).filter_by(id=q.id).one()
    assert content_of(loaded).competency_id == comp.id
    assert content_of(loaded).ln_level == 3
    assert content_of(loaded).bloom_level is None  # distinct
