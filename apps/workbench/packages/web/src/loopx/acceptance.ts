/**
 * Goal acceptance as the core owns it: outcome requirements, the configured checks and their last receipt,
 * the read-only observation (gaps, guards, next action) and the one write path (`/api/chat/goal-acceptance`).
 * Everything here is readback. The core decides what is accepted; this module never infers more than it says.
 */
import {
  parseAcceptanceTree, parseMountedVerifyTree, type AcceptanceTreeView, type GateNodeView, type MountedVerifyTreeView,
} from '../../../daemon/src/adapters/loopx/acceptance-tree';
import { ActionError } from './actions';
import { loopxApiPath } from './host-url';

export {
  gateVerificationMismatch, parseMountedVerifyTree, summarizeGateCandidateScope, PAIRED_ABBA_VARIANCE_THRESHOLD,
  type AcceptanceTreeView, type GateCandidateScopeSummary, type GateNodeView,
  type MetricNodeView, type MetricPointView, type MountedPackView, type MountedSuiteView,
  type MountedVerifyTreeView, type OwnerGateView, type TurnGuidanceView,
} from '../../../daemon/src/adapters/loopx/acceptance-tree';

export type AcceptanceStatus = 'unverified' | 'stale' | 'failed' | 'partial' | 'accepted' | 'held';
export type OracleState = 'unverified' | 'recorded' | 'current' | 'stale' | 'failed' | 'unavailable';
export type VerificationLayer = AcceptanceStatus | 'agent_self_review';

export interface OutcomeWorkLink {
  todoId: string;
  status: string;
}

export interface OutcomeRequirement {
  id: string;
  description: string;
  status: AcceptanceStatus;
  /** The agent's own review, when it wrote one. Never an independent check. */
  review: {
    conclusion: 'met' | 'unmet' | 'uncertain';
    note: string;
    evidenceRefs?: string[];
    recordedForAgentId?: string | null;
    basisCurrent?: boolean | null;
    independentlyVerified?: boolean | null;
  } | null;
}
export interface Outcome {
  id: string;
  objective: string;
  requirements: OutcomeRequirement[];
  openWork: number;
  ownerAgentId?: string | null;
  declarationOwnerAgentId?: string;
  ownerRegistrationMissing?: boolean;
  todoIds?: string[];
  workItems?: OutcomeWorkLink[];
  incompleteLinks?: boolean;
  historical?: boolean;
}

export interface Criterion { id: string; description: string; oracleState: OracleState | null }
export interface CheckResult { criterionId: string; passed: boolean; exitCode: number | null }
export interface Receipt { operationId: string; contractRevision: number; contractDigest: string; todoId: string | null; results: CheckResult[] }

/** Checks the owner configured. Absent when only the default outcome requirements exist. */
export interface Checks {
  outcomeId?: string;
  revision: number;
  digest: string;
  objective: string;
  status: AcceptanceStatus;
  scope: 'goal' | 'all_advancement' | 'selected_work' | null;
  criteria: Criterion[];
  receipt: Receipt | null;
}

export interface Contract {
  lifecycleState: string | null;
  outcomes: Outcome[];
  historicalOutcomes?: Outcome[];
  checks: Checks | null;
  acceptanceTree?: AcceptanceTreeView;
}

/** All Goal views count the same gate verdicts. A receipt is not a Goal completion. */
export function gateCounts(tree: AcceptanceTreeView) {
  let passed = 0, failed = 0;
  for (const gate of tree.gates) {
    if (gate.verdict === 'passed') passed++;
    if (gate.verdict === 'failed') failed++;
  }
  const total = tree.gates.length;
  return { total, passed, failed, unverified: total - passed - failed };
}

export interface AcceptanceTreeReadAttempt {
  readonly id: number;
  readonly actionEpoch: number;
}

/**
 * Orders the empty responses that can clear a tree. Non-empty trees are separately
 * monotonic by native revision, so a slow older response can never regress the card.
 * An empty response clears only while it is still the latest read and no write began
 * or finished after that read started.
 */
export interface AcceptanceTreeReadArbiter {
  beginRead(): AcceptanceTreeReadAttempt;
  beginAction(): void;
  endAction(): void;
  canClear(attempt: AcceptanceTreeReadAttempt): boolean;
  recordClear(attempt: AcceptanceTreeReadAttempt): void;
  isSupersededByClear(attempt: AcceptanceTreeReadAttempt): boolean;
  actionChanged(attempt: AcceptanceTreeReadAttempt): boolean;
}

