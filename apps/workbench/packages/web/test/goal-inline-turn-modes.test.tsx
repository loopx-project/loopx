import { test as nodeTest } from 'node:test';
import assert from 'node:assert/strict';
import React, { useRef } from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { Api } from '../src/api';
import { GoalLoopTurnStrip, useGoalTurns, type GoalTurns } from '../src/components/GoalLoopTurnStrip';
import { renderTimelineOverlayEntries } from '../src/components/TimelineLoopCards';
import { interleaveTimelineOverlays } from '../src/loopx/timeline-stream';
import type { GoalInlineTurnItem, GoalTurnFeed, GoalExecutionModeState } from '../src/loopx/goal-loop-turn';

const test = (globalThis as { test?: typeof nodeTest }).test ?? nodeTest;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const turn = (i: number, extra: Partial<GoalInlineTurnItem> = {}): GoalInlineTurnItem => ({
  id: 't' + i, source: 'auto_turn', status: 'verified', title: 'Review ' + i, turnNumber: i,
  startedAt: new Date(1000 * i).toISOString(), updatedAt: '2026-01-01', elapsedMs: null, tokensUsed: null, ...extra,
});
const text = (el: ReactTestInstance): string => el.children.map(child => typeof child === 'string' ? child : text(child)).join('');

async function withConversation(run: (ctx: ReturnType<typeof conversation>) => Promise<void>) {
  const saved = globalThis.fetch;
  const ctx = conversation();
  try {
    await act(async () => { ctx.mount(); await tick(); });
    await run(ctx);
  } finally {
    act(() => ctx.unmount());
    globalThis.fetch = saved;
  }
}

function conversation() {
  const api = new Api('');
  const execution: GoalExecutionModeState = {
    goalId: 'g', mode: 'co_create', leaseOwner: 'workbench', drainingTargetMode: null, activeCoCreateTasks: [],
    activeAutoTurnId: null, activeAutoPhase: null, coreExecutor: null, canSwitchToAutonomous: true,
    handoffRequired: false, updatedAt: '2026-01-01',
  };
  const budget = { completedTodos: 3, totalTodos: 7, autoTurnCount: 2, coCreateRoundCount: 1,
    tokensUsed: null, tokenBudget: null, budgetRatio: null, stopConditions: ['上限时停止'], quotaAvailable: false };
  const data = { ok: true, goalId: 'g', execution, budget, turns: [] as GoalInlineTurnItem[] };
  const posts: { path: string; body: Record<string, string> }[] = [];
  let view: ReactTestRenderer, control: GoalTurns;
  let reads = 0, fail = false, delay: Promise<void> | undefined, child = '';
  globalThis.fetch = async (input, init) => {
    const path = String(input);
    if (path.endsWith('/capabilities')) return Response.json({ ok: true, adapters: [] });
    if (path.endsWith('/inline-turns')) {
      reads++;
      const result = Response.json(data);
      await delay;
      return result;
    }
    const body = JSON.parse(String(init?.body));
    posts.push({ path, body });
    if (fail) return Response.json({ error: 'unavailable' }, { status: 503 });
    if (path.endsWith('/execution-mode')) {
      if (body.strategy === 'check' && execution.handoffRequired) {
        return Response.json({ ok: false, code: 'handoff_required', error: 'handoff', execution }, { status: 409 });
      }
      if (body.strategy === 'drain') Object.assign(execution, { drainingTargetMode: 'autonomous', leaseOwner: 'draining' });
      else Object.assign(execution, { mode: body.mode, activeAutoTurnId: null, activeCoCreateTasks: [],
        leaseOwner: body.mode === 'autonomous' ? 'core_turn' : 'workbench' });
    }
    if (path.endsWith('/run-once')) execution.activeAutoTurnId = 'current';
    if (path.endsWith('/resolve')) {
      await delay;
      data.turns = [turn(1, { status: body.decision === 'defer' ? 'paused' : 'running' })];
      return Response.json({ ok: true, gateId: 'action:a/b', decision: body.decision });
    }
    return Response.json({ ok: true, execution });
  };
  function Conversation() {
    control = useGoalTurns(api, 'g', '', [], useRef<GoalTurnFeed | null>(null), 0);
    const plan = interleaveTimelineOverlays([], [], [], control.turns);
    const onOpenChildThread = (id: string) => { child = id; };
    return <><GoalLoopTurnStrip control={control} />
      {renderTimelineOverlayEntries(plan.beforeFirst, { agents: [], onOpenChildThread,
        goalTurns: { control, onOpenChildThread } })}</>;
  }
  const button = (name: string) => {
    const result = view.root.findAllByType('button').find(b => text(b).includes(name));
    assert.ok(result, name);
    return result;
  };
  return {
    mount() { view = create(<Conversation />); }, unmount() { view?.unmount(); },
    data, execution, posts, button,
    get reads() { return reads; }, get control() { return control; }, get child() { return child; },
    get root() { return view.root; }, get text() { return text(view.root); },
    failWrites(value: boolean) { fail = value; },
    hold() {
      let release!: () => void;
      delay = new Promise<void>(resolve => { release = resolve; });
      return () => { delay = undefined; release(); };
    },
    async click(name: string) {
      const item = button(name);
      assert.ok(!item.props.disabled, name);
      await act(async () => { item.props.onClick(); await tick(); });
    },
    async refresh() { await act(async () => { await control.feed.refresh(); }); },
  };
}

