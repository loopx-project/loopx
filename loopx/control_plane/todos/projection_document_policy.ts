/** Single TypeScript owner for Todo projection document pointers, bounded active-view compaction, and marker inspection. */
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {compactPythonWhitespace, stripPythonWhitespace} from "../coordination/python_whitespace.ts";
import {legacyTodoPriority} from "./priority.ts";
import {id as normalizeTodoId} from "./read_codec.ts";

export const TODO_PROJECTION_DOCUMENT_POLICY_REQUEST_SCHEMA =
  "todo_projection_document_policy_request_v0";
export const TODO_PROJECTION_DOCUMENT_POLICY_RESULT_SCHEMA =
  "todo_projection_document_policy_result_v0";
export const TODO_PROJECTION_SECTION_SCHEMA_VERSION = "loopx_todo_section_projection_v0";

export const BOUNDED_ACTIVE_VIEW_MAX_DONE_ITEMS = 5;
export const BOUNDED_ACTIVE_VIEW_TEXT_LIMIT = 160;
export const BOUNDED_ACTIVE_VIEW_MAX_SCOPE_CHARS = 120;
export const BOUNDED_ACTIVE_VIEW_MAX_ACTIVE_NOTE_CHARS = 512;

const SQLITE_ARCHIVE_POINTER_PREFIX = "<!-- loopx:todo-archive-pointer authority=sqlite_v0 ";
const SQLITE_ARCHIVE_POINTER_COMMENT =
  SQLITE_ARCHIVE_POINTER_PREFIX +
  'query="loopx todo list --goal-id <goal-id> --include-archived" -->';

const SQLITE_ARCHIVE_OMITTABLE_FIELDS = [
  "text",
  "note",
  "evidence",
  "reason",
  "completion_result",
  "required_write_scopes",
] as const;

const BOUNDED_ACTIVE_VIEW_OMITTED_PROSE_FIELDS: ReadonlySet<string> = new Set([
  "note",
  "evidence",
  "reason",
  "completion_result",
]);

const FRONTMATTER_GOAL_ID_PATTERN = /^[A-Za-z0-9_.:-]+$/u;
const MARKER_PATTERN =
  /^<!-- loopx:todo-section-projection-v0 role=(?<role>user|agent|archive) provider_revision=(?<revision>[A-Za-z0-9_.:-]+) records_sha256=(?<digest>[a-f0-9]{64}) -->\r?$/u;
const ACTIVE_OMISSION_POINTER_PATTERN =
  /^<!-- loopx:todo-archive-pointer authority=sqlite_v0 scope=active_todo goal_id=(?<goal_id>[^ ]+) role=(?<role>user|agent) todo_id=(?<todo_id>[A-Za-z0-9_.:-]+) omitted_fields=(?<omitted_fields>[a-z_,]+) query="(?<query>[^"]+)" -->$/u;

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function pyScalarStr(value: unknown): string {
  if (typeof value === "string") return value;
  if (typeof value === "boolean") return value ? "True" : "False";
  if (value === null || value === undefined) return "";
  return String(value);
}

function rstripPythonWhitespace(value: string): string {
  let end = value.length;
  while (end > 0 && stripPythonWhitespace(value[end - 1]) === "") {
    end -= 1;
  }
  return value.slice(0, end);
}

function isDoneStatus(record: JsonObject): boolean {
  const status = typeof record.status === "string" ? stripPythonWhitespace(record.status).toLowerCase() : "";
  return status === "done" || record.done === true;
}

function splitPointerTokens(raw: string): string[] | null {
  const tokens: string[] = [];
  let current = "";
  let inToken = false;
  let quote: '"' | "'" | null = null;
  for (let i = 0; i < raw.length; i += 1) {
    const ch = raw[i];
    if (quote !== null) {
      if (ch === "\\" && quote === '"' && i + 1 < raw.length) {
        current += raw[i + 1];
        i += 1;
        continue;
      }
      if (ch === quote) {
        quote = null;
        continue;
      }
      current += ch;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      inToken = true;
      continue;
    }
    if (ch === "\\" && i + 1 < raw.length) {
      current += raw[i + 1];
      inToken = true;
      i += 1;
      continue;
    }
    if (ch === " " || ch === "\t" || ch === "\n" || ch === "\r") {
      if (inToken) {
        tokens.push(current);
        current = "";
        inToken = false;
      }
      continue;
    }
    current += ch;
    inToken = true;
  }
  if (quote !== null) return null;
  if (inToken) tokens.push(current);
  return tokens;
}

