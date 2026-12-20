import assert from 'node:assert/strict';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';

(globalThis as unknown as { React: typeof React }).React = React;
registerHooks({ load(url, context, next) {
  return url.endsWith('.svg') ? { format: 'module', source: 'export default "icon.svg"', shortCircuit: true } : next(url, context);
} });
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const flush = async (n = 6) => { for (let i = 0; i < n; i++) await tick(); };

// Minimal DOM-ish element chain implementing closest() for the guard's selector list.
function fakeEl(className: string, parent?: unknown): any {
  const node: any = {
    nodeType: 1,
    className,
    parent,
    closest(selector: string) {
      const selectors = selector.split(',').map(part => part.trim().replace(/^\./, ''));
      let current: any = this;
      while (current) {
        const classes = String(current.className ?? '').split(/\s+/);
        if (selectors.some(name => classes.includes(name))) return current;
        current = current.parent;
      }
      return null;
    },
  };
  return node;
}

test('stewardFocusStaysCollapsed exempts model/shield triggers and their panels', async () => {
  const { stewardFocusStaysCollapsed } = await import('../src/components/StewardConversation');
  // QA's exact target: .steward-model-choose inside the portaled .steward-model-panel.
  const modelPanel = fakeEl('pop-panel anchored-pop steward-model-panel');
  const choose = fakeEl('effort-model steward-model-choose', modelPanel);
  assert.equal(stewardFocusStaysCollapsed(choose), true, 'model panel child must stay collapsed');

  const shieldPanel = fakeEl('pop-panel steward-permission-panel');
  const shieldRow = fakeEl('pop-item permission-profile-row', shieldPanel);
  assert.equal(stewardFocusStaysCollapsed(shieldRow), true, 'permission panel child must stay collapsed');

  assert.equal(stewardFocusStaysCollapsed(fakeEl('tool-btn steward-model-trigger')), true);
  assert.equal(stewardFocusStaysCollapsed(fakeEl('tool-btn steward-permission-trigger warn')), true);

  // Ordinary composer targets still expand.
  assert.equal(stewardFocusStaysCollapsed(fakeEl('composer-textarea')), false);
  assert.equal(stewardFocusStaysCollapsed(null), false);
  assert.equal(stewardFocusStaysCollapsed(undefined), false);
  assert.equal(stewardFocusStaysCollapsed({ closest: 'not-a-function' }), false);
});

test('390px composer stays collapsed when focus enters the model panel, and expands for the textarea', async () => {
  const oldWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      matchMedia(query: string) {
        const narrow = query === '(max-width: 640px)';
        return { matches: narrow, addEventListener() {}, removeEventListener() {} };
      },
      addEventListener() {}, removeEventListener() {},
    },
  });
  globalThis.fetch = async () => new Response('{}', { status: 404 });

  const { StewardConversation, useStewardDraft } = await import('../src/components/StewardConversation');
  let renderer: ReactTestRenderer | undefined;
  try {
    function Harness() {
      const editor = useStewardDraft('tok');
      return React.createElement(StewardConversation, {
        token: 'tok', failure: null, deferSessionOpen: true, surface: null,
        onRefreshSurface() {}, editor,
      });
    }
    await act(async () => {
      renderer = create(React.createElement(Harness), {
        createNodeMock: () => ({ focus() {}, blur() {}, scrollIntoView() {} }),
      });
      await flush();
    });
    const findBox = () => renderer!.root.findAll(n => n.type === 'div'
      && typeof n.props.className === 'string' && n.props.className.split(' ').includes('composer-box'))[0]!;
    const collapsed = () => findBox().props.className.split(' ').includes('collapsed');
    assert.equal(collapsed(), true, 'starts collapsed at 390px');

    // Simulate the real-browser focus event bubbling from the portaled model panel.
    const panel = fakeEl('steward-model-panel');
    const choose = fakeEl('steward-model-choose', panel);
    await act(async () => { findBox().props.onFocus({ target: choose }); await flush(); });
    assert.equal(collapsed(), true, 'focus into .steward-model-panel must not expand 50px -> 106px');

    // Same for the permission panel.
    const permPanel = fakeEl('steward-permission-panel');
    const permRow = fakeEl('permission-profile-row', permPanel);
    await act(async () => { findBox().props.onFocus({ target: permRow }); await flush(); });
    assert.equal(collapsed(), true, 'focus into .steward-permission-panel must not expand');

    // A genuine textarea focus still expands, and blur collapses back.
    const textarea = fakeEl('composer-textarea');
    await act(async () => { findBox().props.onFocus({ target: textarea }); await flush(); });
    assert.equal(collapsed(), false, 'textarea focus still expands the composer');
    await act(async () => { findBox().props.onBlur({ relatedTarget: null }); await flush(); });
    assert.equal(collapsed(), true, 'blur collapses back when empty');
  } finally {
    await act(async () => renderer?.unmount());
    if (oldWindow) Object.defineProperty(globalThis, 'window', oldWindow);
    else Reflect.deleteProperty(globalThis, 'window');
  }
});
