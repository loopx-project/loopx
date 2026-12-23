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
  if (Array.isArray(node)) return node.map(textOf).join('');
  if (!node || typeof node !== 'object') return '';
  const children = (node as { children?: unknown[] }).children;
  return Array.isArray(children) ? children.map(textOf).join('') : '';
}

async function mountConversation(ctx: import('node:test').TestContext, options: {
  executor?: string;
  messages?: Record<string, unknown>[];
  queue?: QueueRow[];
  steering?: boolean;
  queueInputGate?: Promise<Response>;
  directMessageId?: string;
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
      if (url.endsWith('/steer') && url.includes('/queue/')) {
        return Response.json({ ok: true, session_id: 'second', queued_turn_id: 'q-1',
          turn_id: body.target_turn_id, client_ingress_id: body.client_ingress_id,
          status: 'delivered' });
      }
      if (url.includes('/queue/') && url.endsWith('/input')) {
        if (options.queueInputGate) return options.queueInputGate;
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

test('an explicit steering:false agy-cli session stays strict FIFO', async ctx => {
  const env = await mountConversation(ctx, { executor: 'agy-cli', steering: false });
  // The fallback already enables agy-cli; wait for the resolved explicit false
  // capability to refine the verdict back to strict queue-only.
  for (let i = 0; i < 8; i += 1) {
    await env.act(async () => { await env.flush(); });
    if (env.ui.root.findAllByProps({ 'data-queue-strict-fifo': 'true' }).length) break;
  }
  assert.equal(env.ui.root.findAllByProps({ 'data-queue-now': 'true' }).length, 0);
  assert.ok(env.ui.root.findByProps({ 'data-queue-strict-fifo': 'true' }));
  const textarea = env.ui.root.findByType('textarea');
  await env.act(async () => {
    textarea.props.onChange({ target: { value: 'Strict capability follow-up' } });
  });
  assert.equal(env.ui.root.findAllByProps({ 'data-testid': 'split-send-toggle' }).length, 0);
  assert.equal(env.ui.root.findByProps({ 'data-split-send': 'true' }).props['data-send-mode'], 'queue');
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

test('live SSE turn.steered interleaves pre-steer, steered user bubble, post-steer steps and answer in chronological order (both modes, multi-steer, mid-turn reload)', async ctx => {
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

  const encoder = new TextEncoder();
  const sseFrame = (id: string, kind: string, payload: Record<string, unknown>) =>
    encoder.encode(`id: ${id}\nevent: ${kind}\ndata: ${JSON.stringify({ kind, payload })}\n\n`);

  for (const mode of ['directReader', 'chronological'] as const) {
    const session = { ...makeSession('codex'), steering: true };
    // Simulate mid-turn reload: steer-1 is already persisted in history (without client_ingress_id),
    // while steer-2 carries inline message text over SSE.
    const messages = [
      { message_id: 'msg-active', role: 'user', text: 'Initial prompt', turn_id: activeTurnId, created_at: '2026-12-20T08:58:00Z' },
      { message_id: 'steer-1', role: 'user', text: 'First persisted steer', turn_id: activeTurnId, created_at: '2026-12-20T08:59:00Z' },
    ];
    const streamControllers: ReadableStreamDefaultController<Uint8Array>[] = [];
    ctx.mock.method(globalThis, 'fetch', async (input: string | URL) => {
      const url = String(input);
      if (url.includes(`/turns/${activeTurnId}/events`)) {
        return new Response(new ReadableStream<Uint8Array>({
          start(controller) {
            streamControllers.push(controller);
            controller.enqueue(sseFrame('1', 'agent.phase', {
              label: 'Pre step',
              step: { id: 'pre-1', kind: 'command', state: 'completed', title: 'PRE_STEP_MARKER' },
            }));
            controller.enqueue(sseFrame('2', 'answer.delta', { text: 'PRE_ANSWER_MARKER' }));
            controller.enqueue(sseFrame('3', 'turn.steered', { client_ingress_id: 'ing-1', message_id: 'steer-1' }));
            controller.enqueue(sseFrame('4', 'agent.phase', {
              label: 'Mid step',
              step: { id: 'mid-1', kind: 'command', state: 'completed', title: 'MID_STEP_MARKER' },
            }));
            controller.enqueue(sseFrame('5', 'answer.delta', { text: 'MID_ANSWER_MARKER' }));
            controller.enqueue(sseFrame('6', 'turn.steered', { client_ingress_id: 'ing-2', message: 'Second inline steer' }));
            controller.enqueue(sseFrame('7', 'agent.phase', {
              label: 'Post step',
              step: { id: 'post-1', kind: 'command', state: 'running', title: 'POST_STEP_MARKER' },
            }));
            controller.enqueue(sseFrame('8', 'answer.delta', { text: 'POST_ANSWER_MARKER' }));
          },
        }), { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
      }
      if (url === queuePath) return Response.json({ ok: true, session_id: 'second', active_turn_id: activeTurnId, turns: [] });
      if (url.includes('/native-turn?')) return Response.json({ ok: true, session_id: 'second', managed_agent_id: 'writer', available: true, continue_goal: false, reply_routes: [] });
      if (url.includes('/api/chat/sessions?')) return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'goal', managed_agent_id: 'writer', goal_instance_id: 'lifetime', sessions: [session] });
      if (url.includes('/api/chat/sessions/second')) return Response.json({ ok: true, schema_version: 'loopx_chat_store_v1', session, messages, message_page: { total: messages.length, offset: 0, order: 'tail', prev_cursor: null, next_cursor: null } });
      return Response.json({ ok: true });
    });

    let ui!: ReturnType<typeof create>;
    const original = mode === 'chronological'
      ? { goalId: 'goal', agentId: 'writer', instance: 'lifetime', sessionId: 'second', updatedAt: null }
      : undefined;
    await act(async () => {
      ui = create(React.createElement(OriginalConversations, {
        goalId: 'goal', agents: ['writer'], token: 'tok', directReader: true, active: true, original,
      }));
    });
    const flush = () => new Promise<void>(resolve => setTimeout(resolve, 0));
    for (let i = 0; i < 10; i += 1) {
      await act(async () => { await flush(); });
      if (textOf(ui.toJSON()).includes('POST_ANSWER_MARKER')) break;
    }
    try {
      const rendered = textOf(ui.toJSON());
      // Exact persisted text hydrated for steer-1 and rendered exactly ONCE (never duplicated in <ol>).
      assert.equal(rendered.split('First persisted steer').length - 1, 1, `${mode}: steer-1 appears once`);
      assert.equal(rendered.split('Second inline steer').length - 1, 1, `${mode}: steer-2 appears once`);
      // Chronological order strictly preserved inside live turn segments.
      const order = [
        rendered.indexOf('PRE_ANSWER_MARKER'),
        rendered.indexOf('First persisted steer'),
        rendered.indexOf('MID_ANSWER_MARKER'),
        rendered.indexOf('Second inline steer'),
        rendered.indexOf('POST_ANSWER_MARKER'),
      ];
      assert.ok(order.every(index => index >= 0), `${mode}: all markers present: ${JSON.stringify(order)}`);
      for (let i = 1; i < order.length; i += 1) {
        assert.ok(order[i - 1]! < order[i]!, `${mode}: out-of-order markers ${JSON.stringify(order)}`);
      }
      // Steered bubbles are never nested inside .original-live-surface.
      for (const surface of ui.root.findAllByProps({ className: 'original-live-surface' })) {
        assert.equal(surface.findAllByProps({ 'data-original-steered': 'true' }).length, 0,
          `${mode}: steered bubble must sit outside .original-live-surface`);
      }
      assert.equal(ui.root.findAllByProps({ 'data-original-steered': 'true' }).length, 2, `${mode}: two live steered bubbles`);
      // Persisted steer-1 is removed from <ol> while owned by liveTurn.segments.
      assert.equal(ui.root.findAllByProps({ 'data-original-steered-message': 'true' }).length, 0, `${mode}: no duplicate history steer while live`);
    } finally {
      for (const controller of streamControllers) { try { controller.close(); } catch { /* already closed */ } }
      await act(async () => ui.unmount());
    }
  }
});
