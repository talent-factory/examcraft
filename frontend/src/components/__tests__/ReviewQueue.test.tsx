import React from 'react';
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@testing-library/jest-dom';
import { ThemeProvider, createTheme } from '@mui/material/styles';
import { MemoryRouter } from 'react-router-dom';
import ReviewQueue from '../ReviewQueue';
import { ReviewService } from '../../services/ReviewService';
import { QuestionReview, ReviewStatus } from '../../types/review';

// TF-838 (PR #286 review): mocked so this suite doesn't fire real, unmocked
// heartbeat POSTs as a side effect on every render.
jest.mock('../../hooks/useActivityHeartbeat', () => ({
  useActivityHeartbeat: jest.fn(),
}));

const mockHasPermission = jest.fn();
jest.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({ hasPermission: mockHasPermission }),
}));

const mockNavigate = jest.fn();
jest.mock('react-router-dom', () => ({
  ...jest.requireActual('react-router-dom'),
  useNavigate: () => mockNavigate,
}));

// The editor dialog pulls in tagsApi (ESM axios) — same stubs as QuestionEditor.test.tsx.
jest.mock('../../api/tagsApi', () => ({
  tagsApi: {
    listTags: jest.fn().mockResolvedValue([]),
    createTag: jest.fn(),
    setQuestionTags: jest.fn().mockResolvedValue({ tags: [] }),
    removeQuestionTag: jest.fn(),
  },
}));
jest.mock('../shared/TagAutocomplete', () => ({
  __esModule: true,
  default: () => null,
}));

jest.mock('../../services/ReviewService');
const mockReviewService = ReviewService as jest.Mocked<typeof ReviewService>;

const theme = createTheme();

const renderQueue = (initialEntry = '/') =>
  render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <ThemeProvider theme={theme}>
        <ReviewQueue />
      </ThemeProvider>
    </MemoryRouter>
  );

/**
 * ReviewQueue tests. The suite sat on `describe.skip` with English labels
 * until TF-1057; it now asserts the German copy the global i18n mock in
 * setupTests.ts renders from de/translation.json. Which fallback code each
 * service call maps to is pinned in services/__tests__/ReviewService.errors.test.ts
 * and not repeated here — this suite covers the component's wiring.
 */

const mockQuestions: QuestionReview[] = [
  {
    id: 1,
    question_text: 'What is a heap data structure?',
    question_type: 'single_choice',
    options: ['A tree-based structure', 'A linear structure'],
    correct_answer: 'A tree-based structure',
    explanation: 'A heap is a tree-based structure.',
    difficulty: 'medium',
    topic: 'Data Structures',
    language: 'en',
    confidence_score: 0.85,
    bloom_level: 3,
    estimated_time_minutes: 5,
    quality_tier: 'A',
    review_status: ReviewStatus.PENDING,
    exam_id: 'exam_123',
    created_at: '2025-10-19T10:00:00Z',
    updated_at: '2025-10-19T10:00:00Z'
  },
  {
    id: 2,
    question_text: 'Explain the concept of polymorphism.',
    question_type: 'open_ended',
    correct_answer: 'Polymorphism allows objects of different types...',
    difficulty: 'hard',
    topic: 'OOP',
    language: 'en',
    confidence_score: 0.75,
    bloom_level: 4,
    estimated_time_minutes: 10,
    quality_tier: 'B',
    review_status: ReviewStatus.PENDING,
    exam_id: 'exam_124',
    created_at: '2025-10-19T11:00:00Z',
    updated_at: '2025-10-19T11:00:00Z'
  }
];

const mockReviewQueueResponse = {
  total: 7,
  pending: 3,
  approved: 2,
  rejected: 1,
  in_review: 1,
  questions: mockQuestions
};

/** The question cards render once the first queue response has arrived. */
const waitForQuestions = () => screen.findByText('What is a heap data structure?');

/** Card actions exist once per card; the first one belongs to question 1. */
const firstCardButton = (name: string) => screen.getAllByRole('button', { name })[0];

