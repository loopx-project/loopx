import { conversationIdOf, isAsyncSubagentHost, projectSubagentTool, sanitizeSubagentLabel, type ProjectedSubagentTool } from '../../../daemon/src/subagent-tool';
export { isAsyncSubagentHost };
import type { ObservedHostSubagent, StewardTaskRecord, Thread } from '../api';
import type { AgentMarkInfo } from '../thread-cache';
import type { StoredEvent } from '../timeline';
import type { LoopxGoalDetail } from './goal-detail';
import type { GoalTaskSession, GoalTasks, Task } from './tasks';
import type { ManagerDelegation } from './manager';
import { redactRawPathsInText } from './scope-paths';
import { hasLinkedReceiver } from './launch';
import type { HostTurnThread, LoopxGoal } from './status';

export type DispatchedAgentSource = 'core_turn' | 'core_delegation' | 'core_subagent' | 'core_worker_observation' | 'core_task' | 'host_subagent';
export type DispatchedAgentState = 'running' | 'dispatched' | 'delivered' | 'read' | 'adopted' | 'returning' | 'returned'
  | 'deferred' | 'rejected' | 'paused' | 'completed' | 'failed' | 'cancelled' | 'unknown';
export interface HostSubagentTarget {
  kind: 'host_subagent';
  threadId: string;
  conversationId: string | null;
  source?: 'thread' | 'managed_session';
}
export type DispatchedAgentTarget = { kind: 'thread'; threadId: string } | HostSubagentTarget
  | { kind: 'steward'; goalId: string } | { kind: 'overview'; goalId: string }
  | { kind: 'task'; goalId: string; todoId: string; sessionId: string | null }
  | { kind: 'none' };

export interface DispatchedAgentEntry {
  id: string;
  goalId: string;
  agentId: string;
  displayName: string;
  role: string | null;
  hostSurface: string | null;
  source: DispatchedAgentSource;
  state: DispatchedAgentState;
  active: boolean;
  live: boolean;
  summary: string | null;
  updatedAt: string | null;
  conversationId: string | null;
  requestId: string | null;
  stale?: boolean;
  /** Core task rows carry their title and Todo state separately from agent identity. */
  taskOwner?: string | null;
  taskOwnerConflict?: boolean;
  taskTitle?: string | null;
  todoState?: Task['state'] | null;
  completedAt?: string | null;
  parentThreadId?: string | null;
  parentSessionId?: string | null;
  parentAgentId?: string | null;
  target: DispatchedAgentTarget;
}

export interface CoreTaskDispatch {
  goalId: string;
  taskOwner: string | null;
  taskOwnerConflict: boolean;
  todoId: string;
  title: string;
  agentId: string;
  state: DispatchedAgentState;
  todoState: Task['state'] | null;
  sessionId: string | null;
  turnId: string | null;
  stale: boolean;
  summary: string | null;
  updatedAt: string | null;
  completedAt: string | null;
}

export interface GoalDispatchedActivitySummary {
  entries: DispatchedAgentEntry[];
  activeEntries: DispatchedAgentEntry[];
  activeCount: number;
  liveCount: number;
  corePartial: boolean;
  workerObservationIssue: 'stale' | 'unreadable' | null;
}

export interface ObservedThreadSubagents {
  byThread?: Readonly<Record<string, readonly ObservedHostSubagent[]>>;
  observedThreadIds?: readonly string[];
}

function safe(value: unknown, limit = 160) {
  if (typeof value !== 'string') return null;
  const text = redactRawPathsInText(value).replace(/\s+/g, ' ').trim();
  return /\/(?:data\d*|home|users|var|tmp|root|opt|mnt)\/|[a-z]:\\/i.test(text) ? null : text.slice(0, limit) || null;
}

export function delegationState(row: ManagerDelegation) {
  // Cancellation ends the request without erasing its earlier decisions and replies.
  if (row.requestCancelled) return 'cancelled';
  if (row.returnStatus === 'delivered' && !row.hasRemainingWork) return 'returned';
  if (row.returnStatus === 'queued') return 'returning';
  if ((row.returnStatus != null && row.returnStatus !== 'delivered') || row.decision === 'unavailable') return 'unknown';
  if (row.decision === 'adopt') return 'adopted';
  if (row.decision === 'defer') return 'deferred';
  if (row.decision === 'reject') return 'rejected';
  if (row.decision !== 'pending' && row.decision !== 'not_recorded') return 'unknown';
  if (row.readStatus === 'supplied') return 'read';
  return row.readStatus === 'pending' ? 'delivered' : 'unknown';
}

