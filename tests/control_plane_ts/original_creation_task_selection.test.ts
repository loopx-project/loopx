import assert from "node:assert/strict";
import test from "node:test";
import {originalCreationTaskSelection} from "../../loopx/control_plane/goals/task_validation_plan.ts";

import {canonicalNativeTaskSandboxPolicy} from "../../loopx/control_plane/collaboration/steward_managed_mode.ts";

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

test("a native Task or its confirmed checks do not grant workspace writes", () => {
  assert.deepEqual(canonicalNativeTaskSandboxPolicy(policyInput()), {type: "readOnly", networkAccess: false});
});

test("workspace approval cannot widen the current Task lease", () => {
  const input = policyInput();
  input.authority.goal_boundary = {checkpointed_boundary_authority: {
    schema_version: "checkpointed_boundary_authority_v0", active_count: 1, active_write_scope: ["**"]}};
  input.task_lease.write_scopes = ["cart.py"];
  assert.deepEqual(canonicalNativeTaskSandboxPolicy(input), {type: "readOnly", networkAccess: false});
  input.task_lease.todo_id = "other";
  assert.throws(() => canonicalNativeTaskSandboxPolicy(input), /same current execution lease/);
});

for (const scope of ["cart.py", "outputs/**"]) test(`narrow ${scope} approval cannot grant the whole native workspace`, () => {
  const input = policyInput();
  input.authority.goal_boundary = {checkpointed_boundary_authority: {
    schema_version: "checkpointed_boundary_authority_v0", active_count: 1, active_write_scope: [scope]}};
  assert.deepEqual(canonicalNativeTaskSandboxPolicy(input), {type: "readOnly", networkAccess: false});
});

test("an older host without a network policy signal keeps workspace writes offline", () => {
  const input = policyInput();
  input.authority.goal_boundary = {checkpointed_boundary_authority: {
    schema_version: "checkpointed_boundary_authority_v0", active_count: 1, active_write_scope: ["**"]}};
  const expected = {type: "workspaceWrite", writableRoots: ["/exercise"], networkAccess: false,
    excludeTmpdirEnvVar: true, excludeSlashTmp: true};
  assert.deepEqual(canonicalNativeTaskSandboxPolicy(input), expected);
  input.task_lease.write_scopes = ["**"];
  assert.deepEqual(canonicalNativeTaskSandboxPolicy(input), expected);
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
  assert.deepEqual(canonicalNativeTaskSandboxPolicy({...full, task_lease: {...input.task_lease, write_scopes: ["one"]}}), read);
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
  for (const narrower of [{creation_read_only: true}, {registered_watch: {todo_id: "original"}},
    {task_lease: {...input.task_lease, write_scopes: ["docs/**"]}},
    {authority: {...input.authority, goal_boundary: {write_scope: []}}}]) {
    assert.deepEqual(canonicalNativeTaskSandboxPolicy({...input, ...narrower}), {type: "readOnly", networkAccess: false});
  }
  for (const stale of [{owner: "peer"}, {status: "released"}, {todo_id: "other"}]) {
    assert.throws(() => canonicalNativeTaskSandboxPolicy({...input, task_lease: {...input.task_lease, ...stale}}));
  }
});

for (const scope of ["src/*.py", "src/[ab].py", "../outside/**", "/outside/file"]) {
  test(`unrepresentable ${scope} approval is never converted to a broader directory`, () => {
    const input = policyInput();
    input.authority.goal_boundary = {checkpointed_boundary_authority: {
      schema_version: "checkpointed_boundary_authority_v0", active_count: 1, active_write_scope: [scope]}};
    assert.deepEqual(canonicalNativeTaskSandboxPolicy(input), {type: "readOnly", networkAccess: false});
  });
}

for (const count of [undefined, 0]) test(`an approval without an active count of ${count} grants no workspace writes`, () => {
  const input = policyInput();
  input.authority.goal_boundary = {checkpointed_boundary_authority: {
    schema_version: "checkpointed_boundary_authority_v0", active_count: count, active_write_scope: ["**"]}};
  assert.deepEqual(canonicalNativeTaskSandboxPolicy(input), {type: "readOnly", networkAccess: false});
});

