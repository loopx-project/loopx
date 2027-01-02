import assert from "node:assert/strict";
import {randomUUID} from "node:crypto";
import {mkdtemp, rm, writeFile, readFile, mkdir} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";
import {execFile, execFileSync} from "node:child_process";
import {promisify} from "node:util";
import {openLocalAuthorityStore, selectLocalSqliteAuthority} from "../../loopx/control_plane/coordination/local_authority_provider.ts";
import {engageLegacyCoordinationWriterFence} from "../../loopx/control_plane/coordination/legacy_writer_fence.ts";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import type {AuthorityStore, AuthorityStoreCommit} from "../../loopx/control_plane/coordination/authority_store.ts";
import {configureGoalAcceptance} from "../../loopx/control_plane/goals/acceptance_authority.ts";
import {executeTodoContinuation} from "../../loopx/control_plane/coordination/todo_continuation.ts";
import {executeCanonicalTaskLeaseLifecycle} from "../../loopx/control_plane/coordination/task_lease_lifecycle.ts";
import {executeCoordinationTodoUpdate} from "../../loopx/control_plane/coordination/todo_update.ts";
import {indexCoordinationProjection, prepareCoordinationProjectionCommit} from "../../loopx/control_plane/coordination/coordination_projection.ts";
import {canonicalAuthoritySha256} from "../../loopx/control_plane/coordination/authority_store_codec.ts";
import {productionScaleCoordinationFixture, PRODUCTION_SCALE_VALIDATION_DECLARATION} from "./production_scale_coordination_fixture.ts";
import {resolveTestPython} from "../../scripts/test-python.mjs";

// The CLI under test is the source checkout's own interpreter, never a bare
// `python3` alias that may be an incompatible system interpreter.
const executeFile = promisify(execFile);
const PYTHON = resolveTestPython();

async function loaded(store: AuthorityStore) {
  const head = await store.loadAuthority();
  assert.equal(head.status, "loaded");
  if (head.status !== "loaded") throw new Error("fixture must be loaded");
  return head;
}

async function fixture(t: test.TestContext, provider: "file" | "sqlite") {
  const root = await mkdtemp(join(tmpdir(), "leased-continuation-"));
  t.after(() => rm(root, {recursive: true, force: true}));
  if (provider === "sqlite") await selectLocalSqliteAuthority(root, "goal-a", true);
  const store: AuthorityStore = await openLocalAuthorityStore(root, "goal-a");
  const scale = productionScaleCoordinationFixture("goal-a", "native");
  // These commands use the live clock. The shared snapshot has fixed historical deadlines.
  const expires = new Date(Date.now() + 3_600_000).toISOString();
  for (const lease of scale.projection.leases as JsonObject[]) {
    if (lease.status === "active") lease.expires_at = expires;
  }
  assert.equal((await store.commitAuthority({operation_id: "seed", expected_provider_revision: null,
    next_projection: scale.projection, events: [], receipts: []})).status, "applied");
  const base = {goal_id: "goal-a", todo_id: scale.completion_todo_id, agent_id: "agent-a",
    registered_agents: scale.registered_agents, session_id: "source", workspace: root};
  const sourceProof = {idempotency_key: scale.completion_lease_idempotency_key,
    expected_version: scale.completion_lease_expected_version};
  const receiverProof = {idempotency_key: "receiver-execution", expected_version: sourceProof.expected_version + 1};
  const prepare = {...base, action: "prepare", operation_id: "prepare", lease_proof: sourceProof,
    expected_provider_revision: (await loaded(store)).provider_revision,
    context: {work_summary: "The implementation is ready for independent validation", next_steps: ["Run the declared check"]}};
  const transfer = () => executeCanonicalTaskLeaseLifecycle(store, {operation: "transfer", goal_id: base.goal_id,
    todo_id: base.todo_id, owner: base.agent_id, idempotency_key: sourceProof.idempotency_key,
    expected_version: sourceProof.expected_version, new_owner: "agent-b", new_idempotency_key: receiverProof.idempotency_key,
    ttl_seconds: 2700, transfer_claim: true, registered_agents: base.registered_agents, now: new Date()});
  const receiver = {...base, agent_id: "agent-b", session_id: "receiver", lease_proof: receiverProof};
  const inspect = () => executeTodoContinuation(store, {...receiver, action: "inspect"});
  const adopt = async () => ({...receiver, action: "adopt", operation_id: "adopt",
    expected_provider_revision: (await loaded(store)).provider_revision});
  return {root, store, base, prepare, sourceProof, receiverProof, transfer, receiver, inspect, adopt, scale};
}

async function patch(store: AuthorityStore, todoId: string, extra: JsonObject) {
  const head = await loaded(store);
  const todo = indexCoordinationProjection(head.head, "goal-a").todos.get(todoId)!;
  assert.equal((await store.commitAuthority(prepareCoordinationProjectionCommit({goal_id: "goal-a",
    operation_id: `change-${randomUUID()}`, expected_provider_revision: head.provider_revision,
    projection: head.head, mutations: [{kind: "todo_upsert", todo: {...todo, ...extra}}]}))).status, "applied");
}

async function idleHandoff(t: test.TestContext, provider: "file" | "sqlite", note?: string) {
  const f = await fixture(t, provider);
  if (note === undefined) assert.equal((await executeTodoContinuation(f.store, f.prepare)).ok, true);
  else await patch(f.store, f.base.todo_id, {note});
  const path = join(f.root, "registry.json");
  const registry = {agents: f.base.registered_agents};
  const sha256 = canonicalAuthoritySha256(registry);
  await writeFile(path, JSON.stringify(registry));
  const artifact = join(f.root, "report.txt");
  await writeFile(artifact, "Ready");
  const request = {...f.base, action: "transfer", target_agent_id: "agent-b", operation_id: "send",
    registry_source: {path, sha256}, expected_registry_sha256: sha256, artifacts: ["report.txt"],
    expected_provider_revision: (await loaded(f.store)).provider_revision};
  const release = async () => {
    const result = await executeCanonicalTaskLeaseLifecycle(f.store, {operation: "release", goal_id: f.base.goal_id,
      todo_id: f.base.todo_id, owner: f.base.agent_id, ...f.sourceProof, ttl_seconds: null,
      registered_agents: f.base.registered_agents, now: new Date()});
    assert.equal(result.status, "applied");
    return {...request, expected_provider_revision: (await loaded(f.store)).provider_revision};
  };
  return {...f, artifact, request, release};
}

