/**
 * Error codes reachable through the AI editing panel (EXAMCRAFT-232).
 *
 * The backend codes are raised by `premium/backend/api/v1/ai_assist.py` and the
 * gate `premium/backend/services/ai_edit_gate.py` and copied verbatim from
 * `premium/backend/locales/t.*.json`. The `ai_check_*` codes of the LLM check
 * (EXAMCRAFT-230) are not registered: no frontend code calls that endpoint yet.
 *
 * `ai_assist_failed` has no backend counterpart: it is the fallback for a
 * network failure or a body without `error_code`.
 */
export const AI_ERROR_CODES = [
  'ai_assist_audit_failed',
  'ai_assist_base_outdated',
  'ai_assist_failed',
  'ai_assist_response_invalid',
  'ai_assist_target_invalid',
  'ai_assist_unavailable',
  'ai_edit_quota_exceeded',
  'ai_edit_tier_insufficient',
] as const;
