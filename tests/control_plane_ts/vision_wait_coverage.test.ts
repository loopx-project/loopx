import assert from "node:assert/strict";
import test from "node:test";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import { projectVisionWaitCoverage, projectGoalVisionWaitState } from "../../loopx/control_plane/goals/vision_wait_coverage.ts";
import {evaluateTodoResumeConditions} from "../../loopx/control_plane/todos/resume_condition.ts";
import {projectBlockedSuccessorWaitObservation} from "../../loopx/control_plane/work_items/interaction_contract.ts";

const facts = (extra: Record<string, unknown> = {}) => ({
  causal_todo_ids: ["todo_a", "todo_b"], waiting_todo_ids: ["todo_a"],
  blocker_todo_ids: [], edges: [], ...extra,
});

test("one waiting path cannot cover another acceptance obligation", () => {
  assert.deepEqual(projectVisionWaitCoverage(facts()).uncovered_todo_ids, ["todo_b"]);
  assert.equal(projectVisionWaitCoverage(facts({ waiting_todo_ids: ["todo_a", "todo_b"] })).covered, true);
});

test("shared prerequisites do not turn sibling paths into substitutes", () => {
  assert.equal(projectVisionWaitCoverage(facts({
    causal_todo_ids: ["todo_b"], edges: [["todo_recovery", "todo_a"], ["todo_recovery", "todo_b"]],
  })).covered, false);
  assert.equal(projectVisionWaitCoverage(facts({
    causal_todo_ids: ["todo_recovery"], edges: [["todo_recovery", "todo_a"]],
  })).covered, true);
});

test("explicit successors carry lineage through replaced or completed predecessors", () => {
  assert.equal(projectVisionWaitCoverage(facts({
    causal_todo_ids: ["todo_old"], edges: [["todo_old", "todo_next"], ["todo_next", "todo_a"]],
  })).covered, true);
  assert.equal(projectVisionWaitCoverage(facts({ causal_todo_ids: ["todo_done"] })).covered, false);
});

test("every root needs coverage even when one has a concrete blocker", () => {
  assert.equal(projectVisionWaitCoverage(facts({ waiting_todo_ids: [], blocker_todo_ids: ["todo_a"] })).covered, false);
  assert.equal(projectVisionWaitCoverage(facts({ waiting_todo_ids: ["todo_b"], blocker_todo_ids: ["todo_a"] })).covered, true);
});

test("cycles terminate and unrelated edges and input order do not change coverage", () => {
  const edges = [["todo_a", "todo_b"], ["todo_b", "todo_a"], ["todo_other", "todo_remote"]];
  const a = projectVisionWaitCoverage(facts({ edges }));
  const b = projectVisionWaitCoverage(facts({ edges: [...edges].reverse(), causal_todo_ids: ["todo_b", "todo_a"] }));
  assert.deepEqual(a, b);
  assert.equal(projectVisionWaitCoverage(facts({ edges, waiting_todo_ids: [] })).covered, false);
});

test("unbound acceptance and malformed facts cannot prove a wait", () => {
  assert.equal(projectVisionWaitCoverage(facts({ causal_todo_ids: [] })).covered, false);
  for (const patch of [{ edges: [["todo_a"]] }, { edges: null }, { waiting_todo_ids: [null] }]) {
    assert.throws(() => projectVisionWaitCoverage(facts(patch)));
  }
});

function scheduledFrontier(resumeOverrides: Record<number, string> = {}, status = "deferred"): JsonObject {
  const todos = Array.from({length: 7}, (_, index) => ({todo_id: `todo_scheduled_${index}`,
    text: "Deliver scheduled public work.", role: "agent", status,
    task_class: "advancement_task", claimed_by: "agent-a",
    resume_when: resumeOverrides[index] ?? `resume_at:2099-01-0${7 - index}T00:00:00Z`}));
  const conditions = evaluateTodoResumeConditions({schema_version: "todo_resume_evaluation_request_v0",
    items: todos, source_items: [], available_capabilities: [], evaluated_at: "2026-01-01T00:00:00Z"}).conditions as JsonObject[];
  const records = todos.map((todo, index) => ({payload: {...todo, resume_ready: false,
    resume_condition: conditions[index].condition}, id: todo.todo_id, status: todo.status,
    claim: todo.claimed_by, excluded: [], done: false, resume: todo.resume_when,
    ready: false, ready_truthy: false, priority: 1, index, target_id: null,
    target_status: null, target_class: todo.task_class}));
  const refs = records.map((_, index) => index);
  return {agent_id: "agent-a", selectable_advancement_count: 0, agent_todo_summary: {},
    acceptance_gaps: [{kind: "vision_acceptance_gap", vision_todo_ids: todos.map(todo => todo.todo_id)}],
    lineage_source_items: todos, resume_planning_request: {
      schema_version: "todo_resume_planning_request_v1", agent_id: "agent-a", item_limit: 2,
      has_deferred_count: false, has_visible_deferred_count: false, deferred_count: null,
      available_capabilities: null, records, sources: {items: refs, deferred_items: status === "deferred" ? refs : [],
        backlog_items: [], first_open_items: [], deferred_resume_candidates: [], resume_blocked_items: status === "blocked" ? refs : [],
        monitor_open_items: [], current_agent_claimed_monitor_items: [], claimed_monitor_open_items: []}}};
}

