import type { StewardLedgerSnapshot } from '../src/api.js';
import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import { createElement, useState } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { failureLabel } from '../src/loopx/status.js';
import { useDirectoryPreview, useConversationOpening, useGoalCapabilities, useLoopxStatus, useStewardLedger } from '../src/loopx/use-status.js';
import { t } from '../src/i18n/index.js';

const tick = () => new Promise<void>(resolve => setImmediate(resolve));

function holdRequests(context: TestContext) {
  const requests: { path: string; directoryRead?: string | null; signal: AbortSignal; send: (data: unknown, code?: number) => void }[] = [];
  context.mock.method(globalThis, 'fetch', (path: string, init: RequestInit) =>
    new Promise<Response>(resolve => requests.push({ path, directoryRead: new Headers(init.headers).get('X-LoopX-Directory-Read'), signal: init.signal!,
      send: (data, status = 200) => resolve(Response.json(data, { status })) })));
  return requests;
}

test('Core directory is ready before optional activity and cannot cross hosts or credentials', async context => {
  const requests = holdRequests(context);
  function Page({ host, token }: { host: string | null; token: string }) {
    const read = useLoopxStatus(token, 15000, host);
    const caps = useGoalCapabilities(token, host);
    return createElement('button', { onClick: caps.retry },
      [read.status?.goals[0]?.title ?? '?', caps.failed ? 'failed' : caps.pending ? 'pending' : caps.agents.length].join('/'));
  }
  const page = (host: string | null, token = 'one') => createElement(Page, { host, token });
  const reply = (title: string) => ({ run_history: { goals: [{ id: 'g', title, activation_state: 'active' }] } });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(page(null)); });
  context.after(async () => { await act(async () => ui.unmount()); });
  const button = () => ui.root.findByType('button');
  await act(async () => requests[0].send(reply('Local')));
  assert.match(requests[2].path, /goal-surfaces/);
  assert.deepEqual(button().children, ['Local/pending']);
  await act(async () => ui.update(page('other')));
  assert.deepEqual(button().children, ['?/pending']);
  assert.equal(requests[1].signal.aborted, true);
  assert.equal(requests[2].signal.aborted, true);
  assert.equal(requests[3].directoryRead, null, 'remote hosts keep independent reads');
  assert.equal(requests[4].path, '/api/hosts/other/proxy/loopx/capabilities');
  await act(async () => {
    requests[3].send(reply('Remote'));
    requests[4].send({}, 502);
    requests[1].send({ agents: [{ available: true }] });
    requests[2].send({ goals: [] });
  });
  assert.deepEqual(button().children, ['Remote/failed']);
  await act(async () => button().props.onClick());
  assert.deepEqual(button().children, ['Remote/pending']);
  await act(async () => requests[6].send({ agents: [{ agent: 'local', permissions: [], available: true }] }));
  assert.deepEqual(button().children, ['Remote/1']);
  await act(async () => ui.update(page('other', 'two')));
  await act(async () => requests[5].send({ goals: [] }));
  assert.deepEqual(button().children, ['?/pending']);
  await act(async () => requests[8].send({ agents: [{ available: true }] }));
  assert.deepEqual(button().children, ['?/failed'], 'a partial response cannot offer an agent');
});

test('a failed Goal list stays an error until Retry reads a successful list', async () => {
  const originalFetch = globalThis.fetch;
  let statusReads = 0;
  let release!: (response: Response) => void;
  const first = new Promise<Response>(resolve => { release = resolve; });
  globalThis.fetch = async input => {
    if (String(input) === '/api/loopx/status.json') {
      statusReads++;
      return statusReads === 1 ? first : Response.json({ run_history: { goals: [] }, attention_queue: { items: [] } });
    }
    return Response.json({ error: 'detail unavailable' }, { status: 502 });
  };
  function Page() {
    const read = useLoopxStatus('test-token');
    if (read.loading) return createElement('div', { className: 'loading-note' }, t('common.loading'));
    if (read.failure) return createElement('div', {}, createElement('p', { role: 'alert' }, failureLabel(read.failure)), createElement('button', { onClick: read.reload }, t('common.retry')));
    return createElement('p', {}, t('loopx.goalGone'));
  }
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => { renderer = create(createElement(Page)); await tick(); });
    assert.equal(renderer!.root.findAllByProps({ className: 'loading-note' }).length, 1);
    await act(async () => { release(Response.json({ error: 'loopx_core_unavailable' }, { status: 502 })); await tick(); });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1, 'a failed list is not evidence the Goal was deleted');
    assert.doesNotMatch(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.goalGone')));
    await act(async () => { renderer!.root.findByType('button').props.onClick(); await tick(); });
    assert.equal(statusReads, 2, 'Retry invokes the real status hook reload');
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.goalGone')), 'only a successful list confirms absence');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = originalFetch;
  }
});