test('idle switch, run once and checkpoint return use distinct requests and fence dispatch', () => withConversation(async c => {
  assert.match(c.text, /待办 3\/7.*自动 2 · 协创 1.*上限时停止/);
  assert.doesNotMatch(c.text, /%/);
  assert.equal(c.control.dispatchBlocked, false);
  await c.click('自动');
  assert.match(c.text, /自动就绪/);
  assert.equal(c.control.dispatchBlocked, true);
  await c.click('跑一轮');
  assert.match(c.text, /自动运行中/);
  assert.ok(c.button('跑一轮').props.disabled);
  await c.click('协创');
  assert.equal(c.control.dispatchBlocked, false);
  assert.deepEqual(c.posts, [
    { path: '/api/loopx/goals/g/execution-mode', body: { mode: 'autonomous', strategy: 'check' } },
    { path: '/api/loopx/goals/g/turns/run-once', body: {} },
    { path: '/api/loopx/goals/g/execution-mode', body: { mode: 'co_create' } },
  ]);
}));

for (const strategy of ['drain', 'pause_and_switch', 'cancel']) {
  test('409 handoff chooses ' + strategy + ' without implicit interruption', () => withConversation(async c => {
    Object.assign(c.execution, { handoffRequired: true, canSwitchToAutonomous: false, activeCoCreateTasks: [{ taskId: 'A' }, { taskId: 'B' }] });
    await c.click('自动');
    assert.match(c.text, /当前有 2 个并行任务进行中/);
    assert.equal(c.posts.length, 1);
    await c.click(strategy === 'drain' ? '等待排空后切自动' : strategy === 'cancel' ? '取消' : '暂停任务立即切自动');
    assert.doesNotMatch(c.text, /交棒方式/);
    if (strategy === 'cancel') {
      assert.equal(c.posts.length, 1);
      assert.equal(c.control.dispatchBlocked, false);
    } else {
      assert.deepEqual(c.posts[1].body, { mode: 'autonomous', strategy });
      assert.match(c.text, strategy === 'drain' ? /等待排空交棒中/ : /自动就绪/);
      assert.equal(c.control.dispatchBlocked, true);
    }
  }));
}

test('only contiguous verified batches fold; cards expand evidence, safe artifacts and child links in place', () => withConversation(async c => {
  c.data.turns = [...Array.from({ length: 6 }, (_, i) => turn(i + 1)),
    turn(7, { source: 'co_create', threadId: 'child', evidenceSummary: 'Build passed', rationale: 'Priority',
      artifacts: [{ label: 'PR', href: 'https://example.org/42' }, { label: 'bad', href: 'javascript:void(0)' }] }),
    turn(8, { status: 'running', phase: 'coding', elapsedMs: 500, tokensUsed: 0 })];
  await c.refresh();
  assert.match(c.text, /展开更早 3 轮自动回合/);
  assert.doesNotMatch(c.text, /Review 1|Build passed/);
  assert.match(c.text, /协创派工.*自动回合.*0.5 秒.*0 Token/);
  assert.equal(c.root.findByProps({ role: 'progressbar' }).props['aria-valuenow'], 2);
  await c.click('展开更早');
  assert.match(c.text, /Review 1/);
  await c.click('收起更早');
  await c.click('Review 7');
  assert.match(c.text, /Priority.*Build passed/);
  assert.deepEqual(c.root.findAllByType('a').map(a => a.props.href), ['https://example.org/42']);
  await c.click('查看子对话');
  assert.equal(c.child, 'child');
  await c.click('Review 7');
  assert.doesNotMatch(c.text, /Build passed/);
  c.data.turns[3] = turn(4, { status: 'failed' });
  await c.refresh();
  assert.doesNotMatch(c.text, /展开更早/);
  assert.match(c.text, /Review 4失败/);
}));

