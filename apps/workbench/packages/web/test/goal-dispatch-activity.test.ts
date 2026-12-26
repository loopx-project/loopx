import assert from 'node:assert/strict';
import test from 'node:test';
import type { StewardTaskRecord, Thread } from '../src/api';
import type { ManagerDelegation } from '../src/loopx/manager';
import { buildCoreTaskDispatches, deriveGoalDispatchedAgents as derive, extractHostSubagentsFromEvents as extract,
  filterDockDispatchedEntries, filterSidebarDispatchedEntries, isAsyncSubagentHost } from '../src/loopx/goal-dispatch-activity';
import { parseLoopxStatus, type HostTurnThread } from '../src/loopx/status';
import type { StoredEvent } from '../src/timeline';

const goalId = 'g';
const at = '2026-05-01T10:00:00Z';
const turn = (state: HostTurnThread['state'], agent = 'worker'): HostTurnThread =>
  ({ state, agent, host: 'acp', lastEventAt: at });
const goal = (...threads: HostTurnThread[]) => ({ goalId, hostTurns: { threads, observedAt: at, complete: true } });
const delegation = (patch: Partial<ManagerDelegation> = {}): ManagerDelegation => ({
  goalId, requestId: 'r', agentId: 'worker', purpose: 'Audit /data00/home/example/project', decision: 'pending',
  readStatus: 'pending', returnStatus: null, ...patch,
});
const ev = (seq: number, type: string, data: StoredEvent['data'] = {}, turnId = 't'): StoredEvent =>
  ({ threadId: 'parent', type, seq, data, turnId, ts: at });
const start = ev(1, 'tool.start', { id: 'worker', tool: 'invoke_subagent', status: 'in_progress',
  input: { Role: '  audit ', TypeName: 'reviewer', Prompt: 'private' } });

test('only observed open turns count, with partial coverage separate from activity and scoped detail preferred', () => {
  assert.deepEqual(derive({ goalId }), { entries: [], activeEntries: [], activeCount: 0, liveCount: 0,
    corePartial: false, workerObservationIssue: null });
  const active = goal(turn('turn_open'), turn('unknown'), turn('archived'), turn('idle'));
  const result = derive({ goalId, goal: active, detail: { ...goal(), goalId: 'foreign' } });
  assert.equal(result.corePartial, true);
  assert.deepEqual(result.entries.map(e => [e.source, e.state, e.active, e.live]), [['core_turn', 'running', true, true]]);
  const idle = goal(turn('idle'));
  idle.hostTurns.complete = false;
  const scoped = derive({ goalId, goal: active, detail: idle });
  assert.equal(scoped.corePartial, true);
  assert.equal(scoped.entries.length, 0);
});

test('delegation state comes exclusively from decision, receipt, and return status', () => {
  const cases: [Partial<ManagerDelegation>, string, boolean, boolean][] = [
    [{}, 'delivered', true, false], [{ decision: 'not_recorded', readStatus: 'supplied' }, 'read', true, false],
    [{ decision: 'adopt' }, 'adopted', true, true], [{ decision: 'defer' }, 'deferred', false, false],
    [{ decision: 'reject' }, 'rejected', false, false], [{ returnStatus: 'queued' }, 'returning', true, true],
    [{ returnStatus: 'delivered', decision: 'adopt', hasRemainingWork: true }, 'adopted', true, true],
    [{ returnStatus: 'delivered', decision: 'adopt' }, 'returned', false, false],
    [{ requestCancelled: true, decision: 'adopt' }, 'cancelled', false, false],
    [{ requestCancelled: true, decision: 'adopt', returnStatus: 'delivered' }, 'cancelled', false, false],
    [{ returnStatus: 'unavailable', decision: 'adopt' }, 'unknown', false, false],
    [{ decision: 'unavailable' }, 'unknown', false, false], [{ decision: 'adopt later' }, 'unknown', false, false],
  ];
  for (const [patch, state, active, live] of cases) {
    const result = derive({ goalId, delegations: [delegation(), delegation(patch), delegation({ goalId: 'other' })] });
    assert.deepEqual(result.entries.map(e => [e.state, e.active, e.live, e.requestId, e.target]),
      [[state, active, live, 'r', { kind: 'steward', goalId }]]);
    assert.doesNotMatch(result.entries[0].summary!, /\/data00|\/home/);
  }
});

