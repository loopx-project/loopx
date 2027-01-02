import assert from 'node:assert/strict';
import test, { type TestContext } from 'node:test';
import React from 'react';
import { act, create, type ReactTestInstance } from 'react-test-renderer';
import { GoalSuggestionCards, makeOperationId } from '../src/components/GoalSuggestionCards';
import { isSafeInlineSvg, parseGoalSuggestionsPayload, svgToDataUrl } from '../src/loopx/goal-suggestions';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
if (typeof globalThis.document === 'undefined') {
  (globalThis as unknown as { document: { addEventListener: () => void; removeEventListener: () => void } }).document = {
    addEventListener() {},
    removeEventListener() {},
  };
}

async function flush(turns = 5): Promise<void> {
  for (let i = 0; i < turns; i += 1) {
    await Promise.resolve();
  }
}

function textOf(node: ReactTestInstance): string {
  return node.children
    .map(child => (typeof child === 'string' ? child : textOf(child)))
    .join('');
}

function makeProposal(id: string, overrides: Record<string, unknown> = {}) {
  return {
    proposal_id: id,
    goal_id: 'goal-1',
    fingerprint: `fp.${id}`,
    source_kind: 'trajectory_friction',
    evidence_level: 'verified',
    frequency_count: 9,
    sample_human_turns: 34,
    title: `Freeze startup revision (${id})`,
    problem_summary: 'Repeated runtime version checks across 34 manual turns.',
    root_cause: 'Diagnostics lacked a frozen startup Git SHA snapshot.',
    proposed_solution: 'Expose frozen runtime revision in Diagnostics header.',
    target_layer: 'product_capability',
    draft: {
      kind: 'visual_preview',
      visual_preview: {
        format: 'inline_svg_safe',
        title: 'Diagnostics header comparison',
        payload: '<svg viewBox="0 0 120 48"><rect width="120" height="48" rx="6"/></svg>',
      },
      affected_artifacts: ['apps/workbench/packages/web/src/components/ObservabilityPage.tsx'],
      verification_plan: 'Verify frozen revision renders on 390px and 1440px.',
      falsification_criterion: 'Disable if manual version checks do not drop within 7 days.',
    },
    status: 'open',
    adopted_todo_id: null,
    created_at: '2026-12-27T08:00:00Z',
    updated_at: '2026-12-27T08:00:00Z',
    ...overrides,
  };
}

test('isSafeInlineSvg and parseGoalSuggestionsPayload fail closed on unsafe SVG, enforce lesson_or_rule enum, and never double-count rejected items across proposals and active_proposals', () => {
  assert.equal(isSafeInlineSvg('<svg viewBox="0 0 10 10" xmlns="http://www.w3.org/2000/svg"><rect width="10" height="10"/></svg>'), true);
  assert.equal(isSafeInlineSvg('<svg onload="alert(1)"></svg>'), false);
  assert.equal(isSafeInlineSvg('<svg viewBox="0 0 10 10"><rect/onload="alert(1)"/></svg>'), false);
  assert.equal(isSafeInlineSvg('<svg viewBox="0 0 10 10"><animate attributeName="x" onbegin="alert(1)"/></svg>'), false);
  assert.equal(isSafeInlineSvg('<svg viewBox="0 0 10 10"><a xlink:href="&#106;avascript:alert(1)"><text>x</text></a></svg>'), false);
  assert.equal(isSafeInlineSvg('<svg viewBox="0 0 10 10"><use xlink:href="&#106;avascript:alert(1)"/></svg>'), false);
  assert.equal(isSafeInlineSvg('<svg viewBox="0 0 10 10"><use href="//evil.example/x"/></svg>'), false);
  assert.equal(isSafeInlineSvg('<svg viewBox="0 0 10 10"><rect style="fill:url(//evil.example/p)"/></svg>'), false);
  assert.equal(isSafeInlineSvg('<svg viewBox="0 0 10 10"><rect style="background-image:\\75 rl(https://evil.example/p)"/></svg>'), false);
  assert.equal(decodeURIComponent(svgToDataUrl('<svg viewBox="0 0 120 48"><rect width="120" height="48"/></svg>').split(',')[1]!), '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 48"><rect width="120" height="48"/></svg>');
  assert.equal((decodeURIComponent(svgToDataUrl('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10"/></svg>').split(',')[1]!).match(/xmlns=/g) ?? []).length, 1);
  assert.equal(isSafeInlineSvg('<svg><script>alert(1)</script></svg>'), false);
  assert.equal(isSafeInlineSvg('<svg><foreignObject><div>html</div></foreignObject></svg>'), false);
  assert.equal(isSafeInlineSvg('<svg><a href="https://evil.example"><text>x</text></a></svg>'), false);

  const okRule = makeProposal('sug_rule_ok', { target_layer: 'lesson_or_rule' });
  const badEnum = makeProposal('sug_bad_enum', { source_kind: 'unknown_vendor_feed' });
  const badSvg = makeProposal('sug_bad_svg', {
    draft: {
      ...makeProposal('x').draft,
      visual_preview: { format: 'inline_svg_safe', title: 'XSS', payload: '<svg><rect/onload="evil()"/></svg>' },
    },
  });
  const parsed = parseGoalSuggestionsPayload({
    ok: true,
    provider_revision: 'sqlite:rev:3',
    proposals: [okRule, badEnum, badSvg],
    active_proposals: [okRule, badEnum, badSvg],
  });
  assert.equal(parsed.activeProposals.length, 1);
  assert.equal(parsed.activeProposals[0]!.proposalId, 'sug_rule_ok');
  assert.equal(parsed.activeProposals[0]!.targetLayer, 'lesson_or_rule');
  assert.equal(parsed.rejectedCount, 2, 'same invalid item in proposals and active_proposals must count once');
});

