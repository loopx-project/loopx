import assert from "node:assert/strict";
import test from "node:test";

import { evaluateTurnEnvelope } from "../../loopx/control_plane/quota/turn_envelope.ts";

function applyChanges(source: Record<string, unknown>, projection: Record<string, unknown>): Record<string, unknown> {
  const result = structuredClone(source);
  for (const raw of (projection.changes as Array<{path: Array<string | number>; remove?: boolean; value?: unknown}>) ?? []) {
    const path = raw.path;
    let cursor: unknown = result;
    for (let i = 0; i < path.length - 1; i++) {
      const seg = path[i];
      cursor = (cursor as Record<string | number, unknown>)[seg];
    }
    const last = path[path.length - 1];
    if (raw.remove) {
      if (Array.isArray(cursor) && typeof last === "number") {
        cursor.splice(last, 1);
      } else {
        delete (cursor as Record<string | number, unknown>)[last];
      }
    } else {
      (cursor as Record<string | number, unknown>)[last] = structuredClone(raw.value);
    }
  }
  return result;
}

function makeHeavyDecision(sourcePayload: string, todoNote: string, extraSources: Record<string, unknown>[] = []): Record<string, unknown> {
  const todo = {
    schema_version: "todo_item_v0",
    todo_id: "todo_primary_01",
    title: "Deliver unified thin context projection for governed turns.",
    text: "Deliver unified thin context projection for governed turns.",
    priority: "P1",
    status: "open",
    action_kind: "implement",
    claimed_by: "worker-a",
    note: todoNote,
  };
  const extraTodos = Array.from({length: 40}, (_, idx) => ({
    schema_version: "todo_item_v0",
    todo_id: `todo_backlog_${idx + 1}`,
    text: `Synthetic backlog item ${idx + 1}: ` + "detail ".repeat(40),
    priority: "P2",
    status: "open",
    action_kind: "implement",
    claimed_by: "worker-a",
  }));
  const raw: Record<string, unknown> = {
    ok: true,
    goal_id: "fixture-thin-goal",
    status: "active",
    state: "ready",
    decision: "run",
    should_run: true,
    effective_action: "normal_run",
    normal_delivery_allowed: true,
    recovery_delivery_allowed: false,
    workspace_repair_allowed: false,
    safe_bypass_allowed: false,
    reason: "admitted selected todo",
    agent_identity: {agent_id: "worker-a", role: "worker"},
    execution_obligation: {kind: "normal_run", must_attempt_work: true, delivery_allowed: true},
    work_lane_contract: {lane: "agent_todo", mode: "single_step"},
    selected_todo: todo,
    execution_profile: {delivery_batch_scale: "implementation", delivery_outcome: "outcome_progress"},
    recommended_action: "Execute todo_primary_01",
    plan_summary: "Verbose plan summary " + "x".repeat(1500),
    active_state_next_action: "Next action " + "y".repeat(1500),
    agent_lane_next_action: {items: extraTodos.slice(0, 10)},
    goal_route_hint: {routes: extraTodos.slice(0, 10)},
    goal_frontier_projection: {nodes: extraTodos},
    autonomous_backlog_candidates: {candidates: extraTodos},
    handoff_readiness: {items: extraTodos.slice(0, 10)},
    planning_horizon: {core_goal: {objective: "Heavy goal"}, work_items: extraTodos},
    agent_todo_summary: {
      schema_version: "todo_summary_v0",
      open_count: 41,
      done_count: 12,
      total_count: 53,
      first_executable_items: [todo, ...extraTodos.slice(0, 20)],
      backlog_items: extraTodos,
      deferred_work_counts: {ready: 1, blocked: 2, unknown: 0, complete: true, ready_by_agent: {}},
    },
    user_todo_summary: {
      schema_version: "todo_summary_v0",
      open_count: 3,
      gate_open_count: 1,
      action_open_count: 2,
      done_count: 5,
      first_open_items: extraTodos.slice(0, 3),
    },
    turn_start_capability_hook_dispatch: {
      registered_count: 2,
      failures: [],
      required_reads: [],
      results: [
        {hook_id: "hook.a", capability_id: "cap.a", status: "empty", observation_count: 0},
        {hook_id: "hook.b", capability_id: "cap.b", status: "observed", observation_count: 1, agent_read_required: true, readback: {blob: "z".repeat(4000)}},
      ],
    },
    goal_boundary: {
      rule: "stay_in_scope_or_stop",
      handoff_mode: "hard_lease",
      write_scope: ["loopx/**"],
      guards: ["keep public boundary clean"],
      checkpointed_boundary_authority: {
        schema_version: "checkpointed_boundary_authority_v0",
        active_count: 1,
        active_write_scope: ["**"],
        entries: Array.from({length: 12}, (_, i) => ({
          decision_id: `dec-${i}`,
          status: i === 0 ? "active" : "superseded",
          write_scope: ["**"],
          note: "history ".repeat(40),
        })),
      },
    },
    interaction_contract: {
      schema_version: "loopx_interaction_contract_v0",
      mode: "bounded_delivery",
      user_channel: {action_required: false, notify: "DONT_NOTIFY"},
      cli_channel: {
        next_cli_actions: ["loopx refresh-state --goal-id fixture-thin-goal"],
        spend_allowed_now: false,
        spend_after_validation: true,
        spend_policy: "spend once after validated writeback",
      },
      agent_channel: {
        primary_action: "Deliver unified thin context projection for governed turns.",
        must_attempt: true,
        delivery_allowed: true,
        quiet_noop_allowed: false,
        required_reads: [],
        work_context: {
          schema_version: "work_context_v0",
          complete: true,
          instruction: "Use selected_todo and read offloaded sources only when needed.",
          selected_todo_id: "todo_primary_01",
          sources: [
            {source: "selected_todo", content: {todo}},
            {source: "goal_state", content: {full_source: true, text: sourcePayload}},
            {source: "doc_registry", content: {entries: Array.from({length: 20}, (_, i) => ({id: `doc-${i}`, body: "d".repeat(2000)}))}},
            ...extraSources,
          ],
        },
      },
    },
  };
  return evaluateTurnEnvelope({
    operation: "compose_complete",
    payload: raw,
    scheduler_execution_args: "",
  }) as Record<string, unknown>;
}

