import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { GoalGovernance } from '../src/components/GoalGovernance';
import {
  parseAmendmentView,
  parseDirectionView,
  parseGoalObjectiveRevision,
  parseSavedAmendmentRequest,
  parseSavedDirectionRequest,
  pickObjectiveProposals,
} from '../src/loopx/governance';
import { goalOverviewHash, goalOverviewRequest, legacyGoalRoute } from '../src/loopx/goal-navigation';
import { t } from '../src/i18n';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>((resolve) => setImmediate(resolve));

function createMockStorage() {
  const map = new Map<string, string>();
  return {
    getItem: (k: string) => map.get(k) ?? null,
    setItem: (k: string, v: string) => {
      map.set(k, v);
    },
    removeItem: (k: string) => {
      map.delete(k);
    },
    clear: () => {
      map.clear();
    },
  };
}

const VALID_DIGEST = 'a'.repeat(64);

function sampleAcceptancePayload(goalId = 'g1') {
  return {
    ok: true,
    goal_id: goalId,
    provider_revision: 'rev-10',
    goal_acceptance_contract: {
      goal_objective: {
        revision: 2,
        objective: 'Ship governed workbench surface',
        reason: 'Consolidate legacy dashboard governance',
        original_objective: 'Initial milestone objective',
        peer_adoption: [
          { agent_id: 'builder-a', current: true },
          { agent_id: 'reviewer-b', current: false },
        ],
      },
    },
  };
}

function sampleDirectionPayload(goalId = 'g1', agentId = 'builder-a') {
  return {
    schema_version: 'goal_direction_result_v0',
    ok: true,
    status: 'loaded',
    goal_ref: { goal_id: goalId, goal_instance_id: 'inst-1' },
    provider_revision: 'rev-20',
    enabled: true,
    authority_digest: VALID_DIGEST,
    registered_agents: ['builder-a', 'reviewer-b'],
    projection: {
      baseline_digest: VALID_DIGEST,
      direction_state: agentId === 'builder-a' ? 'current' : 're_evaluation_required',
      reason_codes: [],
      items: [
        {
          material_id: 'roadmap-doc',
          required: true,
          required_revision: 'sha256:1111',
          observed_revision: agentId === 'builder-a' ? 'sha256:1111' : 'sha256:0000',
          state: agentId === 'builder-a' ? 'current' : 'stale',
          reason_codes: [],
          receipt_ref: agentId === 'builder-a' ? 'receipt-1' : null,
        },
      ],
    },
    authority_registry: {
      project_materials: {
        'roadmap-doc': { id: 'roadmap-doc', revision: 'sha256:1111', boundary: 'public_safe' },
      },
      goal_direction_requirements: [
        { requirement_id: 'req-1', material_id: 'roadmap-doc', purpose: 'Roadmap anchor', required: true },
      ],
    },
    vision_gap: null,
    acceptance_basis: {
      contract_revision: 3,
      contract_digest: VALID_DIGEST,
      acceptance_assessed: false,
      result: 'not_assessed',
    },
    execution_authority_granted: false,
    acceptance_assessed: false,
  };
}

