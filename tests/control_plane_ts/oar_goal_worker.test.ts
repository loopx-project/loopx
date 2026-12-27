import assert from "node:assert/strict";
import { mkdtemp, readdir, readFile, rm, stat, writeFile } from "node:fs/promises";
import { createServer, type Socket } from "node:net";
import os from "node:os";
import path from "node:path";
import test, { type TestContext } from "node:test";
import { once } from "node:events";
import { scriptedRuntime } from "@botiverse/oar/testing";
import { projectSchedulerHint } from "../../loopx/control_plane/scheduler/hint.ts";
import { SCHEDULER_QUOTA_IDENTITY_KEYS } from "../../loopx/control_plane/quota/turn_envelope.ts";

import {
  buildGoalQuotaArgs,
  computeGoalWaitPlan,
  consumeGoalQuotaBridgeFromEnv,
  createGoalWorkerStateStore,
  createGoalQuotaProbe,
  createLoopbackQuotaProbe,
  DEFAULT_MAX_DURATION_MS,
  DEFAULT_TURN_TIMEOUT_MS,
  GoalWorkerLeaseLostError,
  isGoalTerminalNoFollowup,
  parseOarGoalWorkerArgs,
  runOarGoalWorker,
  sanitizedStateName,
  shouldGoalRunNow,
  SOURCE_COMPLETENESS_SCHEMA_VERSION,
  TERMINAL_STATE_SCHEMA_VERSION,
  type GoalQuotaDecision,
  type GoalWorkerLock,
  type GoalWorkerStateStore,
} from "../../loopx/control_plane/oar/goal_worker.ts";
import { oarSecretDenyOverlay } from "../../loopx/control_plane/oar/runtime_loader.ts";
import { OarSessionHub } from "../../loopx/control_plane/oar/session_hub.ts";
import { OarSessionSqliteStore } from "../../loopx/control_plane/oar/session_sqlite_store.ts";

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

function terminalDecision(acceptance?: string | null): GoalQuotaDecision {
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
        ...(acceptance === undefined ? {} : { goal_acceptance: acceptance }),
      },
    },
  };
}

test("goal_worker quota helpers preserve exact LoopX admission, backoff, and terminal contracts", () => {
  assert.equal(shouldGoalRunNow(runNowDecision()), true);
  assert.equal(shouldGoalRunNow(waitDecision()), false);
  assert.equal(isGoalTerminalNoFollowup(terminalDecision()), true);
  assert.equal(isGoalTerminalNoFollowup({ ...terminalDecision(), ok: false }), false);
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
    "--discard-uncertain-dispatch",
    "--sessions-db", "/tmp/oar-sessions.sqlite",
  ]);
  assert.equal(parsed.goalId, "g-9");
  assert.equal(parsed.runtimeId, "pi");
  assert.equal(parsed.maxTurns, 50);
  assert.equal(parsed.forceResume, true);
  assert.equal(parsed.discardUncertainDispatch, true);
  assert.equal(parsed.sessionsDbPath, "/tmp/oar-sessions.sqlite");
});

function quietPoll(seconds?: number): GoalQuotaDecision {
  const now = "2026-01-01T00:00:00Z";
  const { hint } = projectSchedulerHint({
    operation: "hint", current_time: now, generated_at: now, include_detail: true,
    payload: { goal_id: "quiet-goal", execution_obligation: { spend_policy: "no_spend" } },
    context: { valid: true, scheduler_owner: "local_scheduler", host_surface: "generic_cli" },
    arbitration: { disposition: "quiet_wait", mode: "quiet_wait", reason_code: "blocked_wait", errors: [],
      ...(seconds === undefined ? {} : { scheduled_recheck_after_seconds: seconds }) },
    identity_json: Object.fromEntries([...SCHEDULER_QUOTA_IDENTITY_KEYS, "recommended_action"].map(key => [key, "null"])),
    scheduler_state: null, timestamps: {}, frontier_deadlines: [],
  });
  return { ok: true, should_run: false, scheduler_hint: hint as GoalQuotaDecision["scheduler_hint"] };
}

test("quiet poll deadlines only shorten backoff and never override stop or reset", () => {
  const decision = quietPoll(150);
  const hint = decision.scheduler_hint!;
  const state = { schedulerToken: hint.reset_policy!.reset_token!, unchangedPolls: 1 };
  for (const [seconds, minutes] of [[90, 1.5], [40, 1], [0, 2.5], [-1, 2.5], [1.1, 2.5], [Infinity, 2.5]]) {
    const cold = { ...hint.cold_path_detail, frontier_recheck: { frontier_recheck_after_seconds: seconds } };
    const bounded = { ...decision, scheduler_hint: { ...hint, cold_path_detail: cold } };
    assert.equal(computeGoalWaitPlan(bounded, state).minutes, minutes);
  }
  assert.equal(computeGoalWaitPlan(quietPoll(7200), state).minutes, 60);
  assert.equal(computeGoalWaitPlan(quietPoll(), { ...state, schedulerToken: "old" }).minutes, 30);
  const stopped = { ...hint, unchanged_poll: { ...hint.unchanged_poll, local_scheduler: "stop" } };
  assert.deepEqual(computeGoalWaitPlan({ ...decision, scheduler_hint: stopped }, { ...state, unchangedPolls: 2 }), { stop: true });
});

test("quiet polls retain backoff across restart and honor earlier quota deadlines without dispatch", async t => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "loopx-quiet-"));
  t.after(() => rm(directory, { recursive: true, force: true }));
  const stateDir = path.join(directory, ".local", "state");
  const delays: number[] = [];
  const options = {
    goalId: "quiet-goal", directory, stateDir, maxCycles: 1,
    sleepImpl: async (ms: number) => { delays.push(ms); },
  };
  for (const decision of [quietPoll(), quietPoll(90)]) {
    const result = await runOarGoalWorker({ ...options, quotaProbe: async () => decision });
    assert.equal(result.kind, "cycle_limit");
    assert.equal(result.turns, 0);
    assert.equal(result.sessionId, null);
  }
  assert.deepEqual(delays, [30 * 60_000, 90_000]);
  const saved = await createGoalWorkerStateStore({ root: stateDir }).read(options.goalId);
  assert.equal(saved?.unchangedPolls, 2);
  assert.deepEqual((await readdir(stateDir, { withFileTypes: true })).filter(entry => entry.isDirectory()), []);
});

test("quiet poll limit asks quota once more before pausing and follows the fresh decision", async t => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "loopx-final-probe-"));
  t.after(() => rm(directory, { recursive: true, force: true }));
  for (const changed of [true, false]) {
    let probes = 0;
    const delays: number[] = [];
    const result = await runOarGoalWorker({
      goalId: "quiet-goal", directory, stateDir: path.join(directory, String(changed)), maxCycles: 5,
      quotaProbe: async () => ++probes === 4 && changed ? terminalDecision() : quietPoll(),
      sleepImpl: async ms => { delays.push(ms); },
    });
    assert.equal(probes, 4);
    assert.deepEqual(delays, [30 * 60_000, 60 * 60_000]);
    assert.equal(result.kind, changed ? "completed" : "paused");
    assert.equal(result.turns, 0);
    assert.equal(result.sessionId, null);
  }
});

test("failed final quota probe backs off without dispatch or false closure", async t => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "loopx-check-error-"));
  t.after(() => rm(directory, { recursive: true, force: true }));
  let probes = 0;
  const delays: number[] = [];
  const result = await runOarGoalWorker({
    goalId: "quiet-goal", directory, stateDir: path.join(directory, "state"), maxCycles: 3,
    quotaProbe: async () => {
      if (++probes === 4) throw new Error("quota unavailable");
      return quietPoll();
    },
    sleepImpl: async ms => { delays.push(ms); },
  });
  assert.equal(result.kind, "cycle_limit");
  assert.equal(result.turns, 0);
  assert.equal(result.sessionId, null);
  assert.deepEqual(delays, [30 * 60_000, 60 * 60_000, 3 * 60_000]);
});

