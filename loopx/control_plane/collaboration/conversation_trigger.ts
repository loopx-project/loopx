/** Admission from provider-verified addressing evidence. Capture alone never
 * grants a turn; cross-bot loop bounds preserve single-hop worker→steward
 * mentions while breaking rapid multi-hop bot-to-bot ping-pong bursts. */
import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {parseIsoTimestamp} from "../runtime_timestamp.ts";

export const BOT_LOOP_GUARD_SCHEMA_VERSION = "loopx_conversation_bot_loop_guard_v0";
export const DEFAULT_MAX_BOT_HOPS = 2;
export const DEFAULT_BOT_HOP_WINDOW_SECONDS = 300;
export const DEFAULT_BOT_COOLDOWN_SECONDS = 300;
const MAX_BOT_HOPS_LIMIT = 10;
const MAX_WINDOW_OR_COOLDOWN_SECONDS = 3600;
const MAX_COUNTED_MESSAGE_IDS = 16;
const MAX_DECISION_HISTORY = 64;
const MAX_HUMAN_RESET_IDS = 64;
const EXPLICIT_ISO_TIME_AND_OFFSET =
  /[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|z|[+-]\d{2}(?::?\d{2})?)$/u;

type BotLoopDisposition = "admitted" | "bot_loop_hop_limit" | "bot_loop_cooldown";

type BotLoopDecisionEntry = {
  key: string;
  disposition: BotLoopDisposition;
  decided_at: string;
  event_at?: string | null;
};

type BotLoopGuardState = {
  schema_version: string;
  consecutive_bot_hops: number;
  last_bot_hop_at: string | null;
  last_bot_hop_event_at: string | null;
  evicted_rejected_event_at: string | null;
  cooldown_until: string | null;
  counted_message_ids: string[];
  decisions: BotLoopDecisionEntry[];
  processed_human_reset_ids: string[];
  last_human_at: string | null;
  last_human_event_at: string | null;
  last_observed_at: string | null;
};

type NormalizedState = {
  state: BotLoopGuardState;
  lastBotHopMs: number | null;
  lastBotHopEventMs: number | null;
  evictedRejectedEventMs: number | null;
  cooldownUntilMs: number | null;
  lastHumanEventMs: number | null;
  lastObservedMs: number | null;
};

function requireIsoTimestampMs(value: unknown, label: string): {iso: string; ms: number} {
  if (typeof value !== "string" || !EXPLICIT_ISO_TIME_AND_OFFSET.test(value.trim())) {
    throw new EffectRuntimeRequestError(`${label} must be an ISO-8601 timestamp with timezone`);
  }
  const parsed = parseIsoTimestamp(value);
  if (parsed === null) {
    throw new EffectRuntimeRequestError(`${label} must be a valid ISO-8601 timestamp`);
  }
  return {iso: parsed.toISOString(), ms: parsed.valueOf()};
}

function optionalIsoTimestampMs(value: unknown, label: string): {iso: string; ms: number} | null {
  if (value === null || value === undefined) return null;
  return requireIsoTimestampMs(value, label);
}

function requireBoundedInt(
  value: unknown,
  fallback: number,
  min: number,
  max: number,
  label: string,
): number {
  if (value === undefined || value === null) return fallback;
  if (typeof value !== "number" || !Number.isInteger(value) || value < min || value > max) {
    throw new EffectRuntimeRequestError(`${label} must be an integer between ${min} and ${max}`);
  }
  return value;
}

function normalizeIdList(raw: unknown, maxLen: number, label: string): string[] {
  if (raw === undefined || raw === null) return [];
  if (!Array.isArray(raw) || raw.length > maxLen) {
    throw new EffectRuntimeRequestError(`bot loop guard ${label} is invalid`);
  }
  const out: string[] = [];
  for (const item of raw) {
    if (typeof item !== "string" || !item.trim() || item.length > 260) {
      throw new EffectRuntimeRequestError(`bot loop guard ${label} entry is invalid`);
    }
    if (!out.includes(item)) out.push(item);
  }
  return out;
}