for (const provider of ["file", "sqlite"] as const) {
  test(`${provider}: revision-bound adoption requires an active hard-lease sender receipt for idle transfer`, async t => {
    const f = await idleHandoff(t, provider);
    const request = await f.release();
    const commits: AuthorityStoreCommit[] = [];
    const commit = f.store.commitAuthority.bind(f.store);
    f.store.commitAuthority = async command => {
      commits.push(structuredClone(command));
      const result = await commit(command);
      // Interrupt between the sender claim and receiver transfer.
      if (commits.length === 1) await rm(f.artifact);
      return result;
    };
    assert.equal((await executeTodoContinuation(f.store, request)).sender_prepared, true);
    assert.equal(commits.length, 1);
    const sender = commits[0]!;
    assert.equal(sender.expected_provider_revision, request.expected_provider_revision);
    const reader = await openLocalAuthorityStore(f.root, request.goal_id);
    const prepared = await loaded(reader);
    const original = await reader.readReceipt(sender.operation_id);
    if (original.status !== "found") assert.fail("missing sender receipt");
    assert.equal(original.provider_revision, prepared.provider_revision);
    assert.deepEqual(sender.next_projection, prepared.head);
    assert.equal((original.receipts[0]!.result as JsonObject).handoff_mode, "hard_lease");
    const source = indexCoordinationProjection(prepared.head, request.goal_id).leases.get(request.todo_id)!;
    assert.equal(source.owner, request.agent_id);
    assert.equal(source.status, "active");
    assert.deepEqual((original.receipts[0]!.result as JsonObject).lease, source);
    await writeFile(f.artifact, "Ready");

    const read = f.store.readReceipt.bind(f.store);
    const checks: string[] = [];
    async function attempt(hard: boolean, active: boolean, replay: boolean) {
      f.store.readReceipt = async id => {
        const receipt = structuredClone(await read(id));
        if (id === sender.operation_id && receipt.status === "found") {
          const claim = receipt.receipts[0]!.result as JsonObject;
          if (!hard) claim.handoff_mode = "soft_claim";
          if (!active) (claim.lease as JsonObject).status = "released";
        }
        return receipt;
      };
      const before = await loaded(reader);
      const count = commits.length;
      const result = await executeTodoContinuation(f.store, request);
      const after = await loaded(reader);
      const index = indexCoordinationProjection(after.head, request.goal_id);
      const lease = index.leases.get(request.todo_id)!;
      const moved = lease.owner === request.target_agent_id;
      const wrote = before.provider_revision !== after.provider_revision;
      assert.equal(commits.length - count, Number(wrote));
      assert.equal(moved, replay || wrote);
      assert.equal(index.todos.get(request.todo_id)?.claimed_by, lease.owner);
      assert.equal(lease.status, "active");
      assert.equal(lease.lease_epoch, Number(source.lease_epoch) + Number(moved));
      assert.equal(lease.version, Number(source.version) + Number(moved));
      if (!wrote) assert.deepEqual(after, before);
      const transfer = commits[1];
      if (transfer) {
        assert.equal(transfer.expected_provider_revision, prepared.provider_revision);
        assert.deepEqual(transfer.next_projection, after.head);
        const durable = await reader.readReceipt(transfer.operation_id);
        if (durable.status !== "found") assert.fail("missing transfer receipt");
        assert.equal(durable.provider_revision, after.provider_revision);
        const decision = durable.receipts[0]!.result as JsonObject;
        assert.equal(decision.claimed_by, request.target_agent_id);
        assert.deepEqual(decision.lease, lease);
      }
      checks.push(`example : observe ${replay} ${hard} ${active} = (${result.ok}, ${wrote}, ${moved}) := by decide`);
      if (!hard || !active) {
        assert.equal(result.ok, false);
        assert.equal(result.result, undefined);
        assert.equal(wrote, false);
      } else {
        assert.equal(result.ok, true);
        assert.equal((result.result as JsonObject).status, replay ? "replayed" : "applied");
        assert.equal(moved, true);
      }
    }
    for (const replay of [false, true]) {
      await attempt(true, false, replay);
      await attempt(false, true, replay);
      await attempt(false, false, replay);
      await attempt(true, true, replay);
    }
    assert.equal(commits.length, 2);
    assert.deepEqual(await reader.readReceipt(sender.operation_id), original);
    if (process.env.LOOPX_TEST_NATIVE_LEAN === "1") {
      const model = await readFile(new URL("../models/handoff/Preparation.lean", import.meta.url), "utf8");
      execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
        input: [model, "open Preparation", ...checks].join("\n"), timeout: 60000,
      });
    }
  });

  test(`${provider}: idle handoff refuses a live execution, stale review, changed registration or note`, async t => {
    const f = await idleHandoff(t, provider);
    const busy = await loaded(f.store);
    const inspect = async (extra: JsonObject = {}) => {
      const result = await executeTodoContinuation(f.store, {...f.base, action: "inspect",
        target_agent_id: "agent-b", ...extra}, async () => { throw new Error("No code worktree"); });
      return (result.preview as JsonObject).next_action;
    };
    const missing = {artifacts: ["missing.txt"]};
    assert.equal(await inspect(), "inspect_with_proof");
    assert.equal(await inspect(missing), "inspect_with_proof");
    assert.equal((await executeTodoContinuation(f.store, f.request)).reason_code, "todo_lease_conflict");
    assert.deepEqual(await loaded(f.store), busy);
    const request = await f.release();
    const before = await loaded(f.store);
    assert.equal(await inspect(), "review_transfer");
    assert.equal(await inspect(missing), "restore_inputs");
    for (const extra of [{session_id: "other"}, {lease_proof: f.sourceProof}]) {
      assert.equal(await inspect({...extra, ...missing}), "resolve_execution");
      assert.equal(await inspect(extra), "resolve_execution");
    }
    assert.equal((await executeTodoContinuation(f.store, f.request)).reason_code, "provider_revision_mismatch");
    for (const extra of [{agent_id: "agent-b", target_agent_id: "agent-a"}, {target_agent_id: "agent-a"},
      {session_id: "other"}, {target_agent_id: "absent"}, {lease_proof: f.sourceProof},
      {artifacts: ["missing.txt"]}, {context: {}}, {work_summary: "replace"}]) {
      assert.equal((await executeTodoContinuation(f.store, {...request, ...extra})).ok, false);
    }
    const registry = await readFile(request.registry_source.path);
    await writeFile(request.registry_source.path, "{}");
    assert.equal((await executeTodoContinuation(f.store, request)).ok, false);
    await writeFile(request.registry_source.path, registry);
    assert.deepEqual(await loaded(f.store), before);
    for (const change of [{text: "New requirements"}, {note: "Keep this ordinary note"}, {note: null}]) {
      await patch(f.store, f.base.todo_id, change);
      const head = await loaded(f.store);
      assert.equal(await inspect(), "resolve_execution");
      assert.equal(await inspect(missing), "resolve_execution");
      const result = await executeTodoContinuation(f.store, {...request, expected_provider_revision: head.provider_revision});
      assert.equal(result.reason_code, "continuation_not_ready");
      assert.deepEqual(await loaded(f.store), head);
    }
  });

  for (const fault of ["edit", "interrupt", "registration"]) {
    test(`${provider}: idle handoff after sender preparation and ${fault}`, async t => {
      const f = await idleHandoff(t, provider);
      const request = await f.release();
      const commit = f.store.commitAuthority.bind(f.store);
      f.store.commitAuthority = async command => {
        f.store.commitAuthority = commit;
        const applied = await commit(command);
        assert.equal(applied.status, "applied");
        if (fault === "edit") await patch(f.store, f.base.todo_id, {text: "Competing revision"});
        if (fault === "interrupt") await rm(f.artifact);
        if (fault === "registration") await writeFile(request.registry_source.path, "{}");
        return applied;
      };
      const refused = await executeTodoContinuation(f.store, request);
      assert.equal(refused.ok, false);
      assert.equal(refused.sender_prepared, true);
      const pending = await loaded(f.store);
      const index = indexCoordinationProjection(pending.head, f.base.goal_id);
      assert.equal(index.todos.get(f.base.todo_id)?.claimed_by, "agent-a");
      assert.equal(index.leases.get(f.base.todo_id)?.owner, "agent-a");
      assert.equal(index.leases.get(f.base.todo_id)?.status, "active");
      assert.equal((await executeTodoContinuation(f.store, {...request, operation_id: "different"})).ok, false);
      if (fault !== "interrupt") {
        assert.equal((await executeTodoContinuation(f.store, request)).ok, false);
        assert.deepEqual(await loaded(f.store), pending);
        return;
      }
      await writeFile(f.artifact, "Ready");
      const moved = await executeTodoContinuation(f.store, request);
      assert.equal((moved.result as JsonObject).status, "applied");
      assert.doesNotMatch(JSON.stringify(moved), /idempotency_key|claim-|work_summary/u);
      const head = await loaded(f.store);
      const received = indexCoordinationProjection(head.head, f.base.goal_id);
      const lease = received.leases.get(f.base.todo_id)!;
      assert.equal(lease.owner, "agent-b");
      assert.equal(received.todos.get(f.base.todo_id)?.claimed_by, "agent-b");
      assert.match(String(lease.idempotency_key), /^claim-[a-f0-9]{64}$/u);
      assert.equal(lease.version, Number(index.leases.get(f.base.todo_id)?.version) + 1);
      const adopt = {...await f.adopt(), lease_proof: {idempotency_key: lease.idempotency_key, expected_version: lease.version}};
      for (const extra of [{session_id: f.base.session_id}, {lease_proof: f.sourceProof}]) {
        assert.equal((await executeTodoContinuation(f.store, {...adopt, ...extra})).ok, false);
      }
      assert.equal((await executeTodoContinuation(f.store, adopt)).current_authority_verified, true);
      const final = await loaded(f.store);
      await rm(f.artifact);
      const replay = await executeTodoContinuation(f.store, request);
      assert.equal((replay.result as JsonObject).status, "replayed");
      assert.equal((replay.result as JsonObject).operation_id, (moved.result as JsonObject).operation_id);
      assert.deepEqual(await loaded(f.store), final);
    });
  }
}

