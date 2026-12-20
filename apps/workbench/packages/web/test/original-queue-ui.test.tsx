import assert from 'node:assert/strict';
import test from 'node:test';
import { t } from '../src/i18n/index.js';

type QueueRow = Record<string, unknown>;

const activeTurnId = 'turn-active';
const queuePath = '/api/loopx/api/chat/sessions/second/queue';

function makeSession(executor = 'codex') {
  return {
    session_id: 'second', goal_id: 'goal', managed_agent_id: 'writer',
    agent_id: executor, executor_endpoint_id: executor,
    goal_instance_id: 'lifetime', channel_id: 'agent.writer',
    session_mode: 'managed_runtime', status: 'busy', active_turn_id: activeTurnId,
    created_at: '2026-12-20T08:55:00Z', updated_at: '2026-12-20T09:00:00Z',
    transcript_revision: 'rev-queue-1', input_images: true, steering_images: true,
    managed_permission: { required_mode: 'workspace_write', adapter_mode: 'workspace_write' },
  };
}

function queueRow(turnId: string, text: string, revision = 0): QueueRow {
  return {
    turn_id: turnId, created_at: '2026-12-20T09:01:00Z', origin: 'web',
    preview: text.slice(0, 240), character_count: text.length, attachment_count: 0,
    steering: null, input_revision: revision, input_mutation_allowed: true, mutation: null,
  };
}

function textOf(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (!node || typeof node !== 'object') return '';
  const children = (node as { children?: unknown[] }).children;
  return Array.isArray(children) ? children.map(textOf).join('') : '';
}

