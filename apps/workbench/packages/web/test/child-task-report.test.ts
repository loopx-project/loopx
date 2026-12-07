import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { createElement, type ComponentProps } from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { ThreadView } from '../src/components/ThreadView.js';
import { setLocale } from '../src/i18n';
import {
  buildTimeline,
  isExactChildTaskSilentReply,
  isPendingChildTaskSilentPrefix,
  toMarkdown,
  turnPreviews,
  type ChildTaskReport,
  type Item,
  type StoredEvent,
} from '../src/timeline.js';

(globalThis as unknown as { React: typeof React }).React = React;

type ThreadProps = ComponentProps<typeof ThreadView>;

let seq = 1;
const ev = (type: string, data: Record<string, any> = {}, turnId: string | null = 't1', ts = '2026-12-07T10:00:00.000Z'): StoredEvent => ({
  threadId: 'main-thread',
  seq: seq++,
  turnId,
  type,
  ts,
  data,
});

const renderers: ReactTestRenderer[] = [];
test.afterEach(async () => {
  setLocale('zh');
  for (const renderer of renderers.splice(0)) {
    await act(async () => renderer.unmount());
  }
});

async function renderThread(items: Item[], props: Partial<ThreadProps> = {}): Promise<ReactTestRenderer> {
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      createElement(ThreadView, {
        items,
        roots: [],
        loadImage: async () => new Blob(),
        loadFile: async () => new Blob(),
        ...props,
      }),
    );
  });
  renderers.push(renderer);
  return renderer;
}

const hasClass = (node: ReactTestInstance, cls: string): boolean => {
  const raw = typeof node.props.className === 'string' ? node.props.className : '';
  return raw.split(/\s+/).includes(cls);
};

const textOf = (node: ReactTestInstance): string =>
  node.children
    .map((child) => (typeof child === 'string' ? child : textOf(child)))
    .join('');

test('typed childTaskReport renders a quiet system strip instead of a user bubble, with zh/en i18n and expandable multi-task details', async () => {
  const singleReport: ChildTaskReport = {
    count: 1,
    items: [
      {
        taskId: 'task-1',
        title: 'Add login retry timeout',
        status: 'completed',
        reason: 'completed',
        threadId: 'child-thread-1',
      },
    ],
  };

  const events: StoredEvent[] = [
    ev('turn.started', { text: 'Run login retry task', userOrigin: 'person' }, 't-human', '2026-12-07T10:00:00.000Z'),
    ev('message.delta', { text: 'Started in background.' }, 't-human', '2026-12-07T10:00:01.000Z'),
    ev('turn.done', { stopReason: 'end_turn' }, 't-human', '2026-12-07T10:00:02.000Z'),
    ev(
      'turn.started',
      {
        text: '<loopx-context kind="child-task-report">...</loopx-context>',
        displayText: '后台子任务回传：Add login retry timeout（已完成）',
        childTaskReport: singleReport,
        userOrigin: 'hub',
      },
      't-wake-1',
      '2026-12-07T10:01:00.000Z',
    ),
    ev('message.delta', { text: 'Login retry timeout is implemented and unit tests passed.' }, 't-wake-1', '2026-12-07T10:01:02.000Z'),
    ev('turn.done', { stopReason: 'end_turn' }, 't-wake-1', '2026-12-07T10:01:03.000Z'),
  ];

  const timeline = buildTimeline(events);
  const opened: string[] = [];

  setLocale('zh');
  const zhRenderer = await renderThread(timeline.items, {
    loopOverlays: {
      tasks: [],
      patrolEvents: [],
      agents: [],
      modelsByAgent: {},
      onOpenChildThread: (id) => opened.push(id),
    },
  });

  const userRows = zhRenderer.root.findAll((node) => node.type === 'div' && hasClass(node, 'row') && hasClass(node, 'user'));
  const bubbles = zhRenderer.root.findAll((node) => node.type === 'div' && hasClass(node, 'bubble'));
  const reportRows = zhRenderer.root.findAll((node) => node.type === 'div' && hasClass(node, 'child-report-note'));

  assert.equal(userRows.length, 1, 'only the real human turn may render .row.user');
  assert.equal(bubbles.length, 1, 'child-task-report wake must never render .bubble');
  assert.equal(reportRows.length, 1, 'child-task-report renders one quiet system strip');
  assert.equal(reportRows[0]!.props['data-turn'], 't-wake-1');
  assert.match(textOf(reportRows[0]!), /后台子任务回传.*Add login retry timeout.*已完成/);

  const openBtn = reportRows[0]!.find((node) => node.type === 'button' && hasClass(node, 'child-report-open'));
  await act(async () => {
    openBtn.props.onClick();
  });
  assert.deepEqual(opened, ['child-thread-1']);

  // English i18n renders localized English copy without relying on Chinese displayText
  setLocale('en');
  const enRenderer = await renderThread(timeline.items);
  const enStrip = enRenderer.root.find((node) => node.type === 'div' && hasClass(node, 'child-report-note'));
  assert.match(textOf(enStrip), /Background task update.*Add login retry timeout.*Done/);
  assert.equal(textOf(enStrip).includes('后台子任务回传'), false);

  // Multi-item batch renders collapsed and expands to list every reported task
  const multiReport: ChildTaskReport = {
    count: 2,
    items: [
      { taskId: 'task-a', title: 'Update API schema', status: 'completed', threadId: 'child-a' },
      { taskId: 'task-b', title: 'Run integration checks', status: 'failed', threadId: 'child-b' },
    ],
  };
  const multiTimeline = buildTimeline([
    ev('turn.started', { text: 'raw', childTaskReport: multiReport, userOrigin: 'hub' }, 't-multi'),
    ev('message.delta', { text: 'Schema updated; integration checks failed on port conflict.' }, 't-multi'),
    ev('turn.done', { stopReason: 'end_turn' }, 't-multi'),
  ]);
  const multiRenderer = await renderThread(multiTimeline.items);
  const toggle = multiRenderer.root.find((node) => node.type === 'button' && hasClass(node, 'child-report-line'));
  assert.equal(toggle.props['aria-expanded'], false);
  assert.equal(multiRenderer.root.findAll((node) => node.type === 'ul' && hasClass(node, 'child-report-list')).length, 0);
  await act(async () => {
    toggle.props.onClick();
  });
  assert.equal(toggle.props['aria-expanded'], true);
  const listItems = multiRenderer.root.findAll((node) => node.type === 'li' && hasClass(node, 'child-report-item'));
  assert.equal(listItems.length, 2);
  assert.match(textOf(listItems[0]!), /Update API schema.*Done/);
  assert.match(textOf(listItems[1]!), /Run integration checks.*Failed/);
});

