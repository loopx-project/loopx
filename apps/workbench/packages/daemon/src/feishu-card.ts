import type { PushKind } from './push.js';
import {
  FEISHU_CARD_MAX_BYTES,
  FEISHU_CARD_MAX_COMPONENTS,
  cardFitsBudget,
  clipDetail as clipCardDetail,
  leadOf as leadOfCard,
  maskFeishuEmails,
} from './lark/card-safety.js';

/**
 * The Feishu card for one push, as plain data. Pure: the sender decides whether and how to send it.
 */

/** What one message may hold; past this Feishu refuses the card. */
export const CARD_BUDGET = FEISHU_CARD_MAX_BYTES;
/** The opening paragraph stops here; the whole text waits folded below it. */
export const LEAD_CHARS = 300;
/** How much of the folded text is tried, from the whole of it down to a few lines. */
const DETAIL_CHARS = [Number.POSITIVE_INFINITY, 4000, 2000, 1000, 500, 250, 120];
const TITLE_CHARS = 80, TAG_CHARS = 40;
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

/** Feishu refuses a message that carries an email address (error 230028). */
export const redactEmails = maskFeishuEmails;

/** One line, no stray space. A long one ends with an ellipsis in place of its last character. */
export function oneLine(text: string, max = LINE_CHARS): string {
  const chars = [...text.replace(/\s+/g, ' ').trim()];
  return chars.length <= max ? chars.join('') : `${chars.slice(0, max - 1).join('').trimEnd()}…`;
}

// Quote-aware fence scanning and closing live in the shared, zero-I/O card safety core.

/**
 * The opening of `text` for the top of the card: at most `max` characters, ending where a line
 * ends, and never inside a fenced block. Text that opens with a block too long to fit has no opening.
 * A block still open where the opening ends is closed.
 */
export function leadOf(text: string, max = LEAD_CHARS): string {
  return leadOfCard(text, max);
}

/**
 * `text` shortened to at most `max` characters for the folded panel. Whole lines are kept and
 * every fenced block stays closed: one that would be cut is left out whole, unless the text opens
 * with it, which is then cut short and closed.
 */
export function clipDetail(text: string, max = Number.POSITIVE_INFINITY): string {
  return clipCardDetail(text, max, CUT);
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
/** How much a card gave up: nothing (`full`), some of the folded text (`trimmed`), the folded text (`summary`), then also lines, opening, link or subtitle (`minimal`). */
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

/** One card of the ladder down from the whole one: what it still holds. */
interface Shape { stage: CardStage; detail: number | null; lines: number; lineChars: number; lead: boolean; link: boolean; subtitle: boolean }
const WHOLE = { lines: Number.POSITIVE_INFINITY, lineChars: LINE_CHARS, lead: true, link: true, subtitle: true };
const MINIMAL: Shape = { stage: 'minimal', detail: null, ...WHOLE };
/**
 * Every card from the whole one down; the first that fits is the one to send. The folded text goes
 * first. Then, each step keeping what the one before gave up: the digest lines, fewer and shorter,
 * the opening, the link and the subtitle.
 */
const SHAPES: readonly Shape[] = [
  ...DETAIL_CHARS.map((detail, index): Shape => ({ stage: index ? 'trimmed' : 'full', detail, ...WHOLE })),
  { stage: 'summary', detail: null, ...WHOLE },
  { ...MINIMAL, lines: 20 }, { ...MINIMAL, lines: 8 }, { ...MINIMAL, lines: 4 },
  { ...MINIMAL, lines: 4, lineChars: 60 }, { ...MINIMAL, lines: 4, lineChars: 30 },
  { ...MINIMAL, lines: 0 },
  { ...MINIMAL, lines: 0, lead: false },
  { ...MINIMAL, lines: 0, lead: false, link: false },
  { ...MINIMAL, lines: 0, lead: false, link: false, subtitle: false },
];

/**
 * The card that fits `budget` bytes, keeping what it can and giving up in this order: the folded
 * text, whole, then shorter, then gone; the digest lines, fewer and then shorter; the opening; the
 * link; the subtitle. A budget too small for even the last of these gets the header alone, its title
 * cut to what is left. The same input always gives the same card, and there always is one.
 */
export function buildPushCard(input: PushCardInput, budget = CARD_BUDGET): BuiltCard {
  const color = input.color ?? (input.kind === 'digest' ? 'blue' : colorOf(input.kind));
  const title = oneLine(redactEmails(input.title), TITLE_CHARS), tag = oneLine(redactEmails(input.tag), TAG_CHARS);
  const subtitle = input.subtitle ? oneLine(redactEmails(input.subtitle)) : '';
  const url = input.url ? redactEmails(input.url) : '';
  const text = input.text?.trim() ? redactEmails(input.text) : '';
  // Short text is all opening; only what does not fit up top is folded away below.
  const folded = [...text.replace(/\r\n?/g, '\n').trim()].length > LEAD_CHARS ? text : '';
  const rows = input.lines ?? [];
  const lead = text ? leadOf(text) : '';
  const layout = (shape: Shape): Record<string, unknown> => {
    // The newest lines stay. Those before them are counted in the last line.
    const shown = shape.lines ? rows.slice(-shape.lines) : [];
    const hidden = (input.omitted ?? 0) + rows.length - shown.length;
    const lines = [...shown.map(line => `- ${oneLine(line, shape.lineChars)}`), ...(hidden ? [`- 另有 ${hidden} 条`] : [])];
    const elements: unknown[] = [];
    if (lines.length) elements.push({ tag: 'markdown', content: lines.join('\n') });
    if (shape.lead && lead) elements.push({ tag: 'markdown', content: lead });
    if (folded && shape.detail !== null) elements.push({
      tag: 'collapsible_panel', expanded: false,
      header: { title: { tag: 'markdown', content: '完整内容' } },
      border: { color: 'grey', corner_radius: '6px' }, vertical_spacing: '8px', padding: '8px 12px 8px 12px',
      elements: [{ tag: 'markdown', content: clipDetail(folded, shape.detail) }],
    });
    if (shape.link && url) elements.push(linkRow(url, oneLine(input.urlLabel ?? '打开')));
    return {
      schema: '2.0',
      config: { summary: { content: `${tag} · ${title}` } },
      header: {
        title: plain(title),
        ...(shape.subtitle && subtitle ? { subtitle: plain(subtitle) } : {}),
        template: color,
        text_tag_list: [{ tag: 'text_tag', text: plain(tag), color }],
      },
      body: { direction: 'vertical', padding: '12px 12px 12px 12px', vertical_spacing: '8px', elements },
    };
  };
  for (const shape of SHAPES) {
    const card = layout(shape), bytes = Buffer.byteLength(JSON.stringify(card));
    if (cardFitsBudget(card, budget, FEISHU_CARD_MAX_COMPONENTS)) return { card, stage: shape.stage, bytes };
  }
  // A budget under every card of the ladder: the header alone, and of its title as much as is left.
  const header = (name: string): Record<string, unknown> => ({ schema: '2.0', header: { title: plain(name), template: color },
    body: { direction: 'vertical', padding: '12px 12px 12px 12px', vertical_spacing: '8px', elements: [] } });
  let name = '';
  for (const char of title) {
    if (Buffer.byteLength(JSON.stringify(header(name + char))) > budget) break;
    name += char;
  }
  const card = header(name);
  return { card, stage: 'minimal', bytes: Buffer.byteLength(JSON.stringify(card)) };
}
