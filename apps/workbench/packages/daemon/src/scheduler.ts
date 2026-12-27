import type { PushService } from './push.js';
import { randomUUID } from 'node:crypto';
import { existsSync, statSync } from 'node:fs';
import { resolve } from 'node:path';
import type { AgentAdapter } from './adapters/types.js';
import { countCronFires, cronMatches, describeCron, hasCalendarDate, isValidTimezone, nextCron, parseCron, zonedParts, type CronFields } from './cron.js';
import type { StoredEvent } from './events.js';
import { HttpError } from './errors.js';
import { turnOutcome, type TurnEnd } from './lifecycle.js';
import type { ScheduleRecord, ScheduleRunRecord, Store, ThreadRecord } from './store.js';
import type { ThreadManager } from './threads.js';
import { isWithinWorkdirs } from './workdirs.js';

/** A schedule as the API returns it: the stored record plus what the page shows beside it. */
export interface ScheduleView extends Omit<ScheduleRecord, 'recoveryFrom' | 'pendingCatchUpId'> {
  /** The cron expression in words. Empty when uncommon: the page shows the raw expression. */
  description: string;
  /** When this runs next. Null when disabled, or when the expression never matches again. */
  nextRunAt: string | null;
  /** The newest run, whatever it was. Null until the first one. */
  lastRun: ScheduleRunRecord | null;
  /** A later attempt can be skipped while this turn is still running. */
  activeRun: ScheduleRunRecord | null;
  /** The effective limit at read time, independent of a manual pause. */
  reachedLimit: 'maxRuns' | 'endAt' | null;
  /** Why this schedule cannot run as-is: a broken expression, a gone agent, a gone thread. */
  problem: string | null;
}

/** How a fire ended, remembered briefly in case the turn finishes before its run row is written. */
interface RunOutcome {
  status: ScheduleRunRecord['status'];
  message: string | null;
}

/** A PATCH invalidates work already waiting on project access, thread setup or turn admission. */
interface ScheduleTick {
  edited: Set<string>;
  /** Only startup delivery is tied to the receipt selected by recovery. */
  catchUpId?: string;
}

function runOutcome(end: TurnEnd, quiet: boolean): RunOutcome {
  if (end.outcome === 'error' || end.outcome === 'interrupted') return { status: 'error', message: end.message || null };
  if (end.outcome === 'cancelled') return { status: 'skipped', message: '这一轮被打断' };
  return { status: quiet ? 'quiet' : 'done', message: null };
}

const TICK_MS = 30_000;
const FOLLOW_UP_BACKOFF_MS = [60_000, 5 * 60_000, 30 * 60_000, 60 * 60_000];
const AUTO_ARCHIVE_SWEEP_MS = 60 * 60_000;
/** How long a turn's ending is remembered without its run row, for the race at fire time. */
const REMEMBERED_TURNS = 128;
const MAX_PROMPT = 8000;
const MAX_NAME = 60;
const SCHEDULE_EXECUTION_FIELDS = [
  'agent', 'cwd', 'prompt', 'cron', 'mode', 'threadId', 'permissionMode',
  'enabled', 'timezone', 'catchUp', 'endAt', 'maxRuns',
] as const satisfies readonly (keyof ScheduleRecord)[];

const pad = (n: number) => String(n).padStart(2, '0');
/** The local date, which is what `{{date}}` in a prompt and the daemon's cron both speak. */
const localDate = (at: Date, tz?: string | null) => {
  const p = zonedParts(at, tz);
  return `${p.year}-${pad(p.month)}-${pad(p.date)}`;
};
/** Compact month-day prefix for auto-created thread titles so the date stays visible in narrow sidebars. */
const shortDate = (at: Date, tz?: string | null) => {
  const p = zonedParts(at, tz);
  return `${pad(p.month)}-${pad(p.date)}`;
};
/** Local minute identity: two fires in one minute are one fire, whatever the clock does between ticks. */
const minuteKey = (at: Date, tz?: string | null) => {
  const p = zonedParts(at, tz);
  return `${p.year}-${pad(p.month)}-${pad(p.date)}T${pad(p.hours)}:${pad(p.minutes)}`;
};

type ChangeListener = () => void;

function maxRunsReached(schedule: ScheduleRecord): boolean {
  return schedule.maxRuns != null && (schedule.runCount ?? 0) >= schedule.maxRuns;
}

function scheduleExpired(schedule: ScheduleRecord, now: Date): boolean {
  return schedule.endAt != null && now.getTime() >= Date.parse(schedule.endAt)
    || maxRunsReached(schedule);
}

function scheduleExecutionChanged(current: ScheduleRecord, next: ScheduleRecord): boolean {
  return SCHEDULE_EXECUTION_FIELDS.some(field => current[field] !== next[field]);
}

function scheduleConfig(s: ScheduleRecord, adapters: ReadonlyMap<string, AgentAdapter>) {
  let fields: CronFields | null = null;
  let problem: string | null = null;
  try {
    fields = parseCron(s.cron);
  } catch (err) {
    problem = err instanceof Error ? err.message : 'cron 表达式无效';
  }
  if (s.timezone && !isValidTimezone(s.timezone)) problem ??= '时区无效';
  if (!adapters.has(s.agent)) problem ??= 'agent 实例已不存在';
  return { fields, problem };
}

