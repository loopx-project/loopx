import assert from 'node:assert/strict';
import test from 'node:test';
import { t } from '../src/i18n';
import { openPopoverTrigger } from './popover-test-utils';

const target = { sessionId: 's', goalId: 'goal', agentId: 'reader', instance: 'one', updatedAt: null };

function textOf(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (!node || typeof node !== 'object') return '';
  const children = (node as { children?: unknown[] }).children;
  return Array.isArray(children) ? children.map(textOf).join('') : '';
}

async function renderComposer(ctx: import('node:test').TestContext) {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversationComposer } = await import('../src/components/OriginalConversationComposer');
  const store = new Map<string, string>();
  const localStore = new Map<string, string>();
  for (const [key, value] of Object.entries({
    React,
    sessionStorage: {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, text: string) => store.set(key, text),
      removeItem: (key: string) => store.delete(key),
    },
    localStorage: {
      getItem: (key: string) => localStore.get(key) ?? null,
      setItem: (key: string, text: string) => localStore.set(key, text),
      removeItem: (key: string) => localStore.delete(key),
    },
  })) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { value, configurable: true });
    ctx.after(() => previous
      ? Object.defineProperty(globalThis, key, previous)
      : Reflect.deleteProperty(globalThis, key));
  }
  return { React, act, create, OriginalConversationComposer, localStore };
}

test('managed composer stays collapsed and queue-only until focus, draft, or the + menu opens', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await renderComposer(ctx);
  let ui!: ReturnType<typeof create>;
  const activeTurn = { turnId: 'run-1', status: 'running', eventsPath: '/events', startedAt: null };
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, {
      target, activeTurn, imagesEnabled: true, onHistory: () => {},
      toolsMenu: React.createElement('div', { 'data-test': 'managed-tools' }, 'controls'),
    }));
  });
  ctx.after(() => act(() => ui.unmount()));

  const form = ui.root.findByType('form');
  assert.equal(form.props['data-original-composer-mode'], 'queue');
  const input = ui.root.findByType('textarea');
  assert.equal(input.props['data-original-composer-input'], 'true');
  assert.equal(input.props['aria-label'], t('loopx.original.message'));
  assert.equal(input.props.placeholder, t('loopx.original.queueCollapsedPlaceholder'));
  assert.match(String(input.parent?.props.className), /(?:^|\s)collapsed(?:\s|$)/);
  assert.match(String(input.parent?.props.className), /(?:^|\s)has-actions(?:\s|$)/,
    'upstream #11842 action-width marker coexists with the PR C collapsed capsule');
  assert.equal(typeof input.parent?.props.onDrop, 'function');
  assert.equal(typeof input.parent?.props.onPaste, 'function');
  assert.equal(typeof input.props.onPaste, 'function');

  // All occasional options live behind the canonical anchored + Popover.
  const plus = ui.root.findByProps({ 'data-testid': 'original-plus-btn' });
  assert.equal(plus.props['aria-expanded'], false);
  assert.equal(ui.root.findAllByProps({ 'data-test': 'managed-tools' }).length, 0);
  assert.doesNotMatch(JSON.stringify(ui.toJSON()), /addImage/);

  // No visible swap, steer, or secondary queue button remains.
  assert.equal(ui.root.findAllByProps({ 'data-original-composer-swap': 'true' }).length, 0);
  assert.equal(ui.root.findAllByProps({ 'data-original-composer-steer': 'true' }).length, 0);
  assert.equal(ui.root.findAllByProps({ className: /original-composer-secondary/ }).length, 0);
  const submit = ui.root.findByProps({ 'data-original-composer-submit': 'true' });
  assert.equal(submit.props['aria-label'], t('loopx.original.queueNext'));
  assert.equal(submit.props['data-original-composer-queue'], 'true');
  assert.equal(submit.props.disabled, true, 'empty draft keeps the quiet disabled circle');

  // Pointer-focusing + must not expand first and move the button away from the click.
  await act(async () => { input.parent!.props.onFocus({ target: plus }); });
  assert.match(String(ui.root.findByType('textarea').parent?.props.className), /(?:^|\s)collapsed(?:\s|$)/);
  await openPopoverTrigger(ui, 'original-plus-btn');
  assert.match(String(ui.root.findByType('textarea').parent?.props.className), /(?:^|\s)collapsed(?:\s|$)/,
    'opening + must not move the capsule away from its anchor before pointer click completes');
  await act(async () => { ui.root.findByProps({ 'data-testid': 'original-plus-btn' }).props.onClick(); });

  // Focus expands the pill without adding a second action row.
  await act(async () => { input.parent!.props.onFocus(); });
  assert.doesNotMatch(String(ui.root.findByType('textarea').parent?.props.className), /(?:^|\s)collapsed(?:\s|$)/);

  // Opening + also expands and mounts the standard menu and managed slot.
  await openPopoverTrigger(ui, 'original-plus-btn');
  const panel = ui.root.findAllByProps({ role: 'menu' })
    .find(node => node.props['aria-label'] === t('loopx.original.composerTools'))!;
  assert.match(panel.props.className, /pop-panel anchored-pop/);
  assert.ok(panel.findAllByProps({ role: 'menuitem', className: 'pop-item' }).length >= 1);
  assert.ok(ui.root.findByProps({ 'data-test': 'managed-tools' }));
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.original.addImage')));
  assert.doesNotMatch(String(ui.root.findByType('textarea').parent?.props.className), /(?:^|\s)collapsed(?:\s|$)/);

  // Typing a draft enables the clean strict queue action when executor support is unknown.
  await act(async () => {
    ui.root.findByType('textarea').props.onChange({ target: { value: '继续整理已确认的结论' } });
  });
  assert.equal(ui.root.findByProps({ 'data-original-composer-submit': 'true' }).props.disabled, false);
  assert.equal(ui.root.findAllByProps({ 'data-original-composer-swap': 'true' }).length, 0);
  assert.equal(ui.root.findByProps({ 'data-split-send': 'true' }).props['data-send-mode'], 'queue');
  assert.equal(ui.root.findAllByProps({ 'data-testid': 'split-send-toggle' }).length, 0,
    'unknown executor keeps strict FIFO and hides the chevron');
  assert.equal(ui.root.findByProps({ 'data-split-send-label': 'true' }).children.join(''), t('composer.split.queue'));
});

