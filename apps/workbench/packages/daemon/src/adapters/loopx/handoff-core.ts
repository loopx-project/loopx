import { createHash } from 'node:crypto';
import { execFile } from 'node:child_process';
import { basename, dirname } from 'node:path';
import { promisify } from 'node:util';
import { HttpError } from '../../errors.js';
import type { LoopxCli } from './status.js';
import { CoreError } from './core.js';
import { handoffDestinations, supportsTurnPrecondition, transferRequest, type TransferSelection } from './handoff-destination.js';
import { ManagedSessions, type ManagedSession } from './managed-sessions.js';
import type { SessionOrigin } from './session-reader.js';

export const promptDigest = (text: string) => createHash('sha256').update(text).digest('hex');

export type HandoffTarget = { model: string; effort: string; subscriptionSlot?: string; destination?: TransferSelection };
export interface HandoffCheckpoint extends HandoffTarget {
  source: SessionOrigin;
  revision: string;
  phase: 'creating' | 'reading' | 'releasing' | 'activating' | 'completed';
  autoContinue?: boolean;
  sourceUpdatedAt?: string;
  /** Anchor the first wake to the completed proof, including across retries. */
  receiverUpdatedAt?: string;
  guardLaunch?: true;
  /** Persist the original proof timestamp before replacing its executor, including on a lost response. */
  transferFrom?: string;
  transferredAt?: string;
  sessionId?: string;
  clientTurnId: string;
  /** Binds a reply across restarts even when the installed reader's path has changed. */
  promptDigest?: string;
  turnId?: string;
  priorPreparationTurnIds?: string[];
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
export function requireHandoff(ok: unknown, code: string): asserts ok {
  if (!ok) throw new HttpError(409, code, { code: 'handoff_' + code });
}

const QUOTA_READER_ERRORS = new Set(['usage_limit_exceeded', 'quota_exhausted', 'model_auth_unavailable']);
export function quotaBlockedReader(errorCode: string | null | undefined): boolean {
  return typeof errorCode === 'string' && QUOTA_READER_ERRORS.has(errorCode);
}

/** Only Core can resolve the registered Agent, admit the receiver, or retire an exact host binding. */
export class HandoffCore extends ManagedSessions {
  constructor(core: URL, private readonly cli: LoopxCli) { super(core); }

  protected override require(ok: unknown, code: string): asserts ok { requireHandoff(ok, code); }

  protected override request<T>(path: string, body?: unknown, timeoutMs?: number) {
    requireHandoff(this.cli.registry && basename(this.cli.registry) === 'registry.global.json', 'local_only');
    return super.request<T>(path, body, timeoutMs);
  }

