import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { parseManagerHistory } from '../src/loopx/manager.js';
import { readOriginalHistory } from '../src/loopx/original-conversations.js';

const target = { executorId: 'codex', requiredMode: 'workspace_write' as const, sessionId: 's', goalId: 'goal', agentId: 'reader', instance: 'one', updatedAt: null };
const session = { session_id: 's', session_mode: 'managed_runtime', goal_id: 'goal', goal_instance_id: 'one',
  channel_id: 'agent.reader', managed_agent_id: 'reader', status: 'active', agent_id: 'codex' };
const image = { name: 'map.png', data_url: 'data:image/png;base64,AQID' };

test('only explicit session support shows the image control and recovers image-only history', async ctx => {
  const messages = [
    { role: 'user', message_id: 'one', text: '', attachments: [image] },
    { role: 'user', text: '', attachments: [{ data_url: 'https://example.invalid/image.png' }] },
    { role: 'user', text: '', attachments: [{ data_url: 'data:image/svg+xml;base64,AQID' }] },
    { role: 'agent', text: '', attachments: [image] },
  ];
  assert.deepEqual(parseManagerHistory(messages), []);
  let flags: { steering?: unknown; steering_images?: boolean; input_images?: boolean } = {};
  ctx.mock.method(globalThis, 'fetch', async (url: string) => Response.json(url.includes('?') ?
    { ...session, ok: true, schema_version: 'loopx_chat_session_list_v1', sessions: [session] } :
    { ok: true, schema_version: 'loopx_chat_store_v1', messages,
      session: { ...session, ...flags } }));
  const read = () => readOriginalHistory(target, undefined, new AbortController().signal);
  assert.equal((await read())?.imagesEnabled, false);
  flags = { input_images: true };
  const inputOnly = await read();
  assert.equal(inputOnly?.imagesEnabled, true);
  assert.equal(inputOnly?.steering, undefined);
  assert.deepEqual(inputOnly?.messages[0]?.images, [image]);
  flags = { steering_images: true };
  const result = await read();
  assert.equal(result?.imagesEnabled, true);
  assert.equal(result?.steering, undefined, 'older image flag does not enable live steering');
  for (const steering of [false, 'true', 1]) {
    flags = { steering, steering_images: true };
    assert.equal((await read())?.steering, undefined);
  }
  flags = { steering: true };
  assert.deepEqual((await read())?.steering, { images: false });
  flags = { steering: true, steering_images: true };
  assert.deepEqual((await read())?.steering, { images: true });
  assert.equal(result?.messages.length, 1);
  assert.deepEqual(result?.messages[0]?.images, [image]);
});

async function renderImages(ctx: import('node:test').TestContext) {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversationComposer } = await import('../src/components/OriginalConversationComposer.js');
  const store = new Map<string, string>();
  const localStore = new Map<string, string>();
  const stubs = {
    React, sessionStorage: {
      getItem: (key: string) => store.get(key) ?? null, setItem: (key: string, text: string) => store.set(key, text),
      removeItem: (key: string) => store.delete(key),
    },
    localStorage: {
      getItem: (key: string) => localStore.get(key) ?? null,
      setItem: (key: string, text: string) => localStore.set(key, text),
      removeItem: (key: string) => localStore.delete(key),
    },
    Image: class {
      naturalWidth = 1;
      naturalHeight = 1;
      onload?: () => void;
      set src(_url: string) { this.onload?.(); }
    },
    FileReader: class {
      result = '';
      onload?: () => void;
      async readAsDataURL(file: File) {
        this.result = 'data:' + file.type + ';base64,' + Buffer.from(await file.arrayBuffer()).toString('base64');
        this.onload?.();
      }
    },
  };
  for (const [key, value] of Object.entries(stubs)) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { value, configurable: true });
    ctx.after(() => previous ? Object.defineProperty(globalThis, key, previous) : Reflect.deleteProperty(globalThis, key));
  }
  return { React, act, create, OriginalConversationComposer, store, localStore };
}

