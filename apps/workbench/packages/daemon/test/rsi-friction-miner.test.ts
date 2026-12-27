import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { AgentRegistry } from '../src/agents.js';
import { AttachmentStore } from '../src/attachments.js';
import { createHttpServer } from '../src/http.js';
import {
  createStructuredRsiClassifier,
  defaultRsiTurnClassifier,
  evaluateRsiSevenDayReflect,
  parseStructuredRsiVerdicts,
  runManualScopedRsiMiner,
  type RsiMinerBinding,
  type RsiTurnClassifier,
} from '../src/rsi-friction-miner.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import {
  DisabledSessionRetrievalProvider,
  WORKER_SESSION_CONTEXT_SCHEMA,
  WORKER_SESSION_PROVIDER_ID,
  WORKER_SESSION_RECEIPT_SCHEMA,
  WorkerSessionRetrieval,
  type WorkerSessionRetrievalResponse,
} from '../src/worker-session-retrieval.js';

const validBinding: RsiMinerBinding = {
  caller_agent_id: 'thread_goal_main',
  goal_id: 'goal-alpha',
  unit_scope_id: 'goal:goal-alpha:thread_goal_main',
  work_unit_id: 'todo_slice_3',
  work_unit_kind: 'todo',
  allowlisted_providers: [WORKER_SESSION_PROVIDER_ID],
  allowlisted_source_classes: ['local_indexed_history'],
};

function makeScopedRetriever(opts?: {
  receiptGoalId?: string;
  providerId?: string;
  includeBindingRef?: boolean;
  timelineSummaries?: Array<{
    turn_id: string;
    summary: string;
    has_error?: boolean;
    event_kind?: 'assistant_summary' | 'tool_call' | 'tool_error' | 'state_handoff' | 'status_note';
    status?: string;
  }>;
}): (params: Record<string, unknown>) => WorkerSessionRetrievalResponse {
  const goalId = opts?.receiptGoalId ?? 'goal-alpha';
  const providerId = opts?.providerId ?? WORKER_SESSION_PROVIDER_ID;
  const includeBindingRef = opts?.includeBindingRef ?? true;
  const rows = opts?.timelineSummaries ?? [];

  return (params) => {
    const op = params.operation === 'timeline' ? 'timeline' : 'locate';
    return {
      context: {
        schema_version: WORKER_SESSION_CONTEXT_SCHEMA,
        advisory_only: true,
        grants_new_action_authority: false,
        replaces_independent_validator: false,
        operation: op,
        source_class: 'local_indexed_history',
        coverage_state: includeBindingRef ? 'complete' : 'partial',
        scope: {
          unit_scope_id: `goal:${goalId}:thread_goal_main`,
          goal_id: goalId,
          caller_agent_id: 'thread_goal_main',
          todo_id: 'todo_slice_3',
        },
        ...(op === 'locate'
          ? {
              bindings: [
                {
                  session_ref: 'sess_1122334455667788',
                  ...(includeBindingRef ? { binding_ref: 'bind_verified_1' } : {}),
                  target_agent_id: 'worker_1',
                  target_name: 'Worker 1',
                  role: 'worker',
                  source_class: 'local_indexed_history',
                  host_observed_state: 'idle',
                  coverage_state: includeBindingRef ? 'complete' : 'partial',
                  touched_files: [],
                },
              ],
            }
          : {
              timeline: rows.map((r, idx) => ({
                session_ref: 'sess_1122334455667788',
                binding_ref: 'bind_verified_1',
                turn_index: idx + 1,
                turn_id: r.turn_id,
                event_ref: `ev_${idx + 1}`,
                event_kind: r.event_kind ?? (r.has_error ? 'tool_error' : 'assistant_summary'),
                status: r.status ?? 'completed',
                source_class: 'local_indexed_history',
                compact_summary: r.summary,
                touched_files: [],
                has_error: Boolean(r.has_error),
              })),
            }),
      },
      receipt: {
        schema_version: WORKER_SESSION_RECEIPT_SCHEMA,
        ok: true,
        status: 'completed',
        reason_code: 'ok',
        operation: op,
        provider_id: providerId,
        source_class: 'local_indexed_history',
        coverage_state: includeBindingRef ? 'complete' : 'partial',
        unit_scope_id: `goal:${goalId}:thread_goal_main`,
        goal_id: goalId,
        caller_agent_id: 'thread_goal_main',
        target_refs: { todo_id: 'todo_slice_3', session_ref: 'sess_1122334455667788' },
        result_count: 1,
        truncated: false,
        redaction_categories: [],
        provider_call_count: 1,
        latency_ms: 1,
        boundary: {
          advisory_only: true,
          grants_new_action_authority: false,
          replaces_independent_validator: false,
          persists_raw_transcripts_to_core_state: false,
          other_agent_event_stream_expanded: false,
        },
      },
    };
  };
}

