import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';
import QuestionRow, { type QuestionRowData } from '../QuestionRow';
import { reviewToRowData } from '../questionRowAdapters';
import { ReviewStatus, type QuestionReview } from '../../../types/review';

const base: QuestionRowData = {
  id: 412,
  question_text: 'Was ist die **Laufzeit** von `heapsort`?',
  question_type: 'single_choice',
  difficulty: 'medium',
  bloom_level: 3,
  ln_level: 2,
  topic: 'Sortieren',
  competency: { code: 'HK1', title: 'Handlungskompetenz 1' },
  documents: ['Skript Algorithmen', 'Skript Daten'],
  tags: [
    { id: 2, name: 'zeta' } as never,
    { id: 1, name: 'alpha' } as never,
  ],
  usage_count: 3,
};

describe('QuestionRow — Pool', () => {
  it('renders text with inline markdown and the full meta line', () => {
    render(<QuestionRow context="pool" question={base} />);

    expect(screen.getByText('Laufzeit').tagName).toBe('STRONG');
    expect(screen.getByText('heapsort').tagName).toBe('CODE');
    for (const label of ['Einfachauswahl', 'Mittel', 'B3', 'HK1', 'LN 2', 'Sortieren', 'Skript Algorithmen +1']) {
      expect(screen.getByText(label)).toBeInTheDocument();
    }
    expect(screen.getByText('in 3 Prüfungen')).toBeInTheDocument();
    // Tags sorted by name
    const tagTexts = screen.getAllByText(/^#/).map((e) => e.textContent);
    expect(tagTexts).toEqual(['#alpha', '#zeta']);
  });

  it('shows no catalog parts (status, #ID vN, open version)', () => {
    render(<QuestionRow context="pool" question={{ ...base, version_number: 2, has_open_version: true }} />);
    expect(screen.queryByText('#412 v2')).not.toBeInTheDocument();
    expect(screen.queryByText('Offene Version')).not.toBeInTheDocument();
  });

  it('says "nie verwendet" for an unused question and omits the usage without data', () => {
    const { rerender } = render(<QuestionRow context="pool" question={{ ...base, usage_count: 0 }} />);
    expect(screen.getByText('nie verwendet')).toBeInTheDocument();
    rerender(<QuestionRow context="pool" question={{ ...base, usage_count: undefined }} />);
    expect(screen.queryByText('nie verwendet')).not.toBeInTheDocument();
    rerender(<QuestionRow context="pool" question={{ ...base, usage_count: 1 }} />);
    expect(screen.getByText('in 1 Prüfung')).toBeInTheDocument();
  });

  it('renders the action slot and opens the preview on double click', () => {
    const onPreview = jest.fn();
    render(
      <QuestionRow context="pool" question={base} onPreview={onPreview} actions={<button>+ Hinzufügen</button>} />,
    );
    expect(screen.getByRole('button', { name: '+ Hinzufügen' })).toBeInTheDocument();
    fireEvent.doubleClick(screen.getByText('Laufzeit'));
    expect(onPreview).toHaveBeenCalledTimes(1);
  });

  it('shows the first four tags and expands the rest', () => {
    const tags = ['a', 'b', 'c', 'd', 'e', 'f'].map((name, i) => ({ id: i + 1, name }) as never);
    render(<QuestionRow context="pool" question={{ ...base, tags }} />);
    expect(screen.queryByText('#e')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '+2' }));
    expect(screen.getByText('#e')).toBeInTheDocument();
    expect(screen.getByText('#f')).toBeInTheDocument();
  });
});

describe('QuestionRow — Katalog', () => {
  const review = (patch: Partial<QuestionReview>): QuestionReview => ({
    id: 412,
    question_text: 'Frage',
    question_type: 'open_ended',
    difficulty: 'easy',
    topic: 'T',
    language: 'de',
    confidence_score: 0.9,
    review_status: ReviewStatus.APPROVED,
    version_id: 20,
    version_number: 2,
    current_approved_version_id: 20,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    ...patch,
  });

  it('shows "#ID vN" and the status chip, no open-version hint for the approved version', () => {
    render(
      <QuestionRow
        context="catalog"
        question={reviewToRowData(review({}))}
        statusChip={<span>Genehmigt</span>}
      />,
    );
    expect(screen.getByText('#412 v2')).toBeInTheDocument();
    expect(screen.getByText('Genehmigt')).toBeInTheDocument();
    expect(screen.queryByText('Offene Version')).not.toBeInTheDocument();
  });

  it('hints at the open version when it differs from the approved one', () => {
    render(
      <QuestionRow
        context="catalog"
        question={reviewToRowData(review({ version_id: 21, version_number: 3 }))}
      />,
    );
    expect(screen.getByText('#412 v3')).toBeInTheDocument();
    expect(screen.getByText('Offene Version')).toBeInTheDocument();
  });

  it('without an approved version it shows the head version with its status and no hint', () => {
    render(
      <QuestionRow
        context="catalog"
        question={reviewToRowData(
          review({
            review_status: ReviewStatus.REJECTED,
            current_approved_version_id: null,
            version_number: 1,
          }),
        )}
        statusChip={<span>Abgelehnt</span>}
      />,
    );
    expect(screen.getByText('#412 v1')).toBeInTheDocument();
    expect(screen.getByText('Abgelehnt')).toBeInTheDocument();
    expect(screen.queryByText('Offene Version')).not.toBeInTheDocument();
  });

  it('falls back to "#ID" for legacy rows without a version number and marks archived ones', () => {
    render(
      <QuestionRow
        context="catalog"
        question={reviewToRowData(
          review({ version_id: null, version_number: null, archived_at: '2026-02-01T00:00:00Z' }),
        )}
      />,
    );
    expect(screen.getByText('#412')).toBeInTheDocument();
    expect(screen.getByText('Archiviert')).toBeInTheDocument();
  });
});
