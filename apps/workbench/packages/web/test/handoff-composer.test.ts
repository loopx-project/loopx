import { test } from 'node:test';
import assert from 'node:assert/strict';
import type { ModelOption } from '../src/api.js';
import { createModelCatalogLoader } from '../src/handoff-models.js';

interface Deferred<T> {
  promise: Promise<T>;
  resolve: (value: T) => void;
  reject: (reason?: unknown) => void;
}

function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const opt = (id: string, label = id): ModelOption => ({ id, label });

test('createModelCatalogLoader discards a delayed refresh from the previous agent after switching agents', async () => {
  const pending = new Map<string, Deferred<ModelOption[]>>();
  const committed: Array<{ agent: string; ids: string[] }> = [];

  const loader = createModelCatalogLoader({
    initialAgent: 'pi',
    fetchModels: (agent, refresh) => {
      const d = deferred<ModelOption[]>();
      pending.set(`${agent}:${refresh ? 'refresh' : 'init'}`, d);
      return d.promise;
    },
    onCommit: (agent, list) => {
      committed.push({ agent, ids: list.map((m) => m.id) });
    },
  });

  // 1. Trigger a slow on-open refresh for pi.
  const piRefresh = loader.load('pi', true);

  // 2. Switch to agy and load its catalog; agy resolves first.
  loader.setActiveAgent('agy');
  const agyInit = loader.load('agy', false);
  pending.get('agy:init')!.resolve([opt('fast', 'Fast')]);
  assert.equal(await agyInit, true);
  assert.deepEqual(committed, [{ agent: 'agy', ids: ['fast'] }]);

  // 3. Delayed pi refresh finally returns; it must be ignored so agy's catalog stays intact.
  pending.get('pi:refresh')!.resolve([opt('think', 'Think'), opt('plain', 'Plain')]);
  assert.equal(await piRefresh, false);
  assert.deepEqual(committed, [{ agent: 'agy', ids: ['fast'] }]);
});

test('createModelCatalogLoader discards out-of-order responses for the same agent and across A -> B -> A switches', async () => {
  const queue: Deferred<ModelOption[]>[] = [];
  const committed: Array<{ agent: string; ids: string[] }> = [];

  const loader = createModelCatalogLoader({
    initialAgent: 'pi',
    fetchModels: () => {
      const d = deferred<ModelOption[]>();
      queue.push(d);
      return d.promise;
    },
    onCommit: (agent, list) => {
      committed.push({ agent, ids: list.map((m) => m.id) });
    },
  });

  // Same agent: init (seq 1) starts first, refresh (seq 2) finishes first; slow init must not overwrite refresh.
  const slowInit = loader.load('pi', false);
  const fastRefresh = loader.load('pi', true);
  queue[1]!.resolve([opt('think-v2')]);
  assert.equal(await fastRefresh, true);
  queue[0]!.resolve([opt('think-v1')]);
  assert.equal(await slowInit, false);
  assert.deepEqual(committed, [{ agent: 'pi', ids: ['think-v2'] }]);

  // Round-trip switch pi (old refresh) -> agy -> pi (fresh load): old pi request must be dropped by seq.
  const oldPi = loader.load('pi', true);
  loader.setActiveAgent('agy');
  loader.setActiveAgent('pi');
  const freshPi = loader.load('pi', false);
  queue[3]!.resolve([opt('think-v3')]);
  assert.equal(await freshPi, true);
  queue[2]!.resolve([opt('stale-pi')]);
  assert.equal(await oldPi, false);
  assert.deepEqual(committed, [
    { agent: 'pi', ids: ['think-v2'] },
    { agent: 'pi', ids: ['think-v3'] },
  ]);
});

test('createModelCatalogLoader ignores responses after dispose and supports StrictMode remount', async () => {
  const pending: Deferred<ModelOption[]>[] = [];
  const committed: string[][] = [];

  const loader = createModelCatalogLoader({
    initialAgent: 'pi',
    fetchModels: () => {
      const d = deferred<ModelOption[]>();
      pending.push(d);
      return d.promise;
    },
    onCommit: (_agent, list) => {
      committed.push(list.map((m) => m.id));
    },
  });

  const beforeUnmount = loader.load('pi', false);
  loader.dispose();
  pending[0]!.resolve([opt('stale-before-unmount')]);
  assert.equal(await beforeUnmount, false);
  assert.deepEqual(committed, []);

  // Remount re-enables commits for new requests while still rejecting earlier ones.
  loader.mount();
  loader.setActiveAgent('pi');
  const afterRemount = loader.load('pi', false);
  pending[1]!.resolve([opt('fresh-after-remount')]);
  assert.equal(await afterRemount, true);
  assert.deepEqual(committed, [['fresh-after-remount']]);
});

test('createModelCatalogLoader still commits an earlier initial load when a newer refresh for the same agent fails', async () => {
  const pending = new Map<string, Deferred<ModelOption[]>>();
  const committed: Array<{ agent: string; ids: string[] }> = [];

  const loader = createModelCatalogLoader({
    initialAgent: 'agy',
    fetchModels: (agent, refresh) => {
      const d = deferred<ModelOption[]>();
      pending.set(`${agent}:${refresh ? 'refresh' : 'init'}:${pending.size}`, d);
      return d.promise;
    },
    onCommit: (agent, list) => {
      committed.push({ agent, ids: list.map((m) => m.id) });
    },
  });

  // 1. Initial load for agy is still in flight; user opens the picker and refresh fails.
  const agyInit = loader.load('agy', false);
  const agyFailedRefresh = loader.load('agy', true);
  pending.get('agy:refresh:1')!.reject(new Error('network error'));
  assert.equal(await agyFailedRefresh, false);

  // 2. The earlier HTTP 200 initial load resolves and must still commit Fast.
  pending.get('agy:init:0')!.resolve([opt('fast', 'Fast')]);
  assert.equal(await agyInit, true);
  assert.deepEqual(committed, [{ agent: 'agy', ids: ['fast'] }]);

  // 3. Even if the next agent's refresh fails, an older agent's delayed response is still rejected.
  const delayedAgy = loader.load('agy', true);
  loader.setActiveAgent('pi');
  const piFailed = loader.load('pi', true);
  pending.get('pi:refresh:3')!.reject(new Error('network error'));
  assert.equal(await piFailed, false);
  pending.get('agy:refresh:2')!.resolve([opt('fast-stale', 'Fast')]);
  assert.equal(await delayedAgy, false);
  assert.deepEqual(committed, [{ agent: 'agy', ids: ['fast'] }]);
});
