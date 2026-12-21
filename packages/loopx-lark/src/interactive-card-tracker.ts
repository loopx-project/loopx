import type { RenderedFeishuCard } from "./card-kit.ts";
import {
  type CardActionEvent, type LarkApprovalDecision, type LarkInputSubmission, type LarkPermissionOption, type LarkUserQuestion,
  approvalCardOptions, approvalOptionLabel, buildInputCard, buildResolvedApprovalCard, buildResolvedInputCard, decodeInteractiveCardIntent, extractInputFormPicks,
} from "./interactive-card-protocol.ts";

const MAX_BOUNDED_CACHE = 500;
const RECENT_CLOSED_TTL_MS = 10 * 60_000;
export const DEFAULT_HANDLED_CARD_ACTION_TTL_MS = 24 * 60 * 60_000;

function trimBoundedMap<T>(map: Map<string, T>, limit = MAX_BOUNDED_CACHE): void {
  while (map.size > limit) {
    const first = map.keys().next().value;
    if (first === undefined) break;
    map.delete(first);
  }
}

export interface LarkHandledCardActionStore {
  load?: () => Record<string, number> | ReadonlyMap<string, number> | null | undefined;
  save: (entries: Record<string, number>) => void;
}

export interface TrackedApprovalCard {
  approvalId: string; threadId: string; turnId: string; threadTitle: string; title: string;
  options: LarkPermissionOption[]; cardMessageId: string | null; sending: Promise<void>;
  resolvedLocally: boolean; closed: boolean; at: number;
}

export interface TrackedInputCard {
  inputId: string; threadId: string; turnId: string; threadTitle: string; title: string;
  kind: "question" | "plan"; plan?: string; questions: LarkUserQuestion[];
  cardMessageId: string | null; sending: Promise<void>; resolvedLocally: boolean; closed: boolean; at: number;
}

export interface RecentlyClosedCard { kind: "approval" | "input"; threadId: string; label: string; at: number; }
export interface FallbackPendingApproval {
  approvalId: string; threadId: string; threadTitle: string; title: string; options: LarkPermissionOption[];
}

export interface LarkInteractiveCardHost {
  handledActionStore?: LarkHandledCardActionStore;
  handledActionTtlMs?: number;
  now?: () => number;
  isStopped?: () => boolean;
  threadUrl?: (threadId: string) => string | null | undefined;
  resolveApproval: (approvalId: string, decision: LarkApprovalDecision) => boolean;
  findLiveApproval?: (approvalId: string) => FallbackPendingApproval | null;
  answerInput: (inputId: string, submission: LarkInputSubmission) => boolean | { rejectedReason: string };
  updateCard: (messageId: string, card: RenderedFeishuCard, callbackToken?: string) => Promise<void>;
  onReplyStale?: (params: { replyMessageId: string; kind: "approval" | "input"; threadId: string; threadTitle: string }) => Promise<void>;
  onReplyInputRejected?: (params: { replyMessageId: string; reason: string; threadId: string; threadTitle: string }) => Promise<void>;
  onReactDone?: (replyMessageId: string) => void;
}

export class LarkInteractiveCardTracker {
  readonly approvals = new Map<string, TrackedApprovalCard>();
  readonly inputs = new Map<string, TrackedInputCard>();
  readonly cardIndex = new Map<string, { kind: "approval" | "input"; id: string }>();
  readonly recentlyClosed = new Map<string, RecentlyClosedCard>();
  private readonly handledActions = new Map<string, number>();
  private readonly serialByMessage = new Map<string, Promise<void>>();
  private readonly host: LarkInteractiveCardHost;

  constructor(host: LarkInteractiveCardHost) {
    this.host = host;
    this.hydrateHandledActions();
  }

  private now(): number { return this.host.now?.() ?? Date.now(); }
  private handledActionTtlMs(): number { return this.host.handledActionTtlMs ?? DEFAULT_HANDLED_CARD_ACTION_TTL_MS; }

  private hydrateHandledActions(): void {
    const loader = this.host.handledActionStore?.load;
    if (!loader) return;
    let raw: Record<string, number> | ReadonlyMap<string, number> | null | undefined;
    try { raw = loader(); } catch { return; }
    if (!raw) return;
    const cutoff = this.now() - this.handledActionTtlMs();
    const pairs: Array<[string, number]> =
      raw instanceof Map
        ? [...raw.entries()]
        : typeof raw === "object"
          ? Object.entries(raw).filter(([, ts]) => typeof ts === "number" && Number.isFinite(ts))
          : [];
    pairs
      .filter(([key, ts]) => Boolean(key) && ts >= cutoff)
      .sort((a, b) => a[1] - b[1])
      .slice(-MAX_BOUNDED_CACHE)
      .forEach(([key, ts]) => this.handledActions.set(key, ts));
  }

