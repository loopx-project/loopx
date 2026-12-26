/**
 * TypeScript single-authority policy for `peer_agent_directory_v0` packet
 * construction, work-block projection, rollup ordering, scope/limitations, and paging.
 */

import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {todoResumeDependency} from "../todos/resume_condition.ts";
import {isProfileAction, nativeProfilePreference} from "../todos/profile_ranking.ts";

export const PEER_AGENT_DIRECTORY_SCHEMA_VERSION = "peer_agent_directory_v0";
export const PEER_AGENT_DIRECTORY_SCOPE = "goal_registered_agents";
export const MAX_DIRECTORY_ROWS = 24;
export const MAX_ROLLUP_AGENTS = 8;

export const LIMITATION_PRESENCE_PROVIDER_UNAVAILABLE = "presence_provider_unavailable";
export const LIMITATION_PRESENCE_IS_ADVISORY = "presence_is_advisory";
export const LIMITATION_LEASE_STATE_NOT_PROJECTED = "lease_state_not_projected";
export const LIMITATION_CALLER_IDENTITY_NOT_SUPPLIED = "caller_identity_not_supplied";
export const LIMITATION_ROWS_TRUNCATED = "rows_truncated_at_cap";
export const LIMITATION_ROUTE_CANDIDATE_WITHHELD = "route_candidate_withheld";

export const GAP_AUDIENCE_NOT_AUTHORIZED = "audience_not_authorized";

export const CLAIM_AGE_SUSPECTED_STALE = "suspected_stale";
export const CLAIM_AGE_FRESH = "fresh";
export const CLAIM_AGE_UNKNOWN = "unknown";

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asRecord(value: unknown): JsonObject {
  return isPlainObject(value) ? value : {};
}

function asArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function nonEmptyStr(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function isEmptyCollectionOrNull(value: unknown): boolean {
  if (value === null || value === undefined) {
    return true;
  }
  if (Array.isArray(value)) {
    return value.length === 0;
  }
  if (isPlainObject(value)) {
    return Object.keys(value).length === 0;
  }
  return false;
}

export function projectedExecutionFacts(projectionValue: unknown): JsonObject | null {
  const projection = asRecord(projectionValue);
  const summary = asRecord(projection.source_summary);
  if (summary.execution_facts_collected !== true) {
    return null;
  }
  const facts: JsonObject = {};
  for (const rawRow of asArray(projection.agents)) {
    const row = asRecord(rawRow);
    const agentId = typeof row.agent_id === "string" ? row.agent_id.trim() : "";
    const execution = row.execution;
    if (agentId && isPlainObject(execution)) {
      facts[agentId] = {...execution};
    }
  }
  return facts;
}

export function buildWorkBlock(row: JsonObject): JsonObject | null {
  const todoId = nonEmptyStr(row.todo_id);
  if (!todoId) {
    return null;
  }
  const claimedBy = nonEmptyStr(row.claimed_by);
  const hintState = nonEmptyStr(row.stale_hint_state);
  const updatedAt = nonEmptyStr(row.todo_updated_at);
  let claimAgeState = CLAIM_AGE_UNKNOWN;
  if (hintState === CLAIM_AGE_SUSPECTED_STALE) {
    claimAgeState = CLAIM_AGE_SUSPECTED_STALE;
  } else if (claimedBy && updatedAt) {
    claimAgeState = CLAIM_AGE_FRESH;
  }

  const candidate: JsonObject = {
    todo_id: nonEmptyStr(row.normalized_todo_id) ?? todoId,
    todo_status: nonEmptyStr(row.todo_status) ?? "unknown",
    lease_status: nonEmptyStr(row.lease_status),
    lease_scope: nonEmptyStr(row.lease_status) ? "agent" : null,
    lease_expired: typeof row.lease_expired === "boolean" ? row.lease_expired : null,
    task_class: nonEmptyStr(row.task_class),
    action_kind: nonEmptyStr(row.action_kind),
    priority: nonEmptyStr(row.priority),
    claimed: Boolean(claimedBy),
    claimed_by: claimedBy,
    claim_age_state: claimAgeState,
    last_activity_at: nonEmptyStr(row.last_activity_at),
    title: nonEmptyStr(row.title),
  };

  const work: JsonObject = {};
  for (const [key, value] of Object.entries(candidate)) {
    if (value !== null && value !== undefined && value !== "") {
      work[key] = value;
    }
  }
  return work;
}

export function buildDirectoryRollup(rows: readonly JsonObject[], maxRollupAgents = MAX_ROLLUP_AGENTS): JsonObject {
  const needsDecision: string[] = [];
  const staleClaims: string[] = [];
  const unclaimed: string[] = [];
  for (const row of rows) {
    const agentId = nonEmptyStr(row.agent_id);
    if (!agentId) {
      continue;
    }
    const work = asRecord(row.work);
    if (work.todo_status === "blocked") {
      needsDecision.push(agentId);
    }
    if (work.claim_age_state === CLAIM_AGE_SUSPECTED_STALE) {
      staleClaims.push(agentId);
    }
    if (!work.claimed) {
      unclaimed.push(agentId);
    }
  }
  return {
    basis: "typed_work_state_only",
    assigns_work: false,
    needs_decision: needsDecision.slice(0, maxRollupAgents),
    stale_claims: staleClaims.slice(0, maxRollupAgents),
    without_claim: unclaimed.slice(0, maxRollupAgents),
    counts: {
      needs_decision: needsDecision.length,
      stale_claims: staleClaims.length,
      without_claim: unclaimed.length,
    },
  };
}

const TRANSFER_GUIDANCE =
  "Start with handoff inspect. Confirm receiver acceptance, artifact, checks and return path before handoff prepare. " +
  "For leased work stop the old executor and verify authorized task-lease transfer --transfer-claim. " +
  "The receiver inspects and runs handoff adopt with current proof. Verify ownership before resuming.";

export function buildPeerAgentDirectoryPacket(params: JsonObject): JsonObject {
  const resolvedGoal = nonEmptyStr(params.resolved_goal);
  const caller = nonEmptyStr(params.caller);
  const cursorValue = nonEmptyStr(params.cursor_value);
  const collectedAt = typeof params.collected_at === "string" ? params.collected_at : "";
  const registeredIds = new Set(
    asArray(params.registered_ids).filter((entry): entry is string => typeof entry === "string"),
  );
  const factsPresent = params.facts_present === true;
  const factAgentIds = new Set(
    asArray(params.fact_agent_ids).filter((entry): entry is string => typeof entry === "string"),
  );
  const maxDirectoryRows =
    typeof params.max_directory_rows === "number" && Number.isInteger(params.max_directory_rows)
      ? params.max_directory_rows
      : MAX_DIRECTORY_ROWS;
  const maxRollupAgents =
    typeof params.max_rollup_agents === "number" && Number.isInteger(params.max_rollup_agents)
      ? params.max_rollup_agents
      : MAX_ROLLUP_AGENTS;

  const rawRows = asArray(params.sanitized_rows).filter(isPlainObject);
  const sourceSummary = asRecord(params.source_summary);

  const limitations: string[] = [
    LIMITATION_PRESENCE_PROVIDER_UNAVAILABLE,
    LIMITATION_PRESENCE_IS_ADVISORY,
  ];
  const factsMissingForPage =
    factsPresent &&
    rawRows.some((row) => {
      const rawId = typeof row.raw_agent_id === "string" ? row.raw_agent_id.trim() : "";
      return !factAgentIds.has(rawId);
    });
  if (!factsPresent || factsMissingForPage) {
    limitations.push(LIMITATION_LEASE_STATE_NOT_PROJECTED);
  }

  const gaps: JsonObject[] = [];
  if (caller && !registeredIds.has(caller)) {
    gaps.push({
      kind: GAP_AUDIENCE_NOT_AUTHORIZED,
      detail: "caller_agent_id_is_not_registered_for_this_goal",
      caller_agent_id: caller,
    });
  }
  if (!caller) {
    limitations.push(LIMITATION_CALLER_IDENTITY_NOT_SUPPLIED);
  }

  const rows: JsonObject[] = [];
  let droppedAtCap = 0;
  let withheldRouteCandidates = 0;
  for (const row of rawRows) {
    const agentId = nonEmptyStr(row.agent_id);
    if (!agentId) {
      continue;
    }
    if (gaps.length > 0) {
      break;
    }
    if (rows.length >= maxDirectoryRows) {
      droppedAtCap += 1;
      continue;
    }
    const work = buildWorkBlock(row);
    if (work && caller && resolvedGoal && row.todo_goal_id === resolvedGoal &&
        registeredIds.has(agentId) && work.claimed_by === agentId && row.normalized_todo_id) {
      const refs = asArray(row.record_refs).filter((ref): ref is string => typeof ref === "string");
      if (refs.length) work.record_refs = refs;
      if (work.todo_status === "blocked" || work.todo_status === "deferred") {
        const dependency = todoResumeDependency(row.resume_when);
        if (dependency) work.resume_dependency = dependency;
      }
    }
    const withheldCount =
      typeof row.withheld_route_candidates === "number" && Number.isInteger(row.withheld_route_candidates)
        ? row.withheld_route_candidates
        : 0;
    withheldRouteCandidates += withheldCount;

    const directoryRow: JsonObject = {
      agent_id: agentId,
      registered: registeredIds.has(agentId),
      agent_model: nonEmptyStr(row.agent_model),
      work,
      observation_refs: asArray(row.observation_refs).filter((entry): entry is string => typeof entry === "string"),
      delivery_refs: asArray(row.delivery_refs).filter((entry): entry is string => typeof entry === "string"),
      peer_route: isPlainObject(row.peer_route) ? row.peer_route : {},
    };

    const filtered: JsonObject = {};
    for (const [key, value] of Object.entries(directoryRow)) {
      if (key === "agent_id" || key === "registered" || key === "work" || !isEmptyCollectionOrNull(value)) {
        filtered[key] = value;
      }
    }
    rows.push(filtered);
  }

  const registeredCount = registeredIds.size;
  const rawDiagnosticCount = sourceSummary.diagnostic_agent_count;
  const diagnosticCount =
    typeof rawDiagnosticCount === "number" && Number.isInteger(rawDiagnosticCount)
      ? rawDiagnosticCount
      : 0;
  const sourceCount = registeredCount + diagnosticCount;
  const omitted = gaps.length === 0 ? Math.max(0, sourceCount - rows.length) : droppedAtCap;
  if (omitted > 0) {
    limitations.push(LIMITATION_ROWS_TRUNCATED);
  }
  if (withheldRouteCandidates > 0) {
    limitations.push(LIMITATION_ROUTE_CANDIDATE_WITHHELD);
  }

  const rawSelectedCount = sourceSummary.selected_agent_count;
  let moreRowsFollow = false;
  if (rows.length > 0 && gaps.length === 0) {
    if (typeof rawSelectedCount === "number" && Number.isInteger(rawSelectedCount)) {
      moreRowsFollow = rawSelectedCount > rows.length;
    } else if (cursorValue === null) {
      moreRowsFollow = sourceCount > rows.length;
    }
  }
  const nextCursor = moreRowsFollow ? String(rows[rows.length - 1].agent_id) : null;

  let callerMembership = "local_surface";
  if (caller && registeredIds.has(caller)) {
    callerMembership = "registered_agent";
  } else if (caller) {
    callerMembership = "unregistered_agent";
  }

  const packet: JsonObject = {
    ok: true,
    schema_version: PEER_AGENT_DIRECTORY_SCHEMA_VERSION,
    goal_id: resolvedGoal,
    collected_at: collectedAt,
    scope: {
      mode: PEER_AGENT_DIRECTORY_SCOPE,
      caller_agent_id: caller,
      caller_membership: callerMembership,
      scope_basis: "goal_registry",
      gaps,
    },
    rows,
    row_count: rows.length,
    omitted_row_count: omitted,
    registered_agent_count: registeredCount,
    cursor: cursorValue,
    next_cursor: nextCursor,
    presence_coverage: {
      provider: null,
      state: "unavailable",
      note:
        "presence answers 'runnable now'; no presence provider is " +
        "registered for this Goal, so rows carry registry identity and " +
        "durable work state only",
    },
    authority: {
      observation_grants: [],
      writes: false,
      scheduler: false,
      note: "observation and delivery grant no claim, lease, priority or work edit",
    },
    limitations,
  };
  if (caller && resolvedGoal && rows.some(row => row.registered && row.agent_id !== caller)) {
    packet.collaboration = {
      inspect: "Check claimed_by and todo list --goal-id <goal> --todo-id <id>, then task-lease inspect for that Todo. " +
        "Only work.record_refs point to this Todo's records. Lease, last_activity_at and row references span tasks. Stale or missing evidence cannot authorize takeover.",
      request: "Where authorized, check manager-inbox status --goal-id <goal> --agent-id <receiver> --related-todo-id <id>. " +
        "For authorized same-host help or review use manager-inbox request --help or bound request_peer. " +
        "Verify delivery, returned evidence and requester acceptance separately.",
      transfer: TRANSFER_GUIDANCE,
      ...(rows.some(row => asRecord(asRecord(row.work).resume_dependency).kind === "pr_merged") ? {
        revision: "A PR dependency identifies a wait only. Check the live repository, branch and head. " +
          "If an authorized local candidate differs, reconcile with the author before retrying. " +
          "Only the published revision can enter independent PR review.",
      } : {}),
    };
  }
  if (diagnosticCount > 0) {
    packet.diagnostic_agent_count = diagnosticCount;
  }
  if (rows.length > 0) {
    packet.rollup = buildDirectoryRollup(rows, maxRollupAgents);
  }
  return packet;
}

/** A registry-only explanation of hypothetical work. No live Todo, lease,
 * actor authentication or configuration grant is inferred from a name. */
function explainRouting(params: JsonObject): JsonObject {
  const agent = nonEmptyStr(params.caller);
  const goal = nonEmptyStr(params.resolved_goal);
  const action = nonEmptyStr(params.action_kind);
  if (!agent || !goal || params.registered !== true || !action || !isProfileAction(action)) {
    throw new EffectRuntimeRequestError("routing requires a registered peer and one action kind");
  }
  const profile = params.profile === null ? null : asRecord(params.profile);
  if (profile && profile.agent_id !== agent) {
    throw new EffectRuntimeRequestError("routing profile does not match registered peer");
  }
  const classOnly = profile ? {default_task_classes: profile.default_task_classes ?? []} : null;
  function rank(task_class: string) {
    const item = {action_kind: action, task_class};
    return {...nativeProfilePreference(item, profile),
      rank_without_action_preferences: nativeProfilePreference(item, classOnly).rank};
  }
  return {
    ok: true, schema_version: "agent_routing_guidance_v0", goal_id: goal, agent_id: agent,
    action_kind: action, profile_considered: profile !== null, within_claim_bucket_only: true,
    ranking: {advancement_task: rank("advancement_task"), continuous_monitor: rank("continuous_monitor")},
    authority: {authenticates_caller: false, writes: false, scheduler: false, grants: []},
    guidance: {
      selection: "Within the same claim bucket, 0 prefers, 1 is neutral and 2 deprioritizes. " +
        "The comparison keeps class defaults. Eligibility and obligations still apply.",
      method: "Change your method in Vision/path_delta within existing commitments. Keep the bound Turn and its settlement.",
      preferences: "Propose a preferred_action_kinds or avoid_action_kinds diff to the registry owner. " +
        "Check configure-goal --help before previewing. --agent-profile-json replaces the whole profile. " +
        "A registered ID or task lease grants no configuration write.",
      transfer: params.has_peers === true
        ? TRANSFER_GUIDANCE
        : "No other registered peer in this Goal. Retain the work until a receiver accepts and ownership is verified.",
      acceptance: "For a user correction to acceptance, preserve cumulative requirements with authorized goal-acceptance refine.",
      objective: "Only direct user changes to shared purpose or lasting duties call for goal-acceptance prepare-objective. " +
        "Only the owner may apply it. Each peer reviews its own work before adopt-objective.",
    },
  };
}

export function evaluateAgentDirectoryPolicy(params: JsonObject): JsonObject {
  const operation = typeof params.operation === "string" ? params.operation : "";
  switch (operation) {
    case "routing":
      return {result: explainRouting(params)};
    case "projected_execution_facts":
      return {result: projectedExecutionFacts(params.projection)};
    case "build_packet":
      return {result: buildPeerAgentDirectoryPacket(params)};
    default:
      throw new EffectRuntimeRequestError(`unsupported agent directory operation: ${operation}`);
  }
}
