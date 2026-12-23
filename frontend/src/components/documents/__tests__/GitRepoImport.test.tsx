/**
 * Tests for GitRepoImport (EXAMCRAFT-274): URL check, file tree, selection, errors.
 */
import React from 'react';
import { render, screen, fireEvent, act } from '@testing-library/react';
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
  DocumentService: { inspectGitRepo: jest.fn(), startGitImport: jest.fn(), getGitImport: jest.fn() },
}));

jest.mock('../../../services/orgUnitsService', () => ({
  OrgUnitsService: { mine: jest.fn().mockResolvedValue({ items: [{ id: 7, name: 'Team A' }] }) },
}));

let mockUser: { institution_id: number | null; institution?: { name: string } } = {
  institution_id: 1,
  institution: { name: 'Musterschule' },
};
jest.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({ user: mockUser }),
}));

const inspect = DocumentService.inspectGitRepo as jest.Mock;
const startImport = DocumentService.startGitImport as jest.Mock;
const getImport = DocumentService.getGitImport as jest.Mock;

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

  describe('import (EXAMCRAFT-275)', () => {
    const job = (over: Record<string, unknown> = {}) => ({
      id: 5,
      status: 'queued',
      repo_url: 'https://github.com/o/r',
      total_files: 1,
      processed_files: 0,
      imported_files: 0,
      failed_files: 0,
      results: [],
      ...over,
    });

    const open = async () => {
      inspect.mockResolvedValue(tree);
      render(<GitRepoImport />);
      submit('https://github.com/o/r');
      await screen.findByTestId('git-file-tree');
    };

    beforeEach(() => {
      jest.useFakeTimers();
      mockUser = { institution_id: 1, institution: { name: 'Musterschule' } };
    });
    afterEach(() => jest.useRealTimers());

    it('starts the import with the selected paths and the default private visibility', async () => {
      startImport.mockResolvedValue(job());
      getImport.mockResolvedValue(job({ status: 'succeeded', processed_files: 1, imported_files: 1 }));
      await open();

      fireEvent.click(screen.getByRole('button', { name: 'pages.documents.git.import' }));
      await screen.findByTestId('git-import-progress');
      expect(startImport).toHaveBeenCalledWith({
        url: 'https://github.com/o/r',
        paths: ['README.md'],
        visibility: 'private',
        org_unit_id: null,
      });

      await act(async () => {
        jest.advanceTimersByTime(1600);
      });
      await screen.findByText(/pages\.documents\.git\.importDone/);
      expect(getImport).toHaveBeenCalledWith(5);
    });

    it('lists failed files with their translated reason and keeps polling until finished', async () => {
      startImport.mockResolvedValue(job({ status: 'running' }));
      getImport
        .mockResolvedValueOnce(job({ status: 'running', processed_files: 1 }))
        .mockResolvedValueOnce(
          job({
            status: 'partial',
            processed_files: 1,
            failed_files: 1,
            results: [{ path: 'README.md', status: 'failed', error_code: 'documents_git_file_unsupported' }],
          }),
        );
      await open();
      fireEvent.click(screen.getByRole('button', { name: 'pages.documents.git.import' }));
      await screen.findByTestId('git-import-progress');

      await act(async () => {
        jest.advanceTimersByTime(1600);
      });
      await act(async () => {
        jest.advanceTimersByTime(1600);
      });
      const failures = await screen.findByTestId('git-import-failures');
      expect(failures).toHaveTextContent('README.md');
      expect(failures).toHaveTextContent('tr:errors.documents_git_file_unsupported');
      expect(getImport).toHaveBeenCalledTimes(2);
    });

    it('shows the translated job-level error', async () => {
      startImport.mockResolvedValue(job({ status: 'running' }));
      getImport.mockResolvedValue(job({ status: 'failed', error_code: 'documents_git_repo_unavailable' }));
      await open();
      fireEvent.click(screen.getByRole('button', { name: 'pages.documents.git.import' }));
      await screen.findByTestId('git-import-progress');
      await act(async () => {
        jest.advanceTimersByTime(1600);
      });
      await screen.findByText('tr:errors.documents_git_repo_unavailable');
    });

    it('tolerates a single failed poll and keeps going', async () => {
      startImport.mockResolvedValue(job({ status: 'running' }));
      getImport
        .mockRejectedValueOnce(new Error('blip'))
        .mockResolvedValueOnce(job({ status: 'succeeded', processed_files: 1, imported_files: 1 }));
      await open();
      fireEvent.click(screen.getByRole('button', { name: 'pages.documents.git.import' }));
      await screen.findByTestId('git-import-progress');

      await act(async () => {
        jest.advanceTimersByTime(1600);
      });
      await act(async () => {
        jest.advanceTimersByTime(1600);
      });
      await screen.findByText(/pages\.documents\.git\.importDone/);
      expect(screen.queryByText(/pages\.documents\.git\.pollFailed/)).not.toBeInTheDocument();
    });

    it('gives up after repeated poll failures with a hint that the import may still run', async () => {
      startImport.mockResolvedValue(job({ status: 'running' }));
      getImport.mockRejectedValue(new Error('down'));
      await open();
      fireEvent.click(screen.getByRole('button', { name: 'pages.documents.git.import' }));
      await screen.findByTestId('git-import-progress');
      for (let i = 0; i < 3; i += 1) {
        await act(async () => {
          jest.advanceTimersByTime(1600);
        });
      }
      await screen.findByText('pages.documents.git.pollFailed');
      expect(getImport).toHaveBeenCalledTimes(3);
    });

    it('stops polling when unmounted, even with a request in flight', async () => {
      startImport.mockResolvedValue(job({ status: 'running' }));
      let resolveInFlight: (v: unknown) => void = () => undefined;
      getImport.mockReturnValue(new Promise(res => { resolveInFlight = res; }));
      inspect.mockResolvedValue(tree);
      const { unmount } = render(<GitRepoImport />);
      submit('https://github.com/o/r');
      await screen.findByTestId('git-file-tree');
      fireEvent.click(screen.getByRole('button', { name: 'pages.documents.git.import' }));
      await screen.findByTestId('git-import-progress');
      await act(async () => {
        jest.advanceTimersByTime(1600);
      });
      expect(getImport).toHaveBeenCalledTimes(1);

      unmount();
      await act(async () => {
        resolveInFlight(job({ status: 'running' }));
        jest.advanceTimersByTime(10000);
      });
      expect(getImport).toHaveBeenCalledTimes(1);
    });

    it('shows the start error and does not poll', async () => {
      startImport.mockRejectedValue(new AppError('documents_git_queue_unavailable', 'x', 503));
      await open();
      fireEvent.click(screen.getByRole('button', { name: 'pages.documents.git.import' }));
      await screen.findByRole('alert');
      expect(screen.getByRole('alert')).toHaveTextContent('tr:errors.documents_git_queue_unavailable');
      expect(getImport).not.toHaveBeenCalled();
    });

    it('disables the import button without a selection', async () => {
      await open();
      fireEvent.click(screen.getByRole('button', { name: 'pages.documents.git.selectNone' }));
      expect(screen.getByRole('button', { name: 'pages.documents.git.import' })).toBeDisabled();
    });

    it('requires an org unit for team visibility and sends it', async () => {
      startImport.mockResolvedValue(job());
      getImport.mockResolvedValue(job());
      await open();

      fireEvent.mouseDown(screen.getByLabelText('pages.documents.git.visibility'));
      fireEvent.click(await screen.findByRole('option', { name: 'components.documentUpload.visibilityTeam' }));
      expect(screen.getByRole('button', { name: 'pages.documents.git.import' })).toBeDisabled();

      fireEvent.mouseDown(screen.getByLabelText('components.documentUpload.orgUnitPickerPlaceholder'));
      fireEvent.click(await screen.findByRole('option', { name: 'Team A' }));
      fireEvent.click(screen.getByRole('button', { name: 'pages.documents.git.import' }));
      await screen.findByTestId('git-import-progress');
      expect(startImport).toHaveBeenCalledWith(expect.objectContaining({ visibility: 'team', org_unit_id: 7 }));
    });

    it('disables institution visibility without an institution', async () => {
      mockUser = { institution_id: null };
      await open();
      fireEvent.mouseDown(screen.getByLabelText('pages.documents.git.visibility'));
      expect(await screen.findByRole('option', { name: /visibilityInstitution/ })).toHaveAttribute('aria-disabled', 'true');
    });
  });
});
