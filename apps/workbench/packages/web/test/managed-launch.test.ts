import assert from 'node:assert/strict';
import test, { type TestContext } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance } from 'react-test-renderer';
import { OriginalConversations } from '../src/components/OriginalConversations';
import { t } from '../src/i18n';
import { getLoopxHostId, setLoopxHostId } from '../src/loopx/host-url';
import { canLaunchManagedExecutor, registerGoalAgent, selectPreferredManagedExecutor } from '../src/loopx/original-conversations';
import { openOriginalTools } from './popover-test-utils';

const text = (node: ReactTestInstance | string): string =>
  typeof node === 'string' ? node : node.children.map(text).join('');

const pi = { id: 'pi', label: 'Pi', available: false, steering: true, managedUnrestrictedAvailable: true, reason: 'oar_read_only_unavailable' };

test('prefer a sandbox-capable executor unless the user picked another available runtime', () => {
  const missing = { ...pi, id: 'missing', managedUnrestrictedAvailable: false, reason: 'binary_missing' };
  const codex = { ...pi, id: 'codex', available: true, reason: null };
  assert.equal(canLaunchManagedExecutor(missing), false);
  assert.equal(canLaunchManagedExecutor(pi), true);
  assert.equal(canLaunchManagedExecutor(codex), true);
  assert.equal(selectPreferredManagedExecutor([missing]), undefined);
  assert.equal(selectPreferredManagedExecutor([missing, pi]), pi);
  assert.equal(selectPreferredManagedExecutor([pi, codex]), codex);
  assert.equal(selectPreferredManagedExecutor([pi, codex], 'pi'), pi);
  assert.equal(selectPreferredManagedExecutor([missing, pi, codex], 'missing'), undefined);
});

