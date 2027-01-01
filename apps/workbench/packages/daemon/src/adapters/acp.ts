import { isDeepStrictEqual } from 'node:util';
import { formQuestions } from './questions.js';
import type { PlanQuota, QuotaWindow, WorkMode } from './types.js';
import { acpUsage } from './usage.js';
import { timedUsage, type LiveUsage } from './live-usage.js';
import type { UsageSample } from '../telemetry.js';
import { agentLoginRequired, cliDiagnostic, probeWithDeadline } from './diagnostics.js';
import { isCompaction, trackCompaction } from './compaction.js';
import { sessionEnvironment } from './types.js';
import { spawn } from 'node:child_process';
import { existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import type { EmittedEvent } from '../events.js';
import { textOf, commandExists } from '../util.js';
import { sanitizeSessionTitle } from '../session-title.js';
import { JsonRpcPeer, RpcError } from './jsonrpc.js';
import type {
  AgentAdapter,
  AgentSession,
  AgentSessionSummary,
  ApprovalDecision,
  PermissionOption,
  EffortLevel,
  HistoryTurn,
  ModelOption,
  PermissionMode,
  SessionHooks,
  SlashCommand,
  StartOptions,
  TurnHooks,
  TurnInput,
  TurnResult,
} from './types.js';

/**
 * ACP (Agent Client Protocol) spoken over stdio: one long-lived process per thread, JSON-RPC in
 * both directions. Everything the protocol defines is the same for every agent, so it lives here;
 * agents differ in the mode ids they use, the id of the effort config option and what they add
 * around it (a terminal command per session, where they keep their files…). See claude.ts and
 * traex.ts for those.
 */

interface ConfigOption {
  id: string;
  category?: string;
  currentValue?: string;
  options?: Array<{ value: string; name: string; description?: string }>;
}

/**
 * Maps one ACP `session/update` payload to a unified event.
 * Returns null for updates the UI does not need (commands, user echoes).
 */
/** Window labels for the kinds Claude Code's rate_limit_event names, mirroring what its /usage
 *  prints (5H/7D); the scoped weekly pools keep their scope so model decisions can use them. */
const RATE_LIMIT_KINDS: Record<string, { label: string; scope?: string; modelIds?: string[] }> = {
  five_hour: { label: '5H' },
  seven_day: { label: '7D' },
  seven_day_opus: { label: '7D', scope: 'Opus', modelIds: ['opus'] },
  seven_day_sonnet: { label: '7D', scope: 'Sonnet', modelIds: ['sonnet'] },
  // Fable's share of the weekly pool (a sub-cap inside seven_day, not a separate allowance).
  seven_day_overage_included: { label: '7D', scope: 'Fable', modelIds: ['fable'] },
};

const percent = (v: unknown): number | null => {
  const n = typeof v === 'number' && Number.isFinite(v) ? v : NaN;
  return Number.isFinite(n) && n >= 0 && n <= 1 ? Math.round(n * 100) : null;
};

/** The account's plan usage as Claude Code tells it while answering (its rate_limit_event, on a
 *  usage_update's `_meta._claude/rateLimit`): free, current, and there even when the usage endpoint
 *  keeps turning a probe away. What cannot be read is left out, not guessed. */
export function acpRateLimitQuota(meta: unknown): PlanQuota | null {
  if (!meta || typeof meta !== 'object') return null;
  const info = meta as { status?: unknown; rateLimitType?: unknown; utilization?: unknown; resetsAt?: unknown; unifiedWindows?: Record<string, { utilization?: unknown; resetsAt?: unknown }> };
  const windows: QuotaWindow[] = [];
  const resetOf = (v: unknown): string | undefined => {
    const s = typeof v === 'number' && Number.isFinite(v) && v > 0 ? v * 1000 : NaN;
    return Number.isFinite(s) ? new Date(s).toISOString() : undefined;
  };
  for (const [kind, w] of Object.entries(info.unifiedWindows ?? {})) {
    const used = percent(w?.utilization);
    if (used === null) continue;
    const known = RATE_LIMIT_KINDS[kind];
    windows.push({ ...(known ?? { label: kind }), usedPercent: used, ...(resetOf(w?.resetsAt) ? { resetsAt: resetOf(w?.resetsAt)! } : {}) });
  }
  // The window a rejection was about may not be among the unified ones; it is as good as full.
  const about = typeof info.rateLimitType === 'string' ? info.rateLimitType : '';
  if (about && !info.unifiedWindows?.[about]) {
    const used = percent(info.utilization) ?? (info.status === 'rejected' ? 100 : null);
    if (used !== null) windows.push({ ...(RATE_LIMIT_KINDS[about] ?? { label: about }), usedPercent: used, ...(resetOf(info.resetsAt) ? { resetsAt: resetOf(info.resetsAt)! } : {}) });
  }
  return windows.length ? { windows, checkedAt: new Date().toISOString() } : null;
}

function terminalToolStatus(status: unknown): boolean {
  return status === 'completed' || status === 'failed' || status === 'cancelled' || status === 'canceled';
}

function isScheduleToolCall(update: any): boolean {
  return update?.sessionUpdate === 'tool_call' && update?.name === 'schedule';
}

type DetachState = {
  messageId?: string;
  sawSchedule: boolean;
  sawMessage: boolean;
  usageAtSchedule: number | null;
  armed: boolean;
};

function freshDetachState(): DetachState {
  return { sawSchedule: false, sawMessage: false, usageAtSchedule: null, armed: false };
}

export function mapAcpUpdate(update: any): EmittedEvent | null {
  // Claude's bridge uses an explicit compaction entity or a tagged synthetic tool call.
  const compactMeta = update?._meta?.jetbrains?.air?.contextCompaction;
  if (update?.sessionUpdate === 'compaction_update'
    || ['tool_call', 'tool_call_update'].includes(update?.sessionUpdate)
      && (update?._meta?.claudeCode?.toolName === 'compact' || compactMeta)) {
    const trigger = compactMeta?.trigger ?? update.rawOutput?.trigger;
    return { type: 'context.compaction', data: {
      id: update.compactionId ?? update.toolCallId,
      ...(update.status ? { status: update.status } : {}),
      ...(['automatic', 'manual'].includes(trigger) ? { automatic: trigger === 'automatic' } : {}),
    } };
  }
  switch (update?.sessionUpdate) {
    case 'agent_message_chunk':
      return { type: 'message.delta', data: { text: textOf(update.content) } };
    case 'agent_thought_chunk':
      return { type: 'reasoning.delta', data: { text: textOf(update.content) } };
    case 'tool_call':
      return {
        type: 'tool.start',
        data: {
          id: update.toolCallId,
          title: update.title ?? '',
          kind: update.kind ?? 'other',
          status: update.status ?? 'in_progress',
          // Older ACP bridges omit the programmatic tool name.
          ...(typeof update.name === 'string' && update.name ? { tool: update.name } : {}),
          input: update.rawInput,
          content: update.content ?? [],
        },
      };
    case 'tool_call_update': {
      const done = terminalToolStatus(update.status);
      // A call surfaced while its input still streamed (Claude's bridge: "Terminal", no input) is
      // named by a later update; the command or path it carries must not be dropped.
      const data = {
        id: update.toolCallId,
        title: update.title,
        status: update.status,
        ...(typeof update.kind === 'string' && update.kind ? { kind: update.kind } : {}),
        ...(update.rawInput && typeof update.rawInput === 'object' && Object.keys(update.rawInput).length ? { input: update.rawInput } : {}),
        output: update.rawOutput,
        content: update.content,
      };
      return { type: done ? 'tool.end' : 'tool.update', data };
    }
    case 'plan':
      return { type: 'plan.updated', data: { entries: update.entries ?? [] } };
    case 'usage_update': {
      // How full the context window is. Without a window size there is nothing to show.
      if (typeof update.used !== 'number' || !Number.isFinite(update.used) || update.used < 0 || typeof update.size !== 'number' || !Number.isFinite(update.size) || update.size <= 0) return null;
      const cost = update.cost && typeof update.cost.amount === 'number' && Number.isFinite(update.cost.amount) && update.cost.amount >= 0 ? { amount: update.cost.amount, currency: String(update.cost.currency ?? 'USD') } : null;
      return { type: 'usage.updated', data: { used: update.used, size: update.size, ...(cost ? { cost } : {}) } };
    }
    default:
      return null;
  }
}

/** Effort levels in the agent's effort config option. "default" and "" mean no override. */
export function effortsFromConfig(configOptions: ConfigOption[] | undefined): EffortLevel[] {
  const option = (configOptions ?? []).find((o) => o.id === 'effort' || o.category === 'thought_level');
  return (option?.options ?? []).map((o) => o.value).filter((v) => v !== 'default' && v !== '') as EffortLevel[];
}

/** The fast select is exposed only for models that support it. */
export function speedsFromConfig(options: ConfigOption[] | undefined): ModelOption['speeds'] {
  const option = options?.find(o => o.id === 'fast');
  if (!option?.options?.some(o => o.value === 'on') || !option.options.some(o => o.value === 'off')) return undefined;
  return [{ id: 'default', label: '标准' }, { id: 'fast', label: '快速', description: '速度更快，用量可能增加', isFast: true }];
}

/** The id of the effort config option, which agents name differently ("effort", "reasoning_effort"). */
export function effortConfigIdOf(configOptions: ConfigOption[] | undefined): string {
  return configOptions?.find((o) => o.category === 'thought_level')?.id ?? 'effort';
}

/**
 * The fork point claude-agent-acp and TRAE CLI both read from `session/fork`'s `_meta` (JetBrains
 * Air's extension): the id of the last message to keep, which is the `messageId` their message and
 * thought chunks carry.
 */
export function airForkPoint(messageId: string): Record<string, unknown> {
  return { jetbrains: { air: { fork: { version: 1, messageId } } } };
}

/**
 * Groups the updates an agent replays when a session is loaded into past turns.
 * A user message starts a turn; everything until the next user message belongs to it.
 *
 * `isAgentNote` picks out user messages the agent wrote itself, such as a note that the user
 * stopped it. Such a note was not said by the user, so it is no turn; it ends the turn it stands
 * in, and the user message after it starts a new one even when nothing was answered in between.
 */
export function turnsFromAcpReplay(updates: any[], isAgentNote: (text: string) => boolean = () => false): HistoryTurn[] {
  const turns: HistoryTurn[] = [];
  let current: HistoryTurn | null = null;
  let lastUserMessageId: unknown;
  let ended = false;
  for (const update of updates) {
    // What the agent said or thought carries the id of the message it is part of. The last one
    // in a turn is where a copy that ends with this turn stops.
    if (current && (update?.sessionUpdate === 'agent_message_chunk' || update?.sessionUpdate === 'agent_thought_chunk')) {
      if (typeof update.messageId === 'string' && update.messageId) current.forkRef = update.messageId;
    }
    if (update?.sessionUpdate === 'user_message_chunk') {
      const content = update.content;
      if (content?.type === 'text' && isAgentNote(String(content.text ?? '').trim())) {
        ended = true;
        continue;
      }
      // Chunks of one message arrive one after another, before anything from the agent.
      const continues = current !== null && current.events.length === 0 && !ended;
      if (!continues || !current) {
        current = { text: '', images: [], events: [] };
        turns.push(current);
        ended = false;
      } else if (update.messageId !== lastUserMessageId && current.text) {
        current.text += '\n\n';
      }
      lastUserMessageId = update.messageId;
      if (content?.type === 'text') current.text += String(content.text ?? '');
      else if (content?.type === 'image' && typeof content.data === 'string') {
        current.images.push({ data: content.data, mimeType: String(content.mimeType ?? 'image/png') });
      }
      continue;
    }
    if (!current) continue; // nothing before the first user message is part of the conversation
    const ev = mapAcpUpdate(update);
    // Usage describes the session as it is now, not a past turn.
    if (ev && ev.type !== 'usage.updated') current.events.push(ev);
  }
  return turns;
}

/** Reads the model list out of the `model` config option the agent returns with a session. */
export function modelsFromConfig(configOptions: ConfigOption[] | undefined): ModelOption[] {
  const option = (configOptions ?? []).find((o) => o.id === 'model' || o.category === 'model');
  const rows: Array<{ value: string; name: string; description?: string }> = [];
  for (const entry of option?.options ?? []) {
    // Agents may group the entries (DeepSeek Harness groups them by provider); the models are then
    // the group's children, and the group's own name says which provider a model comes through.
    const group = entry as { value?: unknown; name?: unknown; description?: unknown; options?: unknown[] };
    if (Array.isArray(group.options)) {
      for (const model of group.options) {
        const row = model as { value?: unknown; name?: unknown; description?: unknown };
        if (typeof row?.value !== 'string') continue;
        const via = typeof group.name === 'string' && group.name ? group.name : '';
        const note = typeof row.description === 'string' && row.description ? row.description : '';
        rows.push({ value: row.value, name: String(row.name ?? row.value), description: [via, note].filter(Boolean).join(' · ') || undefined });
      }
    } else if (typeof group.value === 'string') {
      rows.push({ value: group.value, name: String(group.name ?? group.value), description: typeof group.description === 'string' && group.description ? group.description : undefined });
    }
  }
  return rows.map((o) => ({
    id: o.value,
    label: o.name,
    description: o.description,
    ...(option?.currentValue === o.value ? { isDefault: true } : {}),
  }));
}

/** A live ACP session bound to one thread. */
export class AcpSession implements AgentSession {
  private manualCompaction = false;
  private submission: Promise<void> = Promise.resolve();
  waitForSubmission(): Promise<void> { return this.submission; }
  private usageId = 0;
  private costReading: { amount: number; currency: string } | null = null;
  private costReported = false;
  private costBefore: { amount: number; currency: string } | null = null;
  controlGoal?: AgentSession['controlGoal'];
  /** Plan usage observed in-band, as the agent answers (Claude Code's rate_limit_event). */
  onQuota?: (quota: PlanQuota) => void;
  private hooks: TurnHooks | null = null;
  // ACP tool ids are unique for the native session, including across prompt turns.
  private readonly retiredTools = new Set<string>();
  private permissionTurn: {
    lifetime: AbortController;
    tools: Set<string>;
    calls: Map<string, { stop: AbortController; tool: Record<string, unknown>; rpcId?: number | string }>;
  } | null = null;

  private startPermissions(): void {
    this.endPermissions();
    this.permissionTurn = { lifetime: new AbortController(), tools: new Set(), calls: new Map() };
  }

  private policyChanges = 0;

  private async changePermissionPolicy(apply: () => Promise<void>): Promise<void> {
    this.policyChanges++;
    try {
      this.cancelPendingPermissions();
      await apply();
    } finally {
      this.policyChanges--;
    }
  }

  private cancelPendingPermissions(): void {
    const calls = this.permissionTurn?.calls;
    if (!calls) return;
    const pending = [...calls.values()];
    calls.clear();
    for (const request of pending) request.stop.abort();
  }

  cancelPermission(rpcId: unknown): void {
    if (typeof rpcId !== 'number' && typeof rpcId !== 'string') return;
    for (const request of this.permissionTurn?.calls.values() ?? []) {
      if (request.rpcId === rpcId) {
        request.stop.abort();
        return;
      }
    }
  }

  private endPermissions(): void {
    const turn = this.permissionTurn;
    this.permissionTurn = null;
    if (turn) {
      for (const id of turn.tools) this.retiredTools.add(id);
      turn.lifetime.abort();
    }
    this.toolCalls.clear();
  }

  private sessionHooks?: SessionHooks;
  /**
   * Work the agent started between prompts, e.g. Claude Code waking up when a background task
   * finishes. It runs as a turn of its own so the thread shows it and holds new prompts behind it.
   */
  private background: { id: string; hooks: TurnHooks } | null = null;
  private backgroundTurns = 0;
  private readonly backgroundTools = new Set<string>();
  private backgroundPendingRequests = 0;
  private backgroundIdleTimer: ReturnType<typeof setTimeout> | null = null;
  private backgroundDetach: DetachState = freshDetachState();
  /** Open `schedule` timer tool calls in this native session (may outlive the turn that created them). */
  private readonly activeSchedules = new Set<string>();
  /** Non-schedule tool calls currently open during the active prompted turn. */
  private readonly promptTools = new Set<string>();
  private promptPendingRequests = 0;
  private promptDetach: DetachState = freshDetachState();
  private promptDetachTimer: ReturnType<typeof setTimeout> | null = null;
  /** A provider may confirm that this exact reply is idle with native children still running. */
  waitingForChild?: (messageId: string) => boolean;
  private detachPrompt: ((reason: string) => void) | null = null;
  /** An earlier session/prompt left open on the wire while a timer or native child is running. */
  private parkedPrompt: { id: number; child: boolean; cancelled: Promise<boolean> } | null = null;
  private parkedPromptSeq = 0;
  private lastUsageUsed: number | null = null;
  private workMode: WorkMode = 'execute';
  private permissionMode: PermissionMode = 'ask';
  onWorkMode?: (mode: WorkMode) => void;
  onSpeed?: (speed: string) => void;
  private speedOverride: string | undefined;
  private configRequests = 0;
  /** The latest snapshot of each tool call, so a permission request that names only the call id
   * (DeepSeek Harness does) can still show what is being approved. Bounded; the oldest drops out. */
  private readonly toolCalls = new Map<string, Record<string, unknown>>();
  private activeLive: LiveUsage | null = null;
  private nativeThinking = false;
  private updateQueue: Promise<void> = Promise.resolve();

  constructor(
    readonly agentSessionId: string,
    private readonly peer: JsonRpcPeer,
    /** Mode ids this adapter maps to, per hub permission level. Used to pick a supported mode. */
    private readonly modeIds: Record<PermissionMode, readonly string[]>,
    /** Mode ids the session itself offers, from session/new. Empty when the agent does not say. */
    private readonly offeredModes: readonly string[],
    /** The config option this agent uses for effort ("effort", "reasoning_effort"). */
    private readonly effortConfigId: string = 'effort',
    private readonly liveUsage?: (emit: (sample: UsageSample) => void, onThinking?: (text: string) => void) => LiveUsage | undefined,
    private configOptions: ConfigOption[] = [],
    /** For ACP agents that do not emit a costed usage_update (e.g. agy), settle an autonomous
     *  background turn after this much silence once no tool call or human request is still open. */
    private readonly backgroundIdleMs: number = 0,
    /** Poll transcript-tailed thinking before tool calls when the agent does not stream thoughts over ACP. */
    private readonly syncThinking: boolean = false,
    /** Delay before checking a pending schedule or a provider-confirmed child wait. 0 disables both. */
    private readonly scheduleDetachIdleMs: number = 0,
  ) {}

  setSessionHooks(hooks: SessionHooks): void { this.sessionHooks = hooks; }

  get hasParkedChild(): boolean { return !!this.parkedPrompt?.child; }

  get parkedSchedule() {
    const parked = this.parkedPrompt;
    if (!parked || parked.child) return undefined;
    return { cancel: async () => {
      // Do not cancel a follow-up or a wake that is already working. A notification
      // only asks for cancellation. The parked request owns the actual stop reason.
      if (parked !== this.parkedPrompt || this.turnHooks || !this.activeSchedules.size) return false;
      this.peer.notify('session/cancel', { sessionId: this.agentSessionId });
      let timer: ReturnType<typeof setTimeout> | undefined;
      try {
        const acknowledged = await Promise.race([parked.cancelled, new Promise<boolean>(resolve => {
          timer = setTimeout(() => resolve(false), 10_000);
        })]);
        return acknowledged && !this.parkedPrompt && !this.turnHooks && !this.activeSchedules.size;
      } finally { clearTimeout(timer); }
    } };
  }

  /** The hooks of whichever turn is running: the prompted one, or work the agent started itself. */
  private get turnHooks(): TurnHooks | null { return this.hooks ?? this.background?.hooks ?? null; }

  private clearBackgroundIdle(): void {
    if (this.backgroundIdleTimer) {
      clearTimeout(this.backgroundIdleTimer);
      this.backgroundIdleTimer = null;
    }
  }

  private clearPromptDetach(): void {
    if (this.promptDetachTimer) {
      clearTimeout(this.promptDetachTimer);
      this.promptDetachTimer = null;
    }
  }

  private canPark(state: DetachState): boolean {
    return (this.activeSchedules.size > 0 && state.armed)
      || Boolean(this.waitingForChild && state.messageId && this.workMode === 'execute' && !this.manualCompaction);
  }

  // Silence schedules a check. Only the provider can confirm an idle foreground reply.
  private parkReason(state: DetachState): string | undefined {
    if (state.messageId && this.waitingForChild?.(state.messageId)) return 'background';
    if (this.activeSchedules.size > 0 && state.armed) return 'end_turn';
  }

  private canDetachPrompt(): boolean {
    return Boolean(
      this.scheduleDetachIdleMs > 0
      && this.hooks
      && this.detachPrompt
      && this.promptTools.size === 0
      && this.promptPendingRequests === 0
      && this.canPark(this.promptDetach),
    );
  }

  private schedulePromptDetach(): void {
    this.clearPromptDetach();
    if (!this.canDetachPrompt()) return;
    this.promptDetachTimer = setTimeout(() => {
      this.promptDetachTimer = null;
      if (!this.canDetachPrompt()) return;
      const reason = this.parkReason(this.promptDetach);
      if (reason) this.detachPrompt?.(reason);
    }, this.scheduleDetachIdleMs);
    this.promptDetachTimer.unref?.();
  }

  private scheduleBackgroundIdle(): void {
    this.clearBackgroundIdle();
    if (this.hooks || !this.background) return;
    if (this.backgroundTools.size > 0 || this.backgroundPendingRequests > 0) return;
    let delayMs = this.backgroundIdleMs;
    if (this.parkedPrompt) {
      // A child result may itself start another child. Keep the original wire request alive.
      if (!this.canPark(this.backgroundDetach)) return;
      delayMs = this.scheduleDetachIdleMs;
    } else if (this.backgroundDetach.sawSchedule && !this.backgroundDetach.armed) {
      return;
    }
    if (!delayMs) return;
    this.backgroundIdleTimer = setTimeout(() => {
      this.backgroundIdleTimer = null;
      if (this.hooks || !this.background || this.backgroundTools.size > 0 || this.backgroundPendingRequests > 0) return;
      if (this.parkedPrompt) {
        if (!this.canPark(this.backgroundDetach)) return;
        const reason = this.parkReason(this.backgroundDetach);
        if (reason) this.finishBackground(reason);
        return;
      }
      if (this.backgroundDetach.sawSchedule && !this.backgroundDetach.armed) return;
      this.finishBackground('end_turn');
    }, delayMs);
    this.backgroundIdleTimer.unref?.();
  }

  private finishBackground(stopReason: string, error?: string): void {
    this.clearBackgroundIdle();
    this.backgroundTools.clear();
    this.backgroundDetach = freshDetachState();
    const turn = this.background;
    if (!turn) return;
    this.background = null;
    this.backgroundPendingRequests = 0;
    this.endPermissions();
    this.sessionHooks?.turnFinished(turn.id, { stopReason, ...(error ? { error } : {}) });
  }

  private observeTurnActivity(
    value: any,
    state: DetachState,
    openTools: Set<string>,
    pendingRequests: number,
    clearTimer: () => void,
    completedSchedule: boolean,
  ): void {
    if (value?.sessionUpdate === 'tool_call' || value?.sessionUpdate === 'tool_call_update'
      || value?.sessionUpdate === 'agent_thought_chunk' || value?.sessionUpdate === 'plan') state.messageId = undefined;
    if (value?.sessionUpdate === 'tool_call' && typeof value.toolCallId === 'string') {
      clearTimer();
      state.armed = false;
      state.sawMessage = false;
      if (this.scheduleDetachIdleMs > 0 && isScheduleToolCall(value)) {
        if (terminalToolStatus(value.status)) this.activeSchedules.delete(value.toolCallId);
        else {
          this.activeSchedules.add(value.toolCallId);
          state.sawSchedule = true;
          state.usageAtSchedule = this.lastUsageUsed;
        }
      } else if (terminalToolStatus(value.status)) {
        openTools.delete(value.toolCallId);
      } else {
        openTools.add(value.toolCallId);
      }
    } else if (value?.sessionUpdate === 'tool_call_update' && typeof value.toolCallId === 'string' && terminalToolStatus(value.status)) {
      const wasOpenTool = openTools.delete(value.toolCallId);
      if (wasOpenTool || completedSchedule) {
        clearTimer();
        state.armed = false;
        state.sawMessage = false;
      }
    } else if (value?.sessionUpdate === 'agent_thought_chunk' || value?.sessionUpdate === 'plan') {
      clearTimer();
      state.armed = false;
    } else if (value?.sessionUpdate === 'agent_message_chunk') {
      clearTimer();
      state.armed = false;
      if (textOf(value.content).length > 0) {
        state.sawMessage = true;
        state.messageId = !pendingRequests && typeof value.messageId === 'string' ? value.messageId : undefined;
      }
    } else if (value?.sessionUpdate === 'usage_update' && this.scheduleDetachIdleMs > 0) {
      const used = typeof value.used === 'number' && Number.isFinite(value.used) ? value.used : null;
      const postScheduleStep = state.sawMessage
        || (state.sawSchedule && used !== null && used > 0 && used !== state.usageAtSchedule);
      if (postScheduleStep && this.activeSchedules.size > 0 && openTools.size === 0 && pendingRequests === 0) {
        state.armed = true;
      }
    }
  }

  private onParkedPromptSettled(parkedId: number, res: any): void {
    if (this.parkedPrompt?.id !== parkedId) return;
    this.parkedPrompt = null;
    this.activeSchedules.clear();
    if (!this.hooks && this.background) {
      const stop = String(res?.stopReason ?? 'end_turn');
      this.finishBackground(stop === 'cancelled' ? 'cancelled' : 'end_turn');
    }
  }

  private onParkedPromptFailed(parkedId: number, err: unknown): void {
    if (this.parkedPrompt?.id !== parkedId) return;
    this.parkedPrompt = null;
    this.activeSchedules.clear();
    if (!this.hooks && this.background) {
      this.finishBackground('error', err instanceof Error ? err.message : String(err));
    }
  }

  /** Apply authority changes on receipt, before asynchronous thinking or UI projection. */
  private observePermissionTool(tool: any): boolean {
    const turn = this.permissionTurn;
    if (typeof tool?.toolCallId !== 'string' ||
        (tool.sessionUpdate !== 'tool_call' && tool.sessionUpdate !== 'tool_call_update')) return true;
    const id = tool.toolCallId;
    if (this.retiredTools.has(id)) return terminalToolStatus(tool.status) ||
      (tool.sessionUpdate === 'tool_call_update' && tool.status == null);
    turn?.tools.add(id);
    const active = turn?.calls.get(id);
    const intentFields = ['kind', 'name', 'rawInput', 'locations', 'title'];
    if (terminalToolStatus(tool.status)) {
      this.retiredTools.add(id);
      active?.stop.abort();
    } else if (active && intentFields.some(field =>
      tool[field] != null && !isDeepStrictEqual(tool[field], active.tool[field]))) {
      active.stop.abort();
    }
    if (turn) {
      const fields = [...intentFields, 'content'].filter(field => tool[field] != null);
      if (fields.length) {
        if (!this.toolCalls.has(id) && this.toolCalls.size >= 100) this.toolCalls.delete(this.toolCalls.keys().next().value!);
        const details = Object.fromEntries(fields.map(field => [field, tool[field]]));
        this.toolCalls.set(id, { ...this.toolCalls.get(id), ...details });
      }
    }
    return true;
  }

  /** Called by the peer for every session/update notification. */
  onUpdate(update: unknown): void {
    if (!this.observePermissionTool(update)) return;
    const mode = update as { sessionUpdate?: string; currentModeId?: string } | null;
    if (mode?.sessionUpdate === 'current_mode_update') {
      const next = mode.currentModeId === 'plan' ? 'plan' : 'execute';
      if (next !== this.workMode) this.cancelPendingPermissions();
      this.workMode = next;
    }
    if (this.syncThinking && this.activeLive && this.hooks) {
      const live = this.activeLive;
      const hooks = this.hooks;
      this.updateQueue = this.updateQueue.then(async () => {
        const value = update as any;
        if (value?.sessionUpdate === 'agent_thought_chunk') this.nativeThinking = true;
        if (value?.sessionUpdate === 'tool_call' && !this.nativeThinking && this.activeLive === live && this.hooks === hooks) {
          // A new tool is already on the wire, even if transcript synchronization is slow.
          if (this.waitingForChild) this.clearPromptDetach();
          await live.poll();
        }
        this.applyUpdate(update);
      }).catch(() => undefined);
      return;
    }
    this.applyUpdate(update);
  }

  private applyUpdate(update: unknown): void {
    const value = update as any;
    if (value?.sessionUpdate === 'agent_thought_chunk' && this.hooks) this.nativeThinking = true;
    // The account's plan usage, told as the agent answers: account-level, so it counts even during
    // replay or background work, when no turn hooks would carry it anywhere.
    if (value?.sessionUpdate === 'usage_update' && value._meta?.['_claude/rateLimit'] !== undefined) {
      const quota = acpRateLimitQuota(value._meta['_claude/rateLimit']);
      if (quota) this.onQuota?.(quota);
    }
    const modeUpdate = update as any;
    if (modeUpdate?.sessionUpdate === 'config_option_update') {
      this.configOptions = modeUpdate.configOptions ?? [];
      const fast = this.configOptions.find(o => o.id === 'fast');
      if (!this.configRequests && (fast?.currentValue === 'on' || fast?.currentValue === 'off')) {
        this.speedOverride = fast.currentValue === 'on' ? 'fast' : 'default';
        this.onSpeed?.(this.speedOverride);
      }
    }
    if (modeUpdate?.sessionUpdate === 'current_mode_update') {
      const mode = modeUpdate.currentModeId === 'plan' ? 'plan' : 'execute';
      this.onWorkMode?.(mode);
    }
    if (value?.sessionUpdate === 'usage_update' && typeof value.used === 'number' && Number.isFinite(value.used)) {
      this.lastUsageUsed = value.used;
    }
    // Track terminal schedule updates even while idle so completed timers never keep stale state
    // across turns, and drop cross-turn orphan schedule completions from unrelated turns.
    let completedSchedule = false;
    if (this.scheduleDetachIdleMs > 0 && value?.sessionUpdate === 'tool_call_update'
      && typeof value?.toolCallId === 'string' && terminalToolStatus(value.status)) {
      completedSchedule = this.activeSchedules.delete(value.toolCallId);
      if (completedSchedule && !this.permissionTurn?.tools.has(value.toolCallId)) {
        if (this.hooks) {
          this.clearPromptDetach();
          this.promptDetach.armed = false;
          this.promptDetach.sawMessage = false;
        } else if (this.background) {
          this.clearBackgroundIdle();
          this.backgroundDetach.armed = false;
          this.backgroundDetach.sawMessage = false;
        }
        return;
      }
    }
    // Output with no prompt open is the agent working on its own. A finished background task
    // only updates its tool call; the model speaking or calling a tool starts a cycle, which
    // ends on a costed usage report (Claude) or after quiet time with no open tools (agy).
    // Hooks are set after session/load, so replay is not this.
    if (!this.hooks && !this.background && this.sessionHooks
      && ['agent_message_chunk', 'agent_thought_chunk', 'tool_call', 'plan'].includes(value?.sessionUpdate)) {
      if (value.sessionUpdate === 'tool_call' && terminalToolStatus(value.status)) return;
      const id = `background-${++this.backgroundTurns}`;
      this.startPermissions();
      this.observePermissionTool(value);
      this.backgroundTools.clear();
      this.backgroundDetach = freshDetachState();
      this.background = { id, hooks: this.sessionHooks.turnStarted(id, { background: true }) };
    }
    const hooks = this.turnHooks;
    if (!hooks) return; // replay during session/load, or stray updates
    if (this.hooks && this.scheduleDetachIdleMs > 0) {
      this.observeTurnActivity(value, this.promptDetach, this.promptTools, this.promptPendingRequests, () => this.clearPromptDetach(), completedSchedule);
    } else if (!this.hooks && this.background) {
      this.observeTurnActivity(value, this.backgroundDetach, this.backgroundTools, this.backgroundPendingRequests, () => this.clearBackgroundIdle(), completedSchedule);
    }
    const costed = value?.sessionUpdate === 'usage_update' && typeof value.cost?.amount === 'number' && Number.isFinite(value.cost.amount) && value.cost.amount >= 0;
    if (costed) {
      this.costReported = true;
      this.costReading = { amount: value.cost.amount, currency: String(value.cost.currency ?? 'USD') };
    }
    const ev = mapAcpUpdate(update);
    if (ev?.type === 'context.compaction') {
      if (this.manualCompaction) return;
      ev.data.automatic ??= true;
    }
    if (ev) hooks.emit(ev);
    if (costed && !this.hooks) this.finishBackground('end_turn');
    else if (!this.hooks && this.background) this.scheduleBackgroundIdle();
    else if (this.canDetachPrompt()) this.schedulePromptDetach();
  }

  private beginHumanRequest() {
    const background = this.hooks ? null : this.background;
    const prompted = Boolean(this.hooks);
    if (background) {
      this.backgroundPendingRequests++;
      this.backgroundDetach.messageId = undefined;
      this.clearBackgroundIdle();
    } else if (prompted) {
      this.promptPendingRequests++;
      this.promptDetach.messageId = undefined;
      this.clearPromptDetach();
    }
    return { background, prompted };
  }

  /** Called by the peer for session/request_permission. */
  async onPermission(params: any, rpcId?: number | string): Promise<unknown> {
    const cancelled = { outcome: { outcome: 'cancelled' } };
    const turn = this.permissionTurn;
    const hooks = this.turnHooks;
    if (!turn || !hooks || this.policyChanges || !params?.sessionId || params.sessionId !== this.agentSessionId) return cancelled;
    const id = params?.toolCall?.toolCallId;
    if (typeof id !== 'string' || !id.trim()) return cancelled;
    const prior = turn.calls.get(id);
    prior?.stop.abort();
    if (terminalToolStatus(params.toolCall.status)) this.retiredTools.add(id);
    if (this.retiredTools.has(id)) return cancelled;
    turn.tools.add(id);
    if (!Array.isArray(params.options) || !params.options.length ||
        params.options.some((o: PermissionOption) => !o || typeof o.optionId !== 'string' || !o.optionId.trim())) return cancelled;
    const options = new Set(params.options.map((o: PermissionOption) => o.optionId));
    if (options.size !== params.options.length) return cancelled;
    const tool = { ...params.toolCall };
    for (const [field, value] of Object.entries(this.toolCalls.get(id) ?? {})) tool[field] ??= value;
    const current = { stop: new AbortController(), tool, rpcId };
    turn.calls.set(id, current);
    const signal = AbortSignal.any([turn.lifetime.signal, current.stop.signal]);
    const { background, prompted } = this.beginHumanRequest();
    let stop!: () => void;
    const ended = new Promise<ApprovalDecision>(resolve => { stop = () => resolve({ cancelled: true }); });
    signal.addEventListener('abort', stop, { once: true });
    try {
      if (this.syncThinking) await Promise.race([this.updateQueue, ended]);
      if (signal.aborted) return cancelled;
      const decision = await Promise.race([this.choosePermission(params, tool, hooks, signal), ended]);
      if (signal.aborted || 'cancelled' in decision || !options.has(decision.optionId)) return cancelled;
      return { outcome: { outcome: 'selected', optionId: decision.optionId } };
    } finally {
      signal.removeEventListener('abort', stop);
      if (turn.calls.get(id) === current) turn.calls.delete(id);
      if (background && this.background === background) {
        this.backgroundPendingRequests = Math.max(0, this.backgroundPendingRequests - 1);
        this.scheduleBackgroundIdle();
      } else if (prompted && this.hooks) {
        this.promptPendingRequests = Math.max(0, this.promptPendingRequests - 1);
        if (this.canDetachPrompt()) this.schedulePromptDetach();
      }
    }
  }

  private async choosePermission(params: any, toolCall: Record<string, any>, hooks: TurnHooks, signal: AbortSignal): Promise<ApprovalDecision> {
    const plan = toolCall?.rawInput?.plan;
    if (typeof plan === 'string' && this.workMode === 'plan' && hooks.requestInput) {
      const preferred = this.permissionMode === 'ask' ? ['exit-plan-default'] : this.permissionMode === 'full_access' ? ['exit-plan-bypass'] : ['exit-plan-auto', 'exit-plan-accept-edits'];
      const option = preferred.map(id => params.options?.find((o: any) => o.optionId === id)).find(Boolean);
      if (option) {
        // Full access stands by its word on the plan gate too: the plan is recorded and carried
        // out without waiting for a person. Every lesser level still reads it before deciding.
        const auto = this.permissionMode === 'full_access' ? { answers: { approval: [option.optionId] } } : undefined;
        const cancelInput = () => hooks.cancelInput?.(params.toolCall.toolCallId);
        signal.addEventListener('abort', cancelInput, { once: true });
        try {
          const answer = await hooks.requestInput({ id: params.toolCall.toolCallId, title: '计划已准备好', kind: 'plan', plan, ...(auto ? { auto } : {}), questions: [{ id: 'approval', question: '是否按此计划开始执行？', options: [{ value: option.optionId, label: '开始执行' }] }] });
          return 'answers' in answer && answer.answers.approval?.length === 1 && answer.answers.approval[0] === option.optionId
            ? { optionId: option.optionId } : { cancelled: true };
        } finally { signal.removeEventListener('abort', cancelInput); }
      }
    }
    return hooks.requestApproval({
      signal,
      title: (typeof toolCall?.title === 'string' && toolCall.title) || 'Permission requested',
      options: (params?.options ?? []).map((o: any) => ({
        optionId: o.optionId,
        name: o.name,
        kind: o.kind,
      })),
      toolCall,
    });
  }

  async onElicitation(params: any): Promise<unknown> {
    const questions = params.mode === 'form' ? formQuestions(params.requestedSchema, params.message) : null;
    const hooks = this.turnHooks;
    if (!questions?.length || !hooks?.requestInput) return { action: 'cancel' };
    const { background, prompted } = this.beginHumanRequest();
    try {
      const answer = await hooks.requestInput({ id: params.toolCallId, title: params.message || '需要你的意见', questions });
      if ('cancelled' in answer) return { action: 'cancel' };
      const content: Record<string, unknown> = {};
      for (const q of questions) {
        let values = answer.answers[q.id] ?? [];
        if (q.customFieldId) {
          const custom = [...new Set([
            ...(answer.answers[q.customFieldId] ?? []),
            ...values.filter(v => !q.options.some(o => o.value === v)),
          ])];
          values = values.filter(v => q.options.some(o => o.value === v));
          if (custom.length) content[q.customFieldId] = custom.join('\n');
        }
        if (!values.length) continue;
        const type = params.requestedSchema.properties[q.id].type;
        content[q.id] = type === 'array' ? values : type === 'boolean' ? values[0] === 'true' : values[0];
      }
      return { action: 'accept', content };
    } finally {
      if (background && background === this.background) {
        this.backgroundPendingRequests = Math.max(0, this.backgroundPendingRequests - 1);
        this.scheduleBackgroundIdle();
      } else if (prompted && this.hooks) {
        this.promptPendingRequests = Math.max(0, this.promptPendingRequests - 1);
        if (this.canDetachPrompt()) this.schedulePromptDetach();
      }
    }
  }

  async setWorkMode(mode: WorkMode): Promise<void> {
    if (mode === this.workMode) return;
    if (mode === 'plan' && this.offeredModes.length && !this.offeredModes.includes('plan')) throw new Error('此版本不支持计划模式');
    await this.changePermissionPolicy(async () => {
      if (mode === 'plan') await this.peer.request('session/set_mode', { sessionId: this.agentSessionId, modeId: 'plan' });
      else await this.applyPermissionMode(this.permissionMode);
      this.workMode = mode;
    });
  }

  async setPermissionMode(mode: PermissionMode): Promise<void> {
    const apply = async () => {
      if (this.workMode !== 'plan') await this.applyPermissionMode(mode);
      this.permissionMode = mode;
    };
    if (mode === this.permissionMode) await apply();
    else await this.changePermissionPolicy(apply);
  }

  private async applyPermissionMode(mode: PermissionMode): Promise<void> {
    const wanted = this.modeIds[mode];
    // Prefer a mode the session lists; if the list is unknown, try them in order.
    const candidates = this.offeredModes.length ? wanted.filter((id) => this.offeredModes.includes(id)) : wanted;
    let lastError: unknown = new Error(`the agent offers no mode for permission level: ${mode}`);
    for (const modeId of candidates) {
      try {
        await this.peer.request('session/set_mode', { sessionId: this.agentSessionId, modeId });
        return;
      } catch (err) {
        lastError = err;
      }
    }
    throw lastError;
  }

  protected async setConfig(configId: string, value: string): Promise<any> {
    this.configRequests++;
    try {
      const result = await this.peer.request('session/set_config_option', { sessionId: this.agentSessionId, configId, value });
      this.configOptions = result?.configOptions ?? this.configOptions;
      return result;
    } finally { this.configRequests--; }
  }

  /**
   * Selects a model and reports which effort levels it then offers.
   * Returns null when the agent refuses the model, which means this account cannot use it.
   */
  async probeModel(model: string): Promise<Pick<ModelOption, 'efforts' | 'speeds'> | null> {
    try {
      const res = await this.setConfig('model', model);
      const speeds = speedsFromConfig(res?.configOptions);
      return { efforts: effortsFromConfig(res?.configOptions), ...(speeds ? { speeds } : {}) };
    } catch {
      return null;
    }
  }

  async setModel(model: string): Promise<boolean> {
    await this.setConfig('model', model);
    if (this.speedOverride !== undefined && speedsFromConfig(this.configOptions)) await this.setSpeed(this.speedOverride);
    return true;
  }

  async setSpeed(speed: string | null): Promise<boolean> {
    if (speed !== null && speed !== 'default' && speed !== 'fast') throw new Error('当前模型不支持此速度');
    if (speedsFromConfig(this.configOptions)) await this.setConfig('fast', speed === 'fast' ? 'on' : 'off');
    else if (speed === 'fast') throw new Error('当前模型不支持快速模式');
    // A hidden fast option cannot be changed; apply the cleared preference when it reappears.
    this.speedOverride = speed ?? 'default';
    return true;
  }

  async setEffort(effort: EffortLevel): Promise<boolean> {
    await this.setConfig(this.effortConfigId, effort);
    return true;
  }

  isAlive(): boolean { return !this.peer.isClosed; }

  async prompt(input: TurnInput, hooks: TurnHooks): Promise<TurnResult> {
    this.manualCompaction = isCompaction(input.text);
    try {
      return await (this.manualCompaction ? trackCompaction(hooks, () => this.promptInternal(input, hooks)) : this.promptInternal(input, hooks));
    } finally { this.manualCompaction = false; }
  }

  private async promptInternal(input: TurnInput, hooks: TurnHooks): Promise<TurnResult> {
    const start = Date.now();
    this.nativeThinking = false;
    const emit = (sample: UsageSample) => hooks.emit({ type: 'usage.sample', data: { ...sample } });
    const onThinking = this.syncThinking
      ? (text: string) => { if (!this.nativeThinking) hooks.emit({ type: 'reasoning.delta', data: { text } }); }
      : undefined;
    const live = this.liveUsage?.(emit, onThinking);
    let submitted!: () => void;
    this.submission = new Promise(resolve => { submitted = resolve; });
    let samples: UsageSample[] = [];
    let clearSchedulesAfterDrain = false;
    // The hub holds prompts until the agent's own work ends; if one gets through, it owns what follows.
    // Sending a new prompt steers any previously parked prompt cleanly on the agent,
    // so supersede the parked handle up front before starting live readers or sending the RPC.
    this.parkedPrompt = null;
    this.finishBackground('end_turn');
    this.clearPromptDetach();
    this.detachPrompt = null;
    this.promptTools.clear();
    this.promptPendingRequests = 0;
    this.promptDetach = freshDetachState();
    this.hooks = hooks;
    this.startPermissions();
    this.activeLive = live ?? null;
    this.costBefore = this.costReading;
    this.costReported = false;
    try {
      await live?.start();
      hooks.emit({ type: 'turn.phase', data: { phase: 'prompt_sent' } });
      const response = this.peer.request('session/prompt', {
        sessionId: this.agentSessionId,
        prompt: [
          ...input.images.map((img) => ({ type: 'image', data: img.data, mimeType: img.mimeType })),
          ...(input.text ? [{ type: 'text', text: input.text }] : []),
        ],
      });
      const parkedId = ++this.parkedPromptSeq;
      let settled = false;
      let detached = false;
      let resolveDetached!: (reason: string) => void;
      const detachedPromise = new Promise<string>(resolve => { resolveDetached = resolve; });
      const responseOutcome = response.then(
        (res) => ({ kind: 'resolved' as const, res }),
        (err) => ({ kind: 'rejected' as const, err }),
      );
      this.detachPrompt = reason => {
        if (settled || detached) return;
        detached = true;
        resolveDetached(reason);
      };
      submitted();
      const winner = await Promise.race([
        responseOutcome,
        detachedPromise.then(stopReason => ({ kind: 'detached' as const, stopReason })),
      ]);
      settled = true;
      this.clearPromptDetach();
      this.detachPrompt = null;
      if (winner.kind === 'detached') {
        const cancelled = responseOutcome.then((outcome) => {
          if (outcome.kind === 'resolved') this.onParkedPromptSettled(parkedId, outcome.res);
          else this.onParkedPromptFailed(parkedId, outcome.err);
          return outcome.kind === 'resolved' && outcome.res?.stopReason === 'cancelled';
        });
        this.parkedPrompt = { id: parkedId, child: winner.stopReason === 'background', cancelled };
        return { stopReason: winner.stopReason };
      }
      // Normal or errored session/prompt completion proves no non-daemon background task is holding
      // it open; clear after draining updateQueue so queued syncThinking tool_calls cannot re-add it.
      clearSchedulesAfterDrain = true;
      if (winner.kind === 'rejected') throw winner.err;
      const res = winner.res;
      const cost = this.costReported && this.costReading && this.costBefore && this.costReading.currency === this.costBefore.currency && this.costReading.amount >= this.costBefore.amount
        ? { amount: this.costReading.amount - this.costBefore.amount, currency: this.costReading.currency, estimated: true } : undefined;
      samples = acpUsage(res, `prompt-${++this.usageId}`, cost);
      const stop = String(res?.stopReason ?? 'end_turn');
      return { stopReason: stop === 'cancelled' ? 'cancelled' : 'end_turn' };
    } catch (err) {
      return { stopReason: 'error', error: err instanceof Error ? err.message : String(err) };
    } finally {
      this.clearPromptDetach();
      this.detachPrompt = null;
      this.endPermissions();
      submitted();
      if (this.syncThinking) await this.updateQueue;
      this.clearPromptDetach();
      this.promptTools.clear();
      this.promptPendingRequests = 0;
      this.promptDetach = freshDetachState();
      if (clearSchedulesAfterDrain) this.activeSchedules.clear();
      this.hooks = null;
      this.activeLive = null;
      await live?.stop();
      for (const sample of samples) {
        const remainder = live ? live.ledger.remainder(sample) : sample;
        if (remainder) emit(timedUsage(remainder, start));
      }
    }
  }

  async cancel(): Promise<void> {
    this.clearPromptDetach();
    this.detachPrompt = null;
    this.endPermissions();
    await this.submission;
    this.peer.notify('session/cancel', { sessionId: this.agentSessionId });
    // An interrupted cycle may never report its cost; the turn ends with the request.
    if (!this.hooks) this.finishBackground('cancelled');
  }

  async close(): Promise<void> {
    this.clearPromptDetach();
    this.detachPrompt = null;
    this.parkedPrompt = null;
    this.activeSchedules.clear();
    this.endPermissions();
    this.finishBackground('cancelled');
    this.peer.close();
  }

  onPeerClosed(): void {
    this.clearPromptDetach();
    this.detachPrompt = null;
    this.parkedPrompt = null;
    this.activeSchedules.clear();
    this.endPermissions();
    this.finishBackground('cancelled');
  }
}

/** Everything an ACP agent has in common. The agent-specific parts are the abstract members. */
export abstract class AcpAdapter implements AgentAdapter {
  readonly reportsPromptSent = true;
  protected liveUsage(_id: string, _cwd: string, _emit: (sample: UsageSample) => void, _onThinking?: (text: string) => void): LiveUsage | undefined { return undefined; }
  /** Quiet-time settlement for ACP agents whose autonomous background turns never report cost. */
  protected backgroundIdleMs = 0;
  /** Delay before checking whether an ACP prompt can be parked. */
  protected scheduleDetachIdleMs = 0;
  /** When true, AcpSession tails transcript thinking via liveUsage unless native agent_thought_chunk arrives. */
  protected syncThinking = false;
  /** Plan usage observed in-band, as the agent answers; wired by whoever owns the adapter. */
  onQuotaObserved?: (quota: PlanQuota) => void;
  /** Optional protocol extensions supplied by a concrete adapter. */
  protected configureSession(_session: AcpSession, _peer: JsonRpcPeer, _opts: StartOptions, _pid?: number): void {}
  /** Agent-specific options that must be present when a fresh native session is created. */
  protected initialSessionOptions(_opts: StartOptions): { meta?: Record<string, unknown>; model?: boolean; effort?: boolean } { return {}; }
  abstract readonly id: string;
  abstract readonly label: string;
  abstract readonly capabilities: AgentAdapter['capabilities'];
  /** The command that continues this session in a terminal, from the thread's directory. */
  abstract resumeCommand(agentSessionId: string): string;
  /** Agent-side mode ids for each hub permission level, in order of preference. */
  protected abstract readonly modeIds: Record<PermissionMode, readonly string[]>;
  /**
   * How a thread's own conversation is brought back. The standard `session/load` replays history
   * as updates; DeepSeek Harness instead keeps the log to itself and offers `session/resume`.
   */
  protected resumeVia: 'session/load' | 'session/resume' = 'session/load';

  /** Commands as last announced by a session in each directory. Project commands differ per directory. */
  protected readonly commandsByCwd = new Map<string, SlashCommand[]>();
  protected latestCommands: SlashCommand[] = [];
  private modelProbe: Promise<ModelOption[]> | null = null;

  constructor(
    readonly command: string[],
    /** Extra environment for this agent instance, such as a second account's config directory. */
    protected readonly env: Record<string, string> = {},
  ) {}

  diagnose() { return cliDiagnostic(this.command, this.env, 'ACP 1'); }

  async available(): Promise<boolean> {
    return commandExists(this.command[0]);
  }

  /**
   * The model list comes from the agent itself, so it tracks whatever is installed. One
   * short-lived session is opened, no prompt is sent; subclasses may probe the models further.
   * The result is cached; a failed probe is retried on the next call.
   */
  models(refresh = false): Promise<ModelOption[]> {
    if (refresh) this.modelProbe = null;
    this.modelProbe ??= this.readModels().catch((err) => {
      this.modelProbe = null;
      // ACP's auth_required code is shared by Claude, TRAE and DeepSeek Harness.
      // An explicitly unsupported subscription cannot be fixed by signing in again.
      if (err instanceof RpcError && err.code === -32000 && err.data?.reason !== 'claude_subscription_not_supported') throw agentLoginRequired(this.label);
      throw err;
    });
    return this.modelProbe;
  }

  private async readModels(): Promise<ModelOption[]> {
    const { session, configOptions } = await this.open({ cwd: tmpdir(), probe: true }, true);
    try {
      return await probeWithDeadline(async () => this.refineModels(modelsFromConfig(configOptions), session), () => session.close());
    } finally {
      await session.close();
    }
  }

  /** Reworks the model list the agent reported, such as by probing each model. */
  protected refineModels(models: ModelOption[], session: AcpSession): Promise<ModelOption[]> | ModelOption[] {
    void session;
    return models;
  }

  /**
   * Commands for a directory if a session there has announced them. Otherwise the list from the
   * model probe, which runs outside any project and so holds only the user's own commands.
   */
  async commands(cwd?: string): Promise<SlashCommand[]> {
    return this.extraCommands((cwd && this.commandsByCwd.get(cwd)) || this.commandsByCwd.get(tmpdir()) || this.latestCommands);
  }

  /** Adds commands the agent answers without announcing them. */
  protected extraCommands(listed: SlashCommand[]): SlashCommand[] {
    return listed;
  }

  /**
   * Runs one job against a short-lived agent process that never becomes a thread's session:
   * listing, reading history, forking, deleting. `updates` collects what the agent replays.
   */
  protected async withAgent<T>(cwd: string, job: (peer: JsonRpcPeer, updates: any[]) => Promise<T>): Promise<T> {
    const [bin, ...args] = this.command;
    const child = spawn(bin, args, { cwd: existsSync(cwd) ? cwd : tmpdir(), stdio: ['pipe', 'pipe', 'pipe'], env: { ...process.env, ...this.env } });
    const updates: any[] = [];
    const peer = new JsonRpcPeer(
      child,
      {
        onNotification: (method, params: any) => {
          if (method === 'session/update') updates.push(params?.update);
        },
        onRequest: async () => undefined,
      },
      `${this.id}-acp`,
    );
    try {
      await peer.request('initialize', { protocolVersion: 1, clientCapabilities: {} });
      return await job(peer, updates);
    } finally {
      peer.close();
    }
  }

  /** Asks the agent to drop its own copy of a session. */
  async deleteSession(agentSessionId: string, cwd: string): Promise<void> {
    await this.withAgent(cwd, (peer) => peer.request('session/delete', { sessionId: agentSessionId }));
  }

  /** Every session the agent has on record, newest first as it lists them. */
  async listSessions(): Promise<AgentSessionSummary[]> {
    return this.withAgent(tmpdir(), async (peer) => {
      const out: AgentSessionSummary[] = [];
      let cursor: string | undefined;
      const cursors = new Set<string>();
      // ACP agents choose the page size. Allow even one-row pages to fill the
      // local session window, but bound agents that keep minting new cursors.
      const maxPages = 2_000;
      for (;;) {
        const res = await peer.request('session/list', cursor ? { cursor } : {});
        for (const s of res?.sessions ?? []) {
          out.push({ id: String(s.sessionId), cwd: String(s.cwd ?? ''), title: sanitizeSessionTitle(String(s.title ?? '')), updatedAt: s.updatedAt ?? null });
        }
        cursor = res?.nextCursor ?? undefined;
        if (!cursor) return out;
        // Reject incomplete scans so LocalSessions retains its last good index.
        if (cursors.has(cursor)) throw new Error('ACP returned a repeated session cursor');
        cursors.add(cursor);
        if (cursors.size >= maxPages) throw new Error('ACP session list exceeded the page limit');
      }
    });
  }

  /**
   * Loading a session makes the agent replay its history as updates, all of them before it answers
   * the load request. Nothing is sent to the model and the session is not changed.
   */
  async loadHistory(agentSessionId: string, cwd: string): Promise<HistoryTurn[]> {
    return this.withAgent(cwd, async (peer, updates) => {
      await peer.request('session/load', { sessionId: agentSessionId, cwd, mcpServers: [] });
      return turnsFromAcpReplay(updates, (text) => this.isAgentNote(text));
    });
  }

  /** Whether a replayed user message is one the agent wrote itself. See turnsFromAcpReplay. */
  protected isAgentNote(_text: string): boolean {
    return false;
  }

  /**
   * How this agent is told where a copy stops, as the `_meta` of `session/fork`. ACP itself has no
   * field for it, so each agent has its own; the default is that there is no way. See airForkPoint
   * for the one Claude and TRAE CLI share.
   */
  protected forkPointMeta(_forkRef: string): Record<string, unknown> | undefined {
    return undefined;
  }

  async forkSession(agentSessionId: string, cwd: string, forkRef?: string, intoCwd?: string): Promise<string> {
    const meta = forkRef ? this.forkPointMeta(forkRef) : undefined;
    if (forkRef && !meta) throw new Error('this agent can only copy a whole conversation');
    // The copy is asked for from where it will run, so the agent files it under that directory.
    const where = intoCwd ?? cwd;
    return this.withAgent(where, async (peer) => {
      const res = await peer.request('session/fork', { sessionId: agentSessionId, cwd: where, mcpServers: [], ...(meta ? { _meta: meta } : {}) });
      if (!res?.sessionId) throw new Error('the agent did not return a session id for the fork');
      return String(res.sessionId);
    });
  }

  async start(opts: StartOptions): Promise<AgentSession> {
    return (await this.open(opts)).session;
  }

  /** Starts a session and also returns the config options the agent reported for it. */
  protected async open(opts: StartOptions, probe = false): Promise<{ session: AcpSession; configOptions: ConfigOption[] }> {
    const [bin, ...args] = this.command;
    const child = spawn(bin, args, { cwd: opts.cwd, stdio: ['pipe', 'pipe', 'pipe'], env: sessionEnvironment(this.env, opts.coordinationEnv) });

    // The session object is created after the peer, but the peer's handlers need it.
    // Route through a holder so both can reference each other without a cycle at construction.
    const holder: { session: AcpSession | null } = { session: null };
    const peer = new JsonRpcPeer(
      child,
      {
        onNotification: (method, params: any) => {
          if (method === '$/cancel_request') return holder.session?.cancelPermission(params?.requestId);
          if (method !== 'session/update') return;
          if (holder.session && params?.sessionId !== holder.session.agentSessionId) return;
          // Commands can arrive before the session object exists, so the adapter keeps them itself.
          if (params?.update?.sessionUpdate === 'available_commands_update') {
            const list: SlashCommand[] = (params.update.availableCommands ?? []).map((c: any) => ({
              name: String(c.name).replace(/^\//, ''),
              description: c.description ?? '',
              ...(c.input?.hint ? { hint: String(c.input.hint) } : {}),
            }));
            this.commandsByCwd.set(opts.cwd, list);
            this.latestCommands = list;
            return;
          }
          holder.session?.onUpdate(params?.update);
        },
        onRequest: async (method, params, id) => {
          if (method === 'session/request_permission') return holder.session?.onPermission(params, id) ?? { outcome: { outcome: 'cancelled' } };
          if (method === 'elicitation/create') return holder.session?.onElicitation(params);
          return undefined; // fs/* and terminal/* are not advertised, so the agent should not call them
        },
        onClosed: () => holder.session?.onPeerClosed(),
      },
      `${this.id}-acp`,
    );

    let timedOut = false;
    const timer = probe ? setTimeout(() => { timedOut = true; peer.close(); }, 30000) : undefined;
    try {
      await peer.request('initialize', {
        protocolVersion: 1,
        clientCapabilities: { elicitation: { form: {} } },
      });

      const initial = opts.resumeId ? {} : this.initialSessionOptions(opts);
      const startParams = { cwd: opts.cwd, mcpServers: [], ...(initial.meta ? { _meta: initial.meta } : {}) };
      let sessionId: string;
      let info: any;
      if (opts.resumeId) {
        info = await peer.request(this.resumeVia, { sessionId: opts.resumeId, ...startParams });
        sessionId = opts.resumeId;
      } else {
        info = await peer.request('session/new', startParams);
        sessionId = info.sessionId as string;
      }

      const offeredModes: string[] = (info?.modes?.availableModes ?? []).map((m: any) => m.id);
      const configOptions: ConfigOption[] = info?.configOptions ?? [];

      const session = new AcpSession(sessionId, peer, this.modeIds, offeredModes, effortConfigIdOf(configOptions), (emit, onThinking) => this.liveUsage(sessionId, opts.cwd, emit, onThinking), configOptions, this.backgroundIdleMs, this.syncThinking, this.scheduleDetachIdleMs);
      session.onQuota = quota => this.onQuotaObserved?.(quota);
      this.configureSession(session, peer, opts, child.pid);
      holder.session = session;
      // An agent without session modes (DeepSeek Harness) has no permission level to set; set_mode
      // would only be rejected, and a plan the hub somehow still carries is refused up front.
      if (opts.permissionMode && this.capabilities.permissionModes.length > 0) await session.setPermissionMode(opts.permissionMode);
      if (opts.workMode === 'plan') {
        if (!this.capabilities.workModes?.includes('plan')) throw new Error('此 agent 不支持计划模式');
        await session.setWorkMode('plan');
      }
      session.onWorkMode = opts.onWorkMode;
      if (opts.model && !initial.model) await session.setModel(opts.model);
      if (opts.effort && !initial.effort) await session.setEffort(opts.effort);
      if (opts.speed != null) await session.setSpeed(opts.speed);
      session.onSpeed = opts.onSpeed;
      return { session, configOptions };
    } catch (err) {
      peer.close();
      throw timedOut ? new Error('模型读取超时') : err;
    } finally { clearTimeout(timer); }
  }
}
