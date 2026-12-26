import test from "node:test";
import assert from "node:assert/strict";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {materializeQuotaRow, projectTodoQuotaPlanning} from "../../loopx/control_plane/todos/quota_selection.ts";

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

test("routing explains the quota rank without claiming a task or revealing other profile fields", () => {
  const input = {operation: "routing", caller: "a", registered: true, resolved_goal: "demo",
    action_kind: "check_docs", has_peers: true};
  for (const avoid of [false, true]) for (const prefer of [false, true]) for (const byClass of [false, true]) {
    const profile = {agent_id: "a", scope_summary: "private note",
      preferred_action_kinds: prefer ? ["check_*"] : [], avoid_action_kinds: avoid ? ["check_docs"] : [],
      default_task_classes: byClass ? ["advancement_task"] : []};
    const packet = evaluateAgentDirectoryPolicy({...input, profile}).result as JsonObject;
    const ranking = packet.ranking as JsonObject;
    const shown = ranking.advancement_task as JsonObject;
    const expected = avoid ? 2 : prefer || byClass ? 0 : 1;
    assert.equal(shown.rank, expected);
    assert.equal(shown.rank_without_action_preferences, byClass ? 0 : 1);
    assert.equal(shown.matched_field, avoid ? "avoid_action_kinds" : prefer ? "preferred_action_kinds"
      : byClass ? "default_task_classes" : null);
    const item = {task_class: "advancement_task", action_kind: "check_docs"};
    assert.equal(materializeQuotaRow(item, profile).profile_rank, expected);
    assert.equal(projectTodoQuotaPlanning({schema_version: "todo_profile_rank_request_v0",
      facts: {avoid, prefer, default_class: byClass}}).rank, expected);
    assert.deepEqual(packet.authority, {authenticates_caller: false, writes: false, scheduler: false, grants: []});
    assert.doesNotMatch(JSON.stringify(packet), /private note|check_\*|--execute/);
    assert.ok(Buffer.byteLength(JSON.stringify(packet)) <= 2048);
  }
});

test("routing never assumes a recipient or accepts another peer's profile", () => {
  const input = {operation: "routing", caller: "a", registered: true, resolved_goal: "demo",
    action_kind: "build", profile: null};
  const packet = evaluateAgentDirectoryPolicy(input).result as JsonObject;
  assert.match(String((packet.guidance as JsonObject).transfer), /retain the work/i);
  assert.throws(() => evaluateAgentDirectoryPolicy({...input, profile: {agent_id: "b"}}));
  assert.throws(() => evaluateAgentDirectoryPolicy({...input, registered: false}));
  assert.throws(() => evaluateAgentDirectoryPolicy({...input, action_kind: "*"}));
});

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

test("only claimed same-Goal waits expose typed dependencies to registered peers", () => {
  const row = {agent_id: "worker", claimed_by: "worker", todo_goal_id: "demo", todo_status: "deferred",
    normalized_todo_id: "todo_job", todo_id: "todo_job", resume_when: "pr_merged:Demo/Project#42",
    title: "Review demo/other#77", lease_status: "released"};
  function directory(delta: JsonObject = {}, caller: string | null = "reader", registered = ["reader", "worker"]) {
    return buildPeerAgentDirectoryPacket({resolved_goal: "demo", registered_ids: registered,
      caller, sanitized_rows: [{...row, ...delta}]});
  }
  function work(packet: JsonObject) {
    return (packet.rows as JsonObject[])[0]?.work as JsonObject;
  }
  const page = directory();
  assert.deepEqual(work(page).resume_dependency, {kind: "pr_merged", target: "demo/project#42"});
  assert.equal(work(page).lease_scope, "agent");
  assert.match(String((page.collaboration as JsonObject).revision), /published revision/);
  assert.deepEqual(work(directory({resume_when: "todo_done:todo_other"})).resume_dependency,
    {kind: "todo_done", target: "todo_other"});
  for (const delta of [{todo_status: "open"}, {todo_goal_id: "other"}, {claimed_by: "other"},
    {normalized_todo_id: null}, {resume_when: null}, {resume_when: "pr_merged:#42"},
    {resume_when: "pr_merged:../repo#42"}, {resume_when: "pr_merged:demo/project#42 later"}]) {
    const packet = directory(delta);
    assert.equal(work(packet).resume_dependency, undefined);
    assert.equal((packet.collaboration as JsonObject).revision, undefined);
  }
  for (const packet of [directory({}, null), directory({}, "reader", ["reader"]), directory({}, "outsider")]) {
    assert.equal(packet.collaboration, undefined);
    assert.equal(work(packet)?.resume_dependency, undefined);
  }
  assert.equal(directory({}, "worker", ["worker"]).collaboration, undefined);
});
