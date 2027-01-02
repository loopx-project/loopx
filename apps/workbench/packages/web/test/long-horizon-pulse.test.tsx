import assert from 'node:assert/strict';
import test from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { GoalSurfaceOverview, CoreSummary } from '../src/components/GoalSurfaceOverview';
import { GoalAutomationCadence } from '../src/components/GoalAutomationCadence';
import { synthesizeLocalGoalSurface } from '../src/a2ui/goal-surface';
import { t } from '../src/i18n';
import { en } from '../src/i18n/locales/en';
import { ja } from '../src/i18n/locales/ja';
import { zh } from '../src/i18n/locales/zh';
import { parseGoalDetail } from '../src/loopx/goal-detail';
import { goalPulse, type GoalPulseSnapshot } from '../src/loopx/goal-home';
import { formatWakeLabel } from '../src/loopx/next-wake';
import { setLoopxHostId } from '../src/loopx/host-url';
import { buildSeenMarker, seenMarkerStorageKey } from '../src/loopx/since-you-looked';
import type { Thread, Api } from '../src/api';
import type { LoopxGoal } from '../src/loopx/status';
import { mergeTurns, type GoalInlineTurnItem } from '../../daemon/src/adapters/loopx/inline-turns';

Object.assign(globalThis, { React });
const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const goalId = 'pulse';
const now = Date.parse('2026-12-18T10:00:00Z');
const goal = { goalId, title: 'Ship the ledger migration', objective: 'Move billing exports.', activationState: 'active', status: 'active', parentId: null, agents: [], lifecyclePhase: null, updatedAt: null } as LoopxGoal;

function detail(monitors: Array<Record<string, unknown>> = [], listedComplete = true) {
  const agentItems = [
    { todo_id: 'a', text: 'Backfill March', status: 'open' },
    { todo_id: 'b', text: 'Map columns', status: 'done', done: true },
    ...monitors,
  ];
  return parseGoalDetail({
    goal_filter: goalId,
    attention_queue: { items: [{
      goal_id: goalId, status: 'active', activation_state: 'active', recommended_action: 'Backfill March',
      agent_todos: { open_count: 2, done_count: 8, total_count: listedComplete ? agentItems.length : agentItems.length + 5, items: agentItems },
      user_todos: { open_count: 0, done_count: 1, total_count: 1, items: [] },
    }] },
    run_history: { goals: [{ id: goalId, title: goal.title, activation_state: 'active', status: 'active' }] },
  }, goalId);
}

const DEFAULT_TURN_WINDOW = 40;

/** Build the full merged feed, then apply ManagedGoals' default last-40 selection. */
function windowedFeed(autoCount: number, coCreateCount: number) {
  const turn = (source: 'auto_turn' | 'co_create', index: number): GoalInlineTurnItem => {
    const at = new Date(now - (100 - index) * 60_000).toISOString();
    return { id: `${source}-${index}`, turnNumber: 0, source, title: `${source} ${index}`, status: 'completed',
      startedAt: at, updatedAt: at, elapsedMs: 60_000, tokensUsed: null };
  };
  const auto = Array.from({ length: autoCount }, (_, i) => turn('auto_turn', i));
  const co = Array.from({ length: coCreateCount }, (_, i) => turn('co_create', autoCount + i));
  const merged = mergeTurns({}, {}, undefined, auto, co);
  const selected = new Set(merged.turns.filter(item => item.gate).slice(-DEFAULT_TURN_WINDOW));
  for (let i = merged.turns.length - 1; i >= 0 && selected.size < DEFAULT_TURN_WINDOW; i--) selected.add(merged.turns[i]);
  const turns = merged.turns.filter(item => selected.has(item));
  const truncated = turns.length < merged.turns.length;
  return { ...merged, turns, coverage: { scope: 'goal' as const, bounded: true, sessionsInspected: 1,
    sessionsTotal: 1, turnsReturned: turns.length, truncated } };
}

