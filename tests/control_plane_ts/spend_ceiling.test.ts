import assert from "node:assert/strict";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import test from "node:test";

import {
  evaluateSpendDecision,
  manageSpendCeiling,
  SPEND_CEILING_RESULT_SCHEMA,
  spendCeilingStorePath,
} from "../../loopx/control_plane/quota/spend_ceiling.ts";

const goal = "spend-goal";

async function withRoot(fn: (root: string) => Promise<void>): Promise<void> {
  const root = await mkdtemp(join(tmpdir(), "loopx-spend-ceiling-"));
  try {
    await fn(root);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
}

function rule(over: Record<string, unknown> = {}) {
  return {
    goal_id: goal,
    agent_id: null,
    unit: "tokens" as const,
    mode: "hard" as const,
    window: "24h" as const,
    amount: 1000,
    unknown_spend: "deny" as const,
    revision: 1,
    owner_reference: "owner instruction",
    ...over,
  };
}

test("unconfigured store keeps admission inert", () => withRoot(async root => {
  const read = await manageSpendCeiling({ runtime_root: root, goal_id: goal, operation: "read" });
  assert.equal(read.schema_version, SPEND_CEILING_RESULT_SCHEMA);
  assert.equal(read.configured, false);
  const preview = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "preview",
    observations: {"": { unit: "tokens", observed: 900, coverage: "complete" }},
    launch_bound: { unit: "tokens", amount: 200, source: "host", readback_id: "r1" },
  });
  assert.equal((preview.decision as Record<string, unknown>).reason_code, "unconfigured");
  assert.equal((preview.decision as Record<string, unknown>).decision, "admit");
}));

test("configure requires the exact revision and writes nothing without execute", () => withRoot(async root => {
  const preview = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure",
    unit: "tokens", mode: "hard", window: "24h", amount: 1000,
    owner_reference: "owner instruction", expected_revision: 0,
  });
  assert.equal(preview.written, false);
  await assert.rejects(
    () => readFile(join(root, "goals", goal, "scheduler", "quota", "spend-ceiling-v0.json"), "utf8"),
  );
  const applied = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 1000,
    owner_reference: "owner instruction", expected_revision: 0,
  });
  assert.equal(applied.written, true);
  await assert.rejects(
    () => manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "configure", execute: true,
      unit: "tokens", mode: "hard", window: "24h", amount: 2000,
      owner_reference: "owner instruction", expected_revision: 0,
    }),
    /revision conflict/,
  );
  const read = await manageSpendCeiling({ runtime_root: root, goal_id: goal, operation: "read" });
  assert.equal(read.configured, true);
  assert.equal((read.rule as Record<string, unknown>).amount, 1000);
  assert.equal(read.configuration_revision, 1);
}));

test("hard mode denies without a same-unit executable bound", () => {
  const decision = evaluateSpendDecision({
    goalId: goal, agentId: null, rules: [rule()],
    observations: {"": { unit: "tokens", observed: 400, coverage: "complete" }},
    launchBound: null,
  });
  assert.equal(decision.decision, "deny");
  assert.equal(decision.reason_code, "spend_launch_bound_unavailable");
});

test("an advisory estimate never satisfies hard mode", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 1000,
    owner_reference: "owner", expected_revision: 0,
  });
  const denied = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-advisory-hard",
    observations: {"": { unit: "tokens", observed: 100, coverage: "complete" }},
    launch_bound: {
      unit: "tokens", amount: 200, source: "operator_estimate", readback_id: "", advisory: true,
    },
  });
  assert.equal((denied.decision as Record<string, unknown>).decision, "deny");
  assert.equal((denied.decision as Record<string, unknown>).reason_code,
    "spend_launch_bound_unavailable");
  assert.equal((denied.decision as Record<string, unknown>).launch_bound, null);
  assert.equal(denied.reservation, undefined);
  const read = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "read", agent_id: null,
  });
  assert.deepEqual(read.outstanding_reserved, []);
}));

test("soft mode reports an advisory estimate without reserving a bound", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "soft", window: "24h", amount: 1000,
    owner_reference: "owner", expected_revision: 0,
  });
  const admitted = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-advisory-soft",
    observations: {"": { unit: "tokens", observed: 100, coverage: "complete" }},
    launch_bound: {
      unit: "tokens", amount: 200, source: "operator_estimate", readback_id: "", advisory: true,
    },
  });
  assert.equal((admitted.decision as Record<string, unknown>).decision, "admit");
  assert.equal((admitted.decision as Record<string, unknown>).launch_bound, 200);
  const reservation = admitted.reservation as Record<string, unknown> | undefined;
  assert.equal(reservation?.bounded, false);
  assert.equal(reservation?.amount, 0);
}));

test("hard mode denies when observed plus bound exceeds the ceiling", () => {
  const over = evaluateSpendDecision({
    goalId: goal, agentId: null, rules: [rule()],
    observations: {"": { unit: "tokens", observed: 400, coverage: "complete" }},
    launchBound: { unit: "tokens", amount: 700, source: "host", readback_id: "r1", advisory: false },
  });
  assert.equal(over.reason_code, "spend_ceiling_exceeded");
  const fit = evaluateSpendDecision({
    goalId: goal, agentId: null, rules: [rule()],
    observations: {"": { unit: "tokens", observed: 400, coverage: "complete" }},
    launchBound: { unit: "tokens", amount: 600, source: "host", readback_id: "r2", advisory: false },
  });
  assert.equal(fit.decision, "admit");
  assert.equal(fit.headroom_before, 600);
});

test("a bound in another unit is a typed mismatch, not a rejection", () => {
  const pairs = [["tokens", "usd"], ["usd", "tokens"]] as const;
  for (const [ruleUnit, boundUnit] of pairs) {
    const decision = evaluateSpendDecision({
      goalId: goal, agentId: null,
      rules: [ruleUnit === "usd"
        ? rule({ unit: "usd", amount: 5 })
        : rule()],
      observations: {"": { unit: ruleUnit, observed: 0, coverage: "complete" }},
      launchBound: { unit: boundUnit, amount: 1, source: "host", readback_id: "r1", advisory: false },
    });
    assert.equal(decision.decision, "deny", `${ruleUnit} rule with ${boundUnit} bound`);
    assert.equal(decision.reason_code, "spend_launch_bound_unit_mismatch");
  }
});

test("a soft rule also rejects a bound in another unit", () => {
  const decision = evaluateSpendDecision({
    goalId: goal, agentId: null,
    rules: [rule({ unit: "usd", amount: 5, mode: "soft" })],
    observations: {"": { unit: "usd", observed: 1, coverage: "complete" }},
    launchBound: { unit: "tokens", amount: 100, source: "host", readback_id: "r1", advisory: false },
  });
  assert.equal(decision.decision, "deny");
  assert.equal(decision.reason_code, "spend_launch_bound_unit_mismatch");
});

test("a cross-unit bound writes no reservation on a soft rule", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "usd", mode: "soft", window: "24h", amount: 5,
    owner_reference: "owner", expected_revision: 0,
  });
  const soft = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-soft",
    observations: {"": { unit: "usd", observed: 1, coverage: "complete" }},
    launch_bound: { unit: "tokens", amount: 100, source: "host", readback_id: "r1" },
  });
  assert.equal((soft.decision as Record<string, unknown>).decision, "deny");
  assert.equal((soft.decision as Record<string, unknown>).reason_code,
    "spend_launch_bound_unit_mismatch");
  assert.equal(soft.reservation, undefined);
  const read = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "read", agent_id: null,
  });
  assert.deepEqual(read.outstanding_reserved, []);
}));

test("soft mode admits without a bound but never claims a hard stop", () => {
  const decision = evaluateSpendDecision({
    goalId: goal, agentId: null, rules: [rule({ mode: "soft" })],
    observations: {"": { unit: "tokens", observed: 400, coverage: "complete" }},
    launchBound: null,
  });
  assert.equal(decision.decision, "admit");
  assert.equal(decision.mode, "soft");
});

