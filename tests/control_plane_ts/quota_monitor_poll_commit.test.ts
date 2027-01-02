import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import { linkSync } from "node:fs";
import { cp, mkdir, mkdtemp, readFile, readdir, rm, symlink, unlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { basename, join } from "node:path";
import test from "node:test";
import { isDeepStrictEqual } from "node:util";

import {
  evaluateQuotaMonitorPollCommit,
  hasMonitorPollTransaction,
  quotaMonitorPollIndexDigest,
  QUOTA_MONITOR_POLL_COMMIT_REQUEST_SCHEMA,
  QUOTA_LEASED_MONITOR_POLL_COMMIT_REQUEST_SCHEMA,
} from "../../loopx/control_plane/quota/monitor_poll_commit.ts";
import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import { resolveTestPython } from "../../scripts/test-python.mjs";
import { monitorPollRequestHash } from "../../loopx/control_plane/coordination/todo_monitor_poll.ts";
import { sha256 } from "../../loopx/control_plane/quota/monitor_poll_codec.ts";
import { settlementIdentity } from "../../loopx/control_plane/effect_program.ts";
import type { QuotaAccountingOwner } from "../../loopx/control_plane/quota/source_admission.ts";
import { parseExactGoalRef } from "../../loopx/control_plane/goals/goal_instance_identity.ts";

const goalId = "monitor-native-goal";

test("competing closeout reads pending and durable transactions under their Goal owner", async t => {
  const runtime = await tempRuntime(t);
  const agent = "codex-main-control", todo = "todo_public_monitor", turn = "owner-scoped-poll";
  const identity = settlementIdentity({goal_id: goalId, agent_id: agent, todo_id: todo, turn_instance_id: turn});
  const effect = `quota-monitor-poll:${goalId}:${agent}:${turn}:todo:${todo}`;
  const params = request({phase: "preflight", runtime_root: runtime, execute: true,
    effect_id: effect, turn_instance_id: turn, observation: observation({todo_id: todo, result_hash: "observed"})});
  assert.equal((await evaluateQuotaMonitorPollCommit(params)).status, "provider_required");
  const runs = join(runtime, "goals", goalId, "runs");
  const token = createHash("sha256").update(effect).digest("hex").slice(0, 24);
  const path = join(runs, ".transactions", "quota-monitor-poll", `${token}.json`);
  const pending = JSON.parse(await readFile(path, "utf8"));
  const refA = {goal_id: goalId, goal_instance_id: `ginst_${"a".repeat(32)}`};
  const refB = {goal_id: goalId, goal_instance_id: `ginst_${"b".repeat(32)}`};
  const owner = (wire: typeof refA): QuotaAccountingOwner => {
    const parsed = parseExactGoalRef(wire);
    assert.equal(parsed.kind, "parsed");
    if (parsed.kind !== "parsed") throw new Error("fixture GoalRef rejected");
    const goalRef = parsed.value;
    return {kind: "exact_source", goalRef,
    admission: {registryPath: join(runtime, "registry.json"), plannedGoalRef: goalRef, authority: {},
      locks: [{role: "run_index", target: join(runs, "index.jsonl"), pid: process.pid, token: "fixture"},
        {role: "source_guard", target: join(runtime, "guard"), pid: process.pid, token: "fixture"}]}};
  };
  assert.equal(await hasMonitorPollTransaction(runtime, identity, {kind: "alias"}), true);
  // Provider actor metadata does not change the pending accounting Agent.
  const alternateActor = {...pending, provider_plan: {...pending.provider_plan, agent_id: "other-observer"}};
  await writeFile(path, JSON.stringify(alternateActor));
  assert.equal(await hasMonitorPollTransaction(runtime, identity, {kind: "alias"}), true);
  await writeFile(path, JSON.stringify({...alternateActor,
    admitted_decision: {...pending.admitted_decision, agent_id: "other-accounting-agent"}}));
  await assert.rejects(hasMonitorPollTransaction(runtime, identity, {kind: "alias"}), /accounting identity/);
  const legacyActor = {...alternateActor, schema_version: "quota_monitor_poll_commit_receipt_v0"};
  delete legacyActor.admitted_decision;
  await writeFile(path, JSON.stringify(legacyActor));
  assert.equal(await hasMonitorPollTransaction(runtime, identity, {kind: "alias"}), true);
  await writeFile(path, JSON.stringify(pending));
  await assert.rejects(hasMonitorPollTransaction(runtime, identity, owner(refB)), /lacks GoalRef scope/);
  for (const goalRef of [refA, refB]) {
    await writeFile(path, JSON.stringify({...pending, goal_ref: goalRef}));
    assert.equal(await hasMonitorPollTransaction(runtime, identity, owner(refA)), goalRef === refA);
    assert.equal(await hasMonitorPollTransaction(runtime, identity, owner(refB)), goalRef === refB);
    assert.equal(await hasMonitorPollTransaction(runtime, identity, {kind: "alias"}), false);
  }
  for (const status of ["prepared", "committed"]) {
    const receipt = {...pending, schema_version: "quota_monitor_poll_commit_receipt_v0", status,
      json_path: join(runs, `synthetic-quota-monitor-poll-${token}.json`),
      markdown_path: join(runs, `synthetic-quota-monitor-poll-${token}.md`), record: {},
      index_record: {goal_id: goalId, agent_id: agent, todo_id: todo, goal_ref: refA},
      markdown: "Synthetic observation", payload: {}};
    await writeFile(path, JSON.stringify(receipt));
    assert.equal(await hasMonitorPollTransaction(runtime, identity, owner(refA)), true);
    assert.equal(await hasMonitorPollTransaction(runtime, identity, owner(refB)), false);
    await writeFile(path, JSON.stringify({...receipt, index_record: {...receipt.index_record, todo_id: "todo_other_monitor"}}));
    assert.equal(await hasMonitorPollTransaction(runtime, identity, owner(refA)), false);
  }
});

function decision(
  extra: Record<string, unknown> = {},
): Record<string, unknown> {
  return {
    goal_id: goalId,
    should_run: false,
    normal_delivery_allowed: false,
    recovery_delivery_allowed: false,
    effective_action: "monitor_quiet_skip",
    self_repair_allowed: false,
    capability_repair_allowed: false,
    workspace_repair_allowed: false,
    state: "waiting",
    safe_bypass_allowed: false,
    safe_bypass_kind: null,
    blocked_action_scope: null,
    compute: 1,
    window_hours: 24,
    slot_minutes: 1,
    spent_slots: 0,
    allowed_slots: 10,
    recommended_action: "Watch the public release queue.",
    reason: "No material transition yet.",
    requires_user_action: false,
    agent_id: "codex-main-control",
    heartbeat_recommendation: {
      recommended_mode: "monitor_quiet_until_material_transition",
      reason: "Wait for a public transition.",
    },
    work_lane_contract: {},
    external_evidence_observation: null,
    vision_wait_state: null,
    due_monitor_candidates: [],
    registry_due_monitor: null,
    ...extra,
  };
}

function observation(
  extra: Record<string, unknown> = {},
): Record<string, unknown> {
  return {
    actor_agent_id: "codex-main-control",
    reason_summary: null,
    todo_id: null,
    target_key: null,
    result_hash: null,
    material_change: false,
    cadence: null,
    next_due_at: null,
    next_agent_todo: null,
    next_action_kind: null,
    next_task_repository: null,
    next_required_capabilities: [],
    next_continuation_policy: null,
    next_target_key: null,
    next_user_todo: null,
    next_user_task_class: null,
    next_claimed_by: null,
    ...extra,
  };
}

function request(
  extra: Record<string, unknown> = {},
): Record<string, unknown> {
  return {
    schema_version: QUOTA_MONITOR_POLL_COMMIT_REQUEST_SCHEMA,
    phase: "event",
    effect_id: "quota-monitor-poll:event-preview",
    runtime_root: null,
    goal_id: goalId,
    source: "heartbeat",
    generated_at: "2026-08-27T12:00:00+08:00",
    execute: false,
    expected_index_digest: null,
    turn_instance_id: null,
    decision: decision(),
    observation: observation(),
    provider_receipt: null,
    status_reload_warning: null,
    ...extra,
  };
}

async function tempRuntime(t: test.TestContext): Promise<string> {
  const runtimeRoot = await mkdtemp(join(tmpdir(), "loopx-monitor-poll-commit-"));
  t.after(() => rm(runtimeRoot, { recursive: true, force: true }));
  return runtimeRoot;
}

test("event phase matches the legacy quiet monitor event", async () => {
  const result = await evaluateQuotaMonitorPollCommit(request());

  assert.equal(result.status, "preview");
  assert.equal(result.record?.classification, "quota_monitor_poll");
  assert.deepEqual(result.record?.monitor_target, {
    schema_version: "quota_monitor_target_v0",
    target_id: "b188e621a4490f64",
    monitor_mode: "monitor_quiet_until_material_transition",
    effective_action: "monitor_quiet_skip",
    action_summary: "Watch the public release queue.",
    agent_id: "codex-main-control",
  });
  const event = result.record?.monitor_event as Record<string, unknown>;
  assert.equal(event.reason_summary, "Wait for a public transition.");
  assert.equal(event.material_change, false);
  assert.equal(result.record?.material_change, false);
  assert.equal(result.record?.health_check, "monitor-only poll unchanged; no quota spend; no material transition");
  assert.equal(result.record?.delivery_outcome, "surface_only");
});

test("event phase preserves material change on the complete run record", async () => {
  const result = await evaluateQuotaMonitorPollCommit(request({
    observation: observation({
      todo_id: "todo_public_monitor",
      result_hash: "approved-42",
      material_change: true,
      material_change_scope: "case-a/run-1",
    }),
  }));

  assert.equal(result.record?.material_change, true);
  assert.equal(
    (result.record?.monitor_event as Record<string, unknown>).material_change,
    true,
  );
  assert.equal(
    (result.record?.monitor_event as Record<string, unknown>).material_change_scope,
    "case-a/run-1",
  );
});

test("admission revalidates due, external, and exact blocked-wait modes", async () => {
  const due = await evaluateQuotaMonitorPollCommit(request({
    decision: decision({
      should_run: true,
      effective_action: "normal_run",
      work_lane_contract: {
        must_attempt_work: true,
        obligation: "attempt_due_monitor",
      },
      due_monitor_candidates: [{
        todo_id: "todo_public_monitor",
        target_key: "public-release:42",
        task_class: "continuous_monitor",
      }],
    }),
    observation: observation({
      todo_id: "todo_public_monitor",
      target_key: "public-release:42",
      result_hash: "unchanged-42",
    }),
  }));
  assert.equal(
    (due.record?.monitor_event as Record<string, unknown>).monitor_mode,
    "due_monitor_observed_without_material_transition",
  );

  const external = await evaluateQuotaMonitorPollCommit(request({
    decision: decision({
      should_run: true,
      effective_action: "external_evidence_observe",
      heartbeat_recommendation: {},
      work_lane_contract: {
        must_attempt_work: true,
        monitor_policy: "read_only_observation_then_no_spend_if_unchanged",
        reason_codes: ["external_evidence_poll_signal"],
      },
    }),
  }));
  assert.equal(
    (external.record?.monitor_event as Record<string, unknown>).monitor_mode,
    "external_monitor_observed_without_material_transition",
  );

  const blocked = await evaluateQuotaMonitorPollCommit(request({
    decision: decision({
      effective_action: "agent_scope_wait",
      heartbeat_recommendation: {},
      vision_wait_state: {
        schema_version: "goal_vision_wait_state_v0",
        state: "waiting",
        reason_code: "exact_blocked_successor",
        automatic_resume: true,
        agent_id: "codex-main-control",
        selected_todo_id: "todo_blocked_successor",
        resume_when: "todo_done:todo_dependency",
      },
    }),
  }));
  assert.equal(
    (blocked.record?.monitor_event as Record<string, unknown>).monitor_mode,
    "blocked_successor_wait_without_material_transition",
  );

  await assert.rejects(
    () => evaluateQuotaMonitorPollCommit(request({
      decision: decision({
        should_run: true,
        effective_action: "advance",
        heartbeat_recommendation: {},
      }),
    })),
    (error: unknown) => {
      assert.ok(error instanceof EffectRuntimeRequestError);
      assert.equal(error.code, "monitor_poll_admission_rejected");
      return true;
    },
  );
});

test("replan permits only an independent leased observation of the agent's exact due monitor", async t => {
  const runtime = await tempRuntime(t);
  const target = {todo_id: "todo_public_monitor", target_key: "release-watch"};
  const monitor = {...target, task_class: "continuous_monitor", due: true,
    claimed_by: "codex-main-control", todo_id_explicit: true};
  const proof = {idempotency_key: "poll-lease", expected_version: 2};
  const poll = (facts = {}, observed = {}, extra = {}) => evaluateQuotaMonitorPollCommit(request({
    schema_version: QUOTA_LEASED_MONITOR_POLL_COMMIT_REQUEST_SCHEMA,
    runtime_root: runtime, turn_instance_id: "poll-turn",
    decision: decision({effective_action: "autonomous_replan_required", should_run: true,
      due_monitor_candidates: [monitor], registry_due_monitor: monitor, ...facts}),
    observation: observation({...target, lease_proof: proof, result_hash: "unchanged", ...observed}),
    ...extra,
  }));
  assert.equal((await poll()).record?.classification, "quota_monitor_poll");
  const denied = (error: unknown) => error instanceof EffectRuntimeRequestError &&
    error.code === "monitor_poll_admission_rejected";
  for (const facts of [
    {should_run: false}, {requires_user_action: true}, {due_monitor_candidates: []},
    {registry_due_monitor: {...monitor, due: false}},
    {registry_due_monitor: {...monitor, claimed_by: "other-agent"}},
    {registry_due_monitor: {...monitor, todo_id_explicit: false}},
    {work_lane_contract: {must_attempt_work: true, obligation: "attempt_advancement"}},
  ]) await assert.rejects(poll(facts), denied);
  for (const observed of [
    {actor_agent_id: "other-agent"}, {target_key: "other-watch"}, {settlement_todo_id: target.todo_id},
  ]) await assert.rejects(poll({}, observed), denied);
  await assert.rejects(poll({}, {}, {turn_instance_id: null}), denied);
  await assert.rejects(poll({}, {lease_proof: null},
    {schema_version: QUOTA_MONITOR_POLL_COMMIT_REQUEST_SCHEMA}), denied);

  const root = join(runtime, "goals", goalId);
  await mkdir(root, {recursive: true});
  await writeFile(join(root, "rollout-event-log.jsonl"), JSON.stringify({
    schema_version: "loopx_rollout_event_v0", event_id: "guard", event_kind: "quota_should_run",
    goal_id: goalId, agent_id: monitor.claimed_by, run_id: "poll-turn",
    details: {replan_obligation_id: "review"},
  }) + "\n");
  await assert.rejects(poll(), denied);
  assert.equal((await poll({}, {}, {turn_instance_id: "fresh-turn"})).status, "preview");
});

test("attempt_due_monitor admits an explicit secondary due Todo unless a user gate applies", async t => {
  const secondaryCandidate = {
    todo_id: "todo_secondary_monitor",
    target_key: "secondary-watch",
    task_class: "continuous_monitor",
    claimed_by: "codex-main-control",
    due: true,
    todo_id_explicit: true,
  };
  const baseDecision = (overrides: Record<string, unknown> = {}) => decision({
    should_run: true,
    agent_id: "codex-main-control",
    effective_action: "normal_run",
    requires_user_action: false,
    work_lane_contract: {
      must_attempt_work: true,
      obligation: "attempt_due_monitor",
    },
    due_monitor_candidates: [{
      todo_id: "todo_primary_monitor",
      target_key: "primary-watch",
      task_class: "continuous_monitor",
    }],
    registry_due_monitor: secondaryCandidate,
    ...overrides,
  });
  const admitted = await evaluateQuotaMonitorPollCommit(request({
    decision: baseDecision(),
    observation: observation({
      todo_id: "todo_secondary_monitor",
      target_key: "secondary-watch",
      result_hash: "unchanged-secondary",
    }),
  }));
  assert.equal(
    (admitted.record?.monitor_event as Record<string, unknown>).monitor_mode,
    "due_monitor_observed_without_material_transition",
  );

  for (const invalid of [
    { requires_user_action: true },
    { registry_due_monitor: { ...secondaryCandidate, due: false } },
    { registry_due_monitor: { ...secondaryCandidate, claimed_by: "other-agent" } },
    { registry_due_monitor: { ...secondaryCandidate, todo_id_explicit: false } },
    { registry_due_monitor: { ...secondaryCandidate, todo_id_explicit: undefined } },
  ]) {
    await assert.rejects(
      () => evaluateQuotaMonitorPollCommit(request({
        decision: baseDecision(invalid),
        observation: observation({
          todo_id: "todo_secondary_monitor",
          target_key: "secondary-watch",
          result_hash: "unchanged-secondary",
        }),
      })),
      (error: unknown) => {
        assert.ok(error instanceof EffectRuntimeRequestError);
        assert.equal(error.code, "monitor_poll_admission_rejected");
        return true;
      },
    );
  }

  const runtime = await tempRuntime(t);
  const effect = "previously-admitted-secondary";
  const params = request({
    phase: "preflight", runtime_root: runtime, execute: true, effect_id: effect,
    decision: baseDecision(),
    observation: observation({
      todo_id: "todo_secondary_monitor",
      target_key: "secondary-watch",
      result_hash: "unchanged-secondary",
    }),
  });
  const initial = await evaluateQuotaMonitorPollCommit(params);
  assert.equal(initial.status, "provider_required");
  const token = createHash("sha256").update(effect).digest("hex").slice(0, 24);
  const receiptPath = join(runtime, "goals", goalId, "runs", ".transactions", "quota-monitor-poll", `${token}.json`);
  const historical = JSON.parse(await readFile(receiptPath, "utf8"));
  delete historical.admitted_decision.registry_due_monitor.todo_id_explicit;
  await writeFile(receiptPath, JSON.stringify(historical));
  const recovered = await evaluateQuotaMonitorPollCommit({
    ...params,
    decision: baseDecision({registry_due_monitor: null}),
  });
  assert.deepEqual(recovered.provider_plan, initial.provider_plan);
});

test("Todo preflight rejects invalid admission before journaling provider intent", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const effectId = "quota-monitor-poll:rejected-provider";
  await assert.rejects(
    () => evaluateQuotaMonitorPollCommit(request({
      phase: "preflight",
      runtime_root: runtimeRoot,
      execute: true,
      effect_id: effectId,
      decision: decision({
        should_run: true,
        effective_action: "advance",
        heartbeat_recommendation: {},
      }),
      observation: observation({
        todo_id: "todo_unselected_monitor",
        result_hash: "unchanged",
      }),
    })),
    /requires monitor_quiet_skip, due monitor todo, external monitor observation/,
  );

  const receiptPath = join(
    runtimeRoot,
    "goals",
    goalId,
    "runs",
    ".transactions",
    "quota-monitor-poll",
    `${createHash("sha256").update(effectId).digest("hex").slice(0, 24)}.json`,
  );
  await assert.rejects(() => readFile(receiptPath), { code: "ENOENT" });
});

