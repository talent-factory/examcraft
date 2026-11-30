"""SQL helper: content of an exam position's pinned question version (EXAMCRAFT-199)."""

from models.question_version import QuestionVersion


def pinned_column(name: str):
    """Column ``name`` of the pinned version.

    Every exam position pins a version (``exam_questions.question_version_id``
    is NOT NULL since EXAMCRAFT-206), and a version is a complete snapshot: a
    NULL in it is a real value and is never filled from the (newer) question
    row. Requires ``QuestionVersion`` joined on
    ``ExamQuestion.question_version_id``.
    """
    return getattr(QuestionVersion, name)
