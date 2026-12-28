import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";
import {planStewardReport} from "../../loopx/control_plane/collaboration/steward_reports.ts";
import {admitStewardManagedTurn, bindStewardManagedActor} from "../../loopx/control_plane/collaboration/steward_managed_mode.ts";
import {admitManagedSessionIdentity, admitManagedSessionTurn, observeManagedWork} from "../../loopx/control_plane/collaboration/managed_session_admission.ts";
import {resolveConversationScope} from "../../loopx/control_plane/collaboration/conversation_scope.ts";

test("an executor handoff keeps the same registered conversation and requires the receiving access", () => {
  const goal = {goal_id: "project", goal_instance_id: "original", registered_agents: ["writer", "peer"], workspace_path: "/workspace"};
  const input = {goal, goal_active: true, workspace_path: goal.workspace_path, managed_agent_id: "writer"};
  const identity = admitManagedSessionIdentity(input);
  const endpoints = ["codex", "agy-cli", "pi", "opencode"];
  for (const from of endpoints) for (const to of endpoints) {
    const session = {...identity, goal_id: goal.goal_id, session_id: "a".repeat(32), session_mode: "managed_runtime",
      agent_id: from, executor_endpoint_id: from, adapter_kind: from === "codex" ? "codex_app_server" : "oar_runtime",
      managed_workspace_path: goal.workspace_path, managed_worktree: "/worktrees/project",
      managed_worktree_registration: "b".repeat(64), status: "ready", updated_at: "revision",
      upstream_mode: from === "codex" ? "chat" : "default"};
    const handoff = {managed_agent_id: "writer", goal_id: goal.goal_id, goal_instance_id: goal.goal_instance_id,
      session_id: session.session_id, from_executor: from, executor: to, confirm_unrestricted: to !== "codex",
      if_permission_mode: to === "codex" ? "workspace_write" : "unrestricted_explicit",
      if_session_updated_at: session.updated_at};
    const request = {...input, session, handoff};
    assert.deepEqual(admitManagedSessionIdentity(request), {...identity, executor: to});
    // An idle receiver needs a registered directory, even before the first delivery.
    const {managed_worktree, managed_worktree_registration, ...idle} = session;
    assert.deepEqual(admitManagedSessionIdentity({...request, session: idle}), {...identity, executor: to});
    for (const partial of [{managed_worktree}, {managed_worktree_registration}, {managed_worktree_source: "a".repeat(64)}]) {
      assert.throws(() => admitManagedSessionIdentity({...request, session: {...idle, ...partial}}));
    }
    assert.deepEqual(
      admitManagedSessionIdentity({...request, session: {...session, status: "resume_failed"}}),
      {...identity, executor: to},
    );
    if (from === "codex" && to === "codex") {
      assert.throws(() => admitManagedSessionIdentity({
        ...request,
        session: {...session, status: "resume_failed"},
        handoff: {...handoff, permission_only: true},
      }));
    }
    if (to === "codex") {
      assert.deepEqual(
        admitManagedSessionIdentity({...request, handoff: {...handoff, if_permission_mode: "read_only", confirm_unrestricted: false}}),
        {...identity, executor: "codex"},
      );
      assert.deepEqual(
        admitManagedSessionIdentity({...request, handoff: {...handoff, if_permission_mode: "unrestricted_explicit", confirm_unrestricted: true}}),
        {...identity, executor: "codex"},
      );
    }
    const wrongFrom = from === "codex" ? "pi" : "codex";
    for (const change of [{goal_instance_id: "later"}, {if_session_updated_at: "old"}, {from_executor: wrongFrom},
      {session_id: "d".repeat(32)}, {managed_agent_id: "peer"}, {executor: "custom"},
      {if_permission_mode: "unknown"}, {if_permission_mode: undefined},
      ...(to === "codex"
        ? [{if_permission_mode: "read_only", confirm_unrestricted: true}, {if_permission_mode: "unrestricted_explicit", confirm_unrestricted: false}]
        : [{if_permission_mode: "read_only"}, {if_permission_mode: "workspace_write"}]),
      {confirm_unrestricted: !handoff.confirm_unrestricted}, ...(to === "codex" ? [] : [{subscription_slot: "a"}])]) {
      assert.throws(() => admitManagedSessionIdentity({...request, handoff: {...handoff, ...change}}));
    }
    for (const change of [{status: "busy"}, {active_turn_id: "busy"}, {session_mode: "attached_host"},
      {managed_worktree_registration: undefined}, {executor_endpoint_id: "other"}, {parked_native_working: {}},
      {managed_workspace_path: "/other"}, {upstream_mode: "goal"}, {channel_id: "agent.peer"}]) {
      assert.throws(() => admitManagedSessionIdentity({...request, session: {...session, ...change}}));
    }
    assert.throws(() => admitManagedSessionIdentity({...request, goal_active: false}));
  }
});

test("a managed work identity is registration-bound and never chosen from the executor or legacy history", () => {
  const goal = {goal_id: "project", goal_instance_id: "original", registered_agents: ["writer", "reviewer"], workspace_path: "/workspace"};
  const input = {goal, goal_active: true, workspace_path: "/workspace", managed_agent_id: "writer"};
  const identity = admitManagedSessionIdentity(input);
  assert.deepEqual(identity, {managed_agent_id: "writer", channel_id: "agent.writer", goal_instance_id: "original"});
  assert.notDeepEqual(admitManagedSessionIdentity({...input, managed_agent_id: "reviewer"}), identity);
  for (const changed of [{managed_agent_id: "codex"}, {managed_agent_id: ["writer"]}, {goal_active: false},
    {workspace_path: "/other"}, {goal: {...goal, goal_instance_id: {unverified: true}}}]) {
    assert.throws(() => admitManagedSessionIdentity({...input, ...changed}));
  }
  const session = {...identity, goal_id: goal.goal_id, session_id: "a".repeat(32), session_mode: "managed_runtime",
    agent_id: "codex", executor_endpoint_id: "codex", adapter_kind: "codex_app_server", managed_workspace_path: "/workspace"};
  assert.equal(resolveConversationScope(session).kind, "owner_goal");
  assert.equal(resolveConversationScope({...session, channel_id: "goal.project"}).kind, "unavailable");
  assert.equal(resolveConversationScope({...session, origin: "lark"}).kind, "unavailable");
  const request = {operation: "native_turn", host: "codex-app-server", work_kind: "native_turn",
    turn_instance_id: "one-operation", todo_id: null, validation_command: null,
    actor: {schema_version: "loopx_managed_session_actor_v0", goal_id: goal.goal_id, goal_instance_id: "original",
      agent_id: "writer", session_id: session.session_id, workspace_path: "/workspace"}};
  const params = {goal, goal_active: true, session, request, queued_turn_count: 0};
  assert.deepEqual(admitManagedSessionTurn(params).actor, request.actor);
  // The registered Goal never moves. Only an observed checkout of that
  // repository can host delivery for this exact managed Session.
  const path = "/worktrees/one/project";
  const scoped = {...params, session: {...session, managed_worktree: path},
    observed_worktree: path, request: {...request, actor: {...request.actor, workspace_path: path}}};
  const linked = admitManagedSessionTurn(scoped);
  assert.equal(linked.workspace_path, path);
  assert.equal(linked.goal_workspace_path, goal.workspace_path);
  assert.throws(() => admitManagedSessionTurn({...scoped, request: {...scoped.request, goal_workspace_path: path}}));
  const inspection = {...scoped.request, todo_id: "todo_review"};
  const workspaceProof = {todo_id: inspection.todo_id, requirement: "not_required"};
  const answering = {...scoped.session, managed_worktree_registration: "3".repeat(64),
    continue_goal: true, active_turn_id: "current"};
  const live = {turn_id: "current", session_id: session.session_id, status: "running",
    origin: "native_loopx", loopx_execution: true, loopx_request: inspection};
  const returned = {...params, request: inspection, session: answering, turn: live, absent_checkout: path,
    workspace_contract: workspaceProof, returned_workspace_contract: workspaceProof};
  // The receipt check grants neither a working directory nor a fresh launch.
  assert.deepEqual(admitManagedSessionTurn(returned), {result_only: true});
  for (const mismatch of [{turn: null}, {turn: {...live, status: "starting"}},
    {turn: {...live, turn_id: "other"}}, {turn: {...live, loopx_request: request}},
    {session: {...answering, continue_goal: false}}, {goal_active: false},
    {goal: {...goal, goal_instance_id: "later"}}, {observed_worktree: path},
    {workspace_contract: {...workspaceProof, requirement: "required"}},
    {returned_workspace_contract: {...workspaceProof, requirement: "unknown"}},
    {returned_workspace_contract: {...workspaceProof, todo_id: "todo_other"}},
    {returned_workspace_contract: undefined}]) {
    assert.throws(() => admitManagedSessionTurn({...returned, ...mismatch}));
  }
  const repair = {...params, registered_repository: "git:example.test/org/project",
    workspace_repair: {should_run: true, effective_action: "agent_workspace_repair", workspace_repair_allowed: true,
      workspace_guard: {agent_id: request.actor.agent_id, action: "move_to_independent_worktree",
        current_workspace: "canonical_checkout", required_workspace: "independent_git_worktree",
        blocks_delivery: true, repository_source: "selected_todo.task_repository",
        task_repository: "git:example.test/org/project"}}};
  assert.equal(admitManagedSessionTurn(repair).prepare_worktree, true);
  for (const changed of [{registered_repository: "other"}, {queued_turn_count: 1}, {goal_active: false},
    {workspace_repair: {...repair.workspace_repair, workspace_repair_allowed: false}},
    {workspace_repair: {...repair.workspace_repair, should_run: false}}]) {
    assert.throws(() => admitManagedSessionTurn({...repair, ...changed}));
  }
  const opening = {executor: "agy-cli", session_id: session.session_id, goal_instance_id: "original",
    registered_repository: repair.registered_repository, workspace_repair: repair.workspace_repair};
  const first = {...input, opening_worktree: opening};
  assert.deepEqual(admitManagedSessionIdentity(first), {...identity, prepare_worktree: true});
  for (const changed of [{session}, {request}, {turn: {}}, {managed_agent_id: "reviewer"}, {goal_active: false},
    {goal: {...goal, registered_agents: ["writer"]}}]) {
    assert.throws(() => admitManagedSessionIdentity({...first, ...changed}));
  }
  for (const changed of [{session_id: "../other"}, {executor: "codex"}, {goal_instance_id: "later"},
    {registered_repository: "other"}, {workspace_repair: undefined},
    {workspace_repair: {...opening.workspace_repair, workspace_repair_allowed: false}},
    {workspace_repair: {...opening.workspace_repair, should_run: false}}]) {
    assert.throws(() => admitManagedSessionIdentity({...input, opening_worktree: {...opening, ...changed}}));
  }
  for (const mismatch of [{session}, {request}, {observed_worktree: undefined}, {observed_worktree: "/elsewhere"},
    {session: {...scoped.session, managed_workspace_path: path}}]) {
    assert.throws(() => admitManagedSessionTurn({...scoped, ...mismatch}));
  }
  const revisions = {todo_b: "advancement." + "b".repeat(40), todo_a: "advancement." + "a".repeat(40)};
  const digest = createHash("sha256").update(revisions.todo_a + "|" + revisions.todo_b).digest("hex").slice(0, 40);
  const selection = {...request, advancement_choices: revisions, turn_instance_id: "managed-session.advancement.choice." + digest};
  const automatic = {...params, session: {...session, continue_goal: true}, request: selection};
  assert.deepEqual(admitManagedSessionTurn(automatic).actor, request.actor);
  assert.throws(() => admitManagedSessionTurn({...automatic, session}));
  const page = {...request, material_review_page_ref: "sha256:" + "b".repeat(64)};
  for (const agent of ["codex", "pi", "agy-cli", "opencode"]) {
    const bound = agent === "codex" ? automatic.session : {...automatic.session, agent_id: agent,
      executor_endpoint_id: agent, adapter_kind: "oar_runtime"};
    const inbox = {...page, host: agent === "codex" ? request.host : "oar"};
    assert.deepEqual(admitManagedSessionTurn({...params, session: bound, request: inbox}).actor, request.actor);
  }
  assert.throws(() => admitManagedSessionTurn({...params, request: page}));
  const active = {...automatic, request: page, session: {...automatic.session, active_turn_id: "original"},
    turn: {session_id: session.session_id, turn_id: "original", status: "running", origin: "native_loopx",
      loopx_execution: true, loopx_request: page, _automatic_continuation: true}};
  assert.deepEqual(admitManagedSessionTurn(active).actor, request.actor);
  assert.equal(admitManagedSessionTurn(active).defer_manager_status, true);
  assert.throws(() => admitManagedSessionTurn({...active, turn: {...active.turn, _automatic_continuation: false}}));
  assert.throws(() => admitManagedSessionTurn({...active, request: {...page, material_review_page_ref: "sha256:" + "e".repeat(64)}}));
  for (const change of [{todo_id: "todo_a"}, {advancement_choices: revisions}, {idle_delegation: {}},
    {material_review_page_ref: null}, {material_review_page_ref: [page.material_review_page_ref]},
    {material_review_page_ref: "bad"}]) {
    assert.throws(() => admitManagedSessionTurn({...automatic, request: {...page, ...change}}));
  }
  const proof = {frontier_revision: "1".repeat(64) + ":3", held_advancement_digest: "a".repeat(64)};
  const review = {...request, idle_delegation: proof, turn_instance_id: "managed-session.replan." + digest};
  assert.deepEqual(admitManagedSessionTurn({...automatic, request: review}).actor, request.actor);
  assert.throws(() => admitManagedSessionTurn({...params, request: review}));
  for (const change of [{todo_id: "todo_a"}, {idle_delegation: {...proof, frontier_revision: "1".repeat(64) + ":0"}},
    {idle_delegation: {...proof, held_advancement_digest: null}},
    {idle_delegation: "invalid"}, {turn_instance_id: selection.turn_instance_id}, {creation_request: {}}]) {
    assert.throws(() => admitManagedSessionTurn({...automatic, request: {...review, ...change}}));
  }
  for (const change of [{turn_instance_id: "different"}, {todo_id: "todo_a"}, {advancement_choices: {}},
      {advancement_choices: {...revisions, todo_a: null}}, {advancement_choices: {todo_a: revisions.todo_a}}]) {
    assert.throws(() => admitManagedSessionTurn({...automatic, request: {...selection, ...change}}));
  }
  for (const changed of [{managed_agent_id: "reviewer"}, {managed_agent_id: undefined, channel_id: "goal.project"},
    {goal_instance_id: "replaced"}, {managed_workspace_path: "/other"}, {executor_endpoint_id: "other"}]) {
    assert.throws(() => admitManagedSessionTurn({...params, session: {...session, ...changed}}));
  }
  const watch = {todo_id: "todo_watch", target_key: `managed-session-watch.${session.session_id}`,
    task_class: "continuous_monitor", action_kind: "local_runtime_observe", claimed_by: "writer",
    watch_only: true, status: "open", next_due_at: "2030-01-01T00:00:00Z"};
  const watched = {...params, request: {...request, work_kind: "monitor", todo_id: watch.todo_id,
    monitor_deadline: watch.next_due_at, monitor_lease_version: 0}, monitor_todo: watch};
  assert.equal(admitManagedSessionTurn(watched).observation_only, true);
  assert.equal(admitManagedSessionTurn(watched).defer_manager_status, false);
  for (const changed of [{target_key: "steward-portfolio-watch"}, {claimed_by: "reviewer"},
    {target_key: "managed-session-watch.other-session"}, {watch_only: false}, {status: "blocked"},
    {action_kind: "business_work"}, {next_due_at: "2030-01-02T00:00:00Z"}]) {
    assert.throws(() => admitManagedSessionTurn({...watched, monitor_todo: {...watch, ...changed}}));
  }
  assert.throws(() => admitManagedSessionTurn({...params, request: {...request, monitor_deadline: watch.next_due_at}}));
});