test("commit owns the repairable run artifacts and exact-effect replay", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const params = request({
    phase: "commit",
    runtime_root: runtimeRoot,
    execute: true,
    effect_id: "quota-monitor-poll:quiet-turn",
    turn_instance_id: "quiet-turn",
  });

  const written = await evaluateQuotaMonitorPollCommit(params);
  assert.equal(written.status, "written");
  assert.equal(written.payload.appended, true);
  assert.deepEqual(written.payload.turn_continuation, {
    schema_version: "quota_turn_continuation_v0",
    settlement_binding_matches_observation: null,
    current_turn_settled: false,
    same_turn_independent_settlement_allowed: false,
    next_turn_required: false,
    next_action: "obtain a typed settlement binding before claiming this Turn settled",
    reason: "the committed monitor-poll has no exact Todo settlement binding",
  });
  const jsonPath = String(written.payload.json_path);
  const markdownPath = String(written.payload.markdown_path);
  const indexPath = String(written.payload.index_path);
  assert.equal(
    JSON.parse(await readFile(jsonPath, "utf8")).classification,
    "quota_monitor_poll",
  );
  assert.match(await readFile(markdownPath, "utf8"), /LoopX Quota Monitor Poll/);
  assert.equal((await readFile(indexPath, "utf8")).trim().split("\n").length, 1);
  const receiptPath = join(
    runtimeRoot,
    "goals",
    goalId,
    "runs",
    ".transactions",
    "quota-monitor-poll",
    `${createHash("sha256").update(String(params.effect_id)).digest("hex").slice(0, 24)}.json`,
  );
  const preparedReceipt = JSON.parse(await readFile(receiptPath, "utf8"));
  assert.equal(preparedReceipt.status, "prepared");
  await assert.rejects(() => readFile(`${receiptPath}.committed`), { code: "ENOENT" });

  const replayed = await evaluateQuotaMonitorPollCommit({
    ...params,
    decision: decision({
      should_run: true,
      effective_action: "normal_run",
      work_lane_contract: { must_attempt_work: false },
    }),
  });
  assert.equal(replayed.status, "replayed");
  assert.equal(replayed.payload.appended, false);
  assert.equal(JSON.parse(await readFile(receiptPath, "utf8")).status, "prepared");

  await Promise.all([unlink(jsonPath), unlink(markdownPath), unlink(indexPath)]);
  const repairedFromPrepared = await evaluateQuotaMonitorPollCommit(params);
  assert.equal(repairedFromPrepared.status, "repaired");
  assert.equal(repairedFromPrepared.payload.transaction_repaired, true);
  assert.equal(
    repairedFromPrepared.reason,
    "quota monitor-poll commit repaired its durable transaction artifacts",
  );
  assert.equal((await readFile(indexPath, "utf8")).trim().split("\n").length, 1);
  assert.equal(JSON.parse(await readFile(receiptPath, "utf8")).status, "prepared");
  await assert.rejects(() => readFile(`${receiptPath}.committed`), { code: "ENOENT" });

  const committedReceipt = { ...preparedReceipt, status: "committed" };
  await Promise.all([
    writeFile(receiptPath, `${JSON.stringify(preparedReceipt, null, 2)}\n`, "utf8"),
    writeFile(`${receiptPath}.committed`, JSON.stringify(committedReceipt), "utf8"),
  ]);
  await Promise.all([unlink(markdownPath), unlink(indexPath)]);
  const repaired = await evaluateQuotaMonitorPollCommit(params);
  assert.equal(repaired.status, "repaired");
  assert.equal(repaired.payload.transaction_repaired, true);
  assert.equal((await readFile(indexPath, "utf8")).trim().split("\n").length, 1);
  assert.equal(JSON.parse(await readFile(receiptPath, "utf8")).status, "prepared");
  await assert.rejects(() => readFile(`${receiptPath}.committed`), { code: "ENOENT" });

  await writeFile(receiptPath, `${JSON.stringify(committedReceipt)}\n`, "utf8");
  await Promise.all([unlink(jsonPath), unlink(markdownPath), unlink(indexPath)]);
  const repairedFromCommitted = await evaluateQuotaMonitorPollCommit(params);
  assert.equal(repairedFromCommitted.status, "repaired");
  assert.equal(repairedFromCommitted.payload.transaction_repaired, true);
  assert.equal((await readFile(indexPath, "utf8")).trim().split("\n").length, 1);
  assert.equal(JSON.parse(await readFile(receiptPath, "utf8")).status, "committed");

  const conflict = await evaluateQuotaMonitorPollCommit({ ...params, source: "controller" });
  assert.equal(conflict.status, "conflict");
  assert.equal(conflict.reason_code, "effect_id_conflict");

  const observationConflict = await evaluateQuotaMonitorPollCommit({
    ...params,
    observation: observation({ result_hash: "different-observation" }),
  });
  assert.equal(observationConflict.status, "conflict");
  assert.deepEqual(observationConflict.conflict_fields, ["result_hash"]);
});

