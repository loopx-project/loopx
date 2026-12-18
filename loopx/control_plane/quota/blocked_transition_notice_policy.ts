/**
 * TypeScript single-authority policy for typed blocked-transition notices (#4381).
 *
 * Owns blocker identity, first-transition notice construction, canonical
 * blocker_revision SHA-256 hashing, owner-facing reason rendering, and
 * canonical notice collection/supersession shared across Quota, local
 * attention, and Lark delivery adapters.
 *
 * Public-safety path/secret redaction remains owned by Python's
 * public_safe_compact_text boundary; this policy stays transport-neutral and
 * enforces deterministic whitespace compaction, bounds, and state rules.
 */

import {createHash} from "node:crypto";

import {canonicalAuthoritySha256} from "../coordination/authority_store_codec.ts";
import {compactPythonWhitespace} from "../coordination/python_whitespace.ts";
import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject} from "../runtime_decode.ts";
import {normalizePersistedTodoResumeWhen} from "../todos/resume_condition.ts";

export const BLOCKED_TRANSITION_NOTICE_POLICY_REQUEST_SCHEMA =
  "blocked_transition_notice_policy_request_v0";
export const BLOCKED_TRANSITION_NOTICE_POLICY_RESULT_SCHEMA =
  "blocked_transition_notice_policy_result_v0";

const NOTICE_SCHEMA_VERSION = "blocked_transition_notice_v0";
const NOTICE_KIND = "blocked_transition_notice";
const DELIVERY_PENDING = "pending";

const PARTY_AGENT = "agent";
const PARTY_OWNER = "owner";
const PARTY_EXTERNAL = "external_dependency";

const VALID_TODO_STATUSES: ReadonlySet<string> = new Set([
  "open",
  "done",
  "blocked",
  "deferred",
]);
const VALID_TODO_ROLES: ReadonlySet<string> = new Set(["user", "agent"]);
const OWNER_TASK_CLASSES: ReadonlySet<string> = new Set([
  "user_gate",
  "user_action",
]);
const EXTERNAL_RESUME_KINDS: ReadonlySet<string> = new Set([
  "pr_merged",
  "capacity_available",
]);