async function mountConversation(ctx: import('node:test').TestContext, options: {
  executor?: string;
  messages?: Record<string, unknown>[];
  queue?: QueueRow[];
} = {}) {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversations } = await import('../src/components/OriginalConversations');
  Object.assign(globalThis, { React });

  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', {
    configurable: true, value: new URL('http://127.0.0.1:8796/'),
  });
  ctx.after(() => {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
  });

  const storage = new Map<string, string>();
  const oldStorage = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  Object.defineProperty(globalThis, 'sessionStorage', {
    configurable: true,
    value: {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => { storage.set(key, value); },
      removeItem: (key: string) => { storage.delete(key); },
    },
  });
  ctx.after(() => {
    if (oldStorage) Object.defineProperty(globalThis, 'sessionStorage', oldStorage);
    else Reflect.deleteProperty(globalThis, 'sessionStorage');
  });

  const session = makeSession(options.executor);
  const messages = options.messages ?? [
    { message_id: 'msg-active', role: 'user', text: 'Active original prompt', turn_id: activeTurnId,
      created_at: '2026-12-20T08:58:00Z' },
    { message_id: 'msg-q1', role: 'user', text: 'Full first queued text from history', turn_id: 'q-1',
      created_at: '2026-12-20T09:01:00Z' },
    { message_id: 'msg-q2', role: 'user', text: 'Second queued text', turn_id: 'q-2',
      created_at: '2026-12-20T09:02:00Z' },
  ];
  let queue = options.queue ?? [
    queueRow('q-1', 'Full first queued text from history', 3),
    queueRow('q-2', 'Second queued text', 1),
  ];
  const posts: { url: string; body: Record<string, unknown> }[] = [];
  const encoder = new TextEncoder();
  let streamController: ReadableStreamDefaultController<Uint8Array> | null = null;

  const fetchMock = async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (method === 'POST') {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      posts.push({ url, body });
      if (url.endsWith('/steer') && url.includes('/queue/')) {
        return Response.json({ ok: true, session_id: 'second', queued_turn_id: 'q-1',
          turn_id: body.target_turn_id, client_ingress_id: body.client_ingress_id,
          status: 'delivered' });
      }
      if (url.includes('/queue/') && url.endsWith('/input')) {
        return Response.json({ ok: true, session_id: 'second',
          queued_turn_id: url.includes('/q-1/') ? 'q-1' : 'q-2',
          operation_id: body.operation_id, action: body.action,
          input_revision: Number(body.expected_revision) + 1, status: 'applied' });
      }
      if (url.endsWith('/native-turn') && typeof body.message === 'string') {
        const turnId = 'q-live';
        queue = [...queue, queueRow(turnId, String(body.message))];
        return Response.json({ ok: true, session_id: 'second', turn_id: turnId,
          client_turn_id: 'managed.input.' + String(body.operation_id), status: 'queued', created: true }, { status: 202 });
      }
      if (url.endsWith('/turns')) {
        const turnId = 'q-live';
        queue = [...queue, queueRow(turnId, String(body.message))];
        return Response.json({ ok: true, turn_id: turnId,
          events_url: `/api/chat/sessions/second/turns/${turnId}/events`, status: 'queued' }, { status: 202 });
      }
      if (url.includes(`/turns/${activeTurnId}/steer`)) {
        return Response.json({ ok: true, session_id: 'second', turn_id: activeTurnId,
          client_ingress_id: body.client_ingress_id, status: 'delivered', created: true });
      }
    }
    if (url.includes(`/turns/${activeTurnId}/events`)) {
      return new Response(new ReadableStream<Uint8Array>({
        start(controller) {
          streamController = controller;
          controller.enqueue(encoder.encode('id: 1\nevent: agent.phase\ndata: {"payload":{"label":"Working"}}\n\n'));
        },
      }), { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
    }
    if (url.endsWith('/api/chat/capabilities')) {
      return Response.json({ ok: true, adapters: [
        { agent_id: 'codex', available: true, steering: true },
        { agent_id: 'agy-cli', available: true, steering: true },
      ] });
    }
    if (url === queuePath) {
      return Response.json({ ok: true, session_id: 'second', active_turn_id: activeTurnId, turns: queue });
    }
    if (url.includes('/native-turn?')) {
      return Response.json({ ok: true, session_id: 'second', managed_agent_id: 'writer',
        available: true, continue_goal: false, reply_routes: [] });
    }
    if (url.includes('/api/chat/sessions?')) {
      return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1',
        goal_id: 'goal', managed_agent_id: 'writer', goal_instance_id: 'lifetime', sessions: [session] });
    }
    if (url.endsWith('/api/chat/sessions/second')) {
      return Response.json({ ok: true, schema_version: 'loopx_chat_store_v1', session, messages,
        message_page: { total: messages.length, offset: 0, order: 'tail', prev_cursor: null, next_cursor: null } });
    }
    return Response.json({ ok: true });
  };
  ctx.mock.method(globalThis, 'fetch', fetchMock);

  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversations, {
      goalId: 'goal', agents: ['writer'], token: 'tok', directReader: true, active: true,
    }));
  });
  const flush = () => new Promise<void>(resolve => setTimeout(resolve, 0));
  for (let i = 0; i < 8; i += 1) {
    await act(async () => { await flush(); });
    if (ui.root.findAllByProps({ 'data-original-queue': 'true' }).length) break;
  }
  ctx.after(() => {
    if (streamController) { try { streamController.close(); } catch { /* already closed */ } }
    act(() => ui.unmount());
  });

  return {
    ui, act, posts, flush,
    queueText: () => textOf(ui.root.findByProps({ 'data-original-queue': 'true' })),
    historyText: () => textOf(ui.root.findByType('ol')),
    queueRows: () => ui.root.findAll(node => Boolean(node.props?.['data-queue-item'])),
  };
}

