import brandIconLight from '../assets/loo-icon-paper.svg';
import brandIconDark from '../assets/loo-icon-dark.svg';
import { Fragment, useEffect, useLayoutEffect, useRef, useState, type MouseEvent, type ReactNode } from 'react';

const EMPTY_SET: Set<string> = new Set();
import type { ExternalSession, HostInfo, SearchHit, Section, Thread } from '../api';
import type { AgentMarkInfo } from '../thread-cache';
import { clockLabel } from '../timeline';
import { useInTitlebar, useLongPress, useStoredFlag, useStoredSet } from '../hooks';
import { attentionCount, threadMark, waitingLabel, type ThreadMark } from '../notices';
import { folderName } from '../paths';
import { buildActivity, buildMerged, buildSidebar, externalThreadRow, filterThreadsByKind, isLoopxRow, locateThreadInSidebar, markTerms, navOverflow, partitionSidebarStatusGroups, projectDir, SEARCH_MIN, snoozed, snoozeTimeLabel, taggedAgents, withExternalSessions, type ForkSubchatItem, type HostSource, type SidebarKindFilter } from '../sidebar';
import { timeAgo } from '../sessions';
import { deliveredPreview } from '../timeline';
import { HostSwitcher } from './Hosts';
import { Menu } from './Menu';
import type { HostIconName } from '@calli/extension-api';
import { HostIcon } from '../extensions/ui';
import { AgentMark, IconAgents, IconBell, IconCheck, IconChevron, IconCrab, IconClock, IconClose, IconDesktop, IconEdit, IconFilter, IconFork, IconHandover, IconFolder, IconList, IconMore, IconPin, IconPlus, IconSearch, IconSettings, IconSidebar, IconSideChat, IconSparkle, IconServer, LooMark } from './icons';
import { t } from '../i18n';
import './fork-subchat.css';

export { folderName } from '../paths';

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
  /** Starts a new thread with a directory or section pre-filled, from a group's "+". */
  onNewIn: (opts: { cwd?: string; sectionId?: string; scratch?: boolean }) => void;
  onThreadMenu: (thread: Thread, x: number, y: number) => void;
  onSectionMenu: (section: Section, x: number, y: number) => void;
  onNewSection: () => void;
  onOpenSteward?: () => void;
  stewardActive?: boolean;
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
function GroupAdd({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button className="group-add" aria-label={label} title={label} onClick={(e) => {
      e.stopPropagation();
      onClick();
    }}>
      <IconPlus size={14} />
    </button>
  );
}

