/**
 * Release notes manifest for the in-app "What's new" dialog (TF-802).
 *
 * This is intentionally separate from `core/CHANGELOG.md`: the CHANGELOG is
 * the technical, developer-facing record (TF-/PR-referenced, German for
 * current releases) meant for `.github/workflows/release.yml` — and even
 * there only as a *fallback* source when no curated
 * `docs/release-notes-v<VERSION>.md` exists for that version; it does not
 * feed or generate this manifest. This manifest instead holds the
 * language-agnostic *structure* of a curated, end-user-facing subset —
 * translated strings live in the `releaseNotes` namespace of each locale's
 * `translation.json` (see `src/locales/{de,en,fr,it}/translation.json`),
 * keyed by each item's `id`. `src/data/__tests__/releaseNotes.test.ts`
 * checks that every `id`/`kind` used here actually has a translation, and
 * that every `screenshot` resolves to a real file.
 *
 * Screenshots are optional and origin-agnostic: `screenshot` is just a
 * filename (or, since TF-810, a per-language map of filenames — see
 * `resolveScreenshotSrc`) resolved under `/release-notes/<version>/`. It
 * makes no difference whether a file was placed there manually or produced
 * by an automated capture step in the future — the renderer only checks
 * whether the field is set.
 */

import { SupportedLanguage } from '../types/auth';

export type ReleaseNoteGroupKind = 'new' | 'improvements' | 'fixes' | 'security';

/** Emoji per group kind — matches this repo's own commit-prefix convention (see CLAUDE.md). */
export const RELEASE_NOTE_GROUP_EMOJI: Record<ReleaseNoteGroupKind, string> = {
  new: '✨',
  security: '🔐',
  improvements: '🧹',
  fixes: '🐛',
};

export interface ReleaseNoteItem {
  /** Stable id, translated at `releaseNotes.entries.<id>` in each locale. */
  readonly id: string;
  /**
   * Optional screenshot, resolved via `resolveScreenshotSrc` (TF-810) as
   * `/release-notes/<version>/<filename>`. Omit entirely when the entry has
   * no screenshot — no placeholder is rendered in that case.
   *
   * - `string`: a single filename shown for every language (unchanged
   *   pre-TF-810 behaviour — use this until per-language crops exist).
   * - Partial map keyed by `SupportedLanguage`: a different filename per UI
   *   language, e.g. `{ de: 'foo-de.png', en: 'foo-en.png' }`. A language
   *   missing from the map falls back to `de`, then to whichever entry is
   *   present — see `resolveScreenshotSrc`.
   */
  readonly screenshot?: string | Partial<Record<SupportedLanguage, string>>;
}

export interface ReleaseNoteGroup {
  readonly kind: ReleaseNoteGroupKind;
  readonly items: readonly ReleaseNoteItem[];
}

export interface ReleaseNoteEntry {
  /** e.g. "1.11.0" — without the leading "v" (added at render time). */
  readonly version: string;
  /** ISO date (YYYY-MM-DD); formatted per-locale at render time. */
  readonly date: string;
  readonly groups: readonly ReleaseNoteGroup[];
}

/**
 * Resolves a `ReleaseNoteItem.screenshot` to the filename to render for
 * `lang` (TF-810). A plain string is returned unchanged for every language.
 * A per-language map prefers `lang`, then falls back to `de` (the project's
 * primary language — see `CLAUDE.md`, "Language"), then to whichever
 * entry the map actually has — so a language missing a dedicated crop never
 * renders a broken/empty image instead of *some* screenshot. Returns
 * `undefined` only when `screenshot` itself is `undefined` or an empty map.
 */
export const resolveScreenshotSrc = (
  screenshot: ReleaseNoteItem['screenshot'],
  lang: string
): string | undefined => {
  if (screenshot === undefined) return undefined;
  if (typeof screenshot === 'string') return screenshot;
  return (
    screenshot[lang as SupportedLanguage] ?? screenshot.de ?? Object.values(screenshot)[0]
  );
};

/**
 * Newest first — `ReleaseNotesDialog` trusts index 0 for the "current
 * version" badge and the "new" pill (checked by
 * `src/data/__tests__/releaseNotes.test.ts`). Add a new entry here (plus
 * translated strings in every locale) as part of the release checklist —
 * see `docs/developer/contributing.adoc`, "Release Process" — matching the
 * `date` to what actually ends up in `core/CHANGELOG.md`, not the date the
 * entry happens to be written.
 */