test('GoalSuggestionCards stays completely quiet (null) on 404 default-off and empty active queues', async (ctx: TestContext) => {
  let status = 404;
  ctx.mock.method(globalThis, 'fetch', async () =>
    status === 404
      ? Response.json({ ok: false }, { status: 404 })
      : Response.json({ ok: true, active_proposals: [], proposals: [] }),
  );

  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(GoalSuggestionCards, { goalId: 'goal-quiet', writable: true }));
    await flush();
  });
  assert.equal(ui.toJSON(), null);

  status = 200;
  await act(async () => {
    ui.update(React.createElement(GoalSuggestionCards, { goalId: 'goal-quiet-2', writable: true }));
    await flush();
  });
  assert.equal(ui.toJSON(), null);
  act(() => ui.unmount());
});

test('GoalSuggestionCards renders gallery & focus layouts, opens single-layer draft drawer, and fails closed on unconfirmed readback before receding on verified adopt', async (ctx: TestContext) => {
  const sug1 = makeProposal('sug_1');
  const sug2 = makeProposal('sug_2', {
    source_kind: 'community',
    target_layer: 'lesson_or_rule',
    draft: {
      ...makeProposal('sug_2').draft,
      visual_preview: null,
    },
  });

  let readbackConfirmed = false;
  let postNetworkDown = true;
  const postedOps: string[] = [];
  ctx.mock.method(globalThis, 'fetch', async (_url: string | URL, init?: RequestInit) => {
    if ((init?.method ?? 'GET') === 'POST') {
      const body = JSON.parse(String(init?.body ?? '{}'));
      postedOps.push(body.operation_id);
      if (postNetworkDown) throw new TypeError('Failed to fetch');
      return Response.json({
        ok: true,
        proposal_status: 'adopted',
        adopted_todo_id: readbackConfirmed ? 'todo_sug_1' : null,
      });
    }
    const first = readbackConfirmed
      ? { ...sug1, status: 'adopted', adopted_todo_id: 'todo_sug_1' }
      : sug1;
    const active = readbackConfirmed ? [sug2] : [sug1, sug2];
    return Response.json({
      ok: true,
      provider_revision: readbackConfirmed ? 'sqlite:rev:2' : 'sqlite:rev:1',
      active_proposals: active,
      proposals: [first, sug2],
    });
  });

  const adoptedIds: Array<string | null> = [];
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(
      React.createElement(GoalSuggestionCards, {
        goalId: 'goal-1',
        token: 'tok-owner',
        writable: true,
        onAdopted: id => adoptedIds.push(id),
      }),
    );
    await flush();
  });
  ctx.after(() => act(() => ui.unmount()));

  // 1. Default gallery layout renders both cards and sandboxed data:image/svg+xml preview
  const grid = ui.root.findByProps({ 'data-testid': 'goal-suggestions-grid' });
  assert.equal(grid.props['data-layout'], 'gallery');
  const imgs = ui.root.findAllByType('img');
  assert.equal(imgs.length, 1);
  assert.ok(String(imgs[0]!.props.src).startsWith('data:image/svg+xml;utf8,'));

  // 2. Toggle to focus list collapses secondary cards to compact rows
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'goal-suggestions-layout-focus' }).props.onClick();
  });
  assert.equal(ui.root.findByProps({ 'data-testid': 'goal-suggestions-grid' }).props['data-layout'], 'focus');
  assert.equal(ui.root.findAllByProps({ 'data-testid': 'sug-focus-sug_2' }).length, 1);

  // Switch back to gallery and open full-draft drawer for sug_1
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'goal-suggestions-layout-gallery' }).props.onClick();
    ui.root.findByProps({ 'data-testid': 'sug-draft-sug_1' }).props.onClick();
  });
  const drawer = ui.root.findByProps({ 'data-testid': 'goal-suggestion-drawer' });
  assert.ok(textOf(drawer).includes('Verify frozen revision renders on 390px and 1440px.'));

  // Close drawer via Cancel button, then test POST transport rejection and unconfirmed readback on adopt
  await act(async () => {
    ui.root.findByProps({ role: 'dialog' }).findAllByType('button')[0]!.props.onClick();
  });

  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'sug-adopt-sug_1' }).props.onClick();
    await flush(8);
  });
  assert.equal(adoptedIds.length, 0);
  assert.equal(ui.root.findByProps({ 'data-testid': 'goal-suggestions-action-notice' }).props.role, 'alert');
  postNetworkDown = false;

  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'sug-adopt-sug_1' }).props.onClick();
    await flush(8);
  });
  // Unconfirmed readback MUST NOT recede sug_1 or invoke onAdopted, and MUST display role="alert"
  assert.equal(adoptedIds.length, 0);
  assert.equal(ui.root.findAllByProps({ 'data-testid': 'sug-adopt-sug_1' }).length, 1);
  const alert = ui.root.findByProps({ 'data-testid': 'goal-suggestions-action-notice' });
  assert.equal(alert.props.role, 'alert');

  // 3. Retry with confirmed Core readback reuses the EXACT same operation_id and recedes sug_1
  readbackConfirmed = true;
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'sug-adopt-sug_1' }).props.onClick();
    await flush(8);
  });
  assert.equal(postedOps.length, 3);
  assert.equal(postedOps[1], postedOps[0], 'retry after POST network failure preserves idempotent operation_id');
  assert.equal(postedOps[2], postedOps[0], 'retry preserves idempotent operation_id');
  assert.deepEqual(adoptedIds, ['todo_sug_1']);
  assert.equal(ui.root.findAllByProps({ 'data-testid': 'sug-adopt-sug_1' }).length, 0);
  assert.equal(ui.root.findAllByProps({ 'data-testid': 'sug-adopt-sug_2' }).length, 1);
  // sug_2 with target_layer='lesson_or_rule' renders its localized layer tag
  assert.ok(textOf(ui.root).includes('Workflow rule') || textOf(ui.root).includes('协作规范'));
});

