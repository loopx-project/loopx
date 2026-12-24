import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { linkTarget } from '../src/paths.js';
import { MARKDOWN_HTML_SCHEMA } from '../src/markdown-html.js';
import { buildEntityLinkIndex, entityLinks } from '../src/markdown-links.js';
import { EntityMarkdown, FileLinkJump, type EntityTarget } from '../src/components/EntityMarkdown.js';
import { EntityDetailDrawer } from '../src/components/EntityDetailDrawer.js';
import { ApiError, type AgentInfo, type Api, type StewardTaskRecord } from '../src/api.js';
import { resetPathPresence, type PathKind } from '../src/path-presence.js';
import { t } from '../src/i18n/index.js';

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

test('EntityMarkdown renders clickable file links for file:// and relative paths and dispatches by file kind', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const textOpened: string[] = [];
  const fileOpened: string[] = [];
  const previewOpened: string[] = [];

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      createElement(
        FileLinkJump.Provider,
        {
          value: {
            openText: async (p) => { textOpened.push(p); },
            openFile: async (p) => { fileOpened.push(p); },
            openPreview: (p) => { previewOpened.push(p); },
          },
        },
        createElement(EntityMarkdown, {
          text: [
            '[代码](file:///repo/src/app.ts:12)',
            '[说明](docs/notes.md)',
            '[截图](shots/ui.png)',
            '[页面](dist/index.html)',
            '[HTML行](dist/index.html:4)',
          ].join(' '),
        }),
      ),
    );
  });

  const links = renderer.root.findAllByProps({ className: 'file-link' });
  assert.equal(links.length, 5);

  const clickEvent = () => ({ preventDefault() {}, currentTarget: { focus() {} } });
  await act(async () => {
    links[0]!.props.onClick(clickEvent());
    links[1]!.props.onKeyDown({ key: 'Enter', preventDefault() {} });
    links[2]!.props.onKeyDown({ key: ' ', preventDefault() {} });
    links[3]!.props.onClick(clickEvent());
    links[4]!.props.onClick(clickEvent());
  });

  assert.deepEqual(textOpened, ['/repo/src/app.ts:12', 'docs/notes.md', 'dist/index.html:4']);
  assert.deepEqual(fileOpened, ['shots/ui.png']);
  assert.deepEqual(previewOpened, ['dist/index.html']);
  renderer.unmount();
});

test('EntityMarkdown file links fall back to copy + status note on failure or missing provider and clear timer on unmount', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const prevWindow = (globalThis as { window?: unknown }).window;
  const prevDocument = (globalThis as { document?: unknown }).document;
  const prevNavigator = (globalThis as { navigator?: unknown }).navigator;
  const prevSetTimeout = globalThis.setTimeout;
  const prevClearTimeout = globalThis.clearTimeout;
  const copied: string[] = [];
  const clearedTimers: unknown[] = [];
  let timerSeq = 1;
  const timers = new Map<number, () => void>();

  Object.defineProperty(globalThis, 'window', { configurable: true, value: { isSecureContext: true } });
  Object.defineProperty(globalThis, 'document', { configurable: true, value: {} });
  Object.defineProperty(globalThis, 'navigator', {
    configurable: true,
    value: { clipboard: { writeText: async (text: string) => { copied.push(text); } } },
  });
  globalThis.setTimeout = ((fn: () => void) => {
    const id = timerSeq++;
    timers.set(id, fn);
    return id as unknown as ReturnType<typeof setTimeout>;
  }) as typeof setTimeout;
  globalThis.clearTimeout = ((id: unknown) => {
    clearedTimers.push(id);
    timers.delete(id as number);
  }) as typeof clearTimeout;

  try {
    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = create(createElement(EntityMarkdown, { text: '[无提供方](missing/a.md)' }));
    });
    await act(async () => {
      renderer.root.findByProps({ className: 'file-link' }).props.onClick({ preventDefault() {}, currentTarget: { focus() {} } });
    });
    assert.deepEqual(copied, ['missing/a.md']);
    assert.equal(renderer.root.findByProps({ className: 'file-link-note' }).children[0], t('view.pathCopied'));
    assert.equal(timers.size, 1);
    await act(async () => {
      renderer.unmount();
    });
    assert.equal(clearedTimers.length, 1);
    assert.equal(timers.size, 0);

    // 404 rejection shows missing-copied status note
    copied.length = 0;
    await act(async () => {
      renderer = create(
        createElement(EntityMarkdown, {
          text: '[找不到](file:///nope/missing.txt)',
          onOpenFile: async () => { throw new ApiError('not found', {}, 404); },
        }),
      );
    });
    await act(async () => {
      renderer.root.findByProps({ className: 'file-link' }).props.onClick({ preventDefault() {}, currentTarget: { focus() {} } });
    });
    assert.deepEqual(copied, ['/nope/missing.txt']);
    const note404 = renderer.root.findByProps({ className: 'file-link-note' });
    assert.equal(note404.props.role, 'status');
    assert.equal(note404.children[0], t('view.missingCopied'));
    await act(async () => {
      renderer.unmount();
    });

    // Non-404 rejection shows generic no-preview-copied status note
    copied.length = 0;
    await act(async () => {
      renderer = create(
        createElement(EntityMarkdown, {
          text: '[失败](file:///err/file.txt)',
          onOpenFile: async () => { throw new Error('boom'); },
        }),
      );
    });
    await act(async () => {
      renderer.root.findByProps({ className: 'file-link' }).props.onClick({ preventDefault() {}, currentTarget: { focus() {} } });
    });
    assert.deepEqual(copied, ['/err/file.txt']);
    assert.equal(renderer.root.findByProps({ className: 'file-link-note' }).children[0], t('view.noPreviewCopied'));
    await act(async () => {
      renderer.unmount();
    });
  } finally {
    globalThis.setTimeout = prevSetTimeout;
    globalThis.clearTimeout = prevClearTimeout;
    if (prevWindow === undefined) delete (globalThis as { window?: unknown }).window;
    else Object.defineProperty(globalThis, 'window', { configurable: true, value: prevWindow });
    if (prevDocument === undefined) delete (globalThis as { document?: unknown }).document;
    else Object.defineProperty(globalThis, 'document', { configurable: true, value: prevDocument });
    if (prevNavigator === undefined) delete (globalThis as { navigator?: unknown }).navigator;
    else Object.defineProperty(globalThis, 'navigator', { configurable: true, value: prevNavigator });
  }
});

