import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createElement, type ComponentProps } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { ApiError, type Thread } from '../src/api.js';
import { Composer } from '../src/components/Composer.js';
import { t } from '../src/i18n/index.js';
import {
  runOptimisticMainSend,
  type OptimisticTurnsController,
  type PendingThreadCreation,
} from '../src/optimistic.js';

function setupDomGlobals(options: { finePointer?: boolean } = {}) {
  let finePointer = options.finePointer ?? true;
  const globals = ['React', 'window', 'document', 'localStorage', 'sessionStorage', 'requestAnimationFrame', 'cancelAnimationFrame', 'innerWidth', 'innerHeight'] as const;
  const previous = globals.map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)] as const);
  const localData = new Map<string, string>();
  const sessionData = new Map<string, string>();
  const makeStorage = (backing: Map<string, string>) => ({
    getItem: (key: string) => backing.get(key) ?? null,
    setItem: (key: string, value: string) => { backing.set(key, String(value)); },
    removeItem: (key: string) => { backing.delete(key); },
    clear: () => { backing.clear(); },
  });
  const localStorage = makeStorage(localData);
  const sessionStorage = makeStorage(sessionData);
  const win = Object.assign(new EventTarget(), {
    localStorage,
    sessionStorage,
    innerWidth: 1280,
    innerHeight: 800,
    matchMedia: (query: string) => Object.assign(new EventTarget(), {
      matches: query === '(pointer: fine)' ? finePointer : false,
    }),
    setTimeout,
    clearTimeout,
  });
  Object.assign(globalThis, {
    React: { createElement },
    window: win,
    innerWidth: 1280,
    innerHeight: 800,
    document: new EventTarget(),
    localStorage,
    sessionStorage,
    requestAnimationFrame: () => 0,
    cancelAnimationFrame() {},
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  return {
    localData,
    sessionData,
    setFinePointer(next: boolean) {
      finePointer = next;
    },
    restore() {
      for (const [key, descriptor] of previous) {
        if (descriptor) Object.defineProperty(globalThis, key, descriptor);
        else Reflect.deleteProperty(globalThis, key);
      }
    },
  };
}

const nodeMock = () => ({
  style: {},
  focus() {},
  blur() {},
  setSelectionRange() {},
  contains: () => false,
  closest: () => null,
  querySelector: () => null,
  getBoundingClientRect: () => ({ x: 0, y: 0, left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }),
});

function keyEvent(overrides: Partial<{
  key: string;
  shiftKey: boolean;
  metaKey: boolean;
  ctrlKey: boolean;
  altKey: boolean;
  isComposing: boolean;
  keyCode: number;
}> = {}) {  let prevented = false;
  return {
    event: {
      key: overrides.key ?? 'Enter',
      shiftKey: overrides.shiftKey ?? false,
      metaKey: overrides.metaKey ?? false,
      ctrlKey: overrides.ctrlKey ?? false,
      altKey: overrides.altKey ?? false,
      nativeEvent: {
        isComposing: overrides.isComposing ?? false,
        keyCode: overrides.keyCode ?? 13,
      },
      preventDefault() {
        prevented = true;
      },
      stopPropagation() {},
    },
    wasPrevented: () => prevented,
  };
}

function textOf(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (!node || typeof node !== 'object') return '';
  const children = (node as { children?: unknown[] }).children;
  return Array.isArray(children) ? children.map(textOf).join('') : '';
}

test('Composer keeps idle bar unchanged while supporting Enter/Cmd+Enter/Ctrl+Enter send, Shift+Enter newline, and IME guards', async () => {
  const env = setupDomGlobals({ finePointer: true });
  const submissions: Array<{ text: string; mode: string | undefined }> = [];
  const baseProps: ComponentProps<typeof Composer> = {
    draftKey: 'idle-thread',
    running: false,
    placeholder: 'Ask anything',
    onSend: (text, _images, _mentions, _videos, _onCreated, _references, _identity, mode) => {
      submissions.push({ text, mode });
    },
    onStop() {},
    header: null,
    left: null,
    right: null,
    commands: [],
    actions: [],
    hiddenCommands: [],
    onAction() {},
    attachBlocked: null,
    onError: msg => assert.fail(`unexpected error: ${msg}`),
    queued: [],
    onRemoveQueued() {},
    onEditQueued: async () => ({ text: '', images: [] }),
    onSendQueuedNow() {},
    restore: null,
    note: null,
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(createElement(Composer, baseProps), { createNodeMock: nodeMock });
    });
    const textarea = () => renderer!.root.findByType('textarea');
    const typeText = async (value: string) => {
      await act(async () => {
        textarea().props.onChange({
          target: { value, selectionStart: value.length, selectionEnd: value.length },
        });
      });
    };

    await typeText('hello idle');
    assert.equal(renderer!.root.findAllByProps({ 'data-composer-swap': 'true' }).length, 0, 'idle composer hides swap toggle');
    assert.equal(renderer!.root.findAll(n => n.props?.['data-composer-secondary'] !== undefined).length, 0, 'idle composer hides secondary mode pill');

    // Shift+Enter, Alt+Enter, and IME composing (isComposing / keyCode 229) never submit.
    for (const ignored of [
      keyEvent({ shiftKey: true }),
      keyEvent({ altKey: true }),
      keyEvent({ isComposing: true }),
      keyEvent({ keyCode: 229 }),
    ]) {
      await act(async () => {
        textarea().props.onKeyDown(ignored.event);
      });
      assert.equal(ignored.wasPrevented(), false);
    }
    assert.equal(submissions.length, 0);

    // Plain Enter while idle submits 'send'.
    const plain = keyEvent();
    await act(async () => {
      textarea().props.onKeyDown(plain.event);
    });
    assert.equal(plain.wasPrevented(), true);
    assert.deepEqual(submissions, [{ text: 'hello idle', mode: 'send' }]);

    // Ctrl+Enter and Cmd+Enter while idle still submit 'send'.
    await typeText('ctrl idle');
    const ctrl = keyEvent({ ctrlKey: true });
    await act(async () => {
      textarea().props.onKeyDown(ctrl.event);
    });
    assert.equal(ctrl.wasPrevented(), true);

    await typeText('cmd idle');
    const cmd = keyEvent({ metaKey: true });
    await act(async () => {
      textarea().props.onKeyDown(cmd.event);
    });
    assert.equal(cmd.wasPrevented(), true);
    assert.deepEqual(submissions, [
      { text: 'hello idle', mode: 'send' },
      { text: 'ctrl idle', mode: 'send' },
      { text: 'cmd idle', mode: 'send' },
    ]);
  } finally {
    await act(async () => renderer?.unmount());
    env.restore();
  }
});

