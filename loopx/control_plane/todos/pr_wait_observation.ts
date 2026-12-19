/** Poll only exact unfinished PR dependencies, independent of review queue membership.
 * This read plan grants no Todo transition or delivery authority. Python transports
 * GitHub metadata; the existing merge-event reducer remains the satisfaction owner.
 */
import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { requireJsonObject, requireNonEmptyString } from "../runtime_decode.ts";
import { evaluateTodoResumeConditions, normalizeTodoResumeWhen,
  TODO_RESUME_EVALUATION_REQUEST_SCHEMA_VERSION, TODO_RESUME_NORMALIZE_REQUEST_SCHEMA_VERSION,
  readTodoResumeRolloutEvents, todoDoneResumeTargetId,
} from "./resume_condition.ts";
import { canonicalTodoReadItems, structureCanonicalTodo } from "./read_codec.ts";
import { collectCanonicalTodoSource } from "./read_transaction.ts";

export const PR_WAIT_OBSERVATION_REQUEST = "todo_pr_wait_observation_request_v0";
export const PR_WAIT_OBSERVATION_RESULT = "todo_pr_wait_observation_result_v0";
// Local classification of existing validation events, not a second PR lifecycle.
export const PR_WAIT_OBSERVATION_CLASSIFICATION = "pr_wait_observation";
export const PR_WAIT_POLL_INTERVAL_SECONDS = 1800;
const MAX_POLL_TARGETS = 4;

function clock(value: unknown): number | null {
  if (typeof value !== "string") return null;
  const normalized = normalizeTodoResumeWhen({schema_version: TODO_RESUME_NORMALIZE_REQUEST_SCHEMA_VERSION,
    resume_when: `resume_at:${value}`});
  return normalized ? Date.parse(normalized.slice("resume_at:".length)) : null;
}

export function planPrWaitObservations(value: unknown): JsonObject {
  const request = requireJsonObject(value, "PR wait observation request");
  if (request.schema_version !== PR_WAIT_OBSERVATION_REQUEST || !Array.isArray(request.items)
    || !Array.isArray(request.rollout_events)) throw new EffectRuntimeRequestError("invalid PR wait observation request");
  const actor = requireNonEmptyString(request.agent_id, "agent_id");
  const now = clock(request.generated_at);
  if (now === null) throw new EffectRuntimeRequestError("PR observation requires a timezone-aware clock");
  const activeRows = request.items.map(row => requireJsonObject(row, "PR wait Todo"))
    .filter(row => row.role === "agent" && ["open", "deferred", "blocked"].includes(String(row.status))
      && row.task_class === "advancement_task"
      && (row.archive_state == null || row.archive_state === "active"));
  const byId = new Map<string, JsonObject>();
  for (const row of activeRows) {
    if (typeof row.todo_id === "string" && row.todo_id.trim()) {
      byId.set(row.todo_id.trim().toLowerCase(), row);
    }
  }
  const notExcluded = (row: JsonObject): boolean =>
    !(Array.isArray(row.excluded_agents) && row.excluded_agents.includes(actor));
  const actorOwnedOrUnclaimed = (row: JsonObject): boolean =>
    (!row.claimed_by || row.claimed_by === actor) && notExcluded(row);
  const reachablePrerequisites = new Set<string>();
  const queue = activeRows.filter(actorOwnedOrUnclaimed)
    .map(row => todoDoneResumeTargetId(row.resume_when))
    .filter((id): id is string => id !== null);
  while (queue.length > 0) {
    const nextId = queue.shift()!;
    if (reachablePrerequisites.has(nextId)) continue;
    reachablePrerequisites.add(nextId);
    const target = byId.get(nextId);
    const upstream = target && notExcluded(target) ? todoDoneResumeTargetId(target.resume_when) : null;
    if (upstream && !reachablePrerequisites.has(upstream)) queue.push(upstream);
  }
  const items = activeRows.filter(row => notExcluded(row)
    && (actorOwnedOrUnclaimed(row)
      || (typeof row.todo_id === "string" && reachablePrerequisites.has(row.todo_id.trim().toLowerCase()))));
  const evaluation = evaluateTodoResumeConditions({schema_version: TODO_RESUME_EVALUATION_REQUEST_SCHEMA_VERSION,
    items, source_items: [], rollout_events: request.rollout_events, kinds: ["pr_merged"]});
  const targets = new Map<string, JsonObject>();
  const unresolved: JsonObject[] = [];
  for (const row of evaluation.conditions as JsonObject[]) {
    const condition = requireJsonObject(row.condition, "PR wait condition");
    if (condition.kind !== "pr_merged" || condition.satisfied === true) continue;
    if (typeof condition.pr_repo !== "string" || typeof condition.pr_number !== "number"
      || condition.repository_binding_state === "ambiguous") {
      unresolved.push({todo_id: row.todo_id, resume_when: condition.resume_when});
      continue;
    }
    const ref = `${condition.pr_repo}#${condition.pr_number}`;
    const target = targets.get(ref) ?? {pr_ref: ref, repo: condition.pr_repo,
      number: condition.pr_number, url: `https://github.com/${condition.pr_repo}/pull/${condition.pr_number}`,
      todo_ids: [], last_checked_at: null, last_observed_state: null};
    (target.todo_ids as JsonObject[string][]).push(row.todo_id);
    targets.set(ref, target);
  }
  for (const raw of request.rollout_events) {
    const event = requireJsonObject(raw, "PR observation event");
    if (event.event_kind !== "validation" || event.classification !== PR_WAIT_OBSERVATION_CLASSIFICATION) continue;
    const refs = event.code_refs as JsonObject | undefined;
    const target = typeof refs?.pr_ref === "string" ? targets.get(refs.pr_ref) : undefined;
    const at = clock(event.recorded_at);
    if (!target || at === null || at > now) continue;
    const prior = clock(target.last_checked_at);
    if (prior === null || at > prior) {
      target.last_checked_at = event.recorded_at;
      target.last_observed_state = event.status ?? null;
    }
  }
  const waiting: JsonObject[] = [...targets.values()].map(target => ({...target,
    next_due_at: target.last_checked_at === null ? request.generated_at
      : new Date(clock(target.last_checked_at)! + PR_WAIT_POLL_INTERVAL_SECONDS * 1000).toISOString()}));
  const due = waiting.filter(target => clock(target.next_due_at)! <= now)
    .sort((a, b) => clock(a.next_due_at)! - clock(b.next_due_at)! || String(a.pr_ref).localeCompare(String(b.pr_ref)));
  return {schema_version: PR_WAIT_OBSERVATION_RESULT, targets: due.slice(0, MAX_POLL_TARGETS),
    waiting_targets: waiting, unresolved, due_count: due.length,
    observation_classification: PR_WAIT_OBSERVATION_CLASSIFICATION,
    poll_interval_seconds: PR_WAIT_POLL_INTERVAL_SECONDS, max_poll_targets: MAX_POLL_TARGETS};
}

