/**
 * QuestionVersionPanel tests (EXAMCRAFT-190): version list, derived terms,
 * permission-dependent actions, reason dialogs and error messages.
 */

import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import QuestionVersionPanel from '../QuestionVersionPanel';
import { ReviewService } from '../../services/ReviewService';
import { AppError } from '../../errors';
import { QuestionReview, QuestionVersion, ReviewStatus } from '../../types/review';

jest.mock('../../services/ReviewService', () => ({
  ReviewService: {
    getVersions: jest.fn(),
    createVersion: jest.fn(),
    editQuestion: jest.fn(),
    startReview: jest.fn(),
    approveQuestion: jest.fn(),
    rejectQuestion: jest.fn(),
    withdrawVersion: jest.fn(),
    restoreVersion: jest.fn(),
  },
}));

let mockPermissions: string[] = ['edit_questions', 'review_questions'];
jest.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 1 },
    hasPermission: (p: string) => mockPermissions.includes(p),
  }),
}));

jest.mock('react-i18next', () => {
  const de = require('../../locales/de/translation.json');
  const t = (key: string) =>
    key.startsWith('errors.') ? (de.errors[key.slice('errors.'.length)] ?? key) : key;
  return { useTranslation: () => ({ t, i18n: { language: 'de' } }) };
});

jest.mock('../MarkdownRenderer', () => ({
  __esModule: true,
  default: ({ content }: { content: string }) => <div>{content}</div>,
}));

const version = (over: Partial<QuestionVersion>): QuestionVersion => ({
  id: 1,
  question_id: 42,
  version_number: 1,
  reference: '#42 v1',
  review_status: 'approved',
  is_current_approved: false,
  is_superseded: false,
  is_open: false,
  question_text: 'Was ist 1+1 im Dezimalsystem?',
  question_type: 'multiple_choice',
  difficulty: 'medium',
  created_at: '2026-11-20T10:00:00Z',
  ...over,
});

const question = {
  id: 42,
  review_status: ReviewStatus.APPROVED,
  version_id: 2,
  current_approved_version_id: 2,
} as QuestionReview;

const setup = (versions: QuestionVersion[], q: QuestionReview = question) => {
  (ReviewService.getVersions as jest.Mock).mockResolvedValue(versions);
  const onQuestionChanged = jest.fn();
  const onSuccess = jest.fn();
  const onError = jest.fn();
  render(
    <QuestionVersionPanel
      question={q}
      onQuestionChanged={onQuestionChanged}
      onSuccess={onSuccess}
      onError={onError}
    />,
  );
  return { onQuestionChanged, onSuccess, onError };
};

