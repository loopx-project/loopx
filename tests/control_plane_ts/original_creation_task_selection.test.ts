import assert from "node:assert/strict";
import test from "node:test";
import {originalCreationTaskSelection} from "../../loopx/control_plane/goals/task_validation_plan.ts";

import {canonicalNativeTaskSandboxPolicy} from "../../loopx/control_plane/collaboration/managed_session_admission.ts";

const basis = (outcomes: unknown[]) => ({status: "loaded", provider_revision: "current",
  goal_acceptance_contract: {outcome_requirements: {outcomes}}});

test("original Task comes from retained creation work, independently of later outcomes", () => {
  assert.deepEqual(originalCreationTaskSelection({basis: basis([
    {id: "later", todo_ids: ["newest"]}, {id: "goal-creation", todo_ids: ["original"]},
  ])}), {todo_id: "original", reason: null});
});

for (const [name, outcomes] of [
  ["missing origin", [{id: "later", todo_ids: ["newest"]}]],
  ["multiple initial Tasks", [{id: "goal-creation", todo_ids: ["first", "second"]}]],
  ["removed work", [{id: "goal-creation", todo_ids: []}]],
  ["duplicated origin", [{id: "goal-creation", todo_ids: ["one"]}, {id: "goal-creation", todo_ids: ["two"]}]],
] as const) test(`${name} never selects the first or newest Task`, () => {
  assert.equal(originalCreationTaskSelection({basis: basis([...outcomes])}).todo_id, null);
});

test("unavailable canonical authority is not a display selection", () => {
  assert.throws(() => originalCreationTaskSelection({basis: {...basis([]), status: "unavailable"}}),
    /current Goal acceptance basis/);
});

const policyInput = () => ({host: "codex-app-server", actor: {schema_version: "loopx_managed_session_actor_v0", goal_id: "goal",
  agent_id: "agent", workspace_path: "/exercise"}, validation: {todo_id: "original", state: "ready"},
task_lease: {schema_version: "task_lease_v0", status: "active", goal_id: "goal", todo_id: "original",
  owner: "agent", version: 1, write_scopes: [] as string[]},
authority: {_work_identity: {goal_id: "goal", agent_id: "agent", todo_id: "original"},
  execution_preparation: {todo_id: "original", agent_id: "agent", state: "ready", delivery_allowed: true},
  should_run: true, normal_delivery_allowed: true, goal_boundary: {}}});

const workspace = {type: "workspaceWrite", writableRoots: ["/exercise"], networkAccess: false,
  excludeTmpdirEnvVar: true, excludeSlashTmp: true};

test("an admitted Loop defaults to its checkout even without directory hints", () => {
  assert.deepEqual(canonicalNativeTaskSandboxPolicy(policyInput()), workspace);
});

test("directory hints never select a sandbox, grant network, or redirect writes", () => {
  const input = policyInput();
  const selected = {task_class: "advancement_task", todo_id: "original", agent_id: "agent", claimed_by: "agent"};
  const task = {...input, host_network_disabled: false, goal_workspace_path: "/source",
    authority: {...input.authority, selected_todo: selected}};
  for (const goal_boundary of [{}, {write_scope: []}, {write_scope: ["docs/**"]}, {write_scope: ["/source/**"]},
    {write_scope: ["/elsewhere/**"]}, {checkpointed_boundary_authority: {active_write_scope: ["**"]}}]) {
    for (const write_scopes of [[], ["docs/**"], ["src/file.ts"], ["**"]]) {
      const params = {...task, authority: {...task.authority, goal_boundary},
        task_lease: {...input.task_lease, write_scopes}};
      assert.deepEqual(canonicalNativeTaskSandboxPolicy({...params, session_permission_mode: "read_only"}),
        {type: "readOnly", networkAccess: false});
      assert.deepEqual(canonicalNativeTaskSandboxPolicy({...params, session_permission_mode: "workspace_write"}),
        {...workspace, networkAccess: true});
      assert.deepEqual(canonicalNativeTaskSandboxPolicy({...params, session_permission_mode: "unrestricted_explicit"}),
        {type: "dangerFullAccess"});
      assert.deepEqual(canonicalNativeTaskSandboxPolicy({...params, host_network_disabled: true}), workspace);
    }
  }
});

