/** Job codes and profile link shared by everything that deals with the GitHub token. */
import type { PortfolioJobLogEntry } from '../../types/portfolio';

/** Anchor of the token section on the profile page. */
export const PROFILE_GITHUB_TOKEN_ANCHOR = 'github-token';
export const PROFILE_GITHUB_TOKEN_PATH = `/profile#${PROFILE_GITHUB_TOKEN_ANCHOR}`;

const TOKEN_MISSING_CODE = 'portfolio_github_token_missing';

/** Job codes that a stored token caused and only a new one can fix. */
const TOKEN_REJECTED_CODES: ReadonlySet<string> = new Set([
  'portfolio_github_auth_failed',
  'portfolio_github_token_decrypt_failed',
]);

/** True if the job failed because the stored token did not work. */
export function isGithubTokenRejected(entry: PortfolioJobLogEntry): boolean {
  return typeof entry?.code === 'string' && TOKEN_REJECTED_CODES.has(entry.code);
}

/** True if the token is the cause at all: missing, unreadable or refused. */
export function isGithubTokenJobEntry(entry: PortfolioJobLogEntry): boolean {
  return entry?.code === TOKEN_MISSING_CODE || isGithubTokenRejected(entry);
}
