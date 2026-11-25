/**
 * Error codes reachable through `ReviewService` (TF-772 PR 2).
 *
 * All of them are raised by `core/backend/api/question_review.py` and copied
 * verbatim from `core/backend/locales/t.*.json` — see `documents.ts` for why
 * the specific codes are registered rather than one generic per method.
 *
 * `archive_failed`, `archive_already_archived`, `archive_not_archived`,
 * `delete_failed`, `delete_in_exam`, `delete_requires_archive` and
 * `restore_failed` carry no `review_` prefix. That is not a transcription
 * slip: the review router really emits them unprefixed — respectively
 * question_review.py:1198, :1174, :1218, :1298, :1150, :1145 and :1242 —
 * and the identity rule says the frontend key is the backend's `error_code`
 * verbatim. Renaming them here to look tidier would break the one property the
 * rule buys — that a code seen in a backend log can be grepped for in the
 * frontend locales. The `exam_archive_*` / `exam_restore_failed` keys in the
 * backend locales are the *exams* router's separate set; they are not these.
 *
 * `bulk_tags_*`, `review_bulk_item_failed` and the two `questions_has_*_version_invalid`
 * codes belong to the EXAMCRAFT-202 bulk routes and catalog filters.
 *
 * `questions_limit_invalid`, `questions_sort_invalid`, `questions_status_invalid`
 * and `questions_document_ids_invalid` (EXAMCRAFT-194/196) come from the shared
 * list-query validation in `utils/question_query.py`, which both the catalog
 * (`GET /questions/review`) and the pool (`GET /exams/approved-questions`,
 * `ComposerService`) call. They are registered once, here, because the registry
 * forbids duplicates across files; `exams_tag_ids_invalid` stays in `exams.ts`.
 * `limit`, `sort` and `status` carry the backend's `allowed` parameter.
 * `questions_status_invalid` is catalog-only: the pool does not call
 * `validate_status`, so `ComposerService` cannot receive it.
 *
 * No frontend-only fallback codes: every ReviewService method maps to a
 * question_review.py endpoint that has a localized generic failure code.
 * `getReviewStatistics` shares `GET /api/v1/questions/review` with
 * `getReviewQueue` and therefore shares `review_fetch_queue_failed`.
 */
export const REVIEW_ERROR_CODES = [
  'archive_already_archived',
  'archive_failed',
  'archive_not_archived',
  'bulk_tags_empty',
  'bulk_tags_no_change',
  'bulk_tags_overlap',
  'delete_failed',
  'delete_in_exam',
  'delete_requires_archive',
  'restore_failed',
  'questions_document_ids_invalid',
  'questions_has_approved_version_invalid',
  'questions_has_open_version_invalid',
  'questions_limit_invalid',
  'questions_sort_invalid',
  'questions_status_invalid',
  'review_add_comment_failed',
  'review_approve_failed',
  'review_bulk_item_failed',
  'review_create_failed',
  'review_edit_failed',
  'review_fetch_comments_failed',
  'review_fetch_history_failed',
  'review_fetch_question_failed',
  'review_fetch_queue_failed',
  'review_fetch_versions_failed',
  'review_four_eyes_principle',
  'review_invalid_status_for_review',
  'review_invalid_status_for_withdraw',
  'review_open_version_exists',
  'review_question_archived_locked',
  'review_question_locked_approved',
  'review_question_not_found',
  'review_reason_required',
  'review_reject_failed',
  'review_restore_version_failed',
  'review_start_failed',
  'review_version_conflict',
  'review_version_not_found',
  'review_version_not_open',
  'review_withdraw_failed',
] as const;
