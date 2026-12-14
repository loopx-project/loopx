/**
 * TypeScript single-authority policy for read-only `goal_channel_projection_v0`
 * redaction, compaction, gate projection, and frontstage payload assembly.
 */

import {
  compactPythonWhitespace,
  isPythonWhitespaceCode,
} from "../coordination/python_whitespace.ts";
import type {JsonObject} from "../runtime_decode.ts";

type JsonValue = unknown;
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";

export const CHANNEL_PROJECTION_SCHEMA = "goal_channel_projection_v0";

const CHANNEL_RAW_MATERIAL_KEY_HINTS = [
  "credential",
  "local_path",
  "log",
  "raw",
  "secret",
  "stderr",
  "stdout",
  "token",
  "trace",
  "transcript",
] as const;

const CHANNEL_PRIVATE_VALUE_HINTS = [
  "/" + "private/",
  "/" + "users/",
  "credential" + "-value",
  "secret" + "-value",
  "token" + "-value",
] as const;

const CHANNEL_PRIVATE_DOC_HOST = ["byte" + "dance", "lark" + "office"].join(".");
const CHANNEL_PRIVATE_TEXT_MARKERS: readonly string[] = [
  CHANNEL_PRIVATE_DOC_HOST,
  ...CHANNEL_PRIVATE_VALUE_HINTS,
];

const CLOSED_STATUS_VALUES = new Set(["done", "closed", "resolved"]);

const COORDINATION_OBSERVATION_KEYS = [
  "status",
  "source_authority",
  "provider_revision",
  "observed_at",
  "legacy_fallback_used",
  "total_count",
  "truncated",
  "display_limit",
  "todo_count",
  "lease_count",
] as const;

const TODO_CANDIDATE_KEYS = [
  "first_open_items",
  "first_executable_items",
  "open_items",
  "backlog_items",
  "items",
] as const;

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isPythonTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === "") {
    return false;
  }
  if (typeof value === "number") {
    return value !== 0 && !Number.isNaN(value);
  }
  if (Array.isArray(value)) {
    return value.length > 0;
  }
  if (isPlainObject(value)) {
    return Object.keys(value).length > 0;
  }
  return true;
}

function pyStr(value: unknown): string {
  if (value === null || value === undefined) {
    return "None";
  }
  if (typeof value === "string") {
    return value;
  }
  if (typeof value === "boolean") {
    return value ? "True" : "False";
  }
  if (typeof value === "number") {
    return String(value);
  }
  return JSON.stringify(value);
}

function unicodeCompare(left: string, right: string): number {
  return left < right ? -1 : left > right ? 1 : 0;
}

function mappingOrEmpty(value: unknown): JsonObject {
  return isPlainObject(value) ? value : {};
}

function projectAssetOf(statusItem: JsonObject): JsonObject {
  const asset = statusItem.project_asset;
  return isPlainObject(asset) ? asset : {};
}

function interactionChannelOf(interaction: unknown, key: string): JsonObject {
  if (!isPlainObject(interaction)) {
    return {};
  }
  const channel = interaction[key];
  return isPlainObject(channel) ? channel : {};
}

export function isPrivateChannelValue(value: unknown): boolean {
  const lowered = pyStr(value).toLowerCase();
  return CHANNEL_PRIVATE_TEXT_MARKERS.some((marker) => lowered.includes(marker));
}

function rstripPythonWhitespace(value: string): string {
  let end = value.length;
  while (end > 0 && isPythonWhitespaceCode(value.charCodeAt(end - 1))) {
    end -= 1;
  }
  return end === value.length ? value : value.slice(0, end);
}

export function compactChannelText(value: unknown, limit = 180): string | null {
  if (value === null || value === undefined || isPrivateChannelValue(value)) {
    return null;
  }
  const text = compactPythonWhitespace(pyStr(value));
  if (!text) {
    return null;
  }
  const chars = Array.from(text);
  if (chars.length <= limit) {
    return text;
  }
  const prefix = rstripPythonWhitespace(chars.slice(0, Math.max(0, limit - 1)).join(""));
  return `${prefix}...`;
}

