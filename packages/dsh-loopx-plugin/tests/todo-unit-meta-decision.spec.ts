import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest'
import { Context } from '@deepseek-ai/cordis'
import type { Agent, AgentStatus } from '@deepseek-ai/dsh-agent'
import type {} from '@deepseek-ai/dsh-commands'
import type { MessageId, UserMessage } from '@deepseek-ai/dsh-llm'
import { SessionStore } from '@deepseek-ai/dsh-session-store'
import { createLiveSession, MemorySessionDataService } from '@deepseek-ai/dsh-agent-loop-testkit'
import type { FileRunner } from '../src/cli.ts'
import {
  buildCounterfactualActivationMessage,
  LoopXContinuationDriver,
} from '../src/driver.ts'
import type {
  TodoUnitCounterfactualForkBrief,
  TodoUnitMetaDecisionOutcome,
} from '../src/driver.ts'

let isolatedDshHome: string | undefined

beforeAll(async () => {
  isolatedDshHome = await mkdtemp(join(tmpdir(), 'dsh-meta-spec-home-'))
  vi.stubEnv('DSH_HOME', isolatedDshHome)
})

afterAll(async () => {
  vi.unstubAllEnvs()
  if (isolatedDshHome !== undefined) {
    await rm(isolatedDshHome, { recursive: true, force: true })
  }
})

async function createActivatedDriverHarness(cwd: string, sessionIdText = 'sess-h2-main') {
  const ctx = new Context()
  await ctx.plugin(SessionStore)
  await ctx.plugin(MemorySessionDataService)
  const sessionId = sessionIdText as Agent['id']
  const session = await createLiveSession(ctx, { id: sessionId, meta: { cwd } })
  let status: AgentStatus = 'idle'
  const queued: UserMessage[] = []
  const nextStep: UserMessage[] = []

  session.append('user/message', {
    id: 'act-1' as UserMessage['id'],
    role: 'user',
    content: [{ type: 'text', text: 'Activate LoopX' }],
    source: { kind: 'skill-invocation', name: 'loopx', form: 'instructions' } as unknown as UserMessage['source'],
  }, { surfaceOp: 'append' })

  const agent = {
    id: sessionId,
    options: { provider: 'deepseek-official', model: 'deepseek-flash' },
    model: {
      current: () => ({ provider: 'deepseek-official', model: 'deepseek-flash' }),
      select: () => {},
    },
    session,
    inbox: {
      nextTurn: queued,
      nextStep,
      get hasPending() { return queued.length > 0 || nextStep.length > 0 },
      remove: (id: UserMessage['id']) => {
        for (const list of [nextStep, queued]) {
          const idx = list.findIndex(m => m.id === id)
          if (idx >= 0) {
            list.splice(idx, 1)
            return true
          }
        }
        return false
      },
    },
    ctx,
    get status() { return status },
    cancel() {},
    whenIdle: async () => {},
    runMaintenance: async <T>(fn: (signal: AbortSignal) => Promise<T>) => fn(new AbortController().signal),
    send() {},
    followup(msg: UserMessage) { queued.push(msg) },
    steer() {},
    inject() {},
  } as unknown as Agent

  return {
    ctx,
    session,
    agent,
    queued,
    setStatus(next: AgentStatus) { status = next },
    async dispose() {
      await ctx.fiber.dispose()
    },
  }
}

const SAMPLE_FORK_BRIEF: TodoUnitCounterfactualForkBrief = {
  trigger: 'yardstick_cliff_or_reversal',
  anchor_checkpoint_id: 'cp:todo_1:turn1',
  anchor_todo_id: 'todo_1',
  anchor_tree_oid: '1'.repeat(40),
  anchor_source_state_sha256: 'a'.repeat(64),
  anchor_authoritative_value: 173.44,
  anchor_proxy_value: 180.0,
  quarantined_proxy_candidates: ['cand:todo_2:turn2'],
  confirmed_elite_candidates: ['cand:todo_1:turn1'],
  dead_end_count: 1,
  mandate: 'Switch to a distinct algorithmic mechanism.',
  prompt_markdown: '[LoopX 5-Stage Methodology Counterfactual Checkpoint Fork]\nTrigger: yardstick_cliff_or_reversal',
}

