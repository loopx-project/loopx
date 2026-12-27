import assert from 'node:assert/strict';
import test from 'node:test';
import { createElement } from 'react';
import { act, create } from 'react-test-renderer';
import { setLocale } from '../src/i18n';
import { TurnResultMessage } from '../src/components/ChatMessagePreview';
import { collapsedMessagePreview, parseTurnResult, turnResultSummary } from '../src/loopx/message-preview';

test('saved host prompt previews the selected task and tolerates invalid history', () => {
  const contract = { schema_version: 'loopx_turn_model_context_v0', task_context: { selected_todo: { text: 'Compare the reports' } } };
  const prompt = 'Runtime instructions\n' + JSON.stringify(contract) + '\nValidation guidance';
  assert.equal(collapsedMessagePreview(prompt), 'Compare the reports');
  assert.equal(collapsedMessagePreview(prompt.replace('loopx_turn_model_context_v0', 'other')), prompt.replace('loopx_turn_model_context_v0', 'other'));
  const malformed = '{"loopx_turn_model_context_v0":';
  assert.equal(collapsedMessagePreview(malformed), malformed);
  assert.equal(collapsedMessagePreview('x'.repeat(200)), 'x'.repeat(180) + '…');
});

test('only a complete typed Turn result presents its structured summary', () => {
  const result = {
    schema_version: 'loopx_turn_result_v0',
    result_kind: 'validated_progress',
    summary: '已完成融合胶囊改造并提交 PR #12650。',
    work_evidence: ['融合底部已完成与待办胶囊', '51 条单测全绿', '已完成融合胶囊改造并提交 PR #12650。'],
    next_action: '等待审阅并决定是否合入 #12650。',
  };
  const text = JSON.stringify(result);
  assert.equal(turnResultSummary(text), result.summary);
  const parsed = parseTurnResult(text);
  assert.ok(parsed);
  assert.equal(parsed.knownKind, 'validated_progress');
  assert.deepEqual(parsed.workEvidence, ['融合底部已完成与待办胶囊', '51 条单测全绿']);
  assert.equal(parsed.nextAction, '等待审阅并决定是否合入 #12650。');

  for (const ordinary of [text.slice(0, -1), 'Result: ' + text, JSON.stringify({ summary: 'Checked.' }),
    JSON.stringify({ ...result, schema_version: 'other' }), JSON.stringify({ ...result, result_kind: '' })]) {
    assert.equal(turnResultSummary(ordinary), null);
    assert.equal(parseTurnResult(ordinary), null);
  }
});

function textOf(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOf).join('');
  if (node && typeof node === 'object' && 'children' in node) {
    return textOf((node as { children?: unknown }).children);
  }
  return '';
}

test('TurnResultMessage renders localized status, key evidence, and next action while keeping raw JSON collapsed', () => {
  const payload = JSON.stringify({
    schema_version: 'loopx_turn_result_v0',
    result_kind: 'user_action_required',
    summary: '9 个 PR 均已就绪等待合入。',
    work_evidence: ['已核验 9 个开放 PR 均可合并', '无新增评审评论'],
    next_action: '请先审阅并决定是否合入 #12650 与 #12652。',
  });

  const fallback = createElement('span', null, 'fallback');
  setLocale('zh');
  let renderer!: ReturnType<typeof create>;
  act(() => {
    renderer = create(createElement(TurnResultMessage, { text: payload, children: fallback }));
  });
  const root = renderer.root;
  const status = root.findByProps({ 'data-testid': 'turn-result-status' });
  assert.ok(textOf(status).includes('需要你拍板'));
  const evidence = root.findByProps({ 'data-testid': 'turn-result-evidence' });
  assert.ok(textOf(evidence).includes('关键产出'));
  assert.ok(textOf(evidence).includes('已核验 9 个开放 PR 均可合并'));
  const next = root.findByProps({ 'data-testid': 'turn-result-next' });
  assert.ok(textOf(next).includes('需要你处理'));
  assert.equal(root.findAllByType('pre').length, 0, 'raw JSON stays collapsed until expanded');
  act(() => renderer.unmount());

  try {
    setLocale('en');
    act(() => {
      renderer = create(createElement(TurnResultMessage, { text: payload, children: fallback }));
    });
    assert.ok(textOf(renderer.root.findByProps({ 'data-testid': 'turn-result-status' })).includes('Action needed'));
    assert.ok(textOf(renderer.root.findByProps({ 'data-testid': 'turn-result-next' })).includes('Action required'));
    act(() => renderer.unmount());
  } finally {
    setLocale('zh');
  }
});
