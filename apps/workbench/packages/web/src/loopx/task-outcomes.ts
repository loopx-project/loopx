/**
 * Read-only task -> outcome reverse-lookup adapter backed strictly by Core's
 * `/api/chat/goal-acceptance` contract. Never fabricates links from task text
 * and explicitly separates unreadable, permission-restricted, partial-coverage,
 * and honestly unlinked states.
 */
import type { AcceptanceStatus, Observation } from './acceptance';
import { loopxApiPath } from './host-url';

export type TaskOutcomeVerificationLayer =
  | 'user_accepted'
  | 'real_usage'
  | 'formal_verified'
  | 'agent_self_review'
  | Extract<AcceptanceStatus, 'partial' | 'held'>
  | 'stale'
  | 'failed'
  | 'unverified';

export interface TaskOutcomeRequirementView {
  id: string;
  description: string;
  status: string;
  layer: TaskOutcomeVerificationLayer;
  basisCurrent: boolean | null;
  independentlyVerified: boolean;
  evidenceRefs: string[];
  recordedForAgentId: string | null;
  note: string | null;
}

export interface TaskLinkedOutcomeCounts {
  total: number;
  userAccepted: number;
  realUsage: number;
  formalVerified: number;
  agentSelfReview: number;
  stale: number;
  held: number;
  partial: number;
  failed: number;
  unverified: number;
}

export interface TaskLinkedOutcome {
  id: string;
  objective: string;
  ownerAgentId: string | null;
  ownerRegistrationMissing: boolean;
  declarationOwnerAgentId: string | null;
  todoIds: string[];
  requirements: TaskOutcomeRequirementView[];
  counts: TaskLinkedOutcomeCounts;
  primaryLayer: TaskOutcomeVerificationLayer;
  hasStaleBasis: boolean;
}

export interface TaskGateScopeSummary {
  passed: number;
  total: number;
  missingCandidate: boolean;
  missingDate: boolean;
  candidateRefs: string[];
  verifiedDates: string[];
  hasBasisMismatch: boolean;
}

export type TaskOutcomeIndexState =
  | { status: 'loading'; goalId: string; previouslyLinked?: ReadonlyMap<string, TaskOutcomeVerificationLayer | null> }
  | {
      status: 'ready';
      goalId: string;
      outcomes: TaskLinkedOutcome[];
      byTodoId: Map<string, TaskLinkedOutcome[]>;
      gateScope: TaskGateScopeSummary | null;
      partial: boolean;
      truncated: boolean;
      missingSources: string[];
    }
  | { status: 'permission_restricted'; goalId: string; detail: string | null }
  | { status: 'unavailable'; goalId: string; detail: string | null };

const ACCEPTANCE_ENDPOINT = '/api/loopx/api/chat/goal-acceptance';

const asRecord = (value: unknown): Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};

const asList = (value: unknown): unknown[] => (Array.isArray(value) ? value : []);

const asText = (value: unknown): string | null =>
  typeof value === 'string' && value.trim() ? value.trim() : null;

export function classifyRequirementLayer(rawReq: Record<string, unknown>): {
  layer: TaskOutcomeVerificationLayer;
  basisCurrent: boolean | null;
  independentlyVerified: boolean;
  evidenceRefs: string[];
  recordedForAgentId: string | null;
  note: string | null;
} {
  const status = asText(rawReq.status) ?? 'unverified';
  const review = asRecord(rawReq.agent_review);
  const conclusion = asText(review.conclusion);
  const basisCurrent = typeof review.basis_current === 'boolean' ? review.basis_current : null;
  const independentlyVerified = review.independently_verified === true;
  const evidenceRefs = asList(review.evidence_refs)
    .map(item => asText(item))
    .filter((item): item is string => Boolean(item));
  const recordedForAgentId = asText(review.recorded_for_agent_id);
  const note = asText(review.note);
  const explicitLayer = (
    asText(rawReq.verification_layer)
    ?? asText(rawReq.acceptance_layer)
  )?.toLowerCase();

  let layer: TaskOutcomeVerificationLayer;
  if (status === 'failed') {
    layer = 'failed';
  } else if (status === 'accepted') {
    if (explicitLayer === 'real_usage' || explicitLayer === 'real_world_usage') {
      layer = 'real_usage';
    } else if (explicitLayer === 'user_accepted') {
      layer = 'user_accepted';
    } else {
      // Core can return accepted from a scoped check alone, without a user decision.
      layer = 'formal_verified';
    }
  } else if (status === 'stale' || status === 'held' || status === 'partial') {
    layer = status;
  } else if (basisCurrent == null) {
    layer = 'unverified';
  } else if (independentlyVerified) {
    layer = basisCurrent === false ? 'stale' : 'formal_verified';
  } else if (conclusion === 'met') {
    layer = basisCurrent === false ? 'stale' : 'agent_self_review';
  } else {
    layer = 'unverified';
  }

  return { layer, basisCurrent, independentlyVerified, evidenceRefs, recordedForAgentId, note };
}

