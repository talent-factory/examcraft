import React from 'react';
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import '@testing-library/jest-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import ExamBuilderView from '../ExamBuilderView';
import { ComposerService } from '../../../services/ComposerService';
import { ExamStatus } from '../../../types/composer';
import type { ExamDetail } from '../../../types/composer';

jest.mock('../../../services/ComposerService', () => ({
  ComposerService: { getExam: jest.fn(), adoptVersion: jest.fn(), getVersionDiff: jest.fn() },
}));
jest.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({ hasPermission: () => true }),
}));
jest.mock('../ExamMetadataBar', () => ({ __esModule: true, default: () => <div /> }));
jest.mock('../QuestionPoolPanel', () => ({ __esModule: true, default: () => <div /> }));
jest.mock('../ExportDialog', () => ({ __esModule: true, default: () => null }));
jest.mock('../QuestionPreviewModal', () => ({ __esModule: true, default: () => null }));

const exam = {
  id: 5,
  title: 'Prüfung',
  status: ExamStatus.DRAFT,
  has_submissions: false,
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

const renderBuilder = () =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ExamBuilderView examId={5} onBack={jest.fn()} />
    </QueryClientProvider>,
  );

const diff = {
  pinned_version_id: 1,
  pinned_version_number: 1,
  current_version_id: 7,
  current_version_number: 2,
  fields: [
    { field: 'question_text', pinned: 'Alter Text', current: 'Neuer Text', changed: true },
    { field: 'topic', pinned: 'T', current: 'T', changed: false },
  ],
};

