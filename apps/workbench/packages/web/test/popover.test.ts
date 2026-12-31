import assert from 'node:assert/strict';
import test from 'node:test';
import * as React from 'react';
import { act, create } from 'react-test-renderer';
import { Popover } from '../src/components/Popover';

test('Popover notifies on open transitions without a spurious initial close', async ctx => {
  const changes: boolean[] = [];
  let opens = 0;
  let ui!: ReturnType<typeof create>;
  const view = () => React.createElement(Popover, {
    label: 'Test menu',
    triggerTestId: 'test-plus',
    trigger: React.createElement('span', null, '+'),
    onOpen: () => { opens += 1; },
    onOpenChange: (open: boolean) => { changes.push(open); },
    children: () => React.createElement('button', { role: 'menuitem', className: 'pop-item' }, 'Action'),
  });
  await act(async () => { ui = create(view()); });
  ctx.after(() => act(() => ui.unmount()));
  assert.deepEqual(changes, []);
  assert.equal(opens, 0);

  await act(async () => { ui.root.findByProps({ 'data-testid': 'test-plus' }).props.onClick(); });
  assert.deepEqual(changes, [true]);
  assert.equal(opens, 1);
  const panel = ui.root.findByProps({ role: 'menu' });
  assert.match(panel.props.className, /pop-panel anchored-pop/);

  await act(async () => { ui.root.findByProps({ 'data-testid': 'test-plus' }).props.onClick(); });
  assert.deepEqual(changes, [true, false]);
  assert.equal(opens, 1);
});
