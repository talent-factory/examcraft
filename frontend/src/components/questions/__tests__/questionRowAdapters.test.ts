import { approvedToRowData, reviewToRowData } from '../questionRowAdapters';
import type { QuestionReview } from '../../../types/review';

const review = (over: Partial<QuestionReview> = {}) =>
  ({
    id: 7,
    question_text: 'Text',
    question_type: 'open_ended',
    difficulty: 'easy',
    bloom_level: 2,
    topic: 'T',
    tags: [],
    source_documents: [],
    competency: null,
    version_id: 11,
    current_approved_version_id: 10,
    archived_at: null,
    ...over,
  }) as unknown as QuestionReview;

describe('reviewToRowData', () => {
  it.each([
    ['head differs from the approved version', 11, 10, true],
    ['head is the approved version', 10, 10, false],
    ['no approved version yet', 11, null, false],
    ['no head version', null, 10, false],
  ])('has_open_version: %s', (_name, versionId, approvedId, expected) => {
    expect(
      reviewToRowData(review({ version_id: versionId, current_approved_version_id: approvedId }))
        .has_open_version,
    ).toBe(expected);
  });

  it('maps the archive flag and the competency', () => {
    const row = reviewToRowData(
      review({ archived_at: '2026-01-01', competency: { code: 'HK1', title: 'Titel' } as never }),
    );
    expect(row.archived).toBe(true);
    expect(row.competency).toEqual({ code: 'HK1', title: 'Titel' });
    expect(reviewToRowData(review()).archived).toBe(false);
  });
});

describe('approvedToRowData', () => {
  it('maps the pool fields and leaves the catalog-only ones out', () => {
    const row = approvedToRowData({
      id: 3,
      question_text: 'Q',
      question_type: 'true_false',
      difficulty: 'hard',
      bloom_level: 4,
      topic: 'X',
      tags: [],
      usage_count: 2,
    } as never);
    expect(row).toEqual(expect.objectContaining({ id: 3, usage_count: 2, bloom_level: 4 }));
    expect(row.has_open_version).toBeUndefined();
    expect(row.version_number).toBeUndefined();
  });
});
