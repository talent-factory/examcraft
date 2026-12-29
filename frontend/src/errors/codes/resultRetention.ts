/**
 * Error codes of `ResultRetentionService` (EXAMCRAFT-301).
 *
 * Backend codes (`core/backend/api/result_retention.py`):
 *   result_retention_confirmation_required  409, shortening without a yes
 *   result_retention_grade_shorter          422, grade period < answer period
 *   result_retention_save_failed            503, audit entry not writable;
 *                                           also the fallback for saving
 *
 * Frontend-only fallback: result_retention_load_failed
 */
export const RESULT_RETENTION_ERROR_CODES = [
  'result_retention_confirmation_required',
  'result_retention_grade_shorter',
  'result_retention_load_failed',
  'result_retention_save_failed',
] as const;
