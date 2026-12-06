import { randomUUID } from 'node:crypto'
import type { AssistantMessage, ToolResultMessage, UserMessage } from '@deepseek-ai/dsh-llm'
import type { Session, SessionEvent, SessionSeq } from '@deepseek-ai/dsh-session'
import {
  BARE_SHA256_RE,
  DEFAULT_TODO_FOLD_AMORTIZATION_DIVISOR as CORE_DEFAULT_AMORTIZATION_DIVISOR,
  DEFAULT_TODO_FOLD_MAX_OBS_BYTES as CORE_DEFAULT_MAX_OBS_BYTES,
  DEFAULT_TODO_FOLD_MIN_NET_SAVINGS_TOKENS as CORE_DEFAULT_MIN_NET_SAVINGS_TOKENS,
  MAX_TODO_FOLD_FACT_LENGTH as CORE_MAX_FACT_LENGTH,
  MAX_TODO_FOLD_FAILURE_FACTS as CORE_MAX_FAILURE_FACTS,
  MAX_TODO_FOLD_OPEN_OBLIGATIONS as CORE_MAX_OPEN_OBLIGATIONS,
  SEMANTIC_UNIT_ANCHOR_SCHEMA_VERSION,
  SEMANTIC_UNIT_FOLD_SWAP_SCHEMA_VERSION,
  approximateUtf8Tokens,
  evaluateHostHistoryErasureSafety,
  evaluateObsNextCommand,
  evaluateSemanticUnitTokenBudget,
  evaluateSpanFoldPrefixCacheRetention,
  exceedsSemanticUnitFactBudget,
  formatSemanticUnitReceiptText,
  mergeSemanticUnitFactLists,
  resolveSharedModelPrefixStateCapabilities,
  resolveSpanFoldColdAmortizationTokens,
  sha256Hex,
  validateReadOnlyObsCommand,
} from '../../../loopx/control_plane/turn_driver/semantic_unit_fold_core.ts'
import type { FileRunner, LoopXCommand } from './cli.ts'

export const TODO_UNIT_ANCHOR_SCHEMA_VERSION: 'loopx_semantic_unit_anchor_v0' =
  SEMANTIC_UNIT_ANCHOR_SCHEMA_VERSION
export const TODO_UNIT_FOLD_SCHEMA_VERSION: 'loopx_semantic_unit_fold_swap_v0' =
  SEMANTIC_UNIT_FOLD_SWAP_SCHEMA_VERSION
export const DEFAULT_TODO_FOLD_MIN_NET_SAVINGS_TOKENS: number =
  CORE_DEFAULT_MIN_NET_SAVINGS_TOKENS
export const DEFAULT_TODO_FOLD_AMORTIZATION_DIVISOR: number =
  CORE_DEFAULT_AMORTIZATION_DIVISOR
export const DEFAULT_TODO_FOLD_MAX_OBS_BYTES: number = CORE_DEFAULT_MAX_OBS_BYTES
export const MAX_TODO_FOLD_FAILURE_FACTS: number = CORE_MAX_FAILURE_FACTS
export const MAX_TODO_FOLD_OPEN_OBLIGATIONS: number = CORE_MAX_OPEN_OBLIGATIONS
export const MAX_TODO_FOLD_FACT_LENGTH: number = CORE_MAX_FACT_LENGTH

export interface LoopXTodoFoldMessageSource {
  readonly kind: 'loopx-todo-fold'
  readonly schemaVersion: typeof TODO_UNIT_FOLD_SCHEMA_VERSION
  readonly form: 'recall'
  readonly todoId: string
  readonly turnInstanceId: string
  readonly completionReceiptId: string
  readonly completionSha256: string
  readonly contextEpoch: string
  readonly prefixDigest: string
  readonly reclaimedSeqRange: readonly [SessionSeq, SessionSeq]
}

declare module '@deepseek-ai/dsh-llm' {
  interface MessageSourceMap {
    'loopx-todo-fold': LoopXTodoFoldMessageSource
  }
}

export type TodoUnitModelPrefixStateReuseMode =
  | 'token_prefix_kv'
  | 'semantic_anchor_checkpoint'
  | 'append_only_evolving_state'
  | 'explicit_breakpoint_required'

export interface TodoUnitModelCapabilities {
  readonly modelId?: string | undefined
  readonly servingEngine?: string | undefined
  readonly prefixStateReuseMode?: TodoUnitModelPrefixStateReuseMode | undefined
  readonly thinkingMode?: boolean | undefined
  readonly semanticAnchorCheckpoints?: boolean | undefined
  readonly anchorCacheBreakpointPlaced?: boolean | undefined
  readonly intraTurnReasoningKvChain?: boolean | undefined
}

export interface TodoUnitFoldPolicy {
  readonly enabled: boolean
  readonly minNetSavingsTokens?: number | undefined
  readonly coldPrefillAmortizationTokens?: number | undefined
  readonly maxObsOutputBytes?: number | undefined
  readonly rejectOnTruncation?: boolean | undefined
  readonly modelId?: string | undefined
  readonly servingEngine?: string | undefined
  readonly thinkingMode?: boolean | undefined
  readonly modelCapabilities?: TodoUnitModelCapabilities | undefined
  readonly minAnchorHitRatio?: number | undefined
  readonly onPostFoldCacheVerified?: ((record: RecordedPostFoldCacheTelemetry) => void) | undefined
  readonly obsNextCmd?: TodoUnitObsNextCommand | undefined
  readonly resolveObsNextCmd?: ((context: {
    readonly goalId: string
    readonly agentId: string
    readonly settledTodoId: string
    readonly nextTodoId?: string | undefined
    readonly quota: Record<string, unknown>
  }) => TodoUnitObsNextCommand | undefined) | undefined
  readonly defaultFailureFacts?: readonly string[] | undefined
  readonly defaultOpenObligations?: readonly string[] | undefined
}

export interface TodoUnitAnchorInput {
  readonly todoId: string
  readonly turnInstanceId: string
  readonly contextEpoch: string
  readonly anchorStepIndex: number
  readonly anchorSurfaceSeq?: SessionSeq | undefined
}

export interface TodoUnitAnchor {
  readonly schemaVersion: typeof TODO_UNIT_ANCHOR_SCHEMA_VERSION
  readonly todoId: string
  readonly turnInstanceId: string
  readonly contextEpoch: string
  readonly anchorStepIndex: number
  readonly prefixNodeCount: number
  readonly prefixSurfaceSeqs: readonly SessionSeq[]
  readonly anchorSurfaceSeq?: SessionSeq | undefined
  readonly prefixDigest: string
  readonly anchorSha256: string
  readonly sessionId?: string | undefined
  readonly prefixTokens?: number | undefined
}

export interface TodoUnitSourceRef {
  readonly path: string
  readonly sha256: string
}

export interface TodoUnitCompletionReceipt {
  readonly todoId: string
  readonly completionReceiptId: string
  readonly exitCode: number
  readonly sha256: string
  readonly failureFacts: readonly string[]
  readonly openObligations: readonly string[]
  readonly sourceRef: TodoUnitSourceRef
}

export interface TodoUnitObsNextCommand {
  readonly command: string | readonly string[]
  readonly initiator?: string | undefined
  readonly exitCode?: number | null | undefined
  readonly output?: string | undefined
  readonly timedOut?: boolean | undefined
  readonly truncated?: boolean | undefined
  readonly latencyMs?: number | undefined
  readonly rejectOnTruncation?: boolean | undefined
}

export interface TodoUnitFoldRequest {
  readonly todoId: string
  readonly turnInstanceId: string
  readonly contextEpoch: string
  readonly nowStepIndex: number
  readonly anchor?: TodoUnitAnchor | undefined
  readonly completionReceipt?: TodoUnitCompletionReceipt | undefined
  readonly obsNextCmd?: TodoUnitObsNextCommand | undefined
  readonly parentPrefixTokens?: number | undefined
  readonly baselineTokens?: number | undefined
  readonly replacementTokens?: number | undefined
  readonly boundaryKind?: string | undefined
  readonly modelId?: string | undefined
  readonly servingEngine?: string | undefined
  readonly thinkingMode?: boolean | undefined
  readonly modelCapabilities?: TodoUnitModelCapabilities | undefined
  readonly quiescentBoundary?: boolean | undefined
  readonly nonQuiescentReason?: string | undefined
  readonly expectedTailSeqs?: readonly SessionSeq[] | undefined
  readonly failureFacts?: readonly string[] | undefined
  readonly openObligations?: readonly string[] | undefined
  readonly hostId?: string | undefined
  readonly supportedCapabilities?: readonly string[] | undefined
  readonly surfaceOp?: 'replace' | 'append' | undefined
  readonly iterationContext?: 'resume' | 'fresh' | undefined
  readonly sessionAction?: string | undefined
  readonly forcedSessionMode?: 'dynamic' | 'resume_locked' | 'fresh_only' | undefined
}

export interface TodoUnitReceiptMu {
  readonly trustLevel: 'tool'
  readonly todoId: string
  readonly completionReceiptId: string
  readonly sha256: string
  readonly turnInstanceId: string
  readonly contextEpoch: string
  readonly prefixDigest: string
  readonly reclaimRange: readonly [number, number]
  readonly reclaimSeqRange: readonly [SessionSeq, SessionSeq]
  readonly exitCode: number
  readonly failureFacts: readonly string[]
  readonly openObligations: readonly string[]
  readonly sourceRef: TodoUnitSourceRef
}

