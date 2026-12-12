/** Missing-checkpoint commit. Index/source claims survive the requesting CLI;
 * the real provider fence lasts through the synchronous durable append. */
import {createHash} from "node:crypto";
import {closeSync, constants, fstatSync, fsyncSync, lstatSync, openSync, readFileSync, readSync, realpathSync, writeFileSync} from "node:fs";
import {basename, dirname, extname, isAbsolute, join, relative, resolve, sep} from "node:path";
import type {JsonObject} from "../effect_program.ts";
import {settlementIdentity, settlementIdentityPayload} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {appendJsonLineSync, claimFileMutationLock, mutationLockOwner, releaseFileMutationLock,
  releaseFileMutationLockClaim, withFileMutationLock, type FileMutationLockClaim} from "../effect_runtime_io.ts";
import {jsonObject, requireJsonObject, requireNonEmptyString} from "../runtime_decode.ts";
import {requireLocalAuthorityRuntimeRoot} from "../coordination/local_authority_provider.ts";
import {canonicalAuthoritySha256} from "../coordination/authority_store_codec.ts";
import {legacyCoordinationTodoLockPath} from "../coordination/legacy_writer_lock_paths.ts";
import {shadowMaintenanceLockPath, requireShadowPrimaryWriteAllowed} from "../coordination/shadow_management.ts";
import {
  QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA,
  readAdmittedQuotaSettlementFromSnapshot,
  readQuotaSettlementFromSnapshot,
  readQuotaSettlementSnapshot,
} from "../quota/settlement_readback.ts";
import {
  parseQuotaAccountingOwner,
  quotaAccountingOwnerLocks,
  requireCurrentQuotaAccountingOwner,
} from "../quota/source_admission.ts";
import {evaluateCheckpointReadContext} from "./checkpoint_read_context.ts";
import {withCheckpointAuthority} from "./checkpoint_authority.ts";
import {goalPathSegment} from "../rollout_receipt_log.ts";

const digest = (bytes: Uint8Array): string => createHash("sha256").update(bytes).digest("hex");
function unknown(message: string): never {
  throw new EffectRuntimeRequestError(`${message}; read back the original Turn before retrying`, "checkpoint_commit_unknown");
}

const CHECKPOINT_INDEX_STREAM_CHUNK_BYTES = 256 * 1024;

function isExclusiveRegularFile(stats: { isFile(): boolean; nlink: number }): boolean {
  // lstat().isFile() is true for a hard link, and realpath stays on the
  // in-directory name. nlink === 1 is the exclusive runs-directory entry.
  return stats.isFile() && stats.nlink === 1;
}

function openExclusiveHistory(path: string, label: string): { descriptor: number; size: number } {
  let linked: ReturnType<typeof lstatSync> | null = null;
  try { linked = lstatSync(path); }
  catch (error) { if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error; }
  if (linked?.isSymbolicLink()) unknown(`${label} must not be a symbolic link`);
  if (linked && !isExclusiveRegularFile(linked)) {
    unknown(linked.isFile() ? `${label} must not be a hard link` : `${label} is not a regular file`);
  }
  let descriptor: number;
  try { descriptor = openSync(path, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0)); }
  catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ELOOP") unknown(`${label} must not be a symbolic link`);
    throw error;
  }
  try {
    const opened = fstatSync(descriptor);
    if (!isExclusiveRegularFile(opened)) {
      unknown(opened.isFile() ? `${label} must not be a hard link` : `${label} is not a regular file`);
    }
    if (
      linked && (linked.dev !== 0 || linked.ino !== 0) &&
      (opened.dev !== linked.dev || opened.ino !== linked.ino)
    ) unknown(`${label} changed before it was read`);
    return {descriptor, size: opened.size};
  } catch (error) {
    closeSync(descriptor);
    throw error;
  }
}

function hashExclusiveHistory(path: string, label: string): {
  digestHex: string;
  byteLength: number;
  endsWithNewline: boolean;
} {
  const {descriptor} = openExclusiveHistory(path, label);
  const hasher = createHash("sha256");
  const chunkBuf = Buffer.allocUnsafe(CHECKPOINT_INDEX_STREAM_CHUNK_BYTES);
  let byteLength = 0;
  let lastByte = -1;
  try {
    while (true) {
      const bytesRead = readSync(descriptor, chunkBuf, 0, chunkBuf.length, null);
      if (bytesRead === 0) break;
      const slice = chunkBuf.subarray(0, bytesRead);
      hasher.update(slice);
      byteLength += bytesRead;
      lastByte = slice[bytesRead - 1] ?? lastByte;
    }
  } finally {
    closeSync(descriptor);
  }
  return {
    digestHex: hasher.digest("hex"),
    byteLength,
    endsWithNewline: lastByte === 0x0a,
  };
}

