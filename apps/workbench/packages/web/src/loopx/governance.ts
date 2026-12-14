/**
 * Goal governance client for LoopX Core:
 * - Current objective & owner-reviewed revisions (`goal_acceptance_contract.goal_objective` + `goal.update` typed actions)
 * - Direction materials & per-Agent revision acknowledgements (`/api/loopx/api/chat/goal-direction`)
 * - Governed commitments & root-intent amendment policy (`/api/loopx/api/chat/goal-amendment`)
 *
 * Every read is readback from Core's typed owners. This client never acknowledges
 * material or objective revisions on an Agent's behalf and never equates governance
 * alignment with Goal acceptance.
 */
import { ActionError } from './actions';
import { loopxApiPath } from './host-url';

const ACCEPTANCE_PATH = '/api/loopx/api/chat/goal-acceptance';
const ACTIONS_PATH = '/api/loopx/api/actions';
const DIRECTION_PATH = '/api/loopx/api/chat/goal-direction';
const AMENDMENT_PATH = '/api/loopx/api/chat/goal-amendment';

const SHA256_RE = /^[a-f0-9]{64}$/;

const record = (v: unknown): Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const text = (v: unknown): string | null => (typeof v === 'string' && v.trim() ? v : null);
const stringList = (v: unknown): string[] =>
  list(v).filter((item): item is string => typeof item === 'string');

async function callCore<T>(token: string | undefined, path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(loopxApiPath(path), {
    ...init,
    headers: {
      Authorization: `Bearer ${token ?? ''}`,
      ...(init.body ? { 'Content-Type': 'application/json' } : {}),
    },
  });
  const json = (await res.json().catch(() => ({}))) as Record<string, unknown>;
  if (!res.ok) {
    throw new ActionError(
      res.status,
      typeof json.error_code === 'string'
        ? json.error_code
        : typeof json.reason_code === 'string'
          ? json.reason_code
          : `http_${res.status}`,
      typeof json.error === 'string'
        ? json.error
        : typeof json.reason === 'string'
          ? json.reason
          : `HTTP ${res.status}`,
    );
  }
  return json as T;
}

// ---------------------------------------------------------------- Objective & Revisions

export interface GoalObjectivePeerAdoption {
  agentId: string;
  current: boolean;
}

export interface GoalObjectiveRevision {
  revision: number;
  objective: string;
  reason: string;
  originalObjective: string;
  peerAdoption: GoalObjectivePeerAdoption[];
}

export interface ObjectiveProposal {
  proposalId: string;
  status: 'preview_ready' | 'deferred' | 'applying' | 'failed';
  objective: string;
  reason: string;
  createdAt: string | null;
}

export interface ObjectiveGovernanceReadback {
  goalId: string;
  current: GoalObjectiveRevision | null;
  proposals: ObjectiveProposal[];
}

const OBJECTIVE_PROPOSAL_STATUSES = new Set(['preview_ready', 'deferred', 'applying', 'failed']);

export function parseGoalObjectiveRevision(raw: unknown): GoalObjectiveRevision | null {
  const root = record(raw);
  const contract = record(root.goal_acceptance_contract ?? root);
  const obj = record(contract.goal_objective);
  const revision = typeof obj.revision === 'number' && Number.isFinite(obj.revision) ? obj.revision : null;
  const objective = text(obj.objective);
  const originalObjective = text(obj.original_objective);
  if (revision === null || !objective || !originalObjective) return null;
  const peerAdoption = list(obj.peer_adoption)
    .map((entry) => {
      const e = record(entry);
      const agentId = text(e.agent_id);
      return agentId ? { agentId, current: e.current === true } : null;
    })
    .filter((entry): entry is GoalObjectivePeerAdoption => entry !== null);
  return {
    revision,
    objective,
    reason: typeof obj.reason === 'string' ? obj.reason : '',
    originalObjective,
    peerAdoption,
  };
}

