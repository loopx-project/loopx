import type { RenderedFeishuCard } from "./card-kit.ts";
import {
  type CardActionEvent, type LarkApprovalDecision, type LarkInputSubmission, type LarkPermissionOption, type LarkUserQuestion,
  approvalOptionLabel, buildInputCard, buildResolvedApprovalCard, buildResolvedInputCard, decodeInteractiveCardIntent, extractInputFormPicks,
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

  async settleInteractiveCardAction(action: CardActionEvent): Promise<boolean> {
    const dedupKey = `${action.messageId}:${action.actionId}`;
    if (this.hasHandledAction(dedupKey)) return true;

    const intent = decodeInteractiveCardIntent(action, (msgId) => this.cardIndex.get(msgId));
    if (intent.kind === "other") return false;

    if (intent.kind === "approval") {
      const tracked = this.approvals.get(intent.approvalId);
      this.markActionHandled(dedupKey);
      if (!tracked || tracked.closed) {
        const live = this.host.findLiveApproval?.(intent.approvalId) ?? null;
        if (!live) {
          if (!this.getRecentlyClosed(action.messageId)) {
            await this.host.updateCard(action.messageId, buildResolvedApprovalCard({ threadTitle: "会话", title: "审批操作", outcome: "web" }), action.token);
          }
          return true;
        }
        const decision: LarkApprovalDecision = intent.optionId === "__cancel__" ? { cancelled: true } : { optionId: intent.optionId };
        const ok = this.host.resolveApproval(intent.approvalId, decision);
        const opt = live.options.find((o) => o.optionId === intent.optionId);
        const outcome = !ok ? "web" : intent.optionId === "__cancel__" ? "cancelled" : (opt?.kind || "").toLowerCase().startsWith("reject") ? "denied" : "approved";
        await this.host.updateCard(
          action.messageId,
          buildResolvedApprovalCard({
            threadTitle: live.threadTitle,
            title: live.title,
            outcome,
            chosenLabel: opt ? approvalOptionLabel(opt) : undefined,
            threadUrl: this.host.threadUrl?.(live.threadId) ?? undefined,
          }),
          action.token,
        );
        return true;
      }
      const opt = tracked.options.find((o) => o.optionId === intent.optionId);
      const decision: LarkApprovalDecision = intent.optionId === "__cancel__" ? { cancelled: true } : { optionId: intent.optionId };
      const outcome = intent.optionId === "__cancel__" ? "cancelled" : (opt?.kind || "").toLowerCase().startsWith("reject") ? "denied" : "approved";
      await this.completeApproval(tracked, decision, outcome, opt ? approvalOptionLabel(opt) : intent.optionId, undefined, action.token);
      return true;
    }

    const settleInput = async (tracked: TrackedInputCard, submission: LarkInputSubmission, outcome: "answered" | "cancelled", summary?: string) => {
      if (await this.completeInput(tracked, submission, outcome, summary, undefined, action.token)) this.markActionHandled(dedupKey);
    };

    const goneInput = async () => {
      this.markActionHandled(dedupKey);
      if (!this.getRecentlyClosed(action.messageId)) {
        await this.host.updateCard(action.messageId, buildResolvedInputCard({ threadTitle: "会话", title: "提问", outcome: "web" }), action.token);
      }
    };

    const tracked = this.inputs.get(intent.inputId);
    if (!tracked || tracked.closed) {
      await goneInput();
      return true;
    }

    if (intent.kind === "input_opt") {
      const q = tracked.questions.find((item) => item.id === intent.questionId) ?? tracked.questions[0];
      if (!q) return true;
      const label = q.options.find((o) => o.value === intent.value)?.label ?? intent.value;
      await settleInput(tracked, { answers: { [q.id]: [intent.value] } }, "answered", label);
      return true;
    }
    if (intent.kind === "input_custom") {
      const q = tracked.questions.find((item) => item.id === intent.questionId) ?? tracked.questions[0];
      if (!q) return true;
      const cf = intent.customFieldId || q.customFieldId || "";
      await settleInput(tracked, { answers: intent.customText ? { [cf || q.id]: [intent.customText] } : {} }, "answered", intent.customText || undefined);
      return true;
    }
    if (intent.kind === "input_form") {
      const picks = extractInputFormPicks(tracked.questions, intent.formValue);
      const answers = Object.assign({}, ...picks.map((pick) => pick.values)) as Record<string, string[]>;
      await settleInput(tracked, { answers }, "answered", picks.map((p) => p.summary).filter(Boolean).join("；"));
      return true;
    }
    if (intent.kind === "input_cancel") {
      await settleInput(tracked, { cancelled: true }, "cancelled");
      return true;
    }
    return false;
  }
}