export interface TodoUnitFoldOutcome {
  readonly schemaVersion: typeof TODO_UNIT_FOLD_SCHEMA_VERSION
  readonly operator: 'FoldToReceipt' | 'KeepRaw'
  readonly status: 'committed' | 'fallback_keep_raw' | 'disabled'
  readonly fallbackReason: string | null
  readonly preservesRawState: boolean
  readonly preservesPrefixKv: boolean
  readonly clientPrefixDigestMatched: boolean
  readonly todoId: string
  readonly turnInstanceId: string
  readonly contextEpoch: string
  readonly prefixDigest: string | null
  readonly reclaimRange: readonly [number, number] | null
  readonly reclaimSeqRange: readonly [SessionSeq, SessionSeq] | null
  readonly foldedEventSeq: SessionSeq | null
  readonly receiptMu: TodoUnitReceiptMu | null
  readonly obsNextCmd: {
    readonly allowed: boolean
    readonly exitCode: number | null
    readonly truncated: boolean
    readonly output: string | null
  } | null
  readonly replacementText: string | null
  readonly preservedFailureFacts: readonly string[]
  readonly preservedOpenObligations: readonly string[]
  readonly baselineTokens: number | null
  readonly replacementTokens: number | null
  readonly coldPrefillAmortizationTokens: number | null
  readonly netSavingsTokens: number | null
  readonly amortizedNetSavingsTokens: number | null
  readonly sessionId?: string | null | undefined
  readonly anchorSha256?: string | null | undefined
  readonly anchorPrefixNodeCount?: number | null | undefined
  readonly anchorPrefixTokens?: number | null | undefined
  readonly coldPrefixRebuilt?: boolean | undefined
  readonly prefixCacheInvalidationReason?: string | null | undefined
  readonly provider?: string | null | undefined
  readonly modelId?: string | null | undefined
  readonly servingEngine?: string | null | undefined
  readonly preFoldProvider?: string | null | undefined
  readonly preFoldModelId?: string | null | undefined
  readonly preFoldServingEngine?: string | null | undefined
  readonly preFoldAssistantEventSeq?: SessionSeq | null | undefined
  readonly prefixStateReuseMode?: TodoUnitModelPrefixStateReuseMode | null | undefined
  readonly anchorCacheBreakpointPlaced?: boolean | undefined
  readonly semanticAnchorCheckpoints?: boolean | undefined
  readonly errorObservation: string | null
}

export type PostFoldCacheTelemetrySourceField =
  | 'cacheReadTokens'
  | 'prompt_cache_hit_tokens'
  | 'prompt_tokens_details.cached_tokens'
  | 'input_tokens_details.cached_tokens'
  | 'cached_tokens'
  | 'cached_input_tokens'
  | 'cache_read_input_tokens'
  | 'cachedContentTokenCount'

export interface PostFoldRequestAttribution {
  readonly sessionId: string
  readonly anchorSha256: string
  readonly anchorPrefixDigest: string
  readonly observedPrefixDigest: string | null
  readonly foldedEventSeq: SessionSeq
  readonly requestEventSeq: SessionSeq
  readonly turn?: number | undefined
  readonly step?: number | undefined
  readonly provider?: string | null | undefined
  readonly modelId?: string | null | undefined
  readonly servingEngine?: string | null | undefined
  readonly preFoldProvider?: string | null | undefined
  readonly preFoldModelId?: string | null | undefined
  readonly preFoldServingEngine?: string | null | undefined
  readonly routeChangedAfterFold?: boolean | undefined
  readonly requestId?: string | null | undefined
}

export interface PostFoldServerCacheVerification {
  readonly status: 'verified_hit' | 'verified_miss' | 'unverified_telemetry' | 'not_applicable'
  readonly clientPrefixDigestMatched: boolean
  readonly requestCacheHitObserved: boolean
  readonly anchorReuseVerified: boolean
  readonly serverCacheHitVerified: boolean
  readonly cachedInputTokens: number | null
  readonly attributedAnchorCachedTokens: number | null
  readonly totalInputTokens: number | null
  readonly expectedAnchorPrefixTokens: number | null
  readonly hitRatio: number | null
  readonly sourceField: PostFoldCacheTelemetrySourceField | null
  readonly attributionReason: string | null
  readonly reason: string
}

export interface VerifyPostFoldServerCacheOptions {
  readonly expectedAnchorPrefixTokens: number
  readonly minAnchorHitRatio?: number | undefined
  readonly attribution?: PostFoldRequestAttribution | undefined
}

export interface RecordedPostFoldCacheTelemetry {
  readonly todoId: string
  readonly turnInstanceId: string
  readonly contextEpoch: string
  readonly sessionId: string
  readonly anchorSha256: string
  readonly anchorPrefixDigest: string
  readonly anchorPrefixNodeCount: number
  readonly foldedEventSeq: SessionSeq
  readonly requestEventSeq: SessionSeq
  readonly turn: number
  readonly step: number
  readonly preFoldProvider: string | null
  readonly preFoldModelId: string | null
  readonly provider: string | null
  readonly modelId: string | null
  readonly verification: PostFoldServerCacheVerification
}

const DEFAULT_CAPABILITIES_BY_HOST: Readonly<Record<string, readonly string[]>> = {
  dsh: ['epoch_reset', 'local_file_pointer_read', 'session_identity_binding'],
  'dsh-loopx-plugin': [
    'epoch_reset',
    'local_file_pointer_read',
    'session_identity_binding',
    'in_tree_span_fold',
  ],
  dsh_loopx_plugin: [
    'epoch_reset',
    'local_file_pointer_read',
    'session_identity_binding',
    'in_tree_span_fold',
  ],
  'codex-cli': [
    'epoch_reset',
    'quiet_turn',
    'managed_thread_resume',
    'local_file_pointer_read',
    'session_identity_binding',
  ],
  'codex-cli-hooks': [
    'epoch_reset',
    'fold_and_prefetch',
    'quiet_turn',
    'compact_hook',
    'local_file_pointer_read',
    'session_identity_binding',
    'delta_lifecycle_hook',
  ],
}

export function deriveMessagesPrefixDigest(
  session: Pick<Session, 'surface' | 'deriveMessages'>,
  prefixCount: number,
): string {
  const nodes = session.surface.nodes.slice(0, prefixCount)
  const messages = session.deriveMessages().slice(0, prefixCount)
  return sha256Hex(JSON.stringify({ nodes, messages }))
}

function toolCallIdsFromAssistantMessage(message: AssistantMessage): string[] {
  const ids: string[] = []
  for (const block of message.content) {
    if (typeof block !== 'object' || block === null) continue
    const candidate = block as { type?: unknown; id?: unknown; callId?: unknown }
    if (candidate.type !== 'tool-call') continue
    const callId = typeof candidate.id === 'string'
      ? candidate.id
      : typeof candidate.callId === 'string'
        ? candidate.callId
        : ''
    if (callId) ids.push(callId)
  }
  return ids
}

export function hasValidDshToolCallPairing(
  session: Pick<Session, 'surface' | 'snapshotEvents' | 'deriveEventMessage'>,
  prefixCount: number,
): boolean {
  const nodes = session.surface.nodes
  if (prefixCount < 0 || prefixCount > nodes.length) return false
  const events = session.snapshotEvents()
  const eventBySeq = new Map<SessionSeq, SessionEvent>()
  for (const ev of events) {
    eventBySeq.set(ev.seq, ev)
  }
  const retainedSet = new Set(nodes.slice(0, prefixCount))
  const shadowedSet = new Set(nodes.slice(prefixCount))

  const callToTurnStep = new Map<string, string>()
  const assistantCallsByGroup = new Map<string, string[]>()
  const resultSeqByCallId = new Map<string, SessionSeq>()

  for (const ev of events) {
    if (ev.type === 'tool/call') {
      const key = `${ev.data.turn}:${ev.data.step}`
      callToTurnStep.set(ev.data.callId, key)
    } else if (ev.type === 'assistant/message') {
      if (!retainedSet.has(ev.seq) && !shadowedSet.has(ev.seq)) continue
      const key = `${ev.data.turn}:${ev.data.step}`
      const msg = session.deriveEventMessage(ev) as AssistantMessage | null
      const blockIds = msg ? toolCallIdsFromAssistantMessage(msg) : []
      if (blockIds.length > 0) {
        assistantCallsByGroup.set(key, blockIds)
        for (const id of blockIds) {
          callToTurnStep.set(id, key)
        }
      }
    } else if (ev.type === 'tool/result') {
      if (!retainedSet.has(ev.seq) && !shadowedSet.has(ev.seq)) continue
      resultSeqByCallId.set(ev.data.message.toolCallId, ev.seq)
    }
  }

  for (const seq of nodes) {
    const ev = eventBySeq.get(seq)
    if (!ev) return false
    const inShadowed = shadowedSet.has(seq)
    if (ev.type === 'assistant/message') {
      const key = `${ev.data.turn}:${ev.data.step}`
      const blockIds = assistantCallsByGroup.get(key) ?? []
      for (const callId of blockIds) {
        const resSeq = resultSeqByCallId.get(callId)
        if (resSeq === undefined) return false
        if (shadowedSet.has(resSeq) !== inShadowed) return false
      }
    } else if (ev.type === 'tool/result') {
      const callId = (ev.data.message as ToolResultMessage).toolCallId
      const groupKey = callToTurnStep.get(callId)
      let matchedAssistantInRetained = false
      let matchedAssistantInShadowed = false
      for (const otherSeq of nodes) {
        const other = eventBySeq.get(otherSeq)
        if (other?.type !== 'assistant/message') continue
        if (`${other.data.turn}:${other.data.step}` === groupKey) {
          if (shadowedSet.has(otherSeq)) matchedAssistantInShadowed = true
          else matchedAssistantInRetained = true
        }
      }
      if (inShadowed && matchedAssistantInRetained) return false
      if (!inShadowed && matchedAssistantInShadowed) return false
      if (!matchedAssistantInRetained && !matchedAssistantInShadowed) return false
    }
  }

  const firstShadowedSeq = nodes[prefixCount] ?? Number.MAX_SAFE_INTEGER
  for (const [callId, groupKey] of callToTurnStep.entries()) {
    const assistantLive = nodes.some(seq => {
      const ev = eventBySeq.get(seq)
      return ev?.type === 'assistant/message' && `${ev.data.turn}:${ev.data.step}` === groupKey
    })
    const suffixCall = events.some(
      ev => ev.type === 'tool/call' && ev.data.callId === callId && ev.seq >= firstShadowedSeq,
    )
    if ((assistantLive || suffixCall) && !resultSeqByCallId.has(callId)) return false
  }
  return true
}

