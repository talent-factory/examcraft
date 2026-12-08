import React, { useState } from 'react';
import { Alert, Button, Checkbox, CircularProgress, FormControlLabel, TextField, Typography } from '@mui/material';
import { useTranslation } from 'react-i18next';
import { DocumentService } from '../../services/DocumentService';
import { translateError } from '../../errors';
import { GitRepoTree } from '../../types/document';

const formatMb = (bytes: number): string => `${Math.round(bytes / (1024 * 1024))} MB`;

/**
 * Git import, step 1 (EXAMCRAFT-274): validate a public GitHub URL and show the
 * repository's file tree with a selection. Importing the selection follows.
 */
const GitRepoImport: React.FC = () => {
  const { t } = useTranslation();
  const [url, setUrl] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tree, setTree] = useState<GitRepoTree | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());

  const check = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoading(true);
    setError(null);
    setTree(null);
    try {
      const result = await DocumentService.inspectGitRepo(url.trim());
      setTree(result);
      setSelected(new Set(result.files.filter(f => f.selected).map(f => f.path)));
    } catch (err) {
      setError(translateError(err, t, 'errors.documents_git_clone_failed'));
    } finally {
      setLoading(false);
    }
  };

  const toggle = (path: string) =>
    setSelected(prev => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });

  const reset = () => {
    setTree(null);
    setSelected(new Set());
    setError(null);
  };

  return (
    <div data-testid="git-import">
      <h2 className="text-xl font-semibold text-gray-900 mb-1">{t('pages.documents.git.title')}</h2>
      <p className="text-gray-600 mb-4">{t('pages.documents.git.hint')}</p>
      <form onSubmit={check} className="flex gap-3 items-start">
        <TextField
          size="small"
          fullWidth
          label={t('pages.documents.git.urlLabel')}
          value={url}
          onChange={ev => setUrl(ev.target.value)}
          disabled={loading}
        />
        <Button type="submit" variant="contained" disabled={loading || !url.trim()}>
          {loading ? <CircularProgress size={20} aria-label={t('pages.documents.git.checking')} /> : t('pages.documents.git.check')}
        </Button>
      </form>

      {error && (
        <Alert severity="error" sx={{ mt: 2 }}>
          {error}
        </Alert>
      )}

      {tree && (
        <div className="mt-4">
          <div className="flex items-center justify-between mb-2">
            <Typography variant="subtitle1">
              {t('pages.documents.git.treeTitle', { owner: tree.owner, repo: tree.repo, count: tree.total_files })}
              {' · '}
              {t('pages.documents.git.selected', { count: selected.size })}
            </Typography>
            <div className="flex gap-2">
              <Button size="small" onClick={() => setSelected(new Set(tree.files.filter(f => !f.too_large).map(f => f.path)))}>
                {t('pages.documents.git.selectAll')}
              </Button>
              <Button size="small" onClick={() => setSelected(new Set())}>
                {t('pages.documents.git.selectNone')}
              </Button>
              <Button size="small" onClick={reset}>
                {t('pages.documents.git.clear')}
              </Button>
            </div>
          </div>
          {tree.files.length === 0 && (
            <Alert severity="warning" sx={{ mb: 1 }}>
              {t('pages.documents.git.empty')}
            </Alert>
          )}
          <ul className="max-h-96 overflow-auto border rounded p-2" data-testid="git-file-tree">
            {tree.files.map(f => (
              <li key={f.path}>
                <FormControlLabel
                  control={<Checkbox size="small" checked={selected.has(f.path)} disabled={f.too_large} onChange={() => toggle(f.path)} />}
                  label={
                    <span className="font-mono text-sm">
                      {f.path}
                      {f.too_large && (
                        <span className="text-red-600 ml-2">{t('pages.documents.git.tooLarge', { max: formatMb(tree.max_file_bytes) })}</span>
                      )}
                    </span>
                  }
                />
              </li>
            ))}
          </ul>
          <Alert severity="info" sx={{ mt: 2 }}>
            {t('pages.documents.git.importPending')}
          </Alert>
        </div>
      )}
    </div>
  );
};

export default GitRepoImport;