test('silent NO_REPLY child-task-report turns are completely hidden with zero bubbles, zero work bars, and zero ruler/markdown leakage', async () => {
  const report: ChildTaskReport = {
    count: 1,
    items: [{ taskId: 'task-routine', title: 'Background log sync', status: 'idle' }],
  };

  const events: StoredEvent[] = [
    ev('turn.started', { text: 'Start monitoring', userOrigin: 'person' }, 't1', '2026-12-07T10:00:00.000Z'),
    ev('message.delta', { text: 'Monitoring enabled.' }, 't1', '2026-12-07T10:00:01.000Z'),
    ev('turn.done', { stopReason: 'end_turn' }, 't1', '2026-12-07T10:00:02.000Z'),

    // Silent turn #1: daemon-marked silent=true after reasoning + tool calls (no message.delta emitted)
    ev('turn.started', { text: '<loopx-context kind="child-task-report">...</loopx-context>', childTaskReport: report, userOrigin: 'hub' }, 't-silent-1', '2026-12-07T10:02:00.000Z'),
    ev('reasoning.delta', { text: 'Routine sync, nothing to report.' }, 't-silent-1', '2026-12-07T10:02:01.000Z'),
    ev('tool.start', { id: 'tool-1', title: 'Read summary', kind: 'read' }, 't-silent-1', '2026-12-07T10:02:02.000Z'),
    ev('tool.end', { id: 'tool-1', status: 'completed', output: 'ok' }, 't-silent-1', '2026-12-07T10:02:04.000Z'),
    ev('turn.done', { stopReason: 'end_turn', quiet: true, silent: true, silentReason: 'no_reply' }, 't-silent-1', '2026-12-07T10:02:05.000Z'),

    // Silent turn #2: literal NO_REPLY delta without silent flag on turn.done (client-side defense-in-depth)
    ev('turn.started', { text: 'raw', childTaskReport: report, userOrigin: 'hub' }, 't-silent-2', '2026-12-07T10:03:00.000Z'),
    ev('tool.start', { id: 'tool-2', title: 'Check queue', kind: 'read' }, 't-silent-2', '2026-12-07T10:03:01.000Z'),
    ev('tool.end', { id: 'tool-2', status: 'completed', output: 'empty' }, 't-silent-2', '2026-12-07T10:03:03.000Z'),
    ev('message.delta', { text: 'NO_REPLY' }, 't-silent-2', '2026-12-07T10:03:04.000Z'),
    ev('turn.done', { stopReason: 'end_turn' }, 't-silent-2', '2026-12-07T10:03:05.000Z'),
  ];

  const timeline = buildTimeline(events);
  assert.equal(timeline.running, false);
  assert.deepEqual(
    timeline.items.map((item) => `${item.kind}:${item.turnId}`),
    ['user:t1', 'assistant:t1', 'actions:t1'],
    'silent NO_REPLY turns must leave zero user/system/assistant/work/actions items',
  );
  assert.deepEqual([...turnPreviews(timeline.items).keys()], ['t1']);
  const md = toMarkdown('Main', timeline.items);
  assert.equal(md.includes('NO_REPLY'), false);
  assert.equal(md.includes('Background log sync'), false);

  const renderer = await renderThread(timeline.items);
  assert.equal(renderer.root.findAll((node) => node.type === 'div' && hasClass(node, 'work')).length, 0, 'no orphan worked-for step row');
  assert.equal(renderer.root.findAll((node) => node.type === 'div' && hasClass(node, 'child-report-note')).length, 0);
  assert.equal(textOf(renderer.root).includes('NO_REPLY'), false);
});