test('Composer running Send stays queue-first by default with stale swap storage and no legacy ⇄ controls', async () => {
  const env = setupDomGlobals({ finePointer: true });
  // A previous build persisted this. It must no longer affect Enter, click, or initial mode.
  env.localData.set('loopx.original.swapQueueSteer', '1');
  const submissions: Array<{ text: string; mode: string | undefined }> = [];
  const baseProps: ComponentProps<typeof Composer> = {
    draftKey: 'running-thread',
    running: true,
    placeholder: 'Queue follow-up',
    onSend: (text, _images, _mentions, _videos, _onCreated, _references, _identity, mode) => {
      submissions.push({ text, mode });
    },
    onStop() {},
    header: null,
    left: null,
    right: null,
    commands: [],
    actions: [],
    hiddenCommands: [],
    onAction() {},
    attachBlocked: null,
    onError: msg => assert.fail(`unexpected error: ${msg}`),
    queued: [],
    onRemoveQueued() {},
    onEditQueued: async () => ({ text: '', images: [] }),
    onSendQueuedNow() {},
    canSteer: true,
    restore: null,
    note: null,
  };

  let composerUi: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      composerUi = create(createElement(Composer, baseProps), { createNodeMock: nodeMock });
    });

    const textarea = () => composerUi!.root.findByType('textarea');
    const typeText = async (value: string) => {
      await act(async () => {
        textarea().props.onChange({
          target: { value, selectionStart: value.length, selectionEnd: value.length },
        });
      });
    };
    const primarySendBtn = () => composerUi!.root.findByProps({ 'data-split-send-primary': 'true' });

    await typeText('queue by enter');
    assert.equal(composerUi!.root.findAllByProps({ 'data-composer-swap': 'true' }).length, 0);
    assert.equal(composerUi!.root.findAll(n => n.props?.['data-composer-secondary'] !== undefined).length, 0);
    assert.equal(composerUi!.root.findAllByProps({ 'data-composer-swap': true }).length, 0);
    assert.equal(composerUi!.root.findAllByProps({ 'data-split-send-toggle': 'true' }).length, 1);
    assert.equal(composerUi!.root.findByProps({ 'data-split-send': 'true' }).props['data-send-mode'], 'queue');
    assert.equal(primarySendBtn().props['aria-label'], t('composer.queueSend'));
    assert.equal(primarySendBtn().props.title, t('composer.split.queueTitle'));

    // Shift+Enter and IME composition never submit during active turns.
    const shiftEnter = keyEvent({ shiftKey: true });
    const imeEnter = keyEvent({ isComposing: true, keyCode: 229 });
    await act(async () => {
      textarea().props.onKeyDown(shiftEnter.event);
      textarea().props.onKeyDown(imeEnter.event);
    });
    assert.equal(shiftEnter.wasPrevented(), false);
    assert.equal(imeEnter.wasPrevented(), false);
    assert.equal(submissions.length, 0);

    // Touch pointer plain Enter does not submit, whereas desktop fine pointer plain Enter queues.
    env.setFinePointer(false);
    const touchEnter = keyEvent();
    await act(async () => {
      textarea().props.onKeyDown(touchEnter.event);
    });
    assert.equal(touchEnter.wasPrevented(), false);
    assert.equal(submissions.length, 0);
    env.setFinePointer(true);

    const enterQueue = keyEvent();
    await act(async () => {
      textarea().props.onKeyDown(enterQueue.event);
    });
    assert.equal(enterQueue.wasPrevented(), true);
    assert.deepEqual(submissions, [{ text: 'queue by enter', mode: 'queue' }]);

    // Clicking Send also queues despite the stale persisted swap flag.
    await typeText('queue by send button');
    await act(async () => {
      primarySendBtn().props.onClick();
    });
    await act(async () => { await new Promise(resolve => setImmediate(resolve)); });
    assert.deepEqual(submissions.at(-1), { text: 'queue by send button', mode: 'queue' });

    // The explicit keyboard chord remains a deliberate power-user steer, never the default.
    await typeText('explicit cmd+enter steer');
    await act(async () => {
      textarea().props.onKeyDown(keyEvent({ metaKey: true }).event);
    });
    await act(async () => { await new Promise(resolve => setImmediate(resolve)); });
    assert.deepEqual(submissions.at(-1), { text: 'explicit cmd+enter steer', mode: 'steer' });
    assert.equal(env.localData.get('loopx.original.swapQueueSteer'), '1', 'the stale key is neither read nor rewritten');
  } finally {
    await act(async () => {
      composerUi?.unmount();
    });
    env.restore();
  }
});

