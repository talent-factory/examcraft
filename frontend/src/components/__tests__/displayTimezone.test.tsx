/**
 * EXAMCRAFT-50: reviewed_at, comment and prompt times in the browser's zone.
 *
 * The zone is pinned through `toLocaleString`, not `process.env.TZ`: Jest hands
 * each test file a copy of `process.env`, so assigning TZ never reaches Node.
 * The offset itself is guarded on the backend (test_ex50_display_timestamptz.py):
 * on a UTC host such as CI a string without offset happens to read correctly.
 */
import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import { MemoryRouter } from 'react-router-dom';
import QuestionReviewCard from '../QuestionReviewCard';
import { PromptVersionHistory } from '../admin/PromptVersionHistory';
import { ReviewService } from '../../services/ReviewService';
import { promptsApi } from '../../api/promptsApi';
import type { QuestionReview } from '../../types/review';

// eslint-disable-next-line @typescript-eslint/unbound-method
const originalToLocaleString = Date.prototype.toLocaleString;

beforeEach(() => {
  jest
    .spyOn(Date.prototype, 'toLocaleString')
    .mockImplementation(function (this: Date, locales?: Intl.LocalesArgument, options?: Intl.DateTimeFormatOptions) {
      return originalToLocaleString.call(this, locales, { timeZone: 'Europe/Zurich', ...options });
    });
});

afterEach(() => {
  jest.restoreAllMocks();
});

const SEASONS: [string, string, RegExp][] = [
  ['Sommerzeit (UTC+2)', '2026-07-15T19:21:00Z', /21:21/],
  ['Winterzeit (UTC+1)', '2026-01-15T19:21:00Z', /20:21/],
];

describe.each(SEASONS)('Zeitanzeige in Ortszeit, %s (EXAMCRAFT-50)', (_label, moment, local) => {
  it('Review-Karte: Prüfzeitpunkt und Kommentar', async () => {
    jest.spyOn(ReviewService, 'getComments').mockResolvedValue([
      { id: 1, question_id: 1, comment_text: 'Hinweis', comment_type: 'general', author: 'Anna', created_at: moment },
    ] as never);
    const question = {
      id: 1,
      question_text: 'Was ist ein Heap?',
      question_type: 'open_ended',
      difficulty: 'medium',
      topic: 'Datenstrukturen',
      language: 'de',
      confidence_score: 0.9,
      review_status: 'approved',
      reviewed_by: 7,
      reviewed_at: moment,
      created_at: moment,
      updated_at: moment,
    } as unknown as QuestionReview;

    render(
      <MemoryRouter>
        <QuestionReviewCard question={question} />
      </MemoryRouter>,
    );

    expect(screen.getByText(/Überprüft von/)).toHaveTextContent(local);
    fireEvent.click(screen.getByRole('button', { name: /Kommentare/ }));
    expect(await screen.findByText(/Anna •/)).toHaveTextContent(local);
  });

  it('Prompt-Versionen: erstellt und geändert', async () => {
    jest.spyOn(promptsApi, 'getVersionHistory').mockResolvedValue([
      { id: 'p1', name: 'Prompt', version: 1, is_active: true, content: 'x', created_at: moment, updated_at: moment },
    ] as never);

    render(<PromptVersionHistory promptId="p1" promptName="Prompt" />);

    expect(await screen.findAllByText(local)).toHaveLength(2);
  });
});
