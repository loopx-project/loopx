import {
  closeSync,
  constants,
  fstatSync,
  fsyncSync,
  ftruncateSync,
  lstatSync,
  openSync,
  readSync,
  statSync,
  writeSync,
} from "node:fs";
import {
  chmod,
  lstat,
  mkdir,
  open,
  readdir,
  realpath,
  rename,
  rm,
  type FileHandle,
} from "node:fs/promises";
import { createHash, randomUUID } from "node:crypto";
import { basename, dirname, join, resolve, sep } from "node:path";

import type { JsonObject } from "../effect_program.ts";
import {
  EffectRuntimeConflictError,
  EffectRuntimeRequestError,
} from "../effect_runtime_errors.ts";
import {
  acquireFileMutationLock,
  claimFileMutationLock,
  mutationLockOwner,
  releaseFileMutationLock,
  releaseFileMutationLockClaim,
  withFileMutationLock,
  type FileMutationLockClaim,
} from "../effect_runtime_io.ts";
import {
  parseJsonSource,
  parsedSourceNumberTokens,
  sourceNumberTokens,
  type SourceNumbers,
} from "../runtime_decode.ts";

export const CHAT_SESSION_SCHEMA_VERSION = "loopx_chat_session_state_v1";
export const CHAT_TURN_SCHEMA_VERSION = "loopx_chat_turn_state_v1";
// A required stream write may outlast ordinary contention. Two sequential
// writes at a forced checkpoint still fit the bridge's 45 s write budget.
export const STREAM_WRITE_LOCK_MS = 15_000;
export const CHAT_EVENT_SCHEMA_VERSION = "loopx_chat_event_v1";
export const CHAT_MESSAGE_SCHEMA_VERSION = "loopx_chat_message_v1";
export const CHAT_INGRESS_SCHEMA_VERSION = "loopx_chat_ingress_receipt_v1";
export const CHAT_SESSION_MODE_MANAGED = "managed_runtime";
export const CHAT_SESSION_MODE_ATTACHED = "attached_host";
export const CHAT_JSON_MAX_BYTES = 64_000;
export const MAX_COMPACTED_STEP_OUTCOMES = 80;

const SLOT_PATTERN = /^[a-z][a-z0-9-]{0,23}$/;
export function isSubscriptionSlot(value: unknown): value is string {
  return typeof value === "string" && value !== "openai-api" && SLOT_PATTERN.test(value);
}

export const QUEUED_TURN_ATTACHMENTS_INVALID_CODE = "queued_turn_attachments_invalid";
export const QUEUED_TURN_ATTACHMENTS_INVALID_ERROR =
  "queued Turn attachments must be null or a list of objects";
export const QUEUED_TURN_MUTATION_INVALID_CODE = "queued_turn_mutation_invalid";
export const QUEUED_TURN_MUTATION_INVALID_ERROR =
  "queued Turn mutation receipt is invalid";

export const TERMINAL_EVENT_BY_TURN_STATE: Readonly<Record<string, string>> = {
  completed: "turn.completed",
  interrupted: "turn.interrupted",
  failed: "turn.failed",
  timed_out: "turn.failed",
};

export const TERMINAL_TURN_STATES = new Set(Object.keys(TERMINAL_EVENT_BY_TURN_STATE));
export const TERMINAL_EVENT_KINDS = new Set(Object.values(TERMINAL_EVENT_BY_TURN_STATE));
export const NONTERMINAL_TURN_STATES = new Set([
  "queued",
  "starting",
  "running",
  "completing",
  "interrupting",
]);
export const REPLAY_ONLY_EVENT_KINDS = new Set([
  "answer.delta",
  "assistant.delta",
  "agent.phase",
  "turn.activity",
]);

const OPAQUE_ID_PATTERN = /^[A-Za-z0-9._-]{1,160}$/;

export const MESSAGE_PAYLOAD_FIELDS = [
  "role",
  "text",
  "turn_id",
  "origin",
  "attachments",
  "uploads",
  "goal_draft",
  "git_changes",
] as const;

const UTF8_STRICT = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });

export const CHAT_ERROR_CODES = {
  key: "chat_key_error",
  value: "chat_value_error",
  runtime: "chat_runtime_error",
  os: "chat_os_error",
  attachmentRecovery: "chat_attachment_recovery_error",
  acceptanceRead: "chat_turn_acceptance_read_error",
  messageConflict: "chat_message_conflict",
  busy: "chat_session_busy",
  conflict: "chat_session_conflict",
  turnReplayConflict: "chat_turn_replay_conflict",
  turnPreconditionFailed: "chat_turn_precondition_failed",
  fileExists: "chat_file_exists",
} as const;

export function throwChatKeyError(message: string): never {
  throw new EffectRuntimeRequestError(message, CHAT_ERROR_CODES.key);
}

export function throwChatValueError(message: string): never {
  throw new EffectRuntimeRequestError(message, CHAT_ERROR_CODES.value);
}

export function throwChatRuntimeError(message: string): never {
  throw new EffectRuntimeRequestError(message, CHAT_ERROR_CODES.runtime);
}

export function throwChatOsError(message: string, details?: readonly string[]): never {
  throw new EffectRuntimeRequestError(message, CHAT_ERROR_CODES.os, details);
}

export function throwChatAttachmentRecoveryError(message = QUEUED_TURN_ATTACHMENTS_INVALID_ERROR): never {
  throw new EffectRuntimeRequestError(message, CHAT_ERROR_CODES.attachmentRecovery);
}

export function throwChatAcceptanceReadError(message: string): never {
  throw new EffectRuntimeRequestError(message, CHAT_ERROR_CODES.acceptanceRead);
}

export function throwChatMessageConflictError(messageId: string, field: string): never {
  throw new EffectRuntimeRequestError(
    `message_id conflicts with existing message payload field: ${field}`,
    CHAT_ERROR_CODES.messageConflict,
    [`${messageId}:${field}`],
  );
}

export function throwChatConflictError(message: string): never {
  throw new EffectRuntimeConflictError(message, CHAT_ERROR_CODES.conflict);
}

export function throwChatTurnReplayConflictError(message: string): never {
  throw new EffectRuntimeRequestError(message, CHAT_ERROR_CODES.turnReplayConflict);
}

export function throwChatTurnPreconditionFailedError(message: string): never {
  throw new EffectRuntimeRequestError(message, CHAT_ERROR_CODES.turnPreconditionFailed);
}

export function throwChatFileExistsError(message: string): never {
  throw new EffectRuntimeRequestError(message, CHAT_ERROR_CODES.fileExists);
}

