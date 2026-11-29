import { renderHook, act } from '@testing-library/react';
import { useQuestionDraft } from '../useQuestionDraft';
import { QuestionReview } from '../../types/review';

const q = (over: Partial<QuestionReview> = {}) =>
  ({
    id: 1,
    question_text: 'A',
    correct_answer: 'B',
    explanation: 'C',
    difficulty: 'medium',
    version_id: 5,
    ...over,
  }) as unknown as QuestionReview;

it('starts clean and takes the base version from the question', () => {
  const { result } = renderHook(() => useQuestionDraft(q()));
  expect(result.current.isDirty).toBe(false);
  expect(result.current.baseVersionId).toBe(5);
  expect(result.current.savedDraft.question_text).toBe('A');
});

it('uses null as base version for questions without versions', () => {
  const { result } = renderHook(() => useQuestionDraft(q({ version_id: undefined })));
  expect(result.current.baseVersionId).toBeNull();
});

it('keepSuggestion replaces exactly one block and marks the draft dirty', () => {
  const { result } = renderHook(() => useQuestionDraft(q()));
  act(() => result.current.keepSuggestion('explanation', 'neu'));
  expect(result.current.draft).toMatchObject({ question_text: 'A', correct_answer: 'B', explanation: 'neu' });
  expect(result.current.isDirty).toBe(true);
});

it('keeps unsaved edits on a re-render with the same version', () => {
  const { result, rerender } = renderHook(({ question }) => useQuestionDraft(question), {
    initialProps: { question: q() },
  });
  act(() => result.current.setField('question_text', 'Entwurf'));
  rerender({ question: q() });
  expect(result.current.draft.question_text).toBe('Entwurf');
});

it('starts a new draft when the version changes', () => {
  const { result, rerender } = renderHook(({ question }) => useQuestionDraft(question), {
    initialProps: { question: q() },
  });
  act(() => result.current.setField('question_text', 'Entwurf'));
  rerender({ question: q({ version_id: 6, question_text: 'Server' }) });
  expect(result.current.draft.question_text).toBe('Server');
  expect(result.current.baseVersionId).toBe(6);
  expect(result.current.isDirty).toBe(false);
});

it('treats a cleared optional number field as unchanged when the API sent null', () => {
  const { result } = renderHook(() =>
    useQuestionDraft(q({ bloom_level: null, estimated_time_minutes: null } as unknown as Partial<QuestionReview>)),
  );
  act(() => result.current.setField('bloom_level', 3));
  expect(result.current.isDirty).toBe(true);
  act(() => result.current.setField('bloom_level', undefined));
  expect(result.current.isDirty).toBe(false);
});

it('treats equal option lists as unchanged and a changed list as dirty', () => {
  const { result } = renderHook(() => useQuestionDraft(q({ options: ['a', 'b'] })));
  expect(result.current.draft.options).toEqual(['a', 'b']);
  act(() => result.current.setField('options', ['a', 'b']));
  expect(result.current.isDirty).toBe(false);
  act(() => result.current.setField('options', ['a', 'b', 'c']));
  expect(result.current.isDirty).toBe(true);
});
