/**
 * ReviewQueue Component
 * Main component for question review workflow
 */

import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Box,
  Typography,
  Paper,
  Grid,
  TextField,
  Button,
  Stack,
  Alert,
  CircularProgress,
  Card,
  Chip,
  CardContent,
  IconButton,
  Tooltip,
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
} from '@mui/material';
import { Refresh, Archive, Inventory2, } from '@mui/icons-material';
import { useTranslation } from 'react-i18next';
import { ReviewService } from '../services/ReviewService';
import { translateError } from '../errors';
import { useAuth } from '../contexts/AuthContext';
import {
  QuestionReview,
  ReviewFilters,
  ReviewStatus,
  CommentCreateRequest,
  QuestionReviewUpdateRequest,
} from '../types/review';
import QuestionRow from './questions/QuestionRow';
import QuestionFilterBar from './questions/QuestionFilterBar';
import QuestionListPagination from './questions/QuestionListPagination';
import CatalogRowActions from './questions/CatalogRowActions';
import { reviewToRowData } from './questions/questionRowAdapters';
import { useQuestionListUrlState } from '../hooks/useQuestionListUrlState';
import { useQuestionFilterOptions } from '../hooks/useQuestionFilterOptions';
import { toApiParams } from '../utils/questionListParams';
import QuestionEditor from './QuestionEditor';
import { useActivityHeartbeat } from '../hooks/useActivityHeartbeat';

const statusColor = (
  status: ReviewStatus,
): 'default' | 'success' | 'error' | 'warning' | 'info' => {
  switch (status) {
    case ReviewStatus.APPROVED:
      return 'success';
    case ReviewStatus.REJECTED:
      return 'error';
    case ReviewStatus.EDITED:
      return 'warning';
    case ReviewStatus.IN_REVIEW:
      return 'info';
    default:
      return 'default';
  }
};

