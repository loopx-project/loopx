import assert from 'node:assert/strict';
import test from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import type { Thread } from '../src/api';
import { AgentHandoffDialog } from '../src/components/AgentHandoffDialog';
import { ManagedHandoffOwner, ManagedHandoffReview } from '../src/components/ManagedExecutorHandoff';
import { Dialog } from '../src/components/Dialog';
import { setLoopxHostId } from '../src/loopx/host-url';
import { t } from '../src/i18n';

Object.assign(globalThis, { React, document: { addEventListener() {}, removeEventListener() {} } });
const fixtureToken = 'test';
const source = { sessionId: 'session+one', goalId: 'book', agentId: 'editor', instance: 'first', executorId: 'codex',
  updatedAt: '2026-01-02T01:02:03Z', status: 'ready' };
const original = { goal_id: 'book', agent_id: 'editor', provider_revision: 'read-a' };
const preview = { ...original, todo_id: 'task-a', claimed_by: 'editor', note_state: 'current', failed_attempt_count: 2 };
const result = { ...original, ok: true, goal_instance_id: 'first', claimed_count: 1, preview };
const managed = (blocked = false, row = source, owner = true) => <ManagedHandoffOwner.Provider value={owner}>
  <ManagedHandoffReview source={row} token={fixtureToken} blocked={blocked} destinations={[]} close={assert.fail}
    onPending={() => assert.fail()} onRead={() => assert.fail()} />
</ManagedHandoffOwner.Provider>;
const text = (ui: ReactTestRenderer) => ui.root.findByProps({ className: 'handoff-tasks' }).children.join('');

test('attached review pins the selected transcript and abandons the read without delaying confirmation', async ctx => {
  const paths: string[] = [];
  const replies: ((response: Response) => void)[] = [];
  const signals: AbortSignal[] = [];
  const writes: unknown[] = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    if (init.method === 'POST') {
      writes.push(JSON.parse(String(init.body)));
      return Response.json({ handoff: { sessionId: 'ready' } });
    }
    if (!url.includes('?')) return Response.json({ goalId: 'book', agentId: 'editor', revision: 'original+&',
      models: [{ id: 'example', efforts: ['high'] }] });
    paths.push(url);
    signals.push(init.signal!);
    return new Promise<Response>(resolve => replies.push(resolve));
  });
  const view = (owner: boolean) => <ManagedHandoffOwner.Provider value={owner}>
    <AgentHandoffDialog thread={{ id: 'one/two', title: 'Book' } as Thread} token={fixtureToken} onOpen={() => {}} onClose={assert.fail} />
  </ManagedHandoffOwner.Provider>;
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(view(false)); });
  ctx.after(() => act(() => ui.unmount()));
  assert.deepEqual(paths, []);
  await act(async () => ui.update(view(true)));
  assert.deepEqual(paths, ['/api/loopx/agent-handoff/one%2Ftwo/managed-handoff?revision=original%2B%26']);
  await act(async () => replies[0](Response.json(result)));
  assert.ok(text(ui).includes(t('loopx.handoff.attempts', 2)));
  await act(async () => ui.update(view(false)));
  assert.ok(!JSON.stringify(ui.toJSON()).includes(t('loopx.handoff.attempts', 2)));
  await act(async () => ui.update(view(true)));
  const dialog = ui.root.findByType(Dialog).props;
  assert.equal(dialog.confirmDisabled, false);
  await act(async () => dialog.onConfirm());
  assert.equal(signals[1].aborted, true);
  assert.deepEqual(writes, [{ model: 'example', effort: 'high', autoContinue: true, revision: 'original+&' }]);
});