test("unreadable measurement fails closed unless explicitly admitted with warning", () => {
  const denied = evaluateSpendDecision({
    goalId: goal, agentId: null, rules: [rule()],
    observations: {"": { unit: "tokens", observed: 0, coverage: "unreadable" }},
    launchBound: { unit: "tokens", amount: 100, source: "host", readback_id: "r1", advisory: false },
  });
  assert.equal(denied.reason_code, "spend_measurement_unreadable");
  const warned = evaluateSpendDecision({
    goalId: goal, agentId: null, rules: [rule({ mode: "soft", unknown_spend: "admit_with_warning" })],
    observations: {}, launchBound: null,
  });
  assert.equal(warned.decision, "admit");
  assert.equal(warned.warning, "spend_measurement_unreadable");
});

test("a warning for missing usage cannot spend headroom occupied by holds", () => withRoot(async root => {
  const scope = {runtime_root: root, goal_id: goal};
  await manageSpendCeiling({...scope, operation: "configure", execute: true,
    unit: "tokens", mode: "soft", window: "24h", amount: 100,
    unknown_spend: "admit_with_warning", owner_reference: "owner", expected_revision: 0});
  const launch = (id: string, amount: number) => manageSpendCeiling({...scope,
    operation: "admit", request_id: id,
    launch_bound: {unit: "tokens", amount, source: "host", readback_id: id}});
  await launch("first", 60);
  const second = await launch("second", 40);
  assert.equal((second.decision as Record<string, unknown>).warning, "spend_measurement_unreadable");
  const path = spendCeilingStorePath(root, goal);
  const saved = await readFile(path);
  for (const observations of [{}, {"": {unit: "tokens", observed: 0, coverage: "unreadable"}}]) {
    for (const operation of ["preview", "admit"]) {
      const result = await manageSpendCeiling({...scope, operation, observations, request_id: "third"});
      const decision = result.decision as Record<string, unknown>;
      assert.equal(decision.decision, "deny");
      assert.equal(decision.reason_code, "spend_ceiling_exceeded");
      assert.equal(decision.headroom_before, 0);
      assert.equal(result.reservation, undefined);
    }
  }
  assert.deepEqual(await readFile(path), saved);
  await manageSpendCeiling({...scope, operation: "release", request_id: "first",
    terminal_evidence: "host did not start"});
  assert.equal(((await launch("third", 10)).decision as Record<string, unknown>).decision, "admit");
}));

test("usd ceiling with partial price coverage denies", () => {
  const decision = evaluateSpendDecision({
    goalId: goal, agentId: null, rules: [rule({ unit: "usd", amount: 5 })],
    observations: {"": { unit: "usd", observed: 1, coverage: "partial" }},
    launchBound: { unit: "usd", amount: 1, source: "host", readback_id: "r1", advisory: false },
  });
  assert.equal(decision.reason_code, "spend_price_unknown");
});

test("an agent rule narrows the goal rule", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "soft", window: "24h", amount: 1000,
    owner_reference: "goal owner", expected_revision: 0,
  });
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    agent_id: "agent-a", unit: "tokens", mode: "soft", window: "24h", amount: 500,
    owner_reference: "agent owner", expected_revision: 1,
  });
  const agentRead = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "read", agent_id: "agent-a",
  });
  assert.equal((agentRead.rule as Record<string, unknown>).amount, 500);
  const otherRead = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "read", agent_id: "agent-b",
  });
  assert.equal((otherRead.rule as Record<string, unknown>).amount, 1000);
}));

test("lowering a ceiling needs explicit approval and removal restores inert behavior", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "soft", window: "24h", amount: 1000,
    owner_reference: "owner", expected_revision: 0,
  });
  await assert.rejects(
    () => manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "configure", execute: true,
      unit: "tokens", mode: "soft", window: "24h", amount: 400,
      owner_reference: "owner", expected_revision: 1,
    }),
    /owner-approved reduction/,
  );
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    remove: true, owner_reference: "owner", expected_revision: 1,
  });
  const read = await manageSpendCeiling({ runtime_root: root, goal_id: goal, operation: "read" });
  assert.equal(read.configured, false);
}));

test("hard mode never warns past unreadable or partial measurement", () => {
  const unreadable = evaluateSpendDecision({
    goalId: goal, agentId: null, rules: [rule({ unknown_spend: "admit_with_warning" })],
    observations: {}, launchBound: null,
  });
  assert.equal(unreadable.decision, "deny");
  assert.equal(unreadable.reason_code, "spend_measurement_unreadable");
  const partial = evaluateSpendDecision({
    goalId: goal, agentId: null, rules: [rule()],
    observations: {"": { unit: "tokens", observed: 20, coverage: "partial" }},
    launchBound: { unit: "tokens", amount: 60, source: "host", readback_id: "r1", advisory: false },
  });
  assert.equal(partial.decision, "deny");
  assert.equal(partial.reason_code, "spend_measurement_incomplete");
  const softPartial = evaluateSpendDecision({
    goalId: goal, agentId: null, rules: [rule({ mode: "soft" })],
    observations: {"": { unit: "tokens", observed: 20, coverage: "partial" }},
    launchBound: null,
  });
  assert.equal(softPartial.decision, "deny");
  assert.equal(softPartial.reason_code, "spend_measurement_incomplete");
  const softWarning = evaluateSpendDecision({
    goalId: goal, agentId: null,
    rules: [rule({ mode: "soft", unknown_spend: "admit_with_warning" })],
    observations: {"": { unit: "tokens", observed: 20, coverage: "partial" }},
    launchBound: null,
  });
  assert.equal(softWarning.decision, "admit");
  assert.equal(softWarning.warning, "spend_measurement_incomplete");
});

test("an agent rule cannot relax the Goal rule", () => {
  const goalRule = rule({ amount: 100 });
  const agentRule = rule({ agent_id: "agent-a", mode: "soft", amount: 500, revision: 2 });
  const decision = evaluateSpendDecision({
    goalId: goal, agentId: "agent-a", rules: [goalRule, agentRule],
    observations: {"": { unit: "tokens", observed: 90, coverage: "complete" },
      "agent-a": { unit: "tokens", observed: 90, coverage: "complete" }},
    launchBound: { unit: "tokens", amount: 20, source: "host", readback_id: "r1", advisory: false },
  });
  assert.equal(decision.decision, "deny");
  assert.equal(decision.reason_code, "spend_ceiling_exceeded");
});

test("configuring a weaker agent rule is rejected", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "goal owner", expected_revision: 0,
  });
  await assert.rejects(
    () => manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "configure", execute: true,
      agent_id: "agent-a", unit: "tokens", mode: "soft", window: "24h", amount: 500,
      owner_reference: "agent owner", expected_revision: 1,
    }),
    /cannot weaken the Goal ceiling/,
  );
}));

test("admit writes a reservation, replays it, and settle detects a breach", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  const input = {
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-1",
    observations: {"": { unit: "tokens", observed: 20, coverage: "complete" }},
    launch_bound: { unit: "tokens", amount: 60, source: "host", readback_id: "r1" },
  };
  const first = await manageSpendCeiling(input);
  assert.equal((first.decision as Record<string, unknown>).decision, "admit");
  assert.equal((first.reservation as Record<string, unknown>).state, "reserved");
  const replay = await manageSpendCeiling(input);
  assert.equal(replay.replay, true);
  const read = await manageSpendCeiling({ runtime_root: root, goal_id: goal, operation: "read" });
  assert.equal((read.outstanding_reserved as unknown[]).length, 1);
  const close = {
    runtime_root: root, goal_id: goal, operation: "settle", request_id: "req-1",
    run_id: "run-1", actual_amount: 75, terminal_evidence: "run usage row appended",
  };
  const settled = await manageSpendCeiling(close);
  assert.equal((settled.reservation as Record<string, unknown>).state, "breached");
  assert.equal(settled.reason_code, "spend_reservation_breach");
  const replayed = await manageSpendCeiling(close);
  assert.equal(replayed.replayed, true);
  assert.equal(replayed.reason_code, "spend_reservation_breach");
  assert.deepEqual(replayed.reservation, settled.reservation);
}));

