import assert from "node:assert/strict";
import test from "node:test";
import {projectAgentPreferencePatch} from "../../loopx/control_plane/agents/routing_preferences.ts";

const current = {
  agent_id: "author", schema_version: "agent_profile_v1", profile_role: "docs",
  vision_requirement: "required", scope_summary: "guides",
  preferred_action_kinds: ["docs_*"], avoid_action_kinds: ["release"],
};
const patch = {agent_id: "author", preferred_action_kinds: ["check_*"]};
const input = {agent_id: "author", registered: true, current, patch};

test("patches only the requested lists and preserves the original snapshot", () => {
  const before = structuredClone(input);
  const result = projectAgentPreferencePatch(input);
  assert.deepEqual(input, before);
  assert.deepEqual(result.profile, {...current, preferred_action_kinds: ["check_*"]});
  const clear = projectAgentPreferencePatch({...input, patch: {...patch, avoid_action_kinds: []}});
  const {avoid_action_kinds, ...retained} = current;
  assert.deepEqual(clear.profile, {...retained, preferred_action_kinds: ["check_*"]});
});

test("a target cannot change owners, grants, roles or Vision through a preference patch", () => {
  for (const extra of [
    {agent_id: "another"}, {vision_requirement: "optional"}, {default_task_classes: []},
    {role: "other"}, {scope_summary: "other"}, {write_scope: ["docs"]}, {claimed_by: "author"},
    {preferred_action_kinds: [false]}, {avoid_action_kinds: null},
  ]) {
    assert.throws(() => projectAgentPreferencePatch({...input, patch: {...patch, ...extra}}));
  }
  assert.throws(() => projectAgentPreferencePatch({...input, registered: false}));
  assert.throws(() => projectAgentPreferencePatch({...input, current: {...current, agent_id: "another"}}));
  assert.throws(() => projectAgentPreferencePatch({...input, patch: {agent_id: "author"}}));
  assert.throws(() => projectAgentPreferencePatch({
    ...input, current: null, patch: {agent_id: "author", preferred_action_kinds: []},
  }));
});
