/** Retention of student answers and grades (EXAMCRAFT-301). */
export interface RetentionPeriods {
  answer_retention_days: number;
  grade_retention_days: number;
}

export interface RetentionCounts {
  /** Results whose answer contents are past their period. */
  answers_due: number;
  /** Results past the grade period, to be deleted entirely. */
  results_due: number;
}

export interface UpcomingExam {
  exam_id: number;
  title: string;
  answers: number;
  results: number;
  /** Day of the nightly run that deletes first, `YYYY-MM-DD`. */
  first_deletion: string;
}

/** What is deleted within `days`, including what is due already. */
export interface UpcomingDeletions {
  days: number;
  answers: number;
  results: number;
  exams: UpcomingExam[];
  /** Affected exams the user may not see. */
  hidden_exams: number;
}

export interface ResultRetention extends RetentionPeriods, RetentionCounts {
  institution_id: number;
  default_answer_retention_days: number;
  default_grade_retention_days: number;
  min_retention_days: number;
  max_retention_days: number;
  import_protection_days: number;
  shortening_grace_days: number;
  /** Nothing is deleted before this moment; null = deletion is running. */
  active_from: string | null;
  upcoming: UpcomingDeletions;
}

export interface RetentionPreview extends RetentionCounts {
  shortens: boolean;
}
