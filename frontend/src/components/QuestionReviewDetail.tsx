/**
 * QuestionReviewDetail Component
 * Detail page for reviewing a single question with role-based editing
 */

import React, { useState, useEffect, useCallback, useRef } from 'react';
import { useParams, useNavigate, useLocation, useBlocker } from 'react-router-dom';
import {
  Box, Typography, Paper, Button, TextField, Switch, FormControlLabel,
  Alert, CircularProgress, Chip, Grid, Card, CardContent,
  FormControl, InputLabel, Select, MenuItem, Divider,
} from '@mui/material';
import { ArrowBack, Save, CheckCircle, Cancel, Send } from '@mui/icons-material';
import { useTranslation } from 'react-i18next';
import { getDateLocale } from '../utils/dateLocale';
import { ReviewService } from '../services/ReviewService';
import { translateError } from '../errors';
import { useAuth } from '../contexts/AuthContext';
import MarkdownRenderer from './MarkdownRenderer';
import ChoiceAnswerPreview, { isChoiceWithOptions } from './review/ChoiceAnswerPreview';
import AiNotice from './common/AiNotice';
import QuestionVersionPanel from './QuestionVersionPanel';
import QuestionMetadataBar from './QuestionMetadataBar';
import LocalOfferOutlinedIcon from '@mui/icons-material/LocalOfferOutlined';
import { CommentType, QuestionReview, QuestionCheckHint, ReviewStatus } from '../types/review';
import { useActivityHeartbeat } from '../hooks/useActivityHeartbeat';
import {
  useQuestionDraft, draftFromQuestion, sameDraftContent, DraftBlock,
} from '../hooks/useQuestionDraft';
import { useStoredFlag } from '../hooks/useStoredFlag';
import QuestionCheckHints from './review/QuestionCheckHints';
import ApproveConfirmDialog from './review/ApproveConfirmDialog';
import AiEditPanelGate from './review/AiEditPanelGate';
import ChoiceOptionsEditor, { choiceValidationKey } from './review/ChoiceOptionsEditor';

/** Expert mode (raw Markdown, editing) is remembered per browser (EXAMCRAFT-267). */
export const EXPERT_MODE_KEY = 'examcraft_review_expert_mode';

/** A text block of the question area; marked while the AI assistant targets it. */
const TargetBlock: React.FC<{
  block: DraftBlock;
  target: DraftBlock | null;
  label: string;
  children: React.ReactNode;
}> = ({ block, target, label, children }) => {
  const marked = target === block;
  return (
    <Box
      data-testid={`review-block-${block}`}
      data-ai-target={marked ? 'true' : undefined}
      sx={{
        borderRadius: 1,
        ...(marked && { outline: '2px solid', outlineColor: 'primary.main', outlineOffset: 4 }),
      }}
    >
      {marked && (
        <Chip size="small" color="primary" label={label} sx={{ mb: 1 }} />
      )}
      {children}
    </Box>
  );
};

/** The freshness check itself failed; nothing was saved. */
class BaseVersionCheckError extends Error {}

