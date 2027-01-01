/**
 * Erasure with all results (EXAMCRAFT-410): dialog, its entry points and the way back
 * from the step-up login. Only `fetch`, the API client and the auth context are mocked.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';

import StudentErasure from '../../../pages/StudentErasure';
import DeleteStudentDialog from '../DeleteStudentDialog';
import EraseStudentDialog from '../EraseStudentDialog';
import { savePendingErasure, takePendingErasure } from '../pendingErasure';

jest.mock('../../../api/apiClient');
const mockLogin = jest.fn();
let mockPermissions: string[] = [];
let mockPersonal = true;
jest.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 9, institution: { is_personal: mockPersonal } },
    login: mockLogin,
    hasPermission: (p: string) => mockPermissions.includes(p),
  }),
}));

global.fetch = jest.fn();
const mockFetch = fetch as jest.MockedFunction<typeof fetch>;
const respond = (status: number, body: unknown): Response =>
  ({
    ok: status < 400,
    status,
    statusText: '',
    text: jest.fn().mockResolvedValue(body === null ? '' : JSON.stringify(body)),
    json: jest.fn().mockResolvedValue(body),
  }) as unknown as Response;

const preview = {
  id: 5,
  external_id: 'lea@x.ch',
  display_name: 'Lea',
  results: 3,
  classes: 1,
  assessments: 2,
  documents: 7,
};
const onErased = jest.fn();

// The search is debounced; findBy* advances fake timers itself (EXAMCRAFT-363).
beforeEach(() => {
  jest.useFakeTimers();
  mockFetch.mockReset();
  mockLogin.mockReset();
  onErased.mockReset();
  mockPermissions = [];
  mockPersonal = true;
  sessionStorage.clear();
});
afterEach(() => {
  jest.runOnlyPendingTimers();
  jest.useRealTimers();
});

const PATH = '/auswertungen/studierende';
const wrap = (node: React.ReactNode) =>
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={[PATH]}>{node}</MemoryRouter>
    </QueryClientProvider>,
  );

const submitButton = () => screen.getByTestId('erase-student-submit');
const type = (value: string) =>
  fireEvent.change(screen.getByTestId('erase-student-identifier'), { target: { value } });

async function openAndConfirm() {
  mockFetch.mockResolvedValueOnce(respond(200, preview));
  wrap(<EraseStudentDialog studentId={5} onClose={jest.fn()} onErased={onErased} />);
  await screen.findByTestId('erase-student-counts');
  type(' lea@x.ch ');
  fireEvent.click(screen.getByTestId('erase-student-retention'));
}

describe('EraseStudentDialog', () => {
  it('verlangt die genaue Kennung und die Bestätigung zur Aufbewahrung', async () => {
    mockFetch.mockResolvedValueOnce(respond(200, preview));
    wrap(<EraseStudentDialog studentId={5} onClose={jest.fn()} onErased={onErased} />);
    const counts = await screen.findByTestId('erase-student-counts');
    expect(counts).toHaveTextContent('Prüfungsresultate mit Antworten und Noten: 3');
    expect(counts).toHaveTextContent('Dateien in Portfolio-Bewertungen: 7');

    expect(submitButton()).toBeDisabled();
    type('lea@x.ch');
    expect(submitButton()).toBeDisabled();
    fireEvent.click(screen.getByTestId('erase-student-retention'));
    expect(submitButton()).toBeEnabled();
    type('Lea@x.ch');
    expect(submitButton()).toBeDisabled();
  });

  it('sendet Kennung und Bestätigung', async () => {
    await openAndConfirm();
    mockFetch.mockResolvedValueOnce(respond(204, null));
    fireEvent.click(submitButton());
    await waitFor(() => expect(onErased).toHaveBeenCalledWith(5));
    const [url, init] = mockFetch.mock.calls[1];
    expect(String(url)).toMatch(/\/api\/v1\/students\/5\/erasure$/);
    expect(init?.method).toBe('POST');
    expect(JSON.parse(String(init?.body))).toEqual({
      external_id: 'lea@x.ch',
      retention_confirmed: true,
    });
  });

  it('führt bei zu alter Anmeldung über die Anmeldung, ohne Personendaten zu speichern', async () => {
    await openAndConfirm();
    mockFetch.mockResolvedValueOnce(
      respond(403, { detail: 'ROH', error_code: 'auth_reauth_required' }),
    );
    fireEvent.click(submitButton());
    await waitFor(() =>
      expect(mockLogin).toHaveBeenCalledWith({ reauth: true, returnTo: PATH }),
    );
    expect(screen.getByTestId('erase-student-reauth')).toBeInTheDocument();
    expect(onErased).not.toHaveBeenCalled();
    expect(JSON.stringify({ ...sessionStorage })).not.toMatch(/lea/i);
    expect(takePendingErasure(9)).toBe(5);
  });

  it('zeigt den Grund und lässt einen neuen Versuch zu', async () => {
    await openAndConfirm();
    mockFetch.mockResolvedValueOnce(
      respond(409, { detail: 'ROH', error_code: 'students_erasure_job_running' }),
    );
    mockFetch.mockResolvedValueOnce(respond(200, { ...preview, results: 1 }));
    fireEvent.click(submitButton());
    expect(await screen.findByTestId('erase-student-error')).toHaveTextContent(
      'weil ein Import, eine Bewertung oder eine Übertragung an Moodle läuft',
    );
    expect(submitButton()).toBeEnabled();
    expect(onErased).not.toHaveBeenCalled();
    // Shows what is left.
    await waitFor(() =>
      expect(screen.getByTestId('erase-student-counts')).toHaveTextContent('Noten: 1'),
    );
  });
});

describe('pendingErasure', () => {
  it('gilt einmal, nur für dasselbe Konto und nur kurz', () => {
    savePendingErasure(5, 9);
    expect(takePendingErasure(8)).toBeNull();
    savePendingErasure(5, 9);
    expect(takePendingErasure(9)).toBe(5);
    expect(takePendingErasure(9)).toBeNull();
    savePendingErasure(5, 9);
    const now = jest.spyOn(Date, 'now').mockReturnValue(Date.now() + 11 * 60 * 1000);
    expect(takePendingErasure(9)).toBeNull();
    now.mockRestore();
  });
});

describe('Einstiege', () => {
  it('bietet die Löschung an, wenn Resultate das normale Löschen verhindern', async () => {
    const onErase = jest.fn();
    wrap(
      <DeleteStudentDialog
        student={{ ...preview, submission_count: 3, avg_percentage: 1, classes: [] }}
        onClose={jest.fn()}
        onDeleted={jest.fn()}
        onErase={onErase}
      />,
    );
    expect(screen.queryByTestId('delete-student-erase')).not.toBeInTheDocument();
    mockFetch.mockResolvedValueOnce(
      respond(409, {
        detail: 'ROH',
        error_code: 'students_delete_blocked',
        error_params: { results: 3, assessments: 2 },
      }),
    );
    fireEvent.click(screen.getByTestId('delete-student-confirm'));
    fireEvent.click(await screen.findByTestId('delete-student-erase'));
    expect(onErase).toHaveBeenCalledWith(5);
  });

  it('öffnet für den Inhaber «Früheren Namen entfernen»', () => {
    wrap(<StudentErasure />);
    fireEvent.click(screen.getByTestId('erasure-former-name'));
    expect(screen.getByTestId('former-name-input')).toBeInTheDocument();
  });

  it('lässt den Inhaber einer persönlichen Institution suchen und löschen', async () => {
    wrap(<StudentErasure />);
    mockFetch.mockResolvedValueOnce(
      respond(200, [{ id: 5, external_id: 'lea@x.ch', display_name: 'Lea' }]),
    );
    fireEvent.change(screen.getByTestId('erasure-search'), { target: { value: 'lea' } });
    const button = await screen.findByTestId('erase-5');
    expect(String(mockFetch.mock.calls[0][0])).toMatch(/erasure-candidates\?search=lea$/);
    mockFetch.mockResolvedValueOnce(respond(200, preview));
    fireEvent.click(button);
    await screen.findByTestId('erase-student-counts');
    type('lea@x.ch');
    fireEvent.click(screen.getByTestId('erase-student-retention'));
    mockFetch.mockResolvedValueOnce(respond(204, null));
    fireEvent.click(submitButton());
    expect(await screen.findByTestId('student-erased')).toBeInTheDocument();
    expect(screen.getByTestId('erasure-search')).toHaveValue('');
  });

  it('öffnet den Dialog nach der Anmeldung wieder', async () => {
    savePendingErasure(5, 9);
    mockFetch.mockResolvedValue(respond(200, preview));
    wrap(<StudentErasure />);
    expect(await screen.findByTestId('erase-student-counts')).toBeInTheDocument();
    expect(submitButton()).toBeDisabled();
  });

  it.each([
    [['students:manage'], true],
    [[], false],
  ])('zeigt die Seite sonst niemandem (%j, persönlich: %s)', (permissions, personal) => {
    mockPermissions = permissions as string[];
    mockPersonal = personal as boolean;
    wrap(<StudentErasure />);
    expect(screen.queryByTestId('erasure-search')).not.toBeInTheDocument();
  });
});
