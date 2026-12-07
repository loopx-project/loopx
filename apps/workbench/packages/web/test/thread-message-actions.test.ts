import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { createElement, type ComponentProps } from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { ThreadView } from '../src/components/ThreadView.js';
import { MessageMore } from '../src/components/MessageActions.js';
import { IconCopy, IconFork, IconMore, IconQuote } from '../src/components/icons.js';
import { t } from '../src/i18n';
import { clockLabel, type Item } from '../src/timeline.js';

(globalThis as unknown as { React: typeof React }).React = React;

type ThreadProps = ComponentProps<typeof ThreadView>;
const AT = '2026-12-05T10:08:00Z';

/** One finished turn: the question, the answer, and the action bar that stands under the answer. */
const turn = (turnId: string, text: string, at = AT): Item[] => [
  { kind: 'user', key: `user-${turnId}`, turnId, text: `question ${turnId}`, images: [] },
  { kind: 'assistant', key: `assistant-${turnId}`, turnId, text, done: true },
  { kind: 'actions', key: `actions-${turnId}`, turnId, text, at },
];

const renderers: ReactTestRenderer[] = [];
test.afterEach(async () => { for (const renderer of renderers.splice(0)) await act(async () => renderer.unmount()); });

async function render(items: Item[], props: Partial<ThreadProps> = {}): Promise<ReactTestRenderer> {
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(createElement(ThreadView, { items, roots: [], loadImage: async () => new Blob(), loadFile: async () => new Blob(), ...props }));
  });
  renderers.push(renderer);
  return renderer;
}

const isActionsRow = (node: ReactTestInstance) => node.type === 'div' && node.props.className === 'row message-actions';
const actionRows = (renderer: ReactTestRenderer) => renderer.root.findAll(isActionsRow);
const buttonLabels = (row: ReactTestInstance) => Array.from(row.findAllByType('button'), (button) => button.props['aria-label']);
const button = (row: ReactTestInstance, label: string) => row.find((node) => node.type === 'button' && node.props['aria-label'] === label);
const click = async (node: ReactTestInstance) => { await act(async () => { node.props.onClick(); }); };

test('the bar under an assistant answer carries copy, quote, fork, more and the time, in the original order', async () => {
  const renderer = await render(turn('t1', 'Done.'), { historyThreadId: 'thread-1', onQuote: () => {}, onFork: () => {} });
  const rows = actionRows(renderer);
  assert.equal(rows.length, 1, 'one bar per answer');
  const [row] = rows;
  assert.deepEqual(buttonLabels(row), [t('view.copyAnswer'), t('references.quote'), t('sidebar.fork'), t('messageActions.more')]);
  // As in the original: CopyButton, a bare quote button, a bare fork button, the More popover, then the time.
  const parts = row.children.filter((child): child is ReactTestInstance => typeof child !== 'string');
  assert.equal(parts.length, 5);
  const [copy, quote, fork, more, time] = parts;
  assert.equal(typeof copy.type, 'function', 'copy is the shared CopyButton');
  assert.equal(copy.findByType('button').props['aria-label'], t('view.copyAnswer'));
  assert.equal(quote.type, 'button');
  assert.equal(fork.type, 'button');
  assert.equal(more.type, MessageMore);
  assert.equal(time.type, 'time');
  // The icons are the ones the original bar drew.
  assert.equal(row.findAllByType(IconCopy).length, 1);
  assert.equal(row.findAllByType(IconQuote).length, 1);
  assert.equal(row.findAllByType(IconFork).length, 1);
  assert.equal(row.findAllByType(IconMore).length, 1);
  assert.equal(button(row, t('sidebar.fork')).props.title, t('view.forkLast'), 'the last answer forks the whole thread');
  assert.equal(time.props.className, 'message-time');
  assert.equal(time.props.dateTime, AT);
  assert.equal(time.children.join(''), clockLabel(AT));
});

test('quote and fork reach the handlers the way the original bar did', async () => {
  const quoted: unknown[][] = [];
  const forked: unknown[][] = [];
  const renderer = await render(turn('t1', 'Done.'), { historyThreadId: 'thread-1', onQuote: (...args) => { quoted.push(args); }, onFork: (...args) => { forked.push(args); } });
  const [row] = actionRows(renderer);
  await click(button(row, t('references.quote')));
  await click(button(row, t('sidebar.fork')));
  assert.deepEqual(quoted, [['Done.', 't1', 'thread-1']]);
  assert.deepEqual(forked, [[undefined]], 'forking the last answer copies the thread');
});

test('an earlier answer forks from its own turn only when any turn may be forked', async () => {
  const items = [...turn('t1', 'First.'), ...turn('t2', 'Second.')];
  const forked: unknown[][] = [];
  const onFork: NonNullable<ThreadProps['onFork']> = (...args) => { forked.push(args); };

  const lastOnly = await render(items, { onFork });
  let rows = actionRows(lastOnly);
  assert.equal(rows.length, 2);
  assert.equal(rows[0].findAll((node) => node.type === 'button' && node.props['aria-label'] === t('sidebar.fork')).length, 0, 'an earlier answer has no fork');
  assert.deepEqual(buttonLabels(rows[0]), [t('view.copyAnswer'), t('messageActions.more')]);
  assert.ok(button(rows[1], t('sidebar.fork')), 'the last answer still forks');

  const anyTurn = await render(items, { onFork, forkAnyTurn: true });
  rows = actionRows(anyTurn);
  const fork = button(rows[0], t('sidebar.fork'));
  assert.ok(fork, 'with forkAnyTurn every answer forks');
  assert.equal(fork.props.title, t('view.forkHere'), 'an earlier answer forks from its own turn');
  await click(fork);
  assert.deepEqual(forked, [['t1']]);
});

test('without quote or fork handlers the bar keeps copy, more and the time; inline actions take the original button slot', async () => {
  const bare = await render(turn('t1', 'Done.'));
  let [row] = actionRows(bare);
  assert.deepEqual(buttonLabels(row), [t('view.copyAnswer'), t('messageActions.more')]);
  assert.equal(row.findByType('time').props.dateTime, AT, 'the time does not depend on the handlers');

  const withContext = await render(turn('t1', 'Done.'), { onQuote: () => {}, onFork: () => {}, onMessageContext: async () => {} });
  [row] = actionRows(withContext);
  assert.deepEqual(buttonLabels(row), [t('view.copyAnswer'), t('references.quote'), t('messageActions.context'), t('sidebar.fork'), t('messageActions.more')]);
  const context = button(row, t('messageActions.context'));
  assert.equal(context.parent?.props.className, 'message-action-control', 'inline actions use the shared MessageActionButton');
  assert.equal(row.findByType('time').props.dateTime, AT);
});

test('the more menu lists the whole message action set, with no second fork inside', async () => {
  const renderer = await render(turn('t1', 'Done.'), { historyThreadId: 'thread-1', onQuote: () => {}, onFork: () => {} });
  const [row] = actionRows(renderer);
  const more = row.findByType(MessageMore);
  assert.deepEqual(Array.from(more.props.actions, (action: { key: string }) => action.key), ['copy', 'copyQuote', 'quote', 'select']);
});
