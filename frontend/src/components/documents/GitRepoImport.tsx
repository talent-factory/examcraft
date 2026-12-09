import React, { useEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox, CircularProgress, FormControlLabel, LinearProgress, MenuItem, TextField, Typography } from '@mui/material';
import { useTranslation } from 'react-i18next';
import { DocumentService } from '../../services/DocumentService';
import { AppError, AppErrorCode, translateError } from '../../errors';
import { DocumentVisibility, GitImportJob, GitRepoTree } from '../../types/document';
import { OrgUnitsService } from '../../services/orgUnitsService';
import { OrgUnitOut } from '../../types/orgUnit';
import { useAuth } from '../../contexts/AuthContext';

const formatMb = (bytes: number): string => `${Math.round(bytes / (1024 * 1024))} MB`;

const POLL_INTERVAL_MS = 1500;
// A single failed poll (network blip) must not abandon a job that keeps running.
const MAX_POLL_FAILURES = 3;
const isFinished = (job: GitImportJob) => ['succeeded', 'partial', 'failed'].includes(job.status);

/**
 * Git import (EXAMCRAFT-274/275): validate a public GitHub URL, show the file
 * tree with a selection, then import the selected files asynchronously as
 * documents with the chosen visibility. Progress is polled; a failed file does
 * not stop the others.
 */