function firstText(values: readonly unknown[], limit = 180): string | null {
  for (const value of values) {
    const text = compactChannelText(value, limit);
    if (text) {
      return text;
    }
  }
  return null;
}

function copyCompactTextFields(
  target: JsonObject,
  source: JsonObject,
  keys: readonly string[],
  limit: number,
): void {
  for (const key of keys) {
    const value = compactChannelText(source[key], limit);
    if (value !== null) {
      target[key] = value;
    }
  }
}

export function collectRawMaterialKeys(values: readonly unknown[]): string[] {
  const keys = new Set<string>();
  const visit = (value: unknown): void => {
    if (isPlainObject(value)) {
      for (const [rawKey, child] of Object.entries(value)) {
        const keyStr = String(rawKey);
        const lowered = keyStr.toLowerCase();
        if (
          CHANNEL_RAW_MATERIAL_KEY_HINTS.some((hint) => lowered.includes(hint)) ||
          isPrivateChannelValue(child)
        ) {
          keys.add(keyStr);
        }
        visit(child);
      }
    } else if (Array.isArray(value)) {
      for (const child of value) {
        visit(child);
      }
    }
  };
  for (const value of values) {
    visit(value);
  }
  return [...keys].sort(unicodeCompare);
}

export function buildSourceRefs(
  statusPayload: JsonObject,
  projectAsset: JsonObject,
  runHistoryGoal: JsonObject,
  reviewPacket: JsonObject,
): JsonObject {
  const latestRuns = Array.isArray(runHistoryGoal.latest_runs) ? runHistoryGoal.latest_runs : [];
  const latestRun = latestRuns.length > 0 && isPlainObject(latestRuns[0]) ? latestRuns[0] : {};
  return {
    status_generated_at: firstText(
      [statusPayload.generated_at, projectAsset.status_generated_at],
      80,
    ),
    active_state_updated_at: firstText(
      [
        projectAsset.state_updated_at,
        projectAsset.active_state_updated_at,
        statusPayload.state_updated_at,
      ],
      80,
    ),
    latest_run_generated_at: firstText([latestRun.generated_at], 80),
    review_packet_generated_at: firstText(
      [reviewPacket.generated_at, reviewPacket.created_at],
      80,
    ),
    event_ledger_source: "run_history",
  };
}

export function compactQuota(quotaPayload: JsonObject, projectAsset: JsonObject): JsonObject {
  let source = isPlainObject(quotaPayload.quota) ? quotaPayload.quota : {};
  if (Object.keys(source).length === 0 && isPlainObject(projectAsset.quota)) {
    source = projectAsset.quota;
  }
  const compact: JsonObject = {};
  copyCompactTextFields(
    compact,
    source,
    ["state", "reason", "spend_policy", "spent_slots", "allowed_slots"],
    220,
  );
  return compact;
}

export function todoCandidates(summary: JsonObject): JsonObject[] {
  for (const key of TODO_CANDIDATE_KEYS) {
    const values = summary[key];
    if (Array.isArray(values) && values.length > 0) {
      return values.filter(isPlainObject).map((item) => ({...item}));
    }
  }
  return [];
}

export function compactTodo(item: JsonObject): JsonObject | null {
  const title = firstText([item.title, item.text], 220);
  if (!title) {
    return null;
  }
  const compact: JsonObject = {
    title,
    status: firstText([item.status], 40) ?? "open",
  };
  copyCompactTextFields(
    compact,
    item,
    [
      "todo_id",
      "priority",
      "claimed_by",
      "bound_agent",
      "goal_bound",
      "task_class",
      "action_kind",
      "task_repository",
    ],
    120,
  );
  return compact;
}

export function compactTodos(projectAsset: JsonObject, role: string): JsonObject[] {
  const summary = projectAsset[`${role}_todos`];
  if (!isPlainObject(summary)) {
    return [];
  }
  const compact: JsonObject[] = [];
  for (const item of todoCandidates(summary)) {
    const todo = compactTodo(item);
    if (todo !== null) {
      compact.push(todo);
    }
  }
  return compact;
}