export function isRecord(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function asRecord(value: unknown): JsonObject {
  return isRecord(value) ? value : {};
}

export function asString(value: unknown, fallback = ""): string {
  if (value === null || value === undefined) return fallback;
  return String(value);
}

export function opaqueId(value: unknown, field: string): string {
  const token = (value === null || value === undefined ? "" : String(value)).trim();
  if (!OPAQUE_ID_PATTERN.test(token)) {
    throwChatValueError(`${field} must be a compact opaque id`);
  }
  return token;
}

export function dirOpaqueId(value: unknown, field: string): string {
  const token = opaqueId(value, field);
  if (token === "." || token === "..") {
    throwChatValueError(`${field} must be a compact opaque id`);
  }
  return token;
}

export function utcNowIso(): string {
  return new Date().toISOString();
}

export function parseInstantMs(value: unknown): number | null {
  if (value === null || value === undefined) return null;
  const raw = String(value).trim();
  if (!raw) return null;
  const normalized = raw.endsWith("Z") ? raw : raw.replace(/\+00:00$/, "Z");
  const ms = Date.parse(normalized);
  return Number.isFinite(ms) ? ms : null;
}

export function chronologyKey(value: unknown): [number, number, string, string] {
  const raw = value === null || value === undefined ? "" : String(value);
  const trimmed = raw.trim();
  if (!trimmed) return [0, -Infinity, "", raw];
  const fracMatch = /\.(\d+)(?=(?:Z|[+-]\d{2}:\d{2})$)/i.exec(trimmed);
  const fracNorm = fracMatch ? fracMatch[1].replace(/0+$/, "") : "";
  const withoutFrac = fracMatch
    ? `${trimmed.slice(0, fracMatch.index)}${trimmed.slice(fracMatch.index + fracMatch[0].length)}`
    : trimmed;
  const normalized = withoutFrac.endsWith("Z")
    ? withoutFrac
    : withoutFrac.replace(/\+00:00$/, "Z");
  const wholeSecMs = Date.parse(normalized);
  if (!Number.isFinite(wholeSecMs)) return [0, -Infinity, "", raw];
  return [1, wholeSecMs, fracNorm, raw];
}

export function compareChronology(a: unknown, b: unknown): number {
  const ka = chronologyKey(a);
  const kb = chronologyKey(b);
  if (ka[0] !== kb[0]) return ka[0] - kb[0];
  if (ka[1] !== kb[1]) return ka[1] < kb[1] ? -1 : 1;
  if (ka[2] !== kb[2]) return ka[2] < kb[2] ? -1 : 1;
  return ka[3] < kb[3] ? -1 : ka[3] > kb[3] ? 1 : 0;
}

export interface ChatStorePaths {
  readonly runtimeRoot: string;
  readonly chatRoot: string;
  readonly sessionsRoot: string;
  readonly runtimeActivationPath: string;
}

export function chatStorePaths(runtimeRoot: string): ChatStorePaths {
  const resolvedRoot = resolve(runtimeRoot);
  const chatRoot = join(resolvedRoot, "chat");
  return {
    runtimeRoot: resolvedRoot,
    chatRoot,
    sessionsRoot: join(chatRoot, "sessions"),
    runtimeActivationPath: join(chatRoot, "runtime-activation"),
  };
}

export function sessionDir(paths: ChatStorePaths, sessionId: string): string {
  return join(paths.sessionsRoot, dirOpaqueId(sessionId, "session_id"));
}

export function sessionPath(paths: ChatStorePaths, sessionId: string): string {
  return join(sessionDir(paths, sessionId), "session.json");
}

export function maintenancePath(paths: ChatStorePaths, sessionId: string): string {
  return join(sessionDir(paths, sessionId), ".maintenance");
}

export function turnPath(paths: ChatStorePaths, sessionId: string, turnId: string): string {
  return join(sessionDir(paths, sessionId), "turns", `${dirOpaqueId(turnId, "turn_id")}.json`);
}

export function eventPath(paths: ChatStorePaths, sessionId: string, turnId: string): string {
  return join(
    sessionDir(paths, sessionId),
    "turns",
    `${dirOpaqueId(turnId, "turn_id")}.events.jsonl`,
  );
}

export function ingressPath(paths: ChatStorePaths, sessionId: string, ingressId: string): string {
  return join(
    sessionDir(paths, sessionId),
    "ingress",
    `${dirOpaqueId(ingressId, "client_ingress_id")}.json`,
  );
}

export function deliveryPath(paths: ChatStorePaths, sessionId: string, ingressId: string): string {
  return join(
    sessionDir(paths, sessionId),
    "ingress",
    `${dirOpaqueId(ingressId, "client_ingress_id")}.delivery`,
  );
}

export function messagesPath(paths: ChatStorePaths, sessionId: string): string {
  return join(sessionDir(paths, sessionId), "messages.jsonl");
}

export function nativeResultPath(paths: ChatStorePaths, sessionId: string, turnId: string): string {
  return join(
    sessionDir(paths, sessionId),
    "native-results",
    `${dirOpaqueId(turnId, "turn_id")}.json`,
  );
}

export function nodeErrCode(error: unknown): string | undefined {
  return typeof error === "object" && error !== null && "code" in error
    ? typeof (error as { code?: unknown }).code === "string"
      ? (error as { code: string }).code
      : undefined
    : undefined;
}

export async function pathExistsLex(path: string): Promise<boolean> {
  try {
    await lstat(path);
    return true;
  } catch (error) {
    if (nodeErrCode(error) === "ENOENT") return false;
    throw error;
  }
}

export async function assertNotSymlink(path: string): Promise<void> {
  try {
    const info = await lstat(path);
    if (info.isSymbolicLink()) {
      throwChatOsError("Symbolic link is not allowed in Chat storage", [path]);
    }
  } catch (error) {
    if (nodeErrCode(error) === "ENOENT") return;
    throw error;
  }
}

export async function assertContainedNonSymlink(
  paths: ChatStorePaths,
  targetPath: string,
): Promise<void> {
  const rootResolved = resolve(paths.runtimeRoot);
  const fullResolved = resolve(targetPath);
  const prefix = rootResolved.endsWith(sep) ? rootResolved : `${rootResolved}${sep}`;
  if (fullResolved !== rootResolved && !fullResolved.startsWith(prefix)) {
    throwChatOsError("Chat storage path escapes runtime root", [targetPath]);
  }
  const rel = fullResolved.slice(prefix.length);
  const parts = rel.split(sep).filter(Boolean);
  let cursor = rootResolved;
  for (const part of parts) {
    cursor = join(cursor, part);
    await assertNotSymlink(cursor);
  }
  let rootReal: string;
  try {
    rootReal = await realpath(rootResolved);
  } catch {
    return;
  }
  let probe = fullResolved;
  while (probe !== rootResolved && probe.startsWith(prefix)) {
    try {
      const probeReal = await realpath(probe);
      const realPrefix = rootReal.endsWith(sep) ? rootReal : `${rootReal}${sep}`;
      if (probeReal !== rootReal && !probeReal.startsWith(realPrefix)) {
        throwChatOsError("Chat storage path escapes runtime root", [targetPath]);
      }
      break;
    } catch (error) {
      if (nodeErrCode(error) !== "ENOENT") throw error;
      probe = dirname(probe);
    }
  }
}

export async function openRegularNoFollow(path: string): Promise<FileHandle> {
  const flags =
    constants.O_RDONLY |
    (constants.O_NOFOLLOW ?? 0) |
    (constants.O_NONBLOCK ?? 0);
  const handle = await open(path, flags);
  try {
    const info = await handle.stat();
    if (!info.isFile()) {
      throwChatOsError("Chat storage target must be a regular file", [path]);
    }
    return handle;
  } catch (error) {
    await handle.close().catch(() => {});
    throw error;
  }
}

export function openRegularNoFollowSync(path: string): number {
  const flags =
    constants.O_RDONLY |
    (constants.O_NOFOLLOW ?? 0) |
    (constants.O_NONBLOCK ?? 0);
  const fd = openSync(path, flags);
  try {
    const info = fstatSync(fd);
    if (!info.isFile()) {
      throwChatOsError("Chat storage target must be a regular file", [path]);
    }
    return fd;
  } catch (error) {
    try {
      closeSync(fd);
    } catch {
      // ignore close errors
    }
    throw error;
  }
}

/**
 * Serialize JSON compactly while preserving exact >53-bit integer source tokens
 * recorded by `parseJsonSource` or passed through RPC `source_number_tokens`.
 */
export function stringifyJsonWithNumbers(
  value: unknown,
  numbers?: SourceNumbers,
): string {
  if (value === null || value === undefined) return "null";
  if (typeof value === "boolean" || typeof value === "number" || typeof value === "string") {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    const fieldMap = numbers?.get(value);
    const parts: string[] = [];
    for (let i = 0; i < value.length; i += 1) {
      const item = value[i];
      const token = fieldMap?.get(String(i));
      if (token !== undefined) {
        parts.push(token);
      } else {
        parts.push(stringifyJsonWithNumbers(item, numbers));
      }
    }
    return `[${parts.join(",")}]`;
  }
  if (typeof value === "object") {
    const record = value as Record<string, unknown>;
    const fieldMap = numbers?.get(record);
    const parts: string[] = [];
    for (const [key, item] of Object.entries(record)) {
      if (item === undefined) continue;
      const token = fieldMap?.get(key);
      const encoded =
        token !== undefined ? token : stringifyJsonWithNumbers(item, numbers);
      parts.push(`${JSON.stringify(key)}:${encoded}`);
    }
    return `{${parts.join(",")}}`;
  }
  return JSON.stringify(value);
}

export function applySourceNumberTokens(
  target: unknown,
  suppliedTokens: unknown,
  numbers: SourceNumbers = new WeakMap(),
): SourceNumbers {
  if (suppliedTokens === undefined || !isRecord(target)) return numbers;
  const validated = sourceNumberTokens(target, suppliedTokens);
  for (const { path, token } of validated) {
    let container: unknown = target;
    for (let i = 0; i < path.length - 1; i += 1) {
      const seg = path[i];
      if (container === null || typeof container !== "object") {
        container = null;
        break;
      }
      container = (container as Record<string | number, unknown>)[seg];
    }
    if (container === null || typeof container !== "object") continue;
    const leafKey = String(path[path.length - 1]);
    const map = numbers.get(container) ?? new Map<string, string>();
    map.set(leafKey, token);
    numbers.set(container, map);
  }
  return numbers;
}

export function mergeSourceNumbers(
  target: SourceNumbers,
  ...sources: (SourceNumbers | undefined)[]
): SourceNumbers {
  // WeakMaps are keyed by object identity, so mutating entries on the same
  // object instances already preserves tokens; callers copy maps when cloning.
  void sources;
  return target;
}

export function cloneObjectWithNumbers(
  source: JsonObject,
  numbers?: SourceNumbers,
): { value: JsonObject; numbers: SourceNumbers } {
  const nextNumbers: SourceNumbers = new WeakMap();
  const clone = (item: unknown): unknown => {
    if (item === null || typeof item !== "object") return item;
    if (Array.isArray(item)) {
      const copy = item.map((child) => clone(child));
      const map = numbers?.get(item);
      if (map) nextNumbers.set(copy, new Map(map));
      return copy;
    }
    const copy: JsonObject = {};
    for (const [k, v] of Object.entries(item as JsonObject)) {
      if (v === undefined) continue;
      copy[k] = clone(v);
    }
    const map = numbers?.get(item);
    if (map) nextNumbers.set(copy, new Map(map));
    return copy;
  };
  return { value: clone(source) as JsonObject, numbers: nextNumbers };
}

export function collectOutputNumberTokens(
  value: unknown,
  numbers?: SourceNumbers,
): [(string | number)[], string][] {
  return parsedSourceNumberTokens(value, numbers);
}

/**
 * Copy WeakMap source-number metadata from `src` onto a newly spread shallow
 * object `dst` so exact >53-bit integer spellings survive object cloning.
 */
export function propagateObjectNumberTokens(
  src: object,
  dst: object,
  numbers?: SourceNumbers,
): void {
  if (!numbers) return;
  const map = numbers.get(src);
  if (map) numbers.set(dst, new Map(map));
}

export function hasIntegralFloatToken(
  value: object,
  key: string,
  numbers?: SourceNumbers,
): boolean {
  const token = numbers?.get(value)?.get(key);
  if (token === undefined) return false;
  return /[.eE]/.test(token);
}

export async function readChatJsonParsed(
  path: string,
  paths: ChatStorePaths,
  onReadError?: (error: unknown) => void,
): Promise<{ value: JsonObject; numbers: SourceNumbers }> {
  await assertContainedNonSymlink(paths, path);
  try {
    const info = await lstat(path);
    if (info.isSymbolicLink() || !info.isFile()) {
      return { value: {}, numbers: new WeakMap() };
    }
    const handle = await openRegularNoFollow(path);
    let raw: string;
    try {
      raw = UTF8_STRICT.decode(await handle.readFile());
    } finally {
      await handle.close();
    }
    const parsed = parseJsonSource(raw);
    if (!isRecord(parsed.value)) {
      return { value: {}, numbers: new WeakMap() };
    }
    return { value: parsed.value, numbers: parsed.numbers };
  } catch (error) {
    onReadError?.(error);
    return { value: {}, numbers: new WeakMap() };
  }
}

export async function readChatJson(path: string, paths: ChatStorePaths): Promise<JsonObject> {
  return (await readChatJsonParsed(path, paths)).value;
}

export async function readChatJsonStrictParsed(
  path: string,
  errorMessage: string,
  paths: ChatStorePaths,
): Promise<{ value: JsonObject; numbers: SourceNumbers } | null> {
  try {
    await assertContainedNonSymlink(paths, path);
  } catch {
    throwChatOsError(errorMessage, [path]);
  }
  let info;
  try {
    info = await lstat(path);
  } catch (error) {
    if (nodeErrCode(error) === "ENOENT") return null;
    throwChatOsError(errorMessage, [path]);
  }
  if (info.isSymbolicLink() || !info.isFile()) {
    throwChatOsError(errorMessage, [path]);
  }
  let raw: string;
  try {
    const handle = await openRegularNoFollow(path);
    try {
      raw = UTF8_STRICT.decode(await handle.readFile());
    } finally {
      await handle.close();
    }
  } catch {
    throwChatOsError(errorMessage, [path]);
  }
  let parsed: { value: unknown; numbers: SourceNumbers };
  try {
    parsed = parseJsonSource(raw);
  } catch {
    throwChatOsError(errorMessage, [path]);
  }
  if (!isRecord(parsed.value)) {
    throwChatOsError(errorMessage, [path]);
  }
  return { value: parsed.value, numbers: parsed.numbers };
}

export async function atomicWriteChatJson(
  path: string,
  payload: JsonObject,
  options: { preserveMode?: boolean; numbers?: SourceNumbers; paths: ChatStorePaths },
): Promise<void> {
  await assertContainedNonSymlink(options.paths, path);
  const dir = dirname(path);
  await mkdir(dir, { recursive: true, mode: 0o700 });
  await assertNotSymlink(path);
  let targetMode = 0o600;
  if (options.preserveMode) {
    try {
      const info = await lstat(path);
      if (info.isSymbolicLink() || !info.isFile()) {
        throwChatOsError("Atomic write target must be a regular file", [path]);
      }
      targetMode = info.mode & 0o777;
    } catch (error) {
      if (nodeErrCode(error) !== "ENOENT") throw error;
      targetMode = 0o600;
    }
  }
  const encoded = `${stringifyJsonWithNumbers(payload, options.numbers)}\n`;
  const temp = join(dir, `.${basename(path)}.${process.pid}.${randomUUID()}.tmp`);
  const handle = await open(temp, "wx", targetMode);
  try {
    try {
      await handle.writeFile(encoded, "utf8");
      await handle.sync();
    } finally {
      await handle.close();
    }
    await chmod(temp, targetMode);
    await rename(temp, path);
    if (process.platform !== "win32") {
      const dirHandle = await open(dir, "r");
      try {
        await dirHandle.sync();
      } finally {
        await dirHandle.close();
      }
    }
  } finally {
    await rm(temp, { force: true }).catch(() => {});
  }
}

export interface JsonlReadResult {
  rows: JsonObject[];
  numbers: SourceNumbers;
}

export async function readJsonlParsed(
  path: string,
  options: { raiseOnError?: boolean; strict?: boolean; paths: ChatStorePaths },
): Promise<JsonlReadResult> {
  try {
    await assertContainedNonSymlink(options.paths, path);
  } catch {
    if (options.raiseOnError) throwChatOsError("Chat journal is unreadable", [path]);
    return { rows: [], numbers: new WeakMap() };
  }
  const numbers: SourceNumbers = new WeakMap();
  let buf: Buffer;
  try {
    const handle = await openRegularNoFollow(path);
    try {
      buf = await handle.readFile();
    } finally {
      await handle.close();
    }
  } catch (error) {
    if (nodeErrCode(error) === "ENOENT") return { rows: [], numbers };
    if (options.raiseOnError) throwChatOsError("Chat journal is unreadable", [path]);
    return { rows: [], numbers };
  }
  return decodeChatJournalLines(buf, options.strict === true, numbers);
}

export function decodeChatJournalLines(
  buffer: Buffer,
  strict: boolean,
  numbers: SourceNumbers = new WeakMap(),
): JsonlReadResult {
  const rows: JsonObject[] = [];
  let start = 0;
  while (start <= buffer.length) {
    let end = buffer.indexOf(0x0a, start);
    if (end === -1) end = buffer.length;
    const slice = buffer.subarray(start, end);
    start = end + 1;
    let line: string;
    try {
      line = UTF8_STRICT.decode(slice);
    } catch {
      if (strict) throwChatValueError("invalid Chat journal record");
      continue;
    }
    if (!line.trim()) continue;
    let parsed: { value: unknown; numbers: SourceNumbers };
    try {
      parsed = parseJsonSource(line);
    } catch {
      if (strict) throwChatValueError("invalid Chat journal record");
      continue;
    }
    if (!isRecord(parsed.value)) {
      if (strict) throwChatValueError("invalid Chat journal record");
      continue;
    }
    copySourceNumbersForTree(parsed.value, parsed.numbers, numbers);
    rows.push(parsed.value);
  }
  return { rows, numbers };
}

export function copySourceNumbersForTree(
  node: unknown,
  src: SourceNumbers,
  dst: SourceNumbers,
): void {
  if (node === null || typeof node !== "object") return;
  const map = src.get(node);
  if (map) dst.set(node, map);
  if (Array.isArray(node)) {
    for (const item of node) copySourceNumbersForTree(item, src, dst);
  } else {
    for (const item of Object.values(node as JsonObject)) {
      copySourceNumbersForTree(item, src, dst);
    }
  }
}

function repairIncompleteJsonlTailSync(path: string): void {
  let info;
  try {
    info = lstatSync(path);
  } catch (error) {
    if (nodeErrCode(error) === "ENOENT") return;
    throw error;
  }
  if (info.isSymbolicLink() || !info.isFile() || info.nlink !== 1) {
    throwChatOsError("JSONL target must be an exclusive regular file");
  }
  const fd = openSync(
    path,
    constants.O_RDWR | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0),
  );
  try {
    const opened = fstatSync(fd);
    if (!opened.isFile() || opened.nlink !== 1) {
      throwChatOsError("JSONL target must be an exclusive regular file");
    }
    const end = opened.size;
    if (end === 0) return;
    const lastByte = Buffer.alloc(1);
    readSync(fd, lastByte, 0, 1, end - 1);
    if (lastByte[0] === 0x0a) return;
    let cursor = end;
    let truncateAt = 0;
    while (cursor > 0) {
      const start = Math.max(0, cursor - 8192);
      const chunk = Buffer.alloc(cursor - start);
      readSync(fd, chunk, 0, chunk.length, start);
      const nl = chunk.lastIndexOf(0x0a);
      if (nl >= 0) {
        truncateAt = start + nl + 1;
        break;
      }
      cursor = start;
    }
    const tail = Buffer.alloc(end - truncateAt);
    readSync(fd, tail, 0, tail.length, truncateAt);
    let validDict = false;
    try {
      const parsed: unknown = JSON.parse(UTF8_STRICT.decode(tail));
      validDict = isRecord(parsed);
    } catch {
      validDict = false;
    }
    if (validDict) {
      writeSync(fd, Buffer.from("\n", "utf8"), 0, 1, end);
    } else {
      ftruncateSync(fd, truncateAt);
    }
    fsyncSync(fd);
  } finally {
    closeSync(fd);
  }
}

