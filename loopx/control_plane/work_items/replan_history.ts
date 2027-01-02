/** Deterministic history-to-replan policy. No IO, writes, or model authority. */
import type { JsonObject } from "../effect_program.ts";
import { BARE_SHA256_PATTERN } from "../content_digest.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  jsonObject, requireJsonObject, requireBoolean, requireNonEmptyString,
  requireStringArray, requireStringLiteral, optionalNonEmptyString,
} from "../runtime_decode.ts";
import { blockedSuccessorDeadlines, projectTodoResumePlanning } from "../todos/resume_planning.ts";
import { blockedFrontierIdentity } from "../quota/monitor_poll_codec.ts";
import { parseTodoTimestampMicros } from "../runtime_timestamp.ts";
import { isCanonicalTodoId } from "../todos/identity.ts";
import { monitorIsActive } from "../todos/summary_lanes.ts";
import { authorityUnicodeCompare } from "../coordination/authority_store_codec.ts";
import { qualifySettlementHistory } from "../quota/settlement_phase.ts";
import { MONITOR_TARGET_SCHEMA } from "../scheduler/monitor_successor.ts";

export const PROGRESS_RESULT_CLASSES = [
  "advanced", "unchanged", "blocked", "exploration_exhausted", "no_followup",
] as const;

interface Progress {
  fingerprint: string;
  result: typeof PROGRESS_RESULT_CLASSES[number];
  payload: JsonObject;
}
interface Monitor {
  target: string | null;
  targetSchema: string | null;
  mode: string | null;
  material: boolean | null;
  frontier: string | null;
  todo: string | null;
  key: string | null;
}
const EMPTY_MONITOR: Monitor = Object.freeze({
  target: null,
  targetSchema: null,
  mode: null,
  material: null,
  frontier: null,
  todo: null,
  key: null,
});
interface Run {
  executionDelta: JsonObject | null;
  retryFacts: JsonObject;
  recordedTodo: string | null;
  agent: string | null;
  publicAgent: string | null;
  monitorAgent: string | null;
  classification: string;
  generatedAt: string;
  observedAt: number | null;
  turn: string | null;
  ack: boolean;
  progress: Progress | null;
  monitor: Monitor;
}
interface MonitorTodo {
  id: string | null;
  claim: string | null;
  publicClaim: string | null;
  target: string;
  targetKey: string | null | undefined;
  watchOnly: boolean;
  count: number;
  lastCheckedAt: string | null;
  due: number | null;
  expiry: number | null;
}
interface Todos {
  monitors: readonly MonitorTodo[];
  advancements: readonly { status: string; taskClass: string; claim: string | null }[];
  resume: JsonObject | null;
}
interface Request {
  retryObservedAt: string | null;
  operation: "all" | "progress" | "periodic" | "monitor_streak" | "frontier_monitor_streak";
  observedAt: number | null;
  agent: string | null;
  monitorAgent: string | null;
  runs: readonly Run[];
  neutral: ReadonlySet<string>;
  stall: number;
  periodic: number;
  monitor: number;
  streak: number;
  monitorSchema: string;
  todos: Todos;
}

type Trigger = { run_count: number; threshold: number; agent_id: string | null } & (
  | { kind: "typed_progress_repeat"; schema_version: "typed_progress_observation_v0";
      stall_observation?: JsonObject;
      progress_baseline: JsonObject; progress_fingerprint: string;
      latest_generated_at: string; oldest_counted_generated_at: string }
  | { kind: "periodic_review_due"; section: "run_history"; text: string; single_todo_id?: string;
      single_todo_consecutive_turns?: number; single_todo_review_windows?: number;
      latest_generated_at: string; oldest_counted_generated_at: string }
  | { kind: "blocked_successor_no_progress_repeat"; section: "run_history";
      frontier_identity: string; monitor_target_id: string; latest_generated_at: string }
  | { kind: "dead_monitor_repeat"; schema_version: string; section: "run_history";
      monitor_target_id: string; latest_generated_at: string }
  | { kind: "monitor_no_change_streak"; schema_version: string; section: "agent_todos";
      monitor_target_id: string; text: string }
  | { kind: "monitor_no_change_streak"; section: "agent_todo_summary.monitor_open_items";
      todo_id: string | null; monitor_target_id: string; text: string; latest_generated_at?: string }
);

