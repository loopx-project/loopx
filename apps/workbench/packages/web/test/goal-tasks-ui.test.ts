import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { GoalTasks } from '../src/components/GoalTasks';
import { t } from '../src/i18n';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));

function textOf(node: ReactTestInstance | string): string {
  if (typeof node === 'string') return node;
  return node.children.map(textOf).join('');
}

function baseStatus(extraAgent: Record<string, unknown>[] = []) {
  return {
    goal_filter: 'g',
    served_at: '2026-11-16T02:00:00Z',
    attention_queue: {
      items: [
        {
          goal_id: 'g',
          status: 'ok',
          user_todos: {
            items: [
              { todo_id: 'u-1', text: 'Run smoke locally', status: 'open', done: false, task_class: 'user_action', bound_agent: 'codex' },
              { todo_id: 'u-gate', text: 'Approve release scope', status: 'open', done: false, task_class: 'user_gate', blocks_agent: 'codex' },
            ],
            total_count: 2,
            open_count: 2,
            done_count: 0,
          },
          agent_todos: {
            items: [
              { todo_id: 'a-1', text: '[P1] Build API', status: 'open', done: false, priority: 'P1', claimed_by: 'codex', task_class: 'advancement_task' },
              { todo_id: 'a-unclaimed', text: 'Pick up unassigned work', status: 'open', done: false, priority: 'P2', claimed_by: null, task_class: 'advancement_task' },
              { todo_id: 'a-2', text: 'Wire UI', status: 'blocked', done: false, blocked_reason: 'Waiting for a-1', resume_when: 'todo_done:a-1', claimed_by: 'codex', task_class: 'advancement_task' },
              { todo_id: 'a-done', text: 'Bootstrap repo', status: 'done', done: true, claimed_by: 'codex', task_class: 'advancement_task' },
              ...extraAgent,
            ],
            total_count: 6 + extraAgent.length,
            open_count: 3 + extraAgent.length,
            done_count: 3,
          },
        },
      ],
    },
  };
}

