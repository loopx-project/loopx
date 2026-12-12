import assert from "node:assert/strict";
import test from "node:test";

import {
  TODO_BACKLOG_HYGIENE_SCHEMA_VERSION,
  extractTriagedBacklogHygieneDigests,
  projectTodoBacklogHygieneTriage,
  triageTodoBacklogHygiene,
} from "../../loopx/control_plane/todos/backlog_hygiene.ts";
import { projectTodoQuotaPlanning } from "../../loopx/control_plane/todos/quota_selection.ts";

const OBSERVED_AT = "2026-12-07T10:00:00Z";

test("triageTodoBacklogHygiene classifies zombie blocked, stale blocked, and overdue ready deferred items", () => {
  const report = triageTodoBacklogHygiene({
    todos: [
      {
        todo_id: "todo_zombie_01",
        status: "blocked",
        claimed_by: null,
        priority: "P1",
        reason: "",
        updated_at: "2026-12-06T10:00:00Z",
      },
      {
        todo_id: "todo_stale_blocked_02",
        status: "blocked",
        claimed_by: "agent-alpha",
        priority: "P1",
        reason: "waiting on manual external check",
        updated_at: "2026-12-01T10:00:00Z",
      },
      {
        todo_id: "todo_recent_blocked_03",
        status: "blocked",
        claimed_by: "agent-alpha",
        priority: "P2",
        reason: "temporarily blocked on review",
        updated_at: "2026-12-07T08:00:00Z",
      },
      {
        todo_id: "todo_self_ready_04",
        status: "deferred",
        claimed_by: "agent-self",
        priority: "P1",
        resume_when: "resume_at:2026-12-05T10:00:00Z",
        resume_ready: true,
        resume_condition: {
          kind: "resume_at",
          scheduled_for: "2026-12-05T10:00:00Z",
        },
        updated_at: "2026-12-05T09:00:00Z",
      },
      {
        todo_id: "todo_other_orphaned_05",
        status: "deferred",
        claimed_by: "agent-other",
        priority: "P1",
        resume_when: "resume_at:2026-11-19T10:00:00Z",
        resume_ready: true,
        resume_condition: {
          kind: "resume_at",
          scheduled_for: "2026-11-19T10:00:00Z",
        },
        updated_at: "2026-11-17T10:00:00Z",
      },
      {
        todo_id: "todo_healthy_future_06",
        status: "deferred",
        claimed_by: "agent-self",
        priority: "P2",
        resume_when: "resume_at:2026-12-10T10:00:00Z",
        resume_ready: false,
        resume_condition: {
          kind: "resume_at",
          scheduled_for: "2026-12-10T10:00:00Z",
        },
        updated_at: "2026-12-07T09:00:00Z",
      },
      {
        todo_id: "todo_healthy_blocked_clock_07",
        status: "blocked",
        claimed_by: "agent-self",
        priority: "P2",
        resume_when: "resume_at:2026-12-08T10:00:00Z",
        resume_condition: {
          kind: "resume_at",
          scheduled_for: "2026-12-08T10:00:00Z",
        },
        updated_at: "2026-12-07T09:00:00Z",
      },
    ],
    options: {
      observed_at: OBSERVED_AT,
      agent_id: "agent-self",
      stale_blocked_threshold_hours: 72,
      orphaned_ready_threshold_hours: 24,
    },
  });

  assert.equal(report.schema_version, TODO_BACKLOG_HYGIENE_SCHEMA_VERSION);
  assert.equal(report.totals.total_scanned, 7);
  assert.equal(report.totals.blocked_count, 4);
  assert.equal(report.totals.deferred_count, 3);
  assert.equal(report.totals.healthy_waiting_count, 2);
  assert.equal(report.totals.actionable_hygiene_count, 5);
  assert.equal(report.totals.high_severity_count, 4);
  assert.equal(report.totals.requires_replan_triage, true);

  assert.equal(report.counts_by_finding.unclaimed_unexplained_blocked, 1);
  assert.equal(report.counts_by_finding.stale_unconditioned_blocked, 1);
  assert.equal(report.counts_by_finding.active_unconditioned_blocked, 1);
  assert.equal(report.counts_by_finding.current_agent_overdue_ready_deferred, 1);
  assert.equal(report.counts_by_finding.orphaned_other_agent_ready_deferred, 1);
  assert.match(report.summary_digest, /^[0-9a-f]{64}$/);

  // Highest overdue high-severity item sorts first.
  assert.equal(report.findings[0].todo_id, "todo_other_orphaned_05");
  assert.equal(report.findings[0].recommended_action, "reclaim_or_escalate_owner");
  assert.equal(report.findings[1].todo_id, "todo_self_ready_04");
  assert.equal(report.findings[1].recommended_action, "wake_or_reopen_now");
});

