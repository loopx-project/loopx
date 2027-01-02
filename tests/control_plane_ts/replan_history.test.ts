import assert from "node:assert/strict";
import test from "node:test";
import type { JsonObject } from "../../loopx/control_plane/effect_program.ts";
import { projectReplanHistory } from "../../loopx/control_plane/work_items/replan_history.ts";
import { MONITOR_TARGET_SCHEMA } from "../../loopx/control_plane/scheduler/monitor_successor.ts";

const neutral = ["quota_slot_spent", "quota_slot_voided", "delivery_completion_spend_accounted_v0"];
function run(id: number, patch: JsonObject = {}): JsonObject {
  return {
    agent_id: "worker-a", public_agent_id: "worker-a", monitor_agent_id: "worker-a",
    classification: "bounded_delivery", generated_at: `row-${id}`, observed_at: id,
    turn_id: `turn-${id}`, accepted_ack: false, progress: null,
    monitor: { target_id: null, mode: null, frontier: null, todo_id: null, target_key: null }, ...patch,
  };
}
const observation = {
  schema_version: "typed_progress_observation_v0", result_class: "unchanged",
  fingerprint: "same-surface", surface_id: "fixture", evidence_ids: ["evidence-fixture"],
};
function poll(id: number, patch: JsonObject = {}): JsonObject {
  return run(id, { classification: "quota_monitor_poll", monitor: {
    target_id: "watch", mode: "due_monitor_observed_without_material_transition",
    material_change: false, frontier: null, todo_id: "todo_watch", target_key: null, ...patch,
  } });
}
function request(runs: JsonObject[], patch: JsonObject = {}): JsonObject {
  return {
    schema_version: "replan_history_request_v0", operation: "all", runs,
    agent_id: "worker-a", monitor_agent_id: "worker-a", neutral_classifications: neutral,
    stall_threshold: 2, periodic_threshold: 20, monitor_threshold: 6, streak_threshold: 5,
    monitor_schema: "dead_monitor_repeat_v0", todos: { monitors: [], advancements: [], resume: null }, ...patch,
  };
}
function trigger(runs: JsonObject[], patch: JsonObject = {}): JsonObject | null {
  return projectReplanHistory(request(runs, patch)).trigger as JsonObject | null;
}
const many = (count: number, build = run): JsonObject[] => Array.from({ length: count }, (_, i) => build(count - i));

test("repeat diagnostics count only bound execution turns and never change trigger selection", () => {
  const digest = "1".repeat(64);
  const delta = {activity: "execution", todo_revision: "revision-1", unblocked_count: 0,
    artifact_before: digest, artifact_after: digest, validation_before: digest, validation_after: digest};
  function execution(id: number, patch: JsonObject = {}): JsonObject {
    return run(id, {progress: {...observation, work_item_id: "todo_check"}, todo_id: "todo_check",
      settlement_identity: {agent_id: "worker-a", todo_id: "todo_check", turn_instance_id: `turn-${id}`},
      execution_delta: delta, ...patch});
  }
  const latest = execution(2);
  const prior = execution(1);
  const inspect = (rows: JsonObject[]) => trigger(rows)?.stall_observation as JsonObject | undefined;
  const alert = inspect([latest, prior]);
  assert.equal(alert?.mode, "observe_only");
  assert.equal(alert?.would_pause, true);
  assert.deepEqual(inspect([latest, latest, prior]), alert);
  assert.equal(inspect([latest, latest]), undefined);
  assert.equal(inspect([poll(3), latest, prior]), undefined);
  assert.equal(inspect([latest, prior, execution(0)])?.would_pause, true);
  for (const classification of ["quota_monitor_poll", "rate_limited", "waiting", "unsettled_host_turn_recovery"]) {
    assert.equal(inspect([latest, execution(1, {classification})]), undefined);
  }
  for (const patch of [
    {settlement_identity: null}, {todo_id: "todo_other"}, {execution_delta: null},
    {execution_delta: {...delta, todo_revision: "new"}}, {execution_delta: {...delta, activity: "ci_wait"}},
    {execution_delta: {...delta, artifact_before: null}}, {execution_delta: {...delta, unblocked_count: -1}},
  ]) {
    const rows = [latest, execution(1, patch)];
    assert.equal(trigger(rows)?.kind, "typed_progress_repeat");
    assert.equal(inspect(rows), undefined);
  }
  const other = "2".repeat(64);
  for (const [key, patch] of [
    ["artifact_changed", {artifact_before: other}],
    ["validation_changed", {validation_after: other}],
    ["dependencies_unblocked", {unblocked_count: 1}],
    ["artifact_changed", {artifact_before: other, artifact_after: other}],
  ] as const) {
    const control = inspect([latest, execution(1, {execution_delta: {...delta, ...patch}})]);
    assert.equal(control?.[key], true);
    assert.equal(control?.would_pause, false);
    assert.equal(control?.decision, null);
  }
});

