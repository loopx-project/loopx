import type { TurnGroup } from '../timeline';
import type { ClassifiedLoopTask } from './supervision';

export interface TimelineOverlayEntry {
  key: string;
  at: string;
  atMs: number;
  item: ClassifiedLoopTask;
}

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

/** Anchor each existing task once at creation, even when its status changes. */
export function interleaveTimelineOverlays(
  groups: readonly TurnGroup[],
  tasks: readonly ClassifiedLoopTask[],
): TimelineOverlayPlan {
  const rawItems: TimelineOverlayEntry[] = [];
  for (const classified of tasks) {
    const at = classified.task.createdAt || classified.task.updatedAt || '';
    const parsed = parseIsoMs(at);
    const atMs = parsed ?? Number.MAX_SAFE_INTEGER;
    // Pending approvals are resolved in one place: the conversation's action panel.
    if (classified.task.status === 'awaiting_approval') continue;
    rawItems.push({
      key: `dispatch:${classified.task.id}`,
      at,
      atMs,
      item: classified,
    });
  }

  if (rawItems.length === 0) {
    return { beforeFirst: [], afterGroup: new Map() };
  }

  rawItems.sort((a, b) => a.atMs - b.atMs || a.key.localeCompare(b.key));

  if (groups.length === 0) {
    return {
      beforeFirst: rawItems,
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
    afterGroup.set(groups.length - 1, rawItems);
    return { beforeFirst: [], afterGroup };
  }

  const beforeFirst: TimelineOverlayEntry[] = [];
  const afterGroup = new Map<number, TimelineOverlayEntry[]>();

  for (const item of rawItems) {
    if (item.atMs === Number.MAX_SAFE_INTEGER) {
      const tailIdx = groups.length - 1;
      const bucket = afterGroup.get(tailIdx) ?? [];
      bucket.push(item);
      afterGroup.set(tailIdx, bucket);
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
      beforeFirst.push(item);
    } else {
      const bucket = afterGroup.get(targetIdx) ?? [];
      bucket.push(item);
      afterGroup.set(targetIdx, bucket);
    }
  }

  return { beforeFirst, afterGroup };
}
