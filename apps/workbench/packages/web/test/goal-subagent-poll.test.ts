import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { Api, type Thread } from '../src/api';
import { useGoalSubagents } from '../src/loopx/use-goal-subagents';

function member(id: string, status = 'running', agentSessionId = id) {
  return { id, status, agentSessionId } as Thread;
}

async function sidebar(ctx: TestContext, initial: Thread[]) {
  ctx.mock.timers.enable({ apis: ['setInterval', 'setTimeout'] });
  const visibility = Object.assign(new EventTarget(), { hidden: false });
  const previous = globalThis.document;
  Object.assign(globalThis, { document: visibility });
  const reads: { ids: string[]; signal: AbortSignal; finish: (name: string, running?: boolean) => void; missing: () => void; fail: () => void }[] = [];
  ctx.mock.method(globalThis, 'fetch', (url: string, { signal }: RequestInit) => {
    const path = new URL(url, 'https://example.invalid');
    assert.equal(path.pathname, '/api/threads/subagents');
    const ids = path.searchParams.get('ids')!.split(',');
    return new Promise<Response>((resolve, reject) => reads.push({
      ids, signal: signal!,
      finish: (name, running = false) => resolve(Response.json({
        byThread: { [ids[0]]: [{ name, status: running ? 'running' : 'completed' }] },
        observedThreadIds: ids,
      })),
      missing: () => resolve(Response.json({ byThread: {}, observedThreadIds: [] })),
      fail: () => reject(new Error('offline')),
    }));
  });
  const api = new Api('fixture');
  let ui!: ReactTestRenderer;
  let latest: ReturnType<typeof useGoalSubagents>;
  function Panel({ owner, threads, tick }: { owner: Api; threads: Thread[]; tick: string }) {
    latest = useGoalSubagents(owner, threads, tick);
    return null;
  }
  const render = (threads: Thread[], tick = '', owner = api) => createElement(Panel, { owner, threads, tick });
  ctx.after(async () => {
    await act(async () => ui?.unmount());
    if (previous) globalThis.document = previous;
    else Reflect.deleteProperty(globalThis, 'document');
  });
  await act(async () => { ui = create(render(initial)); });
  return {
    reads, latest: () => latest,
    update: (...args: Parameters<typeof render>) => act(async () => ui.update(render(...args))),
    tick: (ms: number) => act(async () => ctx.mock.timers.tick(ms)),
    hidden: (value: boolean) => act(async () => {
      visibility.hidden = value;
      visibility.dispatchEvent(new Event('visibilitychange'));
    }),
  };
}

test('reordering an unchanged roster and elapsed polls never enqueue another host scan', async ctx => {
  const members = Array.from({ length: 15 }, (_, i) => member(String(i)));
  const { tick, update, reads, latest } = await sidebar(ctx, members);
  for (let i = 1; i <= members.length; i++) {
    await update([...members.slice(i), ...members.slice(0, i)]);
    await tick(20_000);
  }
  assert.equal(reads.length, 1);
  assert.equal(reads[0].signal.aborted, false);
  await act(async () => reads[0].finish('first'));
  assert.deepEqual(latest()?.observedThreadIds, members.map(t => t.id).sort());
  await tick(2999);
  assert.equal(reads.length, 1);
  await tick(1);
  assert.equal(reads.length, 2);
});

test('real changes coalesce into a single follow-up, then cadence follows parent and child activity', async ctx => {
  const { tick, update, reads, latest } = await sidebar(ctx, [member('a')]);
  for (let i = 0; i < 12; i++) await update([member('a', 'idle')], String(i));
  assert.equal(reads.length, 1);
  assert.equal(reads[0].signal.aborted, false);
  await act(async () => reads[0].finish('first'));
  assert.equal(reads.length, 2);
  await act(async () => reads[1].finish('child', true));
  const child = latest();
  await tick(3000);
  assert.equal(reads.length, 3);
  await act(async () => reads[2].fail());
  assert.equal(latest(), child);
  await tick(3000);
  await act(async () => reads[3].finish('finished'));
  await tick(9999);
  assert.equal(reads.length, 4);
  await tick(1);
  assert.equal(reads.length, 5);
});

test('bind observations to the current host and session, keeping the first 64 eligible members', async ctx => {
  const members = Array.from({ length: 64 }, (_, i) => member('x' + i));
  const { update, reads, latest, hidden } = await sidebar(ctx, [member('empty', 'idle', ''), ...members, member('a')]);
  assert.deepEqual(reads[0].ids, members.map(t => t.id).sort());
  await update([member('x0')]);
  assert.ok(reads[0].signal.aborted);
  await act(async () => reads[1].finish('old'));
  assert.ok(latest());
  await update([member('x0', 'running', 'replacement')]);
  assert.equal(latest(), undefined);
  await hidden(true);
  await update([member('x0')], '', new Api('other'));
  assert.ok(reads[2].signal.aborted);
  await act(async () => reads[2].finish('late'));
  assert.equal(latest(), undefined);
  assert.equal(reads.length, 3);
  await hidden(false);
  assert.equal(reads.length, 4);
  await update([]);
  assert.ok(reads[3].signal.aborted);
  assert.equal(reads.length, 4);
});

test('a cold host can omit an unread member, and a timed-out read cannot publish', async ctx => {
  const deadline = new AbortController();
  ctx.mock.method(AbortSignal, 'timeout', () => deadline.signal, { times: 1 });
  const { tick, reads, latest } = await sidebar(ctx, [member('a')]);
  deadline.abort();
  assert.ok(reads[0].signal.aborted);
  await act(async () => reads[0].finish('stale'));
  assert.equal(latest(), undefined);
  await tick(3000);
  await act(async () => reads[1].missing());
  assert.deepEqual(latest()?.observedThreadIds, []);
  await tick(3000);
  await act(async () => reads[2].finish('recovered'));
  assert.deepEqual(latest()?.observedThreadIds, ['a']);
});
