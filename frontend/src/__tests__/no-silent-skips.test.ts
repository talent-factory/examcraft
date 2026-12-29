/**
 * Guard: a skipped test must say why, with a ticket (EXAMCRAFT-13).
 *
 * Skips used to pile up unnoticed until whole suites had been dead for months
 * (TF-1057). Every skip therefore needs a ticket (`TF-n` or `EXAMCRAFT-n`):
 *
 *   - in the comment directly above the statement or at its end, or
 *   - in the reason of a conditional skip: `test.skip(condition, 'TF-n: …')`.
 *
 * A ticket in the test title does not count: titles name the ticket of the
 * tested feature, not the reason for the skip.
 *
 * Playwright files (`e2e/` and `scripts/promo-video/record/`, fixtures included)
 * are not linted, and `jest/no-disabled-tests` would miss `fixme` and
 * `test.describe.skip` anyway.
 * This guard checks them alone; `fixme` and `only` count there as well, on any
 * object, because fixtures rename `test` freely. For Jest tests that ESLint rule forbids skips,
 * and `jest/no-focused-tests` forbids `only`, `fit` and `fdescribe`.
 * This guard adds what the rule cannot do: demand a ticket in the
 * `eslint-disable-next-line` comment, and see `(condition ? it : it.skip)(…)`.
 *
 * The backend counterpart is `backend/tests/test_no_silent_skips.py`.
 */
import * as fs from 'fs';
import * as path from 'path';
import * as ts from 'typescript';

const FRONTEND = path.resolve(__dirname, '../..');
// Absent in the public mirror, which ships core/ only.
const SIBLING_TIERS = path.resolve(FRONTEND, '../..');

interface Mode {
  modifiers: string[];
  /** Report the modifiers on any object, not only on `it`/`test`/`describe`. */
  anyObject: boolean;
  files: RegExp;
}
const JEST: Mode = { modifiers: ['skip'], anyObject: false, files: /\.(test|spec)\.[jt]sx?$/ };
const PLAYWRIGHT: Mode = { modifiers: ['skip', 'fixme', 'only'], anyObject: true, files: /\.[jt]sx?$/ };

const ROOTS = [
  { label: 'core/frontend/e2e', dir: path.join(FRONTEND, 'e2e'), mode: PLAYWRIGHT, min: 5 },
  { label: 'core/frontend/src', dir: path.join(FRONTEND, 'src'), mode: JEST, min: 100 },
  { label: 'core/frontend/scripts', dir: path.join(FRONTEND, 'scripts'), mode: JEST, min: 0 },
  { label: 'premium/frontend/src', dir: path.join(SIBLING_TIERS, 'premium/frontend/src'), mode: JEST, min: 10 },
  // No test files yet.
  { label: 'enterprise/frontend/src', dir: path.join(SIBLING_TIERS, 'enterprise/frontend/src'), mode: JEST, min: -1 },
  // Only the Playwright testDir: its siblings hold generated reports.
  {
    label: 'scripts/promo-video/record',
    dir: path.join(SIBLING_TIERS, 'scripts/promo-video/record'),
    mode: PLAYWRIGHT,
    min: 0,
  },
];

const TICKET = /\b(?:TF|EXAMCRAFT)-\d+\b/;
const TEST_OBJECTS = new Set(['it', 'test', 'describe']);
const X_ALIASES = new Set(['xit', 'xtest', 'xdescribe']);

function testFiles(dir: string, pattern: RegExp): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return entry.name === 'node_modules' ? [] : testFiles(full, pattern);
    return pattern.test(entry.name) ? [full] : [];
  });
}

/** `test` for `test.describe.skip`, `it` for `it.concurrent.skip`. */
function rootName(node: ts.Expression): string {
  let current = node;
  while (ts.isPropertyAccessExpression(current) || ts.isCallExpression(current)) {
    current = current.expression;
  }
  return ts.isIdentifier(current) ? current.text : '';
}

