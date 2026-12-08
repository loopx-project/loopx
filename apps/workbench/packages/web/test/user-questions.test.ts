import assert from 'node:assert/strict';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import type { Api, UserQuestion, UserInputAnswer, StewardInlineCard } from '../src/api';
import type { Item } from '../src/timeline';
import { normalizeUserQuestions } from '../src/user-questions';

Object.assign(globalThis, { React, IS_REACT_ACT_ENVIRONMENT: true });
registerHooks({ load(url, context, next) {
  return url.endsWith('.svg') ? { format: 'module', source: 'export default "icon.svg"', shortCircuit: true } : next(url, context);
} });
const { ActionSheet } = await import('../src/components/ActionSheet');
const { StewardInlineCards } = await import('../src/components/StewardInlineCards');
const { ThreadView } = await import('../src/components/ThreadView');

const choice = (id = 'question_0', multiple = false): UserQuestion => ({
  id, header: '范围', question: '优先支持哪一端？', options: [{ value: 'desktop', label: '桌面' }, { value: 'mobile', label: '手机' }], multiple, required: false,
});
const companion = (id = 'question_0_custom'): UserQuestion => ({
  id, header: 'Other', question: 'Type your own answer...', options: [], freeText: true, required: false,
});
const merged = (multiple = false): UserQuestion => ({ ...choice('question_0', multiple), freeText: true, customFieldId: 'question_0_custom' });
const item = (questions: UserQuestion[], answer: UserInputAnswer | null = null): Extract<Item, { kind: 'input' }> => ({
  kind: 'input', key: 'input', inputId: 'input-1', turnId: 'turn-1', title: '请选范围', questions, answer,
});
const text = (value: unknown): string => typeof value === 'string' || typeof value === 'number' ? String(value)
  : Array.isArray(value) ? value.map(text).join('')
  : value && typeof value === 'object' && 'children' in value ? text(value.children) : '';

function sheet(questions: UserQuestion[], onAnswer: (id: string, answer: UserInputAnswer) => void | Promise<void>) {
  let tree!: ReactTestRenderer;
  act(() => { tree = create(React.createElement(ActionSheet, {
    target: { kind: 'question', item: item(questions) }, index: 1, total: 1, roots: [], onAnswer,
    onDecide: () => {}, onRejectPlan: () => {}, onSkipPlan: () => {},
  })); });
  return tree;
}

function typeAnswer(tree: ReactTestRenderer, value: string) {
  act(() => tree.root.findByType('input').props.onChange({ target: { value } }));
}
async function sendTyped(tree: ReactTestRenderer) {
  await act(async () => tree.root.findByType('input').props.onKeyDown({ key: 'Enter', nativeEvent: { isComposing: false }, preventDefault() {} }));
}

test('normalization merges only optional adjacent plain-text companions and never mutates history', () => {
  const questions = [choice(), companion(), choice('question_1'), companion('question_1_custom')];
  const original = structuredClone(questions);
  const result = normalizeUserQuestions(questions);
  assert.equal(result.length, 2);
  assert.deepEqual(result.map(q => q.customFieldId), ['question_0_custom', 'question_1_custom']);
  assert.ok(result.every(q => q.freeText));
  assert.deepEqual(questions, original);
  const modern = merged();
  assert.equal(normalizeUserQuestions([modern])[0], modern);
  for (const other of [companion('unrelated'), { ...companion(), required: true }, { ...companion(), freeText: false }, { ...companion(), options: [{ value: 'x', label: 'x' }] }]) {
    assert.deepEqual(normalizeUserQuestions([choice(), other]), [choice(), other]);
  }
  assert.equal(normalizeUserQuestions([{ ...choice(), options: [] }, companion()]).length, 2);
  assert.equal(normalizeUserQuestions([choice(), companion('unrelated'), companion()]).length, 3);
});