test("Task substitution and an unavailable execution lease cannot yield host permissions", () => {
  const substituted = policyInput();
  substituted.authority._work_identity.todo_id = "other";
  assert.throws(() => canonicalNativeTaskSandboxPolicy(substituted), /original admitted Task/);
  const unavailable = policyInput();
  unavailable.authority.execution_preparation.state = "unavailable";
  assert.throws(() => canonicalNativeTaskSandboxPolicy(unavailable), /execution lease/);
});

test("undeclared check absence inherits approved workspace writes while keeping read-only and lease guards fail-closed", () => {
  const input = policyInput();
  const validation = {todo_id: "original", state: "unbound", source: null, canonical_done: false,
    reason: "no_declaration", effects: []};
  // An undeclared task without a workspace grant stays read-only.
  assert.deepEqual(canonicalNativeTaskSandboxPolicy({...input, validation}), {type: "readOnly", networkAccess: false});
  // With active whole-workspace approval and matching lease, undeclared tasks may execute workspace writes
  // for non-completion progress/replan instead of spinning in read-only observation mode.
  input.authority.goal_boundary = {checkpointed_boundary_authority: {
    schema_version: "checkpointed_boundary_authority_v0", active_count: 1, active_write_scope: ["**"]}};
  assert.deepEqual(canonicalNativeTaskSandboxPolicy({...input, validation}), {
    type: "workspaceWrite", writableRoots: ["/exercise"], networkAccess: false,
    excludeTmpdirEnvVar: true, excludeSlashTmp: true,
  });
  // Narrow lease scope still stays read-only.
  assert.deepEqual(canonicalNativeTaskSandboxPolicy({
    ...input, validation, task_lease: {...input.task_lease, write_scopes: ["cart.py"]},
  }), {type: "readOnly", networkAccess: false});
  for (const changed of [{reason: "completion_validation_declaration_unavailable"}, {effects: [{}]},
    {reason: "completion_validation_declaration_mismatch"}, {todo_id: "other"}, {canonical_done: true}]) {
    assert.throws(() => canonicalNativeTaskSandboxPolicy({...input, validation: {...validation, ...changed}}));
  }
  assert.throws(() => canonicalNativeTaskSandboxPolicy({...input, validation,
    task_lease: {...input.task_lease, owner: "another-agent"}}));
});