async function launch(ctx: TestContext, { latePause = false, lateChange = false, competing = false, switchHost = false, stale = false, changed = false, unstamped = false, denied = false, reject = false, second = false, once = false, lostReply = false, unreadable = false, wrongReceipt = false, detached = false, conflict = false, resumed = false, historyMessages = null as Array<Record<string, unknown>> | null } = {}) {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: new URL('http://localhost/') });
  Object.assign(globalThis, { React });
  ctx.after(() => {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
  });
  const prefix = '/api/loopx/api/chat/sessions';
  const native = prefix + '/docs/native-turn';
  let receipt: Record<string, unknown> | null = null;
  const lookups: string[] = [];
  const foreign: string[] = [];
  const posts: Array<{ path: string; body: Record<string, unknown> }> = [];
  const session = {
    session_id: 'docs', goal_id: 'site', agent_id: 'pi', managed_agent_id: 'writer', channel_id: 'agent.writer',
    executor_endpoint_id: 'pi', goal_instance_id: null, session_mode: 'managed_runtime', status: 'ready',
    updated_at: unstamped ? undefined : '2026-01-01T00:00:00Z', transcript_revision: 'one',
  };
  const other = { ...session, session_id: 'other' };
  const encoder = new TextEncoder();
  const event = (id: number, type: string, payload: object) =>
    encoder.encode(`id: ${id}\nevent: ${type}\ndata: ${JSON.stringify({ payload })}\n\n`);
  let live: ReadableStreamDefaultController<Uint8Array> | undefined;
  let enabled = false, created = false, completed = false, runs = 0;
  let historyOverride = historyMessages;
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const path = new URL(String(input), location.href).pathname;
    if (path.startsWith('/api/hosts/')) foreign.push(path);
    if (init?.method === 'POST') {
      const body = JSON.parse(String(init.body));
      posts.push({ path, body });
      if (path === prefix) {
        created = true;
        if (conflict) return Response.json({ ok: false, error_code: 'managed_session_conflict',
          error: 'private conflict detail' }, { status: 409 });
        return Response.json({ ok: true, resumed, session }, { status: 201 });
      }
      assert.equal(path, native);
      if ('continue_goal' in body) {
        if (competing) enabled = true;
        if (denied || competing) return Response.json({ ok: false, error_code: 'managed_turn_unavailable',
          error: 'private denial' }, { status: 409 });
        if (reject) {
          reject = false;
          return Response.json({ ok: false, error: 'Continuation unavailable' }, { status: 503 });
        }
        if (wrongReceipt) return Response.json({ ok: true, session_id: 'other', managed_agent_id: 'writer', continue_goal: true });
        enabled = body.continue_goal === true;
        if (switchHost) setLoopxHostId('another');
        if (lostReply) throw new Error('Lost response');
        return Response.json({ ok: true, session_id: session.session_id, managed_agent_id: session.managed_agent_id, continue_goal: enabled, reply_routes: [] });
      }
      if (denied) return Response.json({ ok: false, error_code: 'managed_turn_unavailable',
        error: 'private denial' }, { status: 409 });
      receipt = {
        turn_id: 'run-' + ++runs, session_id: 'docs', status: 'running',
        client_turn_id: 'managed.' + body.operation_id, origin: 'native_loopx', loopx_execution: true,
        loopx_request: { operation: 'native_turn', todo_id: null, actor: {
          goal_id: 'site', goal_instance_id: wrongReceipt ? 'other' : null, agent_id: 'writer', session_id: 'docs',
        } },
      };
      if (switchHost) setLoopxHostId('another');
      if (lostReply) throw new Error('Lost response');
      return Response.json({ ok: true, created: true, session_id: 'docs', turn: receipt }, { status: 202 });
    }
    if (path === native && String(input).includes('operation_id=')) {
      lookups.push(new URL(String(input), location.href).searchParams.get('operation_id')!);
      return Response.json({ ok: true, session_id: 'docs', managed_agent_id: 'writer', registered_agents: ['writer'],
        turn: unreadable ? null : receipt });
    }
    if (path.endsWith('/capabilities')) return Response.json({ ok: true, adapters: [{
      agent_id: 'pi', display_name: 'Pi', available: false, steering: true,
      managed_unrestricted_available: true, unavailable_reason: 'oar_read_only_unavailable',
    }] });
    if (latePause && enabled && path === prefix && String(input).includes('session_id=docs')) enabled = false;
    const current = { ...session, continue_goal: enabled, active_turn_id: completed || !runs ? null : 'run-1', transcript_revision: completed ? 'two' : 'one' };
    if (path === prefix && String(input).includes('session_id=docs')) return Response.json({
      ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'site', managed_agent_id: 'writer', goal_instance_id: null,
      sessions: [{ ...current, updated_at: stale ? 'newer' : current.updated_at,
        agent_model_id: changed || (enabled && lateChange) ? 'other' : undefined, managed_permission: {
        required_mode: 'unrestricted_explicit', adapter_mode: detached ? null : 'unrestricted_explicit',
      } }],
    });
    if (path === prefix) return Response.json({
      ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'site', managed_agent_id: 'writer', goal_instance_id: null,
      sessions: !created ? [] : second ? [current, other] : [current],
    });
    if (path.endsWith('/native-turn') && unreadable) throw new Error('Unavailable');
    if (path.endsWith('/native-turn')) return Response.json({
      ok: true, session_id: path === native ? 'docs' : 'other', available: true, managed_agent_id: 'writer',
      continue_goal: path === native && enabled, reply_routes: [],
    });
    if (path.includes('/turns/') && path.endsWith('/events')) {
      return new Response(new ReadableStream<Uint8Array>({ start(controller) {
        live = controller;
        controller.enqueue(event(1, 'agent.phase', { label: 'Reading pages' }));
        controller.enqueue(event(2, 'answer.delta', { text: 'Reviewing links' }));
      } }), { headers: { 'Content-Type': 'text/event-stream' } });
    }
    if (path === prefix + '/docs' || path === prefix + '/other') return Response.json({
      ok: true, schema_version: 'loopx_chat_store_v1', session: path.endsWith('/other') ? other : current,
      messages: historyOverride ?? (completed ? [{ role: 'agent', text: 'Done', message_id: 'answer', turn_id: 'run-1' }] : []),
    });
    return Response.json({ ok: true, tasks: [], observation: null });
  });
  let ui!: ReturnType<typeof create>;
  const change = async (fn: () => void) => {
    await act(async () => {
      fn();
      await new Promise<void>(resolve => setImmediate(resolve));
    });
    // These controller tests inspect the + menu as their persistent control surface.
    await openOriginalTools(ui, true);
  };
  await change(() => {
    ui = create(React.createElement(OriginalConversations, {
      goalId: 'site', agents: ['writer'], token: 'fixture', directReader: true, active: true,
    }));
  });
  ctx.after(() => act(() => ui.unmount()));
  const item = (name: string) => ui.root.findByProps({ ['data-managed-' + name]: 'true' });
  const click = (name: string) => change(() => item(name).props.onClick());
  const errors = () => ui.root.findAllByProps({ 'data-managed-start-continue-error': 'true' });
  const active = () => item('continue').props['aria-checked'];
  const confirmed = (on: boolean) => {
    assert.equal(active(), on);
    assert.equal(errors().length, 0);
    assert.equal(item('controls').findAllByProps({ role: 'alert' }).length, 0);
  };
  const refused = () => {
    assert.equal(active(), false);
    assert.equal(item('start-continue-error').props.role, 'alert');
    assert.equal(text(item('start-continue-error')), t('loopx.original.launchChanged'));
  };
  const complete = (readback = false) => change(() => {
    completed = true;
    enabled = readback;
    live!.enqueue(event(3, 'turn.completed', { response: { message: 'Done' } }));
    live!.close();
  });
  assert.equal(item('start-continue').props['aria-checked'], true);
  if (once) await click('start-continue');
  assert.equal(item('start').props.disabled, false);
  await click('start');
  const turn = (n: number) => ui.root.findByProps({ 'data-live-turn': 'run-' + n });
  return { ui, prefix, native, posts, lookups, foreign, change, turn, errors, confirmed, refused, complete, click };
}