describe('TodoUnitMetaDecision (5-stage H2 checkpoint ratchet & counterfactual session fork)', () => {
  it('builds a valid LoopX skill-invocation activation message from a counterfactual fork brief', () => {
    const msg = buildCounterfactualActivationMessage({
      goalId: 'goal-opt',
      agentId: 'solver',
      brief: SAMPLE_FORK_BRIEF,
    })
    expect(msg.role).toBe('user')
    expect(msg.source).toEqual({
      kind: 'skill-invocation',
      name: 'loopx',
      form: 'instructions',
    })
    const firstBlock = msg.content[0] as { type: string; text: string }
    expect(firstBlock.text).toContain('yardstick_cliff_or_reversal')
    expect(firstBlock.text).toContain('Activate LoopX for goal_id=goal-opt, agent_id=solver.')
  })

  it('tracks settled Todo units, forwards turn token burn to checkpoint-ratchet, and forks + fences on H2 trigger', async () => {
    const cwd = await mkdtemp(join(tmpdir(), 'dsh-meta-h2-'))
    const harness = await createActivatedDriverHarness(cwd)
    try {
      let currentTurnPhase: 'todo1_admission' | 'todo2_after_todo1_settled' = 'todo1_admission'
      const seenRatchetArgs: string[][] = []
      const outcomes: TodoUnitMetaDecisionOutcome[] = []
      const forkCleanSession = vi.fn(async req => ({
        forked: true,
        newSessionId: req.proposedSessionId,
      }))

      const runner: FileRunner = async (_file, args) => {
        if (args.includes('resolve-agent-thread')) {
          return {
            exitCode: 0,
            stdout: JSON.stringify({
              schema_version: 'loopx_thread_agent_binding_resolution_v0',
              ok: true,
              status: 'bound',
              host_surface: 'deepseek-harness-native',
              thread_id: String(harness.agent.id),
              goal_id: 'goal-opt',
              agent_id: 'solver',
              matches: [{ goal_id: 'goal-opt', agent_id: 'solver' }],
            }),
            stderr: '',
          }
        }
        if (args.includes('quota') && args.includes('should-run')) {
          const turnIdIdx = args.indexOf('--turn-instance-id')
          const turnId = turnIdIdx >= 0 ? args[turnIdIdx + 1] : 'turn-x'
          const nextTodoId = currentTurnPhase === 'todo1_admission' ? 'todo_1' : 'todo_2'
          return {
            exitCode: 0,
            stdout: JSON.stringify({
              ok: true,
              mode: 'should-run',
              goal_id: 'goal-opt',
              should_run: true,
              agent_identity: { agent_id: 'solver', registered: true },
              heartbeat_receipt: {
                schema_version: 'heartbeat_receipt_v0',
                status: 'committed',
                turn_instance_id: turnId,
                settlement_identity: { goal_id: 'goal-opt', agent_id: 'solver', turn_instance_id: turnId, todo_id: nextTodoId },
              },
              selected_todo: { todo_id: nextTodoId },
            }),
            stderr: '',
          }
        }
        if (args.includes('heartbeat-prompt')) {
          const turnIdIdx = args.indexOf('--turn-instance-id')
          const turnId = turnIdIdx >= 0 ? args[turnIdIdx + 1] : 'turn-x'
          const nextTodoId = currentTurnPhase === 'todo1_admission' ? 'todo_1' : 'todo_2'
          return {
            exitCode: 0,
            stdout: JSON.stringify({
              schema_version: 'heartbeat_agent_input_v1',
              ok: true,
              goal_id: 'goal-opt',
              agent_id: 'solver',
              turn_instance_id: turnId,
              selected_todo_id: nextTodoId,
              task_body: `LOOPX_TURN=${turnId} Work on ${nextTodoId}`,
            }),
            stderr: '',
          }
        }
        if (args.includes('receipt') && args.includes('--include-settlement')) {
          const turnIdIdx = args.indexOf('--turn-instance-id')
          const turnId = turnIdIdx >= 0 ? args[turnIdIdx + 1] : 'turn-1'
          return {
            exitCode: 0,
            stdout: JSON.stringify({
              schema_version: 'quota_receipt_readback_v0',
              ok: true,
              goal_id: 'goal-opt',
              agent_id: 'solver',
              turn_instance_id: turnId,
              heartbeat_receipt: {
                status: 'committed',
                turn_instance_id: turnId,
                settlement_identity: {
                  goal_id: 'goal-opt',
                  agent_id: 'solver',
                  todo_id: 'todo_1',
                  turn_instance_id: turnId,
                },
              },
              settlement_verified: true,
              completion_receipt: {
                todo_id: 'todo_1',
                completion_receipt_id: 'rcpt-todo-1',
                exit_code: 0,
                sha256: '1'.repeat(64),
                source_ref: { path: '.loopx/receipts/todo_1.json', sha256: '2'.repeat(64) },
              },
            }),
            stderr: '',
          }
        }
        if (args.includes('checkpoint-ratchet')) {
          seenRatchetArgs.push([...args])
          return {
            exitCode: 0,
            stdout: JSON.stringify({
              ok: true,
              schema_version: 'loopx_explore_checkpoint_ratchet_report_v0',
              goal_id: 'goal-opt',
              node_id: 'node:opt',
              executed: true,
              captured_tree_oid: '2'.repeat(40),
              captured_source_state_sha256: 'b'.repeat(64),
              incumbent_ref_pinned: true,
              workspace_restored: true,
              restored_tree_oid: '1'.repeat(40),
              restored_tree_verified: true,
              decision: {
                schema_version: 'checkpoint_ratchet_decision_v0',
                ratchet_trigger: 'yardstick_cliff_or_reversal',
                ratchet_disposition: 'restore_incumbent_and_fork_session',
                should_capture_incumbent: false,
                should_restore_incumbent: true,
                should_fork_session: true,
                counterfactual_fork_brief: SAMPLE_FORK_BRIEF,
              },
            }),
            stderr: '',
          }
        }
        throw new Error(`Unexpected CLI args: ${args.join(' ')}`)
      }

      const driver = new LoopXContinuationDriver({
        isLiveAgent: () => true,
        runner,
        resolveCommand: async () => ({ file: 'loopx', prefix: [], skillCommand: 'loopx', version: 'loopx 2.4.0' }),
        makeTurnInstanceId: (() => {
          let i = 0
          return () => `turn-h2-${++i}`
        })(),
        todoUnitMetaDecision: {
          enabled: true,
          profilesPath: 'profiles.json',
          nodeId: 'node:opt',
          evalCmd: ['python3', 'scripts/probe.py'],
          forkCleanSession,
          onOutcome: outcome => { outcomes.push(outcome) },
        },
      })

      driver.observeAgent(harness.agent)
      await vi.waitFor(() => {
        expect(harness.queued.length).toBe(1)
      })

      // Simulate DSH admitting and completing Turn 1 with 42,500 tokens burned.
      const queuedMsg = harness.queued.shift()!
      driver.onInboxClaimed(harness.agent, queuedMsg)
      harness.setStatus('running')
      const userEv = harness.session.append('user/message', queuedMsg, { surfaceOp: 'append' })
      driver.onSessionEvent(harness.agent, userEv)
      const startEv = harness.session.append('turn/start', { turn: 2 })
      driver.onSessionEvent(harness.agent, startEv)
      const stepStartEv = harness.session.append('step/start', { turn: 2, step: 1 })
      driver.onSessionEvent(harness.agent, stepStartEv)
      const asstEv = harness.session.append('assistant/message', {
        turn: 2,
        step: 1,
        message: {
          id: 'asst-2' as MessageId,
          role: 'assistant',
          content: [{ type: 'text', text: 'Done todo_1' }],
          source: { kind: 'model', provider: 'deepseek-official', model: 'deepseek-flash' },
        },
        stream: [],
        usage: { inputTokens: 12000, cacheReadTokens: 28000, cacheWriteTokens: 1000, outputTokens: 1500, totalTokens: 42500 },
      }, { surfaceOp: 'append' })
      driver.onSessionEvent(harness.agent, asstEv)
      const endEv = harness.session.append('turn/end', { turn: 2, reason: { kind: 'completed' } })
      driver.onSessionEvent(harness.agent, endEv)

      // Settle Turn 1 -> triggers H2 checkpoint-ratchet + counterfactual session fork!
      currentTurnPhase = 'todo2_after_todo1_settled'
      harness.setStatus('idle')
      driver.onAgentStatus(harness.agent, 'idle')

      await vi.waitFor(() => {
        expect(outcomes.length).toBe(1)
      })

      expect(seenRatchetArgs).toHaveLength(1)
      const ratchetCall = seenRatchetArgs[0]!
      expect(ratchetCall).toContain('--token-cost')
      expect(ratchetCall[ratchetCall.indexOf('--token-cost') + 1]).toBe('42500')
      expect(forkCleanSession).toHaveBeenCalledTimes(1)
      expect(forkCleanSession.mock.calls[0]![0].inheritedAgentOptions).toEqual({
        provider: 'deepseek-official',
        model: 'deepseek-flash',
      })
      expect(outcomes[0]!.status).toBe('forked_counterfactual_session')
      expect(outcomes[0]!.forkedNewSession).toBe(true)
      expect(outcomes[0]!.newSessionId).toBe('sess-h2-main-h2fork-2')

      // Retiring session must NOT queue todo_2 because it was fenced on fork!
      expect(harness.queued).toHaveLength(0)

      await driver.dispose('removal')
    } finally {
      await harness.dispose()
      await rm(cwd, { recursive: true, force: true })
    }
  })

  it('passes --terminal-boundary on final settled Todo when quota.should_run becomes false', async () => {
    const cwd = await mkdtemp(join(tmpdir(), 'dsh-meta-terminal-'))
    const harness = await createActivatedDriverHarness(cwd, 'sess-h2-term')
    try {
      let allTodosDone = false
      const seenRatchetArgs: string[][] = []
      const outcomes: TodoUnitMetaDecisionOutcome[] = []

      const runner: FileRunner = async (_file, args) => {
        if (args.includes('resolve-agent-thread')) {
          return {
            exitCode: 0,
            stdout: JSON.stringify({
              schema_version: 'loopx_thread_agent_binding_resolution_v0',
              ok: true,
              status: 'bound',
              host_surface: 'deepseek-harness-native',
              thread_id: String(harness.agent.id),
              goal_id: 'goal-opt',
              agent_id: 'solver',
              matches: [{ goal_id: 'goal-opt', agent_id: 'solver' }],
            }),
            stderr: '',
          }
        }
        if (args.includes('quota') && args.includes('should-run')) {
          const turnIdIdx = args.indexOf('--turn-instance-id')
          const turnId = turnIdIdx >= 0 ? args[turnIdIdx + 1] : 'turn-x'
          if (allTodosDone) {
            return {
              exitCode: 0,
              stdout: JSON.stringify({
                ok: true,
                mode: 'should-run',
                goal_id: 'goal-opt',
                should_run: false,
                agent_identity: { agent_id: 'solver', registered: true },
              }),
              stderr: '',
            }
          }
          return {
            exitCode: 0,
            stdout: JSON.stringify({
              ok: true,
              mode: 'should-run',
              goal_id: 'goal-opt',
              should_run: true,
              agent_identity: { agent_id: 'solver', registered: true },
              heartbeat_receipt: {
                schema_version: 'heartbeat_receipt_v0',
                status: 'committed',
                turn_instance_id: turnId,
                settlement_identity: { goal_id: 'goal-opt', agent_id: 'solver', turn_instance_id: turnId, todo_id: 'todo_last' },
              },
              selected_todo: { todo_id: 'todo_last' },
            }),
            stderr: '',
          }
        }
        if (args.includes('heartbeat-prompt')) {
          const turnIdIdx = args.indexOf('--turn-instance-id')
          const turnId = turnIdIdx >= 0 ? args[turnIdIdx + 1] : 'turn-x'
          return {
            exitCode: 0,
            stdout: JSON.stringify({
              schema_version: 'heartbeat_agent_input_v1',
              ok: true,
              goal_id: 'goal-opt',
              agent_id: 'solver',
              turn_instance_id: turnId,
              selected_todo_id: 'todo_last',
              task_body: `LOOPX_TURN=${turnId} Work on todo_last`,
            }),
            stderr: '',
          }
        }
        if (args.includes('receipt') && args.includes('--include-settlement')) {
          const turnIdIdx = args.indexOf('--turn-instance-id')
          const turnId = turnIdIdx >= 0 ? args[turnIdIdx + 1] : 'turn-last'
          return {
            exitCode: 0,
            stdout: JSON.stringify({
              schema_version: 'quota_receipt_readback_v0',
              ok: true,
              goal_id: 'goal-opt',
              agent_id: 'solver',
              turn_instance_id: turnId,
              heartbeat_receipt: {
                status: 'committed',
                turn_instance_id: turnId,
                settlement_identity: {
                  goal_id: 'goal-opt',
                  agent_id: 'solver',
                  todo_id: 'todo_last',
                  turn_instance_id: turnId,
                },
              },
              settlement_verified: true,
              completion_receipt: {
                todo_id: 'todo_last',
                completion_receipt_id: 'rcpt-todo-last',
                exit_code: 0,
                sha256: '3'.repeat(64),
                source_ref: { path: '.loopx/receipts/todo_last.json', sha256: '4'.repeat(64) },
              },
            }),
            stderr: '',
          }
        }
        if (args.includes('checkpoint-ratchet')) {
          seenRatchetArgs.push([...args])
          return {
            exitCode: 0,
            stdout: JSON.stringify({
              ok: true,
              schema_version: 'loopx_explore_checkpoint_ratchet_report_v0',
              goal_id: 'goal-opt',
              node_id: 'node:opt',
              executed: true,
              captured_tree_oid: '3'.repeat(40),
              captured_source_state_sha256: 'c'.repeat(64),
              incumbent_ref_pinned: false,
              workspace_restored: true,
              restored_tree_oid: '1'.repeat(40),
              restored_tree_verified: true,
              decision: {
                schema_version: 'checkpoint_ratchet_decision_v0',
                ratchet_trigger: 'terminal_incumbent_ratchet_guard',
                ratchet_disposition: 'restore_incumbent_only',
                should_capture_incumbent: false,
                should_restore_incumbent: true,
                should_fork_session: false,
                counterfactual_fork_brief: null,
              },
            }),
            stderr: '',
          }
        }
        throw new Error(`Unexpected CLI args: ${args.join(' ')}`)
      }

      const driver = new LoopXContinuationDriver({
        isLiveAgent: () => true,
        runner,
        resolveCommand: async () => ({ file: 'loopx', prefix: [], skillCommand: 'loopx', version: 'loopx 2.4.0' }),
        todoUnitMetaDecision: {
          enabled: true,
          profilesPath: 'profiles.json',
          onOutcome: outcome => { outcomes.push(outcome) },
        },
      })

      driver.observeAgent(harness.agent)
      await vi.waitFor(() => {
        expect(harness.queued.length).toBe(1)
      })

      const queuedMsg = harness.queued.shift()!
      driver.onInboxClaimed(harness.agent, queuedMsg)
      harness.setStatus('running')
      driver.onSessionEvent(harness.agent, harness.session.append('user/message', queuedMsg, { surfaceOp: 'append' }))
      driver.onSessionEvent(harness.agent, harness.session.append('turn/start', { turn: 2 }))
      driver.onSessionEvent(harness.agent, harness.session.append('step/start', { turn: 2, step: 1 }))
      driver.onSessionEvent(harness.agent, harness.session.append('turn/end', { turn: 2, reason: { kind: 'completed' } }))

      allTodosDone = true
      harness.setStatus('idle')
      driver.onAgentStatus(harness.agent, 'idle')

      await vi.waitFor(() => {
        expect(outcomes.length).toBe(1)
      })

      expect(seenRatchetArgs[0]).toContain('--terminal-boundary')
      expect(outcomes[0]!.status).toBe('restored_incumbent_only')
      expect(outcomes[0]!.workspaceRestored).toBe(true)
      expect(outcomes[0]!.forkedNewSession).toBe(false)

      await driver.dispose('removal')
    } finally {
      await harness.dispose()
      await rm(cwd, { recursive: true, force: true })
    }
  })

  it('refuses to fork a counterfactual session when workspace restoration is blocked or unverified', async () => {
    const cwd = await mkdtemp(join(tmpdir(), 'dsh-meta-conflict-'))
    const harness = await createActivatedDriverHarness(cwd, 'sess-h2-conflict')
    try {
      let settled = false
      const forkCleanSession = vi.fn(async () => ({ forked: true, newSessionId: 'sess-should-not-fork' }))
      const outcomes: TodoUnitMetaDecisionOutcome[] = []

      const runner: FileRunner = async (_file, args) => {
        if (args.includes('resolve-agent-thread')) {
          return {
            exitCode: 0,
            stdout: JSON.stringify({
              schema_version: 'loopx_thread_agent_binding_resolution_v0',
              ok: true,
              status: 'bound',
              host_surface: 'deepseek-harness-native',
              thread_id: String(harness.agent.id),
              goal_id: 'goal-opt',
              agent_id: 'solver',
              matches: [{ goal_id: 'goal-opt', agent_id: 'solver' }],
            }),
            stderr: '',
          }
        }
        if (args.includes('quota') && args.includes('should-run')) {
          const turnIdIdx = args.indexOf('--turn-instance-id')
          const turnId = turnIdIdx >= 0 ? args[turnIdIdx + 1] : 'turn-c'
          const todoId = settled ? 'todo_2' : 'todo_1'
          return {
            exitCode: 0,
            stdout: JSON.stringify({
              ok: true,
              mode: 'should-run',
              goal_id: 'goal-opt',
              should_run: true,
              agent_identity: { agent_id: 'solver', registered: true },
              heartbeat_receipt: {
                schema_version: 'heartbeat_receipt_v0',
                status: 'committed',
                turn_instance_id: turnId,
                settlement_identity: { goal_id: 'goal-opt', agent_id: 'solver', turn_instance_id: turnId, todo_id: todoId },
              },
              selected_todo: { todo_id: todoId },
            }),
            stderr: '',
          }
        }
        if (args.includes('heartbeat-prompt')) {
          const turnIdIdx = args.indexOf('--turn-instance-id')
          const turnId = turnIdIdx >= 0 ? args[turnIdIdx + 1] : 'turn-c'
          const todoId = settled ? 'todo_2' : 'todo_1'
          return {
            exitCode: 0,
            stdout: JSON.stringify({
              schema_version: 'heartbeat_agent_input_v1',
              ok: true,
              goal_id: 'goal-opt',
              agent_id: 'solver',
              turn_instance_id: turnId,
              selected_todo_id: todoId,
              task_body: `LOOPX_TURN=${turnId} Work on ${todoId}`,
            }),
            stderr: '',
          }
        }
        if (args.includes('receipt') && args.includes('--include-settlement')) {
          const turnIdIdx = args.indexOf('--turn-instance-id')
          const turnId = turnIdIdx >= 0 ? args[turnIdIdx + 1] : 'turn-c1'
          return {
            exitCode: 0,
            stdout: JSON.stringify({
              schema_version: 'quota_receipt_readback_v0',
              ok: true,
              goal_id: 'goal-opt',
              agent_id: 'solver',
              turn_instance_id: turnId,
              heartbeat_receipt: {
                status: 'committed',
                turn_instance_id: turnId,
                settlement_identity: {
                  goal_id: 'goal-opt',
                  agent_id: 'solver',
                  todo_id: 'todo_1',
                  turn_instance_id: turnId,
                },
              },
              settlement_verified: true,
              completion_receipt: {
                todo_id: 'todo_1',
                completion_receipt_id: 'rcpt-todo-1',
                exit_code: 0,
                sha256: '5'.repeat(64),
                source_ref: { path: '.loopx/receipts/todo_1.json', sha256: '6'.repeat(64) },
              },
            }),
            stderr: '',
          }
        }
        if (args.includes('checkpoint-ratchet')) {
          return {
            exitCode: 1,
            stdout: JSON.stringify({
              ok: false,
              schema_version: 'loopx_explore_checkpoint_ratchet_report_v0',
              error: 'workspace_restore_conflict',
              restore_conflict: {
                reason: 'ignored_or_excluded_path_collision',
                target_tree_oid: '1'.repeat(40),
                conflicting_paths: ['config/generated.log'],
              },
              workspace_restored: false,
              restored_tree_oid: null,
              restored_tree_verified: false,
              decision: {
                schema_version: 'checkpoint_ratchet_decision_v0',
                ratchet_trigger: 'verification_gate_failed',
                ratchet_disposition: 'restore_incumbent_and_fork_session',
                should_capture_incumbent: false,
                should_restore_incumbent: true,
                should_fork_session: true,
                counterfactual_fork_brief: SAMPLE_FORK_BRIEF,
              },
            }),
            stderr: '',
          }
        }
        throw new Error(`Unexpected CLI args: ${args.join(' ')}`)
      }

      const driver = new LoopXContinuationDriver({
        isLiveAgent: () => true,
        runner,
        resolveCommand: async () => ({ file: 'loopx', prefix: [], skillCommand: 'loopx', version: 'loopx 2.4.0' }),
        todoUnitMetaDecision: {
          enabled: true,
          profilesPath: 'profiles.json',
          forkCleanSession,
          onOutcome: outcome => { outcomes.push(outcome) },
        },
      })

      driver.observeAgent(harness.agent)
      await vi.waitFor(() => {
        expect(harness.queued.length).toBe(1)
      })

      const queuedMsg = harness.queued.shift()!
      driver.onInboxClaimed(harness.agent, queuedMsg)
      harness.setStatus('running')
      driver.onSessionEvent(harness.agent, harness.session.append('user/message', queuedMsg, { surfaceOp: 'append' }))
      driver.onSessionEvent(harness.agent, harness.session.append('turn/start', { turn: 2 }))
      driver.onSessionEvent(harness.agent, harness.session.append('step/start', { turn: 2, step: 1 }))
      driver.onSessionEvent(harness.agent, harness.session.append('turn/end', { turn: 2, reason: { kind: 'completed' } }))

      settled = true
      harness.setStatus('idle')
      driver.onAgentStatus(harness.agent, 'idle')

      await vi.waitFor(() => {
        expect(outcomes.length).toBe(1)
      })

      expect(forkCleanSession).not.toHaveBeenCalled()
      expect(outcomes[0]!.status).toBe('error_kept_raw')
      expect(outcomes[0]!.workspaceRestored).toBe(false)
      expect(outcomes[0]!.forkedNewSession).toBe(false)

      await driver.dispose('removal')
    } finally {
      await harness.dispose()
      await rm(cwd, { recursive: true, force: true })
    }
  })
})
