import { createHash } from "node:crypto";
import { constants } from "node:fs";
import { lstat, open } from "node:fs/promises";
import { dirname, isAbsolute, join, resolve } from "node:path";

import type { JsonObject } from "../effect_program.ts";
import { settlementIdentityFromPlan } from "../effect_program.ts";
import {
  EffectRuntimeConflictError,
  EffectRuntimeRequestError,
} from "../effect_runtime_errors.ts";
import {
  atomicWriteJson,
  atomicWriteText,
  claimFileMutationLock,
  mutationLockOwner,
  releaseFileMutationLock,
  releaseFileMutationLockClaim,
  withFileMutationLock,
} from "../effect_runtime_io.ts";
import { decideFirstPartyHostRuntime } from "../goals/first_party_host_runtime.ts";
import { parseExactGoalRef } from "../goals/goal_instance_identity.ts";
import { parseJsonSource, parsedSourceNumberTokens, requireNonEmptyString as requiredString,
  sourceNumberTokens, type SourceNumbers } from "../runtime_decode.ts";
import { preparedAttemptViolation } from "./turn_journal_attempt_contract.ts";
import {
  interpretTurnJournalEffect,
  journalPhaseViolation,
  parseTurnJournalGoalBinding,
  supportedJournalStatuses,
  type TurnJournalGoalBinding,
} from "./turn_journal.ts";
import { MAX_TURN_JOURNAL_BYTES } from "./turn_journal_query.ts";

const SOURCE_ADMISSION_SCHEMA_VERSION =
  "loopx_turn_journal_source_admission_v0";
const SOURCE_SESSION_PROFILE_ID = "source_session_v1";
const terminalStatuses = new Set(["committed", "stopped"]);
const statusTransitions: Readonly<Record<string, ReadonlySet<string>>> = {
  in_progress: new Set([
    "in_progress",
    "failed",
    "stopped",
    "scheduler_action_required",
    "committed",
  ]),
  failed: new Set(["failed", "in_progress"]),
  scheduler_action_required: new Set(["scheduler_action_required", "committed"]),
};
const legalPhaseAdvances = new Set(["0->2", "2->3", "3->4", "4->5", "5->7"]);

function asObject(value: unknown): JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as JsonObject)
    : {};
}

function journalEffectId(journal: JsonObject): string | null {
  const plan = asObject(journal.plan);
  const transaction = asObject(plan.transaction);
  const parsed = settlementIdentityFromPlan(transaction);
  return parsed.failure === null ? parsed.value.effect_id : null;
}

function sha256(value: string): string {
  return createHash("sha256").update(value).digest("hex");
}

function rawNumber(token: string): unknown {
  const rawJSON = (JSON as typeof JSON & {rawJSON?: (text: string) => unknown}).rawJSON;
  if (!rawJSON) throw new EffectRuntimeRequestError("Turn journal number preservation requires JSON.rawJSON", "journal_snapshot_invalid");
  return rawJSON(token);
}

function stableValue(value: unknown, numbers?: SourceNumbers): unknown {
  if (typeof value !== "object" || value === null) return value;
  const child = (key: string, item: unknown): unknown => {
    const token = numbers?.get(value)?.get(key);
    return token === undefined ? stableValue(item, numbers) : rawNumber(token);
  };
  if (Array.isArray(value)) return value.map((item, index) => child(String(index), item));
  return Object.fromEntries(
    Object.entries(value as Record<string, unknown>)
      .sort(([left], [right]) => left.localeCompare(right))
      .map(([key, item]) => [key, child(key, item)]),
  );
}

function operationId(journal: JsonObject, numbers?: SourceNumbers): string {
  return `sha256:${sha256(JSON.stringify(stableValue(journal, numbers)))}`;
}

function journalWithoutRecoveryAudit(journal: JsonObject, numbers?: SourceNumbers): JsonObject {
  const projected = { ...journal };
  const fields = numbers?.get(journal);
  if (fields) numbers?.set(projected, fields);
  delete projected.recovery_audit;
  return projected;
}

