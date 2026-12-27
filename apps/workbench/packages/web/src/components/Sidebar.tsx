import { Fragment, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type MouseEvent, type ReactNode } from 'react';
import { createPortal } from 'react-dom';

const EMPTY_SET: Set<string> = new Set();
import type { ExternalSession, HostInfo, SearchHit, Section, StewardLedgerItem, StewardLedgerSnapshot, Thread } from '../api';
import { deriveGoalDispatchedAgents, filterSidebarDispatchedEntries, representedHostTurn, type DispatchedAgentEntry } from '../loopx/goal-dispatch-activity';
import type { ManagerDelegation } from '../loopx/manager';
import { dispatchLabel } from './GoalDispatchedAgentsStrip';
import { ManagedSubagentsNotice } from './StewardWorkSteps';
import { sidebarReceiver, type SidebarOriginal } from '../loopx/use-managed-sidebar';
import { formatManagedOriginalLabel } from '../loopx/original-conversations';
import type { LarkBridgeSnapshot } from '../loopx/lark-bridge';
import type { LoopxAttention, LoopxGoal } from '../loopx/status';
import type { StewardBoardModel } from '../loopx/steward-board';
import {
  buildStewardSidebarModel,
  type StewardSidebarDispatchEntry,
  type StewardSidebarDispatchFilter,
  type StewardSidebarGoalInput,
  type StewardSidebarNeedEntry,
} from '../loopx/steward-sidebar';
import { StewardSidebar, StewardSidebarFooter } from './StewardSidebar';
import { countSidebarNeedsYou, isGoalPaused } from '../loopx/goals-page';
import type { AgentMarkInfo } from '../thread-cache';
import { clockLabel, deliveredPreview } from '../timeline';
import { useInTitlebar, useLongPress, useStoredFlag, useStoredSet } from '../hooks';
import { threadMark, waitingLabel, type ThreadMark } from '../notices';
import { folderName } from '../paths';
import { buildActivity, buildMerged, buildSidebar, buildWorkspaceChips, classifySidebarOriginal, classifySidebarSession, compareBranches, filterThreadsByKind, forkGroupsByRoot, groupLoopsByGoal, isHotFork, isHotTeamMember, isLoopxRow, layoutWorkspaceStrip, locateThreadInSidebar, markTerms, navOverflow, ownRows, partitionLoopGoalGroups, partitionSidebarStatusGroups, projectDir, resolveSidebarTabKind, sanitizeSidebarTitle, savedKindFilter, SEARCH_MIN, sidebarAttentionCount, sidebarGoalLink, sliceParallelBranches, snoozed, snoozeTimeLabel, taggedAgents, teamMembersByRoot, threadSidebarKind, withExternalSessions, type ForkSubchatItem, type HostedLoop, type HostSource, type LoopGoalGroup, type SidebarBindingStatus, type SidebarKindFilter, type SidebarSessionClassification, type SidebarSessionMode, type SidebarSessionStateTone, type SidebarTabKind } from '../sidebar';
import { timeAgo } from '../sessions';
import { DialogSurface } from './Dialog';
import { HostSwitcher } from './Hosts';
import { Menu } from './Menu';
import type { HostIconName } from '@calli/extension-api';
import { HostIcon } from '../extensions/ui';
import { AgentMark, IconAgents, IconBell, IconCheck, IconChevron, IconClock, IconClose, IconDesktop, IconEdit, IconFork, IconHandover, IconInfo, IconMore, IconPin, IconPlus, IconSearch, IconSessionAttached, IconSessionManaged, IconSessionOrdinary, IconSettings, IconSidebar, IconSideChat, IconSparkle, IconServer, LooMark } from './icons';
import { LoopCycleIcon, type LoopCycleState } from './LoopCycleIcon';
import { formatDateTime, t } from '../i18n';
import './fork-subchat.css';

export { folderName } from '../paths';

function bindingStatusDetail(status: SidebarBindingStatus): string | null {
  switch (status) {
    case 'managed_receiver_unverified':
      return t('sidebar.sessionBinding.managed_receiver_unverified');
    case 'handoff_incomplete':
      return t('sidebar.sessionBinding.handoff_incomplete');
    case 'launch_unconfirmed':
      return t('sidebar.sessionBinding.launch_unconfirmed');
    case 'attached_unverified':
      return t('sidebar.sessionBinding.attached_unverified');
    case 'attached_detached':
      return t('sidebar.sessionBinding.attached_detached');
    case 'goal_missing':
      return t('sidebar.sessionBinding.goal_missing');
    default:
      return null;
  }
}

function describeSidebarSession(
  classification: SidebarSessionClassification,
  opts: { offline?: string; openOnLabel?: string | null; hint?: string | null },
): { summary: string; tooltip: string } {
  const modeLabel = t(`sidebar.sessionMode.${classification.mode}` as const);
  const stateLabel = opts.offline
    ? t('sidebar.sessionState.offline')
    : t(`sidebar.sessionState.${classification.stateTone}` as const);
  const bindingDetail = bindingStatusDetail(classification.bindingStatus);
  const pending = classification.bindingStatus === 'managed_receiver_unverified' && classification.stateTone === 'idle';
  const summary = [modeLabel, pending && !opts.offline ? null : stateLabel, bindingDetail].filter(Boolean).join(' · ');
  const tooltip = [summary, opts.openOnLabel, opts.hint].filter(Boolean).join(' · ');
  return { summary, tooltip };
}

function SessionModeGlyph({
  mode,
  stateTone,
  bindingStatus,
  size = 14,
}: {
  mode: SidebarSessionMode;
  stateTone: SidebarSessionStateTone;
  bindingStatus?: SidebarBindingStatus;
  size?: number;
}) {
  return (
    <span
      className={`thread-mode-icon is-${mode} is-${stateTone}`}
      data-session-mode={mode}
      data-session-state={stateTone}
      data-binding-status={bindingStatus}
      aria-hidden="true"
    >
      {mode === 'managed' ? (
        <IconSessionManaged size={size} />
      ) : mode === 'attached' ? (
        <IconSessionAttached size={size} />
      ) : (
        <IconSessionOrdinary size={size} />
      )}
    </span>
  );
}

/** A sidebar row an extension view pinned: its name, its icon, and whether it is on screen. */
export interface ExtensionNavEntry {
  key: string;
  label: string;
  icon: HostIconName;
  active: boolean;
  onOpen: () => void;
}

/** A page the nav lists behind its "more" button: what it is called, and a state worth a glance, like a desktop still connected while minimized. */
interface NavPage {
  key: string;
  label: string;
  icon: (p: { size?: number }) => JSX.Element;
  active: boolean;
  /** A state to keep visible at a glance; such a page stays a row instead of hiding behind the button. */
  live?: boolean;
  /** What the live state says, shown on the dot and on hover. */
  liveLabel?: string;
  onOpen: () => void;
}

export interface StewardSidebarConfig {
  goals: readonly StewardSidebarGoalInput[];
  boardModel: StewardBoardModel;
  attention?: readonly LoopxAttention[];
  ledger?: StewardLedgerSnapshot | null;
  bridgeSnap?: LarkBridgeSnapshot | null;
  surfaceLoading?: boolean;
  surfaceLoaded?: boolean;
  surfaceError?: string | null;
  coreFailure?: string | null;
  corePending?: boolean;
  activeGoalId?: string | null;
  activeNeedId?: string | null;
  activeDispatchId?: string | null;
  onOpenGlobalSteward: () => void;
  onOpenGoalSteward?: (goalId: string) => void;
  onSelectNeed: (entry: StewardSidebarNeedEntry) => void;
  onSelectDispatch: (entry: StewardSidebarDispatchEntry) => void;
  onOpenReviewLane?: () => void;
  onOpenMonitors?: () => void;
  onOpenLarkBridge?: () => void;
  onPeekTarget?: (target: StewardLedgerItem['jumpTarget'], title?: string) => void;
  onRetryCore?: () => void;
  onRetrySurface?: () => void;
}

interface Props {
  personalDirectory?: string | null;
  /** Keeps a standalone walkthrough's preferences separate from the workspace. */
  storagePrefix?: string;
  showEmptySections?: boolean;
  /** Puts the list away on a wide screen; the top bar then has the button to bring it back. */
  onHide?: () => void;
  threads: Thread[];
  /** Each lead thread's team members, by the lead's id: rows under the lead instead of threads of their own. */
  members?: Map<string, Thread[]>;
  /** Dispatched child agent threads owned by a Goal main conversation, nested under that main conversation. */
  dispatchedChildren?: Map<string, Thread[]>;
  /** Grouped forked sub-conversations by their root thread id: merged into the parallel drawer under the lead. */
  forks?: Map<string, ForkSubchatItem[]>;
  /** Opens the one-step grouped sub-conversation fork dialog for a thread. */
  onForkSubchat?: (thread: Thread) => void;
  sections: Section[];
  /** For the mark each row shows in place of its agent's name; null while not known, so no name stands in. */
  agents: AgentMarkInfo[] | null;
  selectedId: string | null;
  onSelect: (id: string) => void;
  onNew: () => void;
  /** Starts a new LoopX Goal main conversation. */
  onNewMain?: () => void;
  mainDraftActive?: boolean;
  /** One-shot draft navigation intent from shared App entrypoints (Command Palette, topbar, shortcuts). */
  draftNav?: { seq: number; kind: SidebarTabKind } | null;
  /** Starts a new thread with a directory or section pre-filled, from a group's "+". */
  onNewIn: (opts: { cwd?: string; sectionId?: string; scratch?: boolean }) => void;
  onThreadMenu: (thread: Thread, x: number, y: number) => void;
  onSectionMenu: (section: Section, x: number, y: number) => void;
  onNewSection: () => void;
  onRenameGoal?: (goalId: string, title: string) => void;
  onOpenSubagent?: (entry: DispatchedAgentEntry) => void;
  coreDirectory?: {
    active?: boolean;
    selectedGoalId?: string | null;
    originals?: ReadonlyMap<string, readonly SidebarOriginal[]>;
    managedSessions?: ReadonlyMap<string, SidebarOriginal>;
    selectedOriginal?: string;
    openOriginal?: (row: SidebarOriginal) => void;
    goals: readonly (Pick<LoopxGoal, 'goalId' | 'title' | 'activationState' | 'registeredAgents' | 'hostTurns' | 'subagentActivity' | 'hostWorkerObservations'> & { status?: string | null })[];
    delegationsByGoal?: ReadonlyMap<string, readonly ManagerDelegation[]>;
    hostSubagentsByGoal?: ReadonlyMap<string, readonly DispatchedAgentEntry[]>;
    selectedSubagentId?: string | null;
    managedSubagentsNotice?: { status: 'error' | 'incomplete'; exhausted: boolean; onRetry: () => void } | null;
    openSubagent?: (entry: DispatchedAgentEntry) => void;
    openSteward?: (goalId: string) => void;
    needsCount?: number;
    pending: boolean;
    failure: string | null;
    retry: () => void;
    openPage?: () => void;
    leave?: () => void;
    open: (goalId: string) => void;
    newChat?: (goalId: string) => void;
    readOnly?: boolean;
    capabilitiesPending?: boolean;
    retryCapabilities?: () => void;
  };
  onOpenSteward?: () => void;
  /** Leaves Steward back to the thread list when the user switches to Chat or loop while Steward is active. */
  onLeaveSteward?: () => void;
  stewardActive?: boolean;
  steward?: StewardSidebarConfig;
  needsYouGoals?: Set<string>;
  /** Pinned at the sidebar's foot, above the buttons: the login-link notice while a link is in use. */
  footerNotice?: ReactNode;
  /** Opens the machines page, listed behind the nav's "more" button unless it is on screen. */
  onOpenMachines?: () => void;
  machinesActive?: boolean;
  onOpenSchedules?: () => void;
  /** Opens the machine's desktop; absent when the machine shows none. */
  onOpenDesktop?: () => void;
  /** The desktop is minimized, still connected: its row says so. */
  desktopRunning?: boolean;
  /** The scheduled-task page is what the main area shows. */
  schedulesActive?: boolean;
  /** Entries enabled extensions pin to the sidebar: rows of their own after the plans link. */
  extensionNav?: ExtensionNavEntry[];
  /** The phone layout: the list is a page of its own under the conversation, laid out for thumbs. */
  compact?: boolean;
  /** Opens the settings menu, where the look, the archive, importing and signing out are. It grows up and to the left from the point given. */
  onOpenSettings: (x: number, y: number) => void;
  /** Other machines the hub shows, and the one this list is of (null: the hub's own). */
  hosts?: HostInfo[];
  hostId?: string | null;
  onHost?: (id: string | null) => void;
  /** The machine this list is of cannot be reached: its threads are over there, so there is no list. */
  hostDown?: boolean;
  /** No list has been read from this machine yet, live or remembered: empty means "not read", not "none". */
  loading?: boolean;
  /** Every machine's list, the one on screen among them: the sidebar shows them merged. Absent: just this machine's. */
  merged?: HostSource[] | null;
  /** Shows every machine's threads in one list; offered as a tab before the machines. */
  onAll?: () => void;
  /** Opens a thread of another machine, which means switching to that machine. */
  onOpenElsewhere?: (hostId: string | null, threadId: string) => void;
  /** Looks through what was said in every thread; without it the search is of titles and folders only. */
  onSearch?: (query: string) => Promise<SearchHit[]>;
  /** Opens the thread a found turn is in, at that turn. */
  onOpenHit?: (hit: SearchHit) => void;
  /** This machine's agent sessions that are not threads yet; they mix into the list by time. */
  external?: ExternalSession[];
  /** `off`: this machine does not list them (an older daemon, or the demo). */
  externalState?: 'off' | 'loading' | 'ready' | 'failed';
  /** Opens one of them: import it and continue it as a thread. */
  onImportExternal?: (session: ExternalSession) => void;
  /** `agent:sessionId` of the session being imported; its row says so. */
  importingExternal?: string | null;
  /** Something went wrong reading the list or importing one: shown once, with a way to try again. */
  externalError?: { message: string; retry?: () => void } | null;
  /** More external sessions are known but not shown; the call brings the next page. */
  moreExternal?: boolean;
  onLoadMoreExternal?: () => void;
  /** Composer draft keys that currently hold unsent content, for the quiet grey draft dot. */
  draftKeys?: ReadonlySet<string>;
  /** A line over the list, such as the demo's way to connect. */
  notice?: ReactNode;
}

