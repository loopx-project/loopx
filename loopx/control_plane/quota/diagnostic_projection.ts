/** Presentation of known Todo diagnostic lanes, after the decision is made.
 * No selection, authority, task-text shortening or suffix-based field removal.
 * Native callers provide the original capture reader; legacy callers retain
 * their explicit current-state detail command, which cannot recover an older
 * decision. This projection grants no admission or execution authority.
 */
import type {JsonObject} from "../effect_program.ts";
import {jsonObject, sourceNumberTokens} from "../runtime_decode.ts";
import {TODO_CANONICAL_READ_RECORD_FIELDS} from "../coordination/coordination_state_contract.ts";
import {canonicalAuthorityJson, authorityUnicodeCompare} from "../coordination/authority_store_codec.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";

type ProjectionPath = (string | number)[];
type ProjectionChange = {path: ProjectionPath; value: unknown} |
  {path: ProjectionPath; from: ProjectionPath} | {path: ProjectionPath; remove: true};

interface NumberTokenTrieNode {
  children?: Map<string | number, NumberTokenTrieNode>;
  token?: string;
  parsed?: number;
}

function lookupNumberTokenTrie(
  root: NumberTokenTrieNode,
  path: readonly (string | number)[],
): NumberTokenTrieNode | undefined {
  let node: NumberTokenTrieNode | undefined = root;
  for (let index = 0; index < path.length; index += 1) {
    node = node.children?.get(path[index]!);
    if (node === undefined) return undefined;
  }
  return node;
}

function contextObjectPaths(source: JsonObject): WeakMap<object, ProjectionPath> {
  const paths = new WeakMap<object, ProjectionPath>();
  const index = (value: object, path: ProjectionPath): void => {
    paths.set(value, path);
    if (Array.isArray(value)) {
      for (let i = 0; i < value.length; i += 1) {
        const item = value[i];
        if (item !== null && typeof item === "object" && !paths.has(item)) {
          index(item, [...path, i]);
        }
      }
      return;
    }
    const record = value as JsonObject;
    for (const key of Object.keys(record)) {
      const item = record[key];
      if (item !== null && typeof item === "object" && !paths.has(item)) {
        index(item, [...path, key]);
      }
    }
  };
  index(source, []);
  return paths;
}

/** Sparse IO number spellings distinguish facts already rounded by JSON.parse.
 * This is source identity for pure projection, not a second decision owner or
 * a new hash codec. Native JS callers need no metadata. Never copy full bodies
 * just to decide whether two registered carriers can share their source. */
