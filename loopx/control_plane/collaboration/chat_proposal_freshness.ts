/** Freshness projection for expired and superseded Core Chat action proposals.
 *
 * Pure decision owner: Python supplies proposal records, canonical monitor
 * Todo observations, `source_number_tokens`, and the current clock timestamp.
 * Routine observation/poll clocks (`updated_at`, `last_checked_at`,
 * `next_due_at`, `last_actor_agent_id`, `last_result_hash`, `reason`) are
 * intentionally excluded from the semantic config digest so a no-change
 * `quota monitor-poll` never hides a pending edit or its recovery path.
 */

import { createHash } from "node:crypto";
import type { JsonObject } from "../effect_program.ts";
import { authorityUnicodeCompare } from "../coordination/authority_store_codec.ts";
import { stripPythonWhitespace } from "../coordination/python_whitespace.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  jsonObject,
  requireJsonObject,
  sourceNumberTokens,
} from "../runtime_decode.ts";
import { parseTodoTimestampMicros } from "../runtime_timestamp.ts";

export const MONITOR_SEMANTIC_CONFIG_FIELDS: readonly string[] = [
  "text",
  "status",
  "done",
  "archive_state",
  "target_key",
  "cadence",
  "watch_only",
  "expires_at",
  "resume_when",
  "task_repository",
  "claimed_by",
  "priority",
  "material_change_generation",
];

const CLOSED_TODO_STATUSES: ReadonlySet<string> = new Set([
  "done",
  "cancelled",
  "closed",
]);

const EXACT_INT_MARKER = Symbol("exactInt");
type ExactInt = { readonly [EXACT_INT_MARKER]: string };

function isExactInt(value: unknown): value is ExactInt {
  return typeof value === "object" && value !== null && EXACT_INT_MARKER in value;
}

function exactInt(digits: string): ExactInt {
  return { [EXACT_INT_MARKER]: digits };
}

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

function isFloatToken(token: string): boolean {
  return (
    token.includes(".") ||
    token.includes("e") ||
    token.includes("E") ||
    token === "-0"
  );
}

function pythonBool(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === 0 || value === "") {
    return false;
  }
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value).length > 0;
  return Boolean(value);
}

function pythonStr(value: unknown): string {
  if (value === null || value === undefined) return "None";
  if (value === true) return "True";
  if (value === false) return "False";
  if (typeof value === "string") return value;
  return String(value);
}

function normalizeOptionalBool(value: unknown): boolean | null {
  if (typeof value === "boolean") return value;
  if (typeof value === "string") {
    const lowered = stripPythonWhitespace(value).toLowerCase();
    if (lowered === "true") return true;
    if (lowered === "false") return false;
  }
  return null;
}

function normalizeGeneration(
  value: unknown,
  rawToken: string | undefined,
): number | string | ExactInt {
  if (value === null || value === undefined || value === "") return 0;
  if (typeof value === "boolean") return value ? 1 : 0;
  if (typeof value === "number") {
    if (rawToken !== undefined) {
      // Python `_normalize_generation` checks `isinstance(value, int)` only.
      // Integral/scientific floats (e.g. `2.0`, `-0.0`, `1e-05`) fall through to `str(value)`.
      if (isFloatToken(rawToken)) return rawToken;
      return exactInt(rawToken);
    }
    if (Number.isInteger(value)) return value;
    return String(value);
  }
  if (typeof value === "string") {
    const stripped = stripPythonWhitespace(value);
    if (!stripped) return 0;
    if (/^[+-]?\d(?:_?\d)*$/.test(stripped)) {
      return exactInt(BigInt(stripped.replaceAll("_", "")).toString());
    }
    return stripped;
  }
  return pythonStr(value);
}

function stringifyEnsureAsciiCanonical(
  value: unknown,
  tokenMap: ReadonlyMap<string, string>,
  path: (string | number)[],
): string {
  if (isExactInt(value)) return value[EXACT_INT_MARKER];
  if (value === null || value === undefined) return "null";
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") {
    const token = tokenMap.get(JSON.stringify(path));
    if (token !== undefined) return token;
    return Number.isFinite(value)
      ? JSON.stringify(value)
      : JSON.stringify(String(value));
  }
  if (typeof value === "string") {
    return JSON.stringify(value).replace(
      /[\u0080-\uffff]/g,
      (char) => `\\u${char.charCodeAt(0).toString(16).padStart(4, "0")}`,
    );
  }
  if (Array.isArray(value)) {
    return `[${value
      .map((item, index) => stringifyEnsureAsciiCanonical(item, tokenMap, [...path, index]))
      .join(",")}]`;
  }
  if (typeof value === "object") {
    const record = value as Record<string, unknown>;
    const keys = Object.keys(record).sort(authorityUnicodeCompare);
    return `{${keys
      .map(
        (key) =>
          `${stringifyEnsureAsciiCanonical(key, tokenMap, path)}:${stringifyEnsureAsciiCanonical(record[key], tokenMap, [...path, key])}`,
      )
      .join(",")}}`;
  }
  return stringifyEnsureAsciiCanonical(String(value), tokenMap, path);
}