/** In the merged list, the machine a row's thread is on when that is not the hub's own, and how to open it if it is not the one on screen. */
/** `agents`: that machine's, by id, when the row is another machine's; null while not known. */
interface Elsewhere { hostId?: string | null; label?: string; offline?: string; open?: () => void; agents?: Map<string, AgentMarkInfo> | null }

/** Where a menu opened from a "more" button should appear: just under the button. */
function below(e: MouseEvent<HTMLElement>): [number, number] {
  const rect = e.currentTarget.getBoundingClientRect();
  return [rect.left, rect.bottom + 4];
}

/** A small "+" on a group header that starts a thread right in that group. */
function GroupAdd({ label, onClick, goalId, reason }: { label: string; onClick: () => void; goalId?: string; reason?: string }) {
  return (
    <button type="button" className={goalId ? 'group-add loop-goal-add' : 'group-add'}
      data-testid={goalId ? `loop-goal-new-chat-${goalId}` : undefined} aria-label={label} aria-disabled={reason ? true : undefined}
      aria-description={reason} title={reason ?? label} onClick={(e) => {
      e.stopPropagation();
      if (reason) e.currentTarget.focus();
      else onClick();
    }}>
      <IconPlus size={14} />
    </button>
  );
}

/** The key that shows and hides the list, as Codex has it. */
export const SIDEBAR_SHORTCUT = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform) ? '⇧⌘S' : 'Ctrl+Shift+S';

function NestedSubagents({ entries, selectedId, renderRow }: {
  entries: DispatchedAgentEntry[];
  selectedId?: string | null;
  renderRow: (entry: DispatchedAgentEntry) => ReactNode;
}) {
  const [expanded, setExpanded] = useState(false);
  if (entries.length < 2 || entries.some(e => e.state !== 'running' || e.id === selectedId)) {
    return <>{entries.map(renderRow)}</>;
  }
  return <>
    <button type="button" className="loop-goal-dispatch-row" aria-expanded={expanded}
      onClick={() => setExpanded(open => !open)}>
      <IconChevron size={12} open={expanded} />
      <span className="wb-dispatch-name">{t('loopx.dispatch.host')}</span>
      <span className="wb-dispatch-state">{t('loopx.dispatch.runningCount', entries.length)}</span>
    </button>
    {expanded && entries.map(renderRow)}
  </>;
}

