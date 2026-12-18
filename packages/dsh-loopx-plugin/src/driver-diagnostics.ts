import { appendFile, mkdir, rename, stat } from 'node:fs/promises'
import { homedir } from 'node:os'
import { join, resolve } from 'node:path'
import { preserveUnresolvedPauseRecordsBeforeRotation } from './driver-error-pause.ts'

export const DIAGNOSTIC_LOG_MAX_BYTES = 5 * 1024 * 1024
export const NOT_READY_LOG_INTERVAL_MS = 60_000
export const DIAGNOSTIC_QUEUE_MAX_ENTRIES = 256
export const DIAGNOSTIC_QUEUE_MAX_BYTES = 512 * 1024
const CRITICAL_PAUSE_OVERFLOW_BYTES = 64 * 1024

export interface DriverDiagnosticsIo {
  readonly stat: (path: string) => Promise<{ readonly size: number } | undefined>
  readonly mkdir: (path: string, options: { readonly recursive: boolean }) => Promise<void>
  readonly rename: (from: string, to: string) => Promise<void>
  readonly appendFile: (path: string, data: string, options: { readonly mode: number }) => Promise<void>
}

export interface DriverDiagnosticsOptions {
  readonly home?: string | undefined
  readonly io?: DriverDiagnosticsIo | undefined
  readonly maxBytes?: number | undefined
  readonly maxQueueEntries?: number | undefined
  readonly maxQueueBytes?: number | undefined
  readonly notReadyIntervalMs?: number | undefined
  readonly now?: (() => number) | undefined
}

interface QueuedDiagnostic {
  readonly line: string
  readonly bytes: number
  readonly critical: boolean
  readonly droppedIncluded: number
}

const defaultDiagnosticsIo: DriverDiagnosticsIo = Object.freeze({
  async stat(path: string) {
    try {
      const info = await stat(path)
      return { size: info.size }
    } catch (error: unknown) {
      if ((error as NodeJS.ErrnoException)?.code === 'ENOENT') return undefined
      throw error
    }
  },
  async mkdir(path: string, options: { readonly recursive: boolean }) {
    await mkdir(path, options)
  },
  async rename(from: string, to: string) {
    await rename(from, to)
  },
  async appendFile(path: string, data: string, options: { readonly mode: number }) {
    await appendFile(path, data, options)
  },
})

/** Match @deepseek-ai/dsh-home-paths without requiring it on older hosts. */
export function resolveDshHome(): string {
  const home = process.env.DSH_HOME
  if (!home?.trim()) return resolve(homedir(), '.dsh')
  if (home === '~') return resolve(homedir())
  if (home.startsWith('~/') || home.startsWith('~\\')) return resolve(join(homedir(), home.slice(2)))
  return resolve(home)
}

/**
 * Bounded, non-blocking async JSONL diagnostics writer for the DSH LoopX Driver.
 *
 * Host event callbacks enqueue records without performing synchronous disk I/O.
 * Slow disks, write errors, or queue saturation never block callbacks or throw
 * into the Driver; records drain serially in FIFO order with 5 MiB rotation.
 */
export class DriverDiagnosticsWriter {
  readonly logsDir: string
  readonly filePath: string
  private readonly io: DriverDiagnosticsIo
  private readonly maxBytes: number
  private readonly maxQueueEntries: number
  private readonly maxQueueBytes: number
  private readonly notReadyIntervalMs: number
  private readonly now: () => number
  private readonly lastNotReady = new Map<string, { readonly signature: string; readonly time: number }>()
  private readonly queue: QueuedDiagnostic[] = []
  private queuedBytes = 0
  private droppedCount = 0
  private draining: Promise<void> | undefined

  constructor(options: DriverDiagnosticsOptions = {}) {
    const home = options.home ?? resolveDshHome()
    this.logsDir = join(home, 'logs')
    this.filePath = join(this.logsDir, 'dsh-loopx-driver.jsonl')
    this.io = options.io ?? defaultDiagnosticsIo
    this.maxBytes = options.maxBytes ?? DIAGNOSTIC_LOG_MAX_BYTES
    this.maxQueueEntries = options.maxQueueEntries ?? DIAGNOSTIC_QUEUE_MAX_ENTRIES
    this.maxQueueBytes = options.maxQueueBytes ?? DIAGNOSTIC_QUEUE_MAX_BYTES
    this.notReadyIntervalMs = options.notReadyIntervalMs ?? NOT_READY_LOG_INTERVAL_MS
    this.now = options.now ?? (() => Date.now())
  }

