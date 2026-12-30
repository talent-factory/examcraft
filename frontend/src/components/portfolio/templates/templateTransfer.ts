/**
 * File format for exporting and importing a portfolio template
 * (EXAMCRAFT-415) — no React, so every rule is testable without the page.
 *
 * An import file is untrusted. `parseTemplateFile` rejects whatever the
 * editor could not show (wrong types, out-of-range points) and copies known
 * fields only. Gaps the editor can mark — blank or overlong texts, missing
 * rubric scores — pass through unchanged and are never filled in.
 */
import {
  NonEmptyArray,
  PORTFOLIO_MAX_CRITERION_POINTS,
  PortfolioTemplate,
  PortfolioTemplateCriterionPayload,
  PortfolioTemplatePhasePayload,
} from '../../../types/portfolio';
import { phasesPayloadFromTemplate, splitChecklist, splitFolderPatterns } from './templateDraft';

export const TEMPLATE_FILE_FORMAT = 'examcraft-portfolio-template';
export const TEMPLATE_FILE_VERSION = 1;

export const MAX_IMPORT_FILE_MB = 1;
export const MAX_IMPORT_FILE_BYTES = MAX_IMPORT_FILE_MB * 1024 * 1024;
/**
 * The file size alone does not protect the browser: a criterion of a few
 * bytes with 100 points makes the editor render 101 text fields. Hence the
 * third limit, on the rubric scores (0 … max_points) of all criteria.
 */
export const MAX_IMPORT_PHASES = 50;
export const MAX_IMPORT_CRITERIA = 200;
export const MAX_IMPORT_RUBRIC_SCORES = 2000;

export interface TemplateFile {
  format: typeof TEMPLATE_FILE_FORMAT;
  format_version: typeof TEMPLATE_FILE_VERSION;
  template: {
    name: string;
    description: string | null;
    phases: NonEmptyArray<PortfolioTemplatePhasePayload>;
  };
}

/** Where in the file; numbers are 1-based, as the editor labels them. */
export interface ImportLocation {
  phase?: number;
  criterion?: number;
}

export type ImportError =
  | { kind: 'tooLarge' | 'unreadable' | 'invalidJson' | 'wrongFormat' | 'tooMany' }
  | { kind: 'newerVersion'; version: number }
  | ({ kind: 'missing' | 'invalid' | 'maxPoints'; field: string } & ImportLocation);

/**
 * What the user has to be told about an accepted file:
 * - `unknownFields`, `blankItems`, `surplusRubric`: left out of the import;
 *   `blankItems` holds the name of the list. Rubric texts
 *   above `max_points` have no field in the editor but would still reach the
 *   grading prompt, so they must not get in unseen.
 * - `folderPatterns`, `checklist`: items the editor's text fields cannot
 *   represent; they survive only while the phases are saved untouched.
 */
export type ImportNotice =
  | { kind: 'encoding' }
  | ({
      kind: 'unknownFields' | 'blankItems' | 'surplusRubric' | 'folderPatterns' | 'checklist';
      values: string[];
    } & ImportLocation);

/** Well-typed, but names may be blank or overlong and rubric scores missing. */
export interface ImportedTemplate {
  name: string;
  description: string | null;
  phases: NonEmptyArray<PortfolioTemplatePhasePayload>;
  notices: ImportNotice[];
}

export type ImportResult = { ok: true; imported: ImportedTemplate } | { ok: false; error: ImportError };

// ---------------------------------------------------------------------------
// Export
// ---------------------------------------------------------------------------

export function buildTemplateFile(template: PortfolioTemplate): TemplateFile {
  return {
    format: TEMPLATE_FILE_FORMAT,
    format_version: TEMPLATE_FILE_VERSION,
    template: {
      name: template.name,
      description: template.description,
      phases: phasesPayloadFromTemplate(template),
    },
  };
}

const TRANSLITERATION: Record<string, string> = { ä: 'ae', ö: 'oe', ü: 'ue', ß: 'ss' };

export function templateFileName({ name, version }: Pick<PortfolioTemplate, 'name' | 'version'>): string {
  const slug = name
    .normalize('NFC')
    .toLowerCase()
    .replace(/[äöüß]/g, (char) => TRANSLITERATION[char])
    .normalize('NFD')
    .replace(/\p{M}/gu, '')
    .replace(/[^a-z0-9]+/g, '-')
    .slice(0, 80)
    .replace(/^-+|-+$/g, '');
  return `${slug || 'portfolio-template'}-v${version}.json`;
}

/**
 * Returns why the import would refuse the file, or `null`. The API has no
 * limits on phases and criteria and accepts, e.g., line breaks in names, so
 * a stored template can break the import rules. The user has to learn that
 * now, not when the file is needed.
 */