for (const decision of ['approve', 'defer']) {
  test('gate ' + decision + ' keeps the prompt on failure, locks double-submits and reads back', () => withConversation(async c => {
    c.data.turns = [turn(1, { status: 'needs_user', gate: { gateId: 'action:a/b', prompt: 'Proceed?' } })];
    await c.refresh();
    const label = decision === 'approve' ? '批准继续' : '暂缓';
    c.failWrites(true);
    await c.click(label);
    assert.match(c.text, /请重试.*Proceed/);
    c.failWrites(false);
    const release = c.hold();
    await c.click(label);
    assert.ok(c.button('提交中').props.disabled);
    const duplicate = c.control.feed.resolve('action:a/b', 'defer');
    const reads = c.reads;
    await act(async () => { release(); await duplicate; await tick(); });
    assert.equal(c.reads, reads + 1);
    assert.equal(c.posts.length, 2);
    assert.deepEqual(c.posts[1], { path: '/api/loopx/goals/g/gates/action%3Aa%2Fb/resolve', body: { decision } });
    assert.doesNotMatch(c.text, /Proceed/);
    assert.match(c.text, decision === 'approve' ? /已批准继续.*运行中/ : /已暂缓.*已暂停/);
  }));
}

test('SSE changes refresh only the selected Goal and preserve expansion through delayed and superseded reads', () => withConversation(async c => {
  c.data.turns = [turn(1, { evidenceSummary: 'Before' })];
  await c.refresh();
  await c.click('Review 1');
  const feed = c.control.feed;
  const reads = c.reads;
  feed.event('goal_inline_turns.updated', { goalId: 'other' });
  assert.equal(c.reads, reads);
  const release = c.hold();
  Object.assign(c.execution, { mode: 'autonomous' });
  await act(async () => { feed.event('goal_execution_mode.changed', { goalId: 'g', execution: c.execution }); });
  assert.match(c.text, /自动就绪.*Before/);
  c.data.turns[0].evidenceSummary = 'After';
  await act(async () => { feed.event('goal_inline_turns.updated', { goalId: 'g' }); release(); await tick(); });
  assert.equal(c.reads, reads + 2);
  assert.match(c.text, /After/);
  assert.doesNotMatch(c.text, /Before/);
}));

test('a failed mode switch leaves co-creation usable and does not present a handoff', () => withConversation(async c => {
  c.failWrites(true);
  await c.click('自动');
  assert.match(c.text, /请重试/);
  assert.doesNotMatch(c.text, /交棒方式|跑一轮/);
  assert.equal(c.control.dispatchBlocked, false);
  c.failWrites(false);
  await c.click('自动');
  assert.match(c.text, /跑一轮/);
  assert.doesNotMatch(c.text, /请重试/);
}));

test('a delayed snapshot cannot take the lease back from a newer SSE change', () => withConversation(async c => {
  await act(async () => {
    c.control.feed.event('goal_execution_mode.changed', { goalId: 'g', execution: {
      ...c.execution, mode: 'autonomous', leaseOwner: 'core_turn', activeAutoTurnId: 'new', updatedAt: '2026-01-02',
    } });
    await tick();
  });
  assert.match(c.text, /自动运行中/);
  assert.equal(c.control.dispatchBlocked, true);
  assert.equal(c.control.run, undefined);
}));

test('only the gate being submitted reports progress when multiple approvals are visible', () => withConversation(async c => {
  c.data.turns = [turn(1, { status: 'needs_user', gate: { gateId: 'action:a/b', prompt: 'First?' } }),
    turn(2, { status: 'needs_user', gate: { gateId: 'second', prompt: 'Second?' } })];
  await c.refresh();
  const release = c.hold();
  await c.click('批准继续');
  assert.equal(c.text.match(/提交中/g)?.length, 1);
  assert.ok(c.button('批准继续').props.disabled);
  await act(async () => { release(); await tick(); });
}));