test('an instance-only change reaches the sidebar before activity enrichment returns', async context => {
  context.mock.timers.enable({ apis: ['setTimeout'] });
  const pending = holdRequests(context);
  const core = (instance: string) => ({ run_history: { goals: [
    { id: 'docs', title: 'Docs', goal_instance_id: instance, activation_state: 'active' },
  ] } });
  function Page() {
    const goal = useLoopxStatus('test-token').status?.goals[0];
    return createElement('span', null, goal?.goalInstanceId);
  }
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(createElement(Page)); });
  context.after(() => act(async () => ui.unmount()));
  await act(async () => pending[0].send(core('first')));
  await act(async () => pending[1].send({ goals: [] }));
  assert.deepEqual(ui.root.findByType('span').children, ['first']);
  await act(async () => context.mock.timers.tick(15000));
  await act(async () => pending[2].send(core('second')));
  assert.match(pending[3].path, /goal-surfaces/);
  assert.deepEqual(ui.root.findByType('span').children, ['second']);
  await act(async () => pending[3].send({ goals: [] }));
  assert.deepEqual(ui.root.findByType('span').children, ['second']);
});

test('polls and retries apply Core changes while optional activity is still pending', async context => {
  context.mock.timers.enable({ apis: ['setTimeout'] });
  const pending = holdRequests(context);
  const core = (activation: string, member = 'writer') => ({ run_history: { goals: [
    { id: 'docs', activation_state: activation, coordination: { registered_agents: [member] } },
  ] } });
  const activity = (latestProgress: string) => ({ goals: [{ goalId: 'docs', latestProgress }] });
  function Page() {
    const read = useLoopxStatus('test-token');
    const goal = read.status?.goals[0];
    return createElement('button', { onClick: read.reload }, read.failure ? 'failed' :
      [goal?.activationState, goal?.registeredAgents?.join(), goal?.latestProgress].join('/'));
  }
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(createElement(Page)); });
  context.after(async () => { await act(async () => ui.unmount()); });
  const button = () => ui.root.findByType('button');
  const poll = () => act(async () => context.mock.timers.tick(15000));
  const reload = () => act(async () => button().props.onClick());
  await act(async () => pending[0].send(core('active')));
  await act(async () => pending[1].send(activity('first')));
  await poll();
  await act(async () => pending[2].send(core('active')));
  assert.deepEqual(button().children, ['active/writer/first'], 'ordinary polls do not blank progress');
  await act(async () => pending[3].send(activity('second')));
  await poll();
  await act(async () => pending[4].send(core('stopped')));
  assert.match(pending[5].path, /goal-surfaces/);
  assert.deepEqual(button().children, ['stopped/writer/'], 'do not offer a stopped Goal during enrichment');
  await reload();
  assert.equal(pending[5].signal.aborted, true);
  await act(async () => pending[6].send({}, 503));
  assert.deepEqual(button().children, ['failed']);
  await reload();
  await act(async () => pending[7].send(core('active')));
  assert.deepEqual(button().children, ['active/writer/'], 'recovery does not depend on local activity');
  await act(async () => pending[8].send(activity('recovered')));
  await reload();
  await act(async () => pending[9].send(core('active', 'editor')));
  assert.deepEqual(button().children, ['active/editor/'], 'a roster change invalidates the previous choices');
  await act(async () => pending[10].send(activity('fresh')));
  await act(async () => pending[5].send(activity('stale')));
  assert.deepEqual(button().children, ['active/editor/fresh']);
  await poll();
  assert.equal(pending.length, 12, 'only the latest read schedules another poll');
  await act(async () => pending[11].send({ run_history: { goals: [] } }));
  assert.deepEqual(button().children, ['//'], 'an empty directory clears the last action immediately');
  assert.equal(pending.length, 12, 'no activity fetch for an empty directory');
});