test('a local owner can review tasks while the original handoff choices stay locked on read retry', async ctx => {
  const thread = { id: 'chapter', title: 'Chapter' } as Thread;
  const choice = { model: 'example', effort: 'high', autoContinue: false };
  const reads: string[] = [];
  const writes: unknown[] = [];
  let phase = 'reading';
  let opened = false;
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    if (init.method === 'POST') {
      writes.push(JSON.parse(String(init.body)));
      return Response.json({ code: 'handoff_receiver' }, { status: 409 });
    }
    if (url.includes('?')) {
      reads.push(url);
      return Response.json(result);
    }
    return Response.json({ goalId: 'book', agentId: 'editor', revision: 'reviewed',
      models: [{ id: 'example', efforts: ['high'] }], handoff: { phase, ...choice } });
  });
  const view = <ManagedHandoffOwner.Provider value>
    <AgentHandoffDialog thread={thread} token={fixtureToken} onOpen={() => { opened = true; }} onClose={assert.fail} />
  </ManagedHandoffOwner.Provider>;
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(view); });
  assert.deepEqual(reads, ['/api/loopx/agent-handoff/chapter/managed-handoff?revision=reviewed']);
  assert.ok(text(ui).includes(t('loopx.handoff.attempts', 2)));
  const toggle = ui.root.findByProps({ role: 'switch' }).props;
  assert.equal(toggle.disabled, true);
  assert.equal(toggle['aria-checked'], false);
  assert.deepEqual(writes, []);
  await act(async () => ui.root.findByType(Dialog).props.onConfirm());
  assert.deepEqual(writes, [{ ...choice, revision: 'reviewed' }]);
  assert.equal(opened, false);
  assert.ok(ui.root.findByProps({ role: 'alert' }).children.includes(t('loopx.handoff.receiver')));
  assert.ok(text(ui).includes(t('loopx.handoff.attempts', 2)));
  act(() => ui.unmount());

  for (phase of ['creating', 'releasing', 'activating']) {
    await act(async () => { ui = create(view); });
    assert.equal(ui.root.findAllByProps({ className: 'handoff-tasks' }).length, 0);
    act(() => ui.unmount());
  }
  assert.equal(reads.length, 2);
});

test('the first check after an interrupted read refreshes evidence without authorizing a resend', async ctx => {
  const destination = { executor: 'agy-cli', model: 'example', effort: null,
    permissionMode: 'unrestricted_explicit', confirmUnrestricted: true };
  const choice = { model: 'example', effort: 'high', autoContinue: false, destination };
  const resumeRead = 'a'.repeat(64);
  const writes: unknown[] = [];
  let opened = false;
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    if (init.method === 'POST') {
      writes.push(JSON.parse(String(init.body)));
      return writes.length === 1 ? Response.json({ code: 'handoff_recheck' }, { status: 409 })
        : Response.json({ handoff: { phase: 'completed' } });
    }
    if (url.includes('?')) return Response.json({ ...result, preview: { ...preview, failed_attempt_count: writes.length + 2 } });
    return Response.json({ goalId: 'book', agentId: 'editor', revision: 'original',
      models: [{ id: 'example', efforts: ['high'] }], handoff: { phase: 'reading', ...choice },
      ...(writes.length && { resumeRead }) });
  });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(<ManagedHandoffOwner.Provider value>
    <AgentHandoffDialog thread={{ id: 'read', title: 'Book' } as Thread} token={fixtureToken}
      onOpen={() => { opened = true; }} onClose={assert.fail} />
  </ManagedHandoffOwner.Provider>); });
  ctx.after(() => act(() => ui.unmount()));
  const dialog = () => ui.root.findByType(Dialog).props;
  const click = () => act(async () => dialog().onConfirm());
  assert.ok(text(ui).includes(t('loopx.handoff.attempts', 2)));
  await click();
  assert.equal(dialog().confirmLabel, t('loopx.handoff.recheck'));
  assert.equal(dialog().danger, false);
  assert.ok(text(ui).includes(t('loopx.handoff.attempts', 3)));
  assert.equal(opened, false);
  await click();
  const original = { ...choice, revision: 'original' };
  assert.deepEqual(writes, [original]);
  assert.equal(dialog().confirmLabel, t('loopx.handoff.resumeRead'));
  assert.equal(dialog().danger, true);
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.handoff.queued')));
  await click();
  assert.deepEqual(writes, [original, { ...original, resumeRead }]);
  assert.equal(opened, true);
});

