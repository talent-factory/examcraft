/**
 * Edit and delete dialog (EXAMCRAFT-408). Only `fetch` and the API client are mocked, so
 * the error tests cover the whole path from `error_code` to the translated sentence.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';

import DeleteStudentDialog from '../DeleteStudentDialog';
import EditStudentDialog from '../EditStudentDialog';

jest.mock('../../../api/apiClient');
global.fetch = jest.fn();
const mockFetch = fetch as jest.MockedFunction<typeof fetch>;

const respond = (status: number, body: unknown): Response =>
  ({
    ok: status < 400,
    status,
    statusText: '',
    text: jest.fn().mockResolvedValue(JSON.stringify(body)),
    json: jest.fn().mockResolvedValue(body),
  }) as unknown as Response;

const student = {
  id: 5,
  external_id: 'lae@x.ch',
  display_name: 'Lea',
  submission_count: 0,
  avg_percentage: null,
  classes: [],
};
const onDone = jest.fn();
const onGone = jest.fn();

beforeEach(() => {
  mockFetch.mockReset();
  onDone.mockReset();
  onGone.mockReset();
});

describe('EditStudentDialog', () => {
  const type = (field: string, value: string) =>
    fireEvent.change(screen.getByTestId(`edit-student-${field}`), {
      target: { value },
    });
  const submit = () => fireEvent.click(screen.getByTestId('edit-student-submit'));

  const open = () => {
    render(
      <EditStudentDialog
        student={student}
        onClose={jest.fn()}
        onUpdated={onDone}
        onGone={onGone}
      />,
    );
  };

  it('warnt nur bei geänderter Kennung und sendet nur sie', async () => {
    open();
    const updated = { ...student, external_id: 'lea@x.ch' };
    mockFetch.mockResolvedValue(respond(200, updated));
    expect(screen.queryByTestId('edit-student-warning')).not.toBeInTheDocument();

    type('external-id', ' lea@x.ch ');
    expect(screen.getByTestId('edit-student-warning')).toHaveTextContent('Moodle');
    expect(screen.getByTestId('edit-student-mistaken')).not.toBeChecked();
    submit();

    await waitFor(() => expect(onDone).toHaveBeenCalledWith(updated));
    const [url, init] = mockFetch.mock.calls[0];
    expect(String(url)).toMatch(/\/api\/v1\/students\/5$/);
    expect(init?.method).toBe('PATCH');
    expect(JSON.parse(String(init?.body))).toEqual({ external_id: 'lea@x.ch' });
  });

  it('entfernt den Namen ohne Warnung', async () => {
    open();
    mockFetch.mockResolvedValue(respond(200, { ...student, display_name: null }));
    type('display-name', ' ');
    expect(screen.queryByTestId('edit-student-warning')).not.toBeInTheDocument();
    submit();
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(JSON.parse(String(mockFetch.mock.calls[0][1]?.body))).toEqual({
      display_name: null,
    });
  });

  it('sendet «irrtümlich eingetragen» nur, wenn es angekreuzt ist', async () => {
    open();
    mockFetch.mockResolvedValue(respond(200, { ...student, display_name: 'Lia' }));
    expect(screen.queryByTestId('edit-student-mistaken')).not.toBeInTheDocument();
    type('display-name', 'Lia');
    expect(screen.getByTestId('edit-student-mistaken')).not.toBeChecked();
    fireEvent.click(screen.getByTestId('edit-student-mistaken'));
    submit();
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(JSON.parse(String(mockFetch.mock.calls[0][1]?.body))).toEqual({
      display_name: 'Lia',
      mistaken_values: ['Lea'],
    });
  });

  it('übernimmt das Häkchen nicht für andere Angaben', () => {
    open();
    const box = () => screen.getByTestId('edit-student-mistaken');
    type('external-id', 'lea@x.ch');
    fireEvent.click(box());
    expect(box()).toBeChecked();
    expect(screen.queryByText(/Gilt für beide/)).not.toBeInTheDocument();

    type('display-name', 'Lia');
    expect(box()).not.toBeChecked();
    expect(screen.getByText(/Gilt für beide.*«lae@x\.ch» und «Lea»/)).toBeInTheDocument();

    type('external-id', student.external_id);
    expect(box()).not.toBeChecked();
  });

  it('fragt beim Ergänzen eines fehlenden Namens nicht nach einem Irrtum', () => {
    render(
      <EditStudentDialog
        student={{ ...student, display_name: null }}
        onClose={jest.fn()}
        onUpdated={onDone}
        onGone={onGone}
      />,
    );
    type('display-name', 'Lea');
    expect(screen.queryByTestId('edit-student-mistaken')).not.toBeInTheDocument();
  });

  it('lässt sich ohne Änderung oder ohne Kennung nicht speichern', () => {
    open();
    expect(screen.getByTestId('edit-student-submit')).toBeDisabled();
    type('external-id', ' ');
    expect(screen.getByTestId('edit-student-submit')).toBeDisabled();
  });

  it('zeigt den Grund und behält die Eingabe', async () => {
    open();
    mockFetch.mockResolvedValue(
      respond(409, { detail: 'ROH', error_code: 'students_external_id_exists' }),
    );
    type('external-id', 'lea@x.ch');
    submit();
    expect(await screen.findByTestId('edit-student-error')).toHaveTextContent(
      'Diese Kennung ist in deiner Institution bereits erfasst.',
    );
    expect(screen.getByTestId('edit-student-external-id')).toHaveValue('lea@x.ch');
    expect(screen.getByTestId('edit-student-submit')).toBeEnabled();
    expect(onDone).not.toHaveBeenCalled();
    expect(onGone).not.toHaveBeenCalled();
  });

  it('meldet eine inzwischen gelöschte Person der Liste', async () => {
    open();
    mockFetch.mockResolvedValue(
      respond(404, { detail: 'ROH', error_code: 'students_not_found' }),
    );
    type('external-id', 'lea@x.ch');
    submit();
    expect(await screen.findByTestId('edit-student-error')).toHaveTextContent(
      'Studi nicht gefunden',
    );
    expect(onGone).toHaveBeenCalled();
  });
});

describe('DeleteStudentDialog', () => {
  const open = () => {
    render(
      <DeleteStudentDialog
        student={student}
        onClose={jest.fn()}
        onDeleted={onDone}
        onErase={jest.fn()}
      />,
    );
  };

  it('löscht erst nach der Bestätigung', async () => {
    open();
    mockFetch.mockResolvedValue(respond(204, null));
    expect(mockFetch).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('delete-student-confirm'));
    await waitFor(() => expect(onDone).toHaveBeenCalledWith(5));
    const [url, init] = mockFetch.mock.calls[0];
    expect(String(url)).toMatch(/\/api\/v1\/students\/5$/);
    expect(init?.method).toBe('DELETE');
  });

  it('behandelt eine bereits gelöschte Person als gelöscht', async () => {
    open();
    mockFetch.mockResolvedValue(
      respond(404, { detail: 'ROH', error_code: 'students_not_found' }),
    );
    fireEvent.click(screen.getByTestId('delete-student-confirm'));
    await waitFor(() => expect(onDone).toHaveBeenCalledWith(5));
  });

  it('nennt die Anzahl Resultate und Bewertungen', async () => {
    open();
    mockFetch.mockResolvedValue(
      respond(409, {
        detail: 'ROH',
        error_code: 'students_delete_blocked',
        error_params: { results: 2, assessments: 1 },
      }),
    );
    fireEvent.click(screen.getByTestId('delete-student-confirm'));
    expect(await screen.findByTestId('delete-student-error')).toHaveTextContent(
      'Prüfungsresultate: 2, Portfolio-Bewertungen: 1.',
    );
    expect(onDone).not.toHaveBeenCalled();
  });

  it('nennt bei einem Verbindungsabbruch die Ursache', async () => {
    open();
    mockFetch.mockRejectedValue(new TypeError('Failed to fetch'));
    fireEvent.click(screen.getByTestId('delete-student-confirm'));
    expect(await screen.findByTestId('delete-student-error')).toHaveTextContent(
      'Der Server ist nicht erreichbar.',
    );
  });
});
