import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {parseTodoTimestampMicros} from "../runtime_timestamp.ts";

type JsonObject = Record<string, unknown>;

export const STEWARD_PORTFOLIO_WATCH_PRESET_ID = "steward-portfolio-watch";
export const STEWARD_DELEGATION_FOLLOWTHROUGH_PRESET_ID = "steward-delegation-followthrough";
export const STEWARD_STALLED_PR_FOLLOWTHROUGH_PRESET_ID = "steward-stalled-pr-followthrough";
export const STEWARD_MONITOR_MIN_CADENCE_MINUTES = 30;
export const STEWARD_MONITOR_MAX_CADENCE_MINUTES = 10080;

const SIGNAL_SCOPE_SCHEMA = "steward_signal_monitor_scope_v0";
const REPO_SLUG_PATTERN = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const MICROS_PER_HOUR = 3_600_000_000n;

export const DEFAULT_DELEGATION_FILTER = {
  lookback_hours: 72,
  min_ack_stall_hours: 4,
  min_progress_stall_hours: 12,
  max_auto_nudges_per_phase: 1,
  skip_when_owner_user_gate_open: true,
};

export interface StewardMonitorPresetDefinition {
  preset_id: string;
  target_key: string;
  default_enabled: boolean;
  default_cadence_minutes: number;
  watch_only: boolean;
  action_kind: string;
  required_capabilities: string[];
  todo_text: string;
  requires_github_repositories: boolean;
}

export const STEWARD_STANDARD_MONITOR_PRESETS: readonly StewardMonitorPresetDefinition[] = [
  {
    preset_id: STEWARD_PORTFOLIO_WATCH_PRESET_ID,
    target_key: STEWARD_PORTFOLIO_WATCH_PRESET_ID,
    default_enabled: true,
    default_cadence_minutes: 120,
    watch_only: true,
    action_kind: "local_runtime_observe",
    required_capabilities: ["filesystem"],
    todo_text: "Observe the original steward's authorized local Goal portfolio; retain coverage gaps and original requests.",
    requires_github_repositories: false,
  },
  {
    preset_id: STEWARD_DELEGATION_FOLLOWTHROUGH_PRESET_ID,
    target_key: STEWARD_DELEGATION_FOLLOWTHROUGH_PRESET_ID,
    default_enabled: false,
    default_cadence_minutes: 120,
    watch_only: true,
    action_kind: "triage",
    required_capabilities: ["filesystem"],
    todo_text:
      "Track outgoing delegations across authorized Goals (72h lookback): summarize newly concluded returns and interim remaining-work milestones, and follow up on delegations unacknowledged >=4h or in-flight >=12h without an open Owner user_gate (max 1 automatic nudge per stall phase).",
    requires_github_repositories: false,
  },
  {
    preset_id: STEWARD_STALLED_PR_FOLLOWTHROUGH_PRESET_ID,
    target_key: STEWARD_STALLED_PR_FOLLOWTHROUGH_PRESET_ID,
    default_enabled: true,
    default_cadence_minutes: 1440,
    watch_only: true,
    action_kind: "triage",
    required_capabilities: ["filesystem", "external_evidence_poll"],
    todo_text:
      "Observe open pull requests across GitHub repositories derived from authorized active Goals for stalled REQUEST_CHANGES (>=12h) and follow up with concise aggregated summaries.",
    requires_github_repositories: true,
  },
];

const STANDARD_PRESET_MAP = new Map<string, StewardMonitorPresetDefinition>(
  STEWARD_STANDARD_MONITOR_PRESETS.map((preset) => [preset.preset_id, preset]),
);

function jsonObject(value: unknown): JsonObject | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as JsonObject)
    : null;
}

function requireJsonObject(value: unknown, label: string): JsonObject {
  const object = jsonObject(value);
  if (!object) throw new EffectRuntimeRequestError(`missing or invalid ${label}`);
  return object;
}

function requirePositiveFiniteNumber(value: unknown, label: string, max?: number): number {
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) {
    throw new EffectRuntimeRequestError(`${label} must be a positive finite number`);
  }
  if (max !== undefined && value > max) {
    throw new EffectRuntimeRequestError(`${label} must be <= ${max}`);
  }
  return value;
}

function hoursToMicros(hours: number): bigint {
  const [mantissa, exponent = "0"] = hours.toString().split("e");
  const [whole, fraction = ""] = mantissa.split(".");
  const shift = Number(exponent) - fraction.length;
  const micros = BigInt(whole + fraction) * MICROS_PER_HOUR;
  if (shift >= 0) return micros * 10n ** BigInt(shift);
  const divisor = 10n ** BigInt(-shift);
  return (micros + divisor - 1n) / divisor;
}

function normalizeGithubSlug(value: unknown): string | null {
  if (typeof value !== "string") return null;
  let candidate = value.trim();
  if (!candidate) return null;
  if (candidate.startsWith("git:github.com/")) {
    candidate = candidate.slice("git:github.com/".length);
  } else {
    const httpsMatch = /^https?:\/\/github\.com\/([^/\s]+\/[^/\s]+?)(?:\.git)?\/?$/i.exec(candidate);
    const sshMatch = /^(?:ssh:\/\/)?git@github\.com[:/]([^/\s]+\/[^/\s]+?)(?:\.git)?\/?$/i.exec(candidate);
    if (httpsMatch) candidate = httpsMatch[1];
    else if (sshMatch) candidate = sshMatch[1];
  }
  if (candidate.endsWith(".git")) candidate = candidate.slice(0, -4);
  if (!REPO_SLUG_PATTERN.test(candidate)) return null;
  const [owner, repo] = candidate.split("/");
  if (owner === "." || owner === ".." || repo === "." || repo === "..") return null;
  return candidate;
}

