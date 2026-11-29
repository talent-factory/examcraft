import React from 'react';
import { render, screen, fireEvent, act } from '@testing-library/react';
import '@testing-library/jest-dom';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import CatalogRowActions from '../CatalogRowActions';
import { ReviewStatus, type QuestionReview } from '../../../types/review';

const question = {
  id: 7,
  review_status: ReviewStatus.PENDING,
  archived_at: null,
} as unknown as QuestionReview;
const archived = {
  ...question,
  archived_at: '2026-11-01T00:00:00Z',
} as QuestionReview;

const LocationProbe = () => {
  const location = useLocation();
  return (
    <div data-testid="probe">{`${location.pathname}|${JSON.stringify(location.state)}`}</div>
  );
};

const setup = (
  q: QuestionReview = question,
  { canDelete = false, loading = false } = {},
) => {
  const handlers = {
    onStartReview: jest.fn(),
    onComment: jest.fn(),
    onArchive: jest.fn(),
    onRestore: jest.fn(),
    onDelete: jest.fn(),
  };
  render(
    <MemoryRouter initialEntries={['/list']}>
      <Routes>
        <Route
          path="/list"
          element={
            <CatalogRowActions
              question={q}
              loading={loading}
              canDelete={canDelete}
              {...handlers}
            />
          }
        />
        <Route path="*" element={<LocationProbe />} />
      </Routes>
    </MemoryRouter>,
  );
  return handlers;
};

describe('CatalogRowActions', () => {
  it.each([
    'Kommentar hinzufügen',
    'Details anzeigen und bearbeiten',
    'Archivieren',
  ])('shows a tooltip on keyboard focus for "%s"', async (name) => {
    setup();
    const button = screen.getByRole('button', { name });
    act(() => button.focus());
    expect(await screen.findByRole('tooltip')).toHaveTextContent(name);
  });

  it('calls the handlers with the question id', () => {
    const h = setup();
    fireEvent.click(
      screen.getByRole('button', { name: 'Kommentar hinzufügen' }),
    );
    fireEvent.click(screen.getByRole('button', { name: 'Archivieren' }));
    expect(h.onComment).toHaveBeenCalledWith(7);
    expect(h.onArchive).toHaveBeenCalledWith(7);
  });

  it('navigates to the detail view with fromList state', () => {
    setup();
    fireEvent.click(
      screen.getByRole('button', { name: 'Details anzeigen und bearbeiten' }),
    );
    expect(screen.getByTestId('probe')).toHaveTextContent(
      '/questions/review/7|{"fromList":true}',
    );
  });

  it('has no separate edit icon: editing happens in the detail view', () => {
    setup();
    expect(
      screen.queryByRole('button', { name: 'Frage bearbeiten' }),
    ).not.toBeInTheDocument();
  });

  it('disables comment and archive while loading but keeps details active', () => {
    setup(question, { loading: true });
    expect(
      screen.getByRole('button', { name: 'Kommentar hinzufügen' }),
    ).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Archivieren' })).toBeDisabled();
    expect(
      screen.getByRole('button', { name: 'Details anzeigen und bearbeiten' }),
    ).toBeEnabled();
  });

  it('offers restore and, with permission, delete for archived questions', () => {
    const h = setup(archived, { canDelete: true });
    expect(
      screen.queryByRole('button', { name: 'Archivieren' }),
    ).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Wiederherstellen' }));
    fireEvent.click(screen.getByRole('button', { name: 'Endgültig löschen' }));
    expect(h.onRestore).toHaveBeenCalledWith(7);
    expect(h.onDelete).toHaveBeenCalledWith(7);
  });

  it('hides delete for archived questions without the delete permission', () => {
    setup(archived, { canDelete: false });
    expect(
      screen.getByRole('button', { name: 'Wiederherstellen' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Endgültig löschen' }),
    ).not.toBeInTheDocument();
  });
});
