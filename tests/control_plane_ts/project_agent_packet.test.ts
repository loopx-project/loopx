import assert from "node:assert/strict";
import test from "node:test";

import {
  agentMemberSummary,
  agentTodoTextsForHandoff,
  authorityMaterialSummary,
  buildQuotaShouldRunCommand,
  compactLastBashCommandBlock,
  compactPacketText,
  connectedDeliveryHandoff,
  projectAgentPacket,
  handoffFollowthroughSummary,
  inferActionKind,
  operatorGateApprovedHandoff,
  projectAgentCommand,
  projectAgentSection,
  redactLocalAbsolutePaths,
} from "../../loopx/control_plane/handoff/project_agent_packet.ts";

test("redacts unix and windows absolute paths while preserving opaque refs", () => {
  assert.equal(
    redactLocalAbsolutePaths("run --file /opt/demo/path.json and C:\\work\\secret.txt"),
    "run --file <local-path> and <local-path>",
  );
  assert.equal(
    redactLocalAbsolutePaths("loopx --goal-id handoff-demo status"),
    "loopx --goal-id handoff-demo status",
  );
});

test("ranks advancement todos ahead of monitors and prepends lane next action", () => {
  const item = {
    project_asset: {
      agent_lane_next_action: {
        text: "[P1] Continue active implementation",
        claimed_by: "codex-a",
      },
      agent_todos: {
        items: [
          {index: 0, text: "[P0] Monitor readiness", task_class: "continuous_monitor", claimed_by: "mon"},
          {index: 1, text: "[P2] Implement policy owner", task_class: "advancement_task", claimed_by: "codex-a"},
          {index: 2, text: "[P1] Watch dependency status"},
        ],
      },
    },
  };
  const todos = agentTodoTextsForHandoff(item, 3);
  assert.equal(todos[0], "[P1] Continue active implementation claimed_by=codex-a");
  assert.match(todos[1]!, /Implement policy owner/);
  assert.match(todos[2]!, /Monitor readiness/);
});

test("infers action kinds, commands, and handoff section modes consistently", () => {
  const item = {
    goal_id: "g-demo",
    waiting_on: "codex",
    adapter_status: "connected-delivery",
    quota: {state: "eligible"},
    handoff_readiness: {
      post_handoff_latest_run: {
        classification: "validated_progress",
        delivery_batch_scale: "implementation",
        generated_at: "2026-12-10T00:00:00Z",
      },
      post_handoff_small_scale_streak: 0,
    },
    project_asset: {
      agent_member: {
        agent_id: "codex-a",
        agent_model: "gpt-5",
        current_claims: ["t1", "t2"],
      },
    },
  };
  const goal = {
    id: "g-demo",
    authority_registry: {
      declared: true,
      project_material_count: 4,
      topic_authority_count: 1,
    },
  };
  assert.equal(inferActionKind(item, goal), "codex");
  assert.equal(connectedDeliveryHandoff(item, goal), true);
  assert.equal(operatorGateApprovedHandoff(item, goal), false);
  assert.match(buildQuotaShouldRunCommand({registry: "reg.json"}, "g-demo"), /quota should-run --goal-id g-demo/);
  assert.match(projectAgentCommand({registry: "reg.json"}, "g-demo", "codex", item, goal), /quota should-run/);
  assert.match(authorityMaterialSummary(goal)!, /materials=4/);
  assert.match(handoffFollowthroughSummary(item)!, /small_streak=0/);
  assert.match(agentMemberSummary(item.project_asset.agent_member)!, /claims=t1,t2/);

  const section = projectAgentSection({
    kind: "codex",
    command: "loopx \\\n  status",
    goalId: "g-demo",
    connectedDelivery: true,
  });
  assert.match(section, /connected-delivery/);
  assert.match(section, /should_run=true.*目标边界.*execution_profile.*write_scope/);
  assert.match(section, /```bash\nloopx status\n```/);
});

test("compacts last bash command block and rejects mixed Goal facts", () => {
  const raw = "header\n```bash\nloopx \\\n  --format json \\\n  status\n```";
  assert.equal(
    compactLastBashCommandBlock(raw),
    "header\n```bash\nloopx --format json status\n```",
  );
  assert.throws(
    () => projectAgentPacket({goal_id: "one", item: {goal_id: "two"}}),
    /goal mismatch/,
  );
});

test("compactPacketText truncates by Unicode code points without splitting surrogates", () => {
  const belowLimit = `${"😀".repeat(88)}abcd`; // 92 code points, 180 UTF-16 code units
  assert.equal(compactPacketText(belowLimit, 180), belowLimit);

  const boundary = `${"a".repeat(178)}😀${"b".repeat(12)}`; // 😀 at code point 179 (index 178)
  const compacted = compactPacketText(boundary, 180);
  assert.equal(compacted, `${"a".repeat(178)}😀…`);
  assert.equal(Buffer.from(compacted, "utf8").toString("utf8"), compacted);
});

test("a historical gate cannot approve a replacement command", () => {
  const item = {goal_id: "g", waiting_on: "controller", agent_command: "new"};
  const goal = {id: "g", latest_runs: [{operator_gate: {decision: "approve", agent_command: "old"}}]};
  const result = projectAgentPacket({goal_id: "g", item, goal});
  assert.equal(result.handoff.operator_gate_approved_handoff, false);
  assert.equal(result.handoff.kind, "controller");
  assert.equal(operatorGateApprovedHandoff({...item, agent_command: "old"}, goal), true);
});
