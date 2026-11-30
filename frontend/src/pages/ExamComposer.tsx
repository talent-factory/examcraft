import React from 'react';
import { useSearchParams } from 'react-router-dom';
import ExamListView from '../components/composer/ExamListView';
import ExamBuilderView from '../components/composer/ExamBuilderView';
import { useActivityHeartbeat } from '../hooks/useActivityHeartbeat';
import { MANAGED_PARAMS } from '../utils/questionListParams';

/** Query parameter holding the open exam, so a reload or shared link reopens the pool view. */
const EXAM_PARAM = 'exam';

export const ExamComposer: React.FC = () => {
  const [searchParams, setSearchParams] = useSearchParams();
  const examParam = Number(searchParams.get(EXAM_PARAM));
  const selectedExamId = Number.isInteger(examParam) && examParam > 0 ? examParam : null;
  // TF-838: "exam_compose" only counts as active while actually editing an
  // exam — browsing the list (selectedExamId === null) doesn't (TF-824 spec:
  // the route alone can't distinguish the two, only this component state can).
  useActivityHeartbeat(selectedExamId ? 'exam_compose' : null);

  if (selectedExamId) {
    return (
      <ExamBuilderView
        examId={selectedExamId}
        onBack={() =>
          // Leaving the exam also drops its pool filters (EXAMCRAFT-195).
          setSearchParams((current) => {
            const next = new URLSearchParams(current);
            next.delete(EXAM_PARAM);
            MANAGED_PARAMS.forEach((key) => next.delete(key));
            return next;
          })
        }
      />
    );
  }

  return (
    <ExamListView
      onSelectExam={(id) =>
        setSearchParams((current) => {
          const next = new URLSearchParams(current);
          next.set(EXAM_PARAM, String(id));
          return next;
        })
      }
    />
  );
};
