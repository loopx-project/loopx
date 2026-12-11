import {compactPythonWhitespace} from "../coordination/python_whitespace.ts";
import type {JsonObject} from "../effect_program.ts";
import {requireJsonObject} from "../runtime_decode.ts";
import {
  decodeOptionalDeliveryOutcome,
  isMaterialDeliveryOutcome,
} from "../work_items/delivery_outcome.ts";
import {
  INTERNAL_STATE_SHAPE_PATTERNS,
  PRIVATE_TEXT_PATTERNS,
} from "./vision_checkpoint.ts";

export const GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION = "goal_artifact_lifecycle_projection_v0";
export const GLOBAL_GOAL_LIFECYCLE_BOARD_SCHEMA_VERSION = "global_goal_lifecycle_board_v0";
export const GLOBAL_GOAL_LIFECYCLE_GAP_SCHEMA_VERSION = "global_goal_lifecycle_gap_v0";

export const PHASE_STARTING = "starting";
export const PHASE_QUALIFYING = "qualifying";
export const PHASE_WAITING_OWNER = "waiting_owner";
export const PHASE_CLOSING = "closing";
export const PHASE_CLOSED = "closed";
export const UNKNOWN_PHASE = "unknown";

export const GUARD_KIND_OWNER_DECISION = "owner_decision";
export const GUARD_KIND_EVIDENCE = "evidence_precondition";
export const GAP_PROJECTION_NOT_DERIVED = "projection_not_derived";

