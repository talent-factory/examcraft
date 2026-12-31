/**
 * Confirmation for deleting a student (EXAMCRAFT-408). The server refuses while
 * results or assessments exist; its reason is shown here.
 */

import React, { useState } from 'react';
import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogContentText,
  DialogTitle,
} from '@mui/material';
import { useTranslation } from 'react-i18next';

import { StudentsService } from '../../services/studentsService';
import { ApiError } from '../../services/submissionsService';
import type { StudentListItem } from '../../types/student';
import { isStudentGone, studentErrorText } from './studentErrorText';

interface Props {
  student: StudentListItem;
  onClose: () => void;
  onDeleted: (studentId: number) => void;
  /** Offered when results or assessments stop the deletion (EXAMCRAFT-410). */
  onErase: (studentId: number) => void;
}

const DeleteStudentDialog: React.FC<Props> = ({ student, onClose, onDeleted, onErase }) => {
  const { t } = useTranslation();
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [blocked, setBlocked] = useState(false);

  const handleClose = () => {
    if (!deleting) onClose();
  };

  const handleDelete = async () => {
    setDeleting(true);
    setError(null);
    try {
      await StudentsService.delete(student.id);
    } catch (err) {
      // Already deleted, e.g. by a first attempt whose answer was lost.
      if (!isStudentGone(err)) {
        setError(studentErrorText(err, 'students_delete_failed', t));
        setBlocked(err instanceof ApiError && err.errorCode === 'students_delete_blocked');
        setDeleting(false);
        return;
      }
    }
    onDeleted(student.id);
  };

  return (
    <Dialog open onClose={handleClose} fullWidth maxWidth="sm">
      <DialogTitle>{t('auswertungen.studierende.deleteDialog.title')}</DialogTitle>
      <DialogContent>
        <DialogContentText sx={{ overflowWrap: 'anywhere' }}>
          {t('auswertungen.studierende.deleteDialog.text', {
            name: student.display_name ?? student.external_id,
          })}
        </DialogContentText>
        {error && (
          <Alert severity="error" sx={{ mt: 2 }} data-testid="delete-student-error">
            {error}
          </Alert>
        )}
      </DialogContent>
      <DialogActions>
        <Button onClick={handleClose} disabled={deleting}>
          {t('common.cancel')}
        </Button>
        {blocked ? (
          <Button
            color="error"
            onClick={() => onErase(student.id)}
            data-testid="delete-student-erase"
          >
            {t('auswertungen.studierende.deleteDialog.eraseAll')}
          </Button>
        ) : (
          <Button
            color="error"
            variant="contained"
            onClick={handleDelete}
            disabled={deleting}
            data-testid="delete-student-confirm"
          >
            {t('auswertungen.studierende.deleteDialog.submit')}
          </Button>
        )}
      </DialogActions>
    </Dialog>
  );
};

export default DeleteStudentDialog;
