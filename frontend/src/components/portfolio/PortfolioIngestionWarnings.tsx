/**
 * Warnings of the last import (EXAMCRAFT-452): skipped files, files with hardly
 * any text, images. Shown once a later job has replaced the import in
 * `PortfolioJobPanel`, which lists them until then.
 */
import React from 'react';
import { useTranslation } from 'react-i18next';
import { Alert, Paper, Stack, Typography } from '@mui/material';
import type { PortfolioAssessmentDetail } from '../../types/portfolio';
import { PortfolioJobFileList } from './PortfolioJobFileList';
import { describePortfolioJobEntry } from './portfolioJobMessages';

export const PortfolioIngestionWarnings: React.FC<{
  assessment: Pick<PortfolioAssessmentDetail, 'job' | 'ingestion_warnings'>;
}> = ({ assessment }) => {
  const { t } = useTranslation();
  const warnings = assessment.ingestion_warnings ?? [];
  if (warnings.length === 0 || assessment.job?.job_type === 'ingest') return null;
  return (
    <Paper variant="outlined" sx={{ p: 2 }} data-testid="portfolio-ingestion-warnings">
      <Typography variant="subtitle2" gutterBottom>
        {t('pages.portfolio.job.ingestionMessages')}
      </Typography>
      <Stack spacing={1}>
        {warnings.map((entry, index) => (
          <Alert key={index} severity="warning">
            {describePortfolioJobEntry(entry, t)}
            <PortfolioJobFileList entry={entry} />
          </Alert>
        ))}
      </Stack>
    </Paper>
  );
};
