import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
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
    assert.equal(blocked.action, 'wait_for_owned_job')
    assert.equal(blocked.shouldRun, false)
    assert.deepEqual(blocked.blockingJobIds, ['job-1'])

    const unrelated = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 'todo-other',
      receiptId: 'r2',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'driver',
    })
    assert.equal(unrelated.action, 'run_now')
    assert.equal(unrelated.shouldRun, true)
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
    assert.equal(independent.action, 'run_now')

    const settlement = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 'todo-build',
      receiptId: 'r1',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: true,
      source: 'driver',
    })
    assert.equal(settlement.action, 'run_now')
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
    assert.equal(first.action, 'run_now')
    assert.equal(first.shouldRun, true)

    const duplicate = registry.evaluateContinuationAdmission({
      sessionId: 's1',
      selectedTodoId: 'todo-build',
      ownerStop: false,
      hasIndependentExecutableTodo: false,
      hasOwedSettlementOrReplan: false,
      source: 'driver',
      wakeupJobId: 'job-1',
    })
    assert.equal(duplicate.action, 'skip_duplicate_wakeup')
    assert.equal(duplicate.shouldRun, false)

    // Unrelated job-2 still blocks todo-lint cleanly.
    assert.deepEqual(registry.liveBlockingJobs('s1', 'todo-lint'), ['job-2'])
  })

  it('clears waits on failure, cancellation, session replacement, and teardown', () => {
    const registry = new BackgroundJobWaitRegistry()
    registry.register({ sessionId: 's1', todoId: 't1', jobId: 'j1' })
    registry.register({ sessionId: 's1', todoId: 't2', jobId: 'j2' })
    registry.register({ sessionId: 's2', todoId: 't3', jobId: 'j3' })

    assert.equal(registry.settleJob('j1', 'cancelled')?.status, 'cancelled')
    assert.deepEqual(registry.liveBlockingJobs('s1', 't1'), [])
    assert.equal(registry.replaceSession('s1'), 1)
    assert.deepEqual(registry.liveBlockingJobs('s1', 't2'), [])
    assert.equal(registry.teardown('s2'), 1)
    assert.deepEqual(registry.liveBlockingJobs('s2', 't3'), [])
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
    assert.equal(stopped.action, 'stop_owner_pause')
    assert.equal(stopped.shouldRun, false)
  })
})
