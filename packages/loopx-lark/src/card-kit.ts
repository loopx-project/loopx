import {
  renderTableElements,
  resolveButtonLayoutMode,
  type TableColumnSpec,
} from "./vendor/agent-lark-ui/index.mjs";

export { renderTableElements };
export type { TableColumnSpec };

export const FEISHU_CARD_MAX_BYTES = 28 * 1024;
export const FEISHU_CARD_MAX_COMPONENTS = 200;
export const FALLBACK_MARKDOWN_MAX_CHARS = 20_000;
export const HEADER_TITLE_MAX_CHARS = 40;

export type FeishuCardLevel = "working" | "info" | "action" | "error" | "done" | "neutral";
export type FeishuHeaderTemplate = "blue" | "orange" | "red" | "green" | "grey" | "default";

export interface FeishuCardPayload {
  schema: "2.0";
  config: {
    update_multi: true;
    width_mode: "default";
    enable_forward?: boolean;
    summary?: { content: string };
  };
  header?: {
    title: { tag: "plain_text"; content: string };
    subtitle?: { tag: "plain_text"; content: string };
    template: FeishuHeaderTemplate;
    text_tag_list?: Array<{ tag: "text_tag"; text: { tag: "plain_text"; content: string }; color: string }>;
  };
  body: {
    direction: "vertical";
    padding: string;
    vertical_spacing: string;
    elements: Array<Record<string, unknown>>;
  };
}

export interface RenderedFeishuCard {
  card: FeishuCardPayload;
  cardJson: string;
  fallbackMarkdown: string;
  tier: 0 | 1 | 2 | 3;
}

