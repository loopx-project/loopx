import { randomUUID } from 'node:crypto'
import { mkdirSync, mkdtempSync, realpathSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { delimiter, isAbsolute, join } from 'node:path'
import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest'
import { Context, Logger, LoggerService } from '@deepseek-ai/cordis'
import type { Agent } from '@deepseek-ai/dsh-agent'
import { SessionSeq } from '@deepseek-ai/dsh-session'
import type { SessionEvent, UserMessage } from '@deepseek-ai/dsh-session'
import type { FileRunner, LoopXCommand } from '../src/cli.ts'
import { LoopXCliError, resolveLoopXCommand, runFile } from '../src/cli.ts'
import {
  apply as applyDriver,
  LoopXContinuationDriver,
} from '../src/driver.ts'
import type { DriverClock } from '../src/driver.ts'
import {
  GoalBarCoordinator,
  goalBarCoordinator,
} from '../src/goalbar/events.ts'

const goalId = 'goal-fixture'
const agentId = 'agent-fixture'
const sessionId = 'session-fixture'

interface FakeAgent {
  readonly agent: Agent
  readonly cancelCalls: number
  readonly maintenanceCalls: number
  readonly nextTurn: UserMessage[]
  readonly nextStep: UserMessage[]
  appendEvent(event: SessionEvent): void
  replaceSession(headerId?: string, events?: SessionEvent[]): void
  setMaintenanceBusy(busy: boolean): void
  setStatus(status: 'idle' | 'running'): void
}

function userMessage(text: string): UserMessage {
  return {
    id: randomUUID() as UserMessage['id'],
    role: 'user',
    content: [{ type: 'text', text }],
    source: { kind: 'user' },
  }
}

function fakeAgent(id = sessionId, sessionCwd = '/fixture/project'): FakeAgent {
  const nextTurn: UserMessage[] = []
  const nextStep: UserMessage[] = []
  let status: 'idle' | 'running' = 'idle'
  let cancelCalls = 0
  let maintenanceCalls = 0
  let maintenanceBusy = false
  let idle = Promise.resolve()
  let releaseMaintenance: (() => void) | undefined
  const inbox = {
    nextTurn,
    nextStep,
    get hasPending() {
      return nextTurn.length > 0 || nextStep.length > 0
    },
    remove(id: UserMessage['id']) {
      for (const queue of [nextStep, nextTurn]) {
        const index = queue.findIndex(message => message.id === id)
        if (index >= 0) {
          queue.splice(index, 1)
          return true
        }
      }
      return false
    },
  }
  interface FixtureHeader {
    version: number
    id: string
    createdAt: number
    cwd: string
    seedLength: number
  }
  // The installed generation exposes one `snapshotEvents()` reader instead of
  // the retired `events` property, so the fixture owns the log and hands it out.
  let sessionEvents: SessionEvent[] = []
  const fixtureSession = (header: FixtureHeader) => ({
    id,
    header,
    snapshotEvents: () => sessionEvents,
    surface: { nodes: [] as never[] },
  })
  let session = fixtureSession({
    version: 0,
    id,
    createdAt: 1,
    cwd: sessionCwd,
    seedLength: 0,
  })
  const agent = {
    id,
    options: {},
    get session() { return session },
    inbox,
    ctx: {},
    get status() { return status },
    cancel() { cancelCalls += 1 },
    whenIdle: () => idle,
    runMaintenance: <T>(task: (signal: AbortSignal) => Promise<T>) => {
      maintenanceCalls += 1
      if (maintenanceBusy) throw new Error(`agent "${id}" already has active work`)
      return task(new AbortController().signal)
    },
    send(message: UserMessage, target: 'next-turn' | 'next-step') {
      (target === 'next-step' ? nextStep : nextTurn).push(message)
    },
    followup(message: UserMessage) { nextTurn.push(message) },
    steer(message: UserMessage) { nextStep.push(message) },
    inject(message: UserMessage) { nextStep.push(message) },
  } as unknown as Agent
  return {
    agent,
    get cancelCalls() { return cancelCalls },
    get maintenanceCalls() { return maintenanceCalls },
    nextTurn,
    nextStep,
    appendEvent(event) { sessionEvents.push(event) },
    replaceSession(headerId, events = [...sessionEvents]) {
      sessionEvents = events
      session = fixtureSession({
        ...session.header,
        ...(headerId === undefined ? {} : { id: headerId }),
      })
    },
    setMaintenanceBusy(busy) {
      maintenanceBusy = busy
      if (busy) idle = new Promise<void>(resolve => { releaseMaintenance = resolve })
      else releaseMaintenance?.()
    },
    setStatus(value) { status = value },
  }
}

function sessionEvent(
  type: string,
  data: unknown,
): SessionEvent {
  return { type, data } as unknown as SessionEvent
}

function turnEndEvent(
  seq: number,
  reason: 'completed' | 'max-tokens' = 'completed',
): SessionEvent<'turn/end'> {
  return {
    type: 'turn/end',
    seq: SessionSeq(seq),
    time: 1,
    data: {
      turn: 0,
      reason: { kind: reason },
    },
  }
}

interface AppliedDriverRuntime {
  emitSessionEvent(session: Agent['session'], event: SessionEvent): void
  announceAgent(event: 'agent/created' | 'agent/session-start'): void
  dispose(): Promise<void>
  /** Replay the cordis fiber-disposal sequence for one unload cause. */
  unloadFiber(mode: 'evict' | 'direct' | 'restart'): Promise<void>
}

function appliedDriverRuntime(
  liveAgent: Agent,
  initiallyObserved: boolean,
  options: { readonly withFiber?: boolean } = {},
): AppliedDriverRuntime {
  type Handler = (...args: unknown[]) => unknown
  const handlers = new Map<string, Handler[]>()
  let disposeEffect: (() => unknown) | undefined
  // Simulates the cordis plugin fiber owning this applied Driver. `evict`
  // mirrors dsh-hmr module replacement: the runtime leaves the registry
  // before the fiber disposal; `direct` mirrors fiber.dispose() from user
  // disable/uninstall or a host cascade, where the runtime is still
  // registered when cordis emits internal/plugin for the cleared uid.
  let runtimeRegistered = true
  const fiber = options.withFiber
    ? { uid: 7 as number | null, runtime: { callback: function dshLoopxPlugin() {} } }
    : undefined
  const ctx = {
    agents: {
      get: (id: string) => String(liveAgent.id) === String(id) ? liveAgent : undefined,
      list: () => initiallyObserved ? [liveAgent] : [],
      withoutInitiator: (operation: () => Promise<unknown>) => operation(),
    },
    logger: { warn() {} },
    ...(fiber === undefined ? {} : {
      fiber,
      registry: { has: (_plugin: unknown) => runtimeRegistered },
    }),
    on(event: string, handler: Handler) {
      const registered = handlers.get(event) ?? []
      registered.push(handler)
      handlers.set(event, registered)
    },
    effect(effect: () => Generator<unknown, void, unknown>) {
      const iterator = effect()
      const yielded = iterator.next().value
      if (typeof yielded === 'function') disposeEffect = yielded as () => unknown
    },
  } as unknown as Context
  applyDriver(ctx)
  return {
    announceAgent(event) {
      for (const handler of handlers.get(event) ?? []) {
        handler({ agent: liveAgent, source: 'resume' })
      }
    },
    emitSessionEvent(session, event) {
      for (const handler of handlers.get('session/event') ?? []) {
        handler(session, event)
      }
    },
    async dispose() {
      await disposeEffect?.()
    },
    async unloadFiber(mode) {
      if (fiber === undefined) throw new Error('appliedDriverRuntime was built without a fiber')
      if (mode === 'evict') runtimeRegistered = false
      if (mode !== 'restart') {
        // A disposal clears the fiber uid before the unload; a restart keeps
        // the uid and never emits internal/plugin.
        fiber.uid = null
        for (const handler of handlers.get('internal/plugin') ?? []) handler(fiber)
      }
      if (mode === 'direct') runtimeRegistered = false
      await disposeEffect?.()
    },
  }
}

function userSkillInvocationEvent(
  name = 'loopx',
  form = 'instructions',
): SessionEvent {
  return sessionEvent('user/message', {
    id: randomUUID(),
    role: 'user',
    content: [{ type: 'text', text: `Loaded ${name}.` }],
    source: { kind: 'skill-invocation', name, form },
  })
}

function modelSkillCallEvent(
  callId: string,
  rawArguments: string,
  name = 'skill',
): SessionEvent {
  return sessionEvent('tool/call', {
    turn: 0,
    step: 0,
    callId,
    name,
    arguments: rawArguments,
  })
}

function modelSkillResultEvent(
  callId: string,
  options: {
    readonly blockCallId?: string
    readonly eventError?: { name: string; code: string }
    readonly extraBlock?: boolean
    readonly isError?: boolean
  } = {},
): SessionEvent {
  const resultBlock = {
    type: 'tool-result',
    toolCallId: options.blockCallId ?? callId,
    content: [],
    isError: options.isError ?? false,
  }
  return sessionEvent('tool/result', {
    turn: 0,
    step: 0,
    message: {
      id: randomUUID(),
      role: 'user',
      content: options.extraBlock
        ? [resultBlock, { type: 'text', text: 'unexpected extra block' }]
        : [resultBlock],
      source: { kind: 'tool', callId },
    },
    ...(options.eventError === undefined ? {} : { error: options.eventError }),
  })
}

function observeActivated(
  driver: LoopXContinuationDriver,
  host: FakeAgent,
): void {
  host.appendEvent(userSkillInvocationEvent())
  driver.observeAgent(host.agent)
}

function publishEvent(
  driver: LoopXContinuationDriver,
  host: FakeAgent,
  event: SessionEvent,
): void {
  host.appendEvent(event)
  driver.onSessionEvent(host.agent, event)
}

interface RunnerFixture {
  readonly runner: FileRunner
  readonly calls: string[][]
  readonly quotaCalls: string[][]
  readonly heartbeatArgv: string[][]
  heartbeatCalls: number
}

// Relevant scheduler fields emitted by hint.ts for a generic_cli human gate.
function schedulerWaitHint() {
  return {
    schema_version: 'scheduler_hint_v0',
    source: 'quota.should-run',
    action: 'backoff_waiting_for_user',
    cadence_class: 'human_gate',
    unchanged_poll: {
      limits: { local_scheduler: 3, codex_cli_tui: 3, claude_code_loop: 3 },
      after_limits: {
        local_scheduler: 'stop_tick_loop',
        codex_cli_tui: 'update_goal_blocked_keep_loopx_active',
        claude_code_loop: 'stop_loop',
      },
      final_quota_replan_check_enabled: true,
      final_quota_replan_check_action: 'rerun_quota_should_run_once',
    },
    reset_policy: {
      reset_token: 'scheduler-token',
      host_state_key: 'scheduler_hint.reset_policy.reset_token',
    },
    cold_path_detail: {
      schema_version: 'scheduler_hint_detail_v0',
      source: 'quota.should-run',
      local_scheduler: {
        recommended_interval_minutes: 30,
        max_interval_minutes: 120,
        unchanged_poll_backoff_multiplier: 2,
        example_progression_minutes: [30, 60, 120],
        unchanged_poll_limit: 3,
        after_limit: 'stop_tick_loop',
        no_spend_for_cadence_change: true,
      },
    },
  }
}

function schedulerClock() {
  const timers: Array<{ callback: () => void; delay: number }> = []
  return {
    timers,
    setTimeout(callback: () => void, delay: number) {
      const timer = { callback, delay }
      timers.push(timer)
      return timer
    },
    clearTimeout() {},
  }
}

function runnerFixture(options: {
  readonly quotaExitFailures?: number
  readonly heartbeatExitFailures?: number
  readonly shouldRun?: boolean | (() => boolean)
  readonly waitMinutes?: number
  readonly schedulerMode?: 'poll' | 'stop' | 'missing'
  readonly unchangedPollLimit?: number
  readonly schedulerHint?: () => Record<string, unknown>
  readonly quotaAgentId?: string
  readonly quotaTurnInstanceId?: string
  readonly heartbeatTurnInstanceId?: string
  readonly heartbeatTaskBody?: string
  readonly rewardMemoryGuidance?: string
  readonly recovery?: () => Record<string, unknown>
  readonly typedQuotaFailure?: boolean
  readonly bindingStatus?: 'bound' | 'missing' | (() => 'bound' | 'missing')
} = {}): RunnerFixture {
  const calls: string[][] = []
  const quotaCalls: string[][] = []
  const heartbeatArgv: string[][] = []
  let quotaExitFailures = options.quotaExitFailures ?? 0
  let heartbeatExitFailures = options.heartbeatExitFailures ?? 0
  const fixture: RunnerFixture = {
    calls,
    quotaCalls,
    heartbeatArgv,
    heartbeatCalls: 0,
    runner: async (_file, args) => {
      calls.push([...args])
      if (args.at(-1) === '--version') {
        return { exitCode: 0, stdout: 'loopx 2.4.0\n', stderr: '' }
      }
      if (args.includes('resolve-agent-thread')) {
        const threadIdIndex = args.indexOf('--thread-id')
        const threadId = args[threadIdIndex + 1]
        const bindingStatus = typeof options.bindingStatus === 'function'
          ? options.bindingStatus()
          : options.bindingStatus ?? 'bound'
        if (bindingStatus === 'missing') {
          return {
            exitCode: 0,
            stdout: JSON.stringify({
              ok: true,
              schema_version: 'loopx_thread_agent_binding_resolution_v0',
              host_surface: 'deepseek-harness-native',
              thread_id: threadId,
              status: 'unbound',
              matches: [],
            }),
            stderr: '',
          }
        }
        return {
          exitCode: 0,
          stdout: JSON.stringify({
            ok: true,
            schema_version: 'loopx_thread_agent_binding_resolution_v0',
            host_surface: 'deepseek-harness-native',
            thread_id: threadId,
            status: 'bound',
            goal_id: goalId,
            agent_id: agentId,
            matches: [{ goal_id: goalId, agent_id: agentId }],
          }),
          stderr: '',
        }
      }
      if (args.includes('should-run')) {
        quotaCalls.push([...args])
        if (quotaExitFailures > 0) {
          quotaExitFailures -= 1
          return { exitCode: 1, stdout: '', stderr: 'transient diagnostic' }
        }
        const shouldRun = typeof options.shouldRun === 'function'
          ? options.shouldRun()
          : options.shouldRun ?? true
        const turnInstanceId = options.quotaTurnInstanceId
          ?? args[args.indexOf('--turn-instance-id') + 1]
        const schedulerHint = options.schedulerHint?.() ?? (shouldRun
          ? { action: 'run_now' }
          : options.schedulerMode === 'stop'
            ? {
                action: 'stop_until_explicit_resume',
                unchanged_poll: { local_scheduler: 'stop' },
              }
            : options.schedulerMode === 'missing'
              ? { action: 'wait' }
              : {
                  schema_version: 'scheduler_hint_v0',
                  action: 'backoff_until_state_change',
                  reset_policy: { reset_token: 'scheduler-token' },
                  unchanged_poll: {
                    limits: { local_scheduler: options.unchangedPollLimit ?? null },
                  },
                  cold_path_detail: {
                    schema_version: 'scheduler_hint_detail_v0',
                    local_scheduler: {
                      recommended_interval_minutes: options.waitMinutes ?? 5,
                    },
                  },
                })
        return {
          exitCode: shouldRun && !options.typedQuotaFailure ? 0 : 1,
          stdout: JSON.stringify({
            ok: options.typedQuotaFailure ? false : true,
            mode: 'should-run',
            goal_id: goalId,
            should_run: shouldRun,
            agent_identity: {
              agent_id: options.quotaAgentId ?? agentId,
              registered: true,
            },
            ...(shouldRun ? {
              heartbeat_receipt: {
                schema_version: 'heartbeat_quota_receipt_v0',
                turn_instance_id: turnInstanceId,
                status: 'committed',
              },
            } : {}),
            scheduler_hint: schedulerHint,
            ...(options.recovery === undefined ? {} : {
              unsettled_host_turn_recovery: options.recovery(),
            }),
            ...(options.rewardMemoryGuidance === undefined ? {} : {
              reward_memory_recall: {
                schema_version: 'agent_turn_recall_v0',
                status: 'applied',
                context: {
                  schema_version: 'agent_turn_recall_context_v0',
                  guidance: [{
                    candidate_ref: 'candidate:reviewed',
                    target_class: 'soft_preference',
                    content_summary: options.rewardMemoryGuidance,
                  }],
                },
              },
            }),
          }),
          stderr: '',
        }
      }
      if (args.includes('heartbeat-prompt')) {
        fixture.heartbeatCalls += 1
        heartbeatArgv.push([...args])
        if (heartbeatExitFailures > 0) {
          heartbeatExitFailures -= 1
          return { exitCode: 1, stdout: '', stderr: 'transient diagnostic' }
        }
        const turnInstanceId = options.heartbeatTurnInstanceId
          ?? args[args.indexOf('--turn-instance-id') + 1]
        return {
          exitCode: 0,
          stdout: JSON.stringify({
            ok: true,
            schema_version: 'heartbeat_agent_input_v1',
            goal_id: goalId,
            agent_id: agentId,
            turn_instance_id: turnInstanceId,
            task_body: options.heartbeatTaskBody
              ?? `LOOPX_TURN=${turnInstanceId}\nContinue through the authoritative LoopX workflow.`,
          }),
          stderr: '',
        }
      }
      throw new Error(`unexpected argv: ${args.join(' ')}`)
    },
  }
  return fixture
}

async function waitFor(predicate: () => boolean): Promise<void> {
  for (let attempt = 0; attempt < 100; attempt += 1) {
    if (predicate()) return
    await new Promise<void>(resolve => setTimeout(resolve, 0))
  }
  throw new Error('condition was not reached')
}

function makeDriver(fixture: RunnerFixture): LoopXContinuationDriver {
  return new LoopXContinuationDriver({
    runner: fixture.runner,
    isLiveAgent: () => true,
    makeTurnInstanceId: () => 'turn-stable',
    retryDelaysMs: [0, 0],
  })
}

let isolatedDshHome: string | undefined

beforeAll(() => {
  isolatedDshHome = mkdtempSync(join(tmpdir(), 'dsh-driver-spec-home-'))
  vi.stubEnv('DSH_HOME', isolatedDshHome)
})

afterAll(() => {
  vi.unstubAllEnvs()
  if (isolatedDshHome !== undefined) {
    rmSync(isolatedDshHome, { recursive: true, force: true })
  }
})

describe('driver diagnostic records', () => {
  it.each(['before', 'downstream'])('preserves user input with a throwing Cordis exporter in the %s batch', async phase => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const service = new LoggerService(new Context())
    const exporter = { export: vi.fn(() => { throw new Error('exporter unavailable') }) }
    const removeExporter = service.exporter(exporter)
    const logger = new Logger({ name: 'fixture', level: 2 }, service)
    const driver = new LoopXContinuationDriver({
      isLiveAgent: () => true, runner: fixture.runner,
      warn: message => { logger.warn(message) },
    })
    try {
      observeActivated(driver, host)
      await waitFor(() => host.nextTurn.length === 1)
      const submitted = host.nextTurn.shift()!
      const other = userMessage('pending user input')
      const next = vi.fn(async () => ({ kind: 'enter' as const, messages: [submitted, other] }))
      host.setStatus('running')
      driver.onInboxClaimed(host.agent, submitted)
      await expect(driver.onPreStep(host.agent, phase === 'before' ? [submitted, other] : [submitted],
        new AbortController().signal, next,
      )).resolves.toEqual(phase === 'before'
        ? { kind: 'reject' }
        : { kind: 'enter', messages: [other] })
      expect(exporter.export).toHaveBeenCalledOnce()
      expect(host.nextStep).toEqual(phase === 'before' ? [other] : [])
      expect(next).toHaveBeenCalledTimes(phase === 'before' ? 0 : 1)
      await expect(driver.onPreStep(host.agent, [submitted], new AbortController().signal, next))
        .resolves.toEqual({ kind: 'reject' })
      expect(host.nextStep).toEqual(phase === 'before' ? [other] : [])
      expect(host.cancelCalls).toBe(0)
    } finally {
      removeExporter()
      await driver.dispose()
    }
  })

  it('records the maintenance signal independently of the Driver controller', async () => {
    const host = fakeAgent()
    const maintenance = new AbortController()
    const warnings: string[] = []
    vi.spyOn(host.agent, 'runMaintenance').mockImplementation(task => task(maintenance.signal))
    const driver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      resolveCommand: async () => {
        maintenance.abort()
        throw new LoopXCliError('missing', 'PRIVATE output', false)
      },
      warn: message => warnings.push(message),
    })
    try {
      observeActivated(driver, host)
      await waitFor(() => warnings.length > 0)
      expect(warnings[0]).toContain('stage=resolve-command kind=missing')
      expect(warnings[0]).toContain('signal_aborted=true')
    } finally { await driver.dispose() }
  })

  it.each([
    ['resolve-command', '--version'], ['resolve-binding', 'resolve-agent-thread'],
    ['quota', 'should-run'], ['heartbeat', 'heartbeat-prompt'],
  ])('identifies %s failures without publishing command output', async (stage, arg) => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const warnings: string[] = []
    const driver = new LoopXContinuationDriver({
      isLiveAgent: () => true, retryDelaysMs: [0, 0],
      runner: async (file, args, options) => {
        if (args.includes(arg)) throw new LoopXCliError('missing', 'PRIVATE command output', false, undefined, { osCode: 'ENOENT' })
        return fixture.runner(file, args, options)
      },
      warn: message => warnings.push(message),
    })
    try {
      observeActivated(driver, host)
      await waitFor(() => warnings.length > 0)
      expect(warnings).toHaveLength(1)
      expect(warnings[0]).toContain(`admission_failed stage=${stage} kind=missing`)
      expect(warnings[0]).toMatch(/code=ENOENT .*candidate=(path-loopx|python-module) cwd_exists=(true|false).* elapsed_ms=\d+$/u)
      expect(warnings.join('')).not.toContain('PRIVATE')
      expect(host.nextTurn).toHaveLength(0)
    } finally { await driver.dispose() }
  })

  it('distinguishes a typed maintenance-slot failure', async () => {
    const host = fakeAgent()
    const warnings: string[] = []
    vi.spyOn(host.agent, 'runMaintenance').mockImplementation(() => { throw new LoopXCliError('transport', 'PRIVATE', true) })
    const driver = new LoopXContinuationDriver({ isLiveAgent: () => true, warn: message => warnings.push(message) })
    try {
      observeActivated(driver, host)
      await waitFor(() => warnings.length > 0)
      expect(warnings[0]).toContain('stage=maintenance-slot kind=transport')
      expect(warnings.join('')).not.toContain('PRIVATE')
    } finally { await driver.dispose() }
  })

  it.each(['before', 'downstream'])('records only competing source kinds in the %s batch', async phase => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const warnings: string[] = []
    const driver = new LoopXContinuationDriver({
      isLiveAgent: () => true, runner: fixture.runner, retryDelaysMs: [0, 0],
      warn: message => warnings.push(message),
    })
    try {
      observeActivated(driver, host)
      await waitFor(() => host.nextTurn.length === 1)
      const submitted = host.nextTurn.shift()!
      const other = userMessage('PRIVATE message text')
      host.setStatus('running')
      driver.onInboxClaimed(host.agent, submitted)
      expect(await driver.onPreStep(host.agent, phase === 'before' ? [submitted, other] : [submitted],
        new AbortController().signal, async () => ({ kind: 'enter', messages: [submitted, other] }),
      )).toEqual(phase === 'before'
        ? { kind: 'reject' }
        : { kind: 'enter', messages: [other] })
      expect(warnings[0]).toContain(`reason=${phase === 'before' ? 'competing-messages' : 'downstream-batch'} other_kinds=user`)
      expect(warnings.join('')).not.toContain('PRIVATE')
    } finally { await driver.dispose() }
  })
})