interface JournalState {
  status: string;
  completedPhases: string[];
  effectId: string;
  failedPhase: string | null;
}

interface SourceAdmission {
  registryPath: string;
  plannedGoalRef: {
    goal_id: string;
    goal_instance_id: string;
  };
  authority: unknown;
  lock: {
    target: string;
    pid: number;
    token: string;
  };
}

function conflict(message: string, code = "journal_transition_conflict"): never {
  throw new EffectRuntimeConflictError(message, code);
}

function samePrefix(left: readonly string[], right: readonly string[]): boolean {
  return left.length <= right.length && left.every((phase, index) => phase === right[index]);
}

function requireJournalState(journal: JsonObject, numbers?: SourceNumbers): JournalState {
  if (journal.schema_version !== "loopx_turn_journal_v0") {
    throw new EffectRuntimeRequestError(
      "Turn journal has an unsupported schema",
      "journal_snapshot_invalid",
    );
  }
  const plan = asObject(journal.plan);
  // These are the caller's declared scope values, not evidence of permission;
  // interpretation below independently validates the versioned source.
  const envelope = plan.schema_version === "loopx_turn_plan_v1"
    ? asObject(asObject(plan.work_contract).agent_identity) : asObject(plan.turn_envelope);
  const goalId = typeof journal.goal_id === "string" ? journal.goal_id : "";
  const agentId = typeof envelope.agent_id === "string" ? envelope.agent_id : "";
  const turnKey = typeof journal.turn_key === "string" ? journal.turn_key : "";
  const effect = interpretTurnJournalEffect({
    schema_version: "loopx_turn_journal_interpretation_request_v0",
    journal,
    goal_id: goalId,
    agent_id: agentId,
    turn_key: turnKey,
    source_number_tokens: parsedSourceNumberTokens(journal, numbers),
  });
  const context = effect.request.context;
  const effectId = journalEffectId(journal);
  const attemptViolation = preparedAttemptViolation(journal, {
    status: context.journal_status,
    completedPhases: context.completed_phases,
    effectId: effectId ?? "",
  });
  if (attemptViolation) conflict(attemptViolation.message);
  const receipt = asObject(journal.receipt);
  const failedPhase = typeof receipt.failed_phase === "string" ? receipt.failed_phase : null;
  const statusViolation = journalPhaseViolation(context.journal_status, context.completed_phases, failedPhase);
  if (statusViolation !== null) conflict(statusViolation);

  if (!context.journal_consistent || !effectId) {
    throw new EffectRuntimeRequestError(
      `Turn journal snapshot is inconsistent: ${context.violations.join(", ")}`,
      "journal_snapshot_invalid",
    );
  }
  if (journal.recovery_audit !== undefined && context.last_recovery === null) {
    throw new EffectRuntimeRequestError(
      "Turn journal carries a malformed recovery audit",
      "journal_snapshot_invalid",
    );
  }
  const status = context.journal_status;
  const completedPhases = [...context.completed_phases];
  if (!supportedJournalStatuses.has(status)) {
    throw new EffectRuntimeRequestError(
      "Turn journal status is unsupported",
      "journal_snapshot_invalid",
    );
  }
  const state = { status, completedPhases, effectId, failedPhase };
  return state;
}

function sameGoalRef(
  left: SourceAdmission["plannedGoalRef"],
  right: SourceAdmission["plannedGoalRef"],
): boolean {
  return left.goal_id === right.goal_id
    && left.goal_instance_id === right.goal_instance_id;
}

function sourceGuardTarget(registryPath: string, goalId: string): string {
  return join(
    dirname(registryPath),
    ".loopx",
    "lifecycle",
    "goal-instance",
    "guards",
    `${sha256(goalId)}.guard`,
  );
}