export const RELEASE_NOTES: readonly ReleaseNoteEntry[] = [
  {
    version: '1.25.4',
    date: '2026-12-30',
    groups: [
      {
        kind: 'improvements',
        items: [
          { id: 'v1_25_4_chat_unavailable' },
          { id: 'v1_25_4_mcp_sign_in' },
        ],
      },
      {
        kind: 'fixes',
        items: [{ id: 'v1_25_4_large_uploads' }],
      },
    ],
  },
  {
    version: '1.25.3',
    date: '2026-12-30',
    groups: [
      {
        kind: 'new',
        items: [{ id: 'v1_25_3_mcp_consent' }],
      },
      {
        kind: 'fixes',
        items: [{ id: 'v1_25_3_uploads' }],
      },
    ],
  },
  {
    version: '1.25.2',
    date: '2026-12-30',
    groups: [
      {
        kind: 'fixes',
        items: [{ id: 'v1_25_2_stability' }],
      },
    ],
  },
  {
    version: '1.25.1',
    date: '2026-12-30',
    groups: [
      {
        kind: 'fixes',
        items: [
          { id: 'v1_25_1_admin_panel' },
          { id: 'v1_25_1_org_units' },
        ],
      },
      {
        kind: 'security',
        items: [
          { id: 'v1_25_1_org_unit_members' },
          { id: 'v1_25_1_data_export' },
        ],
      },
    ],
  },
  {
    version: '1.25.0',
    date: '2026-12-30',
    groups: [
      {
        kind: 'new',
        items: [
          { id: 'v1_25_0_retention' },
          { id: 'v1_25_0_students' },
          { id: 'v1_25_0_portfolio_templates' },
          { id: 'v1_25_0_github_token' },
        ],
      },
      {
        kind: 'improvements',
        items: [
          { id: 'v1_25_0_portfolio_grading' },
          { id: 'v1_25_0_prompts' },
        ],
      },
      {
        kind: 'fixes',
        items: [
          { id: 'v1_25_0_portfolio_long_context' },
          { id: 'v1_25_0_generation' },
          { id: 'v1_25_0_profile_picture' },
          { id: 'v1_25_0_browser_translation' },
        ],
      },
      {
        kind: 'security',
        items: [
          { id: 'v1_25_0_assistant_sessions' },
          { id: 'v1_25_0_prompt_visibility' },
        ],
      },
    ],
  },
  {
    version: '1.24.0',
    date: '2026-12-26',
    groups: [
      {
        kind: 'improvements',
        items: [
          { id: 'v1_24_0_access_denied' },
          { id: 'v1_24_0_user_admin' },
        ],
      },
      {
        kind: 'fixes',
        items: [
          { id: 'v1_24_0_local_time' },
          { id: 'v1_24_0_export_text' },
          { id: 'v1_24_0_generation_queue' },
          { id: 'v1_24_0_error_page' },
          { id: 'v1_24_0_import_message' },
        ],
      },
    ],
  },
  {
    version: '1.23.0',
    date: '2026-12-23',
    groups: [
      {
        kind: 'security',
        items: [{ id: 'v1_23_0_no_passwords' }],
      },
    ],
  },
  {
    version: '1.22.0',
    date: '2026-12-15',
    groups: [
      {
        kind: 'new',
        items: [
          { id: 'v1_22_0_multiple_choice' },
          { id: 'v1_22_0_import_dnd' },
        ],
      },
      {
        kind: 'improvements',
        items: [{ id: 'v1_22_0_team_visibility' }],
      },
      {
        kind: 'fixes',
        items: [
          { id: 'v1_22_0_ai_grading' },
          { id: 'v1_22_0_markdown_text' },
          { id: 'v1_22_0_student_answers' },
        ],
      },
    ],
  },
  {
    version: '1.21.0',
    date: '2026-12-14',
    groups: [
      {
        kind: 'new',
        items: [
          { id: 'v1_21_0_git_import' },
          { id: 'v1_21_0_code_files' },
          { id: 'v1_21_0_similar_search' },
          { id: 'v1_21_0_hk_coverage' },
        ],
      },
      {
        kind: 'improvements',
        items: [
          { id: 'v1_21_0_portfolio_owner' },
          { id: 'v1_21_0_bulk_approval' },
          { id: 'v1_21_0_data_export' },
        ],
      },
      {
        kind: 'fixes',
        items: [{ id: 'v1_21_0_portfolio_robust' }],
      },
      {
        kind: 'security',
        items: [{ id: 'v1_21_0_privacy' }],
      },
    ],
  },
  {
    version: '1.20.0',
    date: '2026-12-06',
    groups: [
      {
        kind: 'security',
        items: [{ id: 'v1_20_0_monitoring' }],
      },
    ],
  },
  {
    version: '1.19.0',
    date: '2026-12-02',
    groups: [
      {
        kind: 'improvements',
        items: [{ id: 'v1_19_0_properties' }],
      },
      {
        kind: 'fixes',
        items: [{ id: 'v1_19_0_points_check' }],
      },
    ],
  },
  {
    version: '1.18.0',
    date: '2026-11-30',
    groups: [
      {
        kind: 'new',
        items: [
          { id: 'v1_18_0_ai_assist' },
          { id: 'v1_18_0_versions' },
          { id: 'v1_18_0_task_view' },
        ],
      },
      {
        kind: 'improvements',
        items: [{ id: 'v1_18_0_review_ui' }, { id: 'v1_18_0_data_export' }],
      },
      {
        kind: 'fixes',
        items: [{ id: 'v1_18_0_exam_export' }],
      },
    ],
  },
  {
    version: '1.17.0',
    date: '2026-11-22',
    groups: [
      {
        kind: 'new',
        items: [{ id: 'v1_17_0_profile_picture' }, { id: 'v1_17_0_grade_export' }],
      },
      {
        kind: 'improvements',
        items: [{ id: 'v1_17_0_approved_locked' }],
      },
      {
        kind: 'fixes',
        items: [{ id: 'v1_17_0_proposed_label' }],
      },
    ],
  },
  {
    version: '1.16.0',
    date: '2026-11-18',
    groups: [
      {
        kind: 'new',
        items: [{ id: 'v1_16_0_central_login' }, { id: 'v1_16_0_switch_account' }],
      },
      {
        kind: 'fixes',
        items: [{ id: 'v1_16_0_login_errors' }],
      },
    ],
  },
  {
    version: '1.15.1',
    date: '2026-10-30',
    groups: [{ kind: 'improvements', items: [{ id: 'v1_15_1_ilias_titles' }] }],
  },
  {
    version: '1.15.0',
    date: '2026-10-23',
    groups: [
      {
        kind: 'new',
        items: [{ id: 'v1_15_0_plan_limits' }, { id: 'v1_15_0_ui_language' }],
      },
      {
        kind: 'security',
        items: [{ id: 'v1_15_0_less_personal_data' }],
      },
      {
        kind: 'fixes',
        items: [
          { id: 'v1_15_0_readable_solutions' },
          { id: 'v1_15_0_library_paging' },
          { id: 'v1_15_0_generation_start_time' },
        ],
      },
    ],
  },
  {
    version: '1.14.0',
    date: '2026-10-01',
    groups: [
      {
        kind: 'new',
        items: [
          { id: 'v1_14_0_portfolio_assessment' },
          { id: 'v1_14_0_password_reset' },
          { id: 'v1_14_0_ai_labelling' },
        ],
      },
      {
        kind: 'improvements',
        items: [{ id: 'v1_14_0_low_material_hint' }],
      },
      {
        kind: 'fixes',
        items: [{ id: 'v1_14_0_no_duplicate_questions' }],
      },
    ],
  },
  {
    version: '1.13.1',
    date: '2026-09-29',
    groups: [{ kind: 'fixes', items: [{ id: 'v1_13_1_generic_templates' }] }],
  },
  {
    version: '1.12.0',
    date: '2026-09-22',
    groups: [
      {
        kind: 'new',
        items: [{ id: 'v1_12_0_ilias_export' }, { id: 'v1_12_0_sidebar_collapsible' }],
      },
      {
        kind: 'improvements',
        items: [{ id: 'v1_12_0_underfilled_visible' }],
      },
    ],
  },
  {
    version: '1.11.0',
    date: '2026-09-09',
    groups: [
      {
        kind: 'new',
        // Map form (TF-810): only `de` populated for now — falls back to it
        // for en/fr/it via resolveScreenshotSrc until real localized crops
        // exist. Template for adding e.g. `en: 'admin-kebab-menu-en.png'`
        // once one is captured.
        items: [{ id: 'v1_11_0_admin_kebab_menu', screenshot: { de: 'admin-kebab-menu.png' } }],
      },
      {
        kind: 'security',
        items: [{ id: 'v1_11_0_error_messages' }],
      },
      {
        kind: 'fixes',
        items: [{ id: 'v1_11_0_stability' }],
      },
    ],
  },
  {
    version: '1.8.4',
    date: '2026-06-01',
    groups: [
      {
        kind: 'improvements',
        items: [{ id: 'v1_8_4_result_import' }],
      },
      {
        kind: 'fixes',
        items: [{ id: 'v1_8_4_reasoning_formatting' }],
      },
    ],
  },
];