test("terminal retries must match the saved operation and measured run", () => withRoot(async root => {
  const scope = {runtime_root: root, goal_id: goal};
  await manageSpendCeiling({...scope, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0});
  const path = spendCeilingStorePath(root, goal);
  for (const operation of ["release", "settle"]) {
    const request = {...scope, request_id: operation};
    await manageSpendCeiling({...request, operation: "admit",
      observations: {"": {unit: "tokens", observed: 0, coverage: "complete"}},
      launch_bound: {unit: "tokens", amount: 50, source: "host", readback_id: operation}});
    const release = {...request, operation: "release", terminal_evidence: "host never started"};
    const settle = {...request, operation: "settle", terminal_evidence: "usage captured",
      run_id: "measured", actual_amount: 30};
    const original = operation === "release" ? release : settle;
    const receipt = await manageSpendCeiling(original);
    const saved = await readFile(path);
    assert.deepEqual(await manageSpendCeiling(original), {...receipt, replayed: true});
    const conflicts = operation === "release" ? [settle] :
      [release, {...settle, run_id: "another"}, {...settle, actual_amount: 0}];
    for (const changed of conflicts) {
      await assert.rejects(manageSpendCeiling(changed), /conflicts with the recorded/);
    }
    assert.deepEqual(await readFile(path), saved);
  }
}));

test("a replay cannot restate a larger launch budget", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 1000,
    owner_reference: "owner", expected_revision: 0,
  });
  const admitted = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-retry",
    observations: {"": { unit: "tokens", observed: 0, coverage: "complete" }},
    launch_bound: {
      unit: "tokens", amount: 100, source: "host", readback_id: "host-spend-bound:turn",
      advisory: false,
    },
  });
  assert.equal((admitted.decision as Record<string, unknown>).decision, "admit");
  assert.equal((admitted.reservation as Record<string, unknown>).amount, 100);
  const bigger = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-retry",
    observations: {"": { unit: "tokens", observed: 0, coverage: "complete" }},
    launch_bound: {
      unit: "tokens", amount: 200, source: "host", readback_id: "host-spend-bound:turn",
      advisory: false,
    },
  });
  assert.equal(bigger.replay, true);
  assert.equal((bigger.decision as Record<string, unknown>).decision, "deny");
  assert.equal((bigger.decision as Record<string, unknown>).reason_code,
    "spend_launch_bound_replay_mismatch");
  const read = await manageSpendCeiling({ runtime_root: root, goal_id: goal, operation: "read" });
  assert.equal((read.outstanding_reserved as unknown[]).length, 1);
  const same = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-retry",
    observations: {"": { unit: "tokens", observed: 0, coverage: "complete" }},
    launch_bound: {
      unit: "tokens", amount: 100, source: "host", readback_id: "host-spend-bound:turn",
      advisory: false,
    },
  });
  assert.equal(same.replay, true);
  assert.equal((same.decision as Record<string, unknown>).decision, "admit");
}));

test("one reservation hands out one launch permit", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  const admitted = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-permit",
    observations: {"": { unit: "tokens", observed: 0, coverage: "complete" }},
    launch_bound: {
      unit: "tokens", amount: 100, source: "host",
      readback_id: "host-spend-bound:turn-permit", advisory: false,
    },
  });
  assert.equal((admitted.decision as Record<string, unknown>).decision, "admit");
  assert.equal((admitted.reservation as Record<string, unknown>).launch_dispatch, "pending");
  const permit = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "begin_launch", request_id: "req-permit",
  });
  assert.equal(permit.launch_allowed, true);
  assert.equal((permit.reservation as Record<string, unknown>).launch_dispatch, "issued");
  // A retry after a lost Host readback must not dispatch a second launch
  // against the same hold, and the hold itself stays reserved.
  const again = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "begin_launch", request_id: "req-permit",
  });
  assert.equal(again.launch_allowed, false);
  assert.equal(again.reason_code, "spend_launch_already_issued");
  assert.equal((again.reservation as Record<string, unknown>).state, "reserved");
  assert.equal((again.reservation as Record<string, unknown>).launch_dispatch, "issued");
  const read = await manageSpendCeiling({ runtime_root: root, goal_id: goal, operation: "read" });
  assert.equal((read.outstanding_reserved as unknown[]).length, 1);
  const released = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "release", request_id: "req-permit",
    terminal_evidence: "the Host never started and can no longer spend",
  });
  assert.equal((released.reservation as Record<string, unknown>).state, "released");
  const terminal = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "begin_launch", request_id: "req-permit",
  });
  assert.equal(terminal.launch_allowed, false);
  assert.equal(terminal.reason_code, "spend_reservation_terminal");
}));

test("concurrent begin_launch hands each hold at most one permit", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  const boundFor = (id: string) => ({
    unit: "tokens" as const, amount: 50, source: "host",
    readback_id: `host-spend-bound:${id}`, advisory: false,
  });
  const admit = (id: string) => manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: id,
    observations: {"": { unit: "tokens", observed: 0, coverage: "complete" }},
    launch_bound: boundFor(id),
  });
  for (const id of ["req-a", "req-b"]) {
    const admitted = await admit(id);
    assert.equal((admitted.decision as Record<string, unknown>).decision, "admit");
  }
  const permit = (id: string) => manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "begin_launch", request_id: id,
  });
  const dispatchOf = async () => {
    const read = await manageSpendCeiling({ runtime_root: root, goal_id: goal, operation: "read" });
    return Object.fromEntries((read.outstanding_reserved as Record<string, unknown>[])
      .map(r => [String(r.request_id), String(r.launch_dispatch)]));
  };
  // A/A: racing duplicates on one hold yield exactly one permit. The store
  // lock serializes the pending -> issued transition, so the loser reads the
  // committed `issued` record instead of granting the same hold again.
  const sameHold = await Promise.all([permit("req-a"), permit("req-a")]);
  assert.equal(sameHold.filter(r => r.launch_allowed === true).length, 1);
  for (const denied of sameHold.filter(r => r.launch_allowed !== true)) {
    assert.equal(denied.reason_code, "spend_launch_already_issued");
  }
  assert.deepEqual(await dispatchOf(), { "req-a": "issued", "req-b": "pending" });
  // A/B: racing claims on different holds each keep their own permit instead
  // of one writer overwriting the other's record.
  const distinct = await Promise.all([permit("req-b"), permit("req-b")]);
  assert.equal(distinct.filter(r => r.launch_allowed === true).length, 1);
  assert.deepEqual(await dispatchOf(), { "req-a": "issued", "req-b": "issued" });
  // Both holds remain reserved and neither permit was revoked by a racer.
  const read = await manageSpendCeiling({ runtime_root: root, goal_id: goal, operation: "read" });
  const holds = read.outstanding_reserved as Record<string, unknown>[];
  assert.equal(holds.length, 2);
  assert.equal(holds.every(h => h.state === "reserved"), true);
}));

test("a released hold cannot authorize a second launch at zero headroom", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  const bound = {
    unit: "tokens" as const, amount: 100, source: "host", readback_id: "host-spend-bound:turn-a",
    advisory: false,
  };
  const admitInput = {
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-a",
    observations: {"": { unit: "tokens", observed: 0, coverage: "complete" }},
    launch_bound: bound,
  };
  const first = await manageSpendCeiling(admitInput);
  assert.equal((first.decision as Record<string, unknown>).decision, "admit");
  const released = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "release", request_id: "req-a",
    terminal_evidence: "the Host never started and can no longer spend",
  });
  assert.equal((released.reservation as Record<string, unknown>).state, "released");
  const second = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-b",
    observations: {"": { unit: "tokens", observed: 0, coverage: "complete" }},
    launch_bound: { ...bound, readback_id: "host-spend-bound:turn-b" },
  });
  assert.equal((second.decision as Record<string, unknown>).decision, "admit");
  // Replaying A must read back its terminal receipt without handing the Host
  // a launch at the headroom B now holds.
  const retried = await manageSpendCeiling({
    ...admitInput,
    launch_bound: { ...bound, readback_id: "host-spend-bound:turn-a" },
  });
  assert.equal(retried.replay, true);
  const retriedDecision = retried.decision as Record<string, unknown>;
  assert.equal(retriedDecision.decision, "deny");
  assert.equal(retriedDecision.reason_code, "spend_reservation_terminal");
  const read = await manageSpendCeiling({ runtime_root: root, goal_id: goal, operation: "read" });
  const held = read.outstanding_reserved as Record<string, unknown>[];
  assert.equal(held.length, 1);
  assert.equal(held[0].request_id, "req-b");
  assert.equal(held[0].amount, 100);
}));

