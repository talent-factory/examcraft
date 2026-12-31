/**
 * An erasure interrupted by the step-up login (EXAMCRAFT-410).
 *
 * Only row ids are kept, no identifier and no name. Bound to the user, because
 * the login can end in a different account.
 */
import {
  clearSessionSnapshot,
  readSessionSnapshot,
  writeSessionSnapshot,
} from '../../utils/sessionSnapshot';

const KEY = 'pending-student-erasure';
const VERSION = 1;
const MAX_AGE_MS = 10 * 60 * 1000;

interface PendingErasure {
  studentId: number;
  userId: number;
  savedAt: number;
}

export function savePendingErasure(studentId: number, userId: number): void {
  writeSessionSnapshot<PendingErasure>(KEY, VERSION, {
    studentId,
    userId,
    savedAt: Date.now(),
  });
}

/** Read and remove it; null if there is none for this user. */
export function takePendingErasure(userId: number | undefined): number | null {
  const pending = readSessionSnapshot<PendingErasure>(KEY, VERSION);
  if (!pending || userId === undefined) return null;
  clearSessionSnapshot(KEY);
  const valid =
    Number.isInteger(pending.studentId) &&
    pending.userId === userId &&
    Date.now() - pending.savedAt <= MAX_AGE_MS;
  return valid ? pending.studentId : null;
}
