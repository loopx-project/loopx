import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create } from 'react-test-renderer';
import { TodoResumeCondition } from '../src/components/TodoResumeCondition';

test('a timed draft displays its original zone until the next time edit', ctx => {
  const previousTZ = process.env.TZ;
  const previousReact = Object.getOwnPropertyDescriptor(globalThis, 'React');
  Object.defineProperty(globalThis, 'React', { value: React, configurable: true });
  ctx.after(() => {
    if (previousTZ === undefined) delete process.env.TZ;
    else process.env.TZ = previousTZ;
    if (previousReact) Object.defineProperty(globalThis, 'React', previousReact);
    else Reflect.deleteProperty(globalThis, 'React');
  });

  process.env.TZ = 'Asia/Shanghai';
  function Draft({ initial = '' }: { initial?: string }) {
    const [value, setValue] = React.useState(initial);
    return <TodoResumeCondition value={value} taskIds={[]} onChange={setValue} />;
  }
  const view = create(<Draft />);
  ctx.after(() => act(() => view.unmount()));
  const field = (type: string) => view.root.findByProps({ type });
  const edit = (type: string, value: string) => act(() => field(type).props.onChange({ target: { value } }));
  const zoneLabel = () => view.root.findByType('p').children.join('');
  edit('date', '2027-01-04');
  edit('time', '15:20');
  assert.match(zoneLabel(), /Asia\/Shanghai/);

  process.env.TZ = 'Asia/Tokyo';
  act(() => view.update(<Draft />));
  // Both wall times below describe 07:20 UTC. The draft stays in Shanghai until edited.
  assert.equal(field('date').props.value, '2027-01-04');
  assert.equal(field('time').props.value, '15:20');
  assert.match(zoneLabel(), /Asia\/Shanghai/);

  edit('time', '16:20');
  assert.match(zoneLabel(), /Asia\/Tokyo/);
  assert.equal(field('time').props.value, '16:20');

  // An existing instant opens in the zone where this new draft was created.
  const existing = <Draft key="existing" initial="resume_at:2027-01-04T07:20:00Z" />;
  act(() => view.update(existing));
  process.env.TZ = 'Asia/Shanghai';
  act(() => view.update(React.cloneElement(existing)));
  assert.equal(field('time').props.value, '16:20:00');
  assert.match(zoneLabel(), /Asia\/Tokyo/);
});