export function pickObjectiveProposals(proposals: unknown[], goalId: string): ObjectiveProposal[] {
  return proposals
    .map(record)
    .filter((p) => {
      const params = record(p.normalized_parameters);
      const status = typeof p.status === 'string' ? p.status : '';
      return (
        p.action_kind === 'goal.update' &&
        params.goal_id === goalId &&
        typeof params.objective === 'string' &&
        params.objective.trim().length > 0 &&
        typeof params.reason === 'string' &&
        OBJECTIVE_PROPOSAL_STATUSES.has(status)
      );
    })
    .map((p) => {
      const params = record(p.normalized_parameters);
      return {
        proposalId: String(p.proposal_id ?? ''),
        status: p.status as ObjectiveProposal['status'],
        objective: String(params.objective),
        reason: String(params.reason),
        createdAt: text(p.created_at),
      };
    })
    .filter((p) => Boolean(p.proposalId))
    .sort((a, b) => String(b.createdAt ?? '').localeCompare(String(a.createdAt ?? '')));
}

export async function readObjectiveRevision(
  token: string | undefined,
  goalId: string,
  signal?: AbortSignal,
): Promise<GoalObjectiveRevision | null> {
  const raw = await callCore<Record<string, unknown>>(token, `${ACCEPTANCE_PATH}?goal_id=${encodeURIComponent(goalId)}`, { signal });
  if (raw.ok !== true || raw.goal_id !== goalId) {
    throw new ActionError(502, 'objective_source_changed', 'Goal objective readback answered for another Goal');
  }
  return parseGoalObjectiveRevision(raw);
}

export async function readObjectiveGovernance(
  token: string | undefined,
  goalId: string,
  signal?: AbortSignal,
): Promise<ObjectiveGovernanceReadback> {
  const [current, actionsRaw] = await Promise.all([
    readObjectiveRevision(token, goalId, signal),
    callCore<{ proposals?: unknown[] }>(token, `${ACTIONS_PATH}?goal_id=${encodeURIComponent(goalId)}`, { signal }),
  ]);
  return {
    goalId,
    current,
    proposals: pickObjectiveProposals(actionsRaw.proposals ?? [], goalId),
  };
}

export async function previewObjectiveRevision(
  token: string | undefined,
  goalId: string,
  objective: string,
  reason: string,
): Promise<ObjectiveProposal> {
  const id = crypto.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  const raw = await callCore<Record<string, unknown>>(token, `${ACTIONS_PATH}/preview`, {
    method: 'POST',
    body: JSON.stringify({
      action_kind: 'goal.update',
      context: { kind: 'goal', goal_id: goalId },
      idempotency_key: `objective-ui:${id}`,
      summary: objective.trim(),
      normalized_parameters: {
        goal_id: goalId,
        objective: objective.trim(),
        reason: reason.trim(),
        source_ref: `owner:${id}`,
        prepared_by: null,
      },
    }),
  });
  const proposal = record(raw.proposal ?? raw);
  const picked = pickObjectiveProposals([proposal], goalId)[0];
  if (!picked) {
    throw new ActionError(502, 'invalid_objective_preview', 'Core did not return a valid goal.update preview');
  }
  return picked;
}

export async function applyObjectiveProposal(
  token: string | undefined,
  proposalId: string,
): Promise<{ status: string }> {
  const raw = await callCore<Record<string, unknown>>(
    token,
    `${ACTIONS_PATH}/${encodeURIComponent(proposalId)}/apply`,
    { method: 'POST', body: '{}' },
  );
  const proposal = record(raw.proposal ?? raw);
  return { status: typeof proposal.status === 'string' ? proposal.status : '' };
}

// ---------------------------------------------------------------- Direction Materials

export type DirectionMaterialState = 'missing' | 'inaccessible' | 'required_unread' | 'stale' | 'current';
export type DirectionProjectionState = 'blocked' | 're_evaluation_required' | 'current';
export type DirectionBoundary = 'public' | 'public_safe' | 'local_private';

export interface DirectionGoalRef {
  goalId: string;
  goalInstanceId: string;
}

export interface DirectionItem {
  materialId: string;
  required: boolean;
  requiredRevision: string | null;
  observedRevision: string | null;
  state: DirectionMaterialState;
  reasonCodes: string[];
  receiptRef: string | null;
}

export interface DirectionRequirement {
  requirementId: string;
  materialId: string;
  purpose: string;
  required: boolean;
}

