import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { test } from 'node:test';
import { registerHooks } from 'node:module';
import { fileURLToPath } from 'node:url';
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
  deriveCoreActionActions,
  getCoreAction,
  listCoreActions,
  parseCoreActionProposal,
  previewCoreAction,
  previewLifecycle,
  renameGoal,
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
    sanitizeProposalParameters({
      ok: 'yes',
      token: 'secret',
      accessToken: 'camel-secret',
      clientSecret: 'camel-secret-2',
      userPassword: 'camel-password',
      apiKey: 'camel-api-key',
      privateKey: 'camel-priv-key',
      sessionCookie: 'camel-cookie',
      tokenBudget: 4000,
      maxTokens: 16000,
      author: 'reviewer',
      nested: { access_token: 'nope', refreshToken: 'nope-camel', keep: 42 },
    }),
    { ok: 'yes', tokenBudget: 4000, maxTokens: 16000, author: 'reviewer', nested: { keep: 42 } },
  );

  // Blank gate.kind falls back consistently to 'protected_action' via the shared daemon/web owner.
  const blankGateParsed = parseCoreActionProposal(
    rawProposal('goal.update', {
      status: 'gated',
      gate: { kind: '   ', summary: 'Owner approval required', next_action: 'Approve in Goal' },
    }),
  );
  assert.deepEqual(blankGateParsed.gate, {
    kind: 'protected_action',
    summary: 'Owner approval required',
    nextAction: 'Approve in Goal',
  });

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