test("goal worker lease admits one concurrent owner and preserves takeover ownership", async t => {
  const root = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-lease-race-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const owners = Array.from({ length: 8 }, (_, index) => `worker-${index}`);
  const stores = owners.map(() => createGoalWorkerStateStore({ root }));
  const attempts = await Promise.all(
    stores.map((store, index) => store.acquireLease("goal-shared", owners[index])),
  );
  const winners = attempts.flatMap((result, index) => result.acquired ? [index] : []);
  assert.equal(winners.length, 1, "only one startup may own the same Goal lease");
  const winner = winners[0]!;
  const loser = (winner + 1) % owners.length;
  await stores[loser]!.releaseLease("goal-shared", owners[loser]);
  await assert.rejects(
    () => stores[loser]!.refreshLease("goal-shared", owners[loser]),
    GoalWorkerLeaseLostError,
  );
  assert.equal((await stores[loser]!.acquireLease("goal-shared", owners[loser])).acquired, false);

  await stores[winner]!.releaseLease("goal-shared", owners[winner]);
  assert.equal((await stores[loser]!.acquireLease("goal-shared", owners[loser])).acquired, true);
  await stores[winner]!.releaseLease("goal-shared", owners[winner]);
  const lock = JSON.parse(await readFile(path.join(root, `${sanitizedStateName("goal-shared")}.lock.json`), "utf8"));
  assert.equal(lock.ownerId, owners[loser], "the old owner cannot delete its successor's lease");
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
    quietPoll(),
    quietPoll(),
    quietPoll(),
    // Fresh admission on the requested final probe may deliver exactly one Turn.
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
    assert.deepEqual(sleeps, [3 * 60_000, 30 * 60_000, 60 * 60_000]);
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
      const info = await stat(path.join(stateDir, `${sanitizedStateName("goal-oar-e2e")}.json`));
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

    // A second CLI process reports the runtime that owns this Goal's lease.
    assert.equal((await store.acquireLease("goal-pause-resume", "active-owner")).acquired, true);
    const busy = await runOarGoalWorker({ hub, goalId: "goal-pause-resume", directory: dir, stateDir });
    assert.equal(busy.kind, "lease_held");
    assert.equal(busy.runtimeId, "scripted");
    await store.releaseLease("goal-pause-resume", "active-owner");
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

test("dispatch backoff survives restart independently of quota probes and preserves the initial task", async t => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-goal-worker-reject-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const stateDir = path.join(dir, "state");
  const store = createGoalWorkerStateStore({ root: stateDir });
  const goalId = "goal-reject-preserve";
  const body = "Initial private task body";
  const sleeps: number[] = [];
  const notices: string[] = [];
  const sentInputs: string[] = [];
  const hub = {
    async openSession() {
      return { session_key: "sk-reject", native_session_id: "native-reject-1" };
    },
    async sendPrompt({ input }: { input: string }) {
      sentInputs.push(input);
      if (sentInputs.length === 2) return { kind: "ended", outcome: { kind: "failed", failure: "busy" } };
      if (sentInputs.length <= 3) return { kind: "rejected", code: "busy", reason: "runtime busy" };
      return { kind: "ended", outcome: { kind: "completed" }, text: "Delivered cleanly" };
    },
    async closeSession() { return { closed: true }; },
  } as unknown as OarSessionHub;
  let polls = 0;
  const options = {
    hub, runtimeId: "scripted", goalId, directory: dir, stateDir,
    quotaProbe: async () => {
      if (++polls === 2) throw new Error("quota temporarily unavailable");
      return runNowDecision();
    },
    sleepImpl: async (ms: number) => {
      sleeps.push(ms / 60_000);
      if (sleeps.length === 1) throw new Error("restart during backoff");
    },
    onNotice: ({ kind }: { kind: string }) => notices.push(kind),
  } as const;
  await assert.rejects(runOarGoalWorker({ ...options, taskBody: body }), /restart during backoff/);
  const failed = await runOarGoalWorker(options);
  assert.equal(failed.kind, "error");
  assert.equal(failed.reason, "prompt_rejected:busy");
  assert.equal(failed.turns, 0);
  assert.deepEqual(sentInputs, [body, body, body]);
  assert.deepEqual(notices, ["dispatch_rejected", "turn_failed", "dispatch_rejected"]);
  assert.deepEqual(sleeps, [3, 3, 6], "dispatch, independent probe, second dispatch");
  const mid = await store.read(goalId);
  assert.ok(mid);
  assert.equal(mid.turns, 0);
  assert.equal(mid.initialTaskDelivered, false);
  assert.equal(mid.pendingTaskBody, body);
  assert.equal(mid.inFlightDispatch, null);
  assert.equal(mid.paused, true);
  assert.equal(mid.pausedReason, "prompt_rejected:busy");
  assert.equal(mid.dispatchRejectionCount, 3);
  assert.equal(mid.probeRetryCount, 0);

  const recovered = await runOarGoalWorker({ ...options, forceResume: true, maxTurns: 1 });
  assert.equal(recovered.kind, "budget_exhausted");
  assert.equal(recovered.turns, 1);
  assert.equal(recovered.lastText, "Delivered cleanly");
  assert.deepEqual(sentInputs, [body, body, body, body]);
  const after = await store.read(goalId);
  assert.equal(after?.initialTaskDelivered, true);
  assert.equal(after?.pendingTaskBody, null);
  assert.equal(after?.turns, 1);
  assert.equal(after?.dispatchRejectionCount, 0);
});

test("native failures cap dispatch backoff and a completed turn resets it", async t => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-native-retries-"));
  const inputs: string[] = [];
  const sleeps: number[] = [];
  const runtime = scriptedRuntime({
    turn({ input, say }) {
      inputs.push(input);
      if (inputs.length !== 7) throw new Error("temporary failure");
      say("completed once");
    },
  });
  const hub = new OarSessionHub({ runtimeResolver: async () => runtime });
  t.after(async () => { await hub.disposeAll(); await rm(dir, { recursive: true, force: true }); });
  const result = await runOarGoalWorker({
    hub, runtimeId: "scripted", goalId: "native-retries", directory: dir, stateDir: dir,
    taskBody: "Retry this task", maxDispatchRejections: 7,
    quotaProbe: async () => inputs.length < 8 ? runNowDecision() : terminalDecision(),
    sleepImpl: async ms => { sleeps.push(ms / 60_000); },
  });
  assert.equal(result.kind, "completed");
  assert.equal(result.turns, 1);
  assert.equal(inputs.length, 8);
  assert.deepEqual(inputs.slice(0, 7), Array(7).fill("Retry this task"));
  assert.notEqual(inputs[7], "Retry this task");
  assert.deepEqual(sleeps, [3, 6, 12, 24, 30, 30, 3]);
});

test("goal worker reopens a lost session and pauses after native input handling", async () => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-goal-worker-handled-"));
  const opened: Array<string | undefined> = [];
  const closed: string[] = [];
  let dispatches = 0;
  const hub = {
    async openSession({ resume }: { resume?: string }) {
      opened.push(resume);
      return { session_key: `key-${opened.length}`, native_session_id: "native-id" };
    },
    async sendPrompt() {
      dispatches++;
      if (dispatches === 1) return { kind: "rejected", code: "session_not_found" };
      if (dispatches === 2) return { kind: "handled" };
      throw new Error("The runtime already handled this input");
    },
    async closeSession(key: string) { closed.push(key); },
  } as unknown as OarSessionHub;
  try {
    const result = await runOarGoalWorker({
      hub, runtimeId: "scripted", goalId: "goal-native-handled", directory: dir,
      stateDir: dir, taskBody: "Run a native command", quotaProbe: async () => runNowDecision(),
      sleepImpl: async () => {},
    });
    assert.deepEqual(opened, [undefined, "native-id"]);
    assert.deepEqual(closed, ["key-1", "key-2"]);
    assert.equal(result.kind, "paused");
    assert.equal(result.turns, 0);
    assert.equal(result.reason, "prompt_handled_without_turn");
    assert.equal(dispatches, 2);
    const saved = await createGoalWorkerStateStore({ root: dir }).read("goal-native-handled");
    assert.equal(saved?.pendingTaskBody, null);
    assert.equal(saved?.initialTaskDelivered, true);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test("runOarGoalWorker persists native session and inFlightDispatch before waiting and reconciles on restart", async () => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-goal-worker-reconcile-"));
  const stateDir = path.join(dir, "state");
  const store = createGoalWorkerStateStore({ root: stateDir });

  try {
    // Case A: transport crash leaves uncertain execution -> restart resumes native session and pauses fail-closed.
    const openCallsA: Record<string, unknown>[] = [];
    let sendCallsA = 0;
    let inFlightInputA = "";
    const crashingHubA = {
      async openSession(params: Record<string, unknown>) {
        openCallsA.push(params);
        return { session_key: "sk-a", native_session_id: "native-sess-a" };
      },
      async sendPrompt(params: {inputId: string}) {
        inFlightInputA = params.inputId;
        sendCallsA += 1;
        throw new Error("transport lost mid-turn");
      },
      readRecords() {
        return {
          native_session_id: "native-sess-a",
          last_seq: 3,
          records: [
            { seq: 1, sessionId: "native-sess-a", agentPath: [], kind: "request", direction: "toRuntime",
              id: "req-a", body: { kind: "prompt", input: "work", inputId: inFlightInputA } },
            { seq: 2, sessionId: "child-session", agentPath: [], kind: "frame",
              body: { events: [{ kind: "turn_ended", outcome: { kind: "completed" } }] } },
            { seq: 3, sessionId: "native-sess-a", agentPath: ["child-agent"], kind: "frame",
              body: { events: [{ kind: "turn_ended", outcome: { kind: "completed" } }] } },
          ],
        };
      },
      async abortTurn() {
        return { outcome: { kind: "accepted" } };
      },
      async closeSession() {
        return { closed: true };
      },
      async disposeAll() {
        return 0;
      },
    } as unknown as OarSessionHub;

    await assert.rejects(
      () =>
        runOarGoalWorker({
          hub: crashingHubA,
          runtimeId: "scripted",
          goalId: "goal-reconcile-uncertain",
          directory: dir,
          taskBody: "Do not double submit",
          stateDir,
          quotaProbe: async () => runNowDecision(),
          sleepImpl: async () => {},
        }),
      /transport lost mid-turn/,
    );

    const savedAfterCrashA = await store.read("goal-reconcile-uncertain");
    assert.ok(savedAfterCrashA);
    assert.equal(savedAfterCrashA.nativeSessionId, "native-sess-a");
    assert.ok(savedAfterCrashA.inFlightDispatch);
    assert.equal(savedAfterCrashA.inFlightDispatch.isInitialTask, true);
    assert.equal(savedAfterCrashA.turns, 0);
    assert.equal(savedAfterCrashA.initialTaskDelivered, false);

    sendCallsA = 0;
    const pausedRestart = await runOarGoalWorker({
      hub: crashingHubA,
      runtimeId: "scripted",
      goalId: "goal-reconcile-uncertain",
      directory: dir,
      stateDir,
      quotaProbe: async () => runNowDecision(),
      sleepImpl: async () => {},
    });
    assert.equal(pausedRestart.kind, "paused");
    assert.equal(pausedRestart.reason, "inflight_dispatch_reconciliation_required");
    assert.equal(pausedRestart.turns, 0);
    assert.equal(sendCallsA, 0, "restart must not blindly resubmit uncertain in-flight prompt");
    assert.equal(openCallsA[1]?.resume, "native-sess-a");

    // Case B: resumed session records prove the in-flight inputId completed -> reconcile without resubmitting.
    let capturedInputId = "";
    const openCallsB: Record<string, unknown>[] = [];
    let sendCallsB = 0;
    let shouldCrashB = true;
    const hubB = {
      async openSession(params: Record<string, unknown>) {
        openCallsB.push(params);
        return { session_key: "sk-b", native_session_id: "native-sess-b" };
      },
      async sendPrompt(params: { inputId?: string }) {
        sendCallsB += 1;
        capturedInputId = String(params.inputId ?? "");
        if (shouldCrashB) {
          throw new Error("socket closed after server accepted");
        }
        return { kind: "ended", outcome: { kind: "completed" }, text: "unexpected" };
      },
      readRecords() {
        return {
          native_session_id: "native-sess-b",
          last_seq: 2,
          records: [
            { seq: 1, sessionId: "native-sess-b", agentPath: [], kind: "request", direction: "toRuntime",
              id: "req-1", body: { kind: "prompt", input: "work", inputId: capturedInputId } },
            {
              seq: 2, sessionId: "native-sess-b", agentPath: [], kind: "frame",
              body: { events: [{ kind: "turn_ended", outcome: { kind: "completed" } }] },
            },
          ],
        };
      },
      async abortTurn() {
        return { outcome: { kind: "accepted" } };
      },
      async closeSession() {
        return { closed: true };
      },
      async disposeAll() {
        return 0;
      },
    } as unknown as OarSessionHub;

    await assert.rejects(
      () =>
        runOarGoalWorker({
          hub: hubB,
          runtimeId: "scripted",
          goalId: "goal-reconcile-completed",
          directory: dir,
          taskBody: "Initial task executed before crash",
          stateDir,
          quotaProbe: async () => runNowDecision(),
          sleepImpl: async () => {},
        }),
      /socket closed after server accepted/,
    );
    assert.ok(capturedInputId);

    // Pre-archive checkpoints have a native ID but no saved stream key.
    const oldCheckpoint = await store.read("goal-reconcile-completed");
    assert.ok(oldCheckpoint?.inFlightDispatch);
    const { sessionKey: _oldStreamKey, ...legacyDispatch } = oldCheckpoint.inFlightDispatch;
    await store.write(oldCheckpoint.goalId, { ...oldCheckpoint, inFlightDispatch: legacyDispatch });
    shouldCrashB = false;
    sendCallsB = 0;
    const decisionsB = [runNowDecision(), terminalDecision()];
    let idxB = 0;
    const noticesB: string[] = [];
    const reconciled = await runOarGoalWorker({
      hub: hubB,
      runtimeId: "scripted",
      goalId: "goal-reconcile-completed",
      directory: dir,
      stateDir,
      quotaProbe: async () => decisionsB[Math.min(idxB++, decisionsB.length - 1)]!,
      sleepImpl: async () => {},
      onNotice: (notice) => noticesB.push(notice.kind),
    });

    assert.equal(reconciled.kind, "completed");
    assert.equal(reconciled.turns, 1);
    assert.equal(sendCallsB, 0, "completed in-flight turn must not be re-dispatched");
    assert.equal(openCallsB[1]?.resume, "native-sess-b");
    assert.ok(noticesB.includes("dispatch_reconciled"));

    const finalB = await store.read("goal-reconcile-completed");
    assert.equal(finalB?.turns, 1);
    assert.equal(finalB?.initialTaskDelivered, true);
    assert.equal(finalB?.pendingTaskBody, null);
    assert.equal(finalB?.inFlightDispatch, null);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test("in-process goal reconciliation reads terminal evidence beyond an oversized native record", async (t) => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-large-reconciliation-"));
  const runtime = scriptedRuntime({ turn: turn => { turn.say("x".repeat(16 * 1024 * 1024)); } });
  const hub = new OarSessionHub({ runtimeResolver: async () => runtime });
  t.after(async () => { await hub.disposeAll(); await rm(dir, { recursive: true, force: true }); });
  const send = hub.sendPrompt.bind(hub);
  const dispatch = t.mock.method(hub, "sendPrompt", async (params: Parameters<typeof send>[0]) => {
    await send(params);
    return { kind: "interrupted", outcome: { kind: "interrupted" } };
  });
  let decisions = 0;
  const result = await runOarGoalWorker({ hub, runtimeId: "scripted", goalId: "large-reconciliation",
    directory: dir, stateDir: dir, taskBody: "report the result",
    quotaProbe: async () => ++decisions === 1 ? runNowDecision() : terminalDecision() });
  assert.equal(result.kind, "completed");
  assert.equal(result.turns, 1);
  assert.equal(dispatch.mock.callCount(), 1);
});

test("quota waits and probe retries release the Goal lease at the duration deadline", async (t) => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-goal-deadline-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  for (const goalId of ["quota-wait", "probe-retry"]) {
    let now = 1_000;
    let probes = 0;
    const delays: number[] = [];
    const store = createGoalWorkerStateStore({ root: dir, now: () => now });
    const result = await runOarGoalWorker({
      goalId, directory: dir, stateStore: store, now: () => now, maxDurationMs: 60_000,
      quotaProbe: async () => {
        probes++;
        now += 20_000;
        if (goalId === "probe-retry") throw new Error("quota probe unavailable");
        return waitDecision();
      },
      sleepImpl: async (ms) => { delays.push(ms); now += ms; },
    });
    assert.deepEqual(delays, [40_000], goalId);
    assert.equal(probes, 1);
    assert.equal(result.reason, "duration_budget_exhausted");
    assert.equal((await store.read(goalId))?.pausedReason, result.reason);
    assert.equal((await store.acquireLease(goalId, "successor")).acquired, true);
  }
});

test("a quota result arriving at the Goal deadline cannot mark it completed or schedule a retry", async (t) => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-goal-late-probe-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  for (const goalId of ["late-terminal", "late-failure"]) {
    let now = 0;
    const store = createGoalWorkerStateStore({ root: dir, now: () => now });
    const result = await runOarGoalWorker({
      goalId, directory: dir, stateStore: store, now: () => now, maxDurationMs: 60_000,
      quotaProbe: async () => {
        now += 60_000;
        if (goalId === "late-failure") throw new Error("probe failed after its deadline");
        return terminalDecision();
      },
    });
    assert.equal(result.reason, "duration_budget_exhausted");
    const saved = await store.read(goalId);
    assert.equal(saved?.pausedReason, result.reason);
    assert.equal(saved?.probeRetryCount, 0);
    assert.equal((await store.acquireLease(goalId, "successor")).acquired, true);
  }
});

test("a contradictory terminal decision keeps the worker waiting for validated acceptance", async t => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "loopx-acceptance-"));
  t.after(() => rm(directory, { recursive: true, force: true }));
  const store = createGoalWorkerStateStore({ root: directory });
  const goalId = "pending-acceptance";
  const options = { goalId, directory, stateStore: store, maxCycles: 2 };
  const paused = await runOarGoalWorker({
    ...options,
    quotaProbe: async () => terminalDecision(null),
  });
  assert.equal(paused.kind, "paused");
  assert.equal((await store.read(goalId))?.pausedReason, "quota_stop");

  const delays: number[] = [];
  const result = await runOarGoalWorker({
    ...options, goalId: "wait-acceptance",
    quotaProbe: async () => delays.length
      ? terminalDecision("accepted")
      : { ...terminalDecision("unverified"), scheduler_hint: waitDecision().scheduler_hint },
    sleepImpl: async ms => { delays.push(ms); },
  });
  assert.deepEqual(delays, [180_000]);
  assert.equal(result.kind, "completed");
  assert.equal(result.turns, 0);
  assert.equal((await store.read("wait-acceptance"))?.nativeSessionId, null);
});

