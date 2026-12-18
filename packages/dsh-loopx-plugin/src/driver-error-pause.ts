import { createHash, randomUUID } from 'node:crypto'
import {
  mkdirSync,
  readFileSync,
  renameSync,
  rmSync,
  statSync,
  writeFileSync,
} from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import type { Agent } from '@deepseek-ai/dsh-agent'
import type { UserMessage } from '@deepseek-ai/dsh-session'

const PAUSE_SCHEMA_VERSION = 1
const PAUSE_RECORD_MARKER = 'resume_pause_'

interface PersistedPauseRecord {
  readonly throughSeq: number
  readonly paused: boolean
  readonly updatedAt?: number | undefined
}

type PauseFileRead =
  | { readonly kind: 'absent' }
  | { readonly kind: 'valid'; readonly record: PersistedPauseRecord }
  | { readonly kind: 'corrupt' }

type DiagnosticScanResult =
  | { readonly kind: 'absent' }
  | { readonly kind: 'empty' }
  | { readonly kind: 'ok'; readonly matched: number }
  | { readonly kind: 'error' }

export interface WriteErrorPauseResult {
  readonly ok: boolean
  readonly durable: boolean
  readonly throughSeq: number
  readonly updatedAt: number
  readonly fallbackWritten: boolean
}

// Fail-closed in-process latch when disk persistence fails (survives Driver replacement
// in the same host process even when the entire DSH home is read-only).
const unverifiedPauseKey = Symbol.for('loopx.dsh.unverified-error-pause.v1')
const latchHost = globalThis as typeof globalThis & {
  [unverifiedPauseKey]?: Map<string, { readonly throughSeq: number; readonly updatedAt: number }>
}
const unverifiedPauseLatch = latchHost[unverifiedPauseKey] ??= new Map<string, { readonly throughSeq: number; readonly updatedAt: number }>()

let lastPauseTimestamp = 0

function nextPauseTimestamp(): number {
  lastPauseTimestamp = Math.max(Date.now(), lastPauseTimestamp + 1)
  return lastPauseTimestamp
}

function recordOf(value: unknown): Record<string, unknown> | undefined {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : undefined
}

function latchKey(home: string, sessionId: string): string {
  return `${resolve(home)}\0${sessionId}`
}

function sessionHash(sessionId: string): string {
  return createHash('sha256').update(sessionId).digest('hex')
}

export function errorPauseFile(home: string | undefined, session: Agent['session']): string | undefined {
  if (home === undefined) return undefined
  return join(home, 'dsh-loopx-driver-pauses', sessionHash(session.id))
}

export function errorPausePendingClearFile(home: string | undefined, session: Agent['session']): string | undefined {
  if (home === undefined) return undefined
  return join(home, 'dsh-loopx-driver-pauses', `${sessionHash(session.id)}.pending-clear`)
}

export function errorPauseFallbackFile(home: string | undefined, session: Agent['session']): string | undefined {
  if (home === undefined) return undefined
  return join(home, 'dsh-loopx-driver-pause-fallback', sessionHash(session.id))
}

export function errorPauseLogDirFile(home: string | undefined, session: Agent['session']): string | undefined {
  if (home === undefined) return undefined
  return join(home, 'logs', `dsh-loopx-driver-pause-${sessionHash(session.id)}.json`)
}

function errorPauseLogDirFileById(logsDir: string, sessionId: string): string {
  return join(logsDir, `dsh-loopx-driver-pause-${sessionHash(sessionId)}.json`)
}

function lastSessionSeq(session: Agent['session']): number {
  const events = session.snapshotEvents()
  const last = events.at(-1)
  return typeof last?.seq === 'number' ? last.seq : -1
}

function parsePausePayload(raw: string, expectedSessionId: string): PersistedPauseRecord | undefined {
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    return undefined
  }
  const saved = recordOf(parsed)
  if (saved === undefined) return undefined
  if (saved.schemaVersion !== undefined && saved.schemaVersion !== PAUSE_SCHEMA_VERSION) return undefined
  if (saved.sessionId !== undefined && saved.sessionId !== expectedSessionId) return undefined
  if (typeof saved.throughSeq !== 'number' || !Number.isFinite(saved.throughSeq)) return undefined
  if (typeof saved.paused !== 'boolean') return undefined
  const updatedAt = typeof saved.updatedAt === 'number' && Number.isFinite(saved.updatedAt)
    ? saved.updatedAt
    : undefined
  return { throughSeq: saved.throughSeq, paused: saved.paused, ...(updatedAt !== undefined ? { updatedAt } : {}) }
}