describe('ExamBuilderView — EXAMCRAFT-200 compare and adopt version', () => {
  // On a stalled CI runner, the real 1000 ms limit of waitFor and findBy can
  // expire before React has rendered the loaded exam or removed the dialog after
  // MUI's exit transition. With fake timers they advance the clock themselves and
  // re-check after each step, so a stall does not use up the limit.
  beforeEach(() => {
    jest.useFakeTimers();
    jest.clearAllMocks();
    (ComposerService.getExam as jest.Mock).mockResolvedValue(exam);
    (ComposerService.getVersionDiff as jest.Mock).mockResolvedValue(diff);
  });

  afterEach(() => {
    act(() => {
      jest.runOnlyPendingTimers();
    });
    jest.useRealTimers();
  });

  it('shows the hint with both version numbers', async () => {
    renderBuilder();
    expect(await screen.findByText('Neue Version verfügbar (v1 → v2)')).toBeInTheDocument();
  });

  it('shows the field diff and the Moodle warning before adopting, nothing is adopted yet', async () => {
    renderBuilder();
    fireEvent.click(await screen.findByText('Vergleichen und übernehmen'));

    expect(await screen.findByText('Alter Text')).toBeInTheDocument();
    expect(screen.getByText('Neuer Text')).toBeInTheDocument();
    expect(screen.queryByText('Thema')).not.toBeInTheDocument();
    expect(screen.getByTestId('adopt-moodle-warning')).toBeInTheDocument();
    expect(ComposerService.getVersionDiff).toHaveBeenCalledWith(5, 999);
    expect(ComposerService.adoptVersion).not.toHaveBeenCalled();
  });

  it('adopts after confirmation and reloads the exam', async () => {
    (ComposerService.adoptVersion as jest.Mock).mockResolvedValue({ exam, moodle_reference_reset: false });
    renderBuilder();
    fireEvent.click(await screen.findByText('Vergleichen und übernehmen'));
    await screen.findByText('Alter Text');
    fireEvent.click(screen.getByRole('button', { name: 'Übernehmen' }));

    await waitFor(() => expect(ComposerService.adoptVersion).toHaveBeenCalledWith(5, 999));
    await waitFor(() => expect(ComposerService.getExam).toHaveBeenCalledTimes(2));
    expect(screen.queryByText(/Moodle-Fragenreferenz/)).not.toBeInTheDocument();
  });

  it('cancelling the dialog adopts nothing', async () => {
    renderBuilder();
    fireEvent.click(await screen.findByText('Vergleichen und übernehmen'));
    await screen.findByText('Alter Text');
    fireEvent.click(screen.getByRole('button', { name: 'Abbrechen' }));

    await waitFor(() => expect(screen.queryByText('Alter Text')).not.toBeInTheDocument());
    expect(ComposerService.adoptVersion).not.toHaveBeenCalled();
  });

  it('tells the user when the Moodle reference was reset', async () => {
    (ComposerService.adoptVersion as jest.Mock).mockResolvedValue({ exam, moodle_reference_reset: true });
    renderBuilder();
    fireEvent.click(await screen.findByText('Vergleichen und übernehmen'));
    await screen.findByText('Alter Text');
    fireEvent.click(screen.getByRole('button', { name: 'Übernehmen' }));

    expect(await screen.findByText(/Moodle-Fragenreferenz wurde zurückgesetzt/)).toBeInTheDocument();
  });

  it('disables the action with a visible reason when submissions exist', async () => {
    (ComposerService.getExam as jest.Mock).mockResolvedValue({ ...exam, has_submissions: true });
    renderBuilder();

    const button = await screen.findByText('Vergleichen und übernehmen');
    expect(button).toBeDisabled();
    expect(screen.getByTestId('adopt-blocked-reason')).toHaveTextContent('Es liegen bereits Abgaben vor');
  });

  it('shows no hint in a finalized exam', async () => {
    (ComposerService.getExam as jest.Mock).mockResolvedValue({ ...exam, status: ExamStatus.FINALIZED });
    renderBuilder();

    await screen.findByText('Frage');
    expect(screen.queryByTestId('newer-version-hint')).not.toBeInTheDocument();
  });

  it('shows no hint when the position has no newer version', async () => {
    const plain = { ...exam, questions: [{ ...exam.questions[0], newer_version: null }] };
    (ComposerService.getExam as jest.Mock).mockResolvedValue(plain);
    renderBuilder();

    await screen.findByText('Frage');
    expect(screen.queryByTestId('newer-version-hint')).not.toBeInTheDocument();
  });

  it('bulk action adopts every position with a newer version after the comparison', async () => {
    const second = { ...exam.questions[0], id: 1000, question_id: 43, position: 2 };
    (ComposerService.getExam as jest.Mock).mockResolvedValue({ ...exam, questions: [exam.questions[0], second] });
    (ComposerService.adoptVersion as jest.Mock).mockResolvedValue({ exam, moodle_reference_reset: false });
    renderBuilder();

    fireEvent.click(await screen.findByRole('button', { name: 'Alle übernehmen (2)' }));
    await screen.findByTestId('adopt-diff-1000');
    expect(screen.getByTestId('adopt-diff-999')).toBeInTheDocument();
    expect(ComposerService.adoptVersion).not.toHaveBeenCalled();

    const buttons = screen.getAllByRole('button', { name: 'Alle übernehmen (2)' });
    fireEvent.click(buttons[buttons.length - 1]);

    await waitFor(() => expect(ComposerService.adoptVersion).toHaveBeenCalledTimes(2));
    expect(ComposerService.adoptVersion).toHaveBeenNthCalledWith(1, 5, 999);
    expect(ComposerService.adoptVersion).toHaveBeenNthCalledWith(2, 5, 1000);
  });

  it('keeps confirm disabled and adopts nothing when the diff cannot be loaded', async () => {
    (ComposerService.getVersionDiff as jest.Mock).mockRejectedValue(new Error('boom'));
    renderBuilder();
    fireEvent.click(await screen.findByText('Vergleichen und übernehmen'));

    expect(await screen.findByText('Der Vergleich konnte nicht geladen werden.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Übernehmen' })).toBeDisabled();
    expect(ComposerService.adoptVersion).not.toHaveBeenCalled();
  });

  it('says so when the diff has no content changes', async () => {
    (ComposerService.getVersionDiff as jest.Mock).mockResolvedValue({
      ...diff,
      fields: diff.fields.map((f) => ({ ...f, changed: false })),
    });
    renderBuilder();
    fireEvent.click(await screen.findByText('Vergleichen und übernehmen'));

    expect(await screen.findByText('Keine inhaltlichen Unterschiede.')).toBeInTheDocument();
  });

  it('shows the error, closes the dialog and reloads when adopting fails', async () => {
    (ComposerService.adoptVersion as jest.Mock).mockRejectedValue(new Error('boom'));
    renderBuilder();
    fireEvent.click(await screen.findByText('Vergleichen und übernehmen'));
    await screen.findByText('Alter Text');
    fireEvent.click(screen.getByRole('button', { name: 'Übernehmen' }));

    expect(await screen.findByText('Die Version konnte nicht übernommen werden')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    await waitFor(() => expect(ComposerService.getExam).toHaveBeenCalledTimes(2));
  });

  it('offers the bulk action only for several positions and counts only those with a newer version', async () => {
    const withNewer = (id: number, position: number) => ({ ...exam.questions[0], id, question_id: id, position });
    const withoutNewer = { ...exam.questions[0], id: 1002, question_id: 1002, position: 3, newer_version: null };
    (ComposerService.getExam as jest.Mock).mockResolvedValue({
      ...exam,
      questions: [withNewer(999, 1), withNewer(1000, 2), withoutNewer],
    });
    (ComposerService.adoptVersion as jest.Mock).mockResolvedValue({ exam, moodle_reference_reset: false });
    renderBuilder();

    fireEvent.click(await screen.findByRole('button', { name: 'Alle übernehmen (2)' }));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByTestId('adopt-diff-1000');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Alle übernehmen (2)' }));

    await waitFor(() => expect(ComposerService.adoptVersion).toHaveBeenCalledTimes(2));
    expect(ComposerService.adoptVersion).not.toHaveBeenCalledWith(5, 1002);
  });

  it('shows no bulk action for a single position with a newer version among several', async () => {
    const other = { ...exam.questions[0], id: 1001, question_id: 1001, position: 2, newer_version: null };
    (ComposerService.getExam as jest.Mock).mockResolvedValue({ ...exam, questions: [exam.questions[0], other] });
    renderBuilder();

    await screen.findByTestId('newer-version-hint');
    expect(screen.queryByTestId('adopt-all-bar')).not.toBeInTheDocument();
  });

  it('disables the bulk action with the reason when submissions exist', async () => {
    const second = { ...exam.questions[0], id: 1000, question_id: 43, position: 2 };
    (ComposerService.getExam as jest.Mock).mockResolvedValue({
      ...exam,
      has_submissions: true,
      questions: [exam.questions[0], second],
    });
    renderBuilder();

    expect(await screen.findByRole('button', { name: 'Alle übernehmen (2)' })).toBeDisabled();
    expect(within(screen.getByTestId('adopt-all-bar')).getByText(/Es liegen bereits Abgaben vor/)).toBeInTheDocument();
  });

  it('names the backend cause when the diff cannot be loaded (404)', async () => {
    (ComposerService.getVersionDiff as jest.Mock).mockRejectedValue({
      response: { status: 404, data: { error_code: 'exams_not_found' } },
    });
    renderBuilder();
    fireEvent.click(await screen.findByText('Vergleichen und übernehmen'));

    expect(await screen.findByText('Prüfung nicht gefunden')).toBeInTheDocument();
    expect(screen.queryByText('Der Vergleich konnte nicht geladen werden.')).not.toBeInTheDocument();
  });

  it('names the failing position when a bulk adoption stops', async () => {
    const second = { ...exam.questions[0], id: 1000, question_id: 43, position: 2 };
    (ComposerService.getExam as jest.Mock).mockResolvedValue({ ...exam, questions: [exam.questions[0], second] });
    (ComposerService.adoptVersion as jest.Mock)
      .mockResolvedValueOnce({ exam, moodle_reference_reset: false })
      .mockRejectedValueOnce(new Error('boom'));
    renderBuilder();

    fireEvent.click(await screen.findByRole('button', { name: 'Alle übernehmen (2)' }));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByTestId('adopt-diff-1000');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Alle übernehmen (2)' }));

    expect(await screen.findByText(/1 von 2 Positionen wurde übernommen\. Fehler bei Position 2\./)).toBeInTheDocument();
  });
});