function sampleAmendmentPayload(goalId = 'g1', frozen = true) {
  return {
    schema_version: 'goal_amendment_result_v0',
    ok: true,
    status: 'loaded',
    goal_ref: { goal_id: goalId, goal_instance_id: 'inst-1' },
    provider_revision: 'rev-30',
    work_digest: 'b'.repeat(64),
    current_lifetime: true,
    source_commitments: {
      objective: 'Ship governed workbench surface',
      non_goals: ['Rewrite core daemon'],
      acceptance: ['All unit and browser checks pass'],
      stop_condition: 'All Track B slices merged',
    },
    execution_authority_granted: false,
    mutation_readiness: { kind: 'admit' },
    intent: frozen
      ? {
          goal_ref: { goal_id: goalId, goal_instance_id: 'inst-1' },
          goal_revision: 4,
          intent_digest: VALID_DIGEST,
          root_intent: {
            permission_scope: { write_scopes: ['apps/workbench/**'], capabilities: ['shell'] },
            objective: 'Ship governed workbench surface',
            non_goals: ['Rewrite core daemon'],
            acceptance: ['All unit and browser checks pass'],
            stop_conditions: ['All Track B slices merged'],
            terminal_conditions: ['Zero unresolved review findings'],
          },
          policy: {
            eligible_agents: ['builder-a'],
            templates: [
              {
                id: 'owner-work',
                digest: 'c'.repeat(64),
                todo: {
                  text: 'Absorb governance editor',
                  action_kind: 'implement',
                  target_key: 'workbench:governance',
                  required_write_scopes: ['apps/workbench/**'],
                  required_capabilities: ['shell'],
                },
              },
            ],
            max_created_todos: 4,
          },
          created_todo_ids: ['todo-1'],
          proposals: [
            {
              proposal_id: 'prop-1',
              proposer_agent_id: 'builder-a',
              template_id: 'owner-work',
              base_goal_revision: 4,
              replan_obligation_id: 'obl-1',
            },
          ],
        }
      : null,
    peer_adoption: [
      { agent_id: 'builder-a', based_on_goal_revision: frozen ? 4 : null, current: frozen },
      { agent_id: 'reviewer-b', based_on_goal_revision: null, current: false },
    ],
    replan_observations: frozen
      ? [{ obligation_id: 'obl-1', agent_id: 'builder-a', state: 'settled' }]
      : [],
  };
}

test('governance deep-link routes parse and round-trip cleanly', () => {
  assert.deepEqual(legacyGoalRoute('#/goals/g1/governance'), { goalId: 'g1', section: 'governance' });
  const hash = goalOverviewHash('g1', 'governance');
  assert.equal(hash, '#/steward?goal=g1&section=governance');
  assert.deepEqual(goalOverviewRequest(hash), { goalId: 'g1', section: 'governance' });
});

test('pure governance parsers validate strict authority flags and reject malformed payloads', () => {
  const obj = parseGoalObjectiveRevision(sampleAcceptancePayload('g1'));
  assert.equal(obj?.revision, 2);
  assert.equal(obj?.peerAdoption.length, 2);
  assert.equal(parseGoalObjectiveRevision({}), null);

  const picked = pickObjectiveProposals(
    [
      {
        proposal_id: 'p1',
        action_kind: 'goal.update',
        status: 'preview_ready',
        created_at: '2026-12-07T09:00:00Z',
        normalized_parameters: { goal_id: 'g1', objective: 'New obj', reason: 'Scope shift' },
      },
      {
        proposal_id: 'p-wrong-goal',
        action_kind: 'goal.update',
        status: 'preview_ready',
        normalized_parameters: { goal_id: 'g2', objective: 'Other', reason: 'Nope' },
      },
      {
        proposal_id: 'p-applied',
        action_kind: 'goal.update',
        status: 'applied',
        normalized_parameters: { goal_id: 'g1', objective: 'Done', reason: 'Done' },
      },
    ],
    'g1',
  );
  assert.equal(picked.length, 1);
  assert.equal(picked[0]!.proposalId, 'p1');

  const dir = parseDirectionView(sampleDirectionPayload('g1'));
  assert.equal(dir?.enabled, true);
  assert.equal(dir?.acceptanceContractRevision, 3);
  assert.equal(parseDirectionView({ ...sampleDirectionPayload('g1'), execution_authority_granted: true }), null);
  assert.equal(parseDirectionView({ ...sampleDirectionPayload('g1'), acceptance_assessed: true }), null);

  const amend = parseAmendmentView(sampleAmendmentPayload('g1', true));
  assert.equal(amend?.intent?.goalRevision, 4);
  assert.equal(amend?.intent?.createdTodoCount, 1);
  assert.equal(parseAmendmentView({ ...sampleAmendmentPayload('g1', true), execution_authority_granted: true }), null);

  assert.equal(parseSavedDirectionRequest({ attempted: false, request: { goal_id: 'other' } }, 'g1'), null);
  assert.equal(
    parseSavedAmendmentRequest({ attempted: false, request: { goal_id: 'g1', preview_digest: 'not-sha256' } }, 'g1'),
    null,
  );
});

