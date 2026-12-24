/**
 * Typed background-job wait ownership contract for DSH continuations (Issue #8532).
 *
 * Replaces blanket "any live job blocks continuation" heuristics with exact-owner
 * bindings keyed by (sessionId, todoId, receiptId, jobId):
 * 1. Repeated Driver turns are suppressed only for the exact work waiting on a live owned job.
 * 2. Independent executable work and owed settlement/replan are never starved.
 * 3. Completion wakes exactly once via admission deduplication across native delivery and Driver.
 * 4. Job failure/cancellation, session replacement, and teardown clear waits cleanly.
 * 5. Owner Stop always remains authoritative.
 */

export type WaitBindingStatus = 'running' | 'settled' | 'failed' | 'cancelled'

export interface BackgroundJobWaitBinding {
  readonly sessionId: string
  readonly todoId: string
  readonly receiptId: string | null
  readonly jobId: string
  readonly generation: number
  readonly registeredAtMs: number
  status: WaitBindingStatus
}

export interface RegisterWaitInput {
  readonly sessionId: string
  readonly todoId: string
  readonly receiptId?: string | null | undefined
  readonly jobId: string
  readonly nowMs?: number | undefined
}

export interface ExpectedWaitOwner {
  readonly sessionId?: string | undefined
  readonly todoId?: string | null | undefined
  readonly receiptId?: string | null | undefined
  readonly generation?: number | null | undefined
}

export interface ContinuationAdmissionRequest {
  readonly sessionId: string
  readonly selectedTodoId: string | null
  readonly receiptId?: string | null | undefined
  readonly ownerStop: boolean
  readonly hasIndependentExecutableTodo: boolean
  readonly hasOwedSettlementOrReplan: boolean
  readonly source: 'driver' | 'native_completion'
  readonly wakeupJobId?: string | null | undefined
  readonly wakeupOutcome?: Exclude<WaitBindingStatus, 'running'> | undefined
  readonly wakeupGeneration?: number | null | undefined
}

export type ContinuationAdmissionAction =
  | 'stop_owner_pause'
  | 'run_now'
  | 'wait_for_owned_job'
  | 'skip_duplicate_wakeup'

export interface ContinuationAdmissionDecision {
  readonly action: ContinuationAdmissionAction
  readonly shouldRun: boolean
  readonly reason: string
  readonly blockingJobIds: readonly string[]
}

function workKey(sessionId: string, todoId: string, receiptId: string | null): string {
  return `${sessionId}\0${todoId}\0${receiptId ?? ''}`
}

function normalizeOwnerFilter(expected?: string | ExpectedWaitOwner): ExpectedWaitOwner {
  if (typeof expected === 'string') {
    return { sessionId: expected }
  }
  return expected ?? {}
}

function matchesOwner(binding: BackgroundJobWaitBinding, expected: ExpectedWaitOwner): boolean {
  if (expected.sessionId !== undefined && binding.sessionId !== expected.sessionId) {
    return false
  }
  if (expected.generation !== undefined && expected.generation !== null && binding.generation !== expected.generation) {
    return false
  }
  if (expected.todoId !== undefined && expected.todoId !== null && binding.todoId !== expected.todoId) {
    return false
  }
  if (expected.receiptId !== undefined && expected.receiptId !== null && binding.receiptId !== expected.receiptId) {
    return false
  }
  return true
}

/**
 * Exact-owner registry tying live host background jobs to LoopX work/receipts.
 * Keeps no heuristic tool counts and never folds copied historical event logs.
 */
export class BackgroundJobWaitRegistry {
  private readonly bindingsByJob = new Map<string, BackgroundJobWaitBinding>()
  private readonly jobsByWork = new Map<string, Set<string>>()
  private readonly settledHistoryByJob = new Map<string, BackgroundJobWaitBinding[]>()
  private nextGeneration = 0

  register(input: RegisterWaitInput): BackgroundJobWaitBinding {
    if (!input.sessionId.trim() || !input.todoId.trim() || !input.jobId.trim()) {
      throw new Error('sessionId, todoId, and jobId must be non-empty strings')
    }
    const receiptId = input.receiptId ?? null
    const existing = this.bindingsByJob.get(input.jobId)
    if (existing && existing.status === 'running') {
      throw new Error(`jobId ${input.jobId} already has a live running wait binding; settle or replace before reuse`)
    }
    if (existing) {
      this.removeWorkIndex(existing)
    }
    this.nextGeneration += 1
    const binding: BackgroundJobWaitBinding = {
      sessionId: input.sessionId,
      todoId: input.todoId,
      receiptId,
      jobId: input.jobId,
      generation: this.nextGeneration,
      registeredAtMs: input.nowMs ?? Date.now(),
      status: 'running',
    }
    this.bindingsByJob.set(input.jobId, binding)
    const key = workKey(binding.sessionId, binding.todoId, binding.receiptId)
    let jobSet = this.jobsByWork.get(key)
    if (!jobSet) {
      jobSet = new Set<string>()
      this.jobsByWork.set(key, jobSet)
    }
    jobSet.add(binding.jobId)
    return binding
  }

