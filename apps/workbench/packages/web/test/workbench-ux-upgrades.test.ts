import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { HTML_FILE, PREVIEWABLE_FILE } from '../src/paths.js';
import { t } from '../src/i18n/index.js';
import { PreviewPanel } from '../src/components/PreviewPanel.js';
import {
  answerGridLayout,
  computeFoldTileWidth,
  edgeMask,
  FOLD_SINGLE_HEIGHT,
  FOLD_TILE_HEIGHT,
  ImageStrip,
} from '../src/components/ImageStrip.js';
import { Lightbox, type LightboxImage } from '../src/components/Lightbox.js';
import { ComposerMenu } from '../src/components/ComposerMenu.js';
import {
  formatPresetOptionDisplay,
  TimelinePatrolCard,
  TimelinePlanCard,
  type TimelinePlanCardSubmit,
} from '../src/components/TimelineLoopCards.js';
import { DispatchSettingsSection } from '../src/components/DispatchSettingsSection.js';
import { ModelPicker } from '../src/components/Pickers.js';
import { MainConversationDock } from '../src/components/MainConversationDock.js';
import {
  classifyLoopTask,
  readTaskSeenMap,
  recordLoopTaskSeen,
  type ClassifiedLoopTask,
  type LoopMatterState,
} from '../src/loopx/supervision.js';
import {
  formatPatrolEventDisplay,
  interleaveTimelineOverlays,
} from '../src/loopx/timeline-stream.js';
import { buildTimeline, groupByTurn, type StoredEvent, type WorkEntry } from '../src/timeline.js';
import { extractWorkImagePaths } from '../src/work-images.js';
import type {
  AgentInfo,
  Api,
  DispatchPresetSettings,
  ModelOption,
  StewardInlineCard,
  StewardSupervisionEventRecord,
  StewardTaskRecord,
  Thread,
} from '../src/api.js';

function textOf(children: unknown): string {
  if (children == null || typeof children === 'boolean') return '';
  if (typeof children === 'string' || typeof children === 'number') return String(children);
  if (Array.isArray(children)) return children.map(textOf).join('');
  if (typeof children === 'object' && 'children' in children) return textOf((children as { children?: unknown }).children);
  return '';
}

function makeMemoryStorage(): Storage {
  const data = new Map<string, string>();
  return {
    get length() { return data.size; },
    clear() { data.clear(); },
    getItem(key: string) { return data.has(key) ? data.get(key)! : null; },
    key(index: number) { return [...data.keys()][index] ?? null; },
    removeItem(key: string) { data.delete(key); },
    setItem(key: string, value: string) { data.set(key, String(value)); },
  };
}

function withStorage<T>(storage: Storage, fn: () => T): T {
  const prev = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: storage });
  try {
    return fn();
  } finally {
    if (prev) Object.defineProperty(globalThis, 'localStorage', prev);
    else Reflect.deleteProperty(globalThis, 'localStorage');
  }
}

function makeTask(overrides: Partial<StewardTaskRecord> & { id: string; title: string }): StewardTaskRecord {
  return {
    id: overrides.id,
    planId: overrides.planId ?? null,
    title: overrides.title,
    objective: overrides.objective ?? overrides.title,
    doneWhen: overrides.doneWhen ?? [],
    readonly: overrides.readonly ?? false,
    ownerStep: overrides.ownerStep ?? null,
    agent: overrides.agent ?? 'codex',
    model: overrides.model ?? 'gpt-5',
    effort: overrides.effort ?? 'medium',
    permissionMode: overrides.permissionMode ?? 'auto_edit',
    sourceCwd: '/work/demo',
    resolvedCwd: '/work/demo',
    lockDir: null,
    workspacePolicy: overrides.workspacePolicy ?? 'new',
    workspaceResolved: overrides.workspaceResolved ?? {
      path: '/work/demo',
      worktree: null,
      queued: overrides.status === 'queued_workspace',
      queuedBehindTaskId: null,
      queuePosition: overrides.status === 'queued_workspace' ? 1 : null,
    },
    threadId: overrides.threadId !== undefined ? overrides.threadId : `th-${overrides.id}`,
    status: overrides.status ?? 'running',
    lastTurnId: null,
    returnRoute: { channel: 'main_conversation', goalId: 'goal-1', parentThreadId: 'main-1' },
    resultSummary: overrides.resultSummary ?? null,
    queueSeq: null,
    errorMessage: overrides.errorMessage ?? null,
    createdAt: overrides.createdAt ?? '2026-12-06T10:00:00Z',
    updatedAt: overrides.updatedAt ?? '2026-12-06T10:05:00Z',
    startedAt: overrides.startedAt ?? '2026-12-06T10:00:00Z',
    settledAt: overrides.settledAt !== undefined ? overrides.settledAt : null,
    promotedGoalId: null,
    promotedAt: null,
    supervisionFenced: false,
  };
}

// ---------------------------------------------------------------------------
// 1. HTML sandbox preview classification & PreviewPanel Preview | Source toggle
// ---------------------------------------------------------------------------

test('HTML_FILE and PREVIEWABLE_FILE match previewable web pages and exclude markdown/code', () => {
  assert.equal(HTML_FILE.test('.local/playground/loopx-workbench-playground.html'), true);
  assert.equal(HTML_FILE.test('docs/REPORT.HTM'), true);
  assert.equal(HTML_FILE.test('assets/diagram.svg'), false);
  assert.equal(PREVIEWABLE_FILE.test('assets/diagram.svg'), true);
  assert.equal(PREVIEWABLE_FILE.test('.local/playground/demo.html'), true);
  assert.equal(PREVIEWABLE_FILE.test('README.md'), false);
  assert.equal(PREVIEWABLE_FILE.test('src/App.tsx'), false);
});

test('PreviewPanel docked renders Preview | Source toggle for HTML and switches via callback or inline fallback', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const prevStorage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const prevWin = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const prevDoc = Object.getOwnPropertyDescriptor(globalThis, 'document');
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: makeMemoryStorage() });
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      innerWidth: 1440,
      location: { origin: 'http://127.0.0.1:4100' },
      setTimeout,
      clearTimeout,
      addEventListener() {},
      removeEventListener() {},
    },
  });
  Object.defineProperty(globalThis, 'document', {
    configurable: true,
    value: {
      documentElement: { clientWidth: 1440 },
      querySelector() { return null; },
      addEventListener() {},
      removeEventListener() {},
    },
  });
  try {
    let sourceClicks = 0;
    let threadTextCalls = 0;
    const fakeApi = {
      previewLink: async (_tid: string, p: string) => ({ url: `http://127.0.0.1:49999/api/threads/t1/files/${p}` }),
      previewNotes: async () => [],
      threadText: async () => {
        threadTextCalls += 1;
        return { path: 'demo.html', root: '/work/demo', text: '<!doctype html><h1>Hello</h1>', truncated: false, size: 29, hash: 'h1', editable: false };
      },
    } as unknown as Api;

    // 1. With onViewSource callback wired (App.tsx path switching to FilesPanel).
    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = create(
        createElement(PreviewPanel, {
          api: fakeApi,
          threadId: 't1',
          path: '.local/playground/loopx-workbench-playground.html',
          docked: true,
          onClose: () => undefined,
          onViewSource: () => { sourceClicks += 1; },
        }),
      );
      await Promise.resolve();
    });
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'preview-mode-toggle' }).length, 1);
    assert.equal(renderer.root.findAllByType('iframe').length, 1);
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'preview-mode-source' }).props.onClick();
    });
    assert.equal(sourceClicks, 1);
    await act(async () => { renderer.unmount(); });

    // 2. Without onViewSource callback -> renders inline source view and switches back to preview.
    await act(async () => {
      renderer = create(
        createElement(PreviewPanel, {
          api: fakeApi,
          threadId: 't1',
          path: 'demo.html',
          docked: true,
          onClose: () => undefined,
        }),
      );
      await Promise.resolve();
    });
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'preview-mode-source' }).props.onClick();
      await Promise.resolve();
    });
    assert.equal(threadTextCalls, 1);
    const sourceView = renderer.root.findByProps({ 'data-testid': 'preview-source-view' });
    assert.match(textOf(sourceView), /<h1>Hello<\/h1>/);
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'preview-mode-render' }).props.onClick();
    });
    assert.equal(renderer.root.findAllByProps({ 'data-testid': 'preview-source-view' }).length, 0);
    await act(async () => { renderer.unmount(); });
  } finally {
    if (prevStorage) Object.defineProperty(globalThis, 'localStorage', prevStorage);
    else Reflect.deleteProperty(globalThis, 'localStorage');
    if (prevWin) Object.defineProperty(globalThis, 'window', prevWin);
    else Reflect.deleteProperty(globalThis, 'window');
    if (prevDoc) Object.defineProperty(globalThis, 'document', prevDoc);
    else Reflect.deleteProperty(globalThis, 'document');
  }
});

