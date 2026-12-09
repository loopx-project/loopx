import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, mkdirSync, readdirSync, rmSync, utimesSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import {
  A2UI_CATALOG_ID,
  A2UI_COMPONENT_TYPES,
  A2UI_VERSION,
  ALLOWED_SURFACE_ACTION_IDS,
  GoalSurfaceStore,
  GoalSurfaceValidationError,
  GOAL_SURFACE_STAGES,
  nextGoalSurfaceStage,
  resolveBinding,
  resolveJsonPointer,
  synthesizeGoalSurface,
  validateA2UISurface,
  type A2UISurfaceSpec,
  type GoalSurfaceDataModel,
  type GoalSurfaceStage,
} from '../src/a2ui-goal-surface.js';

const scratch = mkdtempSync(join(tmpdir(), 'loopx-a2ui-test-'));
after(() => rmSync(scratch, { recursive: true, force: true }));

const dataModel: GoalSurfaceDataModel = {
  goal: { id: 'goal-1', title: 'Reduce risk', sinceDelta: '2 observations', stage: 'explore', kind: 'security' },
  metric: {
    label: 'Security findings', current: 3, after: 0, unit: '', target: 0,
    direction: 'lower_is_better', delta: '+2', afterDelta: '-3', freshness: 'fresh',
    history: [4, 3], watchHistory: [4, 3, 0], observedAt: '2026-12-10T00:00:00.000Z',
  },
  secondaryMetric: {
    label: 'Latency', current: 120, unit: 'ms', target: 300, direction: 'lower_is_better',
    delta: '-10', freshness: 'fresh', history: [130, 120],
  },
  evidence: [{ id: 'e1', source: 'local-probe', severity: 'high', title: 'TLS disabled', detail: 'src/client.ts:12' }],
  selectedSolutionId: 'sol-1',
  solutions: [{ id: 'sol-1', title: 'Enable verification', summary: 'Set rejectUnauthorized true', risk: 'low', scope: 'src/client.ts', recommended: true, tradeoffs: ['Small diff'] }],
  visual: {
    beforeTitle: 'Before', beforeTag: 'Current', beforeTone: 'neutral', beforeRows: [['TLS', 'off']], beforeCta: '',
    afterTitle: 'After', afterTag: 'Proposed', afterTone: 'positive', afterRows: [['TLS', 'on']], afterCta: '',
  },
  pr: { number: 7, url: 'https://github.com/acme/demo/pull/7', branch: 'loopx/proactive/x', stats: '1 file', testReport: '4 passed', testStatus: 'passed', lines: [{ t: 'add', s: 'safe' }] },
  checklist: [{ id: 'c1', text: 'Review diff', owner: 'human', done: false }],
  hypotheses: [{ id: 'h1', status: 'testing', title: 'TLS verification explains the finding', note: 'Direct source evidence' }],
  table: { headers: ['Source', 'Status'], rows: [{ cells: ['git', 'ok'] }] },
  memory: [{ id: 'm1', verdict: 'improved', text: 'Prior fix reduced findings', createdAt: '2026-12-09T00:00:00.000Z' }],
  loop: { id: 'loop-1', template: 'security', autonomyMode: 'propose', state: 'optimizing', cycleId: 'cyc-1', cycleStage: 'suggested' },
};

function baseSurface(): A2UISurfaceSpec {
  return {
    version: A2UI_VERSION,
    surfaceId: 'surface-test',
    catalogId: A2UI_CATALOG_ID,
    rootId: 'root',
    components: [
      { id: 'root', type: 'Stack', children: ['banner'] },
      { id: 'banner', type: 'StatusBanner', title: 'Hello' },
    ],
  };
}

function invalid(mutate: (surface: any) => void): unknown {
  const surface = baseSurface();
  mutate(surface);
  return surface;
}

function assertRejected(label: string, surface: unknown): void {
  const result = validateA2UISurface(surface);
  assert.equal(result.ok, false, `${label}: expected rejection`);
  if (!result.ok) assert.ok(result.errors.length > 0, `${label}: error details required`);
}