test("work-shape decisions never silently change the configured review count", () => {
  for (const strategy of ["off", "evidence_conditioned_v1"]) {
    for (const action of ["grow", "verify", "switch"]) {
      for (const threshold of [1, 3, 6]) {
        const ack = run(0, {accepted_ack: true, agent_vision: {stride_decision: {
          action, basis: "supported_progress", previous_review: {goal_gain: "improved"},
        }}});
        const project = (count: number) => {
          const rows = [...many(count), ack];
          return projectReplanHistory(request(rows, {operation: "periodic",
            periodic_threshold: threshold, stride_strategy: strategy}),
          new Map(rows.map(row => [JSON.stringify([row.agent_id, row.turn_id]), null]))).trigger as JsonObject | null;
        };
        assert.equal(project(threshold - 1), null);
        assert.equal(project(threshold)?.threshold, threshold);
        assert.equal(project(threshold + 2)?.threshold, threshold);
      }
    }
  }
});

test("effective cadence uses qualified lane identities, independent of Todo completion", () => {
  const qualified = new Map([1, 2].map(n => [JSON.stringify(["worker-a", `turn-${n}`]), null]));
  const project = (runs: JsonObject[]) => projectReplanHistory(request(runs, {
    operation: "periodic", periodic_threshold: 2,
  }), qualified).trigger as JsonObject | null;
  assert.equal(project([run(1), run(1), run(30), run(31, { turn_id: null })]), null);
  assert.equal(project([run(2), run(1)])?.run_count, 2);
  assert.equal(project([run(3, { accepted_ack: true }), run(2), run(1)]), null);
  assert.equal(project([run(3, { agent_id: "peer", accepted_ack: true }), run(2), run(1)])?.run_count, 2);
  assert.equal(project([run(2, { agent_id: "peer" }), run(1)]), null);
  // Verified negative work remains eligible; progress-repeat is a separate rule.
  assert.equal(project([run(2, { progress: observation }), run(1, { progress: observation })])?.run_count, 2);
});

test("only a complete same-Agent settlement window identifies one Todo without changing cadence", () => {
  const key = (n: number) => JSON.stringify(["worker-a", `turn-${n}`]);
  for (const size of [1, 2, 6]) {
    const rows = many(size, n => run(n, {todo_id: "todo_untrusted"}));
    const requestWindow = request([run(99, {agent_id: "peer"}), ...rows, ...rows, run(0, {accepted_ack: true})],
      {operation: "periodic", periodic_threshold: size});
    const bindings = new Map(rows.map(row => [JSON.stringify([row.agent_id, row.turn_id]), "todo_original"]));
    const inspect = (map: ReadonlyMap<string, string | null>) =>
      projectReplanHistory(requestWindow, map).trigger as JsonObject | null;
    assert.equal(inspect(bindings)?.single_todo_id, size > 1 ? "todo_original" : undefined);
    assert.equal((projectReplanHistory(requestWindow).trigger as JsonObject).single_todo_id, undefined);
    for (let i = 1; i <= size; i++) {
      for (const changed of [null, "todo_other", "invalid"]) {
        const mixed = new Map<string, string | null>(bindings).set(key(i), changed);
        assert.equal(inspect(mixed)?.run_count, size);
        assert.equal(inspect(mixed)?.single_todo_id, undefined);
      }
      const missing = new Map(bindings);
      missing.delete(key(i));
      assert.equal(inspect(missing), null);
    }
  }
});

test("legacy periodic review requires matching recorded bindings on every counted Turn", () => {
  const binding = (n: number) => ({agent_id: "worker-a", turn_instance_id: `turn-${n}`, todo_id: "todo_original"});
  const inspect = (patch: JsonObject) => trigger([
    run(2, {todo_id: "todo_original", settlement_identity: binding(2)}),
    run(1, {todo_id: "todo_original", settlement_identity: binding(1), ...patch}),
  ], {operation: "periodic", periodic_threshold: 2});
  assert.equal(inspect({})?.single_todo_id, "todo_original");
  for (const patch of [{todo_id: "todo_other"}, {settlement_identity: null},
    {settlement_identity: binding(2)}, {settlement_identity: {...binding(1), agent_id: "peer"}},
    {settlement_identity: {...binding(1), todo_id: "todo_other"}}]) {
    assert.equal(inspect(patch)?.run_count, 2);
    assert.equal(inspect(patch)?.single_todo_id, undefined);
  }
});

test("periodic work counts distinct logical turns and keeps the existing public trigger", () => {
  assert.equal(trigger(many(30, () => run(1))), null);
  assert.deepEqual(trigger(many(20)), {
    kind: "periodic_review_due", section: "run_history",
    text: "latest 20 durable public run records since last autonomous replan reached periodic review threshold 20",
    run_count: 20, threshold: 20, latest_generated_at: "row-20", oldest_counted_generated_at: "row-1",
    agent_id: "worker-a",
  });
  assert.equal(trigger(many(19)), null);
});