  /**
   * Transition a live job to a terminal state and remove it from active blocking,
   * validating the owning session and registration identity/generation first so a
   * delayed notification for an earlier registration never clears a reused jobId's new wait.
   */
  settleJob(
    jobId: string,
    outcome: Exclude<WaitBindingStatus, 'running'> = 'settled',
    expected?: string | ExpectedWaitOwner,
  ): BackgroundJobWaitBinding | null {
    const binding = this.bindingsByJob.get(jobId)
    if (!binding) return null
    const filter = normalizeOwnerFilter(expected)
    if (!matchesOwner(binding, filter)) {
      return null
    }
    const prior = this.matchingHistory(jobId, {
      ...filter,
      sessionId: filter.sessionId ?? binding.sessionId,
    })
    if (prior.length > 0) {
      // Ambiguous bare/replayed notification after jobId reuse: require explicit
      // generation or distinguishing (todoId, receiptId) before clearing the new binding.
      return null
    }
    binding.status = outcome
    this.removeWorkIndex(binding)
    this.bindingsByJob.delete(jobId)
    this.recordSettledHistory(binding)
    return binding
  }

  /** Clear all waits and replay history owned by a replaced session. */
  replaceSession(oldSessionId: string): number {
    let removed = 0
    for (const [jobId, binding] of this.bindingsByJob.entries()) {
      if (binding.sessionId === oldSessionId) {
        this.removeWorkIndex(binding)
        this.bindingsByJob.delete(jobId)
        removed += 1
      }
    }
    for (const [jobId, entries] of this.settledHistoryByJob.entries()) {
      const kept = entries.filter((entry) => entry.sessionId !== oldSessionId)
      if (kept.length === 0) {
        this.settledHistoryByJob.delete(jobId)
      } else if (kept.length !== entries.length) {
        this.settledHistoryByJob.set(jobId, kept)
      }
    }
    return removed
  }

  /** Teardown clears every wait and wakeup latch owned by the session. */
  teardown(sessionId: string): number {
    return this.replaceSession(sessionId)
  }

  /** Return whether the session currently has any live owned background-job wait. */
  hasLiveWait(sessionId: string): boolean {
    for (const binding of this.bindingsByJob.values()) {
      if (binding.sessionId === sessionId && binding.status === 'running') {
        return true
      }
    }
    return false
  }

  /** Return live job IDs blocking the exact (sessionId, todoId, receiptId) scope. */
  liveBlockingJobs(sessionId: string, todoId: string | null, receiptId: string | null = null): string[] {
    if (!todoId) return []
    const ids: string[] = []
    if (receiptId !== null) {
      const exact = this.jobsByWork.get(workKey(sessionId, todoId, receiptId))
      if (exact) {
        for (const jobId of exact) {
          const binding = this.bindingsByJob.get(jobId)
          if (binding && binding.status === 'running') {
            ids.push(jobId)
          }
        }
      }
      return ids.sort()
    }
    for (const binding of this.bindingsByJob.values()) {
      if (binding.sessionId === sessionId && binding.todoId === todoId && binding.status === 'running') {
        ids.push(binding.jobId)
      }
    }
    return ids.sort()
  }

