/**
 * Error codes reachable through `StudentsService`.
 *
 * BACKEND CODE (TF-773 PR 2d). `core/backend/api/students.py` raised two plain
 * `HTTPException(404, detail="Studi nicht gefunden")` — the detail page's and
 * the history endpoint's — and PR 2d put both on one `api_error()`:
 *
 *   students_not_found  404, get student / get history
 *
 * One code for both because the sentence is the same statement about the same
 * row; nothing distinguishes them for a reader. That restores the «Studi nicht
 * gefunden» TF-772 PR 7 recorded as lost on the history page, in four
 * languages instead of one.
 *
 * Note the near-twin in `studentClasses.ts`: `student_classes_student_not_found`
 * has the identical German text but belongs to `student_classes.py`'s
 * add-member endpoint. Same sentence, two routers, one prefix each.
 *
 * `create_student` (EXAMCRAFT-402) adds three more backend codes:
 *
 *   students_create_failed       500, also the fallback of the operation
 *   students_external_id_busy    409, an open transaction is adding it
 *   students_external_id_exists  409, identifier taken in this institution
 *
 * Correcting and deleting (EXAMCRAFT-408):
 *
 *   students_busy                  409, another transaction (e.g. an import) holds the row or identifier
 *   students_delete_blocked        409, params `results` and `assessments`
 *   students_delete_blocked_other  409, rows in a table core does not know
 *   students_delete_failed         500, also the fallback of the operation
 *   students_update_failed         500, also the fallback of the operation
 *
 * Erasure on request, with all results (EXAMCRAFT-410):
 *
 *   students_erasure_failed       500, also the fallback of the operation
 *   students_erasure_job_running  409, an import, grading or transfer is active
 *   students_erasure_mismatch     400, typed identifier is not the student's
 *
 * Merging two entries of the same person (EXAMCRAFT-409):
 *
 *   students_merge_blocked_other    409, rows in a table core does not know
 *   students_merge_changed          409, identifier or name is no longer the confirmed one
 *   students_merge_deleted_answers  409, both have attempts without a start time whose
 *                                   answers were deleted by retention
 *   students_merge_failed           500, also the fallback of the operation
 *   students_merge_job_running      409, an import, grading or transfer is active
 *   students_merge_same_entry       400, both ids are the same
 *   students_merge_shared_exams     409, param `count`
 *
 * FRONTEND-ONLY FALLBACKS, one per operation:
 *
 *   students_history_load_failed
 *   students_list_failed  (also 500 of the search for an erasure)
 */
export const STUDENTS_ERROR_CODES = [
  'students_busy',
  'students_create_failed',
  'students_delete_blocked',
  'students_delete_blocked_other',
  'students_delete_failed',
  'students_erasure_failed',
  'students_erasure_job_running',
  'students_erasure_mismatch',
  'students_external_id_busy',
  'students_external_id_exists',
  'students_history_load_failed',
  'students_list_failed',
  'students_merge_blocked_other',
  'students_merge_changed',
  'students_merge_deleted_answers',
  'students_merge_failed',
  'students_merge_job_running',
  'students_merge_same_entry',
  'students_merge_shared_exams',
  'students_not_found',
  'students_update_failed',
] as const;