function normalizeDecisions(raw: unknown): BotLoopDecisionEntry[] {
  if (raw === undefined || raw === null) return [];
  if (!Array.isArray(raw) || raw.length > MAX_DECISION_HISTORY) {
    throw new EffectRuntimeRequestError("bot loop guard decisions is invalid");
  }
  const out: BotLoopDecisionEntry[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    if (typeof item !== "object" || item === null || Array.isArray(item)) {
      throw new EffectRuntimeRequestError("bot loop guard decisions entry must be an object");
    }
    const row = item as JsonObject;
    const key = typeof row.key === "string" ? row.key.trim() : "";
    const disposition = row.disposition;
    if (
      !key
      || key.length > 260
      || (disposition !== "admitted"
        && disposition !== "bot_loop_hop_limit"
        && disposition !== "bot_loop_cooldown")
    ) {
      throw new EffectRuntimeRequestError("bot loop guard decisions entry is invalid");
    }
    const decidedAt = requireIsoTimestampMs(row.decided_at, "decisions.decided_at");
    const entryEventAt = optionalIsoTimestampMs(row.event_at, "decisions.event_at");
    if (!seen.has(key)) {
      seen.add(key);
      out.push({
        key,
        disposition,
        decided_at: decidedAt.iso,
        ...(entryEventAt !== null ? {event_at: entryEventAt.iso} : {}),
      });
    }
  }
  return out;
}

function normalizeBotLoopGuardState(raw: unknown): NormalizedState {
  if (raw === null || raw === undefined) {
    return {
      state: {
        schema_version: BOT_LOOP_GUARD_SCHEMA_VERSION,
        consecutive_bot_hops: 0,
        last_bot_hop_at: null,
        last_bot_hop_event_at: null,
        evicted_rejected_event_at: null,
        cooldown_until: null,
        counted_message_ids: [],
        decisions: [],
        processed_human_reset_ids: [],
        last_human_at: null,
        last_human_event_at: null,
        last_observed_at: null,
      },
      lastBotHopMs: null,
      lastBotHopEventMs: null,
      evictedRejectedEventMs: null,
      cooldownUntilMs: null,
      lastHumanEventMs: null,
      lastObservedMs: null,
    };
  }
  if (typeof raw !== "object" || Array.isArray(raw)) {
    throw new EffectRuntimeRequestError("bot loop guard state must be an object");
  }
  const obj = raw as JsonObject;
  if (obj.schema_version !== BOT_LOOP_GUARD_SCHEMA_VERSION) {
    throw new EffectRuntimeRequestError("unsupported bot loop guard state schema_version");
  }
  const hops = obj.consecutive_bot_hops;
  if (typeof hops !== "number" || !Number.isInteger(hops) || hops < 0 || hops > MAX_BOT_HOPS_LIMIT) {
    throw new EffectRuntimeRequestError("bot loop guard consecutive_bot_hops is invalid");
  }
  const lastBotHop = optionalIsoTimestampMs(obj.last_bot_hop_at, "last_bot_hop_at");
  if (hops > 0 && lastBotHop === null) {
    throw new EffectRuntimeRequestError("bot loop guard consecutive_bot_hops requires last_bot_hop_at");
  }
  const lastBotHopEvent = optionalIsoTimestampMs(obj.last_bot_hop_event_at, "last_bot_hop_event_at");
  const evictedRejectedEvent = optionalIsoTimestampMs(
    obj.evicted_rejected_event_at, "evicted_rejected_event_at",
  );
  const cooldownUntil = optionalIsoTimestampMs(obj.cooldown_until, "cooldown_until");
  const lastHuman = optionalIsoTimestampMs(obj.last_human_at, "last_human_at");
  const lastHumanEvent = optionalIsoTimestampMs(obj.last_human_event_at, "last_human_event_at");
  const lastObserved = optionalIsoTimestampMs(obj.last_observed_at, "last_observed_at");
  if (!Array.isArray(obj.counted_message_ids)) {
    throw new EffectRuntimeRequestError("bot loop guard counted_message_ids is invalid");
  }
  const countedIds = normalizeIdList(
    obj.counted_message_ids, MAX_COUNTED_MESSAGE_IDS, "counted_message_ids",
  );
  const decisions = normalizeDecisions(obj.decisions);
  const humanResetIds = normalizeIdList(
    obj.processed_human_reset_ids, MAX_HUMAN_RESET_IDS, "processed_human_reset_ids",
  );
  return {
    state: {
      schema_version: BOT_LOOP_GUARD_SCHEMA_VERSION,
      consecutive_bot_hops: hops,
      last_bot_hop_at: lastBotHop?.iso ?? null,
      last_bot_hop_event_at: lastBotHopEvent?.iso ?? null,
      evicted_rejected_event_at: evictedRejectedEvent?.iso ?? null,
      cooldown_until: cooldownUntil?.iso ?? null,
      counted_message_ids: countedIds,
      decisions,
      processed_human_reset_ids: humanResetIds,
      last_human_at: lastHuman?.iso ?? null,
      last_human_event_at: lastHumanEvent?.iso ?? null,
      last_observed_at: lastObserved?.iso ?? null,
    },
    lastBotHopMs: lastBotHop?.ms ?? null,
    lastBotHopEventMs: lastBotHopEvent?.ms ?? null,
    evictedRejectedEventMs: evictedRejectedEvent?.ms ?? null,
    cooldownUntilMs: cooldownUntil?.ms ?? null,
    lastHumanEventMs: lastHumanEvent?.ms ?? null,
    lastObservedMs: lastObserved?.ms ?? null,
  };
}