function text(value: unknown, label: string): string {
  if (typeof value !== "string") throw new EffectRuntimeRequestError(`${label} must be a string`);
  return value;
}
function integer(value: unknown, label: string, minimum: number): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < minimum) {
    throw new EffectRuntimeRequestError(`${label} must be a safe integer >= ${minimum}`);
  }
  return value;
}
function time(value: unknown, label: string): number | null {
  if (value === null) return null;
  if (typeof value !== "number" || !Number.isFinite(value)) {
    throw new EffectRuntimeRequestError(`${label} must be a finite timestamp or null`);
  }
  return value;
}
function rows<T>(value: unknown, label: string, decode: (row: JsonObject) => T): T[] {
  if (!Array.isArray(value)) throw new EffectRuntimeRequestError(`${label} must be an array`);
  return value.map(row => decode(requireJsonObject(row, label)));
}
function decodeProgress(value: unknown): Progress | null {
  if (value === null) return null;
  const payload = requireJsonObject(value, "progress");
  requireStringLiteral(payload.schema_version, ["typed_progress_observation_v0"], "progress schema");
  return {
    payload, fingerprint: requireNonEmptyString(payload.fingerprint, "fingerprint"),
    result: requireStringLiteral(payload.result_class,
      PROGRESS_RESULT_CLASSES, "result_class"),
  };
}
function decode(value: unknown): Request {
  const raw = requireJsonObject(value, "replan history");
  requireStringLiteral(raw.schema_version, ["replan_history_request_v0"], "replan history schema");
  const todo = requireJsonObject(raw.todos, "todos");
  const operation = requireStringLiteral(raw.operation,
    ["all", "progress", "periodic", "monitor_streak", "frontier_monitor_streak"], "operation");
  // Historical requests have no current observation. Keep their replay
  // behavior; the live frontier projection requires its runtime clock.
  const observedAt = raw.observed_at === undefined ? null : time(raw.observed_at, "observed_at");
  if (operation === "frontier_monitor_streak" && observedAt === null) {
    throw new EffectRuntimeRequestError("frontier monitor streak requires observed_at");
  }
  return {
    operation, observedAt,
    retryObservedAt: optionalNonEmptyString(raw.retry_observed_at, "retry_observed_at"),
    agent: optionalNonEmptyString(raw.agent_id, "agent_id"),
    monitorAgent: optionalNonEmptyString(raw.monitor_agent_id, "monitor_agent_id"),
    // Older callers may omit canonical no-change/administrative writebacks. They
    // are neutral for lane selection, work counting and feedback selection alike.
    neutral: new Set([...requireStringArray(raw.neutral_classifications, "neutral_classifications"),
      "replan_noop", "repair_noop", "side_effect_free_turn_archived"]),
    stall: integer(raw.stall_threshold, "stall_threshold", 2),
    periodic: integer(raw.periodic_threshold, "periodic_threshold", 1),
    monitor: integer(raw.monitor_threshold, "monitor_threshold", 1),
    streak: integer(raw.streak_threshold, "streak_threshold", 1),
    monitorSchema: requireNonEmptyString(raw.monitor_schema, "monitor_schema"),
    runs: rows(raw.runs, "runs", row => {
      const rawMonitor = row.monitor;
      const monitorObj = rawMonitor === null || rawMonitor === undefined
        ? null : requireJsonObject(rawMonitor, "monitor");
      const id = jsonObject(row.settlement_identity);
      return {
        executionDelta: jsonObject(row.execution_delta),
        recordedTodo: row.turn_id && id && id.turn_instance_id === row.turn_id && id.agent_id === row.agent_id
          && id.todo_id === row.todo_id && typeof id.todo_id === "string" ? id.todo_id : null,
        retryFacts: {todo_id: row.todo_id, blocked_retry: row.blocked_retry,
          delivery_outcome: row.delivery_outcome, progress_observation: row.progress,
          turn_instance_id: row.turn_id},
        agent: optionalNonEmptyString(row.agent_id, "run.agent_id"),
        publicAgent: optionalNonEmptyString(row.public_agent_id, "public_agent_id"),
        monitorAgent: optionalNonEmptyString(row.monitor_agent_id, "run.monitor_agent_id"),
        classification: text(row.classification, "classification"),
        generatedAt: text(row.generated_at, "generated_at"), observedAt: time(row.observed_at, "observed_at"),
        turn: optionalNonEmptyString(row.turn_id, "turn_id"), ack: requireBoolean(row.accepted_ack, "accepted_ack"),
        progress: decodeProgress(row.progress),
        monitor: monitorObj === null ? EMPTY_MONITOR : {
          target: optionalNonEmptyString(monitorObj.target_id, "target_id"),
          targetSchema: optionalNonEmptyString(monitorObj.target_schema, "target_schema"),
          mode: optionalNonEmptyString(monitorObj.mode, "mode"),
          material: monitorObj.material_change == null
            ? null : requireBoolean(monitorObj.material_change, "material_change"),
          frontier: optionalNonEmptyString(monitorObj.frontier, "frontier"),
          todo: optionalNonEmptyString(monitorObj.todo_id, "todo_id"),
          key: optionalNonEmptyString(monitorObj.target_key, "target_key"),
        },
      };
    }),
    todos: {
      resume: todo.resume === null ? null : requireJsonObject(todo.resume, "resume"),
      monitors: rows(todo.monitors, "monitors", row => ({
        id: optionalNonEmptyString(row.id, "monitor.id"), claim: optionalNonEmptyString(row.claim, "claim"),
        publicClaim: optionalNonEmptyString(row.public_claim, "public_claim"),
        target: text(row.target, "monitor.target"),
        targetKey: row.target_key === undefined ? undefined : optionalNonEmptyString(row.target_key, "monitor.target_key"),
        watchOnly: row.watch_only === undefined ? false : requireBoolean(row.watch_only, "watch_only"),
        count: integer(row.no_change_count, "no_change_count", Number.MIN_SAFE_INTEGER),
        lastCheckedAt: optionalNonEmptyString(row.last_checked_at, "monitor.last_checked_at"),
        due: time(row.due_at, "due_at"), expiry: time(row.expires_at, "expires_at"),
      })),
      advancements: rows(todo.advancements, "advancements", row => ({
        status: text(row.status, "status"), taskClass: text(row.task_class, "task_class"),
        claim: optionalNonEmptyString(row.claim, "claim"),
      })),
    },
  };
}

