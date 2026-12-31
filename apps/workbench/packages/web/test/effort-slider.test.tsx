import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create } from 'react-test-renderer';
import { EffortSlider } from '../src/components/EffortSlider';

(globalThis as unknown as { React: typeof React }).React = React;
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

const tick = () => new Promise<void>(resolve => setImmediate(resolve));

function renderSlider(props: Partial<React.ComponentProps<typeof EffortSlider>> = {}) {
  const changes: Array<string | null> = [];
  const previews: Array<string | null | undefined> = [];
  const renderer = create(React.createElement(EffortSlider, {
    levels: ['high'],
    value: 'high',
    includeDefault: false,
    onChange: value => changes.push(value),
    onPreview: value => previews.push(value),
    ...props,
  }));
  return { renderer, changes, previews };
}

test('single-level slider clamps End/Home/arrows to index 0 and never emits undefined', async () => {
  const { renderer, changes } = renderSlider();
  const slider = renderer.root.findByProps({ role: 'slider' });
  assert.equal(slider.props['aria-valuemax'], 0);
  assert.equal(slider.props['aria-valuenow'], 0);
  for (const key of ['End', 'Home', 'ArrowRight', 'ArrowUp', 'ArrowLeft', 'ArrowDown']) {
    await act(async () => { slider.props.onKeyDown({ key, preventDefault() {} }); await tick(); });
  }
  assert.ok(changes.every(value => value === 'high'), `every commit must be the sole level, got ${JSON.stringify(changes)}`);
  assert.ok(changes.length >= 1);
  act(() => renderer.unmount());
});

test('single-level slider pointer press/click on the right half commits the sole level, not undefined', async () => {
  const { renderer, changes } = renderSlider();
  const slider = renderer.root.findByProps({ role: 'slider' });
  const rail = { getBoundingClientRect: () => ({ left: 0, width: 100 }) };
  const event = (clientX: number) => ({
    isPrimary: true, button: 0, pointerId: 1, clientX,
    preventDefault() {}, focus() {},
    currentTarget: {
      focus() {},
      querySelector: () => rail,
      setPointerCapture() {}, hasPointerCapture: () => true, releasePointerCapture() {},
    },
  });
  await act(async () => {
    slider.props.onPointerDown(event(99));
    slider.props.onPointerUp(event(99));
    await tick();
  });
  assert.deepEqual(changes, ['high']);
  act(() => renderer.unmount());
});

test('multi-level slider still maps End to the last index', async () => {
  const changes: Array<string | null> = [];
  const renderer = create(React.createElement(EffortSlider, {
    levels: ['low', 'medium', 'high'], value: 'low', includeDefault: false,
    onChange: v => changes.push(v), onPreview() {},
  }));
  const slider = renderer.root.findByProps({ role: 'slider' });
  assert.equal(slider.props['aria-valuemax'], 2);
  await act(async () => { slider.props.onKeyDown({ key: 'End', preventDefault() {} }); await tick(); });
  assert.deepEqual(changes, ['high']);
  act(() => renderer.unmount());
});
