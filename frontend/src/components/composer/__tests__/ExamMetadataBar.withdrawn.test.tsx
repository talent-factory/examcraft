import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import ExamMetadataBar from '../ExamMetadataBar';
import { ExamStatus } from '../../../types/composer';
import type { ExamDetail, ExamQuestion } from '../../../types/composer';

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

const renderBar = (e: ExamDetail) =>
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ExamMetadataBar exam={e} onExport={jest.fn()} onInvalidate={jest.fn()} />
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