test('managed Codex split menu exposes two Liquid Glass choices and amber steer-default state', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await renderComposer(ctx);
  let ui!: ReturnType<typeof create>;
  const activeTurn = { turnId: 'run-codex', status: 'running', eventsPath: '/events', startedAt: null };
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, {
      target: { ...target, executorId: 'codex' }, activeTurn, steering: { images: true },
      imagesEnabled: true, onHistory: () => {},
    }));
  });
  ctx.after(() => act(() => ui.unmount()));
  await act(async () => {
    ui.root.findByType('textarea').props.onChange({ target: { value: 'Insert this exact guidance' } });
  });

  const split = () => ui.root.findByProps({ 'data-split-send': 'true' });
  const toggle = () => ui.root.findByProps({ 'data-testid': 'split-send-toggle' });
  assert.equal(split().props['data-send-mode'], 'queue');
  assert.equal(toggle().props['aria-expanded'], false);
  assert.equal(toggle().props['aria-haspopup'], 'menu');
  await act(async () => { toggle().props.onClick(); });
  assert.equal(toggle().props['aria-expanded'], true);
  const menu = ui.root.findAllByProps({ role: 'menu' })
    .find(node => node.props['aria-label'] === t('composer.split.menuLabel'))!;
  assert.match(String(menu.props.className), /pop-panel anchored-pop/);
  const queue = ui.root.findByProps({ 'data-split-send-option': 'queue' });
  const steer = ui.root.findByProps({ 'data-split-send-option': 'steer' });
  assert.equal(queue.props['aria-checked'], true);
  assert.equal(steer.props['aria-checked'], false);
  assert.match(textOf(menu), /✓/);
  await act(async () => { steer.props.onClick(); });
  assert.equal(split().props['data-send-mode'], 'steer');
  assert.match(String(split().props.className), /is-steer/);
  assert.equal(ui.root.findByType('form').props['data-original-composer-mode'], 'steer');
  assert.equal(ui.root.findByProps({ 'data-split-send-label': 'true' }).children.join(''), t('composer.split.steer'));
  assert.equal(ui.root.findAllByProps({ 'data-composer-swap': 'true' }).length, 0);
});

test('managed agy-cli composer hides the split chevron and remains queue-only even with a stale swap key', async ctx => {
  const { React, act, create, OriginalConversationComposer, localStore } = await renderComposer(ctx);
  localStore.set('loopx.original.swapQueueSteer', '1');
  let ui!: ReturnType<typeof create>;
  const activeTurn = { turnId: 'run-agy', status: 'running', eventsPath: '/events', startedAt: null };
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, {
      target: { ...target, executorId: 'agy-cli' }, activeTurn, steering: undefined,
      onHistory: () => {},
    }));
  });
  ctx.after(() => act(() => ui.unmount()));
  await act(async () => {
    ui.root.findByType('textarea').props.onChange({ target: { value: 'Strict FIFO follow-up' } });
  });
  assert.equal(ui.root.findAllByProps({ 'data-testid': 'split-send-toggle' }).length, 0);
  assert.match(String(ui.root.findByProps({ 'data-split-send': 'true' }).props.className), /is-strict/);
  assert.equal(ui.root.findByProps({ 'data-split-send': 'true' }).props['data-send-mode'], 'queue');
  assert.equal(ui.root.findAllByProps({ 'data-original-composer-steer': 'true' }).length, 0);
});

