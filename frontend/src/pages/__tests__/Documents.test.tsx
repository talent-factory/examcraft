/**
 * Documents page wiring (EXAMCRAFT-274): the Git import section is only shown
 * to users who hold `create_documents`, the same permission as the file upload.
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import { MemoryRouter } from 'react-router-dom';
import { Documents } from '../Documents';

const mockHasPermission = jest.fn();

jest.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: 'de' } }),
}));
jest.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({ hasPermission: mockHasPermission }),
}));
jest.mock('../../components/DocumentUpload', () => () => <div>upload</div>);
jest.mock('../../components/DocumentLibrary', () => () => <div>library</div>);
jest.mock('../../components/DocumentPrivacyBanner', () => () => null);
jest.mock('../../components/documents/GitRepoImport', () => () => (
  <div data-testid="git-import-stub" />
));

const renderPage = () =>
  render(
    <MemoryRouter>
      <Documents />
    </MemoryRouter>,
  );

describe('Documents page', () => {
  beforeEach(() => jest.clearAllMocks());

  it('shows the Git import for users with create_documents', () => {
    mockHasPermission.mockImplementation((p: string) => p === 'create_documents');
    renderPage();
    expect(mockHasPermission).toHaveBeenCalledWith('create_documents');
    expect(screen.getByTestId('git-import-stub')).toBeInTheDocument();
  });

  it('hides the Git import without create_documents', () => {
    mockHasPermission.mockReturnValue(false);
    renderPage();
    expect(screen.queryByTestId('git-import-stub')).not.toBeInTheDocument();
    expect(screen.getByText('library')).toBeInTheDocument();
  });
});
