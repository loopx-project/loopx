/** Normalization and validation owner for all 15 built-in typed Chat actions.
 *
 * Pure rule owner: Python supplies registry, filesystem, endpoint eligibility,
 * and session-binding facts in `host_facts` and converts structured outcomes
 * (`gate` -> `ProtectedActionGate`, `workspace_not_granted` -> `WorkspaceNotGranted`,
 * `EffectRuntimeRequestError` -> `ValueError`).
 *
 * Expensive / lock-acquiring host checks (`_resolve_goal_agent`,
 * `resolve_registry_thread_agent_binding`, `collaboration_goal_scope`,
 * `managed_operation_binding_current`, `resolve_thread_agent_binding`) run in
 * Python ONLY AFTER pure parameter validation succeeds, returned via
 * `post_host_checks`.
 */

import { createHash } from "node:crypto";
import type { JsonObject } from "../effect_program.ts";
import { BARE_SHA256_PATTERN } from "../content_digest.ts";
import { authorityUnicodeCompare } from "../coordination/authority_store_codec.ts";
import {
  compactPythonTextLength,
  compactPythonWhitespace,
  stripPythonWhitespace,
} from "../coordination/python_whitespace.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { normalizeGoalCreationExecution } from "../goals/creation_execution_review.ts";
import {
  jsonObject,
  requireJsonObject,
  sourceNumberTokens,
} from "../runtime_decode.ts";
import { parseTodoTimestampMicros } from "../runtime_timestamp.ts";
import {
  TODO_RESUME_NORMALIZE_REQUEST_SCHEMA_VERSION,
  normalizeTodoResumeWhen,
} from "../todos/resume_condition.ts";
import { normalizeAgentOperationExecutor } from "../work_items/operation_agent_handoff.ts";
import { previewTeamPlan } from "../work_items/team_plan.ts";
import { normalizeStewardSignalMonitorScope } from "./steward_signal_monitor.ts";

const OPAQUE_ID_PATTERN = /^[A-Za-z0-9._:-]{1,200}$/;
const AUTHORITY_PRINCIPAL_PATTERN = /^[a-z][a-z0-9._-]{0,30}:[A-Za-z0-9._:-]{1,200}$/;
const REPO_PATTERN = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const MONITOR_CADENCE_PATTERN = /^([1-9][0-9]{0,4})(s|m|h|d)$/i;
const VERBOSE_CADENCE_PATTERN =
  /^every_([1-9][0-9]{0,4})_(seconds?|minutes?|hours?|days?)$/;

const CADENCE_ALIASES: Readonly<Record<string, string>> = {
  hourly: "1h",
  daily: "1d",
  every_hour: "1h",
  every_day: "1d",
};

const CADENCE_UNIT_MAP: Readonly<Record<string, string>> = {
  s: "s",
  m: "m",
  h: "h",
  d: "d",
};

export const BUILT_IN_CHAT_ACTION_KINDS = [
  "goal.acceptance.check",
  "operation.execute",
  "todo.create",
  "todo.update",
  "run.correct",
  "goal.create",
  "goal.update",
  "goal.lifecycle",
  "agent.bind",
  "heartbeat.bind",
  "team.plan",
  "monitor.create",
  "monitor.update",
  "pr.merge",
  "gate.resolve",
] as const;
export type BuiltInChatActionKind = (typeof BUILT_IN_CHAT_ACTION_KINDS)[number];

export const TODO_UPDATE_OPERATION_VALUES = [
  "edit",
  "reassign",
  "block",
  "defer",
  "complete",
  "supersede",
  "successor",
  "archive",
] as const;
export type TodoUpdateOperation = (typeof TODO_UPDATE_OPERATION_VALUES)[number];
const TODO_UPDATE_OPERATIONS: ReadonlySet<string> = new Set(TODO_UPDATE_OPERATION_VALUES);

export const TODO_UPDATE_STATUS_VALUES = ["open", "blocked", "deferred"] as const;
export type TodoUpdateStatus = (typeof TODO_UPDATE_STATUS_VALUES)[number];
const TODO_UPDATE_STATUSES: ReadonlySet<string> = new Set(TODO_UPDATE_STATUS_VALUES);

export const TODO_UPDATE_ROLE_VALUES = ["agent", "user"] as const;
export type TodoUpdateRole = (typeof TODO_UPDATE_ROLE_VALUES)[number];
const TODO_UPDATE_ROLES: ReadonlySet<string> = new Set(TODO_UPDATE_ROLE_VALUES);

export const GOAL_LIFECYCLE_OPERATION_VALUES = ["stop", "resume", "delete"] as const;
export type GoalLifecycleOperation = (typeof GOAL_LIFECYCLE_OPERATION_VALUES)[number];
const GOAL_LIFECYCLE_OPERATIONS: ReadonlySet<string> = new Set(GOAL_LIFECYCLE_OPERATION_VALUES);

export const HEARTBEAT_OPERATION_VALUES = [
  "bind",
  "edit",
  "pause",
  "resume",
  "stop",
] as const;
export type HeartbeatOperation = (typeof HEARTBEAT_OPERATION_VALUES)[number];
const HEARTBEAT_OPERATIONS: ReadonlySet<string> = new Set(HEARTBEAT_OPERATION_VALUES);

export const MONITOR_UPDATE_OPERATION_VALUES = [
  "pause",
  "resume",
  "stop",
  "run_now",
  "edit",
] as const;
export type MonitorUpdateOperation = (typeof MONITOR_UPDATE_OPERATION_VALUES)[number];
const MONITOR_UPDATE_OPERATIONS: ReadonlySet<string> = new Set(MONITOR_UPDATE_OPERATION_VALUES);

export const PR_MERGE_METHOD_VALUES = ["squash", "merge", "rebase"] as const;
export type PrMergeMethod = (typeof PR_MERGE_METHOD_VALUES)[number];
const PR_MERGE_METHODS: ReadonlySet<string> = new Set(PR_MERGE_METHOD_VALUES);

export const GATE_DECISION_VALUES = ["approve", "reject", "cancel", "defer"] as const;
export type GateDecision = (typeof GATE_DECISION_VALUES)[number];
const GATE_DECISIONS: ReadonlySet<string> = new Set(GATE_DECISION_VALUES);

const RESUME_WHEN_UNSUPPORTED_MESSAGE =
  "resume_when must use a supported condition: todo_done:<todo_id>, " +
  "monitor_changed:<monitor_todo_id>[@<scope>], pr_merged:[owner/repo]#<number>, " +
  "capacity_available:<capability>, or " +
  "resume_at:<timezone-aware-rfc3339-timestamp>";

const SEVEN_DAYS_MICROS = 7n * 24n * 60n * 60n * 1_000_000n;

type NumberTokenMap = ReadonlyMap<string, string>;

type NormalizationResult =
  | { outcome: "normalized"; parameters: JsonObject; post_host_checks?: JsonObject }
  | { outcome: "gate"; action_kind: string; gate: JsonObject }
  | { outcome: "workspace_not_granted"; message: string };

function buildNumberTokenMap(
  root: JsonObject,
  suppliedTokens: unknown,
): Map<string, string> {
  const map = new Map<string, string>();
  if (suppliedTokens === undefined) return map;
  for (const entry of sourceNumberTokens(root, suppliedTokens)) {
    map.set(JSON.stringify(entry.path), entry.token);
  }
  return map;
}

function isFloatToken(token: string | undefined): boolean {
  if (token === undefined) return false;
  return (
    token.includes(".") ||
    token.includes("e") ||
    token.includes("E") ||
    token === "-0"
  );
}

function isPythonIntValue(
  value: unknown,
  tokenMap: NumberTokenMap,
  path: (string | number)[],
): value is number {
  if (typeof value !== "number" || !Number.isFinite(value)) return false;
  const token = tokenMap.get(JSON.stringify(path));
  if (token !== undefined) return !isFloatToken(token);
  return Number.isInteger(value);
}