test('GoalGovernance renders all three readback panels, switches direction agent, and applies objective revision', async () => {
  const savedFetch = globalThis.fetch;
  const savedStorage = globalThis.sessionStorage;
  (globalThis as unknown as { sessionStorage: ReturnType<typeof createMockStorage> }).sessionStorage = createMockStorage();

  const calls: Array<{ url: string; method: string; body?: string }> = [];
  let applied = false;
  let changedCount = 0;

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const body = typeof init?.body === 'string' ? init.body : undefined;
    calls.push({ url, method, body });

    if (url.includes('/api/chat/goal-acceptance')) {
      const payload = sampleAcceptancePayload('g1');
      if (applied) {
        payload.goal_acceptance_contract.goal_objective.revision = 3;
        payload.goal_acceptance_contract.goal_objective.objective = 'Adopted revised objective';
      }
      return Response.json(payload);
    }
    if (url.includes('/api/actions/p-obj-1/apply') && method === 'POST') {
      applied = true;
      return Response.json({ proposal: { proposal_id: 'p-obj-1', status: 'applied' } });
    }
    if (url.includes('/api/actions?goal_id=g1')) {
      return Response.json({
        proposals: applied
          ? []
          : [
              {
                proposal_id: 'p-obj-1',
                action_kind: 'goal.update',
                status: 'preview_ready',
                created_at: '2026-12-07T09:00:00Z',
                normalized_parameters: {
                  goal_id: 'g1',
                  objective: 'Adopted revised objective',
                  reason: 'Material roadmap shift',
                },
              },
            ],
      });
    }
    if (url.includes('/api/chat/goal-direction')) {
      const parsed = new URL(url, 'http://127.0.0.1');
      const reqAgent = parsed.searchParams.get('agent_id') ?? 'builder-a';
      return Response.json(sampleDirectionPayload('g1', reqAgent));
    }
    if (url.includes('/api/chat/goal-amendment')) {
      return Response.json(sampleAmendmentPayload('g1', true));
    }
    return Response.json({ error: 'not found' }, { status: 404 });
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(
        React.createElement(GoalGovernance, {
          token: 'tok-test',
          goalId: 'g1',
          readOnly: false,
          onChanged: () => {
            changedCount++;
          },
        }),
      );
      await tick();
      await tick();
    });

    const jsonText = JSON.stringify(renderer!.toJSON());
    assert.match(jsonText, /Ship governed workbench surface/);
    assert.match(jsonText, /roadmap-doc/);
    assert.match(jsonText, /Absorb governance editor/);

    // Switch direction agent to reviewer-b -> shows re-evaluation required / stale
    const select = renderer!.root.findByType('select');
    await act(async () => {
      select.props.onChange({ target: { value: 'reviewer-b' } });
      await tick();
      await tick();
    });
    assert.ok(calls.some((c) => c.url.includes('agent_id=reviewer-b')));
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.governance.direction.stateReevaluate')));

    // Apply pending objective revision proposal
    const applyBtn = renderer!.root.findAll(
      (node) => node.type === 'button' && node.children.includes(t('loopx.governance.objective.apply')),
    )[0]!;
    await act(async () => {
      applyBtn.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(applied, true);
    assert.equal(changedCount, 1);
    assert.match(JSON.stringify(renderer!.toJSON()), /Adopted revised objective/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
    (globalThis as unknown as { sessionStorage: Storage }).sessionStorage = savedStorage;
  }
});

