/** Lease deadlines must use the calendar-checked ISO codec, not Date.parse.
 * Date.parse rolls T24:00 to the next midnight and treats a timezone-less
 * clock as local time, while leaseIsActive / parseIsoTimestamp reject hour 24
 * and read a missing zone as UTC. */
import assert from "node:assert/strict";
import {mkdtemp, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";

import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {coordinationTodoReadModel} from "../../loopx/control_plane/coordination/coordination_projection.ts";
import {TODO_DOMAIN_ITEM_SCHEMA, TODO_DOMAIN_READ_RECORD_SCHEMA} from
  "../../loopx/control_plane/coordination/coordination_state_contract.ts";
import {executeCoordinationTodoClaim} from "../../loopx/control_plane/coordination/todo_claim.ts";
import {executeCoordinationTodoTerminalLifecycle} from
  "../../loopx/control_plane/coordination/todo_terminal_lifecycle.ts";
import {leaseIsActive} from "../../loopx/control_plane/work_items/task_lease_record.ts";

const GOAL = "lease-expiry-codec";
const TODO = "todo_work";
const OWNER = "agent-a";
const PEER = "agent-b";
const AGENTS = [OWNER, PEER];
const NOW = new Date("2026-10-01T06:00:00Z");
const KEY = "holder-key";

async function seeded(expiresAt: string) {
  const root = await mkdtemp(join(tmpdir(), "loopx-lease-expiry-"));
  const store = new FileAuthorityStore(join(root, "authority"), GOAL);
  const todo: JsonObject = {
    schema_version: TODO_DOMAIN_ITEM_SCHEMA, todo_id: TODO, role: "agent",
    status: "open", done: false, archive_state: "active", claimed_by: OWNER,
    text: "Finish leased work", task_class: "advancement_task",
  };
  const lease: JsonObject = {
    schema_version: "task_lease_v0", goal_id: GOAL, todo_id: TODO, owner: OWNER,
    idempotency_key: KEY, version: 1, lease_epoch: 1, status: "active",
    expires_at: expiresAt, write_scopes: [], acquire_ttl_seconds: 21600,
  };
  const seededResult = await store.commitAuthority({
    operation_id: "seed", expected_provider_revision: null, events: [], receipts: [],
    next_projection: {
      goal_id: GOAL, handoff_mode: "hard_lease", todos: [todo], leases: [lease],
      todo_read_model: coordinationTodoReadModel([todo], TODO_DOMAIN_READ_RECORD_SCHEMA),
    },
  });
  assert.equal(seededResult.status, "applied", JSON.stringify(seededResult));
  return {root, store, lease};
}

async function complete(store: FileAuthorityStore, operationId: string) {
  return executeCoordinationTodoTerminalLifecycle(store, {
    goal_id: GOAL, todo_id: TODO, expected_role: "agent", command: "complete",
    actor_agent_id: OWNER, registered_agents: AGENTS, lifecycle_grants: [],
    authority_reason: null, decision_outcome: null,
    operation_identity: {kind: "explicit", operation_id: operationId},
    lease_idempotency_key: KEY, lease_expected_version: 1,
    allow_user_gate_auto_acquire: false, requested_no_followup: true,
    requested_completion_turn_key: null, requested_completion_identity_source: null,
    linked_successor_todo_ids: [], successor_intents: [], note: null,
    evidence: "artifact:done", reason: null, clear_claim: false,
    validation_declaration: null, validation_receipt: null, completion_policy_request: null,
    dry_run: false, now: NOW,
  });
}

async function holderClaim(store: FileAuthorityStore, operationId: string) {
  return executeCoordinationTodoClaim(store, {
    goal_id: GOAL, todo_id: TODO, claimed_by: OWNER, actor_agent_id: OWNER,
    expected_role: "agent", registered_agents: AGENTS, operation_id: operationId,
    dry_run: true, now: NOW, manage_execution: true, ttl_seconds: 600,
  });
}

async function loadHead(store: FileAuthorityStore) {
  const head = await store.loadAuthority();
  assert.equal(head.status, "loaded");
  if (head.status !== "loaded") throw new Error("missing authority head");
  return head;
}

test("a 24:00 lease deadline cannot complete the Todo as a live grant", async () => {
  const {root, store, lease} = await seeded("2026-10-01T24:00:00Z");
  try {
    assert.throws(() => leaseIsActive(lease, NOW), /expires_at must be a valid timestamp/);
    const result = await complete(store, "complete-hour-24");
    assert.equal(result.status, "failed", JSON.stringify(result));
    assert.equal(result.reason_code, "invalid_coordination_todo_terminal_lifecycle");
    assert.match(String(result.reason), /expires_at must be a valid timestamp/);
    const head = await loadHead(store);
    assert.equal((head.head.todos as JsonObject[])[0]!.status, "open");
    assert.equal((head.head.leases as JsonObject[])[0]!.status, "active");
  } finally {
    await rm(root, {recursive: true, force: true});
  }
});

test("timezone-less lease deadlines stay UTC on claim and complete", async () => {
  const previousTz = process.env.TZ;
  process.env.TZ = "Asia/Shanghai";
  const {root, store, lease} = await seeded("2026-10-01T12:00:00");
  try {
    assert.equal(leaseIsActive(lease, NOW), true);
    const claim = await holderClaim(store, "claim-naive-utc");
    assert.equal(claim.status, "no_change", JSON.stringify(claim));
    const result = await complete(store, "complete-naive-utc");
    assert.equal(result.status, "applied", JSON.stringify(result));
    const head = await loadHead(store);
    assert.equal((head.head.todos as JsonObject[])[0]!.status, "done");
    assert.equal((head.head.leases as JsonObject[])[0]!.status, "released");
  } finally {
    if (previousTz === undefined) delete process.env.TZ;
    else process.env.TZ = previousTz;
    await rm(root, {recursive: true, force: true});
  }
});
