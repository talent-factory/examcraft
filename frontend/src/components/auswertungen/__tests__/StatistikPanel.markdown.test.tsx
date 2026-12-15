/**
 * EXAMCRAFT-327: the «Pro Frage» table must not show raw Markdown syntax.
 */
import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';

import StatistikPanel from '../StatistikPanel';
import { StatisticsService } from '../../../services/statisticsService';

jest.mock('../../../services/statisticsService');
jest.mock('recharts', () => {
  const Passthrough: React.FC<{ children?: React.ReactNode }> = ({ children }) => <div>{children}</div>;
  return {
    Bar: Passthrough,
    BarChart: Passthrough,
    CartesianGrid: Passthrough,
    ResponsiveContainer: Passthrough,
    Tooltip: Passthrough,
    XAxis: Passthrough,
    YAxis: Passthrough,
  };
});

const mockService = StatisticsService as jest.Mocked<typeof StatisticsService>;

const overview = {
  submission_count: 3,
  fully_reviewed_count: 3,
  avg_percentage: 70,
  median_percentage: 70,
  min_percentage: 50,
  max_percentage: 90,
  pass_rate: 0.66,
  avg_duration_seconds: 600,
  histogram: [],
};

const stat = (id: number, question_text: string) => ({
  exam_question_id: id,
  question_id: id,
  position: id,
  question_text,
  question_type: 'open_ended',
  points_max: 5,
  answered_count: 3,
  success_rate: 0.5,
  difficulty: 0.5,
  discrimination: 0.3,
  top_wrong_answers: [],
  learning_effect: null,
});

const renderPanel = async (texts: string[]) => {
  mockService.getOverview.mockResolvedValue(overview as never);
  mockService.getPerQuestion.mockResolvedValue({
    items: texts.map((t, i) => stat(i + 1, t)),
  } as never);
  render(<StatistikPanel examId={1} />);
  await waitFor(() => expect(mockService.getPerQuestion).toHaveBeenCalled());
};

describe('StatistikPanel question text (EXAMCRAFT-327)', () => {
  it('strips heading markers and flattens line breaks', async () => {
    await renderPanel(['# Aufgabe | Insertion Sort | 20 Punkte\n\n## Kontext\nInsertion Sort sortiert.']);
    const cell = await screen.findByTitle(
      'Aufgabe | Insertion Sort | 20 Punkte Kontext Insertion Sort sortiert.',
    );
    expect(cell.textContent).not.toContain('#');
  });

  it('strips list markers', async () => {
    await renderPanel(['- erster Punkt\n- zweiter Punkt']);
    expect(await screen.findByTitle('erster Punkt zweiter Punkt')).toBeInTheDocument();
  });

  it('renders inline code and bold, tooltip stays plain text', async () => {
    await renderPanel(['Was macht `sort()` mit **Listen**?']);
    const cell = await screen.findByTitle('Was macht sort() mit Listen?');
    expect(cell.querySelector('code')?.textContent).toBe('sort()');
    expect(cell.querySelector('strong')?.textContent).toBe('Listen');
    expect(document.body.textContent).not.toContain('`');
  });
});
