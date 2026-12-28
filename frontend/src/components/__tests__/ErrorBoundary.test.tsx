/**
 * Tests fuer `AppErrorBoundary` (TF-866): faengt Render-Fehler ab, meldet
 * sie ueber `utils/errorReporting` statt (bisher) Sentry, und zeigt eine
 * Fallback-UI mit funktionierendem Retry.
 *
 * Mockt react-i18next (t gibt den Key zurueck) analog zu den bestehenden
 * Component-Tests (siehe `DocumentLibrary.tags-menu.test.tsx`).
 */
import fs from 'fs';
import path from 'path';
import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';
import { AppErrorBoundary } from '../ErrorBoundary';
import { reportClientError } from '../../utils/errorReporting';

jest.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { language: 'de' },
  }),
}));

jest.mock('../../utils/errorReporting', () => ({
  reportClientError: jest.fn(),
}));

const mockReportClientError = reportClientError as jest.MockedFunction<typeof reportClientError>;

/** Wirft beim ersten Render, danach nicht mehr — testet den Retry-Pfad. */
let shouldThrow = true;
function FlakyChild() {
  if (shouldThrow) {
    throw new Error('kaboom');
  }
  return <div>recovered</div>;
}

describe('AppErrorBoundary', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    shouldThrow = true;
    // React logt gefangene Fehler zusaetzlich per console.error — nicht
    // Teil dessen, was dieser Test verifiziert.
    jest.spyOn(console, 'error').mockImplementation(() => {});
  });

  afterEach(() => {
    (console.error as jest.Mock).mockRestore();
  });

  it('rendert die Kinder unveraendert, wenn kein Fehler auftritt', () => {
    render(
      <AppErrorBoundary>
        <div>alles gut</div>
      </AppErrorBoundary>
    );

    expect(screen.getByText('alles gut')).toBeInTheDocument();
    expect(mockReportClientError).not.toHaveBeenCalled();
  });

  it('faengt einen Render-Fehler ab und zeigt die Fallback-UI', () => {
    render(
      <AppErrorBoundary>
        <FlakyChild />
      </AppErrorBoundary>
    );

    expect(screen.getByText('components.errorBoundary.title')).toBeInTheDocument();
    expect(screen.getByText('components.errorBoundary.retry')).toBeInTheDocument();
  });

  it('meldet den gefangenen Fehler inkl. componentStack/userAgent an errorReporting', () => {
    render(
      <AppErrorBoundary>
        <FlakyChild />
      </AppErrorBoundary>
    );

    expect(mockReportClientError).toHaveBeenCalledTimes(1);
    const reported = mockReportClientError.mock.calls[0][0];
    expect(reported.message).toBe('kaboom');
    expect(reported.userAgent).toBe(navigator.userAgent);
    expect(reported.url).toBe(window.location.href);
    expect(reported.componentStack).toEqual(expect.stringContaining('FlakyChild'));
  });

  it('setzt sich ueber den Retry-Button zurueck und rendert erholte Kinder', () => {
    render(
      <AppErrorBoundary>
        <FlakyChild />
      </AppErrorBoundary>
    );

    expect(screen.getByText('components.errorBoundary.title')).toBeInTheDocument();

    shouldThrow = false;
    fireEvent.click(screen.getByText('components.errorBoundary.retry'));

    expect(screen.getByText('recovered')).toBeInTheDocument();
  });

  // Not in ErrorBoundary.router.test.tsx: replacing `window.location` breaks
  // `history.back()` in the tests that follow.
  it('fuehrt mit dem Startseite-Button auf /', () => {
    render(
      <AppErrorBoundary>
        <FlakyChild />
      </AppErrorBoundary>
    );
    const original = window.location;
    const fakeLocation = { href: original.href };
    Object.defineProperty(window, 'location', { configurable: true, value: fakeLocation });
    try {
      fireEvent.click(screen.getByText('components.errorBoundary.home'));
      expect(fakeLocation.href).toBe('/');
    } finally {
      Object.defineProperty(window, 'location', { configurable: true, value: original });
    }
  });

  it('laedt mit dem Reload-Button die Seite neu', () => {
    render(
      <AppErrorBoundary>
        <FlakyChild />
      </AppErrorBoundary>
    );
    expect(screen.getByText('components.errorBoundary.reloadHint')).toBeInTheDocument();
    const original = window.location;
    const reload = jest.fn();
    Object.defineProperty(window, 'location', { configurable: true, value: { reload } });
    try {
      fireEvent.click(screen.getByText('components.errorBoundary.reload'));
      expect(reload).toHaveBeenCalledTimes(1);
    } finally {
      Object.defineProperty(window, 'location', { configurable: true, value: original });
    }
  });

  // EXAMCRAFT-183: browser translation wraps text nodes in <font>. React then
  // fails in the commit phase, not while rendering.
  it('faengt den removeChild-Fehler ab, den eine Browser-Uebersetzung ausloest', () => {
    function Status({ processing }: { processing: boolean }) {
      return <p data-testid="status">{processing && 'processing'}<span>file.pdf</span></p>;
    }
    const page = (processing: boolean) => (
      <AppErrorBoundary>
        <Status processing={processing} />
      </AppErrorBoundary>
    );
    const { rerender } = render(page(true));
    const textNode = screen.getByTestId('status').firstChild as ChildNode;
    const font = document.createElement('font');
    textNode.replaceWith(font);
    font.appendChild(textNode);

    rerender(page(false));

    expect(screen.getByText('components.errorBoundary.reload')).toBeInTheDocument();
    expect(screen.queryByTestId('status')).not.toBeInTheDocument();
    expect(mockReportClientError).toHaveBeenCalledTimes(1);
    expect(mockReportClientError.mock.calls[0][0].message).toContain('not a child of this node');
  });

  it.each([
    [null, 'Non-Error thrown: null'],
    [undefined, 'Non-Error thrown: undefined'],
    ['', 'Non-Error thrown: '],
    ['oops', 'Non-Error thrown: oops'],
    [{ message: 'from object' }, 'from object'],
    [Object.create(null), 'Non-Error thrown'],
  ])('zeigt und meldet auch geworfene Werte, die kein Error sind (%#)', (thrown, message) => {
    function ThrowsValue(): React.ReactElement {
      throw thrown;
    }
    render(
      <AppErrorBoundary>
        <ThrowsValue />
      </AppErrorBoundary>
    );

    expect(screen.getByText('components.errorBoundary.title')).toBeInTheDocument();
    expect(mockReportClientError).toHaveBeenCalledTimes(1);
    expect(mockReportClientError).toHaveBeenCalledWith(expect.objectContaining({ message }));
  });

  it('bricht nicht ab, wenn der onError-Callback selbst wirft', () => {
    mockReportClientError.mockImplementationOnce(() => {
      throw new Error('reporter kaputt');
    });

    render(
      <AppErrorBoundary>
        <FlakyChild />
      </AppErrorBoundary>
    );

    expect(screen.getByText('components.errorBoundary.title')).toBeInTheDocument();
  });
});

describe('public/index.html', () => {
  it('schaltet die Browser-Uebersetzung fuer das ganze Dokument ab', () => {
    const html = fs.readFileSync(path.resolve(__dirname, '../../../public/index.html'), 'utf8');
    const doc = new DOMParser().parseFromString(html, 'text/html');

    // On <html>, not on #root: MUI portals are children of <body>.
    expect(doc.documentElement.getAttribute('translate')).toBe('no');
    expect(doc.querySelector('meta[name="google"]')?.getAttribute('content')).toBe('notranslate');
  });
});
