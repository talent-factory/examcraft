/**
 * QuestionVersionPanel (EXAMCRAFT-190)
 * Version list of one question with the review workflow actions:
 * new version, edit the open version, start review, approve, reject and
 * withdraw (reason mandatory), restore as a new version.
 */

import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Alert, Box, Button, Chip, CircularProgress, Collapse, Dialog, DialogActions,
  DialogContent, DialogTitle, FormControlLabel, MenuItem, Paper, Stack, Switch,
  TextField, Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';
import { ReviewService } from '../services/ReviewService';
import { translateError } from '../errors';
import { useAuth } from '../contexts/AuthContext';
import MarkdownRenderer from './MarkdownRenderer';
import { QuestionReview, QuestionVersion, QuestionVersionContent, ReviewStatus } from '../types/review';

interface Props {
  question: QuestionReview;
  // Called with the question returned by a workflow action.
  onQuestionChanged: (question: QuestionReview) => void;
  // Feedback for the surrounding page.
  onSuccess: (message: string) => void;
  onError: (message: string) => void;
}

type ReasonAction = { kind: 'reject' | 'withdraw'; version: QuestionVersion };
type ContentDialog = { mode: 'edit' | 'new'; version: QuestionVersion };

const personName = (p?: { first_name?: string | null; last_name?: string | null } | null) =>
  p ? [p.first_name, p.last_name].filter(Boolean).join(' ') : '';

// `all`: every filled field (new version: the backend copies the *head*, which
// may differ from the version shown in the dialog, so nothing may be left to
// that copy). Otherwise only the fields that differ from the version. Either
// way an untouched empty field must not turn a null into '' and count as a
// content change.
const changedContent = (
  version: QuestionVersion,
  draft: QuestionVersionContent,
  all = false
): QuestionVersionContent => {
  const orig: QuestionVersionContent = {
    question_text: version.question_text,
    correct_answer: version.correct_answer ?? '',
    explanation: version.explanation ?? '',
    difficulty: version.difficulty,
    bloom_level: version.bloom_level ?? undefined,
    estimated_time_minutes: version.estimated_time_minutes ?? undefined,
  };
  const out: QuestionVersionContent = {};
  (Object.keys(draft) as (keyof QuestionVersionContent)[]).forEach((key) => {
    if (draft[key] === undefined) return;
    if (all ? draft[key] !== '' || orig[key] !== '' : draft[key] !== orig[key]) {
      (out as Record<string, unknown>)[key] = draft[key];
    }
  });
  return out;
};

const statusColor = (v: QuestionVersion): 'default' | 'success' | 'error' | 'warning' | 'info' => {
  if (v.is_superseded) return 'default';
  switch (v.review_status) {
    case 'approved': return 'success';
    case 'rejected': return 'error';
    case 'withdrawn': return 'warning';
    case 'in_review': return 'info';
    default: return 'default';
  }
};