/** Housekeeping must recognize stale bindings even before the next tick disables them. */
export function keepsThreadActive(schedule: ScheduleRecord, now: Date, adapters: ReadonlyMap<string, AgentAdapter>): boolean {
  if (scheduleExpired(schedule, now)) return false;
  const { fields, problem } = scheduleConfig(schedule, adapters);
  return !problem && fields !== null && hasCalendarDate(fields);
}

/**
 * Runs recurring tasks: on each tick, every enabled schedule whose cron matches the minute gets
 * its prompt sent by its agent in its directory, as a thread like any other. Skips while a
 * previous run is still going, records what was missed while the daemon was down, and closes out
 * runs a restart cut short.
 */
export class Scheduler {
  private unsubscribe?: () => void;
  private following = false;
  private reviewing = false;
  private reviewFailure: { attempts: number; retryAt: number } | null = null;
  private readonly followUpFailures = new Map<string, { attempts: number; retryAt: number }>();
  private stopped = false;
  /** Thread to the quiet scheduled turn while it settles; null for reviews and todo follow-ups. */
  private readonly quietArchives = new Map<string, string | null>();
  private timer: ReturnType<typeof setInterval> | null = null;
  private lastAutoArchiveAt = 0;
  private lastAutoArchiveDays: number | null = null;
  private readonly listeners = new Set<ChangeListener>();
  /** Turn endings that arrived before (or without) a run row, keyed by turn id. */
  private readonly outcomes = new Map<string, RunOutcome>();
  /** Schedule ID → missed receipt owned by an in-flight start, or null if it owns none. */
  private readonly firing = new Map<string, string | null>();
  private readonly pendingTicks = new Set<ScheduleTick>();

  constructor(
    private readonly store: Store,
    private readonly manager: ThreadManager,
    private readonly adapters: Map<string, AgentAdapter>,
    private readonly push?: PushService,
  ) {}

  /** Page-change notifications, for the list stream. */
  subscribe(listener: ChangeListener): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  private changed(): void {
    for (const l of this.listeners) l();
  }

  /** Starts ticking and returns the first pass, including any catch-up admissions. */
  start(): Promise<void> {
    this.stopped = false;
    const now = new Date();
    const catchUp = this.recover(now);
    this.unsubscribe = this.manager.subscribe((ev) => this.onTurnEvent(ev));
    const firstTick = this.tickWithCurrentRoots(now, catchUp);
    this.timer = setInterval(() => void this.tick(), TICK_MS);
    return firstTick;
  }

  dispose(): void {
    this.stopped = true;
    this.unsubscribe?.();
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
  }

  /** A turn's ending settles its run: done, error, or skipped when it was stopped. */
  private onTurnEvent(ev: StoredEvent): void {
    if (this.manager.personal.review.onEvent(ev)) {
      if (ev.data.quiet === true) this.archiveQuiet(ev.threadId, null);
      return;
    }
    if (ev.type === 'thread.updated') {
      if (ev.data.schedulesChanged === true) this.changed();
      const scheduledTurnId = this.quietArchives.get(ev.threadId);
      if (scheduledTurnId !== undefined) this.archiveQuiet(ev.threadId, scheduledTurnId);
      void this.followUps();
    }
    const end = turnOutcome(ev);
    if (!end || !ev.turnId) return;
    const outcome = runOutcome(end, ev.data.quiet === true);
    const run = this.store.findScheduleRunByTurn(ev.turnId);
    if (run) {
      const paused = this.store.transaction(() => {
        this.store.updateScheduleRun(run.id, { status: outcome.status, finishedAt: new Date().toISOString(), ...(outcome.message ? { message: outcome.message } : {}) });
        return run.todoId ? this.store.finishTodoFollowUp(run.id) : false;
      });
      if (run.todoId) {
        this.manager.broadcastTodo();
        if (paused) {
          const recent = this.store.todoThreadIds(run.todoId).find(id => this.store.getThread(id));
          if (recent) this.manager.notice(recent, '连续 3 次跟进没有进展，已停止自动跟进');
        }
      }
      if (outcome.status === 'quiet' && run.threadId && run.newThread) {
        this.archiveQuiet(run.threadId, run.scheduleId ? ev.turnId : null);
      }
      this.changed();
      return;
    }
    // The turn finished before its run row was written; remembered for when the row appears.
    this.outcomes.set(ev.turnId, outcome);
    if (this.outcomes.size > REMEMBERED_TURNS) this.outcomes.delete(this.outcomes.keys().next().value as string);
  }

