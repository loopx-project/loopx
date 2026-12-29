import { test } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { deliveryChecks, extractSafeDeliveryLinks, isSafeHttpsUrl } from '../../daemon/src/adapters/loopx/goal-progress';
import { compileDeliveryGraph } from '../src/a2ui/delivery-graph';
import { synthesizeLocalGoalSurface, validateGoalSurfaceDataModel } from '../src/a2ui/goal-surface';
import { DeliveryChecks } from '../src/components/GoalAcceptance';
import { GoalItemActions } from '../src/components/GoalItemActions';
import { t } from '../src/i18n';
import { parseGoalDetail } from '../src/loopx/goal-detail';

const textOf = (node: ReactTestInstance | string): string => {
  if (typeof node === 'string') return node;
  return node.children.map(child => textOf(child as ReactTestInstance | string)).join('');
};

async function renderEl(element: React.ReactElement): Promise<ReactTestRenderer> {
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(element);
  });
  return renderer;
}

test('isSafeHttpsUrl and extractSafeDeliveryLinks enforce strict https-only policy and classify PR/Gist', () => {
  assert.equal(isSafeHttpsUrl('https://github.com/org/repo/pull/12145'), true);
  assert.equal(isSafeHttpsUrl('https://gist.github.com/user/abcdef123456'), true);
  assert.equal(isSafeHttpsUrl('http://github.com/org/repo/pull/1'), false);
  assert.equal(isSafeHttpsUrl('javascript:alert(1)'), false);
  assert.equal(isSafeHttpsUrl('data:text/html,<script>alert(1)</script>'), false);
  assert.equal(isSafeHttpsUrl('file:///etc/passwd'), false);
  assert.equal(isSafeHttpsUrl('https://user:pass@github.com/org/repo/pull/2'), false);

  const links = extractSafeDeliveryLinks([
    'See https://github.com/acme/loopx/pull/12145 and https://gist.github.com/alice/deadbeef).',
    'Bad links: javascript:alert(1) data:text/plain,hi http://insecure.example/x file:///tmp/a',
    'Docs: https://docs.example.com/guide, dup https://github.com/acme/loopx/pull/12145',
  ]);
  assert.deepEqual(links, [
    { kind: 'pr', label: '#12145', href: 'https://github.com/acme/loopx/pull/12145' },
    { kind: 'gist', label: 'Gist', href: 'https://gist.github.com/alice/deadbeef' },
    { kind: 'url', label: 'docs.example.com', href: 'https://docs.example.com/guide' },
  ]);
});

