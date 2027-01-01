/**
 * «Studierende/n bearbeiten» (EXAMCRAFT-408). Mount it per student: the fields
 * start with the values of that student.
 */

import React, { useState } from 'react';
import {
  Alert,
  Button,
  Checkbox,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControlLabel,
  FormHelperText,
  Stack,
  TextField,
} from '@mui/material';
import { useTranslation } from 'react-i18next';

import { StudentsService } from '../../services/studentsService';
import type {
  StudentListItem,
  StudentRecord,
  StudentUpdatePayload,
} from '../../types/student';
import { isStudentGone, studentErrorText } from './studentErrorText';

const MAX_LENGTH = 255;

interface Props {
  student: StudentListItem;
  onClose: () => void;
  onUpdated: (student: StudentRecord) => void;
  /** The student no longer exists; the dialog stays open with the reason. */
  onGone: () => void;
}

const EditStudentDialog: React.FC<Props> = ({ student, onClose, onUpdated, onGone }) => {
  const { t } = useTranslation();
  const [externalId, setExternalId] = useState(student.external_id);
  const [displayName, setDisplayName] = useState(student.display_name ?? '');
  // The values the box was ticked for, see `mistaken`.
  const [tickedFor, setTickedFor] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Only changed fields are sent, so a correction of the name does not undo a
  // correction of the identifier made elsewhere in the meantime.
  const changes: StudentUpdatePayload = {};
  if (externalId.trim() !== student.external_id) {
    changes.external_id = externalId.trim();
  }
  if ((displayName.trim() || null) !== student.display_name) {
    changes.display_name = displayName.trim() || null;
  }

  // What would be kept as former values, as the user sees them here.
  const replaced: string[] = [];
  if (changes.external_id !== undefined) replaced.push(student.external_id);
  if (changes.display_name !== undefined && student.display_name) {
    replaced.push(student.display_name);
  }
  // A tick does not carry over to values that were not affected at the time.
  const replacedKey = JSON.stringify(replaced);
  const mistaken = replaced.length > 0 && tickedFor === replacedKey;

  const canSubmit =
    externalId.trim() !== '' && Object.keys(changes).length > 0 && !saving;

  const handleClose = () => {
    if (!saving) onClose();
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;
    setSaving(true);
    setError(null);
    let updated: StudentRecord;
    try {
      updated = await StudentsService.update(
        student.id,
        mistaken ? { ...changes, mistaken_values: replaced } : changes,
      );
    } catch (err) {
      setError(studentErrorText(err, 'students_update_failed', t));
      setSaving(false);
      if (isStudentGone(err)) onGone();
      return;
    }
    onUpdated(updated);
  };

  return (
    <Dialog open onClose={handleClose} fullWidth maxWidth="sm">
      <form onSubmit={handleSubmit} noValidate>
        <DialogTitle>{t('auswertungen.studierende.editDialog.title')}</DialogTitle>
        <DialogContent>
          <Stack spacing={2.5} sx={{ mt: 1 }}>
            {error && (
              <Alert severity="error" data-testid="edit-student-error">
                {error}
              </Alert>
            )}
            <TextField
              autoFocus
              required
              fullWidth
              label={t('auswertungen.studierende.createDialog.externalIdLabel')}
              value={externalId}
              onChange={(e) => setExternalId(e.target.value)}
              autoComplete="off"
              inputProps={{ 'data-testid': 'edit-student-external-id', maxLength: MAX_LENGTH }}
            />
            {changes.external_id !== undefined && (
              <Alert severity="warning" data-testid="edit-student-warning">
                {t('auswertungen.studierende.editDialog.externalIdWarning')}
              </Alert>
            )}
            <TextField
              fullWidth
              label={t('auswertungen.studierende.createDialog.displayNameLabel')}
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              autoComplete="off"
              inputProps={{ 'data-testid': 'edit-student-display-name', maxLength: MAX_LENGTH }}
            />
            {replaced.length > 0 && (
              <div>
                <FormControlLabel
                  control={
                    <Checkbox
                      checked={mistaken}
                      onChange={(e) => setTickedFor(e.target.checked ? replacedKey : null)}
                      disabled={saving}
                      inputProps={
                        {
                          'data-testid': 'edit-student-mistaken',
                          'aria-describedby': 'edit-student-mistaken-hint',
                        } as React.InputHTMLAttributes<HTMLInputElement>
                      }
                    />
                  }
                  label={t('auswertungen.studierende.editDialog.mistaken')}
                />
                <FormHelperText id="edit-student-mistaken-hint" sx={{ overflowWrap: 'anywhere' }}>
                  {replaced.length > 1 && (
                    <strong>
                      {t('auswertungen.studierende.editDialog.mistakenBoth', {
                        externalId: student.external_id,
                        name: student.display_name,
                      })}{' '}
                    </strong>
                  )}
                  {t('auswertungen.studierende.editDialog.mistakenHint')}
                </FormHelperText>
              </div>
            )}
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
            data-testid="edit-student-submit"
          >
            {t('auswertungen.studierende.editDialog.submit')}
          </Button>
        </DialogActions>
      </form>
    </Dialog>
  );
};

export default EditStudentDialog;
