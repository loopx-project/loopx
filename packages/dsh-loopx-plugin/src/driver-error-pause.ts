import { createHash, randomUUID } from 'node:crypto'
import {
  closeSync,
  mkdirSync,
  openSync,
  readFileSync,
  readSync,
  renameSync,
  rmSync,
  statSync,
  writeFileSync,
} from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import type { Agent } from '@deepseek-ai/dsh-agent'
import type { UserMessage } from '@deepseek-ai/dsh-session'

const PAUSE_SCHEMA_VERSION = 1
const DIAGNOSTIC_TAIL_MAX_BYTES = 256 * 1024

interface PersistedPauseRecord {
  readonly throughSeq: number
  readonly paused: boolean
  readonly updatedAt?: number | undefined
}

type PauseFileRead =
  | { readonly kind: 'absent' }
  | { readonly kind: 'valid'; readonly record: PersistedPauseRecord }
  | { readonly kind: 'corrupt' }

export interface WriteErrorPauseResult {
  readonly ok: boolean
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

export function errorPauseFallbackFile(home: string | undefined, session: Agent['session']): string | undefined {
  if (home === undefined) return undefined
  return join(home, 'dsh-loopx-driver-pause-fallback', sessionHash(session.id))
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

function readDiagnosticTailFallbackPause(home: string, sessionId: string): PersistedPauseRecord | undefined {
  const logFile = join(home, 'logs', 'dsh-loopx-driver.jsonl')
  try {
    const info = statSync(logFile, { throwIfNoEntry: false })
    if (info === undefined || !info.isFile() || info.size === 0) return undefined
    const readSize = Math.min(info.size, DIAGNOSTIC_TAIL_MAX_BYTES)
    const offset = info.size - readSize
    const buffer = Buffer.alloc(readSize)
    const fd = openSync(logFile, 'r')
    try {
      readSync(fd, buffer, 0, readSize, offset)
    } finally {
      closeSync(fd)
    }
    let text = buffer.toString('utf8')
    if (offset > 0) {
      const firstNewline = text.indexOf('\n')
      text = firstNewline === -1 ? '' : text.slice(firstNewline + 1)
    }
    let latest: PersistedPauseRecord | undefined
    for (const line of text.split('\n')) {
      if (!line.trim()) continue
      let parsed: unknown
      try {
        parsed = JSON.parse(line)
      } catch {
        continue
      }
      const entry = recordOf(parsed)
      if (entry?.sessionId !== sessionId) continue
      if (entry.kind !== 'resume_pause_write_failed' && entry.kind !== 'resume_pause_cleared') continue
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
      if (latest === undefined || candidate.throughSeq > latest.throughSeq) {
        latest = candidate
      } else if (candidate.throughSeq === latest.throughSeq) {
        // Log entries are ordered chronologically; a later verified clear overrides an earlier failure.
        latest = candidate
      }
    }
    return latest
  } catch {
    return undefined
  }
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

/**
 * Persist or clear a per-Session error pause with mandatory readback verification.
 *
 * When setting `paused = true` fails on the primary pause directory (for example,
 * a transiently read-only directory), a sibling fail-closed fallback marker and an
 * in-process unverified latch are recorded so cold-start restart resume refuses to
 * auto-load the Session until verified recovery or explicit human input.
 */
export function writePersistedErrorPause(
  session: Agent['session'],
  home: string | undefined,
  paused: boolean,
): WriteErrorPauseResult {
  const throughSeq = lastSessionSeq(session)
  const updatedAt = nextPauseTimestamp()
  if (home === undefined) return { ok: true, throughSeq, updatedAt, fallbackWritten: false }
  const primary = errorPauseFile(home, session)!
  const fallback = errorPauseFallbackFile(home, session)!
  const key = latchKey(home, session.id)

  if (paused) {
    if (writeAndVerifyPauseFile(primary, session.id, throughSeq, true, updatedAt)) {
      unverifiedPauseLatch.delete(key)
      try { rmSync(fallback, { force: true }) } catch { /* primary already verified paused */ }
      return { ok: true, throughSeq, updatedAt, fallbackWritten: false }
    }
    unverifiedPauseLatch.set(key, { throughSeq, updatedAt })
    const fallbackWritten = writeAndVerifyPauseFile(fallback, session.id, throughSeq, true, updatedAt)
    return { ok: false, throughSeq, updatedAt, fallbackWritten }
  }

  // Clearing a pause requires primary write + readback AND removing or clearing any fallback marker.
  const primaryCleared = writeAndVerifyPauseFile(primary, session.id, throughSeq, false, updatedAt)
  let fallbackCleared = true
  if (primaryCleared) {
    try {
      if (statSync(fallback, { throwIfNoEntry: false }) !== undefined) {
        rmSync(fallback, { force: true })
      }
    } catch {
      fallbackCleared = writeAndVerifyPauseFile(fallback, session.id, throughSeq, false, updatedAt)
    }
  } else {
    fallbackCleared = false
  }
  const ok = primaryCleared && fallbackCleared
  if (ok) unverifiedPauseLatch.delete(key)
  return { ok, throughSeq, updatedAt, fallbackWritten: false }
}

/**
 * Returns true if any persisted, fallback, diagnostic-tail, or latched error-pause
 * marker currently holds this Session paused (or corrupt/fail-closed).
 */
export function hasPersistedErrorPauseMarker(
  session: Agent['session'],
  home: string | undefined,
): boolean {
  if (home === undefined) return false
  try {
    let persisted: PersistedPauseRecord | undefined
    const primary = readPauseFile(errorPauseFile(home, session)!, session.id)
    if (primary.kind === 'corrupt') return true
    if (primary.kind === 'valid') persisted = mergePersistedPause(persisted, primary.record)

    const fallback = readPauseFile(errorPauseFallbackFile(home, session)!, session.id)
    if (fallback.kind === 'corrupt') return true
    if (fallback.kind === 'valid') persisted = mergePersistedPause(persisted, fallback.record)

    persisted = mergePersistedPause(persisted, readDiagnosticTailFallbackPause(home, session.id))

    const latched = unverifiedPauseLatch.get(latchKey(home, session.id))
    if (latched !== undefined) {
      persisted = mergePersistedPause(persisted, {
        throughSeq: latched.throughSeq,
        paused: true,
        updatedAt: latched.updatedAt,
      })
    }
    return persisted?.paused === true
  } catch {
    return true
  }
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
  let paused = false
  let throughSeq: number | undefined
  let driverTurn = false
  try {
    if (home !== undefined) {
      let persisted: PersistedPauseRecord | undefined
      const primary = readPauseFile(errorPauseFile(home, session)!, session.id)
      if (primary.kind === 'corrupt') return true
      if (primary.kind === 'valid') persisted = mergePersistedPause(persisted, primary.record)

      const fallback = readPauseFile(errorPauseFallbackFile(home, session)!, session.id)
      if (fallback.kind === 'corrupt') return true
      if (fallback.kind === 'valid') persisted = mergePersistedPause(persisted, fallback.record)

      const diagFallback = readDiagnosticTailFallbackPause(home, session.id)
      persisted = mergePersistedPause(persisted, diagFallback)

      const latched = unverifiedPauseLatch.get(latchKey(home, session.id))
      if (latched !== undefined) {
        persisted = mergePersistedPause(persisted, {
          throughSeq: latched.throughSeq,
          paused: true,
          updatedAt: latched.updatedAt,
        })
      }

      if (persisted !== undefined) {
        throughSeq = persisted.throughSeq
        paused = persisted.paused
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
    return true
  }
  return paused
}
