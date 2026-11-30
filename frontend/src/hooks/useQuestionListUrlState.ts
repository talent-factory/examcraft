import { useCallback, useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import {
  EMPTY_QUESTION_LIST_STATE,
  droppedQuestionListParams,
  parseQuestionListParams,
  serializeQuestionListParams,
  type QuestionListContext,
  type QuestionListState,
} from '../utils/questionListParams';

/**
 * List state of a question list, kept in the URL query (EXAMCRAFT-195).
 * Reload, back navigation and shared links restore the same view.
 *
 * A change to anything but the page resets `offset` to 0. Typing in the search
 * box replaces the history entry, so back does not step through every keystroke.
 */
export function useQuestionListUrlState(context: QuestionListContext) {
  const [searchParams, setSearchParams] = useSearchParams();

  const state = useMemo(
    () => parseQuestionListParams(searchParams, context),
    [searchParams, context],
  );

  // Values the parser ignored: remembered for a notice, then removed from the
  // URL (replace, so back does not return to the broken link).
  const [ignored, setIgnored] = useState<string[]>([]);
  useEffect(() => {
    const dropped = droppedQuestionListParams(searchParams, context);
    if (dropped.length === 0) return;
    setIgnored((prev) => Array.from(new Set([...prev, ...dropped])));
    setSearchParams(
      (current) => serializeQuestionListParams(parseQuestionListParams(current, context), current),
      { replace: true },
    );
  }, [searchParams, context, setSearchParams]);
  const dismissIgnored = useCallback(() => setIgnored([]), []);

  const update = useCallback(
    (patch: Partial<QuestionListState>, options?: { replace?: boolean }) => {
      const keys = Object.keys(patch);
      const onlyPaging = keys.length > 0 && keys.every((k) => k === 'offset');
      const onlySearch = keys.length > 0 && keys.every((k) => k === 'search');
      setSearchParams(
        (current) => {
          const currentState = parseQuestionListParams(current, context);
          const next = {
            ...currentState,
            ...patch,
            ...(onlyPaging ? {} : { offset: patch.offset ?? 0 }),
          };
          return serializeQuestionListParams(next, current);
        },
        { replace: options?.replace ?? onlySearch },
      );
    },
    [context, setSearchParams],
  );

  const reset = useCallback(() => {
    // Page size and the archive view are view modes, not filters: they stay.
    setSearchParams((current) => {
      const { limit, archived_only } = parseQuestionListParams(current, context);
      return serializeQuestionListParams(
        { ...EMPTY_QUESTION_LIST_STATE, limit, archived_only },
        current,
      );
    });
  }, [context, setSearchParams]);

  return { state, update, reset, ignored, dismissIgnored };
}
