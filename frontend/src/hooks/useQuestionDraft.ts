/**
 * Shared browser-only draft of a question (EXAMCRAFT-231, decision EXAMCRAFT-223).
 *
 * One draft is edited by every editing surface: the manual form / Markdown
 * expert mode in core and, in Full deployments, the AI panel from `premium/`.
 * The server stores nothing until "Als neue Version speichern". The draft
 * remembers the version it was started from (`baseVersionId`) so a save can
 * refuse when the question changed in the meantime.
 */
import { useCallback, useMemo, useState } from 'react';
import { QuestionReview } from '../types/review';

export interface QuestionDraft {
  question_text: string;
  correct_answer: string;
  explanation: string;
  difficulty: string;
  /** Answer options; only set for choice questions. */
  options?: string[];
  bloom_level?: number;
  ln_level?: number;
  estimated_time_minutes?: number;
}

/** Text blocks an AI suggestion may replace (one block per suggestion). */
export type DraftBlock = 'question_text' | 'correct_answer' | 'explanation';

export function draftFromQuestion(question: QuestionReview): QuestionDraft {
  return {
    question_text: question.question_text || '',
    correct_answer: question.correct_answer || '',
    explanation: question.explanation || '',
    difficulty: question.difficulty || 'medium',
    options: question.options ?? undefined,
    // The API sends null; the form clears to undefined. Normalise, or a
    // cleared field would count as a change forever.
    bloom_level: question.bloom_level ?? undefined,
    ln_level: question.ln_level ?? undefined,
    estimated_time_minutes: question.estimated_time_minutes ?? undefined,
  };
}

const EMPTY_DRAFT: QuestionDraft = {
  question_text: '',
  correct_answer: '',
  explanation: '',
  difficulty: 'medium',
};

export interface UseQuestionDraftReturn {
  draft: QuestionDraft;
  /** Content the draft was started from (what the server held then). */
  savedDraft: QuestionDraft;
  /** Version id the draft was started from; `null` for questions without versions. */
  baseVersionId: number | null;
  isDirty: boolean;
  setField: <K extends keyof QuestionDraft>(field: K, value: QuestionDraft[K]) => void;
  /** "Vorschlag behalten": take over the text of exactly one block. */
  keepSuggestion: (block: DraftBlock, text: string) => void;
  /** Throw the draft away and start over from `question` (new base version). */
  resetTo: (question: QuestionReview) => void;
}

function sameValue(a: unknown, b: unknown): boolean {
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((v, i) => v === b[i]);
  }
  return a === b;
}

export function sameDraftContent(a: QuestionDraft, b: QuestionDraft): boolean {
  const keys = new Set([...Object.keys(a), ...Object.keys(b)]) as Set<keyof QuestionDraft>;
  return [...keys].every((k) => sameValue(a[k], b[k]));
}

export function useQuestionDraft(question: QuestionReview | null): UseQuestionDraftReturn {
  const [draft, setDraft] = useState<QuestionDraft>(EMPTY_DRAFT);
  const [saved, setSaved] = useState<QuestionDraft>(EMPTY_DRAFT);
  const [baseVersionId, setBaseVersionId] = useState<number | null>(null);

  const resetTo = useCallback((q: QuestionReview) => {
    const fresh = draftFromQuestion(q);
    setDraft(fresh);
    setSaved(fresh);
    setBaseVersionId(q.version_id ?? null);
  }, []);

  // A different question or version starts a new draft. Done while rendering
  // (not in an effect) so the draft is never empty for one frame after load; a
  // re-render with the same version keeps unsaved edits.
  const key = question ? `${question.id}:${question.version_id ?? ''}` : null;
  const [draftKey, setDraftKey] = useState<string | null>(null);
  if (question && key !== draftKey) {
    setDraftKey(key);
    resetTo(question);
  }

  const setField = useCallback(
    <K extends keyof QuestionDraft>(field: K, value: QuestionDraft[K]) =>
      setDraft((prev) => ({ ...prev, [field]: value })),
    [],
  );

  const keepSuggestion = useCallback(
    (block: DraftBlock, text: string) => setDraft((prev) => ({ ...prev, [block]: text })),
    [],
  );

  const isDirty = useMemo(
    () => !sameDraftContent(draft, saved),
    [draft, saved],
  );

  return { draft, savedDraft: saved, baseVersionId, isDirty, setField, keepSuggestion, resetTo };
}
