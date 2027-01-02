import { test as nodeTest } from 'node:test';
import assert from 'node:assert/strict';
import React, { useRef } from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { setLocale } from '../src/i18n';
import { Api } from '../src/api';
import { TurnFeedback, TurnPermission, useGoalTurns, type GoalTurns } from '../src/components/GoalInlineTurns';
import { renderTimelineOverlayEntries } from '../src/components/TimelineLoopCards';
import { interleaveTimelineOverlays } from '../src/loopx/timeline-stream';
import { readFileSync } from 'node:fs';
import type { ClassifiedLoopTask } from '../src/loopx/supervision';
import { zh } from '../src/i18n/locales/zh';
import { en } from '../src/i18n/locales/en';
import { ja } from '../src/i18n/locales/ja';
import { goalTurnFeed, type DisplayTurn, type GoalInlineTurnItem, type GoalTurnFeed } from '../src/loopx/goal-loop-turn';

const test = (globalThis as { test?: typeof nodeTest }).test ?? nodeTest;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const turn = (i: number, extra: Partial<GoalInlineTurnItem> = {}): GoalInlineTurnItem => ({
  id: 't' + i, source: 'auto_turn', status: 'verified', title: 'Review ' + i, turnNumber: i,
  startedAt: new Date(1000 * i).toISOString(), updatedAt: '2026-01-01', elapsedMs: null, tokensUsed: null, ...extra,
});
const text = (el: ReactTestInstance): string => el.children.map(child => typeof child === 'string' ? child : text(child)).join('');

async function withConversation(run: (ctx: ReturnType<typeof conversation>) => Promise<void>, parentThreadId?: string | null) {
  const saved = globalThis.fetch;
  const ctx = conversation(parentThreadId);
  try {
    await act(async () => { ctx.mount(); await tick(); });
    await run(ctx);
  } finally {
    act(() => ctx.unmount());
    globalThis.fetch = saved;
  }
}

