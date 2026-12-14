import { HttpError } from '../../errors.js';
import { CoreError, coreJson } from './core.js';

export type ManagedAddress = { goalId: string; agentId: string; goalInstanceId: string | null };
type Pointer = { source: ManagedAddress; sessionId?: string };
type Target = { source: ManagedAddress; model?: string; effort?: string; subscriptionSlot?: string };
interface ManagedSession {
  goal_id: string;
  managed_agent_id: string;
  goal_instance_id?: string | null;
  session_mode: string;
  session_id: string;
  channel_id: string;
  agent_id: string;
  executor_endpoint_id: string;
  agent_model_id: string;
  agent_reasoning_effort: string;
  requested_agent_model_id?: string | null;
  requested_agent_reasoning_effort?: string | null;
  agent_service_tier?: string | null;
  subscription_slot?: string;
  status: string;
  active_turn_id: string | null;
  continue_goal?: boolean;
  last_activity_at?: string;
  updated_at?: string;
}
interface ChatView {
  schema_version: string;
  session: ManagedSession;
  active_turn: unknown;
  selected_turn?: { turn_id: string; terminal: boolean };
  messages: Array<{ turn_id: string; role: string; text: string }>;
}

export function localCore(core: URL) {
  return core.protocol === 'http:' && ['localhost', '127.0.0.1', '[::1]'].includes(core.hostname);
}

/** Core owns the receiver, admission and wake for both new Goals and transfers. */
export class ManagedSessions {
  constructor(private readonly core: URL) {}

  protected require(ok: unknown, code: string): asserts ok {
    if (!ok) throw new HttpError(409, code, { code: 'managed_' + code });
  }

  protected async request<T>(path: string, body?: unknown, timeoutMs = 60_000) {
    this.require(localCore(this.core), 'local_only');
    const result = await coreJson<T & { ok?: boolean }>(path, { body, redirect: 'error', timeoutMs }, this.core);
    this.require(result && (path.startsWith('/status.json?') ? result.ok !== false : result.ok === true), 'incomplete');
    return result;
  }

  async executor() {
    const cap = await this.request<{ adapters: Array<{ agent_id: string; adapter_kind: string; available: boolean; tool_calls: boolean; trust_scope: string }> }>('/api/chat/capabilities');
    this.require(cap.adapters?.some(a => a.agent_id === 'codex' && a.adapter_kind === 'codex_app_server'
      && a.available === true && a.tool_calls === true && a.trust_scope === 'read_only'), 'executor');
  }

  protected async sessions(goalId: string, agentId: string, sessionId?: string) {
    const query = new URLSearchParams({ goal_id: goalId, managed_agent_id: agentId });
    if (sessionId) query.set('session_id', sessionId);
    const sessions = await this.request<{ schema_version: string; goal_id: string; managed_agent_id: string; goal_instance_id: string | null; sessions: ManagedSession[] }>(
      '/api/chat/sessions?' + query, undefined, sessionId ? 5_000 : undefined);
    this.require(sessions.schema_version === 'loopx_chat_session_list_v1' && sessions.goal_id === goalId
      && sessions.managed_agent_id === agentId && (sessions.goal_instance_id === null || typeof sessions.goal_instance_id === 'string')
      && Array.isArray(sessions.sessions), 'incomplete');
    return sessions;
  }

  /** Refresh a pointer with outline metadata only. A replacement session never inherits the row. */
  async activity({ source, sessionId }: Pointer, duringScan: boolean) {
    if (!sessionId) return;
    const list = await this.sessions(source.goalId, source.agentId, sessionId).catch(error => {
      // Only regular scans may fall back to an older Core’s registered directory.
      if (!duringScan || !(error instanceof CoreError) || error.status !== 400) throw error;
      return this.sessions(source.goalId, source.agentId);
    });
    const session = list.sessions.find(s => s.session_id === sessionId && s.goal_id === source.goalId
      && s.managed_agent_id === source.agentId && s.session_mode === 'managed_runtime'
      && (s.goal_instance_id ?? null) === source.goalInstanceId && list.goal_instance_id === source.goalInstanceId);
    return session?.last_activity_at ?? session?.updated_at;
  }

  async create(target: Target) {
    return (await this.openReceiver(target)).session_id;
  }

  private async openReceiver({ source, model, effort, subscriptionSlot }: Target) {
    const result = await this.request<{ session_id: string; resumed: boolean; session: ManagedSession }>('/api/chat/sessions',
      { mode: 'new', goal_id: source.goalId, managed_agent_id: source.agentId, agent_id: 'codex',
        agent_model_id: model, agent_reasoning_effort: effort, ...(subscriptionSlot ? { subscription_slot: subscriptionSlot } : {}) });
    this.require(result.session?.subscription_slot === subscriptionSlot, 'subscription');
    this.require(result.resumed === false && result.session_id === result.session?.session_id && /^[a-f0-9]{32}$/.test(result.session_id), 'receiver');
    return result.session;
  }