/** Production transport reads the same complete retained source as resume
 * readback; display tails and Python payload limits never choose poll targets.
 */
export async function planPrWaitObservationsFromSource(value: unknown): Promise<JsonObject> {
  const request = requireJsonObject(value, "PR wait observation request");
  let resolvedRequest = request;
  if (request.items === undefined && request.todo_source !== undefined) {
    if (request.schema_version !== PR_WAIT_OBSERVATION_REQUEST || !Array.isArray(request.rollout_events)) {
      throw new EffectRuntimeRequestError("invalid PR wait observation request");
    }
    requireNonEmptyString(request.agent_id, "agent_id");
    if (clock(request.generated_at) === null) {
      throw new EffectRuntimeRequestError("PR observation requires a timezone-aware clock");
    }
    const todoSource = requireJsonObject(request.todo_source, "PR wait Todo source");
    const canonical = await collectCanonicalTodoSource({
      runtime_root: todoSource.runtime_root,
      goal_id: todoSource.goal_id,
    });
    if (canonical.status !== "loaded") {
      return {
        schema_version: PR_WAIT_OBSERVATION_RESULT,
        todo_source_unavailable: true,
        targets: [],
        waiting_targets: [],
        unresolved: [],
        due_count: 0,
        observation_classification: PR_WAIT_OBSERVATION_CLASSIFICATION,
        poll_interval_seconds: PR_WAIT_POLL_INTERVAL_SECONDS,
        max_poll_targets: MAX_POLL_TARGETS,
      };
    }
    const canonicalRows = canonicalTodoReadItems(canonical.todos as JsonObject[]);
    const agentItems = canonicalRows
      .filter(row => row.role === "agent" && (row.archive_state == null || row.archive_state === "active"))
      .map(row => structureCanonicalTodo(row, row.role, row.source_section, null, false));
    resolvedRequest = {...request, items: agentItems};
  }
  const plan = planPrWaitObservations(resolvedRequest); // Validate before reading local state.
  if (resolvedRequest.rollout_event_source === undefined || !(plan.waiting_targets as unknown[]).length) return plan;
  return planPrWaitObservations({...resolvedRequest, rollout_events: [...await readTodoResumeRolloutEvents(resolvedRequest)]});
}
