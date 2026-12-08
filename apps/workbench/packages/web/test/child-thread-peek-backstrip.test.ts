import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { test } from 'node:test';
import * as React from 'react';
import { createElement, useEffect, useState } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import type { Api, StewardSurfaceSnapshot, Thread } from '../src/api.js';
import { setLocale, t } from '../src/i18n/index.js';
import { threadProjectName } from '../src/projects.js';
import { projectDir } from '../src/sidebar.js';

(globalThis as unknown as { React: typeof React }).React = React;
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

registerHooks({
  load(url, context, next) {
    if (url.endsWith('.css')) return { format: 'module', source: '', shortCircuit: true };
    if (url.endsWith('.svg')) return { format: 'module', source: 'export default "icon.svg"', shortCircuit: true };
    return next(url, context);
  },
});

const { BackStrip } = await import('../src/components/BackStrip.js');
const { StewardStatusDock } = await import('../src/components/StewardInlineCards.js');
const { ThreadPeek } = await import('../src/components/ThreadPeek.js');

const tick = () => new Promise<void>((resolve) => setImmediate(resolve));

function makeThread(overrides: Partial<Thread> = {}): Thread {
  return {
    id: 'th-1',
    agent: 'codex',
    cwd: '/workspace/loopx',
    cwdReal: '/workspace/loopx',
    title: 'Sample thread',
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
    createdAt: '2026-12-07T08:00:00Z',
    updatedAt: '2026-12-07T08:00:00Z',
    ...overrides,
  };
}

function withFakeBrowser(width: number, fn: () => Promise<void>) {
  const listeners = new Map<string, Set<(ev: unknown) => void>>();
  const docListeners = new Map<string, Set<(ev: unknown) => void>>();
  const storage = new Map<string, string>();
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const prevDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const prevLocalStorage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const prevHTMLElement = Object.getOwnPropertyDescriptor(globalThis, 'HTMLElement');

  const fakeWindow = {
    innerWidth: width,
    matchMedia: (query: string) => {
      const min = /min-width:\s*(\d+)px/.exec(query);
      const max = /max-width:\s*(\d+)px/.exec(query);
      const matches = min ? width >= Number(min[1]) : max ? width <= Number(max[1]) : false;
      return {
        matches,
        media: query,
        addEventListener: () => undefined,
        removeEventListener: () => undefined,
      };
    },
    addEventListener: (type: string, cb: (ev: unknown) => void) => {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type)!.add(cb);
    },
    removeEventListener: (type: string, cb: (ev: unknown) => void) => {
      listeners.get(type)?.delete(cb);
    },
    setTimeout,
    clearTimeout,
  };

  const fakeDocument = {
    hidden: false,
    activeElement: null,
    querySelector: () => null,
    addEventListener: (type: string, cb: (ev: unknown) => void) => {
      if (!docListeners.has(type)) docListeners.set(type, new Set());
      docListeners.get(type)!.add(cb);
    },
    removeEventListener: (type: string, cb: (ev: unknown) => void) => {
      docListeners.get(type)?.delete(cb);
    },
    dispatchKeydown: (key: string) => {
      let prevented = false;
      const ev = {
        key,
        isComposing: false,
        shiftKey: false,
        preventDefault: () => { prevented = true; },
      };
      for (const cb of [...(docListeners.get('keydown') ?? [])]) cb(ev);
      return prevented;
    },
  };

  const fakeLocalStorage = {
    getItem: (k: string) => storage.get(k) ?? null,
    setItem: (k: string, v: string) => { storage.set(k, v); },
    removeItem: (k: string) => { storage.delete(k); },
  };

  Object.defineProperty(globalThis, 'window', { configurable: true, value: fakeWindow });
  Object.defineProperty(globalThis, 'document', { configurable: true, value: fakeDocument });
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: fakeLocalStorage });
  Object.defineProperty(globalThis, 'HTMLElement', { configurable: true, value: class FakeHTMLElement {} });

  return fn().finally(() => {
    if (prevWindow) Object.defineProperty(globalThis, 'window', prevWindow);
    else delete (globalThis as Record<string, unknown>).window;
    if (prevDocument) Object.defineProperty(globalThis, 'document', prevDocument);
    else delete (globalThis as Record<string, unknown>).document;
    if (prevLocalStorage) Object.defineProperty(globalThis, 'localStorage', prevLocalStorage);
    else delete (globalThis as Record<string, unknown>).localStorage;
    if (prevHTMLElement) Object.defineProperty(globalThis, 'HTMLElement', prevHTMLElement);
    else delete (globalThis as Record<string, unknown>).HTMLElement;
  });
}

