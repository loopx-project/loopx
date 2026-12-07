import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  EXPLORE_EVENT_SCHEMA_VERSION,
  fetchExploreHistoryPage,
  mergeExploreHistoryEvents,
  parseExploreHistoryPage,
  projectExploreComparison,
  type ExploreHistoryEvent,
  type RawExploreMeasurement,
} from '../src/loopx/explore';

function makeMeasurement(patch: Partial<RawExploreMeasurement> = {}): RawExploreMeasurement {
  return {
    metric: 'pass_rate',
    value: 0.75,
    unit: 'ratio',
    higher_is_better: true,
    comparison_scope: 'smoke-suite',
    input_revision: 'rev-1',
    evaluation_ref: 'eval://v1',
    candidate_ref: 'arm-a',
    evidence_ref: 'ev://arm-a',
    ...patch,
  };
}

function makeEvent(patch: Partial<ExploreHistoryEvent> = {}): ExploreHistoryEvent {
  return {
    schema_version: EXPLORE_EVENT_SCHEMA_VERSION,
    event_id: 'evt-1',
    goal_id: 'goal-1',
    event_kind: 'finding',
    result_id: 'res-1',
    recorded_at: '2026-12-05T01:00:00Z',
    title: 'Arm A finding',
    summary: 'Summary A',
    status: 'completed',
    node_kind: 'experiment',
    blocked_reason: '',
    parent_id: '',
    node_id: 'node-1',
    from_node: '',
    to_node: '',
    edge_type: '',
    agent_id: 'researcher',
    run_id: 'run-1',
    evidence_refs: ['ev://arm-a'],
    supersedes: '',
    confidence: 0.85,
    ...patch,
  };
}

test('parseExploreHistoryPage fails closed on goal mismatch, schema mismatch, or invalid totals', () => {
  assert.throws(() => parseExploreHistoryPage({ ok: false, goal_id: 'goal-1', items: [], total: 0, next_cursor: null }, 'goal-1'));
  assert.throws(() => parseExploreHistoryPage({ ok: true, goal_id: 'other-goal', items: [], total: 0, next_cursor: null }, 'goal-1'));
  assert.throws(() => parseExploreHistoryPage({ ok: true, goal_id: 'goal-1', items: [], total: -1, next_cursor: null }, 'goal-1'));
  assert.throws(() => parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [makeEvent({ schema_version: 'unexpected_v9' })],
    total: 1,
    next_cursor: null,
  }, 'goal-1'));
  assert.throws(() => parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [makeEvent({ goal_id: 'wrong-goal' })],
    total: 1,
    next_cursor: null,
  }, 'goal-1'));
});

test('mergeExploreHistoryEvents deduplicates identical events and rejects conflicting replay', () => {
  const first = makeEvent({ event_id: 'evt-1', title: 'Original' });
  const duplicate = makeEvent({ event_id: 'evt-1', title: 'Original' });
  const conflict = makeEvent({ event_id: 'evt-1', title: 'Mutated' });

  const merged = mergeExploreHistoryEvents([first], [duplicate], 'goal-1');
  assert.equal(merged.length, 1);
  assert.throws(() => mergeExploreHistoryEvents([first], [conflict], 'goal-1'));
});