test('PreviewPanel distinguishes final refusal from pending load, exits loading after 3s without bridge, and recovers on refresh', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const prevStorage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const prevWin = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const prevDoc = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const prevComputed = Object.getOwnPropertyDescriptor(globalThis, 'getComputedStyle');

  const timers = new Map<number, { fn: () => void; ms: number }>();
  let nextTimerId = 1;
  const messageListeners = new Set<(event: MessageEvent) => void>();
  const openedTabs: Array<[string, string, string]> = [];
  const fakeFrameWindow = { postMessage() {} };

  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: makeMemoryStorage() });
  Object.defineProperty(globalThis, 'getComputedStyle', {
    configurable: true,
    value: () => ({ getPropertyValue: () => '#111' }),
  });
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      innerWidth: 1320,
      location: { origin: 'http://127.0.0.1:4100' },
      open(url: string, target: string, features: string) { openedTabs.push([url, target, features]); },
      setTimeout(fn: () => void, ms: number) {
        const id = nextTimerId++;
        timers.set(id, { fn, ms });
        return id;
      },
      clearTimeout(id: number) { timers.delete(id); },
      addEventListener(type: string, cb: (event: MessageEvent) => void) {
        if (type === 'message') messageListeners.add(cb);
      },
      removeEventListener(type: string, cb: (event: MessageEvent) => void) {
        if (type === 'message') messageListeners.delete(cb);
      },
    },
  });
  Object.defineProperty(globalThis, 'document', {
    configurable: true,
    value: {
      documentElement: { clientWidth: 1320 },
      querySelector() { return null; },
      addEventListener() {},
      removeEventListener() {},
    },
  });

  const savedNote = {
    id: 'n1',
    page: 'http://[::1]:5173/app',
    at: '2026-12-13T00:00:00Z',
    comment: 'Existing saved note stays readable',
    receipt: null,
    target: { selector: 'h1', text: 'Title', html: '<h1>Title</h1>', rect: { x: 0, y: 0, width: 100, height: 24 } },
    context: { title: 'App', url: 'http://[::1]:5173/app', theme: 'light', variant: 'default', revision: 'r1', viewport: { width: 1320, height: 888 } },
  };
  let previewLinkAttempts = 0;
  const fakeApi = {
    previewPolicy: async () => ({ loopback: true, previewPort: 49999, allowedOrigins: [] }),
    previewNotes: async (_tid: string, p: string) => (p === savedNote.page ? [savedNote] : []),
    previewLink: async (_tid: string, p: string) => {
      previewLinkAttempts += 1;
      if (previewLinkAttempts === 1) throw new Error('preview port unavailable');
      return { url: `http://127.0.0.1:49999/api/threads/t1/files/${p}` };
    },
  } as unknown as Api;

  const flushMicrotasks = async () => {
    for (let i = 0; i < 6; i += 1) await Promise.resolve();
  };

  try {
    let renderer!: ReactTestRenderer;
    const createNodeMock = (element: { type: unknown }) => (
      element.type === 'iframe'
        ? { contentWindow: fakeFrameWindow, addEventListener() {}, removeEventListener() {} }
        : null
    );

    // 1. Refused configured IPv6 origin -> unavailable immediately (never stuck Loading), New Tab & notes intact.
    await act(async () => {
      renderer = create(
        createElement(PreviewPanel, {
          api: fakeApi,
          threadId: 't1',
          path: 'http://[::1]:5173/app',
          docked: true,
          onClose: () => undefined,
        }),
        { createNodeMock },
      );
      await flushMicrotasks();
    });
    assert.equal(renderer.root.findAllByType('iframe').length, 0);
    const alert = renderer.root.findByProps({ role: 'alert' });
    assert.ok(textOf(alert).includes('http://[::1]:5173'));
    const refusedStatus = renderer.root.findByProps({ className: 'preview-annotation-status' });
    assert.equal(textOf(refusedStatus), t('preview.notes.unavailable'));
    assert.notEqual(textOf(refusedStatus), t('common.loading'));
    // Existing saved note button remains enabled and shows count 1.
    const notesBtn = renderer.root.findAllByType('button').find(b => textOf(b) === t('preview.notes.count', 1));
    assert.ok(notesBtn && !notesBtn.props.disabled);
    // New tab action opens the refused URL cleanly.
    const newTabBtn = alert.findByType('button');
    newTabBtn.props.onClick();
    assert.deepEqual(openedTabs, [['http://[::1]:5173/app', '_blank', 'noopener,noreferrer']]);
    await act(async () => { renderer.unmount(); });

    // 2. Loadable IPv4 origin without annotation bridge -> Loading transitions to unavailable at 3s timeout.
    timers.clear();
    await act(async () => {
      renderer = create(
        createElement(PreviewPanel, {
          api: fakeApi,
          threadId: 't1',
          path: 'http://127.0.0.1:5173/plain',
          docked: true,
          onClose: () => undefined,
        }),
        { createNodeMock },
      );
      await flushMicrotasks();
    });
    assert.equal(renderer.root.findAllByType('iframe').length, 1);
    const bridgePendingStatus = renderer.root.findByProps({ className: 'preview-annotation-status' });
    assert.equal(textOf(bridgePendingStatus), t('common.loading'));
    const threeSecTimers = [...timers.values()].filter(entry => entry.ms === 3000);
    assert.equal(threeSecTimers.length, 1);
    await act(async () => {
      for (const entry of threeSecTimers) entry.fn();
    });
    assert.equal(textOf(renderer.root.findByProps({ className: 'preview-annotation-status' })), t('preview.notes.unavailable'));
    await act(async () => { renderer.unmount(); });

    // 3. Annotatable file -> initial error exits loading cleanly, then Refresh + bridge handshake recovers to ready.
    timers.clear();
    await act(async () => {
      renderer = create(
        createElement(PreviewPanel, {
          api: fakeApi,
          threadId: 't1',
          path: 'design.html',
          docked: true,
          onClose: () => undefined,
        }),
        { createNodeMock },
      );
      await flushMicrotasks();
    });
    assert.equal(renderer.root.findAllByType('iframe').length, 0);
    assert.equal(textOf(renderer.root.findByProps({ className: 'preview-annotation-status' })), t('preview.notes.unavailable'));
    const refreshBtn = renderer.root.findAllByType('button').find(b => textOf(b).includes(t('preview.refresh')));
    assert.ok(refreshBtn);
    await act(async () => {
      refreshBtn.props.onClick();
      await flushMicrotasks();
    });
    assert.equal(renderer.root.findAllByType('iframe').length, 1);
    await act(async () => {
      for (const cb of messageListeners) {
        cb({
          source: fakeFrameWindow,
          origin: 'http://127.0.0.1:49999',
          data: { type: 'loopx-preview:connected' },
        } as unknown as MessageEvent);
      }
    });
    const addNoteBtn = renderer.root.findAllByType('button').find(b => textOf(b).includes(t('preview.notes.add')));
    assert.ok(addNoteBtn && !addNoteBtn.props.disabled);
    assert.equal(textOf(renderer.root.findByProps({ className: 'preview-annotation-status' })), '');
    await act(async () => { renderer.unmount(); });
  } finally {
    if (prevStorage) Object.defineProperty(globalThis, 'localStorage', prevStorage);
    else Reflect.deleteProperty(globalThis, 'localStorage');
    if (prevWin) Object.defineProperty(globalThis, 'window', prevWin);
    else Reflect.deleteProperty(globalThis, 'window');
    if (prevDoc) Object.defineProperty(globalThis, 'document', prevDoc);
    else Reflect.deleteProperty(globalThis, 'document');
    if (prevComputed) Object.defineProperty(globalThis, 'getComputedStyle', prevComputed);
    else Reflect.deleteProperty(globalThis, 'getComputedStyle');
  }
});

// ---------------------------------------------------------------------------
// 2. ImageStrip fold edge-fade strip, answer square grid & Lightbox gallery
// ---------------------------------------------------------------------------