const EMAIL_RE = /(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}/g;
const SAFE_URL_RE = /^https?:\/\/[^\s"'<>]+$/i;
const REDACTED = "[redacted]";
const PRIVATE_KEY_RE = /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)/g;
const AUTH_SCHEME_RE = /((?:proxy-)?authorization["'`]?\s*[:=]\s*["'`]?)([A-Za-z][A-Za-z0-9-]*\s+)?[A-Za-z0-9._~+/=-]{8,}/gi;
const URL_PASSWORD_RE = /(?<![\w+.-])([a-z][a-z0-9+.-]*:\/\/[^\s/:@]*):([^\s/@]+)@/gi;
const TOKEN_FORMATS: ReadonlyArray<readonly [RegExp, string]> = [
  [/\bsk-[A-Za-z0-9_-]{16,}/g, "sk-[redacted]"],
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
const SECRET_WORDS =
  "token|secret|passw(?:or)?d|api[_-]?key|access[_-]?key|private[_-]?key|credential|cookie|signing[_-]?key|client[_-]?key";
const NOT_A_SECRET_SUFFIX =
  "(?![-_](?:file|path|name|id|type|url|uri|dir|directory|handler|helper|cmd|command|script|source|mode|algorithm|alg)(?![A-Za-z0-9_]))";
const SETTING_VALUE = "(?!(?:true|false|none|null|yes|no)(?![A-Za-z0-9_]))";
const SECRET_ASSIGNMENT_RE = new RegExp(
  `(?<![A-Za-z0-9_-])("?)((?:[A-Za-z0-9_-]*(?:${SECRET_WORDS})[A-Za-z0-9_-]*))\\1(\\s*[:=]\\s*)(["'\`]?)${SETTING_VALUE}(?!\\s)([^\\s"'\`&|;<>,)]{3,})`,
  "gi",
);
const SECRET_OPTION_RE = new RegExp(
  `(?<![A-Za-z0-9_-])(-{1,2}[A-Za-z0-9_-]*(?:${SECRET_WORDS})${NOT_A_SECRET_SUFFIX}[A-Za-z0-9_-]*)(\\s+)(["'\`]?)${SETTING_VALUE}(?!\\s)([^\\s"'\`&|;<>,)]{3,})`,
  "gi",
);

export function maskFeishuEmails(text: string): string {
  return !text || !text.includes("@") ? text : text.replace(EMAIL_RE, "[email]");
}

export function maskFeishuSecrets(text: string): string {
  if (!text) return text;
  let masked = text.replace(PRIVATE_KEY_RE, "[redacted private key]").replace(AUTH_SCHEME_RE, "$1$2[redacted]");
  for (const [pattern, replacement] of TOKEN_FORMATS) masked = masked.replace(pattern, replacement);
  return masked
    .replace(URL_PASSWORD_RE, "$1:[redacted]@")
    .replace(SECRET_OPTION_RE, "$1$2$3[redacted]")
    .replace(SECRET_ASSIGNMENT_RE, `$1$2$1$3$4${REDACTED}`);
}

export function headerTemplateFor(level: FeishuCardLevel): FeishuHeaderTemplate {
  return level === "action" ? "orange" : level === "error" ? "red" : level === "done" ? "green" : level === "neutral" ? "grey" : "blue";
}

export function tagColorFor(level: FeishuCardLevel): string {
  return level === "action" ? "orange" : level === "error" ? "red" : level === "done" ? "green" : level === "neutral" ? "neutral" : "blue";
}

export const oneLine = (text: string): string => text.replace(/\s+/g, " ").trim();

export function clipOneLine(text: string, max = 120): string {
  const chars = [...oneLine(text)];
  return chars.length <= max ? chars.join("") : `${chars.slice(0, Math.max(0, max - 1)).join("").trimEnd()}…`;
}

export function clipRunes(text: string, max: number, suffix = "…"): string {
  if (max <= 0) return "";
  const runes = [...text];
  if (runes.length <= max) return text;
  const suffixRunes = [...suffix];
  return runes.slice(0, Math.max(0, max - suffixRunes.length)).join("") + suffix;
}

export function clipCardTitle(title: string, fallback = "LoopX"): string {
  return clipRunes(oneLine(maskFeishuEmails(title || fallback)) || fallback, HEADER_TITLE_MAX_CHARS);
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
  const trimmed = url?.trim() ?? "";
  return trimmed && SAFE_URL_RE.test(trimmed) ? trimmed : null;
}

export interface FenceState {
  char: "`" | "~";
  len: number;
  header: string;
  quoted: boolean;
  at?: number;
}

const BLOCK_QUOTE_LINE_RE = /^ {0,3}>/;
const FENCE_LINE_RE = /^( {0,3}> ?)? {0,3}(`{3,}|~{3,})(.*)$/;

export function nextFenceState(line: string, open: FenceState | null, lineOffset?: number): FenceState | null {
  if (open?.quoted && !BLOCK_QUOTE_LINE_RE.test(line)) open = null;
  const match = FENCE_LINE_RE.exec(line);
  if (!match) return open;
  const quoted = Boolean(match[1]);
  const marker = match[2]!;
  const rest = match[3]!.trim();
  const char = marker[0] as "`" | "~";
  if (!open) {
    if (char === "`" && rest.includes("`")) return open;
    return { char, len: marker.length, header: `${marker}${rest}`, quoted, ...(lineOffset !== undefined ? { at: lineOffset } : {}) };
  }
  return char === open.char && marker.length >= open.len && rest === "" ? null : open;
}

export function openFenceAt(text: string, cut: number): { at: number; mark: string; quoted: boolean } | null {
  let open: FenceState | null = null;
  let at = 0;
  for (const line of text.split("\n")) {
    if (at >= cut) break;
    open = nextFenceState(line, open, at);
    at += line.length + 1;
  }
  if (!open) return null;
  return { at: open.at ?? 0, mark: `${open.quoted ? "> " : ""}${open.char.repeat(open.len)}`, quoted: open.quoted };
}

export function closeOpenFence(text: string, trailingNewline = true): string {
  const open = openFenceAt(text, text.length);
  return open ? `${text}\n${open.mark}${trailingNewline ? "\n" : ""}` : text;
}

export function splitMarkdownSafe(text: string, maxChars: number): { head: string; tail: string } {
  if ([...text].length <= maxChars) return { head: text, tail: "" };
  const lines = text.split("\n");
  const headLines: string[] = [];
  let usedRunes = 0;
  let open: FenceState | null = null;
  let fenceStartIndex = -1;
  let splitIndex = -1;

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]!;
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
    if (!open && line.trim() === "" && usedRunes >= Math.floor(maxChars * 0.45) && i + 1 < lines.length) {
      splitIndex = i + 1;
      break;
    }
  }

  if (splitIndex === -1 && headLines.length === 1 && usedRunes > maxChars) {
    const first = headLines[0]!;
    if (nextFenceState(first, null)) return { head: "", tail: text };
    const runes = [...first];
    return {
      head: runes.slice(0, maxChars).join(""),
      tail: [runes.slice(maxChars).join(""), ...lines.slice(1)].filter(Boolean).join("\n"),
    };
  }
  if (splitIndex === -1) return { head: text, tail: "" };
  if (open && fenceStartIndex > 0) {
    const beforeFence = headLines.slice(0, fenceStartIndex).join("\n").trimEnd();
    if (beforeFence.length > 0) return { head: beforeFence, tail: lines.slice(fenceStartIndex).join("\n").trimStart() };
  }
  if (open) {
    const prefix = open.quoted ? "> " : "";
    return {
      head: [...headLines, `${prefix}${open.char.repeat(open.len)}`].join("\n"),
      tail: [`${prefix}${open.header}`, ...lines.slice(splitIndex)].join("\n"),
    };
  }
  return { head: headLines.join("\n").trimEnd(), tail: lines.slice(splitIndex).join("\n").trimStart() };
}

export function clipMarkdownSafe(text: string, maxChars: number, suffix = "\n…"): string {
  const runes = [...text];
  if (runes.length <= maxChars) return text;
  const budget = Math.max(16, maxChars - ([...suffix].length + 6));
  const { head } = splitMarkdownSafe(text, budget);
  if (head) return `${head.trimEnd()}${suffix}`;
  let clipped = runes.slice(0, budget).join("").trimEnd();
  let open: FenceState | null = null;
  for (const line of clipped.split("\n")) open = nextFenceState(line, open);
  if (open) clipped += `\n${open.quoted ? "> " : ""}${open.char.repeat(open.len)}`;
  return `${clipped}${suffix}`;
}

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
      rest = "";
      break;
    }
    const { head, tail } = splitMarkdownSafe(rest, chunkChars);
    if (!head) {
      chunks.push(clipMarkdownSafe(rest, chunkChars, "…"));
      return { chunks, clipped: true };
    }
    chunks.push(head);
    rest = tail.trim();
  }
  return { chunks, clipped: rest.length > 0 };
}