function runState(value: string | null): DispatchedAgentState {
  switch (value?.toLowerCase()) {
    case 'running': case 'active': case 'in_progress': case 'queued': case 'started': return 'running';
    case 'completed': case 'done': case 'success': case 'passed': return 'completed';
    case 'failed': case 'error': return 'failed';
    case 'cancelled': case 'canceled': return 'cancelled';
    default: return 'unknown';
  }
}

function activity(state: DispatchedAgentState) {
  const live = state === 'running' || state === 'dispatched' || state === 'adopted' || state === 'returning';
  return { state, live, active: live || state === 'read' || state === 'delivered' };
}

function threadMatches(thread: Thread, goalId: string) {
  const bound = thread.loopx?.goalId ?? thread.loopxInfo?.goalId;
  return !thread.external && !thread.archivedAt && !thread.loopxInfo?.missing && (!bound || bound === goalId);
}

/** Core bindings name a host. Legacy Workbench launch/join sources do not. */
function observedHost(thread: Thread) {
  const binding = thread.loopx;
  const basis = binding?.basis ?? thread.loopxInfo?.basis;
  return binding?.nativeHistory || basis === 'core' ? binding?.source ?? thread.loopxInfo?.source : null;
}

function hostTurnMember(thread: Thread) {
  const binding = thread.loopx;
  const scanned = thread.loopxInfo?.basis === 'core' ? thread.loopxInfo.agentId : undefined;
  return binding?.nativeHistory ? binding.attachedAgentId : binding?.managedAgentId ?? binding?.goalAgentId ?? scanned ?? thread.agent;
}

function matchesHostTurn(thread: Thread, agent: string, host: string | null) {
  const binding = thread.loopx;
  const source = observedHost(thread);
  if (binding?.nativeHistory) return !binding.handoff && binding.attachedAgentId === agent && source === host;
  const basis = binding?.basis ?? thread.loopxInfo?.basis;
  const origin = binding?.source ?? thread.loopxInfo?.source;
  if (basis === 'workbench' && origin === 'join' && thread.agentSessionId === null && !hasLinkedReceiver(binding)) return false;
  return (!source || source === host) && hostTurnMember(thread) === agent;
}

function hostTurnThreadId(goalId: string, row: HostTurnThread, observations: readonly HostTurnThread[],
  localThreads: readonly Thread[], tasks: readonly StewardTaskRecord[]): string | null {
  const peers = observations.filter(peer => peer.agent === row.agent);
  // The observation omits its session ID. An idle sibling on this host could own the local binding.
  if (peers.filter(peer => peer.host === row.host || peer.state === 'turn_open').length !== 1) return null;
  const members = localThreads.filter(th => threadMatches(th, goalId) && hostTurnMember(th) === row.agent);
  const matches = members.filter(th => matchesHostTurn(th, row.agent, row.host));
  if (matches.length === 1) {
    const candidate = matches[0];
    return observedHost(candidate) === row.host || (peers.length === 1 && members.length === 1) ? candidate.id : null;
  }
  // A task can fill a missing thread, not override contrary local or host evidence.
  if (members.length || peers.length !== 1) return null;
  const running = tasks.filter(task => task.status === 'running' && task.threadId && task.agent === row.agent);
  const id = running.length === 1 ? running[0].threadId : null;
  return id && !localThreads.some(th => th.id === id) ? id : null;
}

export function isDispatchEvent(ev: StoredEvent) {
  switch (ev.type) {
    case 'turn.done': case 'turn.error':
    case 'tool.start': case 'tool.update': case 'tool.end':
    case 'history.tool.start': case 'history.tool.update': case 'history.tool.end':
    case 'history.work': return true;
    default: return false;
  }
}

