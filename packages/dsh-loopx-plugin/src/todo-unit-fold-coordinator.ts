import { randomUUID } from 'node:crypto'
import type { Agent } from '@deepseek-ai/dsh-agent'
import type { SessionEvent, SessionSeq } from '@deepseek-ai/dsh-session'
import { LoopXCliError, runJsonCommand } from './cli.ts'
import type { FileRunner, LoopXCommand } from './cli.ts'
import {
  applyTodoUnitFoldAndPrefetch,
  decodeQuotaSettlementReadback,
  deriveMessagesPrefixDigest,
  extractModelCapabilitiesFromQuota,
  extractTodoIdFromQuotaAndHeartbeat,
  preflightTodoUnitFoldForObs,
  recordDshTodoUnitAnchor,
  validateTodoUnitObsForExecution,
  verifyPostFoldServerCacheUsage,
} from './todo-unit-fold.ts'
import type {
  RecordedPostFoldCacheTelemetry,
  TodoUnitAnchor,
  TodoUnitAnchorInput,
  TodoUnitFoldOutcome,
  TodoUnitFoldPolicy,
  TodoUnitFoldRequest,
  TodoUnitObsRunner,
} from './todo-unit-fold.ts'

export interface PendingPostFoldCacheVerification {
  readonly key: string
  readonly todoId: string
  readonly turnInstanceId: string
  readonly contextEpoch: string
  readonly sessionId: string
  readonly anchorSha256: string
  readonly anchorPrefixDigest: string
  readonly anchorPrefixNodeCount: number
  readonly expectedAnchorPrefixTokens: number
  readonly foldedEventSeq: SessionSeq
  readonly preFoldProvider: string | null
  readonly preFoldModelId: string | null
  readonly preFoldServingEngine: string | null
  readonly preFoldAssistantEventSeq: SessionSeq | null
  readonly outcome: TodoUnitFoldOutcome
}

export interface ActiveTodoUnitState {
  readonly goalId: string
  readonly agentId: string
  readonly todoId?: string | undefined
  readonly turnInstanceId: string
  readonly contextEpoch: string
  readonly startStepIndex: number
  endStepIndex: number
  anchor?: TodoUnitAnchor | undefined
  admittedSeq?: SessionSeq | undefined
  completedCleanly?: boolean | undefined
}

export interface TodoUnitFoldRetentionSlice {
  todoUnitContextEpoch?: string | undefined
  todoUnitStepCount?: number | undefined
  activeTodoUnit?: ActiveTodoUnitState | undefined
  todoUnitAnchors?: Map<string, TodoUnitAnchor> | undefined
  todoUnitFolds?: Map<string, TodoUnitFoldOutcome> | undefined
  todoUnitFoldsInFlight?: Map<string, Promise<TodoUnitFoldOutcome>> | undefined
  pendingPostFoldCacheVerifications?: Map<string, PendingPostFoldCacheVerification> | undefined
  postFoldCacheVerifications?: Map<string, RecordedPostFoldCacheTelemetry> | undefined
}

export interface TodoUnitPrefetchPin {
  readonly session: Agent['session']
  readonly activationSession: Agent['session']
  readonly activeUnit: ActiveTodoUnitState | undefined
  readonly anchor: TodoUnitAnchor | undefined
  readonly storedAnchor: TodoUnitAnchor | undefined
  readonly stepCount: number
  readonly nodes: readonly SessionSeq[]
  readonly tailSeqs: readonly SessionSeq[]
  readonly eventCount: number
  readonly lastEventSeq: number
}

export interface TodoUnitDriverQuiescenceState {
  readonly stopping: boolean
  readonly competing: boolean
  readonly pauseAfterTurnError: boolean
  readonly commands: ReadonlySet<string>
  readonly activation: {
    readonly session: Agent['session']
    readonly pendingModelCalls: ReadonlySet<string>
    readonly pendingSelection?: unknown
  }
}

function asPlainRecord(value: unknown): Record<string, unknown> | undefined {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : undefined
}

