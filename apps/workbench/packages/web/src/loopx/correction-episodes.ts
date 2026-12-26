/**
 * Typed Workbench Web client for Core's original-conversation request inventory
 * (`/api/chat/request-inventory`) and CAS-guarded request control
 * (`/api/chat/request-control`), paired with the single-authority L1 correction
 * episode projector from `loopx/control_plane/collaboration/correction_episode.ts`.
 */
import {
  REQUEST_AMENDMENT_OUTCOMES,
  REQUEST_CONTROL_SCHEMA,
  REQUEST_CONTROL_STATES,
  REQUEST_OBSERVATION_STATES,
  type RequestAmendmentOutcome,
} from '../../../../../../loopx/control_plane/collaboration/request_control_contract.ts';
import {
  buildEpisodeInterventionDraft,
  L1_CORRECTION_EPISODE_SCHEMA,
  projectConversationRequestEpisode,
  projectTaskReturnEpisode,
  type CheckedOutputSummary,
  type ConversationRequestEpisodeInput,
  type L1CorrectionEpisode,
  type TaskReturnEpisodeInput,
} from '../../../../../../loopx/control_plane/collaboration/correction_episode.ts';
import { getLoopxHostId } from './host-url';

export {
  buildEpisodeInterventionDraft,
  L1_CORRECTION_EPISODE_SCHEMA,
  projectConversationRequestEpisode,
  projectTaskReturnEpisode,
  type CheckedOutputSummary,
  type ConversationRequestEpisodeInput,
  type L1CorrectionEpisode,
  type TaskReturnEpisodeInput,
};

export interface RequestBriefInputRef {
  ref: string;
  description: string;
  sha256?: string;
}

export interface RequestBrief {
  schema_version: 'collaboration_brief_v0';
  purpose: string;
  context: string;
  constraints: string[];
  inputs: RequestBriefInputRef[];
  acceptance: string[];
  return_requirement: string;
}

export interface RequestControlRoute {
  goalId: string;
  goalInstanceId: string;
  agentId: string;
  requestId: string;
  sessionId: string;
  turnId: string;
}

export interface RequestControlTerminalEffect {
  digest: string;
  binding: { requestRevision: number; operationId: string };
  terminal: {
    operationId: string;
    reservationDigest: string;
    outcome: RequestAmendmentOutcome;
    goalChanged: boolean;
    goalRevision: number | null;
    todoId: string | null;
    receiptSha256: string;
  };
}

export interface RequestControlView {
  schemaVersion: typeof REQUEST_CONTROL_SCHEMA;
  requestId: string;
  goalId: string;
  goalInstanceId: string;
  receiverAgentId: string;
  revision: number;
  controlVersion: number;
  revisionDigest: string;
  brief: RequestBrief;
  reason: string;
  readAt: string | null;
  readReadback: (typeof REQUEST_OBSERVATION_STATES)[number];
  assessment: { decision: string; reason: string; assessedAt: string } | null;
  assessmentReadback: (typeof REQUEST_OBSERVATION_STATES)[number];
  controlState: (typeof REQUEST_CONTROL_STATES)[number];
  cancellation: { operationId: string; reason: string; requestedAt: string } | null;
  activeReservation: { digest: string; requestRevision: number; operationId: string } | null;
  terminalEffects: RequestControlTerminalEffect[];
  executionAuthorityGranted: false;
}

export interface ConversationRequestRow {
  requestId: string;
  goalId: string;
  agentId: string;
  unfinished: boolean;
  agendaStep: string | null;
  pendingReturnCount: number;
  controlState: string | null;
  brief: RequestBrief | null;
  sourceQuestion: string;
  requestRevision: number | null;
  readStatus: string;
  decision: string;
  decisionReason: string | null;
  returns: Array<{
    phase: string;
    status: string;
    requestRevision: number | null;
    error: string | null;
    disposition: string | null;
    check: CheckedOutputSummary | null;
  }>;
  linkedTodos: Array<{ todoId: string; title: string | null; status: string | null }>;
  evidenceRefs: string[];
  warnings: string[];
  sourceSessionId: string;
  sourceTurnId: string;
  lastEventAt: string | null;
}

export interface ConversationRequestInventory {
  sessionId: string;
  rows: ConversationRequestRow[];
  pendingCount: number;
  matched: number;
  nextOffset: number | null;
  observedAt: string;
  partial: boolean;
  unreadable: number;
}

export class RequestControlApiError extends Error {
  constructor(
    readonly status: number,
    readonly errorCode: string | null,
    message: string,
  ) {
    super(message);
  }
}

