import type { DisplayTurn } from './goal-loop-turn';
import type { TurnGroup } from '../timeline';
import type { ClassifiedLoopTask } from './supervision';

export type TimelineOverlayEntry =
  | {
      kind: 'goal_turns';
      key: string;
      at: string;
      atMs: number;
      items: { turn: DisplayTurn; task?: ClassifiedLoopTask }[];
    }
  | {
      kind: 'dispatch';
      key: string;
      at: string;
      atMs: number;
      item: ClassifiedLoopTask;
    };

export interface TimelineOverlayPlan {
  /** Entries that predate the first visible turn (or all entries when the thread has no turns yet). */
  beforeFirst: TimelineOverlayEntry[];
  /** Entries anchored immediately after the turn group at the given index in `groups`. */
  afterGroup: Map<number, TimelineOverlayEntry[]>;
}

function parseIsoMs(iso: string | null | undefined): number | null {
  if (!iso) return null;
  const ms = Date.parse(iso);
  return Number.isFinite(ms) ? ms : null;
}

/**
 * Earliest reliable wall-clock timestamp for a rendered turn group.
 * Prefers `user.at`, falling back to `work.startedAt`, `waiting.startedAt`, `stopped.startedAt`, or `actions.at`.
 */
export function turnGroupStartMs(group: TurnGroup): number | null {
  let earliest: number | null = null;
  for (const item of group.items) {
    let candidate: number | null = null;
    if (item.kind === 'user') candidate = parseIsoMs(item.at);
    else if (item.kind === 'work' || item.kind === 'waiting' || item.kind === 'stopped') {
      candidate = parseIsoMs(item.startedAt);
    } else if (item.kind === 'actions') {
      candidate = parseIsoMs(item.at);
    }
    if (candidate !== null && (earliest === null || candidate < earliest)) {
      earliest = candidate;
    }
  }
  return earliest;
}

interface RawOverlayItem {
  kind: 'goal_turn' | 'dispatch';
  key: string;
  at: string;
  atMs: number;
  dispatch?: ClassifiedLoopTask;
  turn?: DisplayTurn;
}

function coalesceSlot(raw: RawOverlayItem[]): TimelineOverlayEntry[] {
  const out: TimelineOverlayEntry[] = [];
  for (const item of raw) {
    if (item.kind === 'goal_turn' && item.turn) {
      const previous = out.at(-1);
      const completed = (turn: DisplayTurn) => turn.source === 'auto_turn' && turn.status === 'verified';
      const row = { turn: item.turn, task: item.dispatch };
      if (previous?.kind === 'goal_turns' && completed(item.turn) && completed(previous.items[0].turn)) {
        previous.items.push(row);
      } else {
        out.push({ kind: 'goal_turns', key: item.key, at: item.at, atMs: item.atMs, items: [row] });
      }
    } else if (item.kind === 'dispatch' && item.dispatch) {
      out.push({ kind: 'dispatch', key: item.key, at: item.at, atMs: item.atMs, item: item.dispatch });
    }
  }
  return out;
}