test('child run state is explicit, stale and unreadable worker receipts never imply liveness', () => {
  const states = ['running', 'active', 'in_progress', 'queued', 'started', 'completed', 'done', 'success', 'passed',
    'failed', 'error', 'cancelled', 'canceled', 'not running'];
  const parsed = parseLoopxStatus({ run_history: { goals: [{ id: goalId, subagent_activity: {
    source: 'run_history', parent_goal_id: goalId, child_count: states.length, visible_child_count: states.length,
    completed_count: 4, active_count: 5, quota_spend_slots: 0, items: states.map(state => ({ state, agent_role: 'audit' })),
  }, host_worker_observations: { goal_id: goalId, read_status: 'read',
    rows: ['replan_paused', 'replan_outcome_unknown'].map(status => ({
      agent_id: 'worker', status, obligation_id: status, observed_at: at,
    })) } }] } }).goals[0];
  const result = derive({ goalId, goal: parsed });
  assert.equal(result.liveCount, 5);
  assert.ok(result.activeEntries.every(e => e.source === 'core_subagent' && e.target.kind === 'overview'));
  const count = (state: string) => result.entries.filter(e => e.state === state).length;
  assert.deepEqual(['running', 'completed', 'failed', 'cancelled', 'paused', 'unknown'].map(count), [5, 4, 2, 2, 1, 2]);
  assert.ok(result.entries.filter(e => e.source === 'core_worker_observation').every(e => !e.live && !e.active));
  for (const readStatus of ['stale', 'unreadable'] as const) {
    const issue = derive({ goalId, goal: { goalId, hostWorkerObservations: { ...parsed.hostWorkerObservations!, readStatus } } });
    assert.equal(issue.workerObservationIssue, readStatus);
    assert.deepEqual(issue.entries, []);
  }
});

test('native calls survive compaction and close with their own turn, never with a sibling turn', () => {
  const update = ev(2, 'tool.update', { id: 'worker', output: { conversation_id: 'child-01' } });
  const finish = ev(3, 'tool.end', { id: 'worker', status: 'completed' });
  const child = { id: 'thread', agentSessionId: 'child-01' } as Thread;
  const call = { callId: 'worker', role: 'audit', conversationId: 'child-01', status: 'completed' };
  assert.equal(extract([start], goalId)[0].state, 'running');
  for (const events of [[finish, start, update], [ev(1, 'history.work', { subagents: [call], liveEvents: [start] })],
    [ev(1, 'history.work', { subagents: null, liveEvents: [start, update, finish] })],
    [ev(1, 'history.tool.start', { subagent: { ...call, status: 'in_progress' } }), ev(3, 'history.tool.end', { subagent: call })]]) {
    const entries = extract([...events, ev(4, 'turn.done', {}, 'another')], goalId);
    assert.equal(entries.length, 1);
    const row = entries[0];
    assert.deepEqual([row.source, row.displayName, row.conversationId, row.state, row.live, row.active, row.target],
      ['host_subagent', 'audit', 'child-01', 'dispatched', true, true, { kind: 'host_subagent', threadId: 'parent', conversationId: 'child-01' }]);
    assert.deepEqual(extract([start], goalId)[0].target, { kind: 'none' }, 'missing conversationId keeps target none');
    assert.deepEqual(extract(events, goalId, [child])[0].target, { kind: 'thread', threadId: 'thread' });
    assert.doesNotMatch(JSON.stringify(row), /private/);
    for (const type of ['turn.done', 'turn.error']) {
      const closed = extract([...events, ev(5, type)], goalId)[0];
      assert.deepEqual([closed.state, closed.live, closed.active], ['completed', false, false]);
    }
  }
  for (const status of ['failed', 'cancelled']) {
    const row = extract([start, ev(2, 'tool.end', { id: 'worker', status }), ev(3, 'turn.error')], goalId)[0];
    assert.deepEqual([row.state, row.live, row.active], [status, false, false]);
  }
  assert.equal(extract([start, ev(2, 'turn.done')], goalId)[0].live, false);
});

test('ignore prose, lookalike tools, unpaired results, and invalid destinations', () => {
  assert.deepEqual(extract([ev(1, 'message.delta', { text: 'invoke_subagent' }),
    ev(2, 'tool.start', { id: 'x', tool: 'invoke_subagent_extra', title: 'invoke_subagent', input: { Role: 'audit' } }),
    ev(3, 'tool.end', { id: 'x', tool: 'invoke_subagent', status: 'completed' }),
    ev(4, 'history.work', { subagents: null })], goalId), []);
  for (const [output, expected] of [['conversationId: valid-01', 'valid-01'], ['{"conversationId":"valid-02"}', 'valid-02'],
    ['I saw conversationId: bad-01', null], [{ conversationId: '/Users/example' }, null], [{ conversation_id: 'tiny' }, null]]) {
    const row = extract([start, ev(2, 'tool.end', { id: 'worker', output, status: 'completed' })], goalId)[0];
    assert.equal(row.conversationId, expected);
  }
});

