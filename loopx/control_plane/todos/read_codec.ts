/** Compatibility codecs for canonical and historical Todo read records. */
import {createHash} from "node:crypto";
import type {JsonObject} from "../effect_program.ts";
import {canonicalAuthorityJson, canonicalAuthoritySha256, authorityUnicodeCompare, AuthorityStoreProtocolError} from "../coordination/authority_store_codec.ts";
import {COORDINATION_STATE_CONTRACT} from "../coordination/coordination_state_contract.generated.ts";
import {compactPythonWhitespace, stripPythonWhitespace, normalizeTodoAgent} from "../coordination/todo_agents.ts";
import {legacyTodoPriority} from "./priority.ts";
import {parseTodoTimestampMicros} from "../runtime_timestamp.ts";
import {normalizeTodoNoFollowup} from "./completion_state.ts";
import {normalizeTodoResumeWhen, TODO_RESUME_NORMALIZE_REQUEST_SCHEMA_VERSION, todoResumeWhenMatchesWireGrammar} from "./resume_condition.ts";
import {normalizeTodoDecisionScope} from "./decision_metadata.ts";
import {normalizeTodoCapabilities, normalizeTodoRepository} from "./work_requirements.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import codec from "./read_legacy_codec.json" with {type: "json"};

export const recordFields = COORDINATION_STATE_CONTRACT.todo_read_record.fields;
const classes = ["advancement_task", "continuous_monitor", "user_gate", "user_action", "blocker"];
const TODO_ID_RE = /^todo_[a-z0-9_-]{3,64}$/;
const NON_ASCII_RE = /[\u007f-\uffff]/;
const NON_ASCII_GLOBAL_RE = /[\u007f-\uffff]/g;
const ACTION_KIND_RE = /^[a-z][a-z0-9_-]{0,63}$/;
const TASK_DOMAIN_RE = /^[a-z][a-z0-9_.-]{0,63}$/;
const CAPABILITY_BINDING_RE = /^[a-z][a-z0-9_.-]{0,31}:[a-z][a-z0-9_.:-]{2,95}$/u;
const SIGNED_INT_RE = /^[+-]?\d+$/;
const UNSIGNED_INT_RE = /^\d+$/;
const LIST_SPLIT_RE = /[,;|]/u;
const DECLARATION_KEYS = ["validation_command", "validation_command_argv", "validation_label", "validation_timeout_seconds"] as const;
const AGENT_KEYS = ["created_by", "claimed_by", "bound_agent", "blocks_agent"] as const;
const BOOLEAN_GATE_KEYS = ["global_gate", "goal_bound"] as const;
const CAPABILITY_KEYS = ["required_capabilities", "target_capabilities"] as const;
const GENERATION_KEYS = ["resume_monitor_generation", "material_change_generation"] as const;
const CONTINUATION_POLICIES = [
  ["continuation_policy", ["independent_handoff", "same_agent_non_delivery"]],
  ["removed_continuation_policy", ["primary_review", "review_handoff"]],
] as const;
export const id = (value: unknown): string | null => {
  if (typeof value !== "string" || value.length < 8) return null;
  const candidate = stripPythonWhitespace(value).toLowerCase();
  return TODO_ID_RE.test(candidate) ? candidate : null;
};
export const object = (value: unknown): JsonObject => value !== null && typeof value === "object" && !Array.isArray(value) ? value as JsonObject : {};
export const text = (value: unknown): string => value == null ? "" : String(value);
const boundary = "(?:(?<=[\\p{L}\\p{N}_])(?![\\p{L}\\p{N}_])|(?<![\\p{L}\\p{N}_])(?=[\\p{L}\\p{N}_]))";
const TODO_ID_REF_PATTERN = new RegExp(boundary + "todo_[A-Za-z0-9_-]+" + boundary, "gu");

export function ids(value: unknown): string[] {
  if (value == null || value === "") return [];
  const values = Array.isArray(value) ? value : [value];
  if (values.length === 0) return [];
  const seen = new Set<string>();
  for (const raw of values) {
    if (raw == null || raw === "") continue;
    const rawStr = typeof raw === "object" ? JSON.stringify(raw) : text(raw);
    if (!rawStr.includes("todo_")) continue;
    const matches = rawStr.match(TODO_ID_REF_PATTERN);
    if (!matches) continue;
    for (const match of matches) {
      const normalized = id(match);
      if (normalized !== null) seen.add(normalized);
    }
  }
  return [...seen];
}
const hash = (value: string): string => createHash("sha256").update(value).digest("hex");
export function withoutNull(value: JsonObject): JsonObject {
  const out: JsonObject = {};
  for (const key of Object.keys(value)) {
    const entry = value[key];
    if (entry != null) out[key] = entry;
  }
  return out;
}

