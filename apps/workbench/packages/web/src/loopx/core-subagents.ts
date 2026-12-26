import { loopxApiPath } from './host-url';

export type CoreAsyncSubagentStatus =
  | 'queued'
  | 'running'
  | 'completed'
  | 'failed'
  | 'cancelled'
  | 'timed_out';

export type CoreAsyncSubagentCallbackState = 'pending' | 'delivered' | 'skipped';

export interface CoreAsyncSubagentItem {
  child_session_id: string;
  parent_session_id: string;
  parent_turn_id: string | null;
  role: string;
  depth: number;
  agent_id: string;
  model: string | null;
  reasoning_effort: string | null;
  status: CoreAsyncSubagentStatus;
  child_turn_id: string | null;
  error_code: string | null;
  callback_mode: 'auto_wake' | 'passive';
  callback_state: CoreAsyncSubagentCallbackState;
  callback_reason: string | null;
  callback_turn_id: string | null;
  delivered_at: string | null;
  created_at: string | null;
  updated_at: string | null;
  last_activity_at: string | null;
  summary_preview: string | null;
}

export interface CoreAsyncSubagentMessage {
  id: string;
  role: string;
  text: string;
  turn_id: string | null;
  created_at: string | null;
}

export interface CoreAsyncSubagentListResponse {
  ok: true;
  parent_session_id: string;
  subagents: CoreAsyncSubagentItem[];
  total_count: number;
  active_count: number;
  truncated: boolean;
}

export interface CoreAsyncSubagentDetailResponse {
  ok: true;
  subagent: CoreAsyncSubagentItem | null;
  messages: CoreAsyncSubagentMessage[];
}

function authHeaders(token: string | undefined, includeJson = false): Record<string, string> {
  return {
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...(includeJson ? { 'Content-Type': 'application/json' } : {}),
  };
}

function subagentsPath(parentSessionId: string, hostId?: string | null): string {
  return loopxApiPath(`/api/loopx/api/chat/sessions/${encodeURIComponent(parentSessionId)}/subagents`, hostId);
}

function subagentDetailPath(parentSessionId: string, childSessionId: string, hostId?: string | null): string {
  return loopxApiPath(
    `/api/loopx/api/chat/sessions/${encodeURIComponent(parentSessionId)}/subagents/${encodeURIComponent(childSessionId)}`,
    hostId,
  );
}

export function isActiveCoreAsyncSubagent(item: Pick<CoreAsyncSubagentItem, 'status'>): boolean {
  return item.status === 'running' || item.status === 'queued';
}

export async function fetchCoreAsyncSubagents(
  token: string | undefined,
  sessionId: string,
  signal?: AbortSignal,
  hostId?: string | null,
): Promise<CoreAsyncSubagentItem[]> {
  const response = await fetch(subagentsPath(sessionId, hostId), {
    headers: authHeaders(token),
    signal,
  });
  if (!response.ok) {
    throw new Error(`Failed to load async subagents (${response.status})`);
  }
  const data = (await response.json()) as Partial<CoreAsyncSubagentListResponse>;
  return Array.isArray(data.subagents) ? data.subagents : [];
}

export async function readCoreAsyncSubagent(
  token: string | undefined,
  sessionId: string,
  childId: string,
  signal?: AbortSignal,
  hostId?: string | null,
): Promise<CoreAsyncSubagentDetailResponse> {
  const response = await fetch(subagentDetailPath(sessionId, childId, hostId), {
    headers: authHeaders(token),
    signal,
  });
  if (!response.ok) {
    throw new Error(`Failed to read async subagent (${response.status})`);
  }
  return (await response.json()) as CoreAsyncSubagentDetailResponse;
}

export async function cancelCoreAsyncSubagent(
  token: string | undefined,
  sessionId: string,
  childId: string,
  signal?: AbortSignal,
  hostId?: string | null,
): Promise<CoreAsyncSubagentDetailResponse> {
  const response = await fetch(`${subagentDetailPath(sessionId, childId, hostId)}/cancel`, {
    method: 'POST',
    headers: authHeaders(token, true),
    body: '{}',
    signal,
  });
  if (!response.ok) {
    throw new Error(`Failed to stop async subagent (${response.status})`);
  }
  return (await response.json()) as CoreAsyncSubagentDetailResponse;
}
