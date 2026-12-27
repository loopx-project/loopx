import {planSupervisorLog} from "./supervisor_event_append.ts";
import {createHash} from "node:crypto";
import {compactPythonWhitespace} from "../coordination/python_whitespace.ts";
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject} from "../runtime_decode.ts";
import {
  EXECUTION_LANE_LIVE,
  EXECUTION_LANE_UNKNOWN_STATES,
  LEASE_STATUS_UNAVAILABLE,
} from "./management_projection_policy.ts";

export const PEER_SUPERVISOR_SCHEMA_VERSION = "peer_supervisor_v0";
export const SUPERVISOR_CONTRACT_SCHEMA_VERSION = "peer_supervisor_contract_v0";
export const SUPERVISOR_DECISION_SCHEMA_VERSION = "supervisor_decision_v0";
export const SUPERVISOR_OBSERVATION_SCHEMA_VERSION = "supervisor_observation_v0";
export const SUPERVISED_PEER_ALERTS_SCHEMA_VERSION = "supervised_peer_alerts_v0";
export const SUPERVISOR_OBSERVATION_COMPACTION_SCHEMA_VERSION =
  "supervisor_observation_payload_compaction_v0";
export const MAX_SUPERVISED_PEER_ALERTS = 3;
export const MAX_SUPERVISOR_OBSERVATION_PEERS = 8;
export const MAX_SUPERVISOR_OBSERVATION_WARNINGS = 16;
export const MAX_SUPERVISOR_PROMPT_LISTED_PEERS = 8;
export const SUPERVISED_PEER_CONSECUTIVE_FAILURE_THRESHOLD = 2;

const DISTRESSED_PEER_STATES = new Set<string>([
  "blocked",
  "failed",
  "stale",
  "error",
  "degraded",
  "unknown",
]);
const ACTIVE_PEER_STATES = new Set<string>([
  "running",
  "busy",
  "working",
  "executing",
  "active",
]);

function compareCodePoint(left: string, right: string): number {
  return left < right ? -1 : left > right ? 1 : 0;
}

const NEUTRAL_PEER_RUN_CLASSIFICATIONS = new Set<string>([
  "quota_slot_spent",
  "heartbeat_quiet_skip",
  "monitor_quiet_skip",
]);
const PEER_FAILURE_RESULT_KINDS = new Set<string>([
  "writeback_failed",
  "host_failure",
  "execution_failed",
  "todo_lease_conflict",
]);
const PEER_FAILURE_DELIVERY_OUTCOMES = new Set<string>([
  "failed",
  "writeback_failed",
  "blocked_failure",
]);

export const SUPERVISOR_DECISION_KINDS = ["observe", "inject", "handoff", "discard"] as const;
export type SupervisorDecisionKind = (typeof SUPERVISOR_DECISION_KINDS)[number];

export const HOST_CAPABILITIES_BY_DECISION: Readonly<Record<SupervisorDecisionKind, readonly string[]>> = {
  observe: [],
  inject: ["session_message_injection"],
  handoff: ["session_state_fork", "workspace_state_transfer"],
  discard: ["session_termination"],
};

const TODO_AGENT_CLAIM_PATTERN = /^[a-z][a-z0-9_.:@-]{0,79}$/u;
const SHLEX_SAFE_PATTERN = /^[A-Za-z0-9_@%+=:,./-]+$/u;

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isPythonTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === "") return false;
  if (typeof value === "number") return value !== 0 && !Number.isNaN(value);
  if (Array.isArray(value)) return value.length > 0;
  if (isPlainObject(value)) return Object.keys(value).length > 0;
  return true;
}

function pythonStrOrEmpty(value: unknown): string {
  if (!isPythonTruthy(value)) return "";
  if (typeof value === "string") return value;
  if (typeof value === "boolean") return value ? "True" : "False";
  if (typeof value === "number") return String(value);
  return JSON.stringify(value);
}

function pythonFormatScalar(value: unknown): string {
  if (value === null || value === undefined) return "None";
  if (typeof value === "boolean") return value ? "True" : "False";
  if (typeof value === "string" || typeof value === "number") return String(value);
  return JSON.stringify(value);
}

function shlexQuote(value: string): string {
  if (!value) return "''";
  if (SHLEX_SAFE_PATTERN.test(value)) return value;
  return `'${value.replaceAll("'", "'\"'\"'")}'`;
}

function normalizeTodoClaimedBy(value: unknown): string | null {
  const candidate = compactPythonWhitespace(pythonStrOrEmpty(value))
    .toLowerCase()
    .replaceAll(" ", "-");
  return candidate && TODO_AGENT_CLAIM_PATTERN.test(candidate) ? candidate : null;
}

function normalizeRegisteredAgents(values: unknown): string[] {
  if (values === null || values === undefined) return [];
  const items = Array.isArray(values) ? values : [values];
  const agents: string[] = [];
  for (const item of items) {
    const raw = isPlainObject(item)
      ? (isPythonTruthy(item.id)
        ? item.id
        : isPythonTruthy(item.agent_id)
          ? item.agent_id
          : item.name)
      : item;
    const agent = normalizeTodoClaimedBy(raw);
    if (agent && !agents.includes(agent)) {
      agents.push(agent);
    }
  }
  return agents;
}

function normalizedTokens(values: unknown, field: string): string[] {
  if (!Array.isArray(values)) {
    throw new EffectRuntimeRequestError(`${field} must be a list`);
  }
  const normalized: string[] = [];
  for (const value of values) {
    const token = normalizeTodoClaimedBy(value);
    if (!token) {
      throw new EffectRuntimeRequestError(`${field} must contain public-safe tokens`);
    }
    if (!normalized.includes(token)) {
      normalized.push(token);
    }
  }
  if (normalized.length === 0) {
    throw new EffectRuntimeRequestError(`${field} must not be empty`);
  }
  return normalized;
}

