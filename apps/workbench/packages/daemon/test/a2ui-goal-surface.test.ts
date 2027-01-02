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
  computeSurfaceStateHash,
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
import { deliveryChecks } from '../src/adapters/loopx/goal-progress.js';
import { ProductLoopsService } from '../src/product-loops.js';

const scratch = mkdtempSync(join(tmpdir(), 'loopx-a2ui-test-'));
const loops = new ProductLoopsService({ dataDir: scratch });
after(() => rmSync(scratch, { recursive: true, force: true }));

const dataModel: GoalSurfaceDataModel = {
  goal: { id: 'goal-1', title: 'Reduce risk', sinceDelta: '2 observations', stage: 'explore', kind: 'security' },
  metric: {
    label: 'Security findings', current: 3, after: 0, unit: '', target: 0,
    direction: 'lower_is_better', delta: '+2', afterDelta: '-3', reason: '', freshness: 'fresh',
    history: [4, 3], watchHistory: [4, 3, 0], observedAt: '2026-12-10T00:00:00.000Z',
    watch: { cycleId: 'cyc-1', beforeValue: 3, afterValue: 0, verdict: 'improved', freshness: 'fresh', observedAt: '2026-12-10T00:00:00.000Z' },
  },
  secondaryMetric: {
    label: 'Latency', current: 120, unit: 'ms', target: 300, direction: 'lower_is_better',
    delta: '-10', reason: '', freshness: 'fresh', history: [130, 120],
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

test('contract has exactly 22 components, 11 actions, and four stages', () => {
  assert.equal(A2UI_COMPONENT_TYPES.length, 22);
  assert.deepEqual([...A2UI_COMPONENT_TYPES], [
    'Stack', 'Grid', 'Section', 'StatusBanner', 'Callout', 'MetricCard', 'TrendChart', 'EvidenceList',
    'SolutionCompare', 'VisualBeforeAfter', 'DiffPreview', 'Checklist', 'DataTable',
    'HypothesisTree', 'MemoryList', 'AcceptanceTreeCard', 'VerifyTreeExplorer', 'DeliveryChecks', 'MilestoneTrack', 'ComparisonMatrix', 'InsightDeck', 'ActionBar',
  ]);
  assert.equal(ALLOWED_SURFACE_ACTION_IDS.length, 11);
  assert.ok(ALLOWED_SURFACE_ACTION_IDS.includes('regenerate_surface'));
  assert.equal(GOAL_SURFACE_STAGES.length, 4);
  assert.ok(!ALLOWED_SURFACE_ACTION_IDS.includes('merge_pr' as any));
  assert.ok(!ALLOWED_SURFACE_ACTION_IDS.includes('auto_merge' as any));
  assert.equal(nextGoalSurfaceStage('explore'), 'decide');
  assert.equal(nextGoalSurfaceStage('watch'), 'explore');
});

test('catalog validates top-level and props fields as the renderer does', () => {
  for (const wrapped of [false, true]) {
    const one = (type: string, fields: object) => ({
      version: A2UI_VERSION, rootId: 'r', components: [{ id: 'r', type, ...(wrapped ? { props: fields } : fields) }],
    });
    const action = { actionId: 'regenerate_surface', style: 'positive' };
    const title = { $bind: '/goal/title' };
    assertRejected('action style', one('ActionBar', { actions: [{ ...action, style: 'danger' }] }));
    assertRejected('misplaced action', one('Stack', { actions: [action] }));
    assertRejected('title required', one('StatusBanner', {}));
    assertRejected('callout title required', one('Callout', {}));
    assertRejected('callout with actions', one('Callout', { title, actions: [action] }));
    assertRejected('title shape', one('StatusBanner', { title: 42 }));
    for (const columns of [4, 0, '2', null]) assertRejected('grid columns', one('Grid', { columns }));
    assertRejected('unknown object', one('Section', { extra: { text: 'oops' } }));
    assertRejected('unknown array', one('MetricCard', { extra: [] }));
    for (const valid of [one('ActionBar', { actions: [action] }), one('StatusBanner', { title }), one('Callout', { title, tone: 'warning' }),
      one('Grid', { columns: 3 }), one('Section', { extra: title }), one('TrendChart', { points: [1, null] })]) {
      assert.equal(validateA2UISurface(valid).ok, true);
    }
  }
});

test('both catalogs require the exact read-only tree bindings, including in props', async () => {
  const web = await import('../../web/src/a2ui/goal-surface.js');
  assert.deepEqual(A2UI_COMPONENT_TYPES, web.A2UI_COMPONENT_TYPES);
  assert.deepEqual(ALLOWED_SURFACE_ACTION_IDS, web.ALLOWED_SURFACE_ACTION_IDS);
  for (const [type, key, path] of [
    ['DeliveryChecks', 'checks', '/deliveryChecks'],
    ['AcceptanceTreeCard', 'tree', '/acceptanceTree'], ['VerifyTreeExplorer', 'mounted', '/mountedVerifyTree'],
  ]) {
    const fields = { [key]: { $bind: path } };
    const check = (props: object, valid: boolean) => {
      const spec = { version: A2UI_VERSION, rootId: 'r', components: [{ id: 'r', type, ...props }] };
      assert.equal(validateA2UISurface(spec).ok, valid, JSON.stringify(props));
      assert.equal(web.validateA2UISurface(spec).length === 0, valid, JSON.stringify(props));
    };
    for (const wrapped of [false, true]) {
      const wrap = (value: object) => wrapped ? { props: value } : value;
      check(wrap(fields), true);
      check(wrap({ ...fields, compact: false }), type === 'AcceptanceTreeCard');
      for (const bad of [{}, { [key]: null }, { [key]: { gates: [] } }, { [key]: { $bind: '/goal' } },
        { [key]: { $bind: path, extra: true } }, { ...fields, writable: true }, { ...fields, actions: [] },
        { ...fields, compact: 'yes' }, { ...fields, compact: { $bind: '/goal' } }, { ...fields, onRunTree: 'run-tree' },
        { ...fields, children: [] }, { ...fields, unknown: { $bind: path } }]) check(wrap(bad), false);
    }
    check({ ...fields, props: { [key]: { $bind: '/goal' } } }, false);
    check({ ...fields, props: { onBindMountedPacks: true } }, false);
  }
});

test('review binds bounded Core trees and hashes structural changes independently of live samples', () => {
  const raw = {
    goal_acceptance_contract: { acceptance_tree: {
      schema_version: 'loopx_goal_acceptance_tree_v0', revision: 3, milestone_status: 'held',
      gates: Array.from({ length: 70 }, (_, i) => ({ id: 'g' + i, verdict: i === 69 ? 'failed' : 'passed' })),
      metrics: Array.from({ length: 10 }, (_, i) => ({ id: 'm' + i, history: Array.from({ length: 90 }, (_, value) => ({ value })) })),
      pending_owner_gate: { gate_id: 'gate', reason: 'Review' },
    } },
    mounted_verify_tree: { schema_version: 'mounted_verify_tree_explorer_v0', total_external_packs: 18,
      total_external_suites: 3600, unbound_external_pack_ids: Array.from({ length: 18 }, (_, i) => 'p' + i),
      external_packs: Array.from({ length: 18 }, (_, i) => ({ pack_id: 'p' + i,
        suites: Array.from({ length: 200 }, (_, j) => ({ id: 's' + j, path: 'suite/' + j })) })) },
  };
  const model = loops.buildGoalSurfaceDataModel('g', raw, 'review');
  const tree = model.acceptanceTree!;
  const mounted = model.mountedVerifyTree!;
  assert.equal(tree.gates.length, 64);
  assert.equal(tree.gates[0].id, 'g69');
  assert.equal(tree.metrics.length, 8);
  assert.equal(tree.metrics[0].history.length, 64);
  assert.equal(tree.metrics[0].history.at(-1)?.value, 89);
  assert.equal(mounted.externalPacks.length, 16);
  assert.equal(mounted.externalPacks[0].suites.length, 128);
  assert.equal(mounted.totalExternalPacks, 18);
  assert.equal(mounted.totalExternalSuites, 3600);
  assert.equal(mounted.unboundExternalPackIds.length, 16);
  const review = synthesizeGoalSurface('g', 'review', model);
  assert.equal(validateA2UISurface(review).ok, true);
  assert.deepEqual(review.components.filter(c => c.type.includes('Tree')), [
    { id: 'acceptance', type: 'AcceptanceTreeCard', tree: { $bind: '/acceptanceTree' } },
    { id: 'verify', type: 'VerifyTreeExplorer', mounted: { $bind: '/mountedVerifyTree' } },
  ]);
  for (const stage of ['explore', 'decide', 'watch'] as const) {
    assert.deepEqual(synthesizeGoalSurface('g', stage, model).components.filter(c => c.type === 'AcceptanceTreeCard' || c.type === 'VerifyTreeExplorer'),
      review.components.filter(c => c.type.includes('Tree')));
  }
  const hash = computeSurfaceStateHash('review', model);
  for (const change of [{ revision: 4 }, { milestoneStatus: 'passed' }, { pendingOwnerGate: null },
    { pendingOwnerGate: { ...tree.pendingOwnerGate!, gateId: 'another' } }]) {
    assert.notEqual(computeSurfaceStateHash('review', { ...model, acceptanceTree: { ...tree, ...change } }), hash);
  }
  assert.notEqual(computeSurfaceStateHash('review', { ...model, mountedVerifyTree: { ...mounted, totalExternalPacks: 19 } }), hash);
  tree.metrics[0].history[0].value++;
  assert.equal(computeSurfaceStateHash('review', model), hash);
});

test('review can show either tree alone and ignores a foreign nested contract', () => {
  const tree = { schema_version: 'loopx_goal_acceptance_tree_v0', revision: 1, goal_id: 'g' };
  const mounted = { schema_version: 'mounted_verify_tree_explorer_v0', public_pack: { pack_id: 'core' } };
  const types = (input: object) => {
    const model = loops.buildGoalSurfaceDataModel('g', input, 'review');
    return synthesizeGoalSurface('g', 'review', model).components.filter(c => c.type.includes('Tree')).map(c => c.type);
  };
  assert.deepEqual(types({ goal_acceptance_contract: { acceptance_tree: tree } }), ['AcceptanceTreeCard']);
  assert.deepEqual(types({ goal_acceptance_contract: { acceptance_tree: { ...tree, goal_id: 'foreign' } },
    mounted_verify_tree: mounted }), ['VerifyTreeExplorer']);
  assert.deepEqual(types({ goal_acceptance_contract: { acceptance_tree: {} }, mounted_verify_tree: {} }), []);
});

test('state hash tracks layout decisions and ignores bound readings, history and timestamps', () => {
  const hash = computeSurfaceStateHash('explore', dataModel);
  assert.match(hash, /^[0-9a-f]{16}$/);
  const tick = structuredClone(dataModel);
  Object.assign(tick.metric, { current: 19, history: [1, 2, 3], delta: '+18', observedAt: 'later' });
  tick.goal.sinceDelta = 'just now';
  tick.secondaryMetric!.current = 0;
  tick.evidence[0].observedAt = 'now';
  assert.equal(computeSurfaceStateHash('explore', tick), hash);
  assert.notEqual(computeSurfaceStateHash('review', tick), hash);
  for (const change of [
    { evidence: [{ ...dataModel.evidence[0], severity: 'medium' as const }] }, { solutions: [] },
    { selectedSolutionId: null }, { visual: undefined }, { pr: undefined }, { table: undefined },
    { secondaryMetric: undefined }, { hypotheses: [] }, { memory: [] }, { checklist: [] },
    { loop: { ...dataModel.loop!, cycleStage: 'building' } },
  ]) assert.notEqual(computeSurfaceStateHash('explore', { ...dataModel, ...change }), hash);
});

test('override revisions survive restart and reset, notifications follow successful writes only', () => {
  const dir = join(scratch, 'revisions');
  const store = new GoalSurfaceStore(dir);
  const events: string[] = [];
  const off = store.subscribe(event => events.push(event.status));
  const first = store.putOverride('g', 'watch', baseSurface());
  assert.equal(first.revision, 1);
  assert.throws(() => store.putOverride('g', 'watch', { ...baseSurface(), rootId: 'missing' }));
  assert.equal(store.getReactiveEnabled('g'), false);
  store.setReactiveEnabled('g', true);
  store.setStoredStage('g', 'watch');
  store.setChecklistItem('g', 'one', true);
  store.deleteOverride('g', 'watch');
  off();
  store.setChecklistItem('g', 'one', false);
  assert.deepEqual(events, ['ready', 'ready', 'ready', 'reset']);
  const reloaded = new GoalSurfaceStore(dir);
  assert.equal(reloaded.getReactiveEnabled('g'), true);
  assert.equal(reloaded.getReactiveEnabled('other'), false);
  assert.equal(reloaded.putOverride('g', 'watch', baseSurface()).revision, 2);
  assert.equal(reloaded.putOverride('g', 'watch', baseSurface()).revision, 3);
  assert.equal(reloaded.readOverride('g', 'watch').revision, 3);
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

test('bounded shared-child DAG validates and still catches a deeper path through a shared node', () => {
  const layers = Array.from({ length: 11 }, (_, i) =>
    Array.from({ length: 2 }, (_, j) => `n${i}-${j}`));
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

test('DAG expansion accepts 4096 rendered nodes and rejects 4097 without expanding paths', () => {
  const layers = Array.from({ length: 11 }, (_, i) => [`a${i}`, `b${i}`]);
  const spec = {
    version: A2UI_VERSION, rootId: 'root', components: [
      { id: 'root', type: 'Stack', children: [...layers[0], 'extra'] },
      ...layers.flatMap((layer, i) => layer.map(id => ({ id, type: 'Stack', children: layers[i + 1] ?? [] }))),
      { id: 'extra', type: 'Stack', children: [] as string[] },
    ],
  };
  assert.equal(validateA2UISurface(spec).ok, true, '4095 binary paths plus one leaf = 4096');
  spec.components[0].children.push('overflow');
  spec.components.push({ id: 'overflow', type: 'Stack', children: [] });
  assertRejected('4097 expanded nodes', spec);

  const wideLayers = Array.from({ length: 11 }, (_, i) => Array.from({ length: 10 }, (_, j) => `w${i}-${j}`));
  assertRejected('exponential DAG within unique-node and depth limits', {
    version: A2UI_VERSION, rootId: 'root', components: [
      { id: 'root', type: 'Stack', children: wideLayers[0] },
      ...wideLayers.flatMap((layer, i) => layer.map(id => ({ id, type: 'Stack', children: wideLayers[i + 1] ?? [] }))),
    ],
  });
});

test('validator preserves exact version, component, graph depth and JSON nesting boundaries', () => {
  assertRejected('missing version', invalid(s => { delete s.version; }));
  assertRejected('version suffix', invalid(s => { s.version = 'a2ui/0.9-extra'; }));
  assertRejected('leaf children even when empty', invalid(s => { s.components[1].children = []; }));
  const atLimit = baseSurface();
  for (let i = 0; i < 126; i++) atLimit.components.push({ id: `unused-${i}`, type: 'Stack' });
  assert.equal(validateA2UISurface(atLimit).ok, true, '128 unique components');
  const chain = (depth: number) => ({
    version: A2UI_VERSION, rootId: 'n0', components: Array.from({ length: depth }, (_, i) => ({
      id: `n${i}`, type: 'Stack', children: i + 1 < depth ? [`n${i + 1}`] : [],
    })),
  });
  assert.equal(validateA2UISurface(chain(12)).ok, true);
  assertRejected('depth 13', chain(13));
  const nested = (depth: number): unknown => {
    let value: unknown = 'leaf';
    for (let i = 0; i < depth - 1; i++) value = { nested: value };
    return { ...baseSurface(), metadata: value };
  };
  assert.equal(validateA2UISurface(nested(64)).ok, true);
  assertRejected('JSON nesting 65', nested(65));
  assertRejected('binding with sibling literal', invalid(s => { s.components[1].title = { $bind: '', literal: 'ambiguous' }; }));
  const rootBinding = baseSurface();
  rootBinding.components[1].title = { $bind: '' };
  assert.equal(validateA2UISurface(rootBinding).ok, true, 'RFC6901 document root');
});

const richCases: Array<{ type: string; field: string; pointer: string; literal: unknown; invalid: unknown[] }> = [
  {
    type: 'EvidenceList', field: 'items', pointer: '/evidence',
    literal: [{ source: 'probe', severity: 'high', title: 'Finding', detail: 'Grounded', observedAt: null, url: null }],
    invalid: [null, [{}], [{ ...dataModel.evidence[0], severity: 'critical' }],
      [{ ...dataModel.evidence[0], detail: { $bind: '/goal/title' } }], [{ ...dataModel.evidence[0], id: null }]],
  },
  {
    type: 'SolutionCompare', field: 'items', pointer: '/solutions',
    literal: [{ ...dataModel.solutions[0], visualPreviewPath: null }],
    invalid: [null, [{}], [{ ...dataModel.solutions[0], risk: 'safe' }],
      [{ ...dataModel.solutions[0], tradeoffs: [{ text: 'Small diff' }] }], [{ ...dataModel.solutions[0], recommended: null }]],
  },
  {
    type: 'VisualBeforeAfter', field: 'data', pointer: '/visual',
    literal: { ...dataModel.visual, beforeRows: [['One cell'], ['A', 'B', 'C']], beforeImageUrl: null, afterImageUrl: null },
    invalid: [{}, { ...dataModel.visual, beforeRows: [['A', 1]] }, { ...dataModel.visual, afterRows: ['not a row'] },
      { ...dataModel.visual, afterTitle: { $bind: '/goal/title' } }, { ...dataModel.visual, beforeImageUrl: 7 }],
  },
  {
    type: 'DiffPreview', field: 'pr', pointer: '/pr',
    literal: { branch: 'proposed', stats: '1 file', testReport: 'Unrun', number: null, url: null, testStatus: null,
      lines: [{ t: 'hunk', s: '@@' }, { t: 'add', s: '+safe' }, { t: 'del', s: '-unsafe' }, { t: 'ctx', s: ' context' }] },
    invalid: [{}, { ...dataModel.pr, lines: [{ t: 'remove', s: 'bad' }] }, { ...dataModel.pr, lines: [{ t: 'add', s: 7 }] },
      { ...dataModel.pr, testStatus: 'green' }, { ...dataModel.pr, number: Number.POSITIVE_INFINITY }],
  },
  {
    type: 'Checklist', field: 'items', pointer: '/checklist', literal: dataModel.checklist,
    invalid: [null, [{}], [{ ...dataModel.checklist[0], done: 'false' }], [{ ...dataModel.checklist[0], owner: null }],
      [{ ...dataModel.checklist[0], text: { $bind: '/goal/title' } }]],
  },
  {
    type: 'DataTable', field: 'table', pointer: '/table',
    literal: { headers: ['Source', 'State'], rows: [{ cells: ['probe', 'fresh'], hl: true }] },
    invalid: [{}, { headers: [7], rows: [] }, { headers: [], rows: [{ cells: ['A', 7] }] },
      { headers: [], rows: [{ cells: [], hl: null }] }, { headers: [], rows: [{ $bind: '/table/rows/0' }] }],
  },
  {
    type: 'HypothesisTree', field: 'items', pointer: '/hypotheses', literal: dataModel.hypotheses,
    invalid: [null, [{}], [{ ...dataModel.hypotheses[0], status: 'confirmed' }], [{ ...dataModel.hypotheses[0], note: [] }],
      [{ ...dataModel.hypotheses[0], title: { $bind: '/goal/title' } }]],
  },
  {
    type: 'MemoryList', field: 'items', pointer: '/memory',
    literal: [{ id: 'm1', verdict: 'inconclusive', text: 'No measurement', createdAt: null }],
    invalid: [null, [{}], [{ verdict: 'healthy', text: 'Unsupported' }], [{ verdict: 'neutral', text: 7 }],
      [{ verdict: 'neutral', text: 'Lesson', id: null }]],
  },
];

for (const rich of richCases) {
  test(`${rich.type} accepts populated literals and whole bindings; rejects malformed nested literals`, () => {
    const surfaceWith = (value: unknown, wrapped = false) => ({
      version: A2UI_VERSION, rootId: 'rich', components: [{
        id: 'rich', type: rich.type, ...(wrapped ? { props: { [rich.field]: value } } : { [rich.field]: value }),
      }],
    });
    for (const wrapped of [false, true]) {
      assert.equal(validateA2UISurface(surfaceWith(rich.literal, wrapped)).ok, true, 'populated literal');
      assert.equal(validateA2UISurface(surfaceWith({ $bind: rich.pointer }, wrapped)).ok, true, 'whole-field binding');
      assert.equal(validateA2UISurface(surfaceWith({ $bind: '' }, wrapped)).ok, true, 'root binding');
      assert.equal(validateA2UISurface(surfaceWith(undefined, wrapped)).ok, true, 'optional field');
      const empty = ['data', 'pr', 'table'].includes(rich.field) ? null : [];
      assert.equal(validateA2UISurface(surfaceWith(empty, wrapped)).ok, true, 'catalog empty value');
      for (const [index, value] of rich.invalid.entries()) {
        assertRejected(`${rich.type} malformed literal ${index}`, surfaceWith(value, wrapped));
      }
      assertRejected('nested binding is not a complete literal', surfaceWith(
        rich.field === 'items' ? [{ $bind: rich.pointer + '/0' }] : { $bind: rich.pointer, extra: true }, wrapped,
      ));
      assertRejected('malformed RFC6901 binding', surfaceWith({ $bind: '/a~2b' }, wrapped));
    }
  });
}

test('watch qualifies measured outcomes and retains current readings and history when after is absent', () => {
  for (const after of [undefined, null, Number.NaN, Number.POSITIVE_INFINITY]) {
    const model = structuredClone(dataModel);
    model.metric.after = after;
    model.metric.reason = 'No baseline yet';
    const surface = synthesizeGoalSurface('goal-1', 'watch', model);
    const banner = surface.components.find(c => c.id === 'sb') ?? surface.components.find(c => c.type === 'StatusBanner')!;
    assert.equal(banner.tone, 'neutral');
    assert.match(String(banner.title), /not been measured/);
    assert.doesNotMatch(String(banner.title), /after reflection/i);
    const metric = surface.components.find(c => c.id === 'm1')!;
    assert.deepEqual(metric.value, { $bind: '/metric/current' });
    assert.deepEqual(metric.sparkline, { $bind: '/metric/history' });
    assert.deepEqual(metric.note, { $bind: '/metric/reason' });
    assert.equal(resolveBinding(metric.value, model), 3);
    assert.deepEqual(resolveBinding(metric.sparkline, model), [4, 3]);
    assert.equal(resolveBinding(metric.note, model), 'No baseline yet');
    assert.deepEqual(surface.components.find(c => c.id === 'm2')!.note, { $bind: '/secondaryMetric/reason' });
    assert.equal(surface.components.find(c => c.id === 'trend')!.title, 'Current metric history');
  }
  for (const freshness of ['stale', 'unavailable'] as const) {
    const model = structuredClone(dataModel);
    model.metric.watch!.freshness = freshness;
    const banner = synthesizeGoalSurface('goal-1', 'watch', model).components.find(c => c.type === 'StatusBanner')!;
    assert.equal(banner.tone, 'neutral');
    assert.match(String(banner.title), /not verified by fresh telemetry/);
  }
  for (const [verdict, tone] of [['improved', 'success'], ['regressed', 'danger'], ['neutral', 'neutral'], ['inconclusive', 'neutral']] as const) {
    const model = structuredClone(dataModel);
    model.metric.watch!.verdict = verdict;
    model.memory[0].verdict = 'regressed'; // Historical memory is not the current decision owner.
    const banner = synthesizeGoalSurface('goal-1', 'watch', model).components.find(c => c.type === 'StatusBanner')!;
    assert.equal(banner.tone, tone, verdict);
  }
  const noReflection = structuredClone(dataModel);
  delete noReflection.metric.watch;
  const banner = synthesizeGoalSurface('goal-1', 'watch', noReflection).components.find(c => c.type === 'StatusBanner')!;
  assert.equal(banner.tone, 'neutral', 'historical improved memory does not prove current reflection');
  assert.match(String(banner.title), /not attributed to the current cycle/);
});

test('watch requires current cycle lineage and ignores historical memory order', () => {
  const unowned: Array<[string, (model: GoalSurfaceDataModel) => void]> = [
    ['missing reflection', model => { delete model.metric.watch; }],
    ['other cycle', model => { model.metric.watch!.cycleId = 'old-cycle'; }],
    ['missing loop', model => { model.loop = null; }],
    ['missing current cycle', model => { model.loop!.cycleId = null; }],
    ['different after reading', model => { model.metric.watch!.afterValue = 1; }],
    ['missing reflection reading', model => { model.metric.watch!.afterValue = null; }],
    ['non-finite reflection reading', model => { model.metric.watch!.afterValue = Number.NaN; }],
  ];
  for (const [label, mutate] of unowned) {
    const model = structuredClone(dataModel);
    mutate(model);
    const surface = synthesizeGoalSurface('goal-1', 'watch', model);
    const banner = surface.components.find(c => c.type === 'StatusBanner')!;
    assert.equal(banner.tone, 'neutral', label);
    assert.match(String(banner.title), /not attributed to the current cycle/, label);
    assert.deepEqual(surface.components.find(c => c.id === 'm1')!.value, { $bind: '/metric/current' }, label);
    assert.deepEqual(surface.components.find(c => c.id === 'trend')!.points, { $bind: '/metric/history' }, label);
  }
  for (const beforeValue of [null, Number.NaN, Number.POSITIVE_INFINITY]) {
    const model = structuredClone(dataModel);
    model.metric.watch!.beforeValue = beforeValue;
    const banner = synthesizeGoalSurface('goal-1', 'watch', model).components.find(c => c.type === 'StatusBanner')!;
    assert.equal(banner.tone, 'neutral', 'missing baseline cannot claim improvement');
    assert.match(String(banner.title), /remains unverified/);
  }
  const conflictingHistory = [
    { ...dataModel.memory[0], id: 'historical-regression', verdict: 'regressed' as const },
    ...dataModel.memory,
  ];
  for (const memory of [[], conflictingHistory, [...conflictingHistory].reverse()]) {
    const model = structuredClone(dataModel);
    model.memory = structuredClone(memory);
    const surface = synthesizeGoalSurface('goal-1', 'watch', model);
    assert.equal(surface.components.find(c => c.type === 'StatusBanner')!.tone, 'success');
    assert.deepEqual(surface.components.find(c => c.id === 'm1')!.value, { $bind: '/metric/after' });
  }
  const unavailable = structuredClone(dataModel);
  unavailable.metric.watch!.freshness = 'unavailable';
  const surface = synthesizeGoalSurface('goal-1', 'watch', unavailable);
  assert.equal(surface.components.find(c => c.type === 'StatusBanner')!.tone, 'neutral');
  assert.deepEqual(surface.components.find(c => c.id === 'm1')!.value, { $bind: '/metric/current' });
  assert.equal(surface.components.find(c => c.id === 'trend')!.title, 'Current metric history');
});

test('watch qualification uses reflection freshness independently of current metric freshness', () => {
  for (const currentFreshness of ['fresh', 'stale', 'unavailable'] as const) {
    for (const reflectionFreshness of ['fresh', 'stale', 'unavailable'] as const) {
      const model = structuredClone(dataModel);
      model.metric.freshness = currentFreshness;
      model.metric.observedAt = '2026-12-11T00:00:00.000Z';
      model.metric.watch!.freshness = reflectionFreshness;
      model.metric.watch!.observedAt = '2026-12-10T00:00:00.000Z';
      const surface = synthesizeGoalSurface('goal-1', 'watch', model);
      const banner = surface.components.find(c => c.type === 'StatusBanner')!;
      const card = surface.components.find(c => c.id === 'm1')!;
      const label = `${currentFreshness} current / ${reflectionFreshness} reflection`;
      assert.equal(banner.tone, reflectionFreshness === 'fresh' ? 'success' : 'neutral', label);
      assert.deepEqual(card.value, { $bind: reflectionFreshness === 'unavailable' ? '/metric/current' : '/metric/after' }, label);
      assert.deepEqual(card.freshness, { $bind: reflectionFreshness === 'unavailable' ? '/metric/freshness' : '/metric/watch/freshness' }, label);
      if (reflectionFreshness !== 'fresh') assert.match(String(banner.title), /not verified by fresh telemetry/, label);
      assert.equal(resolveJsonPointer(model, '/metric/watch/observedAt'), '2026-12-10T00:00:00.000Z', label);
      assert.equal(resolveJsonPointer(model, '/metric/observedAt'), '2026-12-11T00:00:00.000Z', label);
    }
  }
  const legacy = structuredClone(dataModel);
  delete (legacy.metric.watch as unknown as Record<string, unknown>).freshness;
  const surface = synthesizeGoalSurface('goal-1', 'watch', legacy);
  assert.equal(surface.components.find(c => c.type === 'StatusBanner')!.tone, 'neutral', 'missing reflection freshness fails closed');
  assert.deepEqual(surface.components.find(c => c.id === 'm1')!.value, { $bind: '/metric/current' });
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
  for (const index of ['length', '-1', '01', '1.0', '1e0', '+1', '9007199254740992']) {
    assert.equal(resolveJsonPointer(data, `/list/${index}`), undefined, `non-canonical array index ${index}`);
  }
  assert.equal(resolveBinding({ $bind: '/list/1', extra: true }, data), undefined);
  const sparse = new Array<string>(1);
  Object.setPrototypeOf(sparse, { 0: 'inherited' });
  assert.equal(resolveJsonPointer({ sparse }, '/sparse/0'), undefined, 'array holes never read inherited indices');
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
      { id: 'banner', type: 'Section', title: 'x'.repeat(140 * 1024) },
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

test('briefing fields, live metric bindings and banner tones have identical closed schemas on both ends', async () => {
  const web = await import('../../web/src/a2ui/goal-surface.js');
  const check = (type: string, fields: object, ok: boolean) => {
    for (const props of [fields, { props: fields }]) {
      const surface = { version: A2UI_VERSION, rootId: 'r', components: [{ id: 'r', type, ...props }] };
      assert.equal(validateA2UISurface(surface).ok, ok, JSON.stringify(surface));
      assert.equal(web.validateA2UISurface(surface).length === 0, ok, JSON.stringify(surface));
    }
  };
  const title = '发布进度';
  const milestone = { id: 'a', title, status: 'done', summary: 'Ready', badge: 'PR #42', ref: '#42' };
  const row = { label: 'P95', cells: ['36', '12'], highlight: 'positive', badge: '−67%' };
  const insight = { kind: 'decision', title, detail: 'Review first', actionPrompt: 'Discuss #42', actionLabel: 'Discuss' };
  const bind = { $bind: '/goal/title' };
  for (const type of ['Callout', 'StatusBanner']) {
    for (const tone of ['neutral', 'info', 'success', 'warning', 'danger']) check(type, { title, subtitle: 'Ready', tone }, true);
    for (const tone of ['bad', 'warn', 'positive', 1]) check(type, { title, tone }, false);
    check(type, { title: bind, subtitle: bind }, true);
    check(type, { title, subtitle: 'x'.repeat(500) }, false);
    check(type, { title: '<script>bad()</script>' }, false);
  }
  // A binding in a singular child field renders an empty disclosure and hides the checks.
  for (const type of ['Stack', 'Grid', 'Section']) {
    check(type, { child: { $bind: '/deliveryChecks' } }, false);
    check(type, { child: 'checks' }, false);
  }
  check('MetricCard', { value: { $bind: '/executionTasks/failed' } }, true);
  for (const fields of [{}, { value: 8 }, { value: null }, { value: { $bind: '/metric/current', fallback: 8 } }]) {
    check('MetricCard', fields, false);
  }
  check('MilestoneTrack', { title: bind, subtitle: title, items: ['done', 'active', 'blocked', 'pending'].map(status => ({ ...milestone, status })) }, true);
  check('ComparisonMatrix', { title, columns: ['Before', 'After'], rows: [row] }, true);
  check('ComparisonMatrix', { title, columns: ['Name', 'Before', 'After'], rows: [row] }, true);
  check('InsightDeck', { title, items: ['risk', 'decision', 'conclusion'].map(kind => ({ ...insight, kind })) }, true);
  for (const item of [{ ...milestone, status: 'ok' }, { ...milestone, title: ' ' }, { ...milestone, ref: 'javascript:alert(1)' },
    { ...milestone, badge: 'a'.repeat(200) }, { ...milestone, summary: '<img src=x>' }, { ...milestone, actions: [] }]) {
    check('MilestoneTrack', { title, items: [item] }, false);
  }
  for (const fields of [{ columns: ['A'] }, { columns: Array(5).fill('A') }, { columns: ['A', 1] },
    { rows: Array(9).fill(row) }, { rows: [] }, { rows: [{ ...row, highlight: 'bad' }] },
    { rows: [{ ...row, cells: [] }] }, { rows: [{ ...row, cells: ['1', '2', '3'] }] },
    { rows: [row, { ...row, cells: ['one'] }] }, { rows: [{ ...row, cells: [bind] }] }]) {
    check('ComparisonMatrix', { title, columns: ['Before', 'After'], rows: [row], ...fields }, false);
  }
  for (const item of [{ kind: 'decision', title, actionLabel: 'Discuss' }, { ...insight, kind: 'todo' }, { ...insight, actionPrompt: bind }, { ...insight, actionId: 'start_build' },
    { ...insight, detail: '<svg onload=run()>' }, { ...insight, actionPrompt: 'x'.repeat(500) }]) {
    check('InsightDeck', { title, items: [item] }, false);
  }
  for (const [type, item, max] of [['MilestoneTrack', milestone, 8], ['InsightDeck', insight, 5]] as const) {
    check(type, { title, items: Array(max).fill(item) }, true);
    for (const items of [[], Array(max + 1).fill(item), bind, [null]]) check(type, { title, items }, false);
    check(type, { title, items: [item], onClick: 'run' }, false);
    check(type, { title, items: [item], props: { items: [] } }, false);
  }
});

test('watch surface includes actionable reflection controls and surfaces replanning callouts when off target', () => {
  const improved = synthesizeGoalSurface('goal-1', 'watch', structuredClone(dataModel));
  assert.equal(validateA2UISurface(improved).ok, true);
  assert.equal(improved.components.some(c => c.id === 'replan'), false, 'improved watch needs no replanning warning');
  const improvedActions = improved.components.find(c => c.type === 'ActionBar')?.actions?.map(a => a.actionId);
  assert.deepEqual(improvedActions, ['refresh_reflect', 'pause_loop']);

  const pausedModel = structuredClone(dataModel);
  pausedModel.loop!.state = 'paused';
  const paused = synthesizeGoalSurface('goal-1', 'watch', pausedModel);
  assert.deepEqual(paused.components.find(c => c.type === 'ActionBar')?.actions?.map(a => a.actionId), ['refresh_reflect', 'resume_loop']);

  for (const [verdict, expectedTone] of [['regressed', 'danger'], ['neutral', 'warning'], ['inconclusive', 'warning']] as const) {
    const model = structuredClone(dataModel);
    model.metric.watch!.verdict = verdict;
    const surface = synthesizeGoalSurface('goal-1', 'watch', model);
    assert.equal(validateA2UISurface(surface).ok, true, verdict);
    const replan = surface.components.find(c => c.id === 'replan');
    assert.ok(replan && replan.type === 'Callout', `${verdict} renders a replanning Callout`);
    assert.equal(replan.tone, expectedTone, verdict);
    assert.deepEqual(
      surface.components.find(c => c.type === 'ActionBar')?.actions?.map(a => a.actionId),
      ['refresh_reflect', 'run_probe', 'pause_loop'],
      verdict,
    );
  }
  const degraded = structuredClone(dataModel);
  delete degraded.metric.watch;
  degraded.loop!.state = 'degraded';
  degraded.loop!.cycleId = 'cyc-followup';
  const degradedSurface = synthesizeGoalSurface('goal-1', 'watch', degraded);
  assert.equal(validateA2UISurface(degradedSurface).ok, true);
  assert.equal(degradedSurface.components.find(c => c.type === 'StatusBanner')?.tone, 'neutral');
  const degradedReplan = degradedSurface.components.find(c => c.id === 'replan');
  assert.ok(degradedReplan && degradedReplan.type === 'Callout' && degradedReplan.tone === 'danger');
  assert.deepEqual(
    degradedSurface.components.find(c => c.type === 'ActionBar')?.actions?.map(a => a.actionId),
    ['refresh_reflect', 'run_probe', 'pause_loop'],
  );

  // Routine decide/review prompts must not reuse the red danger error tone even when high evidence exists.
  const highEv = structuredClone(dataModel);
  highEv.evidence = [{ id: 'ev-h', source: 'probe', severity: 'high', title: 'High finding', detail: 'd' }];
  assert.equal(synthesizeGoalSurface('goal-1', 'explore', highEv).components.find(c => c.type === 'StatusBanner')?.tone, 'danger');
  assert.equal(synthesizeGoalSurface('goal-1', 'decide', highEv).components.find(c => c.type === 'StatusBanner')?.tone, 'warning');
  assert.equal(synthesizeGoalSurface('goal-1', 'review', highEv).components.find(c => c.type === 'StatusBanner')?.tone, 'info');
});

test('deliveryChecks emits deferred, dependency edges, and https-only links matching web DataModel validation', async () => {
  const web = await import('../../web/src/a2ui/goal-surface.js');
  const checks = deliveryChecks([
    {
      todo_id: 'u-1',
      role: 'user',
      priority: 'p1',
      text: '[P1] Review options https://gist.github.com/alice/deadbeef javascript:alert(1) http://insecure.example/x',
      status: 'open',
      blocks: ['a-2'],
      successor_todo_ids: ['a-3'],
      unblocks_todo_id: 'a-2',
    },
    {
      todo_id: 'a-2',
      role: 'agent',
      text: 'Slice 3b rollout (file:///tmp/secret)',
      status: 'deferred',
      resume_when: 'todo_done:u-1',
      blocked_by: ['u-1', 'a-pr'],
    },
    {
      todo_id: 'a-pr',
      role: 'agent',
      text: 'Ship PR `https://github.com/acme/loopx/pull/12145` and data:text/html,bad https://example.com/' + '中'.repeat(60),
      status: 'awaiting_review',
    },
    {
      todo_id: 'a-done',
      role: 'agent',
      text: 'Base schema done',
      status: 'done',
    },
  ], []);

  const decision = checks.find(item => item.id === 'u-1')!;
  const deferred = checks.find(item => item.id === 'a-2')!;
  const pr = checks.find(item => item.id === 'a-pr')!;

  assert.equal(decision.role, 'user');
  assert.equal(decision.priority, 'P1');
  assert.deepEqual(decision.blocks, ['a-2', 'a-3']);
  assert.ok(!decision.title.includes('https://'));
  assert.deepEqual(decision.links, [{ kind: 'gist', label: 'Gist', href: 'https://gist.github.com/alice/deadbeef' }]);

  assert.equal(deferred.group, 'deferred');
  assert.deepEqual(deferred.dependsOn, ['u-1', 'a-pr']);

  assert.equal(pr.group, 'awaitingReview');
  assert.ok(!pr.title.includes('https://'));
  assert.deepEqual(pr.links, [{ kind: 'pr', label: '#12145', href: 'https://github.com/acme/loopx/pull/12145' }]);

  assert.equal(checks.filter(item => item.group === 'completed').length, 1);

  const validModel = { goal: { id: 'goal-1', title: 'Demo' }, deliveryChecks: checks };
  assert.deepEqual(web.validateGoalSurfaceDataModel(validModel, 'goal-1'), []);

  // Backward compatibility: legacy rows without optional fields still validate cleanly.
  const legacyModel = {
    goal: { id: 'goal-1', title: 'Demo' },
    deliveryChecks: [{ id: 'old-1', title: 'Legacy check', source: 'core', group: 'completed' }],
  };
  assert.deepEqual(web.validateGoalSurfaceDataModel(legacyModel, 'goal-1'), []);

  // Unsafe URLs fail closed in DataModel validation.
  const unsafeModel = {
    goal: { id: 'goal-1', title: 'Demo' },
    deliveryChecks: [{
      id: 'bad-1',
      title: 'Unsafe',
      source: 'core',
      group: 'other',
      links: [{ kind: 'url', label: 'Bad', href: 'javascript:alert(1)' }],
    }],
  };
  assert.ok(web.validateGoalSurfaceDataModel(unsafeModel, 'goal-1').length > 0);
});

test('InsightDeck validates declarative decision todoId/options and rejects unsafe URLs, duplicates, or non-decision options', () => {
  const validSurface = {
    version: A2UI_VERSION,
    catalogId: A2UI_CATALOG_ID,
    surfaceId: 'goal-g-explore',
    rootId: 'r',
    components: [
      { id: 'r', type: 'Stack', children: ['i'] },
      {
        id: 'i',
        type: 'InsightDeck',
        title: '待决策',
        items: [{
          kind: 'decision',
          title: '选择 Solutions 布局',
          detail: '选择后可解锁 Slice 3b。',
          actionLabel: '选择方案',
          todoId: 'todo_solutions_layout',
          options: [
            { id: 'A', label: '方案 A：紧凑单行', summary: '信息密度平衡', recommended: true, tradeoffs: ['首屏简洁'], previewUrl: 'https://example.com/preview-a' },
            { id: 'B', label: '方案 B：卡片网格', summary: '对比直观', tradeoffs: ['纵向略长'] },
          ],
        }],
      },
    ],
  };
  assert.equal(validateA2UISurface(validSurface).ok, true);

  // Reject unsafe javascript: previewUrl
  const unsafeUrl = structuredClone(validSurface);
  unsafeUrl.components[1].items[0].options[0].previewUrl = 'javascript:alert(1)';
  assert.equal(validateA2UISurface(unsafeUrl).ok, false);

  // Reject credentialed http(s) previewUrl
  const credentialedUrl = structuredClone(validSurface);
  credentialedUrl.components[1].items[0].options[0].previewUrl = 'https://user:pass@example.com/preview-a';
  assert.equal(validateA2UISurface(credentialedUrl).ok, false);

  // Reject duplicate option IDs
  const dupId = structuredClone(validSurface);
  dupId.components[1].items[0].options[1].id = 'A';
  assert.equal(validateA2UISurface(dupId).ok, false);

  // Reject options/todoId on non-decision insight kinds
  const wrongKind = structuredClone(validSurface);
  wrongKind.components[1].items[0].kind = 'risk';
  assert.equal(validateA2UISurface(wrongKind).ok, false);
});