export interface DirectionView {
  goalRef: DirectionGoalRef;
  providerRevision: string;
  enabled: boolean;
  authorityDigest: string | null;
  registeredAgents: string[];
  projection: {
    baselineDigest: string | null;
    directionState: DirectionProjectionState;
    reasonCodes: string[];
    items: DirectionItem[];
  } | null;
  requirements: DirectionRequirement[];
  acceptanceContractRevision: number | null;
}

export interface DirectionMaterialDraft {
  material_id: string;
  source_path: string;
  purpose: string;
  topics: string[];
  required: boolean;
  boundary: DirectionBoundary;
}

export interface DirectionRequest {
  goal_id: string;
  goal_instance_id: string;
  operation: 'configure' | 'disable';
  operation_id: string;
  parameters: {
    expected_provider_revision: string;
    materials?: DirectionMaterialDraft[];
  };
  preview_digest?: string;
  reviewed_request_sha256?: string;
}

export interface SavedDirectionRequest {
  request: DirectionRequest;
  attempted: boolean;
}

export interface DirectionMutationOutcome {
  ok: boolean;
  status: string;
  reason?: string;
  reasonCode?: string;
  authorityDigest?: string | null;
  reviewedRequestSha256?: string;
}

const DIRECTION_ITEM_STATES = new Set<DirectionMaterialState>([
  'missing',
  'inaccessible',
  'required_unread',
  'stale',
  'current',
]);
const DIRECTION_STATES = new Set<DirectionProjectionState>([
  'blocked',
  're_evaluation_required',
  'current',
]);
const DIRECTION_BOUNDARIES = new Set<DirectionBoundary>(['public', 'public_safe', 'local_private']);

export function parseDirectionView(raw: unknown): DirectionView | null {
  const d = record(raw);
  if (
    d.schema_version !== 'goal_direction_result_v0' ||
    d.ok !== true ||
    d.status !== 'loaded' ||
    d.execution_authority_granted !== false ||
    d.acceptance_assessed !== false
  ) {
    return null;
  }
  const ref = record(d.goal_ref);
  const goalId = text(ref.goal_id);
  const goalInstanceId = text(ref.goal_instance_id);
  const providerRevision = text(d.provider_revision);
  if (!goalId || !goalInstanceId || !providerRevision || typeof d.enabled !== 'boolean') return null;

  let projection: DirectionView['projection'] = null;
  if (d.projection !== null && d.projection !== undefined) {
    const p = record(d.projection);
    const directionState = p.direction_state as DirectionProjectionState;
    if (!DIRECTION_STATES.has(directionState)) return null;
    const items: DirectionItem[] = [];
    for (const rawItem of list(p.items)) {
      const it = record(rawItem);
      const materialId = text(it.material_id);
      const state = it.state as DirectionMaterialState;
      if (!materialId || !DIRECTION_ITEM_STATES.has(state) || typeof it.required !== 'boolean') return null;
      items.push({
        materialId,
        required: it.required,
        requiredRevision: text(it.required_revision),
        observedRevision: text(it.observed_revision),
        state,
        reasonCodes: stringList(it.reason_codes),
        receiptRef: text(it.receipt_ref),
      });
    }
    projection = {
      baselineDigest: text(p.baseline_digest),
      directionState,
      reasonCodes: stringList(p.reason_codes),
      items,
    };
  }

  const reg = d.authority_registry ? record(d.authority_registry) : null;
  const requirements: DirectionRequirement[] = reg
    ? list(reg.goal_direction_requirements)
        .map((entry) => {
          const e = record(entry);
          const requirementId = text(e.requirement_id);
          const materialId = text(e.material_id);
          return requirementId && materialId
            ? {
                requirementId,
                materialId,
                purpose: typeof e.purpose === 'string' ? e.purpose : '',
                required: e.required === true,
              }
            : null;
        })
        .filter((entry): entry is DirectionRequirement => entry !== null)
    : [];

  const basis = record(d.acceptance_basis);
  const acceptanceContractRevision =
    typeof basis.contract_revision === 'number' && Number.isFinite(basis.contract_revision)
      ? basis.contract_revision
      : null;

  return {
    goalRef: { goalId, goalInstanceId },
    providerRevision,
    enabled: d.enabled,
    authorityDigest: text(d.authority_digest),
    registeredAgents: stringList(d.registered_agents),
    projection,
    requirements,
    acceptanceContractRevision,
  };
}

