/** Single-step, zero-spend archival for side-effect-free unsettled host Turns. */
import {createHash} from "node:crypto";
import {join} from "node:path";
import {isDeepStrictEqual} from "node:util";
import {canonicalAuthoritySha256} from "../coordination/authority_store_codec.ts";
import {indexCoordinationProjection} from "../coordination/coordination_projection.ts";
import {FileAuthorityStore} from "../coordination/file_authority_store.ts";
import {
  LocalAuthorityProviderOpenError,
  openRuntimeAuthorityStore,
  requireLocalAuthorityRuntimeRoot,
} from "../coordination/local_authority_provider.ts";
import {SqliteAuthorityStore} from "../coordination/sqlite_authority_store.ts";
import {canonicalTaskLease} from "../coordination/task_lease_state.ts";
import {
  settlementIdentity,
  settlementIdentityPayload,
  type JsonObject,
} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {jsonObject, requireJsonObject, requireNonEmptyString} from "../runtime_decode.ts";
import {parseTodoTimestampMicros} from "../runtime_timestamp.ts";
import {readDispatchJournalEvidence} from "../turn_driver/turn_journal_query.ts";
import {projectProgressDelta} from "../work_items/progress_delta.ts";
import {DEFAULT_TASK_LEASE_TTL_SECONDS, leaseIsActive} from "../work_items/task_lease_record.ts";
import {runAdministrativeCloseoutTransaction} from "./execution_loss_closeout.ts";
import {
  heartbeatReceiptBinding,
  heartbeatReceiptDetails,
  heartbeatReceiptFactFromEvent,
  optionalHeartbeatString,
} from "./heartbeat_receipt_identity.ts";
import {committedMonitorPollFromSnapshot, indexedEvents} from "./settlement_readback.ts";
import {
  SIDE_EFFECT_FREE_TURN_ARCHIVAL_SCHEMA,
  SIDE_EFFECT_FREE_TURN_ARCHIVAL_TRIGGERS,
  isSideEffectFreeTurnArchival,
  type SideEffectFreeTurnArchivalTrigger,
} from "./side_effect_free_turn_archival_record.ts";
import {parseQuotaAccountingOwner, quotaGoalRef, requireQuotaOwnerProjection} from "./source_admission.ts";

export const SIDE_EFFECT_FREE_ARCHIVAL_COMMIT_SCHEMA = "quota_side_effect_free_turn_archival_commit_v0";
export const SIDE_EFFECT_FREE_ARCHIVAL_RESULT_SCHEMA = "quota_side_effect_free_turn_archival_result_v0";
export const STALE_UNSETTLED_TURN_AUTO_ARCHIVE_SECONDS = DEFAULT_TASK_LEASE_TTL_SECONDS + 3600;

const BLOCKER_ID = "side-effect-free-unsettled-turn-archived";

function rejectArchival(message: string, code = "side_effect_free_turn_archival_unavailable"): never {
  throw new EffectRuntimeRequestError(`side-effect-free Turn archival ${message}`, code);
}

function buildArchivalProgressObservation(bindingId: string, receipt: JsonObject): JsonObject {
  const rawEventId = typeof receipt.event_id === "string" ? receipt.event_id.trim() : "";
  const token = /^[A-Za-z0-9._:/-]{1,100}$/u.test(rawEventId)
    ? rawEventId
    : createHash("sha256").update(canonicalAuthoritySha256(receipt)).digest("hex").slice(0, 16);
  const evidenceId = `turn-receipt:${token}`;
  const identityFields = {
    blocker_id: BLOCKER_ID,
    evidence_ids: [evidenceId],
    result_class: "blocked",
    work_item_id: bindingId,
  };
  const encoded = JSON.stringify(identityFields).replace(
    /[\u007f-\uffff]/gu,
    (ch) => `\\u${ch.charCodeAt(0).toString(16).padStart(4, "0")}`,
  );
  const observation: JsonObject = {
    schema_version: "typed_progress_observation_v0",
    result_class: "blocked",
    work_item_id: bindingId,
    blocker_id: BLOCKER_ID,
    evidence_ids: [evidenceId],
    fingerprint: createHash("sha256").update(encoded, "utf8").digest("hex").slice(0, 16),
  };
  projectProgressDelta({current: observation, baseline: null, window: []});
  return observation;
}