function requireSourceAdmission(
  value: unknown,
  binding: Extract<TurnJournalGoalBinding, { kind: "exact" }>,
): SourceAdmission {
  const admission = asObject(value);
  if (
    admission.schema_version !== SOURCE_ADMISSION_SCHEMA_VERSION
    || admission.profile_id !== SOURCE_SESSION_PROFILE_ID
  ) {
    throw new EffectRuntimeRequestError(
      "Turn journal source admission is malformed",
      "journal_source_admission_invalid",
    );
  }
  const registryPath = requiredString(
    admission.registry_path,
    "source admission registry_path",
  );
  if (!isAbsolute(registryPath) || resolve(registryPath) !== registryPath) {
    throw new EffectRuntimeRequestError(
      "Turn journal source admission registry path must be absolute and normalized",
      "journal_source_admission_invalid",
    );
  }
  const planned = parseExactGoalRef(admission.planned_goal_ref);
  if (planned.kind === "invalid") {
    throw new EffectRuntimeRequestError(
      "Turn journal source admission has an invalid planned GoalRef",
      "journal_source_admission_invalid",
    );
  }
  const plannedGoalRef = {
    goal_id: planned.value.goalId.value,
    goal_instance_id: planned.value.goalInstanceId.value,
  };
  if (!sameGoalRef(plannedGoalRef, binding.goal_ref)) {
    throw new EffectRuntimeRequestError(
      "Turn journal source admission does not match the journal GoalRef",
      "journal_source_admission_invalid",
    );
  }
  const lock = asObject(admission.lock);
  const target = requiredString(lock.target, "source admission lock target");
  const expectedTarget = sourceGuardTarget(registryPath, plannedGoalRef.goal_id);
  if (
    !isAbsolute(target)
    || resolve(target) !== target
    || target !== expectedTarget
  ) {
    throw new EffectRuntimeRequestError(
      "Turn journal source admission lock target mismatch",
      "journal_source_admission_invalid",
    );
  }
  if (
    typeof lock.pid !== "number"
    || !Number.isSafeInteger(lock.pid)
    || lock.pid <= 0
  ) {
    throw new EffectRuntimeRequestError(
      "Turn journal source admission lock owner is invalid",
      "journal_source_admission_invalid",
    );
  }
  return {
    registryPath,
    plannedGoalRef,
    authority: admission.authority,
    lock: {
      target,
      pid: lock.pid,
      token: requiredString(lock.token, "source admission lock token"),
    },
  };
}

function requireNativeRoleCallTransition(
  previousObservation: JsonObject, nextObservation: JsonObject, previous: JournalState, next: JournalState,
): void {
  const before = asObject(previousObservation.native_calls);
  const after = asObject(nextObservation.native_calls);
  for (const role of ["controller", "worker"]) {
    const prior = asObject(before[role]), incoming = asObject(after[role]);
    const sameDispatch = prior.sequence === incoming.sequence && prior.input_sha256 === incoming.input_sha256
      && prior.receipt_correction === incoming.receipt_correction;
    if (sameDispatch && prior.returned === incoming.returned) continue;
    if (previous.status !== "in_progress" || next.status !== "in_progress"
        || previous.completedPhases.length !== 0 || next.completedPhases.length !== 0) {
      conflict("Native role calls can only advance before the original Host result");
    }
    const recordedReturn = sameDispatch && prior.returned === false && incoming.returned === true;
    const newCall = incoming.returned === false && (prior.sequence === undefined
      ? incoming.sequence === 1
      : typeof prior.sequence === "number" && prior.returned === true && incoming.sequence === prior.sequence + 1);
    if (!recordedReturn && !newCall) conflict("Native role call cannot replace or skip the original dispatch");
    if (newCall && !(role === "controller" && incoming.sequence === 1)
      && asObject(before[role === "controller" ? "worker" : "controller"]).returned !== true) {
      conflict("Native role calls require the previous role's durable return");
    }
  }
}

