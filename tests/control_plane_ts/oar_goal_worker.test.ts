import assert from "node:assert/strict";
import { mkdtemp, rm, stat } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import test from "node:test";

import {
  buildGoalQuotaArgs,
  computeGoalWaitPlan,
  createGoalWorkerStateStore,
  isGoalTerminalNoFollowup,
  parseOarGoalWorkerArgs,
  runOarGoalWorker,
  shouldGoalRunNow,
  SOURCE_COMPLETENESS_SCHEMA_VERSION,
  TERMINAL_STATE_SCHEMA_VERSION,
  type GoalQuotaDecision,
} from "../../loopx/control_plane/oar/goal_worker.ts";
import { OarSessionHub } from "../../loopx/control_plane/oar/session_hub.ts";

function runNowDecision(): GoalQuotaDecision {
  return {
    ok: true,
    should_run: true,
    scheduler_hint: { action: "run_now" },
  };
}

function waitDecision(token = "tok-1", limit = 3): GoalQuotaDecision {
  return {
    ok: true,
    should_run: false,
    scheduler_hint: {
      action: "wait",
      reset_policy: { reset_token: token },
      unchanged_poll: {
        limits: { local_scheduler: limit },
        after_limits: { local_scheduler: "stop_tick_loop" },
      },
      cold_path_detail: {
        local_scheduler: {
          recommended_interval_minutes: 3,
          example_progression_minutes: [3, 6, 12],
        },
      },
    },
  };
}

function terminalDecision(): GoalQuotaDecision {
  return {
    ok: true,
    should_run: false,
    effective_action: "terminal_no_followup",
    goal_frontier_projection: {
      terminal_state: {
        schema_version: TERMINAL_STATE_SCHEMA_VERSION,
        kind: "no_followup",
        derived: true,
        source: "validated_goal_closure",
      },
      source_completeness: {
        schema_version: SOURCE_COMPLETENESS_SCHEMA_VERSION,
        user_todos: "valid",
        agent_todos: "valid",
      },
    },
  };
}

test("goal_worker quota helpers preserve exact LoopX admission, backoff, and terminal contracts", () => {
  assert.equal(shouldGoalRunNow(runNowDecision()), true);
  assert.equal(shouldGoalRunNow(waitDecision()), false);
  assert.equal(isGoalTerminalNoFollowup(terminalDecision()), true);
  assert.equal(isGoalTerminalNoFollowup(waitDecision()), false);

  const args = buildGoalQuotaArgs({
    goalId: "goal-1",
    agentId: "agent-a",
    registryPath: "/tmp/reg.json",
    availableCapabilities: ["cap_a", "cap_b"],
  });
  assert.ok(args.includes("--record-host-poll"));
  assert.ok(args.includes("--registry"));
  assert.ok(args.includes("--available-capability"));

  const w1 = computeGoalWaitPlan(waitDecision("t1", 3), { schedulerToken: "", unchangedPolls: 0 });
  assert.equal(w1.stop, false);
  assert.equal(w1.minutes, 3);
  assert.equal(w1.unchangedPolls, 1);

  const w2 = computeGoalWaitPlan(waitDecision("t1", 3), { schedulerToken: "t1", unchangedPolls: 1 });
  assert.equal(w2.stop, false);
  assert.equal(w2.minutes, 6);
  assert.equal(w2.unchangedPolls, 2);

  const w3 = computeGoalWaitPlan(waitDecision("t1", 3), { schedulerToken: "t1", unchangedPolls: 2 });
  assert.equal(w3.stop, true);

  const parsed = parseOarGoalWorkerArgs([
    "--goal-id", "g-9",
    "--directory", "/tmp/work",
    "--runtime", "pi",
    "--max-turns", "50",
    "--force-resume",
  ]);
  assert.equal(parsed.goalId, "g-9");
  assert.equal(parsed.runtimeId, "pi");
  assert.equal(parsed.maxTurns, 50);
  assert.equal(parsed.forceResume, true);
});