function parseCadenceMinutes(raw: unknown): number | null {
  if (typeof raw === "number" && Number.isSafeInteger(raw) && raw > 0) return raw;
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim().toLowerCase();
  const minuteMatch = /^(\d+)m$/.exec(trimmed);
  if (minuteMatch) return Number(minuteMatch[1]);
  const hourMatch = /^(\d+)h$/.exec(trimmed);
  if (hourMatch) return Number(hourMatch[1]) * 60;
  return null;
}

export function normalizeDelegationFilter(value: unknown): JsonObject {
  const raw = requireJsonObject(value, "delegation_filter");
  const allowedKeys = new Set([
    "lookback_hours",
    "min_ack_stall_hours",
    "min_progress_stall_hours",
    "max_auto_nudges_per_phase",
    "skip_when_owner_user_gate_open",
  ]);
  for (const key of Object.keys(raw)) {
    if (!allowedKeys.has(key)) {
      throw new EffectRuntimeRequestError(`unsupported delegation_filter field: ${key}`);
    }
  }
  const lookbackHours = raw.lookback_hours === undefined
    ? DEFAULT_DELEGATION_FILTER.lookback_hours
    : requirePositiveFiniteNumber(raw.lookback_hours, "delegation_filter.lookback_hours", 720);
  const minAckStallHours = raw.min_ack_stall_hours === undefined
    ? DEFAULT_DELEGATION_FILTER.min_ack_stall_hours
    : requirePositiveFiniteNumber(raw.min_ack_stall_hours, "delegation_filter.min_ack_stall_hours", 720);
  const minProgressStallHours = raw.min_progress_stall_hours === undefined
    ? DEFAULT_DELEGATION_FILTER.min_progress_stall_hours
    : requirePositiveFiniteNumber(raw.min_progress_stall_hours, "delegation_filter.min_progress_stall_hours", 720);
  let maxAutoNudges = DEFAULT_DELEGATION_FILTER.max_auto_nudges_per_phase;
  if (raw.max_auto_nudges_per_phase !== undefined) {
    if (
      typeof raw.max_auto_nudges_per_phase !== "number"
      || !Number.isSafeInteger(raw.max_auto_nudges_per_phase)
      || raw.max_auto_nudges_per_phase < 1
      || raw.max_auto_nudges_per_phase > 5
    ) {
      throw new EffectRuntimeRequestError(
        "delegation_filter.max_auto_nudges_per_phase must be an integer between 1 and 5",
      );
    }
    maxAutoNudges = raw.max_auto_nudges_per_phase;
  }
  let skipWhenOwnerUserGateOpen = DEFAULT_DELEGATION_FILTER.skip_when_owner_user_gate_open;
  if (raw.skip_when_owner_user_gate_open !== undefined) {
    if (typeof raw.skip_when_owner_user_gate_open !== "boolean") {
      throw new EffectRuntimeRequestError("delegation_filter.skip_when_owner_user_gate_open must be a boolean");
    }
    skipWhenOwnerUserGateOpen = raw.skip_when_owner_user_gate_open;
  }
  return {
    lookback_hours: lookbackHours,
    min_ack_stall_hours: minAckStallHours,
    min_progress_stall_hours: minProgressStallHours,
    max_auto_nudges_per_phase: maxAutoNudges,
    skip_when_owner_user_gate_open: skipWhenOwnerUserGateOpen,
  };
}

function parseTimestampMicros(value: unknown): bigint | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (!trimmed) return null;
  return parseTodoTimestampMicros(trimmed);
}

function latestTimestampMicros(values: readonly unknown[]): bigint | null {
  let latest: bigint | null = null;
  for (const value of values) {
    const parsed = parseTimestampMicros(value);
    if (parsed !== null && (latest === null || parsed > latest)) {
      latest = parsed;
    }
  }
  return latest;
}

function isClosedLinkedTodoStatus(status: string): boolean {
  return status === "done" || status === "completed" || status === "cancelled" || status === "superseded";
}

function hasOpenOwnerGate(rawLinkedTodos: unknown, agentId: string, linked = false): boolean {
  if (!Array.isArray(rawLinkedTodos)) return false;
  for (const entry of rawLinkedTodos) {
    const todo = jsonObject(entry);
    if (!todo) continue;
    const status = String(todo.status ?? "").trim().toLowerCase();
    if (isClosedLinkedTodoStatus(status)) {
      continue;
    }
    const taskClass = String(todo.task_class ?? "").trim().toLowerCase();
    const actionKind = String(todo.action_kind ?? "").trim().toLowerCase();
    const role = String(todo.role ?? "").trim().toLowerCase();
    if (todo.global_gate !== true && todo.blocks_agent && todo.blocks_agent !== agentId) continue;
    // A non-blocking item elsewhere in the portfolio cannot silence an unrelated request.
    if (
      ["user_gate", "approval_required", "owner_gate"].includes(String(todo.kind ?? ""))
      || taskClass === "user_gate" || actionKind === "user_gate" || todo.blocked_by_user_gate === true
      || (linked && (taskClass === "user_action" || role === "user" || todo.kind === "user_action"))
    ) {
      return true;
    }
  }
  return false;
}