/** Scope before ACK: a peer's acknowledgement cannot discharge this lane. */
function historyLane(request: Request): string | null {
  return request.agent ?? (request.operation === "all"
    ? request.runs.find(run => !request.neutral.has(run.classification) && run.agent)?.agent ?? null : null);
}
function historyWindow(request: Request): Run[] {
  const agent = historyLane(request);
  const result: Run[] = [];
  for (const run of request.runs) {
    if (agent && run.agent && run.agent !== agent) continue;
    if (run.ack) break;
    if (request.neutral.has(run.classification)) continue;
    result.push(run);
  }
  return result;
}

/** De-duplicate accepted evidence, not arbitrary records sharing its turn.
 * A leading untyped row cannot erase an older typed observation from that turn.
 * Null legacy identities remain independent; neutral rows were already removed.
 */
function* distinctTurns(runs: readonly Run[], counts: (run: Run) => boolean = () => true): Generator<Run, void, unknown> {
  const seen = new Set<string>();
  // Historical goal-level rows can omit attribution. Within a single scoped
  // lane, keep the original turn identity across an attributed/unattributed retry.
  const lane = sole(runs.map(run => run.agent));
  for (const run of runs) {
    const key = run.turn ? JSON.stringify([run.agent ?? lane, run.turn]) : null;
    if (key && seen.has(key)) continue;
    if (key && counts(run)) seen.add(key);
    yield run;
  }
}
function sole(values: readonly (string | null)[]): string | null {
  const unique = new Set(values.filter((value): value is string => value !== null));
  return unique.size === 1 ? [...unique][0]! : null;
}
// Observe an existing repeat only. Never select a trigger, change cadence or request a gate.
function observeRepeat(rows: readonly Run[]): JsonObject | null {
  const latest = rows[0]!;
  const todo = latest.recordedTodo;
  const newest = latest.executionDelta;
  if (!todo || !latest.agent || !newest || typeof newest.todo_revision !== "string" ||
      !newest.todo_revision || rows.length < 2) return null;
  let artifact = false, validation = false, unblocked = false;
  const turns: string[] = [];
  for (const row of rows) {
    const delta = row.executionDelta;
    if (!row.turn || row.agent !== latest.agent || row.recordedTodo !== todo ||
        row.progress?.payload.work_item_id !== todo || row.monitor.target ||
        !["bounded_delivery", "validated_progress"].includes(row.classification) ||
        delta?.activity !== "execution" || delta.todo_revision !== newest.todo_revision ||
        typeof delta.unblocked_count !== "number" || !Number.isSafeInteger(delta.unblocked_count) ||
        delta.unblocked_count < 0) return null;
    const {artifact_before: a, artifact_after: b, validation_before: c, validation_after: d} = delta;
    if (![a, b, c, d].every(v => typeof v === "string" && BARE_SHA256_PATTERN.test(v))) return null;
    // A change between two executions also invalidates the zero-delta hypothesis.
    artifact ||= a !== b || b !== newest.artifact_after;
    validation ||= c !== d || d !== newest.validation_after;
    unblocked ||= delta.unblocked_count > 0;
    turns.push(row.turn);
  }
  const wouldPause = !artifact && !validation && !unblocked;
  return {
    mode: "observe_only", turn_ids: turns.reverse(), would_pause: wouldPause,
    artifact_changed: artifact, validation_changed: validation, dependencies_unblocked: unblocked,
    decision: wouldPause ? {
      todo_id: todo, todo_revision: newest.todo_revision, agent_id: latest.agent,
      artifact_digest: newest.artifact_after, validation_digest: newest.validation_after,
      recommendation: "review_next_attempt", options: ["continue", "replan", "pause"],
    } : null,
  };
}