describe('pre-step authority diagnostics', () => {
  it.each(['human input', 'verified Start'])(
    'retains a typed admission failure across Driver replacement until %s', async recovery => {
      const fixture = runnerFixture()
      const denied = runnerFixture({ typedQuotaFailure: true })
      const host = fakeAgent()
      const capture = { agent: host.agent, session: host.agent.session }
      const failed = { state: 'failed', category: 'admission_rejected' }
      const onAdmissionChange = vi.fn()
      let reject = false
      const createDriver = () => new LoopXContinuationDriver({ isLiveAgent: () => true,
        retryDelaysMs: [0, 0], onAdmissionChange,
        runner: (file, args, options) => (reject ? denied : fixture).runner(file, args, options),
      })
      let driver = createDriver()
      try {
        observeActivated(driver, host)
        await waitFor(() => host.nextTurn.length === 1)
        const queued = host.nextTurn.shift()!
        host.setStatus('running')
        driver.onInboxClaimed(host.agent, queued)
        reject = true
        const next = vi.fn(async () => ({ kind: 'enter' as const, messages: [queued] }))
        expect(await driver.onPreStep(host.agent, [queued], new AbortController().signal, next))
          .toEqual({ kind: 'reject' })
        expect(next).not.toHaveBeenCalled()
        expect(driver.readContinuationAdmission(capture)).toEqual(failed)
        await driver.dispose('replacement')

        driver = createDriver()
        host.setStatus('idle')
        driver.observeAgent(host.agent)
        driver.onAgentStatus(host.agent, 'idle')
        await new Promise(resolve => setTimeout(resolve, 0))
        expect(denied.quotaCalls).toHaveLength(1)
        expect(host.nextTurn).toEqual([])
        expect(driver.readContinuationAdmission(capture)).toEqual(failed)

        reject = false
        onAdmissionChange.mockClear()
        if (recovery === 'human input') {
          driver.onInboxInserted(host.agent, userMessage('Resume'))
          expect(driver.readContinuationAdmission(capture)).toEqual({ state: 'clear' })
          driver.onAgentStatus(host.agent, 'idle')
          await waitFor(() => host.nextTurn.length === 1)
        } else {
          await expect(driver.evaluateActivatedSession(capture)).resolves.toEqual({ kind: 'applied' })
          expect(host.nextTurn).toHaveLength(1)
        }
        expect(driver.readContinuationAdmission(capture)).toEqual({ state: 'clear' })
        expect(onAdmissionChange).toHaveBeenCalledExactlyOnceWith(capture.session)
      } finally { await driver.dispose() }
    },
  )

  it('surfaces a typed quota rejection at pre-step and waits for explicit Start', async () => {
    const fixture = runnerFixture()
    const denied = runnerFixture({ typedQuotaFailure: true })
    const host = fakeAgent()
    const capture = { agent: host.agent, session: host.agent.session }
    const onAdmissionChange = vi.fn()
    let reject = false
    const driver = new LoopXContinuationDriver({
      isLiveAgent: () => true, retryDelaysMs: [0, 0], onAdmissionChange,
      runner: (file, args, options) => (reject ? denied : fixture).runner(file, args, options),
    })
    try {
      observeActivated(driver, host)
      await waitFor(() => host.nextTurn.length === 1)
      const submitted = host.nextTurn.shift()!
      host.setStatus('running')
      driver.onInboxClaimed(host.agent, submitted)
      reject = true
      const next = vi.fn(async () => ({ kind: 'enter' as const, messages: [submitted] }))
      await expect(driver.onPreStep(host.agent, [submitted], new AbortController().signal, next))
        .resolves.toEqual({ kind: 'reject' })
      expect(next).not.toHaveBeenCalled()
      expect(driver.readContinuationAdmission(capture)).toEqual({ state: 'failed', category: 'admission_rejected' })
      expect(onAdmissionChange).toHaveBeenCalledWith(capture.session)
      host.setStatus('idle')
      driver.onAgentStatus(host.agent, 'idle')
      await new Promise(resolve => setTimeout(resolve, 0))
      expect(denied.quotaCalls).toHaveLength(1)
      reject = false
      await expect(driver.evaluateActivatedSession(capture)).resolves.toEqual({ kind: 'applied' })
      expect(host.nextTurn).toHaveLength(1)
      expect(driver.readContinuationAdmission(capture)).toEqual({ state: 'clear' })
    } finally { await driver.dispose() }
  })

  it.each(['admission', 'pre-step'])(
    'retries on the next idle after a recoverable receipt write failure at %s', async phase => {
      const fixture = runnerFixture()
      const host = fakeAgent()
      const capture = { agent: host.agent, session: host.agent.session }
      let failing = phase === 'admission'
      // Core's own projection when it cannot persist this Turn's heartbeat receipt.
      const writeFailed = (args: readonly string[]) => ({ exitCode: 1, stderr: '', stdout: JSON.stringify({
        ok: false, mode: 'should-run', goal_id: goalId, decision: 'skip', should_run: false,
        effective_action: 'heartbeat_receipt_write_failed', state: 'blocked_health',
        agent_identity: { agent_id: agentId, registered: true },
        heartbeat_receipt: { schema_version: 'heartbeat_quota_receipt_v0', status: 'write_failed',
          turn_instance_id: args[args.indexOf('--turn-instance-id') + 1], stall_observation: 'not_evaluated' },
      }) })
      const driver = new LoopXContinuationDriver({ isLiveAgent: () => true, retryDelaysMs: [0, 0],
        runner: async (file, args, options) => failing && args.includes('should-run')
          ? writeFailed(args) : fixture.runner(file, args, options) })
      try {
        observeActivated(driver, host)
        if (phase === 'pre-step') {
          await waitFor(() => host.nextTurn.length === 1)
          const queued = host.nextTurn.shift()!
          host.setStatus('running')
          driver.onInboxClaimed(host.agent, queued)
          failing = true
          const next = vi.fn(async () => ({ kind: 'enter' as const, messages: [queued] }))
          expect(await driver.onPreStep(host.agent, [queued], new AbortController().signal, next))
            .toEqual({ kind: 'reject' })
          expect(next).not.toHaveBeenCalled()
        }
        await waitFor(() => driver.readContinuationAdmission(capture).state === 'failed')
        failing = false
        host.setStatus('idle')
        driver.onAgentStatus(host.agent, 'idle')
        await waitFor(() => host.nextTurn.length === 1)
        expect(driver.readContinuationAdmission(capture)).toEqual({ state: 'clear' })
      } finally { await driver.dispose() }
    },
  )

  it('holds a genuine typed quota rejection at admission until explicit Start', async () => {
    const fixture = runnerFixture()
    const denied = runnerFixture({ typedQuotaFailure: true })
    const host = fakeAgent()
    const capture = { agent: host.agent, session: host.agent.session }
    let reject = true
    const driver = new LoopXContinuationDriver({ isLiveAgent: () => true, retryDelaysMs: [0, 0],
      runner: (file, args, options) => (reject ? denied : fixture).runner(file, args, options) })
    try {
      observeActivated(driver, host)
      await waitFor(() => driver.readContinuationAdmission(capture).state === 'failed')
      reject = false
      driver.onAgentStatus(host.agent, 'idle')
      await new Promise(resolve => setTimeout(resolve, 0))
      expect(fixture.quotaCalls).toHaveLength(0)
      expect(host.nextTurn).toEqual([])
      await expect(driver.evaluateActivatedSession(capture)).resolves.toEqual({ kind: 'applied' })
      expect(host.nextTurn).toHaveLength(1)
    } finally { await driver.dispose() }
  })

  it('records a failed recheck before rejecting its continuation', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const warnings: string[] = []
    let failRecheck = false
    const driver = new LoopXContinuationDriver({
      isLiveAgent: () => true, retryDelaysMs: [0, 0],
      runner: (file, args, options) => {
        if (failRecheck) throw new LoopXCliError('missing', 'PRIVATE path', false, undefined, { osCode: 'ENOENT' })
        return fixture.runner(file, args, options)
      },
      warn: message => warnings.push(message),
    })
    try {
      observeActivated(driver, host)
      await waitFor(() => host.nextTurn.length === 1)
      const submitted = host.nextTurn.shift()!
      host.setStatus('running')
      driver.onInboxClaimed(host.agent, submitted)
      failRecheck = true
      expect(await driver.onPreStep(host.agent, [submitted], new AbortController().signal,
        async () => ({ kind: 'enter', messages: [submitted] }),
      )).toEqual({ kind: 'reject' })
      expect(warnings[0]).toContain('admission_failed stage=pre-step-recheck kind=missing')
      expect(warnings[1]).toContain('reason=authority-before-next other_kinds=none')
      expect(warnings.join('')).not.toContain('PRIVATE')
    } finally { await driver.dispose() }
  })
})

