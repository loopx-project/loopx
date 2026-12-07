import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import {
  choicesFrom, memberProgress, missingImages, previewable,
  sortMembers, ThreadOverview,
} from '../src/components/ThreadOverview.js';
import type { Api, Coordination, OutputFile, Thread } from '../src/api.js';

(globalThis as unknown as { React: typeof React }).React = React;

/** A member with as much of a thread behind it as the ordering looks at. */
const member = (name: string, thread: Partial<Thread> | null, state?: string, result = ''): Coordination['members'][number] =>
  ({ id: name, name, thread: thread === null ? null : { ...thread } as Thread, latest: state ? { state, result } as Coordination['messages'][number] : null });

const file = (path: string, missing?: true): OutputFile => ({ path, turnId: 't1', at: '2026-01-01T00:00:00Z', ...(missing ? { missing } : {}) });

test("a member's state is the word its last report ended with, read the way the conversation reads it", () => {
  assert.equal(memberProgress(member('need', { status: 'idle' }, 'returned', '深色取值等你确认。\n[进度] 需要你：确认取值')), 'need');
  assert.equal(memberProgress(member('review', { status: 'idle' }, 'returned', '核对完了，请验收。\n[进度] 待验收：接口和测试都交回')), 'review');
  assert.equal(memberProgress(member('progress', { status: 'idle' }, 'returned', '还在查。\n[进度] 进行中')), 'progress');
  // A delivery that died says so, whatever it meant to say.
  assert.equal(memberProgress(member('failed', { status: 'error' }, 'failed', '核对完了，请验收。\n[进度] 待验收：接口和测试都交回')), 'failed');
  // A report that ends without the protocol leaves the member to its own status word.
  assert.equal(memberProgress(member('plain', { status: 'idle' }, 'returned', '核对完了，接口和测试都交回，请验收。')), null);
  assert.equal(memberProgress(member('bare', null)), null);
});

test('members line up by who needs the user first, keeping their order within a rank', () => {
  const idle = member('idle', { status: 'idle' }, 'returned', '核对完了。');
  const queued = member('queued', { status: 'idle' }, 'queued');
  const running = member('running', { status: 'running' }, 'returned', '[进度] 进行中');
  const failed = member('failed', { status: 'idle' }, 'failed', '');
  const need = member('need', { status: 'idle' }, 'returned', '深色取值等你确认。\n[进度] 需要你：确认取值');
  const review = member('review', { status: 'idle' }, 'returned', '核对完了，请验收。\n[进度] 待验收：接口和测试都交回');
  // Waiting on the user no longer leads the line: what a member asked for in its own words does.
  const waiting = member('waiting', { status: 'idle', waiting: true });
  const running2 = member('running2', { status: 'running' });

  assert.deepEqual(
    sortMembers([idle, running2, queued, running, failed, waiting, review, need]).map((m) => m.name),
    ['need', 'failed', 'running2', 'running', 'queued', 'review', 'idle', 'waiting'],
  );
  // A call for the user outranks everything, even a failure or a queue.
  assert.deepEqual(sortMembers([failed, waiting, need, running]).map((m) => m.name), ['need', 'failed', 'running', 'waiting']);
  // The input keeps its order; only the answer is arranged.
  const input = [idle, need];
  sortMembers(input);
  assert.deepEqual(input.map((m) => m.name), ['idle', 'need']);
  // A member with no thread at all is simply one of the rest.
  assert.deepEqual(sortMembers([member('gone', null), need]).map((m) => m.name), ['need', 'gone']);
});

test('the fold choices a device remembers come back as a map; an older page’s list still counts as folded', () => {
  assert.deepEqual(choicesFrom('["images","files"]'), { images: true, files: true });
  assert.deepEqual(choicesFrom('{"plan":false,"changes":true}'), { plan: false, changes: true });
  assert.deepEqual(choicesFrom('[]'), {});
  assert.deepEqual(choicesFrom(null), {});
  assert.deepEqual(choicesFrom('nonsense'), {});
  // A value that is not a choice is ignored rather than guessed at.
  assert.deepEqual(choicesFrom('{"plan":"yes","files":true}'), { files: true });
});

test('missing pictures leave the grid, and a page or a drawing still on disk can be previewed', () => {
  const images = [file('shots/a.png'), file('shots/b.svg', true), file('shots/c.jpg')];
  assert.deepEqual(missingImages(images).map((image) => image.path), ['shots/b.svg']);
  assert.equal(previewable(file('docs/page.html')), true);
  assert.equal(previewable(file('docs/page.htm')), true);
  assert.equal(previewable(file('icons/logo.SVG')), true);
  assert.equal(previewable(file('src/main.ts')), false);
  // Gone from the disk is gone from the preview too.
  assert.equal(previewable(file('docs/page.html', true)), false);
});

test('ThreadOverview full-page view (detail="all") retains goal details without showing empty outputs placeholder', async () => {
  const oldWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const oldStorage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const oldDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      setTimeout: globalThis.setTimeout.bind(globalThis),
      clearTimeout: globalThis.clearTimeout.bind(globalThis),
      setInterval: globalThis.setInterval.bind(globalThis),
      clearInterval: globalThis.clearInterval.bind(globalThis),
      addEventListener() {},
      removeEventListener() {},
    },
  });
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: { getItem: () => null, setItem() {} },
  });
  Object.defineProperty(globalThis, 'document', {
    configurable: true,
    value: { hidden: false },
  });
  let renderer: ReactTestRenderer | undefined;
  const fakeApi = {
    outputs: async () => ({ changes: { files: [], added: 0, removed: 0, total: 0 }, images: [], files: [], seq: 1 }),
    stats: async () => ({ turns: 1, tokens: null, tokPerSec: null, tokPerSecApprox: false, running: false }),
  } as unknown as Api;
  try {
    await act(async () => {
      renderer = create(createElement(ThreadOverview, {
        api: fakeApi,
        threadId: 't-goal-1',
        updatedAt: '2026-12-04T00:00:00Z',
        active: false,
        team: null,
        agents: [],
        plan: null,
        roots: [],
        loadFile: async () => new Blob(),
        onOpenMember() {},
        onOpenDiff() {},
        onOpenFile: async () => {},
        onPreview() {},
        onOpenTrace() {},
        onClose() {},
        onViewAll() {},
        detail: 'all',
        goal: createElement('div', { className: 'stub-goal-details' }, 'GoalDetailsMarker'),
      }), { createNodeMock: () => ({ focus() {}, scrollIntoView() {}, getBoundingClientRect: () => ({ top: 0, bottom: 100 }), closest: () => null }) });
      await new Promise(resolve => setTimeout(resolve, 25));
    });
    const text = JSON.stringify(renderer!.toJSON());
    assert.ok(text.includes('GoalDetailsMarker'), 'expected goal slot to render inside full-page overview');
    assert.equal(renderer!.root.findAllByProps({ className: 'overview-empty' }).length, 0, 'expected no overview.empty placeholder when goal is rendered');
  } finally {
    await act(async () => renderer?.unmount());
    if (oldWindow) Object.defineProperty(globalThis, 'window', oldWindow); else Reflect.deleteProperty(globalThis, 'window');
    if (oldStorage) Object.defineProperty(globalThis, 'localStorage', oldStorage); else Reflect.deleteProperty(globalThis, 'localStorage');
    if (oldDocument) Object.defineProperty(globalThis, 'document', oldDocument); else Reflect.deleteProperty(globalThis, 'document');
  }
});
