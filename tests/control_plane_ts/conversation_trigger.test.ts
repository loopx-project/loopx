import assert from "node:assert/strict";
import {test} from "node:test";
import {
  BOT_LOOP_GUARD_SCHEMA_VERSION,
  evaluateConversationBotLoopGuard as guard,
  resolveConversationTrigger as trigger,
} from "../../loopx/control_plane/collaboration/conversation_trigger.ts";

test("capture or human identity alone does not grant a default turn", () => {
  assert.equal(trigger({human: true}).authorized, false);
  assert.equal(trigger({mode: "addressed", human: true}).authorized, false);
  assert.equal(trigger({addressed: true}).authorized, true);
});
test("explicit human-message admission preserves origin and replay boundaries", () => {
  assert.equal(trigger({mode: "human_messages", human: true}).authorized, true);
  for (const evidence of [{}, {human: false}, {human: true, historical: true},
    {addressed: true, historical: true}, {human: true, self_message: true},
    {addressed: true, bot_message: true}]) {
    assert.equal(trigger({mode: "human_messages", ...evidence}).authorized, false);
  }
  for (const mode of ["all", "", false, {}, []]) {
    assert.throws(() => trigger({mode}), /conversation trigger/);
  }
});

test("non-admission reasons explain the actual cause without changing authority", () => {
  for (const [evidence, reason] of [
    [{mode: "addressed", human: true}, "not_addressed"],
    [{mode: "addressed", addressed: true, co_addressed_worker: true}, "worker_co_addressed"],
    [{mode: "addressed", addressed: false, co_addressed_worker: true}, "not_addressed"],
    [{mode: "addressed", addressed: true, bot_message: true, bot_loop_hop_limit_reached: true}, "bot_loop_hop_limit"],
    [{mode: "addressed", addressed: true, bot_message: true, bot_loop_cooldown_active: true}, "bot_loop_cooldown"],
    [
      {
        mode: "addressed",
        addressed: true,
        bot_message: true,
        bot_loop_hop_limit_reached: true,
        bot_loop_cooldown_active: true,
      },
      "bot_loop_cooldown",
    ],
    [{mode: "addressed", addressed: false, bot_message: true, bot_loop_cooldown_active: true}, "not_addressed"],
    [{mode: "human_messages", historical: true}, "historical_context_only"],
    [{mode: "human_messages", self_message: true}, "self_message"],
    [{mode: "human_messages", bot_message: true}, "bot_message"],
    [{mode: "human_messages", human: true, co_addressed_worker: true}, "worker_co_addressed"],
    [{mode: "human_messages", human: true, addressed: true, co_addressed_worker: true}, "worker_co_addressed"],
    [{mode: "human_messages"}, "human_identity_unverified"],
  ] as const) {
    assert.deepEqual(trigger(evidence), {mode: evidence.mode, authorized: false, reason});
  }
});

test("addressed mode preserves single-hop worker-to-steward bot mentions and never blocks humans on bot cooldown", () => {
  assert.deepEqual(
    trigger({mode: "addressed", addressed: true, bot_message: true}),
    {mode: "addressed", authorized: true, reason: "addressed"},
  );
  assert.deepEqual(
    trigger({
      mode: "addressed",
      addressed: true,
      human: true,
      bot_loop_hop_limit_reached: true,
      bot_loop_cooldown_active: true,
    }),
    {mode: "addressed", authorized: true, reason: "addressed"},
  );
});