test("managed OAR agy-cli sessions admit oar host and reject unsupported runtimes or host mismatch", () => {
  const goal = {goal_id: "project", goal_instance_id: "original", registered_agents: ["writer"], workspace_path: "/workspace"};
  const identity = admitManagedSessionIdentity({goal, goal_active: true, workspace_path: "/workspace", managed_agent_id: "writer"});
  const oarSession = {
    ...identity,
    goal_id: goal.goal_id,
    session_id: "c".repeat(32),
    session_mode: "managed_runtime",
    agent_id: "agy-cli",
    executor_endpoint_id: "agy-cli",
    adapter_kind: "oar_runtime",
    managed_workspace_path: "/workspace",
  };
  assert.deepEqual(
    admitManagedSessionIdentity({goal, goal_active: true, workspace_path: "/workspace", managed_agent_id: "writer", session: oarSession}),
    identity,
  );
  for (const invalidSession of [
    {...oarSession, agent_id: "kimi", executor_endpoint_id: "kimi"},
    {...oarSession, agent_id: "grok", executor_endpoint_id: "grok"},
    {...oarSession, executor_endpoint_id: "codex"},
    {...oarSession, adapter_kind: "codex_app_server"},
    {...oarSession, agent_id: "codex", executor_endpoint_id: "codex", adapter_kind: "oar_runtime"},
  ]) {
    assert.throws(() => admitManagedSessionIdentity({
      goal, goal_active: true, workspace_path: "/workspace", managed_agent_id: "writer", session: invalidSession,
    }));
  }
  const actor = {
    schema_version: "loopx_managed_session_actor_v0",
    goal_id: goal.goal_id,
    goal_instance_id: "original",
    agent_id: "writer",
    session_id: oarSession.session_id,
    workspace_path: "/workspace",
  };
  const oarRequest = {
    operation: "native_turn",
    host: "oar",
    work_kind: "native_turn",
    turn_instance_id: "managed-session.oar-1",
    todo_id: null,
    validation_command: null,
    actor,
  };
  const admitted = admitManagedSessionTurn({goal, goal_active: true, session: oarSession, request: oarRequest, queued_turn_count: 0});
  assert.equal(admitted.host, "oar");
  assert.deepEqual(admitted.actor, actor);
  assert.equal(admitted.observation_only, false);
  // Pi and OpenCode managed OAR sessions share the exact same fail-closed oar host admission.
  for (const endpoint of ["pi", "opencode"]) {
    const endpointSession = {...oarSession, agent_id: endpoint, executor_endpoint_id: endpoint};
    assert.deepEqual(
      admitManagedSessionIdentity({goal, goal_active: true, workspace_path: "/workspace", managed_agent_id: "writer", session: endpointSession}),
      identity,
    );
    const endpointAdmitted = admitManagedSessionTurn({
      goal, goal_active: true, session: endpointSession, request: oarRequest, queued_turn_count: 0,
    });
    assert.equal(endpointAdmitted.host, "oar");
    assert.equal(endpointAdmitted.observation_only, false);
  }
  // Fail-closed: OAR session rejects codex-app-server host and Codex session rejects oar host.
  assert.throws(() => admitManagedSessionTurn({
    goal, goal_active: true, session: oarSession, request: {...oarRequest, host: "codex-app-server"}, queued_turn_count: 0,
  }));
  const codexSession = {...oarSession, agent_id: "codex", executor_endpoint_id: "codex", adapter_kind: "codex_app_server"};
  assert.throws(() => admitManagedSessionTurn({
    goal, goal_active: true, session: codexSession, request: oarRequest, queued_turn_count: 0,
  }));
});

test("local native work observation excludes watch bookkeeping and retains real work changes", () => {
  const goal = {goal_id: "project", goal_instance_id: "original"};
  const task = {todo_id: "todo_work", task_class: "advancement_task", status: "open", title: "Useful work"};
  const watch = {todo_id: "todo_watch", task_class: "continuous_monitor", next_due_at: "2030-01-01"};
  const source = {goal, actor: {goal_id: goal.goal_id, goal_instance_id: goal.goal_instance_id}, todos: [task, watch]};
  const first = observeManagedWork(source);
  const unchanged = observeManagedWork({...source, previous_hash: first.result_hash,
    todos: [{...watch, next_due_at: "2031-01-01", result_hash: "changed", material_change_generation: 99}, task]});
  assert.equal(unchanged.result_hash, first.result_hash);
  assert.equal(unchanged.material_change, false);
  assert.equal(first.observed_task_count, 1);
  assert.equal(observeManagedWork({...source, previous_hash: first.result_hash, todos: [{...task, status: "done"}]}).material_change, true);
  assert.throws(() => observeManagedWork({...source, goal: {...goal, goal_instance_id: "replacement"}}));
  assert.throws(() => observeManagedWork({...source, todos: undefined}));
});

test("a local calendar report retains its exact original Session, subscription, window and native Task", () => {
  const goal = {goal_id: "project", goal_instance_id: "original", registered_agents: ["writer", "peer"], workspace_path: "/workspace"};
  const session = {goal_id: goal.goal_id, goal_instance_id: goal.goal_instance_id, session_id: "a".repeat(32),
    channel_id: "agent.writer", session_mode: "managed_runtime", managed_agent_id: "writer", agent_id: "codex",
    executor_endpoint_id: "codex", adapter_kind: "codex_app_server", managed_workspace_path: goal.workspace_path};
  const actor = {schema_version: "loopx_managed_session_actor_v0", goal_id: goal.goal_id, goal_instance_id: goal.goal_instance_id,
    session_id: session.session_id, agent_id: "writer", workspace_path: goal.workspace_path};
  const request = {operation: "native_turn", host: "codex-app-server", work_kind: "report", actor,
    turn_instance_id: "managed-session.report.original", todo_id: "todo_report", validation_command: null,
    report_window_id: "original-window", report_subscription_revision: "original-subscription"};
  const subscription = {enabled: true, profile_preset: "weekly-progress", route_ref: `managed-session:${session.session_id}`,
    effective_revision: request.report_subscription_revision};
  const window = {goal_id: goal.goal_id, agent_id: "writer", window_id: request.report_window_id,
    subscription_revision: request.report_subscription_revision};
  const todo = {todo_id: request.todo_id, target_key: window.window_id, action_kind: "generate_periodic_report", claimed_by: "writer", status: "open"};
  const input = {session, goal, request, goal_active: true, queued_turn_count: 0,
    report_window: window, report_subscription: subscription, report_todo: todo};
  assert.equal(admitManagedSessionTurn(input).observation_only, false);
  assert.equal(admitManagedSessionTurn(input).defer_manager_status, false);
  for (const changed of [
    {...input, goal_active: false}, {...input, queued_turn_count: 1},
    {...input, session: {...session, managed_agent_id: "peer"}},
    {...input, session: {...session, session_mode: "attached_host"}},
    {...input, session: {...session, goal_instance_id: "replacement"}},
    {...input, report_window: {...window, goal_id: "another"}},
    {...input, report_window: {...window, agent_id: "peer"}},
    {...input, report_window: {...window, window_id: "next-window"}},
    {...input, report_subscription: {...subscription, enabled: false}},
    {...input, report_subscription: {...subscription, effective_revision: "changed"}},
    {...input, report_subscription: {...subscription, profile_preset: "portfolio-progress"}},
    {...input, report_subscription: {...subscription, route_ref: "managed-session:" + "b".repeat(32)}},
    {...input, report_todo: {...todo, target_key: "another-window"}},
    {...input, report_todo: {...todo, claimed_by: "peer"}},
    {...input, report_todo: {...todo, status: "done"}},
    {...input, request: {...request, validation_command: ["a-caller-command"]}},
    {...input, request: {...request, profile: "another-runtime"}},
    {...input, request: {...request, work_kind: "native_turn"}},
  ]) assert.throws(() => admitManagedSessionTurn(changed));
  const inspection = {schema_version: "loopx_turn_journal_inspection_v1", ok: true,
    goal_matches: true, owner_matches: true, turn_key_matches: true, journal_consistent: true,
    journal_status: "failed", completed_phases: ["host_execute", "typed_result"],
    recovery_decision: {action: "continue", resume_from: "validation", reinvoke_host: false}};
  assert.equal(admitManagedSessionTurn({...input, report_settlement_recovery: inspection}).observation_only, false);
  for (const changed of [{owner_matches: false}, {journal_consistent: false}, {completed_phases: ["host_execute"]},
    {recovery_decision: {...inspection.recovery_decision, reinvoke_host: true}},
    {recovery_decision: {...inspection.recovery_decision, resume_from: "host_execute"}}]) {
    assert.throws(() => admitManagedSessionTurn({...input, report_settlement_recovery: {...inspection, ...changed}}));
  }
  const frozenInspection = {schema_version: "loopx_turn_journal_inspection_v1", ok: true,
    goal_matches: true, owner_matches: true, turn_key_matches: true, journal_consistent: true,
    journal_status: "failed", completed_phases: ["host_execute", "typed_result"],
    recorded_effects: {host_invoked: true, state_written: false, quota_spent: false, scheduler_acknowledged: false},
    recovery_decision: {action: "continue", resume_from: "host_execute", reinvoke_host: true}};
  const frozenProof = {turn_key: "sha256:" + "d".repeat(64), result_kind: "validation_failed",
    validation_stage: "host_result_contract", host_attempt_count: 1,
    generation_verified: true, saved_candidate_verified: true};
  assert.equal(admitManagedSessionTurn({
    ...input, report_settlement_recovery: frozenInspection, report_frozen_contract_recovery: frozenProof,
  }).observation_only, false);
  const stoppedInspection = {schema_version: "loopx_turn_journal_inspection_v1", ok: true,
    goal_matches: true, owner_matches: true, turn_key_matches: true, journal_consistent: true,
    journal_status: "stopped", completed_phases: ["host_execute", "typed_result", "validation"],
    recorded_effects: {host_invoked: true, state_written: false, quota_spent: false, scheduler_acknowledged: false},
    recovery_decision: {action: "return_existing", resume_from: null, reinvoke_host: false}};
  const stoppedProof = {turn_key: "sha256:" + "d".repeat(64), result_kind: "wait",
    classification: "no_typed_host_result", host_attempt_count: 1,
    generation_verified: true, saved_candidate_verified: true};
  assert.equal(admitManagedSessionTurn({
    ...input, report_settlement_recovery: stoppedInspection, report_frozen_contract_recovery: stoppedProof,
  }).observation_only, false);
  assert.equal(admitManagedSessionTurn({
    ...input, report_todo: {...todo, status: "done", completion_turn_key: request.turn_instance_id + ".saved-candidate"},
    report_settlement_recovery: {schema_version: "loopx_turn_journal_inspection_v1", ok: true,
      goal_matches: true, owner_matches: true, turn_key_matches: true, journal_consistent: true,
      journal_status: "failed", recovery_decision: {action: "continue", reinvoke_host: false, resume_from: "quota_spend"}},
  }).observation_only, false);
  for (const invalid of [
    {...input, report_frozen_contract_recovery: frozenProof},
    {...input, report_settlement_recovery: frozenInspection, report_frozen_contract_recovery: {...frozenProof, saved_candidate_verified: false}},
    {...input, report_settlement_recovery: frozenInspection, report_frozen_contract_recovery: {...frozenProof, validation_stage: "task_postcondition"}},
    {...input, report_settlement_recovery: frozenInspection, report_frozen_contract_recovery: {...frozenProof, host_attempt_count: 2}},
    {...input, report_settlement_recovery: {...frozenInspection, recorded_effects: {...frozenInspection.recorded_effects, state_written: true}}, report_frozen_contract_recovery: frozenProof},
    {...input, report_todo: {...todo, status: "done"}, report_settlement_recovery: frozenInspection, report_frozen_contract_recovery: frozenProof},
    {...input, report_settlement_recovery: stoppedInspection, report_frozen_contract_recovery: {...stoppedProof, classification: "other"}},
    {...input, report_settlement_recovery: stoppedInspection, report_frozen_contract_recovery: {...stoppedProof, host_attempt_count: 2}},
    {...input, report_settlement_recovery: {...stoppedInspection, recorded_effects: {...stoppedInspection.recorded_effects, state_written: true}}, report_frozen_contract_recovery: stoppedProof},
    {...input, report_todo: {...todo, status: "done"}, report_settlement_recovery: stoppedInspection, report_frozen_contract_recovery: stoppedProof},
    {...input, preparing_model_context: true, report_settlement_recovery: stoppedInspection, report_frozen_contract_recovery: stoppedProof},
  ]) {
    assert.throws(() => admitManagedSessionTurn(invalid));
  }
});

