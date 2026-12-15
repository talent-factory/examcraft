import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import { ThemeProvider, createTheme } from '@mui/material/styles';
import ExamQuestionsPanel from '../ExamQuestionsPanel';
import type { ExamQuestion } from '../../../types/composer';

// EXAMCRAFT-325: the exam question list must not show raw Markdown syntax.
const base: ExamQuestion = {
  id: 1,
  question_id: 10,
  position: 1,
  points: 4,
  section: null,
  question_text: '',
  question_type: 'open_ended',
  difficulty: 'medium',
  topic: 'Sortieren',
  bloom_level: 2,
  review_status: 'approved',
  options: null,
  correct_answer: null,
  explanation: null,
};

const renderWith = (question_text: string) =>
  render(
    <ThemeProvider theme={createTheme()}>
      <ExamQuestionsPanel
        questions={[{ ...base, question_text }]}
        disabled={false}
        onRemove={jest.fn()}
        onUpdatePoints={jest.fn()}
        onReorder={jest.fn()}
        onPreview={jest.fn()}
      />
    </ThemeProvider>,
  );

describe('ExamQuestionsPanel — EXAMCRAFT-325 inline Markdown', () => {
  it('drops heading markers and flattens line breaks', () => {
    renderWith('# Aufgabe | QuickSort\n\n## Kontext\nQuickSort ist ein Verfahren');
    expect(screen.getByText('Aufgabe | QuickSort Kontext QuickSort ist ein Verfahren')).toBeInTheDocument();
    expect(screen.queryByText(/#/)).not.toBeInTheDocument();
  });

  it('drops list markers', () => {
    renderWith('Wähle:\n- Heapsort\n- Mergesort');
    expect(screen.getByText('Wähle: Heapsort Mergesort')).toBeInTheDocument();
  });

  it('renders inline code and bold as elements', () => {
    renderWith('Was macht `partition()` bei **QuickSort**?');
    expect(screen.getByText('partition()').tagName).toBe('CODE');
    expect(screen.getByText('QuickSort').tagName).toBe('STRONG');
  });
});