export function contextSourceIdentity(source: JsonObject, supplied?: unknown):
    (value: unknown, path: ProjectionPath) => string {
  if (supplied === undefined) return value => JSON.stringify(canonicalAuthorityJson(value));
  const tokens = sourceNumberTokens(source, supplied);
  if (!tokens.length) return value => JSON.stringify([canonicalAuthorityJson(value), []]);
  const paths = contextObjectPaths(source);
  const trieRoot: NumberTokenTrieNode = {};
  for (let index = 0; index < tokens.length; index += 1) {
    const item = tokens[index]!;
    let node = trieRoot;
    for (let step = 0; step < item.path.length; step += 1) {
      const segment = item.path[step]!;
      let children = node.children;
      if (children === undefined) {
        children = new Map();
        node.children = children;
      }
      let next = children.get(segment);
      if (next === undefined) {
        next = {};
        children.set(segment, next);
      }
      node = next;
    }
    node.token = item.token;
    node.parsed = JSON.parse(item.token);
  }
  return (value, path) => {
    const relative: {path: ProjectionPath; sortKey: string; token: string}[] = [];
    const targetStack: ProjectionPath = [];
    // Follow retained objects, including containers moved by source edits.
    // Removed carriers must not leave ghost numeric facts in the new digest.
    const visit = (item: unknown, originNode: NumberTokenTrieNode | undefined): void => {
      if (item !== null && typeof item === "object") {
        const mapped = paths.get(item);
        const activeNode = mapped !== undefined ? lookupNumberTokenTrie(trieRoot, mapped) : originNode;
        const children = activeNode?.children;
        if (Array.isArray(item)) {
          for (let i = 0; i < item.length; i += 1) {
            if (!(i in item)) continue;
            const child = item[i];
            if (child !== null && typeof child === "object") {
              targetStack.push(i);
              visit(child, children?.get(i));
              targetStack.pop();
            } else if (typeof child === "number" && children !== undefined) {
              const leaf = children.get(i);
              if (leaf?.token !== undefined && Object.is(leaf.parsed, child)) {
                const target = [...targetStack, i];
                relative.push({path: target, sortKey: JSON.stringify(target), token: leaf.token});
              }
            }
          }
          return;
        }
        const record = item as JsonObject;
        const keys = Object.keys(record);
        for (let index = 0; index < keys.length; index += 1) {
          const key = keys[index]!;
          const child = record[key];
          if (child !== null && typeof child === "object") {
            targetStack.push(key);
            visit(child, children?.get(key));
            targetStack.pop();
          } else if (typeof child === "number" && children !== undefined) {
            const leaf = children.get(key);
            if (leaf?.token !== undefined && Object.is(leaf.parsed, child)) {
              const target = [...targetStack, key];
              relative.push({path: target, sortKey: JSON.stringify(target), token: leaf.token});
            }
          }
        }
      } else if (typeof item === "number" && originNode?.token !== undefined && Object.is(originNode.parsed, item)) {
        const target = targetStack.slice();
        relative.push({path: target, sortKey: JSON.stringify(target), token: originNode.token});
      }
    };
    visit(value, lookupNumberTokenTrie(trieRoot, path));
    // Sort encoded relative paths, so original object insertion order is not
    // mistaken for a content difference. Keep token strings separate from data.
    if (relative.length > 1) {
      relative.sort((left, right) => authorityUnicodeCompare(left.sortKey, right.sortKey));
    }
    const pairs = relative.map((entry) => [entry.path, entry.token]);
    return JSON.stringify([canonicalAuthorityJson(value), pairs]);
  };
}

/** Return only display edits, never round-trip unrelated source facts through
 * JavaScript numbers. References address the immutable input, including bodies
 * moved into source_projection. Native wire may omit same-path copies;
 * identity derivation retains their numeric lineage. Python only applies edits. */
export type ProjectionSourceValues = WeakMap<object, Map<string, ProjectionPath>>;

/** Retain scalar lineage when a display lens copies or renames source fields. */
export function contextProjectionRetainFields(source: JsonObject, values: ProjectionSourceValues) {
  const paths = contextObjectPaths(source);
  return (projected: JsonObject, original: JsonObject,
      fields: readonly (string | readonly [string, string])[] = Object.keys(projected)): JsonObject => {
    const path = paths.get(original), originals = values.get(original);
    if (!path && !originals) return projected;
    const retained = values.get(projected) ?? new Map<string, ProjectionPath>();
    for (const field of fields) {
      const [from, to] = typeof field === "string" ? [field, field] : field;
      if (!Object.hasOwn(projected, to) || typeof projected[to] !== "number" ||
          !Object.hasOwn(original, from) || typeof original[from] !== "number") continue;
      const origin = originals?.get(from) ?? (path && [...path, from]);
      if (origin) retained.set(to, origin);
    }
    if (retained.size) values.set(projected, retained);
    return projected;
  };
}