test('a running loop with selection notes only keeps the split send button and never collapses or shows Stop', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await renderComposer(ctx);
  let ui!: ReturnType<typeof create>;
  const activeTurn = { turnId: 'run-notes', status: 'running', eventsPath: '/events', startedAt: null };
  const stopSlot = React.createElement('button', { type: 'button', 'data-testid': 'notes-stop-slot' }, 'Stop');
  const note = { id: 'note-1', quote: 'selected passage', comment: 'keep this note', nonce: 9 };
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, {
      target: { ...target, executorId: 'codex' }, activeTurn, steering: { images: true },
      stopSlot, note, onNoteConsumed: () => {}, onHistory: () => {},
    }));
  });
  ctx.after(() => act(() => ui.unmount()));
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });

  // The selection note is consumed into the note tray.
  assert.match(JSON.stringify(ui.toJSON()), /keep this note/);
  const pill = () => ui.root.findByType('textarea').parent!;
  assert.doesNotMatch(String(pill().props.className), /collapsed/,
    'notes-only content must keep the composer expanded');
  assert.equal(ui.root.findAllByProps({ 'data-split-send': 'true' }).length, 1,
    'notes-only draft must render the [queue | split] send control');
  assert.equal(ui.root.findAllByProps({ 'data-testid': 'notes-stop-slot' }).length, 0,
    'the Stop slot must not cover a notes-only draft');

  // Blurring (without focus) must not collapse the note-bearing pill.
  await act(async () => {
    pill().props.onBlur({ currentTarget: { contains: () => false }, relatedTarget: null });
  });
  assert.doesNotMatch(String(pill().props.className), /collapsed/);
  assert.equal(ui.root.findAllByProps({ 'data-split-send': 'true' }).length, 1);
  assert.equal(ui.root.findAllByProps({ 'data-testid': 'notes-stop-slot' }).length, 0);
});

const retryTarget = { ...target, executorId: 'codex', requiredMode: 'workspace_write' as const };
const retryStorageKey = JSON.stringify([
  'loopx.managed.instruction', retryTarget.goalId, retryTarget.instance, retryTarget.agentId,
  retryTarget.sessionId, retryTarget.executorId, retryTarget.requiredMode,
]);

async function flushTicks(count = 4) {
  for (let i = 0; i < count; i += 1) {
    await new Promise(resolve => setTimeout(resolve, 0));
  }
}

test('active retry disables note removal and ignores newly incoming notes', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await renderComposer(ctx);
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL) => {
    if (String(input).endsWith('/api/chat/capabilities')) {
      return Response.json({ ok: true, adapters: [
        { agent_id: 'codex', available: true, managed_session_supported: true, managed_handoff_supported: true,
          source: 'builtin', adapter_kind: 'codex_app_server', trust_scope: 'read_only',
          managed_handoff_permissions: ['workspace_write'], managed_handoff_permission: 'workspace_write' },
      ] });
    }
    return Response.json({ ok: false }, { status: 404 });
  });
  // Seed a frozen retry attempt so the composer mounts in the locked retry state.
  globalThis.sessionStorage.setItem(retryStorageKey, JSON.stringify({
    message: 'Frozen retry text', id: 'op-note-lock-1',
  }));
  const onNoteConsumed = ctx.mock.fn();
  const note1 = { id: 'note-1', quote: 'first quote', comment: 'first comment', nonce: 1 };
  let ui!: ReturnType<typeof create>;
  const propsFor = (note: { id: string; quote: string; comment: string; nonce: number }) => ({
    target: retryTarget, onHistory: () => {}, onNoteConsumed, note,
  });
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, propsFor(note1)));
  });
  await act(async () => { await flushTicks(); });

  // The first note is present, but its remove control is disabled while retry is active.
  const removeButtons = () => ui.root.findAllByProps({ className: 'quote-remove' });
  assert.equal(removeButtons().length, 1);
  assert.equal(removeButtons()[0]!.props.disabled, true,
    'quote-remove must be disabled during an active retry');
  assert.equal(removeButtons()[0]!.props['aria-disabled'], true);

  // A newly arriving note while retry is locked must not be consumed into the tray.
  const note2 = { id: 'note-2', quote: 'second quote', comment: 'SECRET NEW NOTE DURING RETRY', nonce: 2 };
  await act(async () => {
    ui.update(React.createElement(OriginalConversationComposer, propsFor(note2)));
    await flushTicks();
  });
  assert.doesNotMatch(JSON.stringify(ui.toJSON()), /SECRET NEW NOTE DURING RETRY/,
    'a new incoming note must not be appended to the locked retry draft');
  assert.equal(removeButtons().length, 1, 'the locked note tray keeps exactly the original note');
  assert.ok(!onNoteConsumed.mock.calls.some(call => call.arguments[0] === 'note-2'),
    'the incoming note must not be reported consumed while retry is active');

  // Even a direct click handler must not remove the locked note.
  await act(async () => { removeButtons()[0]!.props.onClick(); await flushTicks(); });
  assert.equal(removeButtons().length, 1, 'removeNote must be a no-op while retry is active');
});

