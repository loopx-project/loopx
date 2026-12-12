import { execFile } from 'node:child_process';
import { basename, dirname } from 'node:path';
import { promisify } from 'node:util';
import { HttpError } from '../../errors.js';
import type { LoopxCli } from './status.js';
import { CoreError, coreJson } from './core.js';
import type { SessionOrigin } from './session-reader.js';

export type HandoffTarget = { model: string; effort: string; subscriptionSlot?: string };
export interface HandoffCheckpoint extends HandoffTarget {
  source: SessionOrigin;
  revision: string;
  phase: 'creating' | 'reading' | 'releasing' | 'activating' | 'completed';
  autoContinue?: boolean;
  sourceUpdatedAt?: string;
  sessionId?: string;
  clientTurnId: string;
  /** Binds a reply across restarts even when the installed reader's path has changed. */
  promptDigest?: string;
  turnId?: string;
}

interface Attachment { host_surface: string; session_id: string; goal_id: string; agent_id: string }
interface Goal {
  id: string;
  status: string;
  activation_state: string;
  registry_member: boolean;
  coordination: { registered_agents: string[]; thread_agent_bindings: Array<{ thread_id: string; agent_id: string; host_surface: string }> };
  host_thread_activity: { schema_version: string; observed_at: string; completeness: string;
    threads: Array<{ state: string; reason?: string; agent_id: string; host_surface: string }> };
}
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
  messages: Array<{ turn_id: string; role: string; text: string }>;
}

export function requireHandoff(ok: unknown, code: string): asserts ok {
  if (!ok) throw new HttpError(409, code, { code: 'handoff_' + code });
}

/** Only Core can resolve the registered Agent, admit the receiver, or retire an exact host binding. */
export class HandoffCore {
  constructor(private readonly core: URL, private readonly cli: LoopxCli) {}

  private async request<T>(path: string, body?: unknown, timeoutMs = 60_000) {
    requireHandoff(this.core.protocol === 'http:' && ['localhost', '127.0.0.1', '[::1]'].includes(this.core.hostname)
      && this.cli.registry && basename(this.cli.registry) === 'registry.global.json', 'local_only');
    const result = await coreJson<T & { ok?: boolean }>(path, { body, redirect: 'error', timeoutMs }, this.core);
    requireHandoff(result && (path.startsWith('/status.json?') ? result.ok !== false : result.ok === true), 'incomplete');
    return result;
  }

  async subscriptions(): Promise<string[]> {
    try {
      const result = await this.request<{ slots: string[] }>('/api/chat/managed-subscriptions', undefined, 12_000);
      if (Array.isArray(result.slots) && result.slots.length <= 16 && result.slots.every(s =>
        typeof s === 'string' && /^[a-z][a-z0-9-]{0,23}$/.test(s) && s !== 'openai-api')) {
        return [...new Set(result.slots)];
      }
    } catch { /* Older cores and offline account owners still support the default route. */ }
    return [];
  }

  async options(goalId: string) {
    const [cap, catalog] = await Promise.all([
      this.request<{ adapters: Array<{ agent_id: string; adapter_kind: string; available: boolean; tool_calls: boolean; trust_scope: string }> }>('/api/chat/capabilities'),
      this.request<{ agent_id: string; supported: boolean; model: { options: Array<{ value: string; label: string; reasoning_efforts: string[] }> } }>(
        '/api/chat/agent-model-options', { goal_id: goalId, agent_id: 'codex' }),
    ]);
    requireHandoff(cap.adapters?.some(a => a.agent_id === 'codex' && a.adapter_kind === 'codex_app_server'
      && a.available === true && a.tool_calls === true && a.trust_scope === 'read_only')
      && catalog.agent_id === 'codex' && catalog.supported === true && Array.isArray(catalog.model?.options), 'executor');
    const options = catalog.model.options.flatMap(o => {
      const efforts = Array.isArray(o.reasoning_efforts) ? o.reasoning_efforts.filter(e => typeof e === 'string' && e.trim()) : [];
      return typeof o.value === 'string' && o.value.trim() && efforts.length ? [{ id: o.value, label: o.label || o.value, efforts }] : [];
    });
    requireHandoff(options.length, 'executor');
    return options;
  }