test("thin captured projection compacts >250KB decision to <=8KB with stable section digests and inline fallback", () => {
  const heavyText = "Goal narrative evidence line.\n".repeat(8000); // ~240 KB
  const decision1 = makeHeavyDecision(heavyText, "note-v1");
  const fullBytes = Buffer.byteLength(JSON.stringify(decision1), "utf8");
  assert.ok(fullBytes > 250_000, `expected >250KB source, got ${fullBytes}`);

  const hash1 = (decision1.contract_binding as Record<string, string>).content_hash;
  const header1 = {
    schema_version: "loopx_turn_host_request_v1",
    turn_key: "sha256:" + "1".repeat(64),
    source_decision_hash: hash1,
  };

  // 1. Captured & readable -> thin <= 8 KB frame with offloaded pointers and digests.
  const thinResult1 = evaluateTurnEnvelope({
    operation: "host_context",
    payload: decision1,
    complete_host_request: header1,
    include_model_context: true,
    original_context_readable: true,
  });
  const thinContext1 = applyChanges(decision1, thinResult1.model_context_changes as Record<string, unknown>);
  const thinBytes = Buffer.byteLength(JSON.stringify(thinContext1), "utf8");
  assert.ok(thinBytes <= 8192, `expected thin task_context <= 8192 bytes, got ${thinBytes}`);

  const pointers = thinResult1.model_context_offloaded_pointers as string[];
  const digests1 = thinResult1.model_context_section_digests as Record<string, string>;
  assert.ok(pointers.includes("/interaction_contract/agent_channel/work_context/sources"));
  assert.ok(pointers.includes("/agent_todo_summary"));
  assert.ok(pointers.includes("/user_todo_summary"));
  assert.ok(pointers.includes("/goal_frontier_projection"));
  assert.ok(pointers.includes("/autonomous_backlog_candidates"));
  assert.ok(pointers.includes("/handoff_readiness"));
  assert.ok(pointers.includes("/goal_boundary/checkpointed_boundary_authority/entries"));
  assert.ok(pointers.includes("/turn_start_capability_hook_dispatch"));
  assert.deepEqual(Object.keys(digests1), pointers);
  for (const d of Object.values(digests1)) {
    assert.match(d, /^[0-9a-f]{16}$/);
  }
  const workCtx = ((thinContext1.interaction_contract as Record<string, unknown>).agent_channel as Record<string, unknown>).work_context as Record<string, unknown>;
  assert.equal("sources" in workCtx, false);
  assert.equal(workCtx.sources_offloaded, true);
  assert.equal(workCtx.source_count, 3);
  assert.equal((thinContext1.agent_todo_summary as Record<string, unknown>).open_count, 41);
  assert.equal((thinContext1.agent_todo_summary as Record<string, unknown>).offloaded, true);
  const cba = (thinContext1.goal_boundary as Record<string, unknown>).checkpointed_boundary_authority as Record<string, unknown>;
  assert.equal("entries" in cba, false);
  assert.deepEqual(cba.active_write_scope, ["**"]);
  const thinSelected = thinContext1.selected_todo as Record<string, unknown>;
  assert.equal("title" in thinSelected, false);
  assert.equal(thinSelected.text, "Deliver unified thin context projection for governed turns.");

  // 2. Delta stability: mutating ONLY todoNote changes /agent_todo_summary & work_context.sources digests
  // while leaving /user_todo_summary, /goal_frontier_projection, and /goal_boundary/.../entries identical!
  const decision2 = makeHeavyDecision(heavyText, "note-v2");
  const hash2 = (decision2.contract_binding as Record<string, string>).content_hash;
  const thinResult2 = evaluateTurnEnvelope({
    operation: "host_context",
    payload: decision2,
    complete_host_request: {...header1, turn_key: "sha256:" + "2".repeat(64), source_decision_hash: hash2},
    include_model_context: true,
    original_context_readable: true,
  });
  const digests2 = thinResult2.model_context_section_digests as Record<string, string>;
  assert.notEqual(digests1["/agent_todo_summary"], digests2["/agent_todo_summary"]);
  assert.equal(digests1["/user_todo_summary"], digests2["/user_todo_summary"]);
  assert.equal(digests1["/goal_frontier_projection"], digests2["/goal_frontier_projection"]);
  assert.equal(
    digests1["/goal_boundary/checkpointed_boundary_authority/entries"],
    digests2["/goal_boundary/checkpointed_boundary_authority/entries"],
  );

  // 3. Inline fallback when original_context_readable is false: preserves full sources with zero offloads.
  const inlineResult = evaluateTurnEnvelope({
    operation: "host_context",
    payload: decision1,
    complete_host_request: header1,
    include_model_context: true,
    original_context_readable: false,
  });
  assert.equal(inlineResult.model_context_offloaded_pointers, undefined);
  const inlineContext = applyChanges(decision1, inlineResult.model_context_changes as Record<string, unknown>);
  const inlineSources = (((inlineContext.interaction_contract as Record<string, unknown>).agent_channel as Record<string, unknown>).work_context as Record<string, unknown>).sources as unknown[];
  assert.equal(inlineSources.length, 3);

  // 4. Active turn-start hook rows preserve failures, observation_count, and agent_read_required.
  const hooks = thinContext1.turn_start_capability_hook_dispatch as Record<string, unknown>;
  assert.deepEqual(hooks.failures, []);
  const hookRows = hooks.results as Array<Record<string, unknown>>;
  assert.equal(hookRows.length, 1);
  assert.equal(hookRows[0].hook_id, "hook.b");
  assert.equal(hookRows[0].status, "observed");
  assert.equal(hookRows[0].observation_count, 1);
  assert.equal(hookRows[0].agent_read_required, true);
  assert.equal("readback" in hookRows[0], false);
});


