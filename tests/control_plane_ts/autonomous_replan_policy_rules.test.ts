import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";

import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  ensureReplanNoveltyPolicy,
  evaluateAutonomousReplanPolicy,
  extraFieldsForSummary,
  pythonCanonicalJsonDumps,
  recommendedActionForSummary,
  summarizeTriggerEvidence,
  todoActionsForSummary,
} from "../../loopx/control_plane/work_items/autonomous_replan_policy_rules.ts";

test("pythonCanonicalJsonDumps matches Python ensure_ascii=True sorted JSON format for obligation digest", () => {
  const payload = {
    schema_version: "autonomous_replan_obligation_v0",
    agent_id: "antigravity",
    frontier_identity: "测试:frontier",
    rearmed_after_obligation_id: null,
    trigger_identity: [
      {
        kind: "goal_acceptance_stale",
        frontier_identity: "acc:1",
        frontier_revision: "rev-2",
        agent_id: "antigravity",
      },
    ],
  };
  const encoded = pythonCanonicalJsonDumps(payload);
  assert.equal(encoded.includes("\\u6d4b\\u8bd5"), true);
  assert.equal(encoded.includes('", "'), true);
  assert.equal(encoded.includes('": "'), true);

  const expectedDigest = `replan-${createHash("sha256").update(encoded, "utf8").digest("hex").slice(0, 16)}`;
  const rawObligation = {
    schema_version: "autonomous_replan_obligation_v0",
    agent_id: "antigravity",
    frontier_identity: "测试:frontier",
    rearmed_after_obligation_id: "invalid-id",
    triggers: [
      {
        kind: "goal_acceptance_stale",
        frontier_identity: "acc:1",
        frontier_revision: "rev-2",
        legacy_frontier_revision: "rev-1",
        agent_id: "antigravity",
      },
    ],
  };
  const snapshot = JSON.stringify(rawObligation);
  const normalized = ensureReplanNoveltyPolicy(rawObligation);

  assert.equal(JSON.stringify(rawObligation), snapshot);
  assert.equal(normalized.obligation_id, expectedDigest);
  assert.equal(Object.hasOwn(normalized, "rearmed_after_obligation_id"), false);
  assert.match(String(normalized.legacy_obligation_id), /^replan-[a-f0-9]{16}$/);
  assert.notEqual(normalized.legacy_obligation_id, normalized.obligation_id);
  assert.match(String(normalized.recommended_action), /host-projected coverage ledger/);
});

test("pythonCanonicalJsonDumps and ensureReplanNoveltyPolicy escape U+007F DEL identically to Python ensure_ascii=True", () => {
  const encodedDel = pythonCanonicalJsonDumps({
    schema_version: "autonomous_replan_obligation_v0",
    agent_id: "agent-1",
    frontier_identity: "target-\x7f-del",
    rearmed_after_obligation_id: null,
    trigger_identity: [
      {
        kind: "monitor_no_change_streak",
        monitor_target_id: "target-\x7f-del",
      },
    ],
  });
  assert.equal(encodedDel.includes("\\u007f"), true);
  assert.equal(encodedDel.includes("\x7f"), false);

  const expectedDigest = `replan-${createHash("sha256").update(encodedDel, "utf8").digest("hex").slice(0, 16)}`;
  assert.equal(expectedDigest, "replan-499d21c4ce9ecccf");

  const normalized = ensureReplanNoveltyPolicy({
    schema_version: "autonomous_replan_obligation_v0",
    agent_id: "agent-1",
    frontier_identity: "target-\x7f-del",
    triggers: [
      {
        kind: "monitor_no_change_streak",
        monitor_target_id: "target-\x7f-del",
      },
    ],
  });
  assert.equal(normalized.obligation_id, "replan-499d21c4ce9ecccf");
});

test("summarizeTriggerEvidence, todoActions, recommendedAction, and extraFields handle all trigger families and malformed run_count", () => {
  const deadSummary = summarizeTriggerEvidence([
    { kind: "dead_monitor_repeat", monitor_target_id: "mon-1", run_count: 6 },
    { kind: "no_progress_streak", agent_id: "antigravity" },
    { kind: "periodic_review", agent_id: "antigravity" },
  ]);
  assert.deepEqual(deadSummary.agent_ids, ["antigravity"]);
  assert.equal(deadSummary.has_stall_loop, true);
  assert.equal(deadSummary.has_periodic_review, true);
  assert.match(recommendedActionForSummary(deadSummary), /dead monitor loop/);
  assert.equal(extraFieldsForSummary(deadSummary).frontier_identity, "mon-1");

  const actions = todoActionsForSummary(deadSummary, "Inspect mon-1", "P0");
  assert.equal(actions.length, 3);
  assert.equal(actions[0]?.action, "split");
  assert.equal(actions[1]?.action, "add");
  assert.equal(actions[2]?.action, "retire");

  // Hardened numeric edge cases: boolean `true` or non-numeric strings fall back to 0 cleanly
  for (const badRunCount of [true, "invalid", Number.NaN, null]) {
    const reviewSummary = summarizeTriggerEvidence([
      {
        kind: "external_progress_review_drift",
        schema_version: "external_progress_review_trigger_v0",
        signal: "noul",
        run_count: badRunCount,
        threshold: 2,
        evidence_ids: ["ev-1"],
        frontier_identity: "progress_review:ev-1",
        progress_baseline: { fp: "a" },
        progress_window: [{ turn_id: "t1" }],
      },
    ]);
    assert.match(
      recommendedActionForSummary(reviewSummary),
      /the last 0 observed changes/,
    );
    const extra = extraFieldsForSummary(reviewSummary);
    assert.equal(extra.frontier_identity, "progress_review:ev-1");
    assert.deepEqual(extra.progress_window, [{ turn_id: "t1" }]);
  }

  const typedSummary = summarizeTriggerEvidence([
    {
      kind: "typed_progress_repeat",
      progress_baseline: { fp: "fp-1" },
      progress_fingerprint: "fp-1",
    },
  ]);
  assert.equal(extraFieldsForSummary(typedSummary).frontier_identity, "progress:fp-1");

  const blockedSummary = summarizeTriggerEvidence([
    { kind: "blocked_successor_no_progress_repeat", frontier_identity: "succ-1" },
  ]);
  assert.match(recommendedActionForSummary(blockedSummary), /exact blocked successor/);
  assert.equal(extraFieldsForSummary(blockedSummary).frontier_identity, "succ-1");
});