export function extractHostSubagentsFromEvents(events: readonly StoredEvent[], goalId: string, localThreads: readonly Thread[] = [],
  observedSubagents?: ObservedThreadSubagents, nowMs = Date.now()): DispatchedAgentEntry[] {
  const ended = new Set<string>();
  const calls = new Map<string, { threadId: string; turn: string; call: ProjectedSubagentTool }>();
  // Reconnect snapshots may retain earlier raw events inside a compacted block.
  const relevant: StoredEvent[] = [];
  for (const event of events) {
    const knownThread = localThreads.find(thread => thread.id === event.threadId);
    if (knownThread && !threadMatches(knownThread, goalId)) continue;
    if (event.type === 'history.work' && Array.isArray(event.data.liveEvents)) {
      for (const item of event.data.liveEvents) {
        if (item?.data && isDispatchEvent(item) && item.threadId === event.threadId && item.turnId === event.turnId) relevant.push(item);
      }
    }
    if (isDispatchEvent(event)) relevant.push(event);
  }
  for (const ev of relevant.sort((a, b) => a.seq - b.seq)) {
    if (!ev.turnId) continue;
    const turn = JSON.stringify([ev.threadId, ev.turnId]);
    if (ev.type === 'turn.done' || ev.type === 'turn.error') {
      ended.add(turn);
      continue;
    }
    const { data, type } = ev;
    if (type === 'tool.start' || type === 'tool.update' || type === 'tool.end') {
      const key = turn + ':' + data.id;
      const previous = calls.get(key)?.call;
      const call = projectSubagentTool(type, data, ev.ts, previous);
      if (call && (!previous || previous.status === 'in_progress')) calls.set(key, { threadId: ev.threadId, turn, call });
      continue;
    }
    const projected = type === 'history.work' ? data.subagents : [data.subagent];
    if (!Array.isArray(projected)) continue;
    for (const call of projected) {
      if (typeof call?.callId !== 'string' || !call.callId ||
          !['in_progress', 'completed', 'failed', 'cancelled'].includes(call.status)) continue;
      const key = turn + ':' + call.callId;
      const previous = calls.get(key)?.call;
      calls.set(key, { threadId: ev.threadId, turn, call: { ...previous, ...call, updatedAt: call.updatedAt ?? ev.ts } });
    }
  }
  const callsByThread = new Map<string, Array<[string, { threadId: string; turn: string; call: ProjectedSubagentTool }]>>();
  for (const item of calls) {
    const list = callsByThread.get(item[1].threadId) ?? [];
    list.push(item);
    callsByThread.set(item[1].threadId, list);
  }
  const matched = new Map<string, ObservedHostSubagent>();
  const matchedObservationIds = new Map<string, Set<number>>();
  for (const [threadId, threadCalls] of callsByThread) {
    const observations = observedSubagents?.byThread?.[threadId] ?? [];
    const used = new Set<number>();
    const assign = (key: string, index: number) => { matched.set(key, observations[index]!); used.add(index); };
    for (const [key, item] of threadCalls) {
      const conversationId = conversationIdOf(item.call);
      if (!conversationId) continue;
      const index = observations.findIndex((row, i) => !used.has(i) && row.conversationId === conversationId);
      if (index >= 0) assign(key, index);
    }
    for (const [key, item] of threadCalls) {
      if (matched.has(key)) continue;
      const index = observations.findIndex((row, i) => !used.has(i) && row.callId === item.call.callId);
      if (index >= 0) assign(key, index);
    }
    for (const [key, item] of threadCalls) {
      if (matched.has(key) || conversationIdOf(item.call)) continue;
      const role = sanitizeSubagentLabel(item.call.role, 80);
      if (!role) continue;
      const typeName = sanitizeSubagentLabel(item.call.typeName, 40);
      const index = observations.findIndex((row, i) => !used.has(i) && row.role === role &&
        (!typeName || !row.typeName || typeName === row.typeName));
      if (index >= 0) assign(key, index);
    }
    matchedObservationIds.set(threadId, used);
  }
  const observedThreadIds = new Set(observedSubagents?.observedThreadIds ?? []);
  const makeEntry = (threadId: string, call: Pick<ProjectedSubagentTool, 'callId' | 'conversationId' | 'role' | 'typeName' | 'startedAt' | 'updatedAt'>,
    state: DispatchedAgentState, id: string): DispatchedAgentEntry => {
    const role = sanitizeSubagentLabel(call.role, 80) ?? null;
    const typeName = sanitizeSubagentLabel(call.typeName, 40);
    const conversationId = conversationIdOf(call) ?? null;
    const thread = conversationId && localThreads.find(th => threadMatches(th, goalId) && th.agentSessionId === conversationId);
    const parentThread = localThreads.find(th => th.id === threadId && threadMatches(th, goalId));
    const resolvedParentThreadId = parentThread?.id ?? (threadId || null);
    const parentSessionId = parentThread?.agentSessionId ?? null;
    const parentAgentId = parentThread?.loopx?.managedAgentId
      ?? parentThread?.loopx?.attachedAgentId
      ?? parentThread?.loopx?.goalAgentId
      ?? null;
    return { id, goalId, agentId: call.callId, displayName: role || typeName || 'Subagent',
      role, conversationId, hostSurface: null, source: 'host_subagent', ...activity(state),
      summary: null, updatedAt: call.updatedAt ?? call.startedAt ?? null, requestId: null,
      parentThreadId: resolvedParentThreadId,
      parentSessionId,
      parentAgentId,
      target: thread ? { kind: 'thread', threadId: thread.id }
        : conversationId ? { kind: 'host_subagent', threadId: parentThread?.id ?? threadId, conversationId }
        : parentThread ? { kind: 'host_subagent', threadId: parentThread.id, conversationId: null }
        : { kind: 'none' } };
  };
  const entries: DispatchedAgentEntry[] = [];
  for (const [id, { threadId, turn, call }] of calls) {
    const observation = matched.get(id);
    let state: DispatchedAgentState;
    if (observation) state = observation.status;
    else if (call.status === 'failed' || call.status === 'cancelled') state = call.status;
    else if (!ended.has(turn)) state = call.status === 'completed' ? 'dispatched' : 'running';
    else if (call.status === 'in_progress') state = 'completed';
    else {
      const thread = localThreads.find(item => item.id === threadId);
      const activeHost = Boolean(thread && !thread.archivedAt && !thread.doneAt && isAsyncSubagentHost(thread.agent));
      const at = Date.parse(call.updatedAt ?? call.startedAt ?? '');
      const fresh = Number.isFinite(at) && nowMs >= at && nowMs - at <= 10 * 60_000;
      state = activeHost && !observedThreadIds.has(threadId) && fresh ? 'dispatched' : 'completed';
      if (activeHost && !observedThreadIds.has(threadId) && !fresh) state = 'unknown';
    }
    const merged = observation ? {
      ...call,
      ...(observation.conversationId ? { conversationId: observation.conversationId } : {}),
      ...(observation.role ? { role: observation.role } : {}),
      ...(observation.typeName ? { typeName: observation.typeName } : {}),
      ...(observation.startedAt ? { startedAt: observation.startedAt } : {}),
      ...(observation.updatedAt ? { updatedAt: observation.updatedAt } : {}),
    } : call;
    entries.push(makeEntry(threadId, merged, state, 'host:' + id));
  }
  const goalThreadIds = localThreads.length
    ? new Set(localThreads.filter(th => threadMatches(th, goalId)).map(th => th.id))
    : null;
  const unpaired: Array<{ threadId: string; row: ObservedHostSubagent }> = [];
  for (const [threadId, rows] of Object.entries(observedSubagents?.byThread ?? {})) {
    if (goalThreadIds && !goalThreadIds.has(threadId) && !callsByThread.has(threadId)) continue;
    const used = matchedObservationIds.get(threadId) ?? new Set<number>();
    rows.forEach((row, index) => { if (!used.has(index)) unpaired.push({ threadId, row }); });
  }
  for (const { threadId, row } of unpaired.filter(item => item.row.status === 'running')) {
    entries.push(makeEntry(threadId, row, row.status, `host:observed:${threadId}:${row.callId}`));
  }
  const recentTerminal = unpaired.filter(item => item.row.status !== 'running').filter(({ row }) => {
    const at = Date.parse(row.updatedAt ?? '');
    return Number.isFinite(at) && nowMs >= at && nowMs - at <= 30 * 60_000;
  }).sort((a, b) => (Date.parse(b.row.updatedAt ?? '') || 0) - (Date.parse(a.row.updatedAt ?? '') || 0)).slice(0, 5);
  for (const { threadId, row } of recentTerminal) {
    entries.push(makeEntry(threadId, row, row.status, `host:observed:${threadId}:${row.callId}`));
  }
  return entries;
}

