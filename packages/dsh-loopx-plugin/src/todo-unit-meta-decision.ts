import { randomUUID } from 'node:crypto'
import type { Agent, AgentOptions } from '@deepseek-ai/dsh-agent'
import type { SessionSeq, UserMessage } from '@deepseek-ai/dsh-session'
import { LoopXCliError, runJsonCommand, runJsonMutationCommand } from './cli.ts'
import type { FileRunner, LoopXCommand } from './cli.ts'
import { decodeQuotaSettlementReadback } from './todo-unit-fold.ts'
import {
  captureTodoUnitPrefetchPin,
  detectTodoUnitPrefetchInterference,
  isTodoUnitDriverQuiescent,
} from './todo-unit-fold-coordinator.ts'
import type {
  TodoUnitDriverQuiescenceState,
  TodoUnitFoldRetentionSlice,
} from './todo-unit-fold-coordinator.ts'

export const CHECKPOINT_RATCHET_REPORT_SCHEMA = 'loopx_explore_checkpoint_ratchet_report_v0'
export const CHECKPOINT_RATCHET_DECISION_SCHEMA = 'checkpoint_ratchet_decision_v0'

export interface TodoUnitCounterfactualForkBrief {
  readonly trigger: string
  readonly anchor_checkpoint_id: string
  readonly anchor_todo_id: string | null
  readonly anchor_tree_oid: string | null
  readonly anchor_source_state_sha256: string
  readonly anchor_authoritative_value: number
  readonly anchor_proxy_value: number | null
  readonly quarantined_proxy_candidates: readonly string[]
  readonly confirmed_elite_candidates: readonly string[]
  readonly dead_end_count: number
  readonly mandate: string
  readonly prompt_markdown: string
}

export interface TodoUnitCounterfactualForkRequest {
  readonly goalId: string
  readonly agentId: string
  readonly settledTodoId: string
  readonly turnInstanceId: string
  readonly retiringAgent: Agent
  readonly cwd: string
  readonly command: LoopXCommand
  readonly forkIndex: number
  readonly proposedSessionId: string
  readonly inheritedAgentOptions: AgentOptions | undefined
  readonly brief: TodoUnitCounterfactualForkBrief
  readonly report: Record<string, unknown>
  readonly signal: AbortSignal
}

export interface TodoUnitCounterfactualForkResult {
  readonly forked: boolean
  readonly newSessionId?: string | undefined
}

export interface TodoUnitMetaDecisionOutcome {
  readonly status:
    | 'disabled'
    | 'skipped_inactive_or_non_quiescent'
    | 'skipped_unverified_settlement'
    | 'evaluated_continue'
    | 'restored_incumbent_only'
    | 'forked_counterfactual_session'
    | 'error_kept_raw'
  readonly todoId?: string | undefined
  readonly turnInstanceId?: string | undefined
  readonly checkpointId?: string | undefined
  readonly ratchetTrigger?: string | undefined
  readonly ratchetDisposition?: string | undefined
  readonly workspaceRestored: boolean
  readonly restoredTreeOid?: string | null | undefined
  readonly forkedNewSession: boolean
  readonly newSessionId?: string | undefined
  readonly report?: Record<string, unknown> | undefined
  readonly errorMessage?: string | undefined
}

export interface TodoUnitMetaDecisionPolicy {
  /** Strictly default-off: active ONLY when explicitly `true`. */
  readonly enabled: boolean
  /** Path to `{authoritative, proxy?, node_id?, theoretical_bound?, calibration_repeats?}` JSON file. */
  readonly profilesPath: string
  /** Optional Explore node identifier override (defaults to `node:checkpoint_ratchet`). */
  readonly nodeId?: string | undefined
  /** Optional bounded verification/metric probe argv array (`shell=false`), returning JSON metrics. */
  readonly evalCmd?: readonly string[] | undefined
  /** Bounded probe timeout in seconds (defaults to 60). */
  readonly evalTimeoutSeconds?: number | undefined
  /** Minimum consecutive non-advancing steps before plateau fork (2..16). */
  readonly minStallSteps?: number | undefined
  /** Optional known metric bound for remaining-gap reduction relief. */
  readonly theoreticalBound?: number | undefined
  /** Fork a clean session immediately when verification/tests break after a verified incumbent (default true). */
  readonly forkOnVerificationFailure?: boolean | undefined
  /** Fork a clean session immediately on single-step severe regression (default false). */
  readonly forkOnIncumbentRegression?: boolean | undefined
  /** Optional explicit model/provider options for forked sessions (defaults to inheriting retiring agent model). */
  readonly agentOptions?: AgentOptions | undefined
  /** Optional custom session-fork executor (wired automatically by `driver.ts` `apply(ctx, config)`). */
  readonly forkCleanSession?: (
    request: TodoUnitCounterfactualForkRequest,
  ) => Promise<TodoUnitCounterfactualForkResult>
  /** Optional observer callback invoked after each settled-Todo meta-decision evaluation. */
  readonly onOutcome?: ((outcome: TodoUnitMetaDecisionOutcome) => void) | undefined
}

