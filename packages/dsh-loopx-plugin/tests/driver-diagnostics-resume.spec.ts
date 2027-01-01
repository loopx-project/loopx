import fs from 'node:fs'
import {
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
import { join, resolve } from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Context } from '@deepseek-ai/cordis'
import type { SessionId, UserMessage } from '@deepseek-ai/dsh-session'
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
import { writePersistedErrorPause } from '../src/driver-error-pause.ts'
import {
  clearInProcessUnverifiedPauseLatch,
  makeGoalChangeEvent,
  makeRunner,
  makeSkillInvocationEvent,
  makeTestAgent,
  makeTurnEndEvent,
  makeUserEvent,
  readDiagnosticRecords,
  waitFor,
} from './driver-resume-fixtures.ts'
import type { TestSessionFixture } from './driver-resume-fixtures.ts'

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

      const delayed = makeTestAgent('sess-delayed-activation')
      driver.observeAgent(delayed.agent)
      driver.onAgentStatus(delayed.agent, 'idle')
      expect(syncFsReads).toEqual([])
      expect(delayed.nextTurn).toHaveLength(0)

      const skillEvent = makeSkillInvocationEvent(1)
      delayed.appendEvent(skillEvent)
      driver.onSessionEvent(delayed.agent, skillEvent)
      expect(syncFsReads.length).toBeGreaterThan(0)
      await new Promise<void>(resolvePromise => setTimeout(resolvePromise, 40))
      expect(delayed.nextTurn).toHaveLength(0)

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

    for (let index = 0; index < 8; index += 1) {
      writer.log('burst', 'sess-burst', { index })
    }
    releaseFirstWrite()
    await writer.flush()

    writer.log('after_burst', 'sess-burst', {})
    await writer.flush()

    expect(appended.map(entry => entry.kind)).toEqual(['burst', 'burst', 'burst', 'burst', 'after_burst'])
    expect(appended.at(-1)?.dropped).toBe(4)
  })

  it('rotates the diagnostics JSONL at maxBytes and survives unwritable home recovery', async () => {
    const root = await makeTempHome('dsh-diag-rotate-')
    const blockedHome = join(root, 'blocked-home')
    await writeFile(blockedHome, 'not a directory', 'utf8')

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

    await rm(blockedHome, { force: true })
    await mkdir(blockedHome, { recursive: true })
    await driver.dispose()

    const logFile = join(blockedHome, 'logs', 'dsh-loopx-driver.jsonl')
    const recordsAfterRecovery = await readDiagnosticRecords(blockedHome)
    expect(recordsAfterRecovery.some(entry => entry.kind === 'driver_dispose')).toBe(true)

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

    for (let index = 0; index < 25; index += 1) {
      const id = `sess-extra-${index}`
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