test('ImageStrip answer variant renders single image, 3-col / 2x2 / 6-cell +N square grids and passes all N images to Lightbox', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const prevCreateObjectURL = URL.createObjectURL;
  const prevRevokeObjectURL = URL.revokeObjectURL;
  let seq = 0;
  URL.createObjectURL = () => `blob:test-img-${++seq}`;
  URL.revokeObjectURL = () => undefined;

  try {
    // Pure grid layout rules: 2 -> 2-col, 3 -> 3-col, 4 -> 2x2, 5..6 -> 3x2, 8 -> 6 shown +2.
    assert.deepEqual(answerGridLayout(2), { columns: 2, shown: 2, more: 0, isFour: false });
    assert.deepEqual(answerGridLayout(3), { columns: 3, shown: 3, more: 0, isFour: false });
    assert.deepEqual(answerGridLayout(4), { columns: 2, shown: 4, more: 0, isFour: true });
    assert.deepEqual(answerGridLayout(5), { columns: 3, shown: 5, more: 0, isFour: false });
    assert.deepEqual(answerGridLayout(6), { columns: 3, shown: 6, more: 0, isFour: false });
    assert.deepEqual(answerGridLayout(8), { columns: 3, shown: 6, more: 2, isFour: false });

    const load = async (_path: string) => new Blob(['img'], { type: 'image/png' });
    const opened: Array<{ count: number; index: number; names: Array<string | undefined> }> = [];

    // 1 image -> restrained single image (not grid, not strip).
    let single!: ReactTestRenderer;
    await act(async () => {
      single = create(
        createElement(ImageStrip, {
          paths: ['captures/one.png'],
          roots: ['/work/demo'],
          load,
          onOpenGallery: (images, index) => opened.push({ count: images.length, index, names: images.map((i) => i.name) }),
        }),
      );
      await new Promise((r) => setTimeout(r, 15));
    });
    const singleContainer = single.root.findByProps({ 'data-testid': 'file-images' });
    assert.equal(singleContainer.props['data-image-count'], 1);
    assert.ok(String(singleContainer.props.className).includes('is-single'));
    assert.ok(!String(singleContainer.props.className).includes('is-grid'));
    const singleBtn = single.root.findByProps({ 'data-testid': 'image-single-btn' });
    await act(async () => {
      singleBtn.props.onClick();
    });
    assert.equal(opened.length, 1);
    assert.equal(opened[0]!.count, 1);
    assert.equal(opened[0]!.index, 0);
    single.unmount();

    // 3 images -> compact 3-column square grid with clean unadorned tiles (no badges/caps).
    let three!: ReactTestRenderer;
    await act(async () => {
      three = create(
        createElement(ImageStrip, {
          paths: ['captures/a.png', 'captures/b.png', 'captures/c.png'],
          roots: ['/work/demo'],
          load,
          onOpenGallery: (images, index) => opened.push({ count: images.length, index, names: images.map((i) => i.name) }),
        }),
      );
      await new Promise((r) => setTimeout(r, 15));
    });
    const threeContainer = three.root.findByProps({ 'data-testid': 'file-images' });
    assert.equal(threeContainer.props['data-image-count'], 3);
    assert.equal(threeContainer.props['data-grid-columns'], 3);
    assert.ok(String(threeContainer.props.className).includes('is-grid'));
    const threeGrid = three.root.findByProps({ 'data-testid': 'image-grid' });
    assert.ok(String(threeGrid.props.className).includes('is-cols-3'));
    assert.equal(three.root.findAllByProps({ className: 'file-image-tile-badge' }).length, 0);
    assert.equal(three.root.findAllByProps({ className: 'file-image-tile-cap' }).length, 0);
    assert.equal(three.root.findAllByProps({ 'data-testid': 'image-grid-overflow' }).length, 0);
    assert.equal(textOf(threeContainer).trim(), '');
    const threeTiles = three.root.findAllByProps({ 'data-testid': 'image-grid-tile' });
    assert.equal(threeTiles.length, 3);
    const expectedNames = ['a.png', 'b.png', 'c.png'];
    const expectedPaths = ['captures/a.png', 'captures/b.png', 'captures/c.png'];
    for (let i = 0; i < threeTiles.length; i += 1) {
      const tile = threeTiles[i]!;
      assert.equal(tile.props.title, expectedPaths[i]);
      assert.ok(String(tile.props['aria-label'] ?? '').includes(expectedNames[i]!));
      assert.equal(tile.findByType('img').props.alt, expectedNames[i]);
      assert.equal(textOf(tile).trim(), '');
    }
    await act(async () => {
      threeTiles[1]!.props.onClick();
    });
    assert.equal(opened.length, 2);
    assert.equal(opened[1]!.count, 3);
    assert.equal(opened[1]!.index, 1);
    assert.deepEqual(opened[1]!.names, expectedPaths);
    three.unmount();

    // 4 images -> compact 2x2 square grid without overflow badge.
    let four!: ReactTestRenderer;
    await act(async () => {
      four = create(
        createElement(ImageStrip, {
          paths: ['captures/1.png', 'captures/2.png', 'captures/3.png', 'captures/4.png'],
          roots: ['/work/demo'],
          load,
          onOpenGallery: (images, index) => opened.push({ count: images.length, index, names: images.map((i) => i.name) }),
        }),
      );
      await new Promise((r) => setTimeout(r, 15));
    });
    const fourContainer = four.root.findByProps({ 'data-testid': 'file-images' });
    assert.equal(fourContainer.props['data-image-count'], 4);
    assert.equal(fourContainer.props['data-grid-columns'], 2);
    const fourGrid = four.root.findByProps({ 'data-testid': 'image-grid' });
    assert.ok(String(fourGrid.props.className).includes('is-cols-2'));
    assert.ok(String(fourGrid.props.className).includes('is-four'));
    assert.equal(four.root.findAllByProps({ 'data-testid': 'image-grid-tile' }).length, 4);
    assert.equal(four.root.findAllByProps({ 'data-testid': 'image-grid-overflow' }).length, 0);
    four.unmount();

    // 8 images -> renders strictly 6 square cells, only cell 6 shows centered `+2` overlay,
    // and clicking any cell (including cell 6) passes all 8 images to onOpenGallery.
    const eightPaths = Array.from({ length: 8 }, (_, idx) => `captures/reply-${idx + 1}.png`);
    let eight!: ReactTestRenderer;
    await act(async () => {
      eight = create(
        createElement(ImageStrip, {
          paths: eightPaths,
          roots: ['/work/demo'],
          load,
          onOpenGallery: (images, index) => opened.push({ count: images.length, index, names: images.map((i) => i.name) }),
        }),
      );
      await new Promise((r) => setTimeout(r, 15));
    });
    const eightContainer = eight.root.findByProps({ 'data-testid': 'file-images' });
    assert.equal(eightContainer.props['data-image-count'], 8);
    assert.equal(eightContainer.props['data-grid-columns'], 3);
    const eightTiles = eight.root.findAllByProps({ 'data-testid': 'image-grid-tile' });
    assert.equal(eightTiles.length, 6);
    assert.equal(eight.root.findAllByProps({ className: 'file-image-tile-badge' }).length, 0);
    assert.equal(eight.root.findAllByProps({ className: 'file-image-tile-cap' }).length, 0);
    for (let i = 0; i < 5; i += 1) {
      assert.equal(textOf(eightTiles[i]!).trim(), '');
      assert.equal(eightTiles[i]!.findAllByProps({ 'data-testid': 'image-grid-overflow' }).length, 0);
    }
    const overflowOverlays = eight.root.findAllByProps({ 'data-testid': 'image-grid-overflow' });
    assert.equal(overflowOverlays.length, 1);
    assert.equal(textOf(overflowOverlays[0]!).trim(), '+2');
    assert.equal(eightTiles[5]!.findAllByProps({ 'data-testid': 'image-grid-overflow' }).length, 1);

    await act(async () => {
      eightTiles[0]!.props.onClick();
      eightTiles[5]!.props.onClick();
    });
    assert.equal(opened.length, 4);
    assert.equal(opened[2]!.count, 8);
    assert.equal(opened[2]!.index, 0);
    assert.deepEqual(opened[2]!.names, eightPaths);
    assert.equal(opened[3]!.count, 8);
    assert.equal(opened[3]!.index, 5);
    assert.deepEqual(opened[3]!.names, eightPaths);
    eight.unmount();
  } finally {
    URL.createObjectURL = prevCreateObjectURL;
    URL.revokeObjectURL = prevRevokeObjectURL;
  }
});

