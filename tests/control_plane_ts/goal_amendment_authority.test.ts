import assert from "node:assert/strict";
import test from "node:test";
import {spawnSync} from "node:child_process";
import {readFileSync} from "node:fs";
import type {AuthorityStore, AuthorityStoreReceiptResult} from "../../loopx/control_plane/coordination/authority_store.ts";
import {mkdtemp, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {closeAllSqliteAuthorityHandles} from "../../loopx/control_plane/coordination/sqlite_authority_pool.ts";
import {SqliteAuthorityStore} from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {coordinationTodoReadModel} from "../../loopx/control_plane/coordination/coordination_projection.ts";
import {TODO_DOMAIN_READ_RECORD_SCHEMA} from "../../loopx/control_plane/coordination/coordination_state_contract.ts";
import {executeGoalAmendment} from "../../loopx/control_plane/goals/goal_amendment_authority.ts";
import {projectRequestAmendmentReceipt} from "../../loopx/control_plane/goals/goal_amendment_authority.ts";
import {planRequestControl, requestControlView} from "../../loopx/control_plane/collaboration/request_control.ts";
import {executeCoordinationTodoClaim} from "../../loopx/control_plane/coordination/todo_claim.ts";
import {canonicalAuthoritySha256} from "../../loopx/control_plane/coordination/authority_store_codec.ts";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";

const goalRef = {goal_id: "amendment-goal", goal_instance_id: "ginst_" + "a".repeat(32)};
const obligation = "replan-" + "a".repeat(16);
const rootIntent = {objective: "Validate the public contract", non_goals: ["No remote changes"], acceptance: ["Independent contract check"],
  permission_scope: {write_scopes: ["tests/**"], capabilities: ["filesystem_write"]}, stop_conditions: ["Stop when Goal is inactive"], terminal_conditions: ["Accepted result returned"]};
const source = {root_commitments: {objective: rootIntent.objective, non_goals: rootIntent.non_goals, acceptance: rootIntent.acceptance, stop_condition: rootIntent.stop_conditions[0]}, goal_status: "active", profile_id: "source_session_v1", current_goal_ref: goalRef, gate: null, registered_agents: ["agent-a", "agent-b"],
  open_replan_obligations: [{obligation_id: obligation, goal_id: goalRef.goal_id, required: true, bound_agent_ids: ["agent-a"]}]};
const policy = {out_of_policy: "reject", eligible_agents: ["agent-a", "agent-b"], max_created_todos: 4, templates: [{id: "contract-check",
  todo: {text: "Verify the public contract with the independent fixture", action_kind: "validate", target_key: "contract-check",
    required_write_scopes: ["tests/**"], required_capabilities: ["filesystem_write"]}}]};
function request(operation: string, fields: JsonObject = {}): JsonObject {
  return {operation, goal_ref: goalRef, source, actor_agent_id: "agent-a", observed_at: "2026-10-12T00:00:00Z", ...fields};
}
function basis(view: JsonObject): JsonObject {
  const intent = view.intent as JsonObject;
  return {base_goal_revision: intent.goal_revision, base_intent_digest: intent.intent_digest, base_work_digest: view.work_digest};
}
for (const provider of ["file", "sqlite"] as const) {
  for (const winner of ["commit", "abort_request", "correction"] as const) {
    test(`${provider}: one request terminal wins ${winner}, including concurrent retry and lost linkage`, async t => {
      const directory = await mkdtemp(join(tmpdir(), "request-amendment-owner-"));
      t.after(() => rm(directory, {recursive: true, force: true}));
      const store: AuthorityStore = provider === "file" ? new FileAuthorityStore(directory, goalRef.goal_id) : new SqliteAuthorityStore(directory, goalRef.goal_id);
      await store.commitAuthority({expected_provider_revision: null, operation_id: "seed", events: [], receipts: [], next_projection: {
        goal_id: goalRef.goal_id, todos: [], leases: [], todo_read_model: coordinationTodoReadModel([], TODO_DOMAIN_READ_RECORD_SCHEMA)}});
      const initial = await store.loadAuthority(); if (initial.status !== "loaded") throw new Error("missing");
      await executeGoalAmendment(store, request("configure", {actor_agent_id: null, operation_id: "root", root_intent: rootIntent,
        policy, expected_provider_revision: initial.provider_revision}));
      const goal = await executeGoalAmendment(store, request("request_basis"));
      await executeGoalAmendment(store, request("adopt", {...basis(goal), operation_id: "adopt-root"}));
      let entry: JsonObject = {schema_version: "loopx_manager_context_entry_v2", request_id: "a".repeat(64), goal_id: goalRef.goal_id,
        goal_ref: goalRef, agent_id: "agent-a", source_kind: "peer", source_agent_id: "agent-b", source_id: "peer:source", delivered_at: "2026-10-12T00:00:00Z",
        brief: {schema_version: "collaboration_brief_v0", purpose: "Validate the contract", context: "Use the current source", constraints: ["No remote changes"],
          inputs: [], acceptance: ["Independent check passes"], return_requirement: "Return findings"}};
      const legacy = {request_id: entry.request_id, goal_ref: goalRef, goal_id: goalRef.goal_id, agent_id: "agent-a",
        decision: "adopt", reason: "Check this request", decided_at: entry.delivered_at};
      const control = (operation: string, fields: JsonObject, actor: "source" | "receiver", extra: JsonObject = {}) => {
        const result = planRequestControl({entry, input: {operation, ...fields}, source: {actor, actor_agent_id: actor === "source" ? "agent-b" : "agent-a",
          goal_active: true, observed_at: entry.delivered_at, legacy_assessment: legacy, ...extra}});
        if (result.changed) entry = result.entry as JsonObject; return result;
      };
      const observed = requestControlView(entry, legacy);
      const sourceRequest = {request_id: entry.request_id, request_revision: observed.revision, request_digest: observed.revision_digest};
      const prepared = await executeGoalAmendment(store, request("propose", {...basis(goal), operation_id: "propose", proposal_id: "request-proposal",
        template_id: "contract-check", replan_obligation_id: obligation, evidence_refs: ["evidence:request"],
        source_request: sourceRequest, source: {...source, request_entry: entry}}));
      const proposal = prepared.proposal as JsonObject;
      const reserved = control("reserve", {operation_id: "reserve", expected_revision: observed.revision, expected_digest: observed.revision_digest}, "receiver",
        {amendment: {operation_id: "effect", proposal_id: proposal.proposal_id, proposal_digest: proposal.digest, ...basis(goal),
          authority_source_sha256: goal.authority_source_sha256}});
      const reservation = (reserved.result as JsonObject).reservation as JsonObject;
      const oldSource = structuredClone(entry);
      if (winner === "correction") control("revise", {operation_id: "correct", expected_revision: observed.revision,
        expected_digest: observed.revision_digest, brief: {...entry.brief as JsonObject, context: "Use the corrected input"}, reason: "Input changed"}, "source");
      else control("cancel", {operation_id: "cancel", expected_revision: observed.revision, expected_digest: observed.revision_digest, reason: "Stop this request"}, "source");
      const effect = (operation: "commit" | "abort_request", snapshot: JsonObject) => request(operation, {
        operation_id: "effect", proposal_id: proposal.proposal_id, proposal_digest: proposal.digest,
        source: {...source, request_entry: snapshot, request_reservation_digest: reservation.digest}});
      const before = await store.loadAuthority();
      const first = await executeGoalAmendment(store, effect(winner === "correction" ? "abort_request" : winner, winner === "commit" ? oldSource : entry));
      assert.equal(first.request_outcome, winner === "commit" ? "committed" : "aborted");
      const retries = await Promise.all([executeGoalAmendment(store, effect("commit", oldSource)), executeGoalAmendment(store, effect("abort_request", entry))]);
      assert.ok(retries.every(row => row.request_outcome === first.request_outcome));
      const receipt = await executeGoalAmendment(store, request("receipt", {receipt_operation_id: "effect"}));
      const terminal = projectRequestAmendmentReceipt({entry, reservation_digest: reservation.digest, receipt}).terminal as JsonObject;
      assert.equal((requestControlView(entry).active_reservation as JsonObject).digest, reservation.digest);
      control("settle", {operation_id: "link", reservation_digest: reservation.digest}, "source", {terminal});
      assert.equal(requestControlView(entry).active_reservation, null);
      assert.equal(requestControlView(entry).control_state, winner === "correction" ? "open" : "cancelled");
      const after = await store.loadAuthority(); if (after.status !== "loaded" || before.status !== "loaded") throw new Error("missing");
      assert.equal((after.head.todos as unknown[]).length, winner === "commit" ? 1 : 0);
      if (winner !== "commit") assert.deepEqual(after.head, before.head);
      assert.equal((receipt.receipts as unknown[]).length, 1);
    });
  }
  test(`${provider}: governed commit publishes one work item and basis; response loss replays original receipt`, async t => {
    const directory = await mkdtemp(join(tmpdir(), "amendment-owner-"));t.after(() => rm(directory, {recursive: true, force: true}));
    const store: AuthorityStore = provider === "file" ? new FileAuthorityStore(directory, goalRef.goal_id) : new SqliteAuthorityStore(directory, goalRef.goal_id);
    const existing = [{schema_version: "todo_domain_record_v0", todo_id: "todo-running", role: "agent", status: "open", done: false,
      archive_state: "active", text: "Previously authorized work", task_class: "advancement_task"}];
    const seed = await store.commitAuthority({expected_provider_revision: null, operation_id: "seed", events: [], receipts: [], next_projection: {
      goal_id: goalRef.goal_id, handoff_mode: "hard_lease", todos: existing, leases: [], todo_read_model: coordinationTodoReadModel(existing, TODO_DOMAIN_READ_RECORD_SCHEMA)}});
    assert.equal(seed.status, "applied"); if (seed.status !== "applied") throw new Error("seed failed");
    const running = await executeCoordinationTodoClaim(store, {goal_id: goalRef.goal_id, todo_id: "todo-running", operation_id: "running",
      claimed_by: "agent-b", actor_agent_id: "agent-b", expected_role: "agent", registered_agents: source.registered_agents,
      expected_provider_revision: seed.provider_revision, dry_run: false, now: new Date("2026-10-12T00:00:00Z"),
      lease_request: {idempotency_key: "running", expected_version: null, ttl_seconds: 300}});
    assert.equal(running.status, "applied");
    const initial = await store.loadAuthority();if (initial.status !== "loaded") throw new Error("missing running work");
    assert.equal((initial.head.leases as unknown[]).length, 1);
    assert.equal((await executeGoalAmendment(store, request("inspect"))).intent, null);
    const configure = request("configure", {actor_agent_id: null, operation_id: "root", root_intent: rootIntent, policy, expected_provider_revision: initial.provider_revision});
    assert.equal((await executeGoalAmendment(store, configure)).status, "applied");
    assert.equal((await executeGoalAmendment(store, configure)).status, "replayed");
    let view = await executeGoalAmendment(store, request("inspect"));
    await assert.rejects(executeGoalAmendment(store, {...configure, operation_id: "replace"}), /immutable/);
    const propose = () => request("propose", {...basis(view), operation_id: "prepare", proposal_id: "proposal-1", template_id: "contract-check",
      evidence_refs: ["evidence:contract-gap"], replan_obligation_id: obligation});
    await assert.rejects(executeGoalAmendment(store, propose()), /adopt/);
    const firstAdoption = request("adopt", {...basis(view), operation_id: "adopt-a"});
    await executeGoalAmendment(store, firstAdoption);
    const prepared = await executeGoalAmendment(store, propose());
    const proposal = prepared.proposal as JsonObject;
    assert.equal(prepared.canonical_effect, "none");
    const before = await store.loadAuthority();assert.equal(before.status, "loaded");if (before.status !== "loaded") throw new Error("missing");
    assert.deepEqual(before.head.todos, initial.head.todos);
    const commit = request("commit", {operation_id: "commit-1", proposal_id: proposal.proposal_id, proposal_digest: proposal.digest});
    const preview = await executeGoalAmendment(store, {...commit, dry_run: true});
    assert.equal(preview.status, "planned");assert.equal(preview.canonical_effect, "none");assert.equal(preview.changed, false);
    assert.deepEqual(await store.loadAuthority(), before);
    const originalCommit = store.commitAuthority.bind(store);let writes = 0;
    store.commitAuthority = async input => {writes++; const result = await originalCommit(input);assert.equal(result.status, "applied");throw new Error("lost response after commit");};
    const result = await executeGoalAmendment(store, commit);
    assert.equal(result.status, "recovered");assert.equal(result.canonical_effect, "committed");
    assert.equal(result.goal_revision, 2);assert.equal(result.replan_settlement, "pending");assert.equal(result.execution_authority_granted, false);
    assert.equal(writes, 1);
    const replay = await executeGoalAmendment(store, commit);assert.equal(replay.status, "replayed");assert.equal(writes, 1);
    assert.deepEqual(replay.original_receipt, result.original_receipt);
    const conflict = await executeGoalAmendment(store, {...commit, proposal_digest: "changed"});
    assert.equal(conflict.status, "failed"); assert.equal(conflict.reason_code, "coordination_operation_identity_mismatch");
    const after = await store.loadAuthority();assert.equal(after.status, "loaded");if (after.status !== "loaded") throw new Error("missing");
    const todos = after.head.todos as JsonObject[];assert.equal(todos.length, 2);assert.equal(todos.find(row => row.todo_id === result.todo_id)?.claimed_by, undefined);
    assert.deepEqual(todos.filter(row => row.todo_id === "todo-running"), initial.head.todos);
    assert.deepEqual(after.head.leases, initial.head.leases);assert.deepEqual((after.head.shared_goal_intent as JsonObject).root_intent, rootIntent);
    store.commitAuthority = originalCommit;
    view = await executeGoalAmendment(store, request("inspect"));
    assert.partialDeepStrictEqual(await executeGoalAmendment(store, firstAdoption),
      {status: "replayed", historical_only: true, based_on_goal_revision: 1, execution_authority_granted: false});
    assert.deepEqual(await store.loadAuthority(), after);
    assert.ok((view.peer_adoption as JsonObject[]).every(row => row.current === false));
    const lease_request = {idempotency_key: "new-work", expected_version: null, ttl_seconds: 300};
    await assert.rejects(executeGoalAmendment(store, request("claim", {...basis(view), operation_id: "stale-peer", todo_id: result.todo_id,
      expected_provider_revision: view.provider_revision, lease_request, actor_agent_id: "agent-b"})), /adopt/);
    assert.deepEqual(await store.loadAuthority(), after);
    await executeGoalAmendment(store, request("adopt", {...basis(view), operation_id: "adopt-b", actor_agent_id: "agent-b"}));
    view = await executeGoalAmendment(store, request("inspect"));
    assert.equal((view.peer_adoption as JsonObject[]).find(row => row.agent_id === "agent-b")?.current, true);
    assert.equal((view.peer_adoption as JsonObject[]).find(row => row.agent_id === "agent-a")?.current, false);
    const historical = await executeGoalAmendment(store, request("receipt", {receipt_operation_id: "commit-1"}));
    assert.equal(historical.status, "found");assert.equal(historical.historical_only, true);
    await executeGoalAmendment(store, request("adopt", {...basis(view), operation_id: "adopt-a-new"}));
    view = await executeGoalAmendment(store, request("inspect"));
    const claim = request("claim", {...basis(view), operation_id: "claim", todo_id: result.todo_id,
      expected_provider_revision: view.provider_revision, lease_request});
    const claimed = await executeGoalAmendment(store, claim);assert.equal(claimed.status, "applied");
    assert.equal(claimed.replan_obligation_id, obligation);
    const claimedHead = await store.loadAuthority();if (claimedHead.status !== "loaded") throw new Error("missing");
    const task = (claimedHead.head.todos as JsonObject[]).find(row => row.todo_id === result.todo_id)!;
    assert.equal(task.claimed_by, "agent-a");assert.equal(task.replan_obligation_id, obligation);
    const claimReplay = await executeGoalAmendment(store, claim);assert.equal(claimReplay.status, "replayed");
    assert.deepEqual(claimReplay.original_receipt, claimed.original_receipt);
    view = await executeGoalAmendment(store, request("inspect"));
    const continued = await executeGoalAmendment(store, request("claim", {...basis(view),
      source: {...source, open_replan_obligations: []}, operation_id: "claim-continuation", todo_id: result.todo_id,
      expected_provider_revision: view.provider_revision, observed_at: "2026-10-12T00:10:00Z",
      lease_request: {idempotency_key: "continued-work", expected_version: 1, ttl_seconds: 300}}));
    assert.equal(continued.status, "applied");assert.equal(continued.ok, true);
    assert.equal((continued.lease as JsonObject).lease_epoch, 2);
    assert.equal(continued.replan_obligation_id, obligation);

  });
}

test("source lifetime and root policy refusals leave the actual canonical head unchanged", async t => {
  const directory = await mkdtemp(join(tmpdir(), "amendment-rejections-"));t.after(() => rm(directory, {recursive: true, force: true}));
  const store = new SqliteAuthorityStore(directory, goalRef.goal_id);
  await store.commitAuthority({expected_provider_revision: null, operation_id: "seed", events: [], receipts: [], next_projection: {
    goal_id: goalRef.goal_id, todos: [], leases: [], todo_read_model: coordinationTodoReadModel([], TODO_DOMAIN_READ_RECORD_SCHEMA)}});
  const head = await store.loadAuthority();if (head.status !== "loaded") throw new Error("seed failed");
  const configure = request("configure", {actor_agent_id: null, operation_id: "root", root_intent: rootIntent, policy, expected_provider_revision: head.provider_revision});
  for (const patch of [
    {source: {...source, profile_id: "legacy"}},
    {source: {...source, goal_status: "done"}},
    {goal_ref: {...goalRef, goal_instance_id: "ginst_" + "b".repeat(32)}},
    {source: {...source, gate: {schema_version: "loopx_source_turn_effect_gate_v1", state: "closing", retired_goal_ref: goalRef,
      new_goal_ref: {...goalRef, goal_instance_id: "ginst_" + "b".repeat(32)}, operation_id: "recreate", request_digest: "sha256:" + "a".repeat(64)}}},
  ]) {
    const rejected = await executeGoalAmendment(store, {...configure, ...patch});assert.equal(rejected.status, "failed");
    assert.deepEqual(await store.loadAuthority(), head);assert.equal((await store.readReceipt("root")).status, "missing");
  }
  for (const patch of [
    {actor_agent_id: "agent-a"}, {actor_agent_id: "outsider"}, {expected_provider_revision: "stale"},
    {root_intent: {...rootIntent, acceptance: []}},
    {policy: {...policy, out_of_policy: "allow"}},
    {policy: {...policy, templates: [{id: "bad", todo: {...policy.templates[0].todo, claimed_by: "agent-a"}}]}},
    {policy: {...policy, templates: [{id: "bad", todo: {...policy.templates[0].todo, required_capabilities: ["remote_write"]}}]}},
  ]) {
    await assert.rejects(executeGoalAmendment(store, {...configure, ...patch}));assert.deepEqual(await store.loadAuthority(), head);
  }
  const preview = await executeGoalAmendment(store, {...configure, dry_run: true});assert.equal(preview.status, "planned");assert.equal(preview.changed, false);
  assert.deepEqual(await store.loadAuthority(), head);
  await executeGoalAmendment(store, configure);
  const view = await executeGoalAmendment(store, request("inspect"));
  await executeGoalAmendment(store, request("adopt", {...basis(view), operation_id: "adopt"}));
  const baseline = await store.loadAuthority();
  const propose = request("propose", {...basis(view), operation_id: "prepare", proposal_id: "p1", template_id: "contract-check",
    evidence_refs: ["evidence:gap"], replan_obligation_id: obligation});
  for (const patch of [{source: {...source, open_replan_obligations: []}}, {replan_obligation_id: null},
    {base_intent_digest: "stale"}, {base_work_digest: "stale"}, {source_context: {request_id: "cannot-strip"}},
    {template_id: "missing"}, {evidence_refs: []}, {evidence_refs: ["https://private.example/token?secret=value"]},
    {evidence_refs: ["/home/operator/raw.log"]}]) {
    await assert.rejects(executeGoalAmendment(store, {...propose, ...patch}));assert.deepEqual(await store.loadAuthority(), baseline);
  }
  const prepared = await executeGoalAmendment(store, propose);const proposal = prepared.proposal as JsonObject;
  const current = await store.loadAuthority();if (current.status !== "loaded") throw new Error("missing");
  // A lawful independent work mutation invalidates the semantic basis even if
  // it does not change the Goal intent revision.
  const todos = [{schema_version: "todo_domain_record_v0", todo_id: "todo-independent", role: "agent", status: "open", done: false,
    archive_state: "active", text: "Independent current work"}];
  await store.commitAuthority({expected_provider_revision: current.provider_revision, operation_id: "independent", events: [], receipts: [],
    next_projection: {...current.head, todos, todo_read_model: coordinationTodoReadModel(todos, TODO_DOMAIN_READ_RECORD_SCHEMA)}});
  const changed = await store.loadAuthority();
  await assert.rejects(executeGoalAmendment(store, request("commit", {operation_id: "commit", proposal_id: "p1", proposal_digest: proposal.digest})), /needs_rebase/);
  assert.deepEqual(await store.loadAuthority(), changed);assert.equal((await store.readReceipt("commit")).status, "missing");
});

test("semantically corrupt persisted proposals and future peer adoptions fail closed even with valid hashes", async t => {
  const directory = await mkdtemp(join(tmpdir(), "amendment-corruption-"));t.after(() => rm(directory, {recursive: true, force: true}));
  const store = new SqliteAuthorityStore(directory, goalRef.goal_id);
  const seed = await store.commitAuthority({expected_provider_revision: null, operation_id: "seed", events: [], receipts: [], next_projection: {
    goal_id: goalRef.goal_id, todos: [], leases: [], todo_read_model: coordinationTodoReadModel([], TODO_DOMAIN_READ_RECORD_SCHEMA)}});
  if (seed.status !== "applied") throw new Error("seed failed");
  await executeGoalAmendment(store, request("configure", {actor_agent_id: null, operation_id: "root", root_intent: rootIntent, policy, expected_provider_revision: seed.provider_revision}));
  const view = await executeGoalAmendment(store, request("inspect"));
  await executeGoalAmendment(store, request("adopt", {...basis(view), operation_id: "adopt"}));
  await executeGoalAmendment(store, request("propose", {...basis(view), operation_id: "prepare", proposal_id: "p1", template_id: "contract-check",
    evidence_refs: ["evidence:gap"], replan_obligation_id: obligation}));
  const baseline = await store.loadAuthority();if (baseline.status !== "loaded") throw new Error("missing");
  const intent = baseline.head.shared_goal_intent as JsonObject;
  const proposal = (intent.proposals as JsonObject[])[0];
  assert.deepEqual(((await executeGoalAmendment(store, request("inspect"))).intent as JsonObject).proposals, [proposal]);
  const corruptions = [
    ...[{base_goal_revision: "1"}, {base_goal_revision: 2}, {base_work_digest: "invalid"},
      ...["A".repeat(64), "a".repeat(63), "a".repeat(65), "g".repeat(64), "sha256:" + "a".repeat(64)]
        .map(base_work_digest => ({base_work_digest})),
      {template_digest: "bad"}, {evidence_refs: ["/home/operator/log"]}, {proposer_agent_id: "outsider"},
      {replan_obligation_id: null}].map(patch => {
        const merged: JsonObject = {...proposal, ...patch};
        const {digest: _digest, ...content} = merged;
        return {...intent, proposals: [{...content, digest: canonicalAuthoritySha256(content)}]};
      }),
    {...intent, adoptions: {"agent-a": {goal_revision: 2, intent_digest: intent.intent_digest}}},
    {...intent, goal_revision: 2, created_todo_ids: ["todo-without-proposal"]},
  ];
  for (const [index, invalid] of corruptions.entries()) {
    const head = await store.loadAuthority();if (head.status !== "loaded") throw new Error("missing");
    await store.commitAuthority({expected_provider_revision: head.provider_revision, operation_id: `synthetic-corruption-${index}`, events: [], receipts: [],
      next_projection: {...baseline.head, shared_goal_intent: invalid}});
    const before = await store.loadAuthority();
    await assert.rejects(executeGoalAmendment(store, request("inspect")));
    assert.deepEqual(await store.loadAuthority(), before);
  }
});

test("same-base competing commits publish once and policy capacity refuses additional work", async t => {
  const directory = await mkdtemp(join(tmpdir(), "amendment-competing-"));t.after(() => rm(directory, {recursive: true, force: true}));
  const store = new SqliteAuthorityStore(directory, goalRef.goal_id);
  const seed = await store.commitAuthority({expected_provider_revision: null, operation_id: "seed", events: [], receipts: [], next_projection: {
    goal_id: goalRef.goal_id, todos: [], leases: [], todo_read_model: coordinationTodoReadModel([], TODO_DOMAIN_READ_RECORD_SCHEMA)}});
  if (seed.status !== "applied") throw new Error("seed failed");
  await executeGoalAmendment(store, request("configure", {actor_agent_id: null, operation_id: "root", root_intent: rootIntent,
    policy: {...policy, max_created_todos: 1}, expected_provider_revision: seed.provider_revision}));
  let view = await executeGoalAmendment(store, request("inspect"));
  await executeGoalAmendment(store, request("adopt", {...basis(view), operation_id: "adopt"}));
  const proposals = [];
  for (const key of ["first", "competing"]) {
    const prepared = await executeGoalAmendment(store, request("propose", {...basis(view), operation_id: `prepare-${key}`,
      proposal_id: key, template_id: "contract-check", evidence_refs: ["evidence:gap"], replan_obligation_id: obligation}));
    proposals.push(prepared.proposal as JsonObject);
  }
  const results = await Promise.allSettled(proposals.map(p => executeGoalAmendment(store, request("commit", {
    operation_id: `commit-${p.proposal_id}`, proposal_id: p.proposal_id, proposal_digest: p.digest}))));
  assert.equal(results.filter(r => r.status === "fulfilled" && r.value.status === "applied").length, 1);
  view = await executeGoalAmendment(store, request("inspect"));
  assert.equal((view.intent as JsonObject).goal_revision, 2);
  assert.equal((view.work_items as JsonObject[]).length, 1);
  const receipts = await Promise.all(proposals.map(p => store.readReceipt(`commit-${p.proposal_id}`)));
  assert.equal(receipts.filter(r => r.status === "found").length, 1);
  await executeGoalAmendment(store, request("adopt", {...basis(view), operation_id: "adopt-next"}));
  const prepared = await executeGoalAmendment(store, request("propose", {...basis(view), operation_id: "prepare-over-capacity",
    proposal_id: "over-capacity", template_id: "contract-check", evidence_refs: ["evidence:gap"], replan_obligation_id: obligation}));
  const before = await store.loadAuthority();
  await assert.rejects(executeGoalAmendment(store, request("commit", {operation_id: "over-capacity",
    proposal_id: "over-capacity", proposal_digest: (prepared.proposal as JsonObject).digest})), /creation capacity/);
  assert.deepEqual(await store.loadAuthority(), before);
  assert.equal((await store.readReceipt("over-capacity")).status, "missing");
});

for (const Store of [FileAuthorityStore, SqliteAuthorityStore]) {
  for (const substitute of [false, true]) {
    test(`${Store.name}: adoption must acknowledge the admitted receiver and Goal basis (substitute=${substitute})`, async t => {
      const directory = await mkdtemp(join(tmpdir(), "adoption-"));
      const reopen = (): AuthorityStore => {
        if (Store === SqliteAuthorityStore) closeAllSqliteAuthorityHandles();
        return new Store(directory, goalRef.goal_id);
      };
      t.after(async () => {
        if (Store === SqliteAuthorityStore) closeAllSqliteAuthorityHandles();
        await rm(directory, {recursive: true, force: true});
      });
      const seed = await reopen().commitAuthority({expected_provider_revision: null, operation_id: "seed",
        events: [], receipts: [], next_projection: {goal_id: goalRef.goal_id, todos: [], leases: [],
          todo_read_model: coordinationTodoReadModel([], TODO_DOMAIN_READ_RECORD_SCHEMA)}});
      assert.equal(seed.status, "applied");
      const root = await executeGoalAmendment(reopen(), request("configure", {actor_agent_id: null,
        operation_id: "root", root_intent: rootIntent, policy, expected_provider_revision: seed.provider_revision}));
      assert.equal(root.status, "applied");
      const base = basis(await executeGoalAmendment(reopen(), request("inspect")));
      const adopt = request("adopt", {...base, operation_id: "adopt"});
      const expected = {goal_ref: goalRef, agent_id: "agent-a", based_on_goal_revision: 1,
        intent_digest: root.intent_digest, execution_authority_granted: false};
      const before = await reopen().loadAuthority();
      assert.equal(before.status, "loaded");
      const preview = await executeGoalAmendment(reopen(), {...adopt, dry_run: true});
      assert.partialDeepStrictEqual(preview, {...expected, status: "planned", changed: false});
      assert.deepEqual(await reopen().loadAuthority(), before);
      assert.deepEqual(await reopen().readReceipt("adopt"), {status: "missing"});

      // Lose a valid reply or substitute only the receiver before persistence.
      const recorded = {...expected, changed: true, agent_id: substitute ? "agent-b" : "agent-a"};
      const writer = reopen();
      const commit = writer.commitAuthority.bind(writer);
      writer.commitAuthority = async input => {
        const original = input.receipts[0];
        assert.deepEqual(original.result, {...expected, changed: true});
        if (substitute) return commit({...input, receipts: [{...original, result: recorded}]});
        await commit(input);
        throw new Error("lost adoption reply");
      };
      const response = await executeGoalAmendment(writer, adopt);
      const after = await reopen().loadAuthority();
      assert.equal(after.status, "loaded");
      assert.deepEqual(after.head, {...before.head, shared_goal_intent: {...before.head.shared_goal_intent as JsonObject,
        adoptions: {"agent-a": {goal_revision: 1, intent_digest: root.intent_digest}}}});
      const receipt = await reopen().readReceipt("adopt");
      assert.equal(receipt.status, "found");
      assert.equal(receipt.receipts.length, 1);
      assert.partialDeepStrictEqual(receipt.receipts[0], {goal_id: goalRef.goal_id, operation_id: "adopt"});
      assert.equal(receipt.cursor, after.cursor);
      assert.equal(receipt.provider_revision, after.provider_revision);
      assert.deepEqual(receipt.receipts[0].result, recorded);
      const retry = await executeGoalAmendment(reopen(), adopt);
      const scan = await reopen().scanCommitted(null, 5);
      assert.equal(scan.status, "page");
      assert.deepEqual(scan.transactions.map(row => row.operation_id), ["seed", "root", "adopt"]);
      assert.deepEqual(scan.transactions[2].projection, after.head);
      assert.deepEqual(await reopen().readReceipt("adopt"), receipt);
      assert.deepEqual(scan.transactions[2].receipts, receipt.receipts);
      assert.deepEqual(await reopen().loadAuthority(), after);
      if (!substitute) {
        assert.partialDeepStrictEqual(response, {...expected, ok: true, status: "recovered", changed: true});
        assert.partialDeepStrictEqual(retry, {...expected, ok: true, status: "replayed", changed: false,
          original_receipt: receipt.receipts[0]});
        if (Store === FileAuthorityStore) await t.test("replay agrees with Lean", async t => {
          const examples = await adoptionExamples(reopen(), adopt, receipt);
          const model = readFileSync(new URL("../models/goal_amendment/Adoption.lean", import.meta.url), "utf8");
          const check = spawnSync(process.env.LEAN_BIN ?? "lean", ["-DwarningAsError=true", "--stdin"],
            {encoding: "utf8", input: [model, "open Adoption", ...examples, ""].join("\n"), timeout: 30000});
          if (check.error && "code" in check.error && check.error.code === "ENOENT") return t.skip("Lean unavailable");
          assert.ifError(check.error);
          assert.equal(check.status, 0, check.stdout + check.stderr);
        });
        return;
      }
      for (const result of [response, retry]) {
        assert.partialDeepStrictEqual(result, {ok: false, status: "failed", changed: false,
          reason_code: "invalid_coordination_command_receipt", execution_authority_granted: false});
      }
    });
  }
}

// Vary each observed field independently under the same real operation envelope.
// Only the receipt read is substituted. The production command decides replay.
async function adoptionExamples(store: AuthorityStore, adopt: JsonObject,
  found: Extract<AuthorityStoreReceiptResult, {status: "found"}>) {
  const examples: string[] = [];
  const original = found.receipts[0];
  for (let mask = 0; mask < 128; mask++) {
    const bit = (index: number) => (mask >> index) & 1;
    const result = {goal_ref: {goal_id: bit(0) ? "other" : goalRef.goal_id,
      goal_instance_id: bit(1) ? "ginst_" + "b".repeat(32) : goalRef.goal_instance_id},
      agent_id: bit(2) ? "agent-b" : "agent-a", based_on_goal_revision: 1 + bit(3),
      intent_digest: bit(4) ? "f".repeat(64) : adopt.base_intent_digest,
      changed: !bit(5), execution_authority_granted: !!bit(6)};
    store.readReceipt = async () => ({...found, receipts: [{...original, result}]});
    const replay = await executeGoalAmendment(store, adopt);
    assert.equal(replay.ok, mask === 0, JSON.stringify(result));
    if (mask) assert.equal(replay.reason_code, "invalid_coordination_command_receipt");
    const observed = [bit(0), bit(1), bit(2), result.based_on_goal_revision, bit(4)];
    const row = `⟨⟨${observed.join(",")}⟩,${result.changed},${result.execution_authority_granted}⟩`;
    examples.push(`example : acknowledges ⟨0,0,0,1,0⟩ ${row} = ${replay.ok} := by decide`);
  }
  return examples;
}
