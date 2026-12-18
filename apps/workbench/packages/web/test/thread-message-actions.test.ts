import { test } from 'node:test';
import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { createElement, type ComponentProps } from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { ThreadView } from '../src/components/ThreadView.js';
import { Menu, type MenuEntry } from '../src/components/Menu.js';
import { MessageMore } from '../src/components/MessageActions.js';
import type { AgentInfo, Thread } from '../src/api.js';
import { IconCopy, IconFork, IconMore, IconQuote } from '../src/components/icons.js';
import { t } from '../src/i18n';
import { clockLabel, type Item } from '../src/timeline.js';

registerHooks({
  load(url, context, next) {
    if (url.endsWith('.svg') || url.endsWith('.css')) {
      return { format: 'module', source: 'export default ""', shortCircuit: true };
    }
    return next(url, context);
  },
});

const { isGoalMainConversationThread, useThreadActions } = await import('../src/components/ThreadActions.js');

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

function makeThread(overrides: Partial<Thread> & { id: string; title: string }): Thread {
  return {
    agent: 'codex',
    cwd: '/tmp/repo',
    cwdReal: '/tmp/repo',
    agentSessionId: 'sess-1',
    status: 'idle',
    pinned: false,
    permissionMode: 'auto_edit',
    model: null,
    effort: null,
    archivedAt: null,
    sectionId: null,
    forkedFrom: null,
    unread: false,
    preview: null,
    terminalActivity: false,
    waiting: false,
    queued: [],
    resumeCommand: null,
    createdAt: '2026-12-08T01:00:00Z',
    updatedAt: '2026-12-08T01:00:00Z',
    ...overrides,
  };
}

const CAPABLE_AGENT: AgentInfo = {
  id: 'codex',
  label: 'Codex',
  available: true,
  capabilities: {
    resume: true,
    approvals: true,
    permissionModes: ['ask', 'auto_edit', 'full_access'],
    effortLevels: [],
    images: false,
    deleteSession: false,
    history: true,
    quota: false,
    fork: true,
    forkAt: true,
    forkInto: false,
  },
};

test('isGoalMainConversationThread relies strictly on typed Goal bindings and never thread titles', () => {
  const boundViaLoopx = makeThread({
    id: 'th-goal-1',
    title: 'Plain title',
    loopx: {
      goalId: 'goal-1',
      goalAgentId: 'codex',
      managedAgentId: null,
      goalInstanceId: null,
      workspace: '/tmp/repo',
      permission: 'workspace_auto',
    },
  });
  const boundViaInfo = makeThread({
    id: 'th-goal-2',
    title: 'Another plain title',
    loopxInfo: { goalId: 'goal-2', goalTitle: 'Goal 2', basis: 'workbench', source: 'launch' },
  });
  const boundViaMissingInfo = makeThread({
    id: 'th-stale-goal',
    title: 'Missing goal',
    loopxInfo: { goalId: 'goal-old', goalTitle: 'Old', missing: true, basis: 'workbench', source: 'launch' },
  });
  const ordinaryWithLookalikeTitle = makeThread({
    id: 'th-coding-1',
    title: 'LoopX 管家 · Goal 主对话 调试子线程',
  });
  const boundViaSet = makeThread({ id: 'th-goal-set', title: 'Set-bound main' });

  assert.equal(isGoalMainConversationThread(boundViaLoopx), true);
  assert.equal(isGoalMainConversationThread(boundViaInfo), true);
  assert.equal(isGoalMainConversationThread(boundViaMissingInfo), false);
  assert.equal(isGoalMainConversationThread(ordinaryWithLookalikeTitle), false, 'title substrings must never classify a Goal main conversation');
  assert.equal(isGoalMainConversationThread(boundViaSet, new Set(['th-goal-set'])), true);
});