test('active Loop uses the session capability for clicks and keys, and resets Enter on promotion', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await renderImages(ctx);
  const posts: string[] = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    const body = JSON.parse(String(init.body));
    posts.push(url);
    return Response.json({ ok: true, session_id: 's', turn_id: 'queued-' + posts.length,
      client_turn_id: 'managed.input.' + body.operation_id, status: 'queued' });
  });
  let ui!: ReturnType<typeof create>;
  const open = (turnId: string, canSteer: boolean) => act(async () => {
    const element = React.createElement(OriginalConversationComposer, {
      target: { ...target, executorId: 'agy-cli' }, onHistory: () => {},
      steering: canSteer ? { images: false } : undefined,
      activeTurn: { turnId, status: 'running', eventsPath: '/events', startedAt: null },
    });
    if (ui) ui.update(element);
    else ui = create(element);
  });
  const editor = () => ui.root.findByType('textarea');
  const type = () => act(async () => editor().props.onChange({ target: { value: 'new context' } }));
  const mode = () => ui.root.findByType('form').props['data-original-composer-mode'];
  await open('one', false);
  await type();
  assert.equal(ui.root.findAllByProps({ className: 'split-send-toggle' }).length, 0);
  await act(async () => editor().props.onKeyDown({ key: 'Enter', ctrlKey: true, preventDefault() {} }));
  await open('one', true);
  await type();
  await act(async () => ui.root.findByProps({ className: 'split-send-toggle' }).props.onClick());
  await act(async () => ui.root.findAllByProps({ role: 'menuitemradio' })[1]!.props.onClick());
  assert.equal(mode(), 'steer');
  assert.equal(posts.length, 1);
  await act(async () => ui.root.findByProps({ className: 'split-send-toggle' }).props.onClick());
  await open('two', true);
  assert.equal(ui.root.findAllByProps({ role: 'menuitemradio' }).length, 0, 'do not carry a live menu across turns');
  assert.equal(mode(), 'queue');
  assert.equal(editor().props.value, 'new context');
  await act(async () => ui.root.findByType('form').props.onSubmit({ preventDefault() {} }));
  assert.equal(posts.length, 2);
  for (const path of posts) assert.match(path, /\/native-turn$/);
  await act(async () => ui.unmount());
});

