import assert from "node:assert/strict";
import test from "node:test";
import {authorizeStewardCreation} from "../../loopx/control_plane/collaboration/conversation_binding.ts";

function stewardContext() {
  return {
    kind: "bound_steward",
    audience: "bound_owner",
    grant: "portfolio_read",
    binding_id: "a".repeat(24),
    source_ref: "b".repeat(24),
    provider_ref: "c".repeat(24),
    operator_ref: "d".repeat(24),
    project_ref: "e".repeat(24),
    workspace_path: "/workspace",
    goal_ids: ["goal-alpha"],
  };
}

function prMergeProposal(overrides: Record<string, unknown> = {}, contextOverrides: Record<string, unknown> = {}) {
  return {
    action_kind: "pr.merge",
    created_at: "2030-01-01T09:00:00Z",
    normalized_parameters: {
      repository: "org/repo",
      pr_number: 42,
      merge_method: "squash",
      admin_bypass: true,
      ...overrides,
    },
    context: {
      kind: "manager",
      goal_id: "loopx-manager",
      binding_id: "a".repeat(24),
      source_ref: "b".repeat(24),
      provider_ref: "c".repeat(24),
      operator_ref: "d".repeat(24),
      project_ref: "e".repeat(24),
      expires_at: "2030-01-01T09:15:00Z",
      ...contextOverrides,
    },
  };
}

test("Steward rechecks repository access and audience when confirming a preview", () => {
  const preview = {
    context: stewardContext(),
    proposal: prMergeProposal(),
    now: "2030-01-01T09:05:00Z",
    operation: "preview",
    repository_authorized: true,
  };
  const confirm = {...preview, operation: "confirm"};
  for (const request of [preview, confirm]) {
    assert.deepEqual(authorizeStewardCreation(request), {authorized: true});
    for (const repository_authorized of [false, null, "true"]) {
      assert.throws(() => authorizeStewardCreation({...request, repository_authorized}));
    }
    for (const field of ["binding_id", "source_ref", "provider_ref", "operator_ref", "project_ref"]) {
      const proposal = prMergeProposal({}, {[field]: "f".repeat(24)});
      assert.throws(() => authorizeStewardCreation({...request, proposal}), field);
    }
  }

  for (const operation of ["stop", "resume"]) {
    assert.throws(() => authorizeStewardCreation({...confirm, operation}), operation);
  }
  for (const target of [{pr_number: 0}, {pr_number: "42"}, {repository: ""}]) {
    assert.throws(() => authorizeStewardCreation({...confirm, proposal: prMergeProposal(target)}));
  }
  assert.throws(() => authorizeStewardCreation({...confirm, now: "2030-01-01T09:16:00Z"}));
});
