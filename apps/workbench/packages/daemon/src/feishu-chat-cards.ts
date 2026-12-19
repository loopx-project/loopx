import { maskSecrets as maskFeishuSecrets } from './mask-secrets.js';
import { mergeQuestionCompanions } from './adapters/questions.js';
import type { PermissionOption, UserQuestion } from './adapters/types.js';
// Adaptive Card 2.0 layout primitives from vendored agent-lark-ui@0.7.0
// (https://github.com/JustinIanAI/agent-lark-ui). See vendor/agent-lark-ui/package.json.
import {
  renderTableElements,
  resolveButtonLayoutMode,
  type TableColumnSpec,
} from './vendor/agent-lark-ui/index.mjs';

/** Hard byte budget under Feishu's ~30 KB interactive card limit. */
export const FEISHU_CARD_MAX_BYTES = 28 * 1024;
/** Hard component count cap enforced by Feishu Card 2.0. */
export const FEISHU_CARD_MAX_COMPONENTS = 200;
const FALLBACK_MARKDOWN_MAX_CHARS = 20_000;
const HEADER_TITLE_MAX_CHARS = 40;
const LEAD_ANSWER_THRESHOLD = 2_400;
const LEAD_ANSWER_MAX_CHARS = 1_200;
const DEGRADE_PANEL_CAPS = [16_000, 10_000, 6_000, 3_000, 1_500, 800, 400] as const;

export type FeishuCardLevel = 'working' | 'info' | 'action' | 'error' | 'done' | 'neutral';

export type FeishuHeaderTemplate = 'blue' | 'orange' | 'red' | 'green' | 'grey' | 'default';

export interface FeishuCardPayload {
  schema: '2.0';
  config: {
    update_multi: true;
    width_mode: 'default';
    summary?: { content: string };
  };
  header?: {
    title: { tag: 'plain_text'; content: string };
    subtitle?: { tag: 'plain_text'; content: string };
    template: FeishuHeaderTemplate;
    text_tag_list?: Array<{
      tag: 'text_tag';
      text: { tag: 'plain_text'; content: string };
      color: string;
    }>;
  };
  body: {
    direction: 'vertical';
    padding: string;
    vertical_spacing: string;
    elements: Array<Record<string, unknown>>;
  };
}

export interface RenderedFeishuCard {
  card: FeishuCardPayload;
  cardJson: string;
  fallbackMarkdown: string;
  /** Degradation tier used to stay within the 28 KB / 200-component budget (0 = full, 1 = shrunk, 2 = summary+link, 3 = minimal). */
  tier: 0 | 1 | 2 | 3;
}

// Linear in the input. The look-behind stops a failed match from restarting inside the same run of
// address characters; without it a long run that never completes an address costs quadratic time,
// and the daemon masks on its event thread.
const EMAIL_RE = /(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}/g;
const SENSITIVE_KEY_RE = /(?:token|secret|password|passwd|api[_-]?key|authorization|cookie|credential|private[_-]?key|access[_-]?key)/i;
const SAFE_URL_RE = /^https?:\/\/[^\s"'<>]+$/i;
const REDACTED = '[redacted]';
/** Proactively masks email addresses so Feishu content audit (230028 EMAIL_ADDRESS) does not reject cards. */
export function maskFeishuEmails(text: string): string {
  if (!text || !text.includes('@')) return text;
  return text.replace(EMAIL_RE, '[email]');
}

export { maskFeishuSecrets };

function headerTemplateFor(level: FeishuCardLevel): FeishuHeaderTemplate {
  switch (level) {
    case 'working':
    case 'info':
      return 'blue';
    case 'action':
      return 'orange';
    case 'error':
      return 'red';
    case 'done':
      return 'green';
    case 'neutral':
      return 'grey';
  }
}

function tagColorFor(level: FeishuCardLevel): string {
  switch (level) {
    case 'working':
    case 'info':
      return 'blue';
    case 'action':
      return 'orange';
    case 'error':
      return 'red';
    case 'done':
      return 'green';
    case 'neutral':
      return 'neutral';
  }
}

export function oneLine(text: string): string {
  return text.replace(/\s+/g, ' ').trim();
}

export function clipRunes(text: string, max: number, suffix = '…'): string {
  if (max <= 0) return '';
  const runes = [...text];
  if (runes.length <= max) return text;
  const suffixRunes = [...suffix];
  const keep = Math.max(0, max - suffixRunes.length);
  return runes.slice(0, keep).join('') + suffix;
}

export function clipCardTitle(title: string, fallback = 'LoopX'): string {
  const cleaned = oneLine(maskFeishuEmails(title || fallback)) || fallback;
  return clipRunes(cleaned, HEADER_TITLE_MAX_CHARS);
}

export function formatDurationZh(ms: number): string {
  const seconds = Math.max(0, Math.round(ms / 1000));
  if (seconds < 60) return `${seconds} 秒`;
  const minutes = Math.floor(seconds / 60);
  const rem = seconds % 60;
  if (minutes < 60) return rem > 0 ? `${minutes} 分 ${rem} 秒` : `${minutes} 分钟`;
  const hours = Math.floor(minutes / 60);
  const remMin = minutes % 60;
  return remMin > 0 ? `${hours} 小时 ${remMin} 分` : `${hours} 小时`;
}

function safeUrl(url?: string): string | null {
  if (!url) return null;
  const trimmed = url.trim();
  return SAFE_URL_RE.test(trimmed) ? trimmed : null;
}

/** Tracks fenced code block state across lines so splits never leave an unclosed fence. */
interface FenceState {
  char: '`' | '~';
  len: number;
  header: string;
  /** The fence sits inside a block quote and closes with it. */
  quoted: boolean;
}

const BLOCK_QUOTE_LINE_RE = /^ {0,3}>/;
// CommonMark: a fence opens with at most three spaces of indent, or inside a block quote after its
// marker. Four spaces make it an indented code block instead, and a backtick fence carries no backtick after it.
const FENCE_LINE_RE = /^( {0,3}> ?)? {0,3}(`{3,}|~{3,})(.*)$/;

function nextFenceState(line: string, open: FenceState | null): FenceState | null {
  // A fence opened inside a block quote ends with that block, so any line outside the quote closes it.
  if (open?.quoted && !BLOCK_QUOTE_LINE_RE.test(line)) open = null;
  const match = FENCE_LINE_RE.exec(line);
  if (!match) return open;
  const quoted = Boolean(match[1]);
  const marker = match[2];
  const rest = match[3].trim();
  const char = marker[0] as '`' | '~';
  if (!open) {
    if (char === '`' && rest.includes('`')) return open;
    return { char, len: marker.length, header: `${marker}${rest}`, quoted };
  }
  if (char === open.char && marker.length >= open.len && rest === '') {
    return null;
  }
  return open;
}

/**
 * Splits Markdown into a visible head (<= maxChars runes) and a remaining tail without breaking
 * fenced code blocks. If a split lands inside a code block, either cuts before the block or
 * cleanly closes the fence in `head` and reopens it in `tail`.
 */
export function splitMarkdownSafe(text: string, maxChars: number): { head: string; tail: string } {
  const totalRunes = [...text];
  if (totalRunes.length <= maxChars) return { head: text, tail: '' };

  const lines = text.split('\n');
  const headLines: string[] = [];
  let usedRunes = 0;
  let open: FenceState | null = null;
  let fenceStartIndex = -1;
  let splitIndex = -1;

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const lineLen = [...line].length + (headLines.length > 0 ? 1 : 0);
    if (usedRunes + lineLen > maxChars && headLines.length > 0) {
      splitIndex = i;
      break;
    }
    const prevOpen = open;
    open = nextFenceState(line, open);
    if (!prevOpen && open) fenceStartIndex = headLines.length;
    if (prevOpen && !open) fenceStartIndex = -1;
    headLines.push(line);
    usedRunes += lineLen;

    // Prefer splitting at a clean paragraph boundary once we have a substantial lead.
    if (!open && line.trim() === '' && usedRunes >= Math.floor(maxChars * 0.45) && i + 1 < lines.length) {
      splitIndex = i + 1;
      break;
    }
  }

  // Handle a single very long line exceeding maxChars.
  if (splitIndex === -1 && headLines.length === 1 && usedRunes > maxChars) {
    const first = headLines[0];
    const openFirst = nextFenceState(first, null);
    if (openFirst) {
      return { head: '', tail: text };
    }
    const runes = [...first];
    const head = runes.slice(0, maxChars).join('');
    const restOfLine = runes.slice(maxChars).join('');
    const restLines = lines.slice(1);
    const tail = [restOfLine, ...restLines].filter(Boolean).join('\n');
    return { head, tail };
  }

  if (splitIndex === -1) {
    return { head: text, tail: '' };
  }

  // If the cut landed inside a fenced code block, pull back before the fence when head still has content.
  if (open && fenceStartIndex > 0) {
    const beforeFence = headLines.slice(0, fenceStartIndex).join('\n').trimEnd();
    const fromFence = lines.slice(fenceStartIndex).join('\n').trimStart();
    if (beforeFence.length > 0) {
      return { head: beforeFence, tail: fromFence };
    }
  }

  if (open) {
    // Close the fence in `head` and open it again in `tail`, each on its own side of the block quote.
    const prefix = open.quoted ? '> ' : '';
    const fence = open.char.repeat(open.len);
    const head = [...headLines, `${prefix}${fence}`].join('\n');
    const tail = [`${prefix}${open.header}`, ...lines.slice(splitIndex)].join('\n');
    return { head, tail };
  }

  const head = headLines.join('\n').trimEnd();
  const tail = lines.slice(splitIndex).join('\n').trimStart();
  return { head, tail };
}

