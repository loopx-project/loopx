import type { DisplayTurn } from './goal-loop-turn';
import type { StewardSupervisionEventRecord } from '../api';
import { t } from '../i18n';
import type { TurnGroup } from '../timeline';
import { cleanReadableSummary, type ClassifiedLoopTask } from './supervision';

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

export interface FormattedPatrolEvent {
  headline: string;
  summary: string;
  technicalDetail: string | null;
  tone: 'neutral' | 'ok' | 'warn' | 'error';
}

const RAW_AGENT_REPORTED_RE = /\bagent_reported\b/i;

function sanitizePatrolLine(raw: string): string {
  return raw
    .replace(/\uFF08\s*agent_reported\s*\uFF09/gi, '')
    .replace(/\(\s*agent_reported\s*\)/gi, '')
    .replace(/^\s*agent_reported\s*[:\uFF1A\-—]?\s*/i, '')
    .replace(/\b(?:supervision_not_authorized|owner_revoked_in_loop|task_supervision_fenced)\b/g, (code) => {
      if (code === 'supervision_not_authorized') return t('mainConv.patrol.code.notAuthorized');
      if (code === 'owner_revoked_in_loop') return t('mainConv.patrol.code.ownerRevoked');
      return t('mainConv.patrol.code.taskFenced');
    })
    .replace(/\s+/g, ' ')
    .trim();
}

/**
 * Formats a supervision event into a readable localized headline + concise summary for the first line,
 * keeping raw protocol markers (like `agent_reported: ...`, `signature=...`, `actions=...`) tucked
 * inside the expandable technical detail section.
 */
export function formatPatrolEventDisplay(
  event: Pick<StewardSupervisionEventRecord, 'kind' | 'detail'>,
  taskTitle?: string | null,
): FormattedPatrolEvent {
  const raw = (event.detail ?? '').trim();
  const cleaned = cleanReadableSummary(raw) || raw;
  const sanitized = sanitizePatrolLine(cleaned);
  const title = taskTitle?.trim() || null;
  const hasRawTech =
    RAW_AGENT_REPORTED_RE.test(raw) ||
    /\b(?:actions=|signature=|status=|scopeKey=|supervision_not_authorized|owner_revoked_in_loop)/i.test(raw) ||
    sanitized !== raw;

  switch (event.kind) {
    case 'loop_supervision_resumed':
      return {
        headline: t('mainConv.patrol.headline.started'),
        summary: t('mainConv.patrol.summary.started'),
        technicalDetail: raw && raw !== t('mainConv.patrol.summary.started') ? raw : null,
        tone: 'ok',
      };
    case 'loop_supervision_paused':
      return {
        headline: t('mainConv.patrol.headline.paused'),
        summary: t('mainConv.patrol.summary.paused'),
        technicalDetail: raw && raw !== t('mainConv.patrol.summary.paused') ? raw : null,
        tone: 'neutral',
      };
    case 'supervision_grant_created':
      return {
        headline: t('mainConv.patrol.headline.started'),
        summary: t('mainConv.patrol.summary.grantCreated', title),
        technicalDetail: raw || null,
        tone: 'ok',
      };
    case 'supervision_grant_revoked':
      return {
        headline: t('mainConv.patrol.headline.paused'),
        summary: t('mainConv.patrol.summary.grantRevoked', title),
        technicalDetail: raw || null,
        tone: 'neutral',
      };
    case 'closeout_parsed':
      return {
        headline: t('mainConv.patrol.backgroundHandled'),
        summary: t('mainConv.patrol.summary.closeoutParsed', title),
        technicalDetail: raw || null,
        tone: 'neutral',
      };
    case 'review_accepted':
      return {
        headline: t('mainConv.patrol.headline.accepted'),
        summary:
          !sanitized || RAW_AGENT_REPORTED_RE.test(raw)
            ? t('mainConv.patrol.summary.accepted', title)
            : sanitized,
        technicalDetail: hasRawTech ? raw : null,
        tone: 'ok',
      };
    case 'review_pending_verification':
      return {
        headline: t('mainConv.patrol.headline.pendingVerify'),
        summary: t('mainConv.patrol.summary.pendingVerify', title),
        technicalDetail: raw && raw !== t('mainConv.patrol.summary.pendingVerify', title) ? raw : null,
        tone: 'warn',
      };
    case 'review_rework_sent':
    case 'review_rework_skipped':
    case 'review_commit_aborted':
      return {
        headline: t('mainConv.patrol.headline.rework'),
        summary: sanitized || raw,
        technicalDetail: hasRawTech ? raw : null,
        tone: 'warn',
      };
    case 'review_escalated':
      return {
        headline: t('mainConv.patrol.headline.escalated'),
        summary: sanitized || raw,
        technicalDetail: hasRawTech ? raw : null,
        tone: 'error',
      };
    case 'no_progress_detected':
    case 'transient_retry_exhausted':
    case 'auth_expired':
    case 'usage_limit':
    case 'permanent_error':
      return {
        headline: t('mainConv.patrol.headline.alert'),
        summary: sanitized || raw,
        technicalDetail: hasRawTech ? raw : null,
        tone: 'error',
      };
    case 'transient_retry_scheduled':
    case 'transient_retry_sent':
    case 'transient_retry_skipped':
      return {
        headline: t('mainConv.patrol.headline.retry'),
        summary: sanitized || raw,
        technicalDetail: hasRawTech ? raw : null,
        tone: 'neutral',
      };
    case 'free_text_question_detected':
      return {
        headline: t('mainConv.patrol.headline.question'),
        summary: sanitized || raw,
        technicalDetail: hasRawTech ? raw : null,
        tone: 'warn',
      };
    case 'periodic_patrol_summary': {
      const warnWords = t('mainConv.patrol.warnKeywords').split(',').map((w) => w.trim()).filter(Boolean);
      const isWarn =
        /\b(?:blocked|error|failed|escalated)\b/i.test(raw) ||
        warnWords.some((word) => sanitized.includes(word));
      return {
        headline: t('mainConv.patrol.headline.summary'),
        summary: sanitized || raw,
        technicalDetail: hasRawTech ? raw : null,
        tone: isWarn ? 'warn' : 'neutral',
      };
    }
    default:
      return {
        headline: t('mainConv.patrol.tag'),
        summary: sanitized || raw,
        technicalDetail: hasRawTech ? raw : null,
        tone: 'neutral',
      };
  }
}