test("a settled reservation keeps headroom until its run usage is visible", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  const admitted = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-lag",
    observations: {"": {unit: "tokens", observed: 20, coverage: "complete"}},
    launch_bound: {unit: "tokens", amount: 50, source: "host", readback_id: "r1"},
  });
  assert.equal((admitted.decision as Record<string, unknown>).headroom_before, 80);
  const settled = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "settle", request_id: "req-lag",
    run_id: "run-lag", actual_amount: 50, terminal_evidence: "host run captured",
  });
  assert.equal((settled.reservation as Record<string, unknown>).usage_visible, false);
  // The usage row has not reached the index yet: the settled actual still holds.
  const lagging = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "preview",
    observations: {"": {unit: "tokens", observed: 20, coverage: "complete"}},
  });
  assert.equal((lagging.decision as Record<string, unknown>).headroom_before, 30);
  // The run's row is visible now: the hold releases and the aggregate counts it.
  const caughtUp = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "preview",
    observations: {"": {unit: "tokens", observed: 70, coverage: "complete"}},
    visible_run_usage: {"run-lag": {tokens: 50}},
  });
  assert.equal((caughtUp.decision as Record<string, unknown>).headroom_before, 30);
  const followUp = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-next",
    observations: {"": {unit: "tokens", observed: 70, coverage: "complete"}},
    visible_run_usage: {"run-lag": {tokens: 50}},
    launch_bound: {unit: "tokens", amount: 20, source: "host", readback_id: "r2"},
  });
  assert.equal((followUp.decision as Record<string, unknown>).decision, "admit");
  const read = await manageSpendCeiling({runtime_root: root, goal_id: goal, operation: "read"});
  const outstanding = read.outstanding_reserved as Array<Record<string, unknown>>;
  assert.deepEqual(outstanding.map(r => r.request_id), ["req-next"]);
}));

test("a settled run outside the rule window frees its hold", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  const admitted = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-old",
    observations: {"": {unit: "tokens", observed: 10, coverage: "complete"}},
    launch_bound: {unit: "tokens", amount: 50, source: "host", readback_id: "r1"},
  });
  assert.equal((admitted.decision as Record<string, unknown>).headroom_before, 90);
  // The run's row is in the index but older than the rule window, so the
  // window total can never count it: its hold must stop occupying headroom.
  const settled = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "settle", request_id: "req-old",
    run_id: "run-old", actual_amount: 50, terminal_evidence: "host run captured",
    observations: {"": {unit: "tokens", observed: 10, coverage: "complete"}},
    visible_run_usage: {"run-old": {tokens: 50, windows: {"24h": false}}},
  });
  assert.equal((settled.reservation as Record<string, unknown>).usage_visible, true);
  const preview = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "preview",
    observations: {"": {unit: "tokens", observed: 10, coverage: "complete"}},
  });
  assert.equal((preview.decision as Record<string, unknown>).headroom_before, 90);
  const followUp = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-next",
    observations: {"": {unit: "tokens", observed: 10, coverage: "complete"}},
    launch_bound: {unit: "tokens", amount: 70, source: "host", readback_id: "r2"},
  });
  assert.equal((followUp.decision as Record<string, unknown>).decision, "admit");
  assert.equal((followUp.decision as Record<string, unknown>).headroom_before, 90);
  // A run still inside the window keeps its hold until the same view already
  // counts it: the row alone is not proof the total includes its spend.
  const stillInside = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "settle", request_id: "req-next",
    run_id: "run-next", actual_amount: 60, terminal_evidence: "host run captured",
    observations: {"": {unit: "tokens", observed: 10, coverage: "complete"}},
    visible_run_usage: {"run-next": {tokens: 60, windows: {"24h": true}}},
  });
  assert.equal((stillInside.reservation as Record<string, unknown>).usage_visible, false);
  const lagging = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "preview",
    observations: {"": {unit: "tokens", observed: 10, coverage: "complete"}},
  });
  // A settled hold counts the settled 60, not the original 70 bound.
  assert.equal((lagging.decision as Record<string, unknown>).headroom_before, 30);
  const caughtUp = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "preview",
    observations: {"": {unit: "tokens", observed: 70, coverage: "complete"}},
    visible_run_usage: {"run-next": {tokens: 60, windows: {"24h": true}}},
  });
  assert.equal((caughtUp.decision as Record<string, unknown>).headroom_before, 30);
  const read = await manageSpendCeiling({runtime_root: root, goal_id: goal, operation: "read"});
  assert.deepEqual((read.outstanding_reserved as Record<string, unknown>[]).map(r => r.request_id),
    ["req-next"]);
}));

test("a Goal read releases a settled agent hold the Goal total counts", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, agent_id: "agent-a", operation: "configure",
    execute: true, unit: "tokens", mode: "hard", window: "24h", amount: 80,
    owner_reference: "owner", expected_revision: 1,
  });
  const admitted = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, agent_id: "agent-a", operation: "admit",
    request_id: "req-agent",
    observations: {
      "": {unit: "tokens", observed: 0, coverage: "complete"},
      "agent-a": {unit: "tokens", observed: 0, coverage: "complete"},
    },
    launch_bound: {unit: "tokens", amount: 60, source: "host", readback_id: "r1"},
  });
  assert.equal((admitted.decision as Record<string, unknown>).decision, "admit");
  const settled = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, agent_id: "agent-a", operation: "settle",
    request_id: "req-agent", run_id: "run-agent", actual_amount: 60,
    terminal_evidence: "host run captured",
    observations: {
      "": {unit: "tokens", observed: 0, coverage: "complete"},
      "agent-a": {unit: "tokens", observed: 0, coverage: "complete"},
    },
  });
  assert.equal((settled.reservation as Record<string, unknown>).usage_visible, false);
  // The row lands after settlement. A Goal read measures the same 60 and the
  // Goal observation covers every run, so it can release the agent's hold
  // even though it never measured the agent rule itself.
  const goalPreview = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "preview",
    observations: {"": {unit: "tokens", observed: 60, coverage: "complete"}},
    visible_run_usage: {"run-agent": {tokens: 60, windows: {"24h": true}}},
  });
  assert.equal((goalPreview.decision as Record<string, unknown>).headroom_before, 40);
  const followUp = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-goal",
    observations: {"": {unit: "tokens", observed: 60, coverage: "complete"}},
    visible_run_usage: {"run-agent": {tokens: 60, windows: {"24h": true}}},
    launch_bound: {unit: "tokens", amount: 30, source: "host", readback_id: "r2"},
  });
  assert.equal((followUp.decision as Record<string, unknown>).decision, "admit");
  assert.equal((followUp.decision as Record<string, unknown>).headroom_before, 40);
  const read = await manageSpendCeiling({runtime_root: root, goal_id: goal, operation: "read"});
  assert.deepEqual((read.outstanding_reserved as Record<string, unknown>[]).map(r => r.request_id),
    ["req-goal"]);
}));

