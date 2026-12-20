import type { UserQuestion } from './adapters/types.js';
import type { Store } from './store.js';

export const MIRRORED_TURNS_SETTING_KEY = 'feishu.mirroredTurns';
export const MAX_MIRRORED_TURNS = 500;
const MAX_PARITY_CACHE = 500;

export interface SettledInteractionRecord {
  kind: 'approval' | 'input';
  id: string;
  threadId: string;
  cardMessageId: string | null;
  source: 'lark' | 'web' | 'ended';
  outcome: string;
  label: string;
  settledAt: number;
}

export type ActionClaimResult =
  | { status: 'proceed' }
  | { status: 'duplicate_action'; record: SettledInteractionRecord | null }
  | { status: 'already_settled'; record: SettledInteractionRecord };

export interface MirrorTargetDecision {
  targetMessageId: string;
  replyInThread: boolean;
  isTopicMirror: boolean;
}

export interface GoalThreadLike {
  title: string;
  loopx?: {
    goalId?: string;
    goalTitle?: string;
    goalMissing?: boolean;
    missing?: boolean;
  } | null;
  loopxInfo?: {
    goalId?: string;
    goalTitle?: string;
    missing?: boolean;
  } | null;
  external?: {
    loopx?: {
      goalId?: string;
      goalTitle?: string;
      goalMissing?: boolean;
      missing?: boolean;
    } | null;
  } | null;
  metadata?: {
    goalId?: string;
    goalTitle?: string;
    loopx?: {
      goalId?: string;
      goalTitle?: string;
    } | null;
  } | null;
}

function trimBoundedMap<T>(map: Map<string, T>, limit = MAX_PARITY_CACHE): void {
  while (map.size > limit) {
    const first = map.keys().next().value;
    if (first === undefined) break;
    map.delete(first);
  }
}

function clipText(text: string, max: number): string {
  const runes = [...text.replace(/\s+/g, ' ').trim()];
  if (runes.length <= max) return runes.join('');
  return `${runes.slice(0, Math.max(0, max - 1)).join('')}…`;
}

/**
 * Bidirectional Web <-> Lark parity ledger:
 * - Single-use idempotent action tracking for `(approvalId / inputId, actionId)` and `eventId`.
 * - Instant settled-state indexing across Lark and Web resolutions to refuse stale clicks cleanly.
 * - Restart-safe persisted mirrored-turn ledger so Web turns mirrored to Lark never duplicate.
 */
export class FeishuParityLedger {
  private readonly settledById = new Map<string, SettledInteractionRecord>();
  private readonly settledByCard = new Map<string, SettledInteractionRecord>();
  private readonly handledActions = new Map<string, number>();
  private readonly inFlightMirrors = new Set<string>();

  constructor(
    private readonly store: Store,
    private readonly maxMirroredTurns = MAX_MIRRORED_TURNS,
  ) {}

  private interactionKey(kind: 'approval' | 'input', id: string): string {
    return `${kind}:${id}`;
  }

  private actionKeys(params: {
    kind: 'approval' | 'input' | 'other';
    targetId: string;
    messageId: string;
    actionId: string;
    eventId?: string;
  }): string[] {
    const keys: string[] = [];
    if (params.eventId) keys.push(`ev:${params.eventId}`);
    if (params.messageId && params.actionId) keys.push(`msg:${params.messageId}:${params.actionId}`);
    if (params.kind !== 'other' && params.targetId && params.actionId) {
      keys.push(`act:${params.kind}:${params.targetId}:${params.actionId}`);
    }
    return keys;
  }

  /** Checks whether a card action is a redelivery or targets an already-settled approval/input. */
  checkCardAction(params: {
    kind: 'approval' | 'input' | 'other';
    targetId: string;
    messageId: string;
    actionId: string;
    eventId?: string;
  }): ActionClaimResult {
    const settled = (params.kind !== 'other' && params.targetId
      ? this.settledById.get(this.interactionKey(params.kind, params.targetId))
      : undefined)
      ?? (params.messageId ? this.settledByCard.get(params.messageId) : undefined)
      ?? null;

    for (const key of this.actionKeys(params)) {
      if (this.handledActions.has(key)) {
        return { status: 'duplicate_action', record: settled };
      }
    }
    if (settled && params.kind !== 'other') {
      return { status: 'already_settled', record: settled };
    }
    return { status: 'proceed' };
  }

