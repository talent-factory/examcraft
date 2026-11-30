/**
 * Shared list state for question lists (EXAMCRAFT-195).
 *
 * One parser/serializer for the review catalog (`GET /questions/review`) and
 * the exam composer pool (`GET /exams/approved-questions`). The URL query
 * parameters use the same names as the API (contract of EXAMCRAFT-194), so a
 * shared link restores the same view and the state maps 1:1 to API params.
 *
 * Invalid values in the URL (hand-edited or from an older link) are dropped
 * instead of being sent to the API, where they would produce a 422.
 */

export const ALLOWED_LIMITS = [25, 50, 100] as const;
export const DEFAULT_LIMIT = 50;

export const QUESTION_SORTS = [
  'newest',
  'oldest',
  'most_used',
  'least_used',
  'difficulty',
  'bloom',
] as const;
export type QuestionListSort = (typeof QUESTION_SORTS)[number];
export const DEFAULT_SORT: QuestionListSort = 'newest';

export const QUESTION_TYPES = [
  'single_choice',
  'multiple_choice',
  'true_false',
  'open_ended',
] as const;
export const DIFFICULTIES = ['easy', 'medium', 'hard'] as const;
export const QUALITY_TIERS = ['A', 'B', 'C'] as const;

/** Status values of the catalog filter (version status of the head version). */
export const CATALOG_STATUSES = [
  'pending',
  'in_review',
  'approved',
  'rejected',
  'withdrawn',
] as const;
export type CatalogStatus = (typeof CATALOG_STATUSES)[number];

export type QuestionListContext = 'catalog' | 'pool';

export interface QuestionListState {
  search: string;
  question_type?: string;
  difficulty?: string;
  bloom_level?: number;
  ln_level?: number;
  competency_id?: number;
  quality_tier?: string;
  tag_ids: number[];
  document_ids: number[];
  unused: boolean;
  sort: QuestionListSort;
  limit: number;
  offset: number;
  /** Catalog only. */
  status?: CatalogStatus;
  /** Catalog only: archive view. */
  archived_only: boolean;
  /** Catalog only (EXAMCRAFT-202): question has / has no current approved version. */
  has_approved_version?: boolean;
  /** Catalog only (EXAMCRAFT-202): question has / has no open version. */
  has_open_version?: boolean;
}

export const EMPTY_QUESTION_LIST_STATE: QuestionListState = {
  search: '',
  tag_ids: [],
  document_ids: [],
  unused: false,
  sort: DEFAULT_SORT,
  limit: DEFAULT_LIMIT,
  offset: 0,
  archived_only: false,
};

/** All query parameter names owned by the list state. */
export const MANAGED_PARAMS = [
  'search',
  'question_type',
  'difficulty',
  'bloom_level',
  'ln_level',
  'competency_id',
  'quality_tier',
  'tag_ids',
  'document_ids',
  'unused',
  'sort',
  'limit',
  'offset',
  'status',
  'archived_only',
  'has_approved_version',
  'has_open_version',
] as const;

const MAX_ID = 999_999_999; // fits a Postgres INTEGER, like the backend parser

function oneOf<T extends string>(
  value: string | null,
  allowed: readonly T[],
): T | undefined {
  return value !== null && (allowed as readonly string[]).includes(value)
    ? (value as T)
    : undefined;
}

function boolParam(value: string | null): boolean | undefined {
  return value === 'true' ? true : value === 'false' ? false : undefined;
}

function intInRange(value: string | null, min: number, max: number): number | undefined {
  if (value === null || !/^\d{1,9}$/.test(value)) return undefined;
  const n = Number(value);
  return n >= min && n <= max ? n : undefined;
}

function idList(value: string | null): number[] {
  if (!value) return [];
  return value
    .split(',')
    .map((token) => intInRange(token.trim(), 1, MAX_ID))
    .filter((n): n is number => n !== undefined);
}

export function parseQuestionListParams(
  params: URLSearchParams,
  context: QuestionListContext,
): QuestionListState {
  const limit = Number(params.get('limit'));
  return {
    search: (params.get('search') ?? '').slice(0, 500),
    question_type: oneOf(params.get('question_type'), QUESTION_TYPES),
    difficulty: oneOf(params.get('difficulty'), DIFFICULTIES),
    bloom_level: intInRange(params.get('bloom_level'), 1, 6),
    ln_level: intInRange(params.get('ln_level'), 1, 4),
    competency_id: intInRange(params.get('competency_id'), 1, MAX_ID),
    quality_tier: oneOf(params.get('quality_tier'), QUALITY_TIERS),
    tag_ids: idList(params.get('tag_ids')),
    document_ids: idList(params.get('document_ids')),
    unused: params.get('unused') === 'true',
    sort: oneOf(params.get('sort'), QUESTION_SORTS) ?? DEFAULT_SORT,
    limit: (ALLOWED_LIMITS as readonly number[]).includes(limit) ? limit : DEFAULT_LIMIT,
    offset: intInRange(params.get('offset'), 0, 1_000_000_000) ?? 0,
    status: context === 'catalog' ? oneOf(params.get('status'), CATALOG_STATUSES) : undefined,
    archived_only: context === 'catalog' && params.get('archived_only') === 'true',
    has_approved_version:
      context === 'catalog' ? boolParam(params.get('has_approved_version')) : undefined,
    has_open_version:
      context === 'catalog' ? boolParam(params.get('has_open_version')) : undefined,
  };
}

