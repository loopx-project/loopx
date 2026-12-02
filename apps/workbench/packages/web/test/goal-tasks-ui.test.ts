import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { GoalTasks } from '../src/components/GoalTasks';
import { t } from '../src/i18n';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));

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
              { todo_id: 'u-1', text: 'Approve design', status: 'open', done: false, task_class: 'user_action' },
            ],
            total_count: 1,
            open_count: 1,
            done_count: 0,
          },
          agent_todos: {
            items: [
              { todo_id: 'a-1', text: '[P1] Build API', status: 'open', done: false, priority: 'P1', claimed_by: 'codex', task_class: 'advancement_task' },
              { todo_id: 'a-2', text: 'Wire UI', status: 'blocked', done: false, blocked_reason: 'Waiting for a-1', resume_when: 'todo_done:a-1', claimed_by: 'codex', task_class: 'advancement_task' },
              { todo_id: 'a-done', text: 'Bootstrap repo', status: 'done', done: true, claimed_by: 'codex', task_class: 'advancement_task' },
              ...extraAgent,
            ],
            total_count: 5 + extraAgent.length,
            open_count: 2 + extraAgent.length,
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
      return Response.json({
        ok: true, goal_id: 'g', todo_id: 'a-2', role: 'agent', text: 'Wire UI', status: 'blocked',
        archive_state: 'active', claimed_by: 'codex', blocked_reason: 'Waiting for a-1',
        resume_when: 'todo_done:a-1', evidence: 'Checked contract',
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
      return Response.json({ proposal: { proposal_id: 'p-block', action_kind: 'todo.update', summary: 'Block a-1', status: 'previewed', validation_evidence: ['verified'] } }, { status: 201 });
    }
    if (url.endsWith('/api/loopx/api/actions/p-block/apply')) {
      return Response.json({ proposal: { proposal_id: 'p-block', action_kind: 'todo.update', summary: 'Block a-1', status: 'applied' } });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalTasks, { token: 'tok', goalId: 'g' }));
      await tick();
    });
    assert.equal(calls.length, 1, 'initial mount must issue only the scoped status request');

    // 1. Two-step todo creation (dry-run -> confirm apply -> reload)
    const openCreateBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.create.open')))[0];
    await act(async () => { openCreateBtn.props.onClick(); });
    const textarea = renderer!.root.findByType('textarea');
    await act(async () => { textarea.props.onChange({ target: { value: 'New task' } }); });
    const previewCreateBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.create.preview')))[0];
    await act(async () => { previewCreateBtn.props.onClick(); await tick(); });
    assert.ok(calls.some(c => c.url.endsWith('/api/loopx/api/chat/todo/dry-run')));
    const confirmCreateBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.create.confirm')))[0];
    await act(async () => { confirmCreateBtn.props.onClick(); await tick(); });
    assert.ok(calls.some(c => c.url.endsWith('/api/loopx/api/chat/todo/apply')));
    assert.match(JSON.stringify(renderer!.toJSON()), /New task/);

    // 2. Card write mutation (Block with reason -> preview -> apply)
    const cardA1 = renderer!.root.findByProps({ 'data-task-id': 'a-1' });
    const blockBtn = cardA1.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.action.block')))[0];
    await act(async () => { blockBtn.props.onClick(); });
    const confirmArea = cardA1.findByProps({ 'data-card-mutation': 'block' });
    const reasonInput = confirmArea.findByType('input');
    await act(async () => { reasonInput.props.onChange({ target: { value: 'CI red' } }); });
    const previewMutBtn = confirmArea.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.preview.run')))[0];
    await act(async () => { previewMutBtn.props.onClick(); await tick(); });
    const applyMutBtn = confirmArea.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.preview.confirm')))[0];
    await act(async () => { applyMutBtn.props.onClick(); await tick(); });
    assert.ok(calls.some(c => c.url.endsWith('/api/loopx/api/actions/p-block/apply')));

    // 3. Completed history search & pagination
    const histToggle = renderer!.root.findByProps({ className: 'goal-task-history-toggle' });
    await act(async () => { histToggle.props.onClick(); await tick(); });
    assert.match(JSON.stringify(renderer!.toJSON()), /First done item/);
    const loadMoreBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.history.loadMore')))[0];
    await act(async () => { loadMoreBtn.props.onClick(); await tick(); });
    assert.match(JSON.stringify(renderer!.toJSON()), /Older done item/);

    // 4. Switch to DeliveryWorkMap and click node to open Inspector
    const mapTab = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.tasks.map.tab')))[0];
    await act(async () => { mapTab.props.onClick(); await tick(); });
    assert.ok(calls.some(c => c.url.includes('/api/loopx/api/chat/delivery-review')));
    const mapNode = renderer!.root.findByProps({ 'data-map-node': 'a-2' });
    await act(async () => { mapNode.props.onClick(); await tick(); });
    const inspector = renderer!.root.findByProps({ 'data-inspector-todo': 'a-2' });
    assert.equal(inspector.props['data-inspector-todo'], 'a-2');
    assert.match(JSON.stringify(renderer!.toJSON()), /Checked contract/);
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
