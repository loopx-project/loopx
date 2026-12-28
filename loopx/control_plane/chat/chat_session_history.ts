import { createHash, randomUUID } from "node:crypto";
import type { JsonObject } from "../effect_program.ts";
import type { SourceNumbers } from "../runtime_decode.ts";
import {
  appendMessageUnderLock,
  applySourceNumberTokens,
  assertContainedNonSymlink,
  chatStorePaths,
  cloneObjectWithNumbers,
  collectOutputNumberTokens,
  copySourceNumbersForTree,
  decodeChatJournalLines,
  isRecord,
  messagesPath,
  nodeErrCode,
  opaqueId,
  openRegularNoFollow,
  parseHeldLocks,
  readJsonlParsed,
  requireMatchingMessageReplay,
  throwChatKeyError,
  throwChatOsError,
  utcNowIso,
  withChatLocks,
  type ChatStorePaths,
} from "./chat_store_io.ts";

// Bounded in-process transcript LRU cache keyed by resolved messages.jsonl path.
const PAGED_HISTORY_MAX_SESSIONS = 4;
const PAGED_HISTORY_MAX_BYTES = 256 * 1024 * 1024;
const PAGED_HISTORY_MAX_ROWS = 65_536;

interface CachedHistoryEntry {
  readonly digestHex: string;
  readonly byteSize: number;
  readonly rows: JsonObject[];
  readonly numbers: SourceNumbers;
}

const pagedHistoryCache = new Map<string, CachedHistoryEntry>();

function touchHistoryCache(key: string, entry: CachedHistoryEntry): void {
  pagedHistoryCache.delete(key);
  pagedHistoryCache.set(key, entry);
  let totalBytes = 0;
  let totalRows = 0;
  for (const item of pagedHistoryCache.values()) {
    totalBytes += item.byteSize;
    totalRows += item.rows.length;
  }
  while (
    pagedHistoryCache.size > PAGED_HISTORY_MAX_SESSIONS ||
    totalBytes > PAGED_HISTORY_MAX_BYTES ||
    totalRows > PAGED_HISTORY_MAX_ROWS
  ) {
    const oldest = pagedHistoryCache.entries().next();
    if (oldest.done) break;
    pagedHistoryCache.delete(oldest.value[0]);
    totalBytes -= oldest.value[1].byteSize;
    totalRows -= oldest.value[1].rows.length;
  }
}

export function dropHistoryCacheForSession(paths: ChatStorePaths, sessionId: string): void {
  pagedHistoryCache.delete(messagesPath(paths, sessionId));
}

export async function readPagedHistoryMessagesUnlocked(
  paths: ChatStorePaths,
  sessionId: string,
  strict: boolean,
): Promise<{ rows: JsonObject[]; numbers: SourceNumbers; digestHex: string | null }> {
  const mPath = messagesPath(paths, sessionId);
  await assertContainedNonSymlink(paths, mPath);
  let buf: Buffer;
  try {
    const handle = await openRegularNoFollow(mPath);
    try {
      buf = await handle.readFile();
    } finally {
      await handle.close();
    }
  } catch (error) {
    if (nodeErrCode(error) === "ENOENT") {
      buf = Buffer.alloc(0);
    } else if (!strict) {
      return { rows: [], numbers: new WeakMap(), digestHex: null };
    } else {
      throwChatOsError("Chat messages journal is unreadable", [mPath]);
    }
  }
  const size = buf.length;
  const digestHex =
    size <= PAGED_HISTORY_MAX_BYTES
      ? createHash("sha256").update(buf).digest("hex")
      : null;
  if (digestHex !== null) {
    const cached = pagedHistoryCache.get(mPath);
    if (cached && cached.digestHex === digestHex) {
      touchHistoryCache(mPath, cached);
      const cloned = cached.rows.map((row) =>
        cloneObjectWithNumbers(row, cached.numbers),
      );
      const numbers: SourceNumbers = new WeakMap();
      const rows = cloned.map((item) => {
        copySourceNumbersForTree(item.value, item.numbers, numbers);
        return item.value;
      });
      return { rows, numbers, digestHex };
    }
    if (cached) pagedHistoryCache.delete(mPath);
  }
  let decoded;
  try {
    decoded = decodeChatJournalLines(buf, true);
  } catch (error) {
    if (strict) throw error;
    return {
      ...decodeChatJournalLines(buf, false),
      digestHex: null,
    };
  }
  if (digestHex !== null && decoded.rows.length <= PAGED_HISTORY_MAX_ROWS) {
    const clonedRows: JsonObject[] = [];
    const savedNumbers: SourceNumbers = new WeakMap();
    for (const row of decoded.rows) {
      const cloned = cloneObjectWithNumbers(row, decoded.numbers);
      copySourceNumbersForTree(cloned.value, cloned.numbers, savedNumbers);
      clonedRows.push(cloned.value);
    }
    touchHistoryCache(mPath, {
      digestHex,
      byteSize: size,
      rows: clonedRows,
      numbers: savedNumbers,
    });
  }
  return { rows: decoded.rows, numbers: decoded.numbers, digestHex };
}