export function userGateTodosOf(userTodos: readonly JsonObject[]): JsonObject[] {
  return userTodos
    .filter(
      (todo) =>
        todo.task_class === "user_gate" &&
        !(typeof todo.status === "string" && CLOSED_STATUS_VALUES.has(todo.status)),
    )
    .map((todo) => ({...todo}));
}

export function openGatesOf(params: {
  quotaPayload: JsonObject;
  projectAsset: JsonObject;
  userTodos: readonly JsonObject[];
  userChannel?: JsonObject | null;
  userGateTodos?: readonly JsonObject[] | null;
}): JsonObject[] {
  const {quotaPayload, projectAsset, userTodos} = params;
  const gates: JsonObject[] = [];
  const resolvedUserGates =
    params.userGateTodos !== undefined && params.userGateTodos !== null
      ? params.userGateTodos.map((item) => ({...item}))
      : userGateTodosOf(userTodos);
  const rawGates = projectAsset.open_gates;
  if (Array.isArray(rawGates)) {
    for (const gate of rawGates) {
      if (!isPlainObject(gate)) {
        continue;
      }
      const status = firstText([gate.status, gate.state], 80);
      if (status === null || CLOSED_STATUS_VALUES.has(status)) {
        continue;
      }
      const compact: JsonObject = {
        gate_id: firstText([gate.gate_id, gate.id], 120) ?? "gate",
        kind: firstText([gate.kind, gate.type], 80) ?? "operator_gate",
        status: status || "open",
      };
      if (Array.isArray(gate.blocks)) {
        const blocks: string[] = [];
        for (const item of gate.blocks) {
          const text = compactChannelText(item, 120);
          if (text) {
            blocks.push(text);
          }
        }
        compact.blocks = blocks;
      }
      gates.push(compact);
    }
  }
  const resolvedUserChannel =
    params.userChannel !== undefined && params.userChannel !== null
      ? params.userChannel
      : interactionChannelOf(quotaPayload.interaction_contract, "user_channel");
  const actionRequired = resolvedUserChannel.action_required === true;
  if ((actionRequired || resolvedUserGates.length > 0) && gates.length === 0) {
    const blockingTodos = resolvedUserGates.length > 0 ? resolvedUserGates : userTodos;
    gates.push({
      gate_id: actionRequired
        ? "interaction_contract_user_channel"
        : "project_asset_user_gate_todos",
      kind: actionRequired ? "user_channel" : "user_todo",
      status: "action_required",
      blocks: blockingTodos.map((todo) => {
        const label = isPythonTruthy(todo.todo_id)
          ? todo.todo_id
          : isPythonTruthy(todo.title)
            ? todo.title
            : "user_todo";
        return pyStr(label);
      }),
    });
  }
  return gates;
}

export function compactCoordinationEntry(item: JsonObject): JsonObject {
  const row: JsonObject = {};
  copyCompactTextFields(
    row,
    item,
    ["todo_id", "owner_agent", "claimed_by", "lease_until", "expires_at", "status", "reason"],
    120,
  );
  for (const key of ["lease_version", "lease_epoch"] as const) {
    const val = item[key];
    if (typeof val === "number" && Number.isInteger(val)) {
      row[key] = val;
    }
  }
  if (Array.isArray(item.write_scope)) {
    const writeScope: string[] = [];
    for (const value of item.write_scope) {
      const text = compactChannelText(value, 120);
      if (text) {
        writeScope.push(text);
      }
    }
    row.write_scope = writeScope;
  }
  return row;
}

export function compactArtifacts(artifacts: unknown): JsonObject[] {
  if (!Array.isArray(artifacts) || artifacts.length === 0) {
    return [];
  }
  const compact: JsonObject[] = [];
  for (const item of artifacts) {
    if (!isPlainObject(item)) {
      continue;
    }
    const artifact: JsonObject = {};
    copyCompactTextFields(artifact, item, ["kind", "label", "path", "run_id"], 160);
    if (Object.keys(artifact).length > 0) {
      compact.push(artifact);
    }
  }
  return compact;
}

