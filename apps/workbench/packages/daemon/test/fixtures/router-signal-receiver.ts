import { randomUUID } from 'node:crypto';
import type { Store } from '../../src/store.js';
import { routerSourceRef } from '../../src/router-signal-receipts.js';

export function acceptRouterBatch(store: Store, cwd: string, keys: string[], threadId = 'router'): void {
  if (!store.getThread(threadId)) {
    store.createThread({ id: threadId, agent: 'fixture', cwd, title: 'router', permissionMode: 'ask', model: null, effort: null });
  }
  const id = randomUUID();
  store.transaction(() => {
    store.routerSignals.record(keys, threadId, id, 'started', cwd);
    store.appendEvent(threadId, id, 'turn.started', { routerSignalRefs: keys.map(routerSourceRef) });
  });
}