test("triageTodoBacklogHygiene detects dangling, already-done, blocked-chain, cyclic, and unconditioned deferred items", () => {
  const report = triageTodoBacklogHygiene({
    todos: [
      {
        todo_id: "todo_done_target",
        status: "done",
        claimed_by: "agent-a",
      },
      {
        todo_id: "todo_stuck_after_done",
        status: "deferred",
        claimed_by: "agent-a",
        resume_when: "todo_done:todo_done_target",
        resume_ready: false,
      },
      {
        todo_id: "todo_dangling_dep",
        status: "deferred",
        claimed_by: "agent-a",
        resume_when: "todo_done:todo_missing_999",
        resume_ready: false,
      },
      {
        todo_id: "todo_cycle_a",
        status: "deferred",
        claimed_by: "agent-b",
        resume_when: "todo_done:todo_cycle_b",
        resume_ready: false,
      },
      {
        todo_id: "todo_cycle_b",
        status: "deferred",
        claimed_by: "agent-b",
        resume_when: "todo_done:todo_cycle_a",
        resume_ready: false,
      },
      {
        todo_id: "todo_root_blocked",
        status: "blocked",
        claimed_by: "agent-c",
        reason: "needs design choice",
        updated_at: "2026-12-07T09:00:00Z",
      },
      {
        todo_id: "todo_waiting_on_blocked",
        status: "deferred",
        claimed_by: "agent-c",
        resume_when: "todo_done:todo_root_blocked",
        resume_ready: false,
      },
      {
        todo_id: "todo_unconditioned_def",
        status: "deferred",
        claimed_by: null,
      },
    ],
    options: {
      observed_at: OBSERVED_AT,
      agent_id: "agent-a",
    },
  });

  assert.equal(report.counts_by_finding.stale_unsatisfied_done_dependency, 1);
  assert.equal(report.counts_by_finding.dangling_dependency_deferred, 1);
  assert.equal(report.counts_by_finding.dependency_cycle_deferred, 2);
  assert.equal(report.counts_by_finding.blocked_dependency_chain_deferred, 1);
  assert.equal(report.counts_by_finding.unconditioned_deferred, 1);
  assert.equal(report.counts_by_finding.active_unconditioned_blocked, 1);
  assert.equal(report.totals.healthy_waiting_count, 0);
});

test("triageTodoBacklogHygiene preserves full-source totals when max_findings truncates display", () => {
  const todos = Array.from({ length: 10 }, (_, idx) => ({
    todo_id: `todo_zombie_${String(idx).padStart(2, "0")}`,
    status: "blocked",
    claimed_by: null,
    reason: "",
  }));
  const report = triageTodoBacklogHygiene({
    todos,
    options: {
      observed_at: OBSERVED_AT,
      max_findings: 3,
    },
  });

  assert.equal(report.totals.blocked_count, 10);
  assert.equal(report.totals.actionable_hygiene_count, 10);
  assert.equal(report.counts_by_finding.unclaimed_unexplained_blocked, 10);
  assert.equal(report.findings.length, 3);
  assert.equal(report.truncated_finding_count, 7);
});

