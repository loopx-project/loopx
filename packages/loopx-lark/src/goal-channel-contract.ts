/**
 * Canonical Lark Goal Channel delivery route validation and binding digest.
 * Migrated from Python `loopx/extensions/lark/goal_channel_delivery_contract.py`.
 */

import { createHash } from "node:crypto";
import { LARK_APP_ID_RE, LARK_CHAT_ID_PATTERN } from "./identities.ts";

const GOAL_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$/;
const LARK_PROFILE_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$/;

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function valueError(msg: string): Error {
  const err = new Error(msg);
  err.name = "ValueError";
  return err;
}

function canonicalJson(value: unknown): string {
  if (Array.isArray(value)) {
    return "[" + value.map((v) => canonicalJson(v)).join(",") + "]";
  }
  if (isPlainRecord(value)) {
    const keys = Object.keys(value).sort();
    return "{" + keys.map((k) => `${JSON.stringify(k)}:${canonicalJson(value[k])}`).join(",") + "}";
  }
  return JSON.stringify(value);
}

export function validateGoalIdForChannel(goalId: unknown): string {
  const safeGoalId = String(goalId ?? "").trim();
  if (!GOAL_ID_RE.test(safeGoalId)) {
    throw valueError("goal_id must be a stable LoopX Goal id");
  }
  return safeGoalId;
}

export function validateGoalChannelBindingRoute(
  goalId: unknown,
  binding: unknown,
): {
  goal_id: string;
  chat_id: string;
  sender_profile: string;
  sender_identity: string;
  bot_app_id: string;
  bot_display_name: string;
  cli_bin: string;
} {
  const safeGoalId = validateGoalIdForChannel(goalId);
  if (!isPlainRecord(binding)) {
    throw valueError("Goal Channel delivery requires the enabled Lark Goal Channel binding");
  }
  const channel = binding.channel;
  const identity = binding.identity;
  if (
    binding.goal_id !== safeGoalId ||
    binding.provider !== "lark" ||
    binding.enabled !== true ||
    !isPlainRecord(channel) ||
    !isPlainRecord(identity)
  ) {
    throw valueError("Goal Channel delivery requires the enabled Lark Goal Channel binding");
  }
  const chatId = String(channel.chat_id ?? "").trim();
  const senderProfile = String(identity.sender_profile ?? "").trim();
  const senderIdentity = String(identity.sender_identity ?? "").trim();
  const botAppId = String(identity.bot_app_id ?? "").trim();
  const botDisplayName = String(identity.bot_display_name ?? "").trim();
  const cliBin = String(identity.cli_bin ?? "lark-cli").trim();
  if (
    identity.mode !== "project_bot" ||
    senderIdentity !== "bot" ||
    !LARK_CHAT_ID_PATTERN.test(chatId) ||
    !LARK_PROFILE_RE.test(senderProfile) ||
    senderProfile.toLowerCase() === "default" ||
    !LARK_APP_ID_RE.test(botAppId) ||
    !botDisplayName ||
    !cliBin
  ) {
    throw valueError("Goal Channel delivery requires a complete project_bot Goal Channel identity");
  }
  return {
    goal_id: safeGoalId,
    chat_id: chatId,
    sender_profile: senderProfile,
    sender_identity: senderIdentity,
    bot_app_id: botAppId,
    bot_display_name: botDisplayName,
    cli_bin: cliBin,
  };
}

export function goalChannelBindingDigest(binding: Record<string, unknown>): string {
  return "sha256:" + createHash("sha256").update(canonicalJson(binding), "utf8").digest("hex");
}

export function goalChannelContractRpcDispatch(payload: Record<string, unknown>): unknown {
  const op = String(payload.op ?? "");
  switch (op) {
    case "validate_goal_id":
      return validateGoalIdForChannel(payload.goalId);
    case "validate_route":
      return validateGoalChannelBindingRoute(payload.goalId, payload.binding);
    case "binding_digest":
      return goalChannelBindingDigest(isPlainRecord(payload.binding) ? payload.binding : {});
    default:
      throw valueError(`unsupported goal_channel_contract operation: ${op}`);
  }
}