function requireJournalTransition(
  existing: JsonObject,
  incoming: JsonObject,
  previous: JournalState,
  next: JournalState,
  previousNumbers?: SourceNumbers,
  nextNumbers?: SourceNumbers,
): void {
  if (operationId(asObject(existing.plan), previousNumbers) !== operationId(asObject(incoming.plan), nextNumbers)) {
    conflict("Turn journal transaction plan is immutable", "journal_plan_conflict");
  }
  const previousObservation = asObject(existing.codex_role_observation);
  const nextObservation = asObject(incoming.codex_role_observation);
  requireNativeRoleCallTransition(previousObservation, nextObservation, previous, next);
  const previousRoles = asObject(previousObservation.sessions);
  const nextRoles = asObject(nextObservation.sessions);
  if (Object.entries(previousRoles).some(([role, id]) => nextRoles[role] !== id)) {
    conflict("Original native role session observations are immutable");
  }
  if (Object.hasOwn(previousObservation, "token_usage")) {
    if (operationId(previousObservation, previousNumbers) !== operationId(nextObservation, nextNumbers)) {
      conflict("Final native role usage and session observations are immutable");
    }
  } else if (Object.hasOwn(nextObservation, "token_usage")
    && (previous.status !== "in_progress" || next.status !== "in_progress"
      || previous.completedPhases.length !== 0 || next.completedPhases.length !== 0)) {
    conflict("Native role usage can only be captured before the original Host result");
  }
  const controllerDeliveryChanged = previousObservation.controller_input_sha256 !== nextObservation.controller_input_sha256;
  if (controllerDeliveryChanged
    && (typeof nextObservation.controller_input_sha256 !== "string" || !previousRoles.worker
      || previous.status !== "in_progress" || next.status !== "in_progress"
      || previous.completedPhases.length !== 0 || next.completedPhases.length !== 0)) {
    conflict("Controller delivery can only advance before the original Host finishes");
  }
  const workerDeliveryChanged = previousObservation.worker_input_sha256 !== nextObservation.worker_input_sha256;
  if ((workerDeliveryChanged && (!controllerDeliveryChanged || typeof nextObservation.worker_input_sha256 !== "string"))
    || (controllerDeliveryChanged && !workerDeliveryChanged && Object.hasOwn(previousObservation, "worker_input_sha256"))) {
    conflict("Controller and Worker delivery digests must advance together");
  }
  if (terminalStatuses.has(previous.status)) {
    const auditOnly =
      previous.status === next.status &&
      operationId(journalWithoutRecoveryAudit(existing, previousNumbers), previousNumbers) ===
        operationId(journalWithoutRecoveryAudit(incoming, nextNumbers), nextNumbers);
    if (auditOnly) return;
    conflict("Terminal Turn journal tombstones are immutable");
  }
  if (!statusTransitions[previous.status]?.has(next.status)) {
    conflict(`Illegal Turn journal status transition ${previous.status}->${next.status}`);
  }
  if (
    previous.status === next.status &&
    ["failed", "scheduler_action_required"].includes(previous.status) &&
    operationId(journalWithoutRecoveryAudit(existing, previousNumbers), previousNumbers) !==
      operationId(journalWithoutRecoveryAudit(incoming, nextNumbers), nextNumbers)
  ) {
    conflict("Settled Turn journal state only permits recovery-audit completion");
  }
  const validationRetryRewind =
    previous.status === "failed" &&
    next.status === "in_progress" &&
    previous.failedPhase === "validation" &&
    samePrefix(next.completedPhases, previous.completedPhases);
  if (
    !samePrefix(previous.completedPhases, next.completedPhases) &&
    !validationRetryRewind
  ) {
    conflict("Turn journal completed phases cannot regress or fork");
  }
  const phaseAdvance = `${previous.completedPhases.length}->${next.completedPhases.length}`;
  if (
    next.completedPhases.length > previous.completedPhases.length &&
    !legalPhaseAdvances.has(phaseAdvance)
  ) {
    conflict("Turn journal transition cannot skip transaction checkpoints");
  }
}

