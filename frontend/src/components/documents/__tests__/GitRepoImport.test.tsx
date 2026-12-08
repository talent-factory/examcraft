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

    await screen.findByRole('alert');
    expect(screen.getByRole('alert')).toHaveTextContent('tr:errors.documents_git_repo_unavailable');
    expect(screen.queryByTestId('git-file-tree')).not.toBeInTheDocument();
  });

  it('falls back to the generic clone error for a non-AppError failure', async () => {
    inspect.mockRejectedValue(new Error('network down'));
    render(<GitRepoImport />);
    submit('https://github.com/o/r');

    await screen.findByRole('alert');
    expect(screen.getByRole('alert')).toHaveTextContent('tr:errors.documents_git_clone_failed');
  });

  it('shows a notice for an empty repository', async () => {
    inspect.mockResolvedValue({ ...tree, files: [], total_files: 0 });
    render(<GitRepoImport />);
    submit('https://github.com/o/empty');

    await screen.findByText('pages.documents.git.empty');
  });

  it('clears the tree on reset and on a later failed check', async () => {
    inspect.mockResolvedValueOnce(tree);
    render(<GitRepoImport />);
    submit('https://github.com/o/r');
    await screen.findByTestId('git-file-tree');

    fireEvent.click(screen.getByRole('button', { name: 'pages.documents.git.clear' }));
    expect(screen.queryByTestId('git-file-tree')).not.toBeInTheDocument();

    inspect.mockResolvedValueOnce(tree);
    submit('https://github.com/o/r');
    await screen.findByTestId('git-file-tree');

    inspect.mockRejectedValueOnce(new AppError('documents_git_repo_unavailable', 'x', 404));
    submit('https://github.com/o/other');
    await screen.findByRole('alert');
    expect(screen.queryByTestId('git-file-tree')).not.toBeInTheDocument();
  });

  it('tracks the selected count', async () => {
    inspect.mockResolvedValue(tree);
    render(<GitRepoImport />);
    submit('https://github.com/o/r');
    await screen.findByTestId('git-file-tree');
    expect(screen.getByText(/pages\.documents\.git\.selected:1/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('checkbox', { name: /logo\.png/ }));
    expect(screen.getByText(/pages\.documents\.git\.selected:2/)).toBeInTheDocument();
  });
});
