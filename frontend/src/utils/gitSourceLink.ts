import type { DocumentGitSource } from '../types/document';

const GITHUB_REPO = /^https:\/\/github\.com\/[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;

/**
 * Link to the imported file on GitHub, pinned to the commit.
 * Returns null unless the stored repo URL is a plain github.com repo URL, so a
 * tampered source record can never produce a foreign or script link.
 */
export function gitFileUrl(source: DocumentGitSource): string | null {
  if (!GITHUB_REPO.test(source.repo_url) || !source.commit_sha || !source.path) {
    return null;
  }
  const path = source.path.split('/').map(encodeURIComponent).join('/');
  return `${source.repo_url}/blob/${encodeURIComponent(source.commit_sha)}/${path}`;
}

/** "owner/repo" from a github.com repo URL; falls back to the raw value. */
export function gitRepoName(source: DocumentGitSource): string {
  return source.repo_url.replace(/^https:\/\/github\.com\//, '');
}

export function shortSha(sha?: string): string {
  return sha ? sha.slice(0, 7) : '';
}
