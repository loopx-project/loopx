/**
 * Complete typed-actions client for LoopX Core (`/api/loopx/api/actions`).
 * Covers all 15 Core `ACTION_KINDS`, preview/apply/reject/defer/cancel/regenerate lifecycles,
 * HTTP 409 stale detection, and parameter redaction, while preserving `previewLifecycle` /
 * `applyLifecycle` 100% backward compatibility.
 */

import { getLoopxHostId, loopxApiPath } from './host-url';

export const CORE_ACTION_KINDS = [
  'goal.acceptance.check',
  'goal.create',
  'goal.update',
  'goal.lifecycle',
  'todo.create',
  'todo.update',
  'agent.bind',
  'heartbeat.bind',
  'monitor.create',
  'monitor.update',
  'gate.resolve',
  'run.correct',
  'operation.execute',
  'pr.merge',
  'team.plan',
] as const;

export type CoreActionKind = (typeof CORE_ACTION_KINDS)[number];

export const CORE_ACTION_STATUSES = [
  'preview_ready',
  'applying',
  'gated',
  'failed',
  'rejected',
  'deferred',
  'cancelled',
  'stale',
  'applied',
] as const;

export type CoreActionStatus = (typeof CORE_ACTION_STATUSES)[number] | (string & {});
export type CoreActionRiskLevel = 'high' | 'medium' | 'low';
export type LifecycleOperation = 'stop' | 'resume' | 'delete';

export interface CoreActionGate {
  kind: string;
  summary: string;
  nextAction: string | null;
}

export interface CoreActionStaleDetail {
  expectedStateFingerprint: string | null;
  currentStateFingerprint: string | null;
  detectedAt: string | null;
}

export interface CoreTaskExecutionReceipt {
  todoId: string;
  sessionId: string;
  turnId: string;
}

export interface CoreActionProposal {
  proposalId: string;
  actionKind: CoreActionKind;
  summary: string;
  status: CoreActionStatus;
  goalId: string | null;
  context: Record<string, unknown>;
  parameters: Record<string, unknown>;
  /** What the core checked before offering this transition; shown as the review's own words. */
  evidence: string[];
  availableTransitions: string[];
  permissionClassification: string | null;
  riskLevel: CoreActionRiskLevel;
  requiresConfirmation: boolean;
  stale: boolean;
  staleDetail: CoreActionStaleDetail | null;
  gate: CoreActionGate | null;
  error: string | null;
  regeneratedFrom: string | null;
  createdAt: string | null;
  updatedAt: string | null;
  appliedAt: string | null;
  rejectedAt: string | null;
  deferredAt: string | null;
  cancelledAt: string | null;
  /** Present for applied task launches (`receipt.outcome=task_execution_started`). */
  receiptOutcome?: string;
  taskExecution?: CoreTaskExecutionReceipt;
  turnStatus?: string;
  dispatchPending?: boolean;
}

export interface LifecycleProposal {
  proposalId: string;
  summary: string;
  status: string;
  /** What the core checked before offering this transition; shown as the review's own words. */
  evidence: string[];
  stale: boolean;
  error: string | null;
}

export interface CoreActionPreviewInput {
  actionKind: CoreActionKind;
  summary: string;
  context?: Record<string, unknown>;
  parameters?: Record<string, unknown>;
  goalId?: string | null;
  idempotencyKey?: string;
}

export interface CoreActionListFilter {
  goalId?: string;
  contextKind?: string;
  status?: string;
  signal?: AbortSignal;
}

const CORE_ACTION_KIND_SET = new Set<string>(CORE_ACTION_KINDS);

const SENSITIVE_KEY_RE =
  /(?:^|_)(?:token|secret|password|passwd|api_?key|authorization|auth|credential|credentials|private_?key|cookie)(?:$|_)/i;

export type CoreActionCardAction = 'apply' | 'reject' | 'defer' | 'cancel' | 'regenerate' | 'dismiss';

const PREVIEW_READY_STATUSES = new Set<string>([
  'preview_ready',
  'previewed',
  'pending',
  'awaiting_confirmation',
]);

