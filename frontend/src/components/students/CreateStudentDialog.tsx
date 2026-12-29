/**
 * «Studierende/n erfassen» (EXAMCRAFT-402).
 *
 * Shared by the student list and «Neue Portfolio-Bewertung», so both create a
 * student under the same rules. The identifier is required and never generated:
 * the result import finds a student by exactly this value.
 */

import React, { useEffect, useState } from 'react';
import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Stack,
  TextField,
} from '@mui/material';
import { useTranslation } from 'react-i18next';

import { appErrorFromApiError, translateError } from '../../errors';
import { StudentsService } from '../../services/studentsService';
import { ApiError } from '../../services/submissionsService';
import type { CreatedStudent } from '../../types/student';

const MAX_LENGTH = 255;

interface Props {
  open: boolean;
  onClose: () => void;
  onCreated: (student: CreatedStudent) => void;
}

const CreateStudentDialog: React.FC<Props> = ({ open, onClose, onCreated }) => {
  const { t } = useTranslation();
  const [externalId, setExternalId] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (open) {
      setExternalId('');
      setDisplayName('');
      setError(null);
    }
  }, [open]);

  const canSubmit = externalId.trim() !== '' && !saving;

  const handleClose = () => {
    if (!saving) onClose();
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;
    setSaving(true);
    setError(null);
    let created: CreatedStudent;
    try {
      created = await StudentsService.create({
        external_id: externalId.trim(),
        display_name: displayName.trim() || null,
      });
    } catch (err) {
      setError(
        err instanceof ApiError && err.kind === 'network'
          ? t('errors.network')
          : translateError(
              appErrorFromApiError(err, 'students_create_failed'),
              t,
              'errors.students_create_failed',
            ),
      );
      return;
    } finally {
      setSaving(false);
    }
    onCreated(created);
  };

  return (
    <Dialog open={open} onClose={handleClose} fullWidth maxWidth="sm">
      <form onSubmit={handleSubmit} noValidate>
        <DialogTitle>{t('auswertungen.studierende.createDialog.title')}</DialogTitle>
        <DialogContent>
          <Stack spacing={2.5} sx={{ mt: 1 }}>
            {error && (
              <Alert severity="error" data-testid="create-student-error">
                {error}
              </Alert>
            )}
            <TextField
              autoFocus
              required
              fullWidth
              label={t('auswertungen.studierende.createDialog.externalIdLabel')}
              helperText={t('auswertungen.studierende.createDialog.externalIdHelper')}
              value={externalId}
              onChange={(e) => setExternalId(e.target.value)}
              autoComplete="off"
              inputProps={{ 'data-testid': 'create-student-external-id', maxLength: MAX_LENGTH }}
            />
            <TextField
              fullWidth
              label={t('auswertungen.studierende.createDialog.displayNameLabel')}
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              autoComplete="off"
              inputProps={{ 'data-testid': 'create-student-display-name', maxLength: MAX_LENGTH }}
            />
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={handleClose} disabled={saving}>
            {t('common.cancel')}
          </Button>
          <Button
            type="submit"
            variant="contained"
            disabled={!canSubmit}
            data-testid="create-student-submit"
          >
            {t('auswertungen.studierende.createDialog.submit')}
          </Button>
        </DialogActions>
      </form>
    </Dialog>
  );
};

export default CreateStudentDialog;
