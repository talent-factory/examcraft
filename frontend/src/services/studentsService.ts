/**
 * StudentsService — API client for `/api/v1/students/*` (TF-336 B).
 */

import { deleteVoid, getJson, patchJson, postJson } from './httpClient';
import {
  StudentRecord,
  StudentCreatePayload,
  StudentDetail,
  StudentHistoryStats,
  StudentList,
  StudentUpdatePayload,
} from '../types/student';

const ROOT = '/api/v1/students';

export class StudentsService {
  static async list(params: {
    search?: string;
    classId?: number;
    limit?: number;
    offset?: number;
  } = {}): Promise<StudentList> {
    const query = new URLSearchParams();
    if (params.search) query.set('search', params.search);
    if (params.classId !== undefined) query.set('class_id', String(params.classId));
    if (params.limit !== undefined) query.set('limit', String(params.limit));
    if (params.offset !== undefined) query.set('offset', String(params.offset));
    const suffix = query.toString() ? `?${query.toString()}` : '';
    return getJson<StudentList>(`${ROOT}${suffix}`);
  }

  /** Needs `students:manage` or `portfolio_assessments:manage`. */
  static async create(payload: StudentCreatePayload): Promise<StudentRecord> {
    return postJson<StudentRecord>(ROOT, payload);
  }

  static async update(
    studentId: number,
    payload: StudentUpdatePayload,
  ): Promise<StudentRecord> {
    return patchJson<StudentRecord>(`${ROOT}/${studentId}`, payload);
  }

  /** 409 while results, assessments or other data are linked. */
  static async delete(studentId: number): Promise<void> {
    return deleteVoid(`${ROOT}/${studentId}`);
  }

  static async get(studentId: number): Promise<StudentDetail> {
    return getJson<StudentDetail>(`${ROOT}/${studentId}`);
  }

  static async getHistory(studentId: number): Promise<StudentHistoryStats> {
    return getJson<StudentHistoryStats>(`${ROOT}/${studentId}/stats`);
  }
}