test("a stale observation cannot pair with a hold another request released", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  const start = await manageSpendCeiling({runtime_root: root, goal_id: goal, operation: "read"});
  const pinned = start.settlement_revision as number;
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-lag",
    observations: {"": {unit: "tokens", observed: 20, coverage: "complete"}},
    expected_settlement_revision: pinned,
    launch_bound: {unit: "tokens", amount: 50, source: "host", readback_id: "r1"},
  });
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "settle", request_id: "req-lag",
    run_id: "run-lag", actual_amount: 50, terminal_evidence: "host run captured",
  });
  // Another request sees the run row, releases the hold and admits 10.
  const second = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-b",
    observations: {"": {unit: "tokens", observed: 70, coverage: "complete"}},
    visible_run_usage: {"run-lag": {tokens: 50}},
    expected_settlement_revision: pinned,
    launch_bound: {unit: "tokens", amount: 10, source: "host", readback_id: "r2"},
  });
  assert.equal((second.decision as Record<string, unknown>).decision, "admit");
  assert.equal(second.settlement_revision, pinned + 1);
  // The first request still holds its old observation (20). Pairing it with
  // the released store would grade 80 of headroom and admit 50 past the cap.
  await assert.rejects(
    manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-a",
      observations: {"": {unit: "tokens", observed: 20, coverage: "complete"}},
      expected_settlement_revision: pinned,
      launch_bound: {unit: "tokens", amount: 50, source: "host", readback_id: "r3"},
    }),
    /older settlement state/,
  );
  const read = await manageSpendCeiling({runtime_root: root, goal_id: goal, operation: "read"});
  assert.deepEqual((read.outstanding_reserved as Record<string, unknown>[]).map(r => r.request_id),
    ["req-b"]);
  // Re-reading the same view rejects the launch instead of persisting it.
  const retried = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-a",
    observations: {"": {unit: "tokens", observed: 70, coverage: "complete"}},
    expected_settlement_revision: read.settlement_revision as number,
    launch_bound: {unit: "tokens", amount: 50, source: "host", readback_id: "r3"},
  });
  assert.equal((retried.decision as Record<string, unknown>).decision, "deny");
  const after = await manageSpendCeiling({runtime_root: root, goal_id: goal, operation: "read"});
  assert.deepEqual((after.outstanding_reserved as Record<string, unknown>[]).map(r => r.request_id),
    ["req-b"]);
}));

test("a mixed read that releases the hold without counting it is refused", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-race",
    observations: {"": {unit: "tokens", observed: 20, coverage: "complete"}},
    launch_bound: {unit: "tokens", amount: 50, source: "host", readback_id: "r1"},
  });
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "settle", request_id: "req-race",
    run_id: "run-race", actual_amount: 50, terminal_evidence: "host run captured",
  });
  // The window total excludes run-race, but its own row is visible: the two
  // reads disagree, so the settled 50 must keep occupying headroom.
  const mixed = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-race-next",
    observations: {"": {unit: "tokens", observed: 20, coverage: "complete"}},
    visible_run_usage: {"run-race": {tokens: 50}},
    launch_bound: {unit: "tokens", amount: 50, source: "host", readback_id: "r2"},
  });
  assert.equal((mixed.decision as Record<string, unknown>).decision, "deny");
  assert.equal((mixed.decision as Record<string, unknown>).reason_code, "spend_ceiling_exceeded");
  const read = await manageSpendCeiling({runtime_root: root, goal_id: goal, operation: "read"});
  assert.deepEqual((read.outstanding_reserved as Record<string, unknown>[]).map(r => r.request_id),
    ["req-race"]);
  assert.equal((read.outstanding_reserved as Record<string, unknown>[])[0].usage_visible, false);
  // One consistent view counts the run once: the hold releases, and the
  // aggregate that graded the decision already contains the same 50.
  const consistent = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-race-next",
    observations: {"": {unit: "tokens", observed: 70, coverage: "complete"}},
    visible_run_usage: {"run-race": {tokens: 50}},
    launch_bound: {unit: "tokens", amount: 20, source: "host", readback_id: "r2"},
  });
  assert.equal((consistent.decision as Record<string, unknown>).decision, "admit");
  assert.equal((consistent.decision as Record<string, unknown>).headroom_before, 30);
}));

test("settlement rejects an actual amount the run's usage does not back", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-mismatch",
    observations: {"": {unit: "tokens", observed: 20, coverage: "complete"}},
    launch_bound: {unit: "tokens", amount: 50, source: "host", readback_id: "r1"},
  });
  await assert.rejects(
    () => manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "settle", request_id: "req-mismatch",
      run_id: "run-mismatch", actual_amount: 50,
      visible_run_usage: {"run-mismatch": {tokens: 40}},
      terminal_evidence: "host run captured",
    }),
    /does not match the run's measured usage/,
  );
  const read = await manageSpendCeiling({runtime_root: root, goal_id: goal, operation: "read"});
  const outstanding = read.outstanding_reserved as Array<Record<string, unknown>>;
  assert.equal(outstanding[0].state, "reserved");
}));

test("a second admission is denied while an unmatched reservation holds headroom", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  const first = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-1",
    observations: {"": { unit: "tokens", observed: 20, coverage: "complete" }},
    launch_bound: { unit: "tokens", amount: 60, source: "host", readback_id: "r1" },
  });
  assert.equal((first.decision as Record<string, unknown>).decision, "admit");
  const second = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-2",
    observations: {"": { unit: "tokens", observed: 20, coverage: "complete" }},
    launch_bound: { unit: "tokens", amount: 60, source: "host", readback_id: "r2" },
  });
  assert.equal((second.decision as Record<string, unknown>).decision, "deny");
  assert.equal((second.decision as Record<string, unknown>).reason_code, "spend_ceiling_exceeded");
  const released = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "release", request_id: "req-1",
    terminal_evidence: "host confirmed the launch never started",
  });
  assert.equal((released.reservation as Record<string, unknown>).state, "released");
  const retried = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-3",
    observations: {"": { unit: "tokens", observed: 20, coverage: "complete" }},
    launch_bound: { unit: "tokens", amount: 60, source: "host", readback_id: "r3" },
  });
  assert.equal((retried.decision as Record<string, unknown>).decision, "admit");
}));

test("a Goal reservation constrains every agent scope", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  const first = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, agent_id: "agent-a", operation: "admit",
    request_id: "req-a", observations: {"": { unit: "tokens", observed: 0, coverage: "complete" }},
    launch_bound: { unit: "tokens", amount: 60, source: "host", readback_id: "ra" },
  });
  assert.equal((first.decision as Record<string, unknown>).decision, "admit");
  const second = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, agent_id: "agent-b", operation: "admit",
    request_id: "req-b", observations: {"": { unit: "tokens", observed: 0, coverage: "complete" }},
    launch_bound: { unit: "tokens", amount: 60, source: "host", readback_id: "rb" },
  });
  assert.equal((second.decision as Record<string, unknown>).decision, "deny");
  assert.equal((second.decision as Record<string, unknown>).reason_code,
    "spend_ceiling_exceeded");
}));

test("preview and admission account for stacked reservations", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "goal owner", expected_revision: 0,
  });
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, agent_id: "agent-a", operation: "configure",
    execute: true, unit: "tokens", mode: "hard", window: "24h", amount: 90,
    owner_reference: "agent owner", expected_revision: 1,
  });
  const admitted = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, agent_id: "agent-a", operation: "admit",
    request_id: "req-a", observations: {"": { unit: "tokens", observed: 0, coverage: "complete" },
      "agent-a": { unit: "tokens", observed: 0, coverage: "complete" }},
    launch_bound: { unit: "tokens", amount: 60, source: "host", readback_id: "ra" },
  });
  assert.equal((admitted.decision as Record<string, unknown>).decision, "admit");
  const second = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, agent_id: "agent-a", operation: "admit",
    request_id: "req-b", observations: {"": { unit: "tokens", observed: 0, coverage: "complete" }, "agent-a": { unit: "tokens", observed: 0, coverage: "complete" }},
    launch_bound: { unit: "tokens", amount: 60, source: "host", readback_id: "rb" },
  });
  assert.equal((second.decision as Record<string, unknown>).decision, "deny");
  const preview = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, agent_id: "agent-a", operation: "preview",
    observations: {"": { unit: "tokens", observed: 0, coverage: "complete" }, "agent-a": { unit: "tokens", observed: 0, coverage: "complete" }},
    launch_bound: { unit: "tokens", amount: 30, source: "host", readback_id: "rc" },
  });
  assert.equal((preview.decision as Record<string, unknown>).decision, "admit");
  const tooMuch = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, agent_id: "agent-a", operation: "preview",
    observations: {"": { unit: "tokens", observed: 0, coverage: "complete" }, "agent-a": { unit: "tokens", observed: 0, coverage: "complete" }},
    launch_bound: { unit: "tokens", amount: 50, source: "host", readback_id: "rd" },
  });
  assert.equal((tooMuch.decision as Record<string, unknown>).decision, "deny");
}));

