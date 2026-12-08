import type { PushKind } from './push.js';

/**
 * The Feishu card for one push, as plain data. Pure: the sender decides whether and how to send it.
 */

/** What one message may hold; past this Feishu refuses the card. */
export const CARD_BUDGET = 28 * 1024;
/** The opening paragraph stops here; the whole text waits folded below it. */
export const LEAD_CHARS = 300;
/** How much of the folded text is tried, from the whole of it down to a few lines. */
const DETAIL_CHARS = [Number.POSITIVE_INFINITY, 4000, 2000, 1000, 500, 250, 120];
const TITLE_CHARS = 80;
const LINE_CHARS = 120;
const CUT = '…（已截断，完整内容请在 LoopX 查看）';

export type CardColor = 'red' | 'orange' | 'blue' | 'green';
const colors: Record<PushKind, CardColor> = {
  failure: 'red',
  approval: 'orange', question: 'orange', plan: 'orange', confirmation: 'orange',
  notice: 'blue', morning: 'blue', evening: 'blue', snooze: 'blue', test: 'blue',
  scheduled: 'green',
};
/** Red for what broke, orange for what waits on the person, blue for what is worth knowing, green for what finished. */
export const colorOf = (kind: PushKind): CardColor => colors[kind];
/** A digest takes the color of its most urgent item. */
export function digestColor(kinds: readonly PushKind[]): CardColor {
  if (kinds.includes('failure')) return 'red';
  if (kinds.some(kind => colors[kind] === 'orange')) return 'orange';
  return kinds.length > 0 && kinds.every(kind => colors[kind] === 'green') ? 'green' : 'blue';
}

const EMAIL = /[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}/g;
/** Feishu refuses a message that carries an email address (error 230028). */
export const redactEmails = (text: string): string => text.includes('@') ? text.replace(EMAIL, '[email]') : text;

/** One line, no stray space. A long one ends with an ellipsis in place of its last character. */
export function oneLine(text: string, max = LINE_CHARS): string {
  const chars = [...text.replace(/\s+/g, ' ').trim()];
  return chars.length <= max ? chars.join('') : `${chars.slice(0, max - 1).join('').trimEnd()}…`;
}

// --- text that holds fenced code blocks ---