test('ImageStrip fold variant computes natural aspect widths, applies dynamic edge-fade mask + single overflow cue, and hides cue at right end', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const prevCreateObjectURL = URL.createObjectURL;
  const prevRevokeObjectURL = URL.revokeObjectURL;
  let seq = 0;
  URL.createObjectURL = () => `blob:test-fold-${++seq}`;
  URL.revokeObjectURL = () => undefined;

  try {
    // Pure fold ratio & edge-mask contracts.
    assert.equal(computeFoldTileWidth(FOLD_TILE_HEIGHT), 85);
    assert.equal(computeFoldTileWidth(FOLD_SINGLE_HEIGHT), 117);
    assert.equal(computeFoldTileWidth(FOLD_TILE_HEIGHT, 0.5), 64);
    assert.equal(computeFoldTileWidth(FOLD_TILE_HEIGHT, 16 / 9), 114);
    assert.equal(computeFoldTileWidth(FOLD_TILE_HEIGHT, 3.2), 114);
    assert.equal(edgeMask({ left: false, right: false }), undefined);
    assert.equal(edgeMask({ left: false, right: true }), 'linear-gradient(90deg, #000 calc(100% - 44px), transparent)');
    assert.equal(edgeMask({ left: true, right: false }), 'linear-gradient(90deg, transparent, #000 28px)');
    assert.equal(
      edgeMask({ left: true, right: true }),
      'linear-gradient(90deg, transparent, #000 28px, #000 calc(100% - 44px), transparent)',
    );

    const load = async (_path: string) => new Blob(['img'], { type: 'image/png' });
    const opened: Array<{ count: number; index: number; names: Array<string | undefined> }> = [];

    // Single fold image -> restrained 88px height tile, clean without badges/caps.
    let singleFold!: ReactTestRenderer;
    await act(async () => {
      singleFold = create(
        createElement(ImageStrip, {
          paths: ['captures/fold-solo.png'],
          roots: ['/work/demo'],
          load,
          variant: 'fold',
          onOpenGallery: (images, index) => opened.push({ count: images.length, index, names: images.map((i) => i.name) }),
        }),
      );
      await new Promise((r) => setTimeout(r, 15));
    });
    const soloContainer = singleFold.root.findByProps({ 'data-testid': 'fold-images' });
    assert.ok(String(soloContainer.props.className).includes('is-single'));
    assert.ok(String(soloContainer.props.className).includes('is-fold'));
    const soloTile = singleFold.root.findByProps({ 'data-testid': 'image-strip-tile' });
    assert.equal(soloTile.props.style.height, FOLD_SINGLE_HEIGHT);
    assert.equal(soloTile.props.style.width, 117);
    singleFold.unmount();

    // 6 fold images with horizontal overflow on narrow viewport -> right 44px fade + single `+N ›` pill,
    // zero per-tile `1/6` badges or filename overlay bars; scrolling to right end removes right pill and adds left fade + `‹`.
    const foldPaths = Array.from({ length: 6 }, (_, idx) => `captures/fold-${idx + 1}.png`);
    const scrollCalls: Array<{ left: number; behavior?: string }> = [];
    const mockTrack = {
      scrollLeft: 0,
      clientWidth: 300,
      scrollWidth: 550,
      scrollBy(opts: { left: number; behavior?: string }) {
        scrollCalls.push(opts);
        const maxLeft = Math.max(0, this.scrollWidth - this.clientWidth);
        this.scrollLeft = Math.max(0, Math.min(maxLeft, this.scrollLeft + opts.left));
      },
    };

    let foldStrip!: ReactTestRenderer;
    await act(async () => {
      foldStrip = create(
        createElement(ImageStrip, {
          paths: foldPaths,
          roots: ['/work/demo'],
          load,
          variant: 'fold',
          onOpenGallery: (images, index) => opened.push({ count: images.length, index, names: images.map((i) => i.name) }),
        }),
        {
          createNodeMock(el) {
            if (el.props?.['data-testid'] === 'fold-images-track') return mockTrack;
            return null;
          },
        },
      );
      await new Promise((r) => setTimeout(r, 15));
    });

    const foldContainer = foldStrip.root.findByProps({ 'data-testid': 'fold-images' });
    assert.equal(foldContainer.props['data-image-count'], 6);
    assert.ok(String(foldContainer.props.className).includes('is-strip'));
    assert.ok(String(foldContainer.props.className).includes('is-fold'));
    assert.equal(foldStrip.root.findAllByProps({ className: 'file-image-tile-badge' }).length, 0);
    assert.equal(foldStrip.root.findAllByProps({ className: 'file-image-tile-cap' }).length, 0);

    const track = foldStrip.root.findByProps({ 'data-testid': 'fold-images-track' });
    assert.equal(track.props.style?.maskImage, 'linear-gradient(90deg, #000 calc(100% - 44px), transparent)');
    assert.equal(track.props.style?.WebkitMaskImage, 'linear-gradient(90deg, #000 calc(100% - 44px), transparent)');

    // Every thumbnail tile stays completely clean (zero `1/6` badge or text inside).
    const foldThumbs = foldStrip.root.findAllByProps({ 'data-testid': 'image-strip-tile' });
    assert.equal(foldThumbs.length, 6);
    for (let i = 0; i < foldThumbs.length; i += 1) {
      assert.equal(foldThumbs[i]!.props.style.height, FOLD_TILE_HEIGHT);
      assert.equal(foldThumbs[i]!.props.style.width, 85);
      assert.equal(textOf(foldThumbs[i]!).trim(), '');
      assert.equal(foldThumbs[i]!.props.title, foldPaths[i]);
    }

    // Single right-edge frosted pill shows `+3 ›`; no left button at scrollLeft=0.
    const moreBtns = foldStrip.root.findAllByProps({ 'data-testid': 'image-strip-more' });
    assert.equal(moreBtns.length, 1);
    assert.equal(textOf(moreBtns[0]!).trim(), '+3 ›');
    assert.equal(foldStrip.root.findAllByProps({ 'data-testid': 'image-strip-prev' }).length, 0);

    // Loading natural image dimensions adjusts tile width within 1:1..1.78:1.
    await act(async () => {
      foldThumbs[0]!.findByType('img').props.onLoad({ currentTarget: { naturalWidth: 1600, naturalHeight: 900 } });
      foldThumbs[1]!.findByType('img').props.onLoad({ currentTarget: { naturalWidth: 600, naturalHeight: 1200 } });
    });
    const updatedThumbs = foldStrip.root.findAllByProps({ 'data-testid': 'image-strip-tile' });
    assert.equal(updatedThumbs[0]!.props.style.width, 114);
    assert.equal(updatedThumbs[1]!.props.style.width, 64);

    // Clicking `+N ›` smoothly scrolls right; reaching the right end hides `+N ›` and shows left fade + `‹`.
    await act(async () => {
      moreBtns[0]!.props.onClick();
    });
    assert.equal(scrollCalls.length, 1);
    assert.ok(scrollCalls[0]!.left > 0);
    assert.equal(scrollCalls[0]!.behavior, 'smooth');

    // Scroll all the way to the right edge (`scrollLeft + clientWidth >= scrollWidth - 2`).
    mockTrack.scrollLeft = mockTrack.scrollWidth - mockTrack.clientWidth;
    await act(async () => {
      track.props.onScroll();
    });
    const endTrack = foldStrip.root.findByProps({ 'data-testid': 'fold-images-track' });
    assert.equal(endTrack.props.style?.maskImage, 'linear-gradient(90deg, transparent, #000 28px)');
    assert.equal(foldStrip.root.findAllByProps({ 'data-testid': 'image-strip-more' }).length, 0);
    const prevBtns = foldStrip.root.findAllByProps({ 'data-testid': 'image-strip-prev' });
    assert.equal(prevBtns.length, 1);
    assert.equal(textOf(prevBtns[0]!).trim(), '‹');

    // Clicking `‹` smoothly scrolls left, and clicking a thumbnail still opens the complete 6-image gallery.
    await act(async () => {
      prevBtns[0]!.props.onClick();
      updatedThumbs[2]!.props.onClick();
    });
    assert.equal(scrollCalls.length, 2);
    assert.ok(scrollCalls[1]!.left < 0);
    assert.equal(opened.length, 1);
    assert.equal(opened[0]!.count, 6);
    assert.equal(opened[0]!.index, 2);
    assert.deepEqual(opened[0]!.names, foldPaths);

    foldStrip.unmount();
  } finally {
    URL.createObjectURL = prevCreateObjectURL;
    URL.revokeObjectURL = prevRevokeObjectURL;
  }
});

test('Lightbox supports multi-image gallery navigation (buttons, ArrowLeft/ArrowRight, swipe, counter) and preserves single-image compatibility', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const docListeners = new Map<string, Set<EventListener>>();
  const fakeDoc = {
    body: { style: { overflow: '' } },
    activeElement: null,
    addEventListener(type: string, fn: EventListener) {
      let set = docListeners.get(type);
      if (!set) { set = new Set(); docListeners.set(type, set); }
      set.add(fn);
    },
    removeEventListener(type: string, fn: EventListener) {
      docListeners.get(type)?.delete(fn);
    },
    dispatchKey(key: string) {
      const ev = { key, preventDefault() {}, stopPropagation() {} } as unknown as KeyboardEvent;
      for (const fn of [...(docListeners.get('keydown') ?? [])]) fn(ev);
    },
  };
  const fakeWin = {
    addEventListener() {},
    removeEventListener() {},
  };
  const prevWin = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const prevDoc = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const prevEl = Object.getOwnPropertyDescriptor(globalThis, 'Element');
  Object.defineProperty(globalThis, 'window', { configurable: true, value: fakeWin });
  Object.defineProperty(globalThis, 'document', { configurable: true, value: fakeDoc });
  Object.defineProperty(globalThis, 'Element', { configurable: true, value: class FakeElement {} });

  try {
    const images: LightboxImage[] = [
      { url: 'blob:img-1', name: 'captures/desktop-light.png' },
      { url: 'blob:img-2', name: 'captures/desktop-dark.png' },
      { url: 'blob:img-3', name: 'captures/mobile-light.png' },
    ];
    let closed = 0;

    let renderer!: ReactTestRenderer;
    await act(async () => {
      renderer = create(
        createElement(Lightbox, {
          images,
          initialIndex: 1,
          portal: false,
          onClose: () => { closed += 1; },
        }),
      );
    });

    const counter = () => textOf(renderer.root.findByProps({ 'data-testid': 'lightbox-counter' }));
    const title = () => textOf(renderer.root.findByProps({ 'data-testid': 'lightbox-filename' }));
    assert.equal(counter(), '2 / 3');
    assert.equal(title(), 'desktop-dark.png');

    // Click next -> 3 / 3
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': 'lightbox-next' }).props.onClick({ stopPropagation() {} });
    });
    assert.equal(counter(), '3 / 3');
    assert.equal(title(), 'mobile-light.png');

    // Keyboard ArrowLeft -> 2 / 3
    await act(async () => {
      fakeDoc.dispatchKey('ArrowLeft');
    });
    assert.equal(counter(), '2 / 3');

    // Keyboard ArrowLeft again -> 1 / 3
    await act(async () => {
      fakeDoc.dispatchKey('ArrowLeft');
    });
    assert.equal(counter(), '1 / 3');
    assert.equal(title(), 'desktop-light.png');

    // Horizontal touch swipe left (dx < -48) -> advances to 2 / 3
    const rootDiv = renderer.root.findByProps({ role: 'dialog' });
    await act(async () => {
      rootDiv.props.onPointerDown({
        pointerId: 1,
        pointerType: 'touch',
        button: 0,
        clientX: 280,
        clientY: 200,
        target: {},
        currentTarget: { setPointerCapture() {}, releasePointerCapture() {} },
      });
      rootDiv.props.onPointerMove({ pointerId: 1, pointerType: 'touch', clientX: 160, clientY: 205 });
      rootDiv.props.onPointerUp({
        pointerId: 1,
        pointerType: 'touch',
        clientX: 160,
        clientY: 205,
        currentTarget: { releasePointerCapture() {} },
      });
    });
    assert.equal(counter(), '2 / 3');

    // Escape closes.
    await act(async () => {
      fakeDoc.dispatchKey('Escape');
    });
    assert.equal(closed, 1);
    await act(async () => {
      renderer.unmount();
    });

    // Backward-compatible single-image call renders no gallery arrows or counter.
    let single!: ReactTestRenderer;
    await act(async () => {
      single = create(createElement(Lightbox, { url: 'blob:solo', name: 'solo.png', portal: false, onClose: () => undefined }));
    });
    assert.equal(single.root.findAllByProps({ 'data-testid': 'lightbox-counter' }).length, 0);
    assert.equal(single.root.findAllByProps({ 'data-testid': 'lightbox-next' }).length, 0);
    await act(async () => {
      single.unmount();
    });
  } finally {
    if (prevWin) Object.defineProperty(globalThis, 'window', prevWin);
    else Reflect.deleteProperty(globalThis, 'window');
    if (prevDoc) Object.defineProperty(globalThis, 'document', prevDoc);
    else Reflect.deleteProperty(globalThis, 'document');
    if (prevEl) Object.defineProperty(globalThis, 'Element', prevEl);
    else Reflect.deleteProperty(globalThis, 'Element');
  }
});

