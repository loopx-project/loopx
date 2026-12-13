import { randomUUID } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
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
  pause?: boolean;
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
        this.leases.set(id, lease);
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

  private active(id: string) {
    const work = this.tasks(id).filter(t => !t.readonly && (t.status === 'running' || t.status === 'queued_workspace')).map(summary);
    for (const pending of this.starting.get(id) ?? []) if (!work.some(t => t.taskId === pending.taskId)) work.push(pending);
    return work;
  }

  state(id: string): GoalExecutionModeState {
    const { mode, leaseOwner, drainingTargetMode, activeAutoTurnId, activeAutoPhase, coreExecutor, updatedAt } = this.leases.get(id) ?? initial();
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

  assertWritable(id?: string, readonly = false, queued = false) {
    if (!id || readonly) return;
    const lease = this.leases.get(id);
    if (lease?.mode === 'autonomous' || (!queued && lease?.drainingTargetMode === 'autonomous')) {
      throw new HttpError(409, '请先切回「协创」再派发可写任务', { ok: false, code: 'goal_owned_by_autonomous_turn', goalId: id });
    }
  }

  // Hold admission across directory discovery, thread creation and the asynchronous startTurn call.
  reserve(task?: StewardTaskRecord | null, queued = false) {
    const id = task?.returnRoute?.goalId;
    if (!id || !task || task.readonly) return;
    this.assertWritable(id, false, queued);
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

  async switch(id: string, input: Row, once = false, agent?: string) {
    const { mode = once ? 'autonomous' : undefined, strategy = 'check', executor, continueGoal } = input;
    if (!['co_create', 'autonomous'].includes(mode) || !['check', 'drain', 'pause_and_switch'].includes(strategy)
      || (executor !== undefined && (typeof executor !== 'string' || !/^[\w.-]{1,80}$/.test(executor)))
      || (continueGoal !== undefined && typeof continueGoal !== 'boolean')) throw new HttpError(400, 'Invalid execution mode');
    return this.exclusive(id, async () => {
      const old = this.leases.get(id) ?? initial();
      if (mode === 'co_create') {
        if (old.sessionId) {
          const session = await this.current(id, old);
          await this.core.stop(session);
        }
        return this.save(id, { ...initial(), agent: old.agent, coreExecutor: old.coreExecutor, routes: old.routes });
      }
      if (old.mode === 'autonomous') {
        if (!once) {
          if ((executor && executor !== old.coreExecutor) || (continueGoal !== undefined && old.continueGoal !== continueGoal)) {
            throw new HttpError(409, 'Switch to co-create before changing executor or continuation');
          }
          return this.state(id);
        }
        const session = await this.current(id, old);
        if (session.active_turn_id || (executor && executor !== old.coreExecutor)) throw new HttpError(409, 'Core turn busy or executor changed');
        const turn = await this.core.submit(session, randomUUID());
        return this.save(id, { ...old, activeAutoTurnId: turn.turn_id, activeAutoPhase: turn.status });
      }
      const execution = this.state(id);
      if (execution.handoffRequired && (once || strategy === 'check')) {
        throw new HttpError(409, '请等待派工排空或暂停任务后切自动', { ok: false, code: 'handoff_required', execution });
      }
      if (old.sessionId || (once && old.leaseOwner === 'draining')) throw new HttpError(409, 'Release the previous handoff first');
      const lease: Lease = { ...old, leaseOwner: 'draining', drainingTargetMode: 'autonomous', once,
        agent: agent ?? this.preferred(id), coreExecutor: executor ?? old.coreExecutor,
        continueGoal: !once && (continueGoal ?? true), pause: strategy === 'pause_and_switch', operation: randomUUID() };
      this.save(id, lease);
      try {
        if (strategy === 'pause_and_switch') await this.dispatch?.pauseGoalTasks(id);
        if (this.active(id).length) return this.state(id);
        return await this.start(id, lease);
      } catch (err) {
        // A lost acknowledgement may hide a live writer. Only a confirmed stop can release its fence.
        if (!this.leases.get(id)?.sessionId) this.save(id, old);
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
          if (lease.pause && this.active(id).length) await this.dispatch?.pauseGoalTasks(id);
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
    const activeAutoTurnId = session.active_turn_id ?? null;
    const activeAutoPhase = activeAutoTurnId ? session.status : null;
    if (lease.once && session.active_turn_id === null && !session.continue_goal) {
      this.save(id, { ...initial(), agent: lease.agent, routes: lease.routes, coreExecutor: lease.coreExecutor });
    } else if (lease.activeAutoTurnId !== activeAutoTurnId || lease.activeAutoPhase !== activeAutoPhase) {
      this.save(id, { ...lease, activeAutoTurnId, activeAutoPhase });
    }
  }

  async inline(id: string, manager: ThreadManager) {
    const before = this.leases.get(id);
    const { goal, attention, quotaRow, auto, sessions } = await this.core.inline(id, this.preferred(id));
    // Never let an old read undo a concurrent handoff.
    if (this.leases.get(id) === before && !this.changing.has(id) && before?.leaseOwner !== 'draining') {
      const live = sessions.find(s => s.active_turn_id || s.continue_goal);
      const current = before?.sessionId && sessions.find(s => s.session_id === before.sessionId && s.goal_instance_id === before.instance);
      if (live && !current) {
        this.save(id, { ...initial(), mode: 'autonomous', leaseOwner: 'core_turn', sessionId: live.session_id,
          agent: live.managed_agent_id, instance: live.goal_instance_id, coreExecutor: live.executor_endpoint_id ?? live.agent_id,
          activeAutoTurnId: live.active_turn_id, activeAutoPhase: live.active_turn_id ? live.status : null,
          routes: live.continuation_reply_routes, continueGoal: !!live.continue_goal });
      } else if (current && before && (!live || live === current)) this.observe(id, before, current);
    }
    const co = this.tasks(id).map(task => workbenchTurn(task, manager, this.dispatch!.taskTokens(task)));
    return { ok: true, goalId: id, execution: this.state(id), ...mergeTurns(goal, attention, quotaRow, auto, co) };
  }

  async resolve(id: string, gateId: string, input: Row, manager: ThreadManager) {
    const { decision, note } = input;
    if (!['approve', 'defer'].includes(decision) || (note !== undefined && typeof note !== 'string')) throw new HttpError(400, 'Invalid gate decision');
    const approve = decision === 'approve';
    const key = gateId.slice(gateId.indexOf(':') + 1);
    const stale = () => new HttpError(409, 'Gate is no longer pending', { code: 'gate_not_pending' });
    if (gateId.startsWith('action:')) {
      const { auto } = await this.core.inline(id, this.preferred(id));
      if (!auto.some(t => t.gate?.gateId === gateId)) throw stale();
      await this.core.resolve(id, key, approve);
    } else {
      const task = this.tasks(id).find(t => workbenchGate(t, manager)?.gateId === gateId);
      if (!task || !this.dispatch) throw stale();
      if (gateId.startsWith('task:')) {
        if (approve) await this.dispatch.approvePlan(task.id);
        else this.dispatch.deferTask(task, note);
      } else if (gateId.startsWith('approval:')) {
        const approval = manager.listPendingApprovals().find(a => a.approvalId === key);
        if (approve && task.readonly) this.assertWritable(id);
        const option = approval?.options.find(o => o.kind === (approve ? 'allow_once' : 'reject_once'));
        if (!option || !manager.resolveApproval(key, { optionId: option.optionId })) throw stale();
      } else {
        const pending = manager.inputs.listPending().find(i => i.inputId === key);
        const q = pending?.request.questions[0];
        if (!pending || !q || pending.request.questions.length !== 1) throw new HttpError(409, 'Answer in the original thread');
        const answer = pending.request.kind === 'plan' && q.options.length === 1 ? q.options[0].value : note;
        if (approve && !answer) throw new HttpError(400, 'A specific answer is required');
        if (!manager.inputs.answer(key, approve ? { answers: { [q.id]: [answer] } } : { cancelled: true }, true)) throw stale();
      }
    }
    this.changed(id);
    return { ok: true, gateId, decision };
  }
}
