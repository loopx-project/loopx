/** How threads are arranged in the sidebar. Pure, so it can be tested directly. */
import type { Attention } from '@calli/extension-api';
import type { AgentInfo, ExternalSession, Section, Thread } from './api';
import { folderName } from './paths';
import { goalOf } from './loopx/launch';
import type { AgentMarkInfo } from './thread-cache';
import { t } from './i18n';

/** Desktop sidebar bounds keep the thread list useful without squeezing the conversation away. */
export const SIDEBAR_MIN_WIDTH = 240;
export const SIDEBAR_MAX_WIDTH = 520;
/** The width nobody chose: a quarter of the window, between these two. */
export const SIDEBAR_DEFAULT_MIN = 288;
export const SIDEBAR_DEFAULT_MAX = 360;

export function clampSidebarWidth(width: number): number {
  return Math.min(SIDEBAR_MAX_WIDTH, Math.max(SIDEBAR_MIN_WIDTH, Math.round(width)));
}

/**
 * Until the list is dragged, its width follows the window: a wide screen has room for whole thread
 * titles, a laptop keeps the conversation its space.
 */
export function defaultSidebarWidth(viewport: number): number {
  return Math.min(SIDEBAR_DEFAULT_MAX, Math.max(SIDEBAR_DEFAULT_MIN, Math.round(viewport / 4)));
}

/** A width the user dragged to, or null when there is none (or what is stored is not a width). */
export function savedSidebarWidth(value: string | null): number | null {
  if (value === null) return null;
  const width = Number(value);
  return Number.isFinite(width) ? clampSidebarWidth(width) : null;
}

/**
 * Which agents need their name next to their mark: a mark several agents share is only
 * ambiguous for the agents after its first one, which is the original built-in.
 */
export function taggedAgents(agents: Array<Pick<AgentInfo, 'icon'> & { id?: string }>): Set<string> {
  const firstWithIcon = new Map<string, string>();
  const tagged = new Set<string>();
  for (const { id, icon } of agents) {
    if (!icon) continue;
    const first = firstWithIcon.get(icon);
    if (first === undefined) firstWithIcon.set(icon, id ?? '');
    else if (id && id !== first) tagged.add(id);
  }
  return tagged;
}

/** A page the sidebar lists behind its "more" button: whether the main area shows it now, and whether it carries a state worth a glance (a desktop still connected). */
export interface OverflowPage {
  active: boolean;
  live?: boolean;
}

/** The pages after "New thread" and "Plans" sit behind a "more" button — except the one on screen, or one with a state to keep an eye on, which stays a row of its own. */
export function navOverflow<T extends OverflowPage>(pages: T[]): { shown: T[]; hidden: T[] } {
  const own = (p: T) => p.active || p.live === true;
  return { shown: pages.filter(own), hidden: pages.filter((p) => !own(p)) };
}

/**
 * The directory a thread counts under. A fork in a git worktree stands in a directory of its own,
 * but it is still work on the project it was forked in, so that is where it is listed.
 */
export function projectDir(t: Pick<Thread, 'cwd' | 'cwdReal' | 'worktree'>): { cwd: string; real: string } {
  return t.worktree ? { cwd: t.worktree.of, real: t.worktree.ofReal || t.worktree.of } : { cwd: t.cwd, real: t.cwdReal || t.cwd };
}

/** The threads a search leaves: those whose title or directory has the words in it. All of them when nothing is typed. */
function matching(threads: Thread[], search: string): Thread[] {
  const query = search.trim().toLowerCase();
  return query ? threads.filter((t) => t.title.toLowerCase().includes(query) || t.cwd.toLowerCase().includes(query)) : threads;
}

