import { test, type TestContext } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import * as React from 'react';
import { act, create, type ReactTestRenderer, type ReactTestRendererJSON, type ReactTestRendererNode } from 'react-test-renderer';
import { deliveryChecks } from '../../daemon/src/adapters/loopx/goal-progress';
import { projectSurfaceTrees } from '../../daemon/src/a2ui-verify-tree';
import { Api, ApiError } from '../src/api';
import type { ReactTestInstance } from 'react-test-renderer';
import {
  A2UI_CATALOG_ID, A2UI_VERSION, CATALOG_SPEC, GOAL_SURFACE_MODE_KEY, GOAL_SURFACE_STAGES, MAX_SURFACE_COMPONENTS,
  bind, catalogDescription, catalogRoleLabel, classifyWorktreeTask, computeChartScale, describeSurfaceAction, describeSurfaceIssue, formatMetricDelta, historyTailState, localizeSynthesizedText, measuredSamples, metricReadingState, metricTrendTone,
  nextGoalSurfaceStage, parseStitchLoop, parseStitchLoops, readGoalSurfaceAction, readGoalSurfaceChangedEvent, readGoalSurfaceDocument, readGoalSurfaceMode, resolveBinding,
  resolveJsonPointer, stageFromCycleStage, synthesizeLocalGoalSurface, validateA2UISurface, validateGoalSurfaceDataModel, writeGoalSurfaceMode,
  type A2UIComponent, type A2UIIssueCode, type A2UISurfaceSpec, type A2UIValidationIssue, type GoalSurfaceDocument,
  type GoalSurfaceChangedEvent, type GoalSurfaceLoopState, type GoalSurfaceMetric, type GoalSurfaceStage, type StitchLoop,
} from '../src/a2ui/goal-surface';
import {
  GOAL_VIEW_CHECKPOINT_KEY, acknowledgeGoalViewChanges, buildGoalViewCheckpoint, diffSinceLastView, readGoalViewCheckpoint, writeGoalViewCheckpoint,
} from '../src/a2ui/since-last-view';
import GoalSurfaceRenderer, { GoalSurfaceCanvas } from '../src/components/GoalSurfaceRenderer';
import { GoalSurfaceInspector, type GoalSurfaceInspectorScope } from '../src/components/GoalSurfaceInspector';
import { SurfaceNode, type SurfaceContext } from '../src/components/GoalSurfaceCatalog';
import { GoalDetails } from '../src/components/GoalDetails';
import { GoalHome } from '../src/components/GoalHome';
import { GoalItemActions } from '../src/components/GoalItemActions';
import { GoalSurfaceOverview } from '../src/components/GoalSurfaceOverview';
import { IconSparkle } from '../src/components/icons';
import { DemoApi, DemoError } from '../src/demo/DemoApi';
import { demoData } from '../src/demo/data';
import { setLocale, t } from '../src/i18n';
import type { AcceptanceTreeView } from '../src/loopx/acceptance';
import type { LoopxGoalDetail } from '../src/loopx/goal-detail';
import type { LoopxGoal } from '../src/loopx/status';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));

const spec = (components: A2UIComponent[], rootId = 'root'): A2UISurfaceSpec => ({
  version: A2UI_VERSION, surfaceId: 'test-surface', catalogId: A2UI_CATALOG_ID, rootId, components,
});
const codes = (surface: unknown) => validateA2UISurface(surface).map(issue => issue.code);
const valid = (): A2UISurfaceSpec => spec([
  { id: 'root', type: 'Stack', children: ['banner', 'grid', 'actions'] },
  { id: 'banner', type: 'StatusBanner', tone: 'info', title: bind('/goal/title') },
  { id: 'grid', type: 'Grid', columns: 2, children: ['metric'] },
  { id: 'metric', type: 'MetricCard', label: 'Conversion', value: bind('/metric/current') },
  { id: 'actions', type: 'ActionBar', actions: [{ actionId: 'advance_stage', style: 'primary' }] },
]);
const issue = (code: A2UIIssueCode, detail?: string): A2UIValidationIssue => ({ code, path: `/components/0/${code}`, detail });

test('the validator accepts a well-formed tree and refuses everything outside the catalog', () => {
  assert.deepEqual(validateA2UISurface(valid()), []);
  const refuses = (surface: unknown, code: A2UIIssueCode) =>
    assert.ok(codes(surface).includes(code), `${code} should be refused, got ${codes(surface).join(', ') || 'nothing'}`);
  // A component type the catalog does not have is refused before anything can be drawn.
  refuses(spec([{ id: 'root', type: 'Stack', children: ['frame'] }, { id: 'frame', type: 'Iframe', src: 'https://example.com' } as unknown as A2UIComponent]), 'unknown_type');
  refuses(spec([{ id: 'root', type: 'Stack', children: ['root'] }]), 'cycle');
  refuses(spec([{ id: 'a', type: 'Stack', children: ['b'] }, { id: 'b', type: 'Section', children: ['a'] }], 'a'), 'cycle');
  // The cycle is named even when nothing reaches it from the root.
  refuses(spec([{ id: 'root', type: 'Stack' }, { id: 'a', type: 'Stack', children: ['b'] }, { id: 'b', type: 'Stack', children: ['a'] }]), 'cycle');
  const { rootId: _rootId, ...withoutRoot } = valid();
  refuses(withoutRoot, 'root_missing');
  refuses({ ...valid(), rootId: '' }, 'root_missing');
  refuses({ ...valid(), rootId: 'nowhere' }, 'root_unknown');
  refuses(spec([{ id: 'root', type: 'ActionBar', actions: [{ actionId: 'merge_pr' as never }] }]), 'action_not_allowed');
  // The action is read from a literal: data cannot choose it either.
  refuses(spec([{ id: 'root', type: 'ActionBar', actions: [{ actionId: bind('/goal/action') as never }] }]), 'action_not_allowed');
  refuses(spec([{ id: 'root', type: 'Callout', title: 'Notice', actions: [{ actionId: 'reset_surface' }] } as A2UIComponent]), 'field_shape');
  assert.deepEqual(validateA2UISurface(spec([{ id: 'root', type: 'Stack', children: ['a', 'b'] }, { id: 'a', type: 'Stack', children: ['b'] }, { id: 'b', type: 'MetricCard', value: bind('/metric/current') }])), [], 'a shared child is a legal DAG');
  refuses(spec([{ id: 'root', type: 'Stack' }, { id: 'root', type: 'MetricCard', value: bind('/metric/current') }]), 'duplicate_id');
  refuses(spec([{ id: 'root', type: 'Stack', children: ['ghost'] }]), 'child_dangling');
  refuses({ ...valid(), version: 'a2ui/0.8' }, 'version_unsupported');
  refuses({ ...valid(), catalogId: 'someone-elses-catalog' }, 'catalog_unsupported');
  refuses(spec([{ id: 'root', type: 'Stack', children: [3 as unknown as string] }]), 'field_shape');
  refuses(spec([{ id: 'root', type: 'Grid', columns: 0 as unknown as 2 }]), 'field_shape');
  refuses(spec([{ id: 'root', type: 'Grid', columns: 4 as unknown as 2 }]), 'field_shape');
  // What the daemon's own layouts write: a grid of one, and its two button styles.
  assert.deepEqual(validateA2UISurface(spec([{ id: 'root', type: 'Grid', columns: 1, children: ['a'] }, { id: 'a', type: 'ActionBar', actions: [{ label: 'Run probe', actionId: 'run_probe', style: 'secondary' }, { label: 'On', actionId: 'advance_stage', style: 'positive' }] }])), []);
  refuses(spec([{ id: '', type: 'Stack' }]), 'component_shape');
  refuses(spec(['Stack' as unknown as A2UIComponent]), 'component_shape');
  refuses(spec(Array.from({ length: MAX_SURFACE_COMPONENTS + 1 }, (_, index) => ({ id: `c${index}`, type: 'Stack' }) as A2UIComponent)), 'too_many_components');
  for (const shape of [null, 'a string', 7, [], undefined]) refuses(shape, 'not_object');
  refuses({}, 'components_missing');
  refuses({ components: 'none' }, 'components_missing');
});

test('a pointer never reaches a prototype, and reads only what the document itself owns', () => {
  const data = { metric: { current: 4.16, label: 'Conversion' }, list: [1, 2], 'a/b': { '~': 'escaped' } };
  assert.equal(resolveJsonPointer(data, '/metric/current'), 4.16);
  assert.equal(resolveJsonPointer(data, '/list/1'), 2);
  assert.equal(resolveJsonPointer(data, '/a~1b/~0'), 'escaped');
  for (const pointer of ['/__proto__', '/__proto__/polluted', '/constructor', '/constructor/prototype/polluted', '/metric/constructor', 'metric', 'metric/current', '/list/-', '/missing']) {
    assert.equal(resolveJsonPointer(data, pointer), undefined, pointer);
  }
  assert.equal(resolveJsonPointer(data, ''), data, 'the empty pointer addresses the document root');
  for (const pointer of ['/a~2b', '/a~', '/list/length', '/list/01', '/list/+1', '/list/1.0']) {
    assert.equal(resolveJsonPointer(data, pointer), undefined, pointer);
  }
  const longKey = 'a'.repeat(600);
  assert.equal(resolveJsonPointer({ [longKey]: 0 }, `/${longKey}`), 0, 'RFC6901 has no separate pointer length limit');
  assert.ok(codes(spec([{ id: 'root', type: 'MetricCard', value: { $bind: '/metric/current', extra: true } as never }])).includes('binding_unsafe'));
  for (const pointer of ['/a~2b', '/a~']) assert.ok(codes(spec([{ id: 'root', type: 'StatusBanner', title: bind(pointer) }])).includes('binding_unsafe'));
  assert.deepEqual(validateA2UISurface(spec([{ id: 'root', type: 'StatusBanner', title: bind('') }])), []);
  assert.equal(({} as { polluted?: unknown }).polluted, undefined);
  assert.equal(resolveBinding(3, data), 3);
  assert.equal(resolveBinding('words', data), 'words');
  assert.equal(resolveBinding(bind('/metric/current'), data), 4.16);
  assert.equal(resolveBinding(bind('/__proto__/polluted'), data), undefined);
  assert.equal(resolveBinding(undefined, data), undefined);
  // A stored layout that binds an unsafe pointer is refused outright, and says which one.
  const unsafe = spec([{ id: 'root', type: 'MetricCard', value: { $bind: '/constructor/prototype/polluted' } }]);
  assert.deepEqual(validateA2UISurface(unsafe), [{ code: 'binding_unsafe', path: '/components/0/value', detail: '/constructor/prototype/polluted' }]);
  for (const pointer of ['/__proto__', '/a/__proto__/b', '/a/b/constructor']) {
    assert.ok(codes(spec([{ id: 'root', type: 'StatusBanner', title: { $bind: pointer } }])).includes('binding_unsafe'), pointer);
  }
});

const canvas = ({ fallback = null, ...props }: Omit<Parameters<typeof GoalSurfaceCanvas>[0], 'fallback'> & { fallback?: React.ReactNode }) => React.createElement(GoalSurfaceCanvas, { ...props, fallback });
const details = (props: React.ComponentProps<typeof GoalDetails>) => React.createElement(GoalDetails, props);
/** Renders inside `act`, and unmounts everything rendered once the test is over. */
const renderers: ReactTestRenderer[] = [];
const render = async (element: React.ReactElement): Promise<ReactTestRenderer> => {
  let renderer!: ReactTestRenderer;
  await act(async () => { renderer = create(element); });
  renderers.push(renderer);
  return renderer;
};
const unmountAll = async () => { for (const renderer of renderers.splice(0)) await act(async () => renderer.unmount()); };
type Rendered = ReactTestRendererJSON | ReactTestRendererNode | readonly ReactTestRendererNode[] | null;
/** Everything a rendered tree says, as one string. */
const words = (node: Rendered): string => {
  if (typeof node === 'string') return node;
  if (Array.isArray(node)) return node.map((item: Rendered) => words(item)).join('');
  return node && 'children' in node ? (node.children ?? []).map((item: Rendered) => words(item)).join('') : '';
};
const context = (data: unknown, run: SurfaceContext['run'] = () => {}): SurfaceContext =>
  ({ data: data as SurfaceContext['data'], writable: true, busy: false, busyAction: null, run });
const metric = (fields: Partial<GoalSurfaceMetric> = {}): GoalSurfaceMetric => ({
  label: 'Image error rate', current: 0.21, unit: '%', target: 0.2, direction: 'lower_is_better', delta: '-0.03pp',
  freshness: 'fresh', history: [0.31, 0.27, 0.24, 0.21], ...fields,
});
const dataModel = (reading: Partial<GoalSurfaceMetric>) => ({ goal: { id: 'g', title: 'Keep the error rate low' }, metric: metric(reading) });
/** Bypass the product gate only to exercise the catalog's last-resort numeric defenses. */
const directMetric = (data: unknown) => {
  const surface = metricSurface();
  return React.createElement(SurfaceNode, { id: surface.rootId, components: new Map(surface.components.map(component => [component.id, component])), ctx: context(data) });
};
const metricSurface = () => spec([{
  id: 'm', type: 'MetricCard', label: bind('/metric/label'), value: bind('/metric/current'), unit: bind('/metric/unit'), target: bind('/metric/target'),
  direction: bind('/metric/direction'), freshness: bind('/metric/freshness'), sparkline: bind('/metric/history'), note: bind('/metric/reason'),
}], 'm');

test('a metric with no reading says so, and is never drawn as a zero', async () => {
  const outages: Array<Partial<GoalSurfaceMetric>> = [
    { current: null, freshness: 'unavailable' },
    // A zero from a source that is down is not a reading either.
    { current: 0, freshness: 'unavailable' },
    { current: undefined, freshness: 'fresh' },
    { current: Number.NaN, freshness: 'fresh' },
    { current: Infinity, freshness: 'fresh' },
    { current: -Infinity, freshness: 'fresh' },
  ];
  for (const outage of outages) {
    const data = dataModel({ ...outage, history: [0.31, 0.27, null, null], reason: 'The probe could not reach its source.' });
    const validJson = outage.current === null || (typeof outage.current === 'number' && Number.isFinite(outage.current));
    if (!validJson) {
      assert.ok(validateGoalSurfaceDataModel(data).length > 0);
      const rejected = await render(canvas({ surface: metricSurface(), ctx: context(data), fallback: React.createElement('p', { className: 'bad-data' }, 'rejected') }));
      assert.equal(rejected.root.findAll(child => child.props.className === 'bad-data').length, 1);
      assert.equal(rejected.root.findAll(child => child.props.className === 'gs-canvas').length, 0);
    }
    const renderer = await render(validJson ? canvas({ surface: metricSurface(), ctx: context(data) }) : directMetric(data));
    const json = JSON.stringify(renderer.toJSON());
    const text = words(renderer.toJSON());
    assert.match(json, /"data-state":"unavailable"/, JSON.stringify(outage));
    assert.equal(renderer.root.findAll(child => child.props.className === 'gs-metric-num').length, 0, `a value is drawn for ${JSON.stringify(outage)}`);
    assert.equal(renderer.root.findAll(child => typeof child.props.className === 'string' && child.props.className.includes('gs-metric-none')).length, 1);
    assert.match(text, /—/);
    assert.match(text, new RegExp(t('a2ui.metric.unavailable')));
    assert.match(text, new RegExp(t('a2ui.metric.lastReading')));
    assert.match(text, /0\.27 %/, 'what was measured before is kept, and named as the last valid reading');
    assert.match(text, /could not reach its source/);
    assert.doesNotMatch(text, /-0\.03pp/, 'a change is not claimed against a reading that does not exist');
    assert.doesNotMatch(text, /targetMet|targetMissed|达标/, 'a target is not judged against a reading that does not exist');
    const withDelta = spec([{ id: 'm', type: 'MetricCard', label: bind('/metric/label'), value: bind('/metric/current'), delta: bind('/metric/delta'), note: bind('/metric/reason') }], 'm');
    const explained = await render(canvas({ surface: withDelta, ctx: context(dataModel({ current: null, freshness: 'unavailable', delta: '-99%', reason: 'No telemetry connected', history: [] })), fallback: null }));
    assert.match(words(explained.toJSON()), /No telemetry connected/, 'a reason is displayed through its own field');
    assert.doesNotMatch(words(explained.toJSON()), /-99%/, 'an old gain cannot survive a missing reading');
  }
  // A real zero is a reading, and is drawn.
  const zero = await render(canvas({ surface: metricSurface(), ctx: context(dataModel({ current: 0 })) }));
  assert.equal(zero.root.findAll(child => child.props.className === 'gs-metric-num').length, 1);
  assert.equal(zero.root.findAll(child => child.props.className === 'gs-metric-num')[0].children.join(''), '0');
  assert.doesNotMatch(JSON.stringify(zero.toJSON()), /unavailable|stale/);
  assert.match(words(zero.toJSON()), new RegExp(t('a2ui.metric.targetMet')));
  // A stale zero is a reading too, marked as stale.
  const stale = await render(canvas({ surface: metricSurface(), ctx: context(dataModel({ current: 0, freshness: 'stale' })) }));
  assert.match(JSON.stringify(stale.toJSON()), /"data-state":"stale"/);
  assert.equal(stale.root.findAll(child => child.props.className === 'gs-metric-num')[0].children.join(''), '0');
  assert.match(words(stale.toJSON()), new RegExp(t('a2ui.metric.stale')));
  // Without a direction a target is shown but not judged.
  const { direction: _direction, ...withoutDirection } = metric({ current: 3 });
  const unjudged = await render(canvas({ surface: metricSurface(), ctx: context({ goal: { id: 'g', title: '' }, metric: withoutDirection }) }));
  assert.match(words(unjudged.toJSON()), new RegExp(t('a2ui.metric.target', '0.2 %')));
  assert.doesNotMatch(words(unjudged.toJSON()), /targetMet|targetMissed|达标/);
  const missed = await render(canvas({ surface: metricSurface(), ctx: context(dataModel({ current: 0.31 })) }));
  assert.match(words(missed.toJSON()), new RegExp(t('a2ui.metric.targetMissed')));
  // Nothing measured at all, and nothing before it either.
  const blank = await render(canvas({ surface: metricSurface(), ctx: context(dataModel({ current: null, freshness: 'unavailable', history: [] })) }));
  assert.match(words(blank.toJSON()), new RegExp(`${t('a2ui.metric.lastReading')}: ${t('a2ui.metric.noReading')}`));
  await unmountAll();
});

test('a trend keeps its gaps: a missing sample is neither a point nor a zero', async () => {
  const surface = spec([{
    id: 't', type: 'TrendChart', title: 'Error rate', points: bind('/metric/history'), target: bind('/metric/target'), unit: bind('/metric/unit'),
    direction: bind('/metric/direction'), freshness: bind('/metric/freshness'), note: bind('/metric/reason'),
  }], 't');
  const line = (renderer: ReactTestRenderer) => renderer.root.findAll(child => child.type === 'path' && child.props.className === 'gs-chart-line')[0].props.d as string;
  const points = (path: string) => [...path.matchAll(/[ML]/g)].length;

  // An outage at the end: the line stops at the last measured sample.
  const outage = await render(canvas({ surface: surface, ctx: context(dataModel({ current: null, freshness: 'unavailable', history: [0.31, 0.27, 0.24, 0.21, null, null], reason: 'Two windows missing.' })), fallback: null }));
  const outagePath = line(outage);
  assert.equal(points(outagePath), 4);
  assert.equal(outage.root.findAll(child => child.type === 'circle' && child.props.className === 'gs-chart-dot').length, 1);
  assert.equal(outage.root.findAll(child => child.type === 'tr').length, 5, 'the table twin has a header and only the measured samples');
  assert.match(words(outage.toJSON()), new RegExp(t('a2ui.trend.outage')));
  assert.match(words(outage.toJSON()), /Two windows missing\./);
  assert.doesNotMatch(outagePath, /NaN/);
  // A gap in the middle is a break in the line, not a bridge.
  const gapped = await render(canvas({ surface: surface, ctx: context(dataModel({ history: [0.31, null, 0.24, 0.21] })), fallback: null }));
  const gappedPath = line(gapped);
  assert.equal(points(gappedPath), 3);
  assert.equal((gappedPath.match(/M/g) ?? []).length, 2);
  const fill = gapped.root.findByProps({ className: 'gs-chart-area' }).props.d;
  assert.equal((fill.match(/Z/g) ?? []).length, 2, 'the area also breaks across missing samples');
  assert.match(words(gapped.toJSON()), new RegExp(t('a2ui.trend.outage')), 'the chart says the series has a gap');
  // Fewer than two samples: the chart says it cannot draw one.
  const empty = await render(canvas({ surface: surface, ctx: context(dataModel({ history: [null, 0.21] })), fallback: null }));
  assert.match(words(empty.toJSON()), new RegExp(t('a2ui.trend.empty')));
  assert.equal(empty.root.findAll(child => child.props.className === 'gs-chart-line').length, 0);
  // The daemon's own layouts bind no freshness and keep no gap: the chart still says the source is down,
  // because a series read from a metric is only as fresh as that metric.
  const unbound = spec([{ id: 't', type: 'TrendChart', points: bind('/metric/history') }], 't');
  const daemonShaped = await render(canvas({
    surface: unbound, ctx: context(dataModel({ current: null, freshness: 'unavailable', history: [0.31, 0.27, 0.24] })), fallback: null,
  }));
  assert.equal(points(line(daemonShaped)), 3, 'the readings there are stay');
  assert.match(words(daemonShaped.toJSON()), new RegExp(t('a2ui.trend.outage')));
  const fresh = await render(canvas({ surface: unbound, ctx: context(dataModel({})), fallback: null }));
  assert.doesNotMatch(words(fresh.toJSON()), new RegExp(t('a2ui.trend.outage')));
  const literal = await render(canvas({ surface: spec([{ id: 't', type: 'TrendChart', points: [1, 2, 3] }], 't'), ctx: context(dataModel({ current: null, freshness: 'unavailable' })), fallback: null }));
  assert.doesNotMatch(words(literal.toJSON()), new RegExp(t('a2ui.trend.outage')), 'a series written in the layout belongs to no metric');
  // The helpers say the same thing.
  assert.deepEqual(measuredSamples([1, null, 3, Number.NaN]), [{ value: 1, index: 0 }, { value: 3, index: 2 }]);
  assert.equal(historyTailState([0.31, null], 'fresh'), 'unavailable');
  assert.equal(historyTailState([0.31, 0.27], 'fresh'), 'fresh');
  assert.equal(historyTailState([0.31, 0.27], 'stale'), 'stale');
  assert.equal(historyTailState([], 'fresh'), 'unavailable');
  assert.equal(metricReadingState(null), 'unavailable');
  assert.equal(metricReadingState({ current: 0, freshness: 'fresh' }), 'fresh');
  assert.equal(metricReadingState({ current: 0.2, freshness: 'unavailable' }), 'unavailable');
  await unmountAll();
});

const detail = (overrides: Partial<LoopxGoalDetail> = {}): LoopxGoalDetail => ({
  goalId: 'g1', title: 'Recover checkout conversion', activationState: 'active', status: 'active_state_user_gate', waitingOn: 'user',
  recommendedAction: 'Pick a direction.', hostTurns: null, channel: null,
  monitors: [{ todoId: 'm1', title: 'Watch conversion', status: 'open', owner: null, cadence: '0 */6 * * *', nextDueAt: null, lastCheckedAt: null, watchOnly: true }],
  userTodos: { items: [{ id: 'u1', text: 'Approve the split', status: 'open' }], total: 1, done: 0, open: 1, complete: true },
  agentTodos: { items: [{ id: 'a1', text: 'Reproduce the bug', status: 'open' }, { id: 'a2', text: 'Collect evidence', status: 'done' }], total: 2, done: 1, open: 1, complete: true },
  ...overrides,
});
const loop: GoalSurfaceLoopState = {
  id: 'loop-1', template: 'custom', autonomyMode: 'propose', state: 'watching', cycleId: 'cycle-1', cycleStage: 'suggested',
  metric: metric(), secondaryMetric: metric({ label: 'Bounce rate' }),
  evidence: [{ source: 'probe:funnel', severity: 'high', title: 'Finding', detail: 'Detail' }],
  solutions: [{ id: 's1', title: 'Fix it', summary: 'A fix', risk: 'low', scope: '1 file', tradeoffs: ['Slower to ship'] }],
  pr: { branch: 'loop/fix', stats: '1 file, +10 / -2', testReport: 'All passed', lines: [{ t: 'add', s: '+ fix()' }] },
  memory: [{ verdict: 'improved', text: 'Worked last time' }],
};
/** The component types a layout draws, in order. */
const typesOf = (surface: A2UISurfaceSpec): string[] => {
  const byId = new Map(surface.components.map(component => [component.id, component]));
  const walk = (id: string): string[] => {
    const component = byId.get(id);
    if (!component) return [];
    return [component.type, ...('children' in component ? component.children ?? [] : []).flatMap(walk)];
  };
  return walk(surface.rootId).filter(type => type !== 'Stack');
};

