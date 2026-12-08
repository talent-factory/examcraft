/**
 * Tests for GitRepoImport (EXAMCRAFT-274): URL check, file tree, selection, errors.
 */
import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import GitRepoImport from '../GitRepoImport';
import { DocumentService } from '../../../services/DocumentService';
import { AppError } from '../../../errors';

jest.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      key.startsWith('errors.') ? `tr:${key}` : opts && 'count' in opts ? `${key}:${opts.count}` : key,
    i18n: { language: 'de' },
  }),
}));

jest.mock('../../../services/DocumentService', () => ({
  DocumentService: { inspectGitRepo: jest.fn() },
}));

const inspect = DocumentService.inspectGitRepo as jest.Mock;

const tree = {
  owner: 'o',
  repo: 'r',
  total_files: 3,
  max_file_bytes: 10 * 1024 * 1024,
  files: [
    { path: 'README.md', size: 10, selected: true, too_large: false },
    { path: 'logo.png', size: 10, selected: false, too_large: false },
    { path: 'big.pdf', size: 99999999, selected: false, too_large: true },
  ],
};

const submit = (url: string) => {
  fireEvent.change(screen.getByLabelText('pages.documents.git.urlLabel'), { target: { value: url } });
  fireEvent.click(screen.getByRole('button', { name: 'pages.documents.git.check' }));
};

describe('GitRepoImport', () => {
  beforeEach(() => jest.clearAllMocks());

  it('disables the check button while the URL is empty', () => {
    render(<GitRepoImport />);
    expect(screen.getByRole('button', { name: 'pages.documents.git.check' })).toBeDisabled();
  });

  it('shows the tree with the server-side preselection and disables oversized files', async () => {
    inspect.mockResolvedValue(tree);
    render(<GitRepoImport />);
    submit(' https://github.com/o/r ');

    await screen.findByTestId('git-file-tree');
    expect(inspect).toHaveBeenCalledWith('https://github.com/o/r');
    expect(screen.getByRole('checkbox', { name: /README\.md/ })).toBeChecked();
    expect(screen.getByRole('checkbox', { name: /logo\.png/ })).not.toBeChecked();
    expect(screen.getByRole('checkbox', { name: /big\.pdf/ })).toBeDisabled();
  });

  it('toggles files and supports select none / all', async () => {
    inspect.mockResolvedValue(tree);
    render(<GitRepoImport />);
    submit('https://github.com/o/r');
    await screen.findByTestId('git-file-tree');

    fireEvent.click(screen.getByRole('checkbox', { name: /logo\.png/ }));
    expect(screen.getByRole('checkbox', { name: /logo\.png/ })).toBeChecked();

    fireEvent.click(screen.getByRole('button', { name: 'pages.documents.git.selectNone' }));
    expect(screen.getByRole('checkbox', { name: /README\.md/ })).not.toBeChecked();

    fireEvent.click(screen.getByRole('button', { name: 'pages.documents.git.selectAll' }));
    expect(screen.getByRole('checkbox', { name: /logo\.png/ })).toBeChecked();
    expect(screen.getByRole('checkbox', { name: /big\.pdf/ })).not.toBeChecked();
  });

  it('shows the translated error and no tree on failure', async () => {
    inspect.mockRejectedValue(new AppError('documents_git_repo_unavailable', 'x', 404));
    render(<GitRepoImport />);
    submit('https://github.com/o/private');

    await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument());
    expect(screen.getByRole('alert')).toHaveTextContent('tr:errors.documents_git_repo_unavailable');
    expect(screen.queryByTestId('git-file-tree')).not.toBeInTheDocument();
  });
});