test('managed review ignores an old success after cancellation or a changed session and never posts a task', async ctx => {
  const requests: { url: string; init: RequestInit; reply: (response: Response) => void }[] = [];
  ctx.mock.method(globalThis, 'fetch', (url: string, init: RequestInit) =>
    new Promise<Response>(reply => requests.push({ url, init, reply })));
  let ui!: ReactTestRenderer;
  setLoopxHostId('remote');
  try { await act(async () => { ui = create(managed()); }); }
  finally { setLoopxHostId(null); }
  assert.equal(requests.length, 0);
  await act(async () => ui.update(managed(true)));
  await act(async () => ui.update(managed()));
  const { url, init, reply } = requests[0];
  const parsed = new URL(url, 'http://localhost');
  assert.equal(parsed.pathname, '/api/loopx/api/chat/todo/handoff');
  assert.deepEqual(Object.fromEntries(parsed.searchParams), { goal_id: 'book', goal_instance_id: 'first',
    agent_id: 'editor', session_id: 'session+one', if_session_updated_at: source.updatedAt });
  assert.equal(init.method, 'GET');
  await act(async () => ui.update(managed(false, { ...source, sessionId: 'other' })));
  assert.ok(init.signal!.aborted);
  await act(async () => requests[1].reply(Response.json({ ...result, claimed_count: 3, preview: null })));
  await act(async () => reply(Response.json(result)));
  assert.equal(text(ui), t('loopx.handoff.claims', 3));
  await act(async () => ui.update(managed(true)));
  assert.ok(!JSON.stringify(ui.toJSON()).includes(t('loopx.handoff.claims', 3)));
  await act(async () => ui.update(managed()));
  await act(async () => ui.unmount());
  assert.ok(requests[2].init.signal!.aborted);
  assert.equal(requests.length, 3);
});

test('an optional read separates missing, stale and zero, and fails closed on inconsistent evidence', async ctx => {
  const rows: [unknown, string][] = [
    [{ ...result, claimed_count: 0, preview: null }, t('loopx.handoff.noClaims')],
    [{ ...result, preview: { ...preview, failed_attempt_count: 0 } }, t('loopx.handoff.attempts', 0)],
    [{ ...result, preview: { ...preview, failed_attempt_count: null } }, t('loopx.handoff.unrecorded')],
    [{ ...result, preview: { ...preview, note_state: 'missing', failed_attempt_count: null } }, t('loopx.handoff.missingNote')],
    [{ ...result, preview: { ...preview, note_state: 'stale', failed_attempt_count: null } }, t('loopx.handoff.staleNote')],
  ];
  let value: unknown;
  ctx.mock.method(globalThis, 'fetch', async () => value instanceof Response ? value : Response.json(value));
  for (const [input, expected] of rows) {
    value = input;
    let ui!: ReactTestRenderer;
    await act(async () => { ui = create(managed()); });
    assert.ok(text(ui).includes(expected));
    act(() => ui.unmount());
  }
  for (const input of [Response.json({ error: 'private' }, { status: 409 }), { ...result, goal_instance_id: 'old' },
    { ...result, agent_id: 'other' }, { ...result, preview: { ...preview, claimed_by: 'other' } },
    { ...result, preview: { ...preview, provider_revision: 'old' } }, { ...result, claimed_count: 2 },
    { ...result, claimed_count: 1, preview: null }, { ...result, provider_revision: 12 },
    { ...result, preview: { ...preview, note_state: 'stale', failed_attempt_count: 0 } },
    { ...result, claimed_count: -1 }, { ...result, preview: { ...preview, failed_attempt_count: '0' } }]) {
    value = input;
    let ui!: ReactTestRenderer;
    await act(async () => { ui = create(managed()); });
    assert.ok(text(ui).includes(t('loopx.handoff.tasksUnavailable')));
    assert.ok(!JSON.stringify(ui.toJSON()).includes('private'));
    value = result;
    await act(async () => ui.root.findByProps({ className: 'handoff-tasks' }).findByType('button').props.onClick());
    assert.ok(text(ui).includes(t('loopx.handoff.attempts', 2)));
    act(() => ui.unmount());
  }
});