async function mountAutoPulse(snapshot: GoalPulseSnapshot) {
  const parsed = detail([
    { todo_id: 'm1', text: 'Watch CI', title: 'Watch CI', status: 'open', task_class: 'continuous_monitor', next_due_at: '2099-01-01T10:00:00Z' },
  ]);
  const data = synthesizeLocalGoalSurface(parsed, 'explore').dataModel;
  const turns = { readFailed: false, turns: snapshot.turns, snapshot } as unknown as
    React.ComponentProps<typeof GoalSurfaceOverview>['reader']['turns'];
  let view!: ReactTestRenderer;
  await act(async () => {
    view = create(React.createElement(GoalSurfaceOverview, {
      reader: { goal, threads: [], tree: null, turns, onOpen() {} }, detail: parsed, data, children: null,
    }));
    await tick();
  });
  return { view, pulse: goalPulse(parsed, snapshot, null, now) };
}

function renderedAutoLabel(view: ReactTestRenderer): string | null {
  const nodes = view.root.findAllByProps({ className: 'gs-pulse-auto' });
  return nodes.length ? nodes[0].children.join('') : null;
}

test('wake labels stay short and honest at each horizon', () => {
  assert.equal(formatWakeLabel(now - 1, now), t('loopx.monitors.dueNow'));
  assert.equal(formatWakeLabel(now + 30_000, now), t('time.soon'));
  assert.equal(formatWakeLabel(now + 15 * 60_000, now), t('time.inMinutes', 15));
  assert.equal(formatWakeLabel(now + 3 * 3_600_000, now), t('time.inHours', 3));
  assert.equal(formatWakeLabel(now + 2 * 86_400_000, now), t('time.inDays', 2));
  assert.equal(formatWakeLabel('not-a-date', now), null);
  assert.equal(en['time.inMinutes'](15), 'in 15 minutes');
  assert.equal(en['time.inHours'](1), 'in 1 hour');
  assert.equal(en['time.inDays'](2), 'in 2 days');
});

test('goalPulse reads only observed auto turns and Core monitor deadlines', () => {
  const value = goalPulse(detail([
    { todo_id: 'm1', text: 'Watch CI', title: 'Watch CI', status: 'open', task_class: 'continuous_monitor', next_due_at: new Date(now + 15 * 60_000).toISOString() },
  ]), {
    turns: [
      { id: 't1', turnNumber: 1, source: 'auto_turn', status: 'completed', title: 'Checked CI', evidenceSummary: 'Two checks failed' },
      { id: 't2', turnNumber: 2, source: 'co_create', status: 'completed', title: 'Edited copy' },
    ],
    budget: { budgetRatio: 0.4 },
  }, null, now);
  assert.equal(value.autoCount, 1);
  assert.equal(value.autoRunning, false);
  assert.equal(value.recent, 'Two checks failed');
  assert.equal(value.monitorCount, 1);
  assert.equal(value.dueCount, 0);
  assert.equal(value.nextMonitor?.todoId, 'm1');
  assert.equal(value.budgetRatio, 0.4);
  assert.equal(value.monitorsComplete, true);
  assert.equal(goalPulse(detail(), null, null, now).turnRead, false);

  const ordered = goalPulse(detail([
    { todo_id: 'later', text: 'Later', status: 'open', task_class: 'continuous_monitor', next_due_at: new Date(now + 6 * 3600_000).toISOString() },
    { todo_id: 'invalid', text: 'Invalid', status: 'open', task_class: 'continuous_monitor', next_due_at: 'not-a-date' },
    { todo_id: 'sooner', text: 'Sooner', status: 'open', task_class: 'continuous_monitor', next_due_at: new Date(now + 15 * 60_000).toISOString() },
  ]), null, null, now);
  assert.equal(ordered.nextMonitor?.todoId, 'sooner', 'the next wake is the earliest valid deadline, not list order');
  const partial = goalPulse(detail([], false), null, null, now);
  assert.equal(partial.monitorsComplete, false);
  assert.equal(partial.monitorCount, 0);

  const autoSnapshot = (updatedAt: string) => ({
    turns: [{ id: 'auto-old', turnNumber: 1, source: 'auto_turn', status: 'completed', title: 'Auto title',
      evidenceSummary: 'Old auto evidence', updatedAt }],
    budget: {},
  });
  const oldAuto = goalPulse(detail(), autoSnapshot(new Date(now - 2 * 3600_000).toISOString()),
    'Newer manual progress', now, new Date(now - 3600_000).toISOString());
  assert.equal(oldAuto.recent, 'Newer manual progress', 'a stale auto turn must not replace newer Core progress');
  const freshAuto = goalPulse(detail(), autoSnapshot(new Date(now - 1800_000).toISOString()),
    'Older manual progress', now, new Date(now - 2 * 3600_000).toISOString());
  assert.equal(freshAuto.recent, 'Old auto evidence');
  const ambiguous = goalPulse(detail(), autoSnapshot(new Date(now - 1800_000).toISOString()),
    'Undated Core progress', now, null);
  assert.equal(ambiguous.recent, 'Undated Core progress');
  assert.equal(ambiguous.secondaryRecent, 'Old auto evidence', 'both notes survive when recency cannot be compared');
});

