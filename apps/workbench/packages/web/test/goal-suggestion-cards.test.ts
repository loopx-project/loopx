import assert from 'node:assert/strict';
import test, { type TestContext } from 'node:test';
import React from 'react';
import { act, create, type ReactTestInstance } from 'react-test-renderer';
import { GoalSuggestionCards } from '../src/components/GoalSuggestionCards';
import { isSafeInlineSvg, parseGoalSuggestionsPayload } from '../src/loopx/goal-suggestions';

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

test('isSafeInlineSvg and parseGoalSuggestionsPayload fail closed on unsafe SVG and unknown enums', () => {
  assert.equal(isSafeInlineSvg('<svg viewBox="0 0 10 10"><rect width="10" height="10"/></svg>'), true);
  assert.equal(isSafeInlineSvg('<svg onload="alert(1)"></svg>'), false);
  assert.equal(isSafeInlineSvg('<svg><script>alert(1)</script></svg>'), false);
  assert.equal(isSafeInlineSvg('<svg><foreignObject><div>html</div></foreignObject></svg>'), false);
  assert.equal(isSafeInlineSvg('<svg><a href="https://evil.example"><text>x</text></a></svg>'), false);

  const parsed = parseGoalSuggestionsPayload({
    ok: true,
    provider_revision: 'sqlite:rev:3',
    proposals: [
      makeProposal('sug_ok'),
      makeProposal('sug_bad_enum', { source_kind: 'unknown_vendor_feed' }),
      makeProposal('sug_bad_svg', {
        draft: {
          ...makeProposal('x').draft,
          visual_preview: { format: 'inline_svg_safe', title: 'XSS', payload: '<svg onclick="evil()"></svg>' },
        },
      }),
    ],
  });
  assert.equal(parsed.activeProposals.length, 1);
  assert.equal(parsed.activeProposals[0]!.proposalId, 'sug_ok');
  assert.equal(parsed.rejectedCount, 2);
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
    draft: {
      ...makeProposal('sug_2').draft,
      visual_preview: {
        format: 'before_after_spec',
        title: 'Timeline before/after',
        payload: '9 ad-hoc status pings || 1 pre-deadline proof card',
      },
    },
  });

  let readbackConfirmed = false;
  const postedOps: string[] = [];
  ctx.mock.method(globalThis, 'fetch', async (_url: string | URL, init?: RequestInit) => {
    if ((init?.method ?? 'GET') === 'POST') {
      const body = JSON.parse(String(init?.body ?? '{}'));
      postedOps.push(body.operation_id);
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

  // Close drawer via Cancel button, then test fail-closed unconfirmed readback on adopt
  await act(async () => {
    ui.root.findByProps({ role: 'dialog' }).findAllByType('button')[0]!.props.onClick();
  });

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
  assert.equal(postedOps.length, 2);
  assert.equal(postedOps[1], postedOps[0], 'retry preserves idempotent operation_id');
  assert.deepEqual(adoptedIds, ['todo_sug_1']);
  assert.equal(ui.root.findAllByProps({ 'data-testid': 'sug-adopt-sug_1' }).length, 0);
  assert.equal(ui.root.findAllByProps({ 'data-testid': 'sug-adopt-sug_2' }).length, 1);
});