function extractPriorNudgesForPhase(item: JsonObject, stallPhase: "unacknowledged" | "in_flight"): number {
  const counts = jsonObject(item.auto_nudge_counts);
  if (counts) {
    const byPhase = counts[stallPhase];
    if (typeof byPhase === "number" && Number.isSafeInteger(byPhase) && byPhase >= 0) {
      return byPhase;
    }
  }
  if (typeof item.prior_nudges_in_phase === "number" && Number.isSafeInteger(item.prior_nudges_in_phase) && item.prior_nudges_in_phase >= 0) {
    return item.prior_nudges_in_phase;
  }
  return 0;
}

export interface DelegationEvaluationResult {
  observationIncomplete: boolean;
  buckets: {
    newly_concluded: JsonObject[];
    active_healthy: JsonObject[];
    stalled_unacknowledged: JsonObject[];
    stalled_in_flight: JsonObject[];
  };
  hashedBuckets: JsonObject;
  summary: JsonObject;
}

export function evaluateDelegationObservation(
  delegationSnapshot: JsonObject | null,
  filter: JsonObject,
  observedAtValue: unknown,
): DelegationEvaluationResult {
  const emptyBuckets = {
    newly_concluded: [] as JsonObject[],
    active_healthy: [] as JsonObject[],
    stalled_unacknowledged: [] as JsonObject[],
    stalled_in_flight: [] as JsonObject[],
  };
  if (delegationSnapshot === null) {
    return {observationIncomplete: true, buckets: emptyBuckets, hashedBuckets: emptyBuckets, summary: {}};
  }
  const coverage = jsonObject(delegationSnapshot.coverage);
  if (
    delegationSnapshot.status === "unavailable"
    || delegationSnapshot.truncated === true
    || !Array.isArray(delegationSnapshot.items)
    || coverage?.scan_complete === false
    || (typeof coverage?.unreadable === "number" && coverage.unreadable > 0)
  ) {
    return {observationIncomplete: true, buckets: emptyBuckets, hashedBuckets: emptyBuckets, summary: {}};
  }
  const observedAtMicros = parseTimestampMicros(observedAtValue ?? delegationSnapshot.observed_at);
  if (observedAtMicros === null) {
    throw new EffectRuntimeRequestError("delegation_filter requires a valid observed_at timestamp");
  }
  const lookbackMicros = hoursToMicros(Number(filter.lookback_hours));
  const ackStallMicros = hoursToMicros(Number(filter.min_ack_stall_hours));
  const progressStallMicros = hoursToMicros(Number(filter.min_progress_stall_hours));
  const maxAutoNudges = Number(filter.max_auto_nudges_per_phase ?? 1);
  const skipWhenOwnerUserGateOpen = filter.skip_when_owner_user_gate_open !== false;

  const openUserGateGoalIds = new Set<string>(
    Array.isArray(delegationSnapshot.open_user_gate_goal_ids)
      ? delegationSnapshot.open_user_gate_goal_ids.filter((v): v is string => typeof v === "string" && v.trim() !== "")
      : [],
  );

  const attentionByGoal = new Map<string, unknown>();
  for (const entry of Array.isArray(delegationSnapshot.goals) ? delegationSnapshot.goals : []) {
    const goal = jsonObject(entry);
    if (typeof goal?.goal_id !== "string") continue;
    const attention = jsonObject(goal.attention)?.items ?? goal.attention;
    attentionByGoal.set(goal.goal_id, attention);
  }

  const buckets = emptyBuckets;

  let unknown = 0;
  for (const rawItem of delegationSnapshot.items) {
    const item = jsonObject(rawItem);
    if (!item) { unknown++; continue; }
    const requestId = typeof item.request_id === "string" ? item.request_id.trim() : "";
    const goalId = typeof item.goal_id === "string" ? item.goal_id.trim() : "";
    const agentId = typeof item.agent_id === "string" ? item.agent_id.trim() : "";
    if (!requestId || !goalId || !agentId) { unknown++; continue; }

    const delivery = jsonObject(item.delivery);
    const read = jsonObject(item.read);
    const decision = jsonObject(item.decision);
    const requestControl = jsonObject(item.request_control);
    const returnReplies = Array.isArray(item.return_replies)
      ? item.return_replies.map(jsonObject).filter((entry): entry is JsonObject => entry !== null)
      : [];

    const deliveredMicros = parseTimestampMicros(delivery?.at ?? item.delivered_at);
    const readStatus = String(read?.status ?? "not_recorded").trim().toLowerCase();
    const decisionStatus = String(decision?.status ?? "not_recorded").trim().toLowerCase();
    const decidedMicros = parseTimestampMicros(decision?.at ?? item.decided_at);
    const inboxState = String(item.inbox_state ?? "").trim().toLowerCase();
    const controlState = String(requestControl?.control_state ?? "").trim().toLowerCase();
    const requestRevision = typeof item.request_revision === "number" ? item.request_revision : null;

    const agenda = jsonObject(item.agenda);
    const agendaStep = String(agenda?.step ?? "").trim().toLowerCase();
    const hasRemainingWork =
      item.remaining_work != null
      && (
        typeof item.remaining_work !== "object"
        || Object.keys(item.remaining_work as Record<string, unknown>).length > 0
      );
    const currentReturnReplies = returnReplies.filter(
      (reply) =>
        requestRevision === null
        || reply.request_revision === requestRevision
        || (requestRevision === 1 && reply.request_revision == null),
    );
    const conclusionReplies = currentReturnReplies.filter(
      (reply) => String(reply.phase ?? "").trim().toLowerCase() === "conclusion",
    );
    const terminalConclusionReplies = conclusionReplies.filter(
      (reply) =>
        reply.remaining_work == null
        || (
          typeof reply.remaining_work === "object"
          && Object.keys(reply.remaining_work as Record<string, unknown>).length === 0
        ),
    );
    const inboxExplicitlyOpen =
      inboxState === "awaiting_conclusion"
      || inboxState === "pending"
      || inboxState === "receipt_unavailable"
      || hasRemainingWork
      || agendaStep === "await_peer_result";
    const inboxExplicitlySettled =
      inboxState === "settled"
      || inboxState === "concluded"
      || inboxState === "deferred"
      || inboxState === "rejected";

    const isConcluded =
      controlState === "cancelled"
      || controlState === "superseded"
      || decisionStatus === "defer"
      || decisionStatus === "deferred"
      || decisionStatus === "reject"
      || decisionStatus === "rejected"
      || (!hasRemainingWork && inboxExplicitlySettled)
      || (!inboxExplicitlyOpen && terminalConclusionReplies.length > 0);

    const ownerUserGateOpen = item.owner_user_gate_open === true || item.has_open_owner_user_gate === true
      || hasOpenOwnerGate(item.linked_todos, agentId, true) || hasOpenOwnerGate(attentionByGoal.get(goalId), agentId)
      || item.goal_has_open_user_gate === true || openUserGateGoalIds.has(goalId);

    const conclusionKeys = conclusionReplies
      .map((reply) => `${String(reply.phase ?? "")}:${String(reply.result_key ?? "")}:${String(reply.request_revision ?? "")}`)
      .sort();

    // Missing current receipts or inaccessible evidence cannot establish a stall.
    const linked = Array.isArray(item.linked_todos) ? item.linked_todos.map(jsonObject) : [];
    const queuedReturn = agendaStep === "await_return_delivery"
      && conclusionReplies.some(reply => reply.status === "queued" && !reply.error);
    if (controlState === "cancellation_pending" || (agendaStep === "await_return_delivery" && !queuedReturn)
        || agendaStep === "recover_evidence"
        || agendaStep === "reconcile_reservation" || agendaStep === "consume_peer_result"
        || inboxState === "receipt_unavailable" || readStatus === "unavailable" || decisionStatus === "unavailable"
        || item.evidence_unavailable === true || linked.some(todo => !todo?.status || todo.status === "unknown")
        || currentReturnReplies.some(reply => reply.error === "delivery_state_unreadable")
        || (Array.isArray(item.warnings) && item.warnings.length > 0)) {
      unknown++;
      continue;
    }
    const work = {
      has_remaining_work: hasRemainingWork,
      conclusion_keys: conclusionKeys,
      linked_todo_ids: linked.flatMap(todo => typeof todo?.todo_id === "string" ? [todo.todo_id] : []).slice(0, 12),
      open_linked_todo_ids: linked
        .flatMap(todo => {
          if (typeof todo?.todo_id !== "string") return [];
          const status = String(todo.status ?? "").trim().toLowerCase();
          return isClosedLinkedTodoStatus(status) ? [] : [todo.todo_id];
        })
        .slice(0, 12),
      evidence_refs: (Array.isArray(item.evidence_refs) ? item.evidence_refs : [])
        .filter((ref): ref is string => typeof ref === "string").slice(0, 12),
    };
    if (queuedReturn) {
      // The receiver already replied. Delivery is pending on the original
      // transport and cannot justify a new request, reminder or completion.
      buckets.active_healthy.push({
        ...work,
        request_id: requestId, goal_id: goalId, agent_id: agentId, request_revision: requestRevision,
        bucket: "active_healthy", read_status: readStatus, decision_status: decisionStatus,
        inbox_state: inboxState, waiting_on_owner_user_gate: ownerUserGateOpen, stall_phase: null,
        auto_nudge_eligible: false, skip_reason: agendaStep,
      });
      continue;
    }
    if (isConcluded) {
      const latestConclusionMicros = latestTimestampMicros([
        ...conclusionReplies.map((reply) => reply.recorded_at ?? reply.created_at ?? reply.at),
        decision?.at,
        item.decided_at,
        delivery?.at,
        item.delivered_at,
      ]);
      if (latestConclusionMicros !== null && observedAtMicros - latestConclusionMicros > lookbackMicros) {
        continue;
      }
      buckets.newly_concluded.push({
        ...work,
        request_id: requestId,
        goal_id: goalId,
        agent_id: agentId,
        bucket: "newly_concluded",
        decision_status: decisionStatus,
        inbox_state: inboxState || null,
        request_revision: requestRevision,
        waiting_on_owner_user_gate: false,
        stall_phase: null,
        auto_nudge_eligible: false,
        skip_reason: "already_concluded",
      });
      continue;
    }

    const isAdopted = decisionStatus === "adopt" || decisionStatus === "adopted" || inboxState === "adopted";
    if (!isAdopted) {
      // A correction reopens assessment. Time spent waiting on the previous
      // brief cannot establish a stall on the current revision.
      const revised = requestRevision !== null && requestRevision > 1;
      const ackStart = revised ? parseTimestampMicros(requestControl?.revision_created_at) : deliveredMicros;
      if (deliveredMicros === null || ackStart === null ||
          (revised && (ackStart < deliveredMicros || ackStart > observedAtMicros))) {
        unknown++;
        continue;
      }
      const ackAgeMicros = observedAtMicros - ackStart;
      const isAckStalled = ackAgeMicros >= ackStallMicros;
      if (isAckStalled) {
        const priorNudges = extractPriorNudgesForPhase(item, "unacknowledged");
        const skipReason = skipWhenOwnerUserGateOpen && ownerUserGateOpen
          ? "owner_user_gate_open"
          : item.followup_key != null || priorNudges >= maxAutoNudges
            ? "max_auto_nudges_reached"
            : null;
        buckets.stalled_unacknowledged.push({
          ...work,
          request_id: requestId,
          goal_id: goalId,
          agent_id: agentId,
          bucket: "stalled_unacknowledged",
          read_status: readStatus,
          decision_status: decisionStatus,
          inbox_state: inboxState || null,
          request_revision: requestRevision,
          waiting_on_owner_user_gate: ownerUserGateOpen,
          stall_phase: "unacknowledged",
          followup_key: [requestId, requestRevision ?? 1, "unacknowledged"].join("."),
          prior_nudges_in_phase: priorNudges,
          max_auto_nudges_per_phase: maxAutoNudges,
          auto_nudge_eligible: skipReason === null,
          skip_reason: skipReason,
        });
      } else {
        buckets.active_healthy.push({
          ...work,
          request_id: requestId,
          goal_id: goalId,
          agent_id: agentId,
          bucket: "active_healthy",
          read_status: readStatus,
          decision_status: decisionStatus,
          inbox_state: inboxState || null,
          request_revision: requestRevision,
          waiting_on_owner_user_gate: ownerUserGateOpen,
          stall_phase: null,
          auto_nudge_eligible: false,
          skip_reason: null,
        });
      }
      continue;
    }

    // Adopted & not concluded: measure progress stall against latest activity timestamp,
    // including interim conclusion receipts carrying remaining_work.
    const latestProgressMicros = latestTimestampMicros([
      ...currentReturnReplies.map((reply) => reply.recorded_at ?? reply.created_at ?? reply.at),
      // Link receipts predate revision control. Never borrow activity from an older request.
      ...(requestRevision === null || requestRevision === 1
        ? [...(Array.isArray(item.linked_activity) ? item.linked_activity : []), ...linked.map(todo => todo?.updated_at)]
        : []),
      decidedMicros !== null ? String(decision?.at ?? item.decided_at ?? "") : null,
      delivery?.at,
      item.delivered_at,
    ]);
    if (latestProgressMicros === null || decidedMicros === null) {
      unknown++;
      continue;
    }
    const progressThresholdMet = observedAtMicros - latestProgressMicros >= progressStallMicros;

    if (progressThresholdMet && !(skipWhenOwnerUserGateOpen && ownerUserGateOpen)) {
      const priorNudges = extractPriorNudgesForPhase(item, "in_flight");
      const skipReason = item.followup_key != null || priorNudges >= maxAutoNudges ? "max_auto_nudges_reached" : null;
      buckets.stalled_in_flight.push({
        ...work,
        request_id: requestId,
        goal_id: goalId,
        agent_id: agentId,
        bucket: "stalled_in_flight",
        read_status: readStatus,
        decision_status: decisionStatus,
        inbox_state: inboxState || null,
        request_revision: requestRevision,
        waiting_on_owner_user_gate: false,
        stall_phase: "in_flight",
        followup_key: [requestId, requestRevision ?? 1, "in_flight"].join("."),
        prior_nudges_in_phase: priorNudges,
        max_auto_nudges_per_phase: maxAutoNudges,
        auto_nudge_eligible: skipReason === null,
        skip_reason: skipReason,
      });
    } else {
      buckets.active_healthy.push({
        ...work,
        request_id: requestId,
        goal_id: goalId,
        agent_id: agentId,
        bucket: "active_healthy",
        read_status: readStatus,
        decision_status: decisionStatus,
        inbox_state: inboxState || null,
        request_revision: requestRevision,
        waiting_on_owner_user_gate: ownerUserGateOpen,
        stall_phase: null,
        auto_nudge_eligible: false,
        skip_reason: skipWhenOwnerUserGateOpen && ownerUserGateOpen ? "owner_user_gate_open" : null,
      });
    }
  }

  const compareBucketEntry = (a: JsonObject, b: JsonObject): number =>
    String(a.goal_id ?? "").localeCompare(String(b.goal_id ?? ""))
    || String(a.agent_id ?? "").localeCompare(String(b.agent_id ?? ""))
    || String(a.request_id ?? "").localeCompare(String(b.request_id ?? ""));

  buckets.newly_concluded.sort(compareBucketEntry);
  buckets.active_healthy.sort(compareBucketEntry);
  buckets.stalled_unacknowledged.sort(compareBucketEntry);
  buckets.stalled_in_flight.sort(compareBucketEntry);

  // Delivered interim conclusions carrying remaining_work stay in active_healthy
  // so progress-stall semantics are preserved, while still surfacing once to the
  // Steward via hashedBuckets without waiting for a 12h stall.
  const interimConclusions = buckets.active_healthy
    .filter(
      (row) =>
        row.has_remaining_work === true
        && row.skip_reason !== "await_return_delivery"
        && Array.isArray(row.conclusion_keys)
        && row.conclusion_keys.length > 0,
    )
    .map((row) => ({
      request_id: row.request_id,
      goal_id: row.goal_id,
      agent_id: row.agent_id,
      request_revision: row.request_revision,
      has_remaining_work: true,
      conclusion_keys: row.conclusion_keys,
      linked_todo_ids: row.linked_todo_ids,
      open_linked_todo_ids: row.open_linked_todo_ids,
      evidence_refs: row.evidence_refs,
    }));

  const summary: JsonObject = {
    unknown_count: unknown,
    total_tracked:
      buckets.newly_concluded.length
      + buckets.active_healthy.length
      + buckets.stalled_unacknowledged.length
      + buckets.stalled_in_flight.length,
    newly_concluded_count: buckets.newly_concluded.length,
    active_healthy_count: buckets.active_healthy.length,
    interim_conclusion_count: interimConclusions.length,
    stalled_unacknowledged_count: buckets.stalled_unacknowledged.length,
    stalled_in_flight_count: buckets.stalled_in_flight.length,
    circuit_breaker: {
      max_auto_nudges_per_phase: maxAutoNudges,
      skip_when_owner_user_gate_open: skipWhenOwnerUserGateOpen,
    },
  };

  return {
    // A page-wide coverage failure retains the cursor. A missing receipt
    // only excludes its own request when other observations are usable.
    observationIncomplete: unknown > 0 && summary.total_tracked === 0,
    buckets,
    hashedBuckets: {
      newly_concluded: buckets.newly_concluded,
      active_healthy: [],
      interim_conclusions: interimConclusions,
      stalled_unacknowledged: buckets.stalled_unacknowledged.filter(row => row.auto_nudge_eligible),
      stalled_in_flight: buckets.stalled_in_flight.filter(row => row.auto_nudge_eligible),
    },
    summary,
  };
}

