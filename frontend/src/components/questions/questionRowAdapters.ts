import type { QuestionReview } from '../../types/review';
import type { ApprovedQuestion } from '../../types/composer';
import type { QuestionRowData } from './QuestionRow';

/** Catalog item → row data. `has_open_version`: head differs from the approved version. */
export function reviewToRowData(q: QuestionReview): QuestionRowData {
  return {
    id: q.id,
    question_text: q.question_text,
    question_type: q.question_type,
    difficulty: q.difficulty,
    bloom_level: q.bloom_level,
    ln_level: q.ln_level,
    topic: q.topic,
    competency: q.competency ? { code: q.competency.code, title: q.competency.title } : null,
    documents: q.source_documents,
    tags: q.tags,
    usage_count: q.usage_count,
    version_number: q.version_number,
    has_open_version:
      q.current_approved_version_id != null &&
      q.version_id != null &&
      q.version_id !== q.current_approved_version_id,
    archived: Boolean(q.archived_at),
  };
}

/** Pool item (approved questions only) → row data. */
export function approvedToRowData(q: ApprovedQuestion): QuestionRowData {
  return {
    id: q.id,
    question_text: q.question_text,
    question_type: q.question_type,
    difficulty: q.difficulty,
    bloom_level: q.bloom_level,
    topic: q.topic,
    tags: q.tags,
    usage_count: q.usage_count,
  };
}