test('mixed paste queues without image steering despite a legacy steer-first preference', async ctx => {
  const { React, act, create, OriginalConversationComposer, store, localStore } = await renderImages(ctx);
  localStore.set('loopx.original.swapQueueSteer', '1');
  const sent: Array<{ url: string; body: Record<string, unknown> }> = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      sent.push({ url, body: JSON.parse(String(init.body)) });
      return Response.json({ ok: true, session_id: 's', client_turn_id: 'managed.input.' + sent.at(-1)!.body.operation_id, turn_id: 'one', status: 'running' });
    }
    return Response.json(url.includes('?')
      ? { ...session, ok: true, schema_version: 'loopx_chat_session_list_v1', sessions: [session] }
      : { ok: true, schema_version: 'loopx_chat_store_v1', messages: [], session: { ...session, input_images: true } });
  });
  let ui!: ReturnType<typeof create>;
  const render = async (enabled: boolean, active: boolean) => act(async () => {
    const element = React.createElement(OriginalConversationComposer, {
      target, imagesEnabled: enabled, steering: { images: false }, onHistory: () => {}, onTurnStarted: () => {},
      activeTurn: active ? { turnId: 'old', status: 'running', eventsPath: '/events', startedAt: null } : null,
    });
    if (ui) ui.update(element);
    else ui = create(element);
  });
  const editor = () => ui.root.findByType('textarea');
  const paste = (text: string) => act(async () => {
    const currentTarget = { value: editor().props.value, selectionStart: 0, selectionEnd: 0,
      setRangeText(part: string) { this.value = part + this.value; } };
    await editor().props.onPaste({ currentTarget, preventDefault() {}, clipboardData: {
      files: [new File([new Uint8Array([1, 2, 3])], 'map.png', { type: 'image/png' })], getData: () => text,
    } });
  });
  await render(false, false);
  await paste('caption');
  assert.equal(editor().props.value, 'caption');
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 1);
  assert.equal(ui.root.findAllByType('img').length, 0);
  await act(async () => editor().props.onChange({ target: { value: 'details' } }));
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 0);
  await render(true, true);
  let release!: () => void;
  const paused = new Promise<void>(resolve => { release = resolve; });
  const slow = new File([new Uint8Array([1, 2, 3])], 'slow.png', { type: 'image/png' });
  const bytes = slow.arrayBuffer.bind(slow);
  ctx.mock.method(slow, 'arrayBuffer', async () => { await paused; return bytes(); });
  let pending!: Promise<void>;
  await act(async () => {
    pending = editor().props.onPaste({ preventDefault() {}, clipboardData: { files: [slow] } });
  });
  await paste('diagram ');
  assert.equal(editor().props.value, 'details', 'a deferred paste must not insert half the clipboard');
  await act(async () => { release(); await pending; });
  await act(async () => ui.root.findByProps({ className: 'attachment-remove' }).props.onClick());
  await paste('diagram ');
  assert.equal(editor().props.value, 'diagram details');
  assert.equal(ui.root.findByType('form').props['data-original-composer-mode'], 'queue');
  assert.equal(ui.root.findAllByProps({ className: 'split-send-toggle' }).length, 0);
  assert.equal(ui.root.findByType('img').props.src, image.data_url);
  assert.equal(ui.root.findByProps({ type: 'submit' }).props.disabled, false);
  assert.equal(sent.length, 0, 'never auto-send a draft');
  assert.equal(store.size, 0);
  await act(async () => {
    await editor().props.onKeyDown({ key: 'Enter', ctrlKey: true, preventDefault() {} });
  });
  assert.equal(sent.length, 1, JSON.stringify(ui.root.findAllByProps({ role: 'alert' }).map(i => i.children)));
  assert.match(sent[0]!.url, /\/sessions\/s\/native-turn$/);
  assert.equal(sent[0]!.body.message, 'diagram details');
  assert.deepEqual(sent[0]!.body.attachments, [{ ...image, id: sent[0]!.body.operation_id + '-0' }]);
  assert.equal(store.size, 0);
  assert.equal(ui.root.findAllByType('img').length, 0);
  await act(async () => ui.unmount());
});