export interface TodoUnitMetaDecisionHost {
  readonly policy: TodoUnitMetaDecisionPolicy | undefined
  readonly runner: FileRunner | undefined
  readonly isDisposed: () => boolean
  readonly warn: (message: string) => void
  readonly ensureReady: (signal: AbortSignal, session: Agent['session']) => void
  readonly nextForkIndex: (goalId: string, agentId: string) => number
}

function asPlainObject(value: unknown): Record<string, unknown> | undefined {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : undefined
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

function sanitizeCheckpointToken(raw: string): string {
  return raw.replace(/[^A-Za-z0-9._:-]+/g, '_').slice(0, 48) || 'unit'
}

/** Sum recorded assistant step token burn across `[admittedSeq..now]` on the active session. */
export function extractSettledTurnTokenCost(
  session: Agent['session'],
  admittedSeq: SessionSeq | undefined,
): number | undefined {
  try {
    const events = session.snapshotEvents()
    let sum = 0
    let observed = false
    const minSeq = admittedSeq !== undefined ? Number(admittedSeq) : 0
    for (const ev of events) {
      if (Number(ev.seq) < minSeq) continue
      if (ev.type !== 'assistant/message') continue
      const data = asPlainObject(ev.data)
      const usage = asPlainObject(data?.usage)
      if (usage === undefined) continue
      const total = Number(usage.totalTokens ?? usage.total ?? Number.NaN)
      if (Number.isFinite(total) && total > 0) {
        sum += total
        observed = true
        continue
      }
      const input = Number(usage.inputTokens ?? usage.input ?? 0)
      const output = Number(usage.outputTokens ?? usage.output ?? 0)
      const cacheRead = Number(usage.cacheReadTokens ?? usage.cacheRead ?? 0)
      const cacheWrite = Number(usage.cacheWriteTokens ?? usage.cacheWrite ?? 0)
      const parts = input + output + cacheRead + cacheWrite
      if (Number.isFinite(parts) && parts > 0) {
        sum += parts
        observed = true
      }
    }
    return observed && sum > 0 ? sum : undefined
  } catch {
    return undefined
  }
}

/** Build the LoopX activation UserMessage carrying the 5-stage counterfactual fork brief. */
export function buildCounterfactualActivationMessage(params: {
  readonly goalId: string
  readonly agentId: string
  readonly brief: TodoUnitCounterfactualForkBrief
}): UserMessage {
  const text = [
    params.brief.prompt_markdown,
    '',
    `Activate LoopX for goal_id=${params.goalId}, agent_id=${params.agentId}.`,
    'Reply with `LOOPX_ACTIVATED` immediately without running tools or completing any todo yet; the LoopX driver will dispatch the next open todo turn.',
  ].join('\n')
  const content: UserMessage['content'] = Object.freeze([
    Object.freeze({ type: 'text' as const, text }),
  ]) as UserMessage['content']
  return Object.freeze({
    id: randomUUID() as UserMessage['id'],
    role: 'user' as const,
    content,
    source: Object.freeze({
      kind: 'skill-invocation' as const,
      name: 'loopx',
      form: 'instructions' as const,
    }),
  }) as unknown as UserMessage
}

function decodeCounterfactualForkBrief(
  value: unknown,
): TodoUnitCounterfactualForkBrief | undefined {
  const obj = asPlainObject(value)
  if (obj === undefined) return undefined
  if (
    typeof obj.trigger !== 'string'
    || typeof obj.anchor_checkpoint_id !== 'string'
    || typeof obj.anchor_source_state_sha256 !== 'string'
    || typeof obj.anchor_authoritative_value !== 'number'
    || typeof obj.mandate !== 'string'
    || typeof obj.prompt_markdown !== 'string'
  ) {
    return undefined
  }
  return {
    trigger: obj.trigger,
    anchor_checkpoint_id: obj.anchor_checkpoint_id,
    anchor_todo_id: typeof obj.anchor_todo_id === 'string' ? obj.anchor_todo_id : null,
    anchor_tree_oid: typeof obj.anchor_tree_oid === 'string' ? obj.anchor_tree_oid : null,
    anchor_source_state_sha256: obj.anchor_source_state_sha256,
    anchor_authoritative_value: obj.anchor_authoritative_value,
    anchor_proxy_value: typeof obj.anchor_proxy_value === 'number' ? obj.anchor_proxy_value : null,
    quarantined_proxy_candidates: Array.isArray(obj.quarantined_proxy_candidates)
      ? obj.quarantined_proxy_candidates.filter((x): x is string => typeof x === 'string')
      : [],
    confirmed_elite_candidates: Array.isArray(obj.confirmed_elite_candidates)
      ? obj.confirmed_elite_candidates.filter((x): x is string => typeof x === 'string')
      : [],
    dead_end_count: typeof obj.dead_end_count === 'number' ? obj.dead_end_count : 0,
    mandate: obj.mandate,
    prompt_markdown: obj.prompt_markdown,
  }
}

function resolveInheritedAgentOptions(
  agent: Agent,
  explicit: AgentOptions | undefined,
): AgentOptions | undefined {
  if (explicit !== undefined) return explicit
  try {
    const selected = agent.model?.current?.()
    if (selected !== undefined) {
      return {
        provider: selected.provider,
        model: selected.model,
        ...(selected.reasoningEffort !== undefined ? { reasoningEffort: selected.reasoningEffort } : {}),
        ...(agent.options?.maxTokens !== undefined ? { maxTokens: agent.options.maxTokens } : {}),
      }
    }
  } catch {
    // Fall back to agent.options below if model selection projection is unavailable.
  }
  if (agent.options !== undefined && (agent.options.provider !== undefined || agent.options.model !== undefined)) {
    return { ...agent.options }
  }
  return undefined
}

function emitOutcome(
  policy: TodoUnitMetaDecisionPolicy | undefined,
  outcome: TodoUnitMetaDecisionOutcome,
): TodoUnitMetaDecisionOutcome {
  try {
    policy?.onOutcome?.(outcome)
  } catch {
    // Telemetry listeners must never disrupt driver continuation.
  }
  return outcome
}

/**
 * Evaluate the 5-stage methodology `checkpoint-ratchet` operator on a quiescent settled
 * Todo boundary (including terminal closeout when `quota.should_run === false`).
 * When a self-calibrated plateau, Yardstick cliff, or verification failure triggers
 * rollback + counterfactual session fork while open Todos remain, restores the best
 * verified Git-tree checkpoint and forks onto a clean DSH session seeded with the
 * empirical dead-end exclusion brief.
 */
export async function evaluateSettledTodoUnitMetaDecision(params: {
  readonly host: TodoUnitMetaDecisionHost
  readonly command: LoopXCommand
  readonly agent: Agent
  readonly state: TodoUnitDriverQuiescenceState
  readonly retained: TodoUnitFoldRetentionSlice
  readonly binding: { readonly goalId: string; readonly agentId: string }
  readonly quota: Record<string, unknown>
  readonly clearActiveUnitOnFinish: boolean
  readonly signal: AbortSignal
}): Promise<TodoUnitMetaDecisionOutcome> {
  const { host, command, agent, state, retained, binding, quota, clearActiveUnitOnFinish, signal } = params
  const policy = host.policy
  if (policy?.enabled !== true) {
    return { status: 'disabled', workspaceRestored: false, forkedNewSession: false }
  }
  const active = retained.activeTodoUnit
  if (
    active === undefined
    || active.goalId !== binding.goalId
    || active.agentId !== binding.agentId
    || active.completedCleanly !== true
    || state.activation.pendingSelection !== undefined
    || state.pauseAfterTurnError
  ) {
    return {
      status: 'skipped_inactive_or_non_quiescent',
      workspaceRestored: false,
      forkedNewSession: false,
    }
  }
  const sessionCwd = agent.session.header.cwd
  if (
    !isTodoUnitDriverQuiescent(agent, state)
    || typeof sessionCwd !== 'string'
    || sessionCwd.length === 0
  ) {
    return emitOutcome(policy, {
      status: 'skipped_inactive_or_non_quiescent',
      workspaceRestored: false,
      forkedNewSession: false,
    })
  }

  const recovery = asPlainObject(quota.unsettled_host_turn_recovery)
  if (
    recovery?.schema_version === 'unsettled_host_turn_recovery_v0'
    && recovery.state === 'attention_required'
  ) {
    if (clearActiveUnitOnFinish) retained.activeTodoUnit = undefined
    return emitOutcome(policy, {
      status: 'skipped_unverified_settlement',
      workspaceRestored: false,
      forkedNewSession: false,
    })
  }

  const dedupeKey = `${active.todoId ?? 'todo'}:${active.turnInstanceId}`
  const cached = retained.todoUnitMetaDecisions?.get(dedupeKey) as TodoUnitMetaDecisionOutcome | undefined
  if (cached !== undefined) {
    return cached
  }

  const receiptAnchor = active.anchor
    ?? (active.todoId !== undefined ? retained.todoUnitAnchors?.get(active.todoId) : undefined)
  const receiptPin = captureTodoUnitPrefetchPin(
    agent,
    state,
    retained,
    active.todoId ?? '',
    receiptAnchor,
  )

  try {
    const readback = await runJsonCommand(command, [
      '--registry', '.loopx/registry.json', '--format', 'json', 'quota', 'receipt',
      '--include-settlement',
      '--goal-id', binding.goalId, '--agent-id', binding.agentId,
      '--turn-instance-id', active.turnInstanceId,
    ], {
      runner: host.runner,
      cwd: sessionCwd,
      signal,
    })
    host.ensureReady(signal, state.activation.session)
    if (
      detectTodoUnitPrefetchInterference(
        host.isDisposed(),
        agent,
        state,
        retained,
        active.todoId ?? '',
        active.anchor,
        receiptPin,
      ) !== null
    ) {
      return emitOutcome(policy, {
        status: 'skipped_inactive_or_non_quiescent',
        workspaceRestored: false,
        forkedNewSession: false,
      })
    }

    const decoded = decodeQuotaSettlementReadback(
      readback,
      binding.goalId,
      binding.agentId,
      active.turnInstanceId,
      active.todoId,
    )
    if (!decoded.verified) {
      if (clearActiveUnitOnFinish) retained.activeTodoUnit = undefined
      return emitOutcome(policy, {
        status: 'skipped_unverified_settlement',
        workspaceRestored: false,
        forkedNewSession: false,
      })
    }

    const settledTodoId = decoded.completionReceipt.todoId
    const shortTurn = sanitizeCheckpointToken(active.turnInstanceId).slice(-16)
    const checkpointId = `cp:${sanitizeCheckpointToken(settledTodoId)}:${shortTurn}`
    const candidateRef = `cand:${sanitizeCheckpointToken(settledTodoId)}:${shortTurn}`
    const isTerminal = quota.should_run === false
    const tokenCost = extractSettledTurnTokenCost(agent.session, active.admittedSeq)

    const cliArgs: string[] = [
      '--registry', '.loopx/registry.json',
      '--format', 'json',
      'explore', 'checkpoint-ratchet',
      '--goal-id', binding.goalId,
      '--agent-id', binding.agentId,
      '--profiles-json', policy.profilesPath,
      '--checkpoint-id', checkpointId,
      '--candidate-ref', candidateRef,
      '--todo-id', settledTodoId,
      '--workspace-dir', sessionCwd,
      '--execute',
    ]
    if (policy.nodeId !== undefined && policy.nodeId.trim().length > 0) {
      cliArgs.push('--node-id', policy.nodeId.trim())
    }
    if (policy.evalCmd !== undefined && policy.evalCmd.length > 0) {
      cliArgs.push('--eval-cmd-json', JSON.stringify([...policy.evalCmd]))
    }
    if (policy.evalTimeoutSeconds !== undefined) {
      cliArgs.push('--eval-timeout-seconds', String(policy.evalTimeoutSeconds))
    }
    if (tokenCost !== undefined) {
      cliArgs.push('--token-cost', String(tokenCost))
    }
    if (isTerminal) {
      cliArgs.push('--open-todos-remaining', '0', '--terminal-boundary')
    }
    if (policy.minStallSteps !== undefined) {
      cliArgs.push('--min-stall-steps', String(policy.minStallSteps))
    }
    if (policy.theoreticalBound !== undefined) {
      cliArgs.push('--theoretical-bound', String(policy.theoreticalBound))
    }
    if (policy.forkOnVerificationFailure !== undefined) {
      cliArgs.push(
        policy.forkOnVerificationFailure
          ? '--fork-on-verification-failure'
          : '--no-fork-on-verification-failure',
      )
    }
    if (policy.forkOnIncumbentRegression !== undefined) {
      cliArgs.push(
        policy.forkOnIncumbentRegression
          ? '--fork-on-incumbent-regression'
          : '--no-fork-on-incumbent-regression',
      )
    }

    if (signal.aborted) {
      throw new LoopXCliError('aborted', 'meta-decision cancelled before checkpoint-ratchet', false)
    }
    const timeoutMs = Math.max(30_000, Math.round(((policy.evalTimeoutSeconds ?? 60) + 30) * 1000))
    const report = await runJsonMutationCommand(command, cliArgs, {
      runner: host.runner,
      cwd: sessionCwd,
      timeoutMs,
      validate: payload => payload.schema_version === CHECKPOINT_RATCHET_REPORT_SCHEMA && payload.ok === true,
    })
    host.ensureReady(signal, state.activation.session)

    const decision = asPlainObject(report.decision)
    if (decision?.schema_version !== CHECKPOINT_RATCHET_DECISION_SCHEMA) {
      throw new LoopXCliError('invalid_schema', 'checkpoint-ratchet returned an unexpected decision schema', false)
    }

    const trigger = typeof decision.ratchet_trigger === 'string' ? decision.ratchet_trigger : 'none'
    const disposition = typeof decision.ratchet_disposition === 'string' ? decision.ratchet_disposition : 'continue_probing'
    const requiresRestore = decision.should_restore_incumbent === true
    const workspaceRestored = report.workspace_restored === true && report.restored_tree_verified === true
    if (requiresRestore && !workspaceRestored) {
      throw new LoopXCliError(
        'invalid_schema',
        'checkpoint-ratchet requested incumbent restoration without verified workspace restoration',
        false,
      )
    }
    const restoredTreeOid = typeof report.restored_tree_oid === 'string' ? report.restored_tree_oid : null
    const shouldFork = decision.should_fork_session === true && !isTerminal && (!requiresRestore || workspaceRestored)
    const brief = decodeCounterfactualForkBrief(decision.counterfactual_fork_brief)

    let forkedNewSession = false
    let newSessionId: string | undefined

    if (shouldFork && brief !== undefined && policy.forkCleanSession !== undefined) {
      const forkIndex = host.nextForkIndex(binding.goalId, binding.agentId)
      const baseId = String(agent.id).replace(/-h2fork-\d+$/u, '')
      const proposedSessionId = `${baseId}-h2fork-${forkIndex}`
      const forkRes = await policy.forkCleanSession({
        goalId: binding.goalId,
        agentId: binding.agentId,
        settledTodoId,
        turnInstanceId: active.turnInstanceId,
        retiringAgent: agent,
        cwd: sessionCwd,
        command,
        forkIndex,
        proposedSessionId,
        inheritedAgentOptions: resolveInheritedAgentOptions(agent, policy.agentOptions),
        brief,
        report,
        signal,
      })
      if (forkRes.forked) {
        forkedNewSession = true
        newSessionId = forkRes.newSessionId ?? proposedSessionId
        retained.counterfactualSessionRetired = true
        retained.activeTodoUnit = undefined
      }
    }

    const outcome: TodoUnitMetaDecisionOutcome = {
      status: forkedNewSession
        ? 'forked_counterfactual_session'
        : workspaceRestored
          ? 'restored_incumbent_only'
          : 'evaluated_continue',
      todoId: settledTodoId,
      turnInstanceId: active.turnInstanceId,
      checkpointId,
      ratchetTrigger: trigger,
      ratchetDisposition: disposition,
      workspaceRestored,
      restoredTreeOid,
      forkedNewSession,
      ...(newSessionId !== undefined ? { newSessionId } : {}),
      report,
    }
    retained.todoUnitMetaDecisions ??= new Map()
    retained.todoUnitMetaDecisions.set(dedupeKey, outcome)
    return emitOutcome(policy, outcome)
  } catch (error: unknown) {
    if (error instanceof LoopXCliError && error.kind === 'aborted') throw error
    const msg = errorText(error)
    host.warn(`dsh-loopx-driver: todo_unit_meta_decision_kept_raw error=${msg}`)
    return emitOutcome(policy, {
      status: 'error_kept_raw',
      todoId: active.todoId,
      turnInstanceId: active.turnInstanceId,
      workspaceRestored: false,
      forkedNewSession: false,
      errorMessage: msg,
    })
  } finally {
    if (clearActiveUnitOnFinish && retained.activeTodoUnit === active) {
      retained.activeTodoUnit = undefined
    }
  }
}
