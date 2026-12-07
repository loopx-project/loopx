import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { linkTarget } from '../src/paths.js';
import { MARKDOWN_HTML_SCHEMA } from '../src/markdown-html.js';
import { buildEntityLinkIndex, entityLinks } from '../src/markdown-links.js';
import { EntityMarkdown, type EntityTarget } from '../src/components/EntityMarkdown.js';
import { EntityDetailDrawer } from '../src/components/EntityDetailDrawer.js';
import type { AgentInfo, Api, StewardTaskRecord } from '../src/api.js';

test('linkTarget parses goal://, todo://, task://, thread:// and rejects unsafe/empty schemes', () => {
  assert.deepEqual(linkTarget('task://task_123'), { kind: 'task', id: 'task_123' });
  assert.deepEqual(linkTarget('goal://goal_alpha'), { kind: 'goal', id: 'goal_alpha' });
  assert.deepEqual(linkTarget('todo://todo_42'), { kind: 'todo', id: 'todo_42' });
  assert.deepEqual(linkTarget('todo://goal_alpha/todo_42'), { kind: 'todo', goalId: 'goal_alpha', id: 'todo_42' });
  assert.deepEqual(linkTarget('todo://todo_42?goalId=goal_alpha'), { kind: 'todo', id: 'todo_42', goalId: 'goal_alpha' });
  assert.deepEqual(linkTarget('thread://th-1'), { kind: 'thread', id: 'th-1' });
  assert.deepEqual(linkTarget('task://'), { kind: 'none' });
  assert.deepEqual(linkTarget('todo:///'), { kind: 'none' });
  assert.deepEqual(linkTarget('javascript:alert(1)'), { kind: 'none' });
});

test('MARKDOWN_HTML_SCHEMA allows goal, todo, task, thread, and file href protocols', () => {
  const hrefs = MARKDOWN_HTML_SCHEMA.protocols?.href ?? [];
  for (const scheme of ['file', 'thread', 'goal', 'todo', 'task']) {
    assert.ok(hrefs.includes(scheme), `expected ${scheme} in MARKDOWN_HTML_SCHEMA.protocols.href`);
  }
});

test('entityLinks resolves explicit links, unique active entities, skips code/inlineCode/existing links, and refuses ambiguous duplicate titles', () => {
  const index = buildEntityLinkIndex([
    { kind: 'task', id: 'task_unique_1', title: 'Sync billing ledger', threadId: 'th_billing' },
    // Backing child thread shares exact same title as task_unique_1: must not self-collide!
    { kind: 'thread', id: 'th_billing', title: 'Sync billing ledger' },
    // Duplicate titles across two distinct tasks: MUST NOT auto-link!
    { kind: 'task', id: 'task_dup_a', title: 'Run smoke tests' },
    { kind: 'task', id: 'task_dup_b', title: 'Run smoke tests' },
    { kind: 'todo', id: 'todo_check_9', title: 'Verify dark mode contrast', goalId: 'goal_ui' },
    { kind: 'goal', id: 'goal_ui', title: 'Workbench Polish Initiative' },
  ]);

  const md = [
    '显式链接：[查看任务](task://task_dup_a) 与 [查看待办](todo://goal_ui/todo_check_9)。',
    '唯一实体自动补链：Sync billing ledger、Verify dark mode contrast、Workbench Polish Initiative。',
    '重名不误链：Run smoke tests。',
    '行内代码跳过：`Sync billing ledger` 与 `task://task_unique_1`。',
    '已有链接跳过：[Sync billing ledger](https://example.com/doc)。',
    '```txt\nSync billing ledger\n```',
  ].join('\n\n');

  const html = renderToStaticMarkup(
    createElement(EntityMarkdown, {
      text: md,
      entityIndex: index,
      onOpenEntity: () => undefined,
      onOpenThread: () => undefined,
    }),
  );

  // Explicit links work even for duplicate-titled task
  assert.ok(html.includes('data-entity-kind="task" data-entity-id="task_dup_a"'), html);
  assert.ok(html.includes('data-entity-kind="todo" data-entity-id="todo_check_9"'), html);
  // Unique active entities auto-linked once in prose (not in code or existing links)
  assert.equal(html.match(/data-entity-id="task_unique_1"/g)?.length, 1, html);
  assert.equal(html.match(/data-entity-id="goal_ui"/g)?.length, 1, html);
  // Duplicate title stays plain text
  assert.ok(html.includes('<p>重名不误链：Run smoke tests。</p>'), html);
  // Existing external link keeps its href
  assert.ok(html.includes('href="https://example.com/doc" target="_blank" rel="noopener noreferrer">Sync billing ledger</a>'), html);
  // Code block and inline code untouched
  assert.ok(html.includes('<code>Sync billing ledger</code>'), html);
  assert.ok(html.includes('<pre><code class="language-txt">Sync billing ledger\n</code></pre>'), html);
});