function conversation(parentThreadId?: string | null) {
  const api = new Api('');
  const permissions: Record<string, unknown> = {};
  const budget = { completedTodos: 3, totalTodos: 7, autoTurnCount: 2, coCreateRoundCount: 1,
    tokensUsed: null, tokenBudget: null, budgetRatio: null, stopConditions: ['上限时停止'], quotaAvailable: false };
  const data = { ok: true, goalId: 'g', parentThreadId, permissions, budget, turns: [] as GoalInlineTurnItem[] };
  const posts: { path: string; body: Record<string, string> }[] = [];
  const readPaths: string[] = [];
  let view: ReactTestRenderer, control: GoalTurns;
  let permissionFailure = 0;
  let permissionFailureCode = 'read_only_unavailable';
  let reads = 0, fail = false, delay: Promise<void> | undefined, child = '';
  globalThis.fetch = async (input, init) => {
    const path = String(input);
    if (path.endsWith('/capabilities')) return Response.json({ ok: true, adapters: [] });
    if (path.includes('/inline-turns')) {
      reads++;
      readPaths.push(path);
      const result = Response.json(data);
      await delay;
      return result;
    }
    const body = JSON.parse(String(init?.body));
    posts.push({ path, body });
    if (fail) return Response.json({ error: 'unavailable' }, { status: 503 });
    if (path.endsWith('/permission')) {
      await delay;
      if (permissionFailure) return Response.json({ ok: false,
        code: permissionFailure === 409 ? permissionFailureCode : 'invalid_goal_permission', error: 'unsupported' },
      { status: permissionFailure });
      Object.assign(permissions, { permission: body.permission });
      return Response.json({ ok: true, goalId: 'g', threadId: body.threadId, goalInstanceId: body.goalInstanceId,
        permission: body.permission, permissions });
    }
    if (path.endsWith('/resolve')) {
      await delay;
      const gate = data.turns.find(t => t.gate && path.endsWith('/' + encodeURIComponent(t.gate.gateId) + '/resolve'))!.gate!;
      const outcome = gate.supportedActions && ({ approve: gate.kind === 'core_proposal' ? 'applied' : 'approved',
        defer: 'deferred', reject: 'rejected', answer: 'answered', cancel: 'cancelled' } as Record<string, string>)[body.decision];
      data.turns = [turn(1, { status: body.decision === 'defer' ? 'needs_user' : 'running' })];
      return Response.json({ ok: true, gateId: gate.gateId, decision: body.decision, outcome });
    }
    throw new Error('Unexpected request ' + path);
  };
  function Conversation() {
    control = useGoalTurns(api, 'g', '', [], useRef<GoalTurnFeed | null>(null), 0, parentThreadId);
    const plan = interleaveTimelineOverlays([], [], control.turns, parentThreadId);
    const onOpenChildThread = (id: string) => { child = id; };
    return <><TurnPermission control={control} /><TurnFeedback control={control} />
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
    data, permissions, posts, readPaths, button,
    get reads() { return reads; }, get control() { return control; }, get child() { return child; },
    get root() { return view.root; }, get text() { return text(view.root); },
    rejectPermission(status: number, code?: string) { permissionFailure = status; if (code) permissionFailureCode = code; },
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

test('repair and replan decisions interrupt verified batches', () => withConversation(async c => {
  c.data.turns = Array.from({ length: 8 }, (_, i) => turn(i + 1));
  c.data.turns[3] = turn(4, { status: 'repair_required' });
  c.data.turns[4] = turn(5, { status: 'replan_required' });
  await c.refresh();
  assert.doesNotMatch(c.text, /展开更早/);
  assert.match(c.text, /Review 4需修复.*Review 5需重新规划/);
}));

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
  assert.match(c.text, /Build passed.*PR.*本轮目标.*Priority/);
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
    c.data.turns = [turn(1, { status: 'needs_user', gate: { gateId: 'action:a/b', kind: 'task_plan', supportedActions: ['approve', 'defer'], prompt: 'Proceed?' } })];
    await c.refresh();
    const label = decision === 'approve' ? '批准开始' : '暂缓';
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
    assert.match(c.text, decision === 'approve' ? /已批准.*运行中/ : /已暂缓.*需确认/);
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
  await act(async () => { feed.event('goal_inline_turns.updated', { goalId: 'g' }); });
  assert.match(c.text, /Before/);
  c.data.turns[0].evidenceSummary = 'After';
  await act(async () => { feed.event('goal_inline_turns.updated', { goalId: 'g' }); release(); await tick(); });
  assert.equal(c.reads, reads + 2);
  assert.match(c.text, /After/);
  assert.doesNotMatch(c.text, /Before/);
}));

test('only the gate being submitted reports progress when multiple approvals are visible', () => withConversation(async c => {
  c.data.turns = [turn(1, { status: 'needs_user', gate: { gateId: 'action:a/b', kind: 'task', prompt: 'First?' } }),
    turn(2, { status: 'needs_user', gate: { gateId: 'second', kind: 'task', prompt: 'Second?' } })];
  await c.refresh();
  const release = c.hold();
  await c.click('批准开始');
  assert.equal(c.text.match(/提交中/g)?.length, 1);
  assert.ok(c.button('批准开始').props.disabled);
  await act(async () => { release(); await tick(); });
}));

test('permission grants require a separate full-access confirmation and use the Goal endpoint', () => withConversation(async c => {
  assert.equal(c.root.findAllByProps({ className: 'turn-permission' }).length, 0);
  Object.assign(c.permissions, { threadId: 'thread-a', goalInstanceId: 'instance-a', permission: 'read_only',
    availablePermissions: ['read_only', 'workspace_auto', 'full_access'] });
  await c.refresh();
  await c.click('只读');
  await c.click('工作区内自动');
  assert.equal(text(c.button('工作区内自动')), '工作区内自动');
  await c.click('工作区内自动');
  await c.click('完全权限');
  assert.equal(c.posts.length, 1);
  const release = c.hold();
  await c.click('确认授予完全权限');
  assert.equal(c.button('工作区内自动').props['aria-busy'], true);
  await act(async () => { release(); await tick(); });
  assert.deepEqual(c.posts, ['workspace_auto', 'full_access'].map((permission, index) => ({
    path: '/api/loopx/goals/g/permission', body: { permission, threadId: 'thread-a',
      expectedPermission: index === 0 ? 'read_only' : 'workspace_auto', goalInstanceId: 'instance-a' },
  })));
  assert.equal(text(c.button('完全权限')), '完全权限');
  await act(async () => {
    Object.assign(c.permissions, { permission: 'read_only', availablePermissions: [] });
    c.control.feed.event('goal_inline_turns.updated', { goalId: 'g' });
    await tick();
  });
  assert.equal(c.button('只读').props.disabled, true);
}));

