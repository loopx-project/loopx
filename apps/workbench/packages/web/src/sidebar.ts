/** How threads are arranged in the sidebar. Pure, so it can be tested directly. */
import type { Attention } from '@calli/extension-api';
import type { AgentInfo, ExternalSession, Section, Thread } from './api';
import { folderName } from './paths';
import { goalDisplayTitle } from './loopx/goal-summary';
import { goalOf, hasLinkedReceiver, isIsolatedGoalLink } from './loopx/launch';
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

const BARE_BRACE_TITLE_RE = /^[\s"'`]*[{}\[\]]+[\s"'`]*$/;
const PROTOCOL_JSON_TITLE_RE = /^\s*\{\s*"(?:ok|schema_version|goal_id|goal|turn_instance_id|activation_token|registry_path|runtime_root|request_id|event_type|type)"\s*:/;

function extractReadableProtocolTitle(raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed.startsWith('{')) return null;
  try {
    const parsed = JSON.parse(trimmed) as Record<string, unknown>;
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      const goal = parsed.goal && typeof parsed.goal === 'object' && !Array.isArray(parsed.goal)
        ? (parsed.goal as Record<string, unknown>)
        : null;
      for (const candidate of [goal?.display_name, goal?.title, parsed.goal_title, parsed.display_name, parsed.title, parsed.objective, parsed.goal_id, goal?.id]) {
        if (typeof candidate === 'string' && candidate.trim() && !/^loopx_[a-z0-9_]+_v\d+$/i.test(candidate.trim())) {
          return candidate.replace(/\s+/g, ' ').trim().slice(0, 80);
        }
      }
    }
  } catch {
    // Truncated JSON preview: fall back to targeted field extraction.
  }
  for (const key of ['goal_title', 'display_name', 'title', 'objective', 'goal_id', 'id']) {
    const match = new RegExp(`"${key}"\\s*:\\s*"((?:\\\\.|[^"\\\\])+)"`).exec(trimmed);
    if (!match) continue;
    const rawVal = match[1]!;
    if (/^loopx_[a-z0-9_]+_v\d+$/i.test(rawVal.trim())) continue;
    try {
      const decoded = (JSON.parse(`"${rawVal}"`) as string).replace(/\s+/g, ' ').trim();
      if (decoded) return decoded.slice(0, 80);
    } catch {
      const clean = rawVal.replace(/\s+/g, ' ').trim();
      if (clean) return clean.slice(0, 80);
    }
  }
  return null;
}

/** Sanitize raw protocol JSON envelopes or lone `{` titles for sidebar display without losing normal user titles. */
export function sanitizeSidebarTitle(
  rawTitle: string,
  opts?: { goalTitle?: string | null; goalId?: string | null; fallback?: string | null },
): string {
  const trimmed = (rawTitle ?? '').trim();
  const dirty = !trimmed
    || BARE_BRACE_TITLE_RE.test(trimmed)
    || (trimmed.startsWith('{') && trimmed.includes('loopx_start_goal_guided_v0'))
    || PROTOCOL_JSON_TITLE_RE.test(trimmed);
  if (!dirty) return trimmed;
  const goalTitle = opts?.goalTitle?.trim();
  if (goalTitle && !BARE_BRACE_TITLE_RE.test(goalTitle) && !PROTOCOL_JSON_TITLE_RE.test(goalTitle)) return goalTitle;
  const extracted = extractReadableProtocolTitle(trimmed);
  if (extracted) return extracted;
  const goalId = opts?.goalId?.trim();
  if (goalId) return goalId;
  return opts?.fallback?.trim() || trimmed;
}

/** A session that is not a thread yet, shaped as the list's rows: it mixes in by its time and
 *  its directory, and the row it becomes carries the session for importing on click. */