test('projectExploreComparison keeps incompatible scopes separate, preserves ties, distinguishes null from zero, and attaches superseded revisions', () => {
  const events: ExploreHistoryEvent[] = [
    makeEvent({
      event_id: 'evt-a',
      result_id: 'res-a',
      title: 'Arm A',
      measurements: [makeMeasurement({ candidate_ref: 'arm-a', value: 0.9 })],
    }),
    makeEvent({
      event_id: 'evt-b',
      result_id: 'res-b',
      title: 'Arm B (tied)',
      measurements: [makeMeasurement({ candidate_ref: 'arm-b', value: 0.9, evidence_ref: 'ev://arm-b' })],
    }),
    makeEvent({
      event_id: 'evt-c',
      result_id: 'res-c',
      title: 'Arm C (zero score)',
      status: 'blocked',
      blocked_reason: 'Regression on corner cases',
      measurements: [makeMeasurement({ candidate_ref: 'arm-c', value: 0, evidence_ref: 'ev://arm-c' })],
    }),
    makeEvent({
      event_id: 'evt-d',
      result_id: 'res-d',
      title: 'Arm D (unmeasured)',
      measurements: [makeMeasurement({ candidate_ref: 'arm-d', value: null, evidence_ref: 'ev://arm-d' })],
    }),
    makeEvent({
      event_id: 'evt-scope-2',
      result_id: 'res-scope-2',
      title: 'Arm A on rev-2',
      measurements: [makeMeasurement({
        candidate_ref: 'arm-a',
        input_revision: 'rev-2',
        value: 0.95,
        evidence_ref: 'ev://arm-a-rev2',
      })],
    }),
    makeEvent({
      event_id: 'evt-lower-1',
      result_id: 'res-lat-1',
      title: 'Latency v1 (superseded)',
      measurements: [makeMeasurement({
        metric: 'p95_latency',
        unit: 'ms',
        higher_is_better: false,
        candidate_ref: 'arm-a',
        value: 180,
        evidence_ref: 'ev://lat-1',
      })],
    }),
    makeEvent({
      event_id: 'evt-lower-2',
      result_id: 'res-lat-2',
      supersedes: 'res-lat-1',
      title: 'Latency v2 (revised)',
      measurements: [makeMeasurement({
        metric: 'p95_latency',
        unit: 'ms',
        higher_is_better: false,
        candidate_ref: 'arm-b',
        value: 120,
        evidence_ref: 'ev://lat-2',
      })],
    }),
  ];

  const projection = projectExploreComparison(events, 'goal-1', 8);
  assert.equal(projection.complete, false);
  assert.equal(projection.loadedEvents, 7);
  assert.equal(projection.totalEvents, 8);
  assert.equal(projection.historicalBestNotAccepted, true);
  assert.equal(projection.comparisonGroups.length, 3, 'rev-1, rev-2, and p95_latency stay in 3 distinct groups');

  const rev1 = projection.comparisonGroups.find(g => g.metric === 'pass_rate' && g.inputRevision === 'rev-1')!;
  assert.equal(rev1.hasTie, true);
  assert.equal(rev1.leaderCount, 2);
  assert.equal(rev1.bestValue, 0.9);
  assert.equal(rev1.measuredCount, 3);
  assert.equal(rev1.unmeasuredCount, 1);

  const armA = rev1.arms.find(a => a.candidateRef === 'arm-a')!;
  const armB = rev1.arms.find(a => a.candidateRef === 'arm-b')!;
  const armC = rev1.arms.find(a => a.candidateRef === 'arm-c')!;
  const armD = rev1.arms.find(a => a.candidateRef === 'arm-d')!;
  assert.equal(armA.isLeader, true);
  assert.equal(armA.isTiedLeader, true);
  assert.equal(armB.isLeader, true);
  assert.equal(armB.isTiedLeader, true);
  assert.equal(armC.value, 0);
  assert.ok(Math.abs((armC.deltaFromBest ?? 0) - (-0.9)) < 1e-9);
  assert.equal(armD.value, null);
  assert.equal(armD.deltaFromBest, null);

  const lat = projection.comparisonGroups.find(g => g.metric === 'p95_latency')!;
  assert.equal(lat.bestValue, 120);
  const latV1 = lat.arms.find(a => a.findingId === 'res-lat-1')!;
  const latV2 = lat.arms.find(a => a.findingId === 'res-lat-2')!;
  assert.equal(latV1.superseded, true);
  assert.equal(latV1.deltaFromBest, -60);
  assert.equal(latV2.isLeader, true);
  assert.equal(latV2.deltaFromBest, 0);

  const latFinding = projection.findings.find(f => f.resultId === 'res-lat-2')!;
  assert.equal(latFinding.revisions.length, 2, 'superseded revision remains inline under its head finding');
  assert.equal(latFinding.revisions[0].resultId, 'res-lat-1');
  assert.equal(latFinding.revisions[0].superseded, true);
});