export async function appendJsonlRows(
  path: string,
  rows: JsonObject[],
  numbers: SourceNumbers | undefined,
  paths: ChatStorePaths,
): Promise<void> {
  if (rows.length === 0) return;
  await assertContainedNonSymlink(paths, path);
  await mkdir(dirname(path), { recursive: true, mode: 0o700 });
  await assertNotSymlink(path);
  repairIncompleteJsonlTailSync(path);
  const encoded = rows
    .map((row) => `${stringifyJsonWithNumbers(row, numbers)}\n`)
    .join("");
  const nofollow = constants.O_NOFOLLOW ?? 0;
  let info = null;
  try {
    info = await lstat(path);
  } catch (error) {
    if (nodeErrCode(error) !== "ENOENT") throw error;
  }
  if (info !== null && (info.isSymbolicLink() || !info.isFile() || info.nlink !== 1)) {
    throwChatOsError("JSONL append target must be an exclusive regular file");
  }
  const flags =
    constants.O_WRONLY |
    constants.O_APPEND |
    constants.O_CREAT |
    nofollow;
  const handle = await open(path, flags, 0o600);
  try {
    const opened = await handle.stat();
    if (!opened.isFile() || opened.nlink !== 1) {
      throwChatOsError("JSONL append target must be an exclusive regular file");
    }
    await handle.writeFile(encoded, "utf8");
    await handle.sync();
  } finally {
    await handle.close();
  }
  await chmod(path, 0o600);
}