test('retrying resends the exact frozen attempt.message under the same operation_id', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await renderComposer(ctx);
  const posts: Record<string, unknown>[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url.includes('/native-turn') && method === 'POST') {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      posts.push(body);
      return Response.json({
        ok: true, session_id: retryTarget.sessionId,
        client_turn_id: 'managed.input.' + body.operation_id,
        turn_id: 'turn-retry-1', status: 'queued',
      });
    }
    if (url.endsWith('/api/chat/capabilities')) {
      return Response.json({ ok: true, adapters: [] });
    }
    return Response.json({ ok: false }, { status: 404 });
  });
  globalThis.sessionStorage.setItem(retryStorageKey, JSON.stringify({
    message: 'Exact frozen retry payload', id: 'op-retry-exact-777',
  }));
  const onTurnStarted = ctx.mock.fn();
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, {
      target: retryTarget, onHistory: () => {}, onTurnStarted,
    }));
  });
  await act(async () => { await flushTicks(); });

  // Simulate the editable draft being emptied (the textarea is readOnly in retry, but the
  // stored attempt.message must still keep the retry action enabled).
  await act(async () => {
    ui.root.findByType('textarea').props.onChange({ target: { value: '' } });
  });
  const submit = ui.root.findByProps({ 'data-original-composer-submit': 'true' });
  assert.equal(submit.props.disabled, false,
    'baseDisabled must pass when retry.message is present even with an empty draft');

  await act(async () => {
    ui.root.findByType('form').props.onSubmit({ preventDefault() {} });
    await flushTicks(6);
  });

  assert.equal(posts.length, 1, 'exactly one resend POST');
  assert.equal(posts[0]!.operation_id, 'op-retry-exact-777', 'the same operation_id is reused');
  assert.equal(posts[0]!.message, 'Exact frozen retry payload',
    'the exact frozen attempt.message is resent, not a recomputed/empty draft');
  assert.equal(onTurnStarted.mock.calls.length, 1);
});

test('pending permission keeps the draft editable but prevents sending under the old mode', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await renderComposer(ctx);
  const composer = (handoffPending: boolean) => React.createElement(OriginalConversationComposer, {
    target, handoffPending, onHistory() {},
  });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(composer(true)); });
  ctx.after(() => act(() => ui.unmount()));
  const input = () => ui.root.findByType('textarea');
  const send = () => ui.root.findByProps({ 'data-original-composer-submit': 'true' });
  assert.equal(input().props.disabled, false);
  await act(async () => { input().props.onChange({ target: { value: 'Keep this draft' } }); });
  assert.equal(send().props.disabled, true);
  await act(async () => { ui.update(composer(false)); });
  assert.equal(input().props.value, 'Keep this draft');
  assert.equal(send().props.disabled, false);
});

test('lost acceptance receipt releases the composer and retries one frozen operation', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await renderComposer(ctx);
  let loseReceipt!: () => void;
  const posts: Record<string, string>[] = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    if (!String(url).endsWith('/native-turn')) return Response.json({ ok: true, adapters: [] });
    const body = JSON.parse(String(init.body));
    posts.push(body);
    if (posts.length === 1) return new Promise<Response>((_, reject) => {
      loseReceipt = () => reject(new TypeError('connection closed'));
    });
    return Response.json({ ok: true, session_id: retryTarget.sessionId, created: false,
      client_turn_id: 'managed.input.' + body.operation_id, turn_id: 'original', status: 'running' });
  });
  const onTurnStarted = ctx.mock.fn();
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, {
      target: retryTarget, onHistory() {}, onTurnStarted,
    }));
  });
  ctx.after(() => act(() => ui.unmount()));
  const send = () => act(async () => {
    ui.root.findByType('form').props.onSubmit({ preventDefault() {} });
    await flushTicks(5);
  });
  await act(async () => { ui.root.findByType('textarea').props.onChange({ target: { value: 'Hello' } }); });
  await send();
  assert.equal(posts.length, 1);
  await act(async () => { loseReceipt(); await flushTicks(5); });
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.original.receiptTimeout')));
  assert.equal(ui.root.findByProps({ 'data-original-composer-submit': 'true' }).props.disabled, false);
  assert.equal(onTurnStarted.mock.calls.length, 0);
  await send();
  assert.deepEqual(posts, [posts[0], posts[0]]);
  assert.ok(posts[0]!.operation_id);
  assert.equal(onTurnStarted.mock.calls.length, 1);
  assert.equal(sessionStorage.getItem(retryStorageKey), null);
});