function original() {
  const binding = {binding_id: "b".repeat(24), transport_ref: "private-steward", provider_ref: "c".repeat(24),
    operator_ref: "d".repeat(24), project_ref: "a".repeat(24), context_kind: "steward",
    grant: "portfolio_read", enabled: true, executor_endpoint_id: "codex", audience: "owner"};
  const source = "e".repeat(24);
  const session = {session_id: "f".repeat(32), agent_id: "codex", goal_id: "loopx-manager", status: "ready",
    channel_id: `manager.external.native.${binding.binding_id}.${source}`,
    steward_context: {...binding, source_ref: source}};
  const workspace = "/runtime/chat/manager-workspaces/original";
  const goal = {goal_id: `steward-agent-${binding.binding_id}`, goal_instance_id: null,
    creation_operation_id: `steward-managed:${binding.binding_id}:${source}`,
    workspace_path: workspace, registered_agents: ["steward"]};
  const params = {binding, session, goal, workspace_path: workspace, queued_turn_count: 0,
    observation: {verified: true, transport_ref: binding.transport_ref, provider_ref: binding.provider_ref,
      operator_ref: binding.operator_ref}};
  const actor = bindStewardManagedActor(params);
  return {...params, binding: {...binding, managed_actor: actor}, actor, goal_active: true, source};
}

function allocatedFallback() {
  const p = original();
  const binding = {...p.binding, executor_endpoint_id: "antigravity"};
  const session = {...p.session, executor_endpoint_id: "codex",
    steward_context: {...p.session.steward_context, executor_endpoint_id: "antigravity"},
    manager_executor_allocation: {schema_version: "manager_executor_allocation_v0", selection_policy: "flexible",
      configured_endpoint: "antigravity", executor_endpoint: "codex", configuration_revision: "original-profile",
      allocation_reason: "flexible_availability_fallback", eligible_endpoints: ["antigravity", "codex"]},
    upstream_context_history: [{agent_id: "antigravity", thread_id: "original-native-thread",
      manager_context_version: null, agent_model_id: "gemini-4-argon-high"}]};
  return {...p, binding, session};
}

test("a Core-qualified Codex fallback retains report consent and native report identity", () => {
  const p = allocatedFallback();
  const route = {binding_id: p.binding.binding_id, source_ref: p.source, session_id: p.session.session_id,
    provider_ref: p.binding.provider_ref, operator_ref: p.binding.operator_ref};
  const proposed = {enabled: true, profile_preset: "portfolio-progress",
    route_ref: `steward-private:${p.binding.binding_id}:${p.source}`};
  const input = {...p, configuration: null, proposed, route, operation: "enable"};
  const before = structuredClone(input);
  assert.deepEqual(planStewardReport(input).actor, p.actor);
  assert.deepEqual(input, before);
  const window = {window_id: "cadence_original", subscription_revision: "sha256:original",
    goal_id: p.actor.goal_id, agent_id: p.actor.agent_id};
  const request = {operation: "native_turn", host: "codex-app-server", actor: p.actor,
    turn_instance_id: `report.${window.window_id}`, todo_id: "todo_report", validation_command: ["validate"],
    work_kind: "report", report_window_id: window.window_id, report_subscription_revision: window.subscription_revision};
  const params = {...p, request, report_window: window,
    report_subscription: {...proposed, effective_revision: window.subscription_revision},
    report_todo: {todo_id: request.todo_id, target_key: window.window_id, action_kind: "generate_periodic_report",
      claimed_by: "steward", status: "open"}};
  assert.deepEqual(admitStewardManagedTurn(params).actor, p.actor);
  for (const changed of [{binding: {...p.binding, enabled: false}}, {binding: {...p.binding, audience: "group"}},
    {session: {...p.session, status: "closed"}}, {queued_turn_count: 1}, {goal_active: false},
    {report_subscription: {...params.report_subscription, enabled: false}},
    {report_window: {...window, window_id: "another-window"}},
    {observation: {...p.observation, operator_ref: "0".repeat(24)}}]) {
    assert.throws(() => admitStewardManagedTurn({...params, ...changed}));
  }
});

test("a configured preference alone cannot qualify a different native report executor", () => {
  const p = allocatedFallback();
  const proposed = {enabled: true, profile_preset: "portfolio-progress",
    route_ref: `steward-private:${p.binding.binding_id}:${p.source}`};
  const route = {binding_id: p.binding.binding_id, source_ref: p.source, session_id: p.session.session_id,
    provider_ref: p.binding.provider_ref, operator_ref: p.binding.operator_ref};
  const input = {...p, configuration: null, proposed, route, operation: "enable"};
  const allocation = p.session.manager_executor_allocation;
  for (const changed of [{selection_policy: "pinned"}, {configured_endpoint: "codex"},
    {executor_endpoint: "antigravity"}, {allocation_reason: "configured_preference"},
    {configuration_revision: ""}, {eligible_endpoints: ["codex"]},
    {eligible_endpoints: ["codex", "antigravity", "other"]}]) {
    assert.throws(() => planStewardReport({...input,
      session: {...p.session, manager_executor_allocation: {...allocation, ...changed}}}));
  }
  for (const changed of [{upstream_context_history: []}, {executor_endpoint_id: "antigravity"},
    {agent_id: "antigravity"}, {session_mode: "attached_host"}]) {
    assert.throws(() => planStewardReport({...input, session: {...p.session, ...changed}}));
  }
});

test("report consent fixes the original actor, source and private audience without starting work", () => {
  const p = original();
  const proposed = {enabled: true, profile_preset: "portfolio-progress",
    route_ref: `steward-private:${p.binding.binding_id}:${p.source}`};
  const route = {binding_id: p.binding.binding_id, source_ref: p.source, session_id: p.session.session_id,
    provider_ref: p.binding.provider_ref, operator_ref: p.binding.operator_ref};
  const input = {...p, configuration: null, proposed, route, operation: "enable"};
  const before = structuredClone(input);
  const first = planStewardReport(input);
  assert.deepEqual(input, before);
  assert.deepEqual(first.actor, p.actor);
  assert.equal(first.model_invoked, false);
  const retained = {...input, proposed_subscription_revision: "new", pending_report:
    {prepared: true, subscription_revision: "original", verified_publication: false}};
  assert.equal(planStewardReport(retained).gate, "report_window_pending");
  assert.equal(planStewardReport({...retained, proposed_subscription_revision: "original"}).gate, null);
  assert.equal(planStewardReport({...retained, pending_report: {...retained.pending_report,
    verified_publication: true}}).gate, null);
  assert.equal(planStewardReport({...retained, pending_report: {...retained.pending_report,
    retired: true}}).gate, null);
  const cancel = {...retained, operation: "cancel", proposed: {...proposed, enabled: false}};
  assert.equal(planStewardReport(cancel).retires_failed_window, false);
  assert.equal(planStewardReport({...cancel, pending_report: {...retained.pending_report,
    failure_ref: "known-terminal-failure"}}).retires_failed_window, true);
  assert.equal(planStewardReport({...cancel, pending_report: {...retained.pending_report,
    failure_ref: "known-terminal-failure", retired: true}}).retires_failed_window, false);
  assert.notEqual(first.plan_id, planStewardReport({...input, proposed: {...proposed, timezone: "UTC"}}).plan_id);
  for (const invalid of [
    {...input, binding: {...p.binding, audience: "group"}},
    {...input, route: {...route, session_id: "0".repeat(32)}},
    {...input, route: {...route, operator_ref: "0".repeat(24)}},
    {...input, configuration: {...proposed, route_ref: "another-channel"}},
    {...input, proposed: {...proposed, route_ref: "another-channel"}},
    {...input, goal_active: false},
  ]) assert.throws(() => planStewardReport(invalid));
});

test("a model report requires the exact live calendar window and original task, never a watch", () => {
  const p = original();
  const request = {operation: "native_turn", host: "codex-app-server", actor: p.actor,
    turn_instance_id: "report.cadence_original", todo_id: "todo_report", validation_command: ["python", "-c", "validate_generation()"],
    work_kind: "report", report_window_id: "cadence_original", report_subscription_revision: "sha256:original"};
  const window = {window_id: request.report_window_id, subscription_revision: request.report_subscription_revision,
    goal_id: p.actor.goal_id, agent_id: p.actor.agent_id};
  const subscription = {enabled: true, profile_preset: "portfolio-progress",
    route_ref: `steward-private:${p.binding.binding_id}:${p.source}`, effective_revision: window.subscription_revision};
  const todo = {todo_id: request.todo_id, target_key: window.window_id,
    action_kind: "generate_periodic_report", claimed_by: "steward", status: "open"};
  const input = {...p, request, report_window: window, report_subscription: subscription, report_todo: todo};
  assert.equal(admitStewardManagedTurn(input).observation_only, false);
  const recovery = {...input, report_todo: {...todo, status: "done", completion_turn_key: request.turn_instance_id},
    report_settlement_recovery: {schema_version: "loopx_turn_journal_inspection_v1", ok: true,
      goal_matches: true, owner_matches: true, turn_key_matches: true,
      journal_consistent: true, journal_status: "failed", recovery_decision:
      {action: "continue", reinvoke_host: false, resume_from: "quota_spend"}}};
  assert.equal(admitStewardManagedTurn(recovery).observation_only, false);
  const validation = {...input, report_settlement_recovery: {...recovery.report_settlement_recovery,
    completed_phases: ["host_execute", "typed_result"], recovery_decision:
    {action: "continue", reinvoke_host: false, resume_from: "validation"}}};
  assert.equal(admitStewardManagedTurn(validation).observation_only, false);
  for (const invalid of [
    {...validation, preparing_model_context: true},
    {...validation, report_todo: {...todo, todo_id: "another-task"}},
    {...validation, report_subscription: {...subscription, enabled: false}},
    {...validation, report_settlement_recovery: {...validation.report_settlement_recovery, journal_status: "in_progress"}},
    ...[[], ["host_execute"], ["typed_result", "host_execute"]].map(completed_phases =>
      ({...validation, report_settlement_recovery: {...validation.report_settlement_recovery, completed_phases}})),
    {...validation, report_settlement_recovery: {...validation.report_settlement_recovery, recovery_decision:
      {action: "continue", reinvoke_host: true, resume_from: "validation"}}},
  ]) assert.throws(() => admitStewardManagedTurn(invalid));
  for (const invalid of [
    {...recovery, report_settlement_recovery: {...recovery.report_settlement_recovery, journal_consistent: false}},
    {...recovery, report_todo: {...recovery.report_todo, completion_turn_key: "another-original-turn"}},
    {...recovery, report_todo: {...todo, status: "open"}},
    {...recovery, preparing_model_context: true},
    ...["host_execute", "typed_result", "validation"].map(resume_from => ({...recovery,
      report_settlement_recovery: {...recovery.report_settlement_recovery, recovery_decision:
        {action: "continue", reinvoke_host: false, resume_from}}})),
    {...recovery, report_settlement_recovery: {...recovery.report_settlement_recovery, recovery_decision:
      {action: "continue", reinvoke_host: true, resume_from: "quota_spend"}}},
  ]) assert.throws(() => admitStewardManagedTurn(invalid));
  const frozenInspection = {schema_version: "loopx_turn_journal_inspection_v1", ok: true,
    goal_matches: true, owner_matches: true, turn_key_matches: true,
    journal_consistent: true, journal_status: "failed", completed_phases: ["host_execute", "typed_result"],
    recorded_effects: {host_invoked: true, state_written: false, quota_spent: false, scheduler_acknowledged: false},
    recovery_decision: {action: "continue", reinvoke_host: true, resume_from: "host_execute"}};
  const frozenProof = {turn_key: "sha256:" + "e".repeat(64), result_kind: "validation_failed",
    validation_stage: "host_result_contract", host_attempt_count: 1,
    generation_verified: true, saved_candidate_verified: true};
  assert.equal(admitStewardManagedTurn({
    ...input, report_settlement_recovery: frozenInspection, report_frozen_contract_recovery: frozenProof,
  }).observation_only, false);
  const stoppedInspection = {schema_version: "loopx_turn_journal_inspection_v1", ok: true,
    goal_matches: true, owner_matches: true, turn_key_matches: true,
    journal_consistent: true, journal_status: "stopped", completed_phases: ["host_execute", "typed_result", "validation"],
    recorded_effects: {host_invoked: true, state_written: false, quota_spent: false, scheduler_acknowledged: false},
    recovery_decision: {action: "return_existing", reinvoke_host: false, resume_from: null}};
  const stoppedProof = {turn_key: "sha256:" + "e".repeat(64), result_kind: "wait",
    classification: "no_typed_host_result", host_attempt_count: 1,
    generation_verified: true, saved_candidate_verified: true};
  assert.equal(admitStewardManagedTurn({
    ...input, report_settlement_recovery: stoppedInspection, report_frozen_contract_recovery: stoppedProof,
  }).observation_only, false);
  assert.equal(admitStewardManagedTurn({
    ...input, report_todo: {...todo, status: "done", completion_turn_key: request.turn_instance_id + ".saved-candidate"},
    report_settlement_recovery: recovery.report_settlement_recovery,
  }).observation_only, false);
  for (const invalid of [
    {...input, report_frozen_contract_recovery: frozenProof},
    {...input, report_settlement_recovery: frozenInspection, report_frozen_contract_recovery: {...frozenProof, saved_candidate_verified: false}},
    {...input, report_settlement_recovery: frozenInspection, report_frozen_contract_recovery: {...frozenProof, validation_stage: "task_postcondition"}},
    {...input, report_settlement_recovery: frozenInspection, report_frozen_contract_recovery: {...frozenProof, host_attempt_count: 2}},
    {...input, report_settlement_recovery: {...frozenInspection, recorded_effects: {...frozenInspection.recorded_effects, state_written: true}}, report_frozen_contract_recovery: frozenProof},
    {...input, report_todo: {...todo, status: "done"}, report_settlement_recovery: frozenInspection, report_frozen_contract_recovery: frozenProof},
    {...input, report_settlement_recovery: stoppedInspection, report_frozen_contract_recovery: {...stoppedProof, classification: "other"}},
    {...input, report_settlement_recovery: stoppedInspection, report_frozen_contract_recovery: {...stoppedProof, host_attempt_count: 2}},
    {...input, report_settlement_recovery: {...stoppedInspection, recorded_effects: {...stoppedInspection.recorded_effects, state_written: true}}, report_frozen_contract_recovery: stoppedProof},
    {...input, report_todo: {...todo, status: "done"}, report_settlement_recovery: stoppedInspection, report_frozen_contract_recovery: stoppedProof},
    {...input, preparing_model_context: true, report_settlement_recovery: stoppedInspection, report_frozen_contract_recovery: stoppedProof},
  ]) assert.throws(() => admitStewardManagedTurn(invalid));
  const changed = {...input, binding: {...p.binding, goal_scope: "all_registered"},
    session: {...p.session, active_turn_id: "running", manager_authorization_scope_id: "old_scope",
      steward_context: {...p.session.steward_context, goal_scope: "all_registered"}},
    scope: {current: "new_scope", without_actor: "other_scope"},
    turn: {session_id: p.session.session_id, turn_id: "running", status: "running", origin: "native_loopx",
      loopx_execution: true, loopx_request: request}};
  assert.throws(() => admitStewardManagedTurn(changed));
  const preparation = admitStewardManagedTurn({...changed, preparing_model_context: true});
  assert.equal(preparation.context_rebind_required, true);
  assert.equal(preparation.refresh_original_scope, false); // Only the existing context owner may change it.
  assert.throws(() => admitStewardManagedTurn({...changed, preparing_model_context: true,
    binding: {...changed.binding, goal_scope: "selected"}}));
  assert.throws(() => admitStewardManagedTurn({...changed, preparing_model_context: "true"}));
  for (const invalid of [
    {...input, request: {...request, validation_command: null}},
    {...input, report_subscription: {...subscription, enabled: false}},
    {...input, report_subscription: {...subscription, effective_revision: "changed"}},
    {...input, report_window: {...window, window_id: "another"}},
    {...input, report_todo: {...todo, claimed_by: "other"}},
    {...input, report_todo: {...todo, action_kind: "local_runtime_observe"}},
    {...input, report_todo: {...todo, status: "done"}},
  ]) assert.throws(() => admitStewardManagedTurn(invalid));
});

