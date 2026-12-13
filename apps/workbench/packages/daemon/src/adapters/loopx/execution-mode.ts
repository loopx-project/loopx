import { randomUUID } from 'node:crypto';
import { existsSync, mkdirSync, realpathSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { HttpError } from '../../errors.js';
import type { StewardDispatchService, StewardTaskRecord } from '../../steward-dispatch.js';
import type { ThreadManager } from '../../threads.js';
import type { LoopxBindings, LoopxPermission } from './binding.js';
import { mergeTurns, workbenchGate, workbenchTurn, type Row } from './inline-turns.js';
import { ManagedGoals } from './managed-goals.js';

type Mode = 'co_create' | 'autonomous';
type TaskSummary = { taskId: string; title: string; status: string; agent: string; threadId: string | null };
export interface GoalExecutionModeState {
  goalId: string;
  permission?: LoopxPermission;
  availablePermissions?: LoopxPermission[];
  permissionEditable?: boolean;
  mode: Mode;
  leaseOwner: 'workbench' | 'core_turn' | 'draining' | 'none';
  drainingTargetMode: Mode | null;
  activeCoCreateTasks: TaskSummary[];
  activeAutoTurnId: string | null;
  activeAutoPhase: string | null;
  coreExecutor: string | null;
  canSwitchToAutonomous: boolean;
  handoffRequired: boolean;
  updatedAt: string;
}

type Lease = Pick<GoalExecutionModeState, 'mode' | 'leaseOwner' | 'drainingTargetMode' | 'coreExecutor' | 'updatedAt'
  | 'activeAutoTurnId' | 'activeAutoPhase'> & {
  agent?: string;
  sessionId?: string;
  instance?: string | null;
  routes?: string[];
  once?: boolean;
  continueGoal?: boolean;
  operation?: string;
  interruptAndCancel?: boolean;
};
type Listener = (type: 'goal_execution_mode.changed' | 'goal_inline_turns.updated', data: Row) => void;
const now = () => new Date().toISOString();
const initial = (): Lease => ({ mode: 'co_create', leaseOwner: 'workbench', drainingTargetMode: null,
  activeAutoTurnId: null, activeAutoPhase: null, coreExecutor: null, updatedAt: now() });
const summary = (t: StewardTaskRecord): TaskSummary =>
  ({ taskId: t.id, title: t.title, status: t.status, threadId: t.threadId, agent: t.agent });

export class GoalExecution {
  private readonly file: string;
  private readonly leases = new Map<string, Lease>();
  private readonly listeners = new Set<Listener>();
  private readonly resolving = new Set<string>();
  private readonly changing = new Set<string>();
  private readonly starting = new Map<string, TaskSummary[]>();
  private dispatch?: StewardDispatchService;
  private timer?: NodeJS.Timeout;

  constructor(private dataDir: string, private bindings: LoopxBindings, private core: ManagedGoals,
    private readonly permissionsFor?: (threadId: string) => LoopxPermission[]) {
    this.file = join(dataDir, 'loopx-execution.json');
    if (existsSync(this.file)) {
      for (const [id, lease] of Object.entries<Lease>(JSON.parse(readFileSync(this.file, 'utf8')))) {
        const valid = lease.mode === 'autonomous'
          ? lease.leaseOwner === 'core_turn' && !!lease.agent && !!lease.sessionId
          : lease.mode === 'co_create' && (lease.leaseOwner === 'workbench'
            || (lease.leaseOwner === 'draining' && lease.drainingTargetMode === 'autonomous' && !!lease.operation));
        if (!valid) throw new Error('Invalid Goal lease');
        // Preserve an incomplete legacy handoff without replaying destructive operations.
        const { pause, ...saved } = lease as Lease & { pause?: boolean };
        this.leases.set(id, pause ? { ...saved, interruptAndCancel: true } : saved);
      }
    }
  }

  attach(dispatch: StewardDispatchService) {
    clearInterval(this.timer);
    this.dispatch = dispatch;
    this.timer = setInterval(() => {
      for (const [id, lease] of this.leases) {
        if (lease.leaseOwner === 'draining' || lease.once || (lease.sessionId && lease.mode === 'autonomous' && this.listeners.size)) {
          void this.refresh(id);
        }
      }
    }, 2000);
    this.timer.unref();
  }

  dispose() { clearInterval(this.timer); this.dispatch = undefined; }

  subscribe(listener: Listener) {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  changed(id?: string) {
    if (!id) return;
    for (const listener of this.listeners) listener('goal_inline_turns.updated', { goalId: id, updatedAt: now() });
    if (this.leases.get(id)?.leaseOwner === 'draining') queueMicrotask(() => void this.refresh(id));
  }

  private tasks(id: string) { return this.dispatch?.goalTasks(id) ?? []; }

  private independent(id: string, cwd?: string) {
    const root = this.bindings.latest(id)?.binding.workspace;
    if (!root || !cwd) return false;
    try { return realpathSync(root) !== realpathSync(cwd); } catch { return false; }
  }

  private active(id: string) {
    const work = this.tasks(id).filter(t => !t.readonly && (t.status === 'running' || t.status === 'queued_workspace')
      && !this.independent(id, t.resolvedCwd || t.sourceCwd)).map(summary);
    for (const pending of this.starting.get(id) ?? []) if (!work.some(t => t.taskId === pending.taskId)) work.push(pending);
    return work;
  }

  state(id: string, lease = this.leases.get(id) ?? initial()): GoalExecutionModeState {
    const { mode, leaseOwner, drainingTargetMode, activeAutoTurnId, activeAutoPhase, coreExecutor, updatedAt } = lease;
    const current = this.bindings.latest(id);
    const availablePermissions = current && !current.binding.goalMissing ? this.permissionsFor?.(current.threadId) ?? [] : [];
    const changedAt = current?.binding.permissionChangedAt;
    const activeCoCreateTasks = this.active(id);
    const handoffRequired = mode === 'co_create' && activeCoCreateTasks.length > 0;
    return { goalId: id, mode, leaseOwner, drainingTargetMode, activeCoCreateTasks, activeAutoTurnId, activeAutoPhase,
      permission: current?.binding.permission, availablePermissions, permissionEditable: availablePermissions.length > 0,
      coreExecutor, canSwitchToAutonomous: !handoffRequired && leaseOwner === 'workbench', handoffRequired,
      updatedAt: changedAt && changedAt > updatedAt ? changedAt : updatedAt };
  }

  private save(id: string, value: Lease) {
    const lease = { ...value, updatedAt: now() };
    mkdirSync(this.dataDir, { recursive: true });
    const tmp = this.file + '.tmp';
    writeFileSync(tmp, JSON.stringify(Object.fromEntries(new Map(this.leases).set(id, lease))), { mode: 0o600 });
    renameSync(tmp, this.file);
    this.leases.set(id, lease);
    return this.publish(id);
  }

  publish(id: string) {
    const execution = this.state(id);
    for (const listener of this.listeners) listener('goal_execution_mode.changed', { goalId: id, execution });
    this.changed(id);
    return execution;
  }

  private conflict(id: string): never {
    throw new HttpError(409, '请先切回「协创」再派发可写任务', { ok: false, code: 'goal_owned_by_autonomous_turn', goalId: id });
  }

  async assertWritable(id?: string, readonly = false, admitted = false, cwd?: string) {
    if (!id || readonly || this.independent(id, cwd)) return;
    const before = this.leases.get(id);
    if (before?.leaseOwner === 'draining' && (!admitted || before.interruptAndCancel || before.sessionId)) this.conflict(id);
    const binding = this.bindings.latest(id)?.binding;
    const writers = await this.core.writers(id, binding?.goalInstanceId);
    const current = this.leases.get(id);
    if (writers.length || (current !== before && current?.leaseOwner !== 'workbench')) this.conflict(id);
    // An old observation is not a durable grant. Retire it only at a write boundary.
    if (current?.mode === 'autonomous') this.save(id, this.released(current));
  }

  // Reserve synchronously so a handoff sees work that is still preparing its directory.
  reserve(task?: StewardTaskRecord | null, queued = false) {
    const id = task?.returnRoute?.goalId;
    if (!id || !task || task.readonly) return;
    if (this.independent(id, task.resolvedCwd || task.sourceCwd)) return;
    const lease = this.leases.get(id);
    if (lease?.leaseOwner === 'draining' && (!queued || lease.interruptAndCancel || lease.sessionId)) this.conflict(id);
    const entry = { ...summary(task), status: 'starting' };
    const pending = this.starting.get(id) ?? [];
    pending.push(entry);
    this.starting.set(id, pending);
    return () => {
      pending.splice(pending.indexOf(entry), 1);
      if (!pending.length) this.starting.delete(id);
      this.changed(id);
    };
  }

  private preferred(id: string) {
    const binding = this.bindings.latest(id)?.binding;
    return this.leases.get(id)?.agent ?? binding?.managedAgentId ?? binding?.goalAgentId;
  }

  private async exclusive<T>(id: string, act: () => Promise<T>) {
    if (this.changing.has(id)) throw new HttpError(409, 'Goal handoff in progress', { code: 'handoff_in_progress' });
    this.changing.add(id);
    try { return await act(); } finally { this.changing.delete(id); }
  }

  private released(lease: Lease): Lease {
    return { ...initial(), agent: lease.agent, coreExecutor: lease.coreExecutor, routes: lease.routes };
  }

  private project(lease: Lease, sessions: Row[]): Lease {
    if (lease.leaseOwner === 'draining') return lease;
    const live = sessions.find(s => s.active_turn_id || s.continue_goal);
    if (!live) return lease.mode === 'autonomous' ? this.released(lease) : lease;
    const same = live.session_id === lease.sessionId && live.goal_instance_id === lease.instance;
    return { ...(same ? lease : initial()), mode: 'autonomous', leaseOwner: 'core_turn',
      sessionId: live.session_id, instance: live.goal_instance_id, agent: live.managed_agent_id,
      coreExecutor: live.executor_endpoint_id ?? live.agent_id, activeAutoTurnId: live.active_turn_id ?? null,
      activeAutoPhase: live.active_turn_id ? live.status : null, continueGoal: !!live.continue_goal,
      routes: live.continuation_reply_routes ?? lease.routes };
  }

  async switch(id: string, input: Row, once = false, agent?: string): Promise<GoalExecutionModeState &
    Partial<Awaited<ReturnType<StewardDispatchService['interruptAndCancel']>>> & { outcome?: string }> {
    const { mode = once ? 'autonomous' : undefined, executor, continueGoal } = input;
    const strategy = input.strategy === 'pause_and_switch' ? 'interrupt_and_cancel' : input.strategy ?? 'check';
    const strategies = mode === 'co_create' ? ['check', 'drain', 'interrupt'] : ['check', 'drain', 'interrupt_and_cancel'];
    if (!['co_create', 'autonomous'].includes(mode) || !strategies.includes(strategy)
      || (executor !== undefined && (typeof executor !== 'string' || !/^[\w.-]{1,80}$/.test(executor)))
      || (continueGoal !== undefined && typeof continueGoal !== 'boolean')) throw new HttpError(400, 'Invalid execution mode');
    return this.exclusive(id, async () => {
      let old = this.leases.get(id) ?? initial();
      if (mode === 'co_create') {
        if (!old.sessionId && old.leaseOwner !== 'draining') {
          old = this.project(old, await this.core.writers(id, this.bindings.latest(id)?.binding.goalInstanceId));
        }
        if (!old.sessionId) return this.save(id, this.released(old));
        const session = await this.current(id, old);
        if (input.turnId !== undefined && input.turnId !== session.active_turn_id) throw new HttpError(409, 'Core turn changed');
        const { active, outcome } = await this.core.stop(session, strategy === 'interrupt');
        const next = active ? { ...this.project({ ...old, leaseOwner: 'core_turn' }, [active]),
          drainingTargetMode: 'co_create' as const, once: true } : this.released(old);
        return { ...this.save(id, next), outcome };
      }
      if (old.mode === 'autonomous') {
        const session = await this.current(id, old);
        old = this.project(old, [session]);
        if (old.mode === 'autonomous') {
          if (old.drainingTargetMode || (executor && executor !== old.coreExecutor)
            || (continueGoal !== undefined && old.continueGoal !== continueGoal)) {
            throw new HttpError(409, 'Switch to co-create before changing executor or continuation');
          }
          if (!once) return this.state(id, old);
          if (session.active_turn_id) throw new HttpError(409, 'Core turn busy');
          const turn = await this.core.submit(session, randomUUID());
          return this.save(id, { ...old, activeAutoTurnId: turn.turn_id, activeAutoPhase: turn.status });
        }
      }
      const execution = this.state(id, old);
      if (strategy === 'interrupt_and_cancel' && input.taskIds !== undefined) {
        const ids = input.taskIds;
        if (!Array.isArray(ids) || ids.some(v => typeof v !== 'string')) throw new HttpError(400, 'Invalid task selection');
        if (ids.length !== execution.activeCoCreateTasks.length || execution.activeCoCreateTasks.some(t => !ids.includes(t.taskId))) {
          throw new HttpError(409, 'Handoff tasks changed', { code: 'handoff_required', execution });
        }
      }
      if (execution.handoffRequired && (once || strategy === 'check')) {
        throw new HttpError(409, '请选择如何处理运行中和排队中的任务', { ok: false, code: 'handoff_required', execution });
      }
      if (old.leaseOwner === 'draining') throw new HttpError(409, 'Release the previous handoff first');
      const lease: Lease = { ...old, leaseOwner: 'draining', drainingTargetMode: 'autonomous', once,
        agent: agent ?? this.preferred(id), coreExecutor: executor ?? old.coreExecutor,
        continueGoal: !once && (continueGoal ?? true), interruptAndCancel: strategy === 'interrupt_and_cancel', operation: randomUUID() };
      this.save(id, lease);
      let receipt;
      try {
        if (lease.interruptAndCancel) {
          if (!this.dispatch) throw new HttpError(503, 'Dispatch unavailable');
          receipt = await this.dispatch.interruptAndCancel(execution.activeCoCreateTasks);
          if (receipt.failedTaskIds.length || this.active(id).length) throw new HttpError(409, 'Handoff incomplete');
        }
        if (this.active(id).length) return this.state(id);
        return { ...await this.start(id, lease), ...receipt };
      } catch (err) {
        // A lost acknowledgement may hide a live writer. Only a confirmed stop can release its fence.
        if (!this.leases.get(id)?.sessionId) this.save(id, old);
        if (receipt) throw new HttpError(409, 'Handoff incomplete', {
          ok: false, code: 'handoff_incomplete', execution: this.state(id), ...receipt });
        throw err;
      }
    });
  }

  private async current(id: string, lease: Lease, handoff = true) {
    const sessions = await this.core.sessions(id, lease.agent!);
    const current = sessions.find(s => s.session_id === lease.sessionId && s.goal_instance_id === lease.instance);
    if (!current || sessions.some(s => s !== current && (s.active_turn_id || s.continue_goal))) {
      throw new HttpError(409, 'Managed session changed', { code: 'managed_session_changed' });
    }
    if (handoff) await this.core.assertSoleWriter(current);
    return current;
  }

  private async start(id: string, lease: Lease) {
    const agent = lease.agent ?? (await this.core.status(id)).agents[0];
    if (!agent) throw new HttpError(409, 'Goal has no registered agent');
    const session = await this.core.resume(id, agent, lease.coreExecutor ?? undefined);
    const binding = this.bindings.latest(id)?.binding;
    if (binding?.goalInstanceId && binding.goalInstanceId !== session.goal_instance_id) {
      throw new HttpError(409, 'Goal instance changed');
    }
    const routes = session.continuation_reply_routes ?? (session.continuation_reply_route ? [session.continuation_reply_route] : lease.routes ?? []);
    const bound = { ...lease, agent, sessionId: session.session_id, instance: session.goal_instance_id, routes,
      coreExecutor: session.executor_endpoint_id ?? session.agent_id };
    this.save(id, bound);
    const current = await this.current(id, bound);
    if (lease.once && (current.active_turn_id || current.continue_goal)) throw new HttpError(409, 'Core is already active');
    if (lease.continueGoal !== !!current.continue_goal) await this.core.continuation(current, !!lease.continueGoal, routes);
    const turn = current.active_turn_id ? null : await this.core.submit(session, lease.operation!);
    return this.save(id, { ...bound, mode: 'autonomous', leaseOwner: 'core_turn', drainingTargetMode: null,
      activeAutoTurnId: turn?.turn_id ?? current.active_turn_id, activeAutoPhase: turn?.status ?? 'running' });
  }

  private async refresh(id: string) {
    if (this.changing.has(id) || !this.dispatch) return;
    try {
      await this.exclusive(id, async () => {
        const lease = this.leases.get(id)!;
        if (lease.leaseOwner === 'draining') {
          if (lease.sessionId) {
            // The daemon may have stopped after Core accepted the request but before the local acknowledgement.
            const session = await this.current(id, lease);
            if (session.active_turn_id && !!session.continue_goal === lease.continueGoal) {
              this.save(id, { ...lease, mode: 'autonomous', leaseOwner: 'core_turn', drainingTargetMode: null,
                activeAutoTurnId: session.active_turn_id, activeAutoPhase: session.status });
            }
            return;
          }
          if (lease.interruptAndCancel) return;
          if (!this.active(id).length) await this.start(id, lease);
          return;
        }
        if (!lease.sessionId || lease.mode !== 'autonomous') return;
        const session = await this.current(id, lease, lease.once === true);
        if (this.dispatch) this.observe(id, lease, session);
      });
    } catch { /* Keep the writer fenced while Core cannot confirm its state. */ }
  }

  private observe(id: string, lease: Lease, session: Row) {
    if (this.leases.get(id) !== lease) return;
    const next = this.project(lease, [session]);
    if (next.mode !== lease.mode || next.activeAutoTurnId !== lease.activeAutoTurnId
      || next.activeAutoPhase !== lease.activeAutoPhase || next.continueGoal !== lease.continueGoal) this.save(id, next);
  }

  async inline(id: string, manager: ThreadManager) {
    const before = this.leases.get(id);
    const { goal, attention, quotaRow, auto, sessions } = await this.core.inline(id, this.preferred(id));
    const execution = this.leases.get(id) === before && !this.changing.has(id)
      ? this.state(id, this.project(before ?? initial(), sessions)) : this.state(id);
    const co = this.tasks(id).map(task => {
      const turn = workbenchTurn(task, manager, this.dispatch!.taskTokens(task));
      if (turn.gate?.kind === 'task_plan' && execution.leaseOwner !== 'workbench' && !task.readonly
        && !this.independent(id, task.resolvedCwd || task.sourceCwd) && task.workspacePolicy !== 'new') {
        turn.gate.supportedActions = turn.gate.supportedActions.filter(action => action !== 'approve');
      }
      return turn;
    });
    return { ok: true, goalId: id, execution, ...mergeTurns(goal, attention, quotaRow, auto, co) };
  }

  async resolve(id: string, gateId: string, input: Row, manager: ThreadManager) {
    const { decision, note, answers } = input;
    const invalid = () => new HttpError(400, 'Unsupported gate decision');
    if (note !== undefined && typeof note !== 'string') throw invalid();
    const key = gateId.slice(gateId.indexOf(':') + 1);
    const stale = () => new HttpError(409, 'Gate is no longer pending', { code: 'gate_not_pending' });
    if (this.resolving.has(gateId)) throw stale();
    this.resolving.add(gateId);
    try {
      let outcome: 'approved' | 'rejected' | 'answered' | 'cancelled' | 'deferred' | 'applied';
      if (gateId.startsWith('action:')) {
        const { auto } = await this.core.inline(id, this.preferred(id));
        const gate = auto.find(t => t.gate?.gateId === gateId)?.gate;
        if (!gate) throw stale();
        if ((decision !== 'approve' && decision !== 'defer') || !gate.supportedActions.includes(decision)) throw invalid();
        outcome = await this.core.resolve(id, key, decision);
      } else {
        const task = this.tasks(id).find(t => workbenchGate(t, manager)?.gateId === gateId);
        const gate = task && workbenchGate(task, manager);
        if (!task || !gate || !this.dispatch) throw stale();
        if (!gate.supportedActions.includes(decision)) throw invalid();
        if (gate.kind === 'task_plan') {
          if (decision === 'approve') await this.dispatch.approvePlan(task.id);
          else this.dispatch.deferTask(task, note);
          outcome = decision === 'approve' ? 'approved' : 'deferred';
        } else if (gate.kind === 'tool_approval') {
          const approval = manager.listPendingApprovals().find(a => a.approvalId === key);
          const option = approval?.options.find(o => o.kind === (decision === 'approve' ? 'allow_once' : 'reject_once'));
          if (!option || !manager.resolveApproval(key, { optionId: option.optionId })) throw stale();
          outcome = decision === 'approve' ? 'approved' : 'rejected';
        } else {
          if (!manager.inputs.answer(key, decision === 'answer' ? { answers } : { cancelled: true }, true)) throw stale();
          outcome = decision === 'answer' ? 'answered' : 'cancelled';
        }
      }
      this.changed(id);
      return { ok: true, gateId, decision, outcome };
    } finally { this.resolving.delete(gateId); }
  }
}