export interface SidebarModel {
  pinned: Thread[];
  sections: Array<{ section: Section; threads: Thread[] }>;
  /** `key` identifies the project (and its collapsed state); `cwd` is the path to show. */
  projects: Array<{ key: string; cwd: string; name: string; threads: Thread[] }>;
  /** Threads in no project (each in a scratch folder of its own), together after the projects. */
  scratch: Thread[];
  /** Threads the person marked done, together at the bottom under one fold — kept in reach, out of the way. */
  done: Thread[];
  /** Number of threads shown after filtering. */
  count: number;
}

/** A session that is not a thread yet, shaped as the list's rows: it mixes in by its time and
 *  its directory, and the row it becomes carries the session for importing on click. */
export function externalThreadRow(session: ExternalSession): Thread {
  const at = session.updatedAt ?? '';
  return {
    id: `ext:${session.agent}:${session.sessionId}`,
    agent: session.agent,
    cwd: session.cwd,
    cwdReal: session.cwd,
    title: session.title || session.cwd,
    agentSessionId: null,
    status: 'idle',
    pinned: false,
    permissionMode: 'auto_edit',
    model: null,
    effort: null,
    archivedAt: null,
    sectionId: null,
    forkedFrom: null,
    unread: false,
    preview: null,
    terminalActivity: false,
    waiting: false,
    queued: [],
    resumeCommand: null,
    createdAt: at,
    updatedAt: at,
    external: session,
  };
}

/** The list the sidebar shows: threads and this machine's not-yet-thread sessions, by time. The
 *  stable sort keeps threads in the order the API gave them (already newest first). */
export function withExternalSessions(threads: Thread[], external: ExternalSession[]): Thread[] {
  if (!external.length) return threads;
  return [...threads, ...external.map(externalThreadRow)]
    .sort((a, b) => (a.updatedAt < b.updatedAt ? 1 : a.updatedAt > b.updatedAt ? -1 : 0));
}

/** Whether a row (a thread, or a session not yet a thread) is a LoopX Goal conversation (main conversation). */
export const isLoopxRow = (thread: Thread): boolean =>
  Boolean(thread.external ? thread.external.loopx : (thread.loopxInfo || goalOf(thread)));

export type SidebarKindFilter = 'all' | 'main' | 'ordinary';

export function filterThreadsByKind(threads: Thread[], filter: SidebarKindFilter): Thread[] {
  if (filter === 'main') return threads.filter(isLoopxRow);
  if (filter === 'ordinary') return threads.filter((thread) => !isLoopxRow(thread));
  return threads;
}

export interface SidebarStatusPartition {
  need: Thread[];
  working: Thread[];
  rest: Thread[];
}

/** One project folder in the sidebar's workspace strip. */
export interface WorkspaceChip {
  /** The directory with symlinks resolved, as the filter stores it: the same folder reached by two spellings is one chip. */
  key: string;
  label: string;
  /** A folder worth a place in the row; false for scratch, task worktrees and hidden or hash-named folders. */
  primary: boolean;
  /** Something under this folder waits for the person. */
  waiting: boolean;
  /** Something under this folder runs right now. */
  running: boolean;
  /** Sessions in the folder, newest first. */
  count: number;
  /** The newest session's time, for ordering. */
  latest: string;
}

const HASH_FOLDER = /^[0-9a-f]{8,}$/i;
const TEMP_FOLDER = /^(tmp|temp|workdir|\.tmp)$|^[^/]*-probe$|^\/tmp\b|^\/var\/tmp\b/i;
const TASK_WORKTREE_FOLDER = /^task-todo_/i;

/**
 * Whether a folder is a real project or the kind of directory sessions accrue in by accident:
 * hidden folders (settings folders especially, anywhere on the path), temp folders, per-task
 * worktrees and hash-named folders. The person's own directory is a real project wherever it sits.
 */
export function isSecondaryWorkspace(cwd: string, personalDirectory?: string | null): boolean {
  if (personalDirectory && cwd === personalDirectory) return false;
  const segments = cwd.split('/').filter(Boolean);
  const name = segments[segments.length - 1] ?? cwd;
  if (HASH_FOLDER.test(name) || TASK_WORKTREE_FOLDER.test(name)) return true;
  return segments.some((part) => part.startsWith('.') || TEMP_FOLDER.test(part));
}

