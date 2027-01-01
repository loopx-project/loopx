export type MentionIdentityKind = "user_id" | "open_id" | "union_id";
export const MENTION_ID_KEYS: readonly MentionIdentityKind[] = ["open_id", "user_id", "union_id"];
export const LARK_TEXT_REQUEST_MAX_BYTES = 150_000;
export const LARK_POST_REQUEST_MAX_BYTES = 30_000;
export const DEFAULT_LARK_TEXT_LIMIT = 1200;
export const LARK_PART_MARKER_BUDGET = "(999/999) ".length;

const AT_MENTION_SOURCE = '<at\\s+(user_id|open_id|union_id)="([^"<>]+)">([\\s\\S]*?)<\\/at>';
const FENCED_CODE_SOURCE = "```[\\s\\S]*?```";
const LITERAL_MENTION_SOURCE = "(?<![\\w@])@[^\\s@<>]+";

export class LarkOutboundTextError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "LarkOutboundTextError";
  }
}

function raiseValueError(message: string): never {
  const err = new Error(message);
  err.name = "ValueError";
  throw err;
}

export interface LarkMentionSpec {
  readonly identityKind: MentionIdentityKind;
  readonly identity: string;
  readonly displayName: string;
}

const escapeHtml = (text: string): string =>
  text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#x27;");

