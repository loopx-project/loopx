import { parseManagerHistory } from './manager';

export interface OriginalConversation {
  sessionId: string;
  goalId: string;
  agentId: string;
  instance: string | null;
  updatedAt: string | null;
}

const base = '/api/loopx/api/chat/sessions';
type Row = Record<string, unknown>;

function object(value: unknown): value is Row {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

async function get(path: string, token: string | undefined, signal: AbortSignal): Promise<Row> {
  const response = await fetch(path, { headers: { Authorization: `Bearer ${token ?? ''}` }, signal });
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

export async function originalConversations(goalId: string, agentId: string, token: string | undefined, signal: AbortSignal) {
  const query = new URLSearchParams({ goal_id: goalId, managed_agent_id: agentId });
  const result = await get(`${base}?${query}`, token, signal);
  const instance = result.goal_instance_id;
  if (result.schema_version !== 'loopx_chat_session_list_v1' || result.goal_id !== goalId || result.managed_agent_id !== agentId
    || !(instance === null || typeof instance === 'string' && instance.length > 0) || !Array.isArray(result.sessions)) {
    throw new Error('Unverified conversation directory');
  }
  return result.sessions.map((row: unknown): OriginalConversation => {
    if (!matches(row, goalId, agentId, instance) || typeof row.session_id !== 'string' || !row.session_id) throw new Error('Invalid session identity');
    return { goalId, agentId, instance, sessionId: row.session_id, updatedAt: typeof row.updated_at === 'string' ? row.updated_at : null };
  });
}

export async function originalHistory(target: OriginalConversation, token: string | undefined, signal: AbortSignal) {
  // Registration or the Goal lifetime can change between opening the list and selecting a row.
  const current = await originalConversations(target.goalId, target.agentId, token, signal);
  if (!current.some(row => row.sessionId === target.sessionId && row.instance === target.instance)) throw new Error('Session no longer registered');
  const snapshot = await get(`${base}/${encodeURIComponent(target.sessionId)}`, token, signal);
  if (snapshot.schema_version !== 'loopx_chat_store_v1' || !matches(snapshot.session, target.goalId, target.agentId, target.instance)
    || snapshot.session.session_id !== target.sessionId || !Array.isArray(snapshot.messages)) throw new Error('Unverified conversation history');
  return parseManagerHistory(snapshot.messages);
}
