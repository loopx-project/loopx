import { randomUuid } from '../random-id';
import type { Api, StewardLedgerSnapshot } from '../api';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  fetchLoopxStatus, loopxFailureOf,
  type LoopxStatus, type LoopxStatusFailure, type LoopxGoal,
} from './status';
import { fetchGoalCapabilities, fetchJoinOptions, loopDefaultsChanged, LoopxError, type GoalAgentCapability } from './launch';

const noCapabilities: GoalAgentCapability[] = [];

/** Keep pending, failed and empty capability reads distinct, even across A → B → A. */
export function useGoalCapabilities(token: string | undefined, hostId: string | null, joinGoalId?: string) {
  const [attempt, retry] = useState(0);
  useEffect(() => {
    if (joinGoalId || hostId || !token || typeof window === 'undefined') return;
    const refresh = () => retry(value => value + 1);
    window.addEventListener(loopDefaultsChanged, refresh);
    const onStorage = (event: StorageEvent) => { if (event.key === loopDefaultsChanged) refresh(); };
    window.addEventListener('storage', onStorage);
    return () => {
      window.removeEventListener(loopDefaultsChanged, refresh);
      window.removeEventListener('storage', onStorage);
    };
  }, [token, hostId, joinGoalId]);
  const scope = useMemo(() => ({ token, hostId, attempt, joinGoalId }), [token, hostId, attempt, joinGoalId]);
  const [result, setResult] = useState<{ scope: typeof scope; agents: GoalAgentCapability[] | null; workspace?: string; workspaceNotAllowed?: string }>();
  useEffect(() => {
    if (!scope.token) return;
    const controller = new AbortController();
    const publish = (agents: GoalAgentCapability[] | null, workspace?: string, workspaceNotAllowed?: string) => {
      if (!controller.signal.aborted) setResult({ scope, agents, workspace, workspaceNotAllowed });
    };
    const read: Promise<{ agents: GoalAgentCapability[]; workspace?: string }> = scope.joinGoalId
      ? fetchJoinOptions(scope.token, scope.joinGoalId, AbortSignal.any([controller.signal, AbortSignal.timeout(20_000)]), scope.hostId)
      : fetchGoalCapabilities(scope.token, controller.signal, scope.hostId).then(agents => ({ agents }));
    void read.then(
      ({ agents, workspace }) => publish(Array.isArray(agents) && agents.every(cap =>
        typeof cap?.agent === 'string' && cap.agent.trim() && typeof cap.available === 'boolean' && Array.isArray(cap.permissions)
      ) ? agents : null, workspace),
      (cause) => publish(
        null,
        undefined,
        cause instanceof LoopxError && cause.code === 'workspace_not_allowed' ? cause.workspace : undefined,
      ),
    );
    return () => controller.abort();
  }, [scope]);
  const agents = result?.scope === scope ? result.agents : undefined;
  return {
    agents: agents ?? noCapabilities,
    workspace: agents ? result?.workspace : undefined,
    workspaceNotAllowed: agents === null ? result?.workspaceNotAllowed : undefined,
    pending: Boolean(token) && agents === undefined,
    failed: agents === null,
    retry: () => retry(value => value + 1),
  };
}

export interface GoalDirectoryError {
  failure: LoopxStatusFailure;
  retry: () => void;
}

// Keep the editor (including a successful join receipt) mounted through directory outages.
// The saved label is display-only. Only a current directory row permits a write.
export function useGoalDialogs(read: Pick<ReturnType<typeof useLoopxStatus>, 'status' | 'failure' | 'reload'>,
  token: string | undefined, hostId: string | null, canNewChat: boolean, canRename: boolean) {
  const scope = useMemo(() => ({ token, hostId }), [token, hostId]);
  const [target, setTarget] = useState<{ scope: typeof scope; goalId: string; title: string; rename: boolean }>();
  const { failure, status } = read;
  const paused = failure?.kind === 'unavailable' && failure.retryable;
  const current = target && status?.goals.find(goal => goal.goalId === target.goalId);
  const keep = target && target.scope === scope && (target.rename ? canRename : canNewChat)
    && (paused || (!failure && current && (target.rename || current.activationState === 'active')));
  useEffect(() => {
    if (target && !keep) setTarget(undefined);
  }, [target, keep]);

  const openNewChat = (goalId: string) => {
    const goal = status?.goals.find(row => row.goalId === goalId);
    if (canNewChat && !failure && goal?.activationState === 'active') {
      setTarget({ scope, goalId, title: goal.title, rename: false });
    }
  };
  const openRenameGoal = canRename && !failure ? (goalId: string, title: string) => {
    if (status?.goals.some(goal => goal.goalId === goalId)) setTarget({ scope, goalId, title, rename: true });
  } : undefined;
  return {
    newChatGoal: keep && !target.rename ? current ?? { goalId: target.goalId, title: target.title } : undefined,
    renameTarget: keep && target.rename ? { goalId: target.goalId, title: target.title } : undefined,
    directoryError: paused ? { failure, retry: read.reload } : undefined,
    openRenameGoal, openNewChat, closeGoalDialog: () => setTarget(previous => previous === target ? undefined : previous),
  };
}

