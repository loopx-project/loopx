import assert from "node:assert/strict";
import test from "node:test";
import {mkdtemp, readFile, rm, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {
  classifyCodexHeartbeatInterruptLines,
  readCodexHeartbeatInterruptObservation,
} from "../../loopx/control_plane/runtime/codex_turn_interrupt.ts";
import {projectSchedulerHint} from "../../loopx/control_plane/scheduler/hint.ts";

const T0 = "2026-12-17T09:35:16.000Z";
const T1 = "2026-12-17T10:15:36.000Z";
const T2 = "2026-12-17T10:15:47.000Z";

const record = (type: string, payload: Record<string, unknown>, timestamp = T0) =>
  JSON.stringify({timestamp, type, payload});

const meta = (id = "thread-1") => record("session_meta", {id, model_provider: "openai"});

const startTurn = (
  turn_id: string,
  turn_trigger: string,
  {
    timestamp = T2,
    extraAttribution = {},
    extraPayload = {},
  }: {
    timestamp?: string;
    extraAttribution?: Record<string, unknown>;
    extraPayload?: Record<string, unknown>;
  } = {},
) =>
  record(
    "event_msg",
    {
      type: "task_started",
      turn_id,
      turn_attribution: {turn_id, turn_trigger, ...extraAttribution},
      ...extraPayload,
    },
    timestamp,
  );

const abortedTurn = (
  turn_id = "turn-1",
  reason: unknown = "interrupted",
  timestamp = T1,
  includeReason = true,
) =>
  record(
    "event_msg",
    {
      type: "turn_aborted",
      turn_id,
      ...(includeReason ? {reason} : {}),
    },
    timestamp,
  );

const completedTurn = (turn_id = "turn-1", kind = "task_complete", timestamp = T1) =>
  record("event_msg", {type: kind, turn_id}, timestamp);

async function fixture(t: test.TestContext, lines: string[], trailing = "") {
  const home = await mkdtemp(join(tmpdir(), "loopx-codex-interrupt-"));
  t.after(() => rm(home, {recursive: true, force: true}));
  const path = join(home, "rollout.jsonl");
  await writeFile(path, lines.join("\n") + "\n" + trailing);
  return {home, path, thread_id: "thread-1"};
}

for (const trigger of ["automation_heartbeat", "automation_heartbeat_scheduled"]) {
  test(`scheduled wake (${trigger}) immediately after Stop interrupt is observed read-only`, async t => {
    const input = await fixture(t, [
      meta(),
      startTurn("turn-1", trigger, {timestamp: T0}),
      record("response_item", {type: "message", role: "user", content: [{type: "input_text", text: "private prompt"}]}),
      abortedTurn("turn-1", "interrupted", T1),
      record("event_msg", {type: "token_count", total_tokens: 42}, T1),
      startTurn("turn-2", trigger, {timestamp: T2}),
      record("turn_context", {turn_id: "turn-2", model: "example-model"}, T2),
    ]);
    const before = await readFile(input.path);
    const observed = await readCodexHeartbeatInterruptObservation(input);
    assert.deepEqual(observed, {
      status: "interrupted",
      reason: "preceding_turn_user_interrupted",
      abort_reason: "interrupted",
      aborted_at: T1,
      current_turn_trigger: trigger,
    });
    assert.equal(JSON.stringify(observed).includes("private"), false);
    assert.equal(JSON.stringify(observed).includes(input.home), false);
    assert.equal(JSON.stringify(observed).includes(input.thread_id), false);
    assert.deepEqual(await readFile(input.path), before);
  });
}

test("long interrupted turn exceeding 8 MiB tail still observes turn_aborted before wake", async t => {
  const input = await fixture(t, [
    meta(),
    startTurn("long-turn", "automation_heartbeat_scheduled", {timestamp: T0}),
    record("response_item", {type: "function_call_output", output: "x".repeat(9 * 1024 * 1024)}, T0),
    abortedTurn("long-turn", "interrupted", T1),
    startTurn("wake-after-long", "automation_heartbeat_scheduled", {timestamp: T2}),
  ]);
  const observed = await readCodexHeartbeatInterruptObservation(input);
  assert.equal(observed.status, "interrupted");
  if (observed.status === "interrupted") {
    assert.equal(observed.aborted_at, T1);
    assert.equal(observed.current_turn_trigger, "automation_heartbeat_scheduled");
  }
});

test("in-progress trailing append without newline is ignored cleanly", async t => {
  const input = await fixture(
    t,
    [
      meta(),
      abortedTurn("turn-1", "interrupted", T1),
      startTurn("turn-2", "automation_heartbeat_scheduled", {timestamp: T2}),
    ],
    '{"timestamp":"2026-12-17T10:15:48Z","type":"event_msg","payload":',
  );
  const observed = await readCodexHeartbeatInterruptObservation(input);
  assert.equal(observed.status, "interrupted");
});

for (const [name, lines, expectedReason] of [
  [
    "manual composer turn after Stop resumes cleanly",
    [meta(), abortedTurn("turn-1", "interrupted"), startTurn("turn-2", "composer")],
    "current_turn_not_scheduled_heartbeat",
  ],
  [
    "scheduled wake after completed turn is not interrupted even with older abort",
    [
      meta(),
      abortedTurn("turn-0", "interrupted"),
      startTurn("turn-1", "composer"),
      completedTurn("turn-1", "task_complete"),
      startTurn("turn-2", "automation_heartbeat_scheduled"),
    ],
    "preceding_turn_completed",
  ],
  [
    "scheduled wake after task_completed stop-pause wake resumes when re-enabled",
    [
      meta(),
      abortedTurn("turn-1", "interrupted"),
      startTurn("turn-2", "automation_heartbeat_scheduled"),
      completedTurn("turn-2", "task_completed"),
      startTurn("turn-3", "automation_heartbeat_scheduled"),
    ],
    "preceding_turn_completed",
  ],
  [
    "replaced abort reason is not a user Stop interrupt",
    [meta(), abortedTurn("turn-1", "replaced"), startTurn("turn-2", "automation_heartbeat_scheduled")],
    "prior_turn_abort_not_user_interrupted",
  ],
  [
    "missing abort reason fails closed to not_interrupted",
    [meta(), abortedTurn("turn-1", undefined, T1, false), startTurn("turn-2", "automation_heartbeat_scheduled")],
    "prior_turn_abort_not_user_interrupted",
  ],
  [
    "idle rollout ending in turn_aborted has no active wake",
    [meta(), startTurn("turn-1", "automation_heartbeat_scheduled"), abortedTurn("turn-1", "interrupted")],
    "no_active_turn",
  ],
  [
    "nested child turn with parent_turn_id is not a top-level scheduled wake",
    [
      meta(),
      abortedTurn("turn-1", "interrupted"),
      startTurn("turn-2", "automation_heartbeat_scheduled", {extraAttribution: {parent_turn_id: "turn-1"}}),
    ],
    "current_turn_not_scheduled_heartbeat",
  ],
  [
    "mismatched turn_id on task_started attribution is rejected",
    [
      meta(),
      abortedTurn("turn-1", "interrupted"),
      startTurn("turn-2", "automation_heartbeat_scheduled", {extraAttribution: {turn_id: "other-turn"}}),
    ],
    "current_turn_not_scheduled_heartbeat",
  ],
  [
    "non-heartbeat transport payload_kind is rejected",
    [
      meta(),
      abortedTurn("turn-1", "interrupted"),
      startTurn("turn-2", "automation_heartbeat_scheduled", {extraAttribution: {payload_kind: "manual_prompt"}}),
    ],
    "current_turn_not_scheduled_heartbeat",
  ],
  [
    "intervening user message between abort and wake cancels interrupt pause",
    [
      meta(),
      abortedTurn("turn-1", "interrupted"),
      record("response_item", {type: "message", role: "user", content: [{type: "input_text", text: "resume"}]}),
      startTurn("turn-2", "automation_heartbeat_scheduled"),
    ],
    "user_input_observed_after_prior_turn",
  ],
  [
    "unclosed preceding task_started without turn_aborted is not interrupted",
    [
      meta(),
      abortedTurn("turn-0", "interrupted"),
      startTurn("turn-1", "automation_heartbeat_scheduled"),
      startTurn("turn-2", "automation_heartbeat_scheduled"),
    ],
    "preceding_turn_not_aborted",
  ],
] as [string, string[], string][]) {
  test(name, () => {
    assert.deepEqual(classifyCodexHeartbeatInterruptLines(lines), {
      status: "not_interrupted",
      reason: expectedReason,
    });
  });
}

test("containment, identity mismatch, and corrupt records fail closed to unavailable", async t => {
  const wrongThread = await fixture(t, [
    meta("other-thread"),
    abortedTurn("turn-1", "interrupted"),
    startTurn("turn-2", "automation_heartbeat_scheduled"),
  ]);
  assert.deepEqual(await readCodexHeartbeatInterruptObservation(wrongThread), {
    status: "unavailable",
    reason: "session_identity_mismatch",
  });

  const corrupt = await fixture(t, [
    meta(),
    "{broken",
    startTurn("turn-2", "automation_heartbeat_scheduled"),
  ]);
  assert.deepEqual(await readCodexHeartbeatInterruptObservation(corrupt), {
    status: "unavailable",
    reason: "malformed_record",
  });

  const outside = await fixture(t, [
    meta(),
    abortedTurn("turn-1", "interrupted"),
    startTurn("turn-2", "automation_heartbeat_scheduled"),
  ]);
  const otherHome = await fixture(t, [meta()]);
  assert.deepEqual(
    await readCodexHeartbeatInterruptObservation({...outside, home: otherHome.home}),
    {status: "unavailable", reason: "source_outside_home"},
  );
});

test("projectSchedulerHint maps host_turn_interrupted to stop_until_explicit_resume", () => {
  const projected = projectSchedulerHint({
    operation: "hint",
    payload: {
      goal_id: "goal-stop",
      agent_identity: {agent_id: "agent-1"},
      effective_action: "quota_skip",
      heartbeat_recommendation: {recommended_mode: "host_turn_interrupted"},
      automation_liveness: {spend_policy: "no quota spend for host-interrupted automation shutdown"},
    },
    context: {
      valid: true,
      host_surface: "codex_app",
      scheduler_owner: "codex_app_automation",
      app_automation_applicability: "applicable",
      codex_app_applicability: "applicable",
    },
    identity_json: {},
    timestamps: {},
    frontier_deadlines: [],
    arbitration: {disposition: "quiet_wait", reason_code: "interaction_quiet_noop_allowed", mode: "skip", errors: []},
    scheduler_state: null,
    include_detail: false,
    current_time: T2,
    generated_at: T2,
  });
  const hint = projected.hint as Record<string, unknown>;
  assert.equal(hint.action, "stop_until_explicit_resume");
  assert.equal(hint.cadence_class, "host_turn_interrupted");
  assert.equal(hint.reason_code, "host_turn_interrupted");
  const app = hint.app_automation as Record<string, unknown>;
  assert.equal(app.host_action, "pause_or_delete_current_heartbeat");
  assert.equal(app.host_tool, "automation_update");
  assert.equal(app.host_action_required, true);
  assert.equal(app.ack_required, false);
  assert.equal(app.no_spend_for_host_action, true);
  assert.equal(app.resume_trigger, "explicit user message or heartbeat resume");
});

test("progressive header and tail windows preserve exact classification across large rollouts", async (t) => {
  const oversizedHeader = JSON.stringify({
    type: "session_meta",
    payload: {id: "thread-1", padding: "h".repeat(24 * 1024)},
  });
  const hugeToolOutput = JSON.stringify({
    type: "response_item",
    payload: {type: "function_call_output", output: "p".repeat(400 * 1024)},
  });

  // Escalates beyond the initial 16 KiB header and 256 KiB tail to find turn_aborted.
  const escalated = await fixture(t, [
    oversizedHeader,
    abortedTurn("turn-1", "interrupted"),
    hugeToolOutput,
    startTurn("turn-2", "automation_heartbeat_scheduled"),
    hugeToolOutput,
  ]);
  assert.deepEqual(await readCodexHeartbeatInterruptObservation(escalated), {
    status: "interrupted",
    reason: "preceding_turn_user_interrupted",
    abort_reason: "interrupted",
    aborted_at: T1,
    current_turn_trigger: "automation_heartbeat_scheduled",
  });

  // Resolves within the initial 256 KiB tail even on multi-megabyte rollouts.
  const multiMegabyte = await fixture(t, [
    meta("thread-1"),
    ...Array.from({length: 12}, () => hugeToolOutput),
    abortedTurn("turn-9", "interrupted"),
    startTurn("turn-10", "automation_heartbeat_scheduled"),
  ]);
  assert.deepEqual(await readCodexHeartbeatInterruptObservation(multiMegabyte), {
    status: "interrupted",
    reason: "preceding_turn_user_interrupted",
    abort_reason: "interrupted",
    aborted_at: T1,
    current_turn_trigger: "automation_heartbeat_scheduled",
  });
});
