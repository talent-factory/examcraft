/**
 * EXAMCRAFT-264: navigation guard for an unsaved draft, against a real data
 * router (no mocked useBlocker). Leaving the detail view by any in-app
 * navigation must ask first, with the existing unsavedConfirm text.
 */

import React from 'react';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import '@testing-library/jest-dom';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import QuestionReviewDetail from '../QuestionReviewDetail';
import { ReviewService } from '../../services/ReviewService';
import { ReviewStatus } from '../../types/review';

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

// edit_questions makes the metadata bar editable, which needs a QueryClient; not under test here.
jest.mock('../QuestionMetadataBar', () => ({ __esModule: true, default: () => null }));

jest.mock('../review/AiEditPanelGate', () => ({
  __esModule: true,
  default: () => null,
}));

jest.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({ user: { id: 1 }, hasPermission: (p: string) => p === 'edit_questions' }),
}));

jest.mock('react-i18next', () => {
  // `t` must stay referentially stable, see QuestionReviewDetail.test.tsx.
  const t = (key: string) => key;
  const value = { t, i18n: { language: 'de' } };
  return { useTranslation: () => value };
});

const question = {
  id: 42,
  question_type: 'multiple_choice',
  question_text: 'Was ist 1+1?',
  correct_answer: '2',
  explanation: 'Grundrechenart',
  difficulty: 'medium',
  review_status: ReviewStatus.IN_REVIEW,
  reviewed_by: 1,
  tags: [],
};

const CONFIRM_TEXT = 'components.questionEditor.unsavedConfirm';

const setup = () => {
  const router = createMemoryRouter(
    [
      { path: '/questions/review/:id', element: <QuestionReviewDetail /> },
      { path: '/dashboard', element: <div>dashboard</div> },
    ],
    { initialEntries: ['/questions/review/42'] },
  );
  render(<RouterProvider router={router} />);
  return router;
};

const dirtyTheDraft = async () =>
  fireEvent.change(await screen.findByDisplayValue('Was ist 1+1?'), {
    target: { value: 'Geändert' },
  });

describe('QuestionReviewDetail navigation guard (real router)', () => {
  let confirm: jest.SpyInstance;

  beforeEach(() => {
    window.localStorage.setItem('examcraft_review_expert_mode', 'true');
    (ReviewService.getQuestionDetail as jest.Mock).mockResolvedValue(question);
    (ReviewService.getComments as jest.Mock).mockResolvedValue([]);
    (ReviewService.getVersions as jest.Mock).mockResolvedValue([]);
    confirm = jest.spyOn(window, 'confirm').mockReturnValue(false);
  });

  afterEach(() => confirm.mockRestore());

  it('navigates without asking while the draft is clean', async () => {
    const router = setup();
    await screen.findByDisplayValue('Was ist 1+1?');

    await act(async () => {
      await router.navigate('/dashboard');
    });

    expect(confirm).not.toHaveBeenCalled();
    expect(router.state.location.pathname).toBe('/dashboard');
  });

  it('stays on the page when the user declines', async () => {
    const router = setup();
    await dirtyTheDraft();

    await act(async () => {
      await router.navigate('/dashboard');
    });

    await waitFor(() => expect(confirm).toHaveBeenCalledWith(CONFIRM_TEXT));
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(router.state.location.pathname).toBe('/questions/review/42');
  });

  it('leaves the page when the user confirms', async () => {
    confirm.mockReturnValue(true);
    const router = setup();
    await dirtyTheDraft();

    await act(async () => {
      await router.navigate('/dashboard');
    });

    await waitFor(() => expect(router.state.location.pathname).toBe('/dashboard'));
    expect(confirm).toHaveBeenCalledTimes(1);
  });

  it('does not ask for a same-path change such as a query update', async () => {
    const router = setup();
    await dirtyTheDraft();

    await act(async () => {
      await router.navigate('/questions/review/42?tab=2');
    });

    expect(confirm).not.toHaveBeenCalled();
    expect(router.state.location.search).toBe('?tab=2');
  });

  describe('in-app back button', () => {
    const setupFromList = () => {
      const router = createMemoryRouter(
        [
          { path: '/questions/review/:id', element: <QuestionReviewDetail /> },
          { path: '/dashboard', element: <div>dashboard</div> },
        ],
        {
          initialEntries: [
            '/dashboard',
            { pathname: '/questions/review/42', state: { fromList: true } },
          ],
          initialIndex: 1,
        },
      );
      render(<RouterProvider router={router} />);
      return router;
    };

    it('asks exactly once and stays when declined', async () => {
      const router = setupFromList();
      await dirtyTheDraft();

      fireEvent.click(screen.getByText('components.questionDetail.back'));

      await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1));
      expect(router.state.location.pathname).toBe('/questions/review/42');
    });

    it('asks exactly once and goes back when confirmed', async () => {
      confirm.mockReturnValue(true);
      const router = setupFromList();
      await dirtyTheDraft();

      fireEvent.click(screen.getByText('components.questionDetail.back'));

      await waitFor(() => expect(router.state.location.pathname).toBe('/dashboard'));
      expect(confirm).toHaveBeenCalledTimes(1);
    });
  });
});