test('denied reads across opt-in, missing binding, cross-Goal, unallowlisted source, disabled provider, and unverified binding deliver zero content to classifier', () => {
  let deliveredChars = 0;
  let classifierCalls = 0;
  const spyClassifier: RsiTurnClassifier = ({ sanitized_summary }) => {
    classifierCalls += 1;
    deliveredChars += sanitized_summary.length;
    return { kind: 'routine_progress' };
  };

  const populatedRetriever = makeScopedRetriever({
    timelineSummaries: [{ turn_id: 't1', summary: 'Still running? Any update?' }],
  });

  // 1. Default-off (optIn = false)
  const offRes = runManualScopedRsiMiner({
    optIn: false,
    binding: validBinding,
    observedWindow: '2026-W52',
    retrieve: populatedRetriever,
    classifier: spyClassifier,
  });
  assert.equal(offRes.ok, false);
  assert.equal(offRes.reason_code, 'opt_in_required');
  assert.equal(offRes.scheduling_authorized, false);

  // 2. Missing work_unit_id binding
  const missingRes = runManualScopedRsiMiner({
    optIn: true,
    binding: { ...validBinding, work_unit_id: '' },
    observedWindow: '2026-W52',
    retrieve: populatedRetriever,
    classifier: spyClassifier,
  });
  assert.equal(missingRes.reason_code, 'missing_binding');

  // 3. Cross-Goal unit_scope_id mismatch & cross-Goal receipt mismatch
  const crossScopeRes = runManualScopedRsiMiner({
    optIn: true,
    binding: { ...validBinding, unit_scope_id: 'goal:goal-other:thread_1' },
    observedWindow: '2026-W52',
    retrieve: populatedRetriever,
    classifier: spyClassifier,
  });
  assert.equal(crossScopeRes.reason_code, 'cross_goal_denied');

  const crossReceiptRes = runManualScopedRsiMiner({
    optIn: true,
    binding: validBinding,
    observedWindow: '2026-W52',
    retrieve: makeScopedRetriever({
      receiptGoalId: 'goal-other',
      timelineSummaries: [{ turn_id: 't1', summary: 'Cross goal leak attempt' }],
    }),
    classifier: spyClassifier,
  });
  assert.equal(crossReceiptRes.reason_code, 'cross_goal_denied');

  // 4. Unallowlisted retrieval provider
  const unallowlistedRes = runManualScopedRsiMiner({
    optIn: true,
    binding: validBinding,
    observedWindow: '2026-W52',
    retrieve: makeScopedRetriever({ providerId: 'raw-jsonl-scraper' }),
    classifier: spyClassifier,
  });
  assert.equal(unallowlistedRes.reason_code, 'unallowlisted_source');

  // 5. Disabled WorkerSessionRetrieval provider (no raw log fallback)
  const disabledEngine = new WorkerSessionRetrieval(new DisabledSessionRetrievalProvider());
  const disabledRes = runManualScopedRsiMiner({
    optIn: true,
    binding: validBinding,
    observedWindow: '2026-W52',
    retrieve: () =>
      disabledEngine.execute(
        {
          operation: 'locate',
          scope: { unit_scope_id: validBinding.unit_scope_id, goal_id: validBinding.goal_id, caller_agent_id: validBinding.caller_agent_id },
          execute: true,
        },
        { authorizedTargets: [] },
      ),
    classifier: spyClassifier,
  });
  assert.equal(disabledRes.reason_code, 'retrieval_denied');
  assert.equal(disabledRes.raw_log_fallback_used, false);

  // 6. Unverified thread lacking binding_ref
  const unverifiedRes = runManualScopedRsiMiner({
    optIn: true,
    binding: validBinding,
    observedWindow: '2026-W52',
    retrieve: makeScopedRetriever({ includeBindingRef: false }),
    classifier: spyClassifier,
  });
  assert.equal(unverifiedRes.reason_code, 'unverified_binding_denied');

  // Zero content delivered across ALL denied paths!
  assert.equal(classifierCalls, 0);
  assert.equal(deliveredChars, 0);
});

