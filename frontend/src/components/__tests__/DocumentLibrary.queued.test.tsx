/** EXAMCRAFT-457: waiting documents have a label and refresh on their own. */
import React from 'react';
import { render, screen, act } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import '@testing-library/jest-dom';
import { ThemeProvider, createTheme } from '@mui/material/styles';
import DocumentLibrary from '../DocumentLibrary';
import { DocumentService } from '../../services/DocumentService';

jest.mock('../../api/apiClient');
jest.mock('../../services/DocumentService');
jest.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({ user: { id: 1, institution_id: 10, institution: { name: 'Inst' } } }),
}));

const page = (status: string) => ({
  documents: [{
    id: 1, filename: 'a.pdf', original_filename: 'a.pdf', title: 'Alpha',
    mime_type: 'application/pdf', status, has_vectors: false,
    created_at: '2026-01-01T00:00:00Z', user_id: 1, tags: [],
  }],
  total: 1, page: 1, page_size: 24, total_pages: 1,
  stats: { total: 1, processed: 0, with_vectors: 0, in_progress: status === 'queued' ? 1 : 0 },
});

afterEach(() => jest.useRealTimers());

it.each(['grid', 'list'])('shows a queued document as waiting and refreshes it (%s)', async (view) => {
  jest.useFakeTimers();
  const list = jest.fn()
    .mockResolvedValueOnce(page('queued'))
    .mockResolvedValue(page('processed'));
  DocumentService.listDocuments = list;
  DocumentService.listDocumentTags = jest.fn().mockResolvedValue([]);

  render(
    <MemoryRouter initialEntries={[`/documents?view=${view}`]}>
      <ThemeProvider theme={createTheme()}>
        <DocumentLibrary />
      </ThemeProvider>
    </MemoryRouter>,
  );

  expect(await screen.findByText('Wartet')).toBeInTheDocument();
  expect(screen.queryByText('Unbekannt')).not.toBeInTheDocument();
  const before = list.mock.calls.length;

  await act(async () => { jest.advanceTimersByTime(5000); });

  expect(list.mock.calls.length).toBe(before + 1);
  expect(screen.queryByText('Wartet')).not.toBeInTheDocument();

  await act(async () => { jest.advanceTimersByTime(15000); });
  expect(list.mock.calls.length).toBe(before + 1);
});