function resolveSessionIdentifier(
  session: { readonly id?: unknown; readonly header?: { readonly id?: unknown } | undefined },
): string | null {
  if (typeof session.id === 'string' && session.id.trim().length > 0) {
    return session.id.trim()
  }
  const headerId = session.header?.id
  if (typeof headerId === 'string' && headerId.trim().length > 0) {
    return headerId.trim()
  }
  return null
}

export function measureSessionPrefixTokens(
  session: Pick<Session, 'deriveMessages'> & {
    readonly snapshotEvents?: (() => readonly SessionEvent[]) | undefined
  },
  prefixNodeCount: number,
  prefixSurfaceSeqs?: readonly SessionSeq[] | undefined,
): number {
  if (prefixNodeCount <= 0) return 0
  const prefixMessages = session.deriveMessages().slice(0, prefixNodeCount)
  const approxTokens = approximateUtf8Tokens(JSON.stringify(prefixMessages))
  if (typeof session.snapshotEvents !== 'function') {
    return approxTokens
  }
  const retainedSet = prefixSurfaceSeqs && prefixSurfaceSeqs.length > 0
    ? new Set<SessionSeq>(prefixSurfaceSeqs)
    : null
  let latestUsageTokens = 0
  for (const ev of session.snapshotEvents()) {
    if (ev.type !== 'assistant/message') continue
    if (retainedSet !== null && !retainedSet.has(ev.seq)) continue
    const usage = ev.data.usage
    if (!usage) continue
    const input = typeof usage.inputTokens === 'number' && Number.isSafeInteger(usage.inputTokens) && usage.inputTokens >= 0
      ? usage.inputTokens
      : 0
    const cacheRead = typeof usage.cacheReadTokens === 'number' && Number.isSafeInteger(usage.cacheReadTokens) && usage.cacheReadTokens >= 0
      ? usage.cacheReadTokens
      : 0
    const cacheWrite = typeof usage.cacheWriteTokens === 'number' && Number.isSafeInteger(usage.cacheWriteTokens) && usage.cacheWriteTokens >= 0
      ? usage.cacheWriteTokens
      : 0
    const output = typeof usage.outputTokens === 'number' && Number.isSafeInteger(usage.outputTokens) && usage.outputTokens >= 0
      ? usage.outputTokens
      : 0
    const sum = input + cacheRead + cacheWrite + output
    if (sum > latestUsageTokens) {
      latestUsageTokens = sum
    }
  }
  return Math.max(approxTokens, latestUsageTokens)
}

function inferSessionModelContext(
  session: Pick<Session, 'snapshotEvents'>,
  maxEventSeq?: SessionSeq | undefined,
): {
  readonly modelId: string | undefined
  readonly provider: string | undefined
  readonly thinkingMode: boolean | undefined
} {
  const events = session.snapshotEvents()
  let modelId: string | undefined
  let provider: string | undefined
  let thinkingMode: boolean | undefined
  const maxSeqNum = maxEventSeq !== undefined ? Number(maxEventSeq) : Number.MAX_SAFE_INTEGER

  for (let idx = events.length - 1; idx >= 0; idx -= 1) {
    const ev = events[idx]
    if (!ev || Number(ev.seq) > maxSeqNum) continue
    const rawEv = ev as { readonly type: string; readonly data?: unknown }
    if (rawEv.type === 'assistant/message') {
      const data = asObj(rawEv.data)
      const msg = asObj(data?.message)
      const source = asObj(msg?.source)
      if (modelId === undefined && typeof source?.model === 'string' && source.model.trim().length > 0) {
        modelId = source.model.trim()
      }
      if (provider === undefined && typeof source?.provider === 'string' && source.provider.trim().length > 0) {
        provider = source.provider.trim()
      }
      if (thinkingMode === undefined && Array.isArray(msg?.content)) {
        if (msg.content.some(block => asObj(block)?.type === 'reasoning')) {
          thinkingMode = true
        }
      }
    } else if (rawEv.type === 'model/selection') {
      const data = asObj(rawEv.data)
      if (modelId === undefined && typeof data?.model === 'string' && data.model.trim().length > 0) {
        modelId = data.model.trim()
      }
      if (provider === undefined && typeof data?.provider === 'string' && data.provider.trim().length > 0) {
        provider = data.provider.trim()
      }
      if (thinkingMode === undefined && typeof data?.reasoningEffort === 'string' && data.reasoningEffort !== 'none') {
        thinkingMode = true
      }
    } else if (rawEv.type === 'request/header') {
      const data = asObj(rawEv.data)
      const header = asObj(data?.header)
      const config = asObj(header?.config)
      if (modelId === undefined && typeof config?.model === 'string' && config.model.trim().length > 0) {
        modelId = config.model.trim()
      }
      if (provider === undefined && typeof config?.provider === 'string' && config.provider.trim().length > 0) {
        provider = config.provider.trim()
      }
      if (thinkingMode === undefined && typeof config?.reasoningEffort === 'string' && config.reasoningEffort !== 'none') {
        thinkingMode = true
      }
    }
    if (modelId !== undefined && provider !== undefined && thinkingMode !== undefined) {
      break
    }
  }
  return { modelId, provider, thinkingMode }
}

function inferExecutedPreFoldModelRoute(
  session: Pick<Session, 'snapshotEvents'>,
  maxEventSeq?: SessionSeq | undefined,
): {
  readonly provider: string | null
  readonly modelId: string | null
  readonly assistantEventSeq: SessionSeq | null
} {
  const events = session.snapshotEvents()
  const maxSeqNum = maxEventSeq !== undefined ? Number(maxEventSeq) : Number.MAX_SAFE_INTEGER
  for (let idx = events.length - 1; idx >= 0; idx -= 1) {
    const ev = events[idx]
    if (!ev || Number(ev.seq) > maxSeqNum) continue
    if (ev.type !== 'assistant/message') continue
    const data = asObj(ev.data)
    if (data?.interrupted === true) continue
    const msg = asObj(data?.message)
    const source = asObj(msg?.source)
    const provider = typeof source?.provider === 'string' && source.provider.trim().length > 0
      ? source.provider.trim()
      : null
    const modelId = typeof source?.model === 'string' && source.model.trim().length > 0
      ? source.model.trim()
      : null
    return {
      provider,
      modelId,
      assistantEventSeq: ev.seq,
    }
  }
  return { provider: null, modelId: null, assistantEventSeq: null }
}

export function recordDshTodoUnitAnchor(
  session: Pick<Session, 'surface' | 'deriveMessages'> & {
    readonly id?: unknown
    readonly header?: { readonly id?: unknown } | undefined
    readonly snapshotEvents?: (() => readonly SessionEvent[]) | undefined
  },
  input: TodoUnitAnchorInput,
): TodoUnitAnchor {
  if (!input.todoId.trim()) throw new Error('todoId must be non-empty')
  if (!input.turnInstanceId.trim()) throw new Error('turnInstanceId must be non-empty')
  if (!input.contextEpoch.trim()) throw new Error('contextEpoch must be non-empty')
  if (!Number.isSafeInteger(input.anchorStepIndex) || input.anchorStepIndex < 0) {
    throw new Error('anchorStepIndex must be a non-negative integer')
  }
  const nodes = session.surface.nodes
  let prefixNodeCount = nodes.length
  if (input.anchorSurfaceSeq !== undefined) {
    const idx = nodes.indexOf(input.anchorSurfaceSeq)
    if (idx < 0) throw new Error('anchorSurfaceSeq not found in current session surface')
    prefixNodeCount = idx
  }
  const prefixSurfaceSeqs = nodes.slice(0, prefixNodeCount)
  const prefixDigest = deriveMessagesPrefixDigest(session, prefixNodeCount)
  const core = {
    schemaVersion: TODO_UNIT_ANCHOR_SCHEMA_VERSION,
    todoId: input.todoId.trim(),
    turnInstanceId: input.turnInstanceId.trim(),
    contextEpoch: input.contextEpoch.trim(),
    anchorStepIndex: input.anchorStepIndex,
    prefixNodeCount,
    prefixSurfaceSeqs,
    ...(input.anchorSurfaceSeq !== undefined ? { anchorSurfaceSeq: input.anchorSurfaceSeq } : {}),
    prefixDigest,
  }
  const anchorSha256 = sha256Hex(JSON.stringify(core))
  const sessionId = resolveSessionIdentifier(session)
  const prefixTokens = measureSessionPrefixTokens(session, prefixNodeCount, prefixSurfaceSeqs)
  return {
    ...core,
    anchorSha256,
    ...(sessionId !== null ? { sessionId } : {}),
    prefixTokens,
  }
}