/** The reason in `test.skip(condition, reason)`; never the title. */
function reasonOf(node: ts.Node): string {
  const call = node.parent;
  if (!ts.isCallExpression(call) || call.expression !== node) return '';
  const reason = call.arguments[1];
  if (!reason || !(ts.isStringLiteralLike(reason) || ts.isTemplateExpression(reason) || ts.isBinaryExpression(reason))) {
    return '';
  }
  return reason.getText();
}

/** Comment block directly above the enclosing statement, plus the one at its end. */
function commentsOf(node: ts.Node, source: ts.SourceFile): string {
  let statement = node;
  while (!ts.isStatement(statement) && statement.parent) statement = statement.parent;

  const lineOf = (pos: number) => source.getLineAndCharacterOfPosition(pos).line;
  const texts = (ts.getTrailingCommentRanges(source.text, statement.end) ?? [])
    .map((range) => source.text.slice(range.pos, range.end));
  let below = lineOf(statement.getStart());
  for (const range of (ts.getLeadingCommentRanges(source.text, statement.getFullStart()) ?? []).reverse()) {
    if (lineOf(range.end) < below - 1) break; // separated by a blank line
    texts.push(source.text.slice(range.pos, range.end));
    below = lineOf(range.pos);
  }
  return texts.join('\n');
}