function readPauseFile(file: string, expectedSessionId: string): PauseFileRead {
  let exists = false
  try {
    const info = statSync(file, { throwIfNoEntry: false })
    if (info === undefined) return { kind: 'absent' }
    if (!info.isFile()) return { kind: 'corrupt' }
    exists = true
    const raw = readFileSync(file, 'utf8')
    const parsed = parsePausePayload(raw, expectedSessionId)
    return parsed === undefined ? { kind: 'corrupt' } : { kind: 'valid', record: parsed }
  } catch (error: unknown) {
    if (!exists && (error as NodeJS.ErrnoException)?.code === 'ENOENT') return { kind: 'absent' }
    return { kind: 'corrupt' }
  }
}

function writeAndVerifyPauseFile(
  file: string,
  sessionId: string,
  throughSeq: number,
  paused: boolean,
  updatedAt: number,
): boolean {
  let pending: string | undefined
  try {
    mkdirSync(dirname(file), { recursive: true })
    pending = `${file}.${randomUUID()}.tmp`
    const payload = JSON.stringify({
      schemaVersion: PAUSE_SCHEMA_VERSION,
      sessionId,
      throughSeq,
      paused,
      updatedAt,
    })
    writeFileSync(pending, payload, { mode: 0o600 })
    renameSync(pending, file)
    pending = undefined
    const verified = readPauseFile(file, sessionId)
    return verified.kind === 'valid'
      && verified.record.paused === paused
      && verified.record.throughSeq === throughSeq
      && verified.record.updatedAt === updatedAt
  } catch {
    if (pending !== undefined) {
      try { rmSync(pending, { force: true }) } catch { /* ignore cleanup failure */ }
    }
    return false
  }
}

function scanDiagnosticFilePauseEntries(
  filePath: string,
  perSession: Map<string, PersistedPauseRecord>,
  onlySessionId?: string,
): DiagnosticScanResult {
  let exists = false
  try {
    const info = statSync(filePath, { throwIfNoEntry: false })
    if (info === undefined) return { kind: 'absent' }
    if (!info.isFile()) return { kind: 'error' }
    exists = true
    if (info.size === 0) return { kind: 'empty' }
    const text = readFileSync(filePath, 'utf8')
    if (text.length === 0) return { kind: 'empty' }
    if (!text.includes(PAUSE_RECORD_MARKER)) return { kind: 'ok', matched: 0 }
    let matched = 0
    for (const line of text.split('\n')) {
      if (!line.includes(PAUSE_RECORD_MARKER)) continue
      let parsed: unknown
      try {
        parsed = JSON.parse(line)
      } catch {
        continue
      }
      const entry = recordOf(parsed)
      const sessionId = typeof entry?.sessionId === 'string' ? entry.sessionId : undefined
      if (sessionId === undefined) continue
      if (onlySessionId !== undefined && sessionId !== onlySessionId) continue
      if (entry?.kind !== 'resume_pause_write_failed' && entry?.kind !== 'resume_pause_cleared') continue
      if (typeof entry.throughSeq !== 'number' || !Number.isFinite(entry.throughSeq)) continue
      const parsedTime = typeof entry.updatedAt === 'number' && Number.isFinite(entry.updatedAt)
        ? entry.updatedAt
        : (typeof entry.time === 'string' ? Date.parse(entry.time) : Number.NaN)
      const updatedAt = Number.isFinite(parsedTime) ? parsedTime : undefined
      const candidate: PersistedPauseRecord = {
        throughSeq: entry.throughSeq,
        paused: entry.kind === 'resume_pause_write_failed',
        ...(updatedAt !== undefined ? { updatedAt } : {}),
      }
      const existing = perSession.get(sessionId)
      if (existing === undefined || candidate.throughSeq > existing.throughSeq) {
        perSession.set(sessionId, candidate)
      } else if (candidate.throughSeq === existing.throughSeq) {
        // Log entries are ordered chronologically; a later verified clear overrides an earlier failure.
        perSession.set(sessionId, candidate)
      }
      matched += 1
    }
    return { kind: 'ok', matched }
  } catch (error: unknown) {
    if (!exists && (error as NodeJS.ErrnoException)?.code === 'ENOENT') {
      return { kind: 'absent' }
    }
    return { kind: 'error' }
  }
}