function requiredText(payload: JsonObject, field: string, limit = 400): string {
  const value = compactPythonWhitespace(pythonStrOrEmpty(payload[field]));
  if (!value) {
    throw new EffectRuntimeRequestError(`${field} is required`);
  }
  if (Array.from(value).length > limit) {
    throw new EffectRuntimeRequestError(`${field} exceeds ${limit} characters`);
  }
  return value;
}

function intOrZero(value: unknown): number {
  if (typeof value === "boolean") return value ? 1 : 0;
  if (typeof value === "number" && Number.isFinite(value)) return Math.trunc(value);
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (/^[+-]?\d+$/u.test(trimmed)) return Number.parseInt(trimmed, 10);
  }
  return 0;
}

export function normalizePeerSupervisor(
  raw: unknown,
  registeredAgents: unknown,
): JsonObject | null {
  if (raw === null || raw === undefined) return null;
  if (isPlainObject(raw) && Object.keys(raw).length === 0) return null;
  if (!isPlainObject(raw)) {
    throw new EffectRuntimeRequestError("coordination.supervisor must be an object");
  }
  if (raw.enabled === false) return null;

  const registered = normalizeRegisteredAgents(registeredAgents);
  const agentId = normalizeTodoClaimedBy(raw.agent_id);
  if (!agentId) {
    throw new EffectRuntimeRequestError("coordination.supervisor.agent_id must be a registered agent id");
  }
  if (!registered.includes(agentId)) {
    throw new EffectRuntimeRequestError(
      `supervisor agent_id='${agentId}' is not registered; registered_agents=${registered.join(", ")}`,
    );
  }

  const rawSupervised = raw.supervised_agents;
  const supervised = rawSupervised !== null && rawSupervised !== undefined
    ? normalizeRegisteredAgents(rawSupervised)
    : registered.filter((agent) => agent !== agentId);
  if (supervised.includes(agentId)) {
    throw new EffectRuntimeRequestError("a supervisor cannot supervise its own agent session");
  }
  const unknown = supervised.filter((agent) => !registered.includes(agent));
  if (unknown.length > 0) {
    throw new EffectRuntimeRequestError(
      `supervised agents must be registered peers; unknown=${unknown.join(", ")}`,
    );
  }
  if (supervised.length === 0) {
    throw new EffectRuntimeRequestError("a supervisor requires at least one other supervised peer");
  }

  return {
    schema_version: PEER_SUPERVISOR_SCHEMA_VERSION,
    enabled: true,
    agent_id: agentId,
    supervised_agents: supervised,
    execution_mode: "proposal_only",
  };
}

export function peerSupervisorForGoal(goal: unknown): JsonObject | null {
  if (!isPlainObject(goal)) return null;
  const coordination = goal.coordination;
  if (!isPlainObject(coordination)) return null;
  return normalizePeerSupervisor(
    coordination.supervisor,
    normalizeRegisteredAgents(coordination.registered_agents),
  );
}

export function buildPeerSupervisorContract(
  goalId: string,
  supervisor: JsonObject,
): JsonObject {
  const agentId = pythonStrOrEmpty(supervisor.agent_id);
  const supervisedAgents = normalizeRegisteredAgents(supervisor.supervised_agents);
  return {
    schema_version: SUPERVISOR_CONTRACT_SCHEMA_VERSION,
    goal_id: goalId,
    supervisor_agent_id: agentId,
    supervised_agents: supervisedAgents,
    peer_authority: "equal_identity_authority",
    supervisor_authority: "proposal_only",
    user_interaction: {
      recommended_channel: agentId,
      reason: "one synthesis channel is useful while several peers run",
      user_may_interact_with_any_peer: true,
      user_gates_remain_loopx_state: true,
    },
    observation_sources: [
      "goal_status",
      "supervisor_quota_contract",
      "agent_status_projections",
      "todo_projection",
      "agent_evidence_logs",
      "compact_runtime_effect_refs",
    ],
    decision_contract: {
      schema_version: SUPERVISOR_DECISION_SCHEMA_VERSION,
      kinds: [...SUPERVISOR_DECISION_KINDS],
      required_fields: [
        "decision_id",
        "kind",
        "reason_codes",
        "evidence_refs",
        "execution_status",
      ],
      conditional_fields: {
        inject: ["target_agent_id", "message"],
        handoff: ["source_agent_id", "target_agent_id", "state_ref"],
        discard: ["target_agent_id", "state_ref"],
      },
    },
    execution_policy: {
      mode: "proposal_only",
      required_host_capabilities_by_kind: {
        observe: [...HOST_CAPABILITIES_BY_DECISION.observe],
        inject: [...HOST_CAPABILITIES_BY_DECISION.inject],
        handoff: [...HOST_CAPABILITIES_BY_DECISION.handoff],
        discard: [...HOST_CAPABILITIES_BY_DECISION.discard],
      },
      missing_capability_behavior: "leave proposal unexecuted",
      destructive_actions_require_explicit_host_authority: true,
      durable_proposal_required: true,
      host_receipt_required_for_executed_status: true,
      proposal_is_execution_evidence: false,
    },
  };
}

function goalAttentionItem(statusPayload: JsonObject, goalId: string): JsonObject {
  const attention = statusPayload.attention_queue;
  const items = isPlainObject(attention) ? attention.items : null;
  if (!Array.isArray(items)) return {};
  for (const item of items) {
    if (isPlainObject(item) && pythonStrOrEmpty(item.goal_id) === goalId) {
      return {...item};
    }
  }
  return {};
}

function agentManagementItems(statusPayload: JsonObject): Map<string, JsonObject> {
  const projection = statusPayload.agent_management_projection;
  const items = isPlainObject(projection) ? projection.agents : null;
  const result = new Map<string, JsonObject>();
  if (!Array.isArray(items)) return result;
  for (const item of items) {
    if (!isPlainObject(item)) continue;
    const agentId = normalizeTodoClaimedBy(item.agent_id);
    if (agentId) result.set(agentId, {...item});
  }
  return result;
}