test('dispatch counts cannot replace Goal status or Todo progress in a generated layout', () => {
  const goal = detail({ status: 'completed' });
  const baseline = synthesizeLocalGoalSurface(goal, 'watch').dataModel;
  const observed = synthesizeLocalGoalSurface(goal, 'watch', null, { ...baseline,
    executionTasks: { total: 7, completed: 6, awaitingReview: 0, failed: 1, running: 0, updatedAt: 'now', items: [] },
  }).dataModel;
  assert.equal(observed.goal.status, baseline.goal.status);
  assert.equal(observed.goal.todoProgress, baseline.goal.todoProgress);
});

test('the default layout is a valid surface for every stage, built only from what the Goal says', () => {
  const expected: Record<GoalSurfaceStage, string[]> = {
    explore: ['StatusBanner', 'Grid', 'MetricCard', 'MetricCard', 'EvidenceList', 'Checklist', 'DataTable', 'ActionBar'],
    decide: ['StatusBanner', 'SolutionCompare', 'Checklist', 'DataTable', 'ActionBar'],
    review: ['StatusBanner', 'DiffPreview', 'Checklist', 'DataTable', 'ActionBar'],
    watch: ['StatusBanner', 'Grid', 'MetricCard', 'MetricCard', 'TrendChart', 'MemoryList', 'Checklist', 'DataTable', 'ActionBar'],
  };
  for (const stage of GOAL_SURFACE_STAGES) {
    const document = synthesizeLocalGoalSurface(detail(), stage, loop);
    assert.deepEqual(validateA2UISurface(document.surface), [], stage);
    assert.equal(document.stage, stage);
    assert.equal(document.source, 'synthesized');
    assert.equal(document.goalId, 'g1');
    assert.deepEqual(typesOf(document.surface), expected[stage], stage);
    assert.deepEqual(document.surface, synthesizeLocalGoalSurface(detail(), stage, loop).surface, `${stage}: the same status gives the same surface`);
    assert.equal(new Set(document.surface.components.map(component => component.id)).size, document.surface.components.length);
  }
  // The actions each stage offers are the ones that make sense there, and all allowlisted.
  const barOf = (surface: A2UISurfaceSpec) => (surface.components.find(component => component.type === 'ActionBar') as { actions: Array<{ actionId: string; payload?: Record<string, unknown> }> } | undefined)?.actions ?? [];
  const actionsOf = (stage: GoalSurfaceStage) => barOf(synthesizeLocalGoalSurface(detail(), stage, loop).surface);
  assert.deepEqual(actionsOf('explore').map(action => action.actionId), ['run_probe', 'advance_stage']);
  assert.deepEqual(actionsOf('decide').map(action => action.actionId), ['dismiss_cycle', 'advance_stage']);
  assert.deepEqual(actionsOf('review').map(action => action.actionId), ['start_build', 'advance_stage']);
  assert.deepEqual(actionsOf('watch').map(action => action.actionId), ['refresh_reflect', 'pause_loop']);
  assert.equal(actionsOf('decide')[0].payload?.cycleId, 'cycle-1');
  const paused = synthesizeLocalGoalSurface(detail(), 'watch', { ...loop, state: 'paused' }).surface;
  assert.deepEqual(barOf(paused).map(action => action.actionId), ['refresh_reflect', 'resume_loop'], 'a paused loop offers the way back');
  // Viewing Watch cannot authorize or manufacture another cycle.
  assert.equal(nextGoalSurfaceStage('watch'), 'watch');
  assert.equal(nextGoalSurfaceStage('explore'), 'decide');
  // Without a loop there is nothing measured and nothing to run: the layout shows only the Goal's own status.
  for (const stage of GOAL_SURFACE_STAGES) {
    const { surface, dataModel } = synthesizeLocalGoalSurface(detail(), stage);
    assert.deepEqual(validateA2UISurface(surface), [], stage);
    assert.ok(!typesOf(surface).some(type => ['MetricCard', 'TrendChart', 'ActionBar', 'EvidenceList', 'SolutionCompare', 'DiffPreview', 'MemoryList'].includes(type)), `${stage}: ${typesOf(surface).join(', ')}`);
    assert.equal(dataModel.metric, null);
    assert.equal(dataModel.checklist?.length, 3);
  }
  // A loop that produced no reading shows that it has none, never a zero.
  const silent = synthesizeLocalGoalSurface(detail(), 'explore', { ...loop, metric: metric({ current: null, freshness: 'unavailable' }), secondaryMetric: null }).dataModel;
  assert.equal(silent.metric?.current, null);
  assert.equal(silent.metric?.freshness, 'unavailable');
  // Open work comes first, done work last, each row with who owns it.
  const checklist = synthesizeLocalGoalSurface(detail(), 'explore', loop).dataModel.checklist ?? [];
  assert.deepEqual(checklist.map(row => [row.id, row.done]), [['u1', false], ['a1', false], ['a2', true]]);
  assert.deepEqual([...new Set(checklist.map(row => row.owner))], [t('a2ui.synth.you'), t('a2ui.synth.agent')]);
  assert.deepEqual(stageFromCycleStage('awaiting_direction'), 'decide');
  assert.deepEqual(stageFromCycleStage('pr_open'), 'review');
  assert.deepEqual(stageFromCycleStage('settled'), 'watch');
  assert.deepEqual(stageFromCycleStage('dismissed'), 'watch');
  assert.deepEqual(stageFromCycleStage('failed'), 'review');
  assert.equal(stageFromCycleStage(null), 'explore');
  assert.equal(stageFromCycleStage('settled', 'watching'), 'watch');
  assert.equal(stageFromCycleStage(null, 'watching'), 'watch', 'a loop set to watching shows the watch surface');
});

test('every stage of the default layout draws, with live controls where the hub takes actions', async () => {
  for (const stage of GOAL_SURFACE_STAGES) {
    const { document } = readGoalSurfaceDocument(synthesizeLocalGoalSurface(detail(), stage, loop), 'g1', 'explore') as { document: GoalSurfaceDocument };
    const runs: string[] = [];
    const renderer = await render(canvas({ surface: document.surface, ctx: context(document.dataModel, (actionId, payload) => runs.push(`${actionId}:${JSON.stringify(payload)}`)), fallback: null }));
    assert.equal(renderer.root.findAll(child => child.props.className === 'gs-canvas').length, 1, stage);
    const buttons = renderer.root.findAll(child => child.type === 'button' && typeof child.props['data-action'] === 'string');
    assert.ok(buttons.length > 0, `${stage}: something can be run`);
    await act(async () => { buttons[0].props.onClick(); });
    assert.equal(runs.length, 1);
    assert.ok(runs[0].startsWith(buttons[0].props['data-action']), runs[0]);
    // A checklist row is the allowlisted action, carrying the row's id.
    const box = renderer.root.findAll(child => child.type === 'input' && child.props.type === 'checkbox')[0];
    await act(async () => { box.props.onChange(); });
    assert.equal(runs.at(-1), `toggle_checklist:${JSON.stringify({ itemId: 'u1', done: true })}`);
    // Where the hub takes no action, task state is readable without a dead control.
    const view = await render(canvas({ surface: document.surface, ctx: { ...context(document.dataModel), writable: false }, fallback: null }));
    const controls = view.root.findAll(child => child.type === 'button' && typeof child.props['data-action'] === 'string');
    assert.equal(controls.length, 0, `${stage}: ${controls.map(button => `${button.props['data-action']} ${button.props.className}`).join(', ')}`);
    assert.equal(view.root.findAllByProps({ type: 'checkbox' }).length, 0);
    assert.deepEqual(view.root.findAllByProps({ className: 'gs-check-state' }).map(says),
      [t('loopx.tasks.state.open'), t('loopx.tasks.state.open'), t('loopx.tasks.state.done')]);
  }
  // A layout that fails the catalog is never drawn, wherever it came from.
  const refused = await render(canvas({ surface: spec([{ id: 'root', type: 'Stack', children: ['frame'] }, { id: 'frame', type: 'Script' } as unknown as A2UIComponent]), ctx: context({ goal: { id: 'g', title: '' } }), fallback: React.createElement('p', { className: 'refused' }, 'refused') }));
  assert.equal(refused.root.findAll(child => child.props.className === 'refused').length, 1);
  assert.equal(refused.root.findAll(child => child.props.className === 'gs-canvas').length, 0);
  await unmountAll();
});

test('the hub envelope is read whole or not at all', () => {
  const surface = valid();
  const dataModel = { goal: { id: 'g', title: 'T' } };
  const read = readGoalSurfaceDocument({ ok: true, goalId: 'g', stage: 'review', surface, dataModel, source: 'agent_override', updatedAt: '2026-12-09T10:40:00Z' }, 'g', 'explore');
  assert.ok('document' in read);
  assert.equal(read.document.stage, 'review');
  assert.equal(read.document.source, 'agent_override');
  assert.equal(read.document.updatedAt, '2026-12-09T10:40:00Z');
  assert.equal(read.refused, null);
  // The daemon refuses a saved layout itself, says why, and sends one it made instead.
  const refusedByHub = readGoalSurfaceDocument({ goalId: 'g', stage: 'explore', surface, dataModel, source: 'synthesized', validationError: 'Stored surface override was rejected: Iframe' }, 'g', 'explore');
  assert.ok('document' in refusedByHub);
  assert.equal(refusedByHub.document.source, 'synthesized');
  assert.equal(refusedByHub.refused, 'Stored surface override was rejected: Iframe');
  // Contradictory success, identity, stage, source or message fields reject the whole answer.
  for (const [extra, path] of [
    [{ ok: false }, '/ok'], [{ goalId: 'foreign' }, '/goalId'],
    [{ dataModel: { goal: { id: 'foreign', title: 'T' } } }, '/dataModel/goal/id'],
    [{ stage: 'unknown' }, '/stage'], [{ source: 'something-else' }, '/source'],
    [{ stage: 'review', dataModel: { goal: { id: 'g', title: 'T', stage: 'watch' } } }, '/dataModel/goal/stage'],
    [{ revision: -1 }, '/revision'], [{ authoredBy: 7 }, '/authoredBy'], [{ reactive: 1 }, '/reactive'],
    [{ generation: { status: 'reset' } }, '/generation'], [{ stateHash: {} }, '/stateHash'],
    [{ toast: { text: 'success' } }, '/toast'], [{ updatedAt: 7 }, '/updatedAt'],
  ] as const) {
    const result = readGoalSurfaceDocument({ surface, dataModel, ...extra }, 'g', 'explore');
    assert.ok('issues' in result, JSON.stringify(extra));
    assert.ok(result.issues.some(issue => issue.path === path), `${path}: ${JSON.stringify(result.issues)}`);
  }
  const unnamed = readGoalSurfaceDocument({ surface, dataModel }, 'g', 'explore');
  assert.ok('document' in unnamed && unnamed.document.source === 'synthesized');
  // An action answers with the Goal's stage and the daemon's words for what it did.
  assert.deepEqual(readGoalSurfaceAction({ ok: true, stage: 'decide', toast: 'Switched to decide' }), { stage: 'decide', message: 'Switched to decide' });
  assert.deepEqual(readGoalSurfaceAction({ ok: true, loop: {} }), { stage: null, message: null });
  for (const payload of [null, { ok: false, stage: 'decide', toast: 'Done' }, { ok: true, stage: 'unknown' }, { ok: true, toast: {} }]) {
    assert.throws(() => readGoalSurfaceAction(payload), /hub/);
  }
  // The stage comes from the envelope, else the data, else the page.
  const fromData = readGoalSurfaceDocument({ surface, dataModel: { goal: { id: 'g', title: 'T', stage: 'watch' } } }, 'g', 'explore');
  assert.equal('document' in fromData && fromData.document.stage, 'watch');
  const fromPage = readGoalSurfaceDocument({ surface, dataModel }, 'g', 'decide');
  assert.equal('document' in fromPage && fromPage.document.stage, 'decide');
  for (const payload of [null, 'text', {}, { surface }, { dataModel }, { surface: null, dataModel }, { surface: [], dataModel }]) {
    const result = readGoalSurfaceDocument(payload, 'g', 'explore');
    assert.ok('issues' in result, JSON.stringify(payload));
    assert.equal(result.issues[0].code, 'document_invalid');
  }
  const refused = readGoalSurfaceDocument({ surface: { ...surface, rootId: 'missing' }, dataModel }, 'g', 'explore');
  assert.ok('issues' in refused && refused.issues[0].code === 'root_unknown');
});

test('the Surface / classic choice is kept per Goal and per host, and never trusts what it reads', () => {
  const store = new Map<string, string>();
  const storage = { getItem: (key: string) => store.get(key) ?? null, setItem: (key: string, value: string) => { store.set(key, value); } };
  assert.equal(readGoalSurfaceMode(storage, 'host-a', 'g1'), true, 'live surface by default');
  writeGoalSurfaceMode(storage, 'host-a', 'g1', true);
  assert.equal(readGoalSurfaceMode(storage, 'host-a', 'g1'), true);
  assert.equal(readGoalSurfaceMode(storage, 'host-b', 'g1'), true, 'another host is untouched');
  assert.equal(readGoalSurfaceMode(storage, 'host-a', 'g2'), true, 'another Goal is untouched');
  writeGoalSurfaceMode(storage, 'host-a', 'g2', true);
  writeGoalSurfaceMode(storage, 'host-a', 'g1', false);
  assert.equal(readGoalSurfaceMode(storage, 'host-a', 'g1'), false);
  assert.deepEqual(JSON.parse(store.get(GOAL_SURFACE_MODE_KEY) ?? '{}'), { on: { 'host-a:g1': false } });
  for (const corrupt of ['{not json', 'null', '[]', '{"on":[]}', '{"on":"yes"}', '{"on":{"host-a:g2":"true"}}']) {
    storage.setItem(GOAL_SURFACE_MODE_KEY, corrupt);
    assert.equal(readGoalSurfaceMode(storage, 'host-a', 'g2'), true, corrupt);
  }
  // A Goal id is whatever the core says: it stays one own key and never a prototype.
  writeGoalSurfaceMode(null, 'h', 'g', true);
  assert.equal(readGoalSurfaceMode(null, 'h', 'g'), true);
  storage.setItem(GOAL_SURFACE_MODE_KEY, '{"on":{"__proto__":{"polluted":true}}}');
  assert.equal(readGoalSurfaceMode(storage, 'h', 'g'), true);
  assert.equal(readGoalSurfaceMode(storage, 'h', '__proto__'), true, 'an inherited shape is not a choice');
  writeGoalSurfaceMode(storage, 'h', '__proto__', true);
  writeGoalSurfaceMode(storage, 'h', 'constructor', true);
  assert.equal(readGoalSurfaceMode(storage, 'h', '__proto__'), true);
  assert.equal(readGoalSurfaceMode(storage, 'h', 'constructor'), true);
  assert.equal(readGoalSurfaceMode(storage, 'h', 'g'), true);
  assert.equal(({} as { polluted?: unknown }).polluted, undefined);
});

test('every refusal and every catalog entry has words in every language', () => {
  const issues: A2UIValidationIssue[] = [
    issue('not_object'), issue('components_missing'), issue('root_missing'), issue('root_unknown', 'missing-root'), issue('component_shape'),
    issue('unknown_type', 'Iframe'), issue('duplicate_id', 'twice'), issue('child_dangling', 'ghost'), issue('reused_component', 'twice'),
    issue('cycle', 'loop'), issue('action_not_allowed', 'merge_pr'), issue('binding_unsafe', '/__proto__/x'), issue('field_shape'),
    issue('version_unsupported', 'a2ui/0.8'), issue('catalog_unsupported', 'other'), issue('too_many_components', '128'), issue('document_invalid'),
    issue('hub_refused', 'Iframe'),
  ];
  try {
    for (const locale of ['zh', 'en', 'ja'] as const) {
      setLocale(locale);
      for (const { code, detail } of issues) {
        const words = describeSurfaceIssue({ code, path: '', detail });
        assert.ok(words.trim().length > 0, `${locale} ${code}`);
        if (detail) assert.ok(words.includes(detail), `${locale} ${code}: "${words}" names "${detail}"`);
      }
      assert.equal(CATALOG_SPEC.length, 22);
      for (const entry of CATALOG_SPEC) {
        assert.ok(catalogDescription(entry.type).trim().length > 0, `${locale} ${entry.type}`);
        assert.ok(catalogRoleLabel(entry.role).trim().length > 0, `${locale} ${entry.role}`);
        // What the catalog offers to insert is itself a valid component.
        assert.deepEqual(validateA2UISurface(spec([{ id: 'root', type: 'Stack', children: ['insert'] }, { ...entry.sample, id: 'insert' }])), [], entry.type);
      }
    }
  } finally { setLocale('zh'); }
});

test('stock receipts retain the result and custom feedback stays verbatim', () => {
  try {
    setLocale('zh');
    assert.equal(describeSurfaceAction('resume_loop', 'Loop resumed'), '巡检已恢复');
    assert.equal(describeSurfaceAction('toggle_checklist', 'Checklist item reopened'), '已取消勾选');
    assert.equal(describeSurfaceAction('toggle_checklist', 'Checklist item marked done'), '检查项已勾选');
    assert.equal(describeSurfaceAction('select_solution', 'Solution direction recorded'), '已记录所选方案');
    assert.match(describeSurfaceAction('dismiss_cycle', 'Cycle dismissed and saved to RewardMemory'), /已放弃.*保存/);
    assert.match(describeSurfaceAction('start_build', 'Build failed; no pull request was opened'), /构建失败.*未创建 PR/);
    assert.match(describeSurfaceAction('start_build', 'Verified local branch ready; PR creation unavailable'), /本地分支.*无法创建 PR/);
    assert.match(describeSurfaceAction('start_build', 'PR opened; human review and merge required'), /已创建 PR.*人工审核/);
    assert.match(describeSurfaceAction('run_probe', 'Probe complete: 0 ms'), /巡检完成.*0 ms/);
    assert.match(describeSurfaceAction('run_probe', 'Probe unavailable; no healthy value was substituted'), /巡检不可用/);
    assert.match(describeSurfaceAction('refresh_reflect', 'Reflection: improved'), /有效/);
    assert.equal(describeSurfaceAction('refresh_reflect', 'Reflection: unknown'), 'Reflection: unknown');
    assert.equal(describeSurfaceAction('run_probe', 'Probe complete: custom note'), 'Probe complete: custom note');
    assert.equal(describeSurfaceAction('resume_loop', 'Loop paused'), 'Loop paused');
    setLocale('ja');
    assert.equal(describeSurfaceAction('pause_loop', 'Loop paused'), 'ループを一時停止しました');
    setLocale('en');
    assert.equal(describeSurfaceAction('reset_surface', 'Synthesized surface restored'), 'Synthesized surface restored');
  } finally { setLocale('zh'); }
});