test('a binding change releases the old pending request without reissuing its draft', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await renderComposer(ctx);
  const locks: boolean[] = [];
  const onSendLocked = (locked: boolean) => locks.push(locked);
  let signal: AbortSignal | undefined;
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    if (!String(url).endsWith('/native-turn')) return Response.json({ ok: true, adapters: [] });
    signal = init.signal!;
    return new Promise<Response>((_, reject) => {
      init.signal!.addEventListener('abort', () => reject(init.signal!.reason), { once: true });
    });
  });
  const render = (requiredMode: 'workspace_write' | 'unrestricted_explicit') =>
    React.createElement(OriginalConversationComposer, {
      target: { ...retryTarget, requiredMode }, onHistory() {}, onSendLocked,
    });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(render('workspace_write')); });
  ctx.after(() => act(() => ui.unmount()));
  await act(async () => { ui.root.findByType('textarea').props.onChange({ target: { value: 'Pending' } }); });
  await act(async () => { ui.root.findByType('form').props.onSubmit({ preventDefault() {} }); await flushTicks(); });
  assert.equal(locks.at(-1), true);
  await act(async () => { ui.update(render('unrestricted_explicit')); await flushTicks(); });
  assert.equal(signal?.aborted, true);
  assert.equal(locks.at(-1), false);
  assert.equal(ui.root.findByType('textarea').props.value, '');
  assert.equal(ui.root.findByType('textarea').props.disabled, false);
  assert.equal(JSON.parse(sessionStorage.getItem(retryStorageKey)!).message, 'Pending');
});

test('hung send receipt times out cleanly and retries the exact same operation_id without duplicating', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await renderComposer(ctx);
  const posts: Record<string, string>[] = [];
  let firstSignal: AbortSignal | undefined;
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    if (!String(url).endsWith('/native-turn')) return Response.json({ ok: true, adapters: [] });
    const body = JSON.parse(String(init.body));
    posts.push(body);
    if (posts.length === 1) {
      firstSignal = init.signal!;
      return new Promise<Response>((_, reject) => {
        init.signal!.addEventListener('abort', () => reject(new DOMException('Timed out', 'AbortError')), { once: true });
      });
    }
    return Response.json({
      ok: true,
      session_id: retryTarget.sessionId,
      created: false,
      client_turn_id: 'managed.input.' + body.operation_id,
      turn_id: 'turn-timeout-1',
      status: 'queued',
    });
  });
  const onTurnStarted = ctx.mock.fn();
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, {
      target: retryTarget, onHistory() {}, onTurnStarted, receiptTimeoutMs: 25,
    }));
  });
  ctx.after(() => act(() => ui.unmount()));

  await act(async () => {
    ui.root.findByType('textarea').props.onChange({ target: { value: '补上 role 校验' } });
  });
  await act(async () => {
    ui.root.findByType('form').props.onSubmit({ preventDefault() {} });
    await new Promise(resolve => setTimeout(resolve, 60));
    await flushTicks(5);
  });

  assert.equal(firstSignal?.aborted, true, 'hung fetch is aborted when receiptTimeoutMs elapses');
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.original.receiptTimeout')));
  assert.equal(ui.root.findByProps({ 'data-original-composer-submit': 'true' }).props.disabled, false);

  await act(async () => {
    ui.root.findByType('form').props.onSubmit({ preventDefault() {} });
    await flushTicks(5);
  });
  assert.equal(posts.length, 2);
  assert.equal(posts[1]!.operation_id, posts[0]!.operation_id, 'retry reuses identical operation_id');
  assert.equal(posts[1]!.message, '补上 role 校验');
  assert.equal(onTurnStarted.mock.calls.length, 1);
  assert.equal(sessionStorage.getItem(retryStorageKey), null);
});

test('in-flight cancel releases stuck sending state immediately while keeping idempotent retry', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await renderComposer(ctx);
  let hungSignal: AbortSignal | undefined;
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    if (!String(url).endsWith('/native-turn')) return Response.json({ ok: true, adapters: [] });
    hungSignal = init.signal!;
    return new Promise<Response>((_, reject) => {
      init.signal!.addEventListener('abort', () => reject(new DOMException('Cancelled', 'AbortError')), { once: true });
    });
  });
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, {
      target: retryTarget, onHistory() {}, receiptTimeoutMs: 60_000,
    }));
  });
  ctx.after(() => act(() => ui.unmount()));

  await act(async () => {
    ui.root.findByType('textarea').props.onChange({ target: { value: 'Cancel me cleanly' } });
  });
  await act(async () => {
    ui.root.findByType('form').props.onSubmit({ preventDefault() {} });
    await flushTicks(4);
  });

  const cancelBtn = ui.root.findByProps({ 'data-original-composer-cancel-wait': 'true' });
  await act(async () => {
    cancelBtn.props.onClick();
    await flushTicks(4);
  });
  assert.equal(hungSignal?.aborted, true);
  assert.equal(ui.root.findAllByProps({ 'data-original-composer-cancel-wait': 'true' }).length, 0);
  assert.equal(ui.root.findByProps({ 'data-original-composer-submit': 'true' }).props.disabled, false);
  assert.equal(JSON.parse(sessionStorage.getItem(retryStorageKey)!).message, 'Cancel me cleanly');
});