export async function replaceJsonlRows(
  path: string,
  rows: JsonObject[],
  numbers: SourceNumbers | undefined,
  paths: ChatStorePaths,
): Promise<void> {
  await assertContainedNonSymlink(paths, path);
  const dir = dirname(path);
  await mkdir(dir, { recursive: true, mode: 0o700 });
  await assertNotSymlink(path);
  const encoded = rows
    .map((row) => `${stringifyJsonWithNumbers(row, numbers)}\n`)
    .join("");
  const temp = join(dir, `.${basename(path)}.${randomUUID()}.tmp`);
  const handle = await open(temp, "wx", 0o600);
  try {
    try {
      await handle.writeFile(encoded, "utf8");
      await handle.sync();
    } finally {
      await handle.close();
    }
    await chmod(temp, 0o600);
    await rename(temp, path);
    if (process.platform !== "win32") {
      const dirHandle = await open(dir, "r");
      try {
        await dirHandle.sync();
      } finally {
        await dirHandle.close();
      }
    }
  } finally {
    await rm(temp, { force: true }).catch(() => {});
  }
}

export type FileRevision = [bigint, bigint, bigint];

export function formatFileRevision(rev: FileRevision | null): string {
  return rev ? `${rev[0]},${rev[1]},${rev[2]}` : "";
}

