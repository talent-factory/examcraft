/**
 * QuestionReviewDetail tests.
 *
 * TF-772 PR 3: all five catch blocks (load, save, approve, reject, add
 * comment) migrated to `translateError`. This component had no test file at
 * all, so the migration went live with zero coverage of any of its five
 * error paths — these tests pin that behaviour.
 */

import React from 'react';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import '@testing-library/jest-dom';
import QuestionReviewDetail from '../QuestionReviewDetail';
import { ReviewService } from '../../services/ReviewService';
import { AppError } from '../../errors';
import { ReviewStatus } from '../../types/review';

// TF-838 (PR #286 review): mocked so this suite doesn't fire real, unmocked
// heartbeat POSTs as a side effect on every render.
jest.mock('../../hooks/useActivityHeartbeat', () => ({
  useActivityHeartbeat: jest.fn(),
}));

jest.mock('../../services/ReviewService', () => ({
  ReviewService: {
    getQuestionDetail: jest.fn(),
    getComments: jest.fn(),
    getVersions: jest.fn(),
    createVersion: jest.fn(),
    checkQuestion: jest.fn(),
    editQuestion: jest.fn(),
    approveQuestion: jest.fn(),
    rejectQuestion: jest.fn(),
    addComment: jest.fn(),
  },
}));

// The metadata bar needs a QueryClient (tag autocomplete) and is not under test here.
jest.mock('../QuestionMetadataBar', () => ({
  __esModule: true,
  default: () => null,
}));

// EXAMCRAFT-232: records the props the review page hands to the AI panel gate.
const mockGate = jest.fn();
jest.mock('../review/AiEditPanelGate', () => ({
  __esModule: true,
  default: (props: unknown) => {
    mockGate(props);
    return null;
  },
}));

const mockNavigate = jest.fn();
const mockBlocker = { state: 'unblocked', proceed: jest.fn(), reset: jest.fn() };
const mockUseBlocker = jest.fn((..._args: unknown[]) => mockBlocker);
// File-wide: the blocked-state tests must not leak into later describes.
beforeEach(() => {
  mockBlocker.state = 'unblocked';
  mockImplicitEdit = true;
  window.localStorage.setItem('examcraft_review_expert_mode', 'true');
});
afterEach(() => {
  jest.restoreAllMocks();
});
let mockLocation: { key: string; state?: { fromList: boolean } } = { key: 'default' };

jest.mock('react-router-dom', () => ({
  ...jest.requireActual('react-router-dom'),
  useParams: () => ({ id: '42' }),
  useNavigate: () => mockNavigate,
  useLocation: () => mockLocation,
  useBlocker: (...args: unknown[]) => mockUseBlocker(...args),
}));

const mockCurrentUser = { id: 1 };
let mockPermissions: string[] = [];
// EXAMCRAFT-267: editing needs edit_questions plus the expert mode. Most suites
// below exercise the editor, so they get both by default.
let mockImplicitEdit = true;
jest.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({
    user: mockCurrentUser,
    hasPermission: (p: string) =>
      mockPermissions.includes(p) || (p === 'edit_questions' && mockImplicitEdit),
  }),
}));

jest.mock('react-i18next', () => {
  // A mock that echoes every key would send every AppError down the fallback
  // branch and make the translated-text assertion below silently vacuous —
  // resolve the real errors.* block, same as the sibling admin dialog tests.
  //
  // `t` must stay referentially stable across calls: `loadQuestion` is a
  // useCallback([id, t]), and an unstable mock `t` re-triggers its effect on
  // every render — an infinite load->render->reload loop that never settles.
  const de = require('../../locales/de/translation.json');
  const t = (key: string) =>
    key.startsWith('errors.') ? (de.errors[key.slice('errors.'.length)] ?? key) : key;
  return {
    useTranslation: () => ({ t, i18n: { language: 'de' } }),
  };
});

const mockQuestion = {
  id: 42,
  question_type: 'open_ended',
  question_text: 'Was ist 1+1?',
  correct_answer: '2',
  explanation: 'Grundrechenart',
  difficulty: 'medium',
  review_status: ReviewStatus.IN_REVIEW,
  reviewed_by: 1, // matches mockCurrentUser.id, so isReviewer is true and the action buttons render
  tags: [],
};

