import { createHash, randomUUID } from 'node:crypto';
import { constants, existsSync, mkdirSync, readFileSync, realpathSync, statSync, writeFileSync } from 'node:fs';
import { access, lstat } from 'node:fs/promises';
import { basename, dirname, isAbsolute, join, relative } from 'node:path';
import type { IncomingMessage, ServerResponse } from 'node:http';
import { HttpError } from '../../errors.js';
import type { AgentAdapter, ApprovalRequest } from '../types.js';
import { isWithinWorkdirs, type Workdirs } from '../../workdirs.js';
import type { ThreadManager, ThreadView } from '../../threads.js';
import { corePermission, exceedsGoalPermission, isLoopxPermission, goalAgentFor, goalThreadMode, LOOPX_PERMISSIONS, workspaceSandboxed, LoopxBindings, permissionAvailable, type GoalAdapter, type LoopxBinding, type LoopxPermission } from './binding.js';
import { imagePathNote } from '../../attachments.js';
import { goalContextBlock } from './context.js';
import { applyProposal, boundedVisibleText, cancelProposal, defaultGoalTitle, formatAutoGoalTitle, CoreError, coreJson, fitsManagedObjective, goalLocale, managedLaunchLimits, grantedWorkspaces, loadProposal, previewGoalCreate, previewGoalRename, recordWorkbenchThreadBinding, registeredGoalRoot, registeredGoalWorkspace, workspaceRef, type GoalDraft } from './core.js';
import { reserveJoin } from './join-receipt.js';
import { AttachedSessions, handoffHost, nativeHost } from './attached-sessions.js';
import { ManagedSessions, localCore, type ManagedAddress } from './managed-sessions.js';
import { AgentHandoff } from './agent-handoff.js';
import { ManagedGoals } from './managed-goals.js';
import { attachedHandoff, coreUrl } from './proxy.js';
import { cliFromEnv, ControllerProfileContextConflict, GoalStateCache, GoalStatusUnavailable, OAR_MANAGED_WORKBENCH_RUNTIMES, oarRuntimeForAdapter, previewControllerProfile, readControllerLaunch, readControllerTurn, readGoalState, startControllerRole, submitControllerInput, type ControllerProfileInput, type ControllerTurnSubject, type GoalState, type LoopxCli } from './status.js';
import { isSessionLoopxCleared, type LoopxLookup, type SessionLoopx } from '../../session-enrich.js';

export interface GoalAutoTitleProvider {
  isAllowed?(): boolean;
  /** Separate consent for shared Core Goal titles; thread rename permission is not sufficient. */
  isGoalAllowed(): boolean;
  suggestGoalTitle(input: { agent: string; objective: string; goalId: string; threadId?: string }): Promise<string | null>;
  recordApplied?(targetId: string, title: string): void;
}

export interface LoopxDeps {
  dataDir: string;
  adapters: Map<string, AgentAdapter>;
  dirs: Workdirs;
  cli?: LoopxCli;
  core?: URL;
  autotitle?: GoalAutoTitleProvider;
}

interface ReviewedControllerLaunch {
  threadId: string;
  goalInstanceId: string | null;
  profile: ControllerProfileInput;
  fingerprint: string;
  configDir?: string;
}

/** What the thread manager asks of this adapter. It has no other knowledge of Goals. */
export interface LoopxHooks {
  binding(threadId: string, sessionId?: string | null): LoopxBinding | null;
  handoffLocked?(id: string): boolean;
  /** The block that rides with a Goal conversation's message; empty for an ordinary one. */
  context(threadId: string): Promise<string>;
  /** A C1 Controller session accepts input through its original Turn entrypoint. */
  requireOrdinaryTurn(thread: Pick<ThreadView, 'agent' | 'agentSessionId' | 'cwd'>): Promise<void>;
  /** What marks this thread as a Goal conversation in a list: its binding, or what the scan read from its session. */
  info(threadId: string, scanned?: SessionLoopx): SessionLoopx | null;
  /** A Goal conversation never asks the person: its boundary is the sandbox, not a prompt. */
  refuse(threadId: string, request: ApprovalRequest): { optionId: string } | { cancelled: true } | null;
}

/** createThread's permission field for a Goal conversation; an agent with no permission levels gets none. */
const threadMode = (adapter: GoalAdapter, permission: LoopxPermission) => {
  const mode = goalThreadMode(adapter, permission);
  return mode ? { permissionMode: mode } : {};
};

const asText = (v: unknown, field: string, max = 4000): string => {
  if (typeof v !== 'string' || !v.trim()) throw new HttpError(400, `${field} is required`);
  if (v.length > max) throw new HttpError(400, `${field} is too long`);
  return v.trim();
};

// Only clients that can show the managed receiver may opt in. Old clients still own their own first message.
function managedLaunch(input: any): boolean {
  const managed = input.executionOwner === 'core_turn';
  if (input.managedAgentId !== undefined && (!managed || typeof input.managedAgentId !== 'string'
      || !input.managedAgentId || input.managedAgentId.trim() !== input.managedAgentId)) {
    throw new HttpError(400, 'Invalid initial member', { code: 'launch_owner_mismatch' });
  }
  if ((!managed && input.executionOwner !== undefined && input.executionOwner !== 'workbench')
      || (input.continueGoal !== undefined && input.continueGoal !== managed)
      || (managed && (input.text != null || input.images != null && (!Array.isArray(input.images) || input.images.length)))) {
    throw new HttpError(400, 'Invalid Goal execution owner or initial message', { code: 'launch_owner_mismatch' });
  }
  return managed;
}

function inactiveGoal(activation: string) {
  return new HttpError(409, `这个 Goal 当前不是活跃状态（${activation}）`, { code: 'goal_not_active' });
}

function launchSelection(input: any) {
  return {
    ...(input.model ? { model: asText(input.model, 'model', 200) } : {}),
    ...(input.effort ? { effort: asText(input.effort, 'effort', 80) } : {}),
  };
}

function reviewedAgentForGoalAgent(goalAgentId: string): string | undefined {
  for (const agent of Object.keys(OAR_MANAGED_WORKBENCH_RUNTIMES)) {
    if (goalAgentFor(agent) === goalAgentId) return agent;
  }
  return undefined;
}

function checkManagedReceipt(ids: Record<string, unknown>, expectedGoal: string, agentId: string, proposalId: string) {
  if (ids.goal_id !== expectedGoal || ids.managed_agent_id !== agentId
    || ids.channel_id !== 'agent.' + agentId || ids.creation_operation_id !== proposalId
    || (ids.goal_instance_id !== null && typeof ids.goal_instance_id !== 'string')
    || !Array.isArray(ids.todo_ids) || !ids.todo_ids.length) {
    throw new HttpError(502, 'Core did not confirm the managed Goal', { code: 'managed_launch_unconfirmed' });
  }
}

async function body(req: IncomingMessage, maxBytes = Infinity): Promise<any> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of req) {
    size += (chunk as Buffer).byteLength;
    if (size > maxBytes) throw new HttpError(413, 'Request body is too large');
    chunks.push(chunk as Buffer);
  }
  if (!chunks.length) return {};
  try { return JSON.parse(Buffer.concat(chunks).toString('utf8')); } catch { throw new HttpError(400, 'invalid JSON body'); }
}

function send(res: ServerResponse, status: number, value: unknown): void {
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
  res.end(JSON.stringify(value));
}

/** What only an agent that was asked can produce. Session start-up notices are not among them. */
const AGENT_OUTPUT = new Set(['message.delta', 'message.replace', 'reasoning.delta', 'tool.start', 'tool.update', 'tool.end',
  'plan.updated', 'plan.delta', 'plan.completed', 'input.request', 'approval.request']);

export interface PendingGoalCreatePromotion {
  mode: 'create';
  proposalId: string;
  operationId: string;
  goalId: string;
  goalTitle: string;
  goalAgentId: string;
  workspace: string;
  permission: LoopxPermission;
  startedAt: string;
  /** Origin of the Core instance that issued `proposalId`; only this authority may clear the fence. */
  coreOrigin?: string;
}

export type PendingGoalCreateReconcileResult =
  | {
      outcome: 'applied';
      goalId: string;
      goalTitle: string;
      proposalId: string;
      workspace: string;
      permission: LoopxPermission;
    }
  | {
      outcome: 'not_applied';
      status: string;
    }
  | {
      outcome: 'retryable';
      status: string;
    }
  | {
      outcome: 'uncertain';
      status: string | null;
      error: unknown;
    };

export class LoopxService implements LoopxHooks {
  readonly inlineTurns: ManagedGoals;
  readonly bindings: LoopxBindings;
  private readonly states: GoalStateCache;
  readonly handoffs: AgentHandoff;
  readonly attached: AttachedSessions;
  private manager: ThreadManager | null = null;
  private autotitle: GoalAutoTitleProvider | null = null;
  private readonly core: URL;
  private readonly sessions: ManagedSessions;
  private readonly cli: LoopxCli;
  /**
   * What each preview was asked for, by proposal. Confirming a preview dispatches exactly this, never what
   * the confirmation request says. Held in memory: after a restart the person previews again.
   */
  private readonly launching = new Map<string, Promise<unknown>>();
  private readonly activating = new Map<string, Promise<unknown>>();
  private readonly activatingLocked = new Set<string>();
  private readonly previews = new Map<string, { managed: boolean; managedAgentId?: string; reviewed?: { unrestrictedExecutor: string; model?: string; effort?: string }; goalId: string; agent: string; goalAgentId: string; permission: LoopxPermission; path: string; ref: string; granted: boolean; fullObjective?: string; customTitle: boolean; locale: 'zh' | 'en' }>();
  private readonly runningControllerLaunches = new Set<string>();
  private readonly autoNamingGoals = new Set<string>();

  constructor(private readonly deps: LoopxDeps) {
    this.bindings = new LoopxBindings(join(deps.dataDir, 'loopx-threads.json'));
    const cli = this.cli = deps.cli ?? cliFromEnv();
    this.states = new GoalStateCache((goalId) => readGoalState(goalId, cli));
    this.core = deps.core ?? coreUrl();
    this.sessions = new ManagedSessions(this.core);
    this.attached = new AttachedSessions(deps, this.bindings);
    this.handoffs = new AgentHandoff(deps, this.bindings, this.core, cli, executor => {
      const matches = this.capabilities(true).filter(row => row.reviewedLaunch?.executorId === executor);
      return matches.length === 1 ? matches[0].agent : undefined;
    });
    this.inlineTurns = new ManagedGoals(this.core, cli, this.bindings);
    this.autotitle = deps.autotitle ?? null;
  }

  attach(manager: ThreadManager): void { this.manager = manager; }

  attachAutoTitle(autotitle: GoalAutoTitleProvider): void { this.autotitle = autotitle; }

  get coreEndpoint(): URL { return this.core; }

  // Only requests overlapping a rename need a fence. Never cache directory
  // data or let one Goal's rename discard updates to other Goals.
  private readonly pendingTitleReads = new Set<Set<string>>();

  observeGoalTitles(res: ServerResponse) {
    const renamed = new Set<string>();
    this.pendingTitleReads.add(renamed);
    res.once('close', () => this.pendingTitleReads.delete(renamed));
    return (titles: Map<string, string>) => {
      for (const id of renamed) titles.delete(id);
      if (titles.size) this.syncGoalTitles(titles);
    };
  }

  syncGoalTitle(goalId: string, title: string): void {
    for (const pending of this.pendingTitleReads) pending.add(goalId);
    this.syncGoalTitles(new Map([[goalId, title]]));
  }

  private syncGoalTitles(titles: ReadonlyMap<string, string>): void {
    for (const [goalId, title] of titles) this.states.syncTitle(goalId, title);
    for (const id of this.bindings.syncTitles(titles)) this.manager?.announceLoopx(id);
  }

  private hasLocalGoalTitleChanged(goalId: string, expectedTitle: string): boolean {
    return this.bindings.threadsOf(goalId).some((id) => {
      const binding = this.bindings.get(id);
      return Boolean(binding && (binding.goalMissing || binding.goalTitle !== expectedTitle));
    });
  }

