import { createHash, type Hash } from "node:crypto";
import { lstat, open, readFile, realpath } from "node:fs/promises";
import { basename, dirname, extname, isAbsolute, join, relative, resolve, sep } from "node:path";

import { settlementIdentity, WORK_LANE_OBLIGATION_ID_PATTERN, type JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  appendJsonLine,
  atomicWriteJson,
  atomicWriteText,
  syncDirectoryForDurableWrite,
  withFileMutationLock,
} from "../effect_runtime_io.ts";
import { parseExactGoalRef } from "../goals/goal_instance_identity.ts";
import {
  jsonObject,
  optionalNonEmptyString as optionalString,
  requireInteger as requiredInteger,
  requireJsonObject as requiredObject,
  requireNonEmptyString as requiredString,
  requireStringLiteral,
} from "../runtime_decode.ts";
import { parseTodoTimestampMicros } from "../runtime_timestamp.ts";

export type QuotaAccountingArtifactKind = "spend" | "void";

interface QuotaAccountingArtifactContract {
  receiptSchema: "quota_spend_commit_receipt_v0" | "quota_void_commit_receipt_v0";
  transactionDirectory: "quota-spend" | "quota-void";
  artifactSlug: "quota-slot-spent" | "quota-slot-voided";
  classification: "quota_slot_spent" | "quota_slot_voided";
  metadataField: "quota_spend_commit" | "quota_void_commit";
  label: "quota spend" | "quota void";
}

const QUOTA_ACCOUNTING_ARTIFACT_CONTRACTS = {
  spend: {
    receiptSchema: "quota_spend_commit_receipt_v0",
    transactionDirectory: "quota-spend",
    artifactSlug: "quota-slot-spent",
    classification: "quota_slot_spent",
    metadataField: "quota_spend_commit",
    label: "quota spend",
  },
  void: {
    receiptSchema: "quota_void_commit_receipt_v0",
    transactionDirectory: "quota-void",
    artifactSlug: "quota-slot-voided",
    classification: "quota_slot_voided",
    metadataField: "quota_void_commit",
    label: "quota void",
  },
} as const satisfies Record<QuotaAccountingArtifactKind, QuotaAccountingArtifactContract>;

export interface QuotaAccountingArtifactReceipt extends JsonObject {
  schema_version:
    | "quota_spend_commit_receipt_v0"
    | "quota_void_commit_receipt_v0";
  effect_id: string;
  request_digest: string;
  status: "prepared" | "committed";
  json_path: string;
  markdown_path: string;
  index_path: string;
  expected_index_digest: string | null;
  expected_index_bytes: number;
  record: JsonObject;
  index_record: JsonObject;
  markdown: string;
  payload: JsonObject;
  goal_ref?: JsonObject;
}

export type QuotaAccountingEffectResolution =
  | { kind: "absent" }
  | { kind: "matched"; record: JsonObject }
  | {
    kind: "conflict";
    reason: string;
    reasonCode: "effect_id_conflict" | "goal_instance_conflict";
  };

export interface QuotaAccountingArtifactPrepareContext {
  jsonPath: string;
  markdownPath: string;
  indexPath: string;
  indexDigest: string | null;
  indexRecords: readonly JsonObject[];
}

export type QuotaAccountingArtifactPreparation =
  | {
    kind: "prepared";
    record: JsonObject;
    indexRecord: JsonObject;
    markdown: string;
    payload: JsonObject;
  }
  | {
    kind: "not_found";
    reason: string;
    payload: JsonObject;
  };

export interface QuotaAccountingArtifactCommitRequest {
  kind: QuotaAccountingArtifactKind;
  runsDir: string;
  publicationTime: (records: readonly JsonObject[]) => string;
  effectId: string;
  requestDigest: string;
  expectedIndexDigest: string | null;
  goalRef?: JsonObject;
  indexLockHeld?: boolean;
  matchesRetainedRequest?: (record: JsonObject, digest: string, sourceRoot: string | null) => boolean;
  digestAtRuntimeRoot?: (runtimeRoot: string) => string;
  expiredPreparation?: (record: JsonObject) => boolean;
  prepare: (
    context: QuotaAccountingArtifactPrepareContext,
    generatedAt: string,
  ) =>
    | QuotaAccountingArtifactPreparation
    | Promise<QuotaAccountingArtifactPreparation>;
}

export type QuotaAccountingArtifactCommitOutcome =
  | {
    status: "written" | "replayed" | "repaired";
    receipt: QuotaAccountingArtifactReceipt;
    indexDigest: string | null;
  }
  | {
    status: "conflict";
    reason: string;
    reasonCode:
      | "effect_id_conflict"
      | "goal_instance_conflict"
      | "index_digest_conflict";
    indexDigest: string | null;
  }
  | {
    status: "not_found";
    reason: string;
    payload: JsonObject;
    indexDigest: string | null;
  };

function contractFor(
  kind: QuotaAccountingArtifactKind,
): QuotaAccountingArtifactContract {
  return QUOTA_ACCOUNTING_ARTIFACT_CONTRACTS[kind];
}

function stableValue(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(stableValue);
  const object = jsonObject(value);
  if (!object) return value;
  return Object.fromEntries(
    Object.entries(object)
      .sort(([left], [right]) => left.localeCompare(right))
      .map(([key, child]) => [key, stableValue(child)]),
  );
}

function canonicalJson(value: unknown): string {
  return JSON.stringify(stableValue(value));
}

function sha256(value: string): string {
  return `sha256:${createHash("sha256").update(value, "utf8").digest("hex")}`;
}

function sha256Bytes(value: Uint8Array): string {
  return `sha256:${createHash("sha256").update(value).digest("hex")}`;
}

function exactGoalRef(value: unknown, label: string): JsonObject | null {
  if (value === undefined) return null;
  const parsed = parseExactGoalRef(value);
  if (parsed.kind === "invalid") {
    throw new EffectRuntimeRequestError(
      `${label} must be an exact GoalRef`,
      "malformed_transaction_receipt",
    );
  }
  return {
    goal_id: parsed.value.goalId.value,
    goal_instance_id: parsed.value.goalInstanceId.value,
  };
}

function sameGoalRef(left: JsonObject | null, right: JsonObject | null): boolean {
  return left?.goal_id === right?.goal_id
    && left?.goal_instance_id === right?.goal_instance_id;
}

function ownerConflict(
  existing: JsonObject | null,
  requested: JsonObject | null,
  label: string,
): string | null {
  if (existing === null && requested === null) return null;
  if (sameGoalRef(existing, requested)) return null;
  if (existing === null) {
    return `${label} belongs to a legacy Goal alias and cannot authorize an exact Goal instance`;
  }
  if (requested === null) {
    return `${label} belongs to an exact Goal instance and cannot be consumed without GoalRef admission`;
  }
  return `${label} belongs to a different Goal instance`;
}

function runStem(generatedAt: string): string {
  const stem = generatedAt.replace(/[^0-9A-Za-z-]+/g, "-").replace(/^-+|-+$/g, "");
  if (!stem) {
    throw new EffectRuntimeRequestError(
      "generated_at cannot form a run artifact name",
    );
  }
  return stem;
}

function isNodeErrorCode(error: unknown, code: string): boolean {
  return error instanceof Error && "code" in error && error.code === code;
}

function isExclusiveRegularFile(stats: { isFile(): boolean; nlink: number }): boolean {
  // lstat().isFile() is true for a hard link, and realpath stays on the
  // in-directory name. nlink === 1 is the exclusive runs-directory entry.
  return stats.isFile() && stats.nlink === 1;
}

async function pathExists(path: string): Promise<boolean> {
  try {
    await lstat(path); // A dangling link still occupies a reserved path.
    return true;
  } catch (error) {
    if (isNodeErrorCode(error, "ENOENT")) return false;
    throw error;
  }
}

export async function nextQuotaAccountingArtifactPaths(
  kind: QuotaAccountingArtifactKind,
  runsDir: string,
  generatedAt: string,
  effectId: string,
): Promise<{ jsonPath: string; markdownPath: string }> {
  const contract = contractFor(kind);
  const effectDigest = sha256(effectId).slice(
    "sha256:".length,
    "sha256:".length + 24,
  );
  const base = `${runStem(generatedAt)}-${contract.artifactSlug}-${effectDigest}`;
  for (let index = 1; ; index += 1) {
    const stem = index === 1 ? base : `${base}-${index}`;
    const jsonPath = join(runsDir, `${stem}.json`);
    const markdownPath = join(runsDir, `${stem}.md`);
    if (!await pathExists(jsonPath) && !await pathExists(markdownPath)) {
      return { jsonPath, markdownPath };
    }
  }
}

function transactionPath(
  contract: QuotaAccountingArtifactContract,
  runsDir: string,
  effectId: string,
): string {
  const digest = sha256(effectId).slice("sha256:".length, "sha256:".length + 24);
  return join(runsDir, ".transactions", contract.transactionDirectory, `${digest}.json`);
}