export function resolveDynamicStalledPrConfig(
  authorizedGoals: unknown,
  actorGoalId: string | null,
): { repositories: string[]; authors: string[] } {
  if (!Array.isArray(authorizedGoals)) {
    return {repositories: [], authors: []};
  }
  const repos = new Set<string>();
  const authors = new Set<string>();
  for (const rawGoal of authorizedGoals) {
    const goal = jsonObject(rawGoal);
    if (!goal) continue;
    const goalId = typeof goal.goal_id === "string" ? goal.goal_id.trim() : String(goal.id ?? "").trim();
    if (actorGoalId && goalId === actorGoalId) continue;
    const status = String(goal.status ?? "active").trim().toLowerCase();
    const activationState = String(goal.activation_state ?? "active").trim().toLowerCase();
    if (status !== "active" || activationState === "stopped" || goal.stopped === true) continue;
    for (const candidate of [
      goal.github_repository,
      goal.repository,
      goal.task_repository,
      goal.remote_url,
    ]) {
      const slug = normalizeGithubSlug(candidate);
      if (slug) repos.add(slug);
    }
    if (Array.isArray(goal.repositories)) {
      for (const candidate of goal.repositories) {
        const slug = normalizeGithubSlug(candidate);
        if (slug) repos.add(slug);
      }
    }
    for (const rawAuthorList of [goal.github_authors, goal.pr_authors, goal.authors]) {
      if (!Array.isArray(rawAuthorList)) continue;
      for (const rawAuthor of rawAuthorList) {
        if (typeof rawAuthor === "string" && rawAuthor.trim()) {
          authors.add(rawAuthor.trim().toLowerCase());
        }
      }
    }
  }
  return {
    repositories: [...repos].sort((a, b) => a.localeCompare(b)),
    authors: [...authors].sort((a, b) => a.localeCompare(b)),
  };
}