function collectEvidenceRefs(member: JsonObject, evidenceLog: JsonObject): string[] {
  const refs: string[] = [];
  const memberRefs = member.evidence_refs;
  if (Array.isArray(memberRefs)) {
    for (const value of memberRefs) {
      if (typeof value === "string" && value.trim()) {
        refs.push(value);
      }
    }
  }
  const ledger = evidenceLog.ledger;
  if (Array.isArray(ledger)) {
    for (const row of ledger) {
      if (!isPlainObject(row)) continue;
      const candidates: Array<[string, unknown]> = [
        ["rollout_event", row.event_id],
        ["runtime_run", row.run_id],
        ["run_history", row.run_ref],
      ];
      for (const [kind, rawValue] of candidates) {
        const value = compactPythonWhitespace(pythonStrOrEmpty(rawValue));
        const ref = value ? `${kind}:${value}` : "";
        if (ref && !refs.includes(ref)) {
          refs.push(ref);
        }
      }
    }
  }
  return refs.slice(0, 8);
}

function summarizePeerExecution(rawExecution: unknown): JsonObject {
  const exec = isPlainObject(rawExecution) ? rawExecution : {};
  const lane = pythonStrOrEmpty(exec.lane).trim().toLowerCase() || "absent";
  const activeGoalIds = Array.isArray(exec.managed_session_active_goal_ids)
    ? exec.managed_session_active_goal_ids.filter((item) => typeof item === "string" && item.trim().length > 0)
    : [];
  const managedSessionActive = exec.managed_session_active === true || activeGoalIds.length > 0;
  const delegationWorkerActive = exec.delegation_worker_active === true;
  const lease = isPlainObject(exec.lease) ? exec.lease : null;
  const leaseActive = lease !== null
    && pythonStrOrEmpty(lease.status).trim().toLowerCase() === "active"
    && lease.expired !== true;
  const active = lane === EXECUTION_LANE_LIVE
    || managedSessionActive
    || delegationWorkerActive
    || leaseActive;
  return {
    lane,
    active,
    managed_session_active: managedSessionActive,
    ...(delegationWorkerActive ? {delegation_worker_active: true} : {}),
  };
}