test('an open host Turn does not establish which request an agent is working on', () => {
  const a = delegation({ requestId: 'a' });
  const b = delegation({ requestId: 'b', readStatus: 'supplied' });
  for (const delegations of [[a], [a, b], [b, a]]) {
    const result = derive({ goalId, delegations, goal: goal(turn('turn_open')) });
    const requests = result.entries.filter(e => e.source === 'core_delegation');
    assert.equal(requests.length, delegations.length);
    for (const row of requests) {
      assert.equal(row.state, row.requestId === 'a' ? 'delivered' : 'read');
      assert.equal(row.hostSurface, null);
      assert.equal(row.updatedAt, null);
      assert.equal(row.live, false);
      assert.equal(row.target.kind, 'steward');
    }
    const running = result.entries.filter(e => e.live);
    assert.deepEqual(running.map(e => [e.source, e.hostSurface, e.requestId]), [['core_turn', 'acp', null]]);
  }
});

test('AGY async invoke remains active after parent turn.done when the daemon observes the child', () => {
  const parent: Thread = { id: 'parent', agent: 'agy', agentSessionId: 'parent-session-01', status: 'idle', archivedAt: null,
    doneAt: null, cwd: '/synthetic/workspace', title: 'Synthetic parent' } as Thread;
  const events = [
    ev(1, 'tool.start', { id: 'call_001', tool: 'invoke_subagent', status: 'in_progress', input: { Role: 'P1/P2 Fixer', TypeName: 'self' } }),
    ev(2, 'tool.end', { id: 'call_001', tool: 'invoke_subagent', status: 'completed' }),
    ev(3, 'turn.done', {}, 't'),
  ];
  const observed = { byThread: { parent: [{ callId: 'agy-step-4-0', conversationId: '00000000-0000-4000-8000-000000000002',
    role: 'P1/P2 Fixer', typeName: 'self', status: 'running' as const, startedAt: at, updatedAt: at }] }, observedThreadIds: ['parent'] };
  const rows = extract(events, goalId, [parent], observed, Date.parse('2026-05-01T10:05:00Z'));
  assert.equal(rows.length, 1, 'event call and native observer reconcile into one row');
  assert.deepEqual([rows[0]!.state, rows[0]!.live, rows[0]!.active, rows[0]!.conversationId, rows[0]!.displayName],
    ['running', true, true, '00000000-0000-4000-8000-000000000002', 'P1/P2 Fixer']);

  for (const status of ['completed', 'cancelled', 'failed'] as const) {
    const terminal = { byThread: { parent: [{ ...observed.byThread.parent[0]!, status }] }, observedThreadIds: ['parent'] };
    const entry = extract(events, goalId, [parent], terminal, Date.parse('2026-05-01T10:05:00Z'))[0]!;
    assert.deepEqual([entry.state, entry.live, entry.active], [status, false, false]);
  }
  const launchOnly = events.slice(0, 3);
  const fresh = extract(launchOnly, goalId, [parent], { observedThreadIds: [] }, Date.parse('2026-05-01T10:05:00Z'))[0]!;
  assert.deepEqual([fresh.state, fresh.active, fresh.live], ['dispatched', true, true]);
  const stale = extract(launchOnly, goalId, [parent], { observedThreadIds: [] }, Date.parse('2026-05-01T10:11:00Z'))[0]!;
  assert.deepEqual([stale.state, stale.active, stale.live], ['unknown', false, false]);
  const absentFromAuthoritativeRead = extract(launchOnly, goalId, [parent], { byThread: { parent: [] }, observedThreadIds: ['parent'] })[0]!;
  assert.deepEqual([absentFromAuthoritativeRead.state, absentFromAuthoritativeRead.active], ['completed', false]);

  const otherGoalThread: Thread = { id: 'other-parent', agent: 'agy', agentSessionId: 'parent-session-02', status: 'idle',
    archivedAt: null, doneAt: null, cwd: '/synthetic/workspace', title: 'Other goal', loopxInfo: { goalId: 'other-goal', goalTitle: 'Other' } } as Thread;
  assert.deepEqual(extract([], 'other-goal', [otherGoalThread], observed, Date.parse('2026-05-01T10:05:00Z')), [],
    'observed subagents from another Goal thread never leak into sibling Goals');
});