/**
 * Derive the exact set of UI actions permitted by the real Core `ChatHTTPServer` state machine
 * (`chat/actions.py` / `control_plane/collaboration/action_store.py` / `action_store_common.py`) and `availableTransitions`.
 *
 * Guarantees zero guaranteed-409 buttons:
 * - `stale`: never exposes `cancel`/`apply`/`reject`/`defer` (Core returns 409 on stale cancel);
 *   offers `regenerate` (for non-`operation.execute`) plus local inbox `dismiss`.
 * - `failed`: never exposes `reject` (Core returns 409 `failed -> rejected`) or direct `apply`;
 *   offers `regenerate` plus allowed `defer` / `cancel`.
 * - `gated`: never exposes `apply`; displays Core `gate` guidance and offers `regenerate` (for
 *   non-`operation.execute` with `apply` transition), `reject`, `defer`, `cancel` as allowed.
 * - `operation.execute` or proposals whose `availableTransitions` excludes `apply`: never exposes
 *   `apply` / `reject` / `defer` / `regenerate`; only exposes `cancel` if permitted by `availableTransitions`.
 */
export function deriveCoreActionActions(
  proposal: Pick<CoreActionProposal, 'actionKind' | 'status' | 'stale' | 'availableTransitions'>,
): CoreActionCardAction[] {
  const status = proposal.status;
  const isStale = proposal.stale || status === 'stale';
  const isOperation = proposal.actionKind === 'operation.execute';
  const transitions = new Set(proposal.availableTransitions);
  const hasExplicitTransitions = proposal.availableTransitions.length > 0;
  const allowsApply = !isOperation && (!hasExplicitTransitions || transitions.has('apply'));
  const allowsCancel = !hasExplicitTransitions || transitions.has('cancel');

  if (isStale) {
    const actions: CoreActionCardAction[] = [];
    if (!isOperation && allowsApply) actions.push('regenerate');
    actions.push('dismiss');
    return actions;
  }

  if (status === 'failed') {
    const actions: CoreActionCardAction[] = [];
    if (!isOperation && allowsApply) {
      actions.push('regenerate', 'defer');
    }
    if (allowsCancel) actions.push('cancel');
    return actions;
  }

  if (status === 'gated') {
    const actions: CoreActionCardAction[] = [];
    if (!isOperation && allowsApply) {
      actions.push('regenerate', 'reject', 'defer');
    }
    if (allowsCancel) actions.push('cancel');
    return actions;
  }

  if (PREVIEW_READY_STATUSES.has(status)) {
    const actions: CoreActionCardAction[] = [];
    if (allowsApply) {
      actions.push('apply', 'reject', 'defer');
    }
    if (allowsCancel) actions.push('cancel');
    return actions;
  }

  // Terminal or in-flight states (`applied`, `rejected`, `deferred`, `cancelled`, `applying`): no actions.
  return [];
}

export function isCoreActionKind(value: unknown): value is CoreActionKind {
  return typeof value === 'string' && CORE_ACTION_KIND_SET.has(value);
}

/** Strip sensitive keys and clip oversized strings before rendering proposal parameters. */
export function sanitizeProposalParameters(raw: unknown): Record<string, unknown> {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {};
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(raw as Record<string, unknown>)) {
    const normalized = key.replace(/[^a-z0-9]+/gi, '_').toLowerCase();
    if (!key || SENSITIVE_KEY_RE.test(normalized)) continue;
    if (typeof value === 'string') {
      out[key] = value.length > 240 ? `${value.slice(0, 239)}…` : value;
    } else if (typeof value === 'number' || typeof value === 'boolean' || value === null) {
      out[key] = value;
    } else if (Array.isArray(value)) {
      out[key] = value.slice(0, 10).map((item) => {
        if (typeof item === 'string') return item.length > 160 ? `${item.slice(0, 159)}…` : item;
        if (typeof item === 'number' || typeof item === 'boolean' || item === null) return item;
        return sanitizeProposalParameters(item);
      });
    } else if (typeof value === 'object') {
      out[key] = sanitizeProposalParameters(value);
    }
  }
  return out;
}

