import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import ExamBuilderView from '../ExamBuilderView';
import { ComposerService } from '../../../services/ComposerService';
import { ExamStatus } from '../../../types/composer';
import type { ExamDetail } from '../../../types/composer';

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
      version_number: 1,
      newer_version: { id: 7, version_number: 2 },
    },
  ],
} as unknown as ExamDetail;

const diff = {
  pinned_version_id: 6,
  pinned_version_number: 1,
  current_version_id: 7,
  current_version_number: 2,
  fields: [
    { field: 'correct_answer', pinned: 'alt', current: 'neu', changed: true },
    { field: 'topic', pinned: 'T', current: 'T', changed: false },
  ],
};

const job = {
  id: 77,
  exam_question_id: 999,
  status: 'queued',
  regraded_count: 0,
  answers_failed: 0,
  error_codes: [],
  moodle_feedback_stale: false,
  retryable: false,
};

const renderBuilder = () =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ExamBuilderView examId={5} onBack={jest.fn()} />
    </QueryClientProvider>,
  );

describe('ExamBuilderView — EXAMCRAFT-212 re-pin and re-grade', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockHasPermission.mockReturnValue(true);
    (ComposerService.getExam as jest.Mock).mockResolvedValue(exam);
    (ComposerService.getVersionDiff as jest.Mock).mockResolvedValue(diff);
    (ComposerService.listRegradeJobs as jest.Mock).mockResolvedValue([]);
  });

  it('requires a reason, names the consequences and re-pins', async () => {
    (ComposerService.repinAndRegrade as jest.Mock).mockResolvedValue({
      exam,
      regrade_job: { ...job, status: 'queued' },
    });
    (ComposerService.getRegradeJob as jest.Mock).mockResolvedValue({
      ...job,
      status: 'succeeded',
      regraded_count: 3,
      moodle_feedback_stale: true,
    });
    renderBuilder();

    fireEvent.click(await screen.findByText('Auf v2 umhängen und neu bewerten'));
    expect(await screen.findByText(/Manuell überschriebene Bewertungen bleiben unverändert/)).toBeInTheDocument();
    expect(await screen.findByText(/Musterlösung/)).toBeInTheDocument();
    expect(screen.queryByText(/^Thema$/)).not.toBeInTheDocument();

    const confirm = screen.getByRole('button', { name: 'Umhängen und neu bewerten' });
    expect(confirm).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Grund/), { target: { value: 'Musterlösung war falsch' } });
    expect(confirm).toBeEnabled();
    fireEvent.click(confirm);

    await waitFor(() =>
      expect(ComposerService.repinAndRegrade).toHaveBeenCalledWith(5, 999, 7, 'Musterlösung war falsch'),
    );
    expect(await screen.findByText(/Moodle-Punkte veraltet/)).toBeInTheDocument();
    expect(screen.getByText(/3 Bewertungen wurden neu berechnet/)).toBeInTheDocument();
  });

  it('names answers the AI could not grade and keeps their previous grade', async () => {
    (ComposerService.repinAndRegrade as jest.Mock).mockResolvedValue({ exam, regrade_job: job });
    (ComposerService.getRegradeJob as jest.Mock).mockResolvedValue({
      ...job,
      status: 'partial',
      regraded_count: 2,
      answers_failed: 1,
    });
    renderBuilder();
    fireEvent.click(await screen.findByText('Auf v2 umhängen und neu bewerten'));
    await screen.findByText(/Musterlösung/);
    fireEvent.change(screen.getByLabelText(/Grund/), { target: { value: 'x' } });
    fireEvent.click(screen.getByRole('button', { name: 'Umhängen und neu bewerten' }));

    expect(await screen.findByText(/1 Antwort konnte nicht bewertet werden/)).toBeInTheDocument();
    expect(screen.getByText(/2 Bewertungen wurden neu berechnet/)).toBeInTheDocument();
  });

  it('reports a failed re-grade as an error while the pin stays moved', async () => {
    (ComposerService.repinAndRegrade as jest.Mock).mockResolvedValue({ exam, regrade_job: job });
    (ComposerService.getRegradeJob as jest.Mock).mockResolvedValue({ ...job, status: 'failed' });
    renderBuilder();
    fireEvent.click(await screen.findByText('Auf v2 umhängen und neu bewerten'));
    await screen.findByText(/Musterlösung/);
    fireEvent.change(screen.getByLabelText(/Grund/), { target: { value: 'x' } });
    fireEvent.click(screen.getByRole('button', { name: 'Umhängen und neu bewerten' }));

    expect(await screen.findByText(/Neubewertung ist aber fehlgeschlagen/)).toBeInTheDocument();
  });

  it('hides the action without both rights', async () => {
    mockHasPermission.mockImplementation((p: string) => p === 'create_exams');
    renderBuilder();
    await screen.findByText('Frage');
    expect(screen.queryByText('Auf v2 umhängen und neu bewerten')).not.toBeInTheDocument();
  });

  it('hides the action for exams without submissions', async () => {
    (ComposerService.getExam as jest.Mock).mockResolvedValue({ ...exam, has_submissions: false });
    renderBuilder();
    await screen.findByText('Frage');
    expect(screen.queryByText('Auf v2 umhängen und neu bewerten')).not.toBeInTheDocument();
  });

  it('keeps the dialog open with the reason when the re-pin fails', async () => {
    (ComposerService.repinAndRegrade as jest.Mock).mockRejectedValue({
      response: { status: 500, data: { error_code: 'exams_db_error' } },
    });
    renderBuilder();
    fireEvent.click(await screen.findByText('Auf v2 umhängen und neu bewerten'));
    await screen.findByText(/Musterlösung/);
    fireEvent.change(screen.getByLabelText(/Grund/), { target: { value: 'Grund bleibt' } });
    fireEvent.click(screen.getByRole('button', { name: 'Umhängen und neu bewerten' }));

    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(screen.getByLabelText(/Grund/)).toHaveValue('Grund bleibt');
    expect(screen.queryByText(/Moodle-Punkte veraltet/)).not.toBeInTheDocument();
  });

  it('shows a loading hint while the comparison loads', async () => {
    (ComposerService.getVersionDiff as jest.Mock).mockReturnValue(new Promise(() => {}));
    renderBuilder();
    fireEvent.click(await screen.findByText('Auf v2 umhängen und neu bewerten'));
    expect(await screen.findByText('Lade Vergleich…')).toBeInTheDocument();
  });

  it('blocks confirmation and shows an error when the comparison cannot be loaded', async () => {
    (ComposerService.getVersionDiff as jest.Mock).mockRejectedValue(new Error('down'));
    renderBuilder();
    fireEvent.click(await screen.findByText('Auf v2 umhängen und neu bewerten'));
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/Grund/), { target: { value: 'x' } });
    expect(screen.getByRole('button', { name: 'Umhängen und neu bewerten' })).toBeDisabled();
  });

  it('hides the action with grade right but without create_exams', async () => {
    mockHasPermission.mockImplementation((p: string) => p === 'submissions:grade');
    renderBuilder();
    await screen.findByText('Frage');
    expect(screen.queryByText('Auf v2 umhängen und neu bewerten')).not.toBeInTheDocument();
  });

  it.each([
    ['exams_repin_same_version', 409, /bereits diese Version/],
    ['exams_repin_target_not_approved', 400, /Zielversion ist nicht genehmigt/],
    ['exams_repin_target_not_found', 404, /Zielversion wurde nicht gefunden/],
    ['exams_repin_response_failed', 500, /Pin wurde umgehängt, die Anzeige/],
  ])('closes the dialog and shows a banner error for %s', async (code, status, text) => {
    (ComposerService.repinAndRegrade as jest.Mock).mockRejectedValue({
      response: { status, data: { error_code: code } },
    });
    renderBuilder();
    fireEvent.click(await screen.findByText('Auf v2 umhängen und neu bewerten'));
    await screen.findByText(/Musterlösung/);
    fireEvent.change(screen.getByLabelText(/Grund/), { target: { value: 'x' } });
    fireEvent.click(screen.getByRole('button', { name: 'Umhängen und neu bewerten' }));

    await waitFor(() => expect(screen.queryByLabelText(/Grund/)).not.toBeInTheDocument());
    expect(await screen.findByText(text as RegExp)).toBeInTheDocument();
  });

  it('reloads the exam after a server error, since the re-pin may already be committed', async () => {
    (ComposerService.repinAndRegrade as jest.Mock).mockRejectedValue({
      response: { status: 500, data: {} },
    });
    renderBuilder();
    fireEvent.click(await screen.findByText('Auf v2 umhängen und neu bewerten'));
    await screen.findByText(/Musterlösung/);
    fireEvent.change(screen.getByLabelText(/Grund/), { target: { value: 'x' } });
    const callsBefore = (ComposerService.getExam as jest.Mock).mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: 'Umhängen und neu bewerten' }));

    await waitFor(() =>
      expect((ComposerService.getExam as jest.Mock).mock.calls.length).toBeGreaterThan(callsBefore),
    );
  });

  // EXAMCRAFT-49: the tier gate answers 402 with the nested quota envelope;
  // the user must learn that the re-grade needs AI grading and that nothing
  // changed, and the dialog stays open so the reason is not lost.
  it('explains the tier gate on a 402 and keeps the dialog open', async () => {
    (ComposerService.repinAndRegrade as jest.Mock).mockRejectedValue({
      response: {
        status: 402,
        data: {
          detail: {
            error_code: 'auswertung_llm_grading_not_in_tier',
            message: 'ROHER BACKEND-TEXT',
            tier: 'free',
            upgrade_to: 'starter',
          },
          error_code: 'auswertung_llm_grading_not_in_tier',
        },
      },
    });
    renderBuilder();
    fireEvent.click(await screen.findByText('Auf v2 umhängen und neu bewerten'));
    await screen.findByText(/Musterlösung/);
    fireEvent.change(screen.getByLabelText(/Grund/), { target: { value: 'x' } });
    fireEvent.click(screen.getByRole('button', { name: 'Umhängen und neu bewerten' }));

    expect(
      await screen.findByText(/KI-Bewertung offener Fragen ist erst ab Starter verfügbar/),
    ).toBeInTheDocument();
    expect(screen.getByText(/Fixierung wurde nicht geändert/)).toBeInTheDocument();
    expect(screen.queryByText(/ROHER BACKEND-TEXT/)).not.toBeInTheDocument();
    expect(screen.getByLabelText(/Grund/)).toHaveValue('x');
  });

  it('blocks confirmation while the shown comparison belongs to another target version', async () => {
    (ComposerService.getVersionDiff as jest.Mock).mockResolvedValue({ ...diff, current_version_id: 99 });
    renderBuilder();
    fireEvent.click(await screen.findByText('Auf v2 umhängen und neu bewerten'));
    await screen.findByText(/Musterlösung/);
    fireEvent.change(screen.getByLabelText(/Grund/), { target: { value: 'x' } });
    expect(screen.getByRole('button', { name: 'Umhängen und neu bewerten' })).toBeDisabled();
  });
});
