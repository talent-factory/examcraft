import React from 'react';
import Box from '@mui/material/Box';
import Typography from '@mui/material/Typography';
import { useTranslation } from 'react-i18next';
import { reflowMoodleAnswer } from '../../utils/moodleAnswerReflow';

/**
 * Prepares a student answer for verbatim display (EXAMCRAFT-328).
 *
 * Answers containing real line breaks are returned untouched (indentation
 * and breaks matter, e.g. for code). Only answers without any line break
 * (flattened by Moodle) go through the TF-430 reflow heuristic.
 */
export function prepareStudentAnswer(text: string | null | undefined): string {
  if (!text) return '';
  if (/[\r\n]/.test(text)) return text;
  return reflowMoodleAnswer(text);
}

interface StudentAnswerTextProps {
  answer: string | null | undefined;
  /** Deleted after the retention period: must not look like a blank answer. */
  purged?: boolean;
}

/**
 * Renders a student answer as plain text (no Markdown): monospace,
 * `white-space: pre-wrap`, long lines wrap. Only for display, the DB value
 * stays unchanged.
 */
const StudentAnswerText: React.FC<StudentAnswerTextProps> = ({ answer, purged }) => {
  const { t } = useTranslation();
  if (purged) {
    return (
      <Typography
        variant="body2"
        color="text.secondary"
        fontStyle="italic"
        data-testid="student-answer-purged"
      >
        {t('auswertungen.exam.answerPurged')}
      </Typography>
    );
  }
  const text = prepareStudentAnswer(answer);
  return (
    <Box
      component="pre"
      data-testid="student-answer-text"
      sx={{
        m: 0,
        fontFamily: 'monospace',
        fontSize: '0.875rem',
        whiteSpace: 'pre-wrap',
        overflowWrap: 'anywhere',
      }}
    >
      {text.trim() ? text : '—'}
    </Box>
  );
};

export default StudentAnswerText;