test('ThreadView hides fork/handoff/assistant on Goal main conversations while keeping copy/quote/context/time, and keeps all actions on ordinary coding threads', async () => {
  // Goal main conversation wiring: onFork, forkAnyTurn, onHandoff, onHandToAssistant omitted.
  const goalMain = await render(turn('t1', 'Goal update.'), {
    historyThreadId: 'th-goal-main',
    onQuote: () => {},
    onMessageContext: async () => {},
  });
  const [goalRow] = actionRows(goalMain);
  assert.deepEqual(buttonLabels(goalRow), [
    t('view.copyAnswer'),
    t('references.quote'),
    t('messageActions.context'),
    t('messageActions.more'),
  ]);
  assert.equal(goalRow.findAllByType(IconFork).length, 0);
  const goalMoreKeys = Array.from(goalRow.findByType(MessageMore).props.actions, (a: { key: string }) => a.key);
  assert.equal(goalMoreKeys.includes('handoff'), false);
  assert.equal(goalMoreKeys.includes('assistant'), false);
  assert.ok(goalMoreKeys.includes('copy') && goalMoreKeys.includes('quote') && goalMoreKeys.includes('context'));
  assert.equal(goalRow.findByType('time').props.dateTime, AT);

  // Ordinary coding sub-thread wiring: keeps fork, handoff and hand-to-assistant intact.
  const ordinary = await render(turn('t1', 'Patch ready.'), {
    historyThreadId: 'th-coding',
    onQuote: () => {},
    onMessageContext: async () => {},
    onFork: () => {},
    forkAnyTurn: true,
    onHandoff: () => {},
    onHandToAssistant: async () => {},
  });
  const [ordRow] = actionRows(ordinary);
  assert.deepEqual(buttonLabels(ordRow), [
    t('view.copyAnswer'),
    t('references.quote'),
    t('messageActions.assistant'),
    t('messageActions.context'),
    t('sidebar.fork'),
    t('messageActions.more'),
  ]);
  const ordMoreKeys = Array.from(ordRow.findByType(MessageMore).props.actions, (a: { key: string }) => a.key);
  assert.ok(ordMoreKeys.includes('handoff'));
  assert.ok(ordMoreKeys.includes('assistant'));
});

test('useThreadActions hides fork/handoff/fork-tag from list and page menus on Goal main threads while preserving rename/pin/archive and keeping ordinary threads unchanged', async () => {
  let actionsApi!: ReturnType<typeof useThreadActions>;
  let latestLayer: React.ReactNode = null;
  let handoffOpened = 0;
  function Harness() {
    actionsApi = useThreadActions({
      api: null,
      agents: [CAPABLE_AGENT],
      sections: [],
      todos: [],
      onTodosChange: () => {},
      onThreadChange: () => {},
      onThreadRemove: () => {},
      onThreadOpen: () => {},
      onMarkedUnread: () => {},
      onSectionsChange: () => {},
      onOpenTerminal: () => {},
      onOpenFiles: () => {},
      onError: () => {},
      onBusy: () => {},
      onArchived: () => {},
      markdownOf: async () => '',
      onOpenHandoff: () => { handoffOpened++; },
    });
    latestLayer = actionsApi.layer;
    return null;
  }

  let renderer!: ReactTestRenderer;
  await act(async () => { renderer = create(createElement(Harness)); });
  renderers.push(renderer);

  const menuIds = () => {
    const fragment = latestLayer as React.ReactElement<{ children: React.ReactNode[] }>;
    const menuEl = fragment.props.children.find(
      (child): child is React.ReactElement<{ items: MenuEntry[] }> =>
        React.isValidElement(child) && child.type === Menu,
    );
    assert.ok(menuEl, 'Menu element must be rendered in ThreadActions layer');
    return menuEl.props.items
      .filter((entry): entry is Exclude<MenuEntry, 'separator'> => entry !== 'separator')
      .map(entry => entry.id);
  };

  const goalMainThread = makeThread({
    id: 'th-goal-main',
    title: 'Main Goal',
    forkGroup: 'legacy-group',
    loopxInfo: { goalId: 'g-1', goalTitle: 'Main Goal', basis: 'workbench', source: 'launch' },
  });
  const ordinaryThread = makeThread({
    id: 'th-ordinary',
    title: 'LoopX 管家 coding subthread',
    forkGroup: 'grp-1',
  });

  // Goal main thread sidebar context menu
  await act(async () => { actionsApi.openThreadMenu(goalMainThread, 10, 10); });
  const goalListIds = menuIds();
  assert.equal(goalListIds.includes('fork'), false);
  assert.equal(goalListIds.includes('handoff'), false);
  assert.equal(goalListIds.includes('fork-tag'), false);
  assert.equal(goalListIds.includes('fork-promote'), false);
  assert.ok(goalListIds.includes('rename') && goalListIds.includes('pin') && goalListIds.includes('archive'));

  // Goal main thread header page menu
  await act(async () => { actionsApi.openPageMenu(goalMainThread, 10, 10); });
  const goalPageIds = menuIds();
  assert.equal(goalPageIds.includes('fork'), false);
  assert.equal(goalPageIds.includes('handoff'), false);
  assert.ok(goalPageIds.includes('rename') && goalPageIds.includes('pin') && goalPageIds.includes('archive'));

  // Defensive run() guard on Goal main thread
  await act(async () => {
    actionsApi.run('fork', goalMainThread);
    actionsApi.run('handoff', goalMainThread);
  });
  assert.equal(handoffOpened, 0);

  // Ordinary coding thread sidebar context menu & header page menu remain unchanged
  await act(async () => { actionsApi.openThreadMenu(ordinaryThread, 10, 10); });
  const ordListIds = menuIds();
  assert.ok(ordListIds.includes('fork'));
  assert.ok(ordListIds.includes('handoff'));
  assert.ok(ordListIds.includes('fork-tag'));

  await act(async () => { actionsApi.openPageMenu(ordinaryThread, 10, 10); });
  const ordPageIds = menuIds();
  assert.ok(ordPageIds.includes('fork'));
  assert.ok(ordPageIds.includes('handoff'));
});