type GoalFields = 'goalId' | 'hostTurns' | 'subagentActivity' | 'hostWorkerObservations';

/** A claim is a link to work, never a running session or an accepted outcome. */
export function memberAssignments(tasks: GoalTasks, sessions: readonly DispatchedAgentEntry[] = []) {
  const covered = new Set<string>();
  const activeOwners = new Set<string>();
  for (const row of sessions) {
    if (row.target.kind !== 'task' || row.target.goalId !== tasks.goalId) continue;
    covered.add(row.target.todoId);
    // A previous session does not represent the new owner's current work.
    if (!row.stale && !row.taskOwnerConflict && row.taskOwner && row.todoState
      && (row.live || row.state === 'delivered' || row.state === 'paused')) {
      activeOwners.add(row.taskOwner);
    }
  }
  const members = new Set(tasks.registeredAgents);
  const byOwner = new Map<string, Task>();
  const seen = new Set<string>();
  const ambiguous = new Set<string>();
  for (const task of [...tasks.agent.tasks, ...tasks.user.tasks]) {
    if (seen.has(task.id)) ambiguous.add(task.id);
    seen.add(task.id);
  }
  const order = { open: 0, blocked: 1, deferred: 2, done: 3 };
  const compare = (a: Task, b: Task) => order[a.state] - order[b.state]
    || (a.priority ?? 'Z').localeCompare(b.priority ?? 'Z')
    || (Date.parse(b.updatedAt ?? '') || 0) - (Date.parse(a.updatedAt ?? '') || 0);
  for (const task of tasks.agent.tasks) {
    if (task.role !== 'agent' || !task.owner || !members.has(task.owner) || task.archived || task.supersededBy
      || task.taskClass !== 'advancement_task' || task.state === 'done' || task.status !== task.state
      || covered.has(task.id) || activeOwners.has(task.owner) || ambiguous.has(task.id) || !safe(task.title)) continue;
    const previous = byOwner.get(task.owner);
    if (!previous || compare(task, previous) < 0) byOwner.set(task.owner, task);
  }
  return Array.from(byOwner.values()).sort(compare).map(task => ({
    id: task.id, owner: task.owner!, title: safe(task.title)!, state: task.state,
    reason: task.state === 'blocked' ? safe(task.blockedReason) : null,
  }));
}