  private pruneHandledActions(): void {
    const cutoff = this.now() - this.handledActionTtlMs();
    for (const [key, ts] of this.handledActions) if (ts < cutoff) this.handledActions.delete(key);
    trimBoundedMap(this.handledActions);
  }

  private persistHandledActions(): void {
    try { this.host.handledActionStore?.save(Object.fromEntries(this.handledActions)); } catch { /* fail open */ }
  }

  bindCardMessage(messageId: string, kind: "approval" | "input", id: string): void {
    this.cardIndex.set(messageId, { kind, id });
    trimBoundedMap(this.cardIndex);
  }

  recordRecentlyClosed(messageId: string, kind: "approval" | "input", threadId: string, label: string): void {
    this.pruneRecentlyClosed();
    this.recentlyClosed.set(messageId, { kind, threadId, label, at: this.now() });
    trimBoundedMap(this.recentlyClosed);
  }

  getRecentlyClosed(messageId: string): RecentlyClosedCard | undefined {
    this.pruneRecentlyClosed();
    return this.recentlyClosed.get(messageId);
  }

  pruneRecentlyClosed(): void {
    const cutoff = this.now() - RECENT_CLOSED_TTL_MS;
    for (const [msgId, entry] of this.recentlyClosed) if (entry.at < cutoff) this.recentlyClosed.delete(msgId);
  }

  markActionHandled(dedupKey: string): void {
    this.pruneHandledActions();
    this.handledActions.set(dedupKey, this.now());
    trimBoundedMap(this.handledActions);
    this.persistHandledActions();
  }

  hasHandledAction(dedupKey: string): boolean {
    this.pruneHandledActions();
    return this.handledActions.has(dedupKey);
  }

  clear(): void {
    for (const item of this.approvals.values()) item.closed = true;
    for (const item of this.inputs.values()) item.closed = true;
    this.approvals.clear();
    this.inputs.clear();
    this.cardIndex.clear();
    this.recentlyClosed.clear();
    this.handledActions.clear();
    this.serialByMessage.clear();
  }

  enqueueCardMessageAction(messageId: string, work: () => Promise<void>): Promise<void> {
    const previous = this.serialByMessage.get(messageId) ?? Promise.resolve();
    const next = previous.catch(() => undefined).then(work);
    this.serialByMessage.set(messageId, next);
    return next.finally(() => {
      if (this.serialByMessage.get(messageId) === next) this.serialByMessage.delete(messageId);
    });
  }

  async completeApproval(
    tracked: TrackedApprovalCard,
    decision: LarkApprovalDecision,
    outcome: "approved" | "denied" | "cancelled",
    label: string,
    replyMessageId?: string,
    callbackToken?: string,
  ): Promise<void> {
    tracked.resolvedLocally = true;
    const ok = this.host.resolveApproval(tracked.approvalId, decision);
    tracked.closed = true;
    this.approvals.delete(tracked.approvalId);
    await tracked.sending.catch(() => undefined);
    if (tracked.cardMessageId) {
      this.cardIndex.delete(tracked.cardMessageId);
      this.recordRecentlyClosed(tracked.cardMessageId, "approval", tracked.threadId, ok ? `已${outcome === "approved" ? "批准" : "拒绝"}` : "已在网页端处理");
      await this.host.updateCard(
        tracked.cardMessageId,
        buildResolvedApprovalCard({
          threadTitle: tracked.threadTitle,
          title: tracked.title,
          outcome: ok ? outcome : "web",
          chosenLabel: ok ? label : undefined,
          threadUrl: this.host.threadUrl?.(tracked.threadId) ?? undefined,
        }),
        callbackToken,
      );
    }
    if (replyMessageId) {
      this.host.onReactDone?.(replyMessageId);
      if (!ok) await this.host.onReplyStale?.({ replyMessageId, kind: "approval", threadId: tracked.threadId, threadTitle: tracked.threadTitle });
    }
  }

