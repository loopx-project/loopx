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
  steering?: boolean;
  admit?: (body: Record<string, unknown>) => Promise<Response>;
  queueInputGate?: Promise<Response>;
  queueInputHandler?: (url: string, body: Record<string, unknown>) => Response;
  queueReorderHandler?: (url: string, body: Record<string, unknown>) => Response;
  directMessageId?: string;
  queuedText?: string;
  readInputGate?: Promise<Response>;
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
      get length() { return storage.size; },
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => { storage.set(key, value); },
      removeItem: (key: string) => { storage.delete(key); },
    },
  });
  ctx.after(() => {
    if (oldStorage) Object.defineProperty(globalThis, 'sessionStorage', oldStorage);
    else Reflect.deleteProperty(globalThis, 'sessionStorage');
  });

  const session = { ...makeSession(options.executor), steering: options.steering ?? true };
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
      if (url.endsWith('/queue/reorder')) {
        if (options.queueReorderHandler) return options.queueReorderHandler(url, body);
        const order = Array.isArray(body.turn_ids) ? body.turn_ids.map(String) : [];
        const byId = new Map(queue.map(row => [String(row.turn_id), row]));
        queue = [
          ...order.map(id => byId.get(id)).filter((row): row is QueueRow => Boolean(row)),
          ...queue.filter(row => !order.includes(String(row.turn_id))),
        ];
        return Response.json({ ok: true, session_id: 'second', turn_ids: queue.map(row => row.turn_id) });
      }
      if (url.endsWith('/steer') && url.includes('/queue/')) {
        return Response.json({ ok: true, session_id: 'second', queued_turn_id: 'q-1',
          turn_id: body.target_turn_id, client_ingress_id: body.client_ingress_id,
          status: 'delivered' });
      }
      if (url.includes('/queue/') && url.endsWith('/input')) {
        if (options.queueInputHandler) return options.queueInputHandler(url, body);
        if (options.queueInputGate) return options.queueInputGate;
        return Response.json({ ok: true, session_id: 'second',
          queued_turn_id: url.includes('/q-1/') ? 'q-1' : 'q-2',
          operation_id: body.operation_id, action: body.action,
          input_revision: Number(body.expected_revision) + 1, status: 'applied' });
      }
      if (url.endsWith('/native-turn') && typeof body.message === 'string') {
        if (options.admit) return options.admit(body);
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
          client_ingress_id: body.client_ingress_id, message_id: options.directMessageId, status: 'delivered', created: true });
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
      // Deliberately conflict with the session. A catalog entry is not permission to steer this turn.
      const agySteering = !session.steering;
      return Response.json({ ok: true, adapters: [
        { agent_id: 'codex', available: true, steering: true },
        { agent_id: 'agy-cli', available: true, steering: agySteering },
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
    if (url.includes('/api/chat/sessions/second?') && url.includes('turn_id=')) {
      if (options.readInputGate) return options.readInputGate;
      const id = new URL(url, 'http://fixture').searchParams.get('turn_id');
      const row = queue.find(row => row.turn_id === id)!;
      const stored = messages.find(message => message.role === 'user' && message.turn_id === id);
      return Response.json({ ok: true, schema_version: 'loopx_chat_store_v1', session,
        message_page: { turn_id: id }, messages: [{ ...stored, role: 'user', turn_id: id,
          text: options.queuedText ?? stored?.text, queue_input_revision: row.input_revision }] });
    }
    if (url.endsWith('/api/chat/sessions/second')) {
      return Response.json({ ok: true, schema_version: 'loopx_chat_store_v1', session, messages,
        message_page: { total: messages.length, offset: 0, order: 'tail', prev_cursor: null, next_cursor: null } });
    }
    return Response.json({ ok: true });
  };
  ctx.mock.method(globalThis, 'fetch', fetchMock);

  let ui!: ReturnType<typeof create>;
  const conversation = (key?: string) => React.createElement(OriginalConversations, {
    key, goalId: 'goal', agents: ['writer'], token: 'tok', directReader: true, active: true,
  });
  await act(async () => { ui = create(conversation()); });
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
    remount: async (key: string) => {
      await act(async () => { ui.update(conversation(key)); });
      await act(async () => { await flush(); });
      assert.ok(ui.root.findByProps({ 'data-original-composer-input': 'true' }));
    },
    queueText: () => textOf(ui.root.findByProps({ 'data-original-queue': 'true' })),
    historyText: () => textOf(ui.root.findByType('ol')),
    queueRows: () => ui.root.findAll(node => Boolean(node.props?.['data-queue-item'])),
    expandQueue: async () => {
      const summaries = ui.root.findAllByProps({ 'data-queue-summary': 'true' });
      if (summaries.length && summaries[0]!.props['aria-expanded'] === false) {
        await act(async () => { summaries[0]!.props.onClick(); });
      }
    },
  };
}

test('OriginalQueueTray collapses by default on desktop when turns.length > 1, shows next preview, and toggles cleanly', async ctx => {
  const env = await mountConversation(ctx);
  const { ui, act } = env;
  const summary = ui.root.findByProps({ 'data-queue-summary': 'true' });
  assert.equal(summary.props['aria-expanded'], false);
  assert.equal(env.queueRows().length, 0);
  assert.match(textOf(summary), /Full first queued text from history/);
  assert.doesNotMatch(env.queueText(), /Second queued text/);
  assert.doesNotMatch(ui.root.findByProps({ 'data-original-queue': 'true' }).props.className, /queue-expanded/);

  await act(async () => { summary.props.onClick(); });
  assert.equal(ui.root.findByProps({ 'data-queue-summary': 'true' }).props['aria-expanded'], true);
  assert.equal(env.queueRows().length, 2);
  assert.match(ui.root.findByProps({ 'data-original-queue': 'true' }).props.className, /queue-expanded/);

  await act(async () => { ui.root.findByProps({ 'data-queue-summary': 'true' }).props.onClick(); });
  assert.equal(ui.root.findByProps({ 'data-queue-summary': 'true' }).props['aria-expanded'], false);
  assert.equal(env.queueRows().length, 0);
});