  private recover(now: Date): Map<string, string> {
    this.manager.personal.review.recover();
    this.manager.personal.proactive.recover();
    for (const run of this.store.runningScheduleRuns()) {
      // A turn can finish after dispose() unsubscribes. Repair only the receipt, without replaying live side effects.
      if (run.scheduleId && !run.todoId && run.threadId && run.turnId) {
        const ev = this.store.turnEndEvent(run.threadId, run.turnId);
        const end = ev && turnOutcome(ev);
        if (ev && end && !end.imported && !end.fromTerminal && end.outcome !== 'interrupted') {
          this.store.updateScheduleRun(run.id, { ...runOutcome(end, ev.data.quiet === true), finishedAt: ev.ts });
          continue;
        }
      }
      this.store.updateScheduleRun(run.id, { status: 'error', finishedAt: now.toISOString(), message: 'daemon 重启时被打断' });
    }
    const toCatchUp = new Map<string, string>();
    // The startup tick owns the current minute, even when we start partway through it.
    const currentMinute = new Date(Math.floor(now.getTime() / 60_000) * 60_000);
    for (const s of this.conversationSchedules()) {
      if (this.expired(s, now) || !s.enabled) continue;
      let fields: CronFields;
      try {
        fields = parseCron(s.cron);
      } catch {
        continue;
      }
      const missed = s.recoveryFrom ? countCronFires(fields, new Date(s.recoveryFrom), currentMinute, s.timezone) : 0;
      const receiptId = missed > 0 ? randomUUID() : null;
      // Coalesce further downtime into one outstanding delivery; never replay the receipt history.
      const pendingCatchUpId = s.catchUp ? s.pendingCatchUpId ?? receiptId : null;
      this.store.transaction(() => {
        this.store.updateSchedule(s.id, { recoveryFrom: now.toISOString(), pendingCatchUpId });
        if (!receiptId) return;
        this.store.insertScheduleRun({
          id: receiptId,
          scheduleId: s.id,
          status: 'missed',
          threadId: null,
          turnId: null,
          startedAt: now.toISOString(),
          finishedAt: now.toISOString(),
          message: `停机期间错过了 ${missed} 次运行`,
        });
      });
      if (pendingCatchUpId) toCatchUp.set(s.id, pendingCatchUpId);
    }
    return toCatchUp;
  }

  /** One pass of the clock. Awaiting fires is fine: a fire only starts a turn, it never waits for one. */
  async tick(now = new Date()): Promise<void> {
    return this.tickWithCurrentRoots(now);
  }

  private async tickWithCurrentRoots(now: Date, catchUp?: ReadonlyMap<string, string>): Promise<void> {
    const tick: ScheduleTick = { edited: new Set() };
    this.pendingTicks.add(tick);
    const run = async () => {
      if (!catchUp) return this.runTick(now, tick);
      if (this.stopped) return;
      const starts = Array.from(catchUp, ([id, catchUpId]) => this.fire(id, now, { ...tick, catchUpId }));
      await Promise.all([...starts, this.runTick(now, tick)]);
    };
    try {
      await (this.manager.dirs ? this.manager.dirs.withCurrentRoots(run) : run());
    } finally {
      this.pendingTicks.delete(tick);
    }
  }

  private async runTick(now: Date, tick: ScheduleTick): Promise<void> {
    for (const s of this.conversationSchedules()) {
      if (tick.edited.has(s.id)) continue;
      if (this.expired(s, now) || !s.enabled) continue;
      let fields: CronFields;
      try {
        fields = parseCron(s.cron);
      } catch {
        continue;
      }
      if (!cronMatches(fields, now, s.timezone)) continue;
      const key = minuteKey(now, s.timezone);
      if (s.lastFiredAt && minuteKey(new Date(s.lastFiredAt), s.timezone) === key) continue;
      await this.fire(s.id, now, tick);
    }
    await this.followUps();
    await this.reviews();
    await this.autoArchive(now);
    await this.wakeSnoozed(now);
    this.manager.briefs.tick(now, this.push);
    void this.manager.personal.prep.tick(now).catch(error => console.error('meeting prep failed:', error));
    await this.manager.personal.proactive.tick(now);
    this.sweep();
    this.changed();
  }

  private async autoArchive(now: Date): Promise<void> {
    const days = this.manager.generalSettings().autoArchiveDays;
    if (days === null) { this.lastAutoArchiveDays = null; return; }
    const due = this.lastAutoArchiveDays !== days || now.getTime() - this.lastAutoArchiveAt >= AUTO_ARCHIVE_SWEEP_MS;
    if (!due) return;
    this.lastAutoArchiveDays = days;
    this.lastAutoArchiveAt = now.getTime();
    await this.manager.autoArchiveOldThreads(now);
  }

  /** The threads whose snooze ran out come back: into the list's attention and onto the phone. */
  private async wakeSnoozed(now: Date): Promise<void> {
    for (const thread of await this.manager.wakeSnoozedThreads(now)) {
      this.push?.snoozeWake(thread.id, thread.snoozedUntil ?? '');
    }
  }