test('pending legacy required fields stay separate while historical display still merges', () => {
  const legacy = [{ ...choice(), required: true }, companion()];
  assert.equal(normalizeUserQuestions(legacy).length, 1);
  assert.deepEqual(normalizeUserQuestions(legacy, true), legacy);
  const modern = [{ ...choice(), schemaType: 'boolean' as const }, companion()];
  assert.deepEqual(normalizeUserQuestions(modern), modern);
});

test('optional single-choice questions can advance unanswered without cancelling the form', async () => {
  const answers: UserInputAnswer[] = [];
  const tree = sheet([merged(), { ...merged(), id: 'question_1', customFieldId: 'question_1_custom' }], (_id, answer) => { answers.push(answer); });
  act(() => tree.root.findByProps({ className: 'primary' }).props.onClick());
  assert.equal(text(tree.root.findByProps({ className: 'sheet-count' }).children), '2/2');
  await act(async () => tree.root.findAllByType('button').find(b => b.props.role === 'radio')!.props.onClick());
  assert.deepEqual(answers, [{ answers: { question_1: ['desktop'] } }]);
  act(() => tree.unmount());
});

test('typing after returning to a previously picked single-choice question replaces the pick', async () => {
  const answers: UserInputAnswer[] = [];
  const tree = sheet([merged(), { ...merged(), id: 'question_1', customFieldId: 'question_1_custom' }], (_id, answer) => { answers.push(answer); });
  act(() => tree.root.findAllByType('button').find(b => b.props.role === 'radio')!.props.onClick());
  act(() => tree.root.findByProps({ className: 'icon-btn sheet-back' }).props.onClick());
  typeAnswer(tree, '平板');
  await sendTyped(tree);
  await act(async () => tree.root.findAllByType('button').find(b => b.props.role === 'radio')!.props.onClick());
  assert.deepEqual(answers, [{ answers: { question_0_custom: ['平板'], question_1: ['desktop'] } }]);
  act(() => tree.unmount());
});

test('two ACP questions occupy 1/2 then 2/2 with one click per choice, on old and new events', async () => {
  for (const questions of [
    [choice(), companion(), choice('question_1'), companion('question_1_custom')],
    [merged(), { ...merged(), id: 'question_1', customFieldId: 'question_1_custom' }],
  ]) {
    const answers: UserInputAnswer[] = [];
    const tree = sheet(questions, (_id, answer) => { answers.push(answer); });
    assert.equal(text(tree.root.findByProps({ className: 'sheet-count' }).children), '1/2');
    assert.doesNotMatch(text(tree.toJSON()), /Other|Type your/);
    act(() => tree.root.findAllByProps({ role: 'radio' }).filter(n => n.type === 'button')[0].props.onClick());
    assert.equal(text(tree.root.findByProps({ className: 'sheet-count' }).children), '2/2');
    assert.equal(answers.length, 0);
    await act(async () => tree.root.findAllByProps({ role: 'radio' }).filter(n => n.type === 'button')[1].props.onClick());
    assert.deepEqual(answers, [{ answers: { question_0: ['desktop'], question_1: ['mobile'] } }]);
    act(() => tree.unmount());
  }
});

test('typed ACP answers use companion keys; native free text keeps its original key', async () => {
  for (const q of [merged(), { ...choice(), freeText: true }]) {
    const answers: UserInputAnswer[] = [];
    const tree = sheet([q], (_id, answer) => { answers.push(answer); });
    typeAnswer(tree, '  定制回答  ');
    await sendTyped(tree);
    assert.deepEqual(answers, [{ answers: { [q.customFieldId ?? q.id]: ['定制回答'] } }]);
    act(() => tree.unmount());
  }
});

test('multi-select sends both enum values and companion note without mixing them', async () => {
  const answers: UserInputAnswer[] = [];
  const tree = sheet([merged(true)], (_id, answer) => { answers.push(answer); });
  act(() => tree.root.findAllByProps({ role: 'checkbox' }).filter(n => n.type === 'button')[0].props.onClick());
  act(() => tree.root.findAllByProps({ role: 'checkbox' }).filter(n => n.type === 'button')[1].props.onClick());
  typeAnswer(tree, '兼容平板');
  await sendTyped(tree);
  assert.deepEqual(answers, [{ answers: { question_0: ['desktop', 'mobile'], question_0_custom: ['兼容平板'] } }]);
  act(() => tree.unmount());
});

