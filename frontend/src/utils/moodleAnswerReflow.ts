/**
 * Reconstructs readable line structure in Moodle free-text answers (TF-430).
 *
 * Moodle already flattens line breaks on export — none of the source files
 * (JSON or CSV) still have them. What remains is residual structure at the
 * old break points: NBSP (U+00A0), runs of 3+ spaces, and tabs. This
 * function turns those signals into Markdown-friendly paragraph breaks at
 * render time, WITHOUT changing the original text stored in the DB.
 *
 * Deliberately conservative (guard against over-segmentation):
 * - A tab or a run of 3+ whitespace (spaces and/or NBSP) breaks.
 * - A single NBSP (or a 1–2-character run) becomes a normal space — so
 *   mid-sentence `word<NBSP>word` cases (occurring repeatedly in the demo
 *   corpus) don't tear the sentence apart.
 *
 * Breaks are emitted as blank lines (`\n\n`) so the paragraphs stay clearly
 * visible in the plain-text (`white-space: pre-wrap`) display.
 *
 * EXAMCRAFT-328: the only production caller, `prepareStudentAnswer`
 * (components/common/StudentAnswerText.tsx), passes only answers WITHOUT
 * line breaks; answers with real line breaks are shown verbatim. The CR/LF
 * branch below is therefore just a defensive fallback.
 *
 * Returns `''` for null/undefined/empty/whitespace-only, so callers can
 * show a placeholder instead.
 */

// Internal break marker: U+0000 never occurs in Moodle answers and only
// serves as a sentinel before split(). Deliberately written as an escape
// (not as an invisible byte) — do NOT replace with a space.
const BREAK = '\u0000';

export function reflowMoodleAnswer(text: string | null | undefined): string {
  if (!text) return '';

  const withBreaks = text
    // existing line breaks (CR/LF) are real breaks — normalise to paragraph breaks
    .replace(/[\r\n]+/g, BREAK)
    // tab = indentation/break residue → break
    .replace(/\t/g, BREAK)
    // run of 3+ whitespace (space and/or NBSP) → break
    .replace(/[ \u00a0]{3,}/g, BREAK)
    // remaining NBSP (solo / 1–2-char run) → normal space
    .replace(/\u00a0/g, ' ');

  return withBreaks
    .split(BREAK)
    .map((segment) => segment.replace(/ {2,}/g, ' ').trim())
    .filter((segment) => segment.length > 0)
    .join('\n\n');
}

export default reflowMoodleAnswer;