function readDiagnosticFallbackPause(
  home: string,
  sessionId: string,
): { readonly kind: 'corrupt' } | { readonly kind: 'ok'; readonly record: PersistedPauseRecord | undefined } {
  const logFile = join(home, 'logs', 'dsh-loopx-driver.jsonl')
  const perSession = new Map<string, PersistedPauseRecord>()
  // Scan archived .1 first, then active log in full (never truncated by a rolling tail window).
  const archiveScan = scanDiagnosticFilePauseEntries(`${logFile}.1`, perSession, sessionId)
  if (archiveScan.kind === 'error') return { kind: 'corrupt' }
  const activeScan = scanDiagnosticFilePauseEntries(logFile, perSession, sessionId)
  if (activeScan.kind === 'error') return { kind: 'corrupt' }
  return { kind: 'ok', record: perSession.get(sessionId) }
}

/**
 * Promote any unresolved `resume_pause_write_failed` entries from an about-to-be-overwritten
 * `.1` diagnostic archive into dedicated non-rolling pause files inside `logsDir` so diagnostic
 * rotation can never evict an unrecovered error pause.
 *
 * Returns `false` if `.1` or active diagnostics cannot be reliably inspected or if an unresolved
 * pause record cannot be durably preserved (signaling the caller not to destructively overwrite `.1`).
 */
export function preserveUnresolvedPauseRecordsBeforeRotation(
  logsDir: string,
  logFilePath: string,
): boolean {
  const archivePath = `${logFilePath}.1`
  const perSession = new Map<string, PersistedPauseRecord>()
  const archiveScan = scanDiagnosticFilePauseEntries(archivePath, perSession)
  if (archiveScan.kind === 'error') return false
  if (archiveScan.kind === 'absent' || archiveScan.kind === 'empty' || perSession.size === 0) {
    return true
  }
  const activeScan = scanDiagnosticFilePauseEntries(logFilePath, perSession)
  if (activeScan.kind === 'error') return false
  for (const [sessionId, record] of perSession.entries()) {
    if (!record.paused) continue
    const target = errorPauseLogDirFileById(logsDir, sessionId)
    const existing = readPauseFile(target, sessionId)
    if (existing.kind === 'valid'
      && existing.record.paused
      && existing.record.throughSeq >= record.throughSeq) {
      continue
    }
    const updatedAt = record.updatedAt ?? nextPauseTimestamp()
    if (!writeAndVerifyPauseFile(target, sessionId, record.throughSeq, true, updatedAt)) {
      return false
    }
  }
  return true
}

function mergePersistedPause(
  current: PersistedPauseRecord | undefined,
  candidate: PersistedPauseRecord | undefined,
): PersistedPauseRecord | undefined {
  if (candidate === undefined) return current
  if (current === undefined) return candidate
  if (candidate.throughSeq > current.throughSeq) return candidate
  if (candidate.throughSeq < current.throughSeq) return current
  if (current.updatedAt !== undefined && candidate.updatedAt !== undefined) {
    if (candidate.updatedAt > current.updatedAt) return candidate
    if (candidate.updatedAt < current.updatedAt) return current
  }
  // When timestamps are missing or tied at equal sequence numbers, paused=true wins (fail closed).
  return {
    throughSeq: current.throughSeq,
    paused: current.paused || candidate.paused,
    ...(current.updatedAt !== undefined || candidate.updatedAt !== undefined
      ? { updatedAt: Math.max(current.updatedAt ?? 0, candidate.updatedAt ?? 0) }
      : {}),
  }
}

function clearOptionalPauseFile(
  file: string,
  sessionId: string,
  throughSeq: number,
  updatedAt: number,
): boolean {
  try {
    if (statSync(file, { throwIfNoEntry: false }) !== undefined) {
      rmSync(file, { force: true })
    }
    return statSync(file, { throwIfNoEntry: false }) === undefined
  } catch {
    return writeAndVerifyPauseFile(file, sessionId, throughSeq, false, updatedAt)
  }
}