export function fileRevisionToJson(
  rev: FileRevision | null,
  numbers: SourceNumbers,
  owner: JsonObject,
  key: string,
): number[] {
  if (!rev) {
    owner[key] = [];
    return [];
  }
  const arr = [Number(rev[0]), Number(rev[1]), Number(rev[2])];
  const map = new Map<string, string>();
  map.set("0", rev[0].toString());
  map.set("1", rev[1].toString());
  map.set("2", rev[2].toString());
  numbers.set(arr, map);
  owner[key] = arr;
  return arr;
}

export function readEventRevisionSync(path: string): FileRevision | null {
  try {
    const info = statSync(path, { bigint: true });
    return [info.ino, info.size, info.mtimeNs];
  } catch {
    return null;
  }
}

export async function readEventRevision(path: string): Promise<FileRevision | null> {
  try {
    const info = await lstat(path, { bigint: true });
    if (info.isSymbolicLink() || !info.isFile()) return null;
    return [info.ino, info.size, info.mtimeNs];
  } catch {
    return null;
  }
}

export interface HeldLockHandoff {
  readonly target: string;
  readonly pid: number;
  readonly token: string;
}

export function parseHeldLocks(raw: unknown): HeldLockHandoff[] {
  if (raw === undefined || raw === null) return [];
  if (!Array.isArray(raw)) {
    throwChatValueError("held_locks must be an array");
  }
  return raw.map((entry) => {
    if (!isRecord(entry)) throwChatValueError("held_locks entry must be an object");
    const target = entry.target;
    const pid = entry.pid;
    const token = entry.token;
    if (
      typeof target !== "string" ||
      !target ||
      typeof pid !== "number" ||
      !Number.isSafeInteger(pid) ||
      pid <= 0 ||
      typeof token !== "string" ||
      !token.trim()
    ) {
      throwChatValueError("held_locks entry is invalid");
    }
    return { target: resolve(target), pid, token };
  });
}

// Share the activation fence across overlapping submissions. Only a fresh
// acquisition can accept waiters (at most 1% of the lock budget is spent).
// Once acquired, close on first exit so arrivals cannot starve an upgrade.
const pendingAdmissions = new Map<string, {
  grant: ReturnType<typeof acquireFileMutationLock>;
  writers: number;
  joinUntil: number;
}>();

export async function withQueueAdmission<T>(
  paths: ChatStorePaths,
  sessionId: string,
  operation: () => Promise<T>,
): Promise<T> {
  const target = paths.runtimeActivationPath;
  const session = sessionPath(paths, sessionId);
  let batch = pendingAdmissions.get(target);
  if (!batch || performance.now() > batch.joinUntil) {
    const grant = assertContainedNonSymlink(paths, target)
      .then(() => acquireFileMutationLock(target));
    batch = { grant, writers: 0, joinUntil: performance.now() + 50 };
    pendingAdmissions.set(target, batch);
  }
  batch.writers++;
  let lock;
  try {
    lock = await batch.grant;
    batch.joinUntil = Infinity;
    return await withChatLocks(paths, [session], operation);
  } finally {
    if (pendingAdmissions.get(target) === batch) pendingAdmissions.delete(target);
    if (--batch.writers === 0 && lock) {
      await releaseFileMutationLock(target, lock.token, null, true);
    }
  }
}

function lockRank(path: string): number {
  const base = basename(path);
  if (base === "runtime-activation") return 0;
  if (base === ".maintenance") return 1;
  if (base === "session.json") return 2;
  if (base.endsWith(".events.jsonl")) return 7;
  if (base === "messages.jsonl") return 6;
  if (base.endsWith(".delivery")) return 4;
  if (path.includes(`${join("ingress", "")}`)) return 5;
  if (path.includes(`${join("turns", "")}`)) return 3;
  return 8;
}

/**
 * Acquire `withFileMutationLock` across all targets in one deterministic global
 * order so cross-subsystem transactions never ABBA-deadlock.
 *
 * When a caller already holds a lock (e.g. Python `queue_steering_lock` calling
 * `write_queue_steering`), it supplies `{target, pid, token}`; this acquires a
 * `claimFileMutationLock` (matching `checkpoint_commit.ts`) and verifies live
 * ownership on a regular non-symlink lock file before skipping re-acquisition.
 */
export async function withChatLocks<T>(
  paths: ChatStorePaths,
  targets: readonly string[],
  operation: () => Promise<T>,
  options: { heldLocks?: readonly HeldLockHandoff[]; timeoutMs?: number } = {},
): Promise<T> {
  const unique = [...new Set(targets.map((p) => resolve(p)))];
  unique.sort((a, b) => {
    const ra = lockRank(a);
    const rb = lockRank(b);
    if (ra !== rb) return ra - rb;
    return a < b ? -1 : a > b ? 1 : 0;
  });
  for (const target of unique) {
    await assertContainedNonSymlink(paths, target);
  }

  const heldMap = new Map<string, HeldLockHandoff>();
  for (const h of options.heldLocks ?? []) {
    heldMap.set(resolve(h.target), h);
  }

  const claims: FileMutationLockClaim[] = [];
  const acquireAt = async (index: number): Promise<T> => {
    if (index >= unique.length) {
      return await operation();
    }
    const target = unique[index];
    const held = heldMap.get(target);
    if (held) {
      const lockFilePath = `${target}.ts-effect.lock`;
      let lockInfo;
      try {
        lockInfo = await lstat(lockFilePath);
      } catch {
        throwChatConflictError("held mutation lock does not match live owner");
      }
      if (lockInfo.isSymbolicLink() || !lockInfo.isFile()) {
        throwChatConflictError("held mutation lock must be a regular file");
      }
      const claim = await claimFileMutationLock(target, held.token);
      if (!claim) {
        throwChatConflictError("held mutation lock claim is unavailable");
      }
      claims.push(claim);
      const owner = await mutationLockOwner(target);
      if (!owner || owner.pid !== held.pid || owner.token !== held.token) {
        throwChatConflictError("held mutation lock does not match live owner");
      }
      return await acquireAt(index + 1);
    }
    return await withFileMutationLock(
      target,
      () => acquireAt(index + 1),
      options.timeoutMs,
    );
  };

  try {
    return await acquireAt(0);
  } finally {
    for (const claim of claims.splice(0).reverse()) {
      await releaseFileMutationLockClaim(claim).catch(() => {});
    }
  }
}