test("triageTodoBacklogHygiene returns clean requires_replan_triage=false when backlog is healthy", () => {
  const report = triageTodoBacklogHygiene({
    todos: [
      {
        todo_id: "todo_open_active",
        status: "open",
        claimed_by: "agent-a",
      },
      {
        todo_id: "todo_future_wait",
        status: "deferred",
        claimed_by: "agent-a",
        resume_when: "resume_at:2026-12-09T00:00:00Z",
        resume_ready: false,
      },
      {
        todo_id: "todo_dep_on_open",
        status: "deferred",
        claimed_by: "agent-a",
        resume_when: "todo_done:todo_open_active",
        resume_ready: false,
      },
    ],
    options: {
      observed_at: OBSERVED_AT,
      agent_id: "agent-a",
    },
  });

  assert.equal(report.totals.requires_replan_triage, false);
  assert.equal(report.totals.actionable_hygiene_count, 0);
  assert.equal(report.totals.healthy_waiting_count, 2);
  assert.deepEqual(report.findings, []);
});

test("summary_digest stays clock-invariant for unchanged backlogs and changes on state transitions", () => {
  const todos = [
    {
      todo_id: "todo_done_anchor",
      status: "done",
      done: true,
      claimed_by: "agent-a",
    },
    {
      todo_id: "todo_stale_done_dep",
      status: "deferred",
      claimed_by: "agent-a",
      resume_when: "todo_done:todo_done_anchor",
      resume_ready: false,
      updated_at: "2026-12-06T00:00:00Z",
    },
    {
      todo_id: "todo_recent_blocked",
      status: "blocked",
      claimed_by: "agent-a",
      reason: "awaiting external decision",
      updated_at: "2026-12-07T08:00:00Z",
    },
  ];
  const tick1 = triageTodoBacklogHygiene({
    todos,
    options: { observed_at: "2026-12-07T10:00:00Z", agent_id: "agent-a" },
  });
  const tick2 = triageTodoBacklogHygiene({
    todos,
    options: { observed_at: "2026-12-07T14:30:00Z", agent_id: "agent-a" },
  });
  assert.equal(tick1.summary_digest, tick2.summary_digest);
  assert.equal(tick1.counts_by_finding.stale_unsatisfied_done_dependency, 1);
  assert.equal(tick1.counts_by_finding.dangling_dependency_deferred, 0);

  // Crossing stale_blocked_threshold_hours changes severity & finding_code -> new summary_digest.
  const tickAfterStaleThreshold = triageTodoBacklogHygiene({
    todos,
    options: { observed_at: "2026-12-11T10:00:00Z", agent_id: "agent-a" },
  });
  assert.equal(tickAfterStaleThreshold.counts_by_finding.stale_unconditioned_blocked, 1);
  assert.notEqual(tickAfterStaleThreshold.summary_digest, tick1.summary_digest);
});