test('fetchExploreHistoryPage sends GET only and surfaces cursor/409 errors', async () => {
  const saved = globalThis.fetch;
  const calls: { url: string; method: string; auth?: string }[] = [];
  globalThis.fetch = async (input, init) => {
    calls.push({
      url: String(input),
      method: init?.method ?? 'GET',
      auth: (init?.headers as Record<string, string> | undefined)?.Authorization,
    });
    if (String(input).includes('cursor=expired')) {
      return Response.json({ error: 'cursor expired', error_code: 'cursor_expired' }, { status: 409 });
    }
    return Response.json({
      ok: true,
      goal_id: 'goal-1',
      items: [makeEvent()],
      total: 2,
      next_cursor: 'page-2',
    });
  };
  try {
    const page = await fetchExploreHistoryPage('tok-1', 'goal-1', null);
    assert.equal(calls[0].method, 'GET');
    assert.equal(calls[0].auth, 'Bearer tok-1');
    assert.ok(calls[0].url.includes('/api/loopx/api/chat/explore-results?goal_id=goal-1&view=history'));
    assert.equal(page.nextCursor, 'page-2');
    assert.equal(page.total, 2);

    await assert.rejects(() => fetchExploreHistoryPage('tok-1', 'goal-1', 'expired'));
  } finally {
    globalThis.fetch = saved;
  }
});

test('parseExploreHistoryPage and projectExploreComparison enforce canonical measurement fields, confidence bounds, result_id folding, non-superseded leaders, and execution_observation alignment', () => {
  assert.throws(() => parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [makeEvent({
      measurements: [{ metric: 'accuracy', value: 0.9, unit: 'ratio', higher_is_better: true } as unknown as RawExploreMeasurement],
    })],
    total: 1,
    next_cursor: null,
  }, 'goal-1'), /missing or unsupported/);

  assert.throws(() => parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [makeEvent({ confidence: 1.5 })],
    total: 1,
    next_cursor: null,
  }, 'goal-1'), /Invalid Explore history evidence/);

  const events: ExploreHistoryEvent[] = [
    // Same result_id revision folding without explicit supersedes + superseded arm has lower latency (50ms) than active (120ms)
    makeEvent({
      event_id: 'evt-same-old',
      result_id: 'res-shared',
      title: 'Shared latency pilot (superseded by same result_id)',
      recorded_at: '2026-12-05T01:00:00Z',
      measurements: [makeMeasurement({
        metric: 'latency',
        unit: 'ms',
        higher_is_better: false,
        candidate_ref: 'arm-pilot',
        value: 50,
        evidence_ref: 'ev://pilot',
      })],
    }),
    makeEvent({
      event_id: 'evt-same-new',
      result_id: 'res-shared',
      title: 'Shared latency verified',
      recorded_at: '2026-12-05T01:10:00Z',
      measurements: [makeMeasurement({
        metric: 'latency',
        unit: 'ms',
        higher_is_better: false,
        candidate_ref: 'arm-verified',
        value: 120,
        evidence_ref: 'ev://verified',
      })],
    }),
    // Contradictory execution_observation (evidence_ref !== result_ref) stays in findings but is excluded from numeric comparison
    makeEvent({
      event_id: 'evt-contradictory',
      result_id: 'res-contradictory',
      title: 'Contradictory execution attribution',
      execution_observation: {
        schema_version: 'explore_execution_observation_v0',
        candidate_sha256: 'a'.repeat(64),
        input_revision: 'rev-1',
        planned_method_id: 'bench_eval',
        executed_method_id: 'bench_eval',
        change_reason: null,
        elapsed_seconds: 1.5,
        limit_seconds: 30,
        search_iterations: 2,
        stop_reason: 'process_exit:0',
        evidence_refs: ['ev://actual-output'],
        result_ref: 'ev://actual-output',
        result_candidate_sha256: 'a'.repeat(64),
      },
      measurements: [makeMeasurement({
        metric: 'latency',
        unit: 'ms',
        higher_is_better: false,
        candidate_ref: 'arm-mismatched',
        value: 10,
        evidence_ref: 'ev://claimed-other',
      })],
    }),
  ];

  const projection = projectExploreComparison(events, 'goal-1');
  assert.equal(projection.findings.length, 2, 'same result_id events fold into one head finding');
  const folded = projection.findings.find(f => f.resultId === 'res-shared')!;
  assert.equal(folded.eventId, 'evt-same-new');
  assert.equal(folded.revisions.length, 2);
  assert.equal(folded.revisions[0].superseded, true);
  assert.equal(folded.revisions[1].superseded, false);

  const group = projection.comparisonGroups[0];
  assert.equal(group.bestValue, 120, 'superseded 50ms and contradictory 10ms must not set bestValue');
  assert.equal(group.arms.some(a => a.candidateRef === 'arm-mismatched'), false, 'contradictory measurement is isolated');
  const pilotArm = group.arms.find(a => a.candidateRef === 'arm-pilot')!;
  const activeArm = group.arms.find(a => a.candidateRef === 'arm-verified')!;
  assert.equal(pilotArm.superseded, true);
  assert.equal(pilotArm.isLeader, false);
  assert.equal(activeArm.isLeader, true);
});

