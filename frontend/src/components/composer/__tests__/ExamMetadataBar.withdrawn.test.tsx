import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import ExamMetadataBar from '../ExamMetadataBar';
import { ExamStatus } from '../../../types/composer';
import type { ExamDetail, ExamQuestion } from '../../../types/composer';
import { ComposerService } from '../../../services/ComposerService';

const question = (over: Partial<ExamQuestion>): ExamQuestion => ({
  id: 1,
  question_id: 10,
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
  ...over,
});

const exam = (questions: ExamQuestion[]): ExamDetail =>
  ({
    id: 5,
    title: 'Prüfung',
    course: null,
    exam_date: null,
    time_limit_minutes: null,
    allowed_aids: null,
    instructions: null,
    passing_percentage: 60,
    total_points: 2,
    status: ExamStatus.DRAFT,
    language: 'de',
    created_at: '2026-11-01T00:00:00Z',
    updated_at: '2026-11-01T00:00:00Z',
    question_count: questions.length,
    default_document_ids: null,
    questions,
  }) as ExamDetail;

const renderBar = (e: ExamDetail, onInvalidate: () => void = jest.fn()) =>
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ExamMetadataBar exam={e} onExport={jest.fn()} onInvalidate={onInvalidate} />
    </QueryClientProvider>,
  );

describe('ExamMetadataBar — EXAMCRAFT-190 finalize with withdrawn pinned version', () => {
  it('blocks finalizing while a pinned version is withdrawn', () => {
    renderBar(exam([question({ review_status: 'withdrawn' })]));
    expect(screen.getByRole('button', { name: /finalisieren/i })).toBeDisabled();
  });

  it('allows finalizing when all pinned versions are approved', () => {
    renderBar(exam([question({})]));
    expect(screen.getByRole('button', { name: /finalisieren/i })).toBeEnabled();
  });
});

describe('ExamMetadataBar — EXAMCRAFT-4 revert to draft', () => {
  afterEach(() => jest.restoreAllMocks());

  const withStatus = (status: ExamStatus, extra: Partial<ExamDetail> = {}) =>
    ({ ...exam([question({})]), status, ...extra }) as ExamDetail;

  it.each([ExamStatus.FINALIZED, ExamStatus.EXPORTED])(
    'offers "Als Entwurf markieren" for status %s',
    (status) => {
      renderBar(withStatus(status));
      expect(screen.getByRole('button', { name: /als entwurf markieren/i })).toBeEnabled();
    },
  );

  it('does not offer the button for drafts', () => {
    renderBar(withStatus(ExamStatus.DRAFT));
    expect(screen.queryByRole('button', { name: /als entwurf markieren/i })).toBeNull();
  });

  it('disables the button for an exported exam with submissions', () => {
    renderBar(withStatus(ExamStatus.EXPORTED, { has_submissions: true }));
    expect(screen.getByRole('button', { name: /als entwurf markieren/i })).toBeDisabled();
  });

  it('unfinalizes an exported exam on click and invalidates', async () => {
    const spy = jest.spyOn(ComposerService, 'unfinalizeExam').mockResolvedValue(undefined as never);
    const onInvalidate = jest.fn();
    renderBar(withStatus(ExamStatus.EXPORTED), onInvalidate);
    fireEvent.click(screen.getByRole('button', { name: /als entwurf markieren/i }));
    await waitFor(() => expect(onInvalidate).toHaveBeenCalled());
    expect(spy).toHaveBeenCalledWith(5);
  });

});

describe('ExamMetadataBar — EXAMCRAFT-9 export gate', () => {
  const withStatus = (status: ExamStatus, extra: Partial<ExamDetail> = {}) =>
    ({ ...exam([question({})]), status, ...extra }) as ExamDetail;

  it('disables export for drafts (backend requires finalizing first)', () => {
    renderBar(withStatus(ExamStatus.DRAFT));
    expect(screen.getByRole('button', { name: /exportieren/i })).toBeDisabled();
  });

  it.each([ExamStatus.FINALIZED, ExamStatus.EXPORTED])(
    'keeps export enabled for status %s',
    (status) => {
      renderBar(withStatus(status));
      expect(screen.getByRole('button', { name: /exportieren/i })).toBeEnabled();
    },
  );

  it('explains the finalize requirement only when the draft has questions', () => {
    const { unmount } = renderBar(withStatus(ExamStatus.DRAFT));
    expect(screen.getByRole('button', { name: /exportieren/i })).toHaveAttribute('title', expect.stringMatching(/finalisieren/i));
    unmount();
    renderBar(withStatus(ExamStatus.DRAFT, { question_count: 0 }));
    expect(screen.getByRole('button', { name: /exportieren/i })).not.toHaveAttribute('title');
  });
});