export class ActionError extends Error {
  readonly isStale: boolean;
  readonly isGated: boolean;
  readonly proposal: CoreActionProposal | null;
  readonly gate: CoreActionGate | null;

  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    opts: {
      isStale?: boolean;
      isGated?: boolean;
      proposal?: CoreActionProposal | null;
      gate?: CoreActionGate | null;
    } = {},
  ) {
    super(message);
    this.name = 'ActionError';
    this.proposal = opts.proposal ?? null;
    this.gate = opts.gate ?? null;
    this.isStale =
      opts.isStale ??
      (status === 409 &&
        (code === 'action_stale' ||
          code === 'stale' ||
          this.proposal?.stale === true ||
          this.proposal?.status === 'stale'));
    this.isGated =
      opts.isGated ??
      (status === 409 &&
        (code === 'protected_action' ||
          code === 'action_preview_gate' ||
          this.proposal?.status === 'gated' ||
          this.gate !== null));
  }
}

function parseGate(raw: unknown): CoreActionGate | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const g = raw as Record<string, unknown>;
  const summary = typeof g.summary === 'string' ? g.summary.trim() : '';
  if (!summary) return null;
  return {
    kind: typeof g.kind === 'string' && g.kind.trim() ? g.kind.trim() : 'protected_action',
    summary,
    nextAction: typeof g.next_action === 'string' && g.next_action.trim() ? g.next_action.trim() : null,
  };
}

function parseStaleDetail(raw: unknown): CoreActionStaleDetail | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const s = raw as Record<string, unknown>;
  return {
    expectedStateFingerprint:
      typeof s.expected_state_fingerprint === 'string' ? s.expected_state_fingerprint : null,
    currentStateFingerprint:
      typeof s.current_state_fingerprint === 'string' ? s.current_state_fingerprint : null,
    detectedAt: typeof s.detected_at === 'string' ? s.detected_at : null,
  };
}

function deriveRiskLevel(
  actionKind: CoreActionKind,
  permissionClassification: string | null,
  parameters: Record<string, unknown>,
  hasGate: boolean,
): CoreActionRiskLevel {
  if (
    permissionClassification === 'protected' ||
    actionKind === 'pr.merge' ||
    actionKind === 'operation.execute' ||
    (actionKind === 'goal.lifecycle' && parameters.operation === 'delete') ||
    hasGate
  ) {
    return 'high';
  }
  if (permissionClassification === 'read_only' || actionKind === 'goal.acceptance.check') {
    return 'low';
  }
  return 'medium';
}