export function buildSupervisorObservationPacket(
  goalId: string,
  supervisor: JsonObject,
  statusPayload: JsonObject,
  evidenceLogs: JsonObject,
  peerOffset = 0,
  expectedPeerOrderDigest: string | null = null,
): JsonObject {
  if (typeof peerOffset !== "number" || !Number.isInteger(peerOffset) || peerOffset < 0) {
    throw new EffectRuntimeRequestError("peer_offset must be a non-negative integer");
  }
  if (expectedPeerOrderDigest !== null && typeof expectedPeerOrderDigest !== "string") {
    throw new EffectRuntimeRequestError("peer_order_digest must be a string or null");
  }
  const contract = buildPeerSupervisorContract(goalId, supervisor);
  const attention = goalAttentionItem(statusPayload, goalId);
  const members = agentManagementItems(statusPayload);
  const management = statusPayload.agent_management_projection;
  const managementSummary = isPlainObject(management) && isPlainObject(management.source_summary)
    ? management.source_summary
    : {};
  const managementAgents = isPlainObject(management) && Array.isArray(management.agents)
    ? management.agents
    : [];
  let lastLoadedAgentId: string | null = null;
  for (const row of managementAgents) {
    if (!isPlainObject(row)) continue;
    const id = compactPythonWhitespace(pythonStrOrEmpty(row.agent_id));
    if (id && (lastLoadedAgentId === null || compareCodePoint(id, lastLoadedAgentId) > 0)) {
      lastLoadedAgentId = id;
    }
  }
  const registeredProjectionCount = intOrZero(managementSummary.registered_agent_count);
  const projectedAgentCount = managementAgents.length > 0
    ? managementAgents.length
    : intOrZero(managementSummary.projected_agent_count);
  const projectionPaginated = registeredProjectionCount > projectedAgentCount && lastLoadedAgentId !== null;
  const warnings: string[] = [];
  if (statusPayload.ok !== true) {
    warnings.push("status_projection_degraded");
  }
  if (Object.keys(attention).length === 0) {
    warnings.push(`missing_goal_status:${goalId}`);
  }
  interface RankedPeerRow {
    row: JsonObject;
    tier: number;
    index: number;
    stateKey: string;
  }
  const rankedPeers: RankedPeerRow[] = [];
  const countsByState: Record<string, number> = {};
  let distressedPeerCount = 0;
  let activeExecutionPeerCount = 0;
  let managedSessionActiveCount = 0;
  let unloadedPeerCount = 0;
  let unknownLivenessPeerCount = 0;
  const supervisedAgents = contract.supervised_agents as string[];
  for (let index = 0; index < supervisedAgents.length; index += 1) {
    const agentId = supervisedAgents[index];
    const rawMember = members.get(agentId);
    const memberPresent = rawMember !== undefined;
    const member = rawMember ?? {};
    const offPageUnloaded = !memberPresent
      && projectionPaginated
      && lastLoadedAgentId !== null
      && compareCodePoint(agentId, lastLoadedAgentId) > 0;
    const rawEvidence = evidenceLogs[agentId];
    const evidence = isPlainObject(rawEvidence) ? rawEvidence : {};
    const ledger = Array.isArray(evidence.ledger) ? evidence.ledger : [];
    let hasPeerWarning = false;
    if (!memberPresent && !offPageUnloaded) {
      warnings.push(`missing_agent_status:${agentId}`);
      hasPeerWarning = true;
    }
    if (evidence.ok !== true) {
      warnings.push(`missing_evidence_log:${agentId}`);
      hasPeerWarning = true;
    }
    if (offPageUnloaded) {
      unloadedPeerCount += 1;
    }
    const currentTodo = member.current_todo;
    const firstRow = ledger.length > 0 && isPlainObject(ledger[0]) ? ledger[0] : null;
    const stateValue = offPageUnloaded
      ? "not_loaded"
      : (isPythonTruthy(member.state) ? member.state! : "unknown");
    const stateKey = pythonStrOrEmpty(stateValue).trim().toLowerCase() || (offPageUnloaded ? "not_loaded" : "unknown");
    countsByState[stateKey] = (countsByState[stateKey] ?? 0) + 1;
    const executionSummary = summarizePeerExecution(member.execution);
    if (executionSummary.active === true) {
      activeExecutionPeerCount += 1;
    }
    if (executionSummary.managed_session_active === true) {
      managedSessionActiveCount += 1;
    }
    const rawExec = isPlainObject(member.execution) ? member.execution : null;
    const rawLane = rawExec !== null ? pythonStrOrEmpty(rawExec.lane).trim().toLowerCase() : "";
    const executionUnobserved = rawExec === null || rawLane.length === 0;
    const rawLease = rawExec !== null && isPlainObject(rawExec.lease) ? rawExec.lease : null;
    const rawLeaseStatus = rawLease !== null ? pythonStrOrEmpty(rawLease.status).trim().toLowerCase() : "";
    const leaseUnknown = rawLease !== null && (
      rawLeaseStatus === LEASE_STATUS_UNAVAILABLE
      || (rawLeaseStatus === "active" && rawLease.expired === true)
    );
    const laneUnknown = EXECUTION_LANE_UNKNOWN_STATES.has(pythonStrOrEmpty(executionSummary.lane));
    if (!offPageUnloaded && (!memberPresent || executionUnobserved || laneUnknown || leaseUnknown)) {
      unknownLivenessPeerCount += 1;
    }
    const staleHint = member.stale_claim_hint ?? null;
    const isDistressed = !offPageUnloaded
      && (hasPeerWarning || staleHint !== null || DISTRESSED_PEER_STATES.has(stateKey));
    if (isDistressed) {
      distressedPeerCount += 1;
    }
    const isActive = isPlainObject(currentTodo) || ACTIVE_PEER_STATES.has(stateKey) || executionSummary.active === true;
    const tier = isDistressed ? 0 : isActive ? 1 : offPageUnloaded ? 3 : 2;
    const row: JsonObject = {
      agent_id: agentId,
      state: stateValue,
      ...(offPageUnloaded ? {projection_paginated: true} : {}),
      execution: executionSummary,
      current_todo: isPlainObject(currentTodo) ? {...currentTodo} : null,
      next_action: member.next_action ?? null,
      last_activity_at: member.last_activity_at ?? null,
      workspace_ref: member.workspace_ref ?? null,
      handoff_refs: Array.isArray(member.handoff_refs) ? member.handoff_refs.slice(0, 4) : [],
      stale_claim_hint: staleHint,
      evidence: {
        ledger_count: intOrZero(evidence.ledger_count),
        matched_count: intOrZero(evidence.matched_count),
        truncated: evidence.truncated === true,
        latest_recorded_at: firstRow ? (firstRow.recorded_at ?? null) : null,
        latest_rows: ledger.slice(0, 3).filter(isPlainObject).map((row) => ({...row})),
        effect_refs: collectEvidenceRefs(member, evidence),
      },
    };
    rankedPeers.push({row, tier, index, stateKey});
  }
  if (unloadedPeerCount > 0 && lastLoadedAgentId !== null) {
    warnings.push(`projection_page_truncated:${unloadedPeerCount}:after=${lastLoadedAgentId}`);
  }

  const orderedRanked = rankedPeers.length > MAX_SUPERVISOR_OBSERVATION_PEERS
    ? [...rankedPeers].sort((left, right) => left.tier - right.tier || left.index - right.index)
    : rankedPeers;
  const supervisorAgentId = pythonStrOrEmpty(contract.supervisor_agent_id);
  const peerOrderDigest = createHash("sha256")
    .update(JSON.stringify(orderedRanked.map((entry) => entry.row.agent_id)))
    .digest("hex")
    .slice(0, 16);
  const normalizedExpectedDigest = expectedPeerOrderDigest === null
    ? ""
    : expectedPeerOrderDigest.trim();
  if (peerOffset > 0 && !normalizedExpectedDigest) {
    throw new EffectRuntimeRequestError(
      `peer_order_digest is required when peer_offset > 0; restart pagination from --peer-offset 0: `
      + `supervisor-observe --goal-id ${goalId} --agent-id ${supervisorAgentId}`,
    );
  }
  if (normalizedExpectedDigest && normalizedExpectedDigest !== peerOrderDigest) {
    throw new EffectRuntimeRequestError(
      `peer_order_changed: supervised peer ranking changed since page 0 `
      + `(${normalizedExpectedDigest} != ${peerOrderDigest}); restart pagination from --peer-offset 0: `
      + `supervisor-observe --goal-id ${goalId} --agent-id ${supervisorAgentId}`,
    );
  }
  const selectedRanked = orderedRanked.slice(peerOffset, peerOffset + MAX_SUPERVISOR_OBSERVATION_PEERS);
  const peerRows = selectedRanked.map((entry) => entry.row);
  const omittedPeerCount = Math.max(0, orderedRanked.length - peerRows.length);
  const nextPeerOffset = peerOffset + peerRows.length < orderedRanked.length
    ? peerOffset + peerRows.length
    : null;
  const hasMorePeers = nextPeerOffset !== null;
  const totalWarningCount = warnings.length;
  const visibleWarnings = warnings.slice(0, MAX_SUPERVISOR_OBSERVATION_WARNINGS);
  const omittedWarningCount = Math.max(0, totalWarningCount - visibleWarnings.length);
  const orderedStateCounts: JsonObject = {};
  for (const key of Object.keys(countsByState).sort()) {
    orderedStateCounts[key] = countsByState[key];
  }
  const peerFleetSummary: JsonObject = {
    total_supervised_count: rankedPeers.length,
    visible_peer_count: peerRows.length,
    omitted_peer_count: omittedPeerCount,
    distressed_peer_count: distressedPeerCount,
    active_execution_peer_count: activeExecutionPeerCount,
    managed_session_active_count: managedSessionActiveCount,
    unknown_liveness_peer_count: unknownLivenessPeerCount,
    no_active_execution_observed: activeExecutionPeerCount === 0
      && unknownLivenessPeerCount === 0
      && unloadedPeerCount === 0,
    observation_consistency: "best_effort_per_peer_scan",
    unloaded_peer_count: unloadedPeerCount,
    ...(unloadedPeerCount > 0 && lastLoadedAgentId !== null ? {next_cursor: lastLoadedAgentId} : {}),
    counts_by_state: orderedStateCounts,
    truncated: omittedPeerCount > 0,
  };

  const projectAsset = attention.project_asset;
  let rawUserTodos: unknown = isPlainObject(projectAsset) ? projectAsset.user_todos : null;
  if (!isPlainObject(rawUserTodos)) {
    rawUserTodos = attention.user_todos;
  }
  const userTodos = isPlainObject(rawUserTodos) ? rawUserTodos : {};
  const generatedAt = isPlainObject(management) ? (management.generated_at ?? null) : null;

  const contractErrorsTotal = isPythonTruthy(statusPayload.contract_errors_total_count)
    ? intOrZero(statusPayload.contract_errors_total_count)
    : Array.isArray(statusPayload.contract_errors)
      ? statusPayload.contract_errors.length
      : 0;
  const contractWarningsTotal = isPythonTruthy(statusPayload.contract_warnings_total_count)
    ? intOrZero(statusPayload.contract_warnings_total_count)
    : Array.isArray(statusPayload.contract_warnings)
      ? statusPayload.contract_warnings.length
      : 0;
  const userOpenCount = isPythonTruthy(userTodos.open)
    ? intOrZero(userTodos.open)
    : intOrZero(userTodos.open_count);

  const coldPath = nextPeerOffset !== null
    ? `supervisor-observe --goal-id ${goalId} --agent-id ${supervisorAgentId} `
      + `--peer-offset ${nextPeerOffset} --peer-order-digest ${peerOrderDigest}`
    : `supervisor-observe --goal-id ${goalId} --agent-id ${supervisorAgentId}`;
  return {
    ok: true,
    schema_version: SUPERVISOR_OBSERVATION_SCHEMA_VERSION,
    mode: "read_only",
    goal_id: goalId,
    supervisor_agent_id: contract.supervisor_agent_id!,
    observed_at: generatedAt,
    status_health: {
      ok: statusPayload.ok === true,
      contract_error_count: contractErrorsTotal,
      contract_warning_count: contractWarningsTotal,
    },
    goal: {
      status: attention.status ?? null,
      waiting_on: attention.waiting_on ?? null,
      severity: attention.severity ?? null,
      recommended_action: attention.recommended_action ?? null,
      user_open_count: userOpenCount,
    },
    peers: peerRows,
    peer_fleet_summary: peerFleetSummary,
    warnings: visibleWarnings,
    decision_input_complete: totalWarningCount === 0,
    ...(omittedPeerCount > 0 || omittedWarningCount > 0 || unloadedPeerCount > 0 || peerOffset > 0
      ? {
        payload_compaction: {
          schema_version: SUPERVISOR_OBSERVATION_COMPACTION_SCHEMA_VERSION,
          max_visible_peers: MAX_SUPERVISOR_OBSERVATION_PEERS,
          peer_offset: peerOffset,
          peer_order_digest: peerOrderDigest,
          has_more_peers: hasMorePeers,
          ...(nextPeerOffset !== null ? {next_peer_offset: nextPeerOffset} : {}),
          omitted_peer_count: omittedPeerCount,
          unloaded_peer_count: unloadedPeerCount,
          max_visible_warnings: MAX_SUPERVISOR_OBSERVATION_WARNINGS,
          omitted_warning_count: omittedWarningCount,
          selection_policy: "distressed_then_active_then_idle_then_unloaded",
          full_detail_cold_path: coldPath,
          ...(unloadedPeerCount > 0 && lastLoadedAgentId !== null ? {next_cursor: lastLoadedAgentId} : {}),
        },
      }
      : {}),
    decision_contract: contract.decision_contract!,
    execution_policy: contract.execution_policy!,
    boundary: {
      source: "LoopX public-safe status and agent evidence projections",
      raw_logs_included: false,
      raw_trajectories_included: false,
      raw_transcripts_included: false,
      write_authority: "none",
    },
  };
}