/**
 * The workspace strip's folders: one chip per project root among the active rows, real projects
 * first. A folder with something waiting comes before one with something running, which comes
 * before one with a conversation started here, which comes before one with the most or the
 * newest sessions. Folders that are only noise keep their place at the end of that order.
 */
export function buildWorkspaceChips(
  rows: Thread[],
  opts: { personalDirectory?: string | null; label: (cwd: string) => string; needsYouGoals?: ReadonlySet<string>; members?: ReadonlyMap<string, Thread[]> },
): WorkspaceChip[] {
  const fold = (cwd: string) => (cwd.replace(/\/+$/, '') || '/');
  const stats = new Map<string, { count: number; latest: string; waiting: boolean; running: boolean; native: boolean; cwd: string }>();
  for (const thread of rows) {
    if (thread.doneAt || thread.scratch) continue;
    const { cwd, real } = projectDir(thread);
    if (!cwd) continue;
    const key = fold(real || cwd);
    const goalId = thread.loopxInfo?.goalId ?? goalOf(thread)?.goalId ?? null;
    const childList = opts.members?.get(thread.id) ?? [];
    const waiting = Boolean(thread.waiting || (goalId && opts.needsYouGoals?.has(goalId)) || childList.some((c) => c.waiting));
    const running = !waiting && Boolean(thread.status === 'running' || childList.some((c) => c.status === 'running'));
    const at = thread.updatedAt || thread.createdAt || '';
    const prev = stats.get(key);
    if (!prev) {
      stats.set(key, { count: 1, latest: at, waiting, running, native: !thread.external, cwd: fold(cwd) });
      continue;
    }
    if (at >= prev.latest) prev.cwd = fold(cwd);
    prev.count += 1;
    if (at > prev.latest) prev.latest = at;
    prev.waiting ||= waiting;
    prev.running ||= running;
    prev.native ||= !thread.external;
  }
  const rank = (s: { waiting: boolean; running: boolean; native: boolean; count: number; latest: string }) =>
    (s.waiting ? 3 : s.running ? 2 : s.native ? 1 : 0);
  // Folders may share a name (~/code/loopx and ~/workspace/loopx): those walk up until their
  // paths part, and say that differing step, so two chips never read the same.
  const base = new Map([...stats.entries()].map(([key, s]) => [key, opts.label(s.cwd)]));
  const byName = new Map<string, string[]>();
  for (const [key, name] of base) byName.set(name, [...(byName.get(name) ?? []), key]);
  const labelOf = (key: string) => {
    const name = base.get(key)!;
    if (key === opts.personalDirectory || (byName.get(name)?.length ?? 0) < 2) return name;
    // Up to three steps above the folder, the shortest tail that tells the rivals apart (the
    // same repository reached through two mounts); otherwise the bare name, with the full path
    // on the chip's title for whoever needs it.
    const segments = key.split('/').filter(Boolean);
    const rivals = byName.get(name)!.filter((other) => other !== key);
    for (const take of [1, 2, 3]) {
      if (segments.length <= take) break;
      const tail = segments.slice(-1 - take, -1);
      if (rivals.every((other) => { const r = other.split('/').filter(Boolean); return r.slice(-1 - take, -1).join('/') !== tail.join('/'); })) {
        return `${tail.join('/')}/${name}`;
      }
    }
    return name;
  };
  return [...stats.entries()]
    .map(([key, s]) => ({
      key,
      label: labelOf(key),
      primary: !isSecondaryWorkspace(key, opts.personalDirectory),
      waiting: s.waiting,
      running: s.running,
      count: s.count,
      latest: s.latest,
    }))
    .sort((a, b) => {
      if (a.primary !== b.primary) return a.primary ? -1 : 1;
      const ra = rank(stats.get(a.key)!), rb = rank(stats.get(b.key)!);
      if (ra !== rb) return rb - ra;
      if (a.count !== b.count) return b.count - a.count;
      return a.latest < b.latest ? 1 : a.latest > b.latest ? -1 : a.key.localeCompare(b.key);
    });
}

