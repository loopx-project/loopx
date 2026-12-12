import assert from "node:assert/strict";
import test from "node:test";

import {
  PEER_SUPERVISOR_SCHEMA_VERSION,
  SUPERVISOR_CONTRACT_SCHEMA_VERSION,
  SUPERVISOR_DECISION_SCHEMA_VERSION,
  SUPERVISOR_OBSERVATION_SCHEMA_VERSION,
  buildPeerSupervisorContract,
  buildSupervisorObservationPacket,
  buildSupervisorPrompt,
  evaluateSupervisorPolicy,
  normalizePeerSupervisor,
  normalizeSupervisorDecision,
  peerSupervisorForGoal,
  renderSupervisorObservationMarkdown,
  renderSupervisorPromptMarkdown,
} from "../../loopx/control_plane/agents/supervisor_policy.ts";

test("normalizePeerSupervisor and peerSupervisorForGoal enforce registration and self-supervision bounds", () => {
  assert.equal(normalizePeerSupervisor(null, ["agent-a", "agent-b"]), null);
  assert.equal(normalizePeerSupervisor({}, ["agent-a", "agent-b"]), null);
  assert.equal(normalizePeerSupervisor({enabled: false, agent_id: "agent-a"}, ["agent-a", "agent-b"]), null);

  const normalized = normalizePeerSupervisor(
    {agent_id: "Agent-A"},
    ["agent-a", "agent-b", "agent-c"],
  );
  assert.deepEqual(normalized, {
    schema_version: PEER_SUPERVISOR_SCHEMA_VERSION,
    enabled: true,
    agent_id: "agent-a",
    supervised_agents: ["agent-b", "agent-c"],
    execution_mode: "proposal_only",
  });

  const fromGoal = peerSupervisorForGoal({
    coordination: {
      registered_agents: ["agent-a", "agent-b"],
      supervisor: {agent_id: "agent-a"},
    },
  });
  assert.equal(fromGoal?.agent_id, "agent-a");

  assert.throws(
    () => normalizePeerSupervisor({agent_id: "agent-a", supervised_agents: ["agent-a"]}, ["agent-a", "agent-b"]),
    /cannot supervise its own/,
  );
  assert.throws(
    () => normalizePeerSupervisor({agent_id: "ghost"}, ["agent-a", "agent-b"]),
    /is not registered/,
  );
});

test("supervisor contract, observation packet, decision validation, prompt, and markdown render", () => {
  const supervisor = {
    agent_id: "agent-a",
    supervised_agents: ["agent-b", "agent-c"],
  };
  const contract = buildPeerSupervisorContract("goal-sup", supervisor);
  assert.equal(contract.schema_version, SUPERVISOR_CONTRACT_SCHEMA_VERSION);
  assert.equal(contract.supervisor_authority, "proposal_only");

  const observation = buildSupervisorObservationPacket(
    "goal-sup",
    supervisor,
    {
      ok: true,
      attention_queue: {
        items: [{goal_id: "goal-sup", status: "active", waiting_on: "none", user_todos: {open: 1}}],
      },
      agent_management_projection: {
        generated_at: "2026-10-01T00:00:00Z",
        agents: [
          {
            agent_id: "agent-b",
            state: "executing",
            current_todo: {todo_id: "todo_b1"},
            evidence_refs: ["ref:1"],
          },
        ],
      },
    },
    {
      "agent-b": {
        ok: true,
        ledger_count: 2,
        matched_count: 2,
        ledger: [{event_id: "ev_1", recorded_at: "2026-10-01T00:00:00Z"}],
      },
    },
  );
  assert.equal(observation.schema_version, SUPERVISOR_OBSERVATION_SCHEMA_VERSION);
  assert.equal(observation.decision_input_complete, false);
  assert.deepEqual(observation.warnings, [
    "missing_agent_status:agent-c",
    "missing_evidence_log:agent-c",
  ]);
  const obsMd = renderSupervisorObservationMarkdown(observation);
  assert.match(obsMd, /- decision_input_complete: `False`/);
  assert.match(obsMd, /- `agent-b` state=`executing` todo=`todo_b1` evidence=`2`/);

  const handoff = normalizeSupervisorDecision(
    {
      decision_id: "dec-1",
      kind: "handoff",
      source_agent_id: "agent-b",
      target_agent_id: "agent-c",
      state_ref: "rollout_event:ev_1",
      reason_codes: ["stale_lane"],
      evidence_refs: ["rollout_event:ev_1"],
    },
    supervisor,
  );
  assert.equal(handoff.schema_version, SUPERVISOR_DECISION_SCHEMA_VERSION);
  assert.deepEqual(handoff.required_host_capabilities, [
    "session_state_fork",
    "workspace_state_transfer",
  ]);
  assert.throws(
    () => normalizeSupervisorDecision(
      {
        decision_id: "dec-2",
        kind: "handoff",
        source_agent_id: "agent-b",
        target_agent_id: "agent-b",
        state_ref: "ref",
        reason_codes: ["r"],
        evidence_refs: ["e"],
      },
      supervisor,
    ),
    /must differ/,
  );

  const prompt = buildSupervisorPrompt("goal-sup", "docs/ACTIVE_STATE.md", supervisor);
  assert.equal(prompt.ok, true);
  assert.match(String(prompt.task_body), /supervisor-observe --goal-id goal-sup --agent-id agent-a/);
  const promptMd = renderSupervisorPromptMarkdown(prompt);
  assert.match(promptMd, /- supervised_agents: `agent-b, agent-c`/);

  const routed = evaluateSupervisorPolicy({
    operation: "normalize_supervisor_decision",
    raw: {decision_id: "dec-obs", kind: "observe", reason_codes: ["ok"], evidence_refs: ["ev:1"]},
    supervisor,
  });
  assert.equal((routed.result as Record<string, unknown>).kind, "observe");
});
