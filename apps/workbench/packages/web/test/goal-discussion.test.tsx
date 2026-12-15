import assert from 'node:assert/strict';
import { test as nodeTest } from 'node:test';
import React, { useState, type ComponentProps } from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { Composer, prefillComposerDraft } from '../src/components/Composer';
import { GoalHome } from '../src/components/GoalHome';
import { GoalInlineTurns } from '../src/components/GoalInlineTurns';
import { GoalItemActions } from '../src/components/GoalItemActions';
import type { GoalTurns } from '../src/components/GoalInlineTurns';
import { GoalTasks } from '../src/components/GoalTasks';
import { parseGoalDetail } from '../src/loopx/goal-detail';

const test = (globalThis as { test?: typeof nodeTest }).test ?? nodeTest;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const text = (node: ReactTestInstance): string => node.children.map(c => typeof c === 'string' ? c : text(c)).join('');
const task = { todo_id: 'a', title: 'Check build', text: 'Original instructions', status: 'verified',
  evidence: 'Build passed https://example.org/pr/1', note: 'Smoke passed',
  review_materials: [{ label: 'Report', href: 'https://example.org/report' }, { label: 'Notes', path: 'docs/a.md' },
    { label: 'File', kind: 'file', href: 'evidence.txt' },
    { label: 'Blocked', url: 'javascript:alert(1)' }] };
const active = { todo_id: 'b', title: 'Review', text: 'Review the change', status: 'open', evidence: 'Initial findings' };
const anonymous = { token: '' };
const status = { goal_filter: 'g', attention_queue: { items: [{ goal_id: 'g', agent_todos: { items: [task, active] } }] } };

async function withTasks(run: (root: ReactTestInstance, click: (button: ReactTestInstance) => Promise<void>, files: string[]) => Promise<void>,
  state = 'verified') {
  const keys = ['fetch', 'window', 'document', 'requestAnimationFrame', 'cancelAnimationFrame'] as const;
  const previous = keys.map(key => Object.getOwnPropertyDescriptor(globalThis, key));
  const finished = state === 'done' ? { ...task, status: state, evidence: null, note: null, review_materials: [] }
    : { ...task, status: state };
  Object.assign(globalThis, {
    window: Object.assign(new EventTarget(), { setTimeout, clearTimeout }), document: new EventTarget(),
    requestAnimationFrame: () => 0, cancelAnimationFrame() {},
    fetch: async (input: string) => {
      if (input.includes('todo/detail')) return Response.json(input.includes('todo_id=b') ? active : finished);
      return Response.json(status);
    },
  });
  let view: ReactTestRenderer;
  const key = 'discussion-' + state;
  const draft = 'My unfinished question';
  let focused = false, caret = -1;
  const files: string[] = [];
  function Conversation() {
    const [discussion, setDiscussion] = useState<ComponentProps<typeof Composer>['discussion']>();
    return <GoalItemActions.Provider value={{
      discuss: prefix => setDiscussion({ prefix, consumed: () => setDiscussion(undefined) }),
      openFile: async path => { files.push(path); },
    }}>
      <GoalTasks goalId="g" {...anonymous} />
      <GoalHome {...anonymous} goalId="g" detail={parseGoalDetail(status, 'g')} refreshKey={0} tree={null}
        draftEdits={{}} onChoose={() => {}} onOpen={() => {}} onDraft={() => {}} />
      <GoalInlineTurns items={[{ turn: { id: 'turn', title: 'Release', source: 'auto_turn', turnNumber: 2,
        status: 'verified', startedAt: '', updatedAt: '', tokensUsed: null, elapsedMs: null } }]}
        actions={{ control: {} as GoalTurns }} />
      <Composer draftKey={key} discussion={discussion} running={false} placeholder="" onSend={() => assert.fail('must not send')}
        onStop={() => {}} header={null} left={null} right={null} commands={[]} actions={[]} hiddenCommands={[]}
        onAction={() => {}} attachBlocked={null} onError={assert.fail} queued={[]} onRemoveQueued={() => {}}
        onEditQueued={async () => ({ text: '', images: [] })} onSendQueuedNow={() => {}} restore={null} note={null} />
    </GoalItemActions.Provider>;
  }
  try {
    prefillComposerDraft(key, draft);
    await act(async () => {
      view = create(<Conversation />, { createNodeMock: () => ({
        style: {}, querySelector: () => null, contains: () => false, getBoundingClientRect: () => ({ height: 0 }),
        focus() { focused = true; }, setSelectionRange(start: number, end: number) { assert.equal(start, end); caret = end; },
        get value() { return view.root.findByType('textarea').props.value; },
      }) });
      await tick();
    });
    const click = async (button: ReactTestInstance) => {
      focused = false;
      caret = -1;
      const discuss = button.props.className === 'goal-discuss';
      const before = view.root.findByType('textarea').props.value;
      await act(async () => { button.props.onClick(); await tick(); });
      if (discuss) {
        const after = view.root.findByType('textarea').props.value;
        assert.ok(after.endsWith(before));
        assert.ok(focused);
        assert.equal(caret, after.length);
      }
    };
    await run(view!.root, click, files);
    assert.doesNotMatch(text(view!.root), /Stitch\s+Loop/i);
  } finally {
    await act(async () => view?.unmount());
    keys.forEach((key, i) => {
      const descriptor = previous[i];
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else Reflect.deleteProperty(globalThis, key);
    });
  }
}

