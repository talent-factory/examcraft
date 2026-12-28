/**
 * Sidebar Component Tests (grouped, collapsible sidebar — TF-372)
 */

import React from 'react';
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { Sidebar } from '../Sidebar';
import { requestSidebarNavReveal } from '../sidebarNavReveal';
import { AuthProvider } from '../../../contexts/AuthContext';

// Mock apiClient (uses axios ESM which Jest cannot transform)
jest.mock('../../../api/apiClient', () => ({
  setTokenRefreshCallback: jest.fn(),
  setLogoutCallback: jest.fn(),
  setAdoptStoredTokensCallback: jest.fn(),
  setupFetchInterceptor: jest.fn(),
  apiClient: { interceptors: { request: { use: jest.fn() }, response: { use: jest.fn() } } },
}));

// AuthProvider loads the profile on mount. Unmocked, that is a real request to
// localhost:8000: if something accepts the connection there without answering,
// the open sockets keep the Jest process alive after the last test. The promise
// stays pending because these tests do not depend on the signed-in user.
jest.mock('../../../services/AuthService', () => ({
  __esModule: true,
  default: { getProfile: jest.fn(() => new Promise(() => {})) },
}));

// Mock useRoleBasedNavigation — overridable per test via mockReturnValue.
const mockUseRoleBasedNavigation = jest.fn();
jest.mock('../../../hooks/useRoleBasedNavigation', () => ({
  useRoleBasedNavigation: () => mockUseRoleBasedNavigation(),
}));

const overviewItems = [
  { label: 'Dashboard', path: '/dashboard', icon: '📊' },
  { label: 'Aktivitäten', path: '/aktivitaeten', icon: '🔔' },
];
const adminItems = [{ label: 'Admin', path: '/admin', icon: '⚙️' }];

const defaultGroups = [
  { id: 'overview', label: 'Überblick', items: overviewItems },
  { id: 'administration', label: 'Administration', items: adminItems },
];

const setNavigation = (groups: typeof defaultGroups) => {
  mockUseRoleBasedNavigation.mockReturnValue({
    navigationGroups: groups,
    navigationItems: groups.flatMap((g) => g.items),
  });
};

beforeEach(() => {
  window.localStorage.clear();
  setNavigation(defaultGroups);
});

const renderAt = (
  pathname: string,
  isOpen = true,
  onToggle?: (isOpen: boolean) => void
) =>
  render(
    <MemoryRouter initialEntries={[pathname]}>
      <AuthProvider>
        <Sidebar isOpen={isOpen} onToggle={onToggle} />
      </AuthProvider>
    </MemoryRouter>
  );

