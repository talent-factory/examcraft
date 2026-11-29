/**
 * Answer options and correct answer(s) of single_choice / multiple_choice
 * questions. Pure and controlled: the draft of the review page owns the state.
 * The correct answer is the exact option string (single_choice) or a JSON array
 * of exact option strings (multiple_choice).
 */
import React, { useState } from 'react';
import {
  Box, Button, Checkbox, FormControl, FormControlLabel, FormGroup, IconButton,
  InputLabel, List, ListItem, ListItemText, MenuItem, Select, TextField, Typography,
} from '@mui/material';
import { Add, Delete } from '@mui/icons-material';
import { useTranslation } from 'react-i18next';

export const parseCorrectAnswerArray = (value?: string | null): string[] => {
  if (!value) return [];
  try {
    const parsed: unknown = JSON.parse(value);
    return Array.isArray(parsed) ? parsed.filter((o): o is string => typeof o === 'string') : [];
  } catch {
    return [];
  }
};

/** Message key of the first problem with the choice data, or null when valid. */
export function choiceValidationKey(
  questionType: string,
  options: string[],
  correctAnswer: string,
): string | null {
  if (questionType !== 'single_choice' && questionType !== 'multiple_choice') return null;
  if (options.length < 2) return 'components.questionEditor.validationMinOptions';
  if (questionType === 'single_choice') {
    if (!correctAnswer) return 'components.questionEditor.validationSelectAnswer';
    return options.includes(correctAnswer)
      ? null
      : 'components.questionEditor.validationAnswerInOptions';
  }
  const selected = parseCorrectAnswerArray(correctAnswer);
  if (selected.length === 0) return 'components.questionEditor.validationSelectAnswer';
  return selected.every((o) => options.includes(o))
    ? null
    : 'components.questionEditor.validationAnswerInOptions';
}

interface Props {
  questionType: string;
  options: string[];
  correctAnswer: string;
  disabled?: boolean;
  onOptionsChange: (options: string[]) => void;
  onCorrectAnswerChange: (value: string) => void;
}

const ChoiceOptionsEditor: React.FC<Props> = ({
  questionType,
  options,
  correctAnswer,
  disabled = false,
  onOptionsChange,
  onCorrectAnswerChange,
}) => {
  const { t } = useTranslation();
  const [newOption, setNewOption] = useState('');
  const isMultiple = questionType === 'multiple_choice';
  const multiCorrect = isMultiple ? parseCorrectAnswerArray(correctAnswer) : [];

  const addOption = () => {
    const text = newOption.trim();
    if (!text) return;
    onOptionsChange([...options, text]);
    setNewOption('');
  };

  // Removing an option also drops it from the correct answer, otherwise a
  // hidden entry would keep the question invalid.
  const removeOption = (index: number) => {
    const removed = options[index];
    onOptionsChange(options.filter((_, i) => i !== index));
    if (isMultiple) {
      if (multiCorrect.includes(removed)) {
        onCorrectAnswerChange(JSON.stringify(multiCorrect.filter((o) => o !== removed)));
      }
    } else if (correctAnswer === removed) {
      onCorrectAnswerChange('');
    }
  };

  const toggleCorrect = (option: string) => {
    const next = multiCorrect.includes(option)
      ? multiCorrect.filter((o) => o !== option)
      : [...multiCorrect, option];
    onCorrectAnswerChange(JSON.stringify(next));
  };

  const correctPicker = isMultiple ? (
    <FormControl component="fieldset" fullWidth>
      <Typography variant="subtitle2" gutterBottom>
        {t('components.questionEditor.correctAnswers')}
      </Typography>
      <FormGroup>
        {options.map((option, index) => (
          <FormControlLabel
            key={index}
            label={option}
            control={
              <Checkbox
                checked={multiCorrect.includes(option)}
                onChange={() => toggleCorrect(option)}
                disabled={disabled}
              />
            }
          />
        ))}
      </FormGroup>
    </FormControl>
  ) : (
    <FormControl fullWidth size="small">
      <InputLabel id="choice-correct-answer-label">
        {t('components.questionEditor.correctAnswer')}
      </InputLabel>
      <Select
        labelId="choice-correct-answer-label"
        value={options.includes(correctAnswer) ? correctAnswer : ''}
        onChange={(e) => onCorrectAnswerChange(String(e.target.value))}
        disabled={disabled}
        label={t('components.questionEditor.correctAnswer')}
      >
        {options.map((option, index) => (
          <MenuItem key={index} value={option}>
            {option}
          </MenuItem>
        ))}
      </Select>
    </FormControl>
  );

  return (
    <Box>
      <Typography variant="subtitle2" gutterBottom>
        {t('components.questionEditor.answerOptions')}
      </Typography>
      <List dense>
        {options.map((option, index) => (
          <ListItem
            key={index}
            secondaryAction={
              <IconButton
                edge="end"
                size="small"
                aria-label={t('components.questionEditor.removeOption', { option })}
                disabled={disabled}
                onClick={() => removeOption(index)}
              >
                <Delete />
              </IconButton>
            }
          >
            <ListItemText primary={option} />
          </ListItem>
        ))}
      </List>
      <Box sx={{ display: 'flex', gap: 1, mt: 1, mb: 2 }}>
        <TextField
          size="small"
          fullWidth
          placeholder={t('components.questionEditor.addOptionPlaceholder')}
          value={newOption}
          onChange={(e) => setNewOption(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              addOption();
            }
          }}
          disabled={disabled}
        />
        <Button
          variant="outlined"
          startIcon={<Add />}
          onClick={addOption}
          disabled={disabled || !newOption.trim()}
        >
          {t('components.questionEditor.addOption')}
        </Button>
      </Box>
      {correctPicker}
    </Box>
  );
};

export default ChoiceOptionsEditor;