const autoPulseMatrix = [
  { name: '0 auto + 40 co, complete -> no automatic turns', auto: 0, co: 40, windowAuto: 0, truncated: false, idle: true },
  { name: '1 auto + 39 co, complete -> exact one', auto: 1, co: 39, windowAuto: 1, truncated: false, idle: false },
  { name: '1 auto + 40 co, truncated with zero rows -> never idle', auto: 1, co: 40, windowAuto: 0, truncated: true, idle: false },
  { name: '2 auto + 39 co, truncated with one row -> budget lower bound two', auto: 2, co: 39, windowAuto: 1, truncated: true, idle: false },
];
for (const entry of autoPulseMatrix) {
  test(`auto pulse matrix: ${entry.name}`, async () => {
    const feed = windowedFeed(entry.auto, entry.co);
    assert.equal(feed.turns.length, DEFAULT_TURN_WINDOW);
    assert.equal(feed.budget.autoTurnCount, entry.auto, 'mergeTurns summarizes the full feed before slicing');
    assert.equal(feed.coverage.truncated, entry.truncated);
    const { view, pulse } = await mountAutoPulse(feed);
    try {
      assert.equal(pulse.windowAutoCount, entry.windowAuto);
      assert.equal(pulse.budgetAutoCount, entry.auto);
      assert.equal(pulse.autoCount, entry.auto);
      assert.equal(pulse.autoTruncated, entry.truncated);
      assert.equal(pulse.autoCountExact, !entry.truncated);
      assert.equal(pulse.autoIdle, entry.idle);
      const label = renderedAutoLabel(view);
      if (entry.idle) assert.equal(label, t('loopx.pulse.autoIdle'));
      else if (entry.truncated) {
        assert.equal(label, t('loopx.pulse.autoTurnsAtLeast', entry.auto));
        assert.notEqual(label, t('loopx.pulse.autoIdle'));
        if (entry.windowAuto > 0) assert.notEqual(label, t('loopx.pulse.autoTurns', entry.windowAuto),
          'a partial row count must not be presented as the exact total');
      } else assert.equal(label, t('loopx.pulse.autoTurns', entry.auto));
    } finally {
      await act(async () => view.unmount());
    }
  });
}

test('a truncated zero-auto window hides the unprovable idle state', async () => {
  const feed = windowedFeed(0, 41);
  assert.equal(feed.coverage.truncated, true);
  const { view, pulse } = await mountAutoPulse(feed);
  try {
    assert.equal(pulse.autoCount, 0);
    assert.equal(pulse.autoIdle, false);
    assert.equal(renderedAutoLabel(view), null);
  } finally {
    await act(async () => view.unmount());
  }
});

