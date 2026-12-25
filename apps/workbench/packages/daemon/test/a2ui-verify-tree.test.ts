import assert from 'node:assert/strict';
import { test } from 'node:test';
import { projectSurfaceTrees } from '../src/a2ui-verify-tree.js';
import {
  CORE_ACTION_KINDS,
  parseCoreActionGate,
  sanitizeCoreActionParams,
} from '../src/adapters/loopx/core-actions.js';
import {
  CORE_ACTION_KINDS as INBOX_CORE_ACTION_KINDS,
  sanitizeCoreActionParams as inboxSanitizeCoreActionParams,
} from '../src/steward-inbox.js';

function rawTree(goalId: string, revision: number, passedCount: number) {
  return {
    schema_version: 'loopx_goal_acceptance_tree_v0',
    goal_id: goalId,
    revision,
    objective: `Goal ${goalId} rev ${revision}`,
    milestone_status: 'gates_verified',
    capability_profile: {
      active_tier: 'default_on',
      first_screen_mode: 'compact_gates',
      paired_abba_active: false,
      out_of_tree_seal_active: false,
      l4_stall_branching_active: false,
    },
    gates: Array.from({ length: passedCount }, (_, i) => ({
      id: `gate.${revision}.${i + 1}`,
      title: `Gate ${revision}.${i + 1}`,
      tier: 'default_on',
      verdict: 'passed',
      added_by: 'cold_start',
    })),
    metrics: [],
    pending_owner_gate: null,
  };
}

test('projectSurfaceTrees ignores foreign-goal primary tree instead of shadowing a valid observation tree', () => {
  const projected = projectSurfaceTrees('goal-a', {
    acceptanceRead: true,
    goal_acceptance_contract: { acceptance_tree: rawTree('goal-other', 9, 3) },
    acceptance: {
      goal_id: 'goal-a',
      goal_acceptance_contract: { acceptance_tree: rawTree('goal-a', 4, 2) },
    },
  });

  assert.equal(projected.acceptanceTree?.revision, 4);
  assert.equal(projected.acceptanceTree?.objective, 'Goal goal-a rev 4');
  assert.equal(projected.verifySummary.passedGates, 2);
  assert.equal(projected.verifySummary.totalGates, 2);
});

test('projectSurfaceTrees monotonically picks the higher-revision tree across contract and observation', () => {
  const newerObservation = projectSurfaceTrees('goal-a', {
    acceptanceRead: true,
    goal_acceptance_contract: { acceptance_tree: rawTree('goal-a', 3, 1) },
    acceptance: {
      goal_id: 'goal-a',
      goal_acceptance_contract: { acceptance_tree: rawTree('goal-a', 7, 2) },
    },
  });
  assert.equal(newerObservation.acceptanceTree?.revision, 7);
  assert.equal(newerObservation.verifySummary.passedGates, 2);

  const newerContract = projectSurfaceTrees('goal-a', {
    acceptanceRead: true,
    goal_acceptance_contract: { acceptance_tree: rawTree('goal-a', 8, 3) },
    acceptance: {
      goal_id: 'goal-a',
      goal_acceptance_contract: { acceptance_tree: rawTree('goal-a', 5, 1) },
    },
  });
  assert.equal(newerContract.acceptanceTree?.revision, 8);
  assert.equal(newerContract.verifySummary.passedGates, 3);
});

test('shared core-actions contract redacts camelCase & snake_case secrets while preserving safe keys and trimming blank gate.kind', () => {
  assert.equal(INBOX_CORE_ACTION_KINDS, CORE_ACTION_KINDS);
  assert.equal(inboxSanitizeCoreActionParams, sanitizeCoreActionParams);

  const sanitized = sanitizeCoreActionParams({
    pr_number: 12480,
    api_key: 'sk-1',
    auth_token: 'tok-1',
    accessToken: 'tok-2',
    clientSecret: 'sec-1',
    userPassword: 'pw-1',
    privateKey: 'pk-1',
    sessionCookie: 'ck-1',
    bearerAuth: 'ba-1',
    tokenBudget: 8000,
    maxTokens: 32000,
    author: 'maintainer',
    nested: { refreshToken: 'rt-1', keep: true },
  });
  assert.deepEqual(sanitized, {
    pr_number: 12480,
    tokenBudget: 8000,
    maxTokens: 32000,
    author: 'maintainer',
    nested: { keep: true },
  });

  assert.deepEqual(parseCoreActionGate({ kind: '   ', summary: 'Need approval', next_action: '  ' }), {
    kind: 'protected_action',
    summary: 'Need approval',
    nextAction: null,
  });
});
