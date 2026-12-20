import assert from "node:assert/strict";
import test from "node:test";
import {goalCreationExecutionReview, normalizeGoalCreationExecution} from "../../loopx/control_plane/goals/creation_execution_review.ts";
import {prepareGoalCreationExecutionRequest} from "../../loopx/control_plane/goals/creation_execution.ts";

const original = () => ({agent_id: "codex", start_execution: true, permission: "read_only",
  completion_criteria: "The existing independent check accepts the requested result.", initial_todos: ["Complete the original work."]});

test("old creation and explicit no-start retain no executable request", () => {
  assert.deepEqual(normalizeGoalCreationExecution({agent_id: "codex"}), {});
  assert.equal(goalCreationExecutionReview({permission: "read_only"}), undefined);
  assert.equal(goalCreationExecutionReview({...original(), start_execution: false}), undefined);
});

test("an explicit read-only request starts work without granting writes", () => {
  assert.deepEqual(goalCreationExecutionReview(original()), {requested: true, permission: "read_only", writeScope: []});
});

test("only the existing explicit workspace-write review selects the whole workspace", () => {
  assert.deepEqual(goalCreationExecutionReview({...original(), permission: "workspace_write_on_confirmation"}),
    {requested: true, permission: "workspace_write_on_confirmation", writeScope: ["**"]});
});

test("a reviewed workspace grant is independent of original Task dispatch", () => {
  for (const params of [{agent_id: "pi", open_session: false}, {agent_id: "claude-code", start_execution: false}]) {
    const parameters = {...params, permission: "workspace_write_on_confirmation"};
    assert.deepEqual(goalCreationExecutionReview(parameters),
      {requested: false, permission: parameters.permission, writeScope: ["**"]});
    assert.equal(prepareGoalCreationExecutionRequest({proposal: {normalized_parameters: parameters}}), null);
  }
});

for (const changed of [{permission: "write"}, {permission: ""}, {permission: null}, {start_execution: "true"},
  {agent_id: "claude-code"}, {native_token_budget: 1000}, {initial_todos: []}, {initial_todos: ["one", "two"]},
  {completion_criteria: ""}]) {
  test(`invalid or competing creation intent ${JSON.stringify(changed)} is rejected before creation`, () => {
    assert.throws(() => normalizeGoalCreationExecution({...original(), ...changed}));
  });
}

test("a named member is confined to host-owned creation with no competing execution", () => {
  const host = {agent_id: "agy-cli", managed_agent_id: "cart-reviewer", open_session: false,
    permission: "workspace_write_on_confirmation", heartbeat: {enabled: false}};
  assert.deepEqual(normalizeGoalCreationExecution(host),
    {managed_agent_id: "cart-reviewer", permission: host.permission});
  assert.deepEqual(normalizeGoalCreationExecution({...host, agent_id: "codex", permission: "read_only"}),
    {managed_agent_id: "cart-reviewer", permission: "read_only"});
  assert.equal(goalCreationExecutionReview(host)?.requested, false);
  for (const changed of [{agent_id: ""}, {open_session: true}, {permission: "read_only"}, {native_token_budget: 1},
    {heartbeat: {enabled: true}}, {start_execution: true}, {managed_agent_id: null}, {managed_agent_id: "Bad Member"},
    {managed_agent_id: "a".repeat(81)}, {managed_agent_id: "../writer"}]) {
    assert.throws(() => normalizeGoalCreationExecution({...host, ...changed}));
  }
});