test('GoalSuggestionCards auto-refetches provider_revision after suggestion_revision_conflict so retry succeeds without page reload', async (ctx: TestContext) => {
  const sug = makeProposal('sug_rev', { target_layer: 'lesson_or_rule' });
  let serverRevision = 'sqlite:rev:1';
  let adopted = false;
  const sentRevisions: Array<string | undefined> = [];

  ctx.mock.method(globalThis, 'fetch', async (_url: string | URL, init?: RequestInit) => {
    if ((init?.method ?? 'GET') === 'POST') {
      const body = JSON.parse(String(init?.body ?? '{}'));
      sentRevisions.push(body.expected_provider_revision);
      if (body.expected_provider_revision !== 'sqlite:rev:2') {
        serverRevision = 'sqlite:rev:2';
        return Response.json(
          { ok: false, reason_code: 'suggestion_revision_conflict', error: 'stale provider_revision' },
          { status: 409 },
        );
      }
      adopted = true;
      serverRevision = 'sqlite:rev:3';
      return Response.json({ ok: true, proposal_status: 'adopted', adopted_todo_id: 'todo_rev_ok' });
    }
    const item = adopted ? { ...sug, status: 'adopted', adopted_todo_id: 'todo_rev_ok' } : sug;
    return Response.json({
      ok: true,
      provider_revision: serverRevision,
      active_proposals: adopted ? [] : [item],
      proposals: [item],
    });
  });

  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(GoalSuggestionCards, { goalId: 'goal-1', token: 'tok', writable: true }));
    await flush();
  });
  ctx.after(() => act(() => ui.unmount()));

  // First click hits 409 suggestion_revision_conflict and automatically refreshes snapshot to sqlite:rev:2
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'sug-adopt-sug_rev' }).props.onClick();
    await flush(8);
  });
  assert.deepEqual(sentRevisions, ['sqlite:rev:1']);
  assert.equal(ui.root.findAllByProps({ 'data-testid': 'sug-adopt-sug_rev' }).length, 1);

  // Immediate second click sends refreshed sqlite:rev:2 without full page reload and succeeds
  await act(async () => {
    ui.root.findByProps({ 'data-testid': 'sug-adopt-sug_rev' }).props.onClick();
    await flush(8);
  });
  assert.deepEqual(sentRevisions, ['sqlite:rev:1', 'sqlite:rev:2']);
  assert.equal(ui.root.findAllByProps({ 'data-testid': 'sug-adopt-sug_rev' }).length, 0);
});

