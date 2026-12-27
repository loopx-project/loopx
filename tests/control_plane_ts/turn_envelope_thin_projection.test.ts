import assert from "node:assert/strict";
import test from "node:test";
import { canonicalHash } from "../../loopx/control_plane/quota/turn_envelope_codec.ts";

import { evaluateTurnEnvelope } from "../../loopx/control_plane/quota/turn_envelope.ts";
import { LIVE_STRIDE_STRATEGY, strideControlContract } from "../../loopx/control_plane/work_items/stride_policy.ts";

function applyChanges(source: Record<string, unknown>, projection: Record<string, unknown>): Record<string, unknown> {
  const result = structuredClone(source);
  type Path = Array<string | number>;
  for (const raw of (projection.changes as Array<{path: Path; from?: Path; remove?: boolean; value?: unknown}>) ?? []) {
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
      const value = raw.from ? raw.from.reduce<unknown>((row, key) =>
        (row as Record<string | number, unknown>)[key], source) : raw.value;
      (cursor as Record<string | number, unknown>)[last] = structuredClone(value);
    }
  }
  return result;
}

function makeHeavyDecision(sourcePayload: string, todoNote: string, extraSources: Record<string, unknown>[] = [],
  extra: Record<string, unknown> = {}): Record<string, unknown> {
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
    payload: {...raw, ...extra},
    scheduler_execution_args: "",
  }) as Record<string, unknown>;
}

test("captured execution keeps candidate controls and retrieves only sibling prose on demand", () => {
  const pointer = "/capability_gate/runnable_candidates";
  const sibling = {schema_version: "todo_item_v0", todo_id: "sibling", title: "Other work", note: "review",
    text: "long sibling detail ".repeat(150), priority: "P1", claimed_by: "peer",
    continuation_hint: {next: "check"}, required_capabilities: ["build"], unknown_control: {stop: true}};
  const selected = {...sibling, todo_id: "todo_primary_01", text: "current task", note: "pending proof"};
  const gate = {schema_version: "capability_gate_v0", action: "run", runnable_count: 2,
    runnable_candidates: [sibling, selected], blocked_candidates: [{todo_id: "blocked", text: sibling.text + "!"}],
    repair_missing: ["publish"]};
  const project = (overrides: Record<string, unknown> = {}, readable = true, extra: Record<string, unknown> = {}) => {
    const original = {...gate, ...overrides};
    const decision = makeHeavyDecision("origin", "scope", [], {capability_gate: structuredClone(original), ...extra});
    const result = evaluateTurnEnvelope({operation: "host_context", payload: decision,
      complete_host_request: {schema_version: "loopx_turn_host_request_v1", turn_key: "sha256:" + "1".repeat(64),
        source_decision_hash: (decision.contract_binding as Record<string, string>).content_hash},
      original_context_readable: readable, include_model_context: true});
    assert.deepEqual(decision.capability_gate, original);
    const view = applyChanges(decision, result.model_context_changes as Record<string, unknown>);
    return {gate: view.capability_gate, original,
      digest: (result.model_context_section_digests as Record<string, string> | undefined)?.[pointer]};
  };
  const thin = project();
  const {title, text, note, ...controls} = sibling;
  assert.deepEqual(thin.gate, {...gate, runnable_candidates: [controls, selected],
    runnable_candidate_prose_pointer: pointer});
  assert.equal(thin.digest, canonicalHash(gate.runnable_candidates).slice(7, 23));
  assert.notEqual(thin.digest, project({runnable_candidates: [{...sibling, note: "changed"}, selected]}).digest);
  const paused = makeHeavyDecision("origin", "scope").interaction_contract as {agent_channel: {delivery_allowed: boolean}};
  paused.agent_channel.delivery_allowed = false;
  for (const full of [
    project({}, false), project({action: "blocked"}), project({runnable_count: 3}),
    project({runnable_candidates: [{...sibling, text: "short"}, selected]}),
    project({runnable_candidates: [{...sibling, note: {stop: true}}, selected]}),
    project({runnable_candidates: [sibling, {...selected, todo_id: "elsewhere"}]}),
    project({blocked_candidates: [sibling]}), project({runnable_candidate_prose_pointer: "existing"}),
    project({runnable_candidates: [{...sibling, todo_id: " "}, selected]}),
    project({}, true, {interaction_contract: paused}),
    project({}, true, {selected_todo: null}), project({}, true, {replan_action_packet: {}}),
  ]) {
    assert.deepEqual(full.gate, full.original);
    assert.equal(full.digest, undefined);
  }
});

