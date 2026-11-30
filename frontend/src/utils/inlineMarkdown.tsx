import React from 'react';

/**
 * Inline-only Markdown for question rows (EXAMCRAFT-195).
 *
 * Renders **bold**, *italic* / _italic_ and `code`. Block elements are
 * flattened to running text so the row stays at two lines: headings, list
 * markers and quote markers are dropped, fenced code keeps its content, line
 * breaks become spaces. The full text is shown in the detail or the preview.
 */

export function flattenMarkdownBlocks(text: string): string {
  return text
    .replace(/```[^\n]*\n?([\s\S]*?)```/g, (_m, code: string) => `\`${code.trim()}\``)
    .split('\n')
    .map((line) =>
      line
        .replace(/^\s{0,3}#{1,6}\s+/, '')
        .replace(/^\s*>\s?/, '')
        .replace(/^\s*(?:[-*+]|\d+[.)])\s+/, ''),
    )
    .join(' ')
    .replace(/\s+/g, ' ')
    .trim();
}

// Underscore forms only count at word boundaries, so snake_case stays untouched.
const INLINE =
  /(`[^`]+`|\*\*[^*]+\*\*|(?<!\w)__[^_]+__(?!\w)|(?<![\w*])\*[^*\s](?:[^*]*[^*\s])?\*(?![\w*])|(?<!\w)_[^_\s][^_]*_(?!\w))/g;

export function renderInlineMarkdown(text: string): React.ReactNode[] {
  const flat = flattenMarkdownBlocks(text);
  return flat.split(INLINE).map((part, i) => {
    if (!part) return null;
    if (part.length > 2 && part.startsWith('`') && part.endsWith('`')) {
      return (
        <code key={i} className="px-1 rounded bg-gray-100 text-[0.9em] font-mono">
          {part.slice(1, -1)}
        </code>
      );
    }
    if (part.length > 4 && (part.startsWith('**') || part.startsWith('__')) && part.slice(-2) === part.slice(0, 2)) {
      return <strong key={i}>{part.slice(2, -2)}</strong>;
    }
    if (
      part.length > 2 &&
      (part[0] === '*' || part[0] === '_') &&
      part[part.length - 1] === part[0]
    ) {
      return <em key={i}>{part.slice(1, -1)}</em>;
    }
    return <React.Fragment key={i}>{part}</React.Fragment>;
  });
}