const HTTP_URL_SURFACE = /\bhttps?:\/\/[^\s`'"<>]+/giu;
const EXTRA_LOCAL_PATH_PATTERNS: readonly RegExp[] = [
  /(?<![\w~])~[\\/](?:[^\s`'"<>]+)?/iu,
  /(?<![\w:])path:[\\/][^\s`'"<>]+/iu,
  /(?:^|[\s:=])(?:\/Users\/|\/private\/|\/tmp\/|~[\/\\])/iu,
  /\bfile:\/\//iu,
];
const TODO_AGENT_CLAIM_PATTERN = /^[a-z][a-z0-9_.:@-]{0,79}$/u;

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asMapping(value: unknown): JsonObject {
  return isPlainObject(value) ? value : {};
}

function asList(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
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

function compareCodePoint(a: string, b: string): number {
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    const cpA = a.codePointAt(i)!;
    const cpB = b.codePointAt(j)!;
    if (cpA !== cpB) {
      return cpA < cpB ? -1 : 1;
    }
    i += cpA > 0xffff ? 2 : 1;
    j += cpB > 0xffff ? 2 : 1;
  }
  return i < a.length ? 1 : j < b.length ? -1 : 0;
}

function maskHttpUrlPaths(value: string): string {
  return value.replace(HTTP_URL_SURFACE, (match) => " ".repeat(match.length));
}

function violatesArtifactPublicBoundary(text: string): boolean {
  const masked = maskHttpUrlPaths(text);
  const secretShape = INTERNAL_STATE_SHAPE_PATTERNS[0];
  const localPathShape = INTERNAL_STATE_SHAPE_PATTERNS[1];
  if (secretShape && secretShape.test(text)) return true;
  if (localPathShape && localPathShape.test(masked)) return true;
  for (const pattern of EXTRA_LOCAL_PATH_PATTERNS) {
    if (pattern.test(masked)) return true;
  }
  for (const pattern of PRIVATE_TEXT_PATTERNS) {
    if (pattern.test(text)) return true;
  }
  return false;
}

function compactSafeText(value: unknown, limit = 240): string | null {
  if (typeof value !== "string") return null;
  if (violatesArtifactPublicBoundary(value)) return null;
  const compact = compactPythonWhitespace(value);
  if (!compact) return null;
  const chars = Array.from(compact);
  const bounded = chars.length <= limit
    ? compact
    : `${chars.slice(0, Math.max(0, limit - 1)).join("").replace(/[\s\u0085\u001c-\u001f]+$/u, "")}…`;
  if (!bounded || violatesArtifactPublicBoundary(bounded)) return null;
  return bounded;
}

function boardLabel(value: unknown, limit = 120): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (!trimmed) return null;
  return compactSafeText(trimmed, limit);
}

function boardIdentity(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (!trimmed || violatesArtifactPublicBoundary(trimmed)) return null;
  return trimmed;
}

function isTerminalGoalStatus(goal: JsonObject): boolean {
  const status = pythonStrOrEmpty(goal.status).trim().toLowerCase();
  return (
    status === "closed"
    || status === "retired"
    || status === "archived"
    || status === "done"
    || status === "complete"
  );
}

function isProgressOutcome(outcome: string): boolean {
  return outcome === "outcome_progress" || outcome === "primary_goal_outcome";
}

function phaseRankIndex(phase: string): number {
  switch (phase) {
    case PHASE_WAITING_OWNER:
      return 0;
    case PHASE_QUALIFYING:
      return 1;
    case PHASE_STARTING:
      return 2;
    case PHASE_CLOSING:
      return 3;
    case PHASE_CLOSED:
      return 4;
    default:
      return 5;
  }
}

function normalizeAgentToken(value: unknown): string | null {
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
    const agent = normalizeAgentToken(raw);
    if (agent && !agents.includes(agent)) agents.push(agent);
  }
  return agents;
}

function registeredAgentIdsForGoal(goal: JsonObject): string[] {
  const candidates: unknown[] = [];
  if (isPlainObject(goal.coordination)) {
    candidates.push(goal.coordination.registered_agents);
  }
  candidates.push(goal.registered_agents);
  if (isPlainObject(goal.spawn_policy)) {
    candidates.push(goal.spawn_policy.registered_agents);
  }
  const agents: string[] = [];
  for (const candidate of candidates) {
    for (const agent of normalizeRegisteredAgents(candidate)) {
      if (!agents.includes(agent)) agents.push(agent);
    }
  }
  return agents;
}

function evidenceMilestones(history: JsonObject): JsonObject[] {
  const milestones: JsonObject[] = [];
  const seen = new Set<string>();
  for (const run of asList(history.latest_runs)) {
    const record = asMapping(run);
    if (Object.keys(record).length === 0) continue;
    let outcome: ReturnType<typeof decodeOptionalDeliveryOutcome> = null;
    try {
      outcome = decodeOptionalDeliveryOutcome(record.delivery_outcome, "delivery_outcome");
    } catch {
      continue;
    }
    if (outcome === null || !isMaterialDeliveryOutcome(outcome)) continue;
    if (seen.has(outcome)) continue;
    seen.add(outcome);
    const refSource = isPythonTruthy(record.evidence_ref)
      ? record.evidence_ref
      : isPythonTruthy(record.run_id)
        ? record.run_id
        : record.generated_at;
    const reference = compactSafeText(refSource, 120);
    milestones.push({
      id: outcome,
      label: compactSafeText(record.recommended_action, 160) ?? outcome,
      reached: isProgressOutcome(outcome),
      reached_evidence_refs: reference ? [reference] : [],
      source: "evidence",
    });
  }
  return milestones;
}

function deriveGuards(
  observation: JsonObject,
  acceptanceGaps: readonly unknown[],
  agentId: string | null,
): JsonObject[] {
  const guards: JsonObject[] = [];
  for (const rawRecord of asList(observation.guards)) {
    const record = asMapping(rawRecord);
    if (Object.keys(record).length === 0) continue;
    guards.push({
      id: compactSafeText(record.todo_id, 120) ?? "operator_gate",
      kind: GUARD_KIND_OWNER_DECISION,
      blocked: true,
      owner: compactSafeText(record.owner, 120) ?? (record.kind === "user_gate" ? "user" : "controller"),
      decision_scope: compactSafeText(record.decision_scope),
      evidence_required: isPythonTruthy(record.evidence_required),
      blocks_agent: compactSafeText(record.blocks_agent, 120),
    });
  }
  for (const rawGap of acceptanceGaps) {
    const record = asMapping(rawGap);
    if (Object.keys(record).length === 0) continue;
    const gapAgentSource = isPythonTruthy(record.agent_id) ? record.agent_id : record.owner;
    guards.push({
      id: compactSafeText(record.kind, 120) ?? "acceptance_gap",
      kind: GUARD_KIND_EVIDENCE,
      blocked: true,
      owner: "agent",
      decision_scope: null,
      evidence_required: true,
      agent_id: compactSafeText(gapAgentSource, 120) ?? compactSafeText(agentId, 120),
    });
  }
  return guards;
}

function deriveLifecyclePhase(
  goal: JsonObject,
  guards: readonly JsonObject[],
  milestones: readonly JsonObject[],
  agentSummary: JsonObject,
  work: JsonObject | null,
): string {
  if (isTerminalGoalStatus(goal)) return PHASE_CLOSED;
  if (guards.some((guard) => guard.kind === GUARD_KIND_OWNER_DECISION)) return PHASE_WAITING_OWNER;
  if (guards.length > 0 || (work !== null && work.must_attempt === true)) return PHASE_QUALIFYING;
  const openCount = agentSummary.open_count;
  if (typeof openCount !== "number" || !Number.isInteger(openCount)) {
    return milestones.length > 0 || guards.length > 0 ? PHASE_QUALIFYING : PHASE_STARTING;
  }
  if (milestones.length === 0 && openCount === 0) return PHASE_STARTING;
  const unreached = milestones.some((milestone) => milestone.reached !== true);
  if (openCount === 0 && !unreached) return PHASE_CLOSING;
  return PHASE_QUALIFYING;
}

function deriveNextTransitions(
  goal: JsonObject,
  phase: string,
  guards: readonly JsonObject[],
  milestones: readonly JsonObject[],
  work: JsonObject | null,
  observation: JsonObject,
): JsonObject[] {
  const blocking = guards.filter((guard) => isPythonTruthy(guard.blocked));
  if (isTerminalGoalStatus(goal)) return [];
  const lane = work !== null ? compactSafeText(work.lane, 120) : null;
  const obligation = work !== null ? compactSafeText(work.next_action) : null;
  if (blocking.length > 0) {
    return [
      {
        target_phase: phase,
        precondition: blocking.some((guard) => guard.kind === GUARD_KIND_OWNER_DECISION)
          ? "resolve the open owner decision"
          : "produce the required evidence",
        reason_codes: ["guard_open"],
      },
    ];
  }
  if (lane) {
    return [
      {
        target_phase: PHASE_QUALIFYING,
        precondition: obligation ?? "advance the selected lane",
        reason_codes: ["work_lane_selected"],
      },
    ];
  }
  if (milestones.some((milestone) => milestone.reached !== true)) {
    return [
      {
        target_phase: PHASE_QUALIFYING,
        precondition: "reach the unreached acceptance milestones with evidence",
        reason_codes: ["milestone_unreached"],
      },
    ];
  }
  if (phase === PHASE_CLOSING) {
    const unobserved: string[] = [];
    for (const source of asList(observation.missing_sources)) {
      const text = compactSafeText(source, 60);
      if (text) unobserved.push(text);
    }
    const precondition = unobserved.length > 0
      ? `verify the declared acceptance with its existing owner; this readout could not observe ${unobserved.join(", ")}`
      : "verify the declared acceptance with its existing owner";
    return [
      {
        target_phase: PHASE_CLOSING,
        precondition,
        reason_codes: ["no_open_agent_work", "acceptance_unverified"],
      },
    ];
  }
  return [];
}

export function projectGoalArtifactLifecycle(value: unknown): JsonObject {
  const request = requireJsonObject(value, "goal artifact lifecycle request");
  const goalId = pythonStrOrEmpty(request.goal_id);
  const goalRecord = asMapping(request.goal);
  const agentSummary = asMapping(request.agent_todo_summary);
  const history = asMapping(request.history);
  const observation = asMapping(request.observation);
  const work = isPlainObject(request.work_observation) ? request.work_observation : null;
  const agentId = typeof request.agent_id === "string" ? request.agent_id : null;
  const rawGaps = request.acceptance_gaps === null || request.acceptance_gaps === undefined
    ? asList(observation.acceptance_gaps)
    : asList(request.acceptance_gaps).filter((gap) => Object.keys(asMapping(gap)).length > 0);

  const milestones = evidenceMilestones(history);
  const guards = deriveGuards(observation, rawGaps, agentId);
  const phase = deriveLifecyclePhase(goalRecord, guards, milestones, agentSummary, work);
  return {
    schema_version: GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION,
    goal_id: compactSafeText(goalId, 120) ?? "unknown",
    lifecycle_phase: phase,
    milestones,
    guards,
    next_transitions: deriveNextTransitions(goalRecord, phase, guards, milestones, work, observation),
  };
}

function isLifecycleProjection(value: unknown): value is JsonObject {
  const projection = asMapping(value);
  return (
    projection.schema_version === GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION
    && Array.isArray(projection.milestones)
  );
}

function buildBoardGoalRow(goalId: string, projection: JsonObject, status: JsonObject): JsonObject {
  const guards = asList(projection.guards)
    .map(asMapping)
    .filter((guard) => Object.keys(guard).length > 0);
  const openGuards = guards.filter((guard) => guard.blocked === true);
  const milestones = asList(projection.milestones)
    .map(asMapping)
    .filter((milestone) => Object.keys(milestone).length > 0);
  const reached = milestones.filter((milestone) => milestone.reached === true);
  const transitions = asList(projection.next_transitions)
    .map(asMapping)
    .filter((transition) => Object.keys(transition).length > 0);

  const seenGuards = new Set<string>();
  const openGuardRows: Array<{id: string; kind: string; owner: string}> = [];
  for (const guard of openGuards) {
    const row = {
      id: boardLabel(guard.id, 120) ?? "unnamed_guard",
      kind: boardLabel(guard.kind, 60) ?? "unknown",
      owner: boardLabel(guard.owner, 120) ?? "unowned",
    };
    const key = JSON.stringify([row.id, row.kind, row.owner]);
    if (seenGuards.has(key)) continue;
    seenGuards.add(key);
    openGuardRows.push(row);
  }

  const phase = boardLabel(projection.lifecycle_phase, 40) ?? UNKNOWN_PHASE;
  const reachedIds: string[] = [];
  for (const item of reached) {
    const label = boardLabel(item.id, 60);
    if (label && !reachedIds.includes(label)) {
      reachedIds.push(label);
    }
  }

  let nextTransition: JsonObject | null = null;
  if (transitions.length > 0) {
    const first = transitions[0]!;
    const reasonCodes: string[] = [];
    for (const rawCode of asList(first.reason_codes)) {
      const code = boardLabel(rawCode, 60);
      if (code) reasonCodes.push(code);
    }
    nextTransition = {
      target_phase: boardLabel(first.target_phase, 40) ?? UNKNOWN_PHASE,
      precondition: boardLabel(first.precondition),
      reason_codes: reasonCodes,
    };
  }

  return {
    goal_id: goalId,
    goal_status: boardLabel(status.status, 40),
    activation_state: boardLabel(status.activation_state, 40),
    lifecycle_phase: phase,
    projection_status: "derived",
    milestones_reached_count: reachedIds.length,
    milestones_total_count: milestones.length,
    milestones_reached: reachedIds,
    guards_open_count: openGuardRows.length,
    guards_open: openGuardRows,
    next_transition: nextTransition,
  };
}

export function projectGlobalGoalLifecycleBoard(value: unknown): JsonObject {
  const request = requireJsonObject(value, "global goal lifecycle board request");
  const rawLimit = typeof request.limit === "number" && Number.isFinite(request.limit)
    ? Math.trunc(request.limit)
    : 50;
  const boundedLimit = Math.max(1, rawLimit);
  const status = asMapping(request.status_payload);
  const runHistory = asMapping(status.run_history);
  let goals = asList(runHistory.goals)
    .map(asMapping)
    .filter((goal) => Object.keys(goal).length > 0);

  const memberGoalIdsRaw = request.member_goal_ids;
  if (Array.isArray(memberGoalIdsRaw)) {
    const memberSet = new Set<string>(memberGoalIdsRaw.map((id) => String(id)));
    goals = goals.filter(
      (goal) => boardIdentity(goal.id) === null || memberSet.has(String(goal.id)),
    );
  }

  const rows: JsonObject[] = [];
  const gaps: JsonObject[] = [];
  const scopedGoalIds = new Set<string>();
  let unidentified = 0;

  const agentScopeRequested = request.agent_id !== null && request.agent_id !== undefined;
  const requestedAgents = agentScopeRequested ? normalizeRegisteredAgents(request.agent_id) : [];

  for (const goal of goals) {
    const goalId = boardIdentity(goal.id);
    if (goalId) {
      if (!agentScopeRequested) {
        scopedGoalIds.add(goalId);
      } else {
        const goalAgents = registeredAgentIdsForGoal(goal);
        if (requestedAgents.some((agent) => goalAgents.includes(agent))) {
          scopedGoalIds.add(goalId);
        }
      }
    }
    if (!goalId) {
      unidentified += 1;
      continue;
    }
    const projection = goal.artifact_lifecycle;
    if (!isLifecycleProjection(projection)) {
      gaps.push({
        schema_version: GLOBAL_GOAL_LIFECYCLE_GAP_SCHEMA_VERSION,
        goal_id: goalId,
        projection_status: "unavailable",
        reason: GAP_PROJECTION_NOT_DERIVED,
      });
      continue;
    }
    rows.push(buildBoardGoalRow(goalId, projection, goal));
  }

  rows.sort((a, b) => {
    const rankDiff = phaseRankIndex(String(a.lifecycle_phase ?? "")) - phaseRankIndex(String(b.lifecycle_phase ?? ""));
    if (rankDiff !== 0) return rankDiff;
    return compareCodePoint(String(a.goal_id ?? ""), String(b.goal_id ?? ""));
  });

  const phaseCounts: Record<string, number> = {};
  for (const row of rows) {
    const phase = String(row.lifecycle_phase ?? "");
    phaseCounts[phase] = (phaseCounts[phase] ?? 0) + 1;
  }

  const knownPhases = [PHASE_WAITING_OWNER, PHASE_QUALIFYING, PHASE_STARTING, PHASE_CLOSING, PHASE_CLOSED];
  const extraPhases = Object.keys(phaseCounts)
    .filter((phase) => !knownPhases.includes(phase))
    .sort(compareCodePoint);
  const rollupPhases = [
    ...knownPhases.filter((phase) => (phaseCounts[phase] ?? 0) > 0),
    ...extraPhases,
  ];
  const phasesSummary = rollupPhases.map((phase) => ({
    lifecycle_phase: phase,
    goal_count: phaseCounts[phase] ?? 0,
    goal_ids: rows
      .filter((row) => row.lifecycle_phase === phase)
      .map((row) => String(row.goal_id)),
  }));

  const guardRollup = new Map<string, {kind: string; owner: string; blocked: Set<string>}>();
  const milestoneRollup = new Map<string, Set<string>>();
  for (const row of rows) {
    const goalId = String(row.goal_id);
    for (const guard of asList(row.guards_open) as Array<{kind: string; owner: string}>) {
      const key = JSON.stringify([guard.kind, guard.owner]);
      let entry = guardRollup.get(key);
      if (!entry) {
        entry = {kind: guard.kind, owner: guard.owner, blocked: new Set<string>()};
        guardRollup.set(key, entry);
      }
      entry.blocked.add(goalId);
    }
    for (const milestone of asList(row.milestones_reached) as string[]) {
      let reached = milestoneRollup.get(milestone);
      if (!reached) {
        reached = new Set<string>();
        milestoneRollup.set(milestone, reached);
      }
      reached.add(goalId);
    }
  }

  const guardsSummary = [...guardRollup.values()]
    .sort((a, b) => {
      const countDiff = b.blocked.size - a.blocked.size;
      if (countDiff !== 0) return countDiff;
      const kindDiff = compareCodePoint(a.kind, b.kind);
      if (kindDiff !== 0) return kindDiff;
      return compareCodePoint(a.owner, b.owner);
    })
    .map(({kind, owner, blocked}) => ({
      kind,
      owner,
      blocked_goal_count: blocked.size,
      blocked_goal_ids: [...blocked].sort(compareCodePoint),
    }));

  const milestonesSummary = [...milestoneRollup.entries()]
    .sort(([a], [b]) => compareCodePoint(a, b))
    .map(([milestoneId, reached]) => ({
      milestone_id: milestoneId,
      reached_goal_count: reached.size,
      reached_goal_ids: [...reached].sort(compareCodePoint),
    }));

  const wantedSet = new Set<string>();
  for (const phase of asList(request.phases)) {
    if (isPythonTruthy(phase)) wantedSet.add(String(phase));
  }
  const pageRows = rows.filter(
    (row) =>
      (!agentScopeRequested || scopedGoalIds.has(String(row.goal_id)))
      && (wantedSet.size === 0 || wantedSet.has(String(row.lifecycle_phase))),
  );
  const pageGaps = gaps.filter(
    (gap) => !agentScopeRequested || scopedGoalIds.has(String(gap.goal_id)),
  );
  const returnedRows = pageRows.slice(0, boundedLimit);

  return {
    schema_version: GLOBAL_GOAL_LIFECYCLE_BOARD_SCHEMA_VERSION,
    summary: {
      goals_inspected: rows.length + gaps.length + unidentified,
      goals_with_projection: rows.length,
      goals_without_projection: gaps.length,
      goals_without_identity: unidentified,
      agent_scope_goal_count: agentScopeRequested ? scopedGoalIds.size : rows.length + gaps.length,
      filtered_goal_count: pageRows.length,
      returned_goal_count: returnedRows.length,
      blocked_goal_count: rows.filter((row) => (row.guards_open_count as number) > 0).length,
      phase_counts: phaseCounts,
      truncated: pageRows.length > returnedRows.length,
      phase_filter: [...wantedSet].sort(compareCodePoint),
      agent_filter: [...requestedAgents],
      agent_scope_requested: agentScopeRequested,
    },
    phases: phasesSummary,
    guards: guardsSummary,
    milestones: milestonesSummary,
    goals: returnedRows,
    gaps: pageGaps,
    complete: gaps.length === 0 && unidentified === 0,
  };
}