function isPlainObject(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function asObject(value: unknown): JsonObject | null {
  return isPlainObject(value) ? value : null;
}

function stringifyPythonScalar(value: unknown): string {
  if (value === null || value === undefined || value === false) return "";
  if (value === true) return "True";
  return String(value);
}

function compactText(value: unknown, limit = 180): string {
  const collapsed = compactPythonWhitespace(stringifyPythonScalar(value));
  if (!collapsed) return "";
  const chars = Array.from(collapsed);
  if (chars.length <= limit) return collapsed;
  return `${chars.slice(0, Math.max(0, limit - 1)).join("").trimEnd()}…`;
}

function normalizeStatus(value: unknown): string | null {
  const candidate = stringifyPythonScalar(value).trim().toLowerCase();
  return VALID_TODO_STATUSES.has(candidate) ? candidate : null;
}

function normalizeRole(value: unknown): string | null {
  const candidate = stringifyPythonScalar(value).trim().toLowerCase();
  return VALID_TODO_ROLES.has(candidate) ? candidate : null;
}

function formatResumeReadyEvidence(value: unknown): string {
  if (value === null || value === undefined) return "none";
  return String(value).toLowerCase();
}

function resumeKind(resumeWhen: string | null): string | null {
  if (!resumeWhen) return null;
  const idx = resumeWhen.indexOf(":");
  const kind = idx === -1 ? resumeWhen : resumeWhen.slice(0, idx);
  return kind || null;
}

function resumeTarget(resumeWhen: string | null): string {
  if (!resumeWhen) return "";
  const idx = resumeWhen.indexOf(":");
  return idx === -1 ? "" : resumeWhen.slice(idx + 1);
}

function recoveryDescription(
  kind: string | null,
  resumeWhen: string | null,
  cause: string,
): string {
  const target = resumeTarget(resumeWhen);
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

function responsiblePartyFor(item: JsonObject, kind: string | null): string {
  const role = normalizeRole(item.role);
  const taskClass = compactText(item.task_class, 60).toLowerCase();
  if (role === "user" || OWNER_TASK_CLASSES.has(taskClass)) {
    return PARTY_OWNER;
  }
  if (kind !== null && EXTERNAL_RESUME_KINDS.has(kind)) {
    return PARTY_EXTERNAL;
  }
  return PARTY_AGENT;
}

function nextActionFor(params: {
  ownerMustAct: boolean;
  responsibleParty: string;
  recovery: string;
  fallbackText: string;
}): string {
  if (params.ownerMustAct) {
    const question =
      params.responsibleParty === PARTY_OWNER
        ? "Confirm whether to proceed or cancel this blocked step"
        : `Decide how to resolve this blocker: ${params.recovery}`;
    return `Ask the owner one concrete question — ${question}.`;
  }
  if (params.fallbackText) {
    return (
      "No owner action is required: the agent keeps the fallback " +
      `'${params.fallbackText}' moving and reports again if this blocker changes.`
    );
  }
  return (
    "No owner action is required: the agent keeps independent work moving " +
    "and reports again if this blocker changes."
  );
}

/** Return the stable identity of a blocker, or null when unidentifiable. */
export function blockedTransitionNoticeIdentity(item: unknown): string | null {
  const record = asObject(item);
  if (!record) return null;
  const todoId = compactText(record.todo_id, 120);
  if (todoId) return `todo:${todoId}`;
  const text = compactText(record.text, 180);
  if (!text) return null;
  const digest = createHash("sha256").update(text, "utf8").digest("hex").slice(0, 16);
  return `text:${digest}`;
}

/** Build the typed first-transition notice for one blocked Todo. */
export function buildBlockedTransitionNotice(
  item: unknown,
  options: {
    selectedExecutable?: unknown;
    fallbackAssessed?: boolean;
  } = {},
): JsonObject | null {
  const record = asObject(item);
  if (!record) return null;
  const identity = blockedTransitionNoticeIdentity(record);
  if (identity === null) return null;

  const status = normalizeStatus(record.status) ?? "open";
  const resumeWhen = normalizePersistedTodoResumeWhen(record.resume_when);
  const resumePending = Boolean(resumeWhen && record.resume_ready === false);
  if (status !== "blocked" && !resumePending) {
    return null;
  }

  const fallbackAssessed = options.fallbackAssessed !== false;
  const text = compactText(record.text, 180);
  const reason = compactText(record.reason, 240);
  const kind = resumeKind(resumeWhen);
  const cause =
    status === "blocked" && reason
      ? reason
      : resumePending
        ? `the todo waits on ${resumeWhen}`
        : "the todo is marked blocked without a recorded reason";

  const evidence: string[] = [`status=${status}`];
  if (reason) evidence.push(`reason=${reason}`);
  if (resumeWhen) {
    evidence.push(`resume_when=${resumeWhen}`);
    evidence.push(`resume_ready=${formatResumeReadyEvidence(record.resume_ready)}`);
  }
  const claimedBy = compactText(record.claimed_by, 80);
  if (claimedBy) evidence.push(`claimed_by=${claimedBy}`);

  const responsibleParty = responsiblePartyFor(record, kind);
  const ownerMustAct = responsibleParty === PARTY_OWNER;
  const selected = asObject(options.selectedExecutable);
  const fallbackText = compactText(selected ? selected.text : null, 180);
  const recovery = recoveryDescription(kind, resumeWhen, cause);
  const impact = fallbackAssessed
    ? `'${text}' will not advance until ${recovery}.` +
      (fallbackText
        ? ` The goal keeps moving on the lower-priority fallback '${fallbackText}'.`
        : " No executable fallback is selected, so no agent work advances.")
    : `'${text}' waits for ${recovery}. Execution and fallback availability have not been assessed.`;

  const supersededBy = compactText(record.superseded_by, 120) || null;
  const recoveryCondition: JsonObject = {
    kind: kind ?? "status_blocked",
    satisfied: false,
    resume_when: resumeWhen,
    description: recovery,
  };
  const nextAction =
    !fallbackAssessed && !ownerMustAct
      ? "No owner action is required by this blocker. The agent should assess " +
        "independent work while waiting for the recovery condition."
      : nextActionFor({
          ownerMustAct,
          responsibleParty,
          recovery,
          fallbackText,
        });

  const revisionDigest = `sha256:${canonicalAuthoritySha256({
    blocker_identity: identity,
    cause,
    evidence,
    recovery_condition: recoveryCondition,
    responsible_party: responsibleParty,
    owner_must_act: ownerMustAct,
    superseded_by: supersededBy,
  })}`;

  return {
    schema_version: NOTICE_SCHEMA_VERSION,
    kind: NOTICE_KIND,
    blocker_identity: identity,
    task: {
      todo_id: compactText(record.todo_id, 120) || null,
      text,
      status,
      task_class: compactText(record.task_class, 60) || null,
      priority: compactText(record.priority, 40) || null,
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
      state: DELIVERY_PENDING,
      surface: null,
      delivered_at: null,
      readback_verified_at: null,
    },
    blocker_revision: revisionDigest,
  };
}

/** Render one typed notice as the single sentence the owner reads. */
export function blockedTransitionNoticeOwnerReason(notice: unknown): string | null {
  const record = asObject(notice);
  if (!record) return null;
  const task = asObject(record.task);
  const taskText = task ? stringifyPythonScalar(task.text).trim() : "";
  const cause = stringifyPythonScalar(record.cause).trim();
  const impact = stringifyPythonScalar(record.impact).trim();
  const nextAction = stringifyPythonScalar(record.next_action).trim();

  const parts: string[] = [];
  if (taskText && cause) {
    parts.push(`'${taskText}' is blocked: ${cause}.`);
  } else if (cause) {
    parts.push(cause);
  }
  if (impact) parts.push(impact);
  if (nextAction) parts.push(nextAction);
  return parts.length > 0 ? parts.join(" ") : null;
}

/** Render the owner-facing reason for a blocked-priority-fallback payload. */
export function blockedPriorityFallbackOwnerReason(fallback: unknown): string | null {
  const record = asObject(fallback);
  if (!record) return null;
  if (Array.isArray(record.blocked_transition_notices)) {
    const first = record.blocked_transition_notices.find((entry) => isPlainObject(entry));
    if (first) {
      const rendered = blockedTransitionNoticeOwnerReason(first);
      if (rendered) return rendered;
    }
  }
  const prose = stringifyPythonScalar(record.reason).trim();
  return prose || null;
}

/**
 * Collect canonical blockers across prior quota fallback notices and current
 * Todo rows, returning active notices plus the resolved identity per input row.
 */
export function collectBlockedTransitionNotices(params: {
  existingNotices: unknown;
  observedItems: unknown;
  selectedExecutable?: unknown;
  fallbackAssessed?: boolean;
}): {notices: JsonObject[]; observed_identities: (string | null)[]} {
  const notices = new Map<string, JsonObject>();
  if (Array.isArray(params.existingNotices)) {
    for (const value of params.existingNotices) {
      if (!isPlainObject(value)) continue;
      if (!value.blocker_identity || !value.blocker_revision || value.superseded_by) {
        continue;
      }
      notices.set(String(value.blocker_identity), {...value});
    }
  }

  const observedIdentities: (string | null)[] = [];
  const items = Array.isArray(params.observedItems) ? params.observedItems : [];
  for (const item of items) {
    if (!isPlainObject(item)) {
      observedIdentities.push(null);
      continue;
    }
    const identity = blockedTransitionNoticeIdentity(item);
    observedIdentities.push(identity);
    if (identity === null) continue;
    const notice = buildBlockedTransitionNotice(item, {
      selectedExecutable: params.selectedExecutable,
      fallbackAssessed: params.fallbackAssessed,
    });
    if (notice !== null && !notice.superseded_by) {
      notices.set(identity, notice);
    } else {
      notices.delete(identity);
    }
  }
  return {
    notices: Array.from(notices.values()),
    observed_identities: observedIdentities,
  };
}

export function evaluateBlockedTransitionNoticePolicy(value: unknown): JsonObject {
  const request = requireJsonObject(value, "blocked transition notice policy request");
  if (request.schema_version !== BLOCKED_TRANSITION_NOTICE_POLICY_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError("blocked transition notice policy schema mismatch");
  }
  const operation = request.operation;
  if (operation === "identity") {
    return {
      schema_version: BLOCKED_TRANSITION_NOTICE_POLICY_RESULT_SCHEMA,
      identity: blockedTransitionNoticeIdentity(request.item),
    };
  }
  if (operation === "build") {
    if (
      request.fallback_assessed !== undefined &&
      typeof request.fallback_assessed !== "boolean"
    ) {
      throw new EffectRuntimeRequestError("fallback_assessed must be a boolean");
    }
    return {
      schema_version: BLOCKED_TRANSITION_NOTICE_POLICY_RESULT_SCHEMA,
      notice: buildBlockedTransitionNotice(request.item, {
        selectedExecutable: request.selected_executable,
        fallbackAssessed: request.fallback_assessed,
      }),
    };
  }
  if (operation === "owner_reason") {
    return {
      schema_version: BLOCKED_TRANSITION_NOTICE_POLICY_RESULT_SCHEMA,
      reason: blockedTransitionNoticeOwnerReason(request.notice),
    };
  }
  if (operation === "fallback_owner_reason") {
    return {
      schema_version: BLOCKED_TRANSITION_NOTICE_POLICY_RESULT_SCHEMA,
      reason: blockedPriorityFallbackOwnerReason(request.fallback),
    };
  }
  if (operation === "collect") {
    if (
      request.fallback_assessed !== undefined &&
      typeof request.fallback_assessed !== "boolean"
    ) {
      throw new EffectRuntimeRequestError("fallback_assessed must be a boolean");
    }
    const collected = collectBlockedTransitionNotices({
      existingNotices: request.existing_notices,
      observedItems: request.observed_items,
      selectedExecutable: request.selected_executable,
      fallbackAssessed: request.fallback_assessed,
    });
    return {
      schema_version: BLOCKED_TRANSITION_NOTICE_POLICY_RESULT_SCHEMA,
      notices: collected.notices,
      observed_identities: collected.observed_identities,
    };
  }
  throw new EffectRuntimeRequestError(
    `unsupported blocked transition notice operation: ${String(operation ?? "")}`,
  );
}