test('steer against an unstarted active turn falls back to Core durable queue immediately', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await renderComposer(ctx);
  const steerCalls: Record<string, unknown>[] = [];
  const queueCalls: Record<string, unknown>[] = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    const path = String(url);
    if (path.endsWith('/steer')) {
      steerCalls.push(JSON.parse(String(init?.body ?? '{}')));
      return Response.json({
        ok: false,
        error: '本轮追加指令未送达。',
        error_code: 'live_steering_turn_not_started',
        delivery_state: 'not_delivered',
      }, { status: 409 });
    }
    if (path.endsWith('/native-turn')) {
      const body = JSON.parse(String(init?.body ?? '{}'));
      queueCalls.push(body);
      return Response.json({
        ok: true,
        session_id: retryTarget.sessionId,
        created: true,
        client_turn_id: 'managed.input.' + body.operation_id,
        turn_id: 'queued-after-unstarted-steer',
        status: 'queued',
      }, { status: 202 });
    }
    return Response.json({ ok: true, adapters: [] });
  });

  const activeTurn = { turnId: 'starting-turn-1', status: 'running', eventsPath: '/events', startedAt: null };
  const onTurnQueued = ctx.mock.fn();
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, {
      target: retryTarget,
      activeTurn,
      steering: { images: true },
      onHistory() {},
      onTurnQueued,
    }));
  });
  ctx.after(() => act(() => ui.unmount()));

  await act(async () => {
    ui.root.findByType('textarea').props.onChange({ target: { value: '先把消息存进队列异步执行' } });
  });
  // Switch split button to steer mode and submit while the active turn is not started yet.
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'split-send-toggle' }).props.onClick();
  });
  await act(async () => {
    ui.root.findByProps({ 'data-split-send-option': 'steer' }).props.onClick();
  });
  await act(async () => {
    ui.root.findByType('form').props.onSubmit({ preventDefault() {} });
    await flushTicks(8);
  });

  assert.equal(steerCalls.length, 1);
  assert.equal(queueCalls.length, 1, 'automatically falls back to durable queue ingress');
  assert.equal(queueCalls[0]!.message, '先把消息存进队列异步执行');
  assert.equal(queueCalls[0]!.operation_id, steerCalls[0]!.client_ingress_id);
  assert.equal(onTurnQueued.mock.calls.length, 1);
  assert.equal(onTurnQueued.mock.calls[0]!.arguments[0], 'queued-after-unstarted-steer');
  assert.equal(onTurnQueued.mock.calls[0]!.arguments[1].text, '先把消息存进队列异步执行');
  assert.equal(ui.root.findAllByProps({ 'data-queue-pending': 'true' }).length, 0);
  assert.equal(sessionStorage.getItem(retryStorageKey), null);
});

test('a single submit transfers the draft to the active queue and immediately releases the editor', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await renderComposer(ctx);
  const submitActive = ctx.mock.fn((_input: unknown) => true);
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, {
      target: retryTarget, onHistory() {}, submitActive,
      activeTurn: { turnId: 'current', status: 'running', eventsPath: '/events', startedAt: null },
    }));
  });
  ctx.after(() => act(() => ui.unmount()));
  const input = () => ui.root.findByType('textarea');
  const submit = () => ui.root.findByType('form').props.onSubmit({ preventDefault() {} });
  act(() => { input().props.onChange({ target: { value: 'Review the layout' } }); });
  act(() => { void submit(); void submit(); });
  assert.equal(submitActive.mock.calls.length, 1);
  assert.deepEqual(submitActive.mock.calls[0].arguments[0], { message: 'Review the layout', images: [], steerTarget: undefined });
  assert.equal(input().props.value, '');
  assert.equal(input().props.disabled || input().props.readOnly, false);
  assert.equal(ui.root.findAllByProps({ 'data-queue-pending': 'true' }).length, 0);
});

for (const storedId of [false, true]) test('restored insertion requires exact user history via ' + (storedId ? 'Core message ID' : 'ingress ID'), async ctx => {
  const { React, act, create, OriginalConversationComposer } = await renderComposer(ctx);
  ctx.mock.method(globalThis, 'fetch', async () => Response.json({ ok: false }, { status: 404 }));
  sessionStorage.setItem(retryStorageKey, JSON.stringify({ message: 'note', id: 'direct', steerTarget: 'run' }));
  const { createHash } = await import('node:crypto');
  const identity = (id: string) => storedId
    ? { id: 'steer-' + createHash('sha256').update(id).digest('hex') }
    : { id: 'stored', clientIngressId: id };
  const row = { ...identity('direct'), turnId: 'run', text: 'note', createdAt: null };
  const editor = (match: boolean) => React.createElement(OriginalConversationComposer, {
    target: retryTarget, onHistory() {},
    steerEvents: [{ id: 'direct', message: 'note', turnId: 'run', queuedTurnId: 'queued' }],
    history: [{ ...row, role: 'user', turnId: 'other' }, { ...row, role: 'user', queueInputCancelled: true },
      { ...row, role: 'user', ...identity(match ? 'direct' : 'other') }],
  });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(editor(false)); });
  const input = () => ui.root.findByType('textarea').props;
  assert.equal(input().value, 'note');
  assert.equal(input().readOnly, true);
  await act(async () => { ui.update(editor(true)); });
  assert.equal(input().value, '');
  assert.equal(input().readOnly, false);
  assert.equal(sessionStorage.getItem(retryStorageKey), null);
  await act(async () => ui.unmount());
});