test('reloaded managed queue hides queued rows from transcript; edit/cancel use exact revisions and steer creates an outside user bubble', async ctx => {
  const env = await mountConversation(ctx);
  const { ui, act, flush } = env;
  assert.match(env.queueText(), /Full first queued text from history/);
  assert.match(env.queueText(), /Second queued text/);
  assert.doesNotMatch(env.historyText(), /Full first queued text from history/);
  assert.doesNotMatch(env.historyText(), /Second queued text/);
  assert.match(env.historyText(), /Active original prompt/);
  assert.equal(env.queueRows().length, 2);

  // Inline edit recovers the full transcript text rather than the short preview.
  await act(async () => { ui.root.findAllByProps({ 'data-queue-edit': 'true' })[0]!.props.onClick(); });
  const editor = ui.root.findByProps({ 'data-queue-edit-input': 'true' });
  assert.equal(editor.props.value, 'Full first queued text from history');
  await act(async () => {
    editor.props.onChange({ target: { value: 'Edited queued text' } });
  });
  await act(async () => {
    ui.root.findByProps({ 'data-queue-save': 'true' }).props.onClick();
    await flush(); await flush();
  });
  const editPost = env.posts.find(post => post.url.endsWith('/queue/q-1/input'));
  assert.ok(editPost);
  assert.equal(editPost.body.action, 'edit');
  assert.equal(editPost.body.expected_revision, 3);
  assert.equal(editPost.body.message, 'Edited queued text');
  assert.equal(typeof editPost.body.operation_id, 'string');
  assert.ok(String(editPost.body.operation_id).length > 10);
  assert.deepEqual(Object.keys(editPost.body).sort(),
    ['action', 'expected_revision', 'message', 'operation_id']);

  await act(async () => {
    ui.root.findAllByProps({ 'data-queue-cancel': 'true' })[1]!.props.onClick();
    await flush(); await flush();
  });
  const cancelPost = env.posts.find(post => post.url.endsWith('/queue/q-2/input'));
  assert.ok(cancelPost);
  assert.deepEqual(Object.keys(cancelPost.body).sort(), ['action', 'expected_revision', 'operation_id']);
  assert.equal(cancelPost.body.action, 'cancel');
  assert.equal(cancelPost.body.expected_revision, 1);
  assert.equal(Object.hasOwn(cancelPost.body, 'message'), false);

  await act(async () => {
    ui.root.findAllByProps({ 'data-queue-now': 'true' })[0]!.props.onClick();
    await flush(); await flush();
  });
  const steerPost = env.posts.find(post => post.url.endsWith('/queue/q-1/steer'));
  assert.ok(steerPost);
  assert.equal(steerPost.body.target_turn_id, activeTurnId);
  assert.equal(typeof steerPost.body.client_ingress_id, 'string');
  const bubbles = ui.root.findAllByProps({ 'data-original-steered': 'true' });
  assert.equal(bubbles.length, 1);
  assert.match(bubbles[0]!.props.className, /row user/);
  assert.match(textOf(bubbles[0]), /Edited queued text/);
  assert.match(textOf(bubbles[0]), /已插入本轮|Steered|このターンに挿入/);
  const surface = ui.root.findByProps({ className: 'original-live-surface' });
  assert.equal(surface.findAllByProps({ 'data-original-steered': 'true' }).length, 0,
    'steered bubbles must not render inside the thinking surface');
});

test('agy-cli strict FIFO hides immediate insertion and its composer cannot open the steer menu', async ctx => {
  const env = await mountConversation(ctx, { executor: 'agy-cli' });
  assert.equal(env.ui.root.findAllByProps({ 'data-queue-now': 'true' }).length, 0);
  assert.ok(env.ui.root.findByProps({ 'data-queue-strict-fifo': 'true' }));
  assert.match(env.queueText(), /严格按 FIFO|strict FIFO|FIFO/);

  const textarea = env.ui.root.findByType('textarea');
  await env.act(async () => {
    textarea.props.onChange({ target: { value: 'Strict FIFO composer follow-up' } });
  });
  assert.equal(env.ui.root.findAllByProps({ 'data-split-send-toggle': 'true' }).length, 0);
  assert.equal(env.ui.root.findAllByProps({ 'data-split-send-option': 'steer' }).length, 0);
  assert.equal(env.ui.root.findByProps({ 'data-split-send': 'true' }).props['data-send-mode'], 'queue');
  await env.act(async () => {
    env.ui.root.findByType('textarea').props.onKeyDown({ key: 'Enter', metaKey: false, ctrlKey: false,
      shiftKey: false, altKey: false, nativeEvent: { isComposing: false, keyCode: 13 }, preventDefault() {} });
    await env.flush(); await env.flush(); await env.flush();
  });
  const turnPost = env.posts.find(post => post.url.endsWith('/native-turn') && typeof post.body.message === 'string');
  assert.ok(turnPost);
  assert.equal(turnPost.body.message, 'Strict FIFO composer follow-up');
  assert.equal(env.posts.filter(post => post.url.includes(`/turns/${activeTurnId}/steer`)).length, 0);
});

test('a newly queued composer submission enters the tray immediately and never appears as delivered chat', async ctx => {
  const env = await mountConversation(ctx, { queue: [] });
  const { ui, act, flush } = env;
  const textarea = ui.root.findByType('textarea');
  await act(async () => {
    textarea.props.onChange({ target: { value: 'Live optimistic queue row' } });
  });
  await act(async () => {
    textarea.props.onKeyDown({ key: 'Enter', metaKey: false, ctrlKey: false, shiftKey: false,
      altKey: false, nativeEvent: { isComposing: false, keyCode: 13 }, preventDefault() {} });
    await flush(); await flush(); await flush();
  });
  const turnPost = env.posts.find(post => post.url.endsWith('/native-turn') && typeof post.body.message === 'string');
  assert.ok(turnPost);
  assert.equal(turnPost.body.message, 'Live optimistic queue row');
  assert.match(env.queueText(), /Live optimistic queue row/);
  assert.doesNotMatch(env.historyText(), /Live optimistic queue row/);
});