export function countCardComponents(elements: readonly unknown[]): number {
  let count = 0;
  for (const raw of elements) {
    if (!raw || typeof raw !== "object") continue;
    const el = raw as Record<string, unknown>;
    count += 1;
    if (Array.isArray(el.elements)) count += countCardComponents(el.elements);
    if (Array.isArray(el.columns)) count += countCardComponents(el.columns);
  }
  return count;
}

export function cardByteLength(card: Record<string, unknown> | FeishuCardPayload): number {
  return Buffer.byteLength(JSON.stringify(card), "utf8");
}

export function fitsFeishuCardBudget(
  card: FeishuCardPayload,
  maxBytes = FEISHU_CARD_MAX_BYTES,
  maxComponents = FEISHU_CARD_MAX_COMPONENTS,
): boolean {
  return cardByteLength(card) <= maxBytes && countCardComponents(card.body.elements) <= maxComponents;
}

export const cardFitsBudget = fitsFeishuCardBudget;

export function makeCard(
  title: string,
  level: FeishuCardLevel,
  elements: Array<Record<string, unknown>>,
  opts: { subtitle?: string; tag?: string; summary?: string; enableForward?: boolean } = {},
): FeishuCardPayload {
  const safeTitle = clipCardTitle(title);
  const safeSummary = oneLine(maskFeishuEmails(opts.summary ?? safeTitle));
  const safeSubtitle = opts.subtitle ? clipRunes(oneLine(maskFeishuEmails(opts.subtitle)), 80) : "";
  const safeTag = opts.tag ? clipRunes(oneLine(maskFeishuEmails(opts.tag)), 20) : "";
  return {
    schema: "2.0",
    config: {
      update_multi: true,
      width_mode: "default",
      ...(opts.enableForward !== undefined ? { enable_forward: opts.enableForward } : {}),
      ...(safeSummary ? { summary: { content: clipRunes(safeSummary, 100) } } : {}),
    },
    header: {
      title: { tag: "plain_text", content: safeTitle },
      ...(safeSubtitle ? { subtitle: { tag: "plain_text", content: safeSubtitle } } : {}),
      template: headerTemplateFor(level),
      ...(safeTag ? { text_tag_list: [{ tag: "text_tag", text: { tag: "plain_text", content: safeTag }, color: tagColorFor(level) }] } : {}),
    },
    body: { direction: "vertical", padding: "12px 12px 12px 12px", vertical_spacing: "8px", elements },
  };
}