const button = (parent: ReactTestInstance, label: string) => {
  const found = parent.findAllByType('button').find(b => text(b) === label);
  assert.ok(found, label);
  return found;
};

for (const state of ['done', 'completed', 'verified']) {
  test('inspector puts the outcome before the collapsed original for ' + state, () => withTasks(async (root, click, files) => {
    const card = root.findByProps({ 'data-task-id': 'a' });
    await click(card.findByProps({ className: 'goal-task-main' }));
    assert.match(text(card), /最终结论与产物.*Build passed.*Report.*查看原始任务说明/);
    await click(button(card, '详情'));
    const panel = root.findByProps({ 'data-inspector-todo': 'a' });
    assert.doesNotMatch(text(panel), /Original instructions/);
    assert.ok(text(panel).includes(state === 'verified' ? '已验真' : '已完成'));
    if (state !== 'done') {
      assert.deepEqual(panel.findAllByType('a').map(a => a.props.href), ['https://example.org/pr/1', 'https://example.org/report']);
      await click(panel.findAllByType('button').find(b => text(b).startsWith('Notes'))!);
      await click(panel.findAllByType('button').find(b => text(b).startsWith('File'))!);
      assert.deepEqual(files, ['docs/a.md', 'evidence.txt']);
    }
    await click(button(panel, '查看原始任务说明'));
    assert.match(text(panel), state === 'done' ? /已完成.*Original instructions/
      : /Build passed.*Smoke passed.*Report.*Original instructions/);
    await click(button(root.findByProps({ 'data-task-id': 'b' }), '详情'));
    const open = text(root.findByProps({ 'data-inspector-todo': 'b' }));
    assert.match(open, /Review the change.*Initial findings/);
    assert.doesNotMatch(open, /查看原始任务说明/);
  }, state));
}

test('task row, inspector, Home and expanded Turn prepend one line and focus the existing composer', () =>
  withTasks(async (root, click) => {
    assert.ok(text(root.findByProps({ className: 'goal-home-done' })).includes('Original instructions'));
    const row = root.findByProps({ 'data-task-id': 'a' });
    const quote = async (parent: ReactTestInstance, expected: string) => {
      const input = root.findByType('textarea');
      const before = input.props.value;
      await click(button(parent, '讨论此项'));
      assert.equal(input.props.value, expected + '\n' + before);
    };
    await quote(row, '关于任务「Check build」（已完成）：');
    await click(button(root.findByProps({ 'data-task-id': 'b' }), '详情'));
    await quote(root.findByProps({ 'data-inspector-todo': 'b' }), '关于任务「Review」（待处理）：');
    await quote(root.findByProps({ className: 'goal-home-actions' }), '关于任务「Review the change」（待处理）：');
    await click(root.findByProps({ className: 'turn-summary' }));
    await quote(root.findByProps({ className: 'turn-links' }), '关于 Turn #2「Release」：');
  }));
