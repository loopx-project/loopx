import { randomUUID } from 'node:crypto';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { LoopxBindings } from '../src/adapters/loopx/binding.js';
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
    lifecycle_phase: 'verify', result_status: 'verified', run_id: 'run', evidence_summary: 'Accepted', tokens_used: 30 };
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

function nativeResult(kind: string) {
  const effect = 'effect';
  const receipts = ['validation', 'durable_writeback', 'quota_spend'].map(step_kind =>
    ({ step_kind, effect_id: effect, status: 'committed' }));
  return {
    schema_version: 'loopx_turn_execution_v0', ok: true, result_kind: kind, status: 'committed',
    receipt: { schema_version: 'loopx_turn_receipt_validation_v0', ok: true, result_kind: kind,
      status: 'committed', turn_key: 'key', settlement_effect_id: effect,
      lineage: { goal_id: 'g', agent_id: 'writer', todo_id: kind === 'replan_required' ? '' : 'todo' } },
    validation: { ok: true }, resume_turn_key: 'key', scheduler: { completed: true },
    settlement_result: { ok: true, receipts }, effects: { state_written: true, quota_spent: true },
    todo_completion: { todo_id: 'todo', continuation: 'active_goal' },
  };
}

function projectResult(response: object, run?: object, status = 'completed') {
  const session = { session_id: 'thread', managed_agent_id: 'writer', goal_id: 'g' };
  const turn = { turn_id: 't', turn_instance_id: 'instance', origin: 'native_loopx',
    created_at: '2026-03-02T04:00:00Z', status, response: { native_loopx: response } };
  const latest_runs = run ? [{ turn_instance_id: 'instance', run_id: 'r', ...run }] : [];
  const items = coreTurns({ id: 'g', latest_runs }, {}, [{ session, turns: [turn] }], []);
  assert.equal(items.length, 1);
  return items[0];
}

test('committed decisions retain their kind across overlapping run summaries', () => {
  for (const kind of ['repair_required', 'replan_required']) {
    const result = nativeResult(kind);
    assert.equal(projectResult(result).status, kind);
    for (const result_status of ['committed', 'passed', 'verified']) {
      const item = projectResult(result, { result_status, tokens_used: 24 });
      assert.equal(item.status, kind);
      assert.equal(item.tokensUsed, 24);
    }
    assert.equal(projectResult(result, { result_status: 'failed' }).status, 'failed');
    assert.equal(projectResult(result, undefined, 'cancelled').status, 'cancelled');
  }
  assert.equal(projectResult(nativeResult('wait'), { result_status: 'verified' }).status, 'idle');
  assert.equal(projectResult(nativeResult('user_action_required')).status, 'needs_user');
  assert.equal(projectResult(nativeResult('host_failure')).status, 'failed');
});

