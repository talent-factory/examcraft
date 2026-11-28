"""EXAMCRAFT-217: write paths no longer fill the content columns of question_reviews."""

from datetime import datetime

import pytest

from models.question_review import QuestionReview
from models.question_version import QuestionVersion
from services import question_version_service as qvs

CONTENT = dict(
    question_text="Was ist ein Stack?",
    question_type="open_ended",
    correct_answer="LIFO",
    difficulty="easy",
    topic="Datenstrukturen",
    language="de",
    bloom_level=2,
)


@pytest.fixture
def test_institution(test_db):
    """Own institution without a fixed id (the shared test DB keeps committed rows)."""
    from models.auth import Institution

    institution = Institution(
        name="EX217 Write Paths",
        slug="ex217-write-paths",
        subscription_tier="professional",
        max_users=10,
        max_documents=100,
        max_questions_per_month=1000,
    )
    test_db.add(institution)
    test_db.flush()
    return institution


def test_create_question_writes_content_only_to_version(
    test_db, test_institution
) -> None:
    question = qvs.create_question(
        test_db,
        content=CONTENT,
        review_status="pending",
        institution_id=test_institution.id,
    )

    row = test_db.get(QuestionReview, question.id)
    assert row.question_text is None
    assert row.topic is None
    assert row.correct_answer is None
    assert row.bloom_level is None

    assert len(row.versions) == 1
    version = row.versions[0]
    assert version.version_number == 1
    assert version.question_text == "Was ist ein Stack?"
    assert version.topic == "Datenstrukturen"
    assert version.review_status == "pending"
    assert row.current_approved_version_id is None


def test_create_question_approved_sets_current_version(
    test_db, test_institution
) -> None:
    reviewed_at = datetime(2026, 11, 27, 12, 0)
    question = qvs.create_question(
        test_db,
        content=CONTENT,
        review_status="approved",
        reviewed_at=reviewed_at,
        institution_id=test_institution.id,
    )

    assert question.review_status == "approved"
    assert question.current_approved_version_id == question.versions[0].id
    assert question.versions[0].reviewed_at == reviewed_at


def test_create_question_maps_edited_to_pending(test_db, test_institution) -> None:
    question = qvs.create_question(
        test_db,
        content=CONTENT,
        review_status="edited",
        institution_id=test_institution.id,
    )

    assert question.versions[0].review_status == "pending"
    assert question.versions[0].reviewed_at is None
    assert question.review_status == "pending"


def test_create_question_rejects_content_on_the_question_row(
    test_db, test_institution
) -> None:
    with pytest.raises(ValueError, match="topic"):
        qvs.create_question(
            test_db,
            content=CONTENT,
            topic="falsch",
            institution_id=test_institution.id,
        )


def test_create_question_rejects_unknown_content_field(
    test_db, test_institution
) -> None:
    with pytest.raises(ValueError, match="bogus"):
        qvs.create_question(
            test_db, content={**CONTENT, "bogus": 1}, institution_id=test_institution.id
        )


def test_workflow_transition_does_not_mirror_content(test_db, test_institution) -> None:
    """A transition updates the head status but never refills the columns."""
    question = qvs.create_question(
        test_db, content=CONTENT, institution_id=test_institution.id
    )

    qvs.sync_head_status(question)

    assert question.review_status == "pending"
    assert question.question_text is None
    assert (
        test_db.query(QuestionVersion).filter_by(question_id=question.id).count() == 1
    )


def test_workflow_keeps_columns_empty_and_mirrors_status(test_db, test_institution):
    """Through approve, a new version, reject and withdraw only the status moves."""
    from models.auth import User

    user = User(
        email="ex217-wf@example.com",
        first_name="W",
        last_name="F",
        institution_id=test_institution.id,
    )
    test_db.add(user)
    test_db.flush()
    question = qvs.create_question(
        test_db, content=CONTENT, institution_id=test_institution.id
    )
    v1 = question.versions[0]

    def _check(status, approved_id):
        test_db.flush()
        assert question.review_status == status
        assert question.current_approved_version_id == approved_id
        assert question.question_text is None
        assert question.topic is None

    qvs.approve(test_db, question, user, require_second_reviewer=False)
    _check("approved", v1.id)
    assert question.reviewed_by == user.id
    assert question.reviewed_at is not None

    # An open v2 does not change what the question row mirrors.
    qvs.create_version(test_db, question, user, updates={"topic": "Neu"})
    _check("approved", v1.id)
    assert question.reviewed_by == user.id

    qvs.withdraw(test_db, question, v1.id, user, "veraltet")
    # withdrawn is stored as rejected (legacy CHECK) and nothing is current.
    _check("pending", None)


def test_sync_head_status_without_versions_is_a_noop(test_db, test_institution):
    question = QuestionReview(
        institution_id=test_institution.id, review_status="pending"
    )
    test_db.add(question)
    test_db.flush()

    qvs.sync_head_status(question)

    assert question.review_status == "pending"
