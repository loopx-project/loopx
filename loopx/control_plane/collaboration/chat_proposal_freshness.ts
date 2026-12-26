/** Freshness projection for expired and superseded Core Chat action proposals.
 *
 * Pure decision owner: Python supplies compact proposal fields, canonical monitor
 * Todo observations, `source_number_tokens`, `non_finite_floats`, and the current
 * clock timestamp. Routine observation/poll clocks (`updated_at`, `last_checked_at`,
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

export const MONITOR_SEMANTIC_CONFIG_FIELDS = [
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
] as const;

export type MonitorSemanticConfigField = (typeof MONITOR_SEMANTIC_CONFIG_FIELDS)[number];

export const CLOSED_TODO_STATUSES = ["done", "cancelled", "closed"] as const;
export type ClosedTodoStatus = (typeof CLOSED_TODO_STATUSES)[number];
const CLOSED_TODO_STATUS_SET: ReadonlySet<string> = new Set(CLOSED_TODO_STATUSES);

export const MONITOR_SUPERSEDED_REASONS = [
  "target_todo_closed",
  "monitor_config_changed",
  "non_poll_todo_update",
] as const;
export type MonitorSupersededReason = (typeof MONITOR_SUPERSEDED_REASONS)[number];

const NON_FINITE_SENTINEL = "__loopx_non_finite__";
const PYTHON_INT_MAX_STR_DIGITS = 4300;

const EXACT_INT_MARKER = Symbol("exactInt");
type ExactInt = { readonly [EXACT_INT_MARKER]: string };

function isExactInt(value: unknown): value is ExactInt {
  return typeof value === "object" && value !== null && EXACT_INT_MARKER in value;
}

function exactInt(digits: string): ExactInt {
  return { [EXACT_INT_MARKER]: digits };
}

function buildNonFinitePaths(supplied: unknown): Set<string> {
  const paths = new Set<string>();
  if (!Array.isArray(supplied)) return paths;
  for (const entry of supplied) {
    if (Array.isArray(entry) && entry.length === 2 && Array.isArray(entry[0])) {
      paths.add(JSON.stringify(entry[0]));
    }
  }
  return paths;
}

function isNonFiniteSentinel(
  value: unknown,
  path: (string | number)[],
  nonFinitePaths: ReadonlySet<string>,
): value is { readonly [NON_FINITE_SENTINEL]: string } {
  if (!nonFinitePaths.has(JSON.stringify(path))) return false;
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const obj = value as Record<string, unknown>;
  const keys = Object.keys(obj);
  if (keys.length !== 1 || keys[0] !== NON_FINITE_SENTINEL) return false;
  return obj[NON_FINITE_SENTINEL] === "NaN" ||
    obj[NON_FINITE_SENTINEL] === "Infinity" ||
    obj[NON_FINITE_SENTINEL] === "-Infinity";
}

function nonFinitePythonStr(token: string): string {
  if (token === "NaN") return "nan";
  if (token === "Infinity") return "inf";
  return "-inf";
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

function pythonBool(
  value: unknown,
  path?: (string | number)[],
  nonFinitePaths?: ReadonlySet<string>,
): boolean {
  if (value === null || value === undefined || value === false || value === 0 || value === "") {
    return false;
  }
  if (path !== undefined && nonFinitePaths !== undefined && isNonFiniteSentinel(value, path, nonFinitePaths)) {
    return true;
  }
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value).length > 0;
  return Boolean(value);
}

function pythonRepr(value: unknown): string {
  if (value === null || value === undefined) return "None";
  if (value === true) return "True";
  if (value === false) return "False";
  if (typeof value === "string") {
    const escaped = value.replace(/\\/g, "\\\\").replace(/'/g, "\\'");
    return `'${escaped}'`;
  }
  if (typeof value === "number") return String(value);
  if (Array.isArray(value)) return `[${value.map(pythonRepr).join(", ")}]`;
  if (typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>);
    return `{${entries.map(([k, v]) => `${pythonRepr(k)}: ${pythonRepr(v)}`).join(", ")}}`;
  }
  return String(value);
}

function pythonStr(
  value: unknown,
  path?: (string | number)[],
  nonFinitePaths?: ReadonlySet<string>,
): string {
  if (value === null || value === undefined) return "None";
  if (value === true) return "True";
  if (value === false) return "False";
  if (path !== undefined && nonFinitePaths !== undefined && isNonFiniteSentinel(value, path, nonFinitePaths)) {
    return nonFinitePythonStr(value[NON_FINITE_SENTINEL]);
  }
  if (typeof value === "string") return value;
  if (Array.isArray(value) || typeof value === "object") return pythonRepr(value);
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

function unicodeDecimalToAscii(ch: string): string | null {
  if (!/^\p{Nd}$/u.test(ch)) return null;
  const cp = ch.codePointAt(0)!;
  if (cp >= 0x30 && cp <= 0x39) return ch;
  let zero = cp;
  while (zero > 0 && /^\p{Nd}$/u.test(String.fromCodePoint(zero - 1))) {
    zero -= 1;
  }
  return String((cp - zero) % 10);
}

function parsePythonIntString(stripped: string): string | null {
  let sign = "";
  let body = stripped;
  if (body.startsWith("+") || body.startsWith("-")) {
    sign = body[0]!;
    body = body.slice(1);
  }
  if (!body || body.startsWith("_") || body.endsWith("_") || body.includes("__")) {
    return null;
  }
  const cleanDigits: string[] = [];
  for (const ch of body) {
    if (ch === "_") continue;
    const ascii = unicodeDecimalToAscii(ch);
    if (ascii === null) return null;
    cleanDigits.push(ascii);
  }
  if (cleanDigits.length === 0) return null;
  // Python 3.11+ enforces sys.get_int_max_str_digits() == 4300.
  if (cleanDigits.length > PYTHON_INT_MAX_STR_DIGITS) return null;
  const normalized = BigInt((sign === "-" ? "-" : "") + cleanDigits.join("")).toString();
  return normalized;
}

function normalizeGeneration(
  value: unknown,
  rawToken: string | undefined,
  path: (string | number)[],
  nonFinitePaths: ReadonlySet<string>,
): number | string | ExactInt {
  if (value === null || value === undefined || value === "") return 0;
  if (typeof value === "boolean") return value ? 1 : 0;
  if (isNonFiniteSentinel(value, path, nonFinitePaths)) {
    return nonFinitePythonStr(value[NON_FINITE_SENTINEL]);
  }
  if (typeof value === "number") {
    if (rawToken !== undefined) {
      if (isFloatToken(rawToken)) return rawToken;
      return exactInt(rawToken);
    }
    if (Number.isInteger(value)) return value;
    return String(value);
  }
  if (typeof value === "string") {
    const stripped = stripPythonWhitespace(value);
    if (!stripped) return 0;
    const parsedInt = parsePythonIntString(stripped);
    if (parsedInt !== null) {
      return exactInt(parsedInt);
    }
    return stripped;
  }
  return pythonStr(value, path, nonFinitePaths);
}

function stringifyEnsureAsciiCanonical(
  value: unknown,
  tokenMap: ReadonlyMap<string, string>,
  nonFinitePaths: ReadonlySet<string>,
  path: (string | number)[],
): string {
  if (isExactInt(value)) return value[EXACT_INT_MARKER];
  if (isNonFiniteSentinel(value, path, nonFinitePaths)) return value[NON_FINITE_SENTINEL];
  if (value === null || value === undefined) return "null";
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") {
    const token = tokenMap.get(JSON.stringify(path));
    if (token !== undefined) return token;
    return Number.isFinite(value)
      ? JSON.stringify(value)
      : String(value);
  }
  if (typeof value === "string") {
    // Match Python ensure_ascii=True: escape U+007F (DEL) and everything above.
    return JSON.stringify(value).replace(
      /[\u007f-\uffff]/g,
      (char) => `\\u${char.charCodeAt(0).toString(16).padStart(4, "0")}`,
    );
  }
  if (Array.isArray(value)) {
    return `[${value
      .map((item, index) => stringifyEnsureAsciiCanonical(item, tokenMap, nonFinitePaths, [...path, index]))
      .join(",")}]`;
  }
  if (typeof value === "object") {
    const record = value as Record<string, unknown>;
    const keys = Object.keys(record).sort(authorityUnicodeCompare);
    return `{${keys
      .map(
        (key) =>
          `${stringifyEnsureAsciiCanonical(key, tokenMap, nonFinitePaths, path)}:${stringifyEnsureAsciiCanonical(record[key], tokenMap, nonFinitePaths, [...path, key])}`,
      )
      .join(",")}}`;
  }
  return stringifyEnsureAsciiCanonical(String(value), tokenMap, nonFinitePaths, path);
}

/** Digest only semantic monitor configuration fields (excluding poll clocks).
 * Matches Python `json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)`.
 */