test('the surface stylesheet draws from the design tokens and nothing else', () => {
  const css = readFileSync(new URL('../src/components/goal-surface.css', import.meta.url), 'utf8');
  assert.doesNotMatch(css, /#[0-9a-f]{3,8}\b/i, 'no colour literal');
  assert.doesNotMatch(css, /\b(rgba?|hsla?)\(/, 'no colour function of its own');
  const tokens = new Set([...readFileSync(new URL('../src/styles.css', import.meta.url), 'utf8').matchAll(/^\s*(--[a-z0-9-]+)\s*:/gm)].map(match => match[1]));
  const defined = new Set([...css.matchAll(/^\s*(--gs-[a-z0-9-]+)\s*:/gm)].map(match => match[1]));
  const used = new Set([...css.matchAll(/var\((--[a-z0-9-]+)/g)].map(match => match[1]));
  assert.ok(used.size > 10);
  for (const name of used) assert.ok(tokens.has(name) || defined.has(name), `${name} is not a design token`);
  // Nothing is drawn outside a palette or a theme: the surface has no theme rule of its own.
  assert.doesNotMatch(css, /data-palette|data-theme/);
  assert.match(css, /@container/);
  // Pruned legacy/dead selectors stay out of the A2UI and Goal stylesheets.
  assert.doesNotMatch(css, /\.acceptance-tree-m1-note\b|\.gs-loop-error\b/);
  const loopxCss = readFileSync(new URL('../src/loopx/loopx.css', import.meta.url), 'utf8');
  for (const dead of [
    '.original-managed-bar',
    '.side-modes-row',
    '.sidebar-kind-filter',
    '.main-dock-capsule',
    '.main-dock-tray',
    '.goal-confirm-objective',
    '.goal-detail-lark-channels',
    '.steward-cadence-input',
  ]) {
    assert.ok(!loopxCss.includes(dead), `dead legacy selector ${dead} should stay pruned from loopx.css`);
  }
  const evidenceCss = readFileSync(new URL('../src/components/GoalEvidenceCard.css', import.meta.url), 'utf8');
  assert.doesNotMatch(evidenceCss, /\.goal-evidence-receipts\b|\.goal-evidence-receipt-detail\b/);
  const surfaceCss = readFileSync(new URL('../src/workbench-surface.css', import.meta.url), 'utf8');
  assert.doesNotMatch(surfaceCss, /\.goal-detail-recommendation\b|\.goals-row-chevron\b|\.goals-status-dot\b/);
});

test('the demo answers from its fixtures, which are valid surfaces, and refuses every write', async () => {
  const realFetch = globalThis.fetch;
  globalThis.fetch = () => Promise.reject(new Error('the demo must not fetch'));
  const api = new DemoApi(async () => demoData(Date.parse('2026-12-10T01:00:00Z')));
  try {
    for (const stage of GOAL_SURFACE_STAGES) {
      const envelope = await api.getGoalSurface('demo-checkout', stage);
      assert.deepEqual(validateA2UISurface(envelope.surface), [], `demo-checkout ${stage}`);
      assert.equal(envelope.stage, stage);
      assert.equal(envelope.source, 'agent_override');
      const read = readGoalSurfaceDocument(envelope, 'demo-checkout', 'explore') as { document: GoalSurfaceDocument; refused: string | null };
      assert.equal(read.document.surface.surfaceId, envelope.surface?.surfaceId);
      assert.equal(read.refused, null);
    }
    assert.equal((await api.getGoalSurface('demo-checkout')).stage, 'decide', 'the stage the Goal is in');
    for (const stage of GOAL_SURFACE_STAGES) assert.deepEqual(validateA2UISurface((await api.getGoalSurface('demo-research', stage)).surface), [], `demo-research ${stage}`);
    const outage = await api.getGoalSurface('demo-outage');
    assert.equal(outage.dataModel.metric?.current, null);
    assert.equal(outage.dataModel.metric?.freshness, 'unavailable');
    assert.deepEqual(outage.dataModel.metric?.history, [0.31, 0.27, 0.24, 0.21, null, null]);
    assert.deepEqual(validateA2UISurface(outage.surface), []);
    assert.ok(codes((await api.getGoalSurface('demo-broken')).surface).includes('unknown_type'), 'a hub that stores anything: the page refuses it');
    const refused = await api.getGoalSurface('demo-refused');
    assert.equal(refused.source, 'synthesized');
    assert.match(String(refused.validationError), /Iframe/);
    assert.deepEqual(validateA2UISurface(refused.surface), [], 'the layout the daemon sent instead can be drawn');
    const read = readGoalSurfaceDocument(refused, 'demo-refused', 'explore') as { document: GoalSurfaceDocument; refused: string | null };
    assert.equal(read.document.source, 'synthesized');
    assert.equal(read.refused, refused.validationError);
    await assert.rejects(api.getGoalSurface('a-goal-without-a-surface'), (error: unknown) => error instanceof ApiError && error.status === 404);
    const loops = await api.listStitchLoops('demo-checkout');
    assert.equal(loops.length, 1);
    assert.equal(loops[0].goalId, 'demo-checkout');
    assert.deepEqual([loops[0].name, loops[0].state, loops[0].paused, loops[0].cycleId, loops[0].cycleStage], ['Checkout conversion guard', 'watching', false, 'cycle-7', 'settled']);
    assert.deepEqual((await api.getStitchLoop('loop-checkout')).id, 'loop-checkout');
    assert.deepEqual(await api.listStitchLoops('another-goal'), []);
    const writes: Array<[string, () => Promise<unknown>]> = [
      ['generateGoalSurface', () => api.generateGoalSurface('demo-checkout', { stage: 'decide' })],
      ['putGoalSurface', () => api.putGoalSurface('demo-checkout', valid())],
      ['resetGoalSurface', () => api.resetGoalSurface('demo-checkout')],
      ['dispatchGoalSurfaceAction', () => api.dispatchGoalSurfaceAction('demo-checkout', 'start_build', { solutionId: 'sol-a' })],
      ['createStitchLoop', () => api.createStitchLoop({ goalId: 'demo-checkout', template: 'security', autonomyMode: 'observe' })],
      ['updateStitchLoop', () => api.updateStitchLoop('loop-checkout', { autonomyMode: 'pr' })],
      ['runStitchLoopProbe', () => api.runStitchLoopProbe('loop-checkout')],
      ['selectStitchLoopSolution', () => api.selectStitchLoopSolution('loop-checkout', 'cycle-7', 'sol-a', true)],
      ['dismissStitchLoopCycle', () => api.dismissStitchLoopCycle('loop-checkout', 'cycle-7', 'Not this cycle')],
      ['buildStitchLoopCycle', () => api.buildStitchLoopCycle('loop-checkout', 'cycle-7')],
      ['reflectStitchLoopCycle', () => api.reflectStitchLoopCycle('loop-checkout', 'cycle-7')],
    ];
    for (const [name, write] of writes) await assert.rejects(write, (error: unknown) => error instanceof DemoError && error.write, `${name} is a change the demo cannot make`);
  } finally { globalThis.fetch = realFetch; }
});

test('the client speaks the thirteen surface and loop routes as the daemon reads and answers them', async (context: TestContext) => {
  // A loop record as the daemon keeps it: the cycle is nested, and `paused` is its own field.
  const record = {
    id: 'loop-1', goalId: 'g', name: 'Guard', template: 'custom', repoPath: '/srv/app', autonomyMode: 'propose', cadenceMinutes: 360,
    paused: false, state: 'watching', health: 'watching',
    cycle: { id: 'cycle-1', stage: 'suggested', solutions: [], evidence: [], signals: [] }, cycleHistory: [], memory: [],
    createdAt: '2026-12-01T09:00:00Z', updatedAt: '2026-12-09T10:40:00Z', lastProbedAt: '2026-12-09T10:40:00Z',
  };
  const seen = (loop: StitchLoop) => ({ id: loop.id, name: loop.name, state: loop.state, paused: loop.paused, cycleId: loop.cycleId, cycleStage: loop.cycleStage, repoPath: loop.repoPath, autonomyMode: loop.autonomyMode });
  const guard = seen(parseStitchLoops({ loops: [record] })[0]);
  const envelope = (stage: string, extra: Record<string, unknown> = {}) => ({
    ok: true, goalId: 'g', stage, source: 'synthesized', surface: valid(), dataModel: { goal: { id: 'g', title: 'T', stage } }, updatedAt: '2026-12-09T10:40:00Z', ...extra,
  });
  const snapshot = { observedAt: '2026-12-09T10:40:00Z', value: null, freshness: 'unavailable', label: 'Error rate', unit: '%', error: 'Probe failed: exporter unreachable' };
  const answers: Record<string, unknown> = {
    'GET /api/loopx/goal-surfaces/g': envelope('decide'),
    'GET /api/loopx/goal-surfaces/g?stage=watch': envelope('watch'),
    'PUT /api/loopx/goal-surfaces/g': envelope('decide', { source: 'agent_override', toast: 'Goal surface saved' }),
    'DELETE /api/loopx/goal-surfaces/g': envelope('decide', { toast: 'Agent surface override cleared' }),
    'POST /api/loopx/goal-surfaces/g/action': envelope('review', { toast: 'Switched to review' }),
    'POST /api/loopx/goal-surfaces/g/action?stage=decide': envelope('review', { toast: 'Switched to review' }),
    'GET /api/loopx/stitch-loops?goalId=g': { ok: true, loops: [{ ...record, id: 'other', goalId: 'elsewhere' }, { ...record, id: 'loop-0', name: 'Earlier', updatedAt: '2026-12-08T10:40:00Z' }, record] },
    'POST /api/loopx/stitch-loops': { ok: true, loop: record, activeCycle: record.cycle },
    'GET /api/loopx/stitch-loops/loop-1': { ok: true, loop: record, activeCycle: record.cycle, history: [], memory: [] },
    'PATCH /api/loopx/stitch-loops/loop-1': { ok: true, loop: { ...record, autonomyMode: 'pr' } },
    'POST /api/loopx/stitch-loops/loop-1/probe': { ok: true, loop: record, activeCycle: record.cycle, snapshot },
    'POST /api/loopx/stitch-loops/loop-1/cycles/cycle-1/select': { ok: true, loop: record, activeCycle: record.cycle },
    'POST /api/loopx/stitch-loops/loop-1/cycles/cycle-1/dismiss': { ok: true, loop: record, activeCycle: null, memory: { verdict: 'inconclusive' } },
    'POST /api/loopx/stitch-loops/loop-1/cycles/cycle-1/build': { ok: true, loop: record, activeCycle: record.cycle },
    'POST /api/loopx/stitch-loops/loop-1/cycles/cycle-1/reflect': { ok: true, loop: record, activeCycle: record.cycle, memory: { verdict: 'neutral' } },
  };
  const calls: string[] = [];
  context.mock.method(globalThis, 'fetch', async (input: unknown, init?: RequestInit) => {
    const key = `${init?.method} ${String(input).replace('http://hub.test', '')}`;
    calls.push(`${key}${init?.body ? ` ${String(init.body)}` : ''}`);
    return Response.json(answers[key] ?? { error: `unexpected request: ${key}` }, { status: answers[key] === undefined ? 500 : 200 });
  });
  const api = new Api('token', 'http://hub.test');
  assert.deepEqual(await api.getGoalSurface('g'), envelope('decide'));
  assert.deepEqual(await api.getGoalSurface('g', 'watch'), envelope('watch'));
  assert.deepEqual(await api.putGoalSurface('g', valid(), 'decide'), envelope('decide', { source: 'agent_override', toast: 'Goal surface saved' }));
  assert.equal((await api.resetGoalSurface('g')).toast, 'Agent surface override cleared');
  assert.deepEqual(await api.dispatchGoalSurfaceAction('g', 'advance_stage'), { stage: 'review', message: 'Switched to review' });
  await api.dispatchGoalSurfaceAction('g', 'dismiss_cycle', { cycleId: 'cycle-1', reason: 'Not now' });
  assert.deepEqual(await api.dispatchGoalSurfaceAction('g', 'advance_stage', undefined, 'decide'), { stage: 'review', message: 'Switched to review' });
  const loops = await api.listStitchLoops('g');
  assert.deepEqual(loops.map(item => item.id), ['loop-1', 'loop-0'], 'only the Goal\'s own loops, the one changed last first');
  assert.deepEqual(seen(loops[0]), guard);
  assert.equal((await api.createStitchLoop({ goalId: 'g', goalTitle: 'T', name: 'Guard', template: 'custom', autonomyMode: 'propose', repoPath: '/srv/app' })).id, 'loop-1');
  assert.equal((await api.getStitchLoop('loop-1')).id, 'loop-1');
  assert.equal((await api.updateStitchLoop('loop-1', { autonomyMode: 'pr' })).autonomyMode, 'pr');
  assert.deepEqual(await api.runStitchLoopProbe('loop-1'), snapshot, 'a probe that could not read its source says so');
  assert.equal((await api.selectStitchLoopSolution('loop-1', 'cycle-1', 'sol-a', true)).id, 'loop-1');
  await api.selectStitchLoopSolution('loop-1', 'cycle-1', 'sol-b');
  await api.dismissStitchLoopCycle('loop-1', 'cycle-1', 'Not now');
  await api.buildStitchLoopCycle('loop-1', 'cycle-1');
  await api.reflectStitchLoopCycle('loop-1', 'cycle-1');
  assert.deepEqual(calls, [
    'GET /api/loopx/goal-surfaces/g',
    'GET /api/loopx/goal-surfaces/g?stage=watch',
    `PUT /api/loopx/goal-surfaces/g ${JSON.stringify({ surface: valid(), authoredBy: 'user', stage: 'decide' })}`,
    'DELETE /api/loopx/goal-surfaces/g',
    'POST /api/loopx/goal-surfaces/g/action {"actionId":"advance_stage"}',
    'POST /api/loopx/goal-surfaces/g/action {"actionId":"dismiss_cycle","payload":{"cycleId":"cycle-1","reason":"Not now"}}',
    'POST /api/loopx/goal-surfaces/g/action?stage=decide {"actionId":"advance_stage"}',
    'GET /api/loopx/stitch-loops?goalId=g',
    `POST /api/loopx/stitch-loops ${JSON.stringify({ goalId: 'g', goalTitle: 'T', name: 'Guard', template: 'custom', autonomyMode: 'propose', repoPath: '/srv/app' })}`,
    'GET /api/loopx/stitch-loops/loop-1',
    'PATCH /api/loopx/stitch-loops/loop-1 {"autonomyMode":"pr"}',
    'POST /api/loopx/stitch-loops/loop-1/probe',
    'POST /api/loopx/stitch-loops/loop-1/cycles/cycle-1/select {"solutionId":"sol-a","build":true}',
    'POST /api/loopx/stitch-loops/loop-1/cycles/cycle-1/select {"solutionId":"sol-b"}',
    'POST /api/loopx/stitch-loops/loop-1/cycles/cycle-1/dismiss {"reason":"Not now"}',
    'POST /api/loopx/stitch-loops/loop-1/cycles/cycle-1/build',
    'POST /api/loopx/stitch-loops/loop-1/cycles/cycle-1/reflect',
  ]);
  // A loop is never shown as running while it is paused, and a zero from a source that is down is no reading.
  assert.deepEqual(seen(parseStitchLoop({ ...record, paused: true, state: 'optimizing' }) as StitchLoop), { ...guard, paused: true, state: 'paused' });
  context.mock.method(globalThis, 'fetch', async () => Response.json({ ok: true, loop: record, snapshot: { ...snapshot, value: 0, freshness: 'unavailable' } }));
  assert.equal((await api.runStitchLoopProbe('loop-1')).value, null);
  // A loop the hub did not send is an error, not a loop that is silently missing.
  context.mock.method(globalThis, 'fetch', async () => Response.json({ ok: true }));
  const notSent = (error: unknown) => error instanceof ApiError && error.status === 502;
  await assert.rejects(api.getStitchLoop('loop-1'), notSent);
  await assert.rejects(api.createStitchLoop({ goalId: 'g', template: 'custom' }), notSent);
  await assert.rejects(api.runStitchLoopProbe('loop-1'), notSent);
});

const goal = { goalId: 'g', title: 'Proposal', status: 'connected_without_run', activationState: 'active', objective: 'A verifiable result', parentId: null, agents: [], lifecyclePhase: null, updatedAt: null } satisfies LoopxGoal;
const switchButtons = (renderer: ReactTestRenderer) => renderer.root.findAll(node => node.props['data-testid'] === 'managed-goal-surface');
const toggles = (renderer: ReactTestRenderer) => renderer.root.findAll(node => node.props.className === 'goal-detail-toggle');

test('the surface opens first, with explicit details and direct task links still available', async context => {
  context.mock.method(globalThis, 'fetch', async () => Response.json({ error: 'not found' }, { status: 404 }));
  const store = new Map<string, string>();
  const savedWindow = (globalThis as { window?: unknown }).window;
  const withStorage = async (run: () => Promise<void>) => {
    (globalThis as { window?: unknown }).window = { localStorage: { getItem: (key: string) => store.get(key) ?? null, setItem: (key: string, value: string) => { store.set(key, value); } } };
    try { await run(); } finally { (globalThis as { window?: unknown }).window = savedWindow; }
  };
  // Without a hub that stores surfaces nothing changes at all.
  let renderer = await render(details({ goalId: "g", goal: goal, threads: [], onBrowseFiles: () => {} }));
  assert.equal(switchButtons(renderer).length, 0);
  assert.equal(toggles(renderer).length, 8);
  assert.equal(renderer.root.findAll(node => typeof node.props.className === 'string' && node.props.className.includes('gs-')).length, 0);
  await act(async () => renderer.unmount());

  renderer = await render(details({ goalId: 'g', goal, threads: [], onBrowseFiles() {}, surfaceApi: new Api('token') }));
  await settle();
  assert.equal(switchButtons(renderer)[0].props['aria-pressed'], true);
  assert.equal(toggles(renderer).length, 0);
  await act(async () => switchButtons(renderer)[0].props.onClick());
  assert.equal(toggles(renderer).length, 8);
  const surfaceApi = new Api('token');
  for (const goalId of ['g', 'other']) {
    const surfaceEvent = { goalId, source: 'agent_override', status: 'ready', revision: 2, stage: 'explore' } as const;
    await act(async () => renderer.update(details({ goalId: 'g', goal, threads: [], onBrowseFiles() {}, surfaceApi, surfaceEvent })));
    assert.equal(switchButtons(renderer)[0].props['data-has-override'], goalId === 'g' ? 'true' : undefined);
    assert.equal(switchButtons(renderer)[0].props['aria-pressed'], false);
  }
  assert.deepEqual(toggles(renderer).map(button => button.props['aria-expanded']), [false, false, false, false, false, false, false, false]);
  assert.equal(renderer.root.findAll(node => typeof node.props.className === 'string' && node.props.className.includes('gs-')).length, 0);
  await act(async () => renderer.unmount());

  // A Goal switched to the surface on this device shows it instead of the sections.
  store.set(GOAL_SURFACE_MODE_KEY, JSON.stringify({ on: { g: true } }));
  await withStorage(async () => {
    let surfaced = await render(details({ goalId: "g", goal: goal, threads: [], onBrowseFiles: () => {}, surfaceApi: new Api('token') }));
    await act(async () => { await tick(); await tick(); });
    assert.equal(switchButtons(surfaced)[0].props['aria-pressed'], true);
    assert.equal(toggles(surfaced).length, 0, 'the classic sections are not mounted');
    assert.equal(surfaced.root.findAll(node => node.props.className === 'gs').length, 1, 'the surface is');
    // The switch remembers an explicit preference for details.
    await act(async () => { switchButtons(surfaced)[0].props.onClick(); });
    assert.equal(switchButtons(surfaced)[0].props['aria-pressed'], false);
    assert.equal(toggles(surfaced).length, 8);
    assert.equal(surfaced.root.findAll(node => node.props.className === 'gs').length, 0);
    assert.deepEqual(JSON.parse(store.get(GOAL_SURFACE_MODE_KEY) ?? '{}'), { on: { g: false } });
    await act(async () => surfaced.unmount());
    // Another Goal on the same device is untouched.
    store.set(GOAL_SURFACE_MODE_KEY, JSON.stringify({ on: { g: true } }));
    surfaced = await render(details({ goalId: "other", goal: { ...goal, goalId: 'other' }, threads: [], onBrowseFiles: () => {}, surfaceApi: new Api('token') }));
    assert.equal(switchButtons(surfaced)[0].props['aria-pressed'], true);
    assert.equal(toggles(surfaced).length, 0);
    await act(async () => surfaced.unmount());
    // A link that names a section opens that section, even for a Goal switched to the surface.
    surfaced = await render(details({ goalId: "g", goal: goal, threads: [], onBrowseFiles: () => {}, surfaceApi: new Api('token'), section: "tasks" }));
    assert.equal(switchButtons(surfaced)[0].props['aria-pressed'], false);
    assert.deepEqual(toggles(surfaced).map(button => button.props['aria-expanded']), [false, true, false, false, false, false, false, false]);
    await act(async () => { switchButtons(surfaced)[0].props.onClick(); });
    assert.equal(switchButtons(surfaced)[0].props['aria-pressed'], true, 'a drawer opened at Tasks can switch to the surface');
    await unmountAll();
  });
});

/** Lets every pending read and state change land. */
const settle = async () => { for (let round = 0; round < 8; round++) await act(async () => { await tick(); }); };
const byAction = (renderer: ReactTestRenderer, actionId: string) => renderer.root.findAll(node => node.type === 'button' && node.props['data-action'] === actionId);
/** What a rendered element says, through its nested elements. */
const says = (node: ReactTestInstance | ReactTestRendererJSON): string => typeof node === 'object' && node && 'children' in node
  ? (node.children as unknown[]).map(child => (typeof child === 'string' || typeof child === 'number' ? String(child) : child && typeof child === 'object' ? says(child as ReactTestInstance) : '')).join('')
  : '';
const buttonSaying = (renderer: ReactTestRenderer, label: string) => renderer.root.findAll(node => node.type === 'button' && says(node) === label)[0];

test('the page draws what the daemon sends, repeats its reason for a refused layout, and follows the Goal after an action', async context => {
  const globals = globalThis as Record<string, unknown>;
  const savedDocument = globals.document;
  globals.document = { addEventListener() {}, removeEventListener() {}, body: { style: {} }, activeElement: null };
  // What the daemon makes for a Goal that has no loop: one metric with no reading, and a way to probe.
  const made = (stage: GoalSurfaceStage) => ({
    ok: true, goalId: 'g', stage, source: 'synthesized', updatedAt: '2026-12-09T10:40:00Z',
    surface: spec([
      { id: 'root', type: 'Stack', children: ['kpis', 'act'] },
      { id: 'kpis', type: 'Grid', columns: 1, children: ['m1'] },
      {
        id: 'm1', type: 'MetricCard', label: bind('/metric/label'), value: bind('/metric/current'), unit: bind('/metric/unit'), delta: bind('/metric/delta'),
        freshness: bind('/metric/freshness'), sparkline: bind('/metric/history'), note: bind('/metric/reason'),
      },
      {
        id: 'act', type: 'ActionBar', hint: 'Telemetry is unavailable; retry the probe before deciding.',
        actions: [{ label: 'Run probe', actionId: 'run_probe', style: 'secondary' }, { label: 'Continue to options', actionId: 'advance_stage', style: 'positive' }],
      },
    ]),
    dataModel: {
      goal: { id: 'g', title: 'T', sinceDelta: 'No observations yet', stage, kind: 'goal' },
      metric: { label: 'Outcome metric', current: null, unit: '', target: null, direction: 'higher_is_better', reason: 'No telemetry connected', freshness: 'unavailable', history: [] },
      evidence: [], selectedSolutionId: null, solutions: [], checklist: [], hypotheses: [], memory: [], loop: null,
    },
    loop: null, activeCycle: null,
  });
  const REFUSED = 'Stored surface override was rejected: Component "frame" uses a disallowed type: Iframe';
  let stage: GoalSurfaceStage = 'explore';
  let refused = true;
  const answers: Record<string, () => unknown> = {
    'GET /api/loopx/status.json?goal_id=g': () => ({ goal_filter: 'g', attention_queue: { items: [{ goal_id: 'g', status: 'active_state_agent_todo', activation_state: 'active' }] } }),
    'GET /api/loopx/goal-surfaces/g': () => ({ ...made(stage), ...(stage === 'explore' && refused ? { validationError: REFUSED } : {}) }),
    'GET /api/loopx/goal-surfaces/g?stage=watch': () => made('watch'),
    'GET /api/loopx/stitch-loops?goalId=g': () => ({ ok: true, loops: [] }),
  };
  const calls: string[] = [];
  context.mock.method(globalThis, 'fetch', async (input: unknown, init?: RequestInit) => {
    assert.ok(String(input).startsWith('http://hub.test/api/'), `all reads and writes use the API base: ${String(input)}`);
    const key = `${init?.method ?? 'GET'} ${String(input).slice('http://hub.test'.length)}`;
    calls.push(`${key}${init?.body ? ` ${String(init.body)}` : ''}`);
    const answer = answers[key]?.();
    return answer instanceof Response ? answer : Response.json(answer ?? { error: `unexpected request: ${key}` }, { status: answer === undefined ? 500 : 200 });
  });
  try {
    const api = new Api('token', 'http://hub.test');
    let changed = 0;
    const renderer = await render(React.createElement(GoalSurfaceRenderer, {
      api, goalId: 'g', onClassic: () => {}, onChanged: () => { changed += 1; },
      renderExploration: detail => 'Explore ' + detail.goalId,
    }));
    await settle();
    const shown = () => words(renderer.toJSON());
    const stageButton = (name: GoalSurfaceStage) => renderer.root.findAll(node => node.props['data-testid'] === `goal-surface-stage-${name}`)[0];
    const refuse = () => { stage = 'decide'; return { ...made('decide'), toast: 'Switched to decide' }; };
    const surfaceReads = () => calls.filter(call => call.startsWith('GET /api/loopx/goal-surfaces/g'));

    // The daemon's layout is drawn as sent, under its reason for refusing the saved one.
    assert.equal(renderer.root.findAllByType('details').length, 0);
    assert.equal(renderer.root.findAll(node => node.props.className === 'gs-refused').length, 1);
    assert.ok(shown().includes(t('a2ui.issue.hub_refused', REFUSED)), shown().slice(0, 400));
    assert.equal(renderer.root.findAll(node => node.props.className === 'gs-canvas').length, 1);
    assert.equal(renderer.root.findAll(node => node.props.className === 'gs-source')[0].props['data-source'], 'synthesized');
    assert.equal(renderer.root.findAll(node => node.props.className === 'gs-metric-num').length, 0, 'a metric with no reading is not a number');
    assert.equal(renderer.root.findAll(node => node.props.className === 'gs-grid')[0].props['data-columns'], 1);
    assert.equal(byAction(renderer, 'run_probe')[0].props.className, 'ghost', 'the daemon\'s plain button');
    assert.equal(byAction(renderer, 'advance_stage')[0].props.className, 'primary', 'the daemon\'s filled button');

    // The way out is to forget the saved layout. It asks first, and the refusal is gone for good afterwards.
    await act(async () => { buttonSaying(renderer, t('a2ui.action.reset_surface')).props.onClick(); });
    assert.ok(says(renderer.root).includes(t('a2ui.confirm.reset.title')));
    answers['POST /api/loopx/goal-surfaces/g/action'] = () => { refused = false; return { ...made(stage), toast: 'Synthesized surface restored' }; };
    await act(async () => { buttonSaying(renderer, t('a2ui.confirm.reset.ok')).props.onClick(); });
    await settle();
    assert.deepEqual(calls.filter(call => call.startsWith('POST')), ['POST /api/loopx/goal-surfaces/g/action {"actionId":"reset_surface","payload":{"stage":"explore"}}']);
    assert.equal(renderer.root.findAll(node => node.props.className === 'gs-refused').length, 0);
    assert.match(shown(), /已恢复默认工作面/);
    assert.doesNotMatch(shown(), /Synthesized surface restored/);
    const posts = () => calls.filter(call => call.startsWith('POST')).slice(1);

    // No telemetry: real Goal actions first, native controls still reachable on demand.
    const monitoring = () => renderer.root.findAllByProps({ className: 'goal-home-monitoring' });
    assert.equal(shown().includes('Explore g'), false);
    await act(async () => renderer.root.findByProps({ className: 'gs-tool gs-explore' }).props.onClick());
    assert.ok(shown().includes('Explore g'));
    assert.equal(monitoring()[0].props.hidden, true);
    assert.equal(monitoring()[0].findAllByProps({ 'data-action': 'run_probe' }).length, 1);
    const fixture = made('explore');
    const readSurface = answers['GET /api/loopx/goal-surfaces/g'];
    const refresh = async (override: object) => {
      answers['GET /api/loopx/goal-surfaces/g'] = () => ({ ...fixture, ...override });
      await act(async () => { renderer.root.findByProps({ 'aria-label': t('a2ui.refresh') }).props.onClick(); });
      await settle();
    };
    const detailPath = 'GET /api/loopx/status.json?goal_id=g';
    const readDetail = answers[detailPath];
    answers[detailPath] = () => Response.json({}, { status: 502 });
    await refresh({});
    assert.ok(shown().includes(t('loopx.home.readFailed')));
    assert.ok(!shown().includes('Explore g'));
    assert.equal(byAction(renderer, 'run_probe').length, 1, 'the independent, valid surface remains available');
    answers[detailPath] = readDetail;
    await act(async () => buttonSaying(renderer, t('common.retry')).props.onClick());
    await settle();
    assert.ok(shown().includes('Explore g'));
    assert.ok(!shown().includes(t('loopx.home.readFailed')));
    assert.equal(posts().length, 0);
    await refresh({ source: 'agent_override' });
    assert.equal(monitoring().length, 0);
    assert.equal(byAction(renderer, 'run_probe').length, 1);
    assert.equal(renderer.root.findAllByProps({ className: 'gs-refused' }).length, 0);
    for (const change of [
      { loop: { id: 'loop' } }, { activeCycle: { id: 'active' } },
      { dataModel: { ...fixture.dataModel, evidence: [{ source: 'review', severity: 'low', title: 'Checked', detail: 'Notes' }] } },
      { dataModel: { ...fixture.dataModel, metric: { ...fixture.dataModel.metric, current: 0 } } },
      { dataModel: { ...fixture.dataModel, metric: { ...fixture.dataModel.metric, history: [null, 0] } } },
    ]) {
      await refresh(change);
      assert.equal(monitoring().length, 1);
      assert.equal(monitoring()[0].props.hidden, true);
      assert.equal(monitoring()[0].findAllByProps({ 'data-action': 'run_probe' }).length, 1);
      assert.equal(monitoring()[0].findAllByProps({ 'data-action': 'advance_stage' }).length, 1);
      assert.equal(renderer.root.findAllByProps({ className: 'gs-refused' }).length, 0);
    }
    await refresh({ dataModel: { ...fixture.dataModel, checklist: [{ id: 'item', text: 'Read the draft', owner: 'user', done: false }] } });
    assert.equal(monitoring().length, 1);
    answers['GET /api/loopx/goal-surfaces/g'] = readSurface;

    // A probe needs a loop: on a Goal that has none, the way to attach one opens instead of a failed request.
    await act(async () => { byAction(renderer, 'run_probe')[0].props.onClick(); });
    assert.ok(says(renderer.root).includes(t('a2ui.loop.attach')), 'the attach dialog is up');
    assert.ok(renderer.root.findAll(node => node.type === 'input').length >= 2, 'a repository and an address can be named');
    assert.equal(posts().length, 0);
    await act(async () => { buttonSaying(renderer, t('common.cancel')).props.onClick(); });

    // Moving on asks first, in the words of the stage it moves to.
    await act(async () => { byAction(renderer, 'advance_stage')[0].props.onClick(); });
    assert.ok(says(renderer.root).includes(t('a2ui.confirm.advance.title', t('a2ui.stage.decide'))));
    assert.equal(posts().length, 0, 'nothing is sent before it is confirmed');
    answers['POST /api/loopx/goal-surfaces/g/action'] = refuse;
    await act(async () => { buttonSaying(renderer, t('a2ui.confirm.advance.ok')).props.onClick(); });
    await settle();
    assert.deepEqual(posts(), ['POST /api/loopx/goal-surfaces/g/action {"actionId":"advance_stage"}']);
    assert.match(shown(), /已切换到「拍板」/);
    assert.equal(stageButton('decide').props['data-current'], true, 'the Goal is followed to its new stage');
    assert.equal(renderer.root.findAll(node => node.props.className === 'gs-refused').length, 0, 'the refusal belonged to the stage left behind');
    assert.equal(surfaceReads().at(-1), 'GET /api/loopx/goal-surfaces/g', 'read back as the Goal stands, not as the page was looking at it');
    assert.ok(changed >= 1, 'the reader is told the Goal changed');

    // A saved layout may still contain an advance button. It cannot make Watch loop back to Explore.
    await act(async () => { stageButton('watch').props.onClick(); });
    await settle();
    assert.equal(surfaceReads().at(-1), 'GET /api/loopx/goal-surfaces/g?stage=watch');
    const before = calls.length;
    answers['POST /api/loopx/goal-surfaces/g/action?stage=watch'] = () => Response.json({ ok: false, error: 'Watch is terminal; probe to open a new cycle' }, { status: 409 });
    await act(async () => { byAction(renderer, 'advance_stage')[0].props.onClick(); });
    assert.ok(says(renderer.root).includes(t('a2ui.confirm.advance.title', t('a2ui.stage.watch'))));
    await act(async () => { buttonSaying(renderer, t('a2ui.confirm.advance.ok')).props.onClick(); });
    await settle();
    assert.ok(calls.includes('POST /api/loopx/goal-surfaces/g/action?stage=watch {"actionId":"advance_stage"}'));
    assert.equal(stage, 'decide', 'a refused action does not mutate the Goal');
    assert.equal(stageButton('watch').props['aria-pressed'], true, 'the selected view stays on Watch');
    assert.equal(stageButton('decide').props['data-current'], true, 'the actual Goal stage is not guessed');
    assert.ok(shown().includes(t('a2ui.action.failed', 'Watch is terminal; probe to open a new cycle')), shown().slice(0, 600));
    assert.ok(calls.slice(before).includes('GET /api/loopx/goal-surfaces/g?stage=watch'), 'failure reads back the selected stage');
    assert.equal(renderer.root.findAll(node => node.props.className === 'gs-canvas').length, 1, 'the surface stays on screen');
    await unmountAll();
  } finally {
    if (savedDocument === undefined) delete globals.document;
    else globals.document = savedDocument;
  }
});

const stageSpec = (surfaceId: string, bannerTitle: string): A2UISurfaceSpec => ({
  version: A2UI_VERSION,
  surfaceId,
  catalogId: A2UI_CATALOG_ID,
  rootId: 'root',
  components: [
    { id: 'root', type: 'Stack', children: ['banner'] },
    { id: 'banner', type: 'StatusBanner', tone: 'info', title: bannerTitle },
  ],
});

const stageEnvelope = (goalId: string, stage: GoalSurfaceStage, surface: A2UISurfaceSpec) => ({
  ok: true,
  goalId,
  stage,
  source: 'agent_override' as const,
  updatedAt: '2026-12-12T01:00:00Z',
  surface,
  dataModel: {
    goal: { id: goalId, title: `Goal ${goalId}`, sinceDelta: 'Up to date', stage, kind: 'goal' },
    metric: { label: 'Outcome metric', current: 0.42, unit: '%', target: 0.2, direction: 'lower_is_better' as const, reason: '', freshness: 'fresh' as const, history: [0.5, 0.42] },
    evidence: [], selectedSolutionId: null, solutions: [], checklist: [], hypotheses: [], memory: [], loop: null,
  },
  loop: null,
  activeCycle: null,
});

const stageDoc = (goalId: string, stage: GoalSurfaceStage, surface: A2UISurfaceSpec): GoalSurfaceDocument => ({
  goalId,
  stage,
  source: 'agent_override',
  updatedAt: '2026-12-12T01:00:00Z',
  surface,
  dataModel: stageEnvelope(goalId, stage, surface).dataModel,
});

const prettyJson = (value: unknown) => JSON.stringify(value, null, 2);

test('inspector preserves per-stage drafts across preview switches and never saves an Explore draft over Decide', async context => {
  const overrides: Record<GoalSurfaceStage, A2UISurfaceSpec> = {
    explore: stageSpec('explore-orig', 'Explore Original'),
    decide: stageSpec('decide-orig', 'Decide Original'),
    review: stageSpec('review-orig', 'Review Original'),
    watch: stageSpec('watch-orig', 'Watch Original'),
  };
  let storedStage: GoalSurfaceStage = 'explore';
  const puts: Array<{ stage: GoalSurfaceStage; surfaceId: string; title: string }> = [];
  let nextLoops: Promise<Response> | undefined;

  context.mock.method(globalThis, 'fetch', async (input: unknown, init?: RequestInit) => {
    const url = new URL(String(input));
    const method = init?.method ?? 'GET';
    if (method === 'GET' && url.pathname === '/api/loopx/status.json') {
      return Response.json({ goal_filter: 'g', attention_queue: { items: [{ goal_id: 'g', status: 'active_state_agent_todo', activation_state: 'active' }] } });
    }
    if (method === 'GET' && url.pathname === '/api/loopx/stitch-loops') {
      return nextLoops ?? Response.json({ ok: true, loops: [] });
    }
    if (method === 'GET' && url.pathname === '/api/loopx/goal-surfaces/g') {
      const requested = (url.searchParams.get('stage') as GoalSurfaceStage | null) ?? storedStage;
      return Response.json(stageEnvelope('g', requested, overrides[requested]));
    }
    if (method === 'PUT' && url.pathname === '/api/loopx/goal-surfaces/g') {
      const body = JSON.parse(String(init?.body ?? '{}')) as { stage: GoalSurfaceStage; surface: A2UISurfaceSpec };
      overrides[body.stage] = body.surface;
      storedStage = body.stage;
      const banner = body.surface.components.find(item => item.id === 'banner') as { title?: string } | undefined;
      puts.push({ stage: body.stage, surfaceId: body.surface.surfaceId, title: String(banner?.title ?? '') });
      return Response.json({ ...stageEnvelope('g', body.stage, body.surface), toast: 'Goal surface saved' });
    }
    return Response.json({ error: `unexpected ${method} ${url.pathname}` }, { status: 500 });
  });

  const api = new Api('token', 'http://hub.test');
  const renderer = await render(React.createElement(GoalSurfaceRenderer, { api, hostId: 'local', goalId: 'g', onClassic: () => {} }));
  await settle();

  const stageBtn = (name: GoalSurfaceStage) => renderer.root.findAll(node => node.props['data-testid'] === `goal-surface-stage-${name}`)[0];
  const inspectorToggle = () => renderer.root.findByProps({ 'aria-label': t('a2ui.inspector.open') });
  const textarea = () => renderer.root.findAll(node => node.type === 'textarea' && node.props.className === 'gs-json')[0];
  const saveButton = () => renderer.root.findAll(node => node.props['data-testid'] === 'gs-inspector-save')[0];
  const stageBadge = () => renderer.root.findAll(node => node.props['data-testid'] === 'gs-inspector-stage')[0];

  await act(async () => { inspectorToggle().props.onClick(); });
  assert.equal(stageBadge().props['data-stage'], 'explore');
  assert.equal(textarea().props.value, prettyJson(overrides.explore));
  assert.equal(saveButton().props.disabled, true);

  // Edit Explore to a valid unsaved draft.
  const exploreDraft = stageSpec('explore-draft', 'Explore Draft Edited');
  await act(async () => { textarea().props.onChange({ target: { value: prettyJson(exploreDraft) } }); });
  assert.equal(saveButton().props.disabled, false);
  assert.equal(saveButton().props['data-stage'], 'explore');

  // A manual reload blocks writes. A superseding Goal update also hides stale data.
  let finish!: (response: Response) => void;
  nextLoops = new Promise(resolve => { finish = resolve; });
  await act(async () => renderer.root.findByProps({ 'aria-label': t('a2ui.refresh') }).props.onClick());
  assert.equal(saveButton().props.disabled, true);
  await act(async () => saveButton().props.onClick());
  await act(async () => renderer.update(React.createElement(GoalSurfaceRenderer, {
    api, hostId: 'local', goalId: 'g', refreshKey: 1, onClassic: () => {},
  })));
  assert.equal(textarea(), undefined);
  assert.equal(saveButton(), undefined);
  assert.equal(renderer.root.findAllByProps({ className: 'gs-canvas' }).length, 0);
  await act(async () => finish(Response.json({}, { status: 503 })));
  await settle();
  assert.equal(saveButton(), undefined);
  nextLoops = undefined;
  await act(async () => buttonSaying(renderer, t('common.retry')).props.onClick());
  await settle();
  assert.equal(textarea().props.value, prettyJson(exploreDraft), 'draft survives refresh and retry');
  assert.equal(puts.length, 0);

  // Switch preview to Decide while Explore has an unsaved draft.
  await act(async () => { stageBtn('decide').props.onClick(); });
  await settle();
  assert.equal(stageBadge().props['data-stage'], 'decide');
  assert.equal(textarea().props.value, prettyJson(overrides.decide), 'Decide preview loads Decide document, not stale Explore draft');
  assert.equal(saveButton().props.disabled, true, 'Save is disabled on clean Decide preview');
  assert.ok(words(renderer.toJSON()).includes(t('a2ui.inspector.otherDrafts', t('a2ui.stage.explore'))), 'footer notes unsaved draft on Explore');

  // Clicking disabled Save on Decide performs no write and never overwrites Decide.
  await act(async () => { saveButton().props.onClick(); });
  await settle();
  assert.equal(puts.length, 0);
  assert.equal((overrides.decide.components[1] as { title?: string }).title, 'Decide Original');

  // Editing and saving on Decide writes strictly to Decide and leaves Explore's persisted override and draft intact.
  const decideDraft = stageSpec('decide-v2', 'Decide Saved v2');
  await act(async () => { textarea().props.onChange({ target: { value: prettyJson(decideDraft) } }); });
  assert.equal(saveButton().props.disabled, false);
  assert.equal(saveButton().props['data-stage'], 'decide');
  await act(async () => { saveButton().props.onClick(); });
  await settle();
  assert.deepEqual(puts, [{ stage: 'decide', surfaceId: 'decide-v2', title: 'Decide Saved v2' }]);
  assert.equal((overrides.explore.components[1] as { title?: string }).title, 'Explore Original');

  // Switching back to Explore restores Explore's unsaved draft and saves strictly to Explore without touching Decide.
  await act(async () => { stageBtn('explore').props.onClick(); });
  await settle();
  assert.equal(stageBadge().props['data-stage'], 'explore');
  assert.equal(textarea().props.value, prettyJson(exploreDraft), 'unsaved Explore draft is preserved across preview switch');
  assert.equal(saveButton().props.disabled, false);
  await act(async () => { saveButton().props.onClick(); });
  await settle();
  assert.deepEqual(puts, [
    { stage: 'decide', surfaceId: 'decide-v2', title: 'Decide Saved v2' },
    { stage: 'explore', surfaceId: 'explore-draft', title: 'Explore Draft Edited' },
  ]);
  assert.equal((overrides.explore.components[1] as { title?: string }).title, 'Explore Draft Edited');
  assert.equal((overrides.decide.components[1] as { title?: string }).title, 'Decide Saved v2');
  await unmountAll();
});

test('in-flight inspector save completing after switching stage never clobbers target stage view or draft', async context => {
  const overrides: Record<GoalSurfaceStage, A2UISurfaceSpec> = {
    explore: stageSpec('explore-orig', 'Explore Original'),
    decide: stageSpec('decide-orig', 'Decide Original'),
    review: stageSpec('review-orig', 'Review Original'),
    watch: stageSpec('watch-orig', 'Watch Original'),
  };
  let storedStage: GoalSurfaceStage = 'explore';
  let resolveExplorePut!: () => void;
  let rejectExploreSecondPut!: (error: Error) => void;
  let putAttempt = 0;

  context.mock.method(globalThis, 'fetch', async (input: unknown, init?: RequestInit) => {
    const url = new URL(String(input));
    const method = init?.method ?? 'GET';
    if (method === 'GET' && url.pathname === '/api/loopx/status.json') {
      return Response.json({ goal_filter: 'g', attention_queue: { items: [{ goal_id: 'g', status: 'active_state_agent_todo', activation_state: 'active' }] } });
    }
    if (method === 'GET' && url.pathname === '/api/loopx/stitch-loops') {
      return Response.json({ ok: true, loops: [] });
    }
    if (method === 'GET' && url.pathname === '/api/loopx/goal-surfaces/g') {
      const requested = (url.searchParams.get('stage') as GoalSurfaceStage | null) ?? storedStage;
      return Response.json(stageEnvelope('g', requested, overrides[requested]));
    }
    if (method === 'PUT' && url.pathname === '/api/loopx/goal-surfaces/g') {
      putAttempt += 1;
      const body = JSON.parse(String(init?.body ?? '{}')) as { stage: GoalSurfaceStage; surface: A2UISurfaceSpec };
      if (putAttempt === 1) {
        await new Promise<void>(resolve => { resolveExplorePut = resolve; });
        overrides[body.stage] = body.surface;
        storedStage = body.stage;
        return Response.json({ ...stageEnvelope('g', body.stage, body.surface), toast: 'Goal surface saved' });
      }
      await new Promise<void>((_resolve, reject) => { rejectExploreSecondPut = reject; });
      return Response.json({ ok: false, error: 'unexpected' }, { status: 500 });
    }
    return Response.json({ error: `unexpected ${method} ${url.pathname}` }, { status: 500 });
  });

  const api = new Api('token', 'http://hub.test');
  const renderer = await render(React.createElement(GoalSurfaceRenderer, { api, hostId: 'local', goalId: 'g', onClassic: () => {} }));
  await settle();

  const stageBtn = (name: GoalSurfaceStage) => renderer.root.findAll(node => node.props['data-testid'] === `goal-surface-stage-${name}`)[0];
  const textarea = () => renderer.root.findAll(node => node.type === 'textarea' && node.props.className === 'gs-json')[0];
  const saveButton = () => renderer.root.findAll(node => node.props['data-testid'] === 'gs-inspector-save')[0];
  const stageBadge = () => renderer.root.findAll(node => node.props['data-testid'] === 'gs-inspector-stage')[0];
  const footStatus = () => renderer.root.findAll(node => node.props.className === 'gs-inspector-foot')[0].findAll(node => node.props.role === 'status')[0];

  await act(async () => { renderer.root.findByProps({ 'aria-label': t('a2ui.inspector.open') }).props.onClick(); });

  // Start a slow save on Explore.
  const exploreSaved = stageSpec('explore-slow', 'Explore Slow Saved');
  await act(async () => { textarea().props.onChange({ target: { value: prettyJson(exploreSaved) } }); });
  await act(async () => { saveButton().props.onClick(); });
  assert.equal(says(footStatus()), t('a2ui.inspector.saving'));

  // While Explore's save is still in flight, switch preview to Decide and start editing Decide.
  await act(async () => { stageBtn('decide').props.onClick(); });
  await settle();
  assert.equal(stageBadge().props['data-stage'], 'decide');
  assert.equal(textarea().props.value, prettyJson(overrides.decide));
  assert.notEqual(says(footStatus()), t('a2ui.inspector.saving'), 'Explore saving status does not bleed into Decide');

  const decideWip = stageSpec('decide-wip', 'Decide Unsaved WIP');
  await act(async () => { textarea().props.onChange({ target: { value: prettyJson(decideWip) } }); });
  assert.equal(says(footStatus()), t('a2ui.inspector.unsaved'));

  // Resolve Explore's slow save: Decide view, editor text, and dirty state must remain untouched.
  await act(async () => { resolveExplorePut(); await tick(); await tick(); });
  await settle();
  assert.equal(stageBtn('decide').props['aria-pressed'], true, 'Decide preview is not yanked back to Explore');
  assert.equal(stageBadge().props['data-stage'], 'decide');
  assert.equal(textarea().props.value, prettyJson(decideWip), 'Decide WIP draft is not clobbered');
  assert.equal(says(footStatus()), t('a2ui.inspector.unsaved'), 'Explore saved note does not overwrite Decide status');
  assert.equal((overrides.explore.components[1] as { title?: string }).title, 'Explore Slow Saved');
  assert.equal((overrides.decide.components[1] as { title?: string }).title, 'Decide Original');

  // Switch back to Explore: Explore now reads back the newly saved surface cleanly, then test a slow failed save race.
  await act(async () => { stageBtn('explore').props.onClick(); });
  await settle();
  assert.equal(textarea().props.value, prettyJson(exploreSaved));
  assert.equal(saveButton().props.disabled, true);

  const exploreFailDraft = stageSpec('explore-fail', 'Explore Will Fail');
  await act(async () => { textarea().props.onChange({ target: { value: prettyJson(exploreFailDraft) } }); });
  await act(async () => { saveButton().props.onClick(); });
  await act(async () => { stageBtn('decide').props.onClick(); });
  await settle();
  await act(async () => { rejectExploreSecondPut(new Error('network blip')); await tick(); await tick(); });
  assert.equal(stageBadge().props['data-stage'], 'decide');
  assert.equal(textarea().props.value, prettyJson(decideWip));
  assert.equal(says(footStatus()), t('a2ui.inspector.unsaved'), 'Explore save failure does not bleed into Decide');
  await unmountAll();
});

test('inspector isolates drafts and in-flight saves across host and goal switches', async () => {
  const hostAGoal1 = stageSpec('hA-g1', 'Host A Goal 1');
  const hostBGoal1 = stageSpec('hB-g1', 'Host B Goal 1');
  const hostAGoal2 = stageSpec('hA-g2', 'Host A Goal 2');
  const savedCalls: Array<{ stage: GoalSurfaceStage; scope: GoalSurfaceInspectorScope }> = [];
  const putCalls: Array<{ goalId: string; stage?: GoalSurfaceStage; surfaceId: string }> = [];
  let resolveSlowPut!: () => void;

  const fakeApi = {
    putGoalSurface: async (goalId: string, surface: A2UISurfaceSpec, stage?: GoalSurfaceStage) => {
      putCalls.push({ goalId, stage, surfaceId: surface.surfaceId });
      await new Promise<void>(resolve => { resolveSlowPut = resolve; });
      return stageEnvelope(goalId, stage ?? 'explore', surface);
    },
  } as unknown as Api;

  const inspectorElement = (hostId: string | null, goalId: string, surface: A2UISurfaceSpec) =>
    React.createElement(GoalSurfaceInspector, {
      api: fakeApi,
      hostId,
      goalId,
      stage: 'explore',
      shown: stageDoc(goalId, 'explore', surface),
      refused: null,
      writable: true,
      onSaved: (stage, scope) => { savedCalls.push({ stage, scope }); },
    });

  const renderer = await render(inspectorElement('host-a', 'g-1', hostAGoal1));
  const textarea = () => renderer.root.findAll(node => node.type === 'textarea' && node.props.className === 'gs-json')[0];
  const saveButton = () => renderer.root.findAll(node => node.props['data-testid'] === 'gs-inspector-save')[0];
  const footStatus = () => renderer.root.findAll(node => node.props.className === 'gs-inspector-foot')[0].findAll(node => node.props.role === 'status')[0];

  // Edit in (host-a, g-1, explore).
  const editedHostAGoal1 = stageSpec('hA-g1-edited', 'Host A Goal 1 Edited');
  await act(async () => { textarea().props.onChange({ target: { value: prettyJson(editedHostAGoal1) } }); });
  assert.equal(saveButton().props.disabled, false);

  // Switch host to host-b (same goalId g-1): draft must be completely isolated.
  await act(async () => { renderer.update(inspectorElement('host-b', 'g-1', hostBGoal1)); });
  assert.equal(textarea().props.value, prettyJson(hostBGoal1), 'switching host loads host-b document cleanly');
  assert.equal(saveButton().props.disabled, true);
  assert.equal(says(footStatus()), '', 'host-a draft is not announced under host-b');

  // Switch goal to g-2 (back on host-a): draft must also be isolated across goals.
  await act(async () => { renderer.update(inspectorElement('host-a', 'g-2', hostAGoal2)); });
  assert.equal(textarea().props.value, prettyJson(hostAGoal2), 'switching goal loads g-2 document cleanly');
  assert.equal(saveButton().props.disabled, true);
  assert.equal(says(footStatus()), '', 'g-1 draft is not announced under g-2');

  // Switch back to (host-a, g-1), trigger an in-flight save, then switch to (host-a, g-2) before it settles.
  await act(async () => { renderer.update(inspectorElement('host-a', 'g-1', hostAGoal1)); });
  assert.equal(textarea().props.value, prettyJson(editedHostAGoal1), 'original (host-a, g-1) draft is preserved');
  await act(async () => { saveButton().props.onClick(); });
  await act(async () => { renderer.update(inspectorElement('host-a', 'g-2', hostAGoal2)); });
  assert.equal(textarea().props.value, prettyJson(hostAGoal2));
  assert.equal(says(footStatus()), '');

  await act(async () => { resolveSlowPut(); await tick(); await tick(); });
  assert.deepEqual(putCalls, [{ goalId: 'g-1', stage: 'explore', surfaceId: 'hA-g1-edited' }]);
  assert.deepEqual(savedCalls, [{ stage: 'explore', scope: { hostKey: 'host-a', goalId: 'g-1', stage: 'explore' } }]);
  assert.equal(textarea().props.value, prettyJson(hostAGoal2), 'completing g-1 save does not clobber g-2 editor');
  assert.equal(says(footStatus()), '', 'completing g-1 save does not overwrite g-2 status');
  await unmountAll();
});

test('live metadata and stream data are checked independently of the surface layout', async context => {
  const generation = { status: 'ready', agent: 'writer', model: null, startedAt: 'start', finishedAt: 'finish' };
  const meta = { generation, authoredBy: 'writer', revision: 3, reactive: true, stateHash: 'a', overrideStateHash: 'b' };
  const envelope = { ...stageEnvelope('g/a', 'review', valid()), ...meta };
  const read = readGoalSurfaceDocument(envelope, 'g/a', 'explore');
  assert.ok('document' in read);
  for (const [key, value] of Object.entries(meta)) assert.deepEqual(read.document[key as keyof GoalSurfaceDocument], value);
  const event = { goalId: 'g/a', stage: null, status: 'reset', revision: 0, source: 'synthesized' };
  assert.deepEqual(readGoalSurfaceChangedEvent({ ...event, surface: valid(), get error() { throw new Error('accessor'); } }), event);
  for (const patch of [{ goalId: '' }, { stage: 'unknown' }, { revision: 0.1 }, { status: 'idle' }, { source: null }, { error: {} }, { detail: [] }]) {
    assert.equal(readGoalSurfaceChangedEvent({ ...event, ...patch }), null);
  }
  const opts = { stage: 'review', instruction: 'Show changes', agent: 'writer', model: null, reactive: false } as const;
  const signal = new AbortController().signal;
  context.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    assert.equal(path, '/api/loopx/goal-surfaces/g%2Fa/generate');
    assert.equal(init.method, 'POST');
    assert.deepEqual(JSON.parse(String(init.body)), opts);
    assert.equal(init.signal, signal);
    return Response.json(envelope);
  });
  assert.deepEqual(await new Api('').generateGoalSurface('g/a', opts, signal), envelope);
});

test('opening and refreshing a persisted reactive layout never opts the reader into paid refreshes', async context => {
  const api = new Api('');
  const calls: string[] = [];
  context.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    calls.push(init.method + ' ' + path);
    return Response.json({ goalId: 'g', reactive: true });
  });
  const stream = context.mock.method(api, 'stream', async () => {});
  for (let i = 0; i < 2; i++) await api.getGoalSurface('g', undefined, new AbortController().signal);
  assert.deepEqual(calls, Array(2).fill('GET /api/loopx/goal-surfaces/g'));
  assert.equal(stream.mock.callCount(), 0);
});

