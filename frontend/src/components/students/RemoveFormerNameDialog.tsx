/**
 * Remove a stored former name (EXAMCRAFT-471). The application does not show
 * former names: the user types one they know and sees for whom it is stored.
 */
import React, { useState } from 'react';
import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  List,
  ListItem,
  ListItemText,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';

import { StudentsService } from '../../services/studentsService';
import type { ErasureCandidate } from '../../types/student';
import { studentErrorText } from './studentErrorText';

const MAX_LENGTH = 255;

interface Props {
  onClose: () => void;
}

const RemoveFormerNameDialog: React.FC<Props> = ({ onClose }) => {
  const { t } = useTranslation();
  const [name, setName] = useState('');
  // The list belongs to the name that was searched, so both are kept together.
  const [result, setResult] = useState<{ name: string; students: ErasureCandidate[] } | null>(
    null,
  );
  const [removed, setRemoved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const term = name.trim();

  const handleSearch = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!term || busy) return;
    setBusy(true);
    setError(null);
    setResult(null);
    setRemoved(false);
    try {
      setResult({ name: term, students: await StudentsService.searchFormerName(term) });
    } catch (err) {
      setError(studentErrorText(err, 'students_list_failed', t));
    } finally {
      setBusy(false);
    }
  };

  const handleRemove = async (searched: string, studentId: number) => {
    setBusy(true);
    setError(null);
    setRemoved(false);
    try {
      await StudentsService.removeFormerName(studentId, searched);
      setRemoved(true);
      setResult((prev) =>
        prev && { ...prev, students: prev.students.filter((s) => s.id !== studentId) },
      );
    } catch (err) {
      setError(studentErrorText(err, 'students_update_failed', t));
    } finally {
      setBusy(false);
    }
  };

  const handleClose = () => {
    if (!busy) onClose();
  };

  return (
    <Dialog open onClose={handleClose} fullWidth maxWidth="sm">
      <form onSubmit={handleSearch} noValidate>
        <DialogTitle>{t('auswertungen.studierende.formerNameDialog.title')}</DialogTitle>
        <DialogContent>
          <Stack spacing={2}>
            <Typography>{t('auswertungen.studierende.formerNameDialog.text')}</Typography>
            {error && (
              <Alert severity="error" data-testid="former-name-error">
                {error}
              </Alert>
            )}
            {removed && (
              <Alert severity="success" data-testid="former-name-removed">
                {t('auswertungen.studierende.formerNameDialog.done')}
              </Alert>
            )}
            <TextField
              autoFocus
              fullWidth
              label={t('auswertungen.studierende.formerNameDialog.nameLabel')}
              helperText={t('auswertungen.studierende.formerNameDialog.nameHelper')}
              value={name}
              onChange={(e) => {
                setName(e.target.value);
                setResult(null);
                setRemoved(false);
              }}
              disabled={busy}
              autoComplete="off"
              inputProps={{ 'data-testid': 'former-name-input', maxLength: MAX_LENGTH }}
            />
            {result && result.students.length === 0 && !removed && (
              <Alert severity="info" data-testid="former-name-empty">
                {t('auswertungen.studierende.formerNameDialog.empty')}
              </Alert>
            )}
            {result && result.students.length > 0 && (
              <>
                <Typography>{t('auswertungen.studierende.formerNameDialog.found')}</Typography>
                <List disablePadding>
                  {result.students.map((student) => (
                    <ListItem key={student.id} disableGutters>
                      <ListItemText
                        primary={student.display_name ?? student.external_id}
                        secondary={student.external_id}
                        sx={{ overflowWrap: 'anywhere' }}
                      />
                      <Button
                        color="error"
                        onClick={() => handleRemove(result.name, student.id)}
                        disabled={busy}
                        data-testid={`former-name-remove-${student.id}`}
                      >
                        {t('auswertungen.studierende.formerNameDialog.remove')}
                      </Button>
                    </ListItem>
                  ))}
                </List>
              </>
            )}
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={handleClose} disabled={busy}>
            {t('common.close')}
          </Button>
          <Button
            type="submit"
            variant="contained"
            disabled={!term || busy}
            data-testid="former-name-search"
          >
            {t('auswertungen.studierende.formerNameDialog.search')}
          </Button>
        </DialogActions>
      </form>
    </Dialog>
  );
};

export default RemoveFormerNameDialog;
