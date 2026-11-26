/**
 * Review service for ExamCraft AI
 * API client for the question review system
 */

import {
  QuestionReview,
  QuestionReviewDetail,
  ReviewQueueResponse,
  ReviewFilters,
  ReviewStats,
  QuestionReviewCreateRequest,
  QuestionReviewUpdateRequest,
  ReviewActionRequest,
  CommentCreateRequest,
  ReviewComment,
  ReviewHistory,
  QuestionVersion,
  QuestionCheckResult,
  QuestionVersionContent,
  BulkActionResult,
} from '../types/review';
import { appErrorFromResponse } from '../errors';

const API_BASE_URL = process.env.REACT_APP_API_URL || 'http://localhost:8000';

export class ReviewService {
  /**
   * Get request headers (the session cookie is sent by the fetch interceptor)
   */
  private static getAuthHeaders(additionalHeaders: HeadersInit = {}): HeadersInit {
    return {
      'Content-Type': 'application/json',
      ...additionalHeaders,
    };
  }

  /**
   * Get Review Queue with filters
   */
  static async getReviewQueue(filters?: ReviewFilters): Promise<ReviewQueueResponse> {
    const params = new URLSearchParams();

    if (filters?.status) params.append('status', filters.status);
    if (filters?.difficulty) params.append('difficulty', filters.difficulty);
    if (filters?.question_type) params.append('question_type', filters.question_type);
    if (filters?.exam_id) params.append('exam_id', filters.exam_id);
    if (filters?.include_archived) params.append('include_archived', 'true');
    if (filters?.archived_only) params.append('archived_only', 'true');
    if (filters?.search) params.append('search', filters.search);
    if (filters?.bloom_level) params.append('bloom_level', filters.bloom_level.toString());
    if (filters?.ln_level) params.append('ln_level', filters.ln_level.toString());
    if (filters?.competency_id) params.append('competency_id', filters.competency_id.toString());
    if (filters?.quality_tier) params.append('quality_tier', filters.quality_tier);
    if (filters?.tag_ids?.length) params.append('tag_ids', filters.tag_ids.join(','));
    if (filters?.document_ids?.length) params.append('document_ids', filters.document_ids.join(','));
    if (filters?.unused) params.append('unused', 'true');
    if (filters?.has_approved_version !== undefined) {
      params.append('has_approved_version', String(filters.has_approved_version));
    }
    if (filters?.has_open_version !== undefined) {
      params.append('has_open_version', String(filters.has_open_version));
    }
    if (filters?.sort && filters.sort !== 'newest') params.append('sort', filters.sort);
    if (filters?.limit) params.append('limit', filters.limit.toString());
    if (filters?.offset) params.append('offset', filters.offset.toString());

    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/review?${params.toString()}`,
      {
        method: 'GET',
        headers: this.getAuthHeaders(),
      }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'review_fetch_queue_failed');
    }

    return response.json();
  }

  /**
   * EXAMCRAFT-202: one bulk action on up to 100 questions. Partial success is
   * the normal case: the result lists done and blocked questions.
   */
  private static async bulk(
    action: 'approve' | 'reject' | 'archive' | 'tags',
    body: Record<string, unknown>,
    fallbackCode:
      | 'review_approve_failed'
      | 'review_reject_failed'
      | 'archive_failed'
      | 'review_edit_failed'
  ): Promise<BulkActionResult> {
    const response = await fetch(`${API_BASE_URL}/api/v1/questions/bulk/${action}`, {
      method: 'POST',
      headers: this.getAuthHeaders(),
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      throw await appErrorFromResponse(response, fallbackCode);
    }
    return response.json();
  }

  static bulkApprove(ids: number[], comment?: string): Promise<BulkActionResult> {
    return this.bulk('approve', { ids, comment: comment || undefined }, 'review_approve_failed');
  }

  static bulkReject(ids: number[], reason: string): Promise<BulkActionResult> {
    return this.bulk('reject', { ids, reason }, 'review_reject_failed');
  }

  static bulkArchive(ids: number[], reason?: string): Promise<BulkActionResult> {
    return this.bulk('archive', { ids, reason: reason || undefined }, 'archive_failed');
  }

  static bulkSetTags(
    ids: number[],
    addTagIds: number[],
    removeTagIds: number[]
  ): Promise<BulkActionResult> {
    return this.bulk(
      'tags',
      { ids, add_tag_ids: addTagIds, remove_tag_ids: removeTagIds },
      'review_edit_failed'
    );
  }

  /**
   * Get Question Detail (single question with review info)
   */
  static async getQuestionDetail(questionId: number): Promise<QuestionReview> {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/${questionId}/review`,
      {
        headers: this.getAuthHeaders(),
      }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'review_fetch_question_failed');
    }

    return response.json();
  }

  /**
   * Get Question Review Details (with comments and history)
   */
  static async getQuestionReview(questionId: number): Promise<QuestionReviewDetail> {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/${questionId}/review`,
      {
        method: 'GET',
        headers: this.getAuthHeaders(),
      }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'review_fetch_question_failed');
    }

    return response.json();
  }

  /**
   * Create new Question Review
   */
  static async createQuestionReview(
    request: QuestionReviewCreateRequest
  ): Promise<QuestionReview> {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/review`,
      {
        method: 'POST',
        headers: this.getAuthHeaders(),
        body: JSON.stringify(request),
      }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'review_create_failed');
    }

    return response.json();
  }

  /**
   * Approve Question
   */
  static async approveQuestion(
    questionId: number,
    request: ReviewActionRequest
  ): Promise<QuestionReview> {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/${questionId}/approve`,
      {
        method: 'POST',
        headers: this.getAuthHeaders(),
        body: JSON.stringify(request),
      }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'review_approve_failed');
    }

    return response.json();
  }

  /**
   * Reject Question
   */
  static async rejectQuestion(
    questionId: number,
    request: ReviewActionRequest
  ): Promise<QuestionReview> {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/${questionId}/reject`,
      {
        method: 'POST',
        headers: this.getAuthHeaders(),
        body: JSON.stringify(request),
      }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'review_reject_failed');
    }

    return response.json();
  }

  /**
   * TF-396: Archive Question (orthogonal to review_status).
   */
  static async archiveQuestion(
    questionId: number,
    reason?: string
  ): Promise<QuestionReview> {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/${questionId}/archive`,
      {
        method: 'POST',
        headers: this.getAuthHeaders(),
        body: JSON.stringify({ reason }),
      }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'archive_failed');
    }

    return response.json();
  }

  /**
   * TF-396: Restore an archived question.
   */
  static async restoreQuestion(questionId: number): Promise<QuestionReview> {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/${questionId}/restore`,
      {
        method: 'POST',
        headers: this.getAuthHeaders(),
      }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'restore_failed');
    }

    return response.json();
  }

  /**
   * TF-396: Hard-delete a question (guarded backend-side).
   */
  static async deleteQuestion(questionId: number): Promise<void> {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/${questionId}`,
      {
        method: 'DELETE',
        headers: this.getAuthHeaders(),
      }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'delete_failed');
    }
  }

  /**
   * TF-396: Bulk hard-delete. Returns deleted ids and blocked entries.
   */
  static async bulkDeleteQuestions(
    ids: number[]
  ): Promise<{ deleted: number[]; blocked: { id: number; reason: string }[] }> {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/bulk-delete`,
      {
        method: 'POST',
        headers: this.getAuthHeaders(),
        body: JSON.stringify({ ids }),
      }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'delete_failed');
    }

    return response.json();
  }

  /**
   * Start Review (mark as in_review)
   */
  static async startReview(questionId: number): Promise<QuestionReview> {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/${questionId}/start-review`,
      {
        method: 'POST',
        headers: this.getAuthHeaders(),
      }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'review_start_failed');
    }

    return response.json();
  }

  /**
   * Edit Question (Inline Editing)
   */
  static async editQuestion(
    questionId: number,
    updates: QuestionReviewUpdateRequest
  ): Promise<QuestionReview> {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/${questionId}/edit`,
      {
        method: 'PUT',
        headers: this.getAuthHeaders(),
        body: JSON.stringify(updates),
      }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'review_edit_failed');
    }

    return response.json();
  }

  /**
   * Get Comments for Question
   */
  static async getComments(questionId: number): Promise<ReviewComment[]> {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/${questionId}/comments`,
      {
        method: 'GET',
        headers: this.getAuthHeaders(),
      }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'review_fetch_comments_failed');
    }

    return response.json();
  }

  /**
   * Add Comment to Question
   */
  static async addComment(
    questionId: number,
    request: CommentCreateRequest
  ): Promise<ReviewComment> {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/${questionId}/comments`,
      {
        method: 'POST',
        headers: this.getAuthHeaders(),
        body: JSON.stringify(request),
      }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'review_add_comment_failed');
    }

    return response.json();
  }

  /**
   * Get Question History
   */
  static async getQuestionHistory(questionId: number): Promise<ReviewHistory[]> {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/${questionId}/history`,
      {
        method: 'GET',
        headers: this.getAuthHeaders(),
      }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'review_fetch_history_failed');
    }

    return response.json();
  }

  /**
   * EXAMCRAFT-190: versions of a question, newest first. Rejected and
   * withdrawn ones only with `includeRejectedWithdrawn`.
   */
  static async getVersions(
    questionId: number,
    includeRejectedWithdrawn = false
  ): Promise<QuestionVersion[]> {
    const params = includeRejectedWithdrawn ? '?include_rejected_withdrawn=true' : '';
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/${questionId}/versions${params}`,
      { method: 'GET', headers: this.getAuthHeaders() }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'review_fetch_versions_failed');
    }

    return response.json();
  }

  /**
   * EXAMCRAFT-190: new `pending` version from the head content (409 if one is open).
   */
  static async createVersion(
    questionId: number,
    updates: QuestionVersionContent = {}
  ): Promise<QuestionReview> {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/${questionId}/versions`,
      {
        method: 'POST',
        headers: this.getAuthHeaders(),
        body: JSON.stringify(updates),
      }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'review_edit_failed');
    }

    return response.json();
  }

  /**
   * EXAMCRAFT-227: rule-based question check of the current version. Returns
   * hints only; never changes the question and never blocks.
   */
  static async checkQuestion(questionId: number): Promise<QuestionCheckResult> {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/${questionId}/check`,
      {
        method: 'POST',
        headers: this.getAuthHeaders(),
      }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'review_fetch_question_failed');
    }

    return response.json();
  }

  /**
   * EXAMCRAFT-190: withdraw an approved version (reason mandatory).
   */
  static async withdrawVersion(
    questionId: number,
    versionId: number,
    reason: string
  ): Promise<QuestionReview> {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/${questionId}/versions/${versionId}/withdraw`,
      {
        method: 'POST',
        headers: this.getAuthHeaders(),
        body: JSON.stringify({ reason }),
      }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'review_withdraw_failed');
    }

    return response.json();
  }

  /**
   * EXAMCRAFT-190: restore any version as a new `pending` version.
   */
  static async restoreVersion(
    questionId: number,
    versionId: number
  ): Promise<QuestionReview> {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/${questionId}/versions/${versionId}/restore`,
      { method: 'POST', headers: this.getAuthHeaders() }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'review_restore_version_failed');
    }

    return response.json();
  }

  /**
   * Get Review Statistics
   */
  static async getReviewStatistics(): Promise<ReviewStats> {
    const response = await fetch(
      `${API_BASE_URL}/api/v1/questions/review`,
      {
        method: 'GET',
        headers: this.getAuthHeaders(),
      }
    );

    if (!response.ok) {
      throw await appErrorFromResponse(response, 'review_fetch_queue_failed');
    }

    const data: ReviewQueueResponse = await response.json();

    return {
      total: data.total,
      pending: data.pending,
      approved: data.approved,
      rejected: data.rejected,
      edited: 0, // Not included in queue response
      in_review: data.in_review,
    };
  }

  /**
   * Batch Approve Questions
   */
  static async batchApproveQuestions(
    questionIds: number[]
  ): Promise<QuestionReview[]> {
    const promises = questionIds.map(id =>
      this.approveQuestion(id, {})
    );

    return Promise.all(promises);
  }

  /**
   * Batch Reject Questions
   */
  static async batchRejectQuestions(
    questionIds: number[],
    reason?: string
  ): Promise<QuestionReview[]> {
    const promises = questionIds.map(id =>
      this.rejectQuestion(id, { reason })
    );

    return Promise.all(promises);
  }
}