export function parseCoreActionProposal(raw: unknown, rawTurn?: unknown): CoreActionProposal {
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) {
    throw new ActionError(502, 'bad_proposal', 'the core did not return a proposal');
  }
  const record = raw as Record<string, unknown>;
  const proposalId = typeof record.proposal_id === 'string' ? record.proposal_id.trim() : '';
  if (!proposalId) {
    throw new ActionError(502, 'bad_proposal', 'the proposal has no id');
  }
  const rawKind = typeof record.action_kind === 'string' ? record.action_kind.trim() : '';
  if (!isCoreActionKind(rawKind)) {
    throw new ActionError(502, 'unsupported_action_kind', `unsupported action_kind: ${rawKind || '<empty>'}`);
  }

  const status = typeof record.status === 'string' && record.status.trim() ? record.status.trim() : 'unknown';
  const context =
    record.context && typeof record.context === 'object' && !Array.isArray(record.context)
      ? sanitizeProposalParameters(record.context)
      : {};
  const parameters = sanitizeProposalParameters(record.normalized_parameters ?? record.parameters);
  const goalId =
    (typeof context.goal_id === 'string' && context.goal_id.trim()) ||
    (typeof parameters.goal_id === 'string' && parameters.goal_id.trim()) ||
    (typeof record.goal_id === 'string' && record.goal_id.trim()) ||
    null;

  const evidence = Array.isArray(record.validation_evidence)
    ? record.validation_evidence.flatMap((item) => {
        if (typeof item === 'string' && item.trim()) return [item.trim()];
        if (item && typeof item === 'object' && typeof (item as { summary?: unknown }).summary === 'string') {
          const text = (item as { summary: string }).summary.trim();
          return text ? [text] : [];
        }
        return [];
      })
    : [];

  const availableTransitions = Array.isArray(record.available_transitions)
    ? record.available_transitions.filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
    : [];

  const permissionClassification =
    typeof record.permission_classification === 'string' && record.permission_classification.trim()
      ? record.permission_classification.trim()
      : null;

  const gate = parseGate(record.gate);
  const staleDetail = parseStaleDetail(record.stale);
  const stale = status === 'stale' || (record.stale !== null && record.stale !== undefined && record.stale !== false);

  const failureObj =
    record.failure && typeof record.failure === 'object' && !Array.isArray(record.failure)
      ? (record.failure as Record<string, unknown>)
      : null;
  const errorObj =
    record.error && typeof record.error === 'object' && !Array.isArray(record.error)
      ? (record.error as Record<string, unknown>)
      : null;
  const error =
    (failureObj && typeof failureObj.message === 'string' && failureObj.message.trim()) ||
    (errorObj && typeof errorObj.message === 'string' && errorObj.message.trim()) ||
    (typeof record.error === 'string' && record.error.trim()) ||
    null;

  const rawRisk = typeof record.risk_level === 'string' ? record.risk_level.trim().toLowerCase() : '';
  const riskLevel: CoreActionRiskLevel =
    rawRisk === 'high' || rawRisk === 'medium' || rawRisk === 'low'
      ? rawRisk
      : deriveRiskLevel(rawKind, permissionClassification, parameters, gate !== null);

  const requiresConfirmation =
    typeof record.requires_confirmation === 'boolean'
      ? record.requires_confirmation
      : permissionClassification === 'protected' ||
        permissionClassification === 'durable_write' ||
        availableTransitions.includes('apply') ||
        rawKind === 'operation.execute';

  const receipt = record.receipt && typeof record.receipt === 'object' && !Array.isArray(record.receipt)
    ? record.receipt as Record<string, unknown>
    : null;
  const resourceIds = receipt?.resource_ids && typeof receipt.resource_ids === 'object' && !Array.isArray(receipt.resource_ids)
    ? receipt.resource_ids as Record<string, unknown>
    : {};
  const receiptText = (value: unknown) => typeof value === 'string' && value.trim() ? value.trim() : null;
  const receiptOutcome = receiptText(receipt?.outcome);
  const todoId = receiptText(resourceIds.todo_id);
  const sessionId = receiptText(resourceIds.session_id);
  const resourceTurnId = receiptText(resourceIds.turn_id);
  const turn = rawTurn && typeof rawTurn === 'object' && !Array.isArray(rawTurn) ? rawTurn as Record<string, unknown> : null;
  const turnId = receiptText(turn?.turn_id) ?? resourceTurnId;
  const turnStatus = receiptText(turn?.status);
  const taskExecution = receiptOutcome === 'task_execution_started' && todoId && sessionId && turnId
    ? { todoId, sessionId, turnId }
    : undefined;

  return {
    proposalId,
    actionKind: rawKind,
    summary: typeof record.summary === 'string' ? record.summary : '',
    status,
    goalId,
    context,
    parameters,
    evidence,
    availableTransitions,
    permissionClassification,
    riskLevel,
    requiresConfirmation,
    stale,
    staleDetail,
    gate,
    error,
    regeneratedFrom:
      typeof record.regenerated_from === 'string' && record.regenerated_from.trim()
        ? record.regenerated_from.trim()
        : null,
    createdAt: typeof record.created_at === 'string' ? record.created_at : null,
    updatedAt: typeof record.updated_at === 'string' ? record.updated_at : null,
    appliedAt: typeof record.applied_at === 'string' ? record.applied_at : null,
    rejectedAt: typeof record.rejected_at === 'string' ? record.rejected_at : null,
    deferredAt: typeof record.deferred_at === 'string' ? record.deferred_at : null,
    cancelledAt: typeof record.cancelled_at === 'string' ? record.cancelled_at : null,
    ...(receiptOutcome ? { receiptOutcome } : {}),
    ...(taskExecution ? { taskExecution } : {}),
    ...(turnStatus ? { turnStatus } : {}),
    ...(record.task_execution_dispatch_pending === true ? { dispatchPending: true } : {}),
  };
}