test("native quota ignores incomplete deliveries and backs off until a fresh decision", {
  skip: process.platform === "win32", timeout: 15_000,
}, async t => {
  const directory = await mkdtemp(path.join(os.tmpdir(), "loopx-quota-exit-"));
  t.after(() => rm(directory, { recursive: true, force: true }));
  const bin = path.join(directory, "quota.cjs");
  const store = createGoalWorkerStateStore({ root: directory });
  const goalId = "interrupted-poll";
  const delays: number[] = [];
  const options = {
    goalId, directory, stateStore: store, maxCycles: 1,
    quotaProbe: createGoalQuotaProbe({ bin }),
    sleepImpl: async (ms: number) => { delays.push(ms); },
  };
  const script = async (payload: GoalQuotaDecision | null, finish: string) => {
    await writeFile(bin, [
      "#!/usr/bin/env node",
      'const fs = require("node:fs");',
      'fs.appendFileSync("polls", process.argv.includes("--record-host-poll") ? "1" : "0");',
      payload && `fs.writeSync(1, JSON.stringify(${JSON.stringify(payload)}));`,
      finish,
    ].join("\n"), { mode: 0o700 });
  };

  // Output may already look complete when the process dies or exceeds the transport limit.
  await script(terminalDecision(), 'process.kill(process.pid, "SIGKILL");');
  const first = await runOarGoalWorker(options);
  assert.equal(first.kind, "cycle_limit");
  const state = (await store.read(goalId))!;
  assert.equal(state.paused, false);
  assert.equal(state.probeRetryCount, 1);
  assert.equal(state.nativeSessionId, null);
  assert.equal(state.turns, 0);

  await script(null, "");
  assert.equal((await runOarGoalWorker(options)).kind, "cycle_limit");
  assert.equal((await store.read(goalId))?.probeRetryCount, 2);
  assert.deepEqual(delays, [180_000, 360_000]);

  await script(runNowDecision(), 'process.stderr.write("x".repeat(5 * 1024 * 1024));');
  await assert.rejects(options.quotaProbe(state, { directory }), { code: "ERR_CHILD_PROCESS_STDIO_MAXBUFFER" });
  await script(runNowDecision(), "process.exitCode = 1;");
  await assert.rejects(options.quotaProbe(state, { directory }), { code: 1 });

  const denial = { ok: false, should_run: false, reason: "blocked" };
  await script(denial, "process.exitCode = 1;");
  assert.deepEqual(await options.quotaProbe(state, { directory }), denial);
  await script(terminalDecision(), "");
  const fresh = await runOarGoalWorker(options);
  assert.equal(fresh.kind, "completed");
  assert.equal(fresh.turns, 0);
  assert.equal((await store.read(goalId))?.probeRetryCount, 0);
  assert.equal(await readFile(path.join(directory, "polls"), "utf8"), "111111", "one recorded poll per invocation");
});

test("cancelling the native quota probe reaps a child that ignores SIGTERM", {
  skip: process.platform === "win32", timeout: 10_000,
}, async (t) => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-goal-probe-process-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const bin = path.join(dir, "quota-probe");
  const pidFile = path.join(dir, "started");
  const finished = path.join(dir, "finished");
  await writeFile(bin, [
    "#!/usr/bin/env node", 'const fs = process.getBuiltinModule("node:fs");',
    'process.on("SIGTERM", () => {});', `fs.writeFileSync(${JSON.stringify(pidFile)}, String(process.pid));`,
    `setTimeout(() => fs.writeFileSync(${JSON.stringify(finished)}, "late"), 2500);`,
  ].join("\n"), { mode: 0o700 });
  const probe = createGoalQuotaProbe({ bin });
  let pid = 0;
  let outcome: unknown;
  const result = await runOarGoalWorker({
    goalId: "native-probe", directory: dir, stateDir: dir,
    quotaProbe: async (state, options) => {
      const controller = new AbortController();
      const execution = probe(state, { ...options, signal: controller.signal }).catch((error: unknown) => error);
      try {
        pid = await t.waitFor(async () => {
          const value = Number(await readFile(pidFile, "utf8"));
          assert.ok(Number.isInteger(value) && value > 0);
          return value;
        }, { timeout: 5_000 });
      } finally {
        controller.abort();
        outcome = await execution;
      }
      return terminalDecision();
    },
    maxCycles: 1, sleepImpl: async () => {},
  });
  // Worker retries catch probe exceptions, so assert the child outcome outside the callback.
  assert.ok(pid > 0, "native probe never announced its pid");
  assert.ok(outcome instanceof Error && outcome.name === "AbortError");
  assert.throws(() => process.kill(pid, 0), { code: "ESRCH" });
  await assert.rejects(stat(finished), { code: "ENOENT" });
  assert.equal(result.reason, "validated_terminal_no_followup");
});

test("a stalled quota probe is cancelled on deadline or loss of lease", { timeout: 5_000 }, async (t) => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-goal-cancel-probe-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  // Give the probe its full budget regardless of startup I/O. Its timer and lease heartbeat stay real.
  const startedAt = Date.now();
  const now = () => startedAt;
  for (const goalId of ["deadline", "takeover"]) {
    const store = createGoalWorkerStateStore({ root: dir, now });
    let signal: AbortSignal | undefined;
    const result = await runOarGoalWorker({
      goalId, directory: dir, now, maxDurationMs: goalId === "deadline" ? 150 : 2_000,
      leaseHeartbeatIntervalMs: 15,
      stateStore: {
        ...store,
        async refreshLease(id, owner) {
          if (signal && goalId === "takeover") throw new Error("lease lost during probe");
          await store.refreshLease(id, owner);
        },
      },
      quotaProbe: (_state, options) => {
        signal = options.signal;
        return new Promise<GoalQuotaDecision>(() => {});
      },
    });
    assert.equal(signal?.aborted, true);
    const saved = await store.read(goalId);
    if (goalId === "deadline") {
      assert.equal(result.reason, "duration_budget_exhausted");
      assert.equal(saved?.pausedReason, result.reason);
      assert.equal((await store.acquireLease(goalId, "successor")).acquired, true);
    } else {
      assert.equal(result.kind, "lease_held");
      assert.equal(saved?.paused, false);
    }
  }
});

