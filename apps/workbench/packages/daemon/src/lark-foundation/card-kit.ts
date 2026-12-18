/**
 * Unified pure-TypeScript Feishu Card 2.0 foundation:
 * - 28 KB byte budget & 200-component cap enforcement
 * - Linear-time 230028 email redaction and credential secret masking
 * - Blockquote-aware CommonMark fenced-code-block splitting and clipping
 * - Shared Card 2.0 header, body, button, and collapsible-panel builders
 *
 * Zero dependencies on Workbench Store, ThreadManager, or daemon routes; directly portable to `packages/loopx-lark`.
 */

/** Hard byte budget under Feishu's ~30 KB interactive card limit. */
export const FEISHU_CARD_MAX_BYTES = 28 * 1024;
/** Hard component count cap enforced by Feishu Card 2.0. */
export const FEISHU_CARD_MAX_COMPONENTS = 200;
export const FALLBACK_MARKDOWN_MAX_CHARS = 20_000;
export const HEADER_TITLE_MAX_CHARS = 40;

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

// Linear in the input: look-behind prevents quadratic backtracking on long runs without '@'.
const EMAIL_RE = /(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}/g;
const SAFE_URL_RE = /^https?:\/\/[^\s"'<>]+$/i;
const REDACTED = '[redacted]';

const PRIVATE_KEY_RE = /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)/g;
const AUTH_SCHEME_RE = /((?:proxy-)?authorization["'`]?\s*[:=]\s*["'`]?)([A-Za-z][A-Za-z0-9-]*\s+)?[A-Za-z0-9._~+/=-]{8,}/gi;
const URL_PASSWORD_RE = /(?<![\w+.-])([a-z][a-z0-9+.-]*:\/\/[^\s/:@]*):([^\s/@]+)@/gi;
const TOKEN_FORMATS: ReadonlyArray<readonly [RegExp, string]> = [
  [/\bsk-[A-Za-z0-9_-]{16,}/g, 'sk-[redacted]'],
  [/\bgh[pousr]_[A-Za-z0-9]{20,}/g, REDACTED],
  [/\bgithub_pat_[A-Za-z0-9_]{20,}/g, REDACTED],
  [/\bxox[baprs]-[A-Za-z0-9-]{10,}/g, REDACTED],
  [/\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/g, REDACTED],
  [/\bAIza[0-9A-Za-z_-]{35}\b/g, REDACTED],
  [/\bya29\.[A-Za-z0-9_-]{20,}/g, REDACTED],
  [/\bglpat-[A-Za-z0-9_-]{16,}/g, REDACTED],
  [/\bhf_[A-Za-z0-9]{20,}/g, REDACTED],
  [/\bnpm_[A-Za-z0-9]{30,}/g, REDACTED],
  [/\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}/g, REDACTED],
];
const SECRET_WORDS = 'token|secret|passw(?:or)?d|api[_-]?key|access[_-]?key|private[_-]?key|credential|cookie|signing[_-]?key|client[_-]?key';
const NOT_A_SECRET_SUFFIX = '(?![-_](?:file|path|name|id|type|url|uri|dir|directory|handler|helper|cmd|command|script|source|mode|algorithm|alg)(?![A-Za-z0-9_]))';
const SETTING_VALUE = '(?!(?:true|false|none|null|yes|no)(?![A-Za-z0-9_]))';
const SECRET_ASSIGNMENT_RE = new RegExp(
  `(?<![A-Za-z0-9_-])("?)((?:[A-Za-z0-9_-]*(?:${SECRET_WORDS})[A-Za-z0-9_-]*))\\1(\\s*[:=]\\s*)(["'\`]?)${SETTING_VALUE}(?!\\s)([^\\s"'\`&|;<>,)]{3,})`,
  'gi',
);
const SECRET_OPTION_RE = new RegExp(
  `(?<![A-Za-z0-9_-])(-{1,2}[A-Za-z0-9_-]*(?:${SECRET_WORDS})${NOT_A_SECRET_SUFFIX}[A-Za-z0-9_-]*)(\\s+)(["'\`]?)${SETTING_VALUE}(?!\\s)([^\\s"'\`&|;<>,)]{3,})`,
  'gi',
);

/** Proactively masks email addresses so Feishu content audit (230028 EMAIL_ADDRESS) does not reject cards. */
export function maskFeishuEmails(text: string): string {
  if (!text || !text.includes('@')) return text;
  return text.replace(EMAIL_RE, '[email]');
}

/** Masks credentials carried inside command or diagnostic text before sharing excerpts. */
export function maskFeishuSecrets(text: string): string {
  if (!text) return text;
  let masked = text
    .replace(PRIVATE_KEY_RE, '[redacted private key]')
    .replace(AUTH_SCHEME_RE, '$1$2[redacted]');
  for (const [pattern, replacement] of TOKEN_FORMATS) {
    masked = masked.replace(pattern, replacement);
  }
  return masked
    .replace(URL_PASSWORD_RE, '$1:[redacted]@')
    .replace(SECRET_OPTION_RE, '$1$2$3[redacted]')
    .replace(SECRET_ASSIGNMENT_RE, `$1$2$1$3$4${REDACTED}`);
}

export function headerTemplateFor(level: FeishuCardLevel): FeishuHeaderTemplate {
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

export function tagColorFor(level: FeishuCardLevel): string {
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

/** Collapses whitespace into a single line and caps at `max` Unicode code points with trailing `…`. */
export function clipOneLine(text: string, max = 120): string {
  const chars = [...oneLine(text)];
  return chars.length <= max ? chars.join('') : `${chars.slice(0, Math.max(0, max - 1)).join('').trimEnd()}…`;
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

export function safeHttpUrl(url?: string): string | null {
  if (!url) return null;
  const trimmed = url.trim();
  return SAFE_URL_RE.test(trimmed) ? trimmed : null;
}

/** Tracks CommonMark fenced code block state across lines (including fences inside block quotes). */
export interface FenceState {
  char: '`' | '~';
  len: number;
  header: string;
  /** The fence sits inside a block quote (`> `) and closes when leaving the quote. */
  quoted: boolean;
  /** UTF-16 offset where the fence opened (when tracked by `openFenceAt`). */
  at?: number;
}

const BLOCK_QUOTE_LINE_RE = /^ {0,3}>/;
const FENCE_LINE_RE = /^( {0,3}> ?)? {0,3}(`{3,}|~{3,})(.*)$/;

export function nextFenceState(line: string, open: FenceState | null, lineOffset?: number): FenceState | null {
  if (open?.quoted && !BLOCK_QUOTE_LINE_RE.test(line)) open = null;
  const match = FENCE_LINE_RE.exec(line);
  if (!match) return open;
  const quoted = Boolean(match[1]);
  const marker = match[2];
  const rest = match[3].trim();
  const char = marker[0] as '`' | '~';
  if (!open) {
    if (char === '`' && rest.includes('`')) return open;
    return {
      char,
      len: marker.length,
      header: `${marker}${rest}`,
      quoted,
      ...(lineOffset !== undefined ? { at: lineOffset } : {}),
    };
  }
  if (char === open.char && marker.length >= open.len && rest === '') {
    return null;
  }
  return open;
}

/**
 * Finds the fenced block still open at UTF-16 offset `cut` (supporting both top-level and
 * block-quoted CommonMark fences), or `null` when `cut` lies outside every fence.
 */
export function openFenceAt(text: string, cut: number): { at: number; mark: string; quoted: boolean } | null {
  let open: FenceState | null = null;
  let at = 0;
  for (const line of text.split('\n')) {
    if (at >= cut) break;
    open = nextFenceState(line, open, at);
    at += line.length + 1;
  }
  if (!open) return null;
  const prefix = open.quoted ? '> ' : '';
  return { at: open.at ?? 0, mark: `${prefix}${open.char.repeat(open.len)}`, quoted: open.quoted };
}

export function closeOpenFence(text: string, trailingNewline = true): string {
  const open = openFenceAt(text, text.length);
  if (!open) return text;
  return `${text}\n${open.mark}${trailingNewline ? '\n' : ''}`;
}

/**
 * Splits Markdown into a visible head (`<= maxChars` runes) and a remaining tail without breaking
 * fenced code blocks (including block-quoted fences).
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

    if (!open && line.trim() === '' && usedRunes >= Math.floor(maxChars * 0.45) && i + 1 < lines.length) {
      splitIndex = i + 1;
      break;
    }
  }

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

  if (open && fenceStartIndex > 0) {
    const beforeFence = headLines.slice(0, fenceStartIndex).join('\n').trimEnd();
    const fromFence = lines.slice(fenceStartIndex).join('\n').trimStart();
    if (beforeFence.length > 0) {
      return { head: beforeFence, tail: fromFence };
    }
  }

  if (open) {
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

/** Clips Markdown cleanly to `maxChars` runes, closing any open code fence before appending `suffix`. */
export function clipMarkdownSafe(text: string, maxChars: number, suffix = '\n…'): string {
  const runes = [...text];
  if (runes.length <= maxChars) return text;
  const suffixLen = [...suffix].length + 6;
  const budget = Math.max(16, maxChars - suffixLen);
  const { head } = splitMarkdownSafe(text, budget);
  if (head) return `${head.trimEnd()}${suffix}`;
  let clipped = runes.slice(0, budget).join('').trimEnd();
  let open: FenceState | null = null;
  for (const line of clipped.split('\n')) open = nextFenceState(line, open);
  if (open) clipped += `\n${open.quoted ? '> ' : ''}${open.char.repeat(open.len)}`;
  return `${clipped}${suffix}`;
}

/** Splits long Markdown into code-fence-safe chunks so no single markdown block grows unbounded. */
export function chunkMarkdownSafe(
  text: string,
  chunkChars: number,
  maxChunks: number,
): { chunks: string[]; clipped: boolean } {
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

export function cardByteLength(card: Record<string, unknown> | FeishuCardPayload): number {
  return Buffer.byteLength(JSON.stringify(card), 'utf8');
}

export function fitsFeishuCardBudget(
  card: FeishuCardPayload,
  maxBytes = FEISHU_CARD_MAX_BYTES,
  maxComponents = FEISHU_CARD_MAX_COMPONENTS,
): boolean {
  return cardByteLength(card) <= maxBytes && countCardComponents(card.body.elements) <= maxComponents;
}

export function makeCard(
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
      ...(safeTag
        ? { text_tag_list: [{ tag: 'text_tag', text: { tag: 'plain_text', content: safeTag }, color: tagColorFor(level) }] }
        : {}),
    },
    body: {
      direction: 'vertical',
      padding: '12px 12px 12px 12px',
      vertical_spacing: '8px',
      elements,
    },
  };
}

export function mdElement(content: string): Record<string, unknown> {
  return { tag: 'markdown', content: maskFeishuEmails(content) };
}

export function noteElement(content: string): Record<string, unknown> {
  return { tag: 'markdown', content: `<font color='grey'>${maskFeishuEmails(content)}</font>` };
}

export function callbackButton(
  label: string,
  value: Record<string, string>,
  type: 'primary_filled' | 'default' | 'danger' = 'default',
): Record<string, unknown> {
  return {
    tag: 'button',
    text: { tag: 'plain_text', content: clipRunes(oneLine(maskFeishuEmails(label)), 40) },
    type,
    size: 'small',
    behaviors: [{ type: 'callback', value }],
  };
}

export function openUrlButton(
  label: string,
  url: string,
  type: 'primary_filled' | 'default' = 'default',
): Record<string, unknown> {
  return {
    tag: 'button',
    text: { tag: 'plain_text', content: clipRunes(oneLine(maskFeishuEmails(label)), 40) },
    type,
    size: 'small',
    behaviors: [{ type: 'open_url', default_url: url, pc_url: url, ios_url: url, android_url: url }],
  };
}

export function buttonRow(buttons: Array<Record<string, unknown>>): Record<string, unknown> | null {
  if (!buttons.length) return null;
  if (buttons.length === 1) return buttons[0];
  return {
    tag: 'column_set',
    flex_mode: 'none',
    horizontal_spacing: '8px',
    columns: buttons.map((btn) => ({ tag: 'column', width: 'auto', elements: [btn] })),
  };
}

export function collapsiblePanel(
  title: string,
  elements: Array<Record<string, unknown>>,
  expanded = false,
): Record<string, unknown> {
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

export function finalizeCard(
  card: FeishuCardPayload,
  fallbackMarkdown: string,
  tier: 0 | 1 | 2 | 3,
): RenderedFeishuCard {
  const maskedFallback = maskFeishuEmails(fallbackMarkdown);
  return { card, cardJson: JSON.stringify(card), fallbackMarkdown: maskedFallback, tier };
}

export function boundedFallback(text: string, threadUrl?: string): string {
  const masked = maskFeishuEmails(text);
  const url = safeHttpUrl(threadUrl);
  const link = url ? `\n\n打开：${url}` : '';
  if (masked.length <= FALLBACK_MARKDOWN_MAX_CHARS) return masked;
  return `${clipMarkdownSafe(masked, FALLBACK_MARKDOWN_MAX_CHARS, '')}\n\n…（已截断）${link}`;
}