function peerRunFailureKind(run: JsonObject): string | null {
  const resultKind = pythonStrOrEmpty(run.result_kind).trim().toLowerCase();
  if (PEER_FAILURE_RESULT_KINDS.has(resultKind)) return resultKind;
  const deliveryOutcome = pythonStrOrEmpty(run.delivery_outcome).trim().toLowerCase();
  if (PEER_FAILURE_DELIVERY_OUTCOMES.has(deliveryOutcome)) return deliveryOutcome;
  const status = pythonStrOrEmpty(run.status).trim().toLowerCase();
  if (status === "failed") return "failed";
  return null;
}

function runTimestampMs(run: JsonObject): number | null {
  if (typeof run._recorded_at_ms === "number" && Number.isFinite(run._recorded_at_ms)) {
    return run._recorded_at_ms;
  }
  for (const key of ["generated_at", "recorded_at", "updated_at", "completed_at", "timestamp"]) {
    const raw = run[key];
    if (typeof raw === "string" && raw.trim()) {
      const parsed = Date.parse(raw);
      if (!Number.isNaN(parsed)) return parsed;
    }
  }
  return null;
}

function orderedPeerRuns(runs: JsonObject[], peerId: string): JsonObject[] {
  const peerEntries = runs
    .map((run, index) => ({run, index, isJournal: run._source === "turn_journal"}))
    .filter((entry) => normalizeTodoClaimedBy(entry.run.agent_id) === peerId);
  const durableKeys = new Set<string>();
  for (const entry of peerEntries) {
    if (entry.isJournal) continue;
    for (const key of ["turn_key", "settlement_effect_id"]) {
      const value = pythonStrOrEmpty(entry.run[key]).trim();
      if (value) durableKeys.add(`${key}:${value}`);
    }
  }
  const deduped = peerEntries.filter((entry) => {
    if (!entry.isJournal) return true;
    for (const key of ["turn_key", "settlement_effect_id"]) {
      const value = pythonStrOrEmpty(entry.run[key]).trim();
      if (value && durableKeys.has(`${key}:${value}`)) return false;
    }
    return true;
  });
  const withTs = deduped.map((entry) => ({...entry, ts: runTimestampMs(entry.run)}));
  const hasMixedTimestamps = withTs.some((entry) => entry.isJournal && entry.ts !== null)
    && withTs.some((entry) => !entry.isJournal && entry.ts !== null);
  if (!hasMixedTimestamps) return deduped.map((entry) => entry.run);
  withTs.sort((left, right) => {
    if (left.ts !== null && right.ts !== null && left.ts !== right.ts) return right.ts - left.ts;
    if (left.ts !== null && right.ts === null) return -1;
    if (left.ts === null && right.ts !== null) return 1;
    if (left.isJournal !== right.isJournal) return left.isJournal ? 1 : -1;
    return left.index - right.index;
  });
  return withTs.map((entry) => entry.run);
}

