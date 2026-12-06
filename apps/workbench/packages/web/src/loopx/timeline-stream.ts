import type { StewardInlineCard, StewardSupervisionEventRecord } from '../api';
import type { TurnGroup } from '../timeline';
import type { ClassifiedLoopTask } from './supervision';

export type TimelinePlanCardData = Extract<StewardInlineCard, { kind: 'plan_approval' }>;

/**
 * Routine background patrol events that do not require user interruption.
 * Rendered as an ultra-light collapsed line (`> Handled in background`) instead of a full patrol card.
 */
const ROUTINE_PATROL_KINDS = new Set<string>([
  'supervision_grant_created',
  'supervision_grant_revoked',
  'closeout_parsed',
  'memory_recorded',
  'patrol_routine',
  'patrol_ok',
  'background_check',
  'tick_noop',
]);

export type PatrolEventSeverity = 'substantive' | 'routine';

export function classifyPatrolEvent(ev: Pick<StewardSupervisionEventRecord, 'kind'>): PatrolEventSeverity {
  return ROUTINE_PATROL_KINDS.has(ev.kind) ? 'routine' : 'substantive';
}

export type TimelineOverlayEntry =
  | {
      kind: 'plan_approval';
      key: string;
      at: string;
      atMs: number;
      plan: TimelinePlanCardData;
    }
  | {
      kind: 'dispatch';
      key: string;
      at: string;
      atMs: number;
      item: ClassifiedLoopTask;
    }
  | {
      kind: 'patrol_substantive';
      key: string;
      at: string;
      atMs: number;
      event: StewardSupervisionEventRecord;
    }
  | {
      kind: 'patrol_routine_group';
      key: string;
      at: string;
      atMs: number;
      events: StewardSupervisionEventRecord[];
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
  kind: 'plan_approval' | 'dispatch' | 'patrol_substantive' | 'patrol_routine';
  key: string;
  at: string;
  atMs: number;
  orderRank: number;
  plan?: TimelinePlanCardData;
  dispatch?: ClassifiedLoopTask;
  event?: StewardSupervisionEventRecord;
}

function coalesceSlot(raw: RawOverlayItem[]): TimelineOverlayEntry[] {
  const out: TimelineOverlayEntry[] = [];
  for (const item of raw) {
    if (item.kind === 'plan_approval' && item.plan) {
      out.push({
        kind: 'plan_approval',
        key: item.key,
        at: item.at,
        atMs: item.atMs,
        plan: item.plan,
      });
    } else if (item.kind === 'dispatch' && item.dispatch) {
      out.push({
        kind: 'dispatch',
        key: item.key,
        at: item.at,
        atMs: item.atMs,
        item: item.dispatch,
      });
    } else if (item.kind === 'patrol_substantive' && item.event) {
      out.push({
        kind: 'patrol_substantive',
        key: item.key,
        at: item.at,
        atMs: item.atMs,
        event: item.event,
      });
    } else if (item.kind === 'patrol_routine' && item.event) {
      const prev = out[out.length - 1];
      if (prev && prev.kind === 'patrol_routine_group') {
        prev.events.push(item.event);
        prev.at = item.at;
        prev.atMs = item.atMs;
      } else {
        out.push({
          kind: 'patrol_routine_group',
          key: `patrol-routine:${item.event.id}`,
          at: item.at,
          atMs: item.atMs,
          events: [item.event],
        });
      }
    }
  }
  return out;
}

/**
 * Interleaves loop dispatched tasks and supervision patrol events into `ThreadView`'s turn groups
 * at their actual chronological creation/trigger positions so cards stay anchored in place as the
 * conversation continues instead of sticking to the bottom.
 */
export function interleaveTimelineOverlays(
  groups: readonly TurnGroup[],
  tasks: readonly ClassifiedLoopTask[],
  patrolEvents: readonly StewardSupervisionEventRecord[],
  plans: readonly TimelinePlanCardData[] = [],
): TimelineOverlayPlan {
  const rawItems: RawOverlayItem[] = [];

  const plannedTaskIds = new Set<string>();
  for (const plan of plans) {
    for (const task of plan.tasks) {
      if (task.taskId) plannedTaskIds.add(task.taskId);
    }
    const at = plan.createdAt || '';
    const parsed = parseIsoMs(at);
    rawItems.push({
      kind: 'plan_approval',
      key: `plan:${plan.planId}`,
      at,
      atMs: parsed ?? Number.MAX_SAFE_INTEGER,
      orderRank: -1,
      plan,
    });
  }

  for (const classified of tasks) {
    // Tasks still inside an awaiting_approval plan card render inside TimelinePlanCard until approved.
    if (plannedTaskIds.has(classified.task.id)) continue;
    const at = classified.task.createdAt || classified.task.updatedAt || '';
    const parsed = parseIsoMs(at);
    rawItems.push({
      kind: 'dispatch',
      key: `dispatch:${classified.task.id}`,
      at,
      atMs: parsed ?? Number.MAX_SAFE_INTEGER,
      orderRank: 0,
      dispatch: classified,
    });
  }

  for (const ev of patrolEvents) {
    const detail = ev.detail.trim();
    if (!detail) continue;
    const at = ev.createdAt || '';
    const parsed = parseIsoMs(at);
    const severity = classifyPatrolEvent(ev);
    rawItems.push({
      kind: severity === 'routine' ? 'patrol_routine' : 'patrol_substantive',
      key: `patrol:${ev.id}`,
      at,
      atMs: parsed ?? Number.MAX_SAFE_INTEGER,
      orderRank: 1,
      event: ev,
    });
  }

  if (rawItems.length === 0) {
    return { beforeFirst: [], afterGroup: new Map() };
  }

  rawItems.sort((a, b) => a.atMs - b.atMs || a.orderRank - b.orderRank || a.key.localeCompare(b.key));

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

  const beforeRaw: RawOverlayItem[] = [];
  const afterRaw = new Map<number, RawOverlayItem[]>();

  for (const item of rawItems) {
    if (item.atMs === Number.MAX_SAFE_INTEGER) {
      const tailIdx = groups.length - 1;
      const bucket = afterRaw.get(tailIdx) ?? [];
      bucket.push(item);
      afterRaw.set(tailIdx, bucket);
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
      beforeRaw.push(item);
    } else {
      const bucket = afterRaw.get(targetIdx) ?? [];
      bucket.push(item);
      afterRaw.set(targetIdx, bucket);
    }
  }

  const afterGroup = new Map<number, TimelineOverlayEntry[]>();
  for (const [idx, list] of afterRaw.entries()) {
    afterGroup.set(idx, coalesceSlot(list));
  }

  return {
    beforeFirst: coalesceSlot(beforeRaw),
    afterGroup,
  };
}