test('projectExploreComparison computes leaderCount and tie status by distinct candidateRef across duplicate-best observations', () => {
  const repeatedSameCandidate: ExploreHistoryEvent[] = [
    makeEvent({
      event_id: 'evt-a1',
      result_id: 'res-a1',
      title: 'Run 1 of A',
      measurements: [makeMeasurement({ metric: 'score', unit: 'pts', candidate_ref: 'cand-A', value: 9, evidence_ref: 'ev://a1' })],
    }),
    makeEvent({
      event_id: 'evt-a2',
      result_id: 'res-a2',
      title: 'Run 2 of A',
      measurements: [makeMeasurement({ metric: 'score', unit: 'pts', candidate_ref: 'cand-A', value: 9, evidence_ref: 'ev://a2' })],
    }),
    makeEvent({
      event_id: 'evt-c',
      result_id: 'res-c',
      title: 'Run of C',
      measurements: [makeMeasurement({ metric: 'score', unit: 'pts', candidate_ref: 'cand-C', value: 7, evidence_ref: 'ev://c' })],
    }),
  ];

  const aac = projectExploreComparison(repeatedSameCandidate, 'goal-1');
  assert.equal(aac.comparisonGroups.length, 1);
  const aacGroup = aac.comparisonGroups[0];
  assert.equal(aacGroup.arms.length, 3, 'both A observations and C stay visible');
  assert.deepEqual(aacGroup.arms.filter(a => a.candidateRef === 'cand-A').map(a => a.evidenceRef).sort(), ['ev://a1', 'ev://a2']);
  assert.equal(aacGroup.leaderCount, 1, 'same candidate repeating top score counts as 1 leader');
  assert.equal(aacGroup.hasTie, false);
  assert.ok(aacGroup.arms.filter(a => a.candidateRef === 'cand-A').every(a => a.isLeader && !a.isTiedLeader));

  const distinctTie: ExploreHistoryEvent[] = [
    repeatedSameCandidate[0],
    makeEvent({
      event_id: 'evt-b',
      result_id: 'res-b',
      title: 'Run of B',
      measurements: [makeMeasurement({ metric: 'score', unit: 'pts', candidate_ref: 'cand-B', value: 9, evidence_ref: 'ev://b' })],
    }),
    repeatedSameCandidate[2],
  ];

  const abc = projectExploreComparison(distinctTie, 'goal-1');
  const abcGroup = abc.comparisonGroups[0];
  assert.equal(abcGroup.leaderCount, 2, 'two distinct candidates with best score tie');
  assert.equal(abcGroup.hasTie, true);
  assert.ok(abcGroup.arms.filter(a => a.isLeader).every(a => a.isTiedLeader));
});