describe('Sidebar Component — groups', () => {
  it('renders the group headers', () => {
    renderAt('/dashboard');

    expect(screen.getByTestId('nav-group-overview')).toBeInTheDocument();
    expect(screen.getByTestId('nav-group-administration')).toBeInTheDocument();
  });

  it('opens only the active route group on load, others collapsed', () => {
    renderAt('/dashboard');

    // Active group (overview) is expanded → its items are visible.
    expect(screen.getByText('Dashboard')).toBeInTheDocument();
    expect(screen.getByText('Aktivitäten')).toBeInTheDocument();
    // Non-active group (administration) is collapsed → item hidden.
    expect(screen.queryByText('Admin')).not.toBeInTheDocument();
  });

  it('toggles a group open and closed via its header', () => {
    renderAt('/dashboard');

    expect(screen.queryByText('Admin')).not.toBeInTheDocument();

    // Open administration.
    fireEvent.click(screen.getByTestId('nav-group-administration'));
    expect(screen.getByText('Admin')).toBeInTheDocument();

    // Collapse the active overview group.
    fireEvent.click(screen.getByTestId('nav-group-overview'));
    expect(screen.queryByText('Dashboard')).not.toBeInTheDocument();
  });

  it('keeps the active group expanded even when persisted state collapsed it', () => {
    // Persist a state where overview is NOT expanded; the active route's group
    // must still open so the current item stays visible.
    window.localStorage.setItem(
      'examcraft.sidebar.expandedGroups',
      JSON.stringify(['administration'])
    );

    renderAt('/dashboard');

    expect(screen.getByText('Dashboard')).toBeInTheDocument(); // active → forced open
    expect(screen.getByText('Admin')).toBeInTheDocument(); // restored from storage
  });

  it('persists the expanded set and restores it on remount', () => {
    const { unmount } = renderAt('/dashboard');

    // Open administration, then unmount.
    fireEvent.click(screen.getByTestId('nav-group-administration'));
    expect(screen.getByText('Admin')).toBeInTheDocument();
    unmount();

    // Storage should now hold both groups.
    const stored = JSON.parse(
      window.localStorage.getItem('examcraft.sidebar.expandedGroups') || '[]'
    );
    expect(stored).toEqual(expect.arrayContaining(['overview', 'administration']));

    // Fresh mount restores the administration group as open.
    renderAt('/dashboard');
    expect(screen.getByText('Admin')).toBeInTheDocument();
  });

  it('falls back to the active group when stored state is corrupt JSON', () => {
    // Corrupt payload must not throw — the active route's group stays open.
    window.localStorage.setItem('examcraft.sidebar.expandedGroups', '{not json');

    expect(() => renderAt('/dashboard')).not.toThrow();
    expect(screen.getByText('Dashboard')).toBeInTheDocument();
  });

  it('ignores a wrong-shaped stored value and opens only the active group', () => {
    // Non-string-array payloads reset cleanly to the default instead of
    // partially restoring.
    window.localStorage.setItem(
      'examcraft.sidebar.expandedGroups',
      JSON.stringify([1, 2, 3])
    );

    renderAt('/dashboard');
    expect(screen.getByText('Dashboard')).toBeInTheDocument(); // active → open
    expect(screen.queryByText('Admin')).not.toBeInTheDocument(); // garbage ignored
  });

  it('force-opens the active group additively, without collapsing a restored one', () => {
    // Persisted: overview open. The active route lives in a different,
    // collapsed group → both end up open simultaneously (additive, no accordion).
    window.localStorage.setItem(
      'examcraft.sidebar.expandedGroups',
      JSON.stringify(['overview'])
    );

    renderAt('/admin');
    expect(screen.getByText('Dashboard')).toBeInTheDocument(); // restored, still open
    expect(screen.getByText('Admin')).toBeInTheDocument(); // active → force-opened
  });

  describe('external reveal requests (TF-604)', () => {
    it('expands the group owning the requested route', () => {
      renderAt('/dashboard');
      expect(screen.queryByText('Admin')).not.toBeInTheDocument();

      act(() => requestSidebarNavReveal('/admin'));

      // The link must now be in the DOM so the onboarding tour can highlight it.
      expect(screen.getByTestId('nav-admin')).toBeInTheDocument();
    });

    it('leaves already-open groups untouched for an unknown route', () => {
      renderAt('/dashboard');
      // Pre-open a non-active group by hand so the no-op is proven against
      // arbitrary existing state, not just the fixture's own default (review
      // fix: the previous version only checked the state the component
      // happens to initialize into, which a routing bug could satisfy by
      // accident).
      fireEvent.click(screen.getByTestId('nav-group-administration'));
      expect(screen.getByText('Admin')).toBeInTheDocument();

      act(() => requestSidebarNavReveal('/does-not-exist'));

      expect(screen.getByText('Dashboard')).toBeInTheDocument();
      expect(screen.getByText('Admin')).toBeInTheDocument();
    });

    it('stops listening after unmount', () => {
      const { unmount } = renderAt('/dashboard');
      unmount();

      // No sidebar mounted — the request must not throw or resurrect state.
      expect(() => act(() => requestSidebarNavReveal('/admin'))).not.toThrow();
      expect(screen.queryByText('Admin')).not.toBeInTheDocument();
    });

    it('is idempotent: revealing an already-expanded group repeatedly stays a no-op', () => {
      // The active group ("overview") is already expanded on mount. A tour
      // with several steps in the same group can legitimately fire multiple
      // reveal requests for it -- each one beyond the first must be a true
      // no-op (review fix; the underlying `prev.has(owner.id)` guard existed
      // before but had no dedicated test).
      renderAt('/dashboard');
      expect(screen.getByText('Dashboard')).toBeInTheDocument();

      act(() => requestSidebarNavReveal('/dashboard'));
      expect(screen.getByText('Dashboard')).toBeInTheDocument();

      act(() => requestSidebarNavReveal('/dashboard'));
      expect(screen.getByText('Dashboard')).toBeInTheDocument();
      // Nothing else got pulled open as a side effect of the repeated calls.
      expect(screen.queryByText('Admin')).not.toBeInTheDocument();
    });
  });

  describe('icon-only mode (isOpen=false)', () => {
    it('hides group headers and item labels, keeping icons', () => {
      renderAt('/dashboard', false);

      expect(screen.queryByTestId('nav-group-overview')).not.toBeInTheDocument();
      expect(screen.queryByText('Dashboard')).not.toBeInTheDocument();
      expect(screen.queryByText('Admin')).not.toBeInTheDocument();
      // Icons remain (flat list of all items).
      expect(screen.getByText('📊')).toBeInTheDocument();
      expect(screen.getByText('⚙️')).toBeInTheDocument();
    });

    it('exposes the item label via title and aria-label so the icon-only link stays identifiable', () => {
      renderAt('/dashboard', false);

      const link = screen.getByRole('link', { name: 'Dashboard' });
      expect(link).toHaveAttribute('title', 'Dashboard');
    });

    it('does not set a title on links when expanded (label is already visible)', () => {
      renderAt('/dashboard', true);

      const link = screen.getByRole('link', { name: 'Dashboard' });
      expect(link).not.toHaveAttribute('title');
    });
  });
});