/** Keep the least substantiated result visible regardless of the order of linked work. */
export function taskOutcomeLayer(layers: readonly TaskOutcomeVerificationLayer[]): TaskOutcomeVerificationLayer {
  if (layers.includes('failed')) return 'failed';
  if (layers.includes('stale')) return 'stale';
  if (layers.includes('held')) return 'held';
  if (!layers.length || layers.includes('unverified')) return 'unverified';
  if (layers.includes('partial')) return 'partial';
  if (layers.includes('agent_self_review')) return 'agent_self_review';
  if (layers.includes('formal_verified')) return 'formal_verified';
  if (layers.includes('real_usage')) return 'real_usage';
  return layers.every(layer => layer === 'user_accepted') ? 'user_accepted' : 'unverified';
}

function parseGateScope(rawTree: unknown): TaskGateScopeSummary | null {
  const tree = asRecord(rawTree);
  const rawGates = asList(tree.gates);
  if (rawGates.length === 0) return null;
  let passed = 0;
  let hasBasisMismatch = false;
  let missingCandidate = false;
  let missingDate = false;
  const candidateRefs = new Set<string>();
  const verifiedDates = new Set<string>();

  for (const item of rawGates) {
    const gate = asRecord(item);
    if (gate.verdict !== 'passed') continue;
    passed += 1;
    const refs = [gate.verified_candidate_ref, ...asList(gate.verified_candidate_refs)]
      .map(value => asText(value)?.replace(/^git:/i, '').trim()).filter((ref): ref is string => Boolean(ref));
    if (!refs.length) missingCandidate = true;
    for (const ref of refs) candidateRefs.add(ref);
    const verifiedAt = asText(gate.verified_at) ?? asText(gate.last_verified_at);
    if (!verifiedAt) missingDate = true;
    else {
      const dateMatch = verifiedAt.match(/^\d{4}-\d{2}-\d{2}/);
      verifiedDates.add(dateMatch ? dateMatch[0] : verifiedAt);
    }
    const verifiedBasis = asText(gate.verified_basis_digest);
    const observedBasis = asText(gate.observed_basis_digest);
    if (verifiedBasis && observedBasis && verifiedBasis !== observedBasis) {
      hasBasisMismatch = true;
    }
  }

  return {
    passed,
    total: rawGates.length,
    missingCandidate,
    missingDate,
    candidateRefs: [...candidateRefs],
    verifiedDates: [...verifiedDates],
    hasBasisMismatch,
  };
}