// ---------------------------------------------------------------------------
// 3. Task status bucketing & persistent seenAt auto-fade (Option 1)
// ---------------------------------------------------------------------------

test('classifyLoopTask restricts in_progress strictly to running/queued_workspace and fades seen idle tasks into done persistently', () => {
  const storage = makeMemoryStorage();
  withStorage(storage, () => {
    const runningTask = makeTask({ id: 't-run', title: 'Running worker', status: 'running' });
    const queuedTask = makeTask({ id: 't-q', title: 'Queued worker', status: 'queued_workspace' });
    const idleTask = makeTask({
      id: 't-idle',
      title: 'Finished worker',
      status: 'idle',
      threadId: 'th-idle',
      settledAt: '2026-12-06T10:10:00Z',
      updatedAt: '2026-12-06T10:10:00Z',
    });

    const baseCtx = {
      approvalThreadIds: new Set<string>(),
      threadById: new Map(),
      activeGrantsByTaskId: new Map(),
      reviewingTaskIds: new Set<string>(),
      acceptedTaskIds: new Set<string>(),
      seenAtByKey: readTaskSeenMap(),
    };

    // 1. Only running and queued_workspace belong in in_progress.
    assert.equal(classifyLoopTask(runningTask, baseCtx).bucket, 'in_progress');
    assert.equal(classifyLoopTask(queuedTask, baseCtx).bucket, 'in_progress');

    // 2. Settled unblocked idle task goes to unseen_done (NOT in_progress).
    const beforeSeen = classifyLoopTask(idleTask, baseCtx);
    assert.equal(beforeSeen.bucket, 'unseen_done');
    assert.equal(beforeSeen.stateKey, 'unseen_done');

    // Reviewing task also sits in unseen_done until seen/accepted, keeping stateKey='reviewing'.
    const reviewingResult = classifyLoopTask(idleTask, {
      ...baseCtx,
      reviewingTaskIds: new Set(['t-idle']),
    });
    assert.equal(reviewingResult.stateKey, 'reviewing');
    assert.equal(reviewingResult.bucket, 'unseen_done');

    // 3. Clicking/opening child thread records seenAt in localStorage -> immediately fades into done!
    recordLoopTaskSeen({
      taskId: idleTask.id,
      threadId: idleTask.threadId,
      seenAt: '2026-12-06T10:10:05Z',
      settledAt: idleTask.settledAt,
    });
    // Simulate full page reload by re-reading directly from localStorage.
    const reloadedSeen = readTaskSeenMap();
    const afterSeen = classifyLoopTask(idleTask, { ...baseCtx, seenAtByKey: reloadedSeen });
    assert.equal(afterSeen.bucket, 'done');
    assert.equal(afterSeen.stateKey, 'completed');

    // 4. If the task runs again and settles later than seenAt, it re-enters unseen_done.
    const futureSettled = new Date(Date.now() + 60_000).toISOString();
    const rerunIdle = makeTask({
      ...idleTask,
      settledAt: futureSettled,
      updatedAt: futureSettled,
    });
    assert.equal(classifyLoopTask(rerunIdle, { ...baseCtx, seenAtByKey: reloadedSeen }).bucket, 'unseen_done');

    // 5. Supervision acceptance fades into done immediately even without opening child thread.
    const accepted = classifyLoopTask(rerunIdle, {
      ...baseCtx,
      acceptedTaskIds: new Set(['t-idle']),
    });
    assert.equal(accepted.bucket, 'done');
    assert.equal(accepted.stateKey, 'completed');
  });
});

// ---------------------------------------------------------------------------
// 4. Composer universal '+' Popover menu
// ---------------------------------------------------------------------------

test('ComposerMenu houses Upload, Manual dispatch, and Default dispatch presets and invokes each handler', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const called: string[] = [];
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      createElement(ComposerMenu, {
        commands: [],
        running: false,
        attachTitle: 'Upload',
        onAttach: () => called.push('attach'),
        onManualDispatch: () => called.push('manual_dispatch'),
        onOpenDispatchPresets: () => called.push('presets'),
        dispatchPresetHint: 'Codex · gpt-5',
        onBrowse: () => undefined,
        onGoal: () => undefined,
        close: () => called.push('close'),
      }),
    );
  });

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'composer-menu-attach' }).props.onClick();
    renderer.root.findByProps({ 'data-testid': 'composer-menu-manual-dispatch' }).props.onClick();
    renderer.root.findByProps({ 'data-testid': 'composer-menu-dispatch-presets' }).props.onClick();
  });

  assert.deepEqual(called, ['close', 'attach', 'close', 'manual_dispatch', 'close', 'presets']);
  renderer.unmount();
});

// ---------------------------------------------------------------------------
// 5. Inline TimelinePlanCard & plan grouping in timeline overlays
// ---------------------------------------------------------------------------

