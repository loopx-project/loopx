import { randomUUID } from "node:crypto";
import {
  chmodSync,
  existsSync,
  mkdirSync,
  readFileSync,
  renameSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { join } from "node:path";
import {
  LARK_MESSAGE_ID_PATTERN,
  PROVIDER_RECEIPT_DIGEST_PATTERN,
  externalEventRef,
} from "./identities.ts";

export type MentionIdentityKind = "user_id" | "open_id" | "union_id";

export const MENTION_ID_KEYS: readonly MentionIdentityKind[] = [
  "open_id",
  "user_id",
  "union_id",
];

export const LARK_TEXT_REQUEST_MAX_BYTES = 150_000;
export const LARK_POST_REQUEST_MAX_BYTES = 30_000;
export const DEFAULT_LARK_TEXT_LIMIT = 1200;
export const LARK_PART_MARKER_BUDGET = "(999/999) ".length;

export const REPLY_RECEIPT_LEDGER_SCHEMA_VERSION =
  "lark_event_inbox_reply_receipt_ledger_v0";
export const REPLY_RECEIPT_READBACK_SCHEMA_VERSION =
  "lark_reply_receipt_readback_v0";
export const REPLY_RECEIPT_PURPOSE_FINAL_ANSWER = "final_answer";

const AT_MENTION_SOURCE =
  '<at\\s+(user_id|open_id|union_id)="([^"<>]+)">([\\s\\S]*?)<\\/at>';
const FENCED_CODE_SOURCE = "```[\\s\\S]*?```";
const LITERAL_MENTION_SOURCE = "(?<![\\w@])@[^\\s@<>]+";

export class LarkOutboundTextError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "LarkOutboundTextError";
  }
}

export interface LarkMentionSpec {
  readonly identityKind: MentionIdentityKind;
  readonly identity: string;
  readonly displayName: string;
}

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#x27;");
}