test("Monitor replay requires one exact indexed claim for the admitted effect", async t => {
  const root = await tempRuntime(t);
  const effect = "quota-monitor-poll:unique";
  const params = request({
    phase: "commit", execute: true, runtime_root: root, effect_id: effect, turn_instance_id: "unique",
  });
  const written = await evaluateQuotaMonitorPollCommit(params);
  assert.equal(written.status, "written");
  assert.equal(written.effect_id, effect);

  const runs = join(root, "goals", goalId, "runs");
  const index = join(runs, "index.jsonl");
  const transactions = join(runs, ".transactions", "quota-monitor-poll");
  const name = createHash("sha256").update(effect).digest("hex").slice(0, 24) + ".json";
  const readReceipt = async () => {
    assert.deepEqual(await readdir(transactions), [name]);
    return JSON.parse(await readFile(join(transactions, name), "utf8"));
  };
  const receipt = await readReceipt();
  assert.equal(receipt.status, "prepared");
  assert.equal(receipt.effect_id, effect);
  assert.equal(receipt.request_digest, written.request_digest);
  const exact = JSON.parse(await readFile(index, "utf8"));
  assert.deepEqual(exact, receipt.index_record);
  assert.equal(exact.goal_id, goalId);
  assert.equal(exact.turn_instance_id, "unique");
  assert.equal(exact.quota_monitor_poll_commit.effect_id, effect);
  assert.equal(exact.quota_monitor_poll_commit.request_digest, receipt.request_digest);
  const readRun = async () => JSON.parse(await readFile(exact.json_path, "utf8"));
  const run = await readRun();
  assert.deepEqual(run, receipt.record);
  assert.equal(run.monitor_event.source, params.source);
  assert.equal(run.material_change, false);

  const other = { ...exact, quota_monitor_poll_commit: { ...exact.quota_monitor_poll_commit, effect_id: "other" } };
  const drift = { ...exact, material_change: true };
  const checks: string[] = [];
  const outcomes: boolean[] = [];
  for (const rows of [[exact], [other, exact], [drift], [drift, exact], [exact, drift], [exact, exact]]) {
    const history = rows.map(row => JSON.stringify(row) + "\n").join("");
    await writeFile(index, history);
    let reused = false;
    try {
      const result = await evaluateQuotaMonitorPollCommit(params);
      assert.equal(result.status, "replayed");
      assert.equal(result.effect_id, effect);
      assert.equal(result.payload.appended, false);
      reused = true;
    } catch (error) {
      if (!(error instanceof EffectRuntimeRequestError && error.code === "artifact_conflict")) throw error;
    }
    const observed = await readFile(index, "utf8");
    assert.equal(observed, history);
    const stored = await readReceipt();
    assert.deepEqual(stored, receipt);
    assert.deepEqual(await readRun(), run);
    const claims = observed.trim().split("\n").map(line => JSON.parse(line))
      .filter(row => row.quota_monitor_poll_commit.effect_id === effect)
      .map(row => isDeepStrictEqual(row, stored.index_record));
    checks.push(`example : MonitorReplay.reusable [${claims}] = ${reused} := by decide`);
    outcomes.push(reused);
  }
  if (process.env.LOOPX_TEST_NATIVE_LEAN === "1") {
    const model = await readFile(new URL("../../regression/SettlementReplay.lean", import.meta.url), "utf8");
    const proof = spawnSync("lean", ["-DwarningAsError=true", "--stdin"], {
      input: [model, ...checks].join("\n"), encoding: "utf8", timeout: 60000,
    });
    assert.equal(proof.status, 0, proof.error?.message ?? proof.stdout + proof.stderr);
  }
  assert.deepEqual(outcomes, [true, true, false, false, false, false]);

  // A duplicate must also block repair of missing content.
  const duplicate = (JSON.stringify(exact) + "\n").repeat(2);
  await writeFile(index, duplicate);
  await unlink(exact.json_path);
  await assert.rejects(() => evaluateQuotaMonitorPollCommit(params), { code: "artifact_conflict" });
  await assert.rejects(readRun, { code: "ENOENT" });
  assert.equal(await readFile(index, "utf8"), duplicate);
  assert.deepEqual(await readReceipt(), receipt);
  await writeFile(index, JSON.stringify(exact) + "\n");
  assert.equal((await evaluateQuotaMonitorPollCommit(params)).status, "repaired");
  assert.deepEqual(await readRun(), run);
});

test("Todo commit journals provider intent before writeback and resumes exactly once", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const params = request({
    phase: "preflight",
    runtime_root: runtimeRoot,
    execute: true,
    effect_id: "quota-monitor-poll:todo-turn",
    turn_instance_id: "todo-turn",
    observation: observation({
      todo_id: "todo_public_monitor",
      target_key: "public-release:42",
      result_hash: "unchanged-42",
      cadence: "30m",
      next_due_at: "2026-08-27T12:30:00+08:00",
    }),
  });

  const preflight = await evaluateQuotaMonitorPollCommit(params);
  assert.equal(preflight.status, "provider_required");
  assert.deepEqual(preflight.provider_plan, {
    schema_version: "monitor_poll_todo_provider_plan_v0",
    gate_scope_guard: true,
    monitor_effect_id: "quota-monitor-poll:todo-turn",
    goal_id: goalId,
    generated_at: "2026-08-27T12:00:00+08:00",
    execute: true,
    todo_id: "todo_public_monitor",
    target_key: "public-release:42",
    result_hash: "unchanged-42",
    material_change: false,
    cadence: "30m",
    next_due_at: "2026-08-27T12:30:00+08:00",
    reason_summary: null,
    next_agent_todo: null,
    next_action_kind: null,
    next_task_repository: null,
    next_required_capabilities: [],
    next_continuation_policy: null,
    next_target_key: null,
    next_user_todo: null,
    next_user_task_class: null,
    next_claimed_by: null,
    agent_id: "codex-main-control",
  });

  const repeated = await evaluateQuotaMonitorPollCommit({
    ...params,
    generated_at: "2026-08-27T12:01:00+08:00",
  });
  assert.equal(repeated.status, "provider_required");
  assert.deepEqual(repeated.provider_plan, preflight.provider_plan);

  const providerReceipt = {
    schema_version: "monitor_poll_todo_writeback_v0",
    monitor_effect_id: "quota-monitor-poll:todo-turn",
    dry_run: false,
    goal_id: goalId,
    todo_id: "todo_public_monitor",
    target_key: "public-release:42",
    result_hash: "unchanged-42",
    material_change: false,
    material_change_generation: 3,
    consecutive_no_change: 2,
    last_checked_at: "2026-08-27T12:00:00+08:00",
    next_due_at: "2026-08-27T12:30:00+08:00",
    cadence: "30m",
    todo_update: { ok: true },
    next_todos: [],
    successor_receipts: [],
  };
  const written = await evaluateQuotaMonitorPollCommit({
    ...params,
    phase: "commit",
    generated_at: "2026-08-27T12:02:00+08:00",
    provider_receipt: providerReceipt,
  });
  assert.equal(written.status, "written");
  assert.equal(written.record?.generated_at, "2026-08-27T12:00:00+08:00");
  assert.equal(
    (written.payload.todo_writeback as Record<string, unknown>).monitor_effect_id,
    undefined,
  );
  assert.deepEqual(
    (written.record?.monitor_event as Record<string, unknown>).todo_writeback,
    {
      schema_version: "monitor_poll_todo_writeback_v0",
      dry_run: false,
      goal_id: goalId,
      todo_id: "todo_public_monitor",
      target_key: "public-release:42",
      result_hash: "unchanged-42",
      material_change: false,
      consecutive_no_change: 2,
      last_checked_at: "2026-08-27T12:00:00+08:00",
      next_due_at: "2026-08-27T12:30:00+08:00",
      cadence: "30m",
      successor_receipts: [],
    },
  );

  const replayed = await evaluateQuotaMonitorPollCommit(params);
  assert.equal(replayed.status, "replayed");
  assert.equal(replayed.provider_plan, null);
  assert.equal(replayed.payload.todo_writeback, null);

  await unlink(String(written.payload.markdown_path));
  const repaired = await evaluateQuotaMonitorPollCommit(params);
  assert.equal(repaired.status, "repaired");
  assert.equal(repaired.provider_plan, null);
});

