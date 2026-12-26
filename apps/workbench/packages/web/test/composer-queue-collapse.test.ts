import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createElement, type ComponentProps } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { Composer } from '../src/components/Composer.js';
import type { QueuedMessage } from '../src/api.js';

function textOf(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (!node || typeof node !== 'object') return '';
  const children = (node as { children?: unknown[] }).children;
  return Array.isArray(children) ? children.map(textOf).join('') : '';
}

function makeQueued(id: string, text: string, error?: string): QueuedMessage {
  return { id, text, images: 0, ...(error ? { error } : {}) };
}

async function withDesktopEnv(fn: () => Promise<void>) {
  const globals = ['window', 'document', 'requestAnimationFrame', 'cancelAnimationFrame'] as const;
  const previous = globals.map(key => Object.getOwnPropertyDescriptor(globalThis, key));
  const data = new Map<string, string>();
  const storage = { getItem: (key: string) => data.get(key) ?? null, setItem: (key: string, value: string) => { data.set(key, value); } };
  Object.assign(globalThis, {
    window: Object.assign(new EventTarget(), {
      localStorage: storage,
      // Desktop viewport: matchMedia('(max-width: 640px)') returns matches: false.
      matchMedia: () => Object.assign(new EventTarget(), { matches: false }),
      setTimeout,
      clearTimeout,
    }),
    document: new EventTarget(),
    requestAnimationFrame: () => 0,
    cancelAnimationFrame() {},
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  try {
    await fn();
  } finally {
    globals.forEach((key, index) => {
      const descriptor = previous[index];
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else Reflect.deleteProperty(globalThis, key);
    });
  }
}

function baseProps(queued: QueuedMessage[]): ComponentProps<typeof Composer> {
  return {
    draftKey: 'queue-collapse-desktop',
    running: true,
    placeholder: 'Type message',
    onSend() {},
    onStop() {},
    header: null,
    left: null,
    right: null,
    commands: [],
    actions: [],
    hiddenCommands: [],
    onAction() {},
    attachBlocked: null,
    onError() {},
    queued,
    onRemoveQueued() {},
    onEditQueued: async () => ({ text: '', images: [] }),
    onSendQueuedNow() {},
    restore: null,
    note: null,
  };
}

test('Composer collapses queued messages by default on desktop when queued.length > 1 and toggles cleanly', async () => {
  await withDesktopEnv(async () => {
    const queued = [
      makeQueued('q1', 'First queued follow-up message'),
      makeQueued('q2', 'Second queued follow-up message'),
      makeQueued('q3', 'Third queued follow-up message'),
    ];
    let renderer: ReactTestRenderer | undefined;
    try {
      await act(async () => {
        renderer = create(createElement(Composer, baseProps(queued)), {
          createNodeMock: () => ({ style: {}, focus() {}, contains: () => false, getBoundingClientRect: () => ({ height: 0 }) }),
        });
      });
      const summary = renderer!.root.findByProps({ className: 'queue-summary' });
      assert.equal(summary.props['aria-expanded'], false);
      assert.match(textOf(summary), /First queued follow-up message/);
      assert.equal(renderer!.root.findAllByProps({ className: 'queue-item' }).length, 0);
      assert.equal(renderer!.root.findByProps({ className: 'queue' }).props.className, 'queue');

      await act(async () => { summary.props.onClick(); });
      assert.equal(renderer!.root.findByProps({ className: 'queue-summary' }).props['aria-expanded'], true);
      assert.equal(renderer!.root.findAllByProps({ className: 'queue-item' }).length, 3);
      assert.match(renderer!.root.findByProps({ className: 'queue queue-expanded' }).props.className, /queue-expanded/);

      await act(async () => { renderer!.root.findByProps({ className: 'queue-summary' }).props.onClick(); });
      assert.equal(renderer!.root.findByProps({ className: 'queue-summary' }).props['aria-expanded'], false);
      assert.equal(renderer!.root.findAllByProps({ className: 'queue-item' }).length, 0);
    } finally {
      await act(async () => renderer?.unmount());
    }
  });
});

test('Composer keeps a single queued item expanded and auto-expands failed queues on desktop', async () => {
  await withDesktopEnv(async () => {
    let renderer: ReactTestRenderer | undefined;
    try {
      await act(async () => {
        renderer = create(createElement(Composer, baseProps([makeQueued('q1', 'Only queued message')])), {
          createNodeMock: () => ({ style: {}, focus() {}, contains: () => false, getBoundingClientRect: () => ({ height: 0 }) }),
        });
      });
      assert.equal(renderer!.root.findAllByProps({ className: 'queue-summary' }).length, 0);
      assert.equal(renderer!.root.findAllByProps({ className: 'queue-item' }).length, 1);

      await act(async () => {
        renderer!.update(createElement(Composer, baseProps([
          makeQueued('q1', 'Failed queued message', 'network timeout'),
          makeQueued('q2', 'Waiting behind failed message'),
        ])));
      });
      assert.equal(renderer!.root.findAllByProps({ className: 'queue-summary' }).length, 0);
      assert.equal(renderer!.root.findAllByProps({ className: 'queue-item' }).length, 2);
      assert.ok(renderer!.root.findByProps({ className: 'queue queue-expanded' }));
    } finally {
      await act(async () => renderer?.unmount());
    }
  });
});

test('Composer renders queue drag handles for multiple items and commits keyboard reorder', async () => {
  await withDesktopEnv(async () => {
    const reordered: string[][] = [];
    let resolveReorder!: () => void;
    const queued = [
      makeQueued('q1', 'First queued follow-up message'),
      makeQueued('q2', 'Second queued follow-up message'),
    ];
    let renderer: ReactTestRenderer | undefined;
    try {
      await act(async () => {
        renderer = create(createElement(Composer, {
          ...baseProps(queued),
          onReorderQueued: (ids: string[]) => new Promise<void>((resolve) => {
            reordered.push(ids);
            resolveReorder = resolve;
          }),
        }), {
          createNodeMock: () => ({ style: {}, focus() {}, contains: () => false, getBoundingClientRect: () => ({ height: 0 }) }),
        });
      });
      await act(async () => { renderer!.root.findByProps({ className: 'queue-summary' }).props.onClick(); });
      const grips = renderer!.root.findAllByProps({ className: 'queue-grip' });
      assert.equal(grips.length, 2);
      await act(async () => {
        grips[1]!.props.onKeyDown({ key: 'ArrowUp', preventDefault() {} });
      });
      assert.deepEqual(reordered, [['q2', 'q1']]);
      // While the reorder request is in flight, the optimistic overlay shows the new order.
      assert.deepEqual(
        renderer!.root.findAll(n => typeof n.props?.['data-queue-drag-id'] === 'string').map(n => n.props['data-queue-drag-id']),
        ['q2', 'q1'],
      );
      await act(async () => {
        renderer!.update(createElement(Composer, {
          ...baseProps([queued[1]!, queued[0]!]),
          onReorderQueued: async () => {},
        }));
        resolveReorder();
      });
      assert.deepEqual(
        renderer!.root.findAll(n => typeof n.props?.['data-queue-drag-id'] === 'string').map(n => n.props['data-queue-drag-id']),
        ['q2', 'q1'],
      );
    } finally {
      await act(async () => renderer?.unmount());
    }
  });
});
