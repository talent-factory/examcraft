import { useEffect, useState } from 'react';
import { tagsApi, type Tag } from '../api/tagsApi';
import { competencyFrameworksApi } from '../api/competencyFrameworksApi';
import type { FilterCompetency } from '../components/questions/QuestionFilterBar';

/**
 * Option lists of the shared filter bar (tags, competencies). Archived tags stay offered while questions still
 * carry them. A failed load
 * is logged and leaves the list empty: the filter then simply is not offered, the list
 * itself stays usable.
 */
export function useQuestionFilterOptions() {
  const [tags, setTags] = useState<Tag[]>([]);
  const [competencies, setCompetencies] = useState<FilterCompetency[]>([]);
  const [error, setError] = useState(false);

  useEffect(() => {
    let cancelled = false;
    tagsApi
      .listTags(true)
      .then(
        (list) => {
          if (!cancelled) setTags(list.filter((tag) => !tag.is_archived || tag.usage_count > 0));
        },
        (err) => {
          console.error('Loading tag filter options failed', err);
          if (!cancelled) setError(true);
        },
      );
    competencyFrameworksApi
      .listFrameworks(false)
      .then(
        (frameworks) => {
          if (cancelled) return;
          setCompetencies(
            frameworks
              .flatMap((fw) => fw.competencies)
              .sort((a, b) => a.code.localeCompare(b.code)),
          );
        },
        (err) => {
          console.error('Loading competency filter options failed', err);
          if (!cancelled) setError(true);
        },
      );
    return () => {
      cancelled = true;
    };
  }, []);

  return { tags, competencies, error };
}
