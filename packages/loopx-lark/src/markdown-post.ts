/**
 * Canonical Lark Markdown post presentation, emphasis boundary normalization,
 * exact UTF-8 byte-budget post splitting, and preview/readback verification.
 * Migrated from Python `loopx/extensions/lark/presentation/markdown_post.py`
 * and `markdown_parts.py` as the single cross-stack source of truth.
 */

import {
  LARK_POST_REQUEST_MAX_BYTES, LarkOutboundTextError, larkReadbackMatchesOutbound, replyParentsMatch, replyPlacementMatches,
  larkPreviewBody, normalizeLarkOutboundText, presentLarkConversationText, textPreviewBodyMatches, validateLarkTextRequestSize,
} from "./outbound-readback.ts";

const FENCE_OPEN_RE = /^ {0,3}(`{3,}|~{3,})/;
const FENCE_OPEN_LINE_RE = /^ {0,3}(`{3,}|~{3,})[^\n]*\n/;
const FENCE_CLOSE_RE = /^ {0,3}(`{3,}|~{3,})\s*$/;
const TABLE_SEP_RE = /^[ |:\-]+\n?$/;
const INLINE_IMG_LINE_RE = /^!\[Image\]\((img_[A-Za-z0-9_-]{1,240})\)$/;
const FILE_KEY_RE = /^file_[A-Za-z0-9_-]{1,240}$/;
const UNICODE_PUNCT_OR_SYM_RE = /^[\p{P}\p{S}]$/u;
const UNICODE_SYM_RE = /^\p{S}$/u;
const UNICODE_ALNUM_RE = /^[\p{L}\p{N}]$/u;
const UNICODE_SPACE_RE = /^\s$/u;

function splitLinesKeepEnds(text: string): string[] {
  if (!text) return [];
  const matches = text.match(/[^\r\n]*(?:\r\n|\r|\n)?/g) ?? [];
  return matches.filter((m) => m.length > 0);
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function escapeJsonAscii(value: string): string {
  // Match Python json.dumps(str, ensure_ascii=True) for non-ASCII BMP/astral chars.
  return JSON.stringify(value).replace(/[\u007f-\uffff]/g, (ch) => {
    return "\\u" + ch.charCodeAt(0).toString(16).padStart(4, "0");
  });
}

function pythonCompactJson(value: unknown): string {
  return JSON.stringify(value);
}

function normalizeStrongLine(line: string): string {
  const edits: Array<[number, number, string]> = [];
  let opening: number | null = null;
  let ticks = 0;
  let opaqueEnd = 0;
  let cursor = 0;

  while (cursor < line.length) {
    const ch = line[cursor];
    if (ch === "\\" && ticks === 0) {
      cursor += 2;
      continue;
    }
    if (ch === "`") {
      let end = cursor + 1;
      while (end < line.length && line[end] === "`") end += 1;
      const size = end - cursor;
      if (ticks === 0) {
        ticks = size;
      } else if (size === ticks) {
        ticks = 0;
        opaqueEnd = end;
      }
      cursor = end;
      continue;
    }
    if (ticks === 0 && line.startsWith("](", cursor)) {
      let depth = 1;
      cursor += 2;
      while (cursor < line.length && depth > 0) {
        if (line[cursor] === "\\") {
          cursor += 2;
          continue;
        }
        if (line[cursor] === "(") depth += 1;
        else if (line[cursor] === ")") depth -= 1;
        cursor += 1;
      }
      opaqueEnd = cursor;
      continue;
    }
    if (ticks !== 0 || ch !== "*") {
      cursor += 1;
      continue;
    }
    let end = cursor + 1;
    while (end < line.length && line[end] === "*") end += 1;
    if (end - cursor !== 2) {
      cursor = end;
      continue;
    }
    if (opening === null) {
      if (end < line.length && !UNICODE_SPACE_RE.test(line[end])) {
        opening = end;
      }
    } else if (cursor > opening && !UNICODE_SPACE_RE.test(line[cursor - 1])) {
      let suffix = cursor;
      const floor = Math.max(opening, opaqueEnd);
      while (
        suffix > floor &&
        UNICODE_PUNCT_OR_SYM_RE.test(line[suffix - 1]) &&
        !"`*_\\".includes(line[suffix - 1])
      ) {
        suffix -= 1;
      }
      if (
        suffix < cursor &&
        suffix > opening &&
        !UNICODE_SPACE_RE.test(line[suffix - 1]) &&
        end < line.length
      ) {
        const nextChar = line[end];
        const isNonAsciiSym = nextChar.charCodeAt(0) > 0x7f && UNICODE_SYM_RE.test(nextChar);
        if (UNICODE_ALNUM_RE.test(nextChar) || isNonAsciiSym) {
          edits.push([suffix, end, "**" + line.slice(suffix, cursor)]);
        }
      }
      opening = null;
    }
    cursor = end;
  }

  if (edits.length === 0) return line;
  const chunks: string[] = [];
  let pos = 0;
  for (const [start, end, replacement] of edits) {
    chunks.push(line.slice(pos, start), replacement);
    pos = end;
  }
  chunks.push(line.slice(pos));
  return chunks.join("");
}