describe('Sidebar Component — collapse/expand toggle', () => {
  it('does not render a toggle button when onToggle is not provided', () => {
    renderAt('/dashboard');

    expect(screen.queryByTestId('sidebar-toggle')).not.toBeInTheDocument();
  });

  it('calls onToggle with the inverted isOpen value when expanded', () => {
    const onToggle = jest.fn();
    renderAt('/dashboard', true, onToggle);

    fireEvent.click(screen.getByTestId('sidebar-toggle'));

    expect(onToggle).toHaveBeenCalledTimes(1);
    expect(onToggle).toHaveBeenCalledWith(false);
  });

  it('calls onToggle with the inverted isOpen value when collapsed', () => {
    const onToggle = jest.fn();
    renderAt('/dashboard', false, onToggle);

    fireEvent.click(screen.getByTestId('sidebar-toggle'));

    expect(onToggle).toHaveBeenCalledTimes(1);
    expect(onToggle).toHaveBeenCalledWith(true);
  });

  it('reflects the current state via aria-expanded and an accessible name', () => {
    const onToggle = jest.fn();
    const { rerender } = render(
      <MemoryRouter initialEntries={['/dashboard']}>
        <AuthProvider>
          <Sidebar isOpen onToggle={onToggle} />
        </AuthProvider>
      </MemoryRouter>
    );

    expect(screen.getByTestId('sidebar-toggle')).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('button', { name: 'Sidebar einklappen' })).toBeInTheDocument();

    rerender(
      <MemoryRouter initialEntries={['/dashboard']}>
        <AuthProvider>
          <Sidebar isOpen={false} onToggle={onToggle} />
        </AuthProvider>
      </MemoryRouter>
    );

    expect(screen.getByTestId('sidebar-toggle')).toHaveAttribute('aria-expanded', 'false');
    expect(screen.getByRole('button', { name: 'Sidebar ausklappen' })).toBeInTheDocument();
  });
});