test('only matching validated work with durable settlement can be verified', () => {
  const work = nativeResult('validated_progress');
  const completion = nativeResult('validated_completion');
  assert.equal(projectResult(work, { result_status: 'committed' }).status, 'verified');
  assert.equal(projectResult(completion).status, 'verified');
  assert.equal(projectResult(work, undefined, 'failed').status, 'failed');
  const replay = { ...work, replayed: true, dry_run: false, quota_slot_spend_count: 1,
    effects: { host_invoked: false, state_written: false, quota_spent: false } };
  assert.equal(projectResult(replay).status, 'verified');
  assert.equal(projectResult({}, { result_status: 'committed' }).status, 'idle');
  for (const bad of [
    { ...replay, quota_slot_spend_count: 0 }, { ...work, dry_run: true },
    { status: 'committed' }, { ...work, ok: false }, { ...work, validation: { ok: false } },
    { ...work, result_kind: 'unknown' }, { ...work, receipt: undefined },
    { ...work, receipt: { ...work.receipt, ok: false } }, { ...work, resume_turn_key: 'different' },
    { ...work, receipt: { ...work.receipt, result_kind: 'repair_required' } },
    { ...work, receipt: { ...work.receipt, status: 'stopped' } },
    { ...work, receipt: { ...work.receipt, lineage: { ...work.receipt.lineage, agent_id: 'other' } } },
    { ...work, settlement_result: { ok: true, receipts: work.settlement_result.receipts.slice(0, 2) } },
    { ...work, scheduler: { completed: false } }, { ...completion, todo_completion: undefined },
  ]) {
    assert.notEqual(projectResult(bad).status, 'verified');
    assert.notEqual(projectResult(bad, { result_status: 'verified' }).status, 'verified');
  }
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

function interruptedProgress() {
  const session = { session_id: 'thread', managed_agent_id: 'writer', goal_id: 'g', goal_instance_id: 'edition',
    session_mode: 'managed_runtime', channel_id: 'agent.writer', status: 'ready' };
  const request = { turn_id: 't', origin: 'native_loopx', role: 'user', created_at: '2026-03-02T04:00:00Z' };
  const answer = { turn_id: 't', role: 'agent', message_id: 'managed.t.completed', progress_recovered: true,
    created_at: '2026-03-02T04:01:00Z', text: 'Original write interrupted' };
  const summary = { ...request, role: 'agent', message_id: 'settled.t', text: 'Saved output', created_at: '2026-03-02T04:02:00Z' };
  const terminal = { turn_id: 't', origin: 'native_loopx', status: 'completed', updated_at: answer.created_at,
    response: { native_loopx: { ok: false, status: 'failed', validation: { summary: 'Stale failure' } } } };
  const goal = { id: 'g', goal_instance_id: 'edition', coordination: { registered_agents: ['writer'] } };
  return { goal, session, request, answer, summary, terminal };
}

test('one history page pairs the current recovery with the original terminal without reconnecting', async () => {
  const { ManagedGoals } = await import('../src/adapters/loopx/managed-goals.js');
  const { goal, session, request, answer, summary, terminal } = interruptedProgress();
  const bindings = new LoopxBindings(join(tmpdir(), randomUUID(), 'threads.json'));
  const reader = new ManagedGoals(new URL('https://example.invalid'), { command: [] }, bindings);
  reader.status = async () => ({ goal, attention: {}, agents: ['writer'] });
  reader.quota = async () => undefined;
  reader.sessions = async () => [session];
  const saved = globalThis.fetch;
  let recovered = false, hasSummary = false;
  const original = { ...terminal, session_id: session.session_id };
  let receipts: unknown = [original];
  globalThis.fetch = async input => {
    const path = new URL(String(input)).pathname;
    if (path === '/api/actions') return Response.json({});
    assert.equal(new URL(String(input)).searchParams.get('turn_receipts'), '1');
    assert.equal(path, '/api/chat/sessions/thread');
    return Response.json({ ok: true, session, terminal_turns: receipts, messages: [request, { ...answer, progress_recovered: recovered },
      ...(hasSummary ? [summary] : [])] });
  };
  const read = async () => (await reader.read('g', {} as never)).turns[0];
  try {
    assert.equal((await read()).status, 'failed');
    recovered = true;
    const first = await read();
    assert.equal(first.status, 'idle');
    assert.equal(first.progressRecovered, true);
    assert.equal(first.evidenceSummary, undefined);
    hasSummary = true;
    const current = await read();
    assert.equal(current.updatedAt, summary.created_at);
    assert.equal(current.evidenceSummary, summary.text);
    assert.equal(current.progressRecovered, true);
    recovered = false;
    assert.equal((await read()).status, 'failed');
    receipts = [];
    const archived = await reader.read('g', {} as never);
    assert.equal(archived.coverage.truncated, true);
    assert.deepEqual(archived.turns, []);
    receipts = undefined;
    await assert.rejects(read, /Turn history unavailable/);
    for (const other of [{ session_id: 'other' }, { status: 'running' }, { origin: 'web' }]) {
      receipts = [{ ...original, ...other }];
      await assert.rejects(read, /Unverified managed session/);
    }
    receipts = [original, original];
    await assert.rejects(read, /Unverified managed session/);
  } finally {
    globalThis.fetch = saved;
  }
});

test('recovery stays with the original native answer, session and lifetime', () => {
  const { goal, session, request, answer, summary, terminal } = interruptedProgress();
  const check = (reply: object, changes = {}) => coreTurns(goal, {}, [
    { session, messages: [request, reply, summary], turns: [terminal], ...changes },
  ], [])[0];
  for (const bad of [{ origin: 'native_loopx' }, { role: 'user' }, { session_id: 'other' },
    { message_id: 'managed.other.completed' }, { turn_id: 'another' }, { progress_recovered: 'true' }]) {
    assert.equal(check({ ...answer, ...bad })?.progressRecovered, undefined);
  }
  for (const changed of [{ goal_instance_id: 'old' }, { active_turn_id: 't' }]) {
    assert.equal(check(answer, { session: { ...session, ...changed } }).progressRecovered, undefined);
  }
  assert.equal(check(answer, { messages: [answer, request, summary] }).progressRecovered, undefined);
  assert.equal(check(answer, { messages: [{ ...request, origin: 'user' }, answer, summary] })?.progressRecovered, undefined);
  for (const bad of [{ origin: 'external' }, { session_id: 'other' }, { message_id: 'settled.other' },
    { created_at: request.created_at }]) {
    assert.equal(check(answer, { messages: [request, answer, { ...summary, ...bad }] }).evidenceSummary, undefined);
  }
  const independent = { ...answer, progress_summary: 'Saved at the original Turn.' };
  const projected = (row: object) => check(row, { messages: [request, row] });
  assert.equal(projected(independent).evidenceSummary, independent.progress_summary);
  assert.equal(check(independent).evidenceSummary, summary.text);
  for (const phase of ['scheduler_apply', 'quota_spend', 'durable_writeback']) {
    const staged = { ...independent, progress_recovery_phase: phase };
    assert.equal(check(staged).progressRecoveryPhase, phase);
    assert.equal(projected(staged).progressRecoveryPhase, phase);
    assert.equal(check({ ...staged, progress_recovered: false }).progressRecoveryPhase, undefined);
  }
  assert.equal(check({ ...answer, progress_recovery_phase: 'unknown' }).progressRecoveryPhase, undefined);
  for (const bad of [{ progress_recovered: false }, { session_id: 'other' }, { message_id: 'other' }]) {
    assert.notEqual(projected({ ...independent, ...bad }).evidenceSummary, independent.progress_summary);
  }
  const lockFailure = { ...terminal, response: { native_loopx: { ok: false } } };
  assert.equal(check({ ...answer, progress_recovered: false }, { turns: [lockFailure] }).status, 'failed');
  assert.equal(check(answer, { turns: [lockFailure] }).progressRecovered, true);
  const split = coreTurns(goal, {}, [
    { session, messages: [request], turns: [terminal] },
    { session: { ...session, session_id: 'other' }, messages: [answer, summary] },
  ], []);
  assert.equal(split[0].progressRecovered, undefined);
  assert.equal(split[0].status, 'failed');
  const cancel = { ...terminal, status: 'interrupted' };
  assert.equal(check(answer, { turns: [cancel] }).status, 'cancelled');
  assert.equal(check(answer, { turns: [cancel] }).progressRecovered, undefined);
  const snapshot = { session, messages: [request, answer, summary], turns: [terminal] };
  const run = { turn_id: 't', session_id: 'thread', result_status: 'failed', evidence_summary: 'Another failure' };
  const project = (changes: object) => coreTurns({ ...goal, latest_runs: [{ ...run, ...changes }] }, {}, [snapshot], [])[0];
  assert.equal(project({ generated_at: answer.created_at }).progressRecovered, true);
  const later = { generated_at: '2026-03-02T04:03:00Z' };
  assert.equal(project({ ...later, session_id: 'another' }).progressRecovered, true);
  assert.equal(project(later).status, 'failed');
  assert.equal(project(later).progressRecovered, undefined);
  assert.equal(project(later).evidenceSummary, run.evidence_summary);
});

test('truncated tail pages preserve exact cumulative turn numbers when Core certifies native_turn_total and fail closed otherwise', async () => {
  const { ManagedGoals } = await import('../src/adapters/loopx/managed-goals.js');
  const session = {
    session_id: 'thread-long', managed_agent_id: 'writer', goal_id: 'g-long', goal_instance_id: 'edition',
    session_mode: 'managed_runtime', channel_id: 'agent.writer', status: 'ready',
  };
  const goal = { id: 'g-long', goal_instance_id: 'edition', coordination: { registered_agents: ['writer'] } };
  const tailTurns = [12, 13, 14, 15].map(n => ({
    turn_id: `t-${n}`,
    request: { turn_id: `t-${n}`, origin: 'native_loopx', role: 'user', created_at: `2026-03-02T04:${String(n).padStart(2, '0')}:00Z` },
    receipt: {
      turn_id: `t-${n}`, session_id: session.session_id, origin: 'native_loopx', status: 'completed',
      updated_at: `2026-03-02T04:${String(n).padStart(2, '0')}:30Z`,
      response: { native_loopx: { ok: true, status: 'committed', result_kind: 'validated_progress', validation: { summary: `Turn ${n} ok` } } },
    },
  }));

  const bindings = new LoopxBindings(join(tmpdir(), randomUUID(), 'threads.json'));
  const reader = new ManagedGoals(new URL('https://example.invalid'), { command: [] }, bindings);
  reader.status = async () => ({ goal, attention: {}, agents: ['writer'] });
  reader.quota = async () => undefined;
  reader.sessions = async () => [session];

  const saved = globalThis.fetch;
  let mockPayload: Record<string, unknown> = {};
  globalThis.fetch = async input => {
    const path = new URL(String(input)).pathname;
    if (path === '/api/actions') return Response.json({});
    return Response.json(mockPayload);
  };

  try {
    // 1. Exact certified total across truncated tail page (11 older turns omitted, 4 in tail -> #12..#15, total 15).
    mockPayload = {
      ok: true, session, message_page: { prev_cursor: 'older-cursor' },
      messages: tailTurns.map(row => row.request),
      terminal_turns: tailTurns.map(row => row.receipt),
      native_turn_total: 15,
    };
    const exact = await reader.read('g-long', {} as never);
    assert.deepEqual(exact.turns.map(t => t.turnNumber), [12, 13, 14, 15]);
    assert.equal(exact.budget.autoTurnCount, 15);
    assert.equal(exact.coverage.truncated, true);
    assert.equal(exact.coverage.autoCountExact, true);
    assert.equal(exact.coverage.turnNumbersExact, true);

    // 2. All native_loopx turns pushed out of the tail page by user chat -> turns=[], exact autoTurnCount=15.
    mockPayload = {
      ok: true, session, message_page: { prev_cursor: 'older-cursor' },
      messages: [{ turn_id: 'chat-only', origin: 'web', role: 'user', created_at: '2026-03-02T05:00:00Z' }],
      terminal_turns: [],
      native_turn_total: 15,
    };
    const zeroTail = await reader.read('g-long', {} as never);
    assert.deepEqual(zeroTail.turns, []);
    assert.equal(zeroTail.budget.autoTurnCount, 15);
    assert.equal(zeroTail.coverage.truncated, true);
    assert.equal(zeroTail.coverage.autoCountExact, true);
    assert.equal(zeroTail.coverage.turnNumbersExact, true);

    // 3. Legacy Core omits native_turn_total -> fail closed (no exact flags, never fabricate offset).
    mockPayload = {
      ok: true, session, message_page: { prev_cursor: 'older-cursor' },
      messages: tailTurns.map(row => row.request),
      terminal_turns: tailTurns.map(row => row.receipt),
    };
    const legacy = await reader.read('g-long', {} as never);
    assert.deepEqual(legacy.turns.map(t => t.turnNumber), [1, 2, 3, 4]);
    assert.equal(legacy.budget.autoTurnCount, 4);
    assert.equal(legacy.coverage.truncated, true);
    assert.equal(legacy.coverage.autoCountExact, undefined);
    assert.equal(legacy.coverage.turnNumbersExact, undefined);

    // 4. Inconsistent native_turn_total smaller than in-window turns -> fail closed.
    mockPayload = {
      ok: true, session, message_page: { prev_cursor: 'older-cursor' },
      messages: tailTurns.map(row => row.request),
      terminal_turns: tailTurns.map(row => row.receipt),
      native_turn_total: 2,
    };
    const inconsistent = await reader.read('g-long', {} as never);
    assert.equal(inconsistent.budget.autoTurnCount, 4);
    assert.equal(inconsistent.coverage.autoCountExact, undefined);
    assert.equal(inconsistent.coverage.turnNumbersExact, undefined);

    // 5. Missing receipt inside the tail drops turn #15 -> autoTurnCount stays 15, turnNumbersExact fails closed.
    mockPayload = {
      ok: true, session, message_page: { prev_cursor: 'older-cursor' },
      messages: tailTurns.map(row => row.request),
      terminal_turns: tailTurns.slice(0, 3).map(row => row.receipt),
      native_turn_total: 15,
    };
    const missingReceipt = await reader.read('g-long', {} as never);
    assert.equal(missingReceipt.budget.autoTurnCount, 15);
    assert.equal(missingReceipt.coverage.autoCountExact, true);
    assert.equal(missingReceipt.coverage.turnNumbersExact, undefined);
    assert.deepEqual(missingReceipt.turns.map(t => t.turnNumber), [1, 2, 3]);
  } finally {
    globalThis.fetch = saved;
  }
});