test('the overview renders one pulse capsule and routes the patrol prompt through the existing chat action', async () => {
  let discussed: string | null = null;
  const parsed = detail([
    { todo_id: 'm1', text: 'Watch CI', title: 'Watch CI', status: 'open', task_class: 'continuous_monitor', next_due_at: '2099-01-01T10:00:00Z' },
  ]);
  const data = synthesizeLocalGoalSurface(parsed, 'explore').dataModel;
  const turns = {
    readFailed: false,
    turns: [{ id: 't1', turnNumber: 3, source: 'auto_turn', status: 'running', title: 'Repairing tests' }],
    snapshot: { legacy: false, turns: [{ id: 't1', turnNumber: 3, source: 'auto_turn', status: 'running', title: 'Repairing tests' }], budget: { autoTurnCount: 1, budgetRatio: 0.62 } },
  } as unknown as React.ComponentProps<typeof GoalSurfaceOverview>['reader']['turns'];
  let view!: ReactTestRenderer;
  await act(async () => {
    view = create(React.createElement(GoalSurfaceOverview, {
      reader: { goal, threads: [], tree: null, turns, onOpen() {} },
      detail: parsed,
      data,
      children: null,
    }));
  });
  try {
    const pulse = view.root.findByProps({ 'data-testid': 'goal-long-horizon-pulse' });
    assert.equal(pulse.props['data-pulse-state'], 'running');
    const text = JSON.stringify(view.toJSON());
    assert.match(text, /自动推进中/);
    assert.match(text, /下次巡检/);
    assert.match(text, /Watch CI/);
    assert.match(text, /第 3 轮/);
    const addButtons = view.root.findAllByProps({ className: 'ghost gs-pulse-add' });
    // No provider means no chat action and therefore no dead CTA.
    assert.equal(addButtons.length, 0);
  } finally {
    await act(async () => view.unmount());
  }

  // The action itself is covered by rendering inside the real context provider below.
  const { GoalItemActions } = await import('../src/components/GoalItemActions');
  await act(async () => {
    view = create(React.createElement(GoalItemActions.Provider, { value: { discuss: (value: string) => { discussed = value; } } },
      React.createElement(GoalSurfaceOverview, {
        reader: { goal, threads: [], tree: null, turns, onOpen() {} }, detail: parsed, data, children: null,
      })));
  });
  try {
    const add = view.root.findByProps({ className: 'ghost gs-pulse-add' });
    await act(async () => { add.props.onClick(); });
    assert.equal(discussed, t('loopx.pulse.addMonitorPrompt'));
  } finally {
    await act(async () => view.unmount());
  }
});

test('the pulse reports a material change since the previous visit without storing titles', async () => {
  const store = new Map<string, string>();
  const previousWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  Object.defineProperty(globalThis, 'window', { configurable: true, value: { localStorage: {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => { store.set(key, value); },
  } } });
  const key = seenMarkerStorageKey('local', goalId);
  store.set(key, JSON.stringify(buildSeenMarker({
    observedAt: '2026-12-17T00:00:00Z',
    counts: { open: 3, blocked: 0, done: 8, decisions: null },
    decisionIds: [], doneTodoIds: ['b'], blockedTodoIds: [], resultIds: [],
  })));
  const parsed = detail();
  const data = synthesizeLocalGoalSurface(parsed, 'explore').dataModel;
  let view!: ReactTestRenderer;
  try {
    await act(async () => {
      view = create(React.createElement(GoalSurfaceOverview, {
        reader: { goal, threads: [], tree: null, onOpen() {} }, detail: parsed, data, children: null,
      }));
      await tick();
    });
    const text = JSON.stringify(view.toJSON());
    assert.match(text, /自上次看过：新完成 1/);
    assert.equal(JSON.parse(store.get(key)!).counts.done, 8, 'display alone does not advance the marker');
    await act(async () => view.unmount());
    view = undefined!;
    const marker = JSON.parse(store.get(key)!);
    assert.equal(marker.counts.done, 9, 'leaving the Goal after displaying the line advances the marker');
    assert.equal(JSON.stringify(marker).includes('Backfill March'), false, 'marker keeps ids and counts only');
  } finally {
    await act(async () => view?.unmount());
    if (previousWindow) Object.defineProperty(globalThis, 'window', previousWindow);
    else Reflect.deleteProperty(globalThis, 'window');
  }
});