export type TimelineOverlayEntry =
  | {
      kind: 'goal_turns';
      key: string;
      at: string;
      atMs: number;
      items: { turn: DisplayTurn; task?: ClassifiedLoopTask }[];
    }
  | {
      kind: 'plan';
      key: string;
      planId: string;
      gates?: DisplayTurn[];
      at: string;
      atMs: number;
      tasks: ClassifiedLoopTask[];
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
  kind: 'goal_turn' | 'plan' | 'dispatch' | 'patrol_substantive' | 'patrol_routine';
  key: string;
  at: string;
  atMs: number;
  orderRank: number;
  planId?: string;
  planTasks?: ClassifiedLoopTask[];
  gates?: DisplayTurn[];
  dispatch?: ClassifiedLoopTask;
  turn?: DisplayTurn;
  event?: StewardSupervisionEventRecord;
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
    } else if (item.kind === 'plan' && item.planId && item.planTasks) {
      out.push({
        kind: 'plan',
        key: item.key,
        planId: item.planId,
        at: item.at,
        atMs: item.atMs,
        tasks: item.planTasks,
        ...(item.gates && { gates: item.gates }),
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
 * Interleaves loop pending dispatch plans, dispatched tasks, and supervision patrol events into
 * `ThreadView`'s turn groups at their actual chronological creation/trigger positions so cards stay
 * anchored in place as the conversation continues instead of sticking to the bottom.
 */
export function interleaveTimelineOverlays(
  groups: readonly TurnGroup[],
  tasks: readonly ClassifiedLoopTask[],
  patrolEvents: readonly StewardSupervisionEventRecord[],
  turns: readonly DisplayTurn[] = [],
): TimelineOverlayPlan {
  const rawItems: RawOverlayItem[] = [];
  const pendingPlans = new Map<string, { at: string; atMs: number; tasks: ClassifiedLoopTask[] }>();

  const represented = new Set<string>();
  const planGates = new Map<string, DisplayTurn[]>();
  for (const turn of turns) {
    const task = turn.source === 'co_create' ? tasks.find(({ task }) =>
      turn.id === task.id || turn.id === `co_create:${task.id}` || turn.runId === task.id
      || (turn.threadId && turn.threadId === task.threadId)) : undefined;
    // Approval plans keep their original per-task overrides and cancellation actions.
    if (task?.task.status === 'awaiting_approval') {
      if (turn.status === 'needs_user' && turn.gate) {
        const planId = task.task.planId || task.task.id;
        const gates = planGates.get(planId) ?? [];
        gates.push(turn);
        planGates.set(planId, gates);
      }
      continue;
    }
    if (task) represented.add(task.task.id);
    const at = turn.startedAt || turn.updatedAt;
    rawItems.push({ kind: 'goal_turn', key: `goal-turn:${turn.id}`, turn, dispatch: task,
      at, atMs: parseIsoMs(at) ?? Number.MAX_SAFE_INTEGER, orderRank: 0 });
  }
  for (const classified of tasks) {
    if (represented.has(classified.task.id)) continue;
    const at = classified.task.createdAt || classified.task.updatedAt || '';
    const parsed = parseIsoMs(at);
    const atMs = parsed ?? Number.MAX_SAFE_INTEGER;
    if (classified.task.status === 'awaiting_approval') {
      const planId = classified.task.planId || classified.task.id;
      const existing = pendingPlans.get(planId);
      if (existing) {
        existing.tasks.push(classified);
        if (atMs < existing.atMs) {
          existing.at = at;
          existing.atMs = atMs;
        }
      } else {
        pendingPlans.set(planId, { at, atMs, tasks: [classified] });
      }
      continue;
    }
    rawItems.push({
      kind: 'dispatch',
      key: `dispatch:${classified.task.id}`,
      at,
      atMs,
      orderRank: 0,
      dispatch: classified,
    });
  }

  for (const [planId, group] of pendingPlans.entries()) {
    rawItems.push({
      kind: 'plan',
      key: `plan:${planId}`,
      planId,
      at: group.at,
      atMs: group.atMs,
      orderRank: 0,
      planTasks: group.tasks,
      gates: planGates.get(planId),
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

  rawItems.sort((a, b) => a.atMs - b.atMs || a.orderRank - b.orderRank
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
