import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { portfolioApi } from '../../../api/portfolioApi';
import { AppError } from '../../../errors';
import type { PortfolioAssessmentDetail } from '../../../types/portfolio';
import { PortfolioTransferControl } from '../PortfolioTransferControl';

const mockNavigate = jest.fn();
jest.mock('react-router-dom', () => ({
  ...jest.requireActual('react-router-dom'),
  useNavigate: () => mockNavigate,
}));
jest.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({ user: { id: 1 }, hasPermission: () => true }),
}));
jest.mock('../../../api/portfolioApi', () => ({
  portfolioApi: { listTransferTargets: jest.fn(), transferAssessment: jest.fn() },
}));

const api = portfolioApi as jest.Mocked<typeof portfolioApi>;
const assessment = { id: 'a-1', created_by: 1 } as PortfolioAssessmentDetail;

function renderControl() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <PortfolioTransferControl assessment={assessment} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.resetAllMocks();
  api.listTransferTargets.mockResolvedValue({ items: [{ id: 5, name: 'Vera Vertretung' }] });
});

it('überträgt an die gewählte Lehrperson und kehrt zur Liste zurück', async () => {
  api.transferAssessment.mockResolvedValue({ id: 'a-1', created_by: 5 });
  renderControl();

  fireEvent.click(screen.getByTestId('portfolio-transfer-open'));
  expect(screen.getByTestId('portfolio-transfer-confirm')).toBeDisabled();
  await waitFor(() => expect(api.listTransferTargets).toHaveBeenCalled());
  const combo = await screen.findByRole('combobox');
  await waitFor(() => expect(combo).not.toHaveAttribute('aria-disabled', 'true'));
  fireEvent.mouseDown(combo);
  fireEvent.click(within(await screen.findByRole('listbox')).getByText('Vera Vertretung'));
  fireEvent.click(screen.getByTestId('portfolio-transfer-confirm'));

  await waitFor(() => expect(api.transferAssessment).toHaveBeenCalledWith('a-1', 5));
  await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith('/portfolio'));
});

it('zeigt den übersetzten Fehler und bleibt im Dialog', async () => {
  api.transferAssessment.mockRejectedValue(
    new AppError('portfolio_assessment_transfer_target_invalid', 'x', 422),
  );
  renderControl();

  fireEvent.click(screen.getByTestId('portfolio-transfer-open'));
  await waitFor(() => expect(api.listTransferTargets).toHaveBeenCalled());
  const combo = await screen.findByRole('combobox');
  await waitFor(() => expect(combo).not.toHaveAttribute('aria-disabled', 'true'));
  fireEvent.mouseDown(combo);
  fireEvent.click(within(await screen.findByRole('listbox')).getByText('Vera Vertretung'));
  fireEvent.click(screen.getByTestId('portfolio-transfer-confirm'));

  expect(await screen.findByText(/derselben Institution/)).toBeInTheDocument();
  expect(mockNavigate).not.toHaveBeenCalled();
});
