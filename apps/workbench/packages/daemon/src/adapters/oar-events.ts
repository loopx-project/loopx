import type { Event, TurnOutcome } from '@botiverse/oar/browser';
import type { TurnHooks, TurnInput, TurnResult } from './types.js';

export function oarImages(input: TurnInput) {
  return input.images.map(image => {
    if (!image.path) throw new Error('An image attachment is missing its local file.');
    return { path: image.path, mediaType: image.mimeType };
  });
}

type PromptResult =
  | { kind: 'rejected'; code: string; reason: string }
  | { kind: 'handled' }
  | { kind: 'ended' | 'interrupted'; outcome: TurnOutcome };

export function oarTurnResult(run: PromptResult): TurnResult {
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

function toolInput(text: string | undefined): Record<string, unknown> | undefined {
  if (!text) return undefined;
  try { const value: unknown = JSON.parse(text); return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : undefined; }
  catch { return undefined; } // Partial native JSON is not a complete tool invocation yet.
}

/** Preserve child identities and only render root text as the assistant's answer. */
export function projectOarEvent(event: Event, hooks: TurnHooks, rootSessionId: string, toolText = new Map<string, string>()): void {
  const emit = hooks.emit;
  const id = 'callId' in event ? JSON.stringify([event.sessionId, event.agentPath, event.callId]) : '';
  switch (event.kind) {
    case 'text_delta': if (event.sessionId === rootSessionId && !event.agentPath.length) emit({ type: 'message.delta', data: { text: event.text } }); break;
    case 'reasoning': if (event.sessionId === rootSessionId && !event.agentPath.length && event.content.kind === 'text') emit({ type: 'reasoning.delta', data: { text: event.content.text } }); break;
    case 'tool_call_started': toolText.set('input:' + id, event.input ?? ''); emit({ type: 'tool.start', data: { id, title: event.tool, input: toolInput(event.input), status: 'in_progress' } }); break;
    case 'tool_call_input': toolText.set('input:' + id, event.input); emit({ type: 'tool.update', data: { id, input: toolInput(event.input) } }); break;
    case 'tool_call_input_delta': {
      const input = (toolText.get('input:' + id) ?? '') + event.delta;
      toolText.set('input:' + id, input); emit({ type: 'tool.update', data: { id, input: toolInput(input) } }); break;
    }
    case 'tool_call_progress': {
      const output = (event.output ?? toolText.get('output:' + id) ?? '') + (event.outputDelta ?? '');
      toolText.set('output:' + id, output); emit({ type: 'tool.update', data: { id, output } }); break;
    }
    case 'tool_call_ended': emit({ type: 'tool.end', data: { id, status: event.result === 'failed' ? 'failed' : 'completed', output: event.content?.filter(part => part.type === 'text').map(part => part.text).join('\n') } }); break;
    case 'usage': if (event.sessionId === rootSessionId && !event.agentPath.length && event.usage.context) emit({ type: 'usage.updated', data: { used: event.usage.context.tokens, size: event.usage.context.contextWindow } }); break;
  }
}