/** Clips Markdown cleanly to maxChars runes, closing any open code fence before appending suffix. */
export function clipMarkdownSafe(text: string, maxChars: number, suffix = '\n…'): string {
  const runes = [...text];
  if (runes.length <= maxChars) return text;
  const suffixLen = [...suffix].length + 6;
  const budget = Math.max(16, maxChars - suffixLen);
  const { head } = splitMarkdownSafe(text, budget);
  if (head) return `${head.trimEnd()}${suffix}`;
  // Fallback when text starts immediately with an oversized single line.
  let clipped = runes.slice(0, budget).join('').trimEnd();
  let open: FenceState | null = null;
  for (const line of clipped.split('\n')) open = nextFenceState(line, open);
  if (open) clipped += `\n${open.quoted ? '> ' : ''}${open.char.repeat(open.len)}`;
  return `${clipped}${suffix}`;
}

/** Splits long Markdown into code-fence-safe chunks so no single markdown block grows unbounded. */
function chunkMarkdownSafe(text: string, chunkChars: number, maxChunks: number): { chunks: string[]; clipped: boolean } {
  const chunks: string[] = [];
  let rest = text.trim();
  while (rest && chunks.length < maxChunks) {
    if ([...rest].length <= chunkChars) {
      chunks.push(rest);
      rest = '';
      break;
    }
    const { head, tail } = splitMarkdownSafe(rest, chunkChars);
    if (!head) {
      chunks.push(clipMarkdownSafe(rest, chunkChars, '…'));
      rest = '';
      return { chunks, clipped: true };
    }
    chunks.push(head);
    rest = tail.trim();
  }
  return { chunks, clipped: rest.length > 0 };
}

/** Counts every Card 2.0 component recursively (elements, columns, panels, forms). */
export function countCardComponents(elements: readonly unknown[]): number {
  let count = 0;
  for (const raw of elements) {
    if (!raw || typeof raw !== 'object') continue;
    const el = raw as Record<string, unknown>;
    count += 1;
    if (Array.isArray(el.elements)) count += countCardComponents(el.elements);
    if (Array.isArray(el.columns)) count += countCardComponents(el.columns);
  }
  return count;
}

export function cardByteLength(card: FeishuCardPayload): number {
  return Buffer.byteLength(JSON.stringify(card), 'utf8');
}

export function fitsFeishuCardBudget(card: FeishuCardPayload): boolean {
  return cardByteLength(card) <= FEISHU_CARD_MAX_BYTES
    && countCardComponents(card.body.elements) <= FEISHU_CARD_MAX_COMPONENTS;
}

function makeCard(
  title: string,
  level: FeishuCardLevel,
  elements: Array<Record<string, unknown>>,
  opts: { subtitle?: string; tag?: string; summary?: string } = {},
): FeishuCardPayload {
  const safeTitle = clipCardTitle(title);
  const safeSummary = oneLine(maskFeishuEmails(opts.summary ?? safeTitle));
  const safeSubtitle = opts.subtitle ? clipRunes(oneLine(maskFeishuEmails(opts.subtitle)), 80) : '';
  const safeTag = opts.tag ? clipRunes(oneLine(maskFeishuEmails(opts.tag)), 20) : '';
  return {
    schema: '2.0',
    config: {
      update_multi: true,
      width_mode: 'default',
      ...(safeSummary ? { summary: { content: clipRunes(safeSummary, 100) } } : {}),
    },
    header: {
      title: { tag: 'plain_text', content: safeTitle },
      ...(safeSubtitle ? { subtitle: { tag: 'plain_text', content: safeSubtitle } } : {}),
      template: headerTemplateFor(level),
      ...(safeTag ? { text_tag_list: [{ tag: 'text_tag', text: { tag: 'plain_text', content: safeTag }, color: tagColorFor(level) }] } : {}),
    },
    body: {
      direction: 'vertical',
      padding: '12px 12px 12px 12px',
      vertical_spacing: '8px',
      elements,
    },
  };
}

function mdElement(content: string): Record<string, unknown> {
  return { tag: 'markdown', content: maskFeishuEmails(content) };
}

function hrElement(): Record<string, unknown> {
  return { tag: 'hr' };
}

function noteElement(content: string): Record<string, unknown> {
  return { tag: 'markdown', content: `<font color='grey'>${maskFeishuEmails(content)}</font>` };
}

function callbackButton(
  label: string,
  value: Record<string, string>,
  type: 'primary_filled' | 'default' | 'danger' = 'default',
  width?: 'default' | 'fill',
): Record<string, unknown> {
  return {
    tag: 'button',
    text: { tag: 'plain_text', content: clipRunes(oneLine(maskFeishuEmails(label)), 40) },
    type,
    size: 'small',
    ...(width ? { width } : {}),
    behaviors: [{ type: 'callback', value }],
  };
}

function openUrlButton(label: string, url: string, type: 'primary_filled' | 'default' = 'default'): Record<string, unknown> {
  return {
    tag: 'button',
    text: { tag: 'plain_text', content: clipRunes(oneLine(maskFeishuEmails(label)), 40) },
    type,
    size: 'small',
    behaviors: [{ type: 'open_url', default_url: url, pc_url: url, ios_url: url, android_url: url }],
  };
}

function buttonRow(buttons: Array<Record<string, unknown>>): Record<string, unknown> | null {
  if (!buttons.length) return null;
  if (buttons.length === 1) return buttons[0];
  return {
    tag: 'column_set',
    flex_mode: 'flow',
    horizontal_align: 'left',
    horizontal_spacing: '8px',
    columns: buttons.map(btn => ({ tag: 'column', width: 'auto', vertical_align: 'center', elements: [btn] })),
  };
}

function metricColumnSet(items: ReadonlyArray<{ label: string; value: string }>): Record<string, unknown> {
  const flexMode = items.length === 2 ? 'bisect' : items.length === 3 ? 'trisect' : 'none';
  return {
    tag: 'column_set',
    flex_mode: flexMode,
    horizontal_spacing: '8px',
    columns: items.map(item => ({
      tag: 'column',
      width: 'weighted',
      weight: 1,
      vertical_align: 'top',
      elements: [mdElement(`<font color='grey'>${item.label}</font>\n**${item.value}**`)],
    })),
  };
}

function rowSplitColumnSet(leftMarkdown: string, rightElement: Record<string, unknown>): Record<string, unknown> {
  return {
    tag: 'column_set',
    flex_mode: 'none',
    horizontal_spacing: '8px',
    horizontal_align: 'left',
    columns: [
      {
        tag: 'column',
        width: 'weighted',
        weight: 4,
        vertical_align: 'center',
        elements: [mdElement(leftMarkdown)],
      },
      {
        tag: 'column',
        width: 'auto',
        vertical_align: 'center',
        elements: [rightElement],
      },
    ],
  };
}

interface AdaptiveActionOption {
  label: string;
  description?: string;
  value: Record<string, string>;
  type: 'primary_filled' | 'default' | 'danger';
  rowSplitButtonLabel?: string;
}

const ROW_SPLIT_INDEX_LABELS = ['①', '②', '③', '④', '⑤', '⑥'] as const;

/**
 * Renders action buttons using agent-lark-ui's 3-tier Desktop + Mobile adaptive layout
 * (`horizontal` | `vertical` | `row_split`) while emitting LoopX's native callback values directly.
 */
function adaptiveActionButtons(options: readonly AdaptiveActionOption[]): Array<Record<string, unknown>> {
  if (options.length === 0) return [];
  const mode = resolveButtonLayoutMode(
    options.map(opt => ({ label: opt.label, description: opt.description })),
  );
  if (mode === 'horizontal') {
    const row = buttonRow(options.map(opt => callbackButton(opt.label, opt.value, opt.type, 'default')));
    return row ? [row] : [];
  }
  if (mode === 'vertical') {
    return options.map(opt => callbackButton(opt.label, opt.value, opt.type, 'fill'));
  }
  // Pattern A1 row_split: multi-line left description + compact right button, separated by native hr.
  const elements: Array<Record<string, unknown>> = [];
  options.forEach((opt, idx) => {
    const num = ROW_SPLIT_INDEX_LABELS[idx] ?? String(idx + 1);
    const safeLabel = clipRunes(oneLine(maskFeishuEmails(opt.label)), 80);
    const safeDesc = opt.description ? clipRunes(oneLine(maskFeishuEmails(opt.description)), 160) : '';
    const leftMd = safeDesc
      ? `**${num} ${safeLabel}**\n<font color='grey'>${safeDesc}</font>`
      : `**${num}** ${safeLabel}`;
    const btnLabel = opt.rowSplitButtonLabel ?? `选 ${num}`;
    elements.push(hrElement());
    elements.push(rowSplitColumnSet(leftMd, callbackButton(btnLabel, opt.value, opt.type, 'default')));
  });
  return elements;
}

const TABLE_CONTROL_CHAR_RE = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f]/g;
const HR_LINE_RE = /^\s*(?:---+|\*\*\*+|___+)\s*$/;

function parseGfmPipeRow(line: string): string[] | null {
  if (!line.includes('|')) return null;
  let trimmed = line.trim();
  if (!trimmed) return null;
  if (trimmed.startsWith('|')) trimmed = trimmed.slice(1);
  if (trimmed.endsWith('|') && !trimmed.endsWith('\\|')) trimmed = trimmed.slice(0, -1);
  const cells: string[] = [];
  let current = '';
  for (let i = 0; i < trimmed.length; i++) {
    const ch = trimmed[i];
    if (ch === '\\' && trimmed[i + 1] === '|') {
      current += '|';
      i += 1;
      continue;
    }
    if (ch === '|') {
      cells.push(current.trim());
      current = '';
      continue;
    }
    current += ch;
  }
  cells.push(current.trim());
  return cells.length >= 2 ? cells : null;
}