  log(
    kind: string,
    sessionId: string | null = null,
    fields: Record<string, unknown> | (() => Record<string, unknown>) = {},
  ): void {
    try {
      const time = this.now()
      const details = typeof fields === 'function' ? fields() : fields
      const signature = kind === 'not_ready' ? JSON.stringify(details.blockers) : undefined
      if (signature !== undefined && sessionId !== null) {
        const previous = this.lastNotReady.get(sessionId)
        if (previous?.signature === signature && time - previous.time < this.notReadyIntervalMs) return
      }
      const payload: Record<string, unknown> = {
        time: new Date(time).toISOString(),
        sessionId,
        kind,
        ...details,
      }
      const droppedIncluded = this.droppedCount
      if (droppedIncluded > 0) {
        payload.dropped = droppedIncluded
      }
      const line = `${JSON.stringify(payload)}\n`
      const bytes = Buffer.byteLength(line)
      if (bytes > this.maxBytes) return
      if (this.queue.length >= this.maxQueueEntries || this.queuedBytes + bytes > this.maxQueueBytes) {
        this.droppedCount += 1
        return
      }
      if (this.droppedCount > 0) this.droppedCount = 0
      if (signature !== undefined && sessionId !== null) {
        this.lastNotReady.set(sessionId, { signature, time })
      }
      const critical = kind === 'resume_pause_write_failed' || kind === 'resume_pause_cleared'
      this.queue.push({ line, bytes, critical, droppedIncluded })
      this.queuedBytes += bytes
      this.ensureDrain()
    } catch {
      // Diagnostics must never interrupt Driver work.
    }
  }

  async flush(): Promise<void> {
    while (this.draining !== undefined || this.queue.length > 0) {
      if (this.draining === undefined) this.ensureDrain()
      try {
        await this.draining
      } catch {
        // Diagnostics flush never rejects into callers.
      }
    }
  }

  clearSession(sessionId: string): void {
    this.lastNotReady.delete(sessionId)
  }

  clear(): void {
    this.lastNotReady.clear()
  }

  private ensureDrain(): void {
    if (this.draining !== undefined) return
    const run = this.drain().finally(() => {
      if (this.draining === run) this.draining = undefined
      if (this.queue.length > 0) this.ensureDrain()
    })
    this.draining = run
  }

  private async drain(): Promise<void> {
    let rotationBlockedInBatch = false
    while (this.queue.length > 0) {
      const next = this.queue.shift()!
      this.queuedBytes = Math.max(0, this.queuedBytes - next.bytes)
      try {
        let rotationBlocked = false
        const info = await this.io.stat(this.filePath)
        if (info === undefined) {
          await this.io.mkdir(this.logsDir, { recursive: true })
        } else if (info.size + next.bytes > this.maxBytes) {
          if (this.io === defaultDiagnosticsIo) {
            if (!rotationBlockedInBatch
              && preserveUnresolvedPauseRecordsBeforeRotation(this.logsDir, this.filePath)) {
              await this.io.rename(this.filePath, `${this.filePath}.1`)
            } else {
              rotationBlocked = true
              rotationBlockedInBatch = true
            }
          } else {
            await this.io.rename(this.filePath, `${this.filePath}.1`)
          }
        }
        if (rotationBlocked) {
          const overflowLimit = this.maxBytes + CRITICAL_PAUSE_OVERFLOW_BYTES
          if (!next.critical || (info !== undefined && info.size + next.bytes > overflowLimit)) {
            this.droppedCount += 1 + next.droppedIncluded
            continue
          }
        }
        await this.io.appendFile(this.filePath, next.line, { mode: 0o600 })
      } catch {
        // Unwritable diagnostics home must never stop Driver work; later entries retry cleanly.
      }
    }
  }
}