export function createAcceptanceTreeReadArbiter(): AcceptanceTreeReadArbiter {
  let latestReadId = 0;
  let latestClearedReadId = 0;
  let latestClearedActionEpoch = -1;
  let actionEpoch = 0;
  let actionsInFlight = 0;
  return {
    beginRead: () => ({ id: ++latestReadId, actionEpoch }),
    beginAction: () => { actionsInFlight++; actionEpoch++; },
    endAction: () => { actionsInFlight = Math.max(0, actionsInFlight - 1); actionEpoch++; },
    canClear: attempt => actionsInFlight === 0
      && attempt.id === latestReadId
      && attempt.actionEpoch === actionEpoch,
    recordClear: attempt => {
      if (attempt.id >= latestClearedReadId) {
        latestClearedReadId = attempt.id;
        latestClearedActionEpoch = attempt.actionEpoch;
      }
    },
    isSupersededByClear: attempt =>
      latestClearedActionEpoch === actionEpoch && attempt.id < latestClearedReadId,
    actionChanged: attempt => attempt.actionEpoch !== actionEpoch,
  };
}

/** Keep the newest native tree when concurrent reads/actions resolve out of order. */
export function mergeAcceptanceReadback(
  previous: Readback | null,
  incoming: Readback,
  options: { allowEmptyTree?: boolean; discardStaleRead?: boolean } = {},
): Readback {
  const previousTree = previous?.contract?.acceptanceTree;
  const nextTree = incoming.contract?.acceptanceTree;
  // A GET launched before a write may resolve after that write returned. If its tree
  // is not strictly newer, none of its provider/contract fields may replace the write basis.
  if (options.discardStaleRead && previous && (!previousTree
    ? !nextTree
    : !nextTree || nextTree.revision <= previousTree.revision)) {
    return previous;
  }
  // A lower native revision also predates the outcome rows and check receipt in this read.
  // Equal revisions can carry a fresh verification without changing the tree.
  if (!previousTree) return incoming;
  if (nextTree) return nextTree.revision < previousTree.revision ? previous : incoming;
  if (options.allowEmptyTree) return incoming;
  const base = incoming.contract ?? previous?.contract;
  if (!base || !previousTree) return incoming;
  return {
    ...incoming,
    // The preserved tree and its write revision stay one consistent basis. A late older
    // provider revision must not become the expected revision for the next Owner action.
    providerRevision: previous.providerRevision,
    contract: { ...base, acceptanceTree: previousTree },
  };
}
export interface Gap { reason: string | null; resolutionHint: string | null; evidenceRequired: string | null; owner: string | null; failedChecks: number }
export interface Guard { reason: string | null; evidenceRequired: string | null; scope: string | null; todoId: string | null }
export interface Observation {
  goalId: string;
  coverage: 'partial' | 'unavailable';
  missingSources: string[];
  truncated: boolean;
  gaps: Gap[];
  guards: Guard[];
  nextAction: string | null;
  historicalCount: number;
  contract: Contract | null;
}

export interface Readback {
  goalId: string;
  providerRevision: string;
  contract: Contract | null;
  mountedVerifyTree?: MountedVerifyTreeView | null;
}

const record = (v: unknown): Record<string, unknown> => (typeof v === 'object' && v !== null && !Array.isArray(v) ? v as Record<string, unknown> : {});
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const text = (v: unknown): string | null => (typeof v === 'string' && v.trim() ? v : null);
const STATUSES: AcceptanceStatus[] = ['unverified', 'stale', 'failed', 'partial', 'accepted', 'held'];
const status = (v: unknown): AcceptanceStatus => STATUSES.includes(v as AcceptanceStatus) ? v as AcceptanceStatus : 'unverified';