type Rec = Record<string, unknown>;

function rec(value: unknown, label = 'payload'): Rec {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error(`Invalid ${label}`);
  }
  return value as Rec;
}

function str(value: unknown): string | null {
  return typeof value === 'string' && value.length > 0 ? value : null;
}

function nonNegInt(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null;
}

function posInt(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0 ? value : null;
}

function strArray(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === 'string');
}

function parseBrief(raw: unknown): RequestBrief | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const row = raw as Rec;
  if (row.schema_version !== 'collaboration_brief_v0') return null;
  const purpose = typeof row.purpose === 'string' ? row.purpose : '';
  const context = typeof row.context === 'string' ? row.context : '';
  const returnRequirement = typeof row.return_requirement === 'string' ? row.return_requirement : '';
  const inputs: RequestBriefInputRef[] = Array.isArray(row.inputs)
    ? row.inputs.flatMap(entry => {
      if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return [];
      const item = entry as Rec;
      const ref = str(item.ref);
      const description = typeof item.description === 'string' ? item.description : '';
      if (!ref) return [];
      const sha256 = str(item.sha256);
      return [sha256 ? { ref, description, sha256 } : { ref, description }];
    })
    : [];
  return {
    schema_version: 'collaboration_brief_v0',
    purpose,
    context,
    constraints: strArray(row.constraints),
    inputs,
    acceptance: strArray(row.acceptance),
    return_requirement: returnRequirement,
  };
}

function parseCheckedOutput(raw: unknown): CheckedOutputSummary | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const item = raw as Rec;
  const ref = str(item.ref);
  const criterion = str(item.criterion_id);
  const sha256 = str(item.sha256);
  const checkedAt = str(item.checked_at);
  const state = item.state;
  if (!ref || !criterion || !sha256 || !checkedAt
    || (state !== 'current' && state !== 'stale' && state !== 'unavailable')) {
    return null;
  }
  return { ref, criterion, sha256, checkedAt, state };
}

