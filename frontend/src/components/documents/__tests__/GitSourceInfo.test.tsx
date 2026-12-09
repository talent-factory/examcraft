import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import GitSourceInfo from '../GitSourceInfo';

jest.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, opts?: { path?: string }) => (opts?.path ? `${key}:${opts.path}` : key),
  }),
}));

const source = {
  type: 'git' as const,
  repo_url: 'https://github.com/acme/course',
  branch: 'main',
  commit_sha: 'abcdef1234567890',
  path: 'docs/intro.md',
};

describe('GitSourceInfo', () => {
  it('renders nothing for uploaded documents', () => {
    const { container } = render(<GitSourceInfo source={null} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('shows repo, short commit and a GitHub link to the file', () => {
    render(<GitSourceInfo source={source} />);
    expect(screen.getByText(/acme\/course/)).toBeInTheDocument();
    expect(screen.getByText(/abcdef1$/)).toBeInTheDocument();
    const link = screen.getByRole('link');
    expect(link).toHaveTextContent('docs/intro.md');
    expect(link).toHaveAttribute(
      'href',
      'https://github.com/acme/course/blob/abcdef1234567890/docs/intro.md',
    );
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  });

  it('pathOnly shows the file path but not repo or commit', () => {
    render(<GitSourceInfo source={source} pathOnly />);
    expect(screen.getByRole('link')).toHaveTextContent('docs/intro.md');
    expect(screen.queryByText(/acme\/course/)).not.toBeInTheDocument();
  });

  it('falls back to plain text when the repo URL is not GitHub', () => {
    render(<GitSourceInfo source={{ ...source, repo_url: 'https://evil.example/a/b' }} pathOnly />);
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(screen.getByText('docs/intro.md')).toBeInTheDocument();
  });
});