test('CoreActionProposalCard transparently refreshes and applies stale proposals in one click when intent is unchanged, and stops for review if changed', async () => {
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
    if (url.endsWith('/proposal-new/apply')) {
      return Response.json({
        ok: true,
        proposal: rawProposal('pr.merge', {
          proposal_id: 'proposal-new',
          summary: 'Merge PR #9401 (refreshed preview)',
          status: 'applied',
          regenerated_from: 'proposal-old',
        }),
      });
    }
    if (url.endsWith('/proposal-stale-direct/regenerate')) {
      return Response.json(
        {
          ok: true,
          proposal: rawProposal('gate.resolve', {
            proposal_id: 'proposal-stale-fresh',
            status: 'preview_ready',
            regenerated_from: 'proposal-stale-direct',
            validation_evidence: ['Canonical LoopX User completion dry-run validated this decision.'],
          }),
        },
        { status: 201 },
      );
    }
    if (url.endsWith('/proposal-stale-fresh/apply')) {
      return Response.json({
        ok: true,
        proposal: rawProposal('gate.resolve', {
          proposal_id: 'proposal-stale-fresh',
          status: 'applied',
          regenerated_from: 'proposal-stale-direct',
        }),
      });
    }
    if (url.endsWith('/proposal-changed/regenerate')) {
      return Response.json(
        {
          ok: true,
          proposal: rawProposal('pr.merge', {
            proposal_id: 'proposal-changed-fresh',
            summary: 'Merge PR #9999 (different target)',
            status: 'preview_ready',
            risk_level: 'high',
            normalized_parameters: { pr_number: 9999, branch: 'main' },
            regenerated_from: 'proposal-changed',
          }),
        },
        { status: 201 },
      );
    }
    throw new Error(`unexpected fetch: ${url}`);
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    // 1. Clicking Apply on a preview_ready card that returns 409 stale refreshes + applies in the SAME single click!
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

    const serialized = JSON.stringify(renderer!.toJSON());
    assert.doesNotMatch(serialized, /sk-redacted-secret/);
    assert.doesNotMatch(serialized, /do-not-expose/);
    assert.match(serialized, /合并 PR/);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'apply' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'reject' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'defer' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'cancel' }).length, 1);

    await act(async () => {
      renderer!.root.findByProps({ 'data-action': 'apply' }).props.onClick();
      await tick();
      await tick();
    });
    const appliedCard = renderer!.root.findByProps({ 'data-card-kind': 'core_action_proposal' });
    assert.equal(appliedCard.props['data-proposal-id'], 'proposal-new');
    assert.equal(appliedCard.props['data-status'], 'applied');
    assert.equal(appliedCard.props['data-stale'], 'false');
    assert.equal(changedCount, 1);
    await act(async () => renderer!.unmount());

    // 2. An already-stale card hides internal dry-run boilerplate and stale-preview nagging, shows direct "批准并执行" + "忽略", and applies in ONE click!
    const staleCard = parseCoreActionProposal(
      rawProposal('gate.resolve', {
        proposal_id: 'proposal-stale-direct',
        status: 'stale',
        stale: { detected_at: '2026-12-06T10:00:00Z' },
        validation_evidence: ['Canonical LoopX User completion dry-run validated this decision.'],
      }),
    );
    await act(async () => {
      renderer = create(
        createElement(CoreActionProposalCard, {
          proposal: staleCard,
          token: 'tok',
          onChanged: () => { changedCount += 1; },
        }),
      );
      await tick();
    });
    const staleJson = JSON.stringify(renderer!.toJSON());
    assert.doesNotMatch(staleJson, /Canonical LoopX User completion dry-run/);
    assert.doesNotMatch(staleJson, /当前预览已过时/);
    const stalePrimary = renderer!.root.findByProps({ 'data-action': 'regenerate' });
    assert.equal(stalePrimary.children[0], '批准并执行');
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'dismiss' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'cancel' }).length, 0);

    await act(async () => {
      stalePrimary.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findByProps({ 'data-card-kind': 'core_action_proposal' }).props['data-status'], 'applied');
    assert.equal(changedCount, 2);
    await act(async () => renderer!.unmount());

    // 3. Safety boundary: if regeneration changes parameters or escalates risk, NEVER auto-apply — stop cleanly for review!
    const changedStale = parseCoreActionProposal(
      rawProposal('pr.merge', {
        proposal_id: 'proposal-changed',
        status: 'stale',
        risk_level: 'low',
        stale: { detected_at: '2026-12-06T10:00:00Z' },
      }),
    );
    await act(async () => {
      renderer = create(
        createElement(CoreActionProposalCard, {
          proposal: changedStale,
          token: 'tok',
          onChanged: () => { changedCount += 1; },
        }),
      );
      await tick();
    });
    await act(async () => {
      renderer!.root.findByProps({ 'data-action': 'regenerate' }).props.onClick();
      await tick();
      await tick();
    });
    const reviewCard = renderer!.root.findByProps({ 'data-card-kind': 'core_action_proposal' });
    assert.equal(reviewCard.props['data-proposal-id'], 'proposal-changed-fresh');
    assert.equal(reviewCard.props['data-status'], 'preview_ready');
    assert.match(JSON.stringify(renderer!.toJSON()), /请核对最新内容/);

    assert.deepEqual(endpoints, [
      'POST /api/loopx/api/actions/proposal-old/apply',
      'POST /api/loopx/api/actions/proposal-old/regenerate',
      'POST /api/loopx/api/actions/proposal-new/apply',
      'POST /api/loopx/api/actions/proposal-stale-direct/regenerate',
      'POST /api/loopx/api/actions/proposal-stale-fresh/apply',
      'POST /api/loopx/api/actions/proposal-changed/regenerate',
    ]);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
  }
});