function errorMessageText(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

function inboxHasPendingMessages(inbox: Agent['inbox']): boolean {
  return inbox.nextTurn.length > 0 || inbox.nextStep.length > 0
}

export function isTodoUnitDriverQuiescent(
  agent: Agent,
  state: TodoUnitDriverQuiescenceState,
): boolean {
  return agent.status === 'idle'
    && !state.competing
    && state.commands.size === 0
    && !inboxHasPendingMessages(agent.inbox)
    && state.activation.pendingModelCalls.size === 0
    && agent.id === agent.session.id
    && agent.id === agent.session.header.id
}

export function captureTodoUnitPrefetchPin(
  agent: Agent,
  state: TodoUnitDriverQuiescenceState,
  retained: TodoUnitFoldRetentionSlice,
  todoId: string,
  anchor: TodoUnitAnchor | undefined,
): TodoUnitPrefetchPin {
  const session = agent.session
  const nodes = [...session.surface.nodes]
  const events = session.snapshotEvents()
  const prefixCount = anchor?.prefixNodeCount ?? 0
  return {
    session,
    activationSession: state.activation.session,
    activeUnit: retained.activeTodoUnit,
    anchor,
    storedAnchor: todoId ? retained.todoUnitAnchors?.get(todoId) : undefined,
    stepCount: retained.todoUnitStepCount ?? 0,
    nodes,
    tailSeqs: nodes.slice(prefixCount),
    eventCount: events.length,
    lastEventSeq: Number(events.at(-1)?.seq ?? 0),
  }
}

export function detectTodoUnitPrefetchInterference(
  driverDisposed: boolean,
  agent: Agent,
  state: TodoUnitDriverQuiescenceState,
  retained: TodoUnitFoldRetentionSlice,
  todoId: string,
  anchorOverride: TodoUnitAnchor | undefined,
  pin: TodoUnitPrefetchPin,
): string | null {
  if (
    driverDisposed || state.stopping || agent.session !== pin.session
    || state.activation.session !== pin.activationSession
    || agent.id !== agent.session.id || agent.id !== agent.session.header.id
  ) {
    return 'session_changed_during_prefetch'
  }
  if (retained.activeTodoUnit !== pin.activeUnit) {
    return 'active_unit_changed_during_prefetch'
  }
  const currentStoredAnchor = todoId ? retained.todoUnitAnchors?.get(todoId) : undefined
  const currentAnchor = anchorOverride ?? currentStoredAnchor
  if (
    currentAnchor !== pin.anchor
    || currentStoredAnchor !== pin.storedAnchor
    || (retained.todoUnitStepCount ?? 0) !== pin.stepCount
  ) {
    return 'segment_advanced_during_prefetch'
  }
  const events = pin.session.snapshotEvents()
  const newEvents = events.filter((ev, idx) => idx >= pin.eventCount || Number(ev.seq) > pin.lastEventSeq)
  if (newEvents.some(ev => ev.type === 'user/message')) {
    return 'user_message_during_prefetch'
  }
  if (newEvents.some(ev => (
    ev.type === 'step/start' || ev.type === 'turn/start'
    || ev.type === 'assistant/message' || ev.type === 'tool/call' || ev.type === 'tool/result'
  ))) {
    return 'segment_advanced_during_prefetch'
  }
  const liveNodes = pin.session.surface.nodes
  if (liveNodes.length !== pin.nodes.length || liveNodes.some((seq, idx) => seq !== pin.nodes[idx])) {
    return 'tail_changed_during_prefetch'
  }
  if (!isTodoUnitDriverQuiescent(agent, state)) {
    return 'non_quiescent_boundary'
  }
  return null
}

export function clearTodoUnitSessionRetention(retained: TodoUnitFoldRetentionSlice): void {
  retained.todoUnitAnchors?.clear()
  retained.todoUnitFolds?.clear()
  retained.pendingPostFoldCacheVerifications?.clear()
  retained.postFoldCacheVerifications?.clear()
  retained.activeTodoUnit = undefined
  retained.todoUnitContextEpoch = undefined
  retained.todoUnitStepCount = 0
}

export function anchorTodoUnitOnSession(
  agent: Agent,
  retained: TodoUnitFoldRetentionSlice,
  policy: TodoUnitFoldPolicy | undefined,
  input: TodoUnitAnchorInput,
): TodoUnitAnchor | null {
  if (policy?.enabled !== true) return null
  if (typeof agent.session.deriveMessages !== 'function') return null
  const anchor = recordDshTodoUnitAnchor(agent.session, input)
  retained.todoUnitAnchors ??= new Map()
  retained.todoUnitAnchors.set(anchor.todoId, anchor)
  return anchor
}

export function anchorQueuedTodoUnit(params: {
  readonly agent: Agent
  readonly retained: TodoUnitFoldRetentionSlice
  readonly policy: TodoUnitFoldPolicy | undefined
  readonly goalId: string
  readonly agentId: string
  readonly turnInstanceId: string
  readonly todoId?: string | undefined
}): void {
  if (params.policy?.enabled !== true) return
  const contextEpoch = params.retained.todoUnitContextEpoch
    ??= `dsh:${params.agent.session.header.id}:${randomUUID()}`
  const startStepIndex = params.retained.todoUnitStepCount ?? 0
  const anchor = params.todoId !== undefined
    ? anchorTodoUnitOnSession(params.agent, params.retained, params.policy, {
      todoId: params.todoId,
      turnInstanceId: params.turnInstanceId,
      contextEpoch,
      anchorStepIndex: startStepIndex,
    })
    : null
  params.retained.activeTodoUnit = {
    goalId: params.goalId,
    agentId: params.agentId,
    todoId: params.todoId,
    turnInstanceId: params.turnInstanceId,
    contextEpoch,
    startStepIndex,
    endStepIndex: startStepIndex,
    anchor: anchor ?? undefined,
  }
}

export function rollbackQueuedTodoUnitAnchor(
  retained: TodoUnitFoldRetentionSlice,
  turnInstanceId: string,
): void {
  if (retained.activeTodoUnit?.turnInstanceId === turnInstanceId) {
    if (retained.activeTodoUnit.todoId !== undefined) {
      retained.todoUnitAnchors?.delete(retained.activeTodoUnit.todoId)
    }
    retained.activeTodoUnit = undefined
  }
}

function resolveAgentModelDefaults(agent: Agent): {
  readonly modelId?: string | undefined
  readonly servingEngine?: string | undefined
  readonly thinkingMode?: boolean | undefined
} {
  const rawAgent = agent as unknown as {
    readonly model?: {
      readonly current?: (() => {
        readonly provider?: unknown
        readonly model?: unknown
        readonly reasoningEffort?: unknown
      } | undefined) | undefined
    } | undefined
    readonly options?: {
      readonly provider?: unknown
      readonly model?: unknown
      readonly reasoningEffort?: unknown
    } | undefined
  }
  const currentSel = typeof rawAgent.model?.current === 'function' ? rawAgent.model.current() : undefined
  const modelId = typeof currentSel?.model === 'string' && currentSel.model.trim().length > 0
    ? currentSel.model.trim()
    : typeof rawAgent.options?.model === 'string' && rawAgent.options.model.trim().length > 0
      ? rawAgent.options.model.trim()
      : undefined
  const provider = typeof currentSel?.provider === 'string' && currentSel.provider.trim().length > 0
    ? currentSel.provider.trim()
    : typeof rawAgent.options?.provider === 'string' && rawAgent.options.provider.trim().length > 0
      ? rawAgent.options.provider.trim()
      : undefined
  const effort = currentSel?.reasoningEffort ?? rawAgent.options?.reasoningEffort
  const thinkingMode = typeof effort === 'string' && effort.trim().length > 0 && effort !== 'none'
    ? true
    : undefined
  const servingEngine = provider?.toLowerCase() === 'freetoken' ? 'freetoken' : undefined
  return { modelId, servingEngine, thinkingMode }
}

function hasInterveningRouteSwitch(
  session: Agent['session'],
  pending: PendingPostFoldCacheVerification,
  postFoldEvent: SessionEvent<'assistant/message'>,
  observedProvider: string | null,
  observedModelId: string | null,
): boolean {
  if (!pending.preFoldProvider || !pending.preFoldModelId) return false
  const lowerBoundSeq = pending.preFoldAssistantEventSeq !== null
    ? Number(pending.preFoldAssistantEventSeq)
    : Number(pending.foldedEventSeq)
  const upperBoundSeq = Number(postFoldEvent.seq)
  for (const ev of session.snapshotEvents()) {
    const seqNum = Number(ev.seq)
    if (seqNum <= lowerBoundSeq || seqNum > upperBoundSeq) continue
    const rawEv = ev as { readonly type: string; readonly data?: unknown }
    if (rawEv.type === 'request/header') {
      const data = asPlainRecord(rawEv.data)
      const header = asPlainRecord(data?.header)
      const config = asPlainRecord(header?.config)
      const cfgProvider = typeof config?.provider === 'string' && config.provider.trim().length > 0
        ? config.provider.trim()
        : null
      const cfgModel = typeof config?.model === 'string' && config.model.trim().length > 0
        ? config.model.trim()
        : null
      if (cfgProvider !== null && cfgProvider !== pending.preFoldProvider) return true
      if (cfgModel !== null && cfgModel !== pending.preFoldModelId) return true
      if (
        data?.turn === postFoldEvent.data.turn
        && data?.step === postFoldEvent.data.step
        && (
          (cfgProvider !== null && observedProvider !== null && cfgProvider !== observedProvider)
          || (cfgModel !== null && observedModelId !== null && cfgModel !== observedModelId)
        )
      ) {
        return true
      }
    } else if (rawEv.type === 'assistant/message' && seqNum < upperBoundSeq) {
      const data = asPlainRecord(rawEv.data)
      const msg = asPlainRecord(data?.message)
      const source = asPlainRecord(msg?.source)
      const stepProvider = typeof source?.provider === 'string' && source.provider.trim().length > 0
        ? source.provider.trim()
        : null
      const stepModel = typeof source?.model === 'string' && source.model.trim().length > 0
        ? source.model.trim()
        : null
      if (stepProvider !== pending.preFoldProvider || stepModel !== pending.preFoldModelId) {
        return true
      }
    }
  }
  return false
}

export function noteTodoUnitSessionEvent(
  retained: TodoUnitFoldRetentionSlice,
  event: SessionEvent,
  reservedTurnInstanceId: string | undefined,
  matchedReservation: boolean,
  session?: Agent['session'] | undefined,
  policy?: TodoUnitFoldPolicy | undefined,
): void {
  if (matchedReservation && reservedTurnInstanceId !== undefined) {
    if (retained.activeTodoUnit?.turnInstanceId === reservedTurnInstanceId) {
      retained.activeTodoUnit.admittedSeq = event.seq
    }
    return
  }
  if (event.type === 'user/message' && event.data.source?.kind === 'user') {
    retained.activeTodoUnit = undefined
  }
  if (event.type === 'step/start') {
    retained.todoUnitStepCount = (retained.todoUnitStepCount ?? 0) + 1
  }
  if (
    event.type === 'assistant/message'
    && event.data.interrupted !== true
    && session !== undefined
    && retained.pendingPostFoldCacheVerifications !== undefined
    && retained.pendingPostFoldCacheVerifications.size > 0
  ) {
    for (const [pendingKey, pending] of [...retained.pendingPostFoldCacheVerifications.entries()]) {
      if (Number(event.seq) <= Number(pending.foldedEventSeq)) continue
      const observedPrefixDigest = session.surface.nodes.length >= pending.anchorPrefixNodeCount
        ? deriveMessagesPrefixDigest(session, pending.anchorPrefixNodeCount)
        : null
      const provider = typeof event.data.message.source.provider === 'string' && event.data.message.source.provider.trim().length > 0
        ? event.data.message.source.provider.trim()
        : null
      const modelId = typeof event.data.message.source.model === 'string' && event.data.message.source.model.trim().length > 0
        ? event.data.message.source.model.trim()
        : null
      const routeChangedAfterFold = hasInterveningRouteSwitch(
        session,
        pending,
        event,
        provider,
        modelId,
      )
      const verification = verifyPostFoldServerCacheUsage(
        pending.outcome,
        event.data.usage as unknown as Record<string, unknown> | undefined,
        {
          expectedAnchorPrefixTokens: pending.expectedAnchorPrefixTokens,
          minAnchorHitRatio: policy?.minAnchorHitRatio,
          attribution: {
            sessionId: session.id,
            anchorSha256: pending.anchorSha256,
            anchorPrefixDigest: pending.anchorPrefixDigest,
            observedPrefixDigest,
            foldedEventSeq: pending.foldedEventSeq,
            requestEventSeq: event.seq,
            turn: event.data.turn,
            step: event.data.step,
            provider,
            modelId,
            preFoldProvider: pending.preFoldProvider,
            preFoldModelId: pending.preFoldModelId,
            preFoldServingEngine: pending.preFoldServingEngine,
            routeChangedAfterFold,
          },
        },
      )
      const telemetryRecord: RecordedPostFoldCacheTelemetry = {
        todoId: pending.todoId,
        turnInstanceId: pending.turnInstanceId,
        contextEpoch: pending.contextEpoch,
        sessionId: session.id,
        anchorSha256: pending.anchorSha256,
        anchorPrefixDigest: pending.anchorPrefixDigest,
        anchorPrefixNodeCount: pending.anchorPrefixNodeCount,
        foldedEventSeq: pending.foldedEventSeq,
        requestEventSeq: event.seq,
        turn: event.data.turn,
        step: event.data.step,
        preFoldProvider: pending.preFoldProvider,
        preFoldModelId: pending.preFoldModelId,
        provider,
        modelId,
        verification,
      }
      retained.pendingPostFoldCacheVerifications.delete(pendingKey)
      retained.postFoldCacheVerifications ??= new Map()
      retained.postFoldCacheVerifications.set(pendingKey, telemetryRecord)
      policy?.onPostFoldCacheVerified?.(telemetryRecord)
    }
  }
  if (event.type === 'turn/end') {
    const active = retained.activeTodoUnit
    if (active !== undefined && active.completedCleanly === undefined) {
      active.endStepIndex = Math.max(active.startStepIndex, retained.todoUnitStepCount ?? active.startStepIndex)
      active.completedCleanly = event.data.reason.kind === 'completed'
    }
  }
}

export interface TodoUnitFoldCoordinatorHost {
  readonly policy: TodoUnitFoldPolicy | undefined
  readonly runObsCommand: TodoUnitObsRunner | undefined
  readonly runner: FileRunner | undefined
  readonly isDisposed: () => boolean
  readonly warn: (message: string) => void
  readonly ensureReady: (signal: AbortSignal, session: Agent['session']) => void
}

async function executeTodoUnitSettled(
  host: TodoUnitFoldCoordinatorHost,
  agent: Agent,
  state: TodoUnitDriverQuiescenceState,
  retained: TodoUnitFoldRetentionSlice,
  policy: TodoUnitFoldPolicy,
  request: TodoUnitFoldRequest,
  foldKey: string | undefined,
): Promise<TodoUnitFoldOutcome> {
  const quiescent = isTodoUnitDriverQuiescent(agent, state)
    && typeof agent.session.header.cwd === 'string'
    && agent.session.header.cwd.length > 0
    && request.quiescentBoundary !== false
  const sessionCwd = agent.session.header.cwd
  const agentModelDefaults = resolveAgentModelDefaults(agent)
  let storedAnchor = retained.todoUnitAnchors?.get(request.todoId)
  let effectiveRequest: TodoUnitFoldRequest = {
    ...request,
    quiescentBoundary: quiescent,
    ...(request.modelId === undefined && agentModelDefaults.modelId !== undefined
      ? { modelId: agentModelDefaults.modelId }
      : {}),
    ...(request.servingEngine === undefined && agentModelDefaults.servingEngine !== undefined
      ? { servingEngine: agentModelDefaults.servingEngine }
      : {}),
    ...(request.thinkingMode === undefined && agentModelDefaults.thinkingMode !== undefined
      ? { thinkingMode: agentModelDefaults.thinkingMode }
      : {}),
  }
  let foldSession = agent.session
  const preflight = preflightTodoUnitFoldForObs(agent.session, policy, effectiveRequest, storedAnchor)
  if (!preflight.ok) {
    return preflight.outcome
  }
  if (
    typeof sessionCwd === 'string'
    && sessionCwd.length > 0
    && host.runObsCommand !== undefined
  ) {
    const safeArgv = validateTodoUnitObsForExecution(request.obsNextCmd)
    if (safeArgv !== null && request.obsNextCmd !== undefined) {
      const prefetchPin = captureTodoUnitPrefetchPin(agent, state, retained, request.todoId, preflight.anchor)
      const obsRes = await host.runObsCommand(safeArgv, sessionCwd)
      const interferenceReason = detectTodoUnitPrefetchInterference(
        host.isDisposed(),
        agent,
        state,
        retained,
        request.todoId,
        request.anchor,
        prefetchPin,
      )
      const obsNextCmd = {
        ...request.obsNextCmd,
        command: safeArgv,
        exitCode: obsRes.exitCode,
        output: obsRes.output,
        timedOut: obsRes.timedOut,
        truncated: obsRes.truncated,
      }
      if (interferenceReason !== null) {
        if (
          interferenceReason === 'user_message_during_prefetch'
          || interferenceReason === 'active_unit_changed_during_prefetch'
          || interferenceReason === 'tail_changed_during_prefetch'
        ) {
          retained.todoUnitAnchors?.delete(request.todoId)
        }
        foldSession = prefetchPin.session
        storedAnchor = prefetchPin.storedAnchor
        effectiveRequest = {
          ...effectiveRequest,
          quiescentBoundary: false,
          nonQuiescentReason: interferenceReason,
          expectedTailSeqs: prefetchPin.tailSeqs,
          obsNextCmd,
        }
      } else {
        effectiveRequest = {
          ...effectiveRequest,
          expectedTailSeqs: prefetchPin.tailSeqs,
          obsNextCmd,
        }
      }
    }
  }
  const outcome = applyTodoUnitFoldAndPrefetch(foldSession, policy, effectiveRequest, storedAnchor)
  if (outcome.operator === 'FoldToReceipt') {
    retained.todoUnitAnchors?.delete(request.todoId)
    const verificationKey = foldKey ?? `${outcome.todoId}:${outcome.turnInstanceId}:${outcome.contextEpoch}`
    if (foldKey !== undefined) {
      retained.todoUnitFolds ??= new Map()
      retained.todoUnitFolds.set(foldKey, outcome)
    }
    if (outcome.foldedEventSeq !== null && preflight.anchor.prefixNodeCount > 0) {
      retained.pendingPostFoldCacheVerifications ??= new Map()
      retained.pendingPostFoldCacheVerifications.set(verificationKey, {
        key: verificationKey,
        todoId: outcome.todoId,
        turnInstanceId: outcome.turnInstanceId,
        contextEpoch: outcome.contextEpoch,
        sessionId: outcome.sessionId ?? foldSession.id,
        anchorSha256: preflight.anchor.anchorSha256,
        anchorPrefixDigest: preflight.anchor.prefixDigest,
        anchorPrefixNodeCount: preflight.anchor.prefixNodeCount,
        expectedAnchorPrefixTokens: outcome.anchorPrefixTokens ?? preflight.anchor.prefixTokens ?? 0,
        foldedEventSeq: outcome.foldedEventSeq,
        preFoldProvider: outcome.preFoldProvider ?? null,
        preFoldModelId: outcome.preFoldModelId ?? null,
        preFoldServingEngine: outcome.preFoldServingEngine ?? null,
        preFoldAssistantEventSeq: outcome.preFoldAssistantEventSeq ?? null,
        outcome,
      })
    }
  }
  return outcome
}

/** Coalesce duplicate or concurrent in-flight settlement fold calls by foldKey. */
export function settleTodoUnitWithCoalescing(
  host: TodoUnitFoldCoordinatorHost,
  agent: Agent,
  state: TodoUnitDriverQuiescenceState,
  retained: TodoUnitFoldRetentionSlice,
  request: TodoUnitFoldRequest,
): Promise<TodoUnitFoldOutcome> {
  const policy = host.policy
  if (policy?.enabled !== true) {
    return Promise.resolve(applyTodoUnitFoldAndPrefetch(agent.session, policy, request))
  }
  const foldKey = request.completionReceipt?.completionReceiptId
    ? `${request.todoId}:${request.turnInstanceId}:${request.completionReceipt.completionReceiptId}:${request.contextEpoch}`
    : undefined
  const cached = foldKey !== undefined ? retained.todoUnitFolds?.get(foldKey) : undefined
  if (cached !== undefined) {
    return Promise.resolve(cached)
  }
  if (foldKey !== undefined) {
    const inFlight = retained.todoUnitFoldsInFlight?.get(foldKey)
    if (inFlight !== undefined) {
      return inFlight
    }
    const inFlightMap = retained.todoUnitFoldsInFlight ??= new Map()
    let resolveExecution!: (outcome: TodoUnitFoldOutcome) => void
    let rejectExecution!: (reason: unknown) => void
    const execution = new Promise<TodoUnitFoldOutcome>((resolve, reject) => {
      resolveExecution = resolve
      rejectExecution = reject
    })
    inFlightMap.set(foldKey, execution)
    void executeTodoUnitSettled(host, agent, state, retained, policy, request, foldKey).then(
      outcome => {
        if (inFlightMap.get(foldKey) === execution) {
          inFlightMap.delete(foldKey)
        }
        resolveExecution(outcome)
      },
      reason => {
        if (inFlightMap.get(foldKey) === execution) {
          inFlightMap.delete(foldKey)
        }
        rejectExecution(reason)
      },
    )
    return execution
  }
  return executeTodoUnitSettled(host, agent, state, retained, policy, request, undefined)
}

export async function foldSettledActiveTodoUnit(params: {
  readonly host: TodoUnitFoldCoordinatorHost
  readonly command: LoopXCommand
  readonly agent: Agent
  readonly state: TodoUnitDriverQuiescenceState
  readonly retained: TodoUnitFoldRetentionSlice
  readonly binding: { readonly goalId: string; readonly agentId: string }
  readonly quota: Record<string, unknown>
  readonly signal: AbortSignal
}): Promise<void> {
  const { host, command, agent, state, retained, binding, quota, signal } = params
  const policy = host.policy
  if (policy?.enabled !== true) return
  const active = retained.activeTodoUnit
  if (
    active === undefined
    || active.goalId !== binding.goalId
    || active.agentId !== binding.agentId
    || active.completedCleanly !== true
    || state.activation.pendingSelection !== undefined
    || state.pauseAfterTurnError
  ) {
    return
  }
  const recovery = asPlainRecord(quota.unsettled_host_turn_recovery)
  if (
    recovery?.schema_version === 'unsettled_host_turn_recovery_v0'
    && recovery.state === 'attention_required'
  ) {
    retained.activeTodoUnit = undefined
    return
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
      cwd: agent.session.header.cwd,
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
      return
    }
    const decoded = decodeQuotaSettlementReadback(
      readback,
      binding.goalId,
      binding.agentId,
      active.turnInstanceId,
      active.todoId,
    )
    if (!decoded.verified) {
      retained.activeTodoUnit = undefined
      return
    }
    const receipt = decoded.completionReceipt
    if (active.anchor === undefined && active.admittedSeq !== undefined) {
      anchorTodoUnitOnSession(agent, retained, policy, {
        todoId: receipt.todoId,
        turnInstanceId: active.turnInstanceId,
        contextEpoch: active.contextEpoch,
        anchorStepIndex: active.startStepIndex,
        anchorSurfaceSeq: active.admittedSeq,
      })
    }
    const nextTodoId = extractTodoIdFromQuotaAndHeartbeat(quota)
    const obsNextCmd = policy.resolveObsNextCmd?.({
      goalId: binding.goalId,
      agentId: binding.agentId,
      settledTodoId: receipt.todoId,
      nextTodoId,
      quota,
    }) ?? policy.obsNextCmd
    const quotaModelCaps = extractModelCapabilitiesFromQuota(quota)
    await settleTodoUnitWithCoalescing(host, agent, state, retained, {
      todoId: receipt.todoId,
      turnInstanceId: active.turnInstanceId,
      contextEpoch: active.contextEpoch,
      nowStepIndex: Math.max(active.startStepIndex, active.endStepIndex),
      completionReceipt: receipt,
      obsNextCmd,
      failureFacts: policy.defaultFailureFacts,
      openObligations: policy.defaultOpenObligations,
      ...(quotaModelCaps !== undefined ? { modelCapabilities: quotaModelCaps } : {}),
      quiescentBoundary: true,
    })
  } catch (error: unknown) {
    if (error instanceof LoopXCliError && error.kind === 'aborted') throw error
    host.warn(`dsh-loopx-driver: todo_unit_fold_kept_raw error=${errorMessageText(error)}`)
  } finally {
    if (retained.activeTodoUnit === active) {
      retained.activeTodoUnit = undefined
    }
  }
}