async function readOptionalText(path: string): Promise<string | null> {
  try {
    return await readFile(path, "utf8");
  } catch (error) {
    if (isNodeErrorCode(error, "ENOENT")) return null;
    throw error;
  }
}

async function readOptionalBytes(path: string): Promise<Buffer | null> {
  try {
    return await readFile(path);
  } catch (error) {
    if (isNodeErrorCode(error, "ENOENT")) return null;
    throw error;
  }
}

const INDEX_STREAM_CHUNK_BYTES = 256 * 1024;

export async function quotaAccountingIndexDigest(
  indexPath: string,
): Promise<string | null> {
  let handle;
  try {
    handle = await open(indexPath, "r");
  } catch (error) {
    if (isNodeErrorCode(error, "ENOENT")) return null;
    throw error;
  }
  const hasher = createHash("sha256");
  const buffer = Buffer.allocUnsafe(INDEX_STREAM_CHUNK_BYTES);
  try {
    while (true) {
      const { bytesRead } = await handle.read(buffer, 0, buffer.length, null);
      if (bytesRead === 0) break;
      hasher.update(buffer.subarray(0, bytesRead));
    }
  } finally {
    await handle.close();
  }
  return `sha256:${hasher.digest("hex")}`;
}

export function parseQuotaAccountingIndex(content: string | null): JsonObject[] {
  if (content === null) return [];
  const records: JsonObject[] = [];
  for (const [index, line] of content.split(/\r?\n/).entries()) {
    if (!line.trim()) continue;
    let value: unknown;
    try {
      value = JSON.parse(line);
    } catch {
      throw new EffectRuntimeRequestError(
        `quota run index line ${index + 1} is malformed`,
        "malformed_run_index",
      );
    }
    records.push(requiredObject(value, `quota run index line ${index + 1}`));
  }
  return records;
}

// Feed physical rows scoped to one Goal and spend effect. The ledger
// charges each row, so matching bytes cannot establish a unique debit.
// Unbound historical lookups without a transaction keep last-row semantics.
export class SpendClaims {
  private count = 0;
  private bound = false;
  private unlocated = false;

  add(row: JsonObject, goalRef: JsonObject | null, unmatchedEffect?: string): void {
    // The legacy ledger counts non-object GoalRefs against the alias.
    // This can only veto a duplicate. Owner validation still decides replay.
    const ref = jsonObject(row.goal_ref);
    if (goalRef === null ? ref !== null : !sameGoalRef(ref, goalRef)) return;
    if (unmatchedEffect !== undefined) {
      this.unlocated ||= claimsUnlocatedSpend(row, unmatchedEffect);
      return;
    }
    this.count++;
    this.bound ||= row.quota_spend_commit !== undefined;
  }

  blocks(result: QuotaAccountingEffectResolution): boolean {
    if (result.kind === "conflict") return false; // Keep the original owner or identity error.
    if (result.kind === "absent") return this.unlocated;
    return this.ambiguous || (this.unlocated && result.record.quota_spend_commit !== undefined);
  }

  get ambiguous(): boolean {
    return this.bound && this.count > 1;
  }
}

interface QuotaIndexScanOptions {
  kind?: QuotaAccountingArtifactKind;
  effectId?: string;
  goalRef?: JsonObject | null;
  retainRecords: boolean;
  prefixCheckBytes?: number;
  deferParseError?: boolean;
}

interface QuotaIndexScanResult {
  exists: boolean;
  byteLength: number;
  endsWithNewline: boolean;
  indexDigest: string | null;
  prefixDigestAtCheckBytes: string | null;
  prefixEndsWithNewline: boolean;
  hasher: Hash | null;
  records: JsonObject[];
  resolveEffect(): QuotaAccountingEffectResolution;
  parseError: unknown;
}

async function scanQuotaAccountingIndex(
  indexPath: string,
  options: QuotaIndexScanOptions,
): Promise<QuotaIndexScanResult> {
  let handle;
  try {
    handle = await open(indexPath, "r");
  } catch (error) {
    if (isNodeErrorCode(error, "ENOENT")) {
      return {
        exists: false,
        byteLength: 0,
        endsWithNewline: false,
        indexDigest: null,
        prefixDigestAtCheckBytes: null,
        prefixEndsWithNewline: false,
        hasher: null,
        records: [],
        resolveEffect: () => ({ kind: "absent" }),
        parseError: null,
      };
    }
    throw error;
  }
  const contract = options.kind ? contractFor(options.kind) : null;
  const checkBytes = options.prefixCheckBytes;
  const hasher = createHash("sha256");
  const chunkBuf = Buffer.allocUnsafe(INDEX_STREAM_CHUNK_BYTES);
  const records: JsonObject[] = [];
  let resolution: QuotaAccountingEffectResolution = { kind: "absent" };
  const claims = new SpendClaims();
  let byteLength = 0;
  let lastByte = -1;
  let lineNumber = 0;
  let prefixEndsWithNewline = false;
  let prefixDigestAtCheckBytes: string | null =
    checkBytes === 0 ? `sha256:${hasher.copy().digest("hex")}` : null;
  let pending: Buffer[] = [];
  let parseError: unknown = null;

  const processLine = (lineBuf: Buffer): void => {
    if (parseError !== null) return;
    lineNumber += 1;
    const trimmedBuf =
      lineBuf.length > 0 && lineBuf[lineBuf.length - 1] === 0x0d
        ? lineBuf.subarray(0, lineBuf.length - 1)
        : lineBuf;
    if (trimmedBuf.length === 0) return;
    const lineText = trimmedBuf.toString("utf8");
    if (!lineText.trim()) return;
    let value: unknown;
    try {
      value = JSON.parse(lineText);
    } catch {
      const error = new EffectRuntimeRequestError(
        `quota run index line ${lineNumber} is malformed`,
        "malformed_run_index",
      );
      if (options.deferParseError) {
        parseError = error;
        return;
      }
      throw error;
    }
    let record: JsonObject;
    try {
      record = requiredObject(value, `quota run index line ${lineNumber}`);
    } catch (error) {
      if (options.deferParseError) {
        parseError = error;
        return;
      }
      throw error;
    }
    if (options.retainRecords) records.push(record);
    if (
      contract !== null &&
      options.effectId !== undefined &&
      record.classification === contract.classification
    ) {
      const candidate = matchEffectIdentity(contract, record, options.effectId);
      if (candidate.kind !== "absent") resolution = candidate;
      if (options.kind === "spend") {
        claims.add(record, options.goalRef ?? null, candidate.kind === "absent" ? options.effectId : undefined);
      }
    }
  };

  try {
    while (true) {
      const { bytesRead } = await handle.read(chunkBuf, 0, chunkBuf.length, null);
      if (bytesRead === 0) break;
      const slice = chunkBuf.subarray(0, bytesRead);
      const chunkStart = byteLength;
      byteLength += bytesRead;
      lastByte = slice[bytesRead - 1] ?? lastByte;
      if (
        checkBytes !== undefined &&
        checkBytes > 0 &&
        chunkStart < checkBytes &&
        byteLength >= checkBytes
      ) {
        const split = checkBytes - chunkStart;
        hasher.update(slice.subarray(0, split));
        prefixEndsWithNewline = slice[split - 1] === 0x0a;
        prefixDigestAtCheckBytes = `sha256:${hasher.copy().digest("hex")}`;
        if (split < bytesRead) hasher.update(slice.subarray(split));
      } else {
        hasher.update(slice);
      }
      if (parseError !== null) {
        pending = [];
        continue;
      }
      let cursor = 0;
      while (cursor < bytesRead) {
        const nl = slice.indexOf(0x0a, cursor);
        if (nl === -1) {
          pending.push(Buffer.from(slice.subarray(cursor)));
          break;
        }
        const segment = slice.subarray(cursor, nl);
        if (pending.length === 0) {
          processLine(segment);
        } else {
          if (segment.length > 0) pending.push(Buffer.from(segment));
          processLine(Buffer.concat(pending));
          pending = [];
        }
        if (parseError !== null) {
          pending = [];
          break;
        }
        cursor = nl + 1;
      }
    }
    if (parseError === null && pending.length > 0) {
      processLine(pending.length === 1 ? pending[0]! : Buffer.concat(pending));
      pending = [];
    }
  } finally {
    await handle.close();
  }
  return {
    exists: true,
    byteLength,
    endsWithNewline: lastByte === 0x0a,
    indexDigest: `sha256:${hasher.copy().digest("hex")}`,
    prefixDigestAtCheckBytes,
    prefixEndsWithNewline,
    hasher,
    records,
    // Preserve CAS and latest owner error precedence.
    resolveEffect: () => {
      if (contract === null) return { kind: "absent" };
      const result = checkEffectOwner(contract, resolution, options.goalRef ?? null);
      return claims.blocks(result)
        ? {kind: "conflict", reasonCode: "effect_id_conflict", reason: "index does not establish a unique quota debit"}
        : result;
    },
    parseError,
  };
}