export type TodoUnitFoldPreflight =
  | {
    readonly ok: true
    readonly policy: TodoUnitFoldPolicy
    readonly anchor: TodoUnitAnchor
    readonly receipt: TodoUnitCompletionReceipt
    readonly livePrefixDigest: string
    readonly shadowedSeqs: readonly SessionSeq[]
    readonly startSeq: SessionSeq
    readonly endSeq: SessionSeq
    readonly preservedFailureFacts: readonly string[]
    readonly preservedOpenObligations: readonly string[]
  }
  | {
    readonly ok: false
    readonly outcome: TodoUnitFoldOutcome
  }

function buildKeepRawOutcome(
  request: TodoUnitFoldRequest,
  status: 'disabled' | 'fallback_keep_raw',
  reason: string,
  preservedFailureFacts: readonly string[],
  preservedOpenObligations: readonly string[],
  baselineTokens: number | null = request.baselineTokens ?? null,
  replacementTokens: number | null = request.replacementTokens ?? null,
  prefixDigest: string | null = null,
  obsMeta: TodoUnitFoldOutcome['obsNextCmd'] = null,
  extra?: {
    readonly coldPrefillAmortizationTokens?: number | null | undefined
    readonly netSavingsTokens?: number | null | undefined
    readonly amortizedNetSavingsTokens?: number | null | undefined
    readonly sessionId?: string | null | undefined
    readonly anchorSha256?: string | null | undefined
    readonly anchorPrefixNodeCount?: number | null | undefined
    readonly anchorPrefixTokens?: number | null | undefined
    readonly coldPrefixRebuilt?: boolean | undefined
    readonly prefixCacheInvalidationReason?: string | null | undefined
    readonly provider?: string | null | undefined
    readonly modelId?: string | null | undefined
    readonly servingEngine?: string | null | undefined
    readonly preFoldProvider?: string | null | undefined
    readonly preFoldModelId?: string | null | undefined
    readonly preFoldServingEngine?: string | null | undefined
    readonly preFoldAssistantEventSeq?: SessionSeq | null | undefined
    readonly prefixStateReuseMode?: TodoUnitModelPrefixStateReuseMode | null | undefined
    readonly anchorCacheBreakpointPlaced?: boolean | undefined
    readonly semanticAnchorCheckpoints?: boolean | undefined
  },
): TodoUnitFoldOutcome {
  return {
    schemaVersion: TODO_UNIT_FOLD_SCHEMA_VERSION,
    operator: 'KeepRaw',
    status,
    fallbackReason: reason,
    preservesRawState: true,
    preservesPrefixKv: true,
    clientPrefixDigestMatched: true,
    todoId: request.todoId,
    turnInstanceId: request.turnInstanceId,
    contextEpoch: request.contextEpoch,
    prefixDigest,
    reclaimRange: null,
    reclaimSeqRange: null,
    foldedEventSeq: null,
    receiptMu: null,
    obsNextCmd: obsMeta,
    replacementText: null,
    preservedFailureFacts,
    preservedOpenObligations,
    baselineTokens,
    replacementTokens,
    coldPrefillAmortizationTokens: extra?.coldPrefillAmortizationTokens ?? null,
    netSavingsTokens: extra?.netSavingsTokens ?? null,
    amortizedNetSavingsTokens: extra?.amortizedNetSavingsTokens ?? null,
    sessionId: extra?.sessionId ?? null,
    anchorSha256: extra?.anchorSha256 ?? null,
    anchorPrefixNodeCount: extra?.anchorPrefixNodeCount ?? null,
    anchorPrefixTokens: extra?.anchorPrefixTokens ?? null,
    coldPrefixRebuilt: extra?.coldPrefixRebuilt ?? false,
    prefixCacheInvalidationReason: extra?.prefixCacheInvalidationReason ?? null,
    provider: extra?.provider ?? null,
    modelId: extra?.modelId ?? null,
    servingEngine: extra?.servingEngine ?? null,
    preFoldProvider: extra?.preFoldProvider ?? null,
    preFoldModelId: extra?.preFoldModelId ?? null,
    preFoldServingEngine: extra?.preFoldServingEngine ?? null,
    preFoldAssistantEventSeq: extra?.preFoldAssistantEventSeq ?? null,
    prefixStateReuseMode: extra?.prefixStateReuseMode ?? null,
    anchorCacheBreakpointPlaced: extra?.anchorCacheBreakpointPlaced,
    semanticAnchorCheckpoints: extra?.semanticAnchorCheckpoints,
    errorObservation: status === 'disabled'
      ? null
      : `Todo-unit fold rolled back atomically to KeepRaw (${reason}).`,
  }
}

export function preflightTodoUnitFoldForObs(
  session: Session,
  policy: TodoUnitFoldPolicy | undefined,
  request: TodoUnitFoldRequest,
  storedAnchor?: TodoUnitAnchor,
): TodoUnitFoldPreflight {
  const receipt = request.completionReceipt
  const preservedFailureFacts = mergeSemanticUnitFactLists(receipt?.failureFacts, request.failureFacts)
  const preservedOpenObligations = mergeSemanticUnitFactLists(receipt?.openObligations, request.openObligations)

  const failPreflight = (
    status: 'disabled' | 'fallback_keep_raw',
    reason: string,
    prefixDigest: string | null = null,
  ): TodoUnitFoldPreflight => ({
    ok: false,
    outcome: buildKeepRawOutcome(
      request,
      status,
      reason,
      preservedFailureFacts,
      preservedOpenObligations,
      undefined,
      undefined,
      prefixDigest,
    ),
  })

  if (policy?.enabled !== true) {
    return failPreflight('disabled', 'disabled')
  }
  const effectiveHostId = request.hostId ?? 'dsh-loopx-plugin'
  const effectiveSurfaceOp =
    request.surfaceOp
    ?? (effectiveHostId === 'dsh-loopx-plugin' || effectiveHostId === 'dsh_loopx_plugin'
      ? 'replace'
      : undefined)
  const erasureSafety = evaluateHostHistoryErasureSafety({
    hostId: effectiveHostId,
    supportedCapabilities: request.supportedCapabilities ?? DEFAULT_CAPABILITIES_BY_HOST[effectiveHostId] ?? [],
    surfaceOp: effectiveSurfaceOp,
    iterationContext: request.iterationContext,
    sessionAction: request.sessionAction,
    forcedSessionMode: request.forcedSessionMode,
  })
  if (!erasureSafety.erasesNativeHistory) {
    return failPreflight('fallback_keep_raw', erasureSafety.fallbackReason ?? 'native_resume_retains_history')
  }
  if (request.quiescentBoundary === false) {
    return failPreflight('fallback_keep_raw', request.nonQuiescentReason ?? 'non_quiescent_boundary')
  }

  const anchor = request.anchor ?? storedAnchor
  if (!anchor) return failPreflight('fallback_keep_raw', 'missing_anchor')
  const expectedAnchorCore = {
    schemaVersion: anchor.schemaVersion,
    todoId: anchor.todoId,
    turnInstanceId: anchor.turnInstanceId,
    contextEpoch: anchor.contextEpoch,
    anchorStepIndex: anchor.anchorStepIndex,
    prefixNodeCount: anchor.prefixNodeCount,
    prefixSurfaceSeqs: anchor.prefixSurfaceSeqs,
    ...(anchor.anchorSurfaceSeq !== undefined ? { anchorSurfaceSeq: anchor.anchorSurfaceSeq } : {}),
    prefixDigest: anchor.prefixDigest,
  }
  if (anchor.anchorSha256 !== sha256Hex(JSON.stringify(expectedAnchorCore))) {
    return failPreflight('fallback_keep_raw', 'anchor_digest_mismatch')
  }
  if (anchor.todoId !== request.todoId) return failPreflight('fallback_keep_raw', 'todo_id_mismatch')
  if (anchor.turnInstanceId !== request.turnInstanceId) return failPreflight('fallback_keep_raw', 'turn_instance_mismatch')
  if (anchor.contextEpoch !== request.contextEpoch) return failPreflight('fallback_keep_raw', 'context_epoch_mismatch')
  if (!Number.isSafeInteger(request.nowStepIndex) || request.nowStepIndex < anchor.anchorStepIndex) {
    return failPreflight('fallback_keep_raw', 'invalid_reclaim_range')
  }

  const nodes = session.surface.nodes
  if (nodes.length <= anchor.prefixNodeCount) {
    return failPreflight('fallback_keep_raw', 'empty_reclaim_suffix')
  }
  const currentPrefixSeqs = nodes.slice(0, anchor.prefixNodeCount)
  if (
    currentPrefixSeqs.length !== anchor.prefixSurfaceSeqs.length
    || currentPrefixSeqs.some((seq, i) => seq !== anchor.prefixSurfaceSeqs[i])
  ) {
    return failPreflight('fallback_keep_raw', 'prefix_kv_not_preserved')
  }
  const livePrefixDigest = deriveMessagesPrefixDigest(session, anchor.prefixNodeCount)
  if (livePrefixDigest !== anchor.prefixDigest) {
    return failPreflight('fallback_keep_raw', 'prefix_digest_mismatch', livePrefixDigest)
  }

  const shadowedSeqs = nodes.slice(anchor.prefixNodeCount)
  if (
    request.expectedTailSeqs !== undefined
    && (
      shadowedSeqs.length !== request.expectedTailSeqs.length
      || shadowedSeqs.some((seq, i) => seq !== request.expectedTailSeqs![i])
    )
  ) {
    return failPreflight('fallback_keep_raw', 'tail_changed_during_prefetch', livePrefixDigest)
  }
  const startSeq = shadowedSeqs[0]
  const endSeq = shadowedSeqs.at(-1)
  if (startSeq === undefined || endSeq === undefined) {
    return failPreflight('fallback_keep_raw', 'empty_reclaim_suffix', livePrefixDigest)
  }
  if (anchor.anchorSurfaceSeq !== undefined && anchor.anchorSurfaceSeq !== startSeq) {
    return failPreflight('fallback_keep_raw', 'invalid_reclaim_range', livePrefixDigest)
  }
  if (anchor.prefixNodeCount === 0) {
    const firstEv = session.snapshotEvents().find(ev => ev.seq === startSeq)
    if (firstEv?.type === 'system/message') {
      return failPreflight('fallback_keep_raw', 'prefix_kv_not_preserved', livePrefixDigest)
    }
  }
  if (!hasValidDshToolCallPairing(session, anchor.prefixNodeCount)) {
    return failPreflight('fallback_keep_raw', 'unpaired_tool_calls', livePrefixDigest)
  }

  if (!receipt) return failPreflight('fallback_keep_raw', 'missing_completion_receipt', livePrefixDigest)
  if (!receipt.todoId.trim() || !receipt.completionReceiptId.trim()) {
    return failPreflight('fallback_keep_raw', 'invalid_completion_receipt', livePrefixDigest)
  }
  if (receipt.todoId.trim() !== request.todoId) {
    return failPreflight('fallback_keep_raw', 'receipt_todo_mismatch', livePrefixDigest)
  }
  if (!BARE_SHA256_RE.test(receipt.sha256)) {
    return failPreflight('fallback_keep_raw', 'invalid_completion_sha256', livePrefixDigest)
  }
  if (!receipt.sourceRef.path.trim() || !BARE_SHA256_RE.test(receipt.sourceRef.sha256)) {
    return failPreflight('fallback_keep_raw', 'missing_source_ref', livePrefixDigest)
  }
  if (!Number.isSafeInteger(receipt.exitCode) || receipt.exitCode !== 0) {
    return failPreflight('fallback_keep_raw', 'command_error', livePrefixDigest)
  }
  if (exceedsSemanticUnitFactBudget(preservedFailureFacts, MAX_TODO_FOLD_FAILURE_FACTS)) {
    return failPreflight('fallback_keep_raw', 'failure_facts_budget_exceeded', livePrefixDigest)
  }
  if (exceedsSemanticUnitFactBudget(preservedOpenObligations, MAX_TODO_FOLD_OPEN_OBLIGATIONS)) {
    return failPreflight('fallback_keep_raw', 'open_obligations_budget_exceeded', livePrefixDigest)
  }

  return {
    ok: true,
    policy,
    anchor,
    receipt,
    livePrefixDigest,
    shadowedSeqs,
    startSeq,
    endSeq,
    preservedFailureFacts,
    preservedOpenObligations,
  }
}