test('GoalGovernance readOnly mode hides mutation controls while keeping full governance readback', async () => {
  const savedFetch = globalThis.fetch;
  const savedStorage = globalThis.sessionStorage;
  (globalThis as unknown as { sessionStorage: ReturnType<typeof createMockStorage> }).sessionStorage = createMockStorage();

  globalThis.fetch = async (input) => {
    const url = String(input);
    if (url.includes('/api/chat/goal-acceptance')) return Response.json(sampleAcceptancePayload('g1'));
    if (url.includes('/api/actions')) return Response.json({ proposals: [] });
    if (url.includes('/api/chat/goal-direction')) return Response.json(sampleDirectionPayload('g1'));
    if (url.includes('/api/chat/goal-amendment')) return Response.json(sampleAmendmentPayload('g1', false));
    return Response.json({ error: 'not found' }, { status: 404 });
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalGovernance, { token: 'tok-test', goalId: 'g1', readOnly: true }));
      await tick();
      await tick();
    });
    const text = JSON.stringify(renderer!.toJSON());
    assert.match(text, /Ship governed workbench surface/);
    assert.doesNotMatch(text, new RegExp(t('loopx.governance.objective.reviseToggle')));
    assert.doesNotMatch(text, new RegExp(t('loopx.governance.direction.configureToggle')));
    assert.doesNotMatch(text, new RegExp(t('loopx.governance.amendment.setupToggle')));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
    (globalThis as unknown as { sessionStorage: Storage }).sessionStorage = savedStorage;
  }
});

test('Direction mutation preview -> apply and receipt recovery preserve exact operation identity', async () => {
  const savedFetch = globalThis.fetch;
  const savedStorage = globalThis.sessionStorage;
  const storage = createMockStorage();
  (globalThis as unknown as { sessionStorage: typeof storage }).sessionStorage = storage;

  let failApplyOnce = true;
  let lastOpId = '';

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url.includes('/api/chat/goal-acceptance')) return Response.json(sampleAcceptancePayload('g1'));
    if (url.includes('/api/actions')) return Response.json({ proposals: [] });
    if (url.includes('/api/chat/goal-amendment')) return Response.json(sampleAmendmentPayload('g1', true));
    if (url.includes('/api/chat/goal-direction') && method === 'POST') {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      lastOpId = String(body.operation_id ?? '');
      if (body.execute === false) {
        return Response.json({
          ok: true,
          status: 'preview_ready',
          authority_digest: VALID_DIGEST,
          reviewed_request_sha256: 'd'.repeat(64),
          execution_authority_granted: false,
          acceptance_assessed: false,
        });
      }
      if (failApplyOnce) {
        failApplyOnce = false;
        return Response.json({ error: 'gateway timeout' }, { status: 504 });
      }
      return Response.json({
        ok: true,
        status: 'applied',
        authority_digest: VALID_DIGEST,
        execution_authority_granted: false,
        acceptance_assessed: false,
      });
    }
    if (url.includes('/api/chat/goal-direction') && url.includes('operation_id=')) {
      return Response.json({
        ok: true,
        status: 'found',
        historical_only: true,
        receipts: [
          {
            operation_id: lastOpId,
            request_sha256: 'd'.repeat(64),
            result: {
              goal_ref: { goal_id: 'g1', goal_instance_id: 'inst-1' },
              authority_digest: VALID_DIGEST,
              agent_id: null,
            },
          },
        ],
      });
    }
    if (url.includes('/api/chat/goal-direction')) return Response.json(sampleDirectionPayload('g1'));
    return Response.json({ error: 'not found' }, { status: 404 });
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalGovernance, { token: 'tok-test', goalId: 'g1', readOnly: false }));
      await tick();
      await tick();
    });

    // Click Disable direction -> enters preview confirmation state
    const disableBtn = renderer!.root.findAll(
      (node) => node.type === 'button' && node.children.includes(t('loopx.governance.direction.disable')),
    )[0]!;
    await act(async () => {
      disableBtn.props.onClick();
      await tick();
    });

    // Click Apply declaration -> 504 timeout -> retains operation in sessionStorage and offers Read original receipt
    const applyBtn = renderer!.root.findAll(
      (node) => node.type === 'button' && node.children.includes(t('loopx.governance.direction.apply')),
    )[0]!;
    await act(async () => {
      applyBtn.props.onClick();
      await tick();
    });
    assert.ok(storage.getItem('loopx-direction:g1')?.includes('"attempted":true'));

    // Click Read original receipt -> confirms exact receipt and clears pending state
    const receiptBtn = renderer!.root.findAll(
      (node) => node.type === 'button' && node.children.includes(t('loopx.governance.readReceipt')),
    )[0]!;
    await act(async () => {
      receiptBtn.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(storage.getItem('loopx-direction:g1'), null);
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
    (globalThis as unknown as { sessionStorage: Storage }).sessionStorage = savedStorage;
  }
});

