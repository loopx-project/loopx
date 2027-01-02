import { localCore } from './proxy.js';
import { HttpError } from '../../errors.js';
import { knownPermission, permissionRequest, permissions, preparedContinuationState, supportsTurnPrecondition, type PermissionMode } from './handoff-destination.js';
import { CoreError, coreJson } from './core.js';

export type ManagedAddress = { goalId: string; agentId: string; goalInstanceId: string | null };

export function managedDirectoryPath(goalId: string, agentId: string, sessionId?: string) {
  const query = new URLSearchParams({ goal_id: goalId, managed_agent_id: agentId });
  if (sessionId) query.set('session_id', sessionId);
  return '/api/chat/sessions?' + query;
}

export interface ManagedInitialAttachment {
  name?: string;
  data_url: string;
}
export interface ManagedInitialInput {
  text?: string;
  attachments?: ManagedInitialAttachment[];
}
type Pointer = { source: ManagedAddress; sessionId?: string };
type Target = {
  source: ManagedAddress;
  unrestrictedExecutor?: string;
  permissionMode?: PermissionMode;
  continueGoal?: boolean;
  initialInput?: ManagedInitialInput;
  model?: string;
  effort?: string;
  subscriptionSlot?: string;
};
export interface ManagedSession {
  goal_id: string;
  managed_agent_id: string;
  goal_instance_id?: string | null;
  session_mode: string;
  session_id: string;
  channel_id: string;
  agent_id: string;
  executor_endpoint_id: string;
  managed_permission?: { required_mode: string; adapter_mode: string | null };
  agent_model_id: string | null;
  agent_reasoning_effort: string | null;
  requested_agent_model_id?: string | null;
  requested_agent_reasoning_effort?: string | null;
  agent_service_tier?: string | null;
  subscription_slot?: string;
  status: string;
  active_turn_id: string | null;
  last_error_code?: string | null;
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

function codexPermission(session: ManagedSession) {
  // Earlier Core releases had a fixed workspace permission and no projection.
  return session.managed_permission === undefined ? 'workspace_write' : session.managed_permission?.required_mode;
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

  async executor(unrestrictedExecutor?: string, fullAccess = false) {
    const capabilitiesPath = '/api/chat/capabilities';
    if (unrestrictedExecutor !== undefined) {
      const cap = await this.request<{ adapters: Record<string, unknown>[] }>(capabilitiesPath);
      const rows = cap.adapters?.filter(row => row.agent_id === unrestrictedExecutor);
      const row = rows?.[0];
      // Ordinary Chat is unavailable for a runtime without a read-only sandbox (except claude-code's
      // dedicated read-only CLI adapter). Only Core's explicit managed capability authorizes unrestricted OAR.
      const validOarRow = row?.source === 'builtin_oar' && row.adapter_kind === 'oar_runtime'
        && row.trust_scope === 'unrestricted_native';
      const validClaudeRow = unrestrictedExecutor === 'claude-code' && row?.source === 'builtin'
        && row.adapter_kind === 'claude_code_cli' && row.trust_scope === 'read_only'
        && row.oar_runtime_id === 'claude';
      this.require(rows?.length === 1 && (validOarRow || validClaudeRow)
        && row?.managed_session_supported === true && row.managed_unrestricted_available === true
        && row.tool_calls === true
        && (row.available === true || (row.available === false && row.unavailable_reason === 'oar_read_only_unavailable')), 'executor');
      return;
    }
    const cap = await this.request<{ adapters: Array<{ agent_id: string; adapter_kind: string; available: boolean; tool_calls: boolean; trust_scope: string }> }>(capabilitiesPath);
    this.require(cap.adapters?.some(a => a.agent_id === 'codex' && a.adapter_kind === 'codex_app_server'
      && a.available === true && a.tool_calls === true && a.trust_scope === 'read_only'), 'executor');
    if (fullAccess) {
      const codex = cap.adapters.find(a => a.agent_id === 'codex') as Record<string, unknown> | undefined;
      if (!codex || !supportsTurnPrecondition(cap.adapters) || codex.managed_handoff_supported !== true
        || codex.managed_session_supported !== true || !permissions(codex)?.includes('unrestricted_explicit')) {
        throw new HttpError(400, 'Full access requires a compatible Core', { code: 'managed_launch_unavailable' });
      }
    }
    return cap.adapters;
  }

  protected async sessions(goalId: string, agentId: string, sessionId?: string, timeoutMs?: number) {
    const sessions = await this.request<{ schema_version: string; goal_id: string; managed_agent_id: string; goal_instance_id: string | null; sessions: ManagedSession[] }>(
      managedDirectoryPath(goalId, agentId, sessionId), undefined, timeoutMs ?? (sessionId ? 5_000 : undefined));
    this.require(sessions.schema_version === 'loopx_chat_session_list_v1' && sessions.goal_id === goalId
      && sessions.managed_agent_id === agentId && (sessions.goal_instance_id === null || typeof sessions.goal_instance_id === 'string')
      && Array.isArray(sessions.sessions), 'incomplete');
    return sessions;
  }

  /** Reads the authoritative goal_instance_id from Core without mutating anything. */
  async listSessions(goalId: string, agentId: string) {
    return this.sessions(goalId, agentId);
  }

  async goalInstanceId(goalId: string, agentId: string, timeoutMs?: number): Promise<string | null> {
    return (await this.sessions(goalId, agentId, undefined, timeoutMs)).goal_instance_id;
  }

  /** Reads whether a registered member already has an open Core managed_runtime session. */
  async memberDirectory(goalId: string, agentId: string): Promise<{ goalInstanceId: string | null; hasSessions: boolean }> {
    const list = await this.sessions(goalId, agentId);
    return { goalInstanceId: list.goal_instance_id, hasSessions: list.sessions.length > 0 };
  }

  /** Register a new named member on an existing Goal via Core's canonical registry owner. */
  async registerMember(goalId: string, agentId: string): Promise<{
    registered: boolean;
    conflict?: boolean;
    registeredAgents?: string[];
  }> {
    this.require(localCore(this.core), 'local_only');
    try {
      const result = await coreJson<{
        ok?: boolean;
        agent_id?: string;
        registered_agents?: string[];
      }>('/api/chat/goals/agents', {
        body: { goal_id: goalId, agent_id: agentId, require_new: true },
        redirect: 'error',
        timeoutMs: 30_000,
      }, this.core);
      this.require(result?.ok === true, 'incomplete');
      return {
        registered: true,
        registeredAgents: Array.isArray(result.registered_agents) ? result.registered_agents : undefined,
      };
    } catch (error) {
      if (error instanceof CoreError && error.status === 409) {
        const body = error.body as { error_kind?: unknown; registered_agents?: unknown } | undefined;
        if (body?.error_kind === 'agent_identity_already_registered') {
          return {
            registered: false,
            conflict: true,
            registeredAgents: Array.isArray(body.registered_agents)
              ? body.registered_agents.filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
              : undefined,
          };
        }
      }
      throw error;
    }
  }

  /** Submit the user's opening message directly to an idle managed session when auto-continue is off. */
  async submitInitialTurn(sessionId: string, input: ManagedInitialInput, clientTurnId: string): Promise<string> {
    const sent = await this.request<{ session_id: string; turn_id: string }>(
      `/api/chat/sessions/${encodeURIComponent(sessionId)}/turns`,
      {
        message: input.text ?? '',
        client_turn_id: clientTurnId,
        ...(input.attachments?.length ? { attachments: input.attachments } : {}),
      },
      30_000,
    );
    this.require(sent.session_id === sessionId && typeof sent.turn_id === 'string' && sent.turn_id.trim().length > 0, 'receiver');
    return sent.turn_id;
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

  protected matchesReceiver(s: ManagedSession, sessionId: string | undefined, { source, model, effort, subscriptionSlot, unrestrictedExecutor, permissionMode }: Target) {
    return typeof sessionId === 'string' && /^[a-f0-9]{32}$/.test(sessionId) && s?.session_id === sessionId
      && s.goal_id === source.goalId && s.goal_instance_id === source.goalInstanceId
      && s.managed_agent_id === source.agentId && s.channel_id === 'agent.' + source.agentId && s.session_mode === 'managed_runtime'
      && s.agent_id === (unrestrictedExecutor ?? 'codex') && s.executor_endpoint_id === s.agent_id && s.subscription_slot === subscriptionSlot
      && (s.agent_model_id === null || (typeof s.agent_model_id === 'string' && s.agent_model_id.trim() !== ''))
      && (s.agent_reasoning_effort === null || typeof s.agent_reasoning_effort === 'string')
      && (unrestrictedExecutor !== undefined || permissionMode === undefined || codexPermission(s) === permissionMode)
      && (model === undefined || s.agent_model_id === model)
      && (s.requested_agent_model_id == null || s.requested_agent_model_id === s.agent_model_id)
      && (effort === undefined || s.agent_reasoning_effort === effort)
      && (s.requested_agent_reasoning_effort == null || s.requested_agent_reasoning_effort === s.agent_reasoning_effort);
  }

  async create(target: Target) {
    return (await this.openReceiver(target)).session_id;
  }

  private async openReceiver(target: Target) {
    const { source, model, effort, subscriptionSlot, initialInput } = target;
    const hasInitialInput = Boolean(initialInput && (initialInput.text || initialInput.attachments?.length));
    // Both launch and handoff require an empty directory at creation, across all executors.
    const result = await this.request<{ schema_version: string; session_id: string; resumed: boolean; session: ManagedSession;
      goal_id: string; agent_id: string; agent_model_id: string | null }>('/api/chat/sessions',
      { mode: 'new', goal_id: source.goalId, managed_agent_id: source.agentId, agent_id: target.unrestrictedExecutor ?? 'codex',
        if_no_managed_session: { goal_instance_id: source.goalInstanceId, ...(subscriptionSlot === undefined ? { subscription_slot: null } : {}) },
        ...(hasInitialInput ? { initial_input: initialInput } : {}),
        agent_model_id: model, agent_reasoning_effort: effort, subscription_slot: subscriptionSlot });
    const s = result.session;
    this.require(s?.subscription_slot === subscriptionSlot, 'subscription');
    this.require(result.schema_version === 'loopx_chat_session_v1' && result.resumed === false
      && this.matchesReceiver(s, result.session_id, target) && result.goal_id === s.goal_id
      && result.agent_id === s.agent_id && result.agent_model_id === s.agent_model_id
      && s.status === 'ready' && s.active_turn_id === null && !s.continue_goal, 'receiver');
    return s;
  }

  async receiver(checkpoint: Target & Pointer, activating = false, clientTurnId?: string) {
    const { sessionId } = checkpoint;
    const query = new URLSearchParams({ message_order: 'tail', message_limit: '8' });
    if (clientTurnId !== undefined) query.set('client_turn_id', clientTurnId);
    const view = await this.request<ChatView>(`/api/chat/sessions/${sessionId}?${query}`);
    const s = view.session;
    this.require(view.schema_version === 'loopx_chat_store_v1' && this.matchesReceiver(s, sessionId, checkpoint)
      && (s.status === 'ready' || s.status === 'busy')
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
        && preparedContinuationState(result.continuation?.state), 'prepare');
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

  private async directoryReceiver(receiver: Target & Pointer) {
    const { source, sessionId } = receiver;
    const directory = await this.sessions(source.goalId, source.agentId, sessionId);
    const [row] = directory.sessions;
    this.require(directory.goal_instance_id === source.goalInstanceId && directory.sessions.length === 1
      && row && this.matchesReceiver(row, sessionId, receiver), 'receiver');
    return row;
  }

  protected async unrestrictedReceiver(receiver: Target & Pointer) {
    const row = await this.directoryReceiver(receiver);
    this.require(row.managed_permission?.required_mode === 'unrestricted_explicit'
      && row.managed_permission.adapter_mode === row.managed_permission.required_mode, 'receiver');
    return row;
  }

  private active(row: ManagedSession) {
    return row.continue_goal === true && (row.status === 'ready' || row.status === 'busy');
  }

  /** A replay needs fresh permission and activity, never another activation or conversation history. */
  async matchesLaunch(receiver: Target & Pointer) {
    const row = receiver.unrestrictedExecutor
      ? await this.unrestrictedReceiver(receiver)
      : await this.directoryReceiver(receiver);
    return receiver.continueGoal === false
      ? !row.continue_goal && (row.status === 'ready' || row.status === 'busy')
      : this.active(row);
  }

  private async launchReceiver(receiver: Target & Pointer, original?: ManagedSession, activated = false) {
    const { session, active_turn } = await this.receiver(receiver, activated);
    this.require(activated ? ['ready', 'busy'].includes(session.status)
      : session.status === 'ready' && !session.active_turn_id && !active_turn, 'receiver');
    if (original) {
      this.require(session.agent_model_id === original.agent_model_id && session.agent_reasoning_effort === original.agent_reasoning_effort
        && session.agent_service_tier === original.agent_service_tier && (activated || session.updated_at === original.updated_at), 'receiver');
    }
    if (receiver.unrestrictedExecutor) {
      const row = await this.unrestrictedReceiver(receiver);
      this.require(row.agent_model_id === session.agent_model_id && row.agent_reasoning_effort === session.agent_reasoning_effort
        && row.agent_service_tier === session.agent_service_tier, 'receiver');
      // This scoped permission read is newer than the session snapshot. A pause
      // clears continue_goal, while a legitimate wake may already be busy.
      const matchesLaunch = activated
        ? this.active(row)
        : row.status === 'ready' && !row.active_turn_id && !row.continue_goal && row.updated_at === session.updated_at;
      this.require(matchesLaunch, 'activation');
    }
    return session;
  }

  /** Opening this session admits no work. Save its identity before attempting a wake.
   * A lost reply leaves the original controls available; never start a second writer. */
  async start(target: Target, opened: (sessionId: string) => void) {
    const { source } = target;
    const list = await this.sessions(source.goalId, source.agentId);
    this.require(list.goal_instance_id === source.goalInstanceId && !list.sessions.length, 'receiver');
    // Core creates the idle receiver with its local default. Only its existing
    // revision-checked permission handoff can change that default.
    let created = await this.openReceiver({ ...target, permissionMode: undefined });
    const sessionId = created.session_id;
    const mode = target.permissionMode ?? 'workspace_write';
    if (!target.unrestrictedExecutor) {
      // The reviewed launch overrides the machine default. Do this only on the
      // returned idle revision, before any wake, with no retry after a lost reply.
      const active = codexPermission(created);
      this.require(knownPermission(active), 'receiver');
      if (mode !== active) {
        this.require(created.updated_at && created.managed_permission, 'receiver');
        const result = await this.request<{ session: ManagedSession }>(`/api/chat/sessions/${sessionId}/managed-handoff`,
          permissionRequest(source.goalId, source.goalInstanceId, source.agentId, created.updated_at, mode));
        this.require(this.matchesReceiver(result.session, sessionId, target)
          && result.session.managed_permission?.required_mode === mode && result.session.updated_at?.trim()
          && result.session.updated_at !== created.updated_at && result.session.status === 'ready'
          && result.session.active_turn_id === null && !result.session.continue_goal, 'receiver');
        created = result.session;
      }
    }
    const receiver = { ...target, sessionId, permissionMode: mode };
    // Core has acknowledged this exact idle receiver. Keep its ID even if the
    // first read is lost. Only fresh, matching state below can authorize a wake.
    opened(sessionId);
    const session = await this.launchReceiver(receiver);
    this.require(created.updated_at === session.updated_at && created.agent_model_id === session.agent_model_id
      && created.agent_reasoning_effort === session.agent_reasoning_effort && created.agent_service_tier === session.agent_service_tier, 'receiver');
    if (target.continueGoal === false) {
      return sessionId;
    }
    const guarded = await this.prepare(receiver);
    if (target.unrestrictedExecutor || target.permissionMode === 'unrestricted_explicit') this.require(guarded === true, 'prepare');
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
