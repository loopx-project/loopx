import assert from "node:assert/strict";
import {spawnSync} from "node:child_process";
import {mkdtemp, readFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {dirname, join} from "node:path";
import test from "node:test";

import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {SqliteAuthorityStore} from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {closeSqliteAuthorityHandles} from "../../loopx/control_plane/coordination/sqlite_authority_pool.ts";
import {sqliteRuntimeIdentity} from "../../loopx/control_plane/coordination/sqlite_runtime.ts";
import {canonicalAuthoritySha256} from "../../loopx/control_plane/coordination/authority_store_codec.ts";
import {TODO_DOMAIN_ITEM_SCHEMA, TODO_DOMAIN_READ_RECORD_SCHEMA, TODO_DOMAIN_RECORD_CONTRACT} from
  "../../loopx/control_plane/coordination/coordination_state_contract.ts";
import {executeCoordinationTodoUpdate, type CoordinationTodoUpdateInput} from
  "../../loopx/control_plane/coordination/todo_update.ts";
import {executeCoordinationTodoTerminalLifecycle, type CoordinationTodoTerminalLifecycleInput} from
  "../../loopx/control_plane/coordination/todo_terminal_lifecycle.ts";
import {leaseOwnerRejection} from "../../loopx/control_plane/work_items/task_lease_eligibility.ts";
import {ownerAdministrativeRepositoryRejection} from "../../loopx/control_plane/work_items/task_lease_repository.ts";
import {classifyPauseResumeLeaseAdmission, pauseResumeLeaseRejection} from
  "../../loopx/control_plane/coordination/todo_deferred_lifecycle.ts";

const NOW = new Date("2026-09-05T23:00:00Z");
const GOAL = "synthetic-goal";
const TODO = "todo_task";
const OWNER = "agent-a";
const AGENTS = [OWNER, "agent-b"];
const REPO = "git:github.com/team/a";
const ALIAS = "git:github.com/Team/A";
const OTHER = "git:github.com/team/b";

function* flags() {
  for (let mask = 0; mask < 32; mask++) yield [1, 2, 4, 8, 16].map(bit => Boolean(mask & bit));
}

function* admissionCells() {
  for (const kind of ["blocked", "deferred_resume"] as const)
  for (const actorState of ["registered", "unscoped_zero_agent", "unregistered"] as const)
  for (const leaseState of ["absent", "released", "expired", "active"] as const)
  for (const [hasExplicitProof, proofValidated, sameLeaseOwner, allowCurrentHolder, repositoryAligned] of flags()) {
    const actual = classifyPauseResumeLeaseAdmission({kind, actorState, hasExplicitProof, proofValidated,
      leaseState, sameLeaseOwner, allowCurrentHolder, repositoryAligned});
    const args = ["." + kind, "." + actorState, hasExplicitProof, proofValidated, "." + leaseState,
      sameLeaseOwner, allowCurrentHolder, repositoryAligned].join(", ");
    const resume = kind === "deferred_resume";
    const expected = actorState === "unregistered" ? "actor_not_registered"
      : hasExplicitProof && (resume || !proofValidated) ? "execution_proof_not_allowed"
      : leaseState === "absent" ? null
      : !repositoryAligned ? "lease_repository_divergence"
      : leaseState === "active" && (resume || !sameLeaseOwner || !allowCurrentHolder) ? "active_lease"
      : actorState === "registered" ? null : "actor_not_registered";
    yield {args, actual, expected};
  }
}

function* repositoryCells() {
  for (const bits of flags()) {
    const [released, present, same, claimed, matches] = bits;
    const actual = ownerAdministrativeRepositoryRejection(
      {task_repository: matches ? ALIAS : OTHER, claimed_by: claimed ? OWNER : null},
      {write_repository: REPO, status: released ? "released" : "active", owner: same ? OWNER : "agent-b"},
      present ? OWNER : null);
    const expected = matches || (released && present && same && claimed) ? null : "lease_repository_divergence";
    yield {args: bits.join(", "), actual, expected};
  }
}

test("pause/resume admission covers 768 decisions and 32 repository observations", () => {
  const decisions = [...admissionCells()], repositories = [...repositoryCells()];
  assert.equal(new Set(decisions.map(c => c.args)).size, 768);
  assert.equal(new Set(repositories.map(c => c.args)).size, 32);
  for (const {args, actual, expected} of [...decisions, ...repositories]) assert.equal(actual, expected, args);
});

test("Lean verifies all 800 TypeScript decisions", async t => {
  const model = await readFile(new URL("../models/pause_resume_admission/PauseResumeAdmission.lean", import.meta.url), "utf8");
  const witnesses = [
    ...Array.from(admissionCells(), ({args, actual}) =>
      `example : classify ⟨${args}⟩ = ${actual === null ? "none" : "some ." + actual} := rfl`),
    ...Array.from(repositoryCells(), ({args, actual}) =>
      `example : repoAligned ⟨${args}⟩ = ${actual === null} := rfl`),
  ];
  assert.equal(witnesses.length, 800);
  const result = spawnSync(process.env.LEAN_BIN ?? "lean", ["-DwarningAsError=true", "--stdin"], {
    encoding: "utf8", input: [model, "open PauseResumeAdmission", ...witnesses].join("\n"),
  });
  if (result.error && "code" in result.error && result.error.code === "ENOENT") return t.skip("Lean is not installed");
  assert.ifError(result.error);
  const output = result.stdout + result.stderr;
  assert.equal(result.status, 0, output);
  assert.doesNotMatch(output, /depends on axioms/);
});

test("actor and proof refusals precede lease decoding, corrupt expiry precedes drift", () => {
  const input = {...resume("probe"), kind: "deferred_resume" as const, todo: {task_repository: OTHER},
    lease_idempotency_key: "stale", lease_expected_version: null, lease: {}};
  assert.equal(pauseResumeLeaseRejection({...input, registered_agents: []})?.code, "actor_not_registered");
  assert.equal(pauseResumeLeaseRejection(input)?.code, "deferred_resume_execution_proof_not_allowed");
  assert.throws(() => pauseResumeLeaseRejection({...input, lease_idempotency_key: null,
    lease: {...oldLease("active", "invalid"), write_repository: REPO}}), /expires_at/);
});

async function seeded(provider: "file" | "sqlite", overrides: JsonObject = {}, lease?: JsonObject) {
  const root = await mkdtemp(join(tmpdir(), `loopx-deferred-${provider}-`));
  const path = join(root, "authority");
  const store = provider === "file" ? new FileAuthorityStore(path, GOAL) : new SqliteAuthorityStore(path, GOAL);
  const todo: JsonObject = {schema_version: TODO_DOMAIN_ITEM_SCHEMA, todo_id: TODO, role: "agent",
    status: "deferred", done: true, archive_state: "active", task_class: "advancement_task",
    text: "Resume a synthetic task", claimed_by: OWNER,
    resume_when: "resume_at:2026-09-05T22:00:00Z", ...overrides};
  if (todo.claimed_by === null) delete todo.claimed_by;
  const todos = [todo];
  const seededResult = await store.commitAuthority({operation_id: "seed", expected_provider_revision: null,
    events: [], receipts: [], next_projection: {goal_id: GOAL, handoff_mode: "hard_lease",
      todos, leases: lease ? [lease] : [], todo_read_model: {schema_version: TODO_DOMAIN_READ_RECORD_SCHEMA,
        todo_count: 1, records_sha256: canonicalAuthoritySha256(todos),
        contract_fields: [...TODO_DOMAIN_RECORD_CONTRACT.fields]}}});
  assert.equal(seededResult.status, "applied", JSON.stringify(seededResult));
  return store;
}

async function read(store: FileAuthorityStore | SqliteAuthorityStore) {
  const head = await store.loadAuthority();
  assert.equal(head.status, "loaded");
  if (head.status !== "loaded") throw new Error("synthetic authority missing");
  return head;
}

function resume(operation_id: string): CoordinationTodoUpdateInput {
  return {goal_id: GOAL, todo_id: TODO, expected_role: "agent", actor_agent_id: OWNER,
    registered_agents: AGENTS, operation_id, patch: {}, clear_fields: [],
    planning_intent: {status: "open", clear_resume_when: true}, dry_run: false, now: NOW};
}

function supersede(operation_id: string): CoordinationTodoTerminalLifecycleInput {
  return {goal_id: GOAL, todo_id: TODO, expected_role: "agent", command: "supersede",
    actor_agent_id: OWNER, registered_agents: AGENTS, lifecycle_grants: [], authority_reason: null,
    decision_outcome: null, operation_identity: {kind: "explicit" as const, operation_id: operation_id}, lease_idempotency_key: null,
    lease_expected_version: null, allow_user_gate_auto_acquire: false,
    requested_no_followup: false, requested_completion_turn_key: null,
    requested_completion_identity_source: null, linked_successor_todo_ids: [], successor_intents: [],
    note: null, evidence: null, reason: "Retired synthetic wait", clear_claim: false,
    validation_declaration: null, validation_receipt: null, completion_policy_request: null,
    dry_run: false, now: NOW};
}

function oldLease(status: "active" | "released", expires_at: string): JsonObject {
  return {schema_version: "task_lease_v0", goal_id: GOAL, todo_id: TODO,
    owner: OWNER, idempotency_key: "old-execution", status, expires_at,
    version: 3, lease_epoch: 2, write_scopes: [], acquire_ttl_seconds: 900};
}

function reopen(store: FileAuthorityStore | SqliteAuthorityStore) {
  if (store instanceof FileAuthorityStore) return new FileAuthorityStore(store.directory, GOAL, {existingOnly: true});
  closeSqliteAuthorityHandles(store.path);
  return new SqliteAuthorityStore(dirname(store.path), GOAL, {existingOnly: true});
}

async function assertDriftRejected(store: FileAuthorityStore | SqliteAuthorityStore,
  lifecycle: CoordinationTodoUpdateInput, edit: CoordinationTodoUpdateInput) {
  const before = await read(store);
  for (const input of [lifecycle, edit]) {
    for (const dry_run of [true, false]) {
      const result = await executeCoordinationTodoUpdate(store, {...input, dry_run});
      assert.equal(result.status, "failed", JSON.stringify(result));
      if (input === lifecycle) assert.equal(result.reason_code, "lease_repository_divergence");
      assert.equal((result.recovery as JsonObject).retry, undefined);
    }
  }
  const fresh = reopen(store);
  assert.deepEqual(await read(fresh), before);
  for (const input of [lifecycle, edit]) assert.equal((await fresh.readReceipt(input.operation_id)).status, "missing");
  const scan = await fresh.scanCommitted(before.cursor, 2);
  assert.equal(scan.status, "page");
  assert.deepEqual(scan.transactions, []);
}

const sqliteSkip = sqliteRuntimeIdentity().sqlite_authority_qualified
  ? false : "requires the qualified SQLite runtime";

for (const provider of ["file", "sqlite"] as const) {
  const providerTest = (name: string, run: () => Promise<void>) =>
    test(name, {skip: provider === "sqlite" && sqliteSkip}, run);
  const expired = {...oldLease("active", "2026-09-05T22:30:00Z"), write_repository: REPO};
  const released = {...expired, status: "released"};

  providerTest(`${provider}: divergent deferred history blocks resume and wait-revision retry after restart`, async () => {
    for (const [claimed_by, lease] of [[OWNER, expired], [OWNER, {...released, owner: "agent-b"}],
      [null, released]] as const) {
      const store = await seeded(provider, {claimed_by, task_repository: OTHER}, lease);
      await assertDriftRejected(store, resume("resume-drift"), {...resume("revise-drift"),
        planning_intent: {status: "deferred", resume_when: "resume_at:2026-09-06T01:00:00Z", reason: "Later"}});
    }
  });

  providerTest(`${provider}: blocked recovery cannot recommend a divergent reopen`, async () => {
    const store = await seeded(provider, {status: "blocked", done: false, task_repository: OTHER}, expired);
    const input = {...resume("reopen-drift"), planning_intent: {status: "open", reason: "Dependency resolved"}};
    await assertDriftRejected(store, input, {...input, operation_id: "bundled-drift", patch: {text: "Revised"}});
  });

  providerTest(`${provider}: aligned expiry and released owner history each resume exactly once across restart`, async () => {
    for (const [task_repository, lease] of [[ALIAS, expired], [OTHER, released]] as const) {
      const store = await seeded(provider, {task_repository}, lease);
      const before = await read(store);
      const input = resume("resume-history");
      const applied = await executeCoordinationTodoUpdate(store, input);
      assert.equal(applied.status, "applied", JSON.stringify(applied));
      const fresh = reopen(store);
      const after = await read(fresh);
      assert.equal((after.head.todos as JsonObject[])[0].status, "open");
      const retired = (after.head.leases as JsonObject[])[0];
      assert.equal(retired.status, "released");
      if (lease === released) assert.deepEqual(retired, released);
      assert.notEqual(after.cursor, before.cursor);
      assert.equal(after.cursor, applied.cursor);
      const receipt = await fresh.readReceipt(input.operation_id);
      assert.equal(receipt.status, "found");
      assert.equal(receipt.cursor, after.cursor);
      assert.equal(receipt.provider_revision, after.provider_revision);
      const replay = await executeCoordinationTodoUpdate(fresh, input);
      assert.equal(replay.status, "replayed");
      assert.equal(replay.changed, false);
      assert.deepEqual(await read(fresh), after);
      const scan = await fresh.scanCommitted(before.cursor, 2);
      assert.equal(scan.status, "page");
      assert.deepEqual(scan.transactions.map(tx => tx.operation_id), [input.operation_id]);
      assert.equal(scan.transactions[0].cursor, after.cursor);
      assert.deepEqual(scan.transactions[0].receipts, receipt.receipts);
      assert.deepEqual(scan.transactions[0].projection, after.head);
    }
  });

  providerTest(`${provider}: deferred resume is one CAS transition and never grants execution`, async () => {
    const store = await seeded(provider);
    const before = await read(store);
    assert.equal(leaseOwnerRejection({status: "deferred", claimed_by: OWNER, excluded_agents: []}, OWNER, AGENTS),
      "todo_not_open");
    const input = resume("resume-once");
    assert.equal((await executeCoordinationTodoUpdate(store, {...input, dry_run: true})).status, "planned");
    assert.deepEqual(await read(store), before);
    const applied = await executeCoordinationTodoUpdate(store, input);
    assert.equal(applied.status, "applied", JSON.stringify(applied));
    assert.equal((applied.deferred_resume_transition as JsonObject).execution_authority_granted, false);
    const after = await read(store);
    const todo = (after.head.todos as JsonObject[])[0]!;
    assert.equal(todo.status, "open");
    assert.equal(todo.done, false);
    assert.equal(todo.resume_when, undefined);
    assert.equal(todo.claimed_by, OWNER);
    assert.deepEqual(after.head.leases, []);
    assert.equal(leaseOwnerRejection({status: String(todo.status), claimed_by: OWNER,
      excluded_agents: []}, OWNER, AGENTS), null);
    assert.equal((await executeCoordinationTodoUpdate(store, input)).status, "replayed");
    assert.deepEqual(await read(store), after);
    assert.equal((await executeCoordinationTodoUpdate(store, {...input,
      planning_intent: {...input.planning_intent, reason: "Different"}})).reason_code,
      "coordination_operation_identity_mismatch");
  });

  providerTest(`${provider}: expired lease is retired atomically, while live execution and foreign edits fail closed`, async () => {
    const expired = await seeded(provider, {}, oldLease("active", "2026-09-05T22:30:00Z"));
    const resumed = await executeCoordinationTodoUpdate(expired, resume("retire-expired"));
    assert.equal(resumed.status, "applied", JSON.stringify(resumed));
    const head = await read(expired);
    assert.equal((head.head.leases as JsonObject[])[0]!.status, "released");
    assert.equal((head.head.leases as JsonObject[])[0]!.version, 3);
    assert.equal((head.head.todos as JsonObject[])[0]!.status, "open");

    const active = await seeded(provider, {}, oldLease("active", "2026-09-06T00:00:00Z"));
    const before = await read(active);
    for (const [change, code] of [
      [{}, "deferred_resume_active_lease"],
      [{actor_agent_id: "agent-b"}, "update_owner_mismatch"],
      [{lease_idempotency_key: "old-execution", lease_expected_version: 3},
        "deferred_resume_execution_proof_not_allowed"],
      [{patch: {note: "Bundled work"}}, "deferred_resume_active_lease"],
    ] as const) {
      const result = await executeCoordinationTodoUpdate(active, {...resume("rejected"), ...change});
      assert.equal(result.reason_code, code, JSON.stringify(result));
      assert.deepEqual(await read(active), before);
    }
  });

  providerTest(`${provider}: wait-edit recovery cannot bypass an active holder`, async () => {
    for (const holder of AGENTS) {
      const store = await seeded(provider, {}, {...oldLease("active", "2026-09-06T00:00:00Z"), owner: holder});
      const before = await read(store);
      const input = {...resume("revise-suspended-wait"), planning_intent: {status: "deferred",
        resume_when: "resume_at:2026-09-06T01:00:00Z", reason: "Reviewed next observation"}};
      for (const dry_run of [true, false]) {
        const rejected = await executeCoordinationTodoUpdate(store, {...input, dry_run});
        assert.equal(rejected.status, "failed", JSON.stringify(rejected));
        const recovery = rejected.recovery as JsonObject;
        assert.equal(recovery.execution_authority_granted, false);
        assert.equal(recovery.retry, undefined, "active execution cannot authorize administrative resume");
        assert.equal(recovery.acquire, undefined);
        if (holder !== OWNER) assert.equal(recovery.action, "reconcile_lease_owner");
        assert.deepEqual(await read(store), before);
      }
    }
  });

  providerTest(`${provider}: an unclaimed deferred Todo stays unclaimed; excluded actors cannot reopen it`, async () => {
    const unclaimed = await seeded(provider, {claimed_by: null});
    const applied = await executeCoordinationTodoUpdate(unclaimed, resume("unclaimed-resume"));
    assert.equal(applied.status, "applied", JSON.stringify(applied));
    const head = await read(unclaimed);
    assert.equal((head.head.todos as JsonObject[])[0]!.status, "open");
    assert.equal((head.head.todos as JsonObject[])[0]!.claimed_by, undefined);

    const excluded = await seeded(provider, {excluded_agents: [OWNER]});
    const before = await read(excluded);
    const rejected = await executeCoordinationTodoUpdate(excluded, resume("excluded-resume"));
    assert.equal(rejected.reason_code, "actor_excluded", JSON.stringify(rejected));
    assert.deepEqual(await read(excluded), before);
  });

  providerTest(`${provider}: deferred supersede closes one Todo and retires expired lease lineage`, async () => {
    const store = await seeded(provider, {}, oldLease("active", "2026-09-05T22:30:00Z"));
    const input = supersede("supersede-once");
    const before = await read(store);
    assert.equal((await executeCoordinationTodoTerminalLifecycle(store, {...input, dry_run: true})).status, "planned");
    assert.deepEqual(await read(store), before);
    const applied = await executeCoordinationTodoTerminalLifecycle(store, input);
    assert.equal(applied.status, "applied", JSON.stringify(applied));
    const after = await read(store);
    assert.equal((after.head.todos as JsonObject[])[0]!.status, "done");
    assert.equal((after.head.leases as JsonObject[])[0]!.status, "released");
    assert.equal((await executeCoordinationTodoTerminalLifecycle(store, input)).status, "replayed");
    assert.deepEqual(await read(store), after);
  });
}

for (const provider of ["file", "sqlite"] as const) {
  for (const mode of ["legacy", "hard_lease"] as const) {
    test(`${provider}/${mode}: ${mode === "legacy" ? "retired policy rejects deferral with retained proof" : "owner deferral automatically retires its grant; explicit constraints remain fenced"}`,
      {skip: provider === "sqlite" && sqliteSkip}, async () => {
      const store = await seeded(provider, {status: "open", done: false},
        oldLease("active", "2026-09-06T00:00:00Z"));
      const seededHead = await read(store);
      await store.commitAuthority({operation_id: "set-mode", expected_provider_revision: seededHead.provider_revision,
        next_projection: {...seededHead.head, handoff_mode: mode}, events: [], receipts: []});
      const proof = {lease_idempotency_key: "old-execution", lease_expected_version: 3};
      const input = {...resume("defer-owner"),
        planning_intent: {status: "deferred", resume_when: "todo_done:todo_dependency", reason: "Dependency is pending"}};
      const before = await read(store);
      if (mode === "legacy") {
        for (const dry_run of [true, false]) {
          const rejected = await executeCoordinationTodoUpdate(store, {...input, ...proof, dry_run});
          assert.equal(rejected.reason_code, "handoff_mode_retired");
          assert.deepEqual(await read(store), before);
          assert.equal((await store.readReceipt(input.operation_id)).status, "missing");
        }
        return;
      }
      for (const change of [{...proof, lease_expected_version: 2}, {...proof, lease_idempotency_key: "foreign"},
        {actor_agent_id: "agent-b"}, {lease_idempotency_key: "old-execution"},
        {patch: {text: "Changed work"}}, {planning_intent: {...input.planning_intent, completion_criteria: "New contract"}}]) {
        assert.equal((await executeCoordinationTodoUpdate(store, {...input, ...change})).status, "failed");
        assert.deepEqual(await read(store), before);
      }
      assert.equal((await executeCoordinationTodoUpdate(store, {...input, dry_run: true})).status, "planned");
      assert.deepEqual(await read(store), before);
      assert.equal((await executeCoordinationTodoUpdate(store, {...input, ...proof, dry_run: true})).status, "planned");
      assert.deepEqual(await read(store), before);
      const applied = await executeCoordinationTodoUpdate(store, input);
      assert.equal(applied.status, "applied", JSON.stringify(applied));
      assert.equal((applied.deferred_transition as JsonObject).kind, "todo_deferred");
      assert.equal((applied.deferred_transition as JsonObject).execution_authority_granted, false);
      const after = await read(store);
      assert.equal((after.head.todos as JsonObject[])[0].status, "deferred");
      assert.equal((after.head.todos as JsonObject[])[0].claimed_by, OWNER);
      assert.equal((after.head.leases as JsonObject[])[0].status, "released");
      assert.equal((after.head.leases as JsonObject[])[0].version, 3);
      assert.equal((await executeCoordinationTodoUpdate(store, input)).status, "replayed");
      assert.deepEqual(await read(store), after);
      assert.equal((await executeCoordinationTodoUpdate(store, {...input,
        planning_intent: {...input.planning_intent, reason: "Changed intent"}})).reason_code,
        "coordination_operation_identity_mismatch");
      assert.equal((await executeCoordinationTodoUpdate(store, resume("resume-after-wait"))).status, "applied");
      const retry = await executeCoordinationTodoUpdate(store, {...input, ...proof, operation_id: "defer-again"});
      assert.equal(retry.status, "failed");
      assert.equal((retry.recovery as JsonObject).action, "inspect_current_proof");
      assert.equal((retry.recovery as JsonObject).lease_state, "released");
      assert.equal((retry.recovery as JsonObject).execution_authority_granted, false);
      assert.equal((await executeCoordinationTodoUpdate(store, {...resume("old-proof"),
        patch: {note: "Unauthorized execution"}, planning_intent: {},
        lease_idempotency_key: "old-execution", lease_expected_version: 3})).status, "failed");
    });
  }
}