export const mdElement = (content: string): Record<string, unknown> => ({ tag: "markdown", content: maskFeishuEmails(content) });
export const noteElement = (content: string): Record<string, unknown> => ({
  tag: "markdown",
  content: `<font color='grey'>${maskFeishuEmails(content)}</font>`,
});

export function hrElement(): Record<string, unknown> {
  return { tag: "hr" };
}

export function callbackButton(
  label: string,
  value: Record<string, string>,
  type: "primary_filled" | "default" | "danger" = "default",
  width?: "default" | "fill",
): Record<string, unknown> {
  return {
    tag: "button",
    text: { tag: "plain_text", content: clipRunes(oneLine(maskFeishuEmails(label)), 40) },
    type,
    size: "small",
    ...(width ? { width } : {}),
    behaviors: [{ type: "callback", value }],
  };
}

export function openUrlButton(
  label: string,
  url: string,
  type: "primary_filled" | "default" = "default",
): Record<string, unknown> {
  return {
    tag: "button",
    text: { tag: "plain_text", content: clipRunes(oneLine(maskFeishuEmails(label)), 40) },
    type,
    size: "small",
    behaviors: [{ type: "open_url", default_url: url, pc_url: url, ios_url: url, android_url: url }],
  };
}

export function buttonRow(buttons: Array<Record<string, unknown>>): Record<string, unknown> | null {
  if (!buttons.length) return null;
  if (buttons.length === 1) return buttons[0]!;
  return {
    tag: "column_set",
    flex_mode: "flow",
    horizontal_align: "left",
    horizontal_spacing: "8px",
    columns: buttons.map((btn) => ({ tag: "column", width: "auto", vertical_align: "center", elements: [btn] })),
  };
}

export function metricColumnSet(items: ReadonlyArray<{ label: string; value: string }>): Record<string, unknown> {
  const flexMode = items.length === 2 ? "bisect" : items.length === 3 ? "trisect" : "none";
  return {
    tag: "column_set",
    flex_mode: flexMode,
    horizontal_spacing: "8px",
    columns: items.map((item) => ({
      tag: "column",
      width: "weighted",
      weight: 1,
      vertical_align: "top",
      elements: [mdElement(`<font color='grey'>${item.label}</font>\n**${item.value}**`)],
    })),
  };
}

export function rowSplitColumnSet(leftMarkdown: string, rightElement: Record<string, unknown>): Record<string, unknown> {
  return {
    tag: "column_set",
    flex_mode: "none",
    horizontal_spacing: "8px",
    horizontal_align: "left",
    columns: [
      {
        tag: "column",
        width: "weighted",
        weight: 4,
        vertical_align: "center",
        elements: [mdElement(leftMarkdown)],
      },
      {
        tag: "column",
        width: "auto",
        vertical_align: "center",
        elements: [rightElement],
      },
    ],
  };
}

export interface AdaptiveActionOption {
  label: string;
  description?: string;
  value: Record<string, string>;
  type: "primary_filled" | "default" | "danger";
  rowSplitButtonLabel?: string;
}

const ROW_SPLIT_INDEX_LABELS = ["1", "2", "3", "4", "5", "6"] as const;

/**
 * Renders action buttons using agent-lark-ui's 3-tier Desktop + Mobile adaptive layout
 * (`horizontal` | `vertical` | `row_split`) while emitting LoopX's native callback values directly.
 */