function parseStrictNonNegativeInt(raw: string | undefined): number | null {
  if (raw === undefined) return null;
  const trimmed = stripPythonWhitespace(raw);
  if (!/^[+-]?[0-9]+$/u.test(trimmed)) return null;
  const parsed = Number.parseInt(trimmed, 10);
  if (!Number.isSafeInteger(parsed) || parsed < 0) return null;
  return parsed;
}

export function formatSqliteArchivePointerComment(options: {
  archivedCount: number;
  activeDoneOmitted?: number;
  activeFieldsOmitted?: number;
  omittedFields?: readonly string[];
  omittedTodoIds?: readonly string[];
  goalId?: string | null;
}): string {
  const {
    archivedCount,
    activeDoneOmitted = 0,
    activeFieldsOmitted = 0,
    omittedFields = [],
    omittedTodoIds = [],
    goalId = null,
  } = options;
  const trimmedGoal = typeof goalId === "string" ? stripPythonWhitespace(goalId) : "";
  const resolvedGoal = trimmedGoal || "<goal-id>";
  const extraParts: string[] = [];
  if (activeFieldsOmitted > 0) {
    extraParts.push(`active_fields_omitted=${activeFieldsOmitted}`);
  }
  if (omittedTodoIds.length > 0) {
    extraParts.push(`omitted_todo_ids=${omittedTodoIds.join(",")}`);
  }
  if (omittedFields.length > 0) {
    extraParts.push(`omitted_fields=${omittedFields.join(",")}`);
  }
  if (trimmedGoal) {
    extraParts.push(`goal_id=${resolvedGoal}`);
  }
  if (omittedTodoIds.length > 0) {
    extraParts.push(
      `todo_query="loopx todo list --goal-id ${resolvedGoal} --todo-id ${omittedTodoIds[0]}"`,
    );
  }
  const extraSuffix = extraParts.length > 0 ? " " + extraParts.join(" ") : "";
  return (
    `${SQLITE_ARCHIVE_POINTER_PREFIX}archived_count=${archivedCount} ` +
    `active_done_omitted=${activeDoneOmitted}` +
    `${extraSuffix} ` +
    `query="loopx todo list --goal-id ${resolvedGoal} --include-archived" -->`
  );
}