/**
 * Deep equality matching Python's `==` on JSON values (distinguishing booleans
 * from numbers, preserving key-order independence, handling null vs omitted).
 */
export function jsonDeepEqual(left: unknown, right: unknown): boolean {
  if (left === right) return true;
  if (left === null || right === null || left === undefined || right === undefined) {
    return (left ?? null) === (right ?? null);
  }
  if (typeof left !== typeof right) return false;
  if (typeof left !== "object") return false;
  if (Array.isArray(left) || Array.isArray(right)) {
    if (!Array.isArray(left) || !Array.isArray(right)) return false;
    if (left.length !== right.length) return false;
    for (let i = 0; i < left.length; i += 1) {
      if (!jsonDeepEqual(left[i], right[i])) return false;
    }
    return true;
  }
  const lr = left as JsonObject;
  const rr = right as JsonObject;
  const lkeys = Object.keys(lr).filter((k) => lr[k] !== undefined);
  const rkeys = Object.keys(rr).filter((k) => rr[k] !== undefined);
  if (lkeys.length !== rkeys.length) return false;
  for (const key of lkeys) {
    if (!Object.hasOwn(rr, key)) return false;
    if (!jsonDeepEqual(lr[key], rr[key])) return false;
  }
  return true;
}

const JSON_NUMBER_PATTERN = /^(-?)(0|[1-9]\d*)(?:\.(\d+))?(?:[eE]([+-]?\d+))?$/;

function canonicalizeJsonNumber(
  raw: string,
): { neg: boolean; digits: string; exp: bigint } | null {
  const match = JSON_NUMBER_PATTERN.exec(raw.trim());
  if (!match) return null;
  const neg = match[1] === "-";
  const intPart = match[2];
  const fracPart = match[3] ?? "";
  const expPart = match[4] ? BigInt(match[4]) : 0n;
  const combined = `${intPart}${fracPart}`;
  const trimmedLeading = combined.replace(/^0+/, "");
  if (!trimmedLeading) {
    return { neg: false, digits: "0", exp: 0n };
  }
  const trimmedTrailing = trimmedLeading.replace(/0+$/, "");
  const trailingZeros = BigInt(trimmedLeading.length - trimmedTrailing.length);
  const exp = expPart - BigInt(fracPart.length) + trailingZeros;
  return { neg, digits: trimmedTrailing, exp };
}

function jsonNumbersEqual(leftRaw: string, rightRaw: string): boolean {
  const left = canonicalizeJsonNumber(leftRaw);
  const right = canonicalizeJsonNumber(rightRaw);
  if (left === null || right === null) return leftRaw === rightRaw;
  return left.neg === right.neg && left.digits === right.digits && left.exp === right.exp;
}

/**
 * Token-aware deep equality matching Python's `==` on JSON values:
 * - Booleans never equal numbers (strict JSON type check).
 * - Equivalent numeric values compare equal (`1 == 1.0`, `-0.0 == 0`, `1e2 == 100`).
 * - Arbitrary-precision integers preserve exact spelling from `SourceNumbers` WeakMaps.
 */
export function jsonDeepEqualWithNumbers(
  left: unknown,
  leftNumbers: SourceNumbers | undefined,
  right: unknown,
  rightNumbers: SourceNumbers | undefined,
): boolean {
  const eq = (
    a: unknown,
    b: unknown,
    aParent: object | null,
    bParent: object | null,
    key: string | null,
  ): boolean => {
    if (typeof a === "number" && typeof b === "number") {
      const aTok = aParent && key !== null ? leftNumbers?.get(aParent)?.get(key) : undefined;
      const bTok = bParent && key !== null ? rightNumbers?.get(bParent)?.get(key) : undefined;
      if (aTok !== undefined || bTok !== undefined) {
        return jsonNumbersEqual(aTok ?? String(a), bTok ?? String(b));
      }
      return a === b;
    }
    if (a === b) return true;
    if (a === null || b === null || a === undefined || b === undefined) {
      return (a ?? null) === (b ?? null);
    }
    if (typeof a !== typeof b || typeof a !== "object") return false;
    if (Array.isArray(a) || Array.isArray(b)) {
      if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
      for (let i = 0; i < a.length; i += 1) {
        if (!eq(a[i], b[i], a, b, String(i))) return false;
      }
      return true;
    }
    const lr = a as JsonObject;
    const rr = b as JsonObject;
    const lkeys = Object.keys(lr).filter((k) => lr[k] !== undefined);
    const rkeys = Object.keys(rr).filter((k) => rr[k] !== undefined);
    if (lkeys.length !== rkeys.length) return false;
    for (const k of lkeys) {
      if (!Object.hasOwn(rr, k)) return false;
      if (!eq(lr[k], rr[k], lr, rr, k)) return false;
    }
    return true;
  };
  return eq(left, right, null, null, null);
}

export function requireMatchingReplay(
  existing: JsonObject,
  identity: string,
  request: JsonObject,
  existingNumbers?: SourceNumbers,
  requestNumbers?: SourceNumbers,
): void {
  for (const [field, value] of Object.entries(request)) {
    const existingValue = Object.hasOwn(existing, field) ? existing[field] : null;
    const isMatch =
      typeof existingValue === "number" && typeof value === "number"
        ? jsonNumbersEqual(
            existingNumbers?.get(existing)?.get(field) ?? String(existingValue),
            requestNumbers?.get(request)?.get(field) ?? String(value),
          )
        : jsonDeepEqualWithNumbers(existingValue, existingNumbers, value, requestNumbers);
    if (!isMatch) {
      throwChatValueError(`${identity} already belongs to a different request`);
    }
  }
}

export function requireMatchingMessageReplay(
  existing: JsonObject,
  candidate: JsonObject,
  existingNumbers?: SourceNumbers,
  candidateNumbers?: SourceNumbers,
): void {
  for (const field of MESSAGE_PAYLOAD_FIELDS) {
    let existingValue = Object.hasOwn(existing, field) ? existing[field] : null;
    let candidateValue = Object.hasOwn(candidate, field) ? candidate[field] : null;
    if (field === "attachments" || field === "uploads") {
      existingValue = existingValue === null || existingValue === undefined ? [] : existingValue;
      candidateValue = candidateValue === null || candidateValue === undefined ? [] : candidateValue;
    } else if (field === "git_changes") {
      existingValue =
        existingValue === null ||
        existingValue === undefined ||
        (isRecord(existingValue) && Object.keys(existingValue).length === 0)
          ? null
          : existingValue;
      candidateValue =
        candidateValue === null ||
        candidateValue === undefined ||
        (isRecord(candidateValue) && Object.keys(candidateValue).length === 0)
          ? null
          : candidateValue;
    }
    if (!jsonDeepEqualWithNumbers(existingValue, existingNumbers, candidateValue, candidateNumbers)) {
      throwChatMessageConflictError(asString(candidate.message_id), field);
    }
  }
}

