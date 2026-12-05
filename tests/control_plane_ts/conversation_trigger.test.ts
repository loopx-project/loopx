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

  // Hop 4 during active cooldown fails closed with bot_loop_cooldown and records stable disposition.
  const hop4 = guard({
    state: hop3.state,
    sender_kind: "bot",
    message_id: "om_hop_4",
    now: "2026-12-05T10:01:00Z",
  });
  assert.equal(hop4.allowed, false);
  assert.equal(hop4.reason, "bot_loop_cooldown");
  assert.equal(hop4.bot_loop_cooldown_active, true);
  assert.equal(hop4.mutated, true);

  // Replaying hop 4 returns the exact same rejected disposition without mutating state again.
  const hop4Replay = guard({
    state: hop4.state,
    sender_kind: "bot",
    message_id: "om_hop_4",
    now: "2026-12-05T10:01:02Z",
  });
  assert.equal(hop4Replay.allowed, false);
  assert.equal(hop4Replay.reason, "bot_loop_cooldown");
  assert.equal(hop4Replay.mutated, false);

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

  // Previously rejected om_hop_3 retains its rejected disposition even after human reset.
  const hop3ReplayAfterHuman = guard({
    state: humanReset.state,
    sender_kind: "bot",
    message_id: "om_hop_3",
    now: "2026-12-05T10:01:18Z",
  });
  assert.equal(hop3ReplayAfterHuman.allowed, false);
  assert.equal(hop3ReplayAfterHuman.reason, "bot_loop_hop_limit");
  assert.equal(hop3ReplayAfterHuman.mutated, false);

  // Next fresh worker->steward bot mention is admitted immediately after human reset.
  const afterHuman = guard({
    state: humanReset.state,
    sender_kind: "bot",
    message_id: "om_hop_after_human",
    now: "2026-12-05T10:01:20Z",
  });
  assert.equal(afterHuman.allowed, true);
  assert.equal(afterHuman.consecutive_bot_hops, 1);
});