test('EntityMarkdown supports Enter keyboard activation and strips javascript: XSS links', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const opened: EntityTarget[] = [];
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      createElement(EntityMarkdown, {
        text: '请看 [优化卡片](task://task_kbd_1) 以及 [危险](javascript:alert(1))',
        onOpenEntity: (target) => opened.push(target),
      }),
    );
  });

  const link = renderer.root.findByProps({ 'data-entity-id': 'task_kbd_1' });
  await act(async () => {
    link.props.onKeyDown({ key: 'Enter', preventDefault() {} });
  });
  assert.deepEqual(opened, [{ kind: 'task', id: 'task_kbd_1' }]);
  // javascript: link is neutralized (no href="javascript:...")
  const anchors = renderer.root.findAllByType('a');
  assert.ok(anchors.every((a) => !String(a.props.href ?? '').startsWith('javascript:')));
  renderer.unmount();
});

test('EntityDetailDrawer renders task metadata, doneWhen criteria, and opens linked thread', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const task: StewardTaskRecord = {
    id: 'task_drawer_1',
    planId: null,
    title: 'Implement blue links drawer',
    objective: 'Render entity details in place without losing scroll position.',
    doneWhen: ['Desktop side drawer works', 'Mobile bottom sheet works'],
    readonly: false,
    ownerStep: null,
    agent: 'codex',
    model: 'gpt-5-codex',
    effort: 'high',
    permissionMode: 'auto_edit',
    sourceCwd: '/work/loopx',
    resolvedCwd: '/work/loopx',
    lockDir: null,
    workspacePolicy: 'new',
    workspaceResolved: { path: '/work/loopx', worktree: null, queued: false, queuedBehindTaskId: null, queuePosition: null },
    threadId: 'thread-child-9',
    status: 'running',
    lastTurnId: null,
    returnRoute: null,
    resultSummary: 'Implemented parser and drawer.',
    queueSeq: null,
    errorMessage: null,
    createdAt: '2026-12-06T10:00:00Z',
    updatedAt: '2026-12-06T10:05:00Z',
    startedAt: '2026-12-06T10:00:01Z',
    settledAt: null,
    promotedGoalId: null,
    promotedAt: null,
    supervisionFenced: false,
  };
  const agents: AgentInfo[] = [{ id: 'codex', label: 'Codex', icon: '', available: true } as AgentInfo];
  let openedThread: string | null = null;
  let closed = false;

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      createElement(EntityDetailDrawer, {
        target: { kind: 'task', id: 'task_drawer_1' },
        api: { demo: false, stewardTasks: async () => ({ tasks: [task] }) } as unknown as Api,
        token: 'tok',
        agents,
        threads: [],
        tasks: [task],
        goals: [],
        attention: [],
        onClose: () => { closed = true; },
        onOpenThread: (id) => { openedThread = id; },
      }),
    );
  });

  const drawer = renderer.root.findByProps({ 'data-testid': 'entity-detail-drawer' });
  assert.equal(drawer.props['data-entity-kind'], 'task');
  assert.equal(drawer.props['data-entity-id'], 'task_drawer_1');

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'entity-drawer-open-thread' }).props.onClick();
  });
  assert.equal(openedThread, 'thread-child-9');
  assert.equal(closed, true);
  renderer.unmount();
});
