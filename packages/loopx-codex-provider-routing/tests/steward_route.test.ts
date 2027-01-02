import test from "node:test";
import assert from "node:assert/strict";
import {stewardRoute} from "../src/loopx_codex_provider_routing/native_policy.ts";

const now = Date.parse("2026-01-01T00:00:00Z") / 1000;
const capacity = {observed_at: now, account_ref: "a".repeat(64), model_id: "fixture-argon",
  execution_id: "failed-execution", remaining_fraction: 0.001, reset_time: "2026-01-02T00:00:00Z",
  quota_exhausted: true, normal_completion: false};
const input = {now, primary: "antigravity", pool: ["antigravity", "codex"], current: "antigravity",
  primary_capacity: capacity, native: {policy: {enabled: true, slots: ["subscription-b"]},
    active_slot: "subscription-a", action: "ready", login_matches: true, recovery_required: false,
    accounts: [{slot: "subscription-a", observed_at: now, availability: "available"}]}};

test("steward endpoint order does not borrow the native account candidate ring", () => {
  const saved = structuredClone(input);
  assert.equal(stewardRoute(input).endpoint, "codex");
  assert.deepEqual(input, saved);
  assert.equal(stewardRoute({...input, primary_capacity: {...capacity,
    quota_exhausted: false, normal_completion: true, remaining_fraction: 0.6}}).endpoint, "antigravity");
  assert.equal(stewardRoute({...input, pool: ["subscription-a", "subscription-b"]}).endpoint, null);
});

test("positive remainder never erases an observed hard failure in the same quota epoch", () => {
  const blocked = stewardRoute(input).blocked_primary;
  assert.equal(stewardRoute({...input, current: "codex", blocked_primary: blocked,
    primary_capacity: {...capacity, remaining_fraction: 0.01}}).endpoint, "codex");
  assert.equal(stewardRoute({...input, current: "codex", blocked_primary: blocked,
    primary_capacity: {...capacity, reset_time: "2026-01-03T00:00:00Z", remaining_fraction: 0.9}}).endpoint, "antigravity");
  assert.equal(stewardRoute({...input, current: "codex", blocked_primary: blocked,
    primary_capacity: {...capacity, execution_id: "another-failed-turn", reset_time: "2026-01-03T00:00:00Z"}}).endpoint, "codex");
});

test("unknown, stale, unauthenticated allowance cannot authorize fallback", () => {
  for (const primary_capacity of [null, {...capacity, observed_at: now - 121},
    {...capacity, observed_at: now + 1}, {...capacity, remaining_fraction: NaN}]) {
    assert.equal(stewardRoute({...input, primary_capacity}).endpoint, null);
  }
  for (const native of [{...input.native, login_matches: false}, {...input.native, recovery_required: true},
    {...input.native, policy: {enabled: false, slots: []}}, {...input.native, accounts: []},
    {...input.native, accounts: [{slot: "subscription-a", observed_at: now - 121, availability: "available"}]}]) {
    assert.equal(stewardRoute({...input, native}).endpoint, null);
  }
});


test("invalid retained epochs and ambiguous observations stay unselected", () => {
  for (const blocked_primary of [{}, {...capacity, model_id: null}, {...capacity, reset_time: "invalid"}]) {
    assert.equal(stewardRoute({...input, blocked_primary}).endpoint, null);
  }
  for (const primary_capacity of [{...capacity, quota_exhausted: false}, {...capacity, normal_completion: true}]) {
    assert.equal(stewardRoute({...input, primary_capacity}).endpoint, null);
  }
  assert.equal(stewardRoute({...input, native: {...input.native, action: "switch"}}).endpoint, null);
  assert.equal(stewardRoute({...input, native: {...input.native, api_active: true,
    action: "api_active", policy: {...input.native.policy, api_fallback: true}}}).endpoint, "codex");
  assert.equal(stewardRoute({...input, native: {...input.native, api_active: true,
    action: "api_active", policy: {...input.native.policy, api_fallback: false}}}).endpoint, null);
});

test("codex primary fails over to antigravity only when all codex slots are exhausted and restores when ready", () => {
  const futureReset = now + 3600;
  const agCapacity = {observed_at: now, account_ref: "b".repeat(64), model_id: "gemini-4-carbon-high",
    execution_id: "endpoint-probe:ok", remaining_fraction: 0.9, reset_time: "2026-01-02T00:00:00Z",
    quota_exhausted: false, normal_completion: true};
  const exhausted = {
    now, primary: "codex", pool: ["codex", "antigravity"], current: "codex",
    primary_capacity: null, fallback_capacity: agCapacity, api_ready: false,
    native: {
      policy: {enabled: true, slots: ["slot-a", "slot-b"], api_fallback: true},
      active_slot: "slot-a", action: "selection_changed", login_matches: true, recovery_required: false,
      accounts: [
        {slot: "slot-a", observed_at: now - 600, availability: "exhausted", reset_at: futureReset},
        {slot: "slot-b", observed_at: now - 600, availability: "exhausted", reset_at: futureReset},
      ],
    },
  };
  assert.equal(stewardRoute(exhausted).endpoint, "antigravity");
  assert.equal(stewardRoute({...exhausted, api_ready: true}).endpoint, null);
  assert.equal(stewardRoute({...exhausted, native: {...exhausted.native, recovery_required: true}}).endpoint, null);
  assert.equal(stewardRoute({...exhausted, fallback_capacity: {...agCapacity, quota_exhausted: true, normal_completion: false, remaining_fraction: 0}}).endpoint, null);
  assert.equal(stewardRoute({
    ...exhausted,
    current: "antigravity",
    native: {
      ...exhausted.native,
      action: "ready",
      accounts: [{slot: "slot-a", observed_at: now, availability: "available"}, exhausted.native.accounts[1]],
    },
  }).endpoint, "codex");
});

test("only a still-blocked Codex pool can redirect the steward", () => {
  const fallback_capacity = {...capacity, quota_exhausted: false, normal_completion: true, remaining_fraction: 0.8};
  const spent = {slot: "subscription-b", observed_at: now - 10, availability: "exhausted", reset_at: now + 1};
  const route = (...accounts: object[]) => stewardRoute({
    ...input, primary: "codex", current: "codex", primary_capacity: null, fallback_capacity,
    native: {...input.native, action: "all_unavailable", active_slot: spent.slot, accounts},
  }).endpoint;
  assert.equal(route(spent), "antigravity");
  for (const reset_at of [now, now - 1, null, undefined, "later", Infinity]) {
    assert.equal(route({...spent, reset_at}), null, String(reset_at));
  }
  for (const observed_at of [now + 1, undefined, NaN]) {
    assert.equal(route({...spent, observed_at}), null, String(observed_at));
  }
  const free = {...spent, availability: "plan_ineligible", reset_at: null};
  assert.equal(route({...free, observed_at: now - 120}), "antigravity");
  assert.equal(route({...free, observed_at: now - 121, reset_at: now + 60}), null);
  const available = {...spent, availability: "available", reset_at: null};
  assert.equal(route(available, spent), null);
  assert.equal(route(spent, available), null);
});