/**
 * Join Core's exact task channels to the scoped Todo rows. A session without an
 * active Turn is never described as running: open work is `delivered` (waiting for
 * follow-up), blocked/deferred work is paused, and only a done Todo is completed.
 */
export function buildCoreTaskDispatches(
  tasks: readonly Task[],
  sessions: readonly GoalTaskSession[],
): CoreTaskDispatch[] {
  const byId = new Map(tasks.map(task => [task.id, task]));
  return sessions.map(session => {
    const task = byId.get(session.todoId);
    const active = Boolean(session.activeTurnId);
    const rawStatus = (session.status ?? '').toLowerCase();
    const failed = !active && ['failed', 'error', 'cancelled', 'canceled', 'closed'].includes(rawStatus);
    const state: DispatchedAgentState = active
      ? 'running'
      : task?.state === 'done'
        ? 'completed'
        : failed
          ? 'failed'
          : !task
            ? 'unknown'
            : task.state === 'blocked' || task.state === 'deferred'
              ? 'paused'
              : 'delivered';
    const result = task?.state === 'done' ? task.evidence || task.note : null;
    return {
      goalId: session.goalId,
      taskOwner: task?.owner ?? null,
      taskOwnerConflict: Boolean(task?.owner && session.agentId && task.owner !== session.agentId),
      todoId: session.todoId,
      title: task?.title ?? session.todoId,
      agentId: task?.owner ?? session.agentId ?? 'Agent',
      state,
      todoState: task?.state ?? null,
      sessionId: session.sessionId,
      turnId: session.activeTurnId,
      stale: session.stale === true,
      summary: safe(result, 180) ?? (task?.state === 'blocked' ? safe(task.blockedReason, 180) : null),
      updatedAt: task?.updatedAt ?? session.updatedAt,
      completedAt: task?.completedAt ?? null,
    };
  });
}