test('Amendment freeze aborts without sending request when sessionStorage quota fails, preserving preview and recoverable error', async () => {
  const savedFetch = globalThis.fetch;
  const savedStorage = globalThis.sessionStorage;
  const backing = createMockStorage();
  let failStorageWrite = false;
  const storage = {
    getItem: (k: string) => backing.getItem(k),
    setItem: (k: string, v: string) => {
      if (failStorageWrite) {
        const err = new Error('QuotaExceededError');
        err.name = 'QuotaExceededError';
        throw err;
      }
      backing.setItem(k, v);
    },
    removeItem: (k: string) => backing.removeItem(k),
    clear: () => backing.clear(),
  };
  (globalThis as unknown as { sessionStorage: typeof storage }).sessionStorage = storage;

  const amendmentPosts: Array<{ execute: boolean; operation_id: string }> = [];
  let frozen = false;

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url.includes('/api/chat/goal-acceptance')) return Response.json(sampleAcceptancePayload('g1'));
    if (url.includes('/api/actions')) return Response.json({ proposals: [] });
    if (url.includes('/api/chat/goal-direction')) return Response.json(sampleDirectionPayload('g1'));
    if (url.includes('/api/chat/goal-amendment') && method === 'POST') {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      amendmentPosts.push({ execute: Boolean(body.execute), operation_id: String(body.operation_id ?? '') });
      if (body.execute === true) frozen = true;
      return Response.json({
        schema_version: 'goal_amendment_result_v0',
        ok: true,
        status: body.execute ? 'committed' : 'preview_ready',
        intent_digest: VALID_DIGEST,
        execution_authority_granted: false,
      });
    }
    if (url.includes('/api/chat/goal-amendment')) return Response.json(sampleAmendmentPayload('g1', frozen));
    return Response.json({ error: 'not found' }, { status: 404 });
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalGovernance, { token: 'tok-test', goalId: 'g1', readOnly: false }));
      await tick();
      await tick();
    });

    // Step 1: Preview succeeds and persists attempted: false
    const reviewBtn = renderer!.root.find(
      (node) => node.type === 'button' && node.children.includes(t('loopx.governance.amendment.review')),
    );
    await act(async () => {
      reviewBtn.props.onClick();
      await tick();
    });
    assert.equal(amendmentPosts.length, 1);
    assert.equal(amendmentPosts[0]!.execute, false);
    assert.ok(backing.getItem('loopx-root-intent:g1')?.includes('"attempted":false'));

    // Step 2: Simulate sessionStorage quota exhaustion before Freeze -> request must NOT be sent
    failStorageWrite = true;
    const freezeBtn = renderer!.root.find(
      (node) => node.type === 'button' && node.children.includes(t('loopx.governance.amendment.freeze')),
    );
    await act(async () => {
      freezeBtn.props.onClick();
      await tick();
    });
    assert.equal(amendmentPosts.length, 1, 'must not send execute=true POST when sessionStorage persistence fails');
    assert.equal(frozen, false);
    assert.ok(backing.getItem('loopx-root-intent:g1')?.includes('"attempted":false'));

    // Preview is preserved and clear recoverable error is displayed
    const alerts = renderer!.root.findAllByProps({ role: 'alert' });
    assert.equal(alerts.length, 1);
    assert.match(JSON.stringify(alerts[0]!.children), new RegExp(t('loopx.governance.storageUnavailable')));
    assert.equal(
      renderer!.root.findAll(
        (node) => node.type === 'button' && node.children.includes(t('loopx.governance.amendment.freeze')),
      ).length,
      1,
      'preview and freeze action must remain preserved',
    );
    assert.equal(
      renderer!.root.findAll(
        (node) => node.type === 'button' && node.children.includes(t('loopx.governance.editDraft')),
      ).length,
      1,
      'edit draft remains available because no submit was sent',
    );

    // Step 3: Free storage and retry Freeze -> now succeeds cleanly with the same preview operation_id
    failStorageWrite = false;
    const retryFreezeBtn = renderer!.root.find(
      (node) => node.type === 'button' && node.children.includes(t('loopx.governance.amendment.freeze')),
    );
    await act(async () => {
      retryFreezeBtn.props.onClick();
      await tick();
      await tick();
    });
    assert.equal(amendmentPosts.length, 2);
    assert.equal(amendmentPosts[1]!.execute, true);
    assert.equal(amendmentPosts[1]!.operation_id, amendmentPosts[0]!.operation_id);
    assert.equal(backing.getItem('loopx-root-intent:g1'), null);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
    (globalThis as unknown as { sessionStorage: Storage }).sessionStorage = savedStorage;
  }
});