test("OAR antigravity native Task policy discloses unrestricted_explicit and never claims Codex sandboxes", () => {
  // Without checkpointed_boundary_authority, an explicit unrestricted_explicit OAR antigravity
  // session with active lease admits workspace_write unless Goal boundary sets write_scope: [].
  const input = {...policyInput(), host: "oar", oar_runtime_id: "antigravity"};
  const writableNoCba = canonicalNativeTaskSandboxPolicy(input);
  assert.deepEqual(writableNoCba, {
    type: "unrestricted_explicit",
    permissionMode: "unrestricted_explicit",
    oarRuntimeId: "antigravity",
    sandboxEnforced: false,
    readOnlyEnforced: false,
    workspacePath: "/exercise",
    admittedWriteScope: "workspace_write",
  });
  const readOnlyBoundaryInput = {...policyInput(), host: "oar", oar_runtime_id: "antigravity"};
  readOnlyBoundaryInput.authority.goal_boundary = {write_scope: []};
  assert.deepEqual(canonicalNativeTaskSandboxPolicy(readOnlyBoundaryInput), {
    type: "unrestricted_explicit",
    permissionMode: "unrestricted_explicit",
    oarRuntimeId: "antigravity",
    sandboxEnforced: false,
    readOnlyEnforced: false,
    workspacePath: "/exercise",
    admittedWriteScope: "read_only_advisory",
  });
  const narrowLeaseInput = {...policyInput(), host: "oar", oar_runtime_id: "antigravity"};
  narrowLeaseInput.task_lease.write_scopes = ["cart.py"];
  assert.deepEqual(canonicalNativeTaskSandboxPolicy(narrowLeaseInput), {
    type: "unrestricted_explicit",
    permissionMode: "unrestricted_explicit",
    oarRuntimeId: "antigravity",
    sandboxEnforced: false,
    readOnlyEnforced: false,
    workspacePath: "/exercise",
    admittedWriteScope: "read_only_advisory",
  });
  const writableInput = {...policyInput(), host: "oar", oar_runtime_id: "antigravity"};
  writableInput.authority.goal_boundary = {checkpointed_boundary_authority: {
    schema_version: "checkpointed_boundary_authority_v0", active_count: 1, active_write_scope: ["**"]}};
  const writable = canonicalNativeTaskSandboxPolicy(writableInput);
  assert.deepEqual(writable, {
    type: "unrestricted_explicit",
    permissionMode: "unrestricted_explicit",
    oarRuntimeId: "antigravity",
    sandboxEnforced: false,
    readOnlyEnforced: false,
    workspacePath: "/exercise",
    admittedWriteScope: "workspace_write",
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

test("ordinary Goal scope admits Codex writes only in the verified delivery checkout", () => {
  const input = {...policyInput(), goal_workspace_path: "/source"};
  const expected = {type: "workspaceWrite", writableRoots: ["/exercise"], networkAccess: false,
    excludeTmpdirEnvVar: true, excludeSlashTmp: true};
  for (const scope of ["**", "./**", "/source/**"]) {
    input.authority.goal_boundary = {write_scope: [scope, "/other/tool.json"], checkpointed_boundary_authority: {
      schema_version: "checkpointed_boundary_authority_v0", active_count: 1, active_write_scope: ["docs/**"]}};
    assert.deepEqual(canonicalNativeTaskSandboxPolicy(input), expected, scope);
    const undeclared = {todo_id: "original", state: "unbound", source: null, canonical_done: false,
      reason: "no_declaration", effects: []};
    assert.deepEqual(canonicalNativeTaskSandboxPolicy({...input, validation: undeclared}), expected, scope);
    assert.equal(canonicalNativeTaskSandboxPolicy({...input, registered_watch: {todo_id: "original"}}).type, "readOnly");
    assert.equal(canonicalNativeTaskSandboxPolicy({...input, task_lease: {...input.task_lease,
      write_scopes: ["tests/**"]}}).type, "readOnly");
  }
  assert.equal(canonicalNativeTaskSandboxPolicy({...input, creation_read_only: true}).type, "readOnly");
  assert.equal(canonicalNativeTaskSandboxPolicy({...input, actor: {...input.actor, workspace_path: "/"}}).type, "readOnly");
  assert.throws(() => canonicalNativeTaskSandboxPolicy({...input, task_lease: {...input.task_lease, owner: "peer"}}));
  input.authority.goal_boundary = {write_scope: ["/exercise/**"]};
  assert.deepEqual(canonicalNativeTaskSandboxPolicy({...input, goal_workspace_path: "/exercise"}), expected);
});

test("read-only, unrelated and narrow grants never authorize the checkout", () => {
  const input = {...policyInput(), goal_workspace_path: "/source"};
  for (const write_scope of [[], ["/else/source/**"], ["/source-other/**"], ["/source"],
    ["/source/../source/**"], ["src/**"], ["src/*.py"], ["/source/tests/**"], ["/exercise/**"]]) {
    input.authority.goal_boundary = {write_scope};
    assert.deepEqual(canonicalNativeTaskSandboxPolicy(input), {type: "readOnly", networkAccess: false});
  }
  input.authority.goal_boundary = {write_scope: [], checkpointed_boundary_authority: {
    schema_version: "checkpointed_boundary_authority_v0", active_count: 1, active_write_scope: ["**"]}};
  assert.equal(canonicalNativeTaskSandboxPolicy(input).type, "readOnly");
});