export function applyTodoUnitFoldAndPrefetch(
  session: Session,
  policy: TodoUnitFoldPolicy | undefined,
  request: TodoUnitFoldRequest,
  storedAnchor?: TodoUnitAnchor,
): TodoUnitFoldOutcome {
  const preflight = preflightTodoUnitFoldForObs(session, policy, request, storedAnchor)
  if (!preflight.ok) {
    return preflight.outcome
  }
  const {
    policy: activePolicy,
    anchor,
    receipt,
    livePrefixDigest,
    shadowedSeqs,
    startSeq,
    endSeq,
    preservedFailureFacts,
    preservedOpenObligations,
  } = preflight

  const sessionId = resolveSessionIdentifier(
    session as unknown as { readonly id?: unknown; readonly header?: { readonly id?: unknown } | undefined },
  ) ?? anchor.sessionId ?? null

  const keepRaw = (
    reason: string,
    baselineTokens: number | null = request.baselineTokens ?? null,
    replacementTokens: number | null = request.replacementTokens ?? null,
    obsMeta: TodoUnitFoldOutcome['obsNextCmd'] = null,
    extra?: Parameters<typeof buildKeepRawOutcome>[9],
  ): TodoUnitFoldOutcome => buildKeepRawOutcome(
    request,
    'fallback_keep_raw',
    reason,
    preservedFailureFacts,
    preservedOpenObligations,
    baselineTokens,
    replacementTokens,
    livePrefixDigest,
    obsMeta,
    {
      sessionId,
      anchorSha256: anchor.anchorSha256,
      anchorPrefixNodeCount: anchor.prefixNodeCount,
      ...extra,
    },
  )

  let obsMeta: TodoUnitFoldOutcome['obsNextCmd'] = null
  let obsText: string | null = null
  if (request.obsNextCmd !== undefined) {
    const evalObs = evaluateObsNextCommand(request.obsNextCmd, {
      maxOutputBytes: activePolicy.maxObsOutputBytes ?? DEFAULT_TODO_FOLD_MAX_OBS_BYTES,
      rejectOnTruncation: activePolicy.rejectOnTruncation ?? true,
    })
    if (evalObs !== null) {
      obsMeta = {
        allowed: evalObs.reason === null || !evalObs.reason.startsWith('policy_violation:'),
        exitCode: evalObs.exit_code,
        truncated: evalObs.truncated,
        output: evalObs.ok ? evalObs.output : null,
      }
      if (!evalObs.ok) {
        return keepRaw(evalObs.reason ?? 'command_error', undefined, undefined, obsMeta)
      }
      obsText = evalObs.output.length > 0 ? evalObs.output : null
    }
  }

  const reclaimRange: readonly [number, number] = [anchor.anchorStepIndex, request.nowStepIndex]
  const reclaimSeqRange: readonly [SessionSeq, SessionSeq] = [startSeq, endSeq]
  const receiptMu: TodoUnitReceiptMu = {
    trustLevel: 'tool',
    todoId: request.todoId,
    completionReceiptId: receipt.completionReceiptId.trim(),
    sha256: receipt.sha256,
    turnInstanceId: request.turnInstanceId,
    contextEpoch: request.contextEpoch,
    prefixDigest: livePrefixDigest,
    reclaimRange,
    reclaimSeqRange,
    exitCode: receipt.exitCode,
    failureFacts: preservedFailureFacts,
    openObligations: preservedOpenObligations,
    sourceRef: receipt.sourceRef,
  }
  const replacementText = formatSemanticUnitReceiptText({
    todoId: receiptMu.todoId,
    completionReceiptId: receiptMu.completionReceiptId,
    sha256: receiptMu.sha256,
    turnInstanceId: receiptMu.turnInstanceId,
    contextEpoch: receiptMu.contextEpoch,
    prefixDigest: receiptMu.prefixDigest,
    reclaimRange,
    exitCode: receiptMu.exitCode,
    sourceRefPath: receiptMu.sourceRef.path,
    sourceRefSha256: receiptMu.sourceRef.sha256,
    failureFacts: receiptMu.failureFacts,
    openObligations: receiptMu.openObligations,
    obsOutput: obsText,
  })

  const suffixDerivedMessages = session.deriveMessages().slice(anchor.prefixNodeCount)
  const baselineTokens = request.baselineTokens ?? approximateUtf8Tokens(JSON.stringify(suffixDerivedMessages))
  const replacementTokens = request.replacementTokens ?? approximateUtf8Tokens(replacementText)
  const parentPrefixTokens =
    request.parentPrefixTokens
    ?? anchor.prefixTokens
    ?? measureSessionPrefixTokens(session, anchor.prefixNodeCount, anchor.prefixSurfaceSeqs)

  const inferredModel = inferSessionModelContext(session, endSeq)
  const executedPreFoldRoute = inferExecutedPreFoldModelRoute(session, endSeq)
  const reqCaps = request.modelCapabilities
  const polCaps = activePolicy.modelCapabilities
  const resolvedModelId =
    reqCaps?.modelId
    ?? request.modelId
    ?? polCaps?.modelId
    ?? activePolicy.modelId
    ?? inferredModel.modelId
    ?? null
  const resolvedServingEngine =
    reqCaps?.servingEngine
    ?? request.servingEngine
    ?? polCaps?.servingEngine
    ?? activePolicy.servingEngine
    ?? (inferredModel.provider?.toLowerCase() === 'freetoken' ? 'freetoken' : null)
  const resolvedThinkingMode =
    reqCaps?.thinkingMode
    ?? request.thinkingMode
    ?? polCaps?.thinkingMode
    ?? activePolicy.thinkingMode
    ?? inferredModel.thinkingMode
    ?? false
  const resolvedPrefixProfile = resolveSharedModelPrefixStateCapabilities({
    modelId: resolvedModelId,
    servingEngine: resolvedServingEngine,
    prefixStateReuseMode: reqCaps?.prefixStateReuseMode ?? polCaps?.prefixStateReuseMode ?? null,
    thinkingMode: resolvedThinkingMode,
    semanticAnchorCheckpoints:
      reqCaps?.semanticAnchorCheckpoints ?? polCaps?.semanticAnchorCheckpoints ?? null,
    anchorCacheBreakpointPlaced:
      reqCaps?.anchorCacheBreakpointPlaced ?? polCaps?.anchorCacheBreakpointPlaced ?? null,
    intraTurnReasoningKvChain:
      reqCaps?.intraTurnReasoningKvChain ?? polCaps?.intraTurnReasoningKvChain ?? null,
  })
  const preFoldProvider = executedPreFoldRoute.provider
  const preFoldModelId = executedPreFoldRoute.modelId
  const preFoldServingEngine =
    preFoldProvider !== null && preFoldModelId !== null
      ? preFoldProvider.toLowerCase() === 'freetoken'
        ? 'freetoken'
        : preFoldModelId === resolvedPrefixProfile.model_id
          ? resolvedPrefixProfile.serving_engine
          : null
      : null
  const stagedRouteSwitched =
    (preFoldModelId !== null && resolvedPrefixProfile.model_id !== null && preFoldModelId !== resolvedPrefixProfile.model_id)
    || (preFoldProvider !== null && inferredModel.provider !== undefined && preFoldProvider !== inferredModel.provider)
  const boundaryKind =
    request.boundaryKind
    ?? (request.quiescentBoundary === false ? 'active_hypothesis' : 'todo_settled')
  const cacheRetention = evaluateSpanFoldPrefixCacheRetention(resolvedPrefixProfile, boundaryKind)
  const effectiveColdAmortizationTokens = resolveSpanFoldColdAmortizationTokens({
    coldPrefixRebuilt: cacheRetention.coldPrefixRebuilt,
    parentPrefixTokens,
    replacementTokens,
    configuredColdPrefillAmortizationTokens: activePolicy.coldPrefillAmortizationTokens,
    defaultForWarmPrefix: 'replacement_amortized',
  })

  const tokenGate = evaluateSemanticUnitTokenBudget({
    baselineTokens,
    replacementTokens,
    minNetSavingsTokens: activePolicy.minNetSavingsTokens ?? DEFAULT_TODO_FOLD_MIN_NET_SAVINGS_TOKENS,
    coldPrefillAmortizationTokens: effectiveColdAmortizationTokens,
  })
  if (!tokenGate.passed) {
    return keepRaw(
      tokenGate.fallback_reason ?? 'negative_net_savings',
      baselineTokens,
      replacementTokens,
      obsMeta,
      {
        coldPrefillAmortizationTokens: tokenGate.cold_prefill_amortization_tokens,
        netSavingsTokens: null,
        amortizedNetSavingsTokens: null,
        anchorPrefixTokens: parentPrefixTokens,
        coldPrefixRebuilt: false,
        prefixCacheInvalidationReason: cacheRetention.invalidationReason,
        provider: inferredModel.provider ?? null,
        modelId: resolvedPrefixProfile.model_id,
        servingEngine: resolvedPrefixProfile.serving_engine,
        preFoldProvider,
        preFoldModelId,
        preFoldServingEngine,
        preFoldAssistantEventSeq: executedPreFoldRoute.assistantEventSeq,
        prefixStateReuseMode: resolvedPrefixProfile.prefix_state_reuse_mode,
        anchorCacheBreakpointPlaced: resolvedPrefixProfile.anchor_cache_breakpoint_placed,
        semanticAnchorCheckpoints: resolvedPrefixProfile.semantic_anchor_checkpoints,
      },
    )
  }

  const foldMessage: UserMessage = {
    id: randomUUID() as UserMessage['id'],
    role: 'user',
    content: [{ type: 'text', text: replacementText }],
    source: {
      kind: 'loopx-todo-fold',
      schemaVersion: TODO_UNIT_FOLD_SCHEMA_VERSION,
      form: 'recall',
      todoId: receiptMu.todoId,
      turnInstanceId: receiptMu.turnInstanceId,
      completionReceiptId: receiptMu.completionReceiptId,
      completionSha256: receiptMu.sha256,
      contextEpoch: receiptMu.contextEpoch,
      prefixDigest: livePrefixDigest,
      reclaimedSeqRange: reclaimSeqRange,
    },
  }

  let committedEvent: SessionEvent<'user/message'>
  try {
    committedEvent = session.append('user/message', foldMessage, {
      surfaceOp: { op: 'replace', startSeq, endSeq },
      sourceEventSeqs: [...shadowedSeqs],
    })
  } catch {
    return keepRaw('surface_replace_rejected', baselineTokens, replacementTokens, obsMeta)
  }

  const postPrefixDigest = deriveMessagesPrefixDigest(session, anchor.prefixNodeCount)
  const prefixPreserved = postPrefixDigest === anchor.prefixDigest
  return {
    schemaVersion: TODO_UNIT_FOLD_SCHEMA_VERSION,
    operator: 'FoldToReceipt',
    status: 'committed',
    fallbackReason: null,
    preservesRawState: false,
    preservesPrefixKv: prefixPreserved && !cacheRetention.coldPrefixRebuilt && !stagedRouteSwitched,
    clientPrefixDigestMatched: prefixPreserved,
    todoId: request.todoId,
    turnInstanceId: request.turnInstanceId,
    contextEpoch: request.contextEpoch,
    prefixDigest: postPrefixDigest,
    reclaimRange,
    reclaimSeqRange,
    foldedEventSeq: committedEvent.seq,
    receiptMu,
    obsNextCmd: obsMeta,
    replacementText,
    preservedFailureFacts,
    preservedOpenObligations,
    baselineTokens,
    replacementTokens,
    coldPrefillAmortizationTokens: tokenGate.cold_prefill_amortization_tokens,
    netSavingsTokens: tokenGate.net_savings_tokens,
    amortizedNetSavingsTokens: tokenGate.amortized_net_savings_tokens,
    sessionId,
    anchorSha256: anchor.anchorSha256,
    anchorPrefixNodeCount: anchor.prefixNodeCount,
    anchorPrefixTokens: parentPrefixTokens,
    coldPrefixRebuilt: cacheRetention.coldPrefixRebuilt,
    prefixCacheInvalidationReason: cacheRetention.invalidationReason,
    provider: inferredModel.provider ?? null,
    modelId: resolvedPrefixProfile.model_id,
    servingEngine: resolvedPrefixProfile.serving_engine,
    preFoldProvider,
    preFoldModelId,
    preFoldServingEngine,
    preFoldAssistantEventSeq: executedPreFoldRoute.assistantEventSeq,
    prefixStateReuseMode: resolvedPrefixProfile.prefix_state_reuse_mode,
    anchorCacheBreakpointPlaced: resolvedPrefixProfile.anchor_cache_breakpoint_placed,
    semanticAnchorCheckpoints: resolvedPrefixProfile.semantic_anchor_checkpoints,
    errorObservation: null,
  }
}