test('deferred is never counted as completed across deliveryChecks, goal-detail, and synthesizeLocalGoalSurface', () => {
  const payload = {
    goal_filter: 'goal-1',
    attention_queue: {
      items: [{
        goal_id: 'goal-1',
        activation_state: 'active',
        status: 'active_state_user_todo',
        waiting_on: 'user',
        goal_channel_projection: { display_name: 'Delivery Demo' },
        user_todos: {
          items: [{
            todo_id: 'u-decide',
            text: '[P1] Review architecture options (https://gist.github.com/alice/abc123)',
            status: 'open',
            blocks: ['a-slice3b'],
          }],
        },
        agent_todos: {
          items: [
            { todo_id: 'a-done1', text: 'Ship schema foundation', status: 'done' },
            { todo_id: 'a-pr1', text: 'Merge PR https://github.com/acme/loopx/pull/12145', status: 'pending_verification' },
            {
              todo_id: 'a-slice3b',
              text: 'Slice 3b rollout',
              status: 'deferred',
              resume_when: 'todo_done:u-decide',
            },
          ],
        },
      }],
    },
  };
  const detail = parseGoalDetail(payload, 'goal-1');
  const slice = detail.agentTodos.items.find(item => item.id === 'a-slice3b')!;
  assert.equal(slice.status, 'deferred');
  assert.deepEqual(slice.dependsOn, ['u-decide']);

  const synthesized = synthesizeLocalGoalSurface(detail, 'explore', null, {
    goal: { id: 'goal-1', title: 'Delivery Demo' },
    deliveryChecks: [],
  });
  const checks = synthesized.dataModel.deliveryChecks!;
  assert.equal(checks.find(c => c.id === 'a-slice3b')?.group, 'deferred');
  assert.equal(checks.filter(c => c.group === 'completed').length, 1);
  assert.deepEqual(validateGoalSurfaceDataModel(synthesized.dataModel, 'goal-1'), []);

  const model = compileDeliveryGraph({ rows: checks, detail });
  assert.deepEqual(model.counts, { completed: 1, attention: 2, inProgress: 0, deferred: 1, total: 4 });
  assert.equal(model.counts.completed + model.counts.attention + model.counts.inProgress + model.counts.deferred, model.counts.total);
  assert.deepEqual(model.ratio, { done: 1, total: 4, deferred: 1, truncated: false });

  // Raw URL stripped from titles and converted into structured link chips.
  const decision = model.blockingItems.find(item => item.id === 'u-decide')!;
  assert.ok(!decision.title.includes('https://'));
  assert.ok(!decision.title.startsWith('[P1]'));
  assert.equal(decision.priority, 'P1');
  assert.equal(decision.role, 'user');
  assert.equal(decision.links[0]?.kind, 'gist');
  assert.deepEqual(decision.blocksDownstream.map(ref => ref.id), ['a-slice3b']);

  const deferred = model.deferredItems.find(item => item.id === 'a-slice3b')!;
  assert.deepEqual(deferred.waitingOn.map(ref => ref.id), ['u-decide']);

  // Causal edge connects decision -> deferred in the SVG graph.
  const decisionNode = model.graph.nodes.find(n => n.itemIds.includes('core:u-decide'))!;
  const deferredNode = model.graph.nodes.find(n => n.itemIds.includes('core:a-slice3b'))!;
  assert.ok(decisionNode && deferredNode);
  assert.ok(model.graph.edges.some(edge => edge.from === decisionNode.id && edge.to === deferredNode.id && edge.dashed && edge.kind === 'deferred_wait'));
});