test('Amendment freeze persists attempted before send and keeps original receipt recovery entry across reload after ambiguous response', async () => {
  const savedFetch = globalThis.fetch;
  const savedStorage = globalThis.sessionStorage;
  const storage = createMockStorage();
  (globalThis as unknown as { sessionStorage: typeof storage }).sessionStorage = storage;

  let opId = '';
  let receiptQueryUrl = '';
  let frozen = false;

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url.includes('/api/chat/goal-acceptance')) return Response.json(sampleAcceptancePayload('g1'));
    if (url.includes('/api/actions')) return Response.json({ proposals: [] });
    if (url.includes('/api/chat/goal-direction')) return Response.json(sampleDirectionPayload('g1'));
    if (url.includes('/api/chat/goal-amendment') && method === 'POST') {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      opId = String(body.operation_id ?? '');
      if (body.execute === false) {
        return Response.json({
          schema_version: 'goal_amendment_result_v0',
          ok: true,
          status: 'preview_ready',
          intent_digest: VALID_DIGEST,
          execution_authority_granted: false,
        });
      }
      // Simulate server commit followed by lost/ambiguous HTTP response
      frozen = true;
      throw new Error('Failed to fetch');
    }
    if (url.includes('/api/chat/goal-amendment') && url.includes('operation_id=')) {
      receiptQueryUrl = url;
      return Response.json({
        schema_version: 'goal_amendment_result_v0',
        ok: true,
        status: 'found',
        historical_only: true,
        execution_authority_granted: false,
        receipts: [
          {
            operation_id: opId,
            result: {
              goal_ref: { goal_id: 'g1', goal_instance_id: 'inst-1' },
              intent_digest: VALID_DIGEST,
            },
          },
        ],
      });
    }
    // Before receipt confirmation, server view readback may still show non-frozen or stale basis on reload
    if (url.includes('/api/chat/goal-amendment')) {
      return Response.json(sampleAmendmentPayload('g1', frozen && receiptQueryUrl !== ''));
    }
    return Response.json({ error: 'not found' }, { status: 404 });
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalGovernance, { token: 'tok-test', goalId: 'g1', readOnly: false }));
      await tick();
      await tick();
    });

    // 1. Preview succeeds
    const reviewBtn = renderer!.root.find(
      (node) => node.type === 'button' && node.children.includes(t('loopx.governance.amendment.review')),
    );
    await act(async () => {
      reviewBtn.props.onClick();
      await tick();
    });
    assert.ok(opId.startsWith('root:'));

    // 2. Freeze persists attempted: true before sending, then receives lost/ambiguous response
    const freezeBtn = renderer!.root.find(
      (node) => node.type === 'button' && node.children.includes(t('loopx.governance.amendment.freeze')),
    );
    await act(async () => {
      freezeBtn.props.onClick();
      await tick();
    });
    const savedBeforeReload = JSON.parse(storage.getItem('loopx-root-intent:g1') ?? '{}') as {
      attempted?: boolean;
      request?: { operation_id?: string; goal_instance_id?: string };
    };
    assert.equal(savedBeforeReload.attempted, true);
    assert.equal(savedBeforeReload.request?.operation_id, opId);
    assert.equal(savedBeforeReload.request?.goal_instance_id, 'inst-1');

    // 3. Reload (unmount + fresh mount with same sessionStorage) -> original receipt recovery entry remains available
    await act(async () => renderer!.unmount());
    await act(async () => {
      renderer = create(React.createElement(GoalGovernance, { token: 'tok-test', goalId: 'g1', readOnly: false }));
      await tick();
      await tick();
    });

    const receiptBtn = renderer!.root.find(
      (node) => node.type === 'button' && node.children.includes(t('loopx.governance.readReceipt')),
    );
    assert.ok(receiptBtn, 'Read original receipt entry must remain visible after reload');
    assert.equal(
      renderer!.root.findAll(
        (node) => node.type === 'button' && node.children.includes(t('loopx.governance.retryOriginal')),
      ).length,
      1,
    );

    // 4. Read original receipt queries with exact original operation_id and goal_instance_id and clears pending entry
    await act(async () => {
      receiptBtn.props.onClick();
      await tick();
      await tick();
    });
    const parsedQuery = new URL(receiptQueryUrl, 'http://127.0.0.1').searchParams;
    assert.equal(parsedQuery.get('goal_id'), 'g1');
    assert.equal(parsedQuery.get('goal_instance_id'), 'inst-1');
    assert.equal(parsedQuery.get('operation_id'), opId);
    assert.equal(storage.getItem('loopx-root-intent:g1'), null);
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
    (globalThis as unknown as { sessionStorage: Storage }).sessionStorage = savedStorage;
  }
});