const QuestionReviewDetail: React.FC = () => {
  const { t, i18n } = useTranslation();
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const location = useLocation();
  // Back to the list as the user left it (filters, sort and page live in its URL).
  // Only when the user came from the list; a deep link or a login redirect
  // would otherwise leave the app.
  // An unsaved draft is asked about by the navigation blocker below, not here.
  const goBack = () => {
    if ((location.state as { fromList?: boolean } | null)?.fromList) navigate(-1);
    else navigate('/questions/review');
  };
  const { user: currentUser, hasPermission } = useAuth();
  // TF-838: same "questions_review" bucket as the queue (ReviewQueue.tsx) —
  // this detail view is the other trigger for that bucket (TF-824 spec).
  useActivityHeartbeat('questions_review');

  const [question, setQuestion] = useState<QuestionReview | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [expertMode, setExpertMode] = useStoredFlag(EXPERT_MODE_KEY, false);
  // The block the AI assistant works on, reported by the panel; null without panel.
  const [aiTarget, setAiTarget] = useState<DraftBlock | null>(null);
  const [commentText, setCommentText] = useState('');
  const [comments, setComments] = useState<any[]>([]);

  // EXAMCRAFT-231: one browser-only draft shared by the form (expert mode) and
  // the AI panel; the server stores nothing until "save as new version".
  const {
    draft: editData, savedDraft, baseVersionId, isDirty, setField, keepSuggestion, resetTo,
  } = useQuestionDraft(question);
  // Newer server state found at save time; the draft is kept until the user decides.
  const [staleQuestion, setStaleQuestion] = useState<QuestionReview | null>(null);
  const [hints, setHints] = useState<QuestionCheckHint[] | null>(null);
  const [hintsLoading, setHintsLoading] = useState(false);
  const [hintsError, setHintsError] = useState<string | null>(null);
  const [approveOpen, setApproveOpen] = useState(false);
  // Counts successful saves; the AI panel logs its kept suggestions on a rise.
  const [savedSignal, setSavedSignal] = useState(0);
  const canCheck = hasPermission('review_questions');

  const isReviewer = currentUser && question && currentUser.id === question.reviewed_by;
  // Content editing needs `edit_questions`, exactly the backend rule of PUT /edit
  // (EXAMCRAFT-269); approving and rejecting stay reviewer-only.
  const canEditContent = hasPermission('edit_questions');
  // EXAMCRAFT-171: approved questions are locked until versioning (EXAMCRAFT-172)
  const isEditLocked = question?.review_status === ReviewStatus.APPROVED;
  // The raw-Markdown editor is for users with `edit_questions`; everybody else
  // (and everybody by default) sees the rendered text.
  const canUseExpertMode = hasPermission('edit_questions');
  const editing = canUseExpertMode && expertMode;
  const isChoice =
    question?.question_type === 'single_choice' || question?.question_type === 'multiple_choice';

  const loadQuestion = useCallback(async () => {
    if (!id) return;
    setLoading(true);
    setError(null);
    try {
      const data = await ReviewService.getQuestionDetail(parseInt(id));
      setQuestion(data);
      // Load comments
      try {
        const fetchedComments = await ReviewService.getComments(parseInt(id));
        setComments(fetchedComments);
      } catch {
        // Comments may not be available
      }
    } catch (err) {
      setError(translateError(err, t, 'components.questionReviewDetail.errorLoad'));
    } finally {
      setLoading(false);
    }
  }, [id, t]);

  useEffect(() => {
    loadQuestion();
  }, [loadQuestion]);

  // Rule-based question check of the stored version: automatic hints, no approval.
  const checkSeq = useRef(0);
  const runCheck = useCallback(async () => {
    if (!question || !canCheck) return;
    // Only the newest request may write: a slow older answer must not replace it.
    const seq = ++checkSeq.current;
    setHintsLoading(true);
    setHintsError(null);
    try {
      const result = await ReviewService.checkQuestion(question.id);
      if (seq === checkSeq.current) setHints(result.hints);
    } catch (err) {
      if (seq === checkSeq.current) {
        setHints(null);
        setHintsError(translateError(err, t, 'components.questionCheck.errorLoad'));
      }
    } finally {
      if (seq === checkSeq.current) setHintsLoading(false);
    }
  }, [question?.id, question?.version_id, canCheck, t]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    runCheck();
  }, [runCheck]);

  // Unsaved draft: warn before the tab is closed or reloaded.
  useEffect(() => {
    if (!isDirty) return undefined;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = '';
    };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [isDirty]);

  // Unsaved draft: ask before any in-app navigation away (browser back,
  // sidebar links, goBack). Same-path navigation (e.g. a query change) passes.
  const blocker = useBlocker(
    ({ currentLocation, nextLocation }) =>
      isDirty && currentLocation.pathname !== nextLocation.pathname
  );
  useEffect(() => {
    if (blocker.state !== 'blocked') return;
    if (window.confirm(t('components.questionEditor.unsavedConfirm'))) {
      blocker.proceed();
    } else {
      blocker.reset();
    }
  }, [blocker, t]);

  /**
   * Base-version check before saving: the question must still be at the version
   * the draft started from. No automatic merge; the user sees the new version.
   */
  const baseVersionIsCurrent = async (): Promise<boolean> => {
    if (!question) return false;
    let current: QuestionReview;
    try {
      current = await ReviewService.getQuestionDetail(question.id);
    } catch (err) {
      // Fail closed, but say what happened: nothing was saved.
      console.error('[QuestionReviewDetail] Base version check failed:', question.id, err);
      throw new BaseVersionCheckError(t('components.questionDraft.checkFailed'));
    }
    // An open version is edited in place under the same id, so the id alone is
    // not enough: the stored content must also be what the draft started from.
    if (
      (current.version_id ?? null) !== baseVersionId ||
      !sameDraftContent(draftFromQuestion(current), savedDraft)
    ) {
      setStaleQuestion(current);
      return false;
    }
    return true;
  };

  const saveErrorMessage = (err: unknown): string =>
    err instanceof BaseVersionCheckError
      ? err.message
      : translateError(err, t, 'components.questionReviewDetail.errorSave');

  const handleLoadNewVersion = () => {
    if (!staleQuestion) return;
    setQuestion(staleQuestion);
    resetTo(staleQuestion);
    setStaleQuestion(null);
  };

  /** Choice questions need 2+ options and a correct answer among them; nothing is saved otherwise. */
  const choiceProblem = (): string | null => {
    if (!question) return null;
    const key = choiceValidationKey(
      question.question_type,
      editData.options ?? [],
      editData.correct_answer,
    );
    return key ? t(key) : null;
  };

  const handleSave = async () => {
    if (!question) return;
    const problem = choiceProblem();
    if (problem) {
      setSuccess(null);
      setError(problem);
      return;
    }
    setSaving(true);
    setError(null);
    setSuccess(null);
    try {
      if (!(await baseVersionIsCurrent())) return;
      const updated = await ReviewService.editQuestion(question.id, editData);
      setQuestion(updated);
      resetTo(updated);
      runCheck();
      setSavedSignal((n) => n + 1);
      setSuccess(t('components.questionDetail.changesSaved'));
    } catch (err) {
      setError(saveErrorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  // "Als neue Version speichern": writes the whole draft in one step, the only
  // step that changes anything on the server.
  const handleSaveAsNewVersion = async () => {
    if (!question) return;
    const problem = choiceProblem();
    if (problem) {
      setSuccess(null);
      setError(problem);
      return;
    }
    setSaving(true);
    setError(null);
    setSuccess(null);
    try {
      if (!(await baseVersionIsCurrent())) return;
      const updated = await ReviewService.createVersion(question.id, editData);
      setQuestion(updated);
      resetTo(updated);
      setSavedSignal((n) => n + 1);
      setSuccess(t('components.questionDraft.versionSaved'));
    } catch (err) {
      setError(saveErrorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  const handleApproveClick = () => {
    setApproveOpen(true);
    runCheck();
  };

  const handleApprove = async () => {
    if (!question) return;
    setApproveOpen(false);
    setSaving(true);
    setError(null);
    setSuccess(null);
    try {
      const updated = await ReviewService.approveQuestion(question.id, {});
      setQuestion(updated);
      setSuccess(t('components.questionDetail.approved'));
    } catch (err) {
      setError(translateError(err, t, 'components.questionReviewDetail.errorApprove'));
    } finally {
      setSaving(false);
    }
  };

  const handleReject = async () => {
    if (!question) return;
    setSaving(true);
    setError(null);
    setSuccess(null);
    try {
      const updated = await ReviewService.rejectQuestion(question.id, {});
      setQuestion(updated);
      setSuccess(t('components.questionDetail.rejected'));
    } catch (err) {
      setError(translateError(err, t, 'components.questionReviewDetail.errorReject'));
    } finally {
      setSaving(false);
    }
  };

  const handleAddComment = async () => {
    if (!question || !commentText.trim()) return;
    setSaving(true);
    setError(null);
    try {
      const newComment = await ReviewService.addComment(question.id, {
        comment_text: commentText,
        comment_type: CommentType.GENERAL,
      });
      setComments(prev => [...prev, newComment]);
      setCommentText('');
    } catch (err) {
      setError(translateError(err, t, 'components.questionReviewDetail.errorComment'));
    } finally {
      setSaving(false);
    }
  };

  const getStatusColor = (status: ReviewStatus): 'default' | 'success' | 'error' | 'warning' | 'info' => {
    switch (status) {
      case ReviewStatus.APPROVED: return 'success';
      case ReviewStatus.REJECTED: return 'error';
      case ReviewStatus.EDITED: return 'warning';
      case ReviewStatus.IN_REVIEW: return 'info';
      case ReviewStatus.WITHDRAWN: return 'warning';
      default: return 'default';
    }
  };

  // Loading state
  if (loading) {
    return (
      <Box sx={{ display: 'flex', justifyContent: 'center', alignItems: 'center', minHeight: '60vh' }}>
        <CircularProgress />
      </Box>
    );
  }

  // Error state (no question)
  if (!question) {
    return (
      <Box sx={{ p: 3 }}>
        <Alert severity="error" sx={{ mb: 2 }}>
          {error || t('components.questionDetail.questionNotFound')}
        </Alert>
        <Button
          startIcon={<ArrowBack />}
          onClick={goBack}
        >
          {t('components.questionDetail.backToQueue')}
        </Button>
      </Box>
    );
  }

  const formatQuestionType = (type: string): string => {
    return type.split('_').map(word =>
      word.charAt(0).toUpperCase() + word.slice(1)
    ).join(' ');
  };

  const rendered = canEditContent ? editData : question;
  const markerLabel = t('components.reviewAside.targetMarker');

  return (
    <Box sx={{ p: 3, display: 'flex', gap: 3, alignItems: 'flex-start' }}>
      <Box sx={{ flex: 1, minWidth: 0 }}>
      {/* Header */}
      <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 3 }}>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 2 }}>
          <Button
            startIcon={<ArrowBack />}
            onClick={goBack}
          >
            {t('components.questionDetail.back')}
          </Button>
          <Typography variant="h5">
            Question #{question.id} &middot; {formatQuestionType(question.question_type)}
          </Typography>
          <AiNotice kind="taskDraft" variant="chip" />
          <Chip
            label={question.review_status.toUpperCase()}
            color={getStatusColor(question.review_status)}
            size="small"
          />
        </Box>
      </Box>

      {/* Reviewer info */}
      {question.reviewer_info && (
        <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
          {t('components.questionCard.reviewer', { name: `${question.reviewer_info.first_name} ${question.reviewer_info.last_name}` })}
        </Typography>
      )}

      {/* Alerts */}
      {error && (
        <Alert severity="error" sx={{ mb: 2 }} onClose={() => setError(null)}>
          {error}
        </Alert>
      )}
      {success && (
        <Alert severity="success" sx={{ mb: 2 }} onClose={() => setSuccess(null)}>
          {success}
        </Alert>
      )}

      {staleQuestion && (
        <Alert
          severity="warning"
          sx={{ mb: 2 }}
          action={
            <Button color="inherit" size="small" onClick={handleLoadNewVersion}>
              {t('components.questionDraft.loadNewVersion')}
            </Button>
          }
        >
          {t('components.questionDraft.staleVersion')}
        </Alert>
      )}

      {/* Content: rendered by default, raw Markdown + editing in expert mode (EXAMCRAFT-267) */}
      <Paper sx={{ p: 3, mb: 3 }}>
        {canUseExpertMode && (
          <FormControlLabel
            sx={{ mb: 2, display: 'flex', justifyContent: 'flex-end', mr: 0 }}
            control={
              <Switch
                checked={expertMode}
                onChange={(e) => setExpertMode(e.target.checked)}
                inputProps={{ 'aria-label': t('components.questionDetail.expertMode') }}
              />
            }
            label={t('components.questionDetail.expertMode')}
          />
        )}

        {editing ? (
          <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
            {isEditLocked && (
              <Alert severity="info">
                {t('components.questionCard.editLockedApproved')}
              </Alert>
            )}
            <TargetBlock block="question_text" target={aiTarget} label={markerLabel}>
              <TextField
                label={t('components.questionDetail.questionText')}
                multiline
                minRows={12}
                fullWidth
                value={editData.question_text}
                onChange={(e) => setField('question_text', e.target.value)}
                InputProps={{ sx: { fontFamily: 'monospace', fontSize: '0.9rem' } }}
                sx={{ '& textarea': { resize: 'vertical' } }}
              />
            </TargetBlock>
            <TargetBlock block="correct_answer" target={aiTarget} label={markerLabel}>
              {isChoice ? (
                <ChoiceOptionsEditor
                  questionType={question.question_type}
                  options={editData.options ?? []}
                  correctAnswer={editData.correct_answer}
                  disabled={saving}
                  onOptionsChange={(opts) => setField('options', opts)}
                  onCorrectAnswerChange={(v) => setField('correct_answer', v)}
                />
              ) : (
                <TextField
                  label={t('components.questionDetail.correctAnswer')}
                  multiline
                  minRows={8}
                  fullWidth
                  value={editData.correct_answer}
                  onChange={(e) => setField('correct_answer', e.target.value)}
                  InputProps={{ sx: { fontFamily: 'monospace', fontSize: '0.9rem' } }}
                  sx={{ '& textarea': { resize: 'vertical' } }}
                />
              )}
            </TargetBlock>
            <TargetBlock block="explanation" target={aiTarget} label={markerLabel}>
              <TextField
                label={t('components.questionDetail.explanation')}
                multiline
                minRows={6}
                fullWidth
                value={editData.explanation}
                onChange={(e) => setField('explanation', e.target.value)}
                InputProps={{ sx: { fontFamily: 'monospace', fontSize: '0.9rem' } }}
                sx={{ '& textarea': { resize: 'vertical' } }}
              />
            </TargetBlock>
          </Box>
        ) : (
          <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
            <TargetBlock block="question_text" target={aiTarget} label={markerLabel}>
              <Typography variant="subtitle2" color="text.secondary">{t('components.questionDetail.questionText')}:</Typography>
              <MarkdownRenderer content={rendered.question_text} variant="compact" />
            </TargetBlock>
            {(rendered.correct_answer || isChoiceWithOptions(question.question_type, rendered.options)) && (
              <>
                <Divider />
                <TargetBlock block="correct_answer" target={aiTarget} label={markerLabel}>
                  <Typography variant="subtitle2" color="text.secondary">{t('components.questionDetail.correctAnswer')}:</Typography>
                  <ChoiceAnswerPreview questionType={question.question_type} options={rendered.options} correctAnswer={rendered.correct_answer} exact={canEditContent} />
                </TargetBlock>
              </>
            )}
            {rendered.explanation && (
              <>
                <Divider />
                <TargetBlock block="explanation" target={aiTarget} label={markerLabel}>
                  <Typography variant="subtitle2" color="text.secondary">{t('components.questionDetail.explanation')}:</Typography>
                  <MarkdownRenderer content={rendered.explanation} variant="compact" />
                </TargetBlock>
              </>
            )}
          </Box>
        )}

        {/* EXAMCRAFT-273: question properties are editable without the expert mode */}
        {canEditContent && (
          <Box sx={{ mt: 2 }}>
            <Typography variant="subtitle2" color="text.secondary" sx={{ mb: 1 }}>
              {t('components.questionDetail.propertiesTitle')}:
            </Typography>
            <Grid container spacing={2}>
              <Grid item xs={12} sm={3}>
                <FormControl fullWidth size="small">
                  <InputLabel id="question-detail-difficulty-label">{t('components.questionDetail.difficulty')}</InputLabel>
                  <Select
                    labelId="question-detail-difficulty-label"
                    value={editData.difficulty}
                    onChange={(e) => setField('difficulty', e.target.value)}
                    label={t('components.questionDetail.difficulty')}
                  >
                    <MenuItem value="easy">{t('components.questionReviewDetail.difficultyEasy')}</MenuItem>
                    <MenuItem value="medium">{t('components.questionReviewDetail.difficultyMedium')}</MenuItem>
                    <MenuItem value="hard">{t('components.questionReviewDetail.difficultyHard')}</MenuItem>
                  </Select>
                </FormControl>
              </Grid>
              <Grid item xs={12} sm={3}>
                <FormControl fullWidth size="small">
                  <InputLabel id="question-detail-bloom-label" shrink>
                    {t('components.questionDetail.bloomLevel')}
                  </InputLabel>
                  <Select
                    labelId="question-detail-bloom-label"
                    displayEmpty
                    notched
                    value={editData.bloom_level ?? ''}
                    onChange={(e) => setField('bloom_level', e.target.value === '' ? undefined : Number(e.target.value))}
                    label={t('components.questionDetail.bloomLevel')}
                  >
                    <MenuItem value="">{t('components.questionEditor.bloomNotSpecified')}</MenuItem>
                    <MenuItem value={1}>1 - {t('composer.questionPool.bloomRemember')}</MenuItem>
                    <MenuItem value={2}>2 - {t('composer.questionPool.bloomUnderstand')}</MenuItem>
                    <MenuItem value={3}>3 - {t('composer.questionPool.bloomApply')}</MenuItem>
                    <MenuItem value={4}>4 - {t('composer.questionPool.bloomAnalyze')}</MenuItem>
                    <MenuItem value={5}>5 - {t('composer.questionPool.bloomEvaluate')}</MenuItem>
                    <MenuItem value={6}>6 - {t('composer.questionPool.bloomCreate')}</MenuItem>
                  </Select>
                </FormControl>
              </Grid>
              <Grid item xs={12} sm={3}>
                <FormControl fullWidth size="small">
                  <InputLabel id="question-detail-ln-label" shrink>
                    {t('components.questionDetail.lnLevelLabel')}
                  </InputLabel>
                  <Select
                    labelId="question-detail-ln-label"
                    displayEmpty
                    notched
                    value={editData.ln_level ?? ''}
                    onChange={(e) => setField('ln_level', e.target.value === '' ? undefined : Number(e.target.value))}
                    label={t('components.questionDetail.lnLevelLabel')}
                  >
                    <MenuItem value="">{t('components.questionEditor.bloomNotSpecified')}</MenuItem>
                    {[1, 2, 3, 4].map((level) => (
                      <MenuItem key={level} value={level}>{level}</MenuItem>
                    ))}
                  </Select>
                </FormControl>
              </Grid>
              <Grid item xs={12} sm={3}>
                <TextField
                  label={t('components.questionDetail.estimatedTime')}
                  type="number"
                  fullWidth
                  size="small"
                  value={editData.estimated_time_minutes ?? ''}
                  onChange={(e) => setField('estimated_time_minutes', e.target.value ? parseInt(e.target.value) : undefined)}
                  inputProps={{ min: 1 }}
                />
              </Grid>
            </Grid>
          </Box>
        )}

        {/* TF-400: tested competency (HK) + LN level, read-only, for editors too */}
        {question.competency && (
          <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1, mt: 2 }}>
                <>
                  <Divider />
                  <Typography variant="subtitle2" color="text.secondary">
                    {t('components.questionDetail.competency')}:
                  </Typography>
                  <Typography variant="body2">
                    <strong>{question.competency.code}</strong>
                    {question.competency.title ? ` — ${question.competency.title}` : ''}
                  </Typography>
                  <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 0.5, mt: 0.5 }}>
                    {question.competency.module_code && (
                      <Chip
                        size="small"
                        variant="outlined"
                        label={t('components.questionDetail.competencyModule', {
                          module: question.competency.module_code,
                        })}
                      />
                    )}
                    {question.ln_level && (
                      <Chip
                        size="small"
                        variant="outlined"
                        color="info"
                        label={t('components.questionDetail.lnLevel', {
                          level: question.ln_level,
                        })}
                      />
                    )}
                  </Box>
                </>
          </Box>
        )}

        {/* Tags read-only here; editing lives in the metadata bar below */}
        {question.tags && question.tags.length > 0 && (
          <Box sx={{ mt: 2, display: 'flex', flexWrap: 'wrap', gap: 0.5 }}>
            {[...question.tags].sort((a, b) => a.name.localeCompare(b.name)).map((tag) => (
              <Chip
                key={tag.id}
                icon={<LocalOfferOutlinedIcon />}
                label={tag.name}
                size="small"
                sx={{
                  bgcolor: (theme) => `${theme.palette.secondary.light}22`,
                  color: 'secondary.dark',
                  border: '1px solid',
                  borderColor: (theme) => `${theme.palette.secondary.light}66`,
                  '& .MuiChip-icon': { color: 'secondary.light', fontSize: 14 },
                }}
              />
            ))}
          </Box>
        )}
      </Paper>

      {/* Save: edit_questions; approve/reject: assigned reviewer only */}
      {(canEditContent || isReviewer) && (
        <Box sx={{ display: 'flex', gap: 2, mb: 3 }}>
          {canEditContent && (
            <Button
              variant="contained"
              startIcon={<Save />}
              onClick={handleSave}
              disabled={saving || isEditLocked}
            >
              {t('components.questionDetail.save')}
            </Button>
          )}
          {canEditContent && isEditLocked && (
            <Button
              variant="outlined"
              startIcon={<Save />}
              onClick={handleSaveAsNewVersion}
              disabled={saving || !isDirty}
            >
              {t('components.questionDraft.saveAsNewVersion')}
            </Button>
          )}
          {isReviewer && (
            <>
              <Button
                variant="contained"
                color="success"
                startIcon={<CheckCircle />}
                onClick={handleApproveClick}
                disabled={saving || isDirty || question.review_status === ReviewStatus.APPROVED}
              >
                {t('components.questionCard.approveBtn')}
              </Button>
              <Button
                variant="contained"
                color="error"
                startIcon={<Cancel />}
                onClick={handleReject}
                disabled={saving || question.review_status === ReviewStatus.REJECTED}
              >
                {t('components.questionCard.rejectBtn')}
              </Button>
            </>
          )}
        </Box>
      )}

      {isReviewer && isDirty && (
        <Alert severity="info" sx={{ mb: 2 }}>
          {t('components.questionDraft.unsavedBeforeApprove')}
        </Alert>
      )}

      {/* EXAMCRAFT-231: rule-based hints, no approval */}
      {canCheck && (
        <Paper sx={{ p: 2, mb: 3 }}>
          <QuestionCheckHints hints={hints} loading={hintsLoading} error={hintsError} />
        </Paper>
      )}

      <ApproveConfirmDialog
        open={approveOpen}
        hints={hints}
        hintsLoading={hintsLoading}
        hintsError={hintsError}
        busy={saving}
        onConfirm={handleApprove}
        onCancel={() => setApproveOpen(false)}
      />

      {/* EXAMCRAFT-191: head metadata, independent of the version status */}
      <QuestionMetadataBar question={question} onQuestionChanged={setQuestion} />

      {/* EXAMCRAFT-190: versions with review workflow actions */}
      <QuestionVersionPanel
        question={question}
        onQuestionChanged={(updated) => {
          setQuestion(updated);
          // The inline edit form must not keep the content from page load,
          // otherwise its Save would overwrite what the panel just changed.
          resetTo(updated);
          setStaleQuestion(null);
        }}
        onSuccess={(message) => { setError(null); setSuccess(message); }}
        onError={(message) => { setSuccess(null); setError(message); }}
      />

      {/* Comments */}
      <Paper sx={{ p: 3 }}>
        <Typography variant="h6" gutterBottom>
          {t('components.questionDetail.comments')}
        </Typography>
        <Box sx={{ display: 'flex', gap: 1, mb: 2 }}>
          <TextField
            fullWidth
            size="small"
            placeholder={t('components.questionDetail.addCommentPlaceholder')}
            value={commentText}
            onChange={(e) => setCommentText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                handleAddComment();
              }
            }}
          />
          <Button
            variant="contained"
            onClick={handleAddComment}
            disabled={!commentText.trim() || saving}
            startIcon={<Send />}
          >
            {t('components.questionDetail.send')}
          </Button>
        </Box>
        {comments.length === 0 ? (
          <Typography variant="body2" color="text.secondary">
            {t('components.questionDetail.noComments')}
          </Typography>
        ) : (
          <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
            {comments.map((comment) => (
              <Card key={comment.id} variant="outlined">
                <CardContent sx={{ py: 1, '&:last-child': { pb: 1 } }}>
                  <Typography variant="body2">{comment.comment_text}</Typography>
                  <Typography variant="caption" color="text.secondary">
                    {comment.author || t('components.questionDetail.unknownAuthor')} &middot; {new Date(comment.created_at).toLocaleString(getDateLocale(i18n.language))} &middot; {comment.comment_type}
                  </Typography>
                </CardContent>
              </Card>
            ))}
          </Box>
        )}
      </Paper>
      </Box>

      {/* EXAMCRAFT-231/267: AI panel from premium/, side column, absent without it.
          Assigned reviewer only (the draft is shared with the form). */}
      {isReviewer && (
        <AiEditPanelGate
          questionId={question.id}
          baseVersionId={baseVersionId}
          draft={editData}
          onKeepSuggestion={keepSuggestion}
          savedSignal={savedSignal}
          onTargetChange={setAiTarget}
        />
      )}
    </Box>
  );
};

export default QuestionReviewDetail;