test('Goal Home swaps the editorial view for a visible custom layout and resets only its stage', async context => {
  const globals = globalThis as Record<string, unknown>;
  const savedDocument = globals.document;
  globals.document = { addEventListener() {}, removeEventListener() {}, body: { style: {} }, activeElement: null };
  context.after(async () => { await unmountAll(); globals.document = savedDocument; });
  let revision = 0;
  let generation = 0;
  let answer!: () => void;
  const posts: unknown[] = [];
  const envelope = () => ({
    ...stageEnvelope('g', 'explore', revision ? spec([
      { id: 'root', type: 'Stack', children: ['banner', 'grid', 'checks', 'actions'] },
      { id: 'banner', type: 'StatusBanner', title: bind('/goal/title'), subtitle: bind('/goal/recommendedAction') },
      { id: 'grid', type: 'Grid', columns: 3, children: ['failed', 'review', 'done'] },
      { id: 'failed', type: 'MetricCard', label: '失败任务', value: bind('/executionTasks/failed') },
      { id: 'review', type: 'MetricCard', label: '待验收', value: bind('/executionTasks/awaitingReview') },
      { id: 'done', type: 'MetricCard', label: '已完成', value: bind('/executionTasks/completed') },
      { id: 'checks', type: 'DeliveryChecks', checks: bind('/deliveryChecks') },
      { id: 'actions', type: 'ActionBar', actions: [
        { actionId: 'regenerate_surface', label: 'Try', payload: { stage: 'watch', reactive: true, agent: 'foreign' } },
      ] },
    ]) : valid()),
    dataModel: { ...stageEnvelope('g', 'explore', valid()).dataModel, executionTasks: {
      total: 10, completed: 8, awaitingReview: 2, running: 0, failed: 0, updatedAt: 'now', items: [],
    } },
    revision, source: revision ? 'agent_override' : 'synthesized', authoredBy: revision ? 'writer' : null,
    stateHash: 'new', overrideStateHash: revision ? 'old' : null, reactive: false, generation: { status: 'idle' },
  });
  context.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    if (path.includes('status.json')) return Response.json({ goal_filter: 'g', attention_queue: { items: [{ goal_id: 'g', activation_state: 'active' }] } });
    if (path.includes('stitch-loops')) return Response.json({ ok: true, loops: [] });
    if (init.method === 'POST') {
      posts.push([path, JSON.parse(String(init.body))]);
      if (path.endsWith('/generate')) {
        generation++;
        if (generation === 1) await new Promise<void>(resolve => { answer = resolve; });
        if (generation === 2) return Response.json({ error: 'generation_timeout' }, { status: 504 });
        revision++;
        return Response.json({ ...envelope(), toast: 'Goal surface generated' });
      } else revision = 0;
    }
    return Response.json(envelope());
  });
  const renderer = await render(details({ goalId: 'g', goal, directReader: true, surfaceApi: new Api(''), threads: [], onBrowseFiles() {} }));
  const click = async (button: ReactTestInstance) => { await act(async () => { button.props.onClick(); }); await settle(); };
  const tool = (id: string) => renderer.root.findByProps({ 'data-testid': 'goal-surface-' + id });
  const home = () => renderer.root.findAllByProps({ className: 'gs-tool gs-explore' })[0];
  const bar = () => renderer.root.findByProps({ className: 'gs' });
  await settle();
  assert.deepEqual(posts, []);
  const editorial = () => renderer.root.findAllByProps({ className: 'gs-overview' });
  const caption = () => renderer.root.findByProps({ className: 'gs-caption' });
  assert.equal(editorial().length, 1);
  assert.ok(editorial()[0].findByProps({ className: 'gs-focus' }));
  assert.ok(says(caption()).includes(t('loopx.home.live')));
  const initial = home();
  assert.ok(initial);
  await click(tool('regenerate'));
  assert.equal(home(), initial);
  assert.equal(bar().props['data-generating'], 'true');
  const progress = bar().findByProps({ className: 'gs-generating', role: 'status' });
  assert.equal(says(progress), t('a2ui.generation.running'));
  assert.ok(progress.findByType(IconSparkle));
  assert.equal(tool('regenerate').props.disabled, true);
  assert.equal(tool('regenerate').props['aria-label'], t('a2ui.action.regenerate_surface'));
  await click(tool('regenerate'));
  assert.deepEqual(posts, [['/api/loopx/goals/g/surface/generate', { stage: 'explore', reactive: false, async: true }]]);
  await act(async () => answer());
  await settle();
  assert.equal(editorial().length, 0);
  assert.equal(renderer.root.findAllByProps({ className: 'gs-focus' }).length, 0);
  const canvas = renderer.root.findByProps({ className: 'gs-canvas' });
  for (let node: ReactTestInstance | null = canvas; node; node = node.parent) assert.ok(!node.props.hidden);
  assert.match(says(canvas.findByType('h1')), /Goal g/);
  assert.deepEqual(canvas.findAllByProps({ className: 'gs-metric-num' }).map(says), ['0', '2', '8']);
  assert.ok(canvas.findByProps({ 'data-testid': 'goal-delivery' }));
  assert.ok(home(), 'exploration is available without replacing the primary layout');
  await click(home());
  assert.equal(renderer.root.findAllByProps({ className: 'gs-agent-surface' }).length, 0);
  assert.ok(renderer.root.findByProps({ className: 'goal-home' }));
  await click(home());
  assert.match(says(renderer.root.findByProps({ className: 'gs-agent-surface' })), /失败任务/);
  assert.match(says(caption()), /r1 \(writer\)/);
  assert.equal(caption().findByProps({ 'data-testid': 'goal-surface-reset' }), tool('reset'));
  assert.match(says(renderer.root), /已生成工作面/);
  assert.ok(says(renderer.root).includes(t('a2ui.source.stale')));
  assert.match(renderer.root.findByProps({ className: 'gs-source' }).props.title, /writer/);
  assert.equal(byAction(renderer, 'regenerate_surface').length, 0, 'a layout cannot add a second regeneration control');
  await click(tool('regenerate'));
  assert.deepEqual(posts[1], posts[0]);
  assert.ok(says(renderer.root).includes(t('a2ui.generation.timeout')));
  await click(tool('regenerate'));
  assert.match(says(renderer.root), /r2/);
  await click(tool('reset'));
  assert.equal(editorial().length, 1);
  assert.ok(editorial()[0].findByProps({ className: 'gs-hero' }));
  assert.ok(says(caption()).includes(t('loopx.home.live')));
  assert.doesNotMatch(says(renderer.root), /失败任务|writer/);
  assert.deepEqual(posts[3], ['/api/loopx/goal-surfaces/g/action', { actionId: 'reset_surface', payload: { stage: 'explore' } }]);
  assert.ok(home());
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'goal-surface-reset' }).length, 0);
});