export type TodoUnitObsRunner = (
  command: readonly string[],
  cwd: string,
) => Promise<{
  readonly exitCode: number | null
  readonly output: string
  readonly timedOut?: boolean | undefined
  readonly truncated?: boolean | undefined
}>

export function validateTodoUnitObsForExecution(
  obs: TodoUnitObsNextCommand | undefined,
): readonly string[] | null {
  if (!obs) return null
  if (obs.output !== undefined && obs.exitCode !== undefined) return null
  const safety = validateReadOnlyObsCommand(obs.command, obs.initiator ?? 'turn_driver')
  return safety.allowed ? safety.argv : null
}

function asObj(value: unknown): Record<string, unknown> | undefined {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : undefined
}

function nonNegativeSafeInt(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null
}

function cleanNonEmptyString(value: unknown): string | null {
  return typeof value === 'string' && value.trim().length > 0 ? value.trim() : null
}

function normalizeServingEngineForRoute(
  engine: string | null | undefined,
  provider: string,
): string | null {
  const cleaned = cleanNonEmptyString(engine)
  if (cleaned !== null) return cleaned.toLowerCase()
  return provider.toLowerCase() === 'freetoken' ? 'freetoken' : null
}

export function verifyPostFoldServerCacheUsage(
  outcome: Pick<
    TodoUnitFoldOutcome,
    'operator' | 'status' | 'preservesPrefixKv' | 'clientPrefixDigestMatched'
  > & {
    readonly prefixDigest?: string | null | undefined
    readonly sessionId?: string | null | undefined
    readonly anchorSha256?: string | null | undefined
    readonly foldedEventSeq?: SessionSeq | null | undefined
    readonly coldPrefixRebuilt?: boolean | undefined
    readonly provider?: string | null | undefined
    readonly modelId?: string | null | undefined
    readonly servingEngine?: string | null | undefined
    readonly preFoldProvider?: string | null | undefined
    readonly preFoldModelId?: string | null | undefined
    readonly preFoldServingEngine?: string | null | undefined
    readonly prefixStateReuseMode?: TodoUnitModelPrefixStateReuseMode | null | undefined
    readonly anchorCacheBreakpointPlaced?: boolean | undefined
    readonly semanticAnchorCheckpoints?: boolean | undefined
  },
  usage: Record<string, unknown> | null | undefined,
  options: VerifyPostFoldServerCacheOptions,
): PostFoldServerCacheVerification {
  const clientMatched = outcome.clientPrefixDigestMatched ?? outcome.preservesPrefixKv
  const expectedPrefix = nonNegativeSafeInt(options.expectedAnchorPrefixTokens)
  const minHitRatio = options.minAnchorHitRatio ?? 0.8

  const buildUnverified = (
    reason: string,
    attributionReason: string | null = null,
    cachedTokens: number | null = null,
    totalInput: number | null = null,
    sourceField: PostFoldCacheTelemetrySourceField | null = null,
    hitRatio: number | null = null,
  ): PostFoldServerCacheVerification => ({
    status: 'unverified_telemetry',
    clientPrefixDigestMatched: clientMatched,
    requestCacheHitObserved: cachedTokens !== null && cachedTokens > 0,
    anchorReuseVerified: false,
    serverCacheHitVerified: false,
    cachedInputTokens: cachedTokens,
    attributedAnchorCachedTokens: null,
    totalInputTokens: totalInput,
    expectedAnchorPrefixTokens: expectedPrefix,
    hitRatio,
    sourceField,
    attributionReason,
    reason,
  })

  if (
    expectedPrefix === null
    || typeof minHitRatio !== 'number'
    || !Number.isFinite(minHitRatio)
    || minHitRatio <= 0
    || minHitRatio > 1
  ) {
    return buildUnverified('invalid_verification_options')
  }
  if (outcome.operator !== 'FoldToReceipt' || outcome.status !== 'committed' || expectedPrefix === 0) {
    return {
      status: 'not_applicable',
      clientPrefixDigestMatched: clientMatched,
      requestCacheHitObserved: false,
      anchorReuseVerified: false,
      serverCacheHitVerified: false,
      cachedInputTokens: null,
      attributedAnchorCachedTokens: null,
      totalInputTokens: null,
      expectedAnchorPrefixTokens: expectedPrefix,
      hitRatio: null,
      sourceField: null,
      attributionReason: null,
      reason: expectedPrefix === 0 ? 'empty_anchor_prefix' : 'fold_not_committed',
    }
  }
  const usageObj = asObj(usage)
  if (!usageObj) {
    return buildUnverified('missing_usage_telemetry')
  }

  const promptDetails = asObj(usageObj.prompt_tokens_details)
  const inputDetails = asObj(usageObj.input_tokens_details)
  let cachedTokens: number | null = null
  let sourceField: PostFoldCacheTelemetrySourceField | null = null

  const dshCacheRead = nonNegativeSafeInt(usageObj.cacheReadTokens)
  const dsHit = nonNegativeSafeInt(usageObj.prompt_cache_hit_tokens)
  const promptDetailCached = nonNegativeSafeInt(promptDetails?.cached_tokens)
  const inputDetailCached = nonNegativeSafeInt(inputDetails?.cached_tokens)
  const directCached = nonNegativeSafeInt(usageObj.cached_tokens)
  const codexCached = nonNegativeSafeInt(usageObj.cached_input_tokens)
  const anthropicCached = nonNegativeSafeInt(usageObj.cache_read_input_tokens)
  const geminiCached = nonNegativeSafeInt(usageObj.cachedContentTokenCount)

  if (dshCacheRead !== null) {
    cachedTokens = dshCacheRead
    sourceField = 'cacheReadTokens'
  } else if (dsHit !== null) {
    cachedTokens = dsHit
    sourceField = 'prompt_cache_hit_tokens'
  } else if (promptDetailCached !== null) {
    cachedTokens = promptDetailCached
    sourceField = 'prompt_tokens_details.cached_tokens'
  } else if (inputDetailCached !== null) {
    cachedTokens = inputDetailCached
    sourceField = 'input_tokens_details.cached_tokens'
  } else if (directCached !== null) {
    cachedTokens = directCached
    sourceField = 'cached_tokens'
  } else if (codexCached !== null) {
    cachedTokens = codexCached
    sourceField = 'cached_input_tokens'
  } else if (anthropicCached !== null) {
    cachedTokens = anthropicCached
    sourceField = 'cache_read_input_tokens'
  } else if (geminiCached !== null) {
    cachedTokens = geminiCached
    sourceField = 'cachedContentTokenCount'
  } else if (nonNegativeSafeInt(usageObj.inputTokens) !== null) {
    // DSH TokenUsage with inputTokens present and cacheReadTokens omitted reports 0 cache-read tokens.
    cachedTokens = 0
    sourceField = 'cacheReadTokens'
  }

  let totalInput: number | null =
    nonNegativeSafeInt(usageObj.prompt_tokens)
    ?? nonNegativeSafeInt(usageObj.input_tokens)
    ?? nonNegativeSafeInt(usageObj.promptTokenCount)

  if (sourceField === 'cacheReadTokens') {
    const uncachedDsh = nonNegativeSafeInt(usageObj.inputTokens)
    const cacheWriteDsh = nonNegativeSafeInt(usageObj.cacheWriteTokens) ?? 0
    if (uncachedDsh !== null && cachedTokens !== null) {
      totalInput = uncachedDsh + cacheWriteDsh + cachedTokens
    }
  } else if (sourceField === 'cache_read_input_tokens' && anthropicCached !== null) {
    const uncachedInput = nonNegativeSafeInt(usageObj.input_tokens)
    const cacheCreation = nonNegativeSafeInt(usageObj.cache_creation_input_tokens) ?? 0
    if (uncachedInput !== null) {
      totalInput = uncachedInput + cacheCreation + anthropicCached
    }
  } else if (sourceField === 'prompt_cache_hit_tokens' && dsHit !== null && totalInput === null) {
    const dsMiss = nonNegativeSafeInt(usageObj.prompt_cache_miss_tokens)
    if (dsMiss !== null) {
      totalInput = dsHit + dsMiss
    }
  }

  if (cachedTokens === null || totalInput === null || totalInput <= 0 || cachedTokens > totalInput) {
    return buildUnverified(
      cachedTokens !== null && totalInput !== null && cachedTokens > totalInput
        ? 'cached_tokens_exceed_total_input'
        : 'incomplete_cache_breakdown',
      null,
      cachedTokens,
      totalInput,
      sourceField,
    )
  }

  const hitRatio = cachedTokens / expectedPrefix
  if (!clientMatched) {
    return buildUnverified(
      'client_prefix_digest_mismatch',
      'client_prefix_digest_mismatch',
      cachedTokens,
      totalInput,
      sourceField,
      hitRatio,
    )
  }

  const attr = options.attribution
  if (!attr) {
    return buildUnverified(
      'missing_post_fold_request_attribution',
      'missing_post_fold_request_attribution',
      cachedTokens,
      totalInput,
      sourceField,
      hitRatio,
    )
  }
  const attrSessionId = typeof attr.sessionId === 'string' ? attr.sessionId.trim() : ''
  if (
    !attrSessionId
    || (typeof outcome.sessionId === 'string' && outcome.sessionId.length > 0 && attrSessionId !== outcome.sessionId)
  ) {
    return buildUnverified(
      'session_mismatch',
      'session_mismatch',
      cachedTokens,
      totalInput,
      sourceField,
      hitRatio,
    )
  }
  const attrAnchorSha = typeof attr.anchorSha256 === 'string' ? attr.anchorSha256.trim() : ''
  if (
    !attrAnchorSha
    || (typeof outcome.anchorSha256 === 'string' && outcome.anchorSha256.length > 0 && attrAnchorSha !== outcome.anchorSha256)
  ) {
    return buildUnverified(
      'anchor_identity_mismatch',
      'anchor_identity_mismatch',
      cachedTokens,
      totalInput,
      sourceField,
      hitRatio,
    )
  }
  const attrPrefixDigest = typeof attr.anchorPrefixDigest === 'string' ? attr.anchorPrefixDigest.trim() : ''
  if (
    !attrPrefixDigest
    || (typeof outcome.prefixDigest === 'string' && outcome.prefixDigest.length > 0 && attrPrefixDigest !== outcome.prefixDigest)
  ) {
    return buildUnverified(
      'anchor_digest_mismatch',
      'anchor_digest_mismatch',
      cachedTokens,
      totalInput,
      sourceField,
      hitRatio,
    )
  }
  if (typeof attr.observedPrefixDigest !== 'string' || attr.observedPrefixDigest !== attrPrefixDigest) {
    return buildUnverified(
      'observed_prefix_digest_mismatch',
      'observed_prefix_digest_mismatch',
      cachedTokens,
      totalInput,
      sourceField,
      hitRatio,
    )
  }
  const foldedSeqNum = Number(attr.foldedEventSeq)
  const reqSeqNum = Number(attr.requestEventSeq)
  if (
    !Number.isSafeInteger(foldedSeqNum)
    || !Number.isSafeInteger(reqSeqNum)
    || (
      outcome.foldedEventSeq !== undefined
      && outcome.foldedEventSeq !== null
      && foldedSeqNum !== Number(outcome.foldedEventSeq)
    )
  ) {
    return buildUnverified(
      'folded_event_seq_mismatch',
      'folded_event_seq_mismatch',
      cachedTokens,
      totalInput,
      sourceField,
      hitRatio,
    )
  }
  if (reqSeqNum <= foldedSeqNum) {
    return buildUnverified(
      'request_not_after_fold',
      'request_not_after_fold',
      cachedTokens,
      totalInput,
      sourceField,
      hitRatio,
    )
  }

  const expectedProvider = cleanNonEmptyString(
    attr.preFoldProvider ?? outcome.preFoldProvider ?? outcome.provider,
  )
  const expectedModelId = cleanNonEmptyString(
    attr.preFoldModelId ?? outcome.preFoldModelId ?? outcome.modelId,
  )
  const observedProvider = cleanNonEmptyString(attr.provider)
  const observedModelId = cleanNonEmptyString(attr.modelId)
  if (!expectedProvider || !expectedModelId || !observedProvider || !observedModelId) {
    return buildUnverified(
      'missing_model_route_binding',
      'missing_model_route_binding',
      cachedTokens,
      totalInput,
      sourceField,
      hitRatio,
    )
  }

  const expectedEngine = normalizeServingEngineForRoute(
    attr.preFoldServingEngine ?? outcome.preFoldServingEngine ?? outcome.servingEngine,
    expectedProvider,
  )
  const observedEngine = attr.servingEngine !== undefined
    ? normalizeServingEngineForRoute(attr.servingEngine, observedProvider)
    : expectedProvider === observedProvider && expectedModelId === observedModelId
      ? expectedEngine
      : normalizeServingEngineForRoute(undefined, observedProvider)

  if (
    attr.routeChangedAfterFold === true
    || expectedProvider !== observedProvider
    || expectedModelId !== observedModelId
    || expectedEngine !== observedEngine
  ) {
    return buildUnverified(
      'model_route_changed_after_fold',
      'model_route_changed_after_fold',
      cachedTokens,
      totalInput,
      sourceField,
      hitRatio,
    )
  }

  const postFoldProfile = resolveSharedModelPrefixStateCapabilities({
    modelId: observedModelId,
    servingEngine: observedEngine,
    prefixStateReuseMode:
      outcome.modelId === undefined || outcome.modelId === null || outcome.modelId === observedModelId
        ? (outcome.prefixStateReuseMode ?? null)
        : null,
    semanticAnchorCheckpoints: outcome.semanticAnchorCheckpoints ?? null,
    anchorCacheBreakpointPlaced: outcome.anchorCacheBreakpointPlaced ?? null,
  })
  const postFoldRetention = evaluateSpanFoldPrefixCacheRetention(postFoldProfile, 'todo_settled')
  if (outcome.coldPrefixRebuilt === true || postFoldRetention.coldPrefixRebuilt) {
    return buildUnverified(
      'model_prefix_state_not_reusable_across_fold',
      'model_prefix_state_not_reusable_across_fold',
      cachedTokens,
      totalInput,
      sourceField,
      hitRatio,
    )
  }

  const threshold = Math.ceil(expectedPrefix * minHitRatio)
  if (totalInput < threshold) {
    return buildUnverified(
      'request_smaller_than_expected_anchor',
      'request_smaller_than_expected_anchor',
      cachedTokens,
      totalInput,
      sourceField,
      hitRatio,
    )
  }

  const verifiedHit = cachedTokens >= threshold
  return {
    status: verifiedHit ? 'verified_hit' : 'verified_miss',
    clientPrefixDigestMatched: clientMatched,
    requestCacheHitObserved: cachedTokens > 0,
    anchorReuseVerified: verifiedHit,
    serverCacheHitVerified: verifiedHit,
    cachedInputTokens: cachedTokens,
    attributedAnchorCachedTokens: verifiedHit ? Math.min(cachedTokens, expectedPrefix) : 0,
    totalInputTokens: totalInput,
    expectedAnchorPrefixTokens: expectedPrefix,
    hitRatio,
    sourceField,
    attributionReason: 'post_fold_anchor_request_bound',
    reason: verifiedHit
      ? 'server_prefix_cache_hit_verified'
      : 'client_prefix_intact_but_server_cache_missed',
  }
}