describe('QuestionVersionPanel', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockPermissions = ['edit_questions', 'review_questions'];
  });

  it('shows reference, derived terms and the restored-from marker', async () => {
    setup([
      version({ id: 3, version_number: 3, reference: '#42 v3', review_status: 'pending', is_open: true, restored_from_version: 1 }),
      version({ id: 2, version_number: 2, reference: '#42 v2', is_current_approved: true }),
      version({ id: 1, reference: '#42 v1', is_superseded: true }),
    ]);

    expect(await screen.findByText('#42 v3')).toBeInTheDocument();
    expect(screen.getByText('components.questionVersions.status.pending')).toBeInTheDocument();
    expect(screen.getByText('components.questionVersions.superseded')).toBeInTheDocument();
    expect(screen.getByText('components.questionVersions.current')).toBeInTheDocument();
    expect(screen.getByText('components.questionVersions.restoredFrom')).toBeInTheDocument();
  });

  it('requests rejected and withdrawn versions only when the switch is on', async () => {
    setup([version({})]);
    await screen.findByText('#42 v1');
    expect(ReviewService.getVersions).toHaveBeenLastCalledWith(42, false);

    fireEvent.click(screen.getByRole('checkbox'));
    await waitFor(() => expect(ReviewService.getVersions).toHaveBeenLastCalledWith(42, true));
  });

  it('offers withdraw only for approved versions and requires a reason', async () => {
    (ReviewService.withdrawVersion as jest.Mock).mockResolvedValue({ ...question, review_status: 'withdrawn' });
    const { onQuestionChanged, onSuccess } = setup([version({ id: 2, is_current_approved: true })]);

    fireEvent.click(await screen.findByText('components.questionVersions.withdraw'));
    const confirm = screen.getByText('components.questionVersions.confirm');
    expect(confirm.closest('button')).toBeDisabled();

    fireEvent.change(screen.getByLabelText(/components.questionVersions.reasonLabel/), {
      target: { value: 'Fachlich überholt' },
    });
    fireEvent.click(confirm);

    await waitFor(() =>
      expect(ReviewService.withdrawVersion).toHaveBeenCalledWith(42, 2, 'Fachlich überholt'),
    );
    await waitFor(() => expect(onQuestionChanged).toHaveBeenCalled());
    expect(onSuccess).toHaveBeenCalledWith('components.questionVersions.withdrawn');
  });

  it('rejects the open version with a mandatory reason', async () => {
    (ReviewService.rejectQuestion as jest.Mock).mockResolvedValue(question);
    setup(
      [version({ id: 3, review_status: 'in_review', is_open: true })],
      { ...question, review_status: ReviewStatus.IN_REVIEW },
    );

    fireEvent.click(await screen.findByText('components.questionVersions.reject'));
    fireEvent.change(screen.getByLabelText(/components.questionVersions.reasonLabel/), {
      target: { value: 'Unklar formuliert' },
    });
    fireEvent.click(screen.getByText('components.questionVersions.confirm'));

    await waitFor(() =>
      expect(ReviewService.rejectQuestion).toHaveBeenCalledWith(42, { reason: 'Unklar formuliert' }),
    );
  });

  it('disables new version and restore while a version is open', async () => {
    setup([
      version({ id: 3, review_status: 'pending', is_open: true }),
      version({ id: 2, is_current_approved: true }),
    ]);
    await screen.findAllByText('#42 v1');

    expect(screen.getByText('components.questionVersions.newVersion').closest('button')).toBeDisabled();
    screen
      .getAllByText('components.questionVersions.restore')
      .forEach(el => expect(el.closest('button')).toBeDisabled());
  });

  it('hides actions the user has no permission for', async () => {
    mockPermissions = [];
    setup([version({ id: 3, review_status: 'pending', is_open: true })]);
    await screen.findByText('#42 v1');

    expect(screen.queryByText('components.questionVersions.approve')).not.toBeInTheDocument();
    expect(screen.queryByText('components.questionVersions.edit')).not.toBeInTheDocument();
    expect(screen.queryByText('components.questionVersions.newVersion')).not.toBeInTheDocument();
  });

  it('shows the translated 409 message when a version is already open', async () => {
    (ReviewService.createVersion as jest.Mock).mockRejectedValue(
      new AppError('review_open_version_exists', 'conflict', 409),
    );
    const { onError } = setup([version({ id: 2, is_current_approved: true })]);

    await screen.findByText('#42 v1');
    fireEvent.click(screen.getByText('components.questionVersions.newVersion'));
    fireEvent.click(await screen.findByText('components.questionVersions.create'));

    await waitFor(() =>
      expect(onError).toHaveBeenCalledWith('Es existiert bereits eine offene Version dieser Frage'),
    );
  });

  it('shows the translated four-eyes message on approve', async () => {
    (ReviewService.approveQuestion as jest.Mock).mockRejectedValue(
      new AppError('review_four_eyes_principle', 'four eyes', 403),
    );
    const { onError } = setup(
      [version({ id: 3, review_status: 'in_review', is_open: true })],
      { ...question, review_status: ReviewStatus.IN_REVIEW },
    );

    fireEvent.click(await screen.findByText('components.questionVersions.approve'));

    await waitFor(() =>
      expect(onError).toHaveBeenCalledWith('Vier-Augen-Prinzip: Ersteller kann eigene Frage nicht genehmigen'),
    );
  });

  it('shows the withdrawn notice with the exam usage', async () => {
    setup([version({ id: 2, review_status: 'withdrawn' })], {
      ...question,
      review_status: ReviewStatus.WITHDRAWN,
      current_approved_version_id: null,
      usage_count: 3,
    });

    expect(await screen.findByText(/components.questionVersions.withdrawnNotice/)).toBeInTheDocument();
  });

  it('restores a version as a new one', async () => {
    (ReviewService.restoreVersion as jest.Mock).mockResolvedValue(question);
    const { onSuccess } = setup([version({ id: 1, review_status: 'rejected', status_reason: 'Falsch' })]);

    fireEvent.click(await screen.findByText('components.questionVersions.restore'));

    await waitFor(() => expect(ReviewService.restoreVersion).toHaveBeenCalledWith(42, 1));
    await waitFor(() =>
      expect(onSuccess).toHaveBeenCalledWith('components.questionVersions.restored'),
    );
  });
  it('sends only changed fields when editing and reloads the list afterwards', async () => {
    (ReviewService.editQuestion as jest.Mock).mockResolvedValue(question);
    setup(
      [version({ id: 3, review_status: 'pending', is_open: true, explanation: null, correct_answer: null })],
      { ...question, review_status: ReviewStatus.PENDING },
    );

    fireEvent.click(await screen.findByText('components.questionVersions.edit'));
    fireEvent.change(screen.getByLabelText('components.questionDetail.questionText'), {
      target: { value: 'Was ist 2+2 im Dezimalsystem?' },
    });
    fireEvent.click(screen.getByText('components.questionVersions.save'));

    await waitFor(() =>
      expect(ReviewService.editQuestion).toHaveBeenCalledWith(42, {
        question_text: 'Was ist 2+2 im Dezimalsystem?',
      }),
    );
    // initial load + reload after the successful action
    await waitFor(() => expect(ReviewService.getVersions).toHaveBeenCalledTimes(2));
  });

  it('shows an error with retry instead of an empty list when loading fails', async () => {
    (ReviewService.getVersions as jest.Mock).mockRejectedValue(
      new AppError('review_fetch_versions_failed', 'failed', 500),
    );
    const onError = jest.fn();
    render(
      <QuestionVersionPanel
        question={question}
        onQuestionChanged={jest.fn()}
        onSuccess={jest.fn()}
        onError={onError}
      />,
    );

    await waitFor(() => expect(onError).toHaveBeenCalledWith('Versionen konnten nicht geladen werden'));
    expect(screen.queryByText('components.questionVersions.empty')).not.toBeInTheDocument();
    expect(screen.getByText('components.questionVersions.retry')).toBeInTheDocument();
  });

  it('limits the reason to 500 characters and clears it after cancel', async () => {
    setup([version({ id: 2, is_current_approved: true })]);

    fireEvent.click(await screen.findByText('components.questionVersions.withdraw'));
    const field = screen.getByLabelText(/components.questionVersions.reasonLabel/);
    expect(field).toHaveAttribute('maxlength', '500');
    fireEvent.change(field, { target: { value: 'alter Grund' } });
    fireEvent.click(screen.getByText('components.questionVersions.cancel'));

    fireEvent.click(screen.getByText('components.questionVersions.withdraw'));
    expect(screen.getByLabelText(/components.questionVersions.reasonLabel/)).toHaveValue('');
  });

  it('sends the full draft for a new version, without turning null fields into empty strings', async () => {
    (ReviewService.createVersion as jest.Mock).mockResolvedValue(question);
    setup([version({ id: 2, is_current_approved: true, explanation: null, correct_answer: 'Zwei' })]);

    await screen.findByText('#42 v1');
    fireEvent.click(screen.getByText('components.questionVersions.newVersion'));
    fireEvent.click(await screen.findByText('components.questionVersions.create'));

    await waitFor(() =>
      expect(ReviewService.createVersion).toHaveBeenCalledWith(42, {
        question_text: 'Was ist 1+1 im Dezimalsystem?',
        correct_answer: 'Zwei',
        difficulty: 'medium',
      }),
    );
  });

  it('does not call the backend when an edit changed nothing', async () => {
    setup(
      [version({ id: 3, review_status: 'pending', is_open: true })],
      { ...question, review_status: ReviewStatus.PENDING },
    );

    fireEvent.click(await screen.findByText('components.questionVersions.edit'));
    fireEvent.click(screen.getByText('components.questionVersions.save'));

    await waitFor(() =>
      expect(screen.queryByText('components.questionVersions.editDialogTitle')).not.toBeInTheDocument(),
    );
    expect(ReviewService.editQuestion).not.toHaveBeenCalled();
  });

  it('keeps the dialog open and does not report success when the action fails', async () => {
    (ReviewService.createVersion as jest.Mock).mockRejectedValue(
      new AppError('review_open_version_exists', 'conflict', 409),
    );
    const { onSuccess, onQuestionChanged } = setup([version({ id: 2, is_current_approved: true })]);

    await screen.findByText('#42 v1');
    fireEvent.click(screen.getByText('components.questionVersions.newVersion'));
    fireEvent.click(await screen.findByText('components.questionVersions.create'));

    await waitFor(() => expect(ReviewService.createVersion).toHaveBeenCalled());
    expect(screen.getByText('components.questionVersions.newDialogTitle')).toBeInTheDocument();
    expect(onSuccess).not.toHaveBeenCalled();
    expect(onQuestionChanged).not.toHaveBeenCalled();
    expect(ReviewService.getVersions).toHaveBeenCalledTimes(1);
  });
});
