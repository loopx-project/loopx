import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { failureLabel } from '../src/loopx/status.js';
import { useConversationOpening, useGoalCapabilities, useLoopxStatus } from '../src/loopx/use-status.js';
import { t } from '../src/i18n/index.js';

const tick = () => new Promise<void>(resolve => setImmediate(resolve));

function holdRequests(context: TestContext) {
  const requests: { path: string; signal: AbortSignal; send: (data: unknown, code?: number) => void }[] = [];
  context.mock.method(globalThis, 'fetch', (path: string, init: RequestInit) =>
    new Promise<Response>(resolve => requests.push({ path, signal: init.signal!,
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