export function contextProjectionChanges(source: JsonObject, projected: JsonObject,
    sourceValues?: ProjectionSourceValues, base: JsonObject = source, omitSamePathSources = false): {changes: ProjectionChange[]} {
  const paths = contextObjectPaths(source), changes: ProjectionChange[] = [];
  const path: ProjectionPath = [];
  const visit = (before: unknown, after: unknown, parent?: object): void => {
    const original = parent && sourceValues?.get(parent)?.get(String(path.at(-1)));
    if (original) {
      if (!omitSamePathSources || original.length !== path.length || original.some((key, i) => key !== path[i]))
        changes.push({path: path.slice(), from: original});
      return;
    }
    if (Object.is(before, after)) return;
    const from = after !== null && typeof after === "object" ? paths.get(after) : undefined;
    if (from) { changes.push({path: path.slice(), from}); return; }
    if (Array.isArray(after)) {
      const old = Array.isArray(before) ? before : [];
      if (!Array.isArray(before)) changes.push({path: path.slice(), value: []});
      for (let i = 0; i < after.length; i += 1) {
        if (!(i in after)) continue;
        path.push(i);
        visit(old[i], after[i], after);
        path.pop();
      }
      // Remove from the end so earlier indices retain their original meaning.
      for (let i = old.length - 1; i >= after.length; i--) changes.push({path: [...path, i], remove: true});
    } else if (jsonObject(after)) {
      const start = changes.length;
      const old = jsonObject(before) ?? {};
      if (!jsonObject(before)) changes.push({path: path.slice(), value: {}});
      for (const key of Object.keys(old))
        if (!Object.hasOwn(after as JsonObject, key)) changes.push({path: [...path, key], remove: true});
      const afterRecord = after as JsonObject;
      for (const key of Object.keys(afterRecord)) {
        path.push(key);
        visit(Object.hasOwn(old, key) ? old[key] : undefined, afterRecord[key], after as object);
        path.pop();
      }
      // Small scalar records can cost less than separate removal paths.
      // Keep source-lineage and numeric edits on their existing exact codec.
      // The transport addresses properties; its consumer rejects root replacements.
      if (path.length > 0 && changes.length - start > 1 && Object.values(after as JsonObject).every(
          value => value === null || typeof value === "string" || typeof value === "boolean")) {
        const edits = changes.slice(start), replacement = {path: path.slice(), value: after};
        if (!edits.some(edit => "from" in edit) &&
            Buffer.byteLength(JSON.stringify([replacement])) < Buffer.byteLength(JSON.stringify(edits)))
          changes.splice(start, edits.length, replacement);
      }
    } else changes.push({path: path.slice(), value: after});
  };
  visit(base, projected);
  return {changes};
}

/** Compare a pure edit result using the same original number spellings.
 * References are IO lineage. */
export function contextProjectionIdentity(source: JsonObject, projected: JsonObject,
    supplied?: unknown, sourceValues?: ProjectionSourceValues): string {
  if (supplied === undefined) return JSON.stringify(canonicalAuthorityJson(projected));
  // Validate every supplied path/token before deriving identities from it.
  contextSourceIdentity(source, supplied);
  const tokens = supplied as [ProjectionPath, string][];
  const result: [ProjectionPath, string][] = [];
  const edits = contextProjectionChanges(source, projected, sourceValues).changes;
  for (const edit of edits) {
    if (!("from" in edit)) continue;
    for (const [path, token] of tokens) {
      if (edit.from.every((key, i) => path[i] === key))
        result.push([[...edit.path, ...path.slice(edit.from.length)], token]);
    }
  }
  return contextSourceIdentity(projected, result)(projected, []);
}

const AGENT_LIMITS: Readonly<Record<string, number>> = {
  first_executable_items: 3, unclaimed_priority_open_items: 3,
  monitor_due_items: 1, monitor_capability_blocked_due_items: 2,
  monitor_schedule_gap_items: 1, current_agent_blocker_items: 2,
};
const USER_LIMITS: Readonly<Record<string, number>> = {
  first_open_items: 3, gate_open_items: 3, active_next_action_items: 3,
};
// These are registered summary diagnostics, not a pattern over future lists.
const DIAGNOSTIC_LANES = new Set([
  "items", "first_open_items", "first_executable_items", "gate_open_items",
  "monitor_open_items", "monitor_due_items", "watch_only_monitor_due_items",
  "non_watch_only_monitor_due_items", "monitor_capability_blocked_due_items",
  "monitor_schedule_gap_items", "active_next_action_items", "active_next_action_executable_items",
  "backlog_items", "executable_backlog_items", "unclaimed_priority_open_items",
  "claimed_open_items", "claimed_advancement_open_items", "claimed_monitor_open_items",
  "current_agent_claimed_open_items", "current_agent_claimed_advancement_items",
  "current_agent_claimed_monitor_items", "claimed_by_others_items", "current_agent_blocker_items",
  "deferred_items", "deferred_resume_candidates", "current_agent_deferred_resume_candidates",
  "unclaimed_deferred_resume_candidates", "other_agent_deferred_resume_candidates",
  "executor_excluded_self_deferred_resume_candidates", "resume_blocked_items", "blocker_items",
  "recent_completed_advancement_items", "completed_without_successor_items",
  "other_agent_bound_user_action_items",
]);