test("periodic count respects the latest lane retry without erasing the earned review", () => {
  const due = "2026-01-01T00:05:00.123456Z";
  const retry = run(21, {todo_id: "todo_feedback", delivery_outcome: "outcome_gap",
    progress: {...observation, result_class: "blocked"}, blocked_retry: {
      schema_version: "quota_blocked_retry_v0", source: "turn_settlement",
      todo_id: "todo_feedback", observed_at: "2026-01-01T00:00:00.123456Z",
      due_at: due, resume_when: `resume_at:${due}`,
    }});
  const rows = [retry, ...many(20)];
  const before = {retry_observed_at: "2026-01-01T00:05:00.123455Z"};
  const original = structuredClone(rows);
  assert.equal(trigger(rows, before), null);
  assert.equal(trigger(rows, {...before, operation: "periodic"}), null);
  assert.equal(trigger(rows, {retry_observed_at: due})?.kind, "periodic_review_due");
  assert.equal(trigger(rows)?.kind, "periodic_review_due", "legacy requests have no current clock proof");
  assert.equal(trigger([{...retry, agent_id: "peer"}, ...many(20)], before)?.kind, "periodic_review_due");
  assert.equal(trigger([run(22), ...rows], before)?.kind, "periodic_review_due", "new work supersedes the wait");
  assert.equal(trigger([{...retry, delivery_outcome: "outcome_progress"}, ...many(20)], before)?.kind,
    "periodic_review_due", "a bare retry field is not accepted blocked work");
  assert.equal(trigger([retry, {...retry, turn_id: "previous"}, ...many(20)], before)?.kind,
    "typed_progress_repeat", "a concrete repeated stall is independent evidence");
  assert.equal(trigger([poll(22), ...rows], before), null, "quiet polls do not manufacture new evidence");
  assert.deepEqual(rows, original);
});

test("periodic review counts material work, not quiet monitor receipts", () => {
  const quiet = many(20, n => poll(n, { mode: n > 18
    ? "due_monitor_observed_without_material_transition" : "monitor_quiet_until_material_transition" }));
  assert.equal(trigger(quiet, { operation: "periodic" }), null);
  assert.equal(trigger([...quiet, ...many(19)], { operation: "periodic" }), null);
  const materialPoll = poll(21, { mode: "due_monitor_material_transition", material_change: true });
  assert.equal(trigger([materialPoll, ...quiet, ...many(19)], { operation: "periodic" })?.kind,
    "periodic_review_due");
});

test("unsuccessful replan records cannot create or rotate a periodic work obligation", () => {
  for (const classification of ["replan_noop", "repair_noop"]) {
    const noops = many(200, n => run(n + 20, {classification,
      ignored_text: `A renamed review description ${n}`}));
    const project = (rows: JsonObject[]) => trigger(rows, {operation: "periodic"});
    assert.equal(project(noops), null);
    assert.equal(trigger(noops.map(row => ({...row, progress: observation}))), null,
      "legacy callers cannot turn repeated no-op observations into a progress duty");
    assert.equal(project([...noops, ...many(19)]), null);
    const original = project(many(20));
    assert.ok(original);
    assert.deepEqual(project([...noops, ...many(20)]), original,
      "observing an unresolved review cannot move its work window");
    // A no-op sharing a real work Turn must not hide that Turn's work row.
    assert.deepEqual(project(many(20).flatMap(row => [{...row, classification}, row])), original);
    // Settlement alone does not turn a no-op into eligible review work.
    const qualified = new Map(noops.map(row => [JSON.stringify([row.agent_id, row.turn_id]), null]));
    assert.equal(projectReplanHistory(request(noops, {operation: "periodic"}), qualified).trigger, null);
  }
  const negative = many(20, n => run(n, {classification: "validated_negative_result",
    progress: {...observation, result_class: "advanced", fingerprint: `negative-${n}`}}));
  assert.equal(trigger(negative, {operation: "periodic"})?.run_count, 20,
    "a useful negative experiment still contributes work");
  assert.equal(trigger(many(20, n => run(n, {classification: "repair_noop_followup"})),
    {operation: "periodic"})?.run_count, 20, "only the canonical no-op classifications are neutral");
});

test("ACK is a lane-scoped cutoff, including an ACK sharing the newest turn id", () => {
  for (const operation of ["all", "progress", "periodic"]) {
    const material = many(25, n => run(n, { progress: observation }));
    assert.equal(trigger([{ ...material[0], accepted_ack: true }, ...material], { operation }), null);
    assert.notEqual(trigger([{ ...run(30), accepted_ack: true, agent_id: "peer" }, ...material], { operation }), null);
  }
  assert.equal(trigger([run(25, { progress: observation }), run(24, { accepted_ack: true }),
    run(23, { progress: observation })]), null);
});

test("neutral rows are transparent even when they carry the material turn id", () => {
  for (const classification of neutral) {
    const rows = [run(2, { classification }), run(2, { progress: observation }),
      run(1, { classification }), run(1, { progress: observation })];
    assert.equal(trigger(rows)?.kind, "typed_progress_repeat");
  }
});

test("unknown work breaks a started progress streak; leading untyped history remains compatible", () => {
  const p = (n: number) => run(n, { progress: observation });
  assert.equal(trigger([p(3), run(2), p(1)]), null);
  assert.equal(trigger([run(3), p(2), p(1)])?.kind, "typed_progress_repeat");
  assert.equal(trigger([run(2), p(2), p(1)])?.kind, "typed_progress_repeat",
    "an untyped record does not consume the progress evidence identity");
  assert.equal(trigger([p(3), run(2, { classification: "quota_slot_voided_suffix" }), p(1)]), null);
});