export function resolveAttachedCompletionReplay(
  messages: readonly JsonObject[],
  turnId: string,
  completionId: string,
  responseMessage: string,
): string | null {
  const turnRows = messages.filter(
    (row) => row.role === "agent" && row.turn_id === turnId,
  );
  if (turnRows.length > 1) {
    throwChatValueError("attached completion transcript identity is ambiguous");
  }
  const currentId = `attached.${turnId}.completed`;
  if (turnRows.length === 0) {
    if (messages.some((row) => row.message_id === currentId)) {
      throwChatValueError("attached completion transcript identity conflicts");
    }
    return currentId;
  }
  const row = turnRows[0];
  if (
    row.origin !== "attached_host" ||
    (row.message_id !== currentId && row.message_id !== `attached.${completionId}`)
  ) {
    throwChatValueError("attached completion transcript identity conflicts");
  }
  if (row.text !== responseMessage) {
    throwChatValueError("attached completion transcript conflicts with response");
  }
  return null;
}

export function validateRecoverableAttachments(value: unknown): JsonObject[] | null {
  if (value === null || value === undefined) return null;
  if (
    Array.isArray(value) &&
    value.every((item) => isRecord(item) && Object.keys(item).length > 0)
  ) {
    return value;
  }
  throwChatAttachmentRecoveryError();
}

export function validateTurnEnvelope(body: JsonObject): void {
  const envelope: JsonObject = { ...body };
  const attachments = body.attachments;
  if (Array.isArray(attachments)) {
    envelope.attachments = attachments.map((raw) => {
      if (!isRecord(raw)) return raw;
      const copy: JsonObject = {};
      for (const [k, v] of Object.entries(raw)) {
        if (k === "data_url" && typeof v === "string" && v.startsWith("data:image/")) {
          continue;
        }
        copy[k] = v;
      }
      return copy;
    });
  }
  const encodedBytes = Buffer.byteLength(JSON.stringify(envelope), "utf8");
  if (encodedBytes > CHAT_JSON_MAX_BYTES) {
    throwChatValueError("message and attachment metadata exceed the 64KB limit");
  }
}

export async function listDirSafe(dirPath: string): Promise<string[]> {
  try {
    return await readdir(dirPath);
  } catch {
    return [];
  }
}

export async function listDirEntriesSafe(dirPath: string) {
  try {
    return await readdir(dirPath, { withFileTypes: true });
  } catch {
    return [];
  }
}

export async function appendEventsUnderLock(
  targetEventPath: string,
  events: readonly { kind: string; payload: JsonObject }[],
  numbers: SourceNumbers | undefined,
  paths: ChatStorePaths,
): Promise<JsonObject[]> {
  if (events.length === 0) return [];
  const { rows } = await readJsonlParsed(targetEventPath, {
    raiseOnError: false,
    paths,
  });
  let sequence = rows.length > 0 ? Number(rows[rows.length - 1].sequence ?? 0) : 0;
  if (!Number.isSafeInteger(sequence) || sequence < 0) sequence = 0;
  const createdAt = utcNowIso();
  const toAppend: JsonObject[] = [];
  for (const item of events) {
    sequence += 1;
    const eventRow: JsonObject = {
      schema_version: CHAT_EVENT_SCHEMA_VERSION,
      kind: String(item.kind),
      created_at: createdAt,
      payload: item.payload,
      event_id: String(sequence),
      sequence,
      _append_id: randomUUID().replaceAll("-", ""),
    };
    toAppend.push(eventRow);
  }
  await appendJsonlRows(targetEventPath, toAppend, numbers, paths);
  return toAppend;
}

export function compareUnicodeCodePoints(a: string, b: string): number {
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    const ca = a.codePointAt(i)!;
    const cb = b.codePointAt(j)!;
    if (ca !== cb) return ca < cb ? -1 : 1;
    i += ca > 0xffff ? 2 : 1;
    j += cb > 0xffff ? 2 : 1;
  }
  return a.length - b.length;
}

export function formatPythonJsonFloat(n: number): string {
  if (!Number.isFinite(n)) throwChatValueError("non-finite JSON number");
  if (Object.is(n, -0)) return "-0.0";
  if (n === 0) return "0.0";
  const sign = n < 0 ? "-" : "";
  const [mantissa, expPart] = Math.abs(n).toExponential().split("e");
  const e = Number(expPart);
  const digits = mantissa.replace(".", "");
  if (e < -4 || e >= 16) {
    const expSign = e < 0 ? "-" : "+";
    return `${sign}${mantissa}e${expSign}${String(Math.abs(e)).padStart(2, "0")}`;
  }
  if (e >= digits.length - 1) {
    return `${sign}${digits}${"0".repeat(e - (digits.length - 1))}.0`;
  }
  if (e >= 0) {
    return `${sign}${digits.slice(0, e + 1)}.${digits.slice(e + 1)}`;
  }
  return `${sign}0.${"0".repeat(-e - 1)}${digits}`;
}

export function canonicalJsonWithNumbers(value: unknown, numbers?: SourceNumbers): string {
  if (value === null || value === undefined) return "null";
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") {
    if (!Number.isFinite(value)) throwChatValueError("non-finite JSON number");
    if (Object.is(value, -0) || !Number.isInteger(value)) {
      return formatPythonJsonFloat(value);
    }
    return JSON.stringify(value);
  }
  if (typeof value === "string") return JSON.stringify(value);
  if (Array.isArray(value)) {
    const map = numbers?.get(value);
    const parts = value.map((item, idx) => {
      const tok = map?.get(String(idx));
      return tok !== undefined ? tok : canonicalJsonWithNumbers(item, numbers);
    });
    return `[${parts.join(",")}]`;
  }
  if (typeof value === "object") {
    const rec = value as JsonObject;
    const map = numbers?.get(rec);
    const keys = Object.keys(rec)
      .filter((k) => rec[k] !== undefined)
      .sort(compareUnicodeCodePoints);
    const parts = keys.map((k) => {
      const tok = map?.get(k);
      return `${JSON.stringify(k)}:${tok !== undefined ? tok : canonicalJsonWithNumbers(rec[k], numbers)}`;
    });
    return `{${parts.join(",")}}`;
  }
  throwChatValueError("unsupported JSON value");
}

export function sha256Digest(raw: string): string {
  return `sha256:${createHash("sha256").update(raw, "utf8").digest("hex")}`;
}

