import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';
import { ThemeProvider, createTheme } from '@mui/material/styles';
import ExamQuestionsPanel from '../ExamQuestionsPanel';
import type { ExamQuestion } from '../../../types/composer';

const theme = createTheme();
const Wrapper: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <ThemeProvider theme={theme}>{children}</ThemeProvider>
);

// Row id (eqId) and question_id are deliberately different so the test pins down
// that preview is triggered with question_id (the QuestionReview id), NOT the
// ExamQuestion row id — the modal's add/remove logic resolves the row by question_id.
const examQuestion: ExamQuestion = {
  id: 999,
  question_id: 42,
  position: 1,
  points: 4,
  section: null,
  question_text: 'Welcher Sortieralgorithmus ist O(n log n)?',
  question_type: 'single_choice',
  difficulty: 'medium',
  topic: 'Sortieren',
  bloom_level: 2,
  review_status: 'approved',
  options: ['Bubblesort', 'Heapsort'],
  correct_answer: 'Heapsort',
  explanation: null,
};

const defaultProps = {
  questions: [examQuestion],
  disabled: false,
  onRemove: jest.fn(),
  onUpdatePoints: jest.fn(),
  onReorder: jest.fn(),
  onPreview: jest.fn(),
};

const renderPanel = (props: Partial<typeof defaultProps> = {}) =>
  render(<ExamQuestionsPanel {...defaultProps} {...props} />, { wrapper: Wrapper });

describe('ExamQuestionsPanel — TF-405 preview from the right panel', () => {
  beforeEach(() => jest.clearAllMocks());

  it('calls onPreview with question_id (not the row id) when the eye icon is clicked', () => {
    renderPanel();
    fireEvent.click(screen.getByLabelText('Frage-Vorschau öffnen'));
    expect(defaultProps.onPreview).toHaveBeenCalledWith(42);
    expect(defaultProps.onPreview).not.toHaveBeenCalledWith(999);
  });

  it('calls onPreview with question_id on double-click of the question text', () => {
    renderPanel();
    fireEvent.doubleClick(screen.getByText(examQuestion.question_text));
    expect(defaultProps.onPreview).toHaveBeenCalledWith(42);
  });

  it('keeps the preview icon available even when the exam is finalised (disabled)', () => {
    renderPanel({ disabled: true });
    fireEvent.click(screen.getByLabelText('Frage-Vorschau öffnen'));
    expect(defaultProps.onPreview).toHaveBeenCalledWith(42);
  });
});

describe('ExamQuestionsPanel — EXAMCRAFT-190 pinned version hints', () => {
  beforeEach(() => jest.clearAllMocks());

  it('shows version, offers adopting a newer version and reports the row id', () => {
    const onAdoptVersion = jest.fn();
    render(
      <ExamQuestionsPanel
        {...defaultProps}
        questions={[{ ...examQuestion, version_number: 1, newer_version: { id: 7, version_number: 2 } }]}
        onAdoptVersion={onAdoptVersion}
      />,
      { wrapper: Wrapper },
    );

    expect(screen.getByText('v1')).toBeInTheDocument();
    expect(screen.getByText('Neue Version verfügbar (v1 → v2)')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Vergleichen und übernehmen'));
    expect(onAdoptVersion).toHaveBeenCalledWith(999);
  });

  it('marks a withdrawn pinned version and points to adopting or removing', () => {
    render(
      <ExamQuestionsPanel
        {...defaultProps}
        questions={[{ ...examQuestion, review_status: 'withdrawn', newer_version: { id: 7, version_number: 2 } }]}
        onAdoptVersion={jest.fn()}
      />,
      { wrapper: Wrapper },
    );

    expect(screen.getByTestId('pinned-withdrawn')).toHaveTextContent('Version zurückgezogen');
    expect(screen.getByText(/Neue Version übernehmen oder Frage entfernen/)).toBeInTheDocument();
    expect(screen.queryByText('Nicht genehmigt')).not.toBeInTheDocument();
  });

  it('offers no adopt action on a frozen exam', () => {
    render(
      <ExamQuestionsPanel
        {...defaultProps}
        disabled
        questions={[{ ...examQuestion, version_number: 1, newer_version: { id: 7, version_number: 2 } }]}
        onAdoptVersion={jest.fn()}
      />,
      { wrapper: Wrapper },
    );

    expect(screen.queryByText('Vergleichen und übernehmen')).not.toBeInTheDocument();
    expect(screen.queryByTestId('newer-version-hint')).not.toBeInTheDocument();
  });

  it('offers no adopt action and points to removal when the exam has submissions', () => {
    render(
      <ExamQuestionsPanel
        {...defaultProps}
        canAdopt={false}
        questions={[{ ...examQuestion, review_status: 'withdrawn', newer_version: { id: 7, version_number: 2 } }]}
        onAdoptVersion={jest.fn()}
      />,
      { wrapper: Wrapper },
    );

    expect(screen.getByText('Vergleichen und übernehmen')).toBeDisabled();
    expect(screen.getByText(/Frage entfernen oder durch eine andere ersetzen/)).toBeInTheDocument();
  });
});