  async observe(goalId: string, host: SessionOrigin['host'], sessionId: string, previous?: HandoffCheckpoint, detached = false, pi?: SessionOrigin['pi']) {
    requireHandoff(host === 'pi' ? pi && pi.goalId === goalId && pi.sessionKey : !pi, 'host_wake');
    const threadId = pi?.sessionKey ?? sessionId;
    const isSource = (id: string) => id === sessionId || id === threadId;
    const releasing = previous?.phase === 'releasing' || previous?.phase === 'activating';
    const [attached, status] = await Promise.all([
      this.request<{ bindings: Attachment[]; managed_upstream_complete: boolean; managed_upstream_sessions: Array<{ session_id: string }> }>('/api/attached-sessions'),
      this.request<{ run_history: { goals: Goal[] } }>('/status.json?goal_id=' + encodeURIComponent(goalId)),
    ]);
    requireHandoff(attached.managed_upstream_complete === true && Array.isArray(attached.bindings)
      && Array.isArray(attached.managed_upstream_sessions) && !attached.managed_upstream_sessions.some(s => isSource(s.session_id)), 'incomplete');
    const matches = attached.bindings.filter(row => isSource(row.session_id));
    requireHandoff(matches.every(row => row.session_id === threadId), 'binding');
    if (detached) requireHandoff(releasing && !matches.length, 'release');
    const agentId = matches[0]?.agent_id ?? (releasing ? previous.source.agentId : null);
    requireHandoff(typeof agentId === 'string' && /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,119}$/.test(agentId)
      && (matches.length === 1 && matches[0]!.host_surface === host && matches[0]!.goal_id === goalId || releasing && !matches.length), 'binding');
    requireHandoff(!pi || pi.agentId === agentId, 'binding');
    const goals = status?.run_history?.goals?.filter(g => g.id === goalId);
    const goal = goals?.[0];
    requireHandoff(goals?.length === 1 && goal?.registry_member === true && goal.status === 'active' && goal.activation_state === 'active'
      && goal.coordination?.registered_agents?.includes(agentId), 'binding');
    // Activity has no thread ID. A host can be matched only when it contributes
    // exactly one binding and one observation. Preserve a different archived host.
    const peers = attached.bindings.filter(r => r.goal_id === goalId && r.agent_id === agentId);
    const rows = goal.coordination.thread_agent_bindings?.filter(b => b.agent_id === agentId || isSource(b.thread_id));
    requireHandoff(rows?.length === peers.length && new Set(peers.map(p => p.host_surface)).size === peers.length
      && peers.every(p => p.session_id && (p.session_id === threadId || p.host_surface !== host)
        && rows.some(b => b.agent_id === agentId && b.thread_id === p.session_id && b.host_surface === p.host_surface)), 'binding');
    if (peers.length) {
      const activity = goal.host_thread_activity;
      const observations = activity?.threads?.filter(t => t.agent_id === agentId);
      requireHandoff(activity?.schema_version === 'loopx_host_thread_activity_v0' && activity.completeness === 'complete'
        && Math.abs(Date.now() - Date.parse(activity.observed_at)) < 120_000
        && observations?.length === peers.length, 'busy');
      for (const peer of peers) {
        const states = observations.filter(t => t.host_surface === peer.host_surface);
        const original = peer.session_id === threadId;
        const state = states[0];
        // The Core activity probe has no Pi reader. Only the verified manual
        // pause may supply that missing observation, never override a busy host.
        const paused = original && pi && state?.state === 'unknown' && state.reason === 'unsupported_host';
        requireHandoff(states.length === 1 && (paused || state?.state === (original ? 'idle' : 'archived')), original ? 'busy' : 'binding');
      }
    }
    const sessions = await this.sessions(goalId, agentId);
    const source = { goalId, agentId, host, sessionId, ...(pi ? { pi } : {}), goalInstanceId: sessions.goal_instance_id };
    const old = previous?.source;
    requireHandoff(!old || old.agentId === agentId && old.goalId === goalId && old.host === host && old.sessionId === sessionId
      && old.goalInstanceId === source.goalInstanceId, 'binding');
    requireHandoff(!old || old.pi?.sessionKey === pi?.sessionKey && old.pi?.generation === pi?.generation, 'changed');
    requireHandoff(previous?.sessionId ? sessions.sessions.length === 1 && sessions.sessions[0]!.session_id === previous.sessionId
      : !sessions.sessions.length, 'conflict');
    return source;
  }

  private async sessions(goalId: string, agentId: string) {
    const sessions = await this.request<{ schema_version: string; goal_id: string; managed_agent_id: string; goal_instance_id: string | null; sessions: ManagedSession[] }>(
      '/api/chat/sessions?' + new URLSearchParams({ goal_id: goalId, managed_agent_id: agentId }));
    requireHandoff(sessions.schema_version === 'loopx_chat_session_list_v1' && sessions.goal_id === goalId
      && sessions.managed_agent_id === agentId && (sessions.goal_instance_id === null || typeof sessions.goal_instance_id === 'string')
      && Array.isArray(sessions.sessions), 'incomplete');
    return sessions;
  }

  /** Refresh a pointer with outline metadata only. A replacement session never inherits the row. */
  async activity({ source, sessionId }: HandoffCheckpoint) {
    const list = await this.sessions(source.goalId, source.agentId);
    const session = list.sessions.find(s => s.session_id === sessionId && s.goal_id === source.goalId
      && s.managed_agent_id === source.agentId && s.session_mode === 'managed_runtime'
      && (s.goal_instance_id ?? null) === source.goalInstanceId && list.goal_instance_id === source.goalInstanceId);
    return session?.last_activity_at ?? session?.updated_at;
  }

  private async local(args: string[]) {
    const [exe, ...prefix] = this.cli.command;
    const registry = this.cli.registry;
    requireHandoff(registry && basename(registry) === 'registry.global.json', 'local_only');
    return promisify(execFile)(exe, [...prefix, '--runtime-root', dirname(registry), '--registry', registry, '--format', 'json', ...args],
      { cwd: this.cli.cwd, timeout: 45_000, maxBuffer: 1024 * 1024, env: { ...process.env, LOOPX_USAGE_PING: '0' } })
      .then(({ stdout }) => JSON.parse(stdout)).catch(() => null);
  }

  /** Read the registered Goal's policy. The managed Turn admission owns the clock and reservation. */
  async cadence({ goalId, agentId }: SessionOrigin) {
    const policy = await this.local(['automation-cadence', '--goal-id', goalId, '--agent-id', agentId]);
    const minutes = policy?.min_interval_minutes;
    const eligible = policy?.eligibility?.eligible_now;
    const next = policy?.eligibility?.next_eligible_at_ms;
    requireHandoff(policy?.ok === true && policy.schema_version === 'automation_cadence_result_v1'
      && policy.goal_id === goalId && policy.agent_id === agentId && Number.isSafeInteger(minutes) && minutes >= 0
      && (eligible === null || typeof eligible === 'boolean') && (next === null || Number.isSafeInteger(next))
      && (minutes === 0 ? policy.enabled === false : policy.enabled === true && policy.pre_model_admission === 'managed_turn_only'
        && policy.enforcement === 'managed_turn_atomic_admission_and_schedule_recommendation'), 'cadence');
    return { minIntervalMinutes: minutes as number, eligibleNow: eligible as boolean | null, nextEligibleAtMs: next as number | null };
  }

  /** Reuse the exact-binding CLI for both cleanup and a fresh, non-writing readback. */
  async unbind(source: SessionOrigin, action: 'preview' | 'release' | 'verify', replay = false) {
    const execute = action === 'release';
    const watchdog = source.host === 'agy' && process.platform === 'darwin';
    const registry = this.cli.registry!;
    const threadId = source.pi?.sessionKey ?? source.sessionId;
    const args = ['unbind-agent-thread', '--goal-id', source.goalId, '--host-surface', source.host,
      '--agent-id', source.agentId, '--thread-id', threadId];
    if (source.host === 'agy') args.push('--with-agy-hooks');
    if (watchdog) args.push('--with-agy-watchdog');
    if (execute) args.push('--execute');
    const result = await this.local(args);
    requireHandoff(result?.ok === true && result.goal_id === source.goalId && result.global_registry === registry
      && result.thread_id === threadId && result.host_surface === source.host && result.agent_id === source.agentId
      && result.execute === execute && result.dry_run === !execute && result.binding?.status === 'missing'
      && result.binding.thread_id === threadId && result.binding.host_surface === source.host && result.binding.agent_id === null
      && (action === 'verify' ? result.changed === false : result.changed === true || replay && result.changed === false)
      && (execute ? result.global_sync?.ok === true && result.registration_readback?.verified === true
        && result.written === result.changed : result.written === false), 'release');
    if (source.host !== 'agy') return false;
    const hooks = result.antigravity_hooks?.status;
    const job = result.antigravity_watchdog;
    requireHandoff(hooks === 'absent' || action !== 'verify' && hooks === (execute ? 'retired' : 'would_retire'), 'continuation');
    if (watchdog) {
      requireHandoff(job?.ok === true && job.operation === 'uninstall-launchd' && job.dry_run === !execute
        && job.uninstalled === execute && (execute ? job.loaded === false
          : typeof job.exists === 'boolean' && (action !== 'verify' || !job.exists)), 'continuation');
    }
    return hooks !== 'absent' || watchdog && job.exists === true;
  }

  async create({ source, model, effort, subscriptionSlot }: HandoffCheckpoint) {
    const result = await this.request<{ session_id: string; resumed: boolean; session: ManagedSession }>('/api/chat/sessions',
      { mode: 'new', goal_id: source.goalId, managed_agent_id: source.agentId, agent_id: 'codex',
        agent_model_id: model, agent_reasoning_effort: effort, ...(subscriptionSlot ? { subscription_slot: subscriptionSlot } : {}) });
    requireHandoff(result.session?.subscription_slot === subscriptionSlot, 'subscription');
    requireHandoff(result.resumed === false && result.session_id === result.session?.session_id && /^[a-f0-9]{32}$/.test(result.session_id), 'receiver');
    return result.session_id;
  }

  async receiver(checkpoint: HandoffCheckpoint) {
    const { source, sessionId, model, effort } = checkpoint;
    const view = await this.request<ChatView>(`/api/chat/sessions/${sessionId}?message_order=tail&message_limit=8`);
    const s = view.session;
    requireHandoff(view.schema_version === 'loopx_chat_store_v1' && s?.session_id === sessionId
      && s.goal_id === source.goalId && (s.goal_instance_id ?? null) === source.goalInstanceId
      && s.managed_agent_id === source.agentId && s.channel_id === 'agent.' + source.agentId && s.session_mode === 'managed_runtime'
      && s.agent_id === 'codex' && s.executor_endpoint_id === 'codex' && s.agent_model_id === model
      && s.subscription_slot === checkpoint.subscriptionSlot && s.agent_reasoning_effort === effort && s.status !== 'closed'
      && (checkpoint.phase === 'activating' || s.continue_goal !== true) && Array.isArray(view.messages), 'receiver');
    return view;
  }

  async submit({ sessionId, clientTurnId }: HandoffCheckpoint, message: string) {
    const sent = await this.request<{ session_id: string; turn_id: string }>(`/api/chat/sessions/${sessionId}/turns`,
      { message, client_turn_id: clientTurnId });
    requireHandoff(sent.session_id === sessionId && /^[a-f0-9]{32}$/.test(sent.turn_id), 'receiver');
    return sent.turn_id;
  }

  private async continuation({ source, sessionId }: HandoffCheckpoint) {
    const native = await this.request<{ session_id: string; managed_agent_id: string; available: boolean; continue_goal?: boolean; can_prepare_continuation?: boolean }>(
      `/api/chat/sessions/${sessionId}/native-turn?` + new URLSearchParams({ agent_id: source.agentId }));
    requireHandoff(native.session_id === sessionId && native.managed_agent_id === source.agentId
      && (native.available === true || native.continue_goal === true)
      && (native.continue_goal === undefined || typeof native.continue_goal === 'boolean'), 'receiver');
    return native;
  }

  /** The owner may need to create an independent Git worktree. Never spend a Turn to test eligibility. */
  async prepare(checkpoint: HandoffCheckpoint) {
    const { sessionId, source } = checkpoint;
    const native = await this.continuation(checkpoint);
    requireHandoff(native.available && !native.continue_goal, 'receiver');
    if (native.can_prepare_continuation === undefined) return; // Earlier Core only supports checking on the next wake.
    requireHandoff(native.can_prepare_continuation === true, 'prepare');
    try {
      const result = await this.request<{ session_id: string; managed_agent_id: string; continuation?: { state?: string } }>(
        `/api/chat/sessions/${sessionId}/native-turn`, { agent_id: source.agentId, prepare_continuation: true }, 120_000);
      requireHandoff(result.session_id === sessionId && result.managed_agent_id === source.agentId
        && ['eligible', 'waiting', 'scheduled'].includes(result.continuation?.state ?? ''), 'prepare');
    } catch {
      requireHandoff(false, 'prepare');
    }
  }

  /** Only a confirmed idle, disabled receiver may go back to reading on the release fence.
   * Preview is read-only. Apply repeats this check even when the caller refreshed moments ago. */
  async recoverActivation(checkpoint: HandoffCheckpoint): Promise<HandoffCheckpoint> {
    requireHandoff(checkpoint.phase === 'activating' && checkpoint.sessionId && checkpoint.turnId, 'receiver');
    const native = await this.continuation(checkpoint);
    if (native.continue_goal === true) return checkpoint;
    requireHandoff(native.continue_goal === false, 'receiver');
    const released: HandoffCheckpoint = { ...checkpoint, phase: 'releasing' };
    const view = await this.receiver(released);
    const last = view.messages.at(-1);
    requireHandoff(view.session.status === 'ready' && !view.session.active_turn_id && !view.active_turn
      && last?.role === 'agent' && last.turn_id === checkpoint.turnId, 'receiver');
    await this.confirmDetached(released);
    return released;
  }

  /** No manual model kick. Native admission honors the existing clock, lease and budget. */
  async activate(checkpoint: HandoffCheckpoint, beforeEnable: () => Promise<void>) {
    const { sessionId, source } = checkpoint;
    requireHandoff((checkpoint.phase === 'releasing' || checkpoint.phase === 'activating') && checkpoint.autoContinue && sessionId, 'receiver');
    const { session, active_turn } = await this.receiver(checkpoint);
    await this.confirmDetached(checkpoint);
    if ((await this.continuation(checkpoint)).continue_goal) {
      requireHandoff(checkpoint.phase === 'activating', 'receiver');
      return session; // interrupted after a successful enable
    }
    requireHandoff(checkpoint.phase === 'releasing' && session.status === 'ready' && !session.active_turn_id && !active_turn, 'receiver');
    await beforeEnable();
    await this.request(`/api/chat/sessions/${sessionId}/native-turn`, { agent_id: source.agentId, continue_goal: true });
    requireHandoff((await this.continuation(checkpoint)).continue_goal, 'activation');
    return session;
  }

  private async confirmDetached(checkpoint: HandoffCheckpoint) {
    const { goalId, host, sessionId } = checkpoint.source;
    await this.observe(goalId, host, sessionId, checkpoint, true, checkpoint.source.pi);
  }

  async verify(checkpoint: HandoffCheckpoint, retired: boolean) {
    const [view, native] = await Promise.all([this.receiver(checkpoint), this.continuation(checkpoint)]);
    requireHandoff(!native.continue_goal && view.session.status === 'ready' && !view.session.active_turn_id && !view.active_turn, 'receiver');
    if (retired) await this.confirmDetached(checkpoint);
    return view;
  }
}

export function handoffFailure(err: unknown): HttpError {
  if (err instanceof HttpError) return err;
  if (err instanceof CoreError) return new HttpError(502, 'Core unavailable', { code: 'handoff_core' });
  return new HttpError(409, 'Original session unavailable', { code: 'handoff_original' });
}
