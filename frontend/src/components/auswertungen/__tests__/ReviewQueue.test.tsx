/**
 * Tests for ReviewQueue (TF-334).
 *
 * We mock the GradesService — the component logic (filter,
 * selection, approve, override, bulk-approve) is the
 * test subject here.
 */

import React from 'react';
import {
  act,
  render,
  screen,
  fireEvent,
  waitFor,
  within,
} from '@testing-library/react';
import '@testing-library/jest-dom';
import { ThemeProvider, createTheme } from '@mui/material/styles';
import { MemoryRouter } from 'react-router-dom';

import ReviewQueue from '../ReviewQueue';
import { AppError } from '../../../errors';
import { GradesService } from '../../../services/gradesService';
import { ApiError } from '../../../services/submissionsService';
import { ReviewQueue as ReviewQueueData } from '../../../types/submission';

jest.mock('../../../services/gradesService');
// Tier limits unknown (TF-1055): nothing is locked up front, so these
// tests keep covering the ungated behaviour; tierLocks.test.tsx covers
// the locks.
jest.mock('../../../hooks/useFeatures', () => ({
  useFeatures: () => ({ evaluationLimits: null, isLoading: false }),
}));
const mockGradesService = GradesService as jest.Mocked<typeof GradesService>;

const theme = createTheme();
// MemoryRouter: QuotaBanner (bulk-approve 402) navigates to /billing.
const Wrapper: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <MemoryRouter>
    <ThemeProvider theme={theme}>{children}</ThemeProvider>
  </MemoryRouter>
);

const baseQueue: ReviewQueueData = {
  total: 2,
  items: [
    {
      grade_id: 11,
      submission_id: 101,
      student_id: 5,
      student_external_id: 'a@x.org',
      student_display_name: 'Anna',
      exam_question_id: 1001,
      question_id: 901,
      question_text: 'Erkläre Kapselung in OOP.',
      correct_answer: 'Daten + Verhalten in einem Objekt zusammenfassen.',
      explanation: null,
      given_answer: 'Daten und Methoden bündeln.',
      points_awarded: 3.0,
      points_max: 4.0,
      confidence: 0.45,
      rationale: 'Aspekt teilweise erfasst.',
      matched_aspects: ['Daten'],
      missing_aspects: ['Verhalten'],
      status: 'proposed',
      viewed: true,
    },
    {
      grade_id: 12,
      submission_id: 102,
      student_id: 6,
      student_external_id: 'b@x.org',
      student_display_name: null,
      exam_question_id: 1001,
      question_id: 901,
      question_text: 'Erkläre Kapselung in OOP.',
      correct_answer: 'Daten + Verhalten in einem Objekt zusammenfassen.',
      explanation: null,
      given_answer: '',
      points_awarded: 0.0,
      points_max: 4.0,
      confidence: 0.95,
      rationale: 'Vollständig.',
      matched_aspects: ['Daten', 'Verhalten'],
      missing_aspects: [],
      status: 'proposed',
      viewed: true,
    },
  ],
};

const renderQueue = (overrides: Partial<React.ComponentProps<typeof ReviewQueue>> = {}) => {
  const onTotalChange = jest.fn();
  render(
    <Wrapper>
      <ReviewQueue examId={42} onTotalChange={onTotalChange} {...overrides} />
    </Wrapper>,
  );
  return { onTotalChange };
};

beforeEach(() => {
  jest.clearAllMocks();
  mockGradesService.getReviewQueue.mockResolvedValue(baseQueue);
});