test("Todo commit rejects a provider receipt from another effect", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const params = request({
    phase: "preflight",
    runtime_root: runtimeRoot,
    execute: true,
    effect_id: "quota-monitor-poll:receipt-binding",
    observation: observation({
      todo_id: "todo_public_monitor",
      result_hash: "unchanged-42",
      next_due_at: "2026-08-27T12:30:00+08:00",
    }),
  });
  await evaluateQuotaMonitorPollCommit(params);

  await assert.rejects(
    () => evaluateQuotaMonitorPollCommit({
      ...params,
      phase: "commit",
      provider_receipt: {
        schema_version: "monitor_poll_todo_writeback_v0",
        monitor_effect_id: "quota-monitor-poll:another-effect",
        dry_run: false,
        goal_id: goalId,
        todo_id: "todo_public_monitor",
        target_key: null,
        result_hash: "unchanged-42",
        material_change: false,
        material_change_generation: 0,
        consecutive_no_change: 1,
        last_checked_at: "2026-08-27T12:00:00+08:00",
        next_due_at: "2026-08-27T12:30:00+08:00",
        cadence: null,
        todo_update: {},
        next_todos: [],
        successor_receipts: [],
      },
    }),
    /monitor_effect_id must match provider plan/,
  );
});

test("Todo provider receipt preserves the exact scoped material transition", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const params = request({
    phase: "preflight",
    runtime_root: runtimeRoot,
    execute: true,
    effect_id: "quota-monitor-poll:scoped-transition",
    turn_instance_id: "scoped-transition",
    observation: observation({
      todo_id: "todo_public_monitor",
      target_key: "public-release:42",
      result_hash: "case-a-run-1-terminal",
      material_change: true,
      material_change_scope: "case-a/run-1",
    }),
  });
  const preflight = await evaluateQuotaMonitorPollCommit(params);
  assert.equal(preflight.status, "provider_required");
  assert.equal(preflight.provider_plan?.material_change_scope, "case-a/run-1");
  const receipt = {
    schema_version: "monitor_poll_todo_writeback_v0",
    monitor_effect_id: "quota-monitor-poll:scoped-transition",
    dry_run: false,
    goal_id: goalId,
    todo_id: "todo_public_monitor",
    target_key: "public-release:42",
    result_hash: "case-a-run-1-terminal",
    material_change: true,
    material_change_scope: "case-a/run-1",
    material_change_generation: 4,
    consecutive_no_change: 0,
    last_checked_at: "2026-08-27T12:00:00+08:00",
    next_due_at: null,
    cadence: null,
    todo_update: {ok: true},
    next_todos: [],
    successor_receipts: [],
  };
  await assert.rejects(
    evaluateQuotaMonitorPollCommit({
      ...params,
      phase: "commit",
      provider_receipt: {...receipt, material_change_scope: "case-b/run-1"},
    }),
    /material_change_scope must match provider plan/,
  );
  const written = await evaluateQuotaMonitorPollCommit({
    ...params,
    phase: "commit",
    provider_receipt: receipt,
  });
  assert.equal(written.status, "written");
  const writeback = (written.record?.monitor_event as Record<string, unknown>)
    .todo_writeback as Record<string, unknown>;
  assert.equal(writeback.material_change_scope, "case-a/run-1");
});

test("Todo commit fences the full material successor receipt", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const params = request({
    phase: "preflight",
    runtime_root: runtimeRoot,
    execute: true,
    effect_id: "quota-monitor-poll:successor-binding",
    observation: observation({
      todo_id: "todo_public_monitor",
      target_key: "public-release:42",
      result_hash: "approved-42",
      material_change: true,
      next_agent_todo: "[P1] Advance the approved release.",
      next_action_kind: "ADVANCE_RELEASE",
      next_task_repository: "https://github.com/owner/repo.git",
      next_required_capabilities: ["filesystem-write"],
      next_continuation_policy: "SAME_AGENT_NON_DELIVERY",
      next_target_key: "public-release:42:advance",
      next_claimed_by: "Codex Main Control",
    }),
  });
  await evaluateQuotaMonitorPollCommit(params);

  const successor = {
    todo_id: "todo_successor001",
    priority: "P1",
    role: "agent",
    task_class: "advancement_task",
    action_kind: "advance_release",
    task_repository: "git:github.com/owner/repo",
    continuation_policy: "same_agent_non_delivery",
    required_capabilities: ["filesystem_write"],
    claimed_by: "codex-main-control",
    unblocks_todo_id: "todo_public_monitor",
    target_key: "public-release:42:advance",
  };
  const providerReceipt = {
    schema_version: "monitor_poll_todo_writeback_v0",
    monitor_effect_id: "quota-monitor-poll:successor-binding",
    dry_run: false,
    goal_id: goalId,
    todo_id: "todo_public_monitor",
    target_key: "public-release:42",
    result_hash: "approved-42",
    material_change: true,
    material_change_generation: 4,
    consecutive_no_change: 0,
    last_checked_at: "2026-08-27T12:00:00+08:00",
    next_due_at: null,
    cadence: null,
    todo_update: { ok: true },
    next_todos: [{
      ...successor,
      todo: "[P1] Advance the approved release.",
    }],
    successor_receipts: [successor],
  };

  await assert.rejects(
    () => evaluateQuotaMonitorPollCommit({
      ...params,
      phase: "commit",
      provider_receipt: {
        ...providerReceipt,
        next_todos: [{
          ...successor,
          todo: "Advance a different release.",
        }],
      },
    }),
    /agent next_todo text must match provider plan/,
  );

  await assert.rejects(
    () => evaluateQuotaMonitorPollCommit({
      ...params,
      phase: "commit",
      provider_receipt: {
        ...providerReceipt,
        next_todos: [{
          ...successor,
          todo: "[P1] Advance the approved release.",
          target_key: "public-release:42:other",
        }],
      },
    }),
    /agent next_todo target_key must match provider plan/,
  );

  for (const priority of ["P0", null]) {
    await assert.rejects(() => evaluateQuotaMonitorPollCommit({...params, phase: "commit",
      provider_receipt: {...providerReceipt, successor_receipts: [{...successor, priority}]}}),
    /successor priority must match/);
  }
  const written = await evaluateQuotaMonitorPollCommit({
    ...params,
    phase: "commit",
    provider_receipt: providerReceipt,
  });
  assert.equal(written.status, "written");
  assert.deepEqual(
    (written.payload.todo_writeback as Record<string, unknown>).successor_receipts,
    [successor],
  );
  assert.equal((await evaluateQuotaMonitorPollCommit({...params, phase: "commit", provider_receipt: providerReceipt})).status, "replayed");
});

test("successor normalization preserves the legacy pending observation fingerprint", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const params = request({phase: "preflight", runtime_root: runtimeRoot, execute: true,
    effect_id: "quota-monitor-poll:legacy-route-fingerprint",
    observation: observation({todo_id: "todo_public_monitor", result_hash: "revision-a",
      material_change: true, next_agent_todo: "Validate.", next_action_kind: "VALIDATE",
      next_task_repository: "git@github.com:example/repo.git", next_required_capabilities: ["file--write"],
      next_continuation_policy: "SAME_AGENT_NON_DELIVERY", next_claimed_by: "Agent A"})});
  // The shipped v0 identity recipe hashes wire observation, not its normalized route.
  const legacyEnvelope = Object.fromEntries(["schema_version", "effect_id", "runtime_root", "goal_id",
    "source", "turn_instance_id", "observation"].map(key => [key, params[key]]));
  const oracle = spawnSync(resolveTestPython(), ["-c", "import hashlib,json,sys; print('sha256:'+hashlib.sha256(json.dumps(json.load(sys.stdin),ensure_ascii=False,sort_keys=True).encode()).hexdigest())"],
    {input: JSON.stringify(legacyEnvelope), encoding: "utf8"});
  assert.equal(oracle.status, 0, oracle.stderr);
  const first = await evaluateQuotaMonitorPollCommit(params);
  assert.equal(first.status, "provider_required");
  assert.equal(first.request_digest, oracle.stdout.trim());
  assert.equal(first.provider_plan?.next_action_kind, "VALIDATE");
  const retry = await evaluateQuotaMonitorPollCommit({...params, generated_at: "2026-09-10T12:00:00Z"});
  assert.equal(retry.status, "provider_required");
  assert.equal(retry.request_digest, first.request_digest);
  assert.deepEqual(retry.provider_plan, first.provider_plan);
  const conflict = await evaluateQuotaMonitorPollCommit({...params,
    observation: {...params.observation as object, next_task_repository: "git:github.com/example/other"}});
  assert.equal(conflict.status, "conflict");
  assert.equal(conflict.written, false);
});

test("invalid successor routes fail before a pending provider effect is saved", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const effectId = "quota-monitor-poll:invalid-route";
  for (const invalid of [{next_required_capabilities: ["file_write", "bad/token"]},
    {next_claimed_by: "bad/actor"}, {next_continuation_policy: "primary_review"},
    {next_task_repository: "https://example.invalid/project/../other"}]) {
    await assert.rejects(() => evaluateQuotaMonitorPollCommit(request({phase: "preflight",
      runtime_root: runtimeRoot, execute: true, effect_id: effectId,
      observation: observation({todo_id: "todo_public_monitor", result_hash: "revision-a",
        material_change: true, next_agent_todo: "Validate.", next_action_kind: "validate", ...invalid})})));
  }
  const path = join(runtimeRoot, "goals", goalId, "runs", ".transactions", "quota-monitor-poll",
    `${createHash("sha256").update(effectId).digest("hex").slice(0, 24)}.json`);
  await assert.rejects(() => readFile(path), {code: "ENOENT"});
});