test("soft admission without a bound survives a store round trip", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "soft", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  const admitted = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "soft-1",
    observations: {"": { unit: "tokens", observed: 10, coverage: "complete" }},
  });
  assert.equal((admitted.decision as Record<string, unknown>).decision, "admit");
  assert.equal((admitted.reservation as Record<string, unknown>).amount, 0);
  const read = await manageSpendCeiling({ runtime_root: root, goal_id: goal, operation: "read" });
  assert.equal((read.outstanding_reserved as unknown[]).length, 1);
}));

test("concurrent admission writes one reservation and denies the other", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  const input = (requestId: string) => ({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: requestId,
    observations: {"": { unit: "tokens", observed: 0, coverage: "complete" }},
    launch_bound: { unit: "tokens", amount: 60, source: "host", readback_id: requestId },
  });
  const [first, second] = await Promise.all([
    manageSpendCeiling(input("concurrent-a")),
    manageSpendCeiling(input("concurrent-b")),
  ]);
  const decisions = [first, second].map(result => (result.decision as Record<string, unknown>).decision);
  assert.deepEqual(decisions.sort(), ["admit", "deny"]);
  const read = await manageSpendCeiling({ runtime_root: root, goal_id: goal, operation: "read" });
  assert.equal((read.outstanding_reserved as unknown[]).length, 1);
}));

test("each rule reads its own scope and window observation", () => {
  const goalRule = rule({ amount: 100, window: "7d" });
  const agentRule = rule({ agent_id: "agent-a", amount: 100, window: "24h", revision: 2 });
  const admitted = evaluateSpendDecision({
    goalId: goal, agentId: "agent-a", rules: [goalRule, agentRule],
    observations: {
      "": { unit: "tokens", observed: 85, coverage: "complete" },
      "agent-a": { unit: "tokens", observed: 5, coverage: "complete" },
    },
    launchBound: { unit: "tokens", amount: 10, source: "host", readback_id: "r1", advisory: false },
  });
  assert.equal(admitted.decision, "admit");
  assert.equal(admitted.window, "7d");
  assert.equal(admitted.headroom_before, 15);
  const denied = evaluateSpendDecision({
    goalId: goal, agentId: "agent-a", rules: [goalRule, agentRule],
    observations: {
      "": { unit: "tokens", observed: 85, coverage: "complete" },
      "agent-a": { unit: "tokens", observed: 5, coverage: "complete" },
    },
    launchBound: { unit: "tokens", amount: 20, source: "host", readback_id: "r2", advisory: false },
  });
  assert.equal(denied.decision, "deny");
  assert.equal(denied.reason_code, "spend_ceiling_exceeded");
  assert.equal(denied.window, "7d");
});

test("a missing scope observation is unknown, never another scope's spend", () => {
  const decision = evaluateSpendDecision({
    goalId: goal, agentId: "agent-a",
    rules: [rule({ amount: 100 }), rule({ agent_id: "agent-a", amount: 90, revision: 2 })],
    observations: { "agent-a": { unit: "tokens", observed: 5, coverage: "complete" } },
    launchBound: { unit: "tokens", amount: 10, source: "host", readback_id: "r1", advisory: false },
  });
  assert.equal(decision.decision, "deny");
  assert.equal(decision.reason_code, "spend_measurement_unreadable");
});

test("a soft admission settles without claiming a bound was breached", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "soft", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  const admitted = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "soft-settle",
    observations: { "": { unit: "tokens", observed: 10, coverage: "complete" } },
  });
  assert.equal((admitted.reservation as Record<string, unknown>).bounded, false);
  const settled = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "settle", request_id: "soft-settle",
    run_id: "run-soft", actual_amount: 10, terminal_evidence: "run usage row appended",
  });
  assert.equal(settled.reason_code, undefined);
  assert.equal((settled.reservation as Record<string, unknown>).state, "settled");
  const replay = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "soft-settle",
    observations: { "": { unit: "tokens", observed: 10, coverage: "complete" } },
  });
  assert.equal((replay.decision as Record<string, unknown>).warning, null);
  assert.equal((replay.decision as Record<string, unknown>).launch_bound, null);
}));

test("a Goal readback lists reservations held through an agent rule", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 1000,
    owner_reference: "goal owner", expected_revision: 0,
  });
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, agent_id: "agent-a", operation: "configure",
    execute: true, unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "agent owner", expected_revision: 1,
  });
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, agent_id: "agent-a", operation: "admit",
    request_id: "req-a",
    observations: { "": { unit: "tokens", observed: 0, coverage: "complete" },
      "agent-a": { unit: "tokens", observed: 0, coverage: "complete" } },
    launch_bound: { unit: "tokens", amount: 40, source: "host", readback_id: "ra" },
  });
  const read = await manageSpendCeiling({ runtime_root: root, goal_id: goal, operation: "read" });
  assert.equal((read.outstanding_reserved as unknown[]).length, 1);
  assert.equal(read.enforcement, "manual_admission");
}));

test("a Goal ceiling cannot drop below an agent ceiling without approval", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "goal owner", expected_revision: 0,
  });
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, agent_id: "agent-a", operation: "configure",
    execute: true, unit: "tokens", mode: "hard", window: "24h", amount: 50,
    owner_reference: "agent owner", expected_revision: 1,
  });
  await assert.rejects(
    () => manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "configure", execute: true,
      unit: "tokens", mode: "hard", window: "24h", amount: 40,
      owner_reference: "goal owner", expected_revision: 2,
    }),
    /owner-approved reduction/,
  );
  const approved = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 40,
    owner_reference: "goal owner", expected_revision: 2, approve_reduction: true,
  });
  assert.equal(approved.written, true);
}));

test("owner approval lowers a ceiling but never licenses an agent rule to weaken it", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "goal owner", expected_revision: 0,
  });
  await assert.rejects(
    () => manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "configure", execute: true,
      agent_id: "agent-a", unit: "tokens", mode: "soft", window: "24h", amount: 500,
      owner_reference: "agent owner", expected_revision: 1, approve_reduction: true,
    }),
    /cannot weaken the Goal ceiling/,
  );
}));

test("stacked rules in different units cannot hold one bound", () => {
  const decision = evaluateSpendDecision({
    goalId: goal, agentId: "agent-a",
    rules: [rule({ amount: 100 }), rule({ agent_id: "agent-a", unit: "usd", amount: 5, revision: 2 })],
    observations: {
      "": { unit: "tokens", observed: 10, coverage: "complete" },
      "agent-a": { unit: "usd", observed: 1, coverage: "complete" },
    },
    launchBound: { unit: "tokens", amount: 10, source: "host", readback_id: "r1", advisory: false },
  });
  assert.equal(decision.decision, "deny");
  assert.equal(decision.reason_code, "spend_launch_bound_unit_mismatch");
});

test("a policy change between observation and reservation is rejected", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "7d", amount: 100,
    owner_reference: "owner", expected_revision: 1,
  });
  await assert.rejects(
    () => manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "admit", request_id: "stale-window",
      // The observation was measured against the 24h policy (revision 1).
      observations: {"": { unit: "tokens", observed: 10, coverage: "complete" }},
      rule_bindings: {"": { revision: 1, window: "24h", unit: "tokens", amount: 100, mode: "hard" }},
      launch_bound: { unit: "tokens", amount: 20, source: "host", readback_id: "r1" },
    }),
    /different ceiling policy/,
  );
  const read = await manageSpendCeiling({ runtime_root: root, goal_id: goal, operation: "read" });
  assert.equal((read.outstanding_reserved as unknown[]).length, 0);
  assert.equal(read.configuration_revision, 2);
}));