/**
 * The component clears `loading` in the finally block of every async handler.
 * A test that clicks an action must wait for that to settle, otherwise the
 * state update lands after the test has returned, outside act(...). Waiting
 * for the refresh button (disabled while loading) covers it. hidden: an open
 * MUI dialog marks the page behind it aria-hidden.
 */
const waitForIdle = () =>
  waitFor(() => {
    expect(screen.getByRole('button', { name: 'Aktualisieren', hidden: true })).toBeEnabled();
  });

describe('ReviewQueue', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockHasPermission.mockReturnValue(false);
    mockReviewService.getReviewQueue.mockResolvedValue(mockReviewQueueResponse);
  });

  describe('Rendering', () => {
    it('renders title, statistics and the loaded questions', async () => {
      renderQueue();

      expect(screen.getByText('Fragen-Review Queue')).toBeInTheDocument();
      await waitForQuestions();
      expect(screen.getByText('Explain the concept of polymorphism.')).toBeInTheDocument();

      // Each statistic card pairs the count from the response with its label.
      const stats: Array<[string, string]> = [
        ['Gesamt', '7'],
        ['Ausstehend', '3'],
        ['Genehmigt', '2'],
        ['Abgelehnt', '1'],
      ];
      for (const [label, value] of stats) {
        // eslint-disable-next-line testing-library/no-node-access
        const card = screen.getAllByText(label)[0].closest('.MuiCardContent-root') as HTMLElement;
        expect(within(card).getByText(value)).toBeInTheDocument();
      }
    });

    it('shows the empty-state message when no question matches', async () => {
      mockReviewService.getReviewQueue.mockResolvedValue({
        total: 0,
        pending: 0,
        approved: 0,
        rejected: 0,
        in_review: 0,
        questions: []
      });

      renderQueue();

      expect(
        await screen.findByText('Keine Fragen gefunden, die deinen Filtern entsprechen.')
      ).toBeInTheDocument();
    });

    it('shows the translated load error, not the raw message', async () => {
      mockReviewService.getReviewQueue.mockRejectedValue(new Error('Failed to load'));

      renderQueue();

      expect(await screen.findByText('Fragen konnten nicht geladen werden')).toBeInTheDocument();
      expect(screen.queryByText(/Failed to load/)).not.toBeInTheDocument();
    });

    it('clears rows and the pager after a failed reload instead of keeping the old list', async () => {
      renderQueue();
      await waitForQuestions();
      mockReviewService.getReviewQueue.mockRejectedValueOnce(new Error('boom'));

      fireEvent.change(screen.getByLabelText('Nach Status filtern'), {
        target: { value: 'approved' },
      });

      expect(await screen.findByText('Fragen konnten nicht geladen werden')).toBeInTheDocument();
      expect(screen.queryByText(mockQuestions[0].question_text)).not.toBeInTheDocument();
      expect(
        screen.queryByText('Keine Fragen gefunden, die deinen Filtern entsprechen.'),
      ).not.toBeInTheDocument();
    });

    it('ignores a slow answer to an older filter', async () => {
      renderQueue();
      await waitForQuestions();
      let resolveOld: (v: unknown) => void = () => undefined;
      mockReviewService.getReviewQueue
        .mockImplementationOnce(() => new Promise((res) => { resolveOld = res; }))
        .mockResolvedValueOnce({
          questions: [], total: 0, pending: 0, approved: 0, rejected: 0, in_review: 0,
        } as never);

      fireEvent.change(screen.getByLabelText('Nach Status filtern'), { target: { value: 'approved' } });
      fireEvent.change(screen.getByLabelText('Nach Status filtern'), { target: { value: 'rejected' } });
      await waitFor(() => expect(mockReviewService.getReviewQueue).toHaveBeenCalledTimes(3));
      await act(async () => {
        resolveOld({ questions: mockQuestions, total: 2, pending: 2, approved: 0, rejected: 0, in_review: 0 });
      });

      expect(screen.queryByText(mockQuestions[0].question_text)).not.toBeInTheDocument();
    });
  });

  describe('Filters', () => {
    // The shared filter bar (EXAMCRAFT-195) uses native selects with an
    // accessible name; the state lives in the URL and maps 1:1 to the API call.
    it('reloads the queue with the chosen status (catalog filter)', async () => {
      renderQueue();
      await waitForQuestions();

      fireEvent.change(screen.getByLabelText('Nach Status filtern'), {
        target: { value: 'in_review' },
      });

      await waitFor(() => {
        expect(mockReviewService.getReviewQueue).toHaveBeenLastCalledWith(
          expect.objectContaining({ status: 'in_review', offset: 0 })
        );
      });
      await waitForIdle();
    });

    it('offers the withdrawn status next to the four version statuses', async () => {
      renderQueue();
      await waitForQuestions();

      const options = within(screen.getByLabelText('Nach Status filtern'))
        .getAllByRole('option')
        .map((o) => o.getAttribute('value'));
      expect(options).toEqual(['', 'pending', 'in_review', 'approved', 'rejected', 'withdrawn']);
    });

    it('reloads the queue with the chosen type chip and difficulty', async () => {
      renderQueue();
      await waitForQuestions();

      await userEvent.click(screen.getByRole('button', { name: 'Einfachauswahl' }));
      await waitFor(() => {
        expect(mockReviewService.getReviewQueue).toHaveBeenLastCalledWith(
          expect.objectContaining({ question_type: 'single_choice' })
        );
      });

      await userEvent.click(screen.getByRole('button', { name: /Weitere Filter/ }));
      fireEvent.change(screen.getByLabelText('Nach Schwierigkeit filtern'), {
        target: { value: 'medium' },
      });
      await waitFor(() => {
        expect(mockReviewService.getReviewQueue).toHaveBeenLastCalledWith(
          expect.objectContaining({ question_type: 'single_choice', difficulty: 'medium' })
        );
      });
      await waitForIdle();
    });

    it('restores filters, sort, page size and page from the URL', async () => {
      renderQueue('/?status=approved&search=heap&sort=most_used&limit=25&offset=50&tag_ids=3,4');

      await waitFor(() => {
        expect(mockReviewService.getReviewQueue).toHaveBeenCalledWith(
          expect.objectContaining({
            status: 'approved',
            search: 'heap',
            sort: 'most_used',
            limit: 25,
            offset: 50,
            tag_ids: [3, 4],
          })
        );
      });
      expect(screen.getByLabelText('Fragen durchsuchen')).toHaveValue('heap');
      expect(screen.getByLabelText('Sortierung')).toHaveValue('most_used');
      await waitForQuestions();
      await waitForIdle();
    });

    it('goes back to page 1 when a filter changes, and resets everything on demand', async () => {
      renderQueue('/?offset=50&limit=25');
      await waitForQuestions();

      await userEvent.click(screen.getByRole('button', { name: 'Einfachauswahl' }));
      await waitFor(() => {
        expect(mockReviewService.getReviewQueue).toHaveBeenLastCalledWith(
          expect.objectContaining({ question_type: 'single_choice', offset: 0, limit: 25 })
        );
      });

      await userEvent.click(screen.getByRole('button', { name: 'Alle zurücksetzen' }));
      await waitFor(() => {
        expect(mockReviewService.getReviewQueue).toHaveBeenLastCalledWith(
          expect.objectContaining({ question_type: undefined, limit: 25 })
        );
      });
      await waitForIdle();
    });

    it('switches to the archive view', async () => {
      renderQueue();
      await waitForQuestions();

      await userEvent.click(screen.getByRole('button', { name: 'Archiv anzeigen' }));

      await waitFor(() => {
        expect(mockReviewService.getReviewQueue).toHaveBeenLastCalledWith(
          expect.objectContaining({ archived_only: true })
        );
      });
      expect(screen.getByRole('button', { name: 'Aktive anzeigen' })).toBeInTheDocument();
      await waitForIdle();
    });

    it('reloads the queue when refresh is clicked', async () => {
      renderQueue();
      await waitForQuestions();
      mockReviewService.getReviewQueue.mockClear();

      await userEvent.click(screen.getByRole('button', { name: 'Aktualisieren' }));

      await waitFor(() => {
        expect(mockReviewService.getReviewQueue).toHaveBeenCalledTimes(1);
      });
      await waitForIdle();
    });
  });

  describe('Approve/Reject', () => {
    it('offers no approve or reject button in the row (done in the detail view)', async () => {
      renderQueue();
      await waitForQuestions();
      expect(screen.queryByRole('button', { name: 'Genehmigen' })).not.toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Ablehnen' })).not.toBeInTheDocument();
      await waitForIdle();
    });
  });

  describe('Other Card Actions', () => {
    it('starts a review and navigates to the review page', async () => {
      mockReviewService.startReview.mockResolvedValue(mockQuestions[0]);

      renderQueue();
      await waitForQuestions();
      await userEvent.click(firstCardButton('Prüfen'));

      await waitFor(() => {
        expect(mockNavigate).toHaveBeenCalledWith('/questions/review/1', {
          state: { fromList: true },
        });
      });
      expect(mockReviewService.startReview).toHaveBeenCalledWith(1);
      await waitForIdle();
    });

    it('opens the editor for the clicked question', async () => {
      renderQueue();
      await waitForQuestions();

      await userEvent.click(firstCardButton('Frage bearbeiten'));

      const dialog = await screen.findByRole('dialog');
      expect(within(dialog).getByDisplayValue('What is a heap data structure?')).toBeInTheDocument();
      await waitForIdle();
    });

    it('adds a comment through the comment dialog', async () => {
      renderQueue();
      await waitForQuestions();
      await userEvent.click(firstCardButton('Kommentar hinzufügen'));

      const dialog = await screen.findByRole('dialog');
      const submit = within(dialog).getByRole('button', { name: 'Kommentar hinzufügen' });
      expect(submit).toBeDisabled();

      fireEvent.change(within(dialog).getByLabelText('Kommentar'), {
        target: { value: 'Distractor B is too obvious' }
      });
      await userEvent.click(submit);

      await waitFor(() => {
        expect(mockReviewService.addComment).toHaveBeenCalledWith(1, {
          comment_text: 'Distractor B is too obvious',
          comment_type: 'general'
        });
      });
      await waitForIdle();
    });

    it('archives a question and reloads', async () => {
      renderQueue();
      await waitForQuestions();
      mockReviewService.getReviewQueue.mockClear();
      await userEvent.click(firstCardButton('Archivieren'));

      await waitFor(() => {
        expect(mockReviewService.archiveQuestion).toHaveBeenCalledWith(1);
      });
      await waitFor(() => {
        expect(mockReviewService.getReviewQueue).toHaveBeenCalledTimes(1);
      });
      await waitForIdle();
    });
  });

  describe('Hard Delete (TF-396/TF-408)', () => {
    const archivedResponse = {
      ...mockReviewQueueResponse,
      questions: [{ ...mockQuestions[0], archived_at: '2025-10-20T10:00:00Z' }],
    };

    it('hides the delete action without the delete_questions permission', async () => {
      mockReviewService.getReviewQueue.mockResolvedValue(archivedResponse);

      renderQueue();
      await waitForQuestions();

      expect(screen.getByRole('button', { name: 'Wiederherstellen' })).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Endgültig löschen' })).not.toBeInTheDocument();
      expect(mockHasPermission).toHaveBeenCalledWith('delete_questions');
    });

    it('shows a failed delete inline in the still-open dialog', async () => {
      mockHasPermission.mockReturnValue(true);
      mockReviewService.getReviewQueue.mockResolvedValue(archivedResponse);
      mockReviewService.deleteQuestion.mockRejectedValue(new Error('in use'));

      renderQueue();
      await waitForQuestions();
      await userEvent.click(screen.getByRole('button', { name: 'Endgültig löschen' }));

      const dialog = await screen.findByRole('dialog');
      await userEvent.click(within(dialog).getByRole('button', { name: 'Löschen' }));

      expect(await within(dialog).findByText('Löschen fehlgeschlagen')).toBeInTheDocument();
      expect(mockReviewService.deleteQuestion).toHaveBeenCalledWith(1);
      expect(screen.getByRole('dialog')).toBeInTheDocument();
      await waitForIdle();
    });
  });
});