describe('Sidebar Component — item rendering', () => {
  it('renders icons for navigation items', () => {
    renderAt('/dashboard');

    expect(screen.getByRole('link', { name: /Dashboard/ })).toHaveTextContent('📊');
  });

  it('applies active state to current path', () => {
    renderAt('/dashboard');

    expect(screen.getByRole('link', { name: /Dashboard/ })).toHaveClass(
      'bg-primary-100',
      'text-primary-700',
    );
  });

  it('renders navigation links with correct href', () => {
    renderAt('/dashboard');

    expect(screen.getByRole('link', { name: /Dashboard/ })).toHaveAttribute(
      'href',
      '/dashboard',
    );
  });

  describe('flat sibling routes that share a prefix', () => {
    const ACTIVE_CLASS = 'bg-primary-100';

    beforeEach(() => {
      setNavigation([
        {
          id: 'evaluation',
          label: 'Auswertung',
          items: [
            { label: 'Auswertungen', path: '/auswertungen', icon: '📈' },
            { label: 'Klassen', path: '/auswertungen/klassen', icon: '🎓' },
            { label: 'Studierende', path: '/auswertungen/studierende', icon: '👥' },
          ],
        },
      ]);
    });

    it('highlights only the exact match, not the prefix-parent', () => {
      // Regression: at /auswertungen/klassen, the parent /auswertungen
      // would previously also light up because of a startsWith() check
      // without children-awareness.
      renderAt('/auswertungen/klassen');

      expect(screen.getByRole('link', { name: /Klassen/ })).toHaveClass(ACTIVE_CLASS);
      expect(screen.getByRole('link', { name: /Auswertungen/ })).not.toHaveClass(
        ACTIVE_CLASS,
      );
    });

    it('highlights the parent at its own exact path', () => {
      renderAt('/auswertungen');

      expect(screen.getByRole('link', { name: /Auswertungen/ })).toHaveClass(
        ACTIVE_CLASS,
      );
      expect(screen.getByRole('link', { name: /Klassen/ })).not.toHaveClass(
        ACTIVE_CLASS,
      );
    });
  });

  describe('items with children', () => {
    const ACTIVE_CLASS = 'bg-primary-100';

    beforeEach(() => {
      setNavigation([
        {
          id: 'overview',
          label: 'Überblick',
          items: [
            {
              label: 'Reports',
              path: '/reports',
              icon: '📊',
              children: [{ label: 'Daily', path: '/reports/daily', icon: '📅' }],
            },
          ],
        },
      ]);
    });

    it('keeps the parent active when a descendant route is open', () => {
      // Items with real children intentionally use prefix matching so
      // that the parent stays highlighted while a sub-route is shown.
      renderAt('/reports/daily');

      expect(screen.getByRole('link', { name: /Reports/ })).toHaveClass(ACTIVE_CLASS);
    });
  });
});

describe('Sidebar Component — version footer / release notes dialog (TF-802)', () => {
  // The dialog leaves the DOM only after MUI's exit transition. On a stalled
  // CI runner, waitFor's real 1000 ms limit can expire before React has rendered
  // the result. With fake timers waitFor advances the clock itself and re-checks
  // after each step, so a stall does not use up the limit.
  beforeEach(() => {
    jest.useFakeTimers();
  });

  afterEach(() => {
    act(() => {
      jest.runOnlyPendingTimers();
    });
    jest.useRealTimers();
  });

  // Review fix: the footer button's swap from an external <a> link to a
  // stateful dialog trigger had no coverage anywhere — ReleaseNotesDialog's
  // own tests render it directly with `open` passed as a prop, never
  // through this wiring.
  it('opens the release notes dialog when the version footer button is clicked', () => {
    renderAt('/dashboard');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Was ist neu' }));

    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(screen.getByText('Was ist neu in ExamCraft AI')).toBeInTheDocument();
  });

  it('closes the dialog again via its own close button', async () => {
    renderAt('/dashboard');
    fireEvent.click(screen.getByRole('button', { name: 'Was ist neu' }));
    expect(screen.getByRole('dialog')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Schliessen' }));

    // MUI's Dialog, like Collapse elsewhere in this suite, only unmounts its
    // content once the exit transition finishes.
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });
});

describe('Sidebar Component — layout', () => {
  it('applies the viewport-minus-navbar height as an arbitrary Tailwind value', () => {
    // Regression (TF-506): 'screen-minus-nav' was previously registered under
    // theme.extend.minHeight but consumed via the h-* utility (which reads
    // theme.height, not minHeight), so the class never generated any CSS and
    // the sidebar had no explicit height at all.
    renderAt('/dashboard');

    const aside = screen.getByRole('complementary');
    expect(aside).not.toBeNull();
    expect(aside).toHaveClass('h-[calc(100vh_-_64px)]');
  });
});
