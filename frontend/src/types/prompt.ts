/**
 * TypeScript Types for Prompt Management
 *
 * Defines interfaces for Prompt Library, Template Selection,
 * and Prompt Configuration in Question Generation.
 */

/**
 * Prompt Categories
 */
export enum PromptCategory {
  SYSTEM_PROMPT = 'system_prompt',
  USER_PROMPT = 'user_prompt',
  FEW_SHOT_EXAMPLE = 'few_shot_example',
  TEMPLATE = 'template'
}

/**
 * Question Types for Prompt Selection
 */
export enum QuestionType {
  SINGLE_CHOICE = 'single_choice',
  MULTIPLE_CHOICE = 'multiple_choice',
  OPEN_ENDED = 'open_ended',
  TRUE_FALSE = 'true_false'
}

/**
 * Managed prompt tag (TF-397).
 * Prompt tags are now managed `Tag` rows (kind='prompt'), serialized as {id, name}.
 */
export interface PromptTag {
  id: number;
  name: string;
}

/**
 * Prompt visibility tier (TF-410, TEAM added in TF-641). Mirrors the backend
 * ``PromptVisibility``. Reading widens downward; editing stays narrow (see
 * ``can_edit`` on Prompt).
 */
export enum PromptVisibility {
  PRIVATE = 'private',
  TEAM = 'team',
  INSTITUTION = 'institution',
  SYSTEM = 'system'
}

/**
 * EXAMCRAFT-390: version that more people may read than the saved or activated
 * one. The caller may not be allowed to read it, so it has no name or content.
 */
export interface WiderPromptVersion {
  id: string;
  version: number;
  visibility: PromptVisibility;
}

/**
 * Main Prompt Interface
 * Matches backend Prompt model
 */
export interface Prompt {
  id: string;
  name: string;
  content: string;
  description?: string;
  category: PromptCategory;
  tags: PromptTag[];
  use_case: string;
  version: number;
  is_active: boolean;
  parent_id?: string;
  author_id?: string;
  created_at: string;
  updated_at: string;
  last_used_at?: string;
  usage_count: number;
  tokens_estimated?: number;
  qdrant_point_id?: string;
  // TF-410 visibility tiers
  visibility?: PromptVisibility;
  is_institution_default?: boolean;
  owner_id?: number | null;
  /** TF-641: target Org-Unit when visibility === TEAM; null/undefined otherwise. */
  org_unit_id?: number | null;
  /** Computed for the requesting user: may they edit this prompt? */
  can_edit?: boolean;
  /** EXAMCRAFT-387: state of the prompt when it was loaded; sent back on save. */
  revision?: string;
  /** EXAMCRAFT-390: only in the response to saving or activating. */
  still_wider_versions?: WiderPromptVersion[];
  /** EXAMCRAFT-390: only in the response to activating. */
  restricted_version_ids?: string[];
}

/**
 * Prompt Template Interface
 * For templates with variables
 */
export interface PromptTemplate {
  id: string;
  name: string;
  template: string;
  description?: string;
  category: PromptCategory;
  variables: string[];
  default_values?: Record<string, any>;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

/**
 * Template Variable Definition
 * Describes a single variable in a prompt template
 */
export interface TemplateVariable {
  name: string;
  type: 'string' | 'number' | 'boolean' | 'select';
  required: boolean;
  default?: any;
  options?: string[];
  description?: string;
  placeholder?: string;
}

/**
 * Prompt Selection State
 * Tracks selected prompts for each question type
 */
export interface PromptSelection {
  single_choice: string | null;  // Prompt ID
  multiple_choice: string | null;
  open_ended: string | null;
  true_false: string | null;
}

/**
 * Prompt Configuration
 * Combines prompt ID with template variables
 */
export interface PromptConfig {
  prompt_id: string;
  variables?: Record<string, any>;
}

/**
 * Prompt Configuration per Question Type
 * Used in RAG Exam Request
 */
export interface PromptConfigMap {
  single_choice?: PromptConfig;
  multiple_choice?: PromptConfig;
  open_ended?: PromptConfig;
  true_false?: PromptConfig;
}

/**
 * Prompt Preview Props
 * Props for PromptPreview component
 */
export interface PromptPreviewProps {
  promptId: string | null;
  showMetadata?: boolean;
  showUsageStats?: boolean;
  compact?: boolean;
}

/**
 * Prompt Template Selector Props
 * Props for PromptTemplateSelector component
 */
export interface PromptTemplateSelectorProps {
  questionType: QuestionType;
  selectedPromptId: string | null;
  onPromptSelect: (promptId: string | null) => void;
  onVariablesChange?: (variables: Record<string, any>) => void;
  autoFilledVariables?: Record<string, any>;
  disabled?: boolean;
  showPreview?: boolean;
}

/**
 * Prompt List Response
 * API response for listing prompts
 */
export interface PromptListResponse {
  prompts: Prompt[];
  total: number;
  page?: number;
  page_size?: number;
}

/**
 * Prompt Render Preview Request
 * Request for rendering prompt with variables
 */
export interface PromptRenderRequest {
  prompt_id?: string;
  prompt_content?: string;
  variables: Record<string, any>;
  strict?: boolean;
}

/**
 * Prompt Render Preview Response
 * Response from prompt rendering
 */
export interface PromptRenderResponse {
  rendered_content: string;
  variables_used: string[];
}

/**
 * Template Variables Extraction Response
 * Response from extracting variables from template
 */
export interface TemplateVariablesResponse {
  prompt_id: string;
  variables: string[];  // Array of variable names
  prompt_content_preview: string;
}

/**
 * Prompt Search Filters
 * Filters for searching prompts
 */
export interface PromptSearchFilters {
  category?: PromptCategory;
  use_case?: string;
  is_active?: boolean;
  tags?: string[];
  search_query?: string;
}

/**
 * Prompt Metadata Display
 * Formatted metadata for UI display
 */
export interface PromptMetadata {
  name: string;
  version: number;
  category: string;
  use_case: string;
  tags: string[];
  usage_count: number;
  last_used?: string;
  created_at: string;
  author?: string;
}

/**
 * Helper function to format prompt metadata for display
 */
export function formatPromptMetadata(prompt: Prompt): PromptMetadata {
  return {
    name: prompt.name,
    version: prompt.version,
    category: prompt.category,
    use_case: prompt.use_case,
    tags: prompt.tags.map((t) => t.name),
    usage_count: prompt.usage_count,
    last_used: prompt.last_used_at,
    created_at: prompt.created_at,
    author: prompt.author_id
  };
}

/**
 * Helper function to get use case for question type
 */
export function getUseCaseForQuestionType(questionType: QuestionType): string {
  return `question_generation_${questionType}`;
}

/**
 * Helper function to check if prompt is compatible with question type
 */
export function isPromptCompatible(prompt: Prompt, questionType: QuestionType): boolean {
  const expectedUseCase = getUseCaseForQuestionType(questionType);
  return prompt.use_case === expectedUseCase && prompt.is_active;
}