test('permission changes respect the advertised ceiling, preserve the confirmed tier and stop on 404', () => withConversation(async c => {
  Object.assign(c.permissions, { threadId: 'thread-a', goalInstanceId: 'instance-a', permission: 'workspace_auto',
    availablePermissions: ['read_only', 'workspace_auto'] });
  await c.refresh();
  for (const status of [409, 400, 404]) {
    c.rejectPermission(status);
    await c.click('工作区内自动');
    assert.equal(c.button('完全权限').props.disabled, true);
    await c.click('只读');
    assert.match(c.text, status === 404 ? /服务版本不支持/ : status === 409 ? /不支持只读/ : /无法切换权限/);
    assert.equal(text(c.button('工作区内自动')), '工作区内自动');
  }
  await c.refresh();
  assert.equal(c.button('工作区内自动').props.disabled, true);
  await c.control.feed.setPermission('read_only');
  assert.equal(c.posts.length, 3);
}));

test('a stale pinned permission refreshes the persisted tier and an unpinned projection never writes', async () => {
  await withConversation(async c => {
    Object.assign(c.permissions, { threadId: 'thread-a', goalInstanceId: 'instance-a', permission: 'workspace_auto',
      availablePermissions: ['read_only', 'workspace_auto'] });
    await c.refresh();
    const reads = c.reads;
    c.rejectPermission(409, 'goal_permission_changed');
    await c.click('工作区内自动');
    await c.click('只读');
    assert.equal(c.posts.at(-1)?.body.threadId, 'thread-a');
    assert.match(c.text, /未能确认新权限/);
    assert.ok(c.reads > reads, '409 conflict refreshes the authoritative permission projection');
    assert.equal(c.permissions.permission, 'workspace_auto');
  });
  await withConversation(async c => {
    Object.assign(c.permissions, { permission: 'workspace_auto', availablePermissions: ['read_only', 'workspace_auto'] });
    await c.refresh();
    await c.control.feed.setPermission('read_only');
    assert.equal(c.posts.length, 0);
    assert.match(c.text, /未能确认新权限/);
  });
});

test('a scoped reader rejects aggregate replies and sibling permission controls', async () => {
  await withConversation(async c => {
    Object.assign(c.permissions, { threadId: 'b', permission: 'read_only', availablePermissions: ['workspace_auto'] });
    await c.refresh();
    await c.control.feed.setPermission('workspace_auto');
    assert.equal(c.posts.length, 0);
    c.data.parentThreadId = null;
    c.data.turns = [turn(1, { title: 'Unscoped private turn' })];
    await c.refresh();
    assert.ok(c.control.readFailed);
    assert.doesNotMatch(c.text, /Unscoped private turn/);
  }, 'a');
});

test('conversation feed scopes reads, timeline turns, and gate writes to the selected parent', async () => {
  await withConversation(async c => {
    c.data.turns = [
      turn(1, { id: 'co_create:plan-a', source: 'co_create', title: 'Plan A', parentThreadId: 'parent-a',
        status: 'needs_user', gate: { gateId: 'task:plan-a', kind: 'task_plan', prompt: 'Approve A', supportedActions: ['approve'] } }),
      turn(2, { id: 'co_create:plan-b', source: 'co_create', title: 'Plan B', parentThreadId: 'parent-b',
        status: 'needs_user', phase: 'awaiting_approval', gate: { gateId: 'task:plan-b', kind: 'task_plan', prompt: 'Approve B', supportedActions: ['approve'] } }),
      turn(3, { id: 'co_create:legacy', source: 'co_create', title: 'Legacy plan', status: 'needs_user',
        phase: 'awaiting_approval', gate: { gateId: 'task:legacy', kind: 'task_plan', prompt: 'Legacy', supportedActions: ['approve'] } }),
    ];
    await c.refresh();
    assert.ok(c.readPaths.some(path => path.endsWith('/inline-turns?parentThreadId=parent-a')));
    assert.match(c.text, /Plan A/);
    await c.control.feed.resolve('task:plan-b', 'approve');
    assert.equal(c.posts.length, 0);
    assert.doesNotMatch(c.text, /Plan B|Legacy plan/);
    await c.control.feed.resolve('task:plan-a', 'approve');
    assert.equal(c.posts.at(-1)?.body.parentThreadId, 'parent-a');
  }, 'parent-a');
});

