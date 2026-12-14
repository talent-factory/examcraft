import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import '@testing-library/jest-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ThemeProvider, createTheme } from '@mui/material/styles';
import QuestionPreviewModal from '../QuestionPreviewModal';
import { ComposerService } from '../../../services/ComposerService';
import type { ApprovedQuestionDetail } from '../../../types/composer';

jest.mock('axios', () => ({
  __esModule: true,
  default: {
    create: jest.fn(() => ({
      get: jest.fn(),
      post: jest.fn(),
      put: jest.fn(),
      delete: jest.fn(),
      interceptors: { request: { use: jest.fn() }, response: { use: jest.fn() } },
    })),
  },
}));

jest.mock('../../../services/ComposerService');
const mockComposerService = ComposerService as jest.Mocked<typeof ComposerService>;

const theme = createTheme();

const createWrapper = () => {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const Wrapper: React.FC<{ children: React.ReactNode }> = ({ children }) => (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider theme={theme}>{children}</ThemeProvider>
    </QueryClientProvider>
  );
  return Wrapper;
};

const detail: ApprovedQuestionDetail = {
  id: 42,
  question_text: 'Welcher Sortieralgorithmus ist O(n log n)?',
  question_type: 'single_choice',
  difficulty: 'medium',
  topic: 'Sortieren',
  language: 'de',
  bloom_level: 2,
  ln_level: 3,
  estimated_time_minutes: 4,
  options: [
    { text: 'Bubblesort', is_correct: false },
    { text: 'Heapsort', is_correct: true },
    { text: 'Selectionsort', is_correct: false },
    { text: 'Insertionsort', is_correct: false },
  ],
  correct_answer: 'Heapsort',
  explanation: 'Heapsort garantiert O(n log n) im Worst Case.',
  usage_count: 0,
  competency: null,
  source_documents: [],
};

const baseProps = {
  questionId: 42 as number | null,
  isAdded: false,
  canEdit: true,
  onAdd: jest.fn(),
  onRemove: jest.fn(),
  onClose: jest.fn(),
};

const renderModal = (props: Partial<typeof baseProps> = {}) =>
  render(<QuestionPreviewModal {...baseProps} {...props} />, { wrapper: createWrapper() });