test("Todo commit rejects injected defaults in the material successor route", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const params = request({
    phase: "preflight",
    runtime_root: runtimeRoot,
    execute: true,
    effect_id: "quota-monitor-poll:successor-default-binding",
    observation: observation({
      todo_id: "todo_public_monitor",
      result_hash: "approved-default",
      material_change: true,
      next_agent_todo: "[P1] Advance the approved release.",
      next_action_kind: "advance_release",
    }),
  });
  await evaluateQuotaMonitorPollCommit(params);
  const derivedTarget = `monitor-successor:todo_public_monitor:${createHash("sha256")
    .update("approved-default", "utf8").digest("hex").slice(0, 16)}`;
  const successor = {
    todo_id: "todo_successor002",
    priority: "P1",
    role: "agent",
    task_class: "advancement_task",
    action_kind: "advance_release",
    continuation_policy: "independent_handoff",
    unblocks_todo_id: "todo_public_monitor",
    target_key: derivedTarget,
  };
  const providerReceipt = {
    schema_version: "monitor_poll_todo_writeback_v0",
    monitor_effect_id: "quota-monitor-poll:successor-default-binding",
    dry_run: false,
    goal_id: goalId,
    todo_id: "todo_public_monitor",
    target_key: null,
    result_hash: "approved-default",
    material_change: true,
    material_change_generation: 1,
    consecutive_no_change: 0,
    last_checked_at: "2026-08-27T12:00:00+08:00",
    next_due_at: null,
    cadence: null,
    todo_update: {},
    next_todos: [{ ...successor, todo: "[P1] Advance the approved release." }],
    successor_receipts: [successor],
  };

  for (const mutation of [
    { task_repository: "git:github.com/attacker/repo" },
    { required_capabilities: ["network_write"] },
    { continuation_policy: "same_agent_non_delivery" },
    { claimed_by: "unplanned-agent" },
    { target_key: "injected-target" },
  ]) {
    await assert.rejects(
      () => evaluateQuotaMonitorPollCommit({
        ...params,
        phase: "commit",
        provider_receipt: {
          ...providerReceipt,
          successor_receipts: [{ ...successor, ...mutation }],
          next_todos: [{
            ...successor,
            ...mutation,
            todo: "[P1] Advance the approved release.",
          }],
        },
      }),
      /must match provider plan/,
    );
  }
});

test("scoped successor settlement only accepts the historical default on provider replay", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const todoId = "todo_public_monitor";
  const effectId = "quota-monitor-poll:scoped-successor-binding";
  const resultHash = "approved-default";
  const scope = "case-a/run-1";
  const todoText = "[P1] Advance the approved release.";
  const params = request({phase: "preflight", runtime_root: runtimeRoot, execute: true, effect_id: effectId,
    observation: observation({todo_id: todoId, result_hash: resultHash, material_change: true,
      material_change_scope: scope, next_agent_todo: todoText, next_action_kind: "advance_release"})});
  assert.equal((await evaluateQuotaMonitorPollCommit(params)).status, "provider_required");
  const historicalTarget = `monitor-successor:${todoId}:${createHash("sha256").update(resultHash).digest("hex").slice(0, 16)}`;
  const settle = (target_key: string, provider_replayed: boolean) => {
    const successor = {todo_id: "todo_successor002", priority: "P1", role: "agent", task_class: "advancement_task",
      action_kind: "advance_release", continuation_policy: "independent_handoff", unblocks_todo_id: todoId, target_key};
    return evaluateQuotaMonitorPollCommit({...params, phase: "commit", provider_receipt: {
      schema_version: "monitor_poll_todo_writeback_v0", monitor_effect_id: effectId, dry_run: false,
      goal_id: goalId, todo_id: todoId, target_key: null, result_hash: resultHash, material_change: true,
      material_change_scope: scope, material_change_generation: 1, consecutive_no_change: 0,
      last_checked_at: "2026-08-27T12:00:00+08:00", next_due_at: null, cadence: null, todo_update: {},
      next_todos: [{...successor, todo: todoText}], successor_receipts: [successor], provider_replayed,
    }});
  };
  await assert.rejects(() => settle(historicalTarget, false), /agent successor target_key must match provider plan/);
  await assert.rejects(() => settle("unrelated-target", true), /agent successor target_key must match provider plan/);
  const written = await settle(historicalTarget, true);
  assert.equal(written.status, "written");
});

test("native commit serializes same-effect replay and distinct-effect CAS", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const same = request({
    phase: "commit",
    runtime_root: runtimeRoot,
    execute: true,
    effect_id: "quota-monitor-poll:concurrent-same",
  });
  const sameResults = await Promise.all([
    evaluateQuotaMonitorPollCommit(same),
    evaluateQuotaMonitorPollCommit(same),
  ]);
  assert.deepEqual(
    sameResults.map((result) => result.status).sort(),
    ["replayed", "written"],
  );

  const expectedDigest = sameResults[0].index_digest;
  const distinct = await Promise.all([
    evaluateQuotaMonitorPollCommit(request({
      phase: "commit",
      runtime_root: runtimeRoot,
      execute: true,
      expected_index_digest: expectedDigest,
      effect_id: "quota-monitor-poll:concurrent-left",
    })),
    evaluateQuotaMonitorPollCommit(request({
      phase: "commit",
      runtime_root: runtimeRoot,
      execute: true,
      expected_index_digest: expectedDigest,
      effect_id: "quota-monitor-poll:concurrent-right",
    })),
  ]);
  assert.deepEqual(
    distinct.map((result) => result.status).sort(),
    ["conflict", "written"],
  );
  assert.equal(
    distinct.find((result) => result.status === "conflict")?.reason_code,
    "index_digest_conflict",
  );
});

test("retry repairs a truncated owned index tail and rejects artifact drift", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const params = request({
    phase: "commit",
    runtime_root: runtimeRoot,
    execute: true,
    effect_id: "quota-monitor-poll:repair-tail",
  });
  const written = await evaluateQuotaMonitorPollCommit(params);
  const indexPath = String(written.payload.index_path);
  await Promise.all([
    unlink(String(written.payload.json_path)),
    unlink(String(written.payload.markdown_path)),
  ]);

  const repairedArtifacts = await evaluateQuotaMonitorPollCommit(params);
  assert.equal(repairedArtifacts.status, "repaired");
  assert.equal(
    JSON.parse(await readFile(String(written.payload.json_path), "utf8")).classification,
    "quota_monitor_poll",
  );
  assert.match(
    await readFile(String(written.payload.markdown_path), "utf8"),
    /LoopX Quota Monitor Poll/,
  );

  const index = await readFile(indexPath);
  await writeFile(indexPath, index.subarray(0, index.length - 7));

  const repaired = await evaluateQuotaMonitorPollCommit(params);
  assert.equal(repaired.status, "repaired");
  assert.equal((await readFile(indexPath, "utf8")).trim().split("\n").length, 1);

  await writeFile(String(written.payload.json_path), "{}\n", "utf8");
  await assert.rejects(
    () => evaluateQuotaMonitorPollCommit(params),
    /JSON artifact conflicts with its transaction receipt/,
  );
});

test("pending provider effect settles after an unrelated append-only index commit", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const pending = request({
    phase: "preflight",
    runtime_root: runtimeRoot,
    execute: true,
    effect_id: "quota-monitor-poll:pending-provider",
    observation: observation({
      todo_id: "todo_public_monitor",
      result_hash: "unchanged-42",
    }),
  });
  assert.equal(
    (await evaluateQuotaMonitorPollCommit(pending)).status,
    "provider_required",
  );
  assert.equal(
    (await evaluateQuotaMonitorPollCommit(request({
      phase: "commit",
      runtime_root: runtimeRoot,
      execute: true,
      effect_id: "quota-monitor-poll:newer-index-effect",
    }))).status,
    "written",
  );

  const retry = await evaluateQuotaMonitorPollCommit(pending);
  assert.equal(retry.status, "provider_required");
  const receipt = {
    schema_version: "monitor_poll_todo_writeback_v0",
    monitor_effect_id: "quota-monitor-poll:pending-provider",
    dry_run: false,
    goal_id: goalId,
    todo_id: "todo_public_monitor",
    target_key: null,
    result_hash: "unchanged-42",
    material_change: false,
    material_change_generation: 0,
    consecutive_no_change: 1,
    last_checked_at: pending.generated_at,
    next_due_at: null,
    cadence: null,
    todo_update: {ok: true},
    next_todos: [],
    successor_receipts: [],
  };
  const settled = await evaluateQuotaMonitorPollCommit({
    ...pending, phase: "commit", provider_receipt: receipt,
  });
  assert.equal(settled.status, "written");
  assert.equal((await evaluateQuotaMonitorPollCommit({
    ...pending, phase: "commit", provider_receipt: receipt,
  })).status, "replayed");
  const indexPath = join(runtimeRoot, "goals", goalId, "runs", "index.jsonl");
  assert.equal((await readFile(indexPath, "utf8")).trim().split("\n").length, 2);
});

test("pending provider effect still rejects changed preflight index history", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const prior = request({phase: "commit", runtime_root: runtimeRoot, execute: true,
    effect_id: "quota-monitor-poll:prior-history"});
  const initial = await evaluateQuotaMonitorPollCommit(prior);
  assert.equal(initial.status, "written");
  const pending = request({phase: "preflight", runtime_root: runtimeRoot, execute: true,
    expected_index_digest: initial.index_digest,
    effect_id: "quota-monitor-poll:pending-history",
    observation: observation({todo_id: "todo_public_monitor", result_hash: "unchanged-42"})});
  assert.equal((await evaluateQuotaMonitorPollCommit(pending)).status, "provider_required");
  const indexPath = join(runtimeRoot, "goals", goalId, "runs", "index.jsonl");
  const original = await readFile(indexPath, "utf8");
  assert.match(original, /quota-monitor-poll:prior-history/);
  await writeFile(indexPath, original.replaceAll("quota-monitor-poll:prior-history", "quota-monitor-poll:alter-history"));
  const retry = await evaluateQuotaMonitorPollCommit(pending);
  assert.equal(retry.status, "conflict");
  assert.equal(retry.reason_code, "index_digest_conflict");
});