test("runOarGoalWorker refreshes lease during prompts and waits and aborts immediately when lease is lost", { timeout: 10_000 }, async (t) => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-goal-worker-lease-"));
  const stateDir = path.join(dir, "state");

  try {
    // Part 1: Heartbeat advances continuously during both a long prompt and a wait sleep.
    const baseStore = createGoalWorkerStateStore({ root: stateDir });
    let phase: "idle" | "prompt" | "sleep" = "idle";
    let refreshesDuringPrompt = 0;
    let refreshesDuringSleep = 0;
    const instrumentedStore: GoalWorkerStateStore = {
      read: (id) => baseStore.read(id),
      write: (id, state) => baseStore.write(id, state),
      acquireLease: (id, ownerId) => baseStore.acquireLease(id, ownerId),
      releaseLease: (id, ownerId) => baseStore.releaseLease(id, ownerId),
      refreshLease: async (id, ownerId) => {
        const startedDuring = phase;
        await baseStore.refreshLease(id, ownerId);
        if (startedDuring === "prompt" && phase === "prompt") refreshesDuringPrompt += 1;
        if (startedDuring === "sleep" && phase === "sleep") refreshesDuringSleep += 1;
      },
    };

    const decisions = [runNowDecision(), waitDecision("lease-wait", 4), terminalDecision()];
    let idx = 0;
    const longPromptHub = {
      async openSession() {
        return { session_key: "sk-hb", native_session_id: "native-hb" };
      },
      async sendPrompt() {
        phase = "prompt";
        await t.waitFor(() => assert.ok(refreshesDuringPrompt >= 2), { timeout: 5_000 });
        phase = "idle";
        return { kind: "ended", outcome: { kind: "completed" }, text: "ok" };
      },
      readRecords() {
        return { records: [] };
      },
      async abortTurn() {
        return { outcome: { kind: "accepted" } };
      },
      async closeSession() {
        return { closed: true };
      },
      async disposeAll() {
        return 0;
      },
    } as unknown as OarSessionHub;

    const completed = await runOarGoalWorker({
      hub: longPromptHub,
      runtimeId: "scripted",
      goalId: "goal-heartbeat-alive",
      directory: dir,
      taskBody: "Keep heartbeat fresh",
      stateDir,
      stateStore: instrumentedStore,
      leaseHeartbeatIntervalMs: 20,
      quotaProbe: async () => decisions[Math.min(idx++, decisions.length - 1)]!,
      sleepImpl: async () => {
        phase = "sleep";
        await t.waitFor(() => assert.ok(refreshesDuringSleep >= 2), { timeout: 5_000 });
        phase = "idle";
      },
    });
    assert.equal(completed.kind, "completed");
    assert.ok(refreshesDuringPrompt >= 2, `expected >=2 prompt heartbeats, got ${refreshesDuringPrompt}`);
    assert.ok(refreshesDuringSleep >= 2, `expected >=2 sleep heartbeats, got ${refreshesDuringSleep}`);

    // Part 2: Another worker steals the lock mid-prompt -> abort active turn, stop promptly,
    // and never delete the new owner's lock or commit stale state.
    const lockPath = path.join(stateDir, `${sanitizedStateName("goal-heartbeat-stolen")}.lock.json`);
    let abortCalled = 0;
    let releasePrompt!: () => void;
    const promptBlocked = new Promise<void>((resolve) => {
      releasePrompt = resolve;
    });

    // Simulate the successor observing an expired lease. Both owners use the
    // real store's mutation lock, so an in-flight refresh cannot undo takeover.
    const originalStore = createGoalWorkerStateStore({ root: stateDir, now: () => 1_000 });
    const successorStore = createGoalWorkerStateStore({ root: stateDir, now: () => 2_001, staleMs: 1_000 });
    const stealHub = {
      async openSession() {
        return { session_key: "sk-steal", native_session_id: "native-steal" };
      },
      async sendPrompt() {
        const takeover = await successorStore.acquireLease("goal-heartbeat-stolen", "new-owner-worker");
        assert.equal(takeover.acquired, true);
        await promptBlocked;
        return { kind: "ended", outcome: { kind: "completed" }, text: "too late" };
      },
      readRecords() {
        return { records: [] };
      },
      async abortTurn() {
        abortCalled += 1;
        releasePrompt();
        return { outcome: { kind: "accepted" } };
      },
      async closeSession() {
        return { closed: true };
      },
      async disposeAll() {
        return 0;
      },
    } as unknown as OarSessionHub;

    const startedAt = Date.now();
    const notices: string[] = [];
    const lost = await runOarGoalWorker({
      hub: stealHub,
      runtimeId: "scripted",
      goalId: "goal-heartbeat-stolen",
      directory: dir,
      taskBody: "Abort on takeover",
      stateDir,
      stateStore: originalStore,
      leaseHeartbeatIntervalMs: 20,
      quotaProbe: async () => runNowDecision(),
      sleepImpl: async () => {},
      onNotice: (notice) => notices.push(notice.kind),
    });
    const elapsedMs = Date.now() - startedAt;

    assert.equal(lost.kind, "lease_held");
    assert.equal(lost.reason, "worker_lease_lost");
    assert.equal(lost.turns, 0);
    assert.ok(abortCalled >= 1, "active prompt must be aborted immediately on lease loss");
    assert.ok(elapsedMs < 2_000, `expected prompt stop on lease loss, took ${elapsedMs}ms`);
    assert.ok(notices.includes("lease_lost"));

    const lockAfter = JSON.parse(await readFile(lockPath, "utf8")) as GoalWorkerLock;
    assert.equal(lockAfter.ownerId, "new-owner-worker", "lost worker must not delete takeover lock");

    // Verify refreshLease directly throws GoalWorkerLeaseLostError for wrong owner.
    await assert.rejects(
      () => baseStore.refreshLease("goal-heartbeat-stolen", "old-owner-worker"),
      GoalWorkerLeaseLostError,
    );
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test("distinct legal Goal IDs build.v1 and build_v1 never collide on state, lease, or force-resume", async (t) => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-goal-collision-"));
  const stateDir = path.join(dir, "state");
  t.after(() => rm(dir, { recursive: true, force: true }));

  assert.notEqual(sanitizedStateName("build.v1"), sanitizedStateName("build_v1"));

  const probedGoals: string[] = [];
  const promptsByGoal: Record<string, string[]> = {};
  const makeHub = (nativeId: string) =>
    ({
      async openSession() {
        return { session_key: `sk-${nativeId}`, native_session_id: nativeId };
      },
      async sendPrompt(params: { input: string }) {
        (promptsByGoal[nativeId] ??= []).push(params.input);
        return { kind: "ended", outcome: { kind: "completed" }, text: `done:${nativeId}` };
      },
      readRecords() {
        return { records: [] };
      },
      async closeSession() {
        return { closed: true };
      },
      async disposeAll() {
        return 0;
      },
    }) as unknown as OarSessionHub;

  let firstTurn = 0;
  const res1 = await runOarGoalWorker({
    hub: makeHub("native-dot"),
    runtimeId: "scripted",
    goalId: "build.v1",
    directory: dir,
    taskBody: "Task for build.v1",
    stateDir,
    quotaProbe: async (state) => {
      probedGoals.push(state.goalId);
      return firstTurn++ === 0 ? runNowDecision() : terminalDecision();
    },
    sleepImpl: async () => {},
  });
  assert.equal(res1.kind, "completed");
  assert.equal(res1.goalId, "build.v1");
  assert.equal(res1.sessionId, "native-dot");

  let secondTurn = 0;
  const res2 = await runOarGoalWorker({
    hub: makeHub("native-underscore"),
    runtimeId: "scripted",
    goalId: "build_v1",
    directory: dir,
    taskBody: "Task for build_v1",
    stateDir,
    forceResume: true,
    quotaProbe: async (state) => {
      probedGoals.push(state.goalId);
      return secondTurn++ === 0 ? runNowDecision() : terminalDecision();
    },
    sleepImpl: async () => {},
  });
  assert.equal(res2.kind, "completed");
  assert.equal(res2.goalId, "build_v1");
  assert.equal(res2.sessionId, "native-underscore");
  assert.deepEqual(probedGoals, ["build.v1", "build.v1", "build_v1", "build_v1"]);
  assert.deepEqual(promptsByGoal["native-dot"], ["Task for build.v1"]);
  assert.deepEqual(promptsByGoal["native-underscore"], ["Task for build_v1"]);
});

test("runOarGoalWorker settles outer interrupted + inner completed without re-dispatching, and preserves inFlightDispatch when uncertain", async (t) => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-goal-interrupted-"));
  const stateDir = path.join(dir, "state");
  t.after(() => rm(dir, { recursive: true, force: true }));

  // Case 1: outer kind="interrupted" with inner outcome.kind="completed"
  const sentInputs: { input: string; inputId?: string; timeoutMs?: number }[] = [];
  const racingHub = {
    async openSession() {
      return { session_key: "sk-race", native_session_id: "native-race" };
    },
    async sendPrompt(params: { input: string; inputId?: string; timeoutMs?: number }) {
      sentInputs.push(params);
      return {
        kind: "interrupted",
        interrupted_by: "timeout",
        outcome: { kind: "completed" },
        text: "completed just as timeout fired",
      };
    },
    readRecords() {
      return { records: [] };
    },
    async closeSession() {
      return { closed: true };
    },
    async disposeAll() {
      return 0;
    },
  } as unknown as OarSessionHub;

  let cycle = 0;
  const completedRes = await runOarGoalWorker({
    hub: racingHub,
    runtimeId: "scripted",
    goalId: "goal-race-complete",
    directory: dir,
    taskBody: "Deliver initial task once",
    stateDir,
    maxDurationMs: 60_000,
    quotaProbe: async () => (cycle++ === 0 ? runNowDecision() : terminalDecision()),
    sleepImpl: async () => {},
  });
  assert.equal(completedRes.kind, "completed");
  assert.equal(completedRes.turns, 1);
  assert.equal(sentInputs.length, 1, "completed turn must never be re-dispatched");
  assert.equal(sentInputs[0]?.input, "Deliver initial task once");
  assert.ok(
    typeof sentInputs[0]?.timeoutMs === "number" && sentInputs[0].timeoutMs <= 60_000,
    `turn timeout must be clamped to remaining 60s duration budget, got ${String(sentInputs[0]?.timeoutMs)}`,
  );

  // Case 2: outer kind="interrupted" with non-completed outcome and no not_executed record ->
  // must pause and preserve inFlightDispatch instead of re-dispatching with a second inputId.
  const uncertainInputs: { inputId?: string }[] = [];
  const uncertainHub = {
    async openSession() {
      return { session_key: "sk-uncertain", native_session_id: "native-uncertain" };
    },
    async sendPrompt(params: { inputId?: string }) {
      uncertainInputs.push(params);
      return {
        kind: "interrupted",
        interrupted_by: "timeout",
        outcome: { kind: "aborted" },
        text: "",
      };
    },
    readRecords() {
      return { records: [] };
    },
    async closeSession() {
      return { closed: true };
    },
    async disposeAll() {
      return 0;
    },
  } as unknown as OarSessionHub;

  const pausedRes = await runOarGoalWorker({
    hub: uncertainHub,
    runtimeId: "scripted",
    goalId: "goal-uncertain-interrupt",
    directory: dir,
    taskBody: "Do not duplicate me",
    stateDir,
    quotaProbe: async () => runNowDecision(),
    sleepImpl: async () => {},
  });
  assert.equal(pausedRes.kind, "paused");
  assert.equal(pausedRes.reason, "inflight_dispatch_reconciliation_required");
  assert.equal(uncertainInputs.length, 1);
  const store = createGoalWorkerStateStore({ root: stateDir });
  const persisted = await store.read("goal-uncertain-interrupt");
  assert.ok(persisted?.inFlightDispatch);
  assert.equal(persisted?.inFlightDispatch?.inputId, uncertainInputs[0]?.inputId);
});

