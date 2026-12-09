import React, { useEffect, useState } from 'react';
import GitSourceInfo from '../documents/GitSourceInfo';
import { useTranslation } from 'react-i18next';
import { useQuery } from '@tanstack/react-query';
import {
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  Button,
  CircularProgress,
} from '@mui/material';
import { appErrorFromAxios, translateError } from '../../errors';
import { ComposerService } from '../../services/ComposerService';
import MarkdownRenderer from '../MarkdownRenderer';
import type { ApprovedQuestionDetail, SimilarQuestion } from '../../types/composer';

const DIFFICULTY_COLORS: Record<string, string> = {
  easy: 'bg-green-100 text-green-700',
  medium: 'bg-yellow-100 text-yellow-700',
  hard: 'bg-red-100 text-red-700',
};

interface QuestionPreviewModalProps {
  /** Question id to preview, or null to keep the modal closed. */
  questionId: number | null;
  /** Whether the question is already part of the exam (toggles the action button). */
  isAdded: boolean;
  /** Whether add/remove is allowed (exam in draft). When false the action is disabled. */
  canEdit: boolean;
  onAdd: () => void;
  onRemove: () => void;
  onClose: () => void;
  /** Open another question in this modal (from the similar-questions list). */
  onOpenQuestion?: (id: number) => void;
}

/**
 * TF-405: purely read-only detail modal for a question. Loads the detail
 * only on open (lazy via React Query) and marks the correct answer.
 * Opened by the exam composer both from the question pool (left) and from
 * the exam questions (right); the action button toggles between
 * "+ Add" and "− Remove" depending on state.
 */
