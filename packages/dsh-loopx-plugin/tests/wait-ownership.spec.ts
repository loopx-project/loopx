import { describe, expect, it } from 'vitest'
import { BackgroundJobWaitRegistry } from '../src/wait-ownership.ts'

describe('BackgroundJobWaitRegistry (Issue #8532)', () => {
  it('suppresses repeated turns only for the exact owned waiting todo', () => {
    const registry = new BackgroundJobWaitRegistry()
    registry.register({ sessionId: 's1', todoId: 'todo-build', receiptId: 'r1', jobId: 'job-1', nowMs: 1000 })

    const blocked = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 'todo-build',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'driver',
    })
    expect(blocked.action).toBe('wait_for_owned_job')
    expect(blocked.shouldRun).toBe(false)
    expect(blocked.blockingJobIds).toEqual(['job-1'])

    const unrelated = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 'todo-other',
      receiptId: 'r2',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'driver',
    })
    expect(unrelated.action).toBe('run_now')
    expect(unrelated.shouldRun).toBe(true)
  })

  it('keeps independent executable work and owed settlement unblocked', () => {
    const registry = new BackgroundJobWaitRegistry()
    registry.register({ sessionId: 's1', todoId: 'todo-build', receiptId: 'r1', jobId: 'job-1', nowMs: 1000 })

    const independent = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 'todo-build',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: true,
      hasOwedSettlementOrReplan: false,
      source: 'driver',
    })
    expect(independent.action).toBe('run_now')

    const settlement = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 'todo-build',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: true,
      source: 'driver',
    })
    expect(settlement.action).toBe('run_now')
  })

  it('deduplicates completion wakeup across native delivery and Driver', () => {
    const registry = new BackgroundJobWaitRegistry()
    registry.register({ sessionId: 's1', todoId: 'todo-build', jobId: 'job-1' })
    registry.register({ sessionId: 's1', todoId: 'todo-lint', jobId: 'job-2' })

    const first = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 'todo-build',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'job-1',
    })
    expect(first.action).toBe('run_now')
    expect(first.shouldRun).toBe(true)
    expect(first.blockingJobIds).toEqual([])

    const duplicate = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 'todo-build',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'driver',
      wakeupJobId: 'job-1',
    })
    expect(duplicate.action).toBe('skip_duplicate_wakeup')
    expect(duplicate.shouldRun).toBe(false)

    // Unrelated job-2 still blocks todo-lint cleanly.
    expect(registry.liveBlockingJobs('s1', 'todo-lint')).toEqual(['job-2'])
  })

  it('rejects unknown or cross-session wakeupJobId from bypassing live owned waits', () => {
    const registry = new BackgroundJobWaitRegistry()
    registry.register({ sessionId: 's1', todoId: 'todo-build', receiptId: 'r1', jobId: 'job-live' })
    registry.register({ sessionId: 's2', todoId: 'todo-other', receiptId: 'r2', jobId: 'job-other-session' })

    const unknown = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 'todo-build',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'job-bogus-unregistered',
    })
    expect(unknown.action).toBe('wait_for_owned_job')
    expect(unknown.shouldRun).toBe(false)
    expect(unknown.blockingJobIds).toEqual(['job-live'])

    const crossSession = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 'todo-build',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'job-other-session',
    })
    expect(crossSession.action).toBe('wait_for_owned_job')
    expect(crossSession.shouldRun).toBe(false)
    expect(crossSession.blockingJobIds).toEqual(['job-live'])
    expect(registry.liveBlockingJobs('s2', 'todo-other', 'r2')).toEqual(['job-other-session'])
  })

  it('keeps waiting with remaining blockingJobIds when one of two concurrent jobs finishes', () => {
    const registry = new BackgroundJobWaitRegistry()
    registry.register({ sessionId: 's1', todoId: 'todo-build', receiptId: 'r1', jobId: 'job-a' })
    registry.register({ sessionId: 's1', todoId: 'todo-build', receiptId: 'r1', jobId: 'job-b' })

    const partial = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 'todo-build',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'job-a',
    })
    expect(partial.action).toBe('wait_for_owned_job')
    expect(partial.shouldRun).toBe(false)
    expect(partial.blockingJobIds).toEqual(['job-b'])

    const final = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 'todo-build',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'job-b',
    })
    expect(final.action).toBe('run_now')
    expect(final.shouldRun).toBe(true)
    expect(final.blockingJobIds).toEqual([])
  })

  it('clears admittedWakeups latch when a completed jobId is re-registered', () => {
    const registry = new BackgroundJobWaitRegistry()
    registry.register({ sessionId: 's1', todoId: 't1', jobId: 'j-reuse' })

    const first = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j-reuse',
    })
    expect(first.action).toBe('run_now')

    // Re-registering the same jobId on a new Todo must accept a fresh completion wakeup.
    registry.register({ sessionId: 's1', todoId: 't2', jobId: 'j-reuse' })
    const second = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't2',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j-reuse',
    })
    expect(second.action).toBe('run_now')
    expect(second.shouldRun).toBe(true)
    expect(registry.liveBlockingJobs('s1', 't2')).toEqual([])
  })

  it('clears waits on failure, cancellation, session replacement, and teardown', () => {
    const registry = new BackgroundJobWaitRegistry()
    registry.register({ sessionId: 's1', todoId: 't1', jobId: 'j1' })
    registry.register({ sessionId: 's1', todoId: 't2', jobId: 'j2' })
    registry.register({ sessionId: 's2', todoId: 't3', jobId: 'j3' })

    expect(registry.settleJob('j1', 'cancelled', 's1')?.status).toBe('cancelled')
    expect(registry.liveBlockingJobs('s1', 't1')).toEqual([])
    expect(registry.replaceSession('s1')).toBe(1)
    expect(registry.liveBlockingJobs('s1', 't2')).toEqual([])
    expect(registry.teardown('s2')).toBe(1)
    expect(registry.liveBlockingJobs('s2', 't3')).toEqual([])
  })

  it('refuses cross-session cancellation or failure from releasing the owning session wait', () => {
    const registry = new BackgroundJobWaitRegistry()
    registry.register({ sessionId: 'session-a', todoId: 'todo-1', receiptId: 'r1', jobId: 'job-shared' })

    // Session B reports cancelled or failed for session A's jobId -> A's binding must stay live.
    expect(registry.settleJob('job-shared', 'cancelled', 'session-b')).toBeNull()
    expect(registry.settleJob('job-shared', 'failed', 'session-b')).toBeNull()
    expect(registry.liveBlockingJobs('session-a', 'todo-1', 'r1')).toEqual(['job-shared'])

    const stillBlocked = registry.evaluateContinuationAdmission({
      sessionId: 'session-a',
      selectedTodoId: 'todo-1',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'driver',
    })
    expect(stillBlocked.action).toBe('wait_for_owned_job')
    expect(stillBlocked.shouldRun).toBe(false)
    expect(stillBlocked.blockingJobIds).toEqual(['job-shared'])

    // Session A settling its own job releases the wait cleanly.
    expect(registry.settleJob('job-shared', 'failed', 'session-a')?.status).toBe('failed')
    expect(registry.liveBlockingJobs('session-a', 'todo-1', 'r1')).toEqual([])
  })

  it('keeps owner Stop authoritative over waits and owed recovery', () => {
    const registry = new BackgroundJobWaitRegistry()
    registry.register({ sessionId: 's1', todoId: 't1', jobId: 'j1' })

    const stopped = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't1',
      ownerStop: true,
      hasIndependentExecutableTodo: true,
      hasOwedSettlementOrReplan: true,
      source: 'native_completion',
      wakeupJobId: 'j1',
    })
    expect(stopped.action).toBe('stop_owner_pause')
    expect(stopped.shouldRun).toBe(false)
    // Completion during pause is recorded so resume does not leave a stale live wait.
    expect(registry.liveBlockingJobs('s1', 't1')).toEqual([])
  })

  it('settles owned completion during pause without scheduling while keeping sibling and cross-session guards', () => {
    const registry = new BackgroundJobWaitRegistry()
    registry.register({ sessionId: 's1', todoId: 't1', receiptId: 'r1', jobId: 'j-done' })
    registry.register({ sessionId: 's1', todoId: 't1', receiptId: 'r1', jobId: 'j-sibling' })
    registry.register({ sessionId: 's2', todoId: 't2', receiptId: 'r2', jobId: 'j-other' })

    // Cross-session completion arriving while s1 is paused must NOT settle s2's job.
    const crossPaused = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't1',
      receiptId: 'r1',
      ownerStop: true,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j-other',
    })
    expect(crossPaused.action).toBe('stop_owner_pause')
    expect(crossPaused.shouldRun).toBe(false)
    expect(registry.liveBlockingJobs('s2', 't2', 'r2')).toEqual(['j-other'])

    // Owned j-done completes during pause -> does not wake while paused, removes j-done, keeps j-sibling live.
    const pausedDone = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't1',
      receiptId: 'r1',
      ownerStop: true,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j-done',
    })
    expect(pausedDone.action).toBe('stop_owner_pause')
    expect(pausedDone.shouldRun).toBe(false)
    expect(pausedDone.blockingJobIds).toEqual(['j-sibling'])
    expect(registry.liveBlockingJobs('s1', 't1', 'r1')).toEqual(['j-sibling'])

    // Duplicate notification for j-done after resume is suppressed.
    const dupAfterResume = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't1',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j-done',
    })
    expect(dupAfterResume.action).toBe('skip_duplicate_wakeup')
    expect(dupAfterResume.shouldRun).toBe(false)
    expect(dupAfterResume.blockingJobIds).toEqual(['j-sibling'])

    // After resume, j-sibling still blocks until it settles.
    const stillWaiting = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't1',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'driver',
    })
    expect(stillWaiting.action).toBe('wait_for_owned_job')
    expect(stillWaiting.blockingJobIds).toEqual(['j-sibling'])

    // Settling j-sibling unblocks t1/r1 cleanly.
    const siblingDone = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't1',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j-sibling',
    })
    expect(siblingDone.action).toBe('run_now')
    expect(siblingDone.shouldRun).toBe(true)
    expect(siblingDone.blockingJobIds).toEqual([])
  })
})