test('CoreActionProposalCard aligns with real Core state machine for failed, gated (409 protected_action), stale dismiss, and operation.execute', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  // Pure contract matrix assertions on deriveCoreActionActions()
  assert.deepEqual(
    deriveCoreActionActions(parseCoreActionProposal(rawProposal('todo.update', { status: 'preview_ready', available_transitions: ['apply', 'cancel'] }))),
    ['apply', 'reject', 'defer', 'cancel'],
  );
  assert.deepEqual(
    deriveCoreActionActions(parseCoreActionProposal(rawProposal('todo.update', { status: 'stale', stale: { detected_at: '2026-12-02T03:00:00Z' } }))),
    ['regenerate', 'dismiss'],
  );
  assert.deepEqual(
    deriveCoreActionActions(parseCoreActionProposal(rawProposal('todo.update', { status: 'failed', failure: { message: 'upstream failed' } }))),
    ['regenerate', 'defer', 'cancel'],
  );
  assert.deepEqual(
    deriveCoreActionActions(parseCoreActionProposal(rawProposal('goal.update', { status: 'gated', gate: { kind: 'canonical_authority_required', summary: 'Use Goal config', next_action: 'Edit Goal config' } }))),
    ['regenerate', 'reject', 'defer', 'cancel'],
  );
  assert.deepEqual(
    deriveCoreActionActions(parseCoreActionProposal(rawProposal('operation.execute', { status: 'preview_ready', available_transitions: ['cancel'] }))),
    ['cancel'],
  );
  assert.deepEqual(
    deriveCoreActionActions(parseCoreActionProposal(rawProposal('operation.execute', { status: 'gated', available_transitions: ['cancel'] }))),
    ['cancel'],
  );
  assert.deepEqual(
    deriveCoreActionActions(parseCoreActionProposal(rawProposal('goal.lifecycle', { status: 'applied' }))),
    [],
  );

  const savedFetch = globalThis.fetch;
  const endpoints: string[] = [];
  globalThis.fetch = async (input, init) => {
    const url = String(input);
    endpoints.push(`${init?.method ?? 'GET'} ${url}`);
    if (url.endsWith('/proposal-gate-target/apply')) {
      return Response.json(
        {
          ok: false,
          schema_version: 'loopx_chat_action_gate_v1',
          error: 'This action requires a protected canonical LoopX transition.',
          error_code: 'protected_action',
          gate: {
            kind: 'canonical_authority_required',
            summary: 'goal.update requires a narrower canonical authority contract.',
            next_action: 'Keep this preview and resolve through the Goal configuration surface.',
          },
          proposal: rawProposal('goal.update', {
            proposal_id: 'proposal-gate-target',
            status: 'gated',
            gate: {
              kind: 'canonical_authority_required',
              summary: 'goal.update requires a narrower canonical authority contract.',
              next_action: 'Keep this preview and resolve through the Goal configuration surface.',
            },
          }),
          write_attempted: false,
        },
        { status: 409 },
      );
    }
    if (url.endsWith('/proposal-failed-1/regenerate')) {
      return Response.json(
        {
          ok: true,
          proposal: rawProposal('todo.update', {
            proposal_id: 'proposal-failed-fresh',
            status: 'preview_ready',
            regenerated_from: 'proposal-failed-1',
          }),
        },
        { status: 201 },
      );
    }
    if (url.endsWith('/proposal-failed-fresh/apply')) {
      return Response.json({
        ok: true,
        proposal: rawProposal('todo.update', {
          proposal_id: 'proposal-failed-fresh',
          status: 'applied',
          regenerated_from: 'proposal-failed-1',
        }),
      });
    }
    if (url.endsWith('/proposal-op-1/cancel')) {
      return Response.json({
        ok: true,
        proposal: rawProposal('operation.execute', {
          proposal_id: 'proposal-op-1',
          status: 'cancelled',
        }),
      });
    }
    throw new Error(`unexpected fetch: ${url}`);
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    // 1. 409 protected_action on apply -> transitions card to gated, displays Core gate guidance, hides apply, exposes regenerate/reject/defer/cancel!
    const gateTarget = parseCoreActionProposal(rawProposal('goal.update', { proposal_id: 'proposal-gate-target' }));
    await act(async () => {
      renderer = create(
        createElement(CoreActionProposalCard, {
          proposal: gateTarget,
          token: 'tok',
          onChanged() {},
        }),
      );
      await tick();
    });
    await act(async () => {
      renderer!.root.findByProps({ 'data-action': 'apply' }).props.onClick();
      await tick();
      await tick();
    });
    const gatedCard = renderer!.root.findByProps({ 'data-card-kind': 'core_action_proposal' });
    assert.equal(gatedCard.props['data-gated'], 'true');
    assert.equal(gatedCard.props['data-status'], 'gated');
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'apply' }).length, 0, 'gated card must not re-offer apply');
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'regenerate' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'reject' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'defer' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'cancel' }).length, 1);
    assert.match(JSON.stringify(renderer!.toJSON()), /narrower canonical authority contract/);
    assert.match(JSON.stringify(renderer!.toJSON()), /Goal configuration surface/);
    await act(async () => renderer!.unmount());

    // 2. Failed proposal -> NEVER exposes Reject (Core 409) or Apply; exposes Regenerate + Defer + Cancel!
    const failedProp = parseCoreActionProposal(
      rawProposal('todo.update', {
        proposal_id: 'proposal-failed-1',
        status: 'failed',
        failure: { message: 'Canonical dry-run failed' },
      }),
    );
    await act(async () => {
      renderer = create(
        createElement(CoreActionProposalCard, {
          proposal: failedProp,
          token: 'tok',
          onChanged() {},
        }),
      );
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'reject' }).length, 0, 'failed proposal must never render Reject');
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'apply' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'regenerate' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'defer' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'cancel' }).length, 1);
    await act(async () => {
      renderer!.root.findByProps({ 'data-action': 'regenerate' }).props.onClick();
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findByProps({ 'data-card-kind': 'core_action_proposal' }).props['data-proposal-id'], 'proposal-failed-fresh');
    await act(async () => renderer!.unmount());

    // 3. operation.execute -> ONLY exposes Cancel and renders protected operation gate guidance!
    const opProp = parseCoreActionProposal(
      rawProposal('operation.execute', {
        proposal_id: 'proposal-op-1',
        status: 'preview_ready',
        available_transitions: ['cancel'],
      }),
    );
    await act(async () => {
      renderer = create(
        createElement(CoreActionProposalCard, {
          proposal: opProp,
          token: 'tok',
          onChanged() {},
        }),
      );
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'apply' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'reject' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'defer' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'regenerate' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'cancel' }).length, 1);
    assert.equal(renderer!.root.findAllByProps({ 'data-gate-kind': 'protected_operation' }).length, 1);
    await act(async () => {
      renderer!.root.findByProps({ 'data-action': 'cancel' }).props.onClick();
      await tick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'cancel' }).length, 0, 'cancelled proposal hides actions');
    await act(async () => renderer!.unmount());

    // 4. Stale proposal local dismiss: hides card and invokes onDismiss WITHOUT calling Core /cancel!
    const dismissedIds: string[] = [];
    const staleProp = parseCoreActionProposal(
      rawProposal('todo.update', {
        proposal_id: 'proposal-stale-dismiss',
        status: 'stale',
        stale: { detected_at: '2026-12-02T03:00:00Z' },
      }),
    );
    await act(async () => {
      renderer = create(
        createElement(CoreActionProposalCard, {
          proposal: staleProp,
          token: 'tok',
          onChanged() {},
          onDismiss: (pid) => { dismissedIds.push(pid); },
        }),
      );
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'cancel' }).length, 0);
    await act(async () => {
      renderer!.root.findByProps({ 'data-action': 'dismiss' }).props.onClick();
      await tick();
    });
    assert.deepEqual(dismissedIds, ['proposal-stale-dismiss']);
    assert.equal(renderer!.toJSON(), null, 'dismissed stale card unmounts cleanly without Core 409');
    assert.deepEqual(endpoints, [
      'POST /api/loopx/api/actions/proposal-gate-target/apply',
      'POST /api/loopx/api/actions/proposal-failed-1/regenerate',
      'POST /api/loopx/api/actions/proposal-failed-fresh/apply',
      'POST /api/loopx/api/actions/proposal-op-1/cancel',
    ]);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
  }
});