test('Direction apply aborts without sending request or wiping view when sessionStorage quota fails', async () => {
  const savedFetch = globalThis.fetch;
  const savedStorage = globalThis.sessionStorage;
  const backing = createMockStorage();
  let failStorageWrite = false;
  const storage = {
    getItem: (k: string) => backing.getItem(k),
    setItem: (k: string, v: string) => {
      if (failStorageWrite) throw new Error('QuotaExceededError');
      backing.setItem(k, v);
    },
    removeItem: (k: string) => backing.removeItem(k),
    clear: () => backing.clear(),
  };
  (globalThis as unknown as { sessionStorage: typeof storage }).sessionStorage = storage;

  const directionPosts: boolean[] = [];

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url.includes('/api/chat/goal-acceptance')) return Response.json(sampleAcceptancePayload('g1'));
    if (url.includes('/api/actions')) return Response.json({ proposals: [] });
    if (url.includes('/api/chat/goal-amendment')) return Response.json(sampleAmendmentPayload('g1', true));
    if (url.includes('/api/chat/goal-direction') && method === 'POST') {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      directionPosts.push(Boolean(body.execute));
      return Response.json({
        ok: true,
        status: 'preview_ready',
        authority_digest: VALID_DIGEST,
        reviewed_request_sha256: 'd'.repeat(64),
        execution_authority_granted: false,
        acceptance_assessed: false,
      });
    }
    if (url.includes('/api/chat/goal-direction')) return Response.json(sampleDirectionPayload('g1'));
    return Response.json({ error: 'not found' }, { status: 404 });
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalGovernance, { token: 'tok-test', goalId: 'g1', readOnly: false }));
      await tick();
      await tick();
    });

    const disableBtn = renderer!.root.find(
      (node) => node.type === 'button' && node.children.includes(t('loopx.governance.direction.disable')),
    );
    await act(async () => {
      disableBtn.props.onClick();
      await tick();
    });
    assert.deepEqual(directionPosts, [false]);

    failStorageWrite = true;
    const applyBtn = renderer!.root.find(
      (node) => node.type === 'button' && node.children.includes(t('loopx.governance.direction.apply')),
    );
    await act(async () => {
      applyBtn.props.onClick();
      await tick();
    });
    assert.deepEqual(directionPosts, [false], 'must not send apply POST when storage write fails');
    const json = JSON.stringify(renderer!.toJSON());
    assert.match(json, /roadmap-doc/, 'direction readback view stays intact when no request was sent');
    assert.match(json, new RegExp(t('loopx.governance.storageUnavailable')));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
    (globalThis as unknown as { sessionStorage: Storage }).sessionStorage = savedStorage;
  }
});