describe('same-session LoopX driver', () => {
  it.each(['runtime-context', 'malformed-driver', 'admitted-driver'] as const)(
    'does not infer recovery from an unrelated completed %s Turn on reopen', async kind => {
      const fixture = runnerFixture()
      const host = fakeAgent()
      host.appendEvent(userSkillInvocationEvent())
      host.appendEvent(sessionEvent('turn/end', { turn: 0, reason: { kind: 'max-tokens' } }))
      host.appendEvent(sessionEvent('turn/start', { turn: 1 }))
      host.appendEvent(sessionEvent('user/message', {
        ...userMessage('completed background input'), source: kind === 'runtime-context'
          ? { kind }
          : kind === 'malformed-driver'
            ? { kind: 'loopx-continuation' }
            : { kind: 'loopx-continuation', schemaVersion: 'loopx_dsh_continuation_v0',
                goalId, agentId, turnInstanceId: 'completed-recovery-turn' },
      } as unknown as UserMessage))
      host.appendEvent(sessionEvent('turn/end', { turn: 1, reason: { kind: 'completed' } }))
      const driver = makeDriver(fixture)
      try {
        driver.observeAgent(host.agent)
        if (kind === 'admitted-driver') await waitFor(() => host.nextTurn.length === 1)
        else {
          await new Promise<void>(resolve => setTimeout(resolve, 0))
          expect(fixture.quotaCalls).toEqual([])
          expect(host.nextTurn).toEqual([])
        }
      } finally { await driver.dispose() }
    },
  )

  it.each(['max-tokens', 'aborted'] as const)(
    'retains a reopened Session error pause after %s until explicit Start', async reason => {
      const fixture = runnerFixture()
      const host = fakeAgent()
      host.appendEvent(userSkillInvocationEvent())
      host.appendEvent(sessionEvent('turn/end', { turn: 0, reason: { kind: reason } }))
      const driver = makeDriver(fixture)
      try {
        driver.observeAgent(host.agent)
        driver.onSessionStart(host.agent)
        await new Promise<void>(resolve => setTimeout(resolve, 0))
        expect(fixture.quotaCalls).toEqual([])
        await driver.evaluateActivatedSession({ agent: host.agent, session: host.agent.session })
        expect(host.nextTurn).toHaveLength(1)
      } finally { await driver.dispose() }
    },
  )

  it.each(['user', 'runtime-context'] as const)(
    'reconstructs an error pause using typed %s input, never message wording', async kind => {
      const fixture = runnerFixture()
      const host = fakeAgent()
      host.appendEvent(userSkillInvocationEvent())
      host.appendEvent(sessionEvent('turn/end', { turn: 0, reason: { kind: 'max-tokens' } }))
      host.appendEvent(sessionEvent('user/message', {
        ...userMessage('Start LoopX again'), source: { kind },
      } as unknown as UserMessage))
      const driver = makeDriver(fixture)
      try {
        driver.observeAgent(host.agent)
        if (kind === 'user') await waitFor(() => host.nextTurn.length === 1)
        else {
          await new Promise<void>(resolve => setTimeout(resolve, 0))
          expect(fixture.quotaCalls).toEqual([])
        }
      } finally { await driver.dispose() }
    },
  )

  it.each([undefined, null, 'false'])(
    'does not clear an observed recovery hold from an invalid should_run value (%s)', async invalid => {
      const host = fakeAgent()
      let corrupt = false
      const fixture = runnerFixture({ shouldRun: false, schedulerMode: 'stop',
        recovery: () => ({ schema_version: 'unsettled_host_turn_recovery_v0', state: 'attention_required' }) })
      const driver = new LoopXContinuationDriver({ isLiveAgent: () => true,
        runner: async (file, args, options) => {
          const result = await fixture.runner(file, args, options)
          if (!corrupt || !args.includes('should-run')) return result
          return { ...result, stdout: JSON.stringify({ ...JSON.parse(result.stdout), should_run: invalid }) }
        },
      })
      try {
        host.appendEvent(userSkillInvocationEvent())
        const capture = { agent: host.agent, session: host.agent.session }
        const expected = { goalId, loopxAgentId: agentId }
        await driver.evaluateActivatedSession(capture)
        expect(driver.hasRecoveryAttention(capture, expected)).toBe(true)
        corrupt = true
        await driver.evaluateActivatedSession(capture)
        expect(driver.hasRecoveryAttention(capture, expected)).toBe(true)
        expect(host.nextTurn).toEqual([])
      } finally { await driver.dispose() }
    },
  )

  it.each(['nextStep', 'nextTurn'] as const)(
    'does not let pending host context in %s undo a rejected continuation pause', async queue => {
      const fixture = runnerFixture()
      const host = fakeAgent()
      const driver = makeDriver(fixture)
      try {
        observeActivated(driver, host)
        await waitFor(() => host.nextTurn.length === 1)
        const submitted = host.nextTurn.shift()!
        host.setStatus('running')
        driver.onInboxClaimed(host.agent, submitted)
        const context = { ...userMessage('transient context'), source: { kind: 'runtime-context' } } as unknown as UserMessage
        expect(await driver.onPreStep(host.agent, [submitted], new AbortController().signal, async () => {
          host[queue].push(context)
          return { kind: 'enter', messages: [{ ...submitted, content: [{ type: 'text', text: 'rewritten' }] }] }
        })).toEqual({ kind: 'reject' })
        host[queue].splice(0)
        const calls = fixture.quotaCalls.length
        host.setStatus('idle')
        for (let i = 0; i < 3; i += 1) driver.onAgentStatus(host.agent, 'idle')
        await new Promise<void>(resolve => setTimeout(resolve, 0))
        expect(fixture.quotaCalls).toHaveLength(calls)
        expect(host.nextTurn).toEqual([])
        await driver.evaluateActivatedSession({ agent: host.agent, session: host.agent.session })
        expect(host.nextTurn).toHaveLength(1)
      } finally { await driver.dispose() }
    },
  )

  it('retains cancellation ownership through replacement until an actual removal', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const first = makeDriver(fixture)
    observeActivated(first, host)
    await waitFor(() => host.nextTurn.length === 1)
    const submitted = host.nextTurn.shift()!
    host.setStatus('running')
    first.onInboxClaimed(host.agent, submitted)
    await first.dispose('replacement')
    const successor = makeDriver(fixture)
    successor.observeAgent(host.agent)
    await successor.dispose('removal')
    expect(host.cancelCalls).toBe(1)
  })

  it('retains an error pause through Driver replacement and resumes only for human input or Start', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const first = makeDriver(fixture)
    observeActivated(first, host)
    await waitFor(() => host.nextTurn.length === 1)
    first.onAgentError(host.agent)
    await first.dispose('replacement')
    const calls = fixture.quotaCalls.length
    const successor = makeDriver(fixture)
    try {
      successor.observeAgent(host.agent)
      successor.onAgentStatus(host.agent, 'idle')
      await new Promise<void>(resolve => setTimeout(resolve, 0))
      expect(fixture.quotaCalls).toHaveLength(calls)
      expect(host.nextTurn).toEqual([])
      await successor.evaluateActivatedSession({ agent: host.agent, session: host.agent.session })
      expect(host.nextTurn).toHaveLength(1)
    } finally { await successor.dispose() }
  })

  it('clears a verified obsolete recovery hold even when the new heartbeat body cannot be read', async () => {
    const host = fakeAgent()
    let runnable = false
    const fixture = runnerFixture({
      shouldRun: () => runnable, schedulerMode: 'stop',
      recovery: () => ({ schema_version: 'unsettled_host_turn_recovery_v0', state: runnable ? 'clear' : 'attention_required' }),
    })
    const driver = new LoopXContinuationDriver({
      isLiveAgent: agent => agent === host.agent, retryDelaysMs: [0, 0],
      runner: (file, args, options) => {
        if (runnable && args.includes('heartbeat-prompt')) {
          throw new LoopXCliError('transport', 'body unavailable', false)
        }
        return fixture.runner(file, args, options)
      },
    })
    try {
      host.appendEvent(userSkillInvocationEvent())
      const capture = { agent: host.agent, session: host.agent.session }
      const expected = { goalId, loopxAgentId: agentId }
      await driver.evaluateActivatedSession(capture)
      expect(driver.hasRecoveryAttention(capture, expected)).toBe(true)
      runnable = true
      await driver.evaluateActivatedSession(capture)
      expect(driver.hasRecoveryAttention(capture, expected)).toBe(false)
      expect(host.nextTurn).toEqual([])
    } finally { await driver.dispose() }
  })

  it('does not report a cancelled maintenance probe as a missing CLI', async () => {
    const host = fakeAgent()
    const maintenance = new AbortController()
    const warnings: string[] = []
    let probes = 0
    vi.spyOn(host.agent, 'runMaintenance').mockImplementation(task => task(maintenance.signal))
    const driver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      runner: async () => {
        probes += 1
        maintenance.abort()
        return { exitCode: 1, stdout: '', stderr: '' }
      },
      warn: message => warnings.push(message),
    })
    try {
      observeActivated(driver, host)
      await waitFor(() => probes > 0)
      await new Promise<void>(resolve => setTimeout(resolve, 0))
      expect(warnings).toEqual([])
      expect(host.nextTurn).toHaveLength(0)
      expect(probes).toBe(1)
    } finally { await driver.dispose() }
  })

  it('retries admission after attach-time maintenance becomes free without an idle event', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    host.setMaintenanceBusy(true)

    try {
      observeActivated(driver, host)
      await new Promise<void>(resolve => setTimeout(resolve, 0))
      expect(host.maintenanceCalls).toBe(1)
      expect(fixture.calls).toHaveLength(0)
      expect(host.nextTurn).toHaveLength(0)

      host.setMaintenanceBusy(false)
      await waitFor(() => host.nextTurn.length === 1)
      driver.onAgentStatus(host.agent, 'idle')
      driver.onAgentStatus(host.agent, 'idle')
      await new Promise<void>(resolve => setTimeout(resolve, 0))

      expect(host.maintenanceCalls).toBe(2)
      expect(fixture.quotaCalls).toHaveLength(1)
      expect(fixture.heartbeatCalls).toBe(1)
      expect(host.nextTurn).toHaveLength(1)
    } finally {
      await driver.dispose()
    }
  })

  it('waits for persistent maintenance contention without polling or spinning', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const clock = { setTimeout: vi.fn(), clearTimeout: vi.fn() }
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      clock,
    })
    const whenIdle = vi.spyOn(host.agent, 'whenIdle')
    host.setMaintenanceBusy(true)

    try {
      observeActivated(driver, host)
      await new Promise<void>(resolve => setTimeout(resolve, 0))
      await new Promise<void>(resolve => setTimeout(resolve, 0))

      expect(whenIdle).toHaveBeenCalledTimes(1)
      expect(host.maintenanceCalls).toBe(1)
      expect(clock.setTimeout).not.toHaveBeenCalled()
      expect(fixture.calls).toHaveLength(0)
      expect(host.nextTurn).toHaveLength(0)
    } finally {
      await driver.dispose()
    }
  })

  it.each(['Pause', 'dispose', 'human input', 'Session replacement', 'Agent disposal'])(
    'cancels pending maintenance admission retry on %s',
    async action => {
      const fixture = runnerFixture()
      const host = fakeAgent()
      const driver = makeDriver(fixture)
      host.setMaintenanceBusy(true)

      try {
        observeActivated(driver, host)
        await new Promise<void>(resolve => setTimeout(resolve, 0))
        expect(host.maintenanceCalls).toBe(1)

        if (action === 'Pause') {
          await expect(driver.cancelQueued({ agent: host.agent, session: host.agent.session }))
            .resolves.toEqual({ kind: 'applied' })
        } else if (action === 'dispose') {
          await driver.dispose()
        } else if (action === 'human input') {
          const human = userMessage('human priority')
          host.nextTurn.push(human)
          driver.onInboxInserted(host.agent, human)
        } else if (action === 'Session replacement') {
          host.replaceSession(undefined, [])
          driver.onSessionStart(host.agent)
        } else {
          driver.onAgentDisposed(host.agent)
        }
        host.setMaintenanceBusy(false)
        await new Promise<void>(resolve => setTimeout(resolve, 0))

        expect(host.maintenanceCalls).toBe(1)
        expect(fixture.calls).toHaveLength(0)
        expect(host.nextTurn.filter(message => message.source.kind === 'loopx-continuation'))
          .toHaveLength(0)
      } finally {
        await driver.dispose()
      }
    },
  )

  it.each([
    ['typed authority denial', new LoopXCliError('typed_failure', 'denied', false)],
    ['invalid schema', new LoopXCliError('invalid_schema', 'incompatible', false)],
    ['missing CLI', new LoopXCliError('missing', 'unavailable', false)],
    ['cancellation', new LoopXCliError('aborted', 'cancelled', false)],
    ['busy-looking admission error', new Error(`agent "${sessionId}" already has active work`)],
  ])('does not retry %s after the maintenance callback starts', async (_label, error) => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const whenIdle = vi.spyOn(host.agent, 'whenIdle')
    let resolutions = 0
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      resolveCommand: async () => {
        resolutions += 1
        throw error
      },
    })
    host.setMaintenanceBusy(true)

    try {
      observeActivated(driver, host)
      await new Promise<void>(resolve => setTimeout(resolve, 0))
      host.setMaintenanceBusy(false)
      await waitFor(() => resolutions === 1)
      await new Promise<void>(resolve => setTimeout(resolve, 0))

      expect(host.maintenanceCalls).toBe(2)
      expect(whenIdle).toHaveBeenCalledTimes(1)
      expect(resolutions).toBe(1)
      expect(fixture.calls).toHaveLength(0)
      expect(host.nextTurn).toHaveLength(0)
    } finally {
      await driver.dispose()
    }
  })

  it('keeps a newly observed inactive Agent at zero LoopX I/O and zero timers', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const timers: unknown[] = []
    let detachedCalls = 0
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      runDetached: operation => {
        detachedCalls += 1
        return operation()
      },
      clock: {
        setTimeout(_callback, delay) {
          const timer = { delay }
          timers.push(timer)
          return timer
        },
        clearTimeout() {},
      },
    })

    driver.observeAgent(host.agent)
    await new Promise<void>(resolve => setTimeout(resolve, 0))

    expect(fixture.calls).toHaveLength(0)
    expect(host.maintenanceCalls).toBe(0)
    expect(detachedCalls).toBe(0)
    expect(timers).toHaveLength(0)
    await driver.dispose()
  })

  it('keeps every ordinary inactive lifecycle transition at zero LoopX I/O', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const timers: unknown[] = []
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      clock: {
        setTimeout(_callback, delay) {
          const timer = { delay }
          timers.push(timer)
          return timer
        },
        clearTimeout() {},
      },
    })

    driver.observeAgent(host.agent)
    driver.onSessionStart(host.agent)
    const human = userMessage('ordinary work mentioning loopx only as prose')
    driver.onInboxInserted(host.agent, human)
    driver.onInboxClaimed(host.agent, human)
    publishEvent(driver, host, sessionEvent('user/message', human))
    publishEvent(driver, host, sessionEvent('turn/end', {
      turn: 0,
      reason: { kind: 'completed' },
    }))
    driver.onAgentStatus(host.agent, 'idle')
    driver.onAgentStatus(host.agent, 'idle')
    await new Promise<void>(resolve => setTimeout(resolve, 0))

    expect(fixture.calls).toHaveLength(0)
    expect(host.maintenanceCalls).toBe(0)
    expect(timers).toHaveLength(0)
    await driver.dispose()
  })

  it('activates only the exact Session with a user-explicit loopx invocation', async () => {
    const fixture = runnerFixture()
    const first = fakeAgent()
    const second = fakeAgent('another-session')
    const driver = makeDriver(fixture)

    driver.observeAgent(first.agent)
    driver.observeAgent(second.agent)
    expect(fixture.calls).toHaveLength(0)

    publishEvent(driver, first, userSkillInvocationEvent())
    await waitFor(() => first.nextTurn.length === 1)
    const activatedCalls = fixture.calls.length

    driver.onSessionStart(second.agent)
    driver.onAgentStatus(second.agent, 'idle')
    await new Promise<void>(resolve => setTimeout(resolve, 0))

    expect(second.nextTurn).toHaveLength(0)
    expect(fixture.calls).toHaveLength(activatedCalls)

    publishEvent(driver, second, userSkillInvocationEvent())
    await waitFor(() => second.nextTurn.length === 1)

    const resolvedThreadIds = fixture.calls
      .filter(call => call.includes('resolve-agent-thread'))
      .map(call => call[call.indexOf('--thread-id') + 1])
    expect(resolvedThreadIds).toEqual([sessionId, 'another-session'])
    expect(first.nextTurn).toHaveLength(1)
    expect(second.nextTurn).toHaveLength(1)
    expect(fixture.heartbeatCalls).toBe(2)
    await driver.dispose()
  })

  it('activates after a successful paired model skill call for loopx', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)

    driver.observeAgent(host.agent)
    publishEvent(driver, host, modelSkillCallEvent('call-loopx', '{"name":"loopx"}'))
    await new Promise<void>(resolve => setTimeout(resolve, 0))
    expect(fixture.calls).toHaveLength(0)

    publishEvent(driver, host, modelSkillResultEvent('call-loopx'))
    await waitFor(() => host.nextTurn.length === 1)

    expect(fixture.heartbeatCalls).toBe(1)
    await driver.dispose()
  })

  it('activates on the DSH 0.2.2 tool-role result shape and still rejects its error results', async () => {
    // Shape recorded by DSH 0.2.2-rc.3: role "tool", call id and error flag on the message, text content.
    const toolRoleResult = (callId: string, isError = false): SessionEvent => sessionEvent('tool/result', {
      turn: 0,
      step: 0,
      message: {
        id: randomUUID(),
        role: 'tool',
        toolCallId: callId,
        isError,
        content: [{ type: 'text', text: '<skill_content name="loopx">' }],
        source: { kind: 'tool', callId },
      },
    })
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)

    driver.observeAgent(host.agent)
    publishEvent(driver, host, modelSkillCallEvent('failed-load', '{"name":"loopx"}'))
    publishEvent(driver, host, toolRoleResult('failed-load', true))
    await new Promise<void>(resolve => setTimeout(resolve, 0))
    expect(fixture.calls).toHaveLength(0)

    publishEvent(driver, host, modelSkillCallEvent('call-loopx', '{"name":"loopx"}'))
    publishEvent(driver, host, toolRoleResult('call-loopx'))
    await waitFor(() => host.nextTurn.length === 1)

    expect(fixture.heartbeatCalls).toBe(1)
    await driver.dispose()
  })

  it('injects reviewed Reward Memory guidance into the admitted task body', async () => {
    const fixture = runnerFixture({
      rewardMemoryGuidance: 'Reuse the verified exact-readback sequence.',
    })
    const host = fakeAgent()
    const driver = makeDriver(fixture)

    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)

    const content = host.nextTurn[0]?.content
    expect(Array.isArray(content)).toBe(true)
    const text = (content?.[0] as { text?: string } | undefined)?.text ?? ''
    expect(text).toContain('LoopX private Reward Memory context:')
    expect(text).toContain('Reuse the verified exact-readback sequence.')
    expect(text).toContain('guidance_only')
    await driver.dispose()
  })

  it('ignores malformed, failed, unrelated, prose-only, and plugin-authored signals', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    driver.observeAgent(host.agent)

    const nonSignals = [
      userSkillInvocationEvent('another-skill'),
      userSkillInvocationEvent('loopx', 'catalog'),
      sessionEvent('user/message', userMessage('please run loopx')),
      sessionEvent('user/message', {
        ...userMessage('LoopX initialization finished.'),
        source: { kind: 'plugin', plugin: 'dsh-loopx-plugin/init-command' },
      }),
      sessionEvent('user/message', {
        ...userMessage('LoopX initialization finished.'),
        source: { kind: 'loopx-initialization', plugin: 'dsh-loopx-plugin/init-command' },
      }),
      sessionEvent('user/message', {
        ...userMessage('Continue through LoopX.'),
        source: { kind: 'plugin', plugin: 'dsh-loopx-plugin/driver' },
      }),
      modelSkillCallEvent('malformed', '{not-json'),
      modelSkillResultEvent('malformed'),
      modelSkillCallEvent('json-null', 'null'),
      modelSkillResultEvent('json-null'),
      modelSkillCallEvent('json-array', '[{"name":"loopx"}]'),
      modelSkillResultEvent('json-array'),
      modelSkillCallEvent('json-string', '"loopx"'),
      modelSkillResultEvent('json-string'),
      modelSkillCallEvent('other-skill', '{"name":"another-skill"}'),
      modelSkillResultEvent('other-skill'),
      modelSkillCallEvent('missing-result', '{"name":"loopx"}'),
      modelSkillCallEvent('errored', '{"name":"loopx"}'),
      modelSkillResultEvent('errored', {
        eventError: { name: 'SkillError', code: 'UNAVAILABLE' },
      }),
      modelSkillCallEvent('block-error', '{"name":"loopx"}'),
      modelSkillResultEvent('block-error', { isError: true }),
      modelSkillCallEvent('mismatched-block', '{"name":"loopx"}'),
      modelSkillResultEvent('mismatched-block', { blockCallId: 'different-call' }),
      modelSkillCallEvent('extra-block', '{"name":"loopx"}'),
      modelSkillResultEvent('extra-block', { extraBlock: true }),
      modelSkillCallEvent('wrong-source', '{"name":"loopx"}'),
      sessionEvent('tool/result', {
        turn: 0,
        step: 0,
        message: {
          id: randomUUID(),
          role: 'user',
          content: [{
            type: 'tool-result',
            toolCallId: 'wrong-source',
            content: [],
            isError: false,
          }],
          source: {
            kind: 'plugin',
            plugin: 'not-a-tool',
            callId: 'wrong-source',
          },
        },
      }),
      modelSkillCallEvent('duplicate-result', '{"name":"loopx"}'),
      modelSkillResultEvent('duplicate-result', {
        eventError: { name: 'SkillError', code: 'FAILED' },
      }),
      modelSkillResultEvent('duplicate-result'),
      modelSkillResultEvent('unmatched'),
      modelSkillCallEvent('shell-loopx', '{"name":"loopx"}', 'shell'),
      modelSkillResultEvent('shell-loopx'),
      modelSkillCallEvent('superseded', '{"name":"loopx"}'),
      modelSkillCallEvent('superseded', '{"name":"another-skill"}'),
      modelSkillResultEvent('superseded'),
    ]
    for (const event of nonSignals) publishEvent(driver, host, event)
    driver.onSessionStart(host.agent)
    driver.onAgentStatus(host.agent, 'idle')
    await new Promise<void>(resolve => setTimeout(resolve, 0))

    expect(fixture.calls).toHaveLength(0)
    expect(host.maintenanceCalls).toBe(0)
    expect(host.nextTurn).toHaveLength(0)
    await driver.dispose()
  })

  it('restores activation from exact paired Session history in a fresh Driver', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    host.appendEvent(modelSkillCallEvent('historical-call', '{"name":"loopx"}'))
    host.appendEvent(modelSkillResultEvent('historical-call'))

    const driver = makeDriver(fixture)
    expect(fixture.calls).toHaveLength(0)
    driver.observeAgent(host.agent)
    await waitFor(() => host.nextTurn.length === 1)

    expect(fixture.calls.some(call => call.includes('resolve-agent-thread'))).toBe(true)
    await driver.dispose()
  })

  it('leaves legacy or compacted history without invocation evidence inactive', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    host.appendEvent(sessionEvent('user/message', userMessage('legacy continuation')))
    host.appendEvent(sessionEvent('user/message', {
      ...userMessage('compacted summary mentioning loopx'),
      source: { kind: 'plugin', plugin: 'dsh-compaction-basic' },
    }))
    const driver = makeDriver(fixture)

    driver.observeAgent(host.agent)
    driver.onAgentStatus(host.agent, 'idle')
    await new Promise<void>(resolve => setTimeout(resolve, 0))

    expect(fixture.calls).toHaveLength(0)
    expect(host.nextTurn).toHaveLength(0)
    await driver.dispose()
  })

  it('stops an activated Session with a missing binding before quota, heartbeat, or timers', async () => {
    const fixture = runnerFixture({ bindingStatus: 'missing' })
    const host = fakeAgent()
    const timers: unknown[] = []
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      retryDelaysMs: [0, 0],
      clock: {
        setTimeout(_callback, delay) {
          const timer = { delay }
          timers.push(timer)
          return timer
        },
        clearTimeout() {},
      },
    })

    observeActivated(driver, host)
    await waitFor(() => fixture.calls.some(call => call.includes('resolve-agent-thread')))
    await new Promise<void>(resolve => setTimeout(resolve, 0))

    expect(fixture.quotaCalls).toHaveLength(0)
    expect(fixture.heartbeatCalls).toBe(0)
    expect(timers).toHaveLength(0)
    expect(host.nextTurn).toHaveLength(0)
    await driver.dispose()
  })

  it('contains a synchronous detached-runner failure without retrying', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const warnings: string[] = []
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      runDetached: () => { throw new Error('detached runner unavailable') },
      warn: message => warnings.push(message),
    })

    host.appendEvent(userSkillInvocationEvent())
    expect(() => driver.observeAgent(host.agent)).not.toThrow()
    expect(warnings).toHaveLength(1)
    expect(fixture.calls).toHaveLength(0)
    await driver.dispose()
  })

  it('stays paused after any terminal Agent error until new human input', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)

    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)
    driver.onAgentError(host.agent)
    driver.onAgentStatus(host.agent, 'idle')
    await new Promise<void>(resolve => setTimeout(resolve, 0))

    expect(host.nextTurn).toHaveLength(0)
    await driver.dispose()
  })

  it('stays paused after max-token termination outside an automatic reservation', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    host.setStatus('running')
    const driver = makeDriver(fixture)

    observeActivated(driver, host)
    driver.onSessionEvent(host.agent, {
      type: 'turn/end',
      data: { reason: { kind: 'max-tokens' } },
    } as unknown as Parameters<LoopXContinuationDriver['onSessionEvent']>[1])
    host.setStatus('idle')
    driver.onAgentStatus(host.agent, 'idle')
    await new Promise<void>(resolve => setTimeout(resolve, 0))

    expect(fixture.calls).toHaveLength(0)
    expect(host.nextTurn).toHaveLength(0)
    await driver.dispose()
  })

  it('refuses a Session whose header id does not match the live Agent', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    host.replaceSession('different-session-header')
    const driver = makeDriver(fixture)

    observeActivated(driver, host)
    await new Promise<void>(resolve => setTimeout(resolve, 0))

    expect(fixture.calls).toHaveLength(0)
    expect(host.nextTurn).toHaveLength(0)
    await driver.dispose()
  })

  it.each([
    ['POSIX', 'LOOPX_TURN=turn-stable\nContinue through the authoritative LoopX workflow.'],
    ['PowerShell', '$LOOPX_TURN = "turn-stable"\nContinue through the authoritative LoopX workflow.'],
  ])('queues one authoritative %s task and revalidates the same receipt before entry', async (_shell, heartbeatTaskBody) => {
    const fixture = runnerFixture({ heartbeatTaskBody })
    const host = fakeAgent()
    const driver = makeDriver(fixture)

    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)
    const queued = host.nextTurn[0] as UserMessage
    expect(queued.content).toEqual([
      {
        type: 'text',
        text: heartbeatTaskBody,
      },
    ])
    expect(queued.source).toEqual({
      kind: 'loopx-continuation',
      schemaVersion: 'loopx_dsh_continuation_v0',
      goalId,
      agentId,
      turnInstanceId: 'turn-stable',
    })
    expect(fixture.quotaCalls).toHaveLength(1)
    expect(fixture.heartbeatArgv).toHaveLength(1)
    const heartbeatCall = fixture.heartbeatArgv[0] as string[]
    expect(heartbeatCall[heartbeatCall.indexOf('--turn-instance-id') + 1])
      .toBe('turn-stable')

    host.nextTurn.splice(0, 1)
    host.setStatus('running')
    driver.onInboxClaimed(host.agent, queued)
    const decision = await driver.onPreStep(
      host.agent,
      [queued],
      new AbortController().signal,
      async () => ({ kind: 'enter', messages: [queued] }),
    )

    expect(decision.kind).toBe('enter')
    expect(fixture.quotaCalls).toHaveLength(3)
    for (const call of fixture.quotaCalls) {
      const index = call.indexOf('--turn-instance-id')
      expect(call[index + 1]).toBe('turn-stable')
    }
    await driver.dispose()
  })

  it('rejects the reserved message when its typed source identity is replaced', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)
    const queued = host.nextTurn.shift() as UserMessage
    const tampered = {
      ...queued,
      source: { kind: 'user' as const },
    } satisfies UserMessage
    host.setStatus('running')
    driver.onInboxClaimed(host.agent, tampered)

    let downstreamCalls = 0
    const decision = await driver.onPreStep(
      host.agent,
      [tampered],
      new AbortController().signal,
      async () => {
        downstreamCalls += 1
        return { kind: 'enter', messages: [tampered] }
      },
    )

    expect(decision).toEqual({ kind: 'reject' })
    expect(downstreamCalls).toBe(0)
    expect(fixture.quotaCalls).toHaveLength(1)
    await driver.dispose()
  })

  it('rejects the claimed message when its typed source has an extra field', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)
    const queued = host.nextTurn.shift() as UserMessage
    const tampered = {
      ...queued,
      source: {
        ...queued.source,
        unexpected: 'not-part-of-the-continuation-schema',
      } as unknown as UserMessage['source'],
    } satisfies UserMessage
    host.setStatus('running')
    driver.onInboxClaimed(host.agent, tampered)

    let downstreamCalls = 0
    const decision = await driver.onPreStep(
      host.agent,
      [tampered],
      new AbortController().signal,
      async () => {
        downstreamCalls += 1
        return { kind: 'enter', messages: [tampered] }
      },
    )

    expect(decision).toEqual({ kind: 'reject' })
    expect(downstreamCalls).toBe(0)
    expect(fixture.quotaCalls).toHaveLength(1)
    await driver.dispose()
  })

  it('rejects the claimed message when its canonical content drifts', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)
    const queued = host.nextTurn.shift() as UserMessage
    host.setStatus('running')
    driver.onInboxClaimed(host.agent, queued)
    const tampered = {
      ...queued,
      content: [{ type: 'text' as const, text: 'replacement content' }],
    } satisfies UserMessage

    const decision = await driver.onPreStep(
      host.agent,
      [tampered],
      new AbortController().signal,
      async () => ({ kind: 'enter', messages: [tampered] }),
    )

    expect(decision).toEqual({ kind: 'reject' })
    expect(fixture.quotaCalls).toHaveLength(1)
    await driver.dispose()
  })

  it.each(['rewritten', 'missing', 'malformed replacement', 'relabeled as user'] as const)(
    'holds a %s downstream continuation until an explicit evaluation',
    async change => {
      const fixture = runnerFixture()
      const host = fakeAgent()
      const driver = makeDriver(fixture)
      try {
        observeActivated(driver, host)
        await waitFor(() => host.nextTurn.length === 1)
        const queued = host.nextTurn.shift() as UserMessage
        host.setStatus('running')
        driver.onInboxClaimed(host.agent, queued)
        const context = {
          ...userMessage('derived host context'),
          source: { kind: 'runtime-context' },
        } as unknown as UserMessage
        const rewritten: UserMessage = {
          ...queued,
          content: [{ type: 'text', text: 'downstream replacement' }],
        }
        const alteredSource = { ...queued.source, unexpected: true }
        const malformed: UserMessage = {
          ...queued,
          id: randomUUID() as UserMessage['id'],
          source: alteredSource,
        }
        const cases = {
          rewritten: [rewritten],
          missing: [context],
          'malformed replacement': [malformed, context],
          'relabeled as user': [{ ...queued, source: { kind: 'user' as const } }],
        }

        const decision = await driver.onPreStep(
          host.agent, [queued], new AbortController().signal,
          async () => ({ kind: 'enter', messages: cases[change] }),
        )
        expect(decision).toEqual({ kind: 'reject' })

        host.setStatus('idle')
        driver.onAgentStatus(host.agent, 'idle')
        await new Promise<void>(resolve => setTimeout(resolve, 0))
        expect(host.nextStep).toEqual([])
        expect(host.nextTurn).toEqual([])
        expect(fixture.quotaCalls).toHaveLength(2)

        await expect(driver.evaluateActivatedSession({ agent: host.agent, session: host.agent.session }))
          .resolves.toEqual({ kind: 'applied' })
        expect(host.nextTurn).toHaveLength(1)
        expect(fixture.quotaCalls).toHaveLength(3)
      } finally {
        await driver.dispose()
      }
    },
  )

  it('keeps a queued user message in the inbox when a downstream listener returns it too', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    try {
      observeActivated(driver, host)
      await waitFor(() => host.nextTurn.length === 1)
      const queued = host.nextTurn.shift() as UserMessage
      host.setStatus('running')
      driver.onInboxClaimed(host.agent, queued)
      const human = userMessage('independent input during admission')

      const decision = await driver.onPreStep(
        host.agent, [queued], new AbortController().signal, async () => {
          host.agent.followup(human)
          driver.onInboxInserted(host.agent, human)
          return { kind: 'enter', messages: [human] }
        },
      )
      expect(decision).toEqual({ kind: 'reject' })
      expect(host.nextTurn).toEqual([human])
      expect(host.nextStep).toEqual([])

      // The host consumes the queued human input before its next idle event.
      expect(host.nextTurn.shift()).toBe(human)
      host.setStatus('idle')
      driver.onAgentStatus(host.agent, 'idle')
      await waitFor(() => host.nextTurn.length === 1)
      expect(host.nextTurn[0]?.source.kind).toBe('loopx-continuation')
      expect(fixture.quotaCalls).toHaveLength(3)
    } finally {
      await driver.dispose()
    }
  })

  it('rejects when a downstream pre-step adds a typed source field', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)
    const queued = host.nextTurn.shift() as UserMessage
    host.setStatus('running')
    driver.onInboxClaimed(host.agent, queued)
    const tampered = {
      ...queued,
      source: {
        ...queued.source,
        unexpected: 'not-part-of-the-continuation-schema',
      } as unknown as UserMessage['source'],
    } satisfies UserMessage

    const decision = await driver.onPreStep(
      host.agent,
      [queued],
      new AbortController().signal,
      async () => ({ kind: 'enter', messages: [tampered] }),
    )

    expect(decision).toEqual({ kind: 'reject' })
    expect(fixture.quotaCalls).toHaveLength(2)
    await driver.dispose()
  })

  it('fails closed when quota returns a different heartbeat receipt id', async () => {
    const fixture = runnerFixture({ quotaTurnInstanceId: 'turn-other' })
    const host = fakeAgent()
    const warnings: string[] = []
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      makeTurnInstanceId: () => 'turn-stable',
      retryDelaysMs: [0, 0],
      warn: message => warnings.push(message),
    })
    observeActivated(driver, host)
    await waitFor(() => warnings.length === 1)

    expect(host.nextTurn).toHaveLength(0)
    expect(fixture.heartbeatCalls).toBe(0)
    expect(warnings[0]).toContain('invalid_schema')
    await driver.dispose()
  })

  it('fails closed when heartbeat returns a different exact id', async () => {
    const fixture = runnerFixture({ heartbeatTurnInstanceId: 'turn-other' })
    const host = fakeAgent()
    const warnings: string[] = []
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      makeTurnInstanceId: () => 'turn-stable',
      retryDelaysMs: [0, 0],
      warn: message => warnings.push(message),
    })
    observeActivated(driver, host)
    await waitFor(() => warnings.length === 1)

    expect(host.nextTurn).toHaveLength(0)
    expect(fixture.heartbeatCalls).toBe(1)
    expect(warnings[0]).toContain('invalid_schema')
    await driver.dispose()
  })

  it('projects a schema or identity admission failure with one safe category', async () => {
    const fixture = runnerFixture({ quotaTurnInstanceId: 'turn-other' })
    const host = fakeAgent()
    const warnings: string[] = []
    const changes: Array<Agent['session']> = []
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      makeTurnInstanceId: () => 'turn-stable',
      retryDelaysMs: [0, 0],
      warn: message => warnings.push(message),
      onAdmissionChange: session => { changes.push(session) },
    })
    observeActivated(driver, host)
    await waitFor(() => warnings.length === 1)

    expect(host.nextTurn).toHaveLength(0)
    expect(driver.readContinuationAdmission({
      agent: host.agent,
      session: host.agent.session,
    })).toEqual({ state: 'failed', category: 'invalid_response' })
    expect(changes).toEqual([host.agent.session])
    // The projection carries no raw warning text or command output.
    expect(JSON.stringify(driver.readContinuationAdmission({
      agent: host.agent,
      session: host.agent.session,
    }))).not.toContain('invalid_schema')
    await driver.dispose()
  })

  it('projects typed authority rejections and untyped CLI exits distinctly', async () => {
    const typed = runnerFixture({ typedQuotaFailure: true })
    const typedHost = fakeAgent()
    const typedDriver = new LoopXContinuationDriver({
      runner: typed.runner,
      isLiveAgent: () => true,
      retryDelaysMs: [0, 0],
    })
    observeActivated(typedDriver, typedHost)
    await waitFor(() => typed.quotaCalls.length === 1)
    expect(typedDriver.readContinuationAdmission({
      agent: typedHost.agent,
      session: typedHost.agent.session,
    })).toEqual({ state: 'failed', category: 'admission_rejected' })
    await typedDriver.dispose()

    const unreachable = runnerFixture({ quotaExitFailures: 3 })
    const unreachableHost = fakeAgent()
    const unreachableDriver = new LoopXContinuationDriver({
      runner: unreachable.runner,
      isLiveAgent: () => true,
      retryDelaysMs: [0, 0],
    })
    observeActivated(unreachableDriver, unreachableHost)
    await waitFor(() => unreachable.quotaCalls.length === 3)
    expect(unreachableDriver.readContinuationAdmission({
      agent: unreachableHost.agent,
      session: unreachableHost.agent.session,
    })).toEqual({ state: 'failed', category: 'cli_unreachable' })
    await unreachableDriver.dispose()
  })

  it('keeps the projection clear for admitted, waiting, and exact-session reads', async () => {
    const fixture = runnerFixture({ shouldRun: false, waitMinutes: 3 })
    const host = fakeAgent()
    const changes: Array<Agent['session']> = []
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      retryDelaysMs: [0, 0],
      onAdmissionChange: session => { changes.push(session) },
    })
    observeActivated(driver, host)
    await waitFor(() => fixture.quotaCalls.length === 1)

    // A scheduler wait is an admitted outcome, not a failure.
    expect(driver.readContinuationAdmission({
      agent: host.agent,
      session: host.agent.session,
    })).toEqual({ state: 'clear' })
    expect(changes).toEqual([])

    const admittedHost = fakeAgent('another-session')
    const admittedDriver = makeDriver(runnerFixture())
    observeActivated(admittedDriver, admittedHost)
    await waitFor(() => admittedHost.nextTurn.length === 1)
    expect(admittedDriver.readContinuationAdmission({
      agent: admittedHost.agent,
      session: admittedHost.agent.session,
    })).toEqual({ state: 'clear' })
    await admittedDriver.dispose()

    // A stale capture for a replaced Session never reports the latch.
    host.replaceSession(undefined, [])
    expect(driver.readContinuationAdmission({
      agent: host.agent,
      session: host.agent.session,
    })).toEqual({ state: 'clear' })
    await driver.dispose()
  })

  it('clears the projected failure when admission succeeds again or Pause takes over', async () => {
    const inner = runnerFixture()
    let quotaFailures = 3
    const runner: FileRunner = async (file, args, options) => {
      if (args.includes('should-run') && quotaFailures > 0) {
        quotaFailures -= 1
        return { exitCode: 1, stdout: '', stderr: 'transient diagnostic' }
      }
      return inner.runner(file, args, options)
    }
    const host = fakeAgent()
    const changes: number[] = []
    const driver = new LoopXContinuationDriver({
      runner,
      isLiveAgent: () => true,
      makeTurnInstanceId: () => 'turn-stable',
      retryDelaysMs: [0, 0],
      onAdmissionChange: () => { changes.push(changes.length) },
    })
    observeActivated(driver, host)
    await waitFor(() => driver.readContinuationAdmission({
      agent: host.agent, session: host.agent.session,
    }).state === 'failed')

    // The GoalBar Start bridge re-runs admission; success clears the latch.
    const receipt = await driver.evaluateActivatedSession({
      agent: host.agent,
      session: host.agent.session,
    })
    expect(receipt).toEqual({ kind: 'applied' })
    await waitFor(() => host.nextTurn.length === 1)
    expect(driver.readContinuationAdmission({
      agent: host.agent, session: host.agent.session,
    })).toEqual({ state: 'clear' })
    expect(changes).toHaveLength(2)
    await driver.dispose()

    // Pause retires the latch together with the Goal's continuation authority.
    const pausedFixture = runnerFixture({ heartbeatTurnInstanceId: 'turn-other' })
    const pausedHost = fakeAgent()
    const pausedChanges: number[] = []
    const pausedDriver = new LoopXContinuationDriver({
      runner: pausedFixture.runner,
      isLiveAgent: () => true,
      makeTurnInstanceId: () => 'turn-stable',
      retryDelaysMs: [0, 0],
      onAdmissionChange: () => { pausedChanges.push(pausedChanges.length) },
    })
    observeActivated(pausedDriver, pausedHost)
    await waitFor(() => pausedDriver.readContinuationAdmission({
      agent: pausedHost.agent, session: pausedHost.agent.session,
    }).state === 'failed')
    const pauseReceipt = await pausedDriver.cancelQueued({
      agent: pausedHost.agent,
      session: pausedHost.agent.session,
    })
    expect(pauseReceipt).toEqual({ kind: 'applied' })
    expect(pausedDriver.readContinuationAdmission({
      agent: pausedHost.agent, session: pausedHost.agent.session,
    })).toEqual({ state: 'clear' })
    expect(pausedChanges).toHaveLength(2)
    await pausedDriver.dispose()
  })

  it.each([
    ['wrong POSIX id', 'LOOPX_TURN=turn-other'],
    ['wrong PowerShell id', '$LOOPX_TURN = "turn-other"'],
    ['conflicting POSIX ids', 'LOOPX_TURN=turn-stable\nLOOPX_TURN=turn-other'],
    ['duplicate PowerShell ids', '$LOOPX_TURN = "turn-stable"\n$LOOPX_TURN = "turn-stable"'],
    ['mixed shell duplicates', 'LOOPX_TURN=turn-stable\n$LOOPX_TURN = "turn-stable"'],
  ])('fails closed when the canonical task body contains %s', async (_case, heartbeatTaskBody) => {
    const fixture = runnerFixture({ heartbeatTaskBody })
    const host = fakeAgent()
    const warnings: string[] = []
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      makeTurnInstanceId: () => 'turn-stable',
      retryDelaysMs: [0, 0],
      warn: message => warnings.push(message),
    })
    observeActivated(driver, host)
    await waitFor(() => warnings.length === 1)

    expect(host.nextTurn).toHaveLength(0)
    expect(fixture.heartbeatCalls).toBe(1)
    expect(warnings[0]).toContain('invalid_schema')
    await driver.dispose()
  })

  it('removes its queued reservation when human input arrives', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)

    const human = userMessage('human priority')
    host.nextTurn.push(human)
    driver.onInboxInserted(host.agent, human)

    expect(host.nextTurn).toEqual([human])
    await driver.dispose()
  })

  it('cancels a claimed automatic step when the Driver is disposed', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)
    const queued = host.nextTurn.shift() as UserMessage
    host.setStatus('running')
    driver.onInboxClaimed(host.agent, queued)

    await driver.dispose()

    expect(host.cancelCalls).toBe(1)
  })

  it('cancels a claimed automatic step when the Driver is disposed for removal', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)
    const queued = host.nextTurn.shift() as UserMessage
    host.setStatus('running')
    driver.onInboxClaimed(host.agent, queued)

    await driver.dispose('removal')

    expect(host.cancelCalls).toBe(1)
  })

  it('keeps a claimed automatic step running across replacement disposal', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)
    const queued = host.nextTurn.shift() as UserMessage
    host.setStatus('running')
    driver.onInboxClaimed(host.agent, queued)

    await driver.dispose('replacement')

    expect(host.cancelCalls).toBe(0)
  })

  it('retires queued future work but no running turn on replacement disposal', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)
    const callsAtReplacement = fixture.calls.length

    await driver.dispose('replacement')

    expect(host.nextTurn).toHaveLength(0)
    expect(host.cancelCalls).toBe(0)
    host.setStatus('idle')
    driver.onAgentStatus(host.agent, 'idle')
    await new Promise<void>(resolve => setTimeout(resolve, 0))
    expect(fixture.calls).toHaveLength(callsAtReplacement)
  })

  it('drains an admitted turn across replacement and admits freshly only after it settles', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const first = makeDriver(fixture)
    observeActivated(first, host)
    await waitFor(() => host.nextTurn.length === 1)
    const admitted = host.nextTurn.shift() as UserMessage
    expect((admitted.source as { turnInstanceId?: string }).turnInstanceId)
      .toBe('turn-stable')
    host.setStatus('running')
    first.onInboxClaimed(host.agent, admitted)
    publishEvent(first, host, sessionEvent('user/message', admitted))
    const callsBeforeReplacement = fixture.calls.length

    await first.dispose('replacement')
    expect(host.cancelCalls).toBe(0)

    const second = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      makeTurnInstanceId: () => 'turn-fresh',
      retryDelaysMs: [0, 0],
    })
    second.observeAgent(host.agent)
    await new Promise<void>(resolve => setTimeout(resolve, 0))

    // The replacement Driver admits nothing while the drained Turn runs.
    expect(host.nextTurn).toHaveLength(0)
    expect(fixture.calls).toHaveLength(callsBeforeReplacement)

    publishEvent(second, host, turnEndEvent(1))
    host.setStatus('idle')
    second.onAgentStatus(host.agent, 'idle')
    await waitFor(() => host.nextTurn.length === 1)
    const followup = host.nextTurn.shift() as UserMessage
    expect((followup.source as { turnInstanceId?: string }).turnInstanceId)
      .toBe('turn-fresh')
    await second.dispose()
    expect(host.cancelCalls).toBe(0)
  })

  it('retries an untyped CLI exit twice with one stable idempotency key', async () => {
    const fixture = runnerFixture({ quotaExitFailures: 2 })
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)

    expect(fixture.quotaCalls).toHaveLength(3)
    expect(new Set(fixture.quotaCalls.map(call => (
      call[call.indexOf('--turn-instance-id') + 1]
    )))).toEqual(new Set(['turn-stable']))
    await driver.dispose()
  })

  it('retries the canonical heartbeat read with the admitted receipt id', async () => {
    const fixture = runnerFixture({ heartbeatExitFailures: 2 })
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)

    expect(fixture.heartbeatArgv).toHaveLength(3)
    expect(new Set(fixture.heartbeatArgv.map(call => (
      call[call.indexOf('--turn-instance-id') + 1]
    )))).toEqual(new Set(['turn-stable']))
    expect(host.nextTurn[0]?.source).toMatchObject({ turnInstanceId: 'turn-stable' })
    await driver.dispose()
  })

  it('stops after the finite CLI attempt budget instead of scheduling an error loop', async () => {
    const fixture = runnerFixture({ quotaExitFailures: 3 })
    const host = fakeAgent()
    const timers: unknown[] = []
    const warnings: string[] = []
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      retryDelaysMs: [0, 0],
      warn: message => warnings.push(message),
      clock: {
        setTimeout(_callback, delay) {
          const value = { delay }
          timers.push(value)
          return value
        },
        clearTimeout() {},
      },
    })

    observeActivated(driver, host)
    await waitFor(() => fixture.quotaCalls.length === 3 && warnings.length === 1)

    expect(host.nextTurn).toHaveLength(0)
    expect(fixture.heartbeatCalls).toBe(0)
    expect(timers).toHaveLength(0)
    await driver.dispose()
  })

  it('recognizes a typed LoopX quota failure without retrying or scheduling', async () => {
    const fixture = runnerFixture({ typedQuotaFailure: true })
    const host = fakeAgent()
    const timers: unknown[] = []
    const warnings: string[] = []
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      retryDelaysMs: [0, 0],
      warn: message => warnings.push(message),
      clock: {
        setTimeout(_callback, delay) {
          const value = { delay }
          timers.push(value)
          return value
        },
        clearTimeout() {},
      },
    })

    observeActivated(driver, host)
    await waitFor(() => warnings.length === 1)

    expect(fixture.quotaCalls).toHaveLength(1)
    expect(warnings[0]).toContain('typed_failure')
    expect(host.nextTurn).toHaveLength(0)
    expect(timers).toHaveLength(0)
    await driver.dispose()
  })

  it('uses LoopX scheduler wait without invoking the heartbeat command', async () => {
    const fixture = runnerFixture({ shouldRun: false, waitMinutes: 7 })
    const host = fakeAgent()
    const timers: Array<{ delay: number; cleared: boolean }> = []
    const clock: DriverClock = {
      setTimeout(_callback, delay) {
        const timer = { delay, cleared: false }
        timers.push(timer)
        return timer
      },
      clearTimeout(handle) {
        (handle as { cleared: boolean }).cleared = true
      },
    }
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      makeTurnInstanceId: () => 'turn-stable',
      retryDelaysMs: [0, 0],
      clock,
    })
    observeActivated(driver, host)
    await waitFor(() => timers.length === 1)

    expect(timers[0]?.delay).toBe(7 * 60_000)
    expect(fixture.heartbeatCalls).toBe(0)
    expect(host.nextTurn).toHaveLength(0)
    await driver.dispose()
  })

  it('schedules detailed waits, stops at the limit and resets on a new token', async () => {
    const hint = schedulerWaitHint()
    let runnable = false
    const fixture = runnerFixture({
      shouldRun: () => runnable,
      schedulerHint: () => hint,
    })
    const clock = schedulerClock()
    const host = fakeAgent()
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      makeTurnInstanceId: () => 'turn-stable',
      clock,
    })
    try {
      observeActivated(driver, host)
      for (const [index, minutes] of [30, 60, 120].entries()) {
        await waitFor(() => clock.timers.length === index + 1)
        expect(clock.timers[index]?.delay).toBe(minutes * 60_000)
        expect(fixture.quotaCalls[index]).toContain('--include-detail')
        expect(fixture.quotaCalls[index]).toContain('scheduler')
        clock.timers[index]?.callback()
      }
      await waitFor(() => fixture.quotaCalls.length === 4)
      expect(clock.timers).toHaveLength(3)
      expect(fixture.heartbeatCalls).toBe(0)
      expect(host.nextTurn).toHaveLength(0)

      hint.reset_policy.reset_token = 'changed-token'
      await driver.evaluateActivatedSession({ agent: host.agent, session: host.agent.session })
      expect(clock.timers).toHaveLength(4)
      expect(clock.timers[3]?.delay).toBe(30 * 60_000)

      runnable = true
      clock.timers[3]?.callback()
      await waitFor(() => host.nextTurn.length === 1)
      expect(fixture.heartbeatCalls).toBe(1)
      expect(clock.timers).toHaveLength(4)
    } finally {
      await driver.dispose()
    }
  })

  it.each([45, 7_200])('bounds a detailed wait by recheck_after_seconds=%s', async seconds => {
    const hint = schedulerWaitHint()
    const fixture = runnerFixture({
      shouldRun: false,
      schedulerHint: () => ({
        ...hint,
        cold_path_detail: {
          ...hint.cold_path_detail,
          local_scheduler: {
            ...hint.cold_path_detail.local_scheduler,
            recheck_after_seconds: seconds,
          },
        },
      }),
    })
    const clock = schedulerClock()
    const host = fakeAgent()
    const driver = new LoopXContinuationDriver({ runner: fixture.runner, isLiveAgent: () => true, clock })
    try {
      observeActivated(driver, host)
      await waitFor(() => clock.timers.length === 1)
      expect(clock.timers[0]?.delay).toBe(Math.min(30 * 60_000, seconds * 1_000))
      expect(fixture.heartbeatCalls).toBe(0)
    } finally {
      await driver.dispose()
    }
  })

  it.each([0, 1, null])('uses the compact unchanged-poll limit %s instead of the detail copy', async limit => {
    const hint = schedulerWaitHint()
    const fixture = runnerFixture({
      shouldRun: false,
      schedulerHint: () => ({
        ...hint,
        unchanged_poll: { ...hint.unchanged_poll, limits: { local_scheduler: limit } },
      }),
    })
    const clock = schedulerClock()
    const host = fakeAgent()
    const driver = new LoopXContinuationDriver({ runner: fixture.runner, isLiveAgent: () => true, clock })
    try {
      observeActivated(driver, host)
      const intervals = limit === null ? [30, 60, 120, 120] : [30].slice(0, limit)
      for (const [index, minutes] of intervals.entries()) {
        await waitFor(() => clock.timers.length === index + 1)
        expect(clock.timers[index]?.delay).toBe(minutes * 60_000)
        clock.timers[index]?.callback()
      }
      await waitFor(() => fixture.quotaCalls.length === intervals.length + 1)
      expect(clock.timers).toHaveLength(intervals.length + (limit === null ? 1 : 0))
    } finally {
      await driver.dispose()
    }
  })

  it('honors the typed unchanged-poll limit without an indefinite timer loop', async () => {
    const fixture = runnerFixture({
      shouldRun: false,
      waitMinutes: 2,
      unchangedPollLimit: 1,
    })
    const host = fakeAgent()
    const timers: Array<{ callback: () => void; delay: number }> = []
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      retryDelaysMs: [0, 0],
      clock: {
        setTimeout(callback, delay) {
          const timer = { callback, delay }
          timers.push(timer)
          return timer
        },
        clearTimeout() {},
      },
    })

    observeActivated(driver, host)
    await waitFor(() => timers.length === 1)
    timers[0]?.callback()
    await waitFor(() => fixture.quotaCalls.length === 2)

    expect(timers).toHaveLength(1)
    expect(host.nextTurn).toHaveLength(0)
    await driver.dispose()
  })

  it('does not poll when LoopX omits a typed local scheduler plan', async () => {
    const fixture = runnerFixture({ shouldRun: false, schedulerMode: 'missing' })
    const host = fakeAgent()
    const timers: unknown[] = []
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      clock: {
        setTimeout(_callback, delay) {
          const value = { delay }
          timers.push(value)
          return value
        },
        clearTimeout() {},
      },
    })

    observeActivated(driver, host)
    await waitFor(() => fixture.quotaCalls.length === 1)
    await new Promise<void>(resolve => setTimeout(resolve, 0))

    expect(timers).toHaveLength(0)
    await driver.dispose()
  })

  it('rejects a quota response for another Agent without scheduling it', async () => {
    const fixture = runnerFixture({
      shouldRun: false,
      quotaAgentId: 'another-agent',
    })
    const host = fakeAgent()
    const timers: unknown[] = []
    const warnings: string[] = []
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      warn: message => warnings.push(message),
      clock: {
        setTimeout(_callback, delay) {
          const value = { delay }
          timers.push(value)
          return value
        },
        clearTimeout() {},
      },
    })

    observeActivated(driver, host)
    await waitFor(() => warnings.length === 1)

    expect(host.nextTurn).toHaveLength(0)
    expect(timers).toHaveLength(0)
    await driver.dispose()
  })

  it('rejects an automatic message from a mixed human batch', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)
    const queued = host.nextTurn.shift() as UserMessage
    host.setStatus('running')
    driver.onInboxClaimed(host.agent, queued)
    const human = userMessage('new human work')
    driver.onInboxInserted(host.agent, human)

    const decision = await driver.onPreStep(
      host.agent,
      [queued, human],
      new AbortController().signal,
      async () => ({ kind: 'enter', messages: [queued, human] }),
    )

    expect(decision).toEqual({ kind: 'reject' })
    expect(host.nextStep).toEqual([human])
    expect(fixture.quotaCalls).toHaveLength(1)
    await driver.dispose()
  })

  it.each([
    ['runtime-context', 'before'], ['runtime-context', 'after'],
    ['time-context', 'before'], ['time-context', 'after'],
    ['skill-catalog', 'before'], ['skill-catalog', 'after'],
  ])('admits a continuation with %s context added %s downstream listeners', async (kind, phase) => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)
    const queued = host.nextTurn.shift() as UserMessage
    host.setStatus('running')
    driver.onInboxClaimed(host.agent, queued)
    const context = {
      ...userMessage('host context'),
      source: kind === 'skill-catalog'
        ? { kind, form: 'catalog', entries: [] }
        : { kind, form: 'snapshot', sections: [] },
    } as UserMessage
    const messages = [queued, context]
    const downstream = vi.fn(async () => ({ kind: 'enter' as const, messages }))

    const decision = await driver.onPreStep(
      host.agent, phase === 'before' ? messages : [queued],
      new AbortController().signal, downstream,
    )

    expect(downstream).toHaveBeenCalledOnce()
    expect(decision).toEqual({ kind: 'enter', messages })
    expect(host.nextStep).toEqual([])
    expect(fixture.quotaCalls).toHaveLength(3)
    await driver.dispose()
  })

  it.each(['before', 'after'])('preserves independent user input %s downstream listeners with host context', async phase => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)
    const queued = host.nextTurn.shift() as UserMessage
    host.setStatus('running')
    driver.onInboxClaimed(host.agent, queued)
    const context = { ...userMessage('host snapshot'), source: { kind: 'runtime-context' } } as unknown as UserMessage
    const human = userMessage('new human work')
    const messages = [queued, context, human]

    const decision = await driver.onPreStep(
      host.agent, phase === 'before' ? messages : [queued, context],
      new AbortController().signal,
      async () => ({ kind: 'enter', messages, startsRequestSeries: true }),
    )

    expect(decision).toEqual(phase === 'before'
      ? { kind: 'reject' }
      : { kind: 'enter', messages: [context, human], startsRequestSeries: true })
    expect(host.nextStep).toEqual(phase === 'before' ? [context, human] : [])
    expect(fixture.quotaCalls).toHaveLength(phase === 'before' ? 1 : 2)
    await driver.dispose()
  })

  it.each(['before', 'after'])('does not treat a plugin snapshot as host context %s downstream listeners', async phase => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)
    const queued = host.nextTurn.shift() as UserMessage
    host.setStatus('running')
    driver.onInboxClaimed(host.agent, queued)
    const plugin = { ...userMessage('competing plugin work'),
      source: { kind: 'plugin-snapshot', form: 'snapshot', sections: [] },
    } as unknown as UserMessage

    const decision = await driver.onPreStep(
      host.agent, phase === 'before' ? [queued, plugin] : [queued],
      new AbortController().signal,
      async () => ({ kind: 'enter', messages: [queued, plugin] }),
    )

    expect(decision).toEqual({ kind: 'reject' })
    expect(host.nextStep).toEqual([plugin])
    await driver.dispose()
  })

  it('pauses automatic continuation when a downstream pre-step fails', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)
    const queued = host.nextTurn.shift() as UserMessage
    host.setStatus('running')
    driver.onInboxClaimed(host.agent, queued)

    await expect(driver.onPreStep(
      host.agent,
      [queued],
      new AbortController().signal,
      async () => { throw new Error('downstream failed') },
    )).rejects.toThrow('downstream failed')

    host.setStatus('idle')
    driver.onAgentStatus(host.agent, 'idle')
    await new Promise<void>(resolve => setTimeout(resolve, 0))
    expect(host.nextTurn).toHaveLength(0)
    await driver.dispose()
  })

  it('fences automatic work across a UI command lifecycle', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)

    driver.onSessionEvent(host.agent, {
      type: 'command/run',
      data: { commandId: 'command-1', name: 'loopx-init', source: { kind: 'user' } },
    } as unknown as Parameters<LoopXContinuationDriver['onSessionEvent']>[1])
    expect(host.nextTurn).toHaveLength(0)

    driver.onSessionEvent(host.agent, {
      type: 'command/done',
      data: { commandId: 'command-1', kind: 'success' },
    } as unknown as Parameters<LoopXContinuationDriver['onSessionEvent']>[1])
    await waitFor(() => host.nextTurn.length === 1)
    await driver.dispose()
  })

  it('does not queue after the exact live Agent is replaced during a CLI await', async () => {
    const base = runnerFixture()
    let live = true
    let resolveStarted = false
    let releaseResolve: (() => void) | undefined
    const gate = new Promise<void>(resolve => { releaseResolve = resolve })
    const controlled: RunnerFixture = {
      ...base,
      runner: async (file, args, options) => {
        if (args.includes('resolve-agent-thread')) {
          resolveStarted = true
          await gate
        }
        return base.runner(file, args, options)
      },
    }
    const host = fakeAgent()
    const timers: unknown[] = []
    const driver = new LoopXContinuationDriver({
      runner: controlled.runner,
      isLiveAgent: () => live,
      retryDelaysMs: [0, 0],
      clock: {
        setTimeout(_callback, delay) {
          const value = { delay }
          timers.push(value)
          return value
        },
        clearTimeout() {},
      },
    })
    observeActivated(driver, host)
    await waitFor(() => resolveStarted)
    live = false
    releaseResolve?.()
    await waitFor(() => base.calls.some(args => args.includes('resolve-agent-thread')))

    expect(host.nextTurn).toHaveLength(0)
    expect(controlled.quotaCalls).toHaveLength(0)
    expect(timers).toHaveLength(0)
    await driver.dispose()
  })

  it('does not queue across replacement of the exact Session object', async () => {
    const base = runnerFixture()
    let resolveStarted = false
    let releaseResolve: (() => void) | undefined
    const gate = new Promise<void>(resolve => { releaseResolve = resolve })
    const controlled: RunnerFixture = {
      ...base,
      runner: async (file, args, options) => {
        if (args.includes('resolve-agent-thread')) {
          resolveStarted = true
          await gate
        }
        return base.runner(file, args, options)
      },
    }
    const host = fakeAgent()
    const driver = new LoopXContinuationDriver({
      runner: controlled.runner,
      isLiveAgent: () => true,
      retryDelaysMs: [0, 0],
    })

    observeActivated(driver, host)
    await waitFor(() => resolveStarted)
    host.replaceSession()
    releaseResolve?.()
    await waitFor(() => base.calls.some(args => args.includes('resolve-agent-thread')))

    expect(host.nextTurn).toHaveLength(0)
    expect(controlled.quotaCalls).toHaveLength(0)
    await driver.dispose()
  })

  it('recomputes activation from replacement history instead of carrying it over', async () => {
    const fixture = runnerFixture({ shouldRun: false, waitMinutes: 3 })
    const host = fakeAgent()
    const timers: Array<{
      callback: () => void
      cleared: boolean
      delay: number
    }> = []
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      retryDelaysMs: [0, 0],
      clock: {
        setTimeout(callback, delay) {
          const timer = { callback, cleared: false, delay }
          timers.push(timer)
          return timer
        },
        clearTimeout(handle) {
          (handle as { cleared: boolean }).cleared = true
        },
      },
    })

    observeActivated(driver, host)
    await waitFor(() => timers.length === 1)
    const callsBeforeReplacement = fixture.calls.length
    const maintenanceBeforeReplacement = host.maintenanceCalls

    host.replaceSession(undefined, [])
    driver.onSessionStart(host.agent)
    driver.onAgentStatus(host.agent, 'idle')
    timers[0]?.callback()
    await new Promise<void>(resolve => setTimeout(resolve, 0))

    expect(timers[0]?.cleared).toBe(true)
    expect(timers).toHaveLength(1)
    expect(fixture.calls).toHaveLength(callsBeforeReplacement)
    expect(host.maintenanceCalls).toBe(maintenanceBeforeReplacement)
    await driver.dispose()
  })
})

