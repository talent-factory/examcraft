import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { Tag } from '../../api/tagsApi';
import {
  CATALOG_STATUSES,
  DIFFICULTIES,
  QUALITY_TIERS,
  QUESTION_SORTS,
  QUESTION_TYPES,
  activeFilterCount,
  hasNonDefaultView,
  type QuestionListContext,
  type QuestionListState,
} from '../../utils/questionListParams';

/**
 * Shared filter bar (EXAMCRAFT-195) for the review catalog and the exam
 * composer: search, type chips, "more filters", sort, and the active filters
 * as pills with "reset all". The catalog adds the status filter. The bar only
 * edits the list state; fetching and URL sync live with the caller.
 */

export interface FilterCompetency {
  id: number;
  code: string;
  title: string;
}
export interface FilterDocument {
  id: number;
  title: string;
}

interface QuestionFilterBarProps {
  context: QuestionListContext;
  state: QuestionListState;
  onChange: (patch: Partial<QuestionListState>) => void;
  onReset: () => void;
  tags?: Tag[];
  competencies?: FilterCompetency[];
  documents?: FilterDocument[];
  /** Right-aligned slot in the first row (e.g. archive toggle, refresh). */
  extra?: React.ReactNode;
  /** Option lists (tags, competencies) failed to load. */
  optionsError?: boolean;
  /** URL parameters that were ignored as invalid; shown once. */
  ignoredParams?: string[];
  onDismissIgnored?: () => void;
}

const SEARCH_DEBOUNCE_MS = 300;

const SELECT_CLS =
  'text-sm px-2 py-1.5 border border-gray-300 rounded-lg bg-white text-gray-700 ' +
  'focus:ring-2 focus:ring-primary-500 focus:border-transparent';

