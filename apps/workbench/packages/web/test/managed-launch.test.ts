import assert from 'node:assert/strict';
import test, { type TestContext } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance } from 'react-test-renderer';
import { OriginalConversations } from '../src/components/OriginalConversations';
import { canLaunchManagedExecutor, selectPreferredManagedExecutor } from '../src/loopx/original-conversations';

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
  assert.equal(selectPreferredManagedExecutor([missing, pi, codex], 'missing'), codex);
});

async function launch(ctx: TestContext, { reject = false, second = false, once = false, lostReply = false, unreadable = false } = {}) {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: new URL('http://localhost/') });
  Object.assign(globalThis, { React });
  ctx.after(() => {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
  });
  const prefix = '/api/loopx/api/chat/sessions';
  const native = prefix + '/docs/native-turn';
  const posts: Array<{ path: string; body: Record<string, unknown> }> = [];
  const session = {
    session_id: 'docs', goal_id: 'site', agent_id: 'pi', managed_agent_id: 'writer', channel_id: 'agent.writer',
    executor_endpoint_id: 'pi', goal_instance_id: null, session_mode: 'managed_runtime', status: 'active',
    updated_at: '2026-01-01T00:00:00Z', transcript_revision: 'one',
  };
  const other = { ...session, session_id: 'other' };
  const encoder = new TextEncoder();
  const event = (id: number, type: string, payload: object) =>
    encoder.encode(`id: ${id}\nevent: ${type}\ndata: ${JSON.stringify({ payload })}\n\n`);
  let live: ReadableStreamDefaultController<Uint8Array> | undefined;
  let enabled = false, created = false, completed = false, runs = 0;
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const path = new URL(String(input), location.href).pathname;
    if (init?.method === 'POST') {
      const body = JSON.parse(String(init.body));
      posts.push({ path, body });
      if (path === prefix) {
        created = true;
        return Response.json({ ok: true, session }, { status: 201 });
      }
      assert.equal(path, native);
      if ('continue_goal' in body) {
        if (reject) {
          reject = false;
          return Response.json({ ok: false, error: 'Continuation unavailable' }, { status: 503 });
        }
        enabled = body.continue_goal === true;
        if (lostReply) throw new Error('Lost response');
        return Response.json({ ok: true, continue_goal: enabled, reply_routes: [] });
      }
      return Response.json({ ok: true, created: true, session_id: 'docs',
        turn: { turn_id: 'run-' + ++runs, session_id: 'docs', status: 'running' } }, { status: 202 });
    }
    if (path.endsWith('/capabilities')) return Response.json({ ok: true, adapters: [{
      agent_id: 'pi', display_name: 'Pi', available: false, steering: true,
      managed_unrestricted_available: true, unavailable_reason: 'oar_read_only_unavailable',
    }] });
    const current = { ...session, active_turn_id: completed ? null : 'run-1', transcript_revision: completed ? 'two' : 'one' };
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
      messages: completed ? [{ role: 'agent', text: 'Done', message_id: 'answer', turn_id: 'run-1' }] : [],
    });
    return Response.json({ ok: true, tasks: [], observation: null });
  });
  let ui!: ReturnType<typeof create>;
  const change = (fn: () => void) => act(async () => {
    fn();
    await new Promise<void>(resolve => setImmediate(resolve));
  });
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
    assert.match(text(item('start-continue-error')), /Continuation unavailable/);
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
  return { ui, prefix, native, posts, change, turn, errors, confirmed, refused, complete, click };
}

test('one click arms a managed Pi without racing Core with an extra manual turn', async ctx => {
  const h = await launch(ctx);
  assert.deepEqual(h.posts.map(p => p.path), [h.prefix, h.native]);
  assert.equal(h.posts[0].body.agent_id, 'pi');
  assert.deepEqual(h.posts[1].body, { agent_id: 'writer', continue_goal: true });
  assert.equal('operation_id' in h.posts[1].body, false);
  h.confirmed(true);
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
  h.confirmed(false);
});

test('a manual turn does not repair a rejected continuation request', async ctx => {
  const h = await launch(ctx, { reject: true });
  assert.match(text(h.turn(1)), /Reading pages/);
  assert.match(text(h.turn(1)), /Reviewing links/);
  assert.ok(h.ui.root.findByProps({ 'data-original-composer-mode': 'steer' }));
  h.refused();
  await h.complete();
  assert.equal(h.ui.root.findAllByProps({ 'data-live-turn': 'run-1' }).length, 0);
  h.refused();
  await h.click('advance');
  assert.ok(h.turn(2));
  h.refused();
  assert.equal(h.posts.filter(p => 'continue_goal' in p.body).length, 1);
  await h.click('continue');
  h.confirmed(true);
  assert.equal(h.posts.length, 5);
});

test('a failed continuation belongs to the selected session alone', async ctx => {
  const h = await launch(ctx, { reject: true, second: true });
  assert.ok(h.turn(1));
  h.refused();
  await h.change(() => h.ui.root.findByProps({ className: 'original-selection' }).findByType('button').props.onClick());
  assert.equal(h.errors().length, 0);
  const rows = h.ui.root.findAllByProps({ className: 'goal-files-row' });
  assert.equal(rows.length, 2);
  await h.change(() => rows[1].props.onClick());
  h.confirmed(false);
});

test('positive control readback clears a continuation error without another write', async ctx => {
  const h = await launch(ctx, { reject: true });
  assert.ok(h.turn(1));
  h.refused();
  await h.complete(true);
  h.confirmed(true);
  assert.equal(h.posts.length, 3);
});