function activeComposerProps(
  onSend: ComponentProps<typeof Composer>['onSend'],
  draftKey: string,
  canSteer: boolean,
): ComponentProps<typeof Composer> {
  return {
    draftKey,
    running: true,
    placeholder: 'Queue follow-up',
    onSend,
    onStop() {},
    header: null,
    left: null,
    right: null,
    commands: [],
    actions: [],
    hiddenCommands: [],
    onAction() {},
    attachBlocked: null,
    onError: msg => assert.fail(`unexpected error: ${msg}`),
    queued: [],
    onRemoveQueued() {},
    onEditQueued: async () => ({ text: '', images: [] }),
    onSendQueuedNow() {},
    canSteer,
    restore: null,
    note: null,
  };
}

test('Composer split menu switches the session default; Enter follows it and Cmd/Ctrl+Enter sends the opposite once', async () => {
  const env = setupDomGlobals({ finePointer: true });
  env.localData.set('loopx.original.swapQueueSteer', '1');
  const submissions: Array<{ text: string; mode: string | undefined }> = [];
  const onSend: ComponentProps<typeof Composer>['onSend'] = (text, _images, _mentions, _videos, _created, _refs, _identity, mode) => {
    submissions.push({ text, mode });
  };
  const props = activeComposerProps(onSend, 'split-session-a', true);
  let ui: ReactTestRenderer | undefined;
  try {
    await act(async () => { ui = create(createElement(Composer, props), { createNodeMock: nodeMock }); });
    const textarea = () => ui!.root.findByType('textarea');
    const typeText = async (value: string) => {
      await act(async () => {
        textarea().props.onChange({ target: { value, selectionStart: value.length, selectionEnd: value.length } });
      });
    };
    const submitKey = async (event: ReturnType<typeof keyEvent>['event']) => {
      await act(async () => {
        textarea().props.onKeyDown(event);
        await new Promise(resolve => setImmediate(resolve));
      });
    };
    const split = () => ui!.root.findByProps({ 'data-split-send': 'true' });
    const primary = () => ui!.root.findByProps({ 'data-split-send-primary': 'true' });
    const option = (mode: 'queue' | 'steer') => ui!.root.findByProps({ 'data-split-send-option': mode });

    // Empty active composer keeps the circular stop; content reveals the split.
    assert.equal(ui!.root.findAllByProps({ 'data-split-send': 'true' }).length, 0);
    assert.ok(ui!.root.findByProps({ 'aria-label': t('composer.stop') }));
    await typeText('enter will insert');
    assert.equal(split().props['data-send-mode'], 'queue');
    assert.doesNotMatch(String(split().props.className), /is-steer-default/);
    assert.equal(ui!.root.findAllByProps({ 'data-composer-swap': 'true' }).length, 0);
    assert.equal(ui!.root.findAll(n => n.props?.className === 'composer-secondary-send').length, 0);

    let toggle = ui!.root.findByProps({ 'data-split-send-toggle': 'true' });
    assert.equal(toggle.props['aria-haspopup'], 'menu');
    assert.equal(toggle.props['aria-expanded'], false);
    await act(async () => { toggle.props.onClick(); });
    toggle = ui!.root.findByProps({ 'data-split-send-toggle': 'true' });
    assert.equal(toggle.props['aria-expanded'], true);
    const menu = ui!.root.findAllByProps({ role: 'menu' })
      .find(node => node.props['aria-label'] === t('composer.split.menuLabel'))!;
    assert.match(String(menu.props.className), /pop-panel anchored-pop/);
    assert.equal(option('queue').props['aria-checked'], true);
    assert.equal(option('steer').props['aria-checked'], false);
    assert.match(textOf(option('queue')), /✓/);
    assert.match(textOf(option('queue')), new RegExp(t('composer.split.queueMenu').replace(/[.*+?^${}()|[\]\\]/g, '\\$&')));
    assert.match(textOf(option('queue')), /Enter/);
    assert.match(textOf(option('steer')), /⌘↩/);

    await act(async () => { option('steer').props.onClick(); });
    assert.equal(split().props['data-send-mode'], 'steer');
    assert.match(String(split().props.className), /is-steer-default/);
    assert.equal(primary().props['data-send-mode'], 'steer');
    assert.match(textOf(primary()), new RegExp(`^${t('composer.split.steer')}$`));

    // Reopening reflects the new default with a checkmark.
    await act(async () => { ui!.root.findByProps({ 'data-split-send-toggle': 'true' }).props.onClick(); });
    assert.equal(option('steer').props['aria-checked'], true);
    assert.equal(option('queue').props['aria-checked'], false);
    await act(async () => { option('steer').props.onClick(); });

    const enter = keyEvent();
    await submitKey(enter.event);
    assert.equal(enter.wasPrevented(), true);
    assert.deepEqual(submissions.at(-1), { text: 'enter will insert', mode: 'steer' });

    await typeText('cmd temporarily queues');
    assert.equal(split().props['data-send-mode'], 'steer', 'sending does not reset the active default');
    await submitKey(keyEvent({ metaKey: true }).event);
    assert.deepEqual(submissions.at(-1), { text: 'cmd temporarily queues', mode: 'queue' });

    await typeText('ctrl also queues');
    assert.equal(split().props['data-send-mode'], 'steer', 'opposite chords never mutate the default');
    await submitKey(keyEvent({ ctrlKey: true }).event);
    assert.deepEqual(submissions.at(-1), { text: 'ctrl also queues', mode: 'queue' });

    // Switching sessions mounts a fresh safe queue default despite stale global storage.
    await act(async () => {
      ui!.update(createElement(Composer, { ...props, draftKey: 'split-session-b' }));
    });
    await typeText('new session starts queued');
    assert.equal(split().props['data-send-mode'], 'queue');
    await submitKey(keyEvent().event);
    assert.deepEqual(submissions.at(-1), { text: 'new session starts queued', mode: 'queue' });
    assert.equal(env.localData.get('loopx.original.swapQueueSteer'), '1');
  } finally {
    await act(async () => { ui?.unmount(); });
    env.restore();
  }
});