test('strips private reasoning and local paths/tokens before classification, separates owner decisions from friction, and enforces declared budget', () => {
  const seenSummaries: string[] = [];
  const res = runManualScopedRsiMiner({
    optIn: true,
    binding: validBinding,
    observedWindow: '2026-W52',
    retrieve: makeScopedRetriever({
      timelineSummaries: [
        {
          turn_id: 't1',
          summary:
            '<thinking>private reasoning secret</thinking> Approve Option A layout for Solutions view',
        },
        {
          turn_id: 't2',
          summary:
            'Which runtime revision is running after merge? Check ' +
            ['', 'Users', 'alice', 'code', 'server.py'].join('/') +
            ' with ' +
            'gh' +
            'p_' +
            '1234567890abcdef1234',
        },
        {
          turn_id: 't3',
          summary: '重启了吗？现在跑的是哪一版运行版本？',
        },
        {
          turn_id: 't4',
          summary: 'Message stuck sending timeout in ' + ['', 'data00', 'home', 'bob', 'chat.ts'].join('/'),
          has_error: true,
        },
      ],
    }),
    classifier: (item) => {
      seenSummaries.push(item.sanitized_summary);
      if (item.sanitized_summary.includes('Approve Option A')) return { kind: 'owner_decision' };
      if (item.sanitized_summary.includes('runtime revision') || item.sanitized_summary.includes('重启了吗')) {
        return { kind: 'compensatory_friction', category: 'runtime_version_check' };
      }
      return { kind: 'compensatory_friction', category: 'ui_or_transport_error' };
    },
  });

  assert.equal(res.ok, true);
  assert.equal(seenSummaries.length, 4);
  for (const text of seenSummaries) {
    assert.equal(text.includes('private reasoning'), false);
    assert.equal(text.includes(['', 'Users', ''].join('/')), false);
    assert.equal(text.includes(['', 'data00', ''].join('/')), false);
    assert.equal(text.includes('gh' + 'p_'), false);
  }
  assert.equal(res.observations.length, 2);
  assert.equal(res.observations[0]!.category, 'runtime_version_check');
  assert.equal(res.observations[0]!.frequency_count, 2);
  assert.deepEqual(res.observations[0]!.sample_denominator, {
    human_or_turn_samples: 4,
    compensatory_turns: 3,
    decision_turns: 1,
  });
  assert.equal(res.proposal_candidates.length, 2);
  assert.equal(res.cost_receipt.measured.within_budget, true);

  // Declared char budget exceeded aborts before classification
  let overBudgetCalls = 0;
  const overBudget = runManualScopedRsiMiner({
    optIn: true,
    binding: validBinding,
    observedWindow: '2026-W52',
    retrieve: makeScopedRetriever({
      timelineSummaries: [{ turn_id: 't1', summary: 'Still running? Check status now.' }],
    }),
    budget: { max_classified_chars: 5 },
    classifier: () => {
      overBudgetCalls += 1;
      return { kind: 'routine_progress' };
    },
  });
  assert.equal(overBudget.ok, false);
  assert.equal(overBudget.reason_code, 'budget_exceeded');
  assert.equal(overBudgetCalls, 0);

  // Malformed non-integer budget fields (string/boolean/zero) fail closed instead of bypassing numeric guards
  for (const badBudget of [
    { max_provider_calls: 'abc' as unknown as number },
    { max_classified_chars: true as unknown as number },
    { max_latency_ms: 0 },
  ]) {
    let badCalls = 0;
    const rejectedBudget = runManualScopedRsiMiner({
      optIn: true,
      binding: validBinding,
      observedWindow: '2026-W52',
      retrieve: makeScopedRetriever({ timelineSummaries: [{ turn_id: 't1', summary: 'probe' }] }),
      budget: badBudget,
      classifier: () => {
        badCalls += 1;
        return { kind: 'routine_progress' };
      },
    });
    assert.equal(rejectedBudget.ok, false);
    assert.equal(rejectedBudget.reason_code, 'budget_exceeded');
    assert.equal(badCalls, 0);
  }

  // Default typed classifier relies strictly on typed event_kind/status/has_error, never prose keywords.
  assert.deepEqual(
    defaultRsiTurnClassifier({
      turn_id: 't-prose-control',
      event_kind: 'assistant_summary',
      status: 'completed',
      sanitized_summary: 'Fixed error and timeout handling; progress looks good after approve.',
      has_error: false,
    }),
    { kind: 'routine_progress' },
  );
  assert.deepEqual(
    defaultRsiTurnClassifier({
      turn_id: 't-typed-decision',
      event_kind: 'assistant_summary',
      status: 'decided',
      sanitized_summary: 'Option A recorded.',
      has_error: false,
    }),
    { kind: 'owner_decision' },
  );

  // Structured JSON verdicts from an LLM/evaluation pass plug in without prose regexes.
  const verdicts = parseStructuredRsiVerdicts(
    JSON.stringify({
      verdicts: [
        { turn_id: 't-sem-1', kind: 'compensatory_friction', category: 'runtime_version_check' },
        { turn_id: 't-sem-2', kind: 'owner_decision' },
      ],
    }),
  );
  const structuredClassifier = createStructuredRsiClassifier(verdicts);
  assert.deepEqual(
    structuredClassifier({
      turn_id: 't-sem-1',
      event_kind: 'assistant_summary',
      sanitized_summary: 'Checked build revision.',
      has_error: false,
    }),
    { kind: 'compensatory_friction', category: 'runtime_version_check' },
  );
});