test('interleaveTimelineOverlays groups awaiting_approval tasks into chronological plan cards and TimelinePlanCard submits preset overrides + remember policy', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const events: StoredEvent[] = [
    { threadId: 'main-1', seq: 1, turnId: 't1', type: 'turn.started', ts: '2026-12-06T10:00:00Z', data: { text: 'Split work' } },
    { threadId: 'main-1', seq: 2, turnId: 't1', type: 'message.delta', ts: '2026-12-06T10:00:05Z', data: { text: 'Proposed plan ready.' } },
    { threadId: 'main-1', seq: 3, turnId: 't1', type: 'turn.done', ts: '2026-12-06T10:00:06Z', data: {} },
  ];
  const groups = groupByTurn(buildTimeline(events).items);
  const pendingA = makeTask({ id: 'tp-1', planId: 'plan_abc', title: 'Fix HTML preview', status: 'awaiting_approval', createdAt: '2026-12-06T10:00:04Z' });
  const pendingB = makeTask({ id: 'tp-2', planId: 'plan_abc', title: 'Add gallery lightbox', status: 'awaiting_approval', createdAt: '2026-12-06T10:00:04Z' });
  const classified: ClassifiedLoopTask[] = [pendingA, pendingB].map((task) => ({
    task,
    bucket: 'needs_you',
    stateKey: 'waiting',
    tone: 'waiting',
    isWaiting: true,
    isReviewing: false,
    activeGrant: null,
    supervisable: false,
  }));

  const overlays = interleaveTimelineOverlays(groups, classified, []);
  const afterT1 = overlays.afterGroup.get(0) ?? [];
  assert.equal(afterT1.length, 1);
  assert.equal(afterT1[0]!.kind, 'plan');
  if (afterT1[0]!.kind === 'plan') {
    assert.equal(afterT1[0]!.planId, 'plan_abc');
    assert.equal(afterT1[0]!.tasks.length, 2);
  }

  // Render TimelinePlanCard: default state shows muted single-value chips + Start / Edit / Cancel,
  // with zero inline nested `.timeline-plan-chooser` dropdowns.
  const agents: AgentInfo[] = [
    { id: 'codex', label: 'Codex', icon: '', available: true, capabilities: { effortLevels: ['medium', 'high'] } } as AgentInfo,
    { id: 'claude', label: 'Claude', icon: '', available: true, capabilities: { effortLevels: ['medium', 'high'] } } as AgentInfo,
  ];
  const modelsByAgent: Record<string, ModelOption[]> = {
    codex: [{ id: 'gpt-5', label: 'GPT-5' }],
    claude: [{ id: 'claude-sonnet-4-5', label: 'Claude Sonnet 4.5' }],
  };
  const settings: DispatchPresetSettings = {
    customPresets: [
      { id: 'custom-claude', name: 'Claude 深度', agent: 'claude', model: 'claude-sonnet-4-5', effort: 'high', permissionMode: 'auto_edit' },
    ],
    globalDefaultPresetId: null,
    threadDefaults: {},
    autoDispatchWithPreset: false,
  };
  let submitted: TimelinePlanCardSubmit | null = null;

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(
      createElement(TimelinePlanCard, {
        mode: 'approval',
        planId: 'plan_abc',
        initialTasks: classified,
        agents,
        modelsByAgent,
        settings,
        threadId: 'main-1',
        onConfirm: async (payload) => { submitted = payload; },
        onCancel: async () => undefined,
      }),
    );
  });

  // Default card: 3 action buttons (Start / Edit / Cancel), 3 muted chips per task, zero inline choosers,
  // multi-task shows quiet task count and indices, and no edit sheet open yet.
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-card-start' }).length, 1);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-card-edit' }).length, 1);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-card-cancel' }).length, 1);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-card-preset-chip' }).length, 2);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-card-workspace-chip' }).length, 2);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-card-permission-chip' }).length, 2);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-card-preset-chooser' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-card-env-chooser' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ className: 'timeline-plan-chooser' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-edit-sheet' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-card-task-count' }).length, 1);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-card-task-num' }).length, 2);

  // Click preset chip on task 0 -> opens standalone PlanEditSheet (zero inline chooser, zero preset list wall, zero raw <select>).
  const presetChips = renderer.root.findAllByProps({ 'data-testid': 'plan-card-preset-chip' });
  await act(async () => { presetChips[0]!.props.onClick(); });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-edit-sheet' }).length, 1);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-card-preset-chooser' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-edit-presets' }).length, 0, 'PlanEditSheet must NOT mix a preset list into task editing');
  assert.equal(renderer.root.findAllByType('select').length, 0, 'PlanEditSheet must use LoopX composer Popover/ModelPicker instead of raw <select>');

  // Switch task 0 Agent -> Claude via Agent Popover, set Model & Effort via real ModelPicker,
  // switch to task 1 tab inside sheet and set workspace to readonly via Workspace Popover, then apply ('完成').
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'plan-edit-agent' }).props.onClick();
  });
  await act(async () => {
    renderer.root.findByProps({ 'data-agent-id': 'claude' }).props.onClick();
  });
  const modelPicker = renderer.root.findByType(ModelPicker);
  await act(async () => {
    modelPicker.props.onModel('claude-sonnet-4-5');
    modelPicker.props.onEffort('high');
  });
  const taskTabs = renderer.root.findAllByProps({ 'data-testid': 'plan-edit-task-tab' });
  assert.equal(taskTabs.length, 2);
  await act(async () => { taskTabs[1]!.props.onClick(); });
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'plan-edit-workspace' }).props.onClick();
  });
  await act(async () => {
    renderer.root.findByProps({ 'data-workspace': 'readonly' }).props.onClick();
  });
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'plan-edit-done' }).props.onClick();
  });

  // Sheet closes and card chips reflect the updated defaults immediately.
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-edit-sheet' }).length, 0);
  const updatedPresetChips = renderer.root.findAllByProps({ 'data-testid': 'plan-card-preset-chip' });
  assert.match(textOf(updatedPresetChips[0]!), /Claude.*Claude Sonnet 4\.5/);

  // Opening sheet via Edit button, switching Agent via Popover, and clicking Cancel discards uncommitted edits cleanly.
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'plan-card-edit' }).props.onClick();
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-edit-sheet' }).length, 1);
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'plan-edit-agent' }).props.onClick();
  });
  await act(async () => {
    renderer.root.findByProps({ 'data-agent-id': 'codex' }).props.onClick();
  });
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'plan-edit-cancel' }).props.onClick();
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-edit-sheet' }).length, 0);
  assert.match(textOf(renderer.root.findAllByProps({ 'data-testid': 'plan-card-preset-chip' })[0]!), /Claude.*Claude Sonnet 4\.5/);

  // Minimalist footer: 3 side-by-side remember pills are gone; replaced by a single-line checkbox + progressive global toggle.
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-card-remember-once' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-card-remember-thread' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-card-remember-global' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'plan-card-remember-scope-toggle' }).length, 0);

  // Check remember checkbox -> defaults to 'thread' and reveals subtle '· 设为全局' toggle on the same line.
  const checkbox = renderer.root.findByProps({ 'data-testid': 'plan-card-remember-checkbox' });
  assert.equal(checkbox.props.checked, false);
  await act(async () => {
    checkbox.props.onChange({ target: { checked: true } });
  });
  let toggle = renderer.root.findByProps({ 'data-testid': 'plan-card-remember-scope-toggle' });
  assert.equal(toggle.props['data-remember-target'], 'thread');

  // Click progressive toggle -> switches to 'global', then click again -> back to 'thread'.
  await act(async () => {
    toggle.props.onClick();
  });
  toggle = renderer.root.findByProps({ 'data-testid': 'plan-card-remember-scope-toggle' });
  assert.equal(toggle.props['data-remember-target'], 'global');
  await act(async () => {
    toggle.props.onClick();
  });
  toggle = renderer.root.findByProps({ 'data-testid': 'plan-card-remember-scope-toggle' });
  assert.equal(toggle.props['data-remember-target'], 'thread');

  await act(async () => {
    await renderer.root.findByProps({ 'data-testid': 'plan-card-start' }).props.onClick();
  });

  assert.ok(submitted);
  const res = submitted as TimelinePlanCardSubmit;
  assert.equal(res.mode, 'approval');
  assert.equal(res.planId, 'plan_abc');
  assert.equal(res.remember, 'thread');
  assert.equal(res.rememberScope, 'thread');
  assert.equal(res.overrides[0]!.agent, 'claude');
  assert.equal(res.overrides[0]!.model, 'claude-sonnet-4-5');
  assert.equal(res.overrides[0]!.effort, 'high');
  assert.equal(res.overrides[1]!.workspace, 'none');
  assert.equal(res.overrides[1]!.readonly, true);
  renderer.unmount();
});

test('formatPresetOptionDisplay deduplicates identical name/detail labels and keeps distinct custom names', () => {
  const agents: AgentInfo[] = [
    { id: 'codex', label: 'Codex', icon: '', available: true, capabilities: {} } as AgentInfo,
    { id: 'claude', label: 'Claude', icon: '', available: true, capabilities: {} } as AgentInfo,
  ];
  const modelsByAgent: Record<string, ModelOption[]> = {
    codex: [{ id: 'gpt-5.4', label: 'GPT-5.4' }],
  };
  // Identical (case-insensitive) -> detail must be null (no duplicated text).
  const dup = formatPresetOptionDisplay(
    { name: 'codex · gpt-5.4 · 高', agent: 'codex', model: 'gpt-5.4', effort: 'high' },
    agents,
    modelsByAgent,
  );
  assert.equal(dup.primary, 'codex · gpt-5.4 · 高');
  assert.equal(dup.detail, null);

  // Distinct custom short name -> keeps primary name and muted detail.
  const custom = formatPresetOptionDisplay(
    { name: 'Codex 主力', agent: 'codex', model: 'gpt-5.4', effort: 'high' },
    agents,
    modelsByAgent,
  );
  assert.equal(custom.primary, 'Codex 主力');
  assert.equal(custom.detail, 'Codex · GPT-5.4 · 高');
});

