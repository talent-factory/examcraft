/**
 * `/unauthorized` in the real `AppWithAuth` route table (EXAMCRAFT-359).
 *
 * Uses the real `AuthProvider`; only the services and the page contents around
 * the guards are stubbed.
 */
import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { AppWithAuth, queryClient } from '../../../AppWithAuth';
import AuthService from '../../../services/AuthService';
import AdminService from '../../../services/AdminService';

jest.mock('../../../services/AuthService', () => ({
  __esModule: true,
  default: { getProfile: jest.fn(), getLoginUrl: jest.fn(), logout: jest.fn() },
}));
jest.mock('../../../services/AdminService', () => ({
  __esModule: true,
  default: { getUser: jest.fn(), impersonateUser: jest.fn(), endImpersonation: jest.fn() },
}));

jest.mock('../../../contexts/GenerationTasksContext', () => ({
  GenerationTasksProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
jest.mock('../../../components/GenerationTasksBar', () => () => null);
jest.mock('../../../components/help/HelpWidgetGate', () => () => null);
jest.mock('../../../pages/Dashboard', () => {
  const { Link } = jest.requireActual('react-router-dom');
  const { useAuth } = jest.requireActual('../../../contexts/AuthContext');
  return {
    Dashboard: () => (
      <>
        <div>dashboard</div>
        <div>{useAuth().user?.email}</div>
        <Link to="/admin">/admin</Link>
        <Link to="/auswertungen/klassen">/auswertungen/klassen</Link>
      </>
    ),
  };
});
jest.mock('../../../pages/Aktivitaeten', () => () => null);
jest.mock('../../../components/auth/LoginPage', () => ({ LoginPage: () => <div>login</div> }));
jest.mock('../../../components/layout', () => ({
  AppLayout: ({ children }: { children: React.ReactNode }) => (
    <div data-testid="app-layout">{children}</div>
  ),
}));

// The admin panel reduced to the user tab, with the real impersonation dialog.
jest.mock('../../../pages/Admin', () => ({
  Admin: () => {
    const { UserManagementPage } = jest.requireActual('../../admin/UserManagementPage');
    return <UserManagementPage />;
  },
}));
jest.mock('../../admin/UserList', () => ({
  UserList: ({ onImpersonateUser }: { onImpersonateUser: (id: number) => void }) => (
    <button onClick={() => onImpersonateUser(2)}>impersonate</button>
  ),
}));

const role = (name: string, permissions: string[]) => ({
  id: 1,
  name,
  display_name: name,
  permissions,
});
const DOZENT = {
  id: 2,
  email: 'dozent@example.com',
  is_superuser: false,
  roles: [role('dozent', ['create_questions'])],
};
const ADMIN = {
  id: 1,
  email: 'admin@example.com',
  is_superuser: false,
  roles: [role('admin', ['users:impersonate'])],
};

const getProfile = AuthService.getProfile as jest.Mock;

function renderAt(path: string) {
  window.history.pushState({}, '', path);
  return render(<AppWithAuth />);
}

// On a stalled CI runner, the real 1000 ms limit of waitFor and findBy can expire
// before the guard's redirect has rendered. With fake timers they advance the
// clock themselves and re-check after each step, so a stall does not use up the
// limit.
beforeEach(() => {
  jest.useFakeTimers();
  queryClient.clear();
  localStorage.clear();
  sessionStorage.clear();
  getProfile.mockReset().mockResolvedValue(DOZENT);
});

afterEach(() => {
  act(() => {
    jest.runOnlyPendingTimers();
  });
  jest.useRealTimers();
  jest.restoreAllMocks();
});

describe('/unauthorized', () => {
  it.each([
    ['PermissionGuard', '/auswertungen/klassen'],
    ['PermissionGuard', '/admin/integrations/moodle'],
    ['RoleGuard', '/admin'],
  ])('%s zeigt für %s die Seite «Zugriff verweigert» im App-Layout', async (_guard, path) => {
    renderAt(path);
    const page = await screen.findByTestId('unauthorized-page');
    expect(window.location.pathname).toBe('/unauthorized');
    expect(screen.getByTestId('app-layout')).toContainElement(page);
    expect(page).toHaveTextContent(path);
    expect(page).toHaveTextContent('dozent@example.com');
  });

  // `/admin` is also the link in the retention emails (EXAMCRAFT-419).
  it.each([
    ['mit manage_settings über eine eigene Rolle', false, [role('fristen', ['manage_settings'])]],
    ['mit der Rolle Admin', false, ADMIN.roles],
    ['als Superuser ohne Rolle', true, []],
  ])('öffnet /admin %s', async (_who, is_superuser, roles) => {
    getProfile.mockResolvedValue({ ...DOZENT, is_superuser, roles });
    renderAt('/admin');
    expect(await screen.findByRole('button', { name: 'impersonate' })).toBeInTheDocument();
    expect(window.location.pathname).toBe('/admin');
  });

  it('führt mit der zweiten Schaltfläche auf das Dashboard', async () => {
    renderAt('/admin');
    await screen.findByTestId('unauthorized-page');
    fireEvent.click(screen.getByRole('button', { name: 'Zum Dashboard' }));
    expect(await screen.findByText('dashboard')).toBeInTheDocument();
  });

  it('bietet ohne frühere Seite der App kein «Zurück» an', async () => {
    renderAt('/admin');
    await screen.findByTestId('unauthorized-page');
    expect(screen.queryByRole('button', { name: 'Zurück' })).not.toBeInTheDocument();
  });

  // Also fails when a guard redirects without `replace`: "back" would then hit
  // the forbidden page and bounce here again.
  it.each([['/admin'], ['/auswertungen/klassen']])(
    'führt mit «Zurück» auf die Seite vor %s',
    async (path) => {
      renderAt('/dashboard');
      fireEvent.click(await screen.findByRole('link', { name: path }));
      await screen.findByTestId('unauthorized-page');
      fireEvent.click(screen.getByRole('button', { name: 'Zurück' }));
      expect(await screen.findByText('dashboard')).toBeInTheDocument();
      expect(window.location.pathname).toBe('/dashboard');
    },
  );

  it('leitet beim direkten Aufruf ohne verweigerte Seite auf das Dashboard', async () => {
    renderAt('/unauthorized');
    expect(await screen.findByText('dashboard')).toBeInTheDocument();
    expect(window.location.pathname).toBe('/dashboard');
  });

  it('prüft die Seite neu, wenn der Benutzer wechselt', async () => {
    renderAt('/admin');
    await screen.findByTestId('unauthorized-page');

    // Another tab ended the impersonation: AuthContext reloads the profile.
    getProfile.mockResolvedValue(ADMIN);
    fireEvent(
      window,
      new StorageEvent('storage', { key: 'examcraft_impersonation_expires_at', newValue: null }),
    );

    expect(await screen.findByRole('button', { name: 'impersonate' })).toBeInTheDocument();
    expect(window.location.pathname).toBe('/admin');
  });

  // `from` stays in `history.state`, so a reload or "back" finds the old denial.
  it('prüft die Seite nach dem Neuladen neu', async () => {
    const { unmount } = renderAt('/admin');
    await screen.findByTestId('unauthorized-page');
    unmount();

    getProfile.mockResolvedValue({ ...DOZENT, roles: ADMIN.roles });
    render(<AppWithAuth />);

    expect(await screen.findByRole('button', { name: 'impersonate' })).toBeInTheDocument();
    expect(window.location.pathname).toBe('/admin');
  });

  it('bleibt nach dem Neuladen bei «Zugriff verweigert», wenn die Berechtigung weiter fehlt', async () => {
    const { unmount } = renderAt('/admin');
    await screen.findByTestId('unauthorized-page');
    unmount();

    render(<AppWithAuth />);

    expect(await screen.findByTestId('unauthorized-page')).toHaveTextContent('/admin');
    expect(window.location.pathname).toBe('/unauthorized');
  });

  it('prüft die Seite neu, wenn man im Browser zu ihr zurückkehrt', async () => {
    renderAt('/admin');
    await screen.findByTestId('unauthorized-page');
    fireEvent.click(screen.getByRole('button', { name: 'Zum Dashboard' }));
    await screen.findByText('dashboard');

    getProfile.mockResolvedValue(ADMIN);
    fireEvent(
      window,
      new StorageEvent('storage', { key: 'examcraft_impersonation_expires_at', newValue: null }),
    );
    // Go back only after the new user has rendered. Otherwise the page would
    // recheck because of the user change and not because of the back navigation.
    await screen.findByText(ADMIN.email);
    window.history.back();

    expect(await screen.findByRole('button', { name: 'impersonate' })).toBeInTheDocument();
    expect(window.location.pathname).toBe('/admin');
  });

  it('prüft die Seite neu, wenn derselbe Benutzer neue Rollen erhält', async () => {
    renderAt('/admin');
    await screen.findByTestId('unauthorized-page');

    getProfile.mockResolvedValue({ ...DOZENT, roles: ADMIN.roles });
    fireEvent(
      window,
      new StorageEvent('storage', { key: 'examcraft_impersonation_expires_at', newValue: null }),
    );

    expect(await screen.findByRole('button', { name: 'impersonate' })).toBeInTheDocument();
  });

  it('leitet ohne Session auf die Anmeldung', async () => {
    const { AppError } = jest.requireActual('../../../errors');
    getProfile.mockRejectedValue(new AppError('auth_unauthorized', 'x', 401));
    renderAt('/unauthorized');
    expect(await screen.findByText('login')).toBeInTheDocument();
  });

  // The user changes while RoleGuard still protects /admin: its redirect must
  // not win against the dialog's navigation to the dashboard.
  it('landet nach dem Start einer Impersonation auf dem Dashboard', async () => {
    getProfile.mockResolvedValueOnce(ADMIN);
    (AdminService.getUser as jest.Mock).mockResolvedValue(DOZENT);
    (AdminService.impersonateUser as jest.Mock).mockResolvedValue({ expires_in: 600 });

    renderAt('/admin');
    const replaceState = jest.spyOn(window.history, 'replaceState');
    fireEvent.click(await screen.findByRole('button', { name: 'impersonate' }));
    fireEvent.change(await screen.findByRole('textbox'), {
      target: { value: 'Support-Anfrage prüfen' },
    });
    fireEvent.click(document.querySelector('form button[type="submit"]') as HTMLElement);

    await waitFor(() => expect(window.location.pathname).not.toBe('/admin'));
    // Let a late guard redirect happen before looking at the final page.
    await act(async () => {
      jest.advanceTimersByTime(200);
    });
    expect(window.location.pathname).toBe('/dashboard');
    expect(screen.getByText('dashboard')).toBeInTheDocument();
    expect(replaceState.mock.calls.map(([, , url]) => String(url))).not.toContain('/unauthorized');
  });
});