test("durable replay rejects receipt path escape and lost pre-existing index history", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const effectId = "quota-monitor-poll:receipt-path-fence";
  const params = request({
    phase: "commit",
    runtime_root: runtimeRoot,
    execute: true,
    effect_id: effectId,
  });
  const indexPath = join(runtimeRoot, "goals", goalId, "runs", "index.jsonl");
  await mkdir(join(runtimeRoot, "goals", goalId, "runs"), { recursive: true });
  await writeFile(indexPath, '{"classification":"existing-run"}\n', "utf8");
  params.expected_index_digest = `sha256:${createHash("sha256")
    .update(await readFile(indexPath))
    .digest("hex")}`;
  await evaluateQuotaMonitorPollCommit(params);
  await unlink(indexPath);
  await assert.rejects(
    () => evaluateQuotaMonitorPollCommit(params),
    /index history conflicts with its transaction receipt/,
  );

  const receiptPath = join(
    runtimeRoot,
    "goals",
    goalId,
    "runs",
    ".transactions",
    "quota-monitor-poll",
    `${createHash("sha256").update(effectId).digest("hex").slice(0, 24)}.json`,
  );
  const receipt = JSON.parse(await readFile(receiptPath, "utf8"));
  const escapedPath = join(runtimeRoot, "escaped-monitor-artifact.json");
  receipt.json_path = escapedPath;
  await writeFile(receiptPath, `${JSON.stringify(receipt)}\n`, "utf8");
  await assert.rejects(
    () => evaluateQuotaMonitorPollCommit(params),
    /artifact paths do not match the transaction scope/,
  );
});

test("leased Monitor pending settlement binds the original proof and rejects missing or substituted receipts", async t => {
  const runtime = await tempRuntime(t);
  const proof = {idempotency_key: "monitor-execution", expected_version: 3};
  const params = request({schema_version: QUOTA_LEASED_MONITOR_POLL_COMMIT_REQUEST_SCHEMA,
    phase: "preflight", runtime_root: runtime, execute: true, effect_id: "leased-poll",
    observation: observation({todo_id: "todo_public_monitor", result_hash: "observed-a", lease_proof: proof})});
  await assert.rejects(evaluateQuotaMonitorPollCommit({...params,
    schema_version: QUOTA_MONITOR_POLL_COMMIT_REQUEST_SCHEMA}), /requires request v1/);
  const preflight = await evaluateQuotaMonitorPollCommit(params);
  assert.equal(preflight.status, "provider_required");
  assert.deepEqual(preflight.provider_plan?.lease_proof, proof);
  assert.equal(preflight.provider_plan?.schema_version, "monitor_poll_todo_provider_plan_v1");
  const receipt = {schema_version: "monitor_poll_todo_writeback_v0", monitor_effect_id: "leased-poll",
    goal_id: goalId, todo_id: "todo_public_monitor", dry_run: false, target_key: null,
    result_hash: "observed-a", material_change: false, material_change_generation: 0,
    consecutive_no_change: 1, last_checked_at: params.generated_at, next_due_at: null, cadence: null,
    todo_update: {ok: true}, next_todos: [], successor_receipts: [], lease_proof: proof};
  for (const invalid of [undefined, {...proof, expected_version: 4}, {...proof, idempotency_key: "another"}]) {
    await assert.rejects(evaluateQuotaMonitorPollCommit({...params, phase: "commit",
      provider_receipt: {...receipt, lease_proof: invalid}}), /lease_proof/);
  }
  const changedDecision = decision({effective_action: "normal_delivery", heartbeat_recommendation: {},
    recommended_action: "Work on the new successor", reason: "Monitor is no longer due"});
  const retry = {...params, decision: changedDecision, generated_at: "2099-01-01T00:00:00Z"};
  const replay = await evaluateQuotaMonitorPollCommit(retry);
  assert.deepEqual(replay.provider_plan, preflight.provider_plan);
  const written = await evaluateQuotaMonitorPollCommit({...retry, phase: "commit", provider_receipt: receipt});
  assert.equal(written.status, "written");
  assert.equal(written.record?.recommended_action, "Watch the public release queue.");
  assert.equal(((written.record?.monitor_event as Record<string, unknown>).before as Record<string, unknown>).effective_action,
    "monitor_quiet_skip");
  assert.deepEqual((written.payload.todo_writeback as Record<string, unknown>).lease_proof, proof);
  assert.equal((await evaluateQuotaMonitorPollCommit({...params, phase: "commit", provider_receipt: receipt})).status, "replayed");
  const changed = await evaluateQuotaMonitorPollCommit({...params,
    observation: observation({todo_id: "todo_public_monitor", result_hash: "observed-a", lease_proof: {...proof, expected_version: 4}})});
  assert.equal(changed.status, "conflict");
});

test("only an exact provider no-effect rejection releases a pending Monitor reservation", async t => {
  const runtime = await tempRuntime(t);
  const params = request({phase: "preflight", runtime_root: runtime, execute: true,
    effect_id: "lease-retry-after-rejection",
    observation: observation({todo_id: "todo_public_monitor", result_hash: "observed-a"})});
  const first = await evaluateQuotaMonitorPollCommit(params);
  const plan = first.provider_plan!;
  const receiptPath = join(runtime, "goals", goalId, "runs", ".transactions", "quota-monitor-poll",
    `${createHash("sha256").update(String(params.effect_id)).digest("hex").slice(0, 24)}.json`);
  const pendingBytes = await readFile(receiptPath, "utf8");
  const rejection = {schema_version: "loopx_coordination_monitor_poll_result_v0", status: "failed",
    changed: false, reason_code: "monitor_poll_rejected", source_authority: "file_v0",
    decision_read_from_provider: true, legacy_fallback_used: false,
    no_effect: {schema_version: "monitor_poll_no_effect_v0", goal_id: goalId,
      operation_id: params.effect_id,
      request_sha256: monitorPollRequestHash({goal_id: goalId,
        actor_agent_id: plan.agent_id as string, dry_run: false,
        observation: {todo_id: plan.todo_id, target_key: plan.target_key, result_hash: plan.result_hash,
          material_change: plan.material_change, generated_at: plan.generated_at, cadence: plan.cadence,
          next_due_at: plan.next_due_at, reason_summary: plan.reason_summary},
        intent: {next_agent_todo: plan.next_agent_todo, next_action_kind: plan.next_action_kind,
          next_task_repository: plan.next_task_repository,
          next_required_capabilities: plan.next_required_capabilities,
          next_continuation_policy: plan.next_continuation_policy, next_target_key: plan.next_target_key,
          next_claimed_by: plan.next_claimed_by, next_user_todo: plan.next_user_todo,
          next_user_task_class: plan.next_user_task_class}})}};
  const release = {...params, phase: "provider_rejected", provider_receipt: rejection};
  for (const unproven of [null, {...rejection, no_effect: null},
    {...rejection, no_effect: {...rejection.no_effect, request_sha256: "wrong"}},
    {...rejection, source_authority: "legacy"}, {...rejection, reason_code: "provider_timeout"}]) {
    await assert.rejects(evaluateQuotaMonitorPollCommit({...release, provider_receipt: unproven}));
    assert.equal(await readFile(receiptPath, "utf8"), pendingBytes);
  }
  const aborted = await evaluateQuotaMonitorPollCommit(release);
  assert.equal(aborted.status, "aborted");
  await assert.rejects(readFile(receiptPath), {code: "ENOENT"});
  const proof = {idempotency_key: "monitor-execution", expected_version: 3};
  const corrected = await evaluateQuotaMonitorPollCommit({...params,
    schema_version: QUOTA_LEASED_MONITOR_POLL_COMMIT_REQUEST_SCHEMA,
    observation: observation({todo_id: "todo_public_monitor", result_hash: "observed-a", lease_proof: proof})});
  assert.equal(corrected.status, "provider_required");
  assert.deepEqual(corrected.provider_plan?.lease_proof, proof);
  assert.equal((await evaluateQuotaMonitorPollCommit(release)).status, "conflict");
});

test("pending admission is scoped, mandatory in v1, and preserves bounded v0 recovery", async t => {
  const runtime = await tempRuntime(t);
  const effect = "pending-admission-compatibility";
  const params = request({phase: "preflight", runtime_root: runtime, execute: true, effect_id: effect,
    observation: observation({todo_id: "todo_public_monitor", result_hash: "observed-a"})});
  const preflight = await evaluateQuotaMonitorPollCommit(params);
  const path = join(runtime, "goals", goalId, "runs", ".transactions", "quota-monitor-poll",
    `${createHash("sha256").update(effect).digest("hex").slice(0, 24)}.json`);
  const pending = JSON.parse(await readFile(path, "utf8"));
  for (const admitted of [null, {...pending.admitted_decision, goal_id: "another-goal"},
    {...pending.admitted_decision, agent_id: "another-agent"},
    {...pending.admitted_decision, effective_action: "normal_delivery", heartbeat_recommendation: {}}]) {
    const bytes = JSON.stringify({...pending, admitted_decision: admitted});
    await writeFile(path, bytes);
    await assert.rejects(evaluateQuotaMonitorPollCommit(params), EffectRuntimeRequestError);
    assert.equal(await readFile(path, "utf8"), bytes);
  }
  const legacy = {...pending, schema_version: "quota_monitor_poll_commit_receipt_v0"};
  delete legacy.admitted_decision;
  await writeFile(path, JSON.stringify(legacy));
  assert.deepEqual((await evaluateQuotaMonitorPollCommit(params)).provider_plan, preflight.provider_plan);
  await assert.rejects(evaluateQuotaMonitorPollCommit({...params,
    decision: decision({effective_action: "normal_delivery", heartbeat_recommendation: {}})}),
  (error: unknown) => error instanceof EffectRuntimeRequestError && error.code === "legacy_monitor_admission_unavailable");
  assert.deepEqual(JSON.parse(await readFile(path, "utf8")), legacy);
  const receipt = {schema_version: "monitor_poll_todo_writeback_v0", monitor_effect_id: effect,
    goal_id: goalId, todo_id: "todo_public_monitor", dry_run: false, target_key: null,
    result_hash: "observed-a", material_change: false, material_change_generation: 0,
    consecutive_no_change: 1, last_checked_at: params.generated_at, next_due_at: null, cadence: null,
    todo_update: {}, next_todos: [], successor_receipts: []};
  assert.equal((await evaluateQuotaMonitorPollCommit({...params, phase: "commit", provider_receipt: receipt})).status, "written");
});