/** A task view can imply the emptiness of known diagnostic lanes. Preserve all
 * counts, rows, references and upstream truncation evidence in their own fields. */
export function omitEmptyTaskTodoLanes(payload: JsonObject): JsonObject {
  const result = {...payload};
  for (const root of ["agent_todo_summary", "user_todo_summary"]) {
    const summary = jsonObject(payload[root]);
    if (summary?.schema_version !== "todo_summary_v0") continue;
    const compaction = jsonObject(summary.payload_compaction);
    const compactedLanes = jsonObject(compaction?.compacted_lanes);
    if (Object.hasOwn(summary, "payload_compaction") &&
        (compaction?.schema_version !== "quota_todo_summary_payload_compaction_v0" || !compactedLanes)) continue;
    const references = new Set(Object.values(summary));
    const visible = {...summary};
    for (const lane of DIAGNOSTIC_LANES) {
      const rows = summary[lane];
      if (Array.isArray(rows) && rows.length === 0 && !Object.hasOwn(compactedLanes ?? {}, lane) &&
          !references.has(`$.${root}.${lane}`)) {
        delete visible[lane];
      }
    }
    result[root] = visible;
  }
  return result;
}

/** Complete contracts keep one literal copy of equal summary lanes. A reference
 * names an array in this same signed document, never a fresh Todo read. Only
 * registered lanes participate; counts, candidate collections and unknown fields
 * retain their original values. Consumers resolve before applying display caps. */
export function resolveQuotaSummaryLanes(payload: JsonObject): JsonObject {
  let result = payload;
  for (const role of ["agent", "user"] as const) {
    const root = `${role}_todo_summary`, summary = jsonObject(payload[root]);
    if (!summary || summary.schema_version !== undefined && summary.schema_version !== "todo_summary_v0") continue;
    let expanded = summary;
    for (const lane of DIAGNOSTIC_LANES) {
      const key = `${lane}_ref`;
      if (!Object.hasOwn(summary, key)) continue;
      const reference = summary[key];
      const prefix = `$.${root}.`;
      const owner = typeof reference === "string" && reference.startsWith(prefix)
        ? reference.slice(prefix.length) : "";
      if (Object.hasOwn(summary, lane) || !DIAGNOSTIC_LANES.has(owner)
          || !Array.isArray(summary[owner]) || Object.hasOwn(summary, `${owner}_ref`)) {
        throw new EffectRuntimeRequestError("Todo summary lane reference requires one literal array in the same summary");
      }
      expanded = {...expanded, [lane]: summary[owner]};
      delete expanded[key];
    }
    if (expanded !== summary) result = {...result, [root]: expanded};
  }
  return result;
}

export function referenceQuotaSummaryLanes(payload: JsonObject,
    identity = contextSourceIdentity(payload)): JsonObject {
  let result = resolveQuotaSummaryLanes(payload);
  for (const role of ["agent", "user"] as const) {
    const root = `${role}_todo_summary`, summary = jsonObject(result[root]);
    if (!summary || summary.schema_version !== undefined && summary.schema_version !== "todo_summary_v0") continue;
    const owners = new Map<string, string>();
    let shared = summary;
    // Retain the normally visible lane first. Full-source composition shares
    // exact arrays, including any future item fields, without selecting work.
    const preferred = role === "agent" ? "first_executable_items" : "first_open_items";
    for (const lane of [preferred, ...DIAGNOSTIC_LANES].filter((key, index, keys) => keys.indexOf(key) === index)) {
      const value = summary[lane];
      if (!Array.isArray(value) || value.length === 0 || Object.hasOwn(summary, `${lane}_ref`)) continue;
      const encoded = identity(value, [root, lane]);
      const owner = owners.get(encoded);
      if (!owner) { owners.set(encoded, lane); continue; }
      const reference = `$.${root}.${owner}`;
      const inlineBytes = Buffer.byteLength(JSON.stringify({[lane]: value}), "utf8");
      const referenceBytes = Buffer.byteLength(JSON.stringify({[`${lane}_ref`]: reference}), "utf8");
      if (inlineBytes <= referenceBytes) continue;
      shared = {...shared, [`${lane}_ref`]: reference};
      delete shared[lane];
    }
    if (shared !== summary) result = {...result, [root]: shared};
  }
  return result;
}
// The read codec adds these display fields to canonical records. Retain them
// on visible items; they do not make a known diagnostic list a future schema.
const ITEM_FIELDS = new Set<string>([...TODO_CANONICAL_READ_RECORD_FIELDS, "index", "content_revision"]);