function truncateCompactedText(full: string, limit: number | null): string {
  if (limit === null || full.length <= limit) return full;
  for (let i = 0; i < full.length; i += 1) {
    const code = full.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdfff) {
      const points = Array.from(full);
      return points.length <= limit ? full : stripPythonWhitespace(points.slice(0, limit - 1).join("")) + "…";
    }
  }
  return stripPythonWhitespace(full.slice(0, limit - 1)) + "…";
}

export function compactTodoReadText(value: string, limit: number | null = 500): string {
  return truncateCompactedText(compactPythonWhitespace(value), limit);
}
export function pythonJson(value: unknown): string {
  const serialized = JSON.stringify(canonicalAuthorityJson(value));
  return NON_ASCII_RE.test(serialized)
    ? serialized.replace(NON_ASCII_GLOBAL_RE, ch => "\\u" + ch.charCodeAt(0).toString(16).padStart(4, "0"))
    : serialized;
}
const patterns = (values: string[]) => values.map(pattern => new RegExp(pattern.replace("(?i)", "").replaceAll("\\b", boundary).replaceAll("\\s", " "), "iu"));
const classification = [
  [patterns(codec.TODO_HARD_MONITOR_PATTERNS), "continuous_monitor"],
  [patterns(codec.TODO_ADVANCEMENT_OVERRIDE_PATTERNS), "advancement_task"],
  [patterns(codec.TODO_BLOCKED_MONITOR_PATTERNS), "continuous_monitor"],
  [patterns(codec.TODO_MONITOR_PATTERNS), "continuous_monitor"],
] as const;

export function taskClass(item: JsonObject): string {
  const explicit = text(item.task_class).trim().toLowerCase();
  if (classes.includes(explicit)) return explicit;
  const action = text(item.action_kind).trim().toLowerCase();
  if (codec.advancement_actions.includes(action)) return "advancement_task";
  if (codec.monitor_actions.includes(action)) return "continuous_monitor";
  const label = compactPythonWhitespace(text(item.text)).replace(/[\u0130\u0131]/gu, "i");
  for (const [rules, kind] of classification) if (rules.some(rule => rule.test(label))) return kind;
  return "advancement_task";
}

export function readAgent(value: unknown): string | null {
  if (value == null || value === "" || value === false) return null;
  try {return normalizeTodoAgent(typeof value === "boolean" ? value ? "True" : "" : value, "agent");}
  catch (error) {if (error instanceof AuthorityStoreProtocolError) return null; throw error;}
}
export function readExcludedAgents(value: unknown): string[] {
  if (value == null || value === "" || value === false) return [];
  if (Array.isArray(value) && value.length === 0) return [];
  const values = typeof value === "string" ? value.split(",") : Array.isArray(value) ? value : [value];
  return [...new Set(values.map(readAgent).filter((v): v is string => v !== null))].sort(authorityUnicodeCompare);
}
export const readNoFollowup = (value: unknown): boolean | null =>
  typeof value === "boolean"
    ? normalizeTodoNoFollowup(value)
    : !value
      ? null
      : normalizeTodoNoFollowup(text(value));
export function readResume(value: unknown): string | null {
  if (value == null || value === "" || value === false) return null;
  const candidate = compactPythonWhitespace(scalarText(value));
  if (!candidate) return null;
  const known = normalizeTodoResumeWhen({schema_version: TODO_RESUME_NORMALIZE_REQUEST_SCHEMA_VERSION, resume_when: candidate});
  if (known) return known;
  const lowered = candidate.toLowerCase();
  // Quota and status treat any persisted wire resume_when as a gate until
  // resume_ready. Keep historical tokens that match the contract grammar,
  // including `#`, `/`, and targets longer than the old 96-character fallback.
  return todoResumeWhenMatchesWireGrammar(lowered) ? lowered : null;
}

