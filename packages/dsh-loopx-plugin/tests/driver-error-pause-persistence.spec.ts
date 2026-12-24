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
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { afterEach, beforeAll, describe, expect, it } from 'vitest'
import type { UserMessage } from '@deepseek-ai/dsh-session'
import { LoopXContinuationDriver } from '../src/driver.ts'
import type {
  HostSessionController,
  HostSessionQuery,
} from '../src/driver.ts'
import { DriverDiagnosticsWriter } from '../src/driver-diagnostics.ts'
import {
  errorPauseFile,
  errorPauseLogDirFile,
  errorPausePendingClearFile,
  writePersistedErrorPause,
} from '../src/driver-error-pause.ts'
import {
  clearInProcessUnverifiedPauseLatch,
  ensureBuiltDriverModuleUrl,
  makeRunner,
  makeSkillInvocationEvent,
  makeTestAgent,
  makeTurnEndEvent,
  makeUserEvent,
  readDiagnosticRecords,
  runChildColdResume,
  waitFor,
} from './driver-resume-fixtures.ts'

describe('DSH driver durable error-pause persistence', () => {
  const tempDirs: string[] = []
  const restoredModes: Array<{ path: string; mode: number }> = []
  let builtDriverUrl = ''

  beforeAll(() => {
    builtDriverUrl = ensureBuiltDriverModuleUrl()
  })

  async function makeTempHome(prefix = 'dsh-pause-persist-'): Promise<string> {
    const dir = await mkdtemp(join(tmpdir(), prefix))
    tempDirs.push(dir)
    return dir
  }

  afterEach(async () => {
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

  it('fails closed on corrupt pause files and falls back to dedicated non-rolling logs pause storage', async () => {
    const home = await makeTempHome('dsh-fail-closed-')

    const corruptSession = makeTestAgent('sess-corrupt-pause', {
      events: [makeSkillInvocationEvent(1)],
    })
    const corruptFile = errorPauseFile(home, corruptSession.session)!
    await mkdir(dirname(corruptFile), { recursive: true })
    await writeFile(corruptFile, '{not valid json', 'utf8')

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

    clearInProcessUnverifiedPauseLatch()
    const fallbackPath = errorPauseLogDirFile(home, unwritableSession.session)!
    expect((await stat(fallbackPath)).isFile()).toBe(true)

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

    // First GoalBar Start while primary pauseDir is still read-only (0o500) must fail closed.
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
    expect(await runChildColdResume(home, 'sess-unwritable-pause', builtDriverUrl)).toEqual([])

    // Restore primary pauseDir permissions and retry GoalBar Start: queues once and persists paused=false.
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

    expect(await runChildColdResume(home, 'sess-unwritable-pause', builtDriverUrl)).toEqual(['sess-unwritable-pause'])

    // Permission swap regression: fallback written in logs/ while primary 0o500, then primary 0o700
    // and logs/ 0o500 -> GoalBar Start fails closed, cold restart stays paused, and restoring logs/
    // allows GoalBar Start to commit the clear.
    const swapHome = await makeTempHome('dsh-fallback-clear-fail-')
    const swapSession = makeTestAgent('sess-fallback-clear-fail', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const swapPrimaryDir = dirname(errorPauseFile(swapHome, swapSession.session)!)
    const swapFallbackPath = errorPauseLogDirFile(swapHome, swapSession.session)!
    const swapFallbackDir = dirname(swapFallbackPath)
    await mkdir(swapPrimaryDir, { recursive: true })
    await chmod(swapPrimaryDir, 0o500)
    restoredModes.push({ path: swapPrimaryDir, mode: 0o700 }, { path: swapFallbackDir, mode: 0o700 })

    const swapPauseDriver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      errorPauseHome: swapHome,
      diagnosticHome: swapHome,
      runner: makeRunner({ shouldRun: false }),
      retryDelaysMs: [0, 0],
    })
    swapPauseDriver.observeAgent(swapSession.agent)
    swapPauseDriver.onAgentError(swapSession.agent)
    await swapPauseDriver.dispose()
    expect((await stat(swapFallbackPath)).isFile()).toBe(true)

    await chmod(swapPrimaryDir, 0o700)
    await chmod(swapFallbackDir, 0o500)
    clearInProcessUnverifiedPauseLatch()

    const swapLive = makeTestAgent('sess-fallback-clear-fail', {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const swapStartDriver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      errorPauseHome: swapHome,
      diagnosticHome: swapHome,
      runner: makeRunner({ shouldRun: true }),
      makeTurnInstanceId: () => 'turn-fallback-clear-retry',
      retryDelaysMs: [0, 0],
    })
    swapStartDriver.observeAgent(swapLive.agent)
    expect(await swapStartDriver.evaluateActivatedSession({
      agent: swapLive.agent,
      session: swapLive.session,
    })).toEqual({ kind: 'unavailable', reason: 'evaluation_unavailable' })
    expect(swapLive.nextTurn).toHaveLength(0)

    clearInProcessUnverifiedPauseLatch()
    expect(await runChildColdResume(swapHome, 'sess-fallback-clear-fail', builtDriverUrl)).toEqual([])

    await chmod(swapFallbackDir, 0o700)
    expect(await swapStartDriver.evaluateActivatedSession({
      agent: swapLive.agent,
      session: swapLive.session,
    })).toEqual({ kind: 'applied' })
    await waitFor(() => swapLive.nextTurn.length === 1)
    await swapStartDriver.dispose()
    clearInProcessUnverifiedPauseLatch()
    expect(await runChildColdResume(swapHome, 'sess-fallback-clear-fail', builtDriverUrl)).toEqual(['sess-fallback-clear-fail'])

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

  it('never lets an unreadable mode-000 diagnostic log block never-paused or cleared sessions at cold start', async () => {
    const home = await makeTempHome('dsh-unreadable-diag-log-')
    const logsDir = join(home, 'logs')
    const activeLog = join(logsDir, 'dsh-loopx-driver.jsonl')
    const archiveLog = `${activeLog}.1`
    await mkdir(logsDir, { recursive: true })
    await writeFile(activeLog, '{"kind":"observe"}\n', { mode: 0o600 })
    await writeFile(archiveLog, '{"kind":"observe"}\n', { mode: 0o600 })

    // Session A: never paused.
    const neverPausedId = 'sess-never-paused-unreadable-log'
    // Session B: paused once, then durably cleared.
    const clearedId = 'sess-cleared-unreadable-log'
    const clearedFixture = makeTestAgent(clearedId, {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    expect(writePersistedErrorPause(clearedFixture.session, home, true).ok).toBe(true)
    expect(writePersistedErrorPause(clearedFixture.session, home, false).ok).toBe(true)

    await chmod(activeLog, 0o000)
    await chmod(archiveLog, 0o000)
    restoredModes.push({ path: activeLog, mode: 0o600 }, { path: archiveLog, mode: 0o600 })

    // Confirm diagnostic logs are genuinely unreadable on this host (non-root check).
    const runningAsRoot = typeof process.getuid === 'function' && process.getuid() === 0
    if (!runningAsRoot) {
      await expect(readFile(activeLog, 'utf8')).rejects.toMatchObject({ code: 'EACCES' })
    }

    expect(await runChildColdResume(home, neverPausedId, builtDriverUrl)).toEqual([neverPausedId])
    expect(await runChildColdResume(home, clearedId, builtDriverUrl)).toEqual([clearedId])
  })

  it('keeps dedicated non-rolling pause durable across >320 KiB diagnostic growth and double rotation', async () => {
    const home = await makeTempHome('dsh-logdir-pause-rotate-')
    const sessionId = 'sess-both-pause-dir-blocked'
    const sess = makeTestAgent(sessionId, {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const primaryDir = dirname(errorPauseFile(home, sess.session)!)
    await mkdir(primaryDir, { recursive: true })
    await chmod(primaryDir, 0o500)
    restoredModes.push({ path: primaryDir, mode: 0o700 })

    const driver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      errorPauseHome: home,
      diagnosticHome: home,
      runner: makeRunner({ shouldRun: false }),
      retryDelaysMs: [0, 0],
    })
    driver.observeAgent(sess.agent)
    driver.onAgentError(sess.agent)
    await driver.dispose()

    const fallbackPausePath = errorPauseLogDirFile(home, sess.session)!
    expect((await stat(fallbackPausePath)).isFile()).toBe(true)

    // Grow diagnostics past 320 KiB and force multiple rotations overwriting .1.
    const logPath = join(home, 'logs', 'dsh-loopx-driver.jsonl')
    const fillerLine = `${JSON.stringify({ time: new Date().toISOString(), sessionId: 'other-session', kind: 'observe', status: 'idle', pad: 'z'.repeat(1024) })}\n`
    await appendFile(logPath, fillerLine.repeat(320), 'utf8')
    expect((await stat(logPath)).size).toBeGreaterThan(300 * 1024)

    const rotatingWriter = new DriverDiagnosticsWriter({ home, maxBytes: 1024 })
    for (let i = 0; i < 8; i += 1) {
      rotatingWriter.log('observe', 'other-session', { seq: i, pad: 'w'.repeat(400) })
    }
    await rotatingWriter.flush()

    await chmod(primaryDir, 0o700)
    expect((await stat(fallbackPausePath)).isFile()).toBe(true)
    expect(await runChildColdResume(home, sessionId, builtDriverUrl)).toEqual([])

    // Explicit GoalBar Start clears both primary and fallback pause files and unblocks cold resume.
    const live = makeTestAgent(sessionId, {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const clearDriver = new LoopXContinuationDriver({
      isLiveAgent: () => true,
      errorPauseHome: home,
      diagnosticHome: home,
      runner: makeRunner({ shouldRun: false }),
      retryDelaysMs: [0, 0],
    })
    clearDriver.observeAgent(live.agent)
    expect(await clearDriver.evaluateActivatedSession({ agent: live.agent, session: live.session })).toEqual({ kind: 'applied' })
    await clearDriver.dispose()
    expect(await runChildColdResume(home, sessionId, builtDriverUrl)).toEqual([sessionId])
  })

  it('keeps pause durable across restart when primary readback throws EIO right after atomic renameSync', async () => {
    const home = await makeTempHome('dsh-post-rename-eio-')
    const sessionId = 'sess-post-rename-eio'
    const fixture = makeTestAgent(sessionId, {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const primaryPath = errorPauseFile(home, fixture.session)!
    const pendingClearPath = errorPausePendingClearFile(home, fixture.session)!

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
          throw Object.assign(new Error('injected EIO on primary pause readback'), { code: 'EIO' })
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

    expect(primaryRenamed).toBe(true)
    expect(injectedEioCount).toBe(1)
    expect(JSON.parse(await readFile(primaryPath, 'utf8')).paused).toBe(false)
    expect(JSON.parse(await readFile(pendingClearPath, 'utf8')).paused).toBe(true)
    expect(await readFile(join(home, 'logs', 'dsh-loopx-driver.jsonl'), 'utf8')).toContain('"kind":"resume_pause_clear_failed"')
    expect(await runChildColdResume(home, sessionId, builtDriverUrl)).toEqual([])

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
    expect(await runChildColdResume(home, sessionId, builtDriverUrl)).toEqual([sessionId])
  })

  it('treats pending-clear rmSync as the single commit point across rmSync failure vs post-delete statSync EIO', async () => {
    const home = await makeTempHome('dsh-pending-clear-commit-')
    const sessionId = 'sess-pending-clear-commit'
    const fixture = makeTestAgent(sessionId, {
      events: [makeSkillInvocationEvent(1), makeTurnEndEvent(2, 'completed')],
    })
    const pendingClearPath = errorPausePendingClearFile(home, fixture.session)!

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
    expect(await runChildColdResume(home, sessionId, builtDriverUrl)).toEqual([])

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
    expect(await runChildColdResume(home, sessionId, builtDriverUrl)).toEqual([sessionId])
  })

  it('performs zero synchronous diagnostic log reads on normal user input for unpaused activated sessions', async () => {
    const home = await makeTempHome('dsh-zero-log-read-input-')
    const logsDir = join(home, 'logs')
    await mkdir(logsDir, { recursive: true })
    const activeLog = join(logsDir, 'dsh-loopx-driver.jsonl')
    const archiveLog = `${activeLog}.1`
    const line = `${JSON.stringify({ time: new Date().toISOString(), sessionId: 'other', kind: 'observe', status: 'idle', pad: 'x'.repeat(1024) })}\n`
    const chunk = line.repeat(2048)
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
})
