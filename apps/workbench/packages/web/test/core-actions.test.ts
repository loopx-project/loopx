import assert from 'node:assert/strict';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import * as React from 'react';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';

(globalThis as unknown as { React: typeof React }).React = React;

registerHooks({
  load(url, context, next) {
    return url.endsWith('.svg') ? { format: 'module', source: 'export default "icon.svg"', shortCircuit: true } : next(url, context);
  },
});

const {
  CORE_ACTION_KINDS,
  ActionError,
  applyCoreAction,
  applyLifecycle,
  cancelCoreAction,
  deferCoreAction,
  getCoreAction,
  listCoreActions,
  parseCoreActionProposal,
  previewCoreAction,
  previewLifecycle,
  regenerateCoreAction,
  rejectCoreAction,
  sanitizeProposalParameters,
} = await import('../src/loopx/actions.js');
const { CoreActionProposalCard, coreActionKindLabel } = await import('../src/components/StewardInlineCards.js');
import type { CoreActionKind } from '../src/loopx/actions.js';

const tick = () => new Promise<void>((resolve) => setImmediate(resolve));

function rawProposal(kind: CoreActionKind, overrides: Record<string, unknown> = {}) {
  return {
    proposal_id: `proposal-${kind.replaceAll('.', '-')}`,
    action_kind: kind,
    summary: `Execute ${kind}`,
    status: 'preview_ready',
    context: { kind: 'goal', goal_id: 'goal-1' },
    normalized_parameters: {
      goal_id: 'goal-1',
      target: `item-for-${kind}`,
      api_key: 'sk-redacted-secret',
      password: 'do-not-expose',
    },
    validation_evidence: [`Validated ${kind} against canonical state.`],
    available_transitions: kind === 'operation.execute' ? ['cancel'] : ['apply', 'cancel'],
    permission_classification: kind === 'pr.merge' || kind === 'operation.execute' ? 'protected' : 'durable_write',
    created_at: '2026-12-02T02:00:00Z',
    updated_at: '2026-12-02T02:05:00Z',
    ...overrides,
  };
}

test('parses all 15 Core ACTION_KINDS, redacts secret parameters, and supports full preview/get/list/apply/reject/defer/cancel/regenerate + 409 stale API', async () => {
  assert.equal(CORE_ACTION_KINDS.length, 15);
  for (const kind of CORE_ACTION_KINDS) {
    const parsed = parseCoreActionProposal(rawProposal(kind));
    assert.equal(parsed.actionKind, kind);
    assert.equal(parsed.goalId, 'goal-1');
    assert.equal(parsed.parameters.target, `item-for-${kind}`);
    assert.equal(parsed.parameters.api_key, undefined);
    assert.equal(parsed.parameters.password, undefined);
    assert.equal(parsed.evidence.length, 1);
    assert.equal(parsed.stale, false);
    assert.equal(parsed.createdAt, '2026-12-02T02:00:00Z');
    assert.equal(parsed.updatedAt, '2026-12-02T02:05:00Z');
    // Localized label exists and does not expose raw internal dot-separated enum.
    const label = coreActionKindLabel(kind);
    assert.ok(label.length > 0 && label !== kind, `expected readable label for ${kind}, got ${label}`);
  }

  assert.deepEqual(
    sanitizeProposalParameters({ ok: 'yes', token: 'secret', nested: { access_token: 'nope', keep: 42 } }),
    { ok: 'yes', nested: { keep: 42 } },
  );

  const savedFetch = globalThis.fetch;
  const calls: Array<{ url: string; method: string }> = [];
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    calls.push({ url, method });

    if (url.startsWith('/api/loopx/api/actions?goal_id=goal-1') && method === 'GET') {
      return Response.json({ ok: true, proposals: CORE_ACTION_KINDS.map((k) => rawProposal(k)) });
    }
    if (url === '/api/loopx/api/actions/proposal-pr-merge' && method === 'GET') {
      return Response.json({ ok: true, proposal: rawProposal('pr.merge') });
    }
    if (url === '/api/loopx/api/actions/preview' && method === 'POST') {
      const body = JSON.parse(String(init?.body ?? '{}')) as { action_kind: CoreActionKind };
      return Response.json({ ok: true, proposal: rawProposal(body.action_kind) }, { status: 201 });
    }
    if (url === '/api/loopx/api/actions/proposal-stale/apply' && method === 'POST') {
      return Response.json(
        {
          ok: false,
          schema_version: 'loopx_chat_action_stale_v1',
          error: 'The source state changed; regenerate the action preview.',
          error_code: 'action_stale',
          proposal: rawProposal('todo.update', {
            proposal_id: 'proposal-stale',
            status: 'stale',
            stale: { expected_state_fingerprint: 'fp1', current_state_fingerprint: 'fp2' },
          }),
          write_attempted: false,
        },
        { status: 409 },
      );
    }
    if (url === '/api/loopx/api/actions/proposal-stale/regenerate' && method === 'POST') {
      return Response.json(
        {
          ok: true,
          proposal: rawProposal('todo.update', {
            proposal_id: 'proposal-fresh-2',
            status: 'preview_ready',
            regenerated_from: 'proposal-stale',
          }),
        },
        { status: 201 },
      );
    }
    const mutMatch = /^\/api\/loopx\/api\/actions\/([^/]+)\/(apply|reject|defer|cancel)$/.exec(url);
    if (mutMatch && method === 'POST') {
      const statusMap: Record<string, string> = {
        apply: 'applied',
        reject: 'rejected',
        defer: 'deferred',
        cancel: 'cancelled',
      };
      return Response.json({
        ok: true,
        proposal: rawProposal('goal.lifecycle', { proposal_id: mutMatch[1], status: statusMap[mutMatch[2]!] }),
      });
    }
    throw new Error(`unexpected fetch: ${method} ${url}`);
  };

  try {
    const listed = await listCoreActions('tok', { goalId: 'goal-1' });
    assert.equal(listed.length, 15);
    assert.equal((await getCoreAction('tok', 'proposal-pr-merge')).actionKind, 'pr.merge');
    assert.equal(
      (await previewCoreAction('tok', { actionKind: 'team.plan', summary: 'Plan team', goalId: 'goal-1', parameters: { tasks: 2 } })).actionKind,
      'team.plan',
    );

    assert.equal((await applyCoreAction('tok', 'proposal-goal-lifecycle')).status, 'applied');
    assert.equal((await rejectCoreAction('tok', 'proposal-goal-lifecycle')).status, 'rejected');
    assert.equal((await deferCoreAction('tok', 'proposal-goal-lifecycle')).status, 'deferred');
    assert.equal((await cancelCoreAction('tok', 'proposal-goal-lifecycle')).status, 'cancelled');

    // HTTP 409 stale detection -> ActionError.isStale === true, then regenerateCoreAction returns fresh proposal.
    let staleErr: unknown = null;
    try {
      await applyCoreAction('tok', 'proposal-stale');
    } catch (err) {
      staleErr = err;
    }
    assert.ok(staleErr instanceof ActionError);
    assert.equal(staleErr.status, 409);
    assert.equal(staleErr.isStale, true);
    assert.equal(staleErr.proposal?.proposalId, 'proposal-stale');
    assert.equal(staleErr.proposal?.stale, true);

    const regen = await regenerateCoreAction('tok', 'proposal-stale');
    assert.equal(regen.proposalId, 'proposal-fresh-2');
    assert.equal(regen.regeneratedFrom, 'proposal-stale');
    assert.equal(regen.stale, false);

    // Backward-compatible previewLifecycle & applyLifecycle still work.
    const lp = await previewLifecycle('tok', 'goal-1', 'stop', { summary: 'Stop goal' });
    assert.equal(lp.proposalId, 'proposal-goal-lifecycle');
    const la = await applyLifecycle('tok', lp.proposalId);
    assert.equal(la.status, 'applied');
  } finally {
    globalThis.fetch = savedFetch;
  }
});