test("bot loop guard admits bounded hops, trips cooldown, replays idempotently, and resets on human input", () => {
  const hop1 = guard({
    state: null,
    sender_kind: "bot",
    message_id: "om_hop_1",
    now: "2026-12-05T10:00:00Z",
  });
  assert.equal(hop1.allowed, true);
  assert.equal(hop1.reason, "bot_hop_admitted");
  assert.equal(hop1.consecutive_bot_hops, 1);
  assert.equal(hop1.mutated, true);

  // Idempotent retry of hop 1 does not double-count.
  const hop1Replay = guard({
    state: hop1.state,
    sender_kind: "bot",
    message_id: "om_hop_1",
    now: "2026-12-05T10:00:05Z",
  });
  assert.equal(hop1Replay.allowed, true);
  assert.equal(hop1Replay.reason, "replayed_admitted_hop");
  assert.equal(hop1Replay.consecutive_bot_hops, 1);
  assert.equal(hop1Replay.mutated, false);

  const hop2 = guard({
    state: hop1.state,
    sender_kind: "bot",
    message_id: "om_hop_2",
    now: "2026-12-05T10:00:10Z",
  });
  assert.equal(hop2.allowed, true);
  assert.equal(hop2.consecutive_bot_hops, 2);

  // Hop 3 exceeds default max_bot_hops=2 and activates cooldown.
  const hop3 = guard({
    state: hop2.state,
    sender_kind: "bot",
    message_id: "om_hop_3",
    now: "2026-12-05T10:00:20Z",
  });
  assert.equal(hop3.allowed, false);
  assert.equal(hop3.reason, "bot_loop_hop_limit");
  assert.equal(hop3.bot_loop_hop_limit_reached, true);
  assert.equal(hop3.bot_loop_cooldown_active, false);
  assert.equal(hop3.mutated, true);
  assert.equal((hop3.state as {cooldown_until: string}).cooldown_until, "2026-12-05T10:05:20.000Z");

  // Hop 4 during active cooldown fails closed with bot_loop_cooldown.
  const hop4 = guard({
    state: hop3.state,
    sender_kind: "bot",
    message_id: "om_hop_4",
    now: "2026-12-05T10:01:00Z",
  });
  assert.equal(hop4.allowed, false);
  assert.equal(hop4.reason, "bot_loop_cooldown");
  assert.equal(hop4.bot_loop_cooldown_active, true);
  assert.equal(hop4.mutated, false);

  // Retrying an already-admitted in-flight message still succeeds during cooldown.
  const inflightReplay = guard({
    state: hop3.state,
    sender_kind: "bot",
    message_id: "om_hop_2",
    now: "2026-12-05T10:01:05Z",
  });
  assert.equal(inflightReplay.allowed, true);
  assert.equal(inflightReplay.reason, "replayed_admitted_hop");

  // Historical backfill never resets active cooldown or mutates state.
  const historical = guard({
    state: hop3.state,
    sender_kind: "human",
    message_id: "om_old_human",
    now: "2026-12-05T10:01:10Z",
    historical: true,
  });
  assert.equal(historical.allowed, false);
  assert.equal(historical.reason, "historical_context_only");
  assert.equal(historical.mutated, false);
  assert.deepEqual(historical.state, hop3.state);

  // Verified human input clears cooldown and resets consecutive hops.
  const humanReset = guard({
    state: hop3.state,
    sender_kind: "human",
    message_id: "om_human_1",
    now: "2026-12-05T10:01:15Z",
  });
  assert.equal(humanReset.allowed, true);
  assert.equal(humanReset.reason, "human_reset");
  assert.equal(humanReset.consecutive_bot_hops, 0);
  assert.equal(humanReset.mutated, true);
  assert.equal((humanReset.state as {cooldown_until: string | null}).cooldown_until, null);

  // Next worker->steward bot mention is admitted immediately after human reset.
  const afterHuman = guard({
    state: humanReset.state,
    sender_kind: "bot",
    message_id: "om_hop_after_human",
    now: "2026-12-05T10:01:20Z",
  });
  assert.equal(afterHuman.allowed, true);
  assert.equal(afterHuman.consecutive_bot_hops, 1);
});

test("bot loop guard decays stale streaks, expires cooldown, handles backward skew, and validates inputs", () => {
  // Pure human chat with absent state causes zero mutations.
  const pureHuman = guard({
    state: null,
    sender_kind: "human",
    message_id: "om_human_only",
    now: "2026-12-05T10:00:00Z",
  });
  assert.equal(pureHuman.allowed, true);
  assert.equal(pureHuman.mutated, false);

  // Periodic unattended worker->steward notices spaced beyond hop_window_seconds decay cleanly.
  const first = guard({
    state: null,
    sender_kind: "bot",
    message_id: "om_periodic_1",
    now: "2026-12-05T10:00:00Z",
    max_bot_hops: 1,
    hop_window_seconds: 300,
  });
  assert.equal(first.allowed, true);
  const periodicSecond = guard({
    state: first.state,
    sender_kind: "bot",
    message_id: "om_periodic_2",
    now: "2026-12-05T10:06:00Z",
    max_bot_hops: 1,
    hop_window_seconds: 300,
  });
  assert.equal(periodicSecond.allowed, true);
  assert.equal(periodicSecond.consecutive_bot_hops, 1);

  // Backward clock skew keeps the active streak instead of bypassing the hop limit.
  const backwardSkew = guard({
    state: first.state,
    sender_kind: "bot",
    message_id: "om_skew",
    now: "2026-12-05T09:59:55Z",
    max_bot_hops: 1,
  });
  assert.equal(backwardSkew.allowed, false);
  assert.equal(backwardSkew.reason, "bot_loop_hop_limit");

  // Expired cooldown admits fresh bot mention again.
  const afterCooldown = guard({
    state: backwardSkew.state,
    sender_kind: "bot",
    message_id: "om_after_cooldown",
    now: "2026-12-05T10:05:00Z",
    max_bot_hops: 1,
  });
  assert.equal(afterCooldown.allowed, true);
  assert.equal(afterCooldown.consecutive_bot_hops, 1);

  // Malformed timestamps, policy bounds, or persisted state fail closed.
  for (const bad of [
    {state: null, sender_kind: "bot", message_id: "om_1", now: "2026-12-05"},
    {state: null, sender_kind: "bot", message_id: "om_1", now: "2026-12-05T24:00:00Z"},
    {state: null, sender_kind: "bot", message_id: "om_1", now: "2026-12-05T10:00:00"},
    {state: null, sender_kind: "invalid", message_id: "om_1", now: "2026-12-05T10:00:00Z"},
    {state: null, sender_kind: "bot", message_id: "", now: "2026-12-05T10:00:00Z"},
    {state: null, sender_kind: "bot", message_id: "om_1", now: "2026-12-05T10:00:00Z", max_bot_hops: 0},
    {state: {schema_version: "wrong"}, sender_kind: "bot", message_id: "om_1", now: "2026-12-05T10:00:00Z"},
    {
      state: {
        schema_version: BOT_LOOP_GUARD_SCHEMA_VERSION,
        consecutive_bot_hops: -1,
        last_bot_hop_at: null,
        cooldown_until: null,
        counted_message_ids: [],
        last_human_at: null,
      },
      sender_kind: "bot",
      message_id: "om_1",
      now: "2026-12-05T10:00:00Z",
    },
  ]) {
    assert.throws(() => guard(bad));
  }
});
