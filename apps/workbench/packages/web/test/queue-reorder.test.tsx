import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createElement, type ComponentProps } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { Composer } from '../src/components/Composer.js';
import { OriginalQueueTray } from '../src/components/OriginalQueueTray.js';
import type { QueuedMessage } from '../src/api.js';
import type { OriginalQueuedTurn } from '../src/loopx/original-conversations.js';

function textOf(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (!node || typeof node !== 'object') return '';
  const children = (node as { children?: unknown[] }).children;
  return Array.isArray(children) ? children.map(textOf).join('') : '';
}

function makeQueued(id: string, text: string): QueuedMessage {
  return { id, text, images: 0 };
}

function makeOriginalTurn(turnId: string, preview: string): OriginalQueuedTurn {
  return {
    turnId,
    createdAt: '2026-12-20T09:01:00Z',
    origin: 'web',
    preview,
    characterCount: preview.length,
    attachmentCount: 0,
    steering: null,
    inputRevision: 0,
    inputMutationAllowed: true,
    mutation: null,
  };
}

async function withDesktopEnv(fn: () => Promise<void>) {
  const globals = ['window', 'document', 'requestAnimationFrame', 'cancelAnimationFrame'] as const;
  const previous = globals.map((key) => Object.getOwnPropertyDescriptor(globalThis, key));
  const data = new Map<string, string>();
  const storage = {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => { data.set(key, value); },
  };
  Object.assign(globalThis, {
    window: Object.assign(new EventTarget(), {
      localStorage: storage,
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

function composerProps(
  queued: QueuedMessage[],
  onReorderQueued: (ids: string[]) => Promise<void> | void,
): ComponentProps<typeof Composer> {
  return {
    draftKey: 'queue-reorder-regression',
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
    onReorderQueued,
    restore: null,
    note: null,
  };
}

function dragIds(renderer: ReactTestRenderer): string[] {
  return renderer.root
    .findAll((node) => typeof node.props?.['data-queue-drag-id'] === 'string')
    .map((node) => String(node.props['data-queue-drag-id']));
}

test('Composer clears pendingOrder after concurrent enqueue so later server reorders and shrinks win', async () => {
  await withDesktopEnv(async () => {
    const q1 = makeQueued('q1', 'First queued task');
    const q2 = makeQueued('q2', 'Second queued task');
    const q3 = makeQueued('q3', 'Third queued task');
    const q4 = makeQueued('q4', 'Fourth concurrently enqueued task');
    const submitted: string[][] = [];
    let renderer!: ReactTestRenderer;
    let resolveReorder!: () => void;

    const handler = (ids: string[]) =>
      new Promise<void>((resolve) => {
        submitted.push(ids);
        resolveReorder = resolve;
      });

    try {
      await act(async () => {
        renderer = create(createElement(Composer, composerProps([q1, q2, q3], handler)), {
          createNodeMock: () => ({ style: {}, focus() {}, contains: () => false, getBoundingClientRect: () => ({ height: 0 }) }),
        });
      });

      // Expand queue and move q2 above q1.
      await act(async () => { renderer.root.findByProps({ className: 'queue-summary' }).props.onClick(); });
      const grips = renderer.root.findAllByProps({ className: 'queue-grip' });
      await act(async () => {
        grips[1]!.props.onKeyDown({ key: 'ArrowUp', preventDefault() {} });
      });
      assert.deepEqual(submitted, [['q2', 'q1', 'q3']]);
      assert.deepEqual(dragIds(renderer), ['q2', 'q1', 'q3']);

      // Server succeeds and returns superset [q2, q1, q3, q4] due to concurrent enqueue.
      await act(async () => {
        renderer.update(createElement(Composer, composerProps([q2, q1, q3, q4], handler)));
        resolveReorder();
      });
      assert.deepEqual(dragIds(renderer), ['q2', 'q1', 'q3', 'q4']);

      // Another client reorders server queue to [q1, q2, q3, q4].
      await act(async () => {
        renderer.update(createElement(Composer, composerProps([q1, q2, q3, q4], handler)));
      });
      assert.deepEqual(dragIds(renderer), ['q1', 'q2', 'q3', 'q4']);
      // Collapse and verify preview reflects server head q1 (not stale q2).
      await act(async () => { renderer.root.findByProps({ className: 'queue-summary' }).props.onClick(); });
      assert.match(textOf(renderer.root.findByProps({ className: 'queue-text queue-summary-preview' })), /First queued task/);

      // Server shrinks queue to [q1, q2]; preview must remain q1.
      await act(async () => {
        renderer.update(createElement(Composer, composerProps([q1, q2], handler)));
      });
      assert.match(textOf(renderer.root.findByProps({ className: 'queue-text queue-summary-preview' })), /First queued task/);
      await act(async () => { renderer.root.findByProps({ className: 'queue-summary' }).props.onClick(); });
      assert.deepEqual(dragIds(renderer), ['q1', 'q2']);

      // Subsequent reorder on the displayed list submits against [q1, q2].
      const nextGrips = renderer.root.findAllByProps({ className: 'queue-grip' });
      await act(async () => {
        nextGrips[1]!.props.onKeyDown({ key: 'ArrowUp', preventDefault() {} });
      });
      assert.deepEqual(submitted.at(-1), ['q2', 'q1']);
      await act(async () => { resolveReorder(); });
    } finally {
      await act(async () => renderer?.unmount());
    }
  });
});

test('in-flight overlay uses displayed order for subsequent drop/step and ignores stale commit resolution', async () => {
  await withDesktopEnv(async () => {
    const q1 = makeQueued('q1', 'First');
    const q2 = makeQueued('q2', 'Second');
    const q3 = makeQueued('q3', 'Third');
    const submitted: string[][] = [];
    const resolvers: Array<() => void> = [];
    const handler = (ids: string[]) =>
      new Promise<void>((resolve) => {
        submitted.push(ids);
        resolvers.push(resolve);
      });

    let renderer!: ReactTestRenderer;
    try {
      await act(async () => {
        renderer = create(createElement(Composer, composerProps([q1, q2, q3], handler)), {
          createNodeMock: () => ({ style: {}, focus() {}, contains: () => false, getBoundingClientRect: () => ({ height: 0 }) }),
        });
      });
      await act(async () => { renderer.root.findByProps({ className: 'queue-summary' }).props.onClick(); });

      // First step moves q2 above q1 -> displayed order is [q2, q1, q3] while request 1 is in flight.
      await act(async () => {
        renderer.root.findAllByProps({ className: 'queue-grip' })[1]!.props.onKeyDown({ key: 'ArrowUp', preventDefault() {} });
      });
      assert.deepEqual(submitted, [['q2', 'q1', 'q3']]);
      assert.deepEqual(dragIds(renderer), ['q2', 'q1', 'q3']);

      // Second step moves index 1 (now q1) down below q3 -> serialized behind request 1, overlay updates immediately.
      await act(async () => {
        renderer.root.findAllByProps({ className: 'queue-grip' })[1]!.props.onKeyDown({ key: 'ArrowDown', preventDefault() {} });
      });
      assert.deepEqual(submitted, [['q2', 'q1', 'q3']]);
      assert.deepEqual(dragIds(renderer), ['q2', 'q3', 'q1']);

      // Resolving commit #1 dispatches the queued latest order and must NOT clear the overlay yet.
      await act(async () => { resolvers[0]!(); });
      assert.deepEqual(submitted, [
        ['q2', 'q1', 'q3'],
        ['q2', 'q3', 'q1'],
      ]);
      assert.deepEqual(dragIds(renderer), ['q2', 'q3', 'q1']);

      // Resolving commit #2 after server updates clears pendingOrder cleanly.
      await act(async () => {
        renderer.update(createElement(Composer, composerProps([q2, q3, q1], handler)));
        resolvers[1]!();
      });
      assert.deepEqual(dragIds(renderer), ['q2', 'q3', 'q1']);
    } finally {
      await act(async () => renderer?.unmount());
    }
  });
});

test('OriginalQueueTray clears pendingOrder after concurrent enqueue so server reorder/shrink and preview stay authoritative', async () => {
  await withDesktopEnv(async () => {
    const q1 = makeOriginalTurn('q1', 'First original task');
    const q2 = makeOriginalTurn('q2', 'Second original task');
    const q3 = makeOriginalTurn('q3', 'Third original task');
    const q4 = makeOriginalTurn('q4', 'Fourth original task');
    const submitted: string[][] = [];
    let resolveReorder!: (ok: boolean) => void;

    const renderTray = (turns: OriginalQueuedTurn[]) =>
      createElement(OriginalQueueTray, {
        turns,
        activeTurnId: 'active-turn',
        steeringSupported: true,
        canSteer: true,
        steeringImages: true,
        busyTurnId: null,
        error: null,
        messageForTurn: () => undefined,
        loadInput: async () => '',
        onSteer() {},
        onEdit: async () => true,
        onCancel() {},
        onReorder: (ids: string[]) =>
          new Promise<boolean>((resolve) => {
            submitted.push(ids);
            resolveReorder = resolve;
          }),
      });

    let renderer!: ReactTestRenderer;
    try {
      await act(async () => { renderer = create(renderTray([q1, q2, q3])); });
      await act(async () => { renderer.root.findByProps({ 'data-queue-summary': 'true' }).props.onClick(); });
      await act(async () => {
        renderer.root.findAllByProps({ className: 'queue-grip' })[1]!.props.onKeyDown({ key: 'ArrowUp', preventDefault() {} });
      });
      assert.deepEqual(submitted, [['q2', 'q1', 'q3']]);
      assert.deepEqual(dragIds(renderer), ['q2', 'q1', 'q3']);

      // Server returns superset [q2, q1, q3, q4] (concurrent enqueue).
      await act(async () => {
        renderer.update(renderTray([q2, q1, q3, q4]));
        resolveReorder(true);
      });
      assert.deepEqual(dragIds(renderer), ['q2', 'q1', 'q3', 'q4']);

      // Another client reorders to [q1, q2, q3, q4].
      await act(async () => { renderer.update(renderTray([q1, q2, q3, q4])); });
      assert.deepEqual(dragIds(renderer), ['q1', 'q2', 'q3', 'q4']);
      await act(async () => { renderer.root.findByProps({ 'data-queue-summary': 'true' }).props.onClick(); });
      assert.match(textOf(renderer.root.findByProps({ className: 'queue-text queue-summary-preview' })), /First original task/);

      // Server shrinks to [q1, q2].
      await act(async () => { renderer.update(renderTray([q1, q2])); });
      assert.match(textOf(renderer.root.findByProps({ className: 'queue-text queue-summary-preview' })), /First original task/);
    } finally {
      await act(async () => renderer?.unmount());
    }
  });
});

test('synchronously throwing onReorder clears pendingOrder cleanly without leaving stale overlay', async () => {
  await withDesktopEnv(async () => {
    const q1 = makeQueued('q1', 'First');
    const q2 = makeQueued('q2', 'Second');
    const q3 = makeQueued('q3', 'Third');
    let calls = 0;
    const throwingHandler = () => {
      calls += 1;
      throw new Error('sync boom');
    };

    let renderer!: ReactTestRenderer;
    try {
      await act(async () => {
        renderer = create(createElement(Composer, composerProps([q1, q2, q3], throwingHandler)), {
          createNodeMock: () => ({ style: {}, focus() {}, contains: () => false, getBoundingClientRect: () => ({ height: 0 }) }),
        });
      });
      await act(async () => { renderer.root.findByProps({ className: 'queue-summary' }).props.onClick(); });

      await act(async () => {
        renderer.root.findAllByProps({ className: 'queue-grip' })[1]!.props.onKeyDown({ key: 'ArrowUp', preventDefault() {} });
        await Promise.resolve();
        await Promise.resolve();
      });
      assert.equal(calls, 1);
      // pendingOrder must have cleared back to server order [q1, q2, q3].
      assert.deepEqual(dragIds(renderer), ['q1', 'q2', 'q3']);
    } finally {
      await act(async () => renderer?.unmount());
    }
  });
});

test('rapid consecutive keydowns in the same tick step against the latest optimistic order', async () => {
  await withDesktopEnv(async () => {
    const q1 = makeQueued('q1', 'First');
    const q2 = makeQueued('q2', 'Second');
    const q3 = makeQueued('q3', 'Third');
    const submitted: string[][] = [];
    const resolvers: Array<() => void> = [];
    const handler = (ids: string[]) =>
      new Promise<void>((resolve) => {
        submitted.push(ids);
        resolvers.push(resolve);
      });

    let renderer!: ReactTestRenderer;
    try {
      await act(async () => {
        renderer = create(createElement(Composer, composerProps([q1, q2, q3], handler)), {
          createNodeMock: () => ({ style: {}, focus() {}, contains: () => false, getBoundingClientRect: () => ({ height: 0 }) }),
        });
      });
      await act(async () => { renderer.root.findByProps({ className: 'queue-summary' }).props.onClick(); });
      const grips = renderer.root.findAllByProps({ className: 'queue-grip' });
      const firstGrip = grips[0]!;
      const thirdGrip = grips[2]!;

      // Fire three consecutive keydowns while commit #1 has not settled:
      // q1 down -> [q2, q1, q3] (dispatched)
      // q1 down -> [q2, q3, q1] (queued)
      // q3 up   -> [q3, q2, q1] (coalesces over [q2, q3, q1])
      await act(async () => {
        firstGrip.props.onKeyDown({ key: 'ArrowDown', altKey: true, preventDefault() {} });
        firstGrip.props.onKeyDown({ key: 'ArrowDown', altKey: true, preventDefault() {} });
        thirdGrip.props.onKeyDown({ key: 'ArrowUp', altKey: true, preventDefault() {} });
        await Promise.resolve();
      });
      assert.deepEqual(submitted, [['q2', 'q1', 'q3']]);
      assert.deepEqual(dragIds(renderer), ['q3', 'q2', 'q1']);

      // Resolving the first commit dispatches only the latest coalesced order [q3, q2, q1].
      await act(async () => {
        resolvers[0]!();
        await Promise.resolve();
        await Promise.resolve();
      });
      assert.deepEqual(submitted, [
        ['q2', 'q1', 'q3'],
        ['q3', 'q2', 'q1'],
      ]);
      assert.deepEqual(dragIds(renderer), ['q3', 'q2', 'q1']);

      // Commit the server update and resolve the second commit.
      await act(async () => {
        renderer.update(createElement(Composer, composerProps([q3, q2, q1], handler)));
        resolvers[1]!();
        await Promise.resolve();
      });
      assert.deepEqual(dragIds(renderer), ['q3', 'q2', 'q1']);
    } finally {
      await act(async () => renderer?.unmount());
    }
  });
});