test('Codex native subagent stays live after parent completion, deduplicates exact Core child IDs, and settles by observation', () => {
  const codexGoalId = 'g-codex-native';
  const childId = 'synthetic-codex-child-001';
  const parent: Thread = { id: 'codex-parent', agent: 'codex', agentSessionId: 'synthetic-codex-parent-001',
    status: 'idle', archivedAt: null, doneAt: null, cwd: '/synthetic/workspace', title: 'Synthetic parent',
    loopxInfo: { goalId: codexGoalId, goalTitle: 'Synthetic Goal' } } as Thread;
  const child: Thread = { id: 'codex-child', agent: 'codex', agentSessionId: childId, status: 'idle', archivedAt: null,
    doneAt: null, cwd: '/synthetic/workspace', title: 'Synthetic child', loopxInfo: { goalId: codexGoalId, goalTitle: 'Synthetic Goal' } } as Thread;
  assert.equal(isAsyncSubagentHost('codex'), true);
  assert.equal(isAsyncSubagentHost('codex:synthetic-account'), true);
  assert.equal(isAsyncSubagentHost('agy:synthetic-account'), true);
  assert.equal(isAsyncSubagentHost('pi'), false);
  const events = [
    { ...ev(1, 'tool.start', { id: 'call_spawn_synthetic_001', tool: 'spawn_agent', status: 'in_progress', input: { role: 'Synthetic worker' } }), threadId: parent.id },
    { ...ev(2, 'tool.end', { id: 'call_spawn_synthetic_001', tool: 'spawn_agent', status: 'completed', output: { receiverThreadIds: [childId] } }), threadId: parent.id },
    { ...ev(3, 'tool.start', { id: 'call_wait_synthetic_001', tool: 'wait', status: 'in_progress' }), threadId: parent.id },
    { ...ev(4, 'tool.end', { id: 'call_wait_synthetic_001', tool: 'wait', status: 'completed' }), threadId: parent.id },
    { ...ev(5, 'tool.start', { id: 'call_close_synthetic_001', tool: 'close_agent', status: 'in_progress' }), threadId: parent.id },
    { ...ev(6, 'tool.end', { id: 'call_close_synthetic_001', tool: 'close_agent', status: 'completed' }), threadId: parent.id },
    { ...ev(7, 'turn.done', {}, 'synthetic-codex-turn-001'), threadId: parent.id },
  ];
  const observedSubagents = { byThread: { [parent.id]: [{ callId: 'call_spawn_synthetic_001', conversationId: childId,
    role: 'Synthetic worker', status: 'running' as const, startedAt: at, updatedAt: at }] }, observedThreadIds: [parent.id] };
  const rows = extract(events, codexGoalId, [parent, child], observedSubagents);
  assert.equal(rows.length, 1, 'wait and close calls never create duplicate subagent rows');
  assert.deepEqual([rows[0]!.state, rows[0]!.live, rows[0]!.conversationId, rows[0]!.target],
    ['running', true, childId, { kind: 'thread', threadId: child.id }]);

  const parsed = parseLoopxStatus({ run_history: { goals: [{ id: codexGoalId, host_thread_activity: {
    schema_version: 'loopx_host_thread_activity_v0', observed_at: at, completeness: 'complete',
    threads: [{ agent_id: 'reviewer', host_surface: 'acp', state: 'turn_open' }],
  }, subagent_activity: {
    source: 'run_history', parent_goal_id: codexGoalId, child_count: 2, visible_child_count: 2,
    completed_count: 0, active_count: 2, quota_spend_slots: 0,
    items: [
      { run_id: childId, goal_id: codexGoalId, agent_role: 'Core child', state: 'running' },
      { run_id: 'synthetic-distinct-core-run-001', goal_id: codexGoalId, agent_role: 'Core peer', state: 'running' },
    ],
  } }] } }).goals[0]!;
  const reconciled = derive({ goalId: codexGoalId, goal: parsed, threadEvents: events, localThreads: [parent, child], observedSubagents });
  assert.equal(reconciled.entries.filter(entry => entry.source === 'core_turn').length, 1);
  assert.equal(reconciled.entries.filter(entry => entry.source === 'core_subagent').length, 2);
  assert.equal(reconciled.entries.filter(entry => entry.source === 'host_subagent').length, 0);
  const matchedCore = reconciled.entries.find(entry => entry.source === 'core_subagent' && entry.conversationId === childId)!;
  assert.equal(matchedCore.target.kind, 'thread');
  assert.equal(reconciled.entries.some(entry => entry.source === 'core_subagent' && entry.displayName === 'Core peer'), true);
  assert.deepEqual(extract(events, 'g-sibling', [parent], observedSubagents), [], 'sibling Goals stay isolated');

  for (const status of ['completed', 'failed', 'cancelled'] as const) {
    const terminal = { byThread: { [parent.id]: [{ ...observedSubagents.byThread[parent.id]![0]!, status }] }, observedThreadIds: [parent.id] };
    const summary = derive({ goalId: codexGoalId, threadEvents: events, localThreads: [parent], observedSubagents: terminal });
    assert.equal(summary.activeEntries.length, 0, `${status} clears the active row`);
    assert.equal(summary.entries.find(entry => entry.source === 'host_subagent')?.state, status);
  }
});