function prepareCheckpoint(params: JsonObject) {
  const path = requiredString(params.path, "path");
  if (!isAbsolute(path)) {
    throw new EffectRuntimeRequestError("Turn journal path must be absolute");
  }
  const source = asObject(params.journal);
  const tokens = sourceNumberTokens(source, params.source_number_tokens);
  let originalJson: string | null = null;
  if (tokens.length) {
    const numbers = new WeakMap<object, Map<string, string>>();
    for (const {path, token} of tokens) {
      let parent: Record<string | number, unknown> = source;
      for (const key of path.slice(0, -1)) parent = parent[key] as typeof parent;
      const fields = numbers.get(parent) ?? new Map<string, string>();
      fields.set(String(path.at(-1)), token);
      numbers.set(parent, fields);
    }
    originalJson = JSON.stringify(source, function (key, value: unknown) {
      const token = numbers.get(this)?.get(key);
      return token === undefined ? value : rawNumber(token);
    }, 2);
  }
  // Validate and publish the same isolated snapshot when source spellings are
  // supplied. Native objects without metadata retain their historical path.
  const parsed = originalJson === null ? null : parseJsonSource(originalJson);
  const journal = parsed === null ? source : asObject(parsed.value);
  const numbers = parsed?.numbers;
  const goalBinding = parseTurnJournalGoalBinding(journal);
  if (goalBinding.kind === "invalid") {
    throw new EffectRuntimeRequestError(
      `Turn journal GoalRef binding is invalid: ${goalBinding.violation}`,
      "journal_snapshot_invalid",
    );
  }
  const incomingState = requireJournalState(journal, numbers);
  const expectedEffectId = typeof params.expected_effect_id === "string"
    ? params.expected_effect_id.trim()
    : "";
  const incomingEffectId = incomingState.effectId;
  if (expectedEffectId && incomingEffectId !== expectedEffectId) {
    throw new EffectRuntimeRequestError(
      "Turn journal does not carry the expected settlement effect",
    );
  }
  const incomingOperationId = operationId(journal, numbers);
  return {path, journal, numbers, originalJson, goalBinding, incomingState, incomingEffectId, incomingOperationId};
}

// An acknowledgement can be lost after publication. Match the entire
// checkpoint, including source number tokens, not just the shared Turn key.
function replayReceipt(effectId: string, operationId: string): JsonObject {
  return {ok: true, appended: false, replayed: true, effect_id: effectId, operation_id: operationId};
}

const JOURNAL_UTF8 = new TextDecoder("utf-8", { fatal: true });

async function readRegularTurnJournal(path: string): Promise<string | null> {
  let entry;
  try {
    entry = await lstat(path);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return null;
    throw error;
  }
  if (entry.isSymbolicLink() || !entry.isFile()) {
    conflict("Turn journal snapshot must be a regular file", "journal_snapshot_invalid");
  }
  if (entry.size > MAX_TURN_JOURNAL_BYTES) {
    conflict("Turn journal snapshot exceeds maximum supported size", "journal_snapshot_invalid");
  }
  let handle;
  try {
    handle = await open(
      path,
      constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0),
    );
  } catch (error) {
    const code = (error as NodeJS.ErrnoException).code;
    if (code === "ENOENT") return null;
    if (code === "ELOOP") {
      conflict("Turn journal snapshot must not be a symlink", "journal_snapshot_invalid");
    }
    throw error;
  }
  try {
    const info = await handle.stat();
    if (!info.isFile()) {
      conflict("Turn journal snapshot must be a regular file", "journal_snapshot_invalid");
    }
    if (info.size > MAX_TURN_JOURNAL_BYTES) {
      conflict("Turn journal snapshot exceeds maximum supported size", "journal_snapshot_invalid");
    }
    const raw = await handle.readFile();
    if (raw.length > MAX_TURN_JOURNAL_BYTES) {
      conflict("Turn journal snapshot exceeds maximum supported size", "journal_snapshot_invalid");
    }
    return JOURNAL_UTF8.decode(raw);
  } finally {
    await handle.close();
  }
}

export async function confirmTurnJournal(params: JsonObject): Promise<JsonObject> {
  const {path, goalBinding, incomingOperationId, incomingEffectId} = prepareCheckpoint(params);
  if (goalBinding.kind !== "legacy" || params.source_admission !== undefined) {
    throw new EffectRuntimeRequestError("An admitted GoalRef requires its original recovery path");
  }
  return await withFileMutationLock(path, async () => {
    const encoded = await readRegularTurnJournal(path);
    if (encoded === null) {
      conflict("The requested Turn checkpoint does not exist");
    }
    const prior = parseJsonSource(encoded);
    if (operationId(asObject(prior.value), prior.numbers) !== incomingOperationId) {
      conflict("The requested Turn checkpoint is not the current snapshot");
    }
    return replayReceipt(incomingEffectId, incomingOperationId);
  });
}