test('a stopped visit preserves an unseen completion for the next active visit', async () => {
  const store = new Map<string, string>();
  const previousWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  Object.defineProperty(globalThis, 'window', { configurable: true, value: { localStorage: {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => { store.set(key, value); },
  } } });
  const key = seenMarkerStorageKey('local', goalId);
  store.set(key, JSON.stringify(buildSeenMarker({
    observedAt: '2026-12-17T00:00:00Z',
    counts: { open: 3, blocked: 0, done: 8, decisions: null },
    decisionIds: [], doneTodoIds: ['b'], blockedTodoIds: [], resultIds: [],
  })));
  const parsed = detail();
  const data = synthesizeLocalGoalSurface(parsed, 'explore').dataModel;

  let mounted: ReactTestRenderer | undefined;
  const mount = async (status: 'active' | 'stopped') => {
    let view!: ReactTestRenderer;
    await act(async () => {
      view = create(React.createElement(React.StrictMode, null, React.createElement(GoalSurfaceOverview, {
        reader: { goal, threads: [], tree: null, onOpen() {} },
        detail: { ...parsed, status }, data, children: null,
      })));
      await tick();
    });
    mounted = view;
    return view;
  };

  try {
    const stopped = await mount('stopped');
    assert.equal(stopped.root.findAllByProps({ 'data-testid': 'goal-long-horizon-pulse' }).length, 0);
    assert.equal(JSON.parse(store.get(key)!).counts.done, 8, 'a hidden delta must not be consumed');
    await act(async () => stopped.unmount());
    mounted = undefined;
    assert.equal(JSON.parse(store.get(key)!).counts.done, 8, 'leaving a stopped Goal without a shown line keeps the marker');

    const active = await mount('active');
    assert.match(JSON.stringify(active.toJSON()), /自上次看过：新完成 1/);
    assert.equal(JSON.parse(store.get(key)!).counts.done, 8, 'the shown snapshot is not committed before leaving');
    await act(async () => active.unmount());
    mounted = undefined;
    assert.equal(JSON.parse(store.get(key)!).counts.done, 9);

    const revisit = await mount('active');
    assert.doesNotMatch(JSON.stringify(revisit.toJSON()), /自上次看过/);
    await act(async () => revisit.unmount());
    mounted = undefined;
    assert.equal(JSON.parse(store.get(key)!).counts.done, 9);
  } finally {
    if (mounted) await act(async () => mounted?.unmount());
    if (previousWindow) Object.defineProperty(globalThis, 'window', previousWindow);
    else Reflect.deleteProperty(globalThis, 'window');
  }
});

test('finished and stopped Goals keep their latest progress even though the running pulse is hidden', async () => {
  for (const status of ['done', 'stopped']) {
    const parsed = { ...detail(), status };
    const data = {
      ...synthesizeLocalGoalSurface(parsed, 'explore').dataModel,
      latestProgress: 'Final reconciliation evidence remains available',
      progressAt: '2026-12-18T09:00:00Z',
    };
    let view!: ReactTestRenderer;
    await act(async () => {
      view = create(React.createElement(GoalSurfaceOverview, {
        reader: { goal, threads: [], tree: null, onOpen() {} }, detail: parsed, data, children: null,
      }));
      await tick();
    });
    try {
      assert.equal(view.root.findAllByProps({ 'data-testid': 'goal-long-horizon-pulse' }).length, 0);
      assert.match(JSON.stringify(view.toJSON()), /Final reconciliation evidence remains available/);
    } finally {
      await act(async () => view.unmount());
    }
  }
});