const FENCE = /^\s*(`{3,}|~{3,})/;

/** The fenced block still open at `cut`, or null when `cut` falls outside every block. `mark` is its bare fence, to close with. */
function openFence(text: string, cut: number): { at: number; mark: string } | null {
  let open: { at: number; mark: string } | null = null;
  let at = 0;
  for (const line of text.split('\n')) {
    if (at >= cut) break;
    const fence = FENCE.exec(line);
    if (fence) open = open ? null : { at, mark: fence[1][0].repeat(fence[1].length) };
    at += line.length + 1;
  }
  return open;
}
function closeFences(text: string): string {
  const open = openFence(text, text.length);
  return open ? `${text}\n${open.mark}\n` : text;
}

/**
 * The opening of `text` for the top of the card: at most `max` characters, ending where a line
 * ends, and never inside a fenced block. Text that opens with a block too long to fit has no opening.
 */
export function leadOf(text: string, max = LEAD_CHARS): string {
  const value = text.replace(/\r\n?/g, '\n').trim();
  const chars = [...value];
  if (chars.length <= max) return value;
  const fits = chars.slice(0, max).join('');
  const lineEnd = fits.lastIndexOf('\n');
  let whole = lineEnd > 0, cut = whole ? lineEnd : chars.slice(0, max - 1).join('').length;
  const open = openFence(value, cut);
  if (open) { cut = open.at; whole = true; }
  if (cut <= 0) return '';
  return value.slice(0, cut).trimEnd() + (whole ? '' : '…');
}

/**
 * `text` shortened to at most `max` characters for the folded panel. Whole lines are kept and
 * every fenced block stays closed: one that would be cut is left out whole, unless the text opens
 * with it, which is then cut short and closed.
 */
export function clipDetail(text: string, max = Number.POSITIVE_INFINITY): string {
  const value = text.replace(/\r\n?/g, '\n').trim();
  const chars = [...value];
  if (chars.length <= max) return closeFences(value);
  const fits = chars.slice(0, max).join('');
  const lineEnd = fits.lastIndexOf('\n');
  let cut = lineEnd > 0 ? lineEnd : fits.length;
  const open = openFence(value, cut);
  if (open && open.at === 0) return `${value.slice(0, cut).trimEnd()}\n${open.mark}\n\n${CUT}`;
  if (open) cut = open.at;
  if (cut <= 0) return CUT;
  return `${value.slice(0, cut).trimEnd()}\n\n${CUT}`;
}

// --- the card ---

export interface PushCardInput {
  kind: PushKind | 'digest';
  /** What this is, in a word or two: the status shown on the card, such as 等你批准. */
  tag: string;
  color?: CardColor;
  title: string;
  /** Who and when, as one line under the title. */
  subtitle?: string;
  /** What the agent wrote: its opening shows, the whole of it folds away. */
  text?: string;
  /** One line per item of a digest, oldest first. */
  lines?: string[];
  /** How many items `lines` leave out. */
  omitted?: number;
  url?: string;
  urlLabel?: string;
}
/** How much of the folded text the card could hold. */
export type CardStage = 'full' | 'trimmed' | 'summary' | 'minimal';
export interface BuiltCard { card: Record<string, unknown>; stage: CardStage; bytes: number }

const plain = (content: string) => ({ tag: 'plain_text', content });

/** One button that opens a page, laid out the way Card 2.0 puts a button on its own row. */
function linkRow(url: string, label: string) {
  return {
    tag: 'column_set', flex_mode: 'flow', horizontal_spacing: '8px',
    columns: [{ tag: 'column', width: 'auto', elements: [{
      tag: 'button', text: plain(label), type: 'default',
      behaviors: [{ type: 'open_url', default_url: url, pc_url: url, android_url: url, ios_url: url }],
    }] }],
  };
}

/**
 * The card that fits `budget` bytes, whole where it can be: folded text entire, then shorter, then
 * gone, and finally only the title. The same input always gives the same card.
 */
export function buildPushCard(input: PushCardInput, budget = CARD_BUDGET): BuiltCard {
  const color = input.color ?? (input.kind === 'digest' ? 'blue' : colorOf(input.kind));
  const title = oneLine(redactEmails(input.title), TITLE_CHARS);
  const text = input.text?.trim() ? redactEmails(input.text) : '';
  // Short text is all opening; only what does not fit up top is folded away below.
  const folded = [...text.replace(/\r\n?/g, '\n').trim()].length > LEAD_CHARS ? text : '';
  const lines = (input.lines ?? []).map(line => `- ${oneLine(redactEmails(line))}`);
  if (input.omitted) lines.push(`- 另有 ${input.omitted} 条`);
  const lead = text ? leadOf(text) : '';
  const layout = (folded: string | null, whole: boolean): Record<string, unknown> => {
    const elements: unknown[] = [];
    if (lines.length) elements.push({ tag: 'markdown', content: lines.join('\n') });
    if (lead) elements.push({ tag: 'markdown', content: lead });
    if (folded !== null) elements.push({
      tag: 'collapsible_panel', expanded: false,
      header: { title: { tag: 'markdown', content: '完整内容' } },
      border: { color: 'grey', corner_radius: '6px' }, vertical_spacing: '8px', padding: '8px 12px 8px 12px',
      elements: [{ tag: 'markdown', content: folded }],
    });
    if (input.url) elements.push(linkRow(input.url, input.urlLabel ?? '打开'));
    return {
      schema: '2.0',
      config: { summary: { content: `${input.tag} · ${title}` } },
      header: {
        title: plain(title),
        ...(whole && input.subtitle ? { subtitle: plain(oneLine(redactEmails(input.subtitle))) } : {}),
        template: color,
        text_tag_list: [{ tag: 'text_tag', text: plain(input.tag), color }],
      },
      body: { direction: 'vertical', padding: '12px 12px 12px 12px', vertical_spacing: '8px', elements },
    };
  };
  const sized = (card: Record<string, unknown>, stage: CardStage): BuiltCard | null => {
    const bytes = Buffer.byteLength(JSON.stringify(card));
    return bytes <= budget ? { card, stage, bytes } : null;
  };
  for (const cap of DETAIL_CHARS) {
    const built = sized(layout(folded ? clipDetail(folded, cap) : null, true), cap === Number.POSITIVE_INFINITY ? 'full' : 'trimmed');
    if (built) return built;
  }
  return sized(layout(null, true), 'summary') ?? sized(layout(null, false), 'minimal')!;
}
