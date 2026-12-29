/**
 * Which prior host Turn still owes its closeout.
 *
 * Two readers ask that question over one settlement snapshot: the guard's
 * prior-Turn closeout preflight, which turns the answer into a recovery
 * obligation, and the settlement readback, which has to name the owed Turn when
 * the current Turn's guard could not bind because of it. Candidate selection
 * and the missing-receipt rule live here so both readers name the same Turn.
 */
import { settlementIdentity, type JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { jsonObject } from "../runtime_decode.ts";
import {quotaOwnerOwnsProjection, type QuotaProjectionScope} from "./source_admission.ts";
import { readDispatchJournalEvidence } from "../turn_driver/turn_journal_query.ts";
import {
  admitsAutonomousReplan,
  heartbeatReceiptBinding,
  heartbeatReceiptDetails,
  heartbeatReceiptFactFromEvent,
  selectEffectiveHeartbeatReceipt,
  type HeartbeatReceiptBinding,
  type HeartbeatReceiptFact,
} from "./heartbeat_receipt_identity.ts";

export const WRITEBACK_RECEIPT = "durable_writeback_receipt";
export const SPEND_RECEIPT = "quota_spend_receipt";
export const MISSING_RECEIPT_NAMES = [WRITEBACK_RECEIPT, SPEND_RECEIPT] as const;

export interface PriorHostTurnCloseoutCandidate extends JsonObject {
  prior_turn_instance_id: string;
  event_id: string | null;
  binding_kind: HeartbeatReceiptBinding["binding_kind"];
  /** The Todo id or autonomous replan obligation id, per `binding_kind`. */
  binding_id: string;
  settlement_effect_id: string | null;
  /** An exact dispatch journal was verified for this original Turn. */
  resume_turn_instance_id?: string;
  /** The effective guard admitted an autonomous replan under this binding. */
  admitted_replan?: true;
  /** The effective guard admitted a replan under this Todo's settlement identity. */
  admitted_todo_replan?: true;
}

interface CloseoutCandidateCheck {
  candidate: PriorHostTurnCloseoutCandidate;
  requireWritebackForRecovery: boolean;
  dispatchJournal?: { turnKey: string; goalRef: unknown; attemptOnly: boolean };
}

function candidate(
  binding: HeartbeatReceiptBinding,
  turnInstanceId: string,
  fact: HeartbeatReceiptFact,
  admittedReplan: boolean,
  admittedTodoReplan: boolean,
): PriorHostTurnCloseoutCandidate {
  return {
    prior_turn_instance_id: turnInstanceId,
    event_id: fact.event_id,
    binding_kind: binding.binding_kind,
    binding_id: binding.binding_id,
    settlement_effect_id: binding.settlement_effect_id,
    ...(admittedReplan ? {admitted_replan: true as const} : {}),
    ...(admittedTodoReplan ? {admitted_todo_replan: true as const} : {}),
  };
}

/**
 * Select prior Turns eligible for closeout readback. An admitted replan may
 * carry either its legacy Todo settlement identity or its autonomous-replan
 * identity. It did not deliver a Todo, so its closeout marker can be false.
 * Fresh admission requires a verified outstanding writeback for this binding.
 * Explicit pending-closeout discovery can also find admitted replans before
 * writeback, whether their settlement identity is a Todo or an obligation.
 * Every prior Turn is identity-validated, so a conflicting receipt fails the
 * read instead of being hidden behind a newer Turn. Results are newest first
 * and carry at most one effective receipt per Turn, which is the same single
 * binding the caller's recovery decision may act on.
 * On reentry, only Turns first recorded before the current Turn may be its
 * prerequisites. Replays can change recency and upgrade an unbound receipt,
 * but cannot make a later Turn a prerequisite of an earlier one.
 */
export function selectCloseoutCandidates(
  receipts: readonly JsonObject[],
  goalId: string,
  agentId: string,
  excludeTurnInstanceId: string | null,
  { includeUnwrittenReplans = false, progressTodoId = null, executionTurnInstanceId = null }: {
    includeUnwrittenReplans?: boolean;
    progressTodoId?: string | null;
    executionTurnInstanceId?: string | null;
  } = {},
): { candidates: CloseoutCandidateCheck[]; turnsValidated: number } {
  const perTurn = new Map<string, { fact: HeartbeatReceiptFact; value: JsonObject }[]>();
  const firstRecorded = new Map<string, number>();
  let currentHasSettlementBinding = false;
  for (const event of receipts) {
    const fact = heartbeatReceiptFactFromEvent(event);
    const turnInstanceId = fact.run_id;
    if (!turnInstanceId) continue;
    if (!firstRecorded.has(turnInstanceId)) {
      firstRecorded.set(turnInstanceId, firstRecorded.size);
    }
    if (turnInstanceId === excludeTurnInstanceId) {
      currentHasSettlementBinding ||= heartbeatReceiptBinding(goalId, agentId, fact) !== null;
      continue;
    }
    const entry = { fact, value: event };
    const existing = perTurn.get(turnInstanceId);
    if (existing) {
      existing.push(entry);
      // Map insertion order is the append-order recency index. Moving an
      // existing Turn to the tail avoids an O(T) indexOf/splice for every
      // receipt while preserving "last receipt wins recency" exactly.
      perTurn.delete(turnInstanceId);
      perTurn.set(turnInstanceId, existing);
    } else {
      perTurn.set(turnInstanceId, [entry]);
    }
  }

  const candidates: CloseoutCandidateCheck[] = [];
  const currentPosition = excludeTurnInstanceId === null
    ? undefined : firstRecorded.get(excludeTurnInstanceId);
  let validated = 0;
  for (const turnInstanceId of [...perTurn.keys()].reverse()) {
    const entries = perTurn.get(turnInstanceId)!;
    const effective = selectEffectiveHeartbeatReceipt(goalId, agentId, entries);
    validated += 1;
    if (effective === null) continue;
    // Validate identities even outside the causal candidate set: filtering
    // must not conceal a conflicting persisted settlement binding.
    const fact = heartbeatReceiptFactFromEvent(effective);
    const binding = heartbeatReceiptBinding(goalId, agentId, fact);
    if (binding === null) continue;
    const admittedReplan = admitsAutonomousReplan(effective, fact);
    const admittedTodoReplan = admittedReplan && binding.binding_kind === "todo";
    let dispatchJournal: CloseoutCandidateCheck["dispatchJournal"];
    if ((binding.binding_kind === "todo" || binding.binding_kind === "autonomous_replan") &&
        !fact.closeout_required) {
      // Later same-Turn guard observations may omit this dispatch fact. Only
      // a receipt bound to the same settlement can publish its locator.
      let applicable = false;
      for (const entry of entries) {
        const details = heartbeatReceiptDetails(entry.value);
        // A recorded attempt alone must not preempt quota previews, the
        // original launch recheck or a different Todo. Full dispatch wins.
        const attempt = !Object.hasOwn(details, "host_dispatch_turn_key");
        if (attempt && (!Object.hasOwn(details, "host_attempt_turn_key") ||
            binding.binding_kind !== "todo" || binding.binding_id !== progressTodoId || !executionTurnInstanceId)) continue;
        const recordedBinding = heartbeatReceiptBinding(goalId, agentId, entry.fact);
        if (recordedBinding?.identity_key !== binding.identity_key) continue;
        const key = attempt ? details.host_attempt_turn_key : details.host_dispatch_turn_key;
        if (typeof key !== "string" || (dispatchJournal !== undefined && dispatchJournal.turnKey !== key)) {
          throw new EffectRuntimeRequestError("prior Host dispatch has a conflicting Turn journal locator");
        }
        const attemptOnly: boolean = attempt && dispatchJournal?.attemptOnly !== false;
        dispatchJournal = { turnKey: key, goalRef: entry.value.goal_ref, attemptOnly };
        // Validated progress follows its selected Todo. An independent
        // sibling or unbound portfolio can still run. A full dispatch
        // recorded anywhere on this binding always takes precedence.
        applicable ||= details.progress_writeback_only !== true || admittedReplan
          || binding.binding_kind !== "todo" || binding.binding_id === progressTodoId;
      }
      if (!applicable) dispatchJournal = undefined;
    }
    // An identity-less observation has no prepared execution to replay. A
    // later direct dispatch can still require closeout before its new work.
    if (currentPosition !== undefined && firstRecorded.get(turnInstanceId)! >= currentPosition &&
        (currentHasSettlementBinding || dispatchJournal === undefined)) continue;
    if (!fact.closeout_required && !admittedReplan && dispatchJournal === undefined) continue;
    candidates.push({candidate: candidate(
      binding, turnInstanceId, fact, admittedReplan, admittedTodoReplan,
    ),
      requireWritebackForRecovery: !fact.closeout_required && dispatchJournal === undefined && !includeUnwrittenReplans,
      ...(dispatchJournal === undefined ? {} : { dispatchJournal })});
  }
  return {candidates, turnsValidated: validated};
}

/** The exact settlement readback request for one candidate's own binding. */
export function candidateReadbackBinding(
  selected: PriorHostTurnCloseoutCandidate,
): { todo_id: string | null; replan_obligation_id: string | null; turn_instance_id: string } {
  return {
    todo_id: selected.binding_kind === "todo" ? selected.binding_id : null,
    turn_instance_id: selected.prior_turn_instance_id,
    replan_obligation_id: selected.binding_kind === "autonomous_replan"
      ? selected.binding_id
      : null,
  };
}

/** A later guard can omit a dispatch locator. Check every bound receipt
 * both at preflight and under the archival transaction's locks. */
export function archivalDispatchConflict(
  root: string, events: readonly JsonObject[], identity: ReturnType<typeof settlementIdentity>, owner: QuotaProjectionScope,
): EffectRuntimeRequestError | null {
  if (identity.binding_kind !== "todo" && identity.binding_kind !== "autonomous_replan") {
    return new EffectRuntimeRequestError("unsupported archival binding");
  }
  let locator: string | undefined;
  for (const event of events) {
    if (event.event_kind !== "quota_should_run" || event.agent_id !== identity.agent_id ||
        !quotaOwnerOwnsProjection(owner, event.goal_ref)) continue;
    const details = heartbeatReceiptDetails(event);
    const attempt = !Object.hasOwn(details, "host_dispatch_turn_key");
    if (attempt && !Object.hasOwn(details, "host_attempt_turn_key")) continue;
    const bound = heartbeatReceiptBinding(identity.goal_id, identity.agent_id, heartbeatReceiptFactFromEvent(event));
    if (bound?.binding_kind !== identity.binding_kind || bound.binding_id !== identity.binding_id) continue;
    const key = attempt ? details.host_attempt_turn_key : details.host_dispatch_turn_key;
    const journal = typeof key === "string" && (locator === undefined || locator === key)
      ? readDispatchJournalEvidence(root, key, identity, event.goal_ref) : null;
    if (!journal) {
      return new EffectRuntimeRequestError("side-effect-free Turn archival cannot verify the original dispatch journal",
        "side_effect_free_turn_archival_unavailable");
    }
    if (!journal.stopped && (!attempt || journal.requiresOriginalTurn)) {
      return new EffectRuntimeRequestError("side-effect-free Turn archival cannot archive a Turn with an active unstopped dispatch journal",
        "active_dispatch_journal_present");
    }
    locator = journal.turn_key;
  }
  return null;
}

function bundleFailed(readback: JsonObject, step: string): boolean {
  const bundle = jsonObject(readback[step]);
  const payload = bundle === null ? null : jsonObject(bundle.payload);
  if (payload === null || typeof payload.ok !== "boolean") {
    throw new EffectRuntimeRequestError(
      `quota settlement readback has no ${step} result`,
      "malformed_settlement_readback",
    );
  }
  return payload.ok !== true;
}

/**
 * The closeout receipts a candidate's settlement readback still lacks, or
 * null when the Turn's settlement validates, or undefined when there is no
 * recoverable closeout debt. Check optional journal evidence at the same read
 * boundary used to recognize a typed stop.
 */
export function assessCloseoutReceipts(
  readback: JsonObject, check: CloseoutCandidateCheck,
  scope: { runtimeRoot: string; goalId: string; agentId: string },
  { confirmResumeJournal = false } = {},
): { missingReceipts: string[]; resumeJournalConfirmed: boolean } | null | undefined {
  if (readback.found === true && !bundleFailed(readback, "settlement")) {
    return null;
  }
  const missingReceipts: string[] = [];
  if (readback.found !== true || bundleFailed(readback, "writeback")) {
    if (check.requireWritebackForRecovery) return undefined;
    missingReceipts.push(WRITEBACK_RECEIPT);
  }
  if (readback.found !== true || bundleFailed(readback, "spend")) {
    missingReceipts.push(SPEND_RECEIPT);
  }
  const couldBeTypedStop = missingReceipts.length === 2 &&
      readback.writeback_run == null && readback.writeback_event == null &&
      readback.spend_run == null && readback.spend_event == null &&
      readback.completion_event == null && readback.supersede_event == null;
  let resumeJournalConfirmed = false;
  if (check.dispatchJournal !== undefined && (couldBeTypedStop || confirmResumeJournal)) {
    const identity = settlementIdentity({
      goal_id: scope.goalId, agent_id: scope.agentId, ...candidateReadbackBinding(check.candidate),
    });
    if (identity.binding_kind === "todo" || identity.binding_kind === "autonomous_replan") {
      const journal = readDispatchJournalEvidence(scope.runtimeRoot, check.dispatchJournal.turnKey,
        identity, check.dispatchJournal.goalRef);
      if (couldBeTypedStop && journal?.stopped) return undefined;
      // A confirmed failure may be corrected. Never infer that from
      // a missing journal, or discard an outstanding settlement receipt.
      if (couldBeTypedStop && check.dispatchJournal.attemptOnly && journal && !journal.requiresOriginalTurn) {
        return undefined;
      }
      resumeJournalConfirmed = journal !== null && !journal.stopped;
    }
  }
  return { missingReceipts, resumeJournalConfirmed };
}

/** Only an exact writeback can leave the original debit as the sole debt. */
export function awaitingQuotaSpend(missing: readonly string[]): boolean {
  return missing.length === 1 && missing[0] === SPEND_RECEIPT;
}