test('one click arms a managed Pi without racing Core with an extra manual turn', async ctx => {
  const h = await launch(ctx);
  assert.deepEqual(h.posts.map(p => p.path), [h.prefix, h.native]);
  assert.deepEqual(h.posts[0].body, { goal_id: 'site', managed_agent_id: 'writer', agent_id: 'pi',
    mode: 'new', if_no_managed_session: { goal_instance_id: null, subscription_slot: null } });
  assert.deepEqual(h.posts[1].body, { agent_id: 'writer', continue_goal: true, if_session_updated_at: '2026-01-01T00:00:00Z' });
  assert.equal('operation_id' in h.posts[1].body, false);
  h.confirmed(true);
});

test('managed technical details mount OAR and tasks only after the drawer opens', async ctx => {
  const h = await launch(ctx);
  const selection = h.ui.root.findByProps({ className: 'original-selection' });
  const fold = selection.findByProps({ className: 'original-tech-fold' });
  assert.equal(fold.props.open, undefined);
  assert.equal(selection.findAllByType('details').length, 1, 'the collapsed drawer is the only details element in the selection');
  assert.equal(h.ui.root.findAllByProps({ className: 'oar-session-status' }).length, 0);
  assert.equal(h.ui.root.findAllByProps({ className: 'original-task' }).length, 0);
  await h.change(() => fold.props.onToggle({ currentTarget: { open: true } }));
  assert.equal(h.ui.root.findAllByProps({ className: 'oar-session-status' }).length, 1);
  assert.equal(h.ui.root.findAllByProps({ className: 'original-task' }).length, 1);
});

test('the latest failed managed turn gets a structured retry card while an older error stays collapsed', async ctx => {
  const h = await launch(ctx, { historyMessages: [
    { role: 'error', text: 'Earlier failure', message_id: 'error-old', turn_id: 'old-turn' },
    { role: 'user', text: 'Retry the review', origin: 'native_loopx', message_id: 'prompt-new', turn_id: 'new-turn' },
    { role: 'error', text: 'Latest failure', message_id: 'error-new', turn_id: 'new-turn' },
  ] });
  const cards = h.ui.root.findAllByProps({ className: 'original-fail-card' });
  assert.equal(cards.length, 1);
  assert.match(text(cards[0]!), /Latest failure/);
  assert.equal(h.ui.root.findAllByProps({ className: 'original-prior-error' }).length, 1);
  const retry = cards[0]!.findAllByType('button').find(button => button.children.includes(t('common.retry')));
  assert.ok(retry);
  await h.change(() => retry!.props.onClick());
  const nativePosts = h.posts.filter(post => post.path === h.native);
  assert.equal(nativePosts.length, 2,
    'retry asks Core for one new turn after the original continuation request');
  assert.equal('message' in nativePosts[1]!.body, false,
    'automated managed turn retry continues using advance without a human message payload');
});