test("runOarGoalWorker executes multi-turn quota-gated loop on persistent OarSessionHub and persists 0600 state", async () => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-goal-worker-"));
  const stateDir = path.join(dir, "state");
  const prevAllow = process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME;
  process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME = "1";

  const hub = new OarSessionHub();
  const decisions: GoalQuotaDecision[] = [
    runNowDecision(),
    waitDecision("wait-tok", 4),
    runNowDecision(),
    terminalDecision(),
  ];
  let idx = 0;
  const sleeps: number[] = [];
  const notices: string[] = [];

  try {
    const result = await runOarGoalWorker({
      hub,
      runtimeId: "scripted",
      goalId: "goal-oar-e2e",
      directory: dir,
      taskBody: "Initial private task body",
      stateDir,
      quotaProbe: async () => decisions[Math.min(idx++, decisions.length - 1)]!,
      sleepImpl: async (ms) => {
        sleeps.push(ms);
      },
      onNotice: (notice) => notices.push(notice.kind),
      scriptedTurns: [
        { text: "Turn 1 complete." },
        { text: "Turn 2 complete." },
      ],
    });

    assert.equal(result.kind, "completed");
    assert.equal(result.turns, 2);
    assert.equal(result.lastText, "Turn 2 complete.");
    assert.deepEqual(sleeps, [3 * 60_000]);
    assert.deepEqual(notices, ["completed"]);
    assert.equal(hub.activeSessionCount, 0);

    const store = createGoalWorkerStateStore({ root: stateDir });
    const saved = await store.read("goal-oar-e2e");
    assert.ok(saved);
    assert.equal(saved.turns, 2);
    assert.equal(saved.initialTaskDelivered, true);
    assert.equal(saved.pendingTaskBody, null);
    assert.equal(saved.paused, true);
    assert.equal(saved.pausedReason, "validated_terminal_no_followup");

    if (process.platform !== "win32") {
      const info = await stat(path.join(stateDir, "goal-oar-e2e.json"));
      assert.equal(info.mode & 0o777, 0o600);
    }
  } finally {
    if (prevAllow === undefined) {
      delete process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME;
    } else {
      process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME = prevAllow;
    }
    await hub.disposeAll();
    await rm(dir, { recursive: true, force: true });
  }
});

test("runOarGoalWorker retains unstarted taskBody across pause and enforces turn budget", async () => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-goal-worker-pause-"));
  const stateDir = path.join(dir, "state");
  const prevAllow = process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME;
  process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME = "1";
  const hub = new OarSessionHub();

  try {
    const paused = await runOarGoalWorker({
      hub,
      runtimeId: "scripted",
      goalId: "goal-pause-resume",
      directory: dir,
      taskBody: "Must survive pause",
      stateDir,
      quotaProbe: async () => ({ ok: true, should_run: false, reason: "operator_paused" }),
      sleepImpl: async () => {},
    });
    assert.equal(paused.kind, "paused");
    assert.equal(paused.turns, 0);

    const store = createGoalWorkerStateStore({ root: stateDir });
    const mid = await store.read("goal-pause-resume");
    assert.equal(mid?.pendingTaskBody, "Must survive pause");
    assert.equal(mid?.initialTaskDelivered, false);

    const resumed = await runOarGoalWorker({
      hub,
      runtimeId: "scripted",
      goalId: "goal-pause-resume",
      directory: dir,
      stateDir,
      forceResume: true,
      maxTurns: 1,
      quotaProbe: async () => runNowDecision(),
      sleepImpl: async () => {},
      scriptedTurns: [{ text: "Executed original task." }],
    });
    assert.equal(resumed.kind, "budget_exhausted");
    assert.equal(resumed.turns, 1);
    assert.equal(resumed.lastText, "Executed original task.");
  } finally {
    if (prevAllow === undefined) {
      delete process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME;
    } else {
      process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME = prevAllow;
    }
    await hub.disposeAll();
    await rm(dir, { recursive: true, force: true });
  }
});