test("a captured Turn reuses Quota's current requirements and keeps history selectable without bulk reads", () => {
  const outcomes = Array.from({length: 32}, (_, index) => ({
    id: "outcome-" + index, owner_agent_id: "worker-a", objective: "Verify result " + index,
    todo_ids: [index ? "historic-" + index : "todo_primary_01"],
    ...(index % 2 ? {owner_registration_missing: true} : {}),
    sources: [{ref: "fixture-" + index, summary: "A long supporting note. ".repeat(480)}],
    requirements: [{id: "check", description: "Current criterion " + index, status: "unverified", planning_satisfied: false}],
  }));
  const source = {source: "goal_acceptance", ordering: "before_work", content: {status: "loaded",
    provider_revision: "live", decision_read_from_provider: true, legacy_fallback_used: false,
    outcome_context: {schema_version: "outcome_context_navigation_v1", goal_id: "fixture-thin-goal",
      agent_id: "worker-a", todo_id: "todo_primary_01", provider_revision: "live", outcome_revision: 1,
      coverage_complete: true, suggested_outcome_ids: ["outcome-0"]},
    goal_acceptance_contract: {outcome_requirements: {schema_version: "loopx_goal_outcomes_v0",
      revision: 1, current_lifetime: true, outcomes}}}};
  const project = (other: string, readable = true) => {
    const decision = makeHeavyDecision(other, "scope", [source]);
    const digest = (decision.contract_binding as Record<string, string>).content_hash;
    const before = structuredClone(decision);
    const header = {schema_version: "loopx_turn_host_request_v1", turn_key: "sha256:" + "2".repeat(64),
      source_decision_hash: digest, detail_ref: {captured_decision: {
        path: "fixture.json", sha256: "d".repeat(64), turn_key: "sha256:" + "2".repeat(64),
        source_hash_ref: "$.source_decision_hash", goal_id: decision.goal_id, agent_id: "worker-a"}}};
    const result = evaluateTurnEnvelope({operation: "host_context", payload: decision, complete_host_request: header,
      original_context_readable: readable, model_context_read_command: "read --select '<pointer>'", include_model_context: true});
    assert.deepEqual(decision, before);
    const view = applyChanges(decision, result.model_context_changes as Record<string, unknown>);
    const {work_context: work} = (view.interaction_contract as {
      agent_channel: {work_context: {sources?: unknown[]; sources_offloaded?: boolean}}
    }).agent_channel;
    return {view, work, result};
  };
  const {view, work, result} = project("Current goal");
  const base = "/interaction_contract/agent_channel/work_context/sources";
  assert.ok(Array.isArray(work.sources), "the progressive view was replaced by a raw-only reader");
  assert.equal(work.sources_offloaded, undefined);
  assert.ok(!(result.model_context_offloaded_pointers as string[]).includes(base));
  assert.equal((result.model_context_section_digests as Record<string, string>)[base], undefined);
  const loaded = (work.sources[3] as typeof source).content.goal_acceptance_contract.outcome_requirements.outcomes;
  assert.deepEqual(loaded[0].requirements, outcomes[0].requirements);
  assert.equal(loaded[1].owner_registration_missing, true);
  assert.equal(loaded[1].requirements, undefined);
  const address = base + "/3/content/goal_acceptance_contract/outcome_requirements/outcomes/1";
  assert.equal(Reflect.get(loaded[1], "supporting_material_pointer"), address);
  assert.equal((view.context_details as Record<string, string>).sha256, "d".repeat(64));
  assert.ok(JSON.stringify(view).length < 90_000);
  assert.ok(project("Conservative coverage. ".repeat(8100)).work.sources);
  const indexed = () => {
    const {work} = project("oversize ".repeat(31000));
    assert.equal(work.sources_offloaded, true);
    return (Reflect.get(work, "source_index") as Record<string, unknown>[])[3];
  };
  const selectors = String(indexed().before_work_select).split("--select ").map(value => value.trim());
  const rows = base + "/3/content/goal_acceptance_contract/outcome_requirements/outcomes";
  assert.ok(selectors.includes(rows + "/0"));
  assert.ok(!selectors.includes(rows + "/1") && !selectors.includes(rows));
  source.content.provider_revision = "newer";
  const fallback = indexed();
  assert.equal(fallback.before_work_select, undefined);
  assert.equal(fallback.pointer, base + "/3");
  source.content.provider_revision = "live";
  source.content.outcome_context.suggested_outcome_ids = outcomes.map(row => row.id);
  assert.equal(indexed().before_work_select, undefined);
  source.content.outcome_context.suggested_outcome_ids = ["outcome-0"];
  for (const key of ["future/constraint", "x".repeat(9000)]) {
    Reflect.set(source.content, key, true);
    assert.equal(indexed().before_work_select, undefined);
    Reflect.deleteProperty(source.content, key);
  }
  assert.deepEqual(project("Current goal", false).work.sources?.[3], source);
  // A partial or absent navigation map cannot prove the other criteria irrelevant.
  for (const coverage of [false, undefined]) {
    if (coverage === undefined) Reflect.deleteProperty(source.content, "outcome_context");
    else source.content.outcome_context.coverage_complete = coverage;
    const required = (project("Check all").work.sources?.[3] as typeof source)
      .content.goal_acceptance_contract.outcome_requirements.outcomes;
    assert.deepEqual(required.map(row => row.requirements), outcomes.map(row => row.requirements));
  }
});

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


