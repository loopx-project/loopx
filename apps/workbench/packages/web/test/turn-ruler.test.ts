import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import * as React from 'react';
import { createElement, type RefObject } from 'react';
import TestRenderer, { act, type ReactTestRenderer } from 'react-test-renderer';
import { MobileTurnPicker, TurnRuler, normalizeTurnIds } from '../src/components/TurnRuler.js';
import type { TurnPreview } from '../src/timeline.js';

(globalThis as unknown as { React: typeof React }).React = React;

function stubBrowserGlobals(rows: Array<{ turn: string; top: number }> = []) {
  const prevRaf = globalThis.requestAnimationFrame;
  const prevCancelRaf = globalThis.cancelAnimationFrame;
  const prevRO = globalThis.ResizeObserver;
  const prevWindow = (globalThis as { window?: unknown }).window;
  const prevGetComputedStyle = (globalThis as { getComputedStyle?: unknown }).getComputedStyle;

  let rafId = 0;
  const timers = new Set<ReturnType<typeof setTimeout>>();
  globalThis.requestAnimationFrame = ((cb: FrameRequestCallback) => {
    const id = ++rafId;
    const t = setTimeout(() => { timers.delete(t); cb(performance.now()); }, 0);
    timers.add(t);
    return id;
  }) as typeof requestAnimationFrame;
  globalThis.cancelAnimationFrame = (() => {}) as typeof cancelAnimationFrame;
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
  (globalThis as { window?: unknown }).window = {
    addEventListener() {},
    removeEventListener() {},
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
  };
  (globalThis as { getComputedStyle?: unknown }).getComputedStyle = () => ({
    getPropertyValue: () => '840',
    paddingLeft: '0',
  });

  const listeners = new Map<string, Set<() => void>>();
  const rowNodes = rows.map(row => ({
    dataset: { turn: row.turn },
    closest: () => null,
    getBoundingClientRect: () => ({ top: row.top, left: 100 }),
  }));
  const scroller = {
    scrollTop: 500,
    clientHeight: 700,
    scrollHeight: 1200,
    clientWidth: 1040,
    getBoundingClientRect: () => ({ top: 0, left: 0 }),
    querySelector: () => null,
    querySelectorAll: (selector: string) => (selector === '[data-turn]' ? rowNodes : []),
    addEventListener(type: string, fn: () => void) {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type)!.add(fn);
    },
    removeEventListener(type: string, fn: () => void) {
      listeners.get(type)?.delete(fn);
    },
  };
  const scrollerRef = { current: scroller } as unknown as RefObject<HTMLDivElement | null>;

  const flush = async () => {
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 20));
    });
  };

  const restore = () => {
    for (const t of timers) clearTimeout(t);
    timers.clear();
    globalThis.requestAnimationFrame = prevRaf;
    globalThis.cancelAnimationFrame = prevCancelRaf;
    globalThis.ResizeObserver = prevRO;
    if (prevWindow === undefined) delete (globalThis as { window?: unknown }).window;
    else (globalThis as { window?: unknown }).window = prevWindow;
    if (prevGetComputedStyle === undefined) delete (globalThis as { getComputedStyle?: unknown }).getComputedStyle;
    else (globalThis as { getComputedStyle?: unknown }).getComputedStyle = prevGetComputedStyle;
  };

  return { scrollerRef, flush, restore };
}

test('normalizeTurnIds strips empty/non-string entries and deduplicates in order', () => {
  assert.deepEqual(
    normalizeTurnIds(['t1', '', null, 't2', 't1', undefined, 42, '0', 't3', 't2', '']),
    ['t1', 't2', '0', 't3'],
  );
});

