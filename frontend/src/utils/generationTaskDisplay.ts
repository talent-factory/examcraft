/**
 * TF-736: display helpers shared by the generation panel (GenerationTasksBar)
 * and the "running generations" list in Premium's RAGExamCreator, so both
 * decide under-fill and render progress the same way.
 */

import type { TFunction } from 'i18next';
import { isAppErrorCode } from '../errors/AppError';
import type { GenerationTaskState } from '../types';

export interface ContextLimit {
  requested: number | null;
  generated: number | null;
}

/**
 * Requested and generated question counts of a SUCCESS that produced fewer
 * questions than asked for, because the document material ran out. `null` for
 * every other task. Decided by the `context_limited` boolean, never by the
 * presence of a notice text. The live result's quality_metrics win; the
 * job-row values from the result endpoint cover an expired Celery result.
 * Relies on `result` and `contextLimited`/`generatedQuestionCount` always
 * being refreshed together (true today — see GenerationTasksContext's recovery
 * effect) — do not update one without the other.
 */
export const contextLimitOf = (task: GenerationTaskState): ContextLimit | null => {
  if (task.status !== 'SUCCESS') return null;
  const metrics = task.result?.quality_metrics;
  if (metrics?.context_limited === true) {
    return {
      requested: metrics.requested_question_count ?? task.questionCount,
      generated: metrics.generated_question_count ?? null,
    };
  }
  if (task.contextLimited === true) {
    return { requested: task.questionCount, generated: task.generatedQuestionCount ?? null };
  }
  return null;
};

const numberParam = (params: Record<string, unknown> | null | undefined, key: string) =>
  typeof params?.[key] === 'number' ? (params[key] as number) : null;

/**
 * The progress line of a running task in the user's language, built from the
 * backend's progress code and parameters. Falls back to the plain `message`
 * when there is no code, for an unknown code (e.g. a newer backend) and for
 * `question_generated` without numeric `current`/`total`; returns `null` when
 * there is nothing to show.
 *
 * Literal `t()` calls per code, not a key built from the code: the i18n key
 * gate only sees literal keys.
 */
export const progressMessageOf = (task: GenerationTaskState, t: TFunction): string | null => {
  switch (task.messageCode) {
    case 'generation_started':
      return t('components.generationTasks.progress.generationStarted');
    case 'context_loaded':
      return t('components.generationTasks.progress.contextLoaded');
    case 'question_generated': {
      const current = numberParam(task.messageParams, 'current');
      const total = numberParam(task.messageParams, 'total');
      if (current === null || total === null) break;
      return t('components.generationTasks.progress.questionGenerated', { current, total });
    }
    case 'task_queued':
      return t('components.generationTasks.progress.queued');
    case 'task_started':
      return t('contexts.generationTasks.started');
    case 'task_retrying':
      return t('contexts.generationTasks.retrying');
  }
  return task.message || null;
};

const JOB_STATE_UNKNOWN_CODES = new Set([
  'rag_task_pending_timeout',
  'rag_task_status_unavailable',
  'rag_task_stream_error',
]);

/**
 * EXAMCRAFT-356: whether a FAILURE frame only says that the job's state could not
 * be read. The job itself may still be waiting or running, so it must not be shown
 * as failed: the backend would reject a retry. `rag_task_pending_timeout` is no
 * longer sent for generation jobs, but a backend from before EXAMCRAFT-356 does.
 */
export const isJobStateUnknown = (code: string | null | undefined): boolean =>
  JOB_STATE_UNKNOWN_CODES.has(code ?? '');

/**
 * TF-967: the error line of a failed task in the user's language. Same order
 * as `translateError`, with one step in between, because a pre-TF-967 backend
 * sends only the German `error` text, and a code this build does not know
 * still arrives with that text:
 *
 *   1. `errors.<code>`, if the code is registered and the key resolves;
 *   2. `task.message` (usually the backend's `error` text);
 *   3. the caller's `fallbackKey`.
 *
 * Rendered at display time from `errorCode`, never stored as a string, so a
 * language switch also reaches an error that is already on screen.
 */
export const errorMessageOf = (
  task: GenerationTaskState,
  t: TFunction,
  fallbackKey: string
): string => {
  const code = task.errorCode;
  if (isAppErrorCode(code)) {
    const key = `errors.${code}`;
    const translated = t(key, task.errorParams ?? undefined);
    if (translated !== key) return translated;
    console.warn('[i18n] Task error without translation key:', key, '- raw:', task.message);
  } else if (code != null) {
    // A code from a newer backend: the raw text below is still the better
    // sentence than the generic fallback.
    console.warn('[i18n] Unregistered task error code:', code, '- raw:', task.message);
  }
  return task.message || t(fallbackKey);
};