for (const provider of ["file", "sqlite"] as const) {
  test(`${provider}: a pinned inspection refuses a new revision without disclosing the next note`, async t => {
    const f = await fixture(t, provider);
    const request = {...f.base, action: "inspect", expected_provider_revision: f.prepare.expected_provider_revision};
    assert.equal((await executeTodoContinuation(f.store, request)).ok, true);
    assert.equal((await executeTodoContinuation(f.store, f.prepare)).ok, true);
    const saved = await loaded(f.store);
    const stale = await executeTodoContinuation(f.store, request);
    assert.equal(stale.reason_code, "provider_revision_mismatch");
    assert.equal(stale.preview, undefined);
    assert.equal(stale.digest, undefined);
    assert.equal((await executeTodoContinuation(f.store, {...request, expected_provider_revision: null})).note_state, "current");
    assert.deepEqual(await loaded(f.store), saved);
  });

  test(`${provider}: selected receiver respects the same restrictions as claim transfer`, async t => {
    const f = await fixture(t, provider);
    const request = {...f.base, action: "inspect", target_agent_id: "agent-b", lease_proof: f.sourceProof};
    const blocked: [JsonObject, string][] = [
      [{bound_agent: "agent-a"}, "bound_agent_mismatch"],
      [{bound_agent: null, excluded_agents: ["agent-b"]}, "actor_excluded"],
    ];
    for (const [constraint, code] of blocked) {
      await patch(f.store, f.base.todo_id, constraint);
      const before = await loaded(f.store);
      const read = await executeTodoContinuation(f.store, {...request, expected_provider_revision: before.provider_revision});
      assert.equal(read.reason_code, code);
      assert.equal(read.preview, undefined);
      assert.equal((await f.transfer()).reason_code, code);
      assert.deepEqual(await loaded(f.store), before);
    }
  });

  test(`${provider}: targeted preview is a compact read, including without proof`, async t => {
    const f = await fixture(t, provider);
    assert.equal((await executeTodoContinuation(f.store, f.prepare)).ok, true);
    const before = await loaded(f.store);
    const request = {...f.base, action: "inspect", target_agent_id: "agent-b", expected_provider_revision: before.provider_revision};
    const result = await executeTodoContinuation(f.store, request);
    assert.equal(result.target_agent_id, "agent-b");
    assert.equal((result.preview as JsonObject).next_action, "inspect_with_proof");
    assert.equal((result.preview as JsonObject).can_adopt, false);
    assert.equal(JSON.stringify(result).includes(f.prepare.context.work_summary), false);
    assert.deepEqual(Object.keys(result).sort(), ["agent_id", "goal_id", "ok", "preview", "provider_revision", "target_agent_id"]);
    const missing = await executeTodoContinuation(f.store, {...request, lease_proof: f.sourceProof, artifacts: ["missing.md"]});
    assert.equal((missing.preview as JsonObject).next_action, "restore_inputs");
    for (const bad of [{target_agent_id: "agent-a"}, {target_agent_id: "not-registered"},
      {agent_id: "agent-b", target_agent_id: "agent-a"}]) {
      assert.equal((await executeTodoContinuation(f.store, {...request, ...bad})).ok, false);
    }
    assert.deepEqual(await loaded(f.store), before);
  });

  test(`${provider}: a required file gates prepare before it can replace the selected note`, async t => {
    const f = await fixture(t, provider);
    const original = "Keep the first attempt for review.";
    await patch(f.store, f.base.todo_id, {note: original});
    const before = await loaded(f.store);
    const request = {...f.prepare, expected_provider_revision: before.provider_revision, artifacts: ["report.md"],
      context: {work_summary: original, approaches_tried: [
        {approach: "First export", outcome: "failed", reason: "Input changed"}]}};
    const missing = await executeTodoContinuation(f.store, request);
    assert.equal(missing.ok, false);
    assert.equal(missing.reason_code, "continuation_not_ready");
    const absent = await executeTodoContinuation(f.store, {...request, workspace: join(f.root, "absent"), artifacts: []});
    assert.equal(absent.reason_code, "continuation_not_ready");
    const unproven = await executeTodoContinuation(f.store, {...request, lease_proof: null});
    assert.equal(unproven.reason_code, "lease_fence_required");
    assert.equal((await f.store.readReceipt(request.operation_id)).status, "missing");
    assert.deepEqual(await loaded(f.store), before);
    await writeFile(join(f.root, "report.md"), "ready");
    assert.equal((await executeTodoContinuation(f.store, request)).ok, true);
    const committed = await loaded(f.store);
    await rm(join(f.root, "report.md"));
    assert.equal((await executeTodoContinuation(f.store, request)).ok, false);
    assert.deepEqual(await loaded(f.store), committed);
    assert.equal((await f.store.readReceipt(request.operation_id)).status, "found");
    await writeFile(join(f.root, "report.md"), "ready");
    assert.equal(((await executeTodoContinuation(f.store, request)).result as JsonObject).status, "replayed");
    assert.equal((await f.transfer()).status, "applied");
    const inspection = await f.inspect();
    assert.equal((inspection.digest as JsonObject).work_summary, original);
    assert.equal((inspection.preview as JsonObject).failed_attempt_count, 1);
    assert.ok(!JSON.stringify(inspection.preview).includes(original));
    const adopt = {...await f.adopt(), artifacts: request.artifacts};
    assert.equal((await executeTodoContinuation(f.store, adopt)).ok, true);
    const after = await loaded(f.store);
    for (const key of ["todos", "leases"]) {
      const others = (head: JsonObject) => (head[key] as JsonObject[]).filter(row => row.todo_id !== f.base.todo_id);
      assert.deepEqual(others(after.head), others(before.head));
    }
  });

  for (const change of ["requirements", "lease"]) test(`${provider}: a change to ${change} invalidates preparation despite unchanged note`, async t => {
    const f = await fixture(t, provider);
    const commit = f.store.commitAuthority.bind(f.store);
    f.store.commitAuthority = async request => {
      f.store.commitAuthority = commit;
      const result = await commit(request);
      if (change === "requirements") await patch(f.store, f.base.todo_id, {text: "Review the revised deliverable"});
      else {
        const released = await executeCanonicalTaskLeaseLifecycle(f.store, {operation: "release", goal_id: f.base.goal_id,
          todo_id: f.base.todo_id, owner: f.base.agent_id, idempotency_key: f.sourceProof.idempotency_key,
          expected_version: f.sourceProof.expected_version, ttl_seconds: null,
          registered_agents: f.base.registered_agents, now: new Date()});
        assert.equal(released.status, "applied");
      }
      return result;
    };
    const raced = await executeTodoContinuation(f.store, f.prepare);
    const after = await loaded(f.store);
    assert.equal(raced.ok, false);
    assert.equal(raced.note_readback_verified, false);
    assert.equal(raced.provider_revision, after.provider_revision);
    assert.notEqual((raced.result as JsonObject).provider_revision, raced.provider_revision);
    assert.equal(raced.reason_code, "continuation_not_ready");
    assert.equal((raced.result as JsonObject).status, "applied");
    assert.equal((await f.inspect()).note_state, change === "requirements" ? "stale" : "current");
    assert.equal((await executeTodoContinuation(f.store, f.prepare)).ok, false);
    assert.deepEqual(await loaded(f.store), after);
  });

  test(`${provider}: only an explicit action can adopt after preparation`, async t => {
    const f = await fixture(t, provider);
    const first = await executeTodoContinuation(f.store, f.prepare);
    assert.equal(first.ok, true);
    const adopt = {...f.base, action: "adopt", session_id: "second-session", operation_id: "accept", lease_proof: f.sourceProof,
      expected_provider_revision: first.provider_revision};
    for (const action of [["inspect"], ["prepare"], ["adopt"]]) {
      await assert.rejects(executeTodoContinuation(f.store, {...adopt, action}), /invalid continuation action/);
    }
    assert.equal((await f.store.readReceipt(adopt.operation_id)).status, "missing");
    assert.equal((await executeTodoContinuation(f.store, adopt)).ok, true);
    // A checkpoint restore retries both operations after losing the adopt response.
    const replay = await executeTodoContinuation(f.store, f.prepare);
    assert.equal(replay.ok, true);
    assert.notEqual(replay.provider_revision, first.provider_revision);
    assert.equal((replay.result as JsonObject).provider_revision, first.provider_revision);
    assert.equal(((await executeTodoContinuation(f.store, adopt)).adoption as JsonObject).status, "replayed");
  });

  test(`${provider}: linked evidence review follows the private inspection step, never the transfer`, async t => {
    const f = await fixture(t, provider);
    const source = {...f.base, action: "inspect", lease_proof: f.sourceProof};
    const inspect = (extra: JsonObject = {}) => executeTodoContinuation(f.store, {...source, ...extra});
    const node = "question_original";
    const plain = "Check the trial. Source refs and Explore in prose are not task links.";
    await patch(f.store, f.base.todo_id, {note: plain, explore_result_node_refs: []});
    assert.equal((await inspect()).evidence_review, undefined);
    assert.equal((await inspect({draft: true})).evidence_review, undefined);

    await patch(f.store, f.base.todo_id, {explore_result_node_refs: [node]});
    const before = await loaded(f.store);
    const initial = await inspect();
    const draft = await inspect({draft: true});
    assert.equal((initial.preview as JsonObject).next_action, "prepare_if_agreed");
    assert.match(String(initial.evidence_review), /before.*prepar/i);
    assert.match(String(initial.evidence_review), /explore_result_node_refs/);
    assert.match(String(initial.evidence_review), /settlement/i);
    assert.equal(draft.evidence_review, initial.evidence_review);
    assert.deepEqual((draft.draft as JsonObject).context, {work_summary: plain});
    assert.equal((await executeTodoContinuation(f.store, {...f.base, action: "inspect"})).evidence_review, undefined);
    assert.equal((await inspect({target_agent_id: "agent-b"})).evidence_review, undefined);
    assert.deepEqual(await loaded(f.store), before);

    const prepared = await executeTodoContinuation(f.store, {...f.prepare,
      expected_provider_revision: before.provider_revision, context: {work_summary: plain, source_refs: [node]}});
    assert.equal(prepared.ok, true);
    assert.equal(prepared.evidence_review, undefined);
    assert.equal((await inspect()).evidence_review, undefined);
    assert.equal((await f.inspect()).evidence_review, undefined);
    assert.equal((await f.transfer()).status, "applied");
    const transferred = await loaded(f.store);
    const ready = await f.inspect();
    assert.equal(ready.note_state, "current");
    assert.equal(ready.can_adopt, true);
    assert.equal((ready.preview as JsonObject).next_action, "review_adoption");
    assert.deepEqual((ready.digest as JsonObject).source_refs, [node]);
    assert.match(String(ready.evidence_review), /explore turn-context.*--result-node/);
    assert.match(String(ready.evidence_review), /finding_id/);
    assert.match(String(ready.evidence_review), /evidence_refs.*trial basis.*result/);
    assert.doesNotMatch(JSON.stringify(ready.preview), /evidence_review|question_original|turn-context/);
    assert.equal((await executeTodoContinuation(f.store,
      {...f.receiver, action: "inspect", artifacts: ["missing"]})).evidence_review, undefined);
    assert.deepEqual(await loaded(f.store), transferred);
    const {registry} = await handoffCli(f);
    const {stdout} = await executeFile(PYTHON, ["-m", "loopx.cli", "--registry", registry,
      "--runtime-root", f.root, "handoff", "inspect", "--format", "digest", "--goal-id", "goal-a",
      "--todo-id", f.base.todo_id, "--agent-id", "agent-b", "--session-id", "receiver",
      "--workspace", f.root, "--task-lease-idempotency-key", f.receiverProof.idempotency_key,
      "--task-lease-expected-version", String(f.receiverProof.expected_version)],
      {env: {...process.env, PYTHONPATH: process.cwd()}, timeout: 60000});
    assert.ok(stdout.includes(String(ready.evidence_review)));
    assert.ok(stdout.includes(String(ready.next_step)));

    await patch(f.store, f.base.todo_id, {explore_result_node_refs: [node, "question_added"]});
    const stale = await f.inspect();
    assert.equal(stale.note_state, "stale");
    assert.equal(stale.can_adopt, false);
    assert.doesNotMatch(String(stale.evidence_review), /--result-node/);
  });

  test(`${provider}: inspection distinguishes owner proof, context, environment and source session`, async t => {
    const f = await fixture(t, provider);
    const source = {...f.base, action: "inspect"};
    const before = await loaded(f.store);
    const missingProof = await executeTodoContinuation(f.store, source);
    assert.equal(missingProof.can_adopt, false);
    assert.equal((missingProof.preview as JsonObject).next_action, "inspect_with_proof");
    assert.equal((missingProof.execution_authority as JsonObject).reason_code, "lease_fence_required");
    assert.match(String(missingProof.next_step), /--task-lease-idempotency-key.*--task-lease-expected-version/);
    assert.doesNotMatch(String(missingProof.next_step), /transfer|prepare/);
    const owner = {...source, lease_proof: f.sourceProof};
    const wrong = await executeTodoContinuation(f.store, {...owner,
      lease_proof: {...f.sourceProof, expected_version: f.sourceProof.expected_version + 1}});
    assert.equal((wrong.preview as JsonObject).next_action, "resolve_execution");
    assert.equal((wrong.preview as JsonObject).can_adopt, false);
    const initial = await executeTodoContinuation(f.store, owner);
    assert.equal((initial.preview as JsonObject).next_action, "prepare_if_agreed");
    assert.equal((initial.preview as JsonObject).source_session_matches, null);
    assert.equal((initial.preview as JsonObject).failed_attempt_count, null);
    assert.equal(initial.note_state, "missing");
    assert.equal((initial.availability as JsonObject).ready, true);
    assert.match(String(initial.next_step), /handoff prepare/);
    assert.doesNotMatch(String(initial.next_step), /restore/i);
    assert.deepEqual(await loaded(f.store), before);

    const preparation = await executeTodoContinuation(f.store, {...f.prepare, context: {
      ...f.prepare.context, approaches_tried: [
        {approach: "First route", outcome: "failed", reason: "Missing input"},
        {approach: "Second route", outcome: "partial", reason: "Pending review"}]}});
    assert.equal(preparation.ok, true);
    assert.equal(preparation.preview, undefined);
    const prepared = await loaded(f.store);
    const same = await executeTodoContinuation(f.store, owner);
    assert.equal(same.can_adopt, false);
    assert.equal((same.preview as JsonObject).source_session_matches, true);
    assert.equal((same.preview as JsonObject).next_action, "inspect_from_receiver");
    const changeOwner = await executeTodoContinuation(f.store, {...owner, target_agent_id: "agent-b"});
    assert.equal((changeOwner.preview as JsonObject).next_action, "review_transfer");
    assert.equal((changeOwner.preview as JsonObject).can_adopt, false);
    assert.match(String(same.next_step), /source session/i);
    const waiting = await f.inspect();
    assert.equal(waiting.can_adopt, false);
    assert.equal((waiting.preview as JsonObject).next_action, "resolve_execution");
    assert.match(String(waiting.next_step), /transfer --transfer-claim/);
    assert.deepEqual(await loaded(f.store), prepared);

    assert.equal((await f.transfer()).status, "applied");
    const received = await loaded(f.store);
    const missingFile = await executeTodoContinuation(f.store,
      {...f.receiver, action: "inspect", artifacts: ["report.md"]});
    assert.equal(missingFile.can_adopt, false);
    assert.equal((missingFile.preview as JsonObject).next_action, "restore_inputs");
    assert.equal((missingFile.preview as JsonObject).missing_artifact_count, 1);
    assert.equal(missingFile.note_state, "current");
    assert.match(String(missingFile.next_step), /restore/i);
    assert.doesNotMatch(String(missingFile.next_step), /prepare/);
    await writeFile(join(f.root, "report.md"), "review");
    const ready = await executeTodoContinuation(f.store,
      {...f.receiver, action: "inspect", artifacts: ["report.md"]});
    assert.equal(ready.can_adopt, true);
    // The standalone preview may cross a display boundary. No note, task
    // prose, raw session identity, artifact path or execution key travels.
    assert.deepEqual(ready.preview, {
      goal_id: "goal-a", todo_id: f.base.todo_id, provider_revision: received.provider_revision,
      agent_id: "agent-b", claimed_by: "agent-b", note_state: "current", source_session_matches: false,
      execution_authority: {allowed: true, reason_code: "terminal_fence_verified"},
      workspace_available: true, artifact_count: 1, missing_artifact_count: 0, failed_attempt_count: 1,
      can_adopt: true, next_action: "review_adoption",
    });
    assert.equal(ready.next_step, indexCoordinationProjection(received.head, "goal-a").todos.get(f.base.todo_id)!.text);
    assert.deepEqual(await loaded(f.store), received);
  });

  test(`${provider}: leased context crosses claim transfer, durable adoption and current execution readback`, async t => {
    const f = await fixture(t, provider);
    const before = await loaded(f.store);
    const prepared = await executeTodoContinuation(f.store, f.prepare);
    assert.equal(prepared.ok, true, JSON.stringify(prepared));
    assert.equal((await executeTodoContinuation(f.store, f.prepare)).ok, true);
    const sourceNote = indexCoordinationProjection((await loaded(f.store)).head, "goal-a").todos.get(f.base.todo_id)!.note;
    assert.equal((await f.inspect()).can_adopt, false);
    const stolen = await executeTodoContinuation(f.store, await f.adopt());
    assert.equal(stolen.reason_code, "continuation_transfer_required");
    const transferred = await f.transfer();
    assert.equal(transferred.status, "applied", JSON.stringify(transferred));
    const packet = await f.inspect();
    assert.equal(packet.note_state, "current");
    assert.equal(packet.can_adopt, true, JSON.stringify(packet));
    const head = await loaded(f.store);
    const todo = indexCoordinationProjection(head.head, "goal-a").todos.get(f.base.todo_id)!;
    assert.notEqual(todo.note, sourceNote); // Only the exact owner-bound fingerprint changes.
    assert.equal(JSON.parse(String(todo.note)).work_summary, f.prepare.context.work_summary);
    const request = await f.adopt();
    const adopted = await executeTodoContinuation(f.store, request);
    assert.equal(adopted.ok, true, JSON.stringify(adopted));
    assert.equal(adopted.current_authority_verified, true);
    assert.equal((adopted.adoption as JsonObject).changed, false);
    assert.equal((await executeTodoContinuation(f.store, request)).ok, true);
    const adoptedHead = await loaded(f.store);
    assert.deepEqual(adoptedHead.head, head.head); // Receipt cannot mutate claim, lease or unrelated work.
    assert.equal((adoptedHead.head.todos as unknown[]).length, (before.head.todos as unknown[]).length);
    const update = {goal_id: "goal-a", todo_id: f.base.todo_id, expected_role: "agent",
      registered_agents: f.base.registered_agents, dry_run: false, now: new Date(), clear_fields: [], patch: {text: "Receiver continues the validated implementation"}};
    const former = await executeCoordinationTodoUpdate(f.store, {...update, actor_agent_id: "agent-a", operation_id: "old-owner",
      lease_idempotency_key: f.sourceProof.idempotency_key, lease_expected_version: f.sourceProof.expected_version});
    assert.equal(former.status, "failed");
    const continued = await executeCoordinationTodoUpdate(f.store, {...update, actor_agent_id: "agent-b", operation_id: "receiver-work",
      lease_idempotency_key: f.receiverProof.idempotency_key, lease_expected_version: f.receiverProof.expected_version});
    assert.equal(continued.status, "applied", JSON.stringify(continued));
    // A historical adoption receipt cannot certify work after facts have changed.
    assert.equal((await executeTodoContinuation(f.store, request)).ok, false);
    assert.equal((await f.store.readReceipt("adopt")).status, "found");
  });
}

