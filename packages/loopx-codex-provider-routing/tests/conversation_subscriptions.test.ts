import assert from "node:assert/strict";
import test from "node:test";
import { conversationSubscriptions } from "../src/loopx_codex_provider_routing/native_policy.ts";

const now = 200;
const account = (slot: string) => ({slot, observed_at: now - 120, availability: "available"});
const native = {
  observer: {state: "healthy"}, action: "ready", api_active: false, login_matches: true, recovery_required: false,
  slots: ["primary", "shared", "unapproved", "stale", "free", "openai-api", "invalid.name"],
  accounts: [account("primary"), account("shared"), account("unapproved"), account("openai-api"), account("invalid.name"),
    {...account("stale"), observed_at: 79}, {...account("free"), availability: "plan_ineligible"}],
  policy: {enabled: true, slots: ["shared", "primary", "stale", "free", "openai-api", "invalid.name"], api_fallback: true},
};

test("subscriptions require an approved fresh native slot and disclose only its local label", () => {
  assert.deepEqual(conversationSubscriptions({native, now}), {slots: ["shared", "primary"]});
  for (const hold of [{observer: {state: "stopped"}}, {policy: {enabled: false}}, {login_matches: false},
      {api_active: true}, {recovery_required: true}, {action: "switching"}, {accounts: []}]) {
    assert.deepEqual(conversationSubscriptions({native: {...native, ...hold}, now}), {slots: []});
  }
  assert.deepEqual(conversationSubscriptions({native, now: 78}), {slots: []});
  assert.deepEqual(conversationSubscriptions({native, now: 201}), {slots: []});
  assert.deepEqual(conversationSubscriptions({native: {...native, accounts: [...native.accounts, account("shared")]}, now}),
    {slots: ["primary"]});
});

test("only a fresh, approved exhausted preference permits subscription failover", () => {
  const preferred = "primary";
  const spent = {...account(preferred), availability: "exhausted", reset_at: now + 60};
  const policy = {...native.policy, managed_subscription_failover: true};
  const route = (row = spent, change = {}) => conversationSubscriptions({now, preferred, native: {
    ...native, policy, accounts: [row, {...account("shared"), primary_used: 34}, account("openai-api")], ...change,
  }});
  assert.deepEqual(route(), {slots: ["shared"], fallback: "shared"});
  for (const row of [{...spent, reset_at: now}, {...spent, observed_at: 79}, {...spent, observed_at: 201},
      {...spent, availability: "unknown"}, {...spent, availability: "auth_required"},
      {...spent, availability: "plan_ineligible"}]) {
    assert.deepEqual(route(row), {slots: ["shared"]});
  }
  for (const change of [{policy: native.policy}, {policy: {...policy, slots: ["shared"]}},
      {slots: ["shared"]}, {accounts: [spent, spent, account("shared")]},
      {accounts: [spent, account("openai-api")]}, {api_active: true}, {observer: {state: "stopped"}}]) {
    assert.equal(route(spent, change).fallback, undefined);
  }
});

test("desktop uncertainty isolates only the unverified subscription", () => {
  const desktop = {...account("primary"), availability: "unknown"};
  const shared = {...account("shared"), primary_used: 20};
  const input = {...native, active_slot: desktop.slot, action: "quota_unknown", accounts: [desktop, shared],
    policy: {...native.policy, managed_subscription_failover: true}};
  const route = (change = {}) => conversationSubscriptions({now, preferred: desktop.slot, native: {...input, ...change}});
  assert.deepEqual(route(), {slots: [shared.slot]});
  assert.deepEqual(route({policy: native.policy}), {slots: [shared.slot]});
  for (const change of [{accounts: [shared]}, {accounts: [desktop, desktop, shared]},
      {accounts: [account("primary"), shared]}, {accounts: [{...desktop, observed_at: 79}, shared]},
      {accounts: [desktop, {...shared, observed_at: 79}]}, {accounts: [desktop, shared, shared]},
      {action: "switching"}, {login_matches: false}, {api_active: true}, {recovery_required: true},
      {observer: {state: "stopped"}}]) {
    assert.deepEqual(route(change), {slots: []});
  }
});

test("desktop contention does not suspend verified saved conversations", () => {
  const spent = {...account("primary"), availability: "exhausted", reset_at: now + 60};
  const peer = {...account("shared"), primary_used: 20};
  for (const action of ["client_changed", "waiting_for_idle"]) {
    const base = {...native, active_slot: "primary", action, accounts: [spent, peer]};
    const route = (preferred?: string, change = {}) =>
      conversationSubscriptions({native: {...base, ...change}, now, preferred});
    assert.deepEqual(route("shared"), {slots: ["shared"]});
    assert.deepEqual(route("primary"), {slots: ["shared"]});
    assert.equal(route("primary", {policy: {...native.policy, managed_subscription_failover: true}}).fallback, "shared");
    for (const change of [{login_matches: false}, {api_active: true}, {recovery_required: true},
        {observer: {state: "stale"}}, {accounts: [spent, {...peer, observed_at: 79}]},
        {action: "restarting"}, {action: "handoff_interrupted"}, {action: "client_quit_refused"}]) {
      assert.deepEqual(route("shared", change), {slots: []});
    }
    assert.deepEqual(route(), {slots: []});
  }
});

test("a saved conversation cannot borrow on a partially reset or ambiguous two-window block", () => {
  const preferred = "primary";
  const spent = {...account(preferred), observed_at: now, availability: "exhausted",
    primary_used: 100, secondary_used: 100, reset_at: now + 20};
  const route = (time: number, row: object) => conversationSubscriptions({now: time, preferred, native: {
    ...native, policy: {...native.policy, managed_subscription_failover: true},
    accounts: [row, {...account("shared"), observed_at: now, primary_used: 10}],
  }});
  const measured = {...spent, first_reset_at: now + 4};
  assert.equal(route(now + 3, measured).fallback, "shared");
  assert.deepEqual(route(now + 4, measured), {slots: ["shared"]});
  assert.equal(route(now, spent).fallback, undefined);
  for (const first_reset_at of [null, "204", NaN, now + 21]) {
    assert.equal(route(now, {...spent, first_reset_at}).fallback, undefined);
  }
});