test('useThreadActions offers a zero-footprint direct entry to main-screen employee conversations only for active bound managed Goals', async () => {
  let actionsApi!: ReturnType<typeof useThreadActions>;
  let latestLayer: React.ReactNode = null;
  const openedGoals: string[] = [];
  function Harness() {
    actionsApi = useThreadActions({
      api: null,
      agents: [CAPABLE_AGENT],
      sections: [],
      todos: [],
      onTodosChange: () => {},
      onThreadChange: () => {},
      onThreadRemove: () => {},
      onThreadOpen: () => {},
      onMarkedUnread: () => {},
      onSectionsChange: () => {},
      onOpenTerminal: () => {},
      onOpenFiles: () => {},
      onError: () => {},
      onBusy: () => {},
      onArchived: () => {},
      markdownOf: async () => '',
      managedGoalIdOf: (thread) => (thread.loopxInfo?.goalId === 'g-active-managed' ? 'g-active-managed' : null),
      onOpenManagedConversations: (goalId) => { openedGoals.push(goalId); },
    });
    latestLayer = actionsApi.layer;
    return null;
  }

  let renderer!: ReactTestRenderer;
  await act(async () => { renderer = create(createElement(Harness)); });
  renderers.push(renderer);

  const menuEntries = () => {
    const fragment = latestLayer as React.ReactElement<{ children: React.ReactNode[] }>;
    const menuEl = fragment.props.children.find(
      (child): child is React.ReactElement<{ items: MenuEntry[] }> =>
        React.isValidElement(child) && child.type === Menu,
    );
    assert.ok(menuEl);
    return menuEl.props.items.filter((entry): entry is Exclude<MenuEntry, 'separator'> => entry !== 'separator');
  };

  const managedLoop = makeThread({
    id: 'th-managed',
    title: 'Managed release loop',
    loopxInfo: { goalId: 'g-active-managed', goalTitle: 'Managed release loop', basis: 'core', source: 'binding' },
  });
  const plainLoop = makeThread({
    id: 'th-unmanaged',
    title: 'No registered agent loop',
    loopxInfo: { goalId: 'g-no-agents', goalTitle: 'No registered agent loop', basis: 'core', source: 'binding' },
  });
  const archivedLoop = makeThread({
    id: 'th-archived',
    title: 'Archived managed loop',
    archivedAt: '2026-12-01T00:00:00Z',
    loopxInfo: { goalId: 'g-active-managed', goalTitle: 'Archived managed loop', basis: 'core', source: 'binding' },
  });

  // Sidebar row menu exposes the direct entry and routes to openGoal(goalId, 'conversations').
  await act(async () => { actionsApi.openThreadMenu(managedLoop, 10, 10); });
  const listShortcut = menuEntries().find((item) => item.id === 'goal-conversations');
  assert.ok(listShortcut, 'active managed Goal thread exposes sidebar menu shortcut');
  assert.equal(listShortcut.label, t('loopx.original.openInMain'));
  listShortcut.onSelect?.();
  assert.deepEqual(openedGoals, ['g-active-managed']);

  // Page header menu also exposes the shortcut.
  await act(async () => { actionsApi.openPageMenu(managedLoop, 10, 10); });
  const pageShortcut = menuEntries().find((item) => item.id === 'goal-conversations');
  assert.ok(pageShortcut, 'active managed Goal thread exposes page menu shortcut');
  pageShortcut.onSelect?.();
  assert.deepEqual(openedGoals, ['g-active-managed', 'g-active-managed']);

  // Unmanaged Goal thread and archived thread omit the shortcut.
  await act(async () => { actionsApi.openThreadMenu(plainLoop, 10, 10); });
  assert.equal(menuEntries().some((item) => item.id === 'goal-conversations'), false);
  await act(async () => { actionsApi.openThreadMenu(archivedLoop, 10, 10); });
  assert.equal(menuEntries().some((item) => item.id === 'goal-conversations'), false);
});