test('EntityMarkdown auto-links bare paths via FileLinkJump.paths, skips missing/fenced paths, and suppresses probing while done=false', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  resetPathPresence();
  const askedBatches: string[][] = [];
  const textOpened: string[] = [];
  const known = new Map<string, PathKind>([
    ['scripts/run_ui_rsi_suite.mjs', 'file'],
    ['styles.css', 'file'],
    ['sidebar.spec.mjs', 'file'],
    ['missing/ghost.ts', 'missing'],
    ['secret/denied.ts', 'denied'],
  ]);
  const paths = {
    scope: 'host-a\nthread-1',
    ask: async (list: string[]) => {
      askedBatches.push(list);
      return list.map(path => ({ path, kind: known.get(path) ?? 'missing' }));
    },
  };
  const message = [
    '已更新 scripts/run_ui_rsi_suite.mjs 和 `styles.css` 与 `sidebar.spec.mjs`，',
    '跳过 missing/ghost.ts 和 secret/denied.ts。',
    '',
    '```txt',
    '`fenced.css`',
    '```',
  ].join('\n');

  try {
    // Streaming (done=false): must NEVER probe paths or render bare-path links
    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = create(
        createElement(
          FileLinkJump.Provider,
          { value: { openText: async (p) => { textOpened.push(p); }, paths } },
          createElement(EntityMarkdown, { text: message, done: false }),
        ),
      );
    });
    await new Promise(resolve => setTimeout(resolve, 90));
    assert.equal(askedBatches.length, 0, 'done=false must never call paths.ask');
    assert.equal(renderer.root.findAllByProps({ className: 'file-link' }).length, 0);
    await act(async () => { renderer.unmount(); });

    // Completed (done=true default): probes once, links existing bare & inline-code filenames, skips missing/denied/fenced
    await act(async () => {
      renderer = create(
        createElement(
          FileLinkJump.Provider,
          { value: { openText: async (p) => { textOpened.push(p); }, paths } },
          createElement(EntityMarkdown, { text: message }),
        ),
      );
    });
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 100));
    });
    assert.equal(askedBatches.length, 1);
    assert.ok(askedBatches[0]!.includes('scripts/run_ui_rsi_suite.mjs'));
    assert.ok(askedBatches[0]!.includes('styles.css'));
    assert.ok(askedBatches[0]!.includes('sidebar.spec.mjs'));
    assert.ok(!askedBatches[0]!.includes('fenced.css'), 'fenced code spans must not be probed');

    const links = renderer.root.findAllByProps({ className: 'file-link' });
    assert.equal(links.length, 3);
    const clickEvent = () => ({ preventDefault() {}, currentTarget: { focus() {} } });
    await act(async () => {
      links[0]!.props.onClick(clickEvent());
      links[1]!.props.onClick(clickEvent());
      links[2]!.props.onClick(clickEvent());
    });
    assert.deepEqual(textOpened, ['scripts/run_ui_rsi_suite.mjs', 'styles.css', 'sidebar.spec.mjs']);
    await act(async () => { renderer.unmount(); });
  } finally {
    resetPathPresence();
  }
});