test("matching rule bindings still admit against the current policy", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  const admitted = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "bound-ok",
    observations: {"": { unit: "tokens", observed: 10, coverage: "complete" }},
    rule_bindings: {"": { revision: 1, window: "24h", unit: "tokens", amount: 100, mode: "hard" }},
    launch_bound: { unit: "tokens", amount: 20, source: "host", readback_id: "r1" },
  });
  assert.equal((admitted.decision as Record<string, unknown>).decision, "admit");
}));

test("replay returns the first soft-warning decision unchanged", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "soft", window: "24h", amount: 100,
    unknown_spend: "admit_with_warning",
    owner_reference: "owner", expected_revision: 0,
  });
  const input = {
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "soft-warn",
    observations: {"": { unit: "tokens", observed: 5, coverage: "partial" as const }},
  };
  const first = await manageSpendCeiling(input);
  const firstDecision = first.decision as Record<string, unknown>;
  assert.equal(firstDecision.decision, "admit");
  assert.equal(firstDecision.warning, "spend_measurement_incomplete");
  assert.equal(firstDecision.mode, "soft");
  assert.equal(firstDecision.window, "24h");
  assert.equal(firstDecision.observed, 5);
  assert.equal(firstDecision.coverage, "partial");
  // A second process loads the store from disk before replaying the request.
  const replay = await manageSpendCeiling(input);
  assert.equal(replay.replay, true);
  const replayDecision = replay.decision as Record<string, unknown>;
  assert.equal(replayDecision.warning, firstDecision.warning);
  assert.equal(replayDecision.mode, firstDecision.mode);
  assert.equal(replayDecision.window, firstDecision.window);
  assert.equal(replayDecision.observed, firstDecision.observed);
  assert.equal(replayDecision.coverage, firstDecision.coverage);
  const read = await manageSpendCeiling({ runtime_root: root, goal_id: goal, operation: "read" });
  assert.equal((read.outstanding_reserved as unknown[]).length, 1);
}));

test("a pending soft admission cannot launch after the policy turns hard", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "soft", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  const admission = {
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "soft-to-hard",
    observations: {"": { unit: "tokens", observed: 10, coverage: "complete" as const }},
  };
  const admitted = await manageSpendCeiling(admission);
  assert.equal((admitted.decision as Record<string, unknown>).decision, "admit");
  assert.equal((admitted.decision as Record<string, unknown>).mode, "soft");
  assert.equal((admitted.reservation as Record<string, unknown>).launch_dispatch, "pending");

  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 1,
  });
  // Replaying admit still returns the first receipt, so a retry after the
  // interruption can read what was admitted with zero extra spend.
  const replay = await manageSpendCeiling(admission);
  assert.equal(replay.replay, true);
  assert.equal((replay.decision as Record<string, unknown>).mode, "soft");

  const storePath = spendCeilingStorePath(root, goal);
  const before = await readFile(storePath);
  const permit = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "begin_launch", request_id: "soft-to-hard",
  });
  assert.equal(permit.launch_allowed, false);
  assert.equal(permit.reason_code, "spend_launch_policy_changed");
  assert.equal((permit.reservation as Record<string, unknown>).state, "reserved");
  assert.equal((permit.reservation as Record<string, unknown>).launch_dispatch, "pending");
  assert.deepEqual(await readFile(storePath), before);
}));

test("a same-mode rule revision also refuses the pending launch permit", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "soft", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  const admitted = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "soft-revision",
    observations: {"": { unit: "tokens", observed: 10, coverage: "complete" }},
  });
  assert.equal((admitted.reservation as Record<string, unknown>).launch_dispatch, "pending");
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "soft", window: "24h", amount: 200,
    owner_reference: "owner", expected_revision: 1,
  });
  const permit = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "begin_launch", request_id: "soft-revision",
  });
  assert.equal(permit.launch_allowed, false);
  assert.equal(permit.reason_code, "spend_launch_policy_changed");
}));

test("an unchanged soft admission issues exactly one launch permit", () => withRoot(async root => {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "soft", window: "24h", amount: 100,
    owner_reference: "owner", expected_revision: 0,
  });
  const admitted = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "soft-stable",
    observations: {"": { unit: "tokens", observed: 10, coverage: "complete" }},
  });
  assert.equal((admitted.reservation as Record<string, unknown>).launch_dispatch, "pending");
  const first = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "begin_launch", request_id: "soft-stable",
  });
  assert.equal(first.launch_allowed, true);
  assert.equal((first.reservation as Record<string, unknown>).state, "reserved");
  assert.equal((first.reservation as Record<string, unknown>).launch_dispatch, "issued");
  const again = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "begin_launch", request_id: "soft-stable",
  });
  assert.equal(again.launch_allowed, false);
  assert.equal(again.reason_code, "spend_launch_already_issued");
  assert.equal((again.reservation as Record<string, unknown>).launch_dispatch, "issued");
}));

test("legacy holds without dispatch tracking remain consumed", () => withRoot(async root => {
  const storePath = spendCeilingStorePath(root, goal);
  await mkdir(dirname(storePath), { recursive: true });
  await writeFile(storePath, JSON.stringify({
    schema_version: "spend_ceiling_store_v0",
    goal_id: goal,
    revision: 1,
    settlement_revision: 0,
    rules: [rule()],
    reservations: [{
      request_id: "legacy-hold",
      goal_id: goal,
      agent_id: null,
      unit: "tokens",
      amount: 10,
      state: "reserved",
      bounded: true,
      created_at: "2026-01-01T00:00:00.000Z",
    }],
  }));
  const permit = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "begin_launch", request_id: "legacy-hold",
  });
  assert.equal(permit.launch_allowed, false);
  assert.equal(permit.reason_code, "spend_launch_already_issued");
  assert.equal((permit.reservation as Record<string, unknown>).launch_dispatch, "issued");
}));

const LAUNCHER_PROFILE = {id: "launcher:" + "a".repeat(64), unit: "tokens" as const};
const OTHER_LAUNCHER_PROFILE = {id: "launcher:" + "b".repeat(64), unit: "tokens" as const};

async function configureHardBound(root: string, amount = 100): Promise<void> {
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "configure", execute: true,
    unit: "tokens", mode: "hard", window: "24h", amount,
    owner_reference: "owner", expected_revision: 0,
  });
}

function bounded(amount: number,
  profile: {id: string; unit: "tokens"} = LAUNCHER_PROFILE) {
  return {
    unit: "tokens" as const, amount, source: "host",
    readback_id: `host-spend-bound:${amount}`, advisory: false,
    launcher_profile: profile,
  };
}

function settledView(runId: string, tokens: number, total: number) {
  return {
    observations: {"": {unit: "tokens", observed: total, coverage: "complete"}},
    visible_run_usage: {[runId]: {tokens, windows: {"24h": true}}},
  };
}

test("one measured run can settle only one reservation, even when callers race", () => withRoot(async root => {
  await configureHardBound(root);
  const scope = {runtime_root: root, goal_id: goal};
  for (const request_id of ["a", "b"]) {
    await manageSpendCeiling({...scope, operation: "admit", request_id,
      launch_bound: {...bounded(40), readback_id: request_id},
      observations: {"": {unit: "tokens", observed: 0, coverage: "complete"}}});
  }
  const settle = (request_id: string, run_id: string, total = 40) => manageSpendCeiling({
    ...scope, operation: "settle", request_id, run_id, actual_amount: 40,
    terminal_evidence: "host receipt", ...settledView(run_id, 40, total),
  });
  const attempts = await Promise.allSettled([settle("a", "run-1"), settle("b", "run-1")]);
  assert.equal(attempts.filter(r => r.status === "fulfilled").length, 1);
  const [winner, other] = attempts[0].status === "fulfilled" ? ["a", "b"] : ["b", "a"];
  const path = spendCeilingStorePath(root, goal);
  const saved = await readFile(path);
  assert.equal((await settle(winner, "run-1")).replayed, true);
  await assert.rejects(settle(other, "run-1"), /run_id.*another reservation/);
  assert.deepEqual(await readFile(path), saved);

  const next = await manageSpendCeiling({...scope, operation: "admit", request_id: "next",
    launch_bound: bounded(30), ...settledView("run-1", 40, 40)});
  const decision = next.decision as Record<string, unknown>;
  assert.equal(decision.decision, "deny");
  assert.equal(decision.headroom_before, 20);
  assert.deepEqual((await settle(other, "run-2", 80)).outstanding_reserved, []);
}));