test('P1 regressions: percent-encoded >512 URLs, long PR numbers, markdown-wrapped URLs, duplicate core/dispatch IDs, Goal switch reset, and PrChipRow chevron', async () => {
  // P1-1: UTF-8 percent-encoded URL expands past 512 chars after new URL(...) -> rejected cleanly.
  const expandingUtf8 = `https://example.com/${'中'.repeat(60)}`;
  assert.ok(expandingUtf8.length < 512);
  assert.ok(new URL(expandingUtf8).href.length > 512);
  assert.deepEqual(extractSafeDeliveryLinks([expandingUtf8]), []);

  // P1-1: Overlong PR numbers (>16 digits) never emit oversized PR labels.
  const longPr = `https://github.com/acme/loopx/pull/${'1'.repeat(80)}`;
  const longLinks = extractSafeDeliveryLinks([longPr]);
  assert.equal(longLinks.length, 1);
  assert.equal(longLinks[0].kind, 'url');
  assert.ok(longLinks[0].label.length <= 64);

  // P1-3: Markdown backticks and asterisks do not corrupt extracted PR URLs.
  const mdLinks = extractSafeDeliveryLinks([
    'Review `https://github.com/acme/loopx/pull/123` and **https://github.com/acme/loopx/pull/456**',
  ]);
  assert.deepEqual(mdLinks, [
    { kind: 'pr', label: '#123', href: 'https://github.com/acme/loopx/pull/123' },
    { kind: 'pr', label: '#456', href: 'https://github.com/acme/loopx/pull/456' },
  ]);

  // P1-2: Duplicate bare IDs across core and dispatch never collide in node IDs, itemIds, or causal resolution.
  const dupRows = deliveryChecks([
    { id: 'dup-1', text: 'Core decision', status: 'open', role: 'user', blocks: ['def-x'] },
    { id: 'def-x', text: 'Wait on core', status: 'deferred', role: 'agent', resume_when: 'todo_done:dup-1' },
  ], [{
    id: 'dup-1',
    title: 'Dispatch work',
    status: 'running',
    awaitingReview: false,
    agent: 'dev',
    model: null,
    resultSummary: null,
    errorMessage: null,
    updatedAt: 'now',
    settledAt: null,
  }]);
  const dupModel = compileDeliveryGraph({ rows: dupRows });
  const nodeIds = dupModel.graph.nodes.map(n => n.id);
  assert.equal(new Set(nodeIds).size, nodeIds.length, 'graph node IDs must be unique');
  const coreDecision = dupModel.items.find(item => item.key === 'core:dup-1')!;
  const dispatchItem = dupModel.items.find(item => item.key === 'dispatch:dup-1')!;
  assert.deepEqual(coreDecision.blocksDownstream.map(r => r.key), ['core:def-x']);
  assert.equal(dispatchItem.blocksDownstream.length, 0);

  // P1-4: Switching Goals resets completedOpen and selectedNodeId.
  const makeGoalData = (goalId: string) => ({
    goal: { id: goalId, title: `Goal ${goalId}` },
    deliveryChecks: deliveryChecks([
      { id: 'd1', text: `${goalId} done 1`, status: 'done', role: 'agent' },
      { id: 'd2', text: `${goalId} done 2`, status: 'done', role: 'agent' },
      { id: 'd3', text: `${goalId} done 3`, status: 'done', role: 'agent' },
      { id: 'p1', text: `${goalId} PR https://github.com/acme/loopx/pull/777`, status: 'awaiting_review', role: 'agent' },
    ], []),
  });
  const renderer = await renderEl(React.createElement(DeliveryChecks, { data: makeGoalData('goal-a') }));
  const doneNode = renderer.root.findByProps({ 'data-node-kind': 'completed_summary' });
  await act(async () => { doneNode.props.onClick(); });
  assert.equal(renderer.root.findByProps({ 'data-testid': 'delivery-completed-pills' }).props.open, true);

  // P1-5: PrChipRow wraps content in .gd-pr-main and keeps chevron as direct sibling in .gd-pr-summary.
  const prSummary = renderer.root.findByProps({ className: 'gd-pr-summary' });
  assert.equal(prSummary.children.length, 2);
  assert.equal((prSummary.children[0] as ReactTestInstance).props.className, 'gd-pr-main');

  // Switch to goal-b: completed pills must reset to collapsed.
  await act(async () => {
    renderer.update(React.createElement(DeliveryChecks, { data: makeGoalData('goal-b') }));
  });
  assert.equal(renderer.root.findByProps({ 'data-testid': 'delivery-completed-pills' }).props.open, false);
  renderer.unmount();
});

test('30-item board aggregates cleanly into <= 8 SVG nodes with conserved lanes', () => {
  const todos = [
    ...Array.from({ length: 14 }, (_, i) => ({
      id: `done-${i}`, text: `Completed milestone ${i}`, status: 'done', role: 'agent',
    })),
    { id: 'gate-1', text: '[P0] Approve rollout plan', status: 'open', role: 'user', blocks: ['def-1', 'def-2'] },
    { id: 'gate-2', text: '[P1] Confirm API budget', status: 'open', role: 'user' },
    ...Array.from({ length: 5 }, (_, i) => ({
      id: `pr-${i}`, text: `Open PR task ${i} https://github.com/acme/loopx/pull/${12140 + i}`, status: 'awaiting_review', role: 'agent',
    })),
    ...Array.from({ length: 3 }, (_, i) => ({
      id: `def-${i}`, text: `Deferred rollout ${i}`, status: 'deferred', role: 'agent',
      resume_when: 'todo_done:gate-1',
    })),
    ...Array.from({ length: 6 }, (_, i) => ({
      id: `run-${i}`, text: `Active worker ${i}`, status: 'running', role: 'agent',
    })),
  ];
  const rows = deliveryChecks(todos, []);
  const model = compileDeliveryGraph({ rows });

  assert.equal(model.counts.total, 30);
  assert.equal(model.counts.completed, 14);
  assert.equal(model.counts.deferred, 3);
  assert.equal(
    model.blockingItems.length + model.prReviewItems.length + model.deferredItems.length
      + model.otherOpenItems.length + model.completedItems.length,
    30,
  );
  assert.ok(model.graph.nodes.length <= 8, `expected <= 8 nodes, got ${model.graph.nodes.length}`);
  assert.ok(model.graph.nodes.some(n => n.kind === 'completed_summary' && n.count === 14));
  assert.ok(model.graph.nodes.some(n => n.kind === 'pr_cluster' && n.count === 5));
  assert.ok(model.graph.nodes.every(n => n.x >= 0 && n.x + n.w <= model.graph.width));
  assert.ok(model.graph.nodes.every(n => n.y >= 0 && n.y + n.h <= model.graph.height));
});

