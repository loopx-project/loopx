import { test } from 'node:test';
import assert from 'node:assert/strict';
import type { Thread } from '../src/api';
import { goalConversation, goalConversations, goalDestination, goalOverviewHash, goalOverviewRequest, hasGoalConversations, goalsBoardTarget, legacyGoalRoute, resolveGoalDetailsExpanded, type GoalDetailsExpandedState, type GoalDetailFocusState } from '../src/loopx/goal-navigation';
import { extensionStorage } from '../src/extensions/host';
import { parseFilters } from '@calli/ext-board/filters';

test('legacy Goal list, details and all four old tabs resolve without decoding errors', () => {
  assert.deepEqual(legacyGoalRoute('#/goals'), { goalId: null });
  assert.deepEqual(legacyGoalRoute('#/goals/'), { goalId: null });
  const sections: Record<string, string | null> = { '': null, '/overview': 'overview', '/tasks': 'tasks', '/chat': null, '/files': 'files' };
  for (const [tab, section] of Object.entries(sections)) assert.deepEqual(legacyGoalRoute(`#/goals/goal%20one${tab}`), { goalId: 'goal one', section }, `the old ${tab || 'overview'} tab`);
  assert.deepEqual(legacyGoalRoute('#/goals/%bad'), { goalId: null });
  assert.equal(legacyGoalRoute('#/board'), null);
});

test('the Goal conversation shortcut opens the board with the persistent long-horizon filter and clears stale narrowing', () => {
  const values = new Map<string, string>([['calli.ext.board.filters.v1', '{"v":3,"project":["/old"]}']]);
  const storage = extensionStorage('board', { getItem: key => values.get(key) ?? null, setItem: (key, value) => { values.set(key, value); }, removeItem: key => { values.delete(key); } });
  assert.equal(goalsBoardTarget(storage), '#/board');
  assert.deepEqual(parseFilters(values.get('calli.ext.board.filters.v1')!), { goalOnly: true, tags: [], project: [], agent: [], scheduled: [], machine: [] });
  assert.equal(goalsBoardTarget(extensionStorage('board', null)), '#/board', 'blocked device storage never breaks navigation');
});

test('Goal navigation reuses a live conversation and never chooses deleted or archived bindings', () => {
  const bound = (id: string, patch: Partial<Thread> = {}) => ({ id, loopxInfo: { goalId: 'g', goalTitle: 'Proposal' }, ...patch } as Thread);
  const live = bound('live');
  const handedOff = bound('source', { loopx: { goalId: 'g', handoff: { phase: 'completed' } } as Thread['loopx'] });
  assert.equal(goalConversation('g', [handedOff, live]), live);
  assert.equal(goalConversation('g', [handedOff]), null);
  assert.equal(goalConversation('g', [bound('gone', { loopxInfo: { goalId: 'g', goalTitle: 'Proposal', missing: true } as Thread['loopxInfo'] }), bound('archived', { archivedAt: 'date' }), live]), live);
  assert.equal(goalConversation('missing', [live]), null);
  const sibling = bound('sibling');
  assert.equal(goalConversation('g', [sibling, live], 'live'), live);
  assert.equal(goalConversation('g', [sibling], 'live'), null);
  assert.equal(goalConversation('g', [sibling, bound('live', { archivedAt: 'date' })], 'live'), null);
  assert.equal(goalConversation('g', [sibling, bound('live', { loopxInfo: {goalId: 'other'} as Thread['loopxInfo'] })], 'live'), null);
});

test('eligible Goal chats are newest first, with stable ties and explicit thread selection', () => {
  const old = { id: 'old', loopxInfo: { goalId: 'g' }, updatedAt: '2026-01-01T10:00:00+08:00' } as Thread;
  const recent = { id: 'recent', loopx: { goalId: 'g' }, createdAt: '2026-01-01T03:00:00Z' } as Thread;
  const tie = { ...old, id: 'tie', updatedAt: '2026-01-01T03:00:00Z' };
  const threads = [old, recent, tie,
    { ...recent, id: 'archived', archivedAt: 'yesterday' },
    { ...old, id: 'missing', loopxInfo: { ...old.loopxInfo!, missing: true } },
    { ...recent, id: 'handoff', loopx: { goalId: 'g', handoff: { phase: 'completed' } } } as Thread,
    { ...old, id: 'other', loopx: { goalId: 'other' } } as Thread,
  ];
  assert.deepEqual(goalConversations('g', threads), [recent, tie, old]);
  assert.equal(goalConversation('g', threads), recent);
  assert.equal(goalConversation('g', threads, 'old'), old);
  assert.equal(goalConversation('g', threads, 'archived'), null);
  assert.equal(threads[0], old);
  const invalid = [{ ...old, updatedAt: 'a' }, { ...tie, updatedAt: 'b' }];
  assert.equal(goalConversation('g', invalid), invalid[1]);
});