export async function commitTurnJournal(params: JsonObject): Promise<JsonObject> {
  const {path, journal, numbers, originalJson, goalBinding, incomingState, incomingEffectId,
    incomingOperationId} = prepareCheckpoint(params);
  const commit = async (): Promise<JsonObject> =>
    await withFileMutationLock(path, async () => {
      let existing: JsonObject | null = null;
      const encoded = await readRegularTurnJournal(path);
      if (encoded !== null) {
        const previous = parseJsonSource(encoded);
        existing = asObject(previous.value);
        const existingState = requireJournalState(existing, previous.numbers);
        const existingEffectId = existingState.effectId;
        if (
          existingEffectId &&
          existingEffectId !== incomingEffectId
        ) {
          throw new EffectRuntimeConflictError(
            "Turn journal belongs to another settlement effect",
            "journal_effect_conflict",
          );
        }
        if (operationId(existing, previous.numbers) === incomingOperationId) {
          return replayReceipt(incomingEffectId, incomingOperationId);
        }
        requireJournalTransition(existing, journal, existingState, incomingState, previous.numbers, numbers);
      }
      if (existing === null && (
        incomingState.status !== "in_progress" ||
        incomingState.completedPhases.length !== 0 ||
        Object.hasOwn(asObject(journal.codex_role_observation), "native_calls")
      )) {
        conflict("A new Turn journal must begin in progress with no completed phases");
      }
      if (originalJson === null) await atomicWriteJson(path, journal);
      else await atomicWriteText(path, `${originalJson}\n`);
      return {
        ok: true,
        appended: true,
        replayed: false,
        effect_id: incomingEffectId,
        operation_id: incomingOperationId,
      };
    });
  if (goalBinding.kind === "legacy") {
    if (params.source_admission !== undefined) {
      throw new EffectRuntimeRequestError(
        "Legacy Turn journals cannot carry source admission",
        "journal_source_admission_invalid",
      );
    }
    return await commit();
  }
  if (params.source_admission === undefined) {
    throw new EffectRuntimeRequestError(
      "Exact GoalRef Turn journals require source admission",
      "journal_source_admission_required",
    );
  }
  const admission = requireSourceAdmission(
    params.source_admission,
    goalBinding,
  );
  const claim = await claimFileMutationLock(
    admission.lock.target,
    admission.lock.token,
  );
  if (!claim) {
    conflict(
      "Turn journal source admission lock handoff expired",
      "journal_source_admission_expired",
    );
  }
  let adopted = false;
  try {
    const owner = await mutationLockOwner(admission.lock.target);
    if (
      owner?.pid !== admission.lock.pid
      || owner.token !== admission.lock.token
    ) {
      conflict(
        "Turn journal source admission lock owner changed",
        "journal_source_admission_expired",
      );
    }
    adopted = true;
    const decision = decideFirstPartyHostRuntime({
      profile_id: SOURCE_SESSION_PROFILE_ID,
      operation: "require_current",
      planned_goal_ref: admission.plannedGoalRef,
      authority: admission.authority,
    });
    if (decision.kind === "reject") {
      conflict(
        `Turn journal source admission rejected: ${decision.code}`,
        decision.code,
      );
    }
    if (decision.kind !== "resume") {
      throw new EffectRuntimeRequestError(
        "Turn journal source admission did not resume the exact GoalRef",
        "journal_source_admission_invalid",
      );
    }
    return await commit();
  } finally {
    if (adopted) {
      await releaseFileMutationLock(
        admission.lock.target,
        admission.lock.token,
        claim,
        true,
      );
    } else {
      await releaseFileMutationLockClaim(claim);
    }
  }
}