  /** Marks an accepted/completed card action as handled so redeliveries are deduplicated cleanly. */
  markActionHandled(
    params: {
      kind: 'approval' | 'input' | 'other';
      targetId: string;
      messageId: string;
      actionId: string;
      eventId?: string;
    },
    now = Date.now(),
  ): void {
    for (const key of this.actionKeys(params)) {
      this.handledActions.set(key, now);
    }
    trimBoundedMap(this.handledActions, MAX_PARITY_CACHE * 2);
  }

  /** Records that an approval or user-input prompt is settled (from Lark, Web, or turn end). */
  markSettled(record: SettledInteractionRecord): void {
    const key = this.interactionKey(record.kind, record.id);
    this.settledById.set(key, record);
    trimBoundedMap(this.settledById);
    if (record.cardMessageId) {
      this.settledByCard.set(record.cardMessageId, record);
      trimBoundedMap(this.settledByCard);
    }
  }

  /** Links a card message ID to an already-settled interaction once async delivery finishes. */
  attachCardMessage(kind: 'approval' | 'input', id: string, cardMessageId: string): void {
    const existing = this.settledById.get(this.interactionKey(kind, id));
    if (!existing) return;
    existing.cardMessageId = cardMessageId;
    this.settledByCard.set(cardMessageId, existing);
    trimBoundedMap(this.settledByCard);
  }

  getSettledById(kind: 'approval' | 'input', id: string): SettledInteractionRecord | null {
    return this.settledById.get(this.interactionKey(kind, id)) ?? null;
  }

  getSettledByCard(cardMessageId: string): SettledInteractionRecord | null {
    return this.settledByCard.get(cardMessageId) ?? null;
  }

  pruneSettled(cutoffMs: number): void {
    for (const [k, rec] of this.settledById) {
      if (rec.settledAt < cutoffMs) this.settledById.delete(k);
    }
    for (const [k, rec] of this.settledByCard) {
      if (rec.settledAt < cutoffMs) this.settledByCard.delete(k);
    }
  }

  /** Stable restart-safe idempotency key for a mirrored turn result. */
  static mirrorKey(threadId: string, turnId: string | null | undefined, seq: number): string {
    return turnId ? `${threadId}:turn:${turnId}` : `${threadId}:seq:${seq}`;
  }

  private loadMirroredKeys(): string[] {
    const saved = this.store.hubSetting<{ keys?: unknown }>(MIRRORED_TURNS_SETTING_KEY, {});
    if (!Array.isArray(saved.keys)) return [];
    return saved.keys.filter((v): v is string => typeof v === 'string' && v.length > 0);
  }

  hasMirrored(key: string): boolean {
    if (this.inFlightMirrors.has(key)) return true;
    return this.loadMirroredKeys().includes(key);
  }

  /** Claims a mirror delivery key; returns false if already delivered or currently in flight. */
  beginMirror(key: string): boolean {
    if (this.hasMirrored(key)) return false;
    this.inFlightMirrors.add(key);
    return true;
  }

  /** Releases an in-flight mirror key and persists it on successful delivery. */
  finishMirror(key: string, succeeded: boolean): void {
    this.inFlightMirrors.delete(key);
    if (!succeeded) return;
    const keys = this.loadMirroredKeys().filter(k => k !== key);
    keys.push(key);
    const bounded = keys.length > this.maxMirroredTurns
      ? keys.slice(keys.length - this.maxMirroredTurns)
      : keys;
    this.store.saveHubSetting(MIRRORED_TURNS_SETTING_KEY, { keys: bounded });
  }
}

/**
 * Extracts a concise summary from `input.resolved` event payloads when answered on Workbench Web,
 * so the patched Lark card displays what was chosen.
 */