function mapProse(lines: string[], rewrite: (line: string) => string): string {
  const out: string[] = [];
  let fence: [string, number] | null = null;
  for (const line of lines) {
    const match = FENCE_OPEN_RE.exec(line);
    if (fence !== null) {
      out.push(line);
      if (
        match &&
        match[1][0] === fence[0] &&
        match[1].length >= fence[1] &&
        line.slice(match[0].length).trim().length === 0
      ) {
        fence = null;
      }
      continue;
    }
    if (match) {
      fence = [match[1][0], match[1].length];
      out.push(line);
      continue;
    }
    out.push(rewrite(line));
  }
  return out.join("");
}

/** Repair paired strong spans at Feishu post renderer punctuation boundaries. */
export function normalizeLarkMarkdownEmphasis(text: string): string {
  if (!text.includes("**")) return text;
  return mapProse(splitLinesKeepEnds(text), normalizeStrongLine);
}

const ANSWER_IMAGE = /(?<!\\)!\[([^\]\n]*)\]\(\s*(?:<([^<>\n]+)>|([^\s<>()]+))(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'))?\s*\)/g;
const CODE_SPAN = /(?<!\x60)(\x60+)(?!\x60).*?(?<!\x60)\1(?!\x60)/g;

/** Extract once per answer. Source and download permissions stay with the original worker. */
export function privateAnswerImages({ text, view }: {
  text: string; view: "answer" | "progress" | "historical";
}): [string, string[]] {
  const targets = new Map<string, number>();
  const rewrite = (part: string) => part.replace(ANSWER_IMAGE, (_, alt, bracketed, plain) => {
    const url: string = bracketed ?? plain;
    if (!targets.has(url)) targets.set(url, targets.size + 1);
    const caption = alt || "图片 " + targets.get(url);
    if (!url.startsWith("https://")) return caption;
    return "[" + caption + "](" + (url.includes(" ") ? "<" + url + ">" : url) + ")";
  });
  // Preserve Python splitlines(keepends=True), including CRLF and Unicode separators.
  const lines = text.split(/(?<=\r)(?!\n)|(?<=[\n\v\f\x1c-\x1e\x85\u2028\u2029])/);
  const body = mapProse(lines, line => {
    if (line.startsWith("    ") || line.startsWith("\t")) return line;
    let start = 0, result = "";
    for (const span of line.matchAll(CODE_SPAN)) {
      result += rewrite(line.slice(start, span.index)) + span[0];
      start = span.index + span[0].length;
    }
    return result + rewrite(line.slice(start));
  });
  // Historical proof compares the original post, including its image markup.
  return [view === "answer" ? body : presentLarkConversationText(view === "progress" ? body : text), [...targets.keys()]];
}

function markdownRow(text: string) {
  return [{ tag: "md", text: normalizeLarkMarkdownEmphasis(text) }];
}

export function larkMarkdownPostContent(text: string, imageKeys: readonly string[] = []): string {
  const contentRows: unknown[] = [markdownRow(text)];
  for (const key of imageKeys) {
    contentRows.push([{ tag: "img", image_key: key }]);
  }
  return pythonCompactJson({ zh_cn: { content: contentRows } });
}

function singleMarkdownPost(
  rawValue: unknown,
  attachmentKeys: readonly string[] = [],
  imageKeys: readonly string[] = [],
): string | null {
  let value: unknown = rawValue;
  if (typeof value === "string") {
    try {
      value = JSON.parse(value);
    } catch {
      return null;
    }
  }
  if (!isPlainRecord(value)) return null;
  const keys = Object.keys(value).sort();
  const expectedKeys = attachmentKeys.length > 0 ? ["files", "zh_cn"] : ["zh_cn"];
  if (keys.length !== expectedKeys.length || keys.some((k, i) => k !== expectedKeys[i])) {
    return null;
  }
  if (attachmentKeys.length > 0) {
    const files = value.files;
    if (!Array.isArray(files) || files.length !== attachmentKeys.length) return null;
    const extracted = files
      .filter((f): f is Record<string, unknown> => isPlainRecord(f))
      .map((f) => f.key);
    if (
      extracted.length !== attachmentKeys.length ||
      extracted.some((k, i) => k !== attachmentKeys[i])
    ) {
      return null;
    }
  }
  const locale = value.zh_cn;
  if (!isPlainRecord(locale)) return null;
  for (const k of Object.keys(locale)) {
    if (k !== "title" && k !== "content") return null;
  }
  if ((locale.title ?? "") !== "") return null;
  const rows = locale.content;
  if (!Array.isArray(rows) || rows.length !== 1 + imageKeys.length) return null;
  for (let i = 0; i < imageKeys.length; i += 1) {
    const imgRow = rows[i + 1];
    if (!Array.isArray(imgRow) || imgRow.length !== 1) return null;
    const imgNode = imgRow[0];
    if (
      !isPlainRecord(imgNode) ||
      Object.keys(imgNode).length !== 2 ||
      imgNode.tag !== "img" ||
      imgNode.image_key !== imageKeys[i]
    ) {
      return null;
    }
  }
  const firstRow = rows[0];
  if (!Array.isArray(firstRow) || firstRow.length !== 1) return null;
  const node = firstRow[0];
  if (!isPlainRecord(node)) return null;
  const nodeKeys = Object.keys(node).sort();
  if (nodeKeys.length !== 2 || nodeKeys[0] !== "tag" || nodeKeys[1] !== "text") return null;
  return node.tag === "md" && typeof node.text === "string" ? node.text : null;
}

type PostPreview = {
  text: string;
  payload: Record<string, unknown>;
  attachmentKeys?: readonly string[];
  imageKeys?: readonly string[];
};

function postPreviewBodyMatches(body: Record<string, unknown>, preview: PostPreview): boolean {
  return body.msg_type === "post" &&
    singleMarkdownPost(body.content, preview.attachmentKeys, preview.imageKeys) === normalizeLarkMarkdownEmphasis(preview.text);
}

function fitsPost(body: Record<string, unknown>): boolean {
  return Buffer.byteLength(pythonCompactJson(body)) <= LARK_POST_REQUEST_MAX_BYTES;
}

export function prepareLarkPostEdit(value: string): { text: string; content: string } | null {
  const text = normalizeLarkOutboundText(value, { limit: null, preserveFormat: true });
  const content = larkMarkdownPostContent(text);
  return fitsPost({ msg_type: "post", content }) ? { text, content } : null;
}

export function larkMarkdownPreviewMatches(preview: PostPreview): boolean {
  const body = larkPreviewBody(preview.payload);
  return body !== null && postPreviewBodyMatches(body, preview) && fitsPost(body);
}

/** Validate the exact wire body and plan an oversized post in the same call. */
export function planLarkReplyPreview(preview: PostPreview & { markdown: boolean }):
  { parts: null } | { parts: string[]; template: Record<string, unknown> } | null {
  const body = larkPreviewBody(preview.payload);
  if (!body) return null;
  if (!preview.markdown) {
    if (!textPreviewBodyMatches(body, preview.text)) return null;
    validateLarkTextRequestSize(body);
    return { parts: null };
  }
  if (!postPreviewBodyMatches(body, preview)) return null;
  if (fitsPost(body)) return { parts: null };
  const parts = splitLarkMarkdownPosts(preview.text, body);
  if (parts.length < 2) {
    throw new LarkOutboundTextError("provider post serialization cannot fit the rich part plan");
  }
  return { parts, template: body };
}

function unescapeXmlAttr(raw: string): string {
  return raw
    .replace(/&quot;/g, '"')
    .replace(/&apos;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&amp;/g, "&");
}

function parseStrictSelfClosingFileTag(line: string): Record<string, string> | null {
  const trimmed = line.trim();
  // Accept `<file .../>` or `<file ...></file>` with zero child elements, text, or tail.
  const selfClose = /^<file((?:\s+[A-Za-z_:][A-Za-z0-9_.:-]*\s*=\s*(?:"[^"<&]*(?:&(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);[^"<&]*)*"|'[^'<&]*(?:&(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);[^'<&]*)*'))*)\s*(?:\/>|><\/file>)$/.exec(
    trimmed,
  );
  if (!selfClose) return null;
  const attrs: Record<string, string> = {};
  const attrRe = /([A-Za-z_:][A-Za-z0-9_.:-]*)\s*=\s*(?:"([^"]*)"|'([^']*)')/g;
  let m: RegExpExecArray | null;
  while ((m = attrRe.exec(selfClose[1])) !== null) {
    if (m[1] in attrs) return null;
    attrs[m[1]] = unescapeXmlAttr(m[2] ?? m[3] ?? "");
  }
  return attrs;
}

function readbackPost(
  message: Record<string, unknown>,
  attachmentKeys: readonly string[],
  attachmentNames: readonly string[],
  imageKeys: readonly string[],
  authoredRows = false,
): [string, string[]] | null {
  const msgType = message.msg_type !== undefined ? message.msg_type : message.message_type;
  if (msgType !== "post") return null;
  const mentions = message.mentions;
  if (mentions !== undefined && mentions !== null && (!Array.isArray(mentions) || mentions.length > 0)) {
    return null;
  }
  if (attachmentNames.length > 0 && attachmentNames.length !== attachmentKeys.length) return null;

  const body = message.body;
  let actual: unknown = isPlainRecord(body) ? body.content : message.content;
  let files: unknown = [];

  if (isPlainRecord(body) || typeof actual !== "string") {
    if (typeof actual === "string") {
      try {
        actual = JSON.parse(actual);
      } catch {
        return null;
      }
    }
    if (authoredRows && isPlainRecord(actual) && "content_v2" in actual) {
      // A raw paired read carries a rendered preview alongside the authored rows.
      if (Object.keys(actual).some(k => !["title", "content", "content_v2"].includes(k))) return null;
      actual = { zh_cn: { title: actual.title, content: actual.content_v2 } };
    }
    if (isPlainRecord(actual) && attachmentKeys.length > 0) {
      files = actual.files;
    }
    const keys = Array.isArray(files)
      ? files
          .filter((f): f is Record<string, unknown> => isPlainRecord(f))
          .map((f) => String(f.key ?? ""))
      : [];
    actual = singleMarkdownPost(actual, keys, imageKeys);
  } else {
    let textActual = actual;
    if (attachmentKeys.length > 0) {
      const lines = textActual.trimEnd().split(/\r\n|\r|\n/);
      if (lines.length < attachmentKeys.length) return null;
      const tail = lines.slice(lines.length - attachmentKeys.length);
      const parsedTags: Record<string, string>[] = [];
      for (const line of tail) {
        const parsed = parseStrictSelfClosingFileTag(line);
        if (!parsed) return null;
        parsedTags.push(parsed);
      }
      files = parsedTags;
      textActual = lines.slice(0, lines.length - attachmentKeys.length).join("\n").trimEnd();
    }
    if (imageKeys.length > 0) {
      const lines = textActual.trimEnd().split(/\r\n|\r|\n/);
      if (lines.length < imageKeys.length) return null;
      const tail = lines.slice(lines.length - imageKeys.length);
      const matchedKeys: string[] = [];
      for (const line of tail) {
        const m = INLINE_IMG_LINE_RE.exec(line);
        if (!m) return null;
        matchedKeys.push(m[1]);
      }
      if (matchedKeys.some((k, i) => k !== imageKeys[i])) return null;
      textActual = lines.slice(0, lines.length - imageKeys.length).join("\n").trimEnd();
    }
    actual = textActual;
  }

  if (typeof actual !== "string" || !Array.isArray(files) || files.length !== attachmentKeys.length) {
    return null;
  }
  const resolvedKeys: string[] = [];
  for (let i = 0; i < files.length; i += 1) {
    const file = files[i];
    if (!isPlainRecord(file)) return null;
    const key = String(file.key ?? "");
    if (!FILE_KEY_RE.test(key)) return null;
    if (attachmentNames.length > 0) {
      const name = file.name;
      if (name !== attachmentNames[i] && !(name === undefined || name === null ? key === attachmentKeys[i] : false)) {
        return null;
      }
    } else if (key !== attachmentKeys[i]) {
      return null;
    }
    resolvedKeys.push(key);
  }
  return [actual, resolvedKeys];
}

function postTextMatches(actual: string, text: string): boolean {
  return actual.replace(/\r\n/g, "\n").trim() === normalizeLarkMarkdownEmphasis(text);
}

export function larkMarkdownReadbackAttachmentKeys(params: {
  text: string;
  message: Record<string, unknown>;
  attachmentKeys?: readonly string[];
  attachmentNames?: readonly string[];
  imageKeys?: readonly string[];
}): string[] | null {
  const { text, message, attachmentKeys = [], attachmentNames = [], imageKeys = [] } = params;
  const parsed = readbackPost(message, attachmentKeys, attachmentNames, imageKeys);
  if (!parsed) return null;
  const [actual, keys] = parsed;
  return postTextMatches(actual, text) ? keys : null;
}

export function larkMarkdownReadbackMatches(params: {
  text: string;
  message: Record<string, unknown>;
  attachmentKeys?: readonly string[];
  attachmentNames?: readonly string[];
  imageKeys?: readonly string[];
}): boolean {
  return larkMarkdownReadbackAttachmentKeys(params) !== null;
}

/** Require fresh route and content evidence on the post that supplies download keys. */
export function postResourceKeys(params: {
  message: Record<string, unknown>; chatId: string; text: string; keys: string[];
} & (
  | { kind: "file"; names: string[]; sourceId: string; parents: string[] | null }
  | { kind: "image"; botIds?: [string, string] | null }
)): string[] | null {
  const { message, chatId, text, keys } = params;
  if (!chatId || message.chat_id !== chatId || (message.deleted !== undefined && message.deleted !== false)) return null;
  const sender = message.sender;
  // Formatted file replies may omit the sender. Image recovery always requires an App.
  if (params.kind === "image" || sender !== undefined) {
    if (!isPlainRecord(sender) || sender.sender_type !== "app") return null;
    if (params.kind === "image" && params.botIds &&
        (typeof sender.id !== "string" || !sender.id || !params.botIds.includes(sender.id))) return null;
  }
  if (params.kind === "file" && (!params.sourceId || message.message_id === params.sourceId ||
      replyParentsMatch(params.parents, params.sourceId) !== true)) return null;
  try {
    const normalized = normalizeLarkOutboundText(text, { limit: null, preserveFormat: true });
    if (params.kind === "file") {
      return larkMarkdownReadbackAttachmentKeys({
        text: normalized, message, attachmentKeys: keys, attachmentNames: params.names,
      });
    }
    const post = readbackPost(message, [], [], keys, true);
    return post && postTextMatches(post[0], normalized) ? keys : null;
  } catch (error) {
    if (error instanceof LarkOutboundTextError) return null;
    throw error;
  }
}

export function imagePostMatches({ message, chatId, text, imageKeys, botIds }: {
  message: Record<string, unknown>; chatId: string; text: string; imageKeys: string[];
  botIds: [string, string] | null;
}): boolean {
  return postResourceKeys({ kind: "image", message, chatId, text, keys: imageKeys, botIds }) !== null;
}

/** Verify one live observation, including both possible bodies during edit recovery. */
export function verifyLarkReplyReadback(params: {
  route: Parameters<typeof replyPlacementMatches>[0];
  message: Record<string, unknown>;
  text: string;
  markdown: boolean;
  previousText?: string | null;
  editing: boolean;
  attachmentKeys: string[];
  attachmentNames: string[];
  imageKeys: string[];
  verifiedBotAliases: Record<string, string> | null;
}): { placement: boolean | null; matches: boolean; previous: boolean } {
  const { route, message, text, previousText } = params;
  const placement = replyPlacementMatches(route, message, params.editing);
  if (!params.markdown) {
    const matches = larkReadbackMatchesOutbound({
      outboundText: text, message, verifiedBotAliases: params.verifiedBotAliases,
    });
    return { placement, matches, previous: false };
  }
  const post = readbackPost(message, params.attachmentKeys, params.attachmentNames, params.imageKeys);
  const matches = post !== null && postTextMatches(post[0], text);
  const previous = !matches && previousText != null && post !== null && postTextMatches(post[0], previousText);
  return { placement, matches, previous };
}

/** Compute fixed envelope bytes once. Each candidate only changes the escaped text literal. */
function postByteCounter(template: Record<string, unknown>): (text: string) => number {
  let authored: unknown = template.content;
  if (typeof authored === "string") {
    const parsed = JSON.parse(authored);
    const oldText = parsed?.zh_cn?.content?.[0]?.[0]?.text;
    if (typeof oldText === "string") {
      for (const encode of [(value: string) => JSON.stringify(value), escapeJsonAscii]) {
        const literal = encode(oldText);
        if (!authored.includes(literal)) continue;
        // The CLI serializes content inside the outer JSON string. Subtract
        // and add the same pair of quotes to account for this second escaping.
        const fixed = Buffer.byteLength(pythonCompactJson(template)) - Buffer.byteLength(JSON.stringify(literal));
        return text => fixed + Buffer.byteLength(JSON.stringify(encode(normalizeLarkMarkdownEmphasis(text))));
      }
    }
    authored = parsed;
  }
  const content = isPlainRecord(authored) ? authored : {};
  const locale = isPlainRecord(content.zh_cn) && Array.isArray(content.zh_cn.content) ? content.zh_cn : {};
  const tail = Array.isArray(locale.content) ? locale.content.slice(1) : [];
  return text => {
    const post = { ...content, zh_cn: { ...locale, content: [markdownRow(text), ...tail] } };
    return Buffer.byteLength(pythonCompactJson({ ...template, content: pythonCompactJson(post) }));
  };
}

export function postRequestBytes(text: string, template: Record<string, unknown>): number {
  return postByteCounter(template)(text);
}

function splitMarkdownBlocks(text: string): string[] {
  const lines = splitLinesKeepEnds(text);
  const result: string[] = [];
  let index = 0;
  while (index < lines.length) {
    const start = index;
    const fence = FENCE_OPEN_RE.exec(lines[index]);
    if (fence) {
      index += 1;
      while (index < lines.length) {
        const close = FENCE_CLOSE_RE.exec(lines[index]);
        index += 1;
        if (close && close[1][0] === fence[1][0] && close[1].length >= fence[1].length) {
          break;
        }
      }
    } else {
      index += 1;
      while (index < lines.length && lines[index].trim().length > 0 && !FENCE_OPEN_RE.test(lines[index])) {
        index += 1;
      }
    }
    while (index < lines.length && lines[index].trim().length === 0) {
      index += 1;
    }
    result.push(lines.slice(start, index).join(""));
  }
  return result;
}

function protectedInlineSpans(text: string, preserveLinks: boolean): Array<[number, number]> {
  const re = /\\.|(`+)(?:(?!\1)[\s\S])*?\1|!?\[[^\]\n]*\]\((?:\\.|[^)\n])*\)|\*\*[^\n]+?\*\*|__[^\n]+?__/g;
  const tokens = preserveLinks ? new RegExp(re.source + String.raw`|https?://[^\s<>]+`, "gi") : re;
  const spans: Array<[number, number]> = [];
  let m: RegExpExecArray | null;
  while ((m = tokens.exec(text)) !== null) {
    spans.push([m.index, m.index + m[0].length]);
  }
  return spans;
}

function splitTableRows(
  header: string,
  rows: string[],
  fits: (s: string) => boolean,
  firstPrefix: string,
): string[] {
  for (const row of rows) {
    if (!fits(header + row)) {
      throw new LarkOutboundTextError("one rich table row exceeds the provider message bound");
    }
  }
  const parts: string[] = [];
  let prefix = firstPrefix + header;
  if (firstPrefix && !fits(prefix + rows[0])) {
    parts.push(firstPrefix);
    prefix = header;
  }
  let start = 0;
  while (start < rows.length) {
    const remaining = rows.length - start;
    let low = 1;
    let high = Math.min(2, remaining);
    while (low < high) {
      if (!fits(prefix + rows.slice(start, start + high).join(""))) {
        high -= 1;
        break;
      }
      low = high;
      high = Math.min(2 * high, remaining);
    }
    while (low < high) {
      const mid = Math.floor((low + high + 1) / 2);
      if (fits(prefix + rows.slice(start, start + mid).join(""))) {
        low = mid;
      } else {
        high = mid - 1;
      }
    }
    parts.push(prefix + rows.slice(start, start + low).join(""));
    start += low;
    prefix = header;
  }
  return parts;
}

function splitLargeBlock(
  block: string,
  fits: (s: string) => boolean,
  initialFirstPrefix: string,
  preserveRows: boolean,
): string[] {
  const lines = splitLinesKeepEnds(block);
  let prefix = "";
  let suffix = "";
  let body = "";
  let firstPrefix = initialFirstPrefix;

  const fence = FENCE_OPEN_LINE_RE.exec(block);
  if (fence) {
    prefix = fence[0];
    const escapedFence = fence[1].replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const closeRe = new RegExp(`^ {0,3}${escapedFence}\\s*$`, "m");
    const rest = block.slice(fence[0].length);
    const close = closeRe.exec(rest);
    body = close ? rest.slice(0, close.index) : rest;
    suffix = "\n" + fence[1];
  } else if (lines.length >= 3 && lines[0].includes("|") && TABLE_SEP_RE.test(lines[1])) {
    return splitTableRows(lines.slice(0, 2).join(""), lines.slice(2), fits, firstPrefix);
  } else {
    body = block;
    const wrapped = /^(\*\*|__|`+)([\s\S]+)\1\s*$/.exec(block);
    if (wrapped) {
      prefix = wrapped[1];
      suffix = wrapped[1];
      body = wrapped[2];
    }
  }

  const result: string[] = [];
  while (body.length > 0) {
    let low = 0;
    let high = body.length;
    while (low < high) {
      const mid = Math.floor((low + high + 1) / 2);
      // A lone surrogate expands to a JSON escape. Probe only whole code points
      // so the measured byte length increases monotonically.
      const end = (body.codePointAt(mid - 1) ?? 0) > 0xffff ? mid + 1 : mid;
      if (fits((result.length === 0 ? firstPrefix : "") + prefix + body.slice(0, end) + suffix)) {
        low = end;
      } else {
        high = mid - 1;
      }
    }
    let cut = low;
    if (fence) {
      const nl = body.lastIndexOf("\n", cut - 1);
      if (nl >= 0 && nl < cut) {
        cut = nl + 1;
      }
    } else {
      // Keep an entire list row (including bare links) in one post when it fits.
      // An oversized single row still uses the existing inline-span safeguards.
      if (preserveRows && !prefix && cut < body.length) {
        const lineStart = body.lastIndexOf("\n", cut - 1) + 1;
        const canMoveRow = lineStart > 0 || (result.length === 0 && firstPrefix.length > 0);
        if (canMoveRow && /^ {0,3}(?:[-+*]|[0-9]+[.)])[ \t]/.test(body.slice(lineStart))) {
          cut = lineStart;
        }
      }
      for (const [start, end] of protectedInlineSpans(body, preserveRows)) {
        if (start < cut && cut < end) {
          cut = start;
          break;
        }
      }
    }
    if (cut <= 0) {
      if (firstPrefix && result.length === 0) {
        result.push(firstPrefix);
        firstPrefix = "";
        continue;
      }
      throw new LarkOutboundTextError("one rich inline element exceeds the provider message bound");
    }
    result.push((result.length === 0 ? firstPrefix : "") + prefix + body.slice(0, cut) + suffix);
    body = body.slice(cut);
  }
  return result;
}

/** Split rich Markdown post text against Lark's exact UTF-8 JSON request byte ceiling. */
export function splitLarkMarkdownPosts(
  text: string,
  template: Record<string, unknown>,
  maxBytes = LARK_POST_REQUEST_MAX_BYTES,
  preserveRows = true,
): string[] {
  const bytes = postByteCounter(template);
  if (bytes(text) <= maxBytes) {
    return [text];
  }
  const blocks = splitMarkdownBlocks(text);
  let total = 2;
  let pieces: string[] = [];
  while (true) {
    pieces = [];
    let current = "";
    const fits = (body: string): boolean => {
      const marked = `（${total}/${total}）\n\n${body}`;
      return bytes(marked) <= maxBytes;
    };
    for (const block of blocks) {
      if (fits(current + block)) {
        current += block;
        continue;
      }
      if (!fits(block)) {
        pieces.push(...splitLargeBlock(block, fits, current, preserveRows));
        current = "";
      } else {
        if (current) pieces.push(current);
        current = block;
      }
    }
    if (current) pieces.push(current);
    // Only the decimal width of the two counters affects the JSON byte budget.
    // Keep the actual count for the final labels even when no repacking is needed.
    const previousWidth = String(total).length;
    total = pieces.length;
    if (String(total).length === previousWidth) break;
  }
  const parts = pieces.map((part, idx) => `（${idx + 1}/${total}）\n\n${part}`);
  if (parts.some((part) => bytes(part) > maxBytes)) {
    throw new LarkOutboundTextError("rich part exceeds the provider request bound");
  }
  return parts;
}

// The extension host supplies one JSON argument to each named export.
export function renderMarkdownPost({ text, imageKeys }: { text: string; imageKeys: string[] }): string {
  return larkMarkdownPostContent(text, imageKeys);
}

type PostRequest = { text: string; template: Record<string, unknown> };

export function measureMarkdownRequest({ text, template }: PostRequest): number {
  return postRequestBytes(text, template);
}

export function splitMarkdownRequest({ text, template, maxBytes }: PostRequest & { maxBytes?: number }): string[] {
  return splitLarkMarkdownPosts(text, template, maxBytes);
}

// Only journal shape crosses this boundary. The host keeps provider locators,
// checks their receipts and compares the snapshot again under the write lock.
type Recovery = PostRequest & {
  legacySplit?: boolean;
  count: number; sent: number; positions: string[]; started?: number;
  cursor: boolean; matches: boolean; completed: boolean; attempted: boolean;
  direct: boolean; resume: boolean;
};

export function planMarkdownRecovery(input: Recovery): {
  parts: string[]; verify: number; action: "resume" | "complete" | "pending" | "missing";
} | null {
  const { count, sent, positions, started, cursor, matches, completed, attempted, direct, resume } = input;
  const parts = splitLarkMarkdownPosts(input.text, input.template, undefined, !input.legacySplit);
  const n = positions.length;
  if (count !== parts.length || !Number.isSafeInteger(sent) || sent < 0 || n > count ||
      sent > n || n > sent + 1 || (completed && sent !== count)) return null;
  const keys = new Set(positions);
  for (let i = 0; i < n; i++) if (!keys.has(String(i))) return null;
  if (sent < n) {
    if (started !== sent || !cursor || !matches) return null;
  } else if (cursor || started !== undefined) {
    if (cursor || started !== sent || sent === count) return null;
    return { parts, verify: 0, action: "missing" };
  }
  if (n === 0 && (!direct || attempted)) return null;
  // The in-flight part is reconciled once by the locked writer. Read-only
  // callers instead verify every locator and can never initiate a send.
  if (resume && sent < count) return { parts, verify: sent, action: "resume" };
  return { parts, verify: n, action: n === count ? "complete" : "pending" };
}