export async function readQuotaAccountingIndex(indexPath: string): Promise<{
  records: JsonObject[];
  indexDigest: string | null;
}> {
  const scan = await scanQuotaAccountingIndex(indexPath, { retainRecords: true });
  return {
    records: scan.records,
    indexDigest: scan.indexDigest,
  };
}

function pyValue(value: unknown): string {
  if (value === true) return "True";
  if (value === false) return "False";
  if (value === null || value === undefined) return "None";
  return String(value);
}

function markdownScalar(value: unknown): string {
  return pyValue(value).replace(/\r/g, " ").replace(/\n/g, " ").replace(/\|/g, "\\|").trim();
}

export function renderQuotaSlotMarkdown(
  payload: JsonObject,
  defaultClassification: "quota_slot_spent" | "quota_slot_voided",
): string {
  const before = jsonObject(payload.before) ?? {};
  const after = jsonObject(payload.after) ?? {};
  const beforeQuota = jsonObject(before.quota) ?? before;
  const afterQuota = jsonObject(after.quota) ?? after;
  const lines = [
    "# LoopX Quota Slot Preview",
    "",
    `- ok: \`${pyValue(payload.ok)}\``,
    `- dry_run: \`${pyValue(payload.dry_run)}\``,
    `- goal_id: \`${pyValue(payload.goal_id)}\``,
    `- classification: \`${pyValue(payload.classification ?? defaultClassification)}\``,
    `- agent_id: \`${pyValue(payload.agent_id ?? "")}\``,
    `- slots: \`${pyValue(payload.slots)}\``,
    `- appended: \`${pyValue(payload.appended)}\``,
    `- registry_mutated: \`${pyValue(payload.registry_mutated)}\``,
    `- would_throttle: \`${pyValue(payload.would_throttle)}\``,
  ];
  if (payload.json_path) lines.push(`- json_path: \`${pyValue(payload.json_path)}\``);
  if (payload.index_path) lines.push(`- index_path: \`${pyValue(payload.index_path)}\``);
  if (payload.reason) lines.push(`- reason: ${pyValue(payload.reason)}`);
  if (Object.keys(before).length) {
    lines.push(
      `- before: state=${pyValue(before.state)} should_run=${pyValue(before.should_run)} ` +
        `slots=${pyValue(beforeQuota.spent_slots)}/${pyValue(beforeQuota.allowed_slots)}`,
    );
  }
  if (Object.keys(after).length) {
    lines.push(
      `- after: state=${pyValue(after.state)} should_run=${pyValue(after.should_run)} ` +
        `slots=${pyValue(afterQuota.spent_slots)}/${pyValue(afterQuota.allowed_slots)}`,
    );
    const summary = jsonObject(after.plan_summary);
    if (summary) {
      lines.push(
        `- after_plan_next_automatic_turn: ${pyValue(summary.next_automatic_turn ?? "none")}`,
      );
    }
  }
  const accountingProjection = jsonObject(payload.accounting_projection);
  if (accountingProjection) {
    lines.push(
      "- accounting_projection: " +
        `settlement_event=${pyValue(accountingProjection.settlement_event_semantics)} ` +
        `spent_slots=${pyValue(accountingProjection.spent_slots_semantics)} ` +
        `before_after=${pyValue(accountingProjection.before_after_semantics)} ` +
        `window_hours=${pyValue(accountingProjection.window_hours)}`,
    );
  }
  if (payload.rolling_window_note) {
    lines.push(`- rolling_window_note: ${pyValue(payload.rolling_window_note)}`);
  }
  const operatorAction = jsonObject(payload.operator_action);
  if (operatorAction) {
    if (payload.error_code) lines.push(`- error_code: \`${pyValue(payload.error_code)}\``);
    if (payload.incident_channel) {
      lines.push(`- incident_channel: \`${pyValue(payload.incident_channel)}\``);
    }
    lines.push(
      "- operator_action: " +
        `action=${markdownScalar(operatorAction.action ?? "")} ` +
        `holder_pid=${markdownScalar(operatorAction.holder_pid ?? "") || "unknown"} ` +
        `retry_mode=${markdownScalar(operatorAction.retry_mode ?? "")}`,
    );
    if (Array.isArray(operatorAction.steps)) {
      for (const step of operatorAction.steps) lines.push(`  - ${markdownScalar(step)}`);
    }
  }
  return `${lines.join("\n")}\n`;
}

function repairedTruncatedTail(
  content: Buffer,
  expectedRecord: JsonObject,
  expectedIndexDigest: string | null,
  expectedIndexBytes: number,
): string | null {
  if (content.length <= expectedIndexBytes) return null;
  const validPrefix = content.subarray(0, expectedIndexBytes);
  const truncatedTail = content.subarray(expectedIndexBytes);
  const separator = validPrefix.length && validPrefix.at(-1) !== 0x0a ? "\n" : "";
  const expectedLine = Buffer.from(`${separator}${JSON.stringify(expectedRecord)}\n`, "utf8");
  if (
    truncatedTail.length >= expectedLine.length ||
    !expectedLine.subarray(0, truncatedTail.length).equals(truncatedTail)
  ) {
    return null;
  }
  if (
    expectedIndexDigest === null
      ? validPrefix.length !== 0
      : sha256Bytes(validPrefix) !== expectedIndexDigest
  ) {
    return null;
  }
  const validPrefixText = validPrefix.toString("utf8");
  parseQuotaAccountingIndex(validPrefixText);
  return `${validPrefixText}${expectedLine.toString("utf8")}`;
}

function effectIdentityValue(
  value: unknown,
): { value: string | null; malformed: boolean } {
  if (value === null || value === undefined || value === "") {
    return { value: null, malformed: false };
  }
  if (typeof value !== "string" || !value.trim()) {
    return { value: null, malformed: true };
  }
  return { value: value.trim(), malformed: false };
}

// A historical row can still charge the ledger via its JSON artifact. Its
// Turn binding can rule out an absent debit, but cannot authenticate replay.
function claimsUnlocatedSpend(record: JsonObject, effectId: string): boolean {
  if (!effectId.endsWith("#quota_spend") || effectIdentityValue(record.effect_ref).value ||
      effectIdentityValue(jsonObject(record.quota_spend_commit)?.effect_id).value) return false;
  const nested = effectIdentityValue(jsonObject(record.settlement_identity)?.effect_id).value;
  if (nested && `${nested}#quota_spend` === effectId) return true;
  const goal = effectIdentityValue(record.goal_id).value;
  const agent = effectIdentityValue(record.agent_id).value;
  const turn = effectIdentityValue(record.turn_instance_id).value;
  const todo = effectIdentityValue(record.todo_id).value;
  const replan = effectIdentityValue(record.replan_obligation_id).value;
  const lane = effectIdentityValue(record.work_lane_obligation_id).value;
  if (!goal || !agent || !turn || [todo, replan, lane].filter(Boolean).length !== 1) return false;
  // Invalid lane IDs must not make unrelated historical rows throw during the scan.
  if (record.work_lane_obligation_id && (!lane || !WORK_LANE_OBLIGATION_ID_PATTERN.test(lane))) return false;
  const identity = settlementIdentity({
    goal_id: goal, agent_id: agent.toLowerCase().replace(/\s+/g, "-"), turn_instance_id: turn,
    todo_id: todo?.toLowerCase(), replan_obligation_id: replan, work_lane_obligation_id: lane,
  });
  return `${identity.effect_id}#quota_spend` === effectId;
}

function matchEffectIdentity(
  contract: QuotaAccountingArtifactContract,
  record: JsonObject,
  expectedEffectId: string,
): QuotaAccountingEffectResolution {
  const rawMetadata = record[contract.metadataField];
  const recordEffect = effectIdentityValue(record.effect_ref);
  const recordReferencesExpected = recordEffect.value === expectedEffectId;
  const metadataPresent = rawMetadata !== undefined;
  const metadata = metadataPresent ? jsonObject(rawMetadata) : null;
  if (metadataPresent && metadata === null) {
    if (!recordReferencesExpected) return { kind: "absent" };
    return {
      kind: "conflict",
      reason: `${contract.label} index row has malformed effect metadata`,
      reasonCode: "effect_id_conflict",
    };
  }
  const metadataEffect = effectIdentityValue(metadata?.effect_id);
  const referencesExpected = metadataEffect.value === expectedEffectId ||
    recordReferencesExpected;
  if (!referencesExpected) return { kind: "absent" };
  if (
    metadataEffect.malformed ||
    recordEffect.malformed ||
    (metadataPresent && metadataEffect.value === null)
  ) {
    return {
      kind: "conflict",
      reason: `${contract.label} index row has malformed effect identity`,
      reasonCode: "effect_id_conflict",
    };
  }
  if (
    metadataEffect.value !== null &&
    recordEffect.value !== null &&
    metadataEffect.value !== recordEffect.value
  ) {
    return {
      kind: "conflict",
      reason: `${contract.label} index row has conflicting effect identities`,
      reasonCode: "effect_id_conflict",
    };
  }
  return { kind: "matched", record };
}