test('cadence presets fill the existing guarded form without bypassing reduction consent or preview', async () => {
  const savedFetch = globalThis.fetch;
  setLoopxHostId(null);
  const thread = { id: 'w', title: 'Work chat', archivedAt: null, loopxInfo: { missing: false },
    loopx: { goalId, permission: 'workspace_auto' } } as unknown as Thread;
  const result = (minutes: number, revision: number) => ({ ok: true, schema_version: 'chat_automation_cadence_v0', goal_id: goalId,
    agent_id: null, automation_id: null, configuration_revision: revision, min_interval_minutes: minutes,
    enabled: minutes > 0, sources: minutes === 0 ? [] : [{ agent_id: null, automation_id: null, min_interval_minutes: minutes, revision }] });
  let cadenceReads = 0;
  globalThis.fetch = async (input) => {
    const path = String(input);
    if (path.endsWith('/preview')) return Response.json({ ...result(30, 2), written: false, preview_revision: 'preview' });
    cadenceReads += 1;
    return Response.json(result(60, 1));
  };
  const api = { host: null, thread: async () => thread } as unknown as Api;
  let view!: ReactTestRenderer;
  try {
    await act(async () => {
      view = create(React.createElement(GoalAutomationCadence, { token: undefined, goalId, api, threadId: 'w', threads: [thread], machineAvailable: true }));
    });
    const details = view.root.findByProps({ className: 'goal-cadence report-schedule' });
    const outerToggle = { open: true };
    await act(async () => { details.props.onToggle({ target: outerToggle, currentTarget: outerToggle }); await tick(); });
    const preset = view.root.findByProps({ 'data-cadence-preset': 30 });
    await act(async () => { preset.props.onClick(); });
    const input = view.root.findAllByType('input').find(node => node.props.type !== 'checkbox')!;
    assert.equal(input.props.value, '30');
    const preview = view.root.findAllByType('button').find(button => button.children.join('') === t('loopx.reportSchedule.preview'))!;
    assert.equal(preview.props['aria-disabled'], true, 'a reduction still needs explicit consent');
    const checkbox = view.root.findAllByType('input').find(node => node.props.type === 'checkbox')!;
    await act(async () => { checkbox.props.onChange({ target: { checked: true } }); });
    assert.equal(preview.props['aria-disabled'], false);
    await act(async () => { preview.props.onClick(); await tick(); });
    assert.ok(view.root.findAllByType('button').some(button => button.children.join('') === t('loopx.cadence.confirm')));
    const readsBeforeHelpToggle = cadenceReads;
    const currentDetails = view.root.findByProps({ className: 'goal-cadence report-schedule' });
    await act(async () => {
      currentDetails.props.onToggle({ target: {}, currentTarget: { open: true } });
      await tick();
    });
    assert.equal(cadenceReads, readsBeforeHelpToggle, 'nested help disclosure must not reload or reset the preview');
    const inputAfterHelp = view.root.findAllByType('input').find(node => node.props.type !== 'checkbox')!;
    assert.equal(inputAfterHelp.props.value, '30');
    assert.ok(view.root.findAllByType('button').some(button => button.children.join('') === t('loopx.cadence.confirm')));
  } finally {
    await act(async () => view?.unmount());
    globalThis.fetch = savedFetch;
    setLoopxHostId(null);
  }
});

