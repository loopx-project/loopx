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

  it('protects a reused jobId wait from delayed completion, cancellation, or bare replay of the prior registration', () => {
    const registry = new BackgroundJobWaitRegistry()
    const firstReg = registry.register({ sessionId: 's1', todoId: 't1', receiptId: 'r1', jobId: 'j' })

    const firstDone = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't1',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j',
    })
    expect(firstDone.action).toBe('run_now')
    expect(firstDone.shouldRun).toBe(true)

    // Replay before re-registration is deduplicated.
    const dupBeforeReuse = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't1',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j',
    })
    expect(dupBeforeReuse.action).toBe('skip_duplicate_wakeup')
    expect(dupBeforeReuse.shouldRun).toBe(false)

    // Re-register the same jobId 'j' on t2/r2 in the same session.
    const secondReg = registry.register({ sessionId: 's1', todoId: 't2', receiptId: 'r2', jobId: 'j' })
    expect(secondReg.generation).toBeGreaterThan(firstReg.generation)

    // 1) Delayed completion replay carrying stale (t1, r1) must NOT clear t2/r2.
    const staleReplay = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't1',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j',
    })
    expect(staleReplay.action).toBe('skip_duplicate_wakeup')
    expect(staleReplay.shouldRun).toBe(false)

    // 2) Delayed cancel/fail replay carrying stale (t1, r1) or stale generation must NOT clear t2/r2.
    expect(registry.settleJob('j', 'cancelled', { sessionId: 's1', todoId: 't1', receiptId: 'r1' })).toBeNull()
    expect(registry.settleJob('j', 'failed', { sessionId: 's1', generation: firstReg.generation })).toBeNull()

    // 3) Ambiguous bare wakeup (no todoId/receiptId/generation) after reuse must NOT clear t2/r2.
    const bareAmbiguous = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: null,
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j',
    })
    expect(bareAmbiguous.action).toBe('skip_duplicate_wakeup')
    expect(bareAmbiguous.shouldRun).toBe(false)

    // Verify t2/r2 remains actively blocked on 'j'.
    const checkLive = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't2',
      receiptId: 'r2',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'driver',
    })
    expect(checkLive.action).toBe('wait_for_owned_job')
    expect(checkLive.shouldRun).toBe(false)
    expect(checkLive.blockingJobIds).toEqual(['j'])

    // 4) Delivering the current registration's completion releases t2/r2 exactly once.
    const secondDone = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't2',
      receiptId: 'r2',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j',
    })
    expect(secondDone.action).toBe('run_now')
    expect(secondDone.shouldRun).toBe(true)
    expect(secondDone.blockingJobIds).toEqual([])

    const secondDup = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't2',
      receiptId: 'r2',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j',
    })
    expect(secondDup.action).toBe('skip_duplicate_wakeup')
    expect(secondDup.shouldRun).toBe(false)
  })

  it('supports same-work jobId reuse disambiguated by monotonic generation and rejects mismatched identity', () => {
    const registry = new BackgroundJobWaitRegistry()
    const gen1 = registry.register({ sessionId: 's1', todoId: 't1', receiptId: 'r1', jobId: 'j' })
    const done1 = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't1',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j',
      wakeupGeneration: gen1.generation,
    })
    expect(done1.action).toBe('run_now')

    const gen2 = registry.register({ sessionId: 's1', todoId: 't1', receiptId: 'r1', jobId: 'j' })
    expect(gen2.generation).toBeGreaterThan(gen1.generation)

    // Stale generation 1 or mismatched never-registered todo must NOT clear gen2.
    const staleGen1 = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't1',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j',
      wakeupGeneration: gen1.generation,
    })
    expect(staleGen1.action).toBe('skip_duplicate_wakeup')
    expect(staleGen1.shouldRun).toBe(false)

    const wrongOwner = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't-unmatched',
      receiptId: 'r-unmatched',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j',
    })
    expect(wrongOwner.action).toBe('wait_for_owned_job')
    expect(wrongOwner.shouldRun).toBe(false)
    expect(wrongOwner.blockingJobIds).toEqual(['j'])

    // Exact generation 2 settles gen2 cleanly.
    const done2 = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't1',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j',
      wakeupGeneration: gen2.generation,
    })
    expect(done2.action).toBe('run_now')
    expect(done2.shouldRun).toBe(true)
    expect(registry.liveBlockingJobs('s1', 't1', 'r1')).toEqual([])
  })

  it.each([64, 65])(
    'preserves live wait against generation-less t1/r1 replay after %i prior settlements while keeping first-registration simplicity',
    priorSettlements => {
      const registry = new BackgroundJobWaitRegistry()

      // First registration of a fresh jobId still accepts simplified notification without generation.
      registry.register({ sessionId: 's1', todoId: 't-first', receiptId: 'r-first', jobId: 'j-fresh' })
      const freshDone = registry.evaluateContinuationAdmission({
        sessionId: 's1',
        selectedTodoId: 't-first',
        receiptId: 'r-first',
        ownerStop: false,
        hasIndependentExecutableTodo: false,
        hasOwedSettlementOrReplan: false,
        source: 'native_completion',
        wakeupJobId: 'j-fresh',
      })
      expect(freshDone.action).toBe('run_now')

      // Settle jobId 'j' N times (N=64 retains 1st entry; N=65 evicts 1st entry from bounded 64-slot history).
      const firstGen = registry.register({ sessionId: 's1', todoId: 't1', receiptId: 'r1', jobId: 'j' }).generation
      expect(
        registry.evaluateContinuationAdmission({
          sessionId: 's1',
          selectedTodoId: 't1',
          receiptId: 'r1',
          ownerStop: false,
          hasIndependentExecutableTodo: false,
          hasOwedSettlementOrReplan: false,
          source: 'native_completion',
          wakeupJobId: 'j',
        }).action,
      ).toBe('run_now')

      for (let i = 2; i <= priorSettlements; i += 1) {
        const reg = registry.register({ sessionId: 's1', todoId: `t-${i}`, receiptId: `r-${i}`, jobId: 'j' })
        const settled = registry.evaluateContinuationAdmission({
          sessionId: 's1',
          selectedTodoId: `t-${i}`,
          receiptId: `r-${i}`,
          ownerStop: false,
          hasIndependentExecutableTodo: false,
          hasOwedSettlementOrReplan: false,
          source: 'native_completion',
          wakeupJobId: 'j',
          wakeupGeneration: reg.generation,
        })
        expect(settled.action).toBe('run_now')
      }

      // Another session settling 'j' 70 times must not pollute a brand-new session's first registration of 'j'.
      for (let k = 1; k <= 70; k += 1) {
        const s2Reg = registry.register({ sessionId: 's-other', todoId: `ot-${k}`, receiptId: `or-${k}`, jobId: 'j' })
        expect(registry.settleJob('j', 'settled', { sessionId: 's-other', generation: s2Reg.generation })?.status).toBe('settled')
      }
      registry.register({ sessionId: 's-brand-new', todoId: 't-new', receiptId: 'r-new', jobId: 'j' })
      expect(
        registry.evaluateContinuationAdmission({
          sessionId: 's-brand-new',
          selectedTodoId: 't-new',
          receiptId: 'r-new',
          ownerStop: false,
          hasIndependentExecutableTodo: false,
          hasOwedSettlementOrReplan: false,
          source: 'native_completion',
          wakeupJobId: 'j',
        }).action,
      ).toBe('run_now')

      // Re-bind 'j' in 's1' back to t1/r1 (65th or 66th registration).
      const currentBinding = registry.register({ sessionId: 's1', todoId: 't1', receiptId: 'r1', jobId: 'j' })

      // Replaying the 1st generation-less t1/r1 notification (or direct settleJob without generation) MUST NOT clear the live wait.
      const generationLessReplay = registry.evaluateContinuationAdmission({
        sessionId: 's1',
        selectedTodoId: 't1',
        receiptId: 'r1',
        ownerStop: false,
        hasIndependentExecutableTodo: false,
        hasOwedSettlementOrReplan: false,
        source: 'native_completion',
        wakeupJobId: 'j',
      })
      expect(generationLessReplay.action).toBe('skip_duplicate_wakeup')
      expect(generationLessReplay.shouldRun).toBe(false)
      expect(generationLessReplay.blockingJobIds).toEqual(['j'])
      expect(registry.settleJob('j', 'settled', { sessionId: 's1', todoId: 't1', receiptId: 'r1' })).toBeNull()

      // Explicit stale generation 1 also never wakes or clears the live wait.
      const staleGenReplay = registry.evaluateContinuationAdmission({
        sessionId: 's1',
        selectedTodoId: 't1',
        receiptId: 'r1',
        ownerStop: false,
        hasIndependentExecutableTodo: false,
        hasOwedSettlementOrReplan: false,
        source: 'native_completion',
        wakeupJobId: 'j',
        wakeupGeneration: firstGen,
      })
      expect(staleGenReplay.shouldRun).toBe(false)
      expect(staleGenReplay.blockingJobIds).toEqual(['j'])

      // Subsequent driver admission query still holds wait_for_owned_job.
      const driverPoll = registry.evaluateContinuationAdmission({
        sessionId: 's1',
        selectedTodoId: 't1',
        receiptId: 'r1',
        ownerStop: false,
        hasIndependentExecutableTodo: false,
        hasOwedSettlementOrReplan: false,
        source: 'driver',
      })
      expect(driverPoll.action).toBe('wait_for_owned_job')
      expect(driverPoll.shouldRun).toBe(false)
      expect(driverPoll.blockingJobIds).toEqual(['j'])

      // Only the exact current generation releases the wait.
      const currentDone = registry.evaluateContinuationAdmission({
        sessionId: 's1',
        selectedTodoId: 't1',
        receiptId: 'r1',
        ownerStop: false,
        hasIndependentExecutableTodo: false,
        hasOwedSettlementOrReplan: false,
        source: 'native_completion',
        wakeupJobId: 'j',
        wakeupGeneration: currentBinding.generation,
      })
      expect(currentDone.action).toBe('run_now')
      expect(currentDone.shouldRun).toBe(true)
      expect(currentDone.blockingJobIds).toEqual([])
    },
  )

  it('rejects generation-less and stale-generation completions when a jobId is reused after replaceSession', () => {
    const registry = new BackgroundJobWaitRegistry()
    // Calling replaceSession on a clean unseen session must not poison first registrations.
    expect(registry.replaceSession('s1')).toBe(0)

    const gen1 = registry.register({ sessionId: 's1', todoId: 't1', receiptId: 'r1', jobId: 'j' })
    expect(registry.replaceSession('s1')).toBe(1)
    expect(registry.liveBlockingJobs('s1', 't1', 'r1')).toEqual([])
    expect(registry.hasLiveWait('s1')).toBe(false)

    // Re-register the same (s1, t1, r1, j) after session replacement -> generation advances to 2.
    const gen2 = registry.register({ sessionId: 's1', todoId: 't1', receiptId: 'r1', jobId: 'j' })
    expect(gen2.generation).toBeGreaterThan(gen1.generation)

    // 1) Bare generation-less notification and work-scoped generation-less notification must NOT release gen2.
    const bareAfterReplace = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: null,
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j',
    })
    expect(bareAfterReplace.action).toBe('skip_duplicate_wakeup')
    expect(bareAfterReplace.shouldRun).toBe(false)
    expect(bareAfterReplace.blockingJobIds).toEqual(['j'])

    const workScopedNoGen = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't1',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j',
    })
    expect(workScopedNoGen.action).toBe('skip_duplicate_wakeup')
    expect(workScopedNoGen.shouldRun).toBe(false)
    expect(workScopedNoGen.blockingJobIds).toEqual(['j'])
    expect(registry.settleJob('j', 'settled', 's1')).toBeNull()

    // 2) Stale generation 1 must NOT release gen2.
    const staleGen1 = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't1',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j',
      wakeupGeneration: gen1.generation,
    })
    expect(staleGen1.shouldRun).toBe(false)
    expect(staleGen1.blockingJobIds).toEqual(['j'])

    // Live wait remains active.
    expect(
      registry.evaluateContinuationAdmission({
        sessionId: 's1',
        selectedTodoId: 't1',
        receiptId: 'r1',
        ownerStop: false,
        hasIndependentExecutableTodo: false,
        hasOwedSettlementOrReplan: false,
        source: 'driver',
      }),
    ).toMatchObject({ action: 'wait_for_owned_job', shouldRun: false, blockingJobIds: ['j'] })

    // 3) Unrelated brand-new jobId in the replaced session still supports simplified first registration.
    registry.register({ sessionId: 's1', todoId: 't-fresh', receiptId: 'r-fresh', jobId: 'j-brand-new' })
    expect(
      registry.evaluateContinuationAdmission({
        sessionId: 's1',
        selectedTodoId: 't-fresh',
        receiptId: 'r-fresh',
        ownerStop: false,
        hasIndependentExecutableTodo: false,
        hasOwedSettlementOrReplan: false,
        source: 'native_completion',
        wakeupJobId: 'j-brand-new',
      }).action,
    ).toBe('run_now')

    // 4) Exact current generation 2 settles gen2 cleanly.
    const done2 = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 't1',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'native_completion',
      wakeupJobId: 'j',
      wakeupGeneration: gen2.generation,
    })
    expect(done2.action).toBe('run_now')
    expect(done2.shouldRun).toBe(true)
    expect(done2.blockingJobIds).toEqual([])
  })
})