export function isSqliteArchiveSummaryPointer(line: string, goalId: string): boolean {
  const text = line.replace(/[\r\n]+$/u, "");
  if (!text.startsWith(SQLITE_ARCHIVE_POINTER_PREFIX) || !text.endsWith(" -->")) {
    return false;
  }
  if (
    text === SQLITE_ARCHIVE_POINTER_COMMENT ||
    text === SQLITE_ARCHIVE_POINTER_COMMENT.replace(" --goal-id <goal-id>", "")
  ) {
    return true;
  }
  const tokens = splitPointerTokens(text.slice(SQLITE_ARCHIVE_POINTER_PREFIX.length, -4));
  if (tokens === null) return false;
  const fields: Record<string, string> = {};
  for (const token of tokens) {
    const eqIndex = token.indexOf("=");
    if (eqIndex < 0) return false;
    fields[token.slice(0, eqIndex)] = token.slice(eqIndex + 1);
  }
  const archivedCount = parseStrictNonNegativeInt(fields.archived_count);
  const activeDoneOmitted = parseStrictNonNegativeInt(fields.active_done_omitted);
  const activeFieldsOmitted = parseStrictNonNegativeInt(fields.active_fields_omitted ?? "0");
  if (archivedCount === null || activeDoneOmitted === null || activeFieldsOmitted === null) {
    return false;
  }
  const pointerGoal = Object.hasOwn(fields, "goal_id") ? fields.goal_id : null;
  if (pointerGoal !== null && pointerGoal !== goalId) {
    return false;
  }
  const todoIds = Object.hasOwn(fields, "omitted_todo_ids")
    ? fields.omitted_todo_ids.split(",")
    : [];
  const omittedFields = Object.hasOwn(fields, "omitted_fields")
    ? fields.omitted_fields.split(",")
    : [];
  const canonicalOmitted = SQLITE_ARCHIVE_OMITTABLE_FIELDS.filter((f) => omittedFields.includes(f));
  if (
    activeFieldsOmitted !== todoIds.length ||
    (omittedFields.length > 0) !== (todoIds.length > 0) ||
    todoIds.some((todoId) => normalizeTodoId(todoId) !== todoId) ||
    canonicalOmitted.length !== omittedFields.length ||
    canonicalOmitted.some((field, index) => field !== omittedFields[index])
  ) {
    return false;
  }
  const generated = formatSqliteArchivePointerComment({
    archivedCount,
    activeDoneOmitted,
    activeFieldsOmitted,
    omittedFields,
    omittedTodoIds: todoIds,
    goalId: pointerGoal,
  });
  return (
    text === generated ||
    (pointerGoal === null &&
      todoIds.length === 0 &&
      text === generated.replace(" --goal-id <goal-id>", ""))
  );
}

export function formatSqliteActiveOmissionPointerComment(options: {
  goalId: string | null;
  role: string;
  todoId: string;
  omittedFields: readonly string[];
}): string {
  const trimmedGoal = typeof options.goalId === "string" ? stripPythonWhitespace(options.goalId) : "";
  const resolvedGoal = trimmedGoal || "<goal-id>";
  const fieldsToken = options.omittedFields.join(",");
  return (
    `<!-- loopx:todo-archive-pointer authority=sqlite_v0 ` +
    `scope=active_todo goal_id=${resolvedGoal} role=${options.role} ` +
    `todo_id=${options.todoId} omitted_fields=${fieldsToken} ` +
    `query="loopx todo list --goal-id ${resolvedGoal} --todo-id ${options.todoId}" -->`
  );
}

export function activeReferencedTodoIds(activeRecords: readonly JsonObject[]): string[] {
  const referenced = new Set<string>();
  for (const record of activeRecords) {
    const rawResume = record.resume_when;
    if (typeof rawResume !== "string") continue;
    for (const clause of rawResume.split(/[,;]/u)) {
      const token = stripPythonWhitespace(clause);
      if (token.startsWith("todo_done:")) {
        const targetId = stripPythonWhitespace(token.slice("todo_done:".length));
        if (targetId) referenced.add(targetId);
      }
    }
  }
  return Array.from(referenced);
}

export function selectBoundedActiveRoleRecords(
  records: readonly JsonObject[],
  referencedIds: ReadonlySet<string>,
  maxDoneItems = BOUNDED_ACTIVE_VIEW_MAX_DONE_ITEMS,
): {selected: JsonObject[]; omittedDone: number} {
  const doneRecords = records.filter(isDoneStatus);
  if (doneRecords.length <= maxDoneItems) {
    return {selected: [...records], omittedDone: 0};
  }
  const tailDone = maxDoneItems > 0 ? doneRecords.slice(-maxDoneItems) : [];
  const retainedDoneIds = new Set<string>(referencedIds);
  for (const record of tailDone) {
    retainedDoneIds.add(pyScalarStr(record.todo_id));
  }
  const selected: JsonObject[] = [];
  let omittedDone = 0;
  for (const record of records) {
    const todoId = pyScalarStr(record.todo_id);
    if (!isDoneStatus(record) || retainedDoneIds.has(todoId)) {
      selected.push(record);
    } else {
      omittedDone += 1;
    }
  }
  return {selected, omittedDone};
}

