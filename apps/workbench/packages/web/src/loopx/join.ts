/**
 * Opening a new LoopX conversation on a Goal that already exists (the daemon's own
 * `/api/loopx/launch/join`). The daemon verifies the registered Goal workspace.
 */

import { useLayoutEffect, useMemo, useRef, useState } from 'react';
import { randomUuid } from '../random-id';
import type { JoinCoreBindingResult } from '../../../daemon/src/adapters/loopx/core';
import type { Api, Thread } from '../api';
import { t } from '../i18n';
import { formatLoopxErrorMessage, LoopxError, type GoalPermission, type LaunchImage, type StagedLaunchUploads } from './launch';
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
  model?: string;
  effort?: string;
  permission?: GoalPermission;
  /** Open as a Core managed_runtime conversation instead of a local Workbench join. */
  managed?: boolean;
  continueGoal?: boolean;
  unrestrictedExecutor?: string;
  images?: readonly LaunchImage[];
  stagedUploads?: StagedLaunchUploads;
}

export interface JoinGoalResult {
  threadId: string;
  goalId: string;
  workspace: string;
  permission: string;
  turnId?: string | null;
  coreBinding?: JoinCoreBindingResult | null;
  managedAgentId?: string;
  sessionId?: string;
  delivery?: 'uncertain';
}

function readBinding(raw: unknown, threadId: string): JoinCoreBindingResult | null {
  if (!raw || typeof raw !== 'object') return null;
  const row = raw as Record<string, unknown>;
  const { status, hostSurface, agentId, reason } = row;
  if ((status !== 'recorded' && status !== 'agent_not_registered' && status !== 'unavailable')
    || hostSurface !== 'workbench' || row.threadId !== threadId || typeof agentId !== 'string' || !agentId.trim()) return null;
  return { status, hostSurface, threadId, agentId, ...(typeof reason === 'string' ? { reason } : {}) };
}

export function coreBindingNoticeMessage(binding: JoinCoreBindingResult | null | undefined): string {
  if (!binding) return t('loopx.newChat.unavailable');
  if (binding.status === 'agent_not_registered' || binding.reason === 'agent_not_registered') {
    return t('loopx.newChat.notRegistered');
  }
  switch (binding.reason) {
    case 'goal_not_found':
      return t('loopx.newChat.reason.goalNotFound');
    case 'source_registry_missing':
    case 'source_registry_goal_missing':
    case 'source_registry_invalid':
      return t('loopx.newChat.reason.sourceRegistryMissing');
    case 'global_registry_write_denied':
    case 'registry_write_denied':
      return t('loopx.newChat.reason.writeDenied');
    case 'thread_agent_binding_conflict':
      return t('loopx.newChat.reason.conflict');
    case 'bind_timeout':
      return t('loopx.newChat.reason.timeout');
    default:
      return t('loopx.newChat.unavailable');
  }
}

export function canRetryCoreBinding(binding: JoinCoreBindingResult | null | undefined): boolean {
  if (!binding || binding.status === 'recorded') return false;
  return binding.reason !== 'thread_agent_binding_conflict';
}

