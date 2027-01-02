import assert from "node:assert/strict";
import test from "node:test";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {migrateGoalActivationMetadata} from "../../loopx/control_plane/goals/activation_migration.ts";

function migrate(source: JsonObject, projection: JsonObject, extra: JsonObject = {}) {
  const registries = [
    {path: "source", payload: {goals: [{id: "g", status: "active", ...source}], ...extra}},
    {path: "shared", payload: {goals: [{id: "g", source_registry: "source", status: "paused", ...projection}]}},
  ];
  const before = structuredClone(registries);
  try {
    return migrateGoalActivationMetadata({registries}).registries as {changes: {activation: JsonObject}[]}[];
  } finally {
    assert.deepEqual(registries, before);
  }
}

const stamp = {goal_instance_id: "original", lifetime: 0};

test("only a complete modern projection detaches from an unstamped source", () => {
  const pending = {activation_state: "active"};
  const modern = {status: "active", activation: {schema_version: "loopx_goal_activation_v1", state: "stopped"}};
  const [source, shared] = migrate(pending, {...modern, provenance: stamp});
  assert.equal(source.changes[0].activation.state, "active");
  assert.deepEqual(shared.changes, []);
  assert.throws(() => migrate(pending, {provenance: stamp}), /incomplete Goal instance/);
  assert.throws(() => migrate(stamp, modern), /incomplete Goal instance/);
  assert.throws(() => migrate({lifetime: 0}, {...modern, ...stamp}), /incomplete Goal instance/);
});

test("one-sided identity or lifetime cannot silently detach a pause", () => {
  for (const partial of [{goal_instance_id: "old"}, {lifetime: 0}]) {
    assert.throws(() => migrate(partial, {}), /incomplete Goal/);
    assert.throws(() => migrate({}, partial), /incomplete Goal/);
  }
  assert.throws(() => migrate(stamp, {goal_instance_id: "new"}), /incomplete Goal lifetime/);
});

test("duplicate aliases are ambiguous before filtering by instance, even without a projection", () => {
  const goals = ["old", "new"].map(goal_instance_id => ({id: "g", goal_instance_id}));
  assert.throws(() => migrate({}, goals[0], {goals}), /ambiguous source Goal/);
  assert.throws(() => migrateGoalActivationMetadata({registries: [{path: "only", payload: {
    goals: [{id: "g", status: "paused"}, {id: "g"}],
  }}]}), /ambiguous source Goal/);
});

test("conflicting provenance and stale watermarks reject before planning", () => {
  for (const provenance of [{goal_instance_id: "other"}, {lifetime: 1}]) {
    assert.throws(() => migrate(stamp, {...stamp, provenance}), /ambiguous Goal provenance/);
  }
  for (const source of [stamp, {provenance: stamp}]) {
    assert.throws(() => migrate(source, stamp, {goal_lifetimes: {g: 1}}), /stale Goal lifetime/);
  }
});

test("malformed stamps and deletion generations never default to legacy", () => {
  for (const value of [null, [], ""]) {
    assert.throws(() => migrate({provenance: value}, {}), /must be an object/);
    assert.throws(() => migrate({}, {}, {goal_lifetimes: value}), /must be an object/);
  }
  for (const goal_instance_id of [" ", false, null]) {
    assert.throws(() => migrate({provenance: {goal_instance_id}}, {}), /invalid Goal instance/);
  }
  for (const lifetime of [-1, 0.5, 2 ** 53, true, null]) {
    assert.throws(() => migrate({provenance: {lifetime}}, {}), /invalid Goal lifetime/);
    assert.throws(() => migrate({}, {}, {goal_lifetimes: {g: lifetime}}), /invalid Goal lifetime/);
  }
});

test("recreated source is isolated, while the old projection remains stopped", () => {
  for (const current of [{...stamp, lifetime: 1}, {...stamp, goal_instance_id: "new"}]) {
    const [source, shared] = migrate({provenance: current}, {provenance: stamp});
    assert.deepEqual(source.changes, []);
    assert.equal(shared.changes[0].activation.state, "stopped");
  }
});

test("legacy and effective stamps propagate stop once and preserve it on reopen", () => {
  for (const [source, shared] of [[{}, {}], [stamp, stamp], [{provenance: stamp}, stamp],
    [{goal_instance_id: "original", provenance: {lifetime: 0}}, {provenance: stamp}]]) {
    const [a, b] = migrate(source, shared);
    for (const row of [a, b]) assert.equal(row.changes[0].activation.state, "stopped");
    const reopened = migrate({...source, activation: a.changes[0].activation},
      {...shared, status: "active", activation: b.changes[0].activation});
    for (const row of reopened) assert.deepEqual(row.changes, []);
  }
});