interface DispatchInputs {
  goalId: string;
  goal?: Pick<LoopxGoal, GoalFields> | null;
  detail?: Pick<LoopxGoalDetail, GoalFields> | null;
  delegations?: readonly ManagerDelegation[];
  threadEvents?: readonly StoredEvent[];
  observedSubagents?: ObservedThreadSubagents;
  nowMs?: number;
  hostSubagents?: readonly DispatchedAgentEntry[];
  localThreads?: readonly Thread[];
  workbenchTasks?: readonly StewardTaskRecord[];
  agents?: readonly AgentMarkInfo[] | null;
  taskDispatches?: readonly CoreTaskDispatch[];
}

function summarize(entries: DispatchedAgentEntry[], corePartial: boolean,
  workerObservationIssue: GoalDispatchedActivitySummary['workerObservationIssue']): GoalDispatchedActivitySummary {
  const activeEntries = entries.filter(row => row.active);
  return { entries, activeEntries, activeCount: activeEntries.length, liveCount: activeEntries.filter(row => row.live).length,
    corePartial, workerObservationIssue };
}

export function deriveGoalDispatchedAgents({ goalId, goal, detail, agents, delegations = [], threadEvents = [],
  hostSubagents, observedSubagents, nowMs, localThreads = [], workbenchTasks = [], taskDispatches = [] }: DispatchInputs): GoalDispatchedActivitySummary {
  const core = detail?.goalId === goalId ? detail : goal?.goalId === goalId ? goal : null;
  const turns = core?.hostTurns;
  const workers = core?.hostWorkerObservations;
  const children = core?.subagentActivity;
  const entries: DispatchedAgentEntry[] = [];
  const overview: DispatchedAgentTarget = { kind: 'overview', goalId };
  function entry(source: DispatchedAgentSource, id: string, agentId: string, state: DispatchedAgentState): DispatchedAgentEntry {
    const displayName = safe(agents?.find(a => a.id === agentId)?.label, 80) || safe(agentId, 80) || 'Subagent';
    return { id: source + ':' + id, goalId, agentId, displayName, source, ...activity(state),
      role: null, hostSurface: null, summary: null, updatedAt: null, conversationId: null, requestId: null, target: overview };
  }
  const requests = new Map(delegations.filter(row => row.goalId === goalId).map(row => [row.requestId, row]));
  for (const row of requests.values()) {
    entries.push({ ...entry('core_delegation', row.requestId, row.agentId, delegationState(row)),
      requestId: row.requestId, summary: safe(row.purpose), target: { kind: 'steward', goalId } });
  }
  const observedTurns = turns?.threads ?? [];
  for (const [index, row] of observedTurns.entries()) {
    if (row.state !== 'turn_open') continue;
    const hostSurface = safe(row.host, 60);
    const updatedAt = row.lastEventAt ?? row.turnStartedAt ?? turns?.observedAt ?? null;
    // Host activity has no request identity. Only the original receipt can
    // advance a delegation, even if the recipient has just one open Turn.
    // An omitted observation may belong to the candidate session on the same host.
    const threadId = (turns?.bindingsComplete ?? turns?.complete) ? hostTurnThreadId(goalId, row, observedTurns, localThreads, workbenchTasks) : null;
    entries.push({ ...entry('core_turn', [row.agent, row.host, index].join(':'), row.agent, 'running'), hostSurface, updatedAt,
      target: threadId ? { kind: 'thread', threadId } : overview });
  }
  if (children?.parentGoalId === goalId) {
    const coreSubagentsByRunId = new Map<string, DispatchedAgentEntry>();
    for (const [i, row] of children.items.entries()) {
      const role = safe(row.agentRole, 80);
      const coreEntry = { ...entry('core_subagent', [row.runId, row.goalId, i].join(':'), role ?? '', runState(row.state)),
        role, summary: safe(row.handoffSummary) };
      entries.push(coreEntry);
      if (typeof row.runId === 'string' && row.runId.length >= 6 && !coreSubagentsByRunId.has(row.runId)) {
        coreSubagentsByRunId.set(row.runId, coreEntry);
      }
    }
    const hostEntries = hostSubagents?.filter(e => e.goalId === goalId && e.source === 'host_subagent')
      ?? extractHostSubagentsFromEvents(threadEvents, goalId, localThreads, observedSubagents, nowMs);
    for (const host of hostEntries) {
      const matchedId = [host.conversationId, host.agentId].find(id => typeof id === 'string' && id.length >= 6 && coreSubagentsByRunId.has(id));
      const coreEntry = matchedId ? coreSubagentsByRunId.get(matchedId) : undefined;
      if (coreEntry) {
        coreEntry.conversationId = host.conversationId ?? host.agentId;
        if (host.parentThreadId !== undefined) coreEntry.parentThreadId = host.parentThreadId;
        if (host.parentSessionId !== undefined) coreEntry.parentSessionId = host.parentSessionId;
        if (host.parentAgentId !== undefined) coreEntry.parentAgentId = host.parentAgentId;
        if (host.target.kind === 'thread' || host.target.kind === 'host_subagent') coreEntry.target = host.target;
      } else entries.push(host);
    }
  } else {
    entries.push(...(hostSubagents?.filter(e => e.goalId === goalId && e.source === 'host_subagent')
      ?? extractHostSubagentsFromEvents(threadEvents, goalId, localThreads, observedSubagents, nowMs)));
  }
  const workerObservationIssue = workers?.goalId === goalId && workers.readStatus !== 'read' ? workers.readStatus : null;
  if (workers?.goalId === goalId && workers.readStatus === 'read') {
    for (const row of workers.rows) {
      entries.push({ ...entry('core_worker_observation', row.obligationId + ':' + row.agentId, row.agentId,
        row.status === 'replan_paused' ? 'paused' : 'unknown'), updatedAt: row.observedAt });
    }
  }
  for (const task of taskDispatches) {
    if (task.goalId !== goalId) continue;
    entries.push({
      ...entry('core_task', JSON.stringify([task.todoId, task.sessionId]), task.agentId, task.state),
      taskOwnerConflict: task.taskOwnerConflict,
      taskOwner: task.taskOwner,
      taskTitle: task.title,
      todoState: task.todoState,
      completedAt: task.completedAt,
      summary: task.summary,
      updatedAt: task.updatedAt,
      conversationId: task.sessionId,
      stale: task.stale,
      ...(task.stale ? { live: false } : {}),
      target: { kind: 'task', goalId, todoId: task.todoId, sessionId: task.sessionId },
    });
  }
  entries.sort((a, b) => Number(b.active) - Number(a.active) || Number(b.live) - Number(a.live) ||
    (Date.parse(b.updatedAt ?? '') || 0) - (Date.parse(a.updatedAt ?? '') || 0) || a.id.localeCompare(b.id));
  const partial = (!core && entries.length > 0) ||
    (!!turns && (!turns.complete || turns.threads.some(row => row.state === 'unknown'))) ||
    (children?.parentGoalId === goalId && children.childCount > children.visibleChildCount);
  return summarize(entries, partial, workerObservationIssue);
}