for (const native of [true, false]) test(`image-only steering ${native ? 'with' : 'without'} SubtleCrypto pins the same SHA-256 retry across reloads`, async ctx => {
  const { React, act, create, OriginalConversationComposer, store } = await renderImages(ctx);
  const sent: Array<{ url: string; body: Record<string, unknown> }> = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    const body = JSON.parse(String(init.body));
    sent.push({ url, body });
    return Response.json({ ok: true, session_id: 's', turn_id: sent.length === 1 ? 'wrong' : 'first',
      status: 'delivered', created: false, client_ingress_id: body.client_ingress_id });
  });
  let ui!: ReturnType<typeof create>;
  const open = async (turnId: string, imagesEnabled = true) => {
    await act(async () => {
      ui = create(React.createElement(OriginalConversationComposer, {
        target, imagesEnabled, steering: { images: true }, onHistory: () => {}, activeTurn: { turnId, status: 'running', eventsPath: '/events', startedAt: null },
      }));
    });
  };
  const close = async () => { await act(async () => ui.unmount()); };
  const file = (...bytes: number[]) => new File([new Uint8Array(bytes)], 'map.png', { type: 'image/png' });
  const paste = async (input: File) => {
    await act(async () => {
      await ui.root.findByType('textarea').props.onPaste({ clipboardData: { files: [input] }, preventDefault() {} });
    });
  };
  const steerNow = async () => {
    await act(async () => {
      await ui.root.findByType('textarea').props.onKeyDown({ key: 'Enter', metaKey: true, preventDefault() {} });
    });
  };
  // Plain HTTP has getRandomValues, but no SubtleCrypto.
  if (!native) ctx.mock.getter(crypto, 'subtle', () => undefined);
  await open('first', false);
  assert.equal(ui.root.findAllByType('input').length, 0);
  await close();
  await open('first');
  await paste(file(1, 2, 3));
  await steerNow();
  assert.equal(sent.length, 1);
  assert.equal(sent[0]!.body.message, '');
  assert.deepEqual(sent[0]!.body.attachments, [image]);
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 1);
  assert.equal(store.size, 1);
  const saved = Array.from(store.values())[0]!;
  assert.ok(!saved.includes('data:image'));
  assert.equal(JSON.parse(saved).imageKey, createHash('sha256').update(JSON.stringify([image])).digest('hex'));
  await close();
  await open('next');
  await steerNow();
  await paste(file(3, 2, 1));
  await steerNow();
  assert.equal(sent.length, 1, 'no caption-only retry or changed bytes');
  await act(async () => ui.root.findByProps({ className: 'attachment-remove' }).props.onClick());
  await paste(file(1, 2, 3));
  await steerNow();
  assert.match(sent[0]!.url, /\/turns\/first\/steer$/);
  assert.deepEqual(sent[1], sent[0]);
  assert.equal(store.size, 0);
  assert.equal(ui.root.findAllByType('img').length, 0);
  await close();
});