function parseGfmDelimiterRow(line: string, expectedCols: number): Array<'left' | 'center' | 'right'> | null {
  const cells = parseGfmPipeRow(line);
  if (!cells || cells.length !== expectedCols) return null;
  const aligns: Array<'left' | 'center' | 'right'> = [];
  for (const cell of cells) {
    if (!/^:?-{3,}:?$/.test(cell)) return null;
    const left = cell.startsWith(':');
    const right = cell.endsWith(':');
    aligns.push(left && right ? 'center' : right ? 'right' : 'left');
  }
  return aligns;
}

function sanitizeTableCell(text: string): string {
  return maskFeishuEmails(text).replace(TABLE_CONTROL_CHAR_RE, '').trim();
}

/**
 * Minimal-adaptation Markdown → native Card 2.0 converter.
 * Leaves ordinary Markdown (and everything inside fenced code blocks) intact as Card 2.0 `markdown`,
 * converting only GFM tables via `renderTableElements` (native `table` / `kv_cards` / `wide_fallback`)
 * and top-level horizontal rules into native `hr` elements.
 */
export function renderMarkdownElements(markdown: string): Array<Record<string, unknown>> {
  const normalized = markdown.replace(/\r\n?/g, '\n');
  const lines = normalized.split('\n');
  const elements: Array<Record<string, unknown>> = [];
  let mdBuffer: string[] = [];
  let openFence: FenceState | null = null;

  const flushMd = () => {
    const text = mdBuffer.join('\n').trim();
    mdBuffer = [];
    if (text) elements.push(mdElement(text));
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const prevFence = openFence;
    openFence = nextFenceState(line, openFence);
    if (prevFence || openFence) {
      mdBuffer.push(line);
      continue;
    }

    // Top-level horizontal rule -> native Card 2.0 hr (avoid leading/duplicate hr).
    if (HR_LINE_RE.test(line)) {
      flushMd();
      if (elements.length > 0 && elements[elements.length - 1].tag !== 'hr') {
        elements.push(hrElement());
      }
      continue;
    }

    // GFM Markdown table -> native Card 2.0 adaptive table elements.
    if (i + 2 < lines.length) {
      const headerCells = parseGfmPipeRow(line);
      const aligns = headerCells ? parseGfmDelimiterRow(lines[i + 1], headerCells.length) : null;
      if (headerCells && aligns && headerCells.some(cell => cell.trim() !== '')) {
        const bodyRows: string[][] = [];
        let j = i + 2;
        while (j < lines.length) {
          const rowLine = lines[j];
          if (!rowLine.trim() || nextFenceState(rowLine, null)) break;
          const parsedRow = parseGfmPipeRow(rowLine);
          if (!parsedRow) break;
          bodyRows.push(parsedRow);
          j += 1;
        }
        if (bodyRows.length > 0) {
          const columns: TableColumnSpec[] = headerCells.map((cell, colIdx) => ({
            name: `c${colIdx}`,
            display_name: clipRunes(oneLine(sanitizeTableCell(cell)) || `列${colIdx + 1}`, 60),
            data_type: 'text',
            horizontal_align: aligns[colIdx],
          }));
          const rows = bodyRows.map(row => {
            const record: Record<string, string> = {};
            columns.forEach((col, colIdx) => {
              record[col.name] = sanitizeTableCell(row[colIdx] ?? '');
            });
            return record;
          });
          try {
            const tableElements = renderTableElements({
              columns,
              rows,
              page_size: Math.min(10, Math.max(1, rows.length)),
              row_height: 'low',
            });
            flushMd();
            elements.push(...tableElements);
            i = j - 1;
            continue;
          } catch {
            // Fall back to plain markdown when a table violates Card 2.0 constraints.
          }
        }
      }
    }

    mdBuffer.push(line);
  }

  flushMd();
  // Drop trailing hr if nothing follows it.
  while (elements.length > 0 && elements[elements.length - 1].tag === 'hr') {
    elements.pop();
  }
  return elements.length > 0 ? elements : [mdElement(markdown)];
}

function collapsiblePanel(title: string, elements: Array<Record<string, unknown>>, expanded = false): Record<string, unknown> {
  return {
    tag: 'collapsible_panel',
    expanded,
    header: {
      title: { tag: 'plain_text', content: clipRunes(oneLine(maskFeishuEmails(title)), 60) },
    },
    border: { color: 'grey', corner_radius: '5px' },
    vertical_spacing: '8px',
    padding: '8px 12px 8px 12px',
    elements,
  };
}

function finalizeCard(card: FeishuCardPayload, fallbackMarkdown: string, tier: 0 | 1 | 2 | 3): RenderedFeishuCard {
  const maskedFallback = maskFeishuEmails(fallbackMarkdown);
  return { card, cardJson: JSON.stringify(card), fallbackMarkdown: maskedFallback, tier };
}

function boundedFallback(text: string, threadUrl?: string): string {
  const masked = maskFeishuEmails(text);
  const link = safeUrl(threadUrl) ? `\n\n打开：${safeUrl(threadUrl)}` : '';
  if (masked.length <= FALLBACK_MARKDOWN_MAX_CHARS) return masked;
  return `${clipMarkdownSafe(masked, FALLBACK_MARKDOWN_MAX_CHARS, '')}\n\n…（已截断）${link}`;
}

/** Body-text caps tried, largest first, when an interactive card must shrink its body only. */
const INTERACTIVE_BODY_CAPS: number[] = [3_000, 2_000, 1_200, 800, 500, 300, 200, 120, 80, 48];

/**
 * Strips the code-fence wrapper (and the "查看命令与参数详情：" label line) from a
 * fenced summary body so a tight budget can fall back to a compact plain-text
 * snippet of the actual command/summary text instead of an empty or
 * wrapper-only code block. Non-fenced text passes through unchanged.
 */
function stripFenceWrapper(text: string): string {
  const withoutFences = text.replace(/```/g, '');
  const firstLineEnd = withoutFences.indexOf('\n');
  const firstLine = firstLineEnd < 0 ? withoutFences : withoutFences.slice(0, firstLineEnd);
  const rest = firstLineEnd < 0 ? '' : withoutFences.slice(firstLineEnd + 1);
  // A leading "label：" line only is wrapper — drop it when the real content follows.
  const labelOnly = /^[^:\n]{1,40}：\s*$/;
  const body = labelOnly.test(firstLine) ? rest : withoutFences;
  return body.trim();
}

/**
 * Last-resort body degradation for INTERACTIVE cards (input / approval / choice).
 *
 * The body text shrinks through progressively shorter single Markdown blocks while
 * `leadElements` and `actionElements` — every choice / approval / cancel button, form and
 * their exact callback values — are copied into every candidate. A budget fallback can
 * therefore never drop the user's ability to answer, and the result is guaranteed to stay
 * within Feishu Card 2.0's byte and component budget even on extreme inputs: only the body
 * text is ever truncated, never a button.
 */
function degradeBodyKeepingActions(
  title: string,
  level: FeishuCardLevel,
  tag: string,
  summary: string,
  leadElements: Array<Record<string, unknown>>,
  bodyText: string,
  actionElements: Array<Record<string, unknown>>,
  opts: { subtitle?: string } = {},
): { card: FeishuCardPayload; tier: 2 | 3 } {
  const header = { tag, summary, ...(opts.subtitle ? { subtitle: opts.subtitle } : {}) };
  // When the body is a fenced summary, clipping the wrapper text alone drops the
  // command (the label line fits every cap while the fenced content is lost), so
  // degrade the INNER text and render it as a compact plain snippet at tight tiers.
  // Non-fenced bodies pass through unchanged — their first line is content, not a label.
  const fenced = /```/.test(bodyText);
  const innerBody = fenced ? stripFenceWrapper(bodyText) : bodyText;
  const build = (body: string, maxChars: number): FeishuCardPayload => makeCard(title, level, [
    ...leadElements,
    mdElement(clipMarkdownSafe(body, maxChars, '\n…')),
    ...actionElements,
  ], header);
  for (let i = 0; i < INTERACTIVE_BODY_CAPS.length; i += 1) {
    const cap = INTERACTIVE_BODY_CAPS[i];
    if (!fenced) {
      const candidate = build(bodyText, cap);
      if (fitsFeishuCardBudget(candidate)) {
        return { card: candidate, tier: cap >= 800 ? 2 : 3 };
      }
    } else {
      // A fenced body clipped below its own fence length keeps only the label line
      // (the code block moves to the split tail) — that candidate "fits" precisely
      // because it dropped the command, so it must never win. Accept the fenced
      // rendering only while clipping keeps the fence (or the body was never
      // clipped); tighter tiers fall through to the plain inner-text snippet.
      const fencedClip = clipMarkdownSafe(bodyText, cap, '\n…');
      // The fenced rendering is acceptable only while clipping keeps BOTH fences AND
      // the text between them — a clip that keeps the fence pair but drops the content
      // (an empty code block) must never win, no matter how small it fits.
      const fencedInner = fencedClip.replace(/^```\n?/, '').replace(/\n?```\s*…?$/, '');
      const fencedKeepsContent = [...bodyText].length <= cap || (fencedClip.includes('```') && fencedInner.trim().length > 0);
      if (fencedKeepsContent) {
        const fencedCandidate = build(bodyText, cap);
        if (fitsFeishuCardBudget(fencedCandidate)) {
          return { card: fencedCandidate, tier: cap >= 800 ? 2 : 3 };
        }
      }
      // Tight budget: strip the fence wrapper + label and show a compact plain-text
      // snippet of the actual command/summary text — never an empty or wrapper-only
      // code block. clipMarkdownSafe can still leave a lone ``` pair when the inner
      // text itself starts with a fence, so strip again after clipping.
      const plainClip = stripFenceWrapper(clipMarkdownSafe(innerBody, cap, '\n…'));
      const plainCandidate = build(plainClip || innerBody, cap);
      if (fitsFeishuCardBudget(plainCandidate)) {
        return { card: plainCandidate, tier: cap >= 800 ? 2 : 3 };
      }
    }
  }
  // Extreme inputs: halve the single body block until the budget holds, then emit the
  // smallest body that fits — never a known-too-big card. Buttons never move.
  let maxChars = INTERACTIVE_BODY_CAPS[INTERACTIVE_BODY_CAPS.length - 1];
  for (; maxChars > 0; maxChars = Math.max(0, Math.floor(maxChars / 2))) {
    const plainAt = build(innerBody, maxChars);
    if (fitsFeishuCardBudget(plainAt)) return { card: plainAt, tier: 3 };
  }
  // Plain snippet down to 16 runes; if still over budget, omit the optional body
  // altogether (lead + actions only) before giving up — never silently drop a
  // short summary that still fits as plain text.
  for (const cap of [48, 24, 16]) {
    const snippet = build(innerBody, cap);
    if (fitsFeishuCardBudget(snippet)) return { card: snippet, tier: 3 };
  }
  const noBody = makeCard(title, level, [...leadElements, ...actionElements], header);
  if (fitsFeishuCardBudget(noBody)) return { card: noBody, tier: 3 };
  return { card: build(bodyText, 16), tier: 3 };
}

/** One line of a tool call, with addresses and credentials masked before any clipping can cut a secret in half. */
function maskToolText(value: string, max: number): string {
  return clipRunes(maskFeishuSecrets(maskFeishuEmails(value)), max);
}

/** Redacts credential-looking fields and formats a concise summary of a tool call for approval cards. */
export function redactToolParams(toolCall: Record<string, unknown> | undefined): string {
  if (!toolCall || typeof toolCall !== 'object') return '';
  const sanitize = (value: unknown, depth: number): unknown => {
    if (depth > 4) return '…';
    if (typeof value === 'string') return maskToolText(value, 600);
    if (Array.isArray(value)) return value.slice(0, 10).map(item => sanitize(item, depth + 1));
    if (value && typeof value === 'object') {
      const out: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(value as Record<string, unknown>).slice(0, 16)) {
        out[k] = SENSITIVE_KEY_RE.test(k) ? REDACTED : sanitize(v, depth + 1);
      }
      return out;
    }
    return value;
  };

  const rawInput = toolCall.rawInput && typeof toolCall.rawInput === 'object'
    ? toolCall.rawInput as Record<string, unknown>
    : toolCall;
  if (typeof rawInput.command === 'string' && rawInput.command.trim()) {
    return maskToolText(rawInput.command.trim(), 1_200);
  }
  if (typeof rawInput.cmd === 'string' && rawInput.cmd.trim()) {
    return maskToolText(rawInput.cmd.trim(), 1_200);
  }
  if (typeof rawInput.path === 'string' && rawInput.path.trim()) {
    return maskToolText(rawInput.path.trim(), 600);
  }
  if (typeof rawInput.file_path === 'string' && rawInput.file_path.trim()) {
    return maskToolText(rawInput.file_path.trim(), 600);
  }
  const cleaned = sanitize(rawInput, 0);
  if (!cleaned || typeof cleaned !== 'object' || Object.keys(cleaned as Record<string, unknown>).length === 0) return '';
  try {
    return clipRunes(JSON.stringify(cleaned, null, 2), 1_200);
  } catch {
    return '';
  }
}

