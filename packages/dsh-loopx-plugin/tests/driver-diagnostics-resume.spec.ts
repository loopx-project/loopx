import { randomUUID } from 'node:crypto'
import {
  chmod,
  mkdir,
  mkdtemp,
  readFile,
  rm,
  stat,
  writeFile,
} from 'node:fs/promises'
import { homedir, tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Context } from '@deepseek-ai/cordis'
import type { Agent, AgentStatus } from '@deepseek-ai/dsh-agent'
import { SessionSeq } from '@deepseek-ai/dsh-session'
import type { SessionEvent, SessionId, UserMessage } from '@deepseek-ai/dsh-session'
import type { FileRunner } from '../src/cli.ts'
import {
  apply as applyDriver,
  LoopXContinuationDriver,
} from '../src/driver.ts'
import type {
  HostSessionController,
  HostSessionQuery,
} from '../src/driver.ts'
import {
  DriverDiagnosticsWriter,
  resolveDshHome,
} from '../src/driver-diagnostics.ts'
import type { DriverDiagnosticsIo } from '../src/driver-diagnostics.ts'
import {
  errorPauseFallbackFile,
  errorPauseFile,
} from '../src/driver-error-pause.ts'

const GOAL_ID = 'goal-diag-resume'
const AGENT_ID = 'agent-diag-resume'
const UNVERIFIED_PAUSE_SYMBOL = Symbol.for('loopx.dsh.unverified-error-pause.v1')

interface TestSessionFixture {
  readonly agent: Agent
  readonly session: Agent['session']
  readonly nextTurn: UserMessage[]
  readonly nextStep: UserMessage[]
  appendEvent(event: SessionEvent): void
  setStatus(status: AgentStatus): void
}

function makeSkillInvocationEvent(seq = 1): SessionEvent {
  return {
    type: 'user/message',
    seq: SessionSeq(seq),
    time: 1,
    data: {
      id: randomUUID(),
      role: 'user',
      content: [{ type: 'text', text: 'Loaded loopx.' }],
      source: { kind: 'skill-invocation', name: 'loopx', form: 'instructions' },
    },
  } as unknown as SessionEvent
}

function makeUserEvent(seq: number, text = 'continue'): SessionEvent {
  return {
    type: 'user/message',
    seq: SessionSeq(seq),
    time: seq,
    data: {
      id: randomUUID(),
      role: 'user',
      content: [{ type: 'text', text }],
      source: { kind: 'user' },
    },
  } as unknown as SessionEvent
}

function makeTurnEndEvent(
  seq: number,
  reason: 'completed' | 'aborted' | 'max-tokens' | 'error',
): SessionEvent {
  return {
    type: 'turn/end',
    seq: SessionSeq(seq),
    time: seq,
    data: {
      turn: 0,
      reason: { kind: reason },
    },
  } as unknown as SessionEvent
}

function makeGoalChangeEvent(seq: number, phase: 'active' | 'paused'): SessionEvent {
  return {
    type: 'goal/change',
    seq: SessionSeq(seq),
    time: seq,
    data: {
      goal: { phase },
    },
  } as unknown as SessionEvent
}

function makeTestAgent(
  id: string,
  options: {
    readonly cwd?: string
    readonly headerId?: string
    readonly origin?: string
    readonly events?: SessionEvent[]
    readonly status?: AgentStatus
  } = {},
): TestSessionFixture {
  const nextTurn: UserMessage[] = []
  const nextStep: UserMessage[] = []
  let status: AgentStatus = options.status ?? 'idle'
  const sessionEvents: SessionEvent[] = [...(options.events ?? [])]
  const session = {
    id: id as SessionId,
    header: {
      version: 0,
      id: (options.headerId ?? id) as SessionId,
      createdAt: 1,
      cwd: options.cwd ?? '/fixture/project',
      seedLength: 0,
      ...(options.origin !== undefined ? { origin: options.origin } : {}),
    },
    snapshotEvents: () => [...sessionEvents],
    surface: { nodes: [] as never[] },
  } as unknown as Agent['session']

  const inbox = {
    nextTurn,
    nextStep,
    get hasPending() { return nextTurn.length > 0 || nextStep.length > 0 },
    remove(messageId: UserMessage['id']) {
      for (const queue of [nextStep, nextTurn]) {
        const index = queue.findIndex(item => item.id === messageId)
        if (index >= 0) {
          queue.splice(index, 1)
          return true
        }
      }
      return false
    },
  }

  const agent = {
    id: id as SessionId,
    options: {},
    session,
    inbox,
    get status() { return status },
    followup(message: UserMessage) { nextTurn.push(message) },
    send(message: UserMessage, queue: 'next-step' | 'next-turn' = 'next-turn') {
      if (queue === 'next-step') nextStep.push(message)
      else nextTurn.push(message)
    },
    cancel() {},
    whenIdle: () => Promise.resolve(),
    runMaintenance<T>(operation: (signal: AbortSignal) => Promise<T>): Promise<T> {
      return operation(new AbortController().signal)
    },
  } as unknown as Agent

  return {
    agent,
    session,
    nextTurn,
    nextStep,
    appendEvent(event) { sessionEvents.push(event) },
    setStatus(nextStatus) { status = nextStatus },
  }
}