export function compactRecordForBoundedActiveViewWithOmissions(
  record: JsonObject,
): {compacted: JsonObject; omittedFields: string[]} {
  const isDoneOrArchived = isDoneStatus(record) || record.archive_state === "archive";
  const compacted: JsonObject = {};
  const omittedSet = new Set<string>();
  for (const [key, value] of Object.entries(record)) {
    if (BOUNDED_ACTIVE_VIEW_OMITTED_PROSE_FIELDS.has(key)) {
      if (
        !isDoneOrArchived &&
        key === "note" &&
        typeof value === "string" &&
        Array.from(value).length <= BOUNDED_ACTIVE_VIEW_MAX_ACTIVE_NOTE_CHARS
      ) {
        compacted[key] = value;
      } else if (
        value !== null &&
        value !== undefined &&
        value !== "" &&
        !(Array.isArray(value) && value.length === 0)
      ) {
        omittedSet.add(key);
      }
      continue;
    }
    compacted[key] = value;
  }
  const scopes = compacted.required_write_scopes;
  if (Array.isArray(scopes)) {
    const totalScopeChars = scopes.reduce<number>(
      (sum, item) => sum + Array.from(pyScalarStr(item)).length,
      0,
    );
    if (totalScopeChars > BOUNDED_ACTIVE_VIEW_MAX_SCOPE_CHARS) {
      delete compacted.required_write_scopes;
      omittedSet.add("required_write_scopes");
    }
  }
  const rawText = compactPythonWhitespace(pyScalarStr(compacted.text));
  const rawPoints = Array.from(rawText);
  if (rawPoints.length > BOUNDED_ACTIVE_VIEW_TEXT_LIMIT) {
    const truncatedText =
      rstripPythonWhitespace(rawPoints.slice(0, BOUNDED_ACTIVE_VIEW_TEXT_LIMIT - 3).join("")) + "...";
    compacted.text = truncatedText;
    omittedSet.add("text");
    const parsed = legacyTodoPriority(truncatedText);
    if (parsed.priority !== null) {
      compacted.priority = parsed.priority;
      compacted.title = compactPythonWhitespace(parsed.title);
    } else {
      delete compacted.priority;
      delete compacted.title;
    }
  }
  const orderedOmitted = SQLITE_ARCHIVE_OMITTABLE_FIELDS.filter((field) => omittedSet.has(field));
  return {compacted, omittedFields: orderedOmitted};
}

export function projectBoundedActiveRole(options: {
  records: readonly JsonObject[];
  referencedIds: ReadonlySet<string>;
  goalId: string | null;
  role: string;
  maxDoneItems?: number;
}): {
  selected: JsonObject[];
  omittedDone: number;
  omittedEntries: JsonObject[];
  pointerComments: string[];
} {
  const {
    records,
    referencedIds,
    goalId,
    role,
    maxDoneItems = BOUNDED_ACTIVE_VIEW_MAX_DONE_ITEMS,
  } = options;
  const {selected, omittedDone} = selectBoundedActiveRoleRecords(records, referencedIds, maxDoneItems);
  const trimmedGoal = typeof goalId === "string" ? stripPythonWhitespace(goalId) : "";
  const queryGoalId = trimmedGoal || "<goal-id>";
  const compactedRecords: JsonObject[] = [];
  const omittedEntries: JsonObject[] = [];
  const pointerComments: string[] = [];
  for (const record of selected) {
    const {compacted, omittedFields} = compactRecordForBoundedActiveViewWithOmissions(record);
    compactedRecords.push(compacted);
    if (omittedFields.length > 0) {
      const todoId = pyScalarStr(record.todo_id);
      omittedEntries.push({
        todo_id: todoId,
        role,
        omitted_fields: omittedFields,
        query: `loopx todo list --goal-id ${queryGoalId} --todo-id ${todoId}`,
      });
      pointerComments.push(
        formatSqliteActiveOmissionPointerComment({
          goalId: trimmedGoal || null,
          role,
          todoId,
          omittedFields,
        }),
      );
    }
  }
  return {
    selected: compactedRecords,
    omittedDone,
    omittedEntries,
    pointerComments,
  };
}