// Declaration and work rows describe the same links. Preserve valid IDs without
// inventing a task from a padded identifier or picking a winner by array order.
function parseOutcomeLinks(outcome: Record<string, unknown>, current: boolean) {
  // A recreated Goal can reuse IDs from a historical declaration.
  if (!current) return { incompleteLinks: true, openWork: 0 };
  let incomplete = (outcome.work !== undefined && !Array.isArray(outcome.work))
    || (outcome.todo_ids !== undefined && !Array.isArray(outcome.todo_ids));
  const ids = new Set<string>();
  const states = new Map<string, string>();
  function addId(raw: unknown) {
    const id = text(raw);
    if (!id || id !== id.trim()) {
      incomplete = true;
      return null;
    }
    ids.add(id);
    return id;
  }
  for (const id of list(outcome.todo_ids)) addId(id);
  for (const item of list(outcome.work)) {
    const row = record(item);
    const id = addId(row.todo_id);
    if (!id) continue;
    const state = text(row.status) ?? 'unknown';
    const previous = states.get(id);
    states.set(id, previous === undefined || previous === state ? state : 'unknown');
  }
  const workItems = Array.from(states, ([todoId, status]) => ({ todoId, status }));
  return {
    openWork: workItems.filter(w => w.status === 'open' || w.status === 'blocked' || w.status === 'deferred').length,
    ...(incomplete ? { incompleteLinks: true } : {}),
    ...(ids.size ? { todoIds: [...ids] } : {}),
    ...(workItems.length ? { workItems } : {}),
  };
}

function parseOutcomes(raw: unknown): Pick<Contract, 'outcomes' | 'historicalOutcomes'> {
  const declaration = record(raw);
  // Older observations can carry a recorded owner without a roster. Never infer
  // registration or substitute the original declarer for the assigned owner.
  const current = !('current_lifetime' in declaration) || declaration.current_lifetime === true;
  const outcomes = list(declaration.outcomes).map(o => {
    const outcome = record(o);
    const ownerAgentId = current && text(outcome.owner_agent_id);
    const origin = current && text(outcome.declaration_owner_agent_id);
    return {
      id: String(outcome.id ?? ''),
      ...(!current ? { historical: true } : {}),
      objective: text(outcome.objective) ?? '',
      requirements: list(outcome.requirements).map(r => {
        const req = record(r), review = record(req.agent_review);
        const c = review.conclusion;
        const conclusion: 'met' | 'unmet' | 'uncertain' | null = c === 'met' || c === 'unmet' || c === 'uncertain' ? c : null;
        const evidenceRefs = list(review.evidence_refs).map(text).filter((ref): ref is string => ref !== null);
        const recordedForAgentId = text(review.recorded_for_agent_id);
        const basisCurrent = !current ? false : typeof review.basis_current === 'boolean' ? review.basis_current : null;
        const independentlyVerified = typeof review.independently_verified === 'boolean' ? review.independently_verified : null;
        return {
          id: String(req.id ?? ''), description: text(req.description) ?? '', status: status(!current && req.status === 'accepted' ? 'stale' : req.status),
          review: conclusion ? {
            conclusion,
            note: text(review.note) ?? '',
            ...(evidenceRefs.length > 0 ? { evidenceRefs } : {}),
            ...(recordedForAgentId ? { recordedForAgentId } : {}),
            ...(basisCurrent !== null ? { basisCurrent } : {}),
            ...(independentlyVerified !== null ? { independentlyVerified } : {}),
          } : null,
        };
      }),
      ...parseOutcomeLinks(outcome, current),
      ...(ownerAgentId ? { ownerAgentId } : {}),
      ...(ownerAgentId && outcome.owner_registration_missing === true ? { ownerRegistrationMissing: true } : {}),
      ...(origin && origin !== ownerAgentId ? { declarationOwnerAgentId: origin } : {}),
    };
  }).filter(o => o.id);
  // Only the current declaration can contribute to progress, suggestions or fallback gates.
  return current || !outcomes.length ? { outcomes } : { outcomes: [], historicalOutcomes: outcomes };
}

// Core already scopes each status to the outcome, requirement and covered work.
// A check ID alone can match requirements in several unrelated outcomes.
export function requirementVerificationLayer(req: OutcomeRequirement): VerificationLayer {
  if (req.status !== 'unverified') return req.status;
  if (req.review?.conclusion === 'met') {
    if (req.review.basisCurrent === false) return 'stale';
    if (req.review.basisCurrent === true) return 'agent_self_review';
  }
  return 'unverified';
}

export function outcomeAccepted({ requirements }: Outcome): boolean {
  return requirements.length > 0 && requirements.every(req => req.status === 'accepted');
}