  async completeInput(
    tracked: TrackedInputCard,
    submission: LarkInputSubmission,
    outcome: "answered" | "cancelled",
    summary?: string,
    replyMessageId?: string,
    callbackToken?: string,
  ): Promise<boolean> {
    tracked.resolvedLocally = true;
    const verdict = this.host.answerInput(tracked.inputId, submission);
    if (typeof verdict === "object" && "rejectedReason" in verdict) {
      tracked.resolvedLocally = false;
      await this.rejectInput(tracked, verdict.rejectedReason, replyMessageId, callbackToken);
      return false;
    }
    const ok = verdict === true;
    tracked.closed = true;
    this.inputs.delete(tracked.inputId);
    await tracked.sending.catch(() => undefined);
    if (tracked.cardMessageId) {
      this.cardIndex.delete(tracked.cardMessageId);
      this.recordRecentlyClosed(tracked.cardMessageId, "input", tracked.threadId, ok ? (outcome === "answered" ? "已回答" : "已取消") : "已在网页端处理");
      await this.host.updateCard(
        tracked.cardMessageId,
        buildResolvedInputCard({
          threadTitle: tracked.threadTitle,
          title: tracked.title || tracked.questions[0]?.question || "待回答问题",
          outcome: ok ? outcome : "web",
          answerSummary: ok ? summary : undefined,
          threadUrl: this.host.threadUrl?.(tracked.threadId) ?? undefined,
        }),
        callbackToken,
      );
    }
    if (replyMessageId) {
      this.host.onReactDone?.(replyMessageId);
      if (!ok) await this.host.onReplyStale?.({ replyMessageId, kind: "input", threadId: tracked.threadId, threadTitle: tracked.threadTitle });
    }
    return true;
  }

  async rejectInput(tracked: TrackedInputCard, reason: string, replyMessageId?: string, callbackToken?: string): Promise<void> {
    if (replyMessageId) {
      await this.host.onReplyInputRejected?.({ replyMessageId, reason, threadId: tracked.threadId, threadTitle: tracked.threadTitle });
      return;
    }
    if (!tracked.cardMessageId || tracked.closed) return;
    await this.host.updateCard(
      tracked.cardMessageId,
      buildInputCard({
        inputId: tracked.inputId,
        threadId: tracked.threadId,
        threadTitle: tracked.threadTitle,
        title: tracked.title,
        kind: tracked.kind,
        plan: tracked.plan,
        questions: tracked.questions,
        threadUrl: this.host.threadUrl?.(tracked.threadId) ?? undefined,
        error: reason,
      }),
      callbackToken,
    );
  }

  closeTrackedApproval(tracked: TrackedApprovalCard, outcome: "web" | "ended", chosenLabel?: string): void {
    if (tracked.closed) return;
    tracked.closed = true;
    this.approvals.delete(tracked.approvalId);
    if (tracked.resolvedLocally) return;
    const label = outcome === "ended" ? "已结束" : "已在网页端处理";
    void tracked.sending.catch(() => undefined).then(async () => {
      if (this.host.isStopped?.() || !tracked.cardMessageId) return;
      this.cardIndex.delete(tracked.cardMessageId);
      this.recordRecentlyClosed(tracked.cardMessageId, "approval", tracked.threadId, label);
      await this.host.updateCard(
        tracked.cardMessageId,
        buildResolvedApprovalCard({
          threadTitle: tracked.threadTitle,
          title: tracked.title,
          outcome,
          chosenLabel,
          threadUrl: this.host.threadUrl?.(tracked.threadId) ?? undefined,
        }),
      );
    });
  }

  closeTrackedInput(tracked: TrackedInputCard, outcome: "web" | "ended", answerSummary?: string): void {
    if (tracked.closed) return;
    tracked.closed = true;
    this.inputs.delete(tracked.inputId);
    if (tracked.resolvedLocally) return;
    const label = outcome === "ended" ? "已结束" : "已在网页端处理";
    void tracked.sending.catch(() => undefined).then(async () => {
      if (this.host.isStopped?.() || !tracked.cardMessageId) return;
      this.cardIndex.delete(tracked.cardMessageId);
      this.recordRecentlyClosed(tracked.cardMessageId, "input", tracked.threadId, label);
      await this.host.updateCard(
        tracked.cardMessageId,
        buildResolvedInputCard({
          threadTitle: tracked.threadTitle,
          title: tracked.title,
          outcome,
          answerSummary,
          threadUrl: this.host.threadUrl?.(tracked.threadId) ?? undefined,
        }),
      );
    });
  }