describe('GoalBar exact-Session Driver bridge', () => {
  it.each(['unfinished', 'bound', 'bound-body-failure', 'different-agent', 'no-step', 'one-completion'] as const)(
    'reconciles an original selection after Host completion on restore (%s)', async variant => {
      const host = fakeAgent()
      const original = 'dsh-prior-original-turn'
      const source = {
        kind: 'loopx-continuation', schemaVersion: 'loopx_dsh_continuation_v0',
        goalId, agentId, turnInstanceId: original, selectionRequired: true,
      } as const
      host.appendEvent(userSkillInvocationEvent())
      const completed = variant === 'unfinished' || variant === 'bound-body-failure' ? 2 : 1
      for (let turn = 0; turn < completed; turn += 1) {
        host.appendEvent(sessionEvent('turn/start', { turn }))
        host.appendEvent(sessionEvent('user/message', {
          ...userMessage('Continue the original Turn.'), source,
        }))
        if (variant !== 'no-step') host.appendEvent(sessionEvent('step/start', { turn, step: 0 }))
        host.appendEvent(sessionEvent('turn/end', { turn, reason: { kind: 'completed' } }))
      }
      const fixture = runnerFixture()
      const observed: string[] = []
      let receiptBound = variant === 'bound'
      const runner: FileRunner = async (file, args, options) => {
        if (variant === 'bound-body-failure' && receiptBound && args.includes('heartbeat-prompt')) {
          throw new LoopXCliError('transport', 'body unavailable after original selection', false)
        }
        if (!args.includes('receipt')) return fixture.runner(file, args, options)
        observed.push(args[args.indexOf('--turn-instance-id') + 1] ?? '')
        const identity = { goal_id: goalId, agent_id: agentId, turn_instance_id: original }
        return {
          exitCode: 0, stderr: '', stdout: JSON.stringify({
            ok: true, schema_version: 'quota_receipt_readback_v0', ...identity,
            agent_id: variant === 'different-agent' ? 'agent-other' : agentId,
            heartbeat_receipt: { status: 'committed', turn_instance_id: original,
              ...(receiptBound ? { settlement_identity: identity } : {
                selection_required: true, settlement_binding_owed: true,
              }),
            },
          }),
        }
      }
      const driver = new LoopXContinuationDriver({
        isLiveAgent: agent => agent === host.agent, runner, makeTurnInstanceId: () => 'fresh-turn',
      })
      const capture = { agent: host.agent, session: host.agent.session }
      try {
        driver.observeAgent(host.agent)
        if (variant === 'no-step' || variant === 'bound' || variant === 'one-completion') {
          await waitFor(() => host.nextTurn.length === 1)
          expect(observed).toEqual(variant === 'no-step' ? [] : [original])
          expect(fixture.quotaCalls[0]).toContain(variant === 'one-completion' ? original : 'fresh-turn')
        } else {
          await waitFor(() => observed.length === 1)
          const exactBinding = { goalId, loopxAgentId: agentId }
          if (variant === 'unfinished' || variant === 'bound-body-failure') {
            await waitFor(() => driver.hasRecoveryAttention(capture, exactBinding))
            expect(fixture.quotaCalls).toHaveLength(0)
            expect(host.nextTurn).toHaveLength(0)
            if (variant === 'bound-body-failure') {
              receiptBound = true
              await driver.evaluateActivatedSession(capture)
              expect(driver.hasRecoveryAttention(capture, exactBinding)).toBe(false)
              expect(host.nextTurn).toHaveLength(0)
              expect(fixture.quotaCalls[0]).toContain('fresh-turn')
              expect(observed).toEqual([original, original])
              return
            }
            await driver.evaluateActivatedSession(capture)
            await waitFor(() => host.nextTurn.length === 1)
            expect(fixture.quotaCalls[0]).toContain(original)
            expect(observed).toEqual([original, original])
          } else {
            await driver.dispose()
            expect(fixture.quotaCalls).toHaveLength(0)
          }
        }
      } finally {
        await driver.dispose()
      }
    },
  )

  it('projects only the observed Core recovery hold for the current binding', async () => {
    const host = fakeAgent()
    let recoveryState = 'attention_required'
    const { runner } = runnerFixture({
      shouldRun: false,
      schedulerMode: 'stop',
      recovery: () => ({
        schema_version: 'unsettled_host_turn_recovery_v0',
        state: recoveryState,
      }),
    })
    const driver = new LoopXContinuationDriver({ isLiveAgent: agent => agent === host.agent, runner })
    host.appendEvent(userSkillInvocationEvent())
    const capture = { agent: host.agent, session: host.agent.session }
    const expected = { goalId, loopxAgentId: agentId }
    await driver.evaluateActivatedSession(capture)
    expect(driver.hasRecoveryAttention(capture, expected)).toBe(true)
    expect(driver.hasRecoveryAttention(capture, { ...expected, loopxAgentId: 'different-agent' }))
      .toBe(false)
    expect(host.nextTurn).toHaveLength(0)

    recoveryState = 'recovery_required'
    await driver.evaluateActivatedSession(capture)
    expect(driver.hasRecoveryAttention(capture, expected)).toBe(false)
    await driver.dispose()
  })

  it.each(['agent/created', 'agent/session-start'] as const)(
    'resets resumed Session state on %s without activating an uninvoked Session',
    async event => {
      const host = fakeAgent()
      const reset = vi.spyOn(LoopXContinuationDriver.prototype, 'onSessionStart')
      const runtime = appliedDriverRuntime(host.agent, false)
      try {
        runtime.announceAgent(event)
        expect(reset).toHaveBeenCalledExactlyOnceWith(host.agent)
        await new Promise<void>(resolve => setTimeout(resolve, 0))
        expect(host.maintenanceCalls).toBe(0)
        expect(host.nextTurn).toHaveLength(0)
      } finally {
        reset.mockRestore()
        await runtime.dispose()
      }
    },
  )

  it('publishes the committed event seq before Driver state and activation gates', async () => {
    for (const initiallyObserved of [false, true]) {
      const host = fakeAgent()
      const runtime = appliedDriverRuntime(host.agent, initiallyObserved)
      const watches = goalBarCoordinator.openWatchService()
      const controller = new AbortController()
      const capturedSession = host.agent.session
      try {
        const changed = watches.waitForSessionChange(capturedSession, null, {
          signal: controller.signal,
          timeoutMs: 1_000,
          observedAgentStatus: host.agent.status,
          getAgentStatus: () => host.agent.status,
          isSessionCurrent: () => host.agent.session === capturedSession,
        })
        const event = turnEndEvent(initiallyObserved ? 41 : 17)
        host.appendEvent(event)
        runtime.emitSessionEvent(capturedSession, event)

        await expect(changed).resolves.toEqual({
          kind: 'candidate',
          sessionId,
          sessionEventSeq: event.seq,
        })
        expect(host.maintenanceCalls).toBe(0)
        expect(host.nextTurn).toHaveLength(0)
        await expect(goalBarCoordinator.cancelQueued({
          agent: host.agent,
          session: capturedSession,
        })).resolves.toEqual({ kind: 'applied' })
      } finally {
        controller.abort()
        watches.dispose()
        await runtime.dispose()
      }
    }
  })

  it('keeps watches exact to the captured Session and disposes pending waiters', async () => {
    const coordinator = new GoalBarCoordinator()
    const first = fakeAgent()
    const replacement = fakeAgent()
    const watches = coordinator.openWatchService()
    const controller = new AbortController()
    let settled = false
    const pending = watches.waitForSessionChange(first.agent.session, 3, {
      signal: controller.signal,
      timeoutMs: 1_000,
      observedAgentStatus: first.agent.status,
      getAgentStatus: () => first.agent.status,
      isSessionCurrent: () => true,
    }).then(receipt => {
      settled = true
      return receipt
    })

    coordinator.publishSessionCandidate(replacement.agent.session, turnEndEvent(9))
    await Promise.resolve()
    expect(settled).toBe(false)

    coordinator.publishSessionCandidate(first.agent.session, turnEndEvent(7))
    await expect(pending).resolves.toEqual({
      kind: 'candidate',
      sessionId,
      sessionEventSeq: 7,
    })

    const disposed = watches.waitForSessionChange(first.agent.session, 7, {
      signal: controller.signal,
      timeoutMs: 1_000,
      observedAgentStatus: first.agent.status,
      getAgentStatus: () => first.agent.status,
      isSessionCurrent: () => true,
    })
    watches.dispose()
    await expect(disposed).resolves.toEqual({ kind: 'service_disposed' })
  })

  it('echoes the watch cursor on timeout and fails closed on invalidation', async () => {
    const coordinator = new GoalBarCoordinator()
    const host = fakeAgent()
    const watches = coordinator.openWatchService()
    const controller = new AbortController()

    await expect(watches.waitForSessionChange(host.agent.session, 11, {
      signal: controller.signal,
      timeoutMs: 0,
      observedAgentStatus: host.agent.status,
      getAgentStatus: () => host.agent.status,
      isSessionCurrent: () => true,
    })).resolves.toEqual({ kind: 'timeout', sessionEventSeq: 11 })

    const unavailable = watches.waitForSessionChange(host.agent.session, null, {
      signal: controller.signal,
      timeoutMs: 1_000,
      observedAgentStatus: host.agent.status,
      getAgentStatus: () => host.agent.status,
      isSessionCurrent: () => true,
    })
    coordinator.invalidateSession(host.agent.session)
    await expect(unavailable).resolves.toEqual({ kind: 'session_unavailable' })

    const abortController = new AbortController()
    const aborted = watches.waitForSessionChange(host.agent.session, null, {
      signal: abortController.signal,
      timeoutMs: 1_000,
      observedAgentStatus: host.agent.status,
      getAgentStatus: () => host.agent.status,
      isSessionCurrent: () => true,
    })
    abortController.abort()
    await expect(aborted).resolves.toEqual({ kind: 'aborted' })
    watches.dispose()
  })

  it('returns fixed unavailable receipts for missing, throwing, or stale bridges', async () => {
    const coordinator = new GoalBarCoordinator()
    const host = fakeAgent()
    const capture = { agent: host.agent, session: host.agent.session }
    await expect(coordinator.cancelQueued(capture)).resolves.toEqual({
      kind: 'unavailable',
      reason: 'driver_unavailable',
    })

    const unregisterThrowing = coordinator.registerDriverBridge({
      async evaluateActivatedSession() { throw new Error('private driver failure') },
      async cancelQueued() { throw new Error('private driver failure') },
      readContinuationAdmission() { throw new Error('private driver failure') },
    })
    await expect(coordinator.evaluateActivatedSession(capture)).resolves.toEqual({
      kind: 'unavailable',
      reason: 'driver_unavailable',
    })
    unregisterThrowing()

    let calls = 0
    const unregister = coordinator.registerDriverBridge({
      async evaluateActivatedSession() {
        calls += 1
        return { kind: 'applied' }
      },
      async cancelQueued() {
        calls += 1
        return { kind: 'applied' }
      },
      readContinuationAdmission() {
        calls += 1
        return { state: 'clear' }
      },
    })
    host.replaceSession(undefined, [])
    await expect(coordinator.cancelQueued(capture)).resolves.toEqual({
      kind: 'unavailable',
      reason: 'session_unavailable',
    })
    expect(calls).toBe(0)
    unregister()
  })

  it('Start clears only the captured latch and awaits one real evaluation for an activated Session', async () => {
    const base = runnerFixture()
    let resolveStarted = false
    let releaseResolve: (() => void) | undefined
    const gate = new Promise<void>(resolve => { releaseResolve = resolve })
    const controlled: RunnerFixture = {
      ...base,
      runner: async (file, args, options) => {
        if (args.includes('resolve-agent-thread')) {
          resolveStarted = true
          await gate
        }
        return base.runner(file, args, options)
      },
    }
    const captured = fakeAgent()
    const unrelated = fakeAgent('another-session')
    const driver = new LoopXContinuationDriver({
      runner: controlled.runner,
      isLiveAgent: agent => agent === captured.agent || agent === unrelated.agent,
      retryDelaysMs: [0, 0],
    })
    captured.appendEvent(userSkillInvocationEvent())
    driver.onAgentError(captured.agent)
    driver.observeAgent(captured.agent)
    driver.observeAgent(unrelated.agent)
    let settled = false
    const receipt = driver.evaluateActivatedSession({
      agent: captured.agent,
      session: captured.agent.session,
    }).then(value => {
      settled = true
      return value
    })

    await waitFor(() => resolveStarted)
    expect(settled).toBe(false)
    expect(unrelated.maintenanceCalls).toBe(0)
    releaseResolve?.()

    await expect(receipt).resolves.toEqual({ kind: 'applied' })
    expect(captured.maintenanceCalls).toBe(1)
    expect(captured.nextTurn).toHaveLength(1)
    expect(unrelated.nextTurn).toHaveLength(0)
    expect(base.calls.filter(call => call.includes('resolve-agent-thread')))
      .toHaveLength(1)
    await driver.dispose()
  })

  it('Start leaves a Session without typed activation inactive and does not evaluate', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    driver.observeAgent(host.agent)
    driver.onAgentError(host.agent)

    await expect(driver.evaluateActivatedSession({
      agent: host.agent,
      session: host.agent.session,
    })).resolves.toEqual({ kind: 'applied' })
    await new Promise<void>(resolve => setTimeout(resolve, 0))

    expect(fixture.calls).toHaveLength(0)
    expect(host.maintenanceCalls).toBe(0)
    expect(host.nextTurn).toHaveLength(0)

    driver.onAgentStatus(host.agent, 'idle')
    await new Promise<void>(resolve => setTimeout(resolve, 0))
    expect(fixture.calls).toHaveLength(0)
    expect(host.nextTurn).toHaveLength(0)
    await driver.dispose()
  })

  it('Start fails closed when the captured Session is replaced during evaluation', async () => {
    const base = runnerFixture()
    let resolveStarted = false
    let releaseResolve: (() => void) | undefined
    const gate = new Promise<void>(resolve => { releaseResolve = resolve })
    const controlled: RunnerFixture = {
      ...base,
      runner: async (file, args, options) => {
        if (args.includes('resolve-agent-thread')) {
          resolveStarted = true
          await gate
        }
        return base.runner(file, args, options)
      },
    }
    const host = fakeAgent()
    const driver = new LoopXContinuationDriver({
      runner: controlled.runner,
      isLiveAgent: () => true,
      retryDelaysMs: [0, 0],
    })
    driver.observeAgent(host.agent)
    const capturedSession = host.agent.session
    host.appendEvent(userSkillInvocationEvent())
    const receipt = driver.evaluateActivatedSession({
      agent: host.agent,
      session: capturedSession,
    })

    await waitFor(() => resolveStarted)
    host.replaceSession(undefined, [])
    releaseResolve?.()

    await expect(receipt).resolves.toEqual({
      kind: 'unavailable',
      reason: 'session_unavailable',
    })
    expect(host.nextTurn).toHaveLength(0)
    await driver.dispose()
  })

  it.each([
    { plan: 'queue', shouldRun: true, interruption: 'Pause' },
    { plan: 'wait', shouldRun: false, interruption: 'Pause' },
    { plan: 'queue', shouldRun: true, interruption: 'maintenance cancellation' },
    { plan: 'wait', shouldRun: false, interruption: 'maintenance cancellation' },
  ])('discards a $plan plan returned after $interruption', async ({ shouldRun, interruption }) => {
    const fixture = runnerFixture({ shouldRun, waitMinutes: 5 })
    const clock = schedulerClock()
    const host = fakeAgent()
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      retryDelaysMs: [0, 0],
      clock,
    })
    const capture = { agent: host.agent, session: host.agent.session }
    vi.spyOn(host.agent, 'runMaintenance').mockImplementationOnce(async task => {
      const maintenance = new AbortController()
      const plan = await task(maintenance.signal)
      if (interruption === 'Pause') {
        await expect(driver.cancelQueued(capture)).resolves.toEqual({ kind: 'applied' })
      } else {
        maintenance.abort()
      }
      return plan
    })
    try {
      driver.observeAgent(host.agent)
      host.appendEvent(userSkillInvocationEvent())
      const interrupted = await driver.evaluateActivatedSession(capture)
      expect(host.nextTurn).toHaveLength(0)
      expect(clock.timers).toHaveLength(0)
      expect(interrupted).toEqual({ kind: 'unavailable', reason: 'evaluation_unavailable' })

      await expect(driver.evaluateActivatedSession(capture)).resolves.toEqual({ kind: 'applied' })
      expect(fixture.quotaCalls).toHaveLength(2)
      expect(host.nextTurn).toHaveLength(shouldRun ? 1 : 0)
      expect(clock.timers).toHaveLength(shouldRun ? 0 : 1)
    } finally {
      await driver.dispose()
    }
  })

  it('Pause removes only the captured Session scheduled continuation', async () => {
    const fixture = runnerFixture({ shouldRun: false, waitMinutes: 5 })
    const first = fakeAgent()
    const second = fakeAgent('another-session')
    const timers: Array<{ cleared: boolean }> = []
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      retryDelaysMs: [0, 0],
      clock: {
        setTimeout() {
          const timer = { cleared: false }
          timers.push(timer)
          return timer
        },
        clearTimeout(handle) {
          (handle as { cleared: boolean }).cleared = true
        },
      },
    })
    observeActivated(driver, first)
    observeActivated(driver, second)
    await waitFor(() => timers.length === 2)

    await expect(driver.cancelQueued({
      agent: first.agent,
      session: first.agent.session,
    })).resolves.toEqual({ kind: 'applied' })
    expect(timers[0]?.cleared).toBe(true)
    expect(timers[1]?.cleared).toBe(false)
    expect(first.cancelCalls).toBe(0)
    expect(second.cancelCalls).toBe(0)
    await driver.dispose()
  })

  it('Pause removes only the captured Session queued reservation', async () => {
    const fixture = runnerFixture()
    const first = fakeAgent()
    const second = fakeAgent('another-session')
    const driver = new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      retryDelaysMs: [0, 0],
    })
    observeActivated(driver, first)
    observeActivated(driver, second)
    await waitFor(() => first.nextTurn.length === 1 && second.nextTurn.length === 1)

    await expect(driver.cancelQueued({
      agent: first.agent,
      session: first.agent.session,
    })).resolves.toEqual({ kind: 'applied' })
    expect(first.nextTurn).toHaveLength(0)
    expect(second.nextTurn).toHaveLength(1)
    expect(first.cancelCalls).toBe(0)
    expect(second.cancelCalls).toBe(0)
    await driver.dispose()
  })

  it('Pause drains the exact claimed Turn without probing, then Start admits under a fresh identity', async () => {
    let shouldRun = true
    const fixture = runnerFixture({ shouldRun: () => shouldRun })
    const host = fakeAgent()
    let turn = 0
    const newDriver = () => new LoopXContinuationDriver({ runner: fixture.runner, isLiveAgent: () => true,
      makeTurnInstanceId: () => `pause-turn-${++turn}`, retryDelaysMs: [0, 0] })
    const driver = newDriver()
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)
    const queued = host.nextTurn.shift() as UserMessage
    host.setStatus('running')
    driver.onInboxClaimed(host.agent, queued)

    // The Host has already committed goal-lifecycle stop before this receipt.
    shouldRun = false
    await expect(driver.cancelQueued({
      agent: host.agent,
      session: host.agent.session,
    })).resolves.toEqual({ kind: 'applied' })
    expect(host.cancelCalls).toBe(0)
    const decision = await driver.onPreStep(
      host.agent,
      [queued],
      new AbortController().signal,
      async () => ({ kind: 'enter', messages: [queued] }),
    )
    expect(decision.kind).toBe('enter')
    expect(fixture.quotaCalls).toHaveLength(1)
    expect(fixture.calls.filter(call => call.includes('resolve-agent-thread')))
      .toHaveLength(3)

    driver.onSessionEvent(host.agent, sessionEvent('user/message', queued))
    await expect(driver.cancelQueued({
      agent: host.agent,
      session: host.agent.session,
    })).resolves.toEqual({ kind: 'applied' })
    expect(host.cancelCalls).toBe(0)

    host.setStatus('idle')
    driver.onAgentStatus(host.agent, 'idle')
    await new Promise(resolve => setTimeout(resolve, 0))
    expect(fixture.quotaCalls).toHaveLength(1)
    expect(host.nextTurn).toHaveLength(0)
    await driver.dispose('replacement')
    expect(host.cancelCalls).toBe(0)

    const replacement = newDriver()
    try {
      replacement.observeAgent(host.agent)
      await new Promise(resolve => setTimeout(resolve, 0))
      expect(fixture.quotaCalls).toHaveLength(1)
      shouldRun = true
      await expect(replacement.evaluateActivatedSession({ agent: host.agent, session: host.agent.session }))
        .resolves.toEqual({ kind: 'applied' })
      expect(host.nextTurn[0]?.source).toMatchObject({ turnInstanceId: 'pause-turn-2' })
      expect(fixture.quotaCalls).toHaveLength(2)
    } finally { await replacement.dispose() }
  })

  it('Pause preserves a claimed turn when stop lands during its quota recheck', async () => {
    let shouldRun = true
    const base = runnerFixture({ shouldRun: () => shouldRun })
    let blockQuota = false
    let quotaStarted = false
    let releaseQuota: (() => void) | undefined
    const gate = new Promise<void>(resolve => { releaseQuota = resolve })
    const controlled: RunnerFixture = {
      ...base,
      runner: async (file, args, options) => {
        if (blockQuota && args.includes('should-run')) {
          quotaStarted = true
          await gate
        }
        return base.runner(file, args, options)
      },
    }
    const host = fakeAgent()
    const driver = new LoopXContinuationDriver({
      runner: controlled.runner,
      isLiveAgent: () => true,
      makeTurnInstanceId: () => 'turn-stable',
      retryDelaysMs: [0, 0],
    })
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)
    const queued = host.nextTurn.shift() as UserMessage
    host.setStatus('running')
    driver.onInboxClaimed(host.agent, queued)

    blockQuota = true
    const decision = driver.onPreStep(
      host.agent,
      [queued],
      new AbortController().signal,
      async () => ({ kind: 'enter', messages: [queued] }),
    )
    await waitFor(() => quotaStarted)
    shouldRun = false
    await driver.cancelQueued({ agent: host.agent, session: host.agent.session })
    releaseQuota?.()

    await expect(decision).resolves.toMatchObject({ kind: 'enter' })
    expect(base.quotaCalls).toHaveLength(2)
    expect(host.cancelCalls).toBe(0)
    await driver.dispose()
  })

  it('Pause preservation still rejects a claimed turn whose exact binding changed', async () => {
    let bindingStatus: 'bound' | 'missing' = 'bound'
    let shouldRun = true
    const fixture = runnerFixture({
      bindingStatus: () => bindingStatus,
      shouldRun: () => shouldRun,
    })
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)
    const queued = host.nextTurn.shift() as UserMessage
    host.setStatus('running')
    driver.onInboxClaimed(host.agent, queued)

    shouldRun = false
    bindingStatus = 'missing'
    await driver.cancelQueued({ agent: host.agent, session: host.agent.session })
    let nextCalls = 0
    const decision = await driver.onPreStep(
      host.agent,
      [queued],
      new AbortController().signal,
      async () => {
        nextCalls += 1
        return { kind: 'enter', messages: [queued] }
      },
    )

    expect(decision).toEqual({ kind: 'reject' })
    expect(nextCalls).toBe(0)
    expect(fixture.quotaCalls).toHaveLength(1)
    await driver.dispose()
    expect(host.cancelCalls).toBe(0)
  })
})