test('contract has exactly 15 components, 10 actions, and four stages', () => {
  assert.equal(A2UI_COMPONENT_TYPES.length, 15);
  assert.deepEqual([...A2UI_COMPONENT_TYPES], [
    'Stack', 'Grid', 'Section', 'StatusBanner', 'MetricCard', 'TrendChart', 'EvidenceList',
    'SolutionCompare', 'VisualBeforeAfter', 'DiffPreview', 'Checklist', 'DataTable',
    'HypothesisTree', 'MemoryList', 'ActionBar',
  ]);
  assert.equal(ALLOWED_SURFACE_ACTION_IDS.length, 10);
  assert.equal(GOAL_SURFACE_STAGES.length, 4);
  assert.ok(!ALLOWED_SURFACE_ACTION_IDS.includes('merge_pr' as any));
  assert.ok(!ALLOWED_SURFACE_ACTION_IDS.includes('auto_merge' as any));
  assert.equal(nextGoalSurfaceStage('explore'), 'decide');
  assert.equal(nextGoalSurfaceStage('watch'), 'explore');
});

test('every synthesized stage validates and every binding resolves against the DataModel', () => {
  for (const stage of GOAL_SURFACE_STAGES) {
    const model = { ...dataModel, goal: { ...dataModel.goal, stage } };
    const surface = synthesizeGoalSurface('goal-1', stage, model);
    const result = validateA2UISurface(surface);
    assert.equal(result.ok, true, `${stage}: ${result.ok ? '' : result.error}`);
    assert.equal(surface.surfaceId, `goal-goal-1-${stage}`);
    assert.doesNotMatch(JSON.stringify(surface), /merge_pr|auto_merge/);

    const visit = (value: unknown, path: string): void => {
      if (Array.isArray(value)) {
        value.forEach((item, index) => visit(item, `${path}/${index}`));
        return;
      }
      if (typeof value !== 'object' || value === null) return;
      const keys = Object.keys(value);
      if (keys.length === 1 && keys[0] === '$bind') {
        const pointer = (value as { $bind: unknown }).$bind;
        assert.equal(typeof pointer, 'string', path);
        const resolved = resolveJsonPointer(model, pointer as string);
        assert.notEqual(resolved, undefined, `${stage}: missing ${pointer}`);
        return;
      }
      for (const [key, child] of Object.entries(value)) visit(child, `${path}/${key}`);
    };
    visit(surface, stage);
  }
});

test('validator rejects malformed envelopes, graph errors, unknown components, and excessive size/depth', () => {
  assertRejected('non-object', null);
  assertRejected('version', invalid(s => { s.version = 'a2ui/9.9'; }));
  assertRejected('root id', invalid(s => { s.rootId = ''; }));
  assertRejected('components', invalid(s => { delete s.components; }));
  assertRejected('root missing', invalid(s => { s.rootId = 'absent'; }));
  assertRejected('duplicate', invalid(s => { s.components.push({ id: 'banner', type: 'StatusBanner' }); }));
  assertRejected('missing id', invalid(s => { delete s.components[1].id; }));
  assertRejected('unknown type', invalid(s => { s.components[1].type = 'MergeButton'; }));
  assertRejected('dangling child', invalid(s => { s.components[0].children = ['missing']; }));
  assertRejected('duplicate child', invalid(s => { s.components[0].children = ['banner', 'banner']; }));
  assertRejected('cycle', invalid(s => {
    s.components[1].children = ['root'];
  }));
  assertRejected('too many nodes', invalid(s => {
    s.components = [{ id: 'root', type: 'Stack' }];
    for (let i = 0; i < 128; i++) s.components.push({ id: `n${i}`, type: 'Section' });
  }));
  assertRejected('depth', invalid(s => {
    s.components = [{ id: 'root', type: 'Stack', children: ['n0'] }];
    for (let i = 0; i < 14; i++) {
      s.components.push({ id: `n${i}`, type: 'Stack', ...(i < 13 ? { children: [`n${i + 1}`] } : {}) });
    }
  }));
});

test('shared-child DAG validation is linear and still catches a deeper path through a shared node', () => {
  const layers = Array.from({ length: 11 }, (_, i) =>
    Array.from({ length: 10 }, (_, j) => `n${i}-${j}`));
  const components: any[] = [
    { id: 'root', type: 'Stack', children: layers[0] },
    ...layers.flatMap((layer, i) => layer.map(id => ({
      id,
      type: 'Stack',
      ...(layers[i + 1] ? { children: layers[i + 1] } : {}),
    }))),
  ];
  const valid = { version: 'a2ui/0.9', rootId: 'root', components };
  const result = validateA2UISurface(valid);
  assert.equal(result.ok, true, result.ok ? '' : result.error);

  const deepest = components.at(-1)!;
  deepest.children = ['deep'];
  components.push({ id: 'deep', type: 'Stack' });
  assertRejected('deep path through shared node', valid);
});