function progressTrigger(runs: readonly Run[], request: Request): Trigger | null {
  const observed: (Run & { progress: Progress })[] = [];
  for (const run of distinctTurns(runs, row => row.progress !== null)) {
    if (run.progress === null) {
      if (observed.length) break;
      continue;
    }
    observed.push({ ...run, progress: run.progress });
    if (observed.length >= request.stall) break;
  }
  if (observed.length < request.stall) return null;
  const first = observed[0]!;
  if (!sole(observed.map(row => row.progress.fingerprint)) ||
      !["unchanged", "blocked"].includes(first.progress.result)) return null;
  const observation = runs[0]?.progress === first.progress ? observeRepeat(observed) : null;
  return {
    kind: "typed_progress_repeat", schema_version: "typed_progress_observation_v0",
    ...(observation ? {stall_observation: observation} : {}),
    agent_id: request.agent, run_count: request.stall, threshold: request.stall,
    progress_fingerprint: first.progress.fingerprint, progress_baseline: first.progress.payload,
    latest_generated_at: first.generatedAt, oldest_counted_generated_at: observed.at(-1)!.generatedAt,
  };
}
function isCountablePeriodicWork(
  row: Run, request: Request, qualified?: ReadonlyMap<string, string | null>,
): boolean {
  return !request.neutral.has(row.classification) && Boolean(row.classification) &&
    (row.classification !== "quota_monitor_poll" || row.monitor.material === true) &&
    (!qualified || (row.agent !== null && row.turn !== null && qualified.has(JSON.stringify([row.agent, row.turn]))));
}

function laneAckTurns(runs: readonly Run[], lane: string): ReadonlySet<string> {
  const ackTurns = new Set<string>();
  for (const run of runs) {
    if (run.agent === lane && run.ack && run.turn) {
      ackTurns.add(JSON.stringify([run.agent, run.turn]));
    }
  }
  return ackTurns;
}

/** Count an unbroken single-Todo work streak across prior ACK boundaries in this lane.
 * Fails closed on the first settled work Turn bound to another Todo or missing a verified binding.
 * Lane-attributed todo-less autonomous replan ACKs mark a review window boundary without counting
 * as work or breaking the streak. Peer runs, neutral accounting rows, and non-material monitor
 * polls never extend or break the streak.
 */