test("captured host opening carries quota's original unread pointer and the current write scope", () => {
  const decision = makeHeavyDecision("goal", "todo", [{kind: "explore_turn_context", source: "explore",
    content: {ok: true, graph_enabled: true, graph: {writeback_results: ["work".repeat(5000)]}}}]);
  const binding = decision.contract_binding as Record<string, unknown>;
  const capture = {schema_version: "loopx_turn_host_request_v1", turn_key: "sha256:" + "1".repeat(64),
    source_decision_hash: binding.content_hash};
  const projected = evaluateTurnEnvelope({operation: "host_context", payload: decision, complete_host_request: capture,
    include_model_context: true, original_context_readable: true, model_context_read_command: "read --select '<pointer>'"});
  const view = applyChanges(decision, projected.model_context_changes as Record<string, unknown>);
  const pointer = "/interaction_contract/agent_channel/work_context/sources/3/content/graph/writeback_results";
  const details = view.context_details as Record<string, unknown>;
  const unread = details.unread_context_index as Record<string, unknown>;
  assert.ok((unread.pointers as string[]).includes(pointer));
  assert.equal(details.command_template, "read --select '<pointer>'");
  const boundary = view.goal_boundary as Record<string, Record<string, unknown>>;
  assert.deepEqual(boundary.checkpointed_boundary_authority.active_write_scope, ["**"]);
});