describe('plugin unload cause classification', () => {
  it('keeps cancellation ownership through an actual Cordis Fiber restart and removal', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const first = makeDriver(fixture)
    observeActivated(first, host)
    await waitFor(() => host.nextTurn.length === 1)
    const submitted = host.nextTurn.shift()!
    host.setStatus('running')
    first.onInboxClaimed(host.agent, submitted)
    await first.dispose('replacement')

    const ctx = new Context()
    ctx.reflect.provide('agents', {
      get: (id: string) => id === host.agent.id ? host.agent : undefined,
      list: () => [host.agent],
      withoutInitiator: (operation: () => Promise<unknown>) => operation(),
    } as never)
    ctx.reflect.provide('loopxBootstrap', { state: 'ready' })
    const observed = vi.spyOn(LoopXContinuationDriver.prototype, 'observeAgent')
    const fiber = ctx.plugin(applyDriver)
    try {
      await waitFor(() => observed.mock.calls.length === 1)
      await fiber.restart()
      await waitFor(() => observed.mock.calls.length === 2)
      expect(host.cancelCalls).toBe(0)
      await fiber.dispose()
      expect(host.cancelCalls).toBe(1)
    } finally {
      await fiber.dispose()
      observed.mockRestore()
    }
  })

  it.each([
    ['dsh-hmr module eviction', 'evict'],
    ['fiber restart', 'restart'],
  ] as const)('disposes the applied Driver for replacement on %s', async (_label, mode) => {
    const host = fakeAgent()
    const dispose = vi.spyOn(LoopXContinuationDriver.prototype, 'dispose')
    const runtime = appliedDriverRuntime(host.agent, false, { withFiber: true })
    try {
      await runtime.unloadFiber(mode)
      expect(dispose).toHaveBeenCalledExactlyOnceWith('replacement')
    } finally {
      dispose.mockRestore()
    }
  })

  it.each([
    ['direct fiber disposal', 'direct'],
    ['untyped legacy unload', 'plain'],
  ] as const)('disposes the applied Driver for removal on %s', async (_label, mode) => {
    const host = fakeAgent()
    const dispose = vi.spyOn(LoopXContinuationDriver.prototype, 'dispose')
    const runtime = appliedDriverRuntime(
      host.agent,
      false,
      mode === 'direct' ? { withFiber: true } : {},
    )
    try {
      if (mode === 'direct') await runtime.unloadFiber('direct')
      else await runtime.dispose()
      expect(dispose).toHaveBeenCalledExactlyOnceWith('removal')
    } finally {
      dispose.mockRestore()
    }
  })
})