test('ThreadPeek side drawer switches seamlessly between child threads, closes on x/Esc, and opens standalone via IconExternal', async () => {
  await withFakeBrowser(1440, async () => {
    const childA = makeThread({ id: 'child-a', title: 'Audit API latency', cwd: '/workspace/loopx/.worktrees/96bae6d9' });
    const childB = makeThread({ id: 'child-b', title: 'Verify mobile drawer', cwd: '/workspace/loopx/.worktrees/a1b2c3d4' });
    const byId = new Map<string, Thread>([
      [childA.id, childA],
      [childB.id, childB],
    ]);

    const fakeApi = {
      demo: true,
      thread: async (id: string) => byId.get(id)!,
      history: async () => ({ events: [], hasOlder: false, nextCursor: null }),
      stream: () => ({ close: () => undefined }),
      commands: async () => [],
      models: async () => [],
      agents: async () => [],
      updateThread: async (id: string) => byId.get(id)!,
    } as unknown as Api;

    let closedCount = 0;
    const openedStandalone: string[] = [];

    function Harness() {
      const [peekId, setPeekId] = useState<string | null>('child-a');
      return createElement(
        'div',
        null,
        createElement('button', { type: 'button', 'data-testid': 'switch-b', onClick: () => setPeekId('child-b') }, 'Switch B'),
        createElement('span', { 'data-testid': 'main-marker' }, 'main-loop-active'),
        peekId
          ? createElement(ThreadPeek, {
              key: `local:${peekId}`,
              side: true,
              api: fakeApi,
              initial: byId.get(peekId)!,
              agents: [],
              draftKey: peekId,
              returnFocus: null,
              onClose: () => {
                closedCount += 1;
                setPeekId(null);
              },
              onOpen: () => {
                const target = peekId;
                setPeekId(null);
                openedStandalone.push(target);
              },
              onChange: () => undefined,
            })
          : null,
      );
    }

    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = create(createElement(Harness));
      await tick();
    });

    // Side drawer renders child A while main loop stays mounted alongside it.
    assert.equal(renderer.root.findByProps({ 'data-testid': 'main-marker' }).children.join(''), 'main-loop-active');
    const panelA = renderer.root.findByProps({ className: 'agent-panel detail' });
    assert.equal(panelA.props['aria-label'], 'Audit API latency');

    // Clicking another child task switches the drawer in place without losing the main loop.
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'switch-b' }).props.onClick();
      await tick();
    });
    const panelB = renderer.root.findByProps({ className: 'agent-panel detail' });
    assert.equal(panelB.props['aria-label'], 'Verify mobile drawer');
    assert.equal(renderer.root.findByProps({ 'data-testid': 'main-marker' }).children.join(''), 'main-loop-active');

    // Clicking IconExternal closes the drawer and invokes standalone open.
    const openStandaloneBtn = renderer.root.findByProps({ 'aria-label': t('threadPeek.open') });
    await act(async () => {
      openStandaloneBtn.props.onClick();
      await tick();
    });
    assert.deepEqual(openedStandalone, ['child-b']);
    assert.equal(renderer.root.findAllByProps({ className: 'agent-panel detail' }).length, 0);

    // Reopen child B, then verify Escape closes it cleanly.
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'switch-b' }).props.onClick();
      await tick();
    });
    assert.equal(renderer.root.findAllByProps({ className: 'agent-panel detail' }).length, 1);
    await act(async () => {
      const prevented = (document as unknown as { dispatchKeydown: (key: string) => boolean }).dispatchKeydown('Escape');
      assert.equal(prevented, true);
      await tick();
    });
    assert.equal(closedCount, 1);
    assert.equal(renderer.root.findAllByProps({ className: 'agent-panel detail' }).length, 0);

    // Reopen child B, then verify clicking the header close button closes it cleanly.
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'switch-b' }).props.onClick();
      await tick();
    });
    const closeBtn = renderer.root.findByProps({ 'aria-label': t('threadPeek.back') });
    await act(async () => {
      closeBtn.props.onClick();
      await tick();
    });
    assert.equal(closedCount, 2);
    assert.equal(renderer.root.findAllByProps({ className: 'agent-panel detail' }).length, 0);

    await act(async () => {
      renderer.unmount();
    });
  });
});