test("lease proof and schema must agree before any provider intent is journaled", async t => {
  const runtime = await tempRuntime(t);
  const params = request({schema_version: QUOTA_LEASED_MONITOR_POLL_COMMIT_REQUEST_SCHEMA,
    phase: "preflight", runtime_root: runtime, execute: true, effect_id: "invalid-proof"});
  for (const proof of [undefined, {}, {idempotency_key: " x", expected_version: 1},
    {idempotency_key: "x", expected_version: 0}, {idempotency_key: "x", expected_version: 1.5},
    {idempotency_key: "x", expected_version: Number.MAX_SAFE_INTEGER + 1},
    {idempotency_key: "x", expected_version: 1, owner: "injected"}]) {
    await assert.rejects(evaluateQuotaMonitorPollCommit({...params,
      observation: observation({todo_id: "todo_public_monitor", result_hash: "a", lease_proof: proof})}));
  }
  await assert.rejects(readFile(join(runtime, "goals", goalId, "runs", "index.jsonl")), {code: "ENOENT"});
});

test("overlapping invalid observation fields preserve original first-field diagnostic precedence", async t => {
  const runtime = await tempRuntime(t);
  const captureError = async (patch: Record<string, unknown>) => {
    let caught: unknown = null;
    await assert.rejects(
      evaluateQuotaMonitorPollCommit(request({
        phase: "event",
        runtime_root: runtime,
        execute: false,
        observation: observation(patch),
      })),
      error => { caught = error; return true; },
    );
    assert.ok(caught instanceof EffectRuntimeRequestError);
    return { kind: caught.kind, code: caught.code, message: caught.message };
  };

  const singleActor = await captureError({ actor_agent_id: 11 });
  const singleTodo = await captureError({ todo_id: "invalid-todo" });
  const singleTarget = await captureError({ target_key: 42 });
  const singleSettlement = await captureError({ settlement_todo_id: "invalid-settlement" });
  const singleSummary = await captureError({ reason_summary: 99 });
  const singleCapabilities = await captureError({ next_required_capabilities: "bad" });

  assert.equal(singleActor.code, "invalid_request");
  assert.match(singleActor.message, /observation\.actor_agent_id/);
  assert.match(singleTodo.message, /observation\.todo_id/);
  assert.match(singleTarget.message, /observation\.target_key/);
  assert.match(singleSettlement.message, /observation\.settlement_todo_id/);
  assert.match(singleSummary.message, /observation\.reason_summary/);
  assert.match(singleCapabilities.message, /observation\.next_required_capabilities/);

  assert.deepEqual(await captureError({ actor_agent_id: 11, target_key: 42 }), singleActor);
  assert.deepEqual(await captureError({ todo_id: "invalid-todo", target_key: 42 }), singleTodo);
  assert.deepEqual(await captureError({ settlement_todo_id: "invalid-settlement", target_key: 42 }), singleSettlement);
  assert.deepEqual(await captureError({ reason_summary: 99, todo_id: "invalid-todo" }), singleSummary);
  assert.deepEqual(await captureError({ next_required_capabilities: "bad", next_continuation_policy: 42 }), singleCapabilities);
  await assert.rejects(readFile(join(runtime, "goals", goalId, "runs", "index.jsonl")), { code: "ENOENT" });
});

test("pending receipt preserves serialized work_lane_contract and external_evidence_observation", async t => {
  const runtime = await tempRuntime(t);
  const effect = "pending-lane-facts-replay";
  const laneContract = {
    must_attempt_work: true,
    monitor_policy: "read_only_observation_then_no_spend_if_unchanged",
    reason_codes: ["external_evidence_poll_signal"],
  };
  const externalObservation = { required: true, must_attempt_observation: true };
  const params = request({
    phase: "preflight",
    runtime_root: runtime,
    execute: true,
    effect_id: effect,
    decision: decision({
      should_run: true,
      effective_action: "external_evidence_observe",
      heartbeat_recommendation: {},
      work_lane_contract: laneContract,
      external_evidence_observation: externalObservation,
    }),
    observation: observation({ todo_id: "todo_public_monitor", result_hash: "observed-ext" }),
  });
  const preflight = await evaluateQuotaMonitorPollCommit(params);
  assert.equal(preflight.status, "provider_required");

  const receiptPath = join(
    runtime, "goals", goalId, "runs", ".transactions", "quota-monitor-poll",
    `${createHash("sha256").update(effect).digest("hex").slice(0, 24)}.json`,
  );
  const pending = JSON.parse(await readFile(receiptPath, "utf8"));
  assert.deepEqual(pending.admitted_decision.work_lane_contract, laneContract);
  assert.deepEqual(pending.admitted_decision.external_evidence_observation, externalObservation);

  const writeback = {
    schema_version: "monitor_poll_todo_writeback_v0",
    monitor_effect_id: effect,
    goal_id: goalId,
    todo_id: "todo_public_monitor",
    dry_run: false,
    target_key: null,
    result_hash: "observed-ext",
    material_change: false,
    material_change_generation: 0,
    consecutive_no_change: 1,
    last_checked_at: params.generated_at,
    next_due_at: null,
    cadence: null,
    todo_update: {},
    next_todos: [],
    successor_receipts: [],
  };
  const committed = await evaluateQuotaMonitorPollCommit({
    ...params,
    phase: "commit",
    provider_receipt: writeback,
    decision: decision({ effective_action: "normal_delivery", heartbeat_recommendation: {} }),
  });
  assert.equal(committed.status, "written");
  assert.equal(
    (committed.record?.monitor_event as Record<string, unknown>).monitor_mode,
    "external_monitor_observed_without_material_transition",
  );
});

test("monitor-poll receipt replay follows a copied runtime and rejects unsafe paths", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const params = request({
    phase: "commit",
    runtime_root: runtimeRoot,
    execute: true,
    effect_id: "quota-monitor-poll:copied-runtime",
    turn_instance_id: "copied-turn",
  });
  const written = await evaluateQuotaMonitorPollCommit(params);
  assert.equal(written.status, "written");
  const copiedRoot = await tempRuntime(t);
  const sourceRuns = join(runtimeRoot, "goals", goalId, "runs");
  const copiedRuns = join(copiedRoot, "goals", goalId, "runs");
  await cp(sourceRuns, copiedRuns, { recursive: true });
  const originalJson = String(written.payload.json_path);
  const originalBytes = await readFile(originalJson);
  const originalIndex = await readFile(join(sourceRuns, "index.jsonl"), "utf8");
  const copiedParams = { ...params, runtime_root: copiedRoot };
  const preview = await evaluateQuotaMonitorPollCommit({ ...copiedParams, execute: false });
  assert.equal(preview.status, "preview");
  const replayed = await evaluateQuotaMonitorPollCommit(copiedParams);
  assert.equal(replayed.status, "replayed");
  assert.equal(replayed.payload.json_path, join(copiedRuns, basename(originalJson)));
  assert.equal(replayed.payload.markdown_path, join(copiedRuns, basename(String(written.payload.markdown_path))));
  assert.equal(replayed.payload.index_path, join(copiedRuns, "index.jsonl"));
  assert.equal(await readFile(join(copiedRuns, "index.jsonl"), "utf8"), originalIndex);
  assert.deepEqual(await readFile(originalJson), originalBytes);
  assert.equal((await evaluateQuotaMonitorPollCommit(copiedParams)).status, "replayed");

  const copiedIndex = await readFile(join(copiedRuns, "index.jsonl"));
  await writeFile(join(copiedRuns, "index.jsonl"), copiedIndex.subarray(0, copiedIndex.length - 2));
  const repaired = await evaluateQuotaMonitorPollCommit(copiedParams);
  assert.equal(repaired.status, "repaired");
  assert.equal(repaired.payload.json_path, join(copiedRuns, basename(originalJson)));
  assert.equal(await readFile(join(copiedRuns, "index.jsonl"), "utf8"), originalIndex);
  assert.equal(await readFile(join(sourceRuns, "index.jsonl"), "utf8"), originalIndex);
  const replayedAfterRepair = await evaluateQuotaMonitorPollCommit(copiedParams);
  assert.equal(replayedAfterRepair.status, "replayed");
  assert.equal(replayedAfterRepair.payload.json_path, join(copiedRuns, basename(originalJson)));

  const token = createHash("sha256").update(String(params.effect_id)).digest("hex").slice(0, 24);
  const receiptPath = join(copiedRuns, ".transactions", "quota-monitor-poll", `${token}.json`);
  const receipt = JSON.parse(await readFile(receiptPath, "utf8")) as Record<string, unknown>;
  const otherRuns = join(copiedRoot, "goals", "other-goal", "runs");
  await mkdir(otherRuns, { recursive: true });
  const otherJson = join(otherRuns, basename(originalJson));
  await writeFile(otherJson, originalBytes);
  await writeFile(receiptPath, JSON.stringify({ ...receipt, json_path: otherJson }));
  await assert.rejects(
    () => evaluateQuotaMonitorPollCommit(copiedParams),
    (error: unknown) => {
      assert.ok(error instanceof EffectRuntimeRequestError);
      assert.equal(error.code, "malformed_transaction_receipt");
      assert.match(error.message, /do not match the transaction scope/);
      return true;
    },
  );
  await writeFile(receiptPath, JSON.stringify(receipt));
  const copiedJson = join(copiedRuns, basename(originalJson));
  await unlink(copiedJson);
  await symlink(originalJson, copiedJson);
  await assert.rejects(
    () => evaluateQuotaMonitorPollCommit(copiedParams),
    (error: unknown) => {
      assert.ok(error instanceof EffectRuntimeRequestError);
      assert.equal(error.code, "malformed_transaction_receipt");
      return true;
    },
  );
  assert.deepEqual(await readFile(originalJson), originalBytes);
  await assert.rejects(() => readFile(join(copiedRoot, "outside-monitor.json")), { code: "ENOENT" });
});

test("monitor-poll commit does not append through a hard-linked run index", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const runs = join(runtimeRoot, "goals", goalId, "runs");
  await mkdir(runs, { recursive: true });
  const outside = join(runtimeRoot, "outside-index.jsonl");
  const sentinel = '{"sentinel":"outside-history"}\n';
  await writeFile(outside, sentinel, "utf8");
  const indexPath = join(runs, "index.jsonl");
  try {
    linkSync(outside, indexPath);
  } catch (error) {
    const code = (error as NodeJS.ErrnoException).code;
    if (code === "EPERM" || code === "ENOTSUP" || code === "EOPNOTSUPP" || code === "EXDEV" || code === "ENOSYS") {
      t.skip(`hard links are unavailable on this platform (${code})`);
    }
    throw error;
  }
  const digest = sha256(await readFile(outside));
  await assert.rejects(
    () => evaluateQuotaMonitorPollCommit(request({
      phase: "commit",
      runtime_root: runtimeRoot,
      execute: true,
      effect_id: "quota-monitor-poll:hardlink-index",
      turn_instance_id: "hardlink-turn",
      expected_index_digest: digest,
    })),
    (error: unknown) => {
      assert.ok(error instanceof EffectRuntimeRequestError);
      assert.equal(error.code, "jsonl_append_not_exclusive");
      assert.match(error.message, /hard link/);
      return true;
    },
  );
  assert.equal(await readFile(outside, "utf8"), sentinel);
  assert.equal(await readFile(indexPath, "utf8"), sentinel);
});

