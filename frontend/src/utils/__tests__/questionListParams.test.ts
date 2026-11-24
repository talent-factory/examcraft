import {
  DEFAULT_LIMIT,
  EMPTY_QUESTION_LIST_STATE,
  activeFilterCount,
  droppedQuestionListParams,
  pageOf,
  parseQuestionListParams,
  serializeQuestionListParams,
  toApiParams,
} from '../questionListParams';

const parse = (query: string, context: 'catalog' | 'pool' = 'catalog') =>
  parseQuestionListParams(new URLSearchParams(query), context);

describe('parseQuestionListParams', () => {
  it('returns the default view for an empty query', () => {
    expect(parse('')).toEqual(EMPTY_QUESTION_LIST_STATE);
    expect(parse('').limit).toBe(DEFAULT_LIMIT);
  });

  it('reads every filter under the API parameter name', () => {
    const state = parse(
      'search=heap&question_type=single_choice&difficulty=hard&bloom_level=3&ln_level=2' +
        '&competency_id=7&quality_tier=B&tag_ids=1,2&document_ids=5&unused=true' +
        '&sort=bloom&limit=25&offset=75&status=in_review&archived_only=true',
    );
    expect(state).toEqual({
      search: 'heap',
      question_type: 'single_choice',
      difficulty: 'hard',
      bloom_level: 3,
      ln_level: 2,
      competency_id: 7,
      quality_tier: 'B',
      tag_ids: [1, 2],
      document_ids: [5],
      unused: true,
      sort: 'bloom',
      limit: 25,
      offset: 75,
      status: 'in_review',
      archived_only: true,
    });
    expect(pageOf(state)).toBe(4);
  });

  it.each([
    ['limit=30', 'limit', DEFAULT_LIMIT],
    ['limit=abc', 'limit', DEFAULT_LIMIT],
    ['sort=random', 'sort', 'newest'],
    ['offset=-5', 'offset', 0],
    ['offset=1.5', 'offset', 0],
    ['bloom_level=9', 'bloom_level', undefined],
    ['ln_level=0', 'ln_level', undefined],
    ['difficulty=extreme', 'difficulty', undefined],
    ['question_type=essay', 'question_type', undefined],
    ['quality_tier=D', 'quality_tier', undefined],
    ['status=edited', 'status', undefined],
    ['competency_id=abc', 'competency_id', undefined],
  ])('drops the invalid value %s', (query, key, expected) => {
    expect((parse(query) as unknown as Record<string, unknown>)[key]).toEqual(expected);
  });

  it('drops invalid IDs of a list but keeps the valid ones', () => {
    expect(parse('tag_ids=1,x,,3,-4,1234567890').tag_ids).toEqual([1, 3]);
  });

  it('ignores the catalog-only parameters in the pool', () => {
    const state = parse('status=approved&archived_only=true', 'pool');
    expect(state.status).toBeUndefined();
    expect(state.archived_only).toBe(false);
  });
});

describe('serializeQuestionListParams', () => {
  it('omits defaults so the URL stays short', () => {
    expect(serializeQuestionListParams(EMPTY_QUESTION_LIST_STATE).toString()).toBe('');
  });

  it('round-trips a full state', () => {
    const query =
      'search=heap&question_type=open_ended&difficulty=easy&bloom_level=2&ln_level=4' +
      '&competency_id=9&quality_tier=A&tag_ids=1%2C2&document_ids=3&unused=true' +
      '&sort=least_used&limit=100&offset=200&status=withdrawn&archived_only=true';
    const state = parse(query);
    expect(parse(serializeQuestionListParams(state).toString())).toEqual(state);
  });

  it('keeps foreign parameters of the URL', () => {
    const base = new URLSearchParams('exam=42&search=old&offset=50');
    const next = serializeQuestionListParams({ ...EMPTY_QUESTION_LIST_STATE, search: 'new' }, base);
    expect(next.get('exam')).toBe('42');
    expect(next.get('search')).toBe('new');
    expect(next.has('offset')).toBe(false);
  });
});

describe('toApiParams / activeFilterCount', () => {
  it('maps the state 1:1 to the API call and drops empty values', () => {
    expect(toApiParams({ ...EMPTY_QUESTION_LIST_STATE, search: '  ' })).toEqual({
      search: undefined,
      question_type: undefined,
      difficulty: undefined,
      bloom_level: undefined,
      ln_level: undefined,
      competency_id: undefined,
      quality_tier: undefined,
      tag_ids: undefined,
      document_ids: undefined,
      unused: undefined,
      sort: 'newest',
      limit: 50,
      offset: 0,
    });
    expect(toApiParams({ ...EMPTY_QUESTION_LIST_STATE, tag_ids: [4], unused: true })).toEqual(
      expect.objectContaining({ tag_ids: [4], unused: true }),
    );
  });

  it('counts filters but not sort or paging', () => {
    expect(
      activeFilterCount({ ...EMPTY_QUESTION_LIST_STATE, sort: 'bloom', limit: 25, offset: 25 }),
    ).toBe(0);
    expect(
      activeFilterCount({ ...EMPTY_QUESTION_LIST_STATE, search: 'x', tag_ids: [1], unused: true }),
    ).toBe(3);
  });
});

describe('droppedQuestionListParams', () => {
  const dropped = (query: string, context: 'catalog' | 'pool' = 'catalog') =>
    droppedQuestionListParams(new URLSearchParams(query), context);

  it('is empty for valid and default values', () => {
    expect(dropped('')).toEqual([]);
    expect(dropped('difficulty=hard&limit=50&sort=newest&offset=0&tag_ids=1,2')).toEqual([]);
  });

  it('names every parameter the parser ignores', () => {
    expect(
      dropped('question_type=x&difficulty=y&bloom_level=9&ln_level=0&sort=z&limit=33&offset=-1&status=nope').sort(),
    ).toEqual(
      ['bloom_level', 'difficulty', 'limit', 'ln_level', 'offset', 'question_type', 'sort', 'status'].sort(),
    );
  });

  it('flags an id list that lost a token', () => {
    expect(dropped('tag_ids=1,x,3&document_ids=4')).toEqual(['tag_ids']);
  });

  it('does not flag catalog-only parameters in the pool as dropped', () => {
    expect(dropped('status=approved', 'pool')).toEqual([]);
  });
});

describe('version filters (EXAMCRAFT-202/203)', () => {
  it('round-trips has_approved_version and has_open_version in the catalog', () => {
    const params = new URLSearchParams('has_approved_version=true&has_open_version=false');
    const state = parseQuestionListParams(params, 'catalog');
    expect(state.has_approved_version).toBe(true);
    expect(state.has_open_version).toBe(false);
    const out = serializeQuestionListParams(state);
    expect(out.get('has_approved_version')).toBe('true');
    expect(out.get('has_open_version')).toBe('false');
    expect(activeFilterCount(state)).toBe(2);
  });

  it('ignores them in the pool and flags invalid values in the catalog', () => {
    const params = new URLSearchParams('has_open_version=maybe&has_approved_version=true');
    expect(parseQuestionListParams(params, 'pool').has_approved_version).toBeUndefined();
    const state = parseQuestionListParams(params, 'catalog');
    expect(state.has_open_version).toBeUndefined();
    expect(droppedQuestionListParams(params, 'catalog')).toEqual(['has_open_version']);
  });
});
