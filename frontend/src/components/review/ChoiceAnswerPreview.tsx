/**
 * Preview of the answer part of a question (EXAMCRAFT-263).
 *
 * Single/multiple-choice questions list their options and mark the correct
 * one(s); `multiple_choice` stores `correct_answer` as a JSON array, which must
 * never be shown raw. Every other question type keeps the Markdown rendering.
 */
import React from 'react';
import { useTranslation } from 'react-i18next';
import { Alert, Box, Typography } from '@mui/material';
import { CheckCircle, RadioButtonUnchecked } from '@mui/icons-material';
import MarkdownRenderer from '../MarkdownRenderer';

interface Props {
  questionType: string;
  options?: string[] | null;
  correctAnswer?: string | null;
  /**
   * Compare option and answer exactly, like the ChoiceOptionsEditor validation.
   * For the unsaved draft: a tolerant match would show a green tick for an
   * answer the editor rejects on save.
   */
  exact?: boolean;
}

// Same Moodle letter prefix ("A) ", "(B) ", "C. ") the grader and the export strip.
const LETTER_PREFIX = /^[([]?\s*[A-Za-z]\s*[)\].:]\s+(?=\S)/;

/** trim + lowercase, letter prefix removed (as in DeterministicGrader). */
const norm = (value: string) => {
  const token = value.trim().toLowerCase();
  const stripped = token.replace(LETTER_PREFIX, '');
  return stripped || token;
};

/** The stored answer as readable text (JSON array becomes a comma list). */
function parseRawAnswers(questionType: string, correctAnswer?: string | null): string {
  const text = (correctAnswer ?? '').trim();
  if (questionType === 'multiple_choice' && text.startsWith('[')) {
    try {
      const parsed: unknown = JSON.parse(text);
      if (Array.isArray(parsed)) return parsed.map(String).join(', ');
    } catch {
      // not JSON: show as stored
    }
  }
  return text;
}

/** Correct answers as normalised tokens (JSON array, "A, C" or a single value). */
export function parseCorrectAnswers(
  questionType: string,
  correctAnswer?: string | null,
  normalize: (value: string) => string = norm,
): string[] {
  const text = (correctAnswer ?? '').trim();
  if (!text) return [];
  if (questionType === 'multiple_choice') {
    if (text.startsWith('[')) {
      try {
        const parsed: unknown = JSON.parse(text);
        if (Array.isArray(parsed)) return parsed.map((item) => normalize(String(item))).filter(Boolean);
      } catch {
        // legacy, not JSON: fall through to the separator split
      }
    }
    return text.split(/[,;]/).map(normalize).filter(Boolean);
  }
  return [normalize(text)];
}

export function isChoiceWithOptions(questionType: string, options?: string[] | null): options is string[] {
  return (
    (questionType === 'single_choice' || questionType === 'multiple_choice') &&
    Array.isArray(options) &&
    options.length > 0
  );
}

const ChoiceAnswerPreview: React.FC<Props> = ({ questionType, options, correctAnswer, exact = false }) => {
  const { t } = useTranslation();

  if (!isChoiceWithOptions(questionType, options)) {
    return correctAnswer ? <MarkdownRenderer content={correctAnswer} variant="compact" /> : null;
  }

  const normalize = exact ? (value: string) => value : norm;
  const correct = parseCorrectAnswers(questionType, correctAnswer, normalize);
  const isCorrect = (option: string) => correct.includes(normalize(option));
  // A stored answer that matches no option is a data error. It must not look
  // like a question without a solution, so the raw value is shown as a warning.
  const unmatched = correct.length > 0 && !options.some(isCorrect);
  const rawAnswer = parseRawAnswers(questionType, correctAnswer);

  return (
    <>
      {unmatched && (
        <Alert severity="warning" sx={{ mb: 1 }}>
          {t('components.questionDetail.answerMatchesNoOption', {
            answer: rawAnswer,
          })}
        </Alert>
      )}
      <Box
        component="ul"
        aria-label={t('components.questionDetail.options')}
        sx={{
          listStyle: 'none',
          p: 0,
          m: 0,
          display: 'flex',
          flexDirection: 'column',
          gap: 0.75,
        }}
      >
        {options.map((option, index) => {
          const right = isCorrect(option);
          return (
            <Box
              component="li"
              key={index}
              data-correct={right}
              sx={{
                display: 'flex',
                alignItems: 'flex-start',
                gap: 1,
                px: 1.25,
                py: 0.75,
                borderRadius: 1,
                border: 1,
                borderColor: right ? 'success.main' : 'divider',
                bgcolor: right ? 'success.light' : 'background.paper',
              }}
            >
              {right ? (
                <CheckCircle
                  color="success"
                  fontSize="small"
                  titleAccess={t('components.questionDetail.correctOption')}
                />
              ) : (
                <RadioButtonUnchecked color="disabled" fontSize="small" aria-hidden />
              )}
              <Typography variant="body2" sx={{ fontWeight: right ? 600 : 400 }}>
                {option}
              </Typography>
            </Box>
          );
        })}
      </Box>
    </>
  );
};

export default ChoiceAnswerPreview;