  /**
   * Best-effort automatic naming for Goals created without an explicit user title.
   * Uses `ext-autotitle` to propose a short title, then commits it through Core's transactional
   * `goal.update` (`preview -> apply`) only if Core's authoritative `current_title` still matches
   * the initial fallback title (cancelling the preview otherwise so manual renames are never lost).
   */
  private scheduleGoalAutoTitle(input: {
    goalId: string;
    threadId?: string;
    agent: string;
    objective: string;
    expectedTitle: string;
    locale?: 'zh' | 'en';
  }): void {
    const autotitle = this.autotitle;
    if (!autotitle) return;
    const allowed = () => (autotitle.isAllowed ? autotitle.isAllowed() : true) && autotitle.isGoalAllowed();
    const objective = input.objective.trim();
    const expectedTitle = input.expectedTitle.trim();
    if (!allowed() || !objective || !expectedTitle || this.autoNamingGoals.has(input.goalId)) return;
    this.autoNamingGoals.add(input.goalId);
    void (async () => {
      try {
        const suggested = await autotitle.suggestGoalTitle({
          agent: input.agent,
          objective,
          goalId: input.goalId,
          threadId: input.threadId,
        });
        if (!suggested || !allowed()) return;
        const nextTitle = formatAutoGoalTitle(suggested, expectedTitle);
        if (!nextTitle || nextTitle === expectedTitle) return;
        for (let attempt = 0; attempt < 2; attempt++) {
          if (!allowed() || this.hasLocalGoalTitleChanged(input.goalId, expectedTitle)) return;

          const { proposal } = await previewGoalRename(input.goalId, nextTitle, randomUUID(), this.core, input.locale);
          const proposalId = typeof proposal?.proposal_id === 'string' ? proposal.proposal_id : '';
          if (!proposalId) return;

          const previewParams = proposal.normalized_parameters ?? {};
          const currentTitle = typeof proposal.canonical_update_basis?.current_title === 'string'
            ? proposal.canonical_update_basis.current_title
            : null;
          const previewValid = allowed()
            && proposal.status === 'preview_ready'
            && proposal.action_kind === 'goal.update'
            && previewParams.goal_id === input.goalId
            && previewParams.title === nextTitle
            && currentTitle === expectedTitle
            && !this.hasLocalGoalTitleChanged(input.goalId, expectedTitle);
          if (!previewValid) {
            await cancelProposal(proposalId, this.core).catch(() => undefined);
            return;
          }
          // Re-read the separate Goal-title consent immediately before the mutating apply.
          if (!allowed()) {
            await cancelProposal(proposalId, this.core).catch(() => undefined);
            return;
          }

          let done: any;
          try {
            done = (await applyProposal(proposalId, this.core))?.proposal;
          } catch (err) {
            // Unrelated registry writes during launch (e.g. recording a managed session) can make the
            // first preview stale without changing display_name; retry once so a fresh preview re-checks
            // current_title against expectedTitle before applying.
            if (attempt === 0 && allowed() && err instanceof CoreError && err.status === 409 && err.code === 'action_stale') continue;
            return;
          }
          if (done?.status === 'stale' && attempt === 0 && allowed()) continue;
          const outcome = done?.receipt?.outcome;
          if (done?.status !== 'applied'
            || done?.receipt?.projection_verified !== true
            || (outcome !== 'goal_renamed' && outcome !== 'goal_title_unchanged')) {
            return;
          }
          const appliedTitle = typeof done.receipt?.resource_ids?.title === 'string' && done.receipt.resource_ids.title.trim()
            ? done.receipt.resource_ids.title.trim()
            : nextTitle;
          this.syncGoalTitle(input.goalId, appliedTitle);
          if (input.threadId && this.manager && this.manager.titleBy(input.threadId) !== 'user') {
            try {
              if (this.manager.threadView(input.threadId).title === expectedTitle) {
                this.manager.autoRename(input.threadId, appliedTitle);
              }
            } catch { /* thread may have been removed while naming */ }
          }
          if (outcome === 'goal_renamed') {
            autotitle.recordApplied?.(input.threadId ?? input.goalId, appliedTitle);
          }
          return;
        }
      } catch {
        // Automatic Goal naming is best-effort; Goal creation and execution already succeeded.
      } finally {
        this.autoNamingGoals.delete(input.goalId);
      }
    })();
  }

  binding(threadId: string, sessionId?: string | null): LoopxBinding | null {
    const binding = this.bindings.get(threadId);
    const host = binding && handoffHost(binding);
    if (!binding || !host) return binding;
    const row = sessionId && this.attachments?.get(sessionId);
    const listed = row && row.goalId === binding.goalId && row.hostSurface === binding.source && row.agentId;
    // Pi's Core key is derived from the session file, not the UUID shown here.
    // Preview resolves that key through the adapter and checks the live Core binding.
    const candidate = host === 'pi' ? !!sessionId : !this.attachments || !sessionId || listed;
    return { ...binding, ...(host === 'pi' ? {} : { nativeHistory: true }),
      ...(host !== 'pi' && sessionId && this.attachments && this.managedUpstreamComplete
        ? { attachedAgentId: listed || null } : {}),
      ...(this.handoffs.inProgress(threadId) ? { handoffInProgress: true } : {}),
      canHandoff: Boolean(binding.handoff || (!binding.goalMissing && candidate)) };
  }

  handoffLocked(id: string): boolean { return !!this.bindings.get(id)?.managedLaunch || this.handoffs.locked(id) || this.activatingLocked.has(id); }

  info(threadId: string, scanned?: SessionLoopx): SessionLoopx | null {
    const b = this.bindings.get(threadId);
    if (!b) return scanned ?? null;
    return {
      goalId: b.goalId, goalTitle: b.goalTitle || b.goalId, ...(b.goalMissing ? { missing: true } : {}),
      basis: b.basis ?? 'workbench', source: b.source ?? (b.proposalId ? 'launch' : 'join'),
    };
  }

  private attachments?: Awaited<ReturnType<LoopxLookup['bindings']>>;
  private managedUpstream = new Set<string>();
  private managedUpstreamComplete = false;
  private bindingsRead: ReturnType<LoopxLookup['bindings']> | null = null;

  /** Upstream host session IDs currently owned by Core managed_runtime sessions. */
  coreManagedUpstreamIds(): ReadonlySet<string> {
    return this.managedUpstream;
  }

  /** The core's side of a session scan: its external-session bindings, Core-owned upstreams, and whether a Goal still exists. */
  lookup(): LoopxLookup {
    return {
      bindings: () => {
        this.bindingsRead ??= coreJson<{
          bindings?: Array<{ session_id?: string; goal_id?: string; goal_title?: string | null; host_surface?: string; agent_id?: string | null }>;
          managed_upstream_sessions?: Array<{ session_id?: string }>;
          managed_upstream_complete?: boolean;
        }>('/api/attached-sessions', {}, this.core).then((res) => {
          const out = new Map<string, { goalId: string; goalTitle: string | null; hostSurface: string; agentId?: string | null }>();
          for (const row of res.bindings ?? []) {
            if (row.host_surface === 'workbench') continue;
            if (typeof row.session_id === 'string' && typeof row.goal_id === 'string') {
              const agentId = typeof row.agent_id === 'string' && row.agent_id.trim() ? row.agent_id.trim() : null;
              out.set(row.session_id, {
                goalId: row.goal_id,
                goalTitle: row.goal_title ?? null,
                hostSurface: String(row.host_surface ?? ''),
                ...(agentId ? { agentId } : {}),
              });
            }
          }
          const sessions = res.managed_upstream_sessions;
          const complete = res.managed_upstream_complete === undefined
            || (res.managed_upstream_complete === true && Array.isArray(sessions));
          if (Array.isArray(sessions)) {
            const known = complete ? new Set<string>() : new Set(this.managedUpstream);
            for (const row of sessions) {
              if (typeof row?.session_id === 'string' && row.session_id.trim()) known.add(row.session_id.trim());
            }
            this.managedUpstream = known;
          }
          this.managedUpstreamComplete = complete;
          if (complete && Array.isArray(res.bindings)) this.attachments = out;
          return out;
        }).catch((error: unknown) => {
          this.managedUpstreamComplete = false;
          throw error;
        }).finally(() => {
          this.bindingsRead = null;
        });
        return this.bindingsRead;
      },
      managedUpstreamIds: () => this.managedUpstream,
      goal: async (goalId) => {
        try { return { title: (await this.states.get(goalId)).title }; }
        catch (err) {
          if (err instanceof GoalStatusUnavailable) return err.goalTitle ? { title: err.goalTitle } : null;
          return err instanceof Error && err.message === 'goal_not_found' ? 'missing' : null;
        }
      },
    };
  }

  private syncing: Promise<void> | null = null;
  private syncAgain = false;

  /** `syncSessions` for the latest scan, one run at a time: a call during a run asks for one more after it. */
  syncSoon(read: () => Parameters<LoopxService['syncSessions']>[0]): Promise<void> {
    if (this.syncing) { this.syncAgain = true; return this.syncing; }
    this.syncing = (async () => {
      try { do { this.syncAgain = false; await this.syncSessions(read()); } while (this.syncAgain); }
      finally { this.syncing = null; }
    })();
    return this.syncing;
  }

  /**
   * A native history reader needs only a pointer. Other adapters keep the ordinary import path.
   * A missing Goal stays listed without creating a binding.
   */
  async syncSessions(sessions: Array<{ agent: string; sessionId: string; cwd?: string; updatedAt: string | null; loopx?: SessionLoopx }>, idleMs = 60_000): Promise<void> {
    const manager = this.manager;
    if (!manager) return;
    const activity = this.refreshActivity(manager, true);
    const titles = new Map<string, string>();
    for (const s of sessions) if (s.loopx && !s.loopx.missing) titles.set(s.loopx.goalId, s.loopx.goalTitle);
    // A failed or partial scan says nothing about a previously bound session.
    for (const session of sessions) {
      if (session.loopx || !isSessionLoopxCleared(session) || this.bindings.get(session.sessionId)) continue;
      const thread = manager.threadOfSession(session.agent, session.sessionId);
      if (thread && this.bindings.get(thread.id)?.basis === 'content') {
        this.bindings.delete(thread.id);
        manager.announceLoopx(thread.id);
      }
    }
    // Bindings made here or earlier follow the core: a renamed Goal is renamed, a deleted one is marked.
    for (const [threadId, binding] of this.bindings.entries()) {
      const found = await this.lookup().goal(binding.goalId);
      if (found === null || this.bindings.get(threadId) !== binding) continue;
      const patch: Partial<LoopxBinding> = found === 'missing' ? { goalMissing: true } : { goalMissing: undefined, goalTitle: found.title };
      if (Boolean(binding.goalMissing) !== Boolean(patch.goalMissing) || (found !== 'missing' && binding.goalTitle !== found.title)) { this.bindings.update(threadId, patch); manager.announceLoopx(threadId); }
    }
    const reserved = (sessionId: string) => this.managedUpstream.has(sessionId) || this.bindings.get(sessionId) !== null;
    for (const session of sessions) {
      const info = session.loopx;
      if (!info || info.missing || info.source === 'workbench' || reserved(session.sessionId)) continue;
      let thread = manager.threadOfSession(session.agent, session.sessionId);
      if (!thread) {
        // An incomplete Core scan cannot establish that this upstream is free to import.
        if (!this.managedUpstreamComplete) continue;
        // A conversation that is still being written to by its host is left until it has been quiet a while.
        if (session.updatedAt && Date.now() - Date.parse(session.updatedAt) < idleMs) continue;
        // The list shows sessions from every directory, but this sync never widens the workdirs: one
        // outside them is left for the person to import, without asking its agent again every scan.
        if (session.cwd !== undefined && !isWithinWorkdirs(session.cwd, this.deps.dirs.all())) continue;
        thread = await manager.importSession({ agent: session.agent, sessionId: session.sessionId, linkOnly: !!nativeHost(info) }).catch((err) => { console.warn(`loopx: could not import session for Goal ${info.goalId}: ${err instanceof Error ? err.message : err}`); return null; });
        if (!thread) continue;
      }
      const existing = this.bindings.get(thread.id);
      if (existing) {
        if (existing.goalId === info.goalId && nativeHost(existing) && nativeHost(existing) === nativeHost(info)
          && existing.handoff?.phase !== 'completed') manager.observeActivity(thread.id, session.updatedAt);
        continue;
      }
      const adapter = this.deps.adapters.get(thread.agent);
      const goalAgentId = adapter ? goalAgentFor(adapter.id) : null;
      if (!adapter || !goalAgentId) continue;
      let registered: string | undefined;
      const root = await registeredGoalRoot(info.goalId, this.cli).catch(() => null);
      // Import and registry reads can yield to a promotion, a Core takeover or a new session owner.
      // Leave a changed mapping for the next scan instead of applying this scan to either thread.
      if (reserved(session.sessionId) || this.bindings.get(thread.id)
        || manager.threadOfSession(session.agent, session.sessionId)?.id !== thread.id) continue;
      try { if (root) registered = realpathSync(root); } catch { /* no verified project */ }
      if (registered && !isWithinWorkdirs(registered, this.deps.dirs.all())) registered = undefined;
      const workspace = registered ?? thread.cwd;
      const defaults = this.bindings.joinDefaults(info.goalId);
      const earlier = defaults?.workspace === registered ? defaults : undefined;
      // A fallback directory is enough to show history, never to inherit write access.
      const readOnly = permissionAvailable(adapter, 'read_only').ok;
      if (!readOnly && (defaults?.permission === 'read_only' || (defaults && !earlier))) continue;
      const permission: LoopxPermission = earlier?.permission === 'workspace_auto' || !readOnly
        ? 'workspace_auto' : 'read_only';
      this.bindings.set(thread.id, {
        goalId: info.goalId, goalAgentId, managedAgentId: info.agentId ?? (nativeHost(info) ? null : earlier?.managedAgentId ?? null),
        goalInstanceId: nativeHost(info) ? null : earlier?.goalInstanceId ?? null,
        workspace, permission, goalTitle: titles.get(info.goalId) ?? info.goalTitle, basis: info.basis, source: info.source,
      });
      manager.announceLoopx(thread.id);
      manager.autoHandover.setOverride(thread.id, false);
    }
    await activity;
  }

  private activityRead?: { duringScan: boolean; done: Promise<void> };
  private activityTimer?: NodeJS.Timeout;
  private activityViewers = 0;

  /** One shared metadata read while at least one sidebar is connected. Never start a host scan. */
  watchManagedActivity(): () => void {
    const manager = this.manager;
    if (!manager || !localCore(this.core)) return () => {};
    if (this.activityViewers++ === 0) {
      const refresh = () => { void this.refreshActivity(manager, false).catch(() => {}); };
      this.activityTimer = setInterval(refresh, 30_000);
      this.activityTimer.unref();
      refresh();
    }
    let open = true;
    return () => {
      if (!open) return;
      open = false;
      if (--this.activityViewers === 0) {
        clearInterval(this.activityTimer);
        this.activityTimer = undefined;
      }
    };
  }

  private refreshActivity(manager: ThreadManager, duringScan: boolean) {
    const active = this.activityRead;
    if (active && (!duringScan || active.duringScan)) return active.done;
    // A timer cannot widen its selector. Queue one scan behind it so a 400
    // can use the registered directory without racing older timestamps.
    const read = () => this.readManagedActivity(manager, duringScan);
    const done = (active ? active.done.then(read, read) : read()).finally(() => {
      if (this.activityRead?.done === done) this.activityRead = undefined;
    });
    this.activityRead = { duringScan, done };
    return done;
  }

