/**
 * Hand-over of an assessment to a colleague (substitution, EXAMCRAFT-61).
 *
 * Only the owner sees it. After the hand-over the owner has no access any
 * more (the detail answers 404), so the detail and the list are dropped from
 * the cache and the user returns to the list.
 */
import React, { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogContentText,
  DialogTitle,
  MenuItem,
  Stack,
  TextField,
} from '@mui/material';
import { portfolioApi } from '../../api/portfolioApi';
import { translateError } from '../../errors';
import {
  portfolioAssessmentQueryKey,
  portfolioAssessmentsQueryKey,
} from '../../hooks/usePortfolioAssessment';
import type { PortfolioAssessmentDetail } from '../../types/portfolio';
import { PortfolioMutationError } from './PortfolioMutationError';

interface Props {
  assessment: PortfolioAssessmentDetail;
}

export const PortfolioTransferControl: React.FC<Props> = ({ assessment }) => {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [target, setTarget] = useState('');

  const targetsQuery = useQuery({
    queryKey: ['portfolioTransferTargets'],
    queryFn: () => portfolioApi.listTransferTargets(),
    enabled: open,
  });
  const targets = targetsQuery.data?.items ?? [];

  const transferMutation = useMutation({
    mutationFn: () => portfolioApi.transferAssessment(assessment.id, Number(target)),
    onSuccess: () => {
      navigate('/portfolio');
      queryClient.removeQueries({ queryKey: portfolioAssessmentQueryKey(assessment.id) });
      void queryClient.invalidateQueries({ queryKey: portfolioAssessmentsQueryKey });
    },
    // A 404/409 means the cached detail is outdated (other tab, new job).
    onError: () => {
      void queryClient.invalidateQueries({ queryKey: portfolioAssessmentQueryKey(assessment.id) });
    },
  });

  const close = () => {
    if (transferMutation.isPending) return;
    transferMutation.reset();
    setTarget('');
    setOpen(false);
  };

  return (
    <Box>
      <Button size="small" variant="outlined" onClick={() => setOpen(true)} data-testid="portfolio-transfer-open">
        {t('pages.portfolio.ingestion.transfer.button')}
      </Button>
      <Dialog open={open} onClose={close} maxWidth="xs" fullWidth>
        <DialogTitle>{t('pages.portfolio.ingestion.transfer.title')}</DialogTitle>
        <DialogContent>
          <Stack spacing={2} sx={{ pt: 1 }}>
            <DialogContentText>{t('pages.portfolio.ingestion.transfer.body')}</DialogContentText>
            <TextField
              select
              size="small"
              label={t('pages.portfolio.ingestion.transfer.label')}
              value={target}
              onChange={(e) => setTarget(e.target.value)}
              disabled={targets.length === 0}
              helperText={
                targetsQuery.isSuccess && targets.length === 0
                  ? t('pages.portfolio.ingestion.transfer.none')
                  : undefined
              }
              inputProps={{ 'data-testid': 'portfolio-transfer-target' }}
            >
              {targets.map((c) => (
                <MenuItem key={c.id} value={String(c.id)}>
                  {c.name}
                </MenuItem>
              ))}
            </TextField>
            {targetsQuery.isError && (
              <Button size="small" onClick={() => void targetsQuery.refetch()}>
                {t('pages.portfolio.detail.retry')}
              </Button>
            )}
            <PortfolioMutationError
              error={targetsQuery.error}
              message={
                targetsQuery.error
                  ? translateError(targetsQuery.error, t, 'errors.portfolio_assessment_transfer_targets_failed')
                  : ''
              }
            />
            <PortfolioMutationError
              error={transferMutation.error}
              message={
                transferMutation.error
                  ? translateError(transferMutation.error, t, 'errors.portfolio_assessment_transfer_failed')
                  : ''
              }
            />
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={close} disabled={transferMutation.isPending}>
            {t('pages.portfolio.ingestion.transfer.cancel')}
          </Button>
          <Button
            variant="contained"
            onClick={() => transferMutation.mutate()}
            disabled={target === '' || transferMutation.isPending}
            data-testid="portfolio-transfer-confirm"
          >
            {t('pages.portfolio.ingestion.transfer.confirm')}
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
};