test('GoalTasks supports two-step todo creation, card mutation, inspector, completed history search and map view', async () => {
  const saved = globalThis.fetch;
  const calls: { url: string; method: string; body: unknown }[] = [];
  let created = false;
  let renderer: ReactTestRenderer | undefined;

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : null;
    calls.push({ url, method, body });

    if (url.includes('/api/loopx/status.json')) {
      return Response.json(
        baseStatus(created ? [{ todo_id: 'a-new', text: '[P0] New task', status: 'open', done: false, priority: 'P0', claimed_by: 'codex', task_class: 'advancement_task' }] : []),
      );
    }
    if (url.endsWith('/api/loopx/api/chat/todo/dry-run')) {
      return Response.json({
        ok: true, dry_run: true, applied: false, added: true, already_exists: false, preview_id: 'pv-create',
        todo: { goal_id: 'g', todo_id: 'a-new', text: 'New task', status: 'open', role: 'agent', priority: 'P0', claimed_by: 'codex' },
      });
    }
    if (url.endsWith('/api/loopx/api/chat/todo/apply')) {
      created = true;
      return Response.json({
        ok: true, dry_run: false, applied: true, added: true, already_exists: false, preview_id: 'pv-create',
        todo: { goal_id: 'g', todo_id: 'a-new', text: 'New task', status: 'open', role: 'agent', priority: 'P0', claimed_by: 'codex' },
      });
    }
    if (url.includes('/api/loopx/api/chat/todo/detail')) {
      if (url.includes('todo_id=u-archived-dep')) {
        return Response.json({
          ok: true, goal_id: 'g', todo_id: 'u-archived-dep', role: 'user', text: 'Archived decision', status: 'done',
          archive_state: 'archive', task_class: 'user_gate', blocks_agent: 'codex',
        });
      }
      return Response.json({
        ok: true, goal_id: 'g', todo_id: 'a-2', role: 'agent', text: 'Wire UI', status: 'blocked',
        archive_state: 'active', claimed_by: 'codex', blocked_reason: 'Waiting for a-1',
        resume_when: 'todo_done:a-1', depends_on: ['u-archived-dep'], evidence: 'Checked contract',
      });
    }
    if (url.includes('/api/loopx/api/chat/completed-todos')) {
      const hasCursor = url.includes('cursor=page-2');
      return Response.json(
        hasCursor
          ? { ok: true, total: 2, next_cursor: null, items: [{ todo_id: 'hist-2', text: 'Older done item', status: 'done', done: true, claimed_by: 'codex' }] }
          : { ok: true, total: 2, next_cursor: 'page-2', items: [{ todo_id: 'hist-1', text: 'First done item', status: 'done', done: true, claimed_by: 'codex' }] },
      );
    }
    if (url.includes('/api/loopx/api/chat/delivery-review')) {
      return Response.json({
        ok: true, goal_id: 'g', observed_at: '2026-11-16T02:00:00Z',
        goal_map: {
          schema_version: 'goal_task_map_v0', mode: 'read_only', goal_id: 'g',
          limits: { node_limit: 50, emitted_node_count: 2, omitted_node_count: 0, source_truncated: false, missing_endpoint_count: 0, cycle_edge_count: 0, topology_complete: true },
          nodes: [
            { node_id: 'n-1', kind: 'deliverable', title: 'Build API', state: 'open', depth: 0, refs: { todo_ids: ['a-1'] }, owner_agent: 'codex' },
            { node_id: 'n-2', kind: 'deliverable', title: 'Wire UI', state: 'blocked', depth: 1, refs: { todo_ids: ['a-2'] }, owner_agent: 'codex' },
          ],
          edges: [{ edge_id: 'e-1', from_node_id: 'n-2', to_node_id: 'n-1', relation: 'depends_on', enforcement: 'typed_condition', reason: 'todo_done:a-1' }],
        },
      });
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      const reqBody = body as { action_kind?: string; normalized_parameters?: Record<string, unknown> };
      const pid = reqBody.normalized_parameters?.todo_id === 'u-gate' ? 'p-gate' : 'p-block';
      return Response.json({ proposal: { proposal_id: pid, action_kind: reqBody.action_kind ?? 'todo.update', summary: 'Preview ready', status: 'previewed', validation_evidence: ['verified'] } }, { status: 201 });
    }
    if (url.endsWith('/api/loopx/api/actions/p-block/apply')) {
      return Response.json({ proposal: { proposal_id: 'p-block', action_kind: 'todo.update', summary: 'Block a-1', status: 'applied' } });
    }
    if (url.endsWith('/api/loopx/api/actions/p-gate/apply')) {
      return Response.json(
        {
          ok: false,
          error: 'Protected transition',
          error_code: 'protected_action',
          gate: {
            kind: 'decision_outcome_required',
            summary: 'Confirm this decision from the canonical owner.',
            next_action: 'Choose approve, reject, or cancel when ready.',
          },
        },
        { status: 409 },
      );
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, { token: 'tok', goalId: 'g' }));
      await tick();
    });
    assert.equal(calls.length, 1, 'initial mount must issue only the scoped status request');

    // 1. Single-click todo creation (runs dry-run -> apply -> reload in one submit)
    const openCreateBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.create.open')))[0];
    await act(async () => { openCreateBtn.props.onClick(); });
    const textarea = renderer!.root.findByType('textarea');
    await act(async () => { textarea.props.onChange({ target: { value: 'New task' } }); });
    const submitCreateBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.create.confirm')))[0];
    await act(async () => { submitCreateBtn.props.onClick(); await tick(); await tick(); });
    assert.ok(calls.some(c => c.url.endsWith('/api/loopx/api/chat/todo/dry-run')));
    assert.ok(calls.some(c => c.url.endsWith('/api/loopx/api/chat/todo/apply')));
    assert.match(JSON.stringify(renderer!.toJSON()), /New task/);

    // 2. Card write mutation (Block with reason -> single submit runs preview + apply)
    const cardA1 = renderer!.root.findByProps({ 'data-task-id': 'a-1' });
    const blockBtn = cardA1.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.block')))[0];
    await act(async () => { blockBtn.props.onClick(); });
    const confirmArea = cardA1.findByProps({ 'data-card-mutation': 'block' });
    const reasonInput = confirmArea.findByType('input');
    await act(async () => { reasonInput.props.onChange({ target: { value: 'CI red' } }); });
    const applyMutBtn = confirmArea.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.preview.confirm')))[0];
    await act(async () => { applyMutBtn.props.onClick(); await tick(); await tick(); });
    assert.ok(calls.some(c => c.url.endsWith('/api/loopx/api/actions/p-block/apply')));

    // 3. Completed history search & pagination
    const histToggle = renderer!.root.findByProps({ className: 'goal-task-history-toggle' });
    await act(async () => { histToggle.props.onClick(); await tick(); });
    assert.match(JSON.stringify(renderer!.toJSON()), /First done item/);
    const loadMoreBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.history.loadMore')))[0];
    await act(async () => { loadMoreBtn.props.onClick(); await tick(); });
    assert.match(JSON.stringify(renderer!.toJSON()), /Older done item/);

    // Verify contract-aligned button gating:
    // - Claimed agent task (a-1) hides Claim; unclaimed agent task (a-unclaimed) shows Claim.
    // - Done agent task (a-done) has Archive and no Reopen.
    // - user_gate (u-gate) exposes Approve/Reject/Cancel and no Defer.
    // - user_action (u-1) exposes Complete/Defer/Cancel.
    const cardA1Check = renderer!.root.findByProps({ 'data-task-id': 'a-1' });
    assert.equal(cardA1Check.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.claim'))).length, 0);
    const cardUnclaimed = renderer!.root.findByProps({ 'data-task-id': 'a-unclaimed' });
    assert.equal(cardUnclaimed.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.claim'))).length, 1);
    const cardDone = renderer!.root.findByProps({ 'data-task-id': 'a-done' });
    assert.equal(cardDone.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.archive'))).length, 1);
    assert.equal(cardDone.findAll(n => n.type === 'button' && n.children.includes('Reopen')).length, 0);

    const cardGate = renderer!.root.findByProps({ 'data-task-id': 'u-gate' });
    assert.equal(cardGate.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.approve'))).length, 1);
    assert.equal(cardGate.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.reject'))).length, 1);
    assert.equal(cardGate.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.cancel'))).length, 1);
    assert.equal(cardGate.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.defer'))).length, 0);

    const cardUserAction = renderer!.root.findByProps({ 'data-task-id': 'u-1' });
    assert.equal(cardUserAction.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.complete'))).length, 1);
    assert.equal(cardUserAction.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.defer'))).length, 1);
    assert.equal(cardUserAction.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.cancel'))).length, 1);

    // Clicking Approve on u-gate sends gate.resolve with agent_id and gracefully renders a 409 gate response in one submit.
    const approveBtn = cardGate.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.approve')))[0];
    await act(async () => { approveBtn.props.onClick(); });
    const gateForm = cardGate.findByProps({ 'data-card-mutation': 'resolve' });
    const gateConfirmBtn = gateForm.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.preview.confirm')))[0];
    await act(async () => { gateConfirmBtn.props.onClick(); await tick(); await tick(); });
    const gatePreviewCall = calls.filter(c => c.url.endsWith('/api/loopx/api/actions/preview')).at(-1);
    assert.deepEqual(
      (gatePreviewCall?.body as { action_kind: string; normalized_parameters: Record<string, unknown> }).action_kind,
      'gate.resolve',
    );
    assert.equal(
      (gatePreviewCall?.body as { normalized_parameters: Record<string, unknown> }).normalized_parameters.agent_id,
      'codex',
    );
    const gateNotice = cardGate.findByProps({ 'data-gate-kind': 'decision_outcome_required' });
    assert.match(textOf(gateNotice), /Confirm this decision from the canonical owner/);

    // 4. Switch to DeliveryWorkMap and click node to open Inspector, then click an unlisted dependency chip without forcing ?role=agent
    const mapTab = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.map.tab')))[0];
    await act(async () => { mapTab.props.onClick(); await tick(); });
    assert.ok(calls.some(c => c.url.includes('/api/loopx/api/chat/delivery-review')));
    const mapNode = renderer!.root.findByProps({ 'data-map-node': 'a-2' });
    await act(async () => { mapNode.props.onClick(); await tick(); });
    const inspector = renderer!.root.findByProps({ 'data-inspector-todo': 'a-2' });
    assert.equal(inspector.props['data-inspector-todo'], 'a-2');
    assert.match(JSON.stringify(renderer!.toJSON()), /Checked contract/);

    const depChip = inspector.findAll(n => n.type === 'button' && textOf(n).includes('u-archived-dep'))[0];
    await act(async () => { depChip.props.onClick(); await tick(); });
    const depDetailCall = calls.filter(c => c.url.includes('todo_id=u-archived-dep')).at(-1);
    assert.ok(depDetailCall, 'clicking unlisted dependency chip fetches its detail');
    assert.equal(depDetailCall!.url.includes('role='), false, 'unknown dependency role must not pass ?role=agent');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('follow task links, unwind cycles and recover from a missing dependency without losing the original role', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  const requests: URL[] = [];
  globalThis.fetch = async input => {
    const url = new URL(String(input), 'http://localhost');
    if (!url.pathname.endsWith('/todo/detail')) return Response.json(baseStatus());
    requests.push(url);
    const id = url.searchParams.get('todo_id');
    if (id === 'missing') return Response.json({ error: 'Unavailable' }, { status: 404 });
    return Response.json({
      ok: true, goal_id: 'g', todo_id: id, role: id === 'a-2' ? 'agent' : 'user',
      text: 'Review work', status: 'open', archive_state: 'active',
      depends_on: id === 'a-2' ? ['u-1'] : ['missing', 'a-2'],
    });
  };
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, {
        goalId: 'g', token: 'tok', focusTask: { todoId: 'a-2', role: 'agent' },
      }));
      await tick();
    });
    const follow = async (id: string) => {
      const link = renderer!.root.findAll(n => n.props.className === 'goal-task-link-chip' && textOf(n) === id)[0];
      await act(async () => { link.props.onClick(); await tick(); });
    };
    const trail = () => renderer!.root.findAll(n => n.props.className === 'goal-task-trail');
    assert.equal(trail().length, 0);
    await follow('u-1');
    await follow('missing');
    assert.ok(renderer!.root.findByProps({ role: 'alert' }));
    assert.equal(trail().length, 1, 'a failed detail read still offers a way back');
    const ancestors = trail()[0].findAllByType('button');
    assert.equal(ancestors.length, 2);
    assert.match(textOf(ancestors[0]), /Wire UI/);
    await act(async () => { ancestors[0].props.onClick(); await tick(); });
    assert.equal(requests.at(-1)?.searchParams.get('todo_id'), 'a-2');
    assert.equal(requests.at(-1)?.searchParams.get('role'), 'agent');
    assert.equal(trail().length, 0);
    await follow('u-1');
    await follow('a-2');
    assert.equal(trail().length, 0);
    assert.ok(renderer!.root.findByProps({ 'data-inspector-todo': 'a-2' }));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('readOnly GoalTasks hides create and mutation controls and never issues non-GET calls', async () => {
  const saved = globalThis.fetch;
  const methods: string[] = [];
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async (_input, init) => {
    methods.push(init?.method ?? 'GET');
    return Response.json(baseStatus());
  };
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, { token: 'tok', goalId: 'g', readOnly: true }));
      await tick();
    });
    assert.equal(renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.create.open'))).length, 0);
    assert.equal(renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.complete'))).length, 0);
    assert.equal(renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.block'))).length, 0);
    assert.ok(renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.inspect'))).length > 0);
    assert.ok(methods.every(m => m === 'GET'));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalTasks claim uses Goal registered_agents instead of stray task owners, handles empty registry and localizes scope errors', async () => {
  const saved = globalThis.fetch;
  const previews: Array<Record<string, unknown>> = [];
  let registered: string[] | null = ['worker-a'];
  let rejectNext = false;
  let renderer: ReactTestRenderer | undefined;

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : null;
    if (url.includes('/api/loopx/status.json')) {
      const status = baseStatus();
      return Response.json({
        ...status,
        run_history: { goals: [{ id: 'g', coordination: registered ? { registered_agents: registered } : null }] },
      });
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      previews.push(body!);
      if (rejectNext) {
        return Response.json({
          proposal: {
            proposal_id: 'p-bad',
            action_kind: 'todo.update',
            summary: 'Claim rejected',
            status: 'failed',
            error: { message: "Todo update is outside the actor's registered owner/binding scope. Resolve and retry." },
          },
        }, { status: 201 });
      }
      return Response.json({
        proposal: { proposal_id: 'p-claim', action_kind: 'todo.update', summary: 'Claim for worker-a', status: 'previewed', validation_evidence: ['verified'] },
      }, { status: 201 });
    }
    if (url.endsWith('/api/loopx/api/actions/p-claim/apply')) {
      return Response.json({ proposal: { proposal_id: 'p-claim', action_kind: 'todo.update', summary: 'Claimed', status: 'applied' } });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };

  try {
    // 1. Even though a-1 has claimed_by: 'codex', run_history.goals registers only ['worker-a'].
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, { token: 'tok', goalId: 'g' }));
      await tick();
    });
    const cardUnclaimed = renderer!.root.findByProps({ 'data-task-id': 'a-unclaimed' });
    const claimBtn = cardUnclaimed.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.claim')))[0];
    await act(async () => { claimBtn.props.onClick(); });
    const confirmArea = cardUnclaimed.findByProps({ 'data-card-mutation': 'claim' });
    const actorInput = confirmArea.findByType('input');
    assert.equal(actorInput.props.value, 'worker-a');

    // 2. Single-click submit sends agent_id: 'worker-a' (not stray 'codex') and applies directly.
    const submitBtn = confirmArea.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.preview.confirm')))[0];
    await act(async () => { submitBtn.props.onClick(); await tick(); await tick(); });
    assert.equal((previews[0].normalized_parameters as Record<string, unknown>).agent_id, 'worker-a');

    // 3. When Core returns a failed actor_scope proposal, apply is skipped and localized scope error is shown.
    rejectNext = true;
    const cardUnclaimed2 = renderer!.root.findByProps({ 'data-task-id': 'a-unclaimed' });
    await act(async () => { cardUnclaimed2.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.claim')))[0].props.onClick(); });
    const areaBad = cardUnclaimed2.findByProps({ 'data-card-mutation': 'claim' });
    await act(async () => { areaBad.findByType('input').props.onChange({ target: { value: 'stray' } }); });
    const retrySubmitBtn = areaBad.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.preview.confirm')))[0];
    await act(async () => { retrySubmitBtn.props.onClick(); await tick(); await tick(); });
    const errText = JSON.stringify(cardUnclaimed2.findByProps({ 'data-card-mutation': 'claim' }).findByProps({ role: 'alert' }).children);
    assert.match(errText, /worker-a/);

    await act(async () => renderer?.unmount());

    // 4. When Goal has no registered agents (coordination: null), Claim does not pre-fill 'codex' and shows clear guidance.
    registered = null;
    const beforeCalls = previews.length;
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, { token: 'tok', goalId: 'g' }));
      await tick();
    });
    const card2 = renderer!.root.findByProps({ 'data-task-id': 'a-unclaimed' });
    await act(async () => { card2.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.claim')))[0].props.onClick(); });
    const area2 = card2.findByProps({ 'data-card-mutation': 'claim' });
    assert.equal(area2.findByType('input').props.value, '');
    await act(async () => { area2.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.preview.confirm')))[0].props.onClick(); await tick(); });
    assert.equal(previews.length, beforeCalls, 'must not submit unregistered claim request');
    assert.match(JSON.stringify(area2.findByProps({ role: 'alert' }).children), /尚未配置已注册|no registered agents/i);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalTasks and GoalTodoInspector do not pre-fill or submit stale bound_agent when registered_agents is empty', async () => {
  const saved = globalThis.fetch;
  const previews: Array<Record<string, unknown>> = [];
  let renderer: ReactTestRenderer | undefined;

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : null;
    if (url.includes('/api/loopx/status.json')) {
      const status = baseStatus([
        { todo_id: 'a-bound-stale', text: 'Recover legacy task', status: 'open', done: false, claimed_by: null, bound_agent: 'former-worker', task_class: 'advancement_task' },
      ]);
      return Response.json({
        ...status,
        run_history: { goals: [{ id: 'g', coordination: { registered_agents: [] } }] },
      });
    }
    if (url.includes('/api/loopx/api/chat/todo/detail')) {
      return Response.json({
        ok: true,
        goal_id: 'g',
        todo_id: 'a-bound-stale',
        role: 'agent',
        text: 'Recover legacy task',
        status: 'open',
        archive_state: 'active',
        claimed_by: null,
        bound_agent: 'former-worker',
      });
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      previews.push(body!);
      return Response.json({ proposal: { proposal_id: 'unexpected', action_kind: 'todo.update', summary: '', status: 'previewed' } }, { status: 201 });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, { token: 'tok', goalId: 'g' }));
      await tick();
    });

    // 1. Card Claim input ignores stale bound_agent when registered_agents is [] and emits zero preview requests.
    const card = renderer!.root.findByProps({ 'data-task-id': 'a-bound-stale' });
    await act(async () => {
      card.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.claim')))[0].props.onClick();
    });
    const cardClaim = card.findByProps({ 'data-card-mutation': 'claim' });
    assert.equal(cardClaim.findByType('input').props.value, '');
    await act(async () => {
      cardClaim.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.preview.confirm')))[0].props.onClick();
      await tick();
    });
    assert.equal(previews.length, 0, 'card claim must not preview stale bound_agent when registered_agents is []');
    assert.match(JSON.stringify(cardClaim.findByProps({ role: 'alert' }).children), /尚未配置已注册|no registered agents/i);

    // 2. Inspector Claim input also ignores stale bound_agent and emits zero preview requests.
    await act(async () => {
      card.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.inspect')))[0].props.onClick();
      await tick();
    });
    const inspector = renderer!.root.findByProps({ 'data-inspector-todo': 'a-bound-stale' });
    await act(async () => {
      inspector.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.claim')))[0].props.onClick();
    });
    const inspectorInput = inspector.findByType('input');
    assert.equal(inspectorInput.props.value, '');
    await act(async () => {
      inspector.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.preview.confirm')))[0].props.onClick();
      await tick();
    });
    assert.equal(previews.length, 0, 'inspector claim must not preview stale bound_agent when registered_agents is []');
    assert.match(JSON.stringify(inspector.findByProps({ role: 'alert' }).children), /尚未配置已注册|no registered agents/i);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('a failed task list is retryable and late history pages never mix with a new search', async context => {
  let retry = false;
  let release!: () => void;
  const page = new Promise<void>(resolve => { release = resolve; });
  context.mock.method(globalThis, 'fetch', async (path: string) => {
    const url = new URL(path, 'https://example.org');
    if (url.pathname.endsWith('status.json')) {
      if (!retry) { retry = true; return Response.json({}, { status: 502 }); }
      return Response.json(baseStatus());
    }
    assert.ok(url.pathname.endsWith('completed-todos'));
    const cursor = url.searchParams.get('cursor');
    if (cursor) await page;
    const id = cursor || url.searchParams.get('q') || 'first';
    return Response.json({ ok: true, total: 2, next_cursor: 'late',
      items: [{ todo_id: id, text: id, status: 'done', done: true }] });
  });
  let renderer!: ReactTestRenderer;
  await act(async () => { renderer = create(React.createElement(GoalTasks, { goalId: 'g', token: undefined })); });
  context.after(async () => { await act(async () => renderer.unmount()); });
  const click = (label: string) => act(async () => renderer.root.find(n => n.type === 'button' && n.children.includes(label)).props.onClick());
  await click(t('common.retry'));
  await act(async () => renderer.root.findByProps({ className: 'goal-task-history-toggle' }).props.onClick());
  await click(t('loopx.tasks.history.loadMore'));
  const search = renderer.root.findByProps({ role: 'search' });
  await act(async () => search.findByType('input').props.onChange({ target: { value: 'new' } }));
  await act(async () => search.props.onSubmit({ preventDefault() {} }));
  await act(async () => release());
  assert.deepEqual(renderer.root.findAllByProps({ className: 'goal-task-history-row' }).map(n => n.props['data-history-todo']), ['new']);
});