test("bot loop guard blocks old/stale human replay, keeps rejection stable after cooldown, and scopes by recipient_key", () => {
  // H -> A -> B -> C rejected -> replay H -> D must remain blocked.
  const h0 = guard({
    state: null,
    sender_kind: "human",
    message_id: "om_h0",
    now: "2026-12-05T10:00:00Z",
    event_at: "2026-12-05T10:00:00Z",
  });
  assert.equal(h0.mutated, true);
  const a = guard({
    state: h0.state,
    sender_kind: "bot",
    message_id: "om_a",
    recipient_key: "r_steward",
    now: "2026-12-05T10:00:05Z",
    event_at: "2026-12-05T10:00:05Z",
  });
  // Same message_id delivered to a second distinct receiving binding counts as its own hop.
  const aOtherBinding = guard({
    state: a.state,
    sender_kind: "bot",
    message_id: "om_a",
    recipient_key: "r_worker",
    now: "2026-12-05T10:00:06Z",
    event_at: "2026-12-05T10:00:05Z",
  });
  assert.equal(aOtherBinding.allowed, true);
  assert.equal(aOtherBinding.reason, "bot_hop_admitted");
  assert.equal(aOtherBinding.consecutive_bot_hops, 2);

  const cRejected = guard({
    state: aOtherBinding.state,
    sender_kind: "bot",
    message_id: "om_c",
    recipient_key: "r_steward",
    now: "2026-12-05T10:00:10Z",
    event_at: "2026-12-05T10:00:10Z",
  });
  assert.equal(cRejected.allowed, false);
  assert.equal(cRejected.reason, "bot_loop_hop_limit");

  // Replaying H0 must NOT clear the active cooldown.
  const h0Replay = guard({
    state: cRejected.state,
    sender_kind: "human",
    message_id: "om_h0",
    now: "2026-12-05T10:00:15Z",
    event_at: "2026-12-05T10:00:00Z",
  });
  assert.equal(h0Replay.reason, "human_reset_replayed");
  assert.equal(h0Replay.mutated, false);

  // Even a never-seen-before stale human event older than latest bot event_at must NOT clear cooldown.
  const staleHuman = guard({
    state: h0Replay.state,
    sender_kind: "human",
    message_id: "om_h_older",
    now: "2026-12-05T10:00:16Z",
    event_at: "2026-12-05T09:59:50Z",
  });
  assert.equal(staleHuman.reason, "stale_human_event");
  assert.equal(staleHuman.mutated, false);

  // A delayed human event created AFTER hop 2 (10:00:06Z) but BEFORE hop 3 (10:00:10Z, which tripped cooldown)
  // must ALSO be rejected as stale_human_event and keep cooldown active.
  const delayedBetweenHop2AndCooldown = guard({
    state: staleHuman.state,
    sender_kind: "human",
    message_id: "om_h_between_hop2_and_hop3",
    now: "2026-12-05T10:00:18Z",
    event_at: "2026-12-05T10:00:08Z",
  });
  assert.equal(delayedBetweenHop2AndCooldown.reason, "stale_human_event");
  assert.equal(delayedBetweenHop2AndCooldown.mutated, false);

  const dBlocked = guard({
    state: delayedBetweenHop2AndCooldown.state,
    sender_kind: "bot",
    message_id: "om_d",
    recipient_key: "r_steward",
    now: "2026-12-05T10:00:20Z",
    event_at: "2026-12-05T10:00:20Z",
  });
  assert.equal(dBlocked.allowed, false);
  assert.equal(dBlocked.reason, "bot_loop_cooldown");

  // After cooldown expires, replaying rejected om_c STILL stays rejected, while a new message is admitted.
  const cAfterCooldown = guard({
    state: dBlocked.state,
    sender_kind: "bot",
    message_id: "om_c",
    recipient_key: "r_steward",
    now: "2026-12-05T10:10:00Z",
  });
  assert.equal(cAfterCooldown.allowed, false);
  assert.equal(cAfterCooldown.reason, "bot_loop_hop_limit");

  const freshAfterCooldown = guard({
    state: dBlocked.state,
    sender_kind: "bot",
    message_id: "om_fresh_after_cooldown",
    recipient_key: "r_steward",
    now: "2026-12-05T10:10:01Z",
    event_at: "2026-12-05T10:10:01Z",
  });
  assert.equal(freshAfterCooldown.allowed, true);
  assert.equal(freshAfterCooldown.consecutive_bot_hops, 1);

  // Even after 64+ newer rejections evict om_c from decisions, replaying om_c with its original event_at
  // after cooldown expires STILL stays blocked by evicted_rejected_event_at, while a brand-new message is admitted.
  let floodState = dBlocked.state;
  for (let idx = 0; idx < 65; idx += 1) {
    const ts = new Date(Date.parse("2026-12-05T10:00:21Z") + idx * 1000).toISOString();
    const res = guard({
      state: floodState,
      sender_kind: "bot",
      message_id: `om_flood_${idx}`,
      recipient_key: "r_steward",
      now: ts,
      event_at: ts,
    });
    assert.equal(res.allowed, false);
    floodState = res.state;
  }
  const evictedReplay = guard({
    state: floodState,
    sender_kind: "bot",
    message_id: "om_c",
    recipient_key: "r_steward",
    now: "2026-12-05T10:20:00Z",
    event_at: "2026-12-05T10:00:10Z",
  });
  assert.equal(evictedReplay.allowed, false);
  assert.equal(evictedReplay.reason, "bot_loop_cooldown");

  const postEvictionFresh = guard({
    state: floodState,
    sender_kind: "bot",
    message_id: "om_post_eviction_fresh",
    recipient_key: "r_steward",
    now: "2026-12-05T10:20:05Z",
    event_at: "2026-12-05T10:20:05Z",
  });
  assert.equal(postEvictionFresh.allowed, true);
  assert.equal(postEvictionFresh.consecutive_bot_hops, 1);
});

test("bot loop guard decays stale streaks, handles backward skew monotonically, and validates cross-field invariants", () => {
  // First human message records durable dedup state.
  const firstHuman = guard({
    state: null,
    sender_kind: "human",
    message_id: "om_human_only",
    now: "2026-12-05T10:00:00Z",
  });
  assert.equal(firstHuman.allowed, true);
  assert.equal(firstHuman.mutated, true);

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

  // Backward clock skew clamps monotonically and keeps the active streak instead of bypassing.
  const backwardSkew = guard({
    state: first.state,
    sender_kind: "bot",
    message_id: "om_skew",
    now: "2026-12-05T09:59:55Z",
    max_bot_hops: 1,
  });
  assert.equal(backwardSkew.allowed, false);
  assert.equal(backwardSkew.reason, "bot_loop_hop_limit");
  assert.equal((backwardSkew.state as {last_observed_at: string}).last_observed_at, "2026-12-05T10:00:00.000Z");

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

  // Malformed timestamps, policy bounds, or inconsistent persisted state fail closed.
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
        consecutive_bot_hops: 2,
        last_bot_hop_at: null,
        cooldown_until: null,
        counted_message_ids: [],
        last_human_at: null,
      },
      sender_kind: "bot",
      message_id: "om_1",
      now: "2026-12-05T10:00:00Z",
    },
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
