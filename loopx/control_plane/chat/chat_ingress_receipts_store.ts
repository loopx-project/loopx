import { join } from "node:path";

import type { JsonObject } from "../effect_program.ts";
import { requireNonEmptyString, type SourceNumbers } from "../runtime_decode.ts";
import {
  CHAT_INGRESS_SCHEMA_VERSION,
  applySourceNumberTokens,
  assertContainedNonSymlink,
  atomicWriteChatJson,
  chatStorePaths,
  collectOutputNumberTokens,
  compareChronology,
  copySourceNumbersForTree,
  deliveryPath,
  ingressPath,
  isRecord,
  listDirSafe,
  loadSessionFromPath,
  opaqueId,
  readChatJsonParsed,
  readChatJsonStrictParsed,
  requireMatchingReplay,
  sessionDir,
  sessionPath,
  throwChatKeyError,
  throwChatOsError,
  throwChatValueError,
  utcNowIso,
  withChatLocks,
  type ChatStorePaths,
} from "./chat_store_io.ts";

const ALLOWED_INGRESS_UPDATE_FIELDS = new Set([
  "status",
  "active_turn_id",
  "error_code",
  "native_steering",
]);

const DEFAULT_MONITOR_LOCK_TIMEOUT_MS = 1_000;

async function strictIngressReceiptUnlocked(
  paths: ChatStorePaths,
  sessionId: string,
  rawIngressId: string,
): Promise<{ value: JsonObject; numbers: WeakMap<object, Map<string, string>> } | null> {
  const normalizedId = opaqueId(rawIngressId, "client_ingress_id");
  const target = ingressPath(paths, sessionId, normalizedId);
  try {
    await assertContainedNonSymlink(paths, target);
  } catch {
    throwChatOsError("Ingress receipt is unreadable", [target]);
  }
  const parsed = await readChatJsonStrictParsed(target, "Ingress receipt is unreadable", paths);
  if (parsed === null) return null;
  const row = parsed.value;
  if (
    row.schema_version !== CHAT_INGRESS_SCHEMA_VERSION ||
    row.session_id !== sessionId ||
    row.client_ingress_id !== normalizedId
  ) {
    throwChatOsError("Ingress receipt is unreadable");
  }
  return parsed;
}

export async function strictIngressReceipt(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const ingressId = requireNonEmptyString(params.client_ingress_id, "client_ingress_id");
  try {
    const parsed = await strictIngressReceiptUnlocked(paths, sessionId, ingressId);
    if (!parsed) return { receipt: null };
    const out: JsonObject = { receipt: parsed.value };
    return {
      ...out,
      source_number_tokens: collectOutputNumberTokens(out, parsed.numbers),
    };
  } catch (error) {
    if (error instanceof Error && "code" in error) throw error;
    throwChatOsError("Ingress receipt is unreadable");
  }
}

export async function createIngressReceipt(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const rawIngressId = requireNonEmptyString(params.client_ingress_id, "client_ingress_id");
  const normalizedIngressId = opaqueId(rawIngressId, "client_ingress_id");
  const normalizedMode = opaqueId(params.mode, "mode");
  const message = String(params.message ?? "");
  const expectedTurnId =
    params.expected_turn_id === null || params.expected_turn_id === undefined
      ? null
      : String(params.expected_turn_id);
  const imageFingerprints = Array.isArray(params.image_fingerprints)
    ? (params.image_fingerprints as JsonObject[])
    : null;
  const inputNumbers = applySourceNumberTokens(
    { image_fingerprints: imageFingerprints },
    params.source_number_tokens,
  );

  const session = await loadSessionFromPath(sessionPath(paths, sessionId), paths);
  if (session === null) {
    throwChatKeyError("chat session was not found");
  }
  const target = ingressPath(paths, sessionId, normalizedIngressId);
  try {
    await assertContainedNonSymlink(paths, target);
  } catch {
    throwChatOsError("Ingress receipt is unreadable", [target]);
  }
  return await withChatLocks(paths, [target], async () => {
    const existingParsed = await strictIngressReceiptUnlocked(
      paths,
      sessionId,
      normalizedIngressId,
    );
    if (existingParsed !== null) {
      const existing = existingParsed.value;
      const request: JsonObject = {
        mode: normalizedMode,
        message,
      };
      if (expectedTurnId !== null || Object.hasOwn(existing, "expected_turn_id")) {
        request.expected_turn_id = expectedTurnId;
      }
      if (
        (imageFingerprints && imageFingerprints.length > 0) ||
        Object.hasOwn(existing, "image_fingerprints")
      ) {
        request.image_fingerprints = imageFingerprints;
      }
      requireMatchingReplay(
        existing,
        "client_ingress_id",
        request,
        existingParsed.numbers,
        inputNumbers,
      );
      const out: JsonObject = { receipt: existing, created: false };
      return {
        ...out,
        source_number_tokens: collectOutputNumberTokens(out, existingParsed.numbers),
      };
    }
    const now = utcNowIso();
    const payload: JsonObject = {
      schema_version: CHAT_INGRESS_SCHEMA_VERSION,
      client_ingress_id: normalizedIngressId,
      session_id: sessionId,
      mode: normalizedMode,
      status: "pending",
      message,
      active_turn_id: null,
      ...(imageFingerprints && imageFingerprints.length > 0
        ? { image_fingerprints: imageFingerprints }
        : {}),
      ...(expectedTurnId !== null
        ? { expected_turn_id: opaqueId(expectedTurnId, "expected_turn_id") }
        : {}),
      error_code: null,
      created_at: now,
      updated_at: now,
    };
    await atomicWriteChatJson(target, payload, { paths });
    return { receipt: payload, created: true };
  });
}

