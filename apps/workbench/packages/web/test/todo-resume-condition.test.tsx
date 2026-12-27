import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create } from 'react-test-renderer';
import { localResumeTime, TodoResumeCondition } from '../src/components/TodoResumeCondition';

test('local dates encode a precise instant, including non-hour offsets, without calendar rollover', () => {
  const original = process.env.TZ;
  try {
    process.env.TZ = 'Asia/Shanghai';
    assert.equal(localResumeTime('2027-01-04', '15:20'), 'resume_at:2027-01-04T07:20:00Z');
    assert.equal(localResumeTime('2028-02-29', '00:00:09'), 'resume_at:2028-02-28T16:00:09Z');
    for (const [date, time] of [['2027-02-29', '09:00'], ['2027-04-31', '09:00'], ['2027-01-04', '24:00'], ['', '09:00'], ['2027-01-04', '']]) {
      assert.equal(localResumeTime(date, time), null, `${date} ${time}`);
    }
    process.env.TZ = 'Asia/Kathmandu';
    assert.equal(localResumeTime('2027-01-04', '15:20'), 'resume_at:2027-01-04T09:35:00Z');
    process.env.TZ = 'America/New_York';
    assert.equal(localResumeTime('2027-03-14', '02:30'), null, 'nonexistent hour');
    assert.equal(localResumeTime('2027-11-07', '01:30'), null, 'ambiguous hour requires an explicit offset');
    assert.equal(localResumeTime('2027-11-07', '03:30'), 'resume_at:2027-11-07T08:30:00Z');
  } finally { if (original === undefined) delete process.env.TZ; else process.env.TZ = original; }
});

test('opening preserves the exact existing condition; incomplete time edits cannot submit an old value', async ctx => {
  const oldReact = Object.getOwnPropertyDescriptor(globalThis, 'React');
  Object.defineProperty(globalThis, 'React', { value: React, configurable: true });
  ctx.after(() => oldReact ? Object.defineProperty(globalThis, 'React', oldReact) : Reflect.deleteProperty(globalThis, 'React'));
  const changes: string[] = [];
  let view: ReturnType<typeof create>;
  const initial = 'resume_at:2027-01-04T07:20:09.123456Z';
  function Draft() {
    const [value, setValue] = React.useState(initial);
    return <TodoResumeCondition value={value} onChange={v => { changes.push(v); setValue(v); }} taskIds={['prerequisite']} />;
  }
  await act(async () => { view = create(<Draft />); });
  assert.deepEqual(changes, [], 'displaying local fields does not round or rewrite the existing instant');
  await act(async () => view!.root.findAllByType('button')[1].props.onClick());
  await act(async () => view!.root.findAllByType('button')[0].props.onClick());
  assert.equal(changes.at(-1), initial, 'mode switches retain fractional seconds until time is edited');
  const input = (type: string) => view!.root.findAllByType('input').find(n => n.props.type === type)!;
  await act(async () => input('time').props.onChange({ target: { value: '' } }));
  assert.equal(changes.at(-1), '');
  assert.equal(view!.root.findAll(n => n.props.role === 'alert').length, 1);
  await act(async () => view!.unmount());
});

test('switching condition modes preserves dependencies and a scoped remount starts a fresh draft', async ctx => {
  const oldReact = Object.getOwnPropertyDescriptor(globalThis, 'React');
  Object.defineProperty(globalThis, 'React', { value: React, configurable: true });
  ctx.after(() => oldReact ? Object.defineProperty(globalThis, 'React', oldReact) : Reflect.deleteProperty(globalThis, 'React'));
  const changes: string[] = [];
  let view: ReturnType<typeof create>;
  const render = (key: string, value: string) => <TodoResumeCondition key={key} value={value} onChange={v => changes.push(v)} taskIds={['one']} />;
  await act(async () => { view = create(render('goal-a:one', 'todo_done:one')); });
  assert.deepEqual(changes, []);
  await act(async () => view!.root.findAllByType('button')[0].props.onClick());
  assert.equal(changes.at(-1), '', 'an empty timed draft cannot reuse the dependency');
  await act(async () => view!.root.findAllByType('button')[1].props.onClick());
  assert.equal(changes.at(-1), 'todo_done:one');
  await act(async () => view!.update(render('goal-b:two', 'pr_merged:owner/repo#42')));
  assert.equal(view!.root.findByType('input').props.value, 'pr_merged:owner/repo#42');
  await act(async () => view!.unmount());
});
