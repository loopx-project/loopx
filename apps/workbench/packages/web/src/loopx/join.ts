/**
 * Opening a new LoopX conversation on a Goal that already exists (the daemon's own
 * `/api/loopx/launch/join`). The daemon verifies the registered Goal workspace.
 */

import type { JoinCoreBindingResult } from '../../../daemon/src/adapters/loopx/core';
import type { Api, Thread } from '../api';
import { t } from '../i18n';
import { goalConversation } from './goal-navigation';
import { loopxApiPath } from './host-url';

export interface JoinGoalInput {
  clientRequestId?: string;
  goalId: string;
  agent: string;
  /** The first message; when empty the thread opens with an empty composer, as a new thread does. */
  text?: string;
  /** If supplied, must match the Goal's registered workspace. */
  cwd?: string;
}

export interface JoinGoalResult {
  threadId: string;
  goalId: string;
  workspace: string;
  permission: string;
  turnId?: string | null;
  coreBinding?: JoinCoreBindingResult | null;
}

function readBinding(raw: unknown, threadId: string): JoinCoreBindingResult | null {
  if (!raw || typeof raw !== 'object') return null;
  const row = raw as Record<string, unknown>;
  const { status, hostSurface, agentId, reason } = row;
  if ((status !== 'recorded' && status !== 'agent_not_registered' && status !== 'unavailable')
    || hostSurface !== 'workbench' || row.threadId !== threadId || typeof agentId !== 'string' || !agentId.trim()) return null;
  return { status, hostSurface, threadId, agentId, ...(typeof reason === 'string' ? { reason } : {}) };
}

export async function readJoinedThread(api: Pick<Api, 'thread'>, goalId: string, joined: JoinGoalResult, signal?: AbortSignal): Promise<Thread> {
  const thread = await api.thread(joined.threadId, signal);
  if (joined.goalId !== goalId || goalConversation(goalId, [thread], joined.threadId) !== thread) {
    throw new Error(t('loopx.goal.stateUnavailable'));
  }
  return thread;
}

export async function joinGoalConversation(token: string | undefined, input: JoinGoalInput, signal?: AbortSignal): Promise<JoinGoalResult> {
  const res = await fetch(loopxApiPath('/api/loopx/launch/join'), {
    method: 'POST', signal,
    headers: { Authorization: `Bearer ${token ?? ''}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({
      goalId: input.goalId, agent: input.agent, clientRequestId: input.clientRequestId,
      ...(input.text ? { text: input.text } : {}), ...(input.cwd ? { cwd: input.cwd } : {}),
    }),
  });
  const json = (await res.json().catch(() => null) ?? {}) as Record<string, unknown>;
  if (!res.ok || typeof json.threadId !== 'string' || !json.threadId.trim()) {
    throw new Error(typeof json.error === 'string' && json.error.trim() ? json.error : `HTTP ${res.status}`);
  }
  return {
    threadId: json.threadId, goalId: String(json.goalId ?? input.goalId), workspace: String(json.workspace ?? ''),
    permission: String(json.permission ?? ''), turnId: typeof json.turnId === 'string' ? json.turnId : null,
    ...('coreBinding' in json ? { coreBinding: readBinding(json.coreBinding, json.threadId) } : {}),
  };
}
