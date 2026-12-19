import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createElement, type ComponentProps } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { ApiError, type Thread } from '../src/api.js';
import { Composer } from '../src/components/Composer.js';
import {
  OriginalConversationComposer,
  SWAP_QUEUE_STEER_KEY,
} from '../src/components/OriginalConversationComposer.js';
import { t } from '../src/i18n/index.js';
import {
  runOptimisticMainSend,
  type OptimisticTurnsController,
  type PendingThreadCreation,
} from '../src/optimistic.js';

function setupDomGlobals(options: { finePointer?: boolean } = {}) {
  let finePointer = options.finePointer ?? true;
  const globals = ['React', 'window', 'document', 'localStorage', 'sessionStorage', 'requestAnimationFrame', 'cancelAnimationFrame'] as const;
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
    matchMedia: (query: string) => Object.assign(new EventTarget(), {
      matches: query === '(pointer: fine)' ? finePointer : false,
    }),
    setTimeout,
    clearTimeout,
  });
  Object.assign(globalThis, {
    React: { createElement },
    window: win,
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
}> = {}) {
  let prevented = false;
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

test('Composer active turn defaults Enter to queue and Cmd/Ctrl+Enter to steer, and syncs ⇄ swap toggle with OriginalConversationComposer', async () => {
  const env = setupDomGlobals({ finePointer: true });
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
    restore: null,
    note: null,
  };
  const originalTarget = {
    sessionId: 'orig-1',
    goalId: 'goal-1',
    agentId: 'builder',
    instance: 'inst-1',
    updatedAt: null,
  };

  let composerUi: ReactTestRenderer | undefined;
  let originalUi: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      composerUi = create(createElement(Composer, baseProps), { createNodeMock: nodeMock });
      originalUi = create(createElement(OriginalConversationComposer, {
        target: originalTarget,
        activeTurn: { turnId: 'turn-1', status: 'running', eventsPath: '/events', startedAt: null },
        onHistory() {},
      }));
    });

    const textarea = () => composerUi!.root.findByType('textarea');
    const typeText = async (value: string) => {
      await act(async () => {
        textarea().props.onChange({
          target: { value, selectionStart: value.length, selectionEnd: value.length },
        });
      });
    };

    // Empty running box keeps bar uncluttered (only stop button, no swap or secondary button).
    assert.equal(composerUi!.root.findAllByProps({ 'data-composer-swap': 'true' }).length, 0);
    assert.equal(composerUi!.root.findAll(n => n.props?.['data-composer-secondary'] !== undefined).length, 0);

    // Typing content reveals swap toggle (aria-pressed=false), secondary steer pill, and primary queue send button.
    await typeText('queue by enter');
    const swapBtn = () => composerUi!.root.findByProps({ 'data-composer-swap': 'true' });
    const secondaryBtn = () => composerUi!.root.find(n => n.type === 'button' && n.props?.['data-composer-secondary'] !== undefined);
    const primarySendBtn = () => composerUi!.root.find(n => n.type === 'button' && typeof n.props?.className === 'string' && n.props.className.startsWith('send-btn') && !n.props.className.includes('stop'));

    assert.equal(swapBtn().props['aria-pressed'], false);
    assert.equal(secondaryBtn().props['data-composer-secondary'], 'steer');
    assert.equal(secondaryBtn().children.join(''), t('loopx.original.steerShort'));
    assert.equal(primarySendBtn().props['aria-label'], t('composer.queueSend'));
    assert.equal(primarySendBtn().props.title, t('loopx.original.queueShortcutHint', true));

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

    // Cmd+Enter and Ctrl+Enter steer while running in default mode.
    await typeText('steer by cmd+enter');
    await act(async () => {
      textarea().props.onKeyDown(keyEvent({ metaKey: true }).event);
    });
    await typeText('steer by ctrl+enter');
    await act(async () => {
      textarea().props.onKeyDown(keyEvent({ ctrlKey: true }).event);
    });
    // Clicking the secondary pill also steers.
    await typeText('steer by pill');
    await act(async () => {
      secondaryBtn().props.onClick();
    });
    assert.deepEqual(submissions, [
      { text: 'queue by enter', mode: 'queue' },
      { text: 'steer by cmd+enter', mode: 'steer' },
      { text: 'steer by ctrl+enter', mode: 'steer' },
      { text: 'steer by pill', mode: 'steer' },
    ]);

    // Toggling ⇄ in Composer persists SWAP_QUEUE_STEER_KEY and immediately syncs OriginalConversationComposer.
    await typeText('swapped enter steers');
    await act(async () => {
      swapBtn().props.onClick();
    });
    assert.equal(env.localData.get(SWAP_QUEUE_STEER_KEY), '1');
    assert.equal(swapBtn().props['aria-pressed'], true);
    assert.equal(secondaryBtn().props['data-composer-secondary'], 'queue');
    assert.equal(secondaryBtn().children.join(''), t('loopx.original.queue'));
    assert.equal(primarySendBtn().props['aria-label'], t('loopx.original.steer'));
    assert.equal(primarySendBtn().props.title, t('loopx.original.steerShortcutHint', true));
    assert.equal(originalUi!.root.findByType('form').props['data-original-composer-swapped'], 'true');
    assert.equal(originalUi!.root.findByType('form').props['data-original-composer-mode'], 'steer');

    // When swapped: Enter steers, Cmd+Enter queues.
    await act(async () => {
      textarea().props.onKeyDown(keyEvent().event);
    });
    await typeText('swapped cmd+enter queues');
    await act(async () => {
      textarea().props.onKeyDown(keyEvent({ metaKey: true }).event);
    });
    assert.deepEqual(submissions.slice(-2), [
      { text: 'swapped enter steers', mode: 'steer' },
      { text: 'swapped cmd+enter queues', mode: 'queue' },
    ]);

    // Toggling ⇄ back in OriginalConversationComposer syncs Composer back to queue-first.
    await typeText('back to default');
    const origSwapBtn = originalUi!.root.findByProps({ 'data-original-composer-swap': 'true' });
    await act(async () => {
      origSwapBtn.props.onClick();
    });
    assert.equal(env.localData.get(SWAP_QUEUE_STEER_KEY), undefined);
    assert.equal(swapBtn().props['aria-pressed'], false);
    assert.equal(secondaryBtn().props['data-composer-secondary'], 'steer');
    assert.equal(primarySendBtn().props['aria-label'], t('composer.queueSend'));
  } finally {
    await act(async () => {
      composerUi?.unmount();
      originalUi?.unmount();
    });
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
