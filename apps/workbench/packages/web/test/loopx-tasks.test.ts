import assert from 'node:assert/strict';
import test from 'node:test';
import {
  applyGoalTodo,
  applyTodoMutation,
  buildFallbackWorkMap,
  buildTodoMutationPayload,
  DEFAULT_BROWSE,
  dryRunGoalTodo,
  fetchCompletedGoalTodos,
  fetchGoalTodoDetail,
  laneTasks,
  owners,
  parseDeliveryWorkMap,
  parseGoalTasks,
  previewTodoMutation,
} from '../src/loopx/tasks.js';

const todo = (id: string, over: Record<string, unknown> = {}) => ({ todo_id: id, text: `[P2] task ${id}`, title: `task ${id}`, status: 'open', done: false, priority: 'P2', claimed_by: 'codex', task_class: 'advancement_task', archive_state: 'active', updated_at: '2026-11-16T01:00:00Z', ...over });
const payload = (agent: unknown[], user: unknown[], counts: { agent?: Record<string, number>; user?: Record<string, number> } = {}) => ({
  goal_filter: 'g', served_at: '2026-11-16T02:00:00Z',
  attention_queue: { items: [{ goal_id: 'g', status: 'ok',
    agent_todos: { items: agent, total_count: agent.length, open_count: agent.filter((t: any) => !t.done).length, done_count: agent.filter((t: any) => t.done).length, ...counts.agent },
    user_todos: { items: user, total_count: user.length, open_count: user.length, done_count: 0, ...counts.user } }] },
});

test('rows parse with their state, priority, owner and dependencies; a foreign or missing scope is refused', () => {
  const g = parseGoalTasks(payload([
    todo('a', { successor_todo_ids: ['b'], unblocks_todo_id: 'c' }),
    todo('b', { status: 'blocked', blocked_reason: 'waiting for CI', depends_on: ['a'], blocked_by: ['a'] }),
    todo('c', { done: true, status: 'done', resume_when: 'todo_done:a' }),
    todo('d', { claimed_by: null, priority: null, text: '[P0] urgent', title: undefined }),
  ], []), 'g');
  assert.deepEqual(g.agent.tasks.map(t => [t.id, t.state, t.priority, t.owner]), [['a', 'open', 'P2', 'codex'], ['b', 'blocked', 'P2', 'codex'], ['c', 'done', 'P2', 'codex'], ['d', 'open', 'P0', null]]);
  assert.equal(g.agent.tasks[1].blockedReason, 'waiting for CI');
  assert.equal(g.agent.tasks[3].title, 'urgent');
  assert.deepEqual(g.agent.tasks[0].blocks, ['b', 'c']);
  assert.deepEqual(g.agent.tasks[1].dependsOn, ['a']);
  assert.deepEqual(g.agent.tasks[1].blockedBy, ['a']);
  assert.deepEqual(g.agent.tasks[2].dependsOn, ['a']);
  assert.throws(() => parseGoalTasks(payload([], []), 'other'));
  assert.throws(() => parseGoalTasks({ goal_filter: 'g', attention_queue: { items: [] } }, 'g'));
});

test('the rows the core counted but did not list are counted, open and done apart', () => {
  const g = parseGoalTasks(payload([todo('a'), todo('c', { done: true, status: 'done' })], [], { agent: { total_count: 20, open_count: 14, done_count: 6 } }), 'g');
  assert.equal(g.agent.hiddenOpen, 13);
  assert.equal(g.agent.hiddenDone, 5);
  const whole = parseGoalTasks(payload([todo('a')], []), 'g');
  assert.deepEqual([whole.agent.hiddenOpen, whole.agent.hiddenDone], [0, 0]);
});

test('lanes: your open tasks, agent work most urgent first, done newest first; monitors and archived rows are not work', () => {
  const g = parseGoalTasks(payload([
    todo('low', { priority: 'P3' }), todo('high', { priority: 'P0' }), todo('mon', { task_class: 'continuous_monitor' }), todo('old', { archive_state: 'archived' }),
    todo('done1', { done: true, status: 'done', updated_at: '2026-11-16T01:00:00Z' }), todo('done2', { done: true, status: 'done', updated_at: '2026-11-16T01:30:00Z' }),
  ], [todo('mine', { claimed_by: null, task_class: 'user_action' })]), 'g');
  const lanes = laneTasks(g, DEFAULT_BROWSE);
  assert.deepEqual(lanes.needsYou.map(t => t.id), ['mine']);
  assert.deepEqual(lanes.todo.map(t => t.id), ['high', 'low']);
  assert.deepEqual(lanes.done.map(t => t.id), ['done2', 'done1']);
});

