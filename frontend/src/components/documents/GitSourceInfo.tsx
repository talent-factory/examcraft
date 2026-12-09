/**
 * GitSourceInfo — provenance line of a Git-imported document (EXAMCRAFT-277).
 * Renders nothing for uploaded documents.
 */
import React from 'react';
import { Box, Link, Typography } from '@mui/material';
import { useTranslation } from 'react-i18next';
import type { DocumentGitSource } from '../../types/document';
import { gitFileUrl, gitRepoName, shortSha } from '../../utils/gitSourceLink';

interface Props {
  source?: DocumentGitSource | null;
  /** Show only the file path (used for the question source reference). */
  pathOnly?: boolean;
}

const GitSourceInfo: React.FC<Props> = ({ source, pathOnly = false }) => {
  const { t } = useTranslation();
  if (!source || source.type !== 'git') return null;

  const url = gitFileUrl(source);
  const path = source.path ?? '';
  const pathNode = url ? (
    <Link
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      onClick={(e: React.MouseEvent) => e.stopPropagation()}
      aria-label={t('components.documentLibrary.gitSource.openOnGithub', { path })}
      sx={{ wordBreak: 'break-all' }}
    >
      {path}
    </Link>
  ) : (
    <span>{path}</span>
  );

  if (pathOnly) {
    return (
      <Typography variant="caption" color="text.secondary" component="div">
        {t('components.documentLibrary.gitSource.file')}: {pathNode}
      </Typography>
    );
  }

  return (
    <Box data-testid="git-source-info">
      <Typography variant="caption" color="text.secondary" component="div">
        {t('components.documentLibrary.gitSource.repo')}: {gitRepoName(source)}
        {source.commit_sha && (
          <>
            {' · '}
            {t('components.documentLibrary.gitSource.commit')}: {shortSha(source.commit_sha)}
          </>
        )}
      </Typography>
      <Typography variant="caption" color="text.secondary" component="div">
        {t('components.documentLibrary.gitSource.file')}: {pathNode}
      </Typography>
    </Box>
  );
};

export default GitSourceInfo;