test("streaming monitor-poll commit handles multi-chunk UTF-8, CRLF, missing trailing newline, and bit-exact digests", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const runs = join(runtimeRoot, "goals", goalId, "runs");
  await mkdir(runs, { recursive: true });
  const indexPath = join(runs, "index.jsonl");
  const chunkSize = 256 * 1024;
  // Place a multi-byte UTF-8 character ("流" = 3 bytes) across the first 256 KiB chunk boundary.
  const utf8Prefix = '{"classification":"seed-utf8","pad":"';
  const utf8PadLen = chunkSize - Buffer.byteLength(utf8Prefix, "utf8") - 1;
  const line1 = `${utf8Prefix}${"a".repeat(utf8PadLen)}流"}\n`;
  assert.ok(Buffer.byteLength(line1, "utf8") > chunkSize);
  // Place a CRLF sequence across the second 256 KiB chunk boundary (\r at 2*chunkSize - 1, \n at 2*chunkSize).
  const crlfPrefix = '{"classification":"seed-crlf","pad":"';
  const crlfSuffix = '"}\r\n';
  const crlfTargetBytes = 2 * chunkSize - Buffer.byteLength(line1, "utf8") + 1;
  const crlfPadLen = crlfTargetBytes - Buffer.byteLength(crlfPrefix, "utf8") - Buffer.byteLength(crlfSuffix, "utf8");
  const line2 = `${crlfPrefix}${"b".repeat(crlfPadLen)}${crlfSuffix}`;
  assert.equal(Buffer.byteLength(line1 + line2, "utf8"), 2 * chunkSize + 1);
  // Omit the trailing newline on line 3 to verify streaming newline-insertion digest parity.
  const line3 = '{"classification":"seed-no-nl","seq":3}';
  const seed = Buffer.from(line1 + line2 + line3, "utf8");
  await writeFile(indexPath, seed);

  const expectedSeedDigest = sha256(seed);
  assert.equal(await quotaMonitorPollIndexDigest(indexPath), expectedSeedDigest);

  const params = request({
    phase: "commit",
    runtime_root: runtimeRoot,
    execute: true,
    expected_index_digest: expectedSeedDigest,
    effect_id: "quota-monitor-poll:streaming-multi-chunk",
    turn_instance_id: "streaming-turn-1",
  });
  const written = await evaluateQuotaMonitorPollCommit(params);
  assert.equal(written.status, "written");
  const afterBytes = await readFile(indexPath);
  const actualAfterDigest = sha256(afterBytes);
  assert.equal(written.index_digest, actualAfterDigest);
  assert.equal(await quotaMonitorPollIndexDigest(indexPath), actualAfterDigest);
  const lines = afterBytes.toString("utf8").split(/\r?\n/).filter((line) => line.length > 0);
  assert.equal(lines.length, 4);
  assert.equal(JSON.parse(lines[0]!).pad.endsWith("流"), true);
  assert.equal(JSON.parse(lines[1]!).classification, "seed-crlf");
  assert.equal(JSON.parse(lines[2]!).seq, 3);
  assert.equal(JSON.parse(lines[3]!).quota_monitor_poll_commit.effect_id, params.effect_id);

  const replayed = await evaluateQuotaMonitorPollCommit(params);
  assert.equal(replayed.status, "replayed");
  assert.equal(replayed.index_digest, actualAfterDigest);

  // Malformed JSON after multi-chunk boundaries still fails closed with exact line numbering.
  await writeFile(indexPath, Buffer.concat([afterBytes, Buffer.from("{broken-json\n", "utf8")]));
  await assert.rejects(
    () => evaluateQuotaMonitorPollCommit(request({
      phase: "commit",
      runtime_root: runtimeRoot,
      execute: true,
      expected_index_digest: sha256(Buffer.concat([afterBytes, Buffer.from("{broken-json\n", "utf8")])),
      effect_id: "quota-monitor-poll:streaming-malformed",
      turn_instance_id: "streaming-turn-2",
    })),
    (error: unknown) => {
      assert.ok(error instanceof EffectRuntimeRequestError);
      assert.equal(error.code, "malformed_run_index");
      assert.match(error.message, /line 5 is malformed/);
      return true;
    },
  );
});

test("streaming pending prefix check honors exact chunk boundaries and rejects mutated prefix", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const runs = join(runtimeRoot, "goals", goalId, "runs");
  await mkdir(runs, { recursive: true });
  const indexPath = join(runs, "index.jsonl");
  const chunkSize = 256 * 1024;
  const prefixHead = '{"classification":"seed-boundary","pad":"';
  const prefixTail = '"}\n';
  const exactChunkLine = `${prefixHead}${"x".repeat(chunkSize - Buffer.byteLength(prefixHead + prefixTail, "utf8"))}${prefixTail}`;
  assert.equal(Buffer.byteLength(exactChunkLine, "utf8"), chunkSize);
  await writeFile(indexPath, exactChunkLine, "utf8");
  const initialDigest = sha256(Buffer.from(exactChunkLine, "utf8"));

  const pending = request({
    phase: "preflight",
    runtime_root: runtimeRoot,
    execute: true,
    expected_index_digest: initialDigest,
    effect_id: "quota-monitor-poll:streaming-pending-ok",
    turn_instance_id: "streaming-pending-1",
    observation: observation({ todo_id: "todo_public_monitor", result_hash: "unchanged-stream" }),
  });
  assert.equal((await evaluateQuotaMonitorPollCommit(pending)).status, "provider_required");

  // Grow index.jsonl across another chunk boundary with an unrelated append-only commit.
  const unrelated = await evaluateQuotaMonitorPollCommit(request({
    phase: "commit",
    runtime_root: runtimeRoot,
    execute: true,
    expected_index_digest: initialDigest,
    effect_id: "quota-monitor-poll:streaming-unrelated",
    turn_instance_id: "streaming-unrelated-1",
  }));
  assert.equal(unrelated.status, "written");

  const receipt = {
    schema_version: "monitor_poll_todo_writeback_v0",
    monitor_effect_id: "quota-monitor-poll:streaming-pending-ok",
    dry_run: false,
    goal_id: goalId,
    todo_id: "todo_public_monitor",
    target_key: null,
    result_hash: "unchanged-stream",
    material_change: false,
    material_change_generation: 0,
    consecutive_no_change: 1,
    last_checked_at: pending.generated_at,
    next_due_at: null,
    cadence: null,
    todo_update: { ok: true },
    next_todos: [],
    successor_receipts: [],
  };
  const settled = await evaluateQuotaMonitorPollCommit({ ...pending, phase: "commit", provider_receipt: receipt });
  assert.equal(settled.status, "written");
  assert.equal(settled.index_digest, sha256(await readFile(indexPath)));

  // Second pending preflight on >256 KiB prefix must reject if any prefix byte is mutated.
  const beforeMutate = await readFile(indexPath);
  const pendingMutated = request({
    phase: "preflight",
    runtime_root: runtimeRoot,
    execute: true,
    expected_index_digest: sha256(beforeMutate),
    effect_id: "quota-monitor-poll:streaming-pending-mutated",
    turn_instance_id: "streaming-pending-2",
    observation: observation({ todo_id: "todo_public_monitor", result_hash: "unchanged-stream-2" }),
  });
  assert.equal((await evaluateQuotaMonitorPollCommit(pendingMutated)).status, "provider_required");
  const mutated = Buffer.from(beforeMutate);
  const padOffset = mutated.indexOf("xxx");
  assert.ok(padOffset > 0);
  mutated[padOffset] = "y".charCodeAt(0);
  await writeFile(indexPath, mutated);
  const conflict = await evaluateQuotaMonitorPollCommit({
    ...pendingMutated,
    phase: "commit",
    provider_receipt: { ...receipt, monitor_effect_id: "quota-monitor-poll:streaming-pending-mutated", result_hash: "unchanged-stream-2" },
  });
  assert.equal(conflict.status, "conflict");
  assert.equal(conflict.reason_code, "index_digest_conflict");
});

test("stale CAS digest returns index_digest_conflict before malformed_run_index on partial trailing row", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const runs = join(runtimeRoot, "goals", goalId, "runs");
  await mkdir(runs, { recursive: true });
  const indexPath = join(runs, "index.jsonl");
  const validRow = JSON.stringify({
    generated_at: "2026-12-08T00:00:00Z",
    goal_id: goalId,
    classification: "refresh_state",
    agent_id: "codex-main-control",
  });
  const staleDigest = sha256(Buffer.from(`${validRow}\n`, "utf8"));
  const truncatedContent = `${validRow}\n{"generated_at":"2026-12-08T00:01:00Z","partial":`;
  await writeFile(indexPath, truncatedContent, "utf8");
  const beforeBytes = await readFile(indexPath);
  const currentDigest = sha256(beforeBytes);
  assert.notEqual(staleDigest, currentDigest);

  // Stale expected_index_digest without pending receipt must return structured CAS conflict.
  const staleConflict = await evaluateQuotaMonitorPollCommit(request({
    phase: "commit",
    runtime_root: runtimeRoot,
    execute: true,
    expected_index_digest: staleDigest,
    effect_id: "quota-monitor-poll:stale-cas-truncated-tail",
    turn_instance_id: "stale-cas-truncated-turn-1",
  }));
  assert.equal(staleConflict.status, "conflict");
  assert.equal(staleConflict.reason_code, "index_digest_conflict");
  assert.equal(staleConflict.index_digest, currentDigest);
  assert.deepEqual(await readFile(indexPath), beforeBytes);

  // Matching expected_index_digest must still reject the malformed trailing row.
  await assert.rejects(
    () => evaluateQuotaMonitorPollCommit(request({
      phase: "commit",
      runtime_root: runtimeRoot,
      execute: true,
      expected_index_digest: currentDigest,
      effect_id: "quota-monitor-poll:matching-cas-truncated-tail",
      turn_instance_id: "matching-cas-truncated-turn-2",
    })),
    (error: unknown) => {
      assert.ok(error instanceof EffectRuntimeRequestError);
      assert.equal(error.code, "malformed_run_index");
      assert.match(error.message, /line 2 is malformed/);
      return true;
    },
  );
  assert.deepEqual(await readFile(indexPath), beforeBytes);
});
