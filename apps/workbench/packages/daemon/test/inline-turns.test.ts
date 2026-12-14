import assert from 'node:assert/strict';
import { actionGate, coreTurns, mergeTurns, workbenchGate, workbenchTurn } from '../src/adapters/loopx/inline-turns.js';
import type { StewardTaskRecord } from '../src/steward-dispatch.js';

// The package's node:test sweep and Vitest exercise the same contract.
const { test } = process.env.VITEST ? await import('vitest') : await import('node:test');

test('slots are not tokens and unknown, partial and zero usage stay distinct', () => {
  const project = (quota?: object) => mergeTurns({ quota }, {}, undefined, [], []).budget;
  assert.equal(project().quotaAvailable, false);
  assert.deepEqual(project({ allowed_slots: 12, spent_slots: 7 }), {
    completedTodos: 0, totalTodos: 0, autoTurnCount: 0, coCreateRoundCount: 0, tokensUsed: null, tokenBudget: null,
    budgetRatio: null, stopConditions: [], quotaAvailable: true,
  });
  assert.equal(project({ tokens_used: 0, token_budget: 4 }).budgetRatio, 0);
  assert.equal(project({ tokens_used: 40 }).budgetRatio, null);
  assert.equal(project({ tokens_used: -1, token_budget: '100' }).tokensUsed, null);
});

test('runs exclude foreign or ungoverned rows and merge matching receipts once, preserving chronology', () => {
  const past = { turn_id: 'one', generated_at: '2026-03-02T04:00:00Z', goal_id: 'g', todo_id: 'todo',
    lifecycle_phase: 'verify', result_status: 'committed', run_id: 'run', evidence_summary: 'Accepted', tokens_used: 30 };
  const runs = [past, { ...past, run_id: 'earlier', turn_id: 'two', generated_at: '2026-03-02T10:00:00+08:00' },
    { ...past, turn_id: 'foreign', goal_id: 'other' }, { ...past, turn_id: undefined }];
  const auto = coreTurns({ id: 'g', latest_runs: runs }, {}, [
    { session: { session_id: 's' }, messages: [{ origin: 'native_loopx', role: 'user', turn_id: 'one', created_at: past.generated_at }] },
  ], []);
  const { turns } = mergeTurns({}, {}, undefined, auto, []);
  assert.deepEqual(turns.map(t => [t.turnNumber, t.runId]), [[1, 'earlier'], [2, 'run']]);
  assert.equal(turns[1].evidenceSummary, 'Accepted');
  assert.equal(turns[1].status, 'verified');
  assert.equal(turns[1].tokensUsed, 30);
});

test('local completed workbench tasks remain completed without a verification receipt', () => {
  const task = { id: 'synthetic-task', title: 'Synthetic task', status: 'completed', createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:01:00Z', settledAt: '2026-01-01T00:01:00Z' } as unknown as StewardTaskRecord;
  assert.equal(workbenchTurn(task, {} as never, null).status, 'completed');
});

test('gate reasons follow typed signals and the current turn even with misleading prompt text', () => {
  const title = 'permission_escalation money plan';
  const task = { id: 't', threadId: 'child', lastTurnId: 'now', status: 'running' } as StewardTaskRecord;
  const current = { threadId: 'child', turnId: 'now', approvalId: 'a', title };
  const pending = (kind: string, input = false) => workbenchGate(task, {
    listPendingApprovals: () => [{ ...current, turnId: 'old' }, ...(input ? [] : [{ ...current, kind }])],
    inputs: { listPending: () => [{ ...current, inputId: 'i', request: { kind, title, questions: [] } }] },
  } as never);
  assert.equal(pending('command')?.reasonCode, 'tool_approval');
  assert.equal(pending('permission_escalation')?.reasonCode, 'permission_escalation');
  assert.equal(pending('cwd_outside_goal_workspace')?.reasonCode, 'workspace_boundary');
  assert.equal(pending('plan', true)?.reasonCode, 'plan_confirmation');
  assert.equal(pending('question', true)?.reasonCode, 'user_decision');
  const proposal = { proposal_id: 'p', status: 'pending', context: { goal_id: 'g' }, summary: title };
  assert.equal(actionGate(proposal, 'g')?.reasonCode, 'user_decision');
  assert.equal(actionGate({ ...proposal, gate: { kind: 'permission_escalation' } }, 'g')?.reasonCode, 'permission_escalation');
  assert.equal(actionGate(proposal, 'other'), null);
});

test('read-only and missing one-shot options never manufacture a tool grant or deferral', () => {
  const task = { id: 't', threadId: 'child', lastTurnId: 'now', status: 'running' } as StewardTaskRecord;
  for (const readonly of [true, false]) for (const kind of ['allow_once', 'reject_once', 'allow_always']) {
    const gate = workbenchGate({ ...task, readonly }, { listPendingApprovals: () => [{
      threadId: 'child', turnId: 'now', approvalId: 'a', title: 'May I?', options: [{ kind }],
    }] } as never);
    assert.deepEqual(gate?.supportedActions, kind === 'reject_once' ? ['reject'] : kind === 'allow_once' && !readonly ? ['approve'] : []);
  }
  const proposal = { proposal_id: 'p', context: { goal_id: 'g' }, status: 'preview_ready', summary: 'Proceed?' };
  assert.deepEqual(actionGate({ ...proposal, supported_actions: ['apply'] }, 'g')?.supportedActions, ['approve']);
  assert.equal(actionGate({ ...proposal, stale: true }, 'g'), null);
  assert.equal(actionGate({ ...proposal, action_kind: 'operation.execute' }, 'g'), null);
});
