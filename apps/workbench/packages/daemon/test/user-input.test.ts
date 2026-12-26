import { test } from 'node:test';
import assert from 'node:assert/strict';
import { UserInputs } from '../src/user-input.js';
import type { UserQuestion } from '../src/adapters/types.js';
import { formQuestions } from '../src/adapters/questions.js';

const pick: UserQuestion = { id: 'pick', question: 'Pick', required: true, freeText: true,
  customFieldId: 'pick_custom', options: [{ value: 'a', label: 'A' }, { value: 'b', label: 'B' }] };

test('changing the pending question invalidates idle supervision even at the same count', async () => {
  const inputs = new UserInputs(() => {});
  const first = inputs.request('one', 'turn', { title: 'Pick', questions: [pick] });
  const before = inputs.pendingRevision;
  inputs.cancel('one');
  await first;
  const second = inputs.request('two', 'turn', { title: 'Pick', questions: [pick] });
  assert.notEqual(inputs.pendingRevision, before);
  const waiting = inputs.pendingRevision;
  const id = inputs.listPending()[0].inputId;
  assert.throws(() => inputs.answer(id, { answers: {} }), /所有问题/);
  assert.equal(inputs.pendingRevision, waiting);
  inputs.answer(id, { answers: { pick: ['a'] } });
  await second;
  assert.notEqual(inputs.pendingRevision, waiting);
});

for (const values of [
  { pick: ['a'] }, { pick_custom: ['自己的答案'] }, { pick: ['a'], pick_custom: ['说明'] },
  { pick: ['旧客户端自定义'] },
]) {
  test(`input accepts main or companion answers: ${JSON.stringify(values)}`, async () => {
    const inputs = new UserInputs(() => {});
    const promise = inputs.request('thread', 'turn', { title: 'Pick', questions: [pick] });
    const id = inputs.listPending()[0].inputId;
    assert.equal(inputs.answer(id, { answers: values }), true);
    const answer = await promise;
    assert.ok('answers' in answer);
    for (const [key, expected] of Object.entries(values)) assert.deepEqual(answer.answers[key], expected);
    assert.equal(inputs.waiting('thread'), false);
  });
}

test('input validates companion format and limits before requiredness without retiring the request', async () => {
  const inputs = new UserInputs(() => {});
  const promise = inputs.request('thread', 'turn', { title: 'Pick', questions: [pick] });
  const id = inputs.listPending()[0].inputId;
  assert.throws(() => inputs.answer(id, { answers: {} }), /所有问题/);
  assert.throws(() => inputs.answer(id, { answers: { pick_custom: [' '] } }), /格式/);
  assert.throws(() => inputs.answer(id, { answers: { pick_custom: 'text' } }), /格式/);
  assert.throws(() => inputs.answer(id, { answers: { pick_custom: [3] } }), /格式/);
  assert.throws(() => inputs.answer(id, { answers: { pick_custom: ['x'.repeat(8001)] } }), /格式/);
  assert.throws(() => inputs.answer(id, { answers: { pick: ['a'], pick_custom: ['x', 'y'] } }), /一个/);
  assert.throws(() => inputs.answer(id, { answers: { pick: ['a', 'b'] } }), /一个/);
  assert.throws(() => inputs.answer(id, { answers: { other_custom: ['text'] } }), /不存在/);
  assert.equal(inputs.waiting('thread'), true);
  inputs.answer(id, { cancelled: true });
  assert.deepEqual(await promise, { cancelled: true });
});

test('multi-select keeps mixed legacy answers and accepts one custom string', async () => {
  const inputs = new UserInputs(() => {});
  const promise = inputs.request('thread', 'turn', { title: 'Pick', questions: [{ ...pick, multiple: true }] });
  const id = inputs.listPending()[0].inputId;
  assert.throws(() => inputs.answer(id, { answers: { pick: Array(31).fill('a') } }), /格式/);
  inputs.answer(id, { answers: { pick: ['a', 'custom', 'b', 'a'], pick_custom: ['detail'] } });
  const answer = await promise;
  assert.ok('answers' in answer);
  assert.deepEqual(answer.answers.pick, ['a', 'custom', 'b']);
  assert.deepEqual(answer.answers.pick_custom, ['detail']);
});

test('schema boolean and independent custom fields retain separate validation', async () => {
  const inputs = new UserInputs(() => {});
  const questions = formQuestions({ type: 'object', required: ['flag'], properties: {
    flag: { type: 'boolean' }, flag_custom: { type: 'string' },
  } }, 'Flag')!;
  const promise = inputs.request('thread', 'turn', { title: 'Flag', questions });
  const id = inputs.listPending()[0].inputId;
  assert.throws(() => inputs.answer(id, { answers: { flag_custom: ['notes'] } }), /所有问题/);
  assert.throws(() => inputs.answer(id, { answers: { flag: ['invented'] } }), /选项/);
  inputs.answer(id, { answers: { flag: ['true'], flag_custom: ['notes'] } });
  const answer = await promise;
  assert.ok('answers' in answer);
  assert.deepEqual(answer.answers.flag, ['true']);
  assert.deepEqual(answer.answers.flag_custom, ['notes']);
});

test('optional companions can be empty and ordinary enum fields still reject invented answers', async () => {
  const inputs = new UserInputs(() => {});
  const promise = inputs.request('thread', 'turn', { title: 'Pick', questions: [
    { ...pick, required: false }, { id: 'strict', question: 'Strict', options: pick.options },
  ] });
  const id = inputs.listPending()[0].inputId;
  assert.throws(() => inputs.answer(id, { answers: { strict: ['invented'] } }), /选项/);
  inputs.answer(id, { answers: { strict: ['a'] } });
  const answer = await promise;
  assert.ok('answers' in answer);
  assert.deepEqual(answer.answers.pick, []);
  assert.deepEqual(answer.answers.strict, ['a']);
});