test('bookmarks select a bound conversation, an unbound Core Goal reader, or the full inventory', () => {
  const bound = { id: 'bound', loopxInfo: { goalId: 'bound-goal', goalTitle: 'Bound Goal' } } as Thread;
  assert.deepEqual(goalDestination('bound-goal', [bound]), { view: 'thread', threadId: 'bound', goalId: 'bound-goal' });
  assert.deepEqual(goalDestination('core-only', [bound]), { view: 'steward', threadId: null, goalId: 'core-only' });
  assert.deepEqual(goalDestination(null, [bound]), { view: 'steward', threadId: null, goalId: null });
  const hash = goalOverviewHash('core goal/8');
  assert.equal(hash, '#/steward?goal=core%20goal%2F8');
  assert.deepEqual(goalOverviewRequest(hash), { goalId: 'core goal/8', section: null });
  assert.deepEqual(goalOverviewRequest('#/goals/core%20goal%2F8/tasks'), { goalId: 'core goal/8', section: 'tasks' });
  // An old files link keeps its section on the new address, and a reload reads it back.
  const files = goalOverviewRequest('#/goals/core%20goal%2F8/files')!;
  const moved = goalOverviewHash(files.goalId, files.section);
  assert.equal(moved, '#/steward?goal=core%20goal%2F8&section=files');
  assert.deepEqual(goalOverviewRequest(moved), { goalId: 'core goal/8', section: 'files' });
  assert.deepEqual(goalOverviewRequest('#/goals/core%20goal%2F8/research'), { goalId: 'core goal/8', section: 'research' });
  assert.deepEqual(goalOverviewRequest(goalOverviewHash('core goal/8', 'research')), { goalId: 'core goal/8', section: 'research' });
  assert.deepEqual(goalOverviewRequest('#/steward?goal=g&section=nonsense'), { goalId: 'g', section: null });
  assert.deepEqual(goalOverviewRequest('#/goals'), { goalId: null });
  assert.equal(goalOverviewHash(null), '#/steward?goals');
  assert.deepEqual(goalOverviewRequest(goalOverviewHash(null)), { goalId: null });
  assert.equal(goalOverviewRequest('#/steward'), null, 'ordinary steward entry preserves its original behavior');
  assert.equal(goalOverviewRequest('#/board'), null);

  // Report center deep links preserve both section=reports and report=<todoId>.
  const reportHash = goalOverviewHash('core goal/8', 'reports', 'todo_rep 1');
  assert.equal(reportHash, '#/steward?goal=core%20goal%2F8&section=reports&report=todo_rep%201');
  assert.deepEqual(goalOverviewRequest(reportHash), {
    goalId: 'core goal/8',
    section: 'reports',
    reportId: 'todo_rep 1',
  });
  assert.deepEqual(goalOverviewRequest('#/steward?goal=g&report=todo_r2'), {
    goalId: 'g',
    section: 'reports',
    reportId: 'todo_r2',
  });
});

test('the board shortcut exists only when a Core Goal has a card in the shared projection', () => {
  const goals = [{ goalId: 'core-only' }, { goalId: 'bound-goal' }];
  const bound = { id: 'bound', agent: 'agent', cwd: '/workspace', title: 'Conversation', archivedAt: null, loopxInfo: { goalId: 'bound-goal', goalTitle: 'Bound Goal' } } as Thread;
  const plain = { ...bound, id: 'plain', loopxInfo: null };
  assert.equal(hasGoalConversations(goals, [plain]), false);
  assert.equal(hasGoalConversations(goals, [plain, bound]), true);
  assert.equal(hasGoalConversations(goals, [{ ...bound, archivedAt: 'archived' }]), false);
  assert.equal(hasGoalConversations(goals, [{ ...bound, loopxInfo: { ...bound.loopxInfo!, missing: true } }]), false);
  assert.equal(hasGoalConversations([{ goalId: 'core-only' }], [bound]), false);
  const member = { ...bound, coordination: { rootId: 'plain', children: 0, paused: false } } as Thread;
  assert.equal(hasGoalConversations(goals, [plain, member]), false, 'a hidden team member is not a board card');
});