export interface AnswerCardInput {
  title: string;
  answer: string;
  outcome: 'ok' | 'error' | 'cancelled' | 'interrupted';
  errorMessage?: string;
  threadUrl?: string;
  durationMs?: number;
  agentLabel?: string;
  toolCount?: number;
}

/**
 * Builds the semantic Card 2.0 final answer card with 3-tier deterministic size degradation
 * (<= 28 KB, <= 200 components), code-fence-safe folding, email masking, and Markdown fallback.
 */
export function buildAnswerCard(input: AnswerCardInput): RenderedFeishuCard {
  const url = safeUrl(input.threadUrl);
  const title = clipCardTitle(input.title || 'LoopX');
  const subtitleParts = [
    input.agentLabel ? oneLine(input.agentLabel) : '',
    input.durationMs !== undefined && input.durationMs >= 1000 ? formatDurationZh(input.durationMs) : '',
    input.toolCount && input.toolCount > 0 ? `${input.toolCount} 步工具` : '',
  ].filter(Boolean);
  const subtitle = subtitleParts.join(' · ') || undefined;

  if (input.outcome === 'cancelled') {
    const bodyText = '这一轮已停止。';
    const elements: Array<Record<string, unknown>> = [mdElement(bodyText)];
    if (url) elements.push(openUrlButton('在 LoopX 中查看', url));
    const card = makeCard(title, 'neutral', elements, { subtitle, tag: '已停止', summary: `${title} · 已停止` });
    return finalizeCard(card, '[LoopX] 已停止。', 0);
  }

  if (input.outcome === 'error' || input.outcome === 'interrupted') {
    const tag = input.outcome === 'interrupted' ? '已中断' : '未完成';
    const detail = input.errorMessage ? clipRunes(oneLine(maskFeishuEmails(input.errorMessage)), 500) : '';
    const bodyText = detail ? `这一轮没跑完：${detail}` : '这一轮没跑完，请检查会话状态。';
    const elements: Array<Record<string, unknown>> = [mdElement(bodyText)];
    if (url) elements.push(openUrlButton('在 LoopX 中查看', url));
    const card = makeCard(title, 'error', elements, { subtitle, tag, summary: `${title} · ${tag}` });
    const fallback = `[LoopX] 这一轮没跑完${detail ? `：${detail}` : ''}${url ? `\n\n打开：${url}` : ''}`;
    return finalizeCard(card, fallback, 0);
  }

  const rawAnswer = maskFeishuEmails(input.answer.trim() || '（没有文字回答）');
  const fallback = boundedFallback(rawAnswer, url ?? undefined);
  const summary = `${title}：${clipRunes(oneLine(rawAnswer), 60)}`;

  const renderCandidate = (maxFoldChars: number | null, includeFold: boolean, parseNativeBlocks: boolean): FeishuCardPayload => {
    const toElements = (text: string): Array<Record<string, unknown>> =>
      parseNativeBlocks ? renderMarkdownElements(text) : [mdElement(text)];
    const elements: Array<Record<string, unknown>> = [];
    const totalRunes = [...rawAnswer].length;
    if (includeFold && totalRunes <= LEAD_ANSWER_THRESHOLD && maxFoldChars === null) {
      elements.push(...toElements(rawAnswer));
    } else {
      const leadBudget = maxFoldChars === null ? LEAD_ANSWER_MAX_CHARS : Math.min(LEAD_ANSWER_MAX_CHARS, Math.max(400, Math.floor(maxFoldChars / 2)));
      const { head, tail } = splitMarkdownSafe(rawAnswer, leadBudget);
      const visibleLead = head || clipMarkdownSafe(rawAnswer, leadBudget, '…');
      elements.push(...toElements(visibleLead));
      if (includeFold && tail) {
        const panelText = maxFoldChars === null ? tail : clipMarkdownSafe(tail, maxFoldChars, '\n…（已截断）');
        const { chunks, clipped } = chunkMarkdownSafe(panelText, 4_000, 6);
        const panelElements = chunks.flatMap(chunk => toElements(chunk));
        if (clipped || maxFoldChars !== null) {
          panelElements.push(noteElement('内容较长，已按上限折叠截断，完整内容请到 LoopX 查看。'));
        }
        elements.push(collapsiblePanel('展开完整回答', panelElements, false));
      } else if (tail) {
        elements.push(noteElement('内容较长，以上为前段摘要，完整内容请到 LoopX 查看。'));
      }
    }
    if (url) {
      elements.push(hrElement());
      elements.push(openUrlButton('在 LoopX 中查看', url));
    }
    return makeCard(title, 'done', elements, { subtitle, tag: '已完成', summary });
  };

  // Tier 0: full answer with native table / hr adaptation (inline if concise, lead + collapsible tail if long).
  const full = renderCandidate(null, true, true);
  if (fitsFeishuCardBudget(full)) return finalizeCard(full, fallback, 0);

  // Tier 0b: full answer in plain Card 2.0 markdown if native table expansion exceeded budget.
  const fullPlain = renderCandidate(null, true, false);
  if (fitsFeishuCardBudget(fullPlain)) return finalizeCard(fullPlain, fallback, 0);

  // Tier 1: deterministically shrink folded panel body while preserving code fences.
  for (const cap of DEGRADE_PANEL_CAPS) {
    const shrunk = renderCandidate(cap, true, false);
    if (fitsFeishuCardBudget(shrunk)) return finalizeCard(shrunk, fallback, 1);
  }

  // Tier 2: summary + web link only (drop collapsible body).
  const summaryOnly = renderCandidate(600, false, false);
  if (fitsFeishuCardBudget(summaryOnly)) return finalizeCard(summaryOnly, fallback, 2);

  // Tier 3: minimal guaranteed-safe fallback card.
  const minimalElements: Array<Record<string, unknown>> = [
    mdElement('回答内容较长，请前往 LoopX 查看完整结果。'),
  ];
  if (url) minimalElements.push(openUrlButton('在 LoopX 中查看', url, 'primary_filled'));
  const minimal = makeCard(clipRunes(title, 24), 'done', minimalElements, { tag: '已完成', summary: `${clipRunes(title, 24)} · 已完成` });
  return finalizeCard(minimal, fallback, 3);
}

export interface ProgressCardInput {
  title: string;
  phase: 'starting' | 'thinking' | 'tool' | 'responding' | 'waiting';
  toolCount: number;
  recentSteps: readonly string[];
  elapsedMs: number;
  threadId: string;
  threadUrl?: string;
}

const PHASE_LABELS: Record<ProgressCardInput['phase'], string> = {
  starting: '正在启动',
  thinking: '正在思考分析',
  tool: '正在执行工具',
  responding: '正在整理回答',
  waiting: '等待你的确认',
};