test('evaluateRsiSevenDayReflect reports adoption + coverage side-by-side, treats zero denominator as unqualified null, and halts on 2-week falsification', () => {
  // 1 adopt + 4 defer => 100% adoption, 20% coverage
  const week1 = evaluateRsiSevenDayReflect({
    goal_id: 'goal-alpha',
    baseline: { window_id: 'W50', human_turns: 40, compensatory_turns: 16 },
    current: {
      window_id: 'W51',
      human_turns: 40,
      compensatory_turns: 8,
      adopted_count: 1,
      dismissed_count: 0,
      deferred_count: 4,
      open_count: 0,
      subtractive_adopted_count: 1,
      seven_day_recurrence_count: 0,
    },
  });
  assert.equal(week1.adoption_rate, 1);
  assert.equal(week1.decision_coverage, 0.2);
  assert.equal(week1.compensatory_share_delta, -0.2);
  assert.equal(week1.qualified_window, true);
  assert.equal(week1.halt_automatic_surfacing, false);

  // Zero denominator => null (N/A) and never qualifies or triggers streak
  const emptyWeek = evaluateRsiSevenDayReflect({
    goal_id: 'goal-alpha',
    baseline: { window_id: 'W50', human_turns: 40, compensatory_turns: 16 },
    current: {
      window_id: 'W52',
      human_turns: 20,
      compensatory_turns: 4,
      adopted_count: 0,
      dismissed_count: 0,
      deferred_count: 2,
      open_count: 1,
      subtractive_adopted_count: 0,
      seven_day_recurrence_count: 0,
    },
  });
  assert.equal(emptyWeek.adoption_rate, null);
  assert.equal(emptyWeek.qualified_window, false);

  // Two consecutive qualified weeks < 30% adoption => halt_automatic_surfacing = true
  const priorBad = {
    window_id: 'W51',
    human_turns: 50,
    compensatory_turns: 20,
    adopted_count: 1,
    dismissed_count: 4,
    deferred_count: 0,
    open_count: 0,
    subtractive_adopted_count: 1,
    seven_day_recurrence_count: 1,
  };
  const halted = evaluateRsiSevenDayReflect({
    goal_id: 'goal-alpha',
    baseline: { window_id: 'W50', human_turns: 50, compensatory_turns: 20 },
    prior_week: priorBad,
    current: { ...priorBad, window_id: 'W52' },
  });
  assert.equal(halted.halt_automatic_surfacing, true);
  assert.deepEqual(halted.halt_reasons, [
    'two_consecutive_weeks_adoption_below_30pct',
    'two_consecutive_weeks_no_compensatory_share_reduction',
  ]);
});