export function renderLarkMentionMarkup(mention: LarkMentionSpec): string {
  const identity = mention.identity.trim();
  const displayName = mention.displayName.trim();
  if (!MENTION_ID_KEYS.includes(mention.identityKind)) {
    const err = new Error("unsupported Lark mention identity kind");
    err.name = "ValueError";
    throw err;
  }
  if (!identity || /["<>]/.test(identity)) {
    const err = new Error("Lark mention identity is invalid");
    err.name = "ValueError";
    throw err;
  }
  if (!displayName) {
    const err = new Error("Lark mention display name is required");
    err.name = "ValueError";
    throw err;
  }
  return `<at ${mention.identityKind}="${identity}">${escapeHtml(displayName)}</at>`;
}

export function buildLarkMentionPrefix(mentions: readonly LarkMentionSpec[]): string {
  if (mentions.length === 0) {
    return "";
  }
  const seen = new Set<string>();
  for (const mention of mentions) {
    const id = mention.identity.trim();
    if (seen.has(id)) {
      const err = new Error("Lark mention identities must be unique");
      err.name = "ValueError";
      throw err;
    }
    seen.add(id);
  }
  return mentions.map((mention) => renderLarkMentionMarkup(mention)).join(" ");
}

export function expectedLarkMentionIdentities(text: string): Record<string, string> {
  const expected: Record<string, string> = {};
  const pattern = new RegExp(AT_MENTION_SOURCE, "gi");
  let match: RegExpExecArray | null = null;
  while ((match = pattern.exec(text)) !== null) {
    const declaredKind = (match[1] ?? "").toLowerCase();
    const identity = (match[2] ?? "").trim();
    let identityKind = declaredKind;
    if (declaredKind === "user_id" && identity.startsWith("ou_")) {
      identityKind = "open_id";
    } else if (declaredKind === "user_id" && identity.startsWith("on_")) {
      identityKind = "union_id";
    }
    const existing = expected[identity];
    if (existing !== undefined && existing !== identityKind) {
      const err = new Error("Lark mention identity kind is ambiguous");
      err.name = "ValueError";
      throw err;
    }
    expected[identity] = identityKind;
  }
  return expected;
}

export function normalizedLarkLines(value: unknown): string {
  const raw = String(value ?? "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  if (!raw) {
    return "";
  }
  const rawLines = raw.endsWith("\n") ? raw.slice(0, -1).split("\n") : raw.split("\n");
  const lines = rawLines.map((line) => line.trim().split(/\s+/).filter(Boolean).join(" "));
  while (lines.length > 0 && !lines[0]) {
    lines.shift();
  }
  while (lines.length > 0 && !lines[lines.length - 1]) {
    lines.pop();
  }
  return lines.join("\n");
}

export function normalizeLarkOutboundText(
  value: unknown,
  options: { readonly limit?: number | null; readonly preserveFormat?: boolean } = {},
): string {
  const limit = options.limit === undefined ? DEFAULT_LARK_TEXT_LIMIT : options.limit;
  const preserveFormat = options.preserveFormat ?? false;
  const text = String(value ?? "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");

  const fencedPattern = new RegExp(FENCED_CODE_SOURCE, "g");
  const outsideCode = text.replace(fencedPattern, "");
  if (outsideCode.includes("\\n")) {
    throw new LarkOutboundTextError(
      "Lark outbound text contains a literal backslash-n outside fenced code; pass real newlines",
    );
  }

  const atPattern = new RegExp(AT_MENTION_SOURCE, "gi");
  const withoutStructuredMentions = outsideCode.replace(atPattern, "");
  const lowered = withoutStructuredMentions.toLowerCase();
  if (lowered.includes("<at") || lowered.includes("</at>")) {
    throw new LarkOutboundTextError(
      "Lark outbound text contains a malformed or unsupported <at> node",
    );
  }

  const literalMentionPattern = new RegExp(LITERAL_MENTION_SOURCE, "u");
  if (literalMentionPattern.test(withoutStructuredMentions)) {
    throw new LarkOutboundTextError(
      "Lark outbound notification contains a literal @ mention; resolve the member identity and use a structured <at ...> node",
    );
  }

  const normalized = preserveFormat ? text.trim() : normalizedLarkLines(text);
  if (limit !== null && normalized.length > limit) {
    throw new LarkOutboundTextError(
      `Lark outbound text exceeds the ${limit}-character delivery limit`,
    );
  }
  return normalized;
}

function splitLinesKeepEnds(text: string): string[] {
  if (!text) {
    return [];
  }
  const result: string[] = [];
  let start = 0;
  for (let idx = 0; idx < text.length; idx += 1) {
    if (text[idx] === "\n") {
      result.push(text.slice(start, idx + 1));
      start = idx + 1;
    }
  }
  if (start < text.length) {
    result.push(text.slice(start));
  }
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

  if (typeof limit !== "number" || !Number.isInteger(limit) || limit <= 0) {
    const err = new Error("limit must be a positive integer");
    err.name = "ValueError";
    throw err;
  }
  if (maxParts !== null && (typeof maxParts !== "number" || !Number.isInteger(maxParts) || maxParts < 1)) {
    const err = new Error("max_parts must be a positive integer");
    err.name = "ValueError";
    throw err;
  }
  if (maxParts !== null && !(overflowNote ?? "").trim()) {
    const err = new Error("max_parts requires an overflow_note");
    err.name = "ValueError";
    throw err;
  }

  const normalized = normalizeLarkOutboundText(value, { limit: null, preserveFormat });
  if (normalized.length <= limit) {
    return [normalized];
  }
  const budget = limit - LARK_PART_MARKER_BUDGET;
  if (budget <= 0) {
    throw new LarkOutboundTextError(`delivery limit ${limit} cannot hold a part marker`);
  }

  let pieces: string[] = [];
  let buffer = "";
  for (let line of splitLinesKeepEnds(normalized)) {
    while (line.length > budget) {
      const head = line.slice(0, budget);
      line = line.slice(budget);
      if (buffer) {
        pieces.push(buffer);
        buffer = "";
      }
      pieces.push(head);
    }
    if (buffer.length + line.length <= budget) {
      buffer += line;
      continue;
    }
    if (buffer) {
      pieces.push(buffer);
    }
    buffer = line;
  }
  if (buffer) {
    pieces.push(buffer);
  }

  if (maxParts !== null && pieces.length > maxParts) {
    pieces = [...pieces.slice(0, maxParts - 1), String(overflowNote)];
  }
  const total = pieces.length;
  const parts = pieces.map((piece, idx) => `(${idx + 1}/${total}) ${piece}`);
  for (const part of parts) {
    normalizeLarkOutboundText(part, { limit, preserveFormat });
  }
  return parts;
}

export function safeLarkPlainTextFallback(value: unknown): string {
  const text = String(value ?? "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");

  const degradePlainSegment = (segment: string): string => {
    let out = segment.replace(/\\n/g, "\n");
    out = out.replace(/<at|<\/at>/gi, (matched) => matched.replace("<", "‹"));
    out = out.replace(new RegExp(LITERAL_MENTION_SOURCE, "gu"), (matched) => `＠${matched.slice(1)}`);
    return out;
  };

  const degradeOutsideCode = (fragment: string): string => {
    const degraded: string[] = [];
    let cursor = 0;
    const mentionRegex = new RegExp(AT_MENTION_SOURCE, "gi");
    let match: RegExpExecArray | null = null;
    while ((match = mentionRegex.exec(fragment)) !== null) {
      degraded.push(degradePlainSegment(fragment.slice(cursor, match.index)));
      degraded.push(match[0]);
      cursor = match.index + match[0].length;
    }
    degraded.push(degradePlainSegment(fragment.slice(cursor)));
    return degraded.join("");
  };

  const chunks: string[] = [];
  let cursor = 0;
  const fencedRegex = new RegExp(FENCED_CODE_SOURCE, "g");
  let fenced: RegExpExecArray | null = null;
  while ((fenced = fencedRegex.exec(text)) !== null) {
    chunks.push(degradeOutsideCode(text.slice(cursor, fenced.index)));
    chunks.push(fenced[0]);
    cursor = fenced.index + fenced[0].length;
  }
  chunks.push(degradeOutsideCode(text.slice(cursor)));

  return normalizeLarkOutboundText(chunks.join(""), {
    limit: null,
    preserveFormat: true,
  });
}

export function presentLarkConversationText(text: string): string {
  try {
    return normalizeLarkOutboundText(text, { limit: null, preserveFormat: true });
  } catch (error) {
    if (error instanceof LarkOutboundTextError) {
      return safeLarkPlainTextFallback(text);
    }
    throw error;
  }
}

export function validateLarkTextRequestSize(body: Record<string, unknown>): void {
  const bytes = Buffer.byteLength(JSON.stringify(body), "utf-8");
  if (bytes > LARK_TEXT_REQUEST_MAX_BYTES) {
    throw new LarkOutboundTextError("Lark text request exceeds the 150 KB provider limit");
  }
}

function extractContentText(value: unknown): string {
  if (value !== null && typeof value === "object" && !Array.isArray(value)) {
    const record = value as Record<string, unknown>;
    if (typeof record.text === "string") {
      return record.text;
    }
    if (record.content !== undefined && record.content !== null) {
      return extractContentText(record.content);
    }
    return "";
  }
  if (typeof value !== "string") {
    return "";
  }
  try {
    const decoded = JSON.parse(value) as unknown;
    if (decoded !== null && typeof decoded === "object" && !Array.isArray(decoded)) {
      return extractContentText(decoded);
    }
    return value;
  } catch {
    return value;
  }
}

function extractMessageText(message: Record<string, unknown>): string {
  if (message.body !== null && typeof message.body === "object" && !Array.isArray(message.body)) {
    const text = extractContentText(message.body);
    if (text) {
      return text;
    }
  }
  return extractContentText(message.content);
}

function collectMentionIdentities(mention: Record<string, unknown>): Set<string> {
  const identities = new Set<string>();
  for (const key of MENTION_ID_KEYS) {
    const raw = String(mention[key] ?? "").trim();
    if (raw) {
      identities.add(raw);
    }
  }
  const mentionId = mention.id;
  if (mentionId !== null && typeof mentionId === "object" && !Array.isArray(mentionId)) {
    const idRecord = mentionId as Record<string, unknown>;
    for (const key of MENTION_ID_KEYS) {
      const raw = String(idRecord[key] ?? "").trim();
      if (raw) {
        identities.add(raw);
      }
    }
  } else if (typeof mentionId === "string" && mentionId.trim()) {
    identities.add(mentionId.trim());
  }
  return identities;
}

function canonicalExpectedText(text: string): {
  readonly expectedText: string;
  readonly identityTokens: Map<string, string>;
} {
  const identityTokens = new Map<string, string>();
  const atPattern = new RegExp(AT_MENTION_SOURCE, "gi");
  const replaced = text.replace(atPattern, (_full, _kind, rawIdentity: string) => {
    const identity = rawIdentity.trim();
    let token = identityTokens.get(identity);
    if (token === undefined) {
      token = `\u0000mention:${identityTokens.size}\u0000`;
      identityTokens.set(identity, token);
    }
    return token;
  });
  return {
    expectedText: normalizedLarkLines(replaced),
    identityTokens,
  };
}

function countOccurrences(haystack: string, needle: string): number {
  if (!needle) {
    return 0;
  }
  let count = 0;
  let pos = 0;
  while (true) {
    const idx = haystack.indexOf(needle, pos);
    if (idx === -1) {
      break;
    }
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
  let apiCalls: unknown = payload.api;
  if (
    !Array.isArray(apiCalls) &&
    payload.data !== null &&
    typeof payload.data === "object" &&
    !Array.isArray(payload.data)
  ) {
    apiCalls = (payload.data as Record<string, unknown>).api;
  }
  if (!Array.isArray(apiCalls)) {
    return false;
  }
  const expectedNormalized = normalizedLarkLines(options.outboundText);
  for (const call of apiCalls) {
    if (call === null || typeof call !== "object" || Array.isArray(call)) {
      continue;
    }
    const body = (call as Record<string, unknown>).body;
    if (body === null || typeof body !== "object" || Array.isArray(body)) {
      continue;
    }
    const previewText = extractContentText(body);
    if (previewText && normalizedLarkLines(previewText) === expectedNormalized) {
      return true;
    }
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
  if (!actualText) {
    return false;
  }

  const mentions = options.message.mentions;
  if (identityTokens.size === 0) {
    const emptyMentions =
      mentions === undefined ||
      mentions === null ||
      (Array.isArray(mentions) && mentions.length === 0);
    return emptyMentions && normalizedLarkLines(actualText) === expectedText;
  }
  if (!Array.isArray(mentions)) {
    return false;
  }

  const aliases = options.verifiedBotAliases ?? {};
  const matchedIdentities = new Set<string>();
  const keysByIdentity = new Map<string, Set<string>>();
  const displayTextByIdentity = new Map<string, Set<string>>();
  const keyOwners = new Map<string, Set<string>>();
  const displayTextOwners = new Map<string, Set<string>>();

  for (const rawMention of mentions) {
    if (rawMention === null || typeof rawMention !== "object" || Array.isArray(rawMention)) {
      return false;
    }
    const mention = rawMention as Record<string, unknown>;
    const key = String(mention.key ?? "");
    const identities = collectMentionIdentities(mention);
    for (const id of [...identities]) {
      const aliasTarget = aliases[id];
      if (aliasTarget) {
        identities.add(aliasTarget);
      }
    }
    const matches = [...identities].filter((id) => identityTokens.has(id));
    if (!key || matches.length !== 1) {
      return false;
    }
    const identity = matches[0]!;
    matchedIdentities.add(identity);

    if (!keysByIdentity.has(identity)) {
      keysByIdentity.set(identity, new Set());
    }
    keysByIdentity.get(identity)!.add(key);

    if (!keyOwners.has(key)) {
      keyOwners.set(key, new Set());
    }
    keyOwners.get(key)!.add(identity);

    const displayName = String(mention.name ?? "").trim();
    if (displayName) {
      const displayText = `@${displayName}`;
      if (!displayTextByIdentity.has(identity)) {
        displayTextByIdentity.set(identity, new Set());
      }
      displayTextByIdentity.get(identity)!.add(displayText);

      if (!displayTextOwners.has(displayText)) {
        displayTextOwners.set(displayText, new Set());
      }
      displayTextOwners.get(displayText)!.add(identity);
    }
  }

  if (matchedIdentities.size !== identityTokens.size) {
    return false;
  }
  for (const owners of keyOwners.values()) {
    if (owners.size !== 1) {
      return false;
    }
  }

  for (const [identity, token] of identityTokens.entries()) {
    const expectedCount = countOccurrences(expectedText, token);
    const keys = [...(keysByIdentity.get(identity) ?? [])].sort((a, b) => b.length - a.length);
    for (const key of keys) {
      actualText = actualText.split(key).join(token);
    }
    const remainingCount = expectedCount - countOccurrences(actualText, token);
    if (remainingCount < 0) {
      return false;
    }
    if (remainingCount === 0) {
      continue;
    }
    const renderedCandidates = [...(displayTextByIdentity.get(identity) ?? [])].filter(
      (displayText) => {
        const owners = displayTextOwners.get(displayText);
        return (
          owners !== undefined &&
          owners.size === 1 &&
          owners.has(identity) &&
          countOccurrences(actualText, displayText) === remainingCount
        );
      },
    );
    if (renderedCandidates.length !== 1) {
      return false;
    }
    actualText = actualText.split(renderedCandidates[0]!).join(token);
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

function loadReplyReceiptLedger(inboxDir: string): {
  readonly ledgerPath: string;
  readonly ledger: ReplyReceiptLedger;
} {
  const ledgerPath = join(inboxDir, "replies", "receipts.json");
  if (!existsSync(ledgerPath)) {
    return {
      ledgerPath,
      ledger: {
        schema_version: REPLY_RECEIPT_LEDGER_SCHEMA_VERSION,
        receipts: {},
      },
    };
  }
  const parsed = JSON.parse(readFileSync(ledgerPath, "utf-8")) as Record<string, unknown>;
  if (
    parsed === null ||
    typeof parsed !== "object" ||
    Array.isArray(parsed) ||
    parsed.schema_version !== REPLY_RECEIPT_LEDGER_SCHEMA_VERSION ||
    parsed.receipts === null ||
    typeof parsed.receipts !== "object" ||
    Array.isArray(parsed.receipts)
  ) {
    const err = new Error("lark reply receipt ledger is invalid");
    err.name = "ValueError";
    throw err;
  }
  return {
    ledgerPath,
    ledger: parsed as unknown as ReplyReceiptLedger,
  };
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
  const enabled = options.enabled ?? true;
  const message = String(options.messageId ?? "").trim();
  if (!enabled || !LARK_MESSAGE_ID_PATTERN.test(message)) {
    return false;
  }
  if (
    !options.eventId ||
    !PROVIDER_RECEIPT_DIGEST_PATTERN.test(String(options.providerReceipt ?? ""))
  ) {
    return false;
  }
  if (!existsSync(options.inboxDir) || !statSync(options.inboxDir).isDirectory()) {
    return false;
  }
  const eventRef = externalEventRef(options.eventId);
  const purpose = (options.receiptPurpose ?? REPLY_RECEIPT_PURPOSE_FINAL_ANSWER).trim();
  const { ledgerPath, ledger } = loadReplyReceiptLedger(options.inboxDir);
  const existing = ledger.receipts[message];
  if (
    existing &&
    existing.event_ref === eventRef &&
    existing.status === "sent_verified" &&
    (!purpose || existing.receipt_purpose === purpose)
  ) {
    return false;
  }
  const entry: ReplyReceiptEntry = {
    event_ref: eventRef,
    provider_receipt: options.providerReceipt,
    status: "sent_verified",
    ...(options.replyMessageId ? { message_ref: options.replyMessageId } : {}),
    ...(purpose ? { receipt_purpose: purpose } : {}),
  };
  const nextReceipts: Record<string, ReplyReceiptEntry> = {
    ...ledger.receipts,
    [message]: entry,
  };
  const repliesDir = join(options.inboxDir, "replies");
  mkdirSync(repliesDir, { recursive: true, mode: 0o700 });
  try {
    chmodSync(repliesDir, 0o700);
  } catch {
    // Ignore on filesystems without POSIX permissions.
  }
  const tempPath = join(repliesDir, `.receipts.json.tmp.${process.pid}.${randomUUID()}`);
  writeFileSync(
    tempPath,
    `${JSON.stringify(
      {
        schema_version: REPLY_RECEIPT_LEDGER_SCHEMA_VERSION,
        receipts: nextReceipts,
        updated_at: new Date().toISOString(),
      },
      null,
      2,
    )}\n`,
    { encoding: "utf-8", mode: 0o600 },
  );
  try {
    chmodSync(tempPath, 0o600);
  } catch {
    // Ignore on non-POSIX filesystems.
  }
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
  if (!LARK_MESSAGE_ID_PATTERN.test(message)) {
    const err = new Error("reply receipt readback requires a valid Lark message id");
    err.name = "ValueError";
    throw err;
  }
  const { ledger } = loadReplyReceiptLedger(options.inboxDir);
  const receipt = ledger.receipts[message] ?? null;
  let verified = receipt !== null && receipt.status === "sent_verified";
  if (verified && receipt !== null && options.expectedEventId) {
    verified = receipt.event_ref === externalEventRef(options.expectedEventId);
  }
  return {
    ok: true,
    schema_version: REPLY_RECEIPT_READBACK_SCHEMA_VERSION,
    write_performed: false,
    message_id: message,
    verified,
    receipt: verified ? receipt : null,
  };
}

/**
 * Typed RPC dispatcher invoked over the persistent `ts_runtime` IPC channel
 * by `loopx/extensions/lark/outbound.py`.
 */
export function outboundRpcDispatch(payload: unknown): unknown {
  if (payload === null || typeof payload !== "object" || Array.isArray(payload)) {
    const err = new Error("outboundRpcDispatch payload must be an object");
    err.name = "ValueError";
    throw err;
  }
  const req = payload as Record<string, unknown>;
  const op = String(req.op ?? "");
  switch (op) {
    case "normalize_text":
      return normalizeLarkOutboundText(req.value, {
        limit: req.limit === null ? null : typeof req.limit === "number" ? req.limit : undefined,
        preserveFormat: Boolean(req.preserveFormat),
      });
    case "split_text":
      return splitLarkOutboundText(req.value, {
        limit: typeof req.limit === "number" ? req.limit : undefined,
        preserveFormat: Boolean(req.preserveFormat),
        maxParts:
          req.maxParts === null
            ? null
            : typeof req.maxParts === "number"
              ? req.maxParts
              : undefined,
        overflowNote:
          req.overflowNote === null
            ? null
            : typeof req.overflowNote === "string"
              ? req.overflowNote
              : undefined,
      });
    case "safe_plain_text_fallback":
      return safeLarkPlainTextFallback(req.value);
    case "preview_matches":
      return larkProviderPreviewMatchesOutbound({
        outboundText: String(req.outboundText ?? ""),
        payload:
          req.payload !== null && typeof req.payload === "object" && !Array.isArray(req.payload)
            ? (req.payload as Record<string, unknown>)
            : {},
      });
    case "readback_matches":
      return larkReadbackMatchesOutbound({
        outboundText: String(req.outboundText ?? ""),
        message:
          req.message !== null && typeof req.message === "object" && !Array.isArray(req.message)
            ? (req.message as Record<string, unknown>)
            : {},
        verifiedBotAliases:
          req.verifiedBotAliases !== null &&
          typeof req.verifiedBotAliases === "object" &&
          !Array.isArray(req.verifiedBotAliases)
            ? (req.verifiedBotAliases as Record<string, string>)
            : null,
      });
    default: {
      const err = new Error(`unsupported outbound RPC operation: ${op}`);
      err.name = "ValueError";
      throw err;
    }
  }
}