test('BackStrip renders Persona-style return bar with full title, returns to parent, dismisses temporarily, and reappears after thread switch', async () => {
  const returnedTo: string[] = [];

  function StandaloneHarness() {
    const [selectedId, setSelectedId] = useState<'child-1' | 'child-2'>('child-1');
    const [dismissed, setDismissed] = useState(false);
    useEffect(() => {
      setDismissed(false);
    }, [selectedId]);
    const parent =
      selectedId === 'child-1'
        ? { id: 'loop-main', title: 'Long-horizon workbench polish', label: t('mainConv.backStrip', 'Long-horizon workbench polish') }
        : { id: 'lead-main', title: 'Coordinator lead', label: t('app.backStripLead', 'Coordinator lead') };
    return createElement(
      'div',
      null,
      createElement('button', { type: 'button', 'data-testid': 'select-child-2', onClick: () => setSelectedId('child-2') }, 'Child 2'),
      !dismissed
        ? createElement(BackStrip, {
            label: parent.label,
            title: parent.title,
            dismissLabel: t('app.dismissBackStrip'),
            onBack: () => returnedTo.push(parent.id),
            onDismiss: () => setDismissed(true),
          })
        : null,
    );
  }

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(createElement(StandaloneHarness));
    await tick();
  });

  const mainBtn = renderer.root.findByProps({ 'data-testid': 'back-to-main-conversation' });
  assert.equal(mainBtn.props.title, 'Long-horizon workbench polish');
  assert.equal(renderer.root.findByProps({ className: 'back-strip-label' }).children.join(''), '返回主会话「Long-horizon workbench polish」');

  // Clicking the left main button jumps back to the parent conversation.
  await act(async () => {
    mainBtn.props.onClick();
    await tick();
  });
  assert.deepEqual(returnedTo, ['loop-main']);

  // Clicking dismiss hides the strip for the current thread.
  const dismissBtn = renderer.root.findByProps({ 'data-testid': 'back-strip-dismiss' });
  assert.equal(dismissBtn.props['aria-label'], '收起返回条');
  await act(async () => {
    dismissBtn.props.onClick();
    await tick();
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'thread-back-strip' }).length, 0);

  // Switching to another child thread restores BackStrip automatically.
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'select-child-2' }).props.onClick();
    await tick();
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'thread-back-strip' }).length, 1);
  assert.equal(renderer.root.findByProps({ className: 'back-strip-label' }).children.join(''), '返回主线程「Coordinator lead」');

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'back-to-main-conversation' }).props.onClick();
    await tick();
  });
  assert.deepEqual(returnedTo, ['loop-main', 'lead-main']);

  await act(async () => {
    renderer.unmount();
  });
});

test('BackStrip i18n keys exist across zh, en, and ja locales', () => {
  try {
    setLocale('zh');
    assert.equal(t('mainConv.backStrip', 'Alpha'), '返回主会话「Alpha」');
    assert.equal(t('app.backStripLead', 'Lead'), '返回主线程「Lead」');
    assert.equal(t('app.dismissBackStrip'), '收起返回条');

    setLocale('en');
    assert.equal(t('mainConv.backStrip', 'Alpha'), 'Back to main conversation “Alpha”');
    assert.equal(t('app.backStripLead', 'Lead'), 'Back to lead thread “Lead”');
    assert.equal(t('app.dismissBackStrip'), 'Hide back bar');

    setLocale('ja');
    assert.equal(t('mainConv.backStrip', 'Alpha'), 'メイン会話「Alpha」に戻る');
    assert.equal(t('app.backStripLead', 'Lead'), 'メインスレッド「Lead」に戻る');
    assert.equal(t('app.dismissBackStrip'), '戻るバーを閉じる');
  } finally {
    setLocale('zh');
  }
});

