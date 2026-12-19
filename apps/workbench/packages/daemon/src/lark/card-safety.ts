import { maskSecrets as maskFeishuSecrets } from '../mask-secrets.js';

/** Hard byte budget under Feishu's ~30 KB Card 2.0 interactive card limit. */
export const FEISHU_CARD_MAX_BYTES = 28 * 1024;
/** Hard component count cap enforced by Feishu Card 2.0. */
export const FEISHU_CARD_MAX_COMPONENTS = 200;
/** Default lead excerpt length in Unicode code points. */
export const DEFAULT_LEAD_CHARS = 300;
const DEFAULT_CUT = '…（已截断，完整内容请在 LoopX 查看）';

// Linear-time email regex: lookbehind prevents failed matches from restarting inside the same
// local-part character run, eliminating quadratic backtracking on adversarial inputs.
const EMAIL_RE = /(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}/g;

/** Proactively masks email addresses so Feishu content audit (230028 EMAIL_ADDRESS) does not reject cards. */
export function maskFeishuEmails(text: string): string {
  if (!text || !text.includes('@')) return text;
  return text.replace(EMAIL_RE, '[email]');
}

export { maskFeishuSecrets };

export interface OpenFenceInfo {
  /** UTF-16 character offset where the opening fence line begins. */
  at: number;
  /** Closing fence line, including any nested blockquote prefix (e.g. ```` ``` ```` or ```` > > ``` ````). */
  mark: string;
  /** Fence character used to open the block. */
  char: '`' | '~';
  /** Number of fence characters in the opening run. */
  length: number;
  /** Number of enclosing blockquote `>` levels. */
  quoteDepth: number;
  /** Raw blockquote prefix to preserve when closing the fence. */
  quotePrefix: string;
}

const SINGLE_QUOTE_RE = /^ {0,3}> ?/;
const QUOTE_PREFIX_RE = /^(?: {0,3}> ?)+/;
const FENCE_RE = /^ {0,3}(`{3,}|~{3,})(.*)$/;

function stripQuotes(line: string, count: number): string | null {
  let rest = line;
  for (let i = 0; i < count; i++) {
    const match = SINGLE_QUOTE_RE.exec(rest);
    if (!match) return null;
    rest = rest.slice(match[0].length);
  }
  return rest;
}

function tryOpenFence(line: string, at: number): OpenFenceInfo | null {
  const quoteMatch = QUOTE_PREFIX_RE.exec(line);
  const quotePrefix = quoteMatch ? quoteMatch[0] : '';
  const quoteDepth = quotePrefix ? (quotePrefix.match(/>/g) ?? []).length : 0;
  const body = quotePrefix ? line.slice(quotePrefix.length) : line;
  const fence = FENCE_RE.exec(body);
  if (!fence) return null;
  const run = fence[1];
  const rest = fence[2];
  const char = run[0] as '`' | '~';
  // Backtick info strings cannot contain backticks (so ```inline``` at line start is inline code, not a fence).
  if (char === '`' && rest.includes('`')) return null;
  return {
    at,
    mark: `${quotePrefix}${char.repeat(run.length)}`,
    char,
    length: run.length,
    quoteDepth,
    quotePrefix,
  };
}

/**
 * Quote-aware fenced code block scanner: returns the fenced block still open at `cut`,
 * or `null` when `cut` falls outside every block. Handles nested `>` blockquote prefixes.
 */
export function openFence(text: string, cut = text.length): OpenFenceInfo | null {
  let open: OpenFenceInfo | null = null;
  let at = 0;
  for (const line of text.split('\n')) {
    if (at >= cut) break;
    if (open) {
      const inner = open.quoteDepth > 0 ? stripQuotes(line, open.quoteDepth) : line;
      if (inner === null) {
        // Leaving the enclosing blockquote closes the fence implicitly; check if this line opens a new fence.
        open = tryOpenFence(line, at);
      } else {
        const fence = FENCE_RE.exec(inner);
        if (fence && fence[1][0] === open.char && fence[1].length >= open.length && !fence[2].trim()) {
          open = null;
        }
      }
    } else {
      open = tryOpenFence(line, at);
    }
    at += line.length + 1;
  }
  return open;
}