/** The key that shows and hides the list, as Codex has it. */
export const SIDEBAR_SHORTCUT = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform) ? '⇧⌘S' : 'Ctrl+Shift+S';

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
  onNewIn,
  onThreadMenu,
  onSectionMenu,
  onNewSection,
  onOpenSteward,
  stewardActive = false,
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
  const [search, setSearch] = useState('');
  // What was said, looked up a moment after the typing stops. `for` is the search the hits answer.
  const [found, setFound] = useState<{ for: string; hits: SearchHit[] } | null>(null);
  const query = search.trim();
  useEffect(() => {
    if (!onSearch || query.length < SEARCH_MIN) { setFound(null); return; }
    let stale = false;
    const timer = setTimeout(() => {
      onSearch(query).then((hits) => { if (!stale) setFound({ for: query, hits }); }).catch(() => { if (!stale) setFound({ for: query, hits: [] }); });
    }, 220);
    return () => { stale = true; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query]);
  // A team is open on its own while a member works or waits, or is the one on screen; a click overrides that.
  const [teamOpen, setTeamOpen] = useState<Map<string, boolean>>(new Map());
  // The search field is put away behind a button until it is asked for.
  const [searching, setSearching] = useState(false);
  // Where the nav's "more" pages menu opened from; null when closed.
  const [pagesMenu, setPagesMenu] = useState<[number, number] | null>(null);
  // Where the unified top-bar "New" menu opened from; null when closed.
  const [newMenu, setNewMenu] = useState<[number, number] | null>(null);
  const closeSearch = () => {
    setSearch('');
    setSearching(false);
  };
  // A long press on a row is the phone's right click.
  const longPress = useLongPress<Thread>(onThreadMenu);
  const inTitlebar = useInTitlebar() && !compact;
  const [collapsed, toggle] = useStoredSet(`${storagePrefix}.collapsed`);
  // The other way to read the list: by what is going on, not by where a thread is filed. Like Codex's activity view.
  const [byActivity, setByActivity] = useStoredFlag(`${storagePrefix}.activity`);
  // Finished work folds away closed on arrival — it is storage, not news — the count still saying
  // how much is in there, and the choice sticking per device. Like T3's Settled shelf.
  const [doneOpen, setDoneOpen] = useStoredFlag(`${storagePrefix}.doneOpen`);
  const [kindFilter, setKindFilter] = useState<SidebarKindFilter>(() => {
    try {
      const saved = localStorage.getItem(`${storagePrefix}.kindFilter`);
      return saved === 'main' || saved === 'ordinary' ? saved : 'all';
    } catch {
      return 'all';
    }
  });
  const [filterOpen, setFilterOpen] = useState(false);
  const filterBtnRef = useRef<HTMLButtonElement>(null);
  const chooseKindFilter = (next: SidebarKindFilter) => {
    setKindFilter(next);
    if (next === 'all') setFilterOpen(false);
    try { localStorage.setItem(`${storagePrefix}.kindFilter`, next); } catch { /* ignore storage errors */ }
  };
  useEffect(() => {
    if (!filterOpen || newMenu !== null || pagesMenu !== null || typeof window === 'undefined') return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented) return;
      if (typeof document !== 'undefined' && document.querySelector('.menu-float, [role="dialog"][aria-modal="true"], .pop-panel:not(.overview-dock)')) return;
      e.stopPropagation();
      setFilterOpen(false);
      filterBtnRef.current?.focus({ preventScroll: true });
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [filterOpen, newMenu, pagesMenu]);
  const scrollRef = useRef<HTMLDivElement>(null);
  const pendingRevealRef = useRef<string | null>(null);
  const doneFoldOpen = () => Boolean(search.trim()) || doneOpen;
  // This machine's sessions that are not threads yet mix into the list by their time; every
  // machine's own list (the merged view) shows threads only.
  const everyRow = merged ? threads : withExternalSessions(threads, external);
  const displayedKindRows = merged
    ? merged.flatMap((source) => {
        const ids = new Set(source.threads.map((item) => item.id));
        return source.threads.filter(
          (item) => !item.coordination || item.coordination.rootId === item.id || !ids.has(item.coordination.rootId),
        );
      })
    : everyRow;
  const kindCounts = {
    all: displayedKindRows.length,
    main: displayedKindRows.filter(isLoopxRow).length,
    ordinary: displayedKindRows.filter((thread) => !isLoopxRow(thread)).length,
  };
  const withExternal = filterThreadsByKind(everyRow, kindFilter);
  const filteredMerged = merged
    ? merged.map((source) => ({ ...source, threads: filterThreadsByKind(source.threads, kindFilter) }))
    : null;
  const mergedModel = filteredMerged ? buildMerged(filteredMerged, search, new Date(), selectedId) : null;
  const activity = byActivity && !mergedModel ? buildActivity(withExternal, search, new Date(), selectedId) : null;
  const statusPartition = !mergedModel && !activity && !search.trim()
    ? partitionSidebarStatusGroups(withExternal, { selectedId, needsYouGoals, dispatchedChildren, members })
    : null;
  const model = buildSidebar(statusPartition ? statusPartition.rest : withExternal, sections, search);
  const totalVisibleInDefault = model.count + (statusPartition ? statusPartition.need.length + statusPartition.working.length : 0);
  // Out of their project groups, rows say where they are and what was asked last.
  const flat = byActivity || Boolean(mergedModel);
  // The machine on screen being down hides its list, unless every machine is listed.
  const down = hostDown && !mergedModel;
  const wanted = attentionCount(threads, selectedId);
  const waitingDispatched = dispatchedChildren
    ? [...dispatchedChildren.values()].flat().filter((thread) => thread.waiting).length
    : 0;
  // The bell's red dot is for what waits on the person: a session asking, a Goal needing a decision. Unread results only count in the title.
  const waitingOnYou = threads.filter((thread) => thread.waiting).length + waitingDispatched + needsYouGoals.size;
  // While searching, everything is expanded so matches are never hidden inside a closed group.
  const isOpen = (key: string) => Boolean(search.trim()) || !collapsed.has(key);

  // Leaving activity view reveals the currently viewed thread in its project/section group, like Codex.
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
    if (!targetId || byActivity) return;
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

  /**
   * The row's second line, the same grey small type for every conversation: where it came from and
   * when, and for a LoopX Goal conversation the Goal first (struck through once the Goal is gone).
   */
  const subLine = (thread: Thread) => {
    const info = thread.external ? thread.external.loopx : thread.loopxInfo;
    const origin = thread.external ? thread.external.origin : thread.origin;
    const agent = agentById.get(thread.agent)?.label ?? thread.agent;
    const source = origin === 'app' ? t('sessions.sourceApp', agent) : origin === 'cli' ? t('sessions.sourceCli', agent) : agent;
    const when = timeAgo(thread.updatedAt, Date.now());
    const showGoalTitle = Boolean(info && (info.missing || info.goalTitle.trim() !== thread.title.trim()));
    return (
      <span className="thread-sub">
        {info && <>
          <span className="thread-sub-crab" aria-hidden="true"><IconCrab size={11} /></span>
          {showGoalTitle && <>
            <span className={`thread-sub-goal${info.missing ? ' gone' : ''}`} title={info.missing ? t('sidebar.loopxDeleted') : info.goalTitle}>{info.goalTitle}</span>
            <span className="thread-sub-sep" aria-hidden="true">·</span>
          </>}
        </>}
        <span className="thread-sub-source">{source}</span>
        {when && <><span className="thread-sub-sep" aria-hidden="true">·</span><span className="thread-sub-time">{when}</span></>}
      </span>
    );
  };

  /**
   * `on`: in the merged list, the other machine the thread is on (named on the row), and how to open
   * it there. The host routes menu actions to that same machine.
   */
  const row = (thread: Thread, title = thread.title, preview = thread.preview, on?: Elsewhere) => {
    const open = on?.open;
    const mark = threadMark(thread, thread.id === selectedId, hasDraft(thread.id, on ? (on.hostId ?? null) : hostId));
    const offline = on?.offline ?? (!on && hostDown ? t('sidebar.hostDown') : undefined);
    // A row of another machine is marked by that machine's agents, not by the ones on screen.
    const theirs = on && on.agents !== undefined;
    const known = theirs ? on.agents !== null : agents !== null;
    const byId = theirs ? on.agents ?? new Map<string, AgentMarkInfo>() : agentById;
    const tags = theirs ? taggedAgents([...byId.values()]) : tagged;
    const agent = byId.get(thread.agent);
    const hint = [agent && tags.has(agent.id) ? agent.label : null, thread.worktree ? t('sidebar.inWorktree', thread.worktree.branch) : null, thread.forkedFrom ? t('sidebar.fork') : null, thread.schedule ? t('sidebar.scheduleRun', thread.schedule.name) : null].filter(Boolean).join(' · ');
    // Filed by project, the list is for scanning: a title per row, as in Codex. The latest ask
    // shows where it helps finding something, by activity and in a search. A thread that needs a
    // hand says so in every view; one told to come back later says when.
    const detail = flat || query ? preview : null;
    const back = snoozed(thread);
    const note = mark === 'waiting' ? waitingLabel(thread) : mark === 'error' ? t('sidebar.failed') : back ? t('sidebar.snoozedNote', snoozeTimeLabel(back)) : null;
    return (
    <div
      key={thread.id}
      data-thread-id={thread.id}
      className={`thread-row${thread.id === selectedId ? ' active' : ''}${mark === 'unread' || mark === 'waiting' ? ' attention' : ''}`}
      onContextMenu={(e) => {
        e.preventDefault();
        onThreadMenu(thread, e.clientX, e.clientY);
      }}
      {...longPress(thread)}
    >
      {/* Two accounts of one agent share a mark; which one runs the thread shows on hover and in the
          open thread's top bar, not as text on every row. */}
      <button className="thread-item" onClick={() => (open ? open() : onSelect(thread.id))} title={[on?.label && open ? t('sidebar.merged.openOn', on.label) : null, hint].filter(Boolean).join(' · ') || undefined}>
        <span className="thread-text">
          <span className="thread-head">
            <span className="thread-title">{title}</span>
            {/* Beside the title, so the row stays one line like the rest. The class follows the note's own kind, not the row's dot. */}
            {note && <span className={`thread-note ${mark === 'waiting' || mark === 'error' ? mark : 'snoozed'}`}>{note}</span>}
            {/* Out of its project group, a thread says where it is. */}
            {flat && on?.label && <span className="thread-host" title={on.label}>{on.label}</span>}
            {flat && <span className="thread-dir">{folderName(projectDir(thread).cwd)}</span>}
          </span>
          {subLine(thread)}
          {detail && <span className="thread-preview">{detail}</span>}
        </span>
        <span className="thread-meta">
          {agent?.icon ? (
            <span className="agent-mark" role="img" aria-label={agent.label} title={agent.label}>
              <AgentMark path={agent.icon} size={compact ? 13 : 12} />
            </span>
          ) : known ? (
            // An agent without a mark, or one this machine no longer has: its name, as before.
            <span className="agent-tag">{thread.agent}</span>
          ) : null}
          {offline ? <span className="dot offline" role="img" aria-label={offline} title={offline} /> : mark && <span className={`dot ${mark}`} role="img" aria-label={mark === 'waiting' ? waitingLabel(thread) : MARK_LABELS[mark]} title={mark === 'waiting' ? waitingLabel(thread) : MARK_LABELS[mark]} />}
        </span>
      </button>
      {(
        <button className="row-more" aria-label={t('sidebar.more', thread.title)} onClick={(e) => onThreadMenu(thread, ...below(e))}>
          <IconMore size={16} />
        </button>
      )}
    </div>
    );
  };

  const now = Date.now();
  /** Who in a team comes first: whoever is at work or waiting, then whoever was last heard from. */
  const busy = (thread: Thread) => (thread.waiting ? 2 : thread.status === 'running' ? 1 : 0);
  const teamOrder = (a: Thread, b: Thread) => busy(b) - busy(a) || b.updatedAt.localeCompare(a.updatedAt);

  // One run of overlapping agent marks, the frontmost carrying the most urgency; the words stay in
  // the button's label. Like Orca's crew stack. Null when any agent has no mark, so text takes over.
  const stackLine = (list: Thread[], dimQuiet = true) => {
    const chips = list.map((m) => ({ id: m.id, mark: agentById.get(m.agent)?.icon, quiet: busy(m) === 0 && !threadMark(m, m.id === selectedId) }));
    if (chips.some((c) => !c.mark)) return null;
    const shown = chips.slice(0, 3);
    return <span className="stack-line">
      {shown.map((c, i) => <span key={c.id} className={`stack-chip${dimQuiet && c.quiet ? ' dim' : ''}`} style={{ zIndex: shown.length - i }}><AgentMark path={c.mark as string} size={compact ? 14 : 13} /></span>)}
      {chips.length > shown.length && <span className="stack-more" aria-hidden="true">+{chips.length - shown.length}</span>}
    </span>;
  };
  // One dot stands for the whole run: waiting, then error, unread, running, draft; none when all is quiet.
  const runDot = (list: Thread[]) => {
    const marks = [...new Set(list.map((m) => threadMark(m, m.id === selectedId, hasDraft(m.id))).filter(Boolean))] as ThreadMark[];
    const mark = (['waiting', 'error', 'unread', 'running', 'draft'] as const).find((m) => marks.includes(m));
    return mark ? <span className={`dot ${mark}`} role="img" aria-label={MARK_LABELS[mark]} title={MARK_LABELS[mark]} /> : null;
  };

  /**
   * A conversation an agent on this machine already has, sitting among the threads by its time.
   * Quieter than a thread (nothing is running): reading it is free, opening it imports it, which
   * takes a moment and can fail — both said on the row, in place.
   */
  const externalRow = (thread: Thread) => {
    const session = thread.external!;
    const key = `${session.agent}:${session.sessionId}`;
    const busy = importingExternal === key;
    const agent = agentById.get(session.agent);
    return (
      <div key={thread.id} className="thread-row external">
        <button
          className="thread-item"
          disabled={importingExternal !== null}
          onClick={() => onImportExternal?.(session)}
          title={t('sidebar.externalHint')}
        >
          <span className="thread-text">
            <span className="thread-head">
              <span className="thread-title">{thread.title}</span>
              {busy && <span className="thread-note external">{t('sidebar.externalImporting')}</span>}
              {flat && <span className="thread-dir">{folderName(projectDir(thread).cwd)}</span>}
            </span>
            {subLine(thread)}
          </span>
          <span className="thread-meta">
            {agent?.icon ? (
              <span className="agent-mark" role="img" aria-label={agent.label} title={agent.label}>
                <AgentMark path={agent.icon} size={compact ? 13 : 12} />
              </span>
            ) : agents !== null ? (
              <span className="agent-tag">{session.agent}</span>
            ) : null}
            {/* The one quiet mark that this is a conversation on disk, not a thread yet; the row's
                tooltip says it in words. */}
            <i className="external-dot" aria-hidden="true" />
          </span>
        </button>
      </div>
    );
  };

  const teamOf = (thread: Thread) => {
    const team = members?.get(thread.id) ?? [];
    const dispatched = dispatchedChildren?.get(thread.id) ?? [];
    if (!dispatched.length) return team.length ? team : undefined;
    if (!team.length) return dispatched;
    const seen = new Set(team.map((m) => m.id));
    return [...team, ...dispatched.filter((d) => !seen.has(d.id))];
  };
  const forksOf = (list: Thread[], team: Thread[] = []): ForkSubchatItem[] => {
    if (!forks?.size) return [];
    const teamIds = new Set(team.map((m) => m.id));
    const seen = new Set<string>();
    const out: ForkSubchatItem[] = [];
    for (const seg of list) {
      for (const item of forks.get(seg.id) ?? []) {
        if (seen.has(item.thread.id) || teamIds.has(item.thread.id)) continue;
        seen.add(item.thread.id);
        out.push(item);
      }
    }
    return out;
  };
  const parallelOpenFor = (keyId: string, items: Thread[]) =>
    Boolean(search.trim()) || (teamOpen.get(keyId) ?? items.some((m) => busy(m) > 0 || m.id === selectedId));
  /** Horizontal axis under a card: forked sub-conversations + team members in one drawer (orthogonal to vertical handover chain). */
  const parallelToggle = (keyThread: Thread, forkItems: ForkSubchatItem[], team: Thread[], inline = false, onOpen?: () => void) => {
    const allThreads = [...forkItems.map((f) => f.thread), ...team];
    const sorted = [...allThreads].sort(teamOrder);
    const open = parallelOpenFor(keyThread.id, sorted);
    const working = sorted.filter((m) => m.status === 'running').length;
    const waiting = sorted.filter((m) => m.waiting).length;
    const stack = stackLine(sorted);
    const label = forkItems.length > 0 ? t('sidebar.parallel', sorted.length) : t('sidebar.agents', sorted.length);
    return <button className={`handover-toggle${inline ? ' inline' : ''}`} aria-expanded={open} onClick={() => { if (!open) onOpen?.(); setTeamOpen((old) => new Map(old).set(keyThread.id, !open)); }}
      aria-label={[label, waiting ? t('sidebar.waitingCount', waiting) : working ? t('team.running', working) : null, open ? t('sidebar.collapseTeam', keyThread.title) : t('sidebar.expandTeam', keyThread.title)].filter(Boolean).join(' · ')}>
      {inline && <span className="handover-toggle-kind">{forkItems.length > 0 ? <IconFork size={13} /> : <IconAgents size={13} />}</span>}
      {stack ? <>
        {runDot(sorted)}
        {stack}
      </> : <>
        {runDot(sorted)}
        {!inline && forkItems.length > 0 && <span className="fork-toggle-ico"><IconFork size={12} /></span>}
        <span>{label}</span>
        {(waiting || working) > 0 && <span className="team-note">{waiting ? t('sidebar.waitingCount', waiting) : t('team.running', working)}</span>}
      </>}
      {!inline && <IconChevron size={13} open={open} />}
    </button>;
  };
  const parallelList = (keyThread: Thread, forkItems: ForkSubchatItem[], team: Thread[]) => {
    const allThreads = [...forkItems.map((f) => f.thread), ...team];
    if (!parallelOpenFor(keyThread.id, allThreads)) return null;
    const sortedForks = [...forkItems].sort((a, b) => Number(Boolean(a.thread.doneAt)) - Number(Boolean(b.thread.doneAt)));
    const sortedTeam = [...team].sort(teamOrder);
    const askPrefix = t('sideChat.threadTitle', '');
    const memberBadge = (
      thread: Thread,
      kindIcon: React.ReactNode,
      kindLabel: string,
      mark: ThreadMark | null,
      done = false,
    ) => {
      const agent = agentById.get(thread.agent);
      const hasStatus = done || Boolean(mark);
      const statusLabel = mark === 'waiting' ? waitingLabel(thread) : mark ? MARK_LABELS[mark] : t('status.idle');
      return (
        <span className={`handover-member-badge${hasStatus ? ' has-status' : ''}`}>
          <span className="handover-member-tile">
            {agent?.icon
              ? <span className="agent-mark" role="img" aria-label={agent.label} title={agent.label}><AgentMark path={agent.icon} size={compact ? 14.5 : 13.5} /></span>
              : agents !== null ? <span className="agent-tag" title={thread.agent}>{thread.agent.slice(0, 2)}</span> : null}
          </span>
          {done
            ? <span className="fork-done-mark" role="img" aria-label={t('sidebar.done')} title={t('sidebar.done')}><IconCheck size={8} /></span>
            : mark
              ? <span className={`dot ${mark}`} role="img" aria-label={statusLabel} title={statusLabel} />
              : null}
          <span className="fork-kind-ico" role="img" aria-label={kindLabel} title={kindLabel}>{kindIcon}</span>
        </span>
      );
    };
    const kindSize = compact ? 10.5 : 9.5;
    return <div className="handover-members">
      {sortedForks.map(({ thread: f }) => {
        const agent = agentById.get(f.agent);
        const mark = threadMark(f, f.id === selectedId, hasDraft(f.id));
        const kind = f.forkKind ?? (f.agentSessionId && f.forkedFrom ? 'fork' : 'handoff');
        const kindLabel = kind === 'handoff' ? t('sidebar.kind.handoff') : kind === 'ask' ? t('sidebar.kind.ask') : t('sidebar.kind.fork');
        const kindIcon = kind === 'handoff' ? <IconHandover size={kindSize} /> : kind === 'ask' ? <IconSideChat size={kindSize} /> : <IconFork size={kindSize} />;
        const displayTitle = kind === 'ask' && askPrefix && f.title.startsWith(askPrefix)
          ? f.title.slice(askPrefix.length) || f.title
          : f.title;
        return <button
          key={f.id}
          data-thread-id={f.id}
          className={`handover-member${f.id === selectedId ? ' active' : ''}${f.doneAt ? ' is-done' : ''}`}
          aria-current={f.id === selectedId ? 'true' : undefined}
          title={[kindLabel, agent?.label ?? f.agent, f.forkTag, f.title].filter(Boolean).join(' · ')}
          onClick={() => onSelect(f.id)}
          onContextMenu={(e) => { e.preventDefault(); onThreadMenu(f, e.clientX, e.clientY); }}
          {...longPress(f)}
        >
          {memberBadge(f, kindIcon, kindLabel, mark, Boolean(f.doneAt))}
          {f.forkTag ? <span className="fork-tag-pill">{f.forkTag}</span> : null}
          {(!f.forkTag || displayTitle !== f.forkTag) ? <span className="handover-member-name">{displayTitle}</span> : <span className="handover-member-name" />}
          <time className="handover-member-time" dateTime={f.updatedAt}>{timeAgo(f.updatedAt, now)}</time>
        </button>;
      })}
      {sortedTeam.map((m) => {
        const mark = threadMark(m, m.id === selectedId, hasDraft(m.id));
        return <button
          key={m.id}
          data-thread-id={m.id}
          className={`handover-member${m.id === selectedId ? ' active' : ''}${m.doneAt ? ' is-done' : ''}`}
          aria-current={m.id === selectedId ? 'true' : undefined}
          title={m.title}
          onClick={() => onSelect(m.id)}
          onContextMenu={(e) => { e.preventDefault(); onThreadMenu(m, e.clientX, e.clientY); }}
          {...longPress(m)}
        >
          {memberBadge(m, <IconAgents size={kindSize} />, t('sidebar.kind.team'), mark, Boolean(m.doneAt))}
          <span className="handover-member-name team-member-text">{deliveredPreview(m.coordination?.doing ?? '') || m.title}</span>
          <time className="handover-member-time" dateTime={m.updatedAt}>{timeAgo(m.updatedAt, now)}</time>
        </button>;
      })}
      {onForkSubchat && forkItems.length > 0 && (
        <button type="button" className="fork-add-row" onClick={() => onForkSubchat(keyThread)}>
          <IconPlus size={12} />
          <span>{t('sidebar.addForkSubchat')}</span>
        </button>
      )}
    </div>;
  };
  // Like Orca's agents under a task: the topic's row, then one line per forked conversation or member.
  const entry = (thread: Thread, on?: Elsewhere) => {
    if (thread.external) return externalRow(thread);
    const team = teamOf(thread) ?? [];
    const forkItems = on?.open ? [] : forksOf([thread], team);
    const allParallel = [...forkItems.map((f) => f.thread), ...team];
    if (!allParallel.length || on?.open) return row(thread, thread.title, thread.preview, on);
    const current = thread.id === selectedId || allParallel.some((m) => m.id === selectedId);
    return <div key={thread.id} className={`handover-group team-group${parallelOpenFor(thread.id, allParallel) ? ' open' : ''}${current ? ' selected' : ''}`}>
      {row(thread, thread.title, thread.preview, on)}
      {parallelToggle(thread, forkItems, team)}
      {parallelList(thread, forkItems, team)}
    </div>;
  };

  const groupedRows = (list: Thread[]) => list.map((thread) => entry(thread));

  const statusGroup = (key: 'need' | 'working', label: string, list: Thread[]) => {
    if (!list.length) return null;
    const storageKey = `status:${key}`;
    const open = isOpen(storageKey);
    return (
      <section key={storageKey} className="thread-group sidebar-status-group" data-status-group={key} aria-label={label}>
        <div className="group-head-row">
          <button className="group-head sidebar-status-head" aria-expanded={open} onClick={() => toggle(storageKey)}>
            <span className="group-chevron">
              <IconChevron size={13} open={open} />
            </span>
            <span className="group-status-name">{label}</span>
            <span className={`group-status-count is-${key}`}>{list.length}</span>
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
          <span className="group-chevron">
            <IconChevron size={13} open={isOpen(key)} />
          </span>
          {head}
        </button>
        {extra}
      </div>
      {isOpen(key) && (list.length ? groupedRows(list) : emptyHint ? <p className="group-empty">{emptyHint}</p> : null)}
    </section>
  );

  // The one bottom fold for finished threads, the same in every sidebar view. While folded, the
  // thread on screen stays listed — the fold must not hide where you are.
  const doneShown = (list: Thread[]) => (doneFoldOpen() ? list : list.filter((t) => t.id === selectedId));
  const doneFold = (count: number, rows: React.ReactNode) =>
    count > 0 && (
      <section className="thread-group">
        <div className="group-head-row">
          <button className="group-head" aria-expanded={doneFoldOpen()} onClick={() => setDoneOpen(!doneOpen)}>
            <span className="group-chevron"><IconChevron size={13} open={doneFoldOpen()} /></span>
            <IconCheck size={13} />
            <span className="group-name">{t('sidebar.done')}</span>
            <span className="group-count">{count}</span>
          </button>
        </div>
        {rows}
      </section>
    );

  const empty = (
    <p className="group-empty top" role={loading ? 'status' : undefined}>
      {loading ? t('sidebar.loading') : search.trim() ? t('sidebar.noMatch') : compact ? t('sidebar.emptyPhone') : t('sidebar.empty')}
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
  const groups = mergedModel ? (
    <nav className="thread-groups activity merged" aria-label={t('sidebar.merged.label')}>
      {mergedModel.notes.filter(n => n.state !== 'offline').map((n) => (
        <p key={n.hostId ?? ''} className={`merged-note ${n.state}`} role={n.state === 'loading' ? 'status' : undefined}>
          {n.state === 'loading' ? t('sidebar.merged.loading', n.label) : t('sidebar.merged.failed', n.label, clock(n.at))}
        </p>
      ))}
      {mergedModel.count === 0 && !mergedModel.notes.some((n) => n.state === 'loading') && (offlineOf.size ? <p className="group-empty">{t('sidebar.hostDown')}</p> : empty)}
      {mergedModel.groups.map((g) => (
        <section key={g.key} className="thread-group" aria-label={g.label}>
          <div className="group-label">{g.label}</div>
          {g.items.map(({ thread, hostId: on }) => (
            <Fragment key={`${on ?? ''}:${thread.id}`}>
              {entry(thread, {
                hostId: on,
                // The hub's own machine is the usual one; only threads elsewhere are named.
                label: on === null ? undefined : labelOf.get(on),
                offline: offlineOf.get(on),
                open: on === hostId ? undefined : () => onOpenElsewhere?.(on, thread.id),
                agents: on === hostId ? undefined : agentsOf.get(on) ?? null,
              })}
            </Fragment>
          ))}
        </section>
      ))}
      {doneFold(
        mergedModel.done.length,
        mergedModel.done
          .filter(({ thread }) => doneFoldOpen() || thread.id === selectedId)
          .map(({ thread, hostId: on }) => (
            <Fragment key={`${on ?? ''}:${thread.id}`}>
              {entry(thread, {
                hostId: on,
                label: on === null ? undefined : labelOf.get(on),
                offline: offlineOf.get(on),
                open: on === hostId ? undefined : () => onOpenElsewhere?.(on, thread.id),
                agents: on === hostId ? undefined : agentsOf.get(on) ?? null,
              })}
            </Fragment>
          )),
      )}
    </nav>
  ) : activity ? (
    <nav className="thread-groups activity" aria-label={t('sidebar.threadsByActivity')}>
      {activity.count === 0 && empty}
      {activity.groups.map((g) => (
        <section key={g.key} className="thread-group" aria-label={g.label}>
          <div className="group-label">{g.label}</div>
          {groupedRows(g.threads)}
        </section>
      ))}
      {doneFold(activity.done.length, groupedRows(doneShown(activity.done)))}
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
              <GroupAdd label={t('sidebar.newInSection', section.name)} onClick={() => onNewIn({ sectionId: section.id })} />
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
            <>
              <IconFolder size={13} />
              <span className="group-name" title={p.cwd}>
                {p.key === personalDirectory ? t('personal.private') : p.name}
              </span>
            </>,
            p.threads,
            <GroupAdd label={t('sidebar.newInProject', p.name)} onClick={() => onNewIn({ cwd: p.cwd })} />,
          ),
        )}
        {model.scratch.length > 0 &&
          group(
            'scratch',
            <span className="group-name">{t('projects.none')}</span>,
            model.scratch,
            <GroupAdd label={t('sidebar.newScratch')} onClick={() => onNewIn({ scratch: true })} />,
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
                  <span className="group-status-count is-recent">{recentCount}</span>
                  <span className="group-chevron"><IconChevron size={13} open={recentOpen} /></span>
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

        {doneFold(model.done.length, groupedRows(doneShown(model.done)))}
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

  const searchInput = (
    <input
      type="search"
      className="sidebar-search"
      placeholder={onSearch ? t('sidebar.searchAll') : t('sidebar.search')}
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
            <span className="brand"><img className="brand-icon loo-light" src={brandIconLight} alt="" width="32" height="32" />
              <img className="brand-icon loo-dark" src={brandIconDark} alt="" width="32" height="32" /><span>{t('app.name')}</span></span>
            <span className="sidebar-top-actions">
              <button
                className={`round-btn activity-btn${byActivity ? ' on' : ''}`}
                aria-label={t('sidebar.byActivity')}
                aria-pressed={byActivity}
                title={byActivity ? t('sidebar.byProject') : waitingOnYou > 0 ? t('sidebar.byActivityUrgent', waitingOnYou) : wanted > 0 ? t('sidebar.byActivityCount', wanted) : t('sidebar.byActivity')}
                onClick={toggleActivity}
              >
                <IconBell size={compact ? 19 : 16} />
                {waitingOnYou > 0 && <span className="bell-dot" aria-hidden="true" />}
              </button>
              <button className="round-btn" aria-label={t('sidebar.search')} title={t('sidebar.search')} onClick={() => setSearching(true)}>
                <IconSearch size={compact ? 19 : 16} />
              </button>
              {!down && (
                <button
                  type="button"
                  className={`round-btn sidebar-new-btn${newMenu !== null || mainDraftActive ? ' on' : ''}`}
                  data-testid="sidebar-new-btn"
                  aria-label={t('sidebar.new')}
                  title={t('sidebar.new')}
                  aria-haspopup={onNewMain ? 'menu' : undefined}
                  aria-expanded={onNewMain ? newMenu !== null : undefined}
                  onMouseDown={(e) => {
                    if (newMenu !== null) e.stopPropagation();
                  }}
                  onClick={(e) => {
                    if (!onNewMain) {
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
                  <IconEdit size={compact ? 19 : 16} />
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
                  { id: 'new-loop', label: t('sidebar.newMain'), icon: LooMark, onSelect: onNewMain },
                  { id: 'new-thread', label: t('sidebar.newThread'), icon: IconEdit, onSelect: onNew },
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
          <div className="side-nav">
            {(() => {
              const modeItems = [
                onOpenSteward && (
                  <button
                    key="steward"
                    className={`side-link side-mode-btn${stewardActive ? ' active' : ''}`}
                    aria-current={stewardActive ? 'page' : undefined}
                    onClick={onOpenSteward}
                  >
                    <IconSparkle size={compact ? 16 : 14} />
                    <span>{t('sidebar.steward')}</span>
                    {waitingOnYou > 0 && <span className="side-mode-dot" aria-hidden="true" />}
                  </button>
                ),
                ...extensionNav.map((entry) => (
                  <button
                    key={entry.key}
                    className={`side-link side-mode-btn${entry.active ? ' active' : ''}`}
                    aria-current={entry.active ? 'page' : undefined}
                    onClick={entry.onOpen}
                  >
                    <HostIcon name={entry.icon} size={compact ? 16 : 14} />
                    <span>{entry.label}</span>
                  </button>
                )),
              ].filter(Boolean);
              const overflowItems = [
                ...pagesHidden.map((page) => ({ id: page.key, label: page.label, icon: page.icon, onSelect: page.onOpen })),
                ...(showEmptySections && model.sections.length === 0
                  ? [{ id: 'new-section', label: t('sidebar.newSection'), icon: IconPlus, onSelect: onNewSection }]
                  : []),
              ];
              return (
                <>
                  {(modeItems.length > 0 || overflowItems.length > 0) && (
                    <div className="side-modes-row">
                      {modeItems}
                      {overflowItems.length > 0 && (
                        <button
                          key="more"
                          className="side-link side-more side-mode-more"
                          aria-label={t('sidebar.morePages')}
                          title={t('sidebar.morePages')}
                          aria-haspopup="menu"
                          aria-expanded={pagesMenu !== null}
                          onClick={(e) => setPagesMenu(below(e))}
                        >
                          <IconMore size={compact ? 18 : 15} />
                        </button>
                      )}
                    </div>
                  )}
                  {pagesShown.map((page) => (
                    <button
                      key={page.key}
                      className={`side-link${page.active ? ' active' : ''}`}
                      aria-current={page.active ? 'page' : undefined}
                      title={page.live ? page.liveLabel : undefined}
                      onClick={page.onOpen}
                    >
                      <page.icon size={compact ? 18 : 15} /> {page.label}
                      {page.live && <span className="side-desktop-live" role="img" aria-label={page.liveLabel} />}
                    </button>
                  ))}
                  {pagesMenu && overflowItems.length > 0 && (
                    <Menu
                      label={t('sidebar.morePages')}
                      x={pagesMenu[0]}
                      y={pagesMenu[1]}
                      items={overflowItems}
                      onClose={() => setPagesMenu(null)}
                    />
                  )}
                </>
              );
            })()}
          </div>
        )}
        {!down && !search.trim() && (
          <div className="sidebar-filter-wrap">
            <div className="sidebar-filter-bar">
              <div className="sidebar-filter-left">
                {!filterOpen && kindFilter !== 'all' ? (
                  <button
                    type="button"
                    className="sidebar-kind-active-chip"
                    data-testid="sidebar-kind-active-chip"
                    aria-label={t('sidebar.filterClear', t(`sidebar.kindFilter.${kindFilter}`))}
                    onClick={() => chooseKindFilter('all')}
                  >
                    <span>{t('sidebar.filterOnly', t(`sidebar.kindFilter.${kindFilter}`))}</span>
                    <span aria-hidden="true">×</span>
                  </button>
                ) : (
                  <span className="sidebar-scope-label">
                    {filterOpen ? t('sidebar.kindFilter.label') : byActivity ? t('sidebar.byActivity') : t('sidebar.viewStatus')}
                  </span>
                )}
              </div>
              <button
                ref={filterBtnRef}
                type="button"
                className={`sidebar-filter-toggle${kindFilter !== 'all' ? ' has-filter' : ''}`}
                data-testid="sidebar-kind-filter-toggle"
                aria-expanded={filterOpen}
                aria-label={t('sidebar.kindFilter.label')}
                onClick={() => setFilterOpen((open) => !open)}
              >
                <IconFilter size={13} />
                <span>{filterOpen ? t('sidebar.filterCollapse') : t('sidebar.filter')}</span>
              </button>
            </div>
            {filterOpen && (
              <div className="sidebar-kind-filter" role="group" aria-label={t('sidebar.kindFilter.label')}>
                {(['all', 'main', 'ordinary'] as const).map((kind) => (
                  <button
                    key={kind}
                    type="button"
                    className={`sidebar-kind-pill${kindFilter === kind ? ' active' : ''}`}
                    aria-pressed={kindFilter === kind}
                    onClick={() => chooseKindFilter(kind)}
                  >
                    <span>{t(`sidebar.kindFilter.${kind}`)}</span>
                    <span className="sidebar-kind-count">{kindCounts[kind]}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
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
      </div>

      <div className="sidebar-float">
        {/* Standing business that must not scroll away with the sessions: the login-link notice.
            It sits above the buttons, on the float's own fade. */}
        {footerNotice}
        {/* The look, the archive, importing and signing out are not everyday things: they live behind this. */}
        <button
          className="round-btn"
          aria-label={t('sidebar.settings')}
          title={t('sidebar.settings')}
          onClick={(e) => {
            const rect = e.currentTarget.getBoundingClientRect();
            onOpenSettings(rect.right, rect.top - 8);
          }}
        >
          <IconSettings size={compact ? 20 : 17} />
        </button>
      </div>
    </div>
  );
}