test('mobile turn picker stays out of short conversations and jumps by indexed id', async () => {
  const jumps: string[] = [];
  const picker = (turnIds: string[]) => createElement(MobileTurnPicker, { turnIds, onJump: id => jumps.push(id) });
  let renderer!: ReactTestRenderer;
  await act(async () => { renderer = TestRenderer.create(picker(['first', 'next'])); });
  try {
    assert.equal(renderer.toJSON(), null);
    await act(async () => { renderer.update(picker(['first', 'middle', 'last'])); });
    const select = renderer.root.findByType('select');
    assert.deepEqual(select.findAllByType('option').map(option => option.props.value), ['', 'first', 'middle', 'last']);
    assert.deepEqual(jumps, []);
    select.props.onChange({ currentTarget: { value: 'middle' } });
    assert.deepEqual(jumps, ['middle']);
    await act(async () => { renderer.update(picker([])); });
    assert.equal(renderer.toJSON(), null);
  } finally {
    await act(async () => { renderer.unmount(); });
  }
});

test('TurnRuler caps ticks at MAX_VISIBLE, keeps uniform 10px spacing, deduplicates dirty ids, and renders at most one active tick', async () => {
  const dirtyIds = [
    ...Array.from({ length: 65 }, (_, i) => (i % 9 === 0 ? '' : i % 11 === 0 ? 'dup-id' : `turn-${i + 1}`)),
    '0',
    'turn-65',
    null as unknown as string,
  ];
  const expectedUnique = normalizeTurnIds(dirtyIds);
  assert.ok(expectedUnique.length > 48, 'fixture exceeds MAX_VISIBLE(48)');

  const env = stubBrowserGlobals([
    { turn: expectedUnique[expectedUnique.length - 2], top: 100 },
    { turn: expectedUnique[expectedUnique.length - 1], top: 450 },
    // Stray DOM row with empty/unindexed data-turn must not clobber the active turn.
    { turn: '', top: 600 },
    { turn: 'unindexed-turn', top: 650 },
  ]);
  const previews = new Map<string, TurnPreview>(expectedUnique.map(id => [id, { question: `Q ${id}`, answer: `A ${id}` }]));
  let renderer: ReactTestRenderer | null = null;
  try {
    await act(async () => {
      renderer = TestRenderer.create(
        createElement(TurnRuler, {
          threadId: 'thread-long',
          scrollerRef: env.scrollerRef,
          previews,
          turnIds: dirtyIds,
          onJump() {},
        }),
      );
    });
    await env.flush();

    const assertInvariants = (maxExpected: number, expectActive: boolean) => {
      const ticks = renderer!.root.findAllByType('button');
      assert.ok(ticks.length <= 48, `tick count ${ticks.length} must stay <= MAX_VISIBLE(48)`);
      assert.equal(ticks.length, Math.min(maxExpected, 48));
      for (let i = 0; i < ticks.length; i++) {
        assert.equal(ticks[i].props.style.top, i * 10, `tick ${i} top must be strict 10px grid`);
        assert.equal(ticks[i].props.style.height, 10);
      }
      const activeTicks = ticks.filter(node => String(node.props.className).includes('active'));
      assert.ok(activeTicks.length <= 1, `at most one active tick, saw ${activeTicks.length}`);
      if (expectActive) assert.equal(activeTicks.length, 1, 'bottom turn remains active despite stray unindexed rows');
    };

    assertInvariants(expectedUnique.length, true);

    // Shrink turns sharply (e.g., reset/rewrite) and verify synchronous window clamping.
    const shortIds = expectedUnique.slice(0, 12);
    await act(async () => {
      renderer!.update(
        createElement(TurnRuler, {
          threadId: 'thread-long',
          scrollerRef: env.scrollerRef,
          previews,
          turnIds: shortIds,
          onJump() {},
        }),
      );
    });
    await env.flush();
    assertInvariants(shortIds.length, false);

    // Grow back past MAX_VISIBLE with duplicates mixed in.
    const regrown = [...shortIds, ...shortIds, ...Array.from({ length: 50 }, (_, i) => `extra-${i}`)];
    await act(async () => {
      renderer!.update(
        createElement(TurnRuler, {
          threadId: 'thread-long',
          scrollerRef: env.scrollerRef,
          previews,
          turnIds: regrown,
          onJump() {},
        }),
      );
    });
    await env.flush();
    assertInvariants(normalizeTurnIds(regrown).length, false);
  } finally {
    await act(async () => { renderer?.unmount(); });
    env.restore();
  }
});