export function summarizeOutcomeRequirements(outcomes: readonly Outcome[]) {
  const counts = {
    totalOutcomes: outcomes.length, totalRequirements: 0, outcomesWithGaps: 0, outcomesAllAccepted: 0,
    accepted: 0, failed: 0, held: 0, stale: 0, partial: 0, unverified: 0,
    agentSelfReportedMet: 0, historicalMet: 0, unknownBasisMet: 0,
  };
  for (const outcome of outcomes) {
    const { requirements } = outcome;
    if (!requirements.length) continue;
    if (outcomeAccepted(outcome)) counts.outcomesAllAccepted++;
    else counts.outcomesWithGaps++;
    counts.totalRequirements += requirements.length;
    for (const { status, review } of requirements) {
      counts[status]++;
      if (status !== 'unverified' || review?.conclusion !== 'met') continue;
      if (review.basisCurrent === true) counts.agentSelfReportedMet++;
      else if (review.basisCurrent === false) counts.historicalMet++;
      else counts.unknownBasisMet++;
    }
  }
  return counts;
}

// Work availability is independent of acceptance. Only complete links can prove a negative.
export function outcomeWorkGroup(outcome: Outcome): 'open' | 'waiting' | 'ended' | 'unknown' {
  const work = outcome.workItems ?? [];
  if (work.some(item => item.status === 'open')) return 'open';
  if (!work.length || outcome.incompleteLinks
    || outcome.todoIds?.some(id => !work.some(item => item.todoId === id))
    || work.some(item => !['done', 'blocked', 'deferred'].includes(item.status))) return 'unknown';
  return work.every(item => item.status === 'done') ? 'ended' : 'waiting';
}

function outcomePriorityRank(outcome: Outcome): number {
  // Historical rows keep declaration order, even when a former pass is stale.
  if (outcome.historical) return 8;
  const rows = outcome.requirements;
  const gap = priorityGap(rows);
  if (!gap) return 7;
  if (gap.rank < 3) return gap.rank;
  return { open: 3, waiting: 4, unknown: 5, ended: 6 }[outcomeWorkGroup(outcome)];
}

function requirementRank(req: OutcomeRequirement): number {
  if (req.status === 'failed') return 0;
  if (req.status === 'held' || req.status === 'stale' || req.status === 'partial') return 1;
  // Historical feedback stays readable but cannot promote an old gap above active work.
  if (req.review?.basisCurrent === true && req.review.conclusion !== 'met') return 2;
  return 3;
}

/** Keep the first requirement at the highest priority, including for Home navigation. */
export function priorityGap(rows: readonly OutcomeRequirement[]) {
  let gap: { requirement: OutcomeRequirement; rank: number } | undefined;
  for (const requirement of rows) {
    if (requirement.status === 'accepted') continue;
    const rank = requirementRank(requirement);
    if (!gap || rank < gap.rank) gap = { requirement, rank };
    if (rank === 0) break;
  }
  return gap;
}

/** Order outcomes by failures, held/stale checks, unmet gaps, and active work first; verified outcomes sort last. */
export function prioritizeOutcomes(outcomes: readonly Outcome[]): Outcome[] {
  return outcomes
    .map((outcome, index) => ({ outcome, index, rank: outcomePriorityRank(outcome) }))
    .sort((a, b) => a.rank - b.rank || a.index - b.index)
    .map(entry => entry.outcome);
}

/** Reverse lookup from a Todo ID to linked outcomes; returns empty honestly when no association exists. */
export function outcomesForTodo(outcomes: readonly Outcome[], todoId: string): Outcome[] {
  const query = todoId.trim().toLowerCase();
  if (!query) return [];
  return outcomes.filter(outcome =>
    (outcome.todoIds ?? []).some(id => id.toLowerCase().includes(query))
    || (outcome.workItems ?? []).some(item => item.todoId.toLowerCase().includes(query)),
  );
}

/** A check may narrow an existing positive result only within its declared outcome.
 * Core owns work coverage. A matching technical pass cannot promote a requirement. */
function boundCriterion(outcome: Outcome, req: OutcomeRequirement, checks: Checks | null) {
  return checks?.outcomeId === outcome.id && req.description
    ? checks.criteria.find(c => c.id === req.id && c.description === req.description)
    : undefined;
}

// The displayed gate ID can be scoped or reassigned. Navigation retains the original pair.
export type ProjectedGate = GateNodeView & { requirement?: { outcomeId: string; requirementId: string } };

/** Distinguish fallback gate IDs for requirements with the same local ID.
 * Native IDs exclude '/', so scoped display IDs cannot shadow an owner gate. */
