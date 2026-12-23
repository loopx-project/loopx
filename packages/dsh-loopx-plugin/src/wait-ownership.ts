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
  readonly registeredAtMs: number
  status: WaitBindingStatus
}

export interface RegisterWaitInput {
  readonly sessionId: string
  readonly todoId: string
  readonly receiptId?: string | null
  readonly jobId: string
  readonly nowMs?: number
}

export interface ContinuationAdmissionRequest {
  readonly sessionId: string
  readonly selectedTodoId: string | null
  readonly receiptId?: string | null
  readonly ownerStop: boolean
  readonly hasIndependentExecutableTodo: boolean
  readonly hasOwedSettlementOrReplan: boolean
  readonly source: 'driver' | 'native_completion'
  readonly wakeupJobId?: string | null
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

/**
 * Exact-owner registry tying live host background jobs to LoopX work/receipts.
 * Keeps no heuristic tool counts and never folds copied historical event logs.
 */
export class BackgroundJobWaitRegistry {
  private readonly bindingsByJob = new Map<string, BackgroundJobWaitBinding>()
  private readonly jobsByWork = new Map<string, Set<string>>()
  private readonly admittedWakeups = new Set<string>()

  register(input: RegisterWaitInput): BackgroundJobWaitBinding {
    if (!input.sessionId.trim() || !input.todoId.trim() || !input.jobId.trim()) {
      throw new Error('sessionId, todoId, and jobId must be non-empty strings')
    }
    const receiptId = input.receiptId ?? null
    const existing = this.bindingsByJob.get(input.jobId)
    if (existing) {
      this.removeWorkIndex(existing)
    }
    // Re-registering a reused jobId starts a fresh lifecycle; drop any prior wakeup latch.
    this.admittedWakeups.delete(input.jobId)
    const binding: BackgroundJobWaitBinding = {
      sessionId: input.sessionId,
      todoId: input.todoId,
      receiptId,
      jobId: input.jobId,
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
   * Transition a live job to a terminal state and remove it from active blocking.
   * When ``expectedSessionId`` is provided, a cross-session notification leaves
   * the original session's binding untouched and returns null.
   */
  settleJob(
    jobId: string,
    outcome: Exclude<WaitBindingStatus, 'running'> = 'settled',
    expectedSessionId?: string,
  ): BackgroundJobWaitBinding | null {
    const binding = this.bindingsByJob.get(jobId)
    if (!binding) return null
    if (expectedSessionId !== undefined && binding.sessionId !== expectedSessionId) {
      return null
    }
    binding.status = outcome
    this.removeWorkIndex(binding)
    this.bindingsByJob.delete(jobId)
    return binding
  }

  /** Clear all waits owned by a replaced session so stale waits cannot block its successor. */
  replaceSession(oldSessionId: string): number {
    let removed = 0
    for (const [jobId, binding] of this.bindingsByJob.entries()) {
      if (binding.sessionId === oldSessionId) {
        this.removeWorkIndex(binding)
        this.bindingsByJob.delete(jobId)
        this.admittedWakeups.delete(jobId)
        removed += 1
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
   * must stop for owner Pause/Stop, or must drop a duplicate completion wakeup.
   */
  evaluateContinuationAdmission(req: ContinuationAdmissionRequest): ContinuationAdmissionDecision {
    // Record terminal state for an owned wakeup job BEFORE enforcing ownerStop so a
    // completion arriving while paused never leaves a stale live wait after resume.
    // Unregistered or cross-session wakeupJobId values are ignored here.
    let ownedSettledBinding: BackgroundJobWaitBinding | null = null
    let duplicateWakeup = false
    let remainingAfterWakeup: string[] = []
    if (req.wakeupJobId) {
      const bound = this.bindingsByJob.get(req.wakeupJobId)
      if (bound && bound.sessionId === req.sessionId) {
        if (this.admittedWakeups.has(req.wakeupJobId)) {
          duplicateWakeup = true
          remainingAfterWakeup = this.liveBlockingJobs(bound.sessionId, bound.todoId, bound.receiptId)
        } else {
          this.admittedWakeups.add(req.wakeupJobId)
          ownedSettledBinding = this.settleJob(req.wakeupJobId, 'settled', req.sessionId)
          remainingAfterWakeup = this.liveBlockingJobs(bound.sessionId, bound.todoId, bound.receiptId)
        }
      } else if (this.admittedWakeups.has(req.wakeupJobId)) {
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

    return {
      action: 'run_now',
      shouldRun: true,
      reason: 'no live owned background job blocks the selected work',
      blockingJobIds: [],
    }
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
