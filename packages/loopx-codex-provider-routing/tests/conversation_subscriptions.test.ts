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
