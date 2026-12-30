import assert from "node:assert/strict";
import test from "node:test";

import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  AGENT_EVIDENCE_HISTORY_POLICY_REQUEST_SCHEMA,
  AGENT_EVIDENCE_HISTORY_POLICY_RESULT_SCHEMA,
  buildAgentScopedEvidenceLog,
  evaluateAgentEvidenceHistoryPolicy,
  projectEvidenceLogReadReceipt,
  projectEvidenceLogReadReceipts,
  READ_RECEIPT_SCHEMA_VERSION,
  AGENT_EVIDENCE_LOG_SCHEMA_VERSION,
} from "../../loopx/control_plane/runtime/agent_evidence_history_policy.ts";

const handlers = createEffectRuntimeHandlers({
  fingerprint: "test-fingerprint",
  requestShutdown: () => undefined,
});

test("evidence read receipts normalize offsets, handle Python datetime overflow, and enforce required fields", () => {
  const receipts = projectEvidenceLogReadReceipts([
    {
      event_kind: "evidence_log_read",
      status: "completed",
      goal_id: "public-goal",
      agent_id: "codex-agent",
      event_id: "read-early",
      recorded_at: "2026-08-18T10:00:00+08:00",
      details: { command: "loopx evidence-log", mode: "thin", limit: 24 },
    },
    {
      event_kind: "evidence_log_read",
      status: "completed",
      goal_id: "public-goal",
      agent_id: "codex-agent",
      event_id: "read-late",
      recorded_at: "2026-08-18T03:00:00Z",
      details: { command: "loopx evidence-log", event_kinds: "validation,replan" },
    },
    {
      event_kind: "evidence_log_read",
      status: "failed",
      goal_id: "public-goal",
      agent_id: "codex-agent",
      event_id: "read-overflow",
      recorded_at: "9999-12-31T23:59:59-23:59",
      details: { command: "loopx evidence-log", error: "timeout" },
    },
    {
      event_kind: "validation",
      status: "completed",
      goal_id: "public-goal",
      agent_id: "codex-agent",
      event_id: "ignored",
      recorded_at: "2026-08-18T04:00:00Z",
      details: { command: "loopx evidence-log" },
    },
  ]);

  assert.deepEqual(
    receipts.map((row) => row.event_id),
    ["read-late", "read-early", "read-overflow"],
  );
  assert.equal(receipts[0].schema_version, READ_RECEIPT_SCHEMA_VERSION);
  assert.deepEqual(
    (receipts[0].read_window as Record<string, unknown>).event_kinds,
    ["validation", "replan"],
  );
  assert.equal(receipts[2].error, "timeout");
  assert.equal(
    projectEvidenceLogReadReceipt({ event_kind: "evidence_log_read", status: "pending" }),
    null,
  );
});

test("agent scoped evidence log filters todo mentions without prefix collisions and ranks other_agent_frontier", () => {
  const log = buildAgentScopedEvidenceLog({
    goal_id: "public-goal",
    agent_id: "codex-agent",
    todo_id: "todo_abc",
    since: "2026-08-18T00:30:00Z",
    event_kinds: [],
    limit: 10,
    rollout_events: [
      {
        raw_agent_id: "codex-agent",
        agent_id: "codex-agent",
        raw_todo_id: "todo_abc",
        todo_id: "todo_abc",
        event_kind: "evidence_log_read",
        recorded_at: "2026-08-18T05:00:00Z",
      },
      {
        raw_agent_id: "codex-agent",
        agent_id: "codex-agent",
        raw_todo_id: "todo_abc",
        todo_id: "todo_abc",
        event_kind: "validation",
        recorded_at: "2026-08-18T02:30:00Z",
        summary: "Validation passed",
      },
    ],
    history_runs: [
      {
        raw_goal_id: "public-goal",
        goal_id: "public-goal",
        raw_agent_id: "codex-agent",
        agent_id: "codex-agent",
        raw_todo_id: "todo_abcd",
        generated_at: "2026-08-18T01:00:00Z",
        classification: "todo_abc follow-up after todo_abcd",
      },
      {
        raw_goal_id: "public-goal",
        goal_id: "public-goal",
        raw_agent_id: "codex-agent",
        agent_id: "codex-agent",
        raw_todo_id: "",
        generated_at: "2026-08-18T01:30:00Z",
        classification: "todo_abc completed",
      },
      {
        raw_goal_id: "public-goal",
        goal_id: "public-goal",
        raw_agent_id: "other-agent",
        agent_id: "other-agent",
        other_agent_id: "other-agent",
        generated_at: "2026-08-18T10:00:00+08:00",
        classification: "other-early",
      },
      {
        raw_goal_id: "public-goal",
        goal_id: "public-goal",
        raw_agent_id: "other-agent",
        agent_id: "other-agent",
        other_agent_id: "other-agent",
        generated_at: "2026-08-18T03:00:00Z",
        classification: "other-late",
      },
    ],
  });

  assert.equal(log.schema_version, AGENT_EVIDENCE_LOG_SCHEMA_VERSION);
  assert.equal(log.rollout_event_count, 1);
  assert.equal(log.run_history_ref_count, 1);
  assert.deepEqual(
    (log.ledger as Array<Record<string, unknown>>).map((row) => row.source),
    ["rollout_event_log", "run_history"],
  );
  const frontier = log.other_agent_frontier as Record<string, unknown>;
  assert.equal(frontier.item_count, 1);
  assert.equal(
    (frontier.items as Array<Record<string, unknown>>)[0].classification,
    "other-late",
  );
});