test('a mutation refresh invalidates the previous poll before a late response can replace the roster', async context => {
  context.mock.timers.enable({ apis: ['setTimeout'] });
  const pending: { signal: AbortSignal; reply: (members: string[]) => void }[] = [];
  context.mock.method(globalThis, 'fetch', async (input: string, init: RequestInit) => {
    if (input !== '/api/loopx/status.json') return Response.json({ goals: [] });
    return new Promise<Response>(resolve => pending.push({
      signal: init.signal!,
      reply: members => resolve(Response.json({ run_history: { goals: [
        { id: 'docs', coordination: { registered_agents: members } },
      ] } })),
    }));
  });
  function Page() {
    const read = useLoopxStatus('test-token');
    return createElement('button', { onClick: read.reload }, read.status?.goals[0].registeredAgents?.join());
  }
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(createElement(Page)); });
  context.after(async () => { await act(async () => ui.unmount()); });
  const list = () => ui.root.findByType('button');
  await act(async () => pending[0].reply(['editor']));
  await act(async () => context.mock.timers.tick(15000));
  await act(async () => {
    list().props.onClick();
    assert.equal(pending[1].signal.aborted, true, 'cancel at request time, before the effect cleanup');
  });
  await act(async () => pending[2].reply(['editor', 'writer']));
  await act(async () => pending[1].reply(['editor']));
  assert.deepEqual(list().children, ['editor,writer']);
  await act(async () => context.mock.timers.tick(15000));
  assert.equal(pending.length, 4, 'only the fresh request can schedule a new poll');
});

test('initial board reads yield to the visible conversation, with a bounded fallback and abortable polls', async context => {
  context.mock.timers.enable({ apis: ['setTimeout'] });
  const requests: RequestInit[] = [];
  context.mock.method(globalThis, 'fetch', async (_: string, init: RequestInit) => {
    requests.push(init);
    return Response.json({ run_history: { goals: [] }, attention_queue: { items: [] } });
  });
  function Page({ id }: { id: string }) {
    const opening = useConversationOpening(id);
    useLoopxStatus('test-token', 15000, null, opening.pending);
    return createElement('button', { onClick: opening.finish, disabled: !opening.pending });
  }
  const page = (id: string) => createElement(Page, { id });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(page('first')); });
  const finishFirst = ui.root.findByType('button').props.onClick;
  await act(async () => ui.update(page('second')));
  await act(async () => finishFirst());
  assert.equal(requests.length, 0, 'stale completion cannot release the next reader');
  await act(async () => ui.root.findByType('button').props.onClick());
  assert.equal(requests.length, 1);
  assert.equal(requests[0].priority, 'low');
  await act(async () => ui.update(page('third')));
  await act(async () => context.mock.timers.tick(4000));
  assert.equal(requests.length, 1, 'switching sessions does not duplicate a shared board read');
  await act(async () => context.mock.timers.tick(11000));
  assert.equal(requests.length, 2);
  await act(async () => ui.unmount());
  assert.equal(requests[1].signal?.aborted, true);
  await act(async () => { ui = create(page('unavailable')); });
  await act(async () => context.mock.timers.tick(3999));
  assert.equal(requests.length, 2);
  await act(async () => context.mock.timers.tick(1));
  assert.equal(requests.length, 3, 'a stalled reader cannot suppress the board indefinitely');
  await act(async () => ui.unmount());
});

test('opening another conversation keeps an already started directory request in the same scope', async context => {
  context.mock.timers.enable({ apis: ['setTimeout'] });
  const requests = holdRequests(context);
  function Page({ id }: { id: string }) {
    const opening = useConversationOpening(id);
    const read = useLoopxStatus('test-token', 15000, null, opening.pending);
    return createElement('button', { onClick: opening.finish, directory: read.pendingDirectory }, read.status?.goals[0]?.title);
  }
  const page = (id: string) => createElement(Page, { id });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(page('first')); });
  context.after(async () => { await act(async () => ui.unmount()); });
  const button = () => ui.root.findByType('button');
  await act(async () => button().props.onClick());
  assert.equal(requests.length, 1);
  assert.ok(requests[0].directoryRead);
  assert.equal(button().props.directory(), requests[0].directoryRead);
  await act(async () => ui.update(page('second')));
  assert.equal(requests[0].signal.aborted, false);
  await act(async () => requests[0].send({ run_history: { goals: [{ id: 'docs', title: 'Docs' }] } }));
  assert.deepEqual(button().children, ['Docs']);
  assert.equal(button().props.directory(), undefined);
  assert.equal(requests[1].directoryRead, null);
  await act(async () => button().props.onClick());
  await act(async () => requests[1].send({ goals: [] }));
  assert.equal(requests.length, 2, 'one directory and one activity read');
  await act(async () => context.mock.timers.tick(15000));
  assert.equal(requests.length, 3);
  assert.notEqual(requests[2].directoryRead, requests[0].directoryRead);
});