test("progress fingerprints and outcomes govern repetition, never prose", () => {
  for (const result_class of ["advanced", "exploration_exhausted", "no_followup"]) {
    assert.equal(trigger(many(2, n => run(n, { progress: { ...observation, result_class } }))), null);
  }
  assert.equal(trigger([run(2, { progress: observation }), run(1, {
    progress: { ...observation, fingerprint: "different-surface" },
  })]), null);
  assert.equal(trigger(many(2, n => run(n, { progress: { ...observation, result_class: "blocked" },
    ignored_text: `advanced ${n}` })))?.kind, "typed_progress_repeat");
});

test("one retried monitor poll never becomes six observations", () => {
  assert.equal(trigger(many(30, () => poll(1))), null);
  assert.equal(trigger(many(6, poll))?.kind, "dead_monitor_repeat");
  assert.equal(trigger(many(5, poll)), null);
  assert.equal(trigger([poll(6, { target_id: "other" }), ...many(5, poll)]), null);
  assert.equal(trigger(many(6, n => poll(n, { todo_id: null }))), null);
});

test("legacy missing attribution retains turn identity within a scoped lane", () => {
  const attributed = run(1, { progress: observation });
  const goalLevel = { ...attributed, agent_id: null, public_agent_id: null, monitor_agent_id: null };
  assert.equal(trigger([attributed, goalLevel]), null);
  assert.equal(trigger(many(20, n => ({ ...attributed, ...(n % 2 ? goalLevel : {}) })),
    { operation: "periodic" }), null);
});

test("blocked successor compares typed target and frontier; ordinary work ends the monitor prefix", () => {
  const blocked = (n: number, frontier = "frontier-a") => poll(n, {
    mode: "blocked_successor_wait_without_material_transition", frontier,
  });
  assert.equal(trigger([blocked(2), blocked(1)])?.kind, "blocked_successor_no_progress_repeat");
  assert.equal(trigger([blocked(2), blocked(1, "frontier-b")]), null);
  assert.equal(trigger([blocked(3), run(2), blocked(1)]), null);
});

test("each historical trigger has deterministic precedence", () => {
  const all = many(20, n => ({ ...poll(n), progress: observation }));
  assert.equal(trigger(all)?.kind, "typed_progress_repeat");
  assert.equal(trigger(many(20, poll))?.kind, "dead_monitor_repeat");
  assert.equal(trigger(many(20))?.kind, "periodic_review_due");
});

test("multi-agent fixture retains a complete lane through peer ACKs, retries, and accounting", () => {
  const rows = many(20).flatMap(row => [
    { ...row, classification: neutral[0] }, row, { ...row },
    { ...row, agent_id: "peer", accepted_ack: true },
    ...many(10, n => run(n, { agent_id: `peer-${n}` })),
  ]);
  assert.equal(rows.length, 280);
  const before = structuredClone(rows);
  assert.equal(trigger(rows)?.run_count, 20);
  assert.equal(trigger(rows.slice(0, -14)), null);
  assert.deepEqual(rows, before, "the reducer may not reorder or mutate source history");
  assert.equal(trigger(many(2, n => run(n, { turn_id: null, progress: observation })))?.kind,
    "typed_progress_repeat", "untrustworthy legacy ids must not be deduplicated");
});

test("inferred lane follows the newest non-neutral attributed work", () => {
  const rows = [run(30, { agent_id: "peer", classification: neutral[0] }), ...many(20)];
  assert.equal(trigger(rows, { agent_id: null })?.agent_id, "worker-a");
  assert.equal(trigger([...many(20, n => run(n, { agent_id: null, public_agent_id: null }))],
    { agent_id: null })?.agent_id, null);
});

function monitorTodo(patch: JsonObject = {}): JsonObject {
  return { id: "todo_watch", claim: "worker-a", public_claim: "worker-a", target: "watch",
    no_change_count: 5, due_at: null, expires_at: null, ...patch };
}
test("intentional watches do not become dead monitors after unchanged observations", () => {
  for (const watch_only of [true, false, undefined]) {
    const todos = {monitors: [monitorTodo({watch_only})], advancements: [], resume: null};
    const before = structuredClone(todos);
    assert.equal(trigger(many(6, poll), {todos})?.kind ?? null,
      watch_only === true ? null : "dead_monitor_repeat");
    assert.deepEqual(todos, before);
  }
});

test("watch exemptions require the observed Todo, target and lane", () => {
  for (const patch of [{id: "other"}, {target: "other"}, {claim: "peer"}, {expires_at: 6}]) {
    const todos = {monitors: [monitorTodo({watch_only: true, ...patch})], advancements: [], resume: null};
    assert.equal(trigger(many(6, poll), {todos})?.kind, "dead_monitor_repeat");
  }
  const todos = {monitors: [monitorTodo({watch_only: true})], advancements: [], resume: null};
  assert.equal(trigger(many(6, n => poll(n, {target_id: "target-digest", target_key: "watch"})), {todos}), null,
    "the recorded target digest is distinct from the canonical target key");
  assert.equal(trigger(many(6, n => poll(n, {todo_id: null, target_key: "watch"})), {todos}), null);
  assert.equal(trigger(many(6, n => poll(n, {todo_id: "other", target_key: "watch"})), {todos})?.kind,
    "dead_monitor_repeat", "a matching key cannot override a different Todo");
});