describe('continuation Core command route parity', () => {
  function pinnedRouteDriver(
    fixture: ReturnType<typeof runnerFixture>,
    resolved: LoopXCommand,
    warnings: string[],
  ): LoopXContinuationDriver {
    return new LoopXContinuationDriver({
      runner: fixture.runner,
      isLiveAgent: () => true,
      makeTurnInstanceId: () => 'turn-stable',
      retryDelaysMs: [0, 0],
      resolveCommand: async () => resolved,
      warn: message => { warnings.push(message) },
    })
  }

  async function admittedQuotaAndHeartbeat(
    driver: LoopXContinuationDriver,
    host: FakeAgent,
  ): Promise<void> {
    observeActivated(driver, host)
    await waitFor(() => host.nextTurn.length === 1)
    await driver.dispose()
  }

  it('pins quota and heartbeat commands to the resolved single executable', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const warnings: string[] = []
    const driver = pinnedRouteDriver(fixture, {
      file: '/opt/pinned/loopx',
      prefix: [],
      skillCommand: '"$LOOPX_BIN"',
      version: 'loopx 2.4.0',
      candidate: 'configured-command',
      cliBin: '/opt/pinned/loopx',
    }, warnings)
    await admittedQuotaAndHeartbeat(driver, host)

    expect(fixture.quotaCalls.length).toBeGreaterThan(0)
    for (const argv of fixture.quotaCalls) {
      const flag = argv.indexOf('--cli-bin')
      expect(flag).toBeGreaterThanOrEqual(0)
      expect(argv[flag + 1]).toBe('/opt/pinned/loopx')
      // Core binds the global route only before the subcommand token.
      expect(flag).toBeLessThan(argv.indexOf('quota'))
    }
    expect(fixture.heartbeatArgv.length).toBeGreaterThan(0)
    for (const argv of fixture.heartbeatArgv) {
      const flags = argv
        .map((value, index) => (value === '--cli-bin' ? index : -1))
        .filter(index => index >= 0)
      // One global route binding plus the heartbeat-prompt option that feeds
      // the rendered task-body command prefixes.
      expect(flags).toHaveLength(2)
      expect(argv[flags[0]! + 1]).toBe('/opt/pinned/loopx')
      expect(flags[0]!).toBeLessThan(argv.indexOf('heartbeat-prompt'))
      expect(argv[flags[1]! + 1]).toBe('/opt/pinned/loopx')
      expect(flags[1]!).toBeGreaterThan(argv.indexOf('heartbeat-prompt'))
    }
    expect(warnings).toEqual([])
  })

  it('keeps bare loopx text and discloses once for a non-executable route', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const warnings: string[] = []
    const driver = pinnedRouteDriver(fixture, {
      file: '/opt/managed/python3',
      prefix: ['/opt/managed/loopx_cli.py'],
      skillCommand: "/opt/managed/python3 '/opt/managed/loopx_cli.py'",
      version: 'loopx 2.4.0',
      candidate: 'managed-launcher',
    }, warnings)
    await admittedQuotaAndHeartbeat(driver, host)

    for (const argv of [...fixture.quotaCalls, ...fixture.heartbeatArgv]) {
      expect(argv).not.toContain('--cli-bin')
    }
    const unpinned = warnings.filter(value => value.includes('cli_route_unpinned'))
    expect(unpinned).toHaveLength(1)
    expect(unpinned[0]).toContain('candidate=managed-launcher')
  })

  it('keeps a host-injected absolute executable pinned without the resolver field', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const warnings: string[] = []
    const injected = join(tmpdir(), 'injected', 'loopx')
    const driver = pinnedRouteDriver(fixture, {
      file: injected,
      prefix: [],
      skillCommand: 'loopx',
      version: 'loopx 2.4.0',
    }, warnings)
    await admittedQuotaAndHeartbeat(driver, host)

    // The injected file is exactly what the Driver spawns, so Core embeds it.
    expect(fixture.quotaCalls.length).toBeGreaterThan(0)
    for (const argv of fixture.quotaCalls) {
      expect(argv[argv.indexOf('--cli-bin') + 1]).toBe(injected)
    }
    expect(fixture.heartbeatArgv.length).toBeGreaterThan(0)
    for (const argv of fixture.heartbeatArgv) {
      expect(argv.filter(value => value === '--cli-bin')).toHaveLength(2)
      expect(argv[argv.indexOf('--cli-bin') + 1]).toBe(injected)
    }
    expect(warnings).toEqual([])
  })

  it.each([
    ['bare', 'loopx'],
    ['relative', join('bin', 'loopx')],
  ])('leaves a host-injected %s name unbound and discloses it once', async (_kind, file) => {
    // A name that depends on the caller's PATH or working directory is not a
    // file the Driver can hand to Core; it keeps Core's default route.
    const fixture = runnerFixture()
    const host = fakeAgent()
    const warnings: string[] = []
    const driver = pinnedRouteDriver(fixture, {
      file, prefix: [], skillCommand: file, version: 'loopx 2.4.0',
    }, warnings)
    await admittedQuotaAndHeartbeat(driver, host)

    for (const argv of [...fixture.quotaCalls, ...fixture.heartbeatArgv]) {
      expect(argv).not.toContain('--cli-bin')
    }
    expect(warnings.filter(value => value.includes('cli_route_unpinned'))).toHaveLength(1)
  })
})

