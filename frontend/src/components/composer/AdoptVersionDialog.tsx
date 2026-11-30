import React, { useEffect, useMemo } from 'react';
import { useQueries } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  Button,
  Alert,
  CircularProgress,
} from '@mui/material';
import { appErrorFromAxios, translateError } from '../../errors';
import { ComposerService } from '../../services/ComposerService';
import type { ExamQuestion } from '../../types/composer';

interface AdoptVersionDialogProps {
  open: boolean;
  examId: number;
  /** Positions to re-pin; more than one means the bulk action. */
  positions: ExamQuestion[];
  pending: boolean;
  onClose: () => void;
  onConfirm: () => void;
}

const FALLBACK_CODE = 'exams_adopt_failed';

const formatValue = (value: unknown): string => {
  if (value === null || value === undefined || value === '') return '–';
  if (Array.isArray(value)) return value.map((v) => formatValue(v)).join('\n');
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
};

const AdoptVersionDialog: React.FC<AdoptVersionDialogProps> = ({
  open,
  examId,
  positions,
  pending,
  onClose,
  onConfirm,
}) => {
  const { t } = useTranslation();
  const diffs = useQueries({
    queries: positions.map((q) => ({
      queryKey: ['exam-version-diff', examId, q.id, q.question_version_id, q.newer_version?.id],
      queryFn: () => ComposerService.getVersionDiff(examId, q.id),
      enabled: open,
    })),
  });
  const loading = diffs.some((d) => d.isLoading);
  const failed = diffs.some((d) => d.isError);
  const bulk = positions.length > 1;
  // Name the cause (403, 404, network) of the first failed diff, not a generic text.
  const firstError = diffs.find((d) => d.isError)?.error;
  useEffect(() => {
    if (firstError) console.error('Loading the version diff failed', firstError);
  }, [firstError]);
  // Memoised: translateError logs on every call, and render runs often.
  const loadErrorText = useMemo(() => {
    const loadError = firstError ? appErrorFromAxios(firstError, FALLBACK_CODE) : null;
    // Only a code the backend sent is shown; the fallback (network, no body) gets the dialog text.
    return loadError && loadError.code !== FALLBACK_CODE
      ? translateError(loadError, t, 'composer.adoptDialog.loadError')
      : t('composer.adoptDialog.loadError');
  }, [firstError, t]);

  return (
    <Dialog open={open} onClose={pending ? undefined : onClose} maxWidth="md" fullWidth>
      <DialogTitle>
        {bulk
          ? t('composer.adoptDialog.titleBulk', { count: positions.length })
          : t('composer.adoptDialog.title')}
      </DialogTitle>
      <DialogContent dividers>
        <Alert severity="info" sx={{ mb: 2 }} data-testid="adopt-moodle-warning">
          {t('composer.adoptDialog.moodleWarning')}
        </Alert>
        <p className="text-sm text-gray-600 mb-3">{t('composer.adoptDialog.keepsPoints')}</p>

        {loading && (
          <div className="flex justify-center py-6">
            <CircularProgress size={24} />
          </div>
        )}
        {failed && (
          <Alert
            severity="error"
            sx={{ mb: 2 }}
            action={
              <Button color="inherit" size="small" disabled={diffs.some((d) => d.isFetching)} onClick={() => diffs.forEach((d) => d.isError && d.refetch())}>
                {t('composer.adoptDialog.retry')}
              </Button>
            }
          >
            {loadErrorText}
          </Alert>
        )}

        {positions.map((q, i) => {
          const diff = diffs[i]?.data;
          if (!diff) return null;
          const changed = diff.fields.filter((f) => f.changed);
          return (
            <section key={q.id} className="mb-4" data-testid={`adopt-diff-${q.id}`}>
              <h4 className="text-sm font-semibold text-gray-900 mb-1">
                {t('composer.adoptDialog.position', { position: q.position })}
                {': '}
                {t('composer.adoptDialog.versionChange', {
                  from: diff.pinned_version_number,
                  to: diff.current_version_number,
                })}
              </h4>
              {changed.length === 0 ? (
                <p className="text-sm text-gray-500">{t('composer.adoptDialog.noChanges')}</p>
              ) : (
                <div className="border border-gray-200 text-sm" role="table">
                  <div className="grid grid-cols-5 bg-gray-50 font-semibold" role="row">
                    <div className="p-2" role="columnheader">{t('composer.adoptDialog.field')}</div>
                    <div className="p-2 col-span-2" role="columnheader">
                      {t('composer.adoptDialog.pinned', { version: diff.pinned_version_number })}
                    </div>
                    <div className="p-2 col-span-2" role="columnheader">
                      {t('composer.adoptDialog.current', { version: diff.current_version_number })}
                    </div>
                  </div>
                  {changed.map((f) => (
                    <div key={f.field} className="grid grid-cols-5 border-t border-gray-200" role="row">
                      <div className="p-2 font-medium" role="cell">
                        {t(`composer.adoptDialog.fields.${f.field}`, { defaultValue: f.field })}
                      </div>
                      <div className="p-2 col-span-2 whitespace-pre-wrap bg-red-50" role="cell">
                        {formatValue(f.pinned)}
                      </div>
                      <div className="p-2 col-span-2 whitespace-pre-wrap bg-green-50" role="cell">
                        {formatValue(f.current)}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </section>
          );
        })}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} disabled={pending}>
          {t('composer.adoptDialog.cancel')}
        </Button>
        <Button
          variant="contained"
          onClick={onConfirm}
          disabled={pending || loading || failed || positions.length === 0}
        >
          {bulk
            ? t('composer.adoptDialog.confirmBulk', { count: positions.length })
            : t('composer.adoptDialog.confirm')}
        </Button>
      </DialogActions>
    </Dialog>
  );
};

export default AdoptVersionDialog;
