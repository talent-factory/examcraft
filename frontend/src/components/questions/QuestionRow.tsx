import React, { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { renderInlineMarkdown } from '../../utils/inlineMarkdown';
import type { Tag } from '../../api/tagsApi';

/**
 * Shared question row (EXAMCRAFT-195): variant B of EXAMCRAFT-179. The question
 * text runs over two lines, the meta line below carries type, difficulty,
 * Bloom, level, topic, competency, document and tags.
 *
 * Used by the review catalog (`context="catalog"`) and the exam composer pool
 * (`context="pool"`). Context-specific parts are props, not forks of the row:
 * status, "#ID vN" and the open-version hint belong to the catalog; the add
 * button and the preview belong to the pool; the usage info shows in both
 * whenever the API delivers it.
 */

export interface QuestionRowData {
  id: number;
  question_text: string;
  question_type: string;
  difficulty: string;
  bloom_level?: number | null;
  ln_level?: number | null;
  topic?: string | null;
  competency?: { code: string; title?: string } | null;
  /** Titles of the source documents. */
  documents?: string[];
  tags?: Tag[];
  /** Number of exams that use the question, over all versions. */
  usage_count?: number | null;
  // Catalog only
  version_number?: number | null;
  /** The shown version differs from the current approved one (open version). */
  has_open_version?: boolean;
  archived?: boolean;
}

interface QuestionRowProps {
  context: 'catalog' | 'pool';
  question: QuestionRowData;
  /** Right-hand side: pool add button or catalog actions. */
  actions?: React.ReactNode;
  /** Pool: question is already part of the exam. */
  dimmed?: boolean;
  /** Pool: double click opens the preview. */
  onPreview?: () => void;
  /** Catalog: highlight rows that wait for a review. */
  highlight?: boolean;
  /** Status chip of the catalog; rendered by the caller (colour mapping lives there). */
  statusChip?: React.ReactNode;
  /** Catalog: selection checkbox in front of the row (EXAMCRAFT-203). */
  leading?: React.ReactNode;
}

const TAG_LIMIT = 4;

const DIFFICULTY_CLS: Record<string, string> = {
  easy: 'bg-green-100 text-green-700',
  medium: 'bg-yellow-100 text-yellow-700',
  hard: 'bg-red-100 text-red-700',
};

const QuestionRow: React.FC<QuestionRowProps> = ({
  context,
  question,
  actions,
  dimmed = false,
  onPreview,
  highlight = false,
  statusChip,
  leading,
}) => {
  const { t } = useTranslation();
  const [tagsExpanded, setTagsExpanded] = useState(false);

  const text = useMemo(
    () => renderInlineMarkdown(question.question_text),
    [question.question_text],
  );
  const tags = useMemo(
    () => [...(question.tags ?? [])].sort((a, b) => a.name.localeCompare(b.name)),
    [question.tags],
  );
  const visibleTags = tagsExpanded ? tags : tags.slice(0, TAG_LIMIT);
  const hiddenCount = tags.length - TAG_LIMIT;

  const typeLabel = t(`questionList.types.${question.question_type}`, question.question_type);
  const difficultyLabel = t(`questionList.difficulty.${question.difficulty}`, question.difficulty);

  const usage =
    question.usage_count === undefined || question.usage_count === null
      ? null
      : question.usage_count === 0
        ? t('questionList.row.neverUsed')
        : t('questionList.row.usedIn', { count: question.usage_count });

  return (
    <div
      onDoubleClick={onPreview}
      title={onPreview ? t('questionList.row.previewHint') : undefined}
      data-testid={`question-row-${question.id}`}
      className={`p-3 rounded-lg border transition-colors ${
        highlight ? 'border-blue-400' : 'border-gray-200 hover:border-gray-300'
      } ${dimmed ? 'bg-gray-50 opacity-60' : 'bg-white'}`}
    >
      <div className="flex items-start gap-3">
        {leading && (
          <div className="shrink-0 -ml-1" onDoubleClick={(e) => e.stopPropagation()}>
            {leading}
          </div>
        )}
        <div className="flex-1 min-w-0">
          {context === 'catalog' && (
            <div className="flex flex-wrap items-center gap-2 mb-1 text-xs text-gray-500">
              <span className="font-mono">
                {question.version_number
                  ? t('questionList.row.idVersion', {
                      id: question.id,
                      version: question.version_number,
                    })
                  : t('questionList.row.id', { id: question.id })}
              </span>
              {statusChip}
              {question.has_open_version && (
                <span
                  className="px-1.5 py-0.5 rounded-full bg-amber-100 text-amber-800"
                  title={t('questionList.row.openVersionHint')}
                >
                  {t('questionList.row.openVersion')}
                </span>
              )}
              {question.archived && (
                <span className="px-1.5 py-0.5 rounded-full bg-gray-200 text-gray-700">
                  {t('questionList.row.archived')}
                </span>
              )}
            </div>
          )}

          <p className="text-[15px] font-medium text-gray-800 line-clamp-2 break-words">{text}</p>

          <div className="flex flex-wrap items-center gap-1.5 mt-2 text-[13px]">
            <span className="px-2 py-0.5 rounded-full bg-gray-100 text-gray-600">{typeLabel}</span>
            <span
              className={`px-2 py-0.5 rounded-full ${
                DIFFICULTY_CLS[question.difficulty] ?? 'bg-gray-100 text-gray-600'
              }`}
            >
              {difficultyLabel}
            </span>
            {question.bloom_level ? (
              <span className="px-2 py-0.5 rounded-full bg-purple-100 text-purple-700">
                {t('questionList.row.bloom', { level: question.bloom_level })}
              </span>
            ) : null}
            {question.ln_level ? (
              <span className="px-2 py-0.5 rounded-full bg-sky-100 text-sky-700">
                {t('questionList.row.ln', { level: question.ln_level })}
              </span>
            ) : null}
            {question.topic ? (
              <span className="px-2 py-0.5 rounded-full border border-gray-200 text-gray-600">
                {question.topic}
              </span>
            ) : null}
            {question.competency ? (
              <span
                className="px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700"
                title={question.competency.title}
              >
                {question.competency.code}
              </span>
            ) : null}
            {question.documents && question.documents.length > 0 ? (
              <span
                className="px-2 py-0.5 rounded-full border border-gray-200 text-gray-600 max-w-[16rem] truncate"
                title={question.documents.join(', ')}
              >
                {question.documents[0]}
                {question.documents.length > 1 ? ` +${question.documents.length - 1}` : ''}
              </span>
            ) : null}
            {visibleTags.map((tag) => (
              <span
                key={tag.id}
                className="px-1.5 py-0.5 rounded-full text-xs bg-violet-50 text-violet-700 border border-violet-200"
              >
                #{tag.name}
              </span>
            ))}
            {hiddenCount > 0 && !tagsExpanded && (
              <button
                type="button"
                onClick={() => setTagsExpanded(true)}
                className="px-1.5 py-0.5 rounded-full text-xs bg-violet-100 text-violet-700 border border-violet-200"
              >
                +{hiddenCount}
              </button>
            )}
            {usage && <span className="text-xs text-gray-500 ml-1">{usage}</span>}
          </div>
        </div>

        {actions && <div className="shrink-0">{actions}</div>}
      </div>
    </div>
  );
};

export default QuestionRow;
