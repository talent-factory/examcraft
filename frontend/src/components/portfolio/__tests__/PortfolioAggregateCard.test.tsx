/**
 * Grade and percentage of the aggregate card in the active UI language
 * (EXAMCRAFT-64). Uses the real i18next, because the global mock in
 * `setupTests.ts` is fixed to German.
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import i18n from '../../../i18n';
import type { PortfolioAssessmentDetail } from '../../../types/portfolio';
import { PortfolioAggregateCard } from '../PortfolioAggregateCard';

jest.unmock('react-i18next');

const assessment = {
  review_status: 'fully_reviewed',
  phase_results: [],
  grading_scheme_id: 3,
  overall_points_awarded: 2,
  overall_points_max: 3,
  overall_percentage: 66.7,
  overall_grade: '4.7',
} as unknown as PortfolioAssessmentDetail;

describe('PortfolioAggregateCard', () => {
  afterAll(async () => {
    await i18n.changeLanguage('de');
  });

  it.each([
    ['de', 'Note: 4,7', /66,7 %/],
    ['en', 'Grade: 4.7', /66\.7 %/],
    ['fr', 'Note : 4,7', /66,7 %/],
    ['it', 'Voto: 4,7', /66,7 %/],
  ])('zeigt Note und Prozentangabe in %s mit demselben Dezimalzeichen', async (lng, grade, percentage) => {
    await i18n.changeLanguage(lng);
    render(<PortfolioAggregateCard assessment={assessment} />);

    expect(screen.getByTestId('portfolio-aggregate-grade')).toHaveTextContent(grade);
    expect(screen.getByText(percentage)).toBeInTheDocument();
  });
});
