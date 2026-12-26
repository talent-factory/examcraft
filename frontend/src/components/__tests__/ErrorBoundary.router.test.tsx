/**
 * Render errors of a page in the real `AppWithAuth` with its data router
 * (EXAMCRAFT-353). Without a boundary inside the route, the router shows its
 * own error screen and nothing is reported.
 */
import React from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { AppWithAuth, queryClient } from '../../AppWithAuth';
import AuthService from '../../services/AuthService';
import { reportClientError } from '../../utils/errorReporting';

jest.mock('../../services/AuthService', () => ({
  __esModule: true,
  default: { getProfile: jest.fn(), getLoginUrl: jest.fn(), logout: jest.fn() },
}));
jest.mock('../../utils/errorReporting', () => ({
  ...jest.requireActual('../../utils/errorReporting'),
  reportClientError: jest.fn(),
}));
jest.mock('../../contexts/GenerationTasksContext', () => ({
  GenerationTasksProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
jest.mock('../GenerationTasksBar', () => () => null);
jest.mock('../help/HelpWidgetGate', () => () => null);
jest.mock('../layout', () => ({
  AppLayout: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
jest.mock('../../pages/Dashboard', () => {
  const { Link } = jest.requireActual('react-router-dom');
  return { Dashboard: () => <Link to="/aktivitaeten">open broken page</Link> };
});

let mockShouldThrow = true;
jest.mock('../../pages/Aktivitaeten', () => ({
  __esModule: true,
  default: function BrokenPage() {
    if (mockShouldThrow) {
      throw new Error('kaboom');
    }
    return <div>recovered</div>;
  },
}));

const mockReport = reportClientError as jest.Mock;
const originalEnvironment = process.env.REACT_APP_ENVIRONMENT;

function renderAt(path: string) {
  window.history.pushState({}, '', path);
  return render(<AppWithAuth />);
}

function expectReportedOnce() {
  expect(mockReport).toHaveBeenCalledTimes(1);
  expect(mockReport).toHaveBeenCalledWith(
    expect.objectContaining({
      message: 'kaboom',
      stack: expect.stringContaining('kaboom'),
      componentStack: expect.stringContaining('BrokenPage'),
    }),
  );
}

beforeEach(() => {
  // In `development` the error page shows the error message.
  process.env.REACT_APP_ENVIRONMENT = 'production';
  mockShouldThrow = true;
  queryClient.clear();
  mockReport.mockReset();
  (AuthService.getProfile as jest.Mock).mockReset().mockResolvedValue({
    id: 1,
    email: 'dozent@example.com',
    is_superuser: false,
    roles: [],
  });
  jest.spyOn(console, 'log').mockImplementation(() => {});
  // React logs caught render errors as well.
  jest.spyOn(console, 'error').mockImplementation(() => {});
});

afterEach(() => {
  jest.restoreAllMocks();
  if (originalEnvironment === undefined) {
    delete process.env.REACT_APP_ENVIRONMENT;
  } else {
    process.env.REACT_APP_ENVIRONMENT = originalEnvironment;
  }
});

describe('Renderfehler einer Seite im Data Router', () => {
  it('zeigt die übersetzte Fehlerseite ohne Fehlerdetails und meldet den Fehler einmal', async () => {
    renderAt('/aktivitaeten');

    expect(await screen.findByText('Ein Fehler ist aufgetreten')).toBeInTheDocument();
    expect(screen.queryByText(/Unexpected Application Error/)).not.toBeInTheDocument();
    expect(screen.queryByText(/kaboom/)).not.toBeInTheDocument();
    expectReportedOnce();
  });

  it('rendert die Seite mit «Erneut versuchen» neu', async () => {
    renderAt('/aktivitaeten');
    const retry = await screen.findByRole('button', { name: 'Erneut versuchen' });

    mockShouldThrow = false;
    fireEvent.click(retry);

    expect(await screen.findByText('recovered')).toBeInTheDocument();
  });

  it('meldet den Fehler auch nach einer Navigation nur einmal und erholt sich mit «Zurück»', async () => {
    renderAt('/dashboard');
    fireEvent.click(await screen.findByRole('link', { name: 'open broken page' }));
    expect(await screen.findByText('Ein Fehler ist aufgetreten')).toBeInTheDocument();
    expectReportedOnce();

    act(() => window.history.back());

    expect(await screen.findByRole('link', { name: 'open broken page' })).toBeInTheDocument();
    expect(screen.queryByText('Ein Fehler ist aufgetreten')).not.toBeInTheDocument();
    expect(mockReport).toHaveBeenCalledTimes(1);
  });
});
