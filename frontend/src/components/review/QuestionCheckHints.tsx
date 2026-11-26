/**
 * Display of the question-check hints (EXAMCRAFT-231, decision EXAMCRAFT-224).
 *
 * Wording is deliberate: the header says "automatic hints, no approval", and an
 * empty result reads "no findings", never "ok" or "checked". There is no seal.
 */
import React from 'react';
import { useTranslation } from 'react-i18next';
import { Alert, Box, CircularProgress, Typography } from '@mui/material';
import { QuestionCheckHint } from '../../types/review';

interface Props {
  hints: QuestionCheckHint[] | null;
  loading?: boolean;
  error?: string | null;
}

const QuestionCheckHints: React.FC<Props> = ({ hints, loading = false, error = null }) => {
  const { t } = useTranslation();
  return (
    <Box data-testid="question-check-hints" sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
      <Typography variant="subtitle2">{t('components.questionCheck.title')}</Typography>
      {loading && <CircularProgress size={20} />}
      {error && <Alert severity="warning">{error}</Alert>}
      {!loading && !error && hints !== null && hints.length === 0 && (
        <Typography variant="body2" color="text.secondary">
          {t('components.questionCheck.noFindings')}
        </Typography>
      )}
      {!loading &&
        hints?.map((hint, index) => (
          <Alert key={`${hint.rule}-${index}`} severity={hint.severity === 'warning' ? 'warning' : 'info'}>
            <strong>{t(`components.questionCheck.fields.${hint.field}`, hint.field)}:</strong> {hint.reason}
          </Alert>
        ))}
    </Box>
  );
};

export default QuestionCheckHints;