test('deduplicate only represented work, keeping the native call distinct and using exact thread targets', () => {
  const local = { id: 'local', agent: 'worker', status: 'running' } as Thread;
  const task = { agent: 'worker', threadId: 'local', status: 'running' } as StewardTaskRecord;
  const params = { goalId, goal: goal(turn('turn_open')), threadEvents: [start], localThreads: [local] };
  const result = derive({ ...params, delegations: [delegation({ decision: 'adopt' })] });
  assert.equal(result.entries.length, 3);
  assert.equal(result.entries.find(e => e.source === 'core_delegation')?.hostSurface, null);
  assert.equal(filterDockDispatchedEntries(result, [task]).entries.length, 2);
  for (const th of [local, { ...local, status: 'idle' as const, waiting: true }]) {
    assert.deepEqual(filterSidebarDispatchedEntries(result, [th]).map(e => e.source).sort(), ['core_delegation', 'host_subagent']);
  }
  const plain = derive(params);
  assert.equal(filterDockDispatchedEntries(plain, [{ ...task, threadId: 'other' }]).activeCount, 2);
  assert.ok(filterSidebarDispatchedEntries(plain, [{ ...local, id: 'other' }]).some(row => row.source === 'core_turn'),
    'a same-agent thread cannot stand in for the targeted thread');
  const filtered = filterDockDispatchedEntries(plain, [task]);
  assert.deepEqual(filtered.entries.map(e => e.source), ['host_subagent']);
  assert.equal(filtered.liveCount, 1);
});

test('the same agent on distinct Core hosts is never collapsed onto one local task', () => {
  const task = { status: 'running', agent: 'worker', threadId: 'work' } as StewardTaskRecord;
  const local = { id: 'work', agent: 'worker', status: 'running' } as Thread;
  const result = derive({ goalId, localThreads: [local], workbenchTasks: [task],
    goal: goal(turn('turn_open'), { ...turn('turn_open'), host: 'desktop', lastEventAt: '2026-06-01T00:00:00Z' }) });
  assert.deepEqual(filterDockDispatchedEntries(result, [task]).entries.map(row => row.hostSurface), ['desktop', 'acp']);
  for (const thread of [local, { ...local, status: 'idle' as const, waiting: true }]) {
    assert.deepEqual(filterSidebarDispatchedEntries(result, [thread]).map(row => [row.hostSurface, row.target.kind]),
      [['desktop', 'overview'], ['acp', 'overview']]);
  }
  const collision = { ...local, agentSessionId: 'session-1', loopxInfo: { goalId: 'elsewhere' } } as Thread;
  const end = ev(2, 'tool.end', { id: 'worker', status: 'completed', output: { conversationId: 'session-1' } });
  assert.deepEqual(extract([start, end], goalId, [collision])[0].target,
    { kind: 'host_subagent', threadId: 'parent', conversationId: 'session-1' },
    'sibling Goal thread is never linked as a local thread target; stays scoped to parent host_subagent');
  assert.equal(extract([start, { ...end, threadId: 'other' }], goalId)[0].state, 'running');
});

test('finishing one host Turn never retargets its still-open sibling to that local conversation', () => {
  const local = { id: 'local-cli', agent: 'codex', agentSessionId: 'cli-session', status: 'running',
    loopx: { goalId, goalAgentId: 'codex', managedAgentId: 'codex', basis: 'core', source: 'codex-cli-tui' } } as Thread;
  const app = { ...turn('turn_open', 'codex'), host: 'codex-app' };
  const cli = { ...app, host: 'codex-cli-tui' };
  const task = { status: 'running', agent: 'codex', threadId: local.id } as StewardTaskRecord;
  const scanned = { ...local, loopx: undefined, loopxInfo: { goalId, goalTitle: 'Goal', basis: 'core' as const, source: cli.host } };
  for (const thread of [local, scanned, { ...local, status: 'idle' as const, waiting: true }, { ...local, status: 'idle' as const }]) {
    for (const cliState of ['turn_open', 'idle', 'archived'] as const) {
      for (const workbenchTasks of [[], [task]]) {
        const summary = derive({ goalId, goal: goal(app, { ...cli, state: cliState }), localThreads: [thread], workbenchTasks });
        const row = summary.entries.find(e => e.hostSurface === app.host)!;
        assert.deepEqual(row.target, { kind: 'overview', goalId }, `CLI ${cliState} cannot own the App observation`);
        assert.ok(filterSidebarDispatchedEntries(summary, [thread]).includes(row));
        assert.ok(filterDockDispatchedEntries(summary, workbenchTasks).entries.includes(row));
      }
    }
  }
  const joined = { ...local, loopx: { ...local.loopx!, basis: 'workbench' as const, source: 'join' } };
  const plain = derive({ goalId, goal: goal(app), localThreads: [joined] });
  assert.deepEqual(plain.entries[0]!.target, { kind: 'thread', threadId: local.id }, 'join is not a contradictory host source');
  assert.deepEqual(derive({ goalId, goal: goal(app), workbenchTasks: [task] }).entries[0]!.target,
    { kind: 'thread', threadId: local.id }, 'a unique task without contradictory local identity remains a fallback');
});