test("a network-capable Codex host only gets network on the admitted writable task", () => {
  const base = policyInput();
  const selected = {task_class: "advancement_task", todo_id: "original", agent_id: "agent", claimed_by: "agent"};
  const input = {...base, host_network_disabled: false, authority: {...base.authority, selected_todo: selected}};
  input.authority.goal_boundary = {write_scope: ["**"]};
  const expected = {type: "workspaceWrite", writableRoots: ["/exercise"], networkAccess: true,
    excludeTmpdirEnvVar: true, excludeSlashTmp: true};
  assert.deepEqual(canonicalNativeTaskSandboxPolicy(input), expected);
  const full = {...input, session_permission_mode: "unrestricted_explicit"};
  assert.deepEqual(canonicalNativeTaskSandboxPolicy(full), {type: "dangerFullAccess"});
  const read = {type: "readOnly", networkAccess: false};
  assert.deepEqual(canonicalNativeTaskSandboxPolicy({...full, session_permission_mode: "read_only"}), read);
  assert.deepEqual(canonicalNativeTaskSandboxPolicy({...full, creation_read_only: true}), read);
  assert.deepEqual(canonicalNativeTaskSandboxPolicy({...full, registered_watch: {todo_id: "original"}}), read);
  assert.throws(() => canonicalNativeTaskSandboxPolicy({...full, task_lease: {...input.task_lease, owner: "other"}}));
  assert.throws(() => canonicalNativeTaskSandboxPolicy({...full, host_network_disabled: true}));
  assert.throws(() => canonicalNativeTaskSandboxPolicy({...full, session_permission_mode: "invalid"}));
  assert.deepEqual(canonicalNativeTaskSandboxPolicy({...input, validation: {todo_id: "original", state: "unbound",
    reason: "no_declaration", source: null, canonical_done: false, effects: []}}), expected);
  for (const change of [{task_class: "continuous_monitor"}, {agent_id: "peer"}, {claimed_by: "other"}, {todo_id: "other"}]) {
    const authority = {...input.authority, selected_todo: {...selected, ...change}};
    assert.deepEqual(canonicalNativeTaskSandboxPolicy({...input, authority}), {...expected, networkAccess: false});
    assert.throws(() => canonicalNativeTaskSandboxPolicy({...full, authority}));
  }
  // Equality alone must not admit a blank identity repeated across every proof.
  const blank = JSON.parse(JSON.stringify(input, (_, value) => value === "agent" ? " " : value));
  assert.deepEqual(canonicalNativeTaskSandboxPolicy(blank), {...expected, networkAccess: false});
  assert.throws(() => canonicalNativeTaskSandboxPolicy({...blank, session_permission_mode: "unrestricted_explicit"}));
  assert.throws(() => canonicalNativeTaskSandboxPolicy({...full,
    authority: {...input.authority, selected_todo: {...selected, claimed_by: null}}}));
  for (const restriction of [true, null, 0, "false"]) {
    assert.deepEqual(canonicalNativeTaskSandboxPolicy({...input, host_network_disabled: restriction}),
      {...expected, networkAccess: false});
  }
  for (const stale of [{owner: "peer"}, {status: "released"}, {todo_id: "other"}]) {
    assert.throws(() => canonicalNativeTaskSandboxPolicy({...input, task_lease: {...input.task_lease, ...stale}}));
  }
});

test("Task substitution and an unavailable execution lease cannot yield host permissions", () => {
  const substituted = policyInput();
  substituted.authority._work_identity.todo_id = "other";
  assert.throws(() => canonicalNativeTaskSandboxPolicy(substituted), /original admitted Task/);
  const unavailable = policyInput();
  unavailable.authority.execution_preparation.state = "unavailable";
  assert.throws(() => canonicalNativeTaskSandboxPolicy(unavailable), /execution lease/);
});

