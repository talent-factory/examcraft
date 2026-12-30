/**
 * Frontend-only (EXAMCRAFT-429): nginx rejects a body above its
 * `client_max_body_size` with an HTML page, so a 413 can arrive without an
 * `error_code`. `selectCode` then uses this code instead of the caller's
 * fallback. The sentence names no size: the limit depends on the path, and a
 * file within the documented limit must not be told that it exceeds it.
 */
export const UPLOAD_ERROR_CODES = ['upload_too_large'] as const;