function makeRunner(options: {
  readonly shouldRun?: boolean
  readonly bindingStatus?: (threadId: string, callIndex: number) => 'bound' | 'missing' | 'changed'
  readonly lifecycleState?: (goalId: string) => 'active' | 'stopped' | 'fault'
} = {}): FileRunner {
  const bindingCalls = new Map<string, number>()
  return async (_file, args) => {
    if (args.at(-1) === '--version') {
      return { exitCode: 0, stdout: 'loopx 2.4.0\n', stderr: '' }
    }
    if (args.includes('resolve-agent-thread')) {
      const threadId = args[args.indexOf('--thread-id') + 1] ?? ''
      const seen = bindingCalls.get(threadId) ?? 0
      bindingCalls.set(threadId, seen + 1)
      const mode = options.bindingStatus?.(threadId, seen) ?? 'bound'
      if (mode === 'missing') {
        return {
          exitCode: 0,
          stdout: JSON.stringify({
            schema_version: 'loopx_thread_agent_binding_resolution_v0',
            ok: true,
            status: 'missing',
            host_surface: 'deepseek-harness-native',
            thread_id: threadId,
            goal_id: null,
            agent_id: null,
            matches: [],
          }),
          stderr: '',
        }
      }
      const boundAgent = mode === 'changed' ? `${AGENT_ID}-other` : AGENT_ID
      return {
        exitCode: 0,
        stdout: JSON.stringify({
          schema_version: 'loopx_thread_agent_binding_resolution_v0',
          ok: true,
          status: 'bound',
          host_surface: 'deepseek-harness-native',
          thread_id: threadId,
          goal_id: GOAL_ID,
          agent_id: boundAgent,
          matches: [{ goal_id: GOAL_ID, agent_id: boundAgent }],
        }),
        stderr: '',
      }
    }
    if (args.includes('goal-lifecycle')) {
      const goalId = args[args.indexOf('--goal-id') + 1] ?? GOAL_ID
      const state = options.lifecycleState?.(goalId) ?? 'active'
      if (state === 'fault') {
        return { exitCode: 1, stdout: '', stderr: 'lifecycle unavailable' }
      }
      return {
        exitCode: 0,
        stdout: JSON.stringify({
          schema_version: 'loopx_goal_activation_transition_v1',
          goal_id: goalId,
          ok: true,
          dry_run: true,
          execute: false,
          written: false,
          partial_write: false,
          before_state: state,
          after_state: 'stopped',
          changed: state === 'active',
          readback: {
            schema_version: 'loopx_goal_activation_readback_v1',
            status: state === 'active' ? 'not_executed' : 'not_required',
            verified: state === 'stopped',
          },
        }),
        stderr: '',
      }
    }
    if (args.includes('quota') && args.includes('should-run')) {
      const turnInstanceId = args[args.indexOf('--turn-instance-id') + 1] ?? 'turn-1'
      const shouldRun = options.shouldRun ?? true
      return {
        exitCode: shouldRun ? 0 : 1,
        stdout: JSON.stringify({
          ok: true,
          mode: 'should-run',
          goal_id: GOAL_ID,
          should_run: shouldRun,
          effective_action: shouldRun ? 'run_next_turn' : 'wait_for_human',
          agent_identity: {
            agent_id: AGENT_ID,
            registered: true,
          },
          ...(shouldRun
            ? {
                heartbeat_receipt: {
                  schema_version: 'heartbeat_quota_receipt_v0',
                  turn_instance_id: turnInstanceId,
                  status: 'committed',
                },
                scheduler_hint: { action: 'run_now' },
              }
            : {
                scheduler_hint: {
                  action: 'stop_until_explicit_resume',
                  unchanged_poll: { local_scheduler: 'stop' },
                },
              }),
        }),
        stderr: '',
      }
    }
    if (args.includes('heartbeat-prompt')) {
      const turnInstanceId = args[args.indexOf('--turn-instance-id') + 1] ?? 'turn-1'
      return {
        exitCode: 0,
        stdout: JSON.stringify({
          ok: true,
          schema_version: 'heartbeat_agent_input_v1',
          goal_id: GOAL_ID,
          agent_id: AGENT_ID,
          turn_instance_id: turnInstanceId,
          task_body: `LOOPX_TURN=${turnInstanceId}\nAdvance the active Todo.`,
        }),
        stderr: '',
      }
    }
    throw new Error(`Unexpected CLI args: ${args.join(' ')}`)
  }
}

