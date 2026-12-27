import { APP_ERROR_CODES } from '../AppError';
import de from '../../locales/de/translation.json';
import en from '../../locales/en/translation.json';
import fr from '../../locales/fr/translation.json';
// Named itLocale, not `it` — `it` is Jest's global test function, and
// shadowing it with this import silently breaks every it(...) call below
// (TypeError: ... is not a function, since it becomes the JSON object).
import itLocale from '../../locales/it/translation.json';

/**
 * Closes the loop AppError.ts's doc comment promises: `AppErrorCode` makes
 * "the code is a valid, translated key" a compile-time contract for callers,
 * but nothing enforced that every code IN the registry actually resolves to
 * a translation — a code could be added to APP_ERROR_CODES and merged
 * without ever getting a locale entry, and it would only fail at runtime
 * (silently, via translateError's fallback) the first time that error path
 * fired. This test makes that a CI failure instead, in all four locales.
 *
 * Deliberately does not check the reverse direction (an `errors.*` locale
 * key with no matching AppErrorCode) — a key such as `errors.network` is a
 * legitimate translateError() fallback key, not an AppError code, and
 * distinguishing those from real orphans needs more than a JSON walk — a
 * "forward-only, documented scope" tradeoff.
 */

const ERROR_KEY_PREFIX = 'errors.';

function resolveKey(obj: Record<string, unknown>, key: string): unknown {
  return key.split('.').reduce<unknown>((current, part) => {
    if (current == null || typeof current !== 'object') return undefined;
    return (current as Record<string, unknown>)[part];
  }, obj);
}

const LOCALES: Array<[string, Record<string, unknown>]> = [
  ['de', de],
  ['en', en],
  ['fr', fr],
  ['it', itLocale],
];

for (const [locale, translations] of LOCALES) {
  describe(`AppErrorCode → errors.<code> Übersetzung (${locale})`, () => {
    for (const code of APP_ERROR_CODES) {
      it(`${code} hat einen Übersetzungs-Eintrag`, () => {
        const value = resolveKey(translations, `${ERROR_KEY_PREFIX}${code}`);
        expect(typeof value).toBe('string');
        expect((value as string).length).toBeGreaterThan(0);
      });
    }
  });
}

/**
 * The flat snake_case rule (ADR 0005, addendum TF-996). The lookup above
 * splits on `.`, so a code `foo.barFailed` with a nested locale entry would
 * pass it; these two checks are what rejects that form.
 */
it('jeder Code ist flacher snake_case', () => {
  expect(APP_ERROR_CODES.filter((code) => !/^[a-z][a-z0-9_]*$/.test(code))).toEqual([]);
});

it.each(LOCALES)('der errors-Block ist flach (%s)', (_locale, translations) => {
  const nested = Object.entries(translations.errors as Record<string, unknown>)
    .filter(([, value]) => typeof value !== 'string')
    .map(([key]) => key);
  expect(nested).toEqual([]);
});

it('APP_ERROR_CODES ist nicht leer (Sanity-Check gegen einen kaputten Import)', () => {
  expect(APP_ERROR_CODES.length).toBeGreaterThan(0);
});

it('kein Code kommt in mehr als einer codes/*.ts-Datei vor', () => {
  // The backend has an equivalent guard for its own tiers
  // (test_locale_parity.py::test_tier_schluessel_sind_disjunkt) — this is
  // the frontend counterpart. A duplicate string across two `codes/*.ts`
  // files would silently let one file's entry shadow the other's without
  // TypeScript ever noticing (both are just `string` at that point).
  const seen = new Set<string>();
  const duplicates = new Set<string>();
  for (const code of APP_ERROR_CODES) {
    if (seen.has(code)) duplicates.add(code);
    seen.add(code);
  }
  expect([...duplicates]).toEqual([]);
});
