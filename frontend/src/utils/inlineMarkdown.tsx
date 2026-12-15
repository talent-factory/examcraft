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

type InlineFragment = {
  kind: 'code' | 'strong' | 'em' | 'text';
  content: string;
};

// Single source of truth for both the rendered and the plain-text variant.
function classifyInlineFragment(part: string): InlineFragment {
  if (part.length > 2 && part.startsWith('`') && part.endsWith('`')) {
    return { kind: 'code', content: part.slice(1, -1) };
  }
  if (part.length > 4 && (part.startsWith('**') || part.startsWith('__')) && part.slice(-2) === part.slice(0, 2)) {
    return { kind: 'strong', content: part.slice(2, -2) };
  }
  if (part.length > 2 && (part[0] === '*' || part[0] === '_') && part[part.length - 1] === part[0]) {
    return { kind: 'em', content: part.slice(1, -1) };
  }
  return { kind: 'text', content: part };
}

export function renderInlineMarkdown(text: string): React.ReactNode[] {
  return flattenMarkdownBlocks(text)
    .split(INLINE)
    .map((part, i) => {
      if (!part) return null;
      // split() with a capture group: odd indices are the matched markers.
      const { kind, content } = i % 2 === 1 ? classifyInlineFragment(part) : { kind: 'text', content: part };
      switch (kind) {
        case 'code':
          return (
            <code key={i} className="px-1 rounded bg-gray-100 text-[0.9em] font-mono">
              {content}
            </code>
          );
        case 'strong':
          return <strong key={i}>{content}</strong>;
        case 'em':
          return <em key={i}>{content}</em>;
        default:
          return <React.Fragment key={i}>{content}</React.Fragment>;
      }
    });
}

/**
 * Plain-text variant for places that only accept a string (title tooltips,
 * select labels): block syntax is flattened and matched inline markers (code,
 * bold, italic) are unwrapped. Unmatched markers and other syntax stay as is
 * (EXAMCRAFT-327).
 */
export function markdownToPlainText(text: string): string {
  return flattenMarkdownBlocks(text)
    .split(INLINE)
    .map((part, i) => (i % 2 === 1 ? classifyInlineFragment(part).content : part))
    .join('');
}
