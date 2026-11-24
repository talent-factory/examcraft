"""SQL helper: content of an exam position's pinned question version (EXAMCRAFT-199)."""

from sqlalchemy import case

from models.exam import ExamQuestion
from models.question_review import QuestionReview
from models.question_version import QuestionVersion


def pinned_column(name: str):
    """Column ``name`` of the pinned version, else of the question row.

    The switch happens per position, not per column: a version is a complete
    snapshot, so a NULL in a pinned version is a real value and must not be
    filled from the (newer) question row. Only positions without a pin
    (legacy rows) read the question row. Requires ``QuestionReview`` joined
    and ``QuestionVersion`` outer-joined on ``ExamQuestion.question_version_id``.
    """
    return case(
        (
            ExamQuestion.question_version_id.isnot(None),
            getattr(QuestionVersion, name),
        ),
        else_=getattr(QuestionReview, name),
    )
