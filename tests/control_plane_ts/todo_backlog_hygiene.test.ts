import assert from "node:assert/strict";
import test from "node:test";

import {
  TODO_BACKLOG_HYGIENE_SCHEMA_VERSION,
  triageTodoBacklogHygiene,
} from "../../loopx/control_plane/todos/backlog_hygiene.ts";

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