test("all canonical waits qualify before display limits and the earliest clock drives rechecks", () => {
  const input = scheduledFrontier(), before = structuredClone(input);
  const wait = projectGoalVisionWaitState(input)!;
  assert.equal(wait.waiting_todo_count, 7);
  assert.equal((wait.waiting_todo_ids as string[]).length, 5);
  assert.equal(wait.pending_resume_count, 7);
  assert.equal(wait.selected_todo_id, "todo_scheduled_6");
  assert.equal(wait.resume_when, "resume_at:2099-01-01T00:00:00Z");
  const request = {effective_action: "agent_scope_wait", agent_id: "agent-a", vision_wait_state: wait};
  assert.deepEqual(projectBlockedSuccessorWaitObservation(request), {required: false});
  assert.deepEqual(input, before);
  for (const patch of [
    {heartbeat_receipt: {status: "committed", settlement_identity: {todo_id: "todo_scheduled_0"}}},
    {heartbeat_receipt: {status: "replayed", pending_action_selection: {}}},
    {agent_id: "agent-b"},
    ...[undefined, 0, 6, "7", 7.5].map(pending_resume_count => ({vision_wait_state: {...wait, pending_resume_count}})),
  ]) assert.deepEqual(projectBlockedSuccessorWaitObservation({...request, ...patch}), {required: true});
});

test("unsupported or missing sources cannot relax automatic-wait supervision", () => {
  for (const resume of ["capacity_available:compiler", "todo_done:todo_missing_source"]) {
    const wait = projectGoalVisionWaitState(scheduledFrontier({6: resume}))!;
    assert.equal(wait.waiting_todo_count, 7);
    assert.equal(wait.pending_resume_count, 6);
    assert.deepEqual(projectBlockedSuccessorWaitObservation({effective_action: "agent_scope_wait",
      agent_id: "agent-a", vision_wait_state: wait}), {required: true});
  }
  assert.equal(projectGoalVisionWaitState({...scheduledFrontier(), selectable_advancement_count: 1}), null);
});

test("automatic proof takes precedence when timed successors are also generic blockers", () => {
  const wait = projectGoalVisionWaitState(scheduledFrontier({}, "blocked"))!;
  assert.equal(wait.reason_code, "exact_blocked_successor");
  assert.equal(wait.automatic_resume, true);
  assert.equal(wait.pending_resume_count, 7);
  assert.equal(wait.selected_todo_id, "todo_scheduled_6");
  assert.equal(wait.resume_when, "resume_at:2099-01-01T00:00:00Z");
  assert.deepEqual(projectBlockedSuccessorWaitObservation({effective_action: "agent_scope_wait",
    agent_id: "agent-a", vision_wait_state: wait}), {required: false});
});

test("a scheduled path cannot make an independent manual blocker automatic", () => {
  const request = scheduledFrontier({}, "blocked");
  (request.acceptance_gaps as JsonObject[])[0].advancement_policy = "as_needed";
  const planning = request.resume_planning_request as JsonObject;
  const records = planning.records as JsonObject[];
  const manual = records[0];
  manual.resume = null;
  (manual.payload as JsonObject).resume_when = null;
  (manual.payload as JsonObject).resume_condition = null;
  const wait = projectGoalVisionWaitState(request)!;
  assert.equal(wait.reason_code, "current_agent_blocker");
  assert.equal(wait.automatic_resume, false);
});

