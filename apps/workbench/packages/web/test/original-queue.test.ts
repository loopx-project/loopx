import { sessionSteering } from '../src/loopx/manager.js';
import assert from 'node:assert/strict';
import test from 'node:test';
import {
  mutateOriginalQueuedTurn,
  readOriginalQueue,
  readOriginalQueuedInput,
  reorderOriginalQueuedTurns,
  type OriginalQueuedTurn,
  steerOriginalQueuedTurn,
  steerOriginalTurn,
  type OriginalConversation,
} from '../src/loopx/original-conversations.js';
import { applyQueueOrder, reorderQueueIds, stepQueueIds } from '../src/components/queue-reorder.js';

const target: OriginalConversation = {
  sessionId: 'session-synthetic', goalId: 'goal', agentId: 'writer',
  instance: 'lifetime', updatedAt: null, executorId: 'codex',
};
const signal = new AbortController().signal;
const queuePath = '/api/loopx/api/chat/sessions/session-synthetic/queue';

test('readOriginalQueue parses durable rows and their mutation revision', async ctx => {
  const urls: string[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL) => {
    urls.push(String(input));
    return Response.json({
      ok: true, session_id: target.sessionId, active_turn_id: 'turn-active',
      turns: [{
        turn_id: 'turn-queued', created_at: '2026-12-20T10:00:00Z', origin: 'web',
        preview: 'Queued text', character_count: 42, attachment_count: 2,
        steering: null, input_revision: 3, input_mutation_allowed: true,
        mutation: { action: 'edit', operation_id: 'prior-op', input_revision: 3 },
      }],
    });
  });
  const snapshot = await readOriginalQueue(target, 'tok', signal);
  assert.deepEqual(urls, [queuePath]);
  assert.equal(snapshot.activeTurnId, 'turn-active');
  assert.equal(snapshot.turns.length, 1);
  assert.deepEqual(snapshot.turns[0], {
    turnId: 'turn-queued', createdAt: '2026-12-20T10:00:00Z', origin: 'web',
    preview: 'Queued text', characterCount: 42, attachmentCount: 2, steering: null,
    inputRevision: 3, inputMutationAllowed: true,
    mutation: { action: 'edit', operationId: 'prior-op', inputRevision: 3, status: null },
  });
});

test('queued cancel omits message, while edit sends exact revision and text', async ctx => {
  const posts: { url: string; body: Record<string, unknown> }[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
    posts.push({ url, body });
    return Response.json({
      ok: true, session_id: target.sessionId, queued_turn_id: url.includes('/q-cancel/') ? 'q-cancel' : 'q-edit',
      operation_id: body.operation_id, action: body.action,
      input_revision: Number(body.expected_revision) + 1, status: 'applied',
    });
  });

  await mutateOriginalQueuedTurn(target, 'tok', 'q-cancel', {
    operationId: 'op-cancel', expectedRevision: 7, action: 'cancel',
  }, signal);
  await mutateOriginalQueuedTurn(target, 'tok', 'q-edit', {
    operationId: 'op-edit', expectedRevision: 2, action: 'edit', message: 'Edited queue text',
  }, signal);

  assert.deepEqual(posts[0], {
    url: `${queuePath}/q-cancel/input`,
    body: { operation_id: 'op-cancel', expected_revision: 7, action: 'cancel' },
  });
  assert.equal(Object.hasOwn(posts[0]!.body, 'message'), false);
  assert.deepEqual(posts[1], {
    url: `${queuePath}/q-edit/input`,
    body: { operation_id: 'op-edit', expected_revision: 2, action: 'edit', message: 'Edited queue text' },
  });
});

test('queued and active steer helpers preserve ingress and optional message_id', async ctx => {
  const posts: { url: string; body: Record<string, unknown> }[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
    posts.push({ url, body });
    if (url.includes('/queue/')) {
      return Response.json({ ok: true, session_id: target.sessionId, queued_turn_id: 'q-1',
        turn_id: 'turn-active', client_ingress_id: body.client_ingress_id,
        status: 'delivered', message_id: 'persisted-steer-q' });
    }
    return Response.json({ ok: true, session_id: target.sessionId, turn_id: 'turn-active',
      client_ingress_id: body.client_ingress_id, status: 'delivered', created: true,
      message_id: 'persisted-steer-live' });
  });

  const queued = await steerOriginalQueuedTurn(target, 'tok', 'q-1', {
    targetTurnId: 'turn-active', clientIngressId: 'ingress-q',
  }, signal);
  const live = await steerOriginalTurn(target, 'tok', 'turn-active', 'Steer now', 'ingress-live', signal);

  assert.equal(queued.messageId, 'persisted-steer-q');
  assert.equal(queued.clientIngressId, 'ingress-q');
  assert.deepEqual(posts[0], {
    url: `${queuePath}/q-1/steer`,
    body: { target_turn_id: 'turn-active', client_ingress_id: 'ingress-q' },
  });
  assert.equal(live.messageId, 'persisted-steer-live');
  assert.equal(live.clientIngressId, 'ingress-live');
  assert.equal(posts[1]!.url, '/api/loopx/api/chat/sessions/session-synthetic/turns/turn-active/steer');
});

test('only explicit session steering enables live insertion, including for agy-cli and Codex', () => {
  for (const executor_endpoint_id of ['codex', 'agy-cli', 'oar', 'other']) {
    const session = { executor_endpoint_id };
    assert.equal(sessionSteering(session), undefined);
    assert.equal(sessionSteering({ ...session, steering: false, steering_images: true }), undefined);
    assert.deepEqual(sessionSteering({ ...session, steering: true }), { images: false });
    assert.deepEqual(sessionSteering({ ...session, steering: true, steering_images: true }), { images: true });
  }
});