export async function appendMessageUnderLock(
  paths: ChatStorePaths,
  sessionId: string,
  input: {
    role: string;
    text: string;
    turnId?: string | null;
    attachments?: JsonObject[] | null;
    uploads?: JsonObject[] | null;
    origin?: string | null;
    messageId?: string | null;
    goalDraft?: JsonObject | null;
    gitChanges?: JsonObject | null;
    returnDispatchProvider?: string | null;
    queueInputRevision?: number | null;
    errorCode?: string | null;
    createdAt?: string | null;
  },
  numbers?: SourceNumbers,
): Promise<{ row: JsonObject; numbers: SourceNumbers; replayed: boolean }> {
  const mPath = messagesPath(paths, sessionId);
  const payload: JsonObject = {
    schema_version: CHAT_MESSAGE_SCHEMA_VERSION,
    message_id: opaqueId(input.messageId || randomUUID().replaceAll("-", ""), "message_id"),
    turn_id: input.turnId ? opaqueId(input.turnId, "turn_id") : null,
    role: input.role,
    text: String(input.text),
    ...(input.origin ? { origin: opaqueId(input.origin, "origin") } : {}),
    ...(input.attachments && input.attachments.length > 0 ? { attachments: input.attachments } : {}),
    ...(input.uploads && input.uploads.length > 0 ? { uploads: input.uploads } : {}),
    ...(input.goalDraft && input.role === "agent" ? { goal_draft: input.goalDraft } : {}),
    ...(input.gitChanges && Object.keys(input.gitChanges).length > 0 && input.role === "agent"
      ? { git_changes: input.gitChanges }
      : {}),
    ...(typeof input.queueInputRevision === "number" &&
    Number.isSafeInteger(input.queueInputRevision) &&
    input.queueInputRevision > 0
      ? { queue_input_revision: input.queueInputRevision }
      : {}),
    ...(input.returnDispatchProvider && input.origin === "manager_followup" && input.role === "agent"
      ? { return_dispatch_provider: opaqueId(input.returnDispatchProvider, "return_dispatch_provider") }
      : {}),
    ...(input.errorCode && input.role === "error"
      ? { error_code: opaqueId(input.errorCode, "error_code") }
      : {}),
    created_at: input.createdAt || utcNowIso(),
  };
  if (input.messageId) {
    const parsed = await readJsonlParsed(mPath, { strict: false, raiseOnError: false, paths });
    for (const existing of parsed.rows) {
      if (existing.message_id === payload.message_id) {
        requireMatchingMessageReplay(existing, payload, parsed.numbers, numbers);
        return { row: existing, numbers: parsed.numbers, replayed: true };
      }
    }
  }
  await appendJsonlRows(mPath, [payload], numbers, paths);
  return { row: payload, numbers: numbers ?? new WeakMap(), replayed: false };
}

export function loadSessionFromPath(path: string, paths: ChatStorePaths): Promise<JsonObject | null> {
  return readChatJson(path, paths).then((payload) =>
    payload.schema_version === CHAT_SESSION_SCHEMA_VERSION ? payload : null,
  );
}

export async function loadTurnFromPath(
  path: string,
  paths: ChatStorePaths,
): Promise<{ value: JsonObject; numbers: SourceNumbers } | null> {
  const parsed = await readChatJsonParsed(path, paths);
  return parsed.value.schema_version === CHAT_TURN_SCHEMA_VERSION ? parsed : null;
}

export function loadSessionParsed(
  path: string,
  paths: ChatStorePaths,
): Promise<{ value: JsonObject; numbers: SourceNumbers } | null> {
  return readChatJsonParsed(path, paths).then((parsed) =>
    parsed.value.schema_version === CHAT_SESSION_SCHEMA_VERSION ? parsed : null,
  );
}

export function isValidTurnRecord(
  payload: unknown,
  options: {
    sessionId?: string;
    turnId?: string;
    validStatuses: ReadonlySet<string>;
  },
): payload is JsonObject {
  if (!isRecord(payload) || payload.schema_version !== CHAT_TURN_SCHEMA_VERSION) {
    return false;
  }
  if (options.sessionId !== undefined && payload.session_id !== options.sessionId) {
    return false;
  }
  if (options.turnId !== undefined && payload.turn_id !== options.turnId) {
    return false;
  }
  return typeof payload.status === "string" && options.validStatuses.has(payload.status);
}

const validStatuses = new Set([...TERMINAL_TURN_STATES, ...NONTERMINAL_TURN_STATES]);

export async function readStrictTurnState(
  path: string,
  sessionId: string,
  turnId: string,
  paths: ChatStorePaths,
): Promise<{ value: JsonObject; numbers: SourceNumbers }> {
  const parsed = await readChatJsonStrictParsed(path, "Queued Turn state is unreadable", paths);
  if (!parsed || !isValidTurnRecord(parsed.value, { sessionId, turnId, validStatuses })) {
    throwChatOsError("Queued Turn state is invalid", [path]);
  }
  return parsed;
}

// As in FileChatDiscovery, only unchanged, fully validated terminal rows can
// be ruled out by identity. Never retain a body or serve a replay from a hint.
const terminalTurns = new Map<string, { revision: string; client: string; sessionId: string }>();

async function turnRevision(path: string): Promise<string | undefined> {
  try {
    const s = await lstat(path, { bigint: true });
    if (s.isFile() && s.ino && s.ctimeNs) {
      return [s.dev, s.ino, s.birthtimeNs, s.size, s.mtimeNs, s.ctimeNs, s.mode].join(":");
    }
  } catch {
    // The ordinary reader owns removal, permission and strict error handling.
  }
  return undefined;
}

// Keep discovery, strict queue verification and locked acceptance in the same
// directory order. Only a session without a turns directory starts empty.
export async function* scanChatTurns(
  paths: ChatStorePaths,
  sessionId: string,
  mode: "discovery" | "strict" | "acceptance",
  clientId?: string,
) {
  const dir = join(sessionDir(paths, sessionId), "turns");
  await assertContainedNonSymlink(paths, dir);
  const unavailable = () => throwChatAcceptanceReadError(
    "Existing Chat Turn state could not be verified; retry the same client_turn_id.",
  );
  let names: string[];
  try {
    names = await readdir(dir);
  } catch (error) {
    if (nodeErrCode(error) === "ENOENT") return;
    if (mode === "acceptance") unavailable();
    throwChatOsError("Chat Turn directory is unreadable", [dir]);
  }

  // Drain a bounded group before releasing the caller's lock. A later error
  // must not invalidate an earlier conclusive replay.
  const files = names.filter(name => name.endsWith(".json") && !name.endsWith(".events.json"));
  const width = 4;
  for (let i = 0; i < files.length; i += width) {
    const group = await Promise.allSettled(files.slice(i, i + width).map(async name => {
      const path = join(dir, name);
      const turnId = name.slice(0, -".json".length);
      const before = await turnRevision(path);
      const hint = terminalTurns.get(path);
      if (hint?.sessionId === sessionId && before === hint.revision && hint.client !== clientId &&
          (mode !== "acceptance" || clientId !== undefined)) return null;

      const parsed = mode !== "discovery"
        ? await readStrictTurnState(path, sessionId, turnId, paths)
        : await readChatJsonParsed(path, paths, error => {
          if (error instanceof Error && "syscall" in error && nodeErrCode(error) !== "ENOENT") {
            throwChatOsError("Chat Turn file is unreadable", [path]);
          }
        });
      const row = parsed.value;
      if (before && isValidTurnRecord(row, { sessionId, turnId, validStatuses: TERMINAL_TURN_STATES }) &&
          !Object.hasOwn(row, "_acceptance") && typeof row.client_turn_id === "string" &&
          row.client_turn_id.length <= 256 && before === await turnRevision(path)) {
        if (terminalTurns.size >= 8192) terminalTurns.delete(terminalTurns.keys().next().value!);
        terminalTurns.set(path, { revision: before, client: row.client_turn_id, sessionId });
      }
      return parsed;
    }));
    for (const result of group) {
      if (result.status === "rejected") {
        if (mode === "acceptance") unavailable();
        throw result.reason;
      }
      if (result.value) yield result.value;
    }
  }
}
