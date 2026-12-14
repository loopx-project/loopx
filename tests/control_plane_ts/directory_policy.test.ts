import test from "node:test";
import assert from "node:assert/strict";

import {
  buildDirectoryRollup,
  buildPeerAgentDirectoryPacket,
  buildWorkBlock,
  evaluateAgentDirectoryPolicy,
  GAP_AUDIENCE_NOT_AUTHORIZED,
  LIMITATION_CALLER_IDENTITY_NOT_SUPPLIED,
  LIMITATION_LEASE_STATE_NOT_PROJECTED,
  LIMITATION_ROUTE_CANDIDATE_WITHHELD,
  LIMITATION_ROWS_TRUNCATED,
  projectedExecutionFacts,
} from "../../loopx/control_plane/agents/directory_policy.ts";

test("projectedExecutionFacts returns null when facts were not collected and extracts rows otherwise", () => {
  assert.equal(projectedExecutionFacts({source_summary: {execution_facts_collected: false}}), null);
  assert.deepEqual(
    projectedExecutionFacts({
      source_summary: {execution_facts_collected: true},
      agents: [
        {agent_id: "agent-a", execution: {lane: "live", lease: {status: "active"}}},
        {agent_id: "agent-b", execution: null},
      ],
    }),
    {"agent-a": {lane: "live", lease: {status: "active"}}},
  );
});

test("buildWorkBlock and buildDirectoryRollup preserve claim age and typed rollup ordering", () => {
  const blocked = buildWorkBlock({
    todo_id: "todo_1",
    normalized_todo_id: "todo_1",
    todo_status: "blocked",
    claimed_by: "agent-a",
    stale_hint_state: "suspected_stale",
    todo_updated_at: "2020-01-01T00:00:00Z",
    title: "Finish directory",
  });
  assert.equal(blocked?.claim_age_state, "suspected_stale");
  assert.equal(blocked?.claimed, true);

  const rollup = buildDirectoryRollup([
    {agent_id: "agent-a", work: blocked},
    {agent_id: "agent-b", work: null},
  ]);
  assert.deepEqual(rollup.needs_decision, ["agent-a"]);
  assert.deepEqual(rollup.stale_claims, ["agent-a"]);
  assert.deepEqual(rollup.without_claim, ["agent-b"]);
  assert.equal(rollup.assigns_work, false);
});

test("buildPeerAgentDirectoryPacket enforces caller authorization, paging, and limitations", () => {
  const unauthorized = buildPeerAgentDirectoryPacket({
    resolved_goal: "g-1",
    caller: "stranger",
    cursor_value: null,
    collected_at: "2026-12-10T00:00:00Z",
    registered_ids: ["agent-a"],
    facts_present: false,
    fact_agent_ids: [],
    sanitized_rows: [{raw_agent_id: "agent-a", agent_id: "agent-a"}],
    source_summary: {},
  });
  assert.equal(unauthorized.row_count, 0);
  const scope = unauthorized.scope as Record<string, unknown>;
  assert.equal(scope.caller_membership, "unregistered_agent");
  const gaps = scope.gaps as Array<Record<string, unknown>>;
  assert.equal(gaps[0]?.kind, GAP_AUDIENCE_NOT_AUTHORIZED);

  const paged = buildPeerAgentDirectoryPacket({
    resolved_goal: "g-1",
    caller: null,
    cursor_value: null,
    collected_at: "2026-12-10T00:00:00Z",
    registered_ids: ["agent-a", "agent-b", "agent-c"],
    facts_present: true,
    fact_agent_ids: ["agent-a"],
    sanitized_rows: [
      {
        raw_agent_id: "agent-a",
        agent_id: "agent-a",
        withheld_route_candidates: 1,
        peer_route: {candidates: []},
      },
      {raw_agent_id: "agent-b", agent_id: "agent-b"},
      {raw_agent_id: "agent-c", agent_id: "agent-c"},
    ],
    source_summary: {selected_agent_count: 3, diagnostic_agent_count: 0},
    max_directory_rows: 2,
  });
  assert.equal(paged.row_count, 2);
  assert.equal(paged.omitted_row_count, 1);
  assert.equal(paged.next_cursor, "agent-b");
  const limitations = paged.limitations as string[];
  assert.ok(limitations.includes(LIMITATION_CALLER_IDENTITY_NOT_SUPPLIED));
  assert.ok(limitations.includes(LIMITATION_LEASE_STATE_NOT_PROJECTED));
  assert.ok(limitations.includes(LIMITATION_ROWS_TRUNCATED));
  assert.ok(limitations.includes(LIMITATION_ROUTE_CANDIDATE_WITHHELD));

  assert.throws(
    () => evaluateAgentDirectoryPolicy({operation: "invalid_op"}),
    /unsupported agent directory operation/,
  );
});