/**
 * Which chips the single row shows: "All" is always first (the caller draws it), then up to
 * `slots` primary folders. A folder picked from the overflow menu that would not fit gets one
 * of those places, so the current filter is always on screen; it goes to the front of the row.
 */
export function visibleWorkspaceChips(chips: WorkspaceChip[], activeKey: string | null, slots: number): WorkspaceChip[] {
  const primaries = chips.filter((c) => c.primary);
  const active = activeKey ? chips.find((c) => c.key === activeKey) ?? null : null;
  const out: WorkspaceChip[] = [];
  if (active && !primaries.slice(0, Math.max(slots, 0)).some((c) => c.key === active.key)) {
    out.push(active);
    primaries.splice(primaries.findIndex((c) => c.key === active.key), 1);
  }
  for (const chip of primaries) {
    if (out.length >= slots) break;
    out.push(chip);
  }
  return out;
}

/**
 * Splits active (non-done) threads into real-data urgent status buckets ("needs you" / "in progress")
 * and settled threads (which remain grouped under pins, sections, projects, scratch and done).
 * Empty buckets are omitted by the sidebar renderer.
 */
export function partitionSidebarStatusGroups(
  threads: Thread[],
  opts: {
    selectedId: string | null;
    needsYouGoals?: ReadonlySet<string>;
    dispatchedChildren?: ReadonlyMap<string, Thread[]>;
    members?: ReadonlyMap<string, Thread[]>;
  },
): SidebarStatusPartition {
  const need: Thread[] = [];
  const working: Thread[] = [];
  const rest: Thread[] = [];

  for (const thread of threads) {
    if (thread.doneAt || thread.external) {
      rest.push(thread);
      continue;
    }
    const goalId = thread.loopxInfo?.goalId ?? goalOf(thread)?.goalId ?? null;
    const dispatched = opts.dispatchedChildren?.get(thread.id) ?? [];
    const team = opts.members?.get(thread.id) ?? [];
    const childWaiting = dispatched.some((c) => c.waiting) || team.some((c) => c.waiting);
    const goalWaiting = Boolean(goalId && opts.needsYouGoals?.has(goalId));
    const unreadError = thread.status === 'error' && thread.unread && thread.id !== opts.selectedId;

    if (thread.waiting || childWaiting || goalWaiting || unreadError) {
      need.push(thread);
      continue;
    }

    const childRunning = dispatched.some((c) => c.status === 'running') || team.some((c) => c.status === 'running');
    if (thread.status === 'running' || childRunning) {
      working.push(thread);
      continue;
    }

    rest.push(thread);
  }

  const byRecentActivity = (a: Thread, b: Thread) => {
    const ta = a.updatedAt || a.createdAt || '';
    const tb = b.updatedAt || b.createdAt || '';
    return tb > ta ? 1 : tb < ta ? -1 : 0;
  };
  need.sort(byRecentActivity);
  working.sort(byRecentActivity);
  rest.sort(byRecentActivity);

  return { need, working, rest };
}

/** A thread appears exactly once: under "pinned" if pinned, else under its section if it has one,
 * else under its project (working directory). Threads keep the order they arrive in.
 *
 * Projects are told apart by the directory with symlinks resolved: the same folder reached by two
 * spellings is one project. The group shows the spelling of its most recent thread.
 */