test('TimelinePlanCard hides single-task count/number clutter, hides remember checkbox for readonly-only plans, and normalizes permissions via PlanEditSheet by agent capabilities', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const agents: AgentInfo[] = [
    {
      id: 'claude',
      label: 'Claude',
      icon: '',
      available: true,
      capabilities: { effortLevels: ['medium', 'high'], permissionModes: ['ask', 'auto_edit', 'full_access'] },
    } as unknown as AgentInfo,
    {
      id: 'traex',
      label: 'TraeX',
      icon: '',
      available: true,
      capabilities: { effortLevels: ['medium'], permissionModes: ['auto_edit', 'full_access'] },
    } as unknown as AgentInfo,
    {
      id: 'oar',
      label: 'OAR',
      icon: '',
      available: true,
      capabilities: { effortLevels: [], permissionModes: ['full_access'], defaultPermissionMode: 'full_access' },
    } as unknown as AgentInfo,
    {
      id: 'pi',
      label: 'Pi',
      icon: '',
      available: true,
      capabilities: { effortLevels: [], permissionModes: [] },
    } as unknown as AgentInfo,
  ];
  const settings: DispatchPresetSettings = {
    customPresets: [
      { id: 'p-traex-ro', name: 'TraeX Preset', agent: 'traex', model: 'traex-1', effort: 'medium', permissionMode: 'read_only' },
      { id: 'p-oar', name: 'OAR Preset', agent: 'oar', model: null, effort: null, permissionMode: 'auto_edit' },
      { id: 'p-pi', name: 'Pi Preset', agent: 'pi', model: null, effort: null, permissionMode: 'full_access' },
    ],
    globalDefaultPresetId: null,
    threadDefaults: {},
    autoDispatchWithPreset: false,
  };

  // 1. Single-task readonly plan hides task count badge, task number circle, and remember checkbox, and submits rememberScope='none'.
  const roTask = makeTask({
    id: 'tp-ro',
    planId: 'plan_ro',
    title: 'Inspect logs read-only',
    status: 'awaiting_approval',
    readonly: true,
    agent: 'claude',
    permissionMode: 'read_only',
    workspacePolicy: 'none',
  });
  const roClassified: ClassifiedLoopTask[] = [{
    task: roTask,
    bucket: 'needs_you',
    stateKey: 'waiting',
    tone: 'waiting',
    isWaiting: true,
    isReviewing: false,
    activeGrant: null,
    supervisable: false,
  }];
  let roSubmitted: TimelinePlanCardSubmit | null = null;
  let roRenderer!: ReactTestRenderer;
  await act(async () => {
    roRenderer = create(
      createElement(TimelinePlanCard, {
        mode: 'approval',
        planId: 'plan_ro',
        initialTasks: roClassified,
        agents,
        settings,
        threadId: 'main-1',
        onConfirm: async (payload) => { roSubmitted = payload; },
        onCancel: async () => undefined,
      }),
    );
  });
  assert.equal(roRenderer.root.findAllByProps({ 'data-testid': 'plan-card-task-count' }).length, 0);
  assert.equal(roRenderer.root.findAllByProps({ 'data-testid': 'plan-card-task-num' }).length, 0);
  assert.equal(roRenderer.root.findAllByProps({ 'data-testid': 'plan-card-remember-row' }).length, 0);
  await act(async () => {
    await roRenderer.root.findByProps({ 'data-testid': 'plan-card-start' }).props.onClick();
  });
  assert.equal((roSubmitted as TimelinePlanCardSubmit | null)?.rememberScope, 'none');

  // 2. Open PlanEditSheet via Edit button, switch from read_only claude -> traex (no read_only/ask):
  //    permission normalizes to auto_edit & workspace to new; composer-style Popovers only expose supported modes.
  await act(async () => {
    roRenderer.root.findByProps({ 'data-testid': 'plan-card-edit' }).props.onClick();
  });
  await act(async () => {
    roRenderer.root.findByProps({ 'data-testid': 'plan-edit-agent' }).props.onClick();
  });
  await act(async () => {
    roRenderer.root.findByProps({ 'data-agent-id': 'traex' }).props.onClick();
  });
  await act(async () => {
    roRenderer.root.findByProps({ 'data-testid': 'plan-edit-permission' }).props.onClick();
  });
  const permOptionValues = roRenderer.root
    .findAllByProps({ 'data-testid': 'plan-edit-permission-option' })
    .map((opt) => opt.props['data-permission']);
  assert.deepEqual(permOptionValues, ['auto_edit', 'full_access']);
  await act(async () => {
    roRenderer.root.findByProps({ 'data-testid': 'plan-edit-permission' }).props.onClick();
  });
  await act(async () => {
    roRenderer.root.findByProps({ 'data-testid': 'plan-edit-workspace' }).props.onClick();
  });
  const wsOptionValues = roRenderer.root
    .findAllByProps({ 'data-testid': 'plan-edit-workspace-option' })
    .map((opt) => opt.props['data-workspace']);
  assert.deepEqual(wsOptionValues, ['new', 'shared']);
  await act(async () => {
    roRenderer.root.findByProps({ 'data-testid': 'plan-edit-done' }).props.onClick();
  });
  // Now writable -> remember checkbox appears on card.
  assert.equal(roRenderer.root.findAllByProps({ 'data-testid': 'plan-card-remember-row' }).length, 1);

  // 3. Switch to OAR (only supports full_access) via workspace chip -> Agent Popover -> apply, check global remember.
  await act(async () => {
    roRenderer.root.findByProps({ 'data-testid': 'plan-card-workspace-chip' }).props.onClick();
  });
  await act(async () => {
    roRenderer.root.findByProps({ 'data-testid': 'plan-edit-agent' }).props.onClick();
  });
  await act(async () => {
    roRenderer.root.findByProps({ 'data-agent-id': 'oar' }).props.onClick();
  });
  assert.equal(roRenderer.root.findAllByProps({ 'data-testid': 'plan-edit-composer-bar' }).length, 1);
  assert.equal(roRenderer.root.findAllByProps({ 'data-testid': 'plan-edit-model-picker' }).length, 1);
  await act(async () => {
    roRenderer.root.findByProps({ 'data-testid': 'plan-edit-done' }).props.onClick();
  });
  await act(async () => {
    roRenderer.root.findByProps({ 'data-testid': 'plan-card-remember-checkbox' }).props.onChange({ target: { checked: true } });
  });
  await act(async () => {
    roRenderer.root.findByProps({ 'data-testid': 'plan-card-remember-scope-toggle' }).props.onClick();
  });
  let oarSubmitted: TimelinePlanCardSubmit | null = null;
  await act(async () => {
    roRenderer.update(
      createElement(TimelinePlanCard, {
        mode: 'approval',
        planId: 'plan_ro',
        initialTasks: roClassified,
        agents,
        settings,
        threadId: 'main-1',
        onConfirm: async (payload) => { oarSubmitted = payload; },
        onCancel: async () => undefined,
      }),
    );
  });
  await act(async () => {
    await roRenderer.root.findByProps({ 'data-testid': 'plan-card-start' }).props.onClick();
  });
  assert.equal((oarSubmitted as TimelinePlanCardSubmit | null)?.rememberScope, 'global');
  assert.equal((oarSubmitted as TimelinePlanCardSubmit | null)?.overrides[0]?.agent, 'oar');
  assert.equal((oarSubmitted as TimelinePlanCardSubmit | null)?.overrides[0]?.permissionMode, 'full_access');
  assert.equal((oarSubmitted as TimelinePlanCardSubmit | null)?.overrides[0]?.readonly, false);
  assert.equal((oarSubmitted as TimelinePlanCardSubmit | null)?.overrides[0]?.workspace, 'new');

  // 4. Switch to Pi via permission chip -> Agent Popover (empty permissionModes -> normalizes full_access to auto_edit).
  await act(async () => {
    roRenderer.root.findByProps({ 'data-testid': 'plan-card-permission-chip' }).props.onClick();
  });
  await act(async () => {
    roRenderer.root.findByProps({ 'data-testid': 'plan-edit-agent' }).props.onClick();
  });
  await act(async () => {
    roRenderer.root.findByProps({ 'data-agent-id': 'pi' }).props.onClick();
  });
  await act(async () => {
    roRenderer.root.findByProps({ 'data-testid': 'plan-edit-done' }).props.onClick();
  });
  await act(async () => {
    await roRenderer.root.findByProps({ 'data-testid': 'plan-card-start' }).props.onClick();
  });
  assert.equal((oarSubmitted as TimelinePlanCardSubmit | null)?.overrides[0]?.agent, 'pi');
  assert.equal((oarSubmitted as TimelinePlanCardSubmit | null)?.overrides[0]?.permissionMode, 'auto_edit');
  roRenderer.unmount();
});

test('DispatchSettingsSection edits remembered global defaults, toggles auto-dispatch, and clears per-thread overrides in Settings', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const agents: AgentInfo[] = [
    {
      id: 'claude',
      label: 'Claude Code',
      icon: '',
      available: true,
      capabilities: { effortLevels: ['medium', 'high'], permissionModes: ['ask', 'auto_edit', 'full_access'] },
    } as unknown as AgentInfo,
    {
      id: 'codex',
      label: 'Codex',
      icon: '',
      available: true,
      capabilities: { effortLevels: ['medium', 'high'], permissionModes: ['ask', 'auto_edit', 'full_access'] },
    } as unknown as AgentInfo,
  ];
  const modelsByAgent: Record<string, ModelOption[]> = {
    claude: [{ id: 'claude-opus-4-6', label: 'Claude Opus 4.6', isDefault: true }],
    codex: [{ id: 'gpt-5.4', label: 'GPT-5.4', isDefault: true }],
  };
  const patches: unknown[] = [];
  let current: DispatchPresetSettings = {
    customPresets: [],
    globalDefaultPresetId: 'builtin:claude',
    builtinSnapshots: {
      'builtin:claude': { agent: 'claude', model: 'claude-opus-4-6', effort: 'medium', permissionMode: 'auto_edit' },
    },
    threadDefaults: { 'th-1': 'builtin:claude' },
    autoDispatchByThread: { 'th-1': true },
    autoDispatchWithPreset: false,
  };
  const fakeApi = {
    patchDispatchPresets: async (patch: Record<string, unknown>) => {
      patches.push(patch);
      if (patch.upsertPreset) {
        const up = patch.upsertPreset as { id: string; name: string; agent: string; model: string | null; effort: string | null; permissionMode: 'auto_edit' };
        current = {
          ...current,
          customPresets: [{ ...up, builtin: false }],
          globalDefaultPresetId: (patch.globalDefaultPresetId as string | null) ?? current.globalDefaultPresetId,
        };
      }
      if ('autoDispatchWithPreset' in patch) {
        current = { ...current, autoDispatchWithPreset: Boolean(patch.autoDispatchWithPreset) };
      }
      if (patch.globalDefaultPresetId === null) {
        current = { ...current, globalDefaultPresetId: null };
      }
      if (patch.threadDefault && (patch.threadDefault as { presetId: string | null }).presetId === null) {
        const tid = (patch.threadDefault as { threadId: string }).threadId;
        const nextThreadDefaults = { ...current.threadDefaults };
        delete nextThreadDefaults[tid];
        const nextAuto = { ...(current.autoDispatchByThread ?? {}) };
        delete nextAuto[tid];
        current = { ...current, threadDefaults: nextThreadDefaults, autoDispatchByThread: nextAuto };
      }
      return current;
    },
  } as unknown as Api;

  let renderer!: ReactTestRenderer;
  const renderSection = (settings: DispatchPresetSettings) =>
    createElement(DispatchSettingsSection, {
      api: fakeApi,
      agents,
      modelsByAgent,
      threads: [{ id: 'th-1', title: 'Mobile PlanCard Polish' } as unknown as Thread],
      settings,
      onSettingsChange: (next) => {
        current = next;
        renderer.update(renderSection(next));
      },
    });

  await act(async () => {
    renderer = create(renderSection(current));
  });

  // Switch global default agent -> codex
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'dispatch-settings-agent' }).props.onClick();
  });
  await act(async () => {
    renderer.root.findByProps({ 'data-agent-id': 'codex' }).props.onClick();
  });
  assert.equal(current.globalDefaultPresetId, 'global_dispatch_default');
  assert.equal(current.customPresets[0]?.agent, 'codex');

  // Enable auto-dispatch globally via native switch toggle
  const autoSwitch = renderer.root.findByProps({ 'data-testid': 'dispatch-settings-auto-dispatch' });
  assert.equal(autoSwitch.props['aria-checked'], false);
  await act(async () => {
    autoSwitch.props.onClick();
  });
  assert.equal(current.autoDispatchWithPreset, true);
  assert.equal(
    renderer.root.findByProps({ 'data-testid': 'dispatch-settings-auto-dispatch' }).props['aria-checked'],
    true,
  );

  // Clear per-thread override
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'dispatch-settings-thread-row' }).length, 1);
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'dispatch-settings-clear-thread' }).props.onClick();
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'dispatch-settings-thread-row' }).length, 0);

  // Reset global default back to ask-before-dispatch
  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'dispatch-settings-reset' }).props.onClick();
  });
  assert.equal(current.globalDefaultPresetId, null);
  assert.equal(current.autoDispatchWithPreset, false);
  assert.ok(patches.length >= 4);
  renderer.unmount();
});

