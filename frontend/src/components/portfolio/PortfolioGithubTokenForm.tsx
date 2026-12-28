/**
 * Input for the viewer's personal GitHub token, shared by the upload step of
 * a portfolio assessment and the profile page (EXAMCRAFT-70).
 *
 * The backend never returns the token, only whether one is stored, so the
 * plaintext lives in this component's state until it is saved.
 */
import React, { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useMutation } from '@tanstack/react-query';
import { Box, Button, Stack, TextField, Typography } from '@mui/material';
import { portfolioApi } from '../../api/portfolioApi';
import { translateError } from '../../errors';
import { usePortfolioGithubCredentialCache } from '../../hooks/usePortfolioGithubCredentialCache';
import { PortfolioMutationError } from './PortfolioMutationError';

interface PortfolioGithubTokenFormProps {
  /** Translated sentence above the input. */
  intro: string;
  onSaveStart?: () => void;
  onSaved?: () => void;
}

export const PortfolioGithubTokenForm: React.FC<PortfolioGithubTokenFormProps> = ({
  intro,
  onSaveStart,
  onSaved,
}) => {
  const { t } = useTranslation();
  const credentialCache = usePortfolioGithubCredentialCache();
  const [token, setToken] = useState('');

  const saveMutation = useMutation({
    mutationFn: () => portfolioApi.setGithubCredential(token.trim()),
    onMutate: () => onSaveStart?.(),
    onSuccess: async () => {
      setToken('');
      await credentialCache.setConfigured(true);
      onSaved?.();
    },
    onError: credentialCache.reload,
  });

  return (
    <Box data-testid="portfolio-github-token-form">
      <Typography variant="body2" sx={{ mb: 1 }}>
        {intro}
      </Typography>
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} alignItems="flex-start">
        <TextField
          size="small"
          type="password"
          autoComplete="off"
          label={t('pages.portfolio.ingestion.tokenLabel')}
          value={token}
          onChange={(e) => setToken(e.target.value)}
          // The backend's `CredentialIn` caps at 255.
          inputProps={{ maxLength: 255, 'data-testid': 'portfolio-github-token-input' }}
          sx={{ flexGrow: 1 }}
        />
        <Button
          variant="outlined"
          onClick={() => saveMutation.mutate()}
          disabled={token.trim() === '' || saveMutation.isPending}
        >
          {t('pages.portfolio.ingestion.tokenSave')}
        </Button>
      </Stack>
      <Typography variant="caption" color="textSecondary" component="p" sx={{ mt: 0.5 }}>
        {t('pages.portfolio.ingestion.tokenHelp')}
      </Typography>
      <Box sx={{ mt: 1 }}>
        <PortfolioMutationError
          error={saveMutation.error}
          message={saveMutation.error ? translateError(saveMutation.error, t, 'errors.portfolio_assessment_github_credential_save_failed') : ''}
        />
      </Box>
    </Box>
  );
};