export function buildSidebar(threads: Thread[], sections: Section[], search: string): SidebarModel {  const query = search.trim().toLowerCase();
  const visible = matching(threads, search);

  const sectionIds = new Set(sections.map((s) => s.id));
  const done: Thread[] = [];
  const pinned: Thread[] = [];
  const bySection = new Map<string, Thread[]>();
  const byProject = new Map<string, Thread[]>();
  const scratch: Thread[] = [];

  for (const t of visible) {
    // Done outranks a pin, the way finishing outranks keeping: un-done, the pin takes hold again.
    if (t.doneAt) {
      done.push(t);
    } else if (t.pinned) {
      pinned.push(t);
    } else if (t.sectionId && sectionIds.has(t.sectionId)) {
      bySection.set(t.sectionId, [...(bySection.get(t.sectionId) ?? []), t]);
    } else if (t.scratch) {
      scratch.push(t);
    } else {
      const key = projectDir(t).real;
      byProject.set(key, [...(byProject.get(key) ?? []), t]);
    }
  }

  return {
    pinned,
    // While searching, empty sections are noise. Otherwise they stay visible so threads can be filed into them.
    sections: [...sections]
      .sort((a, b) => a.position - b.position)
      .map((section) => ({ section, threads: bySection.get(section.id) ?? [] }))
      .filter((s) => !query || s.threads.length > 0),
    // Projects follow their most recent thread, which is first in each list.
    projects: [...byProject.entries()]
      .map(([key, list]) => ({ key, cwd: projectDir(list[0]).cwd, name: folderName(projectDir(list[0]).cwd), threads: list }))
      .sort((a, b) => (a.threads[0].updatedAt < b.threads[0].updatedAt ? 1 : -1)),
    scratch,
    // Finished most recently first, as T3 Code's settled shelf does.
    done: done.sort((a, b) => (a.doneAt! < b.doneAt! ? 1 : -1)),
    count: visible.length,
  };
}

/** Where the currently viewed thread lives in the project/section sidebar so leaving activity view can reveal it. */
export interface SidebarLocation {
  /** Collapsible group key (`pinned`, `section:<id>`, `project:<key>`, `scratch`), or null when in `done`. */
  groupKey: string | null;
  /** Parent lead thread id when the viewed thread is a forked sub-conversation or team member nested under it. */
  parallelParentId: string | null;
  /** True when the viewed thread (or its parent lead) lives inside the floating "done" drawer. */
  inDone: boolean;
}

export function locateThreadInSidebar(
  model: SidebarModel,
  selectedId: string | null,
  members?: Map<string, Thread[]>,
  forks?: Map<string, ForkSubchatItem[]>,
  dispatched?: Map<string, Thread[]>,
  urgent?: Pick<SidebarStatusPartition, 'need' | 'working'> | null,
): SidebarLocation | null {
  if (!selectedId) return null;
  const matchIn = (list: Thread[]): { parallelParentId: string | null } | null => {
    for (const thread of list) {
      if (thread.id === selectedId) return { parallelParentId: null };
      const inTeam = members?.get(thread.id)?.some((m) => m.id === selectedId) ?? false;
      const inFork = forks?.get(thread.id)?.some((f) => f.thread.id === selectedId) ?? false;
      const inDispatched = dispatched?.get(thread.id)?.some((d) => d.id === selectedId) ?? false;
      if (inTeam || inFork || inDispatched) return { parallelParentId: thread.id };
    }
    return null;
  };
  if (urgent) {
    const needHit = matchIn(urgent.need);
    if (needHit) return { groupKey: 'status:need', ...needHit, inDone: false };
    const workingHit = matchIn(urgent.working);
    if (workingHit) return { groupKey: 'status:working', ...workingHit, inDone: false };
  }
  const pinned = matchIn(model.pinned);
  if (pinned) return { groupKey: 'pinned', ...pinned, inDone: false };
  for (const { section, threads } of model.sections) {
    const found = matchIn(threads);
    if (found) return { groupKey: `section:${section.id}`, ...found, inDone: false };
  }
  for (const project of model.projects) {
    const found = matchIn(project.threads);
    if (found) return { groupKey: `project:${project.key}`, ...found, inDone: false };
  }
  const scratch = matchIn(model.scratch);
  if (scratch) return { groupKey: 'scratch', ...scratch, inDone: false };
  const done = matchIn(model.done);
  if (done) return { groupKey: null, ...done, inDone: true };
  return null;
}

