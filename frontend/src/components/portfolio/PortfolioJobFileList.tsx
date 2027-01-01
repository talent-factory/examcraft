/** The files a job message or phase warning is about. */
import React from 'react';
import { useTranslation } from 'react-i18next';
import { Box, Typography } from '@mui/material';
import type { PortfolioJobLogEntry } from '../../types/portfolio';
import { portfolioJobEntryFiles } from './portfolioJobMessages';

export const PortfolioJobFileList: React.FC<{ entry: PortfolioJobLogEntry }> = ({ entry }) => {
  const { t } = useTranslation();
  const files = portfolioJobEntryFiles(entry);
  if (files.length === 0) return null;
  const more = typeof entry.paths_total === 'number' ? entry.paths_total - files.length : 0;
  return (
    <Box component="ul" sx={{ m: 0, mt: 0.5, pl: 2.5, maxHeight: 240, overflowY: 'auto' }}>
      {files.map((file) => (
        <li key={file}>
          <Typography variant="body2" component="span" sx={{ fontFamily: 'monospace' }}>
            {file}
          </Typography>
        </li>
      ))}
      {more > 0 && <li>{t('pages.portfolio.job.moreFiles', { count: more })}</li>}
    </Box>
  );
};
