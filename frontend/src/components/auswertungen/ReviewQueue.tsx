/**
 * Review queue (Spec 6.4 / TF-334).
 *
 * Lists all ``status='proposed'`` grades for ``open_ended`` answers
 * of the selected exam. Sorted by confidence (NULL + low first —
 * that's where the teacher's attention is needed). Filters:
 * confidence range, question, student. Actions per entry: approve,
 * override (opens inline editor), "in context" (hand-off to the
 * submissions detail view).
 *
 * Bulk action: explicitly triggered, only for the grades the teacher ticked
 * (no auto-approve, per Spec 6.4 scope). EXAMCRAFT-49 removed the
 * confidence-threshold path; the server rejects it as well.
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  Alert,
  Box,
  Button,
  Card,
  CardActions,
  CardContent,
  Checkbox,
  Chip,
  CircularProgress,
  Divider,
  FormControl,
  InputLabel,
  MenuItem,
  Select,
  Slider,
  Snackbar,
  Stack,
  Typography,
} from '@mui/material';
import {
  CheckCircle as ApproveIcon,
  Edit as OverrideIcon,
  OpenInNew as ContextIcon,
  Refresh as RegradeIcon,
} from '@mui/icons-material';

import { GradesService } from '../../services/gradesService';
import { translateError } from '../../errors';
import { ApiError } from '../../services/submissionsService';
import { ReviewQueueItem } from '../../types/submission';
import OverrideGradeDialog from './OverrideGradeDialog';
import MarkdownRenderer from '../MarkdownRenderer';
import AiNotice from '../common/AiNotice';
import StudentAnswerText from '../common/StudentAnswerText';
import QuotaBanner, { isQuotaError } from './QuotaBanner';
import TierLockedHint, { EVALUATION_UPGRADE_TIER } from './TierLockedHint';
import { useFeatures } from '../../hooks/useFeatures';
import { useViewedTracker } from '../../hooks/useViewedTracker';
import { markdownToPlainText } from '../../utils/inlineMarkdown';

const SNACKBAR_AUTOHIDE_MS = 5000;

interface Props {
  examId: number;
  /** Optional callback when the user picks "in context" — parent can
   *  open the submissions detail drawer for the linked submission. */
  onOpenSubmission?: (submissionId: number) => void;
  /** Optional notify on counts so the parent tab label can update. */
  onTotalChange?: (total: number) => void;
}