test('parseExploreHistoryPage enforces Core isExploreEvidenceRef grammar across all four opaque reference fields', () => {
  const valid = parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [makeEvent({
      measurements: [makeMeasurement({
        comparison_scope: 'scope:read_path/v1',
        evaluation_ref: 'eval:suite-1.0',
        candidate_ref: 'candidate:a',
        evidence_ref: 'result:ev_1/node-2',
        value: 9,
      })],
    })],
    total: 1,
    next_cursor: null,
  }, 'goal-1');
  assert.equal(valid.items[0].measurements?.[0].candidate_ref, 'candidate:a');

  for (const [field, badValue] of [
    ['candidate_ref', 'candidate a'],
    ['comparison_scope', 'scope with space'],
    ['evaluation_ref', 'eval?query=1'],
    ['evidence_ref', '/leading-slash'],
  ] as const) {
    assert.throws(() => parseExploreHistoryPage({
      ok: true,
      goal_id: 'goal-1',
      items: [makeEvent({
        measurements: [makeMeasurement({ [field]: badValue })],
      })],
      total: 1,
      next_cursor: null,
    }, 'goal-1'), /requires an opaque reference/);
  }
});

test('parseExploreHistoryPage rejects duplicate candidate/metric/scope inside one finding while keeping cross-finding repeats', () => {
  // 1. Single valid measurement (score 2) passes
  const validSingle = parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [makeEvent({
      event_id: 'evt-1',
      result_id: 'res-1',
      measurements: [makeMeasurement({ metric: 'score', unit: 'pts', candidate_ref: 'cand-A', value: 2, evidence_ref: 'ev://1' })],
    })],
    total: 1,
    next_cursor: null,
  }, 'goal-1');
  assert.equal(validSingle.items[0].measurements?.[0].value, 2);

  // 2. Same finding appending duplicate candidate/metric/scope declaration (score 99) fails closed matching Core
  assert.throws(() => parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [makeEvent({
      event_id: 'evt-dup',
      result_id: 'res-dup',
      measurements: [
        makeMeasurement({ metric: 'score', unit: 'pts', candidate_ref: 'cand-A', value: 2, evidence_ref: 'ev://1' }),
        makeMeasurement({ metric: 'score', unit: 'pts', candidate_ref: 'cand-A', value: 99, evidence_ref: 'ev://2' }),
      ],
    })],
    total: 1,
    next_cursor: null,
  }, 'goal-1'), /duplicated/);

  // 2b. Empty / >8 / unsupported measurement fields also fail closed matching Core normalizeExploreMeasurements
  assert.throws(() => parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [makeEvent({ measurements: [] })],
    total: 1,
    next_cursor: null,
  }, 'goal-1'), /one to eight/);
  assert.throws(() => parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [makeEvent({
      measurements: [{ ...makeMeasurement(), extra_field: 'nope' } as unknown as RawExploreMeasurement],
    })],
    total: 1,
    next_cursor: null,
  }, 'goal-1'), /missing or unsupported/);

  // 3. Repeated declarations across TWO different findings remain valid and readable with 1 unique leader
  const crossFinding = parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [
      makeEvent({
        event_id: 'evt-a1',
        result_id: 'res-a1',
        title: 'Run 1',
        measurements: [makeMeasurement({ metric: 'score', unit: 'pts', candidate_ref: 'cand-A', value: 2, evidence_ref: 'ev://1' })],
      }),
      makeEvent({
        event_id: 'evt-a2',
        result_id: 'res-a2',
        title: 'Run 2',
        measurements: [makeMeasurement({ metric: 'score', unit: 'pts', candidate_ref: 'cand-A', value: 9, evidence_ref: 'ev://2' })],
      }),
    ],
    total: 2,
    next_cursor: null,
  }, 'goal-1');
  const projection = projectExploreComparison(crossFinding.items, 'goal-1');
  assert.equal(projection.comparisonGroups[0].arms.length, 2);
  assert.equal(projection.comparisonGroups[0].bestValue, 9);
  assert.equal(projection.comparisonGroups[0].leaderCount, 1);
  assert.equal(projection.comparisonGroups[0].hasTie, false);
});

