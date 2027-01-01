/**
 * Find and remove a stored former name (EXAMCRAFT-471). Only `fetch` and the API client
 * are mocked.
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';

import RemoveFormerNameDialog from '../RemoveFormerNameDialog';

jest.mock('../../../api/apiClient');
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

const found = [
  { id: 5, external_id: 'lea@x.ch', display_name: 'Lea Beispiel' },
  { id: 6, external_id: 'mia@x.ch', display_name: null },
];

const openAndSearch = (name: string) => {
  render(<RemoveFormerNameDialog onClose={jest.fn()} />);
  fireEvent.change(screen.getByTestId('former-name-input'), { target: { value: name } });
  fireEvent.click(screen.getByTestId('former-name-search'));
};

beforeEach(() => {
  mockFetch.mockReset();
});

it('entfernt den gesuchten Namen nur bei der gewählten Person', async () => {
  mockFetch.mockResolvedValueOnce(respond(200, found));
  openAndSearch(' Ina Irrtum ');
  const remove = await screen.findByTestId('former-name-remove-5');
  const [searchUrl, searchInit] = mockFetch.mock.calls[0];
  expect(String(searchUrl)).toMatch(/\/students\/former-names\/search$/);
  expect(JSON.parse(String(searchInit?.body))).toEqual({ name: 'Ina Irrtum' });

  mockFetch.mockResolvedValueOnce(respond(204, null));
  fireEvent.click(remove);
  expect(await screen.findByTestId('former-name-removed')).toBeInTheDocument();
  expect(screen.queryByTestId('former-name-remove-5')).not.toBeInTheDocument();
  expect(screen.getByTestId('former-name-remove-6')).toBeInTheDocument();
  const [url, init] = mockFetch.mock.calls[1];
  expect(String(url)).toMatch(/\/students\/5\/former-names\/remove$/);
  expect(JSON.parse(String(init?.body))).toEqual({ name: 'Ina Irrtum' });
});

it('verwirft die Treffer, sobald der Name geändert wird', async () => {
  mockFetch.mockResolvedValueOnce(respond(200, found));
  openAndSearch('Ina Irrtum');
  await screen.findByTestId('former-name-remove-5');
  fireEvent.change(screen.getByTestId('former-name-input'), { target: { value: 'Ina' } });
  expect(screen.queryByTestId('former-name-remove-5')).not.toBeInTheDocument();
});

it('meldet, dass niemand gefunden wurde', async () => {
  mockFetch.mockResolvedValueOnce(respond(200, []));
  openAndSearch('Ina Irrtum');
  expect(await screen.findByTestId('former-name-empty')).toBeInTheDocument();
});

it('meldet eine gescheiterte Suche nicht als «niemand»', async () => {
  mockFetch.mockResolvedValueOnce(
    respond(500, { detail: 'ROH', error_code: 'students_list_failed' }),
  );
  openAndSearch('Ina Irrtum');
  expect(await screen.findByTestId('former-name-error')).not.toHaveTextContent('ROH');
  expect(screen.queryByTestId('former-name-empty')).not.toBeInTheDocument();
});

it('behält die Person in der Liste, wenn das Entfernen scheitert', async () => {
  mockFetch.mockResolvedValueOnce(respond(200, found));
  openAndSearch('Ina Irrtum');
  mockFetch.mockResolvedValueOnce(
    respond(409, { detail: 'ROH', error_code: 'students_busy' }),
  );
  fireEvent.click(await screen.findByTestId('former-name-remove-5'));
  expect(await screen.findByTestId('former-name-error')).not.toHaveTextContent('ROH');
  await waitFor(() => expect(screen.getByTestId('former-name-remove-5')).toBeEnabled());
  expect(screen.queryByTestId('former-name-removed')).not.toBeInTheDocument();
});