const ReviewQueue: React.FC<Props> = ({
  examId,
  onOpenSubmission,
  onTotalChange,
}) => {
  const { t } = useTranslation();

  const [items, setItems] = useState<ReviewQueueItem[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [confidenceMin, setConfidenceMin] = useState(0);
  const [confidenceMax, setConfidenceMax] = useState(100);
  const [questionFilter, setQuestionFilter] = useState<number | ''>('');
  const [studentFilter, setStudentFilter] = useState<number | ''>('');
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [bulkBusy, setBulkBusy] = useState(false);
  const [overrideItem, setOverrideItem] = useState<ReviewQueueItem | null>(null);
  const [regradingId, setRegradingId] = useState<number | null>(null);
  const [snack, setSnack] = useState<string | null>(null);
  const [snackErr, setSnackErr] = useState<string | null>(null);
  // Tier gate on bulk-approve (Pro+, TF-970): a 402 gets the upgrade banner
  // instead of the generic action-failure snackbar.
  const [quotaError, setQuotaError] = useState<ApiError | null>(null);
  // Known up front since TF-1055; unknown limits leave the bar enabled and
  // the 402 above as the fallback.
  const { evaluationLimits } = useFeatures();
  const bulkLocked = evaluationLimits !== null && !evaluationLimits.review_bulk;

  // EXAMCRAFT-49: bulk approval needs proof that the teacher looked at a card.
  // ``viewedIds`` mirrors the server state (``item.viewed``) plus cards the
  // tracker reported since the last reload.
  const [viewedIds, setViewedIds] = useState<Set<number>>(new Set());
  const viewedRef = useRef(viewedIds);
  viewedRef.current = viewedIds;
  const pendingViewed = useRef(new Set<number>());
  const flushTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const flushViewed = useCallback(async () => {
    flushTimer.current = null;
    const ids = Array.from(pendingViewed.current);
    pendingViewed.current.clear();
    if (ids.length === 0) return;
    try {
      await GradesService.markViewed({ examId, gradeIds: ids });
      setViewedIds((prev) => new Set([...prev, ...ids]));
    } catch (err) {
      setSnackErr(translateError(err, t, 'auswertungen.exam.review.actionFailure'));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [examId]);

  const trackViewed = useViewedTracker(
    (id) => {
      pendingViewed.current.add(id);
      if (flushTimer.current === null) {
        flushTimer.current = setTimeout(flushViewed, 400);
      }
    },
    (id) => viewedRef.current.has(id) || pendingViewed.current.has(id),
  );

  useEffect(
    () => () => {
      if (flushTimer.current) clearTimeout(flushTimer.current);
    },
    [],
  );

  const reload = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const result = await GradesService.getReviewQueue(examId, {
        confidence_min: confidenceMin > 0 ? confidenceMin / 100 : undefined,
        confidence_max: confidenceMax < 100 ? confidenceMax / 100 : undefined,
        question_id: questionFilter === '' ? undefined : questionFilter,
        student_id: studentFilter === '' ? undefined : studentFilter,
      });
      setItems(result.items);
      setTotal(result.total);
      setViewedIds(
        (prev) =>
          new Set(
            result.items
              .filter((it) => it.viewed || prev.has(it.grade_id))
              .map((it) => it.grade_id),
          ),
      );
      onTotalChange?.(result.total);
      // Prune selection — vanished IDs are no longer selectable.
      setSelected((prev) => {
        const next = new Set<number>();
        for (const it of result.items) {
          if (prev.has(it.grade_id)) next.add(it.grade_id);
        }
        return next;
      });
    } catch (err) {
      setError(translateError(err, t, 'auswertungen.exam.review.loadError'));
    } finally {
      setLoading(false);
    }
    // ``t`` left out of the deps (see AuswertungenExam.tsx for rationale).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [examId, confidenceMin, confidenceMax, questionFilter, studentFilter]);

  useEffect(() => {
    reload();
  }, [reload]);

  // Distinct question + student facets derived from the current item
  // list — simple enough without a separate endpoint, as long as the
  // queue stays bounded (default 200, hard cap 1000).
  const questionOptions = useMemo(() => {
    const map = new Map<number, string>();
    for (const it of items) {
      if (!map.has(it.exam_question_id)) {
        const plain = markdownToPlainText(it.question_text);
        map.set(
          it.exam_question_id,
          plain.length > 80 ? `${plain.slice(0, 80)}…` : plain,
        );
      }
    }
    return Array.from(map.entries());
  }, [items]);

  const studentOptions = useMemo(() => {
    const map = new Map<number, string>();
    for (const it of items) {
      if (!map.has(it.student_id)) {
        map.set(
          it.student_id,
          it.student_display_name ?? it.student_external_id,
        );
      }
    }
    return Array.from(map.entries());
  }, [items]);

  const handleApprove = async (item: ReviewQueueItem) => {
    try {
      await GradesService.approve(item.grade_id);
      setSnack(t('auswertungen.exam.review.actionApproveSuccess'));
      await reload();
    } catch (err) {
      setSnackErr(translateError(err, t, 'auswertungen.exam.review.actionFailure'));
    }
  };

  const handleRegrade = async (item: ReviewQueueItem) => {
    setRegradingId(item.grade_id);
    // The regrade resets the viewing: it must not stay ticked for bulk approval.
    setSelected((prev) => {
      const next = new Set(prev);
      next.delete(item.grade_id);
      return next;
    });
    try {
      const result = await GradesService.regrade(item.grade_id);
      if (result.llm_failed) {
        setSnackErr(t('auswertungen.exam.review.actionRegradeFailedAgain'));
      } else {
        setSnack(t('auswertungen.exam.review.actionRegradeSuccess'));
      }
    } catch (err) {
      if (isQuotaError(err)) {
        setQuotaError(err);
      } else {
        setSnackErr(translateError(err, t, 'auswertungen.exam.review.actionFailure'));
      }
    } finally {
      setRegradingId(null);
    }
    // Outside the try: a failing reload must not read as a failed regrade
    // (reload reports its own error).
    await reload();
  };

  const handleOverrideSuccess = async () => {
    setSnack(t('auswertungen.exam.review.actionOverrideSuccess'));
    await reload();
  };

  const toggleSelect = (gradeId: number) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(gradeId)) next.delete(gradeId);
      else next.add(gradeId);
      return next;
    });
  };

  const handleBulkBySelection = async () => {
    if (selected.size === 0) return;
    setBulkBusy(true);
    setQuotaError(null);
    try {
      const result = await GradesService.bulkApprove({
        examId,
        gradeIds: Array.from(selected),
      });
      setSelected(new Set());
      setSnack(
        t('auswertungen.exam.review.bulk.success', {
          count: result.approved_count,
        }),
      );
      await reload();
    } catch (err) {
      if (isQuotaError(err)) {
        setQuotaError(err);
      } else {
        setSnackErr(translateError(err, t, 'auswertungen.exam.review.actionFailure'));
      }
    } finally {
      setBulkBusy(false);
    }
  };

  return (
    <Box data-testid="review-queue">
      <AiNotice kind="gradingSuggestion" sx={{ mb: 2 }} />
      {/* Filters */}
      <Card variant="outlined" sx={{ mb: 2 }}>
        <CardContent>
          <Stack
            direction={{ xs: 'column', md: 'row' }}
            spacing={2}
            alignItems={{ md: 'center' }}
          >
            <Box sx={{ minWidth: 240, flexGrow: 1 }}>
              <Typography variant="caption" color="text.secondary">
                {t('auswertungen.exam.review.filterConfidence')}
              </Typography>
              <Slider
                value={[confidenceMin, confidenceMax]}
                onChange={(_, value) => {
                  if (Array.isArray(value)) {
                    setConfidenceMin(value[0]);
                    setConfidenceMax(value[1]);
                  }
                }}
                valueLabelDisplay="auto"
                valueLabelFormat={(v) => `${v}%`}
                aria-label={t('auswertungen.exam.review.confidenceRangeAria')}
                data-testid="filter-confidence"
              />
            </Box>
            <FormControl size="small" sx={{ minWidth: 200 }}>
              <InputLabel id="filter-question-label" shrink>
                {t('auswertungen.exam.review.filterQuestion')}
              </InputLabel>
              <Select
                displayEmpty
                notched
                labelId="filter-question-label"
                value={questionFilter}
                label={t('auswertungen.exam.review.filterQuestion')}
                onChange={(e) =>
                  setQuestionFilter(
                    e.target.value === '' ? '' : Number(e.target.value),
                  )
                }
                data-testid="filter-question"
              >
                <MenuItem value="">
                  {t('auswertungen.exam.review.filterAllQuestions')}
                </MenuItem>
                {questionOptions.map(([id, text]) => (
                  <MenuItem key={id} value={id}>
                    {text}
                  </MenuItem>
                ))}
              </Select>
            </FormControl>
            <FormControl size="small" sx={{ minWidth: 200 }}>
              <InputLabel id="filter-student-label" shrink>
                {t('auswertungen.exam.review.filterStudent')}
              </InputLabel>
              <Select
                displayEmpty
                notched
                labelId="filter-student-label"
                value={studentFilter}
                label={t('auswertungen.exam.review.filterStudent')}
                onChange={(e) =>
                  setStudentFilter(
                    e.target.value === '' ? '' : Number(e.target.value),
                  )
                }
                data-testid="filter-student"
              >
                <MenuItem value="">
                  {t('auswertungen.exam.review.filterAllStudents')}
                </MenuItem>
                {studentOptions.map(([id, name]) => (
                  <MenuItem key={id} value={id}>
                    {name}
                  </MenuItem>
                ))}
              </Select>
            </FormControl>
            <Button
              size="small"
              onClick={() => {
                setConfidenceMin(0);
                setConfidenceMax(100);
                setQuestionFilter('');
                setStudentFilter('');
              }}
            >
              {t('auswertungen.exam.review.filterClear')}
            </Button>
          </Stack>
        </CardContent>
      </Card>

      {quotaError && (
        <Box sx={{ mb: 2 }}>
          <QuotaBanner error={quotaError} onDismiss={() => setQuotaError(null)} />
        </Box>
      )}

      {/* Bulk bar */}
      <Card variant="outlined" sx={{ mb: 2 }}>
        <CardContent>
          <Stack
            direction={{ xs: 'column', md: 'row' }}
            spacing={2}
            alignItems={{ md: 'center' }}
          >
            <Typography variant="subtitle2" sx={{ minWidth: 120 }}>
              {t('auswertungen.exam.review.bulk.title')}
            </Typography>
            <Box sx={{ flexGrow: 1 }} />
            <Button
              variant="contained"
              onClick={handleBulkBySelection}
              disabled={bulkBusy || bulkLocked || selected.size === 0}
              data-testid="bulk-apply-selection"
            >
              {t('auswertungen.exam.review.bulk.applyBySelection', {
                count: selected.size,
              })}
            </Button>
          </Stack>
          {bulkLocked && (
            <Box sx={{ mt: 2 }}>
              <TierLockedHint
                messageKey="auswertungen.tierLock.reviewBulk"
                requiredTier={EVALUATION_UPGRADE_TIER.review_bulk}
                testId="bulk-tier-lock"
              />
            </Box>
          )}
        </CardContent>
      </Card>

      {error && (
        <Alert severity="error" sx={{ mb: 2 }}>
          {error}
        </Alert>
      )}
      <Snackbar
        open={!!snack}
        autoHideDuration={SNACKBAR_AUTOHIDE_MS}
        onClose={() => setSnack(null)}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}
      >
        <Alert severity="success" onClose={() => setSnack(null)}>
          {snack}
        </Alert>
      </Snackbar>
      <Snackbar
        open={!!snackErr}
        autoHideDuration={SNACKBAR_AUTOHIDE_MS}
        onClose={() => setSnackErr(null)}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}
      >
        <Alert severity="error" onClose={() => setSnackErr(null)}>
          {snackErr}
        </Alert>
      </Snackbar>

      <Box sx={{ mb: 1 }}>
        <Typography variant="body2" color="text.secondary">
          {t('auswertungen.exam.review.totalCount', { count: total })}
        </Typography>
      </Box>

      {loading ? (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 4 }}>
          <CircularProgress />
        </Box>
      ) : items.length === 0 ? (
        <Alert severity="success">
          {t('auswertungen.exam.review.emptyHint')}
        </Alert>
      ) : (
        <Stack spacing={2}>
          {items.map((item) => (
            <Card
              key={item.grade_id}
              variant="outlined"
              data-testid={`review-card-${item.grade_id}`}
              ref={trackViewed(item.grade_id)}
            >
              <CardContent>
                <Box sx={{ display: 'flex', alignItems: 'flex-start', gap: 1 }}>
                  <Checkbox
                    checked={selected.has(item.grade_id)}
                    disabled={!viewedIds.has(item.grade_id)}
                    onChange={() => toggleSelect(item.grade_id)}
                    inputProps={{
                      'aria-label': t('auswertungen.exam.review.selectGradeAria'),
                      'data-testid': `select-${item.grade_id}`,
                    } as React.InputHTMLAttributes<HTMLInputElement>}
                  />
                  <Box sx={{ flexGrow: 1 }}>
                    <Stack direction="row" spacing={1} sx={{ mb: 1 }}>
                      <Chip
                        size="small"
                        label={
                          item.confidence === null
                            ? t('auswertungen.exam.review.noConfidence')
                            : t('auswertungen.exam.review.confidenceLabel', {
                                value: Math.round((item.confidence ?? 0) * 100),
                              })
                        }
                        color={
                          (item.confidence ?? 0) >= 0.8
                            ? 'success'
                            : (item.confidence ?? 0) >= 0.5
                            ? 'warning'
                            : 'error'
                        }
                      />
                      {!viewedIds.has(item.grade_id) && (
                        <Chip
                          size="small"
                          variant="outlined"
                          label={t('auswertungen.exam.review.notViewedYet')}
                          data-testid={`not-viewed-${item.grade_id}`}
                        />
                      )}
                      <Chip
                        size="small"
                        label={
                          item.student_display_name ?? item.student_external_id
                        }
                        variant="outlined"
                      />
                      <Chip
                        size="small"
                        label={`${item.points_awarded.toFixed(
                          1,
                        )} / ${item.points_max.toFixed(1)}`}
                        variant="outlined"
                      />
                    </Stack>

                    <Typography variant="caption" color="text.secondary">
                      {t('auswertungen.exam.review.questionLabel')}
                    </Typography>
                    <Box sx={{ mb: 1 }}>
                      <MarkdownRenderer
                        content={item.question_text}
                        variant="compact"
                      />
                    </Box>

                    {item.correct_answer && (
                      <>
                        <Typography variant="caption" color="text.secondary">
                          {t('auswertungen.exam.review.correctAnswerLabel')}
                        </Typography>
                        <Box sx={{ mb: 1 }}>
                          <MarkdownRenderer
                            content={item.correct_answer}
                            variant="compact"
                          />
                        </Box>
                      </>
                    )}

                    <Typography variant="caption" color="text.secondary">
                      {t('auswertungen.exam.review.studentAnswerLabel')}
                    </Typography>
                    <Box sx={{ mb: 1 }}>
                      <StudentAnswerText
                        answer={item.given_answer}
                        purged={item.answers_purged}
                      />
                    </Box>

                    <Divider sx={{ my: 1 }} />

                    <Typography variant="caption" color="text.secondary">
                      {t('auswertungen.exam.review.proposalLabel')}
                    </Typography>
                    {item.grading_failed && (
                      <Alert
                        severity="warning"
                        sx={{ mb: 1 }}
                        data-testid={`grading-failed-${item.grade_id}`}
                      >
                        {t('auswertungen.exam.review.gradingFailedBadge')}
                      </Alert>
                    )}
                    {item.rationale && (
                      <Box sx={{ mb: 1 }}>
                        <MarkdownRenderer
                          content={item.rationale}
                          variant="compact"
                        />
                      </Box>
                    )}

                    {(item.matched_aspects.length > 0 ||
                      item.missing_aspects.length > 0) && (
                      <Stack direction="row" spacing={2} sx={{ mt: 1, flexWrap: 'wrap' }}>
                        {item.matched_aspects.length > 0 && (
                          <Box>
                            <Typography variant="caption" color="text.secondary">
                              {t('auswertungen.exam.review.matchedAspects')}
                            </Typography>
                            <Stack
                              direction="row"
                              spacing={0.5}
                              sx={{ flexWrap: 'wrap', mt: 0.5 }}
                            >
                              {item.matched_aspects.map((aspect) => (
                                <Chip
                                  key={aspect}
                                  size="small"
                                  label={aspect}
                                  color="success"
                                  variant="outlined"
                                />
                              ))}
                            </Stack>
                          </Box>
                        )}
                        {item.missing_aspects.length > 0 && (
                          <Box>
                            <Typography variant="caption" color="text.secondary">
                              {t('auswertungen.exam.review.missingAspects')}
                            </Typography>
                            <Stack
                              direction="row"
                              spacing={0.5}
                              sx={{ flexWrap: 'wrap', mt: 0.5 }}
                            >
                              {item.missing_aspects.map((aspect) => (
                                <Chip
                                  key={aspect}
                                  size="small"
                                  label={aspect}
                                  color="warning"
                                  variant="outlined"
                                />
                              ))}
                            </Stack>
                          </Box>
                        )}
                      </Stack>
                    )}
                  </Box>
                </Box>
              </CardContent>
              <CardActions>
                <Button
                  startIcon={<ApproveIcon />}
                  size="small"
                  variant="contained"
                  onClick={() => handleApprove(item)}
                  data-testid={`approve-${item.grade_id}`}
                >
                  {t('auswertungen.exam.review.actionApprove')}
                </Button>
                <Button
                  startIcon={<RegradeIcon />}
                  size="small"
                  variant={item.grading_failed ? 'contained' : 'text'}
                  color={item.grading_failed ? 'warning' : 'primary'}
                  disabled={
                    regradingId === item.grade_id || item.answers_purged === true
                  }
                  onClick={() => handleRegrade(item)}
                  data-testid={`regrade-${item.grade_id}`}
                >
                  {t('auswertungen.exam.review.actionRegrade')}
                </Button>
                <Button
                  startIcon={<OverrideIcon />}
                  size="small"
                  onClick={() => setOverrideItem(item)}
                  data-testid={`override-${item.grade_id}`}
                >
                  {t('auswertungen.exam.review.actionOverride')}
                </Button>
                {onOpenSubmission && (
                  <Button
                    startIcon={<ContextIcon />}
                    size="small"
                    onClick={() => onOpenSubmission(item.submission_id)}
                  >
                    {t('auswertungen.exam.review.actionContext')}
                  </Button>
                )}
              </CardActions>
            </Card>
          ))}
        </Stack>
      )}

      <OverrideGradeDialog
        open={!!overrideItem}
        gradeId={overrideItem?.grade_id ?? null}
        initialPoints={overrideItem?.points_awarded ?? 0}
        pointsMax={overrideItem?.points_max ?? 0}
        onClose={() => setOverrideItem(null)}
        onSuccess={handleOverrideSuccess}
      />
    </Box>
  );
};

export default ReviewQueue;