for (const unreadable of [false, true]) test(
  'a lost continuation reply cannot trigger a second manual start, unreadable=' + unreadable, async ctx => {
    const h = await launch(ctx, { lostReply: true, unreadable });
    assert.deepEqual(h.posts.map(p => p.path), [h.prefix, h.native]);
    assert.equal(h.posts[1].body.continue_goal, true);
    if (!unreadable) h.confirmed(true);
  },
);

test('turning off continuation starts exactly one turn without arming the loop', async ctx => {
  const h = await launch(ctx, { once: true });
  assert.deepEqual(h.posts.map(p => p.path), [h.prefix, h.native]);
  assert.equal(typeof h.posts[1].body.operation_id, 'string');
  assert.equal(h.posts[1].body.if_session_updated_at, '2026-01-01T00:00:00Z');
  h.confirmed(false);
});

test('a manual turn does not repair a rejected continuation request', async ctx => {
  const h = await launch(ctx, { reject: true });
  assert.equal(h.posts.length, 2);
  await h.click('advance');
  assert.equal('if_session_updated_at' in h.posts[2].body, false);
  assert.match(text(h.turn(1)), /Reading pages/);
  assert.match(text(h.turn(1)), /Reviewing links/);
  assert.ok(h.ui.root.findByProps({ 'data-original-composer-mode': 'queue' }));
  assert.equal(h.ui.root.findAllByProps({ className: 'split-send-toggle' }).length, 0,
    'an executor list cannot enable steering without a session capability');
  assert.ok(h.ui.root.findByProps({ className: 'ghost original-managed-stop' }));
  assert.equal(h.ui.root.findAllByProps({ 'data-original-composer-steer': 'true' }).length, 0);
  h.refused();
  await h.complete();
  assert.equal(h.ui.root.findAllByProps({ 'data-live-turn': 'run-1' }).length, 0);
  h.refused();
  await h.click('advance');
  assert.ok(h.turn(2));
  h.refused();
  assert.equal(h.posts.filter(p => 'continue_goal' in p.body).length, 1);
  // Core rejects new enrollment while the second manual turn is running.
  assert.equal(h.ui.root.findByProps({ 'data-managed-continue': 'true' }).props.disabled, true);
  await h.click('continue');
  assert.equal(h.posts.length, 4);
  h.refused();
  await h.complete();
  h.refused();
  assert.equal(h.ui.root.findByProps({ 'data-managed-continue': 'true' }).props.disabled, false);
  await h.click('continue');
  h.confirmed(true);
  assert.equal(h.posts.length, 5);
});

test('a failed continuation belongs to the selected session alone', async ctx => {
  const h = await launch(ctx, { reject: true, second: true });
  assert.equal(h.posts.length, 2);
  await h.click('advance');
  assert.ok(h.turn(1));
  h.refused();
  await h.change(() => h.ui.root.findByProps({ className: 'original-session-nav' }).findByType('button').props.onClick());
  assert.equal(h.errors().length, 0);
  const rows = h.ui.root.findAllByProps({ className: 'goal-files-row' });
  assert.equal(rows.length, 2);
  await h.change(() => rows[1].props.onClick());
  h.confirmed(false);
});

test('positive control readback clears a continuation error without another write', async ctx => {
  const h = await launch(ctx, { reject: true });
  assert.equal(h.posts.length, 2);
  await h.click('advance');
  assert.ok(h.turn(1));
  h.refused();
  await h.complete(true);
  h.confirmed(true);
  assert.equal(h.posts.length, 3);
});

const registered = {
  ok: true, schema_version: 'loopx_chat_goal_agent_register_v1', goal_id: 'site',
  agent_id: 'writer', registered_agents: ['writer'], changed: true, written: true,
};
const agentsPath = '/api/loopx/api/chat/goals/agents';
const sessionsPath = '/api/loopx/api/chat/sessions';