/** Digest only semantic monitor configuration fields (excluding poll clocks).
 * Matches Python `json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)`.
 */
export function monitorSemanticConfigDigest(
  todo: JsonObject,
  options?: {
    tokenMap?: ReadonlyMap<string, string>;
    basePath?: (string | number)[];
  },
): string {
  const tokenMap = options?.tokenMap ?? new Map<string, string>();
  const basePath = options?.basePath ?? [];
  const payload: Record<string, unknown> = {};
  for (const field of MONITOR_SEMANTIC_CONFIG_FIELDS) {
    const value = Object.hasOwn(todo, field) ? todo[field] : undefined;
    const fieldPathKey = JSON.stringify([...basePath, field]);
    const rawToken = tokenMap.get(fieldPathKey);
    if (field === "material_change_generation") {
      payload[field] = normalizeGeneration(value, rawToken);
    } else if (field === "done") {
      payload[field] = pythonBool(value);
    } else if (field === "archive_state") {
      payload[field] = stripPythonWhitespace(
        pythonBool(value) ? pythonStr(value) : "active",
      ).toLowerCase();
    } else if (field === "watch_only") {
      payload[field] = normalizeOptionalBool(value);
    } else if (field === "target_key") {
      if (typeof value === "string") {
        payload[field] = stripPythonWhitespace(value) || null;
      } else {
        payload[field] = value === undefined ? null : value;
      }
    } else {
      payload[field] = value === undefined ? null : value;
    }
  }
  const encoded = stringifyEnsureAsciiCanonical(payload, tokenMap, basePath);
  return createHash("sha256").update(encoded, "utf8").digest("hex");
}

function parseTimestampMicros(value: unknown): bigint | null {
  if (typeof value !== "string") return null;
  const trimmed = stripPythonWhitespace(value);
  if (!trimmed) return null;
  return parseTodoTimestampMicros(trimmed);
}

/** Return supersession detail if the target monitor actually changed beyond a poll. */
export function monitorSupersededReason(
  todo: JsonObject,
  options: {
    expectedConfigDigest: string | null;
    createdMicros: bigint;
    tokenMap?: ReadonlyMap<string, string>;
    basePath?: (string | number)[];
  },
): "target_todo_closed" | "monitor_config_changed" | "non_poll_todo_update" | null {
  const status = stripPythonWhitespace(
    pythonBool(todo.status) ? pythonStr(todo.status) : "",
  ).toLowerCase();
  const archiveState = stripPythonWhitespace(
    pythonBool(todo.archive_state) ? pythonStr(todo.archive_state) : "active",
  ).toLowerCase();
  if (
    todo.done === true ||
    CLOSED_TODO_STATUSES.has(status) ||
    (archiveState !== "" && archiveState !== "active")
  ) {
    return "target_todo_closed";
  }
  if (options.expectedConfigDigest) {
    return monitorSemanticConfigDigest(todo, {
      tokenMap: options.tokenMap,
      basePath: options.basePath,
    }) !== options.expectedConfigDigest
      ? "monitor_config_changed"
      : null;
  }
  // Legacy proposals without a preview-time semantic config digest: distinguish
  // a non-poll Todo edit from a routine `quota monitor-poll` (which sets
  // `updated_at == last_checked_at`).
  const updatedMicros = parseTimestampMicros(todo.updated_at);
  if (updatedMicros === null || updatedMicros <= options.createdMicros) {
    return null;
  }
  const checkedMicros = parseTimestampMicros(todo.last_checked_at);
  if (checkedMicros !== null && updatedMicros <= checkedMicros) {
    return null;
  }
  return "non_poll_todo_update";
}

export function monitorTodoLookupKey(goalId: string, todoId: string): string {
  return `${goalId}\0${todoId}`;
}

function projectSingleProposalFreshness(
  proposal: JsonObject,
  options: {
    nowIso: string;
    nowMicros: bigint;
    monitorTodo: JsonObject | null;
    tokenMap?: ReadonlyMap<string, string>;
    todoBasePath?: (string | number)[];
  },
): JsonObject {
  if (proposal.status !== "preview_ready") {
    return proposal;
  }
  const context = jsonObject(proposal.context) ?? {};
  const rawExpires = context.expires_at;
  if (typeof rawExpires === "string" && stripPythonWhitespace(rawExpires)) {
    const expiresMicros = parseTimestampMicros(rawExpires);
    if (expiresMicros !== null && expiresMicros <= options.nowMicros) {
      return {
        ...proposal,
        status: "stale",
        stale: {
          reason: "proposal_expired",
          expires_at: stripPythonWhitespace(rawExpires),
          detected_at: options.nowIso,
        },
        available_transitions: ["regenerate", "cancel"],
      };
    }
  }

  if (proposal.action_kind === "monitor.update") {
    const params = jsonObject(proposal.normalized_parameters) ?? {};
    const rawGoal = pythonBool(params.goal_id) ? params.goal_id : context.goal_id;
    const rawTodo = params.todo_id;
    const rawCreated = proposal.created_at;
    const createdMicros = parseTimestampMicros(rawCreated);
    if (
      typeof rawGoal === "string" &&
      stripPythonWhitespace(rawGoal) &&
      typeof rawTodo === "string" &&
      stripPythonWhitespace(rawTodo) &&
      createdMicros !== null &&
      options.monitorTodo !== null
    ) {
      const rawExpected = context.target_monitor_config_digest;
      const expectedDigest =
        typeof rawExpected === "string" && stripPythonWhitespace(rawExpected)
          ? stripPythonWhitespace(rawExpected)
          : null;
      const supersededBy = monitorSupersededReason(options.monitorTodo, {
        expectedConfigDigest: expectedDigest,
        createdMicros,
        tokenMap: options.tokenMap,
        basePath: options.todoBasePath,
      });
      if (supersededBy !== null) {
        return {
          ...proposal,
          status: "stale",
          stale: {
            reason: "target_todo_updated",
            superseded_by: supersededBy,
            todo_id: stripPythonWhitespace(rawTodo),
            target_updated_at: options.monitorTodo.updated_at ?? null,
            proposal_created_at: rawCreated,
            detected_at: options.nowIso,
          },
          available_transitions: ["regenerate", "cancel"],
        };
      }
    }
  }
  return proposal;
}