interface CheckpointIndexScanResult {
  digestHex: string;
  byteLength: number;
  matchedPrior: boolean;
}

function scanExclusiveCheckpointIndex(
  path: string,
  priorMatch?: { prior: JsonObject; priorDigest: string },
): CheckpointIndexScanResult {
  const {descriptor, size} = openExclusiveHistory(path, "checkpoint index");
  const hasher = createHash("sha256");
  const chunkBuf = Buffer.allocUnsafe(CHECKPOINT_INDEX_STREAM_CHUNK_BYTES);
  const checkpoints = new Map<string, string>();
  let byteLength = 0;
  let lastByte = -1;
  let matchedPrior = false;
  let pending: Buffer[] = [];

  const processLine = (lineBuf: Buffer): void => {
    const trimmedBuf =
      lineBuf.length > 0 && lineBuf[lineBuf.length - 1] === 0x0d
        ? lineBuf.subarray(0, lineBuf.length - 1)
        : lineBuf;
    if (trimmedBuf.length === 0) return;
    const lineText = trimmedBuf.toString("utf8");
    if (!lineText.trim()) return;
    let row: JsonObject;
    try {
      row = requireJsonObject(JSON.parse(lineText), "run index row");
      const checkpoint = jsonObject(row.vision_checkpoint);
      const effect = jsonObject(row.settlement_identity)?.effect_id;
      if (checkpoint?.satisfied === true && checkpoint.read_context && typeof effect === "string") {
        const version = canonicalAuthoritySha256({checkpoint, recovery: row.refresh_recovery,
          json_path: row.json_path, markdown_path: row.markdown_path});
        if (checkpoints.has(effect) && checkpoints.get(effect) !== version) {
          unknown("checkpoint index has conflicting decisions");
        }
        checkpoints.set(effect, version);
      }
    } catch (error) {
      if (error instanceof EffectRuntimeRequestError) throw error;
      unknown("checkpoint index is malformed");
    }
    if (
      priorMatch !== undefined &&
      !matchedPrior &&
      row.json_path === priorMatch.prior.json_path &&
      row.markdown_path === priorMatch.prior.markdown_path &&
      canonicalAuthoritySha256(row) === priorMatch.priorDigest
    ) {
      matchedPrior = true;
    }
  };

  try {
    // The ordinary history reader tolerates damaged rows. A commit cannot infer
    // absence from that reader or append behind a torn (even JSON-valid) tail.
    if (size > 0) {
      const tailByte = Buffer.allocUnsafe(1);
      const tailRead = readSync(descriptor, tailByte, 0, 1, size - 1);
      if (tailRead === 1 && tailByte[0] !== 0x0a) {
        unknown("checkpoint index has an incomplete tail");
      }
    }
    let position = 0;
    while (true) {
      const bytesRead = readSync(descriptor, chunkBuf, 0, chunkBuf.length, position);
      if (bytesRead === 0) break;
      position += bytesRead;
      const slice = chunkBuf.subarray(0, bytesRead);
      hasher.update(slice);
      byteLength += bytesRead;
      lastByte = slice[bytesRead - 1] ?? lastByte;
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
        cursor = nl + 1;
      }
    }
    if (byteLength > 0 && lastByte !== 0x0a) {
      unknown("checkpoint index has an incomplete tail");
    }
    if (pending.length > 0) {
      processLine(pending.length === 1 ? pending[0]! : Buffer.concat(pending));
      pending = [];
    }
  } finally {
    closeSync(descriptor);
  }
  return {digestHex: hasher.digest("hex"), byteLength, matchedPrior};
}

function committedArtifacts(prior: JsonObject, runsDir: string, goalId: string): JsonObject {
  const jsonPath = runPath(prior.json_path, runsDir, ".json", goalId);
  const markdownPath = runPath(prior.markdown_path, runsDir, ".md", goalId);
  let record: JsonObject;
  try {
    record = requireJsonObject(JSON.parse(readFileSync(jsonPath, "utf8")), "checkpoint record");
    readFileSync(markdownPath);
  } catch { unknown("checkpoint artifacts are unavailable"); }
  for (const field of ["settlement_identity", "refresh_recovery", "vision_checkpoint"]) {
    if (canonicalAuthoritySha256(record[field]) !== canonicalAuthoritySha256(prior[field])) {
      unknown("checkpoint artifacts disagree with the committed index");
    }
  }
  return {ok: true, replayed: true, context: jsonObject(prior.vision_checkpoint)?.read_context,
    json_path: jsonPath, markdown_path: markdownPath};
}

