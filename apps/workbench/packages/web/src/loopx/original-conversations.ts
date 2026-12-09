import { parseManagerHistory } from './manager';
import { loopxApiPath } from './host-url';
import type { HostTurnObservation } from './status';

export interface OriginalConversation {
  sessionId: string;
  goalId: string;
  agentId: string;
  instance: string | null;
  createdAt?: string;
  updatedAt: string | null;
  transcriptRevision?: string | null;
}

export class OriginalSessionUnavailableError extends Error {}

const base = '/api/loopx/api/chat/sessions';
type Row = Record<string, unknown>;

function object(value: unknown): value is Row {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function parseTranscriptRevision(value: unknown): string | null {
  return typeof value === 'string' && value.trim().length > 0 ? value : null;
}

async function get(path: string, token: string | undefined, signal: AbortSignal, hostId?: string | null): Promise<Row> {
  const response = await fetch(loopxApiPath(path, hostId), { headers: { Authorization: `Bearer ${token ?? ''}` }, signal });
  if (!response.ok) throw new Error('Core conversation read failed');
  const result: unknown = await response.json();
  if (!object(result) || result.ok !== true) throw new Error('Invalid Core reply');
  return result;
}

function matches(row: unknown, goalId: string, agentId: string, instance: string | null): row is Row {
  return object(row) && row.goal_id === goalId && row.managed_agent_id === agentId
    && row.goal_instance_id === instance && row.channel_id === `agent.${agentId}`
    && row.session_mode === 'managed_runtime' && row.status !== 'closed';
}

export async function originalConversations(goalId: string, agentId: string, token: string | undefined, signal: AbortSignal, hostId?: string | null) {
  const query = new URLSearchParams({ goal_id: goalId, managed_agent_id: agentId });
  const result = await get(`${base}?${query}`, token, signal, hostId);
  const instance = result.goal_instance_id;
  if (result.schema_version !== 'loopx_chat_session_list_v1' || result.goal_id !== goalId || result.managed_agent_id !== agentId
    || !(instance === null || typeof instance === 'string' && instance.length > 0) || !Array.isArray(result.sessions)) {
    throw new Error('Unverified conversation directory');
  }
  return result.sessions.map((row: unknown): OriginalConversation => {
    if (!matches(row, goalId, agentId, instance) || typeof row.session_id !== 'string' || !row.session_id) throw new Error('Invalid session identity');
    return {
      goalId,
      agentId,
      instance,
      sessionId: row.session_id,
      ...(typeof row.created_at === 'string' && Number.isFinite(Date.parse(row.created_at)) ? { createdAt: row.created_at } : {}),
      updatedAt: typeof row.updated_at === 'string' ? row.updated_at : null,
      transcriptRevision: parseTranscriptRevision(row.transcript_revision),
    };
  });
}

export type OriginalConversationsProbe = 'available' | 'empty' | 'error';

/** Lightweight read-only probe distinguishing active Core sessions, confirmed empty, and read failure. */
/** True when a registered agent has an observed external host thread, so External runs has real read-only rows without any Core session. */
export function hasRegisteredExternalThreads(
  agents: readonly string[] | undefined,
  hostTurns: HostTurnObservation | null | undefined,
): boolean {
  if (!agents?.length || !hostTurns?.threads.length) return false;
  const registered = new Set(agents.map((id) => id.trim()).filter(Boolean));
  return hostTurns.threads.some((row) => registered.has(row.agent));
}

export async function probeOriginalConversations(
  goalId: string,
  agents: readonly string[] | undefined,
  token: string | undefined,
  signal: AbortSignal,
): Promise<OriginalConversationsProbe> {
  if (!agents?.length) return 'empty';
  const unique = [...new Set(agents.map((id) => id.trim()).filter(Boolean))];
  if (!unique.length) return 'empty';
  let failed = false;
  for (const agentId of unique) {
    if (signal.aborted) return 'error';
    try {
      const rows = await originalConversations(goalId, agentId, token, signal);
      if (rows.length > 0) return 'available';
    } catch {
      if (signal.aborted) return 'error';
      failed = true;
    }
  }
  return failed ? 'error' : 'empty';
}

export async function originalHistory(target: OriginalConversation, token: string | undefined, signal: AbortSignal) {
  const current = await readOriginalHistory(target, token, signal);
  return current!.messages;
}

/** A visible reader checks the small directory before downloading a changed transcript. */
export async function readOriginalHistory(target: OriginalConversation, token: string | undefined, signal: AbortSignal, previousRevision?: string | null) {
  // Registration or the Goal lifetime can change between opening the list and selecting a row.
  const current = await originalConversations(target.goalId, target.agentId, token, signal);
  const row = current.find(row => row.sessionId === target.sessionId && row.instance === target.instance);
  if (!row) throw new OriginalSessionUnavailableError('Session no longer registered');
  const rowRevision = row.transcriptRevision ?? null;
  if (rowRevision !== null && previousRevision != null && rowRevision === previousRevision) return null;
  const snapshot = await get(`${base}/${encodeURIComponent(target.sessionId)}`, token, signal);
  if (snapshot.schema_version !== 'loopx_chat_store_v1' || !matches(snapshot.session, target.goalId, target.agentId, target.instance)
    || snapshot.session.session_id !== target.sessionId || !Array.isArray(snapshot.messages)) throw new OriginalSessionUnavailableError('Unverified conversation history');
  const snapshotRevision = parseTranscriptRevision(snapshot.session.transcript_revision);
  return {
    messages: parseManagerHistory(snapshot.messages),
    transcriptRevision: snapshotRevision ?? rowRevision,
    updatedAt: row.updatedAt,
  };
}

export interface OriginalOarStatus {
  kind: 'idle' | 'running';
  phase?: 'waiting_model' | 'thinking' | 'responding' | 'compacting' | 'tool';
  lastOutcome?: 'completed' | 'aborted' | 'failed';
  contextPercent?: number;
  persistenceDegraded?: true;
  failedRecordCount?: number;
  model?: string;
  effort?: string;
}

export function parseOarObservation(raw: unknown, source: 'core' | 'thread', id: string): OriginalOarStatus | null {
  if (!object(raw) || raw.ok !== true || raw[source === 'core' ? 'session_id' : 'thread_id'] !== id ||
    !('observation' in raw)) throw new Error('OAR status session identity mismatch');
  const observation = raw.observation;
  if (observation === null) return null;
  if (!object(observation) ||
    (observation.kind !== 'running' && observation.kind !== 'idle')) throw new Error('Invalid OAR status');
  const result: OriginalOarStatus = { kind: observation.kind };
  if ('phase' in observation) {
    const phase = observation.phase;
    if (phase !== 'waiting_model' && phase !== 'thinking' && phase !== 'responding' && phase !== 'compacting' && phase !== 'tool') throw new Error('Invalid OAR phase');
    result.phase = phase;
  }
  if ('last_outcome' in observation) {
    const outcome = observation.last_outcome;
    if (outcome !== 'completed' && outcome !== 'aborted' && outcome !== 'failed') throw new Error('Invalid OAR outcome');
    result.lastOutcome = outcome;
  }
  if ('context_percent' in observation) {
    const pct = observation.context_percent;
    if (typeof pct !== 'number' || !Number.isFinite(pct) || pct < 0 || pct > 100) throw new Error('Invalid OAR context usage');
    result.contextPercent = pct;
  }
  if ('persistence_degraded' in observation && observation.persistence_degraded === true) {
    result.persistenceDegraded = true;
    if ('failed_record_count' in observation && typeof observation.failed_record_count === 'number' &&
      Number.isSafeInteger(observation.failed_record_count) && observation.failed_record_count > 0) {
      result.failedRecordCount = observation.failed_record_count;
    }
  }
  for (const field of ['model', 'effort'] as const) {
    const value = observation[field];
    if (typeof value === 'string' && value.length <= 160 && value.trim() && !/[\p{C}\p{Zl}\p{Zp}]/u.test(value)) result[field] = value;
  }
  return result;
}

/** Read Core OAR status strictly via the verified bound Core session ID. */
export async function originalOarStatus(
  target: OriginalConversation,
  token: string | undefined,
  signal: AbortSignal,
): Promise<OriginalOarStatus | null> {
  if (!target.sessionId) return null;
  const reply = await get(`${base}/${encodeURIComponent(target.sessionId)}/oar-status`, token, signal);
  if (reply.goal_id !== target.goalId || reply.managed_agent_id !== target.agentId || reply.goal_instance_id !== target.instance) {
    throw new Error('OAR status managed session identity mismatch');
  }
  return parseOarObservation(reply, 'core', target.sessionId);
}

export interface OriginalTaskAttempt { todo: string; operation: string; declined?: true }

export class OriginalTaskDeclined extends Error {}

export async function originalTaskTurn(target: OriginalConversation, token: string | undefined, signal: AbortSignal,
  attempt: OriginalTaskAttempt, submit = false, beforePost?: () => void) {
  await originalHistory(target, token, signal);
  const path = base + '/' + encodeURIComponent(target.sessionId) + '/native-turn';
  const query = new URLSearchParams({ agent_id: target.agentId, operation_id: attempt.operation });
  const before = await get(path + '?' + query, token, signal);
  if (before.session_id !== target.sessionId || before.managed_agent_id !== target.agentId ||
    !Array.isArray(before.registered_agents) || !before.registered_agents.includes(target.agentId)) throw new Error('Unverified native session');
  let turn = before.turn;
  if (turn === null && submit) {
    if (before.available !== true) throw new Error('Managed turn unavailable');
    beforePost?.();
    const res = await fetch(loopxApiPath(path), { method: 'POST', signal, headers: { Authorization: 'Bearer ' + (token ?? ''), 'Content-Type': 'application/json' },
      body: JSON.stringify({ agent_id: target.agentId, todo_id: attempt.todo, operation_id: attempt.operation }) });
    if (!res.ok) {
      const error: unknown = res.status === 409 ? await res.json() : null;
      if (object(error) && error.ok === false && error.error_code === 'managed_turn_unavailable') {
        throw new OriginalTaskDeclined('Managed turn declined');
      }
      throw new Error('Managed submission unconfirmed');
    }
    const ack: unknown = await res.json();
    if (!object(ack) || ack.ok !== true || ack.session_id !== target.sessionId || typeof ack.created !== 'boolean') throw new Error('Invalid managed acknowledgement');
    turn = ack.turn;
  }
  if (turn === null) return null;
  if (!object(turn) || turn.session_id !== target.sessionId || turn.origin !== 'native_loopx' || turn.loopx_execution !== true
    || turn.client_turn_id !== 'managed.' + attempt.operation || typeof turn.turn_id !== 'string' || !turn.turn_id
    || typeof turn.status !== 'string' || !object(turn.loopx_request)) throw new Error('Invalid managed turn');
  const {actor, operation, todo_id} = turn.loopx_request;
  if (!object(actor) || actor.goal_id !== target.goalId || actor.session_id !== target.sessionId || actor.agent_id !== target.agentId
    || actor.goal_instance_id !== target.instance || operation !== 'native_turn' || todo_id !== attempt.todo) throw new Error('Managed identity mismatch');
  const native = object(turn.response) && turn.response.native_loopx;
  const validation = object(native) && object(native.validation) && native.validation;
  const lineage = object(native) && object(native.receipt) && native.receipt.lineage;
  const validated = turn.status === 'completed' && object(native) && native.status === 'committed'
    && object(lineage) && lineage.goal_id === target.goalId && lineage.agent_id === target.agentId && lineage.todo_id === attempt.todo
    && validation && validation.status === 'passed' && validation.ok === true;
  return { turnId: turn.turn_id, status: turn.status, validated: Boolean(validated) };
}