export function projectSupervisedPeerAlerts(
  supervisor: JsonObject,
  currentAgentId: string,
  statusPayload: JsonObject,
  latestRuns: unknown,
): JsonObject | null {
  const normalizedCurrent = normalizeTodoClaimedBy(currentAgentId);
  const supervisorId = normalizeTodoClaimedBy(supervisor.agent_id);
  if (!normalizedCurrent || !supervisorId || normalizedCurrent !== supervisorId) {
    return null;
  }
  const supervisedAgents = normalizeRegisteredAgents(supervisor.supervised_agents);
  if (supervisedAgents.length === 0) return null;
  const runs = Array.isArray(latestRuns) ? latestRuns.filter(isPlainObject) : [];
  const members = agentManagementItems(statusPayload);
  const candidates: Array<{severity: number; consecutive: number; agentId: string; row: JsonObject}> = [];

  for (const peerId of supervisedAgents) {
    let consecutiveFailures = 0;
    let latestFailureKind: string | null = null;
    for (const run of orderedPeerRuns(runs, peerId)) {
      const classification = pythonStrOrEmpty(run.classification).trim().toLowerCase();
      if (NEUTRAL_PEER_RUN_CLASSIFICATIONS.has(classification)) continue;
      const failureKind = peerRunFailureKind(run);
      if (failureKind) {
        if (latestFailureKind === null) latestFailureKind = failureKind;
        consecutiveFailures += 1;
        continue;
      }
      break;
    }
    const member = members.get(peerId) ?? {};
    const staleClaim = isPythonTruthy(member.stale_claim_hint);
    let reasonCode: string | null = null;
    let severity = 0;
    if (latestFailureKind === "writeback_failed") {
      reasonCode = "peer_writeback_rejected";
      severity = 3;
    } else if (latestFailureKind === "todo_lease_conflict") {
      reasonCode = "peer_lease_conflict";
      severity = 3;
    } else if (consecutiveFailures >= SUPERVISED_PEER_CONSECUTIVE_FAILURE_THRESHOLD) {
      reasonCode = "peer_consecutive_failures";
      severity = 2;
    } else if (staleClaim) {
      reasonCode = "peer_stale_claim";
      severity = 1;
    }
    if (reasonCode === null) continue;
    candidates.push({
      severity,
      consecutive: consecutiveFailures,
      agentId: peerId,
      row: {
        agent_id: peerId,
        reason_code: reasonCode,
        consecutive_failures: consecutiveFailures,
      },
    });
  }

  if (candidates.length === 0) return null;
  candidates.sort((left, right) => (
    right.severity - left.severity
    || right.consecutive - left.consecutive
    || left.agentId.localeCompare(right.agentId)
  ));
  const alerts = candidates.slice(0, MAX_SUPERVISED_PEER_ALERTS).map((entry) => entry.row);
  return {
    schema_version: SUPERVISED_PEER_ALERTS_SCHEMA_VERSION,
    alert_count: candidates.length,
    truncated_count: Math.max(0, candidates.length - alerts.length),
    alerts,
  };
}

export function normalizeSupervisorDecision(
  raw: unknown,
  supervisor: JsonObject,
): JsonObject {
  if (!isPlainObject(raw)) {
    throw new EffectRuntimeRequestError("supervisor decision must be an object");
  }
  const rawKind = pythonStrOrEmpty(raw.kind);
  if (!SUPERVISOR_DECISION_KINDS.includes(rawKind as SupervisorDecisionKind)) {
    throw new EffectRuntimeRequestError(
      `kind must be one of: ${SUPERVISOR_DECISION_KINDS.join(", ")}`,
    );
  }
  const kind = rawKind as SupervisorDecisionKind;

  const decisionId = normalizeTodoClaimedBy(raw.decision_id);
  if (!decisionId) {
    throw new EffectRuntimeRequestError("decision_id must be a public-safe token");
  }
  const supervised = normalizeRegisteredAgents(supervisor.supervised_agents);
  const result: JsonObject = {
    schema_version: SUPERVISOR_DECISION_SCHEMA_VERSION,
    decision_id: decisionId,
    kind,
    reason_codes: normalizedTokens(raw.reason_codes, "reason_codes"),
    evidence_refs: normalizedTokens(raw.evidence_refs, "evidence_refs"),
    execution_status: "proposal_only",
    required_host_capabilities: [...HOST_CAPABILITIES_BY_DECISION[kind]],
  };
  if (kind === "observe") {
    return result;
  }

  const targetAgentId = normalizeTodoClaimedBy(raw.target_agent_id);
  if (!targetAgentId || !supervised.includes(targetAgentId)) {
    throw new EffectRuntimeRequestError("target_agent_id must be one of the configured supervised peers");
  }
  result.target_agent_id = targetAgentId;

  if (kind === "inject") {
    result.message = requiredText(raw, "message");
  } else if (kind === "handoff") {
    const sourceAgentId = normalizeTodoClaimedBy(raw.source_agent_id);
    if (!sourceAgentId || !supervised.includes(sourceAgentId)) {
      throw new EffectRuntimeRequestError("source_agent_id must be one of the configured supervised peers");
    }
    if (sourceAgentId === targetAgentId) {
      throw new EffectRuntimeRequestError("handoff source and target agents must differ");
    }
    result.source_agent_id = sourceAgentId;
    result.state_ref = requiredText(raw, "state_ref", 240);
  } else if (kind === "discard") {
    result.state_ref = requiredText(raw, "state_ref", 240);
  }
  return result;
}