  async receiver(checkpoint: Target & Pointer, activating = false, clientTurnId?: string) {
    const { source, sessionId, model, effort } = checkpoint;
    const query = new URLSearchParams({ message_order: 'tail', message_limit: '8' });
    if (clientTurnId !== undefined) query.set('client_turn_id', clientTurnId);
    const view = await this.request<ChatView>(`/api/chat/sessions/${sessionId}?${query}`);
    const s = view.session;
    this.require(view.schema_version === 'loopx_chat_store_v1' && s?.session_id === sessionId
      && s.goal_id === source.goalId && (s.goal_instance_id ?? null) === source.goalInstanceId
      && s.managed_agent_id === source.agentId && s.channel_id === 'agent.' + source.agentId && s.session_mode === 'managed_runtime'
      && s.agent_id === 'codex' && s.executor_endpoint_id === 'codex' && (model === undefined || s.agent_model_id === model)
      && s.subscription_slot === checkpoint.subscriptionSlot && (effort === undefined || s.agent_reasoning_effort === effort) && s.status !== 'closed'
      && (activating || s.continue_goal !== true) && Array.isArray(view.messages), 'receiver');
    return view;
  }

  protected async continuation({ source, sessionId }: Pointer) {
    const native = await this.request<{ session_id: string; managed_agent_id: string; available: boolean; continue_goal?: boolean; continuation_paused?: boolean; can_prepare_continuation?: boolean }>(
      `/api/chat/sessions/${sessionId}/native-turn?` + new URLSearchParams({ agent_id: source.agentId }));
    this.require(native.session_id === sessionId && native.managed_agent_id === source.agentId
      && (native.available === true || native.continue_goal === true)
      && (native.continue_goal === undefined || typeof native.continue_goal === 'boolean')
      && (native.continuation_paused === undefined || (typeof native.continuation_paused === 'boolean'
        && typeof native.continue_goal === 'boolean' && !(native.continuation_paused && native.continue_goal))), 'receiver');
    return native;
  }

  /** The owner may need to create an independent Git worktree. Never spend a Turn to test eligibility. */
  async prepare(checkpoint: Pointer) {
    const { sessionId, source } = checkpoint;
    const native = await this.continuation(checkpoint);
    this.require(native.available && !native.continue_goal, 'receiver');
    if (native.can_prepare_continuation === undefined) return; // Earlier Core only supports checking on the next wake.
    this.require(native.can_prepare_continuation === true, 'prepare');
    try {
      const result = await this.request<{ session_id: string; managed_agent_id: string; continuation?: { state?: string }; can_guard_launch?: boolean }>(
        `/api/chat/sessions/${sessionId}/native-turn`, { agent_id: source.agentId, prepare_continuation: true }, 120_000);
      this.require(result.session_id === sessionId && result.managed_agent_id === source.agentId
        && ['eligible', 'waiting', 'scheduled'].includes(result.continuation?.state ?? ''), 'prepare');
      this.require(result.can_guard_launch === undefined || result.can_guard_launch === true, 'prepare');
      return result.can_guard_launch;
    } catch {
      this.require(false, 'prepare');
    }
  }

  protected async enable(checkpoint: Pointer, updatedAt?: string) {
    const { sessionId, source } = checkpoint;
    await this.request(`/api/chat/sessions/${sessionId}/native-turn`, { agent_id: source.agentId, continue_goal: true,
      ...(updatedAt !== undefined && { if_session_updated_at: updatedAt }) });
    this.require((await this.continuation(checkpoint)).continue_goal, 'activation');
  }

  private async launchReceiver(receiver: Target & Pointer, original?: ManagedSession, activated = false) {
    const { session, active_turn } = await this.receiver(receiver, activated);
    this.require(activated ? ['ready', 'busy'].includes(session.status)
      : session.status === 'ready' && !session.active_turn_id && !active_turn, 'receiver');
    this.require((session.requested_agent_model_id == null || session.requested_agent_model_id === session.agent_model_id)
      && (session.requested_agent_reasoning_effort == null || session.requested_agent_reasoning_effort === session.agent_reasoning_effort), 'receiver');
    if (original) {
      this.require(session.agent_model_id === original.agent_model_id && session.agent_reasoning_effort === original.agent_reasoning_effort
        && session.agent_service_tier === original.agent_service_tier && (activated || session.updated_at === original.updated_at), 'receiver');
    }
    return session;
  }

  /** Opening this session admits no work. Save its identity before attempting a wake.
   * A lost reply leaves the original controls available; never start a second writer. */
  async start(target: Target, opened: (sessionId: string) => void) {
    const { source } = target;
    const list = await this.sessions(source.goalId, source.agentId);
    this.require(list.goal_instance_id === source.goalInstanceId && !list.sessions.length, 'receiver');
    const created = await this.openReceiver(target);
    const sessionId = created.session_id;
    const receiver = { ...target, sessionId };
    const session = await this.launchReceiver(receiver);
    opened(sessionId);
    // A pause can land after creation but before the first GET. Keep the verified
    // pointer for recovery, but never use the newer read as permission to wake.
    this.require(created.updated_at === session.updated_at, 'receiver');
    const guarded = await this.prepare(receiver);
    if (guarded) this.require(typeof created.updated_at === 'string' && created.updated_at.trim(), 'receiver');
    // Older Core versions have only readback. Never retry a guarded write without its condition.
    await this.launchReceiver(receiver, session);
    try { await this.enable(receiver, guarded ? created.updated_at : undefined); }
    catch (error) {
      if (!(error instanceof CoreError) || error.status < 500) throw error;
      // A successful write with a lost acknowledgment must never cause a second wake.
      if (!(await this.continuation(receiver)).continue_goal) throw error;
    }
    const current = await this.launchReceiver(receiver, session, true);
    this.require(guarded ? current.continue_goal === true : current.continue_goal !== false, 'activation');
    return sessionId;
  }
}