async function fetchLoopxJson(
  token: string,
  path: string,
  init: RequestInit = {},
): Promise<unknown> {
  const headers = new Headers(init.headers);
  headers.set('Authorization', `Bearer ${token}`);
  if (init.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  const res = await fetch(path, { ...init, headers, cache: 'no-store' });
  let parsed: unknown = null;
  try {
    parsed = await res.json();
  } catch {
    parsed = null;
  }
  if (!res.ok) {
    const body = parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed as Rec : null;
    const errorCode = str(body?.error_code) ?? str(body?.code);
    const message = str(body?.error) ?? `HTTP ${res.status}`;
    throw new RequestControlApiError(res.status, errorCode, message);
  }
  return parsed;
}

export async function fetchConversationRequestInventory(
  token: string,
  sessionId: string,
  options: {
    history?: boolean;
    offset?: number;
    limit?: number;
    search?: string;
    includeWork?: boolean;
    signal?: AbortSignal;
  } = {},
): Promise<ConversationRequestInventory> {
  if (getLoopxHostId() || !token || !sessionId) {
    throw new Error('Local owner session required');
  }
  const query = new URLSearchParams({
    session_id: sessionId,
    view: options.history ? 'history' : 'unfinished',
    offset: String(options.offset ?? 0),
    search: (options.search ?? '').slice(0, 200),
    include_work: String(options.includeWork ?? true),
  });
  if (options.limit && options.limit !== 12) query.set('limit', String(options.limit));
  const payload = rec(
    await fetchLoopxJson(token, `/api/loopx/api/chat/request-inventory?${query}`, { signal: options.signal }),
    'request inventory',
  );
  if (payload.ok !== true || payload.session_id !== sessionId || !Array.isArray(payload.rows)) {
    throw new Error('Invalid request inventory response');
  }
  const coverage = rec(payload.coverage, 'coverage');
  const unreadable = nonNegInt(coverage.unreadable) ?? 0;
  const rows: ConversationRequestRow[] = payload.rows.map(raw => {
    const item = rec(raw, 'request row');
    const requestId = str(item.request_id);
    const goalId = str(item.goal_id);
    const agentId = str(item.agent_id);
    const sourceSessionId = str(item.source_session_id);
    const sourceTurnId = str(item.source_turn_id);
    if (!requestId || !goalId || !agentId || !sourceSessionId || !sourceTurnId) {
      throw new Error('Incomplete request inventory row');
    }
    const agenda = item.agenda && typeof item.agenda === 'object' && !Array.isArray(item.agenda)
      ? item.agenda as Rec : null;
    const rawReturns = Array.isArray(item.returns) ? item.returns : [];
    const returns = rawReturns.map(entry => {
      const r = rec(entry, 'return');
      return {
        phase: str(r.phase) ?? 'conclusion',
        status: str(r.status) ?? 'unknown',
        requestRevision: posInt(r.request_revision),
        error: str(r.error),
        disposition: str(r.requester_disposition),
        check: parseCheckedOutput(r.checked_output),
      };
    });
    const rawTodos = Array.isArray(item.linked_todos) ? item.linked_todos : [];
    const linkedTodos = rawTodos.flatMap(entry => {
      if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return [];
      const td = entry as Rec;
      const todoId = str(td.todo_id);
      if (!todoId) return [];
      return [{ todoId, title: str(td.title), status: str(td.status) }];
    });
    return {
      requestId,
      goalId,
      agentId,
      unfinished: item.unfinished === true,
      agendaStep: str(agenda?.step),
      pendingReturnCount: nonNegInt(agenda?.pending_return_count) ?? 0,
      controlState: str(item.control_state),
      brief: parseBrief(item.brief),
      sourceQuestion: typeof item.source_question === 'string' ? item.source_question : '',
      requestRevision: posInt(item.request_revision),
      readStatus: str(item.read_status) ?? 'unknown',
      decision: str(item.decision) ?? 'not_recorded',
      decisionReason: str(item.decision_reason),
      returns,
      linkedTodos,
      evidenceRefs: strArray(item.evidence_refs),
      warnings: strArray(item.warnings),
      sourceSessionId,
      sourceTurnId,
      lastEventAt: str(item.last_event_at),
    };
  });
  return {
    sessionId,
    rows,
    pendingCount: nonNegInt(payload.pending_count) ?? 0,
    matched: nonNegInt(payload.matched) ?? rows.length,
    nextOffset: nonNegInt(payload.next_offset),
    observedAt: str(payload.observed_at) ?? '',
    partial: coverage.scan_complete !== true || unreadable > 0,
    unreadable,
  };
}

function parseRequestControlView(raw: unknown): RequestControlView {
  const row = rec(raw, 'request control view');
  if (row.schema_version !== REQUEST_CONTROL_SCHEMA || row.execution_authority_granted !== false) {
    throw new Error('Invalid request control contract');
  }
  const goalRef = rec(row.goal_ref, 'goal_ref');
  const brief = parseBrief(row.brief);
  const revision = posInt(row.revision);
  const controlVersion = nonNegInt(row.control_version);
  const controlState = str(row.control_state);
  const readReadback = str(row.read_readback);
  const assessmentReadback = str(row.assessment_readback);
  const requestId = str(row.request_id);
  const goalId = str(goalRef.goal_id);
  const goalInstanceId = str(goalRef.goal_instance_id);
  const receiverAgentId = str(row.receiver_agent_id);
  const revisionDigest = str(row.revision_digest);
  if (!brief || !revision || controlVersion === null || !requestId || !goalId || !goalInstanceId
    || !receiverAgentId || !revisionDigest
    || !controlState || !(REQUEST_CONTROL_STATES as readonly string[]).includes(controlState)
    || !readReadback || !(REQUEST_OBSERVATION_STATES as readonly string[]).includes(readReadback)
    || !assessmentReadback || !(REQUEST_OBSERVATION_STATES as readonly string[]).includes(assessmentReadback)) {
    throw new Error('Malformed request control fields');
  }
  const rawAssessment = row.assessment && typeof row.assessment === 'object' && !Array.isArray(row.assessment)
    ? row.assessment as Rec : null;
  const assessment = rawAssessment && str(rawAssessment.decision) && str(rawAssessment.assessed_at)
    ? {
      decision: String(rawAssessment.decision),
      reason: typeof rawAssessment.reason === 'string' ? rawAssessment.reason : '',
      assessedAt: String(rawAssessment.assessed_at),
    } : null;
  const rawCancel = row.cancellation && typeof row.cancellation === 'object' && !Array.isArray(row.cancellation)
    ? row.cancellation as Rec : null;
  const cancellation = rawCancel && str(rawCancel.operation_id) && str(rawCancel.requested_at)
    ? {
      operationId: String(rawCancel.operation_id),
      reason: typeof rawCancel.reason === 'string' ? rawCancel.reason : '',
      requestedAt: String(rawCancel.requested_at),
    } : null;
  const rawActive = row.active_reservation && typeof row.active_reservation === 'object' && !Array.isArray(row.active_reservation)
    ? row.active_reservation as Rec : null;
  const activeBinding = rawActive?.binding && typeof rawActive.binding === 'object' && !Array.isArray(rawActive.binding)
    ? rawActive.binding as Rec : null;
  const activeReservation = rawActive && activeBinding && str(rawActive.digest) && str(activeBinding.operation_id)
    ? {
      digest: String(rawActive.digest),
      requestRevision: posInt(activeBinding.request_revision) ?? revision,
      operationId: String(activeBinding.operation_id),
    } : null;
  const rawTerminals = Array.isArray(row.terminal_effects) ? row.terminal_effects : [];
  const terminalEffects: RequestControlTerminalEffect[] = rawTerminals.flatMap(entry => {
    if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return [];
    const item = entry as Rec;
    const binding = item.binding && typeof item.binding === 'object' ? item.binding as Rec : null;
    const terminal = item.terminal && typeof item.terminal === 'object' ? item.terminal as Rec : null;
    const outcome = str(terminal?.outcome);
    if (!binding || !terminal || !str(item.digest) || !str(binding.operation_id)
      || !str(terminal.operation_id) || !str(terminal.reservation_digest) || !str(terminal.receipt_sha256)
      || !outcome || !(REQUEST_AMENDMENT_OUTCOMES as readonly string[]).includes(outcome)) {
      return [];
    }
    return [{
      digest: String(item.digest),
      binding: {
        requestRevision: posInt(binding.request_revision) ?? 1,
        operationId: String(binding.operation_id),
      },
      terminal: {
        operationId: String(terminal.operation_id),
        reservationDigest: String(terminal.reservation_digest),
        outcome: outcome as RequestAmendmentOutcome,
        goalChanged: terminal.goal_changed === true,
        goalRevision: nonNegInt(terminal.goal_revision),
        todoId: str(terminal.todo_id),
        receiptSha256: String(terminal.receipt_sha256),
      },
    }];
  });
  return {
    schemaVersion: REQUEST_CONTROL_SCHEMA,
    requestId,
    goalId,
    goalInstanceId,
    receiverAgentId,
    revision,
    controlVersion,
    revisionDigest,
    brief,
    reason: typeof row.reason === 'string' ? row.reason : '',
    readAt: str(row.read_at),
    readReadback: readReadback as (typeof REQUEST_OBSERVATION_STATES)[number],
    assessment,
    assessmentReadback: assessmentReadback as (typeof REQUEST_OBSERVATION_STATES)[number],
    controlState: controlState as (typeof REQUEST_CONTROL_STATES)[number],
    cancellation,
    activeReservation,
    terminalEffects,
    executionAuthorityGranted: false,
  };
}

function routeFields(route: RequestControlRoute): Record<string, string> {
  return {
    goal_id: route.goalId,
    goal_instance_id: route.goalInstanceId,
    agent_id: route.agentId,
    request_id: route.requestId,
    session_id: route.sessionId,
    turn_id: route.turnId,
  };
}

export async function fetchRequestControl(
  token: string,
  route: RequestControlRoute,
  signal?: AbortSignal,
): Promise<RequestControlView> {
  if (getLoopxHostId() || !token) throw new Error('Local owner required');
  const query = new URLSearchParams(routeFields(route));
  const payload = rec(
    await fetchLoopxJson(token, `/api/loopx/api/chat/request-control?${query}`, { signal }),
    'request control response',
  );
  if (payload.ok !== true || !payload.view) {
    throw new Error('Request control readback unavailable');
  }
  return parseRequestControlView(payload.view);
}

export async function applyRequestControl(
  token: string,
  route: RequestControlRoute,
  operation: 'revise' | 'cancel' | 'recover',
  parameters: Record<string, unknown>,
  execute: boolean,
): Promise<{ ok: boolean; view: RequestControlView | null; readbackErrors: string[] }> {
  if (getLoopxHostId() || !token) throw new Error('Local owner required');
  const payload = rec(
    await fetchLoopxJson(token, '/api/loopx/api/chat/request-control', {
      method: 'POST',
      body: JSON.stringify({ ...routeFields(route), operation, parameters, execute }),
    }),
    'request control write',
  );
  const rawView = payload.view ?? payload.request_control ?? null;
  const view = rawView ? parseRequestControlView(rawView) : null;
  const recovery = payload.effect_recovery && typeof payload.effect_recovery === 'object' && !Array.isArray(payload.effect_recovery)
    ? payload.effect_recovery as Rec : null;
  const readbackErrors = [
    ...strArray(payload.readback_errors),
    ...strArray(recovery?.readback_errors),
  ];
  return { ok: payload.ok === true, view, readbackErrors };
}