test("a quota refusal admits one fresh report identity only with native no-effects and usable-allowance evidence", () => {
  const p = original();
  const prior = {operation: "native_turn", host: "codex-app-server", actor: p.actor,
    turn_instance_id: "report.cadence_original", todo_id: "todo_report", validation_command: ["python", "validate.py"],
    work_kind: "report", report_window_id: "cadence_original", report_subscription_revision: "sha256:original"};
  const effects = {host_invoked: true, state_written: false, quota_spent: false, scheduler_acknowledged: false};
  const result = {schema_version: "loopx_turn_execution_v0", mode: "run_once", ok: false,
    status: "failed", result_kind: "host_failure", effects,
    host_failure: {schema_version: "loopx_turn_host_failure_v0", kind: "unknown", attempt: 1},
    receipt: {ok: true, failed_phase: "host_execute", status: "failed", completed_phases: [],
      lineage: {goal_id: p.actor.goal_id, agent_id: "steward", todo_id: prior.todo_id}}};
  const source = {turn_id: "1".repeat(32), session_id: p.session.session_id, status: "completed",
    origin: "native_loopx", loopx_execution: true, delta_count: 0, upstream_turn_id: "quota-native-turn",
    loopx_request: prior, response: {native_loopx: result}};
  const observation = {thread_id: "original-native-thread", turn_id: source.upstream_turn_id,
    only_original_user_item: true, codex_error_info: "usageLimitExceeded", quota_available: true, quota_observed_at: 100};
  const recovery = {original_turn_id: source.turn_id, native_observation: observation};
  const request = {...prior, turn_instance_id: prior.turn_instance_id + ".quota-recovery", report_quota_recovery: recovery};
  const inspection = {schema_version: "loopx_turn_journal_inspection_v1", ok: true,
    goal_matches: true, owner_matches: true, turn_key_matches: true, journal_consistent: true,
    journal_status: "failed", completed_phases: [], recorded_effects: {...effects, host_invoked: null}};
  const basis = {original: source, inspection, generation_present: false, observed_at: 101};
  const input = {...p, session: {...p.session, upstream_thread_id: observation.thread_id}, request,
    report_quota_basis: basis,
    report_window: {window_id: prior.report_window_id, subscription_revision: prior.report_subscription_revision,
      goal_id: p.actor.goal_id, agent_id: p.actor.agent_id},
    report_subscription: {enabled: true, profile_preset: "portfolio-progress",
      route_ref: `steward-private:${p.binding.binding_id}:${p.source}`, effective_revision: prior.report_subscription_revision},
    report_todo: {todo_id: prior.todo_id, target_key: prior.report_window_id,
      claimed_by: "steward", action_kind: "generate_periodic_report", status: "open"}};
  const before = structuredClone(input);
  assert.equal(admitStewardManagedTurn(input).observation_only, false);
  assert.deepEqual(input, before);
  for (const invalid of [
    {...input, report_quota_basis: null}, {...input, request: {...request, report_quota_recovery: null}},
    {...input, request: {...request, turn_instance_id: prior.turn_instance_id}},
    {...input, request: {...request, todo_id: "todo_other"}},
    {...input, request: {...request, report_window_id: "another-window"}},
    {...input, request: {...request, report_subscription_revision: "changed"}},
    {...input, report_subscription: {...input.report_subscription, enabled: false}},
    {...input, goal_active: false}, {...input, binding: {...input.binding, grant: "revoked"}},
    {...input, session: {...input.session, active_turn_id: "user-work"}}, {...input, queued_turn_count: 1},
    {...input, session: {...input.session, upstream_thread_id: "another-thread"}},
    ...["quota_available", "only_original_user_item"].map(key => ({...input, request: {...request,
      report_quota_recovery: {...recovery, native_observation: {...observation, [key]: false}}}})),
    ...["other", "serverOverloaded", null].map(codex_error_info => ({...input, request: {...request,
      report_quota_recovery: {...recovery, native_observation: {...observation, codex_error_info}}}})),
    ...[0, 102, "100", null].map(quota_observed_at => ({...input, request: {...request,
      report_quota_recovery: {...recovery, native_observation: {...observation, quota_observed_at}}}})),
    {...input, request: {...request, report_quota_recovery: {...recovery, original_turn_id: "2".repeat(32)}}},
    {...input, report_quota_basis: {...basis, original: {...source, delta_count: 1}}},
    {...input, report_quota_basis: {...basis, original: {...source, status: "running"}}},
    {...input, report_quota_basis: {...basis, original: {...source,
      loopx_request: {...prior, report_quota_recovery: recovery}}}},
    {...input, report_quota_basis: {...basis, generation_present: true}},
    ...["state_written", "quota_spent", "scheduler_acknowledged"].map(key => ({...input,
      report_quota_basis: {...basis, original: {...source, response: {native_loopx: {...result,
        effects: {...effects, [key]: true}}}}}})),
    ...["goal_matches", "owner_matches", "turn_key_matches", "journal_consistent"].map(key => ({...input,
      report_quota_basis: {...basis, inspection: {...inspection, [key]: false}}})),
    {...input, report_quota_basis: {...basis, inspection: {...inspection, completed_phases: ["host_execute"]}}},
    {...input, report_quota_basis: {...basis, inspection: {...inspection,
      recorded_effects: {...inspection.recorded_effects, state_written: null}}}},
  ]) assert.throws(() => admitStewardManagedTurn(invalid));
});

test("a retained pre-publication launch refusal can resume only its original native transaction", () => {
  const p = original();
  const prior = {operation: "native_turn", host: "codex-app-server", actor: p.actor,
    turn_instance_id: "report.cadence_original", todo_id: "todo_report", validation_command: ["python", "validate.py"],
    work_kind: "report", report_window_id: "cadence_original", report_subscription_revision: "sha256:original"};
  const key = "sha256:" + "a".repeat(64);
  const request = {...prior, resume_turn_key: key};
  const result = {schema_version: "loopx_turn_execution_v0", mode: "run_once", ok: false,
    status: "failed", result_kind: "host_failure", reason: "first-party Host runtime rejected: stale_goal_authority",
    host_failure: {schema_version: "loopx_turn_host_failure_v0", kind: "contract_rejected", attempt: 1, retryable: false},
    effects: {host_invoked: true, state_written: false, quota_spent: false, scheduler_acknowledged: false},
    resume_turn_key: key};
  const source = {session_id: p.session.session_id, status: "completed", origin: "native_loopx", loopx_execution: true,
    delta_count: 0, upstream_turn_id: null, loopx_request: prior, response: {native_loopx: result}};
  const inspection = {schema_version: "loopx_turn_journal_inspection_v1", ok: true,
    goal_matches: true, owner_matches: true, turn_key_matches: true, journal_consistent: true,
    journal_status: "failed", completed_phases: [],
    recorded_effects: {host_invoked: null, state_written: false, quota_spent: false, scheduler_acknowledged: false},
    recovery_decision: {action: "continue", reinvoke_host: true, resume_from: "host_execute"}};
  const journal = {status: "failed", result_kind: "host_failure", reason: result.reason,
    turn_key: key, host_attempt_count: 1, completed_phases: [], host_failure: result.host_failure,
    receipt: {failed_phase: "host_execute"}};
  const proof = {original: source, inspection, journal, turn_key: key, host_attempt_count: 1, generation_present: false};
  const input = {...p, request, report_launch_recovery: proof,
    report_window: {window_id: prior.report_window_id, subscription_revision: prior.report_subscription_revision,
      goal_id: p.actor.goal_id, agent_id: p.actor.agent_id},
    report_subscription: {enabled: true, profile_preset: "portfolio-progress",
      route_ref: `steward-private:${p.binding.binding_id}:${p.source}`, effective_revision: prior.report_subscription_revision},
    report_todo: {todo_id: prior.todo_id, target_key: prior.report_window_id,
      claimed_by: "steward", action_kind: "generate_periodic_report", status: "open"}};
  assert.equal(admitStewardManagedTurn(input).observation_only, false);
  for (const invalid of [
    {...input, report_launch_recovery: null},
    {...input, request: prior},
    {...input, request: {...request, resume_turn_key: "sha256:" + "b".repeat(64)}},
    {...input, report_launch_recovery: {...proof, turn_key: "sha256:" + "b".repeat(64)}},
    {...input, report_launch_recovery: {...proof, host_attempt_count: 2}},
    {...input, report_launch_recovery: {...proof, generation_present: true}},
    ...["failed", "running", "interrupted"].map(status => ({...input,
      report_launch_recovery: {...proof, original: {...source, status}}})),
    {...input, report_launch_recovery: {...proof, original: {...source, delta_count: 1}}},
    {...input, report_launch_recovery: {...proof, original: {...source, upstream_turn_id: "actual-start"}}},
    {...input, report_launch_recovery: {...proof, original: {...source,
      loopx_request: {...prior, todo_id: "todo_other"}}}},
    ...["transport_lost", "goal_launch_not_allowed", "unknown"].map(reason => ({...input,
      report_launch_recovery: {...proof, original: {...source, response: {native_loopx: {...result, reason}}}}})),
    {...input, report_launch_recovery: {...proof, journal: {...journal, status: "in_progress"}}},
    {...input, report_launch_recovery: {...proof, journal: {...journal, host_result: {result_kind: "wait"}}}},
    {...input, report_launch_recovery: {...proof, journal: {...journal, host_failure: {...journal.host_failure, kind: "unknown"}}}},
    {...input, report_launch_recovery: {...proof, journal: {...journal, receipt: {failed_phase: "validation"}}}},
    {...input, report_launch_recovery: {...proof, original: {...source, response: {native_loopx:
      {...result, effects: {state_written: true}}}}}},
    ...["goal_matches", "owner_matches", "turn_key_matches", "journal_consistent"].map(key => ({...input,
      report_launch_recovery: {...proof, inspection: {...inspection, [key]: false}}})),
    {...input, report_launch_recovery: {...proof, inspection: {...inspection, completed_phases: ["host_execute"]}}},
    {...input, report_launch_recovery: {...proof, inspection: {...inspection,
      recorded_effects: {...inspection.recorded_effects, quota_spent: null}}}},
    {...input, report_launch_recovery: {...proof, inspection: {...inspection,
      recorded_effects: {...inspection.recorded_effects, host_invoked: true}}}},
    {...input, report_subscription: {...input.report_subscription, enabled: false}},
    {...input, goal_active: false},
    {...input, queued_turn_count: 1},
  ]) assert.throws(() => admitStewardManagedTurn(invalid));
});