  /** Reviews own their schedule in hub settings, while their conversations remain ordinary threads. */
  async reviews(): Promise<void> {
    if (this.stopped || this.reviewing || this.reviewFailure && Date.now() < this.reviewFailure.retryAt) return;
    const review = this.manager.personal.review, expected = review.due();
    if (!expected) return;
    this.reviewing = true;
    let threadId: string | undefined;
    try {
      const settings = await this.manager.personal.resolvedSettings();
      const adapter = settings.agent ? this.adapters.get(settings.agent) : undefined;
      if (!adapter || !settings.agent) throw new HttpError(503, 'personal agent unavailable');
      const thread = await this.manager.createThread({ agent: settings.agent, cwd: settings.directory,
        title: `${shortDate(new Date())} 盘点`, permissionMode: adapter.capabilities.defaultPermissionMode,
        ...(settings.model ? { model: settings.model } : {}) });
      threadId = thread.id;
      await this.manager.startTurn(thread.id, { text: review.prompt(), scheduled: true, review: true }, undefined, false, undefined, turnId => {
        if (this.stopped) throw new HttpError(409, 'scheduler stopped');
        review.started(expected, thread.id, turnId);
      });
      this.reviewFailure = null;
    } catch (error) {
      if (threadId && this.store.getThread(threadId)?.status !== 'running' && !this.store.listEventsOfType(threadId, 'turn.started').length) await this.manager.deleteThread(threadId).catch(() => undefined);
      if (this.stopped || error instanceof HttpError && error.status === 409) return;
      const attempts = (this.reviewFailure?.attempts ?? 0) + 1;
      this.reviewFailure = { attempts, retryAt: Date.now() + FOLLOW_UP_BACKOFF_MS[Math.min(attempts - 1, FOLLOW_UP_BACKOFF_MS.length - 1)] };
      if (attempts === 1) {
        const recent = review.failureThread();
        if (recent) this.manager.notice(recent, '盘点没能启动：无法启动 agent，稍后自动重试');
        else console.warn('[review] unable to start agent; will retry');
      }
    } finally { this.reviewing = false; }
  }

  private archiveQuiet(threadId: string, scheduledTurnId: string | null) {
    const thread = this.store.getThread(threadId);
    if (thread?.status === 'running') { this.quietArchives.set(threadId, scheduledTurnId); return; }
    this.quietArchives.delete(threadId);
    // A notice sent during the turn is still something the person should see.
    if (!thread || thread.unread) return;
    void this.manager.updateThread(threadId, { archived: true }, scheduledTurnId ? { quietTurnId: scheduledTurnId } : undefined).catch(() => undefined);
  }

  /** Due one-shot follow-ups share turn execution and run history with recurring schedules. */
  async followUps(): Promise<void> {
    if (this.following || this.stopped) return;
    this.following = true;
    try {
      for (const todo of this.store.listTodos()) {
        if (this.stopped) return;
        if (todo.done || todo.proposed || todo.followUpPaused || !todo.followUpAt || Date.parse(todo.followUpAt) > Date.now()) continue;
        const failure = this.followUpFailures.get(todo.id);
        if (failure && Date.now() < failure.retryAt) continue;
        let threadId: string | undefined;
        let created = false;
        try {
          const linked = this.store.todoThreadIds(todo.id).map(id => this.store.getThread(id)).find(t => t && this.manager.personal.allowed(t.id));
          if (linked?.status === 'running') continue;
          threadId = linked && !linked.archivedAt ? linked.id : undefined;
          if (!threadId) {
            const settings = await this.manager.personal.resolvedSettings();
            const agent = settings.agent;
            if (!agent || !this.adapters.has(agent)) throw new HttpError(503, 'personal agent unavailable');
            const thread = await this.manager.createThread({ agent, cwd: settings.directory, title: todo.text,
              permissionMode: this.adapters.get(agent)?.capabilities.defaultPermissionMode,
              ...(settings.model ? { model: settings.model } : {}) });
            threadId = thread.id; created = true;
          }
          const note = this.store.todoNote(todo.id);
          const text = `由 LoopX 发起的事项跟进。\n事项：${todo.text}\nID：${todo.id}；状态：${todo.state}；归属：${todo.owner}\n${todo.waitingOn ? `等待：${todo.waitingOn}\n` : ''}接续说明（${note.updatedAt ?? '尚未写入'}）：\n${note.text}\n\n处理完更新说明；没有进展就设下次跟进时间并 loopx-context quiet。事项操作见 loopx-context todo --help。`;
          const runId = randomUUID();
          await this.manager.startTurn(threadId, { text, scheduled: true }, undefined, false, undefined, turnId => {
            if (this.stopped) throw new HttpError(409, 'scheduler stopped');
            this.store.checkTodoRev(todo.id, todo.rev);
            this.store.updateTodo(todo.id, { followUpAt: null }, todo.rev);
            this.store.linkTodoThread(todo.id, threadId!);
            this.store.insertScheduleRun({ id: runId, scheduleId: null, todoId: todo.id, newThread: created,
              status: 'running', threadId: threadId!, turnId, startedAt: new Date().toISOString(), finishedAt: null, message: null }, note.text);
          });
          this.followUpFailures.delete(todo.id);
          this.manager.broadcastTodo();
        } catch (e) {
          // Only discard threads that never began a turn; keep all actual conversation history.
          if (created && threadId && this.store.getThread(threadId)?.status !== 'running' &&
              this.store.listEventsOfType(threadId, 'turn.started').length === 0) {
            await this.manager.deleteThread(threadId).catch(() => undefined);
          }
          // Busy or concurrently edited items remain due; the next tick reads their fresh state.
          if (this.stopped || e instanceof HttpError && e.status === 409) continue;
          const attempts = (failure?.attempts ?? 0) + 1;
          this.followUpFailures.set(todo.id, { attempts, retryAt: Date.now() + FOLLOW_UP_BACKOFF_MS[Math.min(attempts - 1, FOLLOW_UP_BACKOFF_MS.length - 1)] });
          if (!failure) {
            const recent = this.store.todoThreadIds(todo.id).find(id => this.store.getThread(id));
            if (recent) this.manager.notice(recent, '跟进没能启动：无法启动 agent，稍后自动重试');
          }
          console.warn('[follow-up] could not start a due item; retry delayed');
        }
      }
    } finally { this.following = false; }
  }