function readPersistedErrorPauseState(
  home: string,
  session: Agent['session'],
): { readonly kind: 'corrupt' } | { readonly kind: 'ok'; readonly record: PersistedPauseRecord | undefined } {
  let persisted: PersistedPauseRecord | undefined
  for (const file of [
    errorPauseFile(home, session)!,
    errorPausePendingClearFile(home, session)!,
    errorPauseFallbackFile(home, session)!,
    errorPauseLogDirFile(home, session)!,
  ]) {
    const read = readPauseFile(file, session.id)
    if (read.kind === 'corrupt') return { kind: 'corrupt' }
    if (read.kind === 'valid') persisted = mergePersistedPause(persisted, read.record)
  }

  const diagnosticFallback = readDiagnosticFallbackPause(home, session.id)
  if (diagnosticFallback.kind === 'corrupt') return { kind: 'corrupt' }
  persisted = mergePersistedPause(persisted, diagnosticFallback.record)

  const latched = unverifiedPauseLatch.get(latchKey(home, session.id))
  if (latched !== undefined) {
    persisted = mergePersistedPause(persisted, {
      throughSeq: latched.throughSeq,
      paused: true,
      updatedAt: latched.updatedAt,
    })
  }
  return { kind: 'ok', record: persisted }
}

/**
 * Persist or clear a per-Session error pause with mandatory readback verification.
 *
 * Pause authority is kept independent of rolling diagnostics: if the primary pause
 * directory fails (for example, transiently read-only), atomic readback-verified
 * fallback markers are attempted in both the sibling fallback directory and a
 * dedicated non-rolling pause file inside `<home>/logs/`, alongside an in-process
 * fail-closed latch.
 */
export function writePersistedErrorPause(
  session: Agent['session'],
  home: string | undefined,
  paused: boolean,
): WriteErrorPauseResult {
  const throughSeq = lastSessionSeq(session)
  const updatedAt = nextPauseTimestamp()
  if (home === undefined) return { ok: true, durable: true, throughSeq, updatedAt, fallbackWritten: false }
  const primary = errorPauseFile(home, session)!
  const pendingClear = errorPausePendingClearFile(home, session)!
  const fallback = errorPauseFallbackFile(home, session)!
  const logDirFallback = errorPauseLogDirFile(home, session)!
  const key = latchKey(home, session.id)

  if (paused) {
    if (writeAndVerifyPauseFile(primary, session.id, throughSeq, true, updatedAt)) {
      unverifiedPauseLatch.delete(key)
      try { rmSync(pendingClear, { force: true }) } catch { /* primary already verified paused */ }
      try { rmSync(fallback, { force: true }) } catch { /* primary already verified paused */ }
      try { rmSync(logDirFallback, { force: true }) } catch { /* primary already verified paused */ }
      return { ok: true, durable: true, throughSeq, updatedAt, fallbackWritten: false }
    }
    unverifiedPauseLatch.set(key, { throughSeq, updatedAt })
    const secondaryWritten = writeAndVerifyPauseFile(fallback, session.id, throughSeq, true, updatedAt)
    const logDirWritten = secondaryWritten
      ? false
      : writeAndVerifyPauseFile(logDirFallback, session.id, throughSeq, true, updatedAt)
    const fallbackWritten = secondaryWritten || logDirWritten
    return { ok: false, durable: fallbackWritten, throughSeq, updatedAt, fallbackWritten }
  }

  // Clearing a pause uses a crash-safe multi-phase commit so neither a failed secondary
  // cleanup nor a failed primary readback verification can leave an unguarded `paused=false`
  // record across process restart:
  // 1. Write and readback-verify a cross-process pending-clear pause guard (`paused=true`)
  //    in the primary pause directory BEFORE touching any existing pause file.
  // 2. Remove or clear every secondary marker (`fallback`, `logDirFallback`).
  // 3. Write and readback-verify primary `paused=false` using the same `updatedAt` timestamp
  //    (so while the guard exists, equal-timestamp fail-closed merge preserves `paused=true`).
  // 4. Remove the pending-clear guard only after primary verification succeeds.
  //    Successful `rmSync(pendingClear)` is the single commit point: once the guard is
  //    removed from disk, do not run a post-delete `statSync` that could fail transiently
  //    and contradict an already-committed clear.
  const guardWritten = writeAndVerifyPauseFile(pendingClear, session.id, throughSeq, true, updatedAt)
  if (!guardWritten) {
    return { ok: false, durable: false, throughSeq, updatedAt, fallbackWritten: false }
  }
  const fallbackCleared = clearOptionalPauseFile(fallback, session.id, throughSeq, updatedAt)
  const logDirCleared = fallbackCleared
    ? clearOptionalPauseFile(logDirFallback, session.id, throughSeq, updatedAt)
    : false
  if (!fallbackCleared || !logDirCleared) {
    return { ok: false, durable: false, throughSeq, updatedAt, fallbackWritten: false }
  }
  const primaryCleared = writeAndVerifyPauseFile(primary, session.id, throughSeq, false, updatedAt)
  if (!primaryCleared) {
    return { ok: false, durable: false, throughSeq, updatedAt, fallbackWritten: false }
  }
  let guardRemoved = false
  try {
    rmSync(pendingClear, { force: true })
    guardRemoved = true
  } catch {
    guardRemoved = false
  }
  if (guardRemoved) unverifiedPauseLatch.delete(key)
  return { ok: guardRemoved, durable: guardRemoved, throughSeq, updatedAt, fallbackWritten: false }
}

