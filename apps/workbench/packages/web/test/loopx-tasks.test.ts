import assert from 'node:assert/strict';
import test from 'node:test';
import {
  editableTaskText,
  applyGoalTodo,
  applyTodoMutation,
  buildFallbackWorkMap,
  buildTodoMutationPayload,
  classifyTodoDispatchError,
  classifyTodoScopeError,
  DEFAULT_BROWSE,
  defaultTodoActorAgent,
  dispatchGoalTodoOneClick,
  dryRunGoalTodo,
  fetchCompletedGoalTodos,
  fetchGoalTodoDetail,
  fetchGoalTaskSessions,
  isUserGateTask,
  knownAgents,
  laneTasks,
  owners,
  parseDeliveryWorkMap,
  parseGoalTasks,
  parseGoalTodoDetail,
  previewTodoMutation,
  TodoApiError,
} from '../src/loopx/tasks.js';
import { setLoopxHostId } from '../src/loopx/host-url.js';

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

    // user_gate -> gate.resolve with agent_id and decision approve/reject/cancel
    assert.deepEqual(
      buildTodoMutationPayload({ goalId: 'g', todoId: 'u-gate', role: 'user', taskClass: 'user_gate', kind: 'resolve', decision: 'approve', agentId: 'codex', summary: 'Approve gate' }),
      { action_kind: 'gate.resolve', normalized_parameters: { goal_id: 'g', todo_id: 'u-gate', decision: 'approve', agent_id: 'codex' } },
    );
    assert.deepEqual(
      buildTodoMutationPayload({ goalId: 'g', todoId: 'u-gate', role: 'user', taskClass: 'user_gate', kind: 'resolve', decision: 'reject', agentId: 'codex', note: 'Needs tests', summary: 'Reject gate' }),
      { action_kind: 'gate.resolve', normalized_parameters: { goal_id: 'g', todo_id: 'u-gate', decision: 'reject', agent_id: 'codex', note: 'Needs tests' } },
    );
    // user_action -> todo.update complete / defer (with resume_when) + agent_id; cancel -> gate.resolve(cancel)
    assert.deepEqual(
      buildTodoMutationPayload({ goalId: 'g', todoId: 'u-act', role: 'user', taskClass: 'user_action', kind: 'complete', agentId: 'codex', summary: 'Done' }),
      { action_kind: 'todo.update', normalized_parameters: { goal_id: 'g', todo_id: 'u-act', operation: 'complete', agent_id: 'codex' } },
    );
    assert.deepEqual(
      buildTodoMutationPayload({ goalId: 'g', todoId: 'u-act', role: 'user', taskClass: 'user_action', kind: 'defer', agentId: 'codex', resumeWhen: 'resume_at:2027-01-01T09:00:00+00:00', summary: 'Defer' }),
      { action_kind: 'todo.update', normalized_parameters: { goal_id: 'g', todo_id: 'u-act', operation: 'defer', agent_id: 'codex', resume_when: 'resume_at:2027-01-01T09:00:00+00:00' } },
    );
    assert.deepEqual(
      buildTodoMutationPayload({ goalId: 'g', todoId: 'u-act', role: 'user', taskClass: 'user_action', kind: 'resolve', decision: 'cancel', agentId: 'codex', summary: 'Cancel' }),
      { action_kind: 'gate.resolve', normalized_parameters: { goal_id: 'g', todo_id: 'u-act', decision: 'cancel', agent_id: 'codex' } },
    );
    // continuous_monitor run_now -> monitor.update(operation='run_now')
    assert.deepEqual(
      buildTodoMutationPayload({ goalId: 'g', todoId: 'm-1', role: 'agent', taskClass: 'continuous_monitor', kind: 'run_now', agentId: 'steward', summary: 'Run monitor m-1 now' }),
      { action_kind: 'monitor.update', normalized_parameters: { goal_id: 'g', todo_id: 'm-1', operation: 'run_now', agent_id: 'steward' } },
    );
    assert.equal(isUserGateTask('user_gate'), true);
    assert.equal(isUserGateTask('user_action'), false);
    assert.equal(defaultTodoActorAgent({ role: 'user', taskClass: 'user_gate', blocksAgent: 'claude-code', boundAgent: 'codex' }, ['codex']), 'claude-code');
    assert.equal(defaultTodoActorAgent({ role: 'user', taskClass: 'user_action', blocksAgent: 'claude-code', boundAgent: 'codex' }, ['claude-code']), 'codex');
  } finally {
    globalThis.fetch = saved;
  }
});