test("durable OAR archive reconciles completed, rejected, and unknown dispatches across restarts without --force-resume replay", async (t) => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-durable-reconcile-"));
  t.after(() => rm(dir, { recursive: true, force: true }));

  // 1. Completed in durable archive + lost receipt:
  //    - Restart without archive stays paused (0 new dispatches).
  //    - --force-resume without archive STILL stays paused and preserves original inputId/sessionKey (0 new dispatches).
  //    - Restart with durable archive (--force-resume) settles original inputId with 0 new dispatches.
  {
    const stateDir = path.join(dir, "completed-state");
    const dbPath = path.join(dir, "completed-archive", "sessions.sqlite");
    const nativeExecutions: string[] = [];
    const runtime = scriptedRuntime({
      id: "scripted",
      turn: (turn) => {
        nativeExecutions.push(turn.input);
        turn.say("Completed once natively.");
      },
    });
    const store1 = new OarSessionSqliteStore(dbPath);
    const hub1 = new OarSessionHub({ runtimeResolver: async () => runtime, sessionStore: store1 });
    const origSend = hub1.sendPrompt.bind(hub1);
    t.mock.method(hub1, "sendPrompt", async (params: Parameters<typeof origSend>[0]) => {
      await origSend(params);
      throw new Error("receipt lost after native turn completed");
    });

    await assert.rejects(
      () =>
        runOarGoalWorker({
          hub: hub1,
          runtimeId: "scripted",
          goalId: "goal-durable-completed",
          directory: dir,
          taskBody: "Execute exactly once",
          stateDir,
          quotaProbe: async () => runNowDecision(),
          sleepImpl: async () => {},
        }),
      /receipt lost after native turn completed/,
    );
    await hub1.disposeAll();
    store1.close();

    assert.deepEqual(nativeExecutions, ["Execute exactly once"]);
    const workerStore = createGoalWorkerStateStore({ root: stateDir });
    const afterCrash = await workerStore.read("goal-durable-completed");
    assert.ok(afterCrash?.inFlightDispatch?.inputId);
    assert.ok(afterCrash?.inFlightDispatch?.sessionKey);
    const originalSessionKey = afterCrash.inFlightDispatch.sessionKey;

    // A fresh Hub without access to the durable archive pauses on normal restart AND on --force-resume.
    const hubNoArchive = new OarSessionHub({ runtimeResolver: async () => runtime });
    try {
      for (const [forceResume, probe] of [
        [false, runNowDecision], [true, runNowDecision], [true, terminalDecision], [true, () => waitDecision("stop", 1)],
      ] as const) {
        const events: string[] = [];
        const result = await runOarGoalWorker({
          hub: hubNoArchive, runtimeId: "scripted", goalId: afterCrash.goalId, directory: dir, stateDir,
          forceResume, quotaProbe: async () => probe(), onNotice: notice => events.push(notice.kind),
          sleepImpl: async () => assert.fail("unresolved stop must not sleep"),
        });
        assert.equal(result.kind, "paused");
        assert.equal(result.reason, "inflight_dispatch_reconciliation_required");
        assert.equal(events.includes("completed"), false);
        assert.equal(nativeExecutions.length, 1);
        const saved = await workerStore.read(afterCrash.goalId);
        assert.deepEqual(saved?.inFlightDispatch, afterCrash.inFlightDispatch);
        assert.equal(saved?.pendingTaskBody, afterCrash.pendingTaskBody);
        assert.equal(saved?.turns, 0);
      }
    } finally {
      await hubNoArchive.disposeAll();
    }

    // A fresh Hub backed by the original durable archive reconciles and settles with 0 new dispatches.
    const store2 = new OarSessionSqliteStore(dbPath);
    const hub2 = new OarSessionHub({
      runtimeResolver: async () => { throw new Error("Native provider is offline"); },
      sessionStore: store2,
    });
    const notices: string[] = [];
    let probeCount = 0;
    try {
      const settled = await runOarGoalWorker({
        hub: hub2,
        runtimeId: "scripted",
        goalId: "goal-durable-completed",
        directory: dir,
        stateDir,
        forceResume: true,
        quotaProbe: async () => (probeCount++ === 0 ? runNowDecision() : terminalDecision()),
        sleepImpl: async () => {},
        onNotice: (notice) => notices.push(notice.kind),
      });
      assert.equal(settled.kind, "completed");
      assert.equal(settled.turns, 1);
      assert.deepEqual(nativeExecutions, ["Execute exactly once"]);
      assert.ok(notices.includes("dispatch_reconciled"));

      const finalState = await workerStore.read("goal-durable-completed");
      assert.equal(finalState?.turns, 1);
      assert.equal(finalState?.initialTaskDelivered, true);
      assert.equal(finalState?.pendingTaskBody, null);
      assert.equal(finalState?.inFlightDispatch, null);

      // Goal closure may already have updated quota before the worker lost its receipt.
      await workerStore.write(afterCrash.goalId, afterCrash);
      const turnsAtProbe: number[] = [];
      const terminal = await runOarGoalWorker({
        hub: hub2, goalId: afterCrash.goalId, directory: dir, stateDir,
        quotaProbe: async state => {
          turnsAtProbe.push(state.turns);
          return terminalDecision();
        },
      });
      assert.equal(terminal.kind, "completed");
      assert.equal(terminal.turns, 1);
      assert.deepEqual(turnsAtProbe, [1]);
      const closed = await workerStore.read(afterCrash.goalId);
      assert.equal(closed?.initialTaskDelivered, true);
      assert.equal(closed?.inFlightDispatch, null);
      assert.deepEqual(nativeExecutions, ["Execute exactly once"]);

      // A completed turn in the same session cannot certify another input.
      const other = { ...afterCrash.inFlightDispatch, inputId: "other-input" };
      await workerStore.write(afterCrash.goalId, { ...afterCrash, inFlightDispatch: other });
      const foreign = await runOarGoalWorker({
        hub: hub2, goalId: afterCrash.goalId, directory: dir, stateDir, discardUncertainDispatch: true,
        quotaProbe: async () => terminalDecision(),
      });
      assert.equal(foreign.kind, "paused");
      assert.equal(foreign.reason, "inflight_dispatch_reconciliation_required");
      assert.deepEqual((await workerStore.read(afterCrash.goalId))?.inFlightDispatch, other);

      // A receipt unavailable at restart may become readable during the final quota check.
      await workerStore.write(afterCrash.goalId, afterCrash);
      t.mock.method(hub2, "readRecords", () => { throw new Error("archive temporarily offline"); }, { times: 1 });
      let polls = 0;
      const late = await runOarGoalWorker({
        hub: hub2, goalId: afterCrash.goalId, directory: dir, stateDir, maxCycles: 4,
        quotaProbe: async () => ++polls === 4 ? terminalDecision() : quietPoll(),
        sleepImpl: async () => {},
      });
      assert.equal(polls, 4);
      assert.equal(late.kind, "completed");
      assert.equal(late.turns, 1);
      const recovered = await workerStore.read(afterCrash.goalId);
      assert.equal(recovered?.inFlightDispatch, null);
      assert.equal(recovered?.turns, 1);
      assert.equal(recovered?.pendingTaskBody, null);
      assert.deepEqual(nativeExecutions, ["Execute exactly once"]);
    } finally {
      await hub2.disposeAll();
      store2.close();
    }

    // Even when explicit discardUncertainDispatch is passed, a completed durable archive
    // must still settle the original input rather than re-executing it.
    await workerStore.write("goal-durable-completed", {
      ...afterCrash,
      paused: true,
      pausedReason: "inflight_dispatch_reconciliation_required",
    });
    const store3 = new OarSessionSqliteStore(dbPath);
    const hub3 = new OarSessionHub({ runtimeResolver: async () => runtime, sessionStore: store3 });
    let probeCount3 = 0;
    try {
      const settledEvenWithDiscard = await runOarGoalWorker({
        hub: hub3,
        runtimeId: "scripted",
        goalId: "goal-durable-completed",
        directory: dir,
        stateDir,
        discardUncertainDispatch: true,
        quotaProbe: async () => (probeCount3++ === 0 ? runNowDecision() : terminalDecision()),
        sleepImpl: async () => {},
      });
      assert.equal(settledEvenWithDiscard.kind, "completed");
      assert.equal(settledEvenWithDiscard.turns, 1);
      assert.deepEqual(nativeExecutions, ["Execute exactly once"]);
    } finally {
      await hub3.disposeAll();
      store3.close();
    }

    // A degraded durable archive (recorded write failures) must fail closed even on --force-resume.
    await workerStore.write("goal-durable-completed", {
      ...afterCrash,
      paused: true,
      pausedReason: "inflight_dispatch_reconciliation_required",
    });
    const store4 = new OarSessionSqliteStore(dbPath);
    // Mark the archived stream degraded in SQLite via a fresh writer update.
    const { DatabaseSync } = await import("node:sqlite");
    const rawDb = new DatabaseSync(dbPath);
    try {
      rawDb
        .prepare("UPDATE oar_sessions SET archive_health = ? WHERE session_key = ?")
        .run(
          JSON.stringify({
            degraded: true,
            failedRecordCount: 1,
            failedRecordSeqs: [2],
            lastError: "simulated disk write failure",
          }),
          originalSessionKey,
        );
    } finally {
      rawDb.close();
    }
    const hub4 = new OarSessionHub({ runtimeResolver: async () => runtime, sessionStore: store4 });
    try {
      for (const probe of [runNowDecision, terminalDecision]) {
        const result = await runOarGoalWorker({
          hub: hub4, runtimeId: "scripted", goalId: afterCrash.goalId, directory: dir, stateDir,
          forceResume: true, quotaProbe: async () => probe(), sleepImpl: async () => {},
        });
        assert.equal(result.kind, "paused");
        assert.equal(result.reason, "inflight_dispatch_reconciliation_required");
        assert.deepEqual((await workerStore.read(afterCrash.goalId))?.inFlightDispatch, afterCrash.inFlightDispatch);
        assert.deepEqual(nativeExecutions, ["Execute exactly once"]);
      }
    } finally {
      await hub4.disposeAll();
      store4.close();
    }
  }

  // 2. Definitively rejected before execution in durable archive + lost receipt:
  //    Restart on a fresh Hub reads the durable rejected response and safely retries once.
  {
    const stateDir = path.join(dir, "rejected-state");
    const dbPath = path.join(dir, "rejected-archive", "sessions.sqlite");
    const workerExecutions: string[] = [];
    let releaseBlocker!: () => void;
    const blockerDone = new Promise<void>((resolve) => {
      releaseBlocker = resolve;
    });
    const runtime = scriptedRuntime({
      id: "scripted",
      turn: async (turn) => {
        if (turn.input === "busy-blocker") {
          await blockerDone;
          turn.say("blocker finished");
          return;
        }
        workerExecutions.push(turn.input);
        turn.say("Executed after safe retry.");
      },
    });
    const store1 = new OarSessionSqliteStore(dbPath);
    const hub1 = new OarSessionHub({ runtimeResolver: async () => runtime, sessionStore: store1 });
    const origSend = hub1.sendPrompt.bind(hub1);
    t.mock.method(hub1, "sendPrompt", async (params: Parameters<typeof origSend>[0]) => {
      await hub1.deliver({ sessionKey: params.sessionKey, input: "busy-blocker" });
      const rejected = await origSend(params);
      assert.equal(rejected.kind, "rejected");
      releaseBlocker();
      throw new Error("receipt lost after native rejection");
    });

    await assert.rejects(
      () =>
        runOarGoalWorker({
          hub: hub1,
          runtimeId: "scripted",
          goalId: "goal-durable-rejected",
          directory: dir,
          taskBody: "Retry only when definitively rejected",
          stateDir,
          quotaProbe: async () => runNowDecision(),
          sleepImpl: async () => {},
        }),
      /receipt lost after native rejection/,
    );
    await hub1.disposeAll();
    store1.close();

    assert.deepEqual(workerExecutions, [], "rejected task must not have run in process 1");

    const store2 = new OarSessionSqliteStore(dbPath);
    const hub2 = new OarSessionHub({ runtimeResolver: async () => runtime, sessionStore: store2 });
    let probeCount = 0;
    try {
      const recovered = await runOarGoalWorker({
        hub: hub2,
        runtimeId: "scripted",
        goalId: "goal-durable-rejected",
        directory: dir,
        stateDir,
        quotaProbe: async () => (probeCount++ === 0 ? runNowDecision() : terminalDecision()),
        sleepImpl: async () => {},
      });
      assert.equal(recovered.kind, "completed");
      assert.equal(recovered.turns, 1);
      assert.deepEqual(workerExecutions, ["Retry only when definitively rejected"]);
    } finally {
      await hub2.disposeAll();
      store2.close();
    }
  }

  // 3. Unknown / incomplete outcome in durable archive (aborted mid-turn, plus degraded archive):
  //    --force-resume stays paused with 0 new dispatches; only explicit --discard-uncertain-dispatch re-executes.
  {
    const stateDir = path.join(dir, "unknown-state");
    const dbPath = path.join(dir, "unknown-archive", "sessions.sqlite");
    const nativeExecutions: string[] = [];
    const runtime = scriptedRuntime({
      id: "scripted",
      turn: async (turn) => {
        nativeExecutions.push(turn.input);
        if (nativeExecutions.length === 1) {
          await new Promise<void>((resolve) => {
            turn.signal.addEventListener("abort", () => resolve(), { once: true });
          });
          return;
        }
        turn.say("Completed after explicit operator discard.");
      },
    });
    const store1 = new OarSessionSqliteStore(dbPath);
    const hub1 = new OarSessionHub({ runtimeResolver: async () => runtime, sessionStore: store1 });
    const first = await runOarGoalWorker({
      hub: hub1,
      runtimeId: "scripted",
      goalId: "goal-durable-unknown",
      directory: dir,
      taskBody: "Uncertain mid-turn task",
      stateDir,
      turnTimeoutMs: 40,
      quotaProbe: async () => runNowDecision(),
      sleepImpl: async () => {},
    });
    await hub1.disposeAll();
    store1.close();

    assert.equal(first.kind, "paused");
    assert.equal(first.reason, "inflight_dispatch_reconciliation_required");
    assert.equal(nativeExecutions.length, 1);

    const workerStore = createGoalWorkerStateStore({ root: stateDir });
    const afterPause = await workerStore.read("goal-durable-unknown");
    assert.ok(afterPause?.inFlightDispatch?.inputId);
    assert.ok(afterPause?.inFlightDispatch?.sessionKey);

    // Process 2 with --force-resume must still pause fail-closed with 0 new dispatches.
    const store2 = new OarSessionSqliteStore(dbPath);
    const hub2 = new OarSessionHub({ runtimeResolver: async () => runtime, sessionStore: store2 });
    try {
      const stillPaused = await runOarGoalWorker({
        hub: hub2,
        runtimeId: "scripted",
        goalId: "goal-durable-unknown",
        directory: dir,
        stateDir,
        forceResume: true,
        quotaProbe: async () => runNowDecision(),
        sleepImpl: async () => {},
      });
      assert.equal(stillPaused.kind, "paused");
      assert.equal(stillPaused.reason, "inflight_dispatch_reconciliation_required");
      assert.equal(nativeExecutions.length, 1, "--force-resume must stay paused when outcome is unknown");
    } finally {
      await hub2.disposeAll();
      store2.close();
    }

    // Process 3 with separate explicit discardUncertainDispatch authorizes re-execution.
    const store3 = new OarSessionSqliteStore(dbPath);
    const hub3 = new OarSessionHub({ runtimeResolver: async () => runtime, sessionStore: store3 });
    const notices: string[] = [];
    let probeCount = 0;
    try {
      const explicitRetry = await runOarGoalWorker({
        hub: hub3,
        runtimeId: "scripted",
        goalId: "goal-durable-unknown",
        directory: dir,
        stateDir,
        discardUncertainDispatch: true,
        quotaProbe: async () => (probeCount++ === 0 ? runNowDecision() : terminalDecision()),
        sleepImpl: async () => {},
        onNotice: (notice) => notices.push(notice.kind),
      });
      assert.equal(explicitRetry.kind, "completed");
      assert.equal(explicitRetry.turns, 1);
      assert.equal(nativeExecutions.length, 2);
      assert.ok(notices.includes("uncertain_dispatch_discarded"));
    } finally {
      await hub3.disposeAll();
      store3.close();
    }
  }
});

