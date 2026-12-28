/**
 * Cached «is a GitHub token stored» status of the signed-in user, shared by
 * the upload step of an assessment and the profile page (EXAMCRAFT-70).
 *
 * The key carries the user id: impersonation swaps the user without a page
 * reload, and one user's status must not answer for another.
 */
import { useQueryClient } from '@tanstack/react-query';
import { useAuth } from '../contexts/AuthContext';
import type { PortfolioGithubCredentialStatus } from '../types/portfolio';

export function usePortfolioGithubCredentialCache() {
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const queryKey = ['portfolioGithubCredential', user?.id ?? null] as const;

  return {
    queryKey,
    /** After a successful save or delete. */
    setConfigured: async (configured: boolean) => {
      // A status request still running would overwrite this with the old state.
      await queryClient.cancelQueries({ queryKey });
      queryClient.setQueryData<PortfolioGithubCredentialStatus>(queryKey, { configured });
    },
    /** After a failed call the server state is unclear (timeout): reload it. */
    reload: () => {
      void queryClient.invalidateQueries({ queryKey });
    },
  };
}