function singleTodoStreak(
  request: Request,
  lane: string,
  todo: string,
  qualified?: ReadonlyMap<string, string | null>,
): { consecutiveTurns: number; reviewWindows: number } | null {
  const boundTodo = (row: Run) => qualified
    ? qualified.get(JSON.stringify([row.agent, row.turn])) : row.recordedTodo;
  const ackTurns = laneAckTurns(request.runs, lane);
  const seenTurns = new Set<string>();
  const seenAckBoundaries = new Set<string>();
  let consecutiveTurns = 0;
  let reviewWindows = 1;
  let pendingAckBoundary = false;
  let ackBoundaryKey: string | null = null;
  for (const run of request.runs) {
    if (run.agent && run.agent !== lane) continue;
    const key = run.turn ? JSON.stringify([run.agent ?? lane, run.turn]) : null;
    if (!isCountablePeriodicWork(run, request, qualified)) {
      // Only an explicit accepted ACK row marks a review window boundary.
      // Neutral accounting rows (e.g. quota_slot_spent) sharing an ACK turn_id
      // may carry a slightly later timestamp and must never create a duplicate
      // or out-of-order window boundary.
      if (run.ack && (key === null || !seenAckBoundaries.has(key))) {
        pendingAckBoundary = true;
        ackBoundaryKey = key;
        if (key !== null) seenAckBoundaries.add(key);
      }
      continue;
    }
    const isAck = run.ack || (run.agent === lane && key !== null && ackTurns.has(key));
    if (key && seenTurns.has(key)) continue;
    if (key) seenTurns.add(key);
    const runTodo = boundTodo(run);
    if (isAck && run.agent === lane && runTodo === null) {
      if (key === null || !seenAckBoundaries.has(key)) {
        pendingAckBoundary = true;
        ackBoundaryKey = key;
        if (key !== null) seenAckBoundaries.add(key);
      }
      continue;
    }
    if (run.agent !== lane || runTodo !== todo) break;
    const sameTurnAsAck = key !== null && ackBoundaryKey !== null && key === ackBoundaryKey;
    if (pendingAckBoundary && !sameTurnAsAck && consecutiveTurns > 0) {
      reviewWindows += 1;
      pendingAckBoundary = false;
      ackBoundaryKey = null;
    }
    consecutiveTurns += 1;
    if (isAck && (key === null || !seenAckBoundaries.has(key))) {
      pendingAckBoundary = true;
      ackBoundaryKey = key;
      if (key !== null) seenAckBoundaries.add(key);
    }
  }
  return reviewWindows >= 2 ? { consecutiveTurns, reviewWindows } : null;
}