const QuestionPreviewModal: React.FC<QuestionPreviewModalProps> = ({
  questionId,
  isAdded,
  canEdit,
  onAdd,
  onRemove,
  onClose,
  onOpenQuestion,
}) => {
  const { t } = useTranslation();
  const open = questionId !== null;

  const { data, isLoading, isError, error } = useQuery<ApprovedQuestionDetail>({
    queryKey: ['approvedQuestionDetail', questionId],
    queryFn: () => ComposerService.getApprovedQuestion(questionId as number),
    enabled: open,
  });

  // EXAMCRAFT-16: similar questions load on demand only (one embedding call).
  const [showSimilar, setShowSimilar] = useState(false);
  useEffect(() => {
    setShowSimilar(false);
  }, [questionId]);

  const similar = useQuery<SimilarQuestion[]>({
    queryKey: ['similarQuestions', questionId],
    queryFn: () => ComposerService.getSimilarQuestions(questionId as number),
    enabled: open && showSimilar,
    retry: false, // each attempt costs an embedding call
  });

  const TYPE_LABELS: Record<string, string> = {
    single_choice: t('composer.questionPool.typeMultipleChoice'),
    multiple_choice: t('composer.questionPool.typeMultipleResponse'),
    true_false: t('composer.questionPool.typeTrueFalse'),
    open_ended: t('composer.questionPool.typeOpenEnded'),
  };
  const DIFFICULTY_LABELS: Record<string, string> = {
    easy: t('composer.questionPool.difficultyEasy'),
    medium: t('composer.questionPool.difficultyMedium'),
    hard: t('composer.questionPool.difficultyHard'),
  };

  return (
    <Dialog open={open} onClose={onClose} maxWidth="sm" fullWidth>
      <DialogTitle>{t('composer.questionPool.previewTitle')}</DialogTitle>
      <DialogContent dividers>
        {isLoading && (
          <div className="flex justify-center py-10" role="status" aria-live="polite">
            <CircularProgress size={28} />
          </div>
        )}

        {isError && (
          <p className="text-sm text-red-600 py-6">
            {translateError(appErrorFromAxios(error, 'exams_approved_question_load_failed'), t, 'composer.questionPool.previewError')}
          </p>
        )}

        {data && (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center gap-2">
              <span
                className={`text-xs px-2 py-0.5 rounded-full ${
                  DIFFICULTY_COLORS[data.difficulty] ?? 'bg-gray-100 text-gray-700'
                }`}
              >
                {DIFFICULTY_LABELS[data.difficulty] ?? data.difficulty}
              </span>
              <span className="text-xs px-2 py-0.5 rounded-full bg-gray-100 text-gray-700">
                {TYPE_LABELS[data.question_type] ?? data.question_type}
              </span>
              {data.bloom_level != null && (
                <span className="text-xs px-2 py-0.5 rounded-full bg-gray-100 text-gray-700">
                  {t('composer.questionPool.previewBloom', { level: data.bloom_level })}
                </span>
              )}
              {data.ln_level != null && (
                <span className="text-xs px-2 py-0.5 rounded-full bg-gray-100 text-gray-700">
                  {t('composer.questionPool.previewLn', { level: data.ln_level })}
                </span>
              )}
            </div>

            <div className="text-[15px] font-medium text-gray-900">
              <MarkdownRenderer content={data.question_text} variant="compact" />
            </div>

            {data.options.length > 0 && (
              <ul className="space-y-1.5">
                {data.options.map((opt, idx) => (
                  <li
                    key={idx}
                    className={`flex items-start gap-2 text-sm px-2.5 py-1.5 rounded border ${
                      opt.is_correct
                        ? 'bg-green-50 border-green-300 text-green-900 font-medium'
                        : 'bg-white border-gray-200 text-gray-700'
                    }`}
                  >
                    <span aria-hidden="true" className="mt-0.5">
                      {opt.is_correct ? '✓' : '○'}
                    </span>
                    <div className="flex-1 min-w-0">
                      <MarkdownRenderer content={opt.text} variant="compact" />
                    </div>
                  </li>
                ))}
              </ul>
            )}

            {data.options.length === 0 && data.correct_answer && (
              <div>
                <p className="text-xs font-semibold text-gray-500 uppercase tracking-wide mb-1">
                  {t('composer.questionPool.previewModelAnswer')}
                </p>
                <div className="text-sm text-gray-800 bg-green-50 border border-green-200 rounded px-2.5 py-2">
                  <MarkdownRenderer content={data.correct_answer} variant="compact" />
                </div>
              </div>
            )}

            {data.explanation && (
              <div>
                <p className="text-xs font-semibold text-gray-500 uppercase tracking-wide mb-1">
                  {t('composer.questionPool.previewExplanation')}
                </p>
                <div className="text-sm text-gray-700">
                  <MarkdownRenderer content={data.explanation} variant="compact" />
                </div>
              </div>
            )}

            {data.competency && (
              <div>
                <p className="text-xs font-semibold text-gray-500 uppercase tracking-wide mb-1">
                  {t('composer.questionPool.previewCompetency')}
                </p>
                <p className="text-sm text-gray-700">
                  <span className="font-medium">{data.competency.code}</span> — {data.competency.title}
                </p>
              </div>
            )}

            {data.source_documents.length > 0 && (
              <div>
                <p className="text-xs font-semibold text-gray-500 uppercase tracking-wide mb-1">
                  {t('composer.questionPool.previewSource')}
                </p>
                <ul className="text-sm text-gray-700 list-disc list-inside">
                  {data.source_documents.map((doc) => (
                    <li key={doc.id}>
                      {doc.title}
                      <GitSourceInfo source={doc.source} pathOnly />
                    </li>
                  ))}
                </ul>
              </div>
            )}

            <div>
              <p className="text-xs font-semibold text-gray-500 uppercase tracking-wide mb-1">
                {t('composer.questionPool.similarTitle')}
              </p>
              {!showSimilar && (
                <Button size="small" onClick={() => setShowSimilar(true)}>
                  {t('composer.questionPool.similarShow')}
                </Button>
              )}
              {showSimilar && similar.isLoading && (
                <div role="status" aria-live="polite">
                  <CircularProgress size={18} />
                </div>
              )}
              {showSimilar && similar.isError && (
                <p className="text-sm text-red-600">
                  {translateError(
                    appErrorFromAxios(similar.error, 'exams_approved_questions_load_failed'),
                    t,
                    'composer.questionPool.previewError'
                  )}
                </p>
              )}
              {showSimilar && similar.data && similar.data.length === 0 && (
                <p className="text-sm text-gray-500">{t('composer.questionPool.similarNone')}</p>
              )}
              {showSimilar && similar.data && similar.data.length > 0 && (
                <ul className="space-y-1.5">
                  {similar.data.map((q) => (
                    <li
                      key={q.id}
                      className="flex items-start gap-2 text-sm px-2.5 py-1.5 rounded border border-gray-200"
                    >
                      <div className="flex-1 min-w-0">
                        <MarkdownRenderer content={q.question_text} variant="compact" />
                        <span className="text-xs text-gray-500">
                          {t('composer.questionPool.similarScore', {
                            percent: Math.round(q.similarity_score * 100),
                          })}
                        </span>
                      </div>
                      {onOpenQuestion && (
                        <Button size="small" onClick={() => onOpenQuestion(q.id)}>
                          {t('composer.questionPool.similarOpen')}
                        </Button>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        )}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} color="inherit">
          {t('composer.questionPool.previewClose')}
        </Button>
        {isAdded ? (
          <Button
            onClick={() => {
              onRemove();
              onClose();
            }}
            disabled={!canEdit || !data}
            variant="outlined"
            color="error"
          >
            − {t('composer.questionPool.previewRemove')}
          </Button>
        ) : (
          <Button
            onClick={() => {
              onAdd();
              onClose();
            }}
            disabled={!canEdit || !data}
            variant="contained"
          >
            + {t('composer.questionPool.add')}
          </Button>
        )}
      </DialogActions>
    </Dialog>
  );
};

export default QuestionPreviewModal;
