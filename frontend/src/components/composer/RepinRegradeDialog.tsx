import React, { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  Button,
  TextField,
} from '@mui/material';
import { appErrorFromAxios, translateError } from '../../errors';
import { ComposerService } from '../../services/ComposerService';
import type { ExamQuestion } from '../../types/composer';

interface RepinRegradeDialogProps {
  examId: number;
  question: ExamQuestion | null;
  pending: boolean;
  /** Translated error of the last failed attempt; the dialog stays open so the reason is kept. */
  error?: string | null;
  onCancel: () => void;
  onConfirm: (eqId: number, targetVersionId: number, reason: string) => void;
}

const formatValue = (value: unknown): string => {
  if (value === null || value === undefined || value === '') return '–';
  if (typeof value === 'string' || typeof value === 'number') return String(value);
  return JSON.stringify(value);
};

/**
 * EXAMCRAFT-212: confirmation for «re-pin and re-grade» on an exam with submissions.
 * Shows the field-wise version comparison, asks for a mandatory reason and names
 * the consequences before anything is changed.
 */
const RepinRegradeDialog: React.FC<RepinRegradeDialogProps> = ({
  examId,
  question,
  pending,
  error = null,
  onCancel,
  onConfirm,
}) => {
  const { t } = useTranslation();
  const [reason, setReason] = useState('');
  const eqId = question?.id ?? null;

  useEffect(() => {
    setReason('');
  }, [eqId]);

  const {
    data: diff,
    isError: diffError,
    error: diffErr,
    isFetching: diffFetching,
  } = useQuery({
    queryKey: ['exam-version-diff', examId, eqId],
    queryFn: () => ComposerService.getVersionDiff(examId, eqId as number),
    enabled: eqId !== null,
  });

  if (!question || !question.newer_version) return null;
  const target = question.newer_version;
  const changed = diff?.fields.filter((f) => f.changed) ?? [];
  // A cached diff from an earlier opening may describe another target version.
  // Only allow confirming once the diff shown is the one for the version sent.
  const diffMatchesTarget =
    !!diff && !diffFetching && diff.current_version_id === target.id;

  return (
    <Dialog open onClose={pending ? undefined : onCancel} fullWidth maxWidth="sm">
      <DialogTitle>{t('composer.repinDialog.title')}</DialogTitle>
      <DialogContent>
        <p className="text-sm text-gray-700 mb-3">
          {t('composer.repinDialog.intro', {
            position: question.position,
            from: question.version_number ?? '?',
            to: target.version_number,
          })}
        </p>
        <div data-testid="repin-diff" className="mb-3 space-y-2">
          {!diff && !diffError && (
            <p className="text-sm text-gray-500">{t('composer.repinDialog.loading')}</p>
          )}
          {diffError && (
            <p role="alert" className="text-sm text-red-700">
              {translateError(appErrorFromAxios(diffErr, 'exams_load_failed'), t, 'errors.exams_load_failed')}
            </p>
          )}
          {diff && changed.length === 0 && (
            <p className="text-sm text-gray-500">{t('composer.repinDialog.noChanges')}</p>
          )}
          {changed.map((f) => (
            <div key={f.field} className="text-sm border border-gray-200 rounded p-2">
              <div className="font-medium text-gray-700">
                {t(`composer.repinDialog.field_${f.field}`, { defaultValue: f.field })}
              </div>
              <div className="text-red-700">
                {t('composer.repinDialog.pinned')}: {formatValue(f.pinned)}
              </div>
              <div className="text-green-700">
                {t('composer.repinDialog.target')}: {formatValue(f.current)}
              </div>
            </div>
          ))}
        </div>
        <TextField
          label={t('composer.repinDialog.reasonLabel')}
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          required
          fullWidth
          multiline
          minRows={2}
          inputProps={{ maxLength: 500 }}
        />
        {error && (
          <p role="alert" className="text-sm text-red-700 mt-3">
            {error}
          </p>
        )}
        <p className="text-sm text-amber-800 bg-amber-50 border border-amber-200 rounded p-2 mt-3">
          {t('composer.repinDialog.consequence')}
        </p>
      </DialogContent>
      <DialogActions>
        <Button onClick={onCancel} disabled={pending}>
          {t('composer.repinDialog.cancel')}
        </Button>
        <Button
          variant="contained"
          disabled={pending || !diffMatchesTarget || reason.trim() === ''}
          onClick={() => onConfirm(question.id, target.id, reason.trim())}
        >
          {t('composer.repinDialog.confirm')}
        </Button>
      </DialogActions>
    </Dialog>
  );
};

export default RepinRegradeDialog;