export function parseSavedDirectionRequest(raw: unknown, goalId: string): SavedDirectionRequest | null {
  const s = record(raw);
  const req = record(s.request);
  const params = record(req.parameters);
  if (
    typeof s.attempted !== 'boolean' ||
    req.goal_id !== goalId ||
    !text(req.goal_instance_id) ||
    (req.operation !== 'configure' && req.operation !== 'disable') ||
    !text(req.operation_id) ||
    !text(params.expected_provider_revision)
  ) {
    return null;
  }
  let materials: DirectionMaterialDraft[] | undefined;
  if (params.materials !== undefined) {
    if (!Array.isArray(params.materials)) return null;
    materials = [];
    for (const item of params.materials) {
      const m = record(item);
      const boundary = m.boundary as DirectionBoundary;
      if (
        typeof m.material_id !== 'string' ||
        typeof m.source_path !== 'string' ||
        typeof m.purpose !== 'string' ||
        typeof m.required !== 'boolean' ||
        !DIRECTION_BOUNDARIES.has(boundary)
      ) {
        return null;
      }
      materials.push({
        material_id: m.material_id,
        source_path: m.source_path,
        purpose: m.purpose,
        topics: stringList(m.topics),
        required: m.required,
        boundary,
      });
    }
  }
  return {
    attempted: s.attempted,
    request: {
      goal_id: goalId,
      goal_instance_id: String(req.goal_instance_id),
      operation: req.operation,
      operation_id: String(req.operation_id),
      parameters: {
        expected_provider_revision: String(params.expected_provider_revision),
        ...(materials ? { materials } : {}),
      },
      ...(typeof req.preview_digest === 'string' ? { preview_digest: req.preview_digest } : {}),
      ...(typeof req.reviewed_request_sha256 === 'string'
        ? { reviewed_request_sha256: req.reviewed_request_sha256 }
        : {}),
    },
  };
}

export async function readGoalDirection(
  token: string | undefined,
  goalId: string,
  agentId?: string,
  signal?: AbortSignal,
): Promise<DirectionView> {
  const query = new URLSearchParams({ goal_id: goalId });
  if (agentId) query.set('agent_id', agentId);
  const raw = await callCore<Record<string, unknown>>(token, `${DIRECTION_PATH}?${query}`, { signal });
  if (raw.ok !== true) {
    throw new ActionError(
      400,
      typeof raw.reason_code === 'string' ? raw.reason_code : 'direction_unavailable',
      typeof raw.reason === 'string' ? raw.reason : 'Direction state unavailable',
    );
  }
  const view = parseDirectionView(raw);
  if (!view || view.goalRef.goalId !== goalId) {
    throw new ActionError(502, 'direction_invalid_payload', 'Direction state returned an invalid payload');
  }
  return view;
}

export async function submitGoalDirection(
  token: string | undefined,
  request: DirectionRequest,
  execute: boolean,
): Promise<DirectionMutationOutcome> {
  const { goal_id, goal_instance_id, operation, operation_id, parameters, preview_digest } = request;
  const raw = await callCore<Record<string, unknown>>(token, DIRECTION_PATH, {
    method: 'POST',
    body: JSON.stringify({
      goal_id,
      goal_instance_id,
      operation,
      operation_id,
      parameters,
      preview_digest,
      execute,
    }),
  });
  if (raw.execution_authority_granted !== false || raw.acceptance_assessed !== false) {
    throw new ActionError(502, 'direction_invalid_outcome', 'Direction mutation returned an invalid authority flag');
  }
  return {
    ok: raw.ok === true,
    status: typeof raw.status === 'string' ? raw.status : 'unknown',
    reason: typeof raw.reason === 'string' ? raw.reason : undefined,
    reasonCode: typeof raw.reason_code === 'string' ? raw.reason_code : undefined,
    authorityDigest:
      typeof raw.authority_digest === 'string' || raw.authority_digest === null
        ? (raw.authority_digest as string | null)
        : undefined,
    reviewedRequestSha256:
      typeof raw.reviewed_request_sha256 === 'string' ? raw.reviewed_request_sha256 : undefined,
  };
}