test('a running local conversation represents its matched Goal member, not the executor name', () => {
  const local = { id: 'local-cli', agent: 'codex', agentSessionId: 'cli-session', status: 'running',
    loopx: { goalId, goalAgentId: 'codex', managedAgentId: 'pi', basis: 'core', source: 'codex-cli-tui' } } as Thread;
  const other = { ...local, id: 'other', agent: 'pi', loopx: { ...local.loopx!, managedAgentId: 'independent' } };
  const live = { ...turn('turn_open', 'pi'), host: 'codex-cli-tui' };
  for (const matched of [local, { ...local, status: 'idle' as const, waiting: true }]) {
    for (const threads of [[matched], [matched, other]]) {
      const summary = derive({ goalId, goal: goal(live), localThreads: threads });
      assert.deepEqual(summary.entries.map(row => row.target), [{ kind: 'thread', threadId: local.id }]);
      assert.deepEqual(filterSidebarDispatchedEntries(summary, threads), [], 'no duplicate link back to the represented thread');
      assert.equal(filterSidebarDispatchedEntries(summary, [other]).length, 1, 'a namesake executor alone cannot represent the member');
    }
  }
});

test('a host/member observation with a second same-host session never claims the open Turn', () => {
  const app = { ...turn('turn_open', 'reviewer'), host: 'codex-app' };
  const cli = { ...app, host: 'codex-cli-tui', state: 'idle' as const };
  const local = { id: 'local-app-b', agent: 'codex', agentSessionId: 'session-b', status: 'idle',
    loopx: { goalId, nativeHistory: true, attachedAgentId: 'reviewer', basis: 'core', source: app.host } } as Thread;
  const other = { ...local, id: 'local-cli-c', agentSessionId: 'session-c',
    loopx: { ...local.loopx!, nativeHistory: false, managedAgentId: 'reviewer', source: cli.host } };
  const task = { status: 'running', agent: 'reviewer', threadId: local.id } as StewardTaskRecord;
  for (const otherState of ['idle', 'unknown', 'archived', 'turn_open'] as const) {
    const peers = [app, { ...app, state: otherState }, cli];
    for (const observed of [peers, [...peers].reverse()]) {
      for (const localThreads of [[local, other], []]) {
        const summary = derive({ goalId, goal: goal(...observed), localThreads, workbenchTasks: [task] });
        assert.ok(summary.entries.every(row => row.target.kind === 'overview'), `${otherState} is a distinct session`);
        assert.deepEqual(filterSidebarDispatchedEntries(summary, localThreads), summary.activeEntries);
        assert.deepEqual(filterDockDispatchedEntries(summary, [task]).entries, summary.entries);
      }
    }
  }
  const exact = derive({ goalId, goal: goal(app, cli), localThreads: [local, other], workbenchTasks: [task] });
  assert.deepEqual(exact.entries[0]!.target, { kind: 'thread', threadId: local.id });
  assert.deepEqual(filterSidebarDispatchedEntries(exact, [local, other]), []);
});

test('truncated host observations cannot identify the local session, even with a running task', () => {
  const visible = { ...turn('turn_open', 'reviewer'), host: 'codex-app' };
  const capped = goal(visible, ...Array.from({ length: 31 }, () => turn('idle', 'other-member')));
  capped.hostTurns.complete = false;
  const local = { id: 'omitted-session', agent: 'codex', status: 'running',
    loopx: { goalId, nativeHistory: true, attachedAgentId: 'reviewer', source: visible.host } } as Thread;
  const task = { status: 'running', agent: 'reviewer', threadId: local.id } as StewardTaskRecord;
  for (const localThreads of [[local], []]) {
    const summary = derive({ goalId, goal: capped, localThreads, workbenchTasks: [task] });
    assert.equal(summary.corePartial, true);
    assert.deepEqual(summary.activeEntries.map(row => row.target), [{ kind: 'overview', goalId }]);
    assert.deepEqual(filterSidebarDispatchedEntries(summary, localThreads), summary.activeEntries);
    assert.deepEqual(filterDockDispatchedEntries(summary, [task]).entries, summary.entries);
  }
});

test('a blank Workbench join and a namesake left after a conflicting binding are not host receivers', () => {
  const app = { ...turn('turn_open', 'reviewer'), host: 'codex-app' };
  const local = { id: 'new-join', agent: 'codex', status: 'running', agentSessionId: null,
    loopx: { goalId, goalAgentId: 'codex', managedAgentId: 'reviewer', basis: 'workbench', source: 'join' } } as Thread;
  const cli = { ...local, id: 'local-cli-c', agentSessionId: 'session-c',
    loopx: { ...local.loopx!, basis: 'core' as const, source: 'codex-cli-tui' } };
  const weak = { ...local, id: 'weak', agentSessionId: 'workbench-local' };
  const observed = [app, { ...app, host: cli.loopx.source, state: 'idle' as const },
    { ...app, host: 'workbench', state: 'unknown' as const }];
  const task = { status: 'running', agent: 'reviewer', threadId: local.id } as StewardTaskRecord;
  for (const [locals, views] of [
    [[local], [app]], [[local, cli], observed], [[weak, cli], [app]], [[weak], observed], [[], observed],
  ] as [Thread[], HostTurnThread[]][]) {
    const summary = derive({ goalId, goal: goal(...views), localThreads: locals, workbenchTasks: [task] });
    assert.deepEqual(summary.entries[0]!.target, { kind: 'overview', goalId });
    assert.equal(filterSidebarDispatchedEntries(summary, locals).length, 1);
    assert.equal(filterDockDispatchedEntries(summary, [task]).entries.length, 1);
  }
  // Compatibility is still possible without a conflicting origin or observation.
  const single = derive({ goalId, goal: goal(app), localThreads: [weak] });
  assert.deepEqual(single.entries[0]!.target, { kind: 'thread', threadId: weak.id });
});