test('filters by state, owner and search narrow the lanes', () => {
  const g = parseGoalTasks(payload([
    todo('a', { claimed_by: 'codex' }), todo('b', { claimed_by: 'claude-code', title: 'write docs' }), todo('c', { status: 'blocked' }), todo('d', { status: 'deferred', claimed_by: null }),
  ], []), 'g');
  const ids = (b: Partial<typeof DEFAULT_BROWSE>) => laneTasks(g, { ...DEFAULT_BROWSE, ...b }).todo.map(t => t.id).sort();
  assert.deepEqual(ids({ filter: 'open' }), ['a', 'b']);
  assert.deepEqual(ids({ filter: 'blocked' }), ['c', 'd']);
  assert.deepEqual(ids({ owner: 'claude-code' }), ['b']);
  assert.deepEqual(ids({ owner: '' }), ['d']);
  assert.deepEqual(ids({ query: 'DOCS' }), ['b']);
  assert.deepEqual(ids({ filter: 'done' }), []);
  assert.deepEqual(owners(g), { ids: ['claude-code', 'codex'], unassigned: true });
});

test('dryRunGoalTodo, applyGoalTodo, detail, completed history and mutations call real Core contracts', async () => {
  const saved = globalThis.fetch;
  const calls: { url: string; method: string; body: unknown }[] = [];
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : null;
    calls.push({ url, method, body });
    if (url.endsWith('/api/loopx/api/chat/todo/dry-run')) {
      return Response.json({
        ok: true, dry_run: true, applied: false, added: true, already_exists: false, preview_id: 'pv-1',
        todo: { goal_id: 'g', todo_id: 't-new', text: 'Ship UI', status: 'open', role: 'agent', priority: 'P1', claimed_by: 'codex', resume_when: 'todo_done:a' },
      });
    }
    if (url.endsWith('/api/loopx/api/chat/todo/apply')) {
      return Response.json({
        ok: true, dry_run: false, applied: true, added: true, already_exists: false, preview_id: 'pv-1',
        todo: { goal_id: 'g', todo_id: 't-new', text: 'Ship UI', status: 'open', role: 'agent', priority: 'P1', claimed_by: 'codex', resume_when: 'todo_done:a' },
        receipt: { outcome: 'todo_added' },
      });
    }
    if (url.includes('/api/loopx/api/chat/todo/detail')) {
      return Response.json({
        ok: true, goal_id: 'g', todo_id: 't-new', role: 'agent', text: '[P1] Ship UI', status: 'blocked',
        archive_state: 'active', priority: 'P1', claimed_by: 'codex', blocked_reason: 'Need API',
        resume_when: 'todo_done:a', successor_todo_ids: ['t-next'], evidence: 'Unit tests passed',
        completion_validation_required: true, completion_validation_revision: 'rev-2',
      });
    }
    if (url.includes('/api/loopx/api/chat/completed-todos')) {
      return Response.json({
        ok: true, total: 2, next_cursor: 'tok:1',
        items: [{ todo_id: 'done-1', text: 'Old task', status: 'done', done: true, claimed_by: 'codex', completed_at: '2026-11-16T03:00:00Z' }],
      });
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      return Response.json({
        proposal: { proposal_id: 'prop-1', action_kind: 'todo.update', summary: 'Update task', status: 'previewed', validation_evidence: ['checked'] },
      }, { status: 201 });
    }
    if (url.endsWith('/api/loopx/api/actions/prop-1/apply')) {
      return Response.json({
        proposal: { proposal_id: 'prop-1', action_kind: 'todo.update', summary: 'Update task', status: 'applied' },
      });
    }
    throw new Error(`Unexpected request: ${url}`);
  };
  try {
    const preview = await dryRunGoalTodo('tok', { goalId: 'g', text: 'Ship UI', role: 'agent', priority: 'P1', claimedBy: 'codex', resumeWhen: 'todo_done:a' });
    assert.equal(preview.previewId, 'pv-1');
    assert.equal(preview.todo?.todoId, 't-new');

    const applied = await applyGoalTodo('tok', { goalId: 'g', text: 'Ship UI', role: 'agent', priority: 'P1', claimedBy: 'codex', resumeWhen: 'todo_done:a', previewId: 'pv-1' });
    assert.equal(applied.applied, true);
    assert.equal((calls[1].body as Record<string, unknown>).preview_id, 'pv-1');

    const detail = await fetchGoalTodoDetail('tok', 'g', 't-new', { role: 'agent' });
    assert.equal(detail.blockedReason, 'Need API');
    assert.deepEqual(detail.dependsOn, ['a']);
    assert.deepEqual(detail.blocks, ['t-next']);
    assert.equal(detail.evidence, 'Unit tests passed');
    assert.equal(detail.completionValidationRevision, 'rev-2');

    const page = await fetchCompletedGoalTodos('tok', 'g', { query: 'Old', agentId: 'codex' });
    assert.equal(page.total, 2);
    assert.equal(page.nextCursor, 'tok:1');
    assert.equal(page.items[0].id, 'done-1');

    const proposal = await previewTodoMutation('tok', { goalId: 'g', todoId: 't-new', role: 'agent', kind: 'archive', summary: 'Archive t-new' });
    assert.equal(proposal.proposalId, 'prop-1');
    const done = await applyTodoMutation('tok', proposal.proposalId);
    assert.equal(done.status, 'applied');

    assert.deepEqual(
      buildTodoMutationPayload({ goalId: 'g', todoId: 'u-1', role: 'user', kind: 'complete', summary: 'Approve u-1' }),
      { action_kind: 'gate.resolve', normalized_parameters: { goal_id: 'g', todo_id: 'u-1', decision: 'approve' } },
    );
  } finally {
    globalThis.fetch = saved;
  }
});

