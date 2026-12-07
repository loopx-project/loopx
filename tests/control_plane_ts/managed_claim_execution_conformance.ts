import assert from "node:assert/strict";
import test from "node:test";
import type {AuthorityStore} from "../../loopx/control_plane/coordination/authority_store.ts";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import type {AuthorityStoreConformanceFactory} from "./authority_store_conformance.ts";
import {executeCoordinationTodoClaim as claim} from "../../loopx/control_plane/coordination/todo_claim.ts";
import {executeCoordinationTodoTerminalLifecycle as complete} from "../../loopx/control_plane/coordination/todo_terminal_lifecycle.ts";
import {executeCoordinationTodoUpdate as update} from "../../loopx/control_plane/coordination/todo_update.ts";
import {executeCanonicalTaskLeaseLifecycle as maintain} from "../../loopx/control_plane/coordination/task_lease_lifecycle.ts";
import {prepareCoordinationProjectionCommit} from "../../loopx/control_plane/coordination/coordination_projection.ts";
import {todoUpdateLeaseRecovery} from "../../loopx/control_plane/coordination/task_lease_proof.ts";
import {authorityProjectionFixture} from "./authority_projection_fixture.ts";

async function loaded(store: AuthorityStore) {
  const value = await store.loadAuthority();
  if (value.status !== "loaded") throw new Error("synthetic authority unavailable");
  return value;
}
export function registerManagedClaimExecutionConformance(provider: string, factory: AuthorityStoreConformanceFactory) {
  async function setup(t: test.TestContext, mode = "hard_lease") {
    const {store} = await factory(t);
    const projection = authorityProjectionFixture("goal-a", [{todo_id: "todo_managed", role: "agent",
      status: "open", done: false, archive_state: "active", text: "Deliver validated output",
      task_class: "advancement_task", required_write_scopes: ["src/**"]}], [], "native", {handoff_mode: mode});
    assert.equal((await store.commitAuthority({operation_id: "seed", expected_provider_revision: null,
      next_projection: projection, events: [], receipts: []})).status, "applied");
    const now = new Date("2026-09-13T10:00:00Z");
    // The expiry and renewal scenarios below use a fixed 45-minute lease.
    const request = {goal_id: "goal-a", todo_id: "todo_managed", claimed_by: "agent-a", actor_agent_id: "agent-a",
      expected_role: "agent", registered_agents: ["agent-a", "agent-b"], operation_id: "claim-a",
      manage_execution: true, ttl_seconds: 45 * 60, dry_run: false, now};
    const progress = {goal_id: request.goal_id, todo_id: request.todo_id, actor_agent_id: "agent-a",
      expected_role: "agent", registered_agents: request.registered_agents, operation_id: "progress-a",
      patch: {note: "Validated progress"}, clear_fields: [], dry_run: false, now,
      claim_operation_id: request.operation_id};
    return {store, request, progress};
  }
  function completion(request: Awaited<ReturnType<typeof setup>>["request"]) {
    return {goal_id: request.goal_id, todo_id: request.todo_id, actor_agent_id: "agent-a",
      expected_role: "agent" as const, registered_agents: request.registered_agents, command: "complete" as const,
      operation_identity: {kind: "completion_turn" as const}, claim_operation_id: request.operation_id,
      lifecycle_grants: [], authority_reason: null, decision_outcome: null,
      lease_idempotency_key: null, lease_expected_version: null, allow_user_gate_auto_acquire: false,
      requested_no_followup: false, requested_completion_turn_key: "original-turn",
      requested_completion_identity_source: "turn_settlement" as const, linked_successor_todo_ids: [],
      successor_intents: [], note: null, evidence: "evidence:validated-output", reason: null,
      clear_claim: false, validation_declaration: null, validation_receipt: null,
      completion_policy_request: null, dry_run: false, now: request.now};
  }
  test(`${provider} managed execution: current claims require the original checkout`, async t => {
    const {store, request, progress} = await setup(t);
    const before = await loaded(store);
    const todo = (before.head.todos as JsonObject[])[0]!;
    const repository = "git:github.com/example/project";
    assert.equal((await store.commitAuthority(prepareCoordinationProjectionCommit({goal_id: request.goal_id,
      operation_id: "declare-code", expected_provider_revision: before.provider_revision, projection: before.head,
      mutations: [{kind: "todo_upsert", todo: {...todo, task_domain: "code", task_repository: repository}}]}))).status, "applied");
    const workspace = {host: "1".repeat(64), common_directory: "2".repeat(64), worktree: "3".repeat(64), repository};
    const observed: (readonly string[] | undefined)[] = [];
    const observe = async (scopes?: readonly string[]) => {
      observed.push(scopes);
      return workspace;
    };
    const accepted = await claim(store, request, undefined, observe);
    assert.equal(accepted.status, "applied", JSON.stringify(accepted));
    assert.deepEqual(observed, [["src/**"]]);
    assert.deepEqual((accepted.lease as JsonObject).write_workspace, workspace);
    const current = await loaded(store);
    const other = async () => ({...workspace, worktree: "4".repeat(64)});
    const next = {...request, operation_id: "continue-current-execution",
      now: new Date(request.now.valueOf() + 31 * 60_000)};
    const blockedReplay = await claim(store, request, undefined, other);
    assert.equal(blockedReplay.reason_code, "lease_workspace_divergence");
    assert.ok(blockedReplay.original_receipt);
    assert.equal((await claim(store, request)).reason_code, "lease_workspace_divergence");
    assert.equal((await claim(store, next, undefined, other)).reason_code, "lease_workspace_divergence");
    assert.equal((await update(store, progress, undefined, other)).reason_code,
      "lease_workspace_divergence");
    assert.equal((await complete(store, completion(request), undefined, undefined, undefined, other)).reason_code,
      "lease_workspace_divergence");
    assert.deepEqual(await loaded(store), current);
    assert.equal((await store.readReceipt(next.operation_id)).status, "missing");
    assert.equal((await claim(store, request, undefined, observe)).status, "replayed");
    assert.deepEqual(await loaded(store), current);
    const renewed = await claim(store, next, undefined, observe);
    assert.equal(renewed.status, "applied");
    assert.equal((renewed.lease as JsonObject).version, Number((accepted.lease as JsonObject).version) + 1);
    assert.deepEqual((renewed.lease as JsonObject).write_workspace, workspace);
    assert.equal((await update(store, progress, undefined, observe)).status, "applied");
    assert.equal((await complete(store, completion(request), undefined, undefined, undefined, observe)).status, "applied");
    assert.deepEqual(observed, [["src/**"], undefined, undefined, undefined, undefined]);
  });
  test(`${provider} managed execution: a failed worktree observation cannot grant or assign work`, async t => {
    const {store, request} = await setup(t);
    const before = await loaded(store);
    const todo = (before.head.todos as JsonObject[])[0]!;
    assert.equal((await store.commitAuthority(prepareCoordinationProjectionCommit({goal_id: request.goal_id,
      operation_id: "declare-code", expected_provider_revision: before.provider_revision, projection: before.head,
      mutations: [{kind: "todo_upsert", todo: {...todo, task_domain: "code", task_repository: "git:github.com/example/project"}}]}))).status, "applied");
    const declared = await loaded(store);
    const rejected = await claim(store, request, undefined, async () => {throw new Error("Physical isolation unavailable");});
    assert.equal(rejected.reason_code, "invalid_coordination_task_lease");
    assert.deepEqual(await loaded(store), declared);
    assert.equal((await store.readReceipt(request.operation_id)).status, "missing");
    const legacy = await setup(t);
    const unchanged = await claim(legacy.store, legacy.request, undefined, async () => {throw new Error("Non-code work must keep shared-state exclusion");});
    assert.equal(unchanged.status, "applied");
    assert.equal((unchanged.lease as JsonObject).write_workspace, undefined);
  });
  test(`${provider} managed execution: terminal recovery uses ordinary claim admission without effects`, async t => {
    for (const active of [false, true]) {
      const {store, request} = await setup(t);
      if (active) assert.equal((await claim(store, request)).status, "applied");
      const original = {...completion(request), claim_operation_id: undefined};
      const before = await loaded(store);
      const rejected = await complete(store, original);
      assert.equal(rejected.status, "failed");
      assert.equal(rejected.reason_code, active ? "lease_fence_required" : "handoff_mode_requires_lease");
      const recovery = rejected.recovery as JsonObject;
      assert.equal(recovery.action, "claim_task");
      assert.equal(recovery.execution_authority_granted, false);
      assert.deepEqual((recovery.claim as JsonObject).cli_args, ["todo", "claim", "--goal-id", request.goal_id,
        "--todo-id", request.todo_id, "--agent-id", "agent-a", "--claimed-by", "agent-a"]);
      assert.deepEqual((recovery.retry as JsonObject).requires_flags, ["--claim-operation-id"]);
      assert.equal(recovery.inspect, undefined);
      assert.equal(recovery.acquire, undefined);
      assert.deepEqual(await loaded(store), before, "the completion refusal and its claim preview never write");
      const prepared = await claim(store, {...request, operation_id: "prepared-after-refusal"});
      assert.ok(["applied", "no_change"].includes(String(prepared.status)), JSON.stringify(prepared));
      const retry = {...original, claim_operation_id: String(prepared.claim_operation_id)};
      assert.equal((await complete(store, retry)).status, "applied");
      const done = await loaded(store);
      assert.equal((done.head.leases as JsonObject[])[0]!.status, "released");
      assert.equal((await complete(store, retry)).status, "replayed");
      assert.deepEqual(await loaded(store), done, "recovery keeps the original terminal identity and releases once");
    }
  });
  test(`${provider} managed execution: terminal advice does not replace explicit proof or bypass task blockers`, async t => {
    for (const scenario of ["explicit-proof", "foreign-holder", "excluded", "blocked", "independent-todo"]) {
      const {store, request} = await setup(t);
      let original = {...completion(request), claim_operation_id: undefined} as Parameters<typeof complete>[1];
      if (scenario === "explicit-proof") original = {...original, lease_idempotency_key: "unproven-key"};
      if (scenario === "foreign-holder") {
        assert.equal((await claim(store, {...request, actor_agent_id: "agent-b", claimed_by: "agent-b"})).status, "applied");
      }
      if (["excluded", "blocked", "independent-todo"].includes(scenario)) {
        const head = await loaded(store); const todo = (head.head.todos as JsonObject[])[0]!;
        const change = scenario === "excluded" ? {...todo, excluded_agents: ["agent-a"]}
          : scenario === "blocked" ? {...todo, status: "blocked"}
          : {...todo, todo_id: "todo_other", text: "Independent work without hard write_scope conflict"};
        assert.equal((await store.commitAuthority(prepareCoordinationProjectionCommit({goal_id: request.goal_id,
          operation_id: "prepare-blocker", expected_provider_revision: head.provider_revision, projection: head.head,
          mutations: [{kind: "todo_upsert", todo: change}]}))).status, "applied");
        if (scenario === "independent-todo") assert.equal((await claim(store, {...request, todo_id: "todo_other",
          actor_agent_id: "agent-b", claimed_by: "agent-b", operation_id: "occupy-scope"})).status, "applied");
      }
      const before = await loaded(store); const result = await complete(store, original);
      assert.equal(result.status, "failed", scenario);
      if (scenario === "independent-todo") {
        assert.equal((result.recovery as JsonObject | undefined)?.action, "claim_task", scenario);
      } else {
        assert.notEqual((result.recovery as JsonObject | undefined)?.action, "claim_task", scenario);
      }
      if (scenario === "explicit-proof") assert.equal(result.recovery, undefined);
      assert.deepEqual(await loaded(store), before, scenario);
    }
  });
  test(`${provider} managed execution: unavailable recovery observation retains the original terminal refusal`, async t => {
    const {store, request} = await setup(t); const before = await loaded(store);
    const unavailable = new Proxy(store, {get(target, key) {
      if (key === "readReceipt") return async (id: string) => {
        if (id.startsWith("terminal-claim-preview-")) throw new Error("synthetic observation unavailable");
        return target.readReceipt(id);
      };
      const value = Reflect.get(target, key, target);
      return typeof value === "function" ? value.bind(target) : value;
    }});
    const result = await complete(unavailable, {...completion(request), claim_operation_id: undefined});
    assert.equal(result.reason_code, "handoff_mode_requires_lease");
    assert.equal(result.recovery, undefined);
    assert.deepEqual(await loaded(store), before);
  });
  test(`${provider} managed execution: supersede never recommends an unsupported claim-reference retry`, async t => {
    const {store, request} = await setup(t);
    const before = await loaded(store);
    const rejected = await complete(store, {...completion(request), command: "supersede" as const,
      claim_operation_id: undefined, operation_identity: {kind: "explicit" as const, operation_id: "terminal-supersede"},
      requested_completion_turn_key: null, reason: "Continue through declared successor work"});
    assert.equal(rejected.status, "failed");
    assert.equal(rejected.recovery, undefined);
    assert.deepEqual(await loaded(store), before);
  });
  test(`${provider} managed execution: ordinary claim/progress carry one execution, renew only near expiry, recover without writes`, async t => {
    const {store, request, progress} = await setup(t);
    const before = await loaded(store);
    const preview = await claim(store, {...request, dry_run: true});
    assert.equal(preview.status, "planned", JSON.stringify(preview));
    assert.deepEqual(await loaded(store), before);
    const accepted = await claim(store, request);
    assert.equal(accepted.status, "applied", JSON.stringify(accepted));
    const original = accepted.lease as JsonObject;
    assert.deepEqual(original.write_scopes, []);
    assert.equal(original.expires_at, "2026-09-13T10:45:00Z");
    assert.equal(accepted.claim_operation_id, "claim-a");
    assert.equal((await update(store, progress)).status, "applied");
    let current = await loaded(store);
    assert.deepEqual((current.head.leases as JsonObject[])[0], original, "early activity never renews");
    const renewed = await update(store, {...progress, operation_id: "progress-near-expiry",
      patch: {note: "New validated evidence"}, now: new Date("2026-09-13T10:31:00Z")});
    assert.equal(renewed.status, "applied", JSON.stringify(renewed));
    current = await loaded(store);
    const lease = (current.head.leases as JsonObject[])[0]!;
    assert.equal(lease.version, 2); assert.equal(lease.lease_epoch, original.lease_epoch);
    assert.equal(lease.idempotency_key, original.idempotency_key);
    assert.equal(lease.expires_at, "2026-09-13T11:16:00Z");
    assert.equal((current.head.todos as JsonObject[])[0]!.note, "New validated evidence");
    assert.equal((await update(store, {...progress, operation_id: "progress-near-expiry",
      patch: {note: "New validated evidence"}, now: new Date("2026-09-13T10:55:00Z")})).status, "replayed");
    assert.deepEqual(await loaded(store), current, "lost response recovery cannot renew again");
    assert.equal((await claim(store, {...request, now: new Date("2026-09-13T10:55:00Z")})).status, "replayed");
    assert.deepEqual(await loaded(store), current, "claim replay is read-only");
  });
  test(`${provider} managed execution: missing/foreign/expired/replaced execution references cannot write or reacquire`, async t => {
    const {store, request, progress} = await setup(t);
    const accepted = await claim(store, request);
    const lease = accepted.lease as JsonObject;
    const before = await loaded(store);
    for (const change of [{claim_operation_id: "missing"}, {actor_agent_id: "agent-b"},
      {now: new Date("2026-09-13T10:45:00Z")},
      {lease_idempotency_key: lease.idempotency_key as string, lease_expected_version: 1}]) {
      assert.equal((await update(store, {...progress, ...change})).status, "failed");
      assert.deepEqual(await loaded(store), before);
    }
    const released = await maintain(store, {operation: "release", goal_id: request.goal_id, todo_id: request.todo_id,
      owner: "agent-a", idempotency_key: String(lease.idempotency_key), expected_version: 1,
      ttl_seconds: null, registered_agents: request.registered_agents, now: request.now});
    assert.equal(released.status, "applied", JSON.stringify(released));
    const replacement = await claim(store, {...request, operation_id: "new-execution"});
    assert.equal(replacement.status, "applied", JSON.stringify(replacement));
    const replaced = await loaded(store);
    assert.equal((await update(store, progress)).reason_code, "claim_execution_unavailable");
    assert.deepEqual(await loaded(store), replaced);
    assert.equal((await claim(store, request)).status, "failed", "old claim never revives retired execution");
  });
  test(`${provider} managed execution: expiry returns an explicit ordinary-claim recovery for update and completion`, async t => {
    for (const command of ["update", "complete"] as const) {
      const {store, request, progress} = await setup(t);
      const accepted = await claim(store, request);
      const now = new Date("2026-09-13T10:45:00Z");
      const original = {...(command === "update" ? progress : completion(request)), now};
      const execute = (input: typeof original) => command === "update"
        ? update(store, input as Parameters<typeof update>[1])
        : complete(store, input as Parameters<typeof complete>[1]);
      const before = await loaded(store);
      const rejected = await execute(original);
      assert.equal(rejected.reason_code, "claim_execution_unavailable");
      const recovery = rejected.recovery as JsonObject;
      assert.equal(recovery.action, "claim_task");
      assert.equal(recovery.lease_state, "expired");
      assert.equal(recovery.execution_authority_granted, false);
      assert.deepEqual((recovery.claim as JsonObject).cli_args, ["todo", "claim", "--goal-id", request.goal_id,
        "--todo-id", request.todo_id, "--agent-id", "agent-a", "--claimed-by", "agent-a"]);
      assert.equal((recovery.retry as JsonObject).command, `loopx todo ${command}`);
      assert.deepEqual((recovery.retry as JsonObject).requires_flags, ["--claim-operation-id"]);
      assert.equal(recovery.inspect, undefined, "expiry recovery needs no extra list or proof-copy step");
      assert.deepEqual(await loaded(store), before, "the refusal and claim preview cannot acquire or renew");
      const prepared = await claim(store, {...request, operation_id: "explicit-expiry-recovery", now});
      assert.equal(prepared.status, "applied");
      assert.notEqual((prepared.lease as JsonObject).idempotency_key, (accepted.lease as JsonObject).idempotency_key);
      assert.ok(Number((prepared.lease as JsonObject).lease_epoch) > Number((accepted.lease as JsonObject).lease_epoch));
      assert.equal((await execute(original)).reason_code, "claim_execution_unavailable",
        "a fresh grant never makes the expired reference valid");
      assert.equal((await execute({...original, claim_operation_id: String(prepared.claim_operation_id)})).status, "applied");
    }
  });
  test(`${provider} managed execution: explicit ttl_seconds controls expiry, final-third renewal, bounds and replay identity`, async t => {
    const {store, request, progress} = await setup(t);
    const before = await loaded(store);
    for (const invalid of [0, 86401]) {
      const rejected = await claim(store, {...request, operation_id: `bad-ttl-${invalid}`, ttl_seconds: invalid});
      assert.equal(rejected.status, "failed");
      assert.equal(rejected.reason_code, "invalid_coordination_todo_claim");
      assert.match(String(rejected.reason), /ttl seconds must be between 1 and 86400/);
      assert.deepEqual(await loaded(store), before);
    }
    const longClaim = await claim(store, {...request, operation_id: "claim-long-ttl", ttl_seconds: 7200});
    assert.equal(longClaim.status, "applied", JSON.stringify(longClaim));
    const lease = longClaim.lease as JsonObject;
    assert.equal(lease.acquire_ttl_seconds, 7200);
    assert.equal(lease.expires_at, "2026-09-13T12:00:00Z");
    const unchangedReplay = await claim(store, {
      ...request, operation_id: "claim-long-ttl", ttl_seconds: 7200, now: new Date("2026-09-13T10:30:00Z"),
    });
    assert.equal(unchangedReplay.status, "replayed");
    assert.equal((unchangedReplay.lease as JsonObject).acquire_ttl_seconds, 7200);
    const mismatchedReplay = await claim(store, {
      ...request, operation_id: "claim-long-ttl", ttl_seconds: 3600, now: new Date("2026-09-13T10:30:00Z"),
    });
    assert.equal(mismatchedReplay.status, "failed");
    assert.equal(mismatchedReplay.reason_code, "coordination_operation_identity_mismatch");
    // 10:31 is outside the final third of a 7200s lease (only 4440s left, > 2400s), so early update never renews;
    // 11:25 (only 2100s <= 2400s left) renews with the same 7200s TTL.
    assert.equal((await update(store, {...progress, claim_operation_id: "claim-long-ttl",
      operation_id: "early-long-progress", now: new Date("2026-09-13T10:31:00Z")})).status, "applied");
    let current = await loaded(store);
    assert.equal((current.head.leases as JsonObject[])[0]!.version, 1);
    assert.equal((await update(store, {...progress, claim_operation_id: "claim-long-ttl",
      operation_id: "late-long-progress", now: new Date("2026-09-13T11:25:00Z")})).status, "applied");
    current = await loaded(store);
    const renewed = (current.head.leases as JsonObject[])[0]!;
    assert.equal(renewed.version, 2);
    assert.equal(renewed.acquire_ttl_seconds, 7200);
    assert.equal(renewed.expires_at, "2026-09-13T13:25:00Z");
  });
  test(`${provider} managed execution: changed identity requires reconciliation instead of claim adoption`, async t => {
    for (const change of [{owner: "agent-b"}, {lease_epoch: 2, version: 2},
      {idempotency_key: "different-execution"}, {write_repository: "git:github.com/example/other"},
      {write_workspace: {host: "1".repeat(64), common_directory: "2".repeat(64), worktree: "3".repeat(64),
        repository: "git:github.com/example/project"}}, {status: "released"}]) {
      const {store, request, progress} = await setup(t);
      const accepted = await claim(store, request);
      const head = await loaded(store);
      assert.equal((await store.commitAuthority(prepareCoordinationProjectionCommit({goal_id: request.goal_id,
        operation_id: "change-execution", expected_provider_revision: head.provider_revision, projection: head.head,
        mutations: [{kind: "lease_upsert", lease: {...accepted.lease as JsonObject, ...change}}]}))).status, "applied");
      const before = await loaded(store);
      for (const result of [await update(store, {...progress, now: new Date("2026-09-13T10:45:00Z")}),
        await complete(store, {...completion(request), now: new Date("2026-09-13T10:45:00Z")})]) {
        assert.equal(result.reason_code, "claim_execution_unavailable");
        const recovery = result.recovery as JsonObject;
        assert.equal(recovery.action, "reconcile_lease_owner", JSON.stringify(change));
        assert.equal(recovery.execution_authority_granted, false);
        assert.equal(recovery.claim, undefined);
        assert.equal(recovery.retry, undefined);
      }
      assert.deepEqual(await loaded(store), before, "diagnostics preserve the changed authority");
    }
  });
  test(`${provider} managed execution: expiry recovery rechecks admission, current head and source without effects`, async t => {
    for (const scenario of ["excluded", "blocked", "head-race", "source-changed", "unavailable"]) {
      const {store, request, progress} = await setup(t);
      assert.equal((await claim(store, request)).status, "applied");
      const head = await loaded(store);
      if (scenario === "excluded" || scenario === "blocked") {
        const todo = (head.head.todos as JsonObject[])[0]!;
        assert.equal((await store.commitAuthority(prepareCoordinationProjectionCommit({goal_id: request.goal_id,
          operation_id: "restrict-task", expected_provider_revision: head.provider_revision, projection: head.head,
          mutations: [{kind: "todo_upsert", todo: scenario === "excluded"
            ? {...todo, excluded_agents: ["agent-a"]} : {...todo, status: "blocked"}}]}))).status, "applied");
      }
      let sourceReads = 0, previewReads = 0;
      const guarded = new Proxy(store, {get(target, key) {
        if (key === "readReceipt") return async (id: string) => {
          if (id.startsWith("claim-recovery-preview-")) {
            if (scenario === "unavailable") throw new Error("synthetic preview unavailable");
            if (scenario === "head-race" && ++previewReads === 1) {
              const current = await loaded(store);
              assert.equal((await store.commitAuthority({...current, operation_id: "concurrent-owner-change",
                expected_provider_revision: current.provider_revision, next_projection: {...current.head, revision_note: "changed"},
                events: [], receipts: []})).status, "applied");
            }
          }
          return target.readReceipt(id);
        };
        const value = Reflect.get(target, key, target);
        return typeof value === "function" ? value.bind(target) : value;
      }});
      const before = await loaded(store);
      const result = await update(guarded, {...progress, now: new Date("2026-09-13T10:45:00Z")},
        async () => scenario !== "source-changed" || ++sourceReads === 1);
      assert.equal(result.reason_code, "claim_execution_unavailable");
      assert.notEqual((result.recovery as JsonObject | undefined)?.action, "claim_task", scenario);
      if (scenario === "unavailable") assert.equal(result.recovery, undefined);
      else assert.equal((result.recovery as JsonObject).action, "resolve_acquire_rejection", scenario);
      if (scenario !== "head-race") assert.deepEqual(await loaded(store), before, scenario);
      assert.equal((await store.readReceipt(progress.operation_id)).status, "missing");
    }
  });
  test(`${provider} managed execution: claim conflict, exclusion, policy loss and provider CAS preserve the original task`, async t => {
    const {store, request, progress} = await setup(t);
    assert.equal((await claim(store, request)).status, "applied");
    const before = await loaded(store);
    assert.equal((await claim(store, {...request, actor_agent_id: "agent-b", claimed_by: "agent-b",
      operation_id: "foreign"})).status, "failed");
    assert.deepEqual(await loaded(store), before);
    const racing = new Proxy(store, {get(target, key) {
      if (key === "commitAuthority") return async () => ({status: "conflict", conflict_kind: "provider_revision_mismatch"});
      const value = Reflect.get(target, key, target);
      return typeof value === "function" ? value.bind(target) : value;
    }});
    assert.equal((await update(racing, {...progress, now: new Date("2026-09-13T10:31:00Z")})).status, "conflict");
    assert.deepEqual(await loaded(store), before, "progress and renewal are one CAS");
    const todo = (before.head.todos as JsonObject[])[0]!;
    assert.equal((await store.commitAuthority(prepareCoordinationProjectionCommit({goal_id: request.goal_id,
      operation_id: "exclude", expected_provider_revision: before.provider_revision, projection: before.head,
      mutations: [{kind: "todo_upsert", todo: {...todo, excluded_agents: ["agent-a"]}}]}))).status, "applied");
    const excluded = await loaded(store);
    assert.equal((await update(store, progress)).status, "failed");
    assert.deepEqual(await loaded(store), excluded);
  });
  test(`${provider} managed execution: authorized expiry takeover commits one generation and fences the old writer`, async t => {
    const {store, request, progress} = await setup(t);
    const accepted = await claim(store, request);
    assert.equal(accepted.status, "applied");
    const original = accepted.lease as JsonObject;
    const before = await loaded(store);
    const target = {...request, actor_agent_id: "agent-b", claimed_by: "agent-b", operation_id: "takeover",
      expected_provider_revision: before.provider_revision, now: new Date("2026-09-13T10:45:00Z")};
    assert.equal((await claim(store, {...target,
      now: new Date("2026-09-13T10:44:59Z")})).reason_code, "claim_owner_mismatch");
    assert.equal((await claim(store, {...target, registered_agents: ["agent-a"]})).status, "failed");
    assert.equal((await claim(store, {...target, manage_execution: false, ttl_seconds: undefined})).reason_code,
      "claim_owner_mismatch");
    assert.deepEqual(await loaded(store), before);
    const recovery = todoUpdateLeaseRecovery(before.head,
      {...progress, claim_operation_id: undefined, actor_agent_id: "agent-b", now: target.now}, "hard_lease");
    assert.equal(recovery.action, "claim_task");
    assert.equal(recovery.execution_authority_granted, false);
    assert.equal(recovery.inspect, undefined);
    assert.equal(recovery.acquire, undefined);
    assert.deepEqual(await loaded(store), before, "recovery advice is read-only");
    const attempts = ["takeover-one", "takeover-two"].map(operation_id => ({...target, operation_id}));
    const results = await Promise.all(attempts.map(input => claim(store, input)));
    const winner = results.findIndex(result => result.status === "applied");
    assert.equal(results.filter(result => result.status === "applied").length, 1, JSON.stringify(results));
    const after = await loaded(store);
    const current = (after.head.leases as JsonObject[])[0]!;
    assert.equal((after.head.todos as JsonObject[])[0]!.claimed_by, "agent-b");
    assert.equal(current.owner, "agent-b");
    assert.equal(current.lease_epoch, Number(original.lease_epoch) + 1);
    assert.equal(current.version, Number(original.version) + 1);
    assert.notEqual(current.idempotency_key, original.idempotency_key);
    assert.deepEqual(current.write_scopes, original.write_scopes);
    assert.equal((await update(store, {...progress, now: target.now})).status, "failed");
    for (const operation of ["renew", "release"] as const) {
      assert.equal((await maintain(store, {operation, goal_id: request.goal_id, todo_id: request.todo_id,
        owner: "agent-a", idempotency_key: String(original.idempotency_key), expected_version: Number(original.version),
        ttl_seconds: null, registered_agents: request.registered_agents, now: target.now})).status, "failed");
    }
    assert.deepEqual(await loaded(store), after, "late old execution cannot write or end its replacement");
    assert.equal((await claim(store, attempts[winner]!)).status, "replayed");
    assert.deepEqual(await loaded(store), after, "lost takeover response does not acquire another generation");
  });
  test(`${provider} managed execution: unavailable receipt and changed policy reject without maintenance`, async t => {
    const {store, request, progress} = await setup(t);
    assert.equal((await claim(store, request)).status, "applied");
    const before = await loaded(store);
    const unavailable = new Proxy(store, {get(target, key) {
      if (key === "readReceipt") return async (id: string) => id === request.operation_id
        ? {status: "unavailable", reason_code: "offline", reason: "synthetic transport failure"}
        : target.readReceipt(id);
      const value = Reflect.get(target, key, target);
      return typeof value === "function" ? value.bind(target) : value;
    }});
    assert.equal((await update(unavailable, progress)).status, "failed");
    assert.deepEqual(await loaded(store), before);
    assert.equal((await update(store, progress, async () => false)).status, "failed");
    assert.deepEqual(await loaded(store), before);
    assert.equal((await update(store, progress)).status, "applied", "normal recovery retains the same original operation");
    const recovered = await loaded(store);
    assert.equal((await store.commitAuthority({operation_id: "policy-change", expected_provider_revision: recovered.provider_revision,
      next_projection: {...recovered.head, handoff_mode: "soft_claim"}, events: [], receipts: []})).status, "applied");
    const changed = await loaded(store);
    assert.equal((await update(store, {...progress, operation_id: "post-policy-change"})).reason_code, "claim_execution_unavailable");
    assert.deepEqual(await loaded(store), changed);
  });
  test(`${provider} managed execution: expiry takeover rejects ineligible or unproven recovery without writes`, async t => {
    for (const scenario of ["released", "invalid-expiry", "unrelated-holder", "excluded", "blocked", "soft-claim"]) {
      const {store, request} = await setup(t);
      assert.equal((await claim(store, request)).status, "applied");
      const head = await loaded(store);
      const todo = {...(head.head.todos as JsonObject[])[0]!};
      const lease = {...(head.head.leases as JsonObject[])[0]!};
      if (scenario === "released") lease.status = "released";
      if (scenario === "invalid-expiry") lease.expires_at = "invalid";
      if (scenario === "unrelated-holder") lease.owner = "agent-b";
      if (scenario === "excluded") todo.excluded_agents = ["agent-b"];
      if (scenario === "blocked") todo.status = "blocked";
      assert.equal((await store.commitAuthority(prepareCoordinationProjectionCommit({goal_id: request.goal_id,
        operation_id: "recovery-boundary", expected_provider_revision: head.provider_revision,
        projection: {...head.head, ...(scenario === "soft-claim" ? {handoff_mode: "soft_claim"} : {})},
        mutations: [{kind: "todo_upsert", todo}, {kind: "lease_upsert", lease}]}))).status, "applied");
      const before = await loaded(store);
      const result = await claim(store, {...request, operation_id: "takeover", actor_agent_id: "agent-b",
        claimed_by: "agent-b", now: new Date("2026-09-13T10:45:00Z")});
      assert.equal(result.status, "failed", `${scenario}: ${JSON.stringify(result)}`);
      assert.deepEqual(await loaded(store), before, scenario);
    }
  });
  test(`${provider} managed execution: pre-upgrade plain claim recovery never changes its intent`, async t => {
    const {store, request} = await setup(t);
    assert.equal((await claim(store, request)).status, "applied");
    const legacy = {...request, operation_id: "pre-upgrade-claim", manage_execution: false, ttl_seconds: undefined};
    assert.equal((await claim(store, legacy)).status, "no_change");
    const before = await loaded(store);
    const recovered = await claim(store, {...legacy, manage_execution: true});
    assert.equal(recovered.status, "replayed", JSON.stringify(recovered));
    assert.equal(recovered.execution_managed, undefined, "old assignment is not upgraded into execution proof");
    assert.deepEqual(await loaded(store), before);
    assert.equal((await claim(store, {...legacy, manage_execution: true, expected_role: null})).reason_code,
      "coordination_operation_identity_mismatch", "other changed intent remains rejected");
    assert.deepEqual(await loaded(store), before);
  });
  test(`${provider} managed execution: reviewed replay preserves the original unreviewed claim`, async t => {
    const {store, request} = await setup(t);
    const reviewed = {...request, expected_provider_revision: (await loaded(store)).provider_revision};
    const accepted = await claim(store, request);
    assert.equal(accepted.status, "applied");
    const before = await loaded(store);
    const replay = await claim(store, reviewed);
    assert.equal(replay.status, "replayed");
    assert.deepEqual(replay.lease, accepted.lease);
    assert.deepEqual(replay.original_receipt, accepted.original_receipt);
    assert.equal((await claim(store, {...reviewed, claimed_by: "agent-b", actor_agent_id: "agent-b"})).reason_code,
      "coordination_operation_identity_mismatch");
    assert.equal((await claim(store, reviewed, async () => false)).reason_code, "authority_source_changed");
    assert.equal((await claim(store, {...reviewed, now: new Date("2026-09-13T12:00:00Z")})).status, "failed");
    assert.deepEqual(await loaded(store), before, "historical replay never renews the lease or writes a new claim");
  });
  test(`${provider} managed execution: completion releases once and the original Turn closes without new execution`, async t => {
    const {store, request} = await setup(t);
    assert.equal((await claim(store, request)).status, "applied");
    const terminal = completion(request);
    const done = await complete(store, terminal);
    assert.equal(done.status, "applied", JSON.stringify(done));
    const completed = await loaded(store);
    assert.equal((completed.head.leases as JsonObject[])[0]!.status, "released");
    const final = await complete(store, {...terminal, requested_no_followup: true});
    assert.equal(final.status, "applied", JSON.stringify(final));
    const closed = await loaded(store);
    assert.equal((closed.head.todos as JsonObject[])[0]!.no_followup, true);
    assert.equal((closed.head.leases as JsonObject[])[0]!.version, 1);
    assert.equal((await complete(store, {...terminal, requested_no_followup: true,
      now: new Date("2030-01-01T00:00:00Z")})).status, "replayed");
    assert.deepEqual(await loaded(store), closed);
    assert.equal((await complete(store, {...terminal,
      operation_identity: {kind: "explicit", operation_id: "unrelated-new-completion"}})).status, "failed");
    assert.deepEqual(await loaded(store), closed, "released proof cannot authorize new work");
  });
  test(`${provider} managed execution: soft claims do not create or maintain leases`, async t => {
    const {store, request, progress} = await setup(t, "soft_claim");
    assert.equal((await claim(store, request)).status, "applied");
    assert.equal((await update(store, progress)).status, "applied");
    assert.deepEqual((await loaded(store)).head.leases, []);
  });
}
