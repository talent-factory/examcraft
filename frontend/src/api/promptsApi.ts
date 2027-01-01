/**
 * Prompts API Service
 *
 * Note: This is a placeholder API for the Core package.
 * Full implementation is available in the Premium package.
 *
 * In Full deployment mode, this will dynamically load the Premium implementation.
 */

import { apiClient } from './apiClient';
import { AppError, AppErrorCode, promptsError } from '../errors';
import { Prompt } from '../types/prompt';

// Check if Premium package is available
const DEPLOYMENT_MODE = process.env.REACT_APP_DEPLOYMENT_MODE || 'core';
const isPremiumAvailable = DEPLOYMENT_MODE === 'full';

export interface PromptSearchRequest {
  query: string;
  category?: string;
  use_case?: string;
  tags?: string[];
  limit?: number;
}

export interface PromptSearchResult {
  prompt_id: string;
  name: string;
  category: string;
  use_case?: string;
  tags: string[];
  content_preview: string;
  version: number;
  /** `literal`: contains the words of the query; `semantic`: only similar in meaning. */
  match_type: 'literal' | 'semantic';
  similarity_score: number | null;
}

export interface PromptSearchResponse {
  results: PromptSearchResult[];
  /** false: the semantic search failed, only literal matches are listed. */
  semantic_available: boolean;
}

// Re-export Prompt type from types/prompt.ts
export type { Prompt };

/**
 * TF-397: write payload for creating/updating prompts.
 * Tags are sent as managed `tag_ids` (kind='prompt'), not free-text strings.
 */
export interface PromptWritePayload {
  name: string;
  content: string;
  description?: string;
  category: string;
  use_case: string;
  is_active?: boolean;
  tag_ids: number[];
  // TF-410 visibility tiers (permission-checked server-side).
  visibility?: string;
  is_institution_default?: boolean;
  // TF-641: target Org-Unit for the "team" tier. Only meaningful together
  // with visibility='team'; the editor has sent it since TF-651.
  org_unit_id?: number | null;
  // EXAMCRAFT-387: state the update is based on (see Prompt.revision).
  expected_revision?: string;
  expected_is_active?: boolean;
}

/**
 * EXAMCRAFT-390: what to do if other versions can be read by more people than
 * the activated one. `ask` rejects with `prompts_wider_versions_exist`.
 */
export type WiderVersionsMode = 'ask' | 'restrict' | 'keep';

/**
 * Run one prompts request, or refuse it (TF-772).
 *
 * Collects the two things every method below used to repeat: the Core-stub
 * guard — this module is a placeholder that only forwards when
 * `REACT_APP_DEPLOYMENT_MODE=full` — and the conversion of an axios rejection
 * into an `AppError` carrying this operation's code.
 *
 * The refusal is not a developer error: a Core deployment really can route a
 * user to the prompt admin surfaces, so it needs a translated sentence rather
 * than the English `new Error` that stood in all ten methods here.
 */
async function guarded<T>(code: AppErrorCode, call: () => Promise<T>): Promise<T> {
  if (!isPremiumAvailable) {
    throw new AppError('prompts_not_available_in_core');
  }
  try {
    return await call();
  } catch (err) {
    throw promptsError(err, code);
  }
}

class PromptsApiService {

  async getPrompts(): Promise<Prompt[]> {
    return guarded('prompts_list_failed', async () => {
      const response = await apiClient.get('/api/v1/prompts');
      return response.data;
    });
  }

  async listPrompts(filters?: { category?: string; is_active?: boolean }): Promise<Prompt[]> {
    return guarded('prompts_list_failed', async () => {
      const response = await apiClient.get('/api/v1/prompts', { params: filters });
      return response.data;
    });
  }

  async getPrompt(id: string): Promise<Prompt> {
    return guarded('prompts_load_failed', async () => {
      const response = await apiClient.get(`/api/v1/prompts/${id}`);
      return response.data;
    });
  }

  async createPrompt(prompt: PromptWritePayload): Promise<Prompt> {
    return guarded('prompts_create_failed', async () => {
      const response = await apiClient.post('/api/v1/prompts', prompt);
      return response.data;
    });
  }

  async updatePrompt(id: string, prompt: Partial<PromptWritePayload>): Promise<Prompt> {
    return guarded('prompts_update_failed', async () => {
      const response = await apiClient.put(`/api/v1/prompts/${id}`, prompt);
      return response.data;
    });
  }

  async deletePrompt(id: string): Promise<void> {
    return guarded('prompts_delete_failed', async () => {
      await apiClient.delete(`/api/v1/prompts/${id}`);
    });
  }

  async getVersionHistory(promptId: string): Promise<Prompt[]> {
    return guarded('prompts_versions_load_failed', async () => {
      const response = await apiClient.get(`/api/v1/prompts/${promptId}/versions`);
      return response.data;
    });
  }

  async searchPrompts(request: PromptSearchRequest): Promise<PromptSearchResponse> {
    return guarded('prompts_search_failed', async () => {
      const response = await apiClient.post('/api/v1/prompts/search', request);
      return response.data;
    });
  }

  async toggleActive(
    id: string,
    isActive: boolean,
    widerVersions?: WiderVersionsMode
  ): Promise<Prompt> {
    return guarded('prompts_toggle_active_failed', async () => {
      const response = await apiClient.patch(`/api/v1/prompts/${id}/active`, {
        is_active: isActive,
        wider_versions: widerVersions,
      });
      return response.data;
    });
  }
}

export const promptsApi = new PromptsApiService();