function checkEffectOwner(
  contract: QuotaAccountingArtifactContract,
  resolution: QuotaAccountingEffectResolution,
  expectedGoalRef: JsonObject | null,
): QuotaAccountingEffectResolution {
  if (resolution.kind !== "matched") return resolution;
  const goalConflict = ownerConflict(
    exactGoalRef(resolution.record.goal_ref, `${contract.label} index row goal_ref`),
    expectedGoalRef,
    `${contract.label} effect identity`,
  );
  if (goalConflict) {
    return {
      kind: "conflict",
      reason: goalConflict,
      reasonCode: "goal_instance_conflict",
    };
  }
  return resolution;
}

function spendIdentityMismatch(index: JsonObject, retained: JsonObject): boolean {
  // The spend writers retain these bindings even before commit metadata was
  // introduced. Missing historical fields are unknown; explicit conflicts are
  // never authenticated by a matching timestamp or billing terms.
  return ["agent_id", "effect_ref", "turn_instance_id", "todo_id",
    "replan_obligation_id", "work_lane_obligation_id", "settlement_identity", "goal_ref"].some(field => {
    const expected = index[field], actual = retained[field];
    return expected !== undefined && expected !== null && expected !== "" &&
      actual !== undefined && actual !== null && actual !== "" &&
      canonicalJson(expected) !== canonicalJson(actual);
  });
}

function copiedGoalRunFileName(
  storedPath: string,
  goalId: string,
  extension: string,
): string | null {
  if (!isAbsolute(storedPath)) return null;
  const normalized = resolve(storedPath);
  const fileName = basename(normalized);
  const runsParent = dirname(normalized);
  const goalDir = dirname(runsParent);
  const goalsDir = dirname(goalDir);
  if (
    !fileName || fileName === "." || fileName === ".." || extname(fileName) !== extension ||
    basename(runsParent) !== "runs" || basename(goalDir) !== goalId || basename(goalsDir) !== "goals"
  ) {
    return null;
  }
  return fileName;
}

function runtimeRootForCopiedRun(storedPath: string, goalId: string): string | null {
  const extension = extname(resolve(storedPath));
  if (copiedGoalRunFileName(storedPath, goalId, extension) === null) return null;
  const root = dirname(dirname(dirname(dirname(resolve(storedPath)))));
  return isAbsolute(root) ? root : null;
}

function pathAlreadyInRunsDir(runsDir: string, storedPath: string, extension: string): boolean {
  const resolvedRunsDir = resolve(runsDir);
  const resolvedPath = resolve(storedPath);
  if (extension === ".jsonl") return resolvedPath === resolve(resolvedRunsDir, "index.jsonl");
  return dirname(resolvedPath) === resolvedRunsDir && extname(resolvedPath) === extension;
}

async function relocatedRunArtifactPath(
  runsDir: string,
  goalId: string,
  storedPath: string,
  extension: string,
): Promise<string | null> {
  const fileName = copiedGoalRunFileName(storedPath, goalId, extension);
  if (fileName === null || pathAlreadyInRunsDir(runsDir, storedPath, extension)) return null;
  let runsDirReal: string;
  try {
    runsDirReal = await realpath(runsDir);
  } catch (error) {
    if (isNodeErrorCode(error, "ENOENT")) return null;
    throw error;
  }
  const candidate = join(runsDirReal, fileName);
  try {
    if (!isExclusiveRegularFile(await lstat(candidate))) return null;
    const targetPath = await realpath(candidate);
    if (relative(runsDirReal, targetPath) !== fileName) return null;
  } catch (error) {
    if (isNodeErrorCode(error, "ENOENT")) return null;
    throw error;
  }
  const selected = join(resolve(runsDir), fileName);
  if (extension === ".jsonl" && selected !== resolve(runsDir, "index.jsonl")) return null;
  return selected;
}

const relocatedRuntimeRoots = new WeakMap<object, string>();
const storedIndexRecords = new WeakMap<object, JsonObject>();
const receiptsBeforeRelocation = new WeakMap<object, object>();

export function relocatedReceiptRuntimeRoot(receipt: object): string | null {
  return relocatedRuntimeRoots.get(receipt) ?? null;
}

export function indexRecordBeforeRelocation(receipt: object, current: JsonObject): JsonObject {
  return storedIndexRecords.get(receipt) ?? current;
}

export function receiptBeforeRelocation<T extends object>(receipt: T): T {
  return (receiptsBeforeRelocation.get(receipt) as T | undefined) ?? receipt;
}

export async function withRelocatedRunArtifactPaths(
  runsDir: string,
  record: JsonObject,
): Promise<JsonObject> {
  const goalId = basename(dirname(resolve(runsDir)));
  const next: JsonObject = { ...record };
  let changed = false;
  for (const [key, extension] of [
    ["json_path", ".json"],
    ["markdown_path", ".md"],
    ["index_path", ".jsonl"],
  ] as const) {
    const value = next[key];
    if (typeof value !== "string") continue;
    const relocated = await relocatedRunArtifactPath(runsDir, goalId, value, extension);
    if (relocated !== null && relocated !== value) {
      next[key] = relocated;
      changed = true;
    }
  }
  return changed ? next : record;
}

interface RelocatableTransactionReceipt {
  json_path?: string;
  markdown_path?: string;
  index_path: string;
  index_record?: JsonObject;
  payload?: JsonObject;
}

export async function relocateTransactionReceipt<T extends RelocatableTransactionReceipt>(
  runsDir: string,
  receipt: T,
): Promise<T> {
  const goalId = basename(dirname(resolve(runsDir)));
  const roots = new Set<string>();
  const updates: Record<string, string> = {};
  for (const [key, extension] of [
    ["json_path", ".json"],
    ["markdown_path", ".md"],
    ["index_path", ".jsonl"],
  ] as const) {
    const value = receipt[key];
    if (typeof value !== "string") continue;
    const relocated = await relocatedRunArtifactPath(runsDir, goalId, value, extension);
    if (relocated === null) continue;
    updates[key] = relocated;
    const root = runtimeRootForCopiedRun(value, goalId);
    if (root !== null) roots.add(root);
  }
  const indexRecord = receipt.index_record === undefined
    ? undefined
    : await withRelocatedRunArtifactPaths(runsDir, receipt.index_record);
  const payload = receipt.payload === undefined
    ? undefined
    : await withRelocatedRunArtifactPaths(runsDir, receipt.payload);
  const indexChanged = indexRecord !== undefined && indexRecord !== receipt.index_record;
  const payloadChanged = payload !== undefined && payload !== receipt.payload;
  if (Object.keys(updates).length === 0 && !indexChanged && !payloadChanged) return receipt;
  const located = {
    ...receipt,
    ...updates,
    ...(indexChanged ? { index_record: indexRecord } : {}),
    ...(payloadChanged ? { payload } : {}),
  } as T;
  if (roots.size === 1) {
    const root = [...roots][0];
    if (root !== undefined) relocatedRuntimeRoots.set(located, root);
  }
  if (indexChanged && receipt.index_record !== undefined) {
    storedIndexRecords.set(located, receipt.index_record);
  }
  receiptsBeforeRelocation.set(located, receipt);
  return located;
}

function generatedAtConflict(indexGeneratedAt: unknown, artifactGeneratedAt: unknown): boolean {
  if (
    typeof indexGeneratedAt !== "string" || indexGeneratedAt === "" ||
    typeof artifactGeneratedAt !== "string" || artifactGeneratedAt === ""
  ) {
    return false;
  }
  if (indexGeneratedAt === artifactGeneratedAt) return false;
  // parse_timestamp and void matching both ignore surrounding whitespace.
  const indexInstant = parseTodoTimestampMicros(indexGeneratedAt.trim());
  const artifactInstant = parseTodoTimestampMicros(artifactGeneratedAt.trim());
  if (indexInstant === null || artifactInstant === null) return true;
  return indexInstant !== artifactInstant;
}