test('clipboard items/HTML image paste and Enter queue / Shift+Enter newline / Cmd+Enter steer shortcuts with per-turn selection', async ctx => {
  const { React, act, create, OriginalConversationComposer, localStore } = await renderImages(ctx);
  const sent: Array<{ url: string; body: Record<string, unknown> }> = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    const body = init?.body ? JSON.parse(String(init.body)) : {};
    sent.push({ url, body });
    if (url.endsWith('/steer')) {
      return Response.json({ ok: true, session_id: 's', turn_id: 'run-1', status: 'delivered', created: true, client_ingress_id: body.client_ingress_id });
    }
    return Response.json({
      ok: true,
      session_id: 's',
      turn_id: 'queued-1',
      client_turn_id: 'managed.input.' + body.operation_id, status: 'queued',
      events_url: '/api/chat/sessions/s/turns/queued-1/events',
    });
  });

  const queuedInputs: Array<{ turnId: string; text: string; images?: unknown[] }> = [];
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, {
      target,
      imagesEnabled: true,
      steering: { images: true },
      activeTurn: { turnId: 'run-1', status: 'running', eventsPath: '/events', startedAt: null },
      onHistory: () => {},
      onTurnStarted: () => {},
      onTurnQueued: (turnId, input) => queuedInputs.push({ turnId, text: input.text, images: input.images }),
    }));
  });
  const editor = () => ui.root.findByType('textarea');

  // 1. Pasting via clipboardData.items (empty clipboardData.files) attaches screenshot image.
  const itemFile = new File([new Uint8Array([1, 2, 3])], 'clip.png', { type: 'image/png' });
  await act(async () => {
    await editor().props.onPaste({
      preventDefault() {},
      clipboardData: {
        files: [],
        items: [{ kind: 'file', type: 'image/png', getAsFile: () => itemFile }],
      },
    });
  });
  assert.equal(ui.root.findAllByType('img').length, 1);

  // 2. Shift+Enter does NOT submit; IME composing Enter does NOT submit.
  await act(async () => editor().props.onChange({ target: { value: 'queued follow-up' } }));
  let prevented = false;
  await act(async () => {
    await editor().props.onKeyDown({
      key: 'Enter', shiftKey: true, metaKey: false, ctrlKey: false, altKey: false,
      nativeEvent: { isComposing: false, keyCode: 13 },
      preventDefault() { prevented = true; },
    });
    await editor().props.onKeyDown({
      key: 'Enter', shiftKey: false, metaKey: false, ctrlKey: false, altKey: false,
      nativeEvent: { isComposing: true, keyCode: 229 },
      preventDefault() { prevented = true; },
    });
  });
  assert.equal(prevented, false);
  assert.equal(sent.length, 0);

  // 3. Default Enter queues on the managed executor (including pasted image).
  await act(async () => {
    await editor().props.onKeyDown({
      key: 'Enter', shiftKey: false, metaKey: false, ctrlKey: false, altKey: false,
      nativeEvent: { isComposing: false, keyCode: 13 },
      preventDefault() { prevented = true; },
    });
  });
  assert.equal(prevented, true);
  assert.equal(sent.length, 1);
  assert.match(sent[0]!.url, /\/sessions\/s\/native-turn$/);
  assert.equal(sent[0]!.body.if_permission_mode, 'workspace_write');
  assert.equal(sent[0]!.body.message, 'queued follow-up');
  assert.equal((sent[0]!.body.attachments as unknown[]).length, 1);
  assert.equal(queuedInputs.length, 1);
  assert.equal(editor().props.value, '');

  // 4. Default Cmd+Enter steers active turn (/turns/run-1/steer), including HTML data-URL pasted image.
  await act(async () => {
    await editor().props.onPaste({
      preventDefault() {},
      clipboardData: {
        files: [],
        items: [],
        getData: (type: string) => type === 'text/html' ? '<img src="data:image/png;base64,AQID" />' : '',
      },
    });
  });
  assert.equal(ui.root.findAllByType('img').length, 1);
  await act(async () => editor().props.onChange({ target: { value: 'steer right now' } }));
  await act(async () => {
    await editor().props.onKeyDown({
      key: 'Enter', shiftKey: false, metaKey: true, ctrlKey: false, altKey: false,
      nativeEvent: { isComposing: false, keyCode: 13 },
      preventDefault() {},
    });
  });
  assert.equal(sent.length, 2);
  assert.match(sent[1]!.url, /\/turns\/run-1\/steer$/);
  assert.equal(sent[1]!.body.message, 'steer right now');
  assert.equal((sent[1]!.body.attachments as unknown[]).length, 1);

  // Choosing the other mode changes the next Enter without submitting the draft.
  await act(async () => editor().props.onChange({ target: { value: 'enter steers when selected' } }));
  await act(async () => ui.root.findByProps({ className: 'split-send-toggle' }).props.onClick());
  const choices = ui.root.findAllByProps({ role: 'menuitemradio' });
  assert.deepEqual(choices.map(node => node.props['aria-checked']), [true, false]);
  await act(async () => choices[1]!.props.onClick());
  assert.equal(localStore.size, 0);
  assert.equal(sent.length, 2);
  assert.equal(ui.root.findByType('form').props['data-original-composer-mode'], 'steer');

  await act(async () => {
    await editor().props.onKeyDown({
      key: 'Enter', shiftKey: false, metaKey: false, ctrlKey: false, altKey: false,
      nativeEvent: { isComposing: false, keyCode: 13 },
      preventDefault() {},
    });
  });
  assert.equal(sent.length, 3);
  assert.match(sent[2]!.url, /\/turns\/run-1\/steer$/);

  await act(async () => editor().props.onChange({ target: { value: 'cmd+enter queues when steer is selected' } }));
  await act(async () => {
    await editor().props.onKeyDown({
      key: 'Enter', shiftKey: false, metaKey: true, ctrlKey: false, altKey: false,
      nativeEvent: { isComposing: false, keyCode: 13 },
      preventDefault() {},
    });
  });
  assert.equal(sent.length, 4);
  assert.match(sent[3]!.url, /\/sessions\/s\/native-turn$/);
  assert.equal(sent[3]!.body.if_permission_mode, 'workspace_write');
  await act(async () => ui.unmount());
});