test('reloaded managed queue hides queued rows from transcript; edit/cancel use exact revisions and steer creates an outside user bubble', async ctx => {
  const env = await mountConversation(ctx);
  const { ui, act, flush } = env;
  await env.expandQueue();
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

test('agy-cli enables live insertion and the split steer menu instead of strict FIFO', async ctx => {
  const env = await mountConversation(ctx, { executor: 'agy-cli' });
  await env.expandQueue();
  // The session advertises steering:true, so every queued row gets
  // its live "insert now" action and the strict-FIFO note is absent.
  assert.equal(env.ui.root.findAllByProps({ 'data-queue-now': 'true' }).length, 2);
  assert.equal(env.ui.root.findAllByProps({ 'data-queue-strict-fifo': 'true' }).length, 0);

  const textarea = env.ui.root.findByType('textarea');
  await env.act(async () => {
    textarea.props.onChange({ target: { value: 'agy-cli split follow-up' } });
  });
  assert.equal(env.ui.root.findAllByProps({ 'data-testid': 'split-send-toggle' }).length, 1);
  assert.equal(env.ui.root.findByProps({ 'data-split-send': 'true' }).props['data-send-mode'], 'queue');

  // The opened split menu offers both queue (default) and mid-turn steer.
  const toggle = env.ui.root.findByProps({ 'data-testid': 'split-send-toggle' });
  await env.act(async () => { toggle.props.onClick(); });
  const options = env.ui.root.findAllByProps({ 'data-split-send-option': 'steer' });
  assert.equal(options.length, 1);
  assert.ok(env.ui.root.findAllByProps({ 'data-split-send-option': 'queue' }).length === 1);

  // Plain Enter keeps the queue default; it must not call the steer endpoint.
  await env.act(async () => {
    env.ui.root.findByType('textarea').props.onKeyDown({ key: 'Enter', metaKey: false, ctrlKey: false,
      shiftKey: false, altKey: false, nativeEvent: { isComposing: false, keyCode: 13 }, preventDefault() {} });
    await env.flush(); await env.flush(); await env.flush();
  });
  const turnPost = env.posts.find(post => post.url.endsWith('/native-turn') && typeof post.body.message === 'string');
  assert.ok(turnPost);
  assert.equal(turnPost.body.message, 'agy-cli split follow-up');
  assert.equal(env.posts.filter(post => post.url.includes(`/turns/${activeTurnId}/steer`)).length, 0);
});

test('an explicit steering:false agy-cli session stays queue-only and hides strict-FIFO when reorderable', async ctx => {
  const env = await mountConversation(ctx, { executor: 'agy-cli', steering: false });
  // Wait for the resolved explicit false capability to disable live steering.
  for (let i = 0; i < 8; i += 1) {
    await env.act(async () => { await env.flush(); });
    if (env.ui.root.findAllByProps({ 'data-testid': 'split-send-toggle' }).length === 0
      && env.ui.root.findAllByProps({ 'data-queue-now': 'true' }).length === 0) break;
  }
  assert.equal(env.ui.root.findAllByProps({ 'data-queue-now': 'true' }).length, 0);
  // Two web queued items are reorderable, so the contradictory "strict FIFO" note is omitted.
  assert.equal(env.ui.root.findAllByProps({ 'data-queue-strict-fifo': 'true' }).length, 0);
  const textarea = env.ui.root.findByType('textarea');
  await env.act(async () => {
    textarea.props.onChange({ target: { value: 'Strict capability follow-up' } });
  });
  assert.equal(env.ui.root.findAllByProps({ 'data-testid': 'split-send-toggle' }).length, 0);
  assert.equal(env.ui.root.findByProps({ 'data-split-send': 'true' }).props['data-send-mode'], 'queue');
});

test('non-reorderable steering:false session still shows the strict-FIFO note', async ctx => {
  const env = await mountConversation(ctx, {
    executor: 'agy-cli',
    steering: false,
    queue: [queueRow('q-1', 'Only queued task', 0)],
  });
  for (let i = 0; i < 8; i += 1) {
    await env.act(async () => { await env.flush(); });
    if (env.ui.root.findAllByProps({ 'data-queue-strict-fifo': 'true' }).length) break;
  }
  assert.equal(env.ui.root.findAllByProps({ className: 'queue-grip' }).length, 0);
  assert.ok(env.ui.root.findByProps({ 'data-queue-strict-fifo': 'true' }));
});

test('mixed non-web origin queue hides drag handles and shows strict-FIFO when steering is disabled', async ctx => {
  const env = await mountConversation(ctx, {
    executor: 'agy-cli',
    steering: false,
    queue: [
      queueRow('q-1', 'Web queued task', 0),
      { ...queueRow('q-2', 'Lark queued task', 0), origin: 'lark', input_mutation_allowed: false },
    ],
  });
  for (let i = 0; i < 8; i += 1) {
    await env.act(async () => { await env.flush(); });
    if (env.ui.root.findAllByProps({ 'data-queue-strict-fifo': 'true' }).length) break;
  }
  await env.expandQueue();
  assert.equal(env.ui.root.findAllByProps({ className: 'queue-grip' }).length, 0);
  assert.ok(env.ui.root.findByProps({ 'data-queue-strict-fifo': 'true' }));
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
  await act(async () => { ui.root.findByProps({ 'data-testid': 'split-send-toggle' }).props.onClick(); });
  await act(async () => { ui.root.findByProps({ 'data-split-send-option': 'steer' }).props.onClick(); });
  const split = () => ui.root.findByProps({ 'data-split-send': 'true' });
  assert.equal(split().props['data-send-mode'], 'steer');
  assert.match(String(split().props.className), /is-steer/);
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

for (const sameReceipt of [true, false]) test(
  sameReceipt ? 'a persisted steering receipt suppresses its live echo' : 'identical steering text with a different identity stays visible',
  async ctx => {
  const persistedText = 'Persisted steering instruction';
  const messages = [
    { message_id: 'msg-active', role: 'user', text: 'Active original prompt', turn_id: activeTurnId,
      created_at: '2026-12-20T08:58:00Z' },
    { message_id: 'steer-abc', role: 'user', text: persistedText, turn_id: activeTurnId,
      created_at: '2026-12-20T08:59:00Z' },
  ];
  const env = await mountConversation(ctx, { messages, queue: [], directMessageId: sameReceipt ? 'steer-abc' : 'steer-next' });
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
  assert.equal(ui.root.findAllByProps({ 'data-original-steered': 'true' }).length, sameReceipt ? 0 : 1,
    'only an exact message id can suppress a live bubble');
  const badged = ui.root.findAllByProps({ 'data-original-steered-message': 'true' });
  assert.equal(badged.length, 1);
  assert.match(textOf(badged[0]), new RegExp(persistedText));
  assert.equal(textOf(ui.root.findByType('ol')).split(persistedText).length - 1, 1,
    'persisted steer appears exactly once in delivered history');
  assert.equal(t('loopx.original.steeredBadge').length > 0, true);
});

test('header Stop mid queue-mutation never aborts the queue lane or deadlocks tray busy state', async ctx => {
  let resolveEdit!: (response: Response) => void;
  const editGate = new Promise<Response>(resolve => { resolveEdit = resolve; });
  const env = await mountConversation(ctx, { queueInputGate: editGate });
  const { ui, act, flush } = env;
  await env.expandQueue();

  // Wait for the composer stop slot (running turn).
  let stopButton: ReturnType<typeof ui.root.findAll> | undefined;
  for (let i = 0; i < 8; i += 1) {
    await act(async () => { await flush(); });
    stopButton = ui.root.findAll(n => n.type === 'button'
      && typeof n.props.className === 'string' && n.props.className.includes('original-managed-stop'));
    if (stopButton.length) break;
  }
  assert.ok(stopButton && stopButton.length === 1, 'header Stop button is rendered for the active turn');

  // Start an inline edit on q-1; its mutation hangs on the deferred gate.
  await act(async () => { ui.root.findAllByProps({ 'data-queue-edit': 'true' })[0]!.props.onClick(); });
  const editor = ui.root.findByProps({ 'data-queue-edit-input': 'true' });
  await act(async () => { editor.props.onChange({ target: { value: 'Concurrent edit text' } }); });
  await act(async () => {
    ui.root.findByProps({ 'data-queue-save': 'true' }).props.onClick();
    await flush(); await flush();
  });
  const editButtonsWhileBusy = () => ui.root.findAllByProps({ 'data-queue-edit': 'true' });
  assert.ok(editButtonsWhileBusy().length >= 1);
  assert.ok(editButtonsWhileBusy().every(button => button.props.disabled === true),
    'queue tray shows busy while the mutation is in flight');

  // Click the header Stop while the queue request is pending. The shared header lane must not
  // abort the independent queue request or bump its generation.
  await act(async () => { stopButton![0]!.props.onClick(); await flush(); await flush(); });

  // Resolve the queued edit successfully.
  await act(async () => {
    resolveEdit(Response.json({ ok: true, session_id: 'second', queued_turn_id: 'q-1',
      operation_id: env.posts.find(post => post.url.endsWith('/q-1/input'))!.body.operation_id, action: 'edit', input_revision: 4, status: 'applied' }));
    await flush(); await flush(); await flush();
  });

  const editButtons = ui.root.findAllByProps({ 'data-queue-edit': 'true' });
  assert.ok(editButtons.length >= 2, 'both queued rows are back in view');
  assert.ok(editButtons.every(button => button.props.disabled === false),
    'queueBusyTurnId must clear after the queue mutation even when header Stop ran concurrently');
  assert.match(env.queueText(), /Concurrent edit text/, 'the queue edit patch is applied');
});

test('active false→true toggle during an in-flight queue mutation unlocks the tray and permits later mutations', async ctx => {
  let resolveMutation!: (response: Response) => void;
  const mutationGate = new Promise<Response>(resolve => { resolveMutation = resolve; });
  const env = await mountConversation(ctx, { queueInputGate: mutationGate });
  const { ui, act, flush, posts } = env;
  await env.expandQueue();
  const React = await import('react');
  const { OriginalConversations } = await import('../src/components/OriginalConversations');

  const renderWithActive = async (active: boolean) => {
    await act(async () => {
      ui.update(React.createElement(OriginalConversations, {
        goalId: 'goal', agents: ['writer'], token: 'tok', directReader: true, active,
      }));
    });
  };
  const editButtons = () => ui.root.findAllByProps({ 'data-queue-edit': 'true' });
  const cancelButtons = () => ui.root.findAllByProps({ 'data-queue-cancel': 'true' });

  // Start a cancel on q-1; its mutation hangs on the deferred gate. Cancel has no
  // tray-local saving flag, so its disabled state is driven solely by busyTurnId.
  await act(async () => { cancelButtons()[0]!.props.onClick(); await flush(); await flush(); });
  assert.ok(cancelButtons().every(button => button.props.disabled === true),
    'queue tray is busy while the gated mutation is in flight');
  assert.ok(editButtons().every(button => button.props.disabled === true),
    'all tray actions share the busy lock');

  // active toggles true -> false -> true while the mutation is still pending. The layout
  // effect cleanup aborts and invalidates the queue lane, so the stale finally can never
  // clear queueBusyTurnId itself; the effect body must reset it.
  await renderWithActive(false);
  await renderWithActive(true);
  await act(async () => { await flush(); await flush(); });
  await env.expandQueue();

  assert.ok(cancelButtons().length === 2, 'both queued rows still render after the toggle');
  assert.ok(cancelButtons().every(button => button.props.disabled === false),
    'cancel buttons must unlock immediately after active returns to true');
  assert.ok(editButtons().every(button => button.props.disabled === false),
    'edit buttons must unlock immediately after active returns to true');

  // Resolve the stale gated request. Its generation is invalid, so it returns early and
  // must not re-lock the tray.
  await act(async () => {
    resolveMutation(Response.json({ ok: true, session_id: 'second', queued_turn_id: 'q-1',
      operation_id: 'op-toggle-race', action: 'cancel', status: 'applied' }));
    await flush(); await flush(); await flush();
  });
  assert.ok(cancelButtons().every(button => button.props.disabled === false),
    'resolving the aborted generation must not re-lock the tray');

  // A brand-new queue mutation is accepted and posted with the fresh generation.
  await act(async () => {
    cancelButtons()[1]!.props.onClick();
    await flush(); await flush();
  });
  const cancelPost = posts.filter(post => post.url.endsWith('/queue/q-2/input'))
    .find(post => post.body.action === 'cancel');
  assert.ok(cancelPost, 'a subsequent cancel mutation must be posted after the toggle race');
  assert.equal(cancelPost!.body.expected_revision, 1);
});

test('choose() through back-to-list and reselect clears a stale queue busy id for the next row', async ctx => {
  let resolveMutation!: (response: Response) => void;
  const mutationGate = new Promise<Response>(resolve => { resolveMutation = resolve; });
  const env = await mountConversation(ctx, { queueInputGate: mutationGate });
  const { ui, act, flush } = env;
  await env.expandQueue();

  // Start a gated cancel on q-1 and confirm the tray is locked.
  await act(async () => {
    ui.root.findAllByProps({ 'data-queue-cancel': 'true' })[0]!.props.onClick();
    await flush(); await flush();
  });
  assert.ok(ui.root.findAllByProps({ 'data-queue-cancel': 'true' })
    .every(button => button.props.disabled === true));

  // Back to the directory: choose(null) aborts/invalidates the queue lane and must clear
  // the busy id synchronously (matching setLaunching/setControlBusyOp).
  const back = ui.root.findByProps({ className: 'text-btn original-back-btn' });
  await act(async () => { back.props.onClick(); await flush(); await flush(); });
  for (let i = 0; i < 8; i += 1) {
    await act(async () => { await flush(); });
    if (ui.root.findAllByType('button').some(b => b.props.className === 'goal-files-row')) break;
  }
  const row = ui.root.findAll(node => node.props?.className === 'goal-files-row');
  assert.equal(row.length, 1, 'the directory lists the sole session again');

  // Reselect the session via choose(row); the fresh tray must render unlocked.
  await act(async () => { row[0]!.props.onClick(); await flush(); await flush(); });
  for (let i = 0; i < 8; i += 1) {
    await act(async () => { await flush(); });
    if (ui.root.findAllByProps({ 'data-original-queue': 'true' }).length) break;
  }
  await env.expandQueue();
  const cancels = ui.root.findAllByProps({ 'data-queue-cancel': 'true' });
  assert.ok(cancels.length >= 2, 'the queue tray is back for the reselected session');
  assert.ok(cancels.every(button => button.props.disabled === false),
    'choose() must leave the reselected row tray unlocked');

  // The stale gated request settling later must not re-lock anything.
  await act(async () => {
    resolveMutation(Response.json({ ok: true, status: 'applied' }));
    await flush(); await flush();
  });
  assert.ok(ui.root.findAllByProps({ 'data-queue-cancel': 'true' })
    .every(button => button.props.disabled === false));
});


test('editing an input outside loaded history reads full text without writing and keeps the opened revision', async ctx => {
  const text = 'Keep complete requirements. '.repeat(30) + 'Last acceptance condition';
  const env = await mountConversation(ctx, { messages: [], queuedText: text,
    queue: [queueRow('q-1', text, 4)] });
  await env.act(async () => { env.ui.root.findByProps({ 'data-queue-edit': 'true' }).props.onClick(); });
  const editor = env.ui.root.findByProps({ 'data-queue-edit-input': 'true' });
  assert.equal(editor.props.value, text);
  assert.equal(env.posts.length, 0);
  await env.act(async () => {
    editor.props.onChange({ target: { value: text + ' Edited.' } });
  });
  await env.act(async () => { env.ui.root.findByProps({ 'data-queue-save': 'true' }).props.onClick(); });
  assert.equal(env.posts.length, 1);
  assert.equal(env.posts[0]!.body.expected_revision, 4);
  assert.equal(env.posts[0]!.body.message, text + ' Edited.');
});

test('cancelled input reads cannot reopen an editor or write', async ctx => {
  let release!: (response: Response) => void;
  const gate = new Promise<Response>(resolve => { release = resolve; });
  const env = await mountConversation(ctx, { readInputGate: gate });
  await env.expandQueue();
  await env.act(async () => { env.ui.root.findAllByProps({ 'data-queue-edit': 'true' })[0]!.props.onClick(); });
  assert.equal(env.ui.root.findByProps({ 'data-queue-save': 'true' }).props.disabled, true);
  await env.act(async () => { env.ui.root.findByProps({ 'data-queue-edit-cancel': 'true' }).props.onClick(); });
  await env.act(async () => {
    release(Response.json({ ok: true, schema_version: 'loopx_chat_store_v1', session: makeSession(),
      message_page: { turn_id: 'q-1' }, messages: [{ role: 'user', turn_id: 'q-1',
        text: 'Full first queued text from history', queue_input_revision: 3 }] }));
    await env.flush();
  });
  assert.equal(env.ui.root.findAllByProps({ 'data-queue-edit-input': 'true' }).length, 0);
  assert.equal(env.posts.length, 0);
});

test('queued tray renders drag handles for multiple items and reorders via keyboard', async ctx => {
  const env = await mountConversation(ctx, {
    queue: [
      queueRow('q-1', 'First waiting task', 0),
      queueRow('q-2', 'Second waiting task', 0),
      queueRow('q-3', 'Third waiting task', 0),
    ],
  });
  await env.expandQueue();
  const grips = env.ui.root.findAllByProps({ className: 'queue-grip' });
  assert.equal(grips.length, 3);
  assert.deepEqual(
    env.ui.root.findAll(n => typeof n.props?.['data-queue-turn'] === 'string').map(n => n.props['data-queue-turn']),
    ['q-1', 'q-2', 'q-3'],
  );

  // Move q-2 up with ArrowUp on its grip button.
  await env.act(async () => {
    grips[1]!.props.onKeyDown({ key: 'ArrowUp', preventDefault() {} });
    await env.flush();
    await env.flush();
  });
  assert.equal(env.posts.length, 1);
  assert.equal(env.posts[0]!.url, `${queuePath}/reorder`);
  assert.deepEqual(env.posts[0]!.body, { turn_ids: ['q-2', 'q-1', 'q-3'] });
  assert.deepEqual(
    env.ui.root.findAll(n => typeof n.props?.['data-queue-turn'] === 'string').map(n => n.props['data-queue-turn']),
    ['q-2', 'q-1', 'q-3'],
  );
});

test('single queued item hides the drag handle to stay quiet', async ctx => {
  const env = await mountConversation(ctx, { queue: [queueRow('q-1', 'Sole queued task', 0)] });
  assert.equal(env.ui.root.findAllByProps({ className: 'queue-grip' }).length, 0);
});

async function mountSteerTimelineConversation(ctx: import('node:test').TestContext, onSteer?: (id: string) => Promise<Response>) {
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

  const session = { ...makeSession('codex'), steering: true };
  let messages: Record<string, unknown>[] = [
    { message_id: 'msg-active', role: 'user', text: 'Initial prompt', turn_id: activeTurnId,
      created_at: '2026-12-26T01:00:00Z' },
  ];
  const encoder = new TextEncoder();
  let streamController: ReadableStreamDefaultController<Uint8Array> | null = null;
  const fetchMock = async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if ((init?.method ?? 'GET') === 'POST' && url.includes(`/turns/${activeTurnId}/steer`)) {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      if (onSteer) return onSteer(String(body.client_ingress_id));
      return Response.json({ ok: true, session_id: 'second', turn_id: activeTurnId,
        client_ingress_id: body.client_ingress_id, message_id: 'steer-opt-1', status: 'delivered', created: true });
    }
    if (url.includes(`/turns/${activeTurnId}/events`)) {
      return new Response(new ReadableStream<Uint8Array>({
        start(controller) { streamController = controller; },
      }), { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
    }
    if (url.endsWith('/api/chat/capabilities')) {
      return Response.json({ ok: true, adapters: [{ agent_id: 'codex', available: true, steering: true }] });
    }
    if (url === queuePath) {
      return Response.json({ ok: true, session_id: 'second', active_turn_id: activeTurnId, turns: [] });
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
  for (let i = 0; i < 10; i += 1) {
    await act(async () => { await flush(); });
    if (streamController && ui.root.findAllByProps({ 'data-live-turn': activeTurnId }).length) break;
  }
  ctx.after(() => {
    if (streamController) { try { streamController.close(); } catch { /* already closed */ } }
    act(() => ui.unmount());
  });

  const emit = async (id: string, kind: string, payload: Record<string, unknown>, createdAt?: string) => {
    await act(async () => {
      streamController!.enqueue(encoder.encode(
        `id: ${id}\nevent: ${kind}\ndata: ${JSON.stringify({ kind, payload, ...(createdAt ? { created_at: createdAt } : {}) })}\n\n`,
      ));
      await flush();
    });
  };
  const walkTree = (node: unknown, out: Array<{ props: Record<string, unknown>; text: string }> = []) => {
    if (!node || typeof node !== 'object') return out;
    if (Array.isArray(node)) { for (const child of node) walkTree(child, out); return out; }
    const el = node as { props?: Record<string, unknown>; children?: unknown[] };
    if (el.props) out.push({ props: el.props, text: textOf(el) });
    if (Array.isArray(el.children)) for (const child of el.children) walkTree(child, out);
    return out;
  };
  return { ui, act, flush, emit, walkTree, storage };
}

test('live turn.steered places pre-steer segment above steer bubble and post-steer work/reply below (single & consecutive double steer)', async ctx => {
  const env = await mountSteerTimelineConversation(ctx);

  await env.emit('1', 'agent.phase', {
    label: 'Reading',
    step: { id: 's0', kind: 'command', state: 'completed', title: 'Inspect layout', verb: 'read', detail: 'cat layout.css' },
  }, '2026-12-26T01:00:05Z');
  await env.emit('2', 'answer.delta', { text: 'Pre-steer analysis.' }, '2026-12-26T01:00:08Z');
  await env.emit('3', 'turn.steered', {
    client_ingress_id: 'cid-1', message_id: 'steer-1', message: 'First steer instruction',
  }, '2026-12-26T01:00:12Z');
  await env.emit('4', 'agent.phase', {
    label: 'Running',
    step: { id: 's1', kind: 'command', state: 'completed', title: 'Run check', verb: 'run', detail: 'npm test' },
  }, '2026-12-26T01:00:15Z');
  await env.emit('5', 'answer.delta', { text: 'After first steer.' }, '2026-12-26T01:00:18Z');

  let nodes = env.walkTree(env.ui.toJSON());
  let seg0 = nodes.findIndex(n => n.props['data-live-turn-segment'] === 0);
  let steer1 = nodes.findIndex(n => n.props['data-original-steered'] === 'true' && n.props['data-steer-id'] === 'cid-1');
  let active = nodes.findIndex(n => n.props['data-live-turn'] === activeTurnId);
  assert.ok(seg0 >= 0 && steer1 > seg0 && active > steer1,
    `expected strict order seg0(${seg0}) < steer1(${steer1}) < active(${active})`);
  assert.match(nodes[seg0]!.text, /Pre-steer analysis\./);
  assert.match(nodes[steer1]!.text, /First steer instruction/);
  assert.match(nodes[active]!.text, /After first steer\./);

  // Second consecutive steer seals segment 1 and pushes active segment further down.
  await env.emit('6', 'turn.steered', {
    client_ingress_id: 'cid-2', message_id: 'steer-2', message: 'Second steer instruction',
  }, '2026-12-26T01:00:22Z');
  await env.emit('7', 'agent.phase', {
    label: 'Verifying',
    step: { id: 's2', kind: 'command', state: 'running', title: 'Verify screenshot', verb: 'run', detail: 'node verify.mjs' },
  }, '2026-12-26T01:00:25Z');
  await env.emit('8', 'answer.delta', { text: 'After second steer.' }, '2026-12-26T01:00:28Z');

  nodes = env.walkTree(env.ui.toJSON());
  seg0 = nodes.findIndex(n => n.props['data-live-turn-segment'] === 0);
  steer1 = nodes.findIndex(n => n.props['data-original-steered'] === 'true' && n.props['data-steer-id'] === 'cid-1');
  const seg1 = nodes.findIndex(n => n.props['data-live-turn-segment'] === 1);
  const steer2 = nodes.findIndex(n => n.props['data-original-steered'] === 'true' && n.props['data-steer-id'] === 'cid-2');
  active = nodes.findIndex(n => n.props['data-live-turn'] === activeTurnId);
  assert.ok(seg0 >= 0 && steer1 > seg0 && seg1 > steer1 && steer2 > seg1 && active > steer2,
    `expected strict double-steer order: seg0(${seg0}) < steer1(${steer1}) < seg1(${seg1}) < steer2(${steer2}) < active(${active})`);
  assert.match(nodes[seg1]!.text, /After first steer\./);
  assert.match(nodes[steer2]!.text, /Second steer instruction/);
  assert.match(nodes[active]!.text, /After second steer\./);
});

for (const failureFirst of [false, true]) test(
  'direct steer settles from its own event ' + (failureFirst ? 'after a lost receipt' : 'before a late response'), async ctx => {
    let finish!: (response: Response) => void;
    const gate = new Promise<Response>(resolve => { finish = resolve; });
    const ids: string[] = [];
    const env = await mountSteerTimelineConversation(ctx, id => { ids.push(id); return gate; });
    const { ui, act, flush } = env;
    const input = () => ui.root.findByType('textarea');
    const message = 'Check the mobile layout';
    const type = (value: string) => act(async () => { input().props.onChange({ target: { value } }); });
    await type(message);
    await act(async () => {
      void input().props.onKeyDown({ key: 'Enter', metaKey: true, nativeEvent: {}, preventDefault() {} });
      await flush();
    });
    assert.equal(ids.length, 1);
    const retry = () => ui.root.findAllByProps({ 'aria-label': t('common.retry') });
    const pending = () => ui.root.findAllByProps({ 'data-steer-id': ids[0] });
    assert.equal(input().props.value, '');
    assert.equal(retry().length, 0);
    assert.ok(textOf(pending()[0]).includes(message));
    assert.equal(pending()[0].findAllByProps({ 'data-original-steered-badge': 'true' }).length, 0);
    assert.equal(input().props.disabled || input().props.readOnly, false);
    await type('Next draft');
    const fail = () => act(async () => { finish(Response.json({ ok: false }, { status: 503 })); await flush(); });
    if (failureFirst) {
      await fail();
      assert.equal(input().props.value, 'Next draft');
      assert.equal(retry().length, 1);
    }
    await env.emit('1', 'turn.steered', { client_ingress_id: 'other', message_id: 'steer-other', message });
    assert.equal(input().props.disabled || input().props.readOnly, false);
    assert.equal(env.storage.size, 1);
    await env.emit('2', 'turn.steered', { client_ingress_id: ids[0], message_id: 'steer-mine' });
    assert.equal(pending().length, 1);
    assert.equal(input().props.disabled || input().props.readOnly, false);
    assert.equal(input().props.value, 'Next draft');
    assert.equal(env.storage.size, 0);
    assert.equal(retry().length, 0);
    const mine = ui.root.findAllByProps({ 'data-steer-id': ids[0] });
    assert.equal(mine.length, 1);
    assert.ok(textOf(mine[0]).includes(message), 'a marker without text must retain the submitted words');
    if (!failureFirst) await fail();
    assert.equal(input().props.value, 'Next draft');
    assert.equal(ui.root.findAllByProps({ role: 'alert', className: 'goal-failure' }).length, 0);
    assert.equal(ids.length, 1);
  },
);

test('optimistic steer sits below active segment until SSE turn.steered claims it without duplication', async ctx => {
  const env = await mountSteerTimelineConversation(ctx);
  await env.emit('1', 'answer.delta', { text: 'Working on step one.' }, '2026-12-26T01:00:05Z');

  // Send an optimistic steer directly via composer split-send -> steer.
  const textarea = env.ui.root.findByType('textarea');
  await env.act(async () => {
    textarea.props.onChange({ target: { value: 'Check mobile dark theme' } });
  });
  await env.act(async () => {
    textarea.props.onKeyDown({
      key: 'Enter', metaKey: true, ctrlKey: false, shiftKey: false, altKey: false,
      nativeEvent: { isComposing: false, keyCode: 13 }, preventDefault() {},
    });
    await env.flush(); await env.flush();
  });

  // Before SSE turn.steered arrives: active segment is above optimistic steer bubble.
  let nodes = env.walkTree(env.ui.toJSON());
  let steeredNodes = nodes.filter(n => n.props['data-original-steered'] === 'true');
  assert.equal(steeredNodes.length, 1);
  let activeIdx = nodes.findIndex(n => n.props['data-live-turn'] === activeTurnId);
  let optIdx = nodes.findIndex(n => n.props['data-original-steered'] === 'true');
  assert.ok(activeIdx >= 0 && optIdx > activeIdx, 'optimistic steer should appear below active segment');

  // SSE turn.steered arrives and claims the optimistic steer; post-steer reply now renders below it.
  await env.emit('2', 'turn.steered', {
    client_ingress_id: 'cid-sse-1', message_id: 'steer-opt-1', message: 'Check mobile dark theme',
  }, '2026-12-26T01:00:10Z');
  await env.emit('3', 'answer.delta', { text: 'Checking mobile dark theme now.' }, '2026-12-26T01:00:12Z');

  nodes = env.walkTree(env.ui.toJSON());
  steeredNodes = nodes.filter(n => n.props['data-original-steered'] === 'true');
  assert.equal(steeredNodes.length, 1, 'claimed optimistic steer must render exactly once');
  const seg0 = nodes.findIndex(n => n.props['data-live-turn-segment'] === 0);
  const steerIdx = nodes.findIndex(n => n.props['data-original-steered'] === 'true');
  activeIdx = nodes.findIndex(n => n.props['data-live-turn'] === activeTurnId);
  assert.ok(seg0 >= 0 && steerIdx > seg0 && activeIdx > steerIdx,
    `expected seg0(${seg0}) < steer(${steerIdx}) < active(${activeIdx})`);
  assert.match(nodes[seg0]!.text, /Working on step one\./);
  assert.match(nodes[activeIdx]!.text, /Checking mobile dark theme now\./);
});

test('mid-turn history containing a persisted steer-* row claimed by live priorSegments never duplicates or jumps', async ctx => {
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

  const session = { ...makeSession('codex'), steering: true };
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
  // Persisted steer-persisted-1 is already present in view.messages when attaching to the active turn.
  const messages = [
    { message_id: 'msg-active', role: 'user', text: 'Initial prompt', turn_id: activeTurnId,
      created_at: '2026-12-26T01:00:00Z' },
    { message_id: 'steer-persisted-1', role: 'user', text: 'Persisted mid-turn steer', turn_id: activeTurnId,
      client_ingress_id: 'cid-persisted-1', created_at: '2026-12-26T01:00:10Z' },
  ];
  const encoder = new TextEncoder();
  let streamController: ReadableStreamDefaultController<Uint8Array> | null = null;
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL) => {
    const url = String(input);
    if (url.includes(`/turns/${activeTurnId}/events`)) {
      return new Response(new ReadableStream<Uint8Array>({
        start(controller) {
          streamController = controller;
          const frames = [
            { id: '1', kind: 'answer.delta', created_at: '2026-12-26T01:00:05Z', payload: { text: 'Before steer.' } },
            { id: '2', kind: 'turn.steered', created_at: '2026-12-26T01:00:10Z',
              payload: { client_ingress_id: 'cid-persisted-1', message_id: 'steer-persisted-1', message: 'Persisted mid-turn steer' } },
            { id: '3', kind: 'answer.delta', created_at: '2026-12-26T01:00:15Z', payload: { text: 'After steer.' } },
          ];
          for (const frame of frames) {
            controller.enqueue(encoder.encode(
              `id: ${frame.id}\nevent: ${frame.kind}\ndata: ${JSON.stringify(frame)}\n\n`,
            ));
          }
        },
      }), { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
    }
    if (url.endsWith('/api/chat/capabilities')) {
      return Response.json({ ok: true, adapters: [{ agent_id: 'codex', available: true, steering: true }] });
    }
    if (url === queuePath) {
      return Response.json({ ok: true, session_id: 'second', active_turn_id: activeTurnId, turns: [] });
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
  });

  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversations, {
      goalId: 'goal', agents: ['writer'], token: 'tok', directReader: true, active: true,
    }));
  });
  const flush = () => new Promise<void>(resolve => setTimeout(resolve, 0));
  for (let i = 0; i < 10; i += 1) {
    await act(async () => { await flush(); });
    if (ui.root.findAllByProps({ 'data-live-turn-segment': 0 }).length) break;
  }
  ctx.after(() => {
    if (streamController) { try { streamController.close(); } catch { /* already closed */ } }
    act(() => ui.unmount());
  });

  const liveSteers = ui.root.findAllByProps({ 'data-original-steered': 'true' });
  const historySteers = ui.root.findAllByProps({ 'data-original-steered-message': 'true' });
  assert.equal(liveSteers.length, 1, 'persisted steer must render once in the live segment slot');
  assert.equal(historySteers.length, 0, 'claimed steer must be filtered from visibleMessages');
  // In directReader mode, once steered, the active turn's initial prompt moves above liveBubble.
  const initialNodes = ui.root.findAllByProps({ 'data-live-turn-initial': activeTurnId });
  assert.equal(initialNodes.length, 1);
  assert.match(textOf(initialNodes[0]), /Initial prompt/);
  assert.equal(ui.root.findAllByType('ol').length, 0, 'no redundant history list when only active turn rows exist');
});

test('real Core promoted queued_turn_id steer (no payload.message, no client_ingress_id) recovers text/image, places image outside .bubble, and groups initial prompt above', async ctx => {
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

  const tinyPng = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==';
  const session = { ...makeSession('codex'), steering: true };
  // Matches real Core persistence: promoted message keeps its original turn_id (q-promoted), no client_ingress_id.
  const messages = [
    { message_id: 'msg-older', role: 'user', text: 'Older turn prompt', turn_id: 'turn-old',
      created_at: '2026-12-26T00:50:00Z' },
    { message_id: 'msg-active', role: 'user', text: 'Active initial prompt', turn_id: activeTurnId,
      created_at: '2026-12-26T01:00:00Z' },
    { message_id: 'msg-q-promoted', role: 'user', text: '', turn_id: 'q-promoted',
      attachments: [{ data_url: tinyPng, name: 'only-image.png' }],
      created_at: '2026-12-26T01:00:10Z' },
  ];
  const encoder = new TextEncoder();
  let streamController: ReadableStreamDefaultController<Uint8Array> | null = null;
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL) => {
    const url = String(input);
    if (url.includes(`/turns/${activeTurnId}/events`)) {
      return new Response(new ReadableStream<Uint8Array>({
        start(controller) {
          streamController = controller;
          // Real Core payload: NO payload.message and NO message_id for promoted queued turns.
          const frames = [
            { id: '1', kind: 'answer.delta', created_at: '2026-12-26T01:00:05Z', payload: { text: 'Before promoted steer.' } },
            { id: '2', kind: 'turn.steered', created_at: '2026-12-26T01:00:10Z',
              payload: { client_ingress_id: 'cid-promoted-1', queued_turn_id: 'q-promoted' } },
            { id: '3', kind: 'answer.delta', created_at: '2026-12-26T01:00:15Z', payload: { text: 'After promoted steer.' } },
          ];
          for (const frame of frames) {
            controller.enqueue(encoder.encode(
              `id: ${frame.id}\nevent: ${frame.kind}\ndata: ${JSON.stringify(frame)}\n\n`,
            ));
          }
        },
      }), { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
    }
    if (url.endsWith('/api/chat/capabilities')) {
      return Response.json({ ok: true, adapters: [{ agent_id: 'codex', available: true, steering: true }] });
    }
    if (url === queuePath) {
      return Response.json({ ok: true, session_id: 'second', active_turn_id: activeTurnId, turns: [] });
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
  });

  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(OriginalConversations, {
      goalId: 'goal', agents: ['writer'], token: 'tok', directReader: true, active: true,
    }));
  });
  const flush = () => new Promise<void>(resolve => setTimeout(resolve, 0));
  for (let i = 0; i < 10; i += 1) {
    await act(async () => { await flush(); });
    if (ui.root.findAllByProps({ 'data-live-turn-segment': 0 }).length) break;
  }
  ctx.after(() => {
    if (streamController) { try { streamController.close(); } catch { /* already closed */ } }
    act(() => ui.unmount());
  });

  const walkTree = (node: unknown, out: Array<{ type: string; props: Record<string, unknown>; text: string }> = []) => {
    if (!node || typeof node !== 'object') return out;
    if (Array.isArray(node)) { for (const child of node) walkTree(child, out); return out; }
    const el = node as { type?: unknown; props?: Record<string, unknown>; children?: unknown[] };
    if (el.props) out.push({ type: String(el.type ?? ''), props: el.props, text: textOf(el) });
    if (Array.isArray(el.children)) for (const child of el.children) walkTree(child, out);
    return out;
  };
  const nodes = walkTree(ui.toJSON());
  const initIdx = nodes.findIndex(n => n.props['data-live-turn-initial'] === activeTurnId);
  const seg0Idx = nodes.findIndex(n => n.props['data-live-turn-segment'] === 0);
  const steerIdx = nodes.findIndex(n => n.props['data-original-steered'] === 'true');
  const activeIdx = nodes.findIndex(n => n.props['data-live-turn'] === activeTurnId);
  const olIdx = nodes.findIndex(n => n.type === 'ol');
  assert.ok(initIdx >= 0 && seg0Idx > initIdx && steerIdx > seg0Idx && activeIdx > steerIdx && olIdx > activeIdx,
    `expected initial(${initIdx}) < seg0(${seg0Idx}) < steer(${steerIdx}) < active(${activeIdx}) < olderHistory(${olIdx})`);

  // Image-only steered bubble renders image OUTSIDE .bubble and has NO fake steerSent text.
  const steerInst = ui.root.findByProps({ 'data-original-steered': 'true' });
  assert.equal(steerInst.findAllByType('img').length, 1);
  assert.equal(steerInst.findAllByProps({ className: 'bubble' }).length, 0,
    'image-only steer must not render an empty or fake-text .bubble');
  assert.doesNotMatch(textOf(steerInst), new RegExp(t('loopx.original.steerSent')));
  assert.equal(ui.root.findAllByProps({ 'data-original-steered-message': 'true' }).length, 0);
  assert.match(textOf(ui.root.findByType('ol')), /Older turn prompt/);
  assert.doesNotMatch(textOf(ui.root.findByType('ol')), /Active initial prompt/);
});

test('failed queue reorder displays localized error without clearing it or leaking snake_case error_code', async ctx => {
  const env = await mountConversation(ctx, {
    queue: [
      queueRow('q-1', 'First waiting task', 0),
      queueRow('q-2', 'Second waiting task', 0),
    ],
    queueReorderHandler: () => Response.json(
      { ok: false, error: 'queue_steering_in_progress', error_code: 'queue_steering_in_progress' },
      { status: 409 },
    ),
  });
  await env.expandQueue();
  const grips = env.ui.root.findAllByProps({ className: 'queue-grip' });
  await env.act(async () => {
    grips[1]!.props.onKeyDown({ key: 'ArrowUp', preventDefault() {} });
    await env.flush();
    await env.flush();
  });
  assert.equal(env.posts.length, 1);
  assert.equal(env.posts[0]!.url, `${queuePath}/reorder`);
  const alert = env.ui.root.findByProps({ role: 'alert', className: 'goal-failure original-queue-error' });
  assert.equal(textOf(alert), t('loopx.original.queueErrorSteeringInProgress'));
  assert.doesNotMatch(textOf(alert), /queue_steering_in_progress/);
});

test('queue mutation errors show localized copy without exposing snake_case codes, and cancel/Esc clears them', async ctx => {
  const { formatQueueMutationError } = await import('../src/components/OriginalQueueTray');
  const { OriginalQueueMutationError } = await import('../src/loopx/original-conversations');
  for (const code of [
    'queue_mutation_source_unavailable',
    'queue_steering_source_unavailable',
    'queue_turn_already_started',
    'queue_input_revision_conflict',
    'queue_mutation_in_progress',
    'queue_steering_in_progress',
    'queue_mutation_identity_conflict',
    'session_closed',
    'unknown_internal_snake_code',
  ]) {
    const formatted = formatQueueMutationError(new OriginalQueueMutationError(code, 409, code));
    assert.ok(formatted.length > 0);
    assert.doesNotMatch(formatted, /^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$/);
    assert.ok(!formatted.includes(code), `must not expose raw code ${code}`);
  }
  // Prototype keys must never resolve through `in` or throw inside `t(...)`.
  assert.equal(formatQueueMutationError(new OriginalQueueMutationError('constructor', 409, 'toString')), 'constructor');
  assert.equal(formatQueueMutationError(new OriginalQueueMutationError('', 409, '__proto__')), t('loopx.original.queueActionFailed'));

  let failOnce = true;
  const env = await mountConversation(ctx, {
    queueInputHandler: (_url, body) => {
      if (failOnce) {
        failOnce = false;
        return Response.json(
          { ok: false, error: 'queue_mutation_source_unavailable', error_code: 'queue_mutation_source_unavailable' },
          { status: 409 },
        );
      }
      return Response.json({
        ok: true, session_id: 'second', queued_turn_id: 'q-1',
        operation_id: body.operation_id, action: body.action,
        input_revision: Number(body.expected_revision) + 1, status: 'applied',
      });
    },
  });
  await env.expandQueue();
  await env.act(async () => { env.ui.root.findAllByProps({ 'data-queue-edit': 'true' })[0]!.props.onClick(); });
  const editor = env.ui.root.findByProps({ 'data-queue-edit-input': 'true' });
  assert.doesNotMatch(String(editor.props.className), /\bqueue-text\b/);
  assert.equal(editor.props.rows, 2);
  await env.act(async () => { editor.props.onChange({ target: { value: 'Updated message\nSecond line' } }); });
  await env.act(async () => {
    env.ui.root.findByProps({ 'data-queue-save': 'true' }).props.onClick();
    await env.flush(); await env.flush();
  });
  const alert = env.ui.root.findByProps({ role: 'alert', className: 'goal-failure original-queue-error' });
  assert.doesNotMatch(textOf(alert), /queue_mutation_source_unavailable/);
  assert.match(textOf(alert), /无法|不支持|cannot|編集|削除|更新/);

  // Cancelling via Escape clears the stale error alert.
  await env.act(async () => {
    env.ui.root.findByProps({ 'data-queue-edit-input': 'true' }).props.onKeyDown({
      key: 'Escape', preventDefault() {},
    });
  });
  assert.equal(env.ui.root.findAllByProps({ role: 'alert', className: 'goal-failure original-queue-error' }).length, 0);

  // User can reopen edit and save cleanly after a prior failure.
  await env.act(async () => { env.ui.root.findAllByProps({ 'data-queue-edit': 'true' })[0]!.props.onClick(); });
  await env.act(async () => {
    env.ui.root.findByProps({ 'data-queue-edit-input': 'true' }).props.onChange({ target: { value: 'Saved after retry' } });
  });
  await env.act(async () => {
    env.ui.root.findByProps({ 'data-queue-save': 'true' }).props.onClick();
    await env.flush(); await env.flush();
  });
  assert.equal(env.ui.root.findAllByProps({ role: 'alert', className: 'goal-failure original-queue-error' }).length, 0);
  assert.match(env.queueText(), /Saved after retry/);
});

test('an active input cannot remain in a late queue snapshot or hide its prompt', async ctx => {
  const env = await mountConversation(ctx, {
    queue: [queueRow(activeTurnId, 'Active original prompt'), queueRow('q-1', 'Waiting task')],
  });
  const tray = env.ui.root.findByProps({ 'data-original-queue': 'true' });
  assert.equal(tray.props['data-queued-count'], 1);
  assert.doesNotMatch(textOf(tray), /Active original prompt/);
  assert.match(textOf(env.ui.root.findByType('ol')), /Active original prompt/);
});

test('a claim racing a mutation retires only that row despite a stale reload', async ctx => {
  const env = await mountConversation(ctx, {
    queueInputHandler: () => Response.json({ ok: false, error_code: 'queue_turn_already_started' }, { status: 409 }),
  });
  await env.expandQueue();
  await env.act(async () => {
    env.ui.root.findAllByProps({ 'data-queue-cancel': 'true' })[0]!.props.onClick();
    await env.flush(); await env.flush();
  });
  const tray = env.ui.root.findByProps({ 'data-original-queue': 'true' });
  assert.equal(tray.props['data-queued-count'], 1);
  assert.match(textOf(tray), /Second queued text/);
  assert.match(textOf(env.ui.root.findByType('ol')), /Full first queued text/);
  assert.ok(!textOf(env.ui.root).includes(t('loopx.original.queueErrorAlreadyStarted')));
});

for (const action of ['edit', 'cancel', 'now', 'retry']) test(
  'live queue supports ' + action + ' without blocking the next draft', async ctx => {
    const pending: Array<(r: Response) => void> = [];
    const ids: unknown[] = [];
    const env = await mountConversation(ctx, { queue: [], admit: body => {
      ids.push(body.operation_id);
      return new Promise(resolve => pending.push(resolve));
    } });
    const { ui, act, flush } = env;
    const input = () => ui.root.findByType('textarea');
    const type = (value: string) => act(() => input().props.onChange({ target: { value } }));
    const send = () => ui.root.findByType('form').props.onSubmit({ preventDefault() {} });
    const click = (name: string) => act(async () => {
      ui.root.findByProps({ ['data-queue-' + name]: 'true' }).props.onClick();
      await flush();
    });
    type('First');
    act(() => { void send(); void send(); });
    assert.equal(env.queueRows().length, 1);
    assert.equal(input().props.value, '');
    assert.ok(!input().props.disabled && !input().props.readOnly);
    type('Second');
    await act(async () => { await flush(); });
    assert.equal(ids.length, 1);
    if (action === 'retry') {
      await act(async () => { pending[0](Response.json({}, { status: 503 })); await flush(); });
      assert.equal(input().props.value, 'Second');
      await act(async () => { ui.root.findByProps({ 'aria-label': t('common.retry') }).props.onClick(); await flush(); });
      assert.deepEqual(ids, [ids[0], ids[0]]);
    } else {
      await click(action);
      if (action === 'edit') {
        const editor = ui.root.findByProps({ 'data-queue-edit-input': 'true' });
        assert.equal(editor.props.value, 'First');
        act(() => editor.props.onChange({ target: { value: 'Updated' } }));
        await click('save');
        assert.match(env.queueText(), /Updated/);
      } else {
        assert.equal(env.queueRows().length, 0);
        if (action === 'now') assert.match(textOf(ui.root.findByProps({ 'data-original-steered': 'true' })), /First/);
      }
      assert.ok(!env.posts.some(p => p.url.includes('/queue/')));
    }
    act(() => { void send(); });
    assert.equal(input().props.value, '');
    type('Third');
    await act(async () => {
      pending[action === 'retry' ? 1 : 0](Response.json({ ok: true, session_id: 'second', turn_id: 'q-1',
        client_turn_id: 'managed.input.' + ids[0], status: 'queued' }));
      await flush(); await flush();
    });
    assert.equal(input().props.value, 'Third');
    if (action !== 'retry') {
      const post = env.posts.find(p => p.url.includes('/queue/q-1/'))!;
      if (action === 'now') assert.equal(post.body.target_turn_id, activeTurnId);
      else {
        assert.equal(post.body.action, action);
        assert.equal(post.body.expected_revision, 0);
        if (action === 'edit') assert.equal(post.body.message, 'Updated');
      }
    }
    assert.equal(ids.length, action === 'retry' ? 3 : 2);
  },
);

for (const failed of [true, false]) test('a queue editor preserves unsaved edits on ' +
  (failed ? 'admission failure' : 'ID assignment'), async ctx => {
  let reply!: (value: Response) => void;
  let operation: unknown;
  const queue: QueueRow[] = [];
  const env = await mountConversation(ctx, { queue, admit: body => {
    operation = body.operation_id;
    return new Promise(resolve => { reply = resolve; });
  } });
  const { ui, act, flush } = env;
  act(() => ui.root.findByType('textarea').props.onChange({ target: { value: 'Initial' } }));
  await act(async () => { void ui.root.findByType('form').props.onSubmit({ preventDefault() {} }); await flush(); });
  await act(async () => { ui.root.findByProps({ 'data-queue-edit': 'true' }).props.onClick(); await flush(); });
  const field = () => ui.root.findByProps({ 'data-queue-edit-input': 'true' });
  act(() => field().props.onChange({ target: { value: 'Still editing' } }));
  await act(async () => {
    if (failed) {
      reply(Response.json({}, { status: 503 }));
      await flush();
      return;
    }
    queue.push(queueRow('q-1', 'Initial'));
    reply(Response.json({ ok: true, session_id: 'second', turn_id: 'q-1',
      client_turn_id: 'managed.input.' + operation, status: 'queued' }));
    await flush();
  });
  if (failed) {
    const copy = () => ui.root.findByProps({ 'data-recover-edit': 'true' }).props.value;
    assert.equal(copy(), 'Still editing');
    await act(async () => { ui.root.findByProps({ 'aria-label': t('common.retry') }).props.onClick(); await flush(); });
    await act(async () => {
      queue.push(queueRow('q-1', 'Initial'));
      reply(Response.json({ ok: true, session_id: 'second', turn_id: 'q-1',
        client_turn_id: 'managed.input.' + operation, status: 'queued' }));
      await flush();
    });
    assert.equal(copy(), 'Still editing');
    assert.equal(env.posts.some(p => p.url.endsWith('/queue/q-1/input')), false);
    assert.equal(ui.root.findAllByProps({ 'aria-label': t('common.retry') }).length, 0);
    return;
  }
  assert.equal(field().props.value, 'Still editing');
  await act(async () => { ui.root.findByProps({ 'data-queue-save': 'true' }).props.onClick(); await flush(); });
  assert.equal(env.posts.find(p => p.url.endsWith('/queue/q-1/input'))?.body.message, 'Still editing');
});

test('two insertions settle independently in reverse order without affecting a new draft', async ctx => {
  const pending: Array<{ id: string; reply: (response: Response) => void }> = [];
  const env = await mountSteerTimelineConversation(ctx, id => new Promise<Response>(reply => pending.push({ id, reply })));
  const { ui, act, flush } = env;
  const input = () => ui.root.findByType('textarea');
  for (const message of ['One', 'Two']) {
    act(() => input().props.onChange({ target: { value: message } }));
    await act(async () => {
      void input().props.onKeyDown({ key: 'Enter', metaKey: true, nativeEvent: {}, preventDefault() {} });
      await flush();
    });
  }
  act(() => input().props.onChange({ target: { value: 'Three' } }));
  assert.equal(pending.length, 2);
  const rows = () => ui.root.findAllByProps({ 'data-original-steered': 'true' });
  assert.equal(rows().length, 2);
  for (const i of [1, 0]) {
    await env.emit(String(2 - i), 'turn.steered', { client_ingress_id: pending[i].id, message_id: 'insert-' + i });
    await act(async () => { pending[i].reply(Response.json({}, { status: 503 })); await flush(); });
    assert.equal(rows().length, 2);
    assert.equal(input().props.value, 'Three');
  }
  assert.equal(env.storage.size, 0);
});

for (const failure of ['HTTP 503', 'wrong operation', 'wrong revision']) test('deferred edit retries only the edit after ' + failure, async ctx => {
  let reply!: (value: Response) => void;
  let operation: unknown;
  let edits = 0;
  const env = await mountConversation(ctx, { queue: [], admit: body => {
    operation = body.operation_id;
    return new Promise(resolve => { reply = resolve; });
  }, queueInputHandler: (_, body) => {
    const first = ++edits === 1;
    if (first && failure === 'HTTP 503') return Response.json({}, { status: 503 });
    return Response.json({ ok: true, session_id: 'second', queued_turn_id: 'q-1',
      operation_id: first && failure === 'wrong operation' ? 'other' : body.operation_id,
      action: 'edit', input_revision: first && failure === 'wrong revision' ? 2 : 1, status: 'applied' });
  } });
  const { ui, act, flush } = env;
  act(() => ui.root.findByType('textarea').props.onChange({ target: { value: 'Initial' } }));
  await act(async () => { void ui.root.findByType('form').props.onSubmit({ preventDefault() {} }); await flush(); });
  await act(async () => { ui.root.findByProps({ 'data-queue-edit': 'true' }).props.onClick(); await flush(); });
  act(() => ui.root.findByProps({ 'data-queue-edit-input': 'true' }).props.onChange({ target: { value: 'Edited' } }));
  await act(async () => { ui.root.findByProps({ 'data-queue-save': 'true' }).props.onClick(); await flush(); });
  await act(async () => {
    reply(Response.json({ ok: true, session_id: 'second', turn_id: 'q-1',
      client_turn_id: 'managed.input.' + operation, status: 'queued' }));
    await flush(); await flush();
  });
  const recovery = () => ui.root.findAllByProps({ 'data-recover-edit': 'true' }).map(node => node.props.value);
  assert.deepEqual(recovery(), ['Edited']);
  if (failure !== 'HTTP 503') {
    await env.remount('before retry');
    assert.deepEqual(recovery(), ['Edited']);
    assert.equal(edits, 1, 'remount does not replay the edit');
  }
  await act(async () => { ui.root.findByProps({ 'aria-label': t('common.retry') }).props.onClick(); await flush(); });
  assert.equal(env.posts.filter(p => p.url.endsWith('/native-turn')).length, 1);
  const writes = env.posts.filter(p => p.url.endsWith('/queue/q-1/input'));
  assert.equal(writes.length, 2);
  assert.ok(typeof operation === 'string' && operation);
  assert.deepEqual(writes[0].body, { operation_id: operation, expected_revision: 0, action: 'edit', message: 'Edited' });
  assert.deepEqual(writes[0].body, writes[1].body);
  assert.deepEqual(recovery(), []);
  if (failure !== 'HTTP 503') {
    await env.remount('after retry');
    assert.deepEqual(recovery(), []);
    assert.equal(env.posts.length, 3, 'only the original admission and two edit attempts');
  }
});

test('a newer queue receipt cannot publish the pending first input twice', async ctx => {
  const queue: QueueRow[] = [];
  const pending: Array<() => void> = [];
  const env = await mountConversation(ctx, { queue, admit: body => new Promise(resolve => {
    const id = 'new-' + (pending.length + 1);
    queue.push(queueRow(id, String(body.message)));
    pending.push(() => resolve(Response.json({ ok: true, session_id: 'second', turn_id: id,
      client_turn_id: 'managed.input.' + body.operation_id, status: 'queued' })));
  }) });
  const { ui, act, flush } = env;
  for (const value of ['First', 'Second']) {
    act(() => ui.root.findByType('textarea').props.onChange({ target: { value } }));
    await act(async () => { void ui.root.findByType('form').props.onSubmit({ preventDefault() {} }); await flush(); });
  }
  for (const index of [1, 0]) {
    await act(async () => { pending[index](); await flush(); await flush(); });
    await env.expandQueue();
    assert.equal(env.queueRows().length, 2);
    assert.equal(env.queueText().split('First').length, 2);
  }
});