const reasons = {
  owner_step_money: ['涉及费用操作', 'May incur charges', '費用が発生する操作'],
  owner_step_outward: ['涉及对外发送', 'External communication', '外部への送信'],
  owner_step_irreversible: ['涉及不可逆操作', 'Irreversible action', '元に戻せない操作'],
  permission_escalation: ['需升级权限', 'Higher permissions required', '権限の引き上げが必要'],
  workspace_boundary: ['超出目录边界', 'Outside the workspace', '作業ディレクトリの範囲外'],
  tool_approval: ['工具调用需批准', 'Tool approval required', 'ツール実行の承認が必要'],
  plan_confirmation: ['需确认执行计划', 'Plan confirmation required', '実行計画の確認が必要'],
  user_decision: ['需你拍板确认', 'Your decision required', '判断が必要'],
};

for (const [i, locale] of (['zh', 'en', 'ja'] as const).entries()) {
  test('gates explain each reason before the prompt in ' + locale, () => withConversation(async c => {
    setLocale(locale);
    try {
      for (const reasonCode of Object.keys(reasons) as (keyof typeof reasons)[]) {
        c.data.turns = [turn(1, { status: 'needs_user', gate: {
          gateId: 'gate', prompt: 'Proceed?', reasonCode, reasonSummary: 'Review report',
        } })];
        await c.refresh();
        const gate = text(c.root.findByProps({ className: 'turn-gate' }));
        assert.ok(gate.includes(reasons[reasonCode][i]));
        assert.match(gate, /Review report.*Proceed/);
        assert.doesNotMatch(c.text, /Stitch\s+Loop/i);
      }
    } finally { setLocale('zh'); }
  }));
}

test('a legacy gate uses the supplied summary or a neutral decision label', () => withConversation(async c => {
  c.data.turns = [turn(1, { status: 'needs_user', gate: { gateId: 'g1', prompt: 'Continue?', reasonSummary: 'Review' } }),
    turn(2, { status: 'needs_user', gate: { gateId: 'g2', prompt: 'Wait?' } })];
  await c.refresh();
  assert.match(c.text, /触发原因：Review.*Continue.*触发原因：需你拍板确认.*Wait/);
}));

for (const [kind, decision, label, receipt] of [
  ['tool_approval', 'approve', '允许本次', '已批准'],
  ['tool_approval', 'reject', '拒绝本次', '已拒绝本次'],
  ['core_proposal', 'approve', '批准并应用', '已应用'],
  ['input_request', 'answer', 'Main branch', '已提交回答'],
  ['input_request', 'answer', '提交回答', '已提交回答'],
  ['input_request', 'cancel', '取消回答', '已取消回答'],
] as const) {
  test(kind + ' · ' + label + ' sends only the advertised operation and displays the receipt', () => withConversation(async c => {
    const freeText = label === '提交回答';
    c.data.turns = [turn(1, { status: 'needs_user', gate: { gateId: 'request', prompt: 'Branch?', kind,
      supportedActions: kind === 'input_request' ? ['answer', 'cancel'] : kind === 'core_proposal' ? ['approve'] : ['approve', 'reject'],
      questions: [{ id: 'branch', question: 'Branch?', freeText, options: freeText ? [] : [{ label: 'Main branch', value: 'main' }] }],
    } })];
    await c.refresh();
    assert.doesNotMatch(c.text, /暂缓|批准开始/);
    if (freeText) {
      assert.equal(c.button(label).props.disabled, true);
      act(() => c.root.findByType('input').props.onChange({ target: { value: 'fix' } }));
    }
    await c.click(label);
    assert.deepEqual(c.posts.map(p => p.body), [decision === 'answer' ? { decision, answers: { branch: [freeText ? 'fix' : 'main'] } } : { decision }]);
    assert.ok(c.text.includes(receipt));
    assert.doesNotMatch(c.text, /已暂缓/);
  }));
}