export function adaptiveActionButtons(options: readonly AdaptiveActionOption[]): Array<Record<string, unknown>> {
  if (options.length === 0) return [];
  const mode = resolveButtonLayoutMode(
    options.map((opt) => ({ label: opt.label, description: opt.description })),
  );
  // Duplicate visible labels (for example two choices both named "是") cannot be
  // told apart in button rows; prefix ordinals so every choice stays clickable
  // and matches the numbered text-reply fallback. Row-split already shows ordinals.
  const displayedLabels = options.map((opt) => clipRunes(oneLine(maskFeishuEmails(opt.label)), 40));
  const hasDuplicateLabels = new Set(displayedLabels.map((label) => label.toLowerCase())).size < displayedLabels.length;
  const displayLabel = (opt: AdaptiveActionOption, idx: number): string =>
    hasDuplicateLabels ? `${idx + 1}. ${clipRunes(displayedLabels[idx]!, 35)}` : opt.label;
  if (mode === "horizontal") {
    const row = buttonRow(options.map((opt, idx) => callbackButton(displayLabel(opt, idx), opt.value, opt.type, "default")));
    return row ? [row] : [];
  }
  if (mode === "vertical") {
    return options.map((opt, idx) => callbackButton(displayLabel(opt, idx), opt.value, opt.type, "fill"));
  }
  // Pattern A1 row_split: multi-line left description + compact right button, separated by native hr.
  const elements: Array<Record<string, unknown>> = [];
  options.forEach((opt, idx) => {
    const num = ROW_SPLIT_INDEX_LABELS[idx] ?? String(idx + 1);
    const safeLabel = clipRunes(oneLine(maskFeishuEmails(opt.label)), 80);
    const safeDesc = opt.description ? clipRunes(oneLine(maskFeishuEmails(opt.description)), 160) : "";
    const leftMd = safeDesc
      ? `**${num} ${safeLabel}**\n<font color='grey'>${safeDesc}</font>`
      : `**${num}** ${safeLabel}`;
    const btnLabel = opt.rowSplitButtonLabel ?? `选 ${num}`;
    elements.push(hrElement());
    elements.push(rowSplitColumnSet(leftMd, callbackButton(btnLabel, opt.value, opt.type, "default")));
  });
  return elements;
}