export function summarizeWebInputResolution(
  data: Record<string, unknown>,
  questions: readonly UserQuestion[],
): { outcome: 'web' | 'ended'; answerSummary?: string } {
  if (data.reason === 'ended') {
    return { outcome: 'ended' };
  }
  const answer = data.answer && typeof data.answer === 'object' && !Array.isArray(data.answer)
    ? (data.answer as Record<string, unknown>)
    : null;
  if (!answer) return { outcome: 'web' };
  if (answer.cancelled === true) {
    return { outcome: 'web', answerSummary: '已取消' };
  }
  const answers = answer.answers && typeof answer.answers === 'object' && !Array.isArray(answer.answers)
    ? (answer.answers as Record<string, unknown>)
    : null;
  if (!answers) return { outcome: 'web' };

  const parts: string[] = [];
  for (let i = 0; i < questions.length; i++) {
    const q = questions[i];
    const valuesRaw = answers[q.id] ?? (q.customFieldId ? answers[q.customFieldId] : undefined);
    const values = Array.isArray(valuesRaw) ? valuesRaw.map(String).filter(Boolean) : [];
    if (values.length === 0) continue;
    const labels = values.map(v => q.options.find(o => o.value === v)?.label ?? v);
    parts.push(questions.length > 1 ? `${i + 1}. ${labels.join('、')}` : labels.join('、'));
  }
  if (parts.length === 0) {
    const fallback = Object.values(answers)
      .flatMap(v => (Array.isArray(v) ? v.map(String) : []))
      .filter(Boolean);
    if (fallback.length > 0) parts.push(fallback.join('、'));
  }
  return parts.length > 0
    ? { outcome: 'web', answerSummary: clipText(parts.join('；'), 160) }
    : { outcome: 'web' };
}

/**
 * Resolves where a turn's approval/input/result should be delivered in Lark:
 * - Feishu-originated turns always answer their bound message (in-thread when bound to a topic).
 * - Web-originated turns mirror when `echoWeb === true` OR when bound to an opted-in Lark topic.
 */
export function resolveMirrorTarget(params: {
  quiet: boolean;
  boundMessageId?: string;
  echoWeb: boolean;
  lastLinkedMessageId: string | null;
  enrolledTopicRootMessageId: string | null;
}): MirrorTargetDecision | null {
  const isTopic = Boolean(params.enrolledTopicRootMessageId);
  if (params.boundMessageId) {
    return {
      targetMessageId: params.boundMessageId,
      replyInThread: isTopic,
      isTopicMirror: isTopic,
    };
  }
  if (params.quiet) return null;
  if (isTopic) {
    const target = params.lastLinkedMessageId ?? params.enrolledTopicRootMessageId!;
    return {
      targetMessageId: target,
      replyInThread: true,
      isTopicMirror: true,
    };
  }
  if (params.echoWeb && params.lastLinkedMessageId) {
    return {
      targetMessageId: params.lastLinkedMessageId,
      replyInThread: false,
      isTopicMirror: false,
    };
  }
  return null;
}

/** Extracts active LoopX Goal metadata from a ThreadView / thread metadata object. */
export function goalContextOf(
  thread: GoalThreadLike | null | undefined,
): { goalId: string; goalTitle: string | null } | null {
  if (!thread) return null;
  const candidates = [
    thread.loopx,
    thread.loopxInfo,
    thread.external?.loopx,
    thread.metadata?.loopx,
    thread.metadata,
  ];
  for (const goal of candidates) {
    if (!goal) continue;
    if ('goalMissing' in goal && goal.goalMissing === true) continue;
    if ('missing' in goal && goal.missing === true) continue;
    if (typeof goal.goalId !== 'string' || !goal.goalId.trim()) continue;
    return {
      goalId: goal.goalId.trim(),
      goalTitle: typeof goal.goalTitle === 'string' && goal.goalTitle.trim()
        ? goal.goalTitle.trim()
        : null,
    };
  }
  return null;
}

/**
 * Formats a thread title for `/list` and `/use` preserving Goal context without altering
 * non-Goal thread titles.
 */
export function formatGoalAwareThreadTitle(thread: GoalThreadLike): string {
  const baseTitle = thread.title || '未命名会话';
  const goal = goalContextOf(thread);
  if (!goal) return baseTitle;
  if (/^\[Goal\]/.test(baseTitle) || /^\[Goal:/.test(baseTitle)) return baseTitle;
  if (goal.goalTitle && goal.goalTitle !== baseTitle) {
    return `[Goal] ${clipText(goal.goalTitle, 14)} · ${baseTitle}`;
  }
  return `[Goal] ${baseTitle}`;
}

/** Returns a concise Goal context line for `/use` notices when switching to a Goal thread. */
export function formatGoalContextNote(thread: GoalThreadLike): string | null {
  const goal = goalContextOf(thread);
  if (!goal) return null;
  const label = goal.goalTitle ? `${goal.goalTitle}（\`${goal.goalId}\`）` : `\`${goal.goalId}\``;
  return `所属 Goal：${label}`;
}
