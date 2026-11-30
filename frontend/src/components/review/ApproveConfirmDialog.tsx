/**
 * Mandatory confirmation before approving (EXAMCRAFT-231, decision EXAMCRAFT-224).
 *
 * The automatic check is not a review: approving requires the explicit
 * statement that the question was reviewed by a person. Hints are shown, but
 * they never block.
 */
import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  Button, Checkbox, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, Typography,
} from '@mui/material';
import { QuestionCheckHint } from '../../types/review';
import QuestionCheckHints from './QuestionCheckHints';

interface Props {
  open: boolean;
  hints: QuestionCheckHint[] | null;
  hintsLoading: boolean;
  hintsError: string | null;
  busy: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

const ApproveConfirmDialog: React.FC<Props> = ({
  open, hints, hintsLoading, hintsError, busy, onConfirm, onCancel,
}) => {
  const { t } = useTranslation();
  const [confirmed, setConfirmed] = useState(false);

  useEffect(() => {
    if (open) setConfirmed(false);
  }, [open]);

  return (
    <Dialog open={open} onClose={busy ? undefined : onCancel} fullWidth maxWidth="sm">
      <DialogTitle>{t('components.questionCheck.approveTitle')}</DialogTitle>
      <DialogContent sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
        <Typography variant="body2" color="text.secondary">
          {t('components.questionCheck.notEquivalent')}
        </Typography>
        <QuestionCheckHints hints={hints} loading={hintsLoading} error={hintsError} />
        <FormControlLabel
          control={
            <Checkbox checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
          }
          label={t('components.questionCheck.confirmReviewed')}
        />
      </DialogContent>
      <DialogActions>
        <Button onClick={onCancel} disabled={busy}>
          {t('components.questionCheck.cancel')}
        </Button>
        <Button
          variant="contained"
          color="success"
          onClick={onConfirm}
          disabled={!confirmed || busy || hintsLoading}
        >
          {t('components.questionCard.approveBtn')}
        </Button>
      </DialogActions>
    </Dialog>
  );
};

export default ApproveConfirmDialog;
