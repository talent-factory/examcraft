import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import ExamBuilderView from '../ExamBuilderView';
import { ComposerService } from '../../../services/ComposerService';
import { ExamStatus } from '../../../types/composer';
import type { ExamDetail } from '../../../types/composer';

jest.mock('../../../services/ComposerService', () => ({
  ComposerService: { getExam: jest.fn(), adoptVersion: jest.fn() },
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

describe('ExamBuilderView — EXAMCRAFT-190 adopt version', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (ComposerService.getExam as jest.Mock).mockResolvedValue(exam);
  });

  it('adopts the newer version and reloads the exam', async () => {
    (ComposerService.adoptVersion as jest.Mock).mockResolvedValue({ exam, moodle_reference_reset: false });
    renderBuilder();

    fireEvent.click(await screen.findByText('Auf v2 umhängen'));

    await waitFor(() => expect(ComposerService.adoptVersion).toHaveBeenCalledWith(5, 999));
    await waitFor(() => expect(ComposerService.getExam).toHaveBeenCalledTimes(2));
    expect(screen.queryByText(/Moodle-Fragenreferenz/)).not.toBeInTheDocument();
  });

  it('tells the user when the Moodle reference was reset', async () => {
    (ComposerService.adoptVersion as jest.Mock).mockResolvedValue({ exam, moodle_reference_reset: true });
    renderBuilder();

    fireEvent.click(await screen.findByText('Auf v2 umhängen'));

    expect(await screen.findByText(/Moodle-Fragenreferenz wurde zurückgesetzt/)).toBeInTheDocument();
  });
});
