/**
 * TypeScript single-authority policy for typed blocked-transition notices
 * (`blocked_transition_notice_v0`, Refs #4381).
 *
 * Python owns public-safety text compaction (`public_safe_compact_text`); this
 * module owns blocker identity hashing, responsible-party classification,
 * recovery-condition descriptions, impact & next-action synthesis, canonical
 * SHA-256 `blocker_revision` digesting, owner-reason rendering, and O(1) batch
 * collection/reconciliation across Goal Todo lanes.
 */

import { createHash } from "node:crypto";

import { canonicalAuthorityJson } from "../coordination/authority_store_codec.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  requireJsonObject,
  requireStringLiteral,
  type JsonObject,
} from "../runtime_decode.ts";
import { readResume } from "../todos/read_codec.ts";

export const BLOCKED_TRANSITION_NOTICE_POLICY_REQUEST_SCHEMA =
  "blocked_transition_notice_policy_request_v0";
export const BLOCKED_TRANSITION_NOTICE_POLICY_RESULT_SCHEMA =
  "blocked_transition_notice_policy_result_v0";

export const BLOCKED_TRANSITION_NOTICE_SCHEMA_VERSION =
  "blocked_transition_notice_v0";
export const BLOCKED_TRANSITION_NOTICE_KIND = "blocked_transition_notice";
export const NOTICE_DELIVERY_PENDING = "pending";

export const RESPONSIBLE_AGENT = "agent";
export const RESPONSIBLE_OWNER = "owner";
export const RESPONSIBLE_EXTERNAL = "external_dependency";