test("projectTodoBacklogHygieneTriage enforces anti-spin for low/medium and already-triaged high-severity digests", () => {
  const mediumAndLow = projectTodoBacklogHygieneTriage({
    todos: [
      {
        todo_id: "todo_blocked_recent",
        status: "blocked",
        claimed_by: "agent-a",
        reason: "short wait",
        updated_at: "2026-12-07T09:00:00Z",
      },
      {
        todo_id: "todo_dep_on_blocked",
        status: "deferred",
        claimed_by: "agent-a",
        resume_when: "todo_done:todo_blocked_recent",
        resume_ready: false,
      },
    ],
    options: { observed_at: OBSERVED_AT, agent_id: "agent-a" },
  });
  assert.equal(mediumAndLow.totals.actionable_hygiene_count, 2);
  assert.equal(mediumAndLow.totals.high_severity_count, 0);
  assert.equal(mediumAndLow.totals.requires_replan_triage, false);
  assert.equal(mediumAndLow.replan_triage_hint.triage_recommended, false);
  assert.equal(mediumAndLow.replan_triage_hint.suppressed_by_digest, false);
  assert.equal(mediumAndLow.replan_triage_hint.recommended_action, null);

  const highTodos = [
    {
      todo_id: "todo_done_anchor",
      status: "done",
      claimed_by: "agent-a",
    },
    {
      todo_id: "todo_stale_done",
      status: "deferred",
      claimed_by: "agent-a",
      resume_when: "todo_done:todo_done_anchor",
      resume_ready: false,
    },
    {
      todo_id: "todo_missing_dep",
      status: "deferred",
      claimed_by: "agent-a",
      resume_when: "todo_done:todo_missing_999",
      resume_ready: false,
    },
  ];
  const untriaged = projectTodoBacklogHygieneTriage({
    todos: highTodos,
    options: { observed_at: OBSERVED_AT, agent_id: "agent-a" },
  });
  assert.equal(untriaged.counts_by_finding.stale_unsatisfied_done_dependency, 1);
  assert.equal(untriaged.counts_by_finding.dangling_dependency_deferred, 1);
  assert.equal(untriaged.totals.requires_replan_triage, true);
  assert.equal(untriaged.replan_triage_hint.triage_recommended, true);
  assert.equal(untriaged.replan_triage_hint.suppressed_by_digest, false);
  assert.ok(untriaged.replan_triage_hint.recommended_action);

  // Accepted ACK citing backlog-hygiene:<summary_digest> suppresses repeat spin.
  const extracted = extractTriagedBacklogHygieneDigests([
    {
      autonomous_replan_ack: {
        schema_version: "autonomous_replan_ack_v0",
        recorded: true,
        semantic_delta: { schema_version: "replan_semantic_delta_v0", accepted: true },
      },
      agent_vision: {
        path_delta: {
          evidence_refs: [`backlog-hygiene:${untriaged.summary_digest}`],
        },
      },
    },
    {
      // Unaccepted ACK must be ignored.
      autonomous_replan_ack: {
        schema_version: "autonomous_replan_ack_v0",
        recorded: true,
        todo_backlog_hygiene_digest: "a".repeat(64),
        semantic_delta: { schema_version: "replan_semantic_delta_v0", accepted: false },
      },
    },
  ]);
  assert.deepEqual(extracted, [untriaged.summary_digest]);

  const suppressed = projectTodoBacklogHygieneTriage({
    todos: highTodos,
    options: { observed_at: "2026-12-07T15:00:00Z", agent_id: "agent-a" },
    prior_triaged_digests: extracted,
  });
  assert.equal(suppressed.summary_digest, untriaged.summary_digest);
  assert.equal(suppressed.totals.requires_replan_triage, true);
  assert.equal(suppressed.replan_triage_hint.already_triaged, true);
  assert.equal(suppressed.replan_triage_hint.suppressed_by_digest, true);
  assert.equal(suppressed.replan_triage_hint.triage_recommended, false);
});

