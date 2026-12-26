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
  parseMountedVerifyTree, PAIRED_ABBA_VARIANCE_THRESHOLD, type AcceptanceTreeView, type GateNodeView,
  type MetricNodeView, type MetricPointView, type MountedPackView, type MountedSuiteView,
  type MountedVerifyTreeView, type OwnerGateView, type TurnGuidanceView,
} from '../../../daemon/src/adapters/loopx/acceptance-tree';

export type AcceptanceStatus = 'unverified' | 'stale' | 'failed' | 'partial' | 'accepted' | 'held';
export type OracleState = 'unverified' | 'recorded' | 'current' | 'stale' | 'failed' | 'unavailable';

export interface OutcomeRequirement {
  id: string;
  description: string;
  status: AcceptanceStatus;
  /** The agent's own review, when it wrote one. Never an independent check. */
  review: { conclusion: 'met' | 'unmet' | 'uncertain'; note: string } | null;
}
export interface Outcome { id: string; objective: string; requirements: OutcomeRequirement[]; openWork: number }

export interface Criterion { id: string; description: string; oracleState: OracleState | null }
export interface CheckResult { criterionId: string; passed: boolean; exitCode: number | null }
export interface Receipt { operationId: string; contractRevision: number; contractDigest: string; todoId: string | null; results: CheckResult[] }