test("only a proven original pre-execution replan refusal admits one correlated report continuation", () => {
  const p = original();
  const request = {operation: "native_turn", host: "codex-app-server", actor: p.actor,
    turn_instance_id: "report.cadence_original", todo_id: "todo_report", validation_command: ["python", "validate.py"],
    work_kind: "report", report_window_id: "cadence_original", report_subscription_revision: "sha256:original"};
  const refusal = {schema_version: "loopx_turn_selection_rejection_v0", source: "quota.should-run",
    requested_todo_id: request.todo_id, state: "deferred", reason_code: "autonomous_replan",
    recovery_action: "reenter_guard_without_selection", delivery_preemptions: ["autonomous_replan", "delivery_not_allowed"],
    status_health_ok: true, contract_error_count: 0};
  const effects = {host_invoked: false, state_written: false, quota_spent: false, scheduler_acknowledged: false};
  const result = {schema_version: "loopx_turn_execution_v0", mode: "run_once", ok: false,
    error_code: "turn_todo_selection_deferred", effects_scope: "current_invocation", effects, selection_rejection: refusal};
  const source = {session_id: p.session.session_id, status: "completed", origin: "native_loopx", loopx_execution: true,
    delta_count: 0, upstream_turn_id: null, loopx_request: request, response: {native_loopx: result}};
  const proof = {original: source, generation_present: false};
  const input = {...p, request, report_selection_recovery: proof,
    report_window: {window_id: request.report_window_id, subscription_revision: request.report_subscription_revision,
      goal_id: p.actor.goal_id, agent_id: p.actor.agent_id},
    report_subscription: {enabled: true, profile_preset: "portfolio-progress",
      route_ref: `steward-private:${p.binding.binding_id}:${p.source}`, effective_revision: request.report_subscription_revision},
    report_todo: {todo_id: request.todo_id, target_key: request.report_window_id,
      claimed_by: "steward", action_kind: "generate_periodic_report", status: "open"}};
  assert.equal(admitStewardManagedTurn(input).observation_only, false);
  const localHookRow = {
    schema_version: "loopx_turn_start_capability_hook_result_v0",
    hook_id: "lark.turn_start_inbox_sync",
    capability_id: "lark-event-inbox",
    phase: "turn_start",
    status: "observed",
    observation_count: 1,
    agent_read_required: true,
    external_reads_performed: true,
    external_writes_performed: false,
    local_private_state_mutated: true,
    private_content_returned: false,
    provider_payload_returned: false,
    error_code: null,
    readback: {ok: true, state_written: true, todo_write_performed: false},
  };
  const localHookDispatch = {
    schema_version: "loopx_turn_start_capability_hook_dispatch_v1",
    phase: "turn_start",
    registered_count: 1,
    invoked_count: 1,
    results: [localHookRow],
    failures: [],
  };
  const localHookOriginal = {
    ...source,
    response: {
      native_loopx: {
        ...result,
        effects: {...effects, state_written: true},
        turn_start_capability_hook_dispatch: localHookDispatch,
      },
    },
  };
  assert.equal(
    admitStewardManagedTurn({...input, report_selection_recovery: {...proof, original: localHookOriginal}}).observation_only,
    false,
  );
  for (const original of [
    {...source, status: "failed"}, {...source, delta_count: 1}, {...source, upstream_turn_id: "actual-model"},
    {...source, session_id: "other"}, {...source, loopx_request: {...request, todo_id: "todo_other"}},
    ...["host_invoked", "state_written", "quota_spent", "scheduler_acknowledged"].flatMap(key => [true, null].map(value =>
      ({...source, response: {native_loopx: {...result, effects: {...effects, [key]: value}}}}))),
    {...localHookOriginal, response: {native_loopx: {...localHookOriginal.response.native_loopx,
      turn_start_capability_hook_dispatch: {...localHookDispatch, results: [{...localHookRow, external_writes_performed: true}]}}}},
    {...localHookOriginal, response: {native_loopx: {...localHookOriginal.response.native_loopx,
      turn_start_capability_hook_dispatch: {...localHookDispatch, results: [{...localHookRow, readback: {ok: true, state_written: true, todo_write_performed: true}}]}}}},
    {...localHookOriginal, response: {native_loopx: {...localHookOriginal.response.native_loopx,
      turn_start_capability_hook_dispatch: {...localHookDispatch, failures: [{hook_id: "other", error_code: "failed"}]}}}},
    ...[{state: "unavailable"}, {reason_code: "control_repair"}, {status_health_ok: false}, {contract_error_count: 1},
      {recovery_action: "inspect_original"}, {requested_todo_id: "todo_other"}].map(changed =>
      ({...source, response: {native_loopx: {...result, selection_rejection: {...refusal, ...changed}}}})),
    {...source, response: {native_loopx: {...result, resume_turn_key: "sha256:" + "a".repeat(64)}}},
  ]) assert.throws(() => admitStewardManagedTurn({...input, report_selection_recovery: {...proof, original}}));
  for (const changed of [
    {report_selection_recovery: {...proof, generation_present: true}},
    {report_subscription: {...input.report_subscription, enabled: false}}, {queued_turn_count: 1}, {goal_active: false},
    {request: {...request, work_kind: "native_turn"}},
  ]) assert.throws(() => admitStewardManagedTurn({...input, ...changed}));

  const turn_key = "sha256:" + "c".repeat(64);
  const journal = {schema_version: "loopx_turn_journal_v0", goal_id: p.actor.goal_id,
    turn_key, status: "stopped", host: {kind: "codex-app-server", executable: "built-in"},
    host_attempt_count: 1, result_kind: "wait", completed_phases: ["host_execute", "typed_result", "validation"],
    host_result: {schema_version: "loopx_turn_result_v0", turn_key, result_kind: "wait", classification: "report_replan_not_admitted"},
    plan: {route: {kind: "ready_for_host", effective_action: "normal_run"},
      turn_envelope: {goal_id: p.actor.goal_id, agent_id: p.actor.agent_id, effective_action: "normal_run",
        replan_action_packet: null, action: {must_attempt: true, delivery_allowed: true, selected_todo: {todo_id: request.todo_id}}},
      transaction: {settlement_plan: {identity: {goal_id: p.actor.goal_id, agent_id: p.actor.agent_id,
        todo_id: request.todo_id, turn_instance_id: request.turn_instance_id + ".replan"}}}}};
  const inspection = {schema_version: "loopx_turn_journal_inspection_v1", ok: true,
    goal_matches: true, owner_matches: true, turn_key_matches: true, journal_consistent: true, journal_status: "stopped",
    recorded_effects: {host_invoked: true, state_written: false, quota_spent: false, scheduler_acknowledged: false},
    recovery_decision: {action: "return_existing", reinvoke_host: false}};
  const probe = {turn: {...source, turn_id: "c".repeat(32)}, journal, inspection};
  const resumed = {...input, report_selection_recovery: {...proof, probe}};
  assert.equal(admitStewardManagedTurn(resumed).observation_only, false);
  // An unselected guard's advisory is not executed or inherited. The original
  // report still has to pass a fresh native exact-Todo admission afterwards.
  const other = structuredClone(journal);
  other.plan.turn_envelope.action.selected_todo.todo_id = "todo_advisory";
  other.plan.transaction.settlement_plan.identity.todo_id = "todo_advisory";
  assert.equal(admitStewardManagedTurn({...input,
    report_selection_recovery: {...proof, probe: {...probe, journal: other}}}).observation_only, false);
  for (const changed of [
    {...probe, turn: {...probe.turn, turn_id: ""}}, {...probe, journal: {...journal, turn_key: "unknown"}},
    {...probe, turn: {...probe.turn, delta_count: 1}}, {...probe, turn: {...probe.turn, upstream_turn_id: "model"}},
    {...probe, turn: {...probe.turn, status: "running"}}, {...probe, turn: {...probe.turn, session_id: "another"}},
    {...probe, turn: {...probe.turn, response: {native_loopx: {...result, effects: {...effects, state_written: true}}}}},
    {...probe, journal: {...journal, host_attempt_count: 2}}, {...probe, journal: {...journal, status: "failed"}},
    {...probe, journal: {...journal, host: {...journal.host, executable: "external"}}},
    {...probe, journal: {...journal, host_result: {...journal.host_result, classification: "model_wait"}}},
    {...probe, journal: {...journal, completed_phases: [...journal.completed_phases, "durable_writeback"]}},
    {...probe, journal: {...journal, plan: {...journal.plan, turn_envelope: {...journal.plan.turn_envelope,
      replan_action_packet: {schema_version: "autonomous_replan_obligation_v0"}}}}},
    {...probe, journal: {...journal, plan: {...journal.plan, turn_envelope: {...journal.plan.turn_envelope,
      action: {...journal.plan.turn_envelope.action, selected_todo: {todo_id: "todo_other"}}}}}},
    {...probe, journal: {...journal, plan: {...journal.plan, transaction: {settlement_plan: {identity: {
      ...journal.plan.transaction.settlement_plan.identity, turn_instance_id: "other.replan"}}}}}},
    ...["goal_matches", "owner_matches", "turn_key_matches", "journal_consistent"].map(key =>
      ({...probe, inspection: {...inspection, [key]: false}})),
    ...["state_written", "quota_spent", "scheduler_acknowledged"].flatMap(key => [true, null].map(value =>
      ({...probe, inspection: {...inspection, recorded_effects: {...inspection.recorded_effects, [key]: value}}}))),
    {...probe, inspection: {...inspection, recovery_decision: {...inspection.recovery_decision, reinvoke_host: true}}},
  ]) assert.throws(() => admitStewardManagedTurn({...input, report_selection_recovery: {...proof, probe: changed}}));

  const validationTurnKey = "sha256:" + "d".repeat(64);
  const validationJournal = {schema_version: "loopx_turn_journal_v0", goal_id: p.actor.goal_id,
    turn_key: validationTurnKey, status: "failed", validation_stage: "host_result_contract",
    host: {kind: "codex-app-server", executable: "built-in"},
    host_attempt_count: 1, result_kind: "validation_failed", completed_phases: ["host_execute", "typed_result"],
    receipt: {ok: true, failed_phase: "validation", status: "failed",
      commit_eligibility: {writeback: false, quota_spend: false, scheduler_ack: false}},
    plan: {route: {kind: "replan_required", effective_action: "autonomous_replan_required"},
      turn_envelope: {goal_id: p.actor.goal_id, agent_id: p.actor.agent_id, effective_action: "autonomous_replan_required"},
      transaction: {settlement_plan: {identity: {goal_id: p.actor.goal_id, agent_id: p.actor.agent_id,
        binding_kind: "autonomous_replan", turn_instance_id: request.turn_instance_id + ".replan"}}}}};
  const validationInspection = {...inspection, journal_status: "failed"};
  const clearedGuard = {effective_action: "normal_run", replan_action_packet: null};
  const clearedProbe = {turn: {...source, turn_id: "d".repeat(32), delta_count: 18, upstream_turn_id: "model-turn"},
    journal: validationJournal, inspection: validationInspection, current_guard: clearedGuard};
  assert.equal(admitStewardManagedTurn({...input, report_selection_recovery: {...proof, probe: clearedProbe}}).observation_only, false);
  const postconditionProbe = {...clearedProbe, journal: {...validationJournal, validation_stage: "task_postcondition"}};
  assert.equal(admitStewardManagedTurn({...input, report_selection_recovery: {...proof, probe: postconditionProbe}}).observation_only, false);
  for (const badProbe of [
    {...clearedProbe, current_guard: {effective_action: "autonomous_replan_required", replan_action_packet: {obligation_id: "replan-1"}}},
    {...postconditionProbe, current_guard: {effective_action: "autonomous_replan_required", replan_action_packet: {obligation_id: "replan-1"}}},
    {...clearedProbe, current_guard: {effective_action: "normal_run", replan_action_packet: {obligation_id: "replan-1"}}},
    {...clearedProbe, journal: {...validationJournal, validation_stage: "settlement_postcondition"}},
    {...postconditionProbe, journal: {...postconditionProbe.journal, completed_phases: ["host_execute", "typed_result", "validation"]}},
    {...clearedProbe, journal: {...validationJournal, receipt: {...validationJournal.receipt,
      commit_eligibility: {writeback: true, quota_spend: false, scheduler_ack: false}}}},
    {...clearedProbe, inspection: {...validationInspection, recorded_effects: {...inspection.recorded_effects, state_written: true}}},
    {...clearedProbe, journal: {...validationJournal, plan: {...validationJournal.plan, transaction: {settlement_plan: {
      identity: {...validationJournal.plan.transaction.settlement_plan.identity, turn_instance_id: "other.replan"}}}}}},
  ]) {
    assert.throws(() => admitStewardManagedTurn({...input, report_selection_recovery: {...proof, probe: badProbe}}));
  }
});