test("undeclared checks allow progress in the selected workspace, with a live lease", () => {
  const input = {...policyInput(), validation: {todo_id: "original", state: "unbound",
    reason: "no_declaration", source: null, canonical_done: false, effects: []}};
  assert.deepEqual(canonicalNativeTaskSandboxPolicy(input), workspace);
  for (const actor of [{workspace_path: "/"}, {workspace_path: "relative"}]) {
    assert.throws(() => canonicalNativeTaskSandboxPolicy({...input, actor: {...input.actor, ...actor}}));
  }
  assert.throws(() => canonicalNativeTaskSandboxPolicy({...input, task_lease: null}));
  assert.throws(() => canonicalNativeTaskSandboxPolicy({...input, validation: {...input.validation, canonical_done: true}}));
});

test("OAR reports its own host policy regardless of directory hints", () => {
  const base = policyInput();
  const input = {...base, host: "oar", oar_runtime_id: "antigravity",
    authority: {...base.authority, goal_boundary: {write_scope: []}},
    task_lease: {...base.task_lease, write_scopes: ["cart.py"]}};
  assert.deepEqual(canonicalNativeTaskSandboxPolicy(input), {
    type: "unrestricted_explicit", permissionMode: "unrestricted_explicit", oarRuntimeId: "antigravity",
    sandboxEnforced: false, readOnlyEnforced: false, workspacePath: "/exercise", admittedWriteScope: "workspace_write",
  });
  for (const invalid of [
    {...policyInput(), host: "oar"},
    {...policyInput(), host: "oar", oar_runtime_id: "kimi"},
    {...policyInput(), host: "oar", oar_runtime_id: "grok"},
    {...input, task_lease: {...input.task_lease, status: "released"}},
    {...input, task_lease: {...input.task_lease, owner: "other"}},
    {...input, actor: {...input.actor, workspace_path: "relative/path"}},
  ]) {
    assert.throws(() => canonicalNativeTaskSandboxPolicy(invalid));
  }
});

test("an admitted review inherits the member's sandbox without borrowing a Task claim", () => {
  const {host, actor, task_lease, validation} = policyInput();
  const packet = {schema_version: "replan_action_packet_v0", decision: "replan_required", obligation_id: "review"};
  const authority = {_work_identity: {goal_id: "goal", agent_id: "agent", todo_id: ""},
    replan_action_packet: packet, should_run: true, normal_delivery_allowed: false};
  const review = {host, actor, authority, session_permission_mode: "workspace_write", host_network_disabled: false};
  const full = {...review, session_permission_mode: "unrestricted_explicit"};
  assert.deepEqual(canonicalNativeTaskSandboxPolicy(review), workspace);
  assert.deepEqual(canonicalNativeTaskSandboxPolicy(full), {type: "dangerFullAccess"});
  for (const restricted of [{session_permission_mode: "read_only"}, {creation_read_only: true}]) {
    assert.deepEqual(canonicalNativeTaskSandboxPolicy({...full, ...restricted}), {type: "readOnly", networkAccess: false});
  }
  for (const invalid of [{task_lease}, {validation}, {registered_watch: {}}, {host_network_disabled: true},
    {session_permission_mode: undefined}, {actor: {...actor, agent_id: "other"}},
    {authority: {...authority, should_run: false}}, {authority: {...authority, normal_delivery_allowed: true}},
    {authority: {...authority, replan_action_packet: {...packet, obligation_id: ""}}},
    {authority: {...authority, _work_identity: {...authority._work_identity, todo_id: "original"}}}]) {
    assert.throws(() => canonicalNativeTaskSandboxPolicy({...full, ...invalid}));
  }
  const oar = {...full, host: "oar", oar_runtime_id: "antigravity"};
  assert.equal(canonicalNativeTaskSandboxPolicy(oar).admittedWriteScope, "workspace_write");
  assert.throws(() => canonicalNativeTaskSandboxPolicy({...oar, session_permission_mode: "read_only"}));
});