/** Give the visible conversation first use of the browser's connection pool.
 * A failed, missing or slow reader must never prevent the board from loading. */
export function useConversationOpening(owner: string | object | null) {
  const request = useMemo(() => owner ? {} : null, [owner]);
  const [settled, setSettled] = useState<typeof request>(null);
  const pending = request !== null && request !== settled;
  const finish = useCallback(() => setSettled(request), [request]);
  useEffect(() => {
    if (!pending) return;
    const timer = setTimeout(finish, 4000);
    return () => clearTimeout(timer);
  }, [finish, pending]);
  return { pending, finish };
}

// Retain the last complete activity display during a routine poll. Changes to
// Goal actions and membership must reach readers as soon as Core responds.
function sameDirectory(previous: LoopxStatus, next: LoopxStatus) {
  const sameIds = (a?: string[], b?: string[]) =>
    a === b || (a !== undefined && a.length === b?.length && a.every((id, i) => id === b[i]));
  return previous.goals.length === next.goals.length && previous.goals.every((goal, i) => {
    const row = next.goals[i];
    return goal.goalId === row.goalId && goal.title === row.title && goal.status === row.status
      && goal.activationState === row.activationState && goal.lifecyclePhase === row.lifecyclePhase
      && sameIds(goal.agents, row.agents) && sameIds(goal.registeredAgents, row.registeredAgents);
  });
}

/** Registry discovery can paint names while history is pending. Never pass
 * these rows to execution, attention, registration or notification consumers. */
export function useDirectoryPreview(token: string | undefined) {
  const scope = useMemo(() => ({ token }), [token]);
  const [preview, setPreview] = useState<{ scope: typeof scope; rows: LoopxGoal[] }>();
  useEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    const { signal } = controller;
    void fetch('/api/loopx/status.json?view=workspace-directory', {
      headers: { Authorization: `Bearer ${token}` }, signal,
    }).then(async response => {
      if (!response.ok) return;
      const data = await response.json();
      if (signal.aborted || data?.ok !== true || data.schema_version !== 'loopx_workspace_directory_v1'
        || !Array.isArray(data.goals)) return;
      const ids = new Set<string>();
      const rows: LoopxGoal[] = [];
      for (const goal of data.goals) {
        if (goal?.source_access) continue;
        if (goal?.registry_member !== true || typeof goal.id !== 'string' || !goal.id.trim()
          || ids.has(goal.id) || typeof goal.display_name !== 'string') return;
        ids.add(goal.id);
        rows.push({ goalId: goal.id, title: goal.display_name.trim() || goal.id,
          parentId: typeof goal.parent_goal_id === 'string' ? goal.parent_goal_id : null,
          status: 'unknown', activationState: 'unknown', agents: [], objective: null,
          updatedAt: null, lifecyclePhase: null });
      }
      setPreview({ scope, rows });
    }).catch(() => { /* The full read owns errors and recovery. */ });
    return () => controller.abort();
  }, [scope]);
  return preview?.scope === scope ? preview.rows : undefined;
}

/** One shared status read for the board metadata and conversation overviews. */
export function useLoopxStatus(token: string | undefined, refreshMs = 15000, hostId: string | null = null, deferInitial = false) {
  const scope = useMemo(() => ({ token, hostId }), [token, hostId]);
  const [snapshot, setRead] = useState<{ scope: typeof scope; loading: boolean; status: LoopxStatus | null; failure: LoopxStatusFailure | null; at: number }>();
  const read = snapshot?.scope === scope ? snapshot : { loading: Boolean(token), status: null, failure: null, at: 0 };
  const [nonce, setNonce] = useState(0);
  const poll = useRef<{ scope: typeof scope; controller?: AbortController; directoryRead?: string } | null>(null);
  const pendingDirectory = useCallback(() => {
    const current = poll.current;
    return current?.scope === scope && !current.controller?.signal.aborted ? current.directoryRead : undefined;
  }, [scope]);
  // Yield only before starting this host's first read. Opening another
  // conversation cannot cancel a shared request already running in Core.
  const deferred = deferInitial && snapshot?.scope !== scope;
  const markStarted = useCallback(() => {
    setRead(previous => previous?.scope === scope ? previous
      : { scope, loading: true, status: null, failure: null, at: 0 });
  }, [scope]);
  useEffect(() => {
    if (!token || deferred) {
      poll.current = { scope };
      return;
    }
    markStarted();
    const controller = new AbortController();
    const current: NonNullable<typeof poll.current> = { scope, controller };
    poll.current = current;
    const { signal } = controller;
    let timer: ReturnType<typeof setTimeout>;
    const publish = (status: LoopxStatus, directoryOnly = false) => {
      if (signal.aborted) return;
      const at = Date.now();
      setRead(previous => {
        if (directoryOnly && previous?.scope === scope && previous.status && sameDirectory(previous.status, status)) {
          return previous;
        }
        return { scope, loading: false, status, failure: null, at };
      });
    };
    const readOnce = async () => {
      if (signal.aborted) return;
      try {
        // Pair the local background ledger with this read only. A retry or a
        // different host must never borrow a pre-mutation directory.
        current.directoryRead = hostId === null ? globalThis.crypto && randomUuid() : undefined;
        const status = await fetchLoopxStatus({
          token, hostId, signal, directoryRead: current.directoryRead,
          onDirectory: rows => { current.directoryRead = undefined; publish(rows, true); },
        });
        publish(status);
      } catch (error) {
        if (error instanceof DOMException && error.name === 'AbortError') return;
        if (!signal.aborted) setRead({ scope, loading: false, status: null, failure: loopxFailureOf(error), at: Date.now() });
      } finally {
        current.directoryRead = undefined;
        if (!signal.aborted) timer = setTimeout(readOnce, refreshMs);
      }
    };
    void readOnce();
    return () => { clearTimeout(timer); controller.abort(); poll.current = null; };
  }, [scope, refreshMs, nonce, deferred, markStarted]);
  function reload() {
    // A delayed mutation callback from a prior host or credential is stale.
    if (!token || poll.current?.scope !== scope) return;
    // A pre-mutation poll must not publish in the gap before effect cleanup.
    poll.current.controller?.abort();
    markStarted();
    setNonce(value => value + 1);
  }
  return { loading: read.loading, status: read.status, failure: read.failure, at: read.at, reload, pendingDirectory };
}

