import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { Store } from '../src/store.js';

test('legacy handover chains migrate idempotently using persisted assistant identity and backfill grouped handoffs', () => {
  const root = mkdtempSync(join(tmpdir(), 'loochat-handover-migrate-'));
  let store = new Store(root);
  try {
    const create = (id: string, title = 'Task', extra: { forkedFrom?: string | null; forkGroup?: string | null; forkKind?: 'fork' | 'handoff' | 'ask' | null } = {}) =>
      store.createThread({ id, cwd: '/project', agent: 'test', title, permissionMode: 'auto_edit', model: null, effort: null, ...extra });

    // 1. Multi-hop ungrouped chain.
    create('root', '主任务');
    create('mid', '主任务（接手）');
    create('leaf', '主任务（接手）');

    // 2. Detached legacy handover stays independent.
    create('detached', '取消接力的任务');

    // 3. Ordinary project thread titled "助手" -> "助手（接手）" must NOT be misclassified as personal assistant.
    create('proj-assistant', '助手');
    create('proj-assistant-next', '助手（接手）');

    // 4. Real personal assistant threads identified by persisted router state (even with custom title) & event provenance.
    create('router-1', '自定义标题的私人助手');
    create('router-2', '自定义标题的私人助手（接手）');
    create('old-router-1', '历史助手');
    create('old-router-2', '历史助手（接手）');
    store.appendEvent('old-router-1', 't1', 'turn.started', { text: '你好', personalOrigin: 'person' });

    // 5. Already-grouped legacy handover whose direct source differs from forkGroup root (e.g. root -> fork-a -> grouped-handoff).
    create('group-root', '主题根');
    create('fork-a', '子分叉 A', { forkedFrom: 'group-root', forkGroup: 'group-root', forkKind: 'fork' });
    create('grouped-handoff', '子分叉 A（接手）', { forkGroup: 'group-root' });
    create('grouped-handoff-2', '子分叉 A（接手）（接手）');

    store.saveHubSetting('personalRouter', { threadId: 'router-2', introduced: false, lastReply: null, lastReplyAt: null, retiring: ['router-1'] });
    store.close();

    // Seed legacy handover JSON and clear the migration marker so reopen runs the migration from scratch.
    const db = new DatabaseSync(join(root, 'hub.db'));
    const setHandover = db.prepare('UPDATE threads SET handover = ? WHERE id = ?');
    setHandover.run(JSON.stringify({ sourceId: 'root', title: '主任务', agent: 'test', mode: 'continue' }), 'mid');
    setHandover.run(JSON.stringify({ sourceId: 'mid', title: '主任务（接手）', agent: 'test', mode: 'continue' }), 'leaf');
    setHandover.run(JSON.stringify({ sourceId: 'root', title: '主任务', agent: 'test', mode: 'continue', detached: true }), 'detached');
    setHandover.run(JSON.stringify({ sourceId: 'proj-assistant', title: '助手', agent: 'test', mode: 'continue' }), 'proj-assistant-next');
    setHandover.run(JSON.stringify({ sourceId: 'router-1', title: '自定义标题的私人助手', agent: 'test', mode: 'branch' }), 'router-2');
    setHandover.run(JSON.stringify({ sourceId: 'old-router-1', title: '历史助手', agent: 'test', mode: 'branch' }), 'old-router-2');
    setHandover.run(JSON.stringify({ sourceId: 'fork-a', title: '子分叉 A', agent: 'test', mode: 'continue' }), 'grouped-handoff');
    setHandover.run(JSON.stringify({ sourceId: 'grouped-handoff', title: '子分叉 A（接手）', agent: 'test', mode: 'continue' }), 'grouped-handoff-2');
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
    assert.equal(store.getThread('detached')?.forkKind, null);

    // Ordinary project thread titled "助手" migrates into its parent topic drawer.
    assert.equal(store.getThread('proj-assistant-next')?.forkedFrom, 'proj-assistant');
    assert.equal(store.getThread('proj-assistant-next')?.forkGroup, 'proj-assistant');
    assert.equal(store.getThread('proj-assistant-next')?.forkKind, 'handoff');

    // Persisted personal assistants keep lineage only and never fold into sidebar topic drawers.
    assert.equal(store.getThread('router-2')?.forkedFrom, 'router-1');
    assert.equal(store.getThread('router-2')?.forkGroup, null);
    assert.equal(store.getThread('router-2')?.forkKind, null);
    assert.equal(store.getThread('old-router-2')?.forkedFrom, 'old-router-1');
    assert.equal(store.getThread('old-router-2')?.forkGroup, null);
    assert.equal(store.getThread('old-router-2')?.forkKind, null);

    // Already-grouped handoff preserves forkGroup root while backfilling direct source & handoff kind.
    assert.equal(store.getThread('grouped-handoff')?.forkGroup, 'group-root');
    assert.equal(store.getThread('grouped-handoff')?.forkedFrom, 'fork-a');
    assert.equal(store.getThread('grouped-handoff')?.forkKind, 'handoff');
    assert.equal(store.getThread('grouped-handoff-2')?.forkGroup, 'group-root');
    assert.equal(store.getThread('grouped-handoff-2')?.forkedFrom, 'grouped-handoff');
    assert.equal(store.getThread('grouped-handoff-2')?.forkKind, 'handoff');

    // Reopening is idempotent, and a subsequent user promote (forkGroup=null) detaches the legacy link
    // so even resetting the migration marker cannot re-nest the promoted thread across future upgrades.
    store.updateThread('mid', { forkGroup: null, forkKind: null });
    assert.equal(store.getThread('mid')?.handover?.detached, true, 'promote durably detaches legacy handover metadata');
    store.close();
    const dbAfterPromote = new DatabaseSync(join(root, 'hub.db'));
    dbAfterPromote.prepare("DELETE FROM hub_settings WHERE key = 'migration.legacyHandoversToForkGroup'").run();
    dbAfterPromote.close();
    store = new Store(root);
    assert.equal(store.getThread('mid')?.forkGroup, null, 'post-migration promote stays independent across restarts and future migrations');
    assert.equal(store.getThread('mid')?.forkedFrom, 'root', 'promoted legacy handoff preserves forkedFrom lineage');
    assert.equal(store.getThread('leaf')?.forkGroup, 'root');
    assert.equal(store.getThread('grouped-handoff')?.forkedFrom, 'fork-a');
    assert.equal(store.getThread('proj-assistant-next')?.forkGroup, 'proj-assistant');
  } finally { store.close(); rmSync(root, { recursive: true, force: true }); }
});

