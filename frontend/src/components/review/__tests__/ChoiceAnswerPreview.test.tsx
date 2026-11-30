import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import ChoiceAnswerPreview, { parseCorrectAnswers } from '../ChoiceAnswerPreview';

jest.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
jest.mock('../../MarkdownRenderer', () => ({
  __esModule: true,
  default: ({ content }: { content: string }) => <div data-testid="markdown">{content}</div>,
}));

const flags = () => screen.getAllByRole('listitem').map((li) => li.getAttribute('data-correct'));

describe('ChoiceAnswerPreview', () => {
  it('marks the single correct option', () => {
    render(<ChoiceAnswerPreview questionType="single_choice" options={['Eins', 'Zwei', 'Drei']} correctAnswer="Zwei" />);
    expect(screen.getAllByRole('listitem')).toHaveLength(3);
    expect(flags()).toEqual(['false', 'true', 'false']);
  });

  it('reads a multiple_choice JSON array and never shows it raw', () => {
    render(
      <ChoiceAnswerPreview questionType="multiple_choice" options={['Eins', 'Zwei', 'Drei']} correctAnswer='["Zwei","Drei"]' />,
    );
    expect(flags()).toEqual(['false', 'true', 'true']);
    expect(screen.queryByText('["Zwei","Drei"]')).not.toBeInTheDocument();
  });

  it('accepts legacy comma-separated and letter answers', () => {
    render(
      <ChoiceAnswerPreview questionType="multiple_choice" options={['Eins', 'Zwei', 'Drei']} correctAnswer="Eins, Drei" />,
    );
    expect(flags()).toEqual(['true', 'false', 'true']);
  });

  it('matches across the Moodle letter prefix', () => {
    const { rerender } = render(
      <ChoiceAnswerPreview questionType="single_choice" options={['A) Bern', 'B) Zürich']} correctAnswer="Bern" />,
    );
    expect(flags()).toEqual(['true', 'false']);
    rerender(<ChoiceAnswerPreview questionType="multiple_choice" options={['Bern', 'Zürich']} correctAnswer='["B) Zürich"]' />);
    expect(flags()).toEqual(['false', 'true']);
  });

  it('does not treat a letter as a position and warns instead', () => {
    render(<ChoiceAnswerPreview questionType="single_choice" options={['Eins', 'Zwei', 'Drei']} correctAnswer="B" />);
    expect(flags()).toEqual(['false', 'false', 'false']);
    expect(screen.getByRole('alert')).toHaveTextContent('components.questionDetail.answerMatchesNoOption');
  });

  it('warns for a JSON answer that matches no option', () => {
    render(<ChoiceAnswerPreview questionType="multiple_choice" options={['Eins']} correctAnswer='["Vier","Fünf"]' />);
    expect(screen.getByRole('alert')).toBeInTheDocument();
  });

  it('shows no warning when the answer is empty or matches', () => {
    const { rerender } = render(<ChoiceAnswerPreview questionType="single_choice" options={['Eins']} correctAnswer="" />);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    rerender(<ChoiceAnswerPreview questionType="single_choice" options={['Eins']} correctAnswer="  EINS " />);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(flags()).toEqual(['true']);
  });

  it('keeps the Markdown rendering for other question types', () => {
    render(<ChoiceAnswerPreview questionType="open_ended" options={null} correctAnswer="Musterlösung" />);
    expect(screen.getByTestId('markdown')).toHaveTextContent('Musterlösung');
    expect(screen.queryByRole('listitem')).not.toBeInTheDocument();
  });

  it('falls back to Markdown for a choice question without options', () => {
    render(<ChoiceAnswerPreview questionType="single_choice" options={[]} correctAnswer="Zwei" />);
    expect(screen.getByTestId('markdown')).toHaveTextContent('Zwei');
  });

  it('parses an unparsable JSON-looking answer as separator list', () => {
    expect(parseCorrectAnswers('multiple_choice', '[kaputt')).toEqual(['[kaputt']);
  });

  it('compares exactly in exact mode (draft preview), like the editor validation', () => {
    render(<ChoiceAnswerPreview questionType="single_choice" options={['A) Bern', 'Zürich']} correctAnswer="Bern" exact />);
    expect(flags()).toEqual(['false', 'false']);
    expect(screen.getByRole('alert')).toBeInTheDocument();
  });
});