export function renderLarkMentionMarkup(mention: LarkMentionSpec): string {
  const identity = mention.identity.trim();
  const displayName = mention.displayName.trim();
  if (!MENTION_ID_KEYS.includes(mention.identityKind)) raiseValueError("unsupported Lark mention identity kind");
  if (!identity || /["<>]/.test(identity)) raiseValueError("Lark mention identity is invalid");
  if (!displayName) raiseValueError("Lark mention display name is required");
  return `<at ${mention.identityKind}="${identity}">${escapeHtml(displayName)}</at>`;
}

export function buildLarkMentionPrefix(mentions: readonly LarkMentionSpec[]): string {
  if (!mentions.length) return "";
  const seen = new Set<string>();
  for (const mention of mentions) {
    const id = mention.identity.trim();
    if (seen.has(id)) raiseValueError("Lark mention identities must be unique");
    seen.add(id);
  }
  return mentions.map(renderLarkMentionMarkup).join(" ");
}

export function expectedLarkMentionIdentities(text: string): Record<string, string> {
  const expected: Record<string, string> = {};
  const pattern = new RegExp(AT_MENTION_SOURCE, "gi");
  let match: RegExpExecArray | null = null;
  while ((match = pattern.exec(text)) !== null) {
    const declaredKind = (match[1] ?? "").toLowerCase();
    const identity = (match[2] ?? "").trim();
    const kind =
      declaredKind === "user_id" && identity.startsWith("ou_")
        ? "open_id"
        : declaredKind === "user_id" && identity.startsWith("on_")
          ? "union_id"
          : declaredKind;
    if (expected[identity] !== undefined && expected[identity] !== kind) {
      raiseValueError("Lark mention identity kind is ambiguous");
    }
    expected[identity] = kind;
  }
  return expected;
}

function successfulResponse(payload: Record<string, unknown>): boolean {
  return (payload.ok === undefined || payload.ok === true) &&
    (payload.code === undefined || payload.code === 0);
}

function asObj(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

// Only direct members of a successful list are evidence. A nested operator,
// inviter or error payload may carry the very identity we are looking for.
function* memberRows(value: unknown, kind?: MentionIdentityKind) {
  const response = !kind && Array.isArray(value) ? { items: value } : asObj(value);
  if (!successfulResponse(response)) return;
  const data = response.data === undefined ? response : asObj(response.data);
  if (!successfulResponse(data)) return;
  if (kind && [response, data].some(row => row.member_id_type !== undefined && row.member_id_type !== kind)) return;
  // The raw list endpoint uses items. The CLI separates users and bots.
  const buckets = data.users === undefined && data.bots === undefined ? ["items"] : ["users", "bots"];
  const capped = Array.isArray(data.truncations) && data.truncations.some(row => asObj(row).member_type === "bot");
  for (const bucket of buckets) {
    const rows = data[bucket];
    if (!Array.isArray(rows)) continue;
    // A partial list proves direct membership but cannot establish a unique bot alias.
    const bot = bucket === "bots" && !capped && !data.has_more;
    for (const row of rows) yield { member: asObj(row), bot };
  }
}

export function collectLarkMemberIdentities(value: unknown): string[] {
  const found = new Set<string>();
  for (const { member } of memberRows(value)) {
    for (const key of ["member_id", ...MENTION_ID_KEYS]) {
      const id = member[key];
      if (typeof id === "string" && id.trim()) found.add(id.trim());
    }
  }
  return [...found].sort();
}

function verifiedMentionAliases(
  expected: Record<string, unknown>, responses: Record<string, unknown>,
): Record<string, string> | null {
  const missing = new Set(Object.keys(expected));
  const aliases = new Map<string, string | null>();
  for (const kind of MENTION_ID_KEYS) {
    // A bot can have different ids across queries. Check uniqueness within
    // each id type before combining only the requested aliases across types.
    const bots = new Map<string, string | null>();
    for (const { member, bot } of memberRows(responses[kind], kind)) {
      if (member.member_id_type !== undefined && member.member_id_type !== kind) continue;
      const raw = member.member_id === undefined ? member[kind] : member.member_id;
      if (typeof raw !== "string" || !raw.trim()) continue;
      const id = raw.trim();
      if (member[kind] !== undefined && member[kind] !== raw) continue;
      if (expected[id] === kind) missing.delete(id);
      const app = member.app_id;
      if (bot && typeof app === "string" && app) {
        bots.set(app, bots.has(app) && bots.get(app) !== id ? null : id);
      }
    }
    for (const [app, id] of bots) {
      if (id && expected[id] === kind) aliases.set(app, aliases.has(app) ? null : id);
    }
  }
  if (missing.size) return null;
  return Object.fromEntries([...aliases].filter((entry): entry is [string, string] => entry[1] !== null));
}

export function normalizedLarkLines(value: unknown): string {
  const raw = String(value ?? "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  if (!raw) return "";
  const rawLines = raw.endsWith("\n") ? raw.slice(0, -1).split("\n") : raw.split("\n");
  const lines = rawLines.map((line) => line.trim().split(/\s+/).filter(Boolean).join(" "));
  while (lines.length > 0 && !lines[0]) lines.shift();
  while (lines.length > 0 && !lines[lines.length - 1]) lines.pop();
  return lines.join("\n");
}

function exceedsTextLimit(text: string, limit: number): boolean {
  // A code point takes one or two UTF-16 units. Count only in the ambiguous range.
  return text.length > limit && (text.length > 2 * limit || [...text].length > limit);
}

export function normalizeLarkOutboundText(
  value: unknown,
  options: { readonly limit?: number | null; readonly preserveFormat?: boolean } = {},
): string {
  const limit = options.limit === undefined ? DEFAULT_LARK_TEXT_LIMIT : options.limit;
  const preserveFormat = options.preserveFormat ?? false;
  const text = String(value ?? "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");

  const outsideCode = text.replace(new RegExp(FENCED_CODE_SOURCE, "g"), "");
  if (outsideCode.includes("\\n")) {
    throw new LarkOutboundTextError("Lark outbound text contains a literal backslash-n outside fenced code; pass real newlines");
  }
  const withoutStructured = outsideCode.replace(new RegExp(AT_MENTION_SOURCE, "gi"), "");
  const lowered = withoutStructured.toLowerCase();
  if (lowered.includes("<at") || lowered.includes("</at>")) {
    throw new LarkOutboundTextError("Lark outbound text contains a malformed or unsupported <at> node");
  }
  if (new RegExp(LITERAL_MENTION_SOURCE, "u").test(withoutStructured)) {
    throw new LarkOutboundTextError(
      "Lark outbound notification contains a literal @ mention; resolve the member identity and use a structured <at ...> node",
    );
  }
  const normalized = preserveFormat ? text.trim() : normalizedLarkLines(text);
  if (limit !== null && exceedsTextLimit(normalized, limit)) {
    throw new LarkOutboundTextError(`Lark outbound text exceeds the ${limit}-character delivery limit`);
  }
  return normalized;
}

function splitLinesKeepEnds(text: string): string[] {
  if (!text) return [];
  const result: string[] = [];
  let start = 0;
  for (let idx = 0; idx < text.length; idx += 1) {
    if (text[idx] === "\n") {
      result.push(text.slice(start, idx + 1));
      start = idx + 1;
    }
  }
  if (start < text.length) result.push(text.slice(start));
  return result;
}

export function splitLarkOutboundText(
  value: unknown,
  options: {
    readonly limit?: number;
    readonly preserveFormat?: boolean;
    readonly maxParts?: number | null;
    readonly overflowNote?: string | null;
  } = {},
): string[] {
  const limit = options.limit === undefined ? DEFAULT_LARK_TEXT_LIMIT : options.limit;
  const preserveFormat = options.preserveFormat ?? false;
  const maxParts = options.maxParts ?? null;
  const overflowNote = options.overflowNote ?? null;

  if (typeof limit !== "number" || !Number.isInteger(limit) || limit <= 0) raiseValueError("limit must be a positive integer");
  if (maxParts !== null && (typeof maxParts !== "number" || !Number.isInteger(maxParts) || maxParts < 1)) {
    raiseValueError("max_parts must be a positive integer");
  }
  if (maxParts !== null && !(overflowNote ?? "").trim()) raiseValueError("max_parts requires an overflow_note");

  const normalized = normalizeLarkOutboundText(value, { limit: null, preserveFormat });
  if (!exceedsTextLimit(normalized, limit)) return [normalized];
  const budget = limit - LARK_PART_MARKER_BUDGET;
  if (budget <= 0) throw new LarkOutboundTextError(`delivery limit ${limit} cannot hold a part marker`);

  let pieces: string[] = [];
  let buffer = "";
  let used = 0;
  for (const line of splitLinesKeepEnds(normalized)) {
    const chars = [...line];
    if (buffer && used + chars.length > budget) {
      pieces.push(buffer);
      buffer = "";
      used = 0;
    }
    let offset = 0;
    while (chars.length - offset > budget) {
      pieces.push(chars.slice(offset, offset + budget).join(""));
      offset += budget;
    }
    buffer += offset ? chars.slice(offset).join("") : line;
    used += chars.length - offset;
  }
  if (buffer) pieces.push(buffer);

  if (maxParts !== null && pieces.length > maxParts) {
    pieces = [...pieces.slice(0, maxParts - 1), String(overflowNote)];
  }
  const total = pieces.length;
  const parts = pieces.map((piece, idx) => `(${idx + 1}/${total}) ${piece}`);
  for (const part of parts) normalizeLarkOutboundText(part, { limit, preserveFormat });
  return parts;
}

export function safeLarkPlainTextFallback(value: unknown): string {
  const text = String(value ?? "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  const degradePlain = (segment: string): string =>
    segment
      .replace(/\\n/g, "\n")
      .replace(/<at|<\/at>/gi, (m) => m.replace("<", "‹"))
      .replace(new RegExp(LITERAL_MENTION_SOURCE, "gu"), (m) => `＠${m.slice(1)}`);

  const degradeOutsideCode = (fragment: string): string => {
    const out: string[] = [];
    let cursor = 0;
    const mentionRegex = new RegExp(AT_MENTION_SOURCE, "gi");
    let match: RegExpExecArray | null = null;
    while ((match = mentionRegex.exec(fragment)) !== null) {
      out.push(degradePlain(fragment.slice(cursor, match.index)), match[0]);
      cursor = match.index + match[0].length;
    }
    out.push(degradePlain(fragment.slice(cursor)));
    return out.join("");
  };

  const chunks: string[] = [];
  let cursor = 0;
  const fencedRegex = new RegExp(FENCED_CODE_SOURCE, "g");
  let fenced: RegExpExecArray | null = null;
  while ((fenced = fencedRegex.exec(text)) !== null) {
    chunks.push(degradeOutsideCode(text.slice(cursor, fenced.index)), fenced[0]);
    cursor = fenced.index + fenced[0].length;
  }
  chunks.push(degradeOutsideCode(text.slice(cursor)));
  return normalizeLarkOutboundText(chunks.join(""), { limit: null, preserveFormat: true });
}

export function presentLarkConversationText(text: string): string {
  try {
    return normalizeLarkOutboundText(text, { limit: null, preserveFormat: true });
  } catch (error) {
    if (error instanceof LarkOutboundTextError) return safeLarkPlainTextFallback(text);
    throw error;
  }
}

export function validateLarkTextRequestSize(body: Record<string, unknown>): void {
  if (Buffer.byteLength(JSON.stringify(body), "utf-8") > LARK_TEXT_REQUEST_MAX_BYTES) {
    throw new LarkOutboundTextError("Lark text request exceeds the 150 KB provider limit");
  }
}

function extractContentText(value: unknown): string {
  if (value !== null && typeof value === "object" && !Array.isArray(value)) {
    const rec = value as Record<string, unknown>;
    if (typeof rec.text === "string") return rec.text;
    return rec.content !== undefined && rec.content !== null ? extractContentText(rec.content) : "";
  }
  if (typeof value !== "string") return "";
  try {
    const decoded = JSON.parse(value) as unknown;
    return decoded !== null && typeof decoded === "object" && !Array.isArray(decoded) ? extractContentText(decoded) : value;
  } catch {
    return value;
  }
}

function extractMessageText(message: Record<string, unknown>): string {
  if (message.body !== null && typeof message.body === "object" && !Array.isArray(message.body)) {
    const text = extractContentText(message.body);
    if (text) return text;
  }
  return extractContentText(message.content);
}

/** Bind the mget evidence to one live message before checking its body. */
export function larkGoalChannelReadbackMatches(options: {
  payload: Record<string, unknown>;
  messageId: string;
  expectedText: string;
  expectedChatId: string | null;
  expectedGoalId: string | null;
  allowMissingChatId?: boolean;
}): boolean {
  const { payload, messageId, expectedText, expectedChatId, expectedGoalId } = options;
  const data = payload.data === undefined ? payload : asObj(payload.data);
  if (!messageId || !successfulResponse(payload) || !successfulResponse(data)) return false;

  // CLI and API list shapes. Never search quoted messages or error metadata.
  const rows = data.items ?? data.messages ?? data.chats ?? [data];
  if (!Array.isArray(rows)) return false;
  const matches = rows.map(asObj).filter(row => row.message_id === messageId);
  const message = matches[0];
  if (matches.length !== 1 || !message || !successfulResponse(message) ||
      (message.deleted !== undefined && message.deleted !== false)) return false;

  // A send receipt or an independent chat-scoped pin can cover an omitted
  // chat. Neither can override a conflicting destination on the message.
  if (expectedChatId !== null) {
    if (message.chat_id === undefined) {
      if (expectedGoalId !== null && options.allowMissingChatId !== true) return false;
    } else if (message.chat_id !== expectedChatId) return false;
  }

  // A literal text notice can itself be JSON. Compare the raw content
  // before decoding the provider's serialized text envelope.
  const content = asObj(message.body).content ?? message.content;
  if (expectedGoalId === null) {
    return Boolean(expectedText) && (content === expectedText || extractMessageText(message) === expectedText);
  }

  // Doctor checks the pinned control line. Topic reconnection can also
  // adopt a historical control message even if its objective has changed.
  const control = `LoopX Goal: ${expectedGoalId}`;
  return extractMessageText(message).split(/\r?\n/).some(line =>
    line.trim() === control || line.trim() === expectedText);
}

function collectMentionIdentities(mention: Record<string, unknown>): Set<string> {
  const identities = new Set<string>();
  for (const key of MENTION_ID_KEYS) {
    const raw = String(mention[key] ?? "").trim();
    if (raw) identities.add(raw);
  }
  const mentionId = mention.id;
  if (mentionId !== null && typeof mentionId === "object" && !Array.isArray(mentionId)) {
    for (const key of MENTION_ID_KEYS) {
      const raw = String((mentionId as Record<string, unknown>)[key] ?? "").trim();
      if (raw) identities.add(raw);
    }
  } else if (typeof mentionId === "string" && mentionId.trim()) {
    identities.add(mentionId.trim());
  }
  return identities;
}

function canonicalExpectedText(text: string): { expectedText: string; identityTokens: Map<string, string> } {
  const identityTokens = new Map<string, string>();
  const replaced = text.replace(new RegExp(AT_MENTION_SOURCE, "gi"), (_full, _kind, rawIdentity: string) => {
    const identity = rawIdentity.trim();
    let token = identityTokens.get(identity);
    if (token === undefined) {
      token = `\u0000mention:${identityTokens.size}\u0000`;
      identityTokens.set(identity, token);
    }
    return token;
  });
  return { expectedText: normalizedLarkLines(replaced), identityTokens };
}

function countOccurrences(haystack: string, needle: string): number {
  if (!needle) return 0;
  let count = 0;
  let pos = 0;
  for (let idx = haystack.indexOf(needle, pos); idx !== -1; idx = haystack.indexOf(needle, pos)) {
    count += 1;
    pos = idx + needle.length;
  }
  return count;
}

/** An outbound dry run must describe exactly one successful request. */
export function larkPreviewBody(payload: Record<string, unknown>): Record<string, unknown> | null {
  if (!successfulResponse(payload)) return null;
  const data = payload.data;
  const nested = data && typeof data === "object" && "api" in data ? data.api : undefined;
  if (payload.api !== undefined && nested !== undefined) return null;
  const calls = payload.api === undefined ? nested : payload.api;
  if (!Array.isArray(calls) || calls.length !== 1) return null;
  const body = calls[0]?.body;
  return body && typeof body === "object" && !Array.isArray(body) ? body : null;
}

export function textPreviewBodyMatches(body: Record<string, unknown>, text: string): boolean {
  if (body.msg_type !== undefined && body.msg_type !== "text") return false;
  const actual = extractContentText(body);
  return !!actual && normalizedLarkLines(actual) === normalizedLarkLines(text);
}

export function larkProviderPreviewMatchesOutbound(options: {
  readonly outboundText: string;
  readonly payload: Record<string, unknown>;
}): boolean {
  const body = larkPreviewBody(options.payload);
  return body !== null && textPreviewBodyMatches(body, options.outboundText);
}

export function larkReadbackMatchesOutbound(options: {
  readonly outboundText: string;
  readonly message: Record<string, unknown>;
  readonly verifiedBotAliases?: Record<string, string> | null;
}): boolean {
  const { expectedText, identityTokens } = canonicalExpectedText(options.outboundText);
  let actualText = extractMessageText(options.message);
  if (!actualText) return false;

  const mentions = options.message.mentions;
  if (identityTokens.size === 0) {
    const empty = mentions === undefined || mentions === null || (Array.isArray(mentions) && mentions.length === 0);
    return empty && normalizedLarkLines(actualText) === expectedText;
  }
  if (!Array.isArray(mentions)) return false;

  const aliases = options.verifiedBotAliases ?? {};
  const matchedIdentities = new Set<string>();
  const keysByIdentity = new Map<string, Set<string>>();
  const displayTextByIdentity = new Map<string, Set<string>>();
  const keyOwners = new Map<string, Set<string>>();
  const displayTextOwners = new Map<string, Set<string>>();

  const addSet = (map: Map<string, Set<string>>, k: string, v: string) => {
    let set = map.get(k);
    if (!set) {
      set = new Set();
      map.set(k, set);
    }
    set.add(v);
  };

  for (const rawMention of mentions) {
    if (!rawMention || typeof rawMention !== "object" || Array.isArray(rawMention)) return false;
    const mention = rawMention as Record<string, unknown>;
    const key = String(mention.key ?? "");
    const identities = collectMentionIdentities(mention);
    for (const id of [...identities]) if (aliases[id]) identities.add(aliases[id]!);
    const matches = [...identities].filter((id) => identityTokens.has(id));
    if (!key || matches.length !== 1) return false;
    const identity = matches[0]!;
    matchedIdentities.add(identity);
    addSet(keysByIdentity, identity, key);
    addSet(keyOwners, key, identity);
    const displayName = String(mention.name ?? "").trim();
    if (displayName) {
      addSet(displayTextByIdentity, identity, `@${displayName}`);
      addSet(displayTextOwners, `@${displayName}`, identity);
    }
  }

  if (matchedIdentities.size !== identityTokens.size) return false;
  for (const owners of keyOwners.values()) if (owners.size !== 1) return false;

  for (const [identity, token] of identityTokens.entries()) {
    const expectedCount = countOccurrences(expectedText, token);
    for (const key of [...(keysByIdentity.get(identity) ?? [])].sort((a, b) => b.length - a.length)) {
      actualText = actualText.split(key).join(token);
    }
    const remaining = expectedCount - countOccurrences(actualText, token);
    if (remaining < 0) return false;
    if (remaining === 0) continue;
    const candidates = [...(displayTextByIdentity.get(identity) ?? [])].filter((dt) => {
      const owners = displayTextOwners.get(dt);
      return owners !== undefined && owners.size === 1 && owners.has(identity) && countOccurrences(actualText, dt) === remaining;
    });
    if (candidates.length !== 1) return false;
    actualText = actualText.split(candidates[0]!).join(token);
  }
  return normalizedLarkLines(actualText) === expectedText;
}

type ReplyRoute = {
  mode: "source_thread" | "chat_root" | null;
  chatId: string;
  sourceId: string;
  source: Record<string, unknown>;
  // The transport projects the original message for threaded replies. A null
  // parents observation means malformed evidence, an empty list means absent.
  observed: {
    chatId: string | null;
    messageId: string | null;
    threadId: unknown;
    rootId: unknown;
    position: string;
    parents: string[] | null;
    deleted?: unknown;
  } | null;
};

export function replyParentsMatch(parents: string[] | null, sourceId: string): boolean | null {
  return parents === null ? null : parents.every(id => id === sourceId);
}

export function replyPlacementMatches(route: ReplyRoute, message: Record<string, unknown>, editing: boolean): boolean | null {
  const { mode, chatId, sourceId, source, observed } = route;
  if (message.deleted === true || observed?.deleted === true ||
      (message.chat_id && message.chat_id !== chatId) || (editing && message.chat_id !== chatId)) return false;
  if (!observed?.chatId) return null;
  if (observed.chatId !== chatId) return false;
  if ([message.deleted, observed.deleted].some(value => value !== undefined && value !== false)) return null;
  if (editing) {
    const sender = message.sender;
    if (!sender || typeof sender !== "object" || !("sender_type" in sender) || sender.sender_type !== "app") return false;
  }
  const { messageId, rootId, threadId, position, parents } = observed;
  if (mode === null) return replyParentsMatch(parents, sourceId);
  if (mode === "chat_root") {
    if (!messageId) return null;
    if ([sourceId, source.root_id, source.parent_id].includes(messageId) || parents?.length ||
        (rootId != null && rootId !== "" && rootId !== messageId)) return false;
    if (!parents) return null;
    if (position === "-1") return true;
    if (/^[0-9]+$/.test(position)) return false;
    return position || (threadId != null && threadId !== "") ? null : true;
  }
  if (mode !== "source_thread" || !sourceId) return false;
  if (!messageId) return null;
  // A reply can promote a top-level message into a thread. Thread membership
  // alone cannot establish the direct parent.
  const thread = source.thread_id;
  const root = source.root_id || (!thread && !source.parent_id ? sourceId : null);
  if (messageId === sourceId || messageId === root ||
      (root && rootId != null && rootId !== "" && rootId !== root) ||
      (thread && threadId != null && threadId !== "" && threadId !== thread) ||
      position === "-1" || parents?.some(id => id !== sourceId)) return false;
  if (!parents?.length || (position && !/^[0-9]{1,12}$/.test(position))) return null;
  return !root && (!thread || threadId !== thread) ? null : true;
}

function defaultReplyPlacement(
  policy: unknown,
  source: Record<string, unknown> | null,
  topicRoot: string,
): "chat_root" | "source_thread" {
  if (!source) return "chat_root";
  if (policy !== "source_context") return "source_thread";
  // Ordinary group replies can refer to a message without belonging to a thread.
  const group = String(source.chat_type ?? "").trim().toLowerCase() === "group";
  const threaded = group
    ? String(source.thread_id ?? "").trim() || String(source.chat_mode ?? "").trim().toLowerCase() === "topic"
      || (topicRoot && String(source.root_id ?? "").trim() === topicRoot)
    : source.parent_id || source.root_id || source.thread_id;
  return threaded ? "source_thread" : "chat_root";
}

export function outboundRpcDispatch(payload: unknown): unknown {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) raiseValueError("outboundRpcDispatch payload must be an object");
  const req = payload as Record<string, unknown>;
  switch (String(req.op ?? "")) {
    case "mention_prefix": {
      const mentions = Array.isArray(req.mentions)
        ? req.mentions.map((m) => {
            const rec = asObj(m);
            return {
              identityKind: String(rec.identityKind ?? "") as MentionIdentityKind,
              identity: String(rec.identity ?? ""),
              displayName: String(rec.displayName ?? ""),
            };
          })
        : [];
      return buildLarkMentionPrefix(mentions);
    }
    case "expected_mentions":
      return expectedLarkMentionIdentities(String(req.text ?? ""));
    case "verify_mentions":
      return verifiedMentionAliases(asObj(req.expected), asObj(req.responses));
    case "member_identities":
      return collectLarkMemberIdentities(req.value);
    case "normalized_lines":
      return normalizedLarkLines(req.value);
    case "prepare_reply": {
      const source = req.source == null ? null : asObj(req.source);
      // Structured mentions always use the member-verified text transport.
      const preserveFormat = Boolean(req.preserveFormat) &&
        !new RegExp(AT_MENTION_SOURCE, "i").test(String(req.value ?? ""));
      const text = normalizeLarkOutboundText(req.value, {
        limit: source || req.limit === null ? null : typeof req.limit === "number" ? req.limit : undefined,
        preserveFormat,
      });
      // Check the encoded text before building CLI arguments. The sender also
      // checks the complete request returned by the provider preview.
      if (!preserveFormat) validateLarkTextRequestSize({ content: JSON.stringify({ text }) });
      return {
        text, placement: defaultReplyPlacement(req.policy, source, String(req.topicRoot ?? "").trim()),
        contentFormat: preserveFormat ? "markdown" : "text",
        mentions: preserveFormat ? {} : expectedLarkMentionIdentities(text),
      };
    }
    case "normalize_text":
      return normalizeLarkOutboundText(req.value, {
        limit: req.limit === null ? null : typeof req.limit === "number" ? req.limit : undefined,
        preserveFormat: Boolean(req.preserveFormat),
      });
    case "split_text":
      return splitLarkOutboundText(req.value, {
        limit: typeof req.limit === "number" ? req.limit : undefined,
        preserveFormat: Boolean(req.preserveFormat),
        maxParts: req.maxParts === null ? null : typeof req.maxParts === "number" ? req.maxParts : undefined,
        overflowNote: req.overflowNote === null ? null : typeof req.overflowNote === "string" ? req.overflowNote : undefined,
      });
    case "safe_plain_text_fallback":
      return safeLarkPlainTextFallback(req.value);
    case "present_conversation_text":
      return presentLarkConversationText(String(req.text ?? ""));
    case "validate_request_size":
      validateLarkTextRequestSize(asObj(req.body));
      return { ok: true };
    case "preview_matches":
      return larkProviderPreviewMatchesOutbound({ outboundText: String(req.outboundText ?? ""), payload: asObj(req.payload) });
    case "readback_matches":
      return larkReadbackMatchesOutbound({
        outboundText: String(req.outboundText ?? ""),
        message: asObj(req.message),
        verifiedBotAliases:
          req.verifiedBotAliases && typeof req.verifiedBotAliases === "object" && !Array.isArray(req.verifiedBotAliases)
            ? (req.verifiedBotAliases as Record<string, string>)
            : null,
      });
    default:
      return raiseValueError(`unsupported outbound RPC operation: ${String(req.op ?? "")}`);
  }
}