const PYTHON_LINE_BREAK_RE = /\r\n|[\n\r\v\f\x1c-\x1e\u0085\u2028\u2029]/u;

function splitPythonLines(text: string): string[] {
  if (text.length === 0) return [];
  const parts = text.split(PYTHON_LINE_BREAK_RE);
  if (
    parts.length > 0 &&
    parts[parts.length - 1] === "" &&
    PYTHON_LINE_BREAK_RE.test(text.slice(-1))
  ) {
    parts.pop();
  }
  return parts;
}

export function extractFrontmatterGoalId(markdown: string): string | null {
  const lines = splitPythonLines(markdown);
  if (lines.length === 0 || stripPythonWhitespace(lines[0]) !== "---") {
    return null;
  }
  for (const line of lines.slice(1, 40)) {
    const stripped = stripPythonWhitespace(line);
    if (stripped === "---" || stripped === "...") break;
    for (const prefix of ["goal_id:", "adapter_id:"] as const) {
      if (stripped.startsWith(prefix)) {
        const rawCandidate = stripPythonWhitespace(stripped.slice(prefix.length));
        const candidate = rawCandidate.replace(/^["']+|["']+$/gu, "");
        if (candidate && FRONTMATTER_GOAL_ID_PATTERN.test(candidate)) {
          return candidate;
        }
      }
    }
  }
  return null;
}

export function recoveredTodoProjectionSkeleton(goalId: string): string {
  return (
    `---\ngoal_id: ${JSON.stringify(goalId)}\n---\n\n` +
    "# Recovered Todo projection\n\n" +
    "> Regenerated from canonical Todo authority. Non-Todo sections " +
    "are not in this provider snapshot and were not recovered. " +
    "This is a Todo projection, not a complete Goal-state restore.\n\n" +
    "## Agent Todo\n"
  );
}

export function inspectTodoSectionProjectionRegions(
  regions: readonly {role: string; lines: readonly string[]}[],
): JsonObject {
  const markers: JsonObject[] = [];
  const omittedActiveRecords: JsonObject[] = [];
  for (const region of regions) {
    for (const line of region.lines) {
      const stripped = line.replace(/[\r\n]+$/u, "");
      const markerMatch = MARKER_PATTERN.exec(stripped);
      if (markerMatch?.groups && markerMatch.groups.role === region.role) {
        markers.push({
          role: markerMatch.groups.role,
          revision: markerMatch.groups.revision,
          digest: markerMatch.groups.digest,
        });
      }
      const omissionMatch = ACTIVE_OMISSION_POINTER_PATTERN.exec(stripped);
      if (omissionMatch?.groups && omissionMatch.groups.role === region.role) {
        omittedActiveRecords.push({
          todo_id: omissionMatch.groups.todo_id,
          role: omissionMatch.groups.role,
          goal_id: omissionMatch.groups.goal_id,
          omitted_fields: omissionMatch.groups.omitted_fields.split(",").filter(Boolean),
          query: omissionMatch.groups.query,
        });
      }
    }
  }
  return {
    schema_version: TODO_PROJECTION_SECTION_SCHEMA_VERSION,
    section_count: markers.length,
    sections: markers,
    active_fields_omitted: omittedActiveRecords.length,
    omitted_active_records: omittedActiveRecords,
  };
}

export function evaluateTodoProjectionDocumentPolicy(params: JsonObject): JsonObject {
  if (!isRecord(params) || params.schema_version !== TODO_PROJECTION_DOCUMENT_POLICY_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      `todo.projection_document.evaluate requires schema_version=${TODO_PROJECTION_DOCUMENT_POLICY_REQUEST_SCHEMA}`,
    );
  }
  const operation = params.operation;
  if (typeof operation !== "string") {
    throw new EffectRuntimeRequestError("todo.projection_document.evaluate requires string operation");
  }
  let result: JsonValue;
  switch (operation) {
    case "format_archive_pointer":
      result = formatSqliteArchivePointerComment({
        archivedCount: Number(params.archived_count ?? 0),
        activeDoneOmitted: Number(params.active_done_omitted ?? 0),
        activeFieldsOmitted: Number(params.active_fields_omitted ?? 0),
        omittedFields: Array.isArray(params.omitted_fields)
          ? params.omitted_fields.map((v) => String(v))
          : [],
        omittedTodoIds: Array.isArray(params.omitted_todo_ids)
          ? params.omitted_todo_ids.map((v) => String(v))
          : [],
        goalId: typeof params.goal_id === "string" ? params.goal_id : null,
      });
      break;
    case "is_archive_summary_pointer":
      result = isSqliteArchiveSummaryPointer(String(params.line ?? ""), String(params.goal_id ?? ""));
      break;
    case "format_active_omission_pointer":
      result = formatSqliteActiveOmissionPointerComment({
        goalId: typeof params.goal_id === "string" ? params.goal_id : null,
        role: String(params.role ?? ""),
        todoId: String(params.todo_id ?? ""),
        omittedFields: Array.isArray(params.omitted_fields)
          ? params.omitted_fields.map((v) => String(v))
          : [],
      });
      break;
    case "active_referenced_ids": {
      const records = Array.isArray(params.active_records)
        ? params.active_records.filter(isRecord)
        : [];
      result = activeReferencedTodoIds(records);
      break;
    }
    case "select_bounded_active": {
      const records = Array.isArray(params.records) ? params.records.filter(isRecord) : [];
      const referenced = new Set<string>(
        Array.isArray(params.referenced_ids) ? params.referenced_ids.map((v) => String(v)) : [],
      );
      const maxDone =
        typeof params.max_done_items === "number"
          ? params.max_done_items
          : BOUNDED_ACTIVE_VIEW_MAX_DONE_ITEMS;
      const {selected, omittedDone} = selectBoundedActiveRoleRecords(records, referenced, maxDone);
      result = {selected, omitted_done: omittedDone};
      break;
    }
    case "compact_record": {
      if (!isRecord(params.record)) {
        throw new EffectRuntimeRequestError("compact_record requires record object");
      }
      const {compacted, omittedFields} = compactRecordForBoundedActiveViewWithOmissions(params.record);
      result = {compacted, omitted_fields: omittedFields};
      break;
    }
    case "project_bounded_active_role": {
      const records = Array.isArray(params.records) ? params.records.filter(isRecord) : [];
      const referenced = new Set<string>(
        Array.isArray(params.referenced_ids) ? params.referenced_ids.map((v) => String(v)) : [],
      );
      const maxDone =
        typeof params.max_done_items === "number"
          ? params.max_done_items
          : BOUNDED_ACTIVE_VIEW_MAX_DONE_ITEMS;
      const projected = projectBoundedActiveRole({
        records,
        referencedIds: referenced,
        goalId: typeof params.goal_id === "string" ? params.goal_id : null,
        role: String(params.role ?? ""),
        maxDoneItems: maxDone,
      });
      result = {
        selected: projected.selected,
        omitted_done: projected.omittedDone,
        omitted_entries: projected.omittedEntries,
        pointer_comments: projected.pointerComments,
      };
      break;
    }
    case "extract_frontmatter_goal_id":
      result = extractFrontmatterGoalId(String(params.markdown ?? ""));
      break;
    case "recovered_skeleton":
      result = recoveredTodoProjectionSkeleton(String(params.goal_id ?? ""));
      break;
    case "inspect_markers": {
      const rawRegions = Array.isArray(params.regions) ? params.regions : [];
      const regions = rawRegions
        .filter(isRecord)
        .map((r) => ({
          role: String(r.role ?? ""),
          lines: Array.isArray(r.lines) ? r.lines.map((l) => String(l)) : [],
        }));
      result = inspectTodoSectionProjectionRegions(regions);
      break;
    }
    default:
      throw new EffectRuntimeRequestError(
        `unsupported todo.projection_document.evaluate operation: ${operation}`,
      );
  }
  return {
    schema_version: TODO_PROJECTION_DOCUMENT_POLICY_RESULT_SCHEMA,
    result,
  };
}