function archivalReply(
  readback: JsonObject,
  root: string,
  binding: JsonObject,
  record: JsonObject,
  owner: ReturnType<typeof parseQuotaAccountingOwner>,
  preview: boolean,
  replayed: boolean,
): JsonObject {
  return {
    schema_version: SIDE_EFFECT_FREE_ARCHIVAL_RESULT_SCHEMA,
    ok: true,
    mode: "side_effect_free_turn_archival",
    classification: "side_effect_free_turn_archived",
    appended: !preview && !replayed,
    idempotent_replay: replayed,
    dry_run: preview,
    runtime_root: root,
    goal_id: binding.goal_id,
    settlement_identity: binding,
    ...(owner.kind === "exact_source" ? {goal_ref: quotaGoalRef(owner)} : {}),
    side_effect_free_turn_archival: record.side_effect_free_turn_archival,
    ...(preview
      ? {would_close_without_spend: !replayed}
      : {json_path: record.json_path, markdown_path: record.markdown_path}),
    settlement_progress: readback.progress,
    replay_phase: readback.replay_phase,
    settlement_result: jsonObject(readback.settlement)?.payload,
  };
}

function assertZeroExternalSideEffects(
  readback: JsonObject,
  eventsByTurn: readonly JsonObject[],
  snapshot: Parameters<typeof committedMonitorPollFromSnapshot>[0],
  identity: ReturnType<typeof settlementIdentity>,
  owner: ReturnType<typeof parseQuotaAccountingOwner>,
  root: string,
  existing: JsonObject | null,
): void {
  if (
    readback.spend_run != null
    || readback.spend_event != null
    || readback.completion_event != null
    || readback.supersede_event != null
    || (!existing && (readback.writeback_run != null || readback.writeback_event != null))
  ) {
    rejectArchival("cannot archive a Turn with existing writeback, spend, completion, or supersede effects", "turn_has_side_effects");
  }
  if (!existing && readback.replay_phase !== "open") {
    rejectArchival("requires an open unsettled Turn without prior closeout", "turn_has_side_effects");
  }
  if (committedMonitorPollFromSnapshot(snapshot, identity, owner) !== null) {
    rejectArchival("cannot archive a Turn with a committed monitor poll", "turn_has_side_effects");
  }
  for (const event of eventsByTurn) {
    if (event.event_kind !== "quota_should_run" || event.agent_id !== identity.agent_id) continue;
    const fact = heartbeatReceiptFactFromEvent(event);
    const bound = heartbeatReceiptBinding(identity.goal_id, identity.agent_id, fact);
    if (!bound || bound.binding_kind !== identity.binding_kind || bound.binding_id !== identity.binding_id) continue;
    const dispatchKey = optionalHeartbeatString(heartbeatReceiptDetails(event).host_dispatch_turn_key);
    if (!dispatchKey) continue;
    const journal = readDispatchJournalEvidence(root, dispatchKey, identity, event.goal_ref);
    if (journal !== null && !journal.stopped) {
      rejectArchival("cannot archive a Turn with an active unstopped dispatch journal", "active_dispatch_journal_present");
    }
  }
}