test('MainConversationDock deduplicates pending plan_approval cards already rendered inline as TimelinePlanCard while keeping summary pill and non-inline approvals', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const thread = {
    id: 'main-dedupe',
    title: 'Dedupe Loop',
    agent: 'claude',
    cwd: '/work/demo',
    cwdReal: '/work/demo',
    status: 'idle',
    queued: [],
    createdAt: '2026-12-06T10:00:00Z',
    updatedAt: '2026-12-06T10:00:00Z',
  } as unknown as Thread;
  const agents: AgentInfo[] = [
    { id: 'codex', label: 'Codex', icon: '', available: true, capabilities: {} } as AgentInfo,
  ];
  const inlinePlanTask = makeTask({
    id: 'tp-inline',
    planId: 'plan_inline_1',
    title: 'Inline plan task',
    status: 'awaiting_approval',
    threadId: null,
  });
  const planApprovalInline: StewardInlineCard = {
    id: 'plan:plan_inline_1',
    kind: 'plan_approval',
    planId: 'plan_inline_1',
    title: 'Inline plan task',
    ownerSteps: [],
    tasks: [],
    createdAt: '2026-12-06T10:00:00Z',
  };
  const planApprovalOrphan: StewardInlineCard = {
    id: 'plan:plan_orphan_2',
    kind: 'plan_approval',
    planId: 'plan_orphan_2',
    title: 'Orphan plan task without inline card',
    ownerSteps: ['outward'],
    tasks: [],
    createdAt: '2026-12-06T10:01:00Z',
  };
  const childApproval: StewardInlineCard = {
    id: 'approval:apr-child-1',
    kind: 'thread_approval',
    approvalId: 'apr-child-1',
    threadId: 'th-child-1',
    threadTitle: 'Child worker',
    title: 'Run npm publish',
    options: [{ optionId: 'allow', name: 'Allow', kind: 'allow_once' }],
  };

  const makeState = (cards: StewardInlineCard[], classified: ClassifiedLoopTask[]): LoopMatterState => ({
    scopeKey: 'main-dedupe:goal-1',
    surface: null,
    tasks: classified.map((c) => c.task),
    supervisionStatus: null,
    globalSupervisionEnabled: true,
    approvalCards: cards,
    approvalThreadIds: new Set(),
    classifiedTasks: classified,
    activeGrantsByTaskId: new Map(),
    hasAnyLoopGrant: false,
    standingIntent: null,
    eligibleTaskCount: 0,
    loopRecentEvents: [],
    supervisionUi: { panelOpen: false, busy: false, error: null, receipt: null, autoGrantedCount: 0 },
    setSupervisionPanelOpen: () => undefined,
    runSupervision: async () => null,
    reloadNow: () => undefined,
  });

  const inlineClassified: ClassifiedLoopTask[] = [{
    task: inlinePlanTask,
    bucket: 'needs_you',
    stateKey: 'waiting',
    tone: 'waiting',
    isWaiting: true,
    isReviewing: false,
    activeGrant: null,
    supervisable: false,
  }];

  const focusedPlans: string[] = [];
  let renderer!: ReactTestRenderer;
  const renderDock = (cards: StewardInlineCard[], classified: ClassifiedLoopTask[], inlinePlanIds?: ReadonlySet<string>) =>
    createElement(MainConversationDock, {
      api: {} as Api,
      token: 'tok',
      thread,
      goalId: 'goal-1',
      agents,
      threads: [thread],
      goal: undefined,
      attention: undefined,
      refreshTick: 0,
      sharedState: makeState(cards, classified),
      inlineDecision: true,
      ...(inlinePlanIds ? { inlinePlanIds } : {}),
      onFocusInlinePlan: (pid) => focusedPlans.push(pid),
      onOpenThread: () => undefined,
      onChanged: () => undefined,
    });

  // 1. Only inline plan pending -> bottom floating card does NOT auto-open; summary pill stays & focuses inline card on click.
  await act(async () => {
    renderer = create(renderDock([planApprovalInline], inlineClassified, new Set(['plan_inline_1'])));
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-approvals-card' }).length, 0);
  const pill = renderer.root.findByProps({ 'data-testid': 'wb-pill-approvals' });
  assert.ok(textOf(pill).includes('1'));
  await act(async () => {
    pill.props.onClick();
  });
  assert.deepEqual(focusedPlans, ['plan_inline_1']);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-approvals-card' }).length, 0);

  // 2. Inline plan + child thread_approval -> bottom floating card opens with ONLY child thread_approval (no duplicate inline plan row).
  await act(async () => {
    renderer.update(renderDock([planApprovalInline, childApproval], inlineClassified, new Set(['plan_inline_1'])));
  });
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-sup-approvals-card' }).length, 1);
  const rows = renderer.root.findAllByProps({ 'data-testid': 'wb-sup-row' });
  assert.equal(rows.length, 1);
  assert.equal(rows[0]!.props['data-card-id'], 'approval:apr-child-1');

  // 3. Plan approval WITHOUT an inline card -> still shown in bottom floating card so nothing is stranded.
  await act(async () => {
    renderer.update(renderDock([planApprovalOrphan], [], new Set()));
  });
  const orphanRows = renderer.root.findAllByProps({ 'data-testid': 'wb-sup-row' });
  assert.equal(orphanRows.length, 1);
  assert.equal(orphanRows[0]!.props['data-card-id'], 'plan:plan_orphan_2');
  renderer.unmount();
});

// ---------------------------------------------------------------------------
// 6. Patrol timeline Chinese readability & Fold.images extraction
// ---------------------------------------------------------------------------

test('formatPatrolEventDisplay strips raw agent_reported markers from first line and keeps technical details behind expand toggle', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const rawEvent: StewardSupervisionEventRecord = {
    id: 77,
    kind: 'review_pending_verification',
    taskId: 'task_x',
    threadId: 'th-task_x',
    turnId: 'turn-1',
    detail: 'agent_reported: 仅完成自述汇报，缺少独立验收 (supervision_not_authorized)',
    createdAt: '2026-12-06T10:12:00Z',
  };
  const formatted = formatPatrolEventDisplay(rawEvent, '重构图库灯箱');
  assert.equal(formatted.headline, '待核验结果');
  assert.doesNotMatch(formatted.summary, /agent_reported/i);
  assert.match(formatted.summary, /重构图库灯箱/);
  assert.ok(formatted.technicalDetail && /agent_reported/.test(formatted.technicalDetail));

  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(createElement(TimelinePatrolCard, { event: rawEvent, taskTitle: '重构图库灯箱' }));
  });
  const collapsedText = textOf(renderer.root);
  assert.doesNotMatch(collapsedText, /agent_reported/i);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-patrol-tech-detail' }).length, 0);

  await act(async () => {
    renderer.root.findByProps({ 'data-testid': 'wb-patrol-toggle' }).props.onClick();
  });
  const tech = renderer.root.findByProps({ 'data-testid': 'wb-patrol-tech-detail' });
  assert.match(textOf(tech), /agent_reported/);
  renderer.unmount();
});

test('extractWorkImagePaths extracts deduplicated local images from tool steps and notes while excluding remote URLs and attachments', () => {
  const entries: WorkEntry[] = [
    {
      kind: 'step',
      step: {
        id: 's1',
        title: 'Read captures/hero.png',
        kind: 'read',
        status: 'completed',
        input: { path: '/work/demo/captures/hero.png' },
        output: 'Generated /work/demo/captures/mobile.webp and skipped https://cdn.example.com/a.png //cdn.example.com/b.png /tmp/attachments/11111111-2222-3333-4444-555555555555/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee.png',
        diffs: [{ path: '/work/demo/assets/diagram.svg', oldText: null, newText: '<svg/>', added: 5, removed: 0 }],
        startedAt: '2026-12-06T10:00:00Z',
      },
    },
    {
      kind: 'note',
      key: 'n1',
      text: 'Preview saved at captures/final-check.jpg and duplicate captures/hero.png',
    },
  ];
  const paths = extractWorkImagePaths(entries, {
    roots: ['/work/demo'],
    precomputed: ['captures/hero.png'],
  });
  assert.deepEqual(paths, [
    'captures/hero.png',
    '/work/demo/assets/diagram.svg',
    '/work/demo/captures/mobile.webp',
    'captures/final-check.jpg',
  ]);
});
