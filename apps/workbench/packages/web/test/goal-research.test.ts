import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { GoalDetails } from '../src/components/GoalDetails';
import { GoalResearch } from '../src/components/GoalResearch';
import type { LoopxGoal } from '../src/loopx/status';
import { t } from '../src/i18n';
import { EXPLORE_EVENT_SCHEMA_VERSION, type ExploreHistoryEvent } from '../src/loopx/explore';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));

const goal: LoopxGoal = {
  goalId: 'g-res',
  title: 'Research Goal',
  status: 'connected_without_run',
  activationState: 'active',
  objective: 'Compare candidate arms',
  parentId: null,
  agents: ['researcher'],
  lifecyclePhase: null,
  updatedAt: null,
};

function makeFinding(patch: Partial<ExploreHistoryEvent>): ExploreHistoryEvent {
  return {
    schema_version: EXPLORE_EVENT_SCHEMA_VERSION,
    event_id: 'evt-1',
    goal_id: 'g-res',
    event_kind: 'finding',
    result_id: 'res-1',
    recorded_at: '2026-12-05T02:00:00Z',
    title: 'Arm A',
    summary: 'Summary text',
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
    evidence_refs: ['ev://a'],
    supersedes: '',
    confidence: 0.9,
    ...patch,
  };
}

