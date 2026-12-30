import React, { useCallback, useEffect, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogContentText,
  DialogTitle,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';
import { appErrorFromApiError, translateError } from '../../errors';
import { ResultRetentionService } from '../../services/ResultRetentionService';
import {
  ResultRetention,
  RetentionPeriods,
  RetentionPreview,
  UpcomingDeletions,
} from '../../types/resultRetention';

const K = 'pages.admin.resultRetention';

/** Which exams lose answers or results soon, so that they can be exported. */
const UpcomingDeletionsList: React.FC<{ upcoming: UpcomingDeletions }> = ({
  upcoming,
}) => {
  const { t, i18n } = useTranslation();
  const { days, answers, results, exams, hidden_exams: hidden } = upcoming;
  if (answers + results === 0) {
    return (
      <Typography data-testid="retention-upcoming">
        {t(`${K}.upcomingNone`, { days })}
      </Typography>
    );
  }
  return (
    <Box data-testid="retention-upcoming">
      <Typography variant="h6" component="h3">
        {t(`${K}.upcomingTitle`, { days })}
      </Typography>
      <Typography color="text.secondary">
        {t(`${K}.upcomingSummary`, { answers, results })}
      </Typography>
      {exams.length > 0 && (
        <TableContainer sx={{ maxHeight: 400 }}>
          <Table size="small" stickyHeader>
            <TableHead>
              <TableRow>
                <TableCell>{t(`${K}.upcomingExam`)}</TableCell>
                <TableCell>{t(`${K}.upcomingFrom`)}</TableCell>
                <TableCell align="right">{t(`${K}.upcomingAnswers`)}</TableCell>
                <TableCell align="right">{t(`${K}.upcomingResults`)}</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {exams.map((exam) => (
                <TableRow key={exam.exam_id}>
                  <TableCell>{exam.title}</TableCell>
                  <TableCell>
                    {/* Local midnight: a bare date would be read as UTC. */}
                    {new Date(`${exam.first_deletion}T00:00`).toLocaleDateString(
                      i18n.language,
                    )}
                  </TableCell>
                  <TableCell align="right">{exam.answers}</TableCell>
                  <TableCell align="right">{exam.results}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableContainer>
      )}
      {hidden > 0 && (
        <Typography variant="body2" color="text.secondary">
          {t(`${K}.upcomingHidden`, { exams: hidden })}
        </Typography>
      )}
    </Box>
  );
};

/** Retention periods for student answers and grades (EXAMCRAFT-301). */
const ResultRetentionSettings: React.FC = () => {
  const { t, i18n } = useTranslation();
  const [data, setData] = useState<ResultRetention | null>(null);
  const [answers, setAnswers] = useState('');
  const [grades, setGrades] = useState('');
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<RetentionPreview | null>(null);

  const show = useCallback((next: ResultRetention) => {
    setData(next);
    setAnswers(String(next.answer_retention_days));
    setGrades(String(next.grade_retention_days));
  }, []);

  useEffect(() => {
    let active = true;
    ResultRetentionService.get()
      .then((next) => active && show(next))
      .catch(
        (err) =>
          active &&
          setError(
            translateError(
              appErrorFromApiError(err, 'result_retention_load_failed'),
              t,
              'errors.result_retention_load_failed',
            ),
          ),
      );
    return () => {
      active = false;
    };
  }, [show, t]);

  if (!data) {
    return error ? <Alert severity="error">{error}</Alert> : <CircularProgress />;
  }

  const periods: RetentionPeriods = {
    answer_retention_days: Number(answers),
    grade_retention_days: Number(grades),
  };
  const inRange = (value: string) =>
    /^\d+$/.test(value) &&
    Number(value) >= data.min_retention_days &&
    Number(value) <= data.max_retention_days;
  const gradesShorter =
    inRange(answers) && inRange(grades) && Number(grades) < Number(answers);
  const valid = inRange(answers) && inRange(grades) && !gradesShorter;
  const changed =
    periods.answer_retention_days !== data.answer_retention_days ||
    periods.grade_retention_days !== data.grade_retention_days;

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      await action();
    } catch (err) {
      setError(
        translateError(
          appErrorFromApiError(err, 'result_retention_save_failed'),
          t,
          'errors.result_retention_save_failed',
        ),
      );
    } finally {
      setBusy(false);
    }
  };

  const save = (confirmed: boolean) =>
    run(async () => {
      setConfirm(null);
      show(await ResultRetentionService.update(periods, confirmed));
      setSaved(true);
    });

  // A shortening is shown with the number of affected results first.
  const submit = () =>
    run(async () => {
      const preview = await ResultRetentionService.preview(periods);
      if (preview.shortens) {
        setConfirm(preview);
        return;
      }
      show(await ResultRetentionService.update(periods, false));
      setSaved(true);
    });

  const field = (
    name: 'answers' | 'grades',
    value: string,
    onChange: (value: string) => void,
    defaultDays: number,
  ) => (
    <TextField
      label={t(`${K}.${name}Label`)}
      type="number"
      // The confirmed numbers must belong to the periods that are saved.
      disabled={busy || confirm !== null}
      value={value}
      onChange={(event) => {
        setSaved(false);
        onChange(event.target.value);
      }}
      error={!inRange(value) || (name === 'grades' && gradesShorter)}
      helperText={
        name === 'grades' && gradesShorter
          ? t('errors.result_retention_grade_shorter')
          : t(`${K}.rangeHint`, {
              min: data.min_retention_days,
              max: data.max_retention_days,
              default: defaultDays,
            })
      }
      inputProps={{
        min: data.min_retention_days,
        max: data.max_retention_days,
        'data-testid': `retention-${name}`,
      }}
      sx={{ maxWidth: 420 }}
    />
  );

  return (
    <Box data-testid="result-retention-settings">
      <Typography variant="h5" component="h2" gutterBottom>
        {t(`${K}.title`)}
      </Typography>
      <Typography color="text.secondary" sx={{ mb: 2 }}>
        {t(`${K}.intro`, { days: data.import_protection_days })}
      </Typography>
      <Stack spacing={2}>
        {data.active_from && (
          <Alert severity="warning" data-testid="retention-start">
            {t(`${K}.startsOn`, {
              date: new Date(data.active_from).toLocaleDateString(i18n.language),
            })}
          </Alert>
        )}
        <Alert severity="info" data-testid="retention-due">
          {t(`${K}.due`, {
            answers: data.answers_due,
            results: data.results_due,
          })}{' '}
          {t(`${K}.exportHint`)}
        </Alert>
        <UpcomingDeletionsList upcoming={data.upcoming} />
        {field('answers', answers, setAnswers, data.default_answer_retention_days)}
        {field('grades', grades, setGrades, data.default_grade_retention_days)}
        {error && <Alert severity="error">{error}</Alert>}
        {saved && <Alert severity="success">{t(`${K}.saved`)}</Alert>}
        <Box>
          <Button
            variant="contained"
            disabled={busy || !valid || !changed}
            onClick={submit}
          >
            {t(`${K}.save`)}
          </Button>
        </Box>
      </Stack>

      <Dialog open={confirm !== null} onClose={() => setConfirm(null)}>
        <DialogTitle>{t(`${K}.confirmTitle`)}</DialogTitle>
        <DialogContent>
          <DialogContentText>
            {t(`${K}.confirmText`, {
              answers: confirm?.answers_due ?? 0,
              results: confirm?.results_due ?? 0,
              days: data.shortening_grace_days,
            })}
          </DialogContentText>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setConfirm(null)}>{t(`${K}.cancel`)}</Button>
          <Button color="error" onClick={() => save(true)}>
            {t(`${K}.confirm`)}
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
};

export default ResultRetentionSettings;