test('a manual directory retry does not bypass deferral on the next host', async context => {
  const requests = holdRequests(context);
  function Page({ host }: { host: string }) {
    const read = useLoopxStatus('test-token', 15000, host, true);
    return createElement('button', { onClick: read.reload }, read.status?.goals[0]?.title ?? '?');
  }
  const page = (host: string) => createElement(Page, { host });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(page('first')); });
  context.after(async () => { await act(async () => ui.unmount()); });
  const button = () => ui.root.findByType('button');
  const reloadFirst = button().props.onClick;
  await act(async () => reloadFirst());
  assert.equal(requests.length, 1);
  await act(async () => ui.update(page('second')));
  assert.equal(requests[0].signal.aborted, true);
  await act(async () => requests[0].send({ run_history: { goals: [{ id: 'old', title: 'Old' }] } }));
  assert.deepEqual(button().children, ['?']);
  assert.equal(requests.length, 1);
  await act(async () => button().props.onClick());
  assert.equal(requests.length, 2);
  assert.match(requests[1].path, /second/);
  await act(async () => reloadFirst());
  assert.equal(requests[1].signal.aborted, false, 'a late mutation on the first host cannot cancel the next read');
  await act(async () => requests[1].send({ run_history: { goals: [{ id: 'new', title: 'New' }] } }));
  assert.deepEqual(button().children, ['New']);
});

test('a paired ledger cannot replace a newer refresh or follow a credential change', async context => {
  const reads: Array<{ id?: string; finish: (revision: string) => void }> = [];
  const client = {
    demo: false,
    stewardLedger: (opts?: { directoryRead?: string }) =>
      new Promise<StewardLedgerSnapshot>(resolve => reads.push({
        id: opts?.directoryRead,
        finish: revision => resolve({ revision } as StewardLedgerSnapshot),
      })),
  };
  let count = 0;
  const pendingDirectory = () => ++count === 1 ? 'paired' : undefined;
  function Page({ token }: { token: string }) {
    const { stewardLedger, reloadGoals } = useStewardLedger(client, token, {
      pendingDirectory, reloadDirectory: () => {}, threadsKnown: false, opening: false, onSteward: false,
      threadCount: 0, externalCount: 0, externalReady: true, externalNonce: 0,
    });
    return createElement('button', { onClick: reloadGoals }, stewardLedger?.revision ?? '?');
  }
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(createElement(Page, { token: 'one' })); });
  context.after(async () => { await act(async () => ui.unmount()); });
  const button = () => ui.root.findByType('button');
  const original = button().props.onClick;
  await act(async () => original());
  await act(async () => button().props.onClick());
  assert.deepEqual(reads.map(r => r.id), ['paired', undefined]);
  await act(async () => reads[1].finish('latest'));
  await act(async () => reads[0].finish('old'));
  assert.deepEqual(button().children, ['latest']);
  await act(async () => button().props.onClick());
  await act(async () => ui.update(createElement(Page, { token: 'two' })));
  assert.deepEqual(button().children, ['?']);
  await act(async () => button().props.onClick());
  await act(async () => reads[3].finish('current'));
  await act(async () => reads[2].finish('late'));
  await act(async () => original());
  assert.equal(reads.length, 4, 'retired callbacks cannot issue another request');
  assert.deepEqual(button().children, ['current']);
});