function requirementGateIds(outcomes: readonly Outcome[], checks: Checks | null) {
  const seen = new Set(checks?.criteria.map(c => c.id));
  const repeated = new Set<string>();
  for (const out of outcomes) {
    for (const req of out.requirements) {
      if (seen.has(req.id)) repeated.add(req.id);
      seen.add(req.id);
    }
  }
  const ids = new Map<OutcomeRequirement, string>();
  for (const out of outcomes) {
    for (const req of out.requirements) {
      const scoped = repeated.has(req.id) && !boundCriterion(out, req, checks);
      ids.set(req, scoped ? out.id + '/' + req.id : req.id);
    }
  }
  return ids;
}

/** Outcome shortcuts support navigation but are not additional technical checks. */
export function technicalAcceptanceTree(tree: AcceptanceTreeView | null): AcceptanceTreeView | null {
  if (!tree) return null;
  const gates = tree.gates.filter((gate: ProjectedGate) => !gate.requirement || gate.addedBy === 'owner');
  if (gates.length === tree.gates.length) return tree;
  return gates.length ? { ...tree, gates } : null;
}

/** Unified AcceptanceTree read model: prefers native `acceptance_tree` and seamlessly projects legacy checks/outcomes into compact `GateNodeView`s so UI renders a single unified model. */
export function resolveAcceptanceTreeView(contract: Contract | null | undefined): AcceptanceTreeView | null {
  if (!contract) return null;
  if (contract.acceptanceTree) return contract.acceptanceTree;
  const checks = contract.checks;
  const criteria = checks ? criterionStates(checks) : [];
  const gates = criteria.map(c => fallbackGate(c.id, c.description || c.id, c.state, 'owner'));
  const byId = new Map(gates.map(g => [g.id, g]));
  const ids = requirementGateIds(contract.outcomes, checks);
  const shared = new Set<string>();
  for (const [req, id] of ids) if (id !== req.id) shared.add(req.id);
  for (const out of contract.outcomes) {
    for (const req of out.requirements) {
      const id = ids.get(req)!;
      const gate = byId.get(id);
      const requirement = { outcomeId: out.id, requirementId: req.id };
      const label = req.description || req.id;
      if (gate) {
        gate.requirement = requirement;
        if (gate.verdict === 'passed') gate.verdict = gateVerdict(req.status);
        if (shared.has(req.id)) gate.title = out.id + ' · ' + label;
        continue;
      }
      gates.push({ ...fallbackGate(id, id === req.id ? label : out.id + ' · ' + label, req.status, 'cold_start'), requirement });
    }
  }
  if (gates.length === 0) return null;
  return {
    revision: contract.checks?.revision ?? 1,
    objective: contract.checks?.objective ?? contract.outcomes[0]?.objective ?? '',
    firstScreenMode: 'compact_gates',
    activeTier: 'default_on',
    pairedAbbaActive: false,
    outOfTreeSealActive: false,
    l4BranchingActive: false,
    milestoneStatus: gates.every(g => g.verdict === 'passed') ? 'gates_verified' : 'cold_start_ready',
    gates,
    metrics: [],
    pendingOwnerGate: null,
  };
}

function gateVerdict(state: AcceptanceStatus): GateNodeView['verdict'] {
  return state === 'accepted' ? 'passed' : state === 'failed' ? 'failed' : 'unverified';
}

function fallbackGate(id: string, title: string, state: AcceptanceStatus, addedBy: GateNodeView['addedBy']): ProjectedGate {
  return {
    id, title, addedBy, tier: 'default_on',
    verdict: gateVerdict(state),
    thresholdLabel: null, counterexampleRef: null, sealedHoldout: false, externalPackId: null,
  };
}