test('switching sessions before image hashing retains the text and never retries without the image', async ctx => {
  const { React, act, create } = await renderComposer(ctx);
  const { useOriginalOutbox } = await import('../src/components/original-outbox');
  const post = ctx.mock.method(globalThis, 'fetch', async () => Response.json({}));
  let box!: ReturnType<typeof useOriginalOutbox>;
  function Surface({ sessionId }: { sessionId: string }) {
    box = useOriginalOutbox({ ...retryTarget, sessionId }, 'tab', undefined, [], [], () => {}, async () => {});
    return null;
  }
  let ui!: ReturnType<typeof create>;
  const surface = (sessionId: string) => React.createElement(Surface, { sessionId });
  act(() => { ui = create(surface('first')); });
  const message = 'Keep this caption';
  act(() => { box.submit({ message, images: [{ name: 'icon.png', data_url: 'data:image/png;base64,AA==' }] }); });
  act(() => ui.update(surface('second')));
  assert.equal(box.requests.size, 0);
  act(() => ui.update(surface('first')));
  const [row] = [...box.requests.values()];
  assert.equal(row.message, message);
  assert.equal(row.imageCount, 1);
  assert.equal(row.images.length, 0);
  await act(async () => { box.retry(row); await flushTicks(); });
  assert.equal(post.mock.calls.length, 0);
  assert.equal(row.failure, t('loopx.original.reselectImages'));
  act(() => ui.unmount());
});

test('useOriginalOutbox bounds hung active queue and steer receipts, unlocks sending, and retries idempotently', async ctx => {
  const { React, act, create } = await renderComposer(ctx);
  const { useOriginalOutbox } = await import('../src/components/original-outbox');
  let queueAttempts = 0;
  let steerAttempts = 0;
  let hungQueueSignal: AbortSignal | undefined;
  let hungSteerSignal: AbortSignal | undefined;
  const seenOperationIds: string[] = [];
  const acceptedRows: Array<{ id: string; text: string; turnId: string }> = [];

  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    const path = String(url);
    if (path.endsWith('/native-turn')) {
      queueAttempts += 1;
      const body = JSON.parse(String(init?.body ?? '{}'));
      seenOperationIds.push(String(body.operation_id));
      if (queueAttempts === 1) {
        hungQueueSignal = init?.signal ?? undefined;
        return await new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true });
        });
      }
      return Response.json({
        ok: true,
        session_id: 'outbox-timeout-s1',
        created: true,
        client_turn_id: 'managed.input.' + body.operation_id,
        turn_id: 'queued-outbox-turn-1',
        status: 'queued',
      }, { status: 202 });
    }
    if (path.endsWith('/steer')) {
      steerAttempts += 1;
      hungSteerSignal = init?.signal ?? undefined;
      return await new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true });
      });
    }
    return Response.json({ ok: true, adapters: [] });
  });

  let box!: ReturnType<typeof useOriginalOutbox>;
  let renderCount = 0;
  function Surface() {
    renderCount += 1;
    box = useOriginalOutbox(
      { ...retryTarget, sessionId: 'outbox-timeout-s1' },
      'tab',
      undefined,
      [],
      [],
      () => {},
      async (req, ack) => { acceptedRows.push({ id: req.id, text: req.message, turnId: ack.turnId }); },
      25,
    );
    return null;
  }
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(React.createElement(Surface)); });
  ctx.after(() => act(() => ui.unmount()));

  // 1) Hung active queue (/native-turn) times out, aborts signal, unlocks sending, and retries with identical operation_id.
  act(() => { assert.equal(box.submit({ message: 'Outbox queued message', images: [] }), true); });
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 60));
    await flushTicks(4);
  });
  assert.equal(hungQueueSignal?.aborted, true);
  const [failedQueueRow] = [...box.requests.values()];
  assert.ok(failedQueueRow);
  assert.equal(failedQueueRow.failure, t('loopx.original.receiptTimeout'));
  const sendingWhileFailed = [...box.requests.values()].some(r => !r.copyOnly && !r.failure);
  assert.equal(sendingWhileFailed, false, 'queue.sending unlocks immediately after receipt timeout');

  await act(async () => {
    box.retry(failedQueueRow);
    await flushTicks(8);
  });
  assert.equal(seenOperationIds.length, 2);
  assert.equal(seenOperationIds[0], seenOperationIds[1], 'retry preserves identical operation_id');
  assert.equal(acceptedRows.length, 1);
  assert.equal(acceptedRows[0]!.turnId, 'queued-outbox-turn-1');
  assert.equal(box.requests.size, 0);

  // 2) Hung active steer (/steer) times out cleanly and never posts a fallback /native-turn.
  const queueCallsBeforeSteer = queueAttempts;
  act(() => { assert.equal(box.submit({ message: 'Outbox steer message', images: [], steerTarget: 'active-turn-9' }), true); });
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 60));
    await flushTicks(4);
  });
  assert.equal(steerAttempts, 1);
  assert.equal(hungSteerSignal?.aborted, true);
  assert.equal(queueAttempts, queueCallsBeforeSteer, 'timed-out steer must never auto-enqueue onto /native-turn');
  const [failedSteerRow] = [...box.requests.values()];
  assert.equal(failedSteerRow?.failure, t('loopx.original.receiptTimeout'));
  assert.equal(failedSteerRow?.steerTarget, 'active-turn-9');
  assert.ok(renderCount >= 4);
});