test('the reader offers visible agents on demand, retries a failed choice and clears it on a different Goal', async context => {
  context.after(unmountAll);
  const api = new Api('');
  const agents = context.mock.method(api, 'agents', async () => [
    { id: 'codex', label: 'Codex', available: true }, { id: 'hidden', hidden: true, available: true }, { id: 'missing', available: false },
  ]);
  context.mock.method(api, 'listStitchLoops', async () => []);
  context.mock.method(api, 'getGoalDetail', async (goalId: string) => detail({ goalId }));
  context.mock.method(api, 'getGoalSurface', async (id: string) => ({ ...stageEnvelope(id, 'explore', valid()), generation: { status: 'idle' } }));
  const requests: Parameters<Api['generateGoalSurface']>[1][] = [];
  context.mock.method(api, 'generateGoalSurface', async (id: string, opts: Parameters<Api['generateGoalSurface']>[1]) => {
    requests.push(opts);
    if (requests.length === 1) throw new ApiError('generation_failed', { code: 'generation_failed', detail: 'codex: adapter exited' }, 502);
    return { ...stageEnvelope(id, 'explore', valid()), source: 'agent_override', generation: { status: 'ready' } };
  });
  const page = (goalId: string) => React.createElement(GoalSurfaceRenderer, { api, goalId, onClassic() {} });
  const renderer = await render(page('g'));
  const click = async (button: ReactTestInstance) => { await act(async () => button.props.onClick()); await settle(); };
  await click(renderer.root.findByProps({ 'data-testid': 'goal-reader-menu' }));
  assert.equal(agents.mock.callCount(), 0);
  await click(renderer.root.findByProps({ className: 'gs-agent' }));
  const items = renderer.root.findAllByProps({ role: 'menuitemradio' });
  assert.equal(items.length, 2);
  assert.match(says(items[1]), /Codex/);
  await click(items[1]);
  assert.equal(requests.length, 0);
  await click(buttonSaying(renderer, t('loopx.home.redraw')));
  assert.match(says(renderer.root.findByProps({ role: 'alert' })), /codex: adapter exited/);
  await click(buttonSaying(renderer, t('common.retry')));
  assert.doesNotMatch(says(renderer.root), /adapter exited/);
  assert.deepEqual(requests, Array(2).fill({ stage: 'explore', reactive: false, agent: 'codex', async: true }));
  await act(async () => renderer.update(page('other')));
  await settle();
  await click(renderer.root.findByProps({ 'data-testid': 'goal-surface-regenerate' }));
  assert.equal(requests[2]?.agent, undefined);
});

test('202 leaves the current Goal interactive until SSE replaces it, with scoped polling for missed events', async context => {
  context.after(unmountAll);
  context.mock.timers.enable({ apis: ['setInterval'] });
  const api = new Api('');
  context.mock.method(api, 'listStitchLoops', async () => []);
  context.mock.method(api, 'getGoalDetail', async () => detail({ goalId: 'g' }));
  let generation: GoalSurfaceDocument['generation'] = { status: 'idle' };
  let revision = 0, polls = 0, reads = 0, posts = 0;
  const current = () => ({
    ...stageEnvelope('g', 'explore', revision ? stageSpec('next', 'Layout ' + revision) : valid()),
    source: revision ? 'agent_override' : 'synthesized', generation, revision,
  });
  context.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    if (init.method === 'POST') {
      posts++;
      assert.equal(path, '/api/loopx/goals/g/surface/generate');
      assert.deepEqual(JSON.parse(String(init.body)), { stage: 'explore', reactive: false, async: true });
      generation = { status: 'generating' };
      if (posts === 2) return Response.json({ code: 'generation_conflict' }, { status: 409 });
      return Response.json({ ...current(), accepted: true, surface: stageSpec('old', 'Partial receipt') }, { status: 202 });
    }
    if (path === '/api/loopx/goal-surfaces/g?stage=explore&generation=1') {
      if (++polls === 1) throw new TypeError('Load failed');
      return Response.json({ goalId: 'g', stage: 'explore', generation });
    }
    reads++;
    return Response.json(current());
  });
  const page = (surfaceEvent?: GoalSurfaceChangedEvent) => React.createElement(GoalSurfaceRenderer, {
    api, goalId: 'g', surfaceEvent, onClassic() {},
  });
  const renderer = await render(page());
  const shown = () => says(renderer.root);
  const click = async (label: string) => { await act(async () => buttonSaying(renderer, label).props.onClick()); await settle(); };
  const advance = async (ms: number) => { await act(async () => context.mock.timers.tick(ms)); await settle(); };
  const canvas = renderer.root.findByProps({ className: 'gs-canvas' });
  await click(t('a2ui.action.regenerate_surface'));
  assert.equal(renderer.root.findByProps({ className: 'gs-canvas' }), canvas);
  assert.equal(byAction(renderer, 'advance_stage')[0].props.disabled, false);
  assert.equal(renderer.root.findByProps({ 'data-testid': 'goal-surface-stage-watch' }).props.disabled, false);
  assert.ok(shown().includes(t('a2ui.generation.running')));
  assert.doesNotMatch(shown(), /Partial receipt/);
  generation = { status: 'ready' };
  revision++;
  await act(async () => renderer.update(page({ goalId: 'g', stage: 'explore', status: 'ready', revision, source: 'agent_override' })));
  await settle();
  assert.match(shown(), /Layout 1/);
  assert.ok(shown().includes(t('loopx.home.cached', revision)));
  assert.ok(renderer.root.findByProps({ className: 'gs-caption' }).findByProps({ 'data-testid': 'goal-surface-reset' }));
  await advance(6000);
  assert.deepEqual([polls, reads], [0, 2]);
  await click(t('a2ui.action.regenerate_surface'));
  assert.ok(shown().includes(t('a2ui.generation.conflict')));
  await advance(3000);
  assert.match(shown(), /Layout 1/);
  assert.deepEqual([polls, reads], [1, 2]);
  generation = { status: 'failed', error: 'generation_failed', detail: 'alpha: exit 1' };
  await advance(3000);
  assert.match(shown(), /alpha: exit 1/);
  assert.match(shown(), /Layout 1/);
  assert.ok(!shown().includes(t('a2ui.generation.conflict')));
  await advance(6000);
  assert.equal(polls, 2);
  await click(t('common.retry'));
  generation = { status: 'ready' };
  revision++;
  await advance(3000);
  assert.match(shown(), /Layout 2/);
  assert.ok(!shown().includes(t('a2ui.generation.running')));
  await advance(6000);
  assert.deepEqual([polls, posts], [3, 3]);
});

test('a lost POST receipt and offline read keep the last layout until recovery, without resubmitting', async context => {
  context.after(unmountAll);
  context.mock.timers.enable({ apis: ['setInterval'] });
  const api = new Api('');
  let online = true;
  let posts = 0;
  context.mock.method(api, 'listStitchLoops', async () => []);
  context.mock.method(api, 'getGoalDetail', async () => detail({ goalId: 'g' }));
  context.mock.method(api, 'getGoalSurface', async () => {
    if (!online) throw new TypeError('Load failed');
    return { ...stageEnvelope('g', 'explore', stageSpec('banner', posts ? 'Recovered' : 'Original')), generation: { status: 'ready' } };
  });
  context.mock.method(api, 'generateGoalSurface', async () => {
    posts++;
    online = false;
    throw new TypeError('Load failed');
  });
  context.mock.method(api, 'getGoalSurfaceGeneration', async () => ({ goalId: 'g', stage: 'explore', generation: { status: 'ready' } }));
  const renderer = await render(React.createElement(GoalSurfaceRenderer, { api, goalId: 'g', onClassic() {} }));
  await act(async () => buttonSaying(renderer, t('a2ui.action.regenerate_surface')).props.onClick());
  await settle();
  assert.match(says(renderer.root), /Original/);
  assert.equal(renderer.root.findAllByProps({ role: 'alert' }).length, 0);
  online = true;
  await act(async () => context.mock.timers.tick(3000));
  await settle();
  assert.match(says(renderer.root), /Recovered/);
  assert.equal(posts, 1);
});

test('external updates only refresh the matching Goal, preserve the view on failure and reject bad layouts', async context => {
  context.after(unmountAll);
  const api = new Api('');
  let reads = 0;
  let next: unknown = stageEnvelope('g', 'explore', stageSpec('first', 'First layout'));
  let pending: Promise<void> | undefined;
  context.mock.method(api, 'getGoalSurface', async () => {
    reads++;
    await pending;
    return next;
  });
  context.mock.method(api, 'listStitchLoops', async () => []);
  context.mock.method(api, 'getGoalDetail', async () => detail({ goalId: 'g' }));
  const element = (surfaceEvent?: GoalSurfaceChangedEvent) => React.createElement(GoalSurfaceRenderer, {
    api, goalId: 'g', reader: { goal, tree: null, onOpen() {} }, onClassic() {}, renderExploration: () => 'Default Home', surfaceEvent,
  });
  const renderer = await render(element());
  const update = async (patch: Partial<GoalSurfaceChangedEvent>) => {
    await act(async () => renderer.update(element({ goalId: 'g', stage: 'explore', source: 'agent_override', revision: 1, status: 'ready', ...patch })));
    await settle();
  };
  const shown = () => says(renderer.root);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'goal-surface-regenerate' }).length, 0, 'legacy hub');
  await update({ goalId: 'other' });
  await update({ status: 'generating', stage: 'watch' });
  assert.equal(reads, 1);
  assert.doesNotMatch(shown(), new RegExp(t('a2ui.generation.running')));
  await update({ status: 'generating' });
  assert.match(shown(), /First layout/);
  assert.ok(shown().includes(t('a2ui.generation.running')));
  await update({ status: 'failed', error: 'No local model' });
  assert.match(shown(), /No local model/);
  await update({ status: 'failed', error: 'generation_failed', detail: 'codex: adapter exited' });
  assert.match(shown(), /codex: adapter exited/);
  assert.ok(buttonSaying(renderer, t('common.retry')));
  assert.ok(renderer.root.findByProps({ 'data-testid': 'goal-surface-regenerate' }));
  assert.match(shown(), /First layout/);
  assert.equal(reads, 1);
  let release!: () => void;
  pending = new Promise(resolve => { release = resolve; });
  next = stageEnvelope('g', 'explore', spec([{ id: 'root', type: 'Callout', title: 'Second layout', tone: 'info' }]));
  await update({ revision: 2 });
  assert.equal(reads, 2);
  assert.match(shown(), /First layout/);
  await act(async () => release());
  await settle();
  assert.match(shown(), /Second layout/);
  assert.match(says(renderer.root.findByProps({ className: 'gs-agent-surface' })), /Second layout/);
  assert.equal(renderer.root.findAllByProps({ className: 'gs-overview' }).length, 0);
  next = { ...stageEnvelope('g', 'explore', stageSpec('bad', 'Untrusted layout')), validationError: 'Rejected' };
  await update({ revision: 3 });
  assert.ok(shown().includes(t('a2ui.rejected.title')));
  assert.doesNotMatch(shown(), /Untrusted layout/);
  assert.equal(renderer.root.findAllByProps({ className: 'gs-caption' }).length, 0);
  next = stageEnvelope('g', 'explore', { ...valid(), rootId: 'missing' });
  await update({ revision: 4 });
  assert.ok(shown().includes(t('a2ui.rejected.title')));
  assert.ok(buttonSaying(renderer, t('a2ui.action.reset_surface')), 'local rejection retains a scoped recovery path');
  assert.doesNotMatch(shown(), /Second layout/);
  context.mock.method(api, 'getGoalSurface', async () => ({ ...stageEnvelope('g', 'explore', valid()), source: 'synthesized' }));
  await update({ status: 'reset', stage: null, revision: 0, source: 'synthesized' });
  assert.ok(renderer.root.findByProps({ className: 'gs-tool gs-explore' }));
});

test('a confirmed pause keeps the same canvas through its own readback only', async context => {
  const globals = globalThis as Record<string, unknown>;
  const savedDocument = globals.document;
  globals.document = { addEventListener() {}, removeEventListener() {}, body: { style: {} } };
  context.after(async () => { await unmountAll(); globals.document = savedDocument; });
  const api = new Api('');
  const layout = spec([{ id: 'root', type: 'ActionBar', actions: [{ actionId: 'pause_loop' }] }]);
  let pending: Promise<void> | undefined;
  context.mock.method(api, 'getGoalDetail', async () => detail({ goalId: 'g' }));
  context.mock.method(api, 'listStitchLoops', async () => []);
  context.mock.method(api, 'getGoalSurface', async () => {
    await pending;
    return { ...stageEnvelope('g', 'explore', layout), generation: { status: 'idle' } };
  });
  context.mock.method(api, 'dispatchGoalSurfaceAction', async () => ({ stage: 'explore', message: 'Loop paused' }));
  const page = (refreshKey: number) => details({ goalId: 'g', goal, directReader: true, surfaceApi: api, threads: [], refreshKey, onBrowseFiles() {} });
  const renderer = await render(page(0));
  await settle();
  const canvas = renderer.root.findByProps({ className: 'gs-canvas' });
  const regenerate = renderer.root.findByProps({ 'data-testid': 'goal-surface-regenerate' });
  await act(async () => byAction(renderer, 'pause_loop')[0].props.onClick());
  let release!: () => void;
  pending = new Promise(resolve => { release = resolve; });
  await act(async () => buttonSaying(renderer, t('a2ui.confirm.pause.ok')).props.onClick());
  await settle();
  assert.equal(renderer.root.findByType(GoalSurfaceRenderer).props.refreshKey, 1);
  assert.equal(renderer.root.findByProps({ className: 'gs' }).props['data-busy'], 'true');
  assert.equal(renderer.root.findByProps({ className: 'gs-canvas' }), canvas);
  assert.equal(regenerate.props.disabled, true);
  assert.match(says(renderer.root), /巡检已暂停/);
  assert.doesNotMatch(says(renderer.root), /Loop paused|正在读取工作面/);
  await act(async () => renderer.update(page(1)));
  assert.equal(renderer.root.findAllByProps({ className: 'gs-canvas' }).length, 0);
  await act(async () => release());
  await settle();
  assert.ok(renderer.root.findByProps({ className: 'gs-canvas' }));
});

