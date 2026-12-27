import type { Event, TurnOutcome } from '@botiverse/oar/browser';
import type { TurnHooks, TurnInput, TurnResult } from './types.js';

export function oarImages(input: TurnInput) {
  return input.images.map(image => {
    if (!image.path) throw new Error('An image attachment is missing its local file.');
    return { path: image.path, mediaType: image.mimeType };
  });
}

export type OarPromptResult =
  | { kind: 'rejected'; code: string; reason: string }
  | { kind: 'handled' }
  | { kind: 'ended' | 'interrupted'; outcome: TurnOutcome };

export function oarTurnResult(run: OarPromptResult): TurnResult {
  if (run.kind === 'rejected') {
    if (['runtime_exited', 'disposed', 'session_released'].includes(run.code)) throw new Error(run.reason);
    return { stopReason: 'error', error: run.reason };
  }
  if (run.kind === 'handled') return { stopReason: 'error', error: 'The runtime handled this input without reporting a model turn.' };
  if (run.outcome.kind === 'failed') {
    // A lost process cannot accept another prompt. Retain the resume id when the manager closes it.
    if (run.outcome.failure === 'runtime_exited') throw new Error(run.outcome.reason);
    return { stopReason: 'error', error: run.outcome.reason };
  }
  if (run.outcome.kind === 'aborted') return { stopReason: 'cancelled' };
  if (run.outcome.kind === 'completed') return { stopReason: 'end_turn' };
  throw new Error('OAR returned an unknown turn outcome.');
}

export function assertOarAbortConfirmed(outcome: unknown): void {
  const value = outcome && typeof outcome === 'object' ? outcome as { kind?: unknown; code?: unknown; reason?: unknown } : null;
  if (value?.kind === 'rejected' && value.code === 'no_active_turn') return;
  if (value?.kind !== 'accepted') {
    throw new Error(typeof value?.reason === 'string' && value.reason ? value.reason : 'OAR could not confirm cancellation.');
  }
}

export function isOarEvent(value: unknown): value is Event {
  return Boolean(value && typeof value === 'object' && 'kind' in value && typeof (value as { kind?: unknown }).kind === 'string');
}

export interface OarTurnProjector {
  project(value: unknown): void;
}

export function createOarTurnProjector(hooks: TurnHooks, rootSessionId: string): OarTurnProjector {
  const toolText = new Map<string, string>();
  return {
    project(value: unknown) {
      if (!isOarEvent(value)) return;
      projectOarEvent(value, hooks, rootSessionId, toolText);
    },
  };
}

class CancelledBeforeDispatch extends Error {}

/** Shared active-turn, event-projection, and close/eviction lifecycle for standalone and Core-bridged OAR sessions. */
export class OarSessionDriver {
  private activeTurn?: { phase: 'pending' | 'sent' | 'cancelled' };
  private closing?: Promise<void>;
  private closed = false;
  private readonly closeListeners = new Set<() => void>();

  constructor(
    private readonly rootSessionId: string,
    private readonly isExternallyClosed: () => boolean = () => false,
  ) {}

  get isClosed(): boolean {
    return this.closed || this.isExternallyClosed();
  }

  get isClosing(): boolean {
    return this.closing !== undefined;
  }

  get hasActiveTurn(): boolean {
    return this.activeTurn !== undefined;
  }

  onClosed(listener: () => void): () => void {
    if (this.isClosed) {
      this.notifyClosed();
      try { listener(); } catch { /* listener failure must not break cleanup */ }
      return () => {};
    }
    this.closeListeners.add(listener);
    return () => { this.closeListeners.delete(listener); };
  }

  notifyClosed(): void {
    const listeners = [...this.closeListeners];
    this.closeListeners.clear();
    for (const listener of listeners) {
      try { listener(); } catch { /* listener failure must not break cleanup */ }
    }
  }

  markClosed(): void {
    if (this.closed) return;
    this.closed = true;
    this.notifyClosed();
  }

  cancelBeforeDispatch(): boolean {
    if (!this.activeTurn || this.activeTurn.phase === 'sent') return false;
    this.activeTurn.phase = 'cancelled';
    return true;
  }