test("ambiguous historical settlements cannot both release against one late row", () => withRoot(async root => {
  await configureHardBound(root);
  const scope = {runtime_root: root, goal_id: goal};
  const path = spendCeilingStorePath(root, goal);
  const store = JSON.parse(await readFile(path, "utf8"));
  store.reservations = ["a", "b"].map(request_id => ({
    request_id, goal_id: goal, state: "settled", unit: "tokens", amount: 40,
    actual: 40, run_id: "shared", usage_visible: false, created_at: "2026-01-01T00:00:00Z",
  }));
  for (const firstVisible of [false, true]) {
    store.reservations[0].usage_visible = firstVisible;
    await writeFile(path, JSON.stringify(store));
    const preview = await manageSpendCeiling({...scope, operation: "preview",
      launch_bound: bounded(30), ...settledView("shared", 40, 40)});
    assert.equal((preview.decision as Record<string, unknown>).decision, "deny");
    assert.equal((preview.outstanding_reserved as unknown[]).length, firstVisible ? 1 : 2);
  }
}));

test("a measured launcher breach blocks the next hard-mode permit until requalified",
  () => withRoot(async root => {
    await configureHardBound(root);
    const admitted = await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-a",
      observations: {"": {unit: "tokens", observed: 0, coverage: "complete"}},
      launch_bound: bounded(10),
    });
    assert.equal((admitted.decision as Record<string, unknown>).decision, "admit");
    assert.deepEqual((admitted.reservation as Record<string, unknown>).launch_profile,
      LAUNCHER_PROFILE);
    const permit = await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "begin_launch", request_id: "req-a",
    });
    assert.equal(permit.launch_allowed, true);
    const breach = await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "settle", request_id: "req-a",
      run_id: "run-a", actual_amount: 12, terminal_evidence: "host usage row",
      ...settledView("run-a", 12, 12),
    });
    assert.equal(breach.reason_code, "spend_reservation_breach");
    const read = await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "read",
    });
    const unqualified = read.unqualified_launchers as Record<string, unknown>[];
    assert.equal(unqualified.length, 1);
    assert.equal(unqualified[0].profile_id, LAUNCHER_PROFILE.id);
    assert.equal((unqualified[0].breach as Record<string, unknown>).actual, 12);
    // A new Turn with the same launcher and declaration is refused before any
    // reservation is written, even though its own history rows are complete.
    const denied = await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-b",
      observations: {"": {unit: "tokens", observed: 12, coverage: "complete"}},
      launch_bound: bounded(10),
    });
    assert.equal((denied.decision as Record<string, unknown>).decision, "deny");
    assert.equal((denied.decision as Record<string, unknown>).reason_code,
      "spend_launch_launcher_unqualified");
    // The settled run's usage is visible in this view, so its hold released:
    // the remaining headroom (88 tokens against a 10-token bound) is enough.
    // Only the launcher disqualification refuses the new Turn.
    assert.deepEqual((denied.outstanding_reserved as Record<string, unknown>[])
      .map(r => r.request_id), []);
    const other = await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-other",
      observations: {"": {unit: "tokens", observed: 12, coverage: "complete"}},
      launch_bound: bounded(10, OTHER_LAUNCHER_PROFILE),
    });
    assert.equal((other.decision as Record<string, unknown>).decision, "admit");
    const requalified = await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "requalify_launcher",
      launcher_profile: LAUNCHER_PROFILE,
      owner_reference: "owner revalidation",
      requalification_evidence: "host smoke run applied and echoed the 10-token bound",
    });
    assert.equal((requalified.requalified as Record<string, unknown>).requalification
      != null, true);
    const after = await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "read",
    });
    assert.deepEqual(after.unqualified_launchers, []);
    const readmitted = await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-b",
      observations: {"": {unit: "tokens", observed: 12, coverage: "complete"}},
      launch_bound: bounded(10),
    });
    assert.equal((readmitted.decision as Record<string, unknown>).decision, "admit");
  }));

test("a breach refuses a permit already pending for the same launcher profile",
  () => withRoot(async root => {
    await configureHardBound(root);
    await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-pending",
      observations: {"": {unit: "tokens", observed: 0, coverage: "complete"}},
      launch_bound: bounded(10),
    });
    await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-breached",
      observations: {"": {unit: "tokens", observed: 0, coverage: "complete"}},
      launch_bound: bounded(10),
    });
    const permit = await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "begin_launch", request_id: "req-breached",
    });
    assert.equal(permit.launch_allowed, true);
    await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "settle", request_id: "req-breached",
      run_id: "run-b", actual_amount: 12, terminal_evidence: "host usage row",
      ...settledView("run-b", 12, 12),
    });
    const refused = await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "begin_launch", request_id: "req-pending",
    });
    assert.equal(refused.launch_allowed, false);
    assert.equal(refused.reason_code, "spend_launch_launcher_unqualified");
    const read = await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "read",
    });
    const pending = (read.outstanding_reserved as Record<string, unknown>[])
      .find(r => r.request_id === "req-pending");
    assert.equal(pending?.launch_dispatch, "pending");
    assert.equal((pending?.launch_profile as Record<string, unknown> | undefined)?.id,
      LAUNCHER_PROFILE.id);
    await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "requalify_launcher",
      launcher_profile: LAUNCHER_PROFILE,
      owner_reference: "owner revalidation",
      requalification_evidence: "host smoke run applied and echoed the 10-token bound",
    });
    const issued = await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "begin_launch", request_id: "req-pending",
    });
    assert.equal(issued.launch_allowed, true);
  }));

test("a launcher that settles inside its bound stays eligible", () => withRoot(async root => {
  await configureHardBound(root);
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-a",
    observations: {"": {unit: "tokens", observed: 0, coverage: "complete"}},
    launch_bound: bounded(12),
  });
  await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "begin_launch", request_id: "req-a",
  });
  const settled = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "settle", request_id: "req-a",
    run_id: "run-a", actual_amount: 12, terminal_evidence: "host usage row",
    ...settledView("run-a", 12, 12),
  });
  assert.equal(settled.reason_code, undefined);
  assert.equal((settled.reservation as Record<string, unknown>).state, "settled");
  const read = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "read",
  });
  assert.deepEqual(read.unqualified_launchers, []);
  const admitted = await manageSpendCeiling({
    runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-b",
    observations: {"": {unit: "tokens", observed: 12, coverage: "complete"}},
    launch_bound: bounded(12),
  });
    assert.equal((admitted.decision as Record<string, unknown>).decision, "admit");
    assert.equal((await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "begin_launch", request_id: "req-b",
    })).launch_allowed, true);
  }));

test("an executable bound without a launcher profile cannot bypass a disqualification",
  () => withRoot(async root => {
    await configureHardBound(root);
    await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-a",
      observations: {"": {unit: "tokens", observed: 0, coverage: "complete"}},
      launch_bound: bounded(10),
    });
    await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "begin_launch", request_id: "req-a",
    });
    await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "settle", request_id: "req-a",
      run_id: "run-a", actual_amount: 12, terminal_evidence: "host usage row",
      ...settledView("run-a", 12, 12),
    });
    const unprofiled = await manageSpendCeiling({
      runtime_root: root, goal_id: goal, operation: "admit", request_id: "req-unprofiled",
      observations: {"": {unit: "tokens", observed: 12, coverage: "complete"}},
      launch_bound: {unit: "tokens", amount: 10, source: "manual", readback_id: "manual-1"},
    });
    assert.equal((unprofiled.decision as Record<string, unknown>).decision, "deny");
    assert.equal((unprofiled.decision as Record<string, unknown>).reason_code,
      "spend_launch_launcher_unqualified");
  }));