async function readDiagnosticRecords(home: string): Promise<Record<string, unknown>[]> {
  const raw = await readFile(join(home, 'logs', 'dsh-loopx-driver.jsonl'), 'utf8')
  return raw.trim().split('\n').filter(Boolean).map(line => JSON.parse(line) as Record<string, unknown>)
}

async function waitFor(predicate: () => boolean): Promise<void> {
  for (let attempt = 0; attempt < 200; attempt += 1) {
    if (predicate()) return
    await new Promise<void>(resolvePromise => setTimeout(resolvePromise, 5))
  }
  throw new Error('condition was not reached')
}

function clearInProcessUnverifiedPauseLatch(): void {
  const latchHost = globalThis as typeof globalThis & {
    [UNVERIFIED_PAUSE_SYMBOL]?: Map<string, unknown>
  }
  latchHost[UNVERIFIED_PAUSE_SYMBOL]?.clear()
}

describe('DSH driver diagnostics and restart resume (#9299)', () => {
  const tempDirs: string[] = []
  const restoredModes: Array<{ path: string; mode: number }> = []

  async function makeTempHome(prefix = 'dsh-diag-resume-'): Promise<string> {
    const dir = await mkdtemp(join(tmpdir(), prefix))
    tempDirs.push(dir)
    return dir
  }

  afterEach(async () => {
    vi.unstubAllEnvs()
    clearInProcessUnverifiedPauseLatch()
    while (restoredModes.length > 0) {
      const entry = restoredModes.pop()!
      await chmod(entry.path, entry.mode).catch(() => {})
    }
    while (tempDirs.length > 0) {
      const dir = tempDirs.pop()!
      await rm(dir, { recursive: true, force: true })
    }
  })

  it('expands DSH_HOME consistently for unset, tilde, and explicit paths', () => {
    vi.stubEnv('DSH_HOME', undefined)
    expect(resolveDshHome()).toBe(resolve(homedir(), '.dsh'))

    vi.stubEnv('DSH_HOME', '~')
    expect(resolveDshHome()).toBe(resolve(homedir()))

    vi.stubEnv('DSH_HOME', '~/.custom-dsh')
    expect(resolveDshHome()).toBe(resolve(join(homedir(), '.custom-dsh')))

    vi.stubEnv('DSH_HOME', '~\\.win-dsh')
    expect(resolveDshHome()).toBe(resolve(join(homedir(), '.win-dsh')))
  })

  it('preserves zero-I/O passive boundary for unactivated Sessions even under slow disk I/O', async () => {
    const home = await makeTempHome()
    const ioCalls: string[] = []
    const slowIo: DriverDiagnosticsIo = {
      async stat(path) {
        ioCalls.push(`stat:${path}`)
        await new Promise(resolvePromise => setTimeout(resolvePromise, 80))
        return undefined
      },
      async mkdir(path) {
        ioCalls.push(`mkdir:${path}`)
        await new Promise(resolvePromise => setTimeout(resolvePromise, 80))
      },
      async rename(from, to) {
        ioCalls.push(`rename:${from}->${to}`)
        await new Promise(resolvePromise => setTimeout(resolvePromise, 80))
      },
      async appendFile(_path, data) {
        ioCalls.push(`append:${data.trim()}`)
        await new Promise(resolvePromise => setTimeout(resolvePromise, 80))
      },
    }

    const driver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      runner: makeRunner(),
      diagnosticHome: home,
      diagnosticsIo: slowIo,
      retryDelaysMs: [0, 0],
    })
    // Wait for initial driver_start flush so ioCalls cleanly reflects only passive session work.
    await driver.flushDiagnostics()
    const callsAfterStart = ioCalls.length

    const passive = makeTestAgent('passive-unactivated')
    const startedAt = performance.now()
    driver.observeAgent(passive.agent)
    driver.onSessionStart(passive.agent)
    driver.onAgentStatus(passive.agent, 'idle')
    driver.onSessionEvent(passive.agent, makeUserEvent(1, 'hello'))
    driver.onSessionEvent(passive.agent, makeTurnEndEvent(2, 'completed'))
    const elapsedMs = performance.now() - startedAt

    await driver.flushDiagnostics()
    expect(elapsedMs).toBeLessThan(20)
    expect(ioCalls.length).toBe(callsAfterStart)
    expect(passive.nextTurn).toHaveLength(0)

    await driver.dispose()
  })

  it('keeps activated callbacks non-blocking under slow async disk I/O and writes ordered JSONL', async () => {
    const home = await makeTempHome()
    const writtenLines: string[] = []
    const slowIo: DriverDiagnosticsIo = {
      async stat() {
        await new Promise(resolvePromise => setTimeout(resolvePromise, 50))
        return writtenLines.length === 0 ? undefined : { size: writtenLines.join('').length }
      },
      async mkdir() {
        await new Promise(resolvePromise => setTimeout(resolvePromise, 50))
      },
      async rename() {},
      async appendFile(_path, data) {
        await new Promise(resolvePromise => setTimeout(resolvePromise, 50))
        writtenLines.push(data)
      },
    }

    const host = makeTestAgent('active-slow-io', { events: [makeSkillInvocationEvent(1)] })
    const driver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      runner: makeRunner({ shouldRun: true }),
      diagnosticHome: home,
      diagnosticsIo: slowIo,
      makeTurnInstanceId: () => 'turn-slow-io',
      retryDelaysMs: [0, 0],
    })

    const startedAt = performance.now()
    driver.observeAgent(host.agent)
    const elapsedMs = performance.now() - startedAt
    expect(elapsedMs).toBeLessThan(20)

    await waitFor(() => host.nextTurn.length === 1)
    await driver.dispose()

    const records = writtenLines.map(line => JSON.parse(line) as Record<string, unknown>)
    const kinds = records.map(entry => entry.kind)
    expect(kinds).toContain('driver_start')
    expect(kinds).toContain('observe')
    expect(kinds).toContain('plan')
    expect(kinds).toContain('queued')
    expect(kinds).toContain('driver_dispose')
    expect(kinds.indexOf('driver_start')).toBeLessThan(kinds.indexOf('observe'))
    expect(kinds.indexOf('observe')).toBeLessThan(kinds.indexOf('plan'))
    expect(kinds.indexOf('plan')).toBeLessThan(kinds.indexOf('queued'))
    expect(kinds.indexOf('queued')).toBeLessThan(kinds.indexOf('driver_dispose'))
  })

  it('bounds the async diagnostic queue under burst load and reports dropped counts', async () => {
    const home = await makeTempHome()
    let releaseFirstWrite!: () => void
    const firstWriteGate = new Promise<void>(resolvePromise => {
      releaseFirstWrite = resolvePromise
    })
    let firstBlocked = false
    const appended: Record<string, unknown>[] = []
    const blockedIo: DriverDiagnosticsIo = {
      async stat() { return { size: 0 } },
      async mkdir() {},
      async rename() {},
      async appendFile(_path, data) {
        if (!firstBlocked) {
          firstBlocked = true
          await firstWriteGate
        }
        appended.push(JSON.parse(data) as Record<string, unknown>)
      },
    }

    const writer = new DriverDiagnosticsWriter({
      home,
      io: blockedIo,
      maxQueueEntries: 3,
    })

    // First entry immediately begins draining (blocked on firstWriteGate), next 3 fill queue,
    // remaining 4 are dropped without throwing.
    for (let index = 0; index < 8; index += 1) {
      writer.log('burst', 'sess-burst', { index })
    }
    releaseFirstWrite()
    await writer.flush()

    // One follow-up entry after drain surfaces the exact dropped count.
    writer.log('after_burst', 'sess-burst', {})
    await writer.flush()

    expect(appended.map(entry => entry.kind)).toEqual(['burst', 'burst', 'burst', 'burst', 'after_burst'])
    expect(appended.at(-1)?.dropped).toBe(4)
  })

  it('rotates the diagnostics JSONL at maxBytes and survives unwritable home recovery', async () => {
    const root = await makeTempHome('dsh-diag-rotate-')
    const blockedHome = join(root, 'blocked-home')
    await writeFile(blockedHome, 'not a directory', 'utf8')

    // Initially blocked DSH home must not stop Driver admission or throw.
    const host = makeTestAgent('sess-recovery', { events: [makeSkillInvocationEvent(1)] })
    const driver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      runner: makeRunner({ shouldRun: true }),
      diagnosticHome: blockedHome,
      diagnosticMaxBytes: 220,
      makeTurnInstanceId: () => 'turn-recover',
      retryDelaysMs: [0, 0],
    })
    driver.observeAgent(host.agent)
    await waitFor(() => host.nextTurn.length === 1)
    await driver.flushDiagnostics()

    // Replace blocking file with a real writable directory; subsequent logs write & rotate.
    await rm(blockedHome, { force: true })
    await mkdir(blockedHome, { recursive: true })
    await driver.dispose()

    const logFile = join(blockedHome, 'logs', 'dsh-loopx-driver.jsonl')
    const recordsAfterRecovery = await readDiagnosticRecords(blockedHome)
    expect(recordsAfterRecovery.some(entry => entry.kind === 'driver_dispose')).toBe(true)

    // Verify 0o600 permissions and rotation to .1 when exceeding maxBytes.
    const logStat = await stat(logFile)
    expect(logStat.mode & 0o777).toBe(0o600)

    const rotatingWriter = new DriverDiagnosticsWriter({
      home: blockedHome,
      maxBytes: 200,
    })
    for (let index = 0; index < 6; index += 1) {
      rotatingWriter.log('rotate_check', 'sess-rotate', { seq: index, note: 'x'.repeat(40) })
    }
    await rotatingWriter.flush()
    const rotatedArchive = await readFile(`${logFile}.1`, 'utf8')
    const activeLog = await readFile(logFile, 'utf8')
    expect(rotatedArchive.trim().length).toBeGreaterThan(0)
    expect(activeLog.trim().length).toBeGreaterThan(0)
    expect(Buffer.byteLength(activeLog)).toBeLessThanOrEqual(200)
  })

  it('logs exact not_ready blockers with 60s dedup and yields while native DSH goal is active', async () => {
    const home = await makeTempHome()
    let now = 1_000_000
    const writer = new DriverDiagnosticsWriter({
      home,
      now: () => now,
      notReadyIntervalMs: 60_000,
    })
    writer.log('not_ready', 'sess-dedup', { blockers: ['status:running'] })
    now += 10_000
    writer.log('not_ready', 'sess-dedup', { blockers: ['status:running'] })
    now += 10_000
    writer.log('not_ready', 'sess-dedup', { blockers: ['status:running', 'inbox_pending'] })
    now += 65_000
    writer.log('not_ready', 'sess-dedup', { blockers: ['status:running', 'inbox_pending'] })
    await writer.flush()

    const dedupRecords = await readDiagnosticRecords(home)
    expect(dedupRecords).toHaveLength(3)
    expect(dedupRecords[0]?.blockers).toEqual(['status:running'])
    expect(dedupRecords[1]?.blockers).toEqual(['status:running', 'inbox_pending'])
    expect(dedupRecords[2]?.blockers).toEqual(['status:running', 'inbox_pending'])

    // Native DSH goal active pauses automatic LoopX continuation; switching to paused resumes it.
    const nativeHome = await makeTempHome()
    const host = makeTestAgent('sess-native-goal', {
      events: [makeSkillInvocationEvent(1), makeGoalChangeEvent(2, 'active')],
    })
    const driver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      runner: makeRunner({ shouldRun: true }),
      diagnosticHome: nativeHome,
      makeTurnInstanceId: () => 'turn-after-native-goal',
      retryDelaysMs: [0, 0],
    })
    driver.observeAgent(host.agent)
    await driver.flushDiagnostics()
    expect(host.nextTurn).toHaveLength(0)

    const pausedEvent = makeGoalChangeEvent(3, 'paused')
    host.appendEvent(pausedEvent)
    driver.onSessionEvent(host.agent, pausedEvent)
    await waitFor(() => host.nextTurn.length === 1)
    await driver.dispose()

    const nativeRecords = await readDiagnosticRecords(nativeHome)
    expect(nativeRecords.some(entry =>
      entry.kind === 'not_ready'
      && Array.isArray(entry.blockers)
      && entry.blockers.includes('native_goal_active'),
    )).toBe(true)
    expect(nativeRecords.some(entry => entry.kind === 'queued')).toBe(true)
  })

  it('bounds cold-start restart resume to 32 sessions, skips ineligible sessions with typed reasons, and loads only eligible ones', async () => {
    const home = await makeTempHome()
    const eligible = makeTestAgent('sess-eligible', { events: [makeSkillInvocationEvent(1)] })
    const alreadyLive = makeTestAgent('sess-already-live', { events: [makeSkillInvocationEvent(1)] })
    const mismatch = makeTestAgent('sess-mismatch', {
      headerId: 'sess-other-id',
      events: [makeSkillInvocationEvent(1)],
    })
    const subagent = makeTestAgent('sess-subagent', {
      origin: 'subagent',
      events: [makeSkillInvocationEvent(1)],
    })
    const notActivated = makeTestAgent('sess-unactivated', { events: [makeUserEvent(1)] })
    const nativeGoal = makeTestAgent('sess-native-active', {
      events: [makeSkillInvocationEvent(1), makeGoalChangeEvent(2, 'active')],
    })
    const historyErrored = makeTestAgent('sess-history-error', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'aborted')],
    })
    const noBinding = makeTestAgent('sess-no-binding', { events: [makeSkillInvocationEvent(1)] })
    const coreStopped = makeTestAgent('sess-core-stopped', { events: [makeSkillInvocationEvent(1)] })
    const lifecycleFault = makeTestAgent('sess-lifecycle-fault', { events: [makeSkillInvocationEvent(1)] })
    const bindingChanged = makeTestAgent('sess-binding-changed', { events: [makeSkillInvocationEvent(1)] })

    const fixtures = new Map<string, TestSessionFixture>([
      eligible,
      alreadyLive,
      mismatch,
      notActivated,
      nativeGoal,
      historyErrored,
      noBinding,
      coreStopped,
      lifecycleFault,
      bindingChanged,
    ].map(item => [String(item.agent.id), item]))

    // Add 25 extra cold sessions beyond the 32-session cap to verify bounding.
    const extraIds: string[] = []
    for (let index = 0; index < 25; index += 1) {
      const id = `sess-extra-${index}`
      extraIds.push(id)
      fixtures.set(id, makeTestAgent(id, { events: [makeUserEvent(1)] }))
    }

    const listEntries = [
      { header: subagent.session.header, persisted: true },
      ...[...fixtures.entries()].map(([id, item]) => ({
        header: { ...item.session.header, id: id as SessionId },
        persisted: true,
      })),
    ]
    const inspectedIds: string[] = []
    const resolvedIds: string[] = []

    const query: HostSessionQuery = {
      async listSessions() { return listEntries },
      async inspectSession(id, inspect) {
        inspectedIds.push(String(id))
        const match = fixtures.get(String(id))
        if (match === undefined) throw new Error('missing fixture')
        return inspect(match.session)
      },
    }
    const controller: HostSessionController = {
      async resolveAgent(id) {
        resolvedIds.push(String(id))
        return { agent: fixtures.get(String(id))!.agent }
      },
    }

    const driver = new LoopXContinuationDriver({
      isLiveAgent: () => false,
      errorPauseHome: home,
      diagnosticHome: home,
      retryDelaysMs: [0, 0],
      runner: makeRunner({
        bindingStatus(threadId, callIndex) {
          if (threadId === 'sess-no-binding') return 'missing'
          if (threadId === 'sess-binding-changed' && callIndex >= 1) return 'changed'
          return 'bound'
        },
        lifecycleState() {
          // Track which candidate is currently evaluated via inspectedIds tail.
          const current = inspectedIds.at(-1)
          if (current === 'sess-core-stopped') return 'stopped'
          if (current === 'sess-lifecycle-fault') return 'fault'
          return 'active'
        },
      }),
    })

    await driver.resumePersistedSessions(
      query,
      controller,
      id => String(id) === 'sess-already-live',
      new AbortController().signal,
    )
    await driver.dispose()

    expect(inspectedIds).toHaveLength(32)
    expect(inspectedIds).not.toContain('sess-subagent')
    expect(inspectedIds).not.toContain('sess-already-live')
    expect(resolvedIds).toEqual(['sess-eligible'])

    const records = await readDiagnosticRecords(home)
    const skipReason = (sessionId: string) => records.find(
      entry => entry.kind === 'resume_skipped' && entry.sessionId === sessionId,
    )?.reason
    expect(skipReason('sess-mismatch')).toBe('session_mismatch')
    expect(skipReason('sess-unactivated')).toBe('not_activated')
    expect(skipReason('sess-native-active')).toBe('native_goal_active')
    expect(skipReason('sess-history-error')).toBe('error_paused')
    expect(skipReason('sess-no-binding')).toBe('no_exact_binding')
    expect(skipReason('sess-core-stopped')).toBe('core_stopped')
    expect(skipReason('sess-lifecycle-fault')).toBe('lifecycle_unavailable')
    expect(skipReason('sess-binding-changed')).toBe('binding_changed')
    expect(records.some(entry => entry.kind === 'resume_candidate' && entry.sessionId === 'sess-eligible')).toBe(true)
    expect(records.some(entry => entry.kind === 'resume_loaded' && entry.sessionId === 'sess-eligible')).toBe(true)
  })

  it('fails closed on corrupt error-pause files and transiently unwritable pause directories across restart', async () => {
    const home = await makeTempHome('dsh-fail-closed-')

    // Case A: Corrupt pause file fails closed.
    const corruptSession = makeTestAgent('sess-corrupt-pause', {
      events: [makeSkillInvocationEvent(1)],
    })
    const corruptFile = errorPauseFile(home, corruptSession.session)!
    await mkdir(dirname(corruptFile), { recursive: true })
    await writeFile(corruptFile, '{not valid json', 'utf8')

    // Case B (#9303 [P2] exact regression): primary pause dir transiently read-only (0o500).
    const unwritableSession = makeTestAgent('sess-unwritable-pause', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const pauseDir = dirname(errorPauseFile(home, unwritableSession.session)!)
    await chmod(pauseDir, 0o500)
    restoredModes.push({ path: pauseDir, mode: 0o700 })

    const firstDriver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      errorPauseHome: home,
      diagnosticHome: home,
      runner: makeRunner({ shouldRun: false }),
      retryDelaysMs: [0, 0],
    })
    firstDriver.observeAgent(unwritableSession.agent)
    firstDriver.onAgentError(unwritableSession.agent)
    await firstDriver.dispose()

    // Restore permissions and simulate a fresh host process (clear in-process latch).
    await chmod(pauseDir, 0o700)
    clearInProcessUnverifiedPauseLatch()

    // Fallback pause file must exist on disk and hold the session paused.
    const fallbackPath = errorPauseFallbackFile(home, unwritableSession.session)!
    expect((await stat(fallbackPath)).isFile()).toBe(true)

    // Fresh cold Session objects simulate loading persisted sessions from disk on restart
    // (no in-memory WeakMap retention from the previous host process).
    const coldCorrupt = makeTestAgent('sess-corrupt-pause', {
      events: [makeSkillInvocationEvent(1)],
    })
    const coldUnwritable = makeTestAgent('sess-unwritable-pause', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })

    const resolvedAfterFailure: string[] = []
    const secondDriver = new LoopXContinuationDriver({
      isLiveAgent: () => false,
      errorPauseHome: home,
      diagnosticHome: home,
      runner: makeRunner({ shouldRun: true }),
      retryDelaysMs: [0, 0],
    })
    const sessions = [coldCorrupt, coldUnwritable]
    const query: HostSessionQuery = {
      async listSessions() {
        return sessions.map(item => ({ header: item.session.header, persisted: true }))
      },
      async inspectSession(id, inspect) {
        const match = sessions.find(item => String(item.agent.id) === String(id))!
        return inspect(match.session)
      },
    }
    const controller: HostSessionController = {
      async resolveAgent(id) {
        resolvedAfterFailure.push(String(id))
        return { agent: coldUnwritable.agent }
      },
    }

    await secondDriver.resumePersistedSessions(query, controller, () => false, new AbortController().signal)
    await secondDriver.dispose()
    expect(resolvedAfterFailure).toEqual([])

    const records = await readDiagnosticRecords(home)
    expect(records.some(entry =>
      entry.kind === 'resume_pause_write_failed'
      && entry.sessionId === 'sess-unwritable-pause'
      && entry.fallbackWritten === true,
    )).toBe(true)
    expect(records.some(entry =>
      entry.kind === 'resume_skipped'
      && entry.sessionId === 'sess-corrupt-pause'
      && entry.reason === 'error_paused',
    )).toBe(true)
    expect(records.some(entry =>
      entry.kind === 'resume_skipped'
      && entry.sessionId === 'sess-unwritable-pause'
      && entry.reason === 'error_paused',
    )).toBe(true)

    // Even if the fallback file is also removed, the diagnostics tail still fails closed cross-process!
    await rm(fallbackPath, { force: true })
    clearInProcessUnverifiedPauseLatch()
    const coldDiagOnly = makeTestAgent('sess-unwritable-pause', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const diagFallbackResolved: string[] = []
    const thirdDriver = new LoopXContinuationDriver({
      isLiveAgent: () => false,
      errorPauseHome: home,
      diagnosticHome: home,
      runner: makeRunner({ shouldRun: true }),
      retryDelaysMs: [0, 0],
    })
    await thirdDriver.resumePersistedSessions(
      {
        async listSessions() { return [{ header: coldDiagOnly.session.header, persisted: true }] },
        async inspectSession(_id, inspect) { return inspect(coldDiagOnly.session) },
      },
      {
        async resolveAgent(id) {
          diagFallbackResolved.push(String(id))
          return { agent: coldDiagOnly.agent }
        },
      },
      () => false,
      new AbortController().signal,
    )
    await thirdDriver.dispose()
    expect(diagFallbackResolved).toEqual([])

    // Explicit GoalBar Start on a fresh Driver clears the persisted error pause cleanly at the same seq.
    const liveAfterRestart = makeTestAgent('sess-unwritable-pause', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const startDriver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      errorPauseHome: home,
      diagnosticHome: home,
      runner: makeRunner({ shouldRun: false }),
      retryDelaysMs: [0, 0],
    })
    startDriver.observeAgent(liveAfterRestart.agent)
    const startReceipt = await startDriver.evaluateActivatedSession({
      agent: liveAfterRestart.agent,
      session: liveAfterRestart.session,
    })
    expect(startReceipt).toEqual({ kind: 'applied' })
    await startDriver.dispose()
    clearInProcessUnverifiedPauseLatch()

    // Now cold-start resume succeeds because the pause was durably cleared!
    const coldAfterClear = makeTestAgent('sess-unwritable-pause', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const resumedAfterStart: string[] = []
    const fourthDriver = new LoopXContinuationDriver({
      isLiveAgent: () => false,
      errorPauseHome: home,
      diagnosticHome: home,
      runner: makeRunner({ shouldRun: true }),
      retryDelaysMs: [0, 0],
    })
    await fourthDriver.resumePersistedSessions(
      {
        async listSessions() { return [{ header: coldAfterClear.session.header, persisted: true }] },
        async inspectSession(_id, inspect) { return inspect(coldAfterClear.session) },
      },
      {
        async resolveAgent(id) {
          resumedAfterStart.push(String(id))
          return { agent: coldAfterClear.agent }
        },
      },
      () => false,
      new AbortController().signal,
    )
    await fourthDriver.dispose()
    expect(resumedAfterStart).toEqual(['sess-unwritable-pause'])

    // Explicit human user/message with seq > throughSeq also clears a persisted pause across restart.
    const humanRecoverySession = makeTestAgent('sess-human-recovery', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const pauseDriver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      errorPauseHome: home,
      diagnosticHome: home,
      runner: makeRunner({ shouldRun: false }),
      retryDelaysMs: [0, 0],
    })
    pauseDriver.observeAgent(humanRecoverySession.agent)
    pauseDriver.onAgentError(humanRecoverySession.agent)
    await pauseDriver.dispose()

    const coldAfterHumanInput = makeTestAgent('sess-human-recovery', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed'), makeUserEvent(3, 'try again')],
    })
    const resumedAfterHuman: string[] = []
    const fifthDriver = new LoopXContinuationDriver({
      isLiveAgent: () => false,
      errorPauseHome: home,
      diagnosticHome: home,
      runner: makeRunner({ shouldRun: true }),
      retryDelaysMs: [0, 0],
    })
    await fifthDriver.resumePersistedSessions(
      {
        async listSessions() { return [{ header: coldAfterHumanInput.session.header, persisted: true }] },
        async inspectSession(_id, inspect) { return inspect(coldAfterHumanInput.session) },
      },
      {
        async resolveAgent(id) {
          resumedAfterHuman.push(String(id))
          return { agent: coldAfterHumanInput.agent }
        },
      },
      () => false,
      new AbortController().signal,
    )
    await fifthDriver.dispose()
    expect(resumedAfterHuman).toEqual(['sess-human-recovery'])
  })

  it('wires optional sessionQuery and sessionController through apply(ctx) cleanly', async () => {
    const home = await makeTempHome('dsh-apply-resume-')
    vi.stubEnv('DSH_HOME', home)

    const listSessions = vi.fn(async () => [])
    const inspectSession = vi.fn()
    const resolveAgent = vi.fn()
    const withoutInitiator = vi.fn(<T>(operation: () => Promise<T>) => operation())
    let disposeMain: (() => Promise<void>) | undefined
    let disposeResume: (() => Promise<void>) | undefined

    const ctx = {
      agents: {
        get: () => undefined,
        list: () => [],
        withoutInitiator,
      },
      logger: { warn() {} },
      on() {},
      effect(effect: () => Generator<unknown, void, unknown>) {
        const yielded = effect().next().value
        if (typeof yielded === 'function') disposeMain = yielded as () => Promise<void>
      },
      inject(services: readonly string[], callback: (subCtx: unknown) => void) {
        expect(services).toEqual(['sessionQuery', 'sessionController'])
        callback({
          get(name: string) {
            if (name === 'sessionQuery') return { listSessions, inspectSession }
            if (name === 'sessionController') return { resolveAgent }
            return undefined
          },
          effect(fn: () => () => Promise<void>) {
            disposeResume = fn()
          },
        })
      },
    } as unknown as Context

    applyDriver(ctx)
    await waitFor(() => listSessions.mock.calls.length === 1)
    expect(withoutInitiator).toHaveBeenCalledTimes(1)
    await disposeResume?.()
    await disposeMain?.()
  })
})