  private async readManagedActivity(manager: ThreadManager, duringScan: boolean) {
    for (const [id, binding] of this.bindings.entries()) {
      const { handoff, managedLaunch, goalId, managedAgentId, goalInstanceId } = binding;
      const receiver = handoff?.phase === 'completed' && handoff.sessionId ? handoff
        : managedLaunch?.sessionId && managedAgentId ? {
          sessionId: managedLaunch.sessionId, source: { goalId, agentId: managedAgentId, goalInstanceId },
        } : null;
      if (!receiver) continue;
      const at = await this.sessions.activity(receiver, duringScan).catch(() => null);
      if (at && this.bindings.get(id) === binding) manager.observeActivity(id, at);
    }
  }

  async context(threadId: string): Promise<string> {
    const binding = this.bindings.get(threadId);
    if (!binding) return '';
    const refs = this.manager?.references;
    const sessionRetrievalEnabled = refs?.isSessionRetrievalEnabled() === true;
    const sessionRetrievalPromptMode = sessionRetrievalEnabled ? (refs?.sessionRetrievalPromptMode() ?? 'off') : 'off';
    const opts = {
      sessionRetrievalEnabled,
      sessionRetrievalPromptMode,
      ...(sessionRetrievalPromptMode === 'gated'
        ? { sessionRetrievalGatedHints: refs?.gatedRetrievalHints(threadId, binding) }
        : {}),
    };
    try { return goalContextBlock(binding, await this.states.get(binding.goalId), undefined, opts); }
    catch (err) { return goalContextBlock(binding, null, err instanceof Error ? err.message : String(err), opts); }
  }

  refuse(threadId: string, request: ApprovalRequest): { optionId: string } | { cancelled: true } | null {
    if (!this.bindings.get(threadId)) return null;
    const reject = request.options.find((o) => o.kind === 'reject_once') ?? request.options.find((o) => o.kind.startsWith('reject'));
    return reject ? { optionId: reject.optionId } : { cancelled: true };
  }

  private requireLocalOwner(threadId: string) {
    if (this.handoffLocked(threadId)) throw new HttpError(409, 'This conversation is managed by Core', { code: 'handoff_locked' });
  }

  private supportsManaged(agent: unknown, goalAgent: string | null) {
    // A named account is not interchangeable with Core's default account.
    return agent === 'codex' && goalAgent === 'codex' && localCore(this.core);
  }

  private reviewedExecutor(agent: unknown, goalAgent: string | null) {
    // The reviewed local default account is distinct from named Workbench accounts.
    return typeof agent === 'string' && oarRuntimeForAdapter(agent) !== null
      && goalAgent !== null && goalAgent === goalAgentFor(agent) && localCore(this.core)
      ? goalAgent
      : undefined;
  }

  /** Which of this daemon's agents can hold a Goal conversation, and under which permissions. */
  capabilities(owner = false) {
    return [...this.deps.adapters].map(([agent, adapter]) => {
      const goalAgent = goalAgentFor(adapter.id);
      const executorId = owner && this.reviewedExecutor(agent, goalAgent);
      return {
        agent,
        goalAgentId: goalAgent,
        available: goalAgent !== null,
        ...(executorId ? { reviewedLaunch: { ...managedLaunchLimits, executorId } } : {}),
        ...(this.supportsManaged(agent, goalAgent) ? { managedLaunch: managedLaunchLimits } : {}),
        ...(goalAgent === null ? { reason: '该 agent 还不能承载 LoopX Goal' } : {}),
        permissions: LOOPX_PERMISSIONS.map((id) => ({ id, ...(goalAgent ? permissionAvailable(adapter, id) : { ok: false, reason: '该 agent 还不能承载 LoopX Goal' }) }))
          .map(({ id, ok, reason }) => ({ id, available: ok, ...(reason ? { reason } : {}), isDefault: id === 'workspace_auto',
            ...(id === 'workspace_auto' ? { sandboxed: workspaceSandboxed(adapter.id) } : {}) })),
      };
    });
  }

  private pick(agent: unknown, permission: unknown) {
    const adapter = typeof agent === 'string' ? this.deps.adapters.get(agent) : undefined;
    if (!adapter) throw new HttpError(400, `unknown agent: ${String(agent)}`);
    const goalAgentId = goalAgentFor(adapter.id);
    if (!goalAgentId) throw new HttpError(400, '该 agent 还不能承载 LoopX Goal');
    if (!isLoopxPermission(permission)) throw new HttpError(400, 'invalid Goal permission');
    const allowed = permissionAvailable(adapter, permission);
    if (!allowed.ok) throw new HttpError(400, allowed.reason ?? 'permission unavailable');
    return { adapter, goalAgentId, permission };
  }

  async setGoalPermission(goalId: string, input: unknown) {
    if (!input || typeof input !== 'object' || Array.isArray(input)
      || ![Object.prototype, null].includes(Object.getPrototypeOf(input))) {
      throw new HttpError(400, 'invalid_goal_permission');
    }
    const body = input as Record<string, unknown>;
    if (!isLoopxPermission(body.permission)) throw new HttpError(400, 'invalid_goal_permission');
    if (typeof body.threadId !== 'string' || !body.threadId.trim()) throw new HttpError(400, 'threadId is required');
    if (!isLoopxPermission(body.expectedPermission)) throw new HttpError(400, 'expectedPermission is required');
    if (body.goalInstanceId !== undefined && body.goalInstanceId !== null && typeof body.goalInstanceId !== 'string') {
      throw new HttpError(400, 'invalid_goal_instance_id');
    }
    const threadId = body.threadId.trim();
    const permission = body.permission;
    const binding = this.binding(threadId);
    if (!binding || binding.goalMissing) throw new HttpError(409, 'goal_binding_unavailable');
    if (binding.goalId !== goalId) throw new HttpError(409, 'goal_permission_changed');
    this.requireLocalOwner(threadId);
    if (binding.permission !== body.expectedPermission
      || (binding.goalInstanceId ?? null) !== (body.goalInstanceId ?? null)) {
      throw new HttpError(409, 'goal_permission_changed');
    }
    if (!this.manager?.availableGoalPermissions(threadId).includes(permission)) {
      throw new HttpError(409, 'goal_permission_unavailable');
    }
    await this.changePermission(threadId, binding, permission);
    return { ok: true, goalId, threadId, goalInstanceId: binding.goalInstanceId ?? null, permission };
  }

  private async changePermission(threadId: string, binding: LoopxBinding, permission: LoopxPermission) {
    if (!this.manager) throw new HttpError(503, 'loopx adapter is not attached');
    await this.manager.changeGoalPermission(threadId, permission, () => {
      this.requireLocalOwner(threadId);
      const current = this.binding(threadId);
      if (!current || current.workspace !== binding.workspace || current.goalMissing
        || current.goalId !== binding.goalId || current.permission !== binding.permission
        || (current.goalInstanceId ?? null) !== (binding.goalInstanceId ?? null)) {
        throw new HttpError(409, 'goal_permission_changed');
      }
      this.bindings.update(threadId, { permission, permissionChangedAt: new Date().toISOString() });
    });
    this.inlineTurns.changed(binding.goalId);
  }

  private allowedDir(cwd: unknown): string {
    return this.allowedRealPath(asText(cwd, 'cwd', 1000));
  }

  private allowedRealPath(raw: string): string {
    let real: string;
    try { real = realpathSync(raw); if (!statSync(real).isDirectory()) throw new Error('not a directory'); }
    catch { throw new HttpError(400, 'cwd does not exist'); }
    if (!isWithinWorkdirs(real, this.deps.dirs.all())) throw new HttpError(400, 'cwd is not in the allowed workdirs', { code: 'workspace_not_granted' });
    return real;
  }

  /** The directory must exist and stay within LOOPX_WORKBENCH_WORKDIRS. When Core has not pre-granted it via --scan-path, its verified path is passed through for loopback host-mode creation. */
  private async workspace(cwd: unknown): Promise<{ path: string; ref: string; granted: boolean }> {
    const real = this.allowedDir(cwd);
    const granted = await grantedWorkspaces(this.core).catch((err) => { throw new HttpError(err instanceof CoreError ? err.status : 502, err.message, { code: err.code ?? 'loopx_core_unavailable' }); });
    const ref = workspaceRef(real);
    return { path: real, ref, granted: granted.some((g) => g.ref === ref) };
  }

  /**
   * Where a granted directory is on this machine, so a person can pick it: the core names it only by
   * reference and a title relative to some root, so the allowed roots (and their parents) are tried.
   * Null when none of them gives the core's reference, or the directory is outside the allowed workdirs.
   */
  private locate(g: { ref: string; title: string }): string | null {
    for (const root of this.deps.dirs.all()) {
      let real: string;
      try { real = realpathSync(root); } catch { continue; }
      for (const candidate of [real, join(real, g.title), join(dirname(real), g.title)]) {
        if (workspaceRef(candidate) === g.ref && isWithinWorkdirs(candidate, this.deps.dirs.all())) return candidate;
      }
    }
    return null;
  }

  private fail(err: unknown): never {
    if (err instanceof HttpError) throw err;
    if (err instanceof CoreError) throw new HttpError(err.status === 502 ? 502 : err.status >= 400 && err.status < 500 ? 409 : 502, err.message, { code: err.code ?? 'loopx_core_error', core: err.body });
    throw err;
  }

  /** Step 1 of a launch: have the core review the Goal. Nothing is created yet. */
  async preview(input: any, acceptLanguage?: unknown, owner = false) {
    const { goalAgentId, permission } = this.pick(input.agent, input.permission);
    const ws = await this.workspace(input.cwd);
    const objective = asText(input.objective, 'objective', 32000);
    if (!boundedVisibleText(objective, 1)) throw new HttpError(400, 'objective must be bounded visible text');
    const completion = typeof input.completion === 'string' ? input.completion.trim() : '';
    const boundary = typeof input.boundary === 'string' ? input.boundary.trim() : '';
    const managed = managedLaunch(input);
    const unrestrictedExecutor = managed ? this.reviewedExecutor(input.agent, goalAgentId) : undefined;
    if (unrestrictedExecutor && !owner) throw new HttpError(403, 'Owner access required');
    if (input.unrestrictedExecutor !== unrestrictedExecutor) throw new HttpError(400, 'Executor consent mismatch', { code: 'launch_owner_mismatch' });
    const reviewed = unrestrictedExecutor ? { unrestrictedExecutor, ...launchSelection(input) } : undefined;
    const isReviewedOar = Boolean(reviewed && unrestrictedExecutor === goalAgentId);
    const permissionAllowed = isReviewedOar
      ? permission === 'workspace_auto' || permission === 'full_access'
      : permission === 'workspace_auto';
    if (managed && ((!isReviewedOar && !this.supportsManaged(input.agent, goalAgentId)) || !permissionAllowed
        || !fitsManagedObjective(objective, completion, boundary))) {
      throw new HttpError(400, 'This Goal needs a Workbench conversation', { code: 'managed_launch_unavailable' });
    }
    const operationId = randomUUID();
    const explicitTitle = boundedVisibleText(input.title ?? '', 200);
    const customTitle = Boolean(explicitTitle);
    const title = explicitTitle || defaultGoalTitle(objective);
    const locale = goalLocale(acceptLanguage);
    const draft: GoalDraft = {
      goalId: `goal-${operationId}`,
      title,
      objective, completion, boundary, goalAgentId, managedAgentId: input.managedAgentId, workspaceRef: ws.ref,
      ...(ws.granted ? {} : { workspacePath: ws.path }),
      permission: corePermission(permission), operationId, locale,
    };
    try {
      if (managed) await this.sessions.executor(unrestrictedExecutor);
      if (reviewed) {
        if (!this.manager) throw new HttpError(503, 'loopx adapter is not attached');
        await this.manager.validateThreadModel(input.agent, reviewed);
      }
      const { proposal } = await previewGoalCreate(draft, this.core);
      if (proposal.normalized_parameters?.managed_agent_id !== draft.managedAgentId
          || (draft.managedAgentId && proposal.normalized_parameters.agent_id !== goalAgentId)) {
        throw new HttpError(409, 'Core did not review this member', { code: 'launch_owner_mismatch' });
      }
      const resolvedTitle = typeof proposal.normalized_parameters?.title === 'string' && proposal.normalized_parameters.title.trim()
        ? proposal.normalized_parameters.title.trim()
        : draft.title;
      this.previews.set(proposal.proposal_id, { managed, reviewed, managedAgentId: draft.managedAgentId, goalId: draft.goalId, agent: input.agent, goalAgentId, permission, path: ws.path, ref: ws.ref, granted: ws.granted, fullObjective: objective, customTitle, locale });
      return { ...reviewed, ...(draft.managedAgentId && { managedAgentId: draft.managedAgentId }), ...(managed ? { executionOwner: 'core_turn' } : {}), proposalId: proposal.proposal_id as string, goalId: draft.goalId, title: resolvedTitle, workspace: ws.path, agent: input.agent, goalAgent: goalAgentId, permission, objective, completion, boundary, status: proposal.status };
    } catch (err) { return this.fail(err); }
  }

  /**
   * Step 2: apply the reviewed Goal, then open this daemon's own thread for it and send the first message.
   * Agent, permission and directory come from the preview and the core's reviewed proposal; a request that
   * names different ones is refused. A launch that failed after the core created the Goal is safe to retry.
   */
  async apply(input: any, owner = false) {
    if (!this.manager) throw new HttpError(503, 'loopx adapter is not attached');
    const proposalId = asText(input.proposalId, 'proposalId', 200);
    // Confirmations of one proposal run one at a time: a second that arrives while the first is
    // still opening the thread waits for it and then finds that thread, instead of opening another.
    const before = this.launching.get(proposalId) ?? Promise.resolve();
    const run = before.catch(() => undefined).then(() => this.applyOnce(proposalId, input, owner));
    const tail = run.catch(() => undefined);
    this.launching.set(proposalId, tail);
    void tail.then(() => { if (this.launching.get(proposalId) === tail) this.launching.delete(proposalId); });
    return run;
  }