export function filterSidebarDispatchedEntries(summary: GoalDispatchedActivitySummary, localThreads: readonly Thread[]) {
  return summary.activeEntries.filter(entry => {
    if (entry.source === 'core_delegation' || entry.source === 'host_subagent') return true;
    const target = entry.target;
    return !representedHostTurn(entry, localThreads) && !localThreads.some(th =>
      threadMatches(th, entry.goalId) && (th.status === 'running' || th.waiting) &&
      (entry.source === 'core_turn'
        ? target.kind === 'thread' && target.threadId === th.id && matchesHostTurn(th, entry.agentId, entry.hostSurface)
        : th.agent === entry.agentId || th.loopx?.goalAgentId === entry.agentId));
  });
}

/** Never merge parallel lanes or use an executor name to claim a native source. */
export function representedHostTurn(entry: DispatchedAgentEntry, threads: readonly Thread[]) {
  const target = entry.target;
  return entry.source === 'core_turn' && target.kind === 'thread' && threads.some(thread =>
    thread.id === target.threadId && threadMatches(thread, entry.goalId) && !thread.loopx?.handoff
    && thread.loopx?.attachedAgentId === entry.agentId && thread.loopx.source === entry.hostSurface);
}

export function filterDockDispatchedEntries(summary: GoalDispatchedActivitySummary, workbenchTasks: readonly StewardTaskRecord[]) {
  const entries = summary.entries.filter(entry => {
    const target = entry.target;
    return entry.source !== 'core_turn' || target.kind !== 'thread' ||
      !workbenchTasks.some(task => task.status === 'running' && task.agent === entry.agentId && task.threadId === target.threadId);
  });
  return summarize(entries, summary.corePartial, summary.workerObservationIssue);
}