/** Checks the owner configured. Absent when only the default outcome requirements exist. */
export interface Checks {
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
  const keepPrevious = Boolean(previousTree) && (
    (!nextTree && options.allowEmptyTree !== true)
    || (nextTree !== undefined && previousTree!.revision > nextTree.revision)
  );
  if (!keepPrevious) return incoming;
  const base = incoming.contract ?? previous?.contract;
  if (!base || !previousTree) return incoming;
  // The response-local index cannot follow a tree retained from another read.
  const { outcomeResponsibility: _index, ...rest } = incoming;
  return {
    ...rest,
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

interface HandoffClaim {
  outcomeId: string;
  todoId: string;
  claimedBy: string;
  /** Only Core can establish absence. A claim never attests to a live execution. */
  registrationMissing?: true;
}
interface MemberOutcomes {
  handoffClaims?: HandoffClaim[];
  registeredOwnerOf: string[];
  missingOwnerOf: string[];
  handoffOriginOf: string[];
}
interface OutcomeOwner {
  handoffClaims?: HandoffClaim[];
  agentId: string;
  registrationMissing: boolean;
  handoffOrigin: string | null;
}
export interface OutcomeResponsibility {
  byAgent: ReadonlyMap<string, MemberOutcomes>;
  byOutcome: ReadonlyMap<string, OutcomeOwner>;
}

export interface Readback {
  /** Absent means unknown. Registration alone proves neither a claim nor acceptance. */
  outcomeResponsibility?: OutcomeResponsibility;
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

function parseOutcomes(raw: unknown): Outcome[] {
  return list(record(raw).outcomes).map(o => {
    const outcome = record(o);
    return {
      id: String(outcome.id ?? ''),
      objective: text(outcome.objective) ?? '',
      requirements: list(outcome.requirements).map(r => {
        const req = record(r), review = record(req.agent_review);
        const c = review.conclusion;
        const conclusion: 'met' | 'unmet' | 'uncertain' | null = c === 'met' || c === 'unmet' || c === 'uncertain' ? c : null;
        return {
          id: String(req.id ?? ''), description: text(req.description) ?? '', status: status(req.status),
          review: conclusion ? { conclusion, note: text(review.note) ?? '' } : null,
        };
      }),
      openWork: list(outcome.work).filter(w => record(w).status !== 'done').length,
    };
  }).filter(o => o.id);
}

/** Unified AcceptanceTree read model: prefers native `acceptance_tree` and seamlessly projects legacy checks/outcomes into compact `GateNodeView`s so UI renders a single unified model. */
export function resolveAcceptanceTreeView(contract: Contract | null | undefined): AcceptanceTreeView | null {
  if (!contract) return null;
  if (contract.acceptanceTree) return contract.acceptanceTree;
  const gates: GateNodeView[] = [];
  const seen = new Set<string>();
  if (contract.checks) {
    for (const c of criterionStates(contract.checks)) {
      seen.add(c.id);
      gates.push({
        id: c.id,
        title: c.description || c.id,
        tier: 'default_on',
        verdict: c.state === 'accepted' ? 'passed' : c.state === 'failed' ? 'failed' : 'unverified',
        thresholdLabel: null,
        counterexampleRef: null,
        sealedHoldout: false,
        externalPackId: null,
        addedBy: 'owner',
      });
    }
  }
  for (const out of contract.outcomes) {
    for (const req of out.requirements) {
      if (seen.has(req.id)) continue;
      seen.add(req.id);
      gates.push({
        id: req.id,
        title: req.description || req.id,
        tier: 'default_on',
        verdict: req.status === 'accepted' ? 'passed' : req.status === 'failed' ? 'failed' : 'unverified',
        thresholdLabel: null,
        counterexampleRef: null,
        sealedHoldout: false,
        externalPackId: null,
        addedBy: 'cold_start',
      });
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

/** The contract as the owner supplies it; `{}` (nothing declared) is a contract with nothing in it, not an error. */
export function parseContract(raw: unknown): Contract | null {
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) return null;
  const c = record(raw);
  const outcomes = parseOutcomes(c.outcome_requirements);
  const acceptanceTree = parseAcceptanceTree(c.acceptance_tree);
  let checks: Checks | null = null;
  if (Array.isArray(c.criteria)) {
    const v = record(c.verification);
    const scope = record(c.scope).kind;
    checks = {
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
  return {
    lifecycleState: text(c.lifecycle_state),
    outcomes,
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
    contract: parseContract(o.goal_acceptance_contract),
  };
}

/**
 * One criterion's state from the last receipt. A receipt only counts for the contract revision it ran against;
 * a check run against one task is partial, a stale or failed oracle overrides a pass.
 */
export function criterionStates(checks: Checks): Array<Criterion & { state: AcceptanceStatus }> {
  const receipt = checks.receipt;
  const same = receipt?.contractRevision === checks.revision && receipt.contractDigest === checks.digest;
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

/** Only join Core's explicit claim facts to open work on the same handoff.
 * Stage edges before indexing so malformed claims cannot poison either lookup. */
function indexHandoffClaims(outcomes: unknown[], byAgent: Map<string, MemberOutcomes>, byOutcome: Map<string, OutcomeOwner>) {
  const claims = new Map<string, HandoffClaim[]>();
  for (const value of outcomes) {
    const row = record(value);
    if (!Array.isArray(row.handoff_claims) || !row.declaration_owner_agent_id) continue;
    const outcomeId = text(row.id);
    if (!outcomeId) continue;
    const linked = new Set(list(row.todo_ids));
    const open = new Map<unknown, boolean>();
    for (const work of list(row.work)) {
      const { todo_id, status } = record(work);
      open.set(todo_id, !open.has(todo_id) && status === 'open');
    }
    for (const entry of row.handoff_claims) {
      const { todo_id, claimed_by, owner_registration_missing: missing } = record(entry);
      const todoId = text(todo_id), claimedBy = text(claimed_by);
      if (!todoId || !linked.has(todoId) || !open.get(todoId) || !claimedBy || claimedBy === row.owner_agent_id
        || (missing !== undefined && missing !== true)) continue;
      const group = claims.get(todoId) ?? [];
      group.push({ outcomeId, todoId, claimedBy, ...(missing ? { registrationMissing: true } : {}) });
      claims.set(todoId, group);
    }
  }
  for (const group of claims.values()) {
    const { claimedBy, registrationMissing } = group[0];
    const member: MemberOutcomes = byAgent.get(claimedBy) ?? { registeredOwnerOf: [], missingOwnerOf: [], handoffOriginOf: [] };
    if (new Set(group.map(c => c.outcomeId)).size !== group.length
      || group.some(c => c.claimedBy !== claimedBy || c.registrationMissing !== registrationMissing)
      || (registrationMissing ? member.registeredOwnerOf.length : member.missingOwnerOf.length)) continue;
    byAgent.set(claimedBy, member);
    for (const claim of group) {
      const owner = byOutcome.get(claim.outcomeId)!;
      (owner.handoffClaims ??= []).push(claim);
      (member.handoffClaims ??= []).push(claim);
    }
  }
}

/** Decode both directions from one full Core response. Never repair partial
 * membership with Todo assignees, declaration history or a cached roster. */
function parseOutcomeResponsibility(raw: Record<string, unknown>): OutcomeResponsibility | undefined {
  const declaration = record(record(raw.goal_acceptance_contract).outcome_requirements);
  if (declaration.current_lifetime !== true || !Array.isArray(declaration.outcomes)
    || !Array.isArray(raw.outcome_responsibility)) return undefined;

  const byAgent = new Map<string, MemberOutcomes>();
  const byOutcome = new Map<string, OutcomeOwner>();
  const ids = (value: unknown): value is string[] => Array.isArray(value) && value.every(v => text(v) !== null);
  for (const entry of raw.outcome_responsibility) {
    const { agent_id, registered_owner_of, missing_owner_of, handoff_origin_of } = record(entry);
    const agentId = text(agent_id);
    if (!agentId || byAgent.has(agentId) || !ids(registered_owner_of) || !ids(missing_owner_of)
      || !ids(handoff_origin_of) || !(registered_owner_of.length + missing_owner_of.length + handoff_origin_of.length)) return undefined;
    byAgent.set(agentId, {
      registeredOwnerOf: registered_owner_of, missingOwnerOf: missing_owner_of, handoffOriginOf: handoff_origin_of,
    });
    for (const registrationMissing of [false, true]) {
      for (const id of registrationMissing ? missing_owner_of : registered_owner_of) {
        if (byOutcome.has(id)) return undefined;
        byOutcome.set(id, { agentId, registrationMissing, handoffOrigin: null });
      }
    }
  }
  for (const [agentId, member] of byAgent) {
    for (const id of member.handoffOriginOf) {
      const owner = byOutcome.get(id);
      if (!owner || owner.handoffOrigin !== null) return undefined;
      owner.handoffOrigin = agentId;
    }
  }

  const remaining = new Map(byOutcome);
  for (const value of declaration.outcomes) {
    const row = record(value), id = text(row.id);
    const { owner_registration_missing: missing = false, declaration_owner_agent_id: origin = null } = row;
    if (!id) return undefined;
    const owner = remaining.get(id);
    if (!owner || owner.agentId !== row.owner_agent_id || owner.handoffOrigin !== origin
      || owner.registrationMissing !== missing) return undefined;
    remaining.delete(id);
  }
  if (remaining.size) return undefined;
  indexHandoffClaims(declaration.outcomes, byAgent, byOutcome);
  return { byAgent, byOutcome };
}

export function parseAcceptanceReadback(goalId: string, raw: Record<string, unknown>): Readback {
  if (raw.ok !== true || typeof raw.provider_revision !== 'string' || raw.goal_id !== goalId) throw new ActionError(502, 'acceptance_source_changed', 'Acceptance answered for another Goal');
  const mountedVerifyTree = parseMountedVerifyTree(raw.mounted_verify_tree);
  const outcomeResponsibility = parseOutcomeResponsibility(raw);
  return {
    goalId,
    providerRevision: raw.provider_revision,
    contract: parseContract(raw.goal_acceptance_contract),
    ...(outcomeResponsibility ? { outcomeResponsibility } : {}),
    ...(mountedVerifyTree ? { mountedVerifyTree } : {}),
  };
}

export const readAcceptance = (token: string | undefined, goalId: string, signal?: AbortSignal): Promise<Readback> =>
  call<Record<string, unknown>>(token, `${ACCEPTANCE}?goal_id=${encodeURIComponent(goalId)}`, { signal }).then(raw => parseAcceptanceReadback(goalId, raw));

export type AcceptanceOperation = 'verify' | 'clear-checks';

/** Run the owner's checks (on this machine) or remove the check configuration. The revision is the one just read; a changed source is refused. */
export const operateAcceptance = (token: string | undefined, goalId: string, action: AcceptanceOperation, providerRevision: string): Promise<Readback> =>
  call<Record<string, unknown>>(token, ACCEPTANCE, {
    method: 'POST',
    body: JSON.stringify({
      goal_id: goalId, action, expected_provider_revision: providerRevision,
      ...(action === 'verify' ? {} : { operation_id: `acceptance-ui:${crypto.randomUUID?.() ?? `${Date.now()}-${Math.random()}`}` }),
    }),
  }).then(raw => parseAcceptanceReadback(goalId, raw));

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
  }).then(raw => parseAcceptanceReadback(goalId, raw));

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
  }).then(raw => parseAcceptanceReadback(goalId, raw));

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
  }).then(raw => parseAcceptanceReadback(goalId, raw));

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
  }).then(raw => parseAcceptanceReadback(goalId, raw));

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