export function buildStandardPresetSignalScope(
  presetId: string,
  dynamicPrConfig: { repositories: string[]; authors: string[] },
): JsonObject | null {
  if (presetId === STEWARD_PORTFOLIO_WATCH_PRESET_ID) {
    return {
      schema_version: SIGNAL_SCOPE_SCHEMA,
      include_portfolio: true,
      include_inbox: true,
    };
  }
  if (presetId === STEWARD_DELEGATION_FOLLOWTHROUGH_PRESET_ID) {
    return {
      schema_version: SIGNAL_SCOPE_SCHEMA,
      include_portfolio: false,
      include_inbox: false,
      delegation_filter: {...DEFAULT_DELEGATION_FILTER},
    };
  }
  if (presetId === STEWARD_STALLED_PR_FOLLOWTHROUGH_PRESET_ID) {
    if (dynamicPrConfig.repositories.length === 0) {
      return null;
    }
    const prFilter: JsonObject = {
      exclude_drafts: true,
      effective_verdicts: ["REQUEST_CHANGES"],
      min_stalled_hours: 12,
      ...(dynamicPrConfig.authors.length > 0
        ? {author_mode: "include", authors: dynamicPrConfig.authors}
        : {}),
    };
    return {
      schema_version: SIGNAL_SCOPE_SCHEMA,
      include_portfolio: false,
      include_inbox: false,
      repositories: dynamicPrConfig.repositories,
      pr_filter: prFilter,
    };
  }
  throw new EffectRuntimeRequestError(`unknown steward monitor preset: ${presetId}`);
}