test('parseExploreHistoryPage and mergeExploreHistoryEvents enforce canonical execution_observation validation and key-order-independent replay', () => {
  const shaA = '1'.repeat(64);
  const shaB = '2'.repeat(64);
  const validObsOrder1 = {
    schema_version: 'explore_execution_observation_v0',
    candidate_sha256: shaA,
    input_revision: 'rev-1',
    planned_method_id: 'bench_eval',
    executed_method_id: 'bench_eval',
    change_reason: null,
    elapsed_seconds: 4.5,
    limit_seconds: 30,
    search_iterations: 3,
    stop_reason: 'process_exit:0',
    evidence_refs: ['ev://b', 'ev://a'],
    result_ref: 'ev://a',
    result_candidate_sha256: shaA,
    verification_evidence: {
      host: 'host-1',
      baseline: { ref: 'ev://b', sha256: shaA },
    },
  };
  const validObsOrder2 = {
    verification_evidence: {
      baseline: { sha256: shaA, ref: 'ev://b' },
      host: 'host-1',
    },
    result_candidate_sha256: shaA,
    result_ref: 'ev://a',
    evidence_refs: ['ev://a', 'ev://b'],
    stop_reason: 'process_exit:0',
    search_iterations: 3,
    limit_seconds: 30,
    elapsed_seconds: 4.5,
    change_reason: null,
    executed_method_id: 'bench_eval',
    planned_method_id: 'bench_eval',
    input_revision: 'rev-1',
    candidate_sha256: shaA,
    schema_version: 'explore_execution_observation_v0',
  };

  // 1. Mismatched result_candidate_sha256 rejected fail-closed in both parser and comparison projection
  const badObs = { ...validObsOrder1, result_candidate_sha256: shaB };
  assert.throws(() => parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [makeEvent({
      event_id: 'evt-bad-obs',
      execution_observation: badObs,
      measurements: [makeMeasurement({ value: 2, candidate_ref: 'cand-A', evidence_ref: 'ev://a' })],
    })],
    total: 1,
    next_cursor: null,
  }, 'goal-1'), /executed candidate/);

  assert.throws(() => projectExploreComparison([makeEvent({
    event_id: 'evt-bad-obs',
    execution_observation: badObs,
    measurements: [makeMeasurement({ value: 2, candidate_ref: 'cand-A', evidence_ref: 'ev://a' })],
  })], 'goal-1'), /executed candidate/);

  // 2. Same event_id replayed with different execution_observation key order deduplicates cleanly
  const page1 = parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [makeEvent({
      event_id: 'evt-replay',
      execution_observation: validObsOrder1,
      measurements: [makeMeasurement({ value: 2, candidate_ref: 'cand-A', evidence_ref: 'ev://a' })],
    })],
    total: 2,
    next_cursor: 'c2',
  }, 'goal-1');
  const page2Reordered = parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [makeEvent({
      event_id: 'evt-replay',
      execution_observation: validObsOrder2,
      measurements: [makeMeasurement({ value: 2, candidate_ref: 'cand-A', evidence_ref: 'ev://a' })],
    })],
    total: 2,
    next_cursor: null,
  }, 'goal-1');
  const deduped = mergeExploreHistoryEvents(page1.items, page2Reordered.items, 'goal-1');
  assert.equal(deduped.length, 1);

  // 3. Changing elapsed_seconds on the same event_id still throws conflicting_replay (409)
  const page2ElapsedChanged = parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [makeEvent({
      event_id: 'evt-replay',
      execution_observation: { ...validObsOrder2, elapsed_seconds: 9.9 },
      measurements: [makeMeasurement({ value: 2, candidate_ref: 'cand-A', evidence_ref: 'ev://a' })],
    })],
    total: 2,
    next_cursor: null,
  }, 'goal-1');
  assert.throws(() => mergeExploreHistoryEvents(page1.items, page2ElapsedChanged.items, 'goal-1'), /Conflicting replay/);
});