export async function rebindGoalConversation(
  token: string | undefined,
  threadId: string,
  signal?: AbortSignal,
  host?: string | null,
): Promise<JoinCoreBindingResult | null> {
  const res = await fetch(loopxApiPath('/api/loopx/launch/rebind', host), {
    method: 'POST',
    signal,
    headers: { Authorization: `Bearer ${token ?? ''}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({ threadId }),
  });
  const json = (await res.json().catch(() => null) ?? {}) as Record<string, unknown>;
  if (!res.ok) {
    throw new Error(typeof json.error === 'string' && json.error.trim() ? json.error : `HTTP ${res.status}`);
  }
  return 'coreBinding' in json ? readBinding(json.coreBinding, threadId) : null;
}

export async function readJoinedThread(api: Pick<Api, 'thread'>, goalId: string, joined: JoinGoalResult, signal?: AbortSignal): Promise<Thread> {
  const thread = await api.thread(joined.threadId, signal);
  if (joined.goalId !== goalId || goalConversation(goalId, [thread], joined.threadId) !== thread) {
    throw new Error(t('loopx.goal.stateUnavailable'));
  }
  return thread;
}

export async function joinGoalConversation(token: string | undefined, input: JoinGoalInput, signal?: AbortSignal, host?: string | null): Promise<JoinGoalResult> {
  const endpoint = input.managed ? '/api/loopx/launch/join-managed' : '/api/loopx/launch/join';
  const res = await fetch(loopxApiPath(endpoint, host), {
    method: 'POST', signal,
    headers: { Authorization: `Bearer ${token ?? ''}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({
      goalId: input.goalId, agent: input.agent, clientRequestId: input.clientRequestId,
      model: input.model, effort: input.effort, permission: input.permission,
      ...(input.text ? { text: input.text } : {}), ...(input.cwd ? { cwd: input.cwd } : {}),
      ...(input.managed ? {
        ...(input.continueGoal === false ? { continueGoal: false } : {}),
        ...(input.unrestrictedExecutor ? { unrestrictedExecutor: input.unrestrictedExecutor } : {}),
        ...(input.images?.length ? { images: input.images } : {}),
        ...(input.stagedUploads ? { stagedUploads: input.stagedUploads } : {}),
      } : {}),
    }),
  });
  const json = (await res.json().catch(() => null) ?? {}) as Record<string, unknown>;
  if (!res.ok || typeof json.threadId !== 'string' || !json.threadId.trim()) {
    const raw = typeof json.error === 'string' && json.error.trim() ? json.error : `HTTP ${res.status}`;
    const code = typeof json.code === 'string' && json.code.trim() ? json.code.trim() : undefined;
    const workspace = typeof json.workspace === 'string' && json.workspace.trim() ? json.workspace.trim() : undefined;
    throw new LoopxError(input.managed ? formatLoopxErrorMessage(raw, code) : raw, res.status, code, undefined, workspace);
  }
  // Older daemons omit goalId. An explicit mismatch must not become a saved receipt.
  if ('goalId' in json && json.goalId !== input.goalId) throw new Error(t('loopx.goal.stateUnavailable'));
  return {
    threadId: json.threadId, goalId: input.goalId, workspace: String(json.workspace ?? ''),
    permission: String(json.permission ?? ''), turnId: typeof json.turnId === 'string' ? json.turnId : null,
    ...('coreBinding' in json ? { coreBinding: readBinding(json.coreBinding, json.threadId) } : {}),
    ...(typeof json.managedAgentId === 'string' && json.managedAgentId.trim() ? { managedAgentId: json.managedAgentId } : {}),
    ...(typeof json.sessionId === 'string' && json.sessionId.trim() ? { sessionId: json.sessionId } : {}),
    ...(json.delivery === 'uncertain' ? { delivery: 'uncertain' as const } : {}),
  };
}

type JoinReader = Pick<Api, 'thread'> & Partial<Pick<Api, 'host'>>;

/** Share the daemon's replay key across retries of one user action, never across owners or Goals. */
export function useGoalJoin(api: JoinReader | undefined, token: string | undefined, goalId: string | null, paused = false) {
  const host = api?.host ?? null;
  const scope = useMemo(() => ({}), [goalId, token, host]);
  const [state, setState] = useState<{ scope: object; busy: boolean; request?: JoinGoalInput; receipt?: JoinGoalResult }>();
  const current = state?.scope === scope ? state : undefined;
  const opening = useRef<{ navigate: boolean }>();
  useLayoutEffect(() => () => { opening.current = undefined; }, [scope]);
  // An outage invalidates navigation even after recovery. Keep an accepted join for a read-only retry.
  useLayoutEffect(() => () => { if (opening.current) opening.current.navigate = false; }, [api, paused]);

  async function open(
    input: Omit<JoinGoalInput, 'goalId' | 'clientRequestId'> & { pickDirectory?: () => Promise<string | null> },
    onReady: (thread: Thread, receipt: JoinGoalResult) => void,
    beforeOpen?: (thread: Thread, current: () => boolean) => Promise<void>,
  ) {
    if (!api || !goalId || paused || opening.current || (!current?.receipt && !input.agent)) return;
    const operation = { navigate: true };
    opening.current = operation;
    const live = () => opening.current === operation && operation.navigate;
    let request = current?.request;
    let receipt = current?.receipt;
    let signal: AbortSignal | undefined;
    setState({ scope, busy: true, request, receipt });
    try {
      if (!receipt) {
        const cwd = input.pickDirectory ? await input.pickDirectory() : input.cwd;
        if (cwd === null || !live()) return;
        const { agent, model, effort, permission, managed, continueGoal, unrestrictedExecutor, images, stagedUploads } = input;
        const text = input.text?.trim() || undefined;
        if (!request || request.agent !== agent || request.cwd !== cwd || request.text !== text
            || request.model !== model || request.effort !== effort || request.permission !== permission
            || Boolean(request.managed) !== Boolean(managed)
            || request.continueGoal !== continueGoal
            || request.unrestrictedExecutor !== unrestrictedExecutor
            || (request.images?.length ?? 0) !== (images?.length ?? 0)
            || request.stagedUploads?.stagingId !== stagedUploads?.stagingId) {
          request = {
            goalId, agent, cwd, text, model, effort, permission,
            ...(managed ? { managed, continueGoal, unrestrictedExecutor, images, stagedUploads } : {}),
            clientRequestId: randomUuid().replaceAll('-', ''),
          };
        }
        signal = AbortSignal.timeout(60_000);
        receipt = await joinGoalConversation(token, request, signal, host);
        if (!live()) return;
        setState({ scope, busy: true, request, receipt });
      }
      signal = AbortSignal.timeout(20_000);
      const thread = await readJoinedThread(api, goalId, receipt, signal);
      signal = undefined;
      if (live() && beforeOpen) await beforeOpen(thread, live);
      if (live()) {
        onReady(thread, receipt);
        // After navigation a mounted overview must follow its current bound conversation.
        receipt = undefined;
        request = undefined;
        return true;
      }
    } catch (cause) {
      if (!live()) return;
      if (signal?.aborted) throw new Error(t(receipt ? 'loopx.newChat.readTimeout' : 'loopx.newChat.joinTimeout'));
      throw cause;
    } finally {
      if (opening.current === operation) {
        opening.current = undefined;
        setState({ scope, busy: false, request, receipt });
      }
    }
  }
  return { open, busy: !!current?.busy, receipt: current?.receipt };
}