/** `line: code` for every skip without a ticket. */
function silentSkips(code: string, mode: Mode, fileName = 'sample.tsx'): string[] {
  const source = ts.createSourceFile(fileName, code, ts.ScriptTarget.Latest, true);
  const found: string[] = [];
  const visit = (node: ts.Node) => {
    const isSkip =
      (ts.isPropertyAccessExpression(node) &&
        mode.modifiers.includes(node.name.text) &&
        (mode.anyObject || TEST_OBJECTS.has(rootName(node.expression)))) ||
      (ts.isIdentifier(node) && X_ALIASES.has(node.text));
    if (isSkip && !TICKET.test(`${commentsOf(node, source)}\n${reasonOf(node)}`)) {
      const line = source.getLineAndCharacterOfPosition(node.getStart()).line + 1;
      found.push(`${line}: ${node.getText()}`);
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return found;
}

describe('Übersprungene Tests brauchen einen Ticketverweis', () => {
  // A missing sibling tier means a core-only checkout. A missing core/ root is
  // a broken scan and must fail, otherwise the guard would pass vacuously.
  const present = ROOTS.filter(({ label, dir }) => label.startsWith('core/') || fs.existsSync(dir));

  it.each(present)('$label', ({ label, dir, mode, min }) => {
    const files = testFiles(dir, mode.files);
    expect(files.length).toBeGreaterThan(min);
    const offenders = files.flatMap((file) =>
      silentSkips(fs.readFileSync(file, 'utf8'), mode, file).map(
        (hit) => `${label}/${path.relative(dir, file).split(path.sep).join('/')}:${hit}`,
      ),
    );
    if (offenders.length > 0) {
      throw new Error(
        `${offenders.length} übersprungene(r) Test(s) ohne Ticketverweis. Test reparieren oder ` +
          `den Grund mit TF-n bzw. EXAMCRAFT-n im Kommentar direkt darüber nennen:\n  ${offenders.join('\n  ')}`,
      );
    }
  });
});

describe('Selbsttest des Wächters', () => {
  it('prüft e2e samt Fixtures im Playwright-Modus', () => {
    const e2e = ROOTS.find(({ label }) => label === 'core/frontend/e2e');
    expect(e2e?.mode).toBe(PLAYWRIGHT);
    const files = testFiles(e2e!.dir, e2e!.mode.files).map((file) => path.relative(e2e!.dir, file));
    expect(files).toContain(path.join('fixtures', 'auth.ts'));
  });

  it('prüft die Promo-Video-Aufnahme im Playwright-Modus', () => {
    const record = ROOTS.find(({ label }) => label === 'scripts/promo-video/record');
    expect(record?.mode).toBe(PLAYWRIGHT);
    // Located independently of SIBLING_TIERS, and via the parent: a renamed
    // record/ must fail here instead of dropping out like in a core-only checkout.
    const inCheckout = fs.existsSync(path.resolve(__dirname, '../../../../scripts/promo-video'));
    const files = fs.existsSync(record!.dir) ? fs.readdirSync(record!.dir) : [];
    expect(files).toEqual(expect.arrayContaining(inCheckout ? ['promo-video.spec.ts'] : []));
  });

  it('findet die Schwester-Tiers, wenn sie im Checkout liegen', () => {
    // Located independently of SIBLING_TIERS: a wrong path there would only
    // look like a core-only checkout.
    const repo = path.resolve(__dirname, '../../../..');
    const siblings = ['premium', 'enterprise']
      .map((tier) => path.join(repo, tier, 'frontend/src'))
      .filter((dir) => fs.existsSync(dir));
    expect(ROOTS.map(({ dir }) => dir)).toEqual(expect.arrayContaining(siblings));
  });

  it.each([
    "test.skip('x', () => {});",
    "test.describe.skip('x', () => {});",
    "test.fixme('x', () => {});",
    "test.describe.fixme('x', () => {});",
    "test.only('x', () => {});",
    "test.describe.only('x', () => {});",
    'test.skip();',
    "test.skip(!process.env.X, 'only by hand');",
    "test('x', () => { test.info().skip(); });",
    "test('x', (args, testInfo) => { testInfo.skip(); });",
    "it.skip.each([1])('x', () => {});",
    "xdescribe('x', () => {});",
    "(ok ? it : it.skip)('x', () => {});",
    'const maybe = ok ? it : it.skip;',
    // The title names the feature's ticket, not the reason for the skip.
    "test.skip('import (TF-1)', () => {});",
    // Neither a comment of the previous statement nor a detached one counts.
    "a(); // TF-1\ntest.skip('x', () => {});",
    "// TF-1\n\ntest.skip('x', () => {});",
    "test.skip('x', () => {\n  // TF-1\n});",
    "// eslint-disable-next-line jest/no-disabled-tests -- flaky\nit.skip('x', () => {});",
    "base.skip(true, 'tbd');",
    "test('x', async ({}, info) => { info.fixme(); });",
  ])('meldet in Playwright-Dateien: %s', (code) => {
    expect(silentSkips(code, PLAYWRIGHT)).toHaveLength(1);
  });

  it.each([
    "it.skip('x', () => {});",
    "test.skip('x', () => {});",
    "describe.skip('x', () => {});",
    "it.concurrent.skip('x', () => {});",
    "xit('x', () => {});",
    "xtest('x', () => {});",
    "xdescribe('x', () => {});",
    "(ok ? it : it.skip)('x', () => {});",
    "// TF-x\nit.skip('x', () => {});",
    "// OTF-1\nit.skip('x', () => {});",
    "// eslint-disable-next-line jest/no-disabled-tests -- flaky\nit.skip('x', () => {});",
  ])('meldet in Jest-Dateien: %s', (code) => {
    expect(silentSkips(code, JEST)).toHaveLength(1);
  });

  it.each([
    "// TF-1: needs a server\ntest.skip('x', () => {});",
    "// EXAMCRAFT-1: needs\n// a server\ntest.describe.skip('x', () => {});",
    "/* TF-1 */\ntest.fixme('x', () => {});",
    "test.skip('x', () => {}); // TF-1",
    "test.skip(!process.env.X, 'TF-1: only by hand');",
    "// eslint-disable-next-line jest/no-disabled-tests -- TF-1: flaky\nit.skip('x', () => {});",
    "// TF-1: core-only checkout\n(ok ? it : it.skip)('x', () => {});",
    "// used to be `describe.skip`\ntest('test.skip', () => {});",
  ])('akzeptiert: %s', (code) => {
    expect(silentSkips(code, PLAYWRIGHT)).toEqual([]);
  });

  it('lässt in Jest-Dateien skip an fremden Objekten und only (ESLint) durch', () => {
    expect(silentSkips("test.only('x', () => { stream.skip(); });", JEST)).toEqual([]);
  });
});