function periodicTrigger(
  runs: readonly Run[], request: Request, qualified?: ReadonlyMap<string, string | null>,
): Trigger | null {
  const durable: Run[] = [];
  // Monitor liveness and unsuccessful replan records are durable observations,
  // not work for another periodic review. Counting a no-op would let a review
  // rotate its own obligation merely by writing another record. Filter before
  // Turn de-duplication so an actual work row from that Turn remains eligible;
  // monitor-specific triggers still inspect the unfiltered history window.
  for (const run of distinctTurns(runs.filter(row => (!qualified ||
      (row.agent && row.turn && qualified.has(JSON.stringify([row.agent, row.turn])))) && row.classification &&
      (row.classification !== "quota_monitor_poll" || row.monitor.material === true)))) {
    durable.push(run);
    if (durable.length >= request.periodic) break;
  }
  if (durable.length < request.periodic) return null;
  // A periodic counter supplies no new evidence about the latest accepted
  // blocked work. Respect that lane's original bounded retry until it expires;
  // do not ACK/reset the counter. Fresh work, typed stalls and external feedback
  // retain their own triggers, and independent Todos remain selectable.
  const latestWork = runs.find(run => run.classification &&
    (run.classification !== "quota_monitor_poll" || run.monitor.material === true));
  const lane = request.agent ?? sole(runs.map(run => run.agent));
  if (lane && latestWork?.agent === lane && qualifySettlementHistory(
    [latestWork.retryFacts], request.retryObservedAt,
  ).active_retry_indexes.length) return null;
  // Only original settlement bindings can establish concentration. A repeated
  // selection in a preview, a peer's work or a legacy run label cannot.
  const boundTodo = (row: Run) => qualified
    ? qualified.get(JSON.stringify([row.agent, row.turn])) : row.recordedTodo;
  const todo = boundTodo(durable[0]);
  const concentrated = durable.length > 1 && lane && todo && isCanonicalTodoId(todo)
    && durable.every(row => row.agent === lane && boundTodo(row) === todo);
  const streak = concentrated && lane && todo
    ? singleTodoStreak(request, lane, todo, qualified) : null;
  const multiWindow = streak !== null && streak.consecutiveTurns > durable.length;
  const review = concentrated
    ? multiWindow
      ? `. All on ${todo} (${streak.consecutiveTurns} consecutive ${qualified ? "settled " : ""}Turns across ${streak.reviewWindows} review windows). Compare its remaining gap, closeout, or bounded split with due work. Continue with evidence or close the met Todo.`
      : `. All on ${todo}. Compare its remaining gap with due work. Continue with evidence or close the met Todo.`
    : "";
  return {
    kind: "periodic_review_due", section: "run_history",
    text: `latest ${durable.length} ${qualified ? "settled work Turns" : "durable public run records"} since last autonomous replan reached periodic review threshold ${request.periodic}${review}`,
    ...(concentrated ? {single_todo_id: todo} : {}),
    ...(multiWindow ? {
      single_todo_consecutive_turns: streak.consecutiveTurns,
      single_todo_review_windows: streak.reviewWindows,
    } : {}),
    run_count: durable.length, threshold: request.periodic,
    latest_generated_at: durable[0]!.generatedAt, oldest_counted_generated_at: durable.at(-1)!.generatedAt,
    agent_id: sole(durable.map(run => run.publicAgent)),
  };
}
function futureBlockingMonitor(request: Request, signals: readonly Run[]): boolean {
  const observedAt = signals[0]!.observedAt;
  const agent = sole(signals.map(run => run.monitorAgent)) ?? request.monitorAgent;
  if (observedAt === null || !agent || !request.todos.resume) return false;
  const monitors = new Map(request.todos.monitors.filter(row => row.id && (!row.claim || row.claim === agent))
    .map(row => [row.id!, row]));
  if (!monitors.size) return false;
  // Compose the established planner here: no nested process/bridge call and no
  // second Python copy of Todo resume or ownership rules.
  const plan = projectTodoResumePlanning(request.todos.resume);
  const items = [...plan.monitor_blocked_items as JsonObject[], ...plan.deferred_items as JsonObject[]];
  for (const row of items) {
    if (row.claimed_by && row.claimed_by !== agent) continue;
    const condition = jsonObject(row.resume_condition);
    const ids = [row.blocking_monitor_todo_id ?? condition?.target_todo_id ?? condition?.target,
      ...(Array.isArray(row.successor_todo_ids) ? row.successor_todo_ids : [])];
    for (const id of ids) {
      const monitor = typeof id === "string" ? monitors.get(id) : undefined;
      if (monitor?.due !== null && monitor?.due !== undefined && monitor.due > observedAt &&
          (monitor.expiry === null || (monitor.expiry > observedAt && monitor.expiry > monitor.due))) return true;
    }
  }
  return false;
}
function pollsPredateBlockedSuccessorDeadline(request: Request, signals: readonly Run[], frontier: string): boolean {
  const agent = signals[0]!.monitorAgent;
  if (!agent || !request.todos.resume || signals.some(run => run.monitorAgent !== agent ||
      run.monitor.targetSchema !== MONITOR_TARGET_SCHEMA)) return false;
  const observations = signals.map(run => parseTodoTimestampMicros(run.generatedAt));
  return blockedSuccessorDeadlines(request.todos.resume, agent).some(({todoId, resumeWhen, deadline}) =>
    observations.every(at => at !== null && at < deadline) &&
    blockedFrontierIdentity(agent, todoId, resumeWhen) === frontier);
}