function parseLifecycleProposal(raw: unknown): LifecycleProposal {
  if (typeof raw !== 'object' || raw === null) throw new ActionError(502, 'bad_proposal', 'the core did not return a proposal');
  const record = raw as Record<string, unknown>;
  if (typeof record.proposal_id !== 'string' || !record.proposal_id) throw new ActionError(502, 'bad_proposal', 'the proposal has no id');
  const failureObj =
    record.failure && typeof record.failure === 'object' ? (record.failure as { message?: unknown }) : null;
  const errorObj =
    record.error && typeof record.error === 'object' ? (record.error as { message?: unknown }) : null;
  return {
    proposalId: record.proposal_id,
    summary: typeof record.summary === 'string' ? record.summary : '',
    status: typeof record.status === 'string' ? record.status : 'unknown',
    evidence: Array.isArray(record.validation_evidence)
      ? record.validation_evidence.flatMap((item) => (typeof item === 'string' && item.trim() ? [item] : []))
      : [],
    stale: record.status === 'stale' || Boolean(record.stale),
    error:
      (failureObj && typeof failureObj.message === 'string' ? failureObj.message : null) ??
      (errorObj && typeof errorObj.message === 'string' ? errorObj.message : null),
  };
}

async function call<T>(
  token: string | undefined,
  path: string,
  init: RequestInit = {},
  hostId?: string | null,
): Promise<T> {
  const res = await fetch(loopxApiPath(path, hostId), {
    ...init,
    headers: {
      Authorization: `Bearer ${token ?? ''}`,
      ...(init.body ? { 'Content-Type': 'application/json' } : {}),
      ...init.headers,
    },
  });
  const json = (await res.json().catch(() => ({}))) as Record<string, unknown>;
  if (!res.ok) {
    const code = typeof json.error_code === 'string' ? json.error_code : `http_${res.status}`;
    const detail = typeof json.error === 'string' && json.error.trim() ? json.error : `HTTP ${res.status}`;
    let parsedProposal: CoreActionProposal | null = null;
    if (json.proposal && typeof json.proposal === 'object') {
      try {
        parsedProposal = parseCoreActionProposal(json.proposal);
      } catch {
        parsedProposal = null;
      }
    }
    const gate = parseGate(json.gate) ?? parsedProposal?.gate ?? null;
    const isStale =
      res.status === 409 &&
      (code === 'action_stale' ||
        code === 'stale' ||
        parsedProposal?.stale === true ||
        parsedProposal?.status === 'stale');
    const isGated =
      res.status === 409 &&
      !isStale &&
      (code === 'protected_action' ||
        code === 'action_preview_gate' ||
        parsedProposal?.status === 'gated' ||
        gate !== null);
    throw new ActionError(res.status, code, detail, {
      isStale,
      isGated,
      proposal: parsedProposal,
      gate,
    });
  }
  return json as T;
}

function makeIdempotencyKey(): string {
  const raw =
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  return `wb-${raw.replaceAll('-', '').slice(0, 24)}`;
}

/** List Core TypedAction proposals, optionally filtered by goalId, contextKind, or status. */
export async function listCoreActions(
  token: string | undefined,
  filter: CoreActionListFilter = {},
): Promise<CoreActionProposal[]> {
  const params = new URLSearchParams();
  if (filter.goalId) params.set('goal_id', filter.goalId);
  if (filter.contextKind) params.set('context_kind', filter.contextKind);
  if (filter.status) params.set('status', filter.status);
  const query = params.toString();
  const envelope = await call<{ proposals?: unknown[] }>(
    token,
    `/api/loopx/api/actions${query ? `?${query}` : ''}`,
    { method: 'GET', signal: filter.signal },
  );
  const rawList = Array.isArray(envelope.proposals) ? envelope.proposals : [];
  const parsed: CoreActionProposal[] = [];
  for (const item of rawList) {
    try {
      parsed.push(parseCoreActionProposal(item));
    } catch {
      // Skip malformed or unrecognized future action kinds rather than failing the whole list.
    }
  }
  return parsed;
}

