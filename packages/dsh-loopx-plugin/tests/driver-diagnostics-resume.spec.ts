import { execFile } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import fs from 'node:fs'
import {
  appendFile,
  chmod,
  mkdir,
  mkdtemp,
  readFile,
  rm,
  stat,
  writeFile,
} from 'node:fs/promises'
import { syncBuiltinESMExports } from 'node:module'
import { homedir, tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { promisify } from 'node:util'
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
  DIAGNOSTIC_LOG_MAX_BYTES,
  DriverDiagnosticsWriter,
  resolveDshHome,
} from '../src/driver-diagnostics.ts'
import type { DriverDiagnosticsIo } from '../src/driver-diagnostics.ts'
import {
  errorPauseFallbackFile,
  errorPauseFile,
  errorPauseLogDirFile,
  errorPausePendingClearFile,
  preserveUnresolvedPauseRecordsBeforeRotation,
  writePersistedErrorPause,
} from '../src/driver-error-pause.ts'

const execFileAsync = promisify(execFile)
const DRIVER_MODULE_URL = pathToFileURL(
  resolve(dirname(fileURLToPath(import.meta.url)), '../src/driver.ts'),
).href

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
      errorPauseHome: home,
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

  it('keeps persisted error-pause disk reads off the unactivated Session path and hydrates on activation', async () => {
    const home = await makeTempHome('dsh-passive-no-pause-io-')
    const logsDir = join(home, 'logs')
    await mkdir(logsDir, { recursive: true })
    const fillerLine = `${JSON.stringify({ time: new Date().toISOString(), sessionId: 'other-session', kind: 'observe', status: 'idle', pad: 'z'.repeat(1024) })}\n`
    await writeFile(join(logsDir, 'dsh-loopx-driver.jsonl'), fillerLine.repeat(120), 'utf8')
    await writeFile(join(logsDir, 'dsh-loopx-driver.jsonl.1'), fillerLine.repeat(120), 'utf8')

    // Pre-persist an active error pause for a Session ID that starts unactivated before activation.
    const prePaused = makeTestAgent('sess-delayed-activation', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'error')],
    })
    expect(writePersistedErrorPause(prePaused.session, home, true).ok).toBe(true)

    const noopIo: DriverDiagnosticsIo = {
      async stat() { return undefined },
      async mkdir() {},
      async rename() {},
      async appendFile() {},
    }
    const driver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      runner: makeRunner({ shouldRun: true }),
      diagnosticHome: home,
      errorPauseHome: home,
      diagnosticsIo: noopIo,
      makeTurnInstanceId: () => 'turn-delayed-activation',
      retryDelaysMs: [0, 0],
    })
    await driver.flushDiagnostics()

    const homePrefix = resolve(home)
    const syncFsReads: string[] = []
    const origStatSync = fs.statSync
    const origReadFileSync = fs.readFileSync
    const statSpy = vi.spyOn(fs, 'statSync').mockImplementation(((...args: Parameters<typeof fs.statSync>) => {
      const target = String(args[0])
      if (resolve(target).startsWith(homePrefix)) syncFsReads.push(`statSync:${target}`)
      return origStatSync(...args)
    }) as typeof fs.statSync)
    const readSpy = vi.spyOn(fs, 'readFileSync').mockImplementation(((...args: Parameters<typeof fs.readFileSync>) => {
      const target = String(args[0])
      if (resolve(target).startsWith(homePrefix)) syncFsReads.push(`readFileSync:${target}`)
      return origReadFileSync(...args)
    }) as typeof fs.readFileSync)
    syncBuiltinESMExports()

    try {
      // Ordinary unactivated Session performs zero synchronous pause/log reads across all hooks.
      const passive = makeTestAgent('passive-ordinary-with-pause-home')
      driver.observeAgent(passive.agent)
      driver.onSessionStart(passive.agent)
      driver.onAgentStatus(passive.agent, 'idle')
      driver.onSessionEvent(passive.agent, makeUserEvent(1, 'hello'))
      driver.onSessionEvent(passive.agent, makeTurnEndEvent(2, 'completed'))
      driver.onAgentError(passive.agent)
      driver.onInboxInserted(passive.agent, makeUserEvent(3, 'retry').data as unknown as UserMessage)
      expect(syncFsReads).toEqual([])
      expect(passive.nextTurn).toHaveLength(0)

      // Unactivated Session whose ID even has a persisted pause file on disk still does zero disk reads
      // until LoopX skill activation occurs.
      const delayed = makeTestAgent('sess-delayed-activation')
      driver.observeAgent(delayed.agent)
      driver.onAgentStatus(delayed.agent, 'idle')
      expect(syncFsReads).toEqual([])
      expect(delayed.nextTurn).toHaveLength(0)

      // Activating the Session lazily hydrates persisted error pause from errorPauseHome and holds continuation.
      const skillEvent = makeSkillInvocationEvent(1)
      delayed.appendEvent(skillEvent)
      driver.onSessionEvent(delayed.agent, skillEvent)
      expect(syncFsReads.length).toBeGreaterThan(0)
      await new Promise<void>(resolvePromise => setTimeout(resolvePromise, 40))
      expect(delayed.nextTurn).toHaveLength(0)

      // Explicit GoalBar Start clears the hydrated persisted pause and queues continuation.
      expect(await driver.evaluateActivatedSession({ agent: delayed.agent, session: delayed.session })).toEqual({ kind: 'applied' })
      await waitFor(() => delayed.nextTurn.length === 1)
    } finally {
      statSpy.mockRestore()
      readSpy.mockRestore()
      syncBuiltinESMExports()
      await driver.dispose()
    }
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

    // Keep pauseDir read-only (0o500) across restart and the first GoalBar Start attempt so we
    // also prove failed pause clears fail closed instead of reporting applied or queuing work.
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

    // First GoalBar Start while primary pauseDir is still read-only (0o500) must fail closed:
    // keep memory paused, emit resume_pause_clear_failed, queue 0 turns, and stay paused on restart.
    const liveAfterRestart = makeTestAgent('sess-unwritable-pause', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const startDriver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      errorPauseHome: home,
      diagnosticHome: home,
      runner: makeRunner({ shouldRun: true }),
      makeTurnInstanceId: () => 'turn-after-clear-retry',
      retryDelaysMs: [0, 0],
    })
    startDriver.observeAgent(liveAfterRestart.agent)
    const blockedStartReceipt = await startDriver.evaluateActivatedSession({
      agent: liveAfterRestart.agent,
      session: liveAfterRestart.session,
    })
    expect(blockedStartReceipt).toEqual({ kind: 'unavailable', reason: 'evaluation_unavailable' })
    await startDriver.flushDiagnostics()
    expect(liveAfterRestart.nextTurn).toHaveLength(0)
    const recordsAfterBlockedStart = await readDiagnosticRecords(home)
    expect(recordsAfterBlockedStart.some(entry =>
      entry.kind === 'resume_pause_clear_failed'
      && entry.sessionId === 'sess-unwritable-pause',
    )).toBe(true)
    expect(recordsAfterBlockedStart.some(entry =>
      entry.kind === 'queued'
      && entry.sessionId === 'sess-unwritable-pause',
    )).toBe(false)

    // Cold restart after failed clear must still keep the session paused.
    clearInProcessUnverifiedPauseLatch()
    const coldAfterFailedClear = makeTestAgent('sess-unwritable-pause', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const resumedAfterFailedClear: string[] = []
    const blockedColdDriver = new LoopXContinuationDriver({
      isLiveAgent: () => false,
      errorPauseHome: home,
      diagnosticHome: home,
      runner: makeRunner({ shouldRun: true }),
      retryDelaysMs: [0, 0],
    })
    await blockedColdDriver.resumePersistedSessions(
      {
        async listSessions() { return [{ header: coldAfterFailedClear.session.header, persisted: true }] },
        async inspectSession(_id, inspect) { return inspect(coldAfterFailedClear.session) },
      },
      {
        async resolveAgent(id) {
          resumedAfterFailedClear.push(String(id))
          return { agent: coldAfterFailedClear.agent }
        },
      },
      () => false,
      new AbortController().signal,
    )
    await blockedColdDriver.dispose()
    expect(resumedAfterFailedClear).toEqual([])

    // Restore primary pauseDir permissions and retry GoalBar Start: queues exactly once and persists paused=false.
    await chmod(pauseDir, 0o700)
    const startReceipt = await startDriver.evaluateActivatedSession({
      agent: liveAfterRestart.agent,
      session: liveAfterRestart.session,
    })
    expect(startReceipt).toEqual({ kind: 'applied' })
    await waitFor(() => liveAfterRestart.nextTurn.length === 1)
    expect(liveAfterRestart.nextTurn).toHaveLength(1)
    await startDriver.dispose()
    const clearedDiskRecord = JSON.parse(
      await readFile(errorPauseFile(home, liveAfterRestart.session)!, 'utf8'),
    ) as { paused: boolean }
    expect(clearedDiskRecord.paused).toBe(false)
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

    // Exact regression: valid primary pause file written while writable, then ONLY primary pauseDir
    // made read-only (0o500) while logs/ stays writable -> GoalBar Start fails closed without queuing,
    // cold restart stays paused, and retrying after chmod 0o700 queues exactly once.
    const primaryPaused = makeTestAgent('sess-primary-clear-fail', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const primaryWriteDriver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      errorPauseHome: home,
      diagnosticHome: home,
      runner: makeRunner({ shouldRun: true }),
      makeTurnInstanceId: () => 'turn-primary-clear-retry',
      retryDelaysMs: [0, 0],
    })
    primaryWriteDriver.observeAgent(primaryPaused.agent)
    primaryWriteDriver.onAgentError(primaryPaused.agent)
    await primaryWriteDriver.flushDiagnostics()
    const primaryPausePath = errorPauseFile(home, primaryPaused.session)!
    expect((JSON.parse(await readFile(primaryPausePath, 'utf8')) as { paused: boolean }).paused).toBe(true)

    await chmod(pauseDir, 0o500)
    const failedPrimaryClear = await primaryWriteDriver.evaluateActivatedSession({
      agent: primaryPaused.agent,
      session: primaryPaused.session,
    })
    expect(failedPrimaryClear).toEqual({ kind: 'unavailable', reason: 'evaluation_unavailable' })
    await primaryWriteDriver.flushDiagnostics()
    expect(primaryPaused.nextTurn).toHaveLength(0)
    expect((JSON.parse(await readFile(primaryPausePath, 'utf8')) as { paused: boolean }).paused).toBe(true)
    const primaryColdBlocked: string[] = []
    const primaryColdDriver = new LoopXContinuationDriver({
      isLiveAgent: () => false,
      errorPauseHome: home,
      diagnosticHome: home,
      runner: makeRunner({ shouldRun: true }),
      retryDelaysMs: [0, 0],
    })
    const coldPrimary1 = makeTestAgent('sess-primary-clear-fail', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    await primaryColdDriver.resumePersistedSessions(
      {
        async listSessions() { return [{ header: coldPrimary1.session.header, persisted: true }] },
        async inspectSession(_id, inspect) { return inspect(coldPrimary1.session) },
      },
      { async resolveAgent(id) { primaryColdBlocked.push(String(id)); return { agent: coldPrimary1.agent } } },
      () => false,
      new AbortController().signal,
    )
    await primaryColdDriver.dispose()
    expect(primaryColdBlocked).toEqual([])

    await chmod(pauseDir, 0o700)
    const retriedPrimaryClear = await primaryWriteDriver.evaluateActivatedSession({
      agent: primaryPaused.agent,
      session: primaryPaused.session,
    })
    expect(retriedPrimaryClear).toEqual({ kind: 'applied' })
    await waitFor(() => primaryPaused.nextTurn.length === 1)
    expect(primaryPaused.nextTurn).toHaveLength(1)
    await primaryWriteDriver.dispose()
    expect((JSON.parse(await readFile(primaryPausePath, 'utf8')) as { paused: boolean }).paused).toBe(false)

    // Exact regression: pause lands in fallback file (primary 0o500), then permissions swap
    // (primary 0o700, fallback dir 0o500, logs/ writable). GoalBar Start must fail closed without
    // committing a newer primary paused=false record: 0 queued now, cold restart STILL skips, and
    // after restoring fallback dir 0o700, retrying GoalBar Start queues exactly once and unblocks restart.
    const fallbackSwapHome = await makeTempHome('dsh-fallback-clear-fail-')
    const swapSession = makeTestAgent('sess-fallback-clear-fail', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const swapPrimaryDir = dirname(errorPauseFile(fallbackSwapHome, swapSession.session)!)
    const swapFallbackPath = errorPauseFallbackFile(fallbackSwapHome, swapSession.session)!
    const swapFallbackDir = dirname(swapFallbackPath)
    await mkdir(swapPrimaryDir, { recursive: true })
    await chmod(swapPrimaryDir, 0o500)
    restoredModes.push({ path: swapPrimaryDir, mode: 0o700 }, { path: swapFallbackDir, mode: 0o700 })

    const swapPauseDriver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      errorPauseHome: fallbackSwapHome,
      diagnosticHome: fallbackSwapHome,
      runner: makeRunner({ shouldRun: false }),
      retryDelaysMs: [0, 0],
    })
    swapPauseDriver.observeAgent(swapSession.agent)
    swapPauseDriver.onAgentError(swapSession.agent)
    await swapPauseDriver.dispose()
    expect((await stat(swapFallbackPath)).isFile()).toBe(true)

    // Swap permissions: primary writable (0o700), fallback dir read-only (0o500), logs/ writable.
    await chmod(swapPrimaryDir, 0o700)
    await chmod(swapFallbackDir, 0o500)
    clearInProcessUnverifiedPauseLatch()

    const swapLive = makeTestAgent('sess-fallback-clear-fail', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const swapStartDriver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      errorPauseHome: fallbackSwapHome,
      diagnosticHome: fallbackSwapHome,
      runner: makeRunner({ shouldRun: true }),
      makeTurnInstanceId: () => 'turn-fallback-clear-retry',
      retryDelaysMs: [0, 0],
    })
    swapStartDriver.observeAgent(swapLive.agent)
    const failedFallbackClear = await swapStartDriver.evaluateActivatedSession({
      agent: swapLive.agent,
      session: swapLive.session,
    })
    expect(failedFallbackClear).toEqual({ kind: 'unavailable', reason: 'evaluation_unavailable' })
    await swapStartDriver.flushDiagnostics()
    expect(swapLive.nextTurn).toHaveLength(0)

    // Cold restart with cleared in-process latch must STILL skip this session!
    clearInProcessUnverifiedPauseLatch()
    const swapCold1 = makeTestAgent('sess-fallback-clear-fail', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const swapColdResolved1: string[] = []
    const swapColdDriver1 = new LoopXContinuationDriver({
      isLiveAgent: () => false,
      errorPauseHome: fallbackSwapHome,
      diagnosticHome: fallbackSwapHome,
      runner: makeRunner({ shouldRun: true }),
      retryDelaysMs: [0, 0],
    })
    await swapColdDriver1.resumePersistedSessions(
      {
        async listSessions() { return [{ header: swapCold1.session.header, persisted: true }] },
        async inspectSession(_id, inspect) { return inspect(swapCold1.session) },
      },
      { async resolveAgent(id) { swapColdResolved1.push(String(id)); return { agent: swapCold1.agent } } },
      () => false,
      new AbortController().signal,
    )
    await swapColdDriver1.dispose()
    expect(swapColdResolved1).toEqual([])

    // Restore fallback dir permissions and retry GoalBar Start -> queues once and unblocks cold restart.
    await chmod(swapFallbackDir, 0o700)
    const retriedFallbackClear = await swapStartDriver.evaluateActivatedSession({
      agent: swapLive.agent,
      session: swapLive.session,
    })
    expect(retriedFallbackClear).toEqual({ kind: 'applied' })
    await waitFor(() => swapLive.nextTurn.length === 1)
    expect(swapLive.nextTurn).toHaveLength(1)
    await swapStartDriver.dispose()
    clearInProcessUnverifiedPauseLatch()

    const swapCold2 = makeTestAgent('sess-fallback-clear-fail', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const swapColdResolved2: string[] = []
    const swapColdDriver2 = new LoopXContinuationDriver({
      isLiveAgent: () => false,
      errorPauseHome: fallbackSwapHome,
      diagnosticHome: fallbackSwapHome,
      runner: makeRunner({ shouldRun: true }),
      retryDelaysMs: [0, 0],
    })
    await swapColdDriver2.resumePersistedSessions(
      {
        async listSessions() { return [{ header: swapCold2.session.header, persisted: true }] },
        async inspectSession(_id, inspect) { return inspect(swapCold2.session) },
      },
      { async resolveAgent(id) { swapColdResolved2.push(String(id)); return { agent: swapCold2.agent } } },
      () => false,
      new AbortController().signal,
    )
    await swapColdDriver2.dispose()
    expect(swapColdResolved2).toEqual(['sess-fallback-clear-fail'])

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

  it('keeps error pause independent of rolling diagnostics across >300 KiB growth, double rotation, and fresh child process restart', async () => {
    const runChildColdResume = async (homeDir: string, sessionId: string): Promise<string[]> => {
      const script = `
        import { LoopXContinuationDriver } from ${JSON.stringify(DRIVER_MODULE_URL)};
        const sessionId = ${JSON.stringify(sessionId)};
        const home = ${JSON.stringify(homeDir)};
        const session = {
          id: sessionId,
          header: { version: 0, id: sessionId, createdAt: 1, cwd: '/fixture/project', seedLength: 0 },
          snapshotEvents: () => [
            { type: 'user/message', seq: 1, time: 1, data: { id: 'm1', role: 'user', content: [{ type: 'text', text: 'Loaded loopx.' }], source: { kind: 'skill-invocation', name: 'loopx', form: 'instructions' } } },
            { type: 'turn/end', seq: 2, time: 2, data: { turn: 0, reason: { kind: 'completed' } } },
          ],
          surface: { nodes: [] },
        };
        const resolved = [];
        const runner = async (_file, args) => {
          if (args.at(-1) === '--version') return { exitCode: 0, stdout: 'loopx 2.4.0\\n', stderr: '' };
          if (args.includes('resolve-agent-thread')) {
            return { exitCode: 0, stdout: JSON.stringify({ schema_version: 'loopx_thread_agent_binding_resolution_v0', ok: true, status: 'bound', host_surface: 'deepseek-harness-native', thread_id: sessionId, goal_id: 'g1', agent_id: 'a1', matches: [{ goal_id: 'g1', agent_id: 'a1' }] }), stderr: '' };
          }
          if (args.includes('goal-lifecycle')) {
            return { exitCode: 0, stdout: JSON.stringify({ schema_version: 'loopx_goal_activation_transition_v1', goal_id: 'g1', ok: true, dry_run: true, execute: false, written: false, partial_write: false, before_state: 'active', after_state: 'stopped', changed: true, readback: { schema_version: 'loopx_goal_activation_readback_v1', status: 'not_executed', verified: false } }), stderr: '' };
          }
          throw new Error('unexpected args: ' + args.join(' '));
        };
        const driver = new LoopXContinuationDriver({ isLiveAgent: () => false, errorPauseHome: home, diagnosticHome: home, runner, retryDelaysMs: [0, 0] });
        await driver.resumePersistedSessions(
          {
            async listSessions() { return [{ header: session.header, persisted: true }]; },
            async inspectSession(_id, inspect) { return inspect(session); },
          },
          {
            async resolveAgent(id) { resolved.push(String(id)); return { agent: { id, session } }; },
          },
          () => false,
          new AbortController().signal,
        );
        await driver.dispose();
        process.stdout.write(JSON.stringify(resolved));
      `
      const { stdout } = await execFileAsync(process.execPath, [
        '--no-warnings',
        '--experimental-transform-types',
        '--input-type=module',
        '-e',
        script,
      ])
      return JSON.parse(stdout) as string[]
    }

    // Scenario 1: Primary AND secondary pause dirs both unwritable (0o500), logs dir writable.
    // Dedicated non-rolling log-dir pause file persists independently of rolling diagnostics.
    const home1 = await makeTempHome('dsh-p2-logdir-pause-')
    const sess1 = makeTestAgent('sess-both-pause-dirs-blocked', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const primaryDir1 = dirname(errorPauseFile(home1, sess1.session)!)
    const fallbackDir1 = dirname(errorPauseFallbackFile(home1, sess1.session)!)
    await mkdir(primaryDir1, { recursive: true })
    await mkdir(fallbackDir1, { recursive: true })
    await chmod(primaryDir1, 0o500)
    await chmod(fallbackDir1, 0o500)
    restoredModes.push({ path: primaryDir1, mode: 0o700 }, { path: fallbackDir1, mode: 0o700 })

    const driver1 = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      errorPauseHome: home1,
      diagnosticHome: home1,
      runner: makeRunner({ shouldRun: false }),
      retryDelaysMs: [0, 0],
    })
    driver1.observeAgent(sess1.agent)
    driver1.onAgentError(sess1.agent)
    await driver1.dispose()

    const logDirPausePath1 = errorPauseLogDirFile(home1, sess1.session)!
    expect((await stat(logDirPausePath1)).isFile()).toBe(true)

    // Append >320 KiB of ordinary diagnostics to the rolling log (past the old 256 KiB tail window).
    const logPath1 = join(home1, 'logs', 'dsh-loopx-driver.jsonl')
    const fillerLine = `${JSON.stringify({ time: new Date().toISOString(), sessionId: 'other-session', kind: 'observe', status: 'idle', pad: 'z'.repeat(1024) })}\n`
    await appendFile(logPath1, fillerLine.repeat(320), 'utf8')
    expect((await stat(logPath1)).size).toBeGreaterThan(300 * 1024)

    await chmod(primaryDir1, 0o700)
    await chmod(fallbackDir1, 0o700)

    // Fresh separate OS process must still keep the session paused and call resolveAgent 0 times.
    expect(await runChildColdResume(home1, 'sess-both-pause-dirs-blocked')).toEqual([])

    // Scenario 2: Even when primary, secondary, AND logs/ dir are ALL 0o500 so ONLY a pre-existing
    // dsh-loopx-driver.jsonl receives resume_pause_write_failed, growing >320 KiB AND rotating twice
    // must STILL preserve the error pause in a fresh separate OS process!
    const home2 = await makeTempHome('dsh-p2-diag-growth-rotate-')
    const sess2 = makeTestAgent('sess-diag-only-survived-rotation', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const primaryDir2 = dirname(errorPauseFile(home2, sess2.session)!)
    const fallbackDir2 = dirname(errorPauseFallbackFile(home2, sess2.session)!)
    const logsDir2 = join(home2, 'logs')
    const logPath2 = join(logsDir2, 'dsh-loopx-driver.jsonl')
    await mkdir(primaryDir2, { recursive: true })
    await mkdir(fallbackDir2, { recursive: true })
    await mkdir(logsDir2, { recursive: true })
    await writeFile(logPath2, '', { mode: 0o600 })
    await chmod(primaryDir2, 0o500)
    await chmod(fallbackDir2, 0o500)
    await chmod(logsDir2, 0o500)
    restoredModes.push(
      { path: primaryDir2, mode: 0o700 },
      { path: fallbackDir2, mode: 0o700 },
      { path: logsDir2, mode: 0o700 },
    )

    const driver2 = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      errorPauseHome: home2,
      diagnosticHome: home2,
      runner: makeRunner({ shouldRun: false }),
      retryDelaysMs: [0, 0],
    })
    driver2.observeAgent(sess2.agent)
    driver2.onAgentError(sess2.agent)
    await driver2.dispose()

    // Restore permissions, grow diagnostics past 320 KiB, and verify fresh child process stays paused.
    await chmod(logsDir2, 0o700)
    await chmod(primaryDir2, 0o700)
    await chmod(fallbackDir2, 0o700)
    await appendFile(logPath2, fillerLine.repeat(320), 'utf8')
    expect((await stat(logPath2)).size).toBeGreaterThan(300 * 1024)
    expect(await runChildColdResume(home2, 'sess-diag-only-survived-rotation')).toEqual([])

    // Now force TWO log rotations via DriverDiagnosticsWriter (overwriting .1!).
    // Before overwriting .1, unresolved pause records are promoted to dedicated non-rolling storage.
    const rotatingWriter = new DriverDiagnosticsWriter({ home: home2, maxBytes: 1024 })
    for (let i = 0; i < 8; i += 1) {
      rotatingWriter.log('observe', 'other-session', { seq: i, pad: 'w'.repeat(400) })
    }
    await rotatingWriter.flush()
    const promotedPausePath2 = errorPauseLogDirFile(home2, sess2.session)!
    expect((await stat(promotedPausePath2)).isFile()).toBe(true)
    expect(await runChildColdResume(home2, 'sess-diag-only-survived-rotation')).toEqual([])

    // Explicit GoalBar Start clears all dedicated pause files and allows subsequent cold resume.
    const live2 = makeTestAgent('sess-diag-only-survived-rotation', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const clearDriver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      errorPauseHome: home2,
      diagnosticHome: home2,
      runner: makeRunner({ shouldRun: false }),
      retryDelaysMs: [0, 0],
    })
    clearDriver.observeAgent(live2.agent)
    expect(await clearDriver.evaluateActivatedSession({ agent: live2.agent, session: live2.session })).toEqual({ kind: 'applied' })
    await clearDriver.dispose()
    expect(await runChildColdResume(home2, 'sess-diag-only-survived-rotation')).toEqual(['sess-diag-only-survived-rotation'])
  })

  it('keeps pause durable across restart when primary readback throws EIO right after atomic renameSync', async () => {
    const home = await makeTempHome('dsh-post-rename-eio-')
    const sessionId = 'sess-post-rename-eio'
    const fixture = makeTestAgent(sessionId, {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const primaryPath = errorPauseFile(home, fixture.session)!
    const pendingClearPath = errorPausePendingClearFile(home, fixture.session)!

    // Pause the activated session durably in primary storage.
    const pauseDriver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      errorPauseHome: home,
      diagnosticHome: home,
      runner: makeRunner({ shouldRun: false }),
      retryDelaysMs: [0, 0],
    })
    pauseDriver.observeAgent(fixture.agent)
    pauseDriver.onAgentError(fixture.agent)
    await pauseDriver.dispose()

    // Inject EIO ONLY on the very first readFileSync of `primaryPath` right after
    // `renameSync(..., primaryPath)` replaces the file with `paused=false`.
    const origRenameSync = fs.renameSync
    const origReadFileSync = fs.readFileSync
    let primaryRenamed = false
    let injectedEioCount = 0
    try {
      fs.renameSync = ((oldPath: fs.PathLike, newPath: fs.PathLike) => {
        origRenameSync(oldPath, newPath)
        if (String(newPath) === primaryPath) primaryRenamed = true
      }) as typeof fs.renameSync
      fs.readFileSync = ((...args: Parameters<typeof fs.readFileSync>) => {
        if (primaryRenamed && injectedEioCount === 0 && String(args[0]) === primaryPath) {
          injectedEioCount += 1
          const err = Object.assign(new Error('injected EIO on primary pause readback'), { code: 'EIO' })
          throw err
        }
        return (origReadFileSync as (...a: unknown[]) => unknown)(...args)
      }) as typeof fs.readFileSync
      syncBuiltinESMExports()

      const startDriver = new LoopXContinuationDriver({
        isLiveAgent: () => true,
        errorPauseHome: home,
        diagnosticHome: home,
        runner: makeRunner({ shouldRun: true }),
        retryDelaysMs: [0, 0],
      })
      startDriver.observeAgent(fixture.agent)
      const outcome = await startDriver.evaluateActivatedSession({
        agent: fixture.agent,
        session: fixture.session,
      })
      expect(outcome).toEqual({ kind: 'unavailable', reason: 'evaluation_unavailable' })
      expect(fixture.nextTurn).toHaveLength(0)
      expect(fixture.nextStep).toHaveLength(0)
      await startDriver.dispose()
    } finally {
      fs.renameSync = origRenameSync
      fs.readFileSync = origReadFileSync
      syncBuiltinESMExports()
    }

    // Confirm the exact post-rename EIO window occurred: primary already contains paused=false,
    // while the cross-process pending-clear guard remains on disk with paused=true.
    expect(primaryRenamed).toBe(true)
    expect(injectedEioCount).toBe(1)
    expect(JSON.parse(await readFile(primaryPath, 'utf8')).paused).toBe(false)
    expect(JSON.parse(await readFile(pendingClearPath, 'utf8')).paused).toBe(true)

    const diagText = await readFile(join(home, 'logs', 'dsh-loopx-driver.jsonl'), 'utf8')
    expect(diagText).toContain('"kind":"resume_pause_clear_failed"')

    const runChildColdResume = async (moduleUrl: string): Promise<string[]> => {
      const script = `
        import { LoopXContinuationDriver } from ${JSON.stringify(moduleUrl)};
        const home = ${JSON.stringify(home)};
        const sessionId = ${JSON.stringify(sessionId)};
        const session = {
          id: sessionId,
          header: { version: 0, id: sessionId, createdAt: 1, cwd: '/fixture/project', seedLength: 0 },
          snapshotEvents: () => [
            { type: 'user/message', seq: 1, time: 1, data: { id: 'm1', role: 'user', content: [{ type: 'text', text: 'Loaded loopx.' }], source: { kind: 'skill-invocation', name: 'loopx', form: 'instructions' } } },
            { type: 'turn/end', seq: 2, time: 2, data: { turn: 0, reason: { kind: 'completed' } } },
          ],
          surface: { nodes: [] },
        };
        const resolved = [];
        const runner = async (_file, args) => {
          if (args.at(-1) === '--version') return { exitCode: 0, stdout: 'loopx 2.4.0\\n', stderr: '' };
          if (args.includes('resolve-agent-thread')) {
            return { exitCode: 0, stdout: JSON.stringify({ schema_version: 'loopx_thread_agent_binding_resolution_v0', ok: true, status: 'bound', host_surface: 'deepseek-harness-native', thread_id: sessionId, goal_id: 'g1', agent_id: 'a1', matches: [{ goal_id: 'g1', agent_id: 'a1' }] }), stderr: '' };
          }
          if (args.includes('goal-lifecycle')) {
            return { exitCode: 0, stdout: JSON.stringify({ schema_version: 'loopx_goal_activation_transition_v1', goal_id: 'g1', ok: true, dry_run: true, execute: false, written: false, partial_write: false, before_state: 'active', after_state: 'stopped', changed: true, readback: { schema_version: 'loopx_goal_activation_readback_v1', status: 'not_executed', verified: false } }), stderr: '' };
          }
          throw new Error('unexpected args: ' + args.join(' '));
        };
        const driver = new LoopXContinuationDriver({ isLiveAgent: () => false, errorPauseHome: home, diagnosticHome: home, runner, retryDelaysMs: [0, 0] });
        await driver.resumePersistedSessions(
          {
            async listSessions() { return [{ header: session.header, persisted: true }]; },
            async inspectSession(_id, inspect) { return inspect(session); },
          },
          {
            async resolveAgent(id) { resolved.push(String(id)); return { agent: { id, session } }; },
          },
          () => false,
          new AbortController().signal,
        );
        await driver.dispose();
        process.stdout.write(JSON.stringify(resolved));
      `
      const { stdout } = await execFileAsync(process.execPath, [
        '--no-warnings',
        '--experimental-transform-types',
        '--input-type=module',
        '-e',
        script,
      ])
      return JSON.parse(stdout) as string[]
    }

    // Fresh OS process must still load 0 times while the pending-clear guard remains.
    expect(await runChildColdResume(DRIVER_MODULE_URL)).toEqual([])

    // Explicit Start without fault clears primary + removes the pending-clear guard.
    const retryFixture = makeTestAgent(sessionId, {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const retryDriver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      errorPauseHome: home,
      diagnosticHome: home,
      runner: makeRunner({ shouldRun: false }),
      retryDelaysMs: [0, 0],
    })
    retryDriver.observeAgent(retryFixture.agent)
    expect(await retryDriver.evaluateActivatedSession({
      agent: retryFixture.agent,
      session: retryFixture.session,
    })).toEqual({ kind: 'applied' })
    await retryDriver.dispose()

    await expect(stat(pendingClearPath)).rejects.toMatchObject({ code: 'ENOENT' })
    expect(JSON.parse(await readFile(primaryPath, 'utf8')).paused).toBe(false)

    // After verified clear, a fresh OS process loads the session exactly once.
    expect(await runChildColdResume(DRIVER_MODULE_URL)).toEqual([sessionId])
  })

  it('treats pending-clear rmSync as the single commit point across rmSync failure vs post-delete statSync EIO', async () => {
    const home = await makeTempHome('dsh-pending-clear-commit-')
    const sessionId = 'sess-pending-clear-commit'
    const fixture = makeTestAgent(sessionId, {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const pendingClearPath = errorPausePendingClearFile(home, fixture.session)!

    const runChildColdResume = async (): Promise<string[]> => {
      const script = `
        import { LoopXContinuationDriver } from ${JSON.stringify(DRIVER_MODULE_URL)};
        const home = ${JSON.stringify(home)};
        const sessionId = ${JSON.stringify(sessionId)};
        const session = {
          id: sessionId,
          header: { version: 0, id: sessionId, createdAt: 1, cwd: '/fixture/project', seedLength: 0 },
          snapshotEvents: () => [
            { type: 'user/message', seq: 1, time: 1, data: { id: 'm1', role: 'user', content: [{ type: 'text', text: 'Loaded loopx.' }], source: { kind: 'skill-invocation', name: 'loopx', form: 'instructions' } } },
            { type: 'turn/end', seq: 2, time: 2, data: { turn: 0, reason: { kind: 'completed' } } },
          ],
          surface: { nodes: [] },
        };
        const resolved = [];
        const runner = async (_file, args) => {
          if (args.at(-1) === '--version') return { exitCode: 0, stdout: 'loopx 2.4.0\\n', stderr: '' };
          if (args.includes('resolve-agent-thread')) {
            return { exitCode: 0, stdout: JSON.stringify({ schema_version: 'loopx_thread_agent_binding_resolution_v0', ok: true, status: 'bound', host_surface: 'deepseek-harness-native', thread_id: sessionId, goal_id: 'g1', agent_id: 'a1', matches: [{ goal_id: 'g1', agent_id: 'a1' }] }), stderr: '' };
          }
          if (args.includes('goal-lifecycle')) {
            return { exitCode: 0, stdout: JSON.stringify({ schema_version: 'loopx_goal_activation_transition_v1', goal_id: 'g1', ok: true, dry_run: true, execute: false, written: false, partial_write: false, before_state: 'active', after_state: 'stopped', changed: true, readback: { schema_version: 'loopx_goal_activation_readback_v1', status: 'not_executed', verified: false } }), stderr: '' };
          }
          throw new Error('unexpected args: ' + args.join(' '));
        };
        const driver = new LoopXContinuationDriver({ isLiveAgent: () => false, errorPauseHome: home, diagnosticHome: home, runner, retryDelaysMs: [0, 0] });
        await driver.resumePersistedSessions(
          {
            async listSessions() { return [{ header: session.header, persisted: true }]; },
            async inspectSession(_id, inspect) { return inspect(session); },
          },
          {
            async resolveAgent(id) { resolved.push(String(id)); return { agent: { id, session } }; },
          },
          () => false,
          new AbortController().signal,
        );
        await driver.dispose();
        process.stdout.write(JSON.stringify(resolved));
      `
      const { stdout } = await execFileAsync(process.execPath, [
        '--no-warnings',
        '--experimental-transform-types',
        '--input-type=module',
        '-e',
        script,
      ])
      return JSON.parse(stdout) as string[]
    }

    // Pause session durably first.
    const pauseDriver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      errorPauseHome: home,
      diagnosticHome: home,
      runner: makeRunner({ shouldRun: false }),
      retryDelaysMs: [0, 0],
    })
    pauseDriver.observeAgent(fixture.agent)
    pauseDriver.onAgentError(fixture.agent)
    await pauseDriver.dispose()

    // Case 1: rmSync(pendingClear) itself fails -> Start fails closed AND restart loads 0 times.
    const origRmSync = fs.rmSync
    const origStatSync = fs.statSync
    let failedRmCount = 0
    try {
      fs.rmSync = ((...args: Parameters<typeof fs.rmSync>) => {
        if (String(args[0]) === pendingClearPath) {
          failedRmCount += 1
          throw Object.assign(new Error('injected EIO removing pending-clear'), { code: 'EIO' })
        }
        return (origRmSync as (...a: unknown[]) => unknown)(...args)
      }) as typeof fs.rmSync
      syncBuiltinESMExports()

      const failDriver = new LoopXContinuationDriver({
        isLiveAgent: () => true,
        errorPauseHome: home,
        diagnosticHome: home,
        runner: makeRunner({ shouldRun: true }),
        retryDelaysMs: [0, 0],
      })
      failDriver.observeAgent(fixture.agent)
      expect(await failDriver.evaluateActivatedSession({
        agent: fixture.agent,
        session: fixture.session,
      })).toEqual({ kind: 'unavailable', reason: 'evaluation_unavailable' })
      expect(fixture.nextTurn).toHaveLength(0)
      await failDriver.dispose()
    } finally {
      fs.rmSync = origRmSync
      syncBuiltinESMExports()
    }
    expect(failedRmCount).toBe(1)
    expect((await stat(pendingClearPath)).isFile()).toBe(true)
    expect(await runChildColdResume()).toEqual([])

    // Case 2: rmSync(pendingClear) succeeds, while any subsequent statSync(pendingClear) would throw EIO.
    // Because rmSync succeeded, the clear is committed -> Start succeeds AND restart loads 1 time.
    const mutableFs = fs as { statSync: typeof fs.statSync }
    let removedGuard = false
    try {
      fs.rmSync = ((...args: Parameters<typeof fs.rmSync>) => {
        const res = (origRmSync as (...a: unknown[]) => unknown)(...args)
        if (String(args[0]) === pendingClearPath) removedGuard = true
        return res
      }) as typeof fs.rmSync
      mutableFs.statSync = ((...args: Parameters<typeof fs.statSync>) => {
        if (removedGuard && String(args[0]) === pendingClearPath) {
          throw Object.assign(new Error('injected post-delete statSync EIO'), { code: 'EIO' })
        }
        return (origStatSync as (...a: unknown[]) => unknown)(...args)
      }) as typeof fs.statSync
      syncBuiltinESMExports()

      const retryFixture = makeTestAgent(sessionId, {
        events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
      })
      const okDriver = new LoopXContinuationDriver({
        isLiveAgent: () => true,
        errorPauseHome: home,
        diagnosticHome: home,
        runner: makeRunner({ shouldRun: false }),
        retryDelaysMs: [0, 0],
      })
      okDriver.observeAgent(retryFixture.agent)
      expect(await okDriver.evaluateActivatedSession({
        agent: retryFixture.agent,
        session: retryFixture.session,
      })).toEqual({ kind: 'applied' })
      await okDriver.dispose()
    } finally {
      fs.rmSync = origRmSync
      mutableFs.statSync = origStatSync
      syncBuiltinESMExports()
    }
    expect(removedGuard).toBe(true)
    await expect(stat(pendingClearPath)).rejects.toMatchObject({ code: 'ENOENT' })
    expect(await runChildColdResume()).toEqual([sessionId])
  })

  it('performs zero synchronous diagnostic log reads on normal user input for unpaused activated sessions', async () => {
    const home = await makeTempHome('dsh-zero-log-read-input-')
    const logsDir = join(home, 'logs')
    await mkdir(logsDir, { recursive: true })
    const activeLog = join(logsDir, 'dsh-loopx-driver.jsonl')
    const archiveLog = `${activeLog}.1`
    const line = `${JSON.stringify({ time: new Date().toISOString(), sessionId: 'other', kind: 'observe', status: 'idle', pad: 'x'.repeat(1024) })}\n`
    const chunk = line.repeat(2048) // ~2.2 MB per file
    await writeFile(activeLog, chunk, 'utf8')
    await writeFile(archiveLog, chunk, 'utf8')

    const fixture = makeTestAgent('sess-normal-input-zero-log-scan', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const driver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      errorPauseHome: home,
      diagnosticHome: home,
      runner: makeRunner({ shouldRun: false }),
      retryDelaysMs: [0, 0],
    })
    // Activation hydrates persisted pause state once; subsequent user messages must not scan logs.
    driver.observeAgent(fixture.agent)

    const origReadFileSync = fs.readFileSync
    let logReadCount = 0
    let logBytesRead = 0
    try {
      fs.readFileSync = ((...args: Parameters<typeof fs.readFileSync>) => {
        const result = (origReadFileSync as (...a: unknown[]) => unknown)(...args)
        const target = String(args[0])
        if (target === activeLog || target === archiveLog) {
          logReadCount += 1
          logBytesRead += typeof result === 'string'
            ? Buffer.byteLength(result, 'utf8')
            : Buffer.isBuffer(result)
              ? result.byteLength
              : 0
        }
        return result
      }) as typeof fs.readFileSync
      syncBuiltinESMExports()

      for (let i = 0; i < 3; i += 1) {
        const userMessage: UserMessage = {
          id: randomUUID(),
          role: 'user',
          content: [{ type: 'text', text: `human follow-up ${i}` }],
          source: { kind: 'user' },
        } as unknown as UserMessage
        driver.onInboxInserted(fixture.agent, userMessage)
      }
    } finally {
      fs.readFileSync = origReadFileSync
      syncBuiltinESMExports()
    }

    expect(logReadCount).toBe(0)
    expect(logBytesRead).toBe(0)

    // Pause protection remains intact when an error occurs, and subsequent user input clears it cleanly.
    driver.onAgentError(fixture.agent)
    expect(JSON.parse(await readFile(errorPauseFile(home, fixture.session)!, 'utf8')).paused).toBe(true)
    const resumeMsg: UserMessage = {
      id: randomUUID(),
      role: 'user',
      content: [{ type: 'text', text: 'resume after error' }],
      source: { kind: 'user' },
    } as unknown as UserMessage
    driver.onInboxInserted(fixture.agent, resumeMsg)
    expect(JSON.parse(await readFile(errorPauseFile(home, fixture.session)!, 'utf8')).paused).toBe(false)
    await driver.dispose()
  })

  it('preserves archive pause record on transient EIO during 5 MiB rotation, bounds writes, and retries cleanly on recovery', async () => {
    const home = await makeTempHome('dsh-archive-eio-rotation-')
    const sessionId = 'sess-archive-eio-rotation'
    const fixture = makeTestAgent(sessionId, {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const logsDir = join(home, 'logs')
    const activeLog = join(logsDir, 'dsh-loopx-driver.jsonl')
    const archiveLog = `${activeLog}.1`
    const promotedPausePath = errorPauseLogDirFile(home, fixture.session)!
    await mkdir(logsDir, { recursive: true })

    // Verify absent and empty archives still allow rotation cleanly.
    expect(preserveUnresolvedPauseRecordsBeforeRotation(logsDir, activeLog)).toBe(true)
    await writeFile(archiveLog, '', 'utf8')
    expect(preserveUnresolvedPauseRecordsBeforeRotation(logsDir, activeLog)).toBe(true)

    // Seed .1 with the sole fallback error-pause record (throughSeq=2), all dedicated pause files absent,
    // and fill the active log to >= 5 MiB so the next driver_start triggers rotation.
    const archivePauseLine = `${JSON.stringify({
      time: new Date().toISOString(),
      sessionId,
      kind: 'resume_pause_write_failed',
      throughSeq: 2,
      updatedAt: 1_700_000_000_000,
    })}\n`
    await writeFile(archiveLog, archivePauseLine, 'utf8')
    const padLine = `${JSON.stringify({ time: new Date().toISOString(), sessionId: 'other-session', kind: 'observe', pad: 'p'.repeat(4096) })}\n`
    const padCount = Math.ceil(DIAGNOSTIC_LOG_MAX_BYTES / Buffer.byteLength(padLine))
    await writeFile(activeLog, padLine.repeat(padCount), 'utf8')
    const initialActiveSize = (await stat(activeLog)).size
    expect(initialActiveSize).toBeGreaterThanOrEqual(DIAGNOSTIC_LOG_MAX_BYTES)

    // Inject a single transient EIO on the first readFileSync of .1 during rotation.
    const origReadFileSync = fs.readFileSync
    let injectedEioCount = 0
    let driver: LoopXContinuationDriver
    try {
      fs.readFileSync = ((...args: Parameters<typeof fs.readFileSync>) => {
        if (injectedEioCount === 0 && String(args[0]) === archiveLog) {
          injectedEioCount += 1
          throw Object.assign(new Error('injected transient EIO reading archive .1'), { code: 'EIO' })
        }
        return (origReadFileSync as (...a: unknown[]) => unknown)(...args)
      }) as typeof fs.readFileSync
      syncBuiltinESMExports()

      driver = new LoopXContinuationDriver({
        isLiveAgent: () => false,
        errorPauseHome: home,
        diagnosticHome: home,
        runner: makeRunner({ shouldRun: true }),
        retryDelaysMs: [0, 0],
      })
      await driver.flushDiagnostics()
    } finally {
      fs.readFileSync = origReadFileSync
      syncBuiltinESMExports()
    }

    expect(injectedEioCount).toBe(1)
    // Immediately after the transient EIO (before any retry):
    // .1 MUST NOT have been overwritten, and active log MUST NOT have grown past 5 MiB.
    expect(await readFile(archiveLog, 'utf8')).toBe(archivePauseLine)
    expect((await stat(activeLog)).size).toBe(initialActiveSize)
    await expect(stat(promotedPausePath)).rejects.toMatchObject({ code: 'ENOENT' })

    // Next diagnostic write (`driver_dispose`) retries rotation now that .1 is readable,
    // promotes the pause record into non-rolling storage, rotates the 5 MiB log, and reports dropped=1.
    await driver.dispose()
    expect((await stat(promotedPausePath)).isFile()).toBe(true)
    const promoted = JSON.parse(await readFile(promotedPausePath, 'utf8'))
    expect(promoted).toMatchObject({ sessionId, throughSeq: 2, paused: true })
    expect((await stat(activeLog)).size).toBeLessThan(DIAGNOSTIC_LOG_MAX_BYTES)
    const postRetryRecords = await readDiagnosticRecords(home)
    expect(postRetryRecords).toHaveLength(1)
    expect(postRetryRecords[0]).toMatchObject({ kind: 'driver_dispose', dropped: 1 })

    const runChildColdResume = async (targetHome: string): Promise<string[]> => {
      const script = `
        import { LoopXContinuationDriver } from ${JSON.stringify(DRIVER_MODULE_URL)};
        const home = ${JSON.stringify(targetHome)};
        const sessionId = ${JSON.stringify(sessionId)};
        const session = {
          id: sessionId,
          header: { version: 0, id: sessionId, createdAt: 1, cwd: '/fixture/project', seedLength: 0 },
          snapshotEvents: () => [
            { type: 'user/message', seq: 1, time: 1, data: { id: 'm1', role: 'user', content: [{ type: 'text', text: 'Loaded loopx.' }], source: { kind: 'skill-invocation', name: 'loopx', form: 'instructions' } } },
            { type: 'turn/end', seq: 2, time: 2, data: { turn: 0, reason: { kind: 'completed' } } },
          ],
          surface: { nodes: [] },
        };
        const resolved = [];
        const runner = async (_file, args) => {
          if (args.at(-1) === '--version') return { exitCode: 0, stdout: 'loopx 2.4.0\\n', stderr: '' };
          if (args.includes('resolve-agent-thread')) {
            return { exitCode: 0, stdout: JSON.stringify({ schema_version: 'loopx_thread_agent_binding_resolution_v0', ok: true, status: 'bound', host_surface: 'deepseek-harness-native', thread_id: sessionId, goal_id: 'g1', agent_id: 'a1', matches: [{ goal_id: 'g1', agent_id: 'a1' }] }), stderr: '' };
          }
          if (args.includes('goal-lifecycle')) {
            return { exitCode: 0, stdout: JSON.stringify({ schema_version: 'loopx_goal_activation_transition_v1', goal_id: 'g1', ok: true, dry_run: true, execute: false, written: false, partial_write: false, before_state: 'active', after_state: 'stopped', changed: true, readback: { schema_version: 'loopx_goal_activation_readback_v1', status: 'not_executed', verified: false } }), stderr: '' };
          }
          throw new Error('unexpected args: ' + args.join(' '));
        };
        const driver = new LoopXContinuationDriver({ isLiveAgent: () => false, errorPauseHome: home, diagnosticHome: home, runner, retryDelaysMs: [0, 0] });
        await driver.resumePersistedSessions(
          {
            async listSessions() { return [{ header: session.header, persisted: true }]; },
            async inspectSession(_id, inspect) { return inspect(session); },
          },
          {
            async resolveAgent(id) { resolved.push(String(id)); return { agent: { id, session } }; },
          },
          () => false,
          new AbortController().signal,
        );
        await driver.dispose();
        process.stdout.write(JSON.stringify(resolved));
      `
      const { stdout } = await execFileAsync(process.execPath, [
        '--no-warnings',
        '--experimental-transform-types',
        '--input-type=module',
        '-e',
        script,
      ])
      return JSON.parse(stdout) as string[]
    }

    // Separate OS process cold resume MUST keep the session paused (0 resolveAgent calls).
    expect(await runChildColdResume(home)).toEqual([])

    // Also verify the immediate-crash path: if the previous process crashes right after the
    // transient EIO (before any retry writes promotedPausePath), a separate OS process STILL
    // preserves the pause from .1 and loads 0 times, while its own rotation promotes the pause.
    const crashHome = await makeTempHome('dsh-archive-eio-crash-')
    const crashLogsDir = join(crashHome, 'logs')
    const crashActive = join(crashLogsDir, 'dsh-loopx-driver.jsonl')
    const crashArchive = `${crashActive}.1`
    await mkdir(crashLogsDir, { recursive: true })
    await writeFile(crashArchive, archivePauseLine, 'utf8')
    await writeFile(crashActive, padLine.repeat(padCount), 'utf8')
    let crashEioCount = 0
    try {
      fs.readFileSync = ((...args: Parameters<typeof fs.readFileSync>) => {
        if (crashEioCount === 0 && String(args[0]) === crashArchive) {
          crashEioCount += 1
          throw Object.assign(new Error('injected EIO before crash'), { code: 'EIO' })
        }
        return (origReadFileSync as (...a: unknown[]) => unknown)(...args)
      }) as typeof fs.readFileSync
      syncBuiltinESMExports()
      const crashWriter = new DriverDiagnosticsWriter({ home: crashHome })
      crashWriter.log('driver_start')
      await crashWriter.flush()
    } finally {
      fs.readFileSync = origReadFileSync
      syncBuiltinESMExports()
    }
    expect(crashEioCount).toBe(1)
    expect(await readFile(crashArchive, 'utf8')).toBe(archivePauseLine)
    await expect(stat(errorPauseLogDirFile(crashHome, fixture.session)!)).rejects.toMatchObject({ code: 'ENOENT' })
    expect(await runChildColdResume(crashHome)).toEqual([])
    expect((await stat(errorPauseLogDirFile(crashHome, fixture.session)!)).isFile()).toBe(true)

    // Also verify a standalone DriverDiagnosticsWriter reports cumulative dropped entries across retries.
    const retryHome = await makeTempHome('dsh-archive-eio-retry-dropped-')
    const retryLogsDir = join(retryHome, 'logs')
    const retryActive = join(retryLogsDir, 'dsh-loopx-driver.jsonl')
    const retryArchive = `${retryActive}.1`
    await mkdir(retryLogsDir, { recursive: true })
    await writeFile(retryArchive, archivePauseLine, 'utf8')
    await writeFile(retryActive, padLine.repeat(2), 'utf8')
    const retryInitialSize = (await stat(retryActive)).size
    const writer = new DriverDiagnosticsWriter({ home: retryHome, maxBytes: retryInitialSize - 10 })
    let retryEioCount = 0
    try {
      fs.readFileSync = ((...args: Parameters<typeof fs.readFileSync>) => {
        if (retryEioCount === 0 && String(args[0]) === retryArchive) {
          retryEioCount += 1
          throw Object.assign(new Error('injected EIO for retry test'), { code: 'EIO' })
        }
        return (origReadFileSync as (...a: unknown[]) => unknown)(...args)
      }) as typeof fs.readFileSync
      syncBuiltinESMExports()
      writer.log('observe', 'other-session', { step: 1 })
      writer.log('observe', 'other-session', { step: 2 })
      await writer.flush()
    } finally {
      fs.readFileSync = origReadFileSync
      syncBuiltinESMExports()
    }
    expect(retryEioCount).toBe(1)
    expect(await readFile(retryArchive, 'utf8')).toBe(archivePauseLine)
    expect((await stat(retryActive)).size).toBe(retryInitialSize)

    // After transient EIO clears, the next log retries rotation, promotes the pause record,
    // rotates the file, and records the dropped count.
    writer.log('observe', 'other-session', { step: 3 })
    await writer.flush()
    const freshRecords = (await readFile(retryActive, 'utf8'))
      .trim()
      .split('\n')
      .map(line => JSON.parse(line) as Record<string, unknown>)
    expect(freshRecords).toHaveLength(1)
    expect(freshRecords[0]).toMatchObject({ kind: 'observe', step: 3, dropped: 2 })
    expect((await stat(errorPauseLogDirFile(retryHome, fixture.session)!)).isFile()).toBe(true)
  })
})
