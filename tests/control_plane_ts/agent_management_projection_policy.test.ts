import assert from "node:assert/strict";
import test from "node:test";

import {
  AGENT_MANAGEMENT_MODE,
  AGENT_MANAGEMENT_PROJECTION_SCHEMA_VERSION,
  buildMaterialHandoffNoteV1,
  projectAgentGoals,
  projectAgentManagement,
  projectMaterialFrontierForHandoff,
  projectRegisteredAgentIds,
} from "../../loopx/control_plane/agents/management_projection_policy.ts";

test("projectAgentManagement derives lifecycle states, pagination, and material handoff parity", () => {
  const statusPayload = {
    goal_filter: "goal-alpha",
    run_history: {
      goals: [
        {
          id: "goal-alpha",
          coordination: {registered_agents: ["Agent-A", "agent-b"]},
        },
      ],
    },
    todo_index: {
      items: [
        {
          role: "agent",
          todo_id: "todo_alpha_1",
          goal_id: "goal-alpha",
          status: "open",
          priority: "P1",
          task_class: "advancement_task",
          claimed_by: "agent-a",
          text: "Ship bounded management projection.",
          updated_at: "2026-01-01T00:00:00Z",
          handoff_note: {
            schema_version: "handoff_note_v0",
            handoff_id: "handoff_alpha_1",
            todo_id: "todo_alpha_1",
            goal_id: "goal-alpha",
            from_agent: "agent-b",
            to_agent: "agent-a",
            intent: "review",
            summary: "Review projection contract.",
          },
        },
        {
          role: "agent",
          todo_id: "todo_diag_1",
          goal_id: "goal-alpha",
          status: "blocked",
          priority: "P0",
          claimed_by: "agent-diagnostic",
          text: "Blocked unclaimed member.",
        },
      ],
    },
    agent_material_frontiers: [
      {
        schema_version: "agent_material_frontier_v0",
        goal_id: "goal-alpha",
        agent_id: "agent-a",
        items: [
          {
            material_id: "contract-doc",
            state: "required_unread",
            relation: "required",
            purpose: "verify contract",
          },
        ],
      },
    ],
  };

  const projection = projectAgentManagement({
    status_payload: statusPayload,
    material_projection_enabled: true,
    accepted_bindings: [
      {agent_id: "agent-a", thread_id: "thread-1", host_surface: "cli"},
      {agent_id: "agent-b", thread_id: "thread-2", host_surface: "app"},
    ],
    execution_facts: {
      "agent-a": {lane: "live", lease: {status: "active", expired: false}},
    },
    execution_facts_collected: true,
    generated_at: "2026-01-05T00:00:00Z",
    now_utc_iso: "2026-01-05T00:00:00Z",
  });

  assert.equal(projection.schema_version, AGENT_MANAGEMENT_PROJECTION_SCHEMA_VERSION);
  assert.equal(projection.mode, AGENT_MANAGEMENT_MODE);
  const summary = projection.source_summary as Record<string, unknown>;
  assert.equal(summary.registered_agent_count, 2);
  assert.equal(summary.diagnostic_agent_count, 1);
  assert.equal(summary.material_frontier_count, 1);
  assert.equal(summary.execution_facts_collected, true);

  const agents = projection.agents as Array<Record<string, unknown>>;
  assert.deepEqual(agents.map((row) => row.agent_id), ["agent-a", "agent-b", "agent-diagnostic"]);
  assert.equal(agents[0]!.state, "executing");
  assert.equal((agents[0]!.stale_claim_hint as Record<string, unknown>).state, "suspected_stale");
  assert.equal((agents[0]!.material_frontier as Record<string, unknown>).schema_version, "agent_material_handoff_projection_v0");
  assert.equal((agents[0]!.handoff_note as Record<string, unknown>).schema_version, "handoff_note_v1");
  assert.equal(agents[1]!.state, "addressable");
  assert.equal(agents[2]!.state, "blocked");
  assert.equal(agents[2]!.agent_model, "unregistered");

  const paged = projectAgentManagement({
    status_payload: statusPayload,
    after_agent_id: "agent-a",
    generated_at: "2026-01-05T00:00:00Z",
    now_utc_iso: "2026-01-05T00:00:00Z",
  });
  assert.deepEqual(
    (paged.agents as Array<Record<string, unknown>>).map((row) => row.agent_id),
    ["agent-b", "agent-diagnostic"],
  );
  assert.equal((paged.source_summary as Record<string, unknown>).selected_agent_count, 2);

  const goals = projectAgentGoals({status_payload: statusPayload}).goals as Record<string, Record<string, {spellings: string[]; open_todo_ids: string[]}>>;
  assert.deepEqual(goals["goal-alpha"]!["agent-a"]!.spellings, ["agent-a", "Agent-A"]);
  assert.deepEqual(goals["goal-alpha"]!["agent-a"]!.open_todo_ids, ["todo_alpha_1"]);
  assert.deepEqual(projectRegisteredAgentIds({status_payload: statusPayload}).agent_ids, ["agent-a", "agent-b"]);
});

