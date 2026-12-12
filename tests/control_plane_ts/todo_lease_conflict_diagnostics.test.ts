import assert from "node:assert/strict";
import {mkdtemp, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";

import type {AuthorityStore} from "../../loopx/control_plane/coordination/authority_store.ts";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {SqliteAuthorityStore} from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {sqliteRuntimeIdentity} from "../../loopx/control_plane/coordination/sqlite_runtime.ts";
import {coordinationTodoReadModel} from "../../loopx/control_plane/coordination/coordination_projection.ts";
import {TODO_DOMAIN_READ_RECORD_SCHEMA} from "../../loopx/control_plane/coordination/coordination_state_contract.ts";
import {executeCoordinationTodoUpdate, type CoordinationTodoUpdateInput} from "../../loopx/control_plane/coordination/todo_update.ts";
import {executeCoordinationTodoClaim} from "../../loopx/control_plane/coordination/todo_claim.ts";
import {executeCanonicalTaskLeaseLifecycle} from "../../loopx/control_plane/coordination/task_lease_lifecycle.ts";
import {executeCanonicalTaskLeaseAcquire} from "../../loopx/control_plane/coordination/task_lease_acquire.ts";
import {authoritativeLeaseConflictDiagnostics} from "../../loopx/control_plane/coordination/lease_conflict_diagnostics.ts";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";

const GOAL = "conflict-diagnostics";
const TODO = "todo_work";
const NOW = new Date("2026-10-01T10:00:00Z");
const EXPIRES = "2026-10-01T12:00:00Z";
const sqliteSkip = sqliteRuntimeIdentity().sqlite_authority_qualified
  ? false : "requires the qualified SQLite runtime";

async function seedFixture(
  t: test.TestContext,
  provider: "file" | "sqlite",
  options: {owner?: string; leaseStatus?: "active" | "released" | null; todoStatus?: string} = {},
) {
  const root = await mkdtemp(join(tmpdir(), `loopx-lease-diag-${provider}-`));
  t.after(() => rm(root, {recursive: true, force: true}));
  const store: AuthorityStore = provider === "file"
    ? new FileAuthorityStore(root, GOAL)
    : new SqliteAuthorityStore(root, GOAL);
  const owner = options.owner ?? "agent-a";
  const todoStatus = options.todoStatus ?? "open";
  const todo: JsonObject = {
    schema_version: "todo_item_v0",
    todo_id: TODO,
    source_section: "Agent Todo",
    role: "agent",
    status: todoStatus,
    done: todoStatus === "deferred",
    archive_state: "active",
    claimed_by: owner,
    text: "Deliver lease diagnostics",
    task_class: "advancement_task",
    ...(todoStatus === "deferred" ? {resume_when: "resume_at:2026-10-01T09:00:00Z"} : {}),
  };
  const lease: JsonObject | null = options.leaseStatus === null ? null : {
    schema_version: "task_lease_v0",
    goal_id: GOAL,
    todo_id: TODO,
    owner,
    idempotency_key: "secret-holder-key",
    version: 4,
    lease_epoch: 2,
    status: options.leaseStatus ?? "active",
    expires_at: EXPIRES,
    write_scopes: [],
  };
  const seeded = await store.commitAuthority({
    operation_id: "seed",
    expected_provider_revision: null,
    events: [],
    receipts: [],
    next_projection: {
      goal_id: GOAL,
      handoff_mode: "hard_lease",
      todos: [todo],
      leases: lease ? [lease] : [],
      todo_read_model: coordinationTodoReadModel([todo], TODO_DOMAIN_READ_RECORD_SCHEMA),
    },
  });
  assert.equal(seeded.status, "applied", JSON.stringify(seeded));
  const head = await store.loadAuthority();
  assert.equal(head.status, "loaded");
  if (head.status !== "loaded") throw new Error("missing seeded head");
  return {store, head};
}

function baseUpdate(overrides: Partial<CoordinationTodoUpdateInput> = {}): CoordinationTodoUpdateInput {
  return {
    goal_id: GOAL,
    todo_id: TODO,
    expected_role: "agent",
    actor_agent_id: "agent-a",
    registered_agents: ["agent-a", "agent-b"],
    operation_id: "op-1",
    patch: {},
    clear_fields: [],
    dry_run: false,
    now: NOW,
    ...overrides,
  };
}

for (const provider of ["file", "sqlite"] as const) {
  const providerTest = (name: string, run: (t: test.TestContext) => Promise<void>) =>
    test(name, {skip: provider === "sqlite" && sqliteSkip}, run);

  providerTest(`${provider}: same-owner leased status, defer/resume and metadata succeed without manual proof`, async t => {
    const {store} = await seedFixture(t, provider);
    const copy = await executeCoordinationTodoUpdate(store, baseUpdate({
      operation_id: "copy",
      patch: {note: "Updated progress"},
      planning_intent: {priority: "P1", evidence: "evidence:checked"},
    }));
    assert.equal(copy.status, "applied", JSON.stringify(copy));

    const deferred = await executeCoordinationTodoUpdate(store, baseUpdate({
      operation_id: "defer",
      planning_intent: {
        status: "deferred",
        resume_when: "resume_at:2026-10-02T00:00:00Z",
        reason: "Waiting for dependency",
      },
    }));
    assert.equal(deferred.status, "applied", JSON.stringify(deferred));
    assert.equal((deferred.deferred_transition as JsonObject).lease_retirement, "released");

    const resumed = await executeCoordinationTodoUpdate(store, baseUpdate({
      operation_id: "resume",
      planning_intent: {status: "open", clear_resume_when: true, reason: "Dependency ready"},
    }));
    assert.equal(resumed.status, "applied", JSON.stringify(resumed));

    const reqs = await executeCoordinationTodoUpdate(store, baseUpdate({
      operation_id: "reqs",
      planning_intent: {required_write_scopes: ["loopx/control_plane/**"]},
    }));
    assert.equal(reqs.status, "applied", JSON.stringify(reqs));
  });

  providerTest(`${provider}: foreign active holder reports authoritative state and actionable command without leaking secret key`, async t => {
    const {store, head} = await seedFixture(t, provider, {owner: "agent-a", leaseStatus: "active"});
    const updateRefused = await executeCoordinationTodoUpdate(store, baseUpdate({
      actor_agent_id: "agent-b",
      patch: {note: "Foreign edit"},
    }));
    assert.equal(updateRefused.status, "failed");
    assert.equal(updateRefused.reason_code, "update_owner_mismatch");
    assert.equal(updateRefused.todo_id, TODO);
    assert.equal(updateRefused.current_status, "open");
    assert.equal(updateRefused.lease_owner, "agent-a");
    assert.equal(updateRefused.lease_version, 4);
    assert.equal(updateRefused.lease_expires_at, EXPIRES);
    assert.equal(updateRefused.provider_revision, head.provider_revision);
    assert.match(String(updateRefused.next_action_command), /^loopx task-lease inspect /);
    assert.match(String(updateRefused.reason), /agent-a/);
    assert.equal(JSON.stringify(updateRefused).includes("secret-holder-key"), false);

    const claimRefused = await executeCoordinationTodoClaim(store, {
      goal_id: GOAL,
      todo_id: TODO,
      expected_role: "agent",
      claimed_by: "agent-b",
      actor_agent_id: "agent-b",
      registered_agents: ["agent-a", "agent-b"],
      operation_id: "foreign-claim",
      manage_execution: true,
      dry_run: false,
      now: NOW,
    });
    assert.equal(claimRefused.status, "failed");
    assert.equal(claimRefused.todo_id, TODO);
    assert.equal(claimRefused.current_status, "open");
    assert.equal(claimRefused.lease_owner, "agent-a");
    assert.equal(claimRefused.lease_version, 4);
    assert.equal(claimRefused.lease_expires_at, EXPIRES);
    assert.equal(claimRefused.provider_revision, head.provider_revision);
    assert.match(String(claimRefused.next_action_command), /^loopx task-lease inspect /);
    assert.equal(JSON.stringify(claimRefused).includes("secret-holder-key"), false);

    const acquireRefused = await executeCanonicalTaskLeaseAcquire(store, {
      goal_id: GOAL,
      todo_id: TODO,
      owner: "agent-b",
      idempotency_key: "foreign-acquire-key",
      expected_version: 4,
      ttl_seconds: 600,
      write_scopes: [],
      registered_agents: ["agent-a", "agent-b"],
      now: NOW,
    });
    assert.equal(acquireRefused.status, "failed");
    assert.equal(acquireRefused.todo_id, TODO);
    assert.equal(acquireRefused.lease_owner, "agent-a");
    assert.equal(acquireRefused.lease_version, 4);
    assert.equal(acquireRefused.lease_expires_at, EXPIRES);
    assert.equal(acquireRefused.provider_revision, head.provider_revision);
    assert.match(String(acquireRefused.next_action_command), /^loopx task-lease inspect /);
    assert.equal(JSON.stringify(acquireRefused).includes("secret-holder-key"), false);
  });

  providerTest(`${provider}: an outdated claim must not retry with a different lease duration`, async t => {
    const {store} = await seedFixture(t, provider, {leaseStatus: "released"});
    const rejected = await executeCoordinationTodoClaim(store, {
      goal_id: GOAL,
      todo_id: TODO,
      expected_role: "agent",
      claimed_by: "agent-a",
      actor_agent_id: "agent-a",
      registered_agents: ["agent-a"],
      operation_id: "old-lease",
      lease_request: {idempotency_key: "caller-request", expected_version: 2, ttl_seconds: 300},
      dry_run: false,
      now: NOW,
    });
    assert.equal(rejected.reason_code, "version_mismatch", JSON.stringify(rejected));
    assert.equal(rejected.next_action_command, `loopx task-lease inspect --goal-id ${GOAL} --todo-id ${TODO}`);
  });

  providerTest(`${provider}: stale Todo writes need a fresh read while exact lease renewals can be retried`, async t => {
    const {store, head} = await seedFixture(t, provider, {owner: "agent-a", leaseStatus: "active"});
    const staleRev = await executeCoordinationTodoUpdate(store, baseUpdate({
      expected_provider_revision: "stale-rev-0",
      patch: {note: "Stale CAS edit"},
    }));
    assert.equal(staleRev.status, "failed");
    assert.equal(staleRev.reason_code, "provider_revision_mismatch");
    assert.equal(staleRev.todo_id, TODO);
    assert.equal(staleRev.current_status, "open");
    assert.equal(staleRev.lease_owner, "agent-a");
    assert.equal(staleRev.lease_version, 4);
    assert.equal(staleRev.lease_expires_at, EXPIRES);
    assert.equal(staleRev.provider_revision, head.provider_revision);
    const inspect = `loopx todo list --goal-id ${GOAL} --todo-id ${TODO}`;
    assert.equal(staleRev.next_action_command, inspect);
    const staleClaim = await executeCoordinationTodoClaim(store, {
      goal_id: GOAL,
      todo_id: TODO,
      expected_role: "agent",
      claimed_by: "agent-a",
      actor_agent_id: "agent-a",
      registered_agents: ["agent-a", "agent-b"],
      operation_id: "stale-claim",
      expected_provider_revision: "stale-rev-0",
      manage_execution: true,
      dry_run: false,
      now: NOW,
    });
    assert.equal(staleClaim.reason_code, "provider_revision_mismatch");
    assert.equal(staleClaim.next_action_command, inspect);
    assert.equal(JSON.stringify(staleRev).includes("secret-holder-key"), false);

    const staleRenew = await executeCanonicalTaskLeaseLifecycle(store, {
      operation: "renew",
      goal_id: GOAL,
      todo_id: TODO,
      owner: "agent-a",
      idempotency_key: "secret-holder-key",
      expected_version: 2,
      ttl_seconds: 900,
      registered_agents: ["agent-a", "agent-b"],
      now: NOW,
    });
    assert.equal(staleRenew.status, "failed");
    assert.equal(staleRenew.reason_code, "version_mismatch");
    assert.equal(staleRenew.todo_id, TODO);
    assert.equal(staleRenew.current_status, "open");
    assert.equal(staleRenew.lease_owner, "agent-a");
    assert.equal(staleRenew.lease_version, 4);
    assert.equal(staleRenew.lease_expires_at, EXPIRES);
    assert.equal(staleRenew.provider_revision, head.provider_revision);
    assert.ok(String(staleRenew.next_action_command).includes("--expected-version 4"));

    const statusUnsupported = await executeCoordinationTodoUpdate(store, baseUpdate({
      lease_idempotency_key: "secret-holder-key",
      lease_expected_version: 4,
      planning_intent: {status: "deferred", resume_when: "resume_at:2026-10-02T00:00:00Z"},
    }));
    assert.equal(statusUnsupported.reason_code, "update_lease_status_transition_unsupported");
    assert.equal(statusUnsupported.lease_owner, "agent-a");
    assert.equal(statusUnsupported.lease_version, 4);
    assert.equal(statusUnsupported.provider_revision, head.provider_revision);
    assert.ok(String(statusUnsupported.next_action_command).includes("--status deferred"));
    assert.ok(String(statusUnsupported.next_action_command).includes("--reason"));
  });

  providerTest(`${provider}: stale scoped task-lease acquire preserves scopes/worktree/ttl or falls back to inspect when bound worktree path is unavailable`, async t => {
    const {store, head} = await seedFixture(t, provider, {owner: "agent-a", leaseStatus: "released"});
    const workspace = {
      host: "a".repeat(64),
      common_directory: "b".repeat(64),
      worktree: "c".repeat(64),
      repository: "git:github.com/example/project",
    };

    const scopedStale = await executeCanonicalTaskLeaseAcquire(store, {
      goal_id: GOAL,
      todo_id: TODO,
      owner: "agent-a",
      idempotency_key: "scoped-retry-key",
      expected_version: 2,
      ttl_seconds: 900,
      write_scopes: ["loopx/control_plane/**", "tests/control_plane/**"],
      write_worktree: "/tmp/loopx worker a",
      write_workspace: workspace,
      registered_agents: ["agent-a", "agent-b"],
      now: NOW,
    });
    assert.equal(scopedStale.status, "failed");
    assert.equal(scopedStale.reason_code, "version_mismatch");
    assert.equal(scopedStale.lease_version, 4);
    assert.equal(scopedStale.provider_revision, head.provider_revision);
    assert.equal(
      scopedStale.next_action_command,
      "loopx task-lease acquire --goal-id conflict-diagnostics --todo-id todo_work "
        + "--owner agent-a --idempotency-key scoped-retry-key "
        + "--write-scope 'loopx/control_plane/**' --write-scope 'tests/control_plane/**' "
        + "--write-worktree '/tmp/loopx worker a' --expected-version 4 --ttl-seconds 900",
    );
    assert.equal(JSON.stringify(scopedStale).includes("secret-holder-key"), false);

    // When a bound write_workspace lacks its original CLI --write-worktree path,
    // fail closed to read-only inspect instead of emitting an incomplete acquire.
    const missingWorktreePath = await executeCanonicalTaskLeaseAcquire(store, {
      goal_id: GOAL,
      todo_id: TODO,
      owner: "agent-a",
      idempotency_key: "scoped-retry-key-no-path",
      expected_version: 2,
      ttl_seconds: 900,
      write_scopes: ["loopx/control_plane/**"],
      write_workspace: workspace,
      registered_agents: ["agent-a", "agent-b"],
      now: NOW,
    });
    assert.equal(missingWorktreePath.status, "failed");
    assert.equal(missingWorktreePath.reason_code, "version_mismatch");
    assert.equal(missingWorktreePath.lease_version, 4);
    assert.equal(
      missingWorktreePath.next_action_command,
      "loopx task-lease inspect --goal-id conflict-diagnostics --todo-id todo_work",
    );
  });
}

test("authoritativeLeaseConflictDiagnostics falls back to read-only inspect when acquire request context is incomplete", () => {
  const baseInput = {
    command: "task_lease_acquire" as const,
    goal_id: GOAL,
    todo_id: TODO,
    reason_code: "version_mismatch",
    todo: {status: "open"},
    lease: {
      owner: "agent-a",
      idempotency_key: "secret-holder-key",
      version: 4,
      status: "released",
      expires_at: EXPIRES,
    },
    provider_revision: "rev-4",
    now: NOW,
    owner: "agent-a",
    idempotency_key: "new-key",
    ttl_seconds: 900,
  };

  // A bad calendar date must not be treated as an expired grant.
  const invalid = authoritativeLeaseConflictDiagnostics({
    ...baseInput,
    lease: {...baseInput.lease, status: "active", expires_at: "2026-02-30T10:00:00Z"},
    acquire_request_context: {write_scopes: []},
  });
  assert.equal(invalid.next_action_command, `loopx task-lease inspect --goal-id ${GOAL} --todo-id ${TODO}`);

  // Omitted acquire_request_context must never synthesize an unscoped acquire.
  const omitted = authoritativeLeaseConflictDiagnostics(baseInput);
  assert.equal(
    omitted.next_action_command,
    "loopx task-lease inspect --goal-id conflict-diagnostics --todo-id todo_work",
  );

  // Bound worktree without path must also fall back to read-only inspect.
  const boundWithoutPath = authoritativeLeaseConflictDiagnostics({
    ...baseInput,
    acquire_request_context: {
      write_scopes: ["loopx/**"],
      write_workspace_bound: true,
      write_worktree: null,
      ttl_seconds: 900,
    },
  });
  assert.equal(
    boundWithoutPath.next_action_command,
    "loopx task-lease inspect --goal-id conflict-diagnostics --todo-id todo_work",
  );

  // Worktree path without scopes must fall back to read-only inspect.
  const worktreeWithoutScopes = authoritativeLeaseConflictDiagnostics({
    ...baseInput,
    acquire_request_context: {
      write_scopes: [],
      write_worktree: "/tmp/worker-a",
      ttl_seconds: 900,
    },
  });
  assert.equal(
    worktreeWithoutScopes.next_action_command,
    "loopx task-lease inspect --goal-id conflict-diagnostics --todo-id todo_work",
  );

  // Dash-prefixed scope uses --write-scope=<value> so argparse does not misread it as a flag.
  const dashPrefixed = authoritativeLeaseConflictDiagnostics({
    ...baseInput,
    acquire_request_context: {
      write_scopes: ["-docs/**", "src/**"],
      write_worktree: "/tmp/worker-a",
      ttl_seconds: 900,
    },
  });
  assert.equal(
    dashPrefixed.next_action_command,
    "loopx task-lease acquire --goal-id conflict-diagnostics --todo-id todo_work "
      + "--owner agent-a --idempotency-key new-key "
      + "'--write-scope=-docs/**' --write-scope 'src/**' "
      + "--write-worktree /tmp/worker-a --expected-version 4 --ttl-seconds 900",
  );
});