test('the initial background ledger joins a live local directory before it completes', async context => {
  context.mock.timers.enable({ apis: ['setTimeout'] });
  const requests = holdRequests(context);
  const reads: Array<{ id?: string; signal?: AbortSignal }> = [];
  const client = {
    demo: false,
    stewardLedger: (opts?: { directoryRead?: string }, signal?: AbortSignal) =>
      new Promise<StewardLedgerSnapshot>(() => reads.push({ id: opts?.directoryRead, signal })),
  };
  function Page({ nonce, opening, host }: { nonce: number; opening: boolean; host: string | null }) {
    const { pendingDirectory, reload } = useLoopxStatus('token', 15000, host, opening);
    const { reloadGoals } = useStewardLedger(client, 'token', {
      pendingDirectory, reloadDirectory: reload, threadsKnown: true, opening, onSteward: false,
      threadCount: 11, externalCount: 0, externalReady: true, externalNonce: nonce,
    });
    return createElement('button', { onClick: reloadGoals });
  }
  const page = (nonce = 0, opening = false, host: string | null = null) => createElement(Page, { nonce, opening, host });
  const advance = async (ms: number) => act(async () => context.mock.timers.tick(ms));
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(page(0, true)); });
  context.after(async () => { await act(async () => ui.unmount()); });
  await advance(200);
  assert.equal(reads.length, 0);
  await act(async () => ui.update(page()));
  await advance(0);
  assert.ok(requests[0].directoryRead);
  assert.deepEqual(reads.map(r => r.id), [requests[0].directoryRead]);
  await act(async () => ui.update(page(1)));
  assert.equal(reads[0].signal?.aborted, true);
  await advance(100);
  await act(async () => ui.update(page(2)));
  await act(async () => requests[0].send({ run_history: { goals: [] } }));
  await advance(149);
  assert.equal(reads.length, 1, 'subsequent list changes still debounce');
  await advance(1);
  assert.deepEqual(reads.map(r => r.id), [requests[0].directoryRead, undefined], 'no completed directory is reused');
  await act(async () => ui.update(page(3, false, 'remote')));
  await advance(100);
  assert.equal(reads.length, 2);
  await act(async () => ui.root.findByType('button').props.onClick());
  await advance(150);
  assert.equal(reads.length, 3, 'a queued read cannot supersede a manual refresh');
  assert.equal(reads[2].id, undefined);
});

test('external list readiness can accelerate but never restart the initial ledger read', async context => {
  context.mock.timers.enable({ apis: ['setTimeout'] });
  const reads: Array<string | undefined> = [];
  const client = {
    demo: false,
    stewardLedger: (opts?: { directoryRead?: string }) =>
      new Promise<StewardLedgerSnapshot>(() => reads.push(opts?.directoryRead)),
  };
  const pendingDirectory = () => 'live';
  function Page({ ready, count }: { ready: boolean; count: number }) {
    useStewardLedger(client, 'token', {
      pendingDirectory, reloadDirectory: () => {}, threadsKnown: true, opening: false, onSteward: false,
      threadCount: 11, externalReady: ready, externalCount: count, externalNonce: 0,
    });
    return null;
  }
  const page = (ready: boolean, count = 0) => createElement(Page, { ready, count });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(page(false)); });
  context.after(async () => { await act(async () => ui.unmount()); });
  await act(async () => context.mock.timers.tick(40));
  assert.deepEqual(reads, []);
  await act(async () => ui.update(page(true, 4)));
  assert.deepEqual(reads, ['live']);
  await act(async () => context.mock.timers.tick(200));
  assert.equal(reads.length, 1);
  await act(async () => ui.unmount());
  await act(async () => { ui = create(page(false)); });
  await act(async () => context.mock.timers.tick(150));
  assert.equal(reads.length, 2, 'a missing list cannot block the ledger');
  await act(async () => ui.update(page(true)));
  await act(async () => context.mock.timers.tick(200));
  assert.equal(reads.length, 2, 'late empty list does not trigger another read');
});