  private async launchSettings(proposalId: string, managed: boolean, input: any) {
    const asked = this.previews.get(proposalId);
    if (!asked) {
      if (managed) {
        // A daemon may have restarted between Core committing the Goal and saving its local pointer.
        // Never advise automatic re-creation when the original operation might already have taken effect.
        try {
          const { proposal } = await loadProposal(proposalId, this.core);
          if (proposal.status !== 'preview_ready') throw new HttpError(409, 'Check the original Goal before retrying', { code: 'managed_launch_unconfirmed' });
        } catch (err) { return this.fail(err); }
      }
      throw new HttpError(409, '这份预览已失效，请重新预览', { code: 'preview_expired' });
    }
    if (input.agent !== undefined && input.agent !== asked.agent) throw new HttpError(409, '确认的 agent 和预览时不同，请重新预览', { code: 'agent_mismatch' });
    if (input.permission !== undefined && input.permission !== asked.permission) throw new HttpError(409, '确认的权限和预览时不同，请重新预览', { code: 'permission_mismatch' });
    if (asked.managed !== managed || asked.managedAgentId !== input.managedAgentId) throw new HttpError(409, 'Goal execution owner changed', { code: 'launch_owner_mismatch' });
    const adapter = this.pick(asked.agent, asked.permission).adapter;
    const selected = launchSelection(input);
    if ((asked.reviewed && (input.agent !== asked.agent || input.permission !== asked.permission))
        || asked.reviewed?.unrestrictedExecutor !== input.unrestrictedExecutor
        || (asked.reviewed && (asked.reviewed.model !== selected.model || asked.reviewed.effort !== selected.effort))) {
      throw new HttpError(409, 'The reviewed executor or model changed', { code: 'launch_owner_mismatch' });
    }
    return { asked, adapter, selected };
  }

  private async startManaged(threadId: string, source: ManagedAddress, selected: { model?: string; effort?: string; unrestrictedExecutor?: string }) {
    try {
      if (selected.unrestrictedExecutor) await this.sessions.executor(selected.unrestrictedExecutor);
      const opened = await this.sessions.start({ source, ...selected }, sessionId => {
        this.bindings.update(threadId, { managedLaunch: { sessionId } });
        this.manager!.announceLoopx(threadId);
      });
      this.bindings.update(threadId, { managedLaunch: { sessionId: opened, confirmed: true } });
    } catch {
      // The Goal exists. Show its actual session and controls, even if Core lost a response.
      // Never dispatch locally or let a duplicate confirmation undo an explicit pause.
      return { threadId, goalId: source.goalId, delivery: 'uncertain' };
    }
    return { threadId, goalId: source.goalId };
  }

  /**
   * Bind & start Core managed_runtime auto-continue (`continue_goal: true`) on an existing
   * eligible `basis: 'workbench'` Goal conversation that was previously launched or joined locally.
   * Concurrent calls on the same `threadId` are serialized so double-clicks never open two receivers.
   */
  async activateManagedLaunch(threadId: string, input: Record<string, unknown> = {}, owner = false) {
    if (!owner) throw new HttpError(403, 'Owner access required');
    if (!localCore(this.core)) throw new HttpError(409, 'local_only', { code: 'managed_local_only' });
    if (!this.manager) throw new HttpError(503, 'loopx adapter is not attached');
    const id = asText(threadId, 'threadId', 200);
    const before = this.activating.get(id) ?? Promise.resolve();
    const run = before.catch(() => undefined).then(() => this.activateManagedLaunchOnce(id, input));
    const tail = run.catch(() => undefined);
    this.activating.set(id, tail);
    void tail.then(() => { if (this.activating.get(id) === tail) this.activating.delete(id); });
    return run;
  }

  private async activateManagedLaunchOnce(threadId: string, input: Record<string, unknown>) {
    const manager = this.manager!;
    const thread = manager.threadView(threadId);
    const binding = this.bindings.get(threadId);
    if (!binding) throw new HttpError(404, 'not a LoopX Goal conversation');
    if (binding.goalMissing) throw new HttpError(409, 'LoopX 核心里没有这个 Goal', { code: 'goal_not_found' });
    if (binding.basis !== 'workbench') {
      throw new HttpError(409, 'This conversation is not a Workbench-bound Goal', { code: 'managed_launch_unavailable' });
    }
    if (binding.handoff) {
      throw new HttpError(409, 'This conversation is managed by Core', { code: 'handoff_locked' });
    }

    let unrestrictedExecutor: string | undefined;
    if (this.supportsManaged(thread.agent, binding.goalAgentId)) {
      if (binding.permission !== 'workspace_auto') {
        throw new HttpError(400, 'This Goal conversation cannot activate Core auto-continue', { code: 'managed_launch_unavailable' });
      }
      if (input.unrestrictedExecutor !== undefined) {
        throw new HttpError(400, 'Executor consent mismatch', { code: 'launch_owner_mismatch' });
      }
    } else {
      const reviewed = this.reviewedExecutor(thread.agent, binding.goalAgentId);
      if (!reviewed || (binding.permission !== 'workspace_auto' && binding.permission !== 'full_access')) {
        throw new HttpError(400, 'This Goal conversation cannot activate Core auto-continue', { code: 'managed_launch_unavailable' });
      }
      if (input.unrestrictedExecutor !== binding.goalAgentId) {
        throw new HttpError(400, 'Executor consent mismatch', { code: 'launch_owner_mismatch' });
      }
      unrestrictedExecutor = reviewed;
    }

    if (binding.managedLaunch) {
      const existingSessionId = binding.managedLaunch.sessionId;
      if (!existingSessionId) {
        return { threadId, goalId: binding.goalId, reused: true as const, delivery: 'uncertain' as const };
      }
      let confirmed = binding.managedLaunch.confirmed === true;
      if (confirmed && unrestrictedExecutor && binding.managedAgentId) {
        confirmed = await this.sessions.activeUnrestrictedLaunch({
          source: { goalId: binding.goalId, agentId: binding.managedAgentId, goalInstanceId: binding.goalInstanceId },
          sessionId: existingSessionId,
          unrestrictedExecutor,
          ...launchSelection(input),
        }).catch(() => false);
      }
      return {
        threadId,
        goalId: binding.goalId,
        ...(binding.managedAgentId ? { managedAgentId: binding.managedAgentId } : {}),
        sessionId: existingSessionId,
        reused: true as const,
        ...(confirmed ? {} : { delivery: 'uncertain' as const }),
      };
    }

    if (!manager.handoffIdle(threadId)) {
      throw new HttpError(409, 'Conversation is currently busy', { code: 'handoff_busy' });
    }

    // Hold the thread lock synchronously before any await so no local turn, permission
    // change, or history sync can race against Core session creation.
    this.activatingLocked.add(threadId);
    try {
      let selected = launchSelection(input);
      if (selected.model !== undefined || selected.effort !== undefined) {
        await manager.validateThreadModel(thread.agent, selected, !!unrestrictedExecutor);
      } else {
        const threadModel = typeof thread.model === 'string' && thread.model.trim() ? thread.model.trim() : undefined;
        const threadEffort = typeof thread.effort === 'string' && thread.effort.trim() ? thread.effort.trim() : undefined;
        if (threadModel || threadEffort) {
          const candidate = {
            ...(threadModel ? { model: threadModel } : {}),
            ...(threadEffort ? { effort: threadEffort } : {}),
          };
          const ok = await manager.validateThreadModel(thread.agent, candidate, !!unrestrictedExecutor).then(() => true, () => false);
          if (ok) {
            selected = candidate;
          } else if (threadModel && threadEffort) {
            const modelOk = await manager.validateThreadModel(thread.agent, { model: threadModel }, !!unrestrictedExecutor).then(() => true, () => false);
            if (modelOk) selected = { model: threadModel };
          }
        }
      }

      const managedAgentId = binding.managedAgentId ?? binding.goalAgentId;
      let resolvedGoalInstanceId: string | null;
      try {
        const statusPayload = await coreJson<{
          run_history?: {
            goals?: Array<{
              id?: string;
              status?: string;
              activation_state?: string;
              registry_member?: boolean;
              goal_instance_id?: string | null;
              coordination?: { registered_agents?: unknown };
              registered_agents?: unknown;
              zcode_goal_eligible_agent_ids?: unknown;
            }>;
          };
        }>(`/status.json?goal_id=${encodeURIComponent(binding.goalId)}`, { redirect: 'error', timeoutMs: 10_000 }, this.core);
        const matches = (Array.isArray(statusPayload?.run_history?.goals) ? statusPayload.run_history.goals : [])
          .filter(g => g && g.id === binding.goalId && g.registry_member !== false && g.status !== 'legacy-runtime');
        if (matches.length !== 1) {
          throw new HttpError(404, 'LoopX 核心里没有这个 Goal', { code: 'goal_not_found' });
        }
        const goal = matches[0]!;
        const activation = typeof goal.activation_state === 'string' ? goal.activation_state.trim().toLowerCase() : '';
        const goalStatus = typeof goal.status === 'string' ? goal.status.trim().toLowerCase() : '';
        if (activation !== 'active' && (activation || goalStatus !== 'active')) {
          throw inactiveGoal(activation || goalStatus || 'unknown');
        }
        if (goalStatus && goalStatus !== 'active') {
          throw inactiveGoal(goalStatus);
        }
        const rawRegistered = Array.isArray(goal.coordination?.registered_agents)
          ? goal.coordination.registered_agents
          : Array.isArray(goal.registered_agents)
            ? goal.registered_agents
            : Array.isArray(goal.zcode_goal_eligible_agent_ids)
              ? goal.zcode_goal_eligible_agent_ids
              : [];
        const registeredAgents = rawRegistered
          .filter((a): a is string => typeof a === 'string' && a.trim().length > 0)
          .map(a => a.trim());
        if (!registeredAgents.includes(managedAgentId)) {
          throw new HttpError(409, `Agent ${managedAgentId} is not registered on this Goal`, { code: 'agent_not_registered' });
        }
        const statusInstanceId = goal.goal_instance_id === undefined
          ? undefined
          : (typeof goal.goal_instance_id === 'string' && goal.goal_instance_id.trim() ? goal.goal_instance_id.trim() : null);
        if (binding.goalInstanceId !== null && statusInstanceId !== undefined && statusInstanceId !== binding.goalInstanceId) {
          throw new HttpError(409, 'Goal instance does not match this conversation', { code: 'managed_receiver' });
        }
        await this.resolveGoalWorkspace(binding.goalId, [binding.workspace], { requireActive: true });
        await this.sessions.executor(unrestrictedExecutor);
        if (binding.goalInstanceId !== null) {
          resolvedGoalInstanceId = binding.goalInstanceId;
        } else if (statusInstanceId !== undefined) {
          resolvedGoalInstanceId = statusInstanceId;
        } else {
          resolvedGoalInstanceId = await this.sessions.goalInstanceId(binding.goalId, managedAgentId);
        }
      } catch (err) {
        return this.fail(err);
      }

      if (this.bindings.get(threadId) !== binding) {
        throw new HttpError(409, 'Goal conversation binding changed', { code: 'managed_receiver' });
      }
      if (!manager.handoffIdle(threadId)) {
        throw new HttpError(409, 'Conversation is currently busy', { code: 'handoff_busy' });
      }

      let openedSessionId: string | undefined;
      try {
        const opened = await this.sessions.start(
          {
            source: { goalId: binding.goalId, agentId: managedAgentId, goalInstanceId: resolvedGoalInstanceId },
            ...selected,
            ...(unrestrictedExecutor ? { unrestrictedExecutor } : {}),
          },
          sessionId => {
            openedSessionId = sessionId;
            this.bindings.update(threadId, {
              managedAgentId,
              goalInstanceId: resolvedGoalInstanceId,
              managedLaunch: { sessionId },
              firstMessage: undefined,
            });
            manager.announceLoopx(threadId);
          },
        );
        this.bindings.update(threadId, { managedLaunch: { sessionId: opened, confirmed: true } });
        manager.autoHandover.setOverride(threadId, false);
        manager.announceLoopx(threadId);
        this.inlineTurns.changed(binding.goalId);
        return { threadId, goalId: binding.goalId, managedAgentId, sessionId: opened };
      } catch (err) {
        if (openedSessionId) {
          manager.autoHandover.setOverride(threadId, false);
          this.inlineTurns.changed(binding.goalId);
          return { threadId, goalId: binding.goalId, managedAgentId, sessionId: openedSessionId, delivery: 'uncertain' as const };
        }
        return this.fail(err);
      }
    } finally {
      this.activatingLocked.delete(threadId);
    }
  }