describe('QuestionReviewDetail', () => {
  beforeEach(() => {
    (ReviewService.getComments as jest.Mock).mockResolvedValue([]);
    (ReviewService.getVersions as jest.Mock).mockResolvedValue([]);
    mockLocation = { key: 'default' };
    mockNavigate.mockClear();
    mockPermissions = [];
  });

  it('shows the translated message when getQuestionDetail rejects with a specific code', async () => {
    (ReviewService.getQuestionDetail as jest.Mock).mockRejectedValue(
      new AppError('review_fetch_question_failed', 'Question could not be loaded', 404),
    );

    render(<QuestionReviewDetail />);

    expect(
      await screen.findByText('Frage konnte nicht geladen werden'),
    ).toBeInTheDocument();
  });

  it.each([
    ['summer', '2026-07-15T19:21:00Z', /21:21/],
    ['winter', '2026-01-15T19:21:00Z', /20:21/],
  ])('shows comment times in local time, %s (EXAMCRAFT-50)', async (_season, moment, local) => {
    // Zone pinned as in displayTimezone.test.tsx; restored by the file-wide afterEach.
    // eslint-disable-next-line @typescript-eslint/unbound-method
    const original = Date.prototype.toLocaleString;
    jest
      .spyOn(Date.prototype, 'toLocaleString')
      .mockImplementation(function (this: Date, locales?: Intl.LocalesArgument, options?: Intl.DateTimeFormatOptions) {
        return original.call(this, locales, { timeZone: 'Europe/Zurich', ...options });
      });
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(mockQuestion);
    (ReviewService.getComments as jest.Mock).mockResolvedValue([
      { id: 1, question_id: 42, comment_text: 'Hinweis', comment_type: 'general', author: 'Anna', created_at: moment },
    ]);

    render(<QuestionReviewDetail />);

    expect(await screen.findByText(/^Anna/)).toHaveTextContent(local);
  });

  it('goes back in the history so the list keeps its filters', async () => {
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(mockQuestion);
    mockNavigate.mockClear();
    mockLocation = { key: 'abc123', state: { fromList: true } };

    render(<QuestionReviewDetail />);
    fireEvent.click(await screen.findByText('components.questionDetail.back'));

    expect(mockNavigate).toHaveBeenCalledWith(-1);
  });

  it('does not step back out of the app when the history entry is not the list', async () => {
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(mockQuestion);
    mockLocation = { key: 'after-login-redirect' };

    render(<QuestionReviewDetail />);
    fireEvent.click(await screen.findByText('components.questionDetail.back'));

    expect(mockNavigate).toHaveBeenCalledWith('/questions/review');
    expect(mockNavigate).not.toHaveBeenCalledWith(-1);
  });

  it('falls back to the plain list when opened by a deep link', async () => {
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(mockQuestion);
    mockNavigate.mockClear();
    mockLocation = { key: 'default' };

    render(<QuestionReviewDetail />);
    fireEvent.click(await screen.findByText('components.questionDetail.back'));

    expect(mockNavigate).toHaveBeenCalledWith('/questions/review');
  });

  it('locks saving for approved questions (EXAMCRAFT-171)', async () => {
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue({
      ...mockQuestion,
      review_status: ReviewStatus.APPROVED,
    });

    render(<QuestionReviewDetail />);

    const save = await screen.findByText('components.questionDetail.save');
    expect(save.closest('button')).toBeDisabled();
    expect(
      screen.getByText('components.questionCard.editLockedApproved'),
    ).toBeInTheDocument();
  });

  it('shows the translated message when editQuestion (save) rejects with a specific code', async () => {
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(mockQuestion);
    (ReviewService.editQuestion as jest.Mock).mockRejectedValue(
      new AppError('review_edit_failed', 'Question could not be edited', 500),
    );

    render(<QuestionReviewDetail />);
    fireEvent.click(await screen.findByText('components.questionDetail.save'));

    expect(
      await screen.findByText('Frage konnte nicht bearbeitet werden'),
    ).toBeInTheDocument();
  });

  it('shows the translated message when approveQuestion rejects with a specific code', async () => {
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(mockQuestion);
    (ReviewService.approveQuestion as jest.Mock).mockRejectedValue(
      new AppError('review_approve_failed', 'Question could not be approved', 500),
    );

    render(<QuestionReviewDetail />);
    fireEvent.click(await screen.findByText('components.questionCard.approveBtn'));
    // EXAMCRAFT-231: approving needs the explicit confirmation first.
    fireEvent.click(await screen.findByRole('checkbox'));
    fireEvent.click(
      screen.getAllByText('components.questionCard.approveBtn').slice(-1)[0],
    );

    expect(
      await screen.findByText('Frage konnte nicht genehmigt werden'),
    ).toBeInTheDocument();
  });

  it('shows the translated message when rejectQuestion rejects with a specific code', async () => {
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(mockQuestion);
    (ReviewService.rejectQuestion as jest.Mock).mockRejectedValue(
      new AppError('review_reject_failed', 'Question could not be rejected', 500),
    );

    render(<QuestionReviewDetail />);
    fireEvent.click(await screen.findByText('components.questionCard.rejectBtn'));

    expect(
      await screen.findByText('Frage konnte nicht abgelehnt werden'),
    ).toBeInTheDocument();
  });

  it('shows the fallback banner when addComment rejects without a specific code', async () => {
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(mockQuestion);
    (ReviewService.addComment as jest.Mock).mockRejectedValue(new Error('network blip'));

    render(<QuestionReviewDetail />);
    const input = await screen.findByPlaceholderText(
      'components.questionDetail.addCommentPlaceholder',
    );
    fireEvent.change(input, { target: { value: 'Bitte nochmal prüfen' } });
    fireEvent.click(screen.getByText('components.questionDetail.send'));

    await waitFor(() => {
      expect(
        screen.getByText('components.questionReviewDetail.errorComment'),
      ).toBeInTheDocument();
    });
  });
});