async function readQuotaAccountingEventFromRun(
  kind: QuotaAccountingArtifactKind,
  runsDir: string,
  run: JsonObject,
  goalId: string,
): Promise<JsonObject | null> {
  const contract = contractFor(kind);
  const indexCommit = run[contract.metadataField];
  const inline = jsonObject(run.quota_event);
  if (inline && indexCommit === undefined) {
    if (spendIdentityMismatch(run, inline)) {
      throw new EffectRuntimeRequestError(
        `${contract.label} JSON artifact identity does not match its index row`,
      );
    }
    return inline;
  }
  if (typeof run.json_path !== "string" || !run.json_path.trim()) return null;
  const runsDirReal = await realpath(runsDir);
  const rawPath = run.json_path.trim();
  const copiedName = copiedGoalRunFileName(rawPath, goalId, ".json");
  const relocatedCandidate = copiedName === null ? null : join(runsDirReal, copiedName);
  const initialRelative = relative(runsDirReal, resolve(rawPath));
  const staysInsideInitial = Boolean(
    initialRelative && initialRelative !== ".." &&
    !initialRelative.startsWith(`..${sep}`) && !isAbsolute(initialRelative)
  );
  const candidatePath = staysInsideInitial || relocatedCandidate === null
    ? resolve(rawPath)
    : relocatedCandidate;
  let candidateStat;
  try {
    candidateStat = await lstat(candidatePath);
  } catch (error) {
    if (isNodeErrorCode(error, "ENOENT")) return null;
    throw error;
  }
  let targetPath: string;
  try {
    targetPath = await realpath(candidatePath);
  } catch (error) {
    if (isNodeErrorCode(error, "ENOENT")) return null;
    throw error;
  }
  const relativePath = relative(runsDirReal, targetPath);
  if (
    !relativePath ||
    relativePath === ".." ||
    relativePath.startsWith(`..${sep}`) ||
    isAbsolute(relativePath)
  ) {
    throw new EffectRuntimeRequestError(
      `${contract.label} json_path must stay inside the goal runs directory`,
    );
  }
  if (!isExclusiveRegularFile(candidateStat)) return null;
  let content: string;
  try {
    content = await readFile(targetPath, "utf8");
  } catch (error) {
    if (error instanceof Error && "code" in error && error.code === "ENOENT") return null;
    throw error;
  }
  let value: unknown;
  try {
    value = JSON.parse(content);
  } catch {
    throw new EffectRuntimeRequestError(`${contract.label} JSON artifact is malformed`);
  }
  const record = requiredObject(value, `${contract.label} JSON artifact`);
  const artifactCommit = jsonObject(record[contract.metadataField]);
  // The writer repeats its commit identity in the index and artifact. An
  // in-directory file can still describe a different debit for the same Goal.
  const commitMismatch = indexCommit !== undefined && (
    jsonObject(indexCommit) === null || artifactCommit === null ||
    canonicalJson(indexCommit) !== canonicalJson(artifactCommit)
  );
  // A historical row without a commit reference can still have an explicit
  // Run timestamp. Preserve omitted historical fields, but reject conflicts.
  // Compare both spend and void timestamps at the ledger’s microsecond precision.
  const timestampMismatch = generatedAtConflict(run.generated_at, record.generated_at);
  const event = jsonObject(record.quota_event);
  if (
    record.classification !== contract.classification ||
    (record.goal_id !== undefined && record.goal_id !== goalId) ||
    commitMismatch || timestampMismatch || spendIdentityMismatch(run, record) ||
    (event !== null && spendIdentityMismatch(run, event))
  ) {
    throw new EffectRuntimeRequestError(
      `${contract.label} JSON artifact identity does not match its index row`,
    );
  }
  return event;
}

export const readQuotaSpendEventFromRun = readQuotaAccountingEventFromRun.bind(null, "spend");
export const readQuotaVoidEventFromRun = readQuotaAccountingEventFromRun.bind(null, "void");

// A damaged native row cannot opt into index-only legacy replay by losing
// its metadata. Any entry at the original transaction path rules that out.
function hasDebitTransaction(runsDir: string, effectId: string): Promise<boolean> {
  return pathExists(transactionPath(contractFor("spend"), runsDir, effectId));
}

export async function lookupQuotaAccountingReplay(
  kind: QuotaAccountingArtifactKind,
  indexPath: string,
  effectId: string,
  readOnly: boolean,
  goalRef: JsonObject | null = null,
  indexLockHeld = false,
): Promise<{
  resolution: QuotaAccountingEffectResolution;
  indexDigest: string | null;
}> {
  const lookup = async () => {
    const scan = await scanQuotaAccountingIndex(indexPath, {
      kind,
      effectId,
      goalRef,
      retainRecords: false,
    });
    const resolution = scan.resolveEffect();
    if (kind === "spend" && resolution.kind === "matched" && resolution.record.quota_spend_commit === undefined &&
        await hasDebitTransaction(dirname(indexPath), effectId)) {
      const conflict: QuotaAccountingEffectResolution = {
        kind: "conflict", reasonCode: "effect_id_conflict",
        reason: "a native debit lost its transaction metadata",
      };
      return {resolution: conflict, indexDigest: scan.indexDigest};
    }
    return {resolution, indexDigest: scan.indexDigest};
  };
  return readOnly || indexLockHeld
    ? await lookup()
    : await withFileMutationLock(indexPath, lookup);
}

function receiptObject(
  contract: QuotaAccountingArtifactContract,
  value: unknown,
): QuotaAccountingArtifactReceipt {
  const receipt = requiredObject(value, `${contract.label} transaction receipt`);
  if (receipt.schema_version !== contract.receiptSchema) {
    const capitalizedLabel = `${contract.label[0]?.toUpperCase()}${contract.label.slice(1)}`;
    throw new EffectRuntimeRequestError(
      `${capitalizedLabel} transaction receipt schema mismatch`,
    );
  }
  const status = requireStringLiteral(
    receipt.status,
    ["prepared", "committed"] as const,
    "receipt.status",
  );
  const expectedIndexBytes = requiredInteger(
    receipt.expected_index_bytes,
    "receipt.expected_index_bytes",
  );
  const goalRef = exactGoalRef(
    receipt.goal_ref,
    "transaction receipt goal_ref",
  );
  if (expectedIndexBytes < 0) {
    throw new EffectRuntimeRequestError(
      "receipt.expected_index_bytes cannot be negative",
    );
  }
  return {
    schema_version: contract.receiptSchema,
    effect_id: requiredString(receipt.effect_id, "receipt.effect_id"),
    request_digest: requiredString(receipt.request_digest, "receipt.request_digest"),
    status,
    json_path: requiredString(receipt.json_path, "receipt.json_path"),
    markdown_path: requiredString(receipt.markdown_path, "receipt.markdown_path"),
    index_path: requiredString(receipt.index_path, "receipt.index_path"),
    expected_index_digest: optionalString(
      receipt.expected_index_digest,
      "receipt.expected_index_digest",
    ),
    expected_index_bytes: expectedIndexBytes,
    record: requiredObject(receipt.record, "receipt.record"),
    index_record: requiredObject(receipt.index_record, "receipt.index_record"),
    markdown: requiredString(receipt.markdown, "receipt.markdown"),
    payload: requiredObject(receipt.payload, "receipt.payload"),
    ...(goalRef === null ? {} : { goal_ref: goalRef }),
  };
}

function validateReceiptPaths(
  contract: QuotaAccountingArtifactContract,
  runsDir: string,
  receipt: QuotaAccountingArtifactReceipt,
): void {
  const resolvedRunsDir = resolve(runsDir);
  const resolvedIndexPath = resolve(receipt.index_path);
  if (resolvedIndexPath !== resolve(runsDir, "index.jsonl")) {
    throw new EffectRuntimeRequestError(
      `${contract.label} transaction receipt index path is outside its run directory`,
      "malformed_transaction_receipt",
    );
  }
  for (const [label, path, extension] of [
    ["JSON", receipt.json_path, ".json"],
    ["Markdown", receipt.markdown_path, ".md"],
  ] as const) {
    const resolvedPath = resolve(path);
    if (dirname(resolvedPath) !== resolvedRunsDir || extname(resolvedPath) !== extension) {
      throw new EffectRuntimeRequestError(
        `${contract.label} transaction receipt ${label} path is outside its run directory`,
        "malformed_transaction_receipt",
      );
    }
  }
  const generatedAt = requiredString(
    receipt.record.generated_at,
    "receipt.record.generated_at",
  );
  const effectDigest = sha256(receipt.effect_id).slice(
    "sha256:".length,
    "sha256:".length + 24,
  );
  const base = `${runStem(generatedAt)}-${contract.artifactSlug}-${effectDigest}`;
  const jsonName = basename(receipt.json_path);
  const jsonStem = jsonName.slice(0, -".json".length);
  const suffix = jsonStem.slice(base.length);
  if (
    !jsonStem.startsWith(base) ||
    (suffix !== "" && !/^-(?:[2-9]|[1-9][0-9]+)$/.test(suffix)) ||
    basename(receipt.markdown_path) !== `${jsonStem}.md`
  ) {
    throw new EffectRuntimeRequestError(
      `${contract.label} transaction receipt artifact names do not match its effect identity`,
      "malformed_transaction_receipt",
    );
  }
  if (
    receipt.index_record.json_path !== receipt.json_path ||
    receipt.index_record.markdown_path !== receipt.markdown_path ||
    receipt.payload.json_path !== receipt.json_path ||
    receipt.payload.markdown_path !== receipt.markdown_path ||
    receipt.payload.index_path !== receipt.index_path
  ) {
    throw new EffectRuntimeRequestError(
      `${contract.label} transaction receipt artifact paths do not match its projections`,
      "malformed_transaction_receipt",
    );
  }
  const recordMetadata = requiredObject(
    receipt.record[contract.metadataField],
    `receipt.record.${contract.metadataField}`,
  );
  const indexMetadata = requiredObject(
    receipt.index_record[contract.metadataField],
    `receipt.index_record.${contract.metadataField}`,
  );
  const receiptGoalRef = receipt.goal_ref ?? null;
  const quotaEvent = requiredObject(
    receipt.record.quota_event,
    "receipt.record.quota_event",
  );
  for (const [label, value] of [
    ["record", receipt.record.goal_ref],
    ["quota event", quotaEvent.goal_ref],
    ["index record", receipt.index_record.goal_ref],
    ["payload", receipt.payload.goal_ref],
  ] as const) {
    const projected = exactGoalRef(
      value,
      `receipt ${label} goal_ref`,
    );
    if (!sameGoalRef(projected, receiptGoalRef)) {
      throw new EffectRuntimeRequestError(
        `${contract.label} transaction receipt ${label} GoalRef does not match its owner`,
        "malformed_transaction_receipt",
      );
    }
  }
  for (const [label, projection, expected] of [
    ["record classification", receipt.record.classification, contract.classification],
    ["index classification", receipt.index_record.classification, contract.classification],
    ["record effect", recordMetadata.effect_id, receipt.effect_id],
    ["index effect", indexMetadata.effect_id, receipt.effect_id],
    ["record digest", recordMetadata.request_digest, receipt.request_digest],
    ["index digest", indexMetadata.request_digest, receipt.request_digest],
  ] as const) {
    if (projection !== expected) {
      throw new EffectRuntimeRequestError(
        `${contract.label} transaction receipt ${label} does not match its identity`,
        "malformed_transaction_receipt",
      );
    }
  }
}