export interface ActivityModel {
  /** In the order shown; a group with nothing in it is left out. */
  groups: Array<{ key: string; label: string; threads: Thread[] }>;
  /** Threads the person marked done, together at the bottom under one fold, newest finish first. */
  done: Thread[];
  /** Number of threads shown after filtering. */
  count: number;
}

const DAY_MS = 24 * 60 * 60 * 1000;
const startOfDay = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();

/**
 * What a thread wants from a person, most pressing first: an approval, a question, a plan to
 * confirm, then a result nobody has looked at, a failed one named as such. Null when it wants
 * nothing. The sidebar, its dots and the summaries extensions read all go by this, so a thread is
 * in the same state everywhere. The thread on screen is being read right now: it is never unread.
 */
export function threadAttention(t: Pick<Thread, 'id' | 'waiting' | 'waitingReason' | 'unread' | 'status' | 'snoozedUntil'>, selectedId: string | null, now = Date.now()): Attention | null {
  // Snoozed, the thread asked not to be heard from until its time comes — except an unread failure,
  // which breaks through here just as PushService.maybePush lets errors bypass snooze suppression.
  if (t.snoozedUntil && Date.parse(t.snoozedUntil) > now) {
    return t.unread && t.status === 'error' && t.id !== selectedId ? { kind: 'error' } : null;
  }
  // Older daemons do not say what is awaited; approvals were all there was.
  if (t.waiting) return { kind: t.waitingReason ?? 'approval' };
  if (t.unread && t.id !== selectedId) return { kind: t.status === 'error' ? 'error' : 'unread' };
  return null;
}

/** Whether a thread's snooze still stands at `now`. */
export function snoozed(t: Pick<Thread, 'snoozedUntil'>, now = Date.now()): string | null {
  return t.snoozedUntil && Date.parse(t.snoozedUntil) > now ? t.snoozedUntil : null;
}

/** When a snoozed thread comes back: the clock time today, the date and time on a later day. */
export function snoozeTimeLabel(iso: string, now = new Date()): string {
  const at = new Date(iso);
  const clock = `${String(at.getHours()).padStart(2, '0')}:${String(at.getMinutes()).padStart(2, '0')}`;
  const sameDay = at.getFullYear() === now.getFullYear() && at.getMonth() === now.getMonth() && at.getDate() === now.getDate();
  return sameDay ? clock : `${at.getMonth() + 1}/${at.getDate()} ${clock}`;
}

export type BoardStage = 'backlog' | 'doing' | 'blocked' | 'review' | 'done';

/** The board column a thread sits in, judged in the board's order: done, waiting, running, then what was reported. */
export function boardStage(t: Pick<Thread, 'id' | 'waiting' | 'waitingReason' | 'unread' | 'status' | 'doneAt' | 'report' | 'snoozedUntil'>): BoardStage {
  if (t.doneAt) return 'done';
  const attention = threadAttention(t, null);
  if (attention && attention.kind !== 'unread') return 'blocked';
  if (t.status === 'running') return 'doing';
  return t.report?.stage ?? 'review';
}

/** Whether an attention is a person being waited on, as against a result to look at. */
export const isWait = (a: Attention | null): boolean => a !== null && a.kind !== 'unread' && a.kind !== 'error';

/** What a thread wants, most pressing first; null when it wants nothing. */
function urgency(t: Thread, selectedId: string | null): number | null {
  const attention = threadAttention(t, selectedId);
  if (attention) return isWait(attention) ? 0 : 1;
  if (t.status === 'running') return 2;
  return null;
}

/**
 * The list by what is going on, not by where a thread is filed. First the threads that want the
 * user or are at work: waiting for a response, then finished and not yet read, then running. After
 * them every other thread, newest first, under the day it last moved. Pins, sections and projects
 * play no part here.
 */