  private async applyOnce(proposalId: string, input: any, owner: boolean) {
    const manager = this.manager!;
    const managed = managedLaunch(input);
    const known = this.bindings.byProposal(proposalId);
    const bound = known ? this.bindings.get(known) : undefined;
    const boundReviewedAgent = bound?.managedLaunch ? reviewedAgentForGoalAgent(bound.goalAgentId) : undefined;
    const needsOwner = Boolean(this.previews.get(proposalId)?.reviewed || boundReviewedAgent);
    if (!owner && (needsOwner || input.unrestrictedExecutor !== undefined)) throw new HttpError(403, 'Owner access required');
    if (known && bound) {
      const replayAgent = boundReviewedAgent ?? bound.goalAgentId;
      if (input.unrestrictedExecutor !== (needsOwner ? bound.goalAgentId : undefined)
          || (managed && (needsOwner || input.agent !== undefined) && input.agent !== replayAgent)
          || (managed && (needsOwner || input.permission !== undefined) && input.permission !== bound.permission)) {
        throw new HttpError(409, 'Executor consent mismatch', { code: 'launch_owner_mismatch' });
      }
      if (managed && (input.managedAgentId ?? bound.goalAgentId) !== bound.managedAgentId) {
        throw new HttpError(409, 'Initial member changed', { code: 'launch_owner_mismatch' });
      }
      if (!!bound.managedLaunch !== managed) throw new HttpError(409, 'Goal execution owner changed', { code: 'launch_owner_mismatch' });
      if (bound.firstMessage === undefined) {
        const launch = bound.managedLaunch;
        let confirmed = launch?.confirmed === true;
        if (confirmed && needsOwner) {
          // The saved acknowledgment describes creation only. Do not let a retry
          // report a paused or replaced unrestricted receiver as still enabled.
          confirmed = !!launch?.sessionId && !!bound.managedAgentId && await this.sessions.activeUnrestrictedLaunch({
            source: { goalId: bound.goalId, agentId: bound.managedAgentId, goalInstanceId: bound.goalInstanceId },
            sessionId: launch.sessionId, unrestrictedExecutor: bound.goalAgentId, ...launchSelection(input),
          }).catch(() => false);
        }
        return { threadId: known, goalId: bound.goalId, reused: true,
          ...(input.managedAgentId && { managedAgentId: bound.managedAgentId }),
          ...(launch && !confirmed ? { delivery: 'uncertain' } : {}) };
      }
      try { return { ...(await this.dispatch(known, bound.firstMessage)), goalId: bound.goalId, reused: true }; } catch (err) { return this.fail(err); }
    }
    const { asked, adapter, selected } = await this.launchSettings(proposalId, managed, input);
    try {
      const { proposal: reviewed } = await loadProposal(proposalId, this.core);
      const params = reviewed.normalized_parameters ?? {};
      const permission = asked.permission;
      if (reviewed.action_kind !== 'goal.create' || params.open_session !== false || params.agent_id !== asked.goalAgentId
        || params.goal_id !== asked.goalId || params.managed_agent_id !== asked.managedAgentId
        || params.workspace_ref !== asked.ref || params.permission !== corePermission(permission)) throw new HttpError(409, '这份预览不是这次发起的 Goal');
      const done = reviewed.status === 'applied' ? reviewed : await (async () => {
        if (this.allowedDir(asked.path) !== asked.path) throw new HttpError(409, '预览里的目录已不在允许的工作区范围内', { code: 'workspace_not_granted' });
        if (asked.reviewed) await this.sessions.executor(asked.reviewed.unrestrictedExecutor);
        await manager.validateThreadModel(asked.agent, selected, !!asked.reviewed);
        return (await applyProposal(proposalId, this.core)).proposal;
      })();
      if (done.status !== 'applied' || done.receipt?.outcome !== 'goal_created') throw new HttpError(409, '核心没有创建这个 Goal（预览可能已过期），请重新预览', { code: 'proposal_not_applied', status: done.status });
      if ((done.normalized_parameters?.permission ?? params.permission) !== corePermission(permission)) throw new HttpError(409, '核心创建的 Goal 权限和预览不一致', { code: 'permission_mismatch' });
      const ids = done.receipt.resource_ids ?? {};
      const goalId = String(ids.goal_id ?? params.goal_id);
      const member = asked.managedAgentId ?? asked.goalAgentId;
      if (asked.managedAgentId && ids.agent_id !== asked.goalAgentId) {
        throw new HttpError(502, 'Core did not confirm the executor', { code: 'managed_launch_unconfirmed' });
      }
      if (managed) checkManagedReceipt(ids, asked.goalId, member, proposalId);
      const thread = await manager.createThread({
        agent: asked.agent, cwd: asked.path, title: String(params.title ?? goalId), ...threadMode(adapter, asked.permission), ...selected,
      }).catch(err => {
        // The durable Goal already exists. A changed catalog or directory after
        // apply must not direct the user to create another Goal.
        if (!managed) throw err;
        throw new HttpError(409, 'Check the original Goal before retrying', { code: 'managed_launch_unconfirmed', goalId });
      });
      const defaultPrompt = `开始推进 Goal「${params.title}」。先核对目标边界和现有待办，再汇报你的计划；遇到权限边界时停下来说明。`;
      const fullObjective = asked.fullObjective?.trim();
      const launchTitle = String(params.title ?? '').trim();
      const text = typeof input.text === 'string' && input.text.trim()
        ? input.text.trim()
        : fullObjective && fullObjective !== launchTitle && fullObjective !== launchTitle.replace(/^\d{2}-\d{2} \| /, '')
          ? `${defaultPrompt}\n\n${fullObjective}`
          : defaultPrompt;
      this.bindings.set(thread.id, {
        goalId, goalAgentId: asked.goalAgentId, managedAgentId: typeof ids.managed_agent_id === 'string' ? ids.managed_agent_id : null,
        goalInstanceId: typeof ids.goal_instance_id === 'string' ? ids.goal_instance_id : null,
        workspace: asked.path, permission, proposalId, ...(managed ? { managedLaunch: {} } : { firstMessage: text }), goalTitle: String(params.title ?? goalId), basis: 'workbench', source: 'launch',
      });
      this.previews.delete(proposalId);
      manager.announceLoopx(thread.id);
      // A handover would move the conversation to another agent and leave the Goal's boundary behind.
      manager.autoHandover.setOverride(thread.id, false);
      if (managed) {
        const started = await this.startManaged(thread.id, { goalId, agentId: member, goalInstanceId: ids.goal_instance_id }, asked.reviewed ?? selected);
        if (!asked.customTitle) {
          this.scheduleGoalAutoTitle({
            goalId,
            threadId: thread.id,
            agent: asked.agent,
            objective: fullObjective || launchTitle,
            expectedTitle: launchTitle || goalId,
            locale: asked.locale,
          });
        }
        return asked.managedAgentId ? { ...started, managedAgentId: member } : started;
      }
      const dispatched = await this.dispatch(thread.id, text, Array.isArray(input.images) ? input.images : []);
      if (!asked.customTitle) {
        this.scheduleGoalAutoTitle({
          goalId,
          threadId: thread.id,
          agent: asked.agent,
          objective: fullObjective || launchTitle,
          expectedTitle: launchTitle || goalId,
          locale: asked.locale,
        });
      }
      return { ...dispatched, goalId, adapter: adapter.id };
    } catch (err) { return this.fail(err); }
  }

  /**
   * Sends a launch's first message. It counts as delivered only on a fact from the agent: something
   * it produced, or a turn that ended normally. prompt_sent records the intent just before the prompt
   * is handed over, not that it arrived, so a turn that ended after prompt_sent with nothing from the
   * agent is uncertain: the message is neither sent again (it may have arrived) nor forgotten, and the
   * answer says so; the conversation shows the interrupted turn, where it can be sent again by hand.
   * A turn still open is in flight and left alone; one that ended before prompt_sent is sent again.
   */
  private async dispatch(threadId: string, text: string, images: unknown[] = []) {
    const events = this.manager!.listEvents(threadId, 0);
    const turns = events.filter((e) => e.type === 'turn.started').map((e) => e.turnId);
    const of = (turnId: string | null) => events.filter((e) => e.turnId === turnId);
    const delivered = (turnId: string | null) => of(turnId).some((e) => AGENT_OUTPUT.has(e.type)
      || (e.type === 'turn.done' && e.data?.stopReason !== 'cancelled'));
    const done = turns.find(delivered);
    if (done !== undefined) {
      this.bindings.update(threadId, { firstMessage: undefined });
      return { threadId, turnId: done };
    }
    const last = turns.at(-1);
    if (last !== undefined) {
      const ended = of(last).some((e) => e.type === 'turn.error' || e.type === 'turn.done');
      if (!ended) return { threadId, turnId: last };
      if (of(last).some((e) => e.type === 'turn.phase' && e.data?.phase === 'prompt_sent')) return { threadId, turnId: last, delivery: 'uncertain' as const };
    }
    const first = images.length ? await this.withPictures(threadId, text, images) : { text, images };
    const started = await this.manager!.startTurn(threadId, { text: first.text, images: first.images, fromUser: true } as never);
    return { threadId, turnId: 'turnId' in started ? started.turnId : null };
  }

  /**
   * The pictures a launch carries, for its first message. An agent that reads them gets them as pictures.
   * One that cannot still gets its Goal: they are stored with the conversation and named in the text instead,
   * for its tools to open.
   */
  private async withPictures(threadId: string, text: string, images: unknown[]): Promise<{ text: string; images: unknown[] }> {
    const manager = this.manager!;
    const thread = manager.getThread(threadId);
    const reads = await manager.checkImages(thread.agent, thread.model, images).then(() => true, (error: unknown) => {
      if (error instanceof HttpError) return false;
      throw error;
    });
    if (reads) return { text, images };
    return { text: text + imagePathNote(manager.attachments.save(threadId, images).images), images: [] };
  }

  /**
   * Shared join/attach invariant enforcement:
   * - Permission ceiling is shared by the existing conversations of this Goal (`read_only` by default);
   *   callers may never escalate above the ceiling or silently fall back from `read_only` to `workspace_auto`.
   * - Adapter capability is checked fail-closed via `this.pick()`.
   */
  private prepareGoalPermission(goalId: string, agent: unknown, requestedPermission: unknown) {
    const select = (ceiling: LoopxPermission) => {
      const asked = requestedPermission === undefined
        ? ceiling === 'full_access' ? 'workspace_auto' : ceiling
        : requestedPermission;
      if (isLoopxPermission(asked) && exceedsGoalPermission(asked, ceiling)) {
        throw new HttpError(409, '所选权限超过此 Goal 的权限上限', { code: 'permission_mismatch' });
      }
      return this.pick(agent, asked);
    };
    const initial = this.bindings.joinDefaults(goalId);
    const picked = select(initial?.permission ?? 'read_only');
    // Core lookups yield to permission changes. Honor reductions without acquiring
    // a higher default or another project's receiver while the request is pending.
    return (workspace: string) => {
      const current = this.bindings.joinDefaults(goalId);
      const earlier = current?.workspace === workspace && initial?.workspace === workspace
        && current.goalInstanceId === initial.goalInstanceId ? current : undefined;
      const limit = earlier?.permission ?? 'read_only';
      const effective = exceedsGoalPermission(picked.permission, limit) ? select(limit) : picked;
      return { ...effective, earlier };
    };
  }

  /**
   * Shared Goal workspace boundary verification:
   * - Any caller- or thread-supplied `cwd` must exist and lie inside `allowedWorkdirs` (`allowedDir`).
   * - New bindings honor a Stop observed here. Existing controller profiles use this for path
   *   validation only and retain Core's launch checks.
   * - The Goal's registered project root must be readable from the configured registry, exist, and lie
   *   inside `allowedWorkdirs` (`isWithinWorkdirs`), and every supplied `cwd` must match that exact root.
   */
  private async resolveGoalWorkspace(goalId: string, candidateCwds: unknown[], { requireActive = true } = {}): Promise<string> {
    const checkedCwds: string[] = [];
    for (const cwd of candidateCwds) {
      if (cwd !== undefined && cwd !== null && cwd !== '') {
        checkedCwds.push(this.allowedDir(cwd));
      }
    }
    if (!this.cli.registry) {
      throw new HttpError(503, '没有配置 LoopX registry，读不到这个 Goal 的工作目录', { code: 'goal_root_unknown' });
    }
    const project = await registeredGoalWorkspace(goalId, this.cli).catch(() => null);
    if (!project) {
      throw new HttpError(409, 'registry 里读不到这个 Goal 的工作目录', { code: 'goal_root_unknown' });
    }
    // Stop can complete after status and before this lookup. Older Core versions
    // omit activation here, so the original status check still applies.
    if (requireActive && project.activation !== undefined && project.activation !== 'active') {
      throw new HttpError(409, '这个 Goal 当前不是活跃状态', { code: 'goal_not_active' });
    }
    const { root } = project;
    let workspace: string;
    try {
      workspace = realpathSync(root);
    } catch {
      throw new HttpError(409, `这个 Goal 的工作目录不存在：${root}`, { code: 'goal_root_unknown' });
    }
    if (!isWithinWorkdirs(workspace, this.deps.dirs.all())) {
      throw new HttpError(400, 'Goal 的工作目录不在允许的目录内', { code: 'workspace_not_allowed' });
    }
    for (const dir of checkedCwds) {
      if (dir !== workspace) {
        throw new HttpError(409, '只能在 Goal 登记的工作目录里加入', { code: 'workspace_mismatch', workspace });
      }
    }
    return workspace;
  }

