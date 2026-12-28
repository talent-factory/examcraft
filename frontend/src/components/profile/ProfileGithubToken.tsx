/**
 * Profile section for the personal GitHub token of the portfolio assessment:
 * status, replace, delete (EXAMCRAFT-70).
 *
 * Deliberately not wrapped in `PortfolioGate`: after a downgrade the token
 * must stay deletable, as in the backend, where only saving is tier-gated.
 * A tier refusal on save shows up as the upgrade prompt in the form.
 *
 * Without `portfolio_assessments:manage` the section appears only while a
 * token is stored, and only offers to delete it: a role change must not
 * strand the secret.
 */
import React, { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useLocation } from 'react-router-dom';
import { useMutation, useQuery } from '@tanstack/react-query';
import {
  Alert,
  Box,
  Button,
  Chip,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogContentText,
  DialogTitle,
  Stack,
  Typography,
} from '@mui/material';
import { portfolioApi } from '../../api/portfolioApi';
import { useAuth } from '../../contexts/AuthContext';
import { translateError } from '../../errors';
import { usePortfolioGithubCredentialCache } from '../../hooks/usePortfolioGithubCredentialCache';
import { isFullDeployment } from '../../utils/deploymentMode';
import { PortfolioGithubTokenForm } from '../portfolio/PortfolioGithubTokenForm';
import { PortfolioMutationError } from '../portfolio/PortfolioMutationError';
import { PROFILE_GITHUB_TOKEN_ANCHOR } from '../portfolio/portfolioGithubToken';

const GithubTokenSection: React.FC<{ canManage: boolean }> = ({ canManage }) => {
  const { t } = useTranslation();
  const { hash } = useLocation();
  const credentialCache = usePortfolioGithubCredentialCache();
  const sectionRef = useRef<HTMLElement>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [savedNotice, setSavedNotice] = useState(false);

  const statusQuery = useQuery({
    queryKey: credentialCache.queryKey,
    queryFn: () => portfolioApi.getGithubCredentialStatus(),
    staleTime: 0,
  });
  // Undefined while unknown. Kept when a reload fails, so the token stays deletable.
  const configured = statusQuery.data?.configured;
  // Not `!isPending`: reloading after a failed load is pending again, and hiding
  // the form then would drop the typed token and the save error.
  const settled = statusQuery.isFetched;

  // React Router does not scroll to anchors on its own. Wait for the status:
  // before that the section has not reached its full height.
  useEffect(() => {
    if (settled && hash === `#${PROFILE_GITHUB_TOKEN_ANCHOR}`) {
      sectionRef.current?.scrollIntoView?.();
    }
  }, [hash, settled]);

  // Also covers a delete whose response got lost: the reload settles it.
  useEffect(() => {
    if (configured === false) setConfirmOpen(false);
  }, [configured]);

  const deleteMutation = useMutation({
    mutationFn: () => portfolioApi.deleteGithubCredential(),
    onMutate: () => setSavedNotice(false),
    onSuccess: () => credentialCache.setConfigured(false),
    onError: credentialCache.reload,
  });

  const openConfirm = () => {
    deleteMutation.reset();
    setConfirmOpen(true);
  };

  const closeConfirm = () => {
    if (!deleteMutation.isPending) setConfirmOpen(false);
  };

  // After deleting, keep the section to show the result. A failed status load
  // stays silent here: most people without the permission never had a token.
  if (!canManage && !configured && !deleteMutation.isSuccess) return null;

  return (
    <section
      ref={sectionRef}
      id={PROFILE_GITHUB_TOKEN_ANCHOR}
      aria-labelledby="github-token-heading"
      className="mt-6 scroll-mt-28 bg-white shadow rounded-lg"
      data-testid="profile-github-token"
    >
      <div className="px-6 py-4 border-b border-gray-200">
        <h2 id="github-token-heading" className="text-xl font-semibold text-gray-800">
          {t('profile.githubToken.title')}
        </h2>
      </div>
      <Stack spacing={2} sx={{ px: 3, py: 3 }}>
        <Typography variant="body2">{t('profile.githubToken.description')}</Typography>

        {statusQuery.isPending && <CircularProgress size={24} aria-label={t('profile.githubToken.loading')} />}

        {statusQuery.isError && (
          <Alert
            severity="error"
            action={
              <Button color="inherit" size="small" onClick={() => void statusQuery.refetch()}>
                {t('pages.portfolio.detail.retry')}
              </Button>
            }
          >
            {translateError(
              statusQuery.error,
              t,
              'errors.portfolio_assessment_github_credential_load_failed',
            )}
          </Alert>
        )}

        {configured !== undefined && (
          <Stack direction="row" spacing={1} alignItems="center">
            <Chip
              size="small"
              color={configured ? 'success' : 'default'}
              label={
                configured
                  ? t('profile.githubToken.configured')
                  : t('profile.githubToken.notConfigured')
              }
              data-testid="profile-github-token-status"
            />
            {configured && (
              <Button
                size="small"
                color="error"
                onClick={openConfirm}
                data-testid="profile-github-token-delete"
              >
                {t('pages.portfolio.ingestion.tokenDelete')}
              </Button>
            )}
          </Stack>
        )}

        {savedNotice && <Alert severity="success">{t('profile.githubToken.saved')}</Alert>}

        {canManage && settled && (
          <PortfolioGithubTokenForm
            intro={
              configured === undefined
                ? t('profile.githubToken.unknownHint')
                : configured
                  ? t('profile.githubToken.replaceHint')
                  : t('profile.githubToken.addHint')
            }
            onSaveStart={() => setSavedNotice(false)}
            onSaved={() => setSavedNotice(true)}
          />
        )}
      </Stack>

      <Dialog open={confirmOpen} onClose={closeConfirm} maxWidth="xs" fullWidth>
        <DialogTitle>{t('profile.githubToken.deleteTitle')}</DialogTitle>
        <DialogContent>
          <DialogContentText>{t('profile.githubToken.deleteBody')}</DialogContentText>
          <Box sx={{ mt: 1 }}>
            <PortfolioMutationError
              error={deleteMutation.error}
              message={
                deleteMutation.error
                  ? translateError(
                      deleteMutation.error,
                      t,
                      'errors.portfolio_assessment_github_credential_delete_failed',
                    )
                  : ''
              }
            />
          </Box>
        </DialogContent>
        <DialogActions>
          <Button onClick={closeConfirm} disabled={deleteMutation.isPending}>
            {t('profile.githubToken.cancel')}
          </Button>
          <Button
            color="error"
            variant="contained"
            onClick={() => deleteMutation.mutate()}
            disabled={deleteMutation.isPending}
            data-testid="profile-github-token-delete-confirm"
          >
            {t('pages.portfolio.ingestion.tokenDelete')}
          </Button>
        </DialogActions>
      </Dialog>
    </section>
  );
};

/** Renders nothing, and requests nothing, where the endpoint cannot answer. */
export const ProfileGithubToken: React.FC = () => {
  const { user, hasPermission } = useAuth();
  if (!isFullDeployment() || !user) return null;
  // Impersonation can end while the page is open: a typed token, an open delete
  // dialog or a notice must not carry over to the other user's account.
  return (
    <GithubTokenSection
      key={user.id}
      canManage={hasPermission('portfolio_assessments:manage')}
    />
  );
};