test('App gives TurnRuler and ControllerConversation distinct sibling keys inside .scroller and unmounts TurnRuler cleanly on switches', async () => {
  const appSource = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
  assert.match(appSource, /<TurnRuler\s+key=\{`ruler:\$\{selected\.id\}`\}/, 'TurnRuler uses a distinct ruler-prefixed key');
  assert.match(appSource, /<ControllerConversation\s+key=\{`conversation:\$\{selected\.id\}`\}/, 'ControllerConversation uses a distinct conversation-prefixed key');

  // Verify React reconciles sibling switches (A -> B -> null -> B with discovering flip) with zero leaked TurnRuler instances.
  const env = stubBrowserGlobals([{ turn: 't3', top: 100 }]);
  let mounts = 0;
  let unmounts = 0;
  function TrackedRuler(props: { id: string; turnIds: string[] }) {
    React.useEffect(() => {
      mounts++;
      return () => { unmounts++; };
    }, []);
    return createElement(TurnRuler, {
      threadId: props.id,
      scrollerRef: env.scrollerRef,
      previews: new Map(),
      turnIds: props.turnIds,
      onJump() {},
    });
  }
  function ConversationStub({ id }: { id: string }) {
    return createElement('div', { className: 'thread', 'data-id': id });
  }
  function ScrollerHarness({ selectedId, discovering, turnIds }: { selectedId: string | null; discovering: boolean; turnIds: string[] }) {
    return createElement(
      'div',
      { className: 'scroller' },
      selectedId && !discovering ? createElement(TrackedRuler, { key: `ruler:${selectedId}`, id: selectedId, turnIds }) : null,
      selectedId ? (!discovering ? createElement(ConversationStub, { key: `conversation:${selectedId}`, id: selectedId }) : null) : createElement('div', { className: 'empty' }),
    );
  }

  let renderer: ReactTestRenderer | null = null;
  try {
    await act(async () => {
      renderer = TestRenderer.create(createElement(ScrollerHarness, { selectedId: 'thread-a', discovering: false, turnIds: ['t1', 't2', 't3', 't4'] }));
    });
    assert.equal(mounts - unmounts, 1);

    await act(async () => {
      renderer!.update(createElement(ScrollerHarness, { selectedId: 'thread-b', discovering: false, turnIds: ['b1', 'b2', 'b3', 'b4', 'b5'] }));
    });
    assert.equal(mounts - unmounts, 1, 'switching threads leaves exactly one live TurnRuler');

    await act(async () => {
      renderer!.update(createElement(ScrollerHarness, { selectedId: 'thread-b', discovering: true, turnIds: ['b1', 'b2', 'b3', 'b4', 'b5'] }));
    });
    assert.equal(mounts - unmounts, 0, 'discovering hides and unmounts TurnRuler cleanly');

    await act(async () => {
      renderer!.update(createElement(ScrollerHarness, { selectedId: 'thread-b', discovering: false, turnIds: ['b1', 'b2', 'b3', 'b4', 'b5'] }));
    });
    assert.equal(mounts - unmounts, 1, 'returning from discovering mounts a single TurnRuler');

    await act(async () => {
      renderer!.update(createElement(ScrollerHarness, { selectedId: null, discovering: false, turnIds: [] }));
    });
    assert.equal(mounts - unmounts, 0, 'opening an empty new thread leaves zero TurnRulers');
  } finally {
    await act(async () => { renderer?.unmount(); });
    env.restore();
  }
});
