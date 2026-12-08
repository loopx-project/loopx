import { test, type TestContext } from 'node:test';
import assert from 'node:assert/strict';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { isInsideHorizontalSwipeExemption, useListSwipe } from '../src/hooks';

/** Only DOM ancestry, layout and document listeners are needed by the gesture hook. */
class SwipeElement {
  scrollWidth = 100;
  clientWidth = 100;
  overflowX = 'visible';
  scrollLeft = 0;
  constructor(readonly selector: string, readonly parentElement: SwipeElement | null = null) {}
  matches(selectors: string): boolean {
    return selectors.split(',').some((selector) => selector.trim() === this.selector);
  }
  closest(selectors: string): SwipeElement | null {
    for (let node: SwipeElement | null = this; node; node = node.parentElement) {
      if (node.matches(selectors)) return node;
    }
    return null;
  }
}

function scrollable(parent: SwipeElement, overflowX = 'auto', extra = 100) {
  const node = new SwipeElement('pre', parent);
  node.overflowX = overflowX;
  node.scrollWidth = node.clientWidth + extra;
  return new SwipeElement('code', node);
}

function harness(t: TestContext, open = true, enabled = true) {
  const listeners = new Map<string, EventListener>();
  const globals = {
    Element: SwipeElement,
    document: {
      addEventListener(type: string, listener: EventListener) { listeners.set(type, listener); },
      removeEventListener(type: string) { listeners.delete(type); },
    },
    getComputedStyle: (node: SwipeElement) => ({ overflowX: node.overflowX }),
  };
  const previous = Object.entries(globals).map(([key, value]) => {
    const descriptor = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { configurable: true, value });
    return [key, descriptor] as const;
  });
  const calls: boolean[] = [];
  let renderer: ReactTestRenderer;
  function Probe() {
    useListSwipe(enabled, open, (next) => calls.push(next));
    return null;
  }
  act(() => { renderer = create(createElement(Probe)); });
  t.after(() => {
    act(() => renderer.unmount());
    assert.equal(listeners.size, 0, 'unmount removes all document listeners');
    for (const [key, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else Reflect.deleteProperty(globalThis, key);
    }
  });
  function dispatch(type: string, target: SwipeElement, x: number, y = 200) {
    listeners.get(type)?.({ target, touches: type === 'touchend' ? [] : [{ clientX: x, clientY: y }] } as unknown as Event);
  }
  function swipe(target: SwipeElement, dx: number, x = 200, dy = 0) {
    dispatch('touchstart', target, x);
    dispatch('touchmove', target, x + dx, 200 + dy);
    dispatch('touchend', target, x + dx, 200 + dy);
  }
  return { calls, dispatch, swipe };
}

for (const selector of ['.sidebar-ws-block', '.sidebar-ws-strip', '.sidebar-ws-track', '[data-no-list-swipe]', '.steward-board-tabs', '.main-dock-tabs']) {
  test(`${selector} exempts a nested chip even without overflow`, (t) => {
    const h = harness(t);
    const strip = new SwipeElement(selector, new SwipeElement('.sidebar'));
    h.swipe(new SwipeElement('button', strip), -80);
    assert.deepEqual(h.calls, []);
  });
}

for (const overflowX of ['auto', 'scroll', 'overlay']) {
  for (const open of [true, false]) {
    test(`${overflowX} horizontal content does not ${open ? 'close' : 'open'} the list, including at its end`, (t) => {
      const h = harness(t, open);
      const content = scrollable(new SwipeElement(open ? '.sidebar' : '.main'), overflowX);
      h.swipe(content, open ? -80 : 80, 20);
      content.parentElement!.scrollLeft = 100;
      h.swipe(content, open ? -80 : 80, 20);
      assert.deepEqual(h.calls, []);
    });
  }
}

test('ordinary sidebar row still closes with a left swipe of 80px', (t) => {
  const h = harness(t);
  h.swipe(new SwipeElement('.thread-row', new SwipeElement('.sidebar')), -80);
  assert.deepEqual(h.calls, [false]);
});

test('ordinary main left edge still opens with a right swipe of 80px', (t) => {
  const h = harness(t, false);
  h.swipe(new SwipeElement('p', new SwipeElement('.main')), 80, 28);
  assert.deepEqual(h.calls, [true]);
});

test('content outside the main/sidebar boundary cannot exempt a normal row', (t) => {
  const h = harness(t);
  const outside = new SwipeElement('[data-no-list-swipe]');
  outside.overflowX = 'auto';
  outside.scrollWidth = 300;
  h.swipe(new SwipeElement('.thread-row', new SwipeElement('.sidebar', outside)), -80);
  assert.deepEqual(h.calls, [false]);
});

test('hidden overflow and a 1px rounding difference are not horizontal scrollers', (t) => {
  const h = harness(t);
  const sidebar = new SwipeElement('.sidebar');
  h.swipe(scrollable(sidebar, 'hidden'), -80);
  h.swipe(scrollable(sidebar, 'auto', 1), -80);
  assert.deepEqual(h.calls, [false, false]);
});

test('an exempt touch resets any previous pending list gesture', (t) => {
  const h = harness(t);
  const sidebar = new SwipeElement('.sidebar');
  h.dispatch('touchstart', new SwipeElement('.thread-row', sidebar), 200);
  h.dispatch('touchstart', scrollable(sidebar), 200);
  h.dispatch('touchmove', sidebar, 120);
  assert.deepEqual(h.calls, []);
});

test('vertical drift, short swipes, main swipes away from the edge and overlays remain ignored', (t) => {
  const h = harness(t, false);
  const main = new SwipeElement('.main');
  h.swipe(main, 80, 29);
  h.swipe(main, 56, 20);
  h.swipe(main, 80, 20, 41);
  h.swipe(new SwipeElement('.pop-panel', main), 80, 20);
  assert.deepEqual(h.calls, []);
});

test('the read-only exemption helper accepts a missing target', () => {
  assert.equal(isInsideHorizontalSwipeExemption(null), false);
});

test('disabled desktop gestures do not register listeners', (t) => {
  const h = harness(t, true, false);
  h.swipe(new SwipeElement('.sidebar'), -80);
  assert.deepEqual(h.calls, []);
});
