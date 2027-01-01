/** Settlement-addressed File journal readback; observations never grant execution. */
import { createHash } from "node:crypto";
import { closeSync, constants, fstatSync, openSync, readFileSync } from "node:fs";
import { open, readdir } from "node:fs/promises";
import { isAbsolute, join } from "node:path";

import { ENVELOPED_SHA256_PATTERN } from "../content_digest.ts";

import {
  settlementIdentityFromPlan,
  settlementIdentityPayload,
  SETTLEMENT_IDENTITY_SCHEMA_VERSION,
  SCOPED_SETTLEMENT_IDENTITY_SCHEMA_VERSION,
  type BoundSettlementIdentity,
  type JsonObject,
} from "../effect_program.ts";
import { EffectRuntimeConflictError, EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { stripPythonWhitespace } from "../coordination/todo_agents.ts";
import { turnPlanWorkSource } from "../quota/turn_envelope.ts";
import {
  parseExactGoalRef,
  type ExactGoalRef,
} from "../goals/goal_instance_identity.ts";
import { jsonObject, parseJsonSource, parsedSourceNumberTokens, requireJsonObject, sourceNumberTokens,
  requireNonEmptyString, type SourceNumbers } from "../runtime_decode.ts";
import {
  interpretTurnJournal,
  parseTurnJournalGoalBinding,
} from "./turn_journal.ts";

interface JournalEvidence {
  turn_key: string;
  observed_capabilities: string[] | null;
  stopped: boolean;
  requiresOriginalTurn: boolean;
}

function decodeIdentity(value: unknown): BoundSettlementIdentity {
  const identity = requireJsonObject(value, "settlement_identity");
  if (![SETTLEMENT_IDENTITY_SCHEMA_VERSION, SCOPED_SETTLEMENT_IDENTITY_SCHEMA_VERSION].includes(String(identity.schema_version))) {
    throw new EffectRuntimeRequestError("Turn journal query requires a versioned settlement identity");
  }
  const parsed = settlementIdentityFromPlan({ settlement_plan: { identity } });
  if (parsed.failure !== null) throw new EffectRuntimeRequestError(parsed.failure.reason);
  return parsed.value;
}

function decodeGoalRef(value: unknown): ExactGoalRef {
  const parsed = parseExactGoalRef(value);
  if (parsed.kind === "invalid") {
    throw new EffectRuntimeRequestError(
      `Turn journal query requires an exact GoalRef: ${parsed.issue}`,
    );
  }
  return parsed.value;
}

function journalConflict(message: string): never {
  throw new EffectRuntimeConflictError(message, "journal_readback_conflict");
}

function observedCapabilities(envelope: JsonObject): string[] {
  const observed = new Set<string>();
  function append(value: unknown): void {
    if (!Array.isArray(value)) return;
    for (const item of value) {
      // Historical declarations are string lists. Never coerce an object or
      // boolean into capability evidence. Match Python str.strip for strings.
      if (typeof item !== "string") continue;
      const capability = stripPythonWhitespace(item);
      if (capability) observed.add(capability);
    }
  }
  append(jsonObject(envelope.boundary)?.available_capabilities);
  const gate = jsonObject(envelope.capability_gate);
  if (gate && (gate.missing_capabilities == null ||
      (Array.isArray(gate.missing_capabilities) && gate.missing_capabilities.length === 0))) {
    append(gate.required_capabilities);
  }
  return [...observed];
}

// A lost Host acknowledgement may retain the wake address before the caller
// has seen the selected Todo or replan. Its only permitted result is a locator
// for the original journal. Settlement and capability reads remain fully bound.
type JournalAddress = Pick<BoundSettlementIdentity, "goal_id" | "agent_id" | "turn_instance_id">;

function journalSelectors(transaction: JsonObject | null) {
  const rawIdentity = jsonObject(jsonObject(transaction?.settlement_plan)?.identity);
  const instances = [transaction?.turn_instance_id, rawIdentity?.turn_instance_id]
    .filter((id): id is string => typeof id === "string");
  if (!instances.some(id => id.trim())) {
    journalConflict("Turn journal history has no recovery address; reconcile it before retrying");
  }
  const effect = rawIdentity?.effect_id;
  return { instances, effect: typeof effect === "string" ? effect : null };
}

function addressedBy(selectors: ReturnType<typeof journalSelectors>, expected: JournalAddress | BoundSettlementIdentity) {
  return selectors.instances.includes(expected.turn_instance_id) ||
    ("effect_id" in expected && selectors.effect === expected.effect_id);
}

// Share only decoded routing strings across scans. Every lookup still enumerates
// the directory and reads each file. Neither a path nor a timestamp proves absence.
type Selectors = ReturnType<typeof journalSelectors>;
const selectorsByDigest = new Map<string, Selectors>();
// Preserve the old maximum string budget (2048 entries × 2048 code units).
// Charge a minimum per entry so even short addresses have a hard count bound.
function selectorCost({instances, effect}: Selectors): number {
  return Math.max(512, (effect?.length ?? 0) + instances.reduce((sum, id) => sum + id.length, 0));
}
let remainingUnits = 2048 * 2048;

function candidateSource(
  bytes: Buffer, identities: (JournalAddress | BoundSettlementIdentity)[], prior: typeof selectorsByDigest,
): string | null {
  const digest = createHash("sha256").update(bytes).digest("hex");
  let selectors = selectorsByDigest.get(digest) ?? prior.get(digest);
  const decode = () => new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  let source: string | undefined;
  if (!selectors) {
    source = decode();
    const journal = jsonObject(JSON.parse(source));
    selectors = journalSelectors(jsonObject(jsonObject(journal?.plan)?.transaction));
    if (selectors.instances.every(id => id.length <= 512) && (selectors.effect?.length ?? 0) <= 1024) {
      remainingUnits -= selectorCost(selectors);
      while (remainingUnits < 0) {
        const [oldest, previous] = selectorsByDigest.entries().next().value!;
        selectorsByDigest.delete(oldest);
        remainingUnits += selectorCost(previous);
      }
      selectorsByDigest.set(digest, selectors);
    }
  }
  // A hit only selects bytes for full validation, including original numeric tokens.
  return identities.some(item => addressedBy(selectors, item)) ? source ?? decode() : null;
}

function evidenceForJournal(
  value: unknown,
  turnKey: string,
  expected: JournalAddress | BoundSettlementIdentity,
  expectedGoalRef: ExactGoalRef | null,
  numbers: SourceNumbers,
  checkLegacyBinding = false,
): JournalEvidence | null {
  const journal = jsonObject(value);
  const plan = jsonObject(journal?.plan);
  const transaction = jsonObject(plan?.transaction);
  if (!addressedBy(journalSelectors(transaction), expected)) return null;
  const settlement = "effect_id" in expected ? expected : null;
  if (journal?.schema_version !== "loopx_turn_journal_v0" || !transaction) {
    journalConflict("Turn journal history has an unsupported snapshot; reconcile it before retrying");
  }
  const parsed = settlementIdentityFromPlan(transaction);
  if (parsed.failure !== null) {
    journalConflict(`Turn journal settlement identity is invalid: ${parsed.failure.reason}`);
  }
  const actual = parsed.value;
  const goalBinding = parseTurnJournalGoalBinding(journal);
  if (goalBinding.kind === "invalid") {
    journalConflict(`Turn journal GoalRef binding is invalid: ${goalBinding.violation}`);
  }
  if (expectedGoalRef !== null) {
    if (goalBinding.kind === "legacy") return null;
    if (
      goalBinding.goal_ref.goal_id !== expectedGoalRef.goalId.value
      || goalBinding.goal_ref.goal_instance_id !==
        expectedGoalRef.goalInstanceId.value
    ) return null;
  } else if (checkLegacyBinding && goalBinding.kind !== "legacy") return null;
  const inspection = interpretTurnJournal({
    schema_version: "loopx_turn_journal_interpretation_request_v0",
    journal, goal_id: actual.goal_id, agent_id: actual.agent_id, turn_key: turnKey,
    source_number_tokens: parsedSourceNumberTokens(journal, numbers),
  });
  if (!inspection.journal_consistent) {
    journalConflict(`Turn journal history is inconsistent: ${inspection.violations.join(", ")}`);
  }
  // Interpret against the recorded owner first. Contradictory owner or
  // instance fields must not turn an addressed snapshot into absence.
  if (actual.goal_id !== expected.goal_id || actual.agent_id !== expected.agent_id ||
      actual.turn_instance_id !== expected.turn_instance_id) return null;
  if (settlement !== null && (actual.binding_kind !== settlement.binding_kind ||
      actual.binding_id !== settlement.binding_id || actual.effect_id !== settlement.effect_id)) return null;
  return {
    turn_key: turnKey,
    requiresOriginalTurn: inspection.recovery_decision.reason === "host_outcome_unknown" ||
      (inspection.recovery_decision.action === "continue" && !inspection.recovery_decision.reinvoke_host),
    stopped: inspection.replay_legal && inspection.journal_status === "stopped" &&
      inspection.recorded_effects.state_written === false && inspection.recorded_effects.quota_spent === false,
    observed_capabilities: inspection.replay_legal
      ? observedCapabilities(turnPlanWorkSource(plan ?? {}, sourceNumberTokens(journal,
        parsedSourceNumberTokens(journal, numbers)).filter(({path}) => path[0] === "plan" && path[1] === "work_contract")
        .map(({path, token}) => [path.slice(2), token])).work) : null,
  };
}

/** Read and validate the one journal named by a dispatch receipt. */
export function readDispatchJournalEvidence(
  runtimeRoot: string, turnKey: string, identity: BoundSettlementIdentity,
  goalRefValue: unknown,
): JournalEvidence | null {
  return readBoundJournal(runtimeRoot, turnKey, identity, goalRefValue)?.evidence ?? null;
}

export function readCommittedHostResult(
  runtimeRoot: string, turnKey: string, identity: BoundSettlementIdentity, goalRef: unknown,
): JsonObject | null {
  const journal = readBoundJournal(runtimeRoot, turnKey, identity, goalRef)?.journal;
  if (journal?.status !== "committed" || jsonObject(journal.receipt)?.settlement_effect_id !== identity.effect_id ||
      jsonObject(journal.task_validation)?.status !== "passed") return null;
  return jsonObject(journal.host_result);
}

function readBoundJournal(
  runtimeRoot: string, turnKey: string, identity: BoundSettlementIdentity, goalRefValue: unknown,
) {
  const digest = ENVELOPED_SHA256_PATTERN.test(turnKey) ? turnKey.slice(7) : null;
  if (!digest || !isAbsolute(runtimeRoot) || runtimeRoot.includes("\0") ||
      [".", ".."].includes(identity.goal_id) || /[/\\\0]/u.test(identity.goal_id)) return null;
  try {
    const goalRef = goalRefValue === undefined ? null : decodeGoalRef(goalRefValue);
    const path = join(runtimeRoot, "goals", identity.goal_id, "turns", `${digest}.json`);
    const handle = openSync(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    try {
      if (!fstatSync(handle).isFile()) return null;
      const parsed = parseJsonSource(new TextDecoder("utf-8", {fatal: true}).decode(readFileSync(handle)));
      const evidence = evidenceForJournal(parsed.value, turnKey, identity, goalRef, parsed.numbers, true);
      return evidence ? {evidence, journal: jsonObject(parsed.value)} : null;
    } finally {
      closeSync(handle);
    }
  } catch {
    return null;
  }
}

async function queryTurnJournals(
  runtimeRootValue: unknown,
  identities: (JournalAddress | BoundSettlementIdentity)[],
  goalRef: ExactGoalRef | null,
): Promise<(JournalEvidence | null)[]> {
  const identity = identities[0];
  if (!identity || identities.some(item => item.goal_id !== identity.goal_id)) {
    throw new EffectRuntimeRequestError("Turn journal query requires one Goal");
  }
  const matches: (JournalEvidence | null)[] = identities.map(() => null);
  const runtimeRoot = requireNonEmptyString(runtimeRootValue, "runtime_root");
  if (!isAbsolute(runtimeRoot) || runtimeRoot.includes("\0")) {
    throw new EffectRuntimeRequestError("Turn journal runtime_root must be an absolute path");
  }
  if ([".", ".."].includes(identity.goal_id) || /[/\\\0]/u.test(identity.goal_id)) {
    throw new EffectRuntimeRequestError("Turn journal goal_id must be a single path segment");
  }
  const directory = join(runtimeRoot, "goals", identity.goal_id, "turns");
  let entries;
  try {
    entries = await readdir(directory, { withFileTypes: true });
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return matches;
    throw error;
  }
  // A scan longer than the cache otherwise evicts every next hit in directory order.
  // Keep only references to the bounded address entries, never bytes or lookup results.
  const prior = new Map(selectorsByDigest);
  const bufferLimit = 4 * 1024 * 1024;
  let scratch: Buffer | undefined;
  for (const entry of entries.sort((a, b) => a.name < b.name ? -1 : a.name > b.name ? 1 : 0)) {
    if (!/^[a-f0-9]{64}\.json$/u.test(entry.name)) continue;
    if (!entry.isFile()) journalConflict("Turn journal history contains a non-regular snapshot; reconcile it before retrying");
    let parsed: ReturnType<typeof parseJsonSource>;
    // Journals are atomic-replace files. Read one complete version without
    // creating reader lock files; do not follow a replaced symlink. This is
    // not a snapshot of the directory or proof of provider-side absence.
    const handle = await open(join(directory, entry.name), constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    try {
      const info = await handle.stat();
      if (!info.isFile()) journalConflict("Turn journal snapshot is not a regular file");
      // Reuse one bounded buffer per scan. The extra byte detects growth.
      // A short positional read leaves readFile's cursor at the start.
      let bytes: Buffer | undefined;
      if (info.size < bufferLimit) {
        if (!scratch || scratch.length <= info.size) {
          scratch = Buffer.alloc(Math.min(bufferLimit, Math.max(65536, 2 * info.size + 1)));
        }
        const { bytesRead } = await handle.read(scratch, 0, info.size + 1, 0);
        if (bytesRead === info.size) bytes = scratch.subarray(0, bytesRead);
      }
      try {
        const source = candidateSource(bytes ?? await handle.readFile(), identities, prior);
        if (source === null) continue;
        parsed = parseJsonSource(source);
      } catch (error) {
        if (error instanceof SyntaxError || error instanceof TypeError) journalConflict("Turn journal history is unreadable; reconcile it before retrying");
        throw error;
      }
    } finally {
      await handle.close();
    }
    const key = `sha256:${entry.name.slice(0, -5)}`;
    for (const [index, item] of identities.entries()) {
      const evidence = evidenceForJournal(parsed.value, key, item, goalRef, parsed.numbers);
      if (evidence === null) continue;
      if (matches[index] !== null) journalConflict("LoopX Turn settlement identity matched multiple journals");
      matches[index] = evidence;
    }
  }
  return matches;
}

/** Locate the attempted and retained wake and their replans in one scan.
 * Ambiguity or unreadable history invalidates the entire observation. */
export async function findTurnJournalsByInstance(params: JsonObject): Promise<{
  instances: { turn_instance_id: string; turn_key: string | null }[];
}> {
  if ("receipt_todo_id" in params || "receipt_goal_ref" in params || "turn_instance_id" in params) {
    throw new EffectRuntimeRequestError("Receipt and individual lookups require the single Turn query");
  }
  const ids = params.turn_instance_ids;
  if (!Array.isArray(ids) || ids.length < 1 || ids.length > 4) {
    throw new EffectRuntimeRequestError("Expected one to four Turn instances");
  }
  const goal_id = requireNonEmptyString(params.goal_id, "goal_id");
  const agent_id = requireNonEmptyString(params.agent_id, "agent_id");
  const addresses = ids.map(id => ({
    goal_id, agent_id, turn_instance_id: requireNonEmptyString(id, "turn_instance_id"),
  }));
  if (new Set(addresses.map(item => item.turn_instance_id)).size !== addresses.length) {
    throw new EffectRuntimeRequestError("Turn instances must be distinct");
  }
  const matches = await queryTurnJournals(params.runtime_root, addresses, null);
  return { instances: addresses.map(({ turn_instance_id }, i) => ({
    turn_instance_id, turn_key: matches[i]?.turn_key ?? null,
  })) };
}

export async function findTurnJournalBySettlement(params: JsonObject): Promise<{ turn_key: string | null }> {
  const identity = decodeIdentity(settlementIdentityPayload({
    goal_id: requireNonEmptyString(params.goal_id, "goal_id"),
    agent_id: requireNonEmptyString(params.agent_id, "agent_id"),
    todo_id: params.todo_id == null ? null : requireNonEmptyString(params.todo_id, "todo_id"),
    request_subject: params.request_subject as import("../effect_program.ts").ExecutionRequestSubject | undefined,
    work_lane_obligation_id: params.work_lane_obligation_id == null
      ? undefined
      : requireNonEmptyString(params.work_lane_obligation_id, "work_lane_obligation_id"),
    turn_instance_id: requireNonEmptyString(params.turn_instance_id, "turn_instance_id"),
  }));
  const [evidence] = await queryTurnJournals(params.runtime_root, [identity], null);
  return { turn_key: evidence?.turn_key ?? null };
}

export async function findTurnJournalByInstance(params: JsonObject): Promise<{ turn_key: string | null }> {
  const address = {
    goal_id: requireNonEmptyString(params.goal_id, "goal_id"),
    agent_id: requireNonEmptyString(params.agent_id, "agent_id"),
    turn_instance_id: requireNonEmptyString(params.turn_instance_id, "turn_instance_id"),
  };
  const runtimeRoot = requireNonEmptyString(params.runtime_root, "runtime_root");
  const [evidence] = await queryTurnJournals(runtimeRoot, [address], null);
  if (evidence && params.receipt_todo_id !== undefined) {
    // Keep the same uniqueness rule as --resume-turn-instance-id, then
    // confirm the one surviving journal against the receipt's full binding.
    const identity = decodeIdentity(settlementIdentityPayload({
      ...address, todo_id: requireNonEmptyString(params.receipt_todo_id, "receipt_todo_id"),
    }));
    const original = readDispatchJournalEvidence(runtimeRoot, evidence.turn_key, identity, params.receipt_goal_ref);
    return { turn_key: original?.turn_key ?? null };
  }
  return { turn_key: evidence?.turn_key ?? null };
}

export async function readTurnJournalCapabilities(params: JsonObject): Promise<{ observed_capabilities: string[] | null }> {
  const identity = decodeIdentity(params.settlement_identity);
  const goalRef = Object.hasOwn(params, "goal_ref")
    ? decodeGoalRef(params.goal_ref)
    : null;
  if (goalRef !== null && goalRef.goalId.value !== identity.goal_id) {
    throw new EffectRuntimeRequestError(
      "Turn journal query GoalRef conflicts with its settlement identity",
    );
  }
  const [evidence] = await queryTurnJournals(params.runtime_root, [identity], goalRef);
  return { observed_capabilities: evidence?.observed_capabilities ?? null };
}