async function rejectSymlinkPath(path: string, label: string): Promise<void> {
  let stats;
  try {
    stats = await lstat(path);
  } catch (error) {
    if (isNodeErrorCode(error, "ENOENT")) return;
    throw error;
  }
  if (stats.isSymbolicLink()) {
    throw new EffectRuntimeRequestError(
      `${label} must not be a symbolic link`,
      "malformed_transaction_receipt",
    );
  }
  if (stats.isFile() && !isExclusiveRegularFile(stats)) {
    throw new EffectRuntimeRequestError(
      `${label} must not be a hard link`,
      "malformed_transaction_receipt",
    );
  }
}

async function readReceipt(
  contract: QuotaAccountingArtifactContract,
  path: string,
  runsDir: string,
): Promise<QuotaAccountingArtifactReceipt | null> {
  const content = await readOptionalText(path);
  if (content === null) return null;
  let value: unknown;
  try {
    value = JSON.parse(content);
  } catch {
    throw new EffectRuntimeRequestError(
      `${contract.label} transaction receipt is malformed`,
      "malformed_transaction_receipt",
    );
  }
  const receipt = await relocateTransactionReceipt(runsDir, receiptObject(contract, value));
  validateReceiptPaths(contract, runsDir, receipt);
  await Promise.all([
    rejectSymlinkPath(receipt.json_path, `${contract.label} JSON artifact`),
    rejectSymlinkPath(receipt.markdown_path, `${contract.label} Markdown artifact`),
    rejectSymlinkPath(receipt.index_path, `${contract.label} run index`),
  ]);
  return receipt;
}

async function ensureJsonArtifact(
  contract: QuotaAccountingArtifactContract,
  path: string,
  expected: JsonObject,
): Promise<boolean> {
  const existing = await readOptionalText(path);
  if (existing === null) {
    await atomicWriteJson(path, expected);
    return true;
  }
  let actual: unknown;
  try {
    actual = JSON.parse(existing);
  } catch {
    throw new EffectRuntimeRequestError(
      `${contract.label} JSON artifact is malformed`,
      "artifact_conflict",
    );
  }
  if (canonicalJson(actual) !== canonicalJson(expected)) {
    throw new EffectRuntimeRequestError(
      `${contract.label} JSON artifact conflicts with its transaction receipt`,
      "artifact_conflict",
    );
  }
  return false;
}

async function ensureMarkdownArtifact(
  contract: QuotaAccountingArtifactContract,
  path: string,
  expected: string,
): Promise<boolean> {
  const existing = await readOptionalText(path);
  if (existing === null) {
    await atomicWriteText(path, expected);
    return true;
  }
  if (existing !== expected) {
    throw new EffectRuntimeRequestError(
      `${contract.label} Markdown artifact conflicts with its transaction receipt`,
      "artifact_conflict",
    );
  }
  return false;
}

interface FreshAppendIndexState {
  byteLength: number;
  endsWithNewline: boolean;
  hasher: Hash | null;
}

function appendedIndexDigest(
  state: FreshAppendIndexState,
  indexRecord: JsonObject,
): string {
  const hasher = state.hasher ? state.hasher.copy() : createHash("sha256");
  if (state.byteLength > 0 && !state.endsWithNewline) {
    hasher.update("\n", "utf8");
  }
  hasher.update(`${JSON.stringify(indexRecord)}\n`, "utf8");
  return `sha256:${hasher.digest("hex")}`;
}

async function scanReceiptIndex(
  request: QuotaAccountingArtifactCommitRequest,
  expired: boolean,
  receipt: QuotaAccountingArtifactReceipt,
) {
  const scanOptions: QuotaIndexScanOptions = {
    kind: request.kind,
    effectId: receipt.effect_id,
    goalRef: receipt.goal_ref ?? null,
    retainRecords: expired,
    prefixCheckBytes: receipt.expected_index_bytes,
  };
  try {
    return {
      scan: await scanQuotaAccountingIndex(receipt.index_path, scanOptions),
      repaired: false,
    };
  } catch (error) {
    const indexBytes = await readOptionalBytes(receipt.index_path);
    const recovered = indexBytes === null
      ? null
      : repairedTruncatedTail(
        indexBytes,
        indexRecordBeforeRelocation(receipt, receipt.index_record),
        receipt.expected_index_digest,
        receipt.expected_index_bytes,
      );
    if (expired && recovered !== null && indexBytes !== null) {
      // The authenticated prefix and the observed torn file are the two
      // possible retry bases. Validate before changing a single byte.
      if (request.expectedIndexDigest !== receipt.expected_index_digest) {
        const conflict = indexConflict(request, sha256Bytes(indexBytes));
        if (conflict) return conflict;
      }
      const prefix = indexBytes.subarray(0, receipt.expected_index_bytes);
      await atomicWriteText(receipt.index_path, prefix.toString("utf8"));
      return {
        scan: await scanQuotaAccountingIndex(receipt.index_path, scanOptions),
        repaired: true,
      };
    }
    if (recovered === null) throw error;
    await atomicWriteText(receipt.index_path, recovered);
    return {
      scan: await scanQuotaAccountingIndex(receipt.index_path, scanOptions),
      repaired: true,
    };
  }
}

function assertReceiptIndexPrefix(
  contract: QuotaAccountingArtifactContract,
  receipt: QuotaAccountingArtifactReceipt,
  scan: QuotaIndexScanResult,
): void {
  const expectedBytes = receipt.expected_index_bytes;
  const expectedDigest = receipt.expected_index_digest;
  const prefixMatches = scan.byteLength >= expectedBytes && (
    expectedDigest === null
      ? expectedBytes === 0
      : scan.exists && scan.prefixDigestAtCheckBytes === expectedDigest
  );
  if (!prefixMatches) {
    throw new EffectRuntimeRequestError(
      `${contract.label} run index no longer retains its transaction prefix`,
      "artifact_conflict",
    );
  }
}

function indexConflict(
  request: QuotaAccountingArtifactCommitRequest,
  currentDigest: string | null,
): Extract<QuotaAccountingArtifactCommitOutcome, { status: "conflict" }> | null {
  if (request.expectedIndexDigest === currentDigest) return null;
  return {
    status: "conflict",
    reason: "quota run index compare-and-swap precondition failed",
    reasonCode: "index_digest_conflict",
    indexDigest: currentDigest,
  };
}

// A complete row can remain visible after a failed sync or an interrupted
// append. Under the index lock, establish durability before acknowledging
// either a fresh append or a matched retry. Read-only verification stays pure.
async function publishIndexRow(path: string, row: JsonObject | null): Promise<void> {
  if (row) {
    await appendJsonLine(path, row); // syncs the appended file
  } else {
    const handle = await open(path, process.platform === "win32" ? "r+" : "r");
    try {
      await handle.sync();
    } finally {
      await handle.close();
    }
  }
  await syncDirectoryForDurableWrite(dirname(path));
}