test('CoreSummary and LongHorizonPulse show exact cumulative turn counts when certified and degrade honestly when truncated without a total', async () => {
  assert.equal(zh['loopx.home.recentTurns'](4), '最近 4 轮');
  assert.equal(en['loopx.home.recentTurns'](1), 'Recent 1 turn');
  assert.equal(en['loopx.home.recentTurns'](4), 'Recent 4 turns');
  assert.equal(ja['loopx.home.recentTurns'](4), '直近 4 回');

  // 1. Truncated tail with Core-certified exact total (15 total, 4 in window #12..#15).
  const certified: GoalPulseSnapshot = {
    legacy: false,
    turns: [12, 13, 14, 15].map(n => ({
      id: `auto-${n}`, turnNumber: n, source: 'auto_turn', status: 'verified', title: `Auto ${n}`,
    })),
    budget: { autoTurnCount: 15 },
    coverage: { truncated: true, turnsReturned: 4, bounded: true, autoCountExact: true, turnNumbersExact: true },
  };
  const { view: certifiedView, pulse: certifiedPulse } = await mountAutoPulse(certified);
  let coreView!: ReactTestRenderer;
  try {
    assert.equal(certifiedPulse.autoCount, 15);
    assert.equal(certifiedPulse.autoCountExact, true);
    assert.equal(certifiedPulse.turnNumbersExact, true);
    assert.equal(renderedAutoLabel(certifiedView), t('loopx.pulse.autoTurns', 15));
    assert.match(JSON.stringify(certifiedView.toJSON()), /第 15 轮/);

    await act(async () => {
      coreView = create(React.createElement(CoreSummary, {
        turns: { readFailed: false, turns: certified.turns, snapshot: certified } as unknown as
          React.ComponentProps<typeof CoreSummary>['turns'],
      }));
    });
    assert.match(JSON.stringify(coreView.toJSON()), /loopx turn · 第 15 轮/);
  } finally {
    await act(async () => certifiedView.unmount());
    await act(async () => coreView?.unmount());
  }

  // 2. All auto turns pushed out of tail page, but Core certifies exact total = 15.
  const zeroTailCertified: GoalPulseSnapshot = {
    legacy: false,
    turns: [],
    budget: { autoTurnCount: 15 },
    coverage: { truncated: true, turnsReturned: 0, bounded: true, autoCountExact: true, turnNumbersExact: true },
  };
  const { view: zeroView, pulse: zeroPulse } = await mountAutoPulse(zeroTailCertified);
  let zeroCoreView!: ReactTestRenderer;
  try {
    assert.equal(zeroPulse.autoCount, 15);
    assert.equal(zeroPulse.autoCountExact, true);
    assert.equal(renderedAutoLabel(zeroView), t('loopx.pulse.autoTurns', 15));
    assert.match(JSON.stringify(zeroView.toJSON()), /第 15 轮/);

    await act(async () => {
      zeroCoreView = create(React.createElement(CoreSummary, {
        turns: { readFailed: false, turns: [], snapshot: zeroTailCertified } as unknown as
          React.ComponentProps<typeof CoreSummary>['turns'],
      }));
    });
    assert.match(JSON.stringify(zeroCoreView.toJSON()), /loopx turn · 第 15 轮/);
  } finally {
    await act(async () => zeroView.unmount());
    await act(async () => zeroCoreView?.unmount());
  }

  // 3. Truncated without certified total (e.g. older Core / partial sessions): never fabricate 第 4 轮.
  const truncatedLegacy: GoalPulseSnapshot = {
    legacy: false,
    turns: [1, 2, 3, 4].map(n => ({
      id: `legacy-${n}`, turnNumber: n, source: 'auto_turn', status: 'verified', title: `Auto ${n}`,
    })),
    budget: { autoTurnCount: 4 },
    coverage: { truncated: true, turnsReturned: 4, bounded: true },
  };
  const { view: legacyView, pulse: legacyPulse } = await mountAutoPulse(truncatedLegacy);
  let legacyCoreView!: ReactTestRenderer;
  try {
    assert.equal(legacyPulse.autoCountExact, false);
    assert.equal(legacyPulse.turnNumbersExact, false);
    assert.equal(renderedAutoLabel(legacyView), t('loopx.pulse.autoTurnsAtLeast', 4));
    const legacyPulseJson = JSON.stringify(legacyView.toJSON());
    assert.match(legacyPulseJson, /最近 4 轮/);
    assert.doesNotMatch(legacyPulseJson, /第 4 轮/);

    await act(async () => {
      legacyCoreView = create(React.createElement(CoreSummary, {
        turns: { readFailed: false, turns: truncatedLegacy.turns, snapshot: truncatedLegacy } as unknown as
          React.ComponentProps<typeof CoreSummary>['turns'],
      }));
    });
    const legacyCoreJson = JSON.stringify(legacyCoreView.toJSON());
    assert.match(legacyCoreJson, /loopx turn · 最近 4 轮/);
    assert.doesNotMatch(legacyCoreJson, /第 4 轮/);
  } finally {
    await act(async () => legacyView.unmount());
    await act(async () => legacyCoreView?.unmount());
  }
});
