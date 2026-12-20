import { randomUUID } from "node:crypto";
import { chmodSync, existsSync, mkdirSync, readFileSync, renameSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { LARK_MESSAGE_ID_PATTERN, PROVIDER_RECEIPT_DIGEST_PATTERN, externalEventRef } from "./identities.ts";

export type MentionIdentityKind = "user_id" | "open_id" | "union_id";
export const MENTION_ID_KEYS: readonly MentionIdentityKind[] = ["open_id", "user_id", "union_id"];
export const LARK_TEXT_REQUEST_MAX_BYTES = 150_000;
export const LARK_POST_REQUEST_MAX_BYTES = 30_000;
export const DEFAULT_LARK_TEXT_LIMIT = 1200;
export const LARK_PART_MARKER_BUDGET = "(999/999) ".length;
export const REPLY_RECEIPT_LEDGER_SCHEMA_VERSION = "lark_event_inbox_reply_receipt_ledger_v0";
export const REPLY_RECEIPT_READBACK_SCHEMA_VERSION = "lark_reply_receipt_readback_v0";
export const REPLY_RECEIPT_PURPOSE_FINAL_ANSWER = "final_answer";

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

export function collectLarkMemberIdentities(value: unknown): string[] {
  const found = new Set<string>();
  const keys = new Set(["member_id", ...MENTION_ID_KEYS]);
  const visit = (node: unknown): void => {
    if (Array.isArray(node)) {
      node.forEach(visit);
    } else if (node !== null && typeof node === "object") {
      for (const [k, child] of Object.entries(node as Record<string, unknown>)) {
        if (keys.has(k) && typeof child === "string" && child.trim()) found.add(child.trim());
        else visit(child);
      }
    }
  };
  visit(value);
  return [...found].sort();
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

export function larkProviderPreviewMatchesOutbound(options: {
  readonly outboundText: string;
  readonly payload: Record<string, unknown>;
}): boolean {
  const payload = options.payload;
  const apiCalls = Array.isArray(payload.api)
    ? payload.api
    : payload.data !== null && typeof payload.data === "object" && !Array.isArray(payload.data)
      ? (payload.data as Record<string, unknown>).api
      : null;
  if (!Array.isArray(apiCalls)) return false;
  const expectedNormalized = normalizedLarkLines(options.outboundText);
  for (const call of apiCalls) {
    if (!call || typeof call !== "object" || Array.isArray(call)) continue;
    const body = (call as Record<string, unknown>).body;
    if (!body || typeof body !== "object" || Array.isArray(body)) continue;
    const previewText = extractContentText(body);
    if (previewText && normalizedLarkLines(previewText) === expectedNormalized) return true;
  }
  return false;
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

export interface ReplyReceiptEntry {
  readonly event_ref: string;
  readonly provider_receipt: string;
  readonly status: "sent_verified";
  readonly message_ref?: string;
  readonly receipt_purpose?: string;
}

export interface ReplyReceiptLedger {
  readonly schema_version: typeof REPLY_RECEIPT_LEDGER_SCHEMA_VERSION;
  readonly receipts: Record<string, ReplyReceiptEntry>;
  readonly updated_at?: string;
}

function loadReplyReceiptLedger(inboxDir: string): { ledgerPath: string; ledger: ReplyReceiptLedger } {
  const ledgerPath = join(inboxDir, "replies", "receipts.json");
  if (!existsSync(ledgerPath)) {
    return { ledgerPath, ledger: { schema_version: REPLY_RECEIPT_LEDGER_SCHEMA_VERSION, receipts: {} } };
  }
  const parsed = JSON.parse(readFileSync(ledgerPath, "utf-8")) as Record<string, unknown>;
  if (
    !parsed || typeof parsed !== "object" || Array.isArray(parsed)
    || parsed.schema_version !== REPLY_RECEIPT_LEDGER_SCHEMA_VERSION
    || !parsed.receipts || typeof parsed.receipts !== "object" || Array.isArray(parsed.receipts)
  ) {
    raiseValueError("lark reply receipt ledger is invalid");
  }
  return { ledgerPath, ledger: parsed as unknown as ReplyReceiptLedger };
}

export function recordVerifiedReplyReceipt(options: {
  readonly inboxDir: string;
  readonly enabled?: boolean;
  readonly messageId: string;
  readonly eventId: string;
  readonly providerReceipt: string;
  readonly replyMessageId?: string | null;
  readonly receiptPurpose?: string;
}): boolean {
  const message = String(options.messageId ?? "").trim();
  if ((options.enabled ?? true) === false || !LARK_MESSAGE_ID_PATTERN.test(message)) return false;
  if (!options.eventId || !PROVIDER_RECEIPT_DIGEST_PATTERN.test(String(options.providerReceipt ?? ""))) return false;
  if (!existsSync(options.inboxDir) || !statSync(options.inboxDir).isDirectory()) return false;

  const eventRef = externalEventRef(options.eventId);
  const purpose = (options.receiptPurpose ?? REPLY_RECEIPT_PURPOSE_FINAL_ANSWER).trim();
  const { ledgerPath, ledger } = loadReplyReceiptLedger(options.inboxDir);
  const existing = ledger.receipts[message];
  if (existing && existing.event_ref === eventRef && existing.status === "sent_verified" && (!purpose || existing.receipt_purpose === purpose)) {
    return false;
  }
  const entry: ReplyReceiptEntry = {
    event_ref: eventRef,
    provider_receipt: options.providerReceipt,
    status: "sent_verified",
    ...(options.replyMessageId ? { message_ref: options.replyMessageId } : {}),
    ...(purpose ? { receipt_purpose: purpose } : {}),
  };
  const repliesDir = join(options.inboxDir, "replies");
  mkdirSync(repliesDir, { recursive: true, mode: 0o700 });
  try { chmodSync(repliesDir, 0o700); } catch { /* non-POSIX */ }
  const tempPath = join(repliesDir, `.receipts.json.tmp.${process.pid}.${randomUUID()}`);
  writeFileSync(
    tempPath,
    `${JSON.stringify({ schema_version: REPLY_RECEIPT_LEDGER_SCHEMA_VERSION, receipts: { ...ledger.receipts, [message]: entry }, updated_at: new Date().toISOString() }, null, 2)}\n`,
    { encoding: "utf-8", mode: 0o600 },
  );
  try { chmodSync(tempPath, 0o600); } catch { /* non-POSIX */ }
  renameSync(tempPath, ledgerPath);
  return true;
}

export function readVerifiedReplyReceipt(options: {
  readonly inboxDir: string;
  readonly messageId: string;
  readonly expectedEventId?: string;
}): {
  readonly ok: true;
  readonly schema_version: typeof REPLY_RECEIPT_READBACK_SCHEMA_VERSION;
  readonly write_performed: false;
  readonly message_id: string;
  readonly verified: boolean;
  readonly receipt: ReplyReceiptEntry | null;
} {
  const message = String(options.messageId ?? "").trim();
  if (!LARK_MESSAGE_ID_PATTERN.test(message)) raiseValueError("reply receipt readback requires a valid Lark message id");
  const { ledger } = loadReplyReceiptLedger(options.inboxDir);
  const receipt = ledger.receipts[message] ?? null;
  let verified = receipt !== null && receipt.status === "sent_verified";
  if (verified && receipt !== null && options.expectedEventId) {
    verified = receipt.event_ref === externalEventRef(options.expectedEventId);
  }
  return { ok: true, schema_version: REPLY_RECEIPT_READBACK_SCHEMA_VERSION, write_performed: false, message_id: message, verified, receipt: verified ? receipt : null };
}

export function outboundRpcDispatch(payload: unknown): unknown {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) raiseValueError("outboundRpcDispatch payload must be an object");
  const req = payload as Record<string, unknown>;
  const asObj = (v: unknown): Record<string, unknown> => (v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {});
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
    case "member_identities":
      return collectLarkMemberIdentities(req.value);
    case "normalized_lines":
      return normalizedLarkLines(req.value);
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