test("consumeGoalQuotaBridgeFromEnv scrubs bridge credentials and rejects non-loopback or partial config", () => {
  const cleanEnv: NodeJS.ProcessEnv = {
    LOOPX_OAR_QUOTA_BRIDGE_HOST: "127.0.0.1",
    LOOPX_OAR_QUOTA_BRIDGE_PORT: "45123",
    LOOPX_OAR_QUOTA_BRIDGE_TOKEN: "secret-bridge-token",
    OTHER_VAR: "keep",
  };
  const parsed = consumeGoalQuotaBridgeFromEnv(cleanEnv);
  assert.deepEqual(parsed, { host: "127.0.0.1", port: 45123, token: "secret-bridge-token" });
  assert.equal(cleanEnv.LOOPX_OAR_QUOTA_BRIDGE_HOST, undefined);
  assert.equal(cleanEnv.LOOPX_OAR_QUOTA_BRIDGE_PORT, undefined);
  assert.equal(cleanEnv.LOOPX_OAR_QUOTA_BRIDGE_TOKEN, undefined);
  assert.equal(cleanEnv.OTHER_VAR, "keep");

  assert.equal(consumeGoalQuotaBridgeFromEnv({}), null);
  assert.throws(
    () =>
      consumeGoalQuotaBridgeFromEnv({
        LOOPX_OAR_QUOTA_BRIDGE_HOST: "example.com",
        LOOPX_OAR_QUOTA_BRIDGE_PORT: "45123",
        LOOPX_OAR_QUOTA_BRIDGE_TOKEN: "secret",
      }),
    /loopback/,
  );
  assert.throws(
    () => consumeGoalQuotaBridgeFromEnv({ LOOPX_OAR_QUOTA_BRIDGE_PORT: "45123" }),
    /non-empty/,
  );

  const denied = oarSecretDenyOverlay({
    LOOPX_OAR_QUOTA_BRIDGE_TOKEN: "secret",
    LOOPX_OAR_QUOTA_BRIDGE_PORT: "45123",
  });
  assert.equal(denied.LOOPX_OAR_QUOTA_BRIDGE_TOKEN, null);
  assert.equal(denied.LOOPX_OAR_QUOTA_BRIDGE_PORT, null);
});

async function listenQuotaBridge(t: TestContext, accept: (socket: Socket) => void): Promise<number> {
  const sockets = new Set<Socket>();
  const server = createServer((socket) => {
    sockets.add(socket);
    socket.once("close", () => sockets.delete(socket));
    accept(socket);
  });
  // Reject setup on a bind error so the test runner can report each failure and continue.
  await once(server.listen(0, "127.0.0.1"), "listening");
  t.after(async () => {
    for (const socket of sockets) socket.destroy();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  });
  const address = server.address();
  assert.ok(address && typeof address !== "string");
  return address.port;
}

test("runOarGoalWorker reuses one persistent loopback quota bridge connection across cycles without spawning loopx CLI", async (t) => {
  const expectedToken = "bridge-secret-123";
  let connectionCount = 0;
  const receivedRequests: Array<Record<string, unknown>> = [];
  const decisions: GoalQuotaDecision[] = [
    runNowDecision(),
    runNowDecision(),
    terminalDecision(),
  ];
  const port = await listenQuotaBridge(t, (socket) => {
    connectionCount += 1;
    socket.setNoDelay(true);
    socket.setEncoding("utf8");
    let raw = "";
    socket.on("data", (chunk: string) => {
      raw += chunk;
      while (true) {
        const nl = raw.indexOf("\n");
        if (nl < 0) break;
        const line = raw.slice(0, nl);
        raw = raw.slice(nl + 1);
        if (!line.trim()) continue;
        const req = JSON.parse(line) as Record<string, unknown>;
        receivedRequests.push(req);
        assert.equal(req.token, expectedToken);
        const decision = decisions[Math.min(receivedRequests.length - 1, decisions.length - 1)]!;
        socket.write(`${JSON.stringify({ ok: true, request_id: req.request_id, decision })}\n`);
      }
    });
  });

  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-quota-bridge-"));
  const stateDir = path.join(dir, "state");
  const prevAllow = process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME;
  process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME = "1";

  const hub = new OarSessionHub();
  t.after(async () => {
    if (prevAllow === undefined) delete process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME;
    else process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME = prevAllow;
    await hub.disposeAll();
    await rm(dir, { recursive: true, force: true });
  });

  const result = await runOarGoalWorker({
    hub,
    runtimeId: "scripted",
    goalId: "goal-bridge-e2e",
    directory: dir,
    agentId: "agent-bridge",
    registryPath: path.join(dir, "registry.json"),
    availableCapabilities: ["cap_x"],
    stateDir,
    quotaBridge: { host: "127.0.0.1", port, token: expectedToken },
    scriptedTurns: [{ text: "Bridge turn 1" }, { text: "Bridge turn 2" }],
  });

  assert.equal(result.kind, "completed");
  assert.equal(result.turns, 2);
  assert.equal(result.lastText, "Bridge turn 2");
  assert.equal(receivedRequests.length, 3);
  assert.equal(connectionCount, 1, "all quota probes must reuse ONE persistent loopback socket");
  assert.equal(receivedRequests[0]?.goal_id, "goal-bridge-e2e");
  assert.equal(receivedRequests[0]?.agent_id, "agent-bridge");
  assert.deepEqual(receivedRequests[0]?.available_capabilities, ["cap_x"]);
});