test("report recovery paths tolerate host Python executable drift in validation_command and reject target drift", () => {
  const p = original();
  const folder = "/tmp/example-goal/periodic_reports/win-1";
  const snippet = "from pathlib import Path; from loopx.capabilities.periodic_report.private_generation "
    + `import validate_private_generation; validate_private_generation(Path('${folder}'))`;
  const oldCmd = ["/opt/release-1/bin/python", "-c", snippet];
  const newCmd = ["/opt/release-2/bin/python3", "-c", snippet];
  const badTargetCmd = ["/opt/release-2/bin/python3", "-c", snippet.replace(folder, "/tmp/other/win-2")];
  const badFlagCmd = ["/opt/release-2/bin/python3", "-m", snippet];

  const basePrior = {operation: "native_turn", host: "codex-app-server", actor: p.actor,
    turn_instance_id: "report.cadence_original", todo_id: "todo_report", validation_command: oldCmd,
    work_kind: "report", report_window_id: "cadence_original", report_subscription_revision: "sha256:original"};
  const reportMeta = {
    report_window: {window_id: basePrior.report_window_id, subscription_revision: basePrior.report_subscription_revision,
      goal_id: p.actor.goal_id, agent_id: p.actor.agent_id},
    report_subscription: {enabled: true, profile_preset: "portfolio-progress",
      route_ref: `steward-private:${p.binding.binding_id}:${p.source}`, effective_revision: basePrior.report_subscription_revision},
    report_todo: {todo_id: basePrior.todo_id, target_key: basePrior.report_window_id,
      claimed_by: "steward", action_kind: "generate_periodic_report", status: "open"},
  };

  // 1. report_selection_recovery with cleared validation_failed probe from an older Python release.
  const effects = {host_invoked: false, state_written: false, quota_spent: false, scheduler_acknowledged: false};
  const refusal = {schema_version: "loopx_turn_selection_rejection_v0", source: "quota.should-run",
    requested_todo_id: basePrior.todo_id, state: "deferred", reason_code: "autonomous_replan",
    recovery_action: "reenter_guard_without_selection", delivery_preemptions: ["autonomous_replan", "delivery_not_allowed"],
    status_health_ok: true, contract_error_count: 0};
  const selResult = {schema_version: "loopx_turn_execution_v0", mode: "run_once", ok: false,
    error_code: "turn_todo_selection_deferred", effects_scope: "current_invocation", effects, selection_rejection: refusal};
  const selOriginal = {session_id: p.session.session_id, status: "completed", origin: "native_loopx", loopx_execution: true,
    delta_count: 0, upstream_turn_id: null, loopx_request: basePrior, response: {native_loopx: selResult}};
  const probeKey = "sha256:" + "e".repeat(64);
  const selProbe = {
    turn: {...selOriginal, turn_id: "e".repeat(32), delta_count: 8, upstream_turn_id: "probe-model-turn"},
    journal: {schema_version: "loopx_turn_journal_v0", goal_id: p.actor.goal_id, turn_key: probeKey,
      status: "failed", validation_stage: "host_result_contract",
      host: {kind: "codex-app-server", executable: "built-in"}, host_attempt_count: 1,
      result_kind: "validation_failed", completed_phases: ["host_execute", "typed_result"],
      receipt: {ok: true, failed_phase: "validation", status: "failed",
        commit_eligibility: {writeback: false, quota_spend: false, scheduler_ack: false}},
      plan: {route: {kind: "replan_required", effective_action: "autonomous_replan_required"},
        turn_envelope: {goal_id: p.actor.goal_id, agent_id: p.actor.agent_id, effective_action: "autonomous_replan_required"},
        transaction: {settlement_plan: {identity: {goal_id: p.actor.goal_id, agent_id: p.actor.agent_id,
          binding_kind: "autonomous_replan", turn_instance_id: basePrior.turn_instance_id + ".replan"}}}}},
    inspection: {schema_version: "loopx_turn_journal_inspection_v1", ok: true,
      goal_matches: true, owner_matches: true, turn_key_matches: true, journal_consistent: true,
      journal_status: "failed", recorded_effects: {host_invoked: true, state_written: false, quota_spent: false, scheduler_acknowledged: false},
      recovery_decision: {action: "return_existing", reinvoke_host: false}},
    current_guard: {effective_action: "normal_run", replan_action_packet: null},
  };
  const selInput = {...p, ...reportMeta, request: {...basePrior, validation_command: newCmd},
    report_selection_recovery: {original: selOriginal, generation_present: false, probe: selProbe}};
  assert.equal(admitStewardManagedTurn(selInput).observation_only, false);
  for (const badCmd of [badTargetCmd, badFlagCmd]) {
    assert.throws(() => admitStewardManagedTurn({...selInput, request: {...selInput.request, validation_command: badCmd}}));
  }

  // 2. report_quota_recovery across host Python upgrade.
  const quotaResult = {schema_version: "loopx_turn_execution_v0", ok: false, mode: "run_once",
    status: "failed", result_kind: "host_failure", host_failure: {schema_version: "loopx_turn_host_failure_v0", attempt: 1},
    effects: {host_invoked: true, state_written: false, quota_spent: false, scheduler_acknowledged: false},
    receipt: {ok: true, failed_phase: "host_execute", status: "failed", completed_phases: [],
      lineage: {goal_id: p.actor.goal_id, agent_id: p.actor.agent_id, todo_id: basePrior.todo_id}}};
  const quotaSource = {turn_id: "1".repeat(32), session_id: p.session.session_id, status: "completed",
    origin: "native_loopx", loopx_execution: true, delta_count: 0, upstream_turn_id: "quota-native-turn",
    loopx_request: basePrior, response: {native_loopx: quotaResult}};
  const quotaObs = {thread_id: "original-native-thread", turn_id: quotaSource.upstream_turn_id,
    only_original_user_item: true, codex_error_info: "usageLimitExceeded", quota_available: true, quota_observed_at: 100};
  const quotaInput = {...p, ...reportMeta, session: {...p.session, upstream_thread_id: quotaObs.thread_id},
    request: {...basePrior, validation_command: newCmd, turn_instance_id: basePrior.turn_instance_id + ".quota-recovery",
      report_quota_recovery: {original_turn_id: quotaSource.turn_id, native_observation: quotaObs}},
    report_quota_basis: {original: quotaSource, generation_present: false, observed_at: 101,
      inspection: {schema_version: "loopx_turn_journal_inspection_v1", ok: true,
        goal_matches: true, owner_matches: true, turn_key_matches: true, journal_consistent: true,
        journal_status: "failed", completed_phases: [],
        recorded_effects: {host_invoked: null, state_written: false, quota_spent: false, scheduler_acknowledged: false}}}};
  assert.equal(admitStewardManagedTurn(quotaInput).observation_only, false);
  assert.throws(() => admitStewardManagedTurn({
    ...quotaInput, request: {...quotaInput.request, validation_command: badTargetCmd},
  }));

  // 3. report_launch_recovery across host Python upgrade.
  const launchKey = "sha256:" + "f".repeat(64);
  const launchResult = {schema_version: "loopx_turn_execution_v0", mode: "run_once", ok: false,
    status: "failed", result_kind: "host_failure", reason: "first-party Host runtime rejected: stale_goal_authority",
    host_failure: {schema_version: "loopx_turn_host_failure_v0", kind: "contract_rejected", attempt: 1, retryable: false},
    effects: {host_invoked: true, state_written: false, quota_spent: false, scheduler_acknowledged: false},
    resume_turn_key: launchKey};
  const launchSource = {session_id: p.session.session_id, status: "completed", origin: "native_loopx", loopx_execution: true,
    delta_count: 0, upstream_turn_id: null, loopx_request: basePrior, response: {native_loopx: launchResult}};
  const launchInput = {...p, ...reportMeta,
    request: {...basePrior, validation_command: newCmd, resume_turn_key: launchKey},
    report_launch_recovery: {
      original: launchSource, turn_key: launchKey, host_attempt_count: 1, generation_present: false,
      inspection: {schema_version: "loopx_turn_journal_inspection_v1", ok: true,
        goal_matches: true, owner_matches: true, turn_key_matches: true, journal_consistent: true,
        journal_status: "failed", completed_phases: [],
        recorded_effects: {host_invoked: null, state_written: false, quota_spent: false, scheduler_acknowledged: false},
        recovery_decision: {action: "continue", reinvoke_host: true, resume_from: "host_execute"}},
      journal: {status: "failed", result_kind: "host_failure", reason: launchResult.reason, turn_key: launchKey,
        host_attempt_count: 1, completed_phases: [], host_failure: launchResult.host_failure,
        receipt: {failed_phase: "host_execute"}},
    }};
  assert.equal(admitStewardManagedTurn(launchInput).observation_only, false);
  assert.throws(() => admitStewardManagedTurn({
    ...launchInput, request: {...launchInput.request, validation_command: badTargetCmd},
  }));
});

test("idle Antigravity report timeout admits one isolated-cascade continuation", () => {
  const p = original();
  const prior = {operation: "native_turn", host: "codex-app-server", actor: p.actor,
    turn_instance_id: "report.cadence_original", todo_id: "todo_report", validation_command: ["python", "validate.py"],
    work_kind: "report", report_window_id: "cadence_original", report_subscription_revision: "sha256:original"};
  const effects = {host_invoked: true, state_written: false, quota_spent: false, scheduler_acknowledged: false};
  const result = {schema_version: "loopx_turn_execution_v0", ok: false, mode: "run_once",
    status: "failed", result_kind: "host_failure", host_failure: {schema_version: "loopx_turn_host_failure_v0", attempt: 1},
    effects, receipt: {ok: true, failed_phase: "host_execute", status: "failed", completed_phases: [],
      lineage: {goal_id: p.actor.goal_id, agent_id: "steward", todo_id: prior.todo_id}}};
  const source = {turn_id: "1".repeat(32), session_id: p.session.session_id, status: "completed",
    origin: "native_loopx", loopx_execution: true, delta_count: 0, upstream_turn_id: "agy_turn_timeout1",
    loopx_request: prior, response: {native_loopx: result}};
  const observation = {adapter_kind: "antigravity_ls", thread_id: "ephemeral-cascade-1",
    turn_id: source.upstream_turn_id, cascade_idle: true, no_final_response: true,
    native_timeout: true, quota_available: true, quota_observed_at: 100};
  const recovery = {original_turn_id: source.turn_id, native_observation: observation};
  const request = {...prior, turn_instance_id: prior.turn_instance_id + ".timeout-recovery",
    report_timeout_recovery: recovery};
  const inspection = {schema_version: "loopx_turn_journal_inspection_v1", ok: true,
    goal_matches: true, owner_matches: true, turn_key_matches: true, journal_consistent: true,
    journal_status: "failed", completed_phases: [], recorded_effects: {...effects, host_invoked: null}};
  const basis = {original: source, inspection, generation_present: false, observed_at: 101};
  const input = {
    ...p,
    session: {
      ...p.session,
      agent_id: "antigravity",
      executor_endpoint_id: "antigravity",
      adapter_kind: "antigravity_ls",
      upstream_thread_id: "main-cascade",
      upstream_context_history: [{agent_id: "codex", thread_id: "codex-orig-thread"}],
      manager_executor_allocation: {
        schema_version: "manager_executor_allocation_v0",
        selection_policy: "flexible",
        configured_endpoint: "antigravity",
        executor_endpoint: "antigravity",
        allocation_reason: "flexible_primary_available",
        configuration_revision: "rev-2",
        eligible_endpoints: ["antigravity", "codex"],
      },
    },
    request, report_timeout_basis: basis,
    report_window: {window_id: prior.report_window_id, subscription_revision: prior.report_subscription_revision,
      goal_id: p.actor.goal_id, agent_id: p.actor.agent_id},
    report_subscription: {enabled: true, profile_preset: "portfolio-progress",
      route_ref: `steward-private:${p.binding.binding_id}:${p.source}`, effective_revision: prior.report_subscription_revision},
    report_todo: {todo_id: prior.todo_id, target_key: prior.report_window_id,
      claimed_by: "steward", action_kind: "generate_periodic_report", status: "open"}};
  assert.equal(admitStewardManagedTurn(input).observation_only, false);
  for (const invalid of [
    {...input, report_timeout_basis: null},
    {...input, request: {...request, report_timeout_recovery: null}},
    {...input, request: {...request, report_quota_recovery: {original_turn_id: source.turn_id, native_observation: {}}}},
    {...input, request: {...request, turn_instance_id: prior.turn_instance_id}},
    {...input, request: {...request, validation_command: ["python", "-c", "bad"]}},
    ...["cascade_idle", "no_final_response", "native_timeout", "quota_available"].map(key => ({
      ...input, request: {...request, report_timeout_recovery: {...recovery,
        native_observation: {...observation, [key]: false}}},
    })),
    {...input, request: {...request, report_timeout_recovery: {...recovery,
      native_observation: {...observation, adapter_kind: "codex"}}}},
    {...input, request: {...request, report_timeout_recovery: {...recovery,
      native_observation: {...observation, quota_observed_at: 0}}}},
    {...input, report_timeout_basis: {...basis, generation_present: true}},
    {...input, report_timeout_basis: {...basis, original: {...source, delta_count: 1}}},
    {...input, report_timeout_basis: {...basis, original: {...source,
      loopx_request: {...prior, report_timeout_recovery: recovery}}}},
  ]) assert.throws(() => admitStewardManagedTurn(invalid));
});