for (const provider of ["file", "sqlite"] as const) test(`${provider}: leased preparation requires exact proof; context cannot inject operational proof`, async t => {
  const f = await fixture(t, provider);
  const before = await loaded(f.store);
  for (const proof of [null, {...f.sourceProof, expected_version: 999}, {...f.sourceProof, idempotency_key: "wrong"}]) {
    assert.equal((await executeTodoContinuation(f.store, {...f.prepare, lease_proof: proof})).ok, false);
    assert.deepEqual(await loaded(f.store), before);
    assert.equal((await f.store.readReceipt("prepare")).status, "missing");
  }
  await assert.rejects(executeTodoContinuation(f.store, {...f.prepare, lease_proof: {idempotency_key: "partial"}}), /lease_proof/);
  await assert.rejects(executeTodoContinuation(f.store, {...f.prepare,
    context: {...f.prepare.context, lease_proof: f.sourceProof}}), /unknown context field/);
  assert.equal((await f.store.readReceipt("prepare")).status, "missing");
  const released = await executeCanonicalTaskLeaseLifecycle(f.store, {operation: "release", goal_id: f.base.goal_id,
    todo_id: f.base.todo_id, owner: f.base.agent_id, idempotency_key: f.sourceProof.idempotency_key,
    expected_version: f.sourceProof.expected_version, ttl_seconds: null, registered_agents: f.base.registered_agents, now: new Date()});
  assert.equal(released.status, "applied", JSON.stringify(released));
  const inactive = await loaded(f.store);
  assert.equal((await executeTodoContinuation(f.store, {...f.prepare,
    expected_provider_revision: inactive.provider_revision})).ok, false);
  assert.deepEqual(await loaded(f.store), inactive);
  assert.equal((await f.store.readReceipt("prepare")).status, "missing");
});