  /**
   * A new conversation on a Goal that already exists. The core must know the Goal and have it active. The
   * conversation works in the root the Goal is registered under, read back from the registry; a `cwd` the
   * caller names must be that root. The permission is the one an earlier conversation of this Goal was
   * created under by the core; a Goal with none here (made in the dashboard) joins read-only.
   */
  async join(input: any) {
    const manager = this.manager;
    if (!manager) throw new HttpError(503, 'loopx adapter is not attached');
    const goalId = asText(input.goalId, 'goalId', 200);
    const resolvePermission = this.prepareGoalPermission(goalId, input.agent, input.permission);
    let state: GoalState;
    try { state = await this.states.get(goalId, true); }
    catch (err) {
      if (err instanceof GoalStatusUnavailable && err.stopped) throw inactiveGoal('stopped');
      throw new HttpError(404, err instanceof Error && err.message === 'goal_not_found' ? 'LoopX 核心里没有这个 Goal' : `读不到这个 Goal：${err instanceof Error ? err.message : err}`, { code: 'goal_not_found' });
    }
    if (state.activation && state.activation !== 'active') throw inactiveGoal(state.activation);
    const workspace = await this.resolveGoalWorkspace(goalId, [input.cwd]);
    const { adapter, goalAgentId, permission, earlier } = resolvePermission(workspace);
    try {
      const text = typeof input.text === 'string' ? input.text.trim() : '';
      const namedManagedAgentId = typeof input.managedAgentId === 'string' && input.managedAgentId.trim()
        ? input.managedAgentId.trim()
        : (typeof input.agentId === 'string' && input.agentId.trim() ? input.agentId.trim() : null);
      const receiver = (defaults: typeof earlier) =>
        namedManagedAgentId ?? (defaults?.goalAgentId === goalAgentId ? defaults.managedAgentId : null);
      const managedAgentId = receiver(earlier);
      const goalInstanceId = earlier?.goalInstanceId ?? null;
      const model = typeof input.model === 'string' && input.model ? input.model : undefined;
      const effort = typeof input.effort === 'string' && input.effort ? input.effort : undefined;
      const binding = { goalId, goalAgentId, managedAgentId, goalInstanceId, workspace, permission };
      const attempt = input.clientRequestId === undefined ? undefined : reserveJoin(this.deps.dataDir, input.clientRequestId, {
        ...binding, registry: this.cli.registry, agent: input.agent, model, effort, text,
      });
      if (attempt?.receipt) {
        const { threadId } = attempt.receipt;
        const current = this.bindings.get(threadId);
        const thread = manager.threadView(threadId);
        if (!current || current.goalMissing || current.goalId !== goalId || current.goalInstanceId !== goalInstanceId
          || current.goalAgentId !== goalAgentId || current.managedAgentId !== managedAgentId || current.workspace !== workspace
          || current.permission !== permission || thread.agent !== input.agent || thread.cwd !== workspace) {
          throw new HttpError(409, '上次创建的会话绑定已变化，请重新查看会话列表', { code: 'join_binding_changed' });
        }
        return { ...attempt.receipt, goalId, workspace, permission };
      }
      // A join with a message uses the ordinary first-turn title under the shared Goal.
      let releaseReservation = attempt?.cancelBeforeCreate;
      let thread;
      try {
        thread = await manager.createThread({
          agent: input.agent, cwd: workspace, title: text ? undefined : state.title || goalId, ...threadMode(adapter, permission),
          beforePersist: () => {
            // Model discovery can yield to removal of the project or a change of shared defaults.
            if (this.allowedRealPath(workspace) !== workspace) {
              throw new HttpError(409, 'Goal 的工作目录已变化，请重新加入', { code: 'workspace_mismatch' });
            }
            const current = resolvePermission(workspace);
            if (current.earlier?.goalInstanceId !== earlier?.goalInstanceId || receiver(current.earlier) !== managedAgentId) {
              throw new HttpError(409, '会话绑定已变化，请重新查看会话列表', { code: 'join_binding_changed' });
            }
            if (exceedsGoalPermission(permission, current.permission)) {
              throw new HttpError(409, '此 Goal 的权限已收紧，请重新加入', { code: 'permission_mismatch' });
            }
            // From here even a rejected create may have stored the thread.
            releaseReservation = undefined;
          },
          ...(model ? { model } : {}), ...(effort ? { effort } : {}),
        });
      } catch (error) {
        releaseReservation?.();
        throw error;
      }
      this.bindings.set(thread.id, { ...binding, goalTitle: state.title, basis: 'workbench', source: 'join' });
      manager.announceLoopx(thread.id);
      manager.autoHandover.setOverride(thread.id, false);
      const coreBinding = await recordWorkbenchThreadBinding(this.cli, goalId, thread.id, managedAgentId || goalAgentId);
      const started = text ? await manager.startTurn(thread.id, { text, fromUser: true } as never) : null;
      const receipt = { threadId: thread.id, coreBinding, ...(started && 'turnId' in started ? { turnId: started.turnId } : {}) };
      attempt?.complete(receipt);
      return { ...receipt, goalId, workspace, permission };
    } catch (err) { return this.fail(err); }
  }

  /**
   * S4 single-owner handoff: attach an existing Workbench thread (preserving its ID, transcript,
   * and worktree) to an existing active Core Goal while enforcing the full `join()` boundary invariants:
   * active Goal state, allowedDir/isWithinWorkdirs + registeredGoalRoot match, permission ceiling,
   * and fail-closed adapter capability verification via `this.pick()`.
   */
  async attachExistingThreadToGoal(input: {
    goalId: string;
    threadId?: string | null;
    agent?: string;
    managedAgentId?: string | null;
    permission?: LoopxPermission;
    cwd?: string;
  }): Promise<{ goalId: string; goalTitle: string; workspace: string; permission: LoopxPermission }> {
    const goalId = asText(input.goalId, 'goalId', 200);
    let thread: ReturnType<ThreadManager['threadView']> | null = null;
    if (input.threadId) {
      const manager = this.manager;
      if (!manager) throw new HttpError(503, 'loopx adapter is not attached');
      this.requireLocalOwner(input.threadId);
      thread = manager.threadView(input.threadId);
    }

    const agentId = input.agent ?? thread?.agent;
    const resolvePermission = this.prepareGoalPermission(goalId, agentId, input.permission);

    let statusPayload: { run_history?: { goals?: Array<Record<string, unknown>> } };
    try {
      statusPayload = await coreJson<{ run_history?: { goals?: Array<Record<string, unknown>> } }>(
        '/status.json',
        { timeoutMs: 5000 },
        this.core,
      );
    } catch (err) {
      return this.fail(err);
    }
    const rawGoals = Array.isArray(statusPayload?.run_history?.goals) ? statusPayload.run_history.goals : [];
    const found = rawGoals.find((g) => g && String(g.id ?? '') === goalId && String(g.status ?? '') !== 'legacy-runtime');
    if (!found) {
      throw new HttpError(404, 'LoopX 核心里没有这个 Goal', { code: 'goal_not_found' });
    }
    const activation = typeof found.activation_state === 'string' ? found.activation_state.trim().toLowerCase() : '';
    const goalStatus = typeof found.status === 'string' ? found.status.trim().toLowerCase() : '';
    if ((activation && activation !== 'active') || goalStatus === 'stopped' || goalStatus === 'deleted') {
      throw inactiveGoal(activation || goalStatus);
    }
    const goalTitle = String(found.display_name ?? found.title ?? goalId).trim() || goalId;

    const threadBaseCwd = thread ? (thread.worktree?.of || thread.cwd) : undefined;
    const workspace = await this.resolveGoalWorkspace(goalId, [input.cwd, threadBaseCwd]);
    const { goalAgentId, permission, earlier } = resolvePermission(workspace);

    if (thread && this.manager) {
      this.requireLocalOwner(thread.id);
      if (this.bindings.get(thread.id)) {
        throw new HttpError(409, 'task_not_promotable:thread_already_bound', { code: 'task_not_promotable' });
      }
      const explicitManagedAgentId = typeof input.managedAgentId === 'string' && input.managedAgentId.trim()
        ? input.managedAgentId.trim()
        : (typeof thread.loopxInfo?.agentId === 'string' && thread.loopxInfo.agentId.trim()
          ? thread.loopxInfo.agentId.trim()
          : null);
      this.bindings.set(thread.id, {
        goalId,
        goalAgentId,
        managedAgentId: explicitManagedAgentId ?? (earlier?.goalAgentId === goalAgentId ? earlier.managedAgentId : null),
        goalInstanceId: earlier?.goalInstanceId ?? null,
        workspace,
        permission,
        goalTitle,
        basis: 'workbench',
        source: 'promote_attach',
      });
      this.manager.announceLoopx(thread.id);
      this.manager.autoHandover.setOverride(thread.id, false);
    }

    return { goalId, goalTitle, workspace, permission };
  }

  private bindPromotedThread(
    threadId: string | null | undefined,
    binding: {
      goalId: string;
      goalAgentId: string;
      managedAgentId: string | null;
      goalInstanceId: string | null;
      workspace: string;
      permission: LoopxPermission;
      proposalId: string;
      goalTitle: string;
    },
  ): LoopxBinding | undefined {
    if (!threadId || !this.manager) return;
    this.requireLocalOwner(threadId);
    const current = this.bindings.get(threadId);
    if (current) {
      // A crash may leave this exact binding on disk. Keep any later permission changes.
      if (current.basis === 'workbench' && current.source === 'promote_create' &&
          current.proposalId === binding.proposalId && current.goalId === binding.goalId &&
          current.goalInstanceId === binding.goalInstanceId && current.workspace === binding.workspace &&
          current.goalAgentId === binding.goalAgentId && current.managedAgentId === binding.managedAgentId) return current;
      throw new HttpError(409, 'task_promotion_reconcile_uncertain', { code: 'task_promotion_reconcile_uncertain' });
    }
    try {
      this.manager.threadView(threadId);
    } catch {
      return;
    }
    this.bindings.set(threadId, {
      goalId: binding.goalId,
      goalAgentId: binding.goalAgentId,
      managedAgentId: binding.managedAgentId,
      goalInstanceId: binding.goalInstanceId,
      workspace: binding.workspace,
      permission: binding.permission,
      proposalId: binding.proposalId,
      goalTitle: binding.goalTitle,
      basis: 'workbench',
      source: 'promote_create',
    });
    this.manager.announceLoopx(threadId);
    this.manager.autoHandover.setOverride(threadId, false);
  }

  private finalizeAppliedGoalCreate(
    done: any,
    pending: PendingGoalCreatePromotion,
    threadId: string | null | undefined,
  ): { goalId: string; goalTitle: string; proposalId: string; workspace: string; permission: LoopxPermission } {
    const ids = done?.receipt?.resource_ids ?? {};
    const params = done?.normalized_parameters ?? {};
    const goalId = String(ids.goal_id ?? params.goal_id ?? pending.goalId).trim() || pending.goalId;
    const goalTitle = String(params.title ?? pending.goalTitle).trim() || goalId;
    const retained = this.bindPromotedThread(threadId, {
      goalId,
      goalAgentId: pending.goalAgentId,
      managedAgentId: typeof ids.managed_agent_id === 'string' ? ids.managed_agent_id : null,
      goalInstanceId: typeof ids.goal_instance_id === 'string' ? ids.goal_instance_id : null,
      workspace: pending.workspace,
      permission: pending.permission,
      proposalId: pending.proposalId,
      goalTitle,
    });
    return {
      goalId,
      goalTitle: retained?.goalTitle ?? goalTitle,
      proposalId: pending.proposalId,
      workspace: pending.workspace,
      permission: retained?.permission ?? pending.permission,
    };
  }

  private matchesPendingProposal(reviewed: any, pending: PendingGoalCreatePromotion): boolean {
    if (!reviewed || typeof reviewed !== 'object') return false;
    const returnedProposalId = typeof reviewed.proposal_id === 'string' ? reviewed.proposal_id.trim() : '';
    if (returnedProposalId && returnedProposalId !== pending.proposalId) return false;
    const returnedKey = typeof reviewed.idempotency_key === 'string' ? reviewed.idempotency_key.trim() : '';
    if (returnedKey && pending.operationId && returnedKey !== `workbench-goal.create-${pending.operationId}`) {
      return false;
    }
    const returnedGoalId =
      typeof reviewed.normalized_parameters?.goal_id === 'string'
        ? reviewed.normalized_parameters.goal_id.trim()
        : '';
    if (returnedGoalId && pending.goalId && returnedGoalId !== pending.goalId) return false;
    return true;
  }