/** Appends the matching closing fence (with its blockquote prefix, if any) when a block is still open. */
export function closeFences(text: string): string {
  const open = openFence(text, text.length);
  return open ? `${text}\n${open.mark}\n` : text;
}

/**
 * The opening of `text` for the top of a card: at most `max` characters, ending on a line
 * boundary where possible, and never splitting inside a fenced block (including quoted fences).
 */
export function leadOf(text: string, max = DEFAULT_LEAD_CHARS): string {
  const value = text.replace(/\r\n?/g, '\n').trim();
  const chars = [...value];
  if (chars.length <= max) return closeFences(value);
  const fits = chars.slice(0, max).join('');
  const lineEnd = fits.lastIndexOf('\n');
  let whole = lineEnd > 0;
  let cut = whole ? lineEnd : chars.slice(0, max - 1).join('').length;
  const open = openFence(value, cut);
  if (open) {
    cut = open.at;
    whole = true;
  }
  if (cut <= 0) return '';
  return closeFences(value.slice(0, cut).trimEnd() + (whole ? '' : '…'));
}

/**
 * Shortens `text` to at most `max` characters for a folded panel while keeping whole lines
 * and closed fenced blocks (including nested blockquote fences).
 */
export function clipDetail(
  text: string,
  max = Number.POSITIVE_INFINITY,
  cutNotice = DEFAULT_CUT,
): string {
  const value = text.replace(/\r\n?/g, '\n').trim();
  const chars = [...value];
  if (chars.length <= max) return closeFences(value);
  const fits = chars.slice(0, max).join('');
  const lineEnd = fits.lastIndexOf('\n');
  let cut = lineEnd > 0 ? lineEnd : fits.length;
  const open = openFence(value, cut);
  if (open && open.at === 0) return `${value.slice(0, cut).trimEnd()}\n${open.mark}\n\n${cutNotice}`;
  if (open) cut = open.at;
  if (cut <= 0) return cutNotice;
  return `${value.slice(0, cut).trimEnd()}\n\n${cutNotice}`;
}

function countElements(elements: readonly unknown[]): number {
  let count = 0;
  for (const raw of elements) {
    if (!raw || typeof raw !== 'object') continue;
    const el = raw as Record<string, unknown>;
    count += 1;
    if (Array.isArray(el.elements)) count += countElements(el.elements);
    if (Array.isArray(el.columns)) count += countElements(el.columns);
  }
  return count;
}

/** Counts every Card 2.0 component recursively from either a card object or an elements array. */
export function countCardComponents(cardOrElements: unknown): number {
  if (Array.isArray(cardOrElements)) return countElements(cardOrElements);
  if (!cardOrElements || typeof cardOrElements !== 'object') return 0;
  const record = cardOrElements as Record<string, unknown>;
  const body = record.body;
  if (body && typeof body === 'object' && Array.isArray((body as Record<string, unknown>).elements)) {
    return countElements((body as Record<string, unknown>).elements as readonly unknown[]);
  }
  return countElements([record]);
}

/** UTF-8 serialized byte length of a Feishu Card 2.0 JSON object. */
export function cardByteLength(card: Record<string, unknown>): number {
  return Buffer.byteLength(JSON.stringify(card), 'utf8');
}

/** Verifies a Feishu Card 2.0 payload fits both the byte budget and the component count cap. */
export function cardFitsBudget(
  card: Record<string, unknown>,
  maxBytes = FEISHU_CARD_MAX_BYTES,
  maxComponents = FEISHU_CARD_MAX_COMPONENTS,
): boolean {
  return cardByteLength(card) <= maxBytes && countCardComponents(card) <= maxComponents;
}
