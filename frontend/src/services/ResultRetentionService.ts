/** API client for `/api/v1/admin/result-retention` (EXAMCRAFT-301). */
import { getJson, postJson, putJson } from './httpClient';
import {
  ResultRetention,
  RetentionPeriods,
  RetentionPreview,
} from '../types/resultRetention';

const ROOT = '/api/v1/admin/result-retention';

export class ResultRetentionService {
  static async get(): Promise<ResultRetention> {
    return getJson<ResultRetention>(ROOT);
  }

  static async preview(periods: RetentionPeriods): Promise<RetentionPreview> {
    return postJson<RetentionPreview>(`${ROOT}/preview`, periods);
  }

  static async update(
    periods: RetentionPeriods,
    confirmShortening: boolean,
  ): Promise<ResultRetention> {
    return putJson<ResultRetention>(ROOT, {
      ...periods,
      confirm_shortening: confirmShortening,
    });
  }
}