export function Sidebar({
  personalDirectory,
  storagePrefix = 'calli.sidebar',
  showEmptySections = true,
  threads,
  members,
  dispatchedChildren,
  forks,
  onForkSubchat,
  sections,
  agents,
  selectedId,
  onSelect,
  onNew,
  onNewMain,
  mainDraftActive = false,
  draftNav = null,
  onNewIn,
  onThreadMenu,
  onSectionMenu,
  onNewSection,
  coreDirectory,
  onRenameGoal,
  onOpenSubagent,
  onOpenSteward,
  onLeaveSteward,
  stewardActive = false,
  steward,
  needsYouGoals = EMPTY_SET,
  footerNotice,
  onOpenMachines,
  machinesActive = false,
  onOpenSchedules,
  onOpenDesktop,
  desktopRunning = false,
  schedulesActive = false,
  extensionNav = [],
  compact = false,
  onOpenSettings,
  notice,
  onHide,
  hosts = [],
  hostId = null,
  onHost,
  hostDown = false,
  loading = false,
  merged = null,
  onAll,
  onOpenElsewhere,
  onSearch,
  onOpenHit,
  external = [],
  externalState = 'off',
  onImportExternal,
  importingExternal = null,
  externalError = null,
  moreExternal = false,
  onLoadMoreExternal,
  draftKeys,
}: Props) {
  const stewardPane = Boolean(stewardActive && steward);
  const [search, setSearch] = useState('');
  // What was said, looked up a moment after the typing stops. `for` is the search the hits answer.
  const [found, setFound] = useState<{ for: string; hits: SearchHit[] } | null>(null);
  const query = search.trim();
  useEffect(() => {
    if (!onSearch || stewardPane || query.length < SEARCH_MIN) { setFound(null); return; }
    let stale = false;
    const timer = setTimeout(() => {
      onSearch(query).then((hits) => { if (!stale) setFound({ for: query, hits }); }).catch(() => { if (!stale) setFound({ for: query, hits: [] }); });
    }, 220);
    return () => { stale = true; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, stewardPane]);
  // The search field is put away behind a button until it is asked for.
  const [searching, setSearching] = useState(false);
  // Where the nav's "more" pages menu opened from; null when closed.
  const [pagesMenu, setPagesMenu] = useState<[number, number] | null>(null);
  // Where the unified top-bar "New" menu opened from; null when closed.
  const [newMenu, setNewMenu] = useState<[number, number] | null>(null);
  // On-demand touch & keyboard session icon/state legend popover.
  const [legendOpen, setLegendOpen] = useState(false);
  const legendRef = useRef<HTMLDivElement>(null);
  const legendBtnRef = useRef<HTMLButtonElement>(null);
  const legendTitleId = useId();
  const legendCloseRef = useRef<HTMLButtonElement>(null);
  const closeLegend = () => {
    setLegendOpen(false);
    legendBtnRef.current?.focus({ preventScroll: true });
  };
  useEffect(() => {
    if (!legendOpen) return;
    legendCloseRef.current?.focus({ preventScroll: true });
    if (typeof document === 'undefined') return;
    const dismissOutside = (e: PointerEvent | FocusEvent) => {
      const node = e.target as Node | null;
      if (!node) return;
      if (legendRef.current?.contains(node) || legendBtnRef.current?.contains(node)) return;
      setLegendOpen(false);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        closeLegend();
      }
    };
    const capture = { capture: true };
    document.addEventListener('pointerdown', dismissOutside, capture);
    document.addEventListener('focusin', dismissOutside, capture);
    document.addEventListener('keydown', onKeyDown, capture);
    return () => {
      document.removeEventListener('pointerdown', dismissOutside, capture);
      document.removeEventListener('focusin', dismissOutside, capture);
      document.removeEventListener('keydown', onKeyDown, capture);
    };
  }, [legendOpen]);
  const closeSearch = () => {
    setSearch('');
    setSearching(false);
  };
  // A long press on a row is the phone's right click.
  const longPress = useLongPress<Thread>(onThreadMenu);
  const inTitlebar = useInTitlebar() && !compact;
  const [collapsed, toggle] = useStoredSet(`${storagePrefix}.collapsed`);
  const [teamOpen, setTeamOpen] = useState<Map<string, boolean>>(() => new Map());
  const [peekOpen, setPeekOpen] = useState<Set<string>>(() => new Set());
  // Finished work folds away closed on arrival — it is storage, not news — the count still saying
  // how much is in there, and the choice sticking per device. Like T3's Settled shelf.
  const [doneOpen, setDoneOpen] = useStoredFlag(`${storagePrefix}.doneOpen`);
  const [stoppedGoalsOpen, setStoppedGoalsOpen] = useStoredFlag(`${storagePrefix}.stoppedGoalsOpen`);
  const [storedKind, setStoredKind] = useState<SidebarTabKind | null>(() => {
    try {
      return savedKindFilter(localStorage.getItem(`${storagePrefix}.kindFilter`));
    } catch {
      return null;
    }
  });
  const [workspaceFilter, setWorkspaceFilter] = useState<string | null>(null);
  const [wsMenu, setWsMenu] = useState<[number, number] | null>(null);
  const [wsSheetOpen, setWsSheetOpen] = useState(false);
  const [wsSecOpen, setWsSecOpen] = useState(false);
  const [stewardDispatchFilter, setStewardDispatchFilter] = useState<StewardSidebarDispatchFilter>('all');
  const [stewardGoalsExpanded, setStewardGoalsExpanded] = useState(false);
  const wsSheetTitleId = useId();
  // The list is read by what happened lately, newest first, and the few folders in it only line up
  // on ask: a conversation just talked with must not be torn apart across a dozen folder headings.
  // The choice sticks per device; "by time" is where every device starts.
  const [byActivity, setByActivity] = useStoredFlag(`${storagePrefix}.activity`, true);
  const chooseKindFilter = (next: SidebarTabKind) => {
    setStoredKind(next);
    setWsMenu(null);
    setWsSheetOpen(false);
    try { localStorage.setItem(`${storagePrefix}.kindFilter`, next); } catch { /* ignore storage errors */ }
  };
  const selectTab = (next: SidebarTabKind) => {
    chooseKindFilter(next);
    if (stewardActive) onLeaveSteward?.();
    else if (next === 'ordinary' && (coreDirectory?.active || coreDirectory?.selectedGoalId || coreDirectory?.selectedSubagentId)) {
      coreDirectory.leave?.();
    }
  };
  const scrollRef = useRef<HTMLDivElement>(null);
  const pendingRevealRef = useRef<string | null>(null);
  const doneFoldOpen = () => Boolean(search.trim()) || doneOpen;
  // This machine's sessions that are not threads yet mix into the list by their time; every
  // machine's own list (the merged view) shows threads only.
  const everyRow = merged ? threads : withExternalSessions(threads, external);
  const mergedForksByHost = merged ? new Map(merged.map((s) => [s.hostId, forkGroupsByRoot(s.threads)])) : null;
  const mergedMembersByHost = merged ? new Map(merged.map((s) => [s.hostId, teamMembersByRoot(s.threads)])) : null;
  const candidateRows = merged ? merged.flatMap((s) => ownRows(s.threads)) : everyRow;
  const selectedKind: SidebarTabKind | null = merged
    ? (() => {
        for (const source of merged) {
          const hit = threadSidebarKind(selectedId, ownRows(source.threads), {
            forks: mergedForksByHost?.get(source.hostId),
            members: mergedMembersByHost?.get(source.hostId),
          });
          if (hit) return hit;
        }
        return null;
      })()
    : threadSidebarKind(selectedId, everyRow, { forks, members, dispatchedChildren });
  const syncedDraftSeqRef = useRef<number>(0);
  const pendingDraftKind: SidebarTabKind | null =
    draftNav && draftNav.seq !== syncedDraftSeqRef.current ? draftNav.kind : null;
  const effectiveKind = pendingDraftKind ?? resolveSidebarTabKind({
    stored: storedKind,
    mainDraftActive,
    selectedKind,
    rows: candidateRows,
  });
  const syncedSelectedIdRef = useRef<string | null>(selectedKind !== null ? selectedId : null);
  const prevMainDraftRef = useRef<boolean>(mainDraftActive);
  useEffect(() => {
    if (draftNav && draftNav.seq !== syncedDraftSeqRef.current) {
      syncedDraftSeqRef.current = draftNav.seq;
      chooseKindFilter(draftNav.kind);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draftNav?.seq, draftNav?.kind]);
  useEffect(() => {
    if (stewardActive) return;
    if (coreDirectory?.active || coreDirectory?.selectedGoalId || coreDirectory?.selectedSubagentId) chooseKindFilter('main');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stewardActive, coreDirectory?.active, coreDirectory?.selectedGoalId, coreDirectory?.selectedSubagentId]);
  useEffect(() => {
    if (mainDraftActive && !prevMainDraftRef.current && storedKind === null) {
      chooseKindFilter('main');
    }
    prevMainDraftRef.current = mainDraftActive;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mainDraftActive]);
  useEffect(() => {
    if (!selectedId) {
      syncedSelectedIdRef.current = null;
      return;
    }
    if (syncedSelectedIdRef.current === selectedId || selectedKind === null) return;
    syncedSelectedIdRef.current = selectedId;
    if (selectedKind !== effectiveKind) {
      chooseKindFilter(selectedKind);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedId, selectedKind, effectiveKind]);
  // While searching, the tab/workspace bar is hidden, so search spans both Chat and loop across workspaces.
  const activeKindFilter: SidebarKindFilter = search.trim() ? 'all' : effectiveKind;
  const kindFilteredRows = filterThreadsByKind(everyRow, activeKindFilter);
  const byGoal = activeKindFilter === 'main';
  // Only Chat groups by directory. A Goal can span several workspaces.
  const workspaceChips = merged || byGoal ? [] : buildWorkspaceChips(kindFilteredRows, {
    personalDirectory,
    label: (cwd) => (cwd === personalDirectory ? t('personal.private') : folderName(cwd)),
    needsYouGoals,
    members,
    forks,
  });
  const showWsChips = !stewardPane && workspaceChips.length >= 2;
  const activeWsFilter = !search.trim() && showWsChips && workspaceFilter && workspaceChips.some((c) => c.key === workspaceFilter) ? workspaceFilter : null;
  const wsPrimaryCount = workspaceChips.filter((c) => c.primary).length;
  const wsSlots = compact ? 5 : (wsPrimaryCount > 3 || workspaceChips.length > wsPrimaryCount ? 2 : 3);
  const wsLayout = layoutWorkspaceStrip(workspaceChips, activeWsFilter, wsSlots);
  const withExternal = activeWsFilter
    ? kindFilteredRows.filter((thread) => !thread.scratch && (projectDir(thread).real || projectDir(thread).cwd).replace(/\/+$/, '') === activeWsFilter)
    : kindFilteredRows;
  const filteredMerged = merged
    ? merged.map((source) => {
        if (activeKindFilter === 'all') return source;
        const keptRoots = new Set(filterThreadsByKind(ownRows(source.threads), activeKindFilter).map((item) => item.id));
        return {
          ...source,
          threads: source.threads.filter((item) =>
            keptRoots.has(item.id) ||
            (item.forkGroup ? keptRoots.has(item.forkGroup) : false) ||
            (activeKindFilter !== 'main' && item.coordination ? keptRoots.has(item.coordination.rootId) : false),
          ),
        };
      })
    : null;
  const mergedModel = filteredMerged ? buildMerged(filteredMerged, search, new Date(), selectedId) : null;
  const statusPartition = !byGoal && !mergedModel && !search.trim()
    ? partitionSidebarStatusGroups(withExternal, { selectedId, needsYouGoals, dispatchedChildren, members, forks })
    : null;
  // The status groups (needs you, in progress) head the list in both views; what they hold is left
  // out of the time order and of the folder groups below them, so nothing is listed twice. While
  // searching there are no status groups and the time order keeps its own urgent group.
  const restRows = statusPartition ? statusPartition.rest : withExternal;
  const activityModel = (byGoal || byActivity) && !mergedModel
    ? buildActivity(restRows, search, new Date(), selectedId, { forks, members })
    : null;
  const model = buildSidebar(restRows, sections, search);
  const totalVisibleInDefault = (activityModel ? activityModel.count : model.count) + (statusPartition ? statusPartition.need.length + statusPartition.working.length : 0);
  // Out of their project groups, rows say where they are and what was asked last.
  const flat = byGoal || byActivity || Boolean(mergedModel);
  const wanted = sidebarAttentionCount(threads, selectedId, { forks, members });
  const waitingDispatched = dispatchedChildren
    ? [...dispatchedChildren.values()].flat().filter((thread) => thread.waiting).length
    : 0;
  const waitingForks = forks
    ? [...forks.values()].flat().filter((item) => !item.thread.doneAt && item.thread.waiting).length
    : 0;
  const waitingMembers = members
    ? [...members.values()].flat().filter((thread) => !thread.doneAt && thread.waiting).length
    : 0;
  // The bell's red dot is for what waits on the person: a session asking, a branch waiting, or a Goal needing a decision.
  const waitingOnYou = threads.filter((thread) => !thread.doneAt && thread.waiting).length + waitingDispatched + waitingForks + waitingMembers + needsYouGoals.size;
  // The machine on screen being down hides its list, unless every machine is listed.
  const down = hostDown && !mergedModel;
  // Single truth condition: Steward mode is only active when its config is present and the host is reachable.
  const stewardMode = stewardPane && !down;
  // While searching, everything is expanded so matches are never hidden inside a closed group.
  const isOpen = (key: string) => Boolean(search.trim()) || !collapsed.has(key);

  // Back to the folder view, the conversation on screen is found where it is filed and brought
  // into sight, as in Codex: its folder group opened, the list scrolled to the row.
  const toggleActivity = () => {
    const next = !byActivity;
    if (!next && !mergedModel && selectedId) {
      const loc = locateThreadInSidebar(model, selectedId, members, forks, dispatchedChildren, statusPartition);
      if (loc) {
        if (loc.groupKey && collapsed.has(loc.groupKey)) toggle(loc.groupKey);
        if (
          loc.groupKey &&
          (loc.groupKey.startsWith('section:') || loc.groupKey.startsWith('project:') || loc.groupKey === 'scratch') &&
          collapsed.has('status:recent')
        ) {
          toggle('status:recent');
        }
        if (loc.parallelParentId && teamOpen.get(loc.parallelParentId) === false) {
          setTeamOpen((old) => new Map(old).set(loc.parallelParentId!, true));
        }
        if (loc.inDone && !doneOpen) setDoneOpen(true);
        pendingRevealRef.current = selectedId;
      }
    }
    setByActivity(next);
  };

  useLayoutEffect(() => {
    const targetId = pendingRevealRef.current;
    if (!targetId) return;
    pendingRevealRef.current = null;
    const container = scrollRef.current;
    if (!container) return;
    const target = [...container.querySelectorAll<HTMLElement>('[data-thread-id]')].find(
      (el) => el.dataset.threadId === targetId,
    );
    if (!target) return;
    const cRect = container.getBoundingClientRect();
    const tRect = target.getBoundingClientRect();
    const top = container.scrollTop + (tRect.top - cRect.top) - (cRect.height - tRect.height) / 2;
    container.scrollTop = Math.max(0, Math.min(container.scrollHeight - container.clientHeight, top));
  }, [byActivity, doneOpen, collapsed, teamOpen]);

  const MARK_LABELS = { waiting: t('notices.unknown.label'), running: t('status.running'), error: t('status.error'), unread: t('sidebar.unread'), draft: t('sidebar.draft') } as const;

  const hasDraft = (threadId: string, onHost: string | null = hostId) => Boolean(draftKeys?.has(onHost ? `host:${onHost}:${threadId}` : threadId));
  const agentById = new Map((agents ?? []).map((a) => [a.id, a]));
  const tagged = taggedAgents(agents ?? []);

  const now = Date.now();
  const compactRowTime = (iso: string) => {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '';
    const today = new Date(now);
    const sameDay =
      d.getFullYear() === today.getFullYear() &&
      d.getMonth() === today.getMonth() &&
      d.getDate() === today.getDate();
    return sameDay ? clockLabel(iso, today) : timeAgo(iso, now);
  };

  const goalsById = new Map(coreDirectory?.goals.map(goal => [goal.goalId, goal]));
  const canContinue = (goalId: string) => {
    const goal = goalsById.get(goalId);
    return goal && goal.activationState !== 'unknown' ? !isGoalPaused(goal) : !coreDirectory?.pending;
  };
  // A local thread can outlive its receiver. Check the same binding as the
  // reader, then match the member and lifetime from the verified directory.
  const receiverFor = (thread: Thread) => {
    if (hostId || merged || down || coreDirectory?.readOnly) return;
    const hint = sidebarReceiver(thread);
    if (!hint) return;
    const session = coreDirectory?.managedSessions?.get(hint.sessionId);
    if (session && session.goalId === hint.goalId && session.instance === hint.instance
      && session.agentId === hint.agentId) return session;
  };

  /** Single-line quiet row: unified left SVG mode icon, single-line title, right status or time. */
  const runningHostThreads = new Set<string>();
  const selectedSession: { current: { title: string; summary: string; mode: SidebarSessionMode; stateTone: SidebarSessionStateTone } | null } = { current: null };
  const row = (thread: Thread, rawTitle = thread.title, preview = thread.preview, on?: Elsewhere, inDone = false) => {
    const { goalTitle, goalId } = sidebarGoalLink(thread);
    const title = sanitizeSidebarTitle(rawTitle, {
      goalTitle, goalId,
      fallback: thread.cwd.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || thread.cwd,
    });
    const open = on?.open;
    const mark = threadMark(thread, thread.id === selectedId, hasDraft(thread.id, on ? (on.hostId ?? null) : hostId));
    const offline = on?.offline ?? (!on && hostDown ? t('sidebar.hostDown') : undefined);
    const theirs = on && on.agents !== undefined;
    const byId = theirs ? on.agents ?? new Map<string, AgentMarkInfo>() : agentById;
    const tags = theirs ? taggedAgents([...byId.values()]) : tagged;
    const agent = byId.get(thread.agent);
    const hint = [agent && tags.has(agent.id) ? agent.label : null, thread.worktree ? t('sidebar.inWorktree', thread.worktree.branch) : null, thread.forkedFrom ? t('sidebar.fork') : null, thread.schedule ? t('sidebar.scheduleRun', thread.schedule.name) : null].filter(Boolean).join(' · ');
    // One quiet line per row in every view; the latest words show only while searching.
    const handoff = thread.loopx?.handoff;
    const receiver = receiverFor(thread);
    const back = snoozed(thread);
    const parentDone = Boolean(thread.doneAt) && !inDone;
    const loopRow = isLoopxRow(thread);
    const childList = loopRow ? (dispatchedChildren?.get(thread.id) ?? []) : [];
    const isWaiting = mark === 'waiting' || childList.some((c) => c.waiting);
    const isError = mark === 'error' || receiver?.status === 'failed' || receiver?.status === 'error';
    const classification = classifySidebarSession(thread, {
      receiver,
      canContinue: receiver ? canContinue(receiver.goalId) : false,
      offline: Boolean(offline),
      isWaiting,
      isError,
      isRunning: thread.status === 'running' || runningHostThreads.has(thread.id) || childList.some(c => c.status === 'running'),
    });
    const managed = classification.managed;
    const detail = query && !managed ? preview : null;
    const desc = describeSidebarSession(classification, {
      offline,
      openOnLabel: on?.label && open ? t('sidebar.merged.openOn', on.label) : null,
      hint: hint || null,
    });
    if (thread.id === selectedId) {
      selectedSession.current = { title, summary: desc.summary, mode: classification.mode, stateTone: classification.stateTone };
    }
    const rightMeta = offline ? (
      <span className="thread-status-tag is-muted">{offline}</span>
    ) : isWaiting ? (
      <span className="thread-status-tag is-waiting" title={mark === 'waiting' ? waitingLabel(thread) : t('sidebar.statusPendingShort')}>
        {t('sidebar.statusPendingShort')}
      </span>
    ) : isError ? (
      <span className="thread-status-tag is-error">{t('sidebar.failed')}</span>
    ) : classification.handoffIncomplete ? (
      <span className="thread-status-tag is-waiting">{t('loopx.handoff.incomplete')}</span>
    ) : classification.stateTone === 'running' ? (
      <span className="thread-status-tag is-running">{t('sidebar.statusRunningShort')}</span>
    ) : back ? (
      <span className="thread-status-tag is-muted">{t('sidebar.snoozedNote', snoozeTimeLabel(back))}</span>
    ) : (
      <time className="thread-time" dateTime={thread.updatedAt}>{compactRowTime(thread.updatedAt)}</time>
    );
    return (
    <div
      key={thread.id}
      data-thread-id={thread.id}
      data-session-mode={classification.mode}
      data-session-state={classification.stateTone}
      data-binding-status={classification.bindingStatus}
      className={`thread-row${thread.id === selectedId ? ' active' : ''}${mark === 'unread' || isWaiting ? ' attention' : ''}`}
      onContextMenu={(e) => {
        e.preventDefault();
        onThreadMenu(thread, e.clientX, e.clientY);
      }}
      {...longPress(thread)}
    >
      <button
        className="thread-item"
        onClick={() => (open ? open() : onSelect(thread.id))}
        title={desc.tooltip}
        data-tooltip={desc.tooltip}
        aria-description={desc.tooltip}
      >
        <span className="thread-text">
          <span className="thread-head">
            <SessionModeGlyph
              mode={classification.mode}
              stateTone={classification.stateTone}
              bindingStatus={classification.bindingStatus}
            />
            <span className="thread-title">{title}</span>
            {parentDone && <span className="thread-note parent-done">{t('sidebar.parentDone')}</span>}
            {flat && on?.label && <span className="thread-host" title={on.label}>{on.label}</span>}
            {!handoff && !managed && flat && !byGoal && <span className="thread-dir">{folderName(projectDir(thread).cwd)}</span>}
          </span>
          {detail && <span className="thread-preview">{detail}</span>}
        </span>
        <span className="thread-right-meta">{rightMeta}</span>
      </button>
      <button className="row-more" aria-label={t('sidebar.more', thread.title)} onClick={(e) => onThreadMenu(thread, ...below(e))}>
        <IconMore size={15} />
      </button>
    </div>
    );
  };

  /**
   * A conversation an agent on this machine already has, sitting among the threads by its time.
   */
  const externalRow = (thread: Thread) => {
    const session = thread.external!;
    const key = `${session.agent}:${session.sessionId}`;
    const busy = importingExternal === key;
    const classification = classifySidebarSession(thread, { isRunning: busy });
    const desc = describeSidebarSession(classification, {
      hint: t('sidebar.externalHint'),
    });
    return (
      <div
        key={thread.id}
        data-session-mode={classification.mode}
        data-session-state={classification.stateTone}
        data-binding-status={classification.bindingStatus}
        className="thread-row external"
      >
        <button
          className="thread-item"
          disabled={importingExternal !== null}
          onClick={() => onImportExternal?.(session)}
          title={desc.tooltip}
          data-tooltip={desc.tooltip}
          aria-description={desc.tooltip}
        >
          <span className="thread-text">
            <span className="thread-head">
              <SessionModeGlyph
                mode={classification.mode}
                stateTone={classification.stateTone}
                bindingStatus={classification.bindingStatus}
              />
              <span className="thread-title">{thread.title}</span>
              {flat && !byGoal && <span className="thread-dir">{folderName(projectDir(thread).cwd)}</span>}
            </span>
          </span>
          <span className="thread-right-meta">
            {busy ? (
              <span className="thread-status-tag is-running">{t('sidebar.externalImporting')}</span>
            ) : (
              <time className="thread-time" dateTime={thread.updatedAt}>{compactRowTime(thread.updatedAt)}</time>
            )}
          </span>
        </button>
      </div>
    );
  };

  /** Who in a branch group comes first: whoever is waiting or running, then whoever was last heard from. */
  const busy = (thread: Thread) => (thread.waiting ? 2 : thread.status === 'running' ? 1 : 0);

  // One run of overlapping agent marks, the frontmost carrying the most urgency; the words stay in
  // the button's label. Null when any agent has no mark, so text takes over.
  const stackLine = (list: Thread[], dimQuiet = true, on?: Elsewhere) => {
    const byId = on && on.agents !== undefined ? on.agents ?? new Map<string, AgentMarkInfo>() : agentById;
    const chips = list.map((m) => ({
      id: m.id,
      mark: byId.get(m.agent)?.icon,
      quiet: busy(m) === 0 && !threadMark(m, m.id === selectedId),
    }));
    if (chips.some((c) => !c.mark)) return null;
    const shown = chips.slice(0, 3);
    return (
      <span className="stack-line">
        {shown.map((c, i) => (
          <span key={c.id} className={`stack-chip${dimQuiet && c.quiet ? ' dim' : ''}`} style={{ zIndex: shown.length - i }}>
            <AgentMark path={c.mark as string} size={compact ? 12.5 : 11.5} />
          </span>
        ))}
        {chips.length > shown.length && <span className="stack-more" aria-hidden="true">+{chips.length - shown.length}</span>}
      </span>
    );
  };

  // One dot stands for the whole run: waiting, then error, unread, running, draft; none when all is quiet.
  const runDot = (list: Thread[], on?: Elsewhere) => {
    const draftHost = on ? (on.hostId ?? null) : hostId;
    const marks = [...new Set(list.map((m) => threadMark(m, m.id === selectedId, hasDraft(m.id, draftHost))).filter(Boolean))] as ThreadMark[];
    const mark = (['waiting', 'error', 'unread', 'running', 'draft'] as const).find((m) => marks.includes(m));
    return mark ? <span className={`dot ${mark}`} role="img" aria-label={MARK_LABELS[mark]} title={MARK_LABELS[mark]} /> : null;
  };

  const teamOf = (thread: Thread) => {
    const team = members?.get(thread.id) ?? [];
    const dispatched = dispatchedChildren?.get(thread.id) ?? [];
    if (!dispatched.length) return team.length ? team : undefined;
    if (!team.length) return dispatched;
    const seen = new Set(team.map((m) => m.id));
    return [...team, ...dispatched.filter((d) => !seen.has(d.id))];
  };
  const forksOf = (thread: Thread, team: Thread[] = []): ForkSubchatItem[] => {
    if (!forks?.size) return [];
    const teamIds = new Set(team.map((m) => m.id));
    const seen = new Set<string>();
    const out: ForkSubchatItem[] = [];
    for (const item of forks.get(thread.id) ?? []) {
      if (seen.has(item.thread.id) || teamIds.has(item.thread.id)) continue;
      seen.add(item.thread.id);
      out.push(item);
    }
    return out;
  };
  const parallelOpenFor = (keyId: string, forkItems: ForkSubchatItem[], team: Thread[], inDone = false) => {
    if (search.trim()) return true;
    const manual = teamOpen.get(keyId);
    if (manual !== undefined) return manual;
    if (flat && !inDone) {
      return forkItems.some((f) => isHotFork(f.thread, selectedId)) || team.some((m) => isHotTeamMember(m, selectedId));
    }
    return [...forkItems.map((f) => f.thread), ...team].some((m) => busy(m) > 0 || m.id === selectedId);
  };
  /** Horizontal axis under a card: forked sub-conversations + team members in one collapsible drawer. */
  const parallelToggle = (keyThread: Thread, forkItems: ForkSubchatItem[], team: Thread[], on?: Elsewhere, inDone = false) => {
    const allThreads = [...forkItems.map((f) => f.thread), ...team];
    const sorted = [...allThreads].sort((a, b) => compareBranches(a, b, selectedId));
    const open = parallelOpenFor(keyThread.id, forkItems, team, inDone);
    const working = sorted.filter((m) => m.status === 'running').length;
    const waiting = sorted.filter((m) => m.waiting).length;
    const stack = stackLine(sorted, true, on);
    const label = forkItems.length > 0 ? t('sidebar.parallel', sorted.length) : t('sidebar.agents', sorted.length);
    return (
      <button
        type="button"
        className="handover-toggle"
        aria-expanded={open}
        onClick={() => {
          if (open) {
            setPeekOpen((old) => {
              if (!old.has(keyThread.id)) return old;
              const next = new Set(old);
              next.delete(keyThread.id);
              return next;
            });
          }
          setTeamOpen((old) => new Map(old).set(keyThread.id, !open));
        }}
        aria-label={[label, waiting ? t('sidebar.waitingCount', waiting) : working ? t('team.running', working) : null, open ? t('sidebar.collapseTeam', keyThread.title) : t('sidebar.expandTeam', keyThread.title)].filter(Boolean).join(' · ')}
      >
        {stack ? (
          <>
            {runDot(sorted, on)}
            {stack}
          </>
        ) : (
          <>
            {runDot(sorted, on)}
            {forkItems.length > 0 && <span className="fork-toggle-ico"><IconFork size={12} /></span>}
            <span>{label}</span>
            {(waiting || working) > 0 && <span className="team-note">{waiting ? t('sidebar.waitingCount', waiting) : t('team.running', working)}</span>}
          </>
        )}
        <IconChevron size={11.5} open={open} />
      </button>
    );
  };
  const parallelList = (keyThread: Thread, forkItems: ForkSubchatItem[], team: Thread[], on?: Elsewhere, inDone = false) => {
    if (!parallelOpenFor(keyThread.id, forkItems, team, inDone)) return null;
    const peek = flat && !inDone && !search.trim() && !peekOpen.has(keyThread.id) && teamOpen.get(keyThread.id) !== true;
    const { forks: sortedForks, team: sortedTeam, hiddenCount } = sliceParallelBranches(forkItems, team, selectedId, peek);
    const askPrefix = t('sideChat.threadTitle', '');
    const theirs = Boolean(on && on.agents !== undefined);
    const known = theirs ? on!.agents !== null : agents !== null;
    const byId = theirs ? on!.agents ?? new Map<string, AgentMarkInfo>() : agentById;
    const draftHost = on ? (on.hostId ?? null) : hostId;
    const pickChild = (id: string) => (on?.open ? onOpenElsewhere?.(on.hostId ?? null, id) : onSelect(id));
    const memberBadge = (
      thread: Thread,
      kindIcon: ReactNode,
      kindLabel: string,
      mark: ThreadMark | null,
      done = false,
    ) => {
      const agent = byId.get(thread.agent);
      const hasStatus = done || Boolean(mark);
      const statusLabel = mark === 'waiting' ? waitingLabel(thread) : mark ? MARK_LABELS[mark] : t('status.idle');
      return (
        <span className={`handover-member-badge${hasStatus ? ' has-status' : ''}`}>
          <span className="handover-member-tile">
            {agent?.icon
              ? <span className="agent-mark" role="img" aria-label={agent.label} title={agent.label}><AgentMark path={agent.icon} size={compact ? 12.5 : 11.5} /></span>
              : known ? <span className="agent-tag" title={thread.agent}>{thread.agent.slice(0, 2)}</span> : null}
          </span>
          {done
            ? <span className="fork-done-mark" role="img" aria-label={t('sidebar.done')} title={t('sidebar.done')}><IconCheck size={7.5} /></span>
            : mark
              ? <span className={`dot ${mark}`} role="img" aria-label={statusLabel} title={statusLabel} />
              : null}
          <span className="fork-kind-ico" role="img" aria-label={kindLabel} title={kindLabel}>{kindIcon}</span>
        </span>
      );
    };
    const kindSize = compact ? 9.5 : 8.5;
    return (
      <div className="handover-members">
        {sortedForks.map(({ thread: f }) => {
          const agent = byId.get(f.agent);
          const mark = threadMark(f, f.id === selectedId, hasDraft(f.id, draftHost));
          const kind = f.forkKind ?? (f.agentSessionId && f.forkedFrom ? 'fork' : 'handoff');
          const kindLabel = kind === 'handoff' ? t('sidebar.kind.handoff') : kind === 'ask' ? t('sidebar.kind.ask') : t('sidebar.kind.fork');
          const kindIcon = kind === 'handoff' ? <IconHandover size={kindSize} /> : kind === 'ask' ? <IconSideChat size={kindSize} /> : <IconFork size={kindSize} />;
          const displayTitle = kind === 'ask' && askPrefix && f.title.startsWith(askPrefix)
            ? f.title.slice(askPrefix.length) || f.title
            : f.title;
          return (
            <button
              key={f.id}
              type="button"
              data-thread-id={f.id}
              className={`handover-member${f.id === selectedId ? ' active' : ''}${f.doneAt ? ' is-done' : ''}`}
              aria-current={f.id === selectedId ? 'true' : undefined}
              title={[kindLabel, agent?.label ?? f.agent, f.forkTag, f.title].filter(Boolean).join(' · ')}
              onClick={() => pickChild(f.id)}
              onContextMenu={on?.open ? undefined : (e) => { e.preventDefault(); onThreadMenu(f, e.clientX, e.clientY); }}
              {...(on?.open ? {} : longPress(f))}
            >
              {memberBadge(f, kindIcon, kindLabel, mark, Boolean(f.doneAt))}
              {f.forkTag ? <span className="fork-tag-pill">{f.forkTag}</span> : null}
              {(!f.forkTag || displayTitle !== f.forkTag) ? <span className="handover-member-name">{displayTitle}</span> : <span className="handover-member-name" />}
              <time className="handover-member-time" dateTime={f.updatedAt}>{timeAgo(f.updatedAt, now)}</time>
            </button>
          );
        })}
        {sortedTeam.map((m) => {
          const mark = threadMark(m, m.id === selectedId, hasDraft(m.id, draftHost));
          return (
            <button
              key={m.id}
              type="button"
              data-thread-id={m.id}
              className={`handover-member${m.id === selectedId ? ' active' : ''}${m.doneAt ? ' is-done' : ''}`}
              aria-current={m.id === selectedId ? 'true' : undefined}
              title={m.title}
              onClick={() => pickChild(m.id)}
              onContextMenu={on?.open ? undefined : (e) => { e.preventDefault(); onThreadMenu(m, e.clientX, e.clientY); }}
              {...(on?.open ? {} : longPress(m))}
            >
              {memberBadge(m, <IconAgents size={kindSize} />, t('sidebar.kind.team'), mark, Boolean(m.doneAt))}
              <span className="handover-member-name team-member-text">{deliveredPreview(m.coordination?.doing ?? '') || m.title}</span>
              <time className="handover-member-time" dateTime={m.updatedAt}>{timeAgo(m.updatedAt, now)}</time>
            </button>
          );
        })}
        {hiddenCount > 0 && (
          <button
            type="button"
            className="fork-peek-more"
            onClick={() => setPeekOpen((old) => new Set(old).add(keyThread.id))}
          >
            <span>{t('sidebar.expandMoreBranches', hiddenCount)}</span>
            <IconChevron size={12} open={false} />
          </button>
        )}
        {!on?.open && onForkSubchat && forkItems.length > 0 && hiddenCount === 0 && (
          <button type="button" className="fork-add-row" onClick={() => onForkSubchat(keyThread)}>
            <IconPlus size={11} />
            <span>{t('sidebar.addForkSubchat')}</span>
          </button>
        )}
      </div>
    );
  };
  // Topic row plus flat collapsible sub-conversation drawer. Loop rows keep internal subtasks/team
  // in the conversation's bottom pills; only manual user-created fork/handoff branches appear quietly here.
  const entry = (thread: Thread, on?: Elsewhere, inDone = false) => {
    if (thread.external) return externalRow(thread);
    const loopRow = isLoopxRow(thread);
    const team = loopRow
      ? []
      : on?.open
        ? (mergedMembersByHost?.get(on.hostId ?? null)?.get(thread.id) ?? [])
        : (members?.get(thread.id) ?? []);
    const forkItems = on?.open
      ? (mergedForksByHost?.get(on.hostId ?? null)?.get(thread.id) ?? []).filter((f) => !team.some((m) => m.id === f.thread.id))
      : forksOf(thread, team);
    const allParallel = [...forkItems.map((f) => f.thread), ...team];
    if (!allParallel.length) return row(thread, thread.title, thread.preview, on, inDone);
    const open = parallelOpenFor(thread.id, forkItems, team, inDone);
    const current = thread.id === selectedId || allParallel.some((m) => m.id === selectedId);
    return (
      <div key={thread.id} className={`handover-group team-group${open ? ' open' : ''}${current ? ' selected' : ''}`}>
        {row(thread, thread.title, thread.preview, on, inDone)}
        {parallelToggle(thread, forkItems, team, on, inDone)}
        {parallelList(thread, forkItems, team, on, inDone)}
      </div>
    );
  };

  const groupedRows = (list: Thread[], inDone = false) => list.map((thread) => entry(thread, undefined, inDone));

  const statusGroup = (key: 'need' | 'working', label: string, list: Thread[]) => {
    if (!list.length) return null;
    const storageKey = `status:${key}`;
    const open = isOpen(storageKey);
    return (
      <section key={storageKey} className="thread-group sidebar-status-group" data-status-group={key} aria-label={label}>
        <div className="group-head-row">
          <button className="group-head sidebar-status-head" aria-expanded={open} onClick={() => toggle(storageKey)}>
            <span className="group-status-name">{label}</span>
          </button>
        </div>
        {open && groupedRows(list)}
      </section>
    );
  };

  const group = (key: string, head: React.ReactNode, list: Thread[], extra?: React.ReactNode, emptyHint?: string) => (
    <section key={key} className="thread-group">
      <div className="group-head-row">
        <button className="group-head" aria-expanded={isOpen(key)} onClick={() => toggle(key)}>
          {head}
        </button>
        {extra}
      </div>
      {isOpen(key) && (list.length ? groupedRows(list) : emptyHint ? <p className="group-empty">{emptyHint}</p> : null)}
    </section>
  );

  // The one bottom fold for finished threads, the same in every sidebar view.
  const doneShown = (list: Thread[]) => (doneFoldOpen() ? list : list.filter((t) =>
    t.id === selectedId ||
    forks?.get(t.id)?.some((f) => f.thread.id === selectedId) ||
    (!isLoopxRow(t) && (members?.get(t.id)?.some((m) => m.id === selectedId) ?? false)),
  ));
  const doneFold = (count: number, rows: React.ReactNode) =>
    count > 0 && (
      <section className="thread-group">
        <div className="group-head-row">
          <button className="group-head" aria-expanded={doneFoldOpen()} onClick={() => setDoneOpen(!doneOpen)}>
            <IconCheck size={12} />
            <span className="group-name">{t('sidebar.done')}</span>
          </button>
        </div>
        {rows}
      </section>
    );

  const directory = !merged && !down && !stewardPane
    && activeKindFilter !== 'ordinary' ? coreDirectory : undefined;
  const showGoalsEntry = Boolean(directory && !query && effectiveKind === 'main');
  const goalsEntryTotal = directory?.goals.length ?? 0;
  const goalsEntryNeeds = directory
    ? (directory.needsCount ?? countSidebarNeedsYou(directory.goals, needsYouGoals))
    : 0;
  const goalsEntryActive = Boolean(directory?.active || directory?.selectedGoalId);
  const searchedCoreGoals = query && directory
    ? directory.goals.filter(goal =>
      [goal.title, goal.goalId, ...(goal.registeredAgents ?? [])].some(value => value.toLowerCase().includes(query.toLowerCase())))
    : [];
  const hasCoreGoals = Boolean(directory && directory.goals.length > 0);
  const empty = searchedCoreGoals.length || (showGoalsEntry && (hasCoreGoals || directory?.failure || directory?.pending)) ? null : (
    <p className="group-empty top" role={loading ? 'status' : undefined}>
      {loading
        ? t('sidebar.loading')
        : (search.trim() || activeWsFilter !== null)
          ? t('sidebar.noMatch')
          : effectiveKind === 'main'
            ? (compact ? t('sidebar.emptyLoopPhone') : t('sidebar.emptyLoop'))
            : (compact ? t('sidebar.emptyPhone') : t('sidebar.empty'))}
    </p>
  );

  const clock = (at: string | null) => {
    if (!at) return null;
    const d = new Date(at);
    const sameDay = d.toDateString() === new Date().toDateString();
    const hm = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
    return sameDay ? hm : `${d.getMonth() + 1}/${d.getDate()} ${hm}`;
  };
  const labelOf = new Map((merged ?? []).map((s) => [s.hostId, s.label]));
  const offlineOf = new Map((merged ?? []).filter(s => s.state === 'offline').map(s => [s.hostId, t('sidebar.merged.offline', s.label, clock(s.at))]));
  const agentsOf = new Map((merged ?? []).map((s) => [s.hostId, s.agents ? new Map(s.agents.map((a) => [a.id, a])) : null]));
  const hostedEntry = ({ thread, hostId: on }: HostedLoop, inDone = false) => (
    <Fragment key={JSON.stringify([on, thread.id])}>
      {entry(thread, mergedModel ? {
        hostId: on,
        label: byGoal || on === null ? undefined : labelOf.get(on),
        offline: offlineOf.get(on),
        open: on === hostId ? undefined : () => onOpenElsewhere?.(on, thread.id),
        agents: on === hostId ? undefined : agentsOf.get(on) ?? null,
      } : undefined, inDone)}
    </Fragment>
  );
  const visibleOriginals = new Map<string, readonly SidebarOriginal[]>();
  directory?.originals?.forEach((rows, goalId) => {
    const shown = query ? rows.filter(row => [row.agentId, row.executorId, row.modelId, goalId]
      .some(value => value?.toLowerCase().includes(query.toLowerCase()))) : rows;
    if (shown.length) visibleOriginals.set(goalId, shown);
  });
  const goalGroups = (byGoal || Boolean(query)) ? groupLoopsByGoal(
    mergedModel?.groups.flatMap(group => group.items)
      ?? activityModel?.groups.flatMap(group => group.threads.map(thread => ({ thread, hostId }))) ?? [],
    directory?.goals, new Map([...visibleOriginals].map(([id, rows]) => [id, rows[0]?.goalTitle ?? ''])),
  ).filter(group => byGoal || group.hasOriginals) : [];
  const selectedGroup = (directory?.selectedSubagentId && goalGroups.find(group =>
    !group.goalMissing && directory.hostSubagentsByGoal?.get(group.goalId)?.some(row => row.id === directory.selectedSubagentId),
  )?.key)
    || (directory?.selectedOriginal && goalGroups.find(group => group.hasOriginals && visibleOriginals.get(group.goalId)
      ?.some(row => row.sessionId === directory.selectedOriginal))?.key)
    || (selectedId && goalGroups.find(group => group.hostId === hostId && group.items.some(({ thread }) =>
      thread.id === selectedId || forks?.get(thread.id)?.some(fork => fork.thread.id === selectedId),
    ))?.key);
  useEffect(() => {
    // Reveal a new selection once, while letting the user collapse its group afterwards.
    if (selectedGroup && collapsed.has(selectedGroup)) toggle(selectedGroup);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedGroup, selectedId]);

  const stoppedGoalIds = new Set<string>();
  if (byGoal && !mergedModel && directory) {
    for (const g of directory.goals) {
      if (g.activationState === 'stopped' || g.status === 'stopped') stoppedGoalIds.add(g.goalId);
    }
  }
  const { active: activeGoalGroups, stopped: stoppedGoalGroups } = partitionLoopGoalGroups(goalGroups, stoppedGoalIds);
  const stoppedFoldOpen = Boolean(query) || stoppedGoalsOpen;
  const visibleStoppedGoalGroups = stoppedFoldOpen
    ? stoppedGoalGroups
    : stoppedGoalGroups.filter(group => group.key === selectedGroup || directory?.selectedGoalId === group.goalId);

  const renderGoalSection = (group: LoopGoalGroup) => {
    const allOriginals = group.hasOriginals ? visibleOriginals.get(group.goalId) ?? [] : [];
    const groupThreads = group.items.map(item => item.thread);
    const groupThreadById = new Map(groupThreads.map(th => [th.id, th]));
    const dispatchSummary = !mergedModel && !group.goalMissing && directory ? deriveGoalDispatchedAgents({
      goalId: group.goalId, goal: group.available ? goalsById.get(group.goalId) : null, agents, localThreads: groupThreads,
      delegations: directory.delegationsByGoal?.get(group.goalId), hostSubagents: directory.hostSubagentsByGoal?.get(group.goalId),
    }) : null;
    for (const entry of dispatchSummary?.activeEntries ?? []) {
      if (entry.target.kind === 'thread' && representedHostTurn(entry, groupThreads)) runningHostThreads.add(entry.target.threadId);
    }
    const activeDispatches = dispatchSummary ? filterSidebarDispatchedEntries(dispatchSummary, groupThreads) : [];
    const selectedSettledDispatch = directory?.selectedSubagentId && dispatchSummary
      ? dispatchSummary.entries.find(row => row.id === directory.selectedSubagentId && !activeDispatches.some(a => a.id === row.id))
      : undefined;
    const sidebarDispatches = selectedSettledDispatch ? [...activeDispatches, selectedSettledDispatch] : activeDispatches;
    const resolveSubagentParent = (entry: DispatchedAgentEntry) => {
      if (entry.source !== 'host_subagent' && entry.target.kind !== 'host_subagent') return null;
      const parentThreadId = entry.parentThreadId ?? (entry.target.kind === 'host_subagent' ? entry.target.threadId : null);
      const parentThread = parentThreadId ? groupThreadById.get(parentThreadId) ?? null : null;
      const parentSessionId = entry.parentSessionId ?? parentThread?.agentSessionId ?? null;
      const parentAgentId = entry.parentAgentId
        ?? parentThread?.loopx?.managedAgentId
        ?? parentThread?.loopx?.attachedAgentId
        ?? parentThread?.loopx?.goalAgentId
        ?? null;
      return { parentThreadId, parentThread, parentSessionId, parentAgentId };
    };
    const allOriginalsByAgent = new Map<string, SidebarOriginal[]>();
    for (const row of allOriginals) {
      const list = allOriginalsByAgent.get(row.agentId) ?? [];
      list.push(row);
      allOriginalsByAgent.set(row.agentId, list);
    }
    const neededOriginalSessions = new Set<string>();
    for (const entry of sidebarDispatches) {
      const parent = resolveSubagentParent(entry);
      if (!parent || (parent.parentThreadId && groupThreadById.has(parent.parentThreadId))) continue;
      if (parent.parentSessionId && allOriginals.some(row => row.sessionId === parent.parentSessionId)) {
        neededOriginalSessions.add(parent.parentSessionId);
      } else if (parent.parentAgentId && allOriginalsByAgent.get(parent.parentAgentId)?.length === 1) {
        neededOriginalSessions.add(allOriginalsByAgent.get(parent.parentAgentId)![0]!.sessionId);
      }
    }
    const sidebarOriginals = group.items.length === 0 || Boolean(query)
      ? allOriginals
      : allOriginals.filter(row => directory?.selectedOriginal === row.sessionId || neededOriginalSessions.has(row.sessionId));
    const visibleOriginalBySession = new Map(sidebarOriginals.map(row => [row.sessionId, row]));
    const visibleOriginalsByAgent = new Map<string, SidebarOriginal[]>();
    for (const row of sidebarOriginals) {
      const list = visibleOriginalsByAgent.get(row.agentId) ?? [];
      list.push(row);
      visibleOriginalsByAgent.set(row.agentId, list);
    }
    const matchVisibleOriginal = (parentSessionId: string | null, parentAgentId: string | null): SidebarOriginal | undefined => {
      if (parentSessionId && visibleOriginalBySession.has(parentSessionId)) return visibleOriginalBySession.get(parentSessionId);
      if (parentAgentId && visibleOriginalsByAgent.get(parentAgentId)?.length === 1) return visibleOriginalsByAgent.get(parentAgentId)![0];
      return undefined;
    };
    const threadsWithUnrepresentedSubagent = new Set<string>();
    for (const entry of sidebarDispatches) {
      const parent = resolveSubagentParent(entry);
      if (!parent?.parentThreadId || !groupThreadById.has(parent.parentThreadId)) continue;
      if (!matchVisibleOriginal(parent.parentSessionId, parent.parentAgentId)) {
        threadsWithUnrepresentedSubagent.add(parent.parentThreadId);
      }
    }
    const previous = new Set(groupThreads.filter(thread =>
      !mergedModel && !threadsWithUnrepresentedSubagent.has(thread.id)
      && thread.loopx?.nativeHistory && thread.loopx.attachedAgentId === null
      && !thread.loopx.handoff && !thread.waiting && !thread.queued?.length && !thread.unread
      && thread.status === 'idle' && !hasDraft(thread.id, hostId) && !forks?.get(thread.id)?.length));
    const activeGroupItems = group.items.filter(item => !previous.has(item.thread));
    const activeGroupThreadIds = new Set(activeGroupItems.map(item => item.thread.id));
    const subagentsByThreadId = new Map<string, DispatchedAgentEntry[]>();
    const subagentsByOriginalSession = new Map<string, DispatchedAgentEntry[]>();
    const unmountedDispatches: DispatchedAgentEntry[] = [];
    for (const entry of sidebarDispatches) {
      const parent = resolveSubagentParent(entry);
      if (parent) {
        if (parent.parentThreadId && activeGroupThreadIds.has(parent.parentThreadId)) {
          const list = subagentsByThreadId.get(parent.parentThreadId) ?? [];
          list.push(entry);
          subagentsByThreadId.set(parent.parentThreadId, list);
          continue;
        }
        const matchedOriginal = matchVisibleOriginal(parent.parentSessionId, parent.parentAgentId);
        if (matchedOriginal) {
          const list = subagentsByOriginalSession.get(matchedOriginal.sessionId) ?? [];
          list.push(entry);
          subagentsByOriginalSession.set(matchedOriginal.sessionId, list);
          continue;
        }
      }
      unmountedDispatches.push(entry);
    }
    const sessions = [...allOriginals, ...groupThreads.map(receiverFor)];
    const running = !mergedModel && (sessions.some(row => row?.activeTurnId)
      || dispatchSummary?.liveCount || groupThreads.some(th => th.status === 'running'));
    const open = isOpen(group.key);
    const active = group.available && directory?.selectedGoalId === group.goalId && !directory?.selectedSubagentId;
    const need = !mergedModel && !group.goalMissing && needsYouGoals.has(group.goalId);
    const machine = mergedModel && labelOf.get(group.hostId);
    const title = machine ? group.title + ' · ' + machine : group.title;
    // A thread can name a Goal before (or without) a matching directory row.
    // Reserve the controls, but never use the thread or the Goal count as authority.
    const goal = group.available ? goalsById.get(group.goalId) : undefined;
    const reason = directory?.readOnly ? t('sidebar.goalReadOnly')
      : directory?.failure || (directory?.pending ? t('sidebar.goalPending') : !goal ? t('loopx.goal.stateUnavailable') : undefined);
    const chatReason = reason ?? (goal?.activationState !== 'active' || isGoalPaused(goal) ? t('sidebar.goalInactive')
      : directory?.capabilitiesPending ? t('sidebar.agentsPending') : directory?.retryCapabilities ? t('sidebar.agentsFailed')
      : !directory?.newChat ? t('loopx.newChat.noAgent') : undefined);
    const isStoppedGoal = Boolean(goal && (goal.activationState === 'stopped' || goal.status === 'stopped'));
    const auto = !need && !running && goal?.activationState === 'active' && !isGoalPaused(goal) && sessions.some(row => row?.continueGoal);
    const renameReason = reason ?? (!onRenameGoal ? t('sidebar.goalReadOnly') : undefined);
    return (
      <section key={group.key} className="thread-group loop-goal" aria-label={title} data-loop-goal={group.goalId}>
        <div className="loop-goal-heading">
          <button className="loop-goal-toggle" type="button" aria-expanded={open}
            aria-label={t(open ? 'sidebar.collapseGoal' : 'sidebar.expandGoal', title)} onClick={() => toggle(group.key)}>
            <IconChevron size={13} open={open} />
          </button>
          <button className="loop-goal-title" type="button" title={title} aria-current={active ? 'page' : undefined}
            aria-expanded={group.available ? undefined : open}
            onClick={() => group.available ? directory?.open(group.goalId) : toggle(group.key)}>
            <span>{title}</span>
            {need && <span className="sidebar-ws-dot is-waiting" role="img" aria-label={t('sidebar.statusGroup.need')} />}
            {!need && !!running && <span className="sidebar-ws-dot is-running" role="img" aria-label={t('status.running')} />}
            {auto && <span className="loop-goal-autocontinue" role="img"
              aria-label={t('loopx.original.autoContinueOn')} title={t('loopx.original.autoContinueOn')}><IconSessionManaged size={13} /></span>}
            <span className="loop-goal-count">{group.items.length + sidebarOriginals.length}</span>
          </button>
          {!compact && directory && !group.hostId && !hostId && (
            <button type="button" className="loop-goal-rename" data-testid={`loop-goal-rename-${group.goalId}`}
              aria-label={t('loopx.goal.rename')} title={renameReason ?? t('loopx.goal.rename')}
              aria-disabled={renameReason ? true : undefined} aria-description={renameReason}
              onClick={event => renameReason ? event.currentTarget.focus() : onRenameGoal?.(group.goalId, group.editableTitle)}>
              <IconEdit size={13} />
            </button>
          )}
          {directory && <GroupAdd goalId={group.goalId} label={t('sidebar.newInGoal', title)}
            reason={chatReason} onClick={() => directory.newChat?.(group.goalId)} />}
        </div>
        {directory && !directory.readOnly && chatReason && (!isStoppedGoal || reason) && <div className="loop-goal-reason">
          {chatReason}
          {!reason && goal?.activationState === 'active' && directory.retryCapabilities &&
            <button type="button" className="ghost" onClick={directory.retryCapabilities}>{t('common.retry')}</button>}
        </div>}
        {open && <div className="loop-goal-members">
          {(() => {
            const openSubagent = onOpenSubagent ?? directory?.openSubagent;
            const renderDispatchRow = (entry: DispatchedAgentEntry, nested = false, parentOriginal?: SidebarOriginal) => {
              const { target, state } = entry;
              // An unpaired host observation is not a conversation or a request to leave the current one.
              if (entry.source === 'core_turn' && target.kind === 'overview') {
                const at = entry.updatedAt;
                return <details key={entry.id} className="loop-host-turn">
                  <summary className="loop-goal-dispatch-row" data-testid="sidebar-dispatched-row" data-dispatch-source={entry.source}>
                    <IconChevron size={12} />
                    <span className="wb-dispatch-name" title={entry.displayName}>{entry.displayName}</span>
                    <span className="wb-dispatch-source">{t('loopx.hostTurns.externalActivity')}</span>
                    <span className="wb-dispatch-state">{t('loopx.hostTurns.turn_open')}</span>
                  </summary>
                  <small>
                    {entry.hostSurface && <strong>{entry.hostSurface}</strong>}
                    {t('loopx.original.externalReadOnly')}
                    {at && Number.isFinite(Date.parse(at)) && <time dateTime={at}>{formatDateTime(at)}</time>}
                  </small>
                </details>;
              }
              const icon = entry.source !== 'host_subagent' && agentById.get(entry.agentId)?.icon;
              const waiting = state === 'delivered' || state === 'read';
              const isSelectedSubagent = Boolean(directory?.selectedSubagentId && directory.selectedSubagentId === entry.id);
              const fallbackParentThreadId = target.kind === 'host_subagent'
                ? (target.source === 'managed_session' ? null : target.threadId)
                : entry.parentThreadId ?? null;
              const fallbackParentAction = fallbackParentThreadId && groupThreadById.has(fallbackParentThreadId)
                ? () => onSelect(fallbackParentThreadId)
                : parentOriginal && directory?.openOriginal
                  ? () => directory.openOriginal!(parentOriginal)
                  : undefined;
              const openAction = target.kind === 'thread'
                ? () => onSelect(target.threadId)
                : target.kind === 'host_subagent'
                  ? (target.conversationId
                      ? (openSubagent ? () => openSubagent(entry) : fallbackParentAction)
                      : fallbackParentAction)
                  : target.kind === 'steward'
                    ? (directory?.openSteward ? () => directory.openSteward!(group.goalId) : undefined)
                    : target.kind === 'overview'
                      ? (group.available ? () => directory?.open(group.goalId) : groupThreads[0] ? () => onSelect(groupThreads[0].id) : undefined)
                      : fallbackParentAction;
              const rowClass = `loop-goal-dispatch-row${nested ? ' is-subagent-child' : ''}${isSelectedSubagent ? ' is-active' : ''}`;
              const rowTitle = t(entry.source === 'host_subagent' ? 'loopx.dispatch.host' : 'loopx.dispatch.core') + ' · ' + entry.displayName;
              const rowContent = <>
                <span className={`sidebar-ws-dot ${entry.live ? 'is-running' : waiting ? 'is-waiting' : 'is-idle'}`} />
                {icon && <AgentMark path={icon} size={12} />}
                <span className="wb-dispatch-name">{entry.displayName}{entry.role && entry.role !== entry.displayName && ' · ' + entry.role}</span>
                {entry.source === 'host_subagent' && <span className="wb-dispatch-source">{t('loopx.dispatch.host')}</span>}
                <span className="wb-dispatch-state">{waiting ? t('loopx.dispatch.waiting') : dispatchLabel(state)}</span>
              </>;
              return openAction
                ? <button type="button" className={rowClass} key={entry.id}
                    data-testid="sidebar-dispatched-row" data-dispatch-source={entry.source}
                    data-nested-subagent={nested ? 'true' : undefined}
                    aria-current={isSelectedSubagent ? 'page' : undefined}
                    title={rowTitle} onClick={openAction}>
                    {rowContent}
                  </button>
                : <div role="listitem" className={`${rowClass} is-static`} key={entry.id}
                    data-testid="sidebar-dispatched-row" data-dispatch-source={entry.source}
                    data-nested-subagent={nested ? 'true' : undefined}
                    title={rowTitle}>
                    {rowContent}
                  </div>;
            };
            return <>
              {sidebarOriginals.map(row => {
                const nestedChildren = (!query || byGoal) ? subagentsByOriginalSession.get(row.sessionId) : undefined;
                const classification = classifySidebarOriginal(row, { canContinue: canContinue(row.goalId) });
                const label = formatManagedOriginalLabel(row, agents);
                const metaHint = [row.agentId, row.executorId, row.modelId].filter(Boolean).join(' · ');
                const desc = describeSidebarSession(classification, {
                  hint: metaHint || null,
                });
                const isSelectedOriginal = directory?.selectedOriginal === row.sessionId;
                if (isSelectedOriginal) {
                  selectedSession.current = { title: label, summary: desc.summary, mode: classification.mode, stateTone: classification.stateTone };
                }
                const updatedText = row.updatedAt ? compactRowTime(row.updatedAt) : '';
                return <Fragment key={row.sessionId}>
                  <button type="button" className="loop-goal-dispatch-row"
                    data-testid="sidebar-original-row"
                    data-agent-id={row.agentId}
                    data-session-mode={classification.mode}
                    data-session-state={classification.stateTone}
                    data-binding-status={classification.bindingStatus}
                    aria-current={isSelectedOriginal ? 'page' : undefined}
                    title={desc.tooltip}
                    data-tooltip={desc.tooltip}
                    aria-description={desc.tooltip}
                    onClick={() => directory?.openOriginal?.(row)}>
                    <SessionModeGlyph
                      mode={classification.mode}
                      stateTone={classification.stateTone}
                      bindingStatus={classification.bindingStatus}
                    />
                    <span className="wb-dispatch-name">{label}</span>
                    <span className="thread-right-meta">
                      {classification.stateTone === 'error' ? (
                        <span className="thread-status-tag is-error">{t('sidebar.failed')}</span>
                      ) : classification.stateTone === 'running' ? (
                        <span className="thread-status-tag is-running">{t('sidebar.statusRunningShort')}</span>
                      ) : updatedText ? (
                        <time className="thread-time" dateTime={row.updatedAt ?? undefined}>{updatedText}</time>
                      ) : null}
                    </span>
                  </button>
                  {nestedChildren && nestedChildren.length > 0 && (
                    <div className="loop-goal-subagent-children" role="group"
                      data-testid="sidebar-subagent-children"
                      data-parent-original-session={row.sessionId}
                      data-parent-agent-id={row.agentId}
                      aria-label={`${formatManagedOriginalLabel(row, agents)} · ${t('loopx.dispatch.host')}`}>
                      <NestedSubagents entries={nestedChildren} selectedId={directory?.selectedSubagentId}
                        renderRow={child => renderDispatchRow(child, true, row)} />
                    </div>
                  )}
                </Fragment>;
              })}
              {(!query || byGoal) && <>
                {activeGroupItems.map(item => {
                  const nestedChildren = subagentsByThreadId.get(item.thread.id);
                  return <Fragment key={JSON.stringify([item.hostId, item.thread.id])}>
                    {hostedEntry(item)}
                    {nestedChildren && nestedChildren.length > 0 && (
                      <div className="loop-goal-subagent-children" role="group"
                        data-testid="sidebar-subagent-children"
                        data-parent-thread-id={item.thread.id}
                        aria-label={`${item.thread.title || item.thread.id} · ${t('loopx.dispatch.host')}`}>
                        <NestedSubagents entries={nestedChildren} selectedId={directory?.selectedSubagentId}
                          renderRow={child => renderDispatchRow(child, true)} />
                      </div>
                    )}
                  </Fragment>;
                })}
                {unmountedDispatches.map(entry => renderDispatchRow(entry, false))}
                {previous.size > 0 && <details className="loop-previous" open={query || group.items.some(item =>
                  previous.has(item.thread) && item.thread.id === selectedId) ? true : undefined}>
                  <summary>{t('sidebar.previousConversations')} · {previous.size}</summary>
                  {group.items.filter(item => previous.has(item.thread)).map(item => hostedEntry(item))}
                </details>}
              </>}
            </>;
          })()}
        </div>}
      </section>
    );
  };
  const stoppedGoalFold = stoppedGoalGroups.length > 0 && (
    <section className="thread-group" data-testid="sidebar-stopped-goals">
      <div className="group-head-row">
        <button
          type="button"
          className="group-head"
          data-testid="sidebar-stopped-goals-toggle"
          aria-expanded={stoppedFoldOpen}
          onClick={() => setStoppedGoalsOpen(!stoppedGoalsOpen)}
        >
          <IconChevron size={12} open={stoppedFoldOpen} />
          <span className="group-name">{t('loopx.stoppedGoals', stoppedGoalGroups.length)}</span>
        </button>
      </div>
      {visibleStoppedGoalGroups.map(renderGoalSection)}
    </section>
  );
  const goalSections = (
    <>
      {directory?.managedSubagentsNotice ? (
        <ManagedSubagentsNotice
          status={directory.managedSubagentsNotice.status}
          exhausted={directory.managedSubagentsNotice.exhausted}
          onRetry={directory.managedSubagentsNotice.onRetry}
        />
      ) : null}
      {activeGoalGroups.map(renderGoalSection)}
      {stoppedGoalFold}
    </>
  );

  const groups = mergedModel ? (
    <nav className="thread-groups activity merged" aria-label={t('sidebar.merged.label')}>
      {mergedModel.notes.filter(n => n.state !== 'offline').map((n) => (
        <p key={n.hostId ?? ''} className={`merged-note ${n.state}`} role={n.state === 'loading' ? 'status' : undefined}>
          {n.state === 'loading' ? t('sidebar.merged.loading', n.label) : t('sidebar.merged.failed', n.label, clock(n.at))}
        </p>
      ))}
      {mergedModel.count === 0 && !mergedModel.notes.some((n) => n.state === 'loading') && (offlineOf.size ? <p className="group-empty">{t('sidebar.hostDown')}</p> : empty)}
      {byGoal ? goalSections : mergedModel.groups.map((g) => (
        <section key={g.key} className="thread-group" aria-label={g.label}>
          <div className="group-label">{g.label}</div>
          {g.items.map(item => hostedEntry(item))}
        </section>
      ))}
      {doneFold(
        mergedModel.done.length,
        mergedModel.done
          .filter(({ thread, hostId: on }) =>
            doneFoldOpen() ||
            thread.id === selectedId ||
            mergedForksByHost?.get(on)?.get(thread.id)?.some((f) => f.thread.id === selectedId) ||
            (!isLoopxRow(thread) && (mergedMembersByHost?.get(on)?.get(thread.id)?.some((m) => m.id === selectedId) ?? false)),
          )
          .map(item => hostedEntry(item, true)),
      )}
    </nav>
  ) : activityModel ? (
    <nav className="thread-groups activity" aria-label={t(byGoal ? 'sidebar.loopsByGoal' : 'sidebar.threadsByActivity')}>
      {activityModel.count === 0 && !statusPartition?.need.length && !statusPartition?.working.length && !(query && goalGroups.length) && empty}
      {statusPartition && statusGroup('need', t('sidebar.statusGroup.need'), statusPartition.need)}
      {statusPartition && statusGroup('working', t('sidebar.statusGroup.working'), statusPartition.working)}
      {byGoal ? goalSections : <>
        {activityModel.groups.map((g) => (
          <section key={g.key} className="thread-group" aria-label={g.label}>
            <div className="group-label">{g.label}</div>
            {groupedRows(g.threads)}
          </section>
        ))}
        {query && goalSections}
      </>}
      {doneFold(activityModel.done.length, groupedRows(doneShown(activityModel.done), true))}
    </nav>
  ) : (() => {
    const recentCount =
      model.sections.reduce((acc, s) => acc + s.threads.length, 0) +
      model.projects.reduce((acc, p) => acc + p.threads.length, 0) +
      model.scratch.length;
    const recentOpen = isOpen('status:recent');
    const renderFiledGroups = (showProjectsHeading: boolean) => (
      <>
        {model.sections.length > 0 && (
          <div className="group-label-row">
            <span className="group-label">{t('sidebar.sections')}</span>
            <button className="group-add" aria-label={t('sidebar.newSection')} title={t('sidebar.newSection')} onClick={onNewSection}>
              <IconPlus size={14} />
            </button>
          </div>
        )}
        {model.sections.map(({ section, threads: list }) =>
          group(
            `section:${section.id}`,
            <span className="group-name">{section.name}</span>,
            list,
            <span className="group-head-actions">
              <GroupAdd label={t('sidebar.newInSection', section.name)} onClick={() => { chooseKindFilter('ordinary'); onNewIn({ sectionId: section.id }); }} />
              <button
                className="row-more"
                aria-label={t('sidebar.sectionMore', section.name)}
                onClick={(e) => onSectionMenu(section, ...below(e))}
              >
                <IconMore size={16} />
              </button>
            </span>,
            compact ? t('sidebar.sectionHintPhone') : t('sidebar.sectionHint'),
          ),
        )}

        {showProjectsHeading && model.projects.length > 0 && <div className="group-label">{t('sidebar.projects')}</div>}
        {model.projects.map((p) =>
          group(
            `project:${p.key}`,
            <span className="group-name" title={p.cwd}>
              {p.key === personalDirectory ? t('personal.private') : p.name}
            </span>,
            p.threads,
            <GroupAdd label={t('sidebar.newInProject', p.name)} onClick={() => { chooseKindFilter('ordinary'); onNewIn({ cwd: p.cwd }); }} />,
          ),
        )}
        {model.scratch.length > 0 &&
          group(
            'scratch',
            <span className="group-name">{t('projects.none')}</span>,
            model.scratch,
            <GroupAdd label={t('sidebar.newScratch')} onClick={() => { chooseKindFilter('ordinary'); onNewIn({ scratch: true }); }} />,
          )}
      </>
    );

    return (
      <nav className="thread-groups" aria-label={t('sidebar.threads')}>
        {totalVisibleInDefault === 0 && empty}

        {statusPartition && statusGroup('need', t('sidebar.statusGroup.need'), statusPartition.need)}
        {statusPartition && statusGroup('working', t('sidebar.statusGroup.working'), statusPartition.working)}

        {model.pinned.length > 0 &&
          group(
            'pinned',
            <>
              <IconPin size={13} />
              <span className="group-name">{t('sidebar.pinned')}</span>
            </>,
            model.pinned,
          )}

        {statusPartition ? (
          recentCount > 0 ? (
            <section className="sidebar-status-group sidebar-recent-group" data-status-group="recent">
              <div className="group-head-row">
                <button
                  className="group-head sidebar-status-head"
                  aria-expanded={recentOpen}
                  onClick={() => toggle('status:recent')}
                >
                  <span className="group-status-name">{t('sidebar.statusGroup.recent')}</span>
                </button>
              </div>
              {recentOpen && <div className="sidebar-recent-body">{renderFiledGroups(false)}</div>}
            </section>
          ) : (
            model.sections.length > 0 && renderFiledGroups(false)
          )
        ) : (
          renderFiledGroups(true)
        )}

        {doneFold(model.done.length, groupedRows(doneShown(model.done), true))}
        {!byGoal && query && goalSections}
      </nav>
    );
  })();

  // The pages after "Plans" and the pinned views: behind a "more" button, except the one on screen or one with a state to keep an eye on.
  const pages: NavPage[] = [
    ...(onOpenMachines ? [{ key: 'machines', label: t('hosts.machines'), icon: IconServer, active: machinesActive, onOpen: onOpenMachines }] : []),
    ...(onOpenSchedules ? [{ key: 'schedules', label: t('sidebar.schedules'), icon: IconClock, active: schedulesActive, onOpen: onOpenSchedules }] : []),
    ...(onOpenDesktop ? [{ key: 'desktop', label: t('desktop.title'), icon: IconDesktop, active: false, live: desktopRunning, liveLabel: t('desktop.running'), onOpen: onOpenDesktop }] : []),
  ];
  const { shown: pagesShown, hidden: pagesHidden } = navOverflow(pages);

  const searchTitle = stewardPane
    ? t('sidebar.stewardNav.searchPlaceholder')
    : onSearch
      ? t('sidebar.searchAll')
      : t('sidebar.search');
  const searchInput = (
    <input
      type="search"
      className="sidebar-search"
      placeholder={searchTitle}
      value={search}
      onChange={(e) => setSearch(e.target.value)}
      aria-label={t('sidebar.search')}
      autoFocus
      onKeyDown={(e) => {
        if (e.key === 'Escape') closeSearch();
      }}
    />
  );

  const hideButton = onHide && (
    <button className={`${inTitlebar ? 'icon-btn' : 'round-btn'} sidebar-hide`} aria-label={t('sidebar.hide')} title={t('sidebar.hideKey', SIDEBAR_SHORTCUT)} onClick={onHide}>
      <IconSidebar size={16} />
    </button>
  );

  const stewardModel =
    stewardMode && steward
      ? buildStewardSidebarModel({
          goals: steward.goals,
          boardModel: steward.boardModel,
          attention: steward.attention,
          ledger: steward.ledger,
          bridgeSnap: steward.bridgeSnap,
          surfaceLoading: steward.surfaceLoading,
          surfaceLoaded: steward.surfaceLoaded,
          surfaceError: steward.surfaceError,
          coreFailure: steward.coreFailure,
          corePending: steward.corePending,
          query,
          dispatchFilter: stewardDispatchFilter,
          activeGoalId: steward.activeGoalId ?? null,
          activeNeedId: steward.activeNeedId ?? null,
          activeDispatchId: steward.activeDispatchId ?? null,
          goalsExpanded: stewardGoalsExpanded,
        })
      : null;
  const showStewardFooter = Boolean(stewardMode && stewardModel && steward);
  const stewardTabWaiting = steward
    ? steward.boardModel.counts.needsYouCount > 0
      || (Boolean(steward.surfaceLoading && !steward.surfaceLoaded) && needsYouGoals.size > 0)
    : needsYouGoals.size > 0;
  const brandLoopState: LoopCycleState = (() => {
    const all = merged ? merged.flatMap((m) => m.threads) : threads;
    for (const th of all) {
      if (!isLoopxRow(th)) continue;
      if (th.status === 'running') return 'running';
      const children = teamOf(th);
      if (children?.some((c) => c.status === 'running')) return 'running';
    }
    return 'idle';
  })();

  return (
    <div className={`sidebar-inner${compact ? ' compact' : ''}`}>
      {/* In the window's title bar, as in Codex: beside the system's buttons only the list's own
          toggle; the rest of the strip drags the window, and the name and its buttons sit below. */}
      {inTitlebar && <div className="sidebar-titlebar">{hideButton}</div>}
      <div className="sidebar-top">
        {searching ? (
          <label className="sidebar-search-box">
            <IconSearch size={compact ? 18 : 15} />
            {searchInput}
            <button type="button" className="search-close" aria-label={t('sidebar.closeSearch')} onClick={closeSearch}>
              <IconClose size={compact ? 16 : 14} />
            </button>
          </label>
        ) : (
          <>
            <span className="brand">
              <span className="brand-orbital" aria-hidden="true"><LoopCycleIcon state={brandLoopState} size={18} /></span>
              <span>{t('app.name')}</span>
            </span>
            <span className="sidebar-top-actions">
              {/* The bell switches the list between the time order (the default) and the folders,
                  and its dot says something waits on the person. The same bell in both orders. */}
              {!down && !byGoal && !stewardMode && (
                <button
                  type="button"
                  className={`round-btn activity-btn${byActivity ? ' on' : ''}`}
                  data-testid="sidebar-order-btn"
                  aria-label={byActivity ? t('sidebar.byProject') : t('sidebar.byActivity')}
                  aria-pressed={byActivity}
                  title={
                    byActivity
                      ? (waitingOnYou > 0 ? t('sidebar.byProjectUrgent', waitingOnYou) : t('sidebar.byProjectHint'))
                      : (waitingOnYou > 0 ? t('sidebar.byActivityUrgent', waitingOnYou) : wanted > 0 ? t('sidebar.byActivityCount', wanted) : t('sidebar.byActivityHint'))
                  }
                  onClick={toggleActivity}
                >
                  <IconBell size={compact ? 19 : 16} />
                  {waitingOnYou > 0 && <span className="bell-dot" aria-hidden="true" />}
                </button>
              )}
              <button className="round-btn" aria-label={t('sidebar.search')} title={searchTitle} onClick={() => setSearching(true)}>
                <IconSearch size={compact ? 19 : 15} />
              </button>
              {!down && (
                <button
                  type="button"
                  className={`round-btn sidebar-new-btn${newMenu !== null || mainDraftActive ? ' on' : ''}`}
                  data-testid="sidebar-new-btn"
                  aria-label={t('sidebar.new')}
                  title={onNewMain ? t('sidebar.newHint') : t('sidebar.newThread')}
                  aria-haspopup={onNewMain ? 'menu' : undefined}
                  aria-expanded={onNewMain ? newMenu !== null : undefined}
                  onMouseDown={(e) => {
                    if (newMenu !== null) e.stopPropagation();
                  }}
                  onClick={(e) => {
                    if (!onNewMain) {
                      chooseKindFilter('ordinary');
                      onNew();
                      return;
                    }
                    if (newMenu !== null) {
                      setNewMenu(null);
                      return;
                    }
                    const rect = e.currentTarget.getBoundingClientRect();
                    setNewMenu([rect.right, rect.bottom + 6]);
                  }}
                >
                  <IconEdit size={compact ? 19 : 15} />
                </button>
              )}
              {!inTitlebar && hideButton}
            </span>
            {newMenu && onNewMain && (
              <Menu
                label={t('sidebar.new')}
                x={newMenu[0]}
                y={newMenu[1]}
                corner="top-right"
                items={[
                  { id: 'new-loop', label: t('sidebar.newMain'), icon: LooMark, onSelect: () => { chooseKindFilter('main'); onNewMain(); } },
                  { id: 'new-thread', label: t('sidebar.newThread'), icon: IconEdit, onSelect: () => { chooseKindFilter('ordinary'); onNew(); } },
                ]}
                onClose={() => setNewMenu(null)}
              />
            )}
          </>
        )}
      </div>

      {notice}
      <div ref={scrollRef} className="sidebar-scroll">
        {onHost && !search.trim() && <HostSwitcher hosts={hosts} current={hostId} onPick={onHost} all={Boolean(mergedModel)} onAll={onAll} />}
        {down && <p className="group-empty top">{t('sidebar.hostDown')}</p>}
        {!down && !search.trim() && (
          <div className="sidebar-surface-controls">
            <div className={`sidebar-segment${onOpenSteward ? ' sidebar-segment-3' : ''}`} role="group" aria-label={t('sidebar.kindFilter.label')} data-testid="sidebar-segment">
              <button
                type="button"
                className={`sidebar-seg-btn${!stewardActive && effectiveKind === 'main' ? ' active' : ''}`}
                data-testid="sidebar-seg-loop"
                aria-pressed={!stewardActive && effectiveKind === 'main'}
                onClick={() => selectTab('main')}
              >
                <span>{t('sidebar.modeLoop')}</span>
              </button>
              <button
                type="button"
                className={`sidebar-seg-btn${!stewardActive && effectiveKind === 'ordinary' ? ' active' : ''}`}
                data-testid="sidebar-seg-chat"
                aria-pressed={!stewardActive && effectiveKind === 'ordinary'}
                onClick={() => selectTab('ordinary')}
              >
                <span>{t('sidebar.modeChat')}</span>
              </button>
              {onOpenSteward && (
                <button
                  type="button"
                  className={`sidebar-seg-btn${stewardActive ? ' active' : ''}`}
                  data-testid="sidebar-seg-steward"
                  aria-pressed={Boolean(stewardActive)}
                  title={t('sidebar.steward')}
                  onClick={onOpenSteward}
                >
                  {stewardTabWaiting && <span className="sidebar-ws-dot is-waiting" aria-hidden="true" />}
                  <span>{t('sidebar.modeSteward')}</span>
                </button>
              )}
            </div>
            {showGoalsEntry && directory && (
              <div className="loop-goals-nav-wrap">
                <button
                  type="button"
                  className={`loop-goals-nav${goalsEntryActive ? ' active' : ''}`}
                  data-testid="sidebar-goals-entry"
                  aria-current={goalsEntryActive ? 'page' : undefined}
                  aria-label={
                    directory.pending
                      ? t('loopx.goalsPage.entryAriaLoading')
                      : directory.failure && goalsEntryTotal === 0
                        ? t('loopx.goalsPage.entryAriaFailed')
                        : t('loopx.goalsPage.entryAria', goalsEntryTotal, goalsEntryNeeds)
                  }
                  onClick={() => (directory.openPage ? directory.openPage() : directory.goals[0] && directory.open(directory.goals[0].goalId))}
                >
                  <span className="loop-goals-nav-ico" aria-hidden="true">
                    <LooMark size={14} />
                  </span>
                  <span className="loop-goals-nav-label">{t('loopx.goalsPage.title')}</span>
                  <span className="loop-goals-nav-trail">
                    {goalsEntryNeeds > 0 && (
                      <span
                        className="loop-goals-nav-needs"
                        title={t('loopx.goalsPage.needsYouBadge', goalsEntryNeeds)}
                      >
                        <span className="loop-goals-nav-dot" aria-hidden="true" />
                        <span>{goalsEntryNeeds}</span>
                      </span>
                    )}
                    {directory.pending && goalsEntryTotal === 0 ? (
                      <span className="loop-goals-nav-count" aria-hidden="true">…</span>
                    ) : directory.failure && goalsEntryTotal === 0 ? (
                      <span className="loop-goals-nav-err" title={directory.failure} aria-hidden="true">!</span>
                    ) : (
                      <span className="loop-goals-nav-count">{goalsEntryTotal}</span>
                    )}
                    <span className="loop-goals-nav-chevron" aria-hidden="true">
                      <IconChevron size={12} />
                    </span>
                  </span>
                </button>
              </div>
            )}
            {showWsChips && (
              <div className="sidebar-ws-block" data-no-list-swipe="true" role="group" aria-label={t('sidebar.workspaces')}>
                <div className="sidebar-ws-strip" data-testid="sidebar-ws-strip">
                  <div className="sidebar-ws-track">
                    <button
                      type="button"
                      className={`sidebar-ws-chip is-pinned${activeWsFilter === null ? ' active' : ''}`}
                      data-testid="sidebar-ws-all"
                      aria-pressed={activeWsFilter === null}
                      onClick={() => setWorkspaceFilter(null)}
                    >
                      {t('sidebar.workspacesAll')}
                    </button>
                    {wsLayout.visible.map((ws) => (
                      <button
                        key={ws.key}
                        type="button"
                        className={`sidebar-ws-chip${activeWsFilter === ws.key ? ' active' : ''}`}
                        aria-pressed={activeWsFilter === ws.key}
                        title={ws.label}
                        onClick={() => setWorkspaceFilter(activeWsFilter === ws.key ? null : ws.key)}
                      >
                        {ws.waiting && <span className="sidebar-ws-dot is-waiting" aria-hidden="true" />}
                        {!ws.waiting && ws.running && <span className="sidebar-ws-dot is-running" aria-hidden="true" />}
                        <span className="sidebar-ws-chip-label">{ws.label}</span>
                      </button>
                    ))}
                  </div>
                  {wsLayout.hasMore && (
                    <button
                      type="button"
                      className={`sidebar-ws-chip sidebar-ws-more${(compact ? wsSheetOpen : wsMenu !== null) ? ' on' : ''}`}
                      data-testid="sidebar-ws-more"
                      aria-haspopup={compact ? 'dialog' : 'menu'}
                      aria-expanded={compact ? wsSheetOpen : wsMenu !== null}
                      aria-label={wsLayout.moreCount > 0 ? t('sidebar.workspacesMore', wsLayout.moreCount) : t('sidebar.workspacesSecondary', wsLayout.secondary.length)}
                      title={wsLayout.moreCount > 0 ? t('sidebar.workspacesMore', wsLayout.moreCount) : t('sidebar.workspacesSecondary', wsLayout.secondary.length)}
                      onMouseDown={(e) => { if (!compact && wsMenu !== null) e.stopPropagation(); }}
                      onClick={(e) => {
                        if (compact) {
                          setWsSecOpen(wsLayout.secondary.some((c) => c.key === activeWsFilter));
                          setWsSheetOpen(true);
                          return;
                        }
                        if (wsMenu !== null) { setWsMenu(null); return; }
                        const rect = e.currentTarget.getBoundingClientRect();
                        setWsMenu([Math.max(8, rect.right - 200), rect.bottom + 6]);
                      }}
                    >
                      {wsLayout.moreCount > 0 && <span>+{wsLayout.moreCount}</span>}
                      <IconChevron size={12} open={compact ? wsSheetOpen : wsMenu !== null} />
                    </button>
                  )}
                </div>
                {!compact && wsMenu && (
                  <Menu
                    label={t('sidebar.workspaces')}
                    x={wsMenu[0]}
                    y={wsMenu[1]}
                    dense
                    items={[
                      ...wsLayout.hiddenPrimary.map((c) => ({
                        id: c.key,
                        label: c.label,
                        checked: activeWsFilter === c.key,
                        onSelect: () => setWorkspaceFilter(activeWsFilter === c.key ? null : c.key),
                      })),
                      ...(wsLayout.hiddenPrimary.length > 0 && wsLayout.secondary.length > 0 ? ['separator' as const] : []),
                      ...(wsLayout.secondary.length > 0 ? [{
                        id: 'secondary-workspaces',
                        label: t('sidebar.workspacesSecondary', wsLayout.secondary.length),
                        submenu: wsLayout.secondary.map((c) => ({
                          id: c.key,
                          label: c.label,
                          checked: activeWsFilter === c.key,
                          onSelect: () => setWorkspaceFilter(activeWsFilter === c.key ? null : c.key),
                        })),
                      }] : []),
                    ]}
                    onClose={() => setWsMenu(null)}
                  />
                )}
                {compact && wsSheetOpen && typeof document !== 'undefined' && createPortal(
                  <div className="sidebar-ws-sheet-layer" data-testid="sidebar-ws-sheet-backdrop">
                    <DialogSurface className="sidebar-ws-sheet" labelledBy={wsSheetTitleId} onClose={() => setWsSheetOpen(false)}>
                      <div className="sidebar-ws-sheet-handle" aria-hidden="true" />
                      <div className="sidebar-ws-sheet-head">
                        <span id={wsSheetTitleId} className="sidebar-ws-sheet-title">{t('sidebar.workspaces')}</span>
                        <button type="button" className="round-btn" aria-label={t('common.close')} onClick={() => setWsSheetOpen(false)}>
                          <IconClose size={16} />
                        </button>
                      </div>
                      <div className="sidebar-ws-sheet-list" data-testid="sidebar-ws-sheet">
                        <button type="button" className={`sidebar-ws-sheet-row${activeWsFilter === null ? ' active' : ''}`} onClick={() => { setWorkspaceFilter(null); setWsSheetOpen(false); }}>
                          <span className="sidebar-ws-sheet-name">{t('sidebar.workspacesAll')}</span>
                          <span className="sidebar-ws-sheet-trail">{activeWsFilter === null && <IconCheck size={15} />}</span>
                        </button>
                        {wsLayout.primary.map((c) => (
                          <button key={c.key} type="button" className={`sidebar-ws-sheet-row${activeWsFilter === c.key ? ' active' : ''}`} onClick={() => { setWorkspaceFilter(activeWsFilter === c.key ? null : c.key); setWsSheetOpen(false); }}>
                            {c.waiting && <span className="sidebar-ws-dot is-waiting" aria-hidden="true" />}
                            {!c.waiting && c.running && <span className="sidebar-ws-dot is-running" aria-hidden="true" />}
                            <span className="sidebar-ws-sheet-name">{c.label}</span>
                            <span className="sidebar-ws-sheet-trail">
                              <span className="sidebar-ws-sheet-count">{c.count}</span>
                              {activeWsFilter === c.key && <IconCheck size={15} />}
                            </span>
                          </button>
                        ))}
                        {wsLayout.secondary.length > 0 && (
                          <>
                            <button type="button" className="sidebar-ws-sheet-toggle" data-testid="sidebar-ws-secondary-toggle" aria-expanded={wsSecOpen} onClick={() => setWsSecOpen((v) => !v)}>
                              <span>{t('sidebar.workspacesSecondary', wsLayout.secondary.length)}</span>
                              <IconChevron size={13} open={wsSecOpen} />
                            </button>
                            {wsSecOpen && wsLayout.secondary.map((c) => (
                              <button key={c.key} type="button" className={`sidebar-ws-sheet-row is-secondary${activeWsFilter === c.key ? ' active' : ''}`} onClick={() => { setWorkspaceFilter(activeWsFilter === c.key ? null : c.key); setWsSheetOpen(false); }}>
                                <span className="sidebar-ws-sheet-name">{c.label}</span>
                                <span className="sidebar-ws-sheet-trail">
                                  <span className="sidebar-ws-sheet-count">{c.count}</span>
                                  {activeWsFilter === c.key && <IconCheck size={15} />}
                                </span>
                              </button>
                            ))}
                          </>
                        )}
                      </div>
                    </DialogSurface>
                  </div>,
                  document.body,
                )}
              </div>
            )}
          </div>
        )}
        {stewardMode && stewardModel && steward ? (
          <StewardSidebar
            model={stewardModel}
            dispatchFilter={stewardDispatchFilter}
            onDispatchFilterChange={setStewardDispatchFilter}
            goalsExpanded={stewardGoalsExpanded}
            onToggleGoalsExpanded={() => setStewardGoalsExpanded((prev) => !prev)}
            onOpenGlobalSteward={steward.onOpenGlobalSteward}
            onOpenGoalSteward={steward.onOpenGoalSteward}
            onSelectNeed={steward.onSelectNeed}
            onSelectDispatch={steward.onSelectDispatch}
            onOpenReviewLane={steward.onOpenReviewLane}
            onRetryCore={steward.onRetryCore}
            onRetrySurface={steward.onRetrySurface}
          />
        ) : (
        <>
        {searchedCoreGoals.length > 0 && directory && (
          <nav aria-label={t('loopx.goalsPage.title')} className="thread-groups">
            <div className="group-label">{t('loopx.goalsPage.title')}</div>
            {searchedCoreGoals.map(goal => (
              <div
                key={goal.goalId}
                className={`thread-row${directory.selectedGoalId === goal.goalId ? ' active' : ''}`}
              >
                <button
                  type="button"
                  className="thread-item sidebar-core-goal-row"
                  data-core-goal={goal.goalId}
                  aria-current={directory.selectedGoalId === goal.goalId ? 'page' : undefined}
                  title={goal.title || goal.goalId}
                  onClick={() => directory.open(goal.goalId)}
                >
                  <span className="thread-text">
                    <span className="thread-head">
                      <span className="thread-row-loop is-idle" aria-hidden="true"><LooMark size={10} /></span>
                      <span className="thread-title">{goal.title || goal.goalId}</span>
                    </span>
                  </span>
                </button>
              </div>
            ))}
          </nav>
        )}
        {showGoalsEntry && directory?.failure && goalsEntryTotal === 0 && (
          <p className="group-empty external-error" role="alert">
            {directory.failure}{' '}
            <button type="button" className="ghost" onClick={directory.retry}>{t('common.retry')}</button>
          </p>
        )}
        {!down && groups}
        {/* Reading the machine's sessions, or importing one, went wrong: said here, where the rows
            are, with a way to try again. Cleared by the next attempt. */}
        {!down && !mergedModel && externalError && (
          <p className="group-empty external-error" role="alert">
            {externalError.message}
            {externalError.retry && (
              <>
                {' '}
                <button type="button" className="text-btn" onClick={externalError.retry}>
                  {t('common.retry')}
                </button>
              </>
            )}
          </p>
        )}
        {/* The machine may hold far more sessions than this: shown a page at a time, more on ask. */}
        {!down && !mergedModel && moreExternal && onLoadMoreExternal && !search.trim() && (
          <button type="button" className="sidebar-more-sessions" onClick={onLoadMoreExternal}>
            {t('sidebar.moreExternal')}
          </button>
        )}
        {!down && onSearch && query.length >= SEARCH_MIN && (
          <section className="search-hits" aria-label={t('sidebar.inConversations')}>
            <div className="search-hits-head">{t('sidebar.inConversations')}</div>
            {found?.for !== query ? (
              <p className="group-empty">{t('sidebar.searching')}</p>
            ) : found.hits.length === 0 ? (
              <p className="group-empty">{t('sidebar.notFound')}</p>
            ) : (
              found.hits.map((hit) => (
                <button type="button" className={`search-hit${hit.threadId === selectedId ? ' active' : ''}`} key={`${hit.threadId}:${hit.turnId}:${hit.role}`} onClick={() => onOpenHit?.(hit)}>
                  <span className="search-hit-top">
                    <span className="thread-title">{hit.title}</span>
                    {hit.archived && <span className="search-hit-tag">{t('activity.archived')}</span>}
                    <time dateTime={hit.ts}>{clockLabel(hit.ts)}</time>
                  </span>
                  <span className="search-hit-text">
                    <span className="search-hit-who">{hit.role === 'user' ? t('sidebar.me') : t('sidebar.reply')}</span>
                    {markTerms(hit.snippet, query).map((part, i) => (part.hit ? <mark key={i}>{part.text}</mark> : part.text))}
                  </span>
                </button>
              ))
            )}
          </section>
        )}
        </>
        )}
      </div>

      <div className={`sidebar-float${showStewardFooter ? ' has-steward-footer' : ''}`}>
        {showStewardFooter && stewardModel && steward && (
          <StewardSidebarFooter
            model={stewardModel}
            onOpenMonitors={steward.onOpenMonitors}
            onOpenLarkBridge={steward.onOpenLarkBridge}
            onPeekTarget={steward.onPeekTarget}
          />
        )}
        {/* Standing business that must not scroll away with the sessions: the login-link notice.
            It sits above the buttons, on the float's own fade. */}
        {footerNotice}
        {legendOpen && (
          <div
            ref={legendRef}
            className="sidebar-legend-popover"
            data-testid="sidebar-legend-popover"
            role="dialog"
            aria-labelledby={legendTitleId}
          >
            <div className="sidebar-legend-head">
              <strong id={legendTitleId}>{t('sidebar.sessionLegend.title')}</strong>
              <button
                type="button"
                ref={legendCloseRef}
                className="sidebar-legend-close"
                aria-label={t('common.close')}
                onClick={closeLegend}
              >
                <IconClose size={13} />
              </button>
            </div>
            {selectedSession.current && (
              <div className="sidebar-legend-selected" data-testid="sidebar-legend-selected">
                <span className="sidebar-legend-section">{t('sidebar.sessionLegend.selectedLabel')}</span>
                <div className="sidebar-legend-row">
                  <SessionModeGlyph mode={selectedSession.current.mode} stateTone={selectedSession.current.stateTone} />
                  <span className="sidebar-legend-selected-text">
                    <strong>{selectedSession.current.title}</strong>
                    <span>{selectedSession.current.summary}</span>
                  </span>
                </div>
              </div>
            )}
            <div className="sidebar-legend-group">
              <span className="sidebar-legend-section">{t('sidebar.sessionLegend.modes')}</span>
              <div className="sidebar-legend-row">
                <SessionModeGlyph mode="managed" stateTone="idle" />
                <span>{t('sidebar.sessionLegend.managedDesc')}</span>
              </div>
              <div className="sidebar-legend-row">
                <SessionModeGlyph mode="attached" stateTone="idle" />
                <span>{t('sidebar.sessionLegend.attachedDesc')}</span>
              </div>
              <div className="sidebar-legend-row">
                <SessionModeGlyph mode="ordinary" stateTone="idle" />
                <span>{t('sidebar.sessionLegend.ordinaryDesc')}</span>
              </div>
            </div>
            <div className="sidebar-legend-group">
              <span className="sidebar-legend-section">{t('sidebar.sessionLegend.states')}</span>
              <div className="sidebar-legend-row">
                <SessionModeGlyph mode="ordinary" stateTone="running" />
                <span>{t('sidebar.sessionLegend.runningDesc')}</span>
              </div>
              <div className="sidebar-legend-row">
                <SessionModeGlyph mode="managed" stateTone="autocontinue" />
                <span>{t('sidebar.sessionLegend.autoDesc')}</span>
              </div>
              <div className="sidebar-legend-row">
                <SessionModeGlyph mode="ordinary" stateTone="idle" />
                <span>{t('sidebar.sessionLegend.idleDesc')}</span>
              </div>
            </div>
          </div>
        )}
        <div className="sidebar-float-row">
          <span className="sidebar-float-leading">
            <button
              type="button"
              className="round-btn sidebar-foot-btn"
              data-testid="sidebar-settings-btn"
              aria-label={t('sidebar.settings')}
              title={t('sidebar.settings')}
              onClick={(e) => {
                const rect = e.currentTarget.getBoundingClientRect();
                onOpenSettings(rect.left, rect.top - 8);
              }}
            >
              <IconSettings size={compact ? 19 : 16} />
            </button>
            <button
              ref={legendBtnRef}
              type="button"
              className={`round-btn sidebar-foot-btn${legendOpen ? ' on' : ''}`}
              data-testid="sidebar-legend-btn"
              aria-label={t('sidebar.sessionLegend.button')}
              title={t('sidebar.sessionLegend.button')}
              aria-haspopup="dialog"
              aria-expanded={legendOpen}
              onClick={() => setLegendOpen((open) => !open)}
            >
              <IconInfo size={compact ? 18 : 15} />
            </button>
          </span>
          {(() => {
            const extraNavItems = [
              ...(onOpenSteward ? [{ id: 'steward', label: t('sidebar.steward'), icon: IconSparkle, onSelect: onOpenSteward }] : []),
              ...extensionNav.map((nav) => ({
                id: nav.key,
                label: nav.label,
                icon: (p: { size?: number }) => <HostIcon name={nav.icon} size={p.size ?? 15} />,
                onSelect: nav.onOpen,
              })),
              ...pagesShown.map((page) => ({ id: page.key, label: page.label, icon: page.icon, onSelect: page.onOpen })),
              ...pagesHidden.map((page) => ({ id: page.key, label: page.label, icon: page.icon, onSelect: page.onOpen })),
              ...(showEmptySections && model.sections.length === 0
                ? [{ id: 'new-section', label: t('sidebar.newSection'), icon: IconPlus, onSelect: onNewSection }]
                : []),
            ];
            if (extraNavItems.length === 0) return null;
            return (
              <>
                <button
                  type="button"
                  className={`round-btn sidebar-foot-btn${stewardActive ? ' on' : ''}`}
                  data-testid="sidebar-more-btn"
                  aria-label={t('sidebar.morePages')}
                  title={t('sidebar.morePages')}
                  aria-haspopup="menu"
                  aria-expanded={pagesMenu !== null}
                  onClick={(e) => {
                    const rect = e.currentTarget.getBoundingClientRect();
                    setPagesMenu([rect.left, rect.top - 8]);
                  }}
                >
                  <IconMore size={compact ? 18 : 16} />
                </button>
                {pagesMenu && (
                  <Menu
                    label={t('sidebar.morePages')}
                    x={pagesMenu[0]}
                    y={pagesMenu[1]}
                    items={extraNavItems}
                    onClose={() => setPagesMenu(null)}
                  />
                )}
              </>
            );
          })()}
        </div>
      </div>
    </div>
  );
}