const GitRepoImport: React.FC = () => {
  const { t } = useTranslation();
  const [url, setUrl] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tree, setTree] = useState<GitRepoTree | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());

  const { user } = useAuth();
  const hasInstitution = Boolean(user?.institution_id);
  const [visibility, setVisibility] = useState<DocumentVisibility>(DocumentVisibility.PRIVATE);
  const [myOrgUnits, setMyOrgUnits] = useState<OrgUnitOut[]>([]);
  const [orgUnitsLoadFailed, setOrgUnitsLoadFailed] = useState(false);
  const [orgUnitId, setOrgUnitId] = useState<number | ''>('');
  const [job, setJob] = useState<GitImportJob | null>(null);
  const [starting, setStarting] = useState(false);
  const pollTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Bumped on reset/unmount/new run: a response that arrives afterwards is stale.
  const pollGeneration = useRef(0);
  const importing = starting || (job !== null && !isFinished(job));
  const teamIncomplete = visibility === DocumentVisibility.TEAM && orgUnitId === '';

  useEffect(() => {
    let cancelled = false;
    OrgUnitsService.mine()
      .then(res => {
        if (!cancelled) setMyOrgUnits(res.items);
      })
      .catch(err => {
        // eslint-disable-next-line no-console
        console.error('Failed to load Org-Unit memberships:', err);
        if (!cancelled) {
          setMyOrgUnits([]);
          setOrgUnitsLoadFailed(true);
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const stopPolling = () => {
    pollGeneration.current += 1;
    if (pollTimer.current) clearTimeout(pollTimer.current);
  };

  useEffect(() => stopPolling, []);

  const poll = (jobId: number, generation: number, failures = 0) => {
    pollTimer.current = setTimeout(async () => {
      try {
        const next = await DocumentService.getGitImport(jobId);
        if (generation !== pollGeneration.current) return;
        setJob(next);
        if (!isFinished(next)) poll(jobId, generation);
      } catch (err) {
        if (generation !== pollGeneration.current) return;
        if (failures + 1 < MAX_POLL_FAILURES) {
          poll(jobId, generation, failures + 1);
          return;
        }
        // The import itself may still be running on the server.
        setError(t('pages.documents.git.pollFailed'));
        setJob(null);
      }
    }, POLL_INTERVAL_MS);
  };

  const startImport = async () => {
    if (!tree) return;
    stopPolling();
    setStarting(true);
    setError(null);
    setJob(null);
    try {
      const started = await DocumentService.startGitImport({
        url,
        paths: tree.files.filter(f => selected.has(f.path)).map(f => f.path),
        visibility,
        org_unit_id: visibility === DocumentVisibility.TEAM ? Number(orgUnitId) : null,
      });
      setJob(started);
      poll(started.id, pollGeneration.current);
    } catch (err) {
      setError(translateError(err, t, 'errors.documents_git_internal_error'));
    } finally {
      setStarting(false);
    }
  };

  const check = async (e: React.FormEvent) => {
    e.preventDefault();
    stopPolling();
    setLoading(true);
    setError(null);
    setTree(null);
    setJob(null);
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
    stopPolling();
    setJob(null);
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
          <div className="flex flex-wrap items-center gap-3 mt-3">
            <TextField
              select
              size="small"
              label={t('pages.documents.git.visibility')}
              value={visibility}
              onChange={ev => setVisibility(ev.target.value as DocumentVisibility)}
              disabled={importing}
              error={orgUnitsLoadFailed}
              helperText={orgUnitsLoadFailed ? t('components.questionMetadata.orgUnitsLoadFailed') : undefined}
              sx={{ minWidth: 220 }}
            >
              <MenuItem value={DocumentVisibility.PRIVATE}>{t('components.documentUpload.visibilityPrivate')}</MenuItem>
              <MenuItem value={DocumentVisibility.TEAM} disabled={myOrgUnits.length === 0}>
                {t('components.documentUpload.visibilityTeam')}
              </MenuItem>
              <MenuItem value={DocumentVisibility.INSTITUTION} disabled={!hasInstitution}>
                {t('components.documentUpload.visibilityInstitution', { institution: user?.institution?.name ?? '' })}
              </MenuItem>
            </TextField>
            {visibility === DocumentVisibility.TEAM && (
              <TextField
                select
                size="small"
                label={t('components.documentUpload.orgUnitPickerPlaceholder')}
                value={orgUnitId}
                onChange={ev => setOrgUnitId(Number(ev.target.value))}
                disabled={importing}
                error={teamIncomplete}
                helperText={teamIncomplete ? t('pages.documents.git.teamRequired') : undefined}
                sx={{ minWidth: 220 }}
              >
                {myOrgUnits.map(ou => (
                  <MenuItem key={ou.id} value={ou.id}>
                    {ou.name}
                  </MenuItem>
                ))}
              </TextField>
            )}
            <Button variant="contained" onClick={startImport} disabled={importing || selected.size === 0 || teamIncomplete}>
              {importing ? t('pages.documents.git.importing') : t('pages.documents.git.import')}
            </Button>
          </div>
          {job && (
            <div className="mt-3" data-testid="git-import-progress">
              {!isFinished(job) && (
                <>
                  <LinearProgress
                    variant="determinate"
                    value={job.total_files ? (job.processed_files / job.total_files) * 100 : 0}
                  />
                  <Typography variant="body2" sx={{ mt: 0.5 }}>
                    {t('pages.documents.git.progress', { done: job.processed_files, total: job.total_files })}
                  </Typography>
                </>
              )}
              {isFinished(job) && job.error_code && (
                <Alert severity="error">{translateError(new AppError(job.error_code as AppErrorCode, '', 0, job.error_params ?? undefined), t, 'errors.documents_git_internal_error')}</Alert>
              )}
              {isFinished(job) && (!job.error_code || job.imported_files > 0) && (
                <Alert severity={job.failed_files === 0 && !job.error_code ? 'success' : 'warning'}>
                  {t('pages.documents.git.importDone', { imported: job.imported_files, failed: job.failed_files })}
                  {job.commit_sha && (
                    <div className="text-sm">{t('pages.documents.git.snapshot', { branch: job.branch, sha: job.commit_sha.slice(0, 7) })}</div>
                  )}
                </Alert>
              )}
              {job.results.some(r => r.status === 'failed') && (
                <ul className="mt-2 text-sm" data-testid="git-import-failures">
                  {job.results
                    .filter(r => r.status === 'failed')
                    .map(r => (
                      <li key={r.path}>
                        <span className="font-mono">{r.path}</span>: {t(`errors.${r.error_code ?? 'documents_upload_failed'}`, { defaultValue: t('errors.documents_upload_failed') })}
                      </li>
                    ))}
                </ul>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
};

export default GitRepoImport;