/** Strict Python `json.dumps(value, allow_nan=False, ensure_ascii=False, sort_keys=True, separators=(",", ":"))`.
 *
 * Uses Unicode code-point sorting (`authorityUnicodeCompare`) for ALL object
 * keys (including numeric array-index strings like `"0"`, `"2"`, `"10"`), and
 * emits exact Python number spellings from `tokenMap`.
 */
function stringifyPythonCanonicalJson(
  value: unknown,
  tokenMap: NumberTokenMap,
  path: (string | number)[],
): string {
  if (value === null) return "null";
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "string") return JSON.stringify(value);
  if (typeof value === "number") {
    if (!Number.isFinite(value)) {
      fail("Out of range float values are not JSON compliant");
    }
    const token = tokenMap.get(JSON.stringify(path));
    if (token !== undefined) return token;
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value
      .map((item, index) => stringifyPythonCanonicalJson(item, tokenMap, [...path, index]))
      .join(",")}]`;
  }
  if (typeof value === "object") {
    const record = value as Record<string, unknown>;
    const keys = Object.keys(record).sort(authorityUnicodeCompare);
    return `{${keys
      .map(
        (key) =>
          `${JSON.stringify(key)}:${stringifyPythonCanonicalJson(record[key], tokenMap, [...path, key])}`,
      )
      .join(",")}}`;
  }
  fail("payload is not valid JSON");
}

function canonicalPythonDigest(
  payload: unknown,
  tokenMap: NumberTokenMap,
  basePath: (string | number)[],
): string {
  const encoded = stringifyPythonCanonicalJson(payload, tokenMap, basePath);
  return createHash("sha256").update(encoded, "utf8").digest("hex");
}

function pythonTruthy(value: unknown): boolean {
  if (
    value === null ||
    value === undefined ||
    value === false ||
    value === 0 ||
    value === ""
  ) {
    return false;
  }
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value).length > 0;
  return Boolean(value);
}

function pythonRepr(
  value: unknown,
  tokenMap?: NumberTokenMap,
  path?: (string | number)[],
): string {
  if (value === null || value === undefined) return "None";
  if (value === true) return "True";
  if (value === false) return "False";
  if (typeof value === "string") {
    const escaped = value.replace(/\\/g, "\\\\").replace(/'/g, "\\'");
    return `'${escaped}'`;
  }
  if (typeof value === "number") {
    const token = tokenMap && path ? tokenMap.get(JSON.stringify(path)) : undefined;
    if (token !== undefined) return token;
    return String(value);
  }
  if (Array.isArray(value)) {
    return `[${value
      .map((item, index) => pythonRepr(item, tokenMap, path ? [...path, index] : undefined))
      .join(", ")}]`;
  }
  if (typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>);
    return `{${entries
      .map(
        ([k, v]) =>
          `${pythonRepr(k)}: ${pythonRepr(v, tokenMap, path ? [...path, k] : undefined)}`,
      )
      .join(", ")}}`;
  }
  return String(value);
}

function pythonStrOrEmpty(
  value: unknown,
  tokenMap?: NumberTokenMap,
  path?: (string | number)[],
): string {
  if (!pythonTruthy(value)) return "";
  if (typeof value === "string") return value;
  if (value === true) return "True";
  if (typeof value === "number") {
    const token = tokenMap && path ? tokenMap.get(JSON.stringify(path)) : undefined;
    if (token !== undefined) return token;
    return String(value);
  }
  if (Array.isArray(value) || typeof value === "object") return pythonRepr(value, tokenMap, path);
  return String(value);
}

function pythonStr(
  value: unknown,
  tokenMap?: NumberTokenMap,
  path?: (string | number)[],
): string {
  if (value === null || value === undefined) return "None";
  if (value === true) return "True";
  if (value === false) return "False";
  if (typeof value === "string") return value;
  if (typeof value === "number") {
    const token = tokenMap && path ? tokenMap.get(JSON.stringify(path)) : undefined;
    if (token !== undefined) return token;
    return String(value);
  }
  if (Array.isArray(value) || typeof value === "object") return pythonRepr(value, tokenMap, path);
  return String(value);
}

function rethrowDelegatedRejection<T>(fn: () => T): T {
  try {
    return fn();
  } catch (err) {
    if (err instanceof EffectRuntimeRequestError) {
      const code = err.code === "invalid_request" ? "delegated_request_rejected" : err.code;
      throw new EffectRuntimeRequestError(err.message, code, err.details, err.reason);
    }
    throw err;
  }
}

function fail(message: string): never {
  throw new EffectRuntimeRequestError(message);
}

function opaque(
  value: unknown,
  field: string,
  tokenMap?: NumberTokenMap,
  path?: (string | number)[],
): string {
  const token = stripPythonWhitespace(pythonStrOrEmpty(value, tokenMap, path));
  if (!OPAQUE_ID_PATTERN.test(token)) {
    fail(`${field} must be a compact opaque id`);
  }
  return token;
}

function text(
  value: unknown,
  field: string,
  limit = 1000,
  tokenMap?: NumberTokenMap,
  path?: (string | number)[],
): string {
  const compacted = compactPythonWhitespace(pythonStrOrEmpty(value, tokenMap, path));
  if (!compacted || compactPythonTextLength(compacted) > limit) {
    fail(`${field} must be bounded visible text`);
  }
  return compacted;
}

function allowedParameters(
  parameters: JsonObject,
  allowed: readonly string[],
): JsonObject {
  const allowedSet = new Set(allowed);
  const unknown = Object.keys(parameters).filter((key) => !allowedSet.has(key));
  if (unknown.length > 0) {
    unknown.sort(authorityUnicodeCompare);
    fail(`unknown typed action parameter: ${unknown[0]}`);
  }
  return { ...parameters };
}

function normalizeCadence(value: unknown): string {
  const candidate = stripPythonWhitespace(pythonStrOrEmpty(value))
    .toLowerCase()
    .replaceAll("-", "_");
  if (Object.hasOwn(CADENCE_ALIASES, candidate)) {
    return CADENCE_ALIASES[candidate]!;
  }
  const verbose = VERBOSE_CADENCE_PATTERN.exec(candidate);
  if (verbose) {
    const unit = CADENCE_UNIT_MAP[verbose[2]![0]!]!;
    return `${verbose[1]}${unit}`;
  }
  const compact = candidate.replaceAll(" ", "");
  const match = MONITOR_CADENCE_PATTERN.exec(compact);
  if (match) {
    return `${Number.parseInt(match[1]!, 10)}${match[2]!.toLowerCase()}`;
  }
  fail("cadence must look like 30m, 2h, 1d, hourly, or daily");
}

function parseTimestampMicros(value: unknown): bigint | null {
  if (typeof value !== "string") return null;
  const trimmed = stripPythonWhitespace(value).replace(/(\d{2}:\d{2}:\d{2})\.(?=$|[zZ+-])/, "$1");
  if (!trimmed) return null;
  return parseTodoTimestampMicros(trimmed);
}

function utcIsoformatFromMicros(micros: bigint): string {
  const wholeSeconds =
    micros < 0n ? (micros - 999999n) / 1000000n : micros / 1000000n;
  return new Date(Number(wholeSeconds) * 1000)
    .toISOString()
    .replace(".000Z", "Z");
}

function registeredAgentSet(hostFacts: JsonObject): Set<string> {
  const raw = hostFacts.registered_agent_ids;
  if (!Array.isArray(raw)) return new Set();
  return new Set(raw.filter((item): item is string => typeof item === "string"));
}

function requireHostGoal(hostFacts: JsonObject): void {
  const goalError = hostFacts.goal_error;
  if (typeof goalError === "string" && goalError) {
    fail(goalError);
  }
}

function validateWorkspaceSubpath(rawSubpath: unknown): string {
  if (
    typeof rawSubpath !== "string" ||
    !stripPythonWhitespace(rawSubpath) ||
    rawSubpath.includes("\x00") ||
    rawSubpath.includes("\\") ||
    rawSubpath.length > 400
  ) {
    fail("workspace_subpath must be a safe relative directory path");
  }
  const cleaned = stripPythonWhitespace(rawSubpath);
  if (cleaned.startsWith("/")) {
    fail("workspace_subpath must be a relative directory path");
  }
  const parts = cleaned.split("/");
  if (parts.some((part) => part === "" || part === "." || part === "..")) {
    fail("workspace_subpath must not contain traversal or empty segments");
  }
  return parts.join("/");
}

function requireVisiblePrintableText(value: string, field: string): void {
  // Match Python `any(c.isprintable() and not c.isspace() for c in title)`.
  for (const ch of value) {
    if (!/\s/u.test(ch) && !/[\p{C}]/u.test(ch)) {
      return;
    }
  }
  fail(`${field} must be bounded visible text`);
}

function requireSupportedResumeWhen(raw: string): string {
  const normalized = normalizeTodoResumeWhen({
    schema_version: TODO_RESUME_NORMALIZE_REQUEST_SCHEMA_VERSION,
    resume_when: raw,
  });
  if (normalized === null) {
    fail(RESUME_WHEN_UNSUPPORTED_MESSAGE);
  }
  return normalized;
}

function ok(
  parameters: JsonObject,
  postHostChecks?: JsonObject,
): NormalizationResult {
  return postHostChecks
    ? { outcome: "normalized", parameters, post_host_checks: postHostChecks }
    : { outcome: "normalized", parameters };
}

function gate(actionKind: string, payload: JsonObject): NormalizationResult {
  return { outcome: "gate", action_kind: actionKind, gate: payload };
}

function workspaceNotGranted(message: string): NormalizationResult {
  return { outcome: "workspace_not_granted", message };
}

function normalizeGoalAcceptanceCheck(
  parameters: JsonObject,
  hostFacts: JsonObject,
): NormalizationResult {
  const values = allowedParameters(parameters, [
    "goal_id",
    "document",
    "prepared_by",
  ]);
  const goalId = opaque(values.goal_id, "goal_id");
  requireHostGoal(hostFacts);
  const document = jsonObject(values.document);
  if (document === null) {
    fail("a prepared check requires an acceptance document");
  }
  const preparedBy = values.prepared_by === undefined ? null : values.prepared_by;
  if (preparedBy !== null) {
    const registered = registeredAgentSet(hostFacts);
    if (typeof preparedBy !== "string" || !registered.has(preparedBy)) {
      fail("the preparing Agent must be registered for this Goal");
    }
  }
  return ok({
    goal_id: goalId,
    document: { ...document },
    prepared_by: preparedBy,
  });
}

function normalizeOperationExecute(
  parameters: JsonObject,
  hostFacts: JsonObject,
  tokenMap: NumberTokenMap,
): NormalizationResult {
  const values = allowedParameters(parameters, [
    "schema_version",
    "goal_id",
    "agent_id",
    "domain",
    "operation_kind",
    "operation_schema",
    "payload_ref",
    "payload",
    "payload_digest",
    "projection",
    "destination_account_ref",
    "expires_at",
    "authorized_principals",
    "executor",
    "source_route",
  ]);
  if (values.schema_version !== "loopx_operation_request_v0") {
    fail("operation.execute requires loopx_operation_request_v0");
  }
  const goalId = opaque(values.goal_id, "goal_id");
  requireHostGoal(hostFacts);
  const agentId = opaque(values.agent_id, "agent_id");
  if (!registeredAgentSet(hostFacts).has(agentId)) {
    fail("operation agent_id must be registered for the Goal");
  }
  const payload = jsonObject(values.payload);
  if (payload === null) {
    fail("operation payload must be an object");
  }
  const payloadDigest = stripPythonWhitespace(
    pythonStrOrEmpty(values.payload_digest),
  );
  if (!BARE_SHA256_PATTERN.test(payloadDigest)) {
    fail("operation payload_digest must be lowercase SHA-256");
  }
  if (canonicalPythonDigest(payload, tokenMap, ["parameters", "payload"]) !== payloadDigest) {
    fail("operation payload_digest does not match payload");
  }

  const rawProjection = jsonObject(values.projection);
  if (rawProjection === null) {
    fail("operation projection must be an object");
  }
  const projectionValues = allowedParameters(rawProjection, [
    "schema_version",
    "title",
    "subtitle",
    "focus",
    "fields",
    "warning",
    "simulated",
  ]);
  if (projectionValues.schema_version !== "loopx_operation_projection_v0") {
    fail("operation projection requires loopx_operation_projection_v0");
  }
  const normalizedProjection: JsonObject = {
    schema_version: "loopx_operation_projection_v0",
    title: text(projectionValues.title, "projection.title", 80, tokenMap, ["parameters", "projection", "title"]),
    subtitle: text(projectionValues.subtitle, "projection.subtitle", 120, tokenMap, ["parameters", "projection", "subtitle"]),
    focus: text(projectionValues.focus, "projection.focus", 120, tokenMap, ["parameters", "projection", "focus"]),
    warning: text(projectionValues.warning, "projection.warning", 300, tokenMap, ["parameters", "projection", "warning"]),
  };
  if (typeof projectionValues.simulated !== "boolean") {
    fail("operation projection simulated must be true or false");
  }
  normalizedProjection.simulated = projectionValues.simulated;
  const rawFields = projectionValues.fields;
  if (!Array.isArray(rawFields) || rawFields.length < 1 || rawFields.length > 12) {
    fail("operation projection fields must contain 1-12 items");
  }
  const normalizedFields: JsonObject[] = rawFields.map((rawField, index) => {
    const fieldObj = jsonObject(rawField);
    if (fieldObj === null) {
      fail(`operation projection field ${index + 1} is invalid`);
    }
    const keys = Object.keys(fieldObj).sort(authorityUnicodeCompare);
    if (keys.length !== 2 || keys[0] !== "label" || keys[1] !== "value") {
      fail(`operation projection field ${index + 1} is invalid`);
    }
    return {
      label: text(fieldObj.label, `projection.fields[${index}].label`, 40, tokenMap, ["parameters", "projection", "fields", index, "label"]),
      value: text(fieldObj.value, `projection.fields[${index}].value`, 120, tokenMap, ["parameters", "projection", "fields", index, "value"]),
    };
  });
  normalizedProjection.fields = normalizedFields;

  const rawExecutor = jsonObject(values.executor);
  let executor: JsonObject;
  let requiresAgentBindingCheck = false;
  if (
    rawExecutor !== null &&
    (rawExecutor.kind === "agent_session" || rawExecutor.kind === "managed_turn")
  ) {
    executor = normalizeAgentOperationExecutor({ executor: rawExecutor });
    if (normalizedProjection.simulated !== false) {
      fail("agent execution handoff cannot masquerade as simulation");
    }
    requiresAgentBindingCheck = true;
  } else if (rawExecutor === null) {
    fail("operation executor binding is invalid");
  } else {
    const keys = Object.keys(rawExecutor).sort(authorityUnicodeCompare);
    const expected = ["extension_id", "permission", "protocol", "revision"];
    if (
      keys.length !== expected.length ||
      keys.some((key, idx) => key !== expected[idx])
    ) {
      fail("operation executor binding is invalid");
    }
    executor = {
      extension_id: opaque(rawExecutor.extension_id, "executor.extension_id"),
      protocol: opaque(rawExecutor.protocol, "executor.protocol"),
      permission: opaque(rawExecutor.permission, "executor.permission"),
      revision: opaque(rawExecutor.revision, "executor.revision"),
    };
  }

  const managedSource = executor.kind === "managed_turn";
  if (!managedSource && Object.hasOwn(values, "source_route")) {
    fail("source route selection requires a managed executor");
  }

  const expiresMicros = parseTimestampMicros(
    text(values.expires_at, "expires_at", 80),
  );
  if (expiresMicros === null) {
    fail("operation expires_at must be an ISO-8601 timestamp");
  }
  const nowMicros = parseTimestampMicros(hostFacts.now_iso);
  if (nowMicros === null) {
    fail("operation host now_iso must be an ISO-8601 timestamp");
  }
  if (!(nowMicros < expiresMicros && expiresMicros <= nowMicros + SEVEN_DAYS_MICROS)) {
    fail("operation expiry must be within the next seven days");
  }

  const rawPrincipals = values.authorized_principals;
  if (
    !Array.isArray(rawPrincipals) ||
    rawPrincipals.length < 1 ||
    rawPrincipals.length > 20
  ) {
    fail("operation authorized_principals must contain 1-20 identities");
  }
  const principals: string[] = [];
  for (const rawPrincipal of rawPrincipals) {
    const principal = stripPythonWhitespace(pythonStrOrEmpty(rawPrincipal));
    if (!AUTHORITY_PRINCIPAL_PATTERN.test(principal)) {
      fail("operation authorized_principals must use provider:subject values");
    }
    if (!principals.includes(principal)) {
      principals.push(principal);
    }
  }

  const normalized: JsonObject = {
    schema_version: "loopx_operation_request_v0",
    goal_id: goalId,
    agent_id: agentId,
    domain: opaque(values.domain, "domain"),
    operation_kind: opaque(values.operation_kind, "operation_kind"),
    operation_schema: opaque(values.operation_schema, "operation_schema"),
    payload_ref: opaque(values.payload_ref, "payload_ref"),
    payload: { ...payload },
    payload_digest: payloadDigest,
    projection: normalizedProjection,
    projection_digest: canonicalPythonDigest(normalizedProjection, new Map(), []),
    destination_account_ref: opaque(
      values.destination_account_ref,
      "destination_account_ref",
    ),
    expires_at: utcIsoformatFromMicros(expiresMicros),
    authorized_principals: principals,
    executor,
  };

  if (requiresAgentBindingCheck) {
    const check: JsonObject = {
      goal_id: goalId,
      agent_id: agentId,
      executor,
    };
    if (managedSource && Object.hasOwn(values, "source_route")) {
      check.selected_route = values.source_route ?? null;
    }
    return ok(normalized, { operation_agent_binding: check });
  }
  return ok(normalized);
}

function normalizeTodoCreate(
  parameters: JsonObject,
  hostFacts: JsonObject,
  tokenMap: NumberTokenMap,
): NormalizationResult {
  const values = allowedParameters(parameters, [
    "goal_id",
    "text",
    "priority",
    "agent_id",
    "endpoint_id",
    "start_execution",
  ]);
  const goalId = opaque(values.goal_id, "goal_id", tokenMap, ["parameters", "goal_id"]);
  requireHostGoal(hostFacts);
  const result: JsonObject = {
    goal_id: goalId,
    text: text(values.text, "text", 400, tokenMap, ["parameters", "text"]),
  };
  if (Object.hasOwn(values, "priority")) {
    result.priority = values.priority;
  }
  let postHostChecks: JsonObject | undefined;
  if (pythonTruthy(values.endpoint_id)) {
    const endpointId = opaque(values.endpoint_id, "endpoint_id", tokenMap, ["parameters", "endpoint_id"]);
    result.endpoint_id = endpointId;
    postHostChecks = { resolve_endpoint_agent: { goal_id: goalId, endpoint_id: endpointId } };
  } else if (pythonTruthy(values.agent_id)) {
    const agentId = opaque(values.agent_id, "agent_id", tokenMap, ["parameters", "agent_id"]);
    if (!registeredAgentSet(hostFacts).has(agentId)) {
      return gate("agent.bind", {
        kind: "agent_binding_required",
        summary: "所选 Agent 身份尚未绑定到这个 Goal。",
        next_action: "先确认 Agent 绑定预览，再继续创建 Todo。",
        agent_id: agentId,
        goal_id: goalId,
      });
    }
    result.agent_id = agentId;
  }
  if (values.start_execution !== undefined && values.start_execution !== null) {
    if (typeof values.start_execution !== "boolean") {
      fail("start_execution must be true or false");
    }
    result.start_execution = values.start_execution;
  }
  if (
    result.start_execution === true &&
    !pythonTruthy(result.agent_id) &&
    postHostChecks === undefined
  ) {
    fail("start_execution requires an assigned Agent");
  }
  return ok(result, postHostChecks);
}

function normalizeTodoUpdate(
  parameters: JsonObject,
  hostFacts: JsonObject,
  tokenMap: NumberTokenMap,
): NormalizationResult {
  const values = allowedParameters(parameters, [
    "goal_id",
    "todo_id",
    "role",
    "text",
    "priority",
    "clear_priority",
    "status",
    "note",
    "evidence",
    "agent_id",
    "endpoint_id",
    "operation",
    "resume_when",
    "successor_todo_ids",
    "no_followup",
    "task_lease_idempotency_key",
    "task_lease_expected_version",
    "review_basis",
  ]);
  const goalId = opaque(values.goal_id, "goal_id", tokenMap, ["parameters", "goal_id"]);
  requireHostGoal(hostFacts);
  const result: JsonObject = {
    goal_id: goalId,
    todo_id: opaque(values.todo_id, "todo_id", tokenMap, ["parameters", "todo_id"]),
  };
  const operation = stripPythonWhitespace(
    pythonTruthy(values.operation) ? pythonStr(values.operation) : "edit",
  ).toLowerCase();
  if (!TODO_UPDATE_OPERATIONS.has(operation)) {
    fail(
      "todo.update operation must be edit, reassign, block, defer, complete, supersede, successor, or archive",
    );
  }
  result.operation = operation;
  if (values.role !== undefined && values.role !== null) {
    const todoRole = stripPythonWhitespace(pythonStr(values.role)).toLowerCase();
    if (!TODO_UPDATE_ROLES.has(todoRole)) {
      fail("todo.update role must be agent or user");
    }
    result.role = todoRole;
  }
  if (Object.hasOwn(values, "review_basis")) {
    const basis = jsonObject(values.review_basis);
    const basisKeys = basis
      ? Object.keys(basis)
          .filter((key) => key !== "source_identity")
          .sort(authorityUnicodeCompare)
      : [];
    const expectedKeys = [
      "provider_revision",
      "registry_sha256",
      "schema_version",
      "source_authority",
    ];
    if (
      operation !== "edit" ||
      !pythonTruthy(values.text) ||
      basis === null ||
      basisKeys.length !== expectedKeys.length ||
      basisKeys.some((key, idx) => key !== expectedKeys[idx]) ||
      basis.schema_version !== "loopx_chat_canonical_update_basis_v0" ||
      Object.values(basis).some((x) => typeof x !== "string" || !x) ||
      !BARE_SHA256_PATTERN.test(basis.registry_sha256 as string) ||
      (Object.hasOwn(basis, "source_identity") &&
        !BARE_SHA256_PATTERN.test(basis.source_identity as string))
    ) {
      fail("Task edit requires its complete current source basis");
    }
    result.review_basis = { ...basis };
  }
  if (pythonTruthy(values.text)) {
    result.text = text(
      values.text,
      "text",
      Object.hasOwn(result, "review_basis") ? 8000 : 400,
      tokenMap,
      ["parameters", "text"],
    );
  }
  if (pythonTruthy(values.status)) {
    const status = stripPythonWhitespace(pythonStr(values.status, tokenMap, ["parameters", "status"])).toLowerCase();
    if (!TODO_UPDATE_STATUSES.has(status)) {
      fail("todo.update status must be open, blocked, or deferred");
    }
    result.status = status;
  }
  if (pythonTruthy(values.note)) {
    result.note = text(values.note, "note", 600, tokenMap, ["parameters", "note"]);
  }
  if (pythonTruthy(values.evidence)) {
    if (operation !== "complete") {
      fail("todo.update evidence requires operation=complete");
    }
    result.evidence = text(values.evidence, "evidence", 600, tokenMap, ["parameters", "evidence"]);
  }
  if (Object.hasOwn(values, "priority")) {
    result.priority = values.priority;
  }
  let postHostChecks: JsonObject | undefined;
  if (pythonTruthy(values.endpoint_id)) {
    const endpointId = opaque(values.endpoint_id, "endpoint_id", tokenMap, ["parameters", "endpoint_id"]);
    result.endpoint_id = endpointId;
    postHostChecks = { resolve_endpoint_agent: { goal_id: goalId, endpoint_id: endpointId } };
  } else if (pythonTruthy(values.agent_id)) {
    result.agent_id = opaque(values.agent_id, "agent_id", tokenMap, ["parameters", "agent_id"]);
  }
  if (pythonTruthy(values.resume_when)) {
    result.resume_when = requireSupportedResumeWhen(
      text(values.resume_when, "resume_when", 240, tokenMap, ["parameters", "resume_when"]),
    );
  }
  if (values.successor_todo_ids !== undefined && values.successor_todo_ids !== null) {
    if (!Array.isArray(values.successor_todo_ids)) {
      fail("successor_todo_ids must be a list");
    }
    result.successor_todo_ids = values.successor_todo_ids
      .slice(0, 20)
      .map((item, idx) => opaque(item, "successor_todo_ids", tokenMap, ["parameters", "successor_todo_ids", idx]));
  }
  if (values.no_followup !== undefined && values.no_followup !== null) {
    if (typeof values.no_followup !== "boolean") {
      fail("no_followup must be true or false");
    }
    result.no_followup = values.no_followup;
  }
  const hasKey = Object.hasOwn(values, "task_lease_idempotency_key");
  const hasVersion = Object.hasOwn(values, "task_lease_expected_version");
  if (hasKey || hasVersion) {
    if (operation !== "complete") {
      fail("execution proof requires todo.update operation=complete");
    }
    if (
      !hasKey ||
      !hasVersion ||
      (!pythonTruthy(result.agent_id) && postHostChecks === undefined)
    ) {
      fail("completion execution proof requires agent_id, key and version");
    }
    const key = values.task_lease_idempotency_key;
    const version = values.task_lease_expected_version;
    if (typeof key !== "string") {
      fail("task_lease_idempotency_key must be a compact opaque id");
    }
    if (
      !isPythonIntValue(version, tokenMap, ["parameters", "task_lease_expected_version"]) ||
      version < 0
    ) {
      fail("task_lease_expected_version must be a non-negative integer");
    }
    result.task_lease_idempotency_key = opaque(key, "task_lease_idempotency_key");
    result.task_lease_expected_version = version;
  }
  if (Object.hasOwn(values, "clear_priority")) {
    if (typeof values.clear_priority !== "boolean") {
      fail("clear_priority must be true or false");
    }
    result.clear_priority = values.clear_priority;
  }
  if (
    operation !== "edit" &&
    (Object.hasOwn(result, "priority") || result.clear_priority === true)
  ) {
    fail("priority changes require todo.update operation=edit");
  }
  const requiredByOp: Readonly<Record<string, string>> = {
    reassign: "agent_id",
    defer: "resume_when",
    supersede: "successor_todo_ids",
    successor: "successor_todo_ids",
  };
  const requiredField = Object.hasOwn(requiredByOp, operation)
    ? requiredByOp[operation]
    : undefined;
  if (
    requiredField &&
    !pythonTruthy(result[requiredField]) &&
    !(requiredField === "agent_id" && postHostChecks !== undefined)
  ) {
    fail(`todo.update ${operation} requires ${requiredField}`);
  }
  if (operation === "block" && !pythonTruthy(result.note)) {
    fail("todo.update block requires note");
  }
  if (operation === "edit" && Object.keys(result).length === 3) {
    fail("todo.update requires text, priority, status, or note");
  }
  return ok(result, postHostChecks);
}

function normalizeRunCorrect(
  parameters: JsonObject,
  hostFacts: JsonObject,
  tokenMap: NumberTokenMap,
): NormalizationResult {
  const values = allowedParameters(parameters, [
    "goal_id",
    "session_id",
    "message",
    "client_turn_id",
  ]);
  const goalId = opaque(values.goal_id, "goal_id", tokenMap, ["parameters", "goal_id"]);
  requireHostGoal(hostFacts);
  const sessionId = opaque(values.session_id, "session_id", tokenMap, ["parameters", "session_id"]);
  const normalized: JsonObject = {
    goal_id: goalId,
    session_id: sessionId,
    message: text(values.message, "message", 4000, tokenMap, ["parameters", "message"]),
  };
  if (pythonTruthy(values.client_turn_id)) {
    normalized.client_turn_id = opaque(values.client_turn_id, "client_turn_id", tokenMap, ["parameters", "client_turn_id"]);
  }
  return ok(normalized);
}

function normalizeGoalCreate(
  parameters: JsonObject,
  hostFacts: JsonObject,
  tokenMap: NumberTokenMap,
): NormalizationResult {
  const values = allowedParameters(parameters, [
    "goal_id",
    "title",
    "objective",
    "completion_criteria",
    "execution_boundary",
    "agent_id",
    "managed_agent_id",
    "workspace_ref",
    "workspace_path",
    "workspace_root_ref",
    "workspace_subpath",
    "permission",
    "heartbeat",
    "stop_condition",
    "initial_todos",
    "native_token_budget",
    "start_execution",
    "open_session",
  ]);
  const goalId = opaque(values.goal_id, "goal_id");
  if (hostFacts.goal_id_exists === true) {
    fail("goal_id already exists in the active LoopX registry");
  }
  const result: JsonObject = {
    goal_id: goalId,
    title: text(values.title, "title", 200, tokenMap, ["parameters", "title"]),
  };
  if (Object.hasOwn(values, "open_session")) {
    if (typeof values.open_session !== "boolean") {
      fail("open_session must be true or false");
    }
    if (values.open_session === false) {
      result.open_session = false;
    }
  }
  if (
    values.native_token_budget !== undefined &&
    values.native_token_budget !== null
  ) {
    const budget = values.native_token_budget;
    if (
      !isPythonIntValue(budget, tokenMap, ["parameters", "native_token_budget"]) ||
      budget < 1 ||
      budget > 999_999_999
    ) {
      fail("native_token_budget must be an explicit positive token allowance");
    }
    if (values.agent_id !== "codex") {
      fail("native continuation requires the Codex endpoint");
    }
    result.native_token_budget = budget;
  }
  for (const field of [
    "objective",
    "completion_criteria",
    "execution_boundary",
    "stop_condition",
  ] as const) {
    if (pythonTruthy(values[field])) {
      result[field] = text(values[field], field, 1000, tokenMap, ["parameters", field]);
    }
  }
  if (
    Object.hasOwn(values, "permission") ||
    Object.hasOwn(values, "start_execution") ||
    Object.hasOwn(values, "managed_agent_id")
  ) {
    Object.assign(
      result,
      rethrowDelegatedRejection(() => normalizeGoalCreationExecution(values)),
    );
  }
  if (result.open_session === false && result.start_execution === true) {
    fail("start_execution cannot be combined with open_session=false");
  }
  for (const field of ["agent_id", "workspace_ref"] as const) {
    if (pythonTruthy(values[field])) {
      result[field] = opaque(values[field], field);
    }
  }

  const workspaceFact = jsonObject(hostFacts.workspace);
  if (Object.hasOwn(values, "workspace_path") && values.workspace_path !== null) {
    if (result.open_session !== false) {
      fail("workspace_path requires open_session=false");
    }
    if (
      (values.workspace_root_ref !== undefined &&
        values.workspace_root_ref !== null) ||
      (values.workspace_subpath !== undefined &&
        values.workspace_subpath !== null)
    ) {
      fail(
        "workspace_path cannot be combined with workspace_root_ref or workspace_subpath",
      );
    }
    const rawWorkspacePath = values.workspace_path;
    if (
      typeof rawWorkspacePath !== "string" ||
      !stripPythonWhitespace(rawWorkspacePath) ||
      rawWorkspacePath.includes("\x00")
    ) {
      fail("workspace_path must be an existing absolute directory");
    }
    if (workspaceFact === null) {
      fail("workspace_path resolution is unavailable");
    }
    if (workspaceFact.status === "error") {
      fail(
        typeof workspaceFact.message === "string"
          ? workspaceFact.message
          : "workspace_path must be an existing directory",
      );
    }
    if (workspaceFact.status === "not_granted") {
      return workspaceNotGranted(
        typeof workspaceFact.message === "string"
          ? workspaceFact.message
          : "workspace_path must lie within a server-configured workspace root (--scan-path)",
      );
    }
    const expectedRef = String(workspaceFact.workspace_ref ?? "");
    if (pythonTruthy(result.workspace_ref) && result.workspace_ref !== expectedRef) {
      fail("workspace_ref does not match workspace_path");
    }
    result.workspace_ref = expectedRef;
    if (
      typeof workspaceFact.workspace_root_ref === "string" &&
      typeof workspaceFact.workspace_subpath === "string"
    ) {
      result.workspace_root_ref = workspaceFact.workspace_root_ref;
      result.workspace_subpath = workspaceFact.workspace_subpath;
    }
  } else if (
    (values.workspace_root_ref !== undefined &&
      values.workspace_root_ref !== null) ||
    (values.workspace_subpath !== undefined &&
      values.workspace_subpath !== null)
  ) {
    if (result.open_session !== false) {
      fail("workspace_subpath requires open_session=false");
    }
    if (
      values.workspace_root_ref === undefined ||
      values.workspace_root_ref === null ||
      values.workspace_subpath === undefined ||
      values.workspace_subpath === null
    ) {
      fail("workspace_root_ref and workspace_subpath must be provided together");
    }
    const rootRef = opaque(values.workspace_root_ref, "workspace_root_ref");
    validateWorkspaceSubpath(values.workspace_subpath);
    if (workspaceFact === null) {
      fail("workspace_subpath resolution is unavailable");
    }
    if (workspaceFact.status === "error") {
      fail(
        typeof workspaceFact.message === "string"
          ? workspaceFact.message
          : "workspace_subpath must be an existing directory",
      );
    }
    const expectedRef = String(workspaceFact.workspace_ref ?? "");
    if (pythonTruthy(result.workspace_ref) && result.workspace_ref !== expectedRef) {
      fail("workspace_ref does not match workspace_subpath");
    }
    result.workspace_ref = expectedRef;
    if (typeof workspaceFact.workspace_subpath === "string") {
      result.workspace_root_ref = rootRef;
      result.workspace_subpath = workspaceFact.workspace_subpath;
    }
  }

  if (pythonTruthy(result.completion_criteria) && !pythonTruthy(result.agent_id)) {
    fail("completion_criteria require the Goal's selected Agent");
  }
  if (values.heartbeat !== undefined && values.heartbeat !== null) {
    const rawHeartbeat = jsonObject(values.heartbeat);
    if (rawHeartbeat === null) {
      fail("heartbeat must be an object");
    }
    const heartbeat = allowedParameters(rawHeartbeat, [
      "enabled",
      "cadence",
      "timezone",
    ]);
    if (typeof heartbeat.enabled !== "boolean") {
      fail("heartbeat.enabled must be true or false");
    }
    const normalizedHeartbeat: JsonObject = { enabled: heartbeat.enabled };
    if (pythonTruthy(heartbeat.cadence)) {
      normalizedHeartbeat.cadence = normalizeCadence(heartbeat.cadence);
    }
    if (pythonTruthy(heartbeat.timezone)) {
      normalizedHeartbeat.timezone = text(
        heartbeat.timezone,
        "heartbeat.timezone",
        80,
        tokenMap,
        ["parameters", "heartbeat", "timezone"],
      );
    }
    result.heartbeat = normalizedHeartbeat;
  }
  if (values.initial_todos !== undefined && values.initial_todos !== null) {
    if (!Array.isArray(values.initial_todos)) {
      fail("initial_todos must be a list");
    }
    result.initial_todos = values.initial_todos
      .slice(0, 20)
      .map((item, idx) => text(item, "initial_todos", 400, tokenMap, ["parameters", "initial_todos", idx]));
  }
  return ok(result);
}

function normalizeGoalUpdate(
  parameters: JsonObject,
  hostFacts: JsonObject,
  tokenMap: NumberTokenMap,
): NormalizationResult {
  if (
    Object.hasOwn(parameters, "reason") ||
    Object.hasOwn(parameters, "source_ref") ||
    Object.hasOwn(parameters, "prepared_by")
  ) {
    const values = allowedParameters(parameters, [
      "goal_id",
      "objective",
      "reason",
      "source_ref",
      "prepared_by",
    ]);
    const goalId = opaque(values.goal_id, "goal_id", tokenMap, ["parameters", "goal_id"]);
    requireHostGoal(hostFacts);
    const actor = values.prepared_by === undefined ? null : values.prepared_by;
    if (actor !== null) {
      const registered = registeredAgentSet(hostFacts);
      if (typeof actor !== "string" || !registered.has(actor)) {
        fail("the preparing Agent must be registered for this Goal");
      }
    }
    return ok({
      goal_id: goalId,
      objective: text(values.objective, "objective", 4096, tokenMap, ["parameters", "objective"]),
      reason: text(values.reason, "reason", 1024, tokenMap, ["parameters", "reason"]),
      source_ref: text(values.source_ref, "source_ref", 256, tokenMap, ["parameters", "source_ref"]),
      prepared_by: actor,
    });
  }
  const values = allowedParameters(parameters, [
    "goal_id",
    "title",
    "objective",
    "status",
    "write_scope",
  ]);
  const goalId = opaque(values.goal_id, "goal_id", tokenMap, ["parameters", "goal_id"]);
  requireHostGoal(hostFacts);
  const keys = Object.keys(values);
  if (keys.length === 2 && keys.includes("goal_id") && keys.includes("title")) {
    const title = text(values.title, "title", 200, tokenMap, ["parameters", "title"]);
    if (typeof values.title !== "string") {
      fail("title must be bounded visible text");
    }
    requireVisiblePrintableText(title, "title");
    return ok({ goal_id: goalId, title });
  }
  const result: JsonObject = { goal_id: goalId };
  for (const field of ["title", "objective", "status"] as const) {
    if (Object.hasOwn(values, field)) {
      result[field] = pythonTruthy(values[field])
        ? text(values[field], field, 1000, tokenMap, ["parameters", field])
        : null;
    }
  }
  if (Object.hasOwn(values, "write_scope") && values.write_scope === null) {
    result.write_scope = null;
  } else if (Object.hasOwn(values, "write_scope")) {
    if (!Array.isArray(values.write_scope)) {
      fail("write_scope must be a list");
    }
    result.write_scope = values.write_scope
      .slice(0, 20)
      .map((item, idx) => text(item, "write_scope", 160, tokenMap, ["parameters", "write_scope", idx]));
  }
  if (Object.keys(result).length === 1) {
    fail("goal.update requires at least one change");
  }
  return ok(result);
}

function normalizeGoalLifecycle(
  parameters: JsonObject,
  hostFacts: JsonObject,
  tokenMap: NumberTokenMap,
): NormalizationResult {
  const values = allowedParameters(parameters, [
    "goal_id",
    "operation",
    "reason",
    "expected_state_fingerprint",
  ]);
  const goalId = opaque(values.goal_id, "goal_id", tokenMap, ["parameters", "goal_id"]);
  requireHostGoal(hostFacts);
  const operation = stripPythonWhitespace(
    pythonStrOrEmpty(values.operation, tokenMap, ["parameters", "operation"]),
  ).toLowerCase();
  if (!GOAL_LIFECYCLE_OPERATIONS.has(operation)) {
    fail("goal.lifecycle operation must be stop, resume, or delete");
  }
  if (operation === "delete" && hostFacts.goal_activation_state !== "stopped") {
    fail("stop the Goal before deleting it");
  }
  const result: JsonObject = { goal_id: goalId, operation };
  if (pythonTruthy(values.reason)) {
    result.reason = text(values.reason, "reason", 600, tokenMap, ["parameters", "reason"]);
  }
  if (Object.hasOwn(values, "expected_state_fingerprint")) {
    const fingerprint = values.expected_state_fingerprint;
    if (
      operation !== "stop" ||
      typeof fingerprint !== "string" ||
      !BARE_SHA256_PATTERN.test(fingerprint)
    ) {
      fail(
        "expected_state_fingerprint must be a SHA-256 digest for Goal Stop",
      );
    }
    result.expected_state_fingerprint = fingerprint;
  }
  return ok(result);
}

function normalizeAgentBind(
  parameters: JsonObject,
  hostFacts: JsonObject,
  tokenMap: NumberTokenMap,
): NormalizationResult {
  const values = allowedParameters(parameters, ["goal_id", "agent_id"]);
  const goalId = opaque(values.goal_id, "goal_id", tokenMap, ["parameters", "goal_id"]);
  requireHostGoal(hostFacts);
  const agentId = opaque(values.agent_id, "agent_id", tokenMap, ["parameters", "agent_id"]);
  return ok({ goal_id: goalId, agent_id: agentId });
}

function normalizeHeartbeatBind(
  parameters: JsonObject,
  hostFacts: JsonObject,
  tokenMap: NumberTokenMap,
): NormalizationResult {
  const values = allowedParameters(parameters, [
    "goal_id",
    "agent_id",
    "cadence",
    "timezone",
    "stop_condition",
    "notification_policy",
    "operation",
  ]);
  const goalId = opaque(values.goal_id, "goal_id", tokenMap, ["parameters", "goal_id"]);
  requireHostGoal(hostFacts);
  const operation = stripPythonWhitespace(
    pythonTruthy(values.operation) ? pythonStr(values.operation, tokenMap, ["parameters", "operation"]) : "bind",
  ).toLowerCase();
  if (!HEARTBEAT_OPERATIONS.has(operation)) {
    fail("heartbeat operation must be bind, edit, pause, resume, or stop");
  }
  const agentId = opaque(values.agent_id, "agent_id", tokenMap, ["parameters", "agent_id"]);
  const result: JsonObject = {
    goal_id: goalId,
    agent_id: agentId,
    operation,
  };
  if (pythonTruthy(values.cadence)) {
    result.cadence = normalizeCadence(values.cadence);
  }
  if (pythonTruthy(values.timezone)) {
    result.timezone = text(values.timezone, "timezone", 80, tokenMap, ["parameters", "timezone"]);
  }
  if (pythonTruthy(values.stop_condition)) {
    result.stop_condition = text(
      values.stop_condition,
      "stop_condition",
      160,
      tokenMap,
      ["parameters", "stop_condition"],
    ).toLowerCase();
  }
  if (pythonTruthy(values.notification_policy)) {
    result.notification_policy = opaque(
      values.notification_policy,
      "notification_policy",
      tokenMap,
      ["parameters", "notification_policy"],
    );
  }
  if (
    operation === "bind" &&
    (!pythonTruthy(result.cadence) ||
      !pythonTruthy(result.timezone) ||
      !pythonTruthy(result.stop_condition))
  ) {
    fail("heartbeat bind requires cadence, timezone, and stop_condition");
  }
  if (operation === "edit" && Object.keys(result).length === 3) {
    fail("heartbeat edit requires a configuration change");
  }
  return ok(result);
}

function normalizeTeamPlan(
  parameters: JsonObject,
  hostFacts: JsonObject,
  tokenMap: NumberTokenMap,
): NormalizationResult {
  const values = allowedParameters(parameters, [
    "goal_id",
    "plan",
    "requested_by",
  ]);
  const goalId = opaque(values.goal_id, "goal_id", tokenMap, ["parameters", "goal_id"]);
  requireHostGoal(hostFacts);
  const plan = jsonObject(values.plan);
  if (plan === null) {
    fail("team.plan requires the validated plan object");
  }
  if (pythonStrOrEmpty(plan.goal_id, tokenMap, ["parameters", "plan", "goal_id"]) !== goalId) {
    fail("team.plan Goal must match the plan's own Goal");
  }
  const supportedActionKinds = Array.isArray(hostFacts.supported_action_kinds)
    ? hostFacts.supported_action_kinds.filter(
        (item): item is string => typeof item === "string",
      )
    : [];
  const admitted = previewTeamPlan({
    plan,
    registered_agents: [...registeredAgentSet(hostFacts)],
    supported_action_kinds: supportedActionKinds,
  });
  return ok({
    goal_id: goalId,
    plan: admitted,
    requested_by: opaque(
      pythonTruthy(values.requested_by) ? values.requested_by : "owner",
      "requested_by",
      tokenMap,
      ["parameters", "requested_by"],
    ),
  });
}

function normalizeStopCondition(
  raw: unknown,
  tokenMap: NumberTokenMap,
): string {
  const rawText = text(raw, "stop_condition", 160, tokenMap, ["parameters", "stop_condition"]);
  const parsedMicros = parseTimestampMicros(rawText);
  return parsedMicros !== null
    ? utcIsoformatFromMicros(parsedMicros)
    : rawText.toLowerCase();
}

function normalizeTaskRepository(
  raw: unknown,
  tokenMap: NumberTokenMap,
): string {
  const repo = text(raw, "task_repository", 200, tokenMap, ["parameters", "task_repository"]);
  return REPO_PATTERN.test(repo) ? `git:github.com/${repo}` : repo;
}

function normalizeMonitorCreate(
  parameters: JsonObject,
  hostFacts: JsonObject,
  tokenMap: NumberTokenMap,
): NormalizationResult {
  const values = allowedParameters(parameters, [
    "goal_id",
    "agent_id",
    "target",
    "target_key",
    "task_repository",
    "cadence",
    "timezone",
    "stop_condition",
    "notification_rule",
    "signal_scope",
  ]);
  const goalId = opaque(values.goal_id, "goal_id", tokenMap, ["parameters", "goal_id"]);
  requireHostGoal(hostFacts);
  const result: JsonObject = {
    goal_id: goalId,
    agent_id: opaque(values.agent_id, "agent_id", tokenMap, ["parameters", "agent_id"]),
    target: text(values.target, "target", 400, tokenMap, ["parameters", "target"]),
    target_key: opaque(values.target_key, "target_key", tokenMap, ["parameters", "target_key"]),
    cadence: normalizeCadence(values.cadence),
    timezone: text(values.timezone, "timezone", 80, tokenMap, ["parameters", "timezone"]),
  };
  if (values.signal_scope !== undefined && values.signal_scope !== null) {
    if (jsonObject(values.signal_scope) === null) {
      fail("signal_scope must be an object");
    }
    result.signal_scope = rethrowDelegatedRejection(() =>
      normalizeStewardSignalMonitorScope(values.signal_scope),
    );
  }
  if (pythonTruthy(values.task_repository)) {
    result.task_repository = normalizeTaskRepository(values.task_repository, tokenMap);
  }
  if (pythonTruthy(values.stop_condition)) {
    result.stop_condition = normalizeStopCondition(values.stop_condition, tokenMap);
  }
  if (pythonTruthy(values.notification_rule)) {
    result.notification_rule = text(
      values.notification_rule,
      "notification_rule",
      400,
      tokenMap,
      ["parameters", "notification_rule"],
    );
  }
  return ok(result);
}

function normalizeMonitorUpdate(
  parameters: JsonObject,
  hostFacts: JsonObject,
  tokenMap: NumberTokenMap,
): NormalizationResult {
  const values = allowedParameters(parameters, [
    "goal_id",
    "todo_id",
    "agent_id",
    "operation",
    "target",
    "target_key",
    "task_repository",
    "cadence",
    "stop_condition",
    "session_id",
    "endpoint_id",
    "signal_scope",
    "claim_operation_id",
  ]);
  const goalId = opaque(values.goal_id, "goal_id", tokenMap, ["parameters", "goal_id"]);
  requireHostGoal(hostFacts);
  const operation = stripPythonWhitespace(
    pythonStrOrEmpty(values.operation, tokenMap, ["parameters", "operation"]),
  ).toLowerCase();
  if (!MONITOR_UPDATE_OPERATIONS.has(operation)) {
    fail(
      "monitor.update operation must be pause, resume, stop, run_now, or edit",
    );
  }
  const result: JsonObject = {
    goal_id: goalId,
    todo_id: opaque(values.todo_id, "todo_id", tokenMap, ["parameters", "todo_id"]),
    agent_id: opaque(values.agent_id, "agent_id", tokenMap, ["parameters", "agent_id"]),
    operation,
  };
  if (values.signal_scope !== undefined && values.signal_scope !== null) {
    if (jsonObject(values.signal_scope) === null) {
      fail("signal_scope must be an object");
    }
    result.signal_scope = rethrowDelegatedRejection(() =>
      normalizeStewardSignalMonitorScope(values.signal_scope),
    );
  }
  let postHostChecks: JsonObject | undefined;
  if (pythonTruthy(values.endpoint_id)) {
    const endpointId = opaque(values.endpoint_id, "endpoint_id", tokenMap, ["parameters", "endpoint_id"]);
    result.endpoint_id = endpointId;
    postHostChecks = { resolve_endpoint_agent: { goal_id: goalId, endpoint_id: endpointId } };
  }
  if (pythonTruthy(values.target)) {
    result.target = text(values.target, "target", 400, tokenMap, ["parameters", "target"]);
  }
  if (pythonTruthy(values.target_key)) {
    result.target_key = opaque(values.target_key, "target_key", tokenMap, ["parameters", "target_key"]);
  }
  if (pythonTruthy(values.task_repository)) {
    result.task_repository = normalizeTaskRepository(values.task_repository, tokenMap);
  }
  if (pythonTruthy(values.cadence)) {
    result.cadence = normalizeCadence(values.cadence);
  }
  if (pythonTruthy(values.stop_condition)) {
    result.stop_condition = normalizeStopCondition(values.stop_condition, tokenMap);
  }
  if (pythonTruthy(values.session_id)) {
    result.session_id = opaque(values.session_id, "session_id", tokenMap, ["parameters", "session_id"]);
  }
  if (operation === "edit" && Object.keys(result).length === 4) {
    fail(
      "monitor edit requires target, target_key, cadence, stop_condition, or signal_scope",
    );
  }
  if (Object.hasOwn(values, "claim_operation_id")) {
    const claim = values.claim_operation_id;
    if (operation !== "edit" || typeof claim !== "string") {
      fail(
        "claim_operation_id requires a monitor edit and an opaque claim reference",
      );
    }
    result.claim_operation_id = opaque(claim, "claim_operation_id", tokenMap, ["parameters", "claim_operation_id"]);
  }
  return ok(result, postHostChecks);
}

function normalizePrMerge(
  parameters: JsonObject,
  tokenMap: NumberTokenMap,
): NormalizationResult {
  const values = allowedParameters(parameters, [
    "repository",
    "pr_number",
    "merge_method",
    "admin_bypass",
    "head_oid",
    "base_ref",
    "pr_url",
    "approval_review",
    "bypassed_gates",
  ]);
  const repository = stripPythonWhitespace(pythonStrOrEmpty(values.repository, tokenMap, ["parameters", "repository"]));
  if (!REPO_PATTERN.test(repository)) {
    fail("pr.merge repository must be <owner>/<repo>");
  }
  const rawNum = values.pr_number;
  if (
    !isPythonIntValue(rawNum, tokenMap, ["parameters", "pr_number"]) ||
    rawNum < 1
  ) {
    fail("pr.merge pr_number must be a positive integer");
  }
  const method = stripPythonWhitespace(
    pythonTruthy(values.merge_method) ? pythonStr(values.merge_method, tokenMap, ["parameters", "merge_method"]) : "squash",
  ).toLowerCase();
  if (!PR_MERGE_METHODS.has(method)) {
    fail("pr.merge merge_method must be squash, merge, or rebase");
  }
  const adminBypass = Object.hasOwn(values, "admin_bypass")
    ? values.admin_bypass
    : false;
  if (typeof adminBypass !== "boolean") {
    fail("pr.merge admin_bypass must be true or false");
  }
  const result: JsonObject = {
    repository,
    pr_number: rawNum,
    merge_method: method,
    admin_bypass: adminBypass,
  };
  for (const [field, limit] of [
    ["head_oid", 80],
    ["base_ref", 160],
    ["pr_url", 300],
  ] as const) {
    if (values[field] !== undefined && values[field] !== null) {
      result[field] = text(values[field], field, limit, tokenMap, ["parameters", field]);
    }
  }
  if (values.approval_review !== undefined && values.approval_review !== null) {
    const review = jsonObject(values.approval_review);
    if (review === null) {
      fail("pr.merge approval_review must be an object");
    }
    result.approval_review = { ...review };
  }
  if (values.bypassed_gates !== undefined && values.bypassed_gates !== null) {
    if (
      !Array.isArray(values.bypassed_gates) ||
      values.bypassed_gates.some((item) => typeof item !== "string")
    ) {
      fail("pr.merge bypassed_gates must be a list of gate labels");
    }
    result.bypassed_gates = values.bypassed_gates
      .map((item) => stripPythonWhitespace(item))
      .filter((item) => item.length > 0);
  }
  return ok(result);
}

function normalizeGateResolve(
  parameters: JsonObject,
  hostFacts: JsonObject,
  tokenMap: NumberTokenMap,
): NormalizationResult {
  const values = allowedParameters(parameters, [
    "goal_id",
    "todo_id",
    "decision",
    "note",
    "agent_id",
  ]);
  const goalId = opaque(values.goal_id, "goal_id", tokenMap, ["parameters", "goal_id"]);
  requireHostGoal(hostFacts);
  const decision = stripPythonWhitespace(
    pythonStrOrEmpty(values.decision, tokenMap, ["parameters", "decision"]),
  ).toLowerCase();
  if (!GATE_DECISIONS.has(decision)) {
    fail("gate decision must be approve, reject, cancel, or defer");
  }
  const result: JsonObject = {
    goal_id: goalId,
    todo_id: opaque(values.todo_id, "todo_id", tokenMap, ["parameters", "todo_id"]),
    decision,
  };
  if (pythonTruthy(values.note)) {
    result.note = text(values.note, "note", 600, tokenMap, ["parameters", "note"]);
  }
  if (pythonTruthy(values.agent_id)) {
    result.agent_id = opaque(values.agent_id, "agent_id", tokenMap, ["parameters", "agent_id"]);
  }
  return ok(result);
}

/** Coarse-grained Effect runtime handler for `chat.action.normalize`. */
export function normalizeChatAction(params: JsonObject): NormalizationResult {
  const actionKind = typeof params.action_kind === "string" ? params.action_kind : "";
  const parameters = requireJsonObject(params.parameters, "parameters");
  const hostFacts = jsonObject(params.host_facts) ?? {};
  const tokenMap = buildNumberTokenMap(params, params.source_number_tokens);

  switch (actionKind) {
    case "goal.acceptance.check":
      return normalizeGoalAcceptanceCheck(parameters, hostFacts);
    case "operation.execute":
      return normalizeOperationExecute(parameters, hostFacts, tokenMap);
    case "todo.create":
      return normalizeTodoCreate(parameters, hostFacts, tokenMap);
    case "todo.update":
      return normalizeTodoUpdate(parameters, hostFacts, tokenMap);
    case "run.correct":
      return normalizeRunCorrect(parameters, hostFacts, tokenMap);
    case "goal.create":
      return normalizeGoalCreate(parameters, hostFacts, tokenMap);
    case "goal.update":
      return normalizeGoalUpdate(parameters, hostFacts, tokenMap);
    case "goal.lifecycle":
      return normalizeGoalLifecycle(parameters, hostFacts, tokenMap);
    case "agent.bind":
      return normalizeAgentBind(parameters, hostFacts, tokenMap);
    case "heartbeat.bind":
      return normalizeHeartbeatBind(parameters, hostFacts, tokenMap);
    case "team.plan":
      return normalizeTeamPlan(parameters, hostFacts, tokenMap);
    case "monitor.create":
      return normalizeMonitorCreate(parameters, hostFacts, tokenMap);
    case "monitor.update":
      return normalizeMonitorUpdate(parameters, hostFacts, tokenMap);
    case "pr.merge":
      return normalizePrMerge(parameters, tokenMap);
    case "gate.resolve":
      return normalizeGateResolve(parameters, hostFacts, tokenMap);
    default:
      fail(`unsupported action_kind: ${actionKind}`);
  }
}