test('parseExploreHistoryPage and projectExploreComparison validate work_yardstick binding goal_id and agent_id ownership', () => {
  const makeYardstick = (bindingPatch: Record<string, unknown> = {}) => ({
    decision: {
      schema_version: 'work_yardstick_decision_v0',
      target: { summary: 'Improve eval score', scope: 'smoke-suite', acceptance_ref: 'eval://v1' },
      authoritative: {
        metric: 'score',
        unit: 'pts',
        higher_is_better: true,
        comparison_scope: 'smoke-suite',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://v1',
      },
      proxy: null,
      counterevidence_refs: [],
      next_action: { method_id: 'bench_eval', reason: 'Run baseline', cost_bound: '120s' },
      prior_finding_id: null,
    },
    binding: {
      goal_id: 'goal-1',
      agent_id: 'researcher',
      todo_id: 'todo_1',
      turn_instance_id: 'turn_1',
      ...bindingPatch,
    },
  });

  // 1. Matching goal_id + agent_id parses cleanly and ranks candidate score 2 as leader
  const matchedEvent = makeEvent({
    event_id: 'evt-yardstick-ok',
    result_id: 'res-yardstick-ok',
    agent_id: 'researcher',
    work_yardstick: makeYardstick(),
    measurements: [makeMeasurement({ metric: 'score', unit: 'pts', candidate_ref: 'cand-A', value: 2 })],
  });
  const parsedPage = parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [matchedEvent],
    total: 1,
    next_cursor: null,
  }, 'goal-1');
  assert.equal(parsedPage.items.length, 1);
  const projection = projectExploreComparison(parsedPage.items, 'goal-1');
  assert.equal(projection.comparisonGroups[0].bestValue, 2);
  assert.equal(projection.comparisonGroups[0].arms[0].isLeader, true);

  // 2. Different binding.goal_id fails closed in both page parsing and comparison projection
  const wrongGoalEvent = makeEvent({
    event_id: 'evt-yardstick-bad-goal',
    result_id: 'res-yardstick-bad-goal',
    agent_id: 'researcher',
    work_yardstick: makeYardstick({ goal_id: 'other-goal' }),
    measurements: [makeMeasurement({ metric: 'score', unit: 'pts', candidate_ref: 'cand-A', value: 2 })],
  });
  assert.throws(() => parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [wrongGoalEvent],
    total: 1,
    next_cursor: null,
  }, 'goal-1'), /Goal or Agent identity/);
  assert.throws(() => projectExploreComparison([wrongGoalEvent], 'goal-1'), /Goal or Agent identity/);

  // 3. Different binding.agent_id fails closed in both page parsing and comparison projection
  const wrongAgentEvent = makeEvent({
    event_id: 'evt-yardstick-bad-agent',
    result_id: 'res-yardstick-bad-agent',
    agent_id: 'researcher',
    work_yardstick: makeYardstick({ agent_id: 'other-agent' }),
    measurements: [makeMeasurement({ metric: 'score', unit: 'pts', candidate_ref: 'cand-A', value: 2 })],
  });
  assert.throws(() => parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [wrongAgentEvent],
    total: 1,
    next_cursor: null,
  }, 'goal-1'), /Goal or Agent identity/);
  assert.throws(() => projectExploreComparison([wrongAgentEvent], 'goal-1'), /Goal or Agent identity/);
});

