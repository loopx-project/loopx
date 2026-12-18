import {
  FEISHU_CARD_MAX_BYTES,
  FEISHU_CARD_MAX_COMPONENTS,
  cardByteLength,
  clipOneLine,
  closeOpenFence,
  countCardComponents,
  maskFeishuEmails,
  openFenceAt,
} from './lark-foundation/card-kit.js';
import type { PushKind } from './push.js';

/**
 * The Feishu Card 2.0 layout for one push notification, layered directly on top of the unified
 * `lark-foundation/card-kit` 28 KB / 200-component budget, blockquote-aware code-fence closure,
 * and linear-time 230028 email redaction primitives.
 */

export const CARD_BUDGET = FEISHU_CARD_MAX_BYTES;
export const LEAD_CHARS = 300;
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
export const colorOf = (kind: PushKind): CardColor => colors[kind];
export function digestColor(kinds: readonly PushKind[]): CardColor {
  if (kinds.includes('failure')) return 'red';
  if (kinds.some(kind => colors[kind] === 'orange')) return 'orange';
  return kinds.length > 0 && kinds.every(kind => colors[kind] === 'green') ? 'green' : 'blue';
}

export const redactEmails = maskFeishuEmails;
export const oneLine = (text: string, max = LINE_CHARS): string => clipOneLine(text, max);

export function leadOf(text: string, max = LEAD_CHARS): string {
  const value = text.replace(/\r\n?/g, '\n').trim();
  const chars = [...value];
  if (chars.length <= max) return closeOpenFence(value, true);
  const fits = chars.slice(0, max).join('');
  const lineEnd = fits.lastIndexOf('\n');
  let whole = lineEnd > 0, cut = whole ? lineEnd : chars.slice(0, max - 1).join('').length;
  const open = openFenceAt(value, cut);
  if (open) { cut = open.at; whole = true; }
  if (cut <= 0) return '';
  return closeOpenFence(value.slice(0, cut).trimEnd() + (whole ? '' : '…'), true);
}

export function clipDetail(text: string, max = Number.POSITIVE_INFINITY): string {
  const value = text.replace(/\r\n?/g, '\n').trim();
  const chars = [...value];
  if (chars.length <= max) return closeOpenFence(value, true);
  const fits = chars.slice(0, max).join('');
  const lineEnd = fits.lastIndexOf('\n');
  let cut = lineEnd > 0 ? lineEnd : fits.length;
  const open = openFenceAt(value, cut);
  if (open && open.at === 0) return `${value.slice(0, cut).trimEnd()}\n${open.mark}\n\n${CUT}`;
  if (open) cut = open.at;
  if (cut <= 0) return CUT;
  return `${value.slice(0, cut).trimEnd()}\n\n${CUT}`;
}

export interface PushCardInput {
  kind: PushKind | 'digest';
  tag: string;
  color?: CardColor;
  title: string;
  subtitle?: string;
  text?: string;
  lines?: string[];
  omitted?: number;
  url?: string;
  urlLabel?: string;
}
export type CardStage = 'full' | 'trimmed' | 'summary' | 'minimal';
export interface BuiltCard { card: Record<string, unknown>; stage: CardStage; bytes: number }

const plain = (content: string) => ({ tag: 'plain_text', content });

function linkRow(url: string, label: string) {
  return {
    tag: 'column_set', flex_mode: 'flow', horizontal_spacing: '8px',
    columns: [{ tag: 'column', width: 'auto', elements: [{
      tag: 'button', text: plain(label), type: 'default',
      behaviors: [{ type: 'open_url', default_url: url, pc_url: url, android_url: url, ios_url: url }],
    }] }],
  };
}

interface Shape { stage: CardStage; detail: number | null; lines: number; lineChars: number; lead: boolean; link: boolean; subtitle: boolean }
const WHOLE = { lines: Number.POSITIVE_INFINITY, lineChars: LINE_CHARS, lead: true, link: true, subtitle: true };
const MINIMAL: Shape = { stage: 'minimal', detail: null, ...WHOLE };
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

export function buildPushCard(input: PushCardInput, budget = CARD_BUDGET): BuiltCard {
  const color = input.color ?? (input.kind === 'digest' ? 'blue' : colorOf(input.kind));
  const title = oneLine(redactEmails(input.title), TITLE_CHARS), tag = oneLine(redactEmails(input.tag), TAG_CHARS);
  const subtitle = input.subtitle ? oneLine(redactEmails(input.subtitle)) : '';
  const url = input.url ? redactEmails(input.url) : '';
  const text = input.text?.trim() ? redactEmails(input.text) : '';
  const folded = [...text.replace(/\r\n?/g, '\n').trim()].length > LEAD_CHARS ? text : '';
  const rows = input.lines ?? [];
  const lead = text ? leadOf(text) : '';
  const layout = (shape: Shape): { card: Record<string, unknown>; elements: unknown[] } => {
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
      elements,
      card: {
        schema: '2.0',
        config: { summary: { content: `${tag} · ${title}` } },
        header: {
          title: plain(title),
          ...(shape.subtitle && subtitle ? { subtitle: plain(subtitle) } : {}),
          template: color,
          text_tag_list: [{ tag: 'text_tag', text: plain(tag), color }],
        },
        body: { direction: 'vertical', padding: '12px 12px 12px 12px', vertical_spacing: '8px', elements },
      },
    };
  };
  for (const shape of SHAPES) {
    const { card, elements } = layout(shape);
    const bytes = cardByteLength(card);
    if (bytes <= budget && countCardComponents(elements) <= FEISHU_CARD_MAX_COMPONENTS) {
      return { card, stage: shape.stage, bytes };
    }
  }
  const header = (name: string): Record<string, unknown> => ({
    schema: '2.0',
    header: { title: plain(name), template: color },
    body: { direction: 'vertical', padding: '12px 12px 12px 12px', vertical_spacing: '8px', elements: [] },
  });
  let name = '';
  for (const char of title) {
    if (cardByteLength(header(name + char)) > budget) break;
    name += char;
  }
  const card = header(name);
  return { card, stage: 'minimal', bytes: cardByteLength(card) };
}