test("an open-ended vision can reconsider a blocked task without a resume condition", () => {
  const request = scheduledFrontier({}, "blocked");
  const [gap] = request.acceptance_gaps as JsonObject[];
  const planning = request.resume_planning_request as JsonObject;
  const [manual] = planning.records as JsonObject[];
  manual.resume = null;
  (manual.payload as JsonObject).resume_when = null;
  (manual.payload as JsonObject).resume_condition = null;

  gap.advancement_policy = "as_needed";
  const earlierWait = projectGoalVisionWaitState(request)!;
  assert.equal(earlierWait.reason_code, "current_agent_blocker");

  request.agent_todo_summary = {vision_wait_states: [earlierWait]};
  delete gap.advancement_policy;
  assert.equal(projectGoalVisionWaitState(request), null);

  gap.advancement_policy = "repeat_until_closed";
  assert.equal(projectGoalVisionWaitState(request), null);
});

test("pr_merged deferred items and self-owned blocked prerequisites do not park open vision gaps", () => {
  for (const policy of [undefined, "repeat_until_closed", "as_needed"]) {
    const prRequest = scheduledFrontier({0: "pr_merged:loopx-project/loopx#9549"});
    if (policy) (prRequest.acceptance_gaps as JsonObject[])[0].advancement_policy = policy;
    assert.equal(projectGoalVisionWaitState(prRequest), null);
  }
  const blockedPrereq = {todo_id: "todo_blocked_prereq", text: "Blocked prerequisite",
    role: "agent", status: "blocked", task_class: "advancement_task", claimed_by: "agent-a"};
  const downstream = {todo_id: "todo_downstream", text: "Deliver after prerequisite",
    role: "agent", status: "open", task_class: "advancement_task", claimed_by: "agent-a",
    resume_when: "todo_done:todo_blocked_prereq"};
  const [condRow] = evaluateTodoResumeConditions({
    schema_version: "todo_resume_evaluation_request_v0",
    items: [downstream], source_items: [blockedPrereq, downstream],
  }).conditions as JsonObject[];
  const records = [
    {payload: blockedPrereq, id: blockedPrereq.todo_id, status: "blocked", claim: "agent-a",
      excluded: [], done: false, resume: null, ready: null, ready_truthy: false,
      priority: 1, index: 0, target_id: null, target_status: null, target_class: "advancement_task"},
    {payload: {...downstream, resume_ready: false, resume_condition: condRow.condition},
      id: downstream.todo_id, status: "open", claim: "agent-a", excluded: [], done: false,
      resume: downstream.resume_when, ready: false, ready_truthy: false, priority: 1, index: 1,
      target_id: blockedPrereq.todo_id, target_status: "blocked", target_class: "advancement_task"},
  ];
  assert.equal(projectGoalVisionWaitState({
    agent_id: "agent-a", selectable_advancement_count: 0, agent_todo_summary: {},
    acceptance_gaps: [{kind: "vision_acceptance_gap", vision_todo_ids: ["todo_downstream"]}],
    lineage_source_items: [blockedPrereq, downstream],
    resume_planning_request: {
      schema_version: "todo_resume_planning_request_v1", agent_id: "agent-a", item_limit: 5,
      has_deferred_count: false, has_visible_deferred_count: false, deferred_count: null,
      available_capabilities: null, records,
      sources: {items: [0, 1], resume_blocked_items: [1], deferred_items: [], backlog_items: [],
        first_open_items: [], deferred_resume_candidates: [], monitor_open_items: [],
        current_agent_claimed_monitor_items: [], claimed_monitor_open_items: []},
    },
  }), null);
});