export const TODO_CONTEXT_REFERENCE_INSTRUCTION =
  "A Todo row with context_ref is exactly the complete row at that JSON pointer in THIS required view. "
  + "Use that row for every referenced lane; all constraints, evidence, ownership and order still apply. "
  + "No detail read or older baseline is needed. Missing target content requires recovery of this same capture before dependent work.";

type TodoContextReference = {path: ProjectionPath; from: ProjectionPath; value: {todo_id: string; context_ref: string}};

/** Exact repeated records remain fully available in this model view. Unlike
 * diagnostic omission, this preserves every lane's membership and ordering,
 * including structured dependencies and handoffs. No relevance is inferred. */
export function quotaSummaryReferences(payload: JsonObject, minimumSavings = 0,
    identity = contextSourceIdentity(payload)): TodoContextReference[] {
  const references: TodoContextReference[] = [];
  let savings = 0;
  const safeNumbers = (value: unknown): boolean => typeof value === "number"
    ? Number.isSafeInteger(value) && !Object.is(value, -0)
    : value === null || typeof value !== "object" || Object.values(value).every(safeNumbers);
  for (const root of ["agent_todo_summary", "user_todo_summary"]) {
    const summary = jsonObject(payload[root]);
    if (summary?.schema_version !== "todo_summary_v0") continue;
    const seen = new Map<string, ProjectionPath>();
    const referenceRows = (rows: unknown, lanePath: ProjectionPath): void => {
      if (!Array.isArray(rows)) return;
      rows.forEach((value, index) => {
        const row = jsonObject(value);
        if (!row || row.schema_version !== "todo_item_v0" || typeof row.todo_id !== "string"
            || !row.todo_id || !Object.keys(row).every(key => ITEM_FIELDS.has(key)) || !safeNumbers(row)) return;
        const path = [...lanePath, index], key = identity(row, path);
        const from = seen.get(key);
        if (!from) { seen.set(key, path); return; }
        // Keep the original literal as the target; references never form chains.
        const reference = {todo_id: row.todo_id, context_ref: "/" + from.join("/")};
        const saved = Buffer.byteLength(JSON.stringify(row)) - Buffer.byteLength(JSON.stringify(reference));
        if (saved > 0) {
          references.push({path, from, value: reference});
          savings += saved;
        }
      });
    };
    for (const [lane, rows] of Object.entries(summary))
      if (DIAGNOSTIC_LANES.has(lane)) referenceRows(rows, [root, lane]);
    const scope = jsonObject(summary.claim_scope);
    if (root === "agent_todo_summary" && scope?.schema_version === "agent_claim_scope_v0")
      for (const lane of ["other_agent_claimed_items", "blocked_claimed_items"])
        referenceRows(scope[lane], [root, "claim_scope", lane]);
  }
  return savings > minimumSavings ? references : [];
}

function knownItem(value: unknown): boolean {
  const scalar = (value: unknown) => value === null || ["string", "number", "boolean"].includes(typeof value);
  const item = jsonObject(value);
  return item !== null && (item.schema_version === undefined || item.schema_version === "todo_item_v0") &&
    Object.entries(item).every(([key, field]) => ITEM_FIELDS.has(key) &&
      (scalar(field) || (Array.isArray(field) && field.every(scalar))));
}