test("runtime.agent_evidence_history.project handler dispatches and fails closed", async () => {
  const response = (await dispatchEffectRuntimeMethod(
    handlers,
    "runtime.agent_evidence_history.project",
    {
      schema_version: AGENT_EVIDENCE_HISTORY_POLICY_REQUEST_SCHEMA,
      operation: "project_read_receipts",
      limit: 5,
      events: [],
    },
  )) as Record<string, unknown>;
  assert.equal(
    response.schema_version,
    AGENT_EVIDENCE_HISTORY_POLICY_RESULT_SCHEMA,
  );
  assert.deepEqual(response.receipts, []);

  const batchResponse = (await dispatchEffectRuntimeMethod(
    handlers,
    "runtime.agent_evidence_history.project",
    {
      schema_version: AGENT_EVIDENCE_HISTORY_POLICY_REQUEST_SCHEMA,
      operation: "build_evidence_logs_batch",
      goal_id: "goal-batch",
      agent_ids: ["agent-1", "agent-2"],
      todo_id: "todo_abc",
      limit: 6,
      rollout_events: [],
      history_runs: [
        {
          goal_id: "goal-batch",
          agent_id: "agent-1",
          generated_at: "2026-08-18T02:00:00Z",
          classification: "TODO_ABC",
        },
        {
          goal_id: "goal-batch",
          agent_id: "agent-1",
          generated_at: "2026-08-18T03:00:00Z",
          classification: "todo_abcd",
        },
        {
          goal_id: "goal-batch",
          agent_id: "agent-2",
          generated_at: "2026-08-18T04:00:00Z",
          classification: "todo_abc",
        },
      ],
    },
  )) as Record<string, unknown>;
  const logsByAgent = batchResponse.logs_by_agent as Record<string, Record<string, unknown>>;
  assert.equal(logsByAgent["agent-1"].run_history_ref_count, 1);
  assert.equal(logsByAgent["agent-2"].run_history_ref_count, 1);

  assert.throws(
    () =>
      evaluateAgentEvidenceHistoryPolicy({
        schema_version: "wrong_v0",
        operation: "read_receipt",
        event: {},
      }),
    /schema mismatch/,
  );
  assert.throws(
    () =>
      evaluateAgentEvidenceHistoryPolicy({
        schema_version: AGENT_EVIDENCE_HISTORY_POLICY_REQUEST_SCHEMA,
        operation: "project_read_receipts",
        events: "not-array",
        limit: 5,
      }),
    /events must be an array/,
  );
});