test("replan exposes the peer watch count even when Quota samples the items", () => {
  const raw = makeHeavyDecision("goal", "todo");
  for (const key of ["schema_version", "contract_binding", "selected_todo"]) delete raw[key];
  raw.effective_action = "autonomous_replan_required";
  raw.replan_action_packet = {schema_version: "replan_action_packet_v0", decision: "replan_required",
    obligation_id: "watch-review"};
  const signal = {count: 7, items: [{claimed_by: "observer", todo_id: "todo_watch"}]};
  const summary = raw.agent_todo_summary as Record<string, unknown>;
  const project = (count: unknown, readable = true) => {
    summary.stale_peer_watches = {...signal, count};
    const decision = evaluateTurnEnvelope({operation: "compose_complete", payload: raw, scheduler_execution_args: ""});
    const header = {schema_version: "loopx_turn_host_request_v1", turn_key: "sha256:" + "2".repeat(64),
      source_decision_hash: (decision.contract_binding as Record<string, string>).content_hash};
    const result = evaluateTurnEnvelope({operation: "host_context", payload: decision, complete_host_request: header,
      original_context_readable: readable, include_model_context: true});
    const view = applyChanges(decision, result.model_context_changes as Record<string, unknown>);
    return (view.agent_todo_summary as Record<string, unknown>).stale_peer_watches;
  };
  assert.deepEqual(project(7), {count: 7, diagnostic_only: true, pointer: "/agent_todo_summary/stale_peer_watches"});
  assert.deepEqual(project(7, false), signal);
  for (const count of [0, -1, "7", 0.5]) assert.equal(project(count), undefined);
});

