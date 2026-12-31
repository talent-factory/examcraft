import type { TFunction } from 'i18next';

import { appErrorFromApiError, translateError } from '../../errors';
import { ApiError } from '../../services/submissionsService';

type StudentOperationFallback =
  | 'students_create_failed'
  | 'students_delete_failed'
  | 'students_erasure_failed'
  | 'students_list_failed'
  | 'students_update_failed';

/** The student no longer exists, e.g. because a colleague was faster. */
export function isStudentGone(err: unknown): boolean {
  return err instanceof ApiError && err.errorCode === 'students_not_found';
}

/** Sentence for a failed student operation; names a lost connection as such. */
export function studentErrorText(
  err: unknown,
  fallback: StudentOperationFallback,
  t: TFunction,
): string {
  return err instanceof ApiError && err.kind === 'network'
    ? t('errors.network')
    : translateError(appErrorFromApiError(err, fallback), t, `errors.${fallback}`);
}