test('Composer without live steering renders no chevron and both Enter chords stay strict queue', async () => {
  const env = setupDomGlobals({ finePointer: true });
  const submissions: Array<{ text: string; mode: string | undefined }> = [];
  const props = activeComposerProps((text, _i, _m, _v, _c, _r, _id, mode) => {
    submissions.push({ text, mode });
  }, 'strict-session', false);
  let ui: ReactTestRenderer | undefined;
  try {
    await act(async () => { ui = create(createElement(Composer, props), { createNodeMock: nodeMock }); });
    const typeAndSend = async (text: string, meta = false) => {
      await act(async () => {
        const textarea = ui!.root.findByType('textarea');
        textarea.props.onChange({ target: { value: text, selectionStart: text.length, selectionEnd: text.length } });
      });
      await act(async () => {
        ui!.root.findByType('textarea').props.onKeyDown(keyEvent(meta ? { metaKey: true } : {}).event);
        await new Promise(resolve => setImmediate(resolve));
      });
    };

    await typeAndSend('plain enter queues');
    const strict = ui!.root.findAllByProps({ 'data-split-send': 'true' });
    assert.equal(strict.length, 0, 'after sending the draft is empty again');
    assert.deepEqual(submissions.at(-1), { text: 'plain enter queues', mode: 'queue' });

    await act(async () => {
      ui!.root.findByType('textarea').props.onChange({ target: { value: 'inspect strict', selectionStart: 14, selectionEnd: 14 } });
    });
    assert.equal(ui!.root.findAllByProps({ 'data-split-send-toggle': 'true' }).length, 0);
    assert.match(String(ui!.root.findByProps({ 'data-split-send': 'true' }).props.className), /is-strict/);
    assert.equal(ui!.root.findAllByProps({ 'data-split-send-option': 'steer' }).length, 0);
    await typeAndSend('cmd also queues', true);
    assert.deepEqual(submissions.at(-1), { text: 'cmd also queues', mode: 'queue' });
    assert.ok(submissions.every(item => item.mode === 'queue'));
  } finally {
    await act(async () => { ui?.unmount(); });
    env.restore();
  }
});