export function buildActivity(threads: Thread[], search: string, now: Date, selectedId: string | null): ActivityModel {
  const visible = matching(threads, search);
  // Finished threads leave the activity order for the bottom fold, as they left the filed order.
  const [busy, done] = visible.reduce(([busy, done]: [Thread[], Thread[]], t) => (t.doneAt ? [busy, [...done, t]] : [[...busy, t], done]), [[], []]);
  const newestFirst = (a: Thread, b: Thread) => (a.updatedAt < b.updatedAt ? 1 : a.updatedAt > b.updatedAt ? -1 : 0);

  const priority = busy
    .map((thread) => ({ thread, urgent: urgency(thread, selectedId) ?? Infinity }))
    .filter((entry) => entry.urgent !== Infinity)
    .sort((a, b) => a.urgent - b.urgent || newestFirst(a.thread, b.thread))
    .map((entry) => entry.thread);

  const today = startOfDay(now);
  const ages: Array<{ key: string; label: string; within: number }> = [
    { key: 'today', label: t('sidebar.group.today'), within: 0 },
    { key: 'yesterday', label: t('sidebar.group.yesterday'), within: 1 },
    { key: 'week', label: t('sidebar.group.week'), within: 7 },
    { key: 'month', label: t('sidebar.group.month'), within: 30 },
    { key: 'older', label: t('sidebar.group.older'), within: Infinity },
  ];
  const byAge = new Map<string, Thread[]>();
  for (const thread of busy.filter((t) => urgency(t, selectedId) === null).sort(newestFirst)) {
    // Rounded: a day that a clock change made 23 or 25 hours long is still one day.
    const days = Math.round((today - startOfDay(new Date(thread.updatedAt))) / DAY_MS);
    const { key } = ages.find((a) => days <= a.within)!;
    byAge.set(key, [...(byAge.get(key) ?? []), thread]);
  }

  return {
    groups: [{ key: 'priority', label: t('sidebar.group.priority'), threads: priority }, ...ages.map((a) => ({ key: a.key, label: a.label, threads: byAge.get(a.key) ?? [] }))].filter(
      (g) => g.threads.length > 0,
    ),
    done: done.sort((a, b) => (a.doneAt! < b.doneAt! ? 1 : -1)),
    count: visible.length,
  };
}

export interface ForkSubchatItem {
  thread: Thread;
}

/**
 * Grouped forks folded by their `forkGroup` root id, sorted newest first.
 */
export function forkGroupsByRoot(threads: Thread[]): Map<string, ForkSubchatItem[]> {
  const byId = new Map(threads.map((t) => [t.id, t]));
  const buckets = new Map<string, Thread[]>();
  for (const t of threads) {
    if (!t.forkGroup || t.forkGroup === t.id) continue;
    // Skip active collaboration members here so they are not shown twice.
    if (t.coordination && !t.coordination.retired && t.coordination.rootId !== t.id) continue;
    if (!byId.has(t.forkGroup)) continue;
    buckets.set(t.forkGroup, [...(buckets.get(t.forkGroup) ?? []), t]);
  }
  const result = new Map<string, ForkSubchatItem[]>();
  for (const [groupId, list] of buckets) {
    const sorted = [...list].sort((a, b) => b.updatedAt.localeCompare(a.updatedAt) || b.id.localeCompare(a.id));
    result.set(groupId, sorted.map((thread) => ({ thread })));
  }
  return result;
}

/** The threads listed as top-level rows: grouped forks fold under their topic, team members under their lead. */
export function ownRows(threads: Thread[]): Thread[] {
  const byId = new Map(threads.map((t) => [t.id, t]));
  const visibleRootIds = new Set<string>();
  for (const t of threads) {
    if (!t.forkGroup && (!t.coordination || t.coordination.rootId === t.id || !byId.has(t.coordination.rootId))) {
      visibleRootIds.add(t.id);
    }
  }
  return threads.filter((t) => {
    if (t.forkGroup && t.forkGroup !== t.id && visibleRootIds.has(t.forkGroup)) return false;
    return !t.coordination || t.coordination.rootId === t.id || !byId.has(t.coordination.rootId);
  });
}