test('settings changes refresh both projections from the new directory exactly once', async context => {
  context.mock.timers.enable({ apis: ['setTimeout'] });
  const requests = holdRequests(context);
  const reads: Array<{ id?: string; signal?: AbortSignal; finish: (revision: string) => void }> = [];
  const client = {
    demo: false,
    stewardLedger: (opts?: { directoryRead?: string }, signal?: AbortSignal) =>
      new Promise<StewardLedgerSnapshot>(resolve => reads.push({
        id: opts?.directoryRead, signal,
        finish: revision => resolve({ revision } as StewardLedgerSnapshot),
      })),
  };
  function Page({ host }: { host: string | null }) {
    const [externalNonce, change] = useState(0);
    const read = useLoopxStatus('token', 15000, host);
    const ledger = useStewardLedger(client, 'token', {
      pendingDirectory: read.pendingDirectory, reloadDirectory: read.reload, threadsKnown: true, opening: false, onSteward: false,
      threadCount: 11, externalCount: 0, externalReady: true, externalNonce,
    });
    return createElement('button', {
      onClick: () => { change(n => n + 1); ledger.reloadGoals(); },
    }, ledger.stewardLedger?.revision ?? '?');
  }
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(createElement(Page, { host: null })); });
  context.after(async () => { await act(async () => ui.unmount()); });
  const button = () => ui.root.findByType('button');
  const local = button().props.onClick;
  await act(async () => local());
  assert.equal(requests.length, 2);
  assert.equal(requests[0].signal.aborted, true);
  assert.ok(requests[1].directoryRead);
  assert.notEqual(requests[0].directoryRead, requests[1].directoryRead);
  assert.equal(reads[1].id, requests[1].directoryRead, 'the ledger must join the post-save request');
  await act(async () => context.mock.timers.tick(200));
  assert.equal(reads.length, 2, 'the list timer cannot double the explicit refresh');
  await act(async () => reads[1].finish('after'));
  await act(async () => reads[0].finish('before'));
  assert.deepEqual(button().children, ['after']);
  await act(async () => button().props.onClick());
  await act(async () => ui.update(createElement(Page, { host: 'remote' })));
  assert.equal(reads[2].signal?.aborted, true);
  await act(async () => reads[2].finish('late'));
  assert.deepEqual(button().children, ['?']);
  await act(async () => button().props.onClick());
  assert.equal(reads[3].id, undefined, 'remote refresh cannot reuse a local read');
  await act(async () => context.mock.timers.tick(200));
  assert.equal(reads.length, 4);
});

test('the steward ledger yields to each client’s first page unless the board is requested', async context => {
  context.mock.timers.enable({ apis: ['setTimeout'] });
  const reads: string[] = [];
  const client = (name: string) => ({
    demo: false,
    stewardLedger: async () => { reads.push(name); return { revision: name } as StewardLedgerSnapshot; },
  });
  const initial = client('initial'), next = client('next'), stalled = client('stalled');
  const pendingDirectory = () => undefined;
  function Page({ api, board }: { api: typeof initial; board: boolean }) {
    const opening = useConversationOpening(api);
    useStewardLedger(api, 'reader', {
      pendingDirectory, reloadDirectory: () => {}, threadsKnown: true, opening: opening.pending && !board,
      onSteward: true, threadCount: 0, externalCount: 0, externalReady: true, externalNonce: 0,
    });
    return createElement('button', { onClick: opening.finish });
  }
  const page = (api: typeof initial, board = false) => createElement(Page, { api, board });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(page(initial)); });
  context.after(async () => { await act(async () => ui.unmount()); });
  const old = ui.root.findByType('button').props.onClick;
  const advance = async (ms = 0) => act(async () => context.mock.timers.tick(ms));
  await advance(300);
  assert.deepEqual(reads, []);
  await act(async () => ui.update(page(next)));
  await act(async () => old());
  await advance();
  assert.deepEqual(reads, []);
  await act(async () => ui.root.findByType('button').props.onClick());
  await advance();
  assert.deepEqual(reads, ['next']);
  await act(async () => ui.update(page(initial, true)));
  await advance();
  assert.deepEqual(reads, ['next', 'initial']);
  await act(async () => ui.update(page(stalled)));
  await advance(4000);
  await advance();
  assert.deepEqual(reads, ['next', 'initial', 'stalled']);
});

test('directory preview is names only, scoped to the pending local owner', async context => {
  const requests = holdRequests(context);
  let rows: ReturnType<typeof useDirectoryPreview>;
  function Directory({ token }: { token?: string }) {
    rows = useDirectoryPreview(token);
    return null;
  }
  const page = (token?: string) => createElement(Directory, { token });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(page('first')); });
  assert.equal(requests[0].path, '/api/loopx/status.json?view=workspace-directory');
  const goal = { registry_member: true, display_name: 'Local', id: 'a', activation_state: 'active' };
  const data = { ok: true, schema_version: 'loopx_workspace_directory_v1', goals: [goal, { ...goal, source_access: {} }] };
  await act(async () => { requests[0].send(data); await tick(); });
  assert.deepEqual(rows?.map(row => [row.title, row.activationState, row.registeredAgents]), [['Local', 'unknown', undefined]]);
  await act(async () => ui.update(page('second')));
  assert.equal(rows, undefined);
  await act(async () => ui.update(page()));
  assert.equal(requests[1].signal.aborted, true);
  await act(async () => { requests[1].send(data); await tick(); });
  assert.equal(rows, undefined);
  await act(async () => ui.unmount());
});