/** Read-only verification before the Python adapter returns an early replay.
 * Its index lock is already held. No receipt freshness check invalidates a
 * historically committed decision. */
export function inspectCheckpointReplay(value: unknown): JsonObject {
  const request = requireJsonObject(value, "checkpoint replay inspection");
  const root = requireLocalAuthorityRuntimeRoot(request.runtime_root);
  const prior = requireJsonObject(request.prior, "checkpoint prior");
  const goal = goalPathSegment(request.goal_id);
  const runsDir = join(root, "goals", goal, "runs");
  const priorDigest = canonicalAuthoritySha256(prior);
  const scan = scanExclusiveCheckpointIndex(join(runsDir, "index.jsonl"), {prior, priorDigest});
  if (!scan.matchedPrior) {
    unknown("checkpoint replay is not an indexed record");
  }
  return committedArtifacts(prior, runsDir, goal);
}

/** A copied runtime keeps absolute `<old>/goals/<goalId>/runs/<file>` paths.
 * Use that file name only when it is an exclusive regular file inside the current runs directory. */
function relocatedCheckpointArtifact(rawPath: string, runsDir: string, extension: string, goalId: string): string | null {
  if (!isAbsolute(rawPath)) return null;
  const normalized = resolve(rawPath);
  const fileName = basename(normalized);
  const runsParent = dirname(normalized);
  const goalDir = dirname(runsParent);
  const goalsDir = dirname(goalDir);
  if (
    !fileName || fileName === "." || fileName === ".." ||
    extname(fileName) !== extension || !fileName.endsWith(extension) ||
    basename(runsParent) !== "runs" || basename(goalDir) !== goalId || basename(goalsDir) !== "goals"
  ) {
    return null;
  }
  let runsDirReal: string;
  try { runsDirReal = realpathSync(runsDir); }
  catch (error) { if ((error as NodeJS.ErrnoException).code === "ENOENT") return null; throw error; }
  const candidate = join(runsDirReal, fileName);
  let targetPath: string;
  try {
    if (!isExclusiveRegularFile(lstatSync(candidate))) return null;
    targetPath = realpathSync(candidate);
  } catch (error) { if ((error as NodeJS.ErrnoException).code === "ENOENT") return null; throw error; }
  const relativePath = relative(runsDirReal, targetPath);
  if (
    !relativePath || relativePath === ".." || relativePath.startsWith(`..${sep}`) ||
    isAbsolute(relativePath) || relativePath !== fileName
  ) {
    return null;
  }
  return candidate;
}

function runPath(value: unknown, runsDir: string, extension: string, goalId: string): string {
  const raw = requireNonEmptyString(value, "run artifact path");
  const path = resolve(raw);
  if (dirname(path) === resolve(runsDir) && path.endsWith(extension)) {
    try {
      if (!isExclusiveRegularFile(lstatSync(path))) unknown("checkpoint artifact is not a regular file");
    } catch (error) { if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error; }
    return path;
  }
  return relocatedCheckpointArtifact(raw, runsDir, extension, goalId) ?? unknown("checkpoint artifact path is invalid");
}

function writeSynced(path: string, text: string): void {
  const fd = openSync(path, "w", 0o600);
  try { writeFileSync(fd, text, {encoding: "utf8"}); fsyncSync(fd); }
  finally { closeSync(fd); }
}