  /**
   * Reconcile a persisted Core `goal.create` proposal after a crash, lost apply reply, or restart.
   * Binds reconciliation to the originating Core authority (`pending.coreOrigin`): mismatched Core
   * origins or bare 404 (`proposal_not_found`) responses are treated as uncertain so the supervision
   * fence and proposal journal remain intact until the original Core authority confirms the outcome.
   */
  async reconcilePendingGoalCreate(
    pending: PendingGoalCreatePromotion,
    threadId: string | null | undefined,
    opts: { applyIfRetryable?: boolean } = {},
  ): Promise<PendingGoalCreateReconcileResult> {
    const currentOrigin = this.core.origin;
    if (!pending.coreOrigin || pending.coreOrigin !== currentOrigin) {
      return {
        outcome: 'uncertain',
        status: 'core_authority_mismatch',
        error: new HttpError(409, 'task_promotion_core_mismatch', {
          code: 'task_promotion_core_mismatch',
          proposalId: pending.proposalId,
          expectedCoreOrigin: pending.coreOrigin ?? null,
          currentCoreOrigin: currentOrigin,
        }),
      };
    }

    let reviewed: any;
    try {
      const loaded = await loadProposal(pending.proposalId, this.core);
      reviewed = loaded?.proposal;
    } catch (err) {
      if (err instanceof CoreError && err.status === 404) {
        // A bare 404 cannot prove the original Core never committed (e.g. a different Core instance
        // now listens on the same origin or proposal storage was not loaded). Preserve fence & journal.
        return { outcome: 'uncertain', status: 'proposal_not_found', error: err };
      }
      return { outcome: 'uncertain', status: null, error: err };
    }

    if (!this.matchesPendingProposal(reviewed, pending)) {
      return {
        outcome: 'uncertain',
        status: 'core_authority_mismatch',
        error: new HttpError(409, 'task_promotion_core_mismatch', {
          code: 'task_promotion_core_mismatch',
          proposalId: pending.proposalId,
          expectedCoreOrigin: pending.coreOrigin,
          currentCoreOrigin: currentOrigin,
        }),
      };
    }

    const status = typeof reviewed?.status === 'string' ? reviewed.status.trim().toLowerCase() : '';
    if (status === 'applied') {
      try {
        return { outcome: 'applied', ...this.finalizeAppliedGoalCreate(reviewed, pending, threadId) };
      } catch (error) {
        return { outcome: 'uncertain', status, error };
      }
    }
    if (status === 'rejected' || status === 'cancelled' || status === 'stale' || status === 'expired') {
      return { outcome: 'not_applied', status };
    }

    const hasPartialGoalId = Boolean(reviewed?.receipt?.resource_ids?.goal_id);
    if (status === 'failed' && !hasPartialGoalId) {
      return { outcome: 'not_applied', status };
    }

    const isRetryable = status === 'preview_ready' || status === 'gated' || status === 'deferred' || (status === 'failed' && hasPartialGoalId);
    if (isRetryable) {
      if (threadId && this.bindings.get(threadId)) {
        return { outcome: 'uncertain', status, error: new HttpError(409, 'task_promotion_reconcile_uncertain') };
      }
      if (!opts.applyIfRetryable) {
        return hasPartialGoalId
          ? {
              outcome: 'uncertain',
              status: 'failed_partial',
              error: new HttpError(409, 'task_promotion_reconcile_uncertain', {
                code: 'task_promotion_reconcile_uncertain',
                proposalId: pending.proposalId,
                status,
              }),
            }
          : { outcome: 'retryable', status };
      }
      try {
        const applied = await applyProposal(pending.proposalId, this.core);
        const done = applied?.proposal;
        const doneStatus = typeof done?.status === 'string' ? done.status.trim().toLowerCase() : '';
        if (doneStatus === 'applied') {
          return { outcome: 'applied', ...this.finalizeAppliedGoalCreate(done, pending, threadId) };
        }
        if (doneStatus === 'rejected' || doneStatus === 'cancelled' || doneStatus === 'stale' || doneStatus === 'expired') {
          return { outcome: 'not_applied', status: doneStatus };
        }
        return {
          outcome: 'uncertain',
          status: doneStatus || null,
          error: new HttpError(409, '核心没有创建这个 Goal（预览可能已过期或受阻）', {
            code: 'proposal_not_applied',
            proposalId: pending.proposalId,
            status: done?.status,
          }),
        };
      } catch (applyErr) {
        // Re-check the proposal once so a lost reply after Core commit still reconciles cleanly.
        try {
          const reloaded = (await loadProposal(pending.proposalId, this.core))?.proposal;
          if (!this.matchesPendingProposal(reloaded, pending)) {
            return { outcome: 'uncertain', status: 'core_authority_mismatch', error: applyErr };
          }
          const reloadStatus = typeof reloaded?.status === 'string' ? reloaded.status.trim().toLowerCase() : '';
          if (reloadStatus === 'applied') {
            return { outcome: 'applied', ...this.finalizeAppliedGoalCreate(reloaded, pending, threadId) };
          }
          if (
            reloadStatus === 'rejected' ||
            reloadStatus === 'cancelled' ||
            reloadStatus === 'stale' ||
            reloadStatus === 'expired' ||
            (reloadStatus === 'failed' && !reloaded?.receipt?.resource_ids?.goal_id)
          ) {
            return { outcome: 'not_applied', status: reloadStatus };
          }
          return { outcome: 'uncertain', status: reloadStatus || null, error: applyErr };
        } catch (reloadErr) {
          if (reloadErr instanceof CoreError && reloadErr.status === 404) {
            return { outcome: 'uncertain', status: 'proposal_not_found', error: reloadErr };
          }
          return { outcome: 'uncertain', status: null, error: applyErr };
        }
      }
    }

    return {
      outcome: 'uncertain',
      status: status || null,
      error: new HttpError(409, 'task_promotion_reconcile_uncertain', {
        code: 'task_promotion_reconcile_uncertain',
        proposalId: pending.proposalId,
        status: status || 'unknown',
      }),
    };
  }

  /**
   * S4 single-owner handoff: create a new Core Goal via preview + apply (`open_session: false`)
   * and bind the task's existing Workbench thread to it without opening a duplicate thread.
   */
  async createGoalForExistingThread(input: {
    threadId?: string | null;
    title: string;
    objective: string;
    completion?: string;
    boundary?: string;
    agent: string;
    permission?: LoopxPermission;
    cwd: string;
    /** Set by callers that fall back to an existing task name before calling us. */
    hasExplicitTitle?: boolean;
    acceptLanguage?: unknown;
    onProposalReady?: (pending: PendingGoalCreatePromotion) => void;
  }): Promise<{ goalId: string; goalTitle: string; proposalId: string; workspace: string; permission: LoopxPermission }> {
    const requestedPermission: LoopxPermission = input.permission ?? 'workspace_auto';
    const { goalAgentId, permission } = this.pick(input.agent, requestedPermission);
    const ws = await this.workspace(input.cwd);
    if (input.threadId) {
      if (!this.manager) throw new HttpError(503, 'loopx adapter is not attached');
      this.requireLocalOwner(input.threadId);
      const thread = this.manager.threadView(input.threadId);
      const threadBaseCwd = thread.worktree?.of || thread.cwd;
      if (this.allowedDir(threadBaseCwd) !== ws.path) {
        throw new HttpError(409, '只能在与线程相同的工作目录里创建并绑定 Goal', {
          code: 'workspace_mismatch',
          workspace: ws.path,
        });
      }
    }
    const objective = asText(input.objective, 'objective', 32000);
    if (!boundedVisibleText(objective, 1)) throw new HttpError(400, 'objective must be bounded visible text');
    const explicitTitle = boundedVisibleText(input.title ?? '', 200);
    // Steward substitutes its existing task name for a blank requested title. Its separate flag
    // preserves the user's intent; direct callers retain the legacy infer-from-title behavior.
    const customTitle = input.hasExplicitTitle ?? Boolean(explicitTitle);
    const title = explicitTitle || defaultGoalTitle(objective);
    const locale = goalLocale(input.acceptLanguage);
    const completion = (input.completion ?? '').trim();
    const boundary = (input.boundary ?? '').trim();
    const operationId = randomUUID();
    const draft: GoalDraft = {
      goalId: `goal-${operationId}`,
      title,
      objective,
      completion,
      boundary,
      goalAgentId,
      workspaceRef: ws.ref,
      permission: corePermission(permission),
      operationId,
      locale,
    };
    try {
      const { proposal } = await previewGoalCreate(draft, this.core);
      if (!proposal || typeof proposal.proposal_id !== 'string' || !proposal.proposal_id) {
        throw new HttpError(502, '核心未返回有效的 Goal 创建预览', { code: 'bad_proposal' });
      }
      const resolvedGoalId =
        typeof proposal.normalized_parameters?.goal_id === 'string' && proposal.normalized_parameters.goal_id.trim()
          ? proposal.normalized_parameters.goal_id.trim()
          : draft.goalId;
      const pending: PendingGoalCreatePromotion = {
        mode: 'create',
        proposalId: proposal.proposal_id,
        operationId,
        goalId: resolvedGoalId,
        goalTitle: draft.title,
        goalAgentId,
        workspace: ws.path,
        permission,
        startedAt: new Date().toISOString(),
        coreOrigin: this.core.origin,
      };
      if (input.threadId && this.bindings.get(input.threadId)) {
        throw new HttpError(409, 'task_not_promotable:thread_already_bound', { code: 'task_not_promotable' });
      }
      // Persist the task <-> Core proposal correlation BEFORE applying so crashes or lost replies can reconcile.
      input.onProposalReady?.(pending);

      const applied = await applyProposal(proposal.proposal_id, this.core);
      const done = applied?.proposal;
      if (!done || done.status !== 'applied') {
        throw new HttpError(409, '核心没有创建这个 Goal（预览可能已过期或受阻）', {
          code: 'proposal_not_applied',
          status: done?.status,
        });
      }
      const finalized = this.finalizeAppliedGoalCreate(done, pending, input.threadId);
      if (!customTitle) {
        this.scheduleGoalAutoTitle({
          goalId: finalized.goalId,
          threadId: input.threadId ?? undefined,
          agent: input.agent,
          objective,
          expectedTitle: finalized.goalTitle,
          locale,
        });
      }
      return finalized;
    } catch (err) {
      return this.fail(err);
    }
  }

  async goal(threadId: string, refresh: boolean) {
    const binding = this.bindings.get(threadId);
    if (!binding) throw new HttpError(404, 'not a LoopX Goal conversation');
    const observedAt = new Date().toISOString();
    try {
      const state = await this.states.get(binding.goalId, refresh);
      if (state.title !== binding.goalTitle) this.syncGoalTitle(binding.goalId, state.title);
      return { binding: { ...binding, goalTitle: state.title }, state, freshness: 'fresh', observedAt };
    }
    catch (err) { return { binding, state: null, freshness: 'unavailable', observedAt, error: err instanceof Error ? err.message : String(err) }; }
  }

  /** Best-effort native Goal fields for the local A2UI surface; Core failure is not a UI error. */
  async goalSurfaceDetail(goalId: string): Promise<Record<string, unknown> | undefined> {
    const [status, acceptance] = await Promise.allSettled([
      this.states.get(goalId),
      coreJson<Record<string, unknown>>(`/api/chat/goal-acceptance?goal_id=${encodeURIComponent(goalId)}`, { timeoutMs: 2000 }, this.core),
    ]);
    const state = status.status === 'fulfilled' ? status.value : undefined;
    const reply = acceptance.status === 'fulfilled' ? acceptance.value : undefined;
    const trees = reply?.ok === true && reply.goal_id === goalId ? {
      acceptanceRead: true,
      goal_acceptance_contract: reply.goal_acceptance_contract,
      mounted_verify_tree: reply.mounted_verify_tree,
    } : undefined;
    if (!state) return trees;
    return {
      title: state.title,
      status: state.status,
      ...(state.updatedAt ? { sinceDelta: `Core state updated ${state.updatedAt}` } : {}),
      ...(state.summary ? { summary: state.summary } : {}),
      userTodos: state.userTodos,
      agentTodos: state.agentTodos,
      ...(state.quota && { quota: state.quota }),
      acceptance_observation: state.acceptanceObservation,
      ...trees,
    };
  }

  async requireOrdinaryTurn(thread: Pick<ThreadView, 'agent' | 'agentSessionId' | 'cwd'>): Promise<void> {
    const adapter = this.deps.adapters.get(thread.agent);
    if (adapter?.id !== 'codex' || !thread.agentSessionId) return;
    const configDir = (await adapter.sessionLocation?.(null, thread.cwd))?.configDir;
    if (configDir && await this.hasControllerLocator(configDir, thread.agentSessionId)) {
      throw new HttpError(409, 'Send input through the original Controller Turn', { code: 'controller_input_required' });
    }
  }

  private async hasControllerLocator(configDir: string, sessionId: string): Promise<boolean> {
    // The locator distinguishes ordinary conversations. Core validates the original journal for C1 input.
    const key = createHash('sha256').update(sessionId).digest('hex');
    try {
      await lstat(join(configDir, 'loopx', 'controller-sessions', `${key}.json`));
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') return false;
      throw new HttpError(503, 'Original Controller session could not be checked', { code: 'controller_input_unavailable' });
    }
    return true;
  }

  async controllerProfile(threadId: string, input: { workspace?: unknown; validator?: unknown; todoId?: unknown; deadline?: unknown; contextStrategy?: unknown }) {
    this.requireLocalOwner(threadId);
    const binding = this.bindings.get(threadId);
    const thread = binding && this.manager?.threadView(threadId);
    const adapter = binding && thread ? this.deps.adapters.get(thread.agent) : undefined;
    // Scoped Controller/Worker confirmation binds a Codex worker subdirectory and launch fingerprint.
    // Keep it restricted to Codex until Core exposes a matching OAR-scoped write & fingerprint contract.
    if (!binding || !thread || adapter?.id !== 'codex') {
      throw new HttpError(404, 'controller_profile_unavailable', { code: 'controller_profile_unavailable' });
    }
    if (binding.permission === 'read_only') {
      throw new HttpError(409, 'controller_profile_read_only', { code: 'controller_profile_read_only' });
    }
    const workspaceInput = asText(input?.workspace, 'workspace', 1024);
    const todoId = input?.todoId === undefined ? undefined : asText(input.todoId, 'todoId', 200);
    const validatorInput = todoId === undefined ? asText(input?.validator, 'validator', 1024) : undefined;
    const deadline = input?.deadline;
    const contextStrategy = input?.contextStrategy;
    if (isAbsolute(workspaceInput) || (validatorInput !== undefined && isAbsolute(validatorInput))
        || (todoId !== undefined && input.validator !== undefined)
        || typeof deadline !== 'number' || !Number.isSafeInteger(deadline) || deadline <= 0
        || (contextStrategy !== undefined && contextStrategy !== 'off')) {
      throw new HttpError(400, 'controller_profile_invalid', { code: 'controller_profile_invalid' });
    }
    const project = await this.resolveGoalWorkspace(binding.goalId, [binding.workspace], { requireActive: false });
    let workspace: string;
    let validator: string | undefined;
    try {
      workspace = realpathSync(join(project, workspaceInput));
      if (workspace === project || !isWithinWorkdirs(workspace, [project]) || !statSync(workspace).isDirectory()) {
        throw new Error('invalid role workspace');
      }
      if (validatorInput !== undefined) {
        validator = realpathSync(join(project, validatorInput));
        if (!isWithinWorkdirs(validator, [project]) || isWithinWorkdirs(validator, [workspace])
            || !statSync(validator).isFile()) throw new Error('invalid validator');
        await access(validator, constants.X_OK);
      }
    } catch {
      throw new HttpError(400, 'controller_profile_invalid', { code: 'controller_profile_invalid' });
    }
    const instance = randomUUID();
    const profile: ControllerProfileInput = { goalId: binding.goalId,
      agentId: binding.managedAgentId ?? binding.goalAgentId, project, workspace, deadline, contextStrategy,
      ...(todoId === undefined ? { validator: validator! } : { todoId, instance }) };
    const configDir = todoId === undefined ? undefined
      : (await this.deps.adapters.get(thread.agent)?.sessionLocation?.(null, thread.cwd))?.configDir;
    const { fingerprint, ...preview } = await previewControllerProfile(this.cli, profile, configDir)
      .catch((cause: unknown) => {
        const code = cause instanceof ControllerProfileContextConflict
          ? ControllerProfileContextConflict.code : 'controller_profile_unavailable';
        throw new HttpError(409, code, { code });
      });
    if (!fingerprint) return preview;
    const dir = join(this.deps.dataDir, 'loopx-controller-launches');
    mkdirSync(dir, { recursive: true, mode: 0o700 });
    const reviewed: ReviewedControllerLaunch = { threadId, goalInstanceId: binding.goalInstanceId, profile, fingerprint, configDir };
    writeFileSync(join(dir, instance + '.json'), JSON.stringify(reviewed), { flag: 'wx', mode: 0o600, flush: true });
    return { ...preview, launchId: instance, workerWorkspace: relative(profile.project, profile.workspace) };
  }

