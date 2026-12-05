/** Admission from provider-verified addressing evidence. Capture alone never
 * grants a turn; cross-bot loop bounds preserve single-hop worker→steward
 * mentions while breaking unbounded bot-to-bot ping-pong loops. */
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
const EXPLICIT_ISO_TIME_AND_OFFSET =
  /[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|z|[+-]\d{2}(?::?\d{2})?)$/u;

type BotLoopGuardState = {
  schema_version: string;
  consecutive_bot_hops: number;
  last_bot_hop_at: string | null;
  cooldown_until: string | null;
  counted_message_ids: string[];
  last_human_at: string | null;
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

function normalizeBotLoopGuardState(raw: unknown): {
  state: BotLoopGuardState;
  lastBotHopMs: number | null;
  cooldownUntilMs: number | null;
} {
  if (raw === null || raw === undefined) {
    return {
      state: {
        schema_version: BOT_LOOP_GUARD_SCHEMA_VERSION,
        consecutive_bot_hops: 0,
        last_bot_hop_at: null,
        cooldown_until: null,
        counted_message_ids: [],
        last_human_at: null,
      },
      lastBotHopMs: null,
      cooldownUntilMs: null,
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
  const cooldownUntil = optionalIsoTimestampMs(obj.cooldown_until, "cooldown_until");
  const lastHuman = optionalIsoTimestampMs(obj.last_human_at, "last_human_at");
  const rawIds = obj.counted_message_ids;
  if (!Array.isArray(rawIds) || rawIds.length > MAX_COUNTED_MESSAGE_IDS) {
    throw new EffectRuntimeRequestError("bot loop guard counted_message_ids is invalid");
  }
  const countedIds: string[] = [];
  for (const item of rawIds) {
    if (typeof item !== "string" || !item.trim() || item.length > 200) {
      throw new EffectRuntimeRequestError("bot loop guard counted_message_ids entry is invalid");
    }
    if (!countedIds.includes(item)) countedIds.push(item);
  }
  return {
    state: {
      schema_version: BOT_LOOP_GUARD_SCHEMA_VERSION,
      consecutive_bot_hops: hops,
      last_bot_hop_at: lastBotHop?.iso ?? null,
      cooldown_until: cooldownUntil?.iso ?? null,
      counted_message_ids: countedIds,
      last_human_at: lastHuman?.iso ?? null,
    },
    lastBotHopMs: lastBotHop?.ms ?? null,
    cooldownUntilMs: cooldownUntil?.ms ?? null,
  };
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

/** Pure state transition for per-conversation cross-bot hop and cooldown guards.
 *
 * Provider adapters own private state persistence and locking; this function
 * owns eligibility, idempotent replay, window decay, cooldown activation, and
 * verified human reset rules.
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
  const now = requireIsoTimestampMs(input.now, "now");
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
  const {state, lastBotHopMs, cooldownUntilMs} = normalizeBotLoopGuardState(input.state);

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

  if (senderKind === "human") {
    const hadActivity =
      state.consecutive_bot_hops > 0
      || state.cooldown_until !== null
      || state.counted_message_ids.length > 0;
    const nextState: BotLoopGuardState = {
      schema_version: BOT_LOOP_GUARD_SCHEMA_VERSION,
      consecutive_bot_hops: 0,
      last_bot_hop_at: state.last_bot_hop_at,
      cooldown_until: null,
      counted_message_ids: [],
      last_human_at: now.iso,
    };
    return {
      allowed: true,
      reason: "human_reset",
      bot_loop_hop_limit_reached: false,
      bot_loop_cooldown_active: false,
      consecutive_bot_hops: 0,
      mutated: input.state !== null && input.state !== undefined && hadActivity,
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

  // senderKind === "bot": replay of an already-admitted message is idempotent.
  if (state.counted_message_ids.includes(messageId)) {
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

  if (cooldownUntilMs !== null && now.ms < cooldownUntilMs) {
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

  const cooldownExpired = cooldownUntilMs !== null && now.ms >= cooldownUntilMs;
  const windowExpired =
    lastBotHopMs === null || (now.ms - lastBotHopMs) > hopWindowSeconds * 1000;
  const effectiveHops = cooldownExpired || windowExpired ? 0 : state.consecutive_bot_hops;

  if (effectiveHops >= maxBotHops) {
    const cooldownUntil = new Date(now.ms + cooldownSeconds * 1000).toISOString();
    const nextState: BotLoopGuardState = {
      schema_version: BOT_LOOP_GUARD_SCHEMA_VERSION,
      consecutive_bot_hops: effectiveHops,
      last_bot_hop_at: state.last_bot_hop_at,
      cooldown_until: cooldownUntil,
      counted_message_ids: state.counted_message_ids,
      last_human_at: state.last_human_at,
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
  const nextIds = [...state.counted_message_ids, messageId].slice(-MAX_COUNTED_MESSAGE_IDS);
  const nextState: BotLoopGuardState = {
    schema_version: BOT_LOOP_GUARD_SCHEMA_VERSION,
    consecutive_bot_hops: nextHops,
    last_bot_hop_at: now.iso,
    cooldown_until: null,
    counted_message_ids: nextIds,
    last_human_at: state.last_human_at,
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