test('fallback work map computes topological depths and edges, and Core goal_map parses cleanly', () => {
  const g = parseGoalTasks(payload([
    todo('t1', { status: 'done', done: true }),
    todo('t2', { status: 'open', resume_when: 'todo_done:t1' }),
    todo('t3', { status: 'blocked', blocked_by: ['t2'] }),
  ], [todo('u1', { unblocks_todo_id: 't3', claimed_by: null })]), 'g');
  const fallback = buildFallbackWorkMap(g);
  const depthById = new Map(fallback.nodes.map(n => [n.todoId, n.depth]));
  assert.equal(depthById.get('t1'), 0);
  assert.equal(depthById.get('t2'), 1);
  assert.equal(depthById.get('t3'), 2);
  assert.ok(fallback.edges.length >= 3);

  const parsed = parseDeliveryWorkMap({
    ok: true, goal_id: 'g', observed_at: '2026-11-16T02:00:00Z',
    goal_map: {
      schema_version: 'goal_task_map_v0', mode: 'read_only', goal_id: 'g',
      limits: { node_limit: 50, emitted_node_count: 2, omitted_node_count: 0, source_truncated: false, missing_endpoint_count: 0, cycle_edge_count: 0, topology_complete: true },
      nodes: [
        { node_id: 'n1', kind: 'deliverable', title: 'Step 1', state: 'done', depth: 0, refs: { todo_ids: ['t1'] }, owner_agent: 'codex' },
        { node_id: 'n2', kind: 'deliverable', title: 'Step 2', state: 'open', depth: 1, refs: { todo_ids: ['t2'] }, owner_agent: 'codex' },
      ],
      edges: [
        { edge_id: 'e1', from_node_id: 'n2', to_node_id: 'n1', relation: 'depends_on', enforcement: 'typed_condition', reason: 'todo_done:t1' },
      ],
    },
  }, 'g');
  assert.ok(parsed);
  assert.equal(parsed.source, 'core');
  assert.equal(parsed.complete, true);
  assert.equal(parsed.nodes.length, 2);
  assert.equal(parsed.edges[0].fromNodeId, 'n2');
});