export async function recoverGoalDirection(
  token: string | undefined,
  request: DirectionRequest,
): Promise<{ confirmed: boolean }> {
  const query = new URLSearchParams({
    goal_id: request.goal_id,
    goal_instance_id: request.goal_instance_id,
    operation_id: request.operation_id,
  });
  const raw = await callCore<Record<string, unknown>>(token, `${DIRECTION_PATH}?${query}`);
  if (raw.historical_only !== true || raw.status !== 'found') return { confirmed: false };
  const receipt = record(list(raw.receipts)[0]);
  const result = record(receipt.result);
  const goalRef = record(result.goal_ref);
  const confirmed =
    receipt.operation_id === request.operation_id &&
    goalRef.goal_instance_id === request.goal_instance_id &&
    result.authority_digest === request.preview_digest &&
    receipt.request_sha256 === request.reviewed_request_sha256 &&
    result.agent_id === null;
  return { confirmed };
}

// ---------------------------------------------------------------- Governed Commitments & Amendments

export interface AmendmentCommitments {
  objective: string;
  nonGoals: string[];
  acceptance: string[];
  stopCondition: string;
}

export interface AmendmentTemplateView {
  id: string;
  digest: string;
  text: string;
  actionKind: string;
  targetKey: string;
  requiredWriteScopes: string[];
  requiredCapabilities: string[];
}

export interface AmendmentIntentView {
  goalRevision: number;
  intentDigest: string;
  writeScopes: string[];
  capabilities: string[];
  terminalConditions: string[];
  eligibleAgents: string[];
  maxCreatedTodos: number;
  templates: AmendmentTemplateView[];
  createdTodoCount: number;
  proposalCount: number;
}

export interface AmendmentPeerAdoption {
  agentId: string;
  basedOnGoalRevision: number | null;
  current: boolean;
}

export interface AmendmentReplanObservation {
  obligationId: string;
  agentId: string;
  state: 'pending' | 'settled';
}

export interface AmendmentView {
  goalRef: DirectionGoalRef;
  providerRevision: string;
  workDigest: string;
  currentLifetime: boolean;
  mutationAdmitted: boolean;
  sourceCommitments: AmendmentCommitments | null;
  intent: AmendmentIntentView | null;
  peerAdoption: AmendmentPeerAdoption[];
  replanObservations: AmendmentReplanObservation[];
}

export interface AmendmentRootRequest {
  goal_id: string;
  goal_instance_id: string;
  operation_id: string;
  parameters: {
    expected_provider_revision: string;
    permission_scope: { write_scopes: string[]; capabilities: string[] };
    terminal_conditions: string[];
    policy: {
      out_of_policy: 'reject';
      eligible_agents: string[];
      max_created_todos: number;
      templates: Array<{
        id: string;
        todo: {
          text: string;
          action_kind: string;
          target_key: string;
          required_write_scopes: string[];
          required_capabilities: string[];
        };
      }>;
    };
  };
  preview_digest?: string;
}

export interface SavedAmendmentRequest {
  request: AmendmentRootRequest & { preview_digest: string };
  attempted: boolean;
}

export interface AmendmentMutationOutcome {
  ok: boolean;
  status: string;
  intentDigest?: string;
  reason?: string;
  reasonCode?: string;
}