test('CoreActionProposalCard handles 409 stale -> one-click regenerate refresh and reject/defer/cancel buttons', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const savedFetch = globalThis.fetch;
  const endpoints: string[] = [];
  let changedCount = 0;

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    endpoints.push(`${init?.method ?? 'GET'} ${url}`);
    if (url.endsWith('/proposal-old/apply')) {
      return Response.json(
        {
          ok: false,
          error: 'The source state changed; regenerate the action preview.',
          error_code: 'action_stale',
          proposal: rawProposal('pr.merge', { proposal_id: 'proposal-old', status: 'stale', stale: { detected_at: '2026-12-02T03:00:00Z' } }),
        },
        { status: 409 },
      );
    }
    if (url.endsWith('/proposal-old/regenerate')) {
      return Response.json(
        {
          ok: true,
          proposal: rawProposal('pr.merge', {
            proposal_id: 'proposal-new',
            summary: 'Merge PR #9401 (refreshed preview)',
            status: 'preview_ready',
            regenerated_from: 'proposal-old',
          }),
        },
        { status: 201 },
      );
    }
    if (url.endsWith('/proposal-new/defer')) {
      return Response.json({
        ok: true,
        proposal: rawProposal('pr.merge', { proposal_id: 'proposal-new', status: 'deferred' }),
      });
    }
    throw new Error(`unexpected fetch: ${url}`);
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    const initial = parseCoreActionProposal(rawProposal('pr.merge', { proposal_id: 'proposal-old' }));
    await act(async () => {
      renderer = create(
        createElement(CoreActionProposalCard, {
          proposal: initial,
          token: 'tok',
          onChanged: () => { changedCount += 1; },
        }),
      );
      await tick();
    });

    // All 4 standard buttons are present before stale; secrets are never rendered.
    const serialized = JSON.stringify(renderer!.toJSON());
    assert.doesNotMatch(serialized, /sk-redacted-secret/);
    assert.doesNotMatch(serialized, /do-not-expose/);
    assert.match(serialized, /合并 PR/);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'apply' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'reject' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'defer' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'cancel' }).length, 1);

    // Click Apply -> Core returns 409 stale -> card switches to stale notice & one-click Regenerate button!
    await act(async () => {
      renderer!.root.findByProps({ 'data-action': 'apply' }).props.onClick();
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findByProps({ 'data-card-kind': 'core_action_proposal' }).props['data-stale'], 'true');
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'regenerate' }).length, 1);

    // Click Regenerate -> generates new proposal and refreshes card in-place!
    await act(async () => {
      renderer!.root.findByProps({ 'data-action': 'regenerate' }).props.onClick();
      await tick();
      await tick();
    });
    const refreshedCard = renderer!.root.findByProps({ 'data-card-kind': 'core_action_proposal' });
    assert.equal(refreshedCard.props['data-proposal-id'], 'proposal-new');
    assert.equal(refreshedCard.props['data-stale'], 'false');
    assert.match(JSON.stringify(renderer!.toJSON()), /refreshed preview/);
    assert.equal(changedCount, 1);

    // Click Defer on the refreshed card.
    await act(async () => {
      renderer!.root.findByProps({ 'data-action': 'defer' }).props.onClick();
      await tick();
      await tick();
    });
    assert.equal(changedCount, 2);
    assert.deepEqual(endpoints, [
      'POST /api/loopx/api/actions/proposal-old/apply',
      'POST /api/loopx/api/actions/proposal-old/regenerate',
      'POST /api/loopx/api/actions/proposal-new/defer',
    ]);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
  }
});