async function submitRegistration(ctx: TestContext, reply: () => Response, stage: 'register' | 'launch' | 'existing' | 'register only' = 'register') {
  const restore = Object.getOwnPropertyDescriptor(globalThis, 'location');
  const host = getLoopxHostId();
  Object.defineProperty(globalThis, 'location', { configurable: true, value: new URL('http://localhost/') });
  Object.assign(globalThis, { React });
  ctx.after(() => {
    setLoopxHostId(host);
    if (restore) Object.defineProperty(globalThis, 'location', restore);
    else Reflect.deleteProperty(globalThis, 'location');
  });

  const writes: string[] = [];
  let refreshes = 0;
  let directoryStatus = 200;
  let finish!: () => void;
  const waiting = new Promise<void>(resolve => { finish = resolve; });
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = new URL(String(input), location.href);
    const path = url.pathname;
    if (init?.method === 'POST') {
      writes.push(path);
      if (path === agentsPath) {
        // A server can commit and deliver a late receipt even after client abort.
        if (stage === 'register') await waiting;
        return reply();
      }
      if (path === sessionsPath && stage !== 'register') {
        await waiting;
        return Response.json({ ok: true, session: {
          goal_id: 'site', managed_agent_id: 'writer', session_id: 'docs', goal_instance_id: null,
          channel_id: 'agent.writer', session_mode: 'managed_runtime', status: 'active', agent_id: 'codex',
        } });
      }
      return Response.json({ ok: false }, { status: 403 });
    }
    if (path.endsWith('/capabilities')) return Response.json({
      ok: true, adapters: [{ agent_id: 'codex', display_name: 'Codex', available: true, steering: true }],
    });
    if (directoryStatus !== 200) return Response.json({ ok: false }, { status: directoryStatus });
    return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1', goal_id: 'site',
      managed_agent_id: url.searchParams.get('managed_agent_id'), goal_instance_id: null, sessions: [] });
  });

  const props = { goalId: 'site', agents: stage === 'existing' ? ['writer'] : [], token: 'test', directReader: true,
    onAgentsChanged: () => { refreshes++; } };
  const render = (patch: Partial<React.ComponentProps<typeof OriginalConversations>> = {}) =>
    React.createElement(OriginalConversations, { ...props, ...patch });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(render()); });
  ctx.after(async () => { await act(async () => ui.unmount()); });
  const find = (key: string) => ui.root.findByProps({ ['data-register-agent-' + key]: 'true' });
  const submit = () => act(async () => { find('form').props.onSubmit({ preventDefault() {} }); });
  if (stage === 'existing') {
    await act(async () => { ui.root.findByProps({ 'data-managed-start': 'true' }).props.onClick(); });
  } else {
    await act(async () => find('open').props.onClick());
    await act(async () => find('input').props.onChange({ target: { value: 'Writer' } }));
    assert.ok(ui.root.findByProps({ 'data-register-agent-submit': 'launch' }));
    if (stage === 'register only') {
      await act(async () => { ui.root.findByProps({ 'data-register-agent-submit': 'register' }).props.onClick(); });
    } else await submit();
  }
  return { ui, find, submit, writes, directory: (status: number) => { directoryStatus = status; }, refreshes: () => refreshes, finish: () => act(async () => finish()),
    update: (patch?: Parameters<typeof render>[0]) => act(async () => ui.update(render(patch))) };
}

const created = (patch: object = {}) => () => Response.json({ ...registered, ...patch }, { status: 201 });
const uncertain: Record<string, () => Response> = {
  'wrong goal': created({ goal_id: 'other' }),
  'wrong member': created({ agent_id: 'other', registered_agents: ['other'] }),
  'missing member': created({ registered_agents: [] }),
  'invalid roster': created({ registered_agents: ['writer', null] }),
  'duplicate roster entry': created({ registered_agents: ['writer', 'writer'] }),
  'accepted but not committed': () => Response.json(registered, { status: 202 }),
  unchanged: created({ changed: false }),
  unwritten: created({ written: false }),
  disconnect: () => { throw new TypeError('Connection closed'); },
  'invalid JSON': () => new Response('{', { status: 201 }),
  timeout: () => new Response(null, { status: 408 }),
  unavailable: () => new Response(null, { status: 503 }),
  conflict: () => Response.json({ ok: false, error_kind: 'agent_identity_already_registered' }, { status: 409 }),
};

