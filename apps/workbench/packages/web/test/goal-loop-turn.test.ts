import { test as nodeTest } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { Api } from '../src/api';
import { createManagedGoal } from '../src/loopx/goal-creation';
import { goalTurnFeed, tokenPercent, type DisplayTurn } from '../src/loopx/goal-loop-turn';
import { interleaveTimelineOverlays } from '../src/loopx/timeline-stream';
import type { ClassifiedLoopTask } from '../src/loopx/supervision';
import { zh } from '../src/i18n/locales/zh';
import { en } from '../src/i18n/locales/en';
import { ja } from '../src/i18n/locales/ja';

// Vitest --globals and Workbench's native test command exercise the same behavior.
const test = (globalThis as { test?: typeof nodeTest }).test ?? nodeTest;

test('unknown token values and zero limits never produce a percentage', () => {
  for (const tokenBudget of [null, 0, undefined]) assert.equal(tokenPercent({ tokenBudget, tokensUsed: 10 }), null);
  assert.equal(tokenPercent({ tokensUsed: null, tokenBudget: 4 }), null);
  assert.equal(tokenPercent({ tokensUsed: 0, tokenBudget: 4 }), 0);
  assert.equal(tokenPercent({ tokensUsed: 1320, tokenBudget: 5000 }), 26.4);
});

test('timeline deduplicates by identity and keeps unrelated dispatch, plan and intervening messages', () => {
  const tasks = ['one', 'two', 'three', 'four'].map((id, i) => ({
    task: { id, title: 'Same title', threadId: 'child-' + i, status: i === 3 ? 'awaiting_approval' : 'running' },
  })) as ClassifiedLoopTask[];
  const turns = ['co_create:one', 'different-id', 'co_create:four'].map((id, i) => ({
    id, source: 'co_create', title: 'Same title', status: 'running', threadId: i === 1 ? 'child-1' : null,
    startedAt: '2026-01-01', elapsedMs: null, tokensUsed: null, updatedAt: '2026-01-02', turnNumber: i + 1,
  })) as DisplayTurn[];
  const plan = interleaveTimelineOverlays([], tasks, [], turns);
  assert.deepEqual(plan.beforeFirst.map(row => row.kind), ['goal_turns', 'goal_turns', 'dispatch', 'plan']);
  assert.equal(plan.beforeFirst[2].key, 'dispatch:three');
  const split = interleaveTimelineOverlays([{ turnId: 't', items: [{ kind: 'user', at: '2026-01-04' } as never] }],
    [], [], Array.from({ length: 6 }, (_, i) => ({ ...turns[0], id: String(i), source: 'auto_turn',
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
    assert.equal(snapshot?.execution, null);
    assert.deepEqual(snapshot?.budget, { completedTodos: 3, totalTodos: 7 });
    assert.deepEqual(snapshot.turns.map(t => [t.id, t.status]), [['live', 'running'], ['g', 'completed'], ['cancelled', 'cancelled']]);
    await feed.run();
    assert.equal(paths.length, 4);
  } finally { globalThis.fetch = saved; }
});

test('automatic creation requires a matching managed preview and joins a silent thread exactly once', async () => {
  const preview = { agent: 'codex', goalAgent: 'codex', goalId: 'g', proposalId: 'p', permission: 'workspace_auto',
    managed: true, workspace: 'work', title: 'Build', objective: 'Build', completion: '', boundary: '' } as const;
  const saved = globalThis.fetch;
  const calls: unknown[] = [];
  globalThis.fetch = async (url, init) => {
    calls.push([String(url), JSON.parse(String(init?.body))]);
    return Response.json(String(url).endsWith('apply')
      ? { goalId: 'g', managed: true, managedAgentId: 'codex' } : { goalId: 'g', threadId: 'reader' });
  };
  try {
    await assert.rejects(createManagedGoal('', { ...preview, managed: false }));
    await assert.rejects(createManagedGoal('', { ...preview, permission: 'read_only' }));
    assert.equal(await createManagedGoal('', preview), 'reader');
    assert.deepEqual(calls, [
      ['/api/loopx/launch/apply', { proposalId: 'p', agent: 'codex', permission: 'workspace_auto', managed: true, continueGoal: true }],
      ['/api/loopx/launch/join', { goalId: 'g', agent: 'codex', cwd: 'work' }],
    ]);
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

test('pending plans retain editing and receive their own gate without another dispatch card', () => {
  const plan = { task: { id: 'p', planId: 'plan', status: 'awaiting_approval' } } as ClassifiedLoopTask;
  const request: DisplayTurn = { id: 'co_create:p', title: 'Review plan', source: 'co_create', status: 'needs_user',
    turnNumber: 1, startedAt: '', updatedAt: '', elapsedMs: null, tokensUsed: null, gate: { gateId: 'task:p', prompt: 'Proceed?' } };
  const { beforeFirst } = interleaveTimelineOverlays([], [plan], [], [request]);
  assert.equal(beforeFirst.length, 1);
  const entry = beforeFirst[0];
  assert.equal(entry.kind, 'plan');
  assert.deepEqual(entry.gates, [request]);
  assert.deepEqual(entry.tasks, [plan]);
});

test('a missing conversation after managed apply never triggers a second launch', async () => {
  const saved = globalThis.fetch;
  let applies = 0;
  globalThis.fetch = async url => {
    if (String(url).endsWith('/join')) return Response.json({}, { status: 409 });
    applies++;
    return Response.json({ managed: true, goalId: 'g', managedAgentId: 'a' });
  };
  try {
    const result = await createManagedGoal('', { managed: true, permission: 'workspace_auto', goalId: 'g',
      agent: 'a', goalAgent: 'a', proposalId: 'proposal', workspace: 'work', title: '', objective: 'Test', completion: '', boundary: '' });
    assert.equal(result, null);
    assert.equal(applies, 1);
  } finally { globalThis.fetch = saved; }
});