describe('QuestionPreviewModal — TF-405', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockComposerService.getApprovedQuestion.mockResolvedValue(detail);
  });

  it('lazily fetches the detail and marks the correct option + explanation', async () => {
    renderModal();
    await waitFor(() => expect(mockComposerService.getApprovedQuestion).toHaveBeenCalledWith(42));
    await screen.findByText('Heapsort');

    const dialog = screen.getByRole('dialog');
    const correctRow = within(dialog)
      .getAllByRole('listitem')
      .find((row) => within(row).queryByText('Heapsort'));
    expect(correctRow).toBeDefined();
    expect(within(correctRow as HTMLElement).getByText('✓')).toBeInTheDocument();
    expect(screen.getByText('Heapsort garantiert O(n log n) im Worst Case.')).toBeInTheDocument();
  });

  it('shows the file path of a Git-imported source document (EXAMCRAFT-277)', async () => {
    mockComposerService.getApprovedQuestion.mockResolvedValue({
      ...detail,
      source_documents: [
        {
          id: 7,
          title: 'intro.md',
          source: {
            type: 'git',
            repo_url: 'https://github.com/acme/course',
            commit_sha: 'abcdef1234567890',
            path: 'docs/intro.md',
          },
        },
        { id: 8, title: 'upload.pdf', source: null },
      ],
    });
    renderModal();
    const link = await screen.findByRole('link', { name: /docs\/intro\.md/ });
    expect(link).toHaveAttribute(
      'href',
      'https://github.com/acme/course/blob/abcdef1234567890/docs/intro.md',
    );
    expect(screen.getByText('upload.pdf')).toBeInTheDocument();
    expect(screen.getAllByRole('link')).toHaveLength(1);
  });

  it('does not fetch while closed (questionId null)', () => {
    renderModal({ questionId: null });
    expect(mockComposerService.getApprovedQuestion).not.toHaveBeenCalled();
  });

  it('shows "+ Hinzufügen" and adds when the question is not yet in the exam', async () => {
    renderModal({ isAdded: false });
    await screen.findByText('Heapsort');

    const dialog = screen.getByRole('dialog');
    const addBtn = within(dialog).getByRole('button', { name: /Hinzufügen/ });
    fireEvent.click(addBtn);
    expect(baseProps.onAdd).toHaveBeenCalledTimes(1);
    expect(baseProps.onRemove).not.toHaveBeenCalled();
    expect(baseProps.onClose).toHaveBeenCalled();
  });

  it('shows "− Entfernen" and removes when the question is already in the exam', async () => {
    renderModal({ isAdded: true });
    await screen.findByText('Heapsort');

    const dialog = screen.getByRole('dialog');
    expect(within(dialog).queryByRole('button', { name: /Hinzufügen/ })).not.toBeInTheDocument();
    const removeBtn = within(dialog).getByRole('button', { name: /Entfernen/ });
    fireEvent.click(removeBtn);
    expect(baseProps.onRemove).toHaveBeenCalledTimes(1);
    expect(baseProps.onAdd).not.toHaveBeenCalled();
    expect(baseProps.onClose).toHaveBeenCalled();
  });

  it('disables the action button for non-editable (finalised) exams', async () => {
    renderModal({ isAdded: false, canEdit: false });
    await screen.findByText('Heapsort');

    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByRole('button', { name: /Hinzufügen/ })).toBeDisabled();
  });

  it('closes on the close button and on Escape', async () => {
    const { rerender } = renderModal();
    await screen.findByText('Heapsort');

    fireEvent.click(screen.getByText('Schliessen'));
    expect(baseProps.onClose).toHaveBeenCalled();

    rerender(<QuestionPreviewModal {...baseProps} />);
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape', code: 'Escape' });
    expect(baseProps.onClose).toHaveBeenCalledTimes(2);
  });

  // TF-420: Markdown in the preview must be rendered, not shown as raw text.
  // The react-markdown mock (src/__mocks__/react-markdown.js) renders its
  // children verbatim inside [data-testid="react-markdown"], so we assert the
  // raw Markdown source appears under that testid — proving the text was handed
  // to MarkdownRenderer rather than printed as plain text. These are routing
  // tests, not rendering tests; the real Markdown transform is never exercised.
  it('renders question text and answer options as Markdown', async () => {
    mockComposerService.getApprovedQuestion.mockResolvedValue({
      ...detail,
      question_text: '**Kommunikationssituation** in der Schreinerei',
      options: [
        { text: 'a) **Strategie** entwickeln', is_correct: true },
        { text: 'Bubblesort', is_correct: false },
      ],
      correct_answer: '',
      explanation: '_Hinweis:_ adressatengerecht.',
    });
    renderModal();

    await screen.findByText('**Kommunikationssituation** in der Schreinerei');
    const rendered = screen.getAllByTestId('react-markdown').map((el) => el.textContent);
    expect(rendered).toContain('**Kommunikationssituation** in der Schreinerei');
    expect(rendered).toContain('a) **Strategie** entwickeln');
    expect(rendered).toContain('_Hinweis:_ adressatengerecht.');
  });

  it('renders the model answer as Markdown when there are no options', async () => {
    mockComposerService.getApprovedQuestion.mockResolvedValue({
      ...detail,
      options: [],
      correct_answer: 'a) **Deeskalation** und Lösungsfindung',
      explanation: '',
    });
    renderModal();

    await screen.findByText('a) **Deeskalation** und Lösungsfindung');
    const rendered = screen.getAllByTestId('react-markdown').map((el) => el.textContent);
    expect(rendered).toContain('a) **Deeskalation** und Lösungsfindung');
  });

  // The model-answer block is gated on `options.length === 0`: when options
  // exist it must stay hidden, even if correct_answer is set (the options list
  // already marks the correct one). Guards the asymmetric half of that condition.
  it('hides the model answer when options are present', async () => {
    mockComposerService.getApprovedQuestion.mockResolvedValue({
      ...detail,
      options: [
        { text: 'Bubblesort', is_correct: false },
        { text: 'Heapsort', is_correct: true },
      ],
      correct_answer: 'Heapsort',
      explanation: '',
    });
    renderModal();

    await screen.findByText('Heapsort');
    expect(screen.queryByText('Musterlösung')).not.toBeInTheDocument();
  });
});

describe('QuestionPreviewModal — EXAMCRAFT-16 similar questions', () => {
  const similar = [
    {
      id: 77,
      question_text: 'Wie funktioniert Quicksort?',
      question_type: 'open_ended',
      difficulty: 'easy',
      topic: 'Sortieren',
      bloom_level: 2,
      similarity_score: 0.87,
    },
  ];

  beforeEach(() => {
    jest.clearAllMocks();
    mockComposerService.getApprovedQuestion.mockResolvedValue(detail);
    mockComposerService.getSimilarQuestions.mockResolvedValue(similar);
  });

  it('loads similar questions only after the user asks for them', async () => {
    renderModal();
    await screen.findByText('Heapsort');
    expect(mockComposerService.getSimilarQuestions).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: /Ähnliche Fragen anzeigen/ }));

    await screen.findByText('Wie funktioniert Quicksort?');
    expect(mockComposerService.getSimilarQuestions).toHaveBeenCalledWith(42);
    expect(screen.getByText(/87/)).toBeInTheDocument();
  });

  it('opens a similar question through onOpenQuestion', async () => {
    const onOpenQuestion = jest.fn();
    render(
      <QuestionPreviewModal {...baseProps} onOpenQuestion={onOpenQuestion} />,
      { wrapper: createWrapper() }
    );
    await screen.findByText('Heapsort');
    fireEvent.click(screen.getByRole('button', { name: /Ähnliche Fragen anzeigen/ }));
    await screen.findByText('Wie funktioniert Quicksort?');

    fireEvent.click(screen.getByRole('button', { name: /Ansehen/ }));

    expect(onOpenQuestion).toHaveBeenCalledWith(77);
  });

  it('shows an empty state when nothing similar exists', async () => {
    mockComposerService.getSimilarQuestions.mockResolvedValue([]);
    renderModal();
    await screen.findByText('Heapsort');

    fireEvent.click(screen.getByRole('button', { name: /Ähnliche Fragen anzeigen/ }));

    await screen.findByText(/Keine ähnlichen Fragen gefunden/);
  });
});