function monitorTrigger(runs: readonly Run[], request: Request): Trigger | null {
  const signals: Run[] = [];
  for (const run of distinctTurns(runs)) {
    if (run.classification !== "quota_monitor_poll" || !run.monitor.target || !run.monitor.mode) break;
    signals.push(run);
    if (signals.length >= Math.max(request.stall, request.monitor)) break;
  }
  if (signals.length < request.stall) return null;
  const blocked = signals.slice(0, request.stall);
  if (blocked.every(run => run.monitor.mode === "blocked_successor_wait_without_material_transition")) {
    if (futureBlockingMonitor(request, blocked)) return null;
    const target = sole(blocked.map(run => run.monitor.target));
    const frontier = sole(blocked.map(run => run.monitor.frontier));
    if (!target || !frontier || pollsPredateBlockedSuccessorDeadline(request, blocked, frontier)) return null;
    return {
      kind: "blocked_successor_no_progress_repeat", section: "run_history",
      run_count: blocked.length, threshold: request.stall, monitor_target_id: target,
      frontier_identity: frontier, latest_generated_at: blocked[0]!.generatedAt,
      agent_id: sole(blocked.map(run => run.agent)),
    };
  }
  const repeated = signals.filter(run => (run.monitor.todo || run.monitor.key) &&
    !isIntentionalWatch(run, request, signals[0]!.observedAt) &&
    ["due_monitor_observed_without_material_transition", "external_monitor_observed_without_material_transition"]
      .includes(run.monitor.mode!)).slice(0, request.monitor);
  const target = sole(repeated.map(run => run.monitor.target));
  if (repeated.length < request.monitor || !target) return null;
  return {
    kind: "dead_monitor_repeat", schema_version: request.monitorSchema, section: "run_history",
    run_count: repeated.length, threshold: request.monitor, monitor_target_id: target,
    latest_generated_at: repeated[0]!.generatedAt, agent_id: sole(repeated.map(run => run.agent)),
  };
}
function isIntentionalWatch(run: Run, request: Request, observedAt: number | null): boolean {
  const digest = run.monitor.targetSchema === MONITOR_TARGET_SCHEMA;
  const agent = run.monitorAgent ?? (digest ? null : request.monitorAgent);
  if (!agent) return false;
  const target = run.monitor.key ?? (digest ? null : run.monitor.target);
  return request.todos.monitors.some(row => {
    if (!row.watchOnly || (row.claim && row.claim !== agent) ||
        (run.monitor.todo ? row.id !== run.monitor.todo : !run.monitor.key) ||
        (row.expiry !== null && (observedAt === null || !monitorIsActive({expiresAt: row.expiry}, observedAt)))) return false;
    const legacyLabel = row.targetKey === undefined || (!digest && !run.monitor.key && row.targetKey === null);
    return (legacyLabel ? row.target : row.targetKey) === target;
  });
}
function monitorStreak(request: Request): Trigger | null {
  const frontier = request.operation === "frontier_monitor_streak";
  const stalled = request.todos.monitors.filter(row => !row.watchOnly && row.count >= request.streak &&
    (request.observedAt === null || monitorIsActive({expiresAt: row.expiry}, request.observedAt)))
    .sort((a, b) => b.count - a.count || (frontier ? authorityUnicodeCompare(a.target, b.target) : 0))[0];
  if (!stalled || !frontier && request.todos.advancements.some(row => row.status === "open" &&
      row.taskClass === "advancement_task" && (!row.claim || row.claim === stalled.publicClaim))) return null;
  if (frontier) return {
    kind: "monitor_no_change_streak", section: "agent_todo_summary.monitor_open_items",
    text: `monitor ${stalled.target} recorded ${stalled.count} consecutive unchanged polls without selectable advancement`,
    todo_id: stalled.id, monitor_target_id: stalled.target, run_count: stalled.count,
    threshold: request.streak, agent_id: request.agent,
    ...(stalled.lastCheckedAt ? { latest_generated_at: stalled.lastCheckedAt } : {}),
  };
  return {
    kind: "monitor_no_change_streak", schema_version: request.monitorSchema, section: "agent_todos",
    text: `monitor ${stalled.target} recorded ${stalled.count} consecutive unchanged polls without runnable advancement`,
    run_count: stalled.count, threshold: request.streak,
    monitor_target_id: stalled.target, agent_id: stalled.publicClaim,
  };
}