test("quota probes reconnect after idle EOF, propagate cancellation, and never replay a submitted poll", async (t) => {
  let reqNum = 0;
  const port = await listenQuotaBridge(t, (socket) => {
    socket.setEncoding("utf8");
    let raw = "";
    socket.on("data", (chunk: string) => {
      raw += chunk;
      const nl = raw.indexOf("\n");
      if (nl < 0) return;
      const req = JSON.parse(raw.slice(0, nl)) as Record<string, unknown>;
      raw = raw.slice(nl + 1);
      reqNum += 1;
      if (reqNum === 1) {
        // Respond then close the socket after the reply to simulate idle EOF.
        socket.end(`${JSON.stringify({ ok: true, request_id: req.request_id, decision: runNowDecision() })}\n`);
      } else if (reqNum === 2) {
        // Second call arrives over a fresh reconnected socket.
        socket.write(`${JSON.stringify({ ok: true, request_id: req.request_id, decision: terminalDecision() })}\n`);
      } else if (reqNum === 3) {
        // The quota authority recorded this poll, but its reply was lost.
        socket.destroy();
      } else if (reqNum === 4) {
        socket.write(`${JSON.stringify({ ok: true, request_id: req.request_id, decision: runNowDecision() })}\n`);
      } else if (reqNum === 5) {
        socket.write(`${JSON.stringify({ ok: false, request_id: req.request_id, error: { message: "quota evaluation failed" } })}\n`);
      }
      // The final call intentionally hangs so AbortSignal cancels it.
    });
  });
  const probe = createLoopbackQuotaProbe({ host: "127.0.0.1", port, token: "tok" });
  t.after(() => probe.close?.());

  const baseState = {
    schemaVersion: "loopx_oar_goal_worker_v0",
    goalId: "goal-abort",
    runtimeId: "scripted",
    directory: "/tmp",
    agentId: null,
    registryPath: null,
    availableCapabilities: [],
    nativeSessionId: null,
    startedAt: Date.now(),
    turns: 0,
    initialTaskDelivered: false,
    pendingTaskBody: null,
    schedulerToken: "",
    unchangedPolls: 0,
    probeRetryCount: 0,
    paused: false,
    pausedReason: null,
    updatedAt: Date.now(),
  };

  assert.equal((await probe(baseState, { directory: "/tmp" })).should_run, true);
  // Wait briefly for the server's FIN to close the idle socket, then confirm transparent reconnect.
  await new Promise((resolve) => setTimeout(resolve, 25));
  assert.equal((await probe(baseState, { directory: "/tmp" })).effective_action, "terminal_no_followup");

  await assert.rejects(probe(baseState, { directory: "/tmp" }), /closed/);
  assert.equal(reqNum, 3, "a lost response must not issue a second host poll");
  assert.equal((await probe(baseState, { directory: "/tmp" })).should_run, true);
  await assert.rejects(probe(baseState, { directory: "/tmp" }), /quota evaluation failed/);
  assert.equal(reqNum, 5, "an explicit evaluation error must reach the worker without replay");

  const controller = new AbortController();
  setTimeout(() => controller.abort(new Error("budget-expired")), 40);
  await assert.rejects(
    probe(baseState, { directory: "/tmp", signal: controller.signal }),
    /budget-expired/,
  );
});

test("createGoalQuotaProbe matrix aligns LOOPX_BIN trimming with Python bridge activation and never calls execFile('')", {
  skip: process.platform === "win32",
  timeout: 15_000,
}, async (t) => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-quota-matrix-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const pathBinDir = path.join(dir, "path-bin");
  const customBin = path.join(dir, "custom-loopx");
  const pathLoopx = path.join(pathBinDir, "loopx");
  const invocations: string[] = [];
  const invocationLog = path.join(dir, "invocations.log");

  const { mkdirSync } = await import("node:fs");
  mkdirSync(pathBinDir, { recursive: true });
  const writeFakeCli = async (filePath: string, label: string): Promise<void> => {
    await writeFile(
      filePath,
      [
        `#!${process.execPath}`,
        'const fs = process.getBuiltinModule("node:fs");',
        `fs.appendFileSync(${JSON.stringify(invocationLog)}, ${JSON.stringify(`${label}\n`)});`,
        `process.stdout.write(JSON.stringify({ ok: true, should_run: true, reason: ${JSON.stringify(`cli:${label}`)} }) + "\\n");`,
      ].join("\n"),
      { mode: 0o700 },
    );
  };
  await writeFakeCli(pathLoopx, "path-loopx");
  await writeFakeCli(customBin, "custom-bin");

  let bridgeHits = 0;
  const port = await listenQuotaBridge(t, (socket) => {
    socket.setEncoding("utf8");
    let raw = "";
    socket.on("data", (chunk: string) => {
      raw += chunk;
      while (true) {
        const nl = raw.indexOf("\n");
        if (nl < 0) break;
        const line = raw.slice(0, nl);
        raw = raw.slice(nl + 1);
        if (!line.trim()) continue;
        const req = JSON.parse(line) as Record<string, unknown>;
        bridgeHits += 1;
        assert.equal(req.token, "matrix-bridge-secret");
        socket.write(`${JSON.stringify({
          ok: true,
          request_id: req.request_id,
          decision: { ok: true, should_run: true, reason: "bridge" },
        })}\n`);
      }
    });
  });

  const savedEnv = {
    LOOPX_BIN: process.env.LOOPX_BIN,
    PATH: process.env.PATH,
    LOOPX_OAR_QUOTA_BRIDGE_HOST: process.env.LOOPX_OAR_QUOTA_BRIDGE_HOST,
    LOOPX_OAR_QUOTA_BRIDGE_PORT: process.env.LOOPX_OAR_QUOTA_BRIDGE_PORT,
    LOOPX_OAR_QUOTA_BRIDGE_TOKEN: process.env.LOOPX_OAR_QUOTA_BRIDGE_TOKEN,
  };
  t.after(() => {
    for (const [key, value] of Object.entries(savedEnv)) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
  });

  process.env.PATH = `${pathBinDir}${path.delimiter}${savedEnv.PATH ?? ""}`;
  const baseState = {
    schemaVersion: "loopx_oar_goal_worker_v0",
    goalId: "goal-matrix",
    runtimeId: "scripted",
    directory: dir,
    agentId: null,
    registryPath: null,
    availableCapabilities: [],
    nativeSessionId: null,
    startedAt: Date.now(),
    turns: 0,
    initialTaskDelivered: false,
    pendingTaskBody: null,
    schedulerToken: "",
    unchangedPolls: 0,
    probeRetryCount: 0,
    paused: false,
    pausedReason: null,
    updatedAt: Date.now(),
  };

  const loopxBinCases: Array<string | undefined> = [undefined, "", "   ", customBin];
  const bridgeCases = [false, true] as const;

  for (const loopxBin of loopxBinCases) {
    for (const bridgePresent of bridgeCases) {
      if (loopxBin === undefined) delete process.env.LOOPX_BIN;
      else process.env.LOOPX_BIN = loopxBin;

      if (bridgePresent) {
        process.env.LOOPX_OAR_QUOTA_BRIDGE_HOST = "127.0.0.1";
        process.env.LOOPX_OAR_QUOTA_BRIDGE_PORT = String(port);
        process.env.LOOPX_OAR_QUOTA_BRIDGE_TOKEN = "matrix-bridge-secret";
      } else {
        delete process.env.LOOPX_OAR_QUOTA_BRIDGE_HOST;
        delete process.env.LOOPX_OAR_QUOTA_BRIDGE_PORT;
        delete process.env.LOOPX_OAR_QUOTA_BRIDGE_TOKEN;
      }

      const bridgeBefore = bridgeHits;
      const probe = createGoalQuotaProbe();
      try {
        const decision = await probe(baseState, { directory: dir });
        const bridgeShouldBeActive = bridgePresent && !(loopxBin?.trim());
        if (bridgeShouldBeActive) {
          assert.equal(decision.reason, "bridge", `expected bridge for LOOPX_BIN=${JSON.stringify(loopxBin)}`);
          assert.equal(bridgeHits, bridgeBefore + 1);
          assert.equal(process.env.LOOPX_OAR_QUOTA_BRIDGE_HOST, undefined, "bridge host must be scrubbed");
          assert.equal(process.env.LOOPX_OAR_QUOTA_BRIDGE_PORT, undefined, "bridge port must be scrubbed");
          assert.equal(process.env.LOOPX_OAR_QUOTA_BRIDGE_TOKEN, undefined, "bridge secret must be scrubbed");
        } else if (loopxBin === customBin) {
          assert.equal(decision.reason, "cli:custom-bin");
          assert.equal(bridgeHits, bridgeBefore);
          invocations.push("custom-bin");
        } else {
          assert.equal(decision.reason, "cli:path-loopx", `expected loopx fallback for LOOPX_BIN=${JSON.stringify(loopxBin)}`);
          assert.equal(bridgeHits, bridgeBefore);
          invocations.push("path-loopx");
        }
      } finally {
        probe.close?.();
      }
    }
  }

  // Also verify empty/whitespace explicit options.bin falls back cleanly instead of execFile("").
  delete process.env.LOOPX_BIN;
  delete process.env.LOOPX_OAR_QUOTA_BRIDGE_HOST;
  delete process.env.LOOPX_OAR_QUOTA_BRIDGE_PORT;
  delete process.env.LOOPX_OAR_QUOTA_BRIDGE_TOKEN;
  for (const blankBin of ["", "   "]) {
    const probe = createGoalQuotaProbe({ bin: blankBin });
    const decision = await probe(baseState, { directory: dir });
    assert.equal(decision.reason, "cli:path-loopx");
    invocations.push("path-loopx");
  }

  const logged = (await readFile(invocationLog, "utf8")).trim().split("\n");
  assert.deepEqual(logged, invocations);
});