  async claimedTasks(source: SessionOrigin) {
    const query = new URLSearchParams({ goal_id: source.goalId, agent_id: source.agentId,
      goal_instance_id: source.goalInstanceId ?? '', host_surface: source.host, session_id: source.pi?.sessionKey ?? source.sessionId });
    const result = await this.request<{ goal_id: string; agent_id: string; goal_instance_id: string | null;
      provider_revision: string; claimed_count: number; preview: unknown }>('/api/chat/todo/handoff?' + query, undefined, 15_000);
    requireHandoff(result.goal_id === source.goalId && result.agent_id === source.agentId
      && result.goal_instance_id === source.goalInstanceId, 'changed');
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
    const [adapters, catalog] = await Promise.all([
      this.executor(),
      this.request<{ agent_id: string; supported: boolean; model: { options: Array<{ value: string; label: string; reasoning_efforts: string[] }> } }>(
        '/api/chat/agent-model-options', { goal_id: goalId, agent_id: 'codex' }),
    ]);
    requireHandoff(catalog.agent_id === 'codex' && catalog.supported === true && Array.isArray(catalog.model?.options), 'executor');
    const options = catalog.model.options.flatMap(o => {
      const efforts = Array.isArray(o.reasoning_efforts) ? o.reasoning_efforts.filter(e => typeof e === 'string' && e.trim()) : [];
      return typeof o.value === 'string' && o.value.trim() && efforts.length ? [{ id: o.value, label: o.label || o.value, efforts }] : [];
    });
    requireHandoff(options.length, 'executor');
    // The attached two-stage path requires a receiver we can verify before activation.
    const destinations = handoffDestinations('codex', adapters, 'read_only').filter(target => target.unrestricted);
    return { models: options, destinations,
      guardReading: supportsTurnPrecondition(adapters) };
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

  async submit({ sessionId, clientTurnId }: HandoffCheckpoint, message: string, updatedAt?: string, resumeId?: string) {
    const sent = await this.request<{ session_id: string; turn_id: string; created?: boolean }>(`/api/chat/sessions/${sessionId}/turns`,
      { message, client_turn_id: clientTurnId, ...(updatedAt !== undefined && { if_session_updated_at: updatedAt }),
        ...(resumeId && { resume_queued_turn_id: resumeId }) });
    if (resumeId) requireHandoff(sent.created === false && sent.turn_id === resumeId, 'receiver');
    requireHandoff(sent.session_id === sessionId && /^[a-f0-9]{32}$/.test(sent.turn_id), 'receiver');
    return sent.turn_id;
  }

  route(checkpoint: HandoffCheckpoint) {
    const { destination, transferredAt } = checkpoint;
    if (!transferredAt) return checkpoint;
    requireHandoff(destination?.confirmUnrestricted === true, 'receiver');
    return { source: checkpoint.source, sessionId: checkpoint.sessionId, unrestrictedExecutor: destination.executor,
      model: destination.model, effort: destination.effort ?? undefined };
  }

  async reconcileReaderTransfer(checkpoint: HandoffCheckpoint, onRetry?: () => Promise<void>): Promise<HandoffCheckpoint> {
    const { source, sessionId, destination, turnId } = checkpoint;
    requireHandoff(checkpoint.phase === 'reading' && sessionId && turnId
      && destination?.confirmUnrestricted === true && !checkpoint.transferredAt, 'receiver');
    const directory = await this.sessions(source.goalId, source.agentId, sessionId);
    requireHandoff(directory.goal_instance_id === source.goalInstanceId && directory.sessions.length === 1, 'receiver');
    const session = directory.sessions[0]!;
    if (session.agent_id !== 'codex') return this.confirmQuotaReaderTransfer(checkpoint, session, undefined, onRetry);
    return checkpoint;
  }

  async transferReaderOnQuota(checkpoint: HandoffCheckpoint, preflight: () => Promise<void>): Promise<HandoffCheckpoint> {
    const { source, sessionId, destination, turnId } = checkpoint;
    requireHandoff(checkpoint.phase === 'reading' && sessionId && turnId
      && destination?.confirmUnrestricted === true && !checkpoint.transferredAt, 'receiver');
    const reconciled = await this.reconcileReaderTransfer(checkpoint);
    if (reconciled.transferredAt) return reconciled;
    // A second request may have failed with the same session error while preparing.
    const verifyReader = async () => {
      const { session, messages, native } = await this.verify(checkpoint, false);
      requireHandoff(quotaBlockedReader(session.last_error_code) && messages.at(-1)?.turn_id === turnId
        && !messages.some(m => m.turn_id === turnId && m.role === 'agent')
        && native.continue_goal === false && !native.continuation_paused, 'receiver');
      return session.updated_at;
    };
    await verifyReader();
    const guarded = await this.prepare(checkpoint);
    requireHandoff(guarded === true, 'launch_guard');
    const fromStamp = await verifyReader();
    requireHandoff(typeof fromStamp === 'string' && fromStamp.trim(), 'receiver');
    await preflight();
    const result = await this.request<{ session: ManagedSession }>(`/api/chat/sessions/${sessionId}/managed-handoff`,
      transferRequest(source.goalId, source.goalInstanceId, source.agentId, 'codex', fromStamp, destination), 90_000);
    return this.confirmQuotaReaderTransfer(checkpoint, result.session, fromStamp);
  }

  private async confirmQuotaReaderTransfer(checkpoint: HandoffCheckpoint, session: ManagedSession, fromStamp?: string, onRetry?: () => Promise<void>) {
    const { sessionId, turnId } = checkpoint;
    requireHandoff(sessionId && turnId, 'receiver');
    const stamp = session?.updated_at;
    requireHandoff(stamp?.trim() && (!fromStamp || stamp !== fromStamp) && session.status === 'ready'
      && !session.active_turn_id && !session.continue_goal, 'receiver');
    const ready: HandoffCheckpoint = { ...checkpoint, guardLaunch: true, transferredAt: stamp, receiverUpdatedAt: undefined };
    const route = this.route(ready);
    requireHandoff(this.matchesReceiver(session, sessionId, route), 'receiver');
    await this.reconnect(checkpoint, ready, session, onRetry);
    const authorized = await this.unrestrictedReceiver(route);
    const after = await this.verify(ready, false);
    requireHandoff(authorized.updated_at === stamp && after.session.updated_at === stamp
      && after.native.continue_goal === false && !after.native.continuation_paused
      && after.messages.at(-1)?.turn_id === turnId
      && !after.messages.some(m => m.turn_id === turnId && m.role === 'agent'), 'receiver');
    return ready;
  }

  /** Inspecting a changed source must never open a transport. */
  inspectTransfer(checkpoint: HandoffCheckpoint): Promise<HandoffCheckpoint> {
    return this.reconcileTransfer(checkpoint);
  }

  private async reconcileTransfer(checkpoint: HandoffCheckpoint, onRetry?: () => Promise<void>): Promise<HandoffCheckpoint> {
    const { source, sessionId, destination, transferFrom, turnId } = checkpoint;
    requireHandoff(checkpoint.phase === 'releasing' && checkpoint.guardLaunch && sessionId && turnId
      && destination?.confirmUnrestricted === true && transferFrom, 'receiver');
    const directory = await this.sessions(source.goalId, source.agentId, sessionId);
    requireHandoff(directory.goal_instance_id === source.goalInstanceId && directory.sessions.length === 1, 'receiver');
    const session = directory.sessions[0];
    if (session.agent_id !== 'codex') return this.confirmTransfer(checkpoint, session, onRetry);
    requireHandoff(!checkpoint.transferredAt && this.matchesReceiver(session, sessionId, checkpoint)
      && session.updated_at === transferFrom, 'receiver');
    const before = await this.verify(checkpoint, true);
    const last = before.messages.at(-1);
    requireHandoff(before.session.updated_at === transferFrom && last?.turn_id === turnId && last.role === 'agent'
      && before.native.continue_goal === false && !before.native.continuation_paused, 'receiver');
    return checkpoint;
  }

  async transfer(checkpoint: HandoffCheckpoint, preflight: () => Promise<void>): Promise<HandoffCheckpoint> {
    const { source, sessionId, destination, transferFrom } = checkpoint;
    requireHandoff(sessionId && destination && transferFrom && !checkpoint.transferredAt, 'receiver');
    const current = await this.reconcileTransfer(checkpoint, preflight);
    if (current.transferredAt) return current;
    await preflight();
    const result = await this.request<{ session: ManagedSession }>(`/api/chat/sessions/${sessionId}/managed-handoff`,
      transferRequest(source.goalId, source.goalInstanceId, source.agentId, 'codex', transferFrom, destination), 90_000);
    return this.confirmTransfer(checkpoint, result.session);
  }

  private async reconnect(checkpoint: HandoffCheckpoint, ready: HandoffCheckpoint, session: ManagedSession,
    onRetry?: () => Promise<void>) {
    if (onRetry && !checkpoint.transferredAt && session.managed_permission?.required_mode === 'unrestricted_explicit'
        && session.managed_permission.adapter_mode === null) {
      // Only Apply on the original selection may reconnect. Never resume a queue
      // or fall back to a second executor transfer when Core rejects the proof.
      const { source, destination, turnId, sessionId } = checkpoint;
      const stamp = ready.transferredAt;
      const reading = checkpoint.phase === 'reading';
      const before = await this.verify(ready, !reading);
      const last = before.messages.at(-1);
      requireHandoff(destination && stamp && sessionId && turnId && before.session.updated_at === stamp
        && before.native.continuation_paused === false && last?.turn_id === turnId, 'receiver');
      if (reading) {
        const request = before.messages.at(-2);
        requireHandoff(last.role === 'error' && request?.role === 'user' && request.turn_id === turnId
          && checkpoint.clientTurnId && promptDigest(request.text) === checkpoint.promptDigest
          && !before.messages.some(m => m.turn_id === turnId && m.role === 'agent'), 'receiver');
      } else {
        requireHandoff(last.role === 'agent', 'receiver');
      }
      await onRetry();
      try {
        await this.request(`/api/chat/sessions/${sessionId}/managed-handoff`, {
          ...transferRequest(source.goalId, source.goalInstanceId, source.agentId, destination.executor, stamp, destination),
          reconnect_after_turn_id: turnId,
          ...(reading && { failed_read_client_turn_id: checkpoint.clientTurnId }),
        }, 90_000);
      } catch (err) {
        if (err instanceof CoreError && (err.status === 400 || err.status === 409)) requireHandoff(false, 'receiver');
        throw err;
      }
    }
  }

  private async confirmTransfer(checkpoint: HandoffCheckpoint, session: ManagedSession, onRetry?: () => Promise<void>) {
    const { sessionId, transferFrom, turnId } = checkpoint;
    requireHandoff(sessionId && transferFrom && turnId, 'receiver');
    const stamp = session?.updated_at;
    requireHandoff(stamp && stamp.trim() && stamp !== transferFrom && session.status === 'ready' && !session.active_turn_id
      && !session.continue_goal, 'receiver');
    const ready = { ...checkpoint, transferredAt: stamp, receiverUpdatedAt: stamp };
    const route = this.route(ready);
    requireHandoff(this.matchesReceiver(session, sessionId, route), 'receiver');
    await this.reconnect(checkpoint, ready, session, onRetry);
    const authorized = await this.unrestrictedReceiver(route);
    const after = await this.verify(ready, true);
    const last = after.messages.at(-1);
    requireHandoff(authorized.updated_at === stamp && after.session.updated_at === stamp
      && (!checkpoint.transferredAt || checkpoint.transferredAt === stamp || after.native.continuation_paused)
      && after.native.continue_goal === false && last?.role === 'agent' && last.turn_id === turnId, 'receiver');
    return ready;
  }

  /** Only a confirmed idle, disabled receiver may go back to reading on the release fence.
   * Preview is read-only. Apply repeats this check even when the caller refreshed moments ago. */
  async recoverActivation(checkpoint: HandoffCheckpoint): Promise<HandoffCheckpoint> {
    requireHandoff(checkpoint.phase === 'activating' && checkpoint.sessionId && checkpoint.turnId, 'receiver');
    const native = await this.continuation(checkpoint);
    if (native.continue_goal === true) return checkpoint;
    requireHandoff(native.continue_goal === false, 'receiver');
    const released: HandoffCheckpoint = { ...checkpoint, phase: 'releasing' };
    const view = await this.receiver(this.route(released));
    const last = view.messages.at(-1);
    // An explicit pause can follow either a failed write or a successful
    // enable with later work. Never append a new proof to the latter.
    const sameProof = last?.role === 'agent' && last.turn_id === checkpoint.turnId;
    if (native.continuation_paused && !sameProof) return checkpoint;
    requireHandoff(sameProof && view.session.status === 'ready' && !view.session.active_turn_id && !view.active_turn, 'receiver');
    await this.confirmDetached(released);
    return released;
  }

  private async confirmPaused(checkpoint: HandoffCheckpoint) {
    // Public session summaries omit false. Only native-turn confirms a pause.
    const { session, messages, native } = await this.verify(checkpoint, true);
    const last = messages.at(-1);
    const explicit = native.continuation_paused === true;
    const legacyChange = native.continuation_paused === undefined && session.updated_at?.trim()
      && session.updated_at !== checkpoint.receiverUpdatedAt;
    requireHandoff(native.continue_goal === false && (explicit || legacyChange)
      && ((explicit && checkpoint.phase === 'activating')
        || (last?.role === 'agent' && last.turn_id === checkpoint.turnId)), 'receiver');
    return { session, autoContinue: false };
  }

  /** No manual model kick. Native admission honors the existing clock, lease and budget. */
  async activate(checkpoint: HandoffCheckpoint, beforeEnable: () => Promise<void>) {
    const { sessionId } = checkpoint;
    requireHandoff((checkpoint.phase === 'releasing' || checkpoint.phase === 'activating') && checkpoint.autoContinue && sessionId, 'receiver');
    requireHandoff(checkpoint.model && checkpoint.effort, 'receiver');
    const { session, active_turn, messages } = await this.receiver(this.route(checkpoint), checkpoint.phase === 'activating');
    await this.confirmDetached(checkpoint);
    const native = await this.continuation(checkpoint);
    if (native.continuation_paused) return this.confirmPaused(checkpoint);
    if (native.continue_goal) {
      requireHandoff(checkpoint.phase === 'activating', 'receiver');
      requireHandoff(!checkpoint.guardLaunch || session.continue_goal === true, 'receiver');
      return { session, autoContinue: true }; // interrupted after a successful enable
    }
    requireHandoff(checkpoint.phase === 'releasing' && session.status === 'ready' && !session.active_turn_id && !active_turn, 'receiver');
    // Current Core distinguishes a restored idle receiver from an owner's pause.
    // With earlier Core keep the first proof timestamp across all retries.
    const stamp = checkpoint.transferredAt ?? (native.continuation_paused === false ? session.updated_at : checkpoint.receiverUpdatedAt);
    const last = messages.at(-1);
    requireHandoff(!checkpoint.guardLaunch || (stamp?.trim() && native.continue_goal === false
      && last?.role === 'agent' && last.turn_id === checkpoint.turnId), 'receiver');
    if (stamp && stamp !== session.updated_at) return this.confirmPaused(checkpoint);
    await beforeEnable();
    try {
      await this.enable(checkpoint, checkpoint.guardLaunch ? stamp : undefined);
    } catch (err) {
      // A competing edit wins. A plain refusal, missing proof or unknown outcome
      // stays recoverable and can never cause a second, unconditional write.
      if (!checkpoint.guardLaunch || !(err instanceof CoreError) || err.status !== 409) throw err;
      return this.confirmPaused(checkpoint);
    }
    return { session, autoContinue: true };
  }

  private async confirmDetached(checkpoint: HandoffCheckpoint) {
    const { goalId, host, sessionId } = checkpoint.source;
    await this.observe(goalId, host, sessionId, checkpoint, true, checkpoint.source.pi);
  }

  async verify(checkpoint: HandoffCheckpoint, retired: boolean) {
    const [view, native] = await Promise.all([this.receiver(this.route(checkpoint)), this.continuation(checkpoint)]);
    requireHandoff(!native.continue_goal && view.session.status === 'ready' && !view.session.active_turn_id && !view.active_turn, 'receiver');
    if (retired) await this.confirmDetached(checkpoint);
    return { ...view, native };
  }
}

export function handoffFailure(err: unknown): HttpError {
  if (err instanceof HttpError) return err;
  if (err instanceof CoreError) return new HttpError(502, 'Core unavailable', { code: 'handoff_core' });
  return new HttpError(409, 'Original session unavailable', { code: 'handoff_original' });
}