test('GoalSuggestionCards keeps operation_id distinct for 111+ char proposal_ids sharing a 110-char prefix while preserving pendingOps retry reuse', async (ctx: TestContext) => {
  const sharedPrefix = `sug_${'a'.repeat(106)}`;
  assert.equal(sharedPrefix.length, 110);
  const longIdA = `${sharedPrefix}1`;
  const longIdB = `${sharedPrefix}2`;
  assert.equal(longIdA.length, 111);
  assert.equal(longIdB.length, 111);
  assert.notEqual(makeOperationId(longIdA, 'adopt'), makeOperationId(longIdB, 'adopt'));
  assert.ok(makeOperationId(longIdA, 'adopt').length <= 120);

  const sugA = makeProposal(longIdA);
  const sugB = makeProposal(longIdB);
  const committedOps = new Map<string, string>();
  const posted: Array<{ proposal_id: string; operation_id: string }> = [];
  const adopted = new Set<string>();
  let failFirstPostForA = true;
  let rev = 1;

  ctx.mock.method(globalThis, 'fetch', async (_url: string | URL, init?: RequestInit) => {
    if ((init?.method ?? 'GET') === 'POST') {
      const body = JSON.parse(String(init?.body ?? '{}')) as { proposal_id: string; operation_id: string };
      posted.push({ proposal_id: body.proposal_id, operation_id: body.operation_id });
      if (body.proposal_id === longIdA && failFirstPostForA) {
        failFirstPostForA = false;
        throw new TypeError('Transient network error');
      }
      const priorProposal = committedOps.get(body.operation_id);
      if (priorProposal !== undefined && priorProposal !== body.proposal_id) {
        return Response.json(
          { ok: false, reason_code: 'coordination_operation_identity_mismatch', error: 'operation_id collision across distinct proposals' },
          { status: 409 },
        );
      }
      committedOps.set(body.operation_id, body.proposal_id);
      adopted.add(body.proposal_id);
      rev += 1;
      return Response.json({
        ok: true,
        proposal_status: 'adopted',
        adopted_todo_id: body.proposal_id === longIdA ? 'todo_long_a' : 'todo_long_b',
      });
    }
    const items = [sugA, sugB].map(item =>
      adopted.has(item.proposal_id)
        ? { ...item, status: 'adopted', adopted_todo_id: item.proposal_id === longIdA ? 'todo_long_a' : 'todo_long_b' }
        : item,
    );
    return Response.json({
      ok: true,
      provider_revision: `sqlite:rev:${rev}`,
      active_proposals: items.filter(item => item.status === 'open'),
      proposals: items,
    });
  });

  const adoptedTodos: Array<string | null> = [];
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(
      React.createElement(GoalSuggestionCards, {
        goalId: 'goal-1',
        token: 'tok',
        writable: true,
        onAdopted: id => adoptedTodos.push(id),
      }),
    );
    await flush();
  });
  ctx.after(() => act(() => ui.unmount()));

  // First click on longIdA fails before confirmation; retry MUST reuse identical operation_id and succeed.
  await act(async () => {
    ui.root.findByProps({ 'data-testid': `sug-adopt-${longIdA}` }).props.onClick();
    await flush(8);
  });
  assert.equal(adoptedTodos.length, 0);

  await act(async () => {
    ui.root.findByProps({ 'data-testid': `sug-adopt-${longIdA}` }).props.onClick();
    await flush(8);
  });
  assert.deepEqual(adoptedTodos, ['todo_long_a']);
  assert.equal(posted[0]!.operation_id, posted[1]!.operation_id, 'unconfirmed retry reuses identical operation_id');

  // Adopting longIdB (sharing the 110-char prefix) MUST use a distinct operation_id and succeed cleanly.
  await act(async () => {
    ui.root.findByProps({ 'data-testid': `sug-adopt-${longIdB}` }).props.onClick();
    await flush(8);
  });
  assert.equal(posted.length, 3);
  assert.notEqual(posted[2]!.operation_id, posted[0]!.operation_id, 'distinct long-prefix proposals use distinct operation_ids');
  assert.deepEqual(adoptedTodos, ['todo_long_a', 'todo_long_b']);
  assert.equal(ui.root.findAllByProps({ 'data-testid': 'goal-suggestions-grid' }).length, 0);
  assert.equal(ui.root.findByProps({ 'data-testid': 'goal-suggestions-action-notice' }).props.role, 'status');
});