export function buildSupervisorPrompt(
  goalId: string,
  activeState: string,
  supervisor: JsonObject,
  cliBin = "loopx",
): JsonObject {
  const contract = buildPeerSupervisorContract(goalId, supervisor);
  const agentId = pythonStrOrEmpty(contract.supervisor_agent_id);
  const quotedGoal = shlexQuote(goalId);
  const quotedAgent = shlexQuote(agentId);
  const observeCommand = `${cliBin} --format json supervisor-observe --goal-id ${quotedGoal} --agent-id ${quotedAgent}`;
  const decisionTemplate = {
    schema_version: SUPERVISOR_DECISION_SCHEMA_VERSION,
    decision_id: "<stable_public_safe_id>",
    kind: "observe|inject|handoff|discard",
    target_agent_id: "<required_except_observe>",
    source_agent_id: "<required_for_handoff>",
    message: "<required_for_inject>",
    state_ref: "<required_for_handoff_or_discard>",
    reason_codes: ["<typed_reason>"],
    evidence_refs: ["<public_safe_compact_ref>"],
    execution_status: "proposal_only",
    required_host_capabilities: ["<from_contract>"],
  };
  const taskBody = [
    `Supervise \`${goalId}\` using \`${activeState}\`.`,
    "",
    `You are \`${agentId}\`, an equal LoopX peer with an additional opt-in supervisor`,
    "observation responsibility. You are not a durable leader and do not own other",
    "peers' todos, sessions, merge rights, user gates, or quota.",
    "",
    "The user may use this task as the preferred synthesis channel while several",
    "peers run, but may still talk to any peer. Keep all user decisions and gates in",
    "LoopX state so every peer sees the same authority.",
    "",
    "Run your own quota guard. Then read one supervisor observation packet assembled",
    "from read-only agent status and thin evidence projections. Do not impersonate",
    "another peer's quota guard or reconstruct this packet from raw transcripts:",
    "",
    "```bash",
    `${cliBin} --format json quota should-run --goal-id ${quotedGoal} --agent-id ${quotedAgent} --runtime-profile codex_cli`,
    observeCommand,
    "```",
    "",
    "Compare the peers' claimed work, evidence freshness, blockers, workspace state,",
    "and effect references. Emit at most one typed decision:",
    "",
    "- `observe`: no intervention; evidence does not justify changing a run.",
    "- `inject`: propose a bounded message to one existing session.",
    "- `handoff`: propose continuing a target session from a named source state.",
    "- `discard`: propose terminating a failed or harmful branch while preserving its",
    "  compact evidence reference.",
    "",
    "Return the decision in this shape:",
    "",
    "```json",
    JSON.stringify(decisionTemplate, null, 2),
    "```",
    "",
    "Persist the exact decision before reporting it. Preview first, then append it",
    "only after validation; the local JSON path is not stored:",
    "",
    "```bash",
    `${cliBin} --format json supervisor-event propose --goal-id ${quotedGoal} --agent-id ${quotedAgent} --decision-json <decision.json>`,
    `${cliBin} --format json supervisor-event propose --goal-id ${quotedGoal} --agent-id ${quotedAgent} --decision-json <decision.json> --execute`,
    "```",
    "",
    "This prototype is proposal-only. Never claim an injection, handoff, discard, or",
    "session termination happened unless a host adapter exposes every required",
    "capability and appends a capability-matched `supervisor_host_receipt_v1` with",
    "authority and evidence references. A proposal record is never execution",
    "evidence. Missing capabilities leave the proposal unexecuted. Do not mutate",
    "peer claims merely to make the proposal look resolved.",
    "",
  ].join("\n");

  return {
    ok: true,
    goal_id: goalId,
    active_state: activeState,
    agent_id: agentId,
    supervisor_contract: contract,
    observe_command: observeCommand,
    task_body: taskBody,
  };
}