test('queued operations reject missing or unrelated receipts', async ctx => {
  const edit = { ok: true, session_id: target.sessionId, queued_turn_id: 'q', operation_id: 'op',
    action: 'edit', input_revision: 3, status: 'applied' };
  let response: Record<string, unknown> = edit;
  ctx.mock.method(globalThis, 'fetch', async () => Response.json(response));
  for (const mismatch of [{ session_id: undefined }, { queued_turn_id: 'other' }, { action: 'cancel' },
    { operation_id: 'stale' }, { input_revision: 2 }, { status: 'pending' }]) {
    response = { ...edit, ...mismatch };
    await assert.rejects(mutateOriginalQueuedTurn(target, 'tok', 'q', {
      operationId: 'op', expectedRevision: 2, action: 'edit', message: 'replacement',
    }, signal));
  }
  response = { ok: true, session_id: target.sessionId, queued_turn_id: 'other',
    turn_id: 'active', client_ingress_id: 'insert', status: 'delivered' };
  await assert.rejects(steerOriginalQueuedTurn(target, 'tok', 'q', { targetTurnId: 'active', clientIngressId: 'insert' }, signal));
});


test('complete queued input uses bounded selected-turn readback and rejects stale or incomplete text', async ctx => {
  const text = '🙂完整要求 '.repeat(80);
  const turn: OriginalQueuedTurn = { turnId: 'queued', createdAt: null, origin: 'web', preview: 'summary',
    characterCount: Array.from(text).length, attachmentCount: 0, steering: null,
    inputRevision: 2, inputMutationAllowed: true, mutation: null };
  const session = { session_id: target.sessionId, goal_id: target.goalId, managed_agent_id: target.agentId,
    goal_instance_id: target.instance, agent_id: 'codex', executor_endpoint_id: 'codex',
    session_mode: 'managed_runtime', channel_id: 'agent.writer', status: 'busy' };
  let revision = 2;
  let content = text;
  let selected: string | undefined = 'queued';
  let status = 200;
  const reads: string[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    assert.equal(init?.method ?? 'GET', 'GET');
    const url = String(input); reads.push(url);
    if (url.includes('sessions?')) return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1',
      goal_id: target.goalId, managed_agent_id: target.agentId, goal_instance_id: target.instance, sessions: [session] });
    const params = new URL(url, 'http://fixture').searchParams;
    assert.equal(params.get('turn_id'), 'queued');
    assert.equal(params.get('message_limit'), '200');
    return Response.json({ ok: true, schema_version: 'loopx_chat_store_v1', session,
      message_page: { turn_id: selected }, messages: [{ role: 'user', turn_id: 'queued', text: content,
        queue_input_revision: revision }] }, { status });
  });
  assert.equal(await readOriginalQueuedInput(target, turn, 'tok', signal), text);
  revision = 3;
  await assert.rejects(readOriginalQueuedInput(target, turn, 'tok', signal));
  revision = 2; content = text.slice(0, 240);
  await assert.rejects(readOriginalQueuedInput(target, turn, 'tok', signal));
  content = text; selected = undefined;
  await assert.rejects(readOriginalQueuedInput(target, turn, 'tok', signal));
  selected = 'queued'; status = 400; reads.length = 0;
  await assert.rejects(readOriginalQueuedInput(target, turn, 'tok', signal));
  assert.equal(reads.length, 2, 'unsupported selector never falls back to an unfiltered transcript');
});

test('reorderOriginalQueuedTurns posts turn_ids and queue-reorder helpers move slots cleanly', async ctx => {
  const posts: { url: string; body: Record<string, unknown> }[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    posts.push({ url: String(input), body: JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown> });
    return Response.json({ ok: true, session_id: target.sessionId, turn_ids: ['q-2', 'q-1'] });
  });
  const ordered = await reorderOriginalQueuedTurns(target, 'tok', ['q-2', 'q-1'], signal);
  assert.deepEqual(ordered, ['q-2', 'q-1']);
  assert.deepEqual(posts[0], { url: `${queuePath}/reorder`, body: { turn_ids: ['q-2', 'q-1'] } });

  ctx.mock.method(globalThis, 'fetch', async () =>
    Response.json({ ok: true, session_id: 'other-session', turn_ids: ['q-2', 'q-1'] }));
  await assert.rejects(reorderOriginalQueuedTurns(target, 'tok', ['q-2', 'q-1'], signal), /session identity mismatch/);
  ctx.mock.method(globalThis, 'fetch', async () =>
    Response.json({ ok: true, session_id: target.sessionId, turn_ids: [] }));
  await assert.rejects(reorderOriginalQueuedTurns(target, 'tok', ['q-2', 'q-1'], signal), /Unconfirmed/);

  assert.deepEqual(reorderQueueIds(['a', 'b', 'c'], 'c', 'a'), ['c', 'a', 'b']);
  assert.deepEqual(reorderQueueIds(['a', 'b', 'c'], 'a', null), ['b', 'c', 'a']);
  assert.equal(reorderQueueIds(['a', 'b', 'c'], 'a', 'b'), null);
  assert.equal(reorderQueueIds(['a', 'b', 'c'], 'a', 'a'), null);
  assert.deepEqual(stepQueueIds(['a', 'b', 'c'], 'b', -1), ['b', 'a', 'c']);
  assert.deepEqual(stepQueueIds(['a', 'b', 'c'], 'b', 1), ['a', 'c', 'b']);
  assert.equal(stepQueueIds(['a', 'b', 'c'], 'a', -1), null);
  assert.deepEqual(
    applyQueueOrder([{ id: 'a' }, { id: 'b' }, { id: 'c' }], (row) => row.id, ['b', 'a']).map((r) => r.id),
    ['b', 'a', 'c'],
  );
});
