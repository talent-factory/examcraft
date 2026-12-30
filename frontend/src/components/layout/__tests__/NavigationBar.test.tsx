/**
 * NavigationBar accessible names.
 *
 * The user-menu trigger is an icon/avatar button with no visible text, so its
 * aria-label is the only name a screen reader announces. It used to be the
 * hardcoded English "User menu" regardless of the UI language.
 */

import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { NavigationBar } from '../NavigationBar';

let mockAvatarUpdatedAt: string | null = null;

jest.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({
    user: {
      id: 1,
      first_name: 'Max',
      last_name: 'Muster',
      email: 'max@example.com',
      avatar_updated_at: mockAvatarUpdatedAt,
    },
    logout: jest.fn(),
    isImpersonating: false,
  }),
}));

jest.mock('../PackageTierBadge', () => ({
  PackageTierBadge: () => null,
}));

describe('NavigationBar — accessible names (TF-775)', () => {
  it('names the user-menu button in the UI language', () => {
    render(
      <MemoryRouter>
        <NavigationBar />
      </MemoryRouter>,
    );

    expect(screen.getByRole('button', { name: 'Benutzermenü' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'User menu' })).not.toBeInTheDocument();
  });
});

describe('NavigationBar — profile picture (EXAMCRAFT-188)', () => {
  const originalApiUrl = process.env.REACT_APP_API_URL;
  const bar = () => (
    <MemoryRouter>
      <NavigationBar />
    </MemoryRouter>
  );

  beforeEach(() => {
    process.env.REACT_APP_API_URL = 'http://api.test';
  });

  afterEach(() => {
    mockAvatarUpdatedAt = null;
    if (originalApiUrl === undefined) delete process.env.REACT_APP_API_URL;
    else process.env.REACT_APP_API_URL = originalApiUrl;
  });

  it('requests the picture again after a removal and after a later upload', () => {
    mockAvatarUpdatedAt = '2026-12-29T07:00:00Z';
    const { rerender } = render(bar());
    const before = screen.getByAltText('Max Muster').getAttribute('src');

    mockAvatarUpdatedAt = null;
    rerender(bar());
    const removed = screen.getByAltText('Max Muster');
    expect(removed.getAttribute('src')).not.toBe(before);
    fireEvent.error(removed);
    expect(screen.queryByAltText('Max Muster')).not.toBeInTheDocument();
    expect(screen.getByText('MM')).toBeInTheDocument();

    mockAvatarUpdatedAt = '2026-12-29T08:00:00Z';
    rerender(bar());
    expect(screen.getByAltText('Max Muster')).toHaveAttribute(
      'src',
      'http://api.test/api/auth/avatar/1?v=2026-12-29T08%3A00%3A00Z',
    );
  });
});