export function renderSupervisorObservationMarkdown(payload: JsonObject): string {
  if (!isPythonTruthy(payload.ok)) {
    const err = isPythonTruthy(payload.error) ? pythonFormatScalar(payload.error) : "unknown error";
    return [
      "# LoopX Supervisor Observation",
      "",
      "- ok: `False`",
      `- error: ${err}`,
    ].join("\n");
  }
  const warnings = Array.isArray(payload.warnings) ? payload.warnings : [];
  const lines = [
    "# LoopX Supervisor Observation",
    "",
    `- goal_id: \`${pythonFormatScalar(payload.goal_id)}\``,
    `- supervisor_agent_id: \`${pythonFormatScalar(payload.supervisor_agent_id)}\``,
    `- observed_at: \`${isPythonTruthy(payload.observed_at) ? pythonFormatScalar(payload.observed_at) : ""}\``,
    `- decision_input_complete: \`${pythonFormatScalar(payload.decision_input_complete)}\``,
    `- warning_count: \`${warnings.length}\``,
    "",
    "## Peers",
    "",
  ];
  const peers = Array.isArray(payload.peers) ? payload.peers : [];
  for (const peer of peers) {
    if (!isPlainObject(peer)) continue;
    const currentTodo = isPlainObject(peer.current_todo) ? peer.current_todo : {};
    const evidence = isPlainObject(peer.evidence) ? peer.evidence : {};
    const exec = isPlainObject(peer.execution) ? peer.execution : {};
    const execSuffix = exec.active === true ? " exec=`active`" : "";
    const todoId = isPythonTruthy(currentTodo.todo_id) ? pythonFormatScalar(currentTodo.todo_id) : "";
    const ledgerCount = isPythonTruthy(evidence.ledger_count) ? pythonFormatScalar(evidence.ledger_count) : "0";
    lines.push(
      `- \`${pythonFormatScalar(peer.agent_id)}\` state=\`${pythonFormatScalar(peer.state)}\` `
      + `todo=\`${todoId}\` evidence=\`${ledgerCount}\`${execSuffix}`,
    );
  }
  const fleet = isPlainObject(payload.peer_fleet_summary) ? payload.peer_fleet_summary : null;
  const omittedPeers = fleet ? intOrZero(fleet.omitted_peer_count) : 0;
  if (omittedPeers > 0) {
    const compaction = isPlainObject(payload.payload_compaction) ? payload.payload_compaction : null;
    const coldPath = compaction && typeof compaction.full_detail_cold_path === "string"
      ? compaction.full_detail_cold_path
      : "";
    const nextSuffix = compaction?.has_more_peers === true && coldPath
      ? `; next page: \`${coldPath}\``
      : "";
    lines.push(`- ... \`+${omittedPeers}\` additional peer(s) omitted (distressed/active peers prioritized${nextSuffix})`);
  }
  if (warnings.length > 0) {
    lines.push("", "## Warnings", "");
    for (const warning of warnings) {
      lines.push(`- \`${pythonFormatScalar(warning)}\``);
    }
    const compaction = isPlainObject(payload.payload_compaction) ? payload.payload_compaction : null;
    const omittedWarnings = compaction ? intOrZero(compaction.omitted_warning_count) : 0;
    if (omittedWarnings > 0) {
      lines.push(`- ... \`+${omittedWarnings}\` additional warning(s) omitted`);
    }
  }
  return lines.join("\n");
}

export function renderSupervisorPromptMarkdown(payload: JsonObject): string {
  if (!isPythonTruthy(payload.ok)) {
    const err = isPythonTruthy(payload.error) ? pythonFormatScalar(payload.error) : "unknown error";
    return [
      "# LoopX Supervisor Prompt",
      "",
      "- ok: `False`",
      `- error: ${err}`,
    ].join("\n");
  }
  const contract = isPlainObject(payload.supervisor_contract) ? payload.supervisor_contract : {};
  const supervised = Array.isArray(contract.supervised_agents)
    ? contract.supervised_agents.map((item) => pythonFormatScalar(item))
    : [];
  const listedPeers = supervised.slice(0, MAX_SUPERVISOR_PROMPT_LISTED_PEERS);
  const omittedPromptPeers = Math.max(0, supervised.length - listedPeers.length);
  const supervisedSummary = omittedPromptPeers > 0
    ? `${listedPeers.join(", ")} (+${omittedPromptPeers} more)`
    : listedPeers.join(", ");
  return [
    "# LoopX Supervisor Prompt",
    "",
    "- ok: `True`",
    `- goal_id: \`${pythonFormatScalar(payload.goal_id)}\``,
    `- agent_id: \`${pythonFormatScalar(payload.agent_id)}\``,
    `- supervised_agents: \`${supervisedSummary}\``,
    "- execution_mode: `proposal_only`",
    "",
    "## Task Body",
    "",
    pythonStrOrEmpty(payload.task_body),
  ].join("\n");
}

export function evaluateSupervisorPolicy(value: unknown): JsonObject {
  const request = requireJsonObject(value, "agent supervisor policy request");
  const operation = typeof request.operation === "string" ? request.operation : "";
  switch (operation) {
    case "event_log":
      return planSupervisorLog(request, normalizeSupervisorDecision);
    case "normalize_peer_supervisor":
      return {result: normalizePeerSupervisor(request.raw, request.registered_agents)};
    case "peer_supervisor_for_goal":
      return {result: peerSupervisorForGoal(request.goal)};
    case "build_peer_supervisor_contract":
      return {
        result: buildPeerSupervisorContract(
          pythonStrOrEmpty(request.goal_id),
          requireJsonObject(request.supervisor, "supervisor"),
        ),
      };
    case "build_supervisor_observation_packet":
      return {
        result: buildSupervisorObservationPacket(
          pythonStrOrEmpty(request.goal_id),
          requireJsonObject(request.supervisor, "supervisor"),
          requireJsonObject(request.status_payload, "status_payload"),
          requireJsonObject(request.evidence_logs, "evidence_logs"),
          request.peer_offset === undefined || request.peer_offset === null
            ? 0
            : (request.peer_offset as number),
          request.peer_order_digest === undefined || request.peer_order_digest === null
            ? null
            : (request.peer_order_digest as string),
        ),
      };
    case "project_supervised_peer_alerts":
      return {
        result: projectSupervisedPeerAlerts(
          requireJsonObject(request.supervisor, "supervisor"),
          pythonStrOrEmpty(request.current_agent_id),
          requireJsonObject(request.status_payload, "status_payload"),
          request.latest_runs,
        ),
      };
    case "normalize_supervisor_decision":
      return {
        result: normalizeSupervisorDecision(
          request.raw,
          requireJsonObject(request.supervisor, "supervisor"),
        ),
      };
    case "build_supervisor_prompt":
      return {
        result: buildSupervisorPrompt(
          pythonStrOrEmpty(request.goal_id),
          pythonStrOrEmpty(request.active_state),
          requireJsonObject(request.supervisor, "supervisor"),
          typeof request.cli_bin === "string" ? request.cli_bin : "loopx",
        ),
      };
    case "render_supervisor_observation_markdown":
      return {
        markdown: renderSupervisorObservationMarkdown(
          requireJsonObject(request.payload, "payload"),
        ),
      };
    case "render_supervisor_prompt_markdown":
      return {
        markdown: renderSupervisorPromptMarkdown(
          requireJsonObject(request.payload, "payload"),
        ),
      };
    default:
      throw new EffectRuntimeRequestError(`unsupported agent.supervisor.policy operation: ${operation}`);
  }
}