test('multiple questions and legacy input open the actual child without posting a decision', () => withConversation(async c => {
  for (const kind of ['input_request', 'question']) {
    c.data.turns = [turn(1, { status: 'needs_user', threadId: 'source', gate: {
      gateId: 'input:1', prompt: 'Explain', kind, supportedActions: kind === 'question' ? undefined : ['answer', 'cancel'],
      questions: ['a', 'b'].map(id => ({ id, question: id, options: [], freeText: true })),
    } })];
    await c.refresh();
    assert.doesNotMatch(c.text, /批准|暂缓|提交回答/);
    await c.click('前往原会话回答');
    assert.equal(c.child, 'source');
    assert.equal(c.posts.length, 0);
  }
}));

test('an unconfirmed dispatch has no approval gate or worker result', () => withConversation(async c => {
  c.data.turns = [turn(1, { source: 'co_create', status: 'paused', phase: 'dispatch_unconfirmed' })];
  await c.refresh();
  assert.match(c.text, /启动未确认/);
  assert.doesNotMatch(c.text, /已暂停|已完成/);
  assert.equal(c.root.findAllByProps({ className: 'turn-gate' }).length, 0);
}));

test('cancelled tasks and restricted tool options cannot imply pause or approval', () => withConversation(async c => {
  c.data.turns = [turn(1, { status: 'cancelled', source: 'co_create' }),
    turn(2, { status: 'paused', phase: 'cancelled', source: 'co_create' }), turn(3, { status: 'needs_user',
    gate: { kind: 'tool_approval', gateId: 'approval:a', prompt: 'Command', supportedActions: ['reject'] } })];
  await c.refresh();
  assert.match(c.text, /已取消.*拒绝本次/);
  assert.doesNotMatch(c.text, /已暂停|允许本次|暂缓/);
  await c.click('拒绝本次');
  assert.match(c.text, /已拒绝本次/);
}));

test('a legacy plan can still be deferred, while legacy tool and input gates never offer defer', () => withConversation(async c => {
  c.data.turns = [turn(1, { status: 'needs_user', gate: { gateId: 'task:1', kind: 'task', prompt: 'Review' } })];
  await c.refresh();
  await c.click('暂缓');
  assert.match(c.text, /已暂缓/);
  for (const kind of ['approval', 'question', 'plan']) {
    c.data.turns = [turn(2, { threadId: 'old', status: 'needs_user', gate: { gateId: 'input:old', kind, prompt: 'Old' } })];
    await c.refresh();
    assert.doesNotMatch(text(c.root.findByProps({ className: 'turn-gate' })), /暂缓|拒绝本次|取消回答/);
    await c.click('前往原会话回答');
    assert.equal(c.child, 'old');
  }
  assert.equal(c.posts.length, 1);
}));

test('timeline deduplicates by identity and keeps unrelated dispatch and intervening messages', () => {
  const tasks = ['one', 'two', 'three', 'four'].map((id, i) => ({
    task: { id, title: 'Same title', threadId: 'child-' + i, status: i === 3 ? 'awaiting_approval' : 'running' },
  })) as ClassifiedLoopTask[];
  const turns = ['co_create:one', 'different-id', 'co_create:four'].map((id, i) => ({
    id, source: 'co_create', title: 'Same title', status: 'running', threadId: i === 1 ? 'child-1' : null,
    startedAt: '2026-01-01', elapsedMs: null, tokensUsed: null, updatedAt: '2026-01-02', turnNumber: i + 1,
  })) as DisplayTurn[];
  const plan = interleaveTimelineOverlays([], tasks, turns);
  assert.deepEqual(plan.beforeFirst.map(row => row.kind), ['goal_turns', 'goal_turns', 'dispatch']);
  assert.equal(plan.beforeFirst[2].key, 'dispatch:three');
  const split = interleaveTimelineOverlays([{ turnId: 't', items: [{ kind: 'user', at: '2026-01-04' } as never] }],
    [], Array.from({ length: 6 }, (_, i) => ({ ...turns[0], id: String(i), source: 'auto_turn',
      status: 'verified', startedAt: '2026-01-0' + (i + 1) })));
  assert.equal(split.beforeFirst[0].kind === 'goal_turns' && split.beforeFirst[0].items.length, 3);
  assert.equal(split.afterGroup.get(0)?.length, 1);
});

