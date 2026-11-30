import { ReviewService } from '../ReviewService';

describe('ReviewService.getReviewQueue serialisation (EXAMCRAFT-195)', () => {
  const fetchMock = jest.fn();
  beforeEach(() => {
    fetchMock.mockReset().mockResolvedValue({ ok: true, json: async () => ({ questions: [] }) });
    (global as unknown as { fetch: jest.Mock }).fetch = fetchMock;
  });

  const query = async (filters: Parameters<typeof ReviewService.getReviewQueue>[0]) => {
    await ReviewService.getReviewQueue(filters);
    return new URL(fetchMock.mock.calls[0][0], 'http://x').searchParams;
  };

  it('sends ids as comma lists and booleans as true', async () => {
    const q = await query({ tag_ids: [1, 2], document_ids: [5], unused: true, archived_only: true });
    expect(q.get('tag_ids')).toBe('1,2');
    expect(q.get('document_ids')).toBe('5');
    expect(q.get('unused')).toBe('true');
    expect(q.get('archived_only')).toBe('true');
  });

  it('omits the default sort and a zero offset', async () => {
    const q = await query({ sort: 'newest', offset: 0, limit: 50 });
    expect(q.has('sort')).toBe(false);
    expect(q.has('offset')).toBe(false);
    expect(q.get('limit')).toBe('50');
  });

  it('sends a non-default sort, search, levels and paging', async () => {
    const q = await query({ sort: 'least_used', search: 'a b', bloom_level: 3, ln_level: 2, offset: 50 });
    expect(q.get('sort')).toBe('least_used');
    expect(q.get('search')).toBe('a b');
    expect(q.get('bloom_level')).toBe('3');
    expect(q.get('ln_level')).toBe('2');
    expect(q.get('offset')).toBe('50');
  });
});
