import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { AgentRegistry } from '../src/agents.js';
import { AttachmentStore } from '../src/attachments.js';
import { createHttpServer } from '../src/http.js';
import { LinkTokens } from '../src/link-tokens.js';
import {
  createStructuredRsiClassifier,
  defaultRsiTurnClassifier,
  evaluateRsiSevenDayReflect,
  parseStructuredRsiVerdicts,
  runManualScopedRsiMiner,
  type RsiMinerBinding,
  type RsiTurnClassifier,
} from '../src/rsi-friction-miner.js';
import { StewardLedgerService } from '../src/steward-ledger.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { dispatchAdmission } from '../src/worker-session-bindings.js';
import {
  DisabledSessionRetrievalProvider,
  WORKER_SESSION_CONTEXT_SCHEMA,
  WORKER_SESSION_PROVIDER_ID,
  WORKER_SESSION_RECEIPT_SCHEMA,
  WORKER_SESSION_RETRIEVAL_SETTING_KEY,
  WorkerSessionRetrieval,
  type SessionSourceClass,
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
  locateUnitScopeId?: string;
  timelineUnitScopeId?: string;
  providerId?: string;
  includeBindingRef?: boolean;
  onCall?: (params: Record<string, unknown>) => void;
  timelineSummaries?: Array<{
    turn_id: string;
    summary: string;
    has_error?: boolean;
    event_kind?: 'assistant_summary' | 'tool_call' | 'tool_error' | 'state_handoff' | 'status_note';
    status?: string;
    source_class?: SessionSourceClass;
    touched_files?: string[];
  }>;
}): (params: Record<string, unknown>) => WorkerSessionRetrievalResponse {
  const goalId = opts?.receiptGoalId ?? 'goal-alpha';
  const providerId = opts?.providerId ?? WORKER_SESSION_PROVIDER_ID;
  const includeBindingRef = opts?.includeBindingRef ?? true;
  const rows = opts?.timelineSummaries ?? [];
  return (params) => {
    opts?.onCall?.(params);
    const op = params.operation === 'timeline' ? 'timeline' : 'locate';
    const unitScope = op === 'locate'
      ? (opts?.locateUnitScopeId ?? `goal:${goalId}:thread_goal_main`)
      : (opts?.timelineUnitScopeId ?? `goal:${goalId}:thread_goal_main`);
    return {
      context: {
        schema_version: WORKER_SESSION_CONTEXT_SCHEMA, advisory_only: true, grants_new_action_authority: false, replaces_independent_validator: false,
        operation: op, source_class: 'local_indexed_history', coverage_state: includeBindingRef ? 'complete' : 'partial',
        scope: { unit_scope_id: unitScope, goal_id: goalId, caller_agent_id: 'thread_goal_main', todo_id: 'todo_slice_3' },
        ...(op === 'locate'
          ? { bindings: [{ session_ref: 'sess_1122334455667788', ...(includeBindingRef ? { binding_ref: 'bind_verified_1' } : {}), target_agent_id: 'worker_1', target_name: 'Worker 1', role: 'worker', source_class: 'local_indexed_history', host_observed_state: 'idle', coverage_state: includeBindingRef ? 'complete' : 'partial', touched_files: [] }] }
          : { timeline: rows.map((r, idx) => ({ session_ref: 'sess_1122334455667788', binding_ref: 'bind_verified_1', turn_index: idx + 1, turn_id: r.turn_id, event_ref: `ev_${idx + 1}`, event_kind: r.event_kind ?? (r.has_error ? 'tool_error' : 'assistant_summary'), status: r.status ?? 'completed', source_class: r.source_class ?? 'local_indexed_history', compact_summary: r.summary, touched_files: r.touched_files ?? [], has_error: Boolean(r.has_error) })) }),
      },
      receipt: {
        schema_version: WORKER_SESSION_RECEIPT_SCHEMA, ok: true, status: 'completed', reason_code: 'ok', operation: op,
        provider_id: providerId, source_class: 'local_indexed_history', coverage_state: includeBindingRef ? 'complete' : 'partial',
        unit_scope_id: unitScope, goal_id: goalId, caller_agent_id: 'thread_goal_main',
        target_refs: { todo_id: 'todo_slice_3', session_ref: 'sess_1122334455667788' }, result_count: 1, truncated: false,
        redaction_categories: [], provider_call_count: 1, latency_ms: 1,
        boundary: { advisory_only: true, grants_new_action_authority: false, replaces_independent_validator: false, persists_raw_transcripts_to_core_state: false, other_agent_event_stream_expanded: false },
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
    optIn: true, binding: validBinding, observedWindow: '2026-W52',
    retrieve: makeScopedRetriever({ includeBindingRef: false }), classifier: spyClassifier,
  });
  assert.equal(unverifiedRes.reason_code, 'unverified_binding_denied');

  // 7. Exact unit_scope_id boundary on locate & timeline receipts + mixed item source_class filtering
  for (const opts of [
    { locateUnitScopeId: 'goal:goal-alpha:thread_other' },
    { locateUnitScopeId: 'goal:goal-alpha:thread_goal_main-2' },
    { timelineUnitScopeId: 'goal:goal-alpha:thread_other' },
  ]) {
    const scopeFail = runManualScopedRsiMiner({
      optIn: true, binding: validBinding, observedWindow: '2026-W52',
      retrieve: makeScopedRetriever({ ...opts, timelineSummaries: [{ turn_id: 't1', summary: 'leak' }] }),
      classifier: spyClassifier,
    });
    assert.equal(scopeFail.reason_code, 'scope_violation');
  }
  const seenOps: Array<unknown> = [];
  const mixedRes = runManualScopedRsiMiner({
    optIn: true, binding: validBinding, observedWindow: '2026-W52',
    retrieve: makeScopedRetriever({
      onCall: (p) => seenOps.push(p.parentThreadId),
      timelineSummaries: [{ turn_id: 't-unauth', source_class: 'live_host_observation', summary: 'disallowed item' }],
    }),
    classifier: spyClassifier,
  });
  assert.equal(mixedRes.ok, true);
  assert.deepEqual(seenOps, ['thread_goal_main', 'thread_goal_main']);

  // Zero content delivered across ALL denied and disallowed-source paths!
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
            'Which runtime revision is running? 路径:/Users/alice/a.py 在/home/bob/b.py C:/Users/alice/c.py file=\'/Users/alice/secret.txt\' api_key=\'' +
            'sk' + '-' + '1234567890abcdef\' token="abc" ' +
            'gh' + 'p_' + '1234567890abcdef1234 internal_reasoning: leakA reasoning.delta leakB\n<thinking>outer<thinking>inner</thinking>still</thinking><thinking/>ok',
        },
        { turn_id: 't3', summary: '重启了吗？现在跑的是哪一版运行版本？', touched_files: ['src/safe.ts', '../escape.ts', '/Users/alice/x', 'C:/win/y'] },
        { turn_id: 't4', summary: 'Message stuck sending timeout in ' + ['', 'data00', 'home', 'bob', 'chat.ts'].join('/'), has_error: true },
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
    assert.equal(text.includes(['', 'home', 'bob'].join('/')), false);
    assert.equal(text.includes('api_key='), false);
    assert.equal(text.includes('token='), false);
    assert.equal(text.includes('leakA'), false);
    assert.equal(text.includes('still'), false);
    assert.equal(text.includes('gh' + 'p_'), false);
  }
  assert.equal(seenSummaries[1]!.includes('ok'), true);
  assert.equal(res.observations.length, 2);
  assert.equal(res.observations[0]!.category, 'runtime_version_check');
  assert.equal(res.observations[0]!.frequency_count, 2);
  assert.deepEqual(res.observations[0]!.sample_denominator, { human_or_turn_samples: 4, compensatory_turns: 3, decision_turns: 1 });
  assert.equal(res.proposal_candidates.length, 2);
  assert.deepEqual(res.proposal_candidates[0]!.draft.affected_artifacts, ['src/safe.ts']);
  assert.deepEqual(res.proposal_candidates[1]!.draft.affected_artifacts, []);
  assert.equal(JSON.stringify(res.proposal_candidates).includes('diagnostics.ts'), false);
  assert.equal(JSON.stringify(res.proposal_candidates).includes('loopx/chat/server.py'), false);
  assert.equal(res.cost_receipt.measured.within_budget, true);

  // Latency budget exceeded during timeline aborts BEFORE classify() (0 invocations)
  let nowMs = 0;
  let slowCalls = 0;
  const slowRes = runManualScopedRsiMiner({
    optIn: true, binding: validBinding, observedWindow: '2026-W52', budget: { max_latency_ms: 100 }, clockMs: () => nowMs,
    retrieve: makeScopedRetriever({
      onCall: (p) => { if (p.operation === 'timeline') nowMs = 500; },
      timelineSummaries: [{ turn_id: 't-slow', summary: 'slow timeline payload' }],
    }),
    classifier: () => { slowCalls += 1; return { kind: 'routine_progress' }; },
  });
  assert.equal(slowRes.ok, false);
  assert.equal(slowRes.status, 'budget_exceeded');
  assert.deepEqual(slowRes.proposal_candidates, []);
  assert.equal(slowCalls, 0);

  // Per-item latency budget check inside classification loop stops after first slow item instead of classifying remaining items
  let perItemMs = 0;
  let perItemCalls = 0;
  const threeItems = makeScopedRetriever({
    timelineSummaries: [
      { turn_id: 't-item-1', summary: 'first staged item' },
      { turn_id: 't-item-2', summary: 'second staged item' },
      { turn_id: 't-item-3', summary: 'third staged item' },
    ],
  });
  const slowClassifierRes = runManualScopedRsiMiner({
    optIn: true,
    binding: validBinding,
    observedWindow: '2026-W52',
    budget: { max_latency_ms: 100 },
    clockMs: () => perItemMs,
    retrieve: threeItems,
    classifier: () => {
      perItemCalls += 1;
      perItemMs += 101;
      return { kind: 'routine_progress' };
    },
  });
  assert.equal(slowClassifierRes.ok, false);
  assert.equal(slowClassifierRes.status, 'budget_exceeded');
  assert.equal(slowClassifierRes.reason_code, 'budget_exceeded');
  assert.equal(perItemCalls, 1);
  assert.equal(slowClassifierRes.cost_receipt.measured.classifier_invocations, 1);
  assert.deepEqual(slowClassifierRes.proposal_candidates, []);

  let fastItemCalls = 0;
  const fastClassifierRes = runManualScopedRsiMiner({
    optIn: true,
    binding: validBinding,
    observedWindow: '2026-W52',
    budget: { max_latency_ms: 100 },
    clockMs: () => 0,
    retrieve: threeItems,
    classifier: () => {
      fastItemCalls += 1;
      return { kind: 'routine_progress' };
    },
  });
  assert.equal(fastClassifierRes.ok, true);
  assert.equal(fastItemCalls, 3);
  assert.equal(fastClassifierRes.cost_receipt.measured.classifier_invocations, 3);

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

  assert.deepEqual(
    defaultRsiTurnClassifier({ turn_id: 't-run-ho', event_kind: 'state_handoff', status: 'running', sanitized_summary: 'working', has_error: false }),
    { kind: 'routine_progress' },
  );
  assert.deepEqual(
    defaultRsiTurnClassifier({ turn_id: 't-err', event_kind: 'tool_error', status: 'error', sanitized_summary: 'exit 1', has_error: true }),
    { kind: 'compensatory_friction', category: 'ui_or_transport_error' },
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
  assert.deepEqual(halted.halt_reasons, ['two_consecutive_weeks_adoption_below_30pct', 'two_consecutive_weeks_no_compensatory_share_reduction']);
  const shortPrior = evaluateRsiSevenDayReflect({
    goal_id: 'goal-alpha',
    baseline: { window_id: 'W50', human_turns: 50, compensatory_turns: 20 },
    prior_week: { ...priorBad, window_days: 5 },
    current: { ...priorBad, window_id: 'W52' },
  });
  assert.equal(shortPrior.status, 'insufficient_data');
  assert.equal(shortPrior.qualified_window, false);
  assert.equal(shortPrior.halt_automatic_surfacing, false);
  const zeroPrior = evaluateRsiSevenDayReflect({
    goal_id: 'goal-alpha',
    baseline: { window_id: 'W50', human_turns: 50, compensatory_turns: 20 },
    prior_week: { ...priorBad, human_turns: 0, compensatory_turns: 0 },
    current: { ...priorBad, window_id: 'W52' },
  });
  assert.equal(zeroPrior.halt_automatic_surfacing, false);

  // Duplicated same-week sample (including padded whitespace) and empty window_ids MUST NOT count as two consecutive weeks
  for (const [curId, priorId] of [
    ['W51', 'W51'],
    ['W51', '  W51  '],
    ['', 'W51'],
    ['W52', ''],
    ['W52', '   '],
  ] as const) {
    const dupOrEmpty = evaluateRsiSevenDayReflect({
      goal_id: 'goal-alpha',
      baseline: { window_id: 'W50', human_turns: 50, compensatory_turns: 20 },
      prior_week: { ...priorBad, window_id: priorId },
      current: { ...priorBad, window_id: curId },
    });
    assert.equal(dupOrEmpty.status, 'insufficient_data');
    assert.equal(dupOrEmpty.qualified_window, false);
    assert.equal(dupOrEmpty.halt_automatic_surfacing, false);
    assert.deepEqual(dupOrEmpty.halt_reasons, []);
  }
});

