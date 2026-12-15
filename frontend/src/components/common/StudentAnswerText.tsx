import React from 'react';
import Box from '@mui/material/Box';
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
}

/**
 * Renders a student answer as plain text (no Markdown): monospace,
 * `white-space: pre-wrap`, long lines wrap. Only for display, the DB value
 * stays unchanged.
 */
const StudentAnswerText: React.FC<StudentAnswerTextProps> = ({ answer }) => {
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
