import React from 'react';
import { render, screen, waitFor, fireEvent, within } from '@testing-library/react';
import '@testing-library/jest-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import CompetencyCoverageDialog from '../CompetencyCoverageDialog';
import { competencyFrameworksApi } from '../../../api/competencyFrameworksApi';
import type { CompetencyFramework } from '../../../types/competencyFramework';

jest.mock('../../../api/competencyFrameworksApi', () => ({
  competencyFrameworksApi: { getCoverage: jest.fn() },
}));

const framework = { id: 7, name: 'Modul B', competencies: [] } as unknown as CompetencyFramework;
const dist = (total: number, ln1 = 0) => ({
  total,
  by_ln: { '1': ln1, '2': 0, '3': 0, '4': 0 },
  unspecified: total - ln1,
});

const renderDialog = () =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <CompetencyCoverageDialog framework={framework} onClose={jest.fn()} />
    </QueryClientProvider>
  );

const response = (status: 'approved' | 'all') => ({
  framework_id: 7,
  status,
  total: 2,
  competencies: [
    { id: 1, code: 'B1', title: 'kommunizieren', position: 0, ...dist(2, 2) },
    { id: 2, code: 'B2', title: 'argumentieren', position: 1, ...dist(0) },
  ],
  unassigned: dist(0),
});

beforeEach(() => {
  (competencyFrameworksApi.getCoverage as jest.Mock).mockImplementation((_id, status) =>
    Promise.resolve(response(status))
  );
});

it('zeigt pro HK eine Zeile und die Zeile ohne Zuordnung', async () => {
  renderDialog();
  expect(await screen.findByText('B1 kommunizieren')).toBeInTheDocument();
  expect(screen.getByText('B2 argumentieren')).toBeInTheDocument();
  expect(screen.getByText('Ohne HK-Zuordnung (alle Rahmen)')).toBeInTheDocument();
  expect(competencyFrameworksApi.getCoverage).toHaveBeenCalledWith(7, 'approved');
});

it('lädt beim Umschalten die Sicht «alle» nach', async () => {
  renderDialog();
  await screen.findByText('B1 kommunizieren');
  fireEvent.click(screen.getByRole('button', { name: 'Alle aktiven Fragen' }));
  await waitFor(() => expect(competencyFrameworksApi.getCoverage).toHaveBeenCalledWith(7, 'all'));
});

it('zeigt eine Fehlermeldung, wenn das Laden scheitert', async () => {
  (competencyFrameworksApi.getCoverage as jest.Mock).mockRejectedValue(new Error('x'));
  renderDialog();
  expect(await screen.findByText('Abdeckung konnte nicht geladen werden.')).toBeInTheDocument();
});

it('zeigt die Zählwerte in der richtigen LN-Spalte', async () => {
  renderDialog();
  const row = (await screen.findByText('B1 kommunizieren')).closest('tr') as HTMLElement;
  const cells = within(row).getAllByRole('cell').map((c) => c.textContent);
  // HK, LN 1..4, LN ?, Total
  expect(cells).toEqual(['B1 kommunizieren', '2', '0', '0', '0', '0', '2']);
});

it('zeigt einen Hinweis, wenn der Rahmen keine HK enthält', async () => {
  (competencyFrameworksApi.getCoverage as jest.Mock).mockResolvedValue({
    ...response('approved'),
    competencies: [],
  });
  renderDialog();
  expect(
    await screen.findByText('Dieser Rahmen enthält keine Handlungskompetenzen.')
  ).toBeInTheDocument();
});