export function monitorSemanticConfigDigest(
  todo: JsonObject,
  options?: {
    tokenMap?: ReadonlyMap<string, string>;
    nonFinitePaths?: ReadonlySet<string>;
    basePath?: (string | number)[];
  },
): string {
  const tokenMap = options?.tokenMap ?? new Map<string, string>();
  const nonFinitePaths = options?.nonFinitePaths ?? new Set<string>();
  const basePath = options?.basePath ?? [];
  const payload: Record<string, unknown> = {};
  for (const field of MONITOR_SEMANTIC_CONFIG_FIELDS) {
    const value = Object.hasOwn(todo, field) ? todo[field] : undefined;
    const fieldPath = [...basePath, field];
    const fieldPathKey = JSON.stringify(fieldPath);
    const rawToken = tokenMap.get(fieldPathKey);
    if (field === "material_change_generation") {
      payload[field] = normalizeGeneration(value, rawToken, fieldPath, nonFinitePaths);
    } else if (field === "done") {
      payload[field] = pythonBool(value, fieldPath, nonFinitePaths);
    } else if (field === "archive_state") {
      payload[field] = stripPythonWhitespace(
        pythonBool(value, fieldPath, nonFinitePaths) ? pythonStr(value, fieldPath, nonFinitePaths) : "active",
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
  const encoded = stringifyEnsureAsciiCanonical(payload, tokenMap, nonFinitePaths, basePath);
  return createHash("sha256").update(encoded, "utf8").digest("hex");
}

function parseTimestampMicros(value: unknown): bigint | null {
  if (typeof value !== "string") return null;
  const trimmed = stripPythonWhitespace(value).replace(/(\d{2}:\d{2}:\d{2})\.(?=$|[zZ+-])/, "$1");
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
    nonFinitePaths?: ReadonlySet<string>;
    basePath?: (string | number)[];
  },
): MonitorSupersededReason | null {
  const nonFinitePaths = options.nonFinitePaths ?? new Set<string>();
  const basePath = options.basePath ?? [];
  const statusPath = [...basePath, "status"];
  const archivePath = [...basePath, "archive_state"];
  const status = stripPythonWhitespace(
    pythonBool(todo.status, statusPath, nonFinitePaths) ? pythonStr(todo.status, statusPath, nonFinitePaths) : "",
  ).toLowerCase();
  const archiveState = stripPythonWhitespace(
    pythonBool(todo.archive_state, archivePath, nonFinitePaths) ? pythonStr(todo.archive_state, archivePath, nonFinitePaths) : "active",
  ).toLowerCase();
  if (
    todo.done === true ||
    CLOSED_TODO_STATUS_SET.has(status) ||
    (archiveState !== "" && archiveState !== "active")
  ) {
    return "target_todo_closed";
  }
  if (options.expectedConfigDigest) {
    return monitorSemanticConfigDigest(todo, {
      tokenMap: options.tokenMap,
      nonFinitePaths,
      basePath,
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

function evaluateFreshnessVerdict(
  proposal: JsonObject,
  options: {
    nowIso: string;
    nowMicros: bigint;
    monitorTodo: JsonObject | null;
    tokenMap?: ReadonlyMap<string, string>;
    nonFinitePaths?: ReadonlySet<string>;
    todoBasePath?: (string | number)[];
  },
): JsonObject {
  if (proposal.status !== "preview_ready") {
    return { unchanged: true };
  }
  const context = jsonObject(proposal.context) ?? {};
  const rawExpires = context.expires_at;
  if (typeof rawExpires === "string" && stripPythonWhitespace(rawExpires)) {
    const expiresMicros = parseTimestampMicros(rawExpires);
    if (expiresMicros !== null && expiresMicros <= options.nowMicros) {
      return {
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
        nonFinitePaths: options.nonFinitePaths,
        basePath: options.todoBasePath,
      });
      if (supersededBy !== null) {
        return {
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
  return { unchanged: true };
}

function projectSingleProposalFreshness(
  proposal: JsonObject,
  options: {
    nowIso: string;
    nowMicros: bigint;
    monitorTodo: JsonObject | null;
    tokenMap?: ReadonlyMap<string, string>;
    nonFinitePaths?: ReadonlySet<string>;
    todoBasePath?: (string | number)[];
  },
): JsonObject {
  const verdict = evaluateFreshnessVerdict(proposal, options);
  if (verdict.unchanged === true) return proposal;
  return {
    ...proposal,
    status: verdict.status,
    stale: verdict.stale,
    available_transitions: verdict.available_transitions,
  };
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
 * - Compact verdict mode (`compact: true`): returns `{ verdicts }` (batch) or `{ verdict }` (single)
 *   so Python merges onto untouched original proposals without JS numeric rounding or 8 MiB request limits.
 * - Full projection mode (default): returns `{ proposals }` (batch) or `{ proposal }` (single).
 * - Digest helper: `{ mode: "monitor_digest", todo: JsonObject, source_number_tokens?: ... }`.
 */
export function projectProposalFreshness(params: JsonObject): JsonObject {
  const tokenMap = buildNumberTokenMap(params, params.source_number_tokens);
  const nonFinitePaths = buildNonFinitePaths(params.non_finite_floats);
  const compact = params.compact === true;

  if (params.mode === "monitor_digest") {
    const todo = requireJsonObject(params.todo, "todo");
    return {
      digest: monitorSemanticConfigDigest(todo, {
        tokenMap,
        nonFinitePaths,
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
      const opts = {
        nowIso,
        nowMicros,
        monitorTodo,
        tokenMap,
        nonFinitePaths,
        todoBasePath,
      };
      return compact
        ? evaluateFreshnessVerdict(proposal, opts)
        : projectSingleProposalFreshness(proposal, opts);
    });
    return compact ? { verdicts: projected } : { proposals: projected };
  }

  const proposal = requireJsonObject(params.proposal, "proposal");
  const monitorTodo =
    params.monitor_todo === undefined || params.monitor_todo === null
      ? null
      : requireJsonObject(params.monitor_todo, "monitor_todo");
  const opts = {
    nowIso,
    nowMicros,
    monitorTodo,
    tokenMap,
    nonFinitePaths,
    todoBasePath: ["monitor_todo"],
  };
  return compact
    ? { verdict: evaluateFreshnessVerdict(proposal, opts) }
    : { proposal: projectSingleProposalFreshness(proposal, opts) };
}