test('threadProjectName resolves worktree hashes back to the real repository name', () => {
  const worktreeThread = makeThread({
    cwd: '/workspace/loopx/.worktrees/96bae6d9',
    cwdReal: '/workspace/loopx/.worktrees/96bae6d9',
    worktree: {
      root: '/workspace/loopx/.worktrees/96bae6d9',
      branch: 'loopx-workbench/96bae6d9',
      of: '/workspace/loopx',
      ofReal: '/workspace/loopx',
    },
  });
  assert.equal(projectDir(worktreeThread).cwd, '/workspace/loopx');
  assert.equal(threadProjectName(worktreeThread), 'loopx');

  // Even without worktree metadata, a raw .worktrees/<hash> path resolves to the repository name.
  const rawWorktreeThread = makeThread({
    cwd: '/workspace/loopx/.worktrees/96bae6d9',
    cwdReal: '/workspace/loopx/.worktrees/96bae6d9',
    worktree: null,
  });
  assert.equal(threadProjectName(rawWorktreeThread), 'loopx');

  const regularThread = makeThread({ cwd: '/workspace/demo-app', cwdReal: '/workspace/demo-app', worktree: null });
  assert.equal(threadProjectName(regularThread), 'demo-app');
});

test('StewardStatusDock routes dispatched child tasks to onPeekSession while keeping goal rows on onOpenThread', async () => {
  const peeked: Array<{ target: unknown; title?: string }> = [];
  const opened: string[] = [];

  const surface: StewardSurfaceSnapshot = {
    generatedAt: '2026-12-07T08:00:00Z',
    counts: { needsYou: 1, inProgress: 1, stewardReviewing: 1, openConcerns: 0, dueFollowups: 0 },
    inlineCards: [
      {
        id: 'approval:ap-1',
        kind: 'thread_approval',
        approvalId: 'ap-1',
        threadId: 'child-approval',
        threadTitle: 'Migration worker',
        title: 'Run migration?',
        options: [{ optionId: 'allow_once', name: 'Allow', kind: 'allow_once' }],
      },
    ],
    inProgress: [
      {
        id: 'task:t-run',
        kind: 'task',
        taskId: 't-run',
        threadId: 'child-running',
        title: 'Run benchmarks',
        agent: 'codex',
        cwd: '/workspace/loopx',
        status: 'running',
        summary: 'Running tests',
        doneWhen: [],
        queuedBehindTaskId: null,
        updatedAt: '2026-12-07T08:00:00Z',
      },
    ],
    stewardReviewing: [
      {
        id: 'task:t-rev',
        kind: 'task',
        taskId: 't-rev',
        threadId: 'child-reviewing',
        title: 'Review PR diff',
        agent: 'codex',
        cwd: '/workspace/loopx',
        status: 'steward_reviewing',
        summary: 'Ready for review',
        doneWhen: [],
        queuedBehindTaskId: null,
        updatedAt: '2026-12-07T08:00:00Z',
      },
    ],
    concerns: [],
    followups: [],
  };

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      createElement(StewardStatusDock, {
        waitingGoals: [{ goalId: 'goal-1', title: 'Main Loop Goal', summary: 'Waiting', threadId: 'goal-main-thread' }],
        surface,
        api: {} as Api,
        onChanged: () => undefined,
        onOpenThread: (id) => opened.push(id),
        onPeekSession: (target, title) => peeked.push({ target, title }),
      }),
    );
    await tick();
  });

  // In-progress child task opens in ThreadPeek side drawer via onPeekSession.
  await act(async () => {
    renderer.root.findByProps({ 'data-dock-pill': 'in_progress' }).props.onClick();
    await tick();
  });
  await act(async () => {
    renderer.root.findByProps({ className: 'steward-tray-row' }).props.onClick();
    await tick();
  });
  assert.deepEqual(peeked.at(-1), { target: { kind: 'thread', threadId: 'child-running' }, title: 'Run benchmarks' });
  assert.deepEqual(opened, []);

  // Reviewing child task also opens in ThreadPeek side drawer via onPeekSession.
  await act(async () => {
    renderer.root.findByProps({ 'data-dock-pill': 'reviewing' }).props.onClick();
    await tick();
  });
  await act(async () => {
    renderer.root.findByProps({ className: 'steward-tray-row' }).props.onClick();
    await tick();
  });
  assert.deepEqual(peeked.at(-1), { target: { kind: 'thread', threadId: 'child-reviewing' }, title: 'Review PR diff' });

  // Needs-you tray: Goal row navigates via onOpenThread, while inline child card peeks via onPeekSession.
  await act(async () => {
    renderer.root.findByProps({ 'data-dock-pill': 'needs_you' }).props.onClick();
    await tick();
  });
  await act(async () => {
    renderer.root.findByProps({ className: 'steward-card-link' }).props.onClick();
    await tick();
  });
  assert.deepEqual(peeked.at(-1), { target: { kind: 'thread', threadId: 'child-approval' }, title: undefined });

  await act(async () => {
    renderer.root.findByProps({ 'data-dock-pill': 'needs_you' }).props.onClick();
    await tick();
  });
  await act(async () => {
    renderer.root.findByProps({ className: 'steward-tray-row' }).props.onClick();
    await tick();
  });
  assert.deepEqual(opened, ['goal-main-thread']);

  await act(async () => {
    renderer.unmount();
  });
});