/** The contract as the owner supplies it; `{}` (nothing declared) is a contract with nothing in it, not an error. */
export function parseContract(raw: unknown): Contract | null {
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) return null;
  const c = record(raw);
  const acceptanceTree = parseAcceptanceTree(c.acceptance_tree);
  let checks: Checks | null = null;
  if (Array.isArray(c.criteria)) {
    const v = record(c.verification);
    const scope = record(c.scope).kind;
    const outcomeId = text(c.outcome_id);
    checks = {
      ...(outcomeId ? { outcomeId } : {}),
      revision: Number(c.revision ?? 0), digest: String(c.digest ?? ''), objective: text(c.objective) ?? '', status: status(c.status),
      scope: scope === 'goal' || scope === 'all_advancement' || scope === 'selected_work' ? scope : null,
      criteria: c.criteria.map(item => {
        const crit = record(item), oracle = record(crit.oracle);
        return { id: String(crit.id ?? ''), description: text(crit.description) ?? '', oracleState: typeof oracle.state === 'string' ? oracle.state as OracleState : null };
      }),
      receipt: typeof v.operation_id === 'string' ? {
        operationId: v.operation_id, contractRevision: Number(v.contract_revision ?? 0), contractDigest: String(v.contract_digest ?? ''),
        todoId: text(v.todo_id),
        results: list(v.results).map(r => { const x = record(r); return { criterionId: String(x.criterion_id ?? ''), passed: x.passed === true, exitCode: typeof x.exit_code === 'number' ? x.exit_code : null }; }),
      } : null,
    };
  }
  const { outcomes, historicalOutcomes } = parseOutcomes(c.outcome_requirements);
  if (checks?.outcomeId) {
    const states = new Map(criterionStates(checks).map(row => [row.id, row.state]));
    for (const outcome of outcomes) {
      if (outcome.id !== checks.outcomeId) continue;
      for (const req of outcome.requirements) {
        if (req.status !== 'accepted') continue;
        req.status = boundCriterion(outcome, req, checks) ? states.get(req.id) ?? 'unverified' : 'unverified';
      }
    }
  }
  return {
    lifecycleState: text(c.lifecycle_state),
    outcomes,
    ...(historicalOutcomes ? { historicalOutcomes } : {}),
    checks,
    ...(acceptanceTree ? { acceptanceTree } : {}),
  };
}

export function parseObservation(raw: unknown): Observation | null {
  const o = record(raw);
  if (o.schema_version !== 'goal_acceptance_observation_projection_v0' || typeof o.goal_id !== 'string') return null;
  return {
    goalId: o.goal_id,
    coverage: o.coverage === 'unavailable' ? 'unavailable' : 'partial',
    missingSources: list(o.missing_sources).filter((s): s is string => typeof s === 'string'),
    truncated: o.truncated === true,
    gaps: list(o.acceptance_gaps).map(g => {
      const gap = record(g), parts = record(gap.component_checks);
      return { reason: text(gap.reason), resolutionHint: text(gap.resolution_hint), evidenceRequired: text(gap.evidence_required), owner: text(gap.owner), failedChecks: Object.values(parts).filter(v => v === false).length };
    }),
    guards: list(o.guards).map(g => { const x = record(g); return { reason: text(x.reason), evidenceRequired: text(x.evidence_required), scope: text(x.decision_scope), todoId: text(x.todo_id) }; }),
    nextAction: text(o.next_action),
    historicalCount: list(o.historical_progress).length,
    contract: o.coverage === 'unavailable' ? null : parseContract(o.goal_acceptance_contract),
  };
}

/**
 * One criterion's state from the last receipt. A receipt only counts for the contract revision it ran against;
 * a check run against one task is partial, a stale or failed oracle overrides a pass.
 */
export function criterionStates(checks: Checks): Array<Criterion & { state: AcceptanceStatus }> {
  const receipt = checks.receipt;
  const same = checks.revision > 0 && !!checks.digest && receipt?.contractRevision === checks.revision
    && receipt.contractDigest === checks.digest;
  const results = new Map(receipt?.results.map(r => [r.criterionId, r.passed]));
  return checks.criteria.map(c => {
    let state: AcceptanceStatus = 'unverified';
    if (checks.status === 'held') state = 'held';
    else if (checks.status !== 'unverified' && receipt && results.has(c.id)) {
      if (checks.status === 'stale' || !same) state = 'stale';
      else if (results.get(c.id) === false) state = 'failed';
      else if (receipt.todoId !== null || checks.status === 'partial') state = 'partial';
      else state = 'accepted';
    }
    if ((state === 'accepted' || state === 'partial') && c.oracleState) {
      if (c.oracleState === 'stale') state = 'stale';
      else if (c.oracleState === 'failed') state = 'failed';
      else if (c.oracleState !== 'current') state = 'unverified';
    }
    return { ...c, state };
  });
}

/** What to say about the checks as a whole: an "accepted" that has gone stale or failed underneath is not accepted. */
export function displayStatus(checks: Checks): AcceptanceStatus {
  if (checks.status !== 'accepted' && checks.status !== 'partial') return checks.status;
  const states = criterionStates(checks).map(c => c.state);
  if (states.includes('failed')) return 'failed';
  if (states.includes('stale')) return 'stale';
  if (states.includes('unverified')) return 'unverified';
  if (states.includes('partial')) return 'partial';
  return checks.status;
}