test("projectTodoQuotaPlanning computes todo_backlog_hygiene in-process over full terminal view with done anchors", () => {
  const source = {
    schema_version: "todo_summary_v0",
    source_section: "Agent Todo",
    total_count: 3,
    open_count: 2,
    done_count: 1,
    items: [
      {
        todo_id: "todo_done_anchor",
        status: "done",
        done: true,
        text: "[P1] Done dependency anchor",
        claimed_by: "agent-a",
      },
      {
        todo_id: "todo_stale_done_dep",
        status: "deferred",
        text: "[P1] Dependent still waiting on completed anchor",
        claimed_by: "agent-a",
        resume_when: "todo_done:todo_done_anchor",
        resume_ready: false,
      },
      {
        todo_id: "todo_genuinely_dangling",
        status: "deferred",
        text: "[P1] Dependent waiting on nonexistent todo",
        claimed_by: "agent-a",
        resume_when: "todo_done:todo_missing_404",
        resume_ready: false,
      },
    ],
    deferred_items: [],
    blocker_items: [],
    monitor_open_items: [],
  };
  const baseRequest = {
    schema_version: "todo_quota_planning_request_v4",
    current_time: "2026-12-07T10:00:00Z",
    summary_request: {
      kind: "user",
      source: { record: source, python_values: [] },
      integer_counts: { source: null, warning: null },
      next_fact: {
        presentation: [1, 1, "", ""],
        claim: null,
        bound: null,
        blocks: null,
        excluded: [],
        global: false,
        gate: false,
        removed: false,
        actionable: false,
        due_at: null,
        expires_at: null,
        watch_only: false,
        task_class: "advancement_task",
        priority: 1,
        index: 1,
        profile_rank: 1,
        required: [],
        targets: [],
        raw_claimed: false,
        payload: { index: 1, text: "" },
      },
      materialize_source: true,
      materialize_resume: true,
      consume_display_views: true,
      consume_backlog_hygiene: true,
    },
    frontier_deadline: null,
    route_items: [],
    handoff_items: [],
    source_contract: { source_completeness: { complete: true }, closure_intent: null },
    resume: null,
    resume_options: { agent_id: "agent-a", item_limit: 8, available_capabilities: null },
    selection: {
      observed_at: 1796637600,
      available: [],
      items: [],
      active_items: [],
      active_executable_items: [],
      agent_id: "agent-a",
      profile: null,
      user_gate_scope: false,
      monitor_supported: true,
      source_open_count: 2,
      source_complete: true,
      frontier_revision_index: null,
      diagnostic_limit: 3,
      backlog_limit: 8,
      visibility_limit: 16,
    },
  };

  const wire = projectTodoQuotaPlanning(baseRequest) as Record<string, any>;
  const hygiene = wire.todo_backlog_hygiene;
  assert.equal(hygiene.schema_version, TODO_BACKLOG_HYGIENE_SCHEMA_VERSION);
  assert.equal(hygiene.counts_by_finding.stale_unsatisfied_done_dependency, 1);
  assert.equal(hygiene.counts_by_finding.dangling_dependency_deferred, 1);
  assert.equal(hygiene.totals.requires_replan_triage, true);
  assert.equal(hygiene.replan_triage_hint.triage_recommended, true);
  assert.equal(hygiene.replan_triage_hint.suppressed_by_digest, false);

  // Re-evaluating with an accepted ACK from the same Agent suppresses spin.
  const wireSuppressed = projectTodoQuotaPlanning({
    ...baseRequest,
    current_time: "2026-12-07T12:00:00Z",
    selection: { ...baseRequest.selection, observed_at: 1796644800 },
    summary_request: {
      ...baseRequest.summary_request,
      backlog_hygiene_ack_sources: [{
        agent_id: "agent-a",
        autonomous_replan_ack: {
          agent_id: "agent-a", recorded: true,
          semantic_delta: {accepted: true, backlog_hygiene_summary_digest: hygiene.summary_digest},
        },
      }],
    },
  }) as Record<string, any>;
  assert.equal(wireSuppressed.todo_backlog_hygiene.summary_digest, hygiene.summary_digest);
  assert.equal(wireSuppressed.todo_backlog_hygiene.replan_triage_hint.suppressed_by_digest, true);
  assert.equal(wireSuppressed.todo_backlog_hygiene.replan_triage_hint.triage_recommended, false);
});