/** Builds the live blue status card updated in place during long-running turns. */
export function buildProgressCard(input: ProgressCardInput): RenderedFeishuCard {
  const title = `正在处理 · ${clipCardTitle(input.title, '对话')}`;
  const phaseLabel = PHASE_LABELS[input.phase];
  const elapsedText = formatDurationZh(input.elapsedMs);
  const stats = [
    `当前阶段：${phaseLabel}`,
    `已耗时 ${elapsedText}`,
    ...(input.toolCount > 0 ? [`已执行 ${input.toolCount} 步工具`] : []),
  ].join(' · ');

  const metrics: Array<{ label: string; value: string }> = [
    { label: '当前阶段', value: phaseLabel },
    { label: '已耗时', value: elapsedText },
    ...(input.toolCount > 0 ? [{ label: '工具进度', value: `已执行 ${input.toolCount} 步工具` }] : []),
  ];
  const elements: Array<Record<string, unknown>> = [metricColumnSet(metrics)];
  if (input.recentSteps.length > 0) {
    const bullets = input.recentSteps
      .slice(-4)
      .map(step => `- ${clipRunes(oneLine(maskFeishuEmails(step)), 60)}`)
      .join('\n');
    elements.push(hrElement());
    elements.push(mdElement(`**最近进展**\n${bullets}`));
  }

  const actions: Array<Record<string, unknown>> = [
    callbackButton('停止这一轮', { a: 'stop', tid: input.threadId }, 'danger', 'default'),
  ];
  const url = safeUrl(input.threadUrl);
  if (url) actions.push(openUrlButton('打开 LoopX', url));
  const row = buttonRow(actions);
  if (row) {
    elements.push(hrElement());
    elements.push(row);
  }
  elements.push(noteElement('进度会自动原地更新；发送 /stop 可随时中止。'));

  const card = makeCard(title, 'working', elements, { tag: '进行中', summary: `${title} · ${phaseLabel}` });
  const fallback = `[LoopX] ${title}\n${stats}${url ? `\n打开：${url}` : ''}`;
  return finalizeCard(card, fallback, 0);
}

export interface ProgressSettledCardInput {
  title: string;
  /** Whether the answer reached the chat as a message of its own. */
  answered: boolean;
  threadUrl?: string;
}

/** Replaces a progress card that could not become the answer, so it stops saying the turn is still running. */
export function buildProgressSettledCard(input: ProgressSettledCardInput): RenderedFeishuCard {
  const title = `已结束 · ${clipCardTitle(input.title, '对话')}`;
  const body = input.answered ? '这一轮已结束，回答见下方的消息。' : '这一轮已结束，但回答没能发到这里，请到 LoopX 查看。';
  const elements: Array<Record<string, unknown>> = [mdElement(body)];
  const url = safeUrl(input.threadUrl);
  if (url) {
    elements.push(hrElement());
    elements.push(openUrlButton('在 LoopX 中查看', url));
  }
  const card = makeCard(title, 'neutral', elements, { tag: '已结束', summary: `${title} · 回答见下方` });
  return finalizeCard(card, `[LoopX] ${title}\n${body}`, 0);
}

export interface ApprovalCardInput {
  approvalId: string;
  threadId: string;
  threadTitle: string;
  title: string;
  toolCall?: Record<string, unknown>;
  options: readonly PermissionOption[];
  threadUrl?: string;
}

export function approvalOptionLabel(option: PermissionOption): string {
  const kind = (option.kind || '').toLowerCase();
  const raw = oneLine(option.name || '');
  if (!raw || /^(?:allow(?:\s+(?:once|always))?|reject(?:\s+(?:once|always))?|deny)$/i.test(raw) || raw === option.optionId) {
    if (kind === 'allow_once') return '批准本次';
    if (kind === 'allow_always') return '允许同类';
    if (kind === 'reject_once') return '拒绝';
    if (kind === 'reject_always') return '始终拒绝';
  }
  return clipRunes(maskFeishuEmails(raw), 24);
}

function approvalButtonStyle(kind: string, index: number): 'primary_filled' | 'default' | 'danger' {
  const low = kind.toLowerCase();
  if (low.startsWith('reject')) return 'danger';
  if (low === 'allow_once' || (index === 0 && low.startsWith('allow'))) return 'primary_filled';
  return 'default';
}