for (const [outcome, reply] of Object.entries(uncertain)) {
  test('read members without replaying registration or launch: ' + outcome, async ctx => {
    const h = await submitRegistration(ctx, reply);
    await h.finish();
    assert.equal(h.refreshes(), 1);
    assert.ok(h.find('form').findByProps({ role: 'alert' }));
    assert.equal(h.ui.root.findAllByProps({ className: 'managed-goal-agent' }).length, 0);
    await h.submit(); // Enter while the list is still being refreshed must not write again.
    await act(async () => h.find('refresh').props.onClick());
    assert.equal(h.refreshes(), 2);
    await h.update({ agents: ['other'] });
    assert.equal(h.ui.root.findAllByProps({ 'data-register-agent-view': 'true' }).length, 0);
    assert.equal(text(h.ui.root.findByProps({ className: 'managed-goal-agent' })), 'other');
    await h.update({ agents: ['other', 'writer'] });
    assert.equal(text(h.ui.root.findByProps({ role: 'status' })), t('loopx.original.registerAgentFound', 'writer', true));
    await act(async () => h.find('view').props.onClick());
    assert.equal(text(h.ui.root.findByProps({ 'aria-pressed': true })), 'writer');
    assert.equal(h.ui.root.findAllByProps({ 'data-register-agent-form': 'true' }).length, 0);
    assert.deepEqual(h.writes, [agentsPath]);
  });
}

test('a poll before a lost reply cannot unlock the draft before its own roster check', async ctx => {
  const h = await submitRegistration(ctx, uncertain.disconnect);
  await h.update({ agents: [] }); // A newer poll still predates the recovery request.
  await h.finish();
  const submit = () => h.ui.root.findByProps({ 'data-register-agent-submit': 'launch' });
  assert.equal(submit().props.disabled, true);
  await act(async () => h.find('input').props.onChange({ target: { value: 'different' } }));
  assert.equal(submit().props.disabled, false, 'a different member is independent');
  await act(async () => h.find('cancel').props.onClick());
  await act(async () => h.find('open').props.onClick());
  await act(async () => h.find('input').props.onChange({ target: { value: ' writer ' } }));
  await h.submit();
  assert.deepEqual(h.writes, [agentsPath]);
  await h.update({ agents: ['editor'] });
  assert.equal(submit().props.disabled, false, 'a new check confirmed the member is absent');
  await act(async () => h.find('refresh').props.onClick());
  await h.submit();
  assert.deepEqual(h.writes, [agentsPath]);
  await h.update({ agents: ['editor', 'writer'] });
  assert.ok(h.find('view'));
  assert.equal(h.refreshes(), 2);
});

test('a poll that already contains the member allows inspection without another write', async ctx => {
  const h = await submitRegistration(ctx, uncertain.disconnect);
  await h.update({ agents: ['editor', 'writer'] });
  await h.finish();
  await act(async () => h.find('view').props.onClick());
  assert.equal(text(h.ui.root.findByProps({ 'aria-pressed': true })), 'writer');
  assert.deepEqual(h.writes, [agentsPath]);
});

test('register only reconciles the actual member without offering a failed launch', async ctx => {
  const h = await submitRegistration(ctx, () => new Response(null, { status: 503 }), 'register only');
  await h.finish();
  await h.update({ agents: ['writer'] });
  assert.equal(text(h.ui.root.findByProps({ role: 'status' })), t('loopx.original.registerAgentFound', 'writer', false));
  await act(async () => h.find('view').props.onClick());
  assert.deepEqual(h.writes, [agentsPath]);
});

for (const stage of ['register', 'launch', 'existing'] as const) {
  for (const [reason, patch] of Object.entries({
    stopped: { goalStopped: true }, 'lost permission': { directReader: false }, 'missing roster': { agents: undefined },
    'changed account': { token: 'replacement' },
  })) {
    test('ignore late ' + stage + ' receipt after ' + reason + ' even if restored', async ctx => {
      const h = await submitRegistration(ctx, created(), stage);
      const expected = stage === 'register' ? [agentsPath] : stage === 'launch' ? [agentsPath, sessionsPath] : [sessionsPath];
      assert.deepEqual(h.writes, expected);
      await h.update(patch);
      if (reason !== 'changed account') assert.equal(h.ui.root.findAllByProps({ 'data-managed-start': 'true' }).length, 0);
      assert.equal(h.ui.root.findAllByProps({ 'data-register-agent-form': 'true' }).length, 0);
      await h.update();
      await h.finish();
      assert.deepEqual(h.writes, expected);
      assert.equal(h.refreshes(), 0);
      if (stage === 'existing') assert.equal(h.ui.root.findByProps({ 'data-managed-start': 'true' }).props.disabled, false);
    });
  }

  test('do not send follow-up writes to the newly selected host during ' + stage, async ctx => {
    const h = await submitRegistration(ctx, created(), stage);
    const before = h.writes.slice();
    setLoopxHostId('other');
    await h.finish();
    assert.deepEqual(h.writes, before);
    assert.equal(h.refreshes(), 0);
  });
}