test("claim transfer never refreshes previously stale context", async t => {
  const f = await fixture(t, "file");
  assert.equal((await executeTodoContinuation(f.store, f.prepare)).ok, true);
  await patch(f.store, f.base.todo_id, {text: "The requirements changed before transfer"});
  const original = indexCoordinationProjection((await loaded(f.store)).head, "goal-a").todos.get(f.base.todo_id)!.note;
  assert.equal((await f.transfer()).status, "applied");
  assert.equal(indexCoordinationProjection((await loaded(f.store)).head, "goal-a").todos.get(f.base.todo_id)!.note, original);
  const stale = await f.inspect();
  assert.equal(stale.note_state, "stale");
  assert.equal((stale.preview as JsonObject).source_session_matches, null);
  assert.equal((stale.preview as JsonObject).failed_attempt_count, null);
  assert.match(String(stale.next_step), /handoff prepare/);
  assert.doesNotMatch(String(stale.next_step), /restore/i);
  assert.equal((await executeTodoContinuation(f.store, await f.adopt())).ok, false);
});

test("adoption seals intent, recovers lost acknowledgement, and refuses a released lease on replay", async t => {
  const f = await fixture(t, "sqlite");
  assert.equal((await executeTodoContinuation(f.store, f.prepare)).ok, true);
  assert.equal((await f.transfer()).status, "applied");
  const request = await f.adopt();
  const commit = f.store.commitAuthority.bind(f.store);
  f.store.commitAuthority = async input => { await commit(input); throw new Error("lost response after commit"); };
  const recovered = await executeTodoContinuation(f.store, request);
  assert.equal(recovered.ok, true, JSON.stringify(recovered));
  assert.equal((recovered.adoption as JsonObject).status, "recovered");
  f.store.commitAuthority = commit;
  const collision = await executeTodoContinuation(f.store, {...request, session_id: "another-receiver-session"});
  assert.equal((collision.adoption as JsonObject).reason_code, "coordination_operation_identity_mismatch");
  const released = await executeCanonicalTaskLeaseLifecycle(f.store, {operation: "release", goal_id: "goal-a",
    todo_id: f.base.todo_id, owner: "agent-b", idempotency_key: f.receiverProof.idempotency_key,
    expected_version: f.receiverProof.expected_version, ttl_seconds: null, registered_agents: f.base.registered_agents, now: new Date()});
  assert.equal(released.status, "applied", JSON.stringify(released));
  assert.equal((await f.inspect()).can_adopt, false);
  assert.equal((await executeTodoContinuation(f.store, request)).ok, false);
  assert.equal((await f.store.readReceipt("adopt")).status, "found");
});

test("concurrent canonical edits cannot be hidden by receipt-only adoption", async t => {
  const f = await fixture(t, "file");
  assert.equal((await executeTodoContinuation(f.store, f.prepare)).ok, true);
  assert.equal((await f.transfer()).status, "applied");
  const request = await f.adopt();
  const commit = f.store.commitAuthority.bind(f.store);
  f.store.commitAuthority = async input => {
    f.store.commitAuthority = commit;
    await patch(f.store, f.base.todo_id, {text: "Concurrent requirements"});
    return commit(input);
  };
  assert.equal((await executeTodoContinuation(f.store, request)).ok, false);
  assert.equal((await f.store.readReceipt("adopt")).status, "missing");
});


async function handoffCli(f: Awaited<ReturnType<typeof fixture>>) {
  const state = join(f.root, "ACTIVE_GOAL_STATE.md"), registry = join(f.root, "registry.json");
  await writeFile(state, "---\ngoal_id: goal-a\n---\n\n# Workspace\n\n## Agent Todo\n");
  await writeFile(registry, JSON.stringify({common_runtime_root: f.root, goals: [{id: "goal-a", repo: f.root,
    state_file: "ACTIVE_GOAL_STATE.md", coordination: {agent_model: "peer_v1", handoff_mode: "hard_lease",
      registered_agents: ["agent-a", "agent-b"]}}]}));
  const fence = await engageLegacyCoordinationWriterFence({schema_version: "loopx_legacy_coordination_writer_fence_engage_request_v0",
    runtime_root: f.root, goal_id: "goal-a", state_path: state,
    fence: {schema_version: "loopx_legacy_coordination_writer_fence_v0", state: "engaged", goal_id: "goal-a",
      fence_id: "fixture", source_version: "fixture", source_projection_sha256: "sha256:fixture",
      expected_shadow_provider_revision: "fixture"}});
  assert.equal(fence.status, "applied", JSON.stringify(fence));
  const run = async (args: string[]) => {
    const {stdout} = await executeFile(PYTHON, ["-m", "loopx.cli", "--registry", registry,
      "--runtime-root", f.root, "--format", "json", ...args],
      {env: {...process.env, PYTHONPATH: process.cwd()}, timeout: 60000, maxBuffer: 4 * 1024 * 1024});
    return JSON.parse(stdout);
  };
  const handoff = (action: string, agent: string, session: string, extra: string[] = []) => run([
    "handoff", action, "--goal-id", "goal-a", "--todo-id", f.base.todo_id,
    "--agent-id", agent, "--session-id", session, "--workspace", f.root, ...extra]);
  return {state, registry, run, handoff};
}

for (const provider of ["file", "sqlite"] as const) test(`${provider}: idle handoff via public CLI`, async t => {
  const f = await idleHandoff(t, provider);
  const {handoff} = await handoffCli(f);
  await f.release();
  const committed = await loaded(f.store);
  const source = await handoff("inspect", "agent-a", "source");
  assert.equal(source.preview.execution_authority.allowed, false);
  assert.equal(source.preview.can_adopt, false);
  assert.match(source.next_step, /--target-agent-id/u);
  assert.doesNotMatch(source.next_step, /--transfer-claim/u);
  assert.deepEqual(await loaded(f.store), committed);
  const inputs = ["--target-agent-id", "agent-b", "--artifact", "report.txt"];
  await rm(f.artifact);
  const missing = await handoff("inspect", "agent-a", "source", inputs);
  assert.equal(missing.preview.next_action, "restore_inputs");
  assert.equal(missing.preview.missing_artifact_count, 1);
  assert.equal(missing.preview.execution_authority.allowed, false);
  assert.equal(missing.preview.can_adopt, false);
  assert.deepEqual(await loaded(f.store), committed);
  await writeFile(f.artifact, "Ready");
  const preview = await handoff("inspect", "agent-a", "source", inputs);
  assert.equal(preview.provider_revision, committed.provider_revision);
  assert.equal(preview.target_agent_id, "agent-b");
  assert.equal(preview.preview.next_action, "review_transfer");
  assert.equal(preview.preview.execution_authority.allowed, false);
  assert.equal(preview.preview.can_adopt, false);
  assert.equal(preview.digest, undefined);
  assert.deepEqual(await loaded(f.store), committed);
  const args = [...inputs, "--operation-id", "send-one", "--expected-revision", preview.provider_revision];
  const sent = await handoff("transfer", "agent-a", "source", args);
  assert.equal(sent.result.claimed_by, "agent-b");
  assert.doesNotMatch(JSON.stringify(sent), /idempotency_key|claim-|work_summary/u);
  const repeated = await handoff("transfer", "agent-a", "source", args);
  assert.equal(repeated.result.operation_id, sent.result.operation_id);
  assert.equal(repeated.result.status, "replayed");
});

