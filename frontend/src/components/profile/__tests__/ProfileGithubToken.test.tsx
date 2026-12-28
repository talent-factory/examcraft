/**
 * GitHub token section of the profile page (EXAMCRAFT-70): status, replace,
 * delete, and that nothing is requested where the endpoint cannot answer.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ProfileGithubToken } from '../ProfileGithubToken';
import { ProfilePage } from '../ProfilePage';
import { portfolioApi } from '../../../api/portfolioApi';
import { AppError } from '../../../errors';

let mockCanManage = true;
let mockFullDeployment = true;
let mockUserId = 1;

jest.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({
    user: { id: mockUserId },
    hasPermission: (p: string) => mockCanManage && p === 'portfolio_assessments:manage',
  }),
}));

jest.mock('../ProfileView', () => ({ ProfileView: () => null }));
jest.mock('../ProfileEdit', () => ({ ProfileEdit: () => null }));

jest.mock('../../../utils/deploymentMode', () => ({
  isFullDeployment: () => mockFullDeployment,
}));

jest.mock('../../../hooks/useFeatures', () => ({
  useFeatures: () => ({ tier: 'free', isLoading: false }),
}));

jest.mock('../../../api/portfolioApi', () => ({
  portfolioApi: {
    getGithubCredentialStatus: jest.fn(),
    setGithubCredential: jest.fn(),
    deleteGithubCredential: jest.fn(),
  },
}));

const api = portfolioApi as jest.Mocked<typeof portfolioApi>;

function newClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 5 * 60 * 1000 } },
  });
}

function renderSection(path = '/profile', client = newClient(), element = <ProfileGithubToken />) {
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        {element}
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const status = () => screen.findByTestId('profile-github-token-status');

function saveToken(value: string) {
  fireEvent.change(screen.getByTestId('portfolio-github-token-input'), { target: { value } });
  fireEvent.click(screen.getByRole('button', { name: 'Token speichern' }));
}

beforeEach(() => {
  jest.resetAllMocks();
  mockCanManage = true;
  mockFullDeployment = true;
  mockUserId = 1;
  api.getGithubCredentialStatus.mockResolvedValue({ configured: true });
});

describe('ProfileGithubToken', () => {
  it('zeigt im Core-Deployment nichts und fragt nichts ab', () => {
    mockFullDeployment = false;
    renderSection();
    expect(screen.queryByTestId('profile-github-token')).not.toBeInTheDocument();
    expect(api.getGithubCredentialStatus).not.toHaveBeenCalled();
  });

  it('lässt ohne Berechtigung einen hinterlegten Token löschen, aber nicht ersetzen', async () => {
    mockCanManage = false;
    api.deleteGithubCredential.mockResolvedValue(undefined);
    renderSection();
    expect(await status()).toHaveTextContent(/^Hinterlegt$/);
    expect(screen.queryByTestId('portfolio-github-token-form')).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId('profile-github-token-delete'));
    fireEvent.click(screen.getByTestId('profile-github-token-delete-confirm'));
    await waitFor(() =>
      expect(screen.getByTestId('profile-github-token-status')).toHaveTextContent('Nicht hinterlegt'),
    );
  });

  it.each([
    ['ohne Token', () => Promise.resolve({ configured: false })],
    ['bei einem Ladefehler', () => Promise.reject(new AppError('network'))],
  ])('zeigt ohne Berechtigung %s nichts', async (_case, answer) => {
    mockCanManage = false;
    api.getGithubCredentialStatus.mockImplementation(answer);
    renderSection();
    await waitFor(() => expect(api.getGithubCredentialStatus).toHaveBeenCalledTimes(1));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(screen.queryByTestId('profile-github-token')).not.toBeInTheDocument();
  });

  it('meldet, dass das Löschen während einer Impersonation gesperrt ist', async () => {
    api.deleteGithubCredential.mockRejectedValue(
      new AppError('impersonation_action_locked', 'x', 403),
    );
    renderSection();
    await status();
    fireEvent.click(screen.getByTestId('profile-github-token-delete'));
    fireEvent.click(screen.getByTestId('profile-github-token-delete-confirm'));
    expect(await screen.findByText(/während einer aktiven Impersonation-Sitzung gesperrt/)).toBeInTheDocument();
  });

  it('speichert ohne hinterlegten Token einen neuen und leert das Feld', async () => {
    api.getGithubCredentialStatus.mockResolvedValue({ configured: false });
    api.setGithubCredential.mockResolvedValue(undefined);
    renderSection();

    expect(await status()).toHaveTextContent('Nicht hinterlegt');
    expect(screen.queryByTestId('profile-github-token-delete')).not.toBeInTheDocument();

    saveToken(' dummy-token ');
    await waitFor(() => expect(screen.getByTestId('profile-github-token-status')).toHaveTextContent(/^Hinterlegt$/));
    expect(api.setGithubCredential).toHaveBeenCalledWith('dummy-token');
    expect(screen.getByTestId('portfolio-github-token-input')).toHaveValue('');
    expect(screen.getByText('Der Token ist gespeichert.')).toBeInTheDocument();
  });

  it('ersetzt einen hinterlegten Token; die Eingabe ist verdeckt', async () => {
    api.setGithubCredential.mockResolvedValue(undefined);
    renderSection();
    expect(await status()).toHaveTextContent(/^Hinterlegt$/);
    expect(screen.getByText('Ein neuer Token ersetzt den gespeicherten.')).toBeInTheDocument();
    expect(screen.getByTestId('portfolio-github-token-input')).toHaveAttribute('type', 'password');

    saveToken('dummy-token-2');
    expect(await screen.findByText('Der Token ist gespeichert.')).toBeInTheDocument();
    expect(api.setGithubCredential).toHaveBeenCalledWith('dummy-token-2');
  });

  it('löscht erst nach Bestätigung, auch im Free-Tarif', async () => {
    api.deleteGithubCredential.mockResolvedValue(undefined);
    renderSection();
    await status();

    fireEvent.click(screen.getByTestId('profile-github-token-delete'));
    expect(screen.getByText(/Bei GitHub bleibt der Token gültig/)).toBeInTheDocument();
    expect(api.deleteGithubCredential).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId('profile-github-token-delete-confirm'));
    await waitFor(() =>
      expect(screen.getByTestId('profile-github-token-status')).toHaveTextContent('Nicht hinterlegt'),
    );
    expect(api.deleteGithubCredential).toHaveBeenCalledTimes(1);
  });

  it('löscht beim Abbrechen nicht', async () => {
    renderSection();
    await status();
    fireEvent.click(screen.getByTestId('profile-github-token-delete'));
    fireEvent.click(screen.getByRole('button', { name: 'Abbrechen' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(api.deleteGithubCredential).not.toHaveBeenCalled();
  });

  it('meldet einen Fehler beim Löschen und lädt den Status neu', async () => {
    api.deleteGithubCredential.mockRejectedValue(
      new AppError('portfolio_assessment_github_credential_delete_failed'),
    );
    renderSection();
    await status();
    fireEvent.click(screen.getByTestId('profile-github-token-delete'));
    fireEvent.click(screen.getByTestId('profile-github-token-delete-confirm'));
    expect(
      await screen.findByText('Der GitHub-Token konnte nicht gelöscht werden.'),
    ).toBeInTheDocument();
    await waitFor(() => expect(api.getGithubCredentialStatus).toHaveBeenCalledTimes(2));
    await waitFor(() =>
      expect(screen.getByTestId('profile-github-token-delete-confirm')).toBeEnabled(),
    );
    // Let a closing transition finish, if there wrongly is one.
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(screen.getByText('Der GitHub-Token konnte nicht gelöscht werden.')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Abbrechen' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    fireEvent.click(screen.getByTestId('profile-github-token-delete'));
    expect(
      screen.queryByText('Der GitHub-Token konnte nicht gelöscht werden.'),
    ).not.toBeInTheDocument();
  });

  it('schliesst den Dialog, wenn der Token trotz Fehlermeldung gelöscht ist', async () => {
    api.getGithubCredentialStatus
      .mockResolvedValueOnce({ configured: true })
      .mockResolvedValue({ configured: false });
    api.deleteGithubCredential.mockRejectedValue(new AppError('network'));
    renderSection();
    await status();
    fireEvent.click(screen.getByTestId('profile-github-token-delete'));
    fireEvent.click(screen.getByTestId('profile-github-token-delete-confirm'));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(screen.getByTestId('profile-github-token-status')).toHaveTextContent('Nicht hinterlegt');
  });

  it('nimmt die Erfolgsmeldung zurück, wenn das nächste Speichern scheitert', async () => {
    api.setGithubCredential
      .mockResolvedValueOnce(undefined)
      .mockRejectedValue(new AppError('portfolio_assessment_github_credential_save_failed'));
    renderSection();
    await status();
    saveToken('dummy-token');
    expect(await screen.findByText('Der Token ist gespeichert.')).toBeInTheDocument();
    saveToken('dummy-token-2');
    expect(
      await screen.findByText('Der GitHub-Token konnte nicht gespeichert werden.'),
    ).toBeInTheDocument();
    expect(screen.queryByText('Der Token ist gespeichert.')).not.toBeInTheDocument();
  });

  it('räumt nach dem Löschen Dialog und Erfolgsmeldung weg', async () => {
    api.setGithubCredential.mockResolvedValue(undefined);
    api.deleteGithubCredential.mockResolvedValue(undefined);
    renderSection();
    await status();
    saveToken('dummy-token');
    await screen.findByText('Der Token ist gespeichert.');
    fireEvent.click(screen.getByTestId('profile-github-token-delete'));
    fireEvent.click(screen.getByTestId('profile-github-token-delete-confirm'));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(screen.queryByText('Der Token ist gespeichert.')).not.toBeInTheDocument();
  });

  it('lässt eine verspätete Statusantwort das Löschen nicht überschreiben', async () => {
    const client = newClient();
    client.setQueryData(['portfolioGithubCredential', 1], { configured: true });
    let answerLate: (value: { configured: boolean }) => void = () => undefined;
    api.getGithubCredentialStatus.mockImplementation(
      () => new Promise((resolve) => { answerLate = resolve; }),
    );
    api.deleteGithubCredential.mockResolvedValue(undefined);
    renderSection('/profile', client);
    // Cached, but still reloaded.
    expect(api.getGithubCredentialStatus).toHaveBeenCalledTimes(1);

    fireEvent.click(await screen.findByTestId('profile-github-token-delete'));
    fireEvent.click(screen.getByTestId('profile-github-token-delete-confirm'));
    await waitFor(() =>
      expect(screen.getByTestId('profile-github-token-status')).toHaveTextContent('Nicht hinterlegt'),
    );
    answerLate({ configured: true });
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(screen.getByTestId('profile-github-token-status')).toHaveTextContent('Nicht hinterlegt');
  });

  it('zeigt nach einem Benutzerwechsel nicht den Status der vorigen Person', async () => {
    const client = newClient();
    client.setQueryData(['portfolioGithubCredential', 1], { configured: true });
    mockUserId = 2;
    api.getGithubCredentialStatus.mockReturnValue(new Promise(() => undefined));
    renderSection('/profile', client);
    expect(screen.getByRole('progressbar', { name: 'Status wird geladen' })).toBeInTheDocument();
    expect(screen.queryByTestId('profile-github-token-status')).not.toBeInTheDocument();
  });

  it('verwirft Eingabe, Dialog und Meldung, wenn der Benutzer bei offener Seite wechselt', async () => {
    api.setGithubCredential.mockResolvedValue(undefined);
    const client = newClient();
    const tree = () => (
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ProfileGithubToken />
        </MemoryRouter>
      </QueryClientProvider>
    );
    const { rerender } = render(tree());
    await status();
    saveToken('dummy-token');
    await screen.findByText('Der Token ist gespeichert.');
    fireEvent.change(screen.getByTestId('portfolio-github-token-input'), {
      target: { value: 'dummy-token-2' },
    });
    fireEvent.click(screen.getByTestId('profile-github-token-delete'));
    expect(screen.getByRole('dialog')).toBeInTheDocument();

    mockUserId = 2;
    rerender(tree());
    expect(await status()).toHaveTextContent(/^Hinterlegt$/);
    expect(screen.getByTestId('portfolio-github-token-input')).toHaveValue('');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.queryByText('Der Token ist gespeichert.')).not.toBeInTheDocument();
  });

  it('behält Eingabe und Fehler, wenn Laden und Speichern scheitern', async () => {
    const loadError = new AppError('portfolio_assessment_github_credential_load_failed');
    // The reload takes a moment, as over a real network: the form must survive it.
    api.getGithubCredentialStatus
      .mockRejectedValueOnce(loadError)
      .mockImplementation(
        () => new Promise((_, reject) => { setTimeout(() => reject(loadError), 100); }),
      );
    api.setGithubCredential.mockRejectedValue(
      new AppError('portfolio_assessment_github_credential_save_failed'),
    );
    renderSection();
    await screen.findByTestId('portfolio-github-token-input');
    saveToken('dummy-token');
    const loadErrorText = 'Der Status des GitHub-Tokens konnte nicht geladen werden.';
    const expectFormKept = () => {
      expect(
        screen.getByText('Der GitHub-Token konnte nicht gespeichert werden.'),
      ).toBeInTheDocument();
      expect(screen.getByTestId('portfolio-github-token-input')).toHaveValue('dummy-token');
    };
    // The load error is gone while the reload runs and back once it failed too.
    await waitFor(() => expect(screen.queryByText(loadErrorText)).not.toBeInTheDocument());
    expectFormKept();
    await screen.findByText(loadErrorText);
    expectFormKept();
  });

  it('steht auf der Profilseite', async () => {
    renderSection('/profile', newClient(), <ProfilePage />);
    expect(await status()).toBeInTheDocument();
  });

  it('meldet einen Fehler beim Speichern und behält den Status', async () => {
    api.getGithubCredentialStatus.mockResolvedValue({ configured: false });
    api.setGithubCredential.mockRejectedValue(
      new AppError('portfolio_assessment_github_credential_save_failed'),
    );
    renderSection();
    await status();
    saveToken('dummy-token');
    expect(
      await screen.findByText('Der GitHub-Token konnte nicht gespeichert werden.'),
    ).toBeInTheDocument();
    expect(screen.getByTestId('profile-github-token-status')).toHaveTextContent('Nicht hinterlegt');
    await waitFor(() => expect(api.getGithubCredentialStatus).toHaveBeenCalledTimes(2));
  });

  it('zeigt eine Tier-Ablehnung beim Speichern als Upgrade-Hinweis', async () => {
    api.setGithubCredential.mockRejectedValue(
      new AppError('portfolio_assessment_tier_insufficient', 'x', 403),
    );
    renderSection();
    await status();
    saveToken('dummy-token');
    expect(await screen.findByText('Benötigter Tarif')).toBeInTheDocument();
  });

  it('behauptet bei einem Ladefehler keinen Status und lädt auf Wunsch neu', async () => {
    api.getGithubCredentialStatus
      .mockRejectedValueOnce(new AppError('portfolio_assessment_github_credential_load_failed'))
      .mockResolvedValue({ configured: true });
    renderSection();
    expect(
      await screen.findByText('Der Status des GitHub-Tokens konnte nicht geladen werden.'),
    ).toBeInTheDocument();
    expect(screen.queryByTestId('profile-github-token-status')).not.toBeInTheDocument();
    expect(
      screen.getByText('Ein neuer Token ersetzt einen allfällig gespeicherten.'),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Erneut versuchen' }));
    expect(await status()).toHaveTextContent(/^Hinterlegt$/);
  });

  describe('Anker', () => {
    const original = Element.prototype.scrollIntoView;
    afterEach(() => {
      Element.prototype.scrollIntoView = original;
    });

    it.each([
      ['/profile#github-token', 1],
      ['/profile', 0],
    ])('scrollt bei %s %d-mal zum Abschnitt', async (path, calls) => {
      const scroll = jest.fn();
      Element.prototype.scrollIntoView = scroll;
      renderSection(path);
      await status();
      expect(scroll).toHaveBeenCalledTimes(calls);
    });
  });
});