test("thin summary and staged replan review keep overdue and unscheduled monitor counts visible", () => {
  const raw = makeHeavyDecision("goal", "todo");
  for (const key of ["schema_version", "contract_binding", "selected_todo"]) delete raw[key];
  raw.effective_action = "autonomous_replan_required";
  raw.autonomous_replan_obligation = {
    schema_version: "autonomous_replan_obligation_v0",
    required: true,
    obligation_id: "replan-monitor-counts",
    triggers: [{kind: "periodic_review_due"}],
    replan_context: {
      schema_version: "replan_context_v0",
      context_id: "ctx-monitor-counts",
      obligation_id: "replan-monitor-counts",
      stride_strategy: LIVE_STRIDE_STRATEGY,
      core_goal: {objective: "Keep overdue monitors visible during replanning."},
      evidence: [{evidence_ref: "ev-1"}],
      evidence_count: 1,
      coverage_ledger: [],
      coverage_count: 0,
      coverage_truncated: false,
      uncovered_frontier: {required_any_of: ["fresh_vision_path_outcome"]},
    },
  };
  const context = (raw.autonomous_replan_obligation as Record<string, unknown>).replan_context as Record<string, unknown>;
  raw.replan_action_packet = {
    schema_version: "replan_action_packet_v0",
    decision: "replan_required",
    obligation_id: "replan-monitor-counts",
    required_outcome: ["fresh_vision_path_outcome"],
    allowed_terminal: ["no_followup"],
    planning_guidance: ["Check due monitors."],
    stride_control: strideControlContract(context, "replan-monitor-counts"),
  };
  const summary = raw.agent_todo_summary as Record<string, unknown>;
  Object.assign(summary, {
    monitor_due_count: 9,
    watch_only_monitor_due_count: 5,
    monitor_schedule_gap_count: 1,
    stale_peer_watches: {
      count: 1,
      items: [{claimed_by: "observer", todo_id: "todo_peer_watch", next_due_at: "2026-01-01T00:00:00Z"}],
      action: "Verify peer readiness.",
    },
    overdue_monitor_turn: {todo_id: "todo_ordinary_due", after_todo_id: "todo_primary_01"},
    monitor_due_items: [{
      todo_id: "todo_watch_due", priority: "P2", action_kind: "monitor",
      target_key: "upstream-feed", next_due_at: "2026-01-01T00:00:00Z", watch_only: "true",
      text: "Long body omitted from compact review sample.",
    }],
    watch_only_monitor_due_items: [{
      todo_id: "todo_watch_due", priority: "P2", target_key: "upstream-feed",
      next_due_at: "2026-01-01T00:00:00Z", watch_only: "true",
    }],
    non_watch_only_monitor_due_items: [{
      todo_id: "todo_ordinary_due", priority: "P2", action_kind: "monitor",
      target_key: "legacy-due-only", next_due_at: "2026-01-01T00:05:00Z",
    }],
    monitor_schedule_gap_items: [{
      todo_id: "todo_gap", priority: "P1", action_kind: "monitor", target_key: "missing-due",
    }],
  });
  const decision = evaluateTurnEnvelope({operation: "compose_complete", payload: raw, scheduler_execution_args: ""});
  const sourceHash = (decision.contract_binding as Record<string, string>).content_hash;
  const header = {schema_version: "loopx_turn_host_request_v1", turn_key: "sha256:" + "3".repeat(64),
    source_decision_hash: sourceHash};
  const thinResult = evaluateTurnEnvelope({operation: "host_context", payload: decision, complete_host_request: header,
    original_context_readable: true, include_model_context: true});
  const thinView = applyChanges(decision, thinResult.model_context_changes as Record<string, unknown>);
  const thinSummary = thinView.agent_todo_summary as Record<string, unknown>;
  assert.equal(thinSummary.monitor_due_count, 9);
  assert.equal(thinSummary.watch_only_monitor_due_count, 5);
  assert.equal(thinSummary.monitor_schedule_gap_count, 1);
  assert.deepEqual(thinSummary.overdue_monitor_turn, {todo_id: "todo_ordinary_due", after_todo_id: "todo_primary_01"});

  const review = evaluateTurnEnvelope({operation: "replan_view", payload: decision, source_hash: sourceHash, stage: "review"});
  const reviewSummary = review.agent_todo_summary as Record<string, unknown>;
  assert.equal(reviewSummary.monitor_due_count, 9);
  assert.equal(reviewSummary.watch_only_monitor_due_count, 5);
  assert.equal(reviewSummary.monitor_schedule_gap_count, 1);
  assert.deepEqual(reviewSummary.overdue_monitor_turn, {todo_id: "todo_ordinary_due", after_todo_id: "todo_primary_01"});
  assert.equal((reviewSummary.stale_peer_watches as Record<string, unknown>).count, 1);
  assert.equal((reviewSummary.stale_peer_watches as Record<string, unknown>).diagnostic_only, true);
  assert.equal((reviewSummary.stale_peer_watches as Record<string, unknown>).pointer, "/agent_todo_summary/stale_peer_watches");
  assert.deepEqual(reviewSummary.non_watch_only_monitor_due_items, [{
    todo_id: "todo_ordinary_due", priority: "P2", action_kind: "monitor",
    target_key: "legacy-due-only", next_due_at: "2026-01-01T00:05:00Z",
  }]);

  for (const invalid of [0, -1, "9", 0.5]) {
    const cleanRaw = structuredClone(raw);
    const cleanSummary = cleanRaw.agent_todo_summary as Record<string, unknown>;
    cleanSummary.monitor_due_count = invalid;
    cleanSummary.watch_only_monitor_due_count = invalid;
    cleanSummary.monitor_schedule_gap_count = invalid;
    delete cleanSummary.stale_peer_watches;
    delete cleanSummary.overdue_monitor_turn;
    const cleanDecision = evaluateTurnEnvelope({operation: "compose_complete", payload: cleanRaw, scheduler_execution_args: ""});
    const cleanHash = (cleanDecision.contract_binding as Record<string, string>).content_hash;
    const cleanThin = applyChanges(cleanDecision, evaluateTurnEnvelope({
      operation: "host_context", payload: cleanDecision,
      complete_host_request: {...header, source_decision_hash: cleanHash},
      original_context_readable: true, include_model_context: true,
    }).model_context_changes as Record<string, unknown>);
    const cleanThinSummary = cleanThin.agent_todo_summary as Record<string, unknown>;
    assert.equal(cleanThinSummary.monitor_due_count, undefined);
    assert.equal(cleanThinSummary.watch_only_monitor_due_count, undefined);
    assert.equal(cleanThinSummary.monitor_schedule_gap_count, undefined);
    const cleanReview = evaluateTurnEnvelope({operation: "replan_view", payload: cleanDecision,
      source_hash: cleanHash, stage: "review"});
    assert.equal(cleanReview.agent_todo_summary, undefined);
  }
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

test("only a journal-bound pair of readers can replace duplicate replan instructions", () => {
  type Obj = Record<string, unknown>;
  const obligation_id = "replan-x";
  const context = {schema_version: "replan_context_v0", context_id: "ctx-x", obligation_id,
    stride_strategy: LIVE_STRIDE_STRATEGY, core_goal: {objective: "Verify the result"},
    decision_followthrough: {guidance: "Keep the original scope.", recorded_progress_count: 1},
    evidence: [{evidence_ref: "e1", summary: "Preserve this source-only detail."}]};
  const packet = {schema_version: "replan_action_packet_v0", decision: "replan_required", obligation_id,
    planning_guidance: ["Read the original evidence before choosing the next step. ".repeat(24)],
    stride_control: strideControlContract(context, obligation_id), writeback_contract: {rule: "Preserve the receipt."}};
  const raw = makeHeavyDecision("goal", "todo");
  for (const key of ["schema_version", "contract_binding", "selected_todo"]) delete raw[key];
  const argv = ["loopx"];
  const path = "captures/original.json";
  const channel = (value: Obj) => ((value.interaction_contract as Obj).agent_channel as Obj).work_context as Obj;
  const project = (source: Obj, mutate?: (readers: Obj, capture: Obj) => void, readable = true,
      fixture?: {context: Obj; sources: Obj[]}) => {
    const input = structuredClone(raw);
    if (fixture) channel(input).sources = fixture.sources;
    const decision = evaluateTurnEnvelope({operation: "compose_complete", scheduler_execution_args: "",
      payload: {...input, effective_action: "autonomous_replan_required", replan_action_packet: source,
        autonomous_replan_obligation: {schema_version: "autonomous_replan_obligation_v0",
          required: true, obligation_id, replan_context: fixture?.context ?? context}}});
    const source_hash = (decision.contract_binding as Obj).content_hash;
    const turn_key = "sha256:" + "a".repeat(64);
    const header = evaluateTurnEnvelope({operation: "bind_capture", payload: decision, turn_key,
      captured_decision_path: path, turn_instance_id: "turn-x", reader_argv: argv,
      complete_host_request: {schema_version: "loopx_turn_host_request_v1", turn_key, source_decision_hash: source_hash}});
    const detail = header.detail_ref as Obj;
    const capture = detail.captured_decision as Obj;
    capture.sha256 = "d".repeat(64);
    mutate?.(detail.replan_action_packet as Obj, capture);
    const original = structuredClone(decision);
    const result = evaluateTurnEnvelope({operation: "host_context", payload: decision,
      complete_host_request: header, include_model_context: true, original_context_readable: readable,
      model_context_reader_argv: argv, model_context_read_command: "read --select '<pointer>'"});
    assert.deepEqual(decision, original);
    const view = applyChanges(decision, result.model_context_changes as Obj);
    if (!fixture) {
      assert.deepEqual(view.autonomous_replan_obligation, original.autonomous_replan_obligation);
      assert.deepEqual(channel(view), channel(original));
    }
    const review = (view.autonomous_replan_obligation as Obj).replan_context as Obj;
    return {view: view.replan_action_packet as Obj, digests: result.model_context_section_digests as Obj,
      core: review?.core_goal as Obj, sources: channel(view).sources as Obj[],
      obligation: view.autonomous_replan_obligation as Obj, readers: detail.replan_action_packet as Obj,
      stage: (stage: string, outcome_ref?: string) => evaluateTurnEnvelope({operation: "replan_view", payload: decision,
        stage, source_hash, captured_decision_path: path, ...(outcome_ref ? {outcome_ref} : {})})};
  };
  const saved = project(packet);
  const review = saved.stage("review"), writer = saved.stage("writeback");
  assert.deepEqual(review.planning_guidance, packet.planning_guidance);
  assert.deepEqual(review.decision_value_review, packet.stride_control.decision_value_review);
  assert.deepEqual((writer.stride_control as Obj).compact_authoring, packet.stride_control.compact_authoring);
  assert.deepEqual(saved.view.writeback_contract, packet.writeback_contract);
  assert.deepEqual(saved.view.planning_guidance, packet.planning_guidance);
  assert.equal(Object.hasOwn(saved.view, "stride_control"), false);
  assert.match(String(saved.digests["/replan_action_packet/stride_control"]), /^[a-f0-9]{16}$/);
  assert.deepEqual(project(packet, undefined, false).view, packet);
  assert.deepEqual(project(packet, readers => {delete readers.review;}).view, packet);
  assert.deepEqual(project(packet, readers => {readers.writeback = readers.review;}).view, packet);
  assert.deepEqual(project(packet, readers => {
    readers.review = String(readers.review).replace(path, "captures/other.json");
  }).view, packet);
  assert.deepEqual(project(packet, (_, capture) => {delete capture.sha256;}).view, packet);
  const {stride_control: _stride, ...withoutStride} = packet;
  assert.deepEqual(project(withoutStride).view, withoutStride);
  const different = {...packet, stride_control: {...packet.stride_control, decision_followthrough: {guidance: "Different."}}};
  assert.deepEqual(project(different).view.stride_control, different.stride_control);
  const extended = {...packet, stride_control: {...packet.stride_control, additional_constraint: "Keep this visible."}};
  assert.deepEqual(project(extended).view.stride_control, extended.stride_control);

  // Scope the same outcome differently in two registered sources. No ID-only
  // deduplication or guessed command can substitute either revision.
  const outcome = {id: "shared", owner_agent_id: "worker-a", objective: "Keep both revisions", revision: 3,
    requirements: [{id: "req", description: "Read the original evidence", status: "unverified", planning_satisfied: false}],
    sources: [{ref: "source", summary: "captured detail ".repeat(512)}]};
  const other = {...outcome, owner_agent_id: "worker-b", revision: 4, extra: {retain: true}};
  const acceptance = (item: Obj) => ({checks: ["test"], outcome_requirements: {
    schema_version: "loopx_goal_outcomes_v0", revision: 5, outcomes: [item], acceptance_gaps: ["open"]}});
  const owner = {...context.core_goal, acceptance_contract: acceptance(outcome)};
  const work = {source: "goal_acceptance", content: {status: "loaded", goal_acceptance_contract: acceptance(other)}};
  const unavailable = {...work, content: {...work.content, status: "unavailable"}};
  const reserved = {...work, content: {...work.content, outcome_requirements_index: {custom: true}}};
  const fixture = {context: {...context, core_goal: owner},
    sources: [work, structuredClone(unavailable), structuredClone(reserved)]};
  const staged = {...packet, stride_control: strideControlContract(fixture.context, obligation_id)};
  const indexed = project(staged, undefined, true, fixture);
  const [coreRef] = (indexed.core.outcome_requirements_index as Obj).outcome_refs as string[];
  const content = indexed.sources[0].content as Obj;
  const index = content.outcome_requirements_index as Obj;
  const [workRef] = index.outcome_refs as string[];
  assert.notEqual(coreRef, workRef);
  assert.deepEqual(index.acceptance_gaps, ["open"]);
  assert.deepEqual(content.goal_acceptance_contract, {checks: ["test"]});
  assert.deepEqual(indexed.sources.slice(1), [unavailable, reserved]);
  assert.deepEqual(indexed.stage("acceptance", coreRef).outcome, outcome);
  assert.deepEqual(indexed.stage("acceptance", workRef).outcome, other);
  const directory = indexed.stage("review").acceptance_index as Obj;
  assert.deepEqual(new Set((directory.outcomes as Obj[]).map(row => row.outcome_ref)), new Set([coreRef, workRef]));
  // A large UTF-8 review must not ride along with its mandatory reader.
  // Losing either bound stage must put the inline facts back.
  const large = {...fixture.context, evidence: [{evidence_ref: "e2", summary: "验".repeat(12_000)}]};
  const heavy = {...fixture, context: large};
  const bound = {...packet, stride_control: strideControlContract(large, obligation_id)};
  const compact = project(bound, undefined, true, heavy);
  assert.deepEqual(compact.obligation, {schema_version: "autonomous_replan_obligation_v0",
    required: true, obligation_id, context_read: compact.readers.review});
  assert.match(String(compact.digests["/autonomous_replan_obligation/replan_context"]), /^[a-f0-9]{16}$/);
  assert.deepEqual(compact.stage("review").evidence, [{evidence_ref: "e2"}]);
  assert.equal(compact.digests["/autonomous_replan_obligation/replan_context"], canonicalHash(large).slice(7, 23));
  assert.deepEqual(compact.stage("acceptance", coreRef).outcome, outcome);
  assert.deepEqual(compact.stage("writeback").stride_control, indexed.stage("writeback").stride_control);
  for (const fallback of [
    project(bound, undefined, false, heavy),
    project(bound, readers => {delete readers.writeback;}, true, heavy),
    project(bound, readers => {readers.review = String(readers.review).replace(path, "other");}, true, heavy),
    project({...bound, stride_control: {...bound.stride_control, extra_rule: true}}, undefined, true, heavy),
  ]) {
    assert.deepEqual((fallback.obligation.replan_context as Obj).evidence, large.evidence);
    assert.equal(fallback.obligation.context_read, undefined);
  }
  const bad = project(staged, readers => {delete readers.writeback;}, true, fixture);
  assert.equal(bad.core.outcome_requirements_index, undefined);
  assert.equal((bad.sources[0].content as Obj).outcome_requirements_index, undefined);
  assert.ok(JSON.stringify(indexed.core).length + JSON.stringify(content).length <
    JSON.stringify(bad.core).length + JSON.stringify(bad.sources[0].content).length);

  // A retained reference must still reach the source it names, even if only
  // the requirements (rather than the entire contract) were deduplicated.
  for (const sameContract of [true, false]) {
    const donor = {...acceptance(outcome), checks: sameContract ? ["test"] : ["different"]};
    const shared = project(staged, undefined, true, {context: fixture.context, sources: [
      {...work, content: {...work.content, goal_acceptance_contract: donor}},
    ]});
    const path = "$.interaction_contract.agent_channel.work_context.sources[0].content.goal_acceptance_contract";
    if (sameContract) assert.equal(shared.core.acceptance_contract_ref, path);
    else assert.equal((shared.core.acceptance_contract as Obj).outcome_requirements_ref, path + ".outcome_requirements");
    assert.equal(shared.core.outcome_requirements_index, undefined);
    const {sources: _evidence, ...required} = outcome;
    const pointer = "/interaction_contract/agent_channel/work_context/sources/0/content/" +
      "goal_acceptance_contract/outcome_requirements/outcomes/0";
    assert.deepEqual((shared.sources[0].content as Obj).goal_acceptance_contract, {
      ...donor, outcome_requirements: {...donor.outcome_requirements,
        outcomes: [{...required, supporting_material_pointer: pointer}]},
    });
    const scoped = shared.stage("review").acceptance_index as Obj;
    const [row] = scoped.outcomes as Obj[];
    assert.deepEqual(shared.stage("acceptance", String(row.outcome_ref)).outcome, outcome);
  }
});