/** Anchor each existing task once at creation, even when its status changes. */
export function interleaveTimelineOverlays(
  groups: readonly TurnGroup[],
  tasks: readonly ClassifiedLoopTask[],
  turns: readonly DisplayTurn[] = [],
  parentThreadId?: string | null,
): TimelineOverlayPlan {
  const rawItems: RawOverlayItem[] = [];
  const represented = new Set<string>();
  const scopedTasks = parentThreadId ? tasks.filter(({ task }) =>
    !task.returnRoute?.parentThreadId || task.returnRoute.parentThreadId === parentThreadId) : tasks;
  for (const turn of turns) {
    const task = turn.source === 'co_create' ? scopedTasks.find(({ task }) =>
      turn.id === task.id || turn.id === `co_create:${task.id}` || turn.runId === task.id
      || (turn.threadId && turn.threadId === task.threadId)) : undefined;
    if (parentThreadId && turn.source === 'co_create'
      && (turn.parentThreadId ? turn.parentThreadId !== parentThreadId : !task)) continue;
    if (parentThreadId && (turn.phase === 'awaiting_approval'
      || ['task_plan', 'plan_approval', 'task'].includes(turn.gate?.kind ?? ''))
      && (turn.parentThreadId ? turn.parentThreadId !== parentThreadId : !task)) continue;
    if (task?.task.status === 'awaiting_approval') continue;
    if (task) represented.add(task.task.id);
    const at = turn.startedAt || turn.updatedAt;
    rawItems.push({ kind: 'goal_turn', key: `goal-turn:${turn.id}`, turn, dispatch: task,
      at, atMs: parseIsoMs(at) ?? Number.MAX_SAFE_INTEGER });
  }
  for (const classified of scopedTasks) {
    if (represented.has(classified.task.id)) continue;
    const at = classified.task.createdAt || classified.task.updatedAt || '';
    const parsed = parseIsoMs(at);
    const atMs = parsed ?? Number.MAX_SAFE_INTEGER;
    // Pending approvals are resolved in one place: the conversation's action panel.
    if (classified.task.status === 'awaiting_approval') continue;
    rawItems.push({
      kind: 'dispatch',
      key: `dispatch:${classified.task.id}`,
      at,
      atMs,
      dispatch: classified,
    });
  }

  if (rawItems.length === 0) {
    return { beforeFirst: [], afterGroup: new Map() };
  }

  rawItems.sort((a, b) => a.atMs - b.atMs
    || (a.turn && b.turn ? a.turn.turnNumber - b.turn.turnNumber : a.key.localeCompare(b.key)));

  if (groups.length === 0) {
    return {
      beforeFirst: coalesceSlot(rawItems),
      afterGroup: new Map(),
    };
  }

  // Build monotonic anchor timestamps for turns that carry timestamps.
  const anchors: Array<{ index: number; startMs: number }> = [];
  for (let i = 0; i < groups.length; i++) {
    const ms = turnGroupStartMs(groups[i]!);
    if (ms !== null) anchors.push({ index: i, startMs: ms });
  }

  // When no turn carries timestamps (e.g. legacy imported history without event timestamps),
  // anchor overlays cleanly after the last group so history remains chronological without dropping cards.
  if (anchors.length === 0) {
    const afterGroup = new Map<number, TimelineOverlayEntry[]>();
    afterGroup.set(groups.length - 1, coalesceSlot(rawItems));
    return { beforeFirst: [], afterGroup };
  }

  const beforeFirstRaw: RawOverlayItem[] = [];
  const afterGroupRaw = new Map<number, RawOverlayItem[]>();

  for (const item of rawItems) {
    if (item.atMs === Number.MAX_SAFE_INTEGER) {
      const tailIdx = groups.length - 1;
      const bucket = afterGroupRaw.get(tailIdx) ?? [];
      bucket.push(item);
      afterGroupRaw.set(tailIdx, bucket);
      continue;
    }

    // Find the latest anchored turn whose startMs <= item.atMs.
    let targetIdx = -1;
    for (const anchor of anchors) {
      if (anchor.startMs <= item.atMs) {
        targetIdx = anchor.index;
      } else {
        break;
      }
    }

    if (targetIdx < 0) {
      beforeFirstRaw.push(item);
    } else {
      const bucket = afterGroupRaw.get(targetIdx) ?? [];
      bucket.push(item);
      afterGroupRaw.set(targetIdx, bucket);
    }
  }

  const afterGroup = new Map<number, TimelineOverlayEntry[]>();
  for (const [idx, bucket] of afterGroupRaw.entries()) {
    afterGroup.set(idx, coalesceSlot(bucket));
  }

  return { beforeFirst: coalesceSlot(beforeFirstRaw), afterGroup };
}