test('layout buttons use the displayed loop and cycle, ask before writes and read back the outcome', async context => {
  const globals = globalThis as Record<string, unknown>;
  const savedDocument = globals.document;
  globals.document = { addEventListener() {}, removeEventListener() {}, body: { style: {} } };
  context.after(async () => { await unmountAll(); globals.document = savedDocument; });
  const api = new Api('');
  const actions = ['run_probe', 'select_solution', 'dismiss_cycle', 'start_build', 'refresh_reflect', 'pause_loop', 'resume_loop', 'toggle_checklist', 'reset_surface'] as const;
  const layout = spec([{ id: 'root', type: 'ActionBar', actions: actions.map(actionId => ({
    actionId, payload: actionId === 'toggle_checklist' ? { itemId: 'item', done: true }
      : { loopId: 'foreign', cycleId: 'wrong', ...(actionId === 'select_solution' && { solutionId: 's' }) },
  })) }]);
  const requests: { actionId: string; payload: Record<string, unknown> }[] = [];
  let reads = 0;
  context.mock.method(api, 'getGoalDetail', async () => detail({ goalId: 'g' }));
  context.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    if (path.includes('stitch-loops')) return Response.json({ loops: [{
      id: 'local', goalId: 'g', name: 'Guard', state: 'watching', template: 'custom', cycle: { id: 'current', stage: 'suggested' },
    }] });
    if (init.method === 'POST') {
      assert.equal(path, '/api/loopx/goal-surfaces/g/action');
      requests.push(JSON.parse(String(init.body)));
      return Response.json({ ok: true, toast: 'Receipt ' + requests.length, stage: 'explore' });
    }
    reads++;
    return Response.json(stageEnvelope('g', 'explore', layout));
  });
  const renderer = await render(React.createElement(GoalSurfaceRenderer, { api, goalId: 'g', onClassic() {} }));
  for (const [index, action] of actions.entries()) {
    const before = reads;
    await act(async () => byAction(renderer, action)[0].props.onClick());
    if (!['run_probe', 'refresh_reflect', 'toggle_checklist'].includes(action)) {
      assert.equal(requests.length, index);
      const dialog = renderer.root.findByProps({ role: 'dialog' });
      if (action === 'dismiss_cycle') await act(async () => dialog.findByType('input').props.onChange({ target: { value: 'Duplicate' } }));
      await act(async () => dialog.findByProps({ className: 'dialog-actions' }).findAllByType('button').at(-1)!.props.onClick());
    }
    await settle();
    const expected = action === 'reset_surface' ? { stage: 'explore' } : action === 'toggle_checklist' ? { itemId: 'item', done: true } : {
      loopId: 'local', cycleId: 'current', ...(action === 'select_solution' && { solutionId: 's' }),
      ...(action === 'dismiss_cycle' && { reason: 'Duplicate' }),
    };
    assert.deepEqual(requests[index], { actionId: action, payload: expected });
    assert.ok(reads > before);
    assert.ok(says(renderer.root).includes('Receipt ' + (index + 1)));
  }
});

test('a later reset supersedes an in-flight generation and a mismatched preview is never actionable', async context => {
  const api = new Api('');
  context.after(unmountAll);
  const envelope = { ...stageEnvelope('g', 'explore', valid()), generation: { status: 'idle' as const } };
  context.mock.method(api, 'getGoalDetail', async () => detail({ goalId: 'g' }));
  context.mock.method(api, 'getGoalSurface', async () => ({ ...envelope, source: 'synthesized' }));
  context.mock.method(api, 'listStitchLoops', async () => []);
  let finish!: () => void;
  context.mock.method(api, 'generateGoalSurface', async () => {
    await new Promise<void>(resolve => { finish = resolve; });
    return { ...envelope, revision: 1 };
  });
  const element = (surfaceEvent?: GoalSurfaceChangedEvent) => React.createElement(GoalSurfaceRenderer, {
    api, goalId: 'g', surfaceEvent, onClassic() {}, renderExploration: () => 'Default Home',
  });
  const renderer = await render(element());
  await act(async () => renderer.root.findByProps({ 'data-testid': 'goal-surface-regenerate' }).props.onClick());
  await act(async () => renderer.update(element({ goalId: 'g', stage: 'explore', revision: 0, source: 'synthesized', status: 'reset' })));
  await act(async () => finish());
  assert.ok(renderer.root.findByProps({ className: 'gs-tool gs-explore' }));
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'goal-surface-reset' }).length, 0);
  await act(async () => renderer.root.findByProps({ 'data-testid': 'goal-surface-stage-watch' }).props.onClick());
  assert.ok(buttonSaying(renderer, t('common.retry')));
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'goal-surface-regenerate' }).length, 0);
});

const treeLayout = spec([
  { id: 'root', type: 'Stack', children: ['tree', 'packs'] },
  { id: 'tree', type: 'AcceptanceTreeCard', tree: { $bind: '/acceptanceTree' }, compact: true },
  { id: 'packs', type: 'VerifyTreeExplorer', mounted: { $bind: '/mountedVerifyTree' } },
]);

function reviewTrees() {
  const trees = projectSurfaceTrees('g', {
    goal_acceptance_contract: { acceptance_tree: {
      schema_version: 'loopx_goal_acceptance_tree_v0', revision: 7,
      capability_profile: { paired_abba_active: true },
      gates: [
        ...Array.from({ length: 6 }, (_, i) => ({ id: 'check' + i, verdict: 'passed' })),
        { id: 'recall', title: 'Recall below target', verdict: 'failed', check_argv: ['verify'] },
      ],
      metrics: [{ id: 'latency', title: 'Latency', unit: 'ms', ratchet: { baseline_value: 12, best_value: 8 },
        history: [
          { value: 12, status: 'promoted' }, { value: 8, status: 'promoted' },
          { value: 3, status: 'diagnostic_only', failing_gate_ids: ['recall'] },
        ] }],
      pending_owner_gate: { gate_id: 'owner', reason: 'Review threshold' },
    } },
    mounted_verify_tree: { schema_version: 'mounted_verify_tree_explorer_v0',
      public_pack: { pack_id: 'public-checks', suites: [{ id: 'baseline', domain: 'logic' }] },
      external_packs: [{ pack_id: 'extra', tiers: ['L2'], bound_gate_id: 'recall', bound_gate_verdict: 'failed',
        suites: [{ id: 'coverage', domain: 'retrieval', path: 'cases/coverage', sha256_verified: true }] },
        { pack_id: 'other' }], unbound_external_pack_ids: ['other'] },
  });
  return JSON.parse(JSON.stringify({ ...stageEnvelope('g', 'review', treeLayout).dataModel, ...trees }));
}

function nativeTreeWithoutPackInput() {
  return {
    schema_version: 'loopx_goal_acceptance_tree_v0', revision: 2, objective: 'Keep recall verifiable',
    gates: [
      ...Array.from({ length: 3 }, (_, i) => ({ id: `passed.${i}`, title: `Passed ${i}`, verdict: 'passed' })),
      { id: 'g.failure', title: 'Recall regression', verdict: 'failed', check_argv: ['verify'],
        threshold: { operator: '>=', value: 0.99 }, counterexample_ref: 'case-42' },
      ...Array.from({ length: 5 }, (_, i) => ({ id: `open.${i}`, title: `Open ${i}`, verdict: 'unverified' })),
    ],
  };
}

function overviewModel(acceptanceRead: boolean, withNativeTree: boolean) {
  return {
    goal: { id: 'g', title: 'Keep recall verifiable' },
    deliveryChecks: deliveryChecks([], []),
    ...projectSurfaceTrees('g', {
      acceptanceRead,
      ...(withNativeTree ? { goal_acceptance_contract: { acceptance_tree: nativeTreeWithoutPackInput() } } : {}),
    }),
  };
}

async function renderTreeOverview(model: ReturnType<typeof overviewModel>,
  readerTree: ReturnType<typeof projectSurfaceTrees>['acceptanceTree'] | null = null) {
  const overviewGoal: LoopxGoal = {
    goalId: 'g', title: 'Keep recall verifiable', status: 'active', activationState: 'active',
    objective: 'Keep recall verifiable', parentId: null, agents: [], lifecyclePhase: null, updatedAt: null,
  };
  const emptyDetail: LoopxGoalDetail = {
    goalId: 'g', title: 'Keep recall verifiable', activationState: 'active', status: 'active', waitingOn: null,
    recommendedAction: null, hostTurns: null, channel: null, monitors: [],
    userTodos: { items: [], total: 0, done: 0, open: 0, complete: true },
    agentTodos: { items: [], total: 0, done: 0, open: 0, complete: true },
  };
  return render(React.createElement(GoalItemActions.Provider, { value: { discuss() {} } },
    React.createElement(GoalSurfaceOverview, {
      reader: { goal: overviewGoal, tree: readerTree ?? null, onOpen() {} },
      detail: emptyDetail, data: model, children: null,
    })));
}

test('overview separates a real native tree and reader fallback from absent or unavailable packs', async context => {
  context.after(unmountAll);

  const projected = overviewModel(true, true);
  assert.equal(projected.acceptanceTree?.gates.length, 9);
  assert.equal(projected.verifySummary.packStatus, 'absent');
  const projectedView = await renderTreeOverview(projected);
  assert.equal(projectedView.root.findAllByProps({ 'data-testid': 'acceptance-tree-card' }).length, 1);
  assert.equal(projectedView.root.findAllByProps({ 'data-testid': 'acceptance-empty-unconfigured' }).length, 0);
  assert.equal(projectedView.root.findAllByProps({ 'data-testid': 'acceptance-empty-unavailable' }).length, 0);
  assert.ok(!says(projectedView.root).includes(t('loopx.accept.empty.title')));
  assert.ok(!says(projectedView.root).includes(t('loopx.delivery.criteria')),
    'an existing tree must not prompt the user to define acceptance criteria again');
  const absentPack = projectedView.root.findByProps({ 'data-testid': 'delivery-pack-status' });
  assert.equal(absentPack.props['data-pack-status'], 'absent');
  assert.ok(says(absentPack).includes(t('loopx.delivery.absent')));

  const fallback = overviewModel(false, true);
  const { acceptanceTree: readerTree, ...fallbackData } = fallback;
  assert.ok(readerTree);
  assert.equal(fallback.verifySummary.packStatus, 'unavailable');
  const fallbackView = await renderTreeOverview(fallbackData, readerTree);
  assert.equal(fallbackView.root.findAllByProps({ 'data-testid': 'acceptance-tree-card' }).length, 1);
  assert.equal(fallbackView.root.findAllByProps({ 'data-testid': 'acceptance-empty-unconfigured' }).length, 0);
  assert.equal(fallbackView.root.findAllByProps({ 'data-testid': 'acceptance-empty-unavailable' }).length, 0);
  const unavailablePack = fallbackView.root.findByProps({ 'data-testid': 'delivery-pack-status' });
  assert.equal(unavailablePack.props['data-pack-status'], 'unavailable');
  assert.ok(says(unavailablePack).includes(t('loopx.delivery.unavailable')));

  const unconfigured = await renderTreeOverview(overviewModel(true, false));
  assert.equal(unconfigured.root.findAllByProps({ 'data-testid': 'acceptance-tree-card' }).length, 0);
  assert.equal(unconfigured.root.findAllByProps({ 'data-testid': 'acceptance-empty-unconfigured' }).length, 1);
  assert.equal(unconfigured.root.findAllByProps({ 'data-testid': 'acceptance-empty-unavailable' }).length, 0);
  assert.ok(says(unconfigured.root).includes(t('loopx.delivery.criteria')));

  const readFailed = await renderTreeOverview(overviewModel(false, false));
  assert.equal(readFailed.root.findAllByProps({ 'data-testid': 'acceptance-empty-unconfigured' }).length, 0);
  assert.equal(readFailed.root.findAllByProps({ 'data-testid': 'acceptance-empty-unavailable' }).length, 1);
});

test('tree components reject forged bindings, write controls and malformed readbacks', () => {
  assert.deepEqual(validateA2UISurface(treeLayout), []);
  for (const [index, fields] of [
    [1, { tree: { $bind: '/mountedVerifyTree' } }], [1, { compact: 'false' }], [1, { props: { writable: true } }],
    [1, { tree: { revision: 5 } }], [1, { onResolveOwnerGate: 'approve' }], [1, { props: { onRunTree: 'run-tree' } }],
    [2, { mounted: { $bind: '/mountedVerifyTree/externalPacks' } }], [2, { compact: false }],
    [2, { onBindMountedPacks: true }], [2, { actions: [{ actionId: 'advance_stage' }] }],
  ] as const) {
    const components = treeLayout.components.map((c, i) => index === i ? { ...c, ...fields } : c);
    assert.ok(codes({ ...treeLayout, components }).includes('field_shape'));
  }
  for (const actionId of ['resolve-tree-gate', 'bind-mounted-packs', 'run-tree']) {
    assert.ok(codes({ ...treeLayout, components: [{ id: 'root', type: 'ActionBar', actions: [{ actionId }] }] }).includes('action_not_allowed'));
  }
  const data = reviewTrees();
  assert.deepEqual(validateGoalSurfaceDataModel(data), []);
  const { acceptanceTree, mountedVerifyTree } = data;
  for (const patch of [
    { acceptanceTree: { ...acceptanceTree, gates: Array(65).fill(acceptanceTree.gates[0]) } },
    { acceptanceTree: { ...acceptanceTree, metrics: [{ ...acceptanceTree.metrics[0], history: [null] }] } },
    { mountedVerifyTree: { ...mountedVerifyTree, externalPacks: Array(17).fill(mountedVerifyTree.externalPacks[0]) } },
    { mountedVerifyTree: { ...mountedVerifyTree, publicPack: { ...mountedVerifyTree.publicPack, repository: '/private/repo' } } },
  ]) assert.ok(validateGoalSurfaceDataModel({ ...data, ...patch }).length);
});

test('a ready event replaces the review layout with native ratchet and pack widgets without write authority', async context => {
  context.after(unmountAll);
  const api = new Api('');
  let next: unknown = stageEnvelope('g', 'review', stageSpec('old', 'Old layout'));
  context.mock.method(api, 'listStitchLoops', async () => []);
  context.mock.method(api, 'getGoalSurface', async () => next);
  context.mock.method(api, 'getGoalDetail', async () => detail({ goalId: 'g' }));
  const element = (revision?: number) => React.createElement(GoalSurfaceRenderer, {
    api, goalId: 'g', reader: { goal, tree: null, onOpen() {} }, onClassic() {},
    surfaceEvent: revision ? { goalId: 'g', stage: 'review', revision, status: 'ready', source: 'agent_override' } : undefined,
  });
  const renderer = await render(element());
  await settle();
  assert.match(says(renderer.root), /Old layout/);
  next = { ...stageEnvelope('g', 'review', treeLayout), revision: 2, stateHash: 'new', overrideStateHash: 'old', dataModel: reviewTrees() };
  await act(async () => renderer.update(element(2)));
  await settle();
  const root = renderer.root;
  const card = root.findByProps({ 'data-testid': 'acceptance-tree-card' });
  assert.match(card.props.className, /is-compact/);
  assert.match(card.findByProps({ className: 'curve-ratchet' }).props.d, /^M .* H .* V /);
  assert.equal(card.findAllByType('circle').length, 3);
  const gateGroups = card.findByProps({ 'data-testid': 'acceptance-tree-gates' });
  assert.equal(gateGroups.findAllByType('li').length, 7, 'all gates remain reachable through progressive disclosure');
  assert.equal(card.findByProps({ className: 'acceptance-tree-gates is-priority' }).findAllByType('li').length, 1);
  assert.equal(card.findByProps({ 'data-testid': 'acceptance-tree-passed' }).props.open, false);
  assert.equal(card.findByProps({ 'data-testid': 'acceptance-tree-passed-gates' }).findAllByType('li').length, 6);
  assert.ok(says(card).includes(t('loopx.accept.tree.badgeAbba')));
  assert.ok(says(card).includes(t('loopx.accept.tree.m1Voided', 1)));
  assert.match(says(card), /Review threshold/);
  assert.match(says(card), /Recall below target/);
  const explorer = root.findByProps({ 'data-testid': 'unified-verify-tree-explorer' });
  assert.match(says(explorer), /public-checks.*logic.*baseline/);
  assert.match(says(explorer), /extra.*retrieval.*coverage/);
  assert.equal(root.findByProps({ className: 'gs-canvas' }).findAllByType('button').length, 0);
  assert.ok(says(root).includes(t('a2ui.source.stale')));
  assert.doesNotMatch(says(root), /Old layout/);
  next = stageEnvelope('g', 'review', treeLayout);
  await act(async () => renderer.update(element(3)));
  await settle();
  assert.ok(says(root).includes(t('a2ui.acceptance.unavailable')));
  assert.ok(says(root).includes(t('a2ui.verify.unavailable')));
  assert.doesNotMatch(says(root), /Review threshold|public-checks/);
});

for (const customTitle of [true, false]) test('a stored layout rebinds live Goal fields once with ' +
  (customTitle ? 'custom headings' : 'bound headings'), async context => {
  context.after(unmountAll);
  const api = new Api('');
  const layout = spec([
    { id: 'root', type: 'Stack', children: ['progress', 'tasks'] },
    { id: 'progress', type: 'StatusBanner', title: bind(customTitle ? '/goal/title' : '/goal/status'), subtitle: bind('/goal/recommendedAction') },
    { id: 'tasks', type: 'Checklist', title: customTitle ? 'Review queue' : bind('/goal/todoProgress'), items: bind('/checklist') },
  ]);
  const stored = stageEnvelope('g', 'explore', layout);
  const current = detail({ goalId: 'g' });
  context.mock.method(api, 'getGoalDetail', async () => structuredClone(current));
  context.mock.method(api, 'listStitchLoops', async () => []);
  context.mock.method(api, 'getGoalSurface', async () => ({ ...stored, generation: { status: 'idle' } }));
  const generate = context.mock.method(api, 'generateGoalSurface', async () => assert.fail('reading must not call the Agent'));
  const page = (refreshKey: number) => React.createElement(GoalSurfaceRenderer, { api, goalId: 'g', refreshKey, onClassic() {} });
  const renderer = await render(page(0));
  await settle();
  assert.equal(says(renderer.root).match(/1\/3/g)?.length, 1);
  assert.equal(says(renderer.root).split(t('loopx.goalsPage.filterNeedsYou')).length, 2);
  assert.match(says(renderer.root), /Pick a direction/);
  current.nextAction = 'Verify signatures';
  current.agentTodos = { total: 2, done: 2, open: 0, complete: true,
    items: [{ id: 'a1', status: 'verified', text: 'Original task', evidence: 'PR #42 accepted' }] };
  await act(async () => renderer.update(page(1)));
  await settle();
  const shown = says(renderer.root);
  assert.equal(shown.match(/2\/3/g)?.length, 1);
  if (customTitle) assert.match(shown, /Review queue/);
  assert.match(shown, /Verify signatures/);
  assert.ok(shown.includes('PR #42 accepted') && shown.indexOf('PR #42 accepted') < shown.indexOf('Original task'));
  assert.doesNotMatch(shown, /Pick a direction|Reproduce the bug/);
  assert.equal(renderer.root.findAllByProps({ type: 'checkbox' }).length, 0);
  assert.equal(generate.mock.callCount(), 0);
});

test('the default reader pins progress above the synthesized layout, drafts a single row and reads renewed Core evidence', async context => {
  context.after(unmountAll);
  const api = new Api('');
  const current = detail({ goalId: 'g', title: goal.title, status: 'connected_without_run', waitingOn: null, monitors: [],
    recommendedAction: null, userTodos: { items: [], total: 0, open: 0, done: 0, complete: true },
    agentTodos: { items: [{ id: 't', text: '[P1] 推进目标直到满足：Proposal', status: 'open' }],
      total: 1, open: 1, done: 0, complete: true },
  });
  const make = (id: string, status: 'failed' | 'running' | 'idle' | 'completed') => ({
    id, title: id, status, agent: 'dev', model: null, updatedAt: 'now', settledAt: null,
    errorMessage: status === 'failed' ? 'Export timed out' : null,
    resultSummary: status === 'idle' ? 'Screenshots ready' : null, awaitingReview: status === 'idle',
  });
  const items = [make('Sync', 'running'), make('Preview', 'idle'), make('Export', 'failed'), make('Index', 'completed')];
  const executionTasks = { items, total: 4, completed: 1, awaitingReview: 1, failed: 1, running: 1, updatedAt: 'now' };
  const model = { goal: { id: 'g', title: goal.title }, deliveryChecks: [], executionTasks,
    latestProgress: 'Testing export', ...projectSurfaceTrees('g', { acceptanceRead: true }) };
  const envelope = { ...stageEnvelope('g', 'explore', valid()), source: 'synthesized' };
  let data = model;
  context.mock.method(api, 'getGoalDetail', async () => current);
  context.mock.method(api, 'listStitchLoops', async () => []);
  context.mock.method(api, 'getGoalSurface', async () => ({ ...envelope, dataModel: data }));
  const drafts: string[] = [];
  const view = (refreshKey: number) => React.createElement(GoalItemActions.Provider, { value: { discuss: text => drafts.push(text) } },
    React.createElement(GoalSurfaceRenderer, { api, goalId: 'g', reader: { goal, tree: null, onOpen() {} }, refreshKey, onClassic() {} }));
  const page = await render(view(0));
  const hero = () => says(page.root.findByProps({ className: 'gs-hero' }));
  const focus = () => says(page.root.findByProps({ className: 'gs-focus' }));
  assert.match(hero(), /Testing export/);
  assert.match(hero(), /1\/4/);
  assert.doesNotMatch(hero() + focus(), /已关联|待办 0\/1|拆出一个/);
  assert.match(focus(), /Export/);
  const tree = page.root.findByProps({ 'data-testid': 'goal-delivery' });
  assert.match(says(tree), /Export timed out/);
  assert.match(says(tree), /Screenshots ready/);
  assert.match(says(tree), /尚未挂载/);
  const discussion = tree.findByProps({ 'data-group': 'awaitingReview' }).findByProps({ className: 'goal-discuss' });
  assert.deepEqual(drafts, []);
  await act(async () => discussion.props.onClick());
  assert.equal(drafts.length, 1);
  assert.match(drafts[0], /Preview.*待验收/);
  data = { ...model, executionTasks: { ...executionTasks, items: items.slice(0, 2), total: 2, completed: 0, failed: 0 } };
  await act(async () => page.update(view(1)));
  assert.match(focus(), /验收.*Preview/);
  data = { ...model, executionTasks: { ...executionTasks, items: items.slice(0, 1), total: 1, completed: 0, failed: 0, awaitingReview: 0 } };
  await act(async () => page.update(view(2)));
  assert.match(focus(), /跟进.*Sync/);
  data = { ...data, ...reviewTrees(), goal: model.goal };
  await act(async () => page.update(view(3)));
  assert.equal(page.root.findByProps({ 'data-testid': 'acceptance-tree-gates' }).findAllByType('li').length, 7);
  assert.equal(page.root.findAllByProps({ 'data-testid': 'unified-verify-tree-explorer' }).length, 1);
  assert.match(focus(), new RegExp(t('loopx.home.owner')));
  assert.ok(validateGoalSurfaceDataModel({ ...model, latestProgress: '/data00/example/test' }).length);
  assert.ok(validateGoalSurfaceDataModel({ ...model, executionTasks: { ...executionTasks, items: Array(21).fill(items[0]) } }).length);
});

test('a sparse reader keeps task context behind one disclosure and only drafts from an explicit click', async test => {
  test.after(unmountAll);
  const api = new Api('');
  const title = '/workspace/demo/docs/HANDOFF.md Review the release';
  const raw = '[P1] 推进目标：' + title;
  const short = '/workspace/demo/docs/HANDOFF.md Review…';
  const current = detail({ goalId: 'g', title: short, status: 'connected_without_run', waitingOn: null, monitors: [],
    recommendedAction: raw, userTodos: { items: [], total: 0, open: 0, done: 0, complete: true },
    agentTodos: { items: [{ id: 'task', text: raw, status: 'open' }], total: 1, open: 1, done: 0, complete: true },
  });
  test.mock.method(api, 'getGoalDetail', async () => current);
  test.mock.method(api, 'listStitchLoops', async () => []);
  test.mock.method(api, 'getGoalSurface', async () => synthesizeLocalGoalSurface(current, 'explore'));
  const generate = test.mock.method(api, 'generateGoalSurface', async () => assert.fail('unexpected generation'));
  const drafts: string[] = [];
  const page = await render(React.createElement(GoalItemActions.Provider, { value: { discuss: text => drafts.push(text) } },
    details({ goalId: 'g', goal: { ...goal, title: short, objective: title }, threads: [], directReader: true, surfaceApi: api, onBrowseFiles() {} })));
  await settle();
  const reader = page.root.findByProps({ className: 'gs-overview' });
  assert.equal(says(reader.findByType('h1')), 'HANDOFF.md Review the release');
  assert.equal(reader.findAllByProps({ className: 'gs-banner' }).length, 0);
  assert.doesNotMatch(says(reader.findByProps({ className: 'gs-focus' })), /HANDOFF|workspace|\[P1\]/);
  const row = reader.findByProps({ className: 'gs-check-text' });
  assert.equal(row.type, 'details');
  assert.ok(!row.props.open && says(row).includes(raw));
  assert.doesNotMatch(says(row.findByType('summary')), /workspace|HANDOFF|\[P1\]/);
  assert.equal(reader.findAllByProps({ className: 'goal-discuss' }).length, 1);
  assert.equal(drafts.length, 0);
  await act(async () => row.findByProps({ className: 'goal-discuss' }).props.onClick());
  assert.match(drafts[0], /HANDOFF.md/);
  const idea = reader.findByProps({ className: 'gs-ideas' }).findAllByType('button')[0];
  await act(async () => idea.props.onClick());
  assert.ok(drafts[1].includes(says(idea)));
  assert.equal(generate.mock.callCount(), 0);
});