/** A paired directory may finish after an explicit ledger refresh. Keep
 * snapshots scoped to the current client and accept only its latest read. */
export function useStewardLedger(api: Pick<Api, 'demo' | 'stewardLedger'>, token: string | undefined, {
  pendingDirectory, reloadDirectory, threadsKnown, opening, onSteward, threadCount, externalCount, externalNonce, externalReady,
}: {
  pendingDirectory: () => string | undefined;
  reloadDirectory: () => void;
  threadsKnown: boolean;
  opening: boolean;
  onSteward: boolean;
  threadCount: number;
  externalCount: number;
  externalNonce: number;
  externalReady: boolean;
}) {
  const scope = useMemo(() => ({ api, token }), [api, token, pendingDirectory]);
  const [result, setResult] = useState<{ scope: typeof scope; snapshot: StewardLedgerSnapshot }>();
  const ledger = useRef<{ scope: typeof scope; generation: number } | null>(null);
  useEffect(() => {
    ledger.current = { scope, generation: 0 };
    return () => { ledger.current = null; };
  }, [scope]);
  const readLedger = useCallback((signal?: AbortSignal, directoryRead?: string) => {
    const active = ledger.current;
    if (active?.scope !== scope || scope.api.demo || !scope.token || signal?.aborted) return;
    const generation = ++active.generation;
    void scope.api.stewardLedger({ limit: 60, directoryRead }, signal).then(snapshot => {
      if (!signal?.aborted && ledger.current === active && active.generation === generation) setResult({ scope, snapshot });
    }).catch(() => undefined);
  }, [scope]);
  const stewardLedger = result?.scope === scope ? result.snapshot : null;
  const initial = useRef<(() => void) | null>(null);
  const deferLedger = onSteward ? opening : !threadsKnown || opening && !stewardLedger;
  useEffect(() => {
    const active = ledger.current;
    if (deferLedger || !active) return;
    const controller = new AbortController();
    const { generation } = active;
    const dispatch = () => {
      if (controller.signal.aborted) return;
      clearTimeout(timer);
      initial.current = null;
      if (active.generation !== generation) return;
      readLedger(controller.signal, onSteward ? undefined : pendingDirectory());
    };
    // Coalesce list bursts as before. A manual refresh supersedes this timer.
    const timer = setTimeout(dispatch, onSteward ? 0 : 150);
    if (!onSteward && generation === 0) initial.current = dispatch;
    return () => { initial.current = null; clearTimeout(timer); controller.abort(); };
  }, [readLedger, pendingDirectory, threadCount, externalCount, externalNonce, onSteward, deferLedger]);
  // Once both lists settle, join a live directory before a fast response can
  // retire it. An empty, late or stalled list must not restart the timer.
  useEffect(() => {
    if (externalReady && initial.current && pendingDirectory()) {
      queueMicrotask(initial.current);
      initial.current = null;
    }
  });
  // Invalidate pre-mutation responses immediately. The status hook starts
  // the new directory in its effect before the ledger joins it here.
  const [refresh, setRefresh] = useState<{ scope: typeof scope }>();
  function reloadGoals() {
    const active = ledger.current;
    if (active?.scope !== scope) return;
    ++active.generation;
    reloadDirectory();
    setRefresh({ scope });
  }
  useEffect(() => {
    if (refresh?.scope !== scope) return;
    const controller = new AbortController();
    readLedger(controller.signal, pendingDirectory());
    return () => controller.abort();
  }, [refresh, scope, readLedger, pendingDirectory]);
  return { stewardLedger, reloadGoals };
}