test('validator rejects disallowed actions and prototype-pollution keys/pointers', () => {
  for (const actionId of ['merge_pr', 'auto_merge', 'shell_exec', '']) {
    assertRejected(`action ${actionId}`, invalid(s => {
      s.components.push({ id: 'actions', type: 'ActionBar', actions: [{ label: 'Go', actionId }] });
      s.components[0].children.push('actions');
    }));
  }
  assertRejected('unsafe pointer', invalid(s => {
    s.components[1].title = { $bind: '/__proto__/polluted' };
  }));
  assertRejected('constructor pointer', invalid(s => {
    s.components[1].title = { $bind: '/constructor/prototype/x' };
  }));
  for (const binding of [42, null, [], 'relative', '/a~2b', '/a~']) {
    assertRejected(`invalid $bind ${JSON.stringify(binding)}`, invalid(s => {
      s.components[1].title = { $bind: binding };
    }));
  }
  assertRejected('forbidden key', invalid(s => {
    Object.defineProperty(s.components[1], '__proto__', { value: { polluted: true }, enumerable: true });
  }));
  assertRejected('props-wrapped action', invalid(s => {
    s.components.push({ id: 'actions', type: 'ActionBar', props: { actions: [{ label: 'Merge', actionId: 'merge_pr' }] } });
    s.components[0].children.push('actions');
  }));
});

test('JSON Pointer follows RFC6901, own properties, arrays, and fails closed on pollution', () => {
  const data = { 'a/b': { '~key': 42 }, list: ['zero', 'one'], safe: null };
  assert.equal(resolveJsonPointer(data, ''), data);
  assert.equal(resolveJsonPointer(data, '/a~1b/~0key'), 42);
  assert.equal(resolveJsonPointer(data, '/list/1'), 'one');
  assert.equal(resolveJsonPointer(data, '/safe'), null);
  assert.equal(resolveJsonPointer(data, '/missing'), undefined);
  assert.equal(resolveJsonPointer(data, '/list/99'), undefined);
  assert.equal(resolveJsonPointer(data, '/__proto__/x'), undefined);
  assert.equal(resolveJsonPointer(data, '/constructor'), undefined);
  assert.equal(resolveJsonPointer(data, '/a~2b'), undefined);
  assert.equal(resolveJsonPointer(data, '/a~'), undefined);
  assert.deepEqual(resolveBinding({ $bind: '/a~1b/~0key' }, data), 42);
  assert.deepEqual(resolveBinding({ literal: '/safe' }, data), { literal: '/safe' });
  assert.equal(resolveBinding('plain', data), 'plain');
});

test('override store validates on write, falls back to synthesis after corruption, and persists checklist/stage', () => {
  const dataDir = join(scratch, 'surface-store');
  const store = new GoalSurfaceStore(dataDir);
  const surface = baseSurface();
  store.putOverride('goal-../escape', 'explore', surface, 'test-agent');
  assert.throws(() => store.putOverride('goal-1', 'explore', { ...surface, rootId: 'missing' }), GoalSurfaceValidationError);

  const read = store.readOverride('goal-../escape', 'explore');
  assert.equal(read.source, 'agent_override');
  assert.equal(read.authoredBy, 'test-agent');
  assert.deepEqual(read.surface, surface);

  const root = join(dataDir, 'goal-surfaces');
  const goalDir = readdirSync(root)[0];
  writeFileSync(join(root, goalDir, 'surface-explore.json'), '{not-json');
  const corrupt = store.readOverride('goal-../escape', 'explore');
  assert.equal(corrupt.source, 'synthesized');
  assert.equal(corrupt.surface, null);
  assert.match(corrupt.validationError ?? '', /unreadable|rejected/i);

  store.setStoredStage('goal-1', 'review');
  assert.equal(store.getStoredStage('goal-1'), 'review');
  store.setChecklistItem('goal-1', 'human-merge', true);
  assert.equal(store.getChecklistState('goal-1')['human-merge'], true);
  store.setChecklistItem('goal-1', 'human-merge', false);
  assert.equal(store.getChecklistState('goal-1')['human-merge'], false);

  store.putOverride('goal-2', null, surface);
  assert.equal(store.readOverride('goal-2', 'watch').source, 'agent_override');
  assert.throws(() => store.readOverride('goal-2', 'invalid-stage' as any), /Invalid stage/);
  assert.throws(() => store.setStoredStage('goal-2', 'invalid-stage' as any), /Invalid stage/);
  store.deleteOverride('goal-2');
  assert.equal(store.readOverride('goal-2', 'watch').source, 'synthesized');
});