  /** Closes out runs whose thread was deleted under them: no event will ever end those turns. */
  private sweep(): void {
    for (const run of this.store.runningScheduleRuns()) {
      if (run.threadId && !this.store.getThread(run.threadId)) {
        this.store.updateScheduleRun(run.id, { status: 'error', finishedAt: new Date().toISOString(), message: '对话已删除' });
      }
    }
  }

  /**
   * Sends the schedule's prompt: in its bound thread (`same`), or a fresh one (`new`). A previous
   * run still going means this one is skipped, not stacked — nothing piles up unattended.
   */
  private async fire(id: string, at: Date, tick?: ScheduleTick): Promise<{ status: 'running' | 'skipped' | 'error'; message?: string }> {
    const s = tick ? this.store.getSchedule(id) : this.schedule(id);
    if (!s) return { status: 'skipped', message: '定时任务已删除' };
    if (tick) {
      if (this.stopped || !s.enabled || tick.edited.has(id) || (tick.catchUpId && s.pendingCatchUpId !== tick.catchUpId)
        || (s.recoveryFrom && Date.parse(s.recoveryFrom) > at.getTime())) {
        return { status: 'skipped' };
      }
      // A busy tick spends the minute too. Preserve only the receipt the in-flight start already owns.
      const inFlight = this.firing.get(id);
      this.store.updateSchedule(id, { lastFiredAt: at.toISOString(), recoveryFrom: at.toISOString(),
        ...(s.pendingCatchUpId && inFlight !== undefined && inFlight !== s.pendingCatchUpId ? { pendingCatchUpId: null } : {}),
      });
    }
    if (this.firing.has(id)) return { status: 'skipped', message: '上一轮正在启动，这次跳过' };
    // A live cron tick can win while startup is still waiting for project access.
    this.firing.set(id, tick ? s.pendingCatchUpId ?? null : null);
    try {
      return await this.fireReady(s, at, tick);
    } finally {
      this.firing.delete(id);
    }
  }