export function externalThreadRow(session: ExternalSession): Thread {
  const at = session.updatedAt ?? '';
  const folderFallback = session.cwd.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || session.cwd;
  return {
    id: `ext:${session.agent}:${session.sessionId}`,
    agent: session.agent,
    cwd: session.cwd,
    cwdReal: session.cwd,
    title: sanitizeSidebarTitle(session.title, {
      goalTitle: session.loopx?.goalTitle,
      goalId: session.loopx?.goalId,
      fallback: folderFallback,
    }),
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

/** Authoritative sidebar session mode determined strictly from binding/runtime data (never title or badges). */
export type SidebarSessionMode = 'managed' | 'attached' | 'ordinary';

/** Visual execution state tone applied to the left-column mode icon without altering its mode shape. */
export type SidebarSessionStateTone = 'waiting' | 'error' | 'running' | 'autocontinue' | 'idle';

/** Preserved real binding/runtime integrity state so incomplete, unknown, or unavailable bindings stay explicit. */
export type SidebarBindingStatus =
  | 'ordinary'
  | 'managed_bound'
  | 'managed_receiver_unverified'
  | 'handoff_incomplete'
  | 'launch_unconfirmed'
  | 'attached_core'
  | 'attached_workbench'
  | 'attached_unverified'
  | 'attached_detached'
  | 'goal_missing';

export interface SidebarSessionClassification {
  mode: SidebarSessionMode;
  stateTone: SidebarSessionStateTone;
  bindingStatus: SidebarBindingStatus;
  managed: boolean;
  autoContinue: boolean;
  handoffIncomplete: boolean;
  goalMissing: boolean;
}

export interface SidebarSessionRuntimeInput {
  receiver?: { activeTurnId?: string | null; continueGoal?: boolean; goalId: string } | null;
  canContinue?: boolean;
  offline?: boolean;
  isWaiting?: boolean;
  isError?: boolean;
  isRunning?: boolean;
}

export function sidebarGoalLink(thread: Thread) {
  const binding = thread.external ? null : goalOf(thread);
  const info = thread.external ? (thread.external.loopx ?? null) : (thread.loopxInfo ?? null);
  const goalMissing = Boolean(binding?.goalMissing || info?.missing);
  // A live summary can describe a replacement with the same id as a missing binding.
  const goalTitle = binding?.goalTitle?.trim() || (!goalMissing || info?.missing ? info?.goalTitle?.trim() : undefined);
  const isolated = isIsolatedGoalLink({ loopx: binding, loopxInfo: info });
  return { binding, info, goalMissing, isolated, goalTitle, goalId: binding?.goalId || info?.goalId };
}

function goalNeedsAttention(thread: Thread, needsYouGoals?: ReadonlySet<string>): boolean {
  if (!needsYouGoals?.size || thread.external) return false;
  const { goalId, isolated } = sidebarGoalLink(thread);
  return Boolean(!isolated && goalId && needsYouGoals.has(goalId));
}

/**
 * Classifies a sidebar thread row strictly from its authoritative LoopX binding (`thread.loopx`,
 * `thread.loopxInfo`, `thread.external?.loopx`) and verified runtime state. Never infers mode from
 * titles, list position, or absence of inline pills, and preserves incomplete/unverified/unavailable states.
 */
export function classifySidebarSession(
  thread: Thread,
  runtime: SidebarSessionRuntimeInput = {},
): SidebarSessionClassification {
  const { binding, info, goalMissing, isolated } = sidebarGoalLink(thread);
  const handoff = binding?.handoff;
  const launch = binding?.managedLaunch;
  const linked = hasLinkedReceiver(binding);
  const handoffIncomplete = Boolean(handoff && !linked);
  const launchUnconfirmed = Boolean(launch && (!launch.confirmed || !linked));
  const managed = !isolated && linked && Boolean(handoff || launch?.confirmed);
  const receiver = managed && runtime.receiver?.goalId === binding?.goalId ? runtime.receiver : null;
  const hasGoalBinding = Boolean(binding || info);

  const mode: SidebarSessionMode = managed ? 'managed' : hasGoalBinding ? 'attached' : 'ordinary';

  let bindingStatus: SidebarBindingStatus;
  if (!hasGoalBinding) {
    bindingStatus = 'ordinary';
  } else if (goalMissing) {
    bindingStatus = 'goal_missing';
  } else if (info?.instanceUnverified) {
    bindingStatus = 'attached_unverified';
  } else if (managed) {
    bindingStatus = receiver ? 'managed_bound' : 'managed_receiver_unverified';
  } else if (handoffIncomplete) {
    bindingStatus = 'handoff_incomplete';
  } else if (launchUnconfirmed) {
    bindingStatus = 'launch_unconfirmed';
  } else if (binding?.nativeHistory && binding.attachedAgentId === null) {
    bindingStatus = 'attached_detached';
  } else if (Boolean(binding?.attachedAgentId?.trim()) || binding?.basis === 'core' || info?.basis === 'core') {
    bindingStatus = 'attached_core';
  } else if (binding?.basis === 'content' || info?.basis === 'content') {
    bindingStatus = 'attached_unverified';
  } else if (binding?.basis === 'workbench' || info?.basis === 'workbench') {
    bindingStatus = 'attached_workbench';
  } else {
    bindingStatus = 'attached_unverified';
  }

  const isWaiting = !runtime.offline && Boolean(runtime.isWaiting);
  const isError = !runtime.offline && !isWaiting && Boolean(runtime.isError);
  const isRunning = !runtime.offline && !isWaiting && !isError && Boolean(runtime.isRunning || receiver?.activeTurnId);
  const autoContinue = Boolean(
    !runtime.offline && !isWaiting && !isError && !isRunning
    && receiver?.continueGoal === true && runtime.canContinue === true,
  );
  const stateTone: SidebarSessionStateTone = isWaiting
    ? 'waiting'
    : isError
      ? 'error'
      : isRunning
        ? 'running'
        : autoContinue
          ? 'autocontinue'
          : 'idle';

  return { mode, stateTone, bindingStatus, managed, autoContinue, handoffIncomplete, goalMissing };
}

/** Classifies a Core-discovered managed original session row in the sidebar. */
export function classifySidebarOriginal(
  row: { activeTurnId?: string | null; continueGoal?: boolean; status?: string | null },
  opts: { canContinue?: boolean; offline?: boolean } = {},
): SidebarSessionClassification {
  const isRunning = !opts.offline && Boolean(row.activeTurnId);
  const isError = !opts.offline && !isRunning && (row.status === 'failed' || row.status === 'error');
  const autoContinue = Boolean(!opts.offline && !isRunning && !isError && row.continueGoal === true && opts.canContinue === true);
  const stateTone: SidebarSessionStateTone = isError
    ? 'error'
    : isRunning
      ? 'running'
      : autoContinue
        ? 'autocontinue'
        : 'idle';
  return {
    mode: 'managed',
    stateTone,
    bindingStatus: 'managed_bound',
    managed: true,
    autoContinue,
    handoffIncomplete: false,
    goalMissing: false,
  };
}

export interface HostedLoop {
  thread: Thread;
  hostId: string | null;
}

export interface LoopGoalGroup {
  key: string;
  goalId: string;
  hostId: string | null;
  title: string;
  editableTitle: string;
  available: boolean;
  isolated: boolean;
  hasOriginals: boolean;
  items: HostedLoop[];
}

/** Partition the existing activity order without joining hosts or inferring a Goal from a title or cwd. */
export function groupLoopsByGoal(items: readonly HostedLoop[], goals: readonly { goalId: string; title: string }[] = [], managedGoals: ReadonlyMap<string, string> = new Map()): LoopGoalGroup[] {
  const directory = new Map(goals.map(goal => [goal.goalId, goal.title.trim() || goal.goalId]));
  const groups = new Map<string, LoopGoalGroup>();
  const currentKey = (hostId: string | null, goalId: string) => JSON.stringify(['goal', hostId, goalId, false]);
  for (const item of items) {
    const { thread, hostId } = item;
    const { binding, goalId, goalTitle, isolated } = sidebarGoalLink(thread);
    if (!goalId) continue;
    // Several retired instances can share an ID. Without an instance, only the thread is known.
    const instance = binding?.goalInstanceId;
    const key = isolated
      ? JSON.stringify(['goal', hostId, goalId, true, instance || null, instance ? null : thread.id])
      : currentKey(hostId, goalId);
    const name = !isolated && directory.get(goalId);
    let group = groups.get(key);
    if (!group) {
      const hasOriginals = !hostId && !isolated && managedGoals.has(goalId);
      const editableTitle = goalDisplayTitle(name || (hasOriginals && managedGoals.get(goalId)) || goalTitle || goalId);
      group = {
        key, goalId, hostId, isolated, hasOriginals, available: Boolean(name),
        title: editableTitle, editableTitle, items: [],
      };
      groups.set(key, group);
    }
    group.items.push(item);
  }
  for (const [goalId, label] of managedGoals) {
    const key = currentKey(null, goalId);
    if (groups.has(key)) continue;
    const title = goalDisplayTitle(directory.get(goalId) || label || goalId);
    groups.set(key, { key, goalId, hostId: null, available: directory.has(goalId),
      isolated: false, hasOriginals: true, title, editableTitle: title, items: [] });
  }
  const counts = new Map<string, number>();
  for (const group of groups.values()) {
    // A reused ID cannot distinguish saved chats from the current Goal. Keep the cue before any truncation.
    if (group.isolated && groups.get(currentKey(group.hostId, group.goalId))?.editableTitle === group.title) {
      group.title = t('sidebar.savedGoalChats', group.title);
    }
    counts.set(group.title, (counts.get(group.title) ?? 0) + 1);
  }
  for (const group of groups.values()) {
    if (counts.get(group.title)! > 1 && group.title !== group.goalId) group.title += ' · ' + group.goalId;
  }
  return [...groups.values()];
}

/** Separate explicitly stopped Goals from active/unknown Goals without hiding unknown or offline Goals. */
export function partitionLoopGoalGroups(
  groups: readonly LoopGoalGroup[],
  stoppedGoalIds: ReadonlySet<string>,
): { active: LoopGoalGroup[]; stopped: LoopGoalGroup[] } {
  if (!stoppedGoalIds.size) return { active: [...groups], stopped: [] };
  const active: LoopGoalGroup[] = [];
  const stopped: LoopGoalGroup[] = [];
  for (const group of groups) {
    if (group.available && stoppedGoalIds.has(group.goalId)) stopped.push(group);
    else active.push(group);
  }
  return { active, stopped };
}

export type SidebarKindFilter = 'all' | 'main' | 'ordinary';
export type SidebarTabKind = 'ordinary' | 'main';

/** Stored tab choice; legacy `'all'` or unknown values return null so `resolveSidebarTabKind` picks the right tab. */
export function savedKindFilter(value: string | null): SidebarTabKind | null {
  return value === 'main' || value === 'ordinary' ? value : null;
}

export function filterThreadsByKind(threads: Thread[], filter: SidebarKindFilter): Thread[] {
  if (filter === 'main') return threads.filter(isLoopxRow);
  if (filter === 'ordinary') return threads.filter((thread) => !isLoopxRow(thread));
  return threads;
}

/** Which of the two conversation tabs owns the selected thread (including nested forks, team members and dispatched tasks). */
export function threadSidebarKind(
  selectedId: string | null,
  rows: Thread[],
  opts?: {
    forks?: ReadonlyMap<string, ForkSubchatItem[]>;
    members?: ReadonlyMap<string, Thread[]>;
    dispatchedChildren?: ReadonlyMap<string, Thread[]>;
  },
): SidebarTabKind | null {
  if (!selectedId) return null;
  for (const row of rows) {
    if (
      row.id === selectedId ||
      (opts?.forks?.get(row.id)?.some((f) => f.thread.id === selectedId) ?? false) ||
      (opts?.members?.get(row.id)?.some((m) => m.id === selectedId) ?? false) ||
      (opts?.dispatchedChildren?.get(row.id)?.some((d) => d.id === selectedId) ?? false)
    ) {
      return isLoopxRow(row) ? 'main' : 'ordinary';
    }
  }
  return null;
}

/**
 * Resolves the active sidebar conversation tab (`main` = loop, `ordinary` = Chat) so the tabs stay
 * mutually exclusive while prioritizing `loop` by default unless the user stored an explicit tab
 * preference or opened an ordinary conversation.
 */
export function resolveSidebarTabKind(opts: {
  stored: SidebarTabKind | null;
  mainDraftActive?: boolean;
  selectedKind: SidebarTabKind | null;
  rows: Thread[];
}): SidebarTabKind {
  if (opts.stored) return opts.stored;
  if (opts.selectedKind) return opts.selectedKind;
  if (opts.mainDraftActive) return 'main';
  return 'main';
}

/**
 * Resolves whether the initial blank new-conversation canvas should start in loop creation mode.
 * Defaults to `true` on fresh root entry while preserving an explicit stored `'ordinary'` tab
 * preference, thread/draft deep-links, and demo/showcase modes.
 */
export function initialDraftMain(opts: {
  demo: boolean;
  showcase: boolean;
  hasStartThreadOrDraft: boolean;
  hash: string;
  storedKind: SidebarTabKind | null;
}): boolean {
  if (opts.demo || opts.showcase || opts.hasStartThreadOrDraft) return false;
  if (opts.hash.startsWith('#/thread/')) return false;
  return opts.storedKind !== 'ordinary';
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
  opts: {
    personalDirectory?: string | null;
    label: (cwd: string) => string;
    needsYouGoals?: ReadonlySet<string>;
    members?: ReadonlyMap<string, Thread[]>;
    forks?: ReadonlyMap<string, ForkSubchatItem[]>;
  },
): WorkspaceChip[] {
  const fold = (cwd: string) => (cwd.replace(/\/+$/, '') || '/');
  const stats = new Map<string, { count: number; latest: string; waiting: boolean; running: boolean; native: boolean; cwd: string }>();
  for (const thread of rows) {
    if (thread.doneAt || thread.scratch) continue;
    const { cwd, real } = projectDir(thread);
    if (!cwd) continue;
    const key = fold(real || cwd);
    const childList = opts.members?.get(thread.id) ?? [];
    const forkList = (opts.forks?.get(thread.id) ?? []).map((item) => item.thread).filter((f) => !f.doneAt);
    const waiting = Boolean(
      thread.waiting ||
      goalNeedsAttention(thread, opts.needsYouGoals) ||
      childList.some((c) => !c.doneAt && c.waiting) ||
      forkList.some((f) => f.waiting),
    );
    const running = !waiting && Boolean(
      thread.status === 'running' ||
      childList.some((c) => !c.doneAt && c.status === 'running') ||
      forkList.some((f) => f.status === 'running'),
    );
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
    const idx = primaries.findIndex((c) => c.key === active.key);
    if (idx >= 0) primaries.splice(idx, 1);
  }
  for (const chip of primaries) {
    if (out.length >= slots) break;
    out.push(chip);
  }
  return out;
}

export interface WorkspaceStripLayout {
  visible: WorkspaceChip[];
  hiddenPrimary: WorkspaceChip[];
  primary: WorkspaceChip[];
  secondary: WorkspaceChip[];
  hasMore: boolean;
  /** Only hidden real projects count toward "+N" so noise folders never inflate the trigger. */
  moreCount: number;
}

export function layoutWorkspaceStrip(chips: WorkspaceChip[], activeKey: string | null, slots: number): WorkspaceStripLayout {
  const primary = chips.filter((c) => c.primary);
  const secondary = chips.filter((c) => !c.primary);
  const visible = visibleWorkspaceChips(chips, activeKey, slots);
  const visibleKeys = new Set(visible.map((c) => c.key));
  const hiddenPrimary = primary.filter((c) => !visibleKeys.has(c.key));
  return {
    visible,
    hiddenPrimary,
    primary,
    secondary,
    hasMore: hiddenPrimary.length > 0 || secondary.length > 0,
    moreCount: hiddenPrimary.length,
  };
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
    forks?: ReadonlyMap<string, ForkSubchatItem[]>;
  },
): SidebarStatusPartition {
  const need: Thread[] = [];
  const working: Thread[] = [];
  const rest: Thread[] = [];
  const latestAt = (thread: Thread) => {
    let at = thread.updatedAt || thread.createdAt || '';
    for (const item of opts.forks?.get(thread.id) ?? []) {
      if (!item.thread.doneAt && item.thread.updatedAt > at) at = item.thread.updatedAt;
    }
    for (const child of opts.members?.get(thread.id) ?? []) {
      if (!child.doneAt && child.updatedAt > at) at = child.updatedAt;
    }
    return at;
  };

  for (const thread of threads) {
    if (thread.external) {
      rest.push(thread);
      continue;
    }
    const dispatched = opts.dispatchedChildren?.get(thread.id) ?? [];
    const team = (opts.members?.get(thread.id) ?? []).filter((c) => !c.doneAt);
    const activeForks = (opts.forks?.get(thread.id) ?? []).map((item) => item.thread).filter((f) => !f.doneAt);
    const forkWaiting = activeForks.some((f) => f.waiting || (f.status === 'error' && f.unread && f.id !== opts.selectedId));
    const forkRunning = activeForks.some((f) => f.status === 'running');
    const teamWaiting = team.some((c) => c.waiting);
    const childWaiting = dispatched.some((c) => c.waiting) || teamWaiting || forkWaiting;
    const childRunning = dispatched.some((c) => c.status === 'running') || team.some((c) => c.status === 'running') || forkRunning;

    if (thread.doneAt) {
      if (forkWaiting || teamWaiting) need.push(thread);
      else if (forkRunning) working.push(thread);
      else rest.push(thread);
      continue;
    }
    const goalWaiting = goalNeedsAttention(thread, opts.needsYouGoals);
    const unreadError = thread.status === 'error' && thread.unread && thread.id !== opts.selectedId;

    if (thread.waiting || childWaiting || goalWaiting || unreadError) {
      need.push(thread);
      continue;
    }

    if (thread.status === 'running' || childRunning) {
      working.push(thread);
      continue;
    }

    rest.push(thread);
  }

  const byRecentActivity = (a: Thread, b: Thread) => {
    const ta = latestAt(a);
    const tb = latestAt(b);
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
export function threadUrgency(t: Thread, selectedId: string | null): number | null {
  const attention = threadAttention(t, selectedId);
  if (attention) return isWait(attention) ? 0 : 1;
  if (t.status === 'running') return 2;
  return null;
}

/** Nested children under top-level topics that bubble priority and activity time in activity/merged views. */
export interface ActivityChildren {
  forks?: Map<string, ForkSubchatItem[]>;
  members?: Map<string, Thread[]>;
}

/** Active non-retired collaboration members grouped by their lead thread id. */
export function teamMembersByRoot(threads: Thread[]): Map<string, Thread[]> {
  const byLead = new Map<string, Thread[]>();
  for (const t of threads) {
    if (t.coordination && !t.coordination.retired && t.coordination.rootId !== t.id) {
      byLead.set(t.coordination.rootId, [...(byLead.get(t.coordination.rootId) ?? []), t]);
    }
  }
  return byLead;
}

/** Whether a fork branch should auto-open and peek in activity/merged views. */
export function isHotFork(thread: Thread, selectedId: string | null): boolean {
  if (thread.id === selectedId) return true;
  if (thread.doneAt) return false;
  return threadUrgency(thread, selectedId) !== null;
}

/** Whether a collaboration member should auto-open and peek in activity/merged views. */
export function isHotTeamMember(thread: Thread, selectedId: string | null): boolean {
  if (thread.id === selectedId) return true;
  if (thread.doneAt) return false;
  return isWait(threadAttention(thread, selectedId)) || thread.status === 'running';
}

/** Order branches for display: urgent first (waiting -> error/unread -> running), undone before done, newest first. */
export function compareBranches(a: Thread, b: Thread, selectedId: string | null): number {
  const ua = a.doneAt ? 99 : (threadUrgency(a, selectedId) ?? 99);
  const ub = b.doneAt ? 99 : (threadUrgency(b, selectedId) ?? 99);
  if (ua !== ub) return ua - ub;
  const da = Number(Boolean(a.doneAt));
  const db = Number(Boolean(b.doneAt));
  if (da !== db) return da - db;
  return b.updatedAt.localeCompare(a.updatedAt) || b.id.localeCompare(a.id);
}

export interface BranchSlice {
  forks: ForkSubchatItem[];
  team: Thread[];
  hiddenCount: number;
}

/**
 * In activity/merged views, an auto-opened topic drawer shows only the branches that need attention,
 * are running, or are currently open, folding quiet history behind a single "expand N more" row.
 */
export function sliceParallelBranches(
  forks: ForkSubchatItem[],
  team: Thread[],
  selectedId: string | null,
  peek: boolean,
): BranchSlice {
  const sortedForks = [...forks].sort((a, b) => compareBranches(a.thread, b.thread, selectedId));
  const sortedTeam = [...team].sort((a, b) => compareBranches(a, b, selectedId));
  if (!peek) return { forks: sortedForks, team: sortedTeam, hiddenCount: 0 };
  const hotForks = sortedForks.filter((f) => isHotFork(f.thread, selectedId));
  const hotTeam = sortedTeam.filter((m) => isHotTeamMember(m, selectedId));
  const total = sortedForks.length + sortedTeam.length;
  const hot = hotForks.length + hotTeam.length;
  if (hot > 0 && hot < total) {
    return { forks: hotForks, team: hotTeam, hiddenCount: total - hot };
  }
  return { forks: sortedForks, team: sortedTeam, hiddenCount: 0 };
}

/** Count threads needing user attention across top-level rows, nested forks, and waiting team members. */
export function sidebarAttentionCount(
  threads: Thread[],
  selectedId: string | null,
  children?: ActivityChildren,
): number {
  const ids = new Set<string>();
  for (const t of threads) {
    if (!t.doneAt && threadAttention(t, selectedId) !== null) ids.add(t.id);
    const { forks, waitingMembers } = bubblingChildren(t.id, selectedId, children);
    for (const f of forks) {
      if (threadAttention(f, selectedId) !== null) ids.add(f.id);
    }
    for (const m of waitingMembers) {
      ids.add(m.id);
    }
  }
  return ids.size;
}

/**
 * Non-done children that count toward a parent topic's priority and activity timestamp:
 * every undone fork/handoff/side-chat branch, plus collaboration members that are waiting on the user.
 */
function bubblingChildren(rootId: string, selectedId: string | null, children?: ActivityChildren): { forks: Thread[]; waitingMembers: Thread[] } {
  const forks = (children?.forks?.get(rootId) ?? [])
    .map((item) => item.thread)
    .filter((t) => !t.doneAt);
  const waitingMembers = (children?.members?.get(rootId) ?? [])
    .filter((m) => !m.doneAt && isWait(threadAttention(m, selectedId)));
  return { forks, waitingMembers };
}

function matchesWithChildren(thread: Thread, query: string, children?: ActivityChildren): boolean {
  if (!query) return true;
  const hit = (t: Thread) => t.title.toLowerCase().includes(query) || t.cwd.toLowerCase().includes(query);
  if (hit(thread)) return true;
  if (children?.forks?.get(thread.id)?.some((f) => hit(f.thread))) return true;
  if (children?.members?.get(thread.id)?.some(hit)) return true;
  return false;
}

/**
 * The list by what is going on, not by where a thread is filed. First the threads that want the
 * user or are at work: waiting for a response, then finished and not yet read, then running. After
 * them every other thread, newest first, under the day it last moved. Pins, sections and projects
 * play no part here. When nested forks or waiting team members exist under a topic, the parent
 * inherits their highest urgency and latest activity time so finished branches never stay buried.
 */
export function buildActivity(
  threads: Thread[],
  search: string,
  now: Date,
  selectedId: string | null,
  children?: ActivityChildren,
): ActivityModel {
  const query = search.trim().toLowerCase();
  const visible = query ? threads.filter((t) => matchesWithChildren(t, query, children)) : threads;

  const meta = new Map<string, { urgent: number | null; activityAt: string }>();
  for (const t of visible) {
    const { forks, waitingMembers } = bubblingChildren(t.id, selectedId, children);
    const urgents: number[] = [];
    if (!t.doneAt) {
      const own = threadUrgency(t, selectedId);
      if (own !== null) urgents.push(own);
    }
    let activityAt = t.updatedAt;
    for (const f of forks) {
      const u = threadUrgency(f, selectedId);
      if (u !== null) urgents.push(u);
      if (f.updatedAt > activityAt) activityAt = f.updatedAt;
    }
    for (const m of waitingMembers) {
      urgents.push(0);
      if (m.updatedAt > activityAt) activityAt = m.updatedAt;
    }
    meta.set(t.id, { urgent: urgents.length ? Math.min(...urgents) : null, activityAt });
  }

  // Finished threads leave the activity order for the bottom fold unless a nested branch needs attention now.
  const busy: Thread[] = [];
  const done: Thread[] = [];
  for (const t of visible) {
    if (t.doneAt && meta.get(t.id)!.urgent === null) done.push(t);
    else busy.push(t);
  }
  const newestActivity = (a: Thread, b: Thread) => {
    const atA = meta.get(a.id)!.activityAt;
    const atB = meta.get(b.id)!.activityAt;
    return atA < atB ? 1 : atA > atB ? -1 : 0;
  };

  const priority = busy
    .map((thread) => ({ thread, urgent: meta.get(thread.id)!.urgent ?? Infinity }))
    .filter((entry) => entry.urgent !== Infinity)
    .sort((a, b) => a.urgent - b.urgent || newestActivity(a.thread, b.thread))
    .map((entry) => entry.thread);

  const today = startOfDay(now);
  const ages: Array<{ key: string; label: string; within: number }> = [
    { key: 'today', label: t('sidebar.group.today'), within: 0 },
    { key: 'yesterday', label: t('sidebar.group.yesterday'), within: 1 },
    { key: 'week', label: t('sidebar.group.week'), within: 7 },
    { key: 'month', label: t('sidebar.group.month'), within: 30 },
    { key: 'older', label: t('sidebar.group.older'), within: Infinity },
  ];
  const undated = { key: 'undated', label: t('common.unknown') };
  const byAge = new Map<string, Thread[]>();
  for (const thread of busy.filter((t) => meta.get(t.id)!.urgent === null).sort(newestActivity)) {
    // Rounded: a day that a clock change made 23 or 25 hours long is still one day.
    const days = Math.round((today - startOfDay(new Date(meta.get(thread.id)!.activityAt))) / DAY_MS);
    const { key } = ages.find((a) => days <= a.within) ?? undated;
    byAge.set(key, [...(byAge.get(key) ?? []), thread]);
  }

  return {
    groups: [{ key: 'priority', label: t('sidebar.group.priority'), threads: priority }, ...[...ages, undated].map((a) => ({ key: a.key, label: a.label, threads: byAge.get(a.key) ?? [] }))].filter(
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
  groups: Array<{ key: string; label: string; items: HostedLoop[] }>;
  /** Threads the person marked done, together at the bottom under one fold. */
  done: HostedLoop[];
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
  const forks = new Map<string, ForkSubchatItem[]>();
  const members = new Map<string, Thread[]>();
  for (const source of sources) {
    for (const [rootId, items] of forkGroupsByRoot(source.threads)) {
      forks.set(rootId, [...(forks.get(rootId) ?? []), ...items]);
    }
    for (const [rootId, items] of teamMembersByRoot(source.threads)) {
      members.set(rootId, [...(members.get(rootId) ?? []), ...items]);
    }
    for (const thread of ownRows(source.threads)) {
      owner.set(thread, source.hostId);
      all.push(thread);
    }
  }
  const activity = buildActivity(all, search, now, selectedId, { forks, members });
  return {
    groups: activity.groups.map((g) => ({ key: g.key, label: g.label, items: g.threads.map((thread) => ({ thread, hostId: owner.get(thread) ?? null })) })),
    done: activity.done.map((thread) => ({ thread, hostId: owner.get(thread) ?? null })),
    count: activity.count,
    // A remembered list being refreshed reads as it is; one that cannot be refreshed says so.
    notes: sources.filter((s) => s.state === 'loading' || s.state === 'failed' || s.state === 'offline'),
  };
}