const POLICY_OPERATIONS = [
  "build",
  "collect",
  "render_owner_reason",
  "render_fallback_reason",
] as const;

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asString(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function canonicalSha256(payload: JsonObject): string {
  const encoded = JSON.stringify(canonicalAuthorityJson(payload));
  return `sha256:${createHash("sha256").update(encoded, "utf8").digest("hex")}`;
}

export function blockedTransitionNoticeIdentity(
  todoId: string,
  text: string,
): string | null {
  if (todoId) {
    return `todo:${todoId}`;
  }
  if (!text) {
    return null;
  }
  const digest = createHash("sha256")
    .update(text, "utf8")
    .digest("hex")
    .slice(0, 16);
  return `text:${digest}`;
}

function resumeKindOf(resumeWhen: string | null): string | null {
  if (!resumeWhen) return null;
  const idx = resumeWhen.indexOf(":");
  const prefix = idx >= 0 ? resumeWhen.slice(0, idx) : resumeWhen;
  return prefix || null;
}

function resumeTargetOf(resumeWhen: string | null): string {
  if (!resumeWhen) return "";
  const idx = resumeWhen.indexOf(":");
  return idx >= 0 ? resumeWhen.slice(idx + 1) : "";
}

function recoveryDescription(
  kind: string | null,
  resumeWhen: string | null,
  cause: string,
): string {
  const target = resumeTargetOf(resumeWhen);
  if (kind === "todo_done") {
    return `todo ${target || "unknown"} must reach done`;
  }
  if (kind === "pr_merged") {
    return `pull request ${target || "unknown"} must merge`;
  }
  if (kind === "capacity_available") {
    return "a runtime with the required capability must become available";
  }
  if (kind === "monitor_changed") {
    return `monitor ${target || "unknown"} must report a material change`;
  }
  if (kind === "resume_at") {
    return `the scheduled resume time ${target || "unknown"} must arrive`;
  }
  return `the recorded blocker must clear: ${cause}`;
}

function resolveResponsibleParty(
  role: string,
  taskClass: string,
  resumeKind: string | null,
): string {
  const loweredClass = taskClass.toLowerCase();
  if (
    role === "user" ||
    loweredClass === "user_gate" ||
    loweredClass === "user_action"
  ) {
    return RESPONSIBLE_OWNER;
  }
  if (resumeKind === "pr_merged" || resumeKind === "capacity_available") {
    return RESPONSIBLE_EXTERNAL;
  }
  return RESPONSIBLE_AGENT;
}

function resolveNextAction(
  ownerMustAct: boolean,
  responsibleParty: string,
  recovery: string,
  fallbackText: string,
): string {
  if (ownerMustAct) {
    const question =
      responsibleParty === RESPONSIBLE_OWNER
        ? "Confirm whether to proceed or cancel this blocked step"
        : `Decide how to resolve this blocker: ${recovery}`;
    return `Ask the owner one concrete question — ${question}.`;
  }
  if (fallbackText) {
    return (
      "No owner action is required: the agent keeps the fallback " +
      `'${fallbackText}' moving and reports again if this blocker changes.`
    );
  }
  return (
    "No owner action is required: the agent keeps independent work moving " +
    "and reports again if this blocker changes."
  );
}

function pythonResumeReadyLabel(item: JsonObject): string {
  if (typeof item.resume_ready_label === "string" && item.resume_ready_label) {
    return item.resume_ready_label;
  }
  const value = item.resume_ready;
  if (value === null || value === undefined) return "none";
  if (typeof value === "boolean") return value ? "true" : "false";
  return String(value).toLowerCase();
}

function normalizedResumeWhen(item: JsonObject): string | null {
  if (Object.prototype.hasOwnProperty.call(item, "normalized_resume_when")) {
    return typeof item.normalized_resume_when === "string" &&
      item.normalized_resume_when.length > 0
      ? item.normalized_resume_when
      : null;
  }
  return readResume(item.resume_when);
}

export function buildBlockedTransitionNotice(
  item: JsonObject,
  selectedExecutableText = "",
  fallbackAssessed = true,
): JsonObject | null {
  const todoId = asString(item.todo_id);
  const text = asString(item.text);
  const identity = blockedTransitionNoticeIdentity(todoId, text);
  if (identity === null) {
    return null;
  }

  const status = asString(item.status) || "open";
  const resumeWhen = normalizedResumeWhen(item);
  const resumeReadyIsFalse = Object.prototype.hasOwnProperty.call(
    item,
    "resume_ready_is_false",
  )
    ? item.resume_ready_is_false === true
    : item.resume_ready === false;
  const resumePending = Boolean(resumeWhen && resumeReadyIsFalse);
  if (status !== "blocked" && !resumePending) {
    return null;
  }

  const reason = asString(item.reason);
  const resumeKind = resumeKindOf(resumeWhen);
  const cause =
    status === "blocked" && reason
      ? reason
      : resumePending
        ? `the todo waits on ${resumeWhen}`
        : "the todo is marked blocked without a recorded reason";

  const evidence: string[] = [`status=${status}`];
  if (reason) {
    evidence.push(`reason=${reason}`);
  }
  if (resumeWhen) {
    evidence.push(`resume_when=${resumeWhen}`);
    evidence.push(`resume_ready=${pythonResumeReadyLabel(item)}`);
  }
  const claimedBy = asString(item.claimed_by);
  if (claimedBy) {
    evidence.push(`claimed_by=${claimedBy}`);
  }

  const role = asString(item.role);
  const taskClass = asString(item.task_class);
  const responsibleParty = resolveResponsibleParty(role, taskClass, resumeKind);
  const ownerMustAct = responsibleParty === RESPONSIBLE_OWNER;
  const fallbackText = asString(selectedExecutableText);
  const recovery = recoveryDescription(resumeKind, resumeWhen, cause);
  let impact =
    `'${text}' will not advance until ${recovery}.` +
    (fallbackText
      ? ` The goal keeps moving on the lower-priority fallback '${fallbackText}'.`
      : " No executable fallback is selected, so no agent work advances.");
  if (!fallbackAssessed) {
    impact = `'${text}' waits for ${recovery}. Execution and fallback availability have not been assessed.`;
  }

  const supersededBy = asString(item.superseded_by) || null;
  const recoveryCondition: JsonObject = {
    kind: resumeKind ?? "status_blocked",
    satisfied: false,
    resume_when: resumeWhen,
    description: recovery,
  };
  let nextAction = resolveNextAction(
    ownerMustAct,
    responsibleParty,
    recovery,
    fallbackText,
  );
  if (!fallbackAssessed && !ownerMustAct) {
    nextAction =
      "No owner action is required by this blocker. The agent should assess " +
      "independent work while waiting for the recovery condition.";
  }

  const blockerRevision = canonicalSha256({
    blocker_identity: identity,
    cause,
    evidence,
    recovery_condition: recoveryCondition,
    responsible_party: responsibleParty,
    owner_must_act: ownerMustAct,
    superseded_by: supersededBy,
  });

  return {
    schema_version: BLOCKED_TRANSITION_NOTICE_SCHEMA_VERSION,
    kind: BLOCKED_TRANSITION_NOTICE_KIND,
    blocker_identity: identity,
    task: {
      todo_id: todoId || null,
      text,
      status,
      task_class: taskClass || null,
      priority: asString(item.priority) || null,
    },
    cause,
    evidence,
    impact,
    responsible_party: responsibleParty,
    recovery_condition: recoveryCondition,
    next_action: nextAction,
    owner_must_know: true,
    owner_must_act: ownerMustAct,
    superseded_by: supersededBy,
    delivery: {
      state: NOTICE_DELIVERY_PENDING,
      surface: null,
      delivered_at: null,
      readback_verified_at: null,
    },
    blocker_revision: blockerRevision,
  };
}

export function renderBlockedTransitionNoticeOwnerReason(
  notice: unknown,
): string | null {
  if (!isPlainObject(notice)) return null;
  const task = isPlainObject(notice.task) ? notice.task : null;
  const taskText =
    task && task.text !== null && task.text !== undefined
      ? String(task.text).trim()
      : "";
  const cause =
    notice.cause !== null && notice.cause !== undefined
      ? String(notice.cause).trim()
      : "";
  const impact =
    notice.impact !== null && notice.impact !== undefined
      ? String(notice.impact).trim()
      : "";
  const nextAction =
    notice.next_action !== null && notice.next_action !== undefined
      ? String(notice.next_action).trim()
      : "";
  const parts: string[] = [];
  const headline =
    taskText && cause ? `'${taskText}' is blocked: ${cause}.` : cause || null;
  if (headline) parts.push(headline);
  if (impact) parts.push(impact);
  if (nextAction) parts.push(nextAction);
  return parts.length > 0 ? parts.join(" ") : null;
}

export function renderBlockedPriorityFallbackOwnerReason(
  fallback: unknown,
): string | null {
  if (!isPlainObject(fallback)) return null;
  if (Array.isArray(fallback.blocked_transition_notices)) {
    const first = fallback.blocked_transition_notices.find(isPlainObject);
    if (first !== undefined) {
      const rendered = renderBlockedTransitionNoticeOwnerReason(first);
      if (rendered) return rendered;
    }
  }
  const prose =
    fallback.reason !== null && fallback.reason !== undefined
      ? String(fallback.reason).trim()
      : "";
  return prose || null;
}

function collectBlockedTransitionNotices(request: JsonObject): JsonObject {
  const notices = new Map<string, JsonObject>();
  if (Array.isArray(request.fallback_notices)) {
    for (const entry of request.fallback_notices) {
      if (!isPlainObject(entry)) continue;
      if (
        entry.blocker_identity &&
        entry.blocker_revision &&
        !entry.superseded_by
      ) {
        notices.set(String(entry.blocker_identity), { ...entry });
      }
    }
  }
  if (!Array.isArray(request.observed_items)) {
    throw new EffectRuntimeRequestError("observed_items must be an array");
  }
  const selectedExecutableText = asString(request.selected_executable_text);
  const fallbackAssessed = request.fallback_assessed !== false;
  const itemIdentities: (string | null)[] = [];

  for (let index = 0; index < request.observed_items.length; index += 1) {
    const item = requireJsonObject(
      request.observed_items[index],
      `observed_items[${index}]`,
    );
    const identity = blockedTransitionNoticeIdentity(
      asString(item.todo_id),
      asString(item.text),
    );
    itemIdentities.push(identity);
    if (identity === null) continue;
    const notice = buildBlockedTransitionNotice(
      item,
      selectedExecutableText,
      fallbackAssessed,
    );
    if (notice !== null && !notice.superseded_by) {
      notices.set(identity, notice);
    } else {
      notices.delete(identity);
    }
  }

  return {
    notices: Array.from(notices.values()),
    item_identities: itemIdentities,
  };
}

export function evaluateBlockedTransitionNoticePolicy(
  rawRequest: unknown,
): JsonObject {
  const request = requireJsonObject(
    rawRequest,
    "quota.blocked_transition_notice.project params",
  );
  if (
    request.schema_version !== BLOCKED_TRANSITION_NOTICE_POLICY_REQUEST_SCHEMA
  ) {
    throw new EffectRuntimeRequestError(
      "Blocked transition notice policy request schema mismatch",
    );
  }
  const operation = requireStringLiteral(
    request.operation,
    POLICY_OPERATIONS,
    "operation",
    "operation must be build, collect, render_owner_reason, or render_fallback_reason",
  );
  if (operation === "build") {
    const item = requireJsonObject(request.item, "item");
    const notice = buildBlockedTransitionNotice(
      item,
      asString(request.selected_executable_text),
      request.fallback_assessed !== false,
    );
    return {
      schema_version: BLOCKED_TRANSITION_NOTICE_POLICY_RESULT_SCHEMA,
      operation,
      notice,
    };
  }
  if (operation === "collect") {
    return {
      schema_version: BLOCKED_TRANSITION_NOTICE_POLICY_RESULT_SCHEMA,
      operation,
      ...collectBlockedTransitionNotices(request),
    };
  }
  if (operation === "render_owner_reason") {
    return {
      schema_version: BLOCKED_TRANSITION_NOTICE_POLICY_RESULT_SCHEMA,
      operation,
      reason: renderBlockedTransitionNoticeOwnerReason(request.notice),
    };
  }
  return {
    schema_version: BLOCKED_TRANSITION_NOTICE_POLICY_RESULT_SCHEMA,
    operation,
    reason: renderBlockedPriorityFallbackOwnerReason(request.fallback),
  };
}