/**
 * Returns true if any persisted, fallback, diagnostic, or latched error-pause
 * marker currently holds this Session paused (or corrupt/fail-closed).
 */
export function hasPersistedErrorPauseMarker(
  session: Agent['session'],
  home: string | undefined,
): boolean {
  if (home === undefined) return false
  try {
    const state = readPersistedErrorPauseState(home, session)
    return state.kind === 'corrupt' || state.record?.paused === true
  } catch {
    return true
  }
}

export interface SessionErrorPauseInspection {
  readonly paused: boolean
  readonly hasPersistedMarker: boolean
}

/**
 * Inspect both the effective error-pause state and whether a persisted/fallback/diagnostic
 * pause marker is currently active on disk, in a single pass.
 */
export function inspectSessionErrorPause(
  session: Agent['session'],
  home: string | undefined,
  isContinuationMessage: (message: UserMessage) => boolean,
): SessionErrorPauseInspection {
  let paused = false
  let hasPersistedMarker = false
  let throughSeq: number | undefined
  let driverTurn = false
  try {
    if (home !== undefined) {
      const state = readPersistedErrorPauseState(home, session)
      if (state.kind === 'corrupt') return { paused: true, hasPersistedMarker: true }
      if (state.record !== undefined) {
        throughSeq = state.record.throughSeq
        paused = state.record.paused
        hasPersistedMarker = state.record.paused
      }
    }

    for (const event of session.snapshotEvents()) {
      if (event.type === 'turn/start') driverTurn = false
      if (event.type === 'user/message') {
        if ((throughSeq === undefined || event.seq > throughSeq) && event.data.source.kind === 'user') {
          paused = false
        }
        if (isContinuationMessage(event.data)) driverTurn = true
      }
      if (event.type !== 'turn/end') continue
      // A later admitted LoopX Turn records successful recovery. Completing
      // unrelated automatic input is not permission to resume LoopX.
      if (throughSeq === undefined || event.seq > throughSeq) {
        if (event.data.reason.kind === 'completed' && driverTurn) paused = false
        if (event.data.reason.kind === 'aborted'
          || event.data.reason.kind === 'max-tokens'
          || event.data.reason.kind === 'error') {
          paused = true
        }
      }
      driverTurn = false
    }
  } catch {
    return { paused: true, hasPersistedMarker: true }
  }
  return { paused, hasPersistedMarker }
}

/**
 * Determine whether a Session is held by a persisted or history-observed error pause.
 *
 * Fails closed (`true`) when any persisted pause file is corrupt or unreadable, when a
 * pause write previously failed without verified recovery, or when Session history ends
 * on an unrecovered error/abort/max-tokens boundary.
 */
export function sessionErrorPause(
  session: Agent['session'],
  home: string | undefined,
  isContinuationMessage: (message: UserMessage) => boolean,
): boolean {
  return inspectSessionErrorPause(session, home, isContinuationMessage).paused
}