test("uppercase Todo IDs in list fields match while structured todo_id takes precedence, and receipt status uses Python strip", async () => {
  const batchResp = (await dispatchEffectRuntimeMethod(
    handlers,
    "runtime.agent_evidence_history.project",
    {
      schema_version: AGENT_EVIDENCE_HISTORY_POLICY_REQUEST_SCHEMA,
      operation: "build_evidence_logs_batch",
      goal_id: "goal-list",
      agent_ids: ["agent-1"],
      todo_id: "todo_abcdef123456",
      limit: 6,
      rollout_events: [],
      history_runs: [
        {
          goal_id: "goal-list",
          agent_id: "agent-1",
          generated_at: "2026-08-18T02:00:00Z",
          recommended_action: ["TODO_ABCDEF123456"],
        },
        {
          goal_id: "goal-list",
          agent_id: "agent-1",
          todo_id: "todo_other9999999",
          generated_at: "2026-08-18T03:00:00Z",
          recommended_action: ["TODO_ABCDEF123456"],
        },
      ],
    },
  )) as Record<string, unknown>;
  const logsByAgent = batchResp.logs_by_agent as Record<string, Record<string, unknown>>;
  assert.equal(logsByAgent["agent-1"].run_history_ref_count, 1);

  const bomReceipt = (await dispatchEffectRuntimeMethod(
    handlers,
    "runtime.agent_evidence_history.project",
    {
      schema_version: AGENT_EVIDENCE_HISTORY_POLICY_REQUEST_SCHEMA,
      operation: "read_receipt",
      event: {
        event_kind: "evidence_log_read",
        status: "\ufeffcompleted",
        goal_id: "goal-list",
        agent_id: "agent-1",
        event_id: "ev-bom",
        recorded_at: "2026-08-18T02:00:00Z",
        details: { command: "loopx evidence-log" },
      },
    },
  )) as Record<string, unknown>;
  assert.equal(bomReceipt.receipt, null);

  const nelReceipt = (await dispatchEffectRuntimeMethod(
    handlers,
    "runtime.agent_evidence_history.project",
    {
      schema_version: AGENT_EVIDENCE_HISTORY_POLICY_REQUEST_SCHEMA,
      operation: "read_receipt",
      event: {
        event_kind: "evidence_log_read",
        status: "\u0085completed",
        goal_id: "goal-list",
        agent_id: "agent-1",
        event_id: "ev-nel",
        recorded_at: "2026-08-18T02:00:00Z",
        details: { command: "loopx evidence-log" },
      },
    },
  )) as Record<string, unknown>;
  assert.equal((nelReceipt.receipt as Record<string, unknown>).status, "completed");
});

test("build_evidence_logs_batch shares frontier aggregation and matches per-agent output byte-for-byte with timestamp ties", () => {
  const agents = Array.from({ length: 50 }, (_, idx) => `agent-${String(idx).padStart(2, "0")}`);
  const rolloutEvents = Array.from({ length: 400 }, (_, idx) => ({
    recorded_at: `2026-12-20T00:${String(Math.floor(idx / 60)).padStart(2, "0")}:${String(idx % 60).padStart(2, "0")}Z`,
    event_id: `ev-${idx}`,
    event_kind: "turn_completed",
    agent_id: agents[idx % 50],
    summary: `Step ${idx}`,
  }));
  // Include identical timestamps across different agents to verify stable tie order.
  const historyRuns = Array.from({ length: 80 }, (_, idx) => ({
    goal_id: "goal-50",
    agent_id: agents[idx % 50],
    generated_at: `2026-12-20T01:${String(Math.floor(Math.floor(idx / 3) / 60)).padStart(2, "0")}:${String(Math.floor(idx / 3) % 60).padStart(2, "0")}Z`,
    classification: `progress-${idx}`,
  }));

  for (const runs of [historyRuns, []]) {
    const batch = evaluateAgentEvidenceHistoryPolicy({
      schema_version: AGENT_EVIDENCE_HISTORY_POLICY_REQUEST_SCHEMA,
      operation: "build_evidence_logs_batch",
      goal_id: "goal-50",
      agent_ids: agents,
      limit: 6,
      rollout_events: rolloutEvents,
      history_runs: runs,
    }).logs_by_agent as Record<string, unknown>;

    for (const agentId of agents) {
      const single = evaluateAgentEvidenceHistoryPolicy({
        schema_version: AGENT_EVIDENCE_HISTORY_POLICY_REQUEST_SCHEMA,
        operation: "build_evidence_log",
        goal_id: "goal-50",
        agent_id: agentId,
        limit: 6,
        rollout_events: rolloutEvents,
        history_runs: runs,
      }).log;
      assert.deepEqual(batch[agentId], single);
    }
  }
});