test('managed split switch to 插入 makes Enter steer and Cmd+Enter queue once without flipping the amber default', async ctx => {
  const messages = [
    { message_id: 'msg-active-only', role: 'user', text: 'Active prompt for split mode', turn_id: activeTurnId,
      created_at: '2026-12-20T08:58:00Z' },
  ];
  const env = await mountConversation(ctx, { queue: [], messages });
  const { ui, act, flush } = env;
  const type = async (value: string) => {
    await act(async () => { ui.root.findByType('textarea').props.onChange({ target: { value } }); });
  };
  const key = async (metaKey: boolean) => {
    await act(async () => {
      ui.root.findByType('textarea').props.onKeyDown({ key: 'Enter', metaKey, ctrlKey: false,
        shiftKey: false, altKey: false, nativeEvent: { isComposing: false, keyCode: 13 }, preventDefault() {} });
      await flush(); await flush(); await flush();
    });
  };

  await type('Enter follows the amber insert default');
  await act(async () => { ui.root.findByProps({ 'data-split-send-toggle': 'true' }).props.onClick(); });
  await act(async () => { ui.root.findByProps({ 'data-split-send-option': 'steer' }).props.onClick(); });
  const split = () => ui.root.findByProps({ 'data-split-send': 'true' });
  assert.equal(split().props['data-send-mode'], 'steer');
  assert.match(String(split().props.className), /is-steer-default/);
  await key(false);

  const steerPosts = () => env.posts.filter(post => post.url.endsWith(`/turns/${activeTurnId}/steer`));
  assert.equal(steerPosts().length, 1);
  assert.equal(steerPosts()[0]!.body.message, 'Enter follows the amber insert default');
  assert.equal(ui.root.findAllByProps({ 'data-original-steered': 'true' }).length, 1);

  await type('Cmd+Enter takes the opposite queue action');
  assert.equal(split().props['data-send-mode'], 'steer');
  await key(true);
  const queuePosts = env.posts.filter(post => post.url.endsWith('/native-turn') && typeof post.body.message === 'string');
  assert.ok(queuePosts.length >= 1);
  assert.equal(queuePosts.at(-1)!.body.message, 'Cmd+Enter takes the opposite queue action');
  assert.equal(steerPosts().length, 1, 'the opposite chord must not steer');
  await type('Default is still insert after the temporary queue');
  assert.equal(split().props['data-send-mode'], 'steer');
});

test('persisted active-turn steer renders once as a badged user row and suppresses the optimistic duplicate', async ctx => {
  const persistedText = 'Persisted steering instruction';
  const messages = [
    { message_id: 'msg-active', role: 'user', text: 'Active original prompt', turn_id: activeTurnId,
      created_at: '2026-12-20T08:58:00Z' },
    { message_id: 'steer-abc', role: 'user', text: persistedText, turn_id: activeTurnId,
      created_at: '2026-12-20T08:59:00Z' },
  ];
  const env = await mountConversation(ctx, { messages, queue: [] });
  const { ui, act, flush } = env;
  assert.equal(ui.root.findAllByProps({ 'data-original-steered-message': 'true' }).length, 1);

  const textarea = ui.root.findByType('textarea');
  await act(async () => {
    textarea.props.onChange({ target: { value: persistedText } });
  });
  await act(async () => {
    textarea.props.onKeyDown({ key: 'Enter', metaKey: true, ctrlKey: false, shiftKey: false,
      altKey: false, nativeEvent: { isComposing: false, keyCode: 13 }, preventDefault() {} });
    await flush(); await flush(); await flush();
  });
  assert.equal(ui.root.findAllByProps({ 'data-original-steered': 'true' }).length, 0,
    'matching persisted text must suppress the optimistic live bubble');
  const badged = ui.root.findAllByProps({ 'data-original-steered-message': 'true' });
  assert.equal(badged.length, 1);
  assert.match(textOf(badged[0]), new RegExp(persistedText));
  assert.equal(textOf(ui.root.findByType('ol')).split(persistedText).length - 1, 1,
    'persisted steer appears exactly once in delivered history');
  assert.equal(t('loopx.original.steeredBadge').length > 0, true);
});