export async function appendMessage(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const mPath = messagesPath(paths, sessionId);
  const heldLocks = parseHeldLocks(params.held_locks);
  const explicitMessageId =
    typeof params.message_id === "string" && params.message_id ? params.message_id : null;
  const origin = typeof params.origin === "string" && params.origin ? params.origin : null;
  const returnSourceMessageId =
    typeof params.return_source_message_id === "string"
      ? params.return_source_message_id
      : null;
  const archiveChecked = params.archive_checked === true;
  const inputNumbers = applySourceNumberTokens(params, params.source_number_tokens);
  const attachments = Array.isArray(params.attachments)
    ? (params.attachments as JsonObject[])
    : null;
  const uploads = Array.isArray(params.uploads) ? (params.uploads as JsonObject[]) : null;
  const goalDraft = isRecord(params.goal_draft) ? params.goal_draft : null;
  const gitChanges =
    isRecord(params.git_changes) && Object.keys(params.git_changes).length > 0
      ? params.git_changes
      : null;
  const role = String(params.role ?? "");
  const turnId = typeof params.turn_id === "string" && params.turn_id ? params.turn_id : null;
  const returnDispatchProvider =
    typeof params.return_dispatch_provider === "string" && params.return_dispatch_provider
      ? params.return_dispatch_provider
      : null;
  const errorCode =
    typeof params.error_code === "string" && params.error_code ? params.error_code : null;
  const createdAt =
    typeof params.created_at === "string" && params.created_at ? params.created_at : null;

  return await withChatLocks(paths, [mPath], async () => {
    const candidateId = opaqueId(
      explicitMessageId || randomUUID().replaceAll("-", ""),
      "message_id",
    );
    const candidateTurnId = turnId ? opaqueId(turnId, "turn_id") : null;
    if (explicitMessageId) {
      const checkAnchor = origin === "manager_followup" && returnSourceMessageId !== null;
      const parsed = await readJsonlParsed(mPath, {
        strict: checkAnchor,
        raiseOnError: checkAnchor,
        paths,
      });
      const candidate: JsonObject = {
        schema_version: "loopx_chat_message_v1",
        message_id: candidateId,
        turn_id: candidateTurnId,
        role,
        text: String(params.text ?? ""),
        ...(origin ? { origin: opaqueId(origin, "origin") } : {}),
        ...(attachments && attachments.length > 0 ? { attachments } : {}),
        ...(uploads && uploads.length > 0 ? { uploads } : {}),
        ...(goalDraft && role === "agent" ? { goal_draft: goalDraft } : {}),
        ...(gitChanges && role === "agent" ? { git_changes: gitChanges } : {}),
        ...(returnDispatchProvider && origin === "manager_followup" && role === "agent"
          ? { return_dispatch_provider: opaqueId(returnDispatchProvider, "return_dispatch_provider") }
          : {}),
        ...(errorCode && role === "error"
          ? { error_code: opaqueId(errorCode, "error_code") }
          : {}),
      };
      for (const existing of parsed.rows) {
        if (existing.message_id === candidateId) {
          requireMatchingMessageReplay(existing, candidate, parsed.numbers, inputNumbers);
          const out: JsonObject = { message: existing };
          return {
            ...out,
            source_number_tokens: collectOutputNumberTokens(out, parsed.numbers),
          };
        }
      }
      const sourceStillLive =
        checkAnchor &&
        parsed.rows.some(
          (row) =>
            row.message_id === returnSourceMessageId &&
            row.schema_version === "loopx_chat_message_v1" &&
            row.role === "user" &&
            row.turn_id === candidateTurnId,
        );
      if (origin === "manager_followup" && !sourceStillLive && !archiveChecked) {
        const cand: JsonObject = { ...candidate, created_at: createdAt || utcNowIso() };
        const outNumbers: SourceNumbers = new WeakMap();
        copySourceNumbersForTree(candidate, inputNumbers, outNumbers);
        const topTokens = inputNumbers.get(candidate);
        if (topTokens) outNumbers.set(cand, new Map(topTokens));
        const out: JsonObject = {
          needs_archive_check: true,
          candidate: cand,
        };
        return {
          ...out,
          source_number_tokens: collectOutputNumberTokens(out, outNumbers),
        };
      }
    }
    const appended = await appendMessageUnderLock(
      paths,
      sessionId,
      {
        role,
        text: String(params.text ?? ""),
        turnId: candidateTurnId,
        attachments,
        uploads,
        origin,
        messageId: explicitMessageId,
        goalDraft,
        gitChanges,
        returnDispatchProvider,
        queueInputRevision:
          typeof params.queue_input_revision === "number" &&
          Number.isSafeInteger(params.queue_input_revision) &&
          params.queue_input_revision > 0
            ? params.queue_input_revision
            : null,
        errorCode,
        createdAt,
      },
      inputNumbers,
    );
    dropHistoryCacheForSession(paths, sessionId);
    const out: JsonObject = { message: appended.row };
    return {
      ...out,
      source_number_tokens: collectOutputNumberTokens(out, appended.numbers),
    };
  }, { heldLocks });
}

export async function readMessages(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const strict = params.strict === true;
  const history = await readPagedHistoryMessagesUnlocked(paths, sessionId, strict);
  const out: JsonObject = {
    messages: history.rows,
    ...(history.digestHex !== null ? { journal_sha256: history.digestHex } : {}),
  };
  return {
    ...out,
    source_number_tokens: collectOutputNumberTokens(out, history.numbers),
  };
}

export async function readHistoryMessage(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const messageId = String(params.message_id);
  const history = await readPagedHistoryMessagesUnlocked(paths, sessionId, true);
  const matches = history.rows.filter((row) => row.message_id === messageId);
  if (matches.length === 1) {
    const out: JsonObject = { message: matches[0] };
    return {
      ...out,
      source_number_tokens: collectOutputNumberTokens(out, history.numbers),
    };
  }
  if (matches.length > 1) {
    throwChatKeyError("message unavailable");
  }
  return { message: null };
}

export async function invalidateSessionCaches(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  dropHistoryCacheForSession(paths, sessionId);
  return { ok: true };
}