test('a stopped Goal with a refused directory reads again on resume without replaying the launch', async ctx => {
  const h = await submitRegistration(ctx, created(), 'existing');
  h.directory(409);
  await h.update({ goalStopped: true });
  await h.finish();
  assert.equal(text(h.ui.root.findByProps({ role: 'status' })), t('loopx.original.stoppedDirectory'));
  assert.equal(h.ui.root.findAllByProps({ role: 'alert' }).length, 0);
  h.directory(200);
  await h.update();
  assert.ok(h.ui.root.findByProps({ 'data-managed-start': 'true' }));
  assert.deepEqual(h.writes, [sessionsPath]);
});

test('a stopped Goal with a network error and an active Goal with a 409 both retain explicit retry', async ctx => {
  const h = await submitRegistration(ctx, created(), 'existing');
  h.directory(503);
  await h.update({ goalStopped: true });
  await h.finish();
  assert.ok(text(h.ui.root.findByProps({ role: 'alert' })).includes(t('common.retry')));
  h.directory(409);
  await h.update();
  assert.ok(text(h.ui.root.findByProps({ role: 'alert' })).includes(t('common.retry')));
  assert.deepEqual(h.writes, [sessionsPath]);
});

test('a stopped registration refreshes Goal state without selecting an existing member', async ctx => {
  const h = await submitRegistration(ctx, () => Response.json({ ok: false, error_kind: 'goal_stopped' }, { status: 409 }));
  await h.finish();
  assert.equal(h.refreshes(), 1);
  await h.update({ agents: ['writer'], goalStopped: true });
  assert.equal(h.ui.root.findAllByProps({ 'data-register-agent-view': 'true' }).length, 0);
  assert.equal(h.ui.root.findAllByProps({ 'data-managed-start': 'true' }).length, 0);
  assert.deepEqual(h.writes, [agentsPath]);
});

test('allow an idempotent receipt only when explicitly requesting an existing member', async ctx => {
  ctx.mock.method(globalThis, 'fetch', async () => Response.json({ ...registered, changed: false, written: false }));
  const input = { goalId: 'site', agentId: 'Writer', signal: new AbortController().signal };
  await assert.rejects(registerGoalAgent(input), /Unverified/);
  const result = await registerGoalAgent({ ...input, requireNew: false });
  assert.deepEqual([result.agentId, result.changed, result.written], ['writer', false, false]);
});

test('a mismatched acknowledgement never starts a fallback turn or confirms another session', async ctx => {
  const h = await launch(ctx, { wrongReceipt: true });
  assert.deepEqual(h.posts.map(post => post.path), [h.prefix, h.native]);
  assert.equal(h.errors().length, 1);
  assert.equal(h.ui.root.findByProps({ 'data-managed-continue': 'true' }).props['aria-checked'], false);
});

for (const detached of [false, true]) test(
  'selected session discloses unrestricted execution separately from adapter confirmation, detached=' + detached, async ctx => {
    const h = await launch(ctx, { detached, second: true });
    const notice = h.ui.root.findByProps({ 'data-managed-permission': 'true' });
    assert.equal(text(notice), t(detached ? 'loopx.original.resumeNoSandbox' : 'loopx.original.noSandbox'));
    // The permission stays a status/disclosure contract, but sits inline in the managed header
    // instead of dangling beneath it or moving into the collapsed technical drawer.
    assert.equal(notice.parent?.props.className, 'original-managed-title');
    assert.equal(notice.props.role, 'status');
    assert.equal(h.ui.root.findAllByProps({ 'data-managed-permission': 'true' }).length, 1);
    assert.equal(notice.parent?.props.className, 'original-managed-title');
    assert.equal(h.ui.root.findByProps({ className: 'original-permission-line' })
      .findAllByProps({ 'data-managed-permission': 'true' }).length, 1);
    assert.equal(h.ui.root.findByProps({ className: 'original-selection' }).findAllByProps({ 'data-managed-permission': 'true' }).length, 0);
    await h.change(() => h.ui.root.findByProps({ className: 'original-session-nav' }).findByType('button').props.onClick());
    const rows = h.ui.root.findAllByProps({ className: 'goal-files-row' });
    await h.change(() => rows[1].props.onClick());
    assert.equal(h.ui.root.findAllByProps({ 'data-managed-permission': 'true' }).length, 0);
  },
);