test('DeliveryChecks renders segmented bar, desktop SVG, mobile vertical spine, safe links, and collapsed completed pills', async () => {
  const todos = [
    { id: 'd1', text: 'Done step 1', status: 'done', role: 'agent' },
    { id: 'd2', text: 'Done step 2', status: 'done', role: 'agent' },
    { id: 'd3', text: 'Done step 3', status: 'done', role: 'agent' },
    { id: 'u1', text: '[P1] Decide solution https://gist.github.com/alice/xyz999', status: 'open', role: 'user', blocks: ['w1'] },
    { id: 'p1', text: 'Review UI https://github.com/acme/loopx/pull/12145', status: 'awaiting_review', role: 'agent' },
    { id: 'w1', text: 'Slice 3b deferred', status: 'deferred', role: 'agent', resume_when: 'todo_done:u1' },
  ];
  const rows = deliveryChecks(todos, []);
  const drafts: string[] = [];
  const renderer = await renderEl(
    React.createElement(
      GoalItemActions.Provider,
      { value: { discuss: msg => drafts.push(msg) } },
      React.createElement(DeliveryChecks, {
        data: {
          goal: { id: 'g', title: 'Test Goal' },
          deliveryChecks: rows,
        },
      }),
    ),
  );
  const root = renderer.root;
  assert.ok(root.findByProps({ 'data-testid': 'goal-delivery' }));
  assert.equal(textOf(root.findByProps({ 'data-testid': 'delivery-ratio-pill' })), t('loopx.delivery.ratioDeferred', 3, 6, 1));
  assert.ok(root.findByProps({ 'data-testid': 'delivery-progress-bar' }));
  assert.ok(root.findByProps({ 'data-testid': 'delivery-causal-svg' }));
  assert.ok(root.findByProps({ 'data-testid': 'delivery-causal-spine' }));

  // This ratio counts work items even if no outcome check exists.
  const end = root.findByProps({ 'data-node-kind': 'outcome' });
  assert.ok(textOf(end).includes(t('loopx.tabTasks')));
  assert.match(textOf(end), /3\/6/);

  // Completed pills default to collapsed.
  const completedDetails = root.findByProps({ 'data-testid': 'delivery-completed-pills' });
  assert.equal(completedDetails.props.open, false);

  // Clicking completed summary SVG node opens completed pills.
  const doneNode = root.findByProps({ 'data-node-kind': 'completed_summary' });
  await act(async () => { doneNode.props.onClick(); });
  assert.equal(root.findByProps({ 'data-testid': 'delivery-completed-pills' }).props.open, true);

  // Every rendered anchor is strictly https:// with noopener noreferrer.
  const anchors = root.findAllByType('a');
  assert.ok(anchors.length >= 2);
  for (const anchor of anchors) {
    assert.match(String(anchor.props.href), /^https:\/\//);
    assert.equal(anchor.props.target, '_blank');
    assert.equal(anchor.props.rel, 'noopener noreferrer');
  }

  // Raw URLs never spill into card titles.
  const blockingText = textOf(root.findByProps({ 'data-lane': 'blocking' }));
  assert.ok(!blockingText.includes('https://gist.github.com'));
  assert.ok(blockingText.includes('Gist'));
  assert.ok(blockingText.includes('Slice 3b deferred'));

  // Discuss button works.
  const prRow = root.findByProps({ 'data-group': 'awaitingReview' });
  const discussBtn = prRow.findByProps({ className: 'goal-discuss' });
  await act(async () => { discussBtn.props.onClick(); });
  assert.equal(drafts.length, 1);

  renderer.unmount();
});