export function readScope(value: unknown): JsonObject | null {
  if (value == null || value === "") return null;
  const raw = typeof value === "string" ? value : object(value);
  const selected = typeof raw === "string" ? raw : {kind: pythonFieldText(raw, "kind"), granularity: pythonFieldText(raw, "granularity"), scope_key: pythonFieldText(raw, "scope_key"),
    ...(id(raw.decision_id) ? {decision_id: id(raw.decision_id)} : {})};
  try {return normalizeTodoDecisionScope(selected);}
  catch (error) {if (error instanceof EffectRuntimeRequestError) return null; throw error;}
}
export function readScopes(value: unknown): JsonObject[] {
  if (value == null || value === "" || (Array.isArray(value) && value.length === 0)) return [];
  const values = listValues(value), result: JsonObject[] = [];
  for (const raw of values) {
    const scope = readScope(raw);
    if (scope && !result.some(row => row.kind === scope.kind && row.granularity === scope.granularity && row.scope_key === scope.scope_key)) result.push(scope);
  }
  return result;
}

function listValues(value: unknown): unknown[] {
  if (!value) return [];
  return Array.isArray(value) ? value : text(value).split(LIST_SPLIT_RE).filter(Boolean);
}
export function readCapabilities(value: unknown): string[] {
  if (value == null || value === "" || (Array.isArray(value) && value.length === 0)) return [];
  const result: string[] = [];
  for (const raw of listValues(value)) {
    try {
      for (const token of normalizeTodoCapabilities([scalarText(raw)], "capability")) if (!result.includes(token)) result.push(token);
    } catch (error) {if (!(error instanceof EffectRuntimeRequestError)) throw error;}
  }
  return result;
}
export function writeScopes(value: unknown): string[] {
  if (value == null || value === "" || (Array.isArray(value) && value.length === 0)) return [];
  const scopes = listValues(value).map((raw, i) => compactPythonWhitespace(Array.isArray(value) ? pythonFieldText(value, i) : scalarText(raw))).filter(scope => scope &&
    Array.from(scope).length <= 160 && !scope.startsWith("/") && !scope.startsWith("~") && !scope.split("/").includes("..") && !/[ <>]/u.test(scope));
  return [...new Set(scopes)];
}

const truthy = (v: unknown): boolean => Array.isArray(v) ? v.length > 0 : v !== null && typeof v === "object" ? Object.keys(v).length > 0 : Boolean(v);
function repr(value: unknown): string {
  if (value == null) return "None";
  if (typeof value === "boolean") return value ? "True" : "False";
  if (Array.isArray(value)) return "[" + value.map((_, i) => fieldRepr(value, i)).join(", ") + "]";
  if (typeof value === "object") return "{" + Object.entries(value).map(([k]) => `${repr(k)}: ${fieldRepr(value as JsonObject, k)}`).join(", ") + "}";
  if (typeof value !== "string") return String(value);
  const quote = value.includes("'") && !value.includes('"') ? '"' : "'";
  return quote + Array.from(value).map(point => {
    if (point === quote || point === "\\") return "\\" + point;
    if (point === "\n") return "\\n";
    if (point === "\r") return "\\r";
    if (point === "\t") return "\\t";
    if (point !== " " && /[\p{C}\p{Z}]/u.test(point)) {
      const code = point.codePointAt(0)!;
      return code <= 255 ? "\\x" + code.toString(16).padStart(2, "0") : code <= 65535 ?
        "\\u" + code.toString(16).padStart(4, "0") : "\\U" + code.toString(16).padStart(8, "0");
    }
    return point;
  }).join("") + quote;
}
const scalarText = (value: unknown): string => !truthy(value) ? "" : typeof value === "string" ? value : repr(value);

// Request-local Python scalar facts. These are codecs, never persisted metadata.
const pythonValues = new WeakMap<object, Map<string, unknown[]>>();
export function decodeTodoReadSource(value: JsonObject): JsonObject {
  const record = object(value.record);
  for (const fact of (value.python_values ?? []) as unknown[][]) {
    const path = fact[0] as (string | number)[];
    let parent: JsonObject = record;
    for (const key of path.slice(0, -1)) parent = parent[key] as JsonObject;
    const fields = pythonValues.get(parent) ?? new Map<string, unknown[]>();
    fields.set(String(path.at(-1)), fact.slice(1)); pythonValues.set(parent, fields);
  }
  return record;
}
export function pythonFieldText(row: JsonObject | unknown[], key: string | number): string {
  return pythonValues.get(row)?.get(String(key))?.[0] as string ?? scalarText((row as JsonObject)[key]);
}
/** JSON alone cannot retain Python's strict int/float presentation distinction. */
export function pythonFieldIsInteger(row: JsonObject, key: string): boolean {
  return typeof row[key] === "number" && Number.isInteger(row[key]) &&
    !pythonValues.get(row)?.has(key);
}