test('404 reads scoped legacy progress, active managed sessions and tasks without claiming verification', async () => {
  const saved = globalThis.fetch;
  const paths: string[] = [];
  globalThis.fetch = async (url, init) => {
    assert.ok(String(url).startsWith('/api/hosts/remote/proxy/'));
    assert.equal(init?.method ?? 'GET', 'GET');
    paths.push(String(url));
    if (String(url).includes('status.json')) return Response.json({ goal_filter: 'g', attention_queue: { items: [
      { goal_id: 'g', user_todos: { done_count: 1, total_count: 2 }, agent_todos: { done_count: 2, total_count: 5 } },
    ] } });
    if (String(url).includes('chat/sessions')) return Response.json({ ok: true, schema_version: 'loopx_chat_session_list_v1',
      goal_id: 'g', managed_agent_id: 'a', goal_instance_id: null, sessions: [{ session_id: 'session', goal_instance_id: null,
        goal_id: 'g', managed_agent_id: 'a', channel_id: 'agent.a', session_mode: 'managed_runtime', active_turn_id: 'live' }] });
    if (String(url).includes('steward/tasks')) return Response.json({ tasks: ['other', 'g', 'cancelled'].map(id => ({
      id, title: 'Build', returnRoute: { goalId: id === 'other' ? id : 'g' }, status: id === 'cancelled' ? id : 'completed', createdAt: '2026-01-01',
    })) });
    return new Response('not found', { status: 404 });
  };
  try {
    const feed = goalTurnFeed(new Api('', '', 'remote'), 'g');
    await feed.load(['a']);
    const { snapshot, readFailed } = feed.getSnapshot();
    assert.equal(readFailed, false);
    assert.equal(snapshot?.legacy, true);
    assert.deepEqual(snapshot?.budget, { completedTodos: 3, totalTodos: 7 });
    assert.deepEqual(snapshot.turns.map(t => [t.id, t.status]), [['live', 'running'], ['g', 'completed'], ['cancelled', 'cancelled']]);
    assert.equal(paths.length, 4);
  } finally { globalThis.fetch = saved; }
});

test('all turn labels are translated and locale sources contain no retired branding', () => {
  const keys = (dict: typeof zh) => Object.keys(dict).filter(key => key.startsWith('turns.')).sort();
  for (const [language, dict] of Object.entries({ zh, en, ja })) {
    assert.deepEqual(keys(dict), keys(zh));
    assert.ok(keys(dict).length > 0);
    for (const key of keys(dict)) assert.ok(dict[key as keyof typeof zh]);
    assert.ok(!readFileSync(new URL('../src/i18n/locales/' + language + '.ts', import.meta.url), 'utf8').includes(['Stitch', 'Loop'].join(' ')));
  }
});

test('awaiting-approval tasks defer to the conversation action panel without adding a duplicate dispatch card', () => {
  const plan = { task: { id: 'p', planId: 'plan', status: 'awaiting_approval' } } as ClassifiedLoopTask;
  const request: DisplayTurn = { id: 'co_create:p', title: 'Review plan', source: 'co_create', status: 'needs_user',
    turnNumber: 1, startedAt: '', updatedAt: '', elapsedMs: null, tokensUsed: null, gate: { gateId: 'task:p', prompt: 'Proceed?' } };
  const { beforeFirst } = interleaveTimelineOverlays([], [plan], [request]);
  assert.equal(beforeFirst.length, 0);
});