test('use the scanned Core member, not its executor, when selecting a host receiver', () => {
  const app = { ...turn('turn_open', 'codex'), host: 'codex-app' };
  const elsewhere = { ...app, host: 'codex-cli-tui', state: 'idle' as const };
  const critic = { ...app, agent: 'critic', state: 'idle' as const };
  const scanned = { id: 'local-critic', agent: 'codex', agentSessionId: 'b', status: 'running',
    loopxInfo: { goalId, goalTitle: 'Goal', basis: 'core', source: app.host, agentId: 'critic' } } as Thread;
  const cli = { ...scanned, id: 'local-cli', loopxInfo: undefined,
    loopx: { goalId, goalAgentId: 'codex', managedAgentId: 'codex', basis: 'core', source: elsewhere.host } } as Thread;
  const project = (candidate: Thread) => derive({ goalId, goal: goal(app, critic, elsewhere), localThreads: [candidate, cli] });
  const wrong = project(scanned);
  assert.deepEqual(wrong.entries[0]!.target, { kind: 'overview', goalId });
  assert.deepEqual(filterSidebarDispatchedEntries(wrong, [scanned, cli]), wrong.activeEntries);
  const exact = { ...scanned, id: 'local-app', agent: 'adapter',
    loopxInfo: { ...scanned.loopxInfo!, agentId: 'codex' } };
  const persistent = { ...scanned, id: 'registered', loopx: { ...cli.loopx!, source: app.host } };
  for (const known of [exact, persistent]) {
    const hit = project(known);
    assert.deepEqual(hit.entries[0]!.target, { kind: 'thread', threadId: known.id });
    assert.deepEqual(filterSidebarDispatchedEntries(hit, [known]), []);
  }
});

test('a normalized legacy Workbench join without a receiver is not a host session', () => {
  const local = { id: 'empty', agent: 'reviewer', agentSessionId: null, status: 'idle',
    loopx: { goalId, managedAgentId: 'reviewer' },
    loopxInfo: { goalId, goalTitle: 'Goal', basis: 'workbench', source: 'join' } } as Thread;
  const current = derive({ goalId, goal: goal(turn('turn_open', 'reviewer')), localThreads: [local] });
  assert.deepEqual(current.entries[0]!.target, { kind: 'overview', goalId });
});

test('partial state knowledge does not hide an independently identified session in a complete inventory', () => {
  const local = { id: 'local-app-a', agent: 'adapter', agentSessionId: 'a', status: 'running',
    loopx: { goalId, nativeHistory: true, attachedAgentId: 'reviewer', source: 'codex-app' } } as Thread;
  const rows = [{ agent_id: 'reviewer', host_surface: 'codex-app', state: 'turn_open' },
    { agent_id: 'other', host_surface: 'workbench', state: 'unknown', reason: 'unsupported_host' }];
  const project = (threads: unknown[], completeness = 'complete') => derive({ goalId, localThreads: [local],
    goal: parseLoopxStatus({ run_history: { goals: [{ id: goalId, host_thread_activity: {
      schema_version: 'loopx_host_thread_activity_v0', observed_at: at, completeness, threads,
    } }] } }).goals[0] });
  const current = project(rows);
  assert.equal(current.corePartial, true, 'unknown state still marks activity as partial');
  assert.deepEqual(current.entries[0]!.target, { kind: 'thread', threadId: local.id });
  assert.deepEqual(filterSidebarDispatchedEntries(current, [local]), []);
  for (const incomplete of [project(rows, 'incomplete'), project([...rows, { state: 'idle' }])]) {
    assert.deepEqual(incomplete.entries[0]!.target, { kind: 'overview', goalId });
  }
});