function isStandardPresetTodo(row: JsonObject, preset: StewardMonitorPresetDefinition, agentId: string): boolean {
  if (row.target_key !== preset.target_key || row.task_class !== "continuous_monitor" || row.claimed_by !== agentId) {
    return false;
  }
  if (preset.preset_id === STEWARD_PORTFOLIO_WATCH_PRESET_ID) {
    return row.watch_only === true || row.watch_only === "true";
  }
  return true;
}

export function projectStewardMonitorPresets(params: JsonObject): JsonObject {
  const actor = params.actor == null ? null : requireJsonObject(params.actor, "managed steward identity");
  const agentId = typeof actor?.agent_id === "string" ? actor.agent_id : "steward";
  const actorGoalId = typeof actor?.goal_id === "string" ? actor.goal_id : null;
  const todos = Array.isArray(params.todos)
    ? params.todos.map((row) => requireJsonObject(row, "native Todo"))
    : [];
  const dynamicPrConfig = resolveDynamicStalledPrConfig(params.authorized_goals, actorGoalId);

  const presets = STEWARD_STANDARD_MONITOR_PRESETS.map((preset) => {
    const matches = todos.filter((row) => row.target_key === preset.target_key);
    const todo = matches.length === 1 && isStandardPresetTodo(matches[0], preset, agentId) ? matches[0] : null;
    const signalScope = buildStandardPresetSignalScope(preset.preset_id, dynamicPrConfig);
    const skippedReason = preset.requires_github_repositories && signalScope === null
      ? "no_authorized_github_repositories"
      : null;
    const status = todo ? String(todo.status ?? "unconfigured") : "unconfigured";
    const cadenceMinutes = todo ? parseCadenceMinutes(todo.cadence) : null;
    return {
      preset_id: preset.preset_id,
      target_key: preset.target_key,
      default_enabled: preset.default_enabled,
      default_cadence_minutes: preset.default_cadence_minutes,
      watch_only: preset.watch_only,
      action_kind: preset.action_kind,
      required_capabilities: [...preset.required_capabilities],
      todo_text: preset.todo_text,
      enabled: status === "open",
      status,
      todo_id: todo ? String(todo.todo_id) : null,
      cadence_minutes: cadenceMinutes,
      next_due_at: todo ? (todo.next_due_at ?? null) : null,
      last_checked_at: todo ? (todo.last_checked_at ?? null) : null,
      available: skippedReason === null,
      skipped_reason: skippedReason,
      dynamic_repositories: preset.requires_github_repositories ? dynamicPrConfig.repositories : [],
      dynamic_authors: preset.requires_github_repositories ? dynamicPrConfig.authors : [],
      signal_scope: signalScope,
    };
  });

  return {
    schema_version: "loopx_steward_monitor_presets_v0",
    presets,
  };
}