  /**
   * Decide whether a DSH continuation may run now, must wait for its exact owned job,
   * must stop for owner Pause/Stop, or must drop a duplicate/stale terminal wakeup.
   */
  evaluateContinuationAdmission(req: ContinuationAdmissionRequest): ContinuationAdmissionDecision {
    // Validate registration identity BEFORE mutating bindings or wakeup history so
    // a delayed notification for an earlier registration (t1/r1) never clears a live
    // reused-jobId wait (t2/r2), while a valid completion arriving during pause still
    // settles its owned job before ownerStop short-circuits scheduling.
    let ownedSettledBinding: BackgroundJobWaitBinding | null = null
    let duplicateWakeup = false
    let remainingAfterWakeup: string[] = []
    const wakeupBound = req.wakeupJobId ? this.bindingsByJob.get(req.wakeupJobId) : undefined
    if (req.wakeupJobId) {
      const ownerFilter: ExpectedWaitOwner = {
        sessionId: req.sessionId,
        todoId: req.selectedTodoId,
        receiptId: req.receiptId,
        generation: req.wakeupGeneration,
      }
      const matchesLive = wakeupBound !== undefined && matchesOwner(wakeupBound, ownerFilter)
      const priorMatches = this.matchingHistory(req.wakeupJobId, ownerFilter)

      if (matchesLive && wakeupBound && priorMatches.length === 0) {
        const outcome = req.wakeupOutcome ?? 'settled'
        ownedSettledBinding = this.settleJob(req.wakeupJobId, outcome, {
          sessionId: req.sessionId,
          generation: wakeupBound.generation,
        })
        remainingAfterWakeup = this.liveBlockingJobs(wakeupBound.sessionId, wakeupBound.todoId, wakeupBound.receiptId)
      } else if (priorMatches.length > 0) {
        duplicateWakeup = true
        remainingAfterWakeup = this.liveBlockingJobs(req.sessionId, req.selectedTodoId, req.receiptId ?? null)
      }
    }

    // Criterion 5: Owner Stop stays authoritative — never schedule while paused,
    // even when a completion notification just settled an owned job above.
    if (req.ownerStop) {
      return {
        action: 'stop_owner_pause',
        shouldRun: false,
        reason: 'owner stop remains authoritative over active waits and unsettled turns',
        blockingJobIds: remainingAfterWakeup,
      }
    }

    // Criterion 2: Deduplicate completion wakeups and respect live sibling waits.
    if (duplicateWakeup) {
      return {
        action: 'skip_duplicate_wakeup',
        shouldRun: false,
        reason: `wakeup for job ${req.wakeupJobId} was already admitted`,
        blockingJobIds: remainingAfterWakeup,
      }
    }
    if (ownedSettledBinding) {
      if (remainingAfterWakeup.length > 0 && !req.hasIndependentExecutableTodo && !req.hasOwedSettlementOrReplan) {
        return {
          action: 'wait_for_owned_job',
          shouldRun: false,
          reason: `job ${req.wakeupJobId} completed, but owned sibling job(s) remain live for the same work`,
          blockingJobIds: remainingAfterWakeup,
        }
      }
      return {
        action: 'run_now',
        shouldRun: true,
        reason: `job ${req.wakeupJobId} completed; admit single continuation wakeup`,
        blockingJobIds: remainingAfterWakeup,
      }
    }

    // Criterion 3: Independent executable work and owed settlement/replan never starve.
    if (req.hasIndependentExecutableTodo) {
      return {
        action: 'run_now',
        shouldRun: true,
        reason: 'independent executable todo is not owned by the waiting background job',
        blockingJobIds: [],
      }
    }
    if (req.hasOwedSettlementOrReplan) {
      return {
        action: 'run_now',
        shouldRun: true,
        reason: 'owed settlement or replan takes precedence over background-job wait',
        blockingJobIds: [],
      }
    }

    // Criterion 1: Suppress repeated Driver turns only for matching live owned work.
    const blockingJobIds = this.liveBlockingJobs(req.sessionId, req.selectedTodoId, req.receiptId ?? null)
    if (blockingJobIds.length > 0) {
      return {
        action: 'wait_for_owned_job',
        shouldRun: false,
        reason: 'selected todo is waiting on live owned host background job(s)',
        blockingJobIds,
      }
    }

    if (req.source === 'native_completion' && req.wakeupJobId) {
      if (wakeupBound && wakeupBound.sessionId === req.sessionId && wakeupBound.status === 'running') {
        return {
          action: 'wait_for_owned_job',
          shouldRun: false,
          reason: `wakeup for job ${req.wakeupJobId} did not match live registration identity`,
          blockingJobIds: [wakeupBound.jobId],
        }
      }
      return {
        action: 'skip_duplicate_wakeup',
        shouldRun: false,
        reason: `ignored wakeup for unowned or unknown job ${req.wakeupJobId}`,
        blockingJobIds: [],
      }
    }

    return {
      action: 'run_now',
      shouldRun: true,
      reason: 'no live owned background job blocks the selected work',
      blockingJobIds: [],
    }
  }

  private recordSettledHistory(binding: BackgroundJobWaitBinding): void {
    let history = this.settledHistoryByJob.get(binding.jobId)
    if (!history) {
      history = []
      this.settledHistoryByJob.set(binding.jobId, history)
    }
    if (history.length >= 64) {
      history.shift()
    }
    history.push({ ...binding })
  }

  private matchingHistory(jobId: string, filter: ExpectedWaitOwner): BackgroundJobWaitBinding[] {
    const history = this.settledHistoryByJob.get(jobId)
    if (!history) return []
    return history.filter((entry) => matchesOwner(entry, filter))
  }

  private removeWorkIndex(binding: BackgroundJobWaitBinding): void {
    const key = workKey(binding.sessionId, binding.todoId, binding.receiptId)
    const jobSet = this.jobsByWork.get(key)
    if (!jobSet) return
    jobSet.delete(binding.jobId)
    if (jobSet.size === 0) {
      this.jobsByWork.delete(key)
    }
  }
}