export function recentEventsOf(runHistoryGoal: JsonObject): JsonObject[] {
  const runs = Array.isArray(runHistoryGoal.latest_runs) ? runHistoryGoal.latest_runs : [];
  const events: JsonObject[] = [];
  for (const run of runs.slice(0, 5)) {
    if (!isPlainObject(run)) {
      continue;
    }
    const event: JsonObject = {};
    copyCompactTextFields(event, run, ["generated_at", "classification"], 160);
    const summary = firstText([run.health_check, run.recommended_action], 260);
    if (summary) {
      event.summary = summary;
    }
    if (Object.keys(event).length > 0) {
      events.push(event);
    }
  }
  return events;
}

export function sourceWarningsOf(rawKeys: readonly string[]): JsonObject[] {
  if (rawKeys.length === 0) {
    return [];
  }
  return [
    {
      kind: "raw_or_private_material_omitted",
      key_names: [...rawKeys],
      message:
        "raw/private-looking fields were omitted; inspect the compact source references instead of copying raw material into the frontstage channel projection",
    },
  ];
}

export function buildGoalChannelProjection(params: JsonObject): JsonObject {
  const goalId = pyStr(params.goal_id);
  const statusItem = mappingOrEmpty(params.status_item);
  const statusPayload = mappingOrEmpty(params.status_payload);
  const quotaPayload = mappingOrEmpty(params.quota_payload);
  const runHistoryGoal = mappingOrEmpty(params.run_history_goal);
  const reviewPacket = mappingOrEmpty(params.review_packet);
  const artifacts = Array.isArray(params.artifacts) ? params.artifacts : [];
  const activeLeases = Array.isArray(params.active_leases) ? params.active_leases : [];
  const generatedAt = params.generated_at ?? null;
  const observation = mappingOrEmpty(params.observation);
  const coordinationAuthority = (params.coordination_authority ?? {}) as JsonValue;

  const projectAsset = projectAssetOf(statusItem);
  const userTodos = compactTodos(projectAsset, "user");
  const agentTodos = compactTodos(projectAsset, "agent");
  const rawKeys = collectRawMaterialKeys([
    statusItem,
    statusPayload,
    quotaPayload,
    runHistoryGoal,
    reviewPacket,
    artifacts,
    activeLeases,
  ]);

  const interaction = quotaPayload.interaction_contract;
  const userChannel = interactionChannelOf(interaction, "user_channel");
  const agentChannel = interactionChannelOf(interaction, "agent_channel");
  const userGateTodos = userGateTodosOf(userTodos);
  const sourceWarnings = sourceWarningsOf(rawKeys);

  const rawEntries = Array.isArray(observation.entries) ? observation.entries : [];

  const decisionFrame: JsonObject = {
    user_action_required:
      isPythonTruthy(userChannel.action_required) || userGateTodos.length > 0,
    agent_action_required: isPythonTruthy(agentChannel.must_attempt),
    quiet_noop_allowed: isPythonTruthy(agentChannel.quiet_noop_allowed),
  };
  const truthContract: JsonObject = {
    event_ledger_is_source_of_truth: true,
    projection_is_writable: false,
    write_authority: "none",
    recompute_rule:
      "refresh from LoopX status/quota/run history; do not edit the channel projection as project truth",
  };

  const projection: JsonObject = {
    schema_version: CHANNEL_PROJECTION_SCHEMA,
    goal_id: goalId,
    mode: "read_only",
    generated_at: compactChannelText(generatedAt, 80),
    display_name: compactChannelText(runHistoryGoal.display_name, 200) ?? firstText(
      [
        projectAsset.display_name,
        statusItem.display_name,
        statusItem.domain,
        goalId,
      ],
      120,
    ),
    source_refs: buildSourceRefs(statusPayload, projectAsset, runHistoryGoal, reviewPacket),
    waiting_on: firstText([statusItem.waiting_on, quotaPayload.waiting_on], 80),
    latest_status: firstText([statusItem.status, quotaPayload.status], 160),
    next_action: firstText(
      [quotaPayload.recommended_action, projectAsset.next_action, statusItem.recommended_action],
      260,
    ),
    decision_frame: decisionFrame,
    quota: compactQuota(quotaPayload, projectAsset),
    user_todos: userTodos,
    agent_todos: agentTodos,
    open_gates: openGatesOf({
      quotaPayload,
      projectAsset,
      userTodos,
      userChannel,
      userGateTodos,
    }),
    artifacts: compactArtifacts(artifacts),
    active_leases: rawEntries
      .filter(isPlainObject)
      .map((row) => compactCoordinationEntry(row)),
    coordination_authority: coordinationAuthority,
    recent_events: recentEventsOf(runHistoryGoal),
    source_warnings: sourceWarnings,
    truth_contract: truthContract,
  };

  if (Object.prototype.hasOwnProperty.call(observation, "source_authority")) {
    const coordObs: JsonObject = {};
    for (const key of COORDINATION_OBSERVATION_KEYS) {
      if (Object.prototype.hasOwnProperty.call(observation, key)) {
        coordObs[key] = observation[key] as JsonValue;
      }
    }
    projection.coordination_observation = coordObs;
  }

  if (observation.status !== "loaded") {
    sourceWarnings.push({
      kind: "coordination_unavailable",
      message:
        "Task ownership could not be read; an empty list does not prove that no task is owned.",
    });
  } else if (observation.truncated === true) {
    sourceWarnings.push({
      kind: "coordination_truncated",
      message:
        "Ownership display is limited to 100 entries; diagnostics are shown first. Read the full task/lease state before acting.",
    });
  }

  const filtered: JsonObject = {};
  for (const [key, value] of Object.entries(projection)) {
    if (value !== null && value !== undefined) {
      filtered[key] = value;
    }
  }
  return filtered;
}