test("projectThinCapturedModelContext offloads todo_backlog_hygiene on normal captured turns and retains inline on replan turns", () => {
  const hygiene = {
    schema_version: "todo_backlog_hygiene_v0",
    observed_at: "2026-12-11T00:00:00Z",
    agent_id: "codex-alpha",
    thresholds: {stale_days: 7, max_findings: 8, done_anchor_limit: 50},
    totals: {open_count: 14, done_count: 42, finding_count: 8},
    counts_by_finding: {stale_open: 5, duplicate_candidate: 3},
    owner_breakdown: [{agent_id: "codex-alpha", count: 8}],
    findings: Array.from({length: 8}, (_, index) => ({
      finding_id: `hyg_${index}`,
      kind: "stale_open",
      todo_id: `todo_stale_${index}`,
      summary: `Stale open Todo item ${index} awaiting triage or closure during next replan.`,
    })),
    truncated_finding_count: 2,
    summary_digest: "a".repeat(64),
    replan_triage_hint: {
      triage_recommended: true,
      suppressed_by_digest: false,
      reason: "new backlog hygiene findings exceed threshold",
    },
  };

  const baseDecision = makeHeavyDecision("goal", "todo");
  const rawNormal = {...baseDecision, todo_backlog_hygiene: hygiene};
  delete (rawNormal as Record<string, unknown>).schema_version;
  delete (rawNormal as Record<string, unknown>).contract_binding;
  const normalComplete = evaluateTurnEnvelope({
    operation: "compose_complete",
    payload: rawNormal,
    scheduler_execution_args: "",
  });
  const normalHeader = {
    schema_version: "loopx_turn_host_request_v1",
    turn_key: "sha256:" + "1".repeat(64),
    source_decision_hash: (normalComplete.contract_binding as Record<string, string>).content_hash,
  };
  const normalThin = evaluateTurnEnvelope({
    operation: "host_context",
    payload: normalComplete,
    complete_host_request: normalHeader,
    include_model_context: true,
    original_context_readable: true,
  });
  const normalPointers = normalThin.model_context_offloaded_pointers as string[];
  const normalDigests = normalThin.model_context_section_digests as Record<string, string>;
  assert.ok(normalPointers.includes("/todo_backlog_hygiene"));
  assert.match(normalDigests["/todo_backlog_hygiene"], /^[0-9a-f]{16}$/);
  const normalView = applyChanges(normalComplete, normalThin.model_context_changes as Record<string, unknown>);
  assert.deepEqual(normalView.todo_backlog_hygiene, {
    schema_version: "todo_backlog_hygiene_v0",
    summary_digest: "a".repeat(64),
    finding_count: 10,
    triage_recommended: true,
    suppressed_by_digest: false,
    offloaded: true,
    pointer: "/todo_backlog_hygiene",
  });
  assert.ok(
    JSON.stringify(normalView.todo_backlog_hygiene).length < JSON.stringify(hygiene).length / 4,
    "compact todo_backlog_hygiene stub must be >75% smaller than full report",
  );
  assert.deepEqual(normalComplete.todo_backlog_hygiene, hygiene);

  // Non-captured fallback retains full todo_backlog_hygiene inline.
  const inlineResult = evaluateTurnEnvelope({
    operation: "host_context",
    payload: normalComplete,
    complete_host_request: normalHeader,
    include_model_context: true,
    original_context_readable: false,
  });
  assert.equal(inlineResult.model_context_offloaded_pointers, undefined);
  const inlineView = applyChanges(normalComplete, inlineResult.model_context_changes as Record<string, unknown>);
  assert.deepEqual(inlineView.todo_backlog_hygiene, hygiene);

  // Replan turns retain full todo_backlog_hygiene inline for immediate triage.
  const rawReplan = {
    ...rawNormal,
    effective_action: "autonomous_replan_required",
    replan_action_packet: {
      schema_version: "replan_action_packet_v0",
      decision: "replan_required",
      obligation_id: "ob-hygiene-1",
    },
  };
  const replanComplete = evaluateTurnEnvelope({
    operation: "compose_complete",
    payload: rawReplan,
    scheduler_execution_args: "",
  });
  const replanHeader = {
    schema_version: "loopx_turn_host_request_v1",
    turn_key: "sha256:" + "2".repeat(64),
    source_decision_hash: (replanComplete.contract_binding as Record<string, string>).content_hash,
  };
  const replanThin = evaluateTurnEnvelope({
    operation: "host_context",
    payload: replanComplete,
    complete_host_request: replanHeader,
    include_model_context: true,
    original_context_readable: true,
  });
  const replanPointers = (replanThin.model_context_offloaded_pointers as string[] | undefined) ?? [];
  assert.equal(replanPointers.includes("/todo_backlog_hygiene"), false);
  const replanView = applyChanges(replanComplete, replanThin.model_context_changes as Record<string, unknown>);
  assert.deepEqual(replanView.todo_backlog_hygiene, hygiene);
});