test('real Python ChatHTTPServer contract matrix: every button rendered by CoreActionProposalCard succeeds (0 HTTP 409) across preview_ready, stale, failed, gated, and operation.execute', async (t) => {
  const testDir = dirname(fileURLToPath(import.meta.url));
  const repoRoot = resolve(testDir, '../../../../..');
  if (!existsSync(resolve(repoRoot, 'loopx', 'chat', 'server.py'))) {
    t.skip('loopx Python package not adjacent to workbench');
    return;
  }
  const pythonCandidates = [
    process.env.LOOPX_PYTHON,
    resolve(repoRoot, '.venv', 'bin', 'python'),
    resolve(repoRoot, '..', '..', '.venv', 'bin', 'python'),
    'python3',
  ].filter((p): p is string => Boolean(p));
  const pythonBin = pythonCandidates.find((p) => p === 'python3' || existsSync(p)) ?? 'python3';

  const pyScript = `
import json, sys, tempfile, threading
from pathlib import Path
from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from examples.operation_action_fixtures import service as make_service, request as make_op_request

with tempfile.TemporaryDirectory() as td:
    root = Path(td)
    svc, store = make_service(root)
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.verbose = False
    server.registry_path = svc.registry_path
    server.runtime_root = root / "runtime"
    server.action_store = store
    server.action_service = svc

    def make_lifecycle(key):
        return svc.preview({
            "action_kind": "goal.lifecycle",
            "summary": f"Stop goal ({key})",
            "context": {"kind": "goal", "goal_id": "goal-operation-fixture"},
            "normalized_parameters": {"goal_id": "goal-operation-fixture", "operation": "stop"},
            "idempotency_key": key,
        })

    def make_gated(key):
        p = svc.preview({
            "action_kind": "goal.update",
            "summary": f"Update goal ({key})",
            "context": {"kind": "goal", "goal_id": "goal-operation-fixture"},
            "normalized_parameters": {"goal_id": "goal-operation-fixture", "status": "active"},
            "idempotency_key": key,
        })
        return p

    # Prepare proposals covering every state in the matrix.
    p_preview_reject = make_lifecycle("wb-pr-reject")
    p_preview_defer = make_lifecycle("wb-pr-defer")
    p_preview_cancel = make_lifecycle("wb-pr-cancel")
    p_preview_apply = make_lifecycle("wb-pr-apply")

    p_failed_regen = make_lifecycle("wb-fail-regen")
    store.mark_failed(p_failed_regen["proposal_id"], error_code="canonical_failed", message="simulated failure")
    p_failed_defer = make_lifecycle("wb-fail-defer")
    store.mark_failed(p_failed_defer["proposal_id"], error_code="canonical_failed", message="simulated failure")
    p_failed_cancel = make_lifecycle("wb-fail-cancel")
    store.mark_failed(p_failed_cancel["proposal_id"], error_code="canonical_failed", message="simulated failure")

    p_gate_live = make_gated("wb-gate-live")
    p_gate_regen = make_gated("wb-gate-regen")
    store.mark_gated(p_gate_regen["proposal_id"], gate={"kind": "canonical_authority_required", "summary": "Use Goal config", "next_action": "Edit Goal config"})
    p_gate_reject = make_gated("wb-gate-reject")
    store.mark_gated(p_gate_reject["proposal_id"], gate={"kind": "canonical_authority_required", "summary": "Use Goal config", "next_action": "Edit Goal config"})
    p_gate_defer = make_gated("wb-gate-defer")
    store.mark_gated(p_gate_defer["proposal_id"], gate={"kind": "canonical_authority_required", "summary": "Use Goal config", "next_action": "Edit Goal config"})
    p_gate_cancel = make_gated("wb-gate-cancel")
    store.mark_gated(p_gate_cancel["proposal_id"], gate={"kind": "canonical_authority_required", "summary": "Use Goal config", "next_action": "Edit Goal config"})

    p_stale_live = make_lifecycle("wb-stale-live")
    store.apply(p_stale_live["proposal_id"], current_state_fingerprint="drifted-fp", receipt={"receipt_id": "rcpt-1", "outcome": "stopped", "projection_verified": True})

    op_req = make_op_request()
    op_req["idempotency_key"] = "wb-op-exec-1"
    p_op_exec = svc.preview(op_req)

    # Also prepare a preview_ready proposal that will become stale ON apply because we mutate the registry now!
    p_will_stale = make_lifecycle("wb-will-stale")
    reg_data = json.loads(svc.registry_path.read_text(encoding="utf-8"))
    reg_data["goals"][0]["title"] = "Mutated After Preview"
    svc.registry_path.write_text(json.dumps(reg_data), encoding="utf-8")

    # Recreate p_preview_apply AFTER mutation so its fingerprint is fresh!
    p_preview_apply_fresh = make_lifecycle("wb-pr-apply-fresh")

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    print(json.dumps({
        "port": server.server_port,
        "ids": {
            "preview_reject": p_preview_reject["proposal_id"],
            "preview_defer": p_preview_defer["proposal_id"],
            "preview_cancel": p_preview_cancel["proposal_id"],
            "preview_apply": p_preview_apply_fresh["proposal_id"],
            "failed_regen": p_failed_regen["proposal_id"],
            "failed_defer": p_failed_defer["proposal_id"],
            "failed_cancel": p_failed_cancel["proposal_id"],
            "gate_live": p_gate_live["proposal_id"],
            "gate_regen": p_gate_regen["proposal_id"],
            "gate_reject": p_gate_reject["proposal_id"],
            "gate_defer": p_gate_defer["proposal_id"],
            "gate_cancel": p_gate_cancel["proposal_id"],
            "stale_live": p_stale_live["proposal_id"],
            "will_stale": p_will_stale["proposal_id"],
            "op_exec": p_op_exec["proposal_id"],
        },
    }), flush=True)
    sys.stdin.readline()
    server.shutdown()
`;

  const isolatedHome = mkdtempSync(join(tmpdir(), 'loopx-core-contract-home-'));
  const child = spawn(pythonBin, ['-c', pyScript], {
    cwd: repoRoot,
    env: {
      ...process.env,
      HOME: isolatedHome,
      USERPROFILE: isolatedHome,
      XDG_CONFIG_HOME: join(isolatedHome, '.config'),
      XDG_DATA_HOME: join(isolatedHome, '.local', 'share'),
      LOOPX_RUNTIME_ROOT: join(isolatedHome, '.loopx'),
      PYTHONPATH: repoRoot,
      LOOPX_USAGE_PING: '0',
    },
    stdio: ['pipe', 'pipe', 'pipe'],
  });

  let stderrBuf = '';
  child.stderr.on('data', (chunk) => { stderrBuf += String(chunk); });

  const ready = await new Promise<{ port: number; ids: Record<string, string> }>((resolveReady, rejectReady) => {
    let stdoutBuf = '';
    const onData = (chunk: Buffer) => {
      stdoutBuf += chunk.toString('utf8');
      const nl = stdoutBuf.indexOf('\n');
      if (nl >= 0) {
        child.stdout.off('data', onData);
        try {
          resolveReady(JSON.parse(stdoutBuf.slice(0, nl)));
        } catch (err) {
          rejectReady(err);
        }
      }
    };
    child.stdout.on('data', onData);
    child.once('exit', (code) => {
      rejectReady(new Error(`ChatHTTPServer helper exited (${code}): ${stderrBuf}`));
    });
  });

  const coreBase = `http://127.0.0.1:${ready.port}`;
  const origFetch = globalThis.fetch;
  // Route `/api/loopx/*` directly to the real Python ChatHTTPServer with Origin header.
  globalThis.fetch = async (input, init) => {
    const rawUrl = String(input);
    const rewritten = rawUrl.startsWith('/api/loopx/') ? `${coreBase}${rawUrl.slice('/api/loopx'.length)}` : rawUrl;
    const headers = new Headers(init?.headers ?? {});
    headers.set('Origin', coreBase);
    return origFetch(rewritten, { ...init, headers });
  };

  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let renderer: ReactTestRenderer | undefined;

  const rawPost = async (path: string) => {
    const res = await origFetch(`${coreBase}${path}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Origin: coreBase },
      body: '{}',
    });
    return { status: res.status, body: (await res.json()) as Record<string, any> };
  };

  try {
    // 1. Verify forbidden transitions genuinely return HTTP 409 on real ChatHTTPServer!
    assert.equal((await rawPost(`/api/actions/${ready.ids.stale_live}/cancel`)).status, 409, 'real Core rejects stale/cancel with 409');
    assert.equal((await rawPost(`/api/actions/${ready.ids.failed_regen}/reject`)).status, 409, 'real Core rejects failed/reject with 409');
    assert.equal((await rawPost(`/api/actions/${ready.ids.op_exec}/apply`)).status, 409, 'real Core rejects operation.execute/apply with 409');
    assert.equal((await rawPost(`/api/actions/${ready.ids.op_exec}/reject`)).status, 409, 'real Core rejects operation.execute/reject with 409');
    assert.equal((await rawPost(`/api/actions/${ready.ids.op_exec}/defer`)).status, 409, 'real Core rejects operation.execute/defer with 409');
    assert.equal((await rawPost(`/api/actions/${ready.ids.op_exec}/regenerate`)).status, 409, 'real Core rejects operation.execute/regenerate with 409');

    // 2. Verify every state's UI-rendered actions execute with 0 HTTP 409 against real ChatHTTPServer!
    const runViaClient = async (proposalId: string, action: 'apply' | 'reject' | 'defer' | 'cancel' | 'regenerate') => {
      if (action === 'apply') return applyCoreAction('tok', proposalId);
      if (action === 'reject') return rejectCoreAction('tok', proposalId);
      if (action === 'defer') return deferCoreAction('tok', proposalId);
      if (action === 'cancel') return cancelCoreAction('tok', proposalId);
      return regenerateCoreAction('tok', proposalId);
    };

    // 2a. preview_ready: deriveCoreActionActions -> ['apply', 'reject', 'defer', 'cancel']
    const prSample = await getCoreAction('tok', ready.ids.preview_reject!);
    assert.deepEqual(deriveCoreActionActions(prSample), ['apply', 'reject', 'defer', 'cancel']);
    assert.equal((await runViaClient(ready.ids.preview_reject!, 'reject')).status, 'rejected');
    assert.equal((await runViaClient(ready.ids.preview_defer!, 'defer')).status, 'deferred');
    assert.equal((await runViaClient(ready.ids.preview_cancel!, 'cancel')).status, 'cancelled');

    // 2b. stale: deriveCoreActionActions -> ['regenerate', 'dismiss'] (NO cancel!)
    const staleProp = await getCoreAction('tok', ready.ids.stale_live!);
    assert.deepEqual(deriveCoreActionActions(staleProp), ['regenerate', 'dismiss']);
    const regenFromStale = await runViaClient(ready.ids.stale_live!, 'regenerate');
    assert.equal(regenFromStale.status, 'preview_ready');
    assert.equal(regenFromStale.regeneratedFrom, ready.ids.stale_live);

    const waitForCardAttr = async (attr: string, expected: string) => {
      const deadline = Date.now() + 3000;
      while (Date.now() < deadline) {
        await act(async () => {
          await tick();
          await new Promise((r) => setTimeout(r, 15));
        });
        const card = renderer!.root.findByProps({ 'data-card-kind': 'core_action_proposal' });
        if (card.props[attr] === expected) return;
      }
    };

    // 2c. Live 409 stale transition via CoreActionProposalCard -> transparently refreshes and applies in ONE click against real ChatHTTPServer!
    const willStale = await getCoreAction('tok', ready.ids.will_stale!);
    await act(async () => {
      renderer = create(createElement(CoreActionProposalCard, { proposal: willStale, token: 'tok', onChanged() {} }));
      await tick();
    });
    await act(async () => {
      renderer!.root.findByProps({ 'data-action': 'apply' }).props.onClick();
      await tick();
    });
    await waitForCardAttr('data-status', 'applied');
    const resolvedCard = renderer!.root.findByProps({ 'data-card-kind': 'core_action_proposal' });
    assert.equal(resolvedCard.props['data-status'], 'applied');
    assert.equal(resolvedCard.props['data-stale'], 'false');
    assert.notEqual(resolvedCard.props['data-proposal-id'], ready.ids.will_stale);
    await act(async () => renderer!.unmount());

    // 2d. failed: deriveCoreActionActions -> ['regenerate', 'defer', 'cancel'] (NO reject!)
    const failedProp = await getCoreAction('tok', ready.ids.failed_regen!);
    assert.deepEqual(deriveCoreActionActions(failedProp), ['regenerate', 'defer', 'cancel']);
    assert.equal((await runViaClient(ready.ids.failed_regen!, 'regenerate')).status, 'preview_ready');
    assert.equal((await runViaClient(ready.ids.failed_defer!, 'defer')).status, 'deferred');
    assert.equal((await runViaClient(ready.ids.failed_cancel!, 'cancel')).status, 'cancelled');

    // 2e. Live 409 protected_action -> CoreActionProposalCard refreshes to gated + displays Core gate guidance + offers valid actions!
    const gateLive = await getCoreAction('tok', ready.ids.gate_live!);
    await act(async () => {
      renderer = create(createElement(CoreActionProposalCard, { proposal: gateLive, token: 'tok', onChanged() {} }));
      await tick();
    });
    await act(async () => {
      renderer!.root.findByProps({ 'data-action': 'apply' }).props.onClick();
      await tick();
    });
    await waitForCardAttr('data-gated', 'true');
    const gatedCard = renderer!.root.findByProps({ 'data-card-kind': 'core_action_proposal' });
    assert.equal(gatedCard.props['data-gated'], 'true');
    assert.equal(gatedCard.props['data-status'], 'gated');
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'apply' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ 'data-action': 'regenerate' }).length, 1);
    assert.match(JSON.stringify(renderer!.toJSON()), /narrower canonical authority contract/);
    await act(async () => renderer!.unmount());

    // Verify all 4 actions rendered on gated non-operation proposals succeed (2xx) on real ChatHTTPServer!
    const gatedProp = await getCoreAction('tok', ready.ids.gate_regen!);
    assert.deepEqual(deriveCoreActionActions(gatedProp), ['regenerate', 'reject', 'defer', 'cancel']);
    assert.equal((await runViaClient(ready.ids.gate_regen!, 'regenerate')).status, 'preview_ready');
    assert.equal((await runViaClient(ready.ids.gate_reject!, 'reject')).status, 'rejected');
    assert.equal((await runViaClient(ready.ids.gate_defer!, 'defer')).status, 'deferred');
    assert.equal((await runViaClient(ready.ids.gate_cancel!, 'cancel')).status, 'cancelled');

    // 2f. operation.execute: deriveCoreActionActions -> ['cancel'] ONLY; clicking Cancel succeeds (200)!
    const opProp = await getCoreAction('tok', ready.ids.op_exec!);
    assert.deepEqual(deriveCoreActionActions(opProp), ['cancel']);
    assert.equal((await runViaClient(ready.ids.op_exec!, 'cancel')).status, 'cancelled');

    // 2g. Finally apply the fresh goal.lifecycle stop preview (last so it doesn't alter earlier lifecycle previews)!
    assert.equal((await runViaClient(ready.ids.preview_apply!, 'apply')).status, 'applied');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = origFetch;
    try { child.stdin.write('\n'); } catch { /* already closed */ }
    child.kill('SIGTERM');
    await new Promise<void>((r) => child.once('exit', () => r()));
    rmSync(isolatedHome, { recursive: true, force: true });
  }
});

test('rename validates before transport, retries stale once with a fresh preview and preserves Core failures', async () => {
  const saved = globalThis.fetch;
  const calls: string[] = [];
  const keys = new Set<string>();
  let failure = 409;
  const parameters = { goal_id: 'goal-1', title: 'New name' };
  globalThis.fetch = async (url, init) => {
    const path = String(url);
    calls.push(path);
    assert.equal(init?.method, 'POST');
    const body = JSON.parse(String(init?.body));
    const preview = path.endsWith('/preview');
    if (preview) {
      assert.equal(body.action_kind, 'goal.update');
      assert.deepEqual(body.context, { kind: 'goal', goal_id: 'goal-1' });
      assert.deepEqual(body.normalized_parameters, parameters);
      assert.ok(body.idempotency_key && body.summary);
      keys.add(body.idempotency_key);
    } else if (failure) {
      const status = failure;
      failure = 0;
      return Response.json({ error: 'Core refused', error_code: status === 409 ? 'action_stale' : 'denied' }, { status });
    }
    return Response.json({ proposal: rawProposal('goal.update', { normalized_parameters: parameters,
      status: preview ? 'preview_ready' : 'applied', proposal_id: 'prop-' + keys.size }) });
  };
  const save = () => renameGoal('test', 'goal-1', '  New name  ');
  try {
    for (const title of ['', '  ', 'a'.repeat(201)]) {
      await assert.rejects(renameGoal('test', 'goal-1', title), (e: unknown) => e instanceof ActionError && e.status === 400);
    }
    assert.equal(calls.length, 0);
    assert.deepEqual(await save(), { status: 'applied', title: 'New name' });
    assert.deepEqual(calls, ['preview', 'prop-1/apply', 'preview', 'prop-2/apply'].map(p => '/api/loopx/api/actions/' + p));
    for (const status of [403, 502]) {
      failure = status;
      await assert.rejects(save(), (e: unknown) => e instanceof ActionError && e.status === status && e.message === 'Core refused');
    }
    let attempts = 0;
    globalThis.fetch = async () => { attempts++; return Response.json({ error: 'Conflict' }, { status: 409 }); };
    await assert.rejects(save(), /Conflict/);
    assert.equal(attempts, 2);
  } finally { globalThis.fetch = saved; }
});

test('todo.create action receipts expose task session and turn identity without losing turn readback', () => {
  const proposal = parseCoreActionProposal(rawProposal('todo.create', {
    status: 'applied',
    receipt: {
      outcome: 'task_execution_started',
      resource_ids: { goal_id: 'goal-1', todo_id: 'todo-1', session_id: 'task-session-1', turn_id: 'turn-resource-1' },
    },
  }), { turn_id: 'turn-1', status: 'queued' });
  assert.equal(proposal.receiptOutcome, 'task_execution_started');
  assert.deepEqual(proposal.taskExecution, { todoId: 'todo-1', sessionId: 'task-session-1', turnId: 'turn-1' });
  assert.equal(proposal.turnStatus, 'queued');
});