test('explicit Goal navigation overrides a prior remembered collapse once while preserving subsequent manual collapse', () => {
  // 1. Preview mounts collapsed and remembers { expanded: false, focusSeq: 0 }.
  let remembered: GoalDetailsExpandedState | null = { threadId: 't1', expanded: false, focusSeq: 0 };
  let focus: GoalDetailFocusState | null = null;
  assert.equal(
    resolveGoalDetailsExpanded({ threadId: 't1', goalId: 'g', remembered, focus }),
    false,
  );

  // 2. Navigating to #/steward?goal=g&section=files increments focus seq -> overrides remembered false once.
  const req = goalOverviewRequest('#/steward?goal=g&section=files')!;
  const dest = goalDestination(req.goalId, [{ id: 't1', loopxInfo: { goalId: 'g', goalTitle: 'G' } } as Thread]);
  focus = { threadId: dest.threadId, goalId: req.goalId, section: req.section, seq: 1 };
  assert.equal(
    resolveGoalDetailsExpanded({ threadId: 't1', goalId: 'g', remembered, focus }),
    true,
  );

  // 3. Subsequent manual collapse records focusSeq >= 1 -> stays collapsed.
  remembered = { threadId: 't1', expanded: false, focusSeq: 1 };
  assert.equal(
    resolveGoalDetailsExpanded({ threadId: 't1', goalId: 'g', remembered, focus }),
    false,
  );

  // 4. Another explicit Goal link bumps focus seq to 2 -> expands again.
  focus = { threadId: 't1', goalId: 'g', section: 'files', seq: 2 };
  assert.equal(
    resolveGoalDetailsExpanded({ threadId: 't1', goalId: 'g', remembered, focus }),
    true,
  );
});

test('resolveGoalDetailsSection scopes focused section strictly to matching host, thread, and Goal', async () => {
  const { resolveGoalDetailsSection } = await import('../src/loopx/goal-navigation.js');
  const focus: GoalDetailFocusState = { threadId: 'tA', goalId: 'gA', section: 'files', seq: 1 };
  assert.equal(resolveGoalDetailsSection({ threadId: 'tA', goalId: 'gA', focus }), 'files');
  assert.equal(resolveGoalDetailsSection({ threadId: 'tB', goalId: 'gB', focus }), null);
  assert.equal(resolveGoalDetailsSection({ threadId: 'tB', goalId: 'gA', focus }), null);
  assert.equal(resolveGoalDetailsSection({ threadId: 'tA', goalId: 'gB', focus }), null);
  assert.equal(resolveGoalDetailsSection({ threadId: 'tA', goalId: 'gA', focus, focusMatchesHost: false }), null);
});

test('a waiting historical thread cannot act for a replacement Goal while its link is missing or unverified', async () => {
  const { directoryNeedsYouIds } = await import('../src/loopx/goals-page');
  const { isWritableCadenceThread } = await import('../src/loopx/automation-cadence');
  const { extractHostSubagentsFromEvents } = await import('../src/loopx/goal-dispatch-activity');
  const { threadSummary } = await import('../src/extensions/project');
  const { parseLoopxStatus } = await import('../src/loopx/status');
  const { goals } = parseLoopxStatus({ run_history: { goals: [{ id: 'river', display_name: 'New river', status: 'active' }] } });
  const saved = {
    id: 'history', waiting: true, title: 'Saved conversation', cwd: 'example', agent: 'codex',
    loopx: { goalId: 'river', goalTitle: 'Old river', goalInstanceId: 'first', permission: 'workspace_auto' },
    loopxInfo: { goalId: 'river', goalTitle: 'Old river', basis: 'workbench', source: 'binding' },
  } as Thread;
  const live = { ...saved, id: 'live', waiting: false, loopx: { ...saved.loopx!, goalInstanceId: 'second' } };
  const observed = { byThread: { history: [{ callId: 'worker', status: 'running' as const }] }, observedThreadIds: ['history'] };
  const project = (thread: Thread, threads = [thread, live]) => [
    goalConversation('river', threads)?.id,
    directoryNeedsYouIds(goals, [], threads).has('river'),
    isWritableCadenceThread(thread, 'river'),
    threadSummary(thread, null, goals).goal?.title,
    extractHostSubagentsFromEvents([], 'river', threads, observed).length,
  ];
  const isolated = [
    { ...saved, loopxInfo: { ...saved.loopxInfo!, missing: true } },
    { ...saved, loopx: { ...saved.loopx!, goalMissing: true } },
    { ...saved, loopxInfo: { ...saved.loopxInfo!, instanceUnverified: true } },
  ];
  assert.deepEqual(isolated.map(row => project(row)), isolated.map(() => ['live', false, false, undefined, 0]));
  // The original instance can return with a new display name. Its own waiting and running signals must recover.
  assert.deepEqual(project(saved, [saved]), ['history', true, true, 'New river', 1]);
});
