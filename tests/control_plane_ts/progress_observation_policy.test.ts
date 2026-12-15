import assert from "node:assert/strict";
import test from "node:test";

import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  buildReplanActionPacket,
  evaluateProgressObservationPolicy,
  extractBaselineAndWindow,
  extractTriggerKinds,
} from "../../loopx/control_plane/work_items/progress_observation_policy.ts";

test("extractTriggerKinds deduplicates valid trigger kinds in insertion order", () => {
  assert.deepEqual(
    extractTriggerKinds({
      triggers: [{ kind: "repeat" }, { kind: "repeat" }, { kind: "blocker" }, "ignore", { kind: "  " }],
    }),
    ["repeat", "blocker"],
  );
  assert.deepEqual(extractTriggerKinds({ triggers: "bad" }), []);
});

test("extractBaselineAndWindow resolves top-level fields first and falls back to trigger fields", () => {
  const topLevel = extractBaselineAndWindow({
    progress_baseline: { surface_id: "top-base" },
    progress_window: [{ surface_id: "top-win" }],
    triggers: [{ kind: "repeat", progress_baseline: { surface_id: "ignored" } }],
  });
  assert.deepEqual(topLevel.baseline, { surface_id: "top-base" });
  assert.deepEqual(topLevel.window, [{ surface_id: "top-win" }]);

  const fallback = extractBaselineAndWindow({
    triggers: [
      "bad",
      {
        kind: "repeat",
        progress_baseline: { surface_id: "s-base" },
        progress_window: [{ surface_id: "s-win" }],
      },
    ],
  });
  assert.deepEqual(fallback.baseline, { surface_id: "s-base" });
  assert.deepEqual(fallback.window, [{ surface_id: "s-win" }]);
});

test("buildReplanActionPacket synthesizes successor command quoting, guards, bounded frontier, and hygiene triage", () => {
  const packet = buildReplanActionPacket({
    obligation: {
      obligation_id: "ob-ctx",
      agent_id: "agent-1",
      todo_actions: [{ action: "add", role: "agent", text: "next", priority: "P0" }],
      capability_guard: { kind: "require_evidence" },
    },
    context: {
      uncovered_frontier: ["f1"],
      todo_backlog_hygiene: { replan_triage_hint: { triage_recommended: true, count: 4 } },
    },
    requirements: {
      planning_guidance: "Pick next slice",
      writeback_contract: { successor_command: "base" },
      stride_control: { max_steps: 3 },
    },
    goal_id: "goal-1",
    agent_id: "agent-1",
    bounded_research_frontier: {
      selected_gap: {
        schema_version: "gap_v0",
        gap_id: "gap-1",
        successor_summary: "Check O'Connor's route",
        extra_ignored: "omit",
      },
    },
    successor_binding: {
      action_kind: "verify",
      target_key: "target key",
      explore_result_node_refs: ["node-1"],
    },
    task_domain: "software",
  });

  assert.deepEqual(packet.allowed_terminal, []);
  assert.deepEqual(packet.bounded_frontier, { schema_version: "gap_v0", gap_id: "gap-1" });
  assert.deepEqual(packet.backlog_hygiene_triage, { triage_recommended: true, count: 4 });
  const wb = packet.writeback_contract as Record<string, unknown>;
  assert.match(String(wb.successor_command), /--goal-id goal-1/);
  assert.match(String(wb.successor_command), /--target-key 'target key'/);
  assert.match(String(wb.successor_command), /--explore-result-node-ref node-1/);
  assert.match(String(wb.successor_command), /O'"'"'Connor/);

  const fallbackIds = buildReplanActionPacket({
    obligation: { obligation_id: null },
    context: { uncovered_frontier: [] },
    requirements: { planning_guidance: "g", writeback_contract: {} },
    goal_id: null,
    agent_id: null,
    bounded_research_frontier: {
      selected_gap: { successor_summary: "Verify fallback ids" },
    },
    successor_binding: { action_kind: "implement" },
  });
  const fallbackWb = fallbackIds.writeback_contract as Record<string, unknown>;
  assert.match(String(fallbackWb.successor_command), /--goal-id <goal-id>/);
  assert.match(String(fallbackWb.successor_command), /--claimed-by <agent-id>/);
});

test("buildReplanActionPacket truncates successor_summary by Unicode code points without splitting surrogate pairs", () => {
  const loneSurrogatePattern =
    /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/;
  const splitBoundarySummary = `${"x".repeat(239)}${"🧪".repeat(10)}`;
  const splitPacket = buildReplanActionPacket({
    obligation: { obligation_id: "ob-emoji-split" },
    context: { uncovered_frontier: [] },
    requirements: { planning_guidance: "g", writeback_contract: {} },
    goal_id: "goal-1",
    agent_id: "agent-1",
    bounded_research_frontier: {
      selected_gap: { successor_summary: splitBoundarySummary },
    },
    successor_binding: { action_kind: "joint_probe" },
  });
  const splitWb = splitPacket.writeback_contract as Record<string, unknown>;
  const splitCmd = String(splitWb.successor_command);
  assert.equal(loneSurrogatePattern.test(splitCmd), false);
  assert.doesNotThrow(() => encodeURIComponent(splitCmd));
  assert.ok(splitCmd.includes(`${"x".repeat(239)}🧪`));
  assert.ok(!splitCmd.includes(`${"x".repeat(239)}🧪🧪`));

  const fullEmojiSummary = "🧪".repeat(250);
  const fullPacket = buildReplanActionPacket({
    obligation: { obligation_id: "ob-emoji-240" },
    context: { uncovered_frontier: [] },
    requirements: { planning_guidance: "g", writeback_contract: {} },
    goal_id: "goal-1",
    agent_id: "agent-1",
    bounded_research_frontier: {
      selected_gap: { successor_summary: fullEmojiSummary },
    },
    successor_binding: { action_kind: "joint_probe" },
  });
  const fullWb = fullPacket.writeback_contract as Record<string, unknown>;
  const fullCmd = String(fullWb.successor_command);
  assert.equal(loneSurrogatePattern.test(fullCmd), false);
  assert.doesNotThrow(() => encodeURIComponent(fullCmd));
  assert.ok(fullCmd.includes(`[P1] ${"🧪".repeat(240)}`));
  assert.ok(!fullCmd.includes("🧪".repeat(241)));
});

test("evaluateProgressObservationPolicy rejects malformed requests", () => {
  assert.throws(() => evaluateProgressObservationPolicy("bad"), EffectRuntimeRequestError);
  assert.throws(() => evaluateProgressObservationPolicy({ operation: "unknown_op" }), EffectRuntimeRequestError);
});
