import React from 'react';
import { render, screen } from '@testing-library/react';
import StudentAnswerText, { prepareStudentAnswer } from '../StudentAnswerText';

describe('StudentAnswerText (EXAMCRAFT-328)', () => {
  it('keeps code with indentation and markdown characters verbatim', () => {
    const code = 'def __init__(self):\n    self.n = 0  # *x* <y>\n\t# Titel';
    render(<StudentAnswerText answer={code} />);
    expect(screen.getByTestId('student-answer-text').textContent).toBe(code);
  });

  it('does not reflow answers with real line breaks', () => {
    const text = 'a)   b\r\n   c';
    expect(prepareStudentAnswer(text)).toBe(text);
  });

  it('reflows flattened Moodle text without line breaks (TF-430)', () => {
    expect(prepareStudentAnswer(`1.) Eins\t2.) Zwei${' '}x`)).toBe(
      '1.) Eins\n\n2.) Zwei x',
    );
  });

  it.each([null, undefined, '', '   ', '\n  '])(
    'shows a dash for empty or whitespace-only answer %j',
    (answer) => {
      render(<StudentAnswerText answer={answer} />);
      expect(screen.getByTestId('student-answer-text').textContent).toBe('—');
    },
  );

  it('shows a deleted answer as deleted, not as blank (EXAMCRAFT-301)', () => {
    render(<StudentAnswerText answer={null} purged />);
    expect(screen.getByTestId('student-answer-purged')).toBeInTheDocument();
    expect(screen.queryByTestId('student-answer-text')).not.toBeInTheDocument();
  });
});