test('back navigation retains typed answers and selecting replaces the previous custom answer', async () => {
  const answers: UserInputAnswer[] = [];
  const tree = sheet([merged(), { ...merged(), id: 'question_1', customFieldId: 'question_1_custom' }], (_id, answer) => { answers.push(answer); });
  typeAnswer(tree, '平板');
  await sendTyped(tree);
  act(() => tree.root.findByProps({ className: 'icon-btn sheet-back' }).props.onClick());
  assert.equal(tree.root.findByType('input').props.value, '平板');
  act(() => tree.root.findAllByProps({ role: 'radio' }).filter(n => n.type === 'button')[0].props.onClick());
  await act(async () => tree.root.findAllByProps({ role: 'radio' }).filter(n => n.type === 'button')[1].props.onClick());
  assert.deepEqual(answers, [{ answers: { question_0: ['desktop'], question_1: ['mobile'] } }]);
  act(() => tree.unmount());
});

test('failed submissions retain the single card and can be retried without losing text', async () => {
  let calls = 0;
  const tree = sheet([merged()], () => { if (++calls === 1) throw new Error('retry answer'); });
  typeAnswer(tree, '平板');
  await sendTyped(tree);
  assert.equal(text(tree.root.findByProps({ role: 'alert' }).children), 'retry answer');
  assert.equal(tree.root.findByType('input').props.value, '平板');
  await sendTyped(tree);
  assert.equal(calls, 2);
  act(() => tree.unmount());
});

test('Steward offers inline single-question choices and routes old/new custom answers correctly', async () => {
  for (const questions of [[choice(), companion()], [merged()]]) {
    const answers: UserInputAnswer[] = [];
    const card = { id: 'card-1', kind: 'thread_input', inputId: 'input-1', threadId: 'thread-1', threadTitle: '测试对话', title: '请选范围', questions } as StewardInlineCard;
    let tree!: ReactTestRenderer;
    act(() => { tree = create(React.createElement(StewardInlineCards, { cards: [card], api: { answerInput: async (_id: string, answer: UserInputAnswer) => { answers.push(answer); } } as Api, onChanged() {} })); });
    assert.doesNotMatch(text(tree.toJSON()), /Other|Type your/);
    const button = tree.root.findAllByType('button').find(b => text(b.children) === '桌面');
    assert.ok(button);
    await act(async () => button.props.onClick());
    assert.deepEqual(answers.pop(), { answers: { question_0: ['desktop'] } });
    act(() => tree.root.findByProps({ 'data-reply-toggle': 'true' }).props.onClick());
    act(() => tree.root.findByType('input').props.onChange({ target: { value: '平板' } }));
    await act(async () => tree.root.findByType('form').props.onSubmit({ preventDefault() {} }));
    assert.deepEqual(answers.pop(), { answers: { question_0_custom: ['平板'] } });
    act(() => tree.unmount());
  }
});

test('answered historical traces combine picks and notes under the original question', () => {
  let tree!: ReactTestRenderer;
  act(() => { tree = create(React.createElement(ThreadView, {
    items: [item([choice(), companion()], { answers: { question_0: ['desktop'], question_0_custom: ['兼容平板'] } })],
    roots: [], loadImage: async () => new Blob(), loadFile: async () => new Blob(), onOpenFile: async () => {}, onPreview() {},
  })); });
  const trace = tree.root.findByProps({ className: 'trace-line-text' });
  assert.match(text(trace.children), /桌面 · 兼容平板/);
  assert.doesNotMatch(text(trace.children), /Other|Type your/);
  act(() => tree.unmount());
});