test('one attached native role can be live while its local shell is idle; preserve distinct hosts and handoffs', () => {
  const source = { id: 'review', status: 'idle', agent: 'adapter',
    loopx: { goalId, nativeHistory: true, source: 'acp', attachedAgentId: 'reviewer' } } as Thread;
  const live = turn('turn_open', 'reviewer');
  const project = (threads: Thread[], ...turns: HostTurnThread[]) => {
    const summary = derive({ goalId, localThreads: threads, goal: goal(...turns) });
    return filterSidebarDispatchedEntries(summary, threads);
  };
  assert.deepEqual(project([source], live), []);
  const running = { ...source, status: 'running' as const, agent: 'reviewer' };
  assert.deepEqual(project([running], live), []);
  assert.deepEqual(project([running], { ...live, host: 'other' }).map(row => [row.hostSurface, row.target.kind]),
    [['other', 'overview']], 'a running namesake on another host is not a match');
  assert.equal(project([source], { ...live, host: 'other' }).length, 1);
  assert.equal(project([source], live, { ...live, host: 'other' }).length, 2);
  assert.equal(project([source, { ...source, id: 'other' }], live).length, 1);
  assert.equal(project([{ ...source, loopx: { ...source.loopx!, attachedAgentId: null } }], live).length, 1);
  const transferred = { ...source, loopx: { ...source.loopx, handoff: { phase: 'completed' } } } as Thread;
  assert.equal(project([transferred], live).length, 1);
});

test('Core task channels become exact live, follow-up, completed and failed entries without inventing liveness', () => {
  const tasks = [
    { id: 'todo-run', title: 'Run the independent repair', owner: 'worker-a', state: 'open', evidence: null, note: null, updatedAt: at },
    { id: 'todo-wait', title: 'Review the returned patch', owner: 'worker-b', state: 'open', evidence: null, note: null, updatedAt: at },
    { id: 'todo-done', title: 'Finish the release note', owner: 'worker-a', state: 'done', evidence: 'Release note verified', note: null, completedAt: at, updatedAt: at },
  ] as any;
  const sessions = [
    { sessionId: 's-run', todoId: 'todo-run', goalId, agentId: 'worker-a', status: 'ready', activeTurnId: 'turn-run', updatedAt: at, channelId: 'task.todo-run' },
    { sessionId: 's-wait', todoId: 'todo-wait', goalId, agentId: 'worker-b', status: 'ready', activeTurnId: null, updatedAt: at, channelId: 'task.todo-wait' },
    { sessionId: 's-done', todoId: 'todo-done', goalId, agentId: 'worker-a', status: 'ready', activeTurnId: null, updatedAt: at, channelId: 'task.todo-done' },
  ];
  const taskDispatches = buildCoreTaskDispatches(tasks, sessions);
  const summary = derive({ goalId, taskDispatches });
  const rows = summary.entries.filter(entry => entry.source === 'core_task');
  assert.deepEqual(rows.map(row => [row.target.kind, row.state, row.live, row.active]), [
    ['task', 'running', true, true],
    ['task', 'delivered', false, true],
    ['task', 'completed', false, false],
  ]);
  assert.deepEqual(rows.map(row => row.target), [
    { kind: 'task', goalId, todoId: 'todo-run', sessionId: 's-run' },
    { kind: 'task', goalId, todoId: 'todo-wait', sessionId: 's-wait' },
    { kind: 'task', goalId, todoId: 'todo-done', sessionId: 's-done' },
  ]);
  assert.equal(rows.find(row => row.target.kind === 'task' && row.target.todoId === 'todo-done')?.summary, 'Release note verified');
});

test('a task session missing its Todo is unknown rather than an open follow-up; stale turns lose live liveness', () => {
  const missing = { sessionId: 's-hidden-done', todoId: 'todo-hidden-done', goalId, agentId: 'worker-a',
    status: 'ready', activeTurnId: null, updatedAt: at, channelId: 'task.todo-hidden-done' };
  const staleRunning = { sessionId: 's-stale', todoId: 'todo-stale', goalId, agentId: 'worker-a',
    status: 'ready', activeTurnId: 'turn-old', updatedAt: at, channelId: 'task.todo-stale', stale: true };
  const tasks = [{ id: 'todo-stale', title: 'Keep the last turn only as an observation', owner: 'worker-a', state: 'open' }] as any;
  const dispatches = buildCoreTaskDispatches(tasks, [missing, staleRunning]);
  assert.deepEqual(dispatches.map(row => [row.todoId, row.state, row.todoState, row.stale]), [
    ['todo-hidden-done', 'unknown', null, false],
    ['todo-stale', 'running', 'open', true],
  ]);
  const rows = derive({ goalId, taskDispatches: dispatches }).entries;
  const unknown = rows.find(row => row.target.kind === 'task' && row.target.todoId === 'todo-hidden-done')!;
  const stale = rows.find(row => row.target.kind === 'task' && row.target.todoId === 'todo-stale')!;
  assert.equal(unknown.state, 'unknown');
  assert.equal(unknown.active, false);
  assert.equal(stale.live, false, 'an old activeTurnId must not keep animating after failed reads');
  assert.equal(stale.stale, true);
});
