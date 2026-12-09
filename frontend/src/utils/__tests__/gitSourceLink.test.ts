import { gitFileUrl, gitRepoName, shortSha } from '../gitSourceLink';
import type { DocumentGitSource } from '../../types/document';

const src = (o: Partial<DocumentGitSource> = {}): DocumentGitSource => ({
  type: 'git',
  repo_url: 'https://github.com/acme/course',
  branch: 'main',
  commit_sha: 'abcdef1234567890',
  path: 'docs/Kapitel 1/intro.md',
  ...o,
});

describe('gitSourceLink', () => {
  it('builds a commit-pinned GitHub blob URL with encoded path segments', () => {
    expect(gitFileUrl(src())).toBe(
      'https://github.com/acme/course/blob/abcdef1234567890/docs/Kapitel%201/intro.md',
    );
  });

  it('refuses non-GitHub or malformed repo URLs', () => {
    expect(gitFileUrl(src({ repo_url: 'javascript:alert(1)' }))).toBeNull();
    expect(gitFileUrl(src({ repo_url: 'https://evil.example/acme/course' }))).toBeNull();
    expect(gitFileUrl(src({ repo_url: 'https://github.com/acme/course/extra' }))).toBeNull();
  });

  it('returns null without commit or path', () => {
    expect(gitFileUrl(src({ commit_sha: undefined }))).toBeNull();
    expect(gitFileUrl(src({ path: undefined }))).toBeNull();
  });

  it('derives repo name and short sha', () => {
    expect(gitRepoName(src())).toBe('acme/course');
    expect(shortSha('abcdef1234567890')).toBe('abcdef1');
    expect(shortSha(undefined)).toBe('');
  });
});
