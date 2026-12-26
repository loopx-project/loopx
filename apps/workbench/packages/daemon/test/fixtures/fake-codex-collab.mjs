#!/usr/bin/env node
import { createInterface } from 'node:readline';

const input = createInterface({ input: process.stdin });
const keepAlive = setInterval(() => {}, 60_000);
const output = value => process.stdout.write(JSON.stringify(value) + '\n');
const sessionId = 'synthetic-parent-session-001';
let nextTurn = 0;

function notify(method, params) {
  output({ jsonrpc: '2.0', method, params: { threadId: sessionId, ...params } });
}

function itemFor(scenario, phase) {
  const base = { type: 'collabAgentToolCall', prompt: 'SYNTHETIC_PROMPT_SECRET', senderThreadId: sessionId };
  const status = phase === 'completed' ? 'completed' : 'inProgress';
  switch (scenario) {
    case 'spawn':
      return { ...base, id: 'call_synthetic_spawn_001', tool: 'spawnAgent', status,
        receiverThreadIds: phase === 'completed' ? ['synthetic-child-session-001'] : [],
        agentsStates: phase === 'completed' ? { 'synthetic-child-session-001': { status: 'running' } } : {},
        role: 'Synthetic Worker', agentType: 'synthetic' };
    case 'wrong-sender':
      return { ...base, id: 'call_wrong_sender_001', senderThreadId: 'synthetic-other-session-001', tool: 'spawnAgent', status, receiverThreadIds: ['synthetic-wrong-child-001'] };
    case 'wait-completed':
      return { ...base, id: 'call_synthetic_wait_001', tool: 'wait', status, agentsStates: { 'synthetic-child-session-001': { status: 'completed', message: 'SYNTHETIC_RESULT_SECRET' } } };
    case 'send-input':
      return { ...base, id: 'call_synthetic_followup_001', tool: 'sendInput', status, receiverThreadIds: ['synthetic-child-session-001'], message: 'SYNTHETIC_MESSAGE_SECRET' };
    case 'resume-agent':
      return { ...base, id: 'call_synthetic_resume_001', tool: 'resumeAgent', status, receiverThreadIds: ['synthetic-child-session-001'], prompt: 'SYNTHETIC_RESUME_SECRET' };
    case 'wait-errored':
      return { ...base, id: 'call_synthetic_wait_error_001', tool: 'wait', status, agentsStates: { 'synthetic-child-session-001': { status: 'errored', message: 'SYNTHETIC_ERROR_SECRET' } } };
    case 'close-shutdown':
      return { ...base, id: 'call_synthetic_close_001', tool: 'closeAgent', status, receiverThreadIds: ['synthetic-child-session-001'], agentsStates: { 'synthetic-child-session-001': { status: 'shutdown', message: 'SYNTHETIC_SHUTDOWN_SECRET' } } };
    case 'failed-spawn':
      return { ...base, id: 'call_synthetic_failed_spawn_001', tool: 'spawnAgent', status: phase === 'completed' ? 'failed' : 'inProgress', receiverThreadIds: [], error: phase === 'completed' ? { message: 'SYNTHETIC_FAILURE_SECRET' } : undefined };
    default:
      return null;
  }
}

input.on('line', line => {
  let request;
  try { request = JSON.parse(line); } catch { return; }
  const { id, method, params = {} } = request;
  if (method === 'initialize') { output({ jsonrpc: '2.0', id, result: {} }); return; }
  if (method === 'thread/start') {
    output({ jsonrpc: '2.0', id, result: { thread: { id: sessionId }, model: 'synthetic-model', reasoningEffort: 'medium' } });
    return;
  }
  if (method === 'thread/resume') {
    output({ jsonrpc: '2.0', id, result: { thread: { id: params.threadId }, model: 'synthetic-model', reasoningEffort: 'medium' } });
    return;
  }
  if (method === 'turn/start') {
    const turnId = `synthetic-turn-${++nextTurn}`;
    const text = params.input?.find(item => item?.type === 'text')?.text ?? '';
    const scenario = String(text).replace(/^scenario:/, '');
    const item = itemFor(scenario, 'started');
    output({ jsonrpc: '2.0', id, result: { turn: { id: turnId } } });
    notify('turn/started', { turn: { id: turnId, status: 'inProgress' } });
    if (item) {
      notify('item/started', { turnId, item });
      notify('item/completed', { turnId, item: itemFor(scenario, 'completed') });
    }
    notify('turn/completed', { turn: { id: turnId, status: 'completed' } });
    return;
  }
  if (method === 'thread/turns/list') {
    const turns = params.threadId === 'synthetic-child-session-001'
      ? [{
          id: 'synthetic-child-turn-1',
          items: [
            { type: 'userMessage', content: [{ type: 'text', text: 'Inspect exact PR head and verify test coverage' }] },
            { type: 'reasoning', summary: [{ text: 'Checking changed paths and test assertions.' }] },
            { type: 'agentMessage', text: 'Verified exact head diff and unit test coverage cleanly.' },
          ],
        }]
      : [];
    output({ jsonrpc: '2.0', id, result: { data: turns, nextCursor: null } });
    return;
  }
  if (method === 'thread/close' || method === 'shutdown') {
    output({ jsonrpc: '2.0', id, result: {} });
    return;
  }
  output({ jsonrpc: '2.0', id, result: {} });
});
input.on('close', () => clearInterval(keepAlive));
