"""
ExamCraft AI - Database Models (Core Package)

This package contains all SQLAlchemy ORM models for the Core application.
Premium features (Chat, Prompts) are available in the Premium package.
"""

from models.document import Document
from models.git_import_job import GitImportJob
from models.pending_prompt_vector_deletion import PendingPromptVectorDeletion
from models.pending_vector_deletion import PendingVectorDeletion

# Imported for mapper/metadata registration: question_reviews.generation_job_id
# has an FK to this table, so create_all() fails without it (TF-964).
from models.question_generation_job import QuestionGenerationJob
from models.question_review import (
    QuestionReview,
    ReviewComment,
    ReviewHistory,
    ReviewStatus,
    QuestionSourceDocument,
)
from models.question_version import QuestionVersion, QuestionVersionStatus
from models.auth import (
    User,
    Role,
    Institution,
    AuditLog,
    UserRole,
    UserStatus,
    OAuthAccount,
    OAuthProvider,
    ImpersonationSession,
)
from models.rbac import (
    Feature,
    RoleFeature,
    RBACRole,
    SubscriptionTier,
    TierQuota,
    TierFeature,
    ResourceUsage,
    PermissionAuditLog,
)
from models.subscription import (
    Subscription,
    SubscriptionStatus,
)
from models.email_event import (
    EmailEvent,
    EmailSuppressionList,
    EmailEventType,
    EmailType,
)
from models.exam import Exam, ExamQuestion, ExamStatus
from models.retention_notice import RetentionNotice
from models.tag import Tag, QuestionTag
from models.tag_merge_log import TagMergeLog
from models.competency import CompetencyFramework, Competency
from models.grading_scheme import GradingScheme
from models.student import Student, StudentClass, StudentClassMembership
from models.org_unit import OrgUnit, UserOrgUnit
from models.submission import (
    Submission,
    Attempt,
    AttemptAnswer,
    Grade,
    GradeHistory,
    ImportJob,
    MoodleConnection,
    RegradeJob,
)

__all__ = [
    "Document",
    "PendingPromptVectorDeletion",
    "PendingVectorDeletion",
    "QuestionGenerationJob",
    "QuestionReview",
    "ReviewComment",
    "ReviewHistory",
    "ReviewStatus",
    "QuestionSourceDocument",
    "QuestionVersion",
    "QuestionVersionStatus",
    "User",
    "Role",
    "Institution",
    "AuditLog",
    "UserRole",
    "UserStatus",
    "OAuthAccount",
    "OAuthProvider",
    "ImpersonationSession",
    # RBAC Models
    "Feature",
    "RoleFeature",
    "RBACRole",
    "SubscriptionTier",
    "TierQuota",
    "TierFeature",
    "ResourceUsage",
    "PermissionAuditLog",
    "Subscription",
    "SubscriptionStatus",
    # Email Event Models
    "EmailEvent",
    "EmailSuppressionList",
    "EmailEventType",
    "EmailType",
    # Exam Composer Models
    "Exam",
    "ExamQuestion",
    "ExamStatus",
    # Tag Models
    "Tag",
    "QuestionTag",
    "TagMergeLog",
    # Competency frameworks (TF-400)
    "CompetencyFramework",
    "Competency",
    # Grading schemes (system + per-institution)
    "GradingScheme",
    # Student master data
    "Student",
    "StudentClass",
    "StudentClassMembership",
    # Org-Unit-Hierarchie (Abteilung/Team)
    "OrgUnit",
    "UserOrgUnit",
    # Submissions / grades / import
    "Submission",
    "Attempt",
    "AttemptAnswer",
    "Grade",
    "GradeHistory",
    "ImportJob",
    "RegradeJob",
    "GitImportJob",
    "MoodleConnection",
    "RetentionNotice",
]