function resolveNow(rawNowIso: unknown): { nowIso: string; nowMicros: bigint } {
  if (typeof rawNowIso === "string" && stripPythonWhitespace(rawNowIso)) {
    const trimmed = stripPythonWhitespace(rawNowIso);
    const parsed = parseTodoTimestampMicros(trimmed);
    if (parsed === null) {
      throw new EffectRuntimeRequestError("now_iso must be an ISO-8601 timestamp");
    }
    const normalizedIso = trimmed.replace(/\+00:00$/, "Z");
    return { nowIso: normalizedIso, nowMicros: parsed };
  }
  const iso = new Date().toISOString().replace(/\.\d+Z$/, "Z");
  const parsed = parseTodoTimestampMicros(iso);
  if (parsed === null) {
    throw new EffectRuntimeRequestError("failed to resolve current timestamp");
  }
  return { nowIso: iso, nowMicros: parsed };
}

/** Coarse-grained Effect runtime handler for `chat.proposal.project_freshness`.
 *
 * Supports:
 * - Batch projection: `{ proposals: JsonObject[], monitor_todos_by_key?: Record<string, JsonObject | null>, now_iso?: string, source_number_tokens?: ... }`
 * - Single projection: `{ proposal: JsonObject, monitor_todo?: JsonObject | null, now_iso?: string, source_number_tokens?: ... }`
 * - Digest helper: `{ mode: "monitor_digest", todo: JsonObject, source_number_tokens?: ... }`
 */
export function projectProposalFreshness(params: JsonObject): JsonObject {
  const tokenMap = buildNumberTokenMap(params, params.source_number_tokens);

  if (params.mode === "monitor_digest") {
    const todo = requireJsonObject(params.todo, "todo");
    return {
      digest: monitorSemanticConfigDigest(todo, {
        tokenMap,
        basePath: ["todo"],
      }),
    };
  }

  const { nowIso, nowMicros } = resolveNow(params.now_iso);

  if (Array.isArray(params.proposals)) {
    const todosByKey = jsonObject(params.monitor_todos_by_key) ?? {};
    const projected = params.proposals.map((entry, index) => {
      const proposal = requireJsonObject(entry, `proposals[${index}]`);
      const context = jsonObject(proposal.context) ?? {};
      const normParams = jsonObject(proposal.normalized_parameters) ?? {};
      const rawGoal = pythonBool(normParams.goal_id) ? normParams.goal_id : context.goal_id;
      const rawTodo = normParams.todo_id;
      let monitorTodo: JsonObject | null = null;
      let todoBasePath: (string | number)[] | undefined;
      if (
        proposal.action_kind === "monitor.update" &&
        typeof rawGoal === "string" &&
        stripPythonWhitespace(rawGoal) &&
        typeof rawTodo === "string" &&
        stripPythonWhitespace(rawTodo)
      ) {
        const key = monitorTodoLookupKey(
          stripPythonWhitespace(rawGoal),
          stripPythonWhitespace(rawTodo),
        );
        if (Object.hasOwn(todosByKey, key)) {
          monitorTodo = jsonObject(todosByKey[key]);
          todoBasePath = ["monitor_todos_by_key", key];
        }
      }
      return projectSingleProposalFreshness(proposal, {
        nowIso,
        nowMicros,
        monitorTodo,
        tokenMap,
        todoBasePath,
      });
    });
    return { proposals: projected };
  }

  const proposal = requireJsonObject(params.proposal, "proposal");
  const monitorTodo =
    params.monitor_todo === undefined || params.monitor_todo === null
      ? null
      : requireJsonObject(params.monitor_todo, "monitor_todo");
  return {
    proposal: projectSingleProposalFreshness(proposal, {
      nowIso,
      nowMicros,
      monitorTodo,
      tokenMap,
      todoBasePath: ["monitor_todo"],
    }),
  };
}