test('expanding an interrupted automatic turn checks once and distinguishes saved progress from verification', () => withConversation(async c => {
  c.data.turns = [turn(1, { status: 'failed', evidenceSummary: 'Old failure' })];
  await c.refresh();
  const reads = c.reads;
  assert.match(c.text, /失败/);
  c.data.turns = [turn(1, { status: 'idle', progressRecovered: true, progressRecoveryPhase: 'durable_writeback',
    evidenceSummary: 'Saved output' })];
  await c.click('Review 1');
  assert.equal(c.reads, reads + 1);
  assert.match(c.text, /进展已补写.*首次写回未完成。.*Saved output/);
  assert.doesNotMatch(c.text, /失败|已验真|Old failure/);
  await c.click('Review 1');
  await c.click('Review 1');
  assert.equal(c.reads, reads + 1);
  for (const [phase, label] of [['scheduler_apply', '调度已恢复'], ['quota_spend', '额度记录'], [undefined, '进展已恢复']] as const) {
    c.data.turns = [turn(1, { status: 'idle', progressRecovered: true, progressRecoveryPhase: phase, evidenceSummary: 'Saved output' })];
    await c.refresh();
    assert.ok(c.text.includes(label));
    assert.match(c.text, /Saved output/);
    assert.doesNotMatch(c.text, /进展已补写|首次写回未完成|已验真/);
  }
  c.data.turns = [turn(1, { status: 'cancelled', progressRecovered: true }),
    turn(2, { source: 'co_create', status: 'idle', progressRecovered: true })];
  await c.refresh();
  assert.doesNotMatch(c.text, /进展已补写|首次写回未完成/);
}));

test('TurnPermission composer variant renders fixed shield pill opening upward and upgrades read_only in one click', () => withConversation(async c => {
  Object.assign(c.permissions, {
    permission: 'read_only',
    availablePermissions: ['read_only', 'workspace_auto', 'full_access'],
    threadId: 'thread-1',
    goalInstanceId: 'inst-1',
  });
  await c.refresh();
  let view!: ReactTestRenderer;
  await act(async () => {
    view = create(<TurnPermission control={c.control} variant="composer" />);
  });
  try {
    const trigger = view.root.findByProps({ 'data-testid': 'composer-goal-permission' });
    assert.match(String(trigger.props.className), /\bcomposer-goal-permission\b/);
    assert.match(text(trigger), /只读/);
    await act(async () => { trigger.props.onClick(); });
    const writeOpt = view.root.findAllByProps({ role: 'menuitemradio' }).find(el => text(el).includes('工作区内自动'));
    assert.ok(writeOpt, 'expected workspace_auto option in composer permission popover');
    await act(async () => { writeOpt.props.onClick(); await tick(); });
    assert.equal(c.posts.length, 1);
    assert.equal(c.posts[0]!.body.permission, 'workspace_auto');

    // Full-access upgrade from composer variant still requires the explicit 2-step confirmation button.
    await act(async () => { trigger.props.onClick(); });
    const fullOpt = view.root.findAllByProps({ role: 'menuitemradio' }).find(el => text(el).includes('完全权限'));
    assert.ok(fullOpt);
    await act(async () => { fullOpt.props.onClick(); });
    assert.equal(c.posts.length, 1);
    const confirmFull = view.root.findAllByType('button').find(b => text(b).includes(zh['turns.allowFull']));
    assert.ok(confirmFull, 'expected explicit full_access confirmation button');
    await act(async () => { confirmFull.props.onClick(); await tick(); });
    assert.equal(c.posts.length, 2);
    assert.equal(c.posts[1]!.body.permission, 'full_access');
  } finally {
    act(() => view.unmount());
  }

  // Mounting with a pre-existing openSignal > 0 from another thread must not auto-open the popover.
  let mounted!: ReactTestRenderer;
  await act(async () => {
    mounted = create(<TurnPermission control={c.control} variant="composer" openSignal={3} />);
  });
  try {
    assert.equal(mounted.root.findAllByProps({ role: 'menuitemradio' }).length, 0);
  } finally {
    act(() => mounted.unmount());
  }
}));