test('parseExploreHistoryPage and projectExploreComparison reject missing result_id and invalid required or typed Core event fields', () => {
  const withoutResultId = { ...makeEvent({ measurements: [makeMeasurement({ metric: 'score', unit: 'pts', candidate_ref: 'cand-A', value: 2 })] }) } as Record<string, unknown>;
  delete withoutResultId.result_id;
  assert.throws(() => parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [withoutResultId],
    total: 1,
    next_cursor: null,
  }, 'goal-1'), /identity mismatch/);
  assert.throws(() => projectExploreComparison([withoutResultId as unknown as ExploreHistoryEvent], 'goal-1'), /identity mismatch/);

  for (const field of ['event_id', 'result_id', 'event_kind', 'recorded_at', 'title'] as const) {
    assert.throws(() => parseExploreHistoryPage({
      ok: true,
      goal_id: 'goal-1',
      items: [makeEvent({ [field]: '' })],
      total: 1,
      next_cursor: null,
    }, 'goal-1'), /identity mismatch/);
  }

  // Optional Core string/list fields with wrong types also fail closed instead of coercing to empty
  assert.throws(() => parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [makeEvent({ summary: 123 as unknown as string })],
    total: 1,
    next_cursor: null,
  }, 'goal-1'), /Invalid Explore history evidence/);
  assert.throws(() => parseExploreHistoryPage({
    ok: true,
    goal_id: 'goal-1',
    items: [makeEvent({ evidence_refs: null as unknown as string[] })],
    total: 1,
    next_cursor: null,
  }, 'goal-1'), /Invalid Explore history evidence/);
});

test('projectExploreComparison derives supersession from full history before filtering visible events', () => {
  const events: ExploreHistoryEvent[] = [
    makeEvent({
      event_id: 'evt-old-finding',
      result_id: 'res-old',
      title: 'Legacy Hypothesis Alpha',
      measurements: [makeMeasurement({ candidate_ref: 'cand-old', value: 0.95, evidence_ref: 'ev://old' })],
    }),
    makeEvent({
      event_id: 'evt-new-finding',
      result_id: 'res-new',
      supersedes: 'evt-old-finding',
      title: 'Corrected Conclusion Beta',
      measurements: [makeMeasurement({ candidate_ref: 'cand-new', value: 0.80, evidence_ref: 'ev://new' })],
    }),
    makeEvent({
      event_id: 'evt-old-node',
      event_kind: 'node',
      result_id: 'node-old',
      node_id: 'node-old',
      title: 'Initial Search Node',
    }),
    makeEvent({
      event_id: 'evt-new-node',
      event_kind: 'node',
      result_id: 'node-new',
      node_id: 'node-new',
      supersedes: 'evt-old-node',
      title: 'Revised Search Node',
    }),
  ];

  const filtered = projectExploreComparison(
    events,
    'goal-1',
    events.length,
    new Set(['evt-old-finding', 'evt-old-node']),
  );

  assert.equal(filtered.findings.length, 1);
  assert.equal(filtered.findings[0]!.eventId, 'evt-old-finding');
  assert.equal(filtered.findings[0]!.superseded, true);
  assert.equal(filtered.findings[0]!.revisions.length, 1);
  assert.equal(filtered.findings[0]!.revisions[0]!.superseded, true);

  assert.equal(filtered.nodes.length, 1);
  assert.equal(filtered.nodes[0]!.eventId, 'evt-old-node');
  assert.equal(filtered.nodes[0]!.superseded, true);

  assert.equal(filtered.comparisonGroups.length, 1);
  assert.equal(filtered.comparisonGroups[0]!.arms.length, 1);
  assert.equal(filtered.comparisonGroups[0]!.arms[0]!.superseded, true);
  assert.equal(filtered.comparisonGroups[0]!.arms[0]!.isLeader, false);
  assert.equal(filtered.comparisonGroups[0]!.bestValue, 0.80);
});