  async runTurn(
    input: TurnInput,
    hooks: TurnHooks,
    dispatch: (images: ReturnType<typeof oarImages>, projector: OarTurnProjector, beforeSend: () => void) => Promise<OarPromptResult>,
    opts: { allowWhenExternallyClosed?: boolean } = {},
  ): Promise<TurnResult> {
    const unavailable = opts.allowWhenExternallyClosed
      ? (this.closed || this.closing || this.activeTurn)
      : (this.isClosed || this.closing || this.activeTurn);
    if (unavailable) {
      throw new Error('OAR session is closed, closing, or already has an active turn.');
    }
    const images = oarImages(input);
    const projector = createOarTurnProjector(hooks, this.rootSessionId);
    const turn: NonNullable<typeof this.activeTurn> = { phase: 'pending' };
    this.activeTurn = turn;
    const beforeSend = () => {
      if (turn.phase === 'cancelled' || this.activeTurn !== turn) throw new CancelledBeforeDispatch();
      turn.phase = 'sent';
    };
    try {
      return oarTurnResult(await dispatch(images, projector, beforeSend));
    } catch (error) {
      if (error instanceof CancelledBeforeDispatch) return { stopReason: 'cancelled' };
      throw error;
    } finally {
      this.activeTurn = undefined;
    }
  }

  closeOnce(performClose: () => Promise<void>): Promise<void> {
    this.cancelBeforeDispatch();
    return this.closing ??= (async () => {
      try {
        await performClose();
      } finally {
        this.markClosed();
      }
    })();
  }
}

interface JsonInputBuffer {
  chunks: string[];
  started: boolean;
  closed: boolean;
  invalid: boolean;
  depth: number;
  inString: boolean;
  escaped: boolean;
  parsed?: Record<string, unknown>;
}

interface ProjectorAuxState {
  inputs: Map<string, JsonInputBuffer>;
  activeCompaction: string | null;
}

const projectorStateMap = new WeakMap<Map<string, string>, ProjectorAuxState>();

function auxStateFor(toolText: Map<string, string>): ProjectorAuxState {
  let state = projectorStateMap.get(toolText);
  if (!state) {
    state = { inputs: new Map(), activeCompaction: null };
    projectorStateMap.set(toolText, state);
  }
  return state;
}

function advanceJsonBuffer(buf: JsonInputBuffer, chunk: string): boolean {
  const wasReady = buf.closed && !buf.invalid && buf.depth === 0 && !buf.inString;
  for (let i = 0; i < chunk.length; i += 1) {
    if (buf.invalid) return false;
    const ch = chunk[i]!;
    if (buf.inString) {
      if (buf.escaped) {
        buf.escaped = false;
      } else if (ch === '\\') {
        buf.escaped = true;
      } else if (ch === '"') {
        buf.inString = false;
      }
      continue;
    }
    if (!buf.started) {
      if (ch === ' ' || ch === '\t' || ch === '\r' || ch === '\n') continue;
      if (ch === '{') {
        buf.started = true;
        buf.depth = 1;
      } else {
        buf.invalid = true;
        buf.parsed = undefined;
        return false;
      }
      continue;
    }
    if (buf.closed) {
      if (ch === ' ' || ch === '\t' || ch === '\r' || ch === '\n') continue;
      buf.invalid = true;
      buf.parsed = undefined;
      return false;
    }
    if (ch === '"') {
      buf.inString = true;
    } else if (ch === '{') {
      buf.depth += 1;
    } else if (ch === '}') {
      buf.depth -= 1;
      if (buf.depth === 0) buf.closed = true;
    }
  }
  return !wasReady && buf.closed && !buf.invalid && buf.depth === 0 && !buf.inString;
}

function createJsonInputBuffer(initial: string): JsonInputBuffer {
  const buf: JsonInputBuffer = {
    chunks: initial ? [initial] : [],
    started: false,
    closed: false,
    invalid: false,
    depth: 0,
    inString: false,
    escaped: false,
  };
  if (initial && advanceJsonBuffer(buf, initial)) {
    buf.parsed = toolInput(initial);
    buf.chunks = [];
  } else if (buf.invalid || buf.closed) {
    buf.chunks = [];
  }
  return buf;
}

function toolInput(text: unknown): Record<string, unknown> | undefined {
  if (typeof text !== 'string' || !text) return undefined;
  const trimmed = text.trim();
  if (!trimmed.startsWith('{') || !trimmed.endsWith('}')) return undefined;
  try { const value: unknown = JSON.parse(trimmed); return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : undefined; }
  catch { return undefined; } // Partial native JSON is not a complete tool invocation yet.
}

function isAutomaticTrigger(trigger: unknown): boolean | undefined {
  if (trigger === 'auto' || trigger === 'automatic') return true;
  if (trigger === 'manual') return false;
  return undefined;
}