test('runOptimisticMainSend forwards mode=steer to api.sendQueuedNow instead of leaving the message queued', async () => {
  const makeThread = (): Thread => ({
    id: 't-running',
    agent: 'codex',
    cwd: '/repo',
    cwdReal: '/repo',
    title: 'Running thread',
    agentSessionId: 'sess-1',
    status: 'running',
    pinned: false,
    workMode: 'execute',
    speed: null,
    permissionMode: 'full_access',
    model: null,
    effort: null,
    archivedAt: null,
    sectionId: null,
    forkedFrom: null,
    worktree: null,
    scratch: false,
    unread: false,
    preview: 'Running',
    terminalActivity: false,
    waiting: false,
    queued: [],
    runningSince: '2026-12-19T00:00:00Z',
    resumeCommand: null,
    createdAt: '2026-12-19T00:00:00Z',
    updatedAt: '2026-12-19T00:00:00Z',
  });

  let threads: Thread[] = [makeThread()];
  const steered: Array<{ threadId: string; queuedId: string }> = [];
  let failWith404 = false;
  let refreshCount = 0;
  let seq = 0;
  const optimistic: OptimisticTurnsController = {
    turns: [],
    add() {},
    bindTurnId() {},
    migrateThread() {},
    remove() {},
    reconcile() {},
    imageBlob: () => null,
    hasForThread: () => false,
  };

  const api = {
    demo: false,
    createThread: async () => { throw new Error('unused'); },
    setWriting: async () => { throw new Error('unused'); },
    dispatchTeam: async () => { throw new Error('unused'); },
    startTurn: async () => ({ queued: true as const, id: `q-${++seq}`, position: 1 }),
    sendQueuedNow: async (threadId: string, queuedId: string) => {
      steered.push({ threadId, queuedId });
      if (failWith404) throw new ApiError('no such waiting message', {}, 404);
    },
    uploadVideo: async () => { throw new Error('unused'); },
    deleteThread: async () => undefined,
    thread: async () => makeThread(),
    historyPage: async () => ({ events: [], hasOlder: false, nextCursor: null, snapshotSeq: 0, total: 0 }),
  };

  const send = (text: string, mode?: 'send' | 'queue' | 'steer') => runOptimisticMainSend({
    api,
    selectedId: 't-running',
    selected: threads[0]!,
    running: true,
    events: [],
    draftTeam: null,
    draftAgent: 'codex',
    draftCwd: '/repo',
    draftScratch: false,
    draftPermission: 'full_access',
    draftWorkMode: 'execute',
    draftModel: null,
    draftEffort: null,
    draftSpeed: null,
    draftSectionId: null,
    draftWorktree: false,
    draftWriting: null,
    hasWorktreeOffer: false,
    draftCollaboration: false,
    collaborationDirectories: [],
    startingDefaults: {},
    memberPermission: 'full_access',
    text,
    images: [],
    isNewThread: false,
    videos: [],
    references: [],
    mode,
    teamAttachmentsError: 'no attachments',
    setThreads: updater => { threads = typeof updater === 'function' ? updater(threads) : updater; },
    setSelectedId() {},
    setView() {},
    setDraftWriting() {},
    setDraftSectionId() {},
    setDraftWorktree() {},
    setDraftTeam() {},
    pinnedThreadIds: { current: new Set<string>() },
    shownThread: { current: 't-running' },
    stickToBottom: { current: false },
    optimistic,
    pendingCreations: { current: new Map<string, PendingThreadCreation>() },
    refreshThreads: () => { refreshCount += 1; },
  });

  // Queue mode keeps the item in threads[0].queued without calling sendQueuedNow.
  await send('wait for next turn', 'queue');
  assert.equal(steered.length, 0);
  assert.equal(threads[0]!.queued.length, 1);
  assert.equal(threads[0]!.queued[0]!.id, 'q-1');

  // Steer mode immediately promotes the queued item via sendQueuedNow without appending a local queue preview.
  threads = [makeThread()];
  await send('steer right now', 'steer');
  assert.deepEqual(steered, [{ threadId: 't-running', queuedId: 'q-2' }]);
  assert.equal(threads[0]!.queued.length, 0);

  // A 404 from sendQueuedNow (turn ended and already popped q-3) settles cleanly without throwing.
  failWith404 = true;
  await send('steer as turn finishes', 'steer');
  assert.deepEqual(steered.at(-1), { threadId: 't-running', queuedId: 'q-3' });
  assert.equal(refreshCount, 3);
});