  private async fireReady(s: ScheduleRecord, at: Date, tick?: ScheduleTick): Promise<{ status: 'running' | 'skipped' | 'error'; message?: string }> {
    if (this.targetsLoop(s)) {
      this.store.deleteSchedule(s.id);
      return { status: 'skipped', message: '定时消息只能发给普通对话，请选择其他对话' };
    }
    if (this.expired(s, at)) return { status: 'skipped', message: '定时任务已到期或达到运行次数' };
    const now = at.toISOString();
    const pendingId = tick ? s.pendingCatchUpId : null;
    const superseded = (current = this.store.getSchedule(s.id)) => !current || tick?.edited.has(s.id)
      || (pendingId && (this.stopped || current.pendingCatchUpId !== pendingId));
    const record = (status: 'skipped' | 'error', message: string, threadId: string | null = null): { status: 'skipped' | 'error'; message: string } => {
      if (superseded()) return { status: 'skipped', message: '定时任务已更新' };
      this.store.transaction(() => {
        if (pendingId) this.store.updateSchedule(s.id, { pendingCatchUpId: null });
        this.store.insertScheduleRun({ id: randomUUID(), scheduleId: s.id, status, threadId, turnId: null, startedAt: now, finishedAt: now, message });
      });
      return { status, message };
    };
    if (this.store.runningScheduleRun(s.id)) return record('skipped', '上一轮还没有结束，这次跳过');
    let threadId: string;
    let created = false;
    const bound = s.mode === 'same' && s.threadId ? this.store.getThread(s.threadId) : null;
    if (s.mode === 'same' && s.threadId && !bound) return record('error', '绑定的对话已删除', s.threadId);
    if (bound?.archivedAt) return record('error', '绑定的对话已归档，恢复它或换一个', bound.id);
    if (bound) {
      threadId = bound.id;
    } else {
      try {
        const thread = await this.manager.createThread({
          agent: s.agent,
          cwd: s.cwd,
          title: `${shortDate(at, s.timezone)} ${s.name}`,
          permissionMode: s.permissionMode,
          schedule: { id: s.id, name: s.name },
          beforePersist: () => {
            if (superseded()) throw new HttpError(409, 'schedule changed');
          },
        });
        threadId = thread.id;
        created = true;
      } catch (err) {
        return record('error', err instanceof Error ? err.message : String(err));
      }
    }
    // The first 'same' run can create a thread too, but it is meant for reuse.
    const newThread = s.mode === 'new';
    const text = s.prompt.replace(/\{\{date\}\}/g, localDate(at, s.timezone));
    try {
      const runId = randomUUID();
      const started = await this.manager.startTurn(threadId, { text, scheduled: true }, undefined, false, undefined, turnId => {
        // startTurn invokes this inside the same transaction as turn.started. A failed commit
        // rolls back both the reservation and run row; errors after a committed start still count.
        const current = this.schedule(s.id);
        this.checkTarget(current);
        if (superseded(current)) throw new HttpError(409, 'schedule changed');
        if (this.expired(current, new Date(Math.max(at.getTime(), Date.now())))) throw new HttpError(409, 'schedule expired');
        if (tick && (this.stopped || !current.enabled)) throw new HttpError(409, 'schedule disabled');
        if (this.store.runningScheduleRun(s.id)) throw new HttpError(409, 'schedule already running');
        const runCount = (current.runCount ?? 0) + 1;
        // Publish the first same-mode binding only with the committed turn. A binding
        // saved during setup belongs to the user and must survive a rejected start.
        this.store.updateSchedule(s.id, {
          runCount,
          ...(pendingId ? { pendingCatchUpId: null } : {}),
          ...(created && !newThread && current.mode === 'same' && !current.threadId ? { threadId } : {}),
          ...(current.maxRuns != null && runCount >= current.maxRuns ? { enabled: false } : {}),
        });
        this.store.insertScheduleRun({ id: runId, scheduleId: s.id, status: 'running', threadId, newThread,
          turnId, startedAt: now, finishedAt: null, message: null });
      });
      if (!('turnId' in started)) return record('skipped', '对话里已有一轮在运行', threadId);
      const outcome = this.outcomes.get(started.turnId);
      if (outcome) {
        this.outcomes.delete(started.turnId);
        if (outcome.status === 'quiet' && newThread) this.archiveQuiet(threadId, started.turnId);
        this.store.updateScheduleRun(runId, { status: outcome.status, finishedAt: new Date().toISOString(), ...(outcome.message ? { message: outcome.message } : {}) });
      }
      return { status: 'running' };
    } catch (err) {
      // Discard only setup that never committed a turn; actual conversation history survives.
      if (created && !this.store.listEventsOfType(threadId, 'turn.started').length) {
        await this.manager.deleteThread(threadId, { ifEmpty: 'unbound' }).catch(error => {
          if (!(error instanceof HttpError && (error.status === 404 || error.status === 409))) console.warn('schedule setup cleanup failed:', error);
        });
      }
      const current = this.store.getSchedule(s.id);
      if (!current) return { status: 'skipped', message: '定时任务已删除' };
      // A rejected start rolled back the callback's write. Persist the stop gate outside it.
      if (this.expired(current, new Date(Math.max(at.getTime(), Date.now())))) return { status: 'skipped', message: '定时任务已到期或达到运行次数' };
      if (err instanceof HttpError && err.status === 409) return record('skipped', '对话里已有一轮在运行', created ? null : threadId);
      return record('error', err instanceof Error ? err.message : String(err), created ? null : threadId);
    }
  }

  /** Fires now, whatever the clock says and whether the schedule is enabled. */
  async runNow(id: string): Promise<{ status: string; message?: string }> {
    const out = await this.fire(id, new Date());
    this.changed();
    return out;
  }

  list(): ScheduleView[] {
    const latest = this.store.latestScheduleRuns();
    const active = new Map<string, ScheduleRunRecord>();
    for (const run of this.store.runningScheduleRuns()) {
      // An unsettled row can outlive its turn. The manager's lookup is in memory.
      if (run.scheduleId && run.threadId && run.turnId && this.manager.isTurnRunning(run.threadId, run.turnId)) {
        active.set(run.scheduleId, run);
      }
    }
    return this.store.listSchedules().filter(s => !this.targetsLoop(s)).map((s) => {
      let { fields, problem } = scheduleConfig(s, this.adapters);
      if (s.mode === 'same' && s.threadId) {
        const bound = this.store.getThread(s.threadId);
        if (!bound) problem ??= '绑定的对话已删除';
        else if (bound.archivedAt) problem ??= '绑定的对话已归档';
      }
      const expired = this.expired(s, new Date());
      const next = fields && s.enabled && !expired ? nextCron(fields, new Date(), s.timezone) : null;
      const { recoveryFrom: _recoveryFrom, pendingCatchUpId: _pendingCatchUpId, ...record } = s;
      return {
        ...record,
        enabled: s.enabled && !expired,
        description: fields ? describeCron(fields) : '',
        nextRunAt: next && (s.endAt == null || next.getTime() < Date.parse(s.endAt)) ? next.toISOString() : null,
        lastRun: latest.get(s.id) ?? null,
        activeRun: active.get(s.id) ?? null,
        reachedLimit: expired ? (maxRunsReached(s) ? 'maxRuns' : 'endAt') : null,
        problem,
      };
    });
  }

  runs(id: string, limit = 20): ScheduleRunRecord[] {
    this.schedule(id);
    return this.store.listScheduleRuns(id, Math.min(Math.max(limit, 1), 100));
  }

  /** Validates a cron expression and says what it means: for the form's live preview. */
  preview(cronInput: unknown, tzInput?: unknown): { description: string; fires: string[] } {
    const fields = this.fields(cronInput);
    const tz = this.timezone(tzInput);
    const fires: string[] = [];
    let at = new Date();
    for (let i = 0; i < 3; i++) {
      const next = nextCron(fields, at, tz);
      if (!next) break;
      fires.push(next.toISOString());
      at = next;
    }
    return { description: describeCron(fields), fires };
  }