/** Fetch a single Core TypedAction proposal by ID. */
export async function getCoreAction(
  token: string | undefined,
  proposalId: string,
  opts: { signal?: AbortSignal } = {},
): Promise<CoreActionProposal> {
  const envelope = await call<{ proposal?: unknown }>(
    token,
    `/api/loopx/api/actions/${encodeURIComponent(proposalId)}`,
    { method: 'GET', signal: opts.signal },
  );
  return parseCoreActionProposal(envelope.proposal);
}

/** Preview any of the 15 Core TypedActions without applying mutations. */
export async function previewCoreAction(
  token: string | undefined,
  input: CoreActionPreviewInput,
  opts: { signal?: AbortSignal } = {},
): Promise<CoreActionProposal> {
  const context =
    input.context ??
    (input.goalId ? { kind: 'goal', goal_id: input.goalId } : { kind: 'manager', goal_id: null });
  const envelope = await call<{ proposal?: unknown }>(token, '/api/loopx/api/actions/preview', {
    method: 'POST',
    signal: opts.signal,
    body: JSON.stringify({
      action_kind: input.actionKind,
      summary: input.summary,
      context,
      normalized_parameters: input.parameters ?? {},
      idempotency_key: input.idempotencyKey ?? makeIdempotencyKey(),
    }),
  });
  return parseCoreActionProposal(envelope.proposal);
}

/** Apply a previewed Core TypedAction. Throws ActionError with `isStale=true` on HTTP 409 stale. */
export async function applyCoreAction(
  token: string | undefined,
  proposalId: string,
  opts: { signal?: AbortSignal } = {},
): Promise<CoreActionProposal> {
  const envelope = await call<{ proposal?: unknown; turn?: unknown }>(
    token,
    `/api/loopx/api/actions/${encodeURIComponent(proposalId)}/apply`,
    { method: 'POST', body: '{}', signal: opts.signal },
  );
  return parseCoreActionProposal(envelope.proposal, envelope.turn);
}

/** Reject a Core TypedAction proposal. */
export async function rejectCoreAction(
  token: string | undefined,
  proposalId: string,
  opts: { signal?: AbortSignal } = {},
): Promise<CoreActionProposal> {
  const envelope = await call<{ proposal?: unknown }>(
    token,
    `/api/loopx/api/actions/${encodeURIComponent(proposalId)}/reject`,
    { method: 'POST', body: '{}', signal: opts.signal },
  );
  return parseCoreActionProposal(envelope.proposal);
}

/** Defer a Core TypedAction proposal for later review. */
export async function deferCoreAction(
  token: string | undefined,
  proposalId: string,
  opts: { signal?: AbortSignal } = {},
): Promise<CoreActionProposal> {
  const envelope = await call<{ proposal?: unknown }>(
    token,
    `/api/loopx/api/actions/${encodeURIComponent(proposalId)}/defer`,
    { method: 'POST', body: '{}', signal: opts.signal },
  );
  return parseCoreActionProposal(envelope.proposal);
}

/** Cancel a Core TypedAction proposal. */
export async function cancelCoreAction(
  token: string | undefined,
  proposalId: string,
  opts: { signal?: AbortSignal } = {},
): Promise<CoreActionProposal> {
  const envelope = await call<{ proposal?: unknown }>(
    token,
    `/api/loopx/api/actions/${encodeURIComponent(proposalId)}/cancel`,
    { method: 'POST', body: '{}', signal: opts.signal },
  );
  return parseCoreActionProposal(envelope.proposal);
}

/** Regenerate a stale/failed/gated/rejected proposal into a fresh preview proposal. */
export async function regenerateCoreAction(
  token: string | undefined,
  proposalId: string,
  opts: { signal?: AbortSignal } = {},
): Promise<CoreActionProposal> {
  const envelope = await call<{ proposal?: unknown }>(
    token,
    `/api/loopx/api/actions/${encodeURIComponent(proposalId)}/regenerate`,
    { method: 'POST', body: '{}', signal: opts.signal },
  );
  return parseCoreActionProposal(envelope.proposal);
}