async function recoverReceiptArtifacts(
  request: QuotaAccountingArtifactCommitRequest,
  contract: QuotaAccountingArtifactContract,
  receipt: QuotaAccountingArtifactReceipt,
) {
  const expired = receipt.status === "prepared" && request.expiredPreparation?.(receipt.record) === true;
  // A torn tail is not a published debit. Restore only a byte-verified
  // prefix before the ordinary CAS. A committed receipt still repairs in place.
  const recovered = await scanReceiptIndex(request, expired, receipt);
  if ("status" in recovered) return recovered;
  const { scan, repaired: indexRepaired } = recovered;
  let repaired = indexRepaired;
  const matchResolution = scan.resolveEffect();
  if (matchResolution.kind === "conflict") {
    throw new EffectRuntimeRequestError(
      matchResolution.reason,
      matchResolution.reasonCode,
    );
  }
  const match = matchResolution.kind === "matched"
    ? matchResolution.record
    : null;
  if (match) {
    const metadata = jsonObject(match[contract.metadataField]);
    if (metadata?.request_digest !== receipt.request_digest) {
      throw new EffectRuntimeRequestError(
        `${contract.label} effect identity is already bound to a different request`,
        "effect_id_conflict",
      );
    }
    const alignedMatch = await withRelocatedRunArtifactPaths(request.runsDir, match);
    if (canonicalJson(alignedMatch) !== canonicalJson(receipt.index_record)) {
      throw new EffectRuntimeRequestError(
        `${contract.label} index record conflicts with its transaction receipt`,
        "artifact_conflict",
      );
    }
  } else {
    assertReceiptIndexPrefix(contract, receipt, scan);
    // Preparation reserves paths, not an index slot. Publishing an absent
    // row needs the retry's current basis. An indexed effect only replays.
    if (receipt.status === "prepared") {
      const conflict = indexConflict(request, scan.indexDigest);
      // appendJsonLine may create an empty file or supply a missing LF
      // before writing the row. Only the original observation can use this
      // exception, after validating every byte of the retained prefix.
      const expected = receipt.expected_index_bytes;
      const createdEmpty = receipt.expected_index_digest === null && scan.byteLength === 0;
      const separatorOnly = expected > 0 && !scan.prefixEndsWithNewline &&
        scan.byteLength === expected + 1 && scan.endsWithNewline;
      const restoredPrefix = expired && indexRepaired && scan.byteLength === expected;
      if (conflict && !restoredPrefix && (request.expectedIndexDigest !== receipt.expected_index_digest ||
          !(createdEmpty || separatorOnly))) return conflict;
      // Only a missing row may be prepared anew. An indexed debit keeps
      // its original time even after it leaves the rolling window.
      if (expired) return { reprepare: scan };
    }
  }
  repaired = await ensureJsonArtifact(contract, receipt.json_path, receipt.record) ||
    repaired;
  repaired = await ensureMarkdownArtifact(
    contract,
    receipt.markdown_path,
    receipt.markdown,
  ) || repaired;
  let indexDigest = scan.indexDigest;
  await publishIndexRow(receipt.index_path, match ? null : receipt.index_record);
  if (!match) {
    indexDigest = appendedIndexDigest(scan, receipt.index_record);
    repaired = true;
  }
  return { repaired, indexDigest };
}

// The index is the debit point. A Turn may finish its marker only after
// verifying the exact row and both artifacts. Preserve the original paths
// in storage even when the caller opened a relocated runtime.
async function finalizeIndexedReceipt(
  path: string, receipt: QuotaAccountingArtifactReceipt, repaired = false,
): Promise<QuotaAccountingArtifactReceipt> {
  if (receipt.status !== "committed" || repaired) {
    await atomicWriteJson(path, {...receiptBeforeRelocation(receipt), status: "committed"});
  } else {
    await syncDirectoryForDurableWrite(dirname(path));
  }
  return {...receipt, status: "committed"};
}

export async function confirmIndexedQuotaSpend(
  scope: QuotaAccountingArtifactScope, indexLockHeld: boolean,
  ref: unknown, run: JsonObject | null, {acknowledge, allowLegacy}: {acknowledge: boolean; allowLegacy?: boolean},
): Promise<void> {
  if (acknowledge && allowLegacy && run && run.quota_spend_commit === undefined &&
      typeof ref === "string" && ref && !await hasDebitTransaction(scope.runsDir, ref)) {
    await publishIndexRow(join(scope.runsDir, "index.jsonl"), null);
    return;
  }
  const metadata = jsonObject(run?.quota_spend_commit);
  if (typeof ref !== "string" || !ref || run?.effect_ref !== ref ||
      metadata?.effect_id !== ref || typeof metadata.request_digest !== "string") {
    throw new EffectRuntimeRequestError("original debit is unconfirmed", "malformed_settlement_state");
  }
  const verified = await verifyIndexedTransaction({
    ...scope, kind: "spend", indexLockHeld,
    effectId: ref, requestDigest: metadata.request_digest, acknowledge,
  }, { indexedRow: run, requireCommitted: !acknowledge }, acknowledge);
  if (verified.status !== "verified") {
    throw new EffectRuntimeRequestError(verified.reason, "malformed_settlement_state");
  }
}

export interface QuotaAccountingArtifactScope {
  runsDir: string;
  goalRef?: JsonObject;
}

export interface QuotaAccountingArtifactVerifyRequest extends QuotaAccountingArtifactScope {
  kind: QuotaAccountingArtifactKind;
  effectId: string;
  requestDigest: string;
  acknowledge?: boolean;
  indexLockHeld?: boolean;
  matchesRetainedRequest?: (record: JsonObject, digest: string, sourceRoot: string | null) => boolean;
  digestAtRuntimeRoot?: (runtimeRoot: string) => string;
}

export type QuotaAccountingArtifactVerifyOutcome =
  | {
    status: "verified";
    receipt: QuotaAccountingArtifactReceipt;
    indexDigest: string | null;
  }
  | {
    status: "not_found";
    reason: string;
    indexDigest: string | null;
  }
  | {
    status: "conflict";
    reason: string;
    reasonCode: string;
    indexDigest: string | null;
  };

type VerificationEvidence = "committed" | { indexedRow: JsonObject; requireCommitted?: boolean };

export function verifyQuotaAccountingArtifacts(
  evidence: VerificationEvidence,
  request: QuotaAccountingArtifactVerifyRequest,
): Promise<QuotaAccountingArtifactVerifyOutcome> {
  return verifyIndexedTransaction(request, evidence);
}