test('useOriginalOutbox unstarted image-only steer fallback normalizes message, re-renders into queue immediately, and enforces negative gates', async ctx => {
  const { React, act, create } = await renderComposer(ctx);
  const { useOriginalOutbox } = await import('../src/components/original-outbox');
  let resolveNativeTurn!: (res: Response) => void;
  const nativeBodies: Array<Record<string, unknown>> = [];
  let steerErrorCode: string | null = 'live_steering_turn_not_started';

  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    const path = String(url);
    if (path.endsWith('/steer')) {
      return Response.json({
        ok: false,
        error: 'Turn not started yet',
        ...(steerErrorCode ? { error_code: steerErrorCode } : {}),
        delivery_state: 'not_delivered',
      }, { status: 409 });
    }
    if (path.endsWith('/native-turn')) {
      const body = JSON.parse(String(init?.body ?? '{}'));
      nativeBodies.push(body);
      return await new Promise<Response>(resolve => { resolveNativeTurn = resolve; });
    }
    return Response.json({ ok: true });
  });

  const acceptedInputs: Array<{ id: string; message: string; turnId: string }> = [];
  let box!: ReturnType<typeof useOriginalOutbox>;
  const snapshots: Array<{ liveSteered: number; awaitingId: boolean; messages: string[] }> = [];
  function Surface({ target }: { target: typeof retryTarget }) {
    box = useOriginalOutbox(
      target,
      'tab',
      undefined,
      [],
      [],
      () => {},
      async (req, ack) => { acceptedInputs.push({ id: req.id, message: req.message, turnId: ack.turnId }); },
      500,
    );
    const local = [...box.requests.values()].filter(r => !r.copyOnly);
    snapshots.push({
      liveSteered: local.filter(r => Boolean(r.steerTarget)).length,
      awaitingId: local.some(r => !r.steerTarget && !r.admitted && !r.failure),
      messages: local.map(r => r.message),
    });
    return null;
  }

  let ui!: ReturnType<typeof create>;
  const activeTarget = { ...retryTarget, sessionId: 'outbox-img-fallback-s1' };
  await act(async () => { ui = create(React.createElement(Surface, { target: activeTarget })); });
  ctx.after(() => act(() => ui.unmount()));

  // Image-only steer submits empty string message ('') from OriginalConversationComposer.
  const img = { name: 'shot.png', data_url: 'data:image/png;base64,AA==' };
  await act(async () => {
    assert.equal(box.submit({ message: '', images: [img], steerTarget: 'starting-turn-2' }), true);
    await new Promise(resolve => setTimeout(resolve, 15));
    await flushTicks(8);
  });

  // While /native-turn is still in flight, render() must already have flipped out of liveSteered into awaitingId!
  assert.equal(nativeBodies.length, 1);
  assert.equal(nativeBodies[0]!.message, t('images.image'));
  const inflight = snapshots.at(-1)!;
  assert.equal(inflight.liveSteered, 0, 'optimistic live-steered bubble cleared immediately upon fallback');
  assert.equal(inflight.awaitingId, true, 'awaitingId activated while fallback /native-turn is in flight');
  assert.deepEqual(inflight.messages, [t('images.image')]);
  const [inflightRow] = [...box.requests.values()];
  assert.equal(box.change(inflightRow!.id, 'steer', 'starting-turn-2'), false, 'blocks reusing burned steer ingress id before admission');

  await act(async () => {
    resolveNativeTurn(Response.json({
      ok: true,
      session_id: activeTarget.sessionId,
      created: true,
      client_turn_id: 'managed.input.' + String(nativeBodies[0]!.operation_id),
      turn_id: 'queued-img-turn-2',
      status: 'queued',
    }, { status: 202 }));
    await flushTicks(8);
  });
  assert.equal(acceptedInputs.length, 1);
  assert.equal(acceptedInputs[0]!.message, t('images.image'), 'accepted queue row matches Core persisted message');
  assert.equal(box.requests.size, 0);

  // Negative gate: missing error_code on 409 /steer must NOT auto-enqueue onto /native-turn.
  steerErrorCode = null;
  await act(async () => {
    assert.equal(box.submit({ message: 'Do not fallback without error_code', images: [], steerTarget: 'turn-3' }), true);
    await flushTicks(8);
  });
  assert.equal(nativeBodies.length, 1, 'no extra /native-turn POST when error_code is absent');
  const [refusedRow] = [...box.requests.values()];
  assert.ok(refusedRow?.failure);
  assert.equal(refusedRow?.steerTarget, 'turn-3');
});