describe('driver background-job wait ownership across jobId reuse (Issue #8532)', () => {
  it('prevents delayed t1/r1 settled, cancelled, failed, or bare replays from waking or clearing reused jobId on t2/r2', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    try {
      // Activate session and consume initial continuation evaluation so subsequent
      // evaluations come strictly from background-job settlement admission.
      observeActivated(driver, host)
      await waitFor(() => host.nextTurn.length === 1)
      driver.onInboxDiscarded(host.agent, host.nextTurn.shift()!)
      const baselineQuotaCalls = fixture.quotaCalls.length

      // 1) Register job 'j' for (t1, r1) and settle it.
      const firstBinding = driver.registerBackgroundJobWait(host.agent, {
        todoId: 't1',
        receiptId: 'r1',
        jobId: 'j',
      })
      expect(driver.evaluateBackgroundJobWait(host.agent, 't1', 'r1')).toMatchObject({
        action: 'wait_for_owned_job',
        shouldRun: false,
        blockingJobIds: ['j'],
      })

      const firstSettled = driver.settleBackgroundJobWait(host.agent, 'j', 'settled', {
        selectedTodoId: 't1',
        receiptId: 'r1',
      })
      expect(firstSettled).toMatchObject({
        action: 'run_now',
        shouldRun: true,
        blockingJobIds: [],
      })
      await waitFor(() => host.nextTurn.length === 1)
      driver.onInboxDiscarded(host.agent, host.nextTurn.shift()!)
      const afterFirstWakeQuotaCalls = fixture.quotaCalls.length
      expect(afterFirstWakeQuotaCalls).toBeGreaterThan(baselineQuotaCalls)

      // 2) Reuse the same jobId 'j' in the same session for (t2, r2).
      const secondBinding = driver.registerBackgroundJobWait(host.agent, {
        todoId: 't2',
        receiptId: 'r2',
        jobId: 'j',
      })
      expect(secondBinding.generation).toBeGreaterThan(firstBinding.generation)

      // 3) Replay delayed notifications carrying stale (t1, r1), stale generation, or bare context
      // across settled, cancelled, and failed outcomes — none may wake the driver or clear (t2, r2).
      for (const outcome of ['settled', 'cancelled', 'failed'] as const) {
        const replayByWork = driver.settleBackgroundJobWait(host.agent, 'j', outcome, {
          selectedTodoId: 't1',
          receiptId: 'r1',
        })
        expect(replayByWork.action).toBe('skip_duplicate_wakeup')
        expect(replayByWork.shouldRun).toBe(false)

        const replayByGen = driver.settleBackgroundJobWait(host.agent, 'j', outcome, {
          generation: firstBinding.generation,
        })
        expect(replayByGen.action).toBe('skip_duplicate_wakeup')
        expect(replayByGen.shouldRun).toBe(false)

        const mismatchedGenOnLiveWork = driver.settleBackgroundJobWait(host.agent, 'j', outcome, {
          selectedTodoId: 't2',
          receiptId: 'r2',
          generation: firstBinding.generation,
        })
        expect(mismatchedGenOnLiveWork.action).toBe('wait_for_owned_job')
        expect(mismatchedGenOnLiveWork.shouldRun).toBe(false)
        expect(mismatchedGenOnLiveWork.blockingJobIds).toEqual(['j'])

        const bareReplay = driver.settleBackgroundJobWait(host.agent, 'j', outcome)
        expect(bareReplay.action).toBe('skip_duplicate_wakeup')
        expect(bareReplay.shouldRun).toBe(false)
      }

      // Cross-session / unknown jobId notification must also not wake this session.
      const unownedWake = driver.settleBackgroundJobWait(host.agent, 'job-unowned', 'cancelled')
      expect(unownedWake.shouldRun).toBe(false)

      // Give microtasks a tick and verify zero spurious driver evaluations occurred.
      await new Promise<void>(resolve => setTimeout(resolve, 10))
      expect(fixture.quotaCalls.length).toBe(afterFirstWakeQuotaCalls)
      expect(host.nextTurn).toHaveLength(0)

      // Verify (t2, r2) remains actively waiting on 'j'.
      expect(driver.evaluateBackgroundJobWait(host.agent, 't2', 'r2')).toMatchObject({
        action: 'wait_for_owned_job',
        shouldRun: false,
        blockingJobIds: ['j'],
      })

      // 4) Deliver the genuine (t2, r2) notification -> unblocks and triggers exactly one wakeup.
      const secondSettled = driver.settleBackgroundJobWait(host.agent, 'j', 'settled', {
        selectedTodoId: 't2',
        receiptId: 'r2',
      })
      expect(secondSettled).toMatchObject({
        action: 'run_now',
        shouldRun: true,
        blockingJobIds: [],
      })
      await waitFor(() => host.nextTurn.length === 1)
      driver.onInboxDiscarded(host.agent, host.nextTurn.shift()!)
      const afterSecondWakeQuotaCalls = fixture.quotaCalls.length
      expect(afterSecondWakeQuotaCalls).toBeGreaterThan(afterFirstWakeQuotaCalls)
      expect(driver.evaluateBackgroundJobWait(host.agent, 't2', 'r2')).toMatchObject({
        action: 'run_now',
        shouldRun: true,
        blockingJobIds: [],
      })

      // Duplicate replay of (t2, r2) is suppressed and queues zero turns.
      const dupSecond = driver.settleBackgroundJobWait(host.agent, 'j', 'settled', {
        selectedTodoId: 't2',
        receiptId: 'r2',
      })
      expect(dupSecond.action).toBe('skip_duplicate_wakeup')
      expect(dupSecond.shouldRun).toBe(false)
      await new Promise<void>(resolve => setTimeout(resolve, 10))
      expect(fixture.quotaCalls.length).toBe(afterSecondWakeQuotaCalls)
      expect(host.nextTurn).toHaveLength(0)
    } finally {
      await driver.dispose()
    }
  })

  it.each([64, 65])(
    'keeps live t1/r1 wait blocked against generation-less replay after %i settlements on the same session and jobId',
    async priorSettlements => {
      const fixture = runnerFixture()
      const host = fakeAgent()
      const driver = makeDriver(fixture)
      try {
        observeActivated(driver, host)
        await waitFor(() => host.nextTurn.length === 1)
        driver.onInboxDiscarded(host.agent, host.nextTurn.shift()!)

        const firstBinding = driver.registerBackgroundJobWait(host.agent, {
          todoId: 't1',
          receiptId: 'r1',
          jobId: 'j',
        })
        expect(
          driver.settleBackgroundJobWait(host.agent, 'j', 'settled', {
            selectedTodoId: 't1',
            receiptId: 'r1',
          }).action,
        ).toBe('run_now')
        await waitFor(() => host.nextTurn.length === 1)
        driver.onInboxDiscarded(host.agent, host.nextTurn.shift()!)

        for (let i = 2; i <= priorSettlements; i += 1) {
          driver.registerBackgroundJobWait(host.agent, {
            todoId: `t-${i}`,
            receiptId: `r-${i}`,
            jobId: 'j',
          })
          // Note: settlements 2..65 use distinct todoId/receiptId BEFORE eviction occurs (history has <= 64 entries prior to shift on 65th),
          // exercising simplified generation-less notifications all the way through the 65th settlement!
          expect(
            driver.settleBackgroundJobWait(host.agent, 'j', 'settled', {
              selectedTodoId: `t-${i}`,
              receiptId: `r-${i}`,
            }).action,
          ).toBe('run_now')
          await waitFor(() => host.nextTurn.length === 1)
          driver.onInboxDiscarded(host.agent, host.nextTurn.shift()!)
        }

        const quotaBeforeLiveBind = fixture.quotaCalls.length
        const liveBinding = driver.registerBackgroundJobWait(host.agent, {
          todoId: 't1',
          receiptId: 'r1',
          jobId: 'j',
        })

        // Replaying the initial generation-less t1/r1 completion must NOT release or schedule the live wait.
        const replayNoGen = driver.settleBackgroundJobWait(host.agent, 'j', 'settled', {
          selectedTodoId: 't1',
          receiptId: 'r1',
        })
        expect(replayNoGen.action).toBe('skip_duplicate_wakeup')
        expect(replayNoGen.shouldRun).toBe(false)
        expect(replayNoGen.blockingJobIds).toEqual(['j'])

        // Explicit stale generation 1 must also not wake or clear the live wait.
        const replayGen1 = driver.settleBackgroundJobWait(host.agent, 'j', 'settled', {
          selectedTodoId: 't1',
          receiptId: 'r1',
          generation: firstBinding.generation,
        })
        expect(replayGen1.shouldRun).toBe(false)
        expect(replayGen1.blockingJobIds).toEqual(['j'])

        expect(driver.evaluateBackgroundJobWait(host.agent, 't1', 'r1')).toMatchObject({
          action: 'wait_for_owned_job',
          shouldRun: false,
          blockingJobIds: ['j'],
        })
        await new Promise<void>(resolve => setTimeout(resolve, 10))
        expect(fixture.quotaCalls.length).toBe(quotaBeforeLiveBind)
        expect(host.nextTurn).toHaveLength(0)

        // Exact current generation settles and schedules exactly once.
        const currentSettled = driver.settleBackgroundJobWait(host.agent, 'j', 'settled', {
          selectedTodoId: 't1',
          receiptId: 'r1',
          generation: liveBinding.generation,
        })
        expect(currentSettled).toMatchObject({
          action: 'run_now',
          shouldRun: true,
          blockingJobIds: [],
        })
        await waitFor(() => host.nextTurn.length === 1)
        driver.onInboxDiscarded(host.agent, host.nextTurn.shift()!)
        expect(fixture.quotaCalls.length).toBeGreaterThan(quotaBeforeLiveBind)
      } finally {
        await driver.dispose()
      }
    },
  )

  it('rejects generation-less and stale-generation completions when jobId is reused after onSessionStart replacement', async () => {
    const fixture = runnerFixture()
    const host = fakeAgent()
    const driver = makeDriver(fixture)
    try {
      observeActivated(driver, host)
      await waitFor(() => host.nextTurn.length === 1)
      driver.onInboxDiscarded(host.agent, host.nextTurn.shift()!)

      // 1) Register (t1, r1, j) in initial session (gen 1) and keep it live.
      const gen1 = driver.registerBackgroundJobWait(host.agent, {
        todoId: 't1',
        receiptId: 'r1',
        jobId: 'j',
      })
      expect(driver.evaluateBackgroundJobWait(host.agent, 't1', 'r1')).toMatchObject({
        action: 'wait_for_owned_job',
        shouldRun: false,
        blockingJobIds: ['j'],
      })

      // 2) Replace the session header while preserving agent.id, invoke onSessionStart,
      // confirm old wait is released, consume the new session's initial activation turn,
      // then re-register the same (t1, r1, j) (gen 2).
      host.replaceSession(undefined, [userSkillInvocationEvent()])
      driver.onSessionStart(host.agent)
      expect(driver.evaluateBackgroundJobWait(host.agent, 't1', 'r1')).toMatchObject({
        action: 'run_now',
        shouldRun: true,
        blockingJobIds: [],
      })
      await waitFor(() => host.nextTurn.length === 1)
      driver.onInboxDiscarded(host.agent, host.nextTurn.shift()!)

      const gen2 = driver.registerBackgroundJobWait(host.agent, {
        todoId: 't1',
        receiptId: 'r1',
        jobId: 'j',
      })
      expect(gen2.generation).toBeGreaterThan(gen1.generation)
      expect(driver.evaluateBackgroundJobWait(host.agent, 't1', 'r1')).toMatchObject({
        action: 'wait_for_owned_job',
        shouldRun: false,
        blockingJobIds: ['j'],
      })
      const quotaBeforeReplays = fixture.quotaCalls.length

      // 3) Stale generation 1 and delayed generation-less notifications (both bare and work-scoped)
      // must NOT release or schedule the new session's live wait.
      const staleGen1 = driver.settleBackgroundJobWait(host.agent, 'j', 'settled', {
        selectedTodoId: 't1',
        receiptId: 'r1',
        generation: gen1.generation,
      })
      expect(staleGen1.shouldRun).toBe(false)
      expect(staleGen1.blockingJobIds).toEqual(['j'])

      const bareNoGen = driver.settleBackgroundJobWait(host.agent, 'j', 'settled')
      expect(bareNoGen.action).toBe('skip_duplicate_wakeup')
      expect(bareNoGen.shouldRun).toBe(false)
      expect(bareNoGen.blockingJobIds).toEqual(['j'])

      const scopedNoGen = driver.settleBackgroundJobWait(host.agent, 'j', 'settled', {
        selectedTodoId: 't1',
        receiptId: 'r1',
      })
      expect(scopedNoGen.action).toBe('skip_duplicate_wakeup')
      expect(scopedNoGen.shouldRun).toBe(false)
      expect(scopedNoGen.blockingJobIds).toEqual(['j'])

      expect(driver.evaluateBackgroundJobWait(host.agent, 't1', 'r1')).toMatchObject({
        action: 'wait_for_owned_job',
        shouldRun: false,
        blockingJobIds: ['j'],
      })
      await new Promise<void>(resolve => setTimeout(resolve, 10))
      expect(fixture.quotaCalls.length).toBe(quotaBeforeReplays)
      expect(host.nextTurn).toHaveLength(0)

      // 4) Current generation 2 settles cleanly and wakes the driver once.
      const settledGen2 = driver.settleBackgroundJobWait(host.agent, 'j', 'settled', {
        selectedTodoId: 't1',
        receiptId: 'r1',
        generation: gen2.generation,
      })
      expect(settledGen2).toMatchObject({
        action: 'run_now',
        shouldRun: true,
        blockingJobIds: [],
      })
      await waitFor(() => host.nextTurn.length === 1)
      driver.onInboxDiscarded(host.agent, host.nextTurn.shift()!)
      expect(fixture.quotaCalls.length).toBeGreaterThan(quotaBeforeReplays)
      expect(driver.evaluateBackgroundJobWait(host.agent, 't1', 'r1')).toMatchObject({
        action: 'run_now',
        shouldRun: true,
        blockingJobIds: [],
      })
    } finally {
      await driver.dispose()
    }
  })
})