test('v3 legacy handover migration cleans v1-grouped custom assistants and preserves user promotions across v1/v2 upgrades', () => {
  const root = mkdtempSync(join(tmpdir(), 'loochat-handover-migrate-v1-'));
  let store = new Store(root);
  try {
    const create = (id: string, title: string, extra: { forkedFrom?: string | null; forkGroup?: string | null; forkKind?: 'fork' | 'handoff' | 'ask' | null } = {}) =>
      store.createThread({ id, cwd: '/project', agent: 'test', title, permissionMode: 'auto_edit', model: null, effort: null, ...extra });

    // Simulate real state left behind by v1 (migration.legacyHandoversToForkGroup = true):
    // 1) ordinary project thread titled "助手（接手）" got forkedFrom only (forkGroup & forkKind left null)
    // 2) already-grouped handoff kept forkGroup only (forkedFrom & forkKind left null)
    // 3) genuine personalRouter assistant titled "助手（接手）" kept forkedFrom only and must stay ungrouped
    // 4) custom-titled personalRouter assistant was MISTAKENLY grouped by v1 (forkGroup & forkKind set) -> must be cleared
    // 5) normal v1-migrated handoff promoted by user on v1 (forkGroup=null, forkKind=null, forkedFrom=source) -> must stay promoted
    // 6) already-grouped legacy handoff promoted by user on v1 (forkGroup=null, forkKind=null, forkedFrom=null) -> must stay promoted & backfill forkedFrom
    create('proj-root', '助手');
    create('proj-next', '助手（接手）', { forkedFrom: 'proj-root', forkGroup: null, forkKind: null });
    create('topic-root', '需求梳理');
    create('fork-child', '子方案', { forkedFrom: 'topic-root', forkGroup: 'topic-root', forkKind: 'fork' });
    create('grouped-next', '子方案（接手）', { forkedFrom: null, forkGroup: 'topic-root', forkKind: null });
    create('real-assistant-1', '助手');
    create('real-assistant-2', '助手（接手）', { forkedFrom: 'real-assistant-1', forkGroup: null, forkKind: null });
    create('custom-assistant-1', '私人管家');
    create('custom-assistant-2', '私人管家（接手）', { forkedFrom: 'custom-assistant-1', forkGroup: 'custom-assistant-1', forkKind: 'handoff' });
    store.appendEvent('custom-assistant-1', 't-router', 'turn.started', { text: '早安', personalOrigin: 'person' });
    create('promoted-root', '老需求');
    create('promoted-normal', '老需求（接手）', { forkedFrom: 'promoted-root', forkGroup: null, forkKind: null });
    create('promoted-grouped', '子方案（接手）', { forkedFrom: null, forkGroup: null, forkKind: null });
    store.saveHubSetting('personalRouter', { threadId: 'real-assistant-2', introduced: true, lastReply: null, lastReplyAt: null, retiring: ['real-assistant-1'] });
    store.close();

    const db = new DatabaseSync(join(root, 'hub.db'));
    const setHandover = db.prepare('UPDATE threads SET handover = ? WHERE id = ?');
    setHandover.run(JSON.stringify({ sourceId: 'proj-root', title: '助手', agent: 'test', mode: 'continue' }), 'proj-next');
    setHandover.run(JSON.stringify({ sourceId: 'fork-child', title: '子方案', agent: 'test', mode: 'continue' }), 'grouped-next');
    setHandover.run(JSON.stringify({ sourceId: 'real-assistant-1', title: '助手', agent: 'test', mode: 'branch' }), 'real-assistant-2');
    setHandover.run(JSON.stringify({ sourceId: 'custom-assistant-1', title: '私人管家', agent: 'test', mode: 'branch' }), 'custom-assistant-2');
    setHandover.run(JSON.stringify({ sourceId: 'promoted-root', title: '老需求', agent: 'test', mode: 'continue' }), 'promoted-normal');
    setHandover.run(JSON.stringify({ sourceId: 'fork-child', title: '子方案', agent: 'test', mode: 'continue' }), 'promoted-grouped');
    db.prepare("INSERT OR REPLACE INTO hub_settings (key, value) VALUES ('migration.legacyHandoversToForkGroup', 'true')").run();
    db.close();

    store = new Store(root);
    assert.equal(store.getThread('proj-next')?.forkedFrom, 'proj-root');
    assert.equal(store.getThread('proj-next')?.forkGroup, 'proj-root');
    assert.equal(store.getThread('proj-next')?.forkKind, 'handoff');

    assert.equal(store.getThread('grouped-next')?.forkGroup, 'topic-root');
    assert.equal(store.getThread('grouped-next')?.forkedFrom, 'fork-child');
    assert.equal(store.getThread('grouped-next')?.forkKind, 'handoff');

    assert.equal(store.getThread('real-assistant-2')?.forkedFrom, 'real-assistant-1');
    assert.equal(store.getThread('real-assistant-2')?.forkGroup, null);
    assert.equal(store.getThread('real-assistant-2')?.forkKind, null);

    // Custom-titled personal assistant that v1 mistakenly grouped must have forkGroup & forkKind cleared.
    assert.equal(store.getThread('custom-assistant-2')?.forkedFrom, 'custom-assistant-1');
    assert.equal(store.getThread('custom-assistant-2')?.forkGroup, null);
    assert.equal(store.getThread('custom-assistant-2')?.forkKind, null);

    // Both v1 user-promoted legacy handoffs must remain top-level while retaining direct lineage.
    assert.equal(store.getThread('promoted-normal')?.forkedFrom, 'promoted-root');
    assert.equal(store.getThread('promoted-normal')?.forkGroup, null);
    assert.equal(store.getThread('promoted-normal')?.forkKind, null);
    assert.equal(store.getThread('promoted-grouped')?.forkedFrom, 'fork-child');
    assert.equal(store.getThread('promoted-grouped')?.forkGroup, null);
    assert.equal(store.getThread('promoted-grouped')?.forkKind, null);

    assert.equal(store.hubSetting('migration.legacyHandoversToForkGroup', 0), 3);

    // Reopen again: stays identical and does not re-run.
    store.close();
    store = new Store(root);
    assert.equal(store.getThread('proj-next')?.forkGroup, 'proj-root');
    assert.equal(store.getThread('grouped-next')?.forkedFrom, 'fork-child');
    assert.equal(store.getThread('real-assistant-2')?.forkGroup, null);
    assert.equal(store.getThread('custom-assistant-2')?.forkGroup, null);
    assert.equal(store.getThread('custom-assistant-2')?.forkKind, null);
    assert.equal(store.getThread('promoted-normal')?.forkGroup, null);
    assert.equal(store.getThread('promoted-grouped')?.forkGroup, null);
    assert.equal(store.getThread('promoted-grouped')?.forkedFrom, 'fork-child');

    // Also verify v2 -> v3 upgrade path: even a promoted "助手（接手）" thread on v2 (marker=2) is NOT re-nested,
    // while a v2-preserved bad fork_group on a custom assistant IS cleared.
    store.close();
    const dbV2 = new DatabaseSync(join(root, 'hub.db'));
    dbV2.prepare("UPDATE threads SET fork_group = NULL, fork_kind = NULL WHERE id = 'proj-next'").run();
    dbV2.prepare("UPDATE threads SET fork_group = 'custom-assistant-1', fork_kind = 'handoff' WHERE id = 'custom-assistant-2'").run();
    dbV2.prepare("INSERT OR REPLACE INTO hub_settings (key, value) VALUES ('migration.legacyHandoversToForkGroup', '2')").run();
    dbV2.close();

    store = new Store(root);
    assert.equal(store.getThread('proj-next')?.forkGroup, null, 'v2->v3 preserves promoted project thread even if titled 助手（接手）');
    assert.equal(store.getThread('custom-assistant-2')?.forkGroup, null, 'v2->v3 clears stale fork_group left on custom assistant');
    assert.equal(store.getThread('custom-assistant-2')?.forkKind, null);
    assert.equal(store.hubSetting('migration.legacyHandoversToForkGroup', 0), 3);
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