  private targetsLoop({ mode, threadId }: ScheduleRecord): boolean {
    return mode === 'same' && !!threadId && !!this.manager.loopx?.binding(threadId);
  }

  // A conversation can become a Loop after a schedule was saved. Retire those
  // definitions before catch-up and each clock pass, including disabled ones.
  private conversationSchedules(): ScheduleRecord[] {
    return this.store.listSchedules().filter(schedule => {
      if (!this.targetsLoop(schedule)) return true;
      this.store.deleteSchedule(schedule.id);
      return false;
    });
  }

  private checkTarget(schedule: ScheduleRecord): void {
    const { enabled, mode, threadId } = schedule;
    if (enabled && mode === 'same' && threadId) this.manager.requireSourceAvailable(threadId);
    if (this.targetsLoop(schedule)) throw new HttpError(409, '定时消息只能发给普通对话，请选择其他对话');
  }

  async create(input: Record<string, unknown>): Promise<ScheduleView> {
    this.rejectRunCount(input);
    const now = new Date().toISOString();
    const id = randomUUID();
    const fields = this.fields(input.cron);
    const agent = this.agent(input.agent);
    const prompt = this.prompt(input.prompt);
    const name = this.name(input.name, prompt);
    const timezone = this.timezone(input.timezone);
    const catchUp = input.catchUp === true;
    const enabled = input.enabled !== false;
    const mode = input.mode === 'same' ? 'same' : input.mode === 'new' ? 'new' : undefined;
    if (!mode) throw new HttpError(400, "mode must be 'new' or 'same'");
    const thread = this.boundThread(input.threadId, mode);
    const record: ScheduleRecord = {
      id,
      name,
      agent: thread ? thread.agent : agent,
      cwd: thread ? thread.cwd : this.cwd(input.cwd ?? this.manager.personal.settings().directory),
      prompt,
      cron: (input.cron as string).trim(),
      mode,
      threadId: thread?.id ?? null,
      permissionMode: this.permission(agent, input.permissionMode),
      enabled,
      timezone,
      catchUp,
      endAt: this.endAt(input.endAt),
      maxRuns: this.maxRuns(input.maxRuns),
      runCount: 0,
      lastFiredAt: null,
      recoveryFrom: enabled ? now : null,
      createdAt: now,
      updatedAt: now,
    };
    this.checkTarget(record);
    this.store.createSchedule(record);
    this.changed();
    return this.view(id);
  }

  async update(id: string, input: Record<string, unknown>): Promise<ScheduleView> {
    this.rejectRunCount(input);
    const current = this.schedule(id);
    const patch: Partial<ScheduleRecord> = {};
    if (input.name !== undefined || input.prompt !== undefined) {
      const prompt = input.prompt !== undefined ? this.prompt(input.prompt) : current.prompt;
      patch.prompt = prompt;
      patch.name = input.name !== undefined ? this.name(input.name, prompt) : current.name;
    }
    let agent = current.agent;
    if (input.agent !== undefined) agent = patch.agent = this.agent(input.agent);
    if (input.cwd !== undefined && input.threadId == null) patch.cwd = this.cwd(input.cwd);
    if (input.cron !== undefined) {
      this.fields(input.cron);
      patch.cron = (input.cron as string).trim();
    }
    if (input.timezone !== undefined) patch.timezone = this.timezone(input.timezone);
    if (input.catchUp !== undefined) patch.catchUp = input.catchUp === true;
    if (input.endAt !== undefined) patch.endAt = this.endAt(input.endAt);
    if (input.maxRuns !== undefined) patch.maxRuns = this.maxRuns(input.maxRuns);
    if (input.mode !== undefined) {
      if (input.mode !== 'new' && input.mode !== 'same') throw new HttpError(400, "mode must be 'new' or 'same'");
      patch.mode = input.mode;
      // Going fresh again lets go of the thread; the old one keeps its badge and history.
      if (input.mode === 'new') patch.threadId = null;
    }
    if (input.threadId !== undefined) {
      const thread = this.boundThread(input.threadId, input.mode !== undefined ? (input.mode as string) : current.mode);
      if (thread) {
        patch.threadId = thread.id;
        patch.agent = agent = thread.agent;
        patch.cwd = thread.cwd;
      } else if (input.threadId === null) {
        patch.threadId = null;
      }
    }
    if (input.permissionMode !== undefined) patch.permissionMode = this.permission(agent, input.permissionMode);
    if (input.enabled !== undefined) patch.enabled = input.enabled === true;
    const next = { ...current, ...patch };
    this.checkTarget(next);
    const now = new Date();
    const executionChanged = scheduleExecutionChanged(current, next);
    if (executionChanged) {
      patch.pendingCatchUpId = null;
      if (next.enabled) patch.recoveryFrom = now.toISOString();
    }
    this.store.updateSchedule(id, patch);
    // A pause and resume can share a timestamp. Invalidate pending ticks on effective edits
    // to execution settings, independently of display names and ordinary clock progress.
    if (executionChanged) {
      for (const tick of this.pendingTicks) tick.edited.add(id);
    }
    this.changed();
    return this.view(id);
  }