const ReviewQueue: React.FC = () => {
  const { t } = useTranslation();
  const navigate = useNavigate();
  // TF-838: Live-Activity presence for the "questions_review" bucket.
  useActivityHeartbeat('questions_review');
  const [questions, setQuestions] = useState<QuestionReview[]>([]);
  const [loading, setLoading] = useState(false);
  // The failure itself plus the key to fall back to — not the rendered
  // sentence. translateError() needs `t`, and calling it inside the
  // loadQuestions useCallback below would put `t` in its dependency array and
  // reload the queue on every language switch. Resolved at render instead.
  type Failure = { error: unknown; fallbackKey: string };
  const [failure, setFailure] = useState<Failure | null>(null);

  // Statistics
  const [stats, setStats] = useState({
    total: 0,
    pending: 0,
    approved: 0,
    rejected: 0,
    in_review: 0,
  });

  // The filters `stats` were loaded for; the pager only trusts a total of the current ones.
  const [statsFor, setStatsFor] = useState<ReviewFilters | null>(null);

  // Filters, sort and paging live in the URL (EXAMCRAFT-195): reload, back
  // navigation and shared links restore the same view.
  const { state: listState, update: updateList, reset: resetList, ignored, dismissIgnored } =
    useQuestionListUrlState('catalog');
  const {
    tags: filterTags,
    competencies: filterCompetencies,
    error: optionsError,
  } = useQuestionFilterOptions();
  const filters = useMemo<ReviewFilters>(
    () => ({
      ...toApiParams(listState),
      status: listState.status as ReviewStatus | undefined,
      archived_only: listState.archived_only || undefined,
    }),
    [listState],
  );

  // Editor Dialog
  const [editorOpen, setEditorOpen] = useState(false);
  const [selectedQuestion, setSelectedQuestion] = useState<QuestionReview | null>(null);

  // Comment Dialog
  const [commentDialogOpen, setCommentDialogOpen] = useState(false);
  const [commentText, setCommentText] = useState('');
  const [commentQuestionId, setCommentQuestionId] = useState<number | null>(null);

  // TF-396: Permission gating + hard-delete confirmation
  const { hasPermission } = useAuth();
  const canDelete = hasPermission('delete_questions');
  const [deleteQuestionId, setDeleteQuestionId] = useState<number | null>(null);
  // TF-408: Show delete error inline in the dialog (instead of a banner above, outside the viewport)
  const [deleteFailure, setDeleteFailure] = useState<Failure | null>(null);

  // Load questions
  // Only the newest request may write its result: a slow answer to an older
  // filter must not overwrite the list of the current one.
  const latestRequest = useRef(0);
  const loadQuestions = useCallback(async () => {
    const requestId = ++latestRequest.current;
    setLoading(true);
    setFailure(null);

    try {
      const response = await ReviewService.getReviewQueue(filters);
      if (requestId !== latestRequest.current) return;
      setQuestions(response.questions);
      setStats({
        total: response.total,
        pending: response.pending,
        approved: response.approved,
        rejected: response.rejected,
        in_review: response.in_review,
      });
      setStatsFor(filters);
    } catch (err) {
      if (requestId !== latestRequest.current) return;
      // Never leave the rows of the previous filter standing next to the error.
      setQuestions([]);
      setStats({ total: 0, pending: 0, approved: 0, rejected: 0, in_review: 0 });
      setStatsFor(null);
      setFailure({ error: err, fallbackKey: 'components.reviewQueue.errorLoad' });
    } finally {
      if (requestId === latestRequest.current) setLoading(false);
    }
  }, [filters]);

  useEffect(() => {
    loadQuestions();
  }, [loadQuestions]);

  const handleStartReview = async (questionId: number) => {
    try {
      setLoading(true);
      await ReviewService.startReview(questionId);
      navigate(`/questions/review/${questionId}`, { state: { fromList: true } });
    } catch (err) {
      setFailure({ error: err, fallbackKey: 'components.reviewQueue.errorStartReview' });
    } finally {
      setLoading(false);
    }
  };

  const handleEdit = (questionId: number) => {
    const question = questions.find(q => q.id === questionId);
    if (question) {
      setSelectedQuestion(question);
      setEditorOpen(true);
    }
  };

  const handleComment = (questionId: number) => {
    setCommentQuestionId(questionId);
    setCommentDialogOpen(true);
  };

  // TF-396: Archive / restore / hard-delete
  const handleArchive = async (questionId: number) => {
    setLoading(true);
    try {
      await ReviewService.archiveQuestion(questionId);
      await loadQuestions();
    } catch (err) {
      setFailure({ error: err, fallbackKey: 'components.reviewQueue.errorArchive' });
    } finally {
      setLoading(false);
    }
  };

  const handleRestore = async (questionId: number) => {
    setLoading(true);
    try {
      await ReviewService.restoreQuestion(questionId);
      await loadQuestions();
    } catch (err) {
      setFailure({ error: err, fallbackKey: 'components.reviewQueue.errorRestore' });
    } finally {
      setLoading(false);
    }
  };

  const handleDelete = (questionId: number) => {
    setDeleteFailure(null);
    setDeleteQuestionId(questionId);
  };

  // TF-408: Close dialog and reset delete error
  const closeDeleteDialog = () => {
    setDeleteQuestionId(null);
    setDeleteFailure(null);
  };

  const executeDelete = async () => {
    if (!deleteQuestionId) return;
    setLoading(true);
    setDeleteFailure(null);
    try {
      await ReviewService.deleteQuestion(deleteQuestionId);
      closeDeleteDialog();
      await loadQuestions();
    } catch (err) {
      // TF-408: Show the error inline in the open dialog — the dialog stays
      // open (deleteQuestionId unchanged) so the message always stays in the
      // user's focus, instead of as a banner above, outside the viewport.
      setDeleteFailure({ error: err, fallbackKey: 'components.reviewQueue.errorDelete' });
    } finally {
      setLoading(false);
    }
  };

  const handleSaveEdit = async (questionId: number, updates: QuestionReviewUpdateRequest) => {
    setLoading(true);
    try {
      await ReviewService.editQuestion(questionId, updates);
      // Closing the modal and reloading data happen once in onClose,
      // after the tags have also been saved.
    } catch (err) {
      setFailure({ error: err, fallbackKey: 'components.reviewQueue.errorSave' });
      throw err;
    } finally {
      setLoading(false);
    }
  };

  const handleAddComment = async () => {
    if (!commentQuestionId || !commentText.trim()) return;

    setLoading(true);
    try {
      const request: CommentCreateRequest = {
        comment_text: commentText,
        comment_type: 'general' as any,
      };

      await ReviewService.addComment(commentQuestionId, request);
      setCommentDialogOpen(false);
      setCommentText('');
      await loadQuestions();
    } catch (err) {
      setFailure({ error: err, fallbackKey: 'components.reviewQueue.errorComment' });
    } finally {
      setLoading(false);
    }
  };

  return (
    <Box sx={{ p: 3 }}>
      {/* Header */}
      <Box sx={{ mb: 3 }}>
        <Typography variant="h4" gutterBottom>
          {t('components.reviewQueue.title')}
        </Typography>
        <Typography variant="body2" color="text.secondary">
          {t('components.reviewQueue.subtitle')}
        </Typography>
      </Box>

      {/* Statistics */}
      <Grid container spacing={2} sx={{ mb: 3 }}>
        <Grid item xs={12} sm={6} md={2.4}>
          <Card>
            <CardContent>
              <Typography variant="h4">{stats.total}</Typography>
              <Typography variant="body2" color="text.secondary">{t('components.reviewQueue.statsTotal')}</Typography>
            </CardContent>
          </Card>
        </Grid>
        <Grid item xs={12} sm={6} md={2.4}>
          <Card sx={{ bgcolor: 'warning.light' }}>
            <CardContent>
              <Typography variant="h4">{stats.pending}</Typography>
              <Typography variant="body2">{t('components.reviewQueue.statsPending')}</Typography>
            </CardContent>
          </Card>
        </Grid>
        <Grid item xs={12} sm={6} md={2.4}>
          <Card sx={{ bgcolor: 'success.light' }}>
            <CardContent>
              <Typography variant="h4">{stats.approved}</Typography>
              <Typography variant="body2">{t('components.reviewQueue.statsApproved')}</Typography>
            </CardContent>
          </Card>
        </Grid>
        <Grid item xs={12} sm={6} md={2.4}>
          <Card sx={{ bgcolor: 'error.light' }}>
            <CardContent>
              <Typography variant="h4">{stats.rejected}</Typography>
              <Typography variant="body2">{t('components.reviewQueue.statsRejected')}</Typography>
            </CardContent>
          </Card>
        </Grid>
        <Grid item xs={12} sm={6} md={2.4}>
          <Card sx={{ bgcolor: 'info.light' }}>
            <CardContent>
              <Typography variant="h4">{stats.in_review}</Typography>
              <Typography variant="body2">{t('components.reviewQueue.statsInReview')}</Typography>
            </CardContent>
          </Card>
        </Grid>
      </Grid>

      {/* Filters (shared bar with the exam composer, EXAMCRAFT-195) */}
      <Paper sx={{ p: 2, mb: 3 }}>
        <QuestionFilterBar
          context="catalog"
          optionsError={optionsError}
          ignoredParams={ignored}
          onDismissIgnored={dismissIgnored}
          state={listState}
          onChange={updateList}
          onReset={resetList}
          tags={filterTags}
          competencies={filterCompetencies}
          extra={
            <>
              {/* TF-396: Archiv-Ansicht umschalten */}
              <Button
                variant={listState.archived_only ? 'contained' : 'outlined'}
                startIcon={listState.archived_only ? <Inventory2 /> : <Archive />}
                onClick={() => updateList({ archived_only: !listState.archived_only })}
                size="small"
              >
                {listState.archived_only
                  ? t('components.reviewQueue.showActive')
                  : t('components.reviewQueue.showArchived')}
              </Button>
              <Tooltip title={t('components.reviewQueue.refresh')}>
                <IconButton
                  aria-label={t('components.reviewQueue.refresh')}
                  onClick={loadQuestions}
                  disabled={loading}
                >
                  <Refresh />
                </IconButton>
              </Tooltip>
            </>
          }
        />
      </Paper>

      {/* Error Alert */}
      {failure && (
        <Alert severity="error" sx={{ mb: 2 }} onClose={() => setFailure(null)}>
          {translateError(failure.error, t, failure.fallbackKey)}
        </Alert>
      )}

      {/* Loading */}
      {loading && questions.length === 0 && (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 4 }}>
          <CircularProgress />
        </Box>
      )}

      {/* Questions List */}
      {!loading && !failure && questions.length === 0 && (
        <Alert severity="info">
          {t('components.reviewQueue.noQuestions')}
        </Alert>
      )}

      <Stack spacing={1.5}>
        {questions.map((question) => (
          <QuestionRow
            key={question.id}
            context="catalog"
            question={reviewToRowData(question)}
            highlight={question.review_status === ReviewStatus.PENDING}
            statusChip={
              <Chip
                size="small"
                label={t(`questionList.status.${question.review_status}`, question.review_status)}
                color={statusColor(question.review_status)}
              />
            }
            actions={
              <CatalogRowActions
                question={question}
                loading={loading}
                canDelete={canDelete}
                onStartReview={handleStartReview}
                onEdit={handleEdit}
                onComment={handleComment}
                onArchive={handleArchive}
                onRestore={handleRestore}
                onDelete={handleDelete}
              />
            }
          />
        ))}
      </Stack>

      {/* Pagination: page size 25/50/100, page = offset / limit */}
      {stats.total > 0 && (
        <QuestionListPagination
          total={stats.total}
          limit={listState.limit}
          offset={listState.offset}
          disabled={loading}
          totalCurrent={statsFor === filters}
          onChange={updateList}
        />
      )}

      {/* Editor Dialog */}
      {selectedQuestion && (
        <QuestionEditor
          question={selectedQuestion}
          open={editorOpen}
          onClose={() => { setEditorOpen(false); loadQuestions(); }}
          onSave={handleSaveEdit}
          loading={loading}
        />
      )}

      {/* Comment Dialog */}
      <Dialog open={commentDialogOpen} onClose={() => setCommentDialogOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle>{t('components.reviewQueue.addComment')}</DialogTitle>
        <DialogContent>
          <TextField
            autoFocus
            multiline
            rows={4}
            fullWidth
            label={t('components.reviewQueue.commentLabel')}
            value={commentText}
            onChange={(e) => setCommentText(e.target.value)}
            sx={{ mt: 1 }}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setCommentDialogOpen(false)}>{t('components.reviewQueue.cancelBtn')}</Button>
          <Button onClick={handleAddComment} variant="contained" disabled={!commentText.trim() || loading}>
            {t('components.reviewQueue.addCommentBtn')}
          </Button>
        </DialogActions>
      </Dialog>

      {/* TF-396: Hard-delete confirmation */}
      <Dialog
        open={deleteQuestionId !== null}
        onClose={closeDeleteDialog}
        maxWidth="sm"
        fullWidth
      >
        <DialogTitle>{t('components.reviewQueue.deleteTitle')}</DialogTitle>
        <DialogContent>
          <Typography>{t('components.reviewQueue.deleteConfirm')}</Typography>
          {/* TF-408: Delete error inline in the dialog — always in the viewport, right where the user is interacting */}
          {deleteFailure && (
            <Alert severity="error" sx={{ mt: 2 }}>
              {translateError(deleteFailure.error, t, deleteFailure.fallbackKey)}
            </Alert>
          )}
        </DialogContent>
        <DialogActions>
          <Button onClick={closeDeleteDialog}>{t('components.reviewQueue.cancelBtn')}</Button>
          <Button onClick={executeDelete} variant="contained" color="error" disabled={loading}>
            {t('components.reviewQueue.deleteConfirmBtn')}
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
};

export default ReviewQueue;