export function extractModelCapabilitiesFromQuota(
  quota: Record<string, unknown>,
): TodoUnitModelCapabilities | undefined {
  const rawCaps = asObj(quota.model_capabilities)
  const modelId = typeof rawCaps?.model_id === 'string' && rawCaps.model_id.trim().length > 0
    ? rawCaps.model_id.trim()
    : typeof quota.model_id === 'string' && quota.model_id.trim().length > 0
      ? quota.model_id.trim()
      : undefined
  const servingEngine = typeof rawCaps?.serving_engine === 'string' && rawCaps.serving_engine.trim().length > 0
    ? rawCaps.serving_engine.trim()
    : typeof quota.serving_engine === 'string' && quota.serving_engine.trim().length > 0
      ? quota.serving_engine.trim()
      : undefined
  const rawMode = typeof rawCaps?.prefix_state_reuse_mode === 'string'
    ? rawCaps.prefix_state_reuse_mode.trim()
    : ''
  const prefixStateReuseMode: TodoUnitModelPrefixStateReuseMode | undefined = (
    rawMode === 'token_prefix_kv'
    || rawMode === 'semantic_anchor_checkpoint'
    || rawMode === 'append_only_evolving_state'
    || rawMode === 'explicit_breakpoint_required'
  )
    ? rawMode
    : undefined
  const thinkingMode = typeof rawCaps?.thinking_mode === 'boolean'
    ? rawCaps.thinking_mode
    : typeof quota.thinking_mode === 'boolean'
      ? quota.thinking_mode
      : undefined
  const semanticAnchorCheckpoints = typeof rawCaps?.semantic_anchor_checkpoints === 'boolean'
    ? rawCaps.semantic_anchor_checkpoints
    : undefined
  const anchorCacheBreakpointPlaced = typeof rawCaps?.anchor_cache_breakpoint_placed === 'boolean'
    ? rawCaps.anchor_cache_breakpoint_placed
    : undefined
  const intraTurnReasoningKvChain = typeof rawCaps?.intra_turn_reasoning_kv_chain === 'boolean'
    ? rawCaps.intra_turn_reasoning_kv_chain
    : undefined
  if (
    modelId === undefined
    && servingEngine === undefined
    && prefixStateReuseMode === undefined
    && thinkingMode === undefined
    && semanticAnchorCheckpoints === undefined
    && anchorCacheBreakpointPlaced === undefined
    && intraTurnReasoningKvChain === undefined
  ) {
    return undefined
  }
  return {
    modelId,
    servingEngine,
    prefixStateReuseMode,
    thinkingMode,
    semanticAnchorCheckpoints,
    anchorCacheBreakpointPlaced,
    intraTurnReasoningKvChain,
  }
}