for (const once of [true, false]) {
  test('a competing managed session is listed without taking it over, once=' + once, async ctx => {
    const h = await launch(ctx, { conflict: true, once });
    assert.deepEqual(h.posts.map(p => p.path), [h.prefix]);
    assert.equal(h.ui.root.findAllByProps({ 'data-managed-start': 'true' }).length, 0);
    assert.equal(h.ui.root.findAllByProps({ 'data-managed-controls': 'true' }).length, 0);
    assert.match(text(h.ui.root.findByProps({ className: 'goal-files-row' })), /docs/);
    const warning = text(h.ui.root.findByProps({ role: 'alert' }));
    assert.ok(warning && !warning.includes('private conflict detail'));
  });
}

test('a resumed receipt for the same executor cannot arm another session', async ctx => {
  const h = await launch(ctx, { resumed: true });
  assert.deepEqual(h.posts.map(p => p.path), [h.prefix]);
  assert.ok(h.ui.root.findByProps({ role: 'alert' }));
});

for (const once of [true, false]) {
  for (const reason of ['stale', 'changed', 'unstamped', 'detached']) {
    test('no wake on unverified first read: ' + reason + ', once=' + once, async ctx => {
      const h = await launch(ctx, { once, [reason]: true });
      assert.deepEqual(h.posts.map(p => p.path), [h.prefix]);
      assert.ok(h.ui.root.findAllByProps({ role: 'alert' }).length);
    });
  }
}

test('a concurrent pause after readback never falls through to a manual turn', async ctx => {
  const h = await launch(ctx, { denied: true });
  assert.deepEqual(h.posts.map(p => p.path), [h.prefix, h.native]);
  assert.equal(h.errors().length, 1);
  assert.ok(!text(h.errors()[0]).includes('private denial'));
});

for (const lostReply of [false, true]) {
  test('a changed host gets no session or retry reads after wake, lost=' + lostReply, async ctx => {
    ctx.after(() => setLoopxHostId(null));
    const h = await launch(ctx, { switchHost: true, lostReply });
    assert.equal(h.posts.length, 2);
    assert.deepEqual(h.foreign, []);
  });
}

test('a lost manual start reply is recovered by operation without a second submission', async ctx => {
  const h = await launch(ctx, { once: true, lostReply: true });
  assert.deepEqual(h.lookups, [h.posts[1].body.operation_id]);
  assert.equal(h.posts.length, 2);
  h.confirmed(false);
  assert.ok(h.turn(1));
});

for (const options of [{ denied: true }, { wrongReceipt: true }, { lostReply: true, wrongReceipt: true },
  { lostReply: true, unreadable: true }]) {
  test('unverified manual start stays unconfirmed ' + JSON.stringify(options), async ctx => {
    const h = await launch(ctx, { once: true, ...options });
    assert.deepEqual(h.posts.map(p => p.path), [h.prefix, h.native]);
    assert.equal(h.lookups.length, options.lostReply ? 1 : 0);
    const alerts = h.ui.root.findAllByProps({ role: 'alert' }).map(text);
    assert.equal(alerts.filter(message => message === t('loopx.original.launchChanged')).length, 1);
    assert.ok(!alerts.some(message => message.includes('private denial')));
  });
}

test('a lost manual reply is never looked up on a different host', async ctx => {
  ctx.after(() => setLoopxHostId(null));
  const h = await launch(ctx, { once: true, lostReply: true, switchHost: true });
  assert.equal(h.posts.length, 2);
  assert.deepEqual(h.foreign, []);
  assert.deepEqual(h.lookups, []);
});

for (const options of [{ latePause: true }, { lateChange: true }, { competing: true },
  { lostReply: true, lateChange: true }, { lostReply: true, latePause: true }]) {
  test('the latest receiver must confirm the first wake ' + JSON.stringify(options), async ctx => {
    const h = await launch(ctx, options);
    assert.deepEqual(h.posts.map(post => post.path), [h.prefix, h.native]);
    assert.equal(h.errors().length, 1);
    assert.equal(text(h.errors()[0]), t('loopx.original.launchChanged'));
    assert.equal(h.ui.root.findByProps({ 'data-managed-continue': 'true' }).props['aria-checked'], !options.latePause);
  });
}