function stableJson(value: unknown): string {
  if (value === null || typeof value !== 'object') return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(stableJson).join(',')}]`;
  const entries = Object.entries(value as Record<string, unknown>)
    .filter(([, v]) => v !== undefined)
    .sort(([a], [b]) => a.localeCompare(b));
  return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${stableJson(v)}`).join(',')}}`;
}

/**
 * Safety boundary for single-click stale refresh + apply:
 * a regenerated proposal may be applied automatically in the same click ONLY when it is
 * ready, un-gated, non-operation, permits `apply`, preserves the exact action kind, goal,
 * risk level, and semantic parameters the user already reviewed.
 */
export function canAutoApplyRegeneratedProposal(
  original: Pick<CoreActionProposal, 'actionKind' | 'goalId' | 'riskLevel' | 'parameters'>,
  refreshed: CoreActionProposal,
): boolean {
  if (refreshed.stale || refreshed.status === 'stale') return false;
  if (refreshed.gate !== null || refreshed.status === 'gated') return false;
  if (refreshed.error || refreshed.status === 'failed') return false;
  if (!PREVIEW_READY_STATUSES.has(refreshed.status)) return false;
  if (refreshed.actionKind === 'operation.execute') return false;
  if (refreshed.actionKind !== original.actionKind) return false;
  if (refreshed.goalId !== original.goalId) return false;
  if (refreshed.riskLevel !== original.riskLevel) return false;
  if (refreshed.availableTransitions.length > 0 && !refreshed.availableTransitions.includes('apply')) {
    return false;
  }
  return stableJson(original.parameters) === stableJson(refreshed.parameters);
}

export type CoreActionExecuteResult =
  | { outcome: 'applied'; proposal: CoreActionProposal }
  | { outcome: 'needs_review'; proposal: CoreActionProposal; reason: 'gated' | 'changed' | 'failed' };

/**
 * Single-interaction execution for a reviewed Core action proposal.
 * - For `preview_ready`: applies directly; on HTTP 409 stale, regenerates once and applies
 *   automatically if the refreshed proposal preserves the exact reviewed intent and risk.
 * - For `stale` or `failed`: regenerates once and applies automatically under the same
 *   no-escalation safety boundary; if the refreshed proposal is gated, failed, or changed,
 *   stops cleanly for owner review without writing.
 */
export async function executeCoreActionProposal(
  token: string | undefined,
  proposal: CoreActionProposal,
  opts: { signal?: AbortSignal } = {},
): Promise<CoreActionExecuteResult> {
  const needsRefreshFirst = proposal.stale || proposal.status === 'stale' || proposal.status === 'failed';
  if (!needsRefreshFirst) {
    try {
      const applied = await applyCoreAction(token, proposal.proposalId, opts);
      return { outcome: 'applied', proposal: applied };
    } catch (err) {
      if (!(err instanceof ActionError && err.isStale)) {
        throw err;
      }
      // Fall through to one transparent refresh + safety check + apply.
    }
  }

  const refreshed = await regenerateCoreAction(token, proposal.proposalId, opts);
  if (!canAutoApplyRegeneratedProposal(proposal, refreshed)) {
    const reason = refreshed.gate !== null || refreshed.status === 'gated'
      ? 'gated'
      : refreshed.error || refreshed.status === 'failed'
        ? 'failed'
        : 'changed';
    return { outcome: 'needs_review', proposal: refreshed, reason };
  }
  const applied = await applyCoreAction(token, refreshed.proposalId, opts);
  return { outcome: 'applied', proposal: applied };
}

export const CORE_GOAL_TITLE_MAX = 200;

export async function renameGoal(token: string | undefined, goalId: string, title: string): Promise<{ status: string; title: string }> {
  const trimmed = title.trim();
  if (!trimmed || trimmed.length > CORE_GOAL_TITLE_MAX) {
    throw new ActionError(400, 'invalid_title', `Goal name must contain 1–${CORE_GOAL_TITLE_MAX} characters`);
  }
  const host = getLoopxHostId();
  const checkHost = () => {
    if (getLoopxHostId() !== host) throw new ActionError(409, 'host_changed', 'The selected host changed');
  };
  for (let attempt = 0; ; attempt++) {
    try {
      checkHost();
      const proposal = await previewCoreAction(token, {
        actionKind: 'goal.update', goalId, summary: `Rename goal to ${trimmed}`,
        parameters: { goal_id: goalId, title: trimmed },
      });
      checkHost();
      if (proposal.status !== 'preview_ready' || proposal.actionKind !== 'goal.update'
          || proposal.goalId !== goalId || proposal.parameters.goal_id !== goalId
          || proposal.parameters.title !== trimmed.replace(/\s+/g, ' ') || Object.keys(proposal.parameters).length !== 2) {
        throw new ActionError(409, 'invalid_preview', proposal.error ?? 'Core did not confirm this rename', { proposal });
      }
      const applied = await applyCoreAction(token, proposal.proposalId);
      if (applied.status !== 'applied' || applied.proposalId !== proposal.proposalId) {
        throw new ActionError(409, 'rename_failed', applied.error ?? 'Goal rename was not applied', { proposal: applied });
      }
      return { status: applied.status, title: proposal.parameters.title };
    } catch (error) {
      if (!(error instanceof ActionError)) {
        throw new ActionError(502, 'loopx_core_unavailable', error instanceof Error ? error.message : String(error));
      }
      if (attempt || error.status !== 409 || error.isGated || error.code === 'host_changed'
          || (error.proposal && !error.isStale)) throw error;
    }
  }
}

const LINE_BREAK_OR_SPACE_CTRL = /[\t\n\v\f\r\u0085\u2028\u2029]+/g;
const NON_VISIBLE_CTRL = /[\u0000-\u001F\u007F-\u009F]/g;
const LONE_SURROGATE = /(?:[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF])/g;
const LIFECYCLE_REASON_MAX = 600;

function normalizeLifecycleReason(value: string | undefined): string | undefined {
  if (typeof value !== 'string') return undefined;
  const cleaned = value
    .replace(LONE_SURROGATE, '')
    .replace(LINE_BREAK_OR_SPACE_CTRL, ' ')
    .replace(NON_VISIBLE_CTRL, '')
    .replace(/\s+/g, ' ')
    .trim();
  if (!cleaned) return undefined;
  if (cleaned.length <= LIFECYCLE_REASON_MAX) return cleaned;
  let out = '';
  let len = 0;
  for (const ch of cleaned) {
    if (len + ch.length > LIFECYCLE_REASON_MAX) break;
    out += ch;
    len += ch.length;
  }
  return out.trimEnd() || undefined;
}

/** Preview one lifecycle transition. Nothing changes on the Goal until the apply. */
export async function previewLifecycle(
  token: string | undefined,
  goalId: string,
  operation: LifecycleOperation,
  options: { summary: string; reason?: string; signal?: AbortSignal; sourceFingerprint?: string; hostId?: string | null },
): Promise<LifecycleProposal> {
  const reason = normalizeLifecycleReason(options.reason);
  const envelope = await call<{ proposal?: unknown }>(token, '/api/loopx/api/actions/preview', {
    method: 'POST',
    signal: options.signal,
    body: JSON.stringify({
      action_kind: 'goal.lifecycle',
      summary: options.summary,
      context: { kind: 'goal', goal_id: goalId },
      normalized_parameters: {
        goal_id: goalId,
        operation,
        ...(reason ? { reason } : {}),
        ...(options.sourceFingerprint ? { expected_state_fingerprint: options.sourceFingerprint } : {}),
      },
      idempotency_key: makeIdempotencyKey(),
    }),
  }, options.hostId);
  return parseLifecycleProposal(envelope.proposal);
}

/** Apply a previewed transition. A stale or gated proposal comes back as an error, never as success. */
export async function applyLifecycle(
  token: string | undefined,
  proposalId: string,
  options: { signal?: AbortSignal; hostId?: string | null } = {},
): Promise<LifecycleProposal> {
  const envelope = await call<{ proposal?: unknown }>(
    token,
    `/api/loopx/api/actions/${encodeURIComponent(proposalId)}/apply`,
    { method: 'POST', body: '{}', signal: options.signal },
    options.hostId,
  );
  return parseLifecycleProposal(envelope.proposal);
}