test("opaque recorded Monitor targets only exempt an unkeyed watch with matching Todo and Agent", () => {
  const current = monitorTodo({target: "todo_watch", target_key: null, watch_only: true});
  const runs = many(6, n => poll(n, {target_schema: MONITOR_TARGET_SCHEMA, target_id: "opaque-target"}));
  const todos = (monitor: JsonObject) => ({monitors: [monitor], advancements: [], resume: null});
  assert.equal(trigger(runs, {todos: todos(current)}), null);
  for (const changed of [{id: "todo_other"}, {claim: "other"}, {target_key: "new-target"},
    {watch_only: false}, {expires_at: 6}]) {
    assert.equal(trigger(runs, {todos: todos({...current, ...changed})})?.kind, "dead_monitor_repeat");
  }
  const withoutOwner = runs.map(row => ({...row, agent_id: null, monitor_agent_id: null}));
  assert.equal(trigger(withoutOwner, {todos: todos(current)})?.kind, "dead_monitor_repeat");
  const legacy = many(6, n => poll(n, {target_id: "todo_watch"}));
  assert.equal(trigger(legacy, {todos: todos(current)}), null);
});

test("intentional watch state does not discharge independent work reviews", () => {
  const todos = {monitors: [monitorTodo({watch_only: true})], advancements: [], resume: null};
  assert.equal(trigger(many(2, n => run(n, {progress: observation})), {todos})?.kind,
    "typed_progress_repeat");
  assert.equal(trigger(many(20), {todos})?.kind, "periodic_review_due");
  assert.equal(trigger(many(2, n => poll(n, {
    mode: "blocked_successor_wait_without_material_transition", frontier: "frontier-a",
  })), {todos})?.kind, "blocked_successor_no_progress_repeat");
});

test("both current streak projections skip intentional watches and retain finite monitors", () => {
  for (const operation of ["monitor_streak", "frontier_monitor_streak"]) {
    const todos = {monitors: [monitorTodo({watch_only: true, no_change_count: 99})],
      advancements: [], resume: null};
    assert.equal(trigger([], {operation, observed_at: 100, todos}), null);
    assert.equal(trigger([], {operation, observed_at: 100, todos: {...todos,
      monitors: [...todos.monitors, monitorTodo({id: "finite", target: "finite", watch_only: false})],
    }})?.monitor_target_id, "finite");
  }
});

test("malformed watch state is rejected at the typed history boundary", () => {
  for (const watch_only of ["true", 1, null]) {
    const todos = {monitors: [monitorTodo({watch_only})], advancements: [], resume: null};
    assert.throws(() => trigger(many(6, poll), {todos}), /watch_only/);
  }
});

test("persisted monitor streak retains stable tie order and advancement ownership", () => {
  const todos = { monitors: [monitorTodo(), monitorTodo({ target: "second" })], advancements: [], resume: null };
  assert.equal(trigger([], { operation: "monitor_streak", todos })?.monitor_target_id, "watch");
  for (const claim of [null, "worker-a", "peer"]) {
    const result = trigger([], { operation: "monitor_streak", todos: { ...todos,
      advancements: [{ status: "open", task_class: "advancement_task", claim }],
    } });
    assert.equal(result === null, claim !== "peer");
  }
  assert.equal(trigger([], { operation: "monitor_streak", todos: { ...todos,
    monitors: [monitorTodo({ no_change_count: 4 })],
  } }), null);
});

test("current monitor streak ignores expiry at or before its observation, without changing live streaks", () => {
  const source = request([], {operation: "monitor_streak", observed_at: 100,
    todos: {monitors: [], advancements: [], resume: null}});
  for (const [expiry, due, count, expected] of [
    [99, 90, 8, false], [100, 90, 8, false], [101, 90, 8, true],
    [null, 90, 8, true], [200, 110, 8, true], [200, 90, 4, false],
  ] as const) {
    const value = {...source, todos: {monitors: [monitorTodo({expires_at: expiry,
      due_at: due, no_change_count: count})], advancements: [], resume: null}};
    const before = structuredClone(value);
    assert.equal(projectReplanHistory(value).trigger !== null, expected,
      `expiry=${expiry}, due=${due}, count=${count}`);
    assert.deepEqual(value, before);
  }
  const result = projectReplanHistory({...source, todos: {advancements: [], resume: null,
    monitors: [monitorTodo({target: "retired", expires_at: 100, no_change_count: 99}),
      monitorTodo({target: "active", expires_at: 101, no_change_count: 5})]}});
  assert.equal((result.trigger as JsonObject).monitor_target_id, "active");
});

test("legacy replan requests retain their clockless behavior and independent history triggers", () => {
  const todos = {monitors: [monitorTodo({expires_at: 0})], advancements: [], resume: null};
  assert.equal(trigger([], {operation: "monitor_streak", todos})?.kind, "monitor_no_change_streak");
  assert.equal(trigger(many(20), {observed_at: 100, todos})?.kind, "periodic_review_due");
  assert.equal(trigger([run(2, {progress: observation}), run(1, {progress: observation})],
    {observed_at: 100, todos})?.kind, "typed_progress_repeat");
  for (const clock of [NaN, Infinity, "100"]) {
    assert.throws(() => projectReplanHistory(request([], {observed_at: clock})), /observed_at/);
  }
});

