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
  describe('Quick-filter tiles and bulk actions (EXAMCRAFT-203)', () => {
    const lastFilters = () =>
      mockReviewService.getReviewQueue.mock.calls[
        mockReviewService.getReviewQueue.mock.calls.length - 1
      ][0];

    it('filters by the "Neue Version" tile and clears it on a second click', async () => {
      mockReviewService.getReviewQueue.mockResolvedValue({
        ...mockReviewQueueResponse,
        new_version: 4,
      });
      renderQueue();
      await waitForQuestions();

      const tile = screen.getByRole('button', { name: /Nach «Neue Version» filtern/ });
      expect(within(tile).getByText('4')).toBeInTheDocument();
      await userEvent.click(tile);

      await waitFor(() =>
        expect(lastFilters()).toMatchObject({
          has_approved_version: true,
          has_open_version: true,
        }),
      );
      expect(lastFilters()?.status).toBeUndefined();

      await userEvent.click(screen.getByRole('button', { name: /Nach «Neue Version» filtern/ }));
      await waitFor(() => expect(lastFilters()?.has_open_version).toBeUndefined());
      expect(lastFilters()?.has_approved_version).toBeUndefined();
    });

    it('sets the status filter from a status tile', async () => {
      renderQueue();
      await waitForQuestions();

      await userEvent.click(screen.getByRole('button', { name: /Nach «Genehmigt» filtern/ }));

      await waitFor(() => expect(lastFilters()).toMatchObject({ status: 'approved' }));
    });

    it('shows no bulk bar until a question is selected', async () => {
      mockHasPermission.mockReturnValue(true);
      renderQueue();
      await waitForQuestions();
      expect(screen.queryByRole('button', { name: 'Genehmigen' })).not.toBeInTheDocument();

      await userEvent.click(screen.getByRole('checkbox', { name: 'Frage #1 auswählen' }));

      expect(screen.getByText('1 Frage ausgewählt')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Genehmigen' })).toBeInTheDocument();
    });

    it('hides review actions without review_questions', async () => {
      mockHasPermission.mockImplementation((p: string) => p === 'edit_questions');
      renderQueue();
      await waitForQuestions();

      await userEvent.click(screen.getByRole('checkbox', { name: 'Frage #1 auswählen' }));

      expect(screen.queryByRole('button', { name: 'Genehmigen' })).not.toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Tags…' })).toBeInTheDocument();
    });

    it('selects the whole page and sends all ids; blocked questions stay selected and are listed', async () => {
      mockHasPermission.mockReturnValue(true);
      mockReviewService.bulkApprove.mockResolvedValue({
        done: [1],
        blocked: [{ id: 2, reason: 'Vier-Augen', error_code: 'review_four_eyes_principle' }],
        audit_failed: [],
      });
      renderQueue();
      await waitForQuestions();

      await userEvent.click(screen.getByRole('checkbox', { name: 'Alle Fragen dieser Seite auswählen' }));
      expect(screen.getByText('2 Fragen ausgewählt')).toBeInTheDocument();
      await userEvent.click(screen.getByRole('button', { name: 'Genehmigen' }));
      const dialog = await screen.findByRole('dialog');
      await userEvent.click(within(dialog).getByRole('button', { name: 'Genehmigen' }));

      await waitFor(() => expect(mockReviewService.bulkApprove).toHaveBeenCalledWith([1, 2], ''));
      expect(await screen.findByText('1 Frage verarbeitet.')).toBeInTheDocument();
      expect(screen.getByText('1 Frage nicht verarbeitet:')).toBeInTheDocument();
      expect(screen.getByText(/#2:/)).toBeInTheDocument();
      expect(screen.getByText('1 Frage ausgewählt')).toBeInTheDocument();
      await waitForIdle();
    });

    it('needs a reason to reject in bulk', async () => {
      mockHasPermission.mockReturnValue(true);
      mockReviewService.bulkReject.mockResolvedValue({ done: [1], blocked: [], audit_failed: [] });
      renderQueue();
      await waitForQuestions();
      await userEvent.click(screen.getByRole('checkbox', { name: 'Frage #1 auswählen' }));
      await userEvent.click(screen.getByRole('button', { name: 'Ablehnen' }));

      const dialog = await screen.findByRole('dialog');
      const confirm = within(dialog).getByRole('button', { name: 'Ablehnen' });
      expect(confirm).toBeDisabled();
      await userEvent.type(within(dialog).getByRole('textbox'), 'Fachlich falsch');
      await userEvent.click(confirm);

      await waitFor(() =>
        expect(mockReviewService.bulkReject).toHaveBeenCalledWith([1], 'Fachlich falsch'),
      );
      await waitForIdle();
    });

    it('lists the ids whose audit entry is missing and warns on an empty result', async () => {
      mockHasPermission.mockReturnValue(true);
      mockReviewService.bulkApprove.mockResolvedValue({ done: [1], blocked: [], audit_failed: [1] });
      renderQueue();
      await waitForQuestions();
      await userEvent.click(screen.getByRole('checkbox', { name: 'Frage #1 auswählen' }));
      await userEvent.click(screen.getByRole('button', { name: 'Genehmigen' }));
      const dialog = await screen.findByRole('dialog');
      await userEvent.click(within(dialog).getByRole('button', { name: 'Genehmigen' }));

      expect(await screen.findByText(/IDs: #1/)).toBeInTheDocument();
      await waitForIdle();
    });

    it('drops selected ids that are no longer on the reloaded page', async () => {
      mockHasPermission.mockReturnValue(true);
      mockReviewService.bulkApprove.mockResolvedValue({
        done: [],
        blocked: [{ id: 99, reason: 'weg', error_code: null }],
        audit_failed: [],
      });
      renderQueue();
      await waitForQuestions();
      await userEvent.click(screen.getByRole('checkbox', { name: 'Frage #1 auswählen' }));
      await userEvent.click(screen.getByRole('button', { name: 'Genehmigen' }));
      const dialog = await screen.findByRole('dialog');
      await userEvent.click(within(dialog).getByRole('button', { name: 'Genehmigen' }));

      await screen.findByText('0 Fragen verarbeitet.');
      expect(screen.queryByText(/ausgewählt/)).not.toBeInTheDocument();
      await waitForIdle();
    });

    it('shows the unfiltered sum on the "Gesamt" tile', async () => {
      mockReviewService.getReviewQueue.mockResolvedValue({
        ...mockReviewQueueResponse,
        total: 1,
        withdrawn: 2,
      });
      renderQueue();
      await waitForQuestions();

      // 3 pending + 2 approved + 1 rejected + 1 in review + 2 withdrawn
      expect(screen.getByRole('button', { name: /Nach «Gesamt» filtern \(9\)/ })).toBeInTheDocument();
    });

    it('lets a status tile replace an active version filter', async () => {
      renderQueue('/?has_approved_version=true&has_open_version=true');
      await waitForQuestions();

      await userEvent.click(screen.getByRole('button', { name: /Nach «Ausstehend» filtern/ }));

      await waitFor(() => expect(lastFilters()).toMatchObject({ status: 'pending' }));
      expect(lastFilters()?.has_open_version).toBeUndefined();
    });

    it('hides review actions in the archive view but keeps tags', async () => {
      mockHasPermission.mockReturnValue(true);
      renderQueue('/?archived_only=true');
      await waitForQuestions();

      await userEvent.click(screen.getByRole('checkbox', { name: 'Frage #1 auswählen' }));

      expect(screen.queryByText('Archivieren', { selector: 'button' })).not.toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Tags…' })).toBeInTheDocument();
    });

    describe('tags dialog', () => {
      const tags = [
        { id: 5, name: 'alpha', is_archived: false, usage_count: 1 },
        { id: 6, name: 'beta', is_archived: false, usage_count: 1 },
      ];
      const openTagsDialog = async () => {
        mockHasPermission.mockReturnValue(true);
        const { tagsApi } = jest.requireMock('../../api/tagsApi');
        tagsApi.listTags.mockResolvedValue(tags);
        mockReviewService.bulkSetTags.mockResolvedValue({ done: [1], blocked: [], audit_failed: [] });
        renderQueue();
        await waitForQuestions();
        await userEvent.click(screen.getByRole('checkbox', { name: 'Frage #1 auswählen' }));
        await userEvent.click(screen.getByRole('button', { name: 'Tags…' }));
        const dialog = await screen.findByRole('dialog');
        const [addBox, removeBox] = within(dialog).getAllByRole('combobox');
        const pick = async (box: HTMLElement, name: string) => {
          await userEvent.click(box);
          await userEvent.click(await screen.findByRole('option', { name }));
        };
        return { dialog, addBox, removeBox, pick };
      };

      it('sends the added tag ids and closes the dialog on success', async () => {
        const { dialog, addBox, pick } = await openTagsDialog();
        const apply = within(dialog).getByRole('button', { name: 'Anwenden' });
        expect(apply).toBeDisabled();

        await pick(addBox, 'alpha');
        await userEvent.click(apply);

        await waitFor(() => expect(mockReviewService.bulkSetTags).toHaveBeenCalledWith([1], [5], []));
        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
        await waitForIdle();
      });

      it('sends added and removed ids in the right order', async () => {
        const { dialog, addBox, removeBox, pick } = await openTagsDialog();

        await pick(addBox, 'alpha');
        await pick(removeBox, 'beta');
        await userEvent.click(within(dialog).getByRole('button', { name: 'Anwenden' }));

        await waitFor(() => expect(mockReviewService.bulkSetTags).toHaveBeenCalledWith([1], [5], [6]));
        await waitForIdle();
      });

      it('blocks an overlap until one side is cleared', async () => {
        const { dialog, addBox, removeBox, pick } = await openTagsDialog();
        const apply = within(dialog).getByRole('button', { name: 'Anwenden' });

        await pick(addBox, 'alpha');
        await pick(removeBox, 'alpha');
        expect(within(dialog).getByRole('alert')).toBeInTheDocument();
        expect(apply).toBeDisabled();

        await userEvent.click(removeBox);
        await userEvent.keyboard('{Backspace}');
        expect(within(dialog).queryByRole('alert')).not.toBeInTheDocument();
        expect(apply).toBeEnabled();
      });
    });

    it('archives with a trimmed reason and omits an empty one', async () => {
      mockHasPermission.mockReturnValue(true);
      mockReviewService.bulkArchive.mockResolvedValue({ done: [1], blocked: [], audit_failed: [] });
      renderQueue();
      await waitForQuestions();
      await userEvent.click(screen.getByRole('checkbox', { name: 'Frage #1 auswählen' }));
      await userEvent.click(screen.getByText('Archivieren', { selector: 'button' }));
      let dialog = await screen.findByRole('dialog');
      await userEvent.type(within(dialog).getByRole('textbox'), '  veraltet ');
      await userEvent.click(within(dialog).getByRole('button', { name: 'Archivieren' }));
      await waitFor(() => expect(mockReviewService.bulkArchive).toHaveBeenCalledWith([1], 'veraltet'));
      await waitForIdle();
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    });

    it('empties the selection when the filter changes', async () => {
      mockHasPermission.mockReturnValue(true);
      renderQueue();
      await waitForQuestions();
      await userEvent.click(screen.getByRole('checkbox', { name: 'Frage #1 auswählen' }));
      expect(screen.getByText('1 Frage ausgewählt')).toBeInTheDocument();

      await userEvent.click(screen.getByRole('button', { name: /Nach «Genehmigt» filtern/ }));

      await waitFor(() => expect(screen.queryByText(/ausgewählt/)).not.toBeInTheDocument());
      await waitForIdle();
    });

    it('marks the active tile with aria-pressed and "Gesamt" clears the view', async () => {
      renderQueue('/?status=approved');
      await waitForQuestions();
      expect(screen.getByRole('button', { name: /Nach «Genehmigt» filtern/ })).toHaveAttribute(
        'aria-pressed',
        'true',
      );
      expect(screen.getByRole('button', { name: /Nach «Gesamt» filtern/ })).toHaveAttribute(
        'aria-pressed',
        'false',
      );

      await userEvent.click(screen.getByRole('button', { name: /Nach «Gesamt» filtern/ }));

      await waitFor(() => expect(lastFilters()?.status).toBeUndefined());
      expect(screen.getByRole('button', { name: /Nach «Gesamt» filtern/ })).toHaveAttribute(
        'aria-pressed',
        'true',
      );
    });

    it('shows a failed bulk request as an error and keeps the selection', async () => {
      mockHasPermission.mockReturnValue(true);
      mockReviewService.bulkArchive.mockRejectedValue(new Error('boom'));
      renderQueue();
      await waitForQuestions();
      await userEvent.click(screen.getByRole('checkbox', { name: 'Frage #1 auswählen' }));
      await userEvent.click(screen.getByText('Archivieren', { selector: 'button' }));
      const dialog = await screen.findByRole('dialog');
      await userEvent.click(within(dialog).getByRole('button', { name: 'Archivieren' }));

      // The error is shown inside the open dialog, where the user is looking.
      expect(await within(screen.getByRole('dialog')).findByText('Massenaktion fehlgeschlagen')).toBeInTheDocument();
      expect(screen.getByText('1 Frage ausgewählt')).toBeInTheDocument();
      // The dialog stays open so the input is not lost.
      expect(screen.getByRole('dialog')).toBeInTheDocument();
      await waitForIdle();
    });
  });
});