function compactSummary(summary: JsonObject, role: "agent" | "user", detail: string, captured: boolean): JsonObject {
  if (summary.schema_version !== undefined && summary.schema_version !== "todo_summary_v0") return summary;
  const limits = role === "agent" ? AGENT_LIMITS : USER_LIMITS;
  const schema = role === "agent" ? "quota_cli_todo_summary_compaction_v0" : "quota_cli_user_todo_summary_compaction_v0";
  const compact = {...summary}, previous = jsonObject(summary.payload_compaction);
  const owned = previous?.schema_version === schema;
  const omitted: JsonObject = {...(owned ? jsonObject(previous?.omitted_lanes) : {})};
  for (const [key, value] of Object.entries(summary)) {
    if (!DIAGNOSTIC_LANES.has(key) || !Array.isArray(value)) continue;
    const limit = limits[key] ?? 0;
    // Preserve each unfamiliar record verbatim, wherever it occurs. One such
    // record must not disable the existing projection for every known sibling.
    const retained = value.filter((item, i) => i < limit || !knownItem(item));
    if (limit || retained.length) compact[key] = retained;
    else delete compact[key];
    if (value.length > retained.length) omitted[key] = value.length - retained.length;
  }
  for (const [parentKey, fields] of [
    ["claim_scope", ["other_agent_claimed_items", "blocked_claimed_items"]],
    ["todo_succession_warning", ["items"]],
  ] as const) {
    const parent = jsonObject(summary[parentKey]);
    if (!parent) continue;
    const projected = {...parent};
    for (const key of fields) {
      const value = parent[key];
      if (!Array.isArray(value)) continue;
      if (parentKey === "todo_succession_warning" && !Object.hasOwn(parent, "todo_ids")) {
        const ids = value.map(item => jsonObject(item)?.todo_id).filter(id => typeof id === "string" && id).slice(0, 3);
        if (ids.length) projected.todo_ids = ids;
      }
      const retained = value.filter(item => !knownItem(item));
      if (retained.length) projected[key] = retained;
      else delete projected[key];
      if (value.length > retained.length) omitted[`${parentKey}.${key}`] = value.length - retained.length;
    }
    compact[parentKey] = projected;
  }
  const metadata: JsonObject = {...(owned ? previous : previous ? {source_projection: previous} : {}),
    schema_version: schema,
    retained_item_lanes: Object.keys(limits).filter(key => key !== "current_agent_blocker_items" ||
      (Array.isArray(summary[key]) && (summary[key] as unknown[]).length > 0)).sort(),
    omitted_lanes: omitted};
  // A removed lane has zero visible rows. Fold its known upstream truncation
  // into one total instead of describing an intermediate list no longer shown.
  // Retained lanes still need the source's text/row truncation evidence. Unknown
  // schemas, fields or inconsistent counts remain verbatim for diagnosis.
  if (!owned && previous?.schema_version === "quota_todo_summary_payload_compaction_v0") {
    const lanes = jsonObject(previous.compacted_lanes);
    if (lanes) {
      const remaining = {...lanes};
      for (const [key, value] of Object.entries(lanes)) {
        const counts = jsonObject(value), rows = summary[key];
        if (Object.hasOwn(compact, key) || !Array.isArray(rows) || !counts ||
            Object.keys(counts).some(field => field !== "shown" && field !== "total") ||
            !Number.isSafeInteger(counts.shown) || !Number.isSafeInteger(counts.total) ||
            counts.shown !== rows.length || (counts.total as number) < rows.length ||
            omitted[key] !== rows.length) continue;
        omitted[key] = counts.total;
        delete remaining[key];
      }
      metadata.source_projection = {...previous, compacted_lanes: remaining};
    }
  }
  delete metadata.full_detail_cold_path;
  delete metadata.full_detail_capture_ref;
  metadata[captured ? "full_detail_capture_ref" : "full_detail_cold_path"] = detail;
  compact.payload_compaction = metadata;
  return compact;
}

/** Only a bound selection may suppress durable next actions. Compare mirrors
 * against their original paths, before removing any displayed fields. */