// ---------------------------------------------------------------- the core

async function call<T>(token: string | undefined, path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(loopxApiPath(path), {
    ...init,
    headers: { Authorization: `Bearer ${token ?? ''}`, ...(init.body ? { 'Content-Type': 'application/json' } : {}) },
  });
  const json = await res.json().catch(() => ({})) as Record<string, unknown>;
  if (!res.ok) throw new ActionError(res.status, typeof json.error_code === 'string' ? json.error_code : `http_${res.status}`, typeof json.error === 'string' ? json.error : `HTTP ${res.status}`);
  return json as T;
}

const ACCEPTANCE = '/api/loopx/api/chat/goal-acceptance';

function parseReadback(goalId: string, raw: Record<string, unknown>): Readback {
  if (raw.ok !== true || typeof raw.provider_revision !== 'string' || raw.goal_id !== goalId) throw new ActionError(502, 'acceptance_source_changed', 'Acceptance answered for another Goal');
  if (!raw.provider_revision.trim()) throw new ActionError(502, 'acceptance_source_changed', 'Missing acceptance revision');
  const mountedVerifyTree = parseMountedVerifyTree(raw.mounted_verify_tree);
  return {
    goalId,
    providerRevision: raw.provider_revision,
    contract: parseContract(raw.goal_acceptance_contract),
    ...(mountedVerifyTree ? { mountedVerifyTree } : {}),
  };
}

export const readAcceptance = (token: string | undefined, goalId: string, signal?: AbortSignal): Promise<Readback> =>
  call<Record<string, unknown>>(token, `${ACCEPTANCE}?goal_id=${encodeURIComponent(goalId)}`, { signal }).then(raw => parseReadback(goalId, raw));

export type AcceptanceOperation = 'verify' | 'clear-checks';

/** Run the owner's checks (on this machine) or remove the check configuration. The revision is the one just read; a changed source is refused. */
export const operateAcceptance = (token: string | undefined, goalId: string, action: AcceptanceOperation, providerRevision: string): Promise<Readback> =>
  call<Record<string, unknown>>(token, ACCEPTANCE, {
    method: 'POST',
    body: JSON.stringify({
      goal_id: goalId, action, expected_provider_revision: providerRevision,
      ...(action === 'verify' ? {} : { operation_id: `acceptance-ui:${crypto.randomUUID?.() ?? `${Date.now()}-${Math.random()}`}` }),
    }),
  }).then(raw => parseReadback(goalId, raw));

/** Owner-only adjudication of an Agent's blocked AcceptanceTree relaxation/redefinition request. */
export const resolveTreeOwnerGate = (
  token: string | undefined,
  goalId: string,
  decision: 'approve' | 'reject',
  providerRevision: string,
): Promise<Readback> =>
  call<Record<string, unknown>>(token, ACCEPTANCE, {
    method: 'POST',
    body: JSON.stringify({
      goal_id: goalId,
      action: 'resolve-tree-gate',
      expected_provider_revision: providerRevision,
      operation_id: `acceptance-tree-gate:${decision}:${crypto.randomUUID?.() ?? `${Date.now()}-${Math.random()}`}`,
      document: { decision },
    }),
  }).then(raw => parseReadback(goalId, raw));

/** Owner-only action binding all locally mounted external L2/L3 VerifyTree packs as Tier-3 GateNodes on this Goal's AcceptanceTree. */
export const bindMountedVerifyTreePacks = (
  token: string | undefined,
  goalId: string,
  providerRevision: string,
): Promise<Readback> =>
  call<Record<string, unknown>>(token, ACCEPTANCE, {
    method: 'POST',
    body: JSON.stringify({
      goal_id: goalId,
      action: 'bind-mounted-packs',
      expected_provider_revision: providerRevision,
      operation_id: `acceptance-bind-packs:${crypto.randomUUID?.() ?? `${Date.now()}-${Math.random()}`}`,
    }),
  }).then(raw => parseReadback(goalId, raw));