function appendDecision(
  decisions: BotLoopDecisionEntry[],
  entry: BotLoopDecisionEntry,
  existingEvictedIso: string | null,
  existingEvictedMs: number | null,
): {decisions: BotLoopDecisionEntry[]; evictedRejectedEventAt: string | null} {
  const filtered = decisions.filter(item => item.key !== entry.key);
  const combined = [...filtered, entry];
  let evictedIso = existingEvictedIso;
  let evictedMs = existingEvictedMs;
  if (combined.length > MAX_DECISION_HISTORY) {
    const overflow = combined.slice(0, combined.length - MAX_DECISION_HISTORY);
    for (const evicted of overflow) {
      if (evicted.disposition !== "admitted" && evicted.event_at) {
        const parsed = parseIsoTimestamp(evicted.event_at);
        if (parsed !== null) {
          const ms = parsed.valueOf();
          if (evictedMs === null || ms >= evictedMs) {
            evictedIso = parsed.toISOString();
            evictedMs = ms;
          }
        }
      }
    }
  }
  return {
    decisions: combined.slice(-MAX_DECISION_HISTORY),
    evictedRejectedEventAt: evictedIso,
  };
}

function maxTimestampIso(
  existingIso: string | null,
  existingMs: number | null,
  candidate: {iso: string; ms: number} | null,
): string | null {
  if (candidate === null) return existingIso;
  if (existingMs === null || candidate.ms >= existingMs) return candidate.iso;
  return existingIso;
}

export function resolveConversationTrigger(input: JsonObject): JsonObject {
  const mode = input.mode ?? "addressed";
  if (mode !== "addressed" && mode !== "human_messages") {
    throw new EffectRuntimeRequestError("conversation trigger must be addressed or human_messages");
  }
  let reason = "not_addressed";
  let authorized = false;
  if (input.historical === true) reason = "historical_context_only";
  else if (input.self_message === true) reason = "self_message";
  else if (mode === "human_messages" && input.bot_message === true) reason = "bot_message";
  else if (
    input.co_addressed_worker === true
    && (input.addressed === true || (mode === "human_messages" && input.human === true))
  ) reason = "worker_co_addressed";
  else if (
    input.bot_message === true
    && input.addressed === true
    && input.bot_loop_cooldown_active === true
  ) reason = "bot_loop_cooldown";
  else if (
    input.bot_message === true
    && input.addressed === true
    && input.bot_loop_hop_limit_reached === true
  ) reason = "bot_loop_hop_limit";
  else if (input.addressed === true) {
    authorized = true;
    reason = "addressed";
  } else if (mode === "human_messages" && input.human === true) {
    authorized = true;
    reason = "configured_human_message";
  } else if (mode === "human_messages") reason = "human_identity_unverified";
  return {mode, authorized, reason};
}