test('only a fresh, matching reflection supplies a comparison baseline, even with a rolling history', async test => {
  test.after(unmountAll);
  const watch = { beforeValue: 186, afterValue: 42, cycleId: 'c1', verdict: 'improved', freshness: 'fresh' } as const;
  for (const cycleId of ['c1', 'other']) {
    const data = { ...dataModel({ unit: 'ms', target: 80, current: 42, history: [90, 42], watch }),
      loop: { id: 'p95', template: 'custom', autonomyMode: 'observe', state: 'watching', cycleId, cycleStage: null } };
    const view = await render(canvas({ surface: metricSurface(), ctx: context(data) }));
    const reading = says(view.root.findByProps({ className: 'gs-metric-num' }));
    assert.equal(reading, '42');
    if (cycleId === 'c1') assert.match(says(view.root), /↓ 77\.4%.*186 ms/);
    else assert.doesNotMatch(says(view.root), /77\.4|186 ms/);
  }
});

test('briefing takes precedence over exploration, rebinds live counts and only drafts the chosen discussion', async context => {
  context.after(unmountAll);
  const api = new Api('');
  const layout = spec([
    { id: 'root', type: 'Stack', children: ['headline', 'live', 'track', 'matrix', 'deck'] },
    { id: 'headline', type: 'StatusBanner', title: 'Export ready for review', subtitle: 'Confirm rollout', tone: 'warning' },
    { id: 'live', type: 'MetricCard', label: 'Completed', value: bind('/executionTasks/completed') },
    { id: 'track', type: 'MilestoneTrack', title: 'Stages', subtitle: 'One release', items: [
      { title: 'Batch export', status: 'done', summary: 'Measured', badge: 'Merged', ref: 'PR #42' },
      { title: 'Pilot', status: 'active' }, { title: 'Docs', status: 'pending' }, { title: 'Upload', status: 'blocked' },
    ] },
    { id: 'matrix', type: 'ComparisonMatrix', title: 'Timing', columns: ['Before', 'After'],
      rows: [{ label: 'Runtime', cells: ['8s', '2s'], highlight: 'positive', badge: 'Faster' }] },
    { id: 'deck', type: 'InsightDeck', title: 'Decisions', items: [
      { kind: 'conclusion', title: 'Export accelerated' }, { kind: 'risk', title: 'Upload paused' },
      { kind: 'decision', title: 'Expand the pilot?', detail: 'Choose a cohort', actionPrompt: 'Review the pilot', actionLabel: 'Discuss rollout' },
    ] },
  ]);
  const stored = stageEnvelope('g', 'explore', layout);
  context.mock.method(api, 'getGoalDetail', async () => detail({ goalId: 'g' }));
  context.mock.method(api, 'listStitchLoops', async () => []);
  let completed = 7;
  context.mock.method(api, 'getGoalSurface', async () => ({
    ...stored, revision: 5, authoredBy: 'writer', dataModel: { ...stored.dataModel, latestProgress: 'Verbose raw progress',
      executionTasks: { total: 10, completed, running: 0, failed: 0, awaitingReview: 10 - completed, updatedAt: 'now', items: [] } },
  }));
  const drafts: string[] = [];
  const view = (refreshKey: number, enabled = true) => React.createElement(GoalItemActions.Provider,
    { value: enabled ? { discuss: text => drafts.push(text) } : null },
    React.createElement(GoalSurfaceRenderer, { api, goalId: 'g', refreshKey, onClassic() {}, renderExploration: () => 'Explore instead' }));
  const page = await render(view(0));
  await settle();
  const canvas = () => page.root.findByProps({ className: 'gs-agent-surface' });
  assert.ok(page.root.findByProps({ className: 'gs-tool gs-explore' }));
  assert.match(says(canvas()), /Export ready for review.*Batch export.*PR #42.*Timing.*Runtime.*8s.*2s.*Expand the pilot.*Choose a cohort/);
  assert.doesNotMatch(says(page.root), /Explore instead|Verbose raw progress/);
  assert.equal(canvas().findAllByProps({ className: 'gs-attribution' }).length, 3);
  assert.equal(says(canvas().findByProps({ className: 'gs-metric-num' })), '7');
  assert.match(says(page.root.findByProps({ className: 'gs-caption' })), /r5 \(writer\)/);
  assert.deepEqual(drafts, []);
  await act(async () => canvas().findAllByProps({ className: 'gs-track-discuss' })[0].props.onClick());
  await act(async () => buttonSaying(page, 'Discuss rollout').props.onClick());
  assert.deepEqual(drafts, [t('loopx.tasks.about', 'Batch export · PR #42', t('loopx.tasks.state.done')), 'Review the pilot']);
  completed = 9;
  await act(async () => page.update(view(1, false)));
  await settle();
  assert.equal(says(canvas().findByProps({ className: 'gs-metric-num' })), '9');
  assert.equal(canvas().findAllByProps({ className: 'gs-track-discuss' }).length, 0);
  assert.doesNotMatch(says(canvas()), /Discuss rollout/);
});

test('Slice 2: Build DiffPreview renders honest multi-agent worktrees and test statuses without faking running', async tc => {
  tc.after(unmountAll);
  setLocale('zh');
  // parseStitchLoop only keeps testStatus=running while cycle.stage === 'building'
  const buildingLoop = parseStitchLoop({
    id: 'l-1', goalId: 'g-1', template: 'security', autonomyMode: 'pr', state: 'optimizing',
    cycle: {
      id: 'c-1', stage: 'building',
      build: { sandboxKey: 'wt-builder-1', agent: 'codex', branch: 'codex/fix-tls', files: [{ additions: 4, deletions: 1 }], testStatus: 'running', testReport: 'Running vitest' },
    },
  });
  assert.equal(buildingLoop?.cycle?.pr?.testStatus, 'running');
  assert.equal(buildingLoop?.cycle?.pr?.worktree, 'wt-builder-1');
  assert.equal(buildingLoop?.cycle?.pr?.agent, 'codex');
  const stalePrLoop = parseStitchLoop({
    id: 'l-2', goalId: 'g-1', template: 'security', autonomyMode: 'pr', state: 'optimizing',
    cycle: {
      id: 'c-2', stage: 'pr_open',
      build: { sandboxKey: 'wt-builder-2', branch: 'codex/old', files: [], testStatus: 'running', testReport: 'Stale' },
    },
  });
  assert.equal(stalePrLoop?.cycle?.pr?.testStatus, 'untested', 'running testStatus fails closed outside building stage');

  assert.equal(classifyWorktreeTask({ status: 'running', settledAt: null }), 'running');
  assert.equal(classifyWorktreeTask({ status: 'running', settledAt: '2026-12-22T05:00:00Z' }), 'idle', 'settled task must never render as running');
  assert.equal(classifyWorktreeTask({ status: 'completed', settledAt: '2026-12-22T05:00:00Z' }), 'completed');
  assert.equal(classifyWorktreeTask({ status: 'failed', settledAt: '2026-12-22T05:00:00Z' }), 'failed');
  assert.equal(classifyWorktreeTask({ status: 'idle', awaitingReview: true, settledAt: null }), 'awaitingReview');
  assert.equal(classifyWorktreeTask({ status: 'queued_workspace', settledAt: null }), 'idle');

  const diffSpec = spec([{ id: 'diff', type: 'DiffPreview', pr: bind('/pr') }], 'diff');
  const data = {
    goal: { id: 'g-1', title: 'Build View' },
    executionTasks: {
      total: 4, running: 1, completed: 1, failed: 1, awaitingReview: 0, updatedAt: '2026-12-22T06:38:00Z',
      items: [
        { id: 't1', title: 'Active worker', status: 'running', awaitingReview: false, agent: 'codex', model: 'gpt-5.3-codex', worktree: 'wt-builder-1', branch: 'codex/fix-tls', updatedAt: '2026-12-22T06:38:00Z', settledAt: null, resultSummary: null, errorMessage: null },
        { id: 't2', title: 'Docs worker', status: 'completed', awaitingReview: false, agent: 'claude', model: 'claude-sonnet-4-6', worktree: 'wt-builder-2', branch: 'codex/ticks', updatedAt: '2026-12-22T06:34:00Z', settledAt: '2026-12-22T06:34:00Z', resultSummary: '文档整理完成，未运行测试', errorMessage: null },
        { id: 't3', title: 'Failed worker', status: 'failed', awaitingReview: false, agent: 'agy-cli', model: 'gemini-2.5-pro', worktree: 'wt-qa-1', branch: 'codex/mobile', updatedAt: '2026-12-22T06:36:00Z', settledAt: '2026-12-22T06:36:00Z', resultSummary: null, errorMessage: '390px target overlap' },
        { id: 't4', title: 'Settled stale row', status: 'running', awaitingReview: false, agent: 'codex', model: null, worktree: 'wt-stale', branch: 'codex/stale', updatedAt: '2026-12-22T05:00:00Z', settledAt: '2026-12-22T05:00:00Z', resultSummary: null, errorMessage: null },
      ],
    },
    pr: {
      number: 419, url: 'https://github.com/example/demo/pull/419', branch: 'codex/fix-tls',
      worktree: 'wt-builder-1', agent: 'codex',
      stats: '0 files · +0 / -0', testReport: '48 passed', testStatus: 'running' as const, lines: [],
    },
  };
  assert.deepEqual(validateGoalSurfaceDataModel(data, 'g-1'), []);
  const rendered = await render(canvas({ surface: diffSpec, ctx: context(data), fallback: null }));
  const rows = rendered.root.findAllByProps({ className: 'gs-worktree-row' });
  assert.equal(rows.length, 4);
  assert.deepEqual(rows.map(r => r.props['data-status']), ['running', 'completed', 'failed', 'idle']);
  assert.match(says(rows[1]!), /已完成/);
  assert.doesNotMatch(says(rows[1]!), /测试通过/, 'completed task without test evidence must render 已完成 rather than 测试通过');
  const text = words(rendered.toJSON());
  assert.match(text, /wt-builder-1/);
  assert.match(text, /codex\/fix-tls/);
  assert.match(text, /测试运行中/);
  assert.match(text, /暂无代码变更预览/);
  assert.doesNotMatch(text, /还没有拉取请求/, 'existing PR with empty diff must not say no pull request');
  assert.doesNotMatch(text, /0 files · \+0 \/ -0/, 'empty diff omits noisy zero-file stats');

  // Without an attached PR, a completed doc task shows 已完成 and never claims 测试通过; with pr.testStatus='passed', PR test badge remains visible.
  const noPrView = await render(canvas({ surface: diffSpec, ctx: context({ ...data, pr: null }), fallback: null }));
  assert.match(words(noPrView.toJSON()), /已完成/);
  assert.doesNotMatch(words(noPrView.toJSON()), /测试通过/);
  const passedPrView = await render(canvas({ surface: diffSpec, ctx: context({ ...data, pr: { ...data.pr, testStatus: 'passed' as const } }), fallback: null }));
  assert.match(words(passedPrView.toJSON()), /测试通过/, 'explicit PR testStatus=passed remains visible');
});

test('Build DiffPreview keeps full aggregate counts when only the latest 20 task rows are returned', async tc => {
  tc.after(unmountAll);
  setLocale('zh');
  const diffSpec = spec([{ id: 'diff', type: 'DiffPreview', pr: bind('/pr') }], 'diff');
  const task = (id: string, status: string, settledAt: string | null = null) => ({
    id, title: id, status, awaitingReview: false, agent: 'codex', model: null,
    updatedAt: '2026-12-22T06:38:00Z', settledAt, resultSummary: null, errorMessage: null,
  });
  const latestRunning = Array.from({ length: 20 }, (_, index) => task(`run-${String(index).padStart(2, '0')}`, 'running'));
  const executionTasks = (overrides: Record<string, unknown>) => ({
    total: 23, running: 23, completed: 0, failed: 0, awaitingReview: 0,
    updatedAt: '2026-12-22T06:38:00Z', items: latestRunning, ...overrides,
  });
  const view = (tasks: ReturnType<typeof executionTasks>) => canvas({
    surface: diffSpec, ctx: context({ goal: { id: 'g-window', title: 'Windowed tasks' }, executionTasks: tasks }), fallback: null,
  });
  const page = await render(view(executionTasks({})));
  const summary = () => says(page.root.findByProps({ 'data-testid': 'build-worktrees-summary' }));
  const expectedSummary = (running: number, completed: number, failed: number, total: number) =>
    `${t('a2ui.build.worktreesSummary', running, completed, failed, total)} · ${t('a2ui.build.worktreesWindow', 20, total)}`;

  assert.equal(page.root.findAllByProps({ className: 'gs-worktree-row' }).length, 20, 'detail list remains bounded at 20');
  assert.equal(summary(), expectedSummary(23, 0, 0, 23), 'all 23 running tasks come from the aggregate counter');
  assert.match(summary(), /23 运行中/);
  assert.doesNotMatch(summary(), /20 运行中/);

  const settled = task('settled-running', 'running', '2026-12-22T05:00:00Z');
  const itemsWithSettled = [...latestRunning.slice(1), settled];
  await act(async () => page.update(view(executionTasks({
    total: 25, running: 23, failed: 1, items: itemsWithSettled,
  }))));
  const rows = page.root.findAllByProps({ className: 'gs-worktree-row' });
  assert.equal(rows.length, 20);
  assert.equal(rows.filter(row => row.props['data-status'] === 'running').length, 19);
  assert.equal(rows.find(row => says(row).includes('settled-running'))?.props['data-status'], 'idle');
  assert.ok(rows.every(row => row.props['data-status'] !== 'failed'), 'the older failed task is outside the 20-row window');
  assert.equal(summary(), expectedSummary(23, 0, 1, 25), 'the out-of-window failure remains in the aggregate summary');
  assert.match(summary(), /1 失败/);
});

test('Slice 2: Watch MetricCard delta suppression, integer TrendChart ticks, and monochrome/semantic tone', async tc => {
  tc.after(unmountAll);
  setLocale('zh');

  // Scale checks
  const intScale = computeChartScale([0, 1, 5]);
  assert.equal(intScale.isInteger, true);
  assert.equal(intScale.floor, 0);
  assert.deepEqual(intScale.ticks, [6, 4, 2, 0]);
  const flatZero = computeChartScale([0, 0]);
  assert.equal(flatZero.floor, 0);
  assert.ok(flatZero.ticks.every(v => Number.isInteger(v) && v >= 0));
  const decScale = computeChartScale([0.2, 0.21, 0.31]);
  assert.equal(decScale.isInteger, false);
  assert.ok(decScale.floor >= 0);

  // Delta suppression + semantic direction
  assert.equal(formatMetricDelta(5, '', '5 -> 5 (0)', 'lower_is_better'), null);
  assert.equal(formatMetricDelta(1, '%', '1% -> 1% (0%)', 'higher_is_better'), null);
  assert.deepEqual(formatMetricDelta(5, '', '1 -> 5 (+4)', 'lower_is_better'), { text: '1 -> 5 (+4)', improved: false });
  assert.deepEqual(formatMetricDelta(5, '', '1 -> 5 (+4)', 'higher_is_better'), { text: '1 -> 5 (+4)', improved: true });

  // Monochrome-first + semantic trend tone
  assert.equal(metricTrendTone({ points: [1, 5], direction: 'lower_is_better', target: 0 }), 'danger');
  assert.equal(metricTrendTone({ points: [5, 0], direction: 'lower_is_better', target: 0 }), 'positive');
  assert.equal(metricTrendTone({ points: [5, 3], direction: 'lower_is_better', target: 0 }), 'neutral');
  assert.equal(metricTrendTone({ points: [1, 5], direction: null, target: 0 }), 'neutral');
  assert.equal(metricTrendTone({ points: [5, 3], direction: 'lower_is_better', target: 0, watchVerdict: 'improved' }), 'positive');
  assert.equal(metricTrendTone({ points: [1, 5], direction: 'lower_is_better', target: 0, watchVerdict: 'regressed' }), 'danger');

  // Rendered Watch MetricCard + TrendChart
  const watchSpec = spec([
    { id: 'root', type: 'Stack', children: ['m', 't'] },
    { id: 'm', type: 'MetricCard', label: bind('/metric/label'), value: bind('/metric/current'), unit: bind('/metric/unit'), target: bind('/metric/target'), direction: bind('/metric/direction'), delta: bind('/metric/delta'), freshness: bind('/metric/freshness'), sparkline: bind('/metric/history') },
    { id: 't', type: 'TrendChart', title: 'Current metric history', points: bind('/metric/history'), target: bind('/metric/target'), unit: bind('/metric/unit'), direction: bind('/metric/direction'), freshness: bind('/metric/freshness') },
  ]);
  const regressionData = dataModel({
    label: 'Security findings', current: 5, unit: '', target: 0, direction: 'lower_is_better',
    delta: '5 -> 5 (0)', freshness: 'fresh', history: [1, 5],
  });
  const rendered = await render(canvas({ surface: watchSpec, ctx: context(regressionData), fallback: null }));
  assert.equal(rendered.root.findAllByProps({ className: 'gs-metric-delta' }).length, 0, 'redundant 5 -> 5 (0) pill must be hidden');
  const svg = rendered.root.findByProps({ className: 'gs-chart-svg' });
  assert.equal(svg.props['data-tone'], 'danger');
  const spark = rendered.root.findByProps({ className: 'gs-spark' });
  assert.equal(spark.props['data-tone'], 'danger');
  const yTicks = rendered.root.findAll(n => n.type === 'text' && n.props.className === 'gs-chart-tick' && n.props.textAnchor === 'end').map(n => n.children.join(''));
  assert.deepEqual(yTicks, ['6', '4', '2', '0'], 'integer findings use clean non-negative integer ticks');

  // Neutral series stays monochrome
  const neutralData = dataModel({
    label: 'Security findings', current: 3, unit: '', target: 0, direction: 'lower_is_better',
    delta: '5 -> 3 (-2)', freshness: 'fresh', history: [5, 3],
  });
  const neutralRendered = await render(canvas({ surface: watchSpec, ctx: context(neutralData), fallback: null }));
  const deltaEl = neutralRendered.root.findByProps({ className: 'gs-metric-delta' });
  assert.equal(deltaEl.children.join(''), '5 -> 3 (-2)');
  assert.equal(deltaEl.props['data-improved'], true);
  assert.equal(neutralRendered.root.findByProps({ className: 'gs-chart-svg' }).props['data-tone'], 'neutral');

  // Same-cycle reflection improvement must NOT override a live regression on /metric/history,
  // while a TrendChart bound to /metric/watchHistory keeps the reflection window's positive verdict.
  const splitWatchSpec = spec([
    { id: 'root', type: 'Stack', children: ['m', 'tCurrent', 'tWatch'] },
    { id: 'm', type: 'MetricCard', label: bind('/metric/label'), value: bind('/metric/current'), unit: bind('/metric/unit'), target: bind('/metric/target'), direction: bind('/metric/direction'), freshness: bind('/metric/freshness'), sparkline: bind('/metric/history') },
    { id: 'tCurrent', type: 'TrendChart', title: 'Live latency history', points: bind('/metric/history'), target: bind('/metric/target'), unit: bind('/metric/unit'), direction: bind('/metric/direction'), freshness: bind('/metric/freshness') },
    { id: 'tWatch', type: 'TrendChart', title: 'Reflection window', points: bind('/metric/watchHistory'), target: bind('/metric/target'), unit: bind('/metric/unit'), direction: bind('/metric/direction'), freshness: bind('/metric/freshness') },
  ]);
  const splitData: GoalSurfaceDocument['dataModel'] = {
    ...dataModel({
      label: 'Latency', current: 120, unit: 'ms', target: 80, direction: 'lower_is_better',
      freshness: 'fresh', history: [42, 120],
      watchHistory: [186, 42],
      watch: { cycleId: 'cyc-live', beforeValue: 186, afterValue: 42, verdict: 'improved', freshness: 'fresh' },
    }),
    loop: { id: 'l1', template: 'custom', autonomyMode: 'propose', state: 'watching', cycleId: 'cyc-live', cycleStage: 'reflecting' },
  };
  const splitRendered = await render(canvas({ surface: splitWatchSpec, ctx: context(splitData), fallback: null }));
  const splitSpark = splitRendered.root.findByProps({ className: 'gs-spark' });
  assert.equal(splitSpark.props['data-tone'], 'danger', 'MetricCard sparkline on /metric/history marks regression as danger');
  const splitCharts = splitRendered.root.findAllByProps({ className: 'gs-chart-svg' });
  assert.equal(splitCharts.length, 2);
  assert.equal(splitCharts[0].props['data-tone'], 'danger', 'TrendChart on /metric/history must not be overridden by reflection improved verdict');
  assert.equal(splitCharts[1].props['data-tone'], 'positive', 'TrendChart on /metric/watchHistory preserves reflection improved verdict');

  // Fractional Y-axis tick labels must remain distinct across small ratios while preserving integer ticks.
  const trendOnlySpec = spec([
    { id: 't', type: 'TrendChart', title: 'Low error rate', points: bind('/metric/history'), unit: bind('/metric/unit'), direction: bind('/metric/direction'), freshness: bind('/metric/freshness') },
  ], 't');
  const readYAxisTicks = (view: ReactTestRenderer) =>
    view.root
      .findAll(n => n.type === 'text' && n.props.className === 'gs-chart-tick' && n.props.textAnchor === 'end')
      .map(n => ({ label: n.children.join(''), y: Number(n.props.y) }));

  for (const loc of ['zh', 'en', 'ja'] as const) {
    setLocale(loc);
    const smallRatioRendered = await render(canvas({
      surface: trendOnlySpec,
      ctx: context(dataModel({
        label: 'Error rate', current: 0.0003, unit: '', target: null, direction: 'lower_is_better',
        freshness: 'fresh', history: [0.0001, 0.0002, 0.0003],
      })),
      fallback: null,
    }));
    const smallRatioTicks = readYAxisTicks(smallRatioRendered);
    assert.deepEqual(smallRatioTicks.map(t => t.label), ['0.0003', '0.0002', '0.0001']);
    assert.equal(new Set(smallRatioTicks.map(t => t.y)).size, smallRatioTicks.length, 'each Y tick has a distinct vertical position');
    await unmountAll();
  }
  setLocale('zh');

  const ultraSmallRendered = await render(canvas({
    surface: trendOnlySpec,
    ctx: context(dataModel({
      label: 'Packet drop ratio', current: 3e-8, unit: '', target: null, direction: 'lower_is_better',
      freshness: 'fresh', history: [1e-8, 2e-8, 3e-8],
    })),
    fallback: null,
  }));
  const ultraSmallTicks = readYAxisTicks(ultraSmallRendered);
  assert.ok(ultraSmallTicks.length >= 3);
  assert.equal(new Set(ultraSmallTicks.map(t => t.label)).size, ultraSmallTicks.length, 'ultra-small scientific tick labels stay distinct');
  assert.ok(ultraSmallTicks.every(t => t.label !== '0' && t.label.length <= 8), 'ultra-small non-zero ticks stay compact and non-zero');
  await unmountAll();

  const offsetSmallStepRendered = await render(canvas({
    surface: trendOnlySpec,
    ctx: context(dataModel({
      label: 'Offset ratio', current: 100.0003, unit: '', target: null, direction: 'lower_is_better',
      freshness: 'fresh', history: [100.0001, 100.0002, 100.0003],
    })),
    fallback: null,
  }));
  const offsetTicks = readYAxisTicks(offsetSmallStepRendered);
  assert.equal(new Set(offsetTicks.map(t => t.label)).size, offsetTicks.length, 'offset small-step tick labels stay distinct');
  await unmountAll();

  const integerControlRendered = await render(canvas({
    surface: trendOnlySpec,
    ctx: context(dataModel({
      label: 'Findings', current: 5, unit: '', target: null, direction: 'lower_is_better',
      freshness: 'fresh', history: [0, 1, 5],
    })),
    fallback: null,
  }));
  assert.deepEqual(readYAxisTicks(integerControlRendered).map(t => t.label), ['6', '4', '2', '0'], 'integer control keeps whole-number axis labels');

  // Stale Watch reflection (watch.freshness='stale', verdict='inconclusive') must render neutral tone
  // and must never mark formatted delta as data-improved="true".
  const staleWatchSpec = spec([
    { id: 'root', type: 'Stack', children: ['m', 't'] },
    { id: 'm', type: 'MetricCard', label: bind('/metric/label'), value: bind('/metric/after'), unit: bind('/metric/unit'), target: bind('/metric/target'), direction: bind('/metric/direction'), delta: bind('/metric/afterDelta'), freshness: bind('/metric/watch/freshness'), sparkline: bind('/metric/watchHistory') },
    { id: 't', type: 'TrendChart', title: 'Watch reflection', points: bind('/metric/watchHistory'), target: bind('/metric/target'), unit: bind('/metric/unit'), direction: bind('/metric/direction'), freshness: bind('/metric/watch/freshness') },
  ]);
  const staleWatchData: GoalSurfaceDocument['dataModel'] = {
    goal: { id: 'g', title: 'Security findings', stage: 'watch', status: 'active' },
    metric: {
      ...metric({
        label: 'Security findings', current: 0, unit: '', target: 0, direction: 'lower_is_better',
        freshness: 'stale', history: [5, 0],
      }),
      after: 0,
      afterDelta: '5 -> 0 (-5)',
      watchHistory: [5, 0],
      watch: { cycleId: 'cyc-stale', beforeValue: 5, afterValue: 0, verdict: 'inconclusive', freshness: 'stale' },
    },
    loop: { id: 'l-stale', template: 'security', autonomyMode: 'propose', state: 'watching', cycleId: 'cyc-stale', cycleStage: 'reflecting' },
  };
  const staleWatchView = await render(canvas({ surface: staleWatchSpec, ctx: context(staleWatchData), fallback: null }));
  assert.equal(staleWatchView.root.findByProps({ className: 'gs-spark' }).props['data-tone'], 'neutral', 'stale reflection sparkline stays neutral');
  assert.equal(staleWatchView.root.findByProps({ className: 'gs-chart-svg' }).props['data-tone'], 'neutral', 'stale reflection TrendChart stays neutral');
  assert.equal(staleWatchView.root.findByProps({ className: 'gs-metric-delta' }).props['data-improved'], undefined, 'stale delta must not claim verified improvement');
  await unmountAll();

  // Outage / stale live series in TrendChart, GoalSurfaceOverview, and GoalHome must stay neutral.
  const overviewGoal: LoopxGoal = {
    goalId: 'g', title: 'Security', status: 'active', activationState: 'active',
    objective: 'Zero findings', parentId: null, agents: [], lifecyclePhase: null, updatedAt: null,
  };
  const emptyDetail: LoopxGoalDetail = {
    goalId: 'g', title: 'Security', activationState: 'active', status: 'active', waitingOn: null,
    recommendedAction: null, hostTurns: null, channel: null, monitors: [],
    userTodos: { items: [], total: 0, done: 0, open: 0, complete: true },
    agentTodos: { items: [], total: 0, done: 0, open: 0, complete: true },
  };
  for (const nonFresh of [
    { current: 0, freshness: 'stale' as const, history: [5, 0] },
    { current: 0, freshness: 'unavailable' as const, history: [5, 0, null] },
    { current: null, freshness: 'fresh' as const, history: [5, 0, null] },
  ]) {
    const nonFreshData: GoalSurfaceDocument['dataModel'] = {
      goal: { id: 'g', title: 'Security', stage: 'explore', status: 'active' },
      metric: metric({ label: 'Findings', unit: '', target: 0, direction: 'lower_is_better', ...nonFresh }),
      evidence: [], solutions: [], selectedSolutionId: null, pr: null, loop: null,
    };
    const chartView = await render(canvas({ surface: trendOnlySpec, ctx: context(nonFreshData), fallback: null }));
    assert.equal(chartView.root.findByProps({ className: 'gs-chart-svg' }).props['data-tone'], 'neutral');
    await unmountAll();

    const ovView = await render(React.createElement(GoalItemActions.Provider, { value: { discuss() {} } },
      React.createElement(GoalSurfaceOverview, {
        reader: { goal: overviewGoal, tree: null, onOpen() {} },
        detail: emptyDetail, data: nonFreshData, children: null,
      })));
    const ovSparks = ovView.root.findAllByProps({ className: 'gs-spark' });
    for (const s of ovSparks) assert.equal(s.props['data-tone'], 'neutral');
    if (nonFresh.freshness === 'stale') assert.equal(ovSparks.length, 1);
    await unmountAll();

    const homeView = await render(React.createElement(GoalItemActions.Provider, { value: { discuss() {} } },
      React.createElement(GoalHome, {
        goalId: 'g', refreshKey: 1, detail: emptyDetail, goal: overviewGoal, tree: null,
        observations: nonFreshData, draftEdits: {}, onChoose() {}, onDraft() {}, onOpen() {},
      })));
    const homeSparks = homeView.root.findAllByProps({ className: 'gs-spark' });
    for (const s of homeSparks) assert.equal(s.props['data-tone'], 'neutral');
    if (nonFresh.freshness === 'stale') assert.equal(homeSparks.length, 1);
    await unmountAll();
  }
});

test('since-last-view stays quiet on first visit or unchanged state, surfaces concrete diffs, and recedes on mark-read', async context => {
  context.after(unmountAll);
  const store = new Map<string, string>();
  const storage = { getItem: (key: string) => store.get(key) ?? null, setItem: (key: string, value: string) => { store.set(key, value); } };
  const baseData: GoalSurfaceDocument['dataModel'] = {
    goal: { id: 'g', title: 'T', stage: 'explore', status: 'active' },
    metric: metric({ current: 3.4, freshness: 'fresh' }),
    evidence: [{ id: 'ev-1', source: 'probe', severity: 'medium', title: 'Old finding', detail: 'd' }],
    solutions: [],
    selectedSolutionId: null,
    pr: null,
    loop: { id: 'l1', template: 'custom', autonomyMode: 'propose', state: 'watching', cycleId: 'c1', cycleStage: 'suggested' },
  };
  const prev = buildGoalViewCheckpoint(baseData, detail({ goalId: 'g' }), null, () => '2026-12-22T01:00:00Z');
  assert.deepEqual(diffSinceLastView(null, prev), [], 'first visit never invents changes');
  assert.deepEqual(diffSinceLastView(prev, prev), [], 'unchanged state stays quiet');

  writeGoalViewCheckpoint(storage, 'host-1', 'g', prev);
  assert.equal(readGoalViewCheckpoint(storage, 'host-1', 'g')?.seenAt, '2026-12-22T01:00:00Z');
  assert.equal(readGoalViewCheckpoint(storage, 'host-2', 'g'), null, 'host isolation');
  storage.setItem(GOAL_VIEW_CHECKPOINT_KEY, '{"goals":{"__proto__":{"seenAt":"2026-12-22T00:00:00Z"}}}');
  assert.equal(readGoalViewCheckpoint(storage, null, '__proto__'), null, 'prototype pollution ignored');
  storage.setItem(GOAL_VIEW_CHECKPOINT_KEY, '{corrupt');
  assert.equal(readGoalViewCheckpoint(storage, 'host-1', 'g'), null, 'corrupt JSON fails closed');

  const nextData: GoalSurfaceDocument['dataModel'] = {
    ...baseData,
    goal: { ...baseData.goal, stage: 'decide' },
    loop: { ...baseData.loop!, cycleStage: 'awaiting_direction' },
    metric: metric({ current: 4.1, freshness: 'fresh' }),
    evidence: [
      ...baseData.evidence!,
      { id: 'ev-2', source: 'telemetry', severity: 'high', title: 'New finding', detail: 'd2' },
    ],
    solutions: [{ id: 'sol-1', title: 'Fix', summary: 's', risk: 'low', scope: '1 file', tradeoffs: [] }],
    pr: { number: 42, branch: 'fix/x', stats: '1 file', testReport: 'ok', testStatus: 'passed', lines: [] },
  };
  const next = buildGoalViewCheckpoint(nextData, detail({ goalId: 'g' }), null, () => '2026-12-22T02:00:00Z');
  const changes = diffSinceLastView(prev, next);
  assert.ok(changes.some(item => item.kind === 'stage_changed'));
  assert.ok(changes.some(item => item.kind === 'metric_changed'));
  assert.ok(changes.some(item => item.kind === 'evidence_added'));
  assert.ok(changes.some(item => item.kind === 'solutions_added'));
  assert.ok(changes.length <= 5, 'changes list stays bounded');

  // Switching the UI stage tab while the loop cycle remains in awaiting_direction must not invent a stage change.
  const tabPeek = buildGoalViewCheckpoint({
    ...nextData,
    goal: { ...nextData.goal, stage: 'watch' },
  }, detail({ goalId: 'g' }), null, () => '2026-12-22T02:05:00Z');
  assert.deepEqual(diffSinceLastView(next, tabPeek), [], 'tab inspection never fakes a stage transition');

  const outage = buildGoalViewCheckpoint({
    ...baseData,
    metric: metric({ current: null, freshness: 'unavailable' }),
  }, detail({ goalId: 'g' }), null, () => '2026-12-22T02:00:00Z');
  assert.ok(diffSinceLastView(prev, outage).some(item => item.kind === 'metric_unavailable'));
});

test('since-last-view preserves a pending owner gate through a tree outage and acknowledgement until a present tree resolves it', () => {
  const store = new Map<string, string>();
  const storage = { getItem: (key: string) => store.get(key) ?? null, setItem: (key: string, value: string) => { store.set(key, value); } };
  const data: GoalSurfaceDocument['dataModel'] = {
    goal: { id: 'g', title: 'T', stage: 'explore', status: 'active' },
    evidence: [], solutions: [], selectedSolutionId: null, pr: null, loop: null,
  };
  const tree = (pendingOwnerGate: AcceptanceTreeView['pendingOwnerGate']): AcceptanceTreeView => ({
    revision: 1,
    objective: 'Release safely',
    firstScreenMode: 'compact_gates',
    activeTier: 'default_on',
    pairedAbbaActive: false,
    outOfTreeSealActive: false,
    l4BranchingActive: false,
    milestoneStatus: 'active',
    gates: [{ id: 'g', title: 'Owner approval', tier: 'owner_gated', verdict: 'unverified', thresholdLabel: null, counterexampleRef: null, sealedHoldout: false, externalPackId: null, addedBy: 'owner' }],
    metrics: [],
    pendingOwnerGate,
  });
  const pendingGate: NonNullable<AcceptanceTreeView['pendingOwnerGate']> = {
    gateId: 'g', requestedBy: 'agent', requestedAt: '2026-12-22T01:00:00Z', reason: 'Approve release', violations: [],
  };
  const baseline = buildGoalViewCheckpoint(data, undefined, tree(pendingGate), () => '2026-12-22T01:00:00Z');
  assert.equal(baseline.acceptanceTreeAvailable, true);
  assert.equal(baseline.pendingOwnerGateId, 'g');

  const changedData: GoalSurfaceDocument['dataModel'] = {
    ...data,
    evidence: [{ id: 'ev-new', source: 'probe', severity: 'medium', title: 'New finding', detail: 'd' }],
  };
  // Neither the data model nor the reader has a tree during this revisit.
  const missingTree = buildGoalViewCheckpoint(changedData, undefined, undefined, () => '2026-12-22T02:00:00Z');
  assert.equal(missingTree.acceptanceTreeAvailable, false);
  assert.equal(missingTree.pendingOwnerGateId, undefined);
  const outageChanges = diffSinceLastView(baseline, missingTree);
  assert.ok(outageChanges.some(item => item.kind === 'evidence_added'), 'the unrelated evidence change is still reported');
  assert.deepEqual(outageChanges.filter(item => item.kind.startsWith('gate_')), [], 'a missing tree cannot resolve or open a gate');

  const acknowledged = acknowledgeGoalViewChanges(baseline, missingTree);
  assert.equal(acknowledged.acceptanceTreeAvailable, false, 'the acknowledgement still records an unavailable current tree');
  assert.equal(acknowledged.pendingOwnerGateId, 'g', 'mark-read carries forward the last known gate');
  writeGoalViewCheckpoint(storage, null, 'g', acknowledged);
  const storedBaseline = readGoalViewCheckpoint(storage, null, 'g');
  assert.ok(storedBaseline);
  assert.equal(storedBaseline.acceptanceTreeAvailable, false);
  assert.equal(storedBaseline.pendingOwnerGateId, 'g', 'the carried gate survives localStorage serialization');
  assert.deepEqual(diffSinceLastView(storedBaseline, missingTree), [], 'acknowledgement clears the unrelated change without inventing a gate transition');

  const returnedTree = buildGoalViewCheckpoint(changedData, undefined, tree(pendingGate), () => '2026-12-22T03:00:00Z');
  assert.deepEqual(diffSinceLastView(storedBaseline, returnedTree), [], 'the same returning gate is neither new nor resolved');

  const resolvedTree = buildGoalViewCheckpoint(changedData, undefined, tree(null), () => '2026-12-22T04:00:00Z');
  assert.equal(resolvedTree.acceptanceTreeAvailable, true);
  assert.equal(resolvedTree.pendingOwnerGateId, null);
  assert.deepEqual(diffSinceLastView(storedBaseline, resolvedTree).map(item => item.kind), ['gate_resolved'], 'an explicit null on a present tree resolves the carried gate');
  assert.deepEqual(diffSinceLastView(returnedTree, resolvedTree).map(item => item.kind), ['gate_resolved'], 'the direct pending-to-null transition also resolves it');

  // Existing localStorage records predate acceptanceTreeAvailable and remain readable.
  const legacyRaw: Record<string, unknown> = { ...baseline };
  delete legacyRaw.acceptanceTreeAvailable;
  storage.setItem(GOAL_VIEW_CHECKPOINT_KEY, JSON.stringify({ goals: { legacy: legacyRaw } }));
  const legacy = readGoalViewCheckpoint(storage, null, 'legacy');
  assert.ok(legacy);
  assert.equal(legacy.acceptanceTreeAvailable, true, 'legacy checkpoints retain their prior observed-tree semantics');
  assert.equal(legacy.pendingOwnerGateId, 'g');
  assert.deepEqual(
    diffSinceLastView(legacy, resolvedTree).map(item => item.kind).filter(kind => kind.startsWith('gate_')),
    ['gate_resolved'],
  );
});

test('localizeSynthesizedText translates stock daemon copy across zh/en/ja and preserves custom text verbatim', () => {
  try {
    setLocale('zh');
    assert.equal(localizeSynthesizedText('Choose the direction; a human starts the sandbox build'), t('a2ui.synth.banner.decide'));
    assert.equal(localizeSynthesizedText('Solution options'), t('a2ui.synth.section.solutions'));
    assert.equal(localizeSynthesizedText('Dismiss cycle'), t('a2ui.action.dismiss_cycle'));
    assert.match(localizeSynthesizedText('Cycle cyc-123 updated 2026-12-22T06:40:00Z') ?? '', /本轮周期更新于/);
    assert.equal(localizeSynthesizedText('Review exact test commands and results'), t('a2ui.synth.check.tests'));
    assert.equal(localizeSynthesizedText('Inspect changed files and unified diff'), t('a2ui.synth.check.diff'));
    assert.equal(localizeSynthesizedText('Open PR #419 and review CI'), t('a2ui.synth.check.openPr', '#419'));
    assert.equal(localizeSynthesizedText('Custom agent briefing headline'), 'Custom agent briefing headline');
    assert.equal(localizeSynthesizedText('No telemetry connected'), 'No telemetry connected');
    setLocale('ja');
    assert.equal(localizeSynthesizedText('Replanning required: measured regression'), t('a2ui.synth.replan.regressedTitle'));
    setLocale('en');
    assert.equal(localizeSynthesizedText('Grounded observations and open hypotheses'), 'Grounded observations and open hypotheses');
  } finally { setLocale('zh'); }
});

test('EvidenceList folds long populated lists beyond 4 findings and expands in place', async testCtx => {
  testCtx.after(unmountAll);
  const items = Array.from({ length: 6 }, (_, i) => ({
    id: `ev-${i}`, source: 'probe', severity: (i === 0 ? 'high' : 'low') as 'high' | 'low',
    title: `Finding ${i + 1}`, detail: `Detail ${i + 1}`,
  }));
  const surface = spec([{ id: 'ev', type: 'EvidenceList', title: 'Evidence', items: bind('/evidence') }], 'ev');
  const view = await render(canvas({ surface, ctx: context({ goal: { id: 'g', title: 'T' }, evidence: items }) }));
  assert.equal(view.root.findAllByType('li').length, 4);
  const toggle = view.root.findByProps({ className: 'ghost gs-evidence-more' });
  assert.equal(says(toggle), t('a2ui.evidence.showMore', 2));
  await act(async () => toggle.props.onClick());
  assert.equal(view.root.findAllByType('li').length, 6);
  assert.equal(says(view.root.findByProps({ className: 'ghost gs-evidence-more' })), t('a2ui.evidence.showLess'));
});

test('attached Stitch Loop surfaces the 4-stage bar automatically, keeps decide/review/watch focused, and supports mark-read', async context => {
  const globals = globalThis as Record<string, unknown>;
  const savedWindow = globals.window;
  const store = new Map<string, string>();
  globals.window = { localStorage: { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => { store.set(k, v); } } };
  context.after(async () => { await unmountAll(); globals.window = savedWindow; });

  const prev = buildGoalViewCheckpoint({
    goal: { id: 'g', title: 'T', stage: 'explore', status: 'active' },
    metric: metric({ current: 2, freshness: 'fresh' }),
    evidence: [], solutions: [], selectedSolutionId: null, pr: null, loop: null,
  }, undefined, null, () => '2026-12-22T01:00:00Z');
  writeGoalViewCheckpoint(store.size >= 0 ? (globals.window as { localStorage: Storage }).localStorage : null, null, 'g', prev);

  const api = new Api('');
  const attachedLoop: StitchLoop = {
    id: 'loop-1', goalId: 'g', name: 'Guard', template: 'security', repoPath: '/srv/repo',
    targetUrl: null, autonomyMode: 'propose', paused: false, state: 'optimizing',
    cycleId: 'cyc-1', cycleStage: 'awaiting_direction', updatedAt: null, lastProbedAt: null,
  };
  const decideEnv = {
    ok: true, goalId: 'g', stage: 'decide' as const, source: 'synthesized' as const,
    updatedAt: '2026-12-22T06:40:00Z',
    surface: spec([
      { id: 'root', type: 'Stack', children: ['banner', 'sols'] },
      { id: 'banner', type: 'StatusBanner', tone: 'warning', title: 'Choose the direction; a human starts the sandbox build', subtitle: bind('/goal/sinceDelta') },
      { id: 'sols', type: 'SolutionCompare', title: 'Solution options', items: bind('/solutions'), selectedId: bind('/selectedSolutionId') },
    ]),
    dataModel: {
      goal: { id: 'g', title: 'T', stage: 'decide' as const, sinceDelta: 'Cycle cyc-1 updated 2026-12-22T06:40:00Z' },
      metric: metric({ current: 1, freshness: 'fresh' }),
      evidence: [],
      solutions: [{ id: 's1', title: 'Minimal patch', summary: 'Fix TLS', risk: 'low' as const, scope: '1 file', tradeoffs: ['Small'], visualPreviewPath: 'https://example.com/preview' }],
      selectedSolutionId: null,
      loop: { id: 'loop-1', template: 'security' as const, autonomyMode: 'propose' as const, state: 'optimizing' as const, cycleId: 'cyc-1', cycleStage: 'awaiting_direction' as const },
    },
    loop: attachedLoop,
    activeCycle: { id: 'cyc-1' },
  };
  context.mock.method(api, 'listStitchLoops', async () => [attachedLoop]);
  context.mock.method(api, 'getGoalDetail', async () => detail({ goalId: 'g' }));
  context.mock.method(api, 'getGoalSurface', async () => decideEnv);

  const page = await render(React.createElement(GoalSurfaceRenderer, {
    api, goalId: 'g', reader: { goal, tree: null, onOpen() {} }, onClassic() {},
  }));
  await settle();

  const bar = page.root.findByProps({ className: 'gs-bar' });
  assert.equal(bar.props.hidden, false, 'stage bar surfaces automatically when a Stitch Loop is attached');
  assert.equal(page.root.findAllByProps({ className: 'gs-overview' }).length, 0, 'decide stage stays focused without burying proposals under overview');
  assert.ok(says(page.root).includes(t('a2ui.synth.banner.decide')), 'stock banner is localized');
  assert.ok(says(page.root).includes(t('a2ui.solution.preview')), 'safe visualPreviewPath is exposed');
  assert.equal(page.root.findAllByProps({ 'data-testid': 'goal-since-changes' }).length, 1, 'changes since last view surfaced');

  await act(async () => page.root.findByProps({ 'data-testid': 'goal-since-mark-read' }).props.onClick());
  assert.equal(page.root.findAllByProps({ 'data-testid': 'goal-since-changes' }).length, 0, 'mark-read returns strip to quiet immediately');
});

test('DiffPreview distinguishes attached PR without diff from missing PR and localizes stats cleanly', async testCtx => {
  testCtx.after(unmountAll);
  const surface = spec([{ id: 'diff', type: 'DiffPreview', pr: bind('/pr') }], 'diff');
  const attachedNoDiff = await render(canvas({
    surface,
    ctx: context({
      goal: { id: 'g', title: 'T' },
      pr: { number: 419, branch: 'fix/x', stats: '0 files · +0 / -0', testReport: '', testStatus: 'untested', lines: [] },
    }),
  }));
  const noDiffText = says(attachedNoDiff.root);
  assert.ok(noDiffText.includes(t('a2ui.pr.noDiff')), 'shows no-diff notice instead of missing-PR');
  assert.ok(!noDiffText.includes(t('a2ui.pr.empty')), 'never claims no PR attached when PR #419 is present');
  assert.ok(!noDiffText.includes('0 files'), 'omits ambiguous 0 files when no diff lines were recorded');
  await unmountAll();

  const withLines = await render(canvas({
    surface,
    ctx: context({
      goal: { id: 'g', title: 'T' },
      pr: { number: 420, branch: 'fix/y', stats: '2 files · +18 / -4', testReport: 'ok', testStatus: 'passed', lines: [{ t: 'add', s: '+ok' }] },
    }),
  }));
  assert.ok(says(withLines.root).includes(t('a2ui.pr.stats', 2, 18, 4)), 'localizes file/line stats');
});

test('GoalSurfaceOverview and GoalHome live reading.history Sparklines report danger on live regression regardless of watch.verdict', async testCtx => {
  testCtx.after(unmountAll);
  const overviewGoal: LoopxGoal = {
    goalId: 'g', title: 'Latency budget', status: 'active', activationState: 'active',
    objective: 'Keep p95 latency below 80ms', parentId: null, agents: [], lifecyclePhase: null, updatedAt: null,
  };
  const emptyDetail: LoopxGoalDetail = {
    goalId: 'g', title: 'Latency budget', activationState: 'active', status: 'active', waitingOn: null,
    recommendedAction: null, hostTurns: null, channel: null, monitors: [],
    userTodos: { items: [], total: 0, done: 0, open: 0, complete: true },
    agentTodos: { items: [], total: 0, done: 0, open: 0, complete: true },
  };
  for (const verdict of ['improved', 'inconclusive'] as const) {
    const regressedData: GoalSurfaceDocument['dataModel'] = {
      goal: { id: 'g', title: 'Latency budget', stage: 'explore', status: 'active' },
      metric: metric({
        label: 'p95 latency', current: 120, unit: 'ms', target: 80, direction: 'lower_is_better',
        freshness: 'fresh', history: [42, 120],
        watch: {
          cycleId: 'cyc-prev', verdict, beforeValue: 186, afterValue: 100,
          freshness: verdict === 'inconclusive' ? 'stale' : 'fresh',
        },
      }),
      evidence: [], solutions: [], selectedSolutionId: null, pr: null, loop: null,
    };
    const ov = await render(React.createElement(GoalItemActions.Provider, { value: { discuss() {} } },
      React.createElement(GoalSurfaceOverview, {
        reader: { goal: overviewGoal, tree: null, onOpen() {} },
        detail: emptyDetail, data: regressedData, children: null,
      })));
    assert.equal(ov.root.findByProps({ className: 'gs-spark' }).props['data-tone'], 'danger');
    await unmountAll();

    const home = await render(React.createElement(GoalItemActions.Provider, { value: { discuss() {} } },
      React.createElement(GoalHome, {
        goalId: 'g', refreshKey: 1, detail: emptyDetail, goal: overviewGoal, tree: null,
        observations: regressedData, draftEdits: {}, onChoose() {}, onDraft() {}, onOpen() {},
      })));
    assert.equal(home.root.findByProps({ className: 'gs-spark' }).props['data-tone'], 'danger');
    await unmountAll();
  }
});