describe('ReviewQueue', () => {
  it('renders cards with confidence chips and notifies parent of total', async () => {
    const { onTotalChange } = renderQueue();
    await waitFor(() => {
      expect(screen.getByTestId('review-card-11')).toBeInTheDocument();
    });
    expect(screen.getByTestId('review-card-12')).toBeInTheDocument();
    expect(onTotalChange).toHaveBeenCalledWith(2);
    // matched / missing aspects are visible
    expect(screen.getAllByText('Daten').length).toBeGreaterThan(0);
    expect(screen.getAllByText('Verhalten').length).toBeGreaterThan(0);
  });

  it('marks a deleted answer and blocks its regrade (EXAMCRAFT-301)', async () => {
    mockGradesService.getReviewQueue.mockResolvedValue({
      total: 2,
      items: [
        { ...baseQueue.items[0], given_answer: null, answers_purged: true },
        baseQueue.items[1],
      ],
    });
    renderQueue();
    const card = await screen.findByTestId('review-card-11');
    expect(within(card).getByTestId('student-answer-purged')).toBeInTheDocument();
    expect(screen.getByTestId('regrade-11')).toBeDisabled();
    expect(screen.getByTestId('override-11')).toBeEnabled();
    expect(screen.getByTestId('regrade-12')).toBeEnabled();
  });

  it('renders question, model solution and rationale via MarkdownRenderer, student answer verbatim (TF-429, EXAMCRAFT-328)', async () => {
    mockGradesService.getReviewQueue.mockResolvedValue({
      total: 1,
      items: [
        {
          ...baseQueue.items[0],
          grade_id: 11,
          question_text: '**Praxisszenario:** Erkläre Kapselung.',
          correct_answer: '**Musterlösung** mit Struktur.',
          given_answer: 'def __init__(self):\n    self.x = 1 # *a* <b>',
          rationale: '**Vorschlag:** solide Leistung.',
        },
      ],
    });
    renderQueue();
    await waitFor(() => {
      expect(screen.getByTestId('review-card-11')).toBeInTheDocument();
    });

    // The react-markdown mock renders children verbatim under
    // [data-testid="react-markdown"]. If the raw markdown text shows up
    // there, it proves the field goes through MarkdownRenderer (instead of
    // a bare <Typography>, which shows `**` literally and swallows line
    // breaks).
    const rendered = screen
      .getAllByTestId('react-markdown')
      .map((el) => el.textContent ?? '');
    expect(rendered).toEqual(
      expect.arrayContaining([
        expect.stringContaining('**Praxisszenario:** Erkläre Kapselung.'),
        expect.stringContaining('**Musterlösung** mit Struktur.'),
        expect.stringContaining('**Vorschlag:** solide Leistung.'),
      ]),
    );
    // EXAMCRAFT-328: student answer is plain text, not Markdown
    expect(rendered.join('')).not.toContain('__init__');
    const verbatim = screen.getByTestId('student-answer-text');
    expect(verbatim.textContent).toBe('def __init__(self):\n    self.x = 1 # *a* <b>');
  });

  it('approves a grade via the approve button', async () => {
    mockGradesService.approve.mockResolvedValue({
      id: 11,
      points_awarded: 3.0,
      points_max: 4.0,
      status: 'approved',
      reviewer_id: 1,
      reviewer_note: null,
      reviewed_at: null,
    });
    renderQueue();
    expect(await screen.findByTestId('approve-11')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('approve-11'));
    await waitFor(() => {
      expect(mockGradesService.approve).toHaveBeenCalledWith(11);
    });
    // Re-fetch after approve (initial + after a successful approve).
    await waitFor(() => {
      expect(mockGradesService.getReviewQueue).toHaveBeenCalledTimes(2);
    });
  });

  it('repeats the AI grading of a single answer and reloads (EXAMCRAFT-330)', async () => {
    mockGradesService.regrade.mockResolvedValue({
      id: 11,
      points_awarded: 3,
      points_max: 4,
      status: 'proposed',
      llm_failed: false,
    });
    renderQueue();
    fireEvent.click(await screen.findByTestId('regrade-11'));
    await waitFor(() => {
      expect(mockGradesService.regrade).toHaveBeenCalledWith(11);
    });
    await waitFor(() => {
      expect(mockGradesService.getReviewQueue).toHaveBeenCalledTimes(2);
    });
  });

  it('flags a failed AI grading and keeps the retry button (EXAMCRAFT-330)', async () => {
    mockGradesService.getReviewQueue.mockResolvedValue({
      total: 1,
      items: [{ ...baseQueue.items[0], grade_id: 11, grading_failed: true }],
    });
    mockGradesService.regrade.mockResolvedValue({
      id: 11,
      points_awarded: 0,
      points_max: 4,
      status: 'proposed',
      llm_failed: true,
    });
    renderQueue();
    expect(await screen.findByTestId('grading-failed-11')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('regrade-11'));
    await waitFor(() => {
      expect(mockGradesService.regrade).toHaveBeenCalledWith(11);
    });
    expect(
      await screen.findByText(/erneut fehlgeschlagen/),
    ).toBeInTheDocument();
  });

  it('opens override dialog and submits new points', async () => {
    mockGradesService.override.mockResolvedValue({
      id: 11,
      points_awarded: 4.0,
      points_max: 4.0,
      status: 'manual_override',
      reviewer_id: 1,
      reviewer_note: 'Vollständig erfasst',
      reviewed_at: null,
    });
    renderQueue();
    expect(await screen.findByTestId('override-11')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('override-11'));

    const pointsField = await screen.findByTestId('override-points');
    fireEvent.change(pointsField, { target: { value: '4' } });
    fireEvent.click(screen.getByTestId('override-submit'));

    await waitFor(() => {
      expect(mockGradesService.override).toHaveBeenCalledWith(11, {
        points_awarded: 4,
        reviewer_note: undefined,
      });
    });
  });

  it('bulk-approves selected grades via checkbox selection', async () => {
    mockGradesService.bulkApprove.mockResolvedValue({
      approved_count: 1,
      grade_ids: [11],
    });
    renderQueue();
    expect(await screen.findByTestId('select-11')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('select-11'));
    fireEvent.click(screen.getByTestId('bulk-apply-selection'));

    await waitFor(() => {
      expect(mockGradesService.bulkApprove).toHaveBeenCalledWith({
        examId: 42,
        gradeIds: [11],
      });
    });
  });

  // EXAMCRAFT-49: no threshold-only path; bulk approval needs a selection.
  it('offers bulk approval only for the ticked selection', async () => {
    renderQueue();
    expect(await screen.findByTestId('bulk-apply-selection')).toBeDisabled();
    expect(screen.queryByTestId('bulk-apply-threshold')).not.toBeInTheDocument();
    expect(screen.queryByTestId('bulk-threshold')).not.toBeInTheDocument();
  });

  // TF-970: bulk-approve is Pro+; a 402 shows the upgrade banner instead of
  // the generic action-failure snackbar.
  it('shows the tier banner when bulk-approve is rejected with 402', async () => {
    mockGradesService.bulkApprove.mockRejectedValue(
      new ApiError({
        kind: 'permission',
        status: 402,
        message: 'Request failed (402)',
        detail: {
          error_code: 'auswertung_review_bulk_pro_only',
          message: 'ROHER BACKEND-TEXT',
          tier: 'starter',
          upgrade_to: 'professional',
        },
        errorCode: 'auswertung_review_bulk_pro_only',
      }),
    );
    renderQueue();
    fireEvent.click(await screen.findByTestId('select-11'));
    fireEvent.click(screen.getByTestId('bulk-apply-selection'));

    const banner = await screen.findByTestId('quota-banner');
    expect(banner).toHaveTextContent('Bulk-Review-Aktionen sind erst ab Professional verfügbar.');
    expect(banner).not.toHaveTextContent('ROHER BACKEND-TEXT');
    expect(screen.getByTestId('quota-banner-upgrade')).toBeInTheDocument();
    expect(screen.queryByText('Sammelfreigabe fehlgeschlagen')).not.toBeInTheDocument();
    expect(screen.queryByText('Aktion fehlgeschlagen.')).not.toBeInTheDocument();
  });

  it('blendet den Tier-Banner beim nächsten Bulk-Versuch aus', async () => {
    mockGradesService.bulkApprove
      .mockRejectedValueOnce(
        new ApiError({
          kind: 'permission',
          status: 402,
          message: 'Request failed (402)',
          detail: {
            error_code: 'auswertung_review_bulk_pro_only',
            tier: 'starter',
            upgrade_to: 'professional',
          },
        }),
      )
      .mockResolvedValueOnce({ approved_count: 1, grade_ids: [11] });
    renderQueue();
    fireEvent.click(await screen.findByTestId('select-11'));
    fireEvent.click(screen.getByTestId('bulk-apply-selection'));
    await screen.findByTestId('quota-banner');

    fireEvent.click(screen.getByTestId('bulk-apply-selection'));

    await waitFor(() => expect(mockGradesService.bulkApprove).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByTestId('quota-banner')).not.toBeInTheDocument());
  });

  // EXAMCRAFT-49: selection needs proof that the teacher looked at the card.
  it('shows Markdown-free, truncated question labels in the question filter (EXAMCRAFT-327)', async () => {
    const longText = `# Aufgabe\n\n**${'a'.repeat(100)}**`;
    mockGradesService.getReviewQueue.mockResolvedValue({
      total: 1,
      items: [{ ...baseQueue.items[0], question_text: longText }],
    });
    renderQueue();
    await waitFor(() => {
      expect(screen.getByTestId('review-card-11')).toBeInTheDocument();
    });

    fireEvent.mouseDown(
      within(screen.getByTestId('filter-question')).getByRole('combobox'),
    );
    const options = await screen.findAllByRole('option');
    const label = options[1].textContent ?? '';
    expect(label.startsWith('Aufgabe ' + 'a'.repeat(10))).toBe(true);
    expect(label).not.toMatch(/[#*]/);
    expect(label.endsWith('…')).toBe(true);
    expect(label.length).toBe(81);
  });

  describe('viewing proof for bulk approval', () => {
    type Entry = Pick<IntersectionObserverEntry, 'target' | 'isIntersecting' | 'intersectionRatio'>;
    let callbacks: Array<(entries: Entry[]) => void>;
    let observed: Element[];
    const originalIO = global.IntersectionObserver;

    beforeEach(() => {
      jest.useFakeTimers();
      callbacks = [];
      observed = [];
      global.IntersectionObserver = class {
        constructor(cb: (entries: Entry[]) => void) {
          callbacks.push(cb);
        }
        observe(el: Element) {
          observed.push(el);
        }
        unobserve() {}
        disconnect() {}
        takeRecords() {
          return [];
        }
      } as unknown as typeof IntersectionObserver;
      mockGradesService.getReviewQueue.mockResolvedValue({
        total: 1,
        items: [{ ...baseQueue.items[0], viewed: false }],
      });
      mockGradesService.markViewed.mockResolvedValue({ viewed_count: 1 });
    });

    afterEach(() => {
      jest.useRealTimers();
      global.IntersectionObserver = originalIO;
    });

    const intersect = (visible: boolean) =>
      act(() => {
        callbacks.forEach((cb) =>
          observed.forEach((target) =>
            cb([
              {
                target,
                isIntersecting: visible,
                intersectionRatio: visible ? 0.9 : 0,
              },
            ]),
          ),
        );
      });

    it('keeps an unseen card locked and marked', async () => {
      renderQueue();
      expect(await screen.findByTestId('not-viewed-11')).toBeInTheDocument();
      expect(screen.getByTestId('select-11')).toBeDisabled();
    });

    it('unlocks the card after it stayed on screen and reports it once', async () => {
      renderQueue();
      await screen.findByTestId('not-viewed-11');
      intersect(true);
      act(() => {
        jest.advanceTimersByTime(2500);
      });
      await waitFor(() =>
        expect(mockGradesService.markViewed).toHaveBeenCalledWith({
          examId: 42,
          gradeIds: [11],
        }),
      );
      await waitFor(() => expect(screen.getByTestId('select-11')).toBeEnabled());
      expect(screen.queryByTestId('not-viewed-11')).not.toBeInTheDocument();
      expect(mockGradesService.markViewed).toHaveBeenCalledTimes(1);
    });

    it('does not count scrolling past a card', async () => {
      renderQueue();
      await screen.findByTestId('not-viewed-11');
      intersect(true);
      act(() => {
        jest.advanceTimersByTime(500);
      });
      intersect(false);
      act(() => {
        jest.advanceTimersByTime(5000);
      });
      expect(mockGradesService.markViewed).not.toHaveBeenCalled();
      expect(screen.getByTestId('select-11')).toBeDisabled();
    });
  });

  it('renders empty state when queue is empty', async () => {
    mockGradesService.getReviewQueue.mockResolvedValue({ items: [], total: 0 });
    renderQueue();
    await waitFor(() => {
      // Empty hint key lands as a success alert
      const alert = screen.getByRole('alert');
      expect(within(alert).getByText(/keine offenen|no open/i)).toBeInTheDocument();
    });
  });

  it('labels the queue as AI-assisted grading suggestions (Art. 50)', async () => {
    mockGradesService.getReviewQueue.mockResolvedValue({ items: [], total: 0 });
    renderQueue();
    expect(await screen.findByTestId('ai-notice-gradingSuggestion')).toHaveTextContent(
      'KI-gestützter Bewertungsvorschlag',
    );
  });

  it('shows error alert when load fails', async () => {
    mockGradesService.getReviewQueue.mockRejectedValue(
      new Error('Boom'),
    );
    renderQueue();
    await waitFor(() => {
      expect(
        screen.getByText(/Review-Queue konnte nicht|Could not load/i),
      ).toBeInTheDocument();
    });
  });

  /**
   * TF-772. These two are the pair that makes the conversion observable: the
   * old code read `err.message` and would have shown "Boom" in both cases, and
   * a test that only asserts the fallback text cannot tell the two paths apart.
   * `grades_approve_failed` was chosen over the queue's load error because its
   * sentence and the fallback's ("Aktion fehlgeschlagen.") share no words.
   */
  it('zeigt den Satz des spezifischen Codes statt des Fallbacks (TF-772)', async () => {
    mockGradesService.approve.mockRejectedValue(
      new AppError('grades_approve_failed', 'Grade nicht gefunden', 404),
    );
    renderQueue();

    fireEvent.click(await screen.findByTestId('approve-11'));

    expect(
      await screen.findByText('Bewertung konnte nicht übernommen werden'),
    ).toBeInTheDocument();
    expect(screen.queryByText('Aktion fehlgeschlagen.')).not.toBeInTheDocument();
    // Das Backend-`detail` ist nur für die Log-Zeile und darf nie gerendert
    // werden — genau die Zusicherung, die vor TF-772 nicht galt.
    expect(screen.queryByText(/Grade nicht gefunden/)).not.toBeInTheDocument();
  });

  it('fällt auf den Schlüssel des Aufrufers zurück, wenn der Fehler untypisiert ist', async () => {
    mockGradesService.approve.mockRejectedValue(new Error('Boom'));
    renderQueue();

    fireEvent.click(await screen.findByTestId('approve-11'));

    expect(await screen.findByText('Aktion fehlgeschlagen.')).toBeInTheDocument();
    expect(screen.queryByText(/Boom/)).not.toBeInTheDocument();
  });
});
