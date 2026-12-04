import { randomUUID } from 'node:crypto';
import type { Store } from '../../src/store.js';
import { routerSourceRef } from '../../src/router-signal-receipts.js';

export function acceptRouterBatch(store: Store, cwd: string, keys: string[]): void {
  if (!store.getThread('router')) {
    store.createThread({ id: 'router', agent: 'fixture', cwd, title: 'router', permissionMode: 'ask', model: null, effort: null });
  }
  const id = randomUUID();
  store.transaction(() => {
    store.routerSignals.record(keys, 'router', id, 'started', cwd);
    store.appendEvent('router', id, 'turn.started', { routerSignalRefs: keys.map(routerSourceRef) });
  });
}