test("material handoff projection enforces public-safe and schema validation", () => {
  const frontier = {
    schema_version: "agent_material_frontier_v0",
    items: [
      {material_id: "m1", state: "current"},
      {material_id: "m2", state: "stale", relation: "required"},
      {material_id: "m3", state: "missing"},
      {material_id: "m4", state: "inaccessible"},
      {material_id: "m5", state: "required_unread"},
    ],
  };
  const compact = projectMaterialFrontierForHandoff(frontier);
  assert.equal(compact.material_ref_count, 5);
  assert.equal(compact.material_refs_truncated, true);
  assert.equal((compact.material_refs as unknown[]).length, 4);

  const note = buildMaterialHandoffNoteV1(
    {schema_version: "handoff_note_v0", handoff_id: "h1", summary: "handoff"},
    frontier,
  );
  assert.equal(note.schema_version, "handoff_note_v1");
  assert.equal(note.material_ref_count, 5);

  assert.throws(
    () => projectMaterialFrontierForHandoff({
      schema_version: "agent_material_frontier_v0",
      items: [{material_id: "/tmp/private/doc.md", state: "current"}],
    }),
    /public-safe/,
  );
  assert.throws(
    () => buildMaterialHandoffNoteV1({schema_version: "legacy"}, frontier),
    /handoff_note_v0 or v1/,
  );
});

test("active Core managed session promotes agent state to executing, freshens last_activity_at, and clears false stale hint", () => {
  const statusPayload = {
    run_history: {
      goals: [
        {
          id: "demo-goal",
          coordination: {registered_agents: ["worker-ma"]},
        },
      ],
    },
    todo_index: {
      items: [
        {
          todo_id: "todo_old_open",
          goal_id: "demo-goal",
          role: "agent",
          status: "open",
          priority: "P0",
          text: "Long-running managed task",
          task_class: "advancement_task",
          claimed_by: "worker-ma",
          updated_at: "2026-12-07T10:00:00Z",
        },
      ],
    },
  };
  const projected = projectAgentManagement({
    status_payload: statusPayload,
    execution_facts: {
      "worker-ma": {
        lane: "released",
        delegation_worker_active: false,
        lease: {status: "active", expired: true},
        managed_session_active_goal_ids: ["demo-goal", "second-goal"],
        managed_session_id: "dd87074709ab40b5870c84c440c8c167",
        managed_session_activity_at: "2026-12-11T07:25:00Z",
      },
    },
    execution_facts_collected: true,
    now_utc_iso: "2026-12-11T07:30:00Z",
    generated_at: "2026-12-11T07:30:00Z",
  });
  const agents = projected.agents as Array<Record<string, unknown>>;
  assert.equal(agents.length, 1);
  assert.equal(agents[0].state, "executing");
  assert.equal(agents[0].last_activity_at, "2026-12-11T07:25:00Z");
  assert.equal(agents[0].stale_claim_hint, undefined);
  const execution = agents[0].execution as Record<string, unknown>;
  assert.equal(execution.managed_session_active, true);
  assert.deepEqual(execution.managed_session_active_goal_ids, ["demo-goal"]);
  const other = projectAgentManagement({
    status_payload: statusPayload,
    execution_facts: {"worker-ma": {managed_session_active_goal_ids: ["other-goal"]}},
    execution_facts_collected: true,
    now_utc_iso: "2026-12-11T07:30:00Z",
  });
  const worker = (other.agents as Array<Record<string, unknown>>)[0]!;
  assert.equal(worker.state, "executing");
  assert.equal((worker.execution as Record<string, unknown>).managed_session_active_goal_ids, undefined);
  assert.equal((worker.stale_claim_hint as Record<string, unknown>)?.state, "suspected_stale");
  assert.equal(execution.managed_session_id, "dd87074709ab40b5870c84c440c8c167");

  // Three-state parity: no session and empty idle session both preserve suspected_stale
  // on an untouched old claim, while the idle session still reports its card activity timestamp.
  const noSession = projectAgentManagement({
    status_payload: statusPayload,
    execution_facts: {
      "worker-ma": {lane: "absent", delegation_worker_active: false},
    },
    execution_facts_collected: true,
    now_utc_iso: "2026-12-11T07:30:00Z",
    generated_at: "2026-12-11T07:30:00Z",
  });
  const noSessionAgent = (noSession.agents as Array<Record<string, unknown>>)[0];
  assert.equal((noSessionAgent.stale_claim_hint as Record<string, unknown>)?.state, "suspected_stale");

  const idleSession = projectAgentManagement({
    status_payload: statusPayload,
    execution_facts: {
      "worker-ma": {
        lane: "absent",
        delegation_worker_active: false,
        managed_session_active_goal_ids: [],
        managed_session_id: "dd87074709ab40b5870c84c440c8c167",
        managed_session_activity_at: "2026-12-11T07:29:00Z",
      },
    },
    execution_facts_collected: true,
    now_utc_iso: "2026-12-11T07:30:00Z",
    generated_at: "2026-12-11T07:30:00Z",
  });
  const idleAgent = (idleSession.agents as Array<Record<string, unknown>>)[0];
  assert.notEqual(idleAgent.state, "executing");
  assert.equal(idleAgent.last_activity_at, "2026-12-11T07:29:00Z");
  assert.equal((idleAgent.stale_claim_hint as Record<string, unknown>)?.state, "suspected_stale");
});