test('GoalDetails deep-link section=research opens and reads only Explore history', async () => {
  const saved = globalThis.fetch;
  const requests: { url: string; method: string }[] = [];
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async (input, init) => {
    requests.push({ url: String(input), method: init?.method ?? 'GET' });
    return Response.json({ ok: true, goal_id: 'g-res', items: [], total: 0, next_cursor: null });
  };
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        goalId: 'g-res',
        goal,
        threads: [],
        section: 'research',
        onBrowseFiles() {},
      }));
      await tick();
    });
    const toggles = renderer!.root.findAllByProps({ className: 'goal-detail-toggle' });
    assert.deepEqual(toggles.map(button => button.props['aria-expanded']), [false, false, false, false, false, true, false, false]);
    assert.equal(requests.length, 1);
    assert.equal(requests[0].method, 'GET');
    assert.ok(requests[0].url.includes('explore-results?goal_id=g-res&view=history'));
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.research.empty')));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch renders multi-arm comparison, ties, unmeasured vs zero, candidate filter, load more, and subview switch', async () => {
  const saved = globalThis.fetch;
  const calls: string[] = [];
  let renderer: ReactTestRenderer | undefined;

  const page1Items: ExploreHistoryEvent[] = [
    makeFinding({
      event_id: 'e1',
      result_id: 'r1',
      title: 'Arm Alpha',
      measurements: [{
        metric: 'accuracy',
        value: 0.92,
        unit: 'ratio',
        higher_is_better: true,
        comparison_scope: 'benchmark-a',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://main',
        candidate_ref: 'arm-alpha',
        evidence_ref: 'ev://alpha',
      }],
    }),
    makeFinding({
      event_id: 'e2',
      result_id: 'r2',
      title: 'Arm Beta (tied)',
      measurements: [{
        metric: 'accuracy',
        value: 0.92,
        unit: 'ratio',
        higher_is_better: true,
        comparison_scope: 'benchmark-a',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://main',
        candidate_ref: 'arm-beta',
        evidence_ref: 'ev://beta',
      }],
    }),
    makeFinding({
      event_id: 'e3',
      result_id: 'r3',
      title: 'Arm Gamma (zero)',
      status: 'blocked',
      blocked_reason: 'Timeout on verifier',
      measurements: [{
        metric: 'accuracy',
        value: 0,
        unit: 'ratio',
        higher_is_better: true,
        comparison_scope: 'benchmark-a',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://main',
        candidate_ref: 'arm-gamma',
        evidence_ref: 'ev://gamma',
      }],
    }),
  ];

  const page2Items: ExploreHistoryEvent[] = [
    makeFinding({
      event_id: 'e4',
      result_id: 'r4',
      title: 'Arm Delta (unmeasured)',
      measurements: [{
        metric: 'accuracy',
        value: null,
        unit: 'ratio',
        higher_is_better: true,
        comparison_scope: 'benchmark-a',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://main',
        candidate_ref: 'arm-delta',
        evidence_ref: 'ev://delta',
      }],
    }),
    makeFinding({
      event_id: 'e5',
      result_id: 'r5',
      title: 'Different scope arm',
      measurements: [{
        metric: 'accuracy',
        value: 0.99,
        unit: 'ratio',
        higher_is_better: true,
        comparison_scope: 'benchmark-b',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://main',
        candidate_ref: 'arm-alpha',
        evidence_ref: 'ev://alpha-b',
      }],
    }),
  ];

  globalThis.fetch = async input => {
    const url = String(input);
    calls.push(url);
    if (url.includes('cursor=c2')) {
      return Response.json({ ok: true, goal_id: 'g-res', items: page2Items, total: 5, next_cursor: null });
    }
    return Response.json({ ok: true, goal_id: 'g-res', items: page1Items, total: 5, next_cursor: 'c2' });
  };

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });

    const html1 = JSON.stringify(renderer!.toJSON());
    assert.match(html1, /arm-alpha/);
    assert.match(html1, /arm-beta/);
    assert.match(html1, /arm-gamma/);
    assert.match(html1, new RegExp(t('loopx.research.tiedLeader')));
    assert.match(html1, new RegExp(t('loopx.research.comparisonFootnote')));
    assert.equal(renderer!.root.findAllByProps({ className: 'goal-research-banner' }).length, 1);

    const loadMore = renderer!.root.findAll(node => node.type === 'button' && node.children.includes(t('loopx.research.loadMore')))[0];
    await act(async () => {
      loadMore.props.onClick();
      await tick();
    });

    assert.equal(calls.length, 2);
    assert.equal(renderer!.root.findAllByProps({ className: 'goal-research-banner' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ className: 'goal-research-group' }).length, 2, 'incompatible scopes keep separate groups');

    const html2 = JSON.stringify(renderer!.toJSON());
    assert.match(html2, new RegExp(t('loopx.research.unmeasured')));
    assert.match(html2, /0 ratio/);

    const filterGamma = renderer!.root.findAll(node => node.type === 'button' && node.children.includes('arm-gamma'))[0];
    await act(async () => {
      filterGamma.props.onClick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ className: 'goal-research-group' }).length, 1, 'benchmark-b group has no arm-gamma so hides cleanly');

    const findingsTab = renderer!.root.findAll(node => node.type === 'button' && node.children.includes(t('loopx.research.subviewFindings')))[0];
    await act(async () => {
      findingsTab.props.onClick();
      await tick();
    });
    assert.match(JSON.stringify(renderer!.toJSON()), /Timeout on verifier/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch surfaces 409/503 failures honestly with retry recovery', async () => {
  const saved = globalThis.fetch;
  let mode: 'conflict' | 'unavailable' | 'ok' = 'conflict';
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async () => {
    if (mode === 'conflict') return Response.json({ error: 'cursor expired', error_code: 'cursor_expired' }, { status: 409 });
    if (mode === 'unavailable') return Response.json({ error: 'backend down', error_code: 'service_unavailable' }, { status: 503 });
    return Response.json({
      ok: true,
      goal_id: 'g-res',
      items: [makeFinding({ event_id: 'node-1', event_kind: 'node', title: 'Exploration Node 1', summary: 'First step' })],
      total: 1,
      next_cursor: null,
    });
  };
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.research.errorConflict')));
    assert.doesNotMatch(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.research.empty')));

    mode = 'unavailable';
    const retry1 = renderer!.root.findAll(node => node.type === 'button' && node.children.includes(t('common.retry')))[0];
    await act(async () => {
      retry1.props.onClick();
      await tick();
    });
    assert.match(JSON.stringify(renderer!.toJSON()), /backend down/);

    mode = 'ok';
    const retry2 = renderer!.root.findAll(node => node.type === 'button' && node.children.includes(t('common.retry')))[0];
    await act(async () => {
      retry2.props.onClick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
    assert.match(JSON.stringify(renderer!.toJSON()), /Exploration Node 1/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch loadMore conflicting replay retains page 1, surfaces 409 alert without crashing, and recovers on retry', async () => {
  const saved = globalThis.fetch;
  let page2Corrupt = true;
  let renderer: ReactTestRenderer | undefined;

  const page1Item = makeFinding({
    event_id: 'e1',
    result_id: 'r1',
    title: 'Arm Page 1',
    measurements: [{
      metric: 'accuracy',
      value: 0.88,
      unit: 'ratio',
      higher_is_better: true,
      comparison_scope: 'benchmark-a',
      input_revision: 'rev-1',
      evaluation_ref: 'eval://main',
      candidate_ref: 'arm-page-1',
      evidence_ref: 'ev://p1',
    }],
  });
  const page2Conflict = makeFinding({
    event_id: 'e1',
    result_id: 'r1',
    title: 'Mutated conflicting Arm Page 1',
    measurements: [{
      metric: 'accuracy',
      value: 0.99,
      unit: 'ratio',
      higher_is_better: true,
      comparison_scope: 'benchmark-a',
      input_revision: 'rev-1',
      evaluation_ref: 'eval://main',
      candidate_ref: 'arm-page-1',
      evidence_ref: 'ev://p1',
    }],
  });
  const page2Valid = makeFinding({
    event_id: 'e2',
    result_id: 'r2',
    title: 'Arm Page 2',
    measurements: [{
      metric: 'accuracy',
      value: 0.95,
      unit: 'ratio',
      higher_is_better: true,
      comparison_scope: 'benchmark-a',
      input_revision: 'rev-1',
      evaluation_ref: 'eval://main',
      candidate_ref: 'arm-page-2',
      evidence_ref: 'ev://p2',
    }],
  });

  globalThis.fetch = async input => {
    const url = String(input);
    if (url.includes('cursor=c2')) {
      return Response.json({
        ok: true,
        goal_id: 'g-res',
        items: [page2Corrupt ? page2Conflict : page2Valid],
        total: 2,
        next_cursor: null,
      });
    }
    return Response.json({ ok: true, goal_id: 'g-res', items: [page1Item], total: 2, next_cursor: 'c2' });
  };

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    assert.match(JSON.stringify(renderer!.toJSON()), /arm-page-1/);

    const loadMoreBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.research.loadMore')))[0];
    await act(async () => {
      loadMoreBtn.props.onClick();
      await tick();
    });

    assert.notEqual(renderer!.toJSON(), null, 'component must remain mounted after page-2 merge conflict');
    assert.match(JSON.stringify(renderer!.toJSON()), /arm-page-1/, 'page 1 arms stay visible');
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.research.errorConflict')));

    // Correct page 2 and retry in place
    page2Corrupt = false;
    const retryBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('common.retry')))[0];
    await act(async () => {
      retryBtn.props.onClick();
      await tick();
    });

    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
    const recoveredHtml = JSON.stringify(renderer!.toJSON());
    assert.match(recoveredHtml, /arm-page-1/);
    assert.match(recoveredHtml, /arm-page-2/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch keeps loadMore & retry visible on edge-only page 1 with next_cursor and shows empty only when cursor exhausted', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let mode: 'paged-retry' | 'empty' = 'paged-retry';
  let failPage2 = true;

  const edgePage1 = makeFinding({
    event_id: 'edge-1',
    event_kind: 'edge',
    result_id: 'edge-1',
    title: 'q-1 -supports-> h-1',
    summary: '',
    status: '',
    node_kind: '',
    node_id: '',
    from_node: 'q-1',
    to_node: 'h-1',
    edge_type: 'supports',
    evidence_refs: [],
    confidence: null,
  });
  const findingPage2 = makeFinding({
    event_id: 'f-2',
    result_id: 'r-2',
    title: 'Page 2 Finding Behind Edge Page',
    summary: 'Discovered after loading beyond edge-only page 1.',
  });

  globalThis.fetch = async input => {
    const url = String(input);
    if (mode === 'empty') {
      return Response.json({ ok: true, goal_id: 'g-res', items: [], total: 0, next_cursor: null });
    }
    if (url.includes('cursor=c2')) {
      if (failPage2) {
        return new Response(JSON.stringify({ error: 'temporary unavailable' }), { status: 503 });
      }
      return Response.json({ ok: true, goal_id: 'g-res', items: [findingPage2], total: 2, next_cursor: null });
    }
    return Response.json({ ok: true, goal_id: 'g-res', items: [edgePage1], total: 2, next_cursor: 'c2' });
  };

  try {
    // 1. Edge-only page 1 with non-null next_cursor: must NOT show terminal empty state; must expose loadMore.
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const page1Json = JSON.stringify(renderer!.toJSON());
    assert.doesNotMatch(page1Json, new RegExp(t('loopx.research.empty')));
    const loadMoreBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.research.loadMore')))[0];
    assert.ok(loadMoreBtn, 'loadMore button must remain reachable on edge-only page 1 with next_cursor');

    // 2. Page 2 failure surfaces inline retry and keeps loadMore reachable; retry reveals page 2 finding.
    await act(async () => {
      loadMoreBtn.props.onClick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.ok(
      renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.research.loadMore'))).length === 1,
      'loadMore must stay visible after page 2 error',
    );
    const retryBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('common.retry')))[0];
    assert.ok(retryBtn, 'inline retry button must be rendered on page 2 failure');

    failPage2 = false;
    await act(async () => {
      retryBtn.props.onClick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
    assert.match(JSON.stringify(renderer!.toJSON()), /Page 2 Finding Behind Edge Page/);
    await act(async () => renderer!.unmount());

    // 3. Truly empty history (next_cursor: null) displays terminal empty state without loadMore.
    mode = 'empty';
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const emptyJson = JSON.stringify(renderer!.toJSON());
    assert.match(emptyJson, new RegExp(t('loopx.research.empty')));
    assert.equal(renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.research.loadMore'))).length, 0);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch renders sole leader instead of tied leader when same candidate wins twice (A/A/C vs A/B/C)', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let scenario: 'aac' | 'abc' = 'aac';

  const makeArmEvent = (eventId: string, resultId: string, title: string, candidateRef: string, value: number, evidenceRef: string) => makeFinding({
    event_id: eventId,
    result_id: resultId,
    title,
    measurements: [{
      metric: 'score',
      value,
      unit: 'pts',
      higher_is_better: true,
      comparison_scope: 'bench:dedup',
      input_revision: 'rev-1',
      evaluation_ref: 'eval://tie-check',
      candidate_ref: candidateRef,
      evidence_ref: evidenceRef,
    }],
  });

  globalThis.fetch = async () => {
    const items = scenario === 'aac'
      ? [
        makeArmEvent('e-a1', 'r-a1', 'Obs A-1', 'cand-A', 9, 'ev://a1'),
        makeArmEvent('e-a2', 'r-a2', 'Obs A-2', 'cand-A', 9, 'ev://a2'),
        makeArmEvent('e-c', 'r-c', 'Obs C', 'cand-C', 7, 'ev://c'),
      ]
      : [
        makeArmEvent('e-a1', 'r-a1', 'Obs A-1', 'cand-A', 9, 'ev://a1'),
        makeArmEvent('e-b', 'r-b', 'Obs B', 'cand-B', 9, 'ev://b'),
        makeArmEvent('e-c', 'r-c', 'Obs C', 'cand-C', 7, 'ev://c'),
      ];
    return Response.json({ ok: true, goal_id: 'g-res', items, total: 3, next_cursor: null });
  };

  try {
    // 1. A/A/C: both A observations visible with their titles/evidence, marked sole leader, NOT tied.
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const aacRows = renderer!.root.findAll(n => n.type === 'tr').slice(1);
    assert.equal(aacRows.length, 3);
    const aacText = JSON.stringify(renderer!.toJSON());
    assert.match(aacText, /Obs A-1/);
    assert.match(aacText, /Obs A-2/);
    assert.match(aacText, /ev:\/\/a1/);
    assert.match(aacText, /ev:\/\/a2/);
    assert.match(aacText, new RegExp(t('loopx.research.leader')));
    assert.doesNotMatch(aacText, new RegExp(t('loopx.research.tiedLeader')));
    assert.doesNotMatch(aacText, new RegExp(t('loopx.research.tieBadge')));
    await act(async () => renderer!.unmount());

    // 2. A/B/C: two distinct candidates tie at 9 -> tiedLeader & tieBadge shown.
    scenario = 'abc';
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const abcText = JSON.stringify(renderer!.toJSON());
    assert.match(abcText, new RegExp(t('loopx.research.tiedLeader')));
    assert.match(abcText, new RegExp(t('loopx.research.tieBadge')));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch accepts candidate:a and fails closed without showing malformed candidate a as leader', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let candidateRef = 'candidate:a';

  globalThis.fetch = async () => Response.json({
    ok: true,
    goal_id: 'g-res',
    items: [makeFinding({
      event_id: 'e-ref',
      result_id: 'r-ref',
      title: 'Ref validation arm',
      measurements: [{
        metric: 'score',
        value: 9,
        unit: 'pts',
        higher_is_better: true,
        comparison_scope: 'bench:ref',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://ref',
        candidate_ref: candidateRef,
        evidence_ref: 'ev://ref',
      }],
    })],
    total: 1,
    next_cursor: null,
  });

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const okJson = JSON.stringify(renderer!.toJSON());
    assert.match(okJson, /candidate:a/);
    assert.match(okJson, new RegExp(t('loopx.research.leader')));
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
    await act(async () => renderer!.unmount());

    candidateRef = 'candidate a';
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const badJson = JSON.stringify(renderer!.toJSON());
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.match(badJson, /requires an opaque reference/);
    assert.doesNotMatch(badJson, /candidate a/);
    assert.equal(renderer!.root.findAll(n => n.type === 'tr').length, 0);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch rejects duplicate in-finding batch measurements while keeping repeated cross-finding observations readable', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let mode: 'single' | 'in-finding-dup' | 'cross-finding' = 'single';

  const makeM = (value: number, evidenceRef: string) => ({
    metric: 'score',
    value,
    unit: 'pts',
    higher_is_better: true,
    comparison_scope: 'bench:batch',
    input_revision: 'rev-1',
    evaluation_ref: 'eval://batch',
    candidate_ref: 'cand-A',
    evidence_ref: evidenceRef,
  });

  globalThis.fetch = async () => {
    const items = mode === 'single'
      ? [makeFinding({ event_id: 'e-1', result_id: 'r-1', title: 'Single Obs', measurements: [makeM(2, 'ev://1')] })]
      : mode === 'in-finding-dup'
        ? [makeFinding({
          event_id: 'e-dup',
          result_id: 'r-dup',
          title: 'Conflicting Dup Batch',
          measurements: [makeM(2, 'ev://1'), makeM(99, 'ev://99')],
        })]
        : [
          makeFinding({ event_id: 'e-1', result_id: 'r-1', title: 'Finding 1', measurements: [makeM(2, 'ev://1')] }),
          makeFinding({ event_id: 'e-2', result_id: 'r-2', title: 'Finding 2', measurements: [makeM(9, 'ev://2')] }),
        ];
    return Response.json({ ok: true, goal_id: 'g-res', items, total: items.length, next_cursor: null });
  };

  try {
    // 1. Single valid observation renders cleanly with score 2
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const singleJson = JSON.stringify(renderer!.toJSON());
    assert.match(singleJson, /2 pts/);
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
    await act(async () => renderer!.unmount());

    // 2. Appending duplicate candidate/metric/scope declaration (score 99) inside the same finding fails closed
    mode = 'in-finding-dup';
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const dupJson = JSON.stringify(renderer!.toJSON());
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.match(dupJson, /duplicated/);
    assert.doesNotMatch(dupJson, /99 pts/);
    assert.equal(renderer!.root.findAll(n => n.type === 'tr').length, 0);
    await act(async () => renderer!.unmount());

    // 3. Repeated candidate measurements across separate findings stay visible with 1 unique leader
    mode = 'cross-finding';
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const crossJson = JSON.stringify(renderer!.toJSON());
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
    assert.equal(renderer!.root.findAll(n => n.type === 'tr').slice(1).length, 2);
    assert.match(crossJson, /Finding 1/);
    assert.match(crossJson, /Finding 2/);
    assert.match(crossJson, new RegExp(t('loopx.research.leader')));
    assert.doesNotMatch(crossJson, new RegExp(t('loopx.research.tiedLeader')));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch rejects mismatched execution_observation candidate SHA, deduplicates reordered replay keys, and rejects elapsed_seconds conflicts', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let scenario: 'mismatch-sha' | 'reordered-replay' | 'elapsed-conflict' = 'mismatch-sha';

  const shaA = '1'.repeat(64);
  const shaB = '2'.repeat(64);
  const obsBase = {
    schema_version: 'explore_execution_observation_v0',
    candidate_sha256: shaA,
    input_revision: 'rev-1',
    planned_method_id: 'bench_eval',
    executed_method_id: 'bench_eval',
    change_reason: null,
    elapsed_seconds: 3.2,
    limit_seconds: 30,
    search_iterations: 1,
    stop_reason: 'process_exit:0',
    evidence_refs: ['ev://ok'],
    result_ref: 'ev://ok',
    result_candidate_sha256: shaA,
  };
  const obsReordered = {
    result_candidate_sha256: shaA,
    result_ref: 'ev://ok',
    evidence_refs: ['ev://ok'],
    stop_reason: 'process_exit:0',
    search_iterations: 1,
    limit_seconds: 30,
    elapsed_seconds: 3.2,
    change_reason: null,
    executed_method_id: 'bench_eval',
    planned_method_id: 'bench_eval',
    input_revision: 'rev-1',
    candidate_sha256: shaA,
    schema_version: 'explore_execution_observation_v0',
  };

  const makeArmMeasurement = (candidateRef: string, value: number) => ({
    metric: 'score',
    value,
    unit: 'pts',
    higher_is_better: true,
    comparison_scope: 'bench:exec-obs',
    input_revision: 'rev-1',
    evaluation_ref: 'eval://exec',
    candidate_ref: candidateRef,
    evidence_ref: 'ev://ok',
  });

  globalThis.fetch = async input => {
    const url = String(input);
    if (scenario === 'mismatch-sha') {
      return Response.json({
        ok: true,
        goal_id: 'g-res',
        items: [makeFinding({
          event_id: 'e-bad',
          result_id: 'r-bad',
          title: 'Mismatched Candidate SHA',
          execution_observation: { ...obsBase, result_candidate_sha256: shaB },
          measurements: [makeArmMeasurement('cand-A', 2)],
        })],
        total: 1,
        next_cursor: null,
      });
    }
    if (url.includes('cursor=c2')) {
      const replayObs = scenario === 'elapsed-conflict'
        ? { ...obsReordered, elapsed_seconds: 8.8 }
        : obsReordered;
      return Response.json({
        ok: true,
        goal_id: 'g-res',
        items: [
          makeFinding({
            event_id: 'e-1',
            result_id: 'r-1',
            title: 'Arm A Obs',
            execution_observation: replayObs,
            measurements: [makeArmMeasurement('cand-A', 2)],
          }),
          makeFinding({
            event_id: 'e-2',
            result_id: 'r-2',
            title: 'Arm B Obs',
            measurements: [makeArmMeasurement('cand-B', 5)],
          }),
        ],
        total: 2,
        next_cursor: null,
      });
    }
    return Response.json({
      ok: true,
      goal_id: 'g-res',
      items: [makeFinding({
        event_id: 'e-1',
        result_id: 'r-1',
        title: 'Arm A Obs',
        execution_observation: obsBase,
        measurements: [makeArmMeasurement('cand-A', 2)],
      })],
      total: 2,
      next_cursor: 'c2',
    });
  };

  try {
    // 1. Mismatched result_candidate_sha256 fails closed without rendering score 2 as leader
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const badJson = JSON.stringify(renderer!.toJSON());
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.match(badJson, /executed candidate/);
    assert.equal(renderer!.root.findAll(n => n.type === 'tr').length, 0);
    await act(async () => renderer!.unmount());

    // 2. Key-order permutation on replayed event_id deduplicates cleanly during Load more
    scenario = 'reordered-replay';
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const loadMoreBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.research.loadMore')))[0];
    await act(async () => {
      loadMoreBtn.props.onClick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
    const reorderedJson = JSON.stringify(renderer!.toJSON());
    assert.match(reorderedJson, /cand-A/);
    assert.match(reorderedJson, /cand-B/);
    await act(async () => renderer!.unmount());

    // 3. Changing elapsed_seconds on same event_id still triggers conflicting_replay alert
    scenario = 'elapsed-conflict';
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const loadMoreConflictBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.research.loadMore')))[0];
    await act(async () => {
      loadMoreConflictBtn.props.onClick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.research.errorConflict')));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch rejects mismatched work_yardstick binding goal/agent and missing result_id without ranking', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let scenario: 'match' | 'wrong-goal' | 'wrong-agent' | 'missing-result-id' = 'match';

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
      goal_id: 'g-res',
      agent_id: 'researcher',
      todo_id: 'todo_1',
      turn_instance_id: 'turn_1',
      ...bindingPatch,
    },
  });

  globalThis.fetch = async () => {
    const baseItem = makeFinding({
      event_id: 'e-ys',
      result_id: 'r-ys',
      title: 'Yardstick Arm',
      agent_id: 'researcher',
      measurements: [{
        metric: 'score',
        value: 2,
        unit: 'pts',
        higher_is_better: true,
        comparison_scope: 'smoke-suite',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://v1',
        candidate_ref: 'cand-A',
        evidence_ref: 'ev://1',
      }],
    });
    let item: Record<string, unknown> = { ...baseItem, work_yardstick: makeYardstick() };
    if (scenario === 'wrong-goal') {
      item = { ...baseItem, work_yardstick: makeYardstick({ goal_id: 'g-other' }) };
    } else if (scenario === 'wrong-agent') {
      item = { ...baseItem, work_yardstick: makeYardstick({ agent_id: 'other-agent' }) };
    } else if (scenario === 'missing-result-id') {
      const { result_id: _omitted, ...withoutResultId } = baseItem;
      item = withoutResultId;
    }
    return Response.json({
      ok: true,
      goal_id: 'g-res',
      items: [item],
      total: 1,
      next_cursor: null,
    });
  };

  try {
    // 1. Matching yardstick binding renders candidate score 2 as leader
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
    assert.match(JSON.stringify(renderer!.toJSON()), /cand-A/);
    await act(async () => renderer!.unmount());

    // 2. Wrong binding.goal_id, wrong binding.agent_id, and missing result_id all fail closed with 0 ranked rows
    for (const nextScenario of ['wrong-goal', 'wrong-agent', 'missing-result-id'] as const) {
      scenario = nextScenario;
      await act(async () => {
        renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
        await tick();
      });
      assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1, `${nextScenario} must surface alert`);
      assert.equal(renderer!.root.findAll(n => n.type === 'tr').length, 0, `${nextScenario} must not rank rows`);
      await act(async () => renderer!.unmount());
    }
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch supports search, status filter, UTC date range, invalid-range guard, and portable JSON export', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  const exports: Array<{ filename: string; content: string; recordCount: number }> = [];

  const items: ExploreHistoryEvent[] = [
    makeFinding({
      event_id: 'e-dec05',
      result_id: 'r-dec05',
      recorded_at: '2026-12-06T01:00:00+08:00', // 2026-12-05T17:00:00Z
      title: 'Cache Warmup Strategy',
      summary: 'Improved throughput by 22%',
      status: 'confirmed',
      evidence_refs: ['ev://cache-warmup'],
    }),
    makeFinding({
      event_id: 'e-dec07',
      result_id: 'r-dec07',
      recorded_at: '2026-12-07T03:00:00Z',
      title: 'Sparse Index Fallback',
      summary: 'Pending hardware runner',
      status: 'blocked',
      blocked_reason: 'runner offline',
      evidence_refs: ['ev://sparse-index'],
    }),
  ];

  globalThis.fetch = async () => Response.json({
    ok: true,
    goal_id: 'g-res',
    items,
    total: 3, // partial history to verify coverage.history_complete=false
    next_cursor: 'cur-2',
  });

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, {
        goalId: 'g-res',
        onExportSnapshot: payload => exports.push(payload),
      }));
      await tick();
    });

    // Search + status + UTC date filter
    const searchInput = renderer!.root.findByProps({ className: 'goal-research-search' });
    const statusSelect = renderer!.root.findByProps({ className: 'goal-research-select' });
    const dateInputs = renderer!.root.findAllByProps({ className: 'goal-research-date' });
    assert.equal(dateInputs.length, 2);

    await act(async () => {
      searchInput.props.onChange({ target: { value: 'warmup' } });
      statusSelect.props.onChange({ target: { value: 'confirmed' } });
      dateInputs[0]!.props.onChange({ target: { value: '2026-12-05' } });
      dateInputs[1]!.props.onChange({ target: { value: '2026-12-05' } });
    });

    const filteredJson = JSON.stringify(renderer!.toJSON());
    assert.match(filteredJson, /Cache Warmup Strategy/);
    assert.doesNotMatch(filteredJson, /Sparse Index Fallback/);

    // Portable JSON snapshot export reflects active filters and partial history honestly
    const exportBtn = renderer!.root.find(
      node => node.type === 'button' && node.props.children === t('loopx.research.exportJson'),
    );
    assert.equal(exportBtn.props.disabled, false);
    await act(async () => {
      exportBtn.props.onClick();
    });
    assert.equal(exports.length, 1);
    assert.match(exports[0]!.filename, /^loopx-research-g-res-\d{4}-\d{2}-\d{2}\.json$/);
    assert.equal(exports[0]!.recordCount, 1);
    const parsed = JSON.parse(exports[0]!.content);
    assert.equal(parsed.goal_id, 'g-res');
    assert.deepEqual(parsed.filters, {
      query: 'warmup',
      status: 'confirmed',
      from: '2026-12-05',
      to: '2026-12-05',
    });
    assert.deepEqual(parsed.coverage, {
      loaded_records: 2,
      exported_records: 1,
      history_complete: false,
      refresh_failed: false,
    });
    assert.deepEqual(parsed.records.map((r: ExploreHistoryEvent) => r.event_id), ['e-dec05']);

    // Invalid UTC range (from > to) surfaces alert and disables export
    await act(async () => {
      dateInputs[0]!.props.onChange({ target: { value: '2026-12-09' } });
      dateInputs[1]!.props.onChange({ target: { value: '2026-12-05' } });
    });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.research.invalidDateRange')));
    const disabledExportBtn = renderer!.root.find(
      node => node.type === 'button' && node.props.children === t('loopx.research.exportJson'),
    );
    assert.equal(disabledExportBtn.props.disabled, true);

    // Clear filters restores all loaded records cleanly
    const clearBtn = renderer!.root.find(
      node => node.type === 'button' && node.props.children === t('loopx.research.clearFilters'),
    );
    await act(async () => {
      clearBtn.props.onClick();
    });
    const restoredJson = JSON.stringify(renderer!.toJSON());
    assert.match(restoredJson, /Cache Warmup Strategy/);
    assert.match(restoredJson, /Sparse Index Fallback/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch search keeps superseded marker on earlier finding when correcting revision is filtered out and exports only matched items', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  const exports: Array<{ filename: string; content: string; recordCount: number }> = [];

  const items: ExploreHistoryEvent[] = [
    makeFinding({
      event_id: 'evt-early',
      result_id: 'res-early',
      recorded_at: '2026-12-06T09:00:00Z',
      title: 'Early Flawed Estimate',
      summary: 'Initial estimate before data fix',
      status: 'completed',
      measurements: [{
        metric: 'accuracy',
        value: 0.96,
        unit: 'ratio',
        higher_is_better: true,
        comparison_scope: 'bench-supersede',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://main',
        candidate_ref: 'arm-early',
        evidence_ref: 'ev://early',
      }],
    }),
    makeFinding({
      event_id: 'evt-corrected',
      result_id: 'res-corrected',
      supersedes: 'evt-early',
      recorded_at: '2026-12-07T09:00:00Z',
      title: 'Corrected Verified Result',
      summary: 'Supersedes earlier estimate after fixing label leak',
      status: 'completed',
      measurements: [{
        metric: 'accuracy',
        value: 0.84,
        unit: 'ratio',
        higher_is_better: true,
        comparison_scope: 'bench-supersede',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://main',
        candidate_ref: 'arm-corrected',
        evidence_ref: 'ev://corrected',
      }],
    }),
  ];

  globalThis.fetch = async () => Response.json({
    ok: true,
    goal_id: 'g-res',
    items,
    total: 2,
    next_cursor: null,
  });

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, {
        goalId: 'g-res',
        onExportSnapshot: payload => exports.push(payload),
      }));
      await tick();
    });

    // Search only for the earlier superseded title so the correcting revision is filtered out
    const searchInput = renderer!.root.findByProps({ className: 'goal-research-search' });
    await act(async () => {
      searchInput.props.onChange({ target: { value: 'Early Flawed Estimate' } });
    });

    // Comparison view: earlier arm stays visible with superseded marker and is NOT promoted to leader
    const comparisonRows = renderer!.root.findAll(n => n.type === 'tr').slice(1);
    assert.equal(comparisonRows.length, 1);
    assert.match(String(comparisonRows[0]!.props.className ?? ''), /is-superseded/);
    const comparisonJson = JSON.stringify(renderer!.toJSON());
    assert.match(comparisonJson, /Early Flawed Estimate/);
    assert.doesNotMatch(comparisonJson, /Corrected Verified Result/);
    assert.match(comparisonJson, new RegExp(t('loopx.research.superseded')));
    assert.doesNotMatch(comparisonJson, new RegExp(`"${t('loopx.research.leader')}"`));

    // Findings view: earlier finding stays visible AND retains its superseded marker (not presented as current conclusion)
    const findingsTab = renderer!.root.find(
      node => node.type === 'button' && node.children.includes(t('loopx.research.subviewFindings')),
    );
    await act(async () => {
      findingsTab.props.onClick();
    });
    const findingCards = renderer!.root.findAll(
      node => node.type === 'article' && String(node.props.className ?? '').includes('goal-research-card'),
    );
    assert.equal(findingCards.length, 1);
    assert.match(String(findingCards[0]!.props.className ?? ''), /is-superseded/);
    const findingsJson = JSON.stringify(renderer!.toJSON());
    assert.match(findingsJson, /Early Flawed Estimate/);
    assert.doesNotMatch(findingsJson, /Corrected Verified Result/);
    assert.match(findingsJson, new RegExp(t('loopx.research.superseded')));

    // Filtered JSON export still exports ONLY the matched earlier item
    const exportBtn = renderer!.root.find(
      node => node.type === 'button' && node.props.children === t('loopx.research.exportJson'),
    );
    await act(async () => {
      exportBtn.props.onClick();
    });
    assert.equal(exports.length, 1);
    assert.equal(exports[0]!.recordCount, 1);
    const parsed = JSON.parse(exports[0]!.content);
    assert.deepEqual(parsed.coverage, {
      loaded_records: 2,
      exported_records: 1,
      history_complete: true,
      refresh_failed: false,
    });
    assert.deepEqual(parsed.records.map((r: ExploreHistoryEvent) => r.event_id), ['evt-early']);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});