/**
 * Write `state` into `base` (a copy is returned). Parameters at their default
 * are omitted so the URL stays short; foreign parameters in `base` survive.
 */
export function serializeQuestionListParams(
  state: QuestionListState,
  base: URLSearchParams = new URLSearchParams(),
): URLSearchParams {
  const next = new URLSearchParams(base);
  MANAGED_PARAMS.forEach((key) => next.delete(key));

  const set = (key: string, value: string | number | undefined) => {
    if (value !== undefined && value !== '') next.set(key, String(value));
  };

  set('search', state.search.trim() ? state.search : undefined);
  set('question_type', state.question_type);
  set('difficulty', state.difficulty);
  set('bloom_level', state.bloom_level);
  set('ln_level', state.ln_level);
  set('competency_id', state.competency_id);
  set('quality_tier', state.quality_tier);
  if (state.tag_ids.length) set('tag_ids', state.tag_ids.join(','));
  if (state.document_ids.length) set('document_ids', state.document_ids.join(','));
  if (state.unused) set('unused', 'true');
  if (state.sort !== DEFAULT_SORT) set('sort', state.sort);
  if (state.limit !== DEFAULT_LIMIT) set('limit', state.limit);
  if (state.offset > 0) set('offset', state.offset);
  set('status', state.status);
  if (state.archived_only) set('archived_only', 'true');
  if (state.has_approved_version !== undefined) {
    set('has_approved_version', String(state.has_approved_version));
  }
  if (state.has_open_version !== undefined) set('has_open_version', String(state.has_open_version));
  return next;
}

/** Number of active filters (everything but sort and paging). */
export function activeFilterCount(state: QuestionListState): number {
  return [
    state.search.trim() !== '',
    state.question_type !== undefined,
    state.difficulty !== undefined,
    state.bloom_level !== undefined,
    state.ln_level !== undefined,
    state.competency_id !== undefined,
    state.quality_tier !== undefined,
    state.tag_ids.length > 0,
    state.document_ids.length > 0,
    state.unused,
    state.status !== undefined,
    state.has_approved_version !== undefined,
    state.has_open_version !== undefined,
  ].filter(Boolean).length;
}

/** True when anything differs from the default view (filters, sort or page size). */
export function hasNonDefaultView(state: QuestionListState): boolean {
  return (
    activeFilterCount(state) > 0 ||
    state.sort !== DEFAULT_SORT ||
    state.limit !== DEFAULT_LIMIT
  );
}

export function pageOf(state: Pick<QuestionListState, 'limit' | 'offset'>): number {
  return Math.floor(state.offset / state.limit) + 1;
}

/** API query for both endpoints (same names). Without `status` and `archived_only`: the catalog caller adds them. */
export function toApiParams(state: QuestionListState) {
  return {
    search: state.search.trim() || undefined,
    question_type: state.question_type,
    difficulty: state.difficulty,
    bloom_level: state.bloom_level,
    ln_level: state.ln_level,
    competency_id: state.competency_id,
    quality_tier: state.quality_tier,
    tag_ids: state.tag_ids.length ? state.tag_ids : undefined,
    document_ids: state.document_ids.length ? state.document_ids : undefined,
    unused: state.unused || undefined,
    sort: state.sort,
    limit: state.limit,
    offset: state.offset,
  };
}

/**
 * Managed parameters of `params` that the parser ignores (unknown enum value,
 * out-of-range number, unusable id in a list). The caller tells the user and
 * cleans the URL, so a shared link never silently shows a wider list.
 */
export function droppedQuestionListParams(
  params: URLSearchParams,
  context: QuestionListContext,
): string[] {
  const state = parseQuestionListParams(params, context);
  const dropped: string[] = [];
  const present = (key: string) => params.get(key) !== null;
  const check = (key: string, unusable: boolean) => {
    if (present(key) && unusable) dropped.push(key);
  };
  check('question_type', state.question_type === undefined);
  check('difficulty', state.difficulty === undefined);
  check('quality_tier', state.quality_tier === undefined);
  check('bloom_level', state.bloom_level === undefined);
  check('ln_level', state.ln_level === undefined);
  check('competency_id', state.competency_id === undefined);
  check('sort', !(QUESTION_SORTS as readonly string[]).includes(params.get('sort') ?? ''));
  check('limit', !(ALLOWED_LIMITS as readonly number[]).includes(Number(params.get('limit'))));
  check('offset', intInRange(params.get('offset'), 0, 1_000_000_000) === undefined);
  if (context === 'catalog') {
    check('status', state.status === undefined);
    check('has_approved_version', state.has_approved_version === undefined);
    check('has_open_version', state.has_open_version === undefined);
  }
  for (const [key, ids] of [
    ['tag_ids', state.tag_ids],
    ['document_ids', state.document_ids],
  ] as const) {
    const tokens = (params.get(key) ?? '').split(',').filter((token) => token.trim() !== '');
    check(key, tokens.length !== ids.length);
  }
  return dropped;
}