test("runOarGoalWorker handles external termination signal by closing session and releasing lease cleanly", async (t) => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "oar-goal-signal-"));
  t.after(async () => rm(dir, { recursive: true, force: true }));
  const stateDir = path.join(dir, "state");
  const runtime = scriptedRuntime({
    id: "scripted",
    turn: async (turn) => {
      await new Promise<void>((resolve) => {
        turn.signal.addEventListener("abort", () => resolve(), { once: true });
      });
    },
  });
  const hub = new OarSessionHub({ runtimeResolver: async () => runtime });
  t.after(() => hub.disposeAll());
  const controller = new AbortController();
  const workerPromise = runOarGoalWorker({
    hub,
    runtimeId: "scripted",
    goalId: "goal-sigterm-cleanup",
    directory: dir,
    taskBody: "Wait for signal",
    stateDir,
    signal: controller.signal,
    quotaProbe: async (_state, { signal }) => {
      setTimeout(() => controller.abort(new Error("Received SIGTERM")), 30);
      await new Promise<never>((_resolve, reject) => {
        signal?.addEventListener("abort", () => reject(signal.reason), { once: true });
      });
      throw new Error("unreachable");
    },
  });
  const res = await workerPromise;
  assert.equal(res.kind, "paused");
  assert.equal(res.reason, "worker_terminated");
  assert.equal(hub.activeSessionCount, 0);
  // Lease must be released so a second owner can acquire immediately.
  const store = createGoalWorkerStateStore({ root: stateDir });
  const acquired = await store.acquireLease("goal-sigterm-cleanup", "other-owner");
  assert.equal(acquired.acquired, true, "external termination must release the goal worker lease");
  await store.releaseLease("goal-sigterm-cleanup", "other-owner");

  // Signal arriving while hub.openSession() is in flight must close the newly opened session
  // and return paused/worker_terminated WITHOUT calling hub.sendPrompt().
  let sendPromptCalls = 0;
  let openCalls = 0;
  const openAbortController = new AbortController();
  const baseHub = new OarSessionHub({ runtimeResolver: async () => runtime });
  t.after(() => baseHub.disposeAll());
  const openGateHub = new Proxy(baseHub, {
    get(target, prop) {
      if (prop === "openSession") {
        return async (...args: Parameters<OarSessionHub["openSession"]>) => {
          openCalls += 1;
          const opened = await target.openSession(...args);
          openAbortController.abort(new Error("Received SIGTERM during openSession"));
          return opened;
        };
      }
      if (prop === "sendPrompt") {
        return async (...args: Parameters<OarSessionHub["sendPrompt"]>) => {
          sendPromptCalls += 1;
          return target.sendPrompt(...args);
        };
      }
      const value = Reflect.get(target, prop, target);
      return typeof value === "function" ? value.bind(target) : value;
    },
  });
  const openRes = await runOarGoalWorker({
    hub: openGateHub,
    runtimeId: "scripted",
    goalId: "goal-sigterm-during-open",
    directory: dir,
    taskBody: "Must not dispatch after SIGTERM during open",
    stateDir,
    signal: openAbortController.signal,
    quotaProbe: async () => runNowDecision(),
  });
  assert.equal(openCalls, 1);
  assert.equal(sendPromptCalls, 0, "worker must not dispatch sendPrompt when terminated during openSession");
  assert.equal(openRes.kind, "paused");
  assert.equal(openRes.reason, "worker_terminated");
  assert.equal(baseHub.activeSessionCount, 0, "newly opened session must be closed on termination");

  // Signal arriving while sleeping between wait cycles must return paused/worker_terminated (NOT lease_held).
  const sleepAbortController = new AbortController();
  const notices: Array<{ kind: string; message: string }> = [];
  const sleepRes = await runOarGoalWorker({
    hub: baseHub,
    runtimeId: "scripted",
    goalId: "goal-sigterm-during-sleep",
    directory: dir,
    taskBody: "Sleep then terminate",
    stateDir,
    signal: sleepAbortController.signal,
    onNotice: (n) => notices.push(n),
    quotaProbe: async () => {
      setTimeout(() => sleepAbortController.abort(new Error("Received SIGTERM during sleep")), 20);
      return waitDecision();
    },
  });
  assert.equal(sleepRes.kind, "paused");
  assert.equal(sleepRes.reason, "worker_terminated");
  assert.equal(notices.some((n) => n.kind === "lease_lost"), false, "termination during sleep must not emit lease_lost");

  // Signal arriving during in-cycle lease refresh (2nd refreshLease call) must prevent starting
  // an uncancelled quotaProbe, return paused/worker_terminated, and immediately release the lease.
  const refreshAbortController = new AbortController();
  const realRefreshStore = createGoalWorkerStateStore({ root: stateDir });
  let refreshCount = 0;
  let refreshProbeCalls = 0;
  const wrappedRefreshStore = {
    ...realRefreshStore,
    async refreshLease(goalId: string, ownerId?: string): Promise<void> {
      refreshCount += 1;
      await realRefreshStore.refreshLease(goalId, ownerId);
      if (refreshCount === 2) {
        refreshAbortController.abort(new Error("Received SIGTERM during in-cycle lease refresh"));
      }
    },
  };
  const refreshRes = await runOarGoalWorker({
    hub: baseHub,
    runtimeId: "scripted",
    goalId: "goal-sigterm-during-lease-refresh",
    directory: dir,
    taskBody: "Must not start quotaProbe after SIGTERM during lease refresh",
    stateStore: wrappedRefreshStore,
    signal: refreshAbortController.signal,
    quotaProbe: async () => {
      refreshProbeCalls += 1;
      return runNowDecision();
    },
  });
  assert.equal(refreshCount, 2, "test must exercise the in-cycle (2nd) lease refresh");
  assert.equal(refreshProbeCalls, 0, "stop during in-cycle lease refresh must not start a new quota probe");
  assert.equal(refreshRes.kind, "paused");
  assert.equal(refreshRes.reason, "worker_terminated");
  const takeover = await realRefreshStore.acquireLease("goal-sigterm-during-lease-refresh", "takeover-owner");
  assert.equal(takeover.acquired, true, "lease must be released immediately after stop during lease refresh");
  await realRefreshStore.releaseLease("goal-sigterm-during-lease-refresh", "takeover-owner");
});

test("runOarGoalWorker imposes no implicit per-turn or wall-clock duration timeout by default", async (t) => {
  assert.equal(DEFAULT_TURN_TIMEOUT_MS, null);
  assert.equal(DEFAULT_MAX_DURATION_MS, null);
  const dir = await mkdtemp(path.join(os.tmpdir(), "oar-goal-no-default-timeout-"));
  const stateDir = await mkdtemp(path.join(os.tmpdir(), "oar-goal-no-default-timeout-state-"));
  t.after(async () => {
    await rm(dir, { recursive: true, force: true });
    await rm(stateDir, { recursive: true, force: true });
  });

  const baseHub = new OarSessionHub({
    runtimeResolver: async () =>
      scriptedRuntime({
        turn: async (turn) => {
          turn.say("Completed long turn without timeout");
        },
      }),
  });
  t.after(async () => {
    await baseHub.disposeAll();
  });

  const seenTimeouts: Array<number | undefined> = [];
  const origSendPrompt = baseHub.sendPrompt.bind(baseHub);
  baseHub.sendPrompt = async (params) => {
    seenTimeouts.push(params.timeoutMs);
    return origSendPrompt(params);
  };

  let cycle = 0;
  const result = await runOarGoalWorker({
    hub: baseHub,
    runtimeId: "scripted",
    goalId: "goal-unbounded-default",
    directory: dir,
    taskBody: "Long multi-hour coding slice",
    stateDir,
    quotaProbe: async () => {
      cycle += 1;
      return cycle === 1 ? runNowDecision() : terminalDecision();
    },
  });

  assert.equal(result.kind, "completed");
  assert.deepEqual(seenTimeouts, [undefined]);
});

test("goal worker reconciliation paginates multi-epoch streams via next_after_seq without looping", async (t) => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "goal-worker-multi-epoch-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const stateDir = path.join(dir, "state");
  const workerStore = createGoalWorkerStateStore({ root: stateDir });
  const inputId = "in-epoch-resume-1";
  const sessionKey = "sess-multi-epoch";
  const nativeSessionId = "native-multi-epoch";
  await workerStore.write("goal-multi-epoch", {
    schemaVersion: "loopx_oar_goal_worker_state_v1",
    goalId: "goal-multi-epoch",
    runtimeId: "scripted",
    directory: dir,
    turns: 0,
    failures: 0,
    dispatchFailures: 0,
    nextCheckAtMs: null,
    status: "paused",
    lastStopReason: "transport_lost",
    pendingTaskBody: "Finish multi-epoch task",
    updatedAtMs: Date.now(),
    inFlightDispatch: {
      sessionKey,
      sessionId: nativeSessionId,
      inputId,
      dispatchedAtMs: Date.now(),
    },
  } as never);

  // Page 0 (epoch 0): native seq 0..1 with virtual next_after_seq = 1.
  // Page 1 (epoch 1): native seq restarts at 0..1 with virtual next_after_seq = null.
  // Old code reading page.records.at(-1).seq would loop or stop prematurely at epoch 1.
  const seenAfterSeqs: number[] = [];
  const hub = {
    readRecords(params: { sessionKey: string; afterSeq?: number }) {
      const after = params.afterSeq ?? -1;
      seenAfterSeqs.push(after);
      if (after === -1) {
        return {
          native_session_id: nativeSessionId,
          last_seq: 3,
          next_after_seq: 1,
          persistence: { degraded: false },
          records: [
            {
              seq: 0,
              sessionId: nativeSessionId,
              agentPath: [],
              kind: "request",
              direction: "toRuntime",
              id: "req-e0",
              body: { kind: "prompt", input: "earlier turn", inputId: "in-earlier" },
            },
            {
              seq: 1,
              sessionId: nativeSessionId,
              agentPath: [],
              kind: "frame",
              body: { type: "frame", native: {}, events: [] },
            },
          ],
        };
      }
      if (after === 1) {
        return {
          native_session_id: nativeSessionId,
          last_seq: 3,
          next_after_seq: 2,
          persistence: { degraded: false },
          records: [
            {
              seq: 0,
              sessionId: nativeSessionId,
              agentPath: [],
              kind: "request",
              direction: "toRuntime",
              id: "req-e1",
              body: { kind: "prompt", input: "Finish multi-epoch task", inputId },
            },
          ],
        };
      }
      if (after === 2) {
        return {
          native_session_id: nativeSessionId,
          last_seq: 3,
          next_after_seq: null,
          persistence: { degraded: false },
          records: [
            {
              seq: 1,
              sessionId: nativeSessionId,
              agentPath: [],
              kind: "frame",
              body: {
                type: "frame",
                native: {},
                events: [{ kind: "turn_ended", inputId, outcome: { kind: "completed" } }],
              },
            },
          ],
        };
      }
      throw new Error(`Unexpected pagination cursor afterSeq=${after}`);
    },
    async closeSession() {
      return { closed: true };
    },
    async disposeAll() {
      return 0;
    },
  };

  let probeCount = 0;
  const result = await runOarGoalWorker({
    hub: hub as never,
    runtimeId: "scripted",
    goalId: "goal-multi-epoch",
    directory: dir,
    stateDir,
    forceResume: true,
    quotaProbe: async () => (probeCount++ === 0 ? runNowDecision() : terminalDecision()),
    sleepImpl: async () => {},
  });

  assert.deepEqual(seenAfterSeqs, [-1, 1, 2]);
  assert.equal(result.kind, "completed");
  assert.equal(result.turns, 1);
});