const QuestionFilterBar: React.FC<QuestionFilterBarProps> = ({
  context,
  state,
  onChange,
  onReset,
  tags = [],
  competencies = [],
  documents = [],
  extra,
  optionsError = false,
  ignoredParams = [],
  onDismissIgnored,
}) => {
  const { t } = useTranslation();

  // The box follows the URL value, but the list only reloads once typing
  // pauses: one request per pause instead of one per keystroke.
  const [searchInput, setSearchInput] = useState(state.search);
  useEffect(() => setSearchInput(state.search), [state.search]);
  // Reset also drops a search that was typed but not yet applied.
  const handleReset = () => {
    setSearchInput('');
    onReset();
  };
  useEffect(() => {
    if (searchInput.trim() === state.search.trim()) return undefined;
    const timer = setTimeout(() => onChange({ search: searchInput }), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [searchInput, state.search, onChange]);

  const advancedActive =
    state.difficulty !== undefined ||
    state.bloom_level !== undefined ||
    state.ln_level !== undefined ||
    state.quality_tier !== undefined ||
    state.competency_id !== undefined ||
    state.tag_ids.length > 0 ||
    state.document_ids.length > 0 ||
    state.unused;
  const [moreOpen, setMoreOpen] = useState(advancedActive);

  const toggleId = (list: number[], id: number) =>
    list.includes(id) ? list.filter((x) => x !== id) : [...list, id];

  const numberOrUndefined = (value: string) => (value === '' ? undefined : Number(value));

  const pills: { key: string; label: string; clear: () => void }[] = [];
  const addPill = (key: string, label: string, clear: () => void) =>
    pills.push({ key, label, clear });

  if (state.search.trim()) {
    addPill('search', `„${state.search.trim()}“`, () => onChange({ search: '' }));
  }
  if (state.status) {
    addPill('status', t(`questionList.status.${state.status}`), () =>
      onChange({ status: undefined }),
    );
  }
  if (state.has_approved_version === true && state.has_open_version === true) {
    addPill('newVersion', t('questionList.filters.newVersion'), () =>
      onChange({ has_approved_version: undefined, has_open_version: undefined }),
    );
  } else {
    if (state.has_approved_version !== undefined) {
      addPill(
        'hasApproved',
        t(state.has_approved_version ? 'questionList.filters.hasApproved' : 'questionList.filters.noApproved'),
        () => onChange({ has_approved_version: undefined }),
      );
    }
    if (state.has_open_version !== undefined) {
      addPill(
        'hasOpen',
        t(state.has_open_version ? 'questionList.filters.hasOpen' : 'questionList.filters.noOpen'),
        () => onChange({ has_open_version: undefined }),
      );
    }
  }
  if (state.question_type) {
    addPill('type', t(`questionList.types.${state.question_type}`), () =>
      onChange({ question_type: undefined }),
    );
  }
  if (state.difficulty) {
    addPill('difficulty', t(`questionList.difficulty.${state.difficulty}`), () =>
      onChange({ difficulty: undefined }),
    );
  }
  if (state.bloom_level) {
    addPill('bloom', t(`questionList.bloom.${state.bloom_level}`), () =>
      onChange({ bloom_level: undefined }),
    );
  }
  if (state.ln_level) {
    addPill('ln', t('questionList.row.ln', { level: state.ln_level }), () =>
      onChange({ ln_level: undefined }),
    );
  }
  if (state.quality_tier) {
    addPill('quality', t('questionList.filters.qualityOption', { tier: state.quality_tier }), () =>
      onChange({ quality_tier: undefined }),
    );
  }
  if (state.competency_id) {
    const c = competencies.find((x) => x.id === state.competency_id);
    addPill('competency', c ? c.code : `#${state.competency_id}`, () =>
      onChange({ competency_id: undefined }),
    );
  }
  state.tag_ids.forEach((id) => {
    const tag = tags.find((x) => x.id === id);
    addPill(`tag-${id}`, `#${tag ? tag.name : id}`, () =>
      onChange({ tag_ids: state.tag_ids.filter((x) => x !== id) }),
    );
  });
  state.document_ids.forEach((id) => {
    const doc = documents.find((x) => x.id === id);
    addPill(`doc-${id}`, doc ? doc.title : `Doc ${id}`, () =>
      onChange({ document_ids: state.document_ids.filter((x) => x !== id) }),
    );
  });
  if (state.unused) {
    addPill('unused', t('questionList.filters.unused'), () => onChange({ unused: false }));
  }

  const moreCount = activeFilterCount({
    ...state,
    search: '',
    question_type: undefined,
    status: undefined,
    has_approved_version: undefined,
    has_open_version: undefined,
  });

  return (
    <div className="space-y-2" data-testid={`question-filter-bar-${context}`}>
      {ignoredParams.length > 0 && (
        <div
          role="status"
          className="flex items-center justify-between gap-2 px-3 py-1.5 text-xs rounded-lg bg-amber-50 text-amber-800"
        >
          <span>{t('questionList.ignoredParams', { params: ignoredParams.join(', ') })}</span>
          {onDismissIgnored && (
            <button
              type="button"
              onClick={onDismissIgnored}
              aria-label={t('questionList.dismiss')}
              className="font-medium hover:underline"
            >
              ×
            </button>
          )}
        </div>
      )}
      {optionsError && (
        <div role="alert" className="px-3 py-1.5 text-xs rounded-lg bg-amber-50 text-amber-800">
          {t('questionList.optionsError')}
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <input
          type="search"
          value={searchInput}
          onChange={(e) => setSearchInput(e.target.value)}
          placeholder={t('questionList.search.placeholder')}
          aria-label={t('questionList.search.label')}
          maxLength={500}
          className="flex-1 min-w-[12rem] px-3 py-2 border border-gray-300 rounded-lg text-sm focus:ring-2 focus:ring-primary-500 focus:border-transparent"
        />
        {context === 'catalog' && (
          <select
            value={state.status ?? ''}
            onChange={(e) =>
              onChange({
                status: (e.target.value || undefined) as QuestionListState['status'],
              })
            }
            aria-label={t('questionList.filters.status')}
            className={SELECT_CLS}
          >
            <option value="">{t('questionList.filters.statusAll')}</option>
            {CATALOG_STATUSES.map((s) => (
              <option key={s} value={s}>
                {t(`questionList.status.${s}`)}
              </option>
            ))}
          </select>
        )}
        <select
          value={state.sort}
          onChange={(e) => onChange({ sort: e.target.value as QuestionListState['sort'] })}
          aria-label={t('questionList.sort.label')}
          className={SELECT_CLS}
        >
          {QUESTION_SORTS.map((s) => (
            <option key={s} value={s}>
              {t(`questionList.sort.${s}`)}
            </option>
          ))}
        </select>
        {extra}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        {QUESTION_TYPES.map((type) => {
          const active = state.question_type === type;
          return (
            <button
              key={type}
              type="button"
              aria-pressed={active}
              onClick={() => onChange({ question_type: active ? undefined : type })}
              className={`text-xs px-2.5 py-1 rounded-full border transition-colors ${
                active
                  ? 'bg-indigo-600 text-white border-indigo-600'
                  : 'bg-white text-gray-600 border-gray-300 hover:bg-gray-50'
              }`}
            >
              {t(`questionList.types.${type}`)}
            </button>
          );
        })}
        <button
          type="button"
          aria-expanded={moreOpen}
          onClick={() => setMoreOpen((o) => !o)}
          className={`text-xs px-2.5 py-1 rounded-full border transition-colors ${
            moreCount > 0
              ? 'bg-indigo-50 text-indigo-700 border-indigo-200'
              : 'bg-white text-gray-600 border-gray-300 hover:bg-gray-50'
          }`}
        >
          {t('questionList.filters.more')}
          {moreCount > 0 ? ` (${moreCount})` : ''}
        </button>
      </div>

      {moreOpen && (
        <div className="p-3 border border-gray-200 rounded-lg bg-gray-50 space-y-3">
          <div className="flex flex-wrap gap-2">
            <select
              value={state.difficulty ?? ''}
              onChange={(e) => onChange({ difficulty: e.target.value || undefined })}
              aria-label={t('questionList.filters.difficulty')}
              className={SELECT_CLS}
            >
              <option value="">{t('questionList.filters.difficultyAll')}</option>
              {DIFFICULTIES.map((d) => (
                <option key={d} value={d}>
                  {t(`questionList.difficulty.${d}`)}
                </option>
              ))}
            </select>
            <select
              value={state.bloom_level ?? ''}
              onChange={(e) => onChange({ bloom_level: numberOrUndefined(e.target.value) })}
              aria-label={t('questionList.filters.bloom')}
              className={SELECT_CLS}
            >
              <option value="">{t('questionList.filters.bloomAll')}</option>
              {[1, 2, 3, 4, 5, 6].map((b) => (
                <option key={b} value={b}>
                  {t(`questionList.bloom.${b}`)}
                </option>
              ))}
            </select>
            <select
              value={state.ln_level ?? ''}
              onChange={(e) => onChange({ ln_level: numberOrUndefined(e.target.value) })}
              aria-label={t('questionList.filters.ln')}
              className={SELECT_CLS}
            >
              <option value="">{t('questionList.filters.lnAll')}</option>
              {[1, 2, 3, 4].map((n) => (
                <option key={n} value={n}>
                  {t('questionList.row.ln', { level: n })}
                </option>
              ))}
            </select>
            <select
              value={state.quality_tier ?? ''}
              onChange={(e) => onChange({ quality_tier: e.target.value || undefined })}
              aria-label={t('questionList.filters.quality')}
              className={SELECT_CLS}
            >
              <option value="">{t('questionList.filters.qualityAll')}</option>
              {QUALITY_TIERS.map((tier) => (
                <option key={tier} value={tier}>
                  {t('questionList.filters.qualityOption', { tier })}
                </option>
              ))}
            </select>
            <select
              value={state.competency_id ?? ''}
              onChange={(e) => onChange({ competency_id: numberOrUndefined(e.target.value) })}
              aria-label={t('questionList.filters.competency')}
              disabled={competencies.length === 0}
              className={SELECT_CLS}
            >
              <option value="">{t('questionList.filters.competencyAll')}</option>
              {competencies.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.code} — {c.title}
                </option>
              ))}
            </select>
            <label className="flex items-center gap-1.5 text-sm text-gray-600 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={state.unused}
                onChange={(e) => onChange({ unused: e.target.checked })}
                className="rounded border-gray-300 text-indigo-600 focus:ring-indigo-500"
              />
              {t('questionList.filters.unused')}
            </label>
          </div>

          {tags.length > 0 && (
            <fieldset>
              <legend className="text-xs font-medium text-gray-500 mb-1">
                {t('questionList.filters.tags')}
              </legend>
              <div className="flex flex-wrap gap-1.5 max-h-28 overflow-y-auto">
                {tags.map((tag) => {
                  const active = state.tag_ids.includes(tag.id);
                  return (
                    <button
                      key={tag.id}
                      type="button"
                      aria-pressed={active}
                      onClick={() => onChange({ tag_ids: toggleId(state.tag_ids, tag.id) })}
                      className={`text-xs px-2 py-0.5 rounded-full border ${
                        active
                          ? 'bg-violet-100 text-violet-700 border-violet-400'
                          : 'bg-white text-gray-600 border-gray-200 hover:bg-gray-100'
                      }`}
                    >
                      #{tag.name}
                    </button>
                  );
                })}
              </div>
            </fieldset>
          )}

          {documents.length > 0 && (
            <fieldset>
              <legend className="text-xs font-medium text-gray-500 mb-1">
                {t('questionList.filters.documents')}
              </legend>
              <div className="max-h-28 overflow-y-auto space-y-0.5">
                {documents.map((doc) => (
                  <label
                    key={doc.id}
                    className="flex items-center gap-2 text-sm text-gray-700 cursor-pointer"
                  >
                    <input
                      type="checkbox"
                      checked={state.document_ids.includes(doc.id)}
                      onChange={() =>
                        onChange({ document_ids: toggleId(state.document_ids, doc.id) })
                      }
                      className="rounded"
                    />
                    <span className="truncate">{doc.title}</span>
                  </label>
                ))}
              </div>
            </fieldset>
          )}
        </div>
      )}

      {(pills.length > 0 || hasNonDefaultView(state)) && (
        <div className="flex flex-wrap items-center gap-1.5">
          {pills.map((pill) => (
            <span
              key={pill.key}
              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs border bg-indigo-50 text-indigo-700 border-indigo-200"
            >
              {pill.label}
              <button
                type="button"
                onClick={pill.clear}
                aria-label={t('questionList.filters.removeFilter', { filter: pill.label })}
                className="font-bold leading-none hover:text-indigo-900"
              >
                ×
              </button>
            </span>
          ))}
          <button
            type="button"
            onClick={handleReset}
            className="text-xs text-indigo-600 hover:text-indigo-800 font-medium ml-auto"
          >
            {t('questionList.filters.resetAll')}
          </button>
        </div>
      )}
    </div>
  );
};

export default QuestionFilterBar;
