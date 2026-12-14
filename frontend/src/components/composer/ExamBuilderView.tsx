import React, { useEffect, useRef, useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { appErrorFromAxios, translateError } from '../../errors';
import { ComposerService } from '../../services/ComposerService';
import { ExamStatus } from '../../types/composer';
import type { RegradeJob } from '../../types/composer';
import { useAuth } from '../../contexts/AuthContext';
import ExamMetadataBar from './ExamMetadataBar';
import QuestionPoolPanel from './QuestionPoolPanel';
import ExamQuestionsPanel from './ExamQuestionsPanel';
import AdoptVersionDialog from './AdoptVersionDialog';
import { useAdoptVersions } from './useAdoptVersions';
import ExportDialog from './ExportDialog';
import RepinRegradeDialog from './RepinRegradeDialog';
import QuestionPreviewModal from './QuestionPreviewModal';

// Backend codes meaning that the dialog is obsolete: the position or target version
// changed since it opened, or the re-pin is already committed.
const STALE_REPIN_CODES = new Set([
  'exams_repin_response_failed',
  'exams_repin_same_version',
  'exams_repin_target_not_approved',
  'exams_repin_target_not_found',
]);

function isLlmGradingTierError(err: unknown): boolean {
  const response = (err as { response?: { status?: unknown; data?: unknown } })?.response;
  if (response?.status !== 402) return false;
  const detail = (response.data as { detail?: { error_code?: unknown } } | undefined)?.detail;
  return detail?.error_code === 'auswertung_llm_grading_not_in_tier';
}

interface ExamBuilderViewProps {
  examId: number;
  onBack: () => void;
}

const ExamBuilderView: React.FC<ExamBuilderViewProps> = ({ examId, onBack }) => {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { hasPermission } = useAuth();
  // EXAMCRAFT-212: the backend requires both rights for «re-pin and re-grade».
  const canRepin = hasPermission('create_exams') && hasPermission('submissions:grade');
  const [repinEqId, setRepinEqId] = useState<number | null>(null);
  const [repinError, setRepinError] = useState<string | null>(null);
  // EXAMCRAFT-214: id of the running background re-grade; polled until it finishes.
  const [regradeJobId, setRegradeJobId] = useState<number | null>(null);
  const [exportOpen, setExportOpen] = useState(false);
  const [builderError, setBuilderError] = useState<string | null>(null);
  const [builderNotice, setBuilderNotice] = useState<string | null>(null);
  // TF-405: read-only preview modal, shared by both panels (left pool + right exam).
  const [previewQuestionId, setPreviewQuestionId] = useState<number | null>(null);

  const { data: exam, isLoading, isError } = useQuery({
    queryKey: ['exam', examId],
    queryFn: () => ComposerService.getExam(examId),
  });

  const { data: regradeJob, isError: regradePollFailed } = useQuery({
    queryKey: ['regrade-job', examId, regradeJobId],
    queryFn: () => ComposerService.getRegradeJob(examId, regradeJobId as number),
    enabled: regradeJobId !== null,
    refetchInterval: (query) => {
      const status = (query.state.data as RegradeJob | undefined)?.status;
      return status === 'succeeded' || status === 'partial' || status === 'failed' ? false : 3000;
    },
  });

  // EXAMCRAFT-265: newest job per position, read from the backend so the state
  // (running, failed, done) survives a reload; polls while a job is active.
  const { data: regradeJobs = [], isError: regradeListFailed } = useQuery({
    queryKey: ['regrade-jobs', examId],
    queryFn: () => ComposerService.listRegradeJobs(examId),
    enabled: !!exam?.has_submissions && canRepin,
    refetchInterval: (query) => {
      const jobs = (query.state.data as RegradeJob[] | undefined) ?? [];
      return jobs.some((j) => j.status === 'queued' || j.status === 'running') ? 3000 : false;
    },
  });
  const regradeJobByEq = new Map(regradeJobs.map((j) => [j.exam_question_id, j]));
  const regradeActive = regradeJobs.some((j) => j.status === 'queued' || j.status === 'running');

  const invalidateRegradeJobs = () => {
    queryClient.invalidateQueries({ queryKey: ['regrade-jobs', examId] });
  };

  const invalidateExam = () => {
    queryClient.invalidateQueries({ queryKey: ['exam', examId] });
    queryClient.invalidateQueries({ queryKey: ['exams'] });
  };

  const addMutation = useMutation({
    mutationFn: (qIds: number[]) => ComposerService.addQuestions(examId, qIds),
    onSuccess: invalidateExam,
    onError: (err) => {
      setBuilderError(translateError(appErrorFromAxios(err, 'exams_question_add_failed'), t, 'composer.examBuilder.errorAddQuestions'));
    },
  });

  const removeMutation = useMutation({
    mutationFn: (eqId: number) => ComposerService.removeExamQuestion(examId, eqId),
    onSuccess: invalidateExam,
    onError: (err) => {
      setBuilderError(translateError(appErrorFromAxios(err, 'exams_question_remove_failed'), t, 'composer.examBuilder.errorRemoveQuestion'));
    },
  });

  const updatePointsMutation = useMutation({
    mutationFn: ({ eqId, points }: { eqId: number; points: number }) =>
      ComposerService.updateExamQuestion(examId, eqId, { points }),
    onSuccess: invalidateExam,
    onError: (err) => {
      setBuilderError(translateError(appErrorFromAxios(err, 'exams_question_points_update_failed'), t, 'composer.examBuilder.errorUpdatePoints'));
    },
  });

  const adopt = useAdoptVersions({
    examId,
    onDone: invalidateExam,
    onError: setBuilderError,
    positionOf: (eqId) => exam?.questions.find((q) => q.id === eqId)?.position,
    onNotice: (message) => {
      setBuilderError(null);
      setBuilderNotice(message);
    },
  });

  const repinMutation = useMutation({
    mutationFn: ({ eqId, targetVersionId, reason }: { eqId: number; targetVersionId: number; reason: string }) =>
      ComposerService.repinAndRegrade(examId, eqId, targetVersionId, reason),
    onSuccess: (result) => {
      setRepinEqId(null);
      setRepinError(null);
      setBuilderError(null);
      setBuilderNotice(t('composer.examBuilder.repinStarted'));
      setRegradeJobId(result.regrade_job.id);
      invalidateRegradeJobs();
      invalidateExam();
      queryClient.invalidateQueries({ queryKey: ['exam-version-diff', examId] });
    },
    onError: (err) => {
      setBuilderNotice(null);
      // The tier gate answers 402 with the nested quota envelope, which the
      // ADR-0005 mapping cannot read: without this the user only saw the
      // generic «re-pin failed» (EXAMCRAFT-49). The gate fires before anything
      // is changed, so say that, and keep the dialog open.
      if (isLlmGradingTierError(err)) {
        setRepinError(t('composer.examBuilder.repinLlmGradingLocked'));
        return;
      }
      const appError = appErrorFromAxios(err, 'exams_repin_failed');
      const message = translateError(appError, t, 'errors.exams_repin_failed');
      if (STALE_REPIN_CODES.has(appError.code)) {
        // The position changed under us: the «newer version» hint disappears on
        // reload and takes the dialog with it, so show the error in the banner.
        setRepinEqId(null);
        setRepinError(null);
        setBuilderError(message);
        invalidateExam();
      } else {
        // Keep the dialog open so the reason is not lost.
        setRepinError(message);
        // A 5xx can also come after the commit (response could not be built):
        // reload so the page shows the real pin instead of the stale one.
        invalidateExam();
      }
    },
  });

  const retryMutation = useMutation({
    mutationFn: (jobId: number) => ComposerService.retryRegradeJob(examId, jobId),
    onSuccess: (job) => {
      setBuilderError(null);
      setBuilderNotice(t('composer.examBuilder.regradeRetryStarted'));
      setRegradeJobId(job.id);
      invalidateRegradeJobs();
    },
    onError: (err) => {
      setBuilderNotice(null);
      setBuilderError(
        translateError(
          appErrorFromAxios(err, 'exams_regrade_retry_enqueue_failed'),
          t,
          'errors.exams_regrade_retry_enqueue_failed'
        )
      );
      // The job list may be outdated (e.g. another tab already retried).
      invalidateRegradeJobs();
    },
  });

  // The job finished: replace the «started» notice with its outcome.
  useEffect(() => {
    if (!regradeJob || regradeJob.id !== regradeJobId) return;
    if (regradeJob.status === 'queued' || regradeJob.status === 'running') return;
    setRegradeJobId(null);
    if (regradeJob.status === 'failed') {
      setBuilderNotice(null);
      const failedText =
        regradeJob.regraded_count > 0
          ? t('composer.examBuilder.repinRegradeFailedAfterProgress', { count: regradeJob.regraded_count })
          : t('composer.examBuilder.repinRegradeFailed');
      setBuilderError(
        regradeJob.moodle_feedback_stale
          ? `${failedText} ${t('composer.examBuilder.repinMoodleStale')}`
          : failedText
      );
    } else {
      const parts = [t('composer.examBuilder.repinDone', { count: regradeJob.regraded_count })];
      if (regradeJob.answers_failed > 0) {
        parts.push(t('composer.examBuilder.repinPartial', { count: regradeJob.answers_failed }));
      }
      if (regradeJob.moodle_feedback_stale) {
        parts.push(t('composer.examBuilder.repinMoodleStale'));
      }
      setBuilderError(null);
      setBuilderNotice(parts.join(' '));
    }
    invalidateRegradeJobs();
    invalidateExam();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [regradeJob, regradeJobId]);

  // A job that finishes while the page is open after a reload has no
  // `regradeJobId`: refresh the exam (stale Moodle flag, grades) when the list
  // goes from active to idle.
  const wasRegradeActive = useRef(false);
  useEffect(() => {
    if (wasRegradeActive.current && !regradeActive) {
      invalidateExam();
    }
    wasRegradeActive.current = regradeActive;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [regradeActive]);

  // The status endpoint is unreachable: stop polling instead of spinning forever.
  useEffect(() => {
    if (regradePollFailed && regradeJobId !== null) {
      setRegradeJobId(null);
      setBuilderNotice(null);
      setBuilderError(t('composer.examBuilder.repinPollFailed'));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [regradePollFailed]);

  const reorderMutation = useMutation({
    mutationFn: (order: { id: number; position: number }[]) =>
      ComposerService.reorderQuestions(examId, order),
    onSuccess: invalidateExam,
    onError: (err) => {
      setBuilderError(translateError(appErrorFromAxios(err, 'exams_questions_reorder_failed'), t, 'composer.examBuilder.errorReorder'));
    },
  });

  if (isLoading) {
    return <div className="text-center py-12 text-gray-500">{t('composer.examBuilder.loading')}</div>;
  }

  if (isError || !exam) {
    return (
      <div className="text-center py-12">
        <p className="text-red-500">{t('composer.examBuilder.loadError')}</p>
        <button
          onClick={onBack}
          className="mt-4 text-sm text-gray-500 hover:text-gray-700 underline"
        >
          {t('composer.examBuilder.backToOverview')}
        </button>
      </div>
    );
  }

  const adoptPositions = exam.questions.filter((q) => adopt.targets?.includes(q.id));
  const addedQuestionIds = new Set(exam.questions.map((q) => q.question_id));
  const isDraft = exam.status === ExamStatus.DRAFT;

  return (
    <div className="space-y-4" data-testid="exam-builder">
      {/* Back button */}
      <button
        onClick={onBack}
        className="text-sm text-gray-500 hover:text-gray-700 flex items-center gap-1 transition-colors"
      >
        <span aria-hidden="true">&larr;</span> {t('composer.examBuilder.backToOverview')}
      </button>

      {/* Error banner */}
      {builderError && (
        <div className="bg-red-50 border border-red-200 text-red-700 px-4 py-3 rounded-lg flex justify-between items-center">
          <span>{builderError}</span>
          <button
            onClick={() => setBuilderError(null)}
            className="ml-4 text-red-500 hover:text-red-700 font-bold text-lg leading-none"
            aria-label={t('composer.examBuilder.closeError')}
          >
            &times;
          </button>
        </div>
      )}

      {/* The job list cannot be read: derived, so it clears itself on recovery. */}
      {regradeListFailed && (
        <div role="alert" className="bg-red-50 border border-red-200 text-red-700 px-4 py-3 rounded-lg">
          {t('composer.examBuilder.repinPollFailed')}
        </div>
      )}

      {builderNotice && (
        <div className="bg-amber-50 border border-amber-200 text-amber-800 px-4 py-3 rounded-lg flex justify-between items-center">
          <span>{builderNotice}</span>
          <button
            onClick={() => setBuilderNotice(null)}
            className="ml-4 text-amber-600 hover:text-amber-800 font-bold text-lg leading-none"
            aria-label={t('composer.examBuilder.closeError')}
          >
            &times;
          </button>
        </div>
      )}

      {/* Top metadata bar */}
      <ExamMetadataBar
        exam={exam}
        onExport={() => setExportOpen(true)}
        onInvalidate={invalidateExam}
      />

      {/* Two-column builder layout */}
      <div className="flex gap-4" style={{ minHeight: '60vh' }}>
        {/* Left: Question Pool */}
        <div className="w-1/2 min-w-0">
          <QuestionPoolPanel
            addedQuestionIds={addedQuestionIds}
            onAddQuestions={(ids) => addMutation.mutate(ids)}
            examId={examId}
            disabled={!isDraft}
            onInvalidate={invalidateExam}
            defaultDocumentIds={exam.default_document_ids ?? []}
            onPreview={setPreviewQuestionId}
          />
        </div>

        {/* Right: Exam Questions (DnD) */}
        <div className="w-1/2 min-w-0">
          <ExamQuestionsPanel
            questions={exam.questions}
            disabled={!isDraft}
            onRemove={(eqId) => removeMutation.mutate(eqId)}
            onUpdatePoints={(eqId, points) =>
              updatePointsMutation.mutate({ eqId, points })
            }
            onReorder={(order) => reorderMutation.mutate(order)}
            onPreview={setPreviewQuestionId}
            onAdoptVersion={(eqId) => adopt.open([eqId])}
            onAdoptAll={adopt.open}
            canAdopt={!exam.has_submissions}
            adoptPending={adopt.pending}
            onRepinAndRegrade={
              exam.has_submissions && canRepin
                ? (eqId) => {
                    setRepinError(null);
                    setRepinEqId(eqId);
                  }
                : undefined
            }
            repinPending={repinMutation.isPending || regradeJobId !== null || regradeActive || regradeListFailed}
            regradeJobs={exam.has_submissions && canRepin ? regradeJobByEq : undefined}
            onRetryRegrade={(jobId) => retryMutation.mutate(jobId)}
            retryPending={retryMutation.isPending || regradeJobId !== null}
          />
        </div>
      </div>

      <RepinRegradeDialog
        examId={examId}
        question={exam.questions.find((q) => q.id === repinEqId) ?? null}
        pending={repinMutation.isPending}
        error={repinError}
        onCancel={() => {
          setRepinEqId(null);
          setRepinError(null);
        }}
        onConfirm={(eqId, targetVersionId, reason) =>
          repinMutation.mutate({ eqId, targetVersionId, reason })
        }
      />

      <AdoptVersionDialog
        open={adopt.targets !== null}
        examId={examId}
        positions={adoptPositions}
        pending={adopt.pending}
        onClose={adopt.close}
        onConfirm={() => adopt.confirm(adoptPositions.map((q) => q.id))}
      />

      {/* Export Dialog */}
      <ExportDialog
        open={exportOpen}
        onClose={() => setExportOpen(false)}
        examId={examId}
        examTitle={exam.title}
        hasQuestions={exam.questions.length > 0}
      />

      {/* TF-405: read-only preview modal, shared by both panels */}
      <QuestionPreviewModal
        questionId={previewQuestionId}
        onOpenQuestion={setPreviewQuestionId}
        isAdded={previewQuestionId !== null && addedQuestionIds.has(previewQuestionId)}
        canEdit={isDraft}
        onAdd={() => {
          if (previewQuestionId !== null) {
            addMutation.mutate([previewQuestionId]);
          }
        }}
        onRemove={() => {
          if (previewQuestionId === null) return;
          const eq = exam.questions.find((q) => q.question_id === previewQuestionId);
          if (eq) {
            removeMutation.mutate(eq.id);
          } else {
            // Defensive: the "Remove" button only appears when isAdded is true
            // (same exam.questions source) — so this branch should never be
            // reached. If the two ever diverge, it's better to show an error
            // than to close the modal silently (no silent fail).
            setBuilderError(t('composer.examBuilder.errorRemoveQuestion'));
          }
        }}
        onClose={() => setPreviewQuestionId(null)}
      />
    </div>
  );
};

export default ExamBuilderView;