export interface PreparedReplanHistory {
  readonly request: Request;
  readonly windowRuns: readonly Run[];
  readonly prePeriodicDone: boolean;
  readonly prePeriodicTrigger: Trigger | null;
}

export function prepareReplanHistory(value: unknown): PreparedReplanHistory {
  const request = decode(value);
  const windowRuns = historyWindow(request);
  switch (request.operation) {
    case "progress":
      return { request, windowRuns, prePeriodicDone: true, prePeriodicTrigger: progressTrigger(windowRuns, request) };
    case "monitor_streak":
    case "frontier_monitor_streak":
      return { request, windowRuns, prePeriodicDone: true, prePeriodicTrigger: monitorStreak(request) };
    case "all": {
      const early = progressTrigger(windowRuns, request) ?? monitorTrigger(windowRuns, request);
      return { request, windowRuns, prePeriodicDone: early !== null, prePeriodicTrigger: early };
    }
    case "periodic":
      return { request, windowRuns, prePeriodicDone: false, prePeriodicTrigger: null };
  }
}

export function periodicCandidateTurns(
  prepared: PreparedReplanHistory,
): readonly Readonly<{ agent: string; turn: string; key: string }>[] {
  const seen = new Set<string>();
  const candidates: { agent: string; turn: string; key: string }[] = [];
  for (const row of prepared.windowRuns) {
    if (!row.agent || !row.turn || !row.classification) continue;
    if (row.classification === "quota_monitor_poll" && row.monitor.material !== true) continue;
    const key = JSON.stringify([row.agent, row.turn]);
    if (seen.has(key)) continue;
    seen.add(key);
    candidates.push({ agent: row.agent, turn: row.turn, key });
  }
  return candidates;
}

export function periodicStreakLane(
  prepared: PreparedReplanHistory,
  qualified?: ReadonlyMap<string, string | null>,
): string | null {
  if (prepared.request.agent !== null) return prepared.request.agent;
  const windowLane = sole(prepared.windowRuns.map(run => run.agent));
  if (windowLane === null) return null;
  if (!qualified) return windowLane;
  const verifiedAgents = new Set<string>();
  for (const row of prepared.windowRuns) {
    if (!isCountablePeriodicWork(row, prepared.request, qualified)) continue;
    if (row.agent === null) return null;
    verifiedAgents.add(row.agent);
  }
  return verifiedAgents.size === 1 && verifiedAgents.has(windowLane)
    ? windowLane
    : null;
}

export function periodicStreakCandidateTurns(
  prepared: PreparedReplanHistory,
  lane: string,
  alreadyChecked: ReadonlySet<string>,
): readonly Readonly<{ agent: string; turn: string; key: string; ack: boolean }>[] {
  const ackTurns = laneAckTurns(prepared.request.runs, lane);
  const seen = new Set<string>(alreadyChecked);
  const candidates: { agent: string; turn: string; key: string; ack: boolean }[] = [];
  for (const row of prepared.request.runs) {
    if (row.agent !== lane || !row.turn || !row.classification) continue;
    if (prepared.request.neutral.has(row.classification)) continue;
    if (row.classification === "quota_monitor_poll" && row.monitor.material !== true) continue;
    const key = JSON.stringify([row.agent, row.turn]);
    if (seen.has(key)) continue;
    seen.add(key);
    candidates.push({ agent: row.agent, turn: row.turn, key, ack: ackTurns.has(key) });
  }
  return candidates;
}

export function finishReplanHistory(
  prepared: PreparedReplanHistory,
  qualified?: ReadonlyMap<string, string | null>,
): JsonObject {
  const trigger = prepared.prePeriodicDone
    ? prepared.prePeriodicTrigger
    : periodicTrigger(prepared.windowRuns, prepared.request, qualified);
  return { schema_version: "replan_history_result_v0", trigger };
}

export function projectReplanHistory(value: unknown, qualified?: ReadonlyMap<string, string | null>): JsonObject {
  // Work-shape decisions do not silently reconfigure the review interval.
  return finishReplanHistory(prepareReplanHistory(value), qualified);
}