export function parseTaskOutcomeIndex(
  goalId: string,
  rawPayload: unknown,
  observation?: Observation | null,
): TaskOutcomeIndexState {
  const root = asRecord(rawPayload);
  if (root.ok !== true || root.goal_id !== goalId) {
    const code = (asText(root.error_code) ?? asText(root.code) ?? '').toLowerCase();
    const message = asText(root.error) ?? asText(root.message);
    if (code === 'forbidden' || code === 'unauthorized' || code === 'permission_denied' || code === 'permission_restricted') {
      return { status: 'permission_restricted', goalId, detail: message };
    }
    return { status: 'unavailable', goalId, detail: message ?? 'Acceptance readback unavailable' };
  }

  const contract = asRecord(root.goal_acceptance_contract);
  const outcomeReq = asRecord(contract.outcome_requirements);
  // An explicitly empty contract is valid. A missing projection or a previous
  // lifetime cannot establish that a task has no links in this Goal.
  const unavailable: TaskOutcomeIndexState = { status: 'unavailable', goalId, detail: null };
  if (contract !== root.goal_acceptance_contract || ('current_lifetime' in outcomeReq && outcomeReq.current_lifetime !== true)
    || ('outcome_requirements' in contract && !Array.isArray(outcomeReq.outcomes))) return unavailable;
  const rawOutcomes = asList(outcomeReq.outcomes);
  const seen = new Set<string>();

  const outcomes: TaskLinkedOutcome[] = [];
  let incompleteLinks = false;
  const byTodoId = new Map<string, TaskLinkedOutcome[]>();

  for (const item of rawOutcomes) {
    const rawOutcome = asRecord(item);
    const id = asText(rawOutcome.id);
    // Identifiers are opaque. Trimming one can attach evidence to a different record.
    if (!id || id !== rawOutcome.id || seen.has(id) || ('todo_ids' in rawOutcome && !Array.isArray(rawOutcome.todo_ids))
      || ('work' in rawOutcome && !Array.isArray(rawOutcome.work))) return unavailable;
    seen.add(id);

    const todoIdSet = new Set<string>();
    const addLink = (value: unknown) => {
      const todoId = asText(value);
      if (todoId && todoId === value) todoIdSet.add(todoId);
      else incompleteLinks = true;
    };
    for (const tid of asList(rawOutcome.todo_ids)) addLink(tid);
    for (const item of asList(rawOutcome.work)) addLink(asRecord(item).todo_id);

    const counts: TaskLinkedOutcomeCounts = {
      total: 0,
      userAccepted: 0,
      realUsage: 0,
      formalVerified: 0,
      agentSelfReview: 0,
      stale: 0,
      partial: 0,
      held: 0,
      failed: 0,
      unverified: 0,
    };
    let hasStaleBasis = false;

    const requirements: TaskOutcomeRequirementView[] = asList(rawOutcome.requirements)
      .map(reqItem => {
        const req = asRecord(reqItem);
        const reqId = asText(req.id) ?? '';
        const info = classifyRequirementLayer(req);
        counts.total += 1;
        if (info.layer === 'user_accepted') counts.userAccepted += 1;
        else if (info.layer === 'real_usage') counts.realUsage += 1;
        else if (info.layer === 'formal_verified') counts.formalVerified += 1;
        else if (info.layer === 'agent_self_review') counts.agentSelfReview += 1;
        else counts[info.layer] += 1;
        if (info.basisCurrent === false || info.layer === 'stale') hasStaleBasis = true;
        return {
          id: reqId,
          description: asText(req.description) ?? reqId,
          status: asText(req.status) ?? 'unverified',
          layer: info.layer,
          basisCurrent: info.basisCurrent,
          independentlyVerified: info.independentlyVerified,
          evidenceRefs: info.evidenceRefs,
          recordedForAgentId: info.recordedForAgentId,
          note: info.note,
        };
      })
      .filter(req => req.id || req.description);

    const layers = requirements.map(req => req.layer);
    if (requirements.length < counts.total) layers.push('unverified');
    const parsed: TaskLinkedOutcome = {
      id,
      objective: asText(rawOutcome.objective) ?? id,
      ownerAgentId: asText(rawOutcome.owner_agent_id),
      ownerRegistrationMissing: rawOutcome.owner_registration_missing === true,
      declarationOwnerAgentId: asText(rawOutcome.declaration_owner_agent_id),
      todoIds: [...todoIdSet],
      requirements,
      counts,
      primaryLayer: taskOutcomeLayer(layers),
      hasStaleBasis,
    };
    outcomes.push(parsed);

    for (const tid of parsed.todoIds) {
      const existing = byTodoId.get(tid);
      if (existing) existing.push(parsed);
      else byTodoId.set(tid, [parsed]);
    }
  }

  const gateScope = parseGateScope(contract.acceptance_tree);
  return {
    status: 'ready',
    goalId,
    outcomes,
    byTodoId,
    gateScope,
    ...taskOutcomeCoverage(goalId, observation, incompleteLinks),
  };
}

// Scope live coverage separately from the cached Core links.
export function taskOutcomeCoverage(goalId: string, observation?: Observation | null, incompleteLinks = false) {
  const current = observation?.goalId === goalId ? observation : null;
  const missingSources = current?.missingSources ?? [];
  const truncated = current?.truncated === true;
  return {
    partial: incompleteLinks || truncated || missingSources.length > 0 || current?.coverage === 'unavailable',
    truncated,
    missingSources,
  };
}

export function linkedOutcomesForTodo(
  state: TaskOutcomeIndexState | null | undefined,
  todoId: string,
): TaskLinkedOutcome[] {
  if (!state || state.status !== 'ready' || !todoId) return [];
  return state.byTodoId.get(todoId) ?? [];
}

export async function fetchTaskOutcomeIndex(
  token: string | undefined,
  goalId: string,
  signal?: AbortSignal,
): Promise<TaskOutcomeIndexState> {
  const headers: Record<string, string> = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  let response: Response;
  try {
    response = await fetch(
      `${loopxApiPath(ACCEPTANCE_ENDPOINT)}?goal_id=${encodeURIComponent(goalId)}`,
      { headers, signal },
    );
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') throw err;
    return {
      status: 'unavailable',
      goalId,
      detail: err instanceof Error ? err.message : null,
    };
  }

  const raw = await response.json().catch(() => null);
  if (response.status === 401 || response.status === 403) {
    const rec = asRecord(raw);
    return {
      status: 'permission_restricted',
      goalId,
      detail: asText(rec.error) ?? asText(rec.message),
    };
  }
  if (!response.ok) {
    const rec = asRecord(raw);
    return {
      status: 'unavailable',
      goalId,
      detail: asText(rec.error) ?? asText(rec.message) ?? `HTTP ${response.status}`,
    };
  }

  const index = parseTaskOutcomeIndex(goalId, raw);
  if (index.status === 'ready' && !asText(asRecord(raw).provider_revision)) {
    return { status: 'unavailable', goalId, detail: null };
  }
  return index;
}
