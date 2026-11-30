import React, { useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { Pagination } from '@mui/material';
import { ALLOWED_LIMITS, pageOf } from '../../utils/questionListParams';

interface QuestionListPaginationProps {
  total: number;
  limit: number;
  offset: number;
  disabled?: boolean;
  /** `total` belongs to the current filters (false while a new request is pending). */
  totalCurrent?: boolean;
  onChange: (patch: { limit?: number; offset?: number }, options?: { replace?: boolean }) => void;
}

/** Page size (25/50/100) and page of a question list; page = offset / limit. */
const QuestionListPagination: React.FC<QuestionListPaginationProps> = ({
  total,
  limit,
  offset,
  disabled = false,
  totalCurrent = true,
  onChange,
}) => {
  const { t } = useTranslation();
  const pages = Math.max(1, Math.ceil(total / limit));
  const page = Math.min(pageOf({ limit, offset }), pages);

  // A stale link or a deleted last row can leave the offset behind the last
  // page: step back instead of showing an empty list with a hidden pager.
  useEffect(() => {
    // Only against a total of the current filters, and without a history entry,
    // so back does not return to the invalid offset.
    if (totalCurrent && total > 0 && offset >= total) {
      onChange({ offset: (pages - 1) * limit }, { replace: true });
    }
  }, [total, totalCurrent, offset, limit, pages, onChange]);

  return (
    <div className="flex flex-wrap items-center justify-between gap-2 mt-3">
      <span className="text-xs text-gray-500">
        {t('questionList.pagination.total', { count: total })}
      </span>
      <div className="flex items-center gap-3">
        <label className="flex items-center gap-1.5 text-xs text-gray-500">
          {t('questionList.pagination.pageSize')}
          <select
            value={limit}
            onChange={(e) => onChange({ limit: Number(e.target.value), offset: 0 })}
            disabled={disabled}
            aria-label={t('questionList.pagination.pageSize')}
            className="text-xs px-1.5 py-1 border border-gray-300 rounded-lg bg-white"
          >
            {ALLOWED_LIMITS.map((l) => (
              <option key={l} value={l}>
                {l}
              </option>
            ))}
          </select>
        </label>
        {pages > 1 && (
          <Pagination
            size="small"
            count={pages}
            page={page}
            disabled={disabled}
            onChange={(_e, value) => onChange({ offset: (value - 1) * limit })}
            color="primary"
          />
        )}
      </div>
    </div>
  );
};

export default QuestionListPagination;