export async function updateIngressReceipt(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const ingressId = requireNonEmptyString(params.client_ingress_id, "client_ingress_id");
  const changes = isRecord(params.changes) ? { ...params.changes } : {};
  const changeNumbers = applySourceNumberTokens(changes, params.source_number_tokens);
  const unknown = Object.keys(changes).filter((k) => !ALLOWED_INGRESS_UPDATE_FIELDS.has(k));
  const target = ingressPath(paths, sessionId, ingressId);
  await assertContainedNonSymlink(paths, target);
  return await withChatLocks(paths, [target], async () => {
    const parsed = await readChatJsonParsed(target, paths);
    const payload = parsed.value;
    if (payload.schema_version !== CHAT_INGRESS_SCHEMA_VERSION) {
      throwChatKeyError("chat ingress receipt was not found");
    }
    if (unknown.length > 0) {
      const sorted = [...unknown].sort().map((k) => `'${k}'`).join(", ");
      throwChatValueError(`unsupported chat ingress fields: [${sorted}]`);
    }
    Object.assign(payload, changes);
    copySourceNumbersForTree(changes, changeNumbers, parsed.numbers);
    payload.updated_at = utcNowIso();
    await atomicWriteChatJson(target, payload, {
      preserveMode: true,
      numbers: parsed.numbers,
      paths,
    });
    const out: JsonObject = { receipt: payload };
    return {
      ...out,
      source_number_tokens: collectOutputNumberTokens(out, parsed.numbers),
    };
  });
}

export async function loopxIngress(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const dir = join(sessionDir(paths, sessionId), "ingress");
  await assertContainedNonSymlink(paths, dir);
  const names = await listDirSafe(dir);
  const rows: JsonObject[] = [];
  const numbers: SourceNumbers = new WeakMap();
  for (const name of names) {
    if (!name.endsWith(".json")) continue;
    const parsed = await readChatJsonParsed(join(dir, name), paths);
    const row = parsed.value;
    if (row.mode === "loopx_queue" || row.mode === "loopx_inbox") {
      copySourceNumbersForTree(row, parsed.numbers, numbers);
      rows.push(row);
    }
  }
  rows.sort((a, b) => {
    const cmp = compareChronology(a.created_at, b.created_at);
    if (cmp !== 0) return cmp;
    const ia = String(a.client_ingress_id ?? "");
    const ib = String(b.client_ingress_id ?? "");
    return ia < ib ? -1 : ia > ib ? 1 : 0;
  });
  return {
    rows,
    source_number_tokens: collectOutputNumberTokens({ rows }, numbers),
  };
}

export async function hasDeliveredLiveSteer(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = typeof params.session_id === "string" ? params.session_id : "";
  const turnId = typeof params.turn_id === "string" ? params.turn_id : "";
  if (!sessionId || !turnId) return { delivered: false };
  const dir = join(sessionDir(paths, sessionId), "ingress");
  try {
    await assertContainedNonSymlink(paths, dir);
  } catch {
    return { delivered: false };
  }
  const names = await listDirSafe(dir);
  if (names.length === 0) return { delivered: false };
  const timeoutBudgetMs =
    typeof params.timeout_ms === "number" && Number.isFinite(params.timeout_ms)
      ? Math.max(0, params.timeout_ms)
      : DEFAULT_MONITOR_LOCK_TIMEOUT_MS;
  const deadline = Date.now() + timeoutBudgetMs;

  for (const name of names) {
    if (!name.endsWith(".json")) continue;
    const fullPath = join(dir, name);
    let row: JsonObject;
    try {
      row = (await readChatJsonParsed(fullPath, paths)).value;
      const native = row.native_steering;
      const ingressId = row.client_ingress_id;
      if (
        row.mode === "live_steering" &&
        row.status === "pending" &&
        isRecord(native) &&
        native.local_turn_id === turnId &&
        typeof ingressId === "string" &&
        row.session_id === sessionId &&
        ingressPath(paths, sessionId, ingressId) === fullPath
      ) {
        const remaining = Math.max(0, deadline - Date.now());
        row = await withChatLocks(
          paths,
          [deliveryPath(paths, sessionId, ingressId)],
          async () => {
            const fresh = await strictIngressReceiptUnlocked(paths, sessionId, ingressId);
            return fresh ? fresh.value : {};
          },
          { timeoutMs: remaining },
        );
      }
    } catch {
      continue;
    }
    if (row.mode !== "live_steering" || row.status !== "delivered") continue;
    if (row.active_turn_id !== turnId) continue;
    const nativeSteering = row.native_steering;
    if (isRecord(nativeSteering)) {
      const landed = nativeSteering.landed;
      const deliveryMode = nativeSteering.delivery_mode;
      if (
        (landed !== null && landed !== undefined && landed !== "steered") ||
        (deliveryMode !== null && deliveryMode !== undefined && deliveryMode !== "mid_turn_steer")
      ) {
        continue;
      }
    }
    return { delivered: true };
  }
  return { delivered: false };
}