const QuestionVersionPanel: React.FC<Props> = ({
  question, onQuestionChanged, onSuccess, onError,
}) => {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const canEdit = !!hasPermission?.('edit_questions');
  const canReview = !!hasPermission?.('review_questions');

  const [versions, setVersions] = useState<QuestionVersion[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const loadSeq = useRef(0);
  const [busy, setBusy] = useState(false);
  const [showAll, setShowAll] = useState(false);
  const [expanded, setExpanded] = useState<number | null>(null);
  const [reasonAction, setReasonAction] = useState<ReasonAction | null>(null);
  const [reason, setReason] = useState('');
  const [contentDialog, setContentDialog] = useState<ContentDialog | null>(null);
  const [draft, setDraft] = useState<QuestionVersionContent>({});

  const questionId = question.id;
  // The head version changes with every workflow action: reload on it.
  const headKey = `${question.version_id}:${question.review_status}:${question.current_approved_version_id}`;

  const load = useCallback(async () => {
    // Only the newest request may write: toggling the filter or reloading after
    // an action can overlap.
    const seq = ++loadSeq.current;
    setLoading(true);
    try {
      const fetched = await ReviewService.getVersions(questionId, showAll);
      if (seq !== loadSeq.current) return;
      setVersions(fetched);
      setLoadFailed(false);
    } catch (err) {
      if (seq !== loadSeq.current) return;
      // Stale rows would keep offering actions that no longer apply.
      setVersions([]);
      setLoadFailed(true);
      onError(translateError(err, t, 'components.questionVersions.loadError'));
    } finally {
      if (seq === loadSeq.current) setLoading(false);
    }
    // onError is a fresh closure on each parent render; intentionally not a dependency.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [questionId, showAll, headKey, t]);

  useEffect(() => {
    load();
  }, [load]);

  const hasOpenVersion = versions.some(v => v.is_open);
  // Withdrawn head and no approved version left: the question left the pool.
  const showWithdrawnNotice =
    question.review_status === ReviewStatus.WITHDRAWN && !question.current_approved_version_id;

  const run = async (
    action: () => Promise<QuestionReview>,
    successKey: string,
    errorMessage: (err: unknown) => string
  ): Promise<boolean> => {
    setBusy(true);
    let updated: QuestionReview;
    try {
      updated = await action();
    } catch (err) {
      onError(errorMessage(err));
      return false;
    } finally {
      setBusy(false);
    }
    // The action succeeded: callbacks and the reload must not turn it into an
    // error. A reload is needed because the head key does not change for
    // every action (edit in place, withdrawing an older approved version).
    load();
    onQuestionChanged(updated);
    onSuccess(t(`components.questionVersions.${successKey}`));
    return true;
  };

  const openContentDialog = (mode: 'edit' | 'new', version: QuestionVersion) => {
    setDraft({
      question_text: version.question_text,
      correct_answer: version.correct_answer ?? '',
      explanation: version.explanation ?? '',
      difficulty: version.difficulty,
      bloom_level: version.bloom_level ?? undefined,
      estimated_time_minutes: version.estimated_time_minutes ?? undefined,
    });
    setContentDialog({ mode, version });
  };

  const submitContent = async () => {
    if (!contentDialog) return;
    const changes = changedContent(contentDialog.version, draft, contentDialog.mode === 'new');
    if (contentDialog.mode === 'edit' && Object.keys(changes).length === 0) {
      // Nothing changed: no request, no empty history entry.
      setContentDialog(null);
      return;
    }
    const ok = await run(
      () =>
        contentDialog.mode === 'edit'
          ? ReviewService.editQuestion(questionId, changes)
          : ReviewService.createVersion(questionId, changes),
      contentDialog.mode === 'edit' ? 'saved' : 'created',
      (err) => translateError(err, t, 'errors.review_edit_failed')
    );
    if (ok) setContentDialog(null);
  };

  const submitReason = async () => {
    if (!reasonAction || !reason.trim()) return;
    const { kind, version } = reasonAction;
    const ok = await run(
      () =>
        kind === 'reject'
          ? ReviewService.rejectQuestion(questionId, { reason: reason.trim() })
          : ReviewService.withdrawVersion(questionId, version.id, reason.trim()),
      kind === 'reject' ? 'rejected' : 'withdrawn',
      (err) =>
        kind === 'reject'
          ? translateError(err, t, 'errors.review_reject_failed')
          : translateError(err, t, 'errors.review_withdraw_failed')
    );
    if (ok) {
      setReasonAction(null);
      setReason('');
    }
  };

  const closeReasonDialog = () => {
    if (busy) return;
    setReasonAction(null);
    setReason('');
  };

  const closeContentDialog = () => {
    if (!busy) setContentDialog(null);
  };

  const actions = (v: QuestionVersion) => (
    <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap sx={{ mt: 1 }}>
      {v.is_open && canEdit && (
        <Button size="small" disabled={busy} onClick={() => openContentDialog('edit', v)}>
          {t('components.questionVersions.edit')}
        </Button>
      )}
      {v.review_status === 'pending' && canReview && (
        <Button
          size="small"
          disabled={busy}
          onClick={() =>
            run(() => ReviewService.startReview(questionId), 'started', (err) => translateError(err, t, 'errors.review_start_failed'))
          }
        >
          {t('components.questionVersions.startReview')}
        </Button>
      )}
      {v.is_open && canReview && (
        <>
          <Button
            size="small"
            color="success"
            disabled={busy}
            onClick={() =>
              run(() => ReviewService.approveQuestion(questionId, {}), 'approved', (err) => translateError(err, t, 'errors.review_approve_failed'))
            }
          >
            {t('components.questionVersions.approve')}
          </Button>
          <Button
            size="small"
            color="error"
            disabled={busy}
            onClick={() => setReasonAction({ kind: 'reject', version: v })}
          >
            {t('components.questionVersions.reject')}
          </Button>
        </>
      )}
      {v.review_status === 'approved' && canReview && (
        <Button
          size="small"
          color="warning"
          disabled={busy}
          onClick={() => setReasonAction({ kind: 'withdraw', version: v })}
        >
          {t('components.questionVersions.withdraw')}
        </Button>
      )}
      {canEdit && !v.is_open && (
        <Button
          size="small"
          disabled={busy || hasOpenVersion || !!question.archived_at}
          title={hasOpenVersion ? t('components.questionVersions.openVersionHint') : undefined}
          onClick={() =>
            run(
              () => ReviewService.restoreVersion(questionId, v.id),
              'restored',
              (err) => translateError(err, t, 'errors.review_restore_version_failed')
            )
          }
        >
          {t('components.questionVersions.restore')}
        </Button>
      )}
      <Button
        size="small"
        onClick={() => setExpanded(expanded === v.id ? null : v.id)}
      >
        {expanded === v.id
          ? t('components.questionVersions.hideContent')
          : t('components.questionVersions.showContent')}
      </Button>
    </Stack>
  );

  const latest = versions.find(v => !['rejected', 'withdrawn'].includes(v.review_status)) ?? versions[0];

  return (
    <Paper sx={{ p: 3, mb: 3 }} data-testid="question-version-panel">
      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 1, flexWrap: 'wrap', gap: 1 }}>
        <Typography variant="h6">{t('components.questionVersions.title')}</Typography>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 2 }}>
          <FormControlLabel
            control={<Switch size="small" checked={showAll} onChange={(e) => setShowAll(e.target.checked)} />}
            label={t('components.questionVersions.showAll')}
          />
          {canEdit && (
            <Button
              variant="outlined"
              size="small"
              disabled={busy || hasOpenVersion || !latest || !!question.archived_at}
              title={hasOpenVersion ? t('components.questionVersions.openVersionHint') : undefined}
              onClick={() => latest && openContentDialog('new', latest)}
            >
              {t('components.questionVersions.newVersion')}
            </Button>
          )}
        </Box>
      </Box>

      {showWithdrawnNotice && (
        <Alert severity="warning" sx={{ mb: 2 }}>
          {t('components.questionVersions.withdrawnNotice')}
          {question.usage_count != null && question.usage_count > 0 && (
            <> {t('components.questionVersions.usedInExams', { count: question.usage_count })}</>
          )}
        </Alert>
      )}
      {!showWithdrawnNotice && question.usage_count != null && question.usage_count > 0 && (
        <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
          {t('components.questionVersions.usedInExams', { count: question.usage_count })}
        </Typography>
      )}

      {loading ? (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 2 }}><CircularProgress size={24} /></Box>
      ) : loadFailed ? (
        <Alert
          severity="error"
          action={<Button color="inherit" size="small" onClick={() => load()}>{t('components.questionVersions.retry')}</Button>}
        >
          {t('components.questionVersions.loadError')}
        </Alert>
      ) : versions.length === 0 ? (
        <Typography variant="body2" color="text.secondary">{t('components.questionVersions.empty')}</Typography>
      ) : (
        <Stack spacing={1.5}>
          {versions.map(v => (
            <Paper key={v.id} variant="outlined" sx={{ p: 1.5 }} data-testid={`version-${v.id}`}>
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap' }}>
                <Typography variant="subtitle2">{v.reference}</Typography>
                <Chip
                  size="small"
                  color={statusColor(v)}
                  label={
                    v.is_superseded
                      ? t('components.questionVersions.superseded')
                      : t(`components.questionVersions.status.${v.review_status}`)
                  }
                />
                {v.is_current_approved && (
                  <Chip size="small" variant="outlined" color="success" label={t('components.questionVersions.current')} />
                )}
                {v.restored_from_version != null && (
                  <Chip
                    size="small"
                    variant="outlined"
                    label={t('components.questionVersions.restoredFrom', { version: v.restored_from_version })}
                  />
                )}
              </Box>
              <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.5 }}>
                {v.created_by_info && t('components.questionVersions.author', { name: personName(v.created_by_info) })}
                {v.reviewer_info && <> &middot; {t('components.questionVersions.reviewer', { name: personName(v.reviewer_info) })}</>}
              </Typography>
              {v.status_reason && (
                <Typography variant="body2" sx={{ mt: 0.5 }}>
                  {t('components.questionVersions.reason', { reason: v.status_reason })}
                </Typography>
              )}
              {actions(v)}
              <Collapse in={expanded === v.id} unmountOnExit>
                <Box sx={{ mt: 1.5, display: 'flex', flexDirection: 'column', gap: 1 }}>
                  <MarkdownRenderer content={v.question_text} variant="compact" />
                  {v.correct_answer && <MarkdownRenderer content={v.correct_answer} variant="compact" />}
                  {v.explanation && <MarkdownRenderer content={v.explanation} variant="compact" />}
                </Box>
              </Collapse>
            </Paper>
          ))}
        </Stack>
      )}

      {/* Reject / withdraw: reason is mandatory */}
      <Dialog open={!!reasonAction} onClose={closeReasonDialog} fullWidth maxWidth="sm">
        <DialogTitle>
          {reasonAction?.kind === 'withdraw'
            ? t('components.questionVersions.reasonWithdrawTitle')
            : t('components.questionVersions.reasonRejectTitle')}
        </DialogTitle>
        <DialogContent>
          <TextField
            autoFocus
            required
            multiline
            minRows={3}
            fullWidth
            margin="dense"
            label={t('components.questionVersions.reasonLabel')}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            inputProps={{ maxLength: 500 }}
          />
        </DialogContent>
        <DialogActions>
          <Button disabled={busy} onClick={closeReasonDialog}>{t('components.questionVersions.cancel')}</Button>
          <Button variant="contained" disabled={busy || !reason.trim()} onClick={submitReason}>
            {t('components.questionVersions.confirm')}
          </Button>
        </DialogActions>
      </Dialog>

      {/* Edit the open version / create a new one */}
      <Dialog open={!!contentDialog} onClose={closeContentDialog} fullWidth maxWidth="md">
        <DialogTitle>
          {contentDialog?.mode === 'edit'
            ? t('components.questionVersions.editDialogTitle')
            : t('components.questionVersions.newDialogTitle')}
        </DialogTitle>
        <DialogContent sx={{ display: 'flex', flexDirection: 'column', gap: 2, pt: 2 }}>
          <TextField
            label={t('components.questionDetail.questionText')}
            multiline minRows={6} fullWidth sx={{ mt: 1 }}
            value={draft.question_text ?? ''}
            onChange={(e) => setDraft(d => ({ ...d, question_text: e.target.value }))}
          />
          <TextField
            label={t('components.questionDetail.correctAnswer')}
            multiline minRows={3} fullWidth
            value={draft.correct_answer ?? ''}
            onChange={(e) => setDraft(d => ({ ...d, correct_answer: e.target.value }))}
          />
          <TextField
            label={t('components.questionDetail.explanation')}
            multiline minRows={3} fullWidth
            value={draft.explanation ?? ''}
            onChange={(e) => setDraft(d => ({ ...d, explanation: e.target.value }))}
          />
          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
            <TextField
              select fullWidth size="small"
              label={t('components.questionDetail.difficulty')}
              value={draft.difficulty ?? 'medium'}
              onChange={(e) => setDraft(d => ({ ...d, difficulty: e.target.value }))}
            >
              <MenuItem value="easy">{t('components.questionReviewDetail.difficultyEasy')}</MenuItem>
              <MenuItem value="medium">{t('components.questionReviewDetail.difficultyMedium')}</MenuItem>
              <MenuItem value="hard">{t('components.questionReviewDetail.difficultyHard')}</MenuItem>
            </TextField>
            <TextField
              type="number" fullWidth size="small"
              label={t('components.questionDetail.bloomLevel')}
              value={draft.bloom_level ?? ''}
              onChange={(e) => setDraft(d => ({ ...d, bloom_level: e.target.value ? parseInt(e.target.value, 10) : undefined }))}
              inputProps={{ min: 1, max: 6 }}
            />
            <TextField
              type="number" fullWidth size="small"
              label={t('components.questionDetail.estimatedTime')}
              value={draft.estimated_time_minutes ?? ''}
              onChange={(e) => setDraft(d => ({ ...d, estimated_time_minutes: e.target.value ? parseInt(e.target.value, 10) : undefined }))}
              inputProps={{ min: 1 }}
            />
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button disabled={busy} onClick={closeContentDialog}>{t('components.questionVersions.cancel')}</Button>
          <Button variant="contained" disabled={busy} onClick={submitContent}>
            {contentDialog?.mode === 'edit'
              ? t('components.questionVersions.save')
              : t('components.questionVersions.create')}
          </Button>
        </DialogActions>
      </Dialog>
    </Paper>
  );
};

export default QuestionVersionPanel;