test("managed recovery requires the exact zero-delivery pre-host attempt and current owner", () => {
  const session_id = "b".repeat(32);
  const goal = {goal_id: "chapter", goal_instance_id: "one", registered_agents: ["writer"], workspace_path: "/project"};
  const actor = {schema_version: "loopx_managed_session_actor_v0", goal_id: "chapter", goal_instance_id: "one",
    session_id, agent_id: "writer", workspace_path: "/project"};
  const session = {session_id, goal_id: "chapter", goal_instance_id: "one", session_mode: "managed_runtime",
    channel_id: "agent.writer", managed_agent_id: "writer", agent_id: "codex", executor_endpoint_id: "codex",
    adapter_kind: "codex_app_server", managed_workspace_path: "/project", upstream_thread_id: "native", continue_goal: true};
  const operation = "replan." + createHash("sha256").update("due").digest("hex").slice(0, 40);
  const request = {operation: "native_turn", host: "codex-app-server", work_kind: "native_turn",
    turn_instance_id: "managed-session." + operation, todo_id: null, validation_command: null, actor};
  const effects = {host_invoked: false, state_written: false, quota_spent: false, scheduler_acknowledged: false};
  const lock = {ok: false, mode: "run_once", schema_version: "loopx_turn_execution_v0", error_code: "lock_acquire_timeout",
    effects_scope: "current_invocation", effects};
  const prior = {session_id, turn_id: "c".repeat(32), client_turn_id: "managed." + operation,
    status: "completed", origin: "native_loopx", loopx_execution: true, loopx_request: request,
    delta_count: 0, upstream_turn_id: null, response: {native_loopx: lock}};
  const basis = {prior, cooled: true, before_start: true, journal: "absent", obligation: "due"};
  const check = (change = {}) => admitManagedSessionTurn({goal, session, request, goal_active: true,
    queued_turn_count: 0, continuation_retry: {...basis, ...change}}).retry_allowed;
  assert.equal(check(), true);
  // The original worker did not invoke even the selection model. The next
  // automatic check may repeat admission for exactly the same obligation.
  for (const [host, endpoint, adapter_kind] of [
    ["oar", "agy-cli", "oar_runtime"],
    ["codex-app-server", "codex", "codex_app_server"],
  ]) {
    const current = {...request, host};
    const worker = {...session, agent_id: endpoint, executor_endpoint_id: endpoint, adapter_kind};
    const refusal = {...lock, error_code: "quota_canonical_source_changed"};
    const retry = (result = {}, change = {}, observed = {}) => admitManagedSessionTurn({
      goal, session: worker, request: current, goal_active: true, queued_turn_count: 0,
      continuation_retry: {...basis, prior: {...prior, loopx_request: current, automatic_advancement: true,
        response: {native_loopx: {...refusal, ...result}}, ...change}, ...observed},
    }).retry_allowed;
    assert.equal(retry(), true);
    assert.equal(retry(lock), true);
    const plannedKey = "sha256:" + "9".repeat(64);
    assert.equal(retry({...lock, resume_turn_key: plannedKey}), true);
    assert.equal(retry({...lock, resume_turn_key: plannedKey}, {}, {journal: "zero_write"}), false);
    assert.equal(retry({...lock, resume_turn_key: plannedKey}, {}, {journal: "unknown"}), false);
    assert.equal(retry({...lock, resume_turn_key: "recorded"}), false);
    assert.equal(retry({resume_turn_key: plannedKey}), false);
    for (const patch of [
      {error_code: "other"}, {effects_scope: "replayed"}, {receipt: {}}, {resume_turn_key: "recorded"},
      {quota_slot_spend_count: 1}, {replayed: 1}, {agent_selection: {host_invoked: true}}, {agent_selection: {todo_id: "todo_a"}},
      ...Object.keys(effects).map(key => ({effects: {...effects, [key]: true}})),
    ]) assert.equal(retry(patch), false);
    for (const patch of [
      {automatic_advancement: false}, {automatic_advancement: undefined}, {upstream_turn_id: "started"},
      {loopx_request: {...current, host: "other"}}, {delta_count: 1},
    ]) assert.equal(retry({}, patch), false);
    for (const patch of [{journal: "unknown"}, {journal: "zero_write"}, {cooled: false}, {obligation: null}, {obligation: "other"}]) {
      assert.equal(retry({}, {}, patch), false);
    }
    if (host !== "codex-app-server") {
      assert.equal(retry(lock, {automatic_advancement: false}), false);
      assert.equal(retry({}, {status: "failed", error_code: "model_auth_unavailable", response: null,
        first_event_at: null, started_at: null}), false);
    }
  }
  const interrupted = {...prior, status: "failed", error_code: "model_auth_unavailable",
    started_at: null, first_event_at: null, response: null};
  assert.equal(check({prior: interrupted}), true);
  for (const patch of [{started_at: "started"}, {first_event_at: "event"}, {upstream_turn_id: "started"},
    {error_code: "other"}, {response: {}}, {delta_count: 1}]) {
    assert.equal(check({prior: {...interrupted, ...patch}}), false);
  }
  assert.equal(check({prior: interrupted, journal: "zero_write"}), false);

  const review = (suffix: string, previous: object, automatic: unknown = true, obligation = "due") => {
    const attempt = {...request, turn_instance_id: request.turn_instance_id + suffix};
    return admitManagedSessionTurn({goal, session, request: attempt, goal_active: true, queued_turn_count: 0,
      continuation_retry: {...basis, obligation, prior: {...previous, client_turn_id: prior.client_turn_id + suffix,
        automatic_advancement: automatic, loopx_request: attempt}}}).retry_allowed;
  };
  for (const previous of [prior, interrupted]) {
    assert.equal(review(".review.12", previous), true);
    assert.equal(review(".review.12", previous, true, "other"), false);
    for (const automatic of [false, 1, "true", null]) assert.equal(review(".review.12", previous, automatic), false);
    for (const suffix of [".review.0", ".review.01", ".review.9007199254740992", ".review.1.review.1",
      ".review.1.admission-retry", ".review.1.precommit-retry.precommit-retry"]) {
      assert.equal(review(suffix, previous), false);
    }
  }
  assert.equal(review(".review.12.precommit-retry", interrupted), true);
  assert.equal(review(".review.12.precommit-retry", prior), false);

  // A pre-execution timeout can predate automatic worktree isolation.
  // Retain the old actor for proof only. The new request uses the observed directory.
  const path = "/worktrees/chapter";
  const moved = {...session, managed_worktree: path, managed_worktree_registration: "a".repeat(64)};
  const revisions = {todo_a: "advancement." + "a".repeat(40), todo_b: "advancement." + "b".repeat(40)};
  const digest = createHash("sha256").update(Object.values(revisions).sort().join("|")).digest("hex").slice(0, 40);
  const choice = "advancement.choice." + digest;
  const original = {...request, advancement_choices: revisions, turn_instance_id: "managed-session." + choice};
  const before = {...prior, client_turn_id: "managed." + choice, loopx_request: original, automatic_advancement: true};
  // A selector may reserve its interval without binding work. A stop on
  // the current generation never grants another start.
  const ended = "2026-01-01T00:30:00Z", started = "2026-01-01T00:00:00Z";
  const predecessor = {thread_id: "native", agent_id: "codex", handoff_at: "2026-01-01T01:00:00Z"};
  const receiver = {...session, agent_id: "agy-cli", executor_endpoint_id: "agy-cli", adapter_kind: "oar_runtime",
    status: "ready", upstream_thread_id: "new", upstream_context_history: [predecessor]};
  const selection = {ok: false, mode: "run_once", schema_version: "loopx_turn_execution_v0",
    agent_selection: {host_invoked: true, todo_id: null}, effects_scope: "current_invocation",
    effects: {...effects, host_invoked: true, state_written: true}};
  const cut = {...before, completed_at: ended, started_at: started, first_event_at: started,
    status: "interrupted", response: null, has_error: false, error_code: null};
  const resume = (sessionChange = {}, priorChange = {}, change = {}) => admitManagedSessionTurn({
    goal, session: {...receiver, ...sessionChange}, goal_active: true, queued_turn_count: 0,
    request: {...original, host: "oar"},
    continuation_retry: {prior: {...cut, ...priorChange}, cooled: true, before_start: true, journal: "absent",
      selection_event: selection, ...change},
  }).retry_allowed;
  assert.equal(resume(), true);
  const stoppedSelection = {...selection, error_code: "interrupted"};
  assert.equal(resume({}, {}, {selection_event: stoppedSelection}), true);
  assert.equal(resume({}, {status: "completed", response: {native_loopx: stoppedSelection}},
    {selection_event: stoppedSelection}), false);
  assert.equal(resume({upstream_context_history: []}, {}, {selection_event: stoppedSelection}), false);
  assert.equal(resume({}, {}, {selection_event: {...selection, error_code: "unknown_failure"}}), false);
  assert.throws(() => resume({active_turn_id: "busy"}), /busy/u);
  for (const patch of [{upstream_context_history: []}, {upstream_thread_id: "native"},
      {upstream_context_history: [{...predecessor, handoff_at: started}]}]) assert.equal(resume(patch), false);
  for (const patch of [{journal: "unknown"}, {journal: "zero_write"}, {cooled: false},
      ...[{receipt: {}}, {resume_turn_key: "bound"}, {agent_selection: {host_invoked: true, todo_id: "todo_a"}},
        {effects: {...selection.effects, scheduler_acknowledged: true}}].map(p => ({selection_event: {...selection, ...p}}))]) {
    assert.equal(resume({}, {}, patch), false);
  }
  const oar = {loopx_request: {...original, host: "oar"}};
  const fromPeer = {...predecessor, agent_id: "pi"};
  assert.equal(resume({upstream_context_history: [fromPeer]}, oar), true);
  assert.equal(resume({upstream_context_history: [{...fromPeer, handoff_at: undefined}]}, oar), false);
  assert.equal(resume({}, oar), false);
  // Both selectors failed. The second start must be on the receiving side of this cutover.
  const firstReceiver = {...original, host: "oar", turn_instance_id: original.turn_instance_id + ".precommit-retry"};
  const nextStart = "2026-01-01T01:30:00Z";
  const second = {...cut, status: "completed", client_turn_id: cut.client_turn_id + ".precommit-retry",
    loopx_request: firstReceiver, started_at: nextStart, first_event_at: nextStart, completed_at: "2026-01-01T01:31:00Z",
    response: {native_loopx: selection}};
  const retryReceiver = (change = {}, sessionChange = {}, priorChange = {}) => admitManagedSessionTurn({
    goal, session: {...receiver, ...sessionChange}, goal_active: true, queued_turn_count: 0, request: firstReceiver,
    continuation_retry: {prior: {...second, ...priorChange}, cooled: true, before_start: true, journal: "absent",
      selection_event: selection, selection_source: cut, ...change},
  }).retry_allowed;
  assert.equal(retryReceiver(), true);
  const legacy = {...predecessor, handoff_at: undefined};
  assert.equal(retryReceiver({}, {upstream_context_history: [legacy]}), true);
  assert.equal(retryReceiver({selection_source: {...cut, ...oar}}, {upstream_context_history: [fromPeer]}), true);
  for (const history of [[], [legacy, legacy], [fromPeer], [{...predecessor, handoff_at: started}],
    [{...predecessor, handoff_at: "2026-01-01T02:00:00Z"}]]) {
    assert.equal(retryReceiver({}, {upstream_context_history: history}), false);
  }
  for (const source of [undefined, {...cut, ...oar}, {...cut, origin: "operator"}, {...cut, session_id: "other"},
      {...cut, client_turn_id: second.client_turn_id}, {...cut, completed_at: nextStart},
      {...cut, response: {}}, {...cut, loopx_request: {...original, advancement_choices: {}}}]) {
    assert.equal(retryReceiver({selection_source: source}), false);
  }
  for (const patch of [{cooled: false}, {journal: "unknown"}, {selection_event: {...selection, receipt: {}}}]) {
    assert.equal(retryReceiver(patch), false);
  }
  for (const patch of [{status: "interrupted", response: null}, {automatic_advancement: false},
      {delta_count: 1}, {started_at: started}, {client_turn_id: second.client_turn_id + ".admission-retry"}]) {
    assert.equal(retryReceiver({}, {}, patch), false);
  }
  // Both unbound selectors completed on OAR before the move to Codex.
  const handoff = {...fromPeer, handoff_at: "2026-01-01T02:00:00Z"};
  const previousChoice = {...cut, ...oar};
  const afterBoth = (change = {}, sessionChange = {}, priorChange = {}, event: object = selection) =>
    admitManagedSessionTurn({
      goal, goal_active: true, queued_turn_count: 0, request: {...firstReceiver, host: original.host},
      session: {...session, status: "ready", upstream_thread_id: "codex-new", upstream_context_history: [handoff],
        ...sessionChange},
      continuation_retry: {prior: {...second, response: {native_loopx: event}, ...priorChange},
        selection_source: previousChoice, selection_event: event, cooled: true, before_start: true, journal: "absent", ...change},
    }).retry_allowed;
  assert.equal(afterBoth(), true);
  for (const history of [[], [{...handoff, handoff_at: undefined}], [{...handoff, handoff_at: ended}]]) {
    assert.equal(afterBoth({}, {upstream_context_history: history}), false);
  }
  assert.throws(() => afterBoth({}, {continue_goal: false}), /opted-in conversation/u);
  for (const change of [{selection_source: cut}, {selection_source: undefined}, {cooled: false}, {journal: "unknown"},
      {selection_source: {...previousChoice, completed_at: nextStart}}]) assert.equal(afterBoth(change), false);
  for (const change of [{completed_at: ended}, {automatic_advancement: false}, {upstream_turn_id: "started"}]) {
    assert.equal(afterBoth({}, {}, change), false);
  }
  for (const change of [{receipt: {}}, {agent_selection: {host_invoked: true, todo_id: "todo_a"}},
      {effects: {...selection.effects, quota_spent: true}}, {effects: {...selection.effects, scheduler_acknowledged: null}},
      {error_code: "quota_exhausted"},
      {turn_start_capability_hook_dispatch: {schema_version: "loopx_turn_start_capability_hook_dispatch_v1",
        phase: "turn_start", invoked_count: 1, registered_count: 1, failures: [], uncertain_local_effects: true,
        results: [{local_private_state_mutated: false, external_writes_performed: false}]}}]) {
    assert.equal(afterBoth({}, {}, {}, {...selection, ...change}), false);
  }
  // Quota-exhausted unbound selection with unexplained state_written=true still fails closed,
  // including legacy error_code=undefined payloads carrying selection_quota_recovery=true.
  assert.equal(afterBoth({selection_quota_recovery: true}), false);
  assert.equal(afterBoth({}, {}, {}, {
    ...selection, error_code: "action_selection_required", selection_required: true,
    turn_instance_id: firstReceiver.turn_instance_id,
  }), true);
  const migrated = (priorChange = {}, change = {}, sessionChange = {}) => admitManagedSessionTurn({
    goal, session: {...moved, ...sessionChange}, goal_active: true, queued_turn_count: 0, observed_worktree: path,
    request: {...original, actor: {...actor, workspace_path: path}},
    continuation_retry: {prior: {...before, ...priorChange}, cooled: true, before_start: true, journal: "absent", ...change},
  }).retry_allowed;
  assert.equal(migrated(), true);
  assert.equal(migrated({response: {native_loopx: {...lock, error_code: "quota_canonical_source_changed"}}}), false);
  // Only automatic submission can carry a validated set of choices. A
  // caller can pick a similar operation ID for an explicit single Todo.
  assert.equal(migrated({automatic_advancement: undefined}), true);
  const single = {...request, todo_id: "todo_a", turn_instance_id: "managed-session." + revisions.todo_a};
  const movedSingle = (source: unknown) => admitManagedSessionTurn({
    goal, session: moved, goal_active: true, queued_turn_count: 0, observed_worktree: path,
    request: {...single, actor: {...actor, workspace_path: path}},
    continuation_retry: {prior: {...before, loopx_request: single, automatic_advancement: source,
      client_turn_id: "managed." + revisions.todo_a}, cooled: true, before_start: true, journal: "absent"},
  }).retry_allowed;
  assert.equal(movedSingle(true), true);
  for (const source of [false, null, 0, "true", undefined]) assert.equal(movedSingle(source), false);
  assert.equal(migrated({}, {}, {managed_worktree_registration: "bad"}), false);
  assert.equal(migrated({}, {journal: "zero_write"}), false);
  assert.equal(migrated({}, {obligation: "due"}), false);
  for (const patch of [
    {automatic_advancement: false}, {automatic_advancement: 0}, {upstream_turn_id: "already-started"},
    {loopx_request: {...original, advancement_choices: {...revisions, todo_b: revisions.todo_a}}},
    ...[{goal_instance_id: "old"}, {agent_id: "other"}, {workspace_path: "/other"}].map(change =>
      ({loopx_request: {...original, actor: {...actor, ...change}}})),
    {response: {native_loopx: {...lock, agent_selection: {host_invoked: true}}}},
  ]) assert.equal(migrated(patch), false);
  for (const change of [{journal: "committed"}, {journal: "unknown"}, {cooled: false}, {before_start: false},
    ...[{session_id: "d".repeat(32)}, {loopx_request: {...request, todo_id: "todo_other"}},
      {client_turn_id: prior.client_turn_id + ".precommit-retry"}, {upstream_turn_id: "started"},
      {status: "failed"}, {origin: "web"}, {delta_count: 1}].map(patch => ({prior: {...prior, ...patch}})),
    ...[{error_code: "other"}, {mode: "preview"}, {replayed: true}, {effects_scope: "previous"},
        {agent_selection: {host_invoked: true}}, ...Object.keys(effects).map(key => ({effects: {...effects, [key]: true}}))]
        .map(patch => ({prior: {...prior, response: {native_loopx: {...lock, ...patch}}}}))]) {
    assert.equal(check(change), false);
  }
  const key = "sha256:" + "e".repeat(64);
  // A guarded launch can be refused after the attempt is reserved, leaving
  // an unresolved journal. Its replay stays blocked, even when a fresh
  // single-Todo admission is possible.
  const unresolved = {journal_status: "in_progress", journal_consistent: true, completed_phases: [],
    recovery_decision: {action: "blocked", reason: "host_outcome_unknown", can_continue: false,
      reinvoke_host: false, resume_from: "host_execute"},
    recorded_effects: {...effects, host_invoked: null}};
  const originalRead = {...unresolved, status: "observed", scope: "original_turn"};
  const hostUsage = {recorded_attempts: 1, measurements: [], unobserved_attempts: 1};
  const currentRead = {...unresolved, schema_version: "loopx_turn_journal_inspection_v1", ok: true,
    goal_matches: true, owner_matches: true, turn_key_matches: true, host_attempt_usage: hostUsage};
  const launch = {turn_key: key, attempts: 1, result_present: false, settlement_phase: "open", recorded: false,
    source_thread_id: "native"};
  const refusal = {...lock, error_code: "stale_goal_authority", resume_turn_key: key,
    effects: {host_invoked: null, state_written: null, quota_spent: null, scheduler_acknowledged: null}};
  const revision = revisions.todo_a + ".progress.7";
  const advancing = {...single, turn_instance_id: "managed-session." + revision};
  const offer = (facts = {}, priorChanges = {}, failure = {}, sessionChanges = {}) => admitManagedSessionTurn({
    goal, session: {...session, ...sessionChanges}, request: advancing, goal_active: true, queued_turn_count: 0,
    continuation_retry: {cooled: true, before_start: true, journal: "unknown", idle_thread: "native",
      refused_launch: launch, observation: originalRead, inspection: currentRead,
      prior: {...prior, automatic_advancement: true, client_turn_id: "managed." + revision, loopx_request: advancing,
        response: {native_loopx: {...refusal, ...failure}}, ...priorChanges}, ...facts},
  }).retry_allowed;
  assert.equal(offer(), true);
  for (const change of [
    {idle_thread: null}, {idle_thread: "other"}, {journal: "absent"}, {obligation: "due"},
    {refused_launch: null}, {inspection: null}, {observation: null}, {cooled: false},
    {refused_launch: {...launch, source_thread_id: "other"}},
    {refused_launch: {...launch, source_thread_id: null}},
    {inspection: {...currentRead, owner_matches: false}}, {inspection: {...currentRead, host_attempt_usage: null}},
    {inspection: {...currentRead, host_attempt_usage: {...hostUsage, measurements: [{}]}}},
    ...[{attempts: 2}, {result_present: true}, {settlement_phase: "spent"}, {recorded: true}, {turn_key: "other"}]
      .map(patch => ({refused_launch: {...launch, ...patch}})),
    ...[{journal_consistent: false}, {completed_phases: ["host_execute"]}, {recorded_effects: effects},
      {recovery_decision: {...unresolved.recovery_decision, can_continue: true}}].flatMap(patch => [
        {observation: {...originalRead, ...patch}}, {inspection: {...currentRead, ...patch}},
      ]),
  ]) assert.equal(offer(change), false);
  for (const change of [{automatic_advancement: false}, {delta_count: 1}, {upstream_turn_id: "started"},
    {loopx_request: {...advancing, todo_id: "todo_b"}}]) assert.equal(offer({}, change), false);
  for (const change of [{error_code: "other"}, {effects}, {receipt: {}}, {agent_selection: {}}, {replayed: true},
    {quota_slot_spend_count: 1}]) assert.equal(offer({}, {}, change), false);
  assert.equal(offer({}, {}, {}, {upstream_context_history: [{thread_id: "previous"}]}), false);

  const decision = {action: "continue", retry_failed: true, can_continue: true, reinvoke_host: true, resume_from: "host_execute"};
  const inspection = {schema_version: "loopx_turn_journal_inspection_v1", ok: true, goal_matches: true, owner_matches: true,
    turn_key_matches: true, journal_consistent: true, journal_status: "failed", completed_phases: [], recovery_decision: decision};
  const receipt = {turn_key: key, status: "failed", result_kind: "host_failure", failed_phase: "host_execute", completed_phases: [],
    commit_eligibility: {writeback: false, quota_spend: false, scheduler_ack: false},
    lineage: {goal_id: "chapter", agent_id: "writer", replan_obligation_id: "due"}};
  const failed = {ok: false, mode: "run_once", schema_version: "loopx_turn_execution_v0", status: "failed",
    result_kind: "host_failure", replayed: false, quota_slot_spend_count: 0,
    effects: {...effects, host_invoked: true}, resume_turn_key: key, receipt};
  const retry = {prior: {...prior, response: {native_loopx: failed}}, journal: "zero_write", inspection, idle_thread: "native"};
  assert.equal(check(retry), true);
  for (const change of [{idle_thread: null}, {idle_thread: "other"}, {obligation: "changed"}, {journal: "absent"}, {inspection: null},
      ...[{replayed: true}, {quota_slot_spend_count: 1}, {receipt: {...receipt, commit_eligibility: {writeback: true}}}]
        .map(patch => ({prior: {...prior, response: {native_loopx: {...failed, ...patch}}}})),
      {inspection: {...inspection, owner_matches: false}}, {inspection: {...inspection, completed_phases: ["host_execute"]}},
      {inspection: {...inspection, recovery_decision: {...decision, reinvoke_host: false}}}]) {
    assert.equal(check({...retry, ...change}), false);
  }

  const oarInspection = {...inspection,
    recorded_effects: {host_invoked: null, state_written: false, quota_spent: false, scheduler_acknowledged: false},
    effects: []};
  const oarTodoRequest = {...advancing, host: "oar"};
  const oarTodoReceipt = {...receipt, lineage: {goal_id: "chapter", agent_id: "writer", todo_id: "todo_a"}};
  const oarTodoFailed = {...failed, error_code: "input_too_large", receipt: oarTodoReceipt};
  const oarTodoPrior = {...prior, automatic_advancement: true, client_turn_id: "managed." + revision,
    upstream_turn_id: "oar-prestart-turn", loopx_request: oarTodoRequest, response: {native_loopx: oarTodoFailed}};
  const checkOarTodo = (basisChange = {}, priorChange = {}, failureChange = {}, requestChange = {}) =>
    admitManagedSessionTurn({
      goal, session: receiver, request: {...oarTodoRequest, ...requestChange}, goal_active: true, queued_turn_count: 0,
      continuation_retry: {
        cooled: true, before_start: true, journal: "zero_write", oar_prestart_refusal: true,
        inspection: oarInspection, obligation: null, idle_thread: null,
        prior: {...oarTodoPrior, ...priorChange, response: {native_loopx: {...oarTodoFailed, ...failureChange}}},
        ...basisChange,
      },
    }).retry_allowed;
  assert.equal(checkOarTodo(), true);
  for (const badBasis of [
    {oar_prestart_refusal: false}, {oar_prestart_refusal: undefined}, {journal: "absent"}, {journal: "unknown"},
    {cooled: false}, {before_start: false}, {obligation: "due"},
    {inspection: {...oarInspection, effects: ["effect-1"]}},
    {inspection: {...oarInspection, recorded_effects: {...oarInspection.recorded_effects, state_written: true}}},
    {inspection: {...oarInspection, recovery_decision: {...decision, can_continue: false}}},
  ]) assert.equal(checkOarTodo(badBasis), false);
  for (const badPrior of [
    {automatic_advancement: false}, {delta_count: 1}, {upstream_turn_id: null}, {upstream_turn_id: ""},
    {loopx_request: {...oarTodoRequest, host: "codex-app-server"}},
    {loopx_request: {...oarTodoRequest, todo_id: "todo_b"}},
  ]) assert.equal(checkOarTodo({}, badPrior), false);
  for (const badFailure of [
    {error_code: "protocol_error"}, {error_code: null}, {replayed: true}, {quota_slot_spend_count: 1},
    {effects: {...oarTodoFailed.effects, state_written: true}},
    {receipt: {...oarTodoReceipt, lineage: {goal_id: "chapter", agent_id: "writer", todo_id: "todo_b"}}},
    {receipt: {...oarTodoReceipt, lineage: {goal_id: "chapter", agent_id: "writer", todo_id: "todo_a", replan_obligation_id: "due"}}},
  ]) assert.equal(checkOarTodo({}, {}, badFailure), false);

  const oarReplanRequest = {...request, host: "oar"};
  const oarReplanFailed = {...failed, error_code: "input_too_large"};
  const oarReplanPrior = {...prior, automatic_advancement: true, upstream_turn_id: "oar-replan-turn",
    loopx_request: oarReplanRequest, response: {native_loopx: oarReplanFailed}};
  assert.equal(admitManagedSessionTurn({
    goal, session: receiver, request: oarReplanRequest, goal_active: true, queued_turn_count: 0,
    continuation_retry: {
      cooled: true, before_start: true, journal: "zero_write", oar_prestart_refusal: true,
      inspection: oarInspection, obligation: "due", idle_thread: null, prior: oarReplanPrior,
    },
  }).retry_allowed, true);
});