test('Goal state writes bound checklist items, surface bytes, and retained Goal directories', () => {
  const checklistDir = join(scratch, 'surface-checklist-limit');
  const checklistStore = new GoalSurfaceStore(checklistDir);
  for (let i = 0; i < 200; i++) checklistStore.setChecklistItem('goal-checklist', `item-${i}`, false);
  assert.equal(Object.keys(checklistStore.getChecklistState('goal-checklist')).length, 200);
  assert.throws(() => checklistStore.setChecklistItem('goal-checklist', 'item-200', true), /at most 200/);
  checklistStore.setChecklistItem('goal-checklist', 'item-0', true);
  assert.equal(checklistStore.getChecklistState('goal-checklist')['item-0'], true);
  for (const itemId of ['__proto__', 'constructor', 'prototype']) {
    assert.throws(() => checklistStore.setChecklistItem('goal-checklist', itemId, true), /item id/);
  }

  const checklistRoot = join(checklistDir, 'goal-surfaces');
  const checklistGoalDir = join(checklistRoot, readdirSync(checklistRoot)[0]);
  const storedItems = Object.fromEntries([
    ...Array.from({ length: 205 }, (_, i) => [`stored-${i}`, true]),
    ['__proto__', true],
  ]);
  writeFileSync(join(checklistGoalDir, 'checklist.json'), JSON.stringify({ items: storedItems }));
  const loaded = checklistStore.getChecklistState('goal-checklist');
  assert.equal(Object.keys(loaded).length, 200);
  assert.equal(Object.hasOwn(loaded, '__proto__'), false);

  const sizeDir = join(scratch, 'surface-size-limit');
  const sizeStore = new GoalSurfaceStore(sizeDir);
  const oversized = {
    ...baseSurface(),
    components: [
      baseSurface().components[0],
      { ...baseSurface().components[1], title: 'x'.repeat(140 * 1024) },
    ],
  };
  assert.throws(
    () => sizeStore.putOverride('goal-size', 'explore', oversized as A2UISurfaceSpec),
    /persistence limit/,
  );
  sizeStore.putOverride('goal-size', 'explore', baseSurface());
  const sizeRoot = join(sizeDir, 'goal-surfaces');
  const sizeGoalDir = join(sizeRoot, readdirSync(sizeRoot)[0]);
  writeFileSync(
    join(sizeGoalDir, 'surface-explore.json'),
    JSON.stringify({ goalId: 'goal-size', stage: 'explore', surface: oversized }),
  );
  const rejectedRead = sizeStore.readOverride('goal-size', 'explore');
  assert.equal(rejectedRead.source, 'synthesized');
  assert.equal(rejectedRead.surface, null);
  assert.match(rejectedRead.validationError ?? '', /persistence limit/);

  const lruDir = join(scratch, 'surface-lru-limit');
  const lruRoot = join(lruDir, 'goal-surfaces');
  mkdirSync(lruRoot, { recursive: true });
  for (let i = 0; i < 256; i++) mkdirSync(join(lruRoot, `old-${i}`));
  const oldest = join(lruRoot, 'old-0');
  utimesSync(oldest, new Date(0), new Date(0));
  const lruStore = new GoalSurfaceStore(lruDir);
  lruStore.setStoredStage('goal-stage-new', 'review');
  assert.equal(existsSync(oldest), false);
  assert.equal(existsSync(join(lruRoot, 'old-1')), true);
  assert.equal(readdirSync(lruRoot, { withFileTypes: true }).filter(entry => entry.isDirectory()).length, 256);

  const nextOldest = join(lruRoot, 'old-1');
  utimesSync(nextOldest, new Date(0), new Date(0));
  lruStore.setChecklistItem('goal-checklist-new', 'ready', true);
  assert.equal(existsSync(nextOldest), false);
  assert.equal(readdirSync(lruRoot, { withFileTypes: true }).filter(entry => entry.isDirectory()).length, 256);
});

test('stage-specific override wins over the global default', () => {
  const store = new GoalSurfaceStore(join(scratch, 'surface-precedence'));
  const global = baseSurface();
  const specific = { ...baseSurface(), surfaceId: 'specific' };
  store.putOverride('goal-1', null, global);
  store.putOverride('goal-1', 'decide', specific);
  assert.equal(store.readOverride('goal-1', 'decide').surface?.surfaceId, 'specific');
  assert.equal(store.readOverride('goal-1', 'watch').surface?.surfaceId, 'surface-test');
});

// Keep the stage type imported in this compile-time test module.
const stage: GoalSurfaceStage = 'explore';
assert.equal(stage, 'explore');
