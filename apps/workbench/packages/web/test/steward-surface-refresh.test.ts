import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { Api, type StewardSurfaceSnapshot } from '../src/api';
import { useStewardSurface, type StewardSurfaceState } from '../src/loopx/steward-board';

function deferredApi() {
  const api = new Api('fixture');
  const reads: { signal: AbortSignal; finish: (label: string) => void; fail: () => void }[] = [];
  api.stewardSurface = input => {
    assert.ok(input && !(input instanceof AbortSignal) && input.signal && input.planDetails === 'summary');
    const signal = input.signal;
    return new Promise((resolve, reject) => reads.push({
      signal, finish: generatedAt => resolve({ generatedAt } as StewardSurfaceSnapshot),
      fail: () => reject(new Error('offline')),
    }));
  };
  return { api, reads };
}

test('the Steward waits for the outstanding read and combines explicit updates without starving the board', async ctx => {
  ctx.mock.timers.enable({ apis: ['setInterval', 'setTimeout'] });
  const { api, reads } = deferredApi();
  let latest!: StewardSurfaceState;
  let ui!: ReactTestRenderer;
  function Board({ tick }: { tick: number }) {
    latest = useStewardSurface(api, true, tick);
    return null;
  }
  await act(async () => { ui = create(createElement(Board, { tick: 0 })); });
  ctx.after(() => act(() => ui.unmount()));
  const advance = (ms: number) => act(async () => ctx.mock.timers.tick(ms));
  await advance(32_000);
  assert.equal(reads.length, 1);
  assert.ok(latest.loading);
  await act(async () => latest.reload());
  await act(async () => ui.update(createElement(Board, { tick: 1 })));
  await act(async () => latest.reload());
  assert.equal(reads.length, 1);
  assert.ok(!reads[0].signal.aborted);
  await act(async () => reads[0].finish('initial'));
  assert.equal(reads.length, 2);
  assert.equal(latest.surface?.generatedAt, 'initial');
  await act(async () => reads[1].finish('refreshed'));
  await advance(3999);
  assert.equal(reads.length, 2);
  await advance(1);
  assert.equal(reads.length, 3);
  await act(async () => reads[2].fail());
  assert.equal(latest.error, 'offline');
  assert.equal(latest.surface?.generatedAt, 'refreshed');
  await advance(4000);
  assert.equal(reads.length, 4);
  await act(async () => reads[3].finish('recovered'));
  assert.equal(latest.error, null);
  assert.equal(latest.surface?.generatedAt, 'recovered');
});

test('leaving Steward cancels timers, late results and queued work across owners', async ctx => {
  ctx.mock.timers.enable({ apis: ['setInterval', 'setTimeout'] });
  const a = deferredApi(), b = deferredApi();
  let latest!: StewardSurfaceState;
  let ui!: ReactTestRenderer;
  const history: string[] = [];
  function Board({ api, active }: { api: Api; active: boolean }) {
    latest = useStewardSurface(api, active, 0);
    if (api === b.api && latest.surface) history.push(latest.surface.generatedAt);
    return null;
  }
  const board = (api: Api, active = true) => createElement(Board, { api, active });
  await act(async () => { ui = create(board(a.api)); });
  await act(async () => a.reads[0].finish('first'));
  await act(async () => latest.reload());
  await act(async () => latest.reload());
  await act(async () => ui.update(board(b.api)));
  assert.ok(a.reads[1].signal.aborted);
  assert.deepEqual(history, []);
  await act(async () => b.reads[0].finish('second'));
  await act(async () => a.reads[1].finish('late'));
  assert.equal(latest.surface?.generatedAt, 'second');
  await act(async () => latest.reload());
  await act(async () => ui.update(board(b.api, false)));
  assert.ok(b.reads[1].signal.aborted);
  await act(async () => b.reads[1].fail());
  await act(async () => ctx.mock.timers.tick(30_000));
  assert.equal(a.reads.length, 2);
  assert.equal(b.reads.length, 2);
  await act(async () => ui.update(board(b.api)));
  await act(async () => ui.unmount());
  assert.ok(b.reads[2].signal.aborted);
  await act(async () => b.reads[2].finish('unmounted'));
  await act(async () => ctx.mock.timers.tick(30_000));
  assert.equal(b.reads.length, 3);
});

test('a timed-out read releases the poller and does not publish a late success', async ctx => {
  ctx.mock.timers.enable({ apis: ['setTimeout'] });
  const deadline = new AbortController();
  ctx.mock.method(AbortSignal, 'timeout', () => deadline.signal, { times: 1 });
  const { api, reads } = deferredApi();
  let latest!: StewardSurfaceState;
  let ui!: ReactTestRenderer;
  function Board() {
    latest = useStewardSurface(api, true, 0);
    return null;
  }
  await act(async () => { ui = create(createElement(Board)); });
  ctx.after(() => act(() => ui.unmount()));
  deadline.abort(new Error('timeout'));
  assert.ok(reads[0].signal.aborted);
  await act(async () => reads[0].finish('stale'));
  assert.equal(latest.surface, null);
  assert.equal(latest.error, 'timeout');
  assert.ok(!latest.loading);
  await act(async () => ctx.mock.timers.tick(4000));
  assert.equal(reads.length, 2);
  await act(async () => reads[1].finish('available'));
  assert.deepEqual(latest.surface, { generatedAt: 'available' });
  assert.equal(latest.error, null);
});

test('disabling polling still permits an explicit refresh and drops a previous owner snapshot', async ctx => {
  ctx.mock.timers.enable({ apis: ['setTimeout', 'setInterval'] });
  const { api, reads } = deferredApi();
  let latest!: StewardSurfaceState;
  let ui!: ReactTestRenderer;
  function Board({ owner }: { owner: Api | null }) {
    latest = useStewardSurface(owner, true, 0, 0);
    return null;
  }
  await act(async () => { ui = create(createElement(Board, { owner: api })); });
  ctx.after(() => act(() => ui.unmount()));
  await act(async () => reads[0].finish('first'));
  await act(async () => ctx.mock.timers.tick(20_000));
  assert.equal(reads.length, 1);
  await act(async () => latest.reload());
  assert.equal(reads.length, 2);
  await act(async () => ui.update(createElement(Board, { owner: null })));
  assert.ok(reads[1].signal.aborted);
  await act(async () => ui.update(createElement(Board, { owner: api })));
  assert.equal(latest.surface, null);
  assert.equal(reads.length, 3);
});