for (const provider of ["file", "sqlite"] as const) test(`${provider}: public CLI delivers prepared and adopted current context`, async t => {
  const f = await fixture(t, provider);
  const {state, registry, run, handoff} = await handoffCli(f);
  const sourceArgs = ["--task-lease-idempotency-key", f.sourceProof.idempotency_key,
    "--task-lease-expected-version", String(f.sourceProof.expected_version)];
  const prepareArgs = [...sourceArgs, "--operation-id", "cli-prepare",
    "--expected-revision", String(f.prepare.expected_provider_revision), "--rationale", "Continue with the preserved decision"];
  const beforePrepare = await loaded(f.store);
  for (const ids of [[], ["--todo-id", "another", "--todo-id", f.base.todo_id]]) {
    await assert.rejects(run(["handoff", "inspect", "--goal-id", "goal-a", "--agent-id", "agent-a",
      "--session-id", "source", ...ids, ...sourceArgs]), error => {
      const response = JSON.parse((error as Error & {stdout: string}).stdout);
      assert.equal(response.reason_code, "invalid_continuation_request");
      assert.equal(response.preview, undefined);
      return true;
    });
  }
  await assert.rejects(handoff("prepare", "agent-a", "source", prepareArgs.slice(sourceArgs.length)), error => {
    const failure = error as Error & {code: number; stdout: string};
    assert.equal(failure.code, 1);
    assert.equal(JSON.parse(failure.stdout).ok, false);
    return true;
  });
  assert.deepEqual(await loaded(f.store), beforePrepare);
  await assert.rejects(handoff("prepare", "agent-a", "source", [...prepareArgs, "--artifact", "absent.md"]), error => {
    const result = JSON.parse((error as Error & {stdout: string}).stdout);
    assert.equal(result.reason_code, "continuation_not_ready");
    assert.equal(result.ok, false);
    return true;
  });
  assert.deepEqual(await loaded(f.store), beforePrepare);
  assert.equal((await f.store.readReceipt("cli-prepare")).status, "missing");
  const pending = await handoff("prepare", "agent-a", "source", prepareArgs);
  await assert.rejects(handoff("inspect", "agent-a", "source",
    ["--expected-revision", String(f.prepare.expected_provider_revision)]), error => {
    const stale = JSON.parse((error as Error & {stdout: string}).stdout);
    assert.equal(stale.reason_code, "provider_revision_mismatch");
    assert.equal(stale.digest, undefined);
    return true;
  });
  assert.equal(pending.ok, true); // Missing local display declaration cannot erase the canonical write.
  assert.equal(pending.projection_delivery, "pending");
  assert.equal(pending.projection_outbox.retry_business_mutation, false);
  const committed = await loaded(f.store);
  const declarations = join(f.root, "goals", "goal-a", "todo-validation-declarations");
  await mkdir(declarations, {recursive: true});
  await writeFile(join(declarations, `${f.base.todo_id}.json`), JSON.stringify({
    schema_version: "loopx_todo_completion_validation_declaration_v0", goal_id: "goal-a", todo_id: f.base.todo_id,
    declaration: PRODUCTION_SCALE_VALIDATION_DECLARATION,
    declaration_sha256: canonicalAuthoritySha256(PRODUCTION_SCALE_VALIDATION_DECLARATION)}));
  const prepared = await handoff("prepare", "agent-a", "source", prepareArgs);
  assert.equal(prepared.ok, true);
  assert.equal((await loaded(f.store)).provider_revision, committed.provider_revision);
  assert.ok(["delivered", "current"].includes(prepared.projection_delivery), JSON.stringify(prepared));
  const projected = async () => {
    const {stdout} = await executeFile(PYTHON, ["-c",
      "import json,sys; from pathlib import Path; from loopx.control_plane.todos.active_state_todo_parser import parse_todo_source; rows=parse_todo_source(Path(sys.argv[1]).read_text())[0]['agent']; print(json.dumps(next(r for r in rows if r['todo_id']==sys.argv[2])))",
      state, f.base.todo_id], {env: {...process.env, PYTHONPATH: process.cwd()}});
    return JSON.parse(stdout);
  };
  assert.equal(JSON.parse((await projected()).note).rationale, "Continue with the preserved decision");
  const transfer = await run(["task-lease", "transfer", "--goal-id", "goal-a", "--todo-id", f.base.todo_id,
    "--owner", "agent-a", "--idempotency-key", f.sourceProof.idempotency_key,
    "--expected-version", String(f.sourceProof.expected_version), "--new-owner", "agent-b",
    "--new-idempotency-key", f.receiverProof.idempotency_key, "--ttl-seconds", "2700", "--transfer-claim"]);
  assert.equal(transfer.ok, true, JSON.stringify(transfer));
  const receiverArgs = ["--task-lease-idempotency-key", f.receiverProof.idempotency_key,
    "--task-lease-expected-version", String(f.receiverProof.expected_version)];
  const {stdout: digest} = await executeFile(PYTHON, ["-m", "loopx.cli", "--registry", registry,
    "--runtime-root", f.root, "handoff", "inspect", "--format", "digest", "--goal-id", "goal-a",
    "--todo-id", f.base.todo_id, "--agent-id", "agent-b", "--session-id", "receiver",
    "--workspace", f.root, "--artifact", "missing.md", ...receiverArgs],
    {env: {...process.env, PYTHONPATH: process.cwd()}, timeout: 60000});
  assert.match(digest, /Current claimant: agent-b/);
  assert.match(digest, /Can adopt: no/);
  assert.match(digest, /Restore.*artifact/i);
  assert.doesNotMatch(digest, /handoff prepare/);
  const inspect = await handoff("inspect", "agent-b", "receiver", receiverArgs);
  assert.equal(inspect.can_adopt, true, JSON.stringify(inspect));
  assert.equal(inspect.preview.next_action, "review_adoption");
  assert.equal(inspect.preview.provider_revision, inspect.provider_revision);
  assert.equal(inspect.preview.failed_attempt_count, null);
  const beforeInspect = await readFile(state, "utf8");
  await handoff("inspect", "agent-b", "receiver", receiverArgs);
  assert.equal(await readFile(state, "utf8"), beforeInspect);
  const adopted = await handoff("adopt", "agent-b", "receiver", [...receiverArgs,
    "--operation-id", "cli-adopt", "--expected-revision", inspect.provider_revision]);
  assert.equal(adopted.current_authority_verified, true, JSON.stringify(adopted));
  assert.equal(adopted.preview, undefined);
  assert.ok(["delivered", "current"].includes(adopted.projection_delivery));
  assert.equal((await projected()).claimed_by, "agent-b");
});


for (const blocker of ["expired", "acceptance"]) test(`current ${blocker} hold defeats a historical adoption receipt`, async t => {
  const f = await fixture(t, "file");
  assert.equal((await executeTodoContinuation(f.store, f.prepare)).ok, true);
  assert.equal((await f.transfer()).status, "applied");
  const request = await f.adopt();
  assert.equal((await executeTodoContinuation(f.store, request)).ok, true);
  const head = await loaded(f.store);
  if (blocker === "acceptance") {
    const result = await configureGoalAcceptance(f.store, {goal_id: "goal-a", operation_id: "acceptance-hold",
      actor_agent_id: null, expected_provider_revision: head.provider_revision,
      document: {objective: "Validate the selected work", non_goals: [],
        scope: {kind: "selected_work", todo_ids: [f.base.todo_id]},
        criteria: [{id: "check", description: "Independent check passes", validation_argv: ["true"], validation_timeout_seconds: 10}],
        bindings: []}});
    assert.equal(result.status, "applied", JSON.stringify(result));
  } else {
    const lease = indexCoordinationProjection(head.head, "goal-a").leases.get(f.base.todo_id)!;
    assert.equal((await f.store.commitAuthority(prepareCoordinationProjectionCommit({goal_id: "goal-a",
      operation_id: "expire", expected_provider_revision: head.provider_revision, projection: head.head,
      mutations: [{kind: "lease_upsert", lease: {...lease, expires_at: "2020-01-01T00:00:00Z"}}]}))).status, "applied");
  }
  assert.equal((await f.inspect()).can_adopt, false);
  const rejected = await executeTodoContinuation(f.store, request);
  assert.equal(rejected.ok, false);
  if (blocker === "acceptance") assert.equal(rejected.reason_code, "goal_acceptance_unbound");
  assert.equal((await f.store.readReceipt("adopt")).status, "found");
});