/** Tuple/set JSON arrays retain their original Python container distinction. */
export function pythonFieldIsList(row: JsonObject, key: string): boolean {
  return Array.isArray(row[key]) && !pythonValues.get(row)?.has(key);
}

/** Python int() spelling is scalar IO; selection and ordering stay with owners. */
export function pythonFieldInteger(row: JsonObject, key: string, fallback = 999999): number {
  const value = row[key], scalar = pythonValues.get(row)?.get(key);
  if (scalar !== undefined && scalar.length > 2) return typeof scalar[2] === "string" ? Number(scalar[2]) : fallback;
  if (value == null) return fallback;
  if (typeof value === "boolean") return Number(value);
  if (typeof value === "number") return Number.isFinite(value) ? Math.trunc(value) : fallback;
  if (typeof value !== "string") return fallback;
  // Python permits decimal Unicode digits and single separating underscores.
  let digits = "";
  for (const character of stripPythonWhitespace(value)) {
    if (!/\p{Nd}/u.test(character)) {digits += character; continue;}
    const code = character.codePointAt(0)!;
    let start = code;
    while (start > 0 && /\p{Nd}/u.test(String.fromCodePoint(start - 1))) start--;
    digits += String((code - start) % 10);
  }
  return /^[+-]?[0-9](?:_?[0-9])*$/.test(digits) ? Number(digits.replaceAll("_", "")) : fallback;
}
function fieldRepr(row: JsonObject | unknown[], key: string | number): string {
  return pythonValues.get(row)?.get(String(key))?.[1] as string ?? repr((row as JsonObject)[key]);
}
export function copyTodoPythonValues(source: JsonObject, target: JsonObject, replaced?: JsonObject): void {
  const fields = pythonValues.get(source);
  if (fields) pythonValues.set(target, new Map([...fields].filter(([key]) => target[key] === source[key] && !(replaced && Object.hasOwn(replaced, key)))));
}
export function handoffReadSource(value: JsonObject): JsonObject {
  if (value.record === undefined) return value; // retained already-encoded transport callers
  return {...handoffSource(decodeTodoReadSource(value)), goal_id: value.goal_id ?? "", source: value.source ?? ""};
}

function legacyHandoffId(item: JsonObject): string {
  const fields = ["goal_id", "role", "index", truthy(item.text) ? "text" : "title"];
  const tuple = "(" + fields.map(key => fieldRepr(item, key)).join(", ") + ")";
  return "handoff_" + createHash("sha1").update(tuple).digest("hex").slice(0, 12);
}

export function handoffSource(item: JsonObject): JsonObject {
  const refs = (value: unknown): JsonObject => ({...(truthy(value) ? {truthy: true} : {}),
    ...(Array.isArray(value) && value.length ? {values: value.map((_, i) => pythonFieldText(value, i))} : {})});
  const nestedMetadata: JsonObject = {}, nested: JsonObject = {};
  for (const key of ["handoff", "handoff_note"]) {
    const value = item[key], row = object(value);
    if (truthy(value)) nested[key] = {truthy: true, fields: value !== null && typeof value === "object" && !Array.isArray(value)
      ? Object.fromEntries(Object.entries(row).map(([k]) => [k, pythonFieldText(row, k)])) : null};
    nestedMetadata[key] = {from_agent: readAgent(truthy(row.from_agent) ? row.from_agent : item.agent_id),
      to_agent: readAgent(row.to_agent), evidence_refs: refs(row.evidence_refs)};
  }
  const fields = ["continuation_hint", "suggested_next_action", "note", "reason", "summary", "intent", "blocked_on", "evidence", "title", "text", "task_class", "goal_id", "source", "latest_event_kind"];
  const action = compactPythonWhitespace(scalarText(item.action_kind)).toLowerCase();
  const todoId = id(item.todo_id);
  return {...nested, nested_metadata: nestedMetadata,
    texts: Object.fromEntries(fields.filter(key => truthy(item[key])).map(key => [key, pythonFieldText(item, key)])),
    metadata: {todo_id: todoId, claimed_by: readAgent(item.claimed_by), excluded_agents: readExcludedAgents(item.excluded_agents),
      successor_todo_ids: ids(item.successor_todo_ids), unblocks_todo_id: id(item.unblocks_todo_id), superseded_by: id(item.superseded_by),
      action_kind: /^[a-z][a-z0-9_-]{0,63}$/.test(action) ? action : null, resume_when: readResume(item.resume_when),
      required_decision_scopes: readScopes(item.required_decision_scopes), decision_scope: readScope(item.decision_scope)},
    evidence_refs: refs(item.evidence_refs), has_evidence: truthy(item.evidence), has_note: truthy(item.note),
    goal_id: "", source: "", legacy_id: todoId ? null : legacyHandoffId(item)};
}