test('idle instructions use the current Loop permission and cannot promote an old grant', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await renderImages(ctx);
  const { loopAccessOptions } = await import('../src/components/HandoffPicker.js');
  assert.deepEqual(loopAccessOptions(), ['workspace_write', 'unrestricted_explicit']);
  const sent: string[] = [];
  const started: string[] = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    const body = JSON.parse(String(init?.body));
    sent.push(url);
    assert.deepEqual(body, { agent_id: 'reader', goal_instance_id: 'one', if_executor_id: 'codex',
      if_permission_mode: 'unrestricted_explicit', operation_id: body.operation_id, message: 'Check the result' });
    return Response.json({ ok: true, session_id: 's', turn_id: 'original', status: 'running',
      client_turn_id: 'managed.input.' + body.operation_id });
  });
  let ui!: ReturnType<typeof create>;
  const element = (requiredMode: 'read_only' | 'unrestricted_explicit') =>
    React.createElement(OriginalConversationComposer, {
      target: { ...target, requiredMode }, imagesEnabled: false, activeTurn: null,
      onHistory: () => {}, onTurnStarted: turn => started.push(turn.turnId),
    });
  await act(async () => { ui = create(element('read_only')); });
  await act(async () => ui.root.findByType('textarea').props.onChange({ target: { value: 'Check the result' } }));
  const send = () => act(async () => { await ui.root.findByType('form').props.onSubmit({ preventDefault() {} }); });
  await send();
  assert.deepEqual(sent, []);
  await act(async () => ui.update(element('unrestricted_explicit')));
  assert.deepEqual(sent, []);
  await send();
  assert.deepEqual(started, ['original']);
  assert.equal(sent.length, 1);
  assert.match(sent[0]!, /\/sessions\/s\/native-turn$/);
  await act(async () => ui.unmount());
});

function instructionStorageKey(t: typeof target, operatorLinkId?: string) {
  return JSON.stringify(['loopx.managed.instruction', t.goalId, t.instance, t.agentId, t.sessionId,
    t.executorId, t.requiredMode, ...(operatorLinkId ? [operatorLinkId] : [])]);
}

test('a corrupt storage key arms storageFailed but a later valid key resets it on storageKey change', async ctx => {
  const { React, act, create, OriginalConversationComposer, store } = await renderImages(ctx);
  store.set(instructionStorageKey(target), '{not valid json');
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, { target, onHistory: () => {} }));
  });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  assert.equal(ui.root.findByType('textarea').props.disabled, true, 'corrupt record locks initially');
  assert.ok(ui.root.findAllByProps({ role: 'alert' }).length >= 1);

  const nextTarget = { ...target, sessionId: 's-next' };
  store.set(instructionStorageKey(nextTarget), JSON.stringify({
    id: 'op-next', message: 'clean next session draft',
    imageKey: 'a'.repeat(64),
  }));
  await act(async () => {
    ui.update(React.createElement(OriginalConversationComposer, { target: nextTarget, onHistory: () => {} }));
  });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  const editor = ui.root.findByType('textarea');
  assert.equal(editor.props.disabled, false, 'storageFailed resets when storageKey changes');
  assert.equal(editor.props.value, 'clean next session draft');
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 0);
  await act(async () => ui.unmount());
});

