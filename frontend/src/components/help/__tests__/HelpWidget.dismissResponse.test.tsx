import React from 'react';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import '@testing-library/jest-dom';
import { ThemeProvider, createTheme } from '@mui/material/styles';
import { MemoryRouter, useNavigate } from 'react-router-dom';
import HelpWidget from '../HelpWidget';

/**
 * "Nicht mehr anzeigen" against the real hook and the real HelpService; only
 * `fetch` is stubbed. The other suites mock `dismissHint` and therefore never
 * saw that its 204 was parsed as JSON (EXAMCRAFT-374).
 */
jest.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 1, roles: [{ name: 'teacher' }], institution: null },
    isAuthenticated: true,
    hasRole: (role: string) => role === 'teacher',
    hasPermission: () => true,
  }),
}));

const respond = (status: number, body: string | null) => new Response(body, { status });

const noContent = () => respond(204, null);

const HINTS: Record<string, { i18n_key: string; hint_id: number }> = {
  documents: { i18n_key: 'help.hints.documents', hint_id: 7 },
  'exams/compose': { i18n_key: 'help.hints.examsCompose', hint_id: 6 },
};

const originalFetch = global.fetch;
let dismissResponse: Promise<Response>;
/** Resolves once the hint of `/exams/compose` may be delivered. */
let composeHintReady: Promise<void>;
let navigate: (route: string) => void;

const NavigationProbe = () => {
  navigate = useNavigate();
  return null;
};

const openExpandedHint = async () => {
  render(
    <MemoryRouter initialEntries={['/documents']}>
      <ThemeProvider theme={createTheme()}>
        <NavigationProbe />
        <HelpWidget />
      </ThemeProvider>
    </MemoryRouter>
  );
  fireEvent.click(screen.getByRole('button', { name: /hilfe/i }));
  fireEvent.click(await screen.findByTestId('help-context-hint-toggle'));
};

/** The button hides while the panel is open; the panel itself stays mounted. */
const expectPanelOpen = () => expect(screen.getByTestId('help-fab')).not.toBeVisible();
const expectPanelClosed = () => expect(screen.getByTestId('help-fab')).toBeVisible();

const deferred = <T,>() => {
  let resolve: (value: T) => void = () => {};
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
};

const dismissPermanently = () =>
  fireEvent.click(screen.getByRole('button', { name: /nicht mehr anzeigen/i }));

beforeEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  composeHintReady = Promise.resolve();
  jest.spyOn(console, 'warn').mockImplementation(() => {});
  global.fetch = jest.fn(async (url: string) => {
    if (url.endsWith('/help/context/dismiss')) return dismissResponse;
    if (url.endsWith('/help/status')) {
      return respond(
        200,
        JSON.stringify({ modes: { onboarding: true, context: true, chat: false } })
      );
    }
    if (url.endsWith('/help/onboarding/status')) {
      return respond(
        200,
        JSON.stringify({
          role: 'teacher',
          current_step: 8,
          completed_steps: [0, 1, 2, 3, 4, 5, 6, 7],
          skipped_steps: [],
          completed: true,
          track_progress: {},
        })
      );
    }
    const route = url.split('/help/context/')[1];
    if (route === 'exams/compose') await composeHintReady;
    if (route) return respond(200, JSON.stringify(HINTS[route]));
    return respond(404, '{}');
  }) as unknown as typeof fetch;
});

afterEach(() => {
  global.fetch = originalFetch;
  jest.restoreAllMocks();
});

it('treats the empty 204 as success and removes the hint without an error', async () => {
  dismissResponse = Promise.resolve(noContent());
  await openExpandedHint();
  expectPanelOpen();
  dismissPermanently();

  await waitFor(() => expect(screen.queryByTestId('help-context-hint')).not.toBeInTheDocument());
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  // Without the chat the panel has nothing else to offer here and closes.
  expectPanelClosed();
});

it('still reports a real API error and keeps the hint', async () => {
  dismissResponse = Promise.resolve(respond(500, '{}'));
  await openExpandedHint();
  dismissPermanently();

  expect(await screen.findByRole('alert')).toHaveTextContent(
    'Der Hinweis konnte nicht ausgeblendet werden.'
  );
  expect(screen.getByTestId('help-context-hint')).toBeInTheDocument();
});

it('a late response leaves the next page’s hint and the open panel alone', async () => {
  const dismiss = deferred<Response>();
  dismissResponse = dismiss.promise;
  await openExpandedHint();
  dismissPermanently();

  act(() => navigate('/exams/compose'));
  expect(await screen.findByText(/Hier erscheinen nur geprüfte Fragen/)).toBeVisible();

  await act(async () => dismiss.resolve(noContent()));

  // The dismissed hint is recorded, so the late response has been handled.
  await waitFor(() =>
    expect(sessionStorage.getItem('ec_help_hints_acknowledged')).toBe('[7]')
  );
  expect(screen.getByText(/Hier erscheinen nur geprüfte Fragen/)).toBeVisible();
  expectPanelOpen();

  // Back on the first page the dismissed hint stays away.
  act(() => navigate('/documents'));
  await waitFor(() => expect(screen.queryByTestId('help-context-hint')).not.toBeInTheDocument());
});

it('keeps the panel open when the response arrives before the next page’s hint', async () => {
  const dismiss = deferred<Response>();
  const composeHint = deferred<void>();
  dismissResponse = dismiss.promise;
  composeHintReady = composeHint.promise;
  await openExpandedHint();
  dismissPermanently();

  act(() => navigate('/exams/compose'));
  // The old hint is gone at once, so it cannot be dismissed from the new page.
  expect(screen.queryByTestId('help-context-hint')).not.toBeInTheDocument();
  await act(async () => dismiss.resolve(noContent()));
  await waitFor(() =>
    expect(sessionStorage.getItem('ec_help_hints_acknowledged')).toBe('[7]')
  );
  expectPanelOpen();

  await act(async () => composeHint.resolve());
  expect(await screen.findByText(/Hier erscheinen nur geprüfte Fragen/)).toBeVisible();
  expectPanelOpen();
});