test("deferred todos do not outrank active open monitors or mask live execution state", () => {
  const mixedStatusPayload = {
    goal_filter: "goal-mixed",
    run_history: {
      goals: [
        {
          id: "goal-mixed",
          coordination: {registered_agents: ["worker-mixed"]},
        },
      ],
    },
    todo_index: {
      items: [
        {
          todo_id: "todo_deferred_p0",
          goal_id: "goal-mixed",
          role: "agent",
          status: "deferred",
          priority: "P0",
          task_class: "advancement_task",
          action_kind: "integrate",
          claimed_by: "worker-mixed",
          selected_by: "stale_hint",
          resume_when: "pr_merged:#42",
          text: "Deferred P0 waiting for external merge",
          updated_at: "2026-12-16T10:00:00Z",
        },
        {
          todo_id: "todo_monitor_p2",
          goal_id: "goal-mixed",
          role: "agent",
          status: "open",
          priority: "P2",
          task_class: "continuous_monitor",
          action_kind: "monitor",
          claimed_by: "worker-mixed",
          text: "Open monitor loop",
          updated_at: "2026-12-16T11:00:00Z",
        },
      ],
    },
  };
  const mixed = projectAgentManagement({
    status_payload: mixedStatusPayload,
    execution_facts: {"worker-mixed": {lane: "released"}},
    execution_facts_collected: true,
    now_utc_iso: "2026-12-16T12:00:00Z",
  });
  const mixedRow = (mixed.agents as Array<Record<string, unknown>>)[0]!;
  assert.equal((mixedRow.current_todo as Record<string, unknown>).todo_id, "todo_monitor_p2");
  assert.equal(mixedRow.state, "monitoring");

  const deferredOnlyPayload = {
    goal_filter: "goal-deferred",
    run_history: {
      goals: [
        {
          id: "goal-deferred",
          coordination: {registered_agents: ["worker-replan"]},
        },
      ],
    },
    todo_index: {
      items: [
        {
          todo_id: "todo_deferred_only",
          goal_id: "goal-deferred",
          role: "agent",
          status: "deferred",
          priority: "P0",
          task_class: "advancement_task",
          claimed_by: "worker-replan",
          resume_when: "pr_merged:#42",
          text: "Deferred task waiting on external merge",
          updated_at: "2026-12-16T10:00:00Z",
        },
      ],
    },
  };
  const liveReplan = projectAgentManagement({
    status_payload: deferredOnlyPayload,
    execution_facts: {
      "worker-replan": {lane: "live", managed_session_active: true},
    },
    execution_facts_collected: true,
    now_utc_iso: "2026-12-16T12:00:00Z",
  });
  const liveRow = (liveReplan.agents as Array<Record<string, unknown>>)[0]!;
  assert.equal(liveRow.state, "executing");
  assert.equal(liveRow.next_action, "Wait for deferred todo todo_deferred_only resume condition.");
});