export function extractTodoIdFromQuotaAndHeartbeat(
  quota: Record<string, unknown>,
  heartbeat?: Record<string, unknown>,
): string | undefined {
  const receiptIdentity = asObj(asObj(quota.heartbeat_receipt)?.settlement_identity)
  const candidates = [
    receiptIdentity?.todo_id,
    asObj(quota.selected_todo)?.todo_id,
    asObj(heartbeat?.selected_todo)?.todo_id,
    heartbeat?.todo_id,
  ]
  for (const candidate of candidates) {
    if (typeof candidate === 'string' && candidate.trim().length > 0) {
      return candidate.trim()
    }
  }
  return undefined
}

export type DecodedQuotaSettlement =
  | { readonly verified: true; readonly completionReceipt: TodoUnitCompletionReceipt }
  | { readonly verified: false; readonly reason: string }

export function decodeQuotaSettlementReadback(
  payload: Record<string, unknown>,
  expectedGoalId: string,
  expectedAgentId: string,
  expectedTurnInstanceId: string,
  expectedTodoId?: string,
): DecodedQuotaSettlement {
  if (
    payload.schema_version !== 'quota_receipt_readback_v0'
    || payload.ok !== true
    || payload.goal_id !== expectedGoalId
    || payload.agent_id !== expectedAgentId
    || payload.turn_instance_id !== expectedTurnInstanceId
  ) {
    return { verified: false, reason: 'invalid_settlement_identity' }
  }
  if (payload.settlement_verified !== true) {
    return {
      verified: false,
      reason: typeof payload.settlement_conflict_reason === 'string'
        ? payload.settlement_conflict_reason
        : 'unsettled_turn',
    }
  }
  const raw = asObj(payload.completion_receipt)
  const rawSource = asObj(raw?.source_ref)
  const todoId = typeof raw?.todo_id === 'string' ? raw.todo_id.trim() : ''
  const receiptId = typeof raw?.completion_receipt_id === 'string' ? raw.completion_receipt_id.trim() : ''
  const sha256 = typeof raw?.sha256 === 'string' ? raw.sha256 : ''
  const sourcePath = typeof rawSource?.path === 'string' ? rawSource.path.trim() : ''
  const sourceSha = typeof rawSource?.sha256 === 'string' ? rawSource.sha256 : ''
  if (
    !todoId
    || (expectedTodoId !== undefined && expectedTodoId !== todoId)
    || !receiptId
    || raw?.exit_code !== 0
    || !BARE_SHA256_RE.test(sha256)
    || !sourcePath
    || !BARE_SHA256_RE.test(sourceSha)
  ) {
    return { verified: false, reason: 'invalid_completion_receipt' }
  }
  return {
    verified: true,
    completionReceipt: {
      todoId,
      completionReceiptId: receiptId,
      exitCode: 0,
      sha256,
      failureFacts: mergeSemanticUnitFactLists(Array.isArray(raw?.failure_facts) ? raw.failure_facts : undefined),
      openObligations: mergeSemanticUnitFactLists(Array.isArray(raw?.open_obligations) ? raw.open_obligations : undefined),
      sourceRef: { path: sourcePath, sha256: sourceSha },
    },
  }
}

export function createDefaultDshObsRunner(runner: FileRunner): TodoUnitObsRunner {
  return async (argv, cwd) => {
    const file = argv[0]
    if (!file) {
      return { exitCode: 127, output: '' }
    }
    try {
      const res = await runner(file, argv.slice(1), {
        cwd,
        timeoutMs: 5_000,
        maxOutputBytes: DEFAULT_TODO_FOLD_MAX_OBS_BYTES,
      })
      return {
        exitCode: res.exitCode,
        output: res.stdout,
        timedOut: false,
        truncated: Buffer.byteLength(res.stdout, 'utf8') > DEFAULT_TODO_FOLD_MAX_OBS_BYTES,
      }
    } catch {
      return { exitCode: null, output: '', timedOut: true }
    }
  }
}

export type { FileRunner, LoopXCommand }