test("the current frontier uses the same expiry owner and preserves its public trigger and target tie order", () => {
  const todos = {monitors: [monitorTodo({target: "retired", expires_at: 100, no_change_count: 99}),
    monitorTodo({id: "todo_z", target: "z", expires_at: 101, no_change_count: 8}),
    monitorTodo({id: "todo_a", target: "a", expires_at: 101, no_change_count: 8})],
    advancements: [], resume: null};
  assert.deepEqual(trigger([], {operation: "frontier_monitor_streak", observed_at: 100, todos}), {
    kind: "monitor_no_change_streak", section: "agent_todo_summary.monitor_open_items",
    text: "monitor a recorded 8 consecutive unchanged polls without selectable advancement",
    todo_id: "todo_a", monitor_target_id: "a", run_count: 8, threshold: 5, agent_id: "worker-a",
  });
  for (const observed_at of [undefined, null]) {
    assert.throws(() => trigger([], {operation: "frontier_monitor_streak", observed_at, todos}), /observed_at/);
  }
});

for (const [key, bad, message] of [
  ["schema_version", "future_schema", /schema/], ["operation", "dispatch", /operation/],
  ["runs", {}, /runs/], ["stall_threshold", 1, /stall_threshold/],
  ["periodic_threshold", 0, /periodic_threshold/], ["monitor_threshold", 1.5, /monitor_threshold/],
  ["streak_threshold", Number.MAX_SAFE_INTEGER + 1, /streak_threshold/],
  ["neutral_classifications", [true], /neutral_classifications/],
] as const) {
  test(`reject malformed boundary field ${key}`, () => {
    assert.throws(() => projectReplanHistory(request([], { [key]: bad })), message);
  });
}
test("malformed typed facts fail visibly rather than falling back to Python policy", () => {
  for (const patch of [
    { accepted_ack: "true" }, { observed_at: NaN }, { progress: { ...observation, result_class: "success" } },
    { progress: { ...observation, fingerprint: "" } }, { monitor: [] },
    { monitor: { ...poll(1).monitor as JsonObject, material_change: "true" } },
  ]) assert.throws(() => projectReplanHistory(request([run(1, patch)])));
});

test("null or omitted monitor on non-poll rows normalizes to empty monitor without breaking periodic review", () => {
  const compactRows = Array.from({ length: 20 }, (_, idx) =>
    run(20 - idx, { observed_at: null, monitor: null, turn_id: `compact-${20 - idx}` }),
  );
  assert.equal(trigger(compactRows)?.kind, "periodic_review_due");
  const omittedMonitorRows = Array.from({ length: 20 }, (_, idx) => {
    const row: Record<string, unknown> = {
      ...run(20 - idx, { observed_at: null, turn_id: `omitted-${20 - idx}` }),
    };
    delete row.monitor;
    return row as JsonObject;
  });
  assert.equal(trigger(omittedMonitorRows)?.kind, "periodic_review_due");
});

