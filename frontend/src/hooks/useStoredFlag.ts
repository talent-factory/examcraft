/**
 * Boolean UI preference remembered per browser (EXAMCRAFT-267).
 *
 * There is no backend store for general user settings yet (only
 * `preferred_language`), so the choice lives in localStorage. Every access is
 * guarded: private mode or blocked site data must never break the page, the
 * flag then simply falls back to its default and is not remembered.
 */
import { useCallback, useState } from 'react';

/**
 * The only keys this hook may write. The localStorage allowlist test
 * (EXAMCRAFT-137) cannot resolve a variable key, so the type is the guard:
 * a new flag needs a new entry here and in that test.
 */
export type StoredFlagKey = 'examcraft_review_expert_mode' | 'examcraft_review_ai_aside_collapsed';

function read(key: StoredFlagKey, fallback: boolean): boolean {
  try {
    const raw = window.localStorage.getItem(key);
    if (raw === 'true') return true;
    if (raw === 'false') return false;
  } catch {
    /* storage unavailable: use the default */
  }
  return fallback;
}

export function useStoredFlag(key: StoredFlagKey, fallback: boolean): [boolean, (value: boolean) => void] {
  const [value, setValue] = useState<boolean>(() => read(key, fallback));

  const update = useCallback(
    (next: boolean) => {
      setValue(next);
      try {
        window.localStorage.setItem(key, String(next));
      } catch {
        /* not remembered, still applied for this visit */
      }
    },
    [key],
  );

  return [value, update];
}
