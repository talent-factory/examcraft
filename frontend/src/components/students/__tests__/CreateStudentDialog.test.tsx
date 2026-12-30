/**
 * CreateStudentDialog (EXAMCRAFT-402). Only `fetch` is mocked, so the error
 * tests cover the whole path from `error_code` to the translated sentence.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';

import CreateStudentDialog from '../CreateStudentDialog';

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

const onCreated = jest.fn();

function fill(externalId: string, name = '') {
  render(<CreateStudentDialog open onClose={jest.fn()} onCreated={onCreated} />);
  fireEvent.change(screen.getByTestId('create-student-external-id'), {
    target: { value: externalId },
  });
  fireEvent.change(screen.getByTestId('create-student-display-name'), {
    target: { value: name },
  });
}

beforeEach(() => {
  mockFetch.mockReset();
  onCreated.mockReset();
});

describe('CreateStudentDialog', () => {
  it('sendet bereinigte Werte und meldet die neue Person', async () => {
    const created = { id: 5, external_id: 'Lea@x.ch', display_name: null, classes: [] };
    mockFetch.mockResolvedValue(respond(201, created));
    fill('  Lea@x.ch ', '   ');
    fireEvent.click(screen.getByTestId('create-student-submit'));

    await waitFor(() => expect(onCreated).toHaveBeenCalledWith(created));
    const [url, init] = mockFetch.mock.calls[0];
    expect(String(url)).toMatch(/\/api\/v1\/students$/);
    expect(JSON.parse(String(init?.body))).toEqual({
      external_id: 'Lea@x.ch',
      display_name: null,
    });
  });

  it('nennt bei einem Verbindungsabbruch die Ursache', async () => {
    mockFetch.mockRejectedValue(new TypeError('Failed to fetch'));
    fill('lea@x.ch');
    fireEvent.click(screen.getByTestId('create-student-submit'));

    expect(await screen.findByTestId('create-student-error')).toHaveTextContent(
      'Der Server ist nicht erreichbar.',
    );
    expect(onCreated).not.toHaveBeenCalled();
  });

  it('verlangt eine Kennung', () => {
    fill('   ', 'Lea');
    expect(screen.getByTestId('create-student-submit')).toBeDisabled();
  });

  it.each([
    [409, 'students_external_id_exists', 'Diese Kennung ist in deiner Institution bereits erfasst.'],
    [500, undefined, 'Studierende/r konnte nicht erfasst werden.'],
  ])('zeigt bei %s einen verständlichen Satz und behält die Eingabe', async (status, code, text) => {
    mockFetch.mockResolvedValue(respond(status, { detail: 'ROH', error_code: code }));
    fill('lea@x.ch');
    fireEvent.click(screen.getByTestId('create-student-submit'));

    expect(await screen.findByTestId('create-student-error')).toHaveTextContent(text);
    expect(screen.getByTestId('create-student-external-id')).toHaveValue('lea@x.ch');
    expect(screen.getByTestId('create-student-submit')).toBeEnabled();
    expect(onCreated).not.toHaveBeenCalled();
  });
});
