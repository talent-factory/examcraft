import React from 'react';
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { ThemeProvider, createTheme } from '@mui/material/styles';
import { ReleaseNotesDialog } from '../ReleaseNotesDialog';
import { RELEASE_NOTES } from '../../../data/releaseNotes';

// eslint-disable-next-line @typescript-eslint/no-var-requires
const deTranslations = require('../../../locales/de/translation.json').releaseNotes;

// The dialog's language pills go through useLanguageChange (review fix), which
// calls useAuth() — mocked here the same way as the other layout component
// tests (e.g. ImpersonationBanner.test.tsx) so this stays a lightweight unit
// test instead of needing the real AuthProvider. `user: null` is enough: it
// only gates whether useLanguageChange *also* tries to persist the choice to
// an account, which none of these tests assert on.
jest.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({ user: null }),
}));

// This project's global setupTests.ts replaces `react-i18next` with a mock
// that always resolves keys against `locales/de/translation.json` and stubs
// `i18n.changeLanguage` as a no-op jest.fn() (see setupTests.ts for why:
// stable `t`/`i18n` references across renders). So rendered text in these
// tests is always German, and clicking a language pill is verified by
// asserting the *call*, not by re-rendering in another language — actual
// per-language content is covered by the i18n gate
// (`scripts/check-i18n-keys.ts`), which reads all four locale files directly.

const theme = createTheme();

const Wrapper: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <ThemeProvider theme={theme}>{children}</ThemeProvider>
);

const renderDialog = (open = true) =>
  render(<ReleaseNotesDialog open={open} onClose={jest.fn()} />, { wrapper: Wrapper });

describe('ReleaseNotesDialog', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  // -------------------------------------------------------------------------
  // Rendering
  // -------------------------------------------------------------------------

  describe('rendering', () => {
    it('does not render when closed', () => {
      renderDialog(false);
      expect(screen.queryByText('Was ist neu in ExamCraft AI')).not.toBeInTheDocument();
    });

    it('renders the dialog title and current version badge', () => {
      renderDialog();
      expect(screen.getByText('Was ist neu in ExamCraft AI')).toBeInTheDocument();
      expect(screen.getByTestId('release-notes-current-version-badge')).toBeInTheDocument();
    });

    // The badge prefers REACT_APP_VERSION and only falls back to the newest
    // manifest entry — pin both branches so the test doesn't depend on the
    // environment the suite happens to run in.
    describe('current version badge source', () => {
      const original = process.env.REACT_APP_VERSION;
      afterEach(() => {
        if (original === undefined) delete process.env.REACT_APP_VERSION;
        else process.env.REACT_APP_VERSION = original;
      });

      it('falls back to the newest manifest entry when REACT_APP_VERSION is unset', () => {
        delete process.env.REACT_APP_VERSION;
        renderDialog();
        expect(screen.getByTestId('release-notes-current-version-badge')).toHaveTextContent(
          RELEASE_NOTES[0].version
        );
      });

      it('prefers REACT_APP_VERSION over the manifest', () => {
        process.env.REACT_APP_VERSION = '9.9.9';
        renderDialog();
        expect(screen.getByTestId('release-notes-current-version-badge')).toHaveTextContent(
          '9.9.9'
        );
      });
    });

    // Derived from the manifest instead of hard-coding a version, so adding a
    // release entry (see the release checklist) doesn't break this test.
    it('renders the newest release expanded with its "new" badge', () => {
      renderDialog();
      const newestFirstItemId = RELEASE_NOTES[0].groups[0].items[0].id;
      expect(screen.getByText(deTranslations.entries[newestFirstItemId])).toBeInTheDocument();
      expect(screen.getByText('Neu')).toBeInTheDocument();
    });

    // The general screenshot-rendering mechanics (present/absent, src
    // construction, translated alt) are covered against a synthetic fixture
    // in ReleaseNotesDialog.screenshot.test.tsx, independent of whatever the
    // production manifest currently contains. This test only asserts the
    // one thing that fixture can't: that the actual v1.11.0 entry's
    // screenshot is wired up correctly (it is no longer the newest entry, so
    // it has to be expanded first).
    it('renders the v1.11.0 entry\'s screenshot with a translated alt text', () => {
      renderDialog();
      fireEvent.click(screen.getByRole('button', { name: /\b1\.11\.0\b/ }));
      const images = screen.getAllByRole('img');
      expect(images).toHaveLength(1);
      expect(images[0]).toHaveAttribute('src', '/release-notes/1.11.0/admin-kebab-menu.png');
      expect(images[0]).toHaveAttribute(
        'alt',
        'Benutzerverwaltung im Admin-Panel: Aktionen jetzt übersichtlich in einem Kebab-Menü zusammengefasst'
      );
    });

    it('keeps an older release collapsed by default', () => {
      renderDialog();
      expect(
        screen.queryByText(
          'Resultatimport mit Freitextfragen läuft jetzt zuverlässig im Hintergrund, mit sichtbarem Fortschritt'
        )
      ).not.toBeInTheDocument();
    });

    it('links to the full GitHub releases page as a fallback', () => {
      renderDialog();
      const link = screen.getByRole('link', { name: /GitHub/i });
      expect(link).toHaveAttribute('href', 'https://github.com/talent-factory/examcraft/releases');
      expect(link).toHaveAttribute('target', '_blank');
      expect(link).toHaveAttribute('rel', expect.stringContaining('noopener'));
    });
  });

  // -------------------------------------------------------------------------
  // Interaction
  // -------------------------------------------------------------------------

  describe('interaction', () => {
    // Collapsed content leaves the DOM only after MUI's exit transition. On a stalled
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

    it('expands an older release on click and shows its content', () => {
      renderDialog();
      fireEvent.click(screen.getByRole('button', { name: /1\.8\.4/ }));
      expect(
        screen.getByText(
          'Resultatimport mit Freitextfragen läuft jetzt zuverlässig im Hintergrund, mit sichtbarem Fortschritt'
        )
      ).toBeInTheDocument();
    });

    it('collapses an expanded release back on a second click', async () => {
      renderDialog();
      const toggle = screen.getByRole('button', { name: /1\.8\.4/ });
      fireEvent.click(toggle);
      fireEvent.click(toggle);
      // MUI's <Collapse unmountOnExit> only unmounts its children once the
      // exit transition finishes, so the removal is asynchronous.
      await waitFor(() =>
        expect(
          screen.queryByText(
            'Resultatimport mit Freitextfragen läuft jetzt zuverlässig im Hintergrund, mit sichtbarem Fortschritt'
          )
        ).not.toBeInTheDocument()
      );
    });

    it('calls onClose when the close button is clicked', () => {
      const onClose = jest.fn();
      render(<ReleaseNotesDialog open onClose={onClose} />, { wrapper: Wrapper });
      fireEvent.click(screen.getByRole('button', { name: 'Schliessen' }));
      expect(onClose).toHaveBeenCalledTimes(1);
    });
  });

  // -------------------------------------------------------------------------
  // Language switcher wiring
  // -------------------------------------------------------------------------

  describe('language switcher', () => {
    it.each([
      ['EN', 'en'],
      ['FR', 'fr'],
      ['IT', 'it'],
      ['DE', 'de'],
    ])('calls i18n.changeLanguage with "%s" when the %s pill is clicked', (label, code) => {
      renderDialog();
      fireEvent.click(screen.getByRole('button', { name: label }));
      const { i18n: mockI18n } = jest.requireMock('react-i18next').useTranslation();
      expect(mockI18n.changeLanguage).toHaveBeenCalledWith(code);
    });
  });
});
