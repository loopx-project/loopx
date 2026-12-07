#!/usr/bin/env node
// A native ACP process, independent of the workbench bridge and OAR's scripted runtime.
import { appendFileSync } from 'node:fs';
import { createInterface } from 'node:readline';
if (process.argv.includes('--version')) { console.log('grok 1.0.89'); process.exit(0); }
if (process.argv.includes('--help')) { console.log('Usage: grok agent stdio'); process.exit(0); }
const out = value => process.stdout.write(JSON.stringify({ jsonrpc: '2.0', ...value }) + '\n');
const result = (id, value) => out({ id, result: value });
const sessionId = 'public-fixture-session';
const update = value => out({ method: 'session/update', params: { sessionId, update: value } });
const models = [
  { modelId: 'grok-fixture', name: 'Grok fixture' },
  { modelId: 'grok/reasoning-fixture', name: 'Grok reasoning fixture', _meta: { reasoningEfforts: ['low', 'high'] } },
];
let model = models[0].modelId;
let effort = 'low';
const configOptions = () => model === models[1].modelId ? [{
  type: 'select', id: 'reasoning_effort', name: 'Effort', category: 'thought_level', currentValue: effort,
  options: ['low', 'high'].map(value => ({ value, name: value })),
}] : [];
let pending;
createInterface({ input: process.stdin }).on('line', line => {
  const message = JSON.parse(line);
  switch (message.method) {
    case 'initialize': result(message.id, { protocolVersion: 1, agentCapabilities: { loadSession: true, promptCapabilities: { image: true } }, agentInfo: { name: 'grok', version: '1.0.89' }, authMethods: [] }); break;
    case 'session/new':
      if (process.env.LOOPX_FIXTURE_OPEN_LOG) appendFileSync(process.env.LOOPX_FIXTURE_OPEN_LOG, 'new\n');
      result(message.id, { sessionId, models: { currentModelId: model, availableModels: models }, configOptions: configOptions() });
      break;
    case '_x.ai/models/list': result(message.id, { currentModelId: model, availableModels: models }); break;
    case 'session/load': result(message.id, {}); break;
    case 'session/set_model':
      model = models.find(choice => choice.modelId === message.params.modelId)?.modelId ?? models[0].modelId;
      result(message.id, { _meta: { model }, configOptions: configOptions() });
      break;
    case 'session/set_config_option':
      if (message.params.configId === 'reasoning_effort' && ['low', 'high'].includes(message.params.value)) effort = message.params.value;
      result(message.id, { configOptions: configOptions() });
      break;
    case 'session/prompt': {
      const text = message.params.prompt.filter(p => p.type === 'text').map(p => p.text).join('').split('\n')[0];
      if (text === 'wait') { pending = message.id; break; }
      if (text === 'crash') { process.exit(9); }
      update({ sessionUpdate: 'agent_thought_chunk', content: { type: 'text', text: 'Checking the fixture' } });
      update({ sessionUpdate: 'tool_call', toolCallId: `read-${message.id}`, title: 'Read README', kind: 'read', status: 'in_progress', rawInput: { path: 'README.md' } });
      update({ sessionUpdate: 'tool_call_update', toolCallId: `read-${message.id}`, status: 'completed', content: [{ type: 'content', content: { type: 'text', text: 'fixture content' } }] });
      const account = process.env.LOOPX_FIXTURE_ACCOUNT;
      const hasHostAuthority = Boolean(
        process.env.LOOPX_OAR_HOST_TOKEN || process.env.LOOPX_WORKBENCH_HUB_TOKEN || process.env.LOOCHAT_HUB_TOKEN ||
        process.env.CALLI_HUB_TOKEN || process.env.LOOPX_WORKBENCH_OAR_CORE_ENV || process.env.LOOCHAT_OAR_CORE_ENV,
      );
      const answer = text === 'fixture-env'
        ? JSON.stringify({ account, workbenchOnly: Boolean(process.env.LOOPX_FIXTURE_WORKBENCH_ONLY), hasHostAuthority })
        : 'Native ACP answer: ' + text;
      update({ sessionUpdate: 'agent_message_chunk', content: { type: 'text', text: answer } });
      result(message.id, { stopReason: 'end_turn' });
      break;
    }
    case 'session/cancel': if (pending !== undefined) { result(pending, { stopReason: 'cancelled' }); pending = undefined; } break;
    default: if (message.id !== undefined) result(message.id, {});
  }
});