function createdAtMicros(value: JsonObject): bigint | null {
  return typeof value.created_at === "string" ? parseTodoTimestampMicros(value.created_at.trim()) : null;
}

function creationTodoId(value: JsonObject): string {
  return typeof value.todo_id === "string" ? value.todo_id : "";
}

/**
 * Display positions in creation order. Providers store Todos by `todo_id`, a
 * content hash, so the stored order says nothing about the order in which a
 * planner wrote equal-priority steps. `created_at` carries microseconds and
 * mixed UTC offsets, so it is compared as an exact instant through the shared
 * Todo timestamp codec (the Markdown projection uses its Python peer).
 * Missing or invalid times sort last. Equal instants and unusable times then
 * break ties by `todo_id`, the same fallback as that projection; a duplicate
 * id keeps stored order.
 */
function creationPositions(values: JsonObject[]): number[] {
  const created = values.map(createdAtMicros);
  const order = values.map((_, offset) => offset).sort((left, right) => {
    const a = created[left]!, b = created[right]!;
    if (a !== b) {
      if (a === null) return 1;
      if (b === null) return -1;
      return a < b ? -1 : 1;
    }
    return authorityUnicodeCompare(creationTodoId(values[left]!), creationTodoId(values[right]!))
      || left - right;
  });
  const positions = new Array<number>(values.length);
  order.forEach((offset, rank) => { positions[offset] = rank + 1; });
  return positions;
}

/** Provider records are already decoded. This changes presentation, never authority. */
export function canonicalTodoReadItems(values: JsonObject[]): JsonObject[] {
  const positions = creationPositions(values);
  return values.map((value, offset) => {
    const archived = value.archive_state === "archive";
    const native = value.schema_version === "todo_domain_record_v0";
    if (!archived && !native) return {...value};
    const index = positions[offset]!;
    const row: JsonObject = {...value};
    if (archived) {
      row.source_section = "Completed Work Archive";
      row.index = index;
    }
    if (native) {
      row.schema_version = "todo_item_v0";
      row.source_section = archived
        ? "Completed Work Archive"
        : value.role === "agent" ? "Agent Todo" : "User Todo / Owner Review Reading Queue";
      row.index = index;
    }
    return row;
  });
}

export function normalizedTodoTextRevision(normalizedText: string): string | null {
  return normalizedText ? "sha256:" + hash(normalizedText) : null;
}

export function structureCanonicalTodo(item: JsonObject, role: unknown, section: unknown,
  limit: number | null = 500, revision = true): JsonObject {
  const full = compactPythonWhitespace(text(item.text)), body = truncateCompactedText(full, limit);
  const normalizedStatus = stripPythonWhitespace(text(item.status)).toLowerCase();
  const status = ["open", "blocked", "done", "deferred"].includes(normalizedStatus) ? normalizedStatus : item.done ? "done" : "open";
  const parsed = legacyTodoPriority(body);
  const result = readMetadata(item);
  result.schema_version = "todo_item_v0";
  result.role = role;
  result.source_section = section;
  result.archive_state = item.archive_state ?? "active";
  result.status = status;
  result.done = status === "done" || status === "deferred";
  result.text = body;
  result.task_class = taskClass(item.text === body ? item : {...item, text: body});
  if (revision && full) {
    result.content_revision = normalizedTodoTextRevision(full);
  }
  if (parsed.priority) {
    result.priority = parsed.priority;
    result.title = compactTodoReadText(parsed.title, limit);
  }
  return result;
}

export function readTodoBooleanFlag(value: unknown): boolean | null {
  if (typeof value === "boolean") return value;
  const token = compactPythonWhitespace(text(value || "")).toLowerCase();
  switch (token) {
    case "1":
    case "true":
    case "yes":
    case "y":
    case "global_gate":
    case "global-gate":
      return true;
    case "0":
    case "false":
    case "no":
    case "n":
      return false;
    default:
      return null;
  }
}

export function isGlobalGateEnabled(value: unknown): boolean {
  return readTodoBooleanFlag(value) === true;
}