interface PresetDirective {
  preset_id: string;
  enabled: boolean;
  cadence_minutes: number | null;
}

function parsePresetDirectives(rawPresets: unknown): Map<string, PresetDirective> {
  if (!Array.isArray(rawPresets) || rawPresets.length === 0) {
    throw new EffectRuntimeRequestError("presets must be a non-empty list of preset settings");
  }
  const directives = new Map<string, PresetDirective>();
  for (const entry of rawPresets) {
    const obj = requireJsonObject(entry, "monitor preset setting");
    const allowedKeys = new Set(["preset_id", "enabled", "cadence_minutes"]);
    for (const key of Object.keys(obj)) {
      if (!allowedKeys.has(key)) {
        throw new EffectRuntimeRequestError(`unsupported monitor preset field: ${key}`);
      }
    }
    const presetId = typeof obj.preset_id === "string" ? obj.preset_id.trim() : "";
    const def = STANDARD_PRESET_MAP.get(presetId);
    if (!def) {
      throw new EffectRuntimeRequestError(`unknown steward monitor preset: ${presetId || String(obj.preset_id)}`);
    }
    if (directives.has(presetId)) {
      throw new EffectRuntimeRequestError(`duplicate steward monitor preset: ${presetId}`);
    }
    if (typeof obj.enabled !== "boolean") {
      throw new EffectRuntimeRequestError(`preset ${presetId} requires boolean enabled`);
    }
    let cadenceMinutes: number | null = null;
    if (obj.cadence_minutes !== undefined && obj.cadence_minutes !== null) {
      if (
        typeof obj.cadence_minutes !== "number"
        || !Number.isSafeInteger(obj.cadence_minutes)
        || obj.cadence_minutes < STEWARD_MONITOR_MIN_CADENCE_MINUTES
        || obj.cadence_minutes > STEWARD_MONITOR_MAX_CADENCE_MINUTES
      ) {
        throw new EffectRuntimeRequestError(
          `preset ${presetId} cadence_minutes must be an integer ${STEWARD_MONITOR_MIN_CADENCE_MINUTES}..${STEWARD_MONITOR_MAX_CADENCE_MINUTES}`,
        );
      }
      cadenceMinutes = obj.cadence_minutes;
    }
    directives.set(presetId, {preset_id: presetId, enabled: obj.enabled, cadence_minutes: cadenceMinutes});
  }
  return directives;
}