  remove(id: string): void {
    this.schedule(id);
    this.store.deleteSchedule(id);
    this.changed();
  }

  // ---------- validation, shared by create and update ----------

  private expired(schedule: ScheduleRecord, now: Date): boolean {
    const expired = scheduleExpired(schedule, now);
    if (expired && schedule.enabled) this.store.updateSchedule(schedule.id, { enabled: false });
    return expired;
  }

  private endAt(value: unknown): string | null {
    if (value === undefined || value === null) return null;
    if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/.test(value) || !Number.isFinite(Date.parse(value))) {
      throw new HttpError(400, 'endAt must be an ISO timestamp');
    }
    const date = value.slice(0, 10);
    if (new Date(`${date}T00:00:00Z`).toISOString().slice(0, 10) !== date) throw new HttpError(400, 'endAt must be an ISO timestamp');
    return new Date(value).toISOString();
  }

  private maxRuns(value: unknown): number | null {
    if (value === undefined || value === null) return null;
    if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 1) throw new HttpError(400, 'maxRuns must be a positive integer');
    return value;
  }

  private rejectRunCount(input: Record<string, unknown>): void {
    if (Object.hasOwn(input, 'runCount')) throw new HttpError(400, 'runCount is maintained by the server');
  }

  private schedule(id: string): ScheduleRecord {
    const s = this.store.getSchedule(id);
    if (!s) throw new HttpError(404, 'schedule not found');
    return s;
  }

  private view(id: string): ScheduleView {
    const s = this.list().find((x) => x.id === id);
    if (!s) throw new HttpError(500, 'schedule could not be read back');
    return s;
  }

  private fields(cronInput: unknown): CronFields {
    if (typeof cronInput !== 'string' || !cronInput.trim()) throw new HttpError(400, 'cron is required');
    try {
      return parseCron(cronInput);
    } catch (err) {
      throw new HttpError(400, err instanceof Error ? err.message : 'cron expression is invalid');
    }
  }

  private timezone(tzInput: unknown): string | null {
    if (tzInput === undefined || tzInput === null || tzInput === '') return null;
    if (typeof tzInput !== 'string') throw new HttpError(400, 'timezone must be a string');
    const trimmed = tzInput.trim();
    if (!trimmed) return null;
    if (!isValidTimezone(trimmed)) throw new HttpError(400, `invalid timezone: ${trimmed}`);
    return trimmed;
  }

  private agent(agentInput: unknown): string {
    if (typeof agentInput !== 'string' || !this.adapters.has(agentInput)) throw new HttpError(400, `unknown agent: ${String(agentInput)}`);
    return agentInput;
  }

  private prompt(promptInput: unknown): string {
    if (typeof promptInput !== 'string' || !promptInput.trim()) throw new HttpError(400, 'prompt is empty');
    if (promptInput.length > MAX_PROMPT) throw new HttpError(400, `prompt is longer than ${MAX_PROMPT} characters`);
    return promptInput;
  }

  private name(nameInput: unknown, prompt: string): string {
    const value = typeof nameInput === 'string' ? nameInput.trim() : '';
    const name = value || prompt.split('\n')[0].slice(0, 24);
    if (!name) throw new HttpError(400, 'a schedule needs a name or a prompt to take it from');
    if (name.length > MAX_NAME) throw new HttpError(400, `name is longer than ${MAX_NAME} characters`);
    return name;
  }

  private cwd(cwdInput: unknown): string {
    if (typeof cwdInput !== 'string' || !cwdInput.trim()) throw new HttpError(400, 'cwd is required');
    const cwd = resolve(cwdInput);
    if (!isWithinWorkdirs(cwd, this.manager.dirs.all())) throw new HttpError(400, 'cwd is not in the allowed workdirs');
    if (!existsSync(cwd) || !statSync(cwd).isDirectory()) throw new HttpError(400, 'cwd does not exist');
    return cwd;
  }

  /** A thread to continue in (`same` mode). Null when none was given; a string that names nothing is an error. */
  private boundThread(threadInput: unknown, mode: string): ThreadRecord | null {
    if (threadInput === undefined || threadInput === null || threadInput === '') return null;
    if (mode !== 'same') throw new HttpError(400, 'a thread can only be bound in "same" mode');
    if (typeof threadInput !== 'string') throw new HttpError(400, 'threadId must be a string');
    const thread = this.store.getThread(threadInput);
    if (!thread) throw new HttpError(404, 'thread not found');
    if (thread.archivedAt) throw new HttpError(400, 'that thread is archived');
    return thread;
  }

  private permission(agent: string, modeInput: unknown): string {
    const modes = this.adapters.get(agent)?.capabilities.permissionModes ?? [];
    if (modes.length === 0) return 'auto_edit';
    if (modeInput === undefined || modeInput === null || modeInput === '') {
      return this.adapters.get(agent)?.capabilities.defaultPermissionMode ?? 'auto_edit';
    }
    if (typeof modeInput !== 'string' || !modes.includes(modeInput as never)) {
      throw new HttpError(400, `permission mode must be one of: ${modes.join(', ')}`);
    }
    return modeInput;
  }
}