test('Core history and OriginalConversationComposer align with the 20-image / 40 MB Core budget', async ctx => {
  const { MAX_STEWARD_IMAGES, MAX_STEWARD_IMAGE_TOTAL_BYTES } = await import('../src/loopx/manager.js');
  assert.equal(MAX_STEWARD_IMAGES, 20);
  assert.equal(MAX_STEWARD_IMAGE_TOTAL_BYTES, 40 * 1024 * 1024);

  const twentyOneImages = Array.from({ length: 21 }, (_, i) => ({
    name: `img-${i + 1}.png`,
    data_url: 'data:image/png;base64,AQID',
  }));
  const parsed = parseManagerHistory(
    [{ role: 'user', message_id: 'm20', text: '', attachments: twentyOneImages }],
    { includeImages: true },
  );
  assert.equal(parsed[0]?.images?.length, 20);
  assert.equal(parsed[0]?.images?.[19]?.name, 'img-20.png');

  const { React, act, create, OriginalConversationComposer } = await renderImages(ctx);
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, {
      target, imagesEnabled: true, activeTurn: null, onHistory: () => {},
    }));
  });
  ctx.after(() => act(() => ui.unmount()));

  const fileInput = () => ui.root.findByProps({ type: 'file' });
  const makeFiles = (count: number) => Array.from({ length: count }, (_, i) =>
    new File([new Uint8Array([1, 2, 3])], `shot-${i + 1}.png`, { type: 'image/png' }));

  // Accept 20 images (> old 4-image limit).
  await act(async () => {
    await fileInput().props.onChange({ target: { files: makeFiles(20), value: '' } });
  });
  assert.equal(ui.root.findAllByType('img').length, 20);
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 0);

  // Reject a 21st image with the updated 20-image limit message.
  await act(async () => {
    await fileInput().props.onChange({ target: { files: makeFiles(1), value: '' } });
  });
  assert.equal(ui.root.findAllByType('img').length, 20);
  const alerts = ui.root.findAllByProps({ role: 'alert' }).map(n => n.children.join(''));
  assert.ok(alerts.some(text => text.includes('20')), `expected 20-image error, got ${JSON.stringify(alerts)}`);
});

test('OriginalConversationComposer accepts >12 MB up to 40 MB and rejects >40 MB with 40 MB copy', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await renderImages(ctx);
  // Stub FileReader to emit a deterministic 4.5 MiB decoded payload per file without allocating huge Buffers in tests.
  const fourPointFiveMiBBase64 = 'A'.repeat(Math.ceil((4.5 * 1024 * 1024) / 3) * 4);
  Object.defineProperty(globalThis, 'FileReader', {
    configurable: true,
    value: class {
      result = '';
      onload?: () => void;
      readAsDataURL(file: File) {
        this.result = `data:${file.type};base64,${fourPointFiveMiBBase64}`;
        this.onload?.();
      }
    },
  });
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, {
      target, imagesEnabled: true, activeTurn: null, onHistory: () => {},
    }));
  });
  ctx.after(() => act(() => ui.unmount()));

  const fileInput = () => ui.root.findByProps({ type: 'file' });
  const makeFiles = (count: number) => Array.from({ length: count }, (_, i) =>
    new File([new Uint8Array([1, 2, 3])], `big-${i + 1}.png`, { type: 'image/png' }));

  // 8 * 4.5 MiB = 36 MiB (> old 12 MB limit, <= 40 MB limit) must succeed.
  await act(async () => {
    await fileInput().props.onChange({ target: { files: makeFiles(8), value: '' } });
  });
  assert.equal(ui.root.findAllByType('img').length, 8);
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 0);

  // Adding a 9th 4.5 MiB image pushes total to 40.5 MiB (> 40 MB) and must fail with 40 MB budget copy.
  await act(async () => {
    await fileInput().props.onChange({ target: { files: makeFiles(1), value: '' } });
  });
  assert.equal(ui.root.findAllByType('img').length, 8);
  const alerts = ui.root.findAllByProps({ role: 'alert' }).map(n => n.children.join(''));
  assert.ok(alerts.some(text => text.includes('40 MB')), `expected 40 MB budget error, got ${JSON.stringify(alerts)}`);
});