for (const provider of ["file", "sqlite"] as const) {
  test(`${provider}: reviewed draft preserves the selected owner's note and binds preparation to the review`, async t => {
    const f = await fixture(t, provider);
    const original = '  Line one\r\n"\\🧭\n ';
    await patch(f.store, f.base.todo_id, {note: original});
    const start = await loaded(f.store);
    const inspect = {...f.base, lease_proof: f.sourceProof, action: "inspect", draft: true};
    const run = (req: JsonObject) => executeTodoContinuation(f.store, req);
    const preview = await run(inspect);
    assert.equal(preview.ok, true);
    assert.deepEqual((preview.draft as JsonObject).context, {work_summary: original});
    assert.equal((preview.draft as JsonObject).failed_attempt_count, null);
    assert.equal(preview.can_adopt, undefined);
    for (const extra of [{agent_id: "agent-b"}, {lease_proof: undefined}, {target_agent_id: "agent-b"},
      {context: {work_summary: "replace"}}, {context: {next_steps: [""]}}, {context: {agent_id: "agent-b"}}]) {
      const request = JSON.parse(JSON.stringify({...inspect, ...extra}));
      const denied = await run(request);
      assert.equal(denied.ok, false);
      assert.equal(denied.draft, undefined);
    }
    const context = {next_steps: ["Test the report"], files_touched: [{action: "edited", path: "report.txt"}],
      approaches_tried: [{approach: "Export", reason: "Input missing", outcome: "failed"}]};
    const path = join(f.root, "report.txt");
    await writeFile(path, "ok");
    const reviewed = await run({...inspect, context});
    const draft = reviewed.draft as JsonObject;
    assert.equal(draft.failed_attempt_count, 1);
    assert.deepEqual(draft.recorded_outputs, {count: 1, ready: true});
    assert.notEqual(draft.id, (preview.draft as JsonObject).id);
    const prepare = {...f.prepare, context, draft_id: draft.id, expected_provider_revision: start.provider_revision};
    for (const extra of [{draft_id: ""}, {session_id: "different"}, {context: {...context, next_steps: ["Publish"]}},
      {expected_provider_revision: f.prepare.expected_provider_revision}, {draft_id: (preview.draft as JsonObject).id}]) {
      assert.equal((await run({...prepare, ...extra})).ok, false);
    }
    await rm(path);
    assert.equal((await run(prepare)).ok, false);
    assert.deepEqual(await loaded(f.store), start);
    assert.equal((await f.store.readReceipt("prepare")).status, "missing");
    await writeFile(path, "ok");
    const saved = await run(prepare);
    assert.equal(saved.note_readback_verified, true);
    const after = await loaded(f.store);
    const rows = (h: typeof after) => indexCoordinationProjection(h.head, f.base.goal_id);
    const read = await run({...f.base, action: "inspect", lease_proof: f.sourceProof});
    assert.equal(read.claimed_by, "agent-a");
    assert.deepEqual(JSON.parse(JSON.stringify(read.digest)), {...context, work_summary: original});
    assert.equal((read.preview as JsonObject).failed_attempt_count, 1);
    assert.equal((await run(inspect)).ok, false);
    assert.equal(((await run(prepare)).result as JsonObject).status, "replayed");
    assert.equal((await run({...prepare, operation_id: "different"})).ok, false);
    assert.equal((await run({...prepare, expected_provider_revision: after.provider_revision})).ok, false);
    assert.deepEqual(await loaded(f.store), after);
    assert.deepEqual(rows(after).leases, rows(start).leases);
    for (const [key, row] of rows(start).todos) {
      if (key !== f.base.todo_id) assert.deepEqual(rows(after).todos.get(key), row);
    }
    await patch(f.store, f.base.todo_id, {text: "New requirements"});
    assert.equal((await run(inspect)).ok, false);
    assert.equal((await run(prepare)).ok, false);
  });

  test(`${provider}: reviewed draft refuses lossy conversions and stale plain notes`, async t => {
    const f = await fixture(t, provider);
    const request = {...f.base, action: "inspect", lease_proof: f.sourceProof, draft: true};
    const draft = () => executeTodoContinuation(f.store, request);
    for (const note of [" ", "🧭".repeat(1000) + "x", '{"kind":"other"}', '{broken']) {
      await patch(f.store, f.base.todo_id, {note});
      const head = await loaded(f.store);
      assert.equal((await draft()).ok, false);
      assert.deepEqual(await loaded(f.store), head);
    }
    await patch(f.store, f.base.todo_id, {note: "🧭".repeat(1000)});
    const first = await draft();
    assert.equal(first.ok, true);
    await patch(f.store, f.base.todo_id, {note: "New note from another window"});
    const after = await loaded(f.store);
    const changed = await draft();
    assert.notEqual((first.draft as JsonObject).id, (changed.draft as JsonObject).id);
    const {context: _, ...prepare} = f.prepare;
    for (const revision of [first.provider_revision, after.provider_revision]) {
      assert.equal((await executeTodoContinuation(f.store, {...prepare, draft_id: (first.draft as JsonObject).id,
        expected_provider_revision: revision})).ok, false);
    }
    assert.deepEqual(await loaded(f.store), after);
  });

  test(`${provider}: reviewed draft cannot recover an ordinary replacement or outlive its execution`, async t => {
    const f = await fixture(t, provider);
    await patch(f.store, f.base.todo_id, {note: "Keep this text"});
    const inspect = {...f.base, action: "inspect", draft: true, lease_proof: f.sourceProof};
    const review = await executeTodoContinuation(f.store, inspect);
    const args = {...f.prepare, context: {work_summary: "Keep this text"}, expected_provider_revision: review.provider_revision};
    assert.equal((await executeTodoContinuation(f.store, args)).ok, true);
    const head = await loaded(f.store);
    const collision = await executeTodoContinuation(f.store, {...args, draft_id: (review.draft as JsonObject).id});
    assert.equal(collision.ok, false);
    assert.equal((collision.result as JsonObject).reason_code, "coordination_operation_identity_mismatch");
    assert.deepEqual(await loaded(f.store), head);
    await patch(f.store, f.base.todo_id, {note: "Working again"});
    const next = await executeTodoContinuation(f.store, inspect);
    const released = await executeCanonicalTaskLeaseLifecycle(f.store, {operation: "release", goal_id: f.base.goal_id,
      todo_id: f.base.todo_id, owner: f.base.agent_id, ...f.sourceProof, ttl_seconds: null,
      registered_agents: f.base.registered_agents, now: new Date()});
    assert.equal(released.status, "applied");
    const idle = await loaded(f.store);
    assert.equal((await executeTodoContinuation(f.store, inspect)).ok, false);
    const stale = await executeTodoContinuation(f.store, {...f.base, action: "prepare", operation_id: "stale",
      expected_provider_revision: next.provider_revision, draft_id: (next.draft as JsonObject).id, lease_proof: f.sourceProof});
    assert.equal(stale.ok, false);
    assert.deepEqual(await loaded(f.store), idle);
  });

  test(`${provider}: reviewed draft via public CLI needs an explicit summary for missing notes`, async t => {
    const f = await fixture(t, provider);
    const {handoff} = await handoffCli(f);
    const proof = ["--task-lease-idempotency-key", f.sourceProof.idempotency_key,
      "--task-lease-expected-version", String(f.sourceProof.expected_version)];
    const start = await loaded(f.store);
    assert.equal(indexCoordinationProjection(start.head, f.base.goal_id).todos.get(f.base.todo_id)!.note, undefined);
    const file = join(f.root, "context.json");
    const rejected = (args: string[]) => assert.rejects(handoff("inspect", "agent-a", "source", args), error =>
      JSON.parse(String((error as {stdout: string}).stdout)).ok === false);
    await rejected([...proof, "--draft"]);
    await writeFile(file, JSON.stringify({work_summary: "Check the export", approaches_tried: []}));
    const args = [...proof, "--from-context", file];
    await rejected([...args, "--draft", "--target-agent-id", "agent-b"]);
    const preview = await handoff("inspect", "agent-a", "source", [...args, "--draft"]);
    assert.equal(preview.draft.context.work_summary, "Check the export");
    assert.equal(preview.draft.failed_attempt_count, 0);
    assert.deepEqual(await loaded(f.store), start);
    const prepare = [...args, "--draft-id", preview.draft.id, "--expected-revision", preview.provider_revision,
      "--operation-id", "confirm-draft"];
    assert.equal((await handoff("prepare", "agent-a", "source", prepare)).note_readback_verified, true);
    assert.equal((await handoff("prepare", "agent-a", "source", prepare)).result.status, "replayed");
    const fresh = await handoff("inspect", "agent-a", "source", proof);
    assert.equal(fresh.note_state, "current");
    assert.equal(fresh.preview.failed_attempt_count, 0);
    assert.equal(fresh.preview.source_session_matches, true);
    assert.equal(fresh.digest.work_summary, "Check the export");
  });
}