// Transport parity covers representative policy cases without another reducer.
// Large histories remain complete; snapshot validation precedes policy evaluation.
import { createHash } from "node:crypto";
import { chmod, mkdtemp, rm, symlink, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { projectReplanHistorySnapshot } from "../../loopx/control_plane/work_items/replan_history_snapshot.ts";

async function withSnapshot(payload: unknown, body: (ref: JsonObject) => Promise<void>) {
  const directory = await mkdtemp(join(tmpdir(), "replan-history-test-"));
  const path = join(directory, "request.json");
  const bytes = Buffer.from(JSON.stringify(payload));
  try {
    await writeFile(path, bytes, { mode: 0o600 });
    await body({ schema_version: "replan_history_snapshot_v0", path,
      byte_count: bytes.length, sha256: createHash("sha256").update(bytes).digest("hex") });
  } finally { await rm(directory, { recursive: true, force: true }); }
}

test("snapshot transport preserves scope, ACK, retries, precedence and all operations", async () => {
  const cases = [many(20), many(6, poll), many(2, n => run(n, { progress: observation })),
    [run(3, { accepted_ack: true }), ...many(20)],
    [run(3, { agent_id: "peer", accepted_ack: true }), ...many(20)],
    [run(3), ...many(2, n => run(n, { progress: observation }))],
    many(30, () => run(1)), many(20, n => run(n, { agent_id: null }))];
  for (const operation of ["all", "progress", "periodic", "monitor_streak"]) {
    for (const rows of cases) {
      const payload = request(rows, { operation });
      await withSnapshot(payload, async ref => {
        assert.deepEqual(await projectReplanHistorySnapshot(ref), projectReplanHistory(payload));
      });
    }
  }
});

test("snapshot rejects changed, missing, malformed and unsafe references", async () => {
  await withSnapshot(request(many(20)), async ref => {
    for (const patch of [
      { byte_count: 1 }, { sha256: "0".repeat(64) }, { byte_count: -1 },
      { path: "relative.json" }, { schema_version: "future" },
    ]) await assert.rejects(projectReplanHistorySnapshot({ ...ref, ...patch }));
    const path = ref.path as string;
    if (process.platform !== "win32") {
      const link = `${path}.link`;
      await symlink(path, link);
      await assert.rejects(projectReplanHistorySnapshot({ ...ref, path: link }));
      await chmod(path, 0o644);
      await assert.rejects(projectReplanHistorySnapshot(ref));
      await chmod(path, 0o600);
    }
    const malformed = "x".repeat(ref.byte_count as number);
    await writeFile(path, malformed);
    await assert.rejects(projectReplanHistorySnapshot(ref), /snapshot unavailable or invalid/);
    await assert.rejects(projectReplanHistorySnapshot({ ...ref,
      sha256: createHash("sha256").update(malformed).digest("hex"),
    }), /snapshot unavailable or invalid/);
    await rm(path);
    await assert.rejects(projectReplanHistorySnapshot(ref), /snapshot unavailable or invalid/);
  });
  await withSnapshot({ schema_version: "invalid" }, async ref => {
    await assert.rejects(projectReplanHistorySnapshot(ref), /replan history schema/);
  });
});

test("multi-window single-Todo streak counts across ACKs and fails closed on other Todos or unattributed work", () => {
  const key = (n: number) => JSON.stringify(["worker-a", `turn-${n}`]);
  const runs = [
    run(6),
    run(5),
    run(99, { classification: "quota_monitor_poll", monitor: { mode: "due_monitor_observed_without_material_transition", material_change: false } }),
    run(98, { agent_id: "peer", todo_id: "todo_peer" }),
    run(97, { accepted_ack: true, classification: "replan_ack" }),
    run(4),
    run(3),
    run(2, { accepted_ack: true }),
    run(1),
    run(0),
  ];
  const qualified = new Map<string, string | null>([
    [key(6), "todo_long"],
    [key(5), "todo_long"],
    [key(4), "todo_long"],
    [key(3), "todo_long"],
    [key(2), "todo_long"],
    [key(1), "todo_long"],
    [key(0), "todo_other"],
  ]);
  const res = projectReplanHistory(
    request(runs, { operation: "periodic", periodic_threshold: 2 }),
    qualified,
  ).trigger as JsonObject;
  assert.equal(res.kind, "periodic_review_due");
  assert.equal(res.single_todo_id, "todo_long");
  assert.equal(res.run_count, 2);
  assert.equal(res.single_todo_consecutive_turns, 6);
  assert.equal(res.single_todo_review_windows, 3);
  assert.match(String(res.text), /6 consecutive settled Turns across 3 review windows/);

  // Intervening work on another Todo immediately before the ACK breaks the multi-window streak.
  const broken = new Map(qualified).set(key(4), "todo_sibling");
  const singleWindow = projectReplanHistory(
    request(runs, { operation: "periodic", periodic_threshold: 2 }),
    broken,
  ).trigger as JsonObject;
  assert.equal(singleWindow.single_todo_id, "todo_long");
  assert.equal(singleWindow.single_todo_consecutive_turns, undefined);
  assert.equal(singleWindow.single_todo_review_windows, undefined);

  // Unattributed settled work fails closed instead of bridging two windows.
  const unattributed = new Map(qualified).set(key(4), null);
  const capped = projectReplanHistory(
    request(runs, { operation: "periodic", periodic_threshold: 2 }),
    unattributed,
  ).trigger as JsonObject;
  assert.equal(capped.single_todo_id, "todo_long");
  assert.equal(capped.single_todo_consecutive_turns, undefined);
  assert.equal(capped.single_todo_review_windows, undefined);
});

test("multi-window single-Todo streak crosses settled todo-less autonomous replan ACKs on both settlement and public paths", () => {
  const key = (n: number) => JSON.stringify(["worker-a", `turn-${n}`]);
  const withTodo = (n: number, todoId: string | null, extra: JsonObject = {}) => run(n, {
    todo_id: todoId,
    settlement_identity: { agent_id: "worker-a", turn_instance_id: `turn-${n}`, todo_id: todoId },
    ...extra,
  });
  const runs = [
    withTodo(6, "todo_long"),
    withTodo(5, "todo_long"),
    withTodo(4, null, { accepted_ack: true, classification: "replan_required" }),
    withTodo(3, null, { accepted_ack: true, classification: "replan_required" }),
    withTodo(2, "todo_long"),
    withTodo(1, "todo_long"),
  ];
  const qualified = new Map<string, string | null>([
    [key(6), "todo_long"],
    [key(5), "todo_long"],
    [key(4), null],
    [key(3), null],
    [key(2), "todo_long"],
    [key(1), "todo_long"],
  ]);

  // Settlement-qualified path: back-to-back todo-less ACKs count as one window boundary (4 turns, 2 windows).
  const settled = projectReplanHistory(
    request(runs, { operation: "periodic", periodic_threshold: 2 }),
    qualified,
  ).trigger as JsonObject;
  assert.equal(settled.kind, "periodic_review_due");
  assert.equal(settled.single_todo_id, "todo_long");
  assert.equal(settled.single_todo_consecutive_turns, 4);
  assert.equal(settled.single_todo_review_windows, 2);

  // Public-history path (qualified undefined): matches settlement-qualified streak counts.
  const pub = projectReplanHistory(
    request(runs, { operation: "periodic", periodic_threshold: 2 }),
  ).trigger as JsonObject;
  assert.equal(pub.kind, "periodic_review_due");
  assert.equal(pub.single_todo_id, "todo_long");
  assert.equal(pub.single_todo_consecutive_turns, 4);
  assert.equal(pub.single_todo_review_windows, 2);

  // A todo-bound ACK on a different Todo still breaks the streak.
  const otherTodoAck = new Map(qualified).set(key(4), "todo_other");
  const broken = projectReplanHistory(
    request(runs, { operation: "periodic", periodic_threshold: 2 }),
    otherTodoAck,
  ).trigger as JsonObject;
  assert.equal(broken.single_todo_id, "todo_long");
  assert.equal(broken.single_todo_consecutive_turns, undefined);
  assert.equal(broken.single_todo_review_windows, undefined);
});

test("combined work+ACK turn switching to a new Todo does not falsely trigger a multi-window streak", () => {
  const key = (n: number) => JSON.stringify(["worker-a", `turn-${n}`]);
  const withTodo = (n: number, todoId: string | null, extra: JsonObject = {}) => run(n, {
    todo_id: todoId,
    settlement_identity: { agent_id: "worker-a", turn_instance_id: `turn-${n}`, todo_id: todoId },
    ...extra,
  });
  const singleRowSwitch = [
    withTodo(4, "todo_new"),
    withTodo(3, "todo_new"),
    withTodo(2, "todo_new", { accepted_ack: true }),
    withTodo(1, "todo_prev"),
  ];
  const singleRowQualified = new Map<string, string | null>([
    [key(4), "todo_new"],
    [key(3), "todo_new"],
    [key(2), "todo_new"],
    [key(1), "todo_prev"],
  ]);
  for (const qualified of [singleRowQualified, undefined]) {
    const trigger = projectReplanHistory(
      request(singleRowSwitch, { operation: "periodic", periodic_threshold: 2 }),
      qualified,
    ).trigger as JsonObject;
    assert.equal(trigger.kind, "periodic_review_due");
    assert.equal(trigger.single_todo_id, "todo_new");
    assert.equal(trigger.single_todo_consecutive_turns, undefined);
    assert.equal(trigger.single_todo_review_windows, undefined);
  }

  // Multi-row combined work+ACK turn (neutral ACK row + work row sharing turn_id) behaves identically.
  const multiRowSwitch = [
    withTodo(4, "todo_new"),
    withTodo(3, "todo_new"),
    withTodo(2, "todo_new", { accepted_ack: true, classification: "quota_slot_spent" }),
    withTodo(2, "todo_new"),
    withTodo(1, "todo_prev"),
  ];
  for (const qualified of [singleRowQualified, undefined]) {
    const trigger = projectReplanHistory(
      request(multiRowSwitch, { operation: "periodic", periodic_threshold: 2 }),
      qualified,
    ).trigger as JsonObject;
    assert.equal(trigger.single_todo_id, "todo_new");
    assert.equal(trigger.single_todo_consecutive_turns, undefined);
    assert.equal(trigger.single_todo_review_windows, undefined);
  }

  // When prior pre-ACK work was ALSO on the same Todo, a combined work+ACK turn still yields 2 windows.
  const trueTwoWindow = [
    withTodo(4, "todo_long"),
    withTodo(3, "todo_long"),
    withTodo(2, "todo_long", { accepted_ack: true }),
    withTodo(1, "todo_long"),
  ];
  const trueQualified = new Map<string, string | null>([
    [key(4), "todo_long"],
    [key(3), "todo_long"],
    [key(2), "todo_long"],
    [key(1), "todo_long"],
  ]);
  for (const qualified of [trueQualified, undefined]) {
    const trigger = projectReplanHistory(
      request(trueTwoWindow, { operation: "periodic", periodic_threshold: 2 }),
      qualified,
    ).trigger as JsonObject;
    assert.equal(trigger.single_todo_id, "todo_long");
    assert.equal(trigger.single_todo_consecutive_turns, 4);
    assert.equal(trigger.single_todo_review_windows, 2);
  }

  // A trailing neutral accounting row (quota_slot_spent, accepted_ack=false) sharing
  // a todo-less ACK turn_id must never create a second/phantom review window when sorted
  // ahead of a fast post-ACK work turn sharing the same second.
  const interleavedNeutralAckSpend = [
    withTodo(5, "todo_long"),
    run(3, { turn_id: "replan-ack", classification: "quota_slot_spent", accepted_ack: false }),
    withTodo(4, "todo_long"),
    run(3, { turn_id: "replan-ack", classification: "replan_required", accepted_ack: true }),
    withTodo(2, "todo_long"),
    withTodo(1, "todo_long"),
  ];
  const interleavedQualified = new Map<string, string | null>([
    [key(5), "todo_long"],
    [key(4), "todo_long"],
    [JSON.stringify(["antigravity", "replan-ack"]), null],
    [key(2), "todo_long"],
    [key(1), "todo_long"],
  ]);
  for (const qualified of [interleavedQualified, undefined]) {
    const trigger = projectReplanHistory(
      request(interleavedNeutralAckSpend, { operation: "periodic", periodic_threshold: 2 }),
      qualified,
    ).trigger as JsonObject;
    assert.equal(trigger.single_todo_id, "todo_long");
    assert.equal(trigger.single_todo_consecutive_turns, 4);
    assert.equal(trigger.single_todo_review_windows, 2);
  }
});