test("canonical goal_acceptance_contract gaps coexist with causal vision waits while strict gaps reject", () => {
  const base = scheduledFrontier();
  const [visionGap] = base.acceptance_gaps as JsonObject[];
  for (const kind of ["goal_outcome_uncovered", "goal_acceptance_stale", "goal_acceptance_unbound"]) {
    const contractGap: JsonObject = {
      kind, source: "goal_acceptance_contract", agent_id: "agent-a",
      frontier_revision: "a".repeat(64), vision_todo_ids: [],
    };
    for (const orderedGaps of [[visionGap, contractGap], [contractGap, visionGap]]) {
      const wait = projectGoalVisionWaitState({...base, acceptance_gaps: orderedGaps})!;
      assert.equal(wait.state, "waiting");
      assert.equal(wait.deferred_acceptance_gap_count, 1);
      assert.deepEqual(wait.deferred_acceptance_gap_kinds, ["vision_acceptance_gap"]);
      assert.equal(wait.selected_todo_id, "todo_scheduled_6");
    }
    assert.equal(projectGoalVisionWaitState({...base, acceptance_gaps: [contractGap]}), null);
    for (const badSource of [undefined, "unconfirmed_display", "latest_agent_vision"]) {
      const mutated = badSource === undefined
        ? (({source: _omit, ...rest}) => rest)(contractGap)
        : {...contractGap, source: badSource};
      assert.equal(projectGoalVisionWaitState({...base, acceptance_gaps: [visionGap, mutated]}), null);
    }
  }
  for (const strictKind of [
    "vision_checkpoint_missing", "vision_outcome_checkpoint_required",
    "vision_successor_required", "required_agent_vision_missing", "unlinked_incoming_delegation",
  ]) {
    assert.equal(projectGoalVisionWaitState({
      ...base,
      acceptance_gaps: [visionGap, {kind: strictKind, source: "goal_acceptance_contract", vision_todo_ids: ["todo_scheduled_0"]}],
    }), null);
  }
});

test("fresh and cached wait witnesses cannot park another Agent's Vision", () => {
  const request = scheduledFrontier();
  const gap = {...(request.acceptance_gaps as JsonObject[])[0], source: "latest_agent_vision", agent_id: "agent-a"};
  const wait = projectGoalVisionWaitState({...request, acceptance_gaps: [gap]});
  assert.ok(wait);
  for (const agent_todo_summary of [{}, {vision_wait_states: [wait]}]) {
    const input = {...request, agent_todo_summary};
    assert.deepEqual(projectGoalVisionWaitState({...input, acceptance_gaps: [gap]}), wait);
    const peer = {...gap, agent_id: "agent-b"};
    for (const acceptance_gaps of [[peer], [gap, peer]]) {
      assert.equal(projectGoalVisionWaitState({...input, acceptance_gaps}), null);
    }
  }
});

test("current-agent blocker matching folds Python whitespace identically to Todo claim and rejects BOM", () => {
  const blockerCase = (claimedBy: unknown, excluded: unknown[] = []) => {
    const blocker = {
      todo_id: "todo_blocked_1",
      text: "Blocked work",
      role: "agent",
      status: "blocked",
      task_class: "blocker",
      claimed_by: claimedBy,
      excluded_agents: excluded,
      resume_ready: false,
    };
    return projectGoalVisionWaitState({
      agent_id: "agent-a",
      selectable_advancement_count: 0,
      agent_todo_summary: {current_agent_blocker_items: [blocker]},
      acceptance_gaps: [{kind: "vision_acceptance_gap", vision_todo_ids: ["todo_blocked_1"]}],
      lineage_source_items: [blocker],
      wait_basis: {
        resume_planning: {
          blocked_wait_items: [blocker],
          blocked_successor_items: [],
        },
      },
    });
  };
  for (const spelling of ["Agent  A", "Agent\tA", "Agent\u0085A", "Agent\u001cA", "\u0085 Agent \t A \u001c "]) {
    const wait = blockerCase(spelling);
    assert.ok(wait, `expected Python-whitespace claimed_by ${JSON.stringify(spelling)} to match agent-a`);
    assert.equal(wait.reason_code, "current_agent_blocker");
    assert.equal(blockerCase(null, [spelling]), null, `expected excluded_agents ${JSON.stringify(spelling)} to exclude agent-a`);
  }
  assert.equal(blockerCase("\ufeffAgent A"), null, "BOM must not match canonical agent-a");
  assert.equal(
    projectGoalVisionWaitState({
      agent_id: "\ufeffagent-a",
      selectable_advancement_count: 0,
      agent_todo_summary: {},
      acceptance_gaps: [{kind: "vision_acceptance_gap", vision_todo_ids: ["todo_blocked_1"]}],
      lineage_source_items: [],
      wait_basis: {
        resume_planning: {
          blocked_wait_items: [{
            todo_id: "todo_blocked_1",
            text: "Blocked work",
            role: "agent",
            status: "blocked",
            task_class: "blocker",
            claimed_by: "agent-a",
            excluded_agents: [],
            resume_ready: false,
          }],
          blocked_successor_items: [],
        },
      },
    }),
    null,
    "BOM on request.agent_id must not be silently stripped to match agent-a",
  );
});
