import assert from "node:assert/strict";
import { mkdtemp } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import { FileAuthorityStore } from "../../loopx/control_plane/coordination/file_authority_store.ts";
import { SqliteAuthorityStore } from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import { canonicalAuthoritySha256 } from "../../loopx/control_plane/coordination/authority_store_codec.ts";
import {
  TODO_DOMAIN_ITEM_SCHEMA,
  TODO_DOMAIN_READ_RECORD_SCHEMA,
  TODO_DOMAIN_RECORD_CONTRACT,
} from "../../loopx/control_plane/coordination/coordination_state_contract.ts";
import { todoUpdateLeaseRecovery } from "../../loopx/control_plane/coordination/task_lease_proof.ts";
import {
  executeCoordinationTodoTerminalLifecycle,
  type CoordinationTodoTerminalLifecycleInput,
} from "../../loopx/control_plane/coordination/todo_terminal_lifecycle.ts";
import { executeCoordinationTodoUpdate } from "../../loopx/control_plane/coordination/todo_update.ts";
import type { JsonObject } from "../../loopx/control_plane/effect_program.ts";

function makeTodo(overrides: Record<string, unknown> = {}): JsonObject {
  const base: Record<string, unknown> = {
    schema_version: TODO_DOMAIN_ITEM_SCHEMA,
    todo_id: "todo_a",
    role: "agent",
    status: "open",
    done: false,
    text: "[P1] Track upstream dogfooding PRs",
    title: "Track upstream dogfooding PRs",
    priority: "P1",
    archive_state: "active",
    task_class: "advancement_task",
    created_at: "2026-09-01T00:00:00Z",
    updated_at: "2026-09-01T00:00:00Z",
    ...overrides,
  };
  if (Object.hasOwn(overrides, "claimed_by") && overrides.claimed_by === undefined) {
    delete base.claimed_by;
  }
  return base as JsonObject;
}

function makeProjection(todoOverrides: Record<string, unknown> = {}, leases: JsonObject[] = []): JsonObject {
  const todos = [makeTodo(todoOverrides)];
  return {
    goal_id: "goal-a",
    handoff_mode: "hard_lease",
    todos,
    todo_read_model: {
      schema_version: TODO_DOMAIN_READ_RECORD_SCHEMA,
      todo_count: todos.length,
      records_sha256: canonicalAuthoritySha256(todos),
      contract_fields: [...TODO_DOMAIN_RECORD_CONTRACT.fields],
    },
    leases,
  };
}

async function createSeededStore(
  provider: "file" | "sqlite",
  todoOverrides: Record<string, unknown> = {},
  leases: JsonObject[] = [],
) {
  const root = await mkdtemp(join(tmpdir(), `loopx-actorless-recovery-${provider}-`));
  const store = provider === "file"
    ? new FileAuthorityStore(root, "goal-a")
    : new SqliteAuthorityStore(root, "goal-a");
  const committed = await store.commitAuthority({
    operation_id: "seed-actorless-recovery",
    expected_provider_revision: null,
    next_projection: makeProjection(todoOverrides, leases),
    events: [],
    receipts: [],
  });
  assert.equal(committed.status, "applied");
  return store;
}

function terminalInput(
  overrides: {
    command: "complete" | "supersede";
    operation_id: string;
    registered_agents?: readonly string[];
    lease_idempotency_key?: string | null;
    lease_expected_version?: number | null;
  },
): CoordinationTodoTerminalLifecycleInput {
  return {
    command: overrides.command,
    operation_identity: { kind: "explicit", operation_id: overrides.operation_id },
    requested_completion_turn_key: null,
    goal_id: "goal-a",
    todo_id: "todo_a",
    expected_role: null,
    actor_agent_id: null,
    registered_agents: overrides.registered_agents ?? [],
    lifecycle_grants: [],
    authority_reason: null,
    decision_outcome: null,
    lease_idempotency_key: overrides.lease_idempotency_key ?? null,
    lease_expected_version: overrides.lease_expected_version ?? null,
    allow_user_gate_auto_acquire: false,
    requested_no_followup: false,
    requested_completion_identity_source: null,
    linked_successor_todo_ids: [],
    successor_intents: [],
    note: null,
    evidence: null,
    reason: overrides.command === "supersede" ? "Merged upstream" : null,
    clear_claim: false,
    validation_declaration: null,
    validation_receipt: null,
    completion_policy_request: null,
    dry_run: false,
    now: new Date("2026-09-05T00:00:00Z"),
  };
}

