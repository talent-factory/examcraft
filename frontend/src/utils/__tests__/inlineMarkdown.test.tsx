import React from 'react';
import { render } from '@testing-library/react';
import { flattenMarkdownBlocks, markdownToPlainText, renderInlineMarkdown } from '../inlineMarkdown';

const html = (text: string) => {
  const { container } = render(<p>{renderInlineMarkdown(text)}</p>);
  return container.innerHTML;
};

describe('renderInlineMarkdown', () => {
  it('leaves asterisks inside formulas and globs alone', () => {
    expect(html('Berechne 2*3*4')).not.toContain('<em>');
    expect(html('Dateien *.txt und *.md')).not.toContain('<em>');
  });

  it('renders bold, italic and code', () => {
    const out = html('Was ist **fett**, *kursiv* und `code`?');
    expect(out).toContain('<strong>fett</strong>');
    expect(out).toContain('<em>kursiv</em>');
    expect(out).toContain('>code</code>');
  });

  it('leaves snake_case and lone asterisks alone', () => {
    const out = html('Die Variable foo_bar_baz ist 2 * 3 * 4.');
    expect(out).not.toContain('<em>');
    expect(out).toContain('foo_bar_baz');
  });

  it('escapes HTML instead of rendering it', () => {
    expect(html('<b>x</b>')).toContain('&lt;b&gt;x&lt;/b&gt;');
  });
});

describe('flattenMarkdownBlocks', () => {
  it('flattens headings, lists, quotes and line breaks into running text', () => {
    const text = '# Titel\n\n- erster\n- zweiter\n1. dritter\n> zitat\nEnde';
    expect(flattenMarkdownBlocks(text)).toBe('Titel erster zweiter dritter zitat Ende');
  });

  it('keeps the content of a code block as inline code', () => {
    expect(flattenMarkdownBlocks('Siehe:\n```python\nprint(1)\n```\nOk')).toBe(
      'Siehe: `print(1)` Ok',
    );
  });
});

describe('markdownToPlainText', () => {
  it('drops heading markers and joins lines', () => {
    expect(markdownToPlainText('# Aufgabe | Insertion Sort\n\n## Kontext\nText')).toBe(
      'Aufgabe | Insertion Sort Kontext Text',
    );
  });

  it('drops list markers', () => {
    expect(markdownToPlainText('- erster\n- zweiter\n1. dritter')).toBe('erster zweiter dritter');
  });

  it('unwraps inline code, bold and italic but keeps snake_case and formulas', () => {
    expect(markdownToPlainText('Was ist `code`, **fett** und *kursiv*? foo_bar_baz, 2*3*4')).toBe(
      'Was ist code, fett und kursiv? foo_bar_baz, 2*3*4',
    );
  });

  it('handles empty input and leaves unclosed or empty markers untouched', () => {
    expect(markdownToPlainText('')).toBe('');
    expect(markdownToPlainText('**')).toBe('**');
    expect(markdownToPlainText('****')).toBe('****');
    expect(markdownToPlainText('**unclosed')).toBe('**unclosed');
  });

  it('unwraps double-underscore bold', () => {
    expect(markdownToPlainText('Das ist __fett__ gemeint')).toBe('Das ist fett gemeint');
  });
});