test('HTTP POST /api/loopx/rsi-mine and /api/loopx/rsi-reflect enforce owner auth and default-off Hub opt-in', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'rsi-http-'));
  const store = new Store(dir);
  const registry = new AgentRegistry([], null);
  const manager = new ThreadManager(store, registry.adapters, [dir], new AttachmentStore(dir), () => registry.list());
  const token = 'permanent-owner-token-12345';
  const fakeLedger = {
    retrieveSession: (_caller: unknown, params: Record<string, unknown>) =>
      makeScopedRetriever({
        timelineSummaries: [{ turn_id: 't1', event_kind: 'status_note', summary: 'Status check snapshot recorded.' }],
      })(params),
  } as any;
  const server = createHttpServer({ manager, registry, stewardLedger: fakeLedger, token, webDir: null, version: '0.1.0-test' });
  await new Promise<void>((r) => server.listen(0, '127.0.0.1', r));
  t.after(async () => {
    server.close();
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  });
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;

  // Unauthenticated -> 401
  const rUnauth = await fetch(`${base}/api/loopx/rsi-mine`, { method: 'POST', body: '{}' });
  assert.equal(rUnauth.status, 401);

  // Authenticated but Hub rsiFrictionMiner setting is default-off -> 403 opt_in_required
  const rDefaultOff = await fetch(`${base}/api/loopx/rsi-mine`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({
      opt_in: true,
      goal_id: 'goal-alpha',
      unit_scope_id: 'goal:goal-alpha:thread_goal_main',
      work_unit_id: 'todo_slice_3',
    }),
  });
  assert.equal(rDefaultOff.status, 403);
  assert.equal((await rDefaultOff.json()).reason_code, 'opt_in_required');

  // Enable Hub setting -> 200 completed with redacted candidate
  store.saveHubSetting('rsiFrictionMiner', { enabled: true });
  const rEnabled = await fetch(`${base}/api/loopx/rsi-mine`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({
      opt_in: true,
      goal_id: 'goal-alpha',
      unit_scope_id: 'goal:goal-alpha:thread_goal_main',
      work_unit_id: 'todo_slice_3',
    }),
  });
  assert.equal(rEnabled.status, 200);
  const mined = await rEnabled.json();
  assert.equal(mined.ok, true);
  assert.equal(mined.proposal_candidates.length, 1);
});