describe('QuestionReviewDetail — KI-Kennzeichnung (EU AI Act Art. 50, TF-747)', () => {
  it('kennzeichnet die Frage als KI-generierten Aufgabenentwurf', async () => {
    (ReviewService.getComments as jest.Mock).mockResolvedValue([]);
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(mockQuestion);

    render(<QuestionReviewDetail />);

    expect(await screen.findByTestId('ai-notice-taskDraft')).toBeInTheDocument();
  });

  describe('EXAMCRAFT-231 draft, check hints and confirmation', () => {
    const approved = { ...mockQuestion, review_status: ReviewStatus.APPROVED, version_id: 5 };

    beforeEach(() => {
      (ReviewService.approveQuestion as jest.Mock).mockReset();
      (ReviewService.createVersion as jest.Mock).mockReset();
      (ReviewService.getQuestionDetail as jest.Mock).mockReset();
      (ReviewService.checkQuestion as jest.Mock).mockResolvedValue({ hints: [] });
    });

    it('does not approve before the reviewer confirms', async () => {
      (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(mockQuestion);
      render(<QuestionReviewDetail />);
      fireEvent.click(await screen.findByText('components.questionCard.approveBtn'));
      await screen.findByRole('checkbox');
      const confirm = screen.getAllByText('components.questionCard.approveBtn').slice(-1)[0];
      expect(confirm.closest('button')).toBeDisabled();
      expect(ReviewService.approveQuestion).not.toHaveBeenCalled();
    });

    it('shows hints with the "no approval" header and the empty result without a seal', async () => {
      mockPermissions = ['review_questions'];
      (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(mockQuestion);
      (ReviewService.checkQuestion as jest.Mock).mockResolvedValue({ hints: [] });
      render(<QuestionReviewDetail />);
      expect(await screen.findByText('components.questionCheck.title')).toBeInTheDocument();
      expect(await screen.findByText('components.questionCheck.noFindings')).toBeInTheDocument();
    });

    it('renders a returned hint', async () => {
      mockPermissions = ['review_questions'];
      (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(mockQuestion);
      (ReviewService.checkQuestion as jest.Mock).mockResolvedValue({
        hints: [{ field: 'explanation', severity: 'warning', rule: 'x', reason: 'Punkte nicht lesbar' }],
      });
      render(<QuestionReviewDetail />);
      expect(await screen.findByText(/Punkte nicht lesbar/)).toBeInTheDocument();
    });

    it('saves a new version when the base version is still current', async () => {
      (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(approved);
      (ReviewService.createVersion as jest.Mock).mockResolvedValue({ ...approved, version_id: 6 });
      render(<QuestionReviewDetail />);
      fireEvent.change(await screen.findByDisplayValue('Was ist 1+1?'), {
        target: { value: 'Was ist 2+2?' },
      });
      fireEvent.click(screen.getByText('components.questionDraft.saveAsNewVersion'));
      await waitFor(() =>
        expect(ReviewService.createVersion).toHaveBeenCalledWith(
          42,
          expect.objectContaining({ question_text: 'Was ist 2+2?' }),
        ),
      );
    });

    it('refuses to save and keeps the draft when the question changed meanwhile', async () => {
      (ReviewService.getQuestionDetail as jest.Mock)
        .mockResolvedValueOnce(approved)
        .mockResolvedValueOnce({ ...approved, version_id: 6, question_text: 'Von anderen geändert' });
      render(<QuestionReviewDetail />);
      fireEvent.change(await screen.findByDisplayValue('Was ist 1+1?'), {
        target: { value: 'Mein Entwurf' },
      });
      fireEvent.click(screen.getByText('components.questionDraft.saveAsNewVersion'));
      expect(await screen.findByText('components.questionDraft.staleVersion')).toBeInTheDocument();
      expect(ReviewService.createVersion).not.toHaveBeenCalled();
      expect(screen.getByDisplayValue('Mein Entwurf')).toBeInTheDocument();
    });

    it('stale hit with the same version id but different stored content', async () => {
      const open = { ...mockQuestion, version_id: 5 };
      (ReviewService.getQuestionDetail as jest.Mock)
        .mockResolvedValueOnce(open)
        .mockResolvedValueOnce({ ...open, question_text: 'Von anderen geändert' });
      (ReviewService.editQuestion as jest.Mock).mockReset();
      render(<QuestionReviewDetail />);
      fireEvent.change(await screen.findByDisplayValue('Was ist 1+1?'), { target: { value: 'Mein Text' } });
      fireEvent.click(screen.getByText('components.questionDetail.save'));
      expect(await screen.findByText('components.questionDraft.staleVersion')).toBeInTheDocument();
      expect(ReviewService.editQuestion).not.toHaveBeenCalled();
    });

    it('locks approving and shows the notice while the draft is unsaved', async () => {
      (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(mockQuestion);
      render(<QuestionReviewDetail />);
      fireEvent.change(await screen.findByDisplayValue('Was ist 1+1?'), { target: { value: 'Geändert' } });
      expect(screen.getByText('components.questionDraft.unsavedBeforeApprove')).toBeInTheDocument();
      expect(screen.getByText('components.questionCard.approveBtn').closest('button')).toBeDisabled();
    });

    describe('navigation guard for an unsaved draft', () => {
      const shouldBlock = () =>
        mockUseBlocker.mock.calls[mockUseBlocker.mock.calls.length - 1][0] as (a: {
          currentLocation: { pathname: string };
          nextLocation: { pathname: string };
        }) => boolean;
      const leave = {
        currentLocation: { pathname: '/questions/review/42' },
        nextLocation: { pathname: '/dashboard' },
      };

      beforeEach(() => {
        mockBlocker.state = 'unblocked';
        mockBlocker.proceed.mockClear();
        mockBlocker.reset.mockClear();
      });

      it('does not block a clean draft', async () => {
        (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(mockQuestion);
        render(<QuestionReviewDetail />);
        await screen.findByDisplayValue('Was ist 1+1?');
        expect(shouldBlock()(leave)).toBe(false);
      });

      it('blocks leaving the page once the draft is dirty, but not a same-path change', async () => {
        (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(mockQuestion);
        render(<QuestionReviewDetail />);
        fireEvent.change(await screen.findByDisplayValue('Was ist 1+1?'), { target: { value: 'Geändert' } });
        expect(shouldBlock()(leave)).toBe(true);
        expect(
          shouldBlock()({ currentLocation: leave.currentLocation, nextLocation: leave.currentLocation }),
        ).toBe(false);
      });

      it.each([
        [true, 'proceed', 'reset'],
        [false, 'reset', 'proceed'],
      ] as const)('on a blocked navigation with confirm=%s calls %s', async (answer, called, notCalled) => {
        (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(mockQuestion);
        mockBlocker.state = 'blocked';
        const confirm = jest.spyOn(window, 'confirm').mockReturnValue(answer);
        render(<QuestionReviewDetail />);
        await screen.findByDisplayValue('Was ist 1+1?');
        expect(confirm).toHaveBeenCalledWith('components.questionEditor.unsavedConfirm');
        expect(mockBlocker[called]).toHaveBeenCalled();
        expect(mockBlocker[notCalled]).not.toHaveBeenCalled();
      });
    });

    it('runs the check again after a successful save', async () => {
      mockPermissions = ['review_questions'];
      const open = { ...mockQuestion, version_id: 5 };
      (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(open);
      (ReviewService.editQuestion as jest.Mock).mockResolvedValue(open);
      (ReviewService.checkQuestion as jest.Mock).mockClear();
      render(<QuestionReviewDetail />);
      await waitFor(() => expect(ReviewService.checkQuestion).toHaveBeenCalledTimes(1));
      fireEvent.click(await screen.findByText('components.questionDetail.save'));
      await waitFor(() => expect(ReviewService.checkQuestion).toHaveBeenCalledTimes(2));
    });
  });
});

describe('QuestionReviewDetail: savedSignal for the AI panel (EXAMCRAFT-232)', () => {
  const open = { ...mockQuestion, version_id: 5 };
  const approved = { ...mockQuestion, review_status: ReviewStatus.APPROVED, version_id: 5 };
  const signal = () => {
    const calls = mockGate.mock.calls;
    return (calls[calls.length - 1][0] as { savedSignal: number }).savedSignal;
  };

  beforeEach(() => {
    mockGate.mockClear();
    mockPermissions = [];
    (ReviewService.getComments as jest.Mock).mockResolvedValue([]);
    (ReviewService.getVersions as jest.Mock).mockResolvedValue([]);
    (ReviewService.checkQuestion as jest.Mock).mockResolvedValue({ hints: [] });
    (ReviewService.editQuestion as jest.Mock).mockReset();
    (ReviewService.createVersion as jest.Mock).mockReset();
    (ReviewService.getQuestionDetail as jest.Mock).mockReset();
  });

  it('starts at 0', async () => {
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(open);
    render(<QuestionReviewDetail />);
    await screen.findByDisplayValue('Was ist 1+1?');
    expect(signal()).toBe(0);
  });

  it('rises after a successful save', async () => {
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(open);
    (ReviewService.editQuestion as jest.Mock).mockResolvedValue(open);
    render(<QuestionReviewDetail />);
    fireEvent.click(await screen.findByText('components.questionDetail.save'));
    await waitFor(() => expect(signal()).toBe(1));
  });

  it('rises after a successful save as new version', async () => {
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(approved);
    (ReviewService.createVersion as jest.Mock).mockResolvedValue({ ...approved, version_id: 6 });
    render(<QuestionReviewDetail />);
    fireEvent.change(await screen.findByDisplayValue('Was ist 1+1?'), {
      target: { value: 'Was ist 2+2?' },
    });
    fireEvent.click(screen.getByText('components.questionDraft.saveAsNewVersion'));
    await waitFor(() => expect(signal()).toBe(1));
  });

  it('does not rise when the save fails', async () => {
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(open);
    (ReviewService.editQuestion as jest.Mock).mockRejectedValue(
      new AppError('review_edit_failed', 'Question could not be edited', 500),
    );
    render(<QuestionReviewDetail />);
    fireEvent.click(await screen.findByText('components.questionDetail.save'));
    await screen.findByText('Frage konnte nicht bearbeitet werden');
    expect(signal()).toBe(0);
  });

  it('does not rise when the base version is stale and nothing was saved', async () => {
    (ReviewService.getQuestionDetail as jest.Mock)
      .mockResolvedValueOnce(approved)
      .mockResolvedValueOnce({ ...approved, version_id: 6, question_text: 'Von anderen geändert' });
    render(<QuestionReviewDetail />);
    fireEvent.change(await screen.findByDisplayValue('Was ist 1+1?'), {
      target: { value: 'Mein Entwurf' },
    });
    fireEvent.click(screen.getByText('components.questionDraft.saveAsNewVersion'));
    await screen.findByText('components.questionDraft.staleVersion');
    expect(ReviewService.createVersion).not.toHaveBeenCalled();
    expect(signal()).toBe(0);
  });
});

describe('QuestionReviewDetail: editing replaces the list dialog', () => {
  beforeEach(() => {
    (ReviewService.getComments as jest.Mock).mockResolvedValue([]);
    (ReviewService.getVersions as jest.Mock).mockResolvedValue([]);
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue({
      ...mockQuestion,
      reviewed_by: 99, // not the current user
    });
    mockPermissions = [];
  });

  it('shows no edit form to a non-reviewer without edit_questions', async () => {
    mockImplicitEdit = false;
    render(<QuestionReviewDetail />);
    await screen.findByText('components.questionDetail.back');
    expect(screen.queryByDisplayValue('Was ist 1+1?')).not.toBeInTheDocument();
    expect(screen.queryByText('components.questionDetail.save')).not.toBeInTheDocument();
    expect(screen.queryByText('components.questionCard.approveBtn')).not.toBeInTheDocument();
    expect(screen.queryByText('components.questionCard.rejectBtn')).not.toBeInTheDocument();
  });

  it('offers save as new version on an approved question to edit_questions without being reviewer (EXAMCRAFT-269)', async () => {
    mockPermissions = ['edit_questions'];
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue({
      ...mockQuestion,
      review_status: ReviewStatus.APPROVED,
      reviewed_by: 99,
    });
    render(<QuestionReviewDetail />);
    expect(await screen.findByText('components.questionDraft.saveAsNewVersion')).toBeInTheDocument();
    expect(screen.queryByText('components.questionCard.approveBtn')).not.toBeInTheDocument();
  });

  it('hides save as new version on an approved question from the assigned reviewer without edit_questions (EXAMCRAFT-269)', async () => {
    mockImplicitEdit = false;
    mockPermissions = ['review_questions'];
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue({
      ...mockQuestion,
      review_status: ReviewStatus.APPROVED,
      reviewed_by: 1, // the current user
    });
    render(<QuestionReviewDetail />);
    await screen.findByText('components.questionDetail.back');
    expect(screen.queryByText('components.questionDraft.saveAsNewVersion')).not.toBeInTheDocument();
    expect(screen.queryByText('components.questionDetail.save')).not.toBeInTheDocument();
    expect(screen.getByText('components.questionCard.approveBtn')).toBeInTheDocument();
  });

  it('gives the assigned reviewer without edit_questions no editor or save, but approve and reject (EXAMCRAFT-269)', async () => {
    mockImplicitEdit = false;
    mockPermissions = ['review_questions'];
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue({
      ...mockQuestion,
      reviewed_by: 1, // the current user
    });
    render(<QuestionReviewDetail />);
    await screen.findByText('components.questionDetail.back');
    expect(screen.queryByDisplayValue('Was ist 1+1?')).not.toBeInTheDocument();
    expect(screen.queryByText('components.questionDetail.save')).not.toBeInTheDocument();
    expect(screen.getByText('components.questionCard.approveBtn')).toBeInTheDocument();
    expect(screen.getByText('components.questionCard.rejectBtn')).toBeInTheDocument();
  });

  it('lets a non-reviewer with edit_questions edit and save, but not approve or reject', async () => {
    mockPermissions = ['edit_questions'];
    (ReviewService.editQuestion as jest.Mock).mockResolvedValue({ ...mockQuestion, reviewed_by: 99 });
    render(<QuestionReviewDetail />);
    expect(await screen.findByDisplayValue('Was ist 1+1?')).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: /bloomLevel/ })).toBeInTheDocument();
    expect(screen.queryByText('components.questionCard.approveBtn')).not.toBeInTheDocument();
    expect(screen.queryByText('components.questionCard.rejectBtn')).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('components.questionDetail.save'));
    await waitFor(() => expect(ReviewService.editQuestion).toHaveBeenCalled());
  });
});

describe('QuestionReviewDetail: choice options, leaving with a draft, competency', () => {
  const choice = {
    ...mockQuestion,
    question_type: 'single_choice',
    options: ['Eins', 'Zwei'],
    correct_answer: 'Zwei',
  };

  beforeEach(() => {
    (ReviewService.getComments as jest.Mock).mockResolvedValue([]);
    (ReviewService.getVersions as jest.Mock).mockResolvedValue([]);
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(choice);
    (ReviewService.editQuestion as jest.Mock).mockClear();
    mockPermissions = [];
    mockLocation = { key: 'default' };
    mockNavigate.mockClear();
  });

  it('adds an option and saves it with the draft', async () => {
    (ReviewService.editQuestion as jest.Mock).mockResolvedValue({ ...choice, options: ['Eins', 'Zwei', 'Drei'] });
    render(<QuestionReviewDetail />);
    fireEvent.change(await screen.findByPlaceholderText('components.questionEditor.addOptionPlaceholder'), {
      target: { value: 'Drei' },
    });
    fireEvent.click(screen.getByText('components.questionEditor.addOption'));
    fireEvent.click(screen.getByText('components.questionDetail.save'));
    await waitFor(() =>
      expect(ReviewService.editQuestion).toHaveBeenCalledWith(
        42,
        expect.objectContaining({ options: ['Eins', 'Zwei', 'Drei'], correct_answer: 'Zwei' }),
      ),
    );
  });

  it('refuses to save with fewer than two options', async () => {
    render(<QuestionReviewDetail />);
    const removeButtons = await screen.findAllByRole('button', {
      name: 'components.questionEditor.removeOption',
    });
    fireEvent.click(removeButtons[0]);
    fireEvent.click(screen.getByText('components.questionDetail.save'));
    expect(await screen.findByText('components.questionEditor.validationMinOptions')).toBeInTheDocument();
    expect(ReviewService.editQuestion).not.toHaveBeenCalled();
  });

  it('refuses to save when no correct answer is left after removing it', async () => {
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue({
      ...choice,
      options: ['Eins', 'Zwei', 'Drei'],
    });
    render(<QuestionReviewDetail />);
    const removeButtons = await screen.findAllByRole('button', {
      name: 'components.questionEditor.removeOption',
    });
    fireEvent.click(removeButtons[1]); // 'Zwei', the correct answer
    fireEvent.click(screen.getByText('components.questionDetail.save'));
    expect(await screen.findByText('components.questionEditor.validationSelectAnswer')).toBeInTheDocument();
    expect(ReviewService.editQuestion).not.toHaveBeenCalled();
  });

  it('multiple choice: removing a marked option also drops it from the saved answer', async () => {
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue({
      ...choice,
      question_type: 'multiple_choice',
      options: ['Eins', 'Zwei', 'Drei'],
      correct_answer: '["Zwei","Drei"]',
    });
    (ReviewService.editQuestion as jest.Mock).mockResolvedValue(choice);
    render(<QuestionReviewDetail />);
    const removeButtons = await screen.findAllByRole('button', {
      name: 'components.questionEditor.removeOption',
    });
    fireEvent.click(removeButtons[1]); // remove 'Zwei'
    fireEvent.click(screen.getByText('components.questionDetail.save'));
    await waitFor(() =>
      expect(ReviewService.editQuestion).toHaveBeenCalledWith(
        42,
        expect.objectContaining({ options: ['Eins', 'Drei'], correct_answer: '["Drei"]' }),
      ),
    );
  });

  it('approved choice question: options stay editable for a new version', async () => {
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue({
      ...choice,
      review_status: ReviewStatus.APPROVED,
      version_id: 5,
    });
    (ReviewService.createVersion as jest.Mock).mockResolvedValue({ ...choice, version_id: 6 });
    render(<QuestionReviewDetail />);
    fireEvent.change(await screen.findByPlaceholderText('components.questionEditor.addOptionPlaceholder'), {
      target: { value: 'Drei' },
    });
    fireEvent.click(screen.getByText('components.questionEditor.addOption'));
    fireEvent.click(screen.getByText('components.questionDraft.saveAsNewVersion'));
    await waitFor(() =>
      expect(ReviewService.createVersion).toHaveBeenCalledWith(
        42,
        expect.objectContaining({ options: ['Eins', 'Zwei', 'Drei'] }),
      ),
    );
  });

  it('goes back without any prompt of its own (the blocker owns the confirm)', async () => {
    mockLocation = { key: 'k', state: { fromList: true } };
    const confirm = jest.spyOn(window, 'confirm');
    render(<QuestionReviewDetail />);
    fireEvent.change(await screen.findByDisplayValue('Was ist 1+1?'), { target: { value: 'Was ist 2+2?' } });
    fireEvent.click(screen.getByText('components.questionDetail.back'));
    expect(confirm).not.toHaveBeenCalled();
    expect(mockNavigate).toHaveBeenCalledWith(-1);
    confirm.mockRestore();
  });

  it('shows competency and LN level to editors as well', async () => {
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue({
      ...choice,
      competency: { code: 'HK1', title: 'Sortieren' },
      ln_level: 2,
    });
    render(<QuestionReviewDetail />);
    expect(await screen.findByText('HK1')).toBeInTheDocument();
  });
});

describe('QuestionReviewDetail: rendered text and expert mode (EXAMCRAFT-267)', () => {
  const open = { ...mockQuestion, version_id: 5 };
  const KEY = 'examcraft_review_expert_mode';

  beforeEach(() => {
    window.localStorage.removeItem(KEY);
    mockPermissions = [];
    mockGate.mockClear();
    (ReviewService.getComments as jest.Mock).mockResolvedValue([]);
    (ReviewService.getVersions as jest.Mock).mockResolvedValue([]);
    (ReviewService.checkQuestion as jest.Mock).mockResolvedValue({ hints: [] });
    (ReviewService.getQuestionDetail as jest.Mock).mockReset();
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(open);
  });

  const switchEl = () => screen.getByRole('checkbox', { name: 'components.questionDetail.expertMode' });

  it('renders the text by default, without an editor', async () => {
    render(<QuestionReviewDetail />);
    expect(await screen.findByText('Was ist 1+1?')).toBeInTheDocument();
    expect(screen.queryByDisplayValue('Was ist 1+1?')).not.toBeInTheDocument();
    expect(switchEl()).not.toBeChecked();
  });

  it('shows the raw Markdown editor in expert mode and remembers the choice', async () => {
    const { unmount } = render(<QuestionReviewDetail />);
    await screen.findByText('Was ist 1+1?');
    fireEvent.click(switchEl());
    expect(await screen.findByDisplayValue('Was ist 1+1?')).toBeInTheDocument();
    expect(window.localStorage.getItem(KEY)).toBe('true');
    unmount();

    render(<QuestionReviewDetail />);
    expect(await screen.findByDisplayValue('Was ist 1+1?')).toBeInTheDocument();
    expect(switchEl()).toBeChecked();
  });

  it('keeps the draft when switching modes and keeps the unsaved guard', async () => {
    window.localStorage.setItem(KEY, 'true');
    render(<QuestionReviewDetail />);
    const field = await screen.findByDisplayValue('Was ist 1+1?');
    fireEvent.change(field, { target: { value: 'Neuer Text' } });
    expect(mockUseBlocker).toHaveBeenLastCalledWith(expect.any(Function));

    fireEvent.click(switchEl());
    expect(await screen.findByText('Neuer Text')).toBeInTheDocument();
    expect(screen.queryByDisplayValue('Neuer Text')).not.toBeInTheDocument();

    fireEvent.click(switchEl());
    expect(await screen.findByDisplayValue('Neuer Text')).toBeInTheDocument();
    // Draft is still dirty: approving stays locked.
    expect(screen.getByText('components.questionCard.approveBtn').closest('button')).toBeDisabled();
  });

  it('hides the switch and the editor without edit_questions', async () => {
    mockImplicitEdit = false;
    window.localStorage.setItem(KEY, 'true');
    render(<QuestionReviewDetail />);
    expect(await screen.findByText('Was ist 1+1?')).toBeInTheDocument();
    expect(screen.queryByRole('checkbox', { name: 'components.questionDetail.expertMode' })).not.toBeInTheDocument();
    expect(screen.queryByDisplayValue('Was ist 1+1?')).not.toBeInTheDocument();
  });

  it('marks the block the AI assistant reports as its target', async () => {
    render(<QuestionReviewDetail />);
    await screen.findByText('Was ist 1+1?');
    expect(screen.getByTestId('review-block-explanation')).not.toHaveAttribute('data-ai-target');
    const onTargetChange = (mockGate.mock.calls.pop()?.[0] as { onTargetChange: (b: string) => void }).onTargetChange;
    act(() => onTargetChange('explanation'));
    expect(screen.getByTestId('review-block-explanation')).toHaveAttribute('data-ai-target', 'true');
    expect(screen.getByTestId('review-block-question_text')).not.toHaveAttribute('data-ai-target');
  });
});

describe('QuestionReviewDetail: Frageneigenschaften ohne Expertenmodus (EXAMCRAFT-273)', () => {
  const KEY = 'examcraft_review_expert_mode';
  const open = {
    ...mockQuestion,
    version_id: 5,
    bloom_level: 2,
    ln_level: 1,
    estimated_time_minutes: 10,
  };

  beforeEach(() => {
    window.localStorage.removeItem(KEY);
    mockPermissions = [];
    (ReviewService.getComments as jest.Mock).mockResolvedValue([]);
    (ReviewService.getVersions as jest.Mock).mockResolvedValue([]);
    (ReviewService.checkQuestion as jest.Mock).mockResolvedValue({ hints: [] });
    (ReviewService.editQuestion as jest.Mock).mockReset();
    (ReviewService.createVersion as jest.Mock).mockReset();
    (ReviewService.getQuestionDetail as jest.Mock).mockReset();
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(open);
  });

  it('shows all four property fields although the expert mode is off', async () => {
    render(<QuestionReviewDetail />);
    await screen.findByText('Was ist 1+1?');
    expect(screen.queryByDisplayValue('Was ist 1+1?')).not.toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: /difficulty/ })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: /bloomLevel/ })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: /lnLevelLabel/ })).toBeInTheDocument();
    expect(screen.getByRole('spinbutton', { name: /estimatedTime/ })).toHaveValue(10);
  });

  it('hides the property fields without edit_questions', async () => {
    mockImplicitEdit = false;
    render(<QuestionReviewDetail />);
    await screen.findByText('Was ist 1+1?');
    expect(screen.queryByRole('combobox', { name: /bloomLevel/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('combobox', { name: /lnLevelLabel/ })).not.toBeInTheDocument();
  });

  it('saves a changed LN level and estimated time without the expert mode', async () => {
    (ReviewService.editQuestion as jest.Mock).mockResolvedValue({ ...open, ln_level: 3 });
    render(<QuestionReviewDetail />);
    await screen.findByText('Was ist 1+1?');

    fireEvent.mouseDown(screen.getByRole('combobox', { name: /lnLevelLabel/ }));
    fireEvent.click(await screen.findByRole('option', { name: /3/ }));
    fireEvent.change(screen.getByRole('spinbutton', { name: /estimatedTime/ }), {
      target: { value: '25' },
    });
    fireEvent.click(screen.getByText('components.questionDetail.save'));

    await waitFor(() => expect(ReviewService.editQuestion).toHaveBeenCalled());
    expect(ReviewService.editQuestion).toHaveBeenCalledWith(
      42,
      expect.objectContaining({ ln_level: 3, estimated_time_minutes: 25, bloom_level: 2 }),
    );
  });

  it('does not mark untouched properties as a dirty draft', async () => {
    (ReviewService.editQuestion as jest.Mock).mockResolvedValue(open);
    render(<QuestionReviewDetail />);
    await screen.findByText('Was ist 1+1?');
    // Unveränderte Eigenschaften zählen nicht als Entwurf (kein Dirty-Zustand).
    expect(screen.getByText('components.questionCard.approveBtn').closest('button')).not.toBeDisabled();
  });

  it('offers "save as new version" for approved questions and sends ln_level', async () => {
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue({
      ...open,
      review_status: ReviewStatus.APPROVED,
    });
    (ReviewService.createVersion as jest.Mock).mockResolvedValue(open);
    render(<QuestionReviewDetail />);
    await screen.findByText('Was ist 1+1?');

    fireEvent.mouseDown(screen.getByRole('combobox', { name: /lnLevelLabel/ }));
    fireEvent.click(await screen.findByRole('option', { name: /4/ }));
    fireEvent.click(screen.getByText('components.questionDraft.saveAsNewVersion'));

    await waitFor(() => expect(ReviewService.createVersion).toHaveBeenCalled());
    expect(ReviewService.createVersion).toHaveBeenCalledWith(
      42,
      expect.objectContaining({ ln_level: 4 }),
    );
  });
});