const TABLE_CONTROL_CHAR_RE = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f]/g;
// CommonMark thematic break: up to three spaces of indent; `---`, `***` or `___` (spaces/tabs allowed).
const HR_LINE_RE = /^ {0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$/;
// A run of `=` or `-` at top level directly under a paragraph is a setext heading underline, not an hr.
const SETEXT_UNDERLINE_RE = /^ {0,3}(?:=+|-+)[ \t]*$/;
// Four leading columns of indent (spaces, or 0-3 spaces followed by a tab to a 4-column
// tab stop) open a CommonMark indented code block, never a top-level table / hr.
const INDENTED_CODE_RE = /^(?: {4}| {0,3}\t)/;
const NON_PARAGRAPH_PREFIX_RE = /^ {0,3}(?:#{1,6}(?:[ \t]|$)|>|(?:[-+*]|\d{1,9}[.)])[ \t])/;

function isIndentedCodeLine(line: string): boolean {
  return INDENTED_CODE_RE.test(line);
}

function isTopLevelParagraphLine(line: string): boolean {
  if (!line.trim()) return false;
  if (isIndentedCodeLine(line)) return false;
  if (FENCE_LINE_RE.test(line) || HR_LINE_RE.test(line)) return false;
  return !NON_PARAGRAPH_PREFIX_RE.test(line);
}

function parseGfmPipeRow(line: string): string[] | null {
  if (!line.includes("|")) return null;
  let trimmed = line.trim();
  if (!trimmed) return null;
  if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
  if (trimmed.endsWith("|") && !trimmed.endsWith("\\|")) trimmed = trimmed.slice(0, -1);
  const cells: string[] = [];
  let current = "";
  for (let i = 0; i < trimmed.length; i++) {
    const ch = trimmed[i];
    if (ch === "\\" && trimmed[i + 1] === "|") {
      current += "|";
      i += 1;
      continue;
    }
    if (ch === "|") {
      cells.push(current.trim());
      current = "";
      continue;
    }
    current += ch;
  }
  cells.push(current.trim());
  return cells.length >= 2 ? cells : null;
}

function parseGfmDelimiterRow(line: string, expectedCols: number): Array<"left" | "center" | "right"> | null {
  const cells = parseGfmPipeRow(line);
  if (!cells || cells.length !== expectedCols) return null;
  const aligns: Array<"left" | "center" | "right"> = [];
  for (const cell of cells) {
    if (!/^:?-{3,}:?$/.test(cell)) return null;
    const left = cell.startsWith(":");
    const right = cell.endsWith(":");
    aligns.push(left && right ? "center" : right ? "right" : "left");
  }
  return aligns;
}

function sanitizeTableCell(text: string): string {
  return maskFeishuEmails(text).replace(TABLE_CONTROL_CHAR_RE, "").trim();
}

interface MarkdownContainerState {
  listContentIndents: number[];
  blockquoteActive: boolean;
}

const LIST_MARKER_LINE_RE = /^( *)([-+*]|\d{1,9}[.)])([ \t]+|$)/;

function leadingMarkdownIndentColumns(line: string): number {
  let cols = 0;
  for (const ch of line) {
    if (ch === " ") cols += 1;
    else if (ch === "\t") cols += 4 - (cols % 4);
    else break;
  }
  return cols;
}

function stripBlockquotePrefix(line: string): { quoted: boolean; content: string } {
  let content = line;
  let quoted = false;
  for (;;) {
    const match = /^ {0,3}> ?/.exec(content);
    if (!match) break;
    quoted = true;
    content = content.slice(match[0].length);
  }
  return { quoted, content };
}

function updateMarkdownContainerContext(
  state: MarkdownContainerState,
  line: string,
): { inList: boolean; inBlockquote: boolean } {
  if (!line.trim()) {
    state.blockquoteActive = false;
    return { inList: false, inBlockquote: false };
  }
  const { quoted, content } = stripBlockquotePrefix(line);
  if (quoted) state.blockquoteActive = true;
  else if (state.blockquoteActive && leadingMarkdownIndentColumns(line) === 0) state.blockquoteActive = false;
  const marker = LIST_MARKER_LINE_RE.exec(content);
  if (marker) {
    const markerIndent = leadingMarkdownIndentColumns(marker[1]!);
    const afterMarker = markerIndent + marker[2]!.length;
    const spacing = marker[3] ?? "";
    let spacingColumns = 0;
    for (const ch of spacing) {
      spacingColumns += ch === " " ? 1 : 4 - ((afterMarker + spacingColumns) % 4);
    }
    const contentIndent = afterMarker + (!spacing ? 1 : spacingColumns >= 5 ? 1 : spacingColumns);
    while (
      state.listContentIndents.length > 0 &&
      state.listContentIndents[state.listContentIndents.length - 1]! > markerIndent
    ) {
      state.listContentIndents.pop();
    }
    state.listContentIndents.push(contentIndent);
  } else {
    const indent = leadingMarkdownIndentColumns(content);
    while (
      state.listContentIndents.length > 0 &&
      indent < state.listContentIndents[state.listContentIndents.length - 1]!
    ) {
      state.listContentIndents.pop();
    }
  }
  return {
    inList: state.listContentIndents.length > 0,
    inBlockquote: state.blockquoteActive,
  };
}

/**
 * Minimal-adaptation Markdown → native Card 2.0 converter.
 * Leaves ordinary Markdown (and everything inside fenced code blocks) intact as Card 2.0 `markdown`,
 * converting only GFM tables via `renderTableElements` (native `table` / `kv_cards` / `wide_fallback`)
 * and top-level horizontal rules into native `hr` elements.
 */
export function renderMarkdownElements(markdown: string): Array<Record<string, unknown>> {
  const normalized = markdown.replace(/\r\n?/g, "\n");
  const lines = normalized.split("\n");
  const elements: Array<Record<string, unknown>> = [];
  let mdBuffer: string[] = [];
  let openFence: FenceState | null = null;
  const containerState: MarkdownContainerState = { listContentIndents: [], blockquoteActive: false };

  const flushMd = () => {
    const text = mdBuffer.join("\n").trim();
    mdBuffer = [];
    if (text) elements.push(mdElement(text));
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]!;
    const prevFence = openFence;
    openFence = nextFenceState(line, openFence);
    if (prevFence || openFence) {
      mdBuffer.push(line);
      continue;
    }

    const indentedCode = isIndentedCodeLine(line);
    const containerContext = updateMarkdownContainerContext(containerState, line);

    // Top-level horizontal rule -> native Card 2.0 hr (avoid leading/duplicate hr).
    // `---` directly under a paragraph is a setext heading underline, not an hr; a rule
    // inside a list item or blockquote container is likewise not a top-level hr.
    const previousLine = mdBuffer.length > 0 ? mdBuffer[mdBuffer.length - 1]! : "";
    const setextUnderline = SETEXT_UNDERLINE_RE.test(line) && isTopLevelParagraphLine(previousLine);
    if (
      !indentedCode &&
      !containerContext.inList &&
      !containerContext.inBlockquote &&
      !setextUnderline &&
      HR_LINE_RE.test(line)
    ) {
      flushMd();
      if (elements.length > 0 && elements[elements.length - 1]!.tag !== "hr") {
        elements.push(hrElement());
      }
      continue;
    }

    // GFM Markdown table -> native Card 2.0 adaptive table elements.
    // 4-space-indented lines are code blocks, not top-level table rows.
    if (
      !indentedCode &&
      !containerContext.inList &&
      !containerContext.inBlockquote &&
      i + 2 < lines.length &&
      !isIndentedCodeLine(lines[i + 1]!)
    ) {
      const headerCells = parseGfmPipeRow(line);
      const aligns = headerCells ? parseGfmDelimiterRow(lines[i + 1]!, headerCells.length) : null;
      if (headerCells && aligns && headerCells.some((cell) => cell.trim() !== "")) {
        const bodyRows: string[][] = [];
        let j = i + 2;
        while (j < lines.length) {
          const rowLine = lines[j]!;
          if (!rowLine.trim() || nextFenceState(rowLine, null) || isIndentedCodeLine(rowLine)) break;
          const parsedRow = parseGfmPipeRow(rowLine);
          if (!parsedRow) break;
          bodyRows.push(parsedRow);
          j += 1;
        }
        if (bodyRows.length > 0) {
          const columns: TableColumnSpec[] = headerCells.map((cell, colIdx) => ({
            name: `c${colIdx}`,
            display_name: clipRunes(oneLine(sanitizeTableCell(cell)) || `列${colIdx + 1}`, 60),
            data_type: "text",
            horizontal_align: aligns[colIdx],
          }));
          const rows = bodyRows.map((row) => {
            const record: Record<string, string> = {};
            columns.forEach((col, colIdx) => {
              record[col.name] = sanitizeTableCell(row[colIdx] ?? "");
            });
            return record;
          });
          try {
            const tableElements = renderTableElements({
              columns,
              rows,
              page_size: Math.min(10, Math.max(1, rows.length)),
              row_height: "low",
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
  while (elements.length > 0 && elements[elements.length - 1]!.tag === "hr") {
    elements.pop();
  }
  return elements.length > 0 ? elements : [mdElement(markdown)];
}

export function collapsiblePanel(title: string, elements: Array<Record<string, unknown>>, expanded = false): Record<string, unknown> {
  return {
    tag: "collapsible_panel",
    expanded,
    header: { title: { tag: "plain_text", content: clipRunes(oneLine(maskFeishuEmails(title)), 60) } },
    border: { color: "grey", corner_radius: "5px" },
    vertical_spacing: "8px",
    padding: "8px 12px 8px 12px",
    elements,
  };
}

export function finalizeCard(card: FeishuCardPayload, fallbackMarkdown: string, tier: 0 | 1 | 2 | 3): RenderedFeishuCard {
  return { card, cardJson: JSON.stringify(card), fallbackMarkdown: maskFeishuEmails(fallbackMarkdown), tier };
}

export function boundedFallback(text: string, threadUrl?: string): string {
  const masked = maskFeishuEmails(text);
  const url = safeHttpUrl(threadUrl);
  const link = url ? `\n\n打开：${url}` : "";
  return masked.length <= FALLBACK_MARKDOWN_MAX_CHARS
    ? masked
    : `${clipMarkdownSafe(masked, FALLBACK_MARKDOWN_MAX_CHARS, "")}\n\n…（已截断）${link}`;
}