export function downloadTemplate(template: PortfolioTemplate): ImportError | null {
  const json = `${JSON.stringify(buildTemplateFile(template), null, 2)}\n`;
  const blob = new Blob([json], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = templateFileName(template);
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
  if (blob.size > MAX_IMPORT_FILE_BYTES) return { kind: 'tooLarge' };
  const check = parseTemplateFile(json);
  return check.ok ? null : check.error;
}

// ---------------------------------------------------------------------------
// Import
// ---------------------------------------------------------------------------

class ImportFailure extends Error {
  constructor(readonly detail: ImportError) {
    super(detail.kind);
  }
}

type Fields = Record<string, unknown>;

const isFields = (value: unknown): value is Fields =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

const isAbsent = (value: unknown): value is null | undefined => value === undefined || value === null;

/** NUL and unpaired surrogates cannot be stored in the database. */
const isStorableText = (value: unknown): value is string =>
  typeof value === 'string' && !value.includes('\0') && !/\p{Cs}/u.test(value);

function requiredText(source: Fields, field: string, at: ImportLocation): string {
  const value = source[field];
  if (isAbsent(value)) throw new ImportFailure({ kind: 'missing', field, ...at });
  if (!isStorableText(value)) throw new ImportFailure({ kind: 'invalid', field, ...at });
  return value;
}

/**
 * Names and the type are single-line inputs: a line break would be saved but
 * never shown. Padding goes because the editor checks the trimmed length,
 * while the API checks the length as sent.
 */
function requiredLine(source: Fields, field: string, at: ImportLocation): string {
  const value = requiredText(source, field, at).trim();
  if (/[\r\n]/.test(value)) throw new ImportFailure({ kind: 'invalid', field, ...at });
  return value;
}

const optionalText = (source: Fields, field: string, at: ImportLocation): string | null =>
  isAbsent(source[field]) ? null : requiredText(source, field, at);

const optionalLine = (source: Fields, field: string, at: ImportLocation): string | null =>
  isAbsent(source[field]) ? null : requiredLine(source, field, at);

/**
 * Trimmed and without blank items, as the editor would save the list: grading
 * needs the model to repeat every checklist item exactly, so a padded or
 * blank one can fail the whole phase.
 */
function optionalTextList(
  source: Fields,
  field: string,
  at: ImportLocation,
  notices: ImportNotice[],
): string[] | null {
  const value = source[field];
  if (isAbsent(value)) return null;
  if (!Array.isArray(value) || !value.every(isStorableText)) {
    throw new ImportFailure({ kind: 'invalid', field, ...at });
  }
  const items = value.map((item) => item.trim()).filter(Boolean);
  if (items.length < value.length) notices.push({ kind: 'blankItems', ...at, values: [field] });
  return items.length > 0 ? items : null;
}

function requiredList(source: Fields, field: string, at: ImportLocation): NonEmptyArray<unknown> {
  const value = source[field];
  if (isAbsent(value)) throw new ImportFailure({ kind: 'missing', field, ...at });
  if (!Array.isArray(value)) throw new ImportFailure({ kind: 'invalid', field, ...at });
  if (value.length === 0) throw new ImportFailure({ kind: 'missing', field, ...at });
  return value as NonEmptyArray<unknown>;
}

function parseMaxPointsField(source: Fields, at: ImportLocation): number {
  const field = 'max_points';
  const value = source[field];
  if (isAbsent(value)) throw new ImportFailure({ kind: 'missing', field, ...at });
  if (
    typeof value !== 'number' ||
    !Number.isInteger(value) ||
    value < 1 ||
    value > PORTFOLIO_MAX_CRITERION_POINTS
  ) {
    throw new ImportFailure({ kind: 'maxPoints', field, ...at });
  }
  return value;
}

function parseRubric(source: Fields, at: ImportLocation): Record<string, string> {
  const field = 'rubric_by_score';
  const value = source[field];
  if (isAbsent(value)) throw new ImportFailure({ kind: 'missing', field, ...at });
  // The API checks only for missing scores, but grading reads every key as a
  // number: a stray key would be saved and break the grading later.
  const valid =
    isFields(value) &&
    Object.entries(value).every(([score, text]) => /^(0|[1-9]\d*)$/.test(score) && isStorableText(text));
  if (!valid) throw new ImportFailure({ kind: 'invalid', field, ...at });
  return value as Record<string, string>;
}

function noteUnknownFields(source: Fields, known: string[], at: ImportLocation, notices: ImportNotice[]) {
  const unknown = Object.keys(source).filter((field) => !known.includes(field));
  if (unknown.length > 0) notices.push({ kind: 'unknownFields', ...at, values: unknown });
}

/** Items that the editor would split when it saves its text field. */
function unrepresentable(items: string[] | null, split: (raw: string) => string[] | null): string[] {
  return (items ?? []).filter((item) => {
    const parts = split(item);
    // Browsers turn a lone \r into a line break (or drop it) on editing.
    return parts?.length !== 1 || parts[0] !== item || item.includes('\r');
  });
}

function parseCriterion(
  value: unknown,
  at: Required<ImportLocation>,
  notices: ImportNotice[],
): PortfolioTemplateCriterionPayload {
  if (!isFields(value)) throw new ImportFailure({ kind: 'invalid', field: 'criteria', ...at });
  const maxPoints = parseMaxPointsField(value, at);
  const rubric = Object.entries(parseRubric(value, at));
  const criterion = {
    name: requiredLine(value, 'name', at),
    type_tag: optionalLine(value, 'type_tag', at),
    max_points: maxPoints,
    rubric_by_score: Object.fromEntries(rubric.filter(([score]) => Number(score) <= maxPoints)),
    checklist_items: optionalTextList(value, 'checklist_items', at, notices),
  };
  noteUnknownFields(value, Object.keys(criterion), at, notices);
  const surplus = rubric.map(([score]) => score).filter((score) => Number(score) > maxPoints);
  if (surplus.length > 0) notices.push({ kind: 'surplusRubric', ...at, values: surplus });
  const items = unrepresentable(criterion.checklist_items, splitChecklist);
  if (items.length > 0) notices.push({ kind: 'checklist', ...at, values: items });
  return criterion;
}

function parsePhase(value: unknown, phase: number, notices: ImportNotice[]): PortfolioTemplatePhasePayload {
  const at = { phase };
  if (!isFields(value)) throw new ImportFailure({ kind: 'invalid', field: 'phases', ...at });
  noteUnknownFields(value, ['name', 'description', 'expected_folder_patterns', 'criteria'], at, notices);
  const name = requiredLine(value, 'name', at);
  const description = optionalText(value, 'description', at);
  const patterns = optionalTextList(value, 'expected_folder_patterns', at, notices);
  const split = unrepresentable(patterns, splitFolderPatterns);
  if (split.length > 0) notices.push({ kind: 'folderPatterns', ...at, values: split });
  const criteria = requiredList(value, 'criteria', at);
  if (criteria.length > MAX_IMPORT_CRITERIA) throw new ImportFailure({ kind: 'tooMany' });
  return {
    name,
    description,
    expected_folder_patterns: patterns,
    criteria: criteria.map((criterion, index) =>
      parseCriterion(criterion, { phase, criterion: index + 1 }, notices),
    ) as NonEmptyArray<PortfolioTemplateCriterionPayload>,
  };
}

function parseContent(text: string): ImportedTemplate {
  let file: unknown;
  try {
    file = JSON.parse(text);
  } catch {
    throw new ImportFailure({ kind: 'invalidJson' });
  }
  if (!isFields(file) || file.format !== TEMPLATE_FILE_FORMAT) {
    throw new ImportFailure({ kind: 'wrongFormat' });
  }

  const field = 'format_version';
  const version = file[field];
  if (isAbsent(version)) throw new ImportFailure({ kind: 'missing', field });
  if (typeof version !== 'number' || !Number.isInteger(version) || version < 1) {
    throw new ImportFailure({ kind: 'invalid', field });
  }
  if (version > TEMPLATE_FILE_VERSION) throw new ImportFailure({ kind: 'newerVersion', version });

  const { template } = file;
  if (isAbsent(template)) throw new ImportFailure({ kind: 'missing', field: 'template' });
  if (!isFields(template)) throw new ImportFailure({ kind: 'invalid', field: 'template' });

  const notices: ImportNotice[] = [];
  // U+FFFD is what the decoder puts in place of bytes that are not UTF-8.
  if (text.includes('\uFFFD')) notices.push({ kind: 'encoding' });
  noteUnknownFields(file, ['format', 'format_version', 'template'], {}, notices);
  noteUnknownFields(template, ['name', 'description', 'phases'], {}, notices);
  const name = requiredLine(template, 'name', {});
  const description = optionalText(template, 'description', {});
  const rawPhases = requiredList(template, 'phases', {});
  if (rawPhases.length > MAX_IMPORT_PHASES) throw new ImportFailure({ kind: 'tooMany' });
  const phases = rawPhases.map((phase, index) =>
    parsePhase(phase, index + 1, notices),
  ) as NonEmptyArray<PortfolioTemplatePhasePayload>;
  const criteria = phases.flatMap((phase) => phase.criteria);
  const scoreCount = criteria.reduce((sum, criterion) => sum + criterion.max_points + 1, 0);
  if (criteria.length > MAX_IMPORT_CRITERIA || scoreCount > MAX_IMPORT_RUBRIC_SCORES) {
    throw new ImportFailure({ kind: 'tooMany' });
  }
  return { name, description, phases, notices };
}

export function parseTemplateFile(text: string): ImportResult {
  try {
    return { ok: true, imported: parseContent(text) };
  } catch (err) {
    if (err instanceof ImportFailure) return { ok: false, error: err.detail };
    throw err;
  }
}

export async function readTemplateFile(file: File): Promise<ImportResult> {
  if (file.size > MAX_IMPORT_FILE_BYTES) return { ok: false, error: { kind: 'tooLarge' } };
  const text = await new Promise<string | null>((resolve) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => resolve(null);
    reader.readAsText(file);
  });
  return text === null ? { ok: false, error: { kind: 'unreadable' } } : parseTemplateFile(text);
}