/** Owner or authenticated caller initializes a deterministic zero-regex AcceptanceTree skeleton (or structured nodes). */
export const bootstrapGoalAcceptanceTree = (
  token: string | undefined,
  goalId: string,
  providerRevision: string,
  document: Record<string, unknown> = {},
): Promise<Readback> =>
  call<Record<string, unknown>>(token, ACCEPTANCE, {
    method: 'POST',
    body: JSON.stringify({
      goal_id: goalId,
      action: 'bootstrap-tree',
      expected_provider_revision: providerRevision,
      operation_id: `acceptance-bootstrap-tree:${crypto.randomUUID?.() ?? `${Date.now()}-${Math.random()}`}`,
      document,
    }),
  }).then(raw => parseReadback(goalId, raw));

/** Execute the Goal's AcceptanceTree leaves (`check_argv`, `measure_argv` with auto-ABBA escalation, and optional mounted external packs). */
export const runGoalAcceptanceTree = (
  token: string | undefined,
  goalId: string,
  providerRevision: string,
  options: { run_mounted_packs?: boolean; pack_ids?: string[] } = {},
): Promise<Readback> =>
  call<Record<string, unknown>>(token, ACCEPTANCE, {
    method: 'POST',
    body: JSON.stringify({
      goal_id: goalId,
      action: 'run-tree',
      expected_provider_revision: providerRevision,
      operation_id: `acceptance-run-tree:${crypto.randomUUID?.() ?? `${Date.now()}-${Math.random()}`}`,
      document: options,
    }),
  }).then(raw => parseReadback(goalId, raw));

/** A check plan an agent prepared: nothing runs until the person applies it. */
export interface PreparedPlan {
  proposalId: string;
  objective: string;
  scope: 'goal' | 'all_advancement' | 'selected_work' | null;
  selectedTasks: number;
  criteria: Array<{ id: string; description: string; command: string; outputs: string[] }>;
}

/** The newest applicable `goal.acceptance.check` proposal for this Goal. Two with the same creation time are ambiguous and count as none. */
export function pickPreparedPlan(proposals: unknown[], goalId: string): PreparedPlan | null {
  const own = proposals.map(record).filter(p => p.action_kind === 'goal.acceptance.check'
    && record(p.context).kind === 'goal' && record(p.context).goal_id === goalId && record(p.normalized_parameters).goal_id === goalId)
    .sort((a, b) => String(b.created_at ?? '').localeCompare(String(a.created_at ?? '')));
  const p = own[0];
  if (!p || (own[1] && own[1].created_at === p.created_at)) return null;
  if (p.permission_classification !== 'local_command_execution' || !['preview_ready', 'deferred'].includes(String(p.status))
    || p.gate || p.error || !list(p.available_transitions).includes('apply')) return null;
  const params = record(p.normalized_parameters);
  const given = record(params.document);
  const doc = given.outcome_id === undefined ? given : record(params.resolved_document);
  const criteria = list(doc.criteria).map(c => {
    const crit = record(c);
    return {
      id: String(crit.id ?? ''), description: text(crit.description) ?? '',
      command: list(crit.validation_argv).map(a => JSON.stringify(String(a))).join(' '),
      outputs: list(record(crit.oracle).output_refs).filter((r): r is string => typeof r === 'string'),
    };
  });
  const objective = text(doc.objective);
  if (!objective || !criteria.length || criteria.some(c => !c.command)) return null;
  const scope = record(doc.scope);
  return {
    proposalId: String(p.proposal_id), objective,
    scope: scope.kind === 'goal' || scope.kind === 'all_advancement' || scope.kind === 'selected_work' ? scope.kind : null,
    selectedTasks: list(scope.todo_ids).length, criteria,
  };
}

export const readPreparedPlan = (token: string | undefined, goalId: string, signal?: AbortSignal): Promise<PreparedPlan | null> =>
  call<{ proposals?: unknown[] }>(token, `/api/loopx/api/actions?goal_id=${encodeURIComponent(goalId)}`, { signal }).then(r => pickPreparedPlan(r.proposals ?? [], goalId));

/** Adopt the plan and run its checks: the core saves it, then verifies. Anything but "applied" is an error. */
export async function adoptPlan(token: string | undefined, proposalId: string): Promise<void> {
  const r = await call<{ proposal?: { status?: string } }>(token, `/api/loopx/api/actions/${encodeURIComponent(proposalId)}/apply`, { method: 'POST', body: '{}' });
  if (r.proposal?.status !== 'applied') throw new ActionError(409, 'plan_changed', 'The prepared plan changed');
}