test("todoUpdateLeaseRecovery normalizes omitted vs null claimed_by identically for actorless hard_lease", () => {
  for (const claimedByCase of [undefined, null] as const) {
    for (const registeredAgents of [[], ["agent-a"]] as const) {
      const recovery = todoUpdateLeaseRecovery(
        makeProjection({ claimed_by: claimedByCase }),
        {
          goal_id: "goal-a",
          todo_id: "todo_a",
          expected_role: null,
          operation_id: "upd-direct",
          actor_agent_id: null,
          registered_agents: [...registeredAgents],
          patch: { note: "Updated note" },
          clear_fields: [],
          planning_intent: {},
          dry_run: false,
          now: new Date("2026-09-05T00:00:00Z"),
        },
        "hard_lease",
      );
      assert.equal(recovery.action, "resolve_acquire_rejection");
      assert.equal(recovery.execution_authority_granted, false);
      assert.equal(
        recovery.reason_code,
        registeredAgents.length === 0 ? "owner_not_registered" : "actor_required",
      );
    }
  }
});

for (const provider of ["file", "sqlite"] as const) {
  test(`${provider}: actorless hard_lease update distinguishes unscoped success from registered-agent recovery`, async () => {
    for (const registeredAgents of [[], ["agent-a"]] as const) {
      const store = await createSeededStore(provider, { claimed_by: undefined });
      const before = await store.loadAuthority();
      const result = await executeCoordinationTodoUpdate(store, {
        goal_id: "goal-a",
        todo_id: "todo_a",
        expected_role: null,
        operation_id: `upd-actorless-${registeredAgents.length}`,
        actor_agent_id: null,
        registered_agents: [...registeredAgents],
        patch: { note: "Updated note" },
        clear_fields: [],
        planning_intent: {},
        dry_run: false,
        now: new Date("2026-09-05T00:00:00Z"),
      });
      if (registeredAgents.length === 0) {
        assert.equal(result.status, "applied", JSON.stringify(result));
        assert.equal(result.recovery, undefined);
        assert.notDeepEqual(await store.loadAuthority(), before);
        continue;
      }
      assert.equal(result.status, "failed", JSON.stringify(result));
      assert.equal(result.reason_code, "handoff_mode_requires_lease", JSON.stringify(result));
      assert.equal(result.handoff_mode, "hard_lease");
      const recovery = result.recovery as JsonObject;
      assert.equal(recovery.action, "resolve_acquire_rejection");
      assert.equal(recovery.execution_authority_granted, false);
      assert.equal(recovery.reason_code, "actor_required");
      assert.match(String(recovery.reason), /--agent-id/);
      assert.deepEqual(await store.loadAuthority(), before);
    }
  });

  test(`${provider}: actorless hard_lease update still preserves active foreign holder reconcile recovery`, async () => {
    for (const registeredAgents of [[], ["agent-a"]] as const) {
      const store = await createSeededStore(provider, { claimed_by: undefined }, [
        {
          todo_id: "todo_a",
          owner: "agent-a",
          idempotency_key: "active-key",
          version: 2,
          lease_epoch: 1,
          status: "active",
          expires_at: "2026-09-06T00:00:00Z",
          write_scopes: [],
        },
      ]);
      const before = await store.loadAuthority();
      const result = await executeCoordinationTodoUpdate(store, {
        goal_id: "goal-a",
        todo_id: "todo_a",
        expected_role: null,
        operation_id: `upd-foreign-${registeredAgents.length}`,
        actor_agent_id: null,
        registered_agents: [...registeredAgents],
        patch: { note: "Updated note" },
        clear_fields: [],
        planning_intent: {},
        dry_run: false,
        now: new Date("2026-09-05T00:00:00Z"),
      });
      assert.equal(result.status, "failed", JSON.stringify(result));
      const recovery = result.recovery as JsonObject;
      assert.equal(recovery.action, "reconcile_lease_owner");
      assert.equal(recovery.execution_authority_granted, false);
      assert.equal(JSON.stringify(result).includes("active-key"), false);
      assert.deepEqual(await store.loadAuthority(), before);
    }
  });

  test(`${provider}: a claimed Todo can explain a missing actor without supplying one`, async () => {
    const store = await createSeededStore(provider, { claimed_by: "agent-a" }, [
      {
        todo_id: "todo_a", owner: "agent-a", idempotency_key: "private-lease-key",
        version: 2, lease_epoch: 1, status: "active", expires_at: "2026-09-06T00:00:00Z", write_scopes: [],
      },
    ]);
    const before = await store.loadAuthority();
    for (const command of ["complete", "supersede"] as const) {
      const input = terminalInput({ command, operation_id: command, registered_agents: ["agent-a"] });
      const result = await executeCoordinationTodoTerminalLifecycle(store, input);
      assert.equal(result.reason_code, "actor_required");
      assert.equal(result.status, "failed");
      const recovery = result.recovery as JsonObject;
      assert.equal(recovery?.reason_code, "actor_required");
      assert.equal(recovery.execution_authority_granted, false);
      assert.match(String(recovery.reason), /--agent-id/);
      assert.match(String(recovery.reason), /--claim-operation-id/);
      assert.doesNotMatch(JSON.stringify(recovery), /agent-a|private-lease-key/);
      for (const override of [
        { lease_idempotency_key: "stale", lease_expected_version: 1 },
        { registered_agents: [] },
      ]) {
        const rejected = await executeCoordinationTodoTerminalLifecycle(store, { ...input, ...override });
        assert.equal(rejected.status, "failed");
        assert.equal(rejected.recovery, undefined);
      }
      assert.deepEqual(await store.loadAuthority(), before);
    }
  });

  test(`${provider}: actorless hard_lease complete and supersede distinguish unscoped success from fenced writes`, async () => {
    for (const command of ["complete", "supersede"] as const) {
      for (const registeredAgents of [[], ["agent-a"]] as const) {
        const store = await createSeededStore(provider, { claimed_by: undefined });
        const before = await store.loadAuthority();
        const result = await executeCoordinationTodoTerminalLifecycle(
          store,
          terminalInput({
            command,
            operation_id: `term-${command}-${registeredAgents.length}`,
            registered_agents: [...registeredAgents],
          }),
        );
        if (registeredAgents.length === 0) {
          assert.equal(result.status, "applied", JSON.stringify(result));
          assert.equal(result.recovery, undefined);
          assert.notDeepEqual(await store.loadAuthority(), before);
          continue;
        }
        assert.equal(result.status, "failed", JSON.stringify(result));
        assert.equal(result.reason_code, "handoff_mode_requires_lease", JSON.stringify(result));
        assert.equal(result.handoff_mode, "hard_lease");
        const recovery = result.recovery as JsonObject;
        assert.equal(recovery.action, "resolve_acquire_rejection");
        assert.equal(recovery.execution_authority_granted, false);
        assert.equal(recovery.reason_code, "actor_required");
        assert.deepEqual(await store.loadAuthority(), before);
      }

      // Explicit stale proof never receives actorless missing-proof recovery.
      const staleStore = await createSeededStore(provider, { claimed_by: undefined });
      const staleBefore = await staleStore.loadAuthority();
      const staleResult = await executeCoordinationTodoTerminalLifecycle(
        staleStore,
        terminalInput({
          command,
          operation_id: `term-stale-${command}`,
          registered_agents: [],
          lease_idempotency_key: "stale-proof-key",
          lease_expected_version: 1,
        }),
      );
      assert.equal(staleResult.status, "failed", JSON.stringify(staleResult));
      assert.equal(staleResult.reason_code, "handoff_mode_requires_lease");
      assert.equal(staleResult.recovery, undefined);
      assert.deepEqual(await staleStore.loadAuthority(), staleBefore);

      // Active lease divergence never receives actorless missing-proof recovery.
      const activeStore = await createSeededStore(provider, { claimed_by: undefined }, [
        {
          todo_id: "todo_a",
          owner: "agent-a",
          idempotency_key: "live-key",
          version: 2,
          lease_epoch: 1,
          status: "active",
          expires_at: "2026-09-06T00:00:00Z",
          write_scopes: [],
        },
      ]);
      const activeBefore = await activeStore.loadAuthority();
      const activeResult = await executeCoordinationTodoTerminalLifecycle(
        activeStore,
        terminalInput({
          command,
          operation_id: `term-active-${command}`,
          registered_agents: ["agent-a"],
        }),
      );
      assert.equal(activeResult.status, "failed", JSON.stringify(activeResult));
      assert.equal(activeResult.reason_code, "lease_fence_required");
      assert.equal(activeResult.recovery, undefined);
      assert.deepEqual(await activeStore.loadAuthority(), activeBefore);
    }

    // User-role items keep their own decision/gate boundary.
    const userStore = await createSeededStore(provider, {
      role: "user",
      task_class: "user_action",
      claimed_by: undefined,
    });
    const userResult = await executeCoordinationTodoTerminalLifecycle(
      userStore,
      terminalInput({
        command: "complete",
        operation_id: "term-user-action",
        registered_agents: ["agent-a"],
      }),
    );
    assert.equal(userResult.status, "failed", JSON.stringify(userResult));
    assert.equal(userResult.reason_code, "handoff_mode_requires_lease");
    assert.equal(userResult.recovery, undefined);
  });
}
