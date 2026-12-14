/** Retire the workspace of an exactly settled, still pending causal wait. */
import {createHash} from "node:crypto";
import {indexCoordinationProjection, validateCoordinationTodoReadModel} from "../coordination/coordination_projection.ts";
import {openLocalAuthorityStoreHandle} from "../coordination/local_authority_provider.ts";
import {withCanonicalWriter} from "../coordination/local_authority_write.ts";
import {executeCanonicalTaskLeaseLifecycle} from "../coordination/task_lease_lifecycle.ts";
import {canonicalTaskLease} from "../coordination/task_lease_state.ts";
import {type JsonObject, settlementIdentity} from "../effect_program.ts";
import {withFileMutationLock} from "../effect_runtime_io.ts";
import {goalRolloutEventLogPath} from "../rollout_receipt_log.ts";
import {jsonObject, requireJsonObject, requireNonEmptyString} from "../runtime_decode.ts";
import {leaseEpoch, leaseIsActive, leaseVersion} from "../work_items/task_lease_acquire.ts";
import {currentCausalWaitMatches, isCausalBlockedWait} from "./blocked_wait.ts";
import {normalizeHeartbeatTodoId} from "./heartbeat_receipt_identity.ts";
import {selectCloseoutCandidates} from "./prior_turn_closeout.ts";
import {QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA, readQuotaSettlementFromSnapshot,
  readQuotaSettlementSnapshot, validateQuotaSettlementScope} from "./settlement_readback.ts";

const retained = (reason_code: string): JsonObject => ({released: false, reason_code});

export async function retireSettledCausalWaitLease(value: unknown): Promise<JsonObject> {
  const input = requireJsonObject(value, "causal wait lease retirement");
  const {runtimeRoot, goalId} = validateQuotaSettlementScope(input.runtime_root, input.goal_id);
  const todoId = requireNonEmptyString(input.todo_id, "todo_id");
  if (normalizeHeartbeatTodoId(todoId) !== todoId || Object.hasOwn(input, "goal_ref")) {
    return retained("unsupported_retirement_scope");
  }
  const agentId = requireNonEmptyString(input.agent_id, "agent_id");
  const turn = requireNonEmptyString(input.turn_instance_id, "turn_instance_id");
  const identity = settlementIdentity({goal_id: goalId, agent_id: agentId, todo_id: todoId, turn_instance_id: turn});
  const request = {schema_version: QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA,
    runtime_root: runtimeRoot, goal_id: goalId, agent_id: agentId, todo_id: todoId,
    infer_turn_instance_id: false, allow_unbound_binding: false, include_record_bodies: true};

  // Prepared heartbeat publication takes these same locks in this order.
  return withCanonicalWriter(runtimeRoot, goalId, false, () =>
    withFileMutationLock(goalRolloutEventLogPath(runtimeRoot, goalId), async () => {
      const snapshot = await readQuotaSettlementSnapshot(runtimeRoot, goalId);
      const settled = readQuotaSettlementFromSnapshot({...request, turn_instance_id: turn}, snapshot);
      const progress = jsonObject(settled.progress), run = jsonObject(settled.writeback_run);
      const wait = jsonObject(run?.blocked_retry), proof = jsonObject(settled.prepared_lease);
      if (progress?.state !== "settled" || progress.closeout_kind !== "typed_blocked_writeback_no_spend" ||
          settled.replay_phase !== "settled" || jsonObject(run?.settlement_identity)?.effect_id !== identity.effect_id ||
          !wait || !isCausalBlockedWait(wait, todoId) || !proof) return retained("no_settled_causal_wait");

      const {store, provider} = await openLocalAuthorityStoreHandle(runtimeRoot, goalId, {}, {existingOnly: true});
      if (provider !== "file" && provider !== "sqlite") return retained("unsupported_retirement_provider");
      const head = await store.loadAuthority();
      if (head.status !== "loaded" || head.head.handoff_mode !== "hard_lease") return retained("lease_authority_unavailable");
      validateCoordinationTodoReadModel(head.head, goalId);
      const index = indexCoordinationProjection(head.head, goalId);
      const rawLease = index.leases.get(todoId), todo = index.todos.get(todoId);
      if (!rawLease || todo?.claimed_by !== agentId || !currentCausalWaitMatches(wait, todoId, index.todos)) {
        return retained("causal_wait_changed");
      }
      const lease = canonicalTaskLease(rawLease, goalId, todoId);
      const version = leaseVersion(lease), epoch = leaseEpoch(lease);
      const key = String(lease.idempotency_key);
      if (lease.owner !== agentId || lease.write_workspace == null ||
          version !== proof.prepared_lease_version || epoch !== proof.prepared_lease_epoch ||
          createHash("sha256").update(key).digest("hex") !== proof.prepared_lease_key_sha256) {
        return retained("prepared_lease_changed");
      }
      const now = new Date();
      if (!leaseIsActive(lease, now) && lease.status !== "released") return retained("prepared_lease_inactive");

      const receipts = snapshot.events.filter(event => event.event_kind === "quota_should_run" &&
        event.goal_id === goalId && event.agent_id === agentId && event.goal_ref == null);
      const {candidates} = selectCloseoutCandidates(receipts, goalId, agentId, null);
      for (const {candidate} of candidates) {
        if (candidate.binding_kind !== "todo" || candidate.binding_id !== todoId ||
            candidate.prior_turn_instance_id === turn) continue;
        const other = readQuotaSettlementFromSnapshot(
          {...request, turn_instance_id: candidate.prior_turn_instance_id, include_record_bodies: false}, snapshot);
        if (jsonObject(other.progress)?.state !== "settled") return retained("other_turn_owes_closeout");
      }
      const result = await executeCanonicalTaskLeaseLifecycle(store, {
        operation: "release", goal_id: goalId, todo_id: todoId, owner: agentId, idempotency_key: key,
        expected_version: version, expected_provider_revision: head.provider_revision,
        ttl_seconds: null, required_handoff_mode: "hard_lease", registered_agents: [], now,
      });
      if (result.released === true) {
        return {released: true, idempotent: result.status === "replayed" || result.status === "recovered",
          operation_id: result.operation_id,
          lease_version: version, lease_epoch: epoch};
      }
      return retained(String(result.reason_code ?? "lease_retirement_readback_required"));
    }), {businessWrite: "task_lease_release"});
}
