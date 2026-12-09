import assert from 'node:assert/strict';
import test from 'node:test';
import { collapsedMessagePreview, turnResultSummary } from '../src/loopx/message-preview';

test('saved host prompt previews the selected task and tolerates invalid history', () => {
  const contract = { schema_version: 'loopx_turn_model_context_v0', task_context: { selected_todo: { text: 'Compare the reports' } } };
  const prompt = 'Runtime instructions\n' + JSON.stringify(contract) + '\nValidation guidance';
  assert.equal(collapsedMessagePreview(prompt), 'Compare the reports');
  assert.equal(collapsedMessagePreview(prompt.replace('loopx_turn_model_context_v0', 'other')), prompt.replace('loopx_turn_model_context_v0', 'other'));
  const malformed = '{"loopx_turn_model_context_v0":';
  assert.equal(collapsedMessagePreview(malformed), malformed);
  assert.equal(collapsedMessagePreview('x'.repeat(200)), 'x'.repeat(180) + '…');
});

test('only a complete typed Turn result presents its summary', () => {
  const result = { schema_version: 'loopx_turn_result_v0', result_kind: 'validated_progress', summary: 'Checked.', evidence: ['kept'] };
  const text = JSON.stringify(result);
  assert.equal(turnResultSummary(text), 'Checked.');
  for (const ordinary of [text.slice(0, -1), 'Result: ' + text, JSON.stringify({summary: 'Checked.'}),
    JSON.stringify({...result, schema_version: 'other'}), JSON.stringify({...result, result_kind: ''})]) {
    assert.equal(turnResultSummary(ordinary), null);
  }
});