test('App and stylesheets wire ThreadPeek side drawer, BackStrip, and worktree breadcrumb without topbar-lead-link pills', () => {
  const appSrc = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
  const stylesCss = readFileSync(new URL('../src/styles.css', import.meta.url), 'utf8');
  const glassCss = readFileSync(new URL('../src/liquid-glass.css', import.meta.url), 'utf8');
  const surfaceCss = readFileSync(new URL('../src/workbench-surface.css', import.meta.url), 'utf8');

  // Loop main conversation child task entries open ThreadPeek side drawer instead of replacing main thread.
  assert.match(appSrc, /onOpenChildThread:\s*openReference/);
  assert.match(appSrc, /<MainConversationDock[\s\S]*?onOpenThread=\{openReference\}/);
  assert.match(appSrc, /\{referenceId && <ThreadPeek\b[\s\S]*?\bside\b/);

  // Standalone child page removes topbar-lead-link pills, resolves project name via threadProjectName, and renders BackStrip.
  assert.doesNotMatch(appSrc, /topbar-lead-link/);
  assert.doesNotMatch(stylesCss, /\.topbar-lead-link\b/);
  assert.doesNotMatch(glassCss, /\.topbar-lead-link\b/);
  assert.match(appSrc, /topbar-breadcrumb-ws">\{threadProjectName\(selected\)\}</);
  assert.match(appSrc, /<BackStrip\b/);
  assert.match(appSrc, /useEffect\(\(\) => \{\s*setBackStripDismissed\(false\);\s*\},\s*\[selectedId\]\)/);

  // BackStrip styles stay flat, 40px tall, 12px rounded, aligned with --content-w and mobile calc(100% - 24px).
  assert.match(surfaceCss, /\.back-strip\s*\{[^}]*width:\s*min\(var\(--content-w\), calc\(100% - 32px\)\);[^}]*height:\s*40px;[^}]*border-radius:\s*12px;[^}]*border:\s*1px solid var\(--border\);[^}]*background:\s*var\(--surface\);[^}]*box-shadow:\s*none;/);
  assert.match(surfaceCss, /@media \(max-width: 640px\)\s*\{\s*\.back-strip\s*\{\s*width:\s*calc\(100% - 24px\);/);
});
