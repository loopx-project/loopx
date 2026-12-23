import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { createElement, type ComponentProps } from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { ThreadView } from '../src/components/ThreadView.js';
import { setLocale } from '../src/i18n';
import { buildTimeline, type Item, type StoredEvent } from '../src/timeline.js';

(globalThis as unknown as { React: typeof React }).React = React;

type ThreadProps = ComponentProps<typeof ThreadView>;

let seq = 1;
const ev = (type: string, data: Record<string, any> = {}, turnId: string | null = 't1'): StoredEvent => ({
  threadId: 'goal-thread', seq: seq++, turnId, type, ts: '2026-12-21T10:00:00.000Z', data,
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
    renderer = create(createElement(ThreadView, {
      items, roots: [], loadImage: async () => new Blob(), loadFile: async () => new Blob(), ...props,
    }));
  });
  renderers.push(renderer);
  return renderer;
}

const textOf = (node: ReactTestInstance): string =>
  node.children.map((child) => (typeof child === 'string' ? child : textOf(child))).join('');

const refusalEvents = () => [
  ev('turn.started', { text: 'List the open pull requests' }),
  ev('agent.notice', { text: 'Run gh pr list', readonlyRefusal: true, permission: 'read_only', proactive: true }),
  ev('turn.done', { stopReason: 'cancelled' }),
];

test('a refused Goal permission shows what was blocked and how to allow it, localized', async () => {
  const timeline = buildTimeline(refusalEvents());
  setLocale('zh');
  const zh = await renderThread(timeline.items);
  const zhLine = zh.root.findByProps({ 'data-readonly-refusal': 'true' });
  assert.match(textOf(zhLine), /已按 Goal 权限「只读」自动拒绝：Run gh pr list/);
  assert.match(textOf(zhLine), /权限选择器/);

  setLocale('en');
  const en = await renderThread(timeline.items);
  const enLine = en.root.findByProps({ 'data-readonly-refusal': 'true' });
  assert.match(textOf(enLine), /Refused by the Goal permission \(“Read only”\): Run gh pr list/);
  assert.match(textOf(enLine), /permission selector/);
});

test('an ordinary notice keeps its bell row and is not marked as a permission refusal', async () => {
  const timeline = buildTimeline([ev('agent.notice', { text: 'The draft is ready.' })]);
  setLocale('zh');
  const renderer = await renderThread(timeline.items);
  const rows = renderer.root.findAll((node) => typeof node.props.className === 'string' && node.props.className.split(/\s+/).includes('agent-notice'));
  assert.equal(rows.length, 1);
  assert.equal(rows[0].props['data-readonly-refusal'], undefined);
  assert.match(textOf(rows[0]), /通知你/);
  assert.doesNotMatch(textOf(rows[0]), /权限/);
});

test('at full access the refusal names the level but never suggests raising it', async () => {
  const timeline = buildTimeline([
    ev('turn.started', { text: 'Draft the plan' }),
    ev('agent.notice', { text: 'Run command', readonlyRefusal: true, permission: 'full_access', proactive: true }),
    ev('turn.done', { stopReason: 'cancelled' }),
  ]);
  setLocale('en');
  const en = await renderThread(timeline.items);
  const enLine = en.root.findByProps({ 'data-readonly-refusal': 'true' });
  const enText = textOf(enLine);
  assert.match(enText, /Refused by the Goal permission \(“Full access \(no sandbox\)”\): Run command/);
  assert.doesNotMatch(enText, /permission selector|raise/i);

  setLocale('zh');
  const zh = await renderThread(timeline.items);
  const zhLine = zh.root.findByProps({ 'data-readonly-refusal': 'true' });
  const zhText = textOf(zhLine);
  assert.match(zhText, /已按 Goal 权限「完全访问（无沙箱）」自动拒绝：Run command/);
  assert.doesNotMatch(zhText, /权限选择器|提升权限/);
});

test('without a known permission the refusal states the block alone and points nowhere', async () => {
  const timeline = buildTimeline([
    ev('agent.notice', { text: 'Run command', readonlyRefusal: true, proactive: true }),
    ev('turn.done', { stopReason: 'cancelled' }),
  ]);
  setLocale('en');
  const renderer = await renderThread(timeline.items);
  const line = renderer.root.findByProps({ 'data-readonly-refusal': 'true' });
  const text = textOf(line);
  assert.match(text, /Refused by the Goal permission: Run command/);
  assert.doesNotMatch(text, /permission selector|raise/i);
});