/** Preserve child identities and only render root text as the assistant's answer. */
export function projectOarEvent(event: Event, hooks: TurnHooks, rootSessionId: string, toolText = new Map<string, string>()): void {
  if (!event || typeof event !== 'object') return;
  const emit = hooks.emit;
  const state = auxStateFor(toolText);
  const agentPath = Array.isArray((event as { agentPath?: unknown }).agentPath) ? event.agentPath : [];
  const isRoot = event.sessionId === rootSessionId && agentPath.length === 0;
  const id = 'callId' in event ? JSON.stringify([event.sessionId, agentPath, event.callId]) : '';
  switch (event.kind) {
    case 'text_delta': if (isRoot && typeof event.text === 'string') emit({ type: 'message.delta', data: { text: event.text } }); break;
    case 'reasoning': if (isRoot && event.content?.kind === 'text' && typeof event.content.text === 'string') emit({ type: 'reasoning.delta', data: { text: event.content.text } }); break;
    case 'tool_call_started': {
      const initial = typeof event.input === 'string' ? event.input : '';
      const buf = createJsonInputBuffer(initial);
      state.inputs.set(id, buf);
      emit({ type: 'tool.start', data: { id, title: event.tool, input: buf.parsed, status: 'in_progress' } });
      break;
    }
    case 'tool_call_input': {
      const raw = typeof event.input === 'string' ? event.input : '';
      const buf = createJsonInputBuffer(raw);
      state.inputs.set(id, buf);
      emit({ type: 'tool.update', data: { id, input: buf.parsed } });
      break;
    }
    case 'tool_call_input_delta': {
      const delta = typeof event.delta === 'string' ? event.delta : '';
      let buf = state.inputs.get(id);
      if (!buf) {
        buf = createJsonInputBuffer('');
        state.inputs.set(id, buf);
      }
      if (delta) {
        buf.chunks.push(delta);
        if (advanceJsonBuffer(buf, delta)) {
          buf.parsed = toolInput(buf.chunks.join(''));
          buf.chunks = [];
        } else if (buf.invalid || buf.closed) {
          buf.chunks = [];
        }
      }
      emit({ type: 'tool.update', data: { id, input: buf.parsed } });
      break;
    }
    case 'tool_call_progress': {
      const snapshot = typeof event.output === 'string' && event.output.length > 0 ? event.output : undefined;
      const output = (snapshot ?? toolText.get('output:' + id) ?? '') + (typeof event.outputDelta === 'string' ? event.outputDelta : '');
      toolText.set('output:' + id, output); emit({ type: 'tool.update', data: { id, output } }); break;
    }
    case 'tool_call_ended':
      state.inputs.delete(id);
      toolText.delete('input:' + id);
      toolText.delete('output:' + id);
      emit({ type: 'tool.end', data: { id, status: event.result === 'failed' ? 'failed' : 'completed', output: Array.isArray(event.content) ? event.content.filter(part => part?.type === 'text').map(part => part.text).join('\n') : undefined } });
      break;
    case 'compaction_started': {
      if (!isRoot) break;
      const compId = typeof event.compactionId === 'string' && event.compactionId
        ? event.compactionId
        : `oar-compaction-${String(event.seq ?? '0')}`;
      state.activeCompaction = compId;
      const automatic = isAutomaticTrigger(event.trigger);
      emit({ type: 'context.compaction', data: { id: compId, status: 'in_progress', ...(automatic !== undefined ? { automatic } : {}) } });
      break;
    }
    case 'compaction_ended': {
      if (!isRoot) break;
      const status = event.outcome === 'aborted' ? 'cancelled' : event.outcome;
      if (status !== 'completed' && status !== 'cancelled' && status !== 'failed') break;
      const compId = typeof event.compactionId === 'string' && event.compactionId
        ? event.compactionId
        : (state.activeCompaction ?? `oar-compaction-${String(event.seq ?? '0')}`);
      if (state.activeCompaction === compId) state.activeCompaction = null;
      const automatic = isAutomaticTrigger(event.trigger);
      emit({ type: 'context.compaction', data: { id: compId, status, ...(automatic !== undefined ? { automatic } : {}) } });
      break;
    }
    case 'usage': if (isRoot && event.usage?.context) emit({ type: 'usage.updated', data: { used: event.usage.context.tokens, size: event.usage.context.contextWindow } }); break;
  }
}
