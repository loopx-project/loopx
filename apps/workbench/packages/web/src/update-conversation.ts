import { createContext, type MutableRefObject } from 'react';
import type { Thread } from './api';
import type { UpdateLocation } from './appHistory';
import type { AuthKind } from './link-auth';
import { hasLinkedReceiver } from './loopx/launch';
import type { OriginalConversation } from './loopx/original-conversations';

// The open Goal reader can change sessions without changing its route.
export const VisibleOriginal = createContext<{
  visible: MutableRefObject<OriginalConversation | null>;
  restore?: UpdateLocation;
  pending: MutableRefObject<boolean>;
} | null>(null);

export function originalLocation(row: OriginalConversation): UpdateLocation {
  return { goalId: row.goalId, agentId: row.agentId, key: JSON.stringify([row.instance, row.agentId, row.sessionId]) };
}

/** Compare a hint with the newly observed binding. Never reconstruct a thread,
 * a permission or an agent registration from browser state. */
export function threadLocation(thread: Thread, host: string | null, auth: AuthKind | null, source = false): UpdateLocation | undefined {
  if (!auth || thread.archivedAt || thread.external || thread.loopxInfo?.missing) return;
  const binding = thread.loopx;
  const handoff = binding?.handoff;
  if ((handoff || binding?.managedLaunch) && !hasLinkedReceiver(binding)) return;
  if (source && (host || auth.kind !== 'permanent' || !handoff || !thread.agentSessionId)) return;
  if (auth.kind === 'link' && !auth.linkId) return;
  return {
    threadId: thread.id, source,
    key: JSON.stringify([thread.id, host, auth.kind === 'link' ? auth.linkId : null, thread.createdAt, thread.agent,
      binding?.goalId, binding?.goalInstanceId, handoff?.source.agentId, handoff?.sessionId,
      binding?.managedAgentId, binding?.managedLaunch?.sessionId,
      source || binding?.nativeHistory && !handoff ? [binding?.source, thread.agentSessionId] : null]),
  };
}