/** A search needs this much typed before conversations are looked through; a single letter is in all of them. */
export const SEARCH_MIN = 2;

/** The words of a search, as the daemon takes them: split at spaces, case put aside. */
export function searchTerms(search: string): string[] {
  return [...new Set(search.toLowerCase().split(/\s+/).filter(Boolean))];
}

/** A found passage cut where the searched words are, so they can be marked. Nothing is marked for an empty search. */
export function markTerms(text: string, search: string): Array<{ text: string; hit: boolean }> {
  const terms = searchTerms(search).sort((a, b) => b.length - a.length);
  if (!terms.length) return [{ text, hit: false }];
  const lower = text.toLowerCase();
  const parts: Array<{ text: string; hit: boolean }> = [];
  let at = 0;
  while (at < text.length) {
    let next = -1;
    let len = 0;
    for (const term of terms) {
      const i = lower.indexOf(term, at);
      if (i >= 0 && (next < 0 || i < next)) { next = i; len = term.length; }
    }
    if (next < 0) break;
    if (next > at) parts.push({ text: text.slice(at, next), hit: false });
    parts.push({ text: text.slice(next, next + len), hit: true });
    at = next + len;
  }
  if (at < text.length) parts.push({ text: text.slice(at), hit: false });
  return parts;
}

/**
 * One machine's part of the merged list. `live`: read just now; `cached`: what was last read on
 * this device, a fresh read under way; `loading`: never read here, reading; `failed`: the read
 * failed, the last list (if any) stands in; `offline`: the machine cannot be reached.
 */
export interface HostSource {
  hostId: string | null;
  label: string;
  state: 'live' | 'cached' | 'loading' | 'failed' | 'offline';
  /** When `threads` was read; null when nothing was. */
  at: string | null;
  threads: Thread[];
  /** That machine's agents, for the rows' marks; null while not known on this device. */
  agents?: AgentMarkInfo[] | null;
}

export interface MergedModel {
  groups: Array<{ key: string; label: string; items: Array<{ thread: Thread; hostId: string | null }> }>;
  /** Threads the person marked done, together at the bottom under one fold. */
  done: Array<{ thread: Thread; hostId: string | null }>;
  count: number;
  /** Machines not read yet, unreachable or failing, in the order given: the list says so rather than leaving them out. */
  notes: HostSource[];
}

/**
 * Every machine's threads in one list, by what is going on, as the activity view orders them.
 * Team members stay under their lead, as in each machine's own list. Thread ids are UUIDs, so the
 * one open on screen cannot be mistaken for a thread of another machine.
 */
export function buildMerged(sources: HostSource[], search: string, now: Date, selectedId: string | null): MergedModel {
  const owner = new Map<Thread, string | null>();
  const all: Thread[] = [];
  for (const source of sources) {
    const ids = new Set(source.threads.map((t) => t.id));
    for (const thread of source.threads) {
      if (thread.coordination && thread.coordination.rootId !== thread.id && ids.has(thread.coordination.rootId)) continue;
      owner.set(thread, source.hostId);
      all.push(thread);
    }
  }
  const activity = buildActivity(all, search, now, selectedId);
  return {
    groups: activity.groups.map((g) => ({ key: g.key, label: g.label, items: g.threads.map((thread) => ({ thread, hostId: owner.get(thread) ?? null })) })),
    done: activity.done.map((thread) => ({ thread, hostId: owner.get(thread) ?? null })),
    count: activity.count,
    // A remembered list being refreshed reads as it is; one that cannot be refreshed says so.
    notes: sources.filter((s) => s.state === 'loading' || s.state === 'failed' || s.state === 'offline'),
  };
}
