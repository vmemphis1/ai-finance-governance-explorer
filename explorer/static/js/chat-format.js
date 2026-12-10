/** Pure formatting and safe markdown/citation parsing for the AI chat view.
 *
 * Kept DOM-free so both the browser UI and Node.js unit tests execute the exact
 * same parser without ever injecting raw HTML strings.
 */

const INLINE_PATTERN = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*\n]+\*|_[^_\n]+_|\[\d+(?:\s*,\s*\d+)*\]|\[\?\])/g;

/** Marker the server puts after a cited statement that no retrieved passage supports. */
export const UNVERIFIED_MARK = '[?]';

/** Parse inline emphasis, code spans, `[n]` / `[1, 2]` citations, and `[?]` unverified markers. */
export function parseInline(text) {
  const value = String(text ?? '');
  if (!value) return [];
  const tokens = [];
  let cursor = 0;
  for (const match of value.matchAll(INLINE_PATTERN)) {
    const start = match.index ?? 0;
    if (start > cursor) {
      tokens.push({ type: 'text', value: value.slice(cursor, start) });
    }
    const raw = match[0];
    if (raw.startsWith('**') && raw.endsWith('**')) {
      tokens.push({ type: 'strong', value: raw.slice(2, -2) });
    } else if (raw.startsWith('`') && raw.endsWith('`')) {
      tokens.push({ type: 'code', value: raw.slice(1, -1) });
    } else if ((raw.startsWith('*') && raw.endsWith('*')) || (raw.startsWith('_') && raw.endsWith('_'))) {
      tokens.push({ type: 'em', value: raw.slice(1, -1) });
    } else if (raw === UNVERIFIED_MARK) {
      tokens.push({ type: 'unverified' });
    } else if (raw.startsWith('[') && raw.endsWith(']')) {
      const indices = raw.slice(1, -1).split(',').map((n) => Number(n.trim())).filter(Number.isInteger);
      for (const index of indices) {
        tokens.push({ type: 'citation', index });
      }
    }
    cursor = start + raw.length;
  }
  if (cursor < value.length) {
    tokens.push({ type: 'text', value: value.slice(cursor) });
  }
  return tokens;
}

/** Parse a markdown answer string into structured paragraphs, headings, and lists. */
export function parseAnswerBlocks(markdown) {
  const lines = String(markdown ?? '').replace(/\r\n?/g, '\n').split('\n');
  const blocks = [];
  let listItems = null;
  let paragraph = [];

  const flushParagraph = () => {
    if (!paragraph.length) return;
    blocks.push({ type: 'paragraph', tokens: parseInline(paragraph.join(' ')) });
    paragraph = [];
  };

  const flushList = () => {
    if (!listItems) return;
    blocks.push({ type: 'list', items: listItems });
    listItems = null;
  };

  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) {
      flushParagraph();
      flushList();
      continue;
    }
    const heading = line.match(/^#{1,3}\s+(.*)$/);
    if (heading) {
      flushParagraph();
      flushList();
      blocks.push({ type: 'heading', tokens: parseInline(heading[1]) });
      continue;
    }
    const bullet = line.match(/^(?:[-*•]|\d+\.)\s+(.*)$/);
    if (bullet) {
      flushParagraph();
      if (!listItems) listItems = [];
      listItems.push(parseInline(bullet[1]));
      continue;
    }
    if (line.startsWith('> ')) {
      flushParagraph();
      flushList();
      blocks.push({ type: 'quote', tokens: parseInline(line.slice(2)) });
      continue;
    }
    flushList();
    paragraph.push(line);
  }
  flushParagraph();
  flushList();
  return blocks;
}

/** Build a compact inline citation pill label that surfaces the exact page number. */
export function formatCitationBadge(citation) {
  if (!citation) return '';
  const idx = citation.index;
  if (Number.isInteger(citation.pdfPage) && citation.pdfPage > 0) {
    return `${idx} · p. ${citation.pdfPage}`;
  }
  const ref = (citation.pageReference || '').trim();
  const pageNum = ref.match(/\bpage\s+(\d+)/i);
  if (pageNum) {
    return `${idx} · p. ${pageNum[1]}`;
  }
  if (citation.sectionReference) {
    const sec = citation.sectionReference.length > 22
      ? `${citation.sectionReference.slice(0, 21)}…`
      : citation.sectionReference;
    return `${idx} · §${sec}`;
  }
  return `${idx} · source`;
}

/** Build the action button label for opening the highlighted cited page. */
export function openPageLabel(citation) {
  if (!citation) return 'Open highlighted source';
  if (Number.isInteger(citation.pdfPage) && citation.pdfPage > 0) {
    return `Open highlighted page ${citation.pdfPage}`;
  }
  const ref = (citation.pageReference || '').trim();
  if (ref && ref.toLowerCase() !== 'not paginated') {
    return `Open highlighted ${ref}`;
  }
  return 'Open highlighted passage';
}