test('TodoApiError preserves 409 protected_action gate guidance and knownAgents collects bound/blocks agents', async () => {
  const g = parseGoalTasks(payload([], [
    todo('u-1', { role: 'user', claimed_by: null, task_class: 'user_gate', blocks_agent: 'codex' }),
    todo('u-2', { role: 'user', claimed_by: null, task_class: 'user_action', bound_agent: 'claude-code' }),
  ]), 'g');
  assert.deepEqual(knownAgents(g), ['claude-code', 'codex']);
  assert.equal(g.user.tasks[0].blocksAgent, 'codex');
  assert.equal(g.user.tasks[1].boundAgent, 'claude-code');

  const saved = globalThis.fetch;
  globalThis.fetch = async () => Response.json(
    {
      ok: false,
      error: 'This action requires a protected canonical LoopX transition.',
      error_code: 'protected_action',
      gate: {
        kind: 'decision_outcome_required',
        summary: 'Deferring records no decision; the request stays open.',
        next_action: 'Approve, reject or cancel the request when ready.',
      },
    },
    { status: 409 },
  );
  try {
    await assert.rejects(
      applyTodoMutation('tok', 'prop-gated'),
      (err: unknown) => err instanceof TodoApiError
        && err.status === 409
        && err.code === 'protected_action'
        && err.gate?.kind === 'decision_outcome_required'
        && err.gate?.summary === 'Deferring records no decision; the request stays open.'
        && err.gate?.nextAction === 'Approve, reject or cancel the request when ready.',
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

test('parseGoalTasks prefers Goal coordination.registered_agents and honors agent boundAgent', () => {
  const withRegistered = parseGoalTasks({
    ...payload([
      todo('a1', { claimed_by: 'codex' }),
      todo('a2', { claimed_by: null, bound_agent: 'worker-b' }),
    ], []),
    run_history: { goals: [{ id: 'g', coordination: { registered_agents: ['worker-a', 'worker-b'] } }] },
  }, 'g');
  assert.deepEqual(withRegistered.registeredAgents, ['worker-a', 'worker-b']);
  assert.deepEqual(knownAgents(withRegistered), ['worker-a', 'worker-b']);
  assert.equal(defaultTodoActorAgent({ role: 'agent', owner: null, boundAgent: 'worker-b' }, ['worker-a', 'worker-b']), 'worker-b');
  assert.equal(defaultTodoActorAgent({ role: 'agent', owner: null, boundAgent: null }, ['worker-a', 'worker-b']), 'worker-a');

  const emptyRegistered = parseGoalTasks({
    ...payload([todo('a1', { claimed_by: 'codex' })], []),
    run_history: { goals: [{ id: 'g', coordination: null }] },
  }, 'g');
  assert.deepEqual(emptyRegistered.registeredAgents, []);
  assert.deepEqual(knownAgents(emptyRegistered), []);

  // Omitted coordination / registered_agents / spawn_policy keeps registeredAgents undefined so baseline inference stays intact.
  const omittedGoal = parseGoalTasks({
    ...payload([todo('a1', { claimed_by: 'legacy-owner', bound_agent: 'legacy-bound' })], []),
    run_history: { goals: [{ id: 'g' }] },
  }, 'g');
  assert.equal(omittedGoal.registeredAgents, undefined);
  assert.deepEqual(knownAgents(omittedGoal), ['legacy-bound', 'legacy-owner']);

  // Merge coordination.registered_agents, goal.registered_agents, and spawn_policy.registered_agents (matches Core registered_agent_ids_for_goal).
  const spawnRegistered = parseGoalTasks({
    ...payload([todo('a1', { claimed_by: null })], []),
    run_history: {
      goals: [{
        id: 'g',
        coordination: { registered_agents: ['worker-a'] },
        registered_agents: ['worker-b'],
        spawn_policy: { registered_agents: ['worker-s', 'worker-a'] },
      }],
    },
  }, 'g');
  assert.deepEqual(spawnRegistered.registeredAgents, ['worker-a', 'worker-b', 'worker-s']);
  assert.deepEqual(knownAgents(spawnRegistered), ['worker-a', 'worker-b', 'worker-s']);

  // Explicitly empty registry must not fall back to stale boundAgent or blocksAgent.
  assert.equal(defaultTodoActorAgent({ role: 'agent', owner: null, boundAgent: 'former-worker' }, [], true), '');
  assert.equal(defaultTodoActorAgent({ role: 'user', taskClass: 'user_gate', blocksAgent: 'former-worker', boundAgent: 'former-worker' }, [], true), '');
  // Legacy omitted registry retains boundAgent compatibility.
  assert.equal(defaultTodoActorAgent({ role: 'agent', owner: null, boundAgent: 'former-worker' }, []), 'former-worker');

  assert.equal(classifyTodoScopeError("Todo update is outside the actor's registered owner/binding scope. Resolve and retry."), 'actor_scope');
  assert.equal(classifyTodoScopeError("claimed_by is not registered for this goal. Resolve and retry."), 'actor_scope');
  assert.equal(classifyTodoScopeError("Todo is bound to another agent. Resolve and retry."), 'actor_scope');
  assert.equal(classifyTodoScopeError("Todo update cannot edit another claim owner's work"), 'owner_mismatch');
  assert.equal(classifyTodoScopeError("Todo is already claimed by another agent"), 'owner_mismatch');
  assert.equal(classifyTodoScopeError("Todo update requires an active execution lease for this hard_lease Goal"), 'lease_required');
  assert.equal(classifyTodoScopeError('network timeout'), null);
});


test('Task editing preserves full requirement and distinguishes unchanged, cleared and explicit priority', () => {
  const full = '[P2] ' + 'Long acceptance detail. '.repeat(50);
  assert.equal(editableTaskText(full), full.slice(5));
  assert.equal(editableTaskText('Keep [P2] inside the requirement'), 'Keep [P2] inside the requirement');
  const request = { goalId: 'g', todoId: 'existing', role: 'agent' as const, kind: 'edit' as const, summary: 'Edit task', text: editableTaskText(full), agentId: 'agent-a', reviewBasis: { provider_revision: 'retained-revision' } };
  const original = buildTodoMutationPayload(request).normalized_parameters;
  assert.equal('priority' in original, false);
  assert.equal(buildTodoMutationPayload({ ...request, priority: null }).normalized_parameters.priority, null);
  const explicit = buildTodoMutationPayload({ ...request, priority: 'P0' }).normalized_parameters;
  assert.equal(explicit.priority, 'P0');
  assert.deepEqual(explicit.review_basis, { provider_revision: 'retained-revision' });
  assert.equal(explicit.text, full.slice(5).trim());
  for (const key of ['status', 'claimed_by', 'depends_on', 'reassign_to', 'lease_id']) assert.equal(key in explicit, false);
});


test('Task readback pins an explicit machine independently of the active selection', async () => {
  const old = globalThis.fetch;
  const urls: string[] = [];
  globalThis.fetch = async input => {
    urls.push(String(input));
    return Response.json({ goal_id: 'g', todo_id: 't', role: 'agent', text: 'Original task' });
  };
  try {
    setLoopxHostId('new-selection');
    await fetchGoalTodoDetail(undefined, 'g', 't', { hostId: 'selected-node' });
    await fetchGoalTodoDetail(undefined, 'g', 't', { hostId: null });
    assert.ok(urls[0].startsWith('/api/hosts/selected-node/proxy/loopx/api/chat/todo/detail?'));
    assert.ok(urls[1].startsWith('/api/loopx/api/chat/todo/detail?'));
  } finally { globalThis.fetch = old; setLoopxHostId(null); }
});

const dispatchProposal = (id: string, over: Record<string, unknown> = {}) => ({
  proposal_id: id,
  action_kind: 'todo.create',
  summary: 'Dispatch task',
  status: 'previewed',
  context: { kind: 'goal', goal_id: 'g' },
  normalized_parameters: { goal_id: 'g', text: 'Ship independent task', agent_id: 'worker-a', start_execution: true },
  ...over,
});

test('start_execution dispatch uses typed preview/apply and parses exact task session receipts', async () => {
  const saved = globalThis.fetch;
  const calls: { url: string; body: any }[] = [];
  setLoopxHostId('host-a');
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : null;
    calls.push({ url, body });
    if (url.endsWith('/api/actions/preview')) {
      return Response.json({ proposal: dispatchProposal('p-start') }, { status: 201 });
    }
    if (url.endsWith('/api/actions/p-start/apply')) {
      return Response.json({
        proposal: dispatchProposal('p-start', {
          status: 'applied',
          receipt: {
            outcome: 'task_execution_started',
            resource_ids: { goal_id: 'g', todo_id: 'todo-1', session_id: 'session-1', turn_id: 'turn-1' },
          },
        }),
        turn: { turn_id: 'turn-1', status: 'queued' },
      }, { status: 202 });
    }
    throw new Error(`Unexpected request: ${url}`);
  };
  try {
    const result = await dispatchGoalTodoOneClick('tok', {
      goalId: 'g', text: 'Ship independent task', agentId: 'worker-a', priority: 'P1',
    }, { isCurrentGoal: () => true });
    assert.equal(result.receipt?.todoId, 'todo-1');
    assert.equal(result.receipt?.sessionId, 'session-1');
    assert.equal(result.receipt?.turnId, 'turn-1');
    assert.equal(result.receipt?.turnStatus, 'queued');
    assert.equal(calls.length, 2);
    assert.equal(calls[0].body.normalized_parameters.start_execution, true);
    assert.equal(calls[0].body.normalized_parameters.agent_id, 'worker-a');
    assert.equal(calls[0].body.normalized_parameters.priority, 'P1');
    assert.equal('role' in calls[0].body.normalized_parameters, false);
    assert.match(calls[0].url, /\/api\/hosts\/host-a\/proxy\/loopx\/api\/actions\/preview$/);
    assert.match(calls[1].url, /\/api\/hosts\/host-a\/proxy\/loopx\/api\/actions\/p-start\/apply$/);
  } finally {
    globalThis.fetch = saved;
    setLoopxHostId(null);
  }
});

test('dispatch fails closed on host or Goal change between preview and apply', async () => {
  const saved = globalThis.fetch;
  let applies = 0;
  let switchHostDuringPreview = false;
  let currentGoal = 'g';
  setLoopxHostId('host-a');
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    if (url.endsWith('/api/actions/preview')) {
      if (switchHostDuringPreview) setLoopxHostId('host-b');
      else currentGoal = 'other';
      return Response.json({ proposal: dispatchProposal('p-switch') }, { status: 201 });
    }
    if (url.endsWith('/api/actions/p-switch/apply')) {
      applies++;
      return Response.json({ proposal: dispatchProposal('p-switch', { status: 'applied' }) });
    }
    throw new Error(`Unexpected request: ${url}`);
  };
  try {
    switchHostDuringPreview = true;
    await assert.rejects(
      dispatchGoalTodoOneClick('tok', { goalId: 'g', text: 'Ship', agentId: 'worker-a' }, { isCurrentGoal: () => true }),
      (error: unknown) => error instanceof TodoApiError && error.code === 'host_changed',
    );
    assert.equal(applies, 0, 'a host switch after preview must prevent apply');

    setLoopxHostId('host-a');
    switchHostDuringPreview = false;
    await assert.rejects(
      dispatchGoalTodoOneClick('tok', { goalId: 'g', text: 'Ship', agentId: 'worker-a' }, { isCurrentGoal: () => currentGoal === 'g' }),
      (error: unknown) => error instanceof TodoApiError && error.code === 'goal_changed',
    );
    assert.equal(applies, 0, 'a Goal switch after preview must prevent apply');
  } finally {
    globalThis.fetch = saved;
    setLoopxHostId(null);
  }
});

test('dispatch failures distinguish quota, lease, stopped Goal and stale conflicts', () => {
  assert.equal(classifyTodoDispatchError(new TodoApiError(429, 'quota_exceeded', 'Task quota exhausted')), 'quota');
  assert.equal(classifyTodoDispatchError(new TodoApiError(409, 'invalid_action_apply', 'The reviewed Task execution requires an active execution lease')), 'lease');
  assert.equal(classifyTodoDispatchError(new TodoApiError(400, 'invalid_action_apply', 'Goal is no longer active')), 'goal_stopped');
  assert.equal(classifyTodoDispatchError(new TodoApiError(409, 'action_stale', 'regenerate preview')), 'stale');
  assert.equal(classifyTodoDispatchError(new TodoApiError(409, 'action_conflict', 'already applying')), 'unknown');
});

test('Goal task session index accepts only exact task channels for the scoped Goal', async () => {
  const saved = globalThis.fetch;
  globalThis.fetch = async () => Response.json({
    ok: true,
    schema_version: 'loopx_chat_session_list_v1',
    sessions: [
      { session_id: 's1', goal_id: 'g', channel_id: 'task.todo-1', agent_id: 'worker-a', status: 'ready', active_turn_id: 'turn-1', updated_at: '2026-12-18T01:00:00Z' },
      { session_id: 's2', goal_id: 'g', channel_id: 'goal.g', agent_id: 'worker-a', status: 'ready' },
    ],
  });
  try {
    const sessions = await fetchGoalTaskSessions('tok', 'g');
    assert.equal(sessions.length, 1);
    assert.deepEqual([sessions[0]!.todoId, sessions[0]!.sessionId, sessions[0]!.activeTurnId], ['todo-1', 's1', 'turn-1']);
  } finally {
    globalThis.fetch = saved;
  }
});

test('validation rule versions distinguish zero, missing values and historical labels', () => {
  const detail = (value: unknown) => parseGoalTodoDetail(todo('a', { completion_validation_revision: value }));
  assert.equal(detail(0).completionValidationRevision, '0');
  assert.equal(detail('rev-2').completionValidationRevision, 'rev-2');
  for (const value of [undefined, null, false, -1, 1.5, Number.MAX_SAFE_INTEGER + 1, ' ']) {
    assert.equal(detail(value).completionValidationRevision, null);
  }
  const legacy = parseGoalTodoDetail(todo('a', { completion_validation_revision_history: [
    { completion_validation_revision: 'rev-2', sha256: 'a'.repeat(64), recorded_at: 'yesterday' },
  ] }));
  assert.deepEqual(legacy.completionValidationHistory, [
    { revision: 'rev-2', sha256: 'a'.repeat(64), at: 'yesterday', actorAgentId: null },
  ]);
});

test('agent monitor waits edit the condition without forcing a lifecycle transition', () => {
  const payload = (role: 'agent' | 'user', resumeWhen: string) => buildTodoMutationPayload({
    goalId: 'g', todoId: 'todo_waiting', role, kind: 'defer', agentId: 'codex',
    summary: 'Wait for review', note: ' Keep the review open ', resumeWhen,
  }).normalized_parameters;
  const monitor = 'monitor_changed:todo_reviews';
  for (const condition of [monitor, 'MONITOR_CHANGED:todo_reviews@Case-A/Run-1']) {
    assert.deepEqual(payload('agent', ` ${condition} `), {
      goal_id: 'g', todo_id: 'todo_waiting', agent_id: 'codex', note: 'Keep the review open',
      operation: 'edit', resume_when: condition,
    });
  }
  assert.equal(payload('user', monitor).operation, 'defer');
  for (const condition of ['todo_done:todo_reviews', 'resume_at:2027-02-01T09:00:00Z', 'other_monitor_changed:todo_reviews']) {
    assert.equal(payload('agent', condition).operation, 'defer');
  }
});