/** Pure state transition for per-conversation fast-burst cross-bot hop and
 * cooldown guards.
 *
 * Provider adapters own private state persistence and locking; this function
 * owns eligibility, durable per-recipient admission/rejection replay stability,
 * window decay, cooldown activation, monotonic time watermarks, and
 * deduplicated verified human reset rules.
 */
export function evaluateConversationBotLoopGuard(input: JsonObject): JsonObject {
  const senderKind = input.sender_kind;
  if (senderKind !== "bot" && senderKind !== "human" && senderKind !== "other") {
    throw new EffectRuntimeRequestError("bot loop guard sender_kind must be bot, human, or other");
  }
  const messageId = typeof input.message_id === "string" ? input.message_id.trim() : "";
  if (!messageId || messageId.length > 200) {
    throw new EffectRuntimeRequestError("bot loop guard message_id must be a bounded non-empty string");
  }
  const recipientKey =
    input.recipient_key === undefined || input.recipient_key === null
      ? ""
      : typeof input.recipient_key === "string"
        ? input.recipient_key.trim()
        : (() => {
            throw new EffectRuntimeRequestError("bot loop guard recipient_key must be a string");
          })();
  if (recipientKey.length > 50) {
    throw new EffectRuntimeRequestError("bot loop guard recipient_key exceeds length limit");
  }
  const decisionKey = recipientKey ? `${recipientKey}:${messageId}` : messageId;
  const now = requireIsoTimestampMs(input.now, "now");
  const eventAt = optionalIsoTimestampMs(input.event_at, "event_at");
  const maxBotHops = requireBoundedInt(
    input.max_bot_hops, DEFAULT_MAX_BOT_HOPS, 1, MAX_BOT_HOPS_LIMIT, "max_bot_hops",
  );
  const hopWindowSeconds = requireBoundedInt(
    input.hop_window_seconds,
    DEFAULT_BOT_HOP_WINDOW_SECONDS,
    1,
    MAX_WINDOW_OR_COOLDOWN_SECONDS,
    "hop_window_seconds",
  );
  const cooldownSeconds = requireBoundedInt(
    input.cooldown_seconds,
    DEFAULT_BOT_COOLDOWN_SECONDS,
    1,
    MAX_WINDOW_OR_COOLDOWN_SECONDS,
    "cooldown_seconds",
  );
  const {
    state,
    lastBotHopMs,
    lastBotHopEventMs,
    evictedRejectedEventMs,
    cooldownUntilMs,
    lastHumanEventMs,
    lastObservedMs,
  } = normalizeBotLoopGuardState(input.state);

  if (input.historical === true) {
    return {
      allowed: false,
      reason: "historical_context_only",
      bot_loop_hop_limit_reached: false,
      bot_loop_cooldown_active: false,
      consecutive_bot_hops: state.consecutive_bot_hops,
      mutated: false,
      state,
    };
  }

  // Never let a slightly skewed clock move persisted timestamps backward.
  const effectiveNowMs = lastObservedMs !== null ? Math.max(now.ms, lastObservedMs) : now.ms;
  const effectiveNowIso = new Date(effectiveNowMs).toISOString();

  if (senderKind === "human") {
    if (state.processed_human_reset_ids.includes(messageId)) {
      return {
        allowed: true,
        reason: "human_reset_replayed",
        bot_loop_hop_limit_reached: false,
        bot_loop_cooldown_active: false,
        consecutive_bot_hops: state.consecutive_bot_hops,
        mutated: false,
        state,
      };
    }
    const olderThanLatestBotEvent =
      eventAt !== null && lastBotHopEventMs !== null && eventAt.ms <= lastBotHopEventMs;
    const olderThanLatestHumanEvent =
      eventAt !== null && lastHumanEventMs !== null && eventAt.ms < lastHumanEventMs;
    if (olderThanLatestBotEvent || olderThanLatestHumanEvent) {
      return {
        allowed: true,
        reason: "stale_human_event",
        bot_loop_hop_limit_reached: false,
        bot_loop_cooldown_active: false,
        consecutive_bot_hops: state.consecutive_bot_hops,
        mutated: false,
        state,
      };
    }
    const nextResetIds = [...state.processed_human_reset_ids, messageId].slice(
      -MAX_HUMAN_RESET_IDS,
    );
    const nextState: BotLoopGuardState = {
      schema_version: BOT_LOOP_GUARD_SCHEMA_VERSION,
      consecutive_bot_hops: 0,
      last_bot_hop_at: state.last_bot_hop_at,
      last_bot_hop_event_at: state.last_bot_hop_event_at,
      evicted_rejected_event_at: state.evicted_rejected_event_at,
      cooldown_until: null,
      // Keep durable per-recipient bot decisions so previously rejected/admitted
      // bot messages keep stable dispositions even after a human reset.
      counted_message_ids: state.counted_message_ids,
      decisions: state.decisions,
      processed_human_reset_ids: nextResetIds,
      last_human_at: effectiveNowIso,
      last_human_event_at: maxTimestampIso(state.last_human_event_at, lastHumanEventMs, eventAt),
      last_observed_at: effectiveNowIso,
    };
    return {
      allowed: true,
      reason: "human_reset",
      bot_loop_hop_limit_reached: false,
      bot_loop_cooldown_active: false,
      consecutive_bot_hops: 0,
      mutated: true,
      state: nextState,
    };
  }

  if (senderKind === "other") {
    return {
      allowed: true,
      reason: "non_bot_passthrough",
      bot_loop_hop_limit_reached: false,
      bot_loop_cooldown_active: false,
      consecutive_bot_hops: state.consecutive_bot_hops,
      mutated: false,
      state,
    };
  }

  // senderKind === "bot": replay of any previously decided message for this
  // receiving binding is strictly stable (both admissions and rejections).
  const priorDecision = state.decisions.find(item => item.key === decisionKey);
  if (priorDecision !== undefined) {
    if (priorDecision.disposition === "admitted") {
      return {
        allowed: true,
        reason: "replayed_admitted_hop",
        bot_loop_hop_limit_reached: false,
        bot_loop_cooldown_active: false,
        consecutive_bot_hops: state.consecutive_bot_hops,
        mutated: false,
        state,
      };
    }
    return {
      allowed: false,
      reason: priorDecision.disposition,
      bot_loop_hop_limit_reached: priorDecision.disposition === "bot_loop_hop_limit",
      bot_loop_cooldown_active: priorDecision.disposition === "bot_loop_cooldown",
      consecutive_bot_hops: state.consecutive_bot_hops,
      mutated: false,
      state,
    };
  }
  if (state.decisions.length === 0 && state.counted_message_ids.includes(decisionKey)) {
    return {
      allowed: true,
      reason: "replayed_admitted_hop",
      bot_loop_hop_limit_reached: false,
      bot_loop_cooldown_active: false,
      consecutive_bot_hops: state.consecutive_bot_hops,
      mutated: false,
      state,
    };
  }
  if (
    eventAt !== null
    && evictedRejectedEventMs !== null
    && eventAt.ms <= evictedRejectedEventMs
  ) {
    return {
      allowed: false,
      reason: "bot_loop_cooldown",
      bot_loop_hop_limit_reached: false,
      bot_loop_cooldown_active: true,
      consecutive_bot_hops: state.consecutive_bot_hops,
      mutated: false,
      state,
    };
  }

  const nextBotEventAt = maxTimestampIso(state.last_bot_hop_event_at, lastBotHopEventMs, eventAt);

  if (cooldownUntilMs !== null && effectiveNowMs < cooldownUntilMs) {
    const appended = appendDecision(
      state.decisions,
      {
        key: decisionKey,
        disposition: "bot_loop_cooldown",
        decided_at: effectiveNowIso,
        ...(eventAt !== null ? {event_at: eventAt.iso} : {}),
      },
      state.evicted_rejected_event_at,
      evictedRejectedEventMs,
    );
    const nextState: BotLoopGuardState = {
      ...state,
      last_bot_hop_event_at: nextBotEventAt,
      evicted_rejected_event_at: appended.evictedRejectedEventAt,
      decisions: appended.decisions,
      last_observed_at: effectiveNowIso,
    };
    return {
      allowed: false,
      reason: "bot_loop_cooldown",
      bot_loop_hop_limit_reached: false,
      bot_loop_cooldown_active: true,
      consecutive_bot_hops: state.consecutive_bot_hops,
      mutated: true,
      state: nextState,
    };
  }

  const cooldownExpired = cooldownUntilMs !== null && effectiveNowMs >= cooldownUntilMs;
  const windowExpired =
    lastBotHopMs === null || (effectiveNowMs - lastBotHopMs) > hopWindowSeconds * 1000;
  const effectiveHops = cooldownExpired || windowExpired ? 0 : state.consecutive_bot_hops;

  if (effectiveHops >= maxBotHops) {
    const cooldownUntil = new Date(effectiveNowMs + cooldownSeconds * 1000).toISOString();
    const appended = appendDecision(
      state.decisions,
      {
        key: decisionKey,
        disposition: "bot_loop_hop_limit",
        decided_at: effectiveNowIso,
        ...(eventAt !== null ? {event_at: eventAt.iso} : {}),
      },
      state.evicted_rejected_event_at,
      evictedRejectedEventMs,
    );
    const nextState: BotLoopGuardState = {
      ...state,
      consecutive_bot_hops: effectiveHops,
      last_bot_hop_event_at: nextBotEventAt,
      evicted_rejected_event_at: appended.evictedRejectedEventAt,
      cooldown_until: cooldownUntil,
      decisions: appended.decisions,
      last_observed_at: effectiveNowIso,
    };
    return {
      allowed: false,
      reason: "bot_loop_hop_limit",
      bot_loop_hop_limit_reached: true,
      bot_loop_cooldown_active: false,
      consecutive_bot_hops: effectiveHops,
      mutated: true,
      state: nextState,
    };
  }

  const nextHops = effectiveHops + 1;
  const nextIds = [...state.counted_message_ids.filter(id => id !== decisionKey), decisionKey]
    .slice(-MAX_COUNTED_MESSAGE_IDS);
  const appended = appendDecision(
    state.decisions,
    {
      key: decisionKey,
      disposition: "admitted",
      decided_at: effectiveNowIso,
      ...(eventAt !== null ? {event_at: eventAt.iso} : {}),
    },
    state.evicted_rejected_event_at,
    evictedRejectedEventMs,
  );
  const nextState: BotLoopGuardState = {
    schema_version: BOT_LOOP_GUARD_SCHEMA_VERSION,
    consecutive_bot_hops: nextHops,
    last_bot_hop_at: effectiveNowIso,
    last_bot_hop_event_at: nextBotEventAt,
    evicted_rejected_event_at: appended.evictedRejectedEventAt,
    cooldown_until: null,
    counted_message_ids: nextIds,
    decisions: appended.decisions,
    processed_human_reset_ids: state.processed_human_reset_ids,
    last_human_at: state.last_human_at,
    last_human_event_at: state.last_human_event_at,
    last_observed_at: effectiveNowIso,
  };
  return {
    allowed: true,
    reason: "bot_hop_admitted",
    bot_loop_hop_limit_reached: false,
    bot_loop_cooldown_active: false,
    consecutive_bot_hops: nextHops,
    mutated: true,
    state: nextState,
  };
}
