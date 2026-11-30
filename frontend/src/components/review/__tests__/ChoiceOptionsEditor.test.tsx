import { choiceValidationKey, parseCorrectAnswerArray } from '../ChoiceOptionsEditor';

describe('choiceValidationKey', () => {
  it('ignores non-choice questions', () => {
    expect(choiceValidationKey('open_ended', [], '')).toBeNull();
  });

  it('needs at least two options', () => {
    expect(choiceValidationKey('single_choice', ['a'], 'a')).toBe(
      'components.questionEditor.validationMinOptions',
    );
  });

  it('single choice: correct answer must be set and among the options', () => {
    expect(choiceValidationKey('single_choice', ['a', 'b'], '')).toBe(
      'components.questionEditor.validationSelectAnswer',
    );
    expect(choiceValidationKey('single_choice', ['a', 'b'], 'c')).toBe(
      'components.questionEditor.validationAnswerInOptions',
    );
    expect(choiceValidationKey('single_choice', ['a', 'b'], 'b')).toBeNull();
  });

  it('multiple choice: JSON array of options, at least one', () => {
    expect(choiceValidationKey('multiple_choice', ['a', 'b'], '[]')).toBe(
      'components.questionEditor.validationSelectAnswer',
    );
    expect(choiceValidationKey('multiple_choice', ['a', 'b'], '["a","x"]')).toBe(
      'components.questionEditor.validationAnswerInOptions',
    );
    expect(choiceValidationKey('multiple_choice', ['a', 'b'], '["a","b"]')).toBeNull();
  });
});

describe('parseCorrectAnswerArray', () => {
  it('returns an empty list for plain text and empty input, and keeps only strings', () => {
    expect(parseCorrectAnswerArray('a')).toEqual([]);
    expect(parseCorrectAnswerArray(null)).toEqual([]);
    expect(parseCorrectAnswerArray('["a",1]')).toEqual(['a']);
  });
});