export function parseAmendmentView(raw: unknown): AmendmentView | null {
  const d = record(raw);
  if (
    d.schema_version !== 'goal_amendment_result_v0' ||
    d.ok !== true ||
    d.status !== 'loaded' ||
    d.execution_authority_granted !== false
  ) {
    return null;
  }
  const ref = record(d.goal_ref);
  const goalId = text(ref.goal_id);
  const goalInstanceId = text(ref.goal_instance_id);
  const providerRevision = text(d.provider_revision);
  const workDigest = text(d.work_digest);
  const readiness = record(d.mutation_readiness);
  if (
    !goalId ||
    !goalInstanceId ||
    !providerRevision ||
    !workDigest ||
    typeof d.current_lifetime !== 'boolean' ||
    (readiness.kind !== 'admit' && readiness.kind !== 'reject')
  ) {
    return null;
  }

  let sourceCommitments: AmendmentCommitments | null = null;
  if (d.source_commitments !== null && d.source_commitments !== undefined) {
    const sc = record(d.source_commitments);
    if (typeof sc.objective === 'string' && typeof sc.stop_condition === 'string') {
      sourceCommitments = {
        objective: sc.objective,
        nonGoals: stringList(sc.non_goals),
        acceptance: stringList(sc.acceptance),
        stopCondition: sc.stop_condition,
      };
    }
  }

  let intent: AmendmentIntentView | null = null;
  if (d.intent !== null && d.intent !== undefined) {
    const it = record(d.intent);
    const rootIntent = record(it.root_intent);
    const scope = record(rootIntent.permission_scope);
    const policy = record(it.policy);
    const goalRevision =
      typeof it.goal_revision === 'number' && Number.isInteger(it.goal_revision) && it.goal_revision > 0
        ? it.goal_revision
        : null;
    const intentDigest = text(it.intent_digest);
    if (!goalRevision || !intentDigest) return null;
    const templates = list(policy.templates)
      .map((entry) => {
        const tmpl = record(entry);
        const todo = record(tmpl.todo);
        const id = text(tmpl.id);
        const digest = text(tmpl.digest);
        if (!id || !digest || typeof todo.text !== 'string') return null;
        return {
          id,
          digest,
          text: todo.text,
          actionKind: typeof todo.action_kind === 'string' ? todo.action_kind : '',
          targetKey: typeof todo.target_key === 'string' ? todo.target_key : '',
          requiredWriteScopes: stringList(todo.required_write_scopes),
          requiredCapabilities: stringList(todo.required_capabilities),
        };
      })
      .filter((entry): entry is AmendmentTemplateView => entry !== null);
    intent = {
      goalRevision,
      intentDigest,
      writeScopes: stringList(scope.write_scopes),
      capabilities: stringList(scope.capabilities),
      terminalConditions: stringList(rootIntent.terminal_conditions),
      eligibleAgents: stringList(policy.eligible_agents),
      maxCreatedTodos: typeof policy.max_created_todos === 'number' ? policy.max_created_todos : 0,
      templates,
      createdTodoCount: list(it.created_todo_ids).length,
      proposalCount: list(it.proposals).length,
    };
  }

  const peerAdoption = list(d.peer_adoption)
    .map((entry) => {
      const e = record(entry);
      const agentId = text(e.agent_id);
      return agentId
        ? {
            agentId,
            basedOnGoalRevision:
              typeof e.based_on_goal_revision === 'number' ? e.based_on_goal_revision : null,
            current: e.current === true,
          }
        : null;
    })
    .filter((entry): entry is AmendmentPeerAdoption => entry !== null);

  const replanObservations = list(d.replan_observations)
    .map((entry) => {
      const e = record(entry);
      const obligationId = text(e.obligation_id);
      const agentId = text(e.agent_id);
      const state = e.state === 'pending' || e.state === 'settled' ? e.state : null;
      return obligationId && agentId && state ? { obligationId, agentId, state } : null;
    })
    .filter((entry): entry is AmendmentReplanObservation => entry !== null);

  return {
    goalRef: { goalId, goalInstanceId },
    providerRevision,
    workDigest,
    currentLifetime: d.current_lifetime,
    mutationAdmitted: readiness.kind === 'admit',
    sourceCommitments,
    intent,
    peerAdoption,
    replanObservations,
  };
}

