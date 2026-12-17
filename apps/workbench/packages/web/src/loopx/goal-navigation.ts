import { emptyFilters, FILTERS_KEY, FILTERS_VERSION } from '@calli/ext-board/filters';
import type { WebHostStorage } from '@calli/extension-api/web';
import type { Thread } from '../api';
import type { LoopxGoal } from './status';
import { threadSummaries } from '../extensions/project';
import { goalOf } from './launch';

export const GOALS_BOARD_HASH = '#/board';

/** The disclosures of the in-place Goal reader. */
export const GOAL_SECTIONS = ['overview', 'steward', 'tasks', 'files', 'acceptance', 'conversations', 'research', 'reports', 'governance'] as const;
export type GoalSection = (typeof GOAL_SECTIONS)[number];
const goalSection = (value: string | null | undefined): GoalSection | null =>
  (GOAL_SECTIONS as readonly string[]).includes(value ?? '') ? value as GoalSection : null;

/** A Goal the overview should open, and the section a link named (the old page's tab, or `section=`). */
export interface GoalRequest {
  /** Local navigation only. Never serialize a managed receiver into a shared URL. */
  original?: import('./original-conversations').OriginalConversation;
  goalId: string | null;
  section?: GoalSection | null;
  reportId?: string | null;
  /** In-memory only. Do not put quoted text or machine-local thread IDs in Goal links. */
  stewardDraft?: { hostId: string | null; text: string; threadId?: string };
}

/** Legacy list and detail addresses have one successor; `#/goals/<id>/<tab>` keeps its tab as the section. */
export function legacyGoalRoute(hash: string): GoalRequest | null {
  if (hash === '#/goals' || hash === '#/goals/') return { goalId: null };
  if (!hash.startsWith('#/goals/')) return null;
  const [id, tab] = hash.slice('#/goals/'.length).split('?')[0].split('/');
  try { return { goalId: decodeURIComponent(id) || null, section: goalSection(tab) }; }
  catch { return { goalId: null }; }
}

/** The conversation board clears old narrowing so every bound conversation can appear. */
export function goalsBoardTarget(storage: WebHostStorage): string {
  storage.set(FILTERS_KEY, JSON.stringify({ ...emptyFilters(), goalOnly: true, v: FILTERS_VERSION }));
  return GOALS_BOARD_HASH;
}

export function goalConversations(goalId: string, threads: Thread[]): Thread[] {
  return threads.filter(thread => {
    const binding = goalOf(thread);
    return !thread.archivedAt && !thread.loopxInfo?.missing && binding?.handoff?.phase !== 'completed'
      && (binding?.goalId ?? thread.loopxInfo?.goalId) === goalId;
  }).sort((a, b) => {
    const left = a.updatedAt || a.createdAt || '';
    const right = b.updatedAt || b.createdAt || '';
    const delta = Date.parse(right) - Date.parse(left);
    return Number.isNaN(delta) ? right.localeCompare(left) : delta;
  });
}

/** Reading a Goal reuses its conversation; it never creates one or starts work. */
export function goalConversation(goalId: string, threads: Thread[], threadId?: string): Thread | null {
  const chats = goalConversations(goalId, threads);
  return (threadId === undefined ? chats[0] : chats.find(thread => thread.id === threadId)) ?? null;
}

/** Goal identity, and the section a link opened, survive reloads on the steward's in-place reader. */
export function goalOverviewHash(goalId: string | null, section?: GoalSection | null, reportId?: string | null): string {
  if (!goalId) return '#/steward?goals';
  const cleanReport = reportId?.trim() || null;
  const effectiveSection = section ?? (cleanReport ? 'reports' : null);
  return `#/steward?goal=${encodeURIComponent(goalId)}${effectiveSection ? `&section=${effectiveSection}` : ''}${cleanReport ? `&report=${encodeURIComponent(cleanReport)}` : ''}`;
}

export function goalOverviewRequest(hash: string): GoalRequest | null {
  const legacy = legacyGoalRoute(hash);
  if (legacy) return legacy;
  if (!hash.startsWith('#/steward?')) return null;
  const query = new URLSearchParams(hash.slice('#/steward?'.length));
  if (query.has('goal')) {
    const report = query.get('report')?.trim() || null;
    const section = goalSection(query.get('section')) ?? (report ? 'reports' : null);
    return {
      goalId: query.get('goal') || null,
      section,
      ...(report ? { reportId: report } : {}),
    };
  }
  return query.has('goals') ? { goalId: null } : null;
}

/** A Goal without a conversation belongs to the Core inventory, never an empty board. */
export function goalDestination(goalId: string | null, threads: Thread[]): { view: 'thread' | 'steward'; threadId: string | null; goalId: string | null } {
  const thread = goalId ? goalConversation(goalId, threads) : null;
  return { view: thread ? 'thread' : 'steward', threadId: thread?.id ?? null, goalId };
}

/** Use the board's own projection: archived, deleted and hidden team bindings are not cards. */
export function hasGoalConversations(goals: Pick<LoopxGoal, 'goalId'>[], threads: Thread[]): boolean {
  const ids = new Set(goals.map(goal => goal.goalId));
  return threadSummaries(threads, null).some(thread => thread.goal && ids.has(thread.goal.goalId));
}

export interface GoalDetailFocusState {
  threadId: string | null;
  goalId: string | null;
  section?: GoalSection | null;
  reportId?: string | null;
  seq?: number;
}

export interface GoalDetailsExpandedState {
  threadId: string;
  expanded: boolean;
  focusSeq?: number;
}

function goalFocusMatches(opts: {
  threadId: string;
  goalId: string;
  focus: GoalDetailFocusState | null;
  focusMatchesHost?: boolean;
}): boolean {
  return (
    (opts.focusMatchesHost ?? true) &&
    opts.focus?.threadId === opts.threadId &&
    opts.focus?.goalId === opts.goalId
  );
}

/** Explicit section deep links apply only to the matched host, conversation, and Goal. */
export function resolveGoalDetailsSection(opts: {
  threadId: string;
  goalId: string;
  focus: GoalDetailFocusState | null;
  focusMatchesHost?: boolean;
}): GoalSection | null {
  return goalFocusMatches(opts) ? (opts.focus?.section ?? null) : null;
}

/** Explicit report deep links apply only to the matched host, conversation, and Goal. */
export function resolveGoalDetailsReportId(opts: {
  threadId: string;
  goalId: string;
  focus: GoalDetailFocusState | null;
  focusMatchesHost?: boolean;
}): string | null {
  return goalFocusMatches(opts) ? (opts.focus?.reportId ?? null) : null;
}

/** Explicit Goal navigation overrides a prior remembered collapse once, while allowing later manual collapses. */
export function resolveGoalDetailsExpanded(opts: {
  threadId: string;
  goalId: string;
  detailAll?: boolean;
  remembered: GoalDetailsExpandedState | null;
  focus: GoalDetailFocusState | null;
  focusMatchesHost?: boolean;
}): boolean {
  if (opts.detailAll) return true;
  const focusMatches = goalFocusMatches(opts);
  const focusSeq = opts.focus?.seq ?? 0;
  if (
    opts.remembered?.threadId === opts.threadId &&
    (!focusMatches || (opts.remembered.focusSeq ?? 0) >= focusSeq)
  ) {
    return opts.remembered.expanded;
  }
  return focusMatches;
}