describe.skipIf(process.platform === 'win32')(
  'continuation Core command route parity through the real resolver',
  () => {
    it('pins the PATH-resolved executable the resolver probed', async () => {
      const dir = mkdtempSync(join(tmpdir(), 'dsh-cli-parity-'))
      const pinned = join(dir, 'loopx')
      writeFileSync(pinned, '#!/bin/sh\nexit 0\n', { mode: 0o755 })
      try {
        const fixture = runnerFixture()
        const host = fakeAgent()
        const driver = new LoopXContinuationDriver({
          runner: fixture.runner,
          isLiveAgent: () => true,
          makeTurnInstanceId: () => 'turn-stable',
          retryDelaysMs: [0, 0],
          resolveCommand: signal => resolveLoopXCommand({
            runner: fixture.runner,
            signal,
            env: { PATH: dir },
          }),
        })
        observeActivated(driver, host)
        await waitFor(() => host.nextTurn.length === 1)
        await driver.dispose()

        const quotaArgv = fixture.quotaCalls[0] as string[]
        const quotaFlag = quotaArgv.indexOf('--cli-bin')
        expect(quotaFlag).toBeGreaterThanOrEqual(0)
        expect(quotaArgv[quotaFlag + 1]).toBe(pinned)
        const heartbeatArgv = fixture.heartbeatArgv[0] as string[]
        expect(heartbeatArgv.filter(value => value === '--cli-bin')).toHaveLength(2)
        expect(heartbeatArgv[heartbeatArgv.indexOf('--cli-bin') + 1]).toBe(pinned)
      } finally {
        rmSync(dir, { recursive: true, force: true })
      }
    }, 15_000)
  },
)

describe.skipIf(process.platform === 'win32')('route binding across working directories', () => {
  // One LoopX-shaped script per working directory; each reports its own
  // absolute path on stderr so every stage records the executable that ran.
  function writeLoopxFixture(directory: string): string {
    const binDirectory = join(directory, 'bin')
    mkdirSync(binDirectory, { recursive: true })
    const file = join(binDirectory, 'loopx')
    writeFileSync(file, [
      '#!/bin/sh',
      'self=$(cd "$(dirname "$0")" && pwd)/$(basename "$0")',
      'echo "SELF=$self" >&2',
      'case "$*" in',
      "  *'--version'*) echo 'loopx 2.4.0';;",
      "  *'resolve-agent-thread'*) echo '{\"ok\":true,\"schema_version\":\"loopx_thread_agent_binding_resolution_v0\",\"host_surface\":\"deepseek-harness-native\",\"thread_id\":\"session-fixture\",\"status\":\"bound\",\"goal_id\":\"goal-fixture\",\"agent_id\":\"agent-fixture\",\"matches\":[{\"goal_id\":\"goal-fixture\",\"agent_id\":\"agent-fixture\"}]}';;",
      "  *'should-run'*) echo '{\"ok\":true,\"mode\":\"should-run\",\"goal_id\":\"goal-fixture\",\"should_run\":true,\"agent_identity\":{\"agent_id\":\"agent-fixture\",\"registered\":true},\"heartbeat_receipt\":{\"schema_version\":\"heartbeat_quota_receipt_v0\",\"turn_instance_id\":\"turn-stable\",\"status\":\"committed\"},\"scheduler_hint\":{\"action\":\"run_now\"}}';;",
      "  *'heartbeat-prompt'*) echo '{\"ok\":true,\"schema_version\":\"heartbeat_agent_input_v1\",\"goal_id\":\"goal-fixture\",\"agent_id\":\"agent-fixture\",\"turn_instance_id\":\"turn-stable\",\"task_body\":\"LOOPX_TURN=turn-stable Continue through the authoritative LoopX workflow.\"}';;",
      'esac',
      '',
    ].join('\n'), { mode: 0o755 })
    return file
  }

  function selfPaths(stderr: string): string[] {
    return stderr
      .split('\n')
      .filter(line => line.startsWith('SELF='))
      .map(line => line.slice('SELF='.length))
  }

  async function runRouteMatrix(
    pathEntries: string[],
    expectedLoopx: string,
    resolveCwd: string,
  ): Promise<void> {
    const root = mkdtempSync(join(tmpdir(), 'dsh-route-matrix-'))
    const projectDir = join(root, 'project')
    const agentDir = join(root, 'agent')
    for (const directory of [projectDir, agentDir]) {
      // Decoy installs the PATH must never select once the route is bound.
      writeLoopxFixture(directory)
    }
    const searchEnv = { PATH: pathEntries.join(delimiter) }
    const originalCwd = process.cwd()
    const spawned: string[] = []
    const runner: FileRunner = (file, args, options) => runFile(file, args, {
      ...options,
      env: { ...options.env, ...searchEnv },
    }).then(result => {
      spawned.push(...selfPaths(result.stderr))
      return result
    })
    try {
      process.chdir(resolveCwd)
      // Stage 1: the version probe runs from the host working directory.
      const resolved = await resolveLoopXCommand({ runner, env: searchEnv })
      expect(resolved.candidate).toBe('path-loopx')
      expect(resolved.cliBin).toBeDefined()
      expect(isAbsolute(resolved.cliBin as string)).toBe(true)
      expect(resolved.cliBin).toBe(expectedLoopx)

      // Stage 2: driver admission spawns from the Session working directory.
      const host = fakeAgent(sessionId, projectDir)
      const admissionWarnings: string[] = []
      const driver = new LoopXContinuationDriver({
        runner,
        isLiveAgent: () => true,
        makeTurnInstanceId: () => 'turn-stable',
        retryDelaysMs: [0, 0],
        resolveCommand: async () => resolved,
        warn: message => { admissionWarnings.push(message) },
      })
      observeActivated(driver, host)
      // Real subprocess admission needs a wall-clock budget, not microtask polls.
      for (let attempt = 0; attempt < 400 && host.nextTurn.length === 0; attempt += 1) {
        await new Promise<void>(resolve => setTimeout(resolve, 10))
      }
      expect([...admissionWarnings, `spawned=${spawned.length}`]).toEqual([`spawned=${spawned.length}`])
      expect(host.nextTurn).toHaveLength(1)
      await driver.dispose()
      expect(spawned.length).toBeGreaterThan(3)
      expect(new Set(spawned)).toEqual(new Set([expectedLoopx]))

      // Stage 3: the Core-rendered route executes in the agent directory.
      const route = resolved.cliBin as string
      const rendered = `${route} --cli-bin ${route} --format json quota should-run --goal-id goal-fixture`
      const executed = await runFile('/bin/sh', ['-c', rendered], {
        cwd: agentDir,
        env: searchEnv,
      })
      expect(selfPaths(executed.stderr)).toEqual([expectedLoopx])
    } finally {
      process.chdir(originalCwd)
      rmSync(root, { recursive: true, force: true })
    }
  }

  it('binds probe, admission, and rendered execution to one executable through relative PATH entries', async () => {
    const hostDir = mkdtempSync(join(tmpdir(), 'dsh-route-host-'))
    try {
      const hostLoopx = realpathSync(writeLoopxFixture(hostDir))
      await runRouteMatrix(['bin', '/usr/bin', '/bin'], hostLoopx, hostDir)
    } finally {
      rmSync(hostDir, { recursive: true, force: true })
    }
  }, 20_000)

  it('keeps the same single executable when PATH entries are absolute', async () => {
    // Control group: absolute PATH entries resist the per-cwd decoy installs,
    // and an explicit absolute entry stays bound exactly as written.
    const hostDir = mkdtempSync(join(tmpdir(), 'dsh-route-host-'))
    try {
      const hostLoopx = writeLoopxFixture(hostDir)
      await runRouteMatrix([join(hostDir, 'bin'), '/usr/bin', '/bin'], hostLoopx, tmpdir())
    } finally {
      rmSync(hostDir, { recursive: true, force: true })
    }
  }, 20_000)
})
