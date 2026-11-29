import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { Store } from '../src/store.js';

test('legacy handover chains migrate idempotently into fork_group and forked_from', () => {
  const root = mkdtempSync(join(tmpdir(), 'loochat-handover-migrate-'));
  let store = new Store(root);
  try {
    const create = (id: string, title = 'Task') =>
      store.createThread({ id, cwd: '/project', agent: 'test', title, permissionMode: 'auto_edit', model: null, effort: null });
    create('root', '主任务');
    create('mid', '主任务（接手）');
    create('leaf', '主任务（接手）');
    create('detached', '取消接力的任务');
    create('assistant-1', '助手');
    create('assistant-2', '助手（接手）');
    store.close();

    // Seed legacy handover JSON and clear the migration marker so reopen runs the one-time migration.
    const db = new DatabaseSync(join(root, 'hub.db'));
    db.prepare('UPDATE threads SET handover = ? WHERE id = ?').run(JSON.stringify({ sourceId: 'root', title: '主任务', agent: 'test', mode: 'continue' }), 'mid');
    db.prepare('UPDATE threads SET handover = ? WHERE id = ?').run(JSON.stringify({ sourceId: 'mid', title: '主任务（接手）', agent: 'test', mode: 'continue' }), 'leaf');
    db.prepare('UPDATE threads SET handover = ? WHERE id = ?').run(JSON.stringify({ sourceId: 'root', title: '主任务', agent: 'test', mode: 'continue', detached: true }), 'detached');
    db.prepare('UPDATE threads SET handover = ? WHERE id = ?').run(JSON.stringify({ sourceId: 'assistant-1', title: '助手', agent: 'test', mode: 'branch' }), 'assistant-2');
    db.prepare("DELETE FROM hub_settings WHERE key = 'migration.legacyHandoversToForkGroup'").run();
    db.close();

    store = new Store(root);
    assert.equal(store.getThread('mid')?.forkedFrom, 'root');
    assert.equal(store.getThread('mid')?.forkGroup, 'root');
    assert.equal(store.getThread('mid')?.forkKind, 'handoff');

    assert.equal(store.getThread('leaf')?.forkedFrom, 'mid');
    assert.equal(store.getThread('leaf')?.forkGroup, 'root', 'multi-hop chains flatten under the root thread');
    assert.equal(store.getThread('leaf')?.forkKind, 'handoff');

    assert.equal(store.getThread('detached')?.forkedFrom, null, 'detached legacy handovers remain independent');
    assert.equal(store.getThread('detached')?.forkGroup, null);

    assert.equal(store.getThread('assistant-2')?.forkedFrom, 'assistant-1', 'assistant handovers keep history lineage');
    assert.equal(store.getThread('assistant-2')?.forkGroup, null, 'assistant threads do not fold into a sidebar fork group');

    // Reopening a second time is a no-op (marker recorded).
    store.close();
    store = new Store(root);
    assert.equal(store.getThread('leaf')?.forkGroup, 'root');
  } finally { store.close(); rmSync(root, { recursive: true, force: true }); }
});

test('lastContextUsed reads the newest reported context, and null when none was reported', () => {
  const root = mkdtempSync(join(tmpdir(), 'loochat-context-used-'));
  const store = new Store(root);
  try {
    store.createThread({ id: 't', cwd: '/project', agent: 'test', title: 't', permissionMode: 'auto_edit', model: null, effort: null });
    assert.equal(store.lastContextUsed('t'), null);
    store.appendEvent('t', 'one', 'usage.updated', { used: 126_000, size: 200_000 });
    store.appendEvent('t', 'one', 'usage.updated', { used: null, size: 200_000 });
    assert.equal(store.lastContextUsed('t'), null);
    store.appendEvent('t', 'two', 'usage.updated', { used: 30_000, size: 200_000 });
    assert.equal(store.lastContextUsed('t'), 30_000);
  } finally { store.close(); rmSync(root, { recursive: true, force: true }); }
});