export async function commitSideEffectFreeTurnArchival(value: unknown): Promise<JsonObject> {
  const request = requireJsonObject(value, "side-effect-free Turn archival request");
  if (request.schema_version !== SIDE_EFFECT_FREE_ARCHIVAL_COMMIT_SCHEMA || request.archive_unsettled_turn !== true) {
    rejectArchival("requires its explicit typed operation");
  }
  const permitted = [
    "schema_version", "archive_unsettled_turn", "runtime_root", "identity", "goal_ref",
    "source_admission", "registry_source", "locks", "trigger", "observed_at", "dry_run",
  ];
  if (typeof request.dry_run !== "boolean") rejectArchival("requires an explicit preview or execution mode");
  if (Object.keys(request).some(field => !permitted.includes(field))) rejectArchival("has unsupported fields");
  const trigger = request.trigger as SideEffectFreeTurnArchivalTrigger;
  if (!SIDE_EFFECT_FREE_TURN_ARCHIVAL_TRIGGERS.includes(trigger)) {
    rejectArchival("has an unsupported archival trigger");
  }
  const observedAt = requireNonEmptyString(request.observed_at, "observed_at");
  const observedMicros = parseTodoTimestampMicros(observedAt, true);
  if (observedMicros === null) rejectArchival("requires an exact aware observed_at timestamp");

  const root = requireLocalAuthorityRuntimeRoot(request.runtime_root);
  const binding = requireJsonObject(request.identity, "original identity");
  const identity = settlementIdentity({
    goal_id: requireNonEmptyString(binding.goal_id, "goal_id"),
    agent_id: requireNonEmptyString(binding.agent_id, "agent_id"),
    ...(binding.todo_id != null ? {todo_id: requireNonEmptyString(binding.todo_id, "todo_id")} : {}),
    ...(binding.replan_obligation_id != null
      ? {replan_obligation_id: requireNonEmptyString(binding.replan_obligation_id, "replan_obligation_id")}
      : {}),
    turn_instance_id: requireNonEmptyString(binding.turn_instance_id, "turn_instance_id"),
  });
  if ((identity.binding_kind !== "todo" && identity.binding_kind !== "autonomous_replan")
      || !isDeepStrictEqual(binding, settlementIdentityPayload(identity))) {
    rejectArchival("requires a canonical Todo or autonomous replan Turn identity");
  }

  const owner = parseQuotaAccountingOwner({
    goalRefValue: request.goal_ref,
    sourceAdmissionValue: request.source_admission,
    runtimeRoot: root,
    goalId: identity.goal_id,
  });
  if (owner.kind === "alias" && (Object.hasOwn(request, "goal_ref") || Object.hasOwn(request, "source_admission"))) {
    rejectArchival("legacy ownership requires absent exact-source fields");
  }
  const registrySource = requireJsonObject(request.registry_source, "registry source");

  return await runAdministrativeCloseoutTransaction({
    operation: "side_effect_free_archival",
    root,
    identity,
    binding,
    owner,
    registrySource,
    rawLocks: request.locks,
    dryRun: request.dry_run === true,
    includeOriginalPreparedReceipt: false,
    artifactPath: (runsDir, effectDigestHex) => join(runsDir, `side-effect-free-archival-${effectDigestHex}`),
    onReplaySettled: ({readback, existing, prior, owner: settledOwner}) => {
      if (!isDeepStrictEqual(prior, existing)) {
        rejectArchival("cannot replace the original writeback", "committed_writeback_payload_conflict");
      }
      const existingArchival = jsonObject(existing.side_effect_free_turn_archival);
      if (!existingArchival || existingArchival.trigger !== trigger) {
        rejectArchival("archival intent differs from the original immutable Run", "committed_writeback_payload_conflict");
      }
      return archivalReply(readback, root, binding, prior, settledOwner, request.dry_run === true, true);
    },
    prepare: async ({snapshot, readback, existing, prior, jsonPath, markdownPath, reverifySources}) => {
      const receipt = jsonObject(readback.heartbeat_receipt);
      if (receipt === null) rejectArchival("cannot verify the original heartbeat receipt");
      requireQuotaOwnerProjection(owner, receipt.goal_ref, "original heartbeat receipt");
      const eventsByTurn = indexedEvents(
        snapshot,
        identity.goal_id,
        identity.agent_id,
        identity.turn_instance_id,
      );
      assertZeroExternalSideEffects(readback, eventsByTurn, snapshot, identity, owner, root, existing);
      if (prior && (!existing || !isDeepStrictEqual(prior, existing))) {
        rejectArchival("cannot replace the original writeback", "committed_writeback_payload_conflict");
      }

      if (trigger === "auto_stale_turn") {
        const recordedAt = typeof receipt.recorded_at === "string" ? receipt.recorded_at : "";
        const recordedMicros = parseTodoTimestampMicros(recordedAt, true);
        const minAgeMicros = BigInt(STALE_UNSETTLED_TURN_AUTO_ARCHIVE_SECONDS) * 1_000_000n;
        if (recordedMicros === null || observedMicros - recordedMicros < minAgeMicros) {
          rejectArchival("cannot auto-archive a fresh Turn within the active cooldown window", "unsettled_turn_not_stale");
        }
      }
      if (identity.binding_kind === "todo" && identity.todo_id) {
        let store: unknown = null;
        try {
          store = await openRuntimeAuthorityStore(root, identity.goal_id, {});
        } catch (error) {
          if (!(error instanceof LocalAuthorityProviderOpenError)
              || (error.reasonCode !== "local_authority_selector_missing"
                  && error.reasonCode !== "local_authority_provider_missing")) {
            throw error;
          }
        }
        if (store instanceof FileAuthorityStore || store instanceof SqliteAuthorityStore) {
          const head = await store.loadAuthority();
          if (head.status === "loaded" && head.head.handoff_mode === "hard_lease") {
            const projection = indexCoordinationProjection(head.head, identity.goal_id);
            const rawLease = projection.leases.get(identity.todo_id);
            if (rawLease) {
              const lease = canonicalTaskLease(rawLease, identity.goal_id, identity.todo_id);
              if (lease.owner !== identity.agent_id && leaseIsActive(lease, new Date())) {
                rejectArchival("cannot archive while another agent holds an active task lease", "foreign_active_lease_present");
              }
            }
          }
        }
      }

      reverifySources();
      const progress = buildArchivalProgressObservation(identity.binding_id, receipt);
      const requestDigest = canonicalAuthoritySha256({
        identity: binding,
        goal_ref: quotaGoalRef(owner),
        trigger,
        progress_observation: progress,
      });
      const receiptEventId = requireNonEmptyString(receipt.event_id, "original receipt event id");
      const archival: JsonObject = {
        schema_version: SIDE_EFFECT_FREE_TURN_ARCHIVAL_SCHEMA,
        effect_id: identity.effect_id,
        binding_kind: identity.binding_kind,
        binding_id: identity.binding_id,
        source: "turn_settlement",
        observed_at: observedAt,
        original_receipt_event_id: receiptEventId,
        trigger,
        observation_fingerprint: progress.fingerprint,
      };
      if (!isSideEffectFreeTurnArchival(archival, identity.binding_kind, identity.binding_id)) {
        rejectArchival("constructed archival payload is invalid");
      }
      const buildRun = (frozenArchival: JsonObject, frozenObservedAt: unknown): JsonObject => {
        const event: JsonObject = {
          schema_version: "loopx_rollout_event_v0",
          event_id: createHash("sha256").update(`${identity.effect_id}#side-effect-free-turn-archived`).digest("hex"),
          event_kind: "refresh_state",
          goal_id: identity.goal_id,
          agent_id: identity.agent_id,
          ...(identity.todo_id ? {todo_id: identity.todo_id} : {}),
          ...(identity.replan_obligation_id ? {replan_obligation_id: identity.replan_obligation_id} : {}),
          run_id: identity.turn_instance_id,
          status: "appended",
          recorded_at: frozenObservedAt,
          ...(owner.kind === "exact_source" ? {goal_ref: quotaGoalRef(owner)} : {}),
          details: {settlement_effect_id: identity.effect_id, side_effect_free_turn_archival: frozenArchival},
        };
        return {
          generated_at: frozenObservedAt,
          goal_id: identity.goal_id,
          agent_id: identity.agent_id,
          ...(identity.todo_id ? {todo_id: identity.todo_id} : {}),
          ...(identity.replan_obligation_id ? {replan_obligation_id: identity.replan_obligation_id} : {}),
          turn_instance_id: identity.turn_instance_id,
          settlement_identity: binding,
          ...(owner.kind === "exact_source" ? {goal_ref: quotaGoalRef(owner)} : {}),
          classification: "side_effect_free_turn_archived",
          delivery_outcome: "outcome_gap",
          delivery_batch_scale: "single_surface",
          delivery_boundary: "semantic_closeout",
          progress_observation: progress,
          blocked_retry: frozenArchival,
          side_effect_free_turn_archival: frozenArchival,
          json_path: jsonPath,
          markdown_path: markdownPath,
          side_effect_free_archival_commit: {
            schema_version: SIDE_EFFECT_FREE_ARCHIVAL_COMMIT_SCHEMA,
            request_sha256: requestDigest,
            original_receipt_sha256: canonicalAuthoritySha256(receipt),
            event,
          },
        };
      };
      let record = existing;
      if (!record) {
        record = buildRun(archival, observedAt);
      } else {
        const frozen = jsonObject(record.side_effect_free_turn_archival);
        if (!frozen || !isSideEffectFreeTurnArchival(frozen, identity.binding_kind, identity.binding_id)
            || frozen.effect_id !== identity.effect_id || frozen.observed_at !== record.generated_at
            || frozen.original_receipt_event_id !== receiptEventId || frozen.trigger !== trigger
            || frozen.observation_fingerprint !== progress.fingerprint
            || !isDeepStrictEqual(record, buildRun(frozen, record.generated_at))) {
          rejectArchival("immutable Run does not match original archival intent", "side_effect_free_archival_commit_unknown");
        }
      }
      const event = requireJsonObject(
        requireJsonObject(record.side_effect_free_archival_commit, "archival commit").event,
        "archival receipt",
      );
      return {
        artifacts: {
          jsonPath,
          markdownPath,
          requestDigest,
          event,
          record,
          markdownBody: `# Administrative side-effect-free Turn archival\n\nTurn: ${identity.turn_instance_id}\nTrigger: ${trigger}\nNo delivery, completion or quota spend.\n`,
        },
      };
    },
    buildReply: ({readback, record, replayed}) =>
      archivalReply(readback, root, binding, record, owner, request.dry_run === true, replayed),
  });
}
