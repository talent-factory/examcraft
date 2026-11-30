import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import ExamBuilderView from '../ExamBuilderView';
import { ComposerService } from '../../../services/ComposerService';
import { ExamStatus } from '../../../types/composer';
import type { ExamDetail, RegradeJob } from '../../../types/composer';

const mockHasPermission = jest.fn();
jest.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({ hasPermission: mockHasPermission }),
}));
jest.mock('../../../services/ComposerService', () => ({
  ComposerService: {
    getExam: jest.fn(),
    getVersionDiff: jest.fn(),
    repinAndRegrade: jest.fn(),
    getRegradeJob: jest.fn(),
    listRegradeJobs: jest.fn(),
    retryRegradeJob: jest.fn(),
    adoptVersion: jest.fn(),
  },
}));
jest.mock('../ExamMetadataBar', () => ({ __esModule: true, default: () => <div /> }));
jest.mock('../QuestionPoolPanel', () => ({ __esModule: true, default: () => <div /> }));
jest.mock('../ExportDialog', () => ({ __esModule: true, default: () => null }));
jest.mock('../QuestionPreviewModal', () => ({ __esModule: true, default: () => null }));

const exam = {
  id: 5,
  title: 'Prüfung',
  status: ExamStatus.FINALIZED,
  has_submissions: true,
  default_document_ids: null,
  questions: [
    {
      id: 999,
      question_id: 42,
      position: 1,
      points: 2,
      section: null,
      question_text: 'Frage',
      question_type: 'single_choice',
      difficulty: 'easy',
      topic: 'T',
      bloom_level: null,
      review_status: 'approved',
      options: null,
      correct_answer: null,
      explanation: null,
      version_number: 2,
      newer_version: null,
    },
  ],
} as unknown as ExamDetail;

const job = (over: Partial<RegradeJob>): RegradeJob => ({
  id: 77,
  exam_question_id: 999,
  status: 'failed',
  regraded_count: 0,
  answers_failed: 0,
  error_codes: [],
  moodle_feedback_stale: false,
  retryable: true,
  ...over,
});

const renderBuilder = () =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ExamBuilderView examId={5} onBack={jest.fn()} />
    </QueryClientProvider>,
  );

describe('ExamBuilderView — EXAMCRAFT-265 job state after reload and retry', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockHasPermission.mockReturnValue(true);
    (ComposerService.getExam as jest.Mock).mockResolvedValue(exam);
  });

  it('shows a failed job from the backend and retries it', async () => {
    (ComposerService.listRegradeJobs as jest.Mock).mockResolvedValue([job({})]);
    (ComposerService.retryRegradeJob as jest.Mock).mockResolvedValue(job({ id: 78, status: 'queued', retryable: false }));
    (ComposerService.getRegradeJob as jest.Mock).mockResolvedValue(
      job({ id: 78, status: 'succeeded', regraded_count: 2, retryable: false }),
    );
    renderBuilder();

    expect(await screen.findByText(/Neubewertung fehlgeschlagen/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Wiederholen' }));

    await waitFor(() => expect(ComposerService.retryRegradeJob).toHaveBeenCalledWith(5, 77));
    expect(await screen.findByText(/2 Bewertungen wurden neu berechnet/)).toBeInTheDocument();
  });

  it('shows the partial result with the number of ungraded answers', async () => {
    (ComposerService.listRegradeJobs as jest.Mock).mockResolvedValue([
      job({ status: 'partial', regraded_count: 3, answers_failed: 2 }),
    ]);
    renderBuilder();
    expect(await screen.findByText(/2 Antworten nicht bewertet/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Wiederholen' })).toBeInTheDocument();
  });

  it('shows a running job without a retry button', async () => {
    (ComposerService.listRegradeJobs as jest.Mock).mockResolvedValue([
      job({ status: 'running', retryable: false }),
    ]);
    renderBuilder();
    expect(await screen.findByText(/Neubewertung läuft/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Wiederholen' })).not.toBeInTheDocument();
  });

  it('shows a finished job and offers no retry', async () => {
    (ComposerService.listRegradeJobs as jest.Mock).mockResolvedValue([
      job({ status: 'succeeded', regraded_count: 4, retryable: false }),
    ]);
    renderBuilder();
    expect(await screen.findByText(/Neubewertung abgeschlossen \(4 Bewertungen\)/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Wiederholen' })).not.toBeInTheDocument();
  });

  it('keeps the Moodle-stale warning after a reload', async () => {
    (ComposerService.listRegradeJobs as jest.Mock).mockResolvedValue([
      job({ status: 'succeeded', regraded_count: 1, retryable: false, moodle_feedback_stale: true }),
    ]);
    renderBuilder();
    expect(await screen.findByText(/Moodle-Punkte veraltet/)).toBeInTheDocument();
  });

  it('hides the job state and does not load jobs for a non-grader', async () => {
    mockHasPermission.mockReturnValue(false);
    (ComposerService.listRegradeJobs as jest.Mock).mockResolvedValue([job({})]);
    renderBuilder();
    await screen.findByText('Frage');
    expect(ComposerService.listRegradeJobs).not.toHaveBeenCalled();
    expect(screen.queryByTestId('regrade-job-status')).not.toBeInTheDocument();
  });

  it('shows the error banner when the retry is refused', async () => {
    (ComposerService.listRegradeJobs as jest.Mock).mockResolvedValue([job({})]);
    (ComposerService.retryRegradeJob as jest.Mock).mockRejectedValue({
      response: { status: 409, data: { error_code: 'exams_regrade_retry_not_possible' } },
    });
    renderBuilder();
    fireEvent.click(await screen.findByRole('button', { name: 'Wiederholen' }));
    await waitFor(() => expect(ComposerService.retryRegradeJob).toHaveBeenCalled());
    expect(await screen.findByText(/kann nicht wiederholt werden/)).toBeInTheDocument();
  });
});

describe('ExamBuilderView — EXAMCRAFT-265 list failure', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockHasPermission.mockReturnValue(true);
    (ComposerService.getExam as jest.Mock).mockResolvedValue(exam);
  });

  it('tells the user when the job state cannot be loaded', async () => {
    (ComposerService.listRegradeJobs as jest.Mock).mockRejectedValue(new Error('down'));
    renderBuilder();
    expect(await screen.findByText(/Stand der Neubewertung konnte nicht geladen werden/)).toBeInTheDocument();
  });
});