test("summary_digest hashes all high-severity findings beyond the 16-item display window and stays presentation-order invariant", () => {
  const buildSeventeenHighTodos = (item17Target: string) =>
    Array.from({ length: 17 }, (_, idx) => {
      const num = String(idx + 1).padStart(2, "0");
      return {
        todo_id: `todo_high_${num}`,
        status: "deferred",
        claimed_by: "agent-a",
        priority: "P1",
        resume_when: idx === 16 ? `todo_done:${item17Target}` : `todo_done:todo_missing_${num}`,
        resume_ready: false,
        updated_at: "2026-12-06T00:00:00Z",
      };
    });

  const initialTodos = buildSeventeenHighTodos("todo_missing_17_a");
  const first = projectTodoBacklogHygieneTriage({
    todos: initialTodos,
    options: { observed_at: "2026-12-07T10:00:00Z", agent_id: "agent-a", max_findings: 16 },
  });

  // Display window stays bounded to 16 while totals reflect all 17 high-severity items.
  assert.equal(first.totals.high_severity_count, 17);
  assert.equal(first.totals.actionable_hygiene_count, 17);
  assert.equal(first.findings.length, 16);
  assert.equal(first.truncated_finding_count, 1);
  assert.equal(
    first.findings.some((finding) => finding.todo_id === "todo_high_17"),
    false,
  );
  assert.equal(first.replan_triage_hint.triage_recommended, true);
  assert.equal(first.replan_triage_hint.suppressed_by_digest, false);

  // Digest is invariant to display window size (16 vs 17), input order, and wall-clock ticks.
  const widerWindow = projectTodoBacklogHygieneTriage({
    todos: [...initialTodos].reverse(),
    options: { observed_at: "2026-12-07T14:00:00Z", agent_id: "agent-a", max_findings: 17 },
  });
  assert.equal(widerWindow.findings.length, 17);
  assert.equal(widerWindow.truncated_finding_count, 0);
  assert.equal(widerWindow.summary_digest, first.summary_digest);

  // Negative case: unchanged 17-item backlog keeps same digest and old ACK suppresses duplicate triage.
  const unchangedReplay = projectTodoBacklogHygieneTriage({
    todos: initialTodos,
    options: { observed_at: "2026-12-07T15:00:00Z", agent_id: "agent-a", max_findings: 16 },
    prior_triaged_digests: [first.summary_digest],
  });
  assert.equal(unchangedReplay.summary_digest, first.summary_digest);
  assert.equal(unchangedReplay.findings.length, 16);
  assert.equal(unchangedReplay.truncated_finding_count, 1);
  assert.equal(unchangedReplay.replan_triage_hint.already_triaged, true);
  assert.equal(unchangedReplay.replan_triage_hint.suppressed_by_digest, true);
  assert.equal(unchangedReplay.replan_triage_hint.triage_recommended, false);

  // Positive case: changing item #17's dependency target outside the 16-item display window
  // changes summary_digest, invalidates the old ACK, and re-emits triage_recommended=true.
  const mutatedTodos = buildSeventeenHighTodos("todo_missing_17_b");
  const afterItem17Mutation = projectTodoBacklogHygieneTriage({
    todos: mutatedTodos,
    options: { observed_at: "2026-12-07T15:00:00Z", agent_id: "agent-a", max_findings: 16 },
    prior_triaged_digests: [first.summary_digest],
  });
  assert.equal(afterItem17Mutation.findings.length, 16);
  assert.equal(afterItem17Mutation.truncated_finding_count, 1);
  assert.equal(
    afterItem17Mutation.findings.some((finding) => finding.todo_id === "todo_high_17"),
    false,
  );
  assert.notEqual(afterItem17Mutation.summary_digest, first.summary_digest);
  assert.equal(afterItem17Mutation.replan_triage_hint.already_triaged, false);
  assert.equal(afterItem17Mutation.replan_triage_hint.suppressed_by_digest, false);
  assert.equal(afterItem17Mutation.replan_triage_hint.triage_recommended, true);
});

test("triageTodoBacklogHygiene exposes complete untruncated current_agent_overdue_ready_deferred_todo_ids beyond max_findings=512", () => {
  const otherAgentTodos = Array.from({ length: 512 }, (_, idx) => ({
    todo_id: `todo_other_overdue_${String(idx + 1).padStart(3, "0")}`,
    status: "deferred",
    claimed_by: "agent-other",
    priority: "P2",
    resume_when: "resume_at:2019-01-01T00:00:00Z",
    resume_ready: true,
    resume_condition: {
      kind: "resume_at",
      scheduled_for: "2019-01-01T00:00:00Z",
    },
    updated_at: "2019-01-01T00:00:00Z",
  }));
  const currentAgentOverdue = {
    todo_id: "todo_self_overdue_513",
    status: "deferred",
    claimed_by: "agent-self",
    priority: "P2",
    resume_when: "resume_at:2026-12-06T00:00:00Z",
    resume_ready: true,
    resume_condition: {
      kind: "resume_at",
      scheduled_for: "2026-12-06T00:00:00Z",
    },
    updated_at: "2026-12-06T00:00:00Z",
  };

  const report = triageTodoBacklogHygiene({
    todos: [...otherAgentTodos, currentAgentOverdue],
    options: {
      observed_at: OBSERVED_AT,
      agent_id: "agent-self",
      max_findings: 512,
    },
  });

  assert.equal(report.findings.length, 512);
  assert.equal(report.truncated_finding_count, 1);
  assert.equal(
    report.findings.some((finding) => finding.todo_id === "todo_self_overdue_513"),
    false,
  );
  assert.equal(report.counts_by_finding.orphaned_other_agent_ready_deferred, 512);
  assert.equal(report.counts_by_finding.current_agent_overdue_ready_deferred, 1);
  assert.deepEqual(report.current_agent_overdue_ready_deferred_todo_ids, [
    "todo_self_overdue_513",
  ]);
});