  private async controllerLaunch(threadId: string, value: unknown, execute: boolean) {
    this.requireLocalOwner(threadId);
    const launchId = asText(value, 'launchId', 36);
    if (!/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(launchId)) {
      throw new HttpError(400, 'Invalid role launch ID');
    }
    const file = join(this.deps.dataDir, 'loopx-controller-launches', launchId);
    let reviewed: ReviewedControllerLaunch;
    try { reviewed = JSON.parse(readFileSync(file + '.json', 'utf8')); }
    catch { throw new HttpError(404, 'Role launch review is unavailable', { code: 'controller_profile_unavailable' }); }
    const binding = this.bindings.get(threadId);
    const thread = this.manager?.threadView(threadId);
    if (reviewed.threadId !== threadId || reviewed.profile?.instance !== launchId || !thread
      || !binding || binding.permission === 'read_only' || binding.goalId !== reviewed.profile.goalId
      || (binding.managedAgentId ?? binding.goalAgentId) !== reviewed.profile.agentId
      || binding.goalInstanceId !== reviewed.goalInstanceId || !isWithinWorkdirs(thread.cwd, this.deps.dirs.all())) {
      throw new HttpError(409, 'Role launch does not match the current Goal conversation');
    }
    const started = file + '.started';
    const reviewChanged = file + '.review-changed';
    if (execute && !existsSync(started)) {
      const adapter = this.deps.adapters.get(thread.agent);
      const configDir = (await adapter?.sessionLocation?.(null, thread.cwd))?.configDir;
      if (adapter?.id !== 'codex' || configDir !== reviewed.configDir
        || await this.resolveGoalWorkspace(binding.goalId, [binding.workspace], { requireActive: false }) !== reviewed.profile.project
        || this.bindings.get(threadId) !== binding) throw new HttpError(409, 'The reviewed Goal conversation changed');
      try {
        writeFileSync(started, '', { flag: 'wx', mode: 0o600, flush: true });
        this.runningControllerLaunches.add(launchId);
        void startControllerRole(this.cli, reviewed.profile, reviewed.fingerprint, configDir)
          .then(status => {
            if (status === 'review_changed') {
              writeFileSync(reviewChanged, '', { flag: 'wx', mode: 0o600, flush: true });
            }
          })
          .catch(() => { /* Only observed Core evidence can establish the result. */ })
          .finally(() => { this.runningControllerLaunches.delete(launchId); });
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error;
      }
    }
    if (this.runningControllerLaunches.has(launchId)) return { launchId, status: 'pending' };
    if (!existsSync(started)) return { launchId, status: 'reviewed' };
    const observed = await readControllerLaunch(this.cli, reviewed.profile);
    return { launchId, ...(observed ?? { status: existsSync(reviewChanged) ? 'review_changed' : 'unconfirmed' }) };
  }

  private async controllerTurn(threadId: string, query: URLSearchParams, input?: { workerSequence: number; operationId: string; text: string }) {
    if (!this.manager) throw new HttpError(503, 'Original Turn reader is unavailable');
    const instance = query.get('turnInstanceId');
    if (instance !== null && (input || query.has('turnKey'))) throw new HttpError(400, 'Turn instance ID is for readback only');
    const subject: ControllerTurnSubject | undefined = input || query.size > 0 ? {
      goalId: asText(query.get('goalId'), 'goalId', 200),
      agentId: asText(query.get('agentId'), 'agentId', 200),
      ...(instance === null ? { turnKey: asText(query.get('turnKey'), 'turnKey', 71) }
        : { turnInstanceId: asText(instance, 'turnInstanceId', 200) }),
    } : undefined;
    if (subject?.turnKey && !/^sha256:[a-f0-9]{64}$/.test(subject.turnKey)) throw new HttpError(400, 'Invalid Turn key');
    const thread = this.manager.getThread(threadId);
    const session = thread.agentSessionId;
    const binding = this.bindings.get(threadId);
    const adapter = this.deps.adapters.get(thread.agent);
    if (!session || adapter?.id !== 'codex') {
      if (!subject) return null;
      throw new HttpError(409, 'Conversation does not match the original Controller');
    }
    const configDir = input ? undefined : (await adapter.sessionLocation?.(null, thread.cwd))?.configDir;
    const located = !subject && configDir ? await this.hasControllerLocator(configDir, session) : undefined;
    if (located === false) return null;
    if (!this.cli.registry) {
      if (!subject && !located) return null;
      throw new HttpError(503, 'Original Turn reader is unavailable');
    }
    if ((binding && subject && binding.goalId !== subject.goalId) || !isWithinWorkdirs(thread.cwd, this.deps.dirs.all())) {
      throw new HttpError(409, 'Conversation does not match the original Controller');
    }
    const requested = input && subject?.turnKey
      ? submitControllerInput(this.cli, subject.goalId, subject.agentId, subject.turnKey, session, input)
      : readControllerTurn(this.cli, session, subject, configDir);
    const turn = await requested.catch((error: Error) => {
      throw new HttpError(409, 'Original Controller Turn is unavailable', { code: error.message });
    });
    if (located && !turn) {
      throw new HttpError(409, 'Original Controller Turn is unavailable', { code: 'original_turn_unavailable' });
    }
    const current = this.manager.getThread(threadId);
    if (current.agentSessionId !== session || current.cwd !== thread.cwd || this.bindings.get(threadId) !== binding
        || (binding && turn && 'goalId' in turn && turn.goalId !== binding.goalId)
        || !isWithinWorkdirs(current.cwd, this.deps.dirs.all())) {
      throw new HttpError(409, 'Conversation changed during the original Turn read');
    }
    return turn;
  }

  async health() {
    const core = await fetch(new URL('/healthz', this.core), { signal: AbortSignal.timeout(3000) }).then((r) => r.ok, () => false);
    return { core: { ok: core, url: this.core.origin } };
  }

  /** Handles `/api/loopx/...` routes of its own. Returns false for anything it does not own. */
  async handle(req: IncomingMessage, res: ServerResponse, path: string, url: URL, owner = false): Promise<boolean> {
    const method = req.method ?? 'GET';
    const reader = /^\/api\/loopx\/session-reader\/([^/]+)$/.exec(path);
    if (reader && method === 'POST') {
      if (!this.manager) throw new HttpError(503, 'loopx adapter is not attached');
      send(res, 200, await this.attached.read(this.manager, decodeURIComponent(reader[1]), await body(req, 4096)));
      return true;
    }
    const handoff = attachedHandoff(path);
    if (handoff && (method === 'GET' || method === 'POST')) {
      if (!this.manager) throw new HttpError(503, 'loopx adapter is not attached');
      const id = decodeURIComponent(handoff[1]);
      const input = method === 'POST' ? await body(req, 4096) : undefined;
      if (Boolean(handoff[2]) !== (input?.destination !== undefined) || (handoff[2] && !owner)) {
        throw new HttpError(403, 'Local owner handoff required', { code: 'handoff_owner' });
      }
      send(res, 200, method === 'GET' ? await this.handoffs.preview(this.manager, id)
        : await this.handoffs.apply(this.manager, id, input));
      return true;
    }
    if (path === '/api/loopx/health' && method === 'GET') { send(res, 200, await this.health()); return true; }
    if (path === '/api/loopx/capabilities' && method === 'GET') { send(res, 200, { agents: this.capabilities(owner) }); return true; }
    if (path === '/api/loopx/workspaces' && method === 'GET') {
      const granted = await grantedWorkspaces(this.core).catch((err) => { throw new HttpError(502, err.message, { code: 'loopx_core_unavailable' }); });
      const items = granted.map((g) => ({ ...g, path: this.locate(g), granted: true }));
      const seenRefs = new Set(items.map((w) => w.ref));
      const seenPaths = new Set(items.flatMap((w) => (w.path ? [w.path] : [])));
      for (const root of this.deps.dirs.all()) {
        let real: string;
        try { real = realpathSync(root); if (!statSync(real).isDirectory()) continue; } catch { continue; }
        const ref = workspaceRef(real);
        if (seenRefs.has(ref) || seenPaths.has(real)) continue;
        seenRefs.add(ref);
        seenPaths.add(real);
        items.push({ ref, title: basename(real) || real, path: real, granted: false });
      }
      send(res, 200, { workspaces: items });
      return true;
    }
    if (path === '/api/loopx/launch/preview' && method === 'POST') { send(res, 200, await this.preview(await body(req), req.headers['accept-language'], owner)); return true; }
    if (path === '/api/loopx/launch/apply' && method === 'POST') { send(res, 200, await this.apply(await body(req), owner)); return true; }
    const activate = /^\/api\/loopx\/launch\/activate\/([^/]+)$/.exec(path);
    if (activate && method === 'POST') {
      let id: string;
      try { id = decodeURIComponent(activate[1]!); } catch { throw new HttpError(400, 'Invalid threadId'); }
      const raw = await body(req, 4096);
      if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new HttpError(400, 'Expected a request object');
      send(res, 200, await this.activateManagedLaunch(id, raw as Record<string, unknown>, owner));
      return true;
    }
    if (path === '/api/loopx/launch/join' && method === 'POST') { send(res, 200, await this.join(await body(req))); return true; }
    const inline = /^\/api\/loopx\/goals\/([^/]+)\/(inline-turns|gates\/([^/]+)\/resolve)$/.exec(path);
    if (inline) {
      if (!this.manager) throw new HttpError(503, 'LoopX adapter unavailable');
      if (method !== (inline[2] === 'inline-turns' ? 'GET' : 'POST')) throw new HttpError(405, 'Method not allowed');
      const decode = (value: string) => {
        try { return decodeURIComponent(value); } catch { throw new HttpError(400, 'Invalid identifier'); }
      };
      const id = decode(inline[1]);
      if (!/^[\w][\w.-]{0,159}$/.test(id)) throw new HttpError(400, 'Invalid Goal id');
      try {
        if (method === 'GET') {
          const rawParent = url.searchParams.get('parentThreadId') ?? url.searchParams.get('threadId');
          const rawLimit = url.searchParams.get('limit');
          if (rawParent !== null && (!rawParent.trim() || rawParent.length > 200
            || /[\u0000-\u001f\u007f]/.test(rawParent))) throw new HttpError(400, 'Invalid parentThreadId');
          const parentThreadId = rawParent === null ? undefined : rawParent.trim();
          let limit: number | undefined;
          if (rawLimit !== null) {
            limit = Number(rawLimit);
            if (!Number.isInteger(limit) || limit < 1 || limit > 200) throw new HttpError(400, 'Invalid limit');
          }
          send(res, 200, await this.inlineTurns.read(id, this.manager, { parentThreadId, limit }));
        }
        else {
          const input = await body(req, 8192);
          if (!input || typeof input !== 'object' || Array.isArray(input)) throw new HttpError(400, 'Expected a request object');
          send(res, 200, await this.inlineTurns.resolve(id, decode(inline[3]), input, this.manager));
        }
      } catch (err) { this.fail(err); }
      return true;
    }
    const goal = /^\/api\/loopx\/goal\/([^/]+)$/.exec(path);
    if (goal && method === 'GET') { send(res, 200, await this.goal(decodeURIComponent(goal[1]), url.searchParams.get('refresh') === '1')); return true; }
    const permissionRoute = /^\/api\/loopx\/goal\/([^/]+)\/permission$/.exec(path);
    if (permissionRoute && method === 'POST') {
      if (!this.manager) throw new HttpError(503, 'loopx adapter is not attached');
      const id = decodeURIComponent(permissionRoute[1]);
      const input = await body(req, 1024);
      if (!this.binding(id)) throw new HttpError(404, 'Goal binding not found');
      await this.setGoalPermission(input?.goalId, { ...input, threadId: id });
      send(res, 200, { binding: this.binding(id) });
      return true;
    }
    const profile = /^\/api\/loopx\/controller-profile\/([^/]+)$/.exec(path);
    if (profile && method === 'POST') {
      send(res, 200, await this.controllerProfile(decodeURIComponent(profile[1]), await body(req, 8192)));
      return true;
    }
    const launch = /^\/api\/loopx\/controller-launch\/([^/]+)$/.exec(path);
    if (launch && method === 'POST') {
      const input = await body(req, 2048);
      send(res, 202, await this.controllerLaunch(decodeURIComponent(launch[1]), input?.launchId, true));
      return true;
    }
    if (launch && method === 'GET') {
      send(res, 200, await this.controllerLaunch(decodeURIComponent(launch[1]), url.searchParams.get('launchId'), false));
      return true;
    }
    const turn = /^\/api\/loopx\/controller-turn\/([^/]+)$/.exec(path);
    if (turn && method === 'GET') { send(res, 200, await this.controllerTurn(decodeURIComponent(turn[1]), url.searchParams)); return true; }
    if (turn && method === 'POST') {
      const input = await body(req, 32 * 1024);
      if (!input || typeof input.text !== 'string' || !input.text.trim() || Buffer.byteLength(input.text) > 4096
          || typeof input.operationId !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(input.operationId)
          || !Number.isSafeInteger(input.workerSequence) || input.workerSequence < 1) {
        throw new HttpError(400, 'Expected text, operationId and the observed Worker sequence');
      }
      send(res, 202, await this.controllerTurn(decodeURIComponent(turn[1]), url.searchParams, input));
      return true;
    }
    return false;
  }
}

export type { GoalState };