test('streaming anti-flicker buffers initial NO_REPLY prefix on child-task-report turns and releases immediately on real prose or error', () => {
  assert.equal(isExactChildTaskSilentReply('NO_REPLY'), true);
  assert.equal(isPendingChildTaskSilentPrefix('NO'), true);
  assert.equal(isPendingChildTaskSilentPrefix('Note'), false);

  const report: ChildTaskReport = {
    count: 1,
    items: [{ taskId: 'task-stream', title: 'Check build', status: 'completed' }],
  };

  // While streaming "N" -> "NO" -> "NO_REPLY", nothing flickers into timeline.items
  const baseEvents: StoredEvent[] = [
    ev('turn.started', { text: 'raw', childTaskReport: report, userOrigin: 'hub' }, 't-stream', '2026-12-07T10:05:00.000Z'),
  ];
  const atStart = buildTimeline(baseEvents);
  assert.equal(atStart.running, true);
  assert.equal(atStart.items.length, 0, 'in-flight child-task-report waits before confirmed prose');

  const atPrefix = buildTimeline([
    ...baseEvents,
    ev('tool.start', { id: 's-1', title: 'Check', kind: 'read' }, 't-stream', '2026-12-07T10:05:01.000Z'),
    ev('tool.end', { id: 's-1', status: 'completed' }, 't-stream', '2026-12-07T10:05:02.000Z'),
    ev('message.delta', { text: 'NO' }, 't-stream', '2026-12-07T10:05:03.000Z'),
    ev('message.delta', { text: '_REPLY' }, 't-stream', '2026-12-07T10:05:04.000Z'),
  ]);
  assert.equal(atPrefix.running, true);
  assert.equal(atPrefix.items.length, 0, 'partial or exact NO_REPLY during streaming must not flicker');

  // Once text diverges from NO_REPLY, both the quiet strip and streamed prose appear immediately
  const atDiverge = buildTimeline([
    ...baseEvents,
    ev('message.delta', { text: 'NO' }, 't-stream', '2026-12-07T10:05:03.000Z'),
    ev('message.delta', { text: 'TE: build failed on lint.' }, 't-stream', '2026-12-07T10:05:04.000Z'),
  ]);
  assert.equal(atDiverge.running, true);
  assert.deepEqual(
    atDiverge.items.map((item) => item.kind),
    ['user', 'assistant'],
  );
  const assistant = atDiverge.items.find((item) => item.kind === 'assistant');
  assert.equal(assistant?.kind === 'assistant' ? assistant.text : '', 'NOTE: build failed on lint.');

  // Errors on child-task-report turns are never swallowed
  const atError = buildTimeline([
    ...baseEvents,
    ev('turn.error', { message: 'Upstream timeout' }, 't-stream', '2026-12-07T10:05:05.000Z'),
  ]);
  assert.equal(atError.running, false);
  assert.equal(atError.items.some((item) => item.kind === 'error'), true);
});

test('ordinary user turns stay 100% unchanged even with Chinese lookalike text or literal NO_REPLY answers', async () => {
  const events: StoredEvent[] = [
    ev('turn.started', { text: '后台子任务回传：这不是系统消息', userOrigin: 'person' }, 't-user-1', '2026-12-07T10:10:00.000Z'),
    ev('message.delta', { text: 'NO_REPLY' }, 't-user-1', '2026-12-07T10:10:01.000Z'),
    ev('turn.done', { stopReason: 'end_turn' }, 't-user-1', '2026-12-07T10:10:02.000Z'),
  ];

  const timeline = buildTimeline(events);
  assert.deepEqual(
    timeline.items.map((item) => item.kind),
    ['user', 'assistant', 'actions'],
  );

  const renderer = await renderThread(timeline.items);
  const userRows = renderer.root.findAll((node) => node.type === 'div' && hasClass(node, 'row') && hasClass(node, 'user'));
  const bubbles = renderer.root.findAll((node) => node.type === 'div' && hasClass(node, 'bubble'));
  const reportRows = renderer.root.findAll((node) => node.type === 'div' && hasClass(node, 'child-report-note'));
  assert.equal(userRows.length, 1, 'ordinary user message keeps .row.user');
  assert.equal(bubbles.length, 1, 'ordinary user message keeps .bubble even if text starts with Chinese prefix');
  assert.equal(reportRows.length, 0);
  assert.match(textOf(renderer.root), /NO_REPLY/, 'ordinary user turn replying NO_REPLY stays visible');
});