export async function commitCheckpoint(value: unknown): Promise<JsonObject> {
  const request = requireJsonObject(value, "checkpoint commit");
  const root = requireLocalAuthorityRuntimeRoot(request.runtime_root);
  const binding = requireJsonObject(request.identity, "settlement identity");
  const identity = settlementIdentity({goal_id: goalPathSegment(binding.goal_id), agent_id: String(binding.agent_id),
    todo_id: binding.todo_id == null ? null : String(binding.todo_id),
    turn_instance_id: String(binding.turn_instance_id),
    replan_obligation_id: binding.replan_obligation_id == null ? null : String(binding.replan_obligation_id)});
  if (canonicalAuthoritySha256(binding) !== canonicalAuthoritySha256(settlementIdentityPayload(identity))) {
    throw new EffectRuntimeRequestError("checkpoint settlement identity is invalid");
  }
  const runsDir = join(root, "goals", identity.goal_id, "runs");
  const indexPath = join(runsDir, "index.jsonl");
  const statePath = resolve(requireNonEmptyString(request.state_file, "state_file"));
  const targets = [indexPath, shadowMaintenanceLockPath(root, identity.goal_id),
    legacyCoordinationTodoLockPath(root, identity.goal_id), statePath].map(path => resolve(path));
  const owner = parseQuotaAccountingOwner({
    goalRefValue: request.goal_ref,
    sourceAdmissionValue: request.source_admission,
    runtimeRoot: root,
    goalId: identity.goal_id,
  });
  const retry = requireJsonObject(request.refresh_retry, "refresh retry");
  const receiptPath = join(root, "goals", identity.goal_id, "checkpoint-contexts",
    `${createHash("sha256").update(identity.effect_id).digest("hex")}.json`);

  let validatedIndexDigest: string | null = null;
  async function admission(): Promise<JsonObject> {
    validatedIndexDigest = scanExclusiveCheckpointIndex(indexPath).digestHex;
    const value = {schema_version: QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA,
      runtime_root: root, goal_id: identity.goal_id, agent_id: identity.agent_id, todo_id: identity.todo_id,
      replan_obligation_id: identity.replan_obligation_id, turn_instance_id: identity.turn_instance_id,
      infer_turn_instance_id: false, allow_unbound_binding: false, refresh_retry: retry,
      ...(owner.kind === "exact_source"
        ? {goal_ref: request.goal_ref, source_admission: request.source_admission}
        : {})};
    const snapshot = await readQuotaSettlementSnapshot(root, identity.goal_id);
    return owner.kind === "exact_source"
      ? readAdmittedQuotaSettlementFromSnapshot(value, snapshot)
      : readQuotaSettlementFromSnapshot(value, snapshot);
  }
  function replay(readback: JsonObject): JsonObject | null {
    const recovery = requireJsonObject(readback.refresh_recovery, "refresh recovery");
    if (recovery.decision !== "replay") return null;
    const prior = requireJsonObject(readback.writeback_run, "committed checkpoint");
    if (jsonObject(prior.vision_checkpoint)?.satisfied !== true ||
        jsonObject(prior.refresh_recovery)?.vision_request_digest !== recovery.vision_request_digest) {
      unknown("checkpoint replay does not identify a committed decision");
    }
    return committedArtifacts(prior, runsDir, identity.goal_id);
  }

  const claims: {
    target: string;
    token: string;
    claim: FileMutationLockClaim;
    borrowed: boolean;
  }[] = [];
  let adopted = false;
  let sourceClaimed = false;
  try {
    if (!Array.isArray(request.locks) || request.locks.length !== targets.length) {
      throw new EffectRuntimeRequestError("checkpoint requires the complete internal lock handoff");
    }
    const checkpointWitnesses = request.locks.map((value, i) => {
      const witness = requireJsonObject(value, "lock witness");
      const token = requireNonEmptyString(witness.token, "lock token");
      if (resolve(String(witness.target)) !== targets[i]) throw new EffectRuntimeRequestError("checkpoint lock target mismatch");
      return {
        target: targets[i],
        pid: witness.pid,
        token,
      };
    });
    const sourceLocks = quotaAccountingOwnerLocks(owner);
    if (
      owner.kind === "exact_source"
      && (
        sourceLocks[0].target !== checkpointWitnesses[0].target
        || sourceLocks[0].pid !== checkpointWitnesses[0].pid
        || sourceLocks[0].token !== checkpointWitnesses[0].token
      )
    ) {
      throw new EffectRuntimeRequestError(
        "checkpoint index handoff does not match quota source admission",
      );
    }
    const handoff = owner.kind === "exact_source"
      ? [
        ...sourceLocks.map((witness) => ({...witness, borrowed: true})),
        ...checkpointWitnesses.slice(1).map((witness) => ({
          ...witness,
          borrowed: false,
        })),
      ]
      : checkpointWitnesses.map((witness) => ({...witness, borrowed: false}));
    for (const [i, witness] of handoff.entries()) {
      const claim = await claimFileMutationLock(witness.target, witness.token);
      if (!claim) break;
      claims.push({
        target: witness.target,
        token: witness.token,
        claim,
        borrowed: witness.borrowed,
      });
      const current = await mutationLockOwner(witness.target);
      if (current?.token !== witness.token || current.pid !== witness.pid) break;
      if (owner.kind === "exact_source" && i === sourceLocks.length - 1) {
        sourceClaimed = true;
      }
      if (i === handoff.length - 1) adopted = true;
    }
    if (!adopted) {
      // A runtime retry can arrive after a successful save released the locks.
      // It may only read an exact committed result, never reuse the old handoff.
      if (sourceClaimed) {
        requireCurrentQuotaAccountingOwner(owner);
        const result = replay(await admission());
        if (result) return result;
        unknown("checkpoint lock handoff expired");
      }
      for (const entry of claims.splice(0).reverse()) {
        await releaseFileMutationLockClaim(entry.claim);
      }
      return await withFileMutationLock(indexPath, async () => {
        const result = replay(await admission());
        if (result) return result;
        unknown("checkpoint lock handoff expired");
      });
    }
    requireCurrentQuotaAccountingOwner(owner);
    const readback = await admission();
    const repeated = replay(readback);
    if (repeated) return repeated;
    const recovery = requireJsonObject(readback.refresh_recovery, "refresh recovery");
    if (recovery.decision !== "supplement_checkpoint") {
      throw new EffectRuntimeRequestError(String(recovery.reason ?? "checkpoint supplement rejected"), "checkpoint_commit_rejected");
    }
    await requireShadowPrimaryWriteAllowed(root, identity.goal_id);
    const facts = requireJsonObject(request.facts, "checkpoint facts");
    const source = requireJsonObject(facts.source, "checkpoint source");
    if (resolve(String(source.state_file)) !== statePath || resolve(String(source.runtime_root)) !== resolve(root)) {
      throw new EffectRuntimeRequestError("checkpoint adapted source binding mismatch");
    }
    const expectedIndex = requireNonEmptyString(request.index_sha256, "index digest");
    const expectedState = requireNonEmptyString(request.state_sha256, "state digest");
    return await withCheckpointAuthority(root, identity.goal_id, facts, current => {
      // No await from final head read through append, including for SQLite.
      const head = hashExclusiveHistory(indexPath, "checkpoint index");
      if (head.byteLength > 0 && !head.endsWithNewline) {
        unknown("checkpoint index has an incomplete tail");
      }
      if (head.digestHex !== expectedIndex || digest(readFileSync(statePath)) !== expectedState) {
        unknown("checkpoint sources changed during lock handoff");
      }
      if (head.digestHex !== validatedIndexDigest) {
        const rescan = scanExclusiveCheckpointIndex(indexPath);
        if (rescan.digestHex !== expectedIndex) {
          unknown("checkpoint sources changed during lock handoff");
        }
      }
      let receipt: unknown = null;
      try { receipt = JSON.parse(readFileSync(receiptPath, "utf8")); }
      catch (error) { if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error; }
      const context = evaluateCheckpointReadContext({phase: "check", identity: binding,
        read_context_id: retry.checkpoint_read_context_id, receipt, facts: current});
      if (context.ok !== true) return context;
      const record = requireJsonObject(request.record, "checkpoint record");
      const row = requireJsonObject(request.index_record, "checkpoint index record");
      for (const projected of [record, row]) {
        if (canonicalAuthoritySha256(projected.settlement_identity) !== canonicalAuthoritySha256(binding) ||
            canonicalAuthoritySha256(projected.refresh_recovery) !== canonicalAuthoritySha256(recovery) ||
            jsonObject(projected.vision_checkpoint)?.satisfied !== true) {
          throw new EffectRuntimeRequestError("checkpoint projection does not match typed admission");
        }
        projected.vision_checkpoint = {...requireJsonObject(projected.vision_checkpoint, "vision checkpoint"), read_context: context};
      }
      const jsonPath = runPath(row.json_path, runsDir, ".json", identity.goal_id);
      const markdownPath = runPath(row.markdown_path, runsDir, ".md", identity.goal_id);
      try {
        writeSynced(jsonPath, JSON.stringify(record, null, 2) + "\n");
        writeSynced(markdownPath, requireNonEmptyString(request.markdown, "checkpoint Markdown"));
        appendJsonLineSync(indexPath, row);
      } catch { unknown("checkpoint append outcome is uncertain"); }
      return {ok: true, replayed: false, context, json_path: jsonPath, markdown_path: markdownPath};
    });
  } finally {
    // The effect owns the end of the handed-off critical section. Releasing the
    // markers here also handles a caller that timed out but is still alive.
    for (const entry of claims.reverse()) {
      if (adopted && !entry.borrowed) {
        await releaseFileMutationLock(entry.target, entry.token, entry.claim, true);
      }
      else await releaseFileMutationLockClaim(entry.claim);
    }
  }
}