export function planStewardMonitorPresets(params: {
  actor: JsonObject;
  operation: string;
  cadence_minutes: number;
  todos: JsonObject[];
  presets?: unknown;
  enable_standard_presets?: unknown;
  authorized_goals?: unknown;
  goal_active: boolean;
}): { primaryTodo: JsonObject | null; plannedPresets: JsonObject[] } {
  const agentId = String(params.actor.agent_id);
  const actorGoalId = String(params.actor.goal_id);
  if (params.enable_standard_presets !== undefined && typeof params.enable_standard_presets !== "boolean") {
    throw new EffectRuntimeRequestError("enable_standard_presets must be a boolean");
  }
  const useStandardPack = params.enable_standard_presets === true;
  const hasExplicitPresets = params.presets !== undefined && params.presets !== null;
  const directives = hasExplicitPresets ? parsePresetDirectives(params.presets) : new Map<string, PresetDirective>();
  const dynamicPrConfig = resolveDynamicStalledPrConfig(params.authorized_goals, actorGoalId);

  let primaryTodo: JsonObject | null = null;
  const plannedPresets: JsonObject[] = [];

  for (const preset of STEWARD_STANDARD_MONITOR_PRESETS) {
    const matches = params.todos.filter((row) => row.target_key === preset.target_key);
    const shouldValidateOwnership =
      preset.preset_id === STEWARD_PORTFOLIO_WATCH_PRESET_ID
      || useStandardPack
      || directives.has(preset.preset_id);
    if (
      shouldValidateOwnership
      && (
        matches.length > 1
        || matches.some((row) => !isStandardPresetTodo(row, preset, agentId) || !["open", "blocked"].includes(String(row.status)))
      )
    ) {
      throw new EffectRuntimeRequestError("the native steward monitor is ambiguous or belongs to another owner");
    }
    const existingTodo = matches.length === 1 && isStandardPresetTodo(matches[0], preset, agentId) ? matches[0] : null;
    if (preset.preset_id === STEWARD_PORTFOLIO_WATCH_PRESET_ID) {
      primaryTodo = existingTodo;
    }

    const directive = directives.get(preset.preset_id) ?? null;
    let desiredAction: "enable" | "pause" | "keep" | "skip" = "keep";
    let cadenceMinutes = parseCadenceMinutes(existingTodo?.cadence) ?? preset.default_cadence_minutes;

    if (directive !== null) {
      desiredAction = directive.enabled ? "enable" : (existingTodo ? "pause" : "skip");
      if (directive.cadence_minutes !== null) {
        cadenceMinutes = directive.cadence_minutes;
      }
    } else if (useStandardPack) {
      if (params.operation === "pause") {
        desiredAction = existingTodo ? "pause" : "skip";
      } else {
        // Pack defaults only opt in new watches. Reapplying the pack preserves
        // the owner's existing choice and cadence for optional follow-through.
        desiredAction = preset.default_enabled ? "enable" : (existingTodo ? "keep" : "skip");
      }
    } else if (!hasExplicitPresets && preset.preset_id === STEWARD_PORTFOLIO_WATCH_PRESET_ID) {
      desiredAction = params.operation === "enable" ? "enable" : "pause";
      cadenceMinutes = params.cadence_minutes;
    }

    if (desiredAction === "enable" && !params.goal_active) {
      throw new EffectRuntimeRequestError("prepare the original active steward first");
    }

    const signalScope = buildStandardPresetSignalScope(preset.preset_id, dynamicPrConfig);
    let skippedReason: string | null = null;
    if (preset.requires_github_repositories && signalScope === null) {
      skippedReason = "no_authorized_github_repositories";
      if (desiredAction === "enable") {
        desiredAction = "skip";
      }
    }

    plannedPresets.push({
      preset_id: preset.preset_id,
      target_key: preset.target_key,
      default_enabled: preset.default_enabled,
      default_cadence_minutes: preset.default_cadence_minutes,
      watch_only: preset.watch_only,
      action_kind: preset.action_kind,
      required_capabilities: [...preset.required_capabilities],
      todo_text: preset.todo_text,
      planned_action: desiredAction,
      cadence_minutes: cadenceMinutes,
      todo: existingTodo,
      signal_scope: signalScope,
      skipped_reason: skippedReason,
      dynamic_repositories: preset.requires_github_repositories ? dynamicPrConfig.repositories : [],
      dynamic_authors: preset.requires_github_repositories ? dynamicPrConfig.authors : [],
    });
  }

  return {primaryTodo, plannedPresets};
}