for (const provider of ["file", "sqlite"] as const) {
  const original = "  Keep the first attempt.\r\n";
  async function idleDraft(t: test.TestContext) {
    const f = await idleHandoff(t, provider, original);
    const {registry_source, expected_registry_sha256, artifacts} = f.request;
    const base = {...f.base, idle: true, registry_source, expected_registry_sha256, artifacts,
      context: {next_steps: ["Review the output"], files_touched: [{action: "created", path: "report.txt"}]}};
    const run = (request: JsonObject) => executeTodoContinuation(f.store, request,
      async () => { throw new Error("This task has no repository"); });
    const inspect = {...base, action: "inspect", draft: true};
    const confirm = (preview: JsonObject) => ({...base, action: "prepare", operation_id: "save-once",
      expected_provider_revision: preview.provider_revision, draft_id: (preview.draft as JsonObject).id});
    return {...f, run, inspectDraft: inspect, confirm};
  }

  test(`${provider}: recorded outputs gate idle review and transfer at the same revision`, async t => {
    const f = await idleDraft(t);
    await f.release();
    assert.equal((await f.run(f.confirm(await f.run(f.inspectDraft)))).ok, true);
    const before = await loaded(f.store);
    const request = {...f.request, review_outputs: true, artifacts: [], expected_provider_revision: before.provider_revision};
    const inspect = async (session_id = f.base.session_id) => (await f.run({...f.base, session_id, action: "inspect",
      target_agent_id: request.target_agent_id, review_outputs: true})).preview as JsonObject;
    assert.equal((await inspect()).next_action, "review_transfer");
    await rm(f.artifact);
    assert.equal((await inspect("other")).recorded_outputs, undefined);
    const missing = await inspect();
    assert.equal(missing.next_action, "restore_inputs");
    assert.deepEqual(missing.recorded_outputs, {ready: false, count: 1});
    assert.doesNotMatch(JSON.stringify(missing), /report.txt|idempotency_key|first attempt/u);
    assert.equal((await f.run(request)).reason_code, "continuation_not_ready");
    assert.deepEqual(await loaded(f.store), before);
    await writeFile(f.artifact, "Restored");
    assert.equal((await inspect()).next_action, "review_transfer");
    // A file can disappear again between sender preparation and the transfer CAS.
    const commit = f.store.commitAuthority.bind(f.store);
    f.store.commitAuthority = async command => {
      f.store.commitAuthority = commit;
      const result = await commit(command);
      await rm(f.artifact);
      return result;
    };
    const interrupted = await f.run(request);
    assert.equal(interrupted.ok, false);
    assert.equal(interrupted.sender_prepared, true);
    const pending = await loaded(f.store);
    assert.equal(indexCoordinationProjection(pending.head, f.base.goal_id).todos.get(f.base.todo_id)?.claimed_by, "agent-a");
    await writeFile(f.artifact, "Restored");
    assert.equal((await f.run(request)).ok, true);
    const moved = await loaded(f.store);
    assert.equal((await f.run(request)).ok, true);
    assert.deepEqual(await loaded(f.store), moved);
  });

  test(`${provider}: idle draft plans without writing, then saves and releases in a single commit`, async t => {
    const f = await idleDraft(t);
    const start = await loaded(f.store);
    const denied = await f.run(f.inspectDraft);
    assert.equal(denied.ok, false);
    assert.doesNotMatch(JSON.stringify(denied), /first attempt|idempotency_key|claim-/u);
    assert.deepEqual(await loaded(f.store), start);
    await f.release();
    const before = await loaded(f.store);
    const view = await f.run(f.inspectDraft);
    assert.equal(view.ok, true, JSON.stringify(view));
    assert.deepEqual((view.draft as JsonObject).context, {...f.inspectDraft.context, work_summary: original});
    assert.doesNotMatch(JSON.stringify(view), /idempotency_key|claim-|registry_source/u);
    const confirm = f.confirm(view);
    for (const patch of [{session_id: "other"}, {agent_id: "agent-b"}, {context: {}},
      {lease_proof: f.sourceProof}, {target_agent_id: "agent-b"}, {artifacts: []}]) {
      assert.equal((await f.run({...confirm, ...patch})).ok, false);
    }
    const registry = await readFile(f.request.registry_source.path);
    await writeFile(f.request.registry_source.path, "{}");
    assert.equal((await f.run(confirm)).ok, false);
    await writeFile(f.request.registry_source.path, registry);
    await rm(f.artifact);
    assert.equal((await f.run(confirm)).ok, false);
    await writeFile(f.artifact, "Restored");
    assert.deepEqual(await loaded(f.store), before);
    const commit = f.store.commitAuthority.bind(f.store);
    let writes = 0;
    f.store.commitAuthority = async command => {
      writes++;
      const rows = indexCoordinationProjection(command.next_projection, f.base.goal_id);
      assert.equal(rows.leases.get(f.base.todo_id)?.status, "released");
      assert.notEqual(rows.todos.get(f.base.todo_id)?.note, original);
      const result = await commit(command);
      assert.equal(result.status, "applied");
      const read = f.store.readReceipt.bind(f.store);
      f.store.readReceipt = async () => {
        f.store.readReceipt = read;
        throw new Error("Receipt temporarily unavailable");
      };
      throw new Error("Lost acknowledgement");
    };
    const interrupted = await f.run(confirm);
    assert.equal(interrupted.status, "ambiguous");
    assert.deepEqual(interrupted.recovery, {operation_id: confirm.operation_id, retry_with_same_operation_id: true});
    const after = await loaded(f.store);
    const rows = indexCoordinationProjection(after.head, f.base.goal_id);
    const previous = indexCoordinationProjection(before.head, f.base.goal_id);
    const lease = rows.leases.get(f.base.todo_id)!;
    assert.equal(lease.status, "released");
    assert.equal(lease.owner, "agent-a");
    assert.equal(lease.version, f.sourceProof.expected_version + 1);
    assert.notEqual(lease.idempotency_key, f.sourceProof.idempotency_key);
    const saved = rows.todos.get(f.base.todo_id)!;
    assert.equal(saved.claimed_by, "agent-a");
    assert.equal(JSON.parse(String(saved.note)).work_summary, original);
    for (const [key, row] of previous.todos) if (key !== f.base.todo_id) {
      assert.deepEqual(rows.todos.get(key), row);
      assert.deepEqual(rows.leases.get(key), previous.leases.get(key));
    }
    const retry = await f.run(confirm);
    assert.equal(retry.note_readback_verified, true, JSON.stringify(retry));
    assert.equal((retry.result as JsonObject).status, "replayed");
    assert.doesNotMatch(JSON.stringify(retry), /first attempt|idempotency_key|claim-/u);
    assert.equal((await f.run({...confirm, operation_id: "different"})).ok, false);
    assert.equal(writes, 1);
    assert.deepEqual(await loaded(f.store), after);
  });

  test(`${provider}: idle draft loses a provider race without stranding a sender execution`, async t => {
    const f = await idleDraft(t);
    await f.release();
    const before = await loaded(f.store);
    const confirm = f.confirm(await f.run(f.inspectDraft));
    const commit = f.store.commitAuthority.bind(f.store);
    f.store.commitAuthority = async command => {
      f.store.commitAuthority = commit;
      await patch(f.store, f.base.todo_id, {note: "New instructions"});
      return commit(command);
    };
    for (let attempt = 0; attempt < 2; attempt++) {
      const result = await f.run(confirm);
      assert.equal(result.ok, false);
      assert.doesNotMatch(JSON.stringify(result), /New instructions|idempotency_key|claim-/u);
      const index = indexCoordinationProjection((await loaded(f.store)).head, f.base.goal_id);
      assert.equal(index.todos.get(f.base.todo_id)?.note, "New instructions");
      assert.deepEqual(index.leases, indexCoordinationProjection(before.head, f.base.goal_id).leases);
      assert.equal((await f.store.readReceipt(confirm.operation_id)).status, "missing");
    }
  });

  test(`${provider}: idle draft respects the acceptance guard even for the original owner`, async t => {
    const f = await idleDraft(t);
    await f.release();
    const confirm = f.confirm(await f.run(f.inspectDraft));
    const result = await configureGoalAcceptance(f.store, {goal_id: f.base.goal_id, operation_id: "hold",
      actor_agent_id: null, expected_provider_revision: confirm.expected_provider_revision as string,
      document: {objective: "Review this item", non_goals: [], scope: {kind: "selected_work", todo_ids: [f.base.todo_id]},
        criteria: [{id: "check", description: "Output verified", validation_argv: ["true"], validation_timeout_seconds: 10}],
        bindings: []}});
    assert.equal(result.status, "applied");
    const before = await loaded(f.store);
    const held = await f.run(f.inspectDraft);
    assert.equal(held.reason_code, "goal_acceptance_unbound");
    assert.equal(held.draft, undefined);
    assert.equal((await f.run(confirm)).ok, false);
    assert.deepEqual(await loaded(f.store), before);
  });

  test(`${provider}: idle draft via public CLI keeps transfer a separate review`, async t => {
    const f = await idleDraft(t);
    const {handoff} = await handoffCli(f);
    await f.release();
    const before = await loaded(f.store);
    const inspect = (...args: string[]) => handoff("inspect", "agent-a", "source", args);
    await assert.rejects(inspect("--idle"));
    await assert.rejects(inspect("--draft"));
    const view = await inspect("--idle", "--draft");
    assert.equal(view.draft.context.work_summary, original);
    assert.deepEqual(await loaded(f.store), before);
    const args = ["--idle", "--draft-id", view.draft.id, "--expected-revision", view.provider_revision,
      "--operation-id", "save-note"];
    const saved = await handoff("prepare", "agent-a", "source", args);
    assert.equal(saved.note_readback_verified, true);
    assert.doesNotMatch(JSON.stringify(saved), /first attempt|idempotency_key|claim-/u);
    assert.equal((await handoff("prepare", "agent-a", "source", args)).result.status, "replayed");
    const next = await inspect("--target-agent-id", "agent-b");
    assert.equal(next.preview.claimed_by, "agent-a");
    assert.equal(next.provider_revision, saved.provider_revision);
    assert.notEqual(next.provider_revision, view.provider_revision);
    const move = (revision: string) => handoff("transfer", "agent-a", "source", [
      "--target-agent-id", "agent-b", "--operation-id", "move-one", "--expected-revision", revision]);
    await assert.rejects(move(view.provider_revision));
    assert.equal((await move(next.provider_revision)).result.claimed_by, "agent-b");
    await assert.rejects(handoff("prepare", "agent-a", "source", args));
  });
}

for (const provider of ["file", "sqlite"] as const) {
  test(`${provider}: revision-bound adoption across receipt replay and another edit`, async t => {
    const f = await fixture(t, provider);
    assert.equal((await executeTodoContinuation(f.store, f.prepare)).ok, true);
    const old = await f.adopt();
    assert.equal((await f.transfer()).status, "applied");
    const request = await f.adopt();
    const reviewed = request.expected_provider_revision;
    assert.notEqual(reviewed, old.expected_provider_revision);
    const store = await openLocalAuthorityStore(f.root, "goal-a");
    const checks: string[] = [];
    // Only ordinal labels and booleans enter Lean. Keep the original
    // reviewed intent separate from any later request with the same ID.
    const revisions = [old.expected_provider_revision, reviewed];
    const intents = new Map<string, string>();
    async function observe(input: typeof request, expected: "deny" | "commit" | "replay" | "historical") {
      const before = await loaded(store);
      const rev = revisions.indexOf(before.provider_revision);
      assert.equal(rev, revisions.length - 1);
      const review = revisions.indexOf(input.expected_provider_revision);
      const receiver = [f.base.agent_id, f.receiver.agent_id].indexOf(input.agent_id);
      const session = [f.base.session_id, f.receiver.session_id, "other"].indexOf(input.session_id);
      assert.ok(Math.min(review, receiver, session) >= 0);
      const intent = `⟨${review}, ${receiver}, ${session}⟩`;
      const prior = intents.get(input.operation_id) ?? "none";
      const result = await executeTodoContinuation(store, input);
      const head = await loaded(store);
      const receipt = await store.readReceipt(input.operation_id);
      const adoption = result.adoption as JsonObject | undefined;
      const ok = expected === "commit" || expected === "replay";
      assert.equal(result.ok, ok);
      assert.equal(result.current_authority_verified === true, ok);
      const wrote = head.provider_revision !== before.provider_revision;
      assert.equal(wrote, expected === "commit");
      assert.equal(receipt.status, prior === "none" && !wrote ? "missing" : "found");
      if (expected !== "deny") {
        assert.equal(adoption?.status, wrote ? "no_change" : "replayed");
        assert.equal(adoption?.provider_revision === head.provider_revision, ok);
      }
      if (wrote) {
        revisions.push(head.provider_revision);
        intents.set(input.operation_id, `(some ${intent})`);
      }
      checks.push(`example : observe ${rev} ${prior} ${intent} = (${result.ok}, ${receipt.status === "found"}, ${wrote}) := by decide`);
    }
    await observe(old, "deny");
    await observe({...request, agent_id: "agent-a"}, "deny");
    await observe({...request, session_id: f.base.session_id}, "deny");
    await observe(request, "commit");
    const sealed = await store.readReceipt(request.operation_id);
    await observe(request, "replay");
    await observe({...request, session_id: "other"}, "deny");
    await observe(old, "deny");
    await patch(f.store, f.scale.supersede_todo_id, {text: "Other task changed"});
    revisions.push((await loaded(store)).provider_revision);
    await observe(request, "historical");
    await observe({...await f.adopt(), operation_id: "fresh"}, "commit");
    assert.deepEqual(await store.readReceipt(request.operation_id), sealed);

    if (process.env.LOOPX_TEST_NATIVE_LEAN === "1") {
      const model = await readFile(new URL("../../regression/HandoffParity.lean", import.meta.url), "utf8");
      execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
        input: [model, "open HandoffParity", ...checks].join("\n"), timeout: 60000,
      });
    }
  });
}