/** Builds the orange interactive approval card with adaptive 1-click buttons and text-reply fallback hints. */
export function buildApprovalCard(input: ApprovalCardInput): RenderedFeishuCard {
  const title = `等你批准 · ${clipCardTitle(input.threadTitle, '会话')}`;
  // A tool title can be the command itself, so it gets the same masking as the command summary.
  const actionTitle = maskToolText(oneLine(input.title || '待确认操作'), 140);
  const summary = redactToolParams(input.toolCall);
  // P2-3: leadElements stays strictly for the tool/meta header. The summary renders
  // ONLY in the body slot (collapsible panel for long summaries in the full card,
  // plain shrinkable markdown in degraded tiers) so degradation never duplicates it.
  const summaryBody = summary && oneLine(summary) !== actionTitle
    ? (summary.length > 400
        ? '查看命令与参数详情：\n```\n' + summary.replace(/```/g, "'''") + '\n```'
        : '```\n' + summary.replace(/```/g, "'''") + '\n```')
    : '';
  const leadElements: Array<Record<string, unknown>> = [
    mdElement(`**请求操作**：${actionTitle}`),
  ];

  const options = input.options.slice(0, 6);
  const actionOptions: AdaptiveActionOption[] = options.length > 0
    ? options.map((opt, idx) => ({
        label: approvalOptionLabel(opt),
        value: { a: 'approval', id: input.approvalId, opt: opt.optionId },
        type: approvalButtonStyle(opt.kind, idx),
      }))
    : [{
        label: '取消',
        value: { a: 'approval', id: input.approvalId, opt: '__cancel__' },
        type: 'danger',
      }];
  const actionElements = [...adaptiveActionButtons(actionOptions)];

  const url = safeUrl(input.threadUrl);
  if (url) {
    actionElements.push(hrElement());
    actionElements.push(openUrlButton('在 LoopX 中查看', url));
  }

  const optionGuide = options.length > 0
    ? options.map((opt, idx) => `${idx + 1}. ${approvalOptionLabel(opt)}`).join(' / ')
    : '';
  const note = noteElement(
    `也可直接引用此卡片回复：/approve（同意）、/deny（拒绝）${optionGuide ? `，或序号（${optionGuide}）` : ''}。`,
  );

  const card = makeCard(title, 'action', [
    ...leadElements,
    ...(summaryBody
      ? (summary.length > 400
          ? [collapsiblePanel('查看命令与参数详情', [mdElement(summaryBody)], false)]
          : [mdElement(summaryBody)])
      : []),
    ...actionElements,
    note,
  ], { tag: '待审批', summary: `等你批准：${actionTitle}` });
  if (fitsFeishuCardBudget(card)) {
    return finalizeCard(card, approvalFallbackLines(input, actionTitle, summary, optionGuide, url), 0);
  }

  // Degraded card when a huge command summary overflows 28 KB: the summary body shrinks
  // through single-Markdown blocks while every approval button (and its exact optionId) survives.
  const { card: degraded, tier } = degradeBodyKeepingActions(
    title,
    'action',
    '待审批',
    `等你批准：${actionTitle}`,
    leadElements,
    summaryBody || actionTitle,
    actionElements,
  );
  return finalizeCard(degraded, approvalFallbackLines(input, actionTitle, summary, optionGuide, url), tier);
}

function approvalFallbackLines(
  input: ApprovalCardInput,
  actionTitle: string,
  summary: string | undefined,
  optionGuide: string,
  url: string | null,
): string {
  const lines = [
    `[LoopX] 等你批准 · ${clipCardTitle(input.threadTitle, '会话')}`,
    `请求操作：${actionTitle}`,
    ...(summary ? ['```', summary, '```'] : []),
    ...(optionGuide ? [`可选操作：${optionGuide}`] : []),
    '可直接引用此消息回复 /approve（同意）或 /deny（拒绝）。',
    ...(url ? [`打开：${url}`] : []),
  ];
  return lines.join('\n');
}

export interface ResolvedApprovalCardInput {
  threadTitle: string;
  title: string;
  outcome: 'approved' | 'denied' | 'cancelled' | 'web' | 'ended';
  chosenLabel?: string;
  threadUrl?: string;
}

/** Replaces a pending approval card with a settled non-interactive state (eliminating stale buttons). */
export function buildResolvedApprovalCard(input: ResolvedApprovalCardInput): RenderedFeishuCard {
  const title = `审批已处理 · ${clipCardTitle(input.threadTitle, '会话')}`;
  const actionTitle = maskToolText(oneLine(input.title || '待确认操作'), 140);
  const meta: Record<ResolvedApprovalCardInput['outcome'], { level: FeishuCardLevel; tag: string; text: string }> = {
    approved: { level: 'done', tag: '已批准', text: input.chosenLabel ? `已选择：${input.chosenLabel}` : '已批准继续执行' },
    denied: { level: 'neutral', tag: '已拒绝', text: input.chosenLabel ? `已选择：${input.chosenLabel}` : '已拒绝该操作' },
    cancelled: { level: 'neutral', tag: '已取消', text: '审批已取消' },
    web: { level: 'neutral', tag: '已在网页端处理', text: input.chosenLabel ? `已在网页端处理（${input.chosenLabel}）` : '已在网页端处理' },
    ended: { level: 'neutral', tag: '已结束', text: '所属轮次已结束，审批自动关闭' },
  };
  const state = meta[input.outcome];
  const elements: Array<Record<string, unknown>> = [
    metricColumnSet([
      { label: '请求操作', value: actionTitle },
      { label: '处理结果', value: state.text },
    ]),
  ];
  const url = safeUrl(input.threadUrl);
  if (url) {
    elements.push(hrElement());
    elements.push(openUrlButton('在 LoopX 中查看', url));
  }
  const card = makeCard(title, state.level, elements, { tag: state.tag, summary: `${state.tag}：${actionTitle}` });
  return finalizeCard(card, `[LoopX] ${state.tag} · ${actionTitle}`, 0);
}

export interface InputCardInput {
  inputId: string;
  threadId: string;
  threadTitle: string;
  title: string;
  kind?: 'question' | 'plan';
  plan?: string;
  questions: readonly UserQuestion[];
  threadUrl?: string;
  /** Why the last submission was rejected. The card stays answerable and says so where the answer was given. */
  error?: string;
}

/**
 * Builds the orange interactive question / plan card reusing LoopX's single-card companion
 * custom-field model (never duplicating a companion `*_custom` field into a second card).
 */
export function buildInputCard(input: InputCardInput): RenderedFeishuCard {
  const isPlan = input.kind === 'plan';
  const normalized = mergeQuestionCompanions([...input.questions], true);
  const heading = isPlan ? '计划待确认' : '等你回答';
  const title = `${heading} · ${clipCardTitle(input.threadTitle, '会话')}`;
  const url = safeUrl(input.threadUrl);
  const summary = `${heading}：${clipRunes(oneLine(normalized[0]?.question || input.title || '待回答'), 60)}`;

  // Lead elements: the rejection notice and question text. These stay in every candidate.
  const leadElements: Array<Record<string, unknown>> = [];
  if (input.error) {
    leadElements.push(mdElement(`<font color='red'>**提交未成功**：${clipRunes(oneLine(maskFeishuEmails(input.error)), 200)}</font>\n请补全后重新提交。`));
  }
  if (input.title && oneLine(input.title) !== oneLine(normalized[0]?.question ?? '')) {
    leadElements.push(mdElement(`**${clipRunes(oneLine(maskFeishuEmails(input.title)), 140)}**`));
  }

  const single = normalized.length === 1 ? normalized[0] : null;

  // Action elements: every choice / form / cancel button with its exact callback values.
  // These are NEVER dropped by a budget fallback — only body text may shrink.
  const actionElements: Array<Record<string, unknown>> = [];

  // Degradable body: the plan table / long question text.
  let bodyElements: Array<Record<string, unknown>> = [];
  let bodyFallbackText = '';
  let isForm = false;
  // Question prompts (form branch) rendered inside the form so they survive compaction.
  let questionLines: string[] = [];
  const singleQuestionMd = single && !single.multiple && single.options.length > 0 && single.options.length <= 4
    ? `**${clipRunes(oneLine(maskFeishuEmails(single.question)), 300)}**`
    : null;

  // Parameterized form renderer: question prompts, option descriptions (full card only),
  // select/input controls and the submit button. labelMaxRunes / promptMaxRunes shrink
  // display text under budget pressure while opt.value and callbacks stay exact.
  const buildFormElements = (opts: { includeDescriptions: boolean; labelMaxRunes: number; promptMaxRunes: number }): Array<Record<string, unknown>> =>
    normalized.flatMap((q, qIdx) => {
      const els: Array<Record<string, unknown>> = [];
      els.push(mdElement(clipRunes(questionLines[qIdx] ?? '', opts.promptMaxRunes)));
      if (opts.includeDescriptions) {
        const descLines = q.options
          .filter(opt => opt.description)
          .map(opt => `- ${clipRunes(oneLine(maskFeishuEmails(opt.label)), opts.labelMaxRunes)}：${clipRunes(oneLine(maskFeishuEmails(opt.description ?? '')), 80)}`)
          .join('\n');
        if (descLines) els.push(mdElement(descLines));
      }
      if (q.options.length > 0) {
        els.push({
          tag: q.multiple ? 'multi_select_static' : 'select_static',
          name: `q_${qIdx}`,
          placeholder: { tag: 'plain_text', content: q.multiple ? '选择一项或多项' : '请选择一项' },
          width: 'fill',
          options: q.options.map(opt => ({
            text: { tag: 'plain_text', content: clipRunes(oneLine(maskFeishuEmails(opt.label)), opts.labelMaxRunes) },
            value: opt.value,
          })),
        });
      }
      if (q.freeText || q.customFieldId || q.options.length === 0) {
        els.push({
          tag: 'input',
          name: `c_${qIdx}`,
          placeholder: { tag: 'plain_text', content: q.options.length > 0 ? '或填写自定义回答（可选）' : '请输入回答…' },
          width: 'fill',
        });
      }
      return els;
    });

  if (single && !single.multiple && single.options.length > 0 && single.options.length <= 4) {
    if (singleQuestionMd) {
      bodyElements.push(mdElement(singleQuestionMd));
      bodyFallbackText += singleQuestionMd + '\n';
    }
    single.options.forEach((opt, idx) => {
      const desc = opt.description ? ` — ${clipRunes(oneLine(maskFeishuEmails(opt.description)), 100)}` : '';
      bodyFallbackText += `${idx + 1}. **${clipRunes(oneLine(maskFeishuEmails(opt.label)), 80)}**${desc}\n`;
    });

    const optActions: AdaptiveActionOption[] = single.options.map((opt, idx) => ({
      label: opt.label,
      description: opt.description,
      value: { a: 'input_opt', id: input.inputId, q: single.id, v: opt.value },
      type: idx === 0 ? 'primary_filled' : 'default',
    }));
    actionElements.push(...adaptiveActionButtons(optActions));

    if (single.freeText || single.customFieldId) {
      actionElements.push(hrElement());
      actionElements.push({
        tag: 'form',
        name: `input_custom_${input.inputId.slice(0, 8)}`,
        vertical_spacing: '8px',
        elements: [
          {
            tag: 'input',
            name: 'custom_text',
            placeholder: { tag: 'plain_text', content: '或输入自定义回答…' },
            width: 'fill',
          },
          {
            tag: 'button',
            name: 'submit_custom',
            text: { tag: 'plain_text', content: '提交自定义回答' },
            type: 'default',
            size: 'small',
            form_action_type: 'submit',
            value: { a: 'input_custom', id: input.inputId, q: single.id, cf: single.customFieldId ?? '' },
          },
        ],
      });
    }
  } else if (normalized.length > 0 && normalized.length <= 6) {
    // Form branch: every card here (multi-question, single multi-select, single >4
    // options, or free-text-only) renders one form with select/input + submit.
    // Question prompts live inside the form; select/input controls, submit and
    // cancel buttons and exact callback values are never dropped by any budget
    // fallback. Option descriptions render in the full card and drop first under
    // compaction, then option display labels / prompts shrink.
    isForm = true;
    questionLines = normalized.map((q, qIdx) => {
      const prefix = normalized.length > 1 ? `${qIdx + 1}. ` : '';
      return `**${prefix}${clipRunes(oneLine(maskFeishuEmails(q.question)), 240)}**`;
    });

    actionElements.push({
      tag: 'form',
      name: `input_form_${input.inputId.slice(0, 8)}`,
      vertical_spacing: '8px',
      elements: [
        ...buildFormElements({ includeDescriptions: true, labelMaxRunes: 60, promptMaxRunes: 240 }),
        {
          tag: 'button',
          name: 'submit_form',
          text: { tag: 'plain_text', content: '提交回答' },
          type: 'primary_filled',
          size: 'small',
          form_action_type: 'submit',
          value: { a: 'input_form', id: input.inputId },
        },
      ],
    });
  } else {
    // More than 6 questions: the card cannot host a form for them all, so it lists the
    // questions and points at LoopX. The list is shrinkable body text, not an action surface.
    bodyElements.push(mdElement(
      `共有 ${normalized.length} 个待回答问题，请前往 LoopX 网页端完成提交。\n\n` +
      normalized.map((q, qIdx) => {
        const prefix = `${qIdx + 1}. `;
        return `**${prefix}${clipRunes(oneLine(maskFeishuEmails(q.question)), 240)}**`;
      }).join('\n'),
    ));
    bodyFallbackText = `共有 ${normalized.length} 个待回答问题，请前往 LoopX 网页端完成提交。\n`;
  }

  // Fallback hint text is a convenience note, not a decision surface: it may drop under degradation.
  const hint = single && !single.multiple && single.options.length > 0 && single.options.length <= 4
    ? '也可直接引用此卡片回复序号（如 1）或输入自定义文字。'
    : normalized.length > 0 && normalized.length <= 6
      ? (normalized.length === 1
        ? '也可直接引用此卡片回复序号（多选用逗号分隔，如 1,2）或自定义文字。'
        : `也可引用此卡片按行依次回复 ${normalized.length} 题答案（每行一题，可填序号或文字）。`)
      : '';

  const footerActions: Array<Record<string, unknown>> = [
    callbackButton('取消', { a: 'input_cancel', id: input.inputId }, 'default', 'default'),
  ];
  if (url) footerActions.push(openUrlButton('在 LoopX 中查看', url));
  const footer = buttonRow(footerActions);
  if (footer) {
    actionElements.push(hrElement());
    actionElements.push(footer);
  }

  // Full card attempt: plan (or question) body with native table adaptation + all actions.
  // P1-1: the plan table AND the question prompt / >6-question web notice both render.
  const planText = isPlan && input.plan?.trim() ? maskFeishuEmails(input.plan.trim()) : '';
  let fullBodyText = '';
  if (isPlan && planText) {
    fullBodyText = clipMarkdownSafe(planText, 3_000, '\n…（计划已截断）') + '\n';
  }
  fullBodyText += bodyFallbackText;

  const buildCard = (bodyEls: Array<Record<string, unknown>>): FeishuCardPayload =>
    makeCard(title, 'action', [
      ...leadElements,
      ...bodyEls,
      ...(bodyEls.length > 0 ? [hrElement()] : []),
      ...actionElements,
      ...(hint ? [noteElement(hint)] : []),
    ], { tag: '待回答', summary });

  const fullCardBody: Array<Record<string, unknown>> = [];
  if (isPlan && planText) fullCardBody.push(...renderMarkdownElements(clipMarkdownSafe(planText, 3_000, '\n…（计划已截断）')));
  fullCardBody.push(...bodyElements);
  const fullCard = buildCard(fullCardBody);
  if (fitsFeishuCardBudget(fullCard)) {
    return finalizeCard(fullCard, inputFallbackLines(input, title, planText, single, normalized, url, hint), 0);
  }

  // Fallback 1: body as ONE plain Markdown element (tables collapse, elements shrink),
  // actions still intact. Re-check byte + element budget with the buttons present.
  const singleMdBody = [fullBodyText, hint].filter(Boolean).join('\n');
  const plainBodyCard = makeCard(title, 'action', [
    ...leadElements,
    mdElement(singleMdBody),
    ...actionElements,
  ], { tag: '待回答', summary });
  if (fitsFeishuCardBudget(plainBodyCard)) {
    return finalizeCard(plainBodyCard, inputFallbackLines(input, title, planText, single, normalized, url, hint), 1);
  }

  // Fallback 2 (form branch): the form's select/input controls and submit button are
  // unshrinkable, so compact the form ITSELF through a parameterized ladder:
  // (a) drop option descriptions, (b) shrink option display labels 60 -> 36 -> 20
  // -> 12 -> 8 -> 4 and question prompts, never mutating opt.value and never
  // dropping submit_form / input_cancel. P1-2: the plan never vanishes either —
  // a visible plan snippet shrinks alongside the form.
  if (isForm) {
    // Wrap the compacted form controls + submit button in the same form container the
    // full card uses, so degraded tiers stay answerable (submit_form never dropped).
    const formCard = (planMd: string, formOpts: { includeDescriptions: boolean; labelMaxRunes: number; promptMaxRunes: number }): FeishuCardPayload => makeCard(title, 'action', [
      ...leadElements,
      ...(planMd ? [mdElement(planMd)] : []),
      {
        tag: 'form',
        name: `input_form_${input.inputId.slice(0, 8)}`,
        vertical_spacing: '8px',
        elements: [
          ...buildFormElements(formOpts),
          {
            tag: 'button',
            name: 'submit_form',
            text: { tag: 'plain_text', content: '提交回答' },
            type: 'primary_filled',
            size: 'small',
            form_action_type: 'submit',
            value: { a: 'input_form', id: input.inputId },
          },
        ],
      },
      // The footer actions (cancel / open-in-LoopX) are part of every other tier;
      // degraded form tiers must keep them answerable too.
      ...actionElements.filter(el => el.tag !== 'form'),
    ], { tag: '待回答', summary });
    const planSnippet = (maxRunes: number): string =>
      clipMarkdownSafe(planText || '', maxRunes, '\n…');
    const ladder: Array<{ includeDescriptions: boolean; labelMaxRunes: number; promptMaxRunes: number }> = [
      { includeDescriptions: false, labelMaxRunes: 60, promptMaxRunes: 240 },
      { includeDescriptions: false, labelMaxRunes: 36, promptMaxRunes: 160 },
      { includeDescriptions: false, labelMaxRunes: 20, promptMaxRunes: 120 },
      { includeDescriptions: false, labelMaxRunes: 12, promptMaxRunes: 80 },
      { includeDescriptions: false, labelMaxRunes: 8, promptMaxRunes: 60 },
      { includeDescriptions: false, labelMaxRunes: 4, promptMaxRunes: 40 },
    ];
    const planCaps = [1_500, 800, 400, 200, 80];
    for (let i = 0; i < ladder.length; i += 1) {
      const planMax = i < planCaps.length ? planCaps[i] : 80;
      const candidate = formCard(planSnippet(planMax), ladder[i]);
      if (fitsFeishuCardBudget(candidate)) {
        return finalizeCard(candidate, inputFallbackLines(input, title, planText, single, normalized, url, hint), 2);
      }
    }
    // Last resort: bare form with the smallest plan snippet.
    const bare = formCard(planSnippet(80), { includeDescriptions: false, labelMaxRunes: 4, promptMaxRunes: 40 });
    if (fitsFeishuCardBudget(bare)) {
      return finalizeCard(bare, inputFallbackLines(input, title, planText, single, normalized, url, hint), 3);
    }
  }

  // Fallback 3: shrink the single body block through caps while actions stay pinned.
  const { card: degraded, tier } = degradeBodyKeepingActions(
    title,
    'action',
    '待回答',
    summary,
    leadElements,
    singleMdBody,
    actionElements,
  );
  return finalizeCard(degraded, inputFallbackLines(input, title, planText, single, normalized, url, hint), tier);
}

function inputFallbackLines(
  input: InputCardInput,
  title: string,
  planText: string,
  single: UserQuestion | null,
  normalized: UserQuestion[],
  url: string | null,
  hint: string,
): string {
  const lines: string[] = [`[LoopX] ${title}`];
  if (planText.trim()) {
    lines.push(clipMarkdownSafe(planText, 2_000, '\n…'));
  }
  if (single && !single.multiple && single.options.length > 0 && single.options.length <= 4) {
    lines.push(`**${clipRunes(oneLine(maskFeishuEmails(single.question)), 300)}**`);
    single.options.forEach((opt, idx) => {
      const desc = opt.description ? ` — ${clipRunes(oneLine(maskFeishuEmails(opt.description)), 100)}` : '';
      lines.push(`${idx + 1}. **${clipRunes(oneLine(maskFeishuEmails(opt.label)), 80)}**${desc}`);
    });
  } else {
    for (const q of normalized) {
      const prefix = normalized.length > 1 ? `${normalized.indexOf(q) + 1}. ` : '';
      lines.push(`**${prefix}${clipRunes(oneLine(maskFeishuEmails(q.question)), 240)}**`);
      q.options.forEach((opt, optIdx) => {
        const desc = opt.description ? ` — ${clipRunes(oneLine(maskFeishuEmails(opt.description)), 80)}` : '';
        lines.push(`  ${optIdx + 1}) ${clipRunes(oneLine(maskFeishuEmails(opt.label)), 60)}${desc}`);
      });
    }
  }
  if (hint) lines.push(hint);
  if (url) lines.push(`打开：${url}`);
  return lines.join('\n');
}

export interface ResolvedInputCardInput {
  threadTitle: string;
  title: string;
  outcome: 'answered' | 'cancelled' | 'web' | 'ended';
  answerSummary?: string;
  threadUrl?: string;
}

/** Replaces a pending input card with a settled non-interactive state. */
export function buildResolvedInputCard(input: ResolvedInputCardInput): RenderedFeishuCard {
  const title = `提问已处理 · ${clipCardTitle(input.threadTitle, '会话')}`;
  const topic = clipRunes(oneLine(maskFeishuEmails(input.title || '待回答问题')), 140);
  const meta: Record<ResolvedInputCardInput['outcome'], { level: FeishuCardLevel; tag: string; text: string }> = {
    answered: { level: 'done', tag: '已回答', text: input.answerSummary ? `已提交：${clipRunes(oneLine(maskFeishuEmails(input.answerSummary)), 240)}` : '已提交回答' },
    cancelled: { level: 'neutral', tag: '已取消', text: '已取消回答' },
    web: { level: 'neutral', tag: '已在网页端处理', text: input.answerSummary ? `已在网页端处理（${clipRunes(oneLine(maskFeishuEmails(input.answerSummary)), 160)}）` : '已在网页端处理' },
    ended: { level: 'neutral', tag: '已结束', text: '所属轮次已结束，提问自动关闭' },
  };
  const state = meta[input.outcome];
  const elements: Array<Record<string, unknown>> = [
    metricColumnSet([
      { label: '问题', value: topic },
      { label: '结果', value: state.text },
    ]),
  ];
  const url = safeUrl(input.threadUrl);
  if (url) {
    elements.push(hrElement());
    elements.push(openUrlButton('在 LoopX 中查看', url));
  }
  const card = makeCard(title, state.level, elements, { tag: state.tag, summary: `${state.tag}：${topic}` });
  return finalizeCard(card, `[LoopX] ${state.tag} · ${topic}`, 0);
}

export interface ThreadListItem {
  index: number;
  id: string;
  title: string;
  agent: string;
  status: string;
  waitingReason: 'approval' | 'question' | 'plan' | null;
  queuedCount: number;
  active: boolean;
}

export function buildThreadListCard(items: readonly ThreadListItem[]): RenderedFeishuCard {
  if (items.length === 0) {
    return buildNoticeCard({
      title: '最近会话',
      body: '目前还没有活跃会话。直接发一条消息即可创建新对话。',
      level: 'info',
    });
  }

  const stateLabelOf = (item: ThreadListItem): string => {
    if (item.waitingReason === 'approval') return '待审批';
    if (item.waitingReason === 'question') return '待回答';
    if (item.waitingReason === 'plan') return '计划待确认';
    if (item.status === 'running') return '运行中';
    if (item.status === 'error') return '异常';
    return '空闲';
  };

  const elements: Array<Record<string, unknown>> = [];
  const visibleItems = items.slice(0, 10);
  visibleItems.forEach((item, idx) => {
    if (idx > 0) elements.push(hrElement());
    const activeMark = item.active ? ' **[当前]**' : '';
    const queueText = item.queuedCount > 0 ? ` · 排队 ${item.queuedCount}` : '';
    const shortId = item.id.slice(0, 8);
    const titleText = clipRunes(oneLine(maskFeishuEmails(item.title || '未命名会话')), 36);
    const leftMd = `**${item.index}. ${titleText}**${activeMark}\n<font color='grey'>${stateLabelOf(item)}${queueText} · ${item.agent} · \`${shortId}\`</font>`;
    const rightEl = item.active
      ? mdElement(`<font color='blue'>**当前**</font>`)
      : callbackButton('切换', { a: 'use_thread', tid: item.id }, 'default', 'default');
    elements.push(rowSplitColumnSet(leftMd, rightEl));
  });
  if (items.length > visibleItems.length) {
    elements.push(noteElement(`另有 ${items.length - visibleItems.length} 个会话，可发送 \`/use <序号>\` 直接切换。`));
  }
  elements.push(hrElement());
  elements.push(noteElement('发送 `/use <序号>` 或 `/use <ID前缀>` 切换当前会话，发送 `/new` 开启新对话。'));

  const card = makeCard(`最近会话（${items.length}）`, 'info', elements, { tag: '会话列表', summary: `最近会话（${items.length}）` });
  const fallback = [
    `[LoopX] 最近会话（${items.length}）`,
    ...items.map(item => `${item.index}. ${item.active ? '[当前] ' : ''}${item.title} (${item.status}, ${item.id.slice(0, 8)})`),
    '发送 /use <序号> 切换会话，或 /new 开启新对话。',
  ].join('\n');
  return finalizeCard(card, fallback, 0);
}

export interface StatusCardInput {
  activeThread: {
    id: string;
    title: string;
    agent: string;
    status: string;
    waitingReason: 'approval' | 'question' | 'plan' | null;
    queuedCount: number;
    pendingApprovals: number;
    pendingInputs: number;
    threadUrl?: string;
  } | null;
  defaultAgent: string;
}

export function buildStatusCard(input: StatusCardInput): RenderedFeishuCard {
  if (!input.activeThread) {
    const defaultAgent = input.defaultAgent || '未配置';
    const body = [
      '**当前会话**：未绑定（下一条消息将自动新建对话）',
      `**默认智能体**：${defaultAgent}`,
      '',
      '常用命令：`/list` 查看会话 · `/new` 开新对话 · `/help` 查看帮助',
    ].join('\n');
    const elements: Array<Record<string, unknown>> = [
      metricColumnSet([
        { label: '当前会话', value: '未绑定（发消息自动新建）' },
        { label: '默认智能体', value: defaultAgent },
      ]),
      hrElement(),
      noteElement('常用命令：`/list` 查看会话 · `/new` 开新对话 · `/help` 查看帮助'),
    ];
    const card = makeCard('LoopX 会话状态', 'info', elements, { tag: '待命', summary: 'LoopX 会话状态 · 未绑定' });
    return finalizeCard(card, `[LoopX] ${body}`, 0);
  }

  const t = input.activeThread;
  const level: FeishuCardLevel = t.waitingReason ? 'action' : t.status === 'running' ? 'working' : t.status === 'error' ? 'error' : 'done';
  const statusText = t.waitingReason === 'approval'
    ? '等待审批'
    : t.waitingReason === 'question'
      ? '等待回答'
      : t.waitingReason === 'plan'
        ? '计划待确认'
        : t.status === 'running'
          ? '运行中'
          : t.status === 'error'
            ? '上次未完成'
            : '空闲';
  const safeTitle = clipRunes(oneLine(maskFeishuEmails(t.title)), 60);
  const pendingTotal = t.pendingApprovals + t.pendingInputs;
  const lines = [
    `**当前会话**：${safeTitle} (\`${t.id.slice(0, 8)}\`)`,
    `**智能体**：${t.agent}`,
    `**状态**：${statusText}`,
    `**排队消息**：${t.queuedCount} · **待处理审批/提问**：${pendingTotal}`,
  ];
  const elements: Array<Record<string, unknown>> = [
    mdElement(`**${safeTitle}**  \`${t.id.slice(0, 8)}\``),
    metricColumnSet([
      { label: '状态', value: statusText },
      { label: '智能体', value: t.agent },
      { label: '排队 / 待处理', value: `${t.queuedCount} / ${pendingTotal}` },
    ]),
  ];
  const actions: Array<Record<string, unknown>> = [];
  if (t.status === 'running') {
    actions.push(callbackButton('停止当前轮次', { a: 'stop', tid: t.id }, 'danger', 'default'));
  }
  const url = safeUrl(t.threadUrl);
  if (url) actions.push(openUrlButton('打开 LoopX', url));
  const row = buttonRow(actions);
  if (row) {
    elements.push(hrElement());
    elements.push(row);
  }
  elements.push(noteElement('常用命令：`/new` 新对话 · `/list` 列表 · `/use <序号>` 切换 · `/stop` 停止 · `/help` 帮助'));

  const card = makeCard('LoopX 会话状态', level, elements, { tag: statusText, summary: `${t.title} · ${statusText}` });
  return finalizeCard(card, `[LoopX] 会话状态\n${lines.join('\n')}${url ? `\n打开：${url}` : ''}`, 0);
}

export function buildHelpCard(): RenderedFeishuCard {
  const commands = [
    { cmd: '/new [首句]', desc: '开启全新对话' },
    { cmd: '/stop（/cancel）', desc: '中止当前运行中的轮次' },
    { cmd: '/list（/threads）', desc: '查看最近活跃会话列表' },
    { cmd: '/use <序号|ID>', desc: '切换当前绑定的会话' },
    { cmd: '/status', desc: '查看当前会话与待处理数' },
    { cmd: '/approve /deny', desc: '批准或拒绝待处理审批' },
    { cmd: '/help', desc: '显示本命令清单' },
  ];
  const tableElements = renderTableElements({
    columns: [
      { name: 'cmd', display_name: '命令', data_type: 'text', horizontal_align: 'left' },
      { name: 'desc', display_name: '说明', data_type: 'text', horizontal_align: 'left' },
    ],
    rows: commands,
    page_size: commands.length,
    row_height: 'low',
  });
  const elements: Array<Record<string, unknown>> = [
    mdElement('**直接发消息**：自动续接当前活跃会话（引用历史消息可切回原会话）。'),
    ...tableElements,
    noteElement('支持发送纯文本、富文本（含内嵌图）与图片消息。'),
  ];
  const fallbackLines = [
    '**直接发消息**：自动续接当前活跃会话（引用历史消息可切回原会话）。',
    '',
    ...commands.map(c => `- \`${c.cmd}\` — ${c.desc}`),
    '',
    '支持发送**纯文本、富文本（含内嵌图）与图片消息**。',
  ];
  const card = makeCard('LoopX 飞书快捷命令', 'info', elements, { tag: '帮助', summary: 'LoopX 飞书快捷命令' });
  return finalizeCard(card, `[LoopX] 飞书快捷命令\n${fallbackLines.join('\n')}`, 0);
}

export interface NoticeCardInput {
  title: string;
  body: string;
  level?: FeishuCardLevel;
  tag?: string;
  threadUrl?: string;
}

export function buildNoticeCard(input: NoticeCardInput): RenderedFeishuCard {
  const level = input.level ?? 'info';
  const elements: Array<Record<string, unknown>> = [...renderMarkdownElements(input.body)];
  const url = safeUrl(input.threadUrl);
  if (url) {
    elements.push(hrElement());
    elements.push(openUrlButton('在 LoopX 中查看', url));
  }
  const card = makeCard(input.title, level, elements, { tag: input.tag, summary: `${input.title}：${clipRunes(oneLine(input.body), 60)}` });
  return finalizeCard(card, `[LoopX] ${input.title}\n${input.body}${url ? `\n打开：${url}` : ''}`, 0);
}

export interface StopConfirmCardInput {
  threadId: string;
  title: string;
  running: boolean;
  queued: number;
  threadUrl?: string;
}

/**
 * The answer to a `/stop` whose quoted message could not be looked up. Nothing has stopped: the
 * active conversation is named, and it stops only when the button meant for it is pressed.
 */
export function buildStopConfirmCard(input: StopConfirmCardInput): RenderedFeishuCard {
  const title = clipRunes(oneLine(maskFeishuEmails(input.title)) || '未命名会话', 60);
  const state = [input.running ? '正在运行' : '空闲', input.queued > 0 ? `排队 ${input.queued} 条` : ''].filter(Boolean).join('，');
  const titleText = '没能确认要停止的会话';
  const body = `这条命令可能引用了一条消息，但暂时查不到它属于哪个会话。为避免停错，命令没有执行，没有任何会话被停止。`;
  const elements: Array<Record<string, unknown>> = [
    mdElement(body),
    mdElement(`当前会话是 **${title}**（${state}）。要停止它，点下面的按钮；要停止别的会话，请稍后重新发送这条命令。`),
  ];
  const actions: Array<Record<string, unknown>> = [
    callbackButton(`停止「${clipRunes(title, 12)}」`, { a: 'stop', tid: input.threadId }, 'danger', 'default'),
  ];
  const url = safeUrl(input.threadUrl);
  if (url) actions.push(openUrlButton('在 LoopX 中查看', url));
  const row = buttonRow(actions);
  if (row) {
    elements.push(hrElement());
    elements.push(row);
  }
  const card = makeCard(titleText, 'action', elements, { tag: '待确认', summary: `${titleText}：当前会话是 ${title}` });
  return finalizeCard(card, `[LoopX] ${titleText}\n${body}\n当前会话：${title}（${state}）`, 0);
}

/** Content-free fallback card sent if Feishu still rejects a payload under 230028 content audit. */
export function buildSensitiveFallbackCard(threadUrl?: string): RenderedFeishuCard {
  const url = safeUrl(threadUrl);
  const body = '回答包含飞书平台受限字段，请前往 LoopX 查看完整内容。';
  const elements: Array<Record<string, unknown>> = [mdElement(body)];
  if (url) elements.push(openUrlButton('在 LoopX 中查看', url, 'primary_filled'));
  const card = makeCard('请在 LoopX 查看', 'action', elements, { tag: '受限提示', summary: body });
  return finalizeCard(card, `[LoopX] ${body}${url ? `\n打开：${url}` : ''}`, 3);
}