// Only exact Turn recovery opts into promotion. A lost-response probe
// must still distinguish an unfinished preparation from a committed spend.
async function verifyIndexedTransaction(
  request: QuotaAccountingArtifactVerifyRequest,
  evidence: VerificationEvidence,
  finalizeIndexedSpend = false,
): Promise<QuotaAccountingArtifactVerifyOutcome> {
  const contract = contractFor(request.kind);
  const indexPath = join(request.runsDir, "index.jsonl");
  const requestedGoalRef = exactGoalRef(
    request.goalRef,
    `${contract.label} request goal_ref`,
  );
  const verify = async (): Promise<QuotaAccountingArtifactVerifyOutcome> => {
    await rejectSymlinkPath(indexPath, `${contract.label} run index`);
    const receiptPath = transactionPath(contract, request.runsDir, request.effectId);
    const existingReceipt = await readReceipt(contract, receiptPath, request.runsDir);
    if (!existingReceipt || existingReceipt.status !== "committed") {
      if (evidence === "committed" || evidence.requireCommitted) {
        return {
          status: "not_found",
          reason: `${contract.label} committed transaction receipt not found`,
          indexDigest: null,
        };
      }
      // An indexed debit may outlive a writer killed before promotion.
      // Its transaction metadata must still point to a real receipt.
      if (!existingReceipt) {
        return {
          status: "conflict",
          reason: `${contract.label} indexed transaction has no receipt`,
          reasonCode: "artifact_conflict",
          indexDigest: null,
        };
      }
    }
    const conflict = ownerConflict(
      existingReceipt.goal_ref ?? null,
      requestedGoalRef,
      `${contract.label} transaction`,
    );
    if (conflict) {
      return {
        status: "conflict",
        reason: conflict,
        reasonCode: "goal_instance_conflict",
        indexDigest: null,
      };
    }
    const sourceRoot = relocatedReceiptRuntimeRoot(existingReceipt);
    const relocatedDigestMatches = sourceRoot !== null &&
      request.digestAtRuntimeRoot?.(sourceRoot) === existingReceipt.request_digest;
    if (
      existingReceipt.effect_id !== request.effectId ||
      (existingReceipt.request_digest !== request.requestDigest &&
        request.matchesRetainedRequest?.(existingReceipt.record, existingReceipt.request_digest, sourceRoot) !== true &&
        !relocatedDigestMatches)
    ) {
      return {
        status: "conflict",
        reason: `${contract.label} effect identity is already bound to a different request`,
        reasonCode: "effect_id_conflict",
        indexDigest: null,
      };
    }
    const scan = await scanQuotaAccountingIndex(existingReceipt.index_path, {
      kind: request.kind,
      effectId: existingReceipt.effect_id,
      goalRef: existingReceipt.goal_ref ?? null,
      retainRecords: false,
    });
    const resolution = scan.resolveEffect();
    if (resolution.kind === "conflict") {
      return {
        status: "conflict",
        reason: resolution.reason,
        reasonCode: resolution.reasonCode,
        indexDigest: scan.indexDigest,
      };
    }
    if (resolution.kind !== "matched") {
      return {
        status: "not_found",
        reason: `${contract.label} committed index record not found`,
        indexDigest: scan.indexDigest,
      };
    }
    if (evidence !== "committed" && canonicalJson(resolution.record) !== canonicalJson(evidence.indexedRow)) {
      return {
        status: "conflict",
        reason: `${contract.label} replay row changed during verification`,
        reasonCode: "artifact_conflict",
        indexDigest: scan.indexDigest,
      };
    }
    const metadata = jsonObject(resolution.record[contract.metadataField]);
    if (metadata?.request_digest !== existingReceipt.request_digest) {
      return {
        status: "conflict",
        reason: `${contract.label} effect identity is already bound to a different request`,
        reasonCode: "effect_id_conflict",
        indexDigest: scan.indexDigest,
      };
    }
    const alignedMatch = await withRelocatedRunArtifactPaths(
      request.runsDir,
      resolution.record,
    );
    if (canonicalJson(alignedMatch) !== canonicalJson(existingReceipt.index_record)) {
      return {
        status: "conflict",
        reason: `${contract.label} index record conflicts with its transaction receipt`,
        reasonCode: "artifact_conflict",
        indexDigest: scan.indexDigest,
      };
    }
    const [jsonText, markdownText] = await Promise.all([
      readOptionalText(existingReceipt.json_path),
      readOptionalText(existingReceipt.markdown_path),
    ]);
    if (jsonText === null || markdownText === null) {
      return {
        status: "not_found",
        reason: `${contract.label} committed artifacts are incomplete`,
        indexDigest: scan.indexDigest,
      };
    }
    let parsedJson: unknown;
    try {
      parsedJson = JSON.parse(jsonText);
    } catch {
      return {
        status: "conflict",
        reason: `${contract.label} JSON artifact is malformed`,
        reasonCode: "artifact_conflict",
        indexDigest: scan.indexDigest,
      };
    }
    if (
      canonicalJson(parsedJson) !== canonicalJson(existingReceipt.record) ||
      markdownText !== existingReceipt.markdown
    ) {
      return {
        status: "conflict",
        reason: `${contract.label} artifacts conflict with transaction receipt`,
        reasonCode: "artifact_conflict",
        indexDigest: scan.indexDigest,
      };
    }
    let receipt = existingReceipt;
    if (request.acknowledge) {
      await publishIndexRow(indexPath, null);
      if (finalizeIndexedSpend || existingReceipt.status === "committed") {
        receipt = await finalizeIndexedReceipt(receiptPath, existingReceipt);
      }
    }
    return {
      status: "verified",
      receipt,
      indexDigest: scan.indexDigest,
    };
  };
  return request.indexLockHeld
    ? await verify()
    : await withFileMutationLock(indexPath, verify);
}

export async function commitQuotaAccountingArtifactTransaction(
  request: QuotaAccountingArtifactCommitRequest,
): Promise<QuotaAccountingArtifactCommitOutcome> {
  const contract = contractFor(request.kind);
  const indexPath = join(request.runsDir, "index.jsonl");
  const requestedGoalRef = exactGoalRef(
    request.goalRef,
    `${contract.label} request goal_ref`,
  );
  const commit = async (): Promise<QuotaAccountingArtifactCommitOutcome> => {
    await rejectSymlinkPath(indexPath, `${contract.label} run index`);
    const receiptPath = transactionPath(contract, request.runsDir, request.effectId);
    const existingReceipt = await readReceipt(contract, receiptPath, request.runsDir);
    if (existingReceipt) {
      const conflict = ownerConflict(
        existingReceipt.goal_ref ?? null,
        requestedGoalRef,
        `${contract.label} transaction`,
      );
      if (conflict) {
        return {
          status: "conflict",
          reason: conflict,
          reasonCode: "goal_instance_conflict",
          indexDigest: await quotaAccountingIndexDigest(indexPath),
        };
      }
      // The stored digest still names the runtime that wrote the receipt.
      // A copied tree is the same effect only when every other digest field
      // matches at that source root. The stored digest itself is not rewritten.
      const sourceRoot = relocatedReceiptRuntimeRoot(existingReceipt);
      const relocatedDigestMatches = sourceRoot !== null &&
        request.digestAtRuntimeRoot?.(sourceRoot) === existingReceipt.request_digest;
      if (
        existingReceipt.effect_id !== request.effectId ||
        (existingReceipt.request_digest !== request.requestDigest &&
          request.matchesRetainedRequest?.(existingReceipt.record, existingReceipt.request_digest, sourceRoot) !== true &&
          !relocatedDigestMatches)
      ) {
        return {
          status: "conflict",
          reason: `${contract.label} effect identity is already bound to a different request`,
          reasonCode: "effect_id_conflict",
          indexDigest: await quotaAccountingIndexDigest(indexPath),
        };
      }
      const ensured = await recoverReceiptArtifacts(request, contract, existingReceipt);
      if ("reprepare" in ensured && ensured.reprepare) return publish(ensured.reprepare, receiptPath, "repaired");
      if ("status" in ensured) return ensured;
      const returnedReceipt = await finalizeIndexedReceipt(receiptPath, existingReceipt, ensured.repaired);
      return {
        status: ensured.repaired ? "repaired" : "replayed",
        receipt: returnedReceipt,
        indexDigest: ensured.indexDigest,
      };
    }

    const scan = await scanQuotaAccountingIndex(indexPath, {
      kind: request.kind,
      effectId: request.effectId,
      goalRef: requestedGoalRef,
      retainRecords: true,
      deferParseError: true,
    });
    const currentDigest = scan.indexDigest;
    const conflict = indexConflict(request, currentDigest);
    if (conflict) return conflict;
    if (scan.parseError !== null) {
      throw scan.parseError;
    }
    const duplicateResolution = scan.resolveEffect();
    if (duplicateResolution.kind === "conflict") {
      return {
        status: "conflict",
        reason: duplicateResolution.reason,
        reasonCode: duplicateResolution.reasonCode,
        indexDigest: currentDigest,
      };
    }
    if (duplicateResolution.kind === "matched") {
      return {
        status: "conflict",
        reason: `${contract.label} effect identity already exists without a matching transaction receipt`,
        reasonCode: "effect_id_conflict",
        indexDigest: currentDigest,
      };
    }

    return publish(scan, receiptPath, "written");
  };
  const publish = async (
    scan: QuotaIndexScanResult,
    receiptPath: string,
    status: "written" | "repaired",
  ): Promise<QuotaAccountingArtifactCommitOutcome> => {
    const currentDigest = scan.indexDigest;
    // Select paths and record time from the same locked snapshot, including
    // the restored prefix when an expired preparation lost its final row.
    const generatedAt = request.publicationTime(scan.records);
    const { jsonPath, markdownPath } = await nextQuotaAccountingArtifactPaths(
      request.kind,
      request.runsDir,
      generatedAt,
      request.effectId,
    );
    const preparation = await request.prepare({
      jsonPath,
      markdownPath,
      indexPath,
      indexDigest: currentDigest,
      indexRecords: scan.records,
    }, generatedAt);
    if (preparation.kind === "not_found") {
      return {
        status: "not_found",
        reason: preparation.reason,
        payload: preparation.payload,
        indexDigest: currentDigest,
      };
    }
    const prepared = {
      schema_version: contract.receiptSchema,
      effect_id: request.effectId,
      request_digest: request.requestDigest,
      status: "prepared",
      json_path: jsonPath,
      markdown_path: markdownPath,
      index_path: indexPath,
      expected_index_digest: currentDigest,
      expected_index_bytes: scan.byteLength,
      record: preparation.record,
      index_record: preparation.indexRecord,
      markdown: preparation.markdown,
      payload: preparation.payload,
      ...(requestedGoalRef === null ? {} : { goal_ref: requestedGoalRef }),
    } satisfies QuotaAccountingArtifactReceipt;
    validateReceiptPaths(contract, request.runsDir, prepared);
    await atomicWriteJson(receiptPath, prepared);
    await ensureJsonArtifact(contract, prepared.json_path, prepared.record);
    await ensureMarkdownArtifact(contract, prepared.markdown_path, prepared.markdown);
    await publishIndexRow(indexPath, prepared.index_record);
    const committedReceipt = {
      ...prepared,
      status: "committed",
    } satisfies QuotaAccountingArtifactReceipt;
    await atomicWriteJson(receiptPath, committedReceipt);
    return {
      status,
      receipt: committedReceipt,
      indexDigest: appendedIndexDigest(scan, prepared.index_record),
    };
  };
  return request.indexLockHeld
    ? await commit()
    : await withFileMutationLock(indexPath, commit);
}