export function projectCliActions(source: JsonObject, detail: boolean,
    identity: ReturnType<typeof contextSourceIdentity>): JsonObject {
  const result = {...source}, lane = jsonObject(source.agent_lane_next_action);
  if (lane) {
    const copy = {...lane};
    delete copy.content_revision;
    if (!detail && typeof lane.title === "string" && typeof lane.text === "string" &&
        (lane.text === lane.title || lane.text.endsWith(" " + lane.title))) delete copy.title;
    result.agent_lane_next_action = copy;
  }
  if (detail) return result;
  const route = jsonObject(source.goal_route_hint), others = route?.other_agent_next_actions;
  if (route && Array.isArray(others) && others.length) {
    const copy = {...route};
    delete copy.other_agent_next_actions;
    result.goal_route_hint = {...copy, other_agent_next_action_count: others.length,
      other_agent_next_actions_detail_ref: "quota should-run --include-detail agent-todos"};
  }
  const todo = jsonObject(source.selected_todo)?.todo_id;
  const bound = typeof todo === "string" && todo.trim() && route?.selected_action_differs_from_durable === true
    && jsonObject(route.current_agent_next_action)?.todo_id === todo;
  const warning = jsonObject(source.next_action_projection_warning);
  const copy = {...warning}, refs = {...jsonObject(copy.projection_refs)};
  let shadowed = false;
  for (const key of ["active_state_next_action", "latest_run_recommended_action", "agent_lane_next_action"]) {
    const isLane = key === "agent_lane_next_action";
    if (!isLane && bound && source[key]) {
      delete result[key];
      delete copy[key];
      delete refs[key];
      shadowed = true;
    } else if (warning && Object.hasOwn(warning, key) && Object.hasOwn(source, key)) {
      const path = isLane && lane ? [key, "text"] : [key];
      const value = isLane && lane ? lane.text : source[key];
      if (value !== undefined && identity(value, path) === identity(warning[key], ["next_action_projection_warning", key])) {
        delete copy[key];
        refs[key] = "$." + key;
      }
    }
  }
  if (warning) {
    if (shadowed) copy.shadowed_by = "$.selected_todo";
    if (Object.keys(refs).length) copy.projection_refs = refs;
    else if (shadowed) delete copy.projection_refs;
    result.next_action_projection_warning = copy;
  }
  return result;
}

/** A coarse operation for all current callers, never a bridge call per row. */
export function projectQuotaDiagnostics(payload: JsonObject, options: JsonObject = {}): JsonObject {
  const agentDetail = options.agent_detail === true, userDetail = options.user_detail === true;
  const captured = options.capture_ref === "$.source_capture";
  const command = (role: "agent" | "user", mode: string) =>
    captured ? "$.source_capture" : `quota ${mode} --include-detail ${role}-todos`;
  if ((payload.mode === "status" || payload.mode === "plan") && jsonObject(payload.groups)) {
    const row = (value: unknown): unknown => {
      const source = jsonObject(value);
      if (!source) return value;
      const result = {...source};
      for (const role of ["agent", "user"] as const) {
        const key = `${role}_todos`, summary = jsonObject(source[key]);
        if (summary && !(role === "agent" ? agentDetail : userDetail))
          result[key] = compactSummary(summary, role, command(role, String(payload.mode)), captured);
      }
      return result;
    };
    return {...payload, groups: Object.fromEntries(Object.entries(payload.groups as JsonObject)
      .map(([state, rows]) => [state, Array.isArray(rows) ? rows.map(row) : rows])),
      ...(Object.hasOwn(payload, "next_automatic_turn") ? {next_automatic_turn: row(payload.next_automatic_turn)} : {})};
  }
  const result = {...payload}, roles: string[] = [];
  for (const role of ["agent", "user"] as const) {
    const key = `${role}_todo_summary`, summary = jsonObject(payload[key]);
    if (!summary || (role === "agent" ? agentDetail : userDetail)) continue;
    result[key] = compactSummary(summary, role, command(role, "should-run"), captured);
    if (result[key] !== summary) roles.push(role);
  }
  if (roles.length) result.todo_summary_projection = {
    schema_version: "quota_cli_todo_summary_compaction_v0", mode: "compact_hot_path",
    compacted_roles: roles, detail_ref: command(roles[0] === "agent" ? "agent" : "user", "should-run"),
  };
  // Candidate collections and portfolio text are decision context, not mere
  // duplicate counters. Preserve them rather than relying on a fresh guard
  // or a truncated summary to recover a different candidate's requirements.
  return result;
}