export function parseSavedAmendmentRequest(raw: unknown, goalId: string): SavedAmendmentRequest | null {
  const s = record(raw);
  const req = record(s.request);
  const params = record(req.parameters);
  const scope = record(params.permission_scope);
  const policy = record(params.policy);
  if (
    typeof s.attempted !== 'boolean' ||
    req.goal_id !== goalId ||
    !text(req.goal_instance_id) ||
    !text(req.operation_id) ||
    typeof req.preview_digest !== 'string' ||
    !SHA256_RE.test(req.preview_digest) ||
    !text(params.expected_provider_revision) ||
    policy.out_of_policy !== 'reject' ||
    typeof policy.max_created_todos !== 'number'
  ) {
    return null;
  }
  const templates = list(policy.templates)
    .map((entry) => {
      const tmpl = record(entry);
      const todo = record(tmpl.todo);
      if (
        typeof tmpl.id !== 'string' ||
        typeof todo.text !== 'string' ||
        typeof todo.action_kind !== 'string' ||
        typeof todo.target_key !== 'string'
      ) {
        return null;
      }
      return {
        id: tmpl.id,
        todo: {
          text: todo.text,
          action_kind: todo.action_kind,
          target_key: todo.target_key,
          required_write_scopes: stringList(todo.required_write_scopes),
          required_capabilities: stringList(todo.required_capabilities),
        },
      };
    })
    .filter((entry): entry is AmendmentRootRequest['parameters']['policy']['templates'][number] => entry !== null);
  return {
    attempted: s.attempted,
    request: {
      goal_id: goalId,
      goal_instance_id: String(req.goal_instance_id),
      operation_id: String(req.operation_id),
      preview_digest: req.preview_digest,
      parameters: {
        expected_provider_revision: String(params.expected_provider_revision),
        permission_scope: {
          write_scopes: stringList(scope.write_scopes),
          capabilities: stringList(scope.capabilities),
        },
        terminal_conditions: stringList(params.terminal_conditions),
        policy: {
          out_of_policy: 'reject',
          eligible_agents: stringList(policy.eligible_agents),
          max_created_todos: policy.max_created_todos,
          templates,
        },
      },
    },
  };
}

export async function readGoalAmendment(
  token: string | undefined,
  goalId: string,
  signal?: AbortSignal,
): Promise<AmendmentView> {
  const raw = await callCore<Record<string, unknown>>(
    token,
    `${AMENDMENT_PATH}?${new URLSearchParams({ goal_id: goalId })}`,
    { signal },
  );
  if (raw.ok !== true) {
    throw new ActionError(
      400,
      typeof raw.reason_code === 'string' ? raw.reason_code : 'amendment_unavailable',
      typeof raw.reason === 'string' ? raw.reason : 'Goal amendment state is unavailable',
    );
  }
  const view = parseAmendmentView(raw);
  if (!view || view.goalRef.goalId !== goalId) {
    throw new ActionError(502, 'amendment_invalid_payload', 'Goal amendment state returned an invalid payload');
  }
  return view;
}

export async function submitGoalAmendment(
  token: string | undefined,
  request: AmendmentRootRequest,
  execute: boolean,
): Promise<AmendmentMutationOutcome> {
  const raw = await callCore<Record<string, unknown>>(token, AMENDMENT_PATH, {
    method: 'POST',
    body: JSON.stringify({ ...request, execute }),
  });
  if (raw.schema_version !== 'goal_amendment_result_v0' || raw.execution_authority_granted !== false) {
    throw new ActionError(502, 'amendment_invalid_outcome', 'Goal amendment returned an invalid outcome');
  }
  return {
    ok: raw.ok === true,
    status: typeof raw.status === 'string' ? raw.status : 'unknown',
    intentDigest: typeof raw.intent_digest === 'string' ? raw.intent_digest : undefined,
    reason: typeof raw.reason === 'string' ? raw.reason : undefined,
    reasonCode: typeof raw.reason_code === 'string' ? raw.reason_code : undefined,
  };
}

export async function recoverGoalAmendment(
  token: string | undefined,
  request: AmendmentRootRequest,
): Promise<{ confirmed: boolean }> {
  const query = new URLSearchParams({
    goal_id: request.goal_id,
    goal_instance_id: request.goal_instance_id,
    operation_id: request.operation_id,
  });
  const raw = await callCore<Record<string, unknown>>(token, `${AMENDMENT_PATH}?${query}`);
  if (raw.historical_only !== true || raw.execution_authority_granted !== false || raw.status !== 'found') {
    return { confirmed: false };
  }
  const receipt = record(list(raw.receipts)[0]);
  const result = record(receipt.result);
  const goalRef = record(result.goal_ref);
  const confirmed =
    receipt.operation_id === request.operation_id &&
    result.intent_digest === request.preview_digest &&
    goalRef.goal_id === request.goal_id &&
    goalRef.goal_instance_id === request.goal_instance_id;
  return { confirmed };
}