  async settleInteractiveCardAction(action: CardActionEvent, canSettle?: () => boolean): Promise<boolean> {
    const dedupKey = `${action.messageId}:${action.actionId}`;
    if (this.hasHandledAction(dedupKey)) return true;

    // Consume stale or conflicting clicks without handing them to a host command.
    if (this.getRecentlyClosed(action.messageId)) return true;
    const intent = decodeInteractiveCardIntent(action, (id) => this.cardIndex.get(id));
    if (intent.kind === "other") return this.cardIndex.has(action.messageId);

    // The platform may deliver the click before the send process returns its message ID.
    const target = intent.kind === "approval" ? this.approvals.get(intent.approvalId) : this.inputs.get(intent.inputId);
    if (target?.cardMessageId === null) {
      await target.sending.catch(() => undefined);
      if (target.closed || target.cardMessageId !== action.messageId || this.hasHandledAction(dedupKey)) return true;
    }
    if (this.host.isStopped?.() || (canSettle && !canSettle())) return true;
    const binding = this.cardIndex.get(action.messageId);

    if (intent.kind === "approval") {
      if (binding && (binding.kind !== "approval" || binding.id !== intent.approvalId)) return true;
      const tracked = this.approvals.get(intent.approvalId);
      if (tracked && (tracked.closed || tracked.cardMessageId !== action.messageId)) return true;
      // After a restart the host can still have a live request without a tracked card.
      const live = tracked ?? this.host.findLiveApproval?.(intent.approvalId);
      if (!live) {
        this.markActionHandled(dedupKey);
        await this.host.updateCard(action.messageId, buildResolvedApprovalCard({ threadTitle: "会话", title: "审批操作", outcome: "web" }), action.token);
        return true;
      }
      const opt = approvalCardOptions(live.options).find((o) => o.optionId === intent.optionId);
      const cancel = intent.optionId === "__cancel__";
      if (live.approvalId !== intent.approvalId || (cancel ? live.options.length > 0 : !opt)) return true;

      this.markActionHandled(dedupKey);
      const decision: LarkApprovalDecision = cancel ? { cancelled: true } : { optionId: intent.optionId };
      const outcome = cancel ? "cancelled" : (opt?.kind || "").toLowerCase().startsWith("reject") ? "denied" : "approved";
      const label = opt ? approvalOptionLabel(opt) : undefined;
      if (tracked) {
        await this.completeApproval(tracked, decision, outcome, label ?? intent.optionId, undefined, action.token);
      } else {
        const ok = this.host.resolveApproval(intent.approvalId, decision);
        await this.host.updateCard(
          action.messageId,
          buildResolvedApprovalCard({
            threadTitle: live.threadTitle,
            title: live.title,
            outcome: ok ? outcome : "web",
            chosenLabel: label,
            threadUrl: this.host.threadUrl?.(live.threadId) ?? undefined,
          }),
          action.token,
        );
      }
      return true;
    }

    if (binding && (binding.kind !== "input" || binding.id !== intent.inputId)) return true;
    const tracked = this.inputs.get(intent.inputId);
    if (!tracked) {
      this.markActionHandled(dedupKey);
      await this.host.updateCard(action.messageId, buildResolvedInputCard({ threadTitle: "会话", title: "提问", outcome: "web" }), action.token);
      return true;
    }
    if (tracked.closed || tracked.cardMessageId !== action.messageId) return true;

    const settleInput = async (submission: LarkInputSubmission, outcome: "answered" | "cancelled", summary?: string) => {
      if (await this.completeInput(tracked, submission, outcome, summary, undefined, action.token)) this.markActionHandled(dedupKey);
    };

    if (intent.kind === "input_opt" || intent.kind === "input_custom") {
      // Only the single-question card emits these buttons. A form-only submit may omit q.
      const [q] = tracked.questions;
      if (!q || tracked.questions.length !== 1 || q.multiple || (intent.questionId && intent.questionId !== q.id)) return true;
      if (intent.kind === "input_opt") {
        const option = q.options.find((o) => o.value === intent.value);
        if (!option) return true;
        await settleInput({ answers: { [q.id]: [option.value] } }, "answered", option.label);
      } else {
        if ((!q.freeText && !q.customFieldId) || (intent.customFieldId && intent.customFieldId !== q.customFieldId)) return true;
        const field = q.customFieldId || q.id;
        await settleInput({ answers: intent.customText ? { [field]: [intent.customText] } : {} }, "answered", intent.customText || undefined);
      }
      return true;
    }
    if (intent.kind === "input_form") {
      const picks = extractInputFormPicks(tracked.questions, intent.formValue);
      const answers = Object.assign({}, ...picks.map((pick) => pick.values)) as Record<string, string[]>;
      await settleInput({ answers }, "answered", picks.map((p) => p.summary).filter(Boolean).join("；"));
      return true;
    }
    if (intent.kind === "input_cancel") {
      await settleInput({ cancelled: true }, "cancelled");
      return true;
    }
    return false;
  }
}