test('HTTP POST /api/loopx/rsi-mine and /api/loopx/rsi-reflect enforce owner auth, strict validation, and real StewardLedgerService isolation', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'rsi-http-'));
  const store = new Store(dir);
  const registry = new AgentRegistry([], null);
  const manager = new ThreadManager(store, registry.adapters, [dir], new AttachmentStore(dir), () => registry.list());
  const linkTokens = new LinkTokens(dir);
  const readLink = await linkTokens.issue(1, 'read');
  const ledger = new StewardLedgerService({ store, manager, adapters: registry.adapters, dataDir: dir });
  const token = 'permanent-owner-token-12345';
  const server = createHttpServer({ manager, registry, linkTokens, stewardLedger: ledger, token, webDir: null, version: '0.1.0-test' });
  await new Promise<void>((r) => server.listen(0, '127.0.0.1', r));
  t.after(async () => { server.close(); await manager.shutdown(); store.close(); rmSync(dir, { recursive: true, force: true }); });
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const post = (p: string, body: unknown, tok = token) => fetch(`${base}${p}`, {
    method: 'POST', headers: { ...(tok ? { Authorization: `Bearer ${tok}` } : {}), 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });

  // Seed real threads + tasks + verified dispatch admissions under two sibling parents in the same Goal
  const now = new Date().toISOString();
  store.db.prepare('INSERT INTO todos (id, text, done, parent_id, position, created_at, done_at) VALUES (?, ?, 0, NULL, 0, ?, NULL)').run('todo-shared', 'shared todo', now);
  const seed = (taskId: string, parent: string, tid: string, output: string, file: string) => {
    store.createThread({ id: parent, agent: 'pi', cwd: dir, title: parent, permissionMode: 'auto_edit', model: null, effort: null });
    store.createThread({ id: tid, agent: 'pi', cwd: dir, title: tid, permissionMode: 'auto_edit', model: null, effort: null });
    store.db.prepare(`INSERT INTO steward_tasks (
      id, plan_id, title, objective, done_when_json, readonly, owner_step, agent, model, effort, permission_mode,
      source_cwd, resolved_cwd, lock_dir, workspace_policy, workspace_resolved_json, thread_id, status,
      last_turn_id, has_expected_last_turn_id, expected_last_turn_id, return_route_json, parent_goal_id, parent_thread_id,
      client_request_id, result_summary, queue_seq, error_message, created_at, updated_at, started_at, settled_at, promoted_goal_id, promoted_at, supervision_fenced
    ) VALUES (?, NULL, ?, ?, '[]', 0, NULL, 'pi', NULL, NULL, 'auto_edit', ?, ?, ?, 'shared', '{}', ?, 'failed', NULL, 0, NULL, '{}', 'goal-a', ?, ?, NULL, NULL, NULL, ?, ?, ?, NULL, NULL, NULL, 0)`)
      .run(taskId, taskId, taskId, dir, dir, dir, tid, parent, taskId, now, now, now);
    store.linkTodoThread('todo-shared', tid);
    store.appendEvent(tid, 'turn-1', 'turn.started', { text: 'run check', userOrigin: 'person' });
    store.appendEvent(tid, 'turn-1', 'tool.end', { id: 'tl1', name: 'bash', file, exit_code: 1, status: 'failed', output });
    store.appendEvent(tid, 'turn-1', 'turn.done', { stopReason: 'end_turn' });
    dispatchAdmission(store, ledger.dispatch.getTask(taskId)!, tid, 'run check', null)('turn-1');
  };
  seed('task-main', 'goal-a-main', 'worker-main', 'ERROR: main check failed', 'src/owned.ts');
  seed('task-sib', 'goal-a-other', 'worker-sib', 'ERROR: sibling secret leaked', 'src/sibling.ts');

  assert.equal((await post('/api/loopx/rsi-mine', {}, '')).status, 401);
  assert.equal((await post('/api/loopx/rsi-mine', {}, readLink.token)).status, 403);
  assert.equal((await post('/api/loopx/rsi-reflect', {}, '')).status, 401);
  assert.equal((await post('/api/loopx/rsi-reflect', {}, readLink.token)).status, 403);

  const reqBase = { opt_in: true, goal_id: 'goal-a', unit_scope_id: 'goal:goal-a:goal-a-main', work_unit_id: 'todo-shared' };
  const rOff = await post('/api/loopx/rsi-mine', reqBase);
  assert.equal(rOff.status, 403);
  assert.equal((await rOff.json()).reason_code, 'opt_in_required');

  store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
  store.saveHubSetting('rsiFrictionMiner', { enabled: true });
  for (const bad of [
    { ...reqBase, work_unit_kind: 'bogus' },
    { ...reqBase, allowlisted_providers: 'raw' },
    { ...reqBase, allowlisted_providers: [] },
    { ...reqBase, allowlisted_source_classes: ['invalid_source'] },
    { ...reqBase, unit_scope_id: 'goal:goal-a:t1:extra' },
    { ...reqBase, unit_scope_id: 'goal:goal-a:' },
  ]) assert.equal((await post('/api/loopx/rsi-mine', bad)).status, 400);

  const rDeniedSrc = await post('/api/loopx/rsi-mine', { ...reqBase, allowlisted_source_classes: ['external_historical_recall'] });
  assert.equal(rDeniedSrc.status, 403);
  assert.equal((await rDeniedSrc.json()).reason_code, 'unallowlisted_source');

  const rMined = await post('/api/loopx/rsi-mine', { ...reqBase, allowlisted_source_classes: ['local_indexed_history'] });
  assert.equal(rMined.status, 200);
  const mined = await rMined.json();
  assert.equal(mined.ok, true);
  assert.equal(JSON.stringify(mined).includes('sibling'), false);
  assert.equal(JSON.stringify(mined).includes('loopx/chat/server.py'), false);
  assert.deepEqual(mined.proposal_candidates[0].draft.affected_artifacts, ['src/owned.ts']);

  const reflectBase = { window_id: 'W50', human_turns: 10, compensatory_turns: 4 };
  const sample = { window_id: 'W51', human_turns: 10, compensatory_turns: 2, adopted_count: 1, dismissed_count: 1, deferred_count: 0, open_count: 0, subtractive_adopted_count: 1, seven_day_recurrence_count: 0 };
  assert.equal((await post('/api/loopx/rsi-reflect', { goal_id: 'goal-a', baseline: { ...reflectBase, compensatory_turns: 11 }, current: sample })).status, 400);
  assert.equal((await post('/api/loopx/rsi-reflect', { goal_id: 'goal-a', baseline: reflectBase, current: { ...sample, subtractive_adopted_count: 2 } })).status, 400);
  const rRef = await post('/api/loopx/rsi-reflect', { goal_id: 'goal-a', baseline: reflectBase, current: sample });
  assert.equal(rRef.status, 200);
  assert.equal((await rRef.json()).qualified_window, true);

  const badWeek = { window_id: 'W51', human_turns: 10, compensatory_turns: 5, adopted_count: 1, dismissed_count: 4, deferred_count: 0, open_count: 0, subtractive_adopted_count: 1, seven_day_recurrence_count: 1 };
  const rSameWeek = await post('/api/loopx/rsi-reflect', { goal_id: 'goal-a', baseline: reflectBase, prior_week: badWeek, current: { ...badWeek, window_id: ' W51 ' } });
  assert.equal(rSameWeek.status, 200);
  const sameWeekJson = await rSameWeek.json();
  assert.equal(sameWeekJson.status, 'insufficient_data');
  assert.equal(sameWeekJson.qualified_window, false);
  assert.equal(sameWeekJson.halt_automatic_surfacing, false);

  const rEmptyWindow = await post('/api/loopx/rsi-reflect', { goal_id: 'goal-a', baseline: reflectBase, prior_week: { ...badWeek, window_id: '' }, current: { ...badWeek, window_id: 'W52' } });
  assert.equal(rEmptyWindow.status, 200);
  const emptyWindowJson = await rEmptyWindow.json();
  assert.equal(emptyWindowJson.qualified_window, false);
  assert.equal(emptyWindowJson.halt_automatic_surfacing, false);

  const rTwoDistinctWeeks = await post('/api/loopx/rsi-reflect', { goal_id: 'goal-a', baseline: reflectBase, prior_week: badWeek, current: { ...badWeek, window_id: 'W52' } });
  assert.equal(rTwoDistinctWeeks.status, 200);
  const twoWeeksJson = await rTwoDistinctWeeks.json();
  assert.equal(twoWeeksJson.qualified_window, true);
  assert.equal(twoWeeksJson.halt_automatic_surfacing, true);
  assert.deepEqual(twoWeeksJson.halt_reasons, ['two_consecutive_weeks_adoption_below_30pct', 'two_consecutive_weeks_no_compensatory_share_reduction']);

  // Year-qualified ISO weeks: adjacent 2026-W51 -> 2026-W52 and cross-year 2026-W53 -> 2027-W01 halt;
  // gapped 2026-W49 -> 2026-W52 or future/reversed 2026-W53 -> 2026-W52 must NOT claim two consecutive weeks.
  const isoBase = { window_id: '2026-W48', human_turns: 10, compensatory_turns: 4 };
  const rIsoAdjacent = await post('/api/loopx/rsi-reflect', {
    goal_id: 'goal-a',
    baseline: isoBase,
    prior_week: { ...badWeek, window_id: '2026-W51' },
    current: { ...badWeek, window_id: '2026-W52' },
  });
  assert.equal(rIsoAdjacent.status, 200);
  assert.equal((await rIsoAdjacent.json()).halt_automatic_surfacing, true);

  const rIsoCrossYear = await post('/api/loopx/rsi-reflect', {
    goal_id: 'goal-a',
    baseline: isoBase,
    prior_week: { ...badWeek, window_id: '2026-W53' },
    current: { ...badWeek, window_id: '2027-W01' },
  });
  assert.equal(rIsoCrossYear.status, 200);
  assert.equal((await rIsoCrossYear.json()).halt_automatic_surfacing, true);

  for (const nonConsecutivePrior of ['2026-W49', '2026-W53', '2025-W51', 'opaque-prior']) {
    const rNonConsecutive = await post('/api/loopx/rsi-reflect', {
      goal_id: 'goal-a',
      baseline: isoBase,
      prior_week: { ...badWeek, window_id: nonConsecutivePrior },
      current: { ...badWeek, window_id: '2026-W52' },
    });
    assert.equal(rNonConsecutive.status, 200);
    const body = await rNonConsecutive.json();
    assert.equal(body.qualified_window, true, `${nonConsecutivePrior} current window stays qualified`);
    assert.equal(body.halt_automatic_surfacing, false, `${nonConsecutivePrior} -> 2026-W52 is not consecutive`);
    assert.deepEqual(body.halt_reasons, []);
  }
});