test("build_cli_actions covers lifecycle reentry, successor guard, verified writeback, ack, and default refresh", () => {
  const lifecycle = evaluateAutonomousReplanPolicy({
    operation: "build_cli_actions",
    payload: {
      autonomous_replan_obligation: {
        resolution_mode: "todo_lifecycle_settlement",
        triggers: [
          {
            kind: "completed_advancement_without_successor",
            todo_id: "todo_alpha01",
            completion_turn_key: "turn-1",
          },
        ],
      },
    },
    goal_id: "g1",
    settlement_args: "",
    scoped_cli_args: "",
    quota_spend_action: "loopx quota spend",
    settlement_chain_ready: true,
    lifecycle_actor_args: ["--agent-id", "antigravity"],
    quota_scoped_argv: [],
  });
  const lifecycleActions = lifecycle.next_cli_actions as string[];
  assert.ok(lifecycleActions.length >= 1);
  assert.ok(lifecycleActions.some((cmd) => cmd.includes("todo")));

  const guardedSuccessor = evaluateAutonomousReplanPolicy({
    operation: "build_cli_actions",
    payload: {
      replan_action_packet: {
        writeback_contract: { successor_command: "loopx todo add ..." },
      },
    },
    goal_id: "g1",
    settlement_args: "",
    scoped_cli_args: "",
    quota_spend_action: "loopx quota spend",
    settlement_chain_ready: true,
    successor_closeout_guard: "finish-guard",
  });
  assert.deepEqual(guardedSuccessor.next_cli_actions, [
    "execute replan_action_packet.writeback_contract.successor_command",
    "finish-guard",
    "finish only the original Turn's returned settlement actions before ending the heartbeat; do not execute or select its successor",
  ]);

  const unguardedSuccessor = evaluateAutonomousReplanPolicy({
    operation: "build_cli_actions",
    payload: {
      replan_action_packet: {
        writeback_contract: { successor_command: "loopx todo add ..." },
      },
    },
    goal_id: "g1",
    settlement_args: "",
    scoped_cli_args: "",
    quota_spend_action: "loopx quota spend",
    settlement_chain_ready: false,
  });
  assert.deepEqual(unguardedSuccessor.next_cli_actions, [
    "execute replan_action_packet.writeback_contract.successor_command",
    "on host_action=end_current_heartbeat: stop",
  ]);

  const verifiedWriteback = evaluateAutonomousReplanPolicy({
    operation: "build_cli_actions",
    payload: {
      replan_action_packet: {
        writeback_contract: { preferred_input: "verified_replan_writeback" },
      },
    },
    goal_id: "g1",
    settlement_args: "",
    scoped_cli_args: "",
    quota_spend_action: "loopx quota spend",
    settlement_chain_ready: true,
  });
  assert.deepEqual(verifiedWriteback.next_cli_actions, ["loopx quota spend"]);

  const historicalAck = evaluateAutonomousReplanPolicy({
    operation: "build_cli_actions",
    payload: {
      replan_action_packet: {
        writeback_contract: { preferred_input: "exact_historical_ack" },
      },
    },
    goal_id: "g1",
    settlement_args: "",
    scoped_cli_args: "--agent-id antigravity",
    quota_spend_action: "loopx quota spend",
    settlement_chain_ready: true,
  });
  const ackActions = historicalAck.next_cli_actions as string[];
  assert.equal(ackActions.length, 2);
  assert.match(ackActions[0]!, /refresh-state --goal-id g1/);
  assert.match(ackActions[0]!, /--delivery-outcome outcome_progress/);
  assert.equal(ackActions[1], "loopx quota spend");

  const defaultRequirements = evaluateAutonomousReplanPolicy({
    operation: "build_cli_actions",
    payload: {
      autonomous_replan_obligation: {
        schema_version: "autonomous_replan_obligation_v0",
      },
    },
    goal_id: "g1",
    settlement_args: "",
    scoped_cli_args: "",
    quota_spend_action: "loopx quota spend",
    settlement_chain_ready: false,
  });
  const reqActions = defaultRequirements.next_cli_actions as string[];
  assert.equal(reqActions.length, 1);
  assert.match(reqActions[0]!, /refresh-state --goal-id g1/);
});

test("evaluateAutonomousReplanPolicy rejects malformed requests and empty lifecycle triggers", () => {
  assert.throws(
    () => evaluateAutonomousReplanPolicy("not-an-object"),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () => evaluateAutonomousReplanPolicy({ operation: "unknown_op" }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      evaluateAutonomousReplanPolicy({
        operation: "build_cli_actions",
        payload: { resolution_mode: "todo_lifecycle_settlement", triggers: [] },
        goal_id: "g1",
        settlement_args: "",
        scoped_cli_args: "",
        quota_spend_action: "loopx quota spend",
        settlement_chain_ready: true,
        lifecycle_actor_args: [],
        quota_scoped_argv: [],
      }),
    EffectRuntimeRequestError,
  );
});
