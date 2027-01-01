/**
 * Erase a student with all results on request (EXAMCRAFT-410). Mount it per
 * student. The user confirms by typing the identifier; if the last login is too
 * old, the dialog leads through the login and the page reopens it afterwards.
 */
import React, { useEffect, useState } from 'react';
import {
  Alert,
  Button,
  Checkbox,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControlLabel,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import { useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { useLocation } from 'react-router-dom';

import { useAuth } from '../../contexts/AuthContext';
import { portfolioAssessmentsQueryKey } from '../../hooks/usePortfolioAssessment';
import { StudentsService } from '../../services/studentsService';
import { ApiError } from '../../services/submissionsService';
import type { ErasurePreview } from '../../types/student';
import { savePendingErasure } from './pendingErasure';
import { isStudentGone, studentErrorText } from './studentErrorText';

interface Props {
  studentId: number;
  onClose: () => void;
  onErased: (studentId: number) => void;
}

const COUNTS = ['results', 'assessments', 'documents', 'classes'] as const;
const NOTES = ['noteExport', 'noteAccess', 'noteStatistics', 'noteImport', 'noteFormerNames', 'noteCopies'] as const;

const EraseStudentDialog: React.FC<Props> = ({ studentId, onClose, onErased }) => {
  const { t } = useTranslation();
  const { user, login } = useAuth();
  const { pathname } = useLocation();
  const queryClient = useQueryClient();
  const [preview, setPreview] = useState<ErasurePreview | null>(null);
  const [identifier, setIdentifier] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const [erasing, setErasing] = useState(false);
  const [redirecting, setRedirecting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    StudentsService.getErasurePreview(studentId)
      .then((loaded) => {
        if (!cancelled) setPreview(loaded);
      })
      .catch((err) => {
        if (!cancelled) setError(studentErrorText(err, 'students_list_failed', t));
      });
    return () => {
      cancelled = true;
    };
  }, [studentId, reloadKey, t]);

  // Back from the login page through the browser history: the page may be
  // restored as it was, still waiting for the redirect.
  useEffect(() => {
    const onPageShow = (event: PageTransitionEvent) => {
      if (!event.persisted) return;
      setErasing(false);
      setRedirecting(false);
    };
    window.addEventListener('pageshow', onPageShow);
    return () => window.removeEventListener('pageshow', onPageShow);
  }, []);

  const canSubmit =
    preview !== null && confirmed && identifier.trim() === preview.external_id && !erasing;

  const handleClose = () => {
    if (!erasing) onClose();
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;
    setErasing(true);
    setError(null);
    try {
      await StudentsService.erase(studentId, identifier.trim());
    } catch (err) {
      if (err instanceof ApiError && err.errorCode === 'auth_reauth_required') {
        if (user) savePendingErasure(studentId, user.id);
        setRedirecting(true);
        login({ reauth: true, returnTo: pathname });
        return;
      }
      // Already gone, e.g. by a first attempt whose answer was lost.
      if (!isStudentGone(err)) {
        setError(studentErrorText(err, 'students_erasure_failed', t));
        setErasing(false);
        // Part of the data may be gone: show what is left.
        void queryClient.invalidateQueries({ queryKey: portfolioAssessmentsQueryKey });
        void queryClient.invalidateQueries({ queryKey: ['portfolioAssessment'] });
        setReloadKey((key) => key + 1);
        return;
      }
    }
    onErased(studentId);
  };

  return (
    <Dialog open onClose={handleClose} fullWidth maxWidth="sm">
      <form onSubmit={handleSubmit} noValidate>
        <DialogTitle>{t('auswertungen.studierende.eraseDialog.title')}</DialogTitle>
        <DialogContent>
          <Stack spacing={2}>
            {error && (
              <Alert severity="error" data-testid="erase-student-error">
                {error}
              </Alert>
            )}
            {redirecting && (
              <Alert severity="info" data-testid="erase-student-reauth">
                {t('auswertungen.studierende.eraseDialog.reauth')}
              </Alert>
            )}
            {!preview && !error && <CircularProgress sx={{ alignSelf: 'center' }} />}
            {preview && (
              <>
                <Typography sx={{ overflowWrap: 'anywhere' }}>
                  {t('auswertungen.studierende.eraseDialog.text', {
                    name: preview.display_name ?? preview.external_id,
                  })}
                </Typography>
                <ul className="list-disc pl-6" data-testid="erase-student-counts">
                  {COUNTS.map((kind) => (
                    <li key={kind}>
                      {t(`auswertungen.studierende.eraseDialog.${kind}`)}: {preview[kind]}
                    </li>
                  ))}
                </ul>
                <Alert severity="warning">
                  <ul className="list-disc pl-4">
                    {NOTES.map((note) => (
                      <li key={note}>{t(`auswertungen.studierende.eraseDialog.${note}`)}</li>
                    ))}
                  </ul>
                </Alert>
                <FormControlLabel
                  control={
                    <Checkbox
                      checked={confirmed}
                      onChange={(e) => setConfirmed(e.target.checked)}
                      disabled={erasing}
                      inputProps={
                        { 'data-testid': 'erase-student-retention' } as React.InputHTMLAttributes<HTMLInputElement>
                      }
                    />
                  }
                  label={t('auswertungen.studierende.eraseDialog.retention')}
                />
                <TextField
                  fullWidth
                  label={t('auswertungen.studierende.eraseDialog.identifierLabel')}
                  helperText={t('auswertungen.studierende.eraseDialog.identifierHelper', {
                    identifier: preview.external_id,
                  })}
                  value={identifier}
                  onChange={(e) => setIdentifier(e.target.value)}
                  disabled={erasing}
                  autoComplete="off"
                  inputProps={{ 'data-testid': 'erase-student-identifier' }}
                />
              </>
            )}
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={handleClose} disabled={erasing}>
            {t('common.cancel')}
          </Button>
          <Button
            type="submit"
            color="error"
            variant="contained"
            disabled={!canSubmit}
            data-testid="erase-student-submit"
          >
            {t('auswertungen.studierende.eraseDialog.submit')}
          </Button>
        </DialogActions>
      </form>
    </Dialog>
  );
};

export default EraseStudentDialog;
