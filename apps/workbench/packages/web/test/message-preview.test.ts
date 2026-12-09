import assert from 'node:assert/strict';
import test from 'node:test';
import { collapsedMessagePreview } from '../src/loopx/message-preview';

test('saved host prompt previews the selected task and tolerates invalid history', () => {
  const contract = { schema_version: 'loopx_turn_model_context_v0', task_context: { selected_todo: { text: 'Compare the reports' } } };
  const prompt = 'Runtime instructions\n' + JSON.stringify(contract) + '\nValidation guidance';
  assert.equal(collapsedMessagePreview(prompt), 'Compare the reports');
  assert.equal(collapsedMessagePreview(prompt.replace('loopx_turn_model_context_v0', 'other')), prompt.replace('loopx_turn_model_context_v0', 'other'));
  const malformed = '{"loopx_turn_model_context_v0":';
  assert.equal(collapsedMessagePreview(malformed), malformed);
  assert.equal(collapsedMessagePreview('x'.repeat(200)), 'x'.repeat(180) + '…');
});