function readMetadata(item: JsonObject): JsonObject {
  const result = {...item};
  for (const key of AGENT_KEYS) {
    const raw = item[key];
    if (raw == null || raw === "" || raw === false) continue;
    const normalized = readAgent(raw);
    if (normalized !== null) result[key] = normalized;
  }
  for (const key of BOOLEAN_GATE_KEYS) {
    const value = item[key];
    if (value == null || value === "" || typeof value === "boolean") continue;
    const parsedFlag = readTodoBooleanFlag(value);
    if (parsedFlag !== null) result[key] = parsedFlag;
  }
  const excluded = readExcludedAgents(item.excluded_agents);
  if (excluded.length) result.excluded_agents = excluded;
  const resume = readResume(item.resume_when);
  if (resume !== null) result.resume_when = resume;
  for (const key of CAPABILITY_KEYS) {
    const values = readCapabilities(item[key]);
    if (values.length) result[key] = values;
  }
  const scopes = writeScopes(item.required_write_scopes);
  if (scopes.length) result.required_write_scopes = scopes;
  const decision = readScope(item.decision_scope), required = readScopes(item.required_decision_scopes);
  if (decision) result.decision_scope = decision;
  if (required.length) result.required_decision_scopes = required;
  if (item.decision_outcome != null && item.decision_outcome !== "") {
    const outcome = compactPythonWhitespace(scalarText(item.decision_outcome)).toLowerCase();
    if (outcome === "approve" || outcome === "reject" || outcome === "cancel") result.decision_outcome = outcome;
  }
  if (item.capability_binding_ref != null && item.capability_binding_ref !== "") {
    const binding = stripPythonWhitespace(scalarText(item.capability_binding_ref)).toLowerCase();
    if (CAPABILITY_BINDING_RE.test(binding)) result.capability_binding_ref = binding;
  }
  if (item.task_repository) {
    try {const repository = normalizeTodoRepository(item.task_repository); if (repository) result.task_repository = repository;}
    catch (error) {if (!(error instanceof EffectRuntimeRequestError)) throw error;}
  }
  for (const [key, values] of CONTINUATION_POLICIES) {
    const raw = item[key];
    if (raw == null || raw === "") continue;
    const value = stripPythonWhitespace(scalarText(raw)).toLowerCase();
    if ((values as readonly string[]).includes(value)) result[key] = value;
  }
  for (const key of GENERATION_KEYS) {
    const value = item[key];
    if (value != null && value !== "" && (typeof value === "number" || typeof value === "boolean" || typeof value === "string" && SIGNED_INT_RE.test(value.trim()))) {
      const number = Math.trunc(Number(value));
      if (Number.isSafeInteger(number) && number >= 0) result[key] = number;
    }
  }
  if (item.action_kind != null && item.action_kind !== "") {
    const value = compactPythonWhitespace(text(item.action_kind)).toLowerCase();
    if (ACTION_KIND_RE.test(value)) result.action_kind = value;
  }
  if (item.task_domain != null && item.task_domain !== "") {
    const value = compactPythonWhitespace(text(item.task_domain)).toLowerCase();
    if (TASK_DOMAIN_RE.test(value)) result.task_domain = value;
  }
  const noFollowup = readNoFollowup(item.no_followup);
  if (noFollowup !== null) result.no_followup = noFollowup;
  if (DECLARATION_KEYS.some(key => item[key] != null && item[key] !== "")) {
    const command = typeof item.validation_command === "string" ? stripPythonWhitespace(item.validation_command) : item.validation_command;
    let argv = item.validation_command_argv ?? null;
    if (typeof argv === "string") {
      argv = stripPythonWhitespace(argv);
      if (!argv) argv = null;
      else {try {argv = JSON.parse(argv as string);} catch (error) {if (!(error instanceof SyntaxError)) throw error;}}
    }
    const timeout = typeof item.validation_timeout_seconds === "string" && UNSIGNED_INT_RE.test(item.validation_timeout_seconds.trim())
      ? Number(item.validation_timeout_seconds.trim()) : item.validation_timeout_seconds === "" ? null : item.validation_timeout_seconds ?? null;
    result.completion_validation_required = true;
    result.completion_validation_sha256 = canonicalAuthoritySha256({validation_command: command === "" ? null : command ?? null,
      validation_command_argv: argv, validation_label: item.validation_label === "" ? null : item.validation_label ?? null,
      validation_timeout_seconds: timeout});
    if (!Object.hasOwn(result, "completion_validation_revision")) result.completion_validation_revision = 0;
    if (!Object.hasOwn(result, "completion_validation_revision_history")) result.completion_validation_revision_history = [];
  }
  for (const key of DECLARATION_KEYS) delete result[key];
  return result;
}