export function evaluateGoalChannelProjectionPolicy(params: JsonObject): JsonObject {
  const operation = typeof params.operation === "string" ? params.operation : "";
  switch (operation) {
    case "build_goal_channel_projection":
      return {result: buildGoalChannelProjection(params)};
    case "source_refs":
      return {
        result: buildSourceRefs(
          mappingOrEmpty(params.status_payload),
          mappingOrEmpty(params.project_asset),
          mappingOrEmpty(params.run_history_goal),
          mappingOrEmpty(params.review_packet),
        ),
      };
    case "compact_quota":
      return {
        result: compactQuota(
          mappingOrEmpty(params.quota_payload),
          mappingOrEmpty(params.project_asset),
        ),
      };
    case "todo_candidates":
      return {result: todoCandidates(mappingOrEmpty(params.summary))};
    case "compact_todo":
      return {result: compactTodo(mappingOrEmpty(params.item))};
    case "compact_todos":
      return {
        result: compactTodos(
          mappingOrEmpty(params.project_asset),
          typeof params.role === "string" ? params.role : "",
        ),
      };
    case "user_gate_todos":
      return {
        result: userGateTodosOf(
          Array.isArray(params.user_todos) ? params.user_todos.filter(isPlainObject) : [],
        ),
      };
    case "open_gates":
      return {
        result: openGatesOf({
          quotaPayload: mappingOrEmpty(params.quota_payload),
          projectAsset: mappingOrEmpty(params.project_asset),
          userTodos: Array.isArray(params.user_todos)
            ? params.user_todos.filter(isPlainObject)
            : [],
          userChannel:
            params.user_channel === undefined || params.user_channel === null
              ? null
              : mappingOrEmpty(params.user_channel),
          userGateTodos:
            params.user_gate_todos === undefined || params.user_gate_todos === null
              ? null
              : Array.isArray(params.user_gate_todos)
                ? params.user_gate_todos.filter(isPlainObject)
                : [],
        }),
      };
    case "compact_coordination_entry":
      return {result: compactCoordinationEntry(mappingOrEmpty(params.item))};
    case "compact_artifacts":
      return {result: compactArtifacts(params.artifacts)};
    case "recent_events":
      return {result: recentEventsOf(mappingOrEmpty(params.run_history_goal))};
    case "source_warnings":
      return {
        result: sourceWarningsOf(
          Array.isArray(params.raw_keys) ? params.raw_keys.map((key) => String(key)) : [],
        ),
      };
    default:
      throw new EffectRuntimeRequestError(
        `unsupported goal channel projection operation: ${operation}`,
      );
  }
}
